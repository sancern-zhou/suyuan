"""江苏站点建议责任人（处置人员）推导：从历史工单流转节点处理人滚动取众数。

源库里没有站点↔责任人配置表（2026-12-21 全库盘点结论）；可用的事实只有
``jiangsu_ods.mtc_working_order_detail`` 的现场处理节点处理人：
``CH_Check``（巡检执行）与 ``FaultProcess``（故障处理）上的 ``ProcessUserName``。
按近 180 天同站这两个节点的出现次数取众数，平票取最近一次处理的人。
年内跨半年一致性 75–88%，跨年会换人，只能当「建议」使用——文案带（建议）
后缀，不能当静态配置。

查询失败（ODS 未配置/不可达）只记 warning 并退回无建议，不影响工作台展示
与派单流程。结果按站点做进程内缓存（默认 10 分钟），避免工作台列表逐行查库。
"""
from __future__ import annotations

import os
import time
from typing import Iterable

import asyncpg
import structlog

logger = structlog.get_logger()

DSN_ENV = "OPS_MART_DATABASE_URL"
CONNECT_TIMEOUT_SECONDS = 5
WINDOW_DAYS = 180
CACHE_TTL_SECONDS = 600
SUGGESTION_SUFFIX = "（建议）"

# station_code -> (monotonic_ts, raw_name | None)
_CACHE: dict[str, tuple[float, str | None]] = {}


def format_suggested_assignee(name: str | None) -> str | None:
    """把推导出的处理人包装成带（建议）标注的处置人员文案；无名字返回 None。"""
    text = str(name or "").strip()
    if not text:
        return None
    return f"{text}{SUGGESTION_SUFFIX}"


def pick_handler(candidates: Iterable[tuple[str, int, str]]) -> str | None:
    """在 (处理人, 次数, 最近时间) 候选中取众数；平票取最近一次处理的人。"""
    best_name: str | None = None
    best_key: tuple[int, str] | None = None
    for name, count, last_time in candidates:
        text = str(name or "").strip()
        if not text:
            continue
        key = (int(count), str(last_time or ""))
        if best_key is None or key > best_key:
            best_key, best_name = key, text
    return best_name


def clear_cache() -> None:
    _CACHE.clear()


async def _query_handlers(station_codes: list[str]) -> dict[str, str]:
    dsn = os.getenv(DSN_ENV, "")
    if not dsn:
        raise RuntimeError(f"{DSN_ENV} 未配置")
    conn = await asyncpg.connect(dsn, timeout=CONNECT_TIMEOUT_SECONDS)
    try:
        rows = await conn.fetch(
            f"""
            SELECT btrim(wo.stationcode) AS station_code,
                   btrim(d.processusername) AS user_name,
                   count(*) AS n,
                   max(coalesce(d.processedttime, d.processsdttime)) AS last_time
            FROM jiangsu_ods.mtc_working_order_detail d
            JOIN jiangsu_ods.mtc_working_order wo ON wo.workingordercode = d.workingordercode
            WHERE btrim(wo.stationcode) = ANY($1::text[])
              AND d.processstep IN ('CH_Check', 'FaultProcess')
              AND nullif(btrim(d.processusername), '') IS NOT NULL
              AND wo.createtime >= now() - interval '{int(WINDOW_DAYS)} days'
            GROUP BY 1, 2
            """,
            station_codes,
            timeout=CONNECT_TIMEOUT_SECONDS,
        )
    finally:
        await conn.close()
    grouped: dict[str, list[tuple[str, int, str]]] = {}
    for row in rows:
        grouped.setdefault(str(row["station_code"]), []).append(
            (str(row["user_name"]), int(row["n"]), str(row["last_time"] or ""))
        )
    result: dict[str, str] = {}
    for station, candidates in grouped.items():
        name = pick_handler(candidates)
        if name:
            result[station] = name
    return result


async def load_suggested_assignees(
    station_codes: Iterable[str | None], *, force: bool = False
) -> dict[str, str]:
    """按站点批量返回建议责任人姓名（没有历史处理记录的不出现在结果里）。"""
    codes = sorted({str(code or "").strip() for code in station_codes if str(code or "").strip()})
    if not codes:
        return {}
    now = time.monotonic()
    result: dict[str, str] = {}
    stale: list[str] = []
    for code in codes:
        entry = _CACHE.get(code)
        if entry is not None and not force and now - entry[0] < CACHE_TTL_SECONDS:
            if entry[1]:
                result[code] = entry[1]
        else:
            stale.append(code)
    if not stale:
        return result
    try:
        fresh = await _query_handlers(stale)
    except Exception as exc:  # noqa: BLE001 - ODS 不可达不影响工作台与派单
        logger.warning(
            "jiangsu_station_assignee_lookup_failed",
            stations=len(stale),
            error=str(exc),
        )
        return result
    stamp = time.monotonic()
    for code in stale:
        name = fresh.get(code)
        _CACHE[code] = (stamp, name)
        if name:
            result[code] = name
    return result


async def suggested_assignee_for(site_id: str | None) -> str | None:
    """单站点便捷入口：返回带（建议）后缀的处置人员文案，查不到或无配置时返回 None。"""
    code = str(site_id or "").strip()
    if not code:
        return None
    names = await load_suggested_assignees([code])
    return format_suggested_assignee(names.get(code))

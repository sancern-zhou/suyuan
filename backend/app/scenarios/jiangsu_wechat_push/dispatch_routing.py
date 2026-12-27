"""派单群推送路由（江苏）：站点 → 运维单位 → 微信群名解析与派单文案渲染。

不同站点归属不同运维单位、按运维单位建微信群。站点到班组、班组到归属单位
的关系同步在本地 ODS（``jiangsu_ods.bsd_usergroup_station``/``bsd_usergroup``，
列语义见 backend/app/tools/query/jiangsu_ops_sql_query/ods_contract.txt，关联
写法与 projects/jiangsu-ops/data-ops/dbt/models/dim_person.sql 一致）；单位到
微信群名的映射是线下运营配置，存 data registry 的 ``jiangsu_wechat_push/
config.json``（不入库）。解析链上任一环缺失都明确跳过并给原因，禁止兜底乱发。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import asyncpg
import structlog

from app.scenarios.jiangsu_wechat_push import wechat_push_queue
from app.tools.jiangsu.alarm_order_types import platform_order_type_label
from app.utils.path_config import get_data_registry

logger = structlog.get_logger()

PUSH_CONFIG_DIR_NAME = "jiangsu_wechat_push"
PUSH_CONFIG_FILE = "config.json"

DSN_ENV = "OPS_MART_DATABASE_URL"
CONNECT_TIMEOUT_SECONDS = 10

URGENCY_LABELS = {"Normal": "一般", "Middle": "较急", "Urgent": "紧急"}
# 微信消息可读性考虑：工单内容超长时展示截断（落库的完整内容不受影响）
DESCRIPTION_DISPLAY_LIMIT = 200

DEFAULT_PUSH_CONFIG: dict[str, Any] = {
    "enabled": False,
    "unit_groups": {},
    "station_units": {},
}


def push_config_path(root: Path | None = None) -> Path:
    base = root if root is not None else get_data_registry()
    return base / PUSH_CONFIG_DIR_NAME / PUSH_CONFIG_FILE


def load_push_config(root: Path | None = None) -> dict[str, Any]:
    """读取单位→群名映射配置；缺文件视为未启用（缺省不推送，不兜底）。

    ``station_units`` 是按站点写死的运维单位，用于平台班组关系对个别站点挂了
    多个单位的情形（如 3048A、3002A 同时挂在隆力德和武汉天虹班组下），
    以历史故障工单的实际派发单位为准；没写的站点仍走 ODS 解析。
    """
    path = push_config_path(root)
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return dict(DEFAULT_PUSH_CONFIG)
    if not isinstance(stored, dict):
        return dict(DEFAULT_PUSH_CONFIG)
    config = dict(DEFAULT_PUSH_CONFIG)
    config["enabled"] = bool(stored.get("enabled"))
    unit_groups = stored.get("unit_groups")
    groups: dict[str, str] = {}
    if isinstance(unit_groups, dict):
        for unit_name, entry in unit_groups.items():
            name = str(unit_name or "").strip()
            if not name:
                continue
            if isinstance(entry, dict):
                group_name = str(entry.get("group_name") or "").strip()
            else:
                group_name = str(entry or "").strip()
            if group_name:
                groups[name] = group_name
    config["unit_groups"] = groups
    station_units = stored.get("station_units")
    overrides: dict[str, str] = {}
    if isinstance(station_units, dict):
        for station_code, unit_name in station_units.items():
            station = str(station_code or "").strip()
            unit = str(unit_name or "").strip()
            if station and unit:
                overrides[station] = unit
    config["station_units"] = overrides
    return config


def _pg_dsn() -> str:
    import os

    dsn = os.getenv(DSN_ENV, "")
    if not dsn:
        raise RuntimeError(f"{DSN_ENV} 未配置，无法查询站点归属运维单位")
    return dsn


async def resolve_station_group(
    site_id: str, *, root: Path | None = None, pg_dsn: str | None = None
) -> dict[str, Any]:
    """按站点编码解析运维单位与目标微信群名。

    返回 ``{"ok": bool, "unit_name": str, "group_name": str, "reason": str}``：
    未启用/未配置/解析不到/多单位歧义均 ``ok=False`` 并给 reason；数据库访问
    失败抛 RuntimeError，由调用方捕获并标注跳过原因。
    """
    config = load_push_config(root)
    if not config["enabled"]:
        return {"ok": False, "reason": "wechat_push_disabled"}
    station = str(site_id or "").strip()
    if not station:
        return {"ok": False, "reason": "site_id_missing"}

    unit_names = [config["station_units"][station]] if station in config["station_units"] else (
        await _query_station_units(station, pg_dsn=pg_dsn))
    if not unit_names:
        return {"ok": False, "reason": "operation_unit_not_found"}
    if len(unit_names) > 1:
        logger.warning(
            "jiangsu_wechat_push_unit_ambiguous",
            site_id=station,
            units=unit_names,
        )
        return {"ok": False, "reason": "operation_unit_ambiguous"}
    unit_name = unit_names[0]

    group_name = str(config["unit_groups"].get(unit_name) or "").strip()
    if not group_name:
        return {"ok": False, "reason": "wechat_group_not_configured"}
    return {"ok": True, "unit_name": unit_name, "group_name": group_name}


async def _query_station_units(
    station_code: str, *, pg_dsn: str | None = None
) -> list[str]:
    """查询站点归属的运维单位名称（班组归属单位 institutionname）。

    同站多班组同属一个单位时去重为单值；命中多个不同单位视为配置歧义。
    """
    dsn = pg_dsn or _pg_dsn()
    conn = await asyncpg.connect(dsn, timeout=CONNECT_TIMEOUT_SECONDS)
    try:
        rows = await conn.fetch(
            """
            SELECT DISTINCT nullif(btrim(ug.institutionname), '') AS unit_name
            FROM jiangsu_ods.bsd_usergroup_station s
            JOIN jiangsu_ods.bsd_usergroup ug ON ug.groupcode = s.usergroup_guid
            WHERE nullif(btrim(s.stationcode), '') = $1
            ORDER BY 1
            """,
            station_code,
            timeout=CONNECT_TIMEOUT_SECONDS,
        )
    finally:
        await conn.close()
    return [str(row["unit_name"]) for row in rows if row.get("unit_name")]


def _urgency_label(urgency_type: str | None) -> str:
    return URGENCY_LABELS.get(str(urgency_type or "").strip(), str(urgency_type or "未指定"))


def _platform_line(platform_result: dict[str, Any] | None) -> str:
    result = platform_result or {}
    status = str(result.get("status") or "")
    code = str(result.get("work_order_code") or "").strip()
    if status == "synced" and code:
        return f"{code}（已同步）"
    if status == "linked" and code:
        return f"{code}（关联在办工单）"
    if status == "disabled":
        return "平台同步未启用"
    if status == "failed":
        return "平台同步失败，待重试"
    return "平台同步中"


def compose_dispatch_message(
    *,
    event: dict[str, Any],
    order_type: str | None,
    urgency_type: str | None,
    assignee: str | None,
    title: str | None,
    description: str | None,
    platform_result: dict[str, Any] | None = None,
) -> str:
    """确定性渲染派单群发文案（不经 LLM；场景前缀写在首行，agent 不再叠加前缀）。"""
    site_name = str(event.get("site_name") or "").strip() or "未知站点"
    site_id = str(event.get("site_id") or "").strip()
    region = "".join(
        part
        for part in (
            str(event.get("city_name") or "").strip(),
            str(event.get("district_name") or "").strip(),
        )
        if part
    )
    content = str(description or "").strip() or str(title or "").strip() or "无"
    if len(content) > DESCRIPTION_DISPLAY_LIMIT:
        content = content[:DESCRIPTION_DISPLAY_LIMIT] + "…"
    handler = str(assignee or "").strip() or "运维处置人员"
    type_code = str(order_type or "").strip()
    type_label = platform_order_type_label(type_code) or type_code or "未指定"
    lines = [
        "【智能事件派单】",
        f"1.告警站点：{site_name}（{site_id}）",
        f"2.所属区域：{region or '未填写'}",
        f"3.工单类型：{type_label}",
        f"4.紧急程度：{_urgency_label(urgency_type)}",
        f"5.工单内容：{content}",
        f"6.处置人员：{handler}",
        f"7.平台工单：{_platform_line(platform_result)}",
    ]
    return "\n".join(lines)


async def enqueue_dispatch_push(
    *,
    event: dict[str, Any],
    order_type: str | None,
    urgency_type: str | None,
    assignee: str | None,
    title: str | None,
    description: str | None,
    platform_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """派单后按站点解析运维单位微信群并入队推送；任何失败只记录，不影响派单。

    站点→运维单位→群名解析不到（未启用/未配置/歧义）明确跳过并给原因，
    不兜底乱发；文案为确定性渲染（不经 LLM），场景前缀写在首行。
    """
    event_id = str(event.get("event_id") or "")
    try:
        routing = await resolve_station_group(str(event.get("site_id") or ""))
    except Exception as exc:  # noqa: BLE001 — 数据库不可达等，明确区别于未配置跳过
        logger.warning(
            "jiangsu_wechat_push_resolve_failed",
            event_id=event_id,
            error=str(exc),
        )
        return {"status": "failed", "reason": "unit_query_failed"}
    if not routing.get("ok"):
        reason = str(routing.get("reason") or "unresolved")
        logger.info(
            "jiangsu_wechat_push_skipped", event_id=event_id, reason=reason
        )
        return {"status": "skipped", "reason": reason}

    order_type = str(order_type or event.get("platform_order_type") or "").strip()
    text = compose_dispatch_message(
        event=event,
        order_type=order_type,
        urgency_type=urgency_type,
        assignee=assignee,
        title=title,
        description=description,
        platform_result=platform_result,
    )
    result = platform_result or {}
    record = await asyncio.to_thread(
        wechat_push_queue.enqueue_wechat_message,
        "smart_event_dispatch",
        text,
        target_group=str(routing.get("group_name") or ""),
        metadata={
            "event_id": event_id,
            "site_id": event.get("site_id"),
            "site_name": event.get("site_name"),
            "order_type": order_type,
            "urgency_type": urgency_type,
            "assignee": assignee,
            "operation_unit": routing.get("unit_name"),
            "platform_status": result.get("status"),
            "platform_order_code": result.get("work_order_code"),
        },
    )
    if record is None:
        return {"status": "skipped", "reason": "empty_message"}
    logger.info(
        "jiangsu_wechat_push_enqueued",
        event_id=event_id,
        message_id=record["id"],
        target_group=routing.get("group_name"),
        operation_unit=routing.get("unit_name"),
    )
    return {
        "status": "queued",
        "message_id": record["id"],
        "target_group": routing.get("group_name"),
        "operation_unit": routing.get("unit_name"),
    }

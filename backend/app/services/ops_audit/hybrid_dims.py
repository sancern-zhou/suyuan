"""Hybrid 审核数据源的本地统一维度读取与组分站源库表单发现（直查改造 6.3）。

职责边界（source-form-direct-query-rollout-plan 6.3）：
  - 原始事实（工单/流程/附件/表单）一律源库直查，本模块不提供任何事实数据；
  - 本地 dim_station / dim_device 只用于站点元数据、运维单位→站点集合解析；
  - 组分站专用分表清单由访问契约驱动（access_policy.json 的 sup_rf_* 条目），
    替代静态清单；运行时不开放 information_schema 等系统表发现。

运维单位解析口径（2026-11-30 计划 6.3.3）：
  operation_units 先经本地 dim_station 解析为站点集合，再向源库查询工单；
  主网与组分站统一走 dim_station.operation_unit_name（组分站覆盖约 86/100，
  台账未登记的站点不参与过滤，解析覆盖缺口必须随批次返回，不得静默缩小范围）。
"""
from __future__ import annotations

import json
import os
from typing import Any

import psycopg2
import psycopg2.extras
import structlog

from app.utils.path_config import resolve_agent_path

logger = structlog.get_logger()

_ACCESS_POLICY_PATH = resolve_agent_path(
    "projects/guangdong/data-ops/sync/generated/access_policy.json"
)

_SUP_FORM_PREFIX = "sup_rf_"
_SUP_FORM_PRIMARY = "sup_rf_common"

# 组分站表单发现缓存：契约文件在进程生命周期内不变，读一次即可。
_SUP_SOURCE_FORM_TABLES_CACHE: list[str] | None = None


def connect_pg():
    """本地统一维度库连接（guangdong_mart）。"""
    dsn = os.getenv("OPS_MART_DATABASE_URL", "").replace("+asyncpg", "")
    if not dsn:
        raise RuntimeError(
            "OPS_MART_DATABASE_URL 未配置：hybrid 模式需要本地统一维度"
            "（dim_station/dim_device）做站点与运维单位解析"
        )
    return psycopg2.connect(dsn, connect_timeout=30)


def _rows(cursor, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    from datetime import datetime
    from decimal import Decimal

    with cursor.connection.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as c:
        c.execute(sql, params or [])
        result = []
        for raw in c.fetchall():
            record = dict(raw)
            for key, value in list(record.items()):
                if isinstance(value, datetime):
                    record[key] = value.strftime("%Y-%m-%d %H:%M:%S")
                elif isinstance(value, Decimal):
                    record[key] = float(value)
            result.append(record)
        return result


def discover_sup_source_form_tables() -> list[str]:
    """访问契约驱动的组分站源库表单清单（dbo.<原名>）。

    sup_rf_common 固定排最前（主载体），其余专用分表按名称排序。
    契约缺失或无 sup_rf 条目属部署缺陷，显式失败——不得静默退回静态清单，
    否则停更本地副本后新增分表永远进不了审核。
    """
    global _SUP_SOURCE_FORM_TABLES_CACHE
    if _SUP_SOURCE_FORM_TABLES_CACHE is not None:
        return list(_SUP_SOURCE_FORM_TABLES_CACHE)
    with open(_ACCESS_POLICY_PATH, encoding="utf-8") as fh:
        policy = json.load(fh)
    names: list[str] = []
    for ods_name, entry in sorted(policy.get("tables", {}).items()):
        if not ods_name.startswith(_SUP_FORM_PREFIX):
            continue
        if entry.get("policy") != "source_only":
            continue
        source_table = entry.get("source_table") or ""
        name = source_table.split(".", 1)[-1].strip() if source_table else ""
        if name:
            names.append(name)
    if not names:
        raise RuntimeError(
            f"访问契约无 sup_rf_* 表单条目（{_ACCESS_POLICY_PATH}），"
            "组分站源库表单发现不可用；先运行 gen_access_policy.py 重新编译"
        )
    names.sort(key=lambda name: (name.lower() != _SUP_FORM_PRIMARY, name.lower()))
    _SUP_SOURCE_FORM_TABLES_CACHE = names
    logger.info("sup_source_form_tables_resolved", count=len(names))
    return list(names)


def resolve_operation_units_to_stations(
    operation_units: list[str],
    conn: Any = None,
) -> dict[str, Any]:
    """运维单位 → 站点集合（本地 dim_station 统一目录）。

    返回：
      station_ids      参与过滤的站点集合（去空去重）
      unit_matches     {单位名: 命中站点数}
      unmatched_units  零命中单位（过滤范围不含其站点，必须随批次报告）
      coverage_status  full=全部单位有命中；partial=存在零命中单位
    传入 conn 时复用连接，否则自建（用后即关）。
    """
    units = [str(u).strip() for u in operation_units if str(u).strip()]
    if not units:
        return {"station_ids": [], "unit_matches": {}, "unmatched_units": [],
                "coverage_status": "no_filter"}
    placeholders = ", ".join("%s" for _ in units)
    sql = (
        'SELECT station_id::text AS station_id, operation_unit_name '
        f"FROM guangdong_mart.dim_station WHERE operation_unit_name IN ({placeholders})"
    )
    own_conn = conn is None
    if own_conn:
        conn = connect_pg()
    try:
        with conn.cursor() as cur:
            rows = _rows(cur, sql, units)
    finally:
        if own_conn:
            conn.close()
    station_ids = sorted({str(r["station_id"]) for r in rows if r.get("station_id")})
    unit_matches: dict[str, int] = {}
    for r in rows:
        unit = str(r.get("operation_unit_name") or "")
        unit_matches[unit] = unit_matches.get(unit, 0) + 1
    unmatched = [u for u in units if u not in unit_matches]
    return {
        "station_ids": station_ids,
        "unit_matches": unit_matches,
        "unmatched_units": unmatched,
        "coverage_status": "partial" if unmatched else "full",
    }


def fetch_station_dims(station_ids: list[str], conn: Any = None) -> list[dict[str, Any]]:
    """站点元数据（本地 dim_station → 大写键投影，与源库取数行键对齐）。"""
    ids = sorted({str(s) for s in station_ids if str(s)})
    if not ids:
        return []
    placeholders = ", ".join("%s" for _ in ids)
    sql = (
        'SELECT station_id AS "STATIONID", station_name AS "NAME", '
        'station_code AS "CODE", unique_code AS "UNIQUECODE", '
        'operation_unit_id AS "OPERATIONUNITID", '
        'operation_unit_name AS "OPERATIONUNIT", '
        'city_name AS "CITYNAME", address AS "ADDRESS", '
        'longitude AS "LONGITUDE", latitude AS "LATITUDE" '
        f"FROM guangdong_mart.dim_station WHERE station_id::text IN ({placeholders}) "
        "LIMIT 3000"
    )
    own_conn = conn is None
    if own_conn:
        conn = connect_pg()
    try:
        with conn.cursor() as cur:
            return _rows(cur, sql, ids)
    finally:
        if own_conn:
            conn.close()


def fetch_device_dims(device_ids: list[str], device_codes: list[str],
                      conn: Any = None) -> list[dict[str, Any]]:
    """设备台账（本地 dim_device → 大写键投影）。"""
    clauses: list[str] = []
    params: list[Any] = []
    ids = sorted({str(d) for d in device_ids if str(d)})
    codes = sorted({str(d) for d in device_codes if str(d)})
    if ids:
        clauses.append(
            "device_id::text IN (" + ", ".join("%s" for _ in ids) + ")")
        params.extend(ids)
    if codes:
        clauses.append(
            "device_code::text IN (" + ", ".join("%s" for _ in codes) + ")")
        params.extend(codes)
    if not clauses:
        return []
    sql = (
        'SELECT device_id AS "DEVICEID", device_brand AS "DEVICEBRAND", '
        'device_model AS "DEVICEMODEL", device_code AS "DEVICECODE", '
        'station_id AS "STATIONID", pollutant_id AS "POLLUTANTID", '
        f'device_type AS "DEVICETYPE" FROM guangdong_mart.dim_device '
        f'WHERE {" OR ".join(clauses)}'
    )
    own_conn = conn is None
    if own_conn:
        conn = connect_pg()
    try:
        with conn.cursor() as cur:
            return _rows(cur, sql, params)
    finally:
        if own_conn:
            conn.close()

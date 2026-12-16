# -*- coding: utf-8 -*-
"""源库 / ODS 关键表三方对账（缺失、残留、窗口外历史）。

用途：
  python check_source_consistency.py
  python check_source_consistency.py --since 2026-06-01

判定：
  - missing = 源库窗口内主键 - ODS 主键（strict 表）：必须为 0，否则退出码 1（真实漏同步）。
  - lag     = 非 strict 的 daily_full 表源库新行尚未日更：预期滞后，不计失败。
  - stale   = ODS 主键 - 源库全量主键：源库已删除但 ODS 仍保留（append-only 残留，告警但不判失败）。
  - outside = ODS ∩ 源库全量 - 源库窗口：窗口外历史，正常保留，仅统计。

连接：读取 backend/.env.jiangsu-ops 的 OPS_SQLSERVER_* 与 DATABASE_URL。
"""
from __future__ import annotations

import argparse
import asyncio
import io
import sys
from datetime import datetime
from pathlib import Path

import asyncpg
import pyodbc
from dotenv import dotenv_values

ENV_PATH = str(Path(__file__).resolve().parents[4] / "backend/.env.jiangsu-ops")

# (label, source_db, source_table, source_pk, ods_table, ods_pk, window_sql, strict)
# strict=False 用于 daily_full 表：日更前的新行属于预期滞后（lag），不算漏同步。
CHECKS = [
    (
        "mtc_working_order",
        "opa_product_data",
        "dbo.mtc_WorkingOrder",
        "Id",
        "jiangsu_ods.mtc_working_order",
        "id",
        "UpdateTime >= '{since}' OR (UpdateTime IS NULL AND CreateTime >= '{since}')",
        True,
    ),
    (
        "pw_taskitem",
        "opa_product_data",
        "dbo.pw_TaskItem",
        "Id",
        "jiangsu_ods.pw_taskitem",
        "id",
        "UpdateTime >= '{since}' OR (UpdateTime IS NULL AND CreateTime >= '{since}')",
        True,
    ),
    (
        "mtc_taskitem",
        "opa_product_data",
        "dbo.mtc_TaskItem",
        "Id",
        "jiangsu_ods.mtc_taskitem",
        "id",
        "COALESCE(ProsessEdtTime, ProsessSdtTime, PlanFinishTime) >= '{since}'",
        True,
    ),
    (
        "mtc_working_order_detail",
        "opa_product_data",
        "dbo.mtc_WorkingOrderDetail",
        "Id",
        "jiangsu_ods.mtc_working_order_detail",
        "id",
        "ProcessSdtTime >= '{since}' OR ProcessEdtTime >= '{since}'",
        True,
    ),
    (
        "bsd_station",
        "air_province_bsd",
        "dbo.bsd_station",
        "stationcode",
        "jiangsu_ods.bsd_station",
        "stationcode",
        "1 = 1",
        True,
    ),
    (
        "log_device",
        "opa_product_data",
        "dbo.log_device",
        "id",
        "jiangsu_ods.log_device",
        "id",
        "timepoint >= '{since}'",
        False,
    ),
]


def source_conn(base: str, db: str) -> pyodbc.Connection:
    return pyodbc.connect(base + f"DATABASE={db};", timeout=60)


def fetch_source_ids(base: str, db: str, table: str, pk: str, where: str | None) -> set:
    sql = f"SELECT {pk} FROM {table} WITH (NOLOCK)"
    if where:
        sql += f" WHERE {where}"
    conn = source_conn(base, db)
    try:
        return {str(r[0]).strip().upper() if isinstance(r[0], str) else int(r[0]) for r in conn.cursor().execute(sql)}
    finally:
        conn.close()


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", default="2026-06-01")
    parser.add_argument("--env", default=ENV_PATH)
    args = parser.parse_args()

    env = dotenv_values(args.env, interpolate=False)
    base = (
        f"DRIVER={{{env.get('OPS_SQLSERVER_DRIVER') or 'ODBC Driver 17 for SQL Server'}}};"
        f"SERVER={env['OPS_SQLSERVER_HOST']},{env.get('OPS_SQLSERVER_PORT') or '1433'};"
        f"UID={env['OPS_SQLSERVER_USER']};PWD={env['OPS_SQLSERVER_PASSWORD']};"
        f"Encrypt={env.get('OPS_SQLSERVER_ENCRYPT') or 'no'};"
        f"TrustServerCertificate={env.get('OPS_SQLSERVER_TRUST_SERVER_CERTIFICATE') or 'yes'};"
    )
    since = datetime.fromisoformat(args.since).strftime("%Y-%m-%d %H:%M:%S")

    pg = await asyncpg.connect(env["DATABASE_URL"].replace("+asyncpg", ""))
    failed = False
    try:
        async with pg.transaction(readonly=True):
            for label, db, table, pk, ods_table, ods_pk, window_tpl, strict in CHECKS:
                window = window_tpl.format(since=since)
                src_window = fetch_source_ids(base, db, table, pk, window)
                src_full = fetch_source_ids(base, db, table, pk, None)
                ods = {str(r[0]).strip().upper() if isinstance(r[0], str) else int(r[0])
                       for r in await pg.fetch(f"SELECT {ods_pk} FROM {ods_table}")}

                missing = src_window - ods
                lag = len(missing) if not strict else 0
                if not strict:
                    missing = set()
                stale = ods - src_full
                outside = (ods & src_full) - src_window
                status = "FAIL" if missing else "OK"
                if missing:
                    failed = True
                print(
                    f"[{status}] {label}: source_window={len(src_window)} source_full={len(src_full)} "
                    f"ods={len(ods)} missing={len(missing)} stale={len(stale)} "
                    f"lag={lag} outside_window={len(outside)}"
                )
                if missing:
                    print("  missing sample=" + str(sorted(missing)[:10]))
                if lag:
                    print(f"  lag note: {label} 为 daily_full，源库新行等下一次日更或手工 --full")
                if stale:
                    print("  stale sample=" + str(sorted(stale)[:10]))
    finally:
        await pg.close()
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

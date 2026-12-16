# -*- coding: utf-8 -*-
"""清理 ODS 中源库已删除的残留行（append-only 同步不传播删除）。

默认只清理本次核查确认的三张表：
  - jiangsu_ods.pw_taskitem
  - jiangsu_ods.mtc_working_order_detail
  - jiangsu_ods.log_device

安全措施：
  - 重新拉取源库全量主键，stale = ODS - 源库全量；
  - 源库全量主键数小于 ODS 时拒绝执行（防止源库查询异常导致误删）；
  - 先把待删行复制到 jiangsu_sync.stale_backup_<table>_<timestamp>；
  - 同一事务内备份 + 删除，失败整体回滚。

用法：
  python cleanup_stale_rows.py            # dry-run，只打印
  python cleanup_stale_rows.py --apply    # 执行
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
from pathlib import Path

import asyncpg
import pyodbc
from dotenv import dotenv_values

ENV_PATH = str(Path(__file__).resolve().parents[4] / "backend/.env.jiangsu-ops")

TABLES = [
    # (label, source_db, source_table, source_pk, ods_table, ods_pk, window_sql)
    ("pw_taskitem", "opa_product_data", "dbo.pw_TaskItem", "Id", "jiangsu_ods.pw_taskitem", "id",
     "UpdateTime >= '{since}' OR (UpdateTime IS NULL AND CreateTime >= '{since}')"),
    ("mtc_working_order_detail", "opa_product_data", "dbo.mtc_WorkingOrderDetail", "Id",
     "jiangsu_ods.mtc_working_order_detail", "id",
     "ProcessSdtTime >= '{since}' OR ProcessEdtTime >= '{since}'"),
    ("log_device", "opa_product_data", "dbo.log_device", "id", "jiangsu_ods.log_device", "id",
     "timepoint >= '{since}'"),
]


def source_conn(base: str, db: str) -> pyodbc.Connection:
    return pyodbc.connect(base + f"DATABASE={db};", timeout=60)


def fetch_source_ids(base: str, db: str, table: str, pk: str) -> set[int]:
    conn = source_conn(base, db)
    try:
        return {int(r[0]) for r in conn.cursor().execute(f"SELECT {pk} FROM {table} WITH (NOLOCK)")}
    finally:
        conn.close()


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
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
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    plan = []
    for label, db, table, pk, ods_table, ods_pk, window_tpl in TABLES:
        src = fetch_source_ids(base, db, table, pk)
        print(f"[source] {label}: full_ids={len(src)}")
        plan.append((label, ods_table, ods_pk, src))

    pg = await asyncpg.connect(env["DATABASE_URL"].replace("+asyncpg", ""))
    try:
        async with pg.transaction():
            for label, ods_table, ods_pk, src in plan:
                ods = {int(r[0]) for r in await pg.fetch(f"SELECT {ods_pk} FROM {ods_table}")}
                stale = sorted(ods - src)
                print(f"[diff] {label}: ods={len(ods)} stale={len(stale)}")
                if not stale:
                    continue
                if len(src) < len(ods):
                    raise SystemExit(f"ABORT {label}: source full {len(src)} < ods {len(ods)}")
                if not args.apply:
                    print(f"  dry-run sample={stale[:10]}")
                    continue
                ids_sql = ",".join(str(x) for x in stale)
                backup = f"jiangsu_sync.stale_backup_{label}_{stamp}"
                await pg.execute(
                    f"CREATE TABLE {backup} AS SELECT * FROM {ods_table} WHERE {ods_pk} IN ({ids_sql})"
                )
                deleted = await pg.execute(
                    f"DELETE FROM {ods_table} WHERE {ods_pk} IN ({ids_sql})"
                )
                print(f"  backup={backup} delete={deleted}")
            if not args.apply:
                print("DRY-RUN only; use --apply to delete.")
    finally:
        await pg.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

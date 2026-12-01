# -*- coding: utf-8 -*-
"""Audit local ODS exposure without hiding source-direct coverage.

Local GAP and source-direct GAP are separate.  In particular, retiring a
source_only table can never turn into a green "GAP=0" merely because the table
was removed from the local denominator.

Usage: python audit_ods_coverage.py
The PostgreSQL connection is read-only and supplies local row estimates only.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gen_ods_fallback_contract as ods_contract  # noqa: E402


def _dsn() -> str:
    dsn = os.getenv("DATABASE_URL", "").replace("+asyncpg", "")
    if not dsn:
        from dotenv import load_dotenv

        load_dotenv(r"E:\suyuan\backend\.env.jiangsu-ops")
        dsn = os.getenv("DATABASE_URL", "").replace("+asyncpg", "")
    if not dsn:
        raise SystemExit("DATABASE_URL 未配置")
    return dsn


async def main() -> int:
    import asyncpg

    plan = ods_contract.build_plan()
    conn = await asyncpg.connect(_dsn())
    try:
        rows = await conn.fetch(
            """SELECT c.relname AS table_name, c.reltuples::bigint AS est_rows
               FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = 'jiangsu_ods' AND c.relkind = 'r'"""
        )
    finally:
        await conn.close()
    est = {r["table_name"]: r["est_rows"] for r in rows}

    def show(title: str, tables: list[str], local_rows: bool = True) -> None:
        print(f"== {title} ({len(tables)})")
        for table in tables:
            suffix = f" rows~{est.get(table, 'n/a')}" if local_rows else ""
            print(f"   {table}{suffix}")
        print()

    print(
        f"保留同步: {plan['retained_sync_count']} | 本地mart/dim覆盖: {len(plan['covered'])} | "
        f"本地ODS兜底: {len(plan['fallback'])} | 源库直查: {len(plan['source_direct'])}\n"
        f"LOCAL-GAP: {len(plan['local_gap'])} | SOURCE-DIRECT-GAP: "
        f"{len(plan['source_direct_gap'])} | SOURCE-ONLY(直查子集): {len(plan['source_only'])}\n"
    )
    show("LOCAL-GAP: 保留本地同步但无本地访问路由（必须修）", plan["local_gap"])
    show("SOURCE-DIRECT-GAP: 源直查路由缺失（必须修）", plan["source_direct_gap"], False)
    show("ODS-FALLBACK: 保留本地原始行兜底", plan["fallback"])
    show("SOURCE-DIRECT: execute_ops_sql_query 源库原始事实", plan["source_direct"], False)
    return 1 if plan["local_gap"] or plan["source_direct_gap"] else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

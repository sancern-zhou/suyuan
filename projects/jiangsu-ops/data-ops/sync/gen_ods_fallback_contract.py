# -*- coding: utf-8 -*-
"""Generate policy-driven local ODS fallback and its matching grant manifest.

Routes are deliberately disjoint:
  * source_only + hybrid: original facts through execute_ops_sql_query;
  * local_dimension / observation_history: retained locally, exposed through a
    mart/dim contract or the local ODS fallback when row-level access is needed;
  * local_derived datasets stay in the main mart contract, not this ODS list.

Hybrid synchronization remains enabled when models or local automatic tools
still read ODS.  Removing hybrid raw tables from this *Agent fallback* does not
remove their synchronization.

Repository outputs (never write backend from this task):
  generated/ods_fallback_contract.txt
  generated/ods_fallback_grants.json

Usage:
  python gen_ods_fallback_contract.py
  python gen_ods_fallback_contract.py --check
  python gen_ods_fallback_contract.py --print
  python gen_ods_fallback_contract.py --grant   # explicit maintenance action

--check fails on artifact drift, missing source-direct routes or real local
coverage gaps.  A zero local GAP is never presented as evidence that retired
source_only tables are covered: source-direct coverage is reported separately.
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import re
import sys
from pathlib import Path

from access_policy_loader import (
    SOURCE_QUERY_POLICIES,
    load_access_policy,
    policy_of,
)

SYNC_DIR = Path(__file__).resolve().parent
DATASETS_DIR = SYNC_DIR / "datasets"
DBT_MODELS_DIR = SYNC_DIR.parent / "dbt" / "models"
GENERATED_DIR = SYNC_DIR / "generated"
# Repository layout only (…/backend + projects/jiangsu-ops/data-ops).  The
# deployed runtime copy (E:\Tools\suyuan-jiangsu\sync) has no backend tree, so
# TARGET_PATH is absent there; --check/--grant/--print must still work from the
# runtime directory (sync-daily.cmd and dq_check.py).
REPO_ROOT = next(
    (
        parent
        for parent in Path(__file__).resolve().parents
        if (parent / "backend/app/tools/query/jiangsu_ops_sql_query").is_dir()
        and (parent / "projects/jiangsu-ops/data-ops").is_dir()
    ),
    None,
)
TARGET_PATH = (
    REPO_ROOT / "backend/app/tools/query/jiangsu_ops_sql_query/ods_contract.txt"
    if REPO_ROOT is not None
    else None
)
REVIEW_PATH = GENERATED_DIR / "ods_fallback_contract.txt"
GRANT_PATH = GENERATED_DIR / "ods_fallback_grants.json"

# Shards are deliberately not free-SQL fallback objects.  Their retained mart
# and automatic local readers are validated as dependencies in access_policy.
SHARD_RE = re.compile(r"^(alarmlog|integrated_h)_\d{4}_\d{4}[a-z]$")

# Local dimensions whose mart/dim contract does not expose all row-level maps.
# Hybrid/source_only raw facts must not be added here: their original rows use
# execute_ops_sql_query instead of a potentially stale local ODS copy.
EXTRA_FALLBACK = {
    "bsd_usergroup",
    "bsd_usergroup_user",
    "bsd_usergroup_station",
}

ODS_TABLE_NOTES = {
    "alm_rule": "告警规则配置；SCD2保留历史，当前规则值用于本地口径解释",
    "bsd_maintenanceunit": "运维单位字典（code 对应工单 operationunitid）",
    "bsd_region": "行政区划字典（areacode/level/经纬度）",
    "bsd_regiondistrict_station": (
        "分区（片区）站点配置字典（areacode 片区编码、calstation 片内站点逗号串、"
        "citycode 所属城市）；alm_rule 里 ddruletype=RealTimeAlarm 的 stationid 存的是片区编码，"
        "按 areacode 关联本表才能得到规则覆盖的站点"
    ),
    "bsd_usergroup": "班组字典（groupcode/groupname/归属单位）",
    "bsd_usergroup_user": "班组到人员映射（groupcode + userid，关联 dim_person）",
    "bsd_usergroup_station": "班组到责任站点映射（usergroup_guid 实为班组编码 groupcode）",
    "bsd_usergroup_station_devicetype": "班组到站点到设备类型责任矩阵",
    "mtc_faultcontent": "故障现象字典；SCD2保留配置变更",
    "mtc_faultcontentitem": "工单到故障现象多选关系；SCD2保留映射变更",
    "wfl_workflow": "工作流定义；SCD2保留流程模板变更",
}

GUIDE_HEADER = (
    "\n\n【ODS 兜底表（保留同步且需本地原始行暴露；共{n}张）】\n"
    "仅当本地 mart/dim 契约无法回答时使用。source_only 与 hybrid 的原始事实"
    "统一改由 execute_ops_sql_query 直查源库；hybrid 本地副本仅供保留模型/SCD2/自动工具。"
    "告警、动环分片和门禁原始历史不进入自由SQL兜底，使用各自脱敏/聚合mart或专用工具。"
    "本清单引用请写全限定名 jiangsu_ods.<表名>；查询必须带过滤条件与 LIMIT。\n"
)

FILE_HEADER = (
    "# generated from generated/access_policy.json + datasets/*.yaml + dbt/models by "
    "gen_ods_fallback_contract.py — DO NOT EDIT BY HAND\n"
    "# TABLES is the local fallback grant scope; SOURCE_DIRECT_TABLES is informational "
    "and must not be added to the local ODS SQL whitelist.\n"
)


def contract_datasets() -> set[str]:
    return {
        p.stem.lower() for p in DATASETS_DIR.glob("*.yaml")
        if not p.name.startswith("_")
    }


def source_usage() -> dict[str, set[str]]:
    """ODS table -> dbt models that reference it."""
    usage: dict[str, set[str]] = {}
    for path in sorted(DBT_MODELS_DIR.rglob("*.sql")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in re.finditer(
            r"source\(\s*['\"]jiangsu_ods['\"]\s*,\s*['\"]([A-Za-z0-9_]+)['\"]\s*\)",
            text,
        ):
            usage.setdefault(match.group(1).lower(), set()).add(path.stem.lower())
    return usage


def synced_logical_tables() -> list[str]:
    """Retained synchronized ODS inputs; local dbt outputs are not ODS inputs."""
    return sorted(load_access_policy().get("kept_sync", []))


def build_plan() -> dict:
    policy = load_access_policy()
    tables = policy["tables"]
    datasets = contract_datasets()
    usage = source_usage()
    retained = set(policy.get("kept_sync") or [])
    if not retained:
        raise SystemExit("access policy has no retained synchronized tables")

    unregistered_sources = sorted(
        name for name in usage if name not in tables
    )
    if unregistered_sources:
        raise SystemExit("dbt uses unregistered ODS tables: " + ", ".join(unregistered_sources))

    source_direct = sorted(policy.get("source_query_whitelist") or [])
    expected_direct = sorted(
        name for name, entry in tables.items()
        if entry["policy"] in SOURCE_QUERY_POLICIES
    )
    source_direct_gap = sorted(set(expected_direct) - set(source_direct))
    missing_source_metadata = sorted(
        name for name in expected_direct
        if not tables[name].get("source_db") or not tables[name].get("source_table")
    )
    if source_direct_gap or missing_source_metadata:
        raise SystemExit(
            "source-direct coverage is incomplete: missing routes="
            + ", ".join(source_direct_gap)
            + "; missing source metadata=" + ", ".join(missing_source_metadata)
        )

    fallback: list[str] = []
    covered: list[str] = []
    for table in sorted(retained):
        entry = tables[table]
        models = usage.get(table, set())
        is_covered = bool(models & datasets)
        if is_covered:
            covered.append(table)
        if entry["policy"] in SOURCE_QUERY_POLICIES:
            continue
        # Only non-source-direct retained tables participate in local coverage.
        if is_covered:
            if table in EXTRA_FALLBACK:
                fallback.append(table)
            continue
        if SHARD_RE.fullmatch(table):
            raise SystemExit(f"retained shard has no local mart contract: {table}")
        fallback.append(table)

    extra_stale = sorted(
        table for table in EXTRA_FALLBACK
        if table not in fallback
    )
    if extra_stale:
        raise SystemExit(
            "EXTRA_FALLBACK entries are no longer covered local dimensions: "
            + ", ".join(extra_stale)
        )
    fallback = sorted(set(fallback))
    covered = sorted(set(covered))
    local_scope = {
        name for name in retained
        if tables[name]["policy"] not in SOURCE_QUERY_POLICIES
    }
    local_gap = sorted(local_scope - set(fallback) - set(covered))
    forbidden = sorted(
        set(fallback) & {
            name for name, entry in tables.items()
            if entry["policy"] in SOURCE_QUERY_POLICIES
        }
    )
    if local_gap or forbidden:
        raise SystemExit(
            "local fallback invariant failed: coverage gaps=" + ", ".join(local_gap)
            + "; source-direct tables leaked=" + ", ".join(forbidden)
        )

    missing_notes = [table for table in fallback if table not in ODS_TABLE_NOTES]
    stale_notes = sorted(set(ODS_TABLE_NOTES) - set(fallback))
    if missing_notes or stale_notes:
        raise SystemExit(
            "ODS_TABLE_NOTES drift: missing=" + ", ".join(missing_notes)
            + "; stale=" + ", ".join(stale_notes)
        )
    return {
        "policy_revision": policy["policy_revision"],
        "fallback": fallback,
        "covered": covered,
        "source_direct": source_direct,
        "source_only": sorted(policy.get("source_only") or []),
        "local_gap": local_gap,
        "source_direct_gap": source_direct_gap,
        "retained_sync_count": len(retained),
    }


def fallback_tables() -> tuple[list[str], list[str]]:
    """Compatibility API for DQ/audit: (local fallback, local mart-covered)."""
    plan = build_plan()
    return plan["fallback"], plan["covered"]


def build_contract(plan: dict | None = None) -> str:
    plan = plan or build_plan()
    segments = [
        f"\n- {table}：{ODS_TABLE_NOTES[table]}" for table in plan["fallback"]
    ]
    coverage = (
        "COVERAGE: retained_sync={retained_sync_count}; local_fallback={fallback_n}; "
        "local_derived_contract={covered_n}; source_direct={direct_n}; "
        "source_only={source_only_n}; local_gap={local_gap_n}; source_direct_gap={direct_gap_n}\n"
    ).format(
        retained_sync_count=plan["retained_sync_count"],
        fallback_n=len(plan["fallback"]),
        covered_n=len(plan["covered"]),
        direct_n=len(plan["source_direct"]),
        source_only_n=len(plan["source_only"]),
        local_gap_n=len(plan["local_gap"]),
        direct_gap_n=len(plan["source_direct_gap"]),
    )
    body = GUIDE_HEADER.format(n=len(plan["fallback"])) + "".join(segments)
    return (
        FILE_HEADER
        + "TABLES: " + ",".join(plan["fallback"]) + "\n"
        + "SOURCE_DIRECT_TABLES: " + ",".join(plan["source_direct"]) + "\n"
        + coverage
        + "GUIDE_START" + body + "\nGUIDE_END\n"
    )


def build_grant_manifest(plan: dict | None = None) -> str:
    plan = plan or build_plan()
    manifest = {
        "schema_version": 1,
        "policy_revision": plan["policy_revision"],
        "schema": "jiangsu_ods",
        "role": "agent_reader",
        "tables": plan["fallback"],
        "watermark_table": "jiangsu_sync.sync_watermark",
    }
    return json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"


def _dsn() -> str:
    dsn = os.getenv("DATABASE_URL", "").replace("+asyncpg", "")
    if dsn:
        return dsn
    candidates = [
        SYNC_DIR / "sync_config.json",
        Path(r"E:\Tools\suyuan-jiangsu\sync\sync_config.json"),
    ]
    for path in candidates:
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8-sig"))["target"]["dsn"]
            except (OSError, ValueError, KeyError):
                pass
    raise SystemExit("DATABASE_URL or runtime target.dsn is required for --grant")


async def grant_select(tables: list[str]) -> int:
    """Explicit maintenance action; never invoked by --check or tests."""
    import asyncpg

    conn = await asyncpg.connect(_dsn())
    try:
        for table in tables:
            await conn.execute(f'GRANT SELECT ON jiangsu_ods."{table}" TO agent_reader')
        await conn.execute("GRANT SELECT ON jiangsu_sync.sync_watermark TO agent_reader")
        rows = await conn.fetch(
            """SELECT table_name FROM information_schema.role_table_grants
               WHERE grantee='agent_reader' AND table_schema='jiangsu_ods'"""
        )
    finally:
        await conn.close()
    granted = {row["table_name"] for row in rows}
    missing = sorted(set(tables) - granted)
    print(f"granted: {len(tables) - len(missing)}/{len(tables)} fallback tables")
    if missing:
        print("MISSING GRANT: " + ", ".join(missing))
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--print", action="store_true")
    parser.add_argument("--grant", action="store_true")
    args = parser.parse_args()
    plan = build_plan()
    contract = build_contract(plan)
    grants = build_grant_manifest(plan)
    if args.print:
        print(contract, end="")
        return 0
    if args.grant:
        return asyncio.run(grant_select(plan["fallback"]))
    if args.check:
        drift = []
        targets = [(TARGET_PATH, contract)] if TARGET_PATH is not None else []
        targets += [(REVIEW_PATH, contract), (GRANT_PATH, grants)]
        for path, expected in targets:
            try:
                actual = io.open(path, encoding="utf-8").read()
            except OSError:
                drift.append(path.name + " (missing)")
                continue
            if actual != expected:
                drift.append(path.name)
        if drift:
            print("ODS FALLBACK DRIFT: " + ", ".join(drift))
            return 1
        print(
            "ODS fallback OK: local={0}, source_direct={1}, local_gap=0, source_direct_gap=0".format(
                len(plan["fallback"]), len(plan["source_direct"])
            )
        )
        return 0
    if TARGET_PATH is None:
        print(
            "ERROR: writing artifacts requires the repository sync directory; "
            "the runtime copy only supports --check/--grant/--print",
            file=sys.stderr,
        )
        return 2
    GENERATED_DIR.mkdir(exist_ok=True)
    for path in (TARGET_PATH, REVIEW_PATH):
        io.open(path, "w", encoding="utf-8", newline="\n").write(contract)
    io.open(GRANT_PATH, "w", encoding="utf-8", newline="\n").write(grants)
    print(
        f"written {TARGET_PATH} and {GRANT_PATH.name}: fallback={len(plan['fallback'])}, "
        f"source_direct={len(plan['source_direct'])}, local_gap=0, source_direct_gap=0"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

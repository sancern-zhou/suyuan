# -*- coding: utf-8 -*-
"""access_policy.json 共享加载器（gen_access_policy.py 产出的策略契约）。

消费方：gen_passthrough_models.py / gen_tool_contract.py /
gen_ods_fallback_contract.py / gen_ops_source_contract.py / sync_table.py /
dq_check.py。禁止各生成器自行推断表的去留——一律以本契约为准。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_POLICY_PATH = Path(__file__).resolve().parent / "generated" / "access_policy.json"

# 同步继续进行的策略（source_only 之外的都保留同步）
KEEP_SYNC_POLICIES = {"hybrid", "local_derived", "local_dimension", "observation_history"}


def load_access_policy() -> dict:
    if not _POLICY_PATH.is_file():
        raise SystemExit(
            "generated/access_policy.json 不存在：先运行 "
            "PYTHONPATH=backend python sync/gen_access_policy.py 生成（单一策略事实源）"
        )
    return json.loads(_POLICY_PATH.read_text(encoding="utf-8"))


def policy_of(policy: dict, ods_table: str) -> str | None:
    """ODS 小写表名 -> access_policy；未登记返回 None（调用方应显式报错）。"""
    entry = policy.get("tables", {}).get(ods_table.strip().lower())
    return entry.get("policy") if entry else None


def source_table_of(policy: dict, ods_table: str) -> str | None:
    """ODS 小写表名 -> 源库 dbo.<原名>；未登记返回 None。"""
    entry = policy.get("tables", {}).get(ods_table.strip().lower())
    return entry.get("source_table") if entry else None


def kept_sync_tables(policy: dict) -> list[str]:
    return [t for t in policy.get("kept_sync", [])]


def source_only_tables(policy: dict) -> list[str]:
    return [t for t in policy.get("source_only", [])]


def source_query_whitelist(policy: dict) -> list[str]:
    """execute_ops_sql_query 源库白名单（ODS 小写名）：source_only + hybrid。"""
    return [t for t in policy.get("source_query_whitelist", [])]


def fail(message: str) -> "NoReturn":  # type: ignore[valid-type]
    print("ERROR:", message, file=sys.stderr)
    raise SystemExit(1)

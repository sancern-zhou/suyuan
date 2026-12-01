# -*- coding: utf-8 -*-
"""广东 execute_ops_sql_query 项目契约测试（直查改造 6.2 / 8.1）。

覆盖：
  - 契约可构建，白名单覆盖策略内全部 source_only/hybrid 源表；
  - 表单/工单链路具备业务键说明；describe_table 注入文案非空；
  - 不把本地派生 mart/维度表放进源库白名单；
  - 工具可用注入契约实例化，默认契约行为不变。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = (
    REPO_ROOT / "projects" / "guangdong" / "data-ops" / "sync" / "generated" / "access_policy.json"
)


@pytest.fixture(scope="module")
def policy() -> dict:
    return json.loads(POLICY_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def contract():
    from app.tools.query.guangdong_ops_source_contract import build_guangdong_ops_contract

    return build_guangdong_ops_contract()


def _expected_source_names(policy: dict) -> set[str]:
    names = set()
    for ods_name in policy.get("source_query_whitelist", []):
        entry = policy["tables"].get(ods_name) or {}
        source = entry.get("source_table") or ods_name
        names.add(source.split(".", 1)[-1].strip().lower())
    return names


def test_whitelist_covers_policy_source_tables(contract, policy):
    expected = _expected_source_names(policy)
    allowed = {name.lower() for name in contract.allowed_tables}
    missing = sorted(expected - allowed)
    assert not missing, f"白名单缺策略内源表: {', '.join(missing[:10])}（共 {len(missing)}）"


def test_whitelist_keeps_source_native_tables(contract):
    allowed = {name.lower() for name in contract.allowed_tables}
    for name in ("wfl_workflow", "wfl_task", "qa_ozonecalibration",
                 "base_station_sup", "BSD_STATION"):
        assert name.lower() in allowed, f"源库原生长尾表 {name} 不应退出白名单"


def test_whitelist_excludes_local_derived_tables(contract, policy):
    allowed = {name.lower() for name in contract.allowed_tables}
    for table, item in policy["tables"].items():
        if item["policy"] in ("local_derived", "local_dimension"):
            source = (item.get("source_table") or table).split(".", 1)[-1].lower()
            if source == table and table not in {
                # 维度主档类表名与 ODS 同名且本地有副本：不进源库白名单
            }:
                assert source not in allowed or item["policy"] == "local_dimension", (
                    f"{table}（{item['policy']}）不应进入源库直查白名单"
                )


def test_table_notes_carry_business_keys(contract, policy):
    notes = contract.table_notes
    for table, key_hint in (
        ("rf_w_inspection", "workingordercode"),
        ("sup_rf_common", "workingordercode"),
        ("working_orders", "workingordercode"),
        ("WO_COMMONFILE", "workingordercode"),
    ):
        entry = policy["tables"][table.lower()]
        source = entry["source_table"].split(".", 1)[-1]
        note = notes.get(source.lower())
        assert note, f"{table} 缺 describe_table 业务说明"
        if entry.get("business_keys"):
            assert key_hint in note, f"{table} 的业务说明未写明业务键 {key_hint}"
        assert ("唯一事实源" in note) or ("以本源库为准" in note), (
            f"{table} 的业务说明未写明事实源定位"
        )


def test_contract_instantiates_tool(contract):
    from app.tools.query.execute_sql_query.tool import ExecuteOpsSQLQueryTool

    tool = ExecuteOpsSQLQueryTool(contract=contract)
    assert tool.tool_name == "execute_ops_sql_query"
    assert set(contract.allowed_tables) <= set(tool.sql_validator.ALLOWED_TABLES) | set(
        t.upper() for t in tool.sql_validator.ALLOWED_TABLES
    ) | set(t.lower() for t in tool.sql_validator.ALLOWED_TABLES), (
        "注入白名单必须全部进入校验器白名单"
    )


def test_default_contract_unchanged():
    """不传契约时保持历史行为（OPS_SQL_TABLES + 内置说明）。"""
    from app.tools.query.execute_sql_query.tool import OPS_SQL_TABLES, ExecuteOpsSQLQueryTool

    tool = ExecuteOpsSQLQueryTool()
    assert set(t.lower() for t in OPS_SQL_TABLES) <= set(
        t.lower() for t in tool.sql_validator.ALLOWED_TABLES
    )

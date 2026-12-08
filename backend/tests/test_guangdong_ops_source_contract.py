# -*- coding: utf-8 -*-
"""广东 execute_ops_sql_query 项目契约测试（直查改造 6.2 / 8.1；2026-12-08 表与表单类型目录）。

覆盖：
  - 契约可构建，白名单覆盖策略内全部 source_only/hybrid 源表（源库已不存在的除外）；
  - 每张白名单表都有中文名与目录分组（表目录 describe_table='tables' 的数据基础）；
  - 业务字典表进入白名单并带用法说明；
  - 表单/工单链路具备业务键说明；describe_table 注入文案非空；
  - 不把本地派生 mart/维度表放进源库白名单；
  - 工具描述只写路由，不内联表清单；工具可用注入契约实例化，默认契约行为不变。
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
    from app.tools.query.guangdong_ops_source_contract import SOURCE_ABSENT_TABLES

    absent = {name.lower() for name in SOURCE_ABSENT_TABLES}
    missing = sorted(_expected_source_names(policy) - {name.lower() for name in contract.allowed_tables} - absent)
    assert not missing, f"白名单缺策略内源表: {', '.join(missing[:10])}（共 {len(missing)}）"


def test_absent_source_tables_are_dropped(contract, policy):
    """源库已无此对象的白名单名必须剔除：留着只会让模型撞上"表名无效"。"""
    from app.tools.query.guangdong_ops_source_contract import SOURCE_ABSENT_TABLES

    assert SOURCE_ABSENT_TABLES, "已剔除表清单不应为空（否则本测试失去意义）"
    for name in SOURCE_ABSENT_TABLES:
        assert name.lower() not in {n.lower() for n in contract.allowed_tables}, f"{name} 源库已不存在，应剔除"
        assert name.lower() not in contract.table_guides


def test_whitelist_keeps_source_native_tables(contract):
    allowed = {name.lower() for name in contract.allowed_tables}
    for name in ("wfl_workflow", "wfl_task", "qa_ozonecalibration",
                 "base_department_station", "BSD_STATION"):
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


def test_every_whitelisted_table_has_chinese_name(contract):
    unnamed = [name for name in contract.allowed_tables if not contract.table_guides.get(name.lower(), "").strip()]
    assert not unnamed, f"白名单表缺中文名（表目录会显示'未命名'）: {unnamed}"
    assert len(contract.table_guides) == len({name.lower() for name in contract.allowed_tables}), (
        "中文速查应与白名单一一对应"
    )


def test_table_groups_cover_every_table_exactly_once(contract):
    grouped = [name.lower() for members in contract.table_groups.values() for name in members]
    assert len(grouped) == len(set(grouped)), "同一张表不能出现在两个分组里"
    assert set(grouped) == {name.lower() for name in contract.allowed_tables}, "每张白名单表都要归入一个分组"
    assert "其他" not in contract.table_groups, f"有表未归组: {contract.table_groups.get('其他')}"
    # 分组内保持白名单声明顺序，便于人工核对
    order = {name.lower(): index for index, name in enumerate(contract.allowed_tables)}
    for label, members in contract.table_groups.items():
        positions = [order[name.lower()] for name in members]
        assert positions == sorted(positions), f"分组 {label} 未保持白名单顺序"


def test_dictionary_tables_whitelisted_with_usage(contract):
    from app.tools.query.guangdong_ops_source_contract import SOURCE_DICTIONARY_TABLES

    allowed = {name.lower() for name in contract.allowed_tables}
    assert len(SOURCE_DICTIONARY_TABLES) == 4
    for name, (name_cn, usage) in SOURCE_DICTIONARY_TABLES.items():
        assert name.lower() in allowed, f"业务字典表 {name} 应进入白名单"
        assert contract.table_guides[name.lower()] == name_cn
        assert contract.table_notes[name.lower()] == usage
    assert "DICTIONARYID = i.DICTIONARYID" in contract.table_notes["sys_datadictionaryitems"]
    assert "LIKE N'%关键词%'" in contract.table_notes["sup_rf_ruleitem"]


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


def test_table_notes_state_network_and_grain(contract):
    """表单类说明写明主网/组分网与粒度；网络按源表名判定，不能被策略类别带偏。"""
    assert "组分网表单" in contract.table_notes["sup_rf_common"]
    assert "主网表单" in contract.table_notes["rf_w_inspection"]
    grain = contract.table_notes["sup_rf_common"].split("组分网表单，", 1)[1].split("；", 1)[0]
    assert grain.startswith("一行 = 一次表单提交"), "登记的粒度应进入表级说明"
    assert contract.table_notes["sup_rf_common"].count("一行 = 一次表单提交") == 1, "粒度不应重复出现"


def test_schema_description_is_routing_only(contract):
    text = contract.schema_description
    assert len(text) < 2500, "工具描述只放路由，表清单走 describe_table 目录，不得内联"
    assert "常用表说明" not in text and "【周检表】" not in text
    for phrase in (
        "describe_table='tables'",
        "表单类型≠表名",
        "describe_table='forms'",
        "先查字典再查数据",
        "RF_RULEITEM",
        "SYS_DATADICTIONARYITEMS",
        "只允许 SELECT",
        "禁止改查本地副本兜底",
    ):
        assert phrase in text, f"工具描述缺少路由要点: {phrase}"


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
    assert "常用表说明" in tool.function_schema["description"]
    assert "describe_table='tables'" not in tool.function_schema["parameters"]["properties"]["describe_table"]["description"]

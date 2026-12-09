# -*- coding: utf-8 -*-
"""共享 SQL 工具的表目录（table_guides）机制测试。

- 无目录的部署零行为变化：describe_table='tables' 走未知表提示（倾倒白名单），
  SQL 非白名单表报错沿用校验器原文（含完整白名单）；
- 有目录的部署：'tables' 一次取全量表目录、单表 describe 带中文名、未知表/非白名单表
  报错给相近名并指向目录，不再倾倒整份白名单；
- SQLValidator.disallowed_tables 与白名单校验共用判定（CTE 名不计）。
"""
from __future__ import annotations

import asyncio
from typing import Optional

import pytest

from app.tools.query.execute_sql_query.tool import ExecuteOpsSQLQueryTool, OpsSQLContract
from app.utils.sql_validator import SQLValidator


def _guides_contract() -> OpsSQLContract:
    return OpsSQLContract(
        allowed_tables=["working_orders", "RF_W_INSPECTION", "sup_device"],
        schema_description="测试契约",
        table_notes={"working_orders": "工单主表；业务键：workingordercode。"},
        table_guides={"working_orders": "运维工单主表", "rf_w_inspection": "巡检记录表", "sup_device": "设备台账"},
        table_groups={"工单": ["working_orders"], "表单": ["RF_W_INSPECTION"]},
    )


@pytest.fixture(scope="module")
def default_tool() -> ExecuteOpsSQLQueryTool:
    return ExecuteOpsSQLQueryTool()


@pytest.fixture(scope="module")
def guided_tool() -> ExecuteOpsSQLQueryTool:
    return ExecuteOpsSQLQueryTool(contract=_guides_contract())


def test_validator_disallowed_tables_excludes_cte_names():
    validator = SQLValidator(max_limit=1000, allowed_tables=["working_orders"])
    sql = "WITH t AS (SELECT 1 AS x) SELECT * FROM t JOIN working_orders ON 1=1"
    assert validator.disallowed_tables(sql) == []
    assert validator.disallowed_tables("SELECT * FROM dbo.[not_whitelisted]") == ["not_whitelisted"]


def test_without_guides_tables_keyword_keeps_legacy_unknown_table_behaviour(default_tool):
    result = asyncio.run(default_tool.execute(describe_table="tables"))
    assert result["success"] is False
    assert "可用表:" in result["summary"], "无目录的部署沿用'倾倒白名单'的历史行为"
    description = default_tool.function_schema["parameters"]["properties"]["describe_table"]["description"]
    assert "describe_table='tables'" not in description


def test_without_guides_sql_unknown_table_keeps_validator_message(default_tool):
    result = asyncio.run(default_tool.execute(sql="SELECT TOP 5 * FROM dbo.not_whitelisted"))
    assert result["success"] is False
    assert "SQL验证失败" in result["summary"] and "允许的表:" in result["summary"]


def test_with_guides_tables_keyword_returns_full_index(guided_tool):
    result = asyncio.run(guided_tool.execute(describe_table="tables"))
    assert result == {
        "success": True,
        "mode": "table_index",
        "data": {
            "total": 3,
            "groups": [
                {"group": "工单", "count": 1, "tables": "working_orders=运维工单主表"},
                {"group": "表单", "count": 1, "tables": "RF_W_INSPECTION=巡检记录表"},
                {"group": "其他", "count": 1, "tables": "sup_device=设备台账"},
            ],
        },
        "summary": result["summary"],
    }
    assert "源库白名单共 3 张表" in result["summary"]
    assert "等号左侧是表名（SQL 中直接使用）" in result["summary"]


def test_with_guides_describe_param_and_header_announce_the_catalog(guided_tool):
    description = guided_tool.function_schema["parameters"]["properties"]["describe_table"]["description"]
    assert "'tables'" in description and "不要按命名惯例猜表名" in description


def test_with_guides_sql_unknown_table_gets_close_names_and_catalog_pointer(guided_tool):
    result = asyncio.run(guided_tool.execute(sql="SELECT TOP 5 * FROM dbo.working_order"))
    assert result["success"] is False
    assert "SQL验证失败: 表 'working_order' 不在白名单中。" in result["summary"]
    assert "相近表名：working_orders" in result["summary"]
    assert "describe_table='tables' 返回全部 3 张表目录" in result["summary"]
    assert "允许的表:" not in result["summary"], "不再把整份白名单倒进报错"


def test_with_guides_describe_unknown_table_lists_close_tables_and_names(guided_tool):
    result = asyncio.run(guided_tool.execute(describe_table="working_order"))
    assert result["success"] is False
    assert "相近表名：working_orders" in result["summary"]
    assert "describe_table='tables'" in result["summary"]


def test_with_guides_information_schema_rejection_names_the_default_database(guided_tool, default_tool):
    result = asyncio.run(guided_tool.execute(sql="SELECT * FROM information_schema.tables"))
    assert f"describe_table='白名单表名', database='{guided_tool.default_database}'" in result["summary"]
    assert "白名单表用 describe_table='tables'" in result["summary"]
    legacy = asyncio.run(default_tool.execute(sql="SELECT * FROM information_schema.tables"))
    assert "工具说明中列出的白名单表单" in legacy["summary"]


def test_with_guides_describe_existing_table_shows_chinese_name_and_note(guided_tool, monkeypatch):
    columns = [
        {"COLUMN_NAME": "WORKINGORDERCODE", "DATA_TYPE": "nvarchar", "CHARACTER_MAXIMUM_LENGTH": 50, "IS_NULLABLE": "YES"},
        {"COLUMN_NAME": "CREATETIME", "DATA_TYPE": "datetime", "CHARACTER_MAXIMUM_LENGTH": None, "IS_NULLABLE": "YES"},
    ]

    # 江苏侧 _execute_query 带可选 parameters 参数（共享测试在江苏分支的适配）
    def fake_query(sql: str, database: str, parameters: Optional[list] = None) -> list:
        if "INFORMATION_SCHEMA.TABLES" in sql:
            return [{"TABLE_SCHEMA": "dbo"}]
        if "INFORMATION_SCHEMA.COLUMNS" in sql:
            return columns
        return [{"WORKINGORDERCODE": "CH1", "CREATETIME": "2026-12-08 10:00:00"}]

    monkeypatch.setattr(guided_tool, "_execute_query", fake_query)
    result = asyncio.run(guided_tool.execute(describe_table="working_orders"))
    assert result["success"] is True
    assert result["summary"].startswith("表名: dbo.working_orders (数据库:")
    assert "\n中文名: 运维工单主表\n" in result["summary"]
    assert "业务键：workingordercode" in result["summary"]

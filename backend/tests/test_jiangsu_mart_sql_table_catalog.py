# -*- coding: utf-8 -*-
"""execute_jiangsu_mart_sql 表目录机制测试。

对齐共享 execute_sql_query 的 describe_table='tables' 机制（main bbf125e9）：

- 'tables' 一次返回全量白名单目录：mart/ods 分组、计数与契约中文速查；
- 未知表错误即目录：给相近表名（difflib）并指向 'tables'，不再倾倒整份白名单；
- SQL 引用非白名单表时，错误附相近表名与目录入口，模型同一轮可自纠。
"""
from __future__ import annotations

import asyncio

import pytest

from app.tools.query.jiangsu_ops_sql_query.tool import (
    MART_TABLES,
    ODS_TABLES,
    ExecuteJiangsuOpsSQLQueryTool,
)


@pytest.fixture()
def audit_calls(monkeypatch):
    calls = []

    async def _record(context, sql, row_count, status, error, truncated, duration_ms, **kwargs):
        calls.append({"status": status, "describe_table": kwargs.get("describe_table")})

    return calls, _record


@pytest.fixture()
def catalog_tool(monkeypatch, audit_calls):
    calls, recorder = audit_calls
    tool = ExecuteJiangsuOpsSQLQueryTool()
    monkeypatch.setattr(tool, "_audit", recorder)
    return tool, calls


async def test_tables_index_returns_full_catalog(catalog_tool):
    tool, calls = catalog_tool
    result = await tool.execute(context=None, describe_table="tables")

    assert result["success"] is True
    assert result["data"]["jiangsu_mart"]["count"] == len(MART_TABLES)
    assert result["data"]["jiangsu_ods"]["count"] == len(ODS_TABLES)
    mart_block = result["data"]["jiangsu_mart"]["tables"]
    ods_block = result["data"]["jiangsu_ods"]["tables"]
    # 目录带契约中文速查（mart 取「（说明）」、ODS 取「：说明」首段）
    assert "mart_work_order_analysis（一行" in mart_block
    assert "alm_rule（告警规则配置）" in ods_block
    assert f"共 {len(MART_TABLES) + len(ODS_TABLES)} 张表" in result["summary"]
    assert calls and calls[0] == {"status": "ok", "describe_table": "tables"}


async def test_tables_index_accepts_chinese_keyword(catalog_tool):
    tool, _ = catalog_tool
    result = await tool.execute(context=None, describe_table="表目录")

    assert result["success"] is True
    assert result["data"]["jiangsu_mart"]["count"] == len(MART_TABLES)


async def test_unknown_table_suggests_close_match_and_catalog(catalog_tool):
    tool, calls = catalog_tool
    result = await tool.execute(context=None, describe_table="mart_work_order_analysi")

    assert result["success"] is False
    assert "相近表名: mart_work_order_analysis" in result["summary"]
    assert "describe_table='tables'" in result["summary"]
    # 不再倾倒整份白名单
    assert "允许:" not in result["summary"]
    assert calls[0]["status"] == "rejected"


async def test_disallowed_table_in_sql_gets_catalog_hint(catalog_tool, monkeypatch):
    tool, calls = catalog_tool
    result = await tool.execute(
        context=None, sql="SELECT * FROM mart_wrk_order_analysis LIMIT 10"
    )

    assert result["success"] is False
    assert "SQL验证失败" in result["summary"]
    assert "非白名单表: mart_wrk_order_analysis" in result["summary"]
    assert "mart_work_order_analysis" in result["summary"]
    assert "describe_table='tables'" in result["summary"]
    assert calls[0]["status"] == "rejected"

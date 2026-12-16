# -*- coding: utf-8 -*-
"""江苏源库直查 provider 单元测试；禁止真实 ODBC/PG 连接。"""
from __future__ import annotations

import asyncio
import copy
import importlib
import json
import re
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pyodbc
import pytest

from app.tools.query import jiangsu_ops_source_contract as source_module
from app.tools.query.jiangsu_ops_source_contract import (
    JiangsuSourceContractError,
    JiangsuSourceSQLQueryTool,
    build_jiangsu_ops_contract,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = (
    REPO_ROOT
    / "projects"
    / "jiangsu-ops"
    / "data-ops"
    / "sync"
    / "generated"
    / "access_policy.json"
)


class _NeverConnectedSettings:
    """共享基线初始化需要配置对象，但任何值都不应成为江苏路由依据。"""

    ops_sqlserver_configured = True
    ops_sqlserver_database = "shared_default_must_not_leak"
    ops_sqlserver_connection_string = "DRIVER=mock;DATABASE=shared_default_must_not_leak"
    sqlserver_connection_string = "DRIVER=mock;DATABASE=shared_default_must_not_leak"
    sqlserver_query_timeout_seconds = 60
    sqlserver_query_max_concurrency = 2
    sqlserver_query_acquire_timeout_seconds = 30


@pytest.fixture(autouse=True)
def _block_connections_and_shared_defaults(monkeypatch):
    settings_module = importlib.import_module("config.settings")

    monkeypatch.setattr(settings_module, "Settings", _NeverConnectedSettings)
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setattr(
        pyodbc,
        "connect",
        Mock(side_effect=AssertionError("测试禁止真实 ODBC 连接")),
    )
    monkeypatch.setattr(
        source_module.asyncpg,
        "connect",
        AsyncMock(side_effect=AssertionError("未 mock 的 PG 审计连接")),
    )


@pytest.fixture
def audit_connection(monkeypatch):
    connection = SimpleNamespace(execute=AsyncMock(), close=AsyncMock())
    connect = AsyncMock(return_value=connection)
    monkeypatch.setenv("DATABASE_URL", "postgresql://audit.invalid/test")
    monkeypatch.setattr(source_module.asyncpg, "connect", connect)
    return connection, connect


def _synthetic_policy() -> dict:
    """逻辑门禁 fixture；这些名称是测试合成表，不是生产映射。"""
    tables = {
        "big_opa": {
            "policy": "source_only",
            "origin": "sql_server",
            "source_db": "opa_product_data",
            "source_table": "dbo.Big_Opa",
            "business_keys": ["order_id"],
            "time_fields": ["created_at"],
            "requires_filter": True,
            "category": "synthetic_large_fact",
            "note": "合成大表注记",
        },
        "air_fact": {
            "policy": "hybrid",
            "origin": "sql_server",
            # 明确覆盖江苏新增的 source_database 别名。
            "source_database": "air_province_data",
            "source_table": "dbo.Air_Fact",
            "business_keys": ["air_id"],
            "time_fields": ["air_time"],
            "category": "synthetic_air_fact",
            "note": "合成空气库注记",
        },
        "bsd_fact": {
            "policy": "source_only",
            "origin": "sql_server",
            "source_db": "air_province_bsd",
            "source_table": "dbo.Bsd_Fact",
            "business_keys": ["bsd_id"],
            "time_fields": [],
            "category": "synthetic_bsd_fact",
            "note": "合成 BSD 注记",
        },
        "small_dict": {
            "policy": "hybrid",
            "origin": "sql_server",
            "source_db": "opa_product_data",
            "source_table": "dbo.Small_Dict",
            "business_keys": ["code"],
            "time_fields": [],
            "category": "synthetic_dictionary",
            "note": "未标记的小字典",
        },
        "local_model": {
            "policy": "local_derived",
            "origin": "local_dbt",
            "source_db": None,
            "source_table": None,
            "category": "local",
        },
        "observed_values": {
            "policy": "observation_history",
            "origin": "sql_server",
            "source_db": "air_province_data",
            "source_table": "dbo.Observed_Values",
            "category": "observation",
        },
        "station_shard": {
            "policy": "source_only",
            "origin": "sql_server",
            "source_db": "air_province_data",
            "source_table": "dbo.alarmlog_2026_3001a",
            "category": "station_alarm_shard",
        },
        "annual_shard": {
            "policy": "source_only",
            "origin": "sql_server",
            "source_db": "air_province_data",
            "source_table": "dbo.qc_his_run_log_result_2026",
            "category": "annual_qc",
        },
    }
    return {
        "schema_version": 1,
        "project": "jiangsu-ops",
        "tables": tables,
        "source_query_whitelist": list(tables),
    }


def _build_synthetic(monkeypatch, policy: dict | None = None):
    selected = copy.deepcopy(policy or _synthetic_policy())
    monkeypatch.setattr(source_module, "_load_policy", lambda: copy.deepcopy(selected))
    return build_jiangsu_ops_contract()


def _make_synthetic_tool(monkeypatch, policy: dict | None = None):
    contract = _build_synthetic(monkeypatch, policy)
    return JiangsuSourceSQLQueryTool(contract=contract)


def _stub_query(tool, rows):
    execute_query = Mock(return_value=rows)
    tool._execute_query = execute_query
    tool._build_data_shape = AsyncMock(return_value={})
    return execute_query


def test_actual_policy_builds_exact_three_database_contract():
    policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    contract = build_jiangsu_ops_contract()

    expected = {}
    for logical in policy["source_query_whitelist"]:
        entry = policy["tables"][logical]
        if entry.get("policy") not in {"source_only", "hybrid"}:
            continue
        if entry.get("origin") != "sql_server":
            continue
        source = entry["source_table"].split(".")[-1]
        if "shard" in str(entry.get("category", "")).casefold():
            continue
        if re.fullmatch(r"(?:alarmlog|integrated_h)_\d{4}_\d{4}[a-z]", source, re.IGNORECASE):
            continue
        expected[source.casefold()] = entry.get("source_db") or entry.get("source_database")

    assert expected, "实际策略必须包含源库直查表"
    assert contract.table_routes == expected
    assert set(contract.allowed_databases) == {
        "opa_product_data",
        "air_province_data",
        "air_province_bsd",
    }
    assert contract.default_database == next(iter(expected.values()))
    assert {name.casefold() for name in contract.allowed_tables} == set(expected)
    assert "AirPollutionAnalysis" not in contract.allowed_databases
    assert "XcAiDb" not in contract.allowed_databases


def test_actual_policy_notes_and_shard_exclusion():
    policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    contract = build_jiangsu_ops_contract()
    for key, entry in contract.table_entries.items():
        note = contract.table_notes[key]
        assert f"策略：{entry['policy']}" in note
        assert "业务键：" in note
        assert "时间字段：" in note
        assert "注释：" in note

    allowed = set(contract.table_routes)
    for logical, entry in policy["tables"].items():
        if entry.get("policy") == "observation_history" and entry.get("source_table"):
            assert entry["source_table"].split(".")[-1].casefold() not in allowed
        if "shard" in str(entry.get("category", "")).casefold():
            assert logical.casefold() not in allowed


def test_actual_year_tables_and_new_hybrid_tables_remain_whitelisted():
    contract = build_jiangsu_ops_contract()
    expected_hybrid = {
        "qc_his_result_2026",
        "qc_his_air_data_result_2026",
        "qc_his_run_log_result_2026",
        "qc_his_task_status_result_2026",
        "mot_alarm",
        "pw_task",
        "qc_task",
        "qa_standardmaterialstorage",
    }
    for table in expected_hybrid:
        assert table in contract.table_routes, f"年度非分片/hybrid 表被误排除: {table}"
        assert contract.table_entries[table]["policy"] == "hybrid"


def test_policy_load_failure_is_fail_closed(monkeypatch):
    monkeypatch.setattr(
        source_module,
        "_load_policy",
        Mock(side_effect=JiangsuSourceContractError("policy missing")),
    )
    with pytest.raises(JiangsuSourceContractError, match="policy missing"):
        build_jiangsu_ops_contract()


def test_synthetic_whitelist_excludes_local_observation_and_shards(monkeypatch):
    contract = _build_synthetic(monkeypatch)
    assert set(contract.table_routes) == {
        "big_opa", "air_fact", "bsd_fact", "small_dict", "qc_his_run_log_result_2026"
    }
    assert "working_orders" not in contract.table_routes, "不得回退共享 OPS_SQL_TABLES"
    assert contract.table_routes["air_fact"] == "air_province_data"
    note = contract.table_notes["big_opa"]
    assert "source_only" in note
    assert "order_id" in note
    assert "created_at" in note
    assert "合成大表注记" in note


@pytest.mark.parametrize(
    "mutate, match",
    [
        (
            lambda p: p["tables"]["big_opa"].update(source_db=None, source_database=None),
            "source_db",
        ),
        (
            lambda p: p["tables"]["air_fact"].update(
                source_database="air_province_data", source_table="dbo.Big_Opa"
            ),
            "路由歧义",
        ),
        (
            lambda p: p["tables"]["big_opa"].update(source_table="dbo.Bad;Name"),
            "合法 SQL Server 标识符",
        ),
        (
            lambda p: p["tables"]["big_opa"].update(source_db="AirPollutionAnalysis"),
            "未支持",
        ),
        (
            lambda p: p["tables"]["big_opa"].update(source_database="air_province_data"),
            "映射冲突",
        ),
        (
            lambda p: p["tables"].pop("big_opa"),
            "未登记",
        ),
    ],
)
def test_invalid_source_mapping_fails_loudly(monkeypatch, mutate, match):
    policy = _synthetic_policy()
    mutate(policy)
    with pytest.raises(JiangsuSourceContractError, match=match):
        _build_synthetic(monkeypatch, policy)


def test_filter_flag_without_budget_fields_fails_closed(monkeypatch):
    policy = _synthetic_policy()
    policy["tables"]["big_opa"]["business_keys"] = []
    policy["tables"]["big_opa"]["time_fields"] = []
    with pytest.raises(JiangsuSourceContractError, match="requires_filter"):
        _build_synthetic(monkeypatch, policy)


def test_database_schema_uses_policy_not_shared_default(monkeypatch):
    tool = _make_synthetic_tool(monkeypatch)
    database_schema = tool.function_schema["parameters"]["properties"]["database"]
    assert set(database_schema["enum"]) == {
        "opa_product_data",
        "air_province_data",
        "air_province_bsd",
    }
    assert tool.default_database == "opa_product_data"
    assert tool.tool_name == "execute_ops_sql_query"
    assert "shared_default_must_not_leak" not in json.dumps(database_schema)
    connection_string = tool._get_connection_string("air_province_data")
    assert "DATABASE=air_province_data" in connection_string
    assert "shared_default_must_not_leak" not in connection_string


@pytest.mark.asyncio
async def test_registration_without_ops_credentials_but_execution_fails_without_any_connection(
    monkeypatch, audit_connection
):
    class _MissingOpsSettings(_NeverConnectedSettings):
        ops_sqlserver_configured = False

        @property
        def ops_sqlserver_connection_string(self):
            raise AssertionError("未配置时不得读取或构造 OPS 连接串")

    settings_module = importlib.import_module("config.settings")
    monkeypatch.setattr(settings_module, "Settings", _MissingOpsSettings)
    connection, connect = audit_connection
    # 构造/无条件注册只加载策略和 schema，不需要真实 OPS 凭据。
    tool = _make_synthetic_tool(monkeypatch)
    execute_query = _stub_query(tool, [])
    result = await tool.execute(sql="SELECT code FROM Small_Dict")
    assert result["success"] is False
    assert "OPS_SQLSERVER_HOST" in result["summary"]
    assert "不会回退通用 SQLSERVER" in result["summary"]
    assert result["metadata"]["coverage_status"] == "failed"
    execute_query.assert_not_called()
    pyodbc.connect.assert_not_called()
    connect.assert_not_awaited()
    with pytest.raises(ValueError, match="OPS_SQLSERVER_HOST"):
        tool._get_connection_string("opa_product_data")
    pyodbc.connect.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql, expected_database",
    [
        ("SELECT order_id FROM Big_Opa WHERE order_id=1", "opa_product_data"),
        ("SELECT air_id FROM DBO.AIR_FACT", "air_province_data"),
        ("SELECT bsd_id FROM [dbo].[BSD_FACT]", "air_province_bsd"),
    ],
)
async def test_sql_auto_routes_to_all_three_databases(
    monkeypatch, sql, expected_database
):
    tool = _make_synthetic_tool(monkeypatch)
    execute_query = _stub_query(tool, [])
    result = await tool.execute(sql=sql)
    assert result["success"] is True
    assert execute_query.call_args.args[1] == expected_database
    assert result["metadata"]["database"] == expected_database
    assert result["metadata"]["data_source"] == f"source_sqlserver:{expected_database}"


@pytest.mark.asyncio
async def test_actual_policy_routes_real_tables_without_odbc():
    tool = JiangsuSourceSQLQueryTool()
    execute_query = _stub_query(tool, [])
    cases = (
        ("SELECT id FROM dbo.mtc_WorkingOrder WHERE id=1", "opa_product_data"),
        ("SELECT id FROM DBO.QC_ARRANGERESULT WHERE id=1", "air_province_data"),
        ("SELECT id FROM [dbo].[BSD_SUPPLY] WHERE id=1", "air_province_bsd"),
    )
    for sql, expected_database in cases:
        result = await tool.execute(sql=sql)
        assert result["success"] is True
        assert execute_query.call_args.args[1] == expected_database


@pytest.mark.asyncio
async def test_no_table_expression_uses_policy_default(monkeypatch):
    tool = _make_synthetic_tool(monkeypatch)
    execute_query = _stub_query(tool, [])
    result = await tool.execute(sql="SELECT 1 AS n")
    assert result["success"] is True
    assert execute_query.call_args.args[1] == "opa_product_data"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql, database, match",
    [
        (
            "SELECT 1 FROM Big_Opa b JOIN Air_Fact a ON b.order_id=a.air_id",
            None,
            "多个江苏源库",
        ),
        (
            "SELECT order_id FROM opa_product_data.dbo.Big_Opa WHERE order_id=1",
            None,
            "三段式",
        ),
        (
            "SELECT order_id FROM Big_Opa WHERE order_id=1",
            "air_province_data",
            "不一致",
        ),
        (
            "SELECT order_id FROM Big_Opa WHERE order_id=1",
            "AirPollutionAnalysis",
            "不支持的数据库",
        ),
        ("SELECT * FROM Not_Registered", None, "不在江苏源库直查白名单"),
        (
            "SELECT * FROM information_schema.tables",
            None,
            "information_schema",
        ),
    ],
)
async def test_cross_database_wrong_database_and_non_whitelist_are_rejected(
    monkeypatch, sql, database, match
):
    tool = _make_synthetic_tool(monkeypatch)
    execute_query = _stub_query(tool, [])
    result = await tool.execute(sql=sql, database=database)
    assert result["success"] is False
    assert match in result["summary"]
    assert result["metadata"]["coverage_status"] == "failed"
    execute_query.assert_not_called()


@pytest.mark.asyncio
async def test_describe_tables_is_compact_index_without_source_access(monkeypatch):
    tool = _make_synthetic_tool(monkeypatch)
    execute_query = _stub_query(tool, [])
    result = await tool.execute(describe_table="TABLES")
    assert result["success"] is True
    assert set(result["data"]["groups"]) == {
        "opa_product_data",
        "air_province_data",
        "air_province_bsd",
    }
    for items in result["data"]["groups"].values():
        for item in items:
            assert set(item) == {"table", "policy", "description"}
            assert item["description"]
    assert result["data"]["table_count"] == 5
    assert result["metadata"]["coverage_status"] == "complete"
    assert result["metadata"]["data_source"] == "jiangsu_access_policy"
    execute_query.assert_not_called()


@pytest.mark.asyncio
async def test_real_describe_returns_columns_and_never_sample_rows(monkeypatch):
    tool = _make_synthetic_tool(monkeypatch)
    columns = [
        {
            "COLUMN_NAME": "code",
            "DATA_TYPE": "nvarchar",
            "CHARACTER_MAXIMUM_LENGTH": 50,
            "IS_NULLABLE": "NO",
            "COLUMN_DEFAULT": None,
            "TABLE_SCHEMA": "dbo",
            "UNEXPECTED_EXTRA": "must not leak",
        }
    ]
    execute_query = _stub_query(tool, columns)
    result = await tool.execute(describe_table="DBO.SMALL_DICT")
    assert result["success"] is True
    assert result["data"]["table_name"] == "Small_Dict"
    assert result["data"]["database"] == "opa_product_data"
    assert result["data"]["columns"][0]["COLUMN_NAME"] == "code"
    assert "UNEXPECTED_EXTRA" not in result["data"]["columns"][0]
    assert "sample_data" not in result["data"]
    assert "数据样例" not in result["summary"]
    assert execute_query.call_count == 1, "不允许基线第二次 TOP 1 样例查询"
    metadata_sql = execute_query.call_args.args[0]
    assert "INFORMATION_SCHEMA.COLUMNS" in metadata_sql
    assert "TOP" not in metadata_sql.upper()


@pytest.mark.asyncio
async def test_describe_wrong_database_is_rejected_before_source_access(monkeypatch):
    tool = _make_synthetic_tool(monkeypatch)
    execute_query = _stub_query(tool, [])
    result = await tool.execute(describe_table="small_dict", database="air_province_bsd")
    assert result["success"] is False
    assert "不一致" in result["summary"]
    execute_query.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM Big_Opa",
        "SELECT * FROM Big_Opa WHERE unrelated=1",
        "SELECT * FROM Big_Opa WHERE note='order_id'",
        "SELECT * FROM Big_Opa b WHERE x.created_at >= '2026-01-01'",
    ],
)
async def test_large_table_budget_rejection_is_self_healing(monkeypatch, sql):
    tool = _make_synthetic_tool(monkeypatch)
    execute_query = _stub_query(tool, [])
    result = await tool.execute(sql=sql)
    assert result["success"] is False
    assert "必须过滤" in result["summary"]
    assert "order_id" in result["summary"]
    assert "created_at" in result["summary"]
    assert "WHERE" in result["summary"]
    execute_query.assert_not_called()


@pytest.mark.asyncio
async def test_query_requires_filter_alias_is_enforced(monkeypatch):
    policy = _synthetic_policy()
    policy["tables"]["big_opa"].pop("requires_filter")
    policy["tables"]["big_opa"]["query_requires_filter"] = True
    tool = _make_synthetic_tool(monkeypatch, policy)
    execute_query = _stub_query(tool, [])
    result = await tool.execute(sql="SELECT * FROM Big_Opa")
    assert result["success"] is False
    assert "必须过滤" in result["summary"]
    execute_query.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM Big_Opa WHERE order_id=7",
        "SELECT * FROM Big_Opa b WHERE b.created_at >= '2026-01-01' AND b.created_at < '2026-02-01'",
        "SELECT * FROM Small_Dict",
    ],
)
async def test_budget_allows_key_time_filter_and_unmarked_small_dictionary(monkeypatch, sql):
    tool = _make_synthetic_tool(monkeypatch)
    execute_query = _stub_query(tool, [])
    result = await tool.execute(sql=sql)
    assert result["success"] is True, result["summary"]
    assert execute_query.call_count == 1


@pytest.mark.asyncio
async def test_persistent_audit_has_existing_columns_session_sources_and_sql_cap(
    monkeypatch, audit_connection
):
    connection, connect = audit_connection
    tool = _make_synthetic_tool(monkeypatch)
    _stub_query(tool, [{"code": "row-body-must-not-be-audited"}])
    context = SimpleNamespace(user_id="user-1", agent_mode="ops", session_id="session-1")
    sql = "SELECT code FROM Small_Dict" + " " * 5000
    result = await tool.execute(context=context, sql=sql)
    assert result["success"] is True
    connect.assert_awaited_once()
    connection.execute.assert_awaited_once()
    call = connection.execute.await_args
    insert_sql = call.args[0]
    for column in (
        "user_id", "agent_mode", "tool", "dataset", "params", "rows_returned",
        "truncated", "duration_ms", "error",
    ):
        assert column in insert_sql
    assert "jiangsu_sync.query_audit" in insert_sql
    values = call.args[1:]
    assert values[0:4] == (
        "user-1",
        "ops",
        "execute_ops_sql_query",
        "source_sqlserver:opa_product_data",
    )
    params = json.loads(values[4])
    assert params["session_id"] == "session-1"
    assert params["source_tables"] == ["dbo.Small_Dict"]
    assert len(params["sql"]) == 4000
    assert "row-body-must-not-be-audited" not in values[4]
    assert values[5] == 1
    assert values[6] is False
    assert isinstance(values[7], int)
    assert values[8] is None
    connection.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_audit_failure_does_not_swallow_query_result(monkeypatch, audit_connection):
    connection, _ = audit_connection
    connection.execute.side_effect = RuntimeError("audit unavailable")
    tool = _make_synthetic_tool(monkeypatch)
    _stub_query(tool, [{"code": "ok"}])
    result = await tool.execute(sql="SELECT code FROM Small_Dict")
    assert result["success"] is True
    assert result["data"] == [{"code": "ok"}]
    assert result["metadata"]["coverage_status"] == "complete"


@pytest.mark.asyncio
async def test_empty_success_metadata_is_complete_and_distinct_from_failure(
    monkeypatch, audit_connection
):
    connection, _ = audit_connection
    tool = _make_synthetic_tool(monkeypatch)
    _stub_query(tool, [])
    result = await tool.execute(sql="SELECT code FROM Small_Dict")
    assert result["success"] is True
    metadata = result["metadata"]
    assert metadata["data_source"] == "source_sqlserver:opa_product_data"
    assert metadata["database"] == "opa_product_data"
    assert metadata["row_count"] == 0
    assert metadata["truncated"] is False
    assert metadata["coverage_status"] == "complete"
    assert metadata["queried_at"]
    assert metadata["source_tables"] == ["dbo.Small_Dict"]

    tool._execute_query.side_effect = RuntimeError("source unavailable")
    failed = await tool.execute(sql="SELECT code FROM Small_Dict")
    assert failed["success"] is False
    assert failed["metadata"]["coverage_status"] == "failed"
    assert failed["metadata"]["row_count"] == 0
    # 模型可见文案沿用共享层；已知原因由 error 字段和审计保留，不随文案收敛丢失
    assert "无法确认是否有匹配记录" in failed["summary"]
    assert failed["error"] == "RuntimeError: source unavailable"
    assert failed["data"] is None
    assert connection.execute.await_args.args[9] == "RuntimeError: source unavailable"


@pytest.mark.asyncio
async def test_concurrent_failures_keep_their_own_reason(monkeypatch):
    """工具是全局单例：并发查询的失败原因按调用隔离，并且进入审计前脱敏。"""
    tool = _make_synthetic_tool(monkeypatch)
    tool._build_data_shape = AsyncMock(return_value={})
    started = {key: threading.Event() for key in ("opa", "bsd")}
    release = {key: threading.Event() for key in ("opa", "bsd")}

    def failing(sql, database, parameters=None):
        key = "opa" if database == "opa_product_data" else "bsd"
        started[key].set()
        release[key].wait(timeout=10)
        raise RuntimeError(f"{key} unavailable; PWD=secret-value")

    tool._execute_query = failing
    queries = [
        asyncio.create_task(tool.execute(sql="SELECT * FROM Big_Opa WHERE order_id=7")),
        asyncio.create_task(tool.execute(sql="SELECT * FROM Bsd_Fact")),
    ]
    await asyncio.to_thread(started["opa"].wait, 10)
    await asyncio.to_thread(started["bsd"].wait, 10)
    release["bsd"].set()
    await asyncio.to_thread(release["opa"].wait, 10)
    release["opa"].set()

    opa_result, bsd_result = await asyncio.gather(*queries)
    assert opa_result["error"].startswith("RuntimeError: opa unavailable")
    assert bsd_result["error"].startswith("RuntimeError: bsd unavailable")
    assert "PWD=<redacted>" in opa_result["error"]
    assert "secret-value" not in opa_result["error"]


@pytest.mark.asyncio
async def test_structlog_started_finished_and_failed_events(monkeypatch):
    events = Mock()
    monkeypatch.setattr(source_module, "logger", events)
    tool = _make_synthetic_tool(monkeypatch)
    execute_query = _stub_query(tool, [])
    success = await tool.execute(sql="SELECT code FROM Small_Dict")
    assert success["success"] is True
    names = [call.args[0] for call in events.info.call_args_list]
    assert "jiangsu_source_query_started" in names
    assert "jiangsu_source_query_finished" in names

    execute_query.side_effect = RuntimeError("boom")
    failed = await tool.execute(sql="SELECT code FROM Small_Dict")
    assert failed["success"] is False
    assert any(
        call.args[0] == "jiangsu_source_query_failed"
        for call in events.warning.call_args_list
    )
    for call in events.info.call_args_list + events.warning.call_args_list:
        if call.args and call.args[0].startswith("jiangsu_source_query_"):
            assert "sql" not in call.kwargs
            assert "data" not in call.kwargs


@pytest.mark.asyncio
async def test_describe_missing_columns_is_explicit_failure_not_ods_fallback(monkeypatch):
    tool = _make_synthetic_tool(monkeypatch)
    execute_query = _stub_query(tool, [])
    result = await tool.execute(describe_table="small_dict")
    assert result["success"] is False
    assert result["metadata"]["coverage_status"] == "failed"
    assert "不会回退本地 ODS" in result["summary"]
    assert execute_query.call_count == 1


def test_year_suffixed_qc_table_is_not_misclassified_as_shard(monkeypatch):
    policy = _synthetic_policy()
    policy["tables"]["annual_shard"]["category"] = "source_fact_with_local_models"
    contract = _build_synthetic(monkeypatch, policy)
    assert "qc_his_run_log_result_2026" in contract.table_routes
    assert re.fullmatch(r"[a-z_][a-z0-9_]*", "small_dict")

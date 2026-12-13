"""execute_sql_query 的 _build_data_shape：离事件循环执行、schema 过滤、跨库缓存隔离。"""

import json
import threading
from types import SimpleNamespace

import pytest

from app.tools.query.execute_sql_query.tool import BaseSQLQueryTool


def make_tool():
    tool = BaseSQLQueryTool.__new__(BaseSQLQueryTool)
    tool.tool_name = "execute_sql_query"
    tool._table_types_cache = {}
    tool.sql_validator = SimpleNamespace(extract_tables=lambda sql: ["dbo.station_info"])
    return tool


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "status"),
    [([], "empty"), ([{"count": 0}], "success"), ([{"avg": None}], "success")],
)
async def test_sqlserver_result_reaches_model_and_progress_check(tmp_path, rows, status):
    from app.agent.memory.session_memory import SessionMemory
    from app.agent.runtime.agent_runtime import _round_progress
    from app.agent.tool_adapter import _standardize_tool_result

    tool = make_tool()
    tool.allow_information_schema_sql = True
    tool.sql_validator.max_limit = 1000
    tool.sql_validator.normalize_sql = lambda sql: sql
    tool.sql_validator.validate = lambda sql: (True, "")
    tool._execute_query = lambda sql, database: (
        [] if "INFORMATION_SCHEMA" in sql.upper() else rows
    )

    sql = "SELECT Aqi FROM dbo.station_info"
    raw = await tool._execute_sql_query(sql, "XcAiDb", 100, None)
    result = _standardize_tool_result(tool.tool_name, raw, 0.1)
    record = {
        "tool_name": tool.tool_name, "tool_use_id": "toolu_1",
        "tool_input": {"sql": sql}, "result": result,
    }
    session = SessionMemory("query-result", base_dir=tmp_path)
    session.add_user_message("查询监测数据")
    session.add_streaming_tool_results([record])
    content = json.loads(session.get_messages_for_llm()[-1]["content"][0]["content"])

    assert (content["status"], content["success"], content["data"]) == (status, True, rows)
    assert f"匹配 {len(rows)} 条" in content["summary"]
    progress, _ = _round_progress([record], None)
    assert progress is (status == "success")


@pytest.mark.asyncio
async def test_build_data_shape_queries_information_schema_off_event_loop():
    tool = make_tool()
    worker_threads = set()
    captured_sql = []

    def fake_execute_query(sql, database):
        worker_threads.add(threading.current_thread())
        captured_sql.append((sql, database))
        return [{"COLUMN_NAME": "Aqi", "DATA_TYPE": "float"}]

    tool._execute_query = fake_execute_query

    shape = await tool._build_data_shape(
        [{"Aqi": 72.0}], "SELECT Aqi FROM dbo.station_info", "AirPollutionAnalysis"
    )

    assert shape["source"] == "db"
    assert shape["columns"] == [{"name": "Aqi", "type": "float"}]
    assert shape["row_count"] == 1
    # schema 过滤：显式 dbo 前缀落到 TABLE_SCHEMA 条件
    sql, database = captured_sql[0]
    assert "TABLE_SCHEMA = 'dbo'" in sql
    assert "TABLE_NAME = 'station_info'" in sql
    assert database == "AirPollutionAnalysis"
    # 元数据查询必须离开事件循环线程（与主查询同为 to_thread 路径）
    assert worker_threads
    assert threading.current_thread() not in worker_threads


@pytest.mark.asyncio
async def test_build_data_shape_caches_per_database_not_per_table_name():
    tool = make_tool()
    captured = []
    type_sets = {
        "XcAiDb": [{"COLUMN_NAME": "Aqi", "DATA_TYPE": "decimal"}],
        "AirPollutionAnalysis": [{"COLUMN_NAME": "Aqi", "DATA_TYPE": "float"}],
    }

    def fake_execute_query(sql, database):
        captured.append(database)
        return type_sets[database]

    tool._execute_query = fake_execute_query

    shape_xcai = await tool._build_data_shape([{"Aqi": 1}], "SELECT Aqi FROM dbo.station_info", "XcAiDb")
    shape_air = await tool._build_data_shape([{"Aqi": 1}], "SELECT Aqi FROM dbo.station_info", "AirPollutionAnalysis")

    # 同名表分属两库：不得复用缓存，各自拿到本库列类型
    assert captured == ["XcAiDb", "AirPollutionAnalysis"]
    assert shape_xcai["columns"] == [{"name": "Aqi", "type": "decimal"}]
    assert shape_air["columns"] == [{"name": "Aqi", "type": "float"}]

    # 同库二次查询命中缓存，不再触发元数据查询
    await tool._build_data_shape([{"Aqi": 1}], "SELECT Aqi FROM dbo.station_info", "XcAiDb")
    assert captured == ["XcAiDb", "AirPollutionAnalysis"]


@pytest.mark.asyncio
async def test_build_data_shape_failure_falls_back_to_inferred():
    tool = make_tool()

    def failing_execute_query(sql, database):
        raise RuntimeError("network unreachable")

    tool._execute_query = failing_execute_query

    shape = await tool._build_data_shape([{"Aqi": 72.0}], "SELECT Aqi FROM dbo.station_info", "XcAiDb")
    assert shape["source"] == "inferred"
    assert shape["columns"] == [{"name": "Aqi", "type": "float"}]
    # 失败结果同样缓存，避免反复重试拖垮事件循环
    assert tool._table_types_cache["XcAiDb|dbo.station_info"] == {}

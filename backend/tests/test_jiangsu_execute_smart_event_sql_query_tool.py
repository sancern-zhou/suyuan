import pytest

from app.tools.jiangsu.execute_smart_event_sql_query.tool import (
    SMART_EVENT_SQL_TABLES,
    ExecuteSmartEventSQLQueryTool,
)


def _enable_db(monkeypatch, enabled=True):
    monkeypatch.setattr(
        "app.services.jiangsu_smart_event_db.smart_event_db_enabled", lambda: enabled
    )


def _patch_run(monkeypatch, rows, captured=None):
    async def fake_run(sql, params=None):
        if captured is not None:
            captured["sql"] = sql
            captured["params"] = params
        return rows

    monkeypatch.setattr(ExecuteSmartEventSQLQueryTool, "_run_sql", staticmethod(fake_run))


def test_schema_injects_event_center_tables_and_guidance():
    schema = ExecuteSmartEventSQLQueryTool().function_schema

    assert schema["name"] == "execute_smart_event_sql_query"
    assert set(schema["parameters"]["properties"]) == {"describe_table", "sql", "limit"}
    description = schema["description"]
    for table in SMART_EVENT_SQL_TABLES:
        assert table in description
    # 归并口径与状态滞后提醒必须注入，避免按事件行数误当原始告警数。
    assert "merged_alarm_ids" in description
    assert "task_reviews" in description


@pytest.mark.asyncio
async def test_rejects_non_whitelisted_table(monkeypatch):
    _enable_db(monkeypatch)
    _patch_run(monkeypatch, [{"n": 1}])

    result = await ExecuteSmartEventSQLQueryTool().execute(sql="SELECT * FROM base_device")

    assert result["success"] is False
    assert "白名单" in result["summary"]


@pytest.mark.asyncio
async def test_rejects_information_schema_discovery(monkeypatch):
    _enable_db(monkeypatch)
    _patch_run(monkeypatch, [])

    result = await ExecuteSmartEventSQLQueryTool().execute(
        sql="SELECT table_name FROM information_schema.tables"
    )

    assert result["success"] is False
    assert "information_schema" in result["summary"]


@pytest.mark.asyncio
async def test_rejects_write_statement(monkeypatch):
    _enable_db(monkeypatch)
    _patch_run(monkeypatch, [])

    result = await ExecuteSmartEventSQLQueryTool().execute(sql="DELETE FROM smart_events")

    assert result["success"] is False
    assert "SELECT" in result["summary"]


@pytest.mark.asyncio
async def test_appends_limit_and_returns_rows(monkeypatch):
    _enable_db(monkeypatch)
    captured = {}
    _patch_run(monkeypatch, [{"event_id": "e1", "site_name": "江宁站"}], captured)

    result = await ExecuteSmartEventSQLQueryTool().execute(
        sql="SELECT event_id, site_name FROM smart_events WHERE site_name = '江宁站'",
        limit=30,
    )

    assert result["success"] is True
    assert result["count"] == 1
    assert result["data"][0]["event_id"] == "e1"
    assert "LIMIT 30" in captured["sql"]


@pytest.mark.asyncio
async def test_describe_table_returns_whitelisted_columns(monkeypatch):
    _enable_db(monkeypatch)
    _patch_run(
        monkeypatch,
        [
            {"column_name": "event_id", "data_type": "character varying", "is_nullable": "NO"},
            {"column_name": "data", "data_type": "jsonb", "is_nullable": "NO"},
        ],
    )

    result = await ExecuteSmartEventSQLQueryTool().execute(describe_table="smart_events")

    assert (result["status"], result["success"]) == ("success", True)
    assert result["data"]["table_name"] == "smart_events"
    assert "event_id" in result["summary"]


@pytest.mark.asyncio
async def test_describe_table_rejects_unknown_table(monkeypatch):
    _enable_db(monkeypatch)

    result = await ExecuteSmartEventSQLQueryTool().execute(describe_table="users")

    assert result["success"] is False
    assert "白名单" in result["summary"]


@pytest.mark.asyncio
async def test_reports_when_event_db_disabled(monkeypatch):
    _enable_db(monkeypatch, enabled=False)

    result = await ExecuteSmartEventSQLQueryTool().execute(sql="SELECT event_id FROM smart_events")

    assert result["success"] is False
    assert "未启用" in result["summary"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "status"),
    [([], "empty"), ([{"count": 0}], "success"), ([{"avg": None}], "success")],
)
async def test_result_status_survives_adapter_and_session_projection(monkeypatch, tmp_path, rows, status):
    """查询类工具开发规范 §5：零行、统计零值、均值 NULL 经过适配与会话投影后仍可区分。"""
    import json

    from app.agent.memory.session_memory import SessionMemory
    from app.agent.runtime.agent_runtime import _round_progress
    from app.agent.tool_adapter import _standardize_tool_result

    _enable_db(monkeypatch)
    _patch_run(monkeypatch, rows)
    sql = "SELECT count(*) AS count, avg(level) AS avg FROM smart_events"

    raw = await ExecuteSmartEventSQLQueryTool().execute(sql=sql)
    result = _standardize_tool_result("execute_smart_event_sql_query", raw, 0.1)
    record = {
        "tool_name": "execute_smart_event_sql_query",
        "tool_use_id": "toolu_1",
        "tool_input": {"sql": sql},
        "result": result,
    }
    session = SessionMemory("query-result", base_dir=tmp_path)
    session.add_user_message("查询事件统计")
    session.add_streaming_tool_results([record])
    projected = json.loads(session.get_messages_for_llm()[-1]["content"][0]["content"])

    assert (projected["status"], projected["success"], projected["data"]) == (status, True, rows)
    assert f"匹配 {len(rows)} 条" in projected["summary"]
    # 普通空查不重置无进展计数；统计零值仍算进展。
    progress, _ = _round_progress([record], None)
    assert progress is (status == "success")


@pytest.mark.asyncio
async def test_rejected_query_is_failed_and_never_executed(monkeypatch):
    """参数无效属于未执行：不得表达成零行。"""
    _enable_db(monkeypatch)
    captured = {}
    _patch_run(monkeypatch, [], captured)

    result = await ExecuteSmartEventSQLQueryTool().execute(sql="SELECT * FROM base_device")

    assert (result["status"], result["success"], result["data"]) == ("failed", False, None)
    assert captured == {}


@pytest.mark.asyncio
async def test_execution_failure_is_not_reported_as_zero_rows(monkeypatch):
    """执行失败只陈述无法确认，不虚构“匹配 0 条”，也不追加通用重试建议。"""
    _enable_db(monkeypatch)

    async def failing_run(sql, params=None):
        raise RuntimeError("connection reset")

    monkeypatch.setattr(ExecuteSmartEventSQLQueryTool, "_run_sql", staticmethod(failing_run))

    result = await ExecuteSmartEventSQLQueryTool().execute(sql="SELECT event_id FROM smart_events")

    assert (result["status"], result["success"], result["data"]) == ("failed", False, None)
    assert "无法确认是否有匹配记录" in result["summary"]
    assert "匹配 0 条" not in result["summary"]
    assert "重试" not in result["summary"]
    assert "connection reset" not in result["summary"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("row_count", "hit_cap"), [(2, False), (3, True)])
async def test_row_limit_hit_is_flagged_as_possibly_truncated(monkeypatch, row_count, hit_cap):
    """正好命中行数上限只说明可能还有记录；未命中时不做截断声明。"""
    _enable_db(monkeypatch)
    _patch_run(monkeypatch, [{"event_id": f"e{index}"} for index in range(row_count)])

    result = await ExecuteSmartEventSQLQueryTool().execute(
        sql="SELECT event_id FROM smart_events LIMIT 3"
    )

    assert result["metadata"]["row_limit"] == 3
    assert result["metadata"]["result_is_likely_truncated"] is hit_cap
    assert ("可能还有匹配记录" in result["summary"]) is hit_cap


@pytest.mark.asyncio
async def test_externalized_result_states_total_sample_and_resource(monkeypatch):
    """全量结果已保存、仅展示样本时，说明总量、样本量和可读取的资源引用。"""
    _enable_db(monkeypatch)
    _patch_run(monkeypatch, [{"event_id": f"e{index}"} for index in range(30)])

    class Context:
        def save_data(self, *, data, schema, metadata=None):
            return "data:smart-events"

    result = await ExecuteSmartEventSQLQueryTool().execute(
        context=Context(), sql="SELECT event_id FROM smart_events", limit=40
    )

    assert (result["status"], result["success"]) == ("success", True)
    assert result["count"] == 30
    assert result["sample_count"] == 24
    assert result["file_path"] == "data:smart-events"
    assert "30 条记录已全部保存" in result["summary"]

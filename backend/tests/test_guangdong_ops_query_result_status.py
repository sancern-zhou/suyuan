"""广东运维语义层取数工具的结果状态（规范：backend/docs/query-tool-development.md）。

链路与共享层 a8c3b25d6 的回归一致：工具原始结果 → 适配层标准化 → 会话历史投影 → 运行时进展判定。
固定输入 + 假数据源，不访问 Cube 服务与 mart 库。
"""

import json
from types import SimpleNamespace

import pytest

from app.agent.memory.session_memory import SessionMemory, _minimal_tool_result
from app.agent.runtime.agent_runtime import _round_progress
from app.agent.tool_adapter import _standardize_tool_result
from app.services.semantic_governance import validate_result
from app.tools.query.guangdong_cube_metrics.tool import CONTRACT, GuangdongQueryMetricsTool
from app.tools.query.guangdong_ops_metrics.tool import QueryGuangdongOpsMetricsTool
from app.tools.query.guangdong_ops_sql_query.tool import ExecuteGuangdongMartSQLTool

MART = "execute_guangdong_mart_sql"
METRICS = "guangdong_query_metrics"
DATA_AS_OF = "2026-12-12 08:00:00"
ROW = {"station_id": 1, "station_name": "甲站", "count": 3}


def _model_view(tool_name, raw, tmp_path):
    """返回 (适配层标准化结果, 模型实际看到的内容, 最坏情况投影, 是否算进展)。"""
    std = _standardize_tool_result(tool_name, raw, 0.1)
    record = {
        "tool_name": tool_name, "tool_use_id": "toolu_status",
        "tool_input": {"case": tool_name}, "result": std,
    }
    session = SessionMemory("ops-result-status", base_dir=tmp_path)
    session.add_user_message("查询运维指标")
    session.add_streaming_tool_results([record])
    view = json.loads(session.get_messages_for_llm()[-1]["content"][0]["content"])
    progress, _ = _round_progress([record], None)
    return std, view, _minimal_tool_result(std), progress


def _assert_chain(tool_name, raw, tmp_path, status, data):
    """四种状态经适配与历史投影后仍可区分；empty/failed 不算进展。"""
    assert (raw["status"], raw["data"]) == (status, data)
    std, view, minimal, progress = _model_view(tool_name, raw, tmp_path)
    assert (std["status"], std["success"], std["data"]) == (status, status != "failed", data)
    assert (view["status"], view["success"]) == (std["status"], std["success"])
    assert view["summary"] == raw["summary"]
    assert (minimal["status"], minimal["success"], minimal["summary"]) == (
        status, status != "failed", raw["summary"],
    )
    assert progress is (status in ("success", "partial"))


# ---------------------------------------------------------------- execute_guangdong_mart_sql

class _FakeConn:
    def __init__(self, rows):
        self.rows = rows

    async def fetch(self, statement):
        return self.rows

    async def close(self):
        return None


def _mart_tool(rows, *, valid=True):
    tool = ExecuteGuangdongMartSQLTool()
    tool.sql_validator.normalize_sql = lambda sql: sql
    tool.sql_validator.validate = lambda sql: (valid, "" if valid else "仅允许 SELECT 查询")

    async def fake_connect():
        return _FakeConn(rows)

    async def fake_data_as_of(conn, sql):
        return DATA_AS_OF

    async def fake_audit(*args, **kwargs):
        return None

    tool._connect = fake_connect
    tool._data_as_of = fake_data_as_of
    tool._audit_query = fake_audit
    return tool


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "status"),
    [([ROW, dict(ROW, station_id=2)], "success"), ([], "empty"), ([{"count": 0}], "success")],
)
async def test_mart_sql_result_reaches_model_and_progress_check(tmp_path, rows, status):
    tool = _mart_tool(rows)

    raw = await tool.execute(context=None, sql="SELECT * FROM dim_station_user", limit=50)

    assert raw["success"] is True
    assert raw["metadata"]["row_count"] == len(rows)
    _assert_chain(MART, raw, tmp_path, status, rows)
    assert ("匹配 0 行" in raw["summary"]) is (status == "empty")


@pytest.mark.asyncio
async def test_mart_sql_rejected_sql_is_failed_and_not_executed(tmp_path):
    tool = _mart_tool([ROW], valid=False)

    raw = await tool.execute(context=None, sql="DELETE FROM dim_station_user")

    assert "未执行" in raw["summary"] and "SQL校验失败" in raw["summary"]
    _assert_chain(MART, raw, tmp_path, "failed", None)


@pytest.mark.asyncio
async def test_mart_sql_execution_failure_hides_connection_info(tmp_path):
    tool = _mart_tool([ROW])

    async def failing_connect():
        raise RuntimeError(
            'connection to server at "10.10.10.137", port 5432 failed: '
            "password authentication failed for user \"suyuan_ro\""
        )

    tool._connect = failing_connect
    raw = await tool.execute(context=None, sql="SELECT * FROM dim_station_user")

    assert "本次无法确认是否有匹配记录" in raw["summary"]
    assert "describe_table" not in raw["summary"]  # 连接失败与表结构无关，不给无依据建议
    for leaked in ("10.10.10.137", "5432", "suyuan_ro"):
        assert leaked not in raw["summary"]
    _assert_chain(MART, raw, tmp_path, "failed", None)


@pytest.mark.asyncio
async def test_mart_sql_reports_confirmed_truncation_and_saved_sample(tmp_path):
    rows = [dict(ROW, station_id=index) for index in range(25)]
    tool = _mart_tool(rows + [dict(ROW, station_id=99)])  # 多取的一行证明还有记录
    saved = {}

    def save_data(data, schema, metadata=None, **kwargs):
        saved["rows"] = len(data)
        return "backend/backend_data_registry/sessions/demo/data/sql.json"

    raw = await tool.execute(
        context=SimpleNamespace(save_data=save_data), sql="SELECT * FROM dim_station_user", limit=25,
    )

    assert (raw["status"], raw["truncated"]) == ("success", True)
    assert (raw["count"], raw["sample_count"], saved["rows"]) == (25, 24, 25)
    assert raw["metadata"]["truncated"] is True and raw["metadata"]["sample_count"] == 24
    assert "已达返回上限 25 行" in raw["summary"]
    assert "25 行已保存至" in raw["summary"] and "24 条样例" in raw["summary"]
    std, view, minimal, progress = _model_view(MART, raw, tmp_path)
    assert view["file_path"].endswith("sql.json") and progress is True
    assert minimal["metadata"]["truncated"] is True  # 关键限制不依赖会被裁掉的顶层键


@pytest.mark.asyncio
async def test_mart_sql_table_directory_keeps_catalog_payload_and_explicit_status(tmp_path):
    tool = _mart_tool([])

    async def no_columns(resolved):
        return {}

    tool._fetch_columns = no_columns
    raw = await tool.execute(describe_table="tables")

    assert raw["status"] == "success"
    std, view, _minimal, progress = _model_view(MART, raw, tmp_path)
    assert std["data"]["mode"] == "table_index" and std["data"]["total"] > 0
    assert view["status"] == "success" and progress is True

    # 白名单表在库中查不到列结构：全部缺失 → failed，不把空列当正常契约
    raw = await tool.execute(describe_table="dim_station_user")
    assert (raw["status"], raw["success"]) == ("failed", False)
    assert "未查到列结构" in raw["summary"]


# ---------------------------------------------------------------- guangdong_query_metrics / query_guangdong_ops_metrics

def _cube_rows(values):
    """Cube REST 原始行（成员 -> {value}）。"""
    return [{"WorkOrder.cityName": {"value": f"城市{index}"}, "WorkOrder.count": {"value": value}}
            for index, value in enumerate(values)]


def _flat_rows(values):
    """经 flatten_rows 之后模型拿到的行。"""
    return [{"WorkOrder.cityName": f"城市{index}", "WorkOrder.count": value}
            for index, value in enumerate(values)]


def _fake_cube(monkeypatch, rows, *, fail_with=None):
    from app.tools.query.guangdong_cube_metrics import tool as base_module

    async def fake_query(base_url, secret, query, **kwargs):
        if fail_with:
            raise RuntimeError(fail_with)
        return {"data": rows}

    async def fake_data_as_of(*args, **kwargs):
        return DATA_AS_OF

    async def fake_quality(*args, **kwargs):
        return "ok", []

    async def fake_audit(*args, **kwargs):
        return True

    monkeypatch.setattr(base_module, "query_cube", fake_query)
    monkeypatch.setattr(base_module, "data_as_of", fake_data_as_of)
    monkeypatch.setattr(base_module, "quality_status", fake_quality)
    monkeypatch.setattr(base_module, "write_audit", fake_audit)


QUERY = {"measures": ["WorkOrder.count"], "dimensions": ["WorkOrder.cityName"]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("values", "status"),
    [([12, 7], "success"), ([], "empty"), ([0], "success")],
)
async def test_cube_metric_result_reaches_model_and_progress_check(monkeypatch, tmp_path, values, status):
    _fake_cube(monkeypatch, _cube_rows(values))

    raw = await GuangdongQueryMetricsTool().execute(**QUERY)

    rows = _flat_rows(values)
    assert raw["success"] is True
    assert validate_result(CONTRACT, "metric_query", raw) == []
    assert (raw["metadata"]["data_as_of"], raw["metadata"]["row_count"]) == (DATA_AS_OF, len(rows))
    _assert_chain(METRICS, raw, tmp_path, status, rows)
    assert ("匹配 0 行" in raw["summary"]) is (status == "empty")
    assert "数据截至 " + DATA_AS_OF in raw["summary"]


@pytest.mark.asyncio
async def test_cube_metric_failure_is_failed_without_connection_info(monkeypatch, tmp_path):
    _fake_cube(monkeypatch, [], fail_with=(
        "HTTPSConnectionPool(host='cube.internal', port=4611): "
        "Max retries exceeded with url: /cubejs-api/v1/load (connect timeout=30)"
    ))

    raw = await GuangdongQueryMetricsTool().execute(**QUERY)

    assert "本次无法确认是否有匹配记录" in raw["summary"]
    assert "cube.internal" not in raw["summary"] and "4611" not in raw["summary"]
    _assert_chain(METRICS, raw, tmp_path, "failed", None)


@pytest.mark.asyncio
async def test_cube_metric_truncation_and_saved_sample_are_stated(monkeypatch, tmp_path):
    _fake_cube(monkeypatch, _cube_rows(range(30)))
    saved = {}

    def save_data(data, schema, metadata=None, **kwargs):
        saved["rows"] = len(data)
        return "backend/backend_data_registry/sessions/demo/data/metrics.json"

    raw = await GuangdongQueryMetricsTool().execute(
        context=SimpleNamespace(save_data=save_data), **QUERY, limit=25,
    )

    assert (raw["status"], raw["count"], raw["sample_count"], saved["rows"]) == ("success", 25, 24, 25)
    assert raw["metadata"]["truncated"] is True
    assert "已达返回上限 25 行" in raw["summary"]
    assert "全量已保存至" in raw["summary"] and "24 条样例" in raw["summary"]


@pytest.mark.asyncio
async def test_cube_metric_unknown_member_is_failed_with_candidates(monkeypatch, tmp_path):
    _fake_cube(monkeypatch, [])

    raw = await GuangdongQueryMetricsTool().execute(measures=["WorkOrder.finishRat"])

    assert "相近" in raw["summary"] or "describe_cube" in raw["summary"]
    _assert_chain(METRICS, raw, tmp_path, "failed", None)


@pytest.mark.asyncio
async def test_restricted_ops_metrics_inherits_status_semantics(monkeypatch, tmp_path):
    _fake_cube(monkeypatch, [])

    empty = await QueryGuangdongOpsMetricsTool().execute(
        measures=["WorkOrder.count"], dimensions=["WorkOrder.cityName"],
    )
    refused = await QueryGuangdongOpsMetricsTool().execute(measures=["WorkOrder.avgExpense"])
    directory = await QueryGuangdongOpsMetricsTool().execute(describe_cube="cubes")

    _assert_chain("query_guangdong_ops_metrics", empty, tmp_path, "empty", [])
    assert (refused["status"], refused["success"], refused["data"]) == ("failed", False, None)
    assert directory["status"] == "success"
    std = _standardize_tool_result("query_guangdong_ops_metrics", directory, 0.1)
    assert std["data"]["mode"] == "cube_index"  # 目录类返回仍由适配层收进 data

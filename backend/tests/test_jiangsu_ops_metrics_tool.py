"""Web 助手受限运维指标入口守卫（江苏）。

授权边界由一份允许名单承担：目录、度量、分组、时间维度、过滤、排序和结果投影
必须一致；名单随语义目录漂移要有显式评审，不能因为 Cube 新增了成员就自动开放。
"""

import json
import sys
from types import SimpleNamespace

import httpx
import pytest

from app.tools.query.jiangsu_cube_metrics.result_contract import validate_result
from app.tools.query.jiangsu_cube_metrics.tool import CATALOG, JiangsuQueryMetricsTool
from app.tools.query.jiangsu_ops_metrics.tool import (
    ALLOWED_MEMBERS,
    TIME_DIMENSIONS,
    JiangsuOpsMetricsTool,
)

# 目录里有、但不开放给助手直查的成员。评审新成员时改这里和 ALLOWED_MEMBERS。
EXPECTED_EXCLUDED = {
    "QcTaskStatus": {"dimensions": {"rid"}},
    "QcRunLog": {"dimensions": {"rid", "userName"}},
    "DeviceLifecycle": {"dimensions": {"deviceCode"}},
}


def _names(items):
    return {item["name"] for item in items}


def _declared(cube, part):
    return _names(CATALOG[cube][part])


# ---------------------------------------------------------------- 名单与目录
def test_allowlist_covers_the_catalog_and_pins_excluded_members():
    assert set(ALLOWED_MEMBERS) == set(CATALOG)
    for cube, parts in ALLOWED_MEMBERS.items():
        for part in ("measures", "dimensions"):
            allowed = set(parts[part])
            declared = _declared(cube, part)
            assert allowed <= declared, f"{cube}.{part} 有名单外或不存在的成员"
            assert declared - allowed == EXPECTED_EXCLUDED.get(cube, {}).get(part, set()), (
                f"{cube}.{part} 存在未经评审的成员，请加入 ALLOWED_MEMBERS 或 EXPECTED_EXCLUDED"
            )
        assert set(TIME_DIMENSIONS[cube]) <= set(parts["dimensions"])


def test_catalog_only_lists_queryable_members():
    visible = JiangsuOpsMetricsTool()._catalog()
    assert set(visible) == set(CATALOG)
    assert "userName" not in _names(visible["QcRunLog"]["dimensions"])
    assert "rid" not in _names(visible["QcTaskStatus"]["dimensions"])
    assert "deviceCode" not in _names(visible["DeviceLifecycle"]["dimensions"])
    assert "qualifiedRate" in _names(visible["QcExecution"]["measures"])
    assert "recoverWithin4hRate" in _names(visible["WorkOrder"]["measures"])


# ---------------------------------------------------------------- 目录
@pytest.mark.asyncio
async def test_describe_cube_returns_caliber_without_excluded_members(monkeypatch):
    tool = JiangsuOpsMetricsTool()
    audited = []

    async def fake_audit(*args, **kwargs):
        audited.append(args)

    monkeypatch.setattr(tool, "_audit", fake_audit)
    result = await tool.execute(describe_cube="QcRunLog")
    assert result["success"] is True
    assert result["time_dimensions"] == ["QcRunLog.recordTime"]
    context = result["semantic_context"]
    dumped = json.dumps(context, ensure_ascii=False)
    assert "userName" not in dumped and "操作用户" not in dumped
    assert '"rid"' not in dumped
    assert "errorCount" in context["metric_definitions"]
    assert validate_result("metric_definition", result) == []
    assert audited and audited[0][1] == "QcRunLog"


@pytest.mark.asyncio
async def test_describe_index_only_contains_allowed_cubes():
    tool = JiangsuOpsMetricsTool()

    async def no_audit(*args, **kwargs):
        return None

    tool._audit = no_audit
    result = await tool.execute(describe_cube="cubes")
    assert result["success"] is True
    assert {item["cube"] for item in result["cubes"]} == set(ALLOWED_MEMBERS)
    run_log = next(item for item in result["cubes"] if item["cube"] == "QcRunLog")
    assert "userName" not in run_log["dimensions"]

    unknown = await tool.execute(describe_cube="Nope")
    assert unknown["success"] is False
    assert "未知 Cube" in unknown["summary"]


# ---------------------------------------------------------------- 拒绝
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"measures": ["QcRunLog.count"], "dimensions": ["QcRunLog.userName"]}, "不在助手可查范围"),
        (
            {
                "measures": ["QcRunLog.count"],
                "filters": [{"member": "DeviceLifecycle.deviceCode", "operator": "equals", "values": ["D1"]}],
            },
            "不在助手可查范围",
        ),
        ({"measures": ["QcTaskStatus.count"], "order": {"QcTaskStatus.rid": "asc"}}, "不在助手可查范围"),
        ({"measures": ["QcRunLog.count"], "order": {"QcRunLog.count": "down"}}, "asc"),
        ({"measures": ["WorkOrder.count"], "time_dimension": "WorkOrder.stationName"}, "时间维度"),
        ({"measures": ["WorkOrder.count"], "order": {"AlarmEvent.count": "desc"}}, "同属一个 Cube"),
        ({"measures": ["WorkOrder.count"], "dimensions": ["AlarmEvent.cityName"]}, "只能用一个 Cube"),
        ({"measures": ["WorkOrder.responseWithin2hRat"]}, "相近的可查成员"),
        (
            {
                "measures": ["WorkOrder.count"],
                "filters": [{"member": "WorkOrder.orderType", "operator": "like", "values": ["Fault"]}],
            },
            "过滤操作符",
        ),
        ({"measures": ["WorkOrder.count"], "dimensions": ["Nope.cityName"]}, "未知 Cube"),
        ({"measures": []}, "measures 不能为空"),
    ],
)
async def test_disallowed_members_are_refused_with_actionable_errors(kwargs, expected):
    result = await JiangsuOpsMetricsTool().execute(**kwargs)
    assert result["success"] is False
    assert expected in result["summary"], result["summary"]


def test_platform_metrics_tool_keeps_its_original_member_scope():
    """平台原模式的成员范围不受助手受限入口影响。"""
    tool = JiangsuQueryMetricsTool()
    assert tool._validate(["QcRunLog.count"], ["QcRunLog.userName"], None, []) == ("QcRunLog", None)
    assert tool._validate(["DeviceLifecycle.count"], ["DeviceLifecycle.deviceCode"], None, []) == (
        "DeviceLifecycle",
        None,
    )
    assert tool._validate(["QcTaskStatus.count"], ["QcTaskStatus.rid"], None, []) == ("QcTaskStatus", None)


# ---------------------------------------------------------------- 取数
class _FakeResponse:
    status_code = 200
    text = ""

    def __init__(self, rows):
        self._rows = rows

    def json(self):
        return {"data": self._rows}


class _FakeClient:
    rows = []
    last_payload = None

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None, headers=None):
        _FakeClient.last_payload = json
        return _FakeResponse(_FakeClient.rows)


def _prepare(monkeypatch, rows):
    _FakeClient.rows = rows
    tool = JiangsuOpsMetricsTool()
    audited = {}

    async def fake_audit(context, cube, query, row_count, status, error, truncated, duration_ms):
        audited.update(cube=cube, query=query, row_count=row_count, status=status)

    async def data_as_of(cube):
        return "2026-12-03 01:00:00"

    async def quality_status(cube):
        return "ok", []

    monkeypatch.setenv("CUBE_API_SECRET", "test-secret")
    monkeypatch.setattr("app.tools.query.jiangsu_cube_metrics.tool.httpx.AsyncClient", _FakeClient)
    monkeypatch.setattr(tool, "_audit", fake_audit)
    monkeypatch.setattr(tool, "_data_as_of", data_as_of)
    monkeypatch.setattr(tool, "_quality_status", quality_status)
    return tool, audited


@pytest.mark.asyncio
async def test_query_projects_rows_before_model_and_session_delivery(monkeypatch):
    rows = [
        {
            "WorkOrder.cityName": {"value": city},
            "WorkOrder.responseWithin2hRate": {"value": 92.5},
            "WorkOrder.count": {"value": 120},
            # 语义层多返回的列也不能越过投影进入模型结果或落盘文件。
            "WorkOrder.createUserName": {"value": "张三"},
        }
        for city in ["南京市", "苏州市"]
    ]
    tool, audited = _prepare(monkeypatch, rows)
    result = await tool.execute(
        measures=["WorkOrder.responseWithin2hRate", "WorkOrder.count"],
        dimensions=["WorkOrder.cityName"],
        filters=[{"member": "WorkOrder.orderType", "operator": "equals", "values": ["Fault"]}],
        order={"WorkOrder.responseWithin2hRate": "desc"},
    )
    assert result["success"] is True, result["summary"]
    assert _FakeClient.last_payload["query"]["order"] == {"WorkOrder.responseWithin2hRate": "desc"}
    assert result["data_as_of"] == "2026-12-03 01:00:00"
    assert result["quality_status"] == "ok"
    assert result["count"] == 2 and result["file_path"] is None
    for row in result["data"]:
        assert set(row) == {"WorkOrder.cityName", "WorkOrder.responseWithin2hRate", "WorkOrder.count"}
    assert result["semantic_context"]["metric_definitions"]["responseWithin2hRate"]
    assert validate_result("metric_query", result) == []
    assert audited == {
        "cube": "WorkOrder",
        "query": {
            "measures": ["WorkOrder.responseWithin2hRate", "WorkOrder.count"],
            "dimensions": ["WorkOrder.cityName"],
            "filters": [{"member": "WorkOrder.orderType", "operator": "equals", "values": ["Fault"]}],
            "order": {"WorkOrder.responseWithin2hRate": "desc"},
            "limit": 51,
        },
        "row_count": 2,
        "status": "ok",
    }


@pytest.mark.asyncio
async def test_large_result_is_saved_after_projection(monkeypatch):
    rows = [
        {
            "WorkOrder.cityName": {"value": f"城市{i}"},
            "WorkOrder.count": {"value": i},
            "WorkOrder.createUserName": {"value": "李四"},
        }
        for i in range(30)
    ]
    tool, _ = _prepare(monkeypatch, rows)
    saved = {}

    def save_data(data, schema, metadata=None, **kwargs):
        saved["data"] = data
        saved["schema"] = schema
        return "backend/backend_data_registry/sessions/demo/data/metrics.json"

    context = SimpleNamespace(save_data=save_data, user_id="u1", agent_mode="assistant")
    result = await tool.execute(
        context=context, measures=["WorkOrder.count"], dimensions=["WorkOrder.cityName"], limit=50,
    )
    assert result["success"] is True, result["summary"]
    assert result["file_path"].endswith("metrics.json")
    assert saved["schema"] == "metrics_query_result"
    assert len(saved["data"]) == 30
    assert all(set(row) == {"WorkOrder.cityName", "WorkOrder.count"} for row in saved["data"])
    assert len(result["data"]) == 24


@pytest.mark.asyncio
async def test_limit_is_capped_for_the_assistant_entry(monkeypatch):
    tool, _ = _prepare(monkeypatch, [])
    result = await tool.execute(measures=["WorkOrder.count"], limit=5000)
    assert result["success"] is True, result["summary"]
    assert result["limit"] == 200
    # 多取一行用于判定结果是否被截断。
    assert _FakeClient.last_payload["query"]["limit"] == 201


@pytest.mark.asyncio
async def test_audit_record_carries_the_restricted_scope(monkeypatch):
    tool = JiangsuOpsMetricsTool()
    captured = {}

    class _Conn:
        async def execute(self, sql, *args):
            captured["args"] = args

        async def close(self):
            return None

    async def fake_connect(*args, **kwargs):
        return _Conn()

    monkeypatch.setenv("DATABASE_URL", "postgresql://fake")
    monkeypatch.setitem(sys.modules, "asyncpg", SimpleNamespace(connect=fake_connect))
    await tool._audit(
        SimpleNamespace(user_id="u1", agent_mode="assistant"), "WorkOrder",
        {"measures": ["WorkOrder.count"]}, 2, "ok", None, False, 12,
    )
    args = captured["args"]
    assert args[2] == "query_jiangsu_ops_metrics"
    assert json.loads(args[4]) == {
        "query": {"measures": ["WorkOrder.count"]}, "status": "ok", "scope": "assistant_restricted"
    }


# ---------------------------------------------------------------- 注册
def test_tool_is_registered_for_the_jiangsu_project(monkeypatch):
    from app.project_config.loader import load_project_context
    from app.tools import create_global_tool_registry
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    registered = set(create_global_tool_registry(context=load_project_context("jiangsu-ops")).list_tools())
    assert "query_jiangsu_ops_metrics" in registered


# ---------------------------------------------------------------- 失败与空查语义
# 查询类工具开发规范 §2：status/success/data 四态可区分，失败不带原始异常文本。
def test_failure_reason_categories_are_sanitized():
    reason = JiangsuQueryMetricsTool._failure_reason(httpx.ReadTimeout("timed out"))
    assert reason == "查询语义层超时"
    reason = JiangsuQueryMetricsTool._failure_reason(httpx.ConnectError("connection reset by 10.0.0.1"))
    assert reason == "连接语义层失败"
    # 语义层是我们自己的服务：HTTP 状态保留，响应体不进模型可见面。
    assert JiangsuQueryMetricsTool._failure_reason(RuntimeError("语义层返回 502: <html>stack…</html>")) == "语义层返回 502"
    long_error = "语义层错误: " + "x" * 500
    reason = JiangsuQueryMetricsTool._failure_reason(RuntimeError(long_error))
    assert reason.startswith("语义层错误") and len(reason) <= 200
    assert JiangsuQueryMetricsTool._failure_reason(
        RuntimeError("CUBE_API_SECRET 未配置(语义层鉴权)")
    ).startswith("语义层鉴权未配置")
    # 说不清原因时只报告内部错误，不透传消息文本。
    assert JiangsuQueryMetricsTool._failure_reason(ValueError("奇怪错误 with password=abc")) == "处理查询时发生内部错误"


@pytest.mark.asyncio
async def test_zero_rows_report_empty_and_statistical_zero_stays_success(monkeypatch):
    tool, _ = _prepare(monkeypatch, [])
    result = await tool.execute(measures=["WorkOrder.count"], dimensions=["WorkOrder.cityName"])
    assert result["status"] == "empty"
    assert result["success"] is True
    assert result["data"] == []
    assert "匹配 0 行" in result["summary"]
    assert result["metadata"]["row_count"] == 0
    assert validate_result("metric_query", result) == []

    tool, _ = _prepare(monkeypatch, [{"WorkOrder.count": {"value": 0}}])
    result = await tool.execute(measures=["WorkOrder.count"])
    assert result["status"] == "success"
    assert result["data"] == [{"WorkOrder.count": 0}]
    assert result["metadata"]["row_count"] == 1


@pytest.mark.asyncio
async def test_connection_failure_reports_failed_with_null_data(monkeypatch):
    class _BrokenClient(_FakeClient):
        async def post(self, url, json=None, headers=None):
            raise httpx.ConnectError("connection reset by 10.0.0.1:4610")

    tool, audited = _prepare(monkeypatch, [])
    monkeypatch.setattr("app.tools.query.jiangsu_cube_metrics.tool.httpx.AsyncClient", _BrokenClient)
    result = await tool.execute(measures=["WorkOrder.count"])
    assert result["status"] == "failed"
    assert result["success"] is False
    assert result["data"] is None
    assert result["metadata"]["reason"] == "连接语义层失败"
    assert result["metadata"]["failed_stage"] == "cube_api"
    # 原始异常文本（含地址）不得进入模型可见面。
    assert "10.0.0.1" not in json.dumps(result, ensure_ascii=False)
    # 审计列沿用既有取值，失败仍记 error。
    assert audited["status"] == "error"


@pytest.mark.asyncio
async def test_semantic_layer_http_error_keeps_status_drops_body(monkeypatch):
    class _BadResponse:
        status_code = 502
        text = "<html>Bad Gateway with internal host 10.0.0.9</html>"

        def json(self):
            raise AssertionError("非 200 不应解析 JSON")

    class _BadClient(_FakeClient):
        async def post(self, url, json=None, headers=None):
            return _BadResponse()

    tool, _ = _prepare(monkeypatch, [])
    monkeypatch.setattr("app.tools.query.jiangsu_cube_metrics.tool.httpx.AsyncClient", _BadClient)
    result = await tool.execute(measures=["WorkOrder.count"])
    assert result["status"] == "failed"
    assert result["metadata"]["reason"] == "语义层返回 502"
    assert "10.0.0.9" not in json.dumps(result, ensure_ascii=False)


@pytest.mark.asyncio
async def test_missing_secret_reports_failed_before_request(monkeypatch):
    tool, audited = _prepare(monkeypatch, [])
    monkeypatch.delenv("CUBE_API_SECRET", raising=False)
    result = await tool.execute(measures=["WorkOrder.count"])
    assert result["status"] == "failed"
    assert result["success"] is False
    assert result["data"] is None
    assert "未配置" in result["metadata"]["reason"]
    assert "查询未执行" in result["summary"]
    assert audited["status"] == "error"


@pytest.mark.asyncio
async def test_param_validation_failure_is_failed_with_null_data(monkeypatch):
    tool, _ = _prepare(monkeypatch, [])
    result = await tool.execute(measures=["WorkOrder.nonexistent"])
    assert result["status"] == "failed"
    assert result["success"] is False
    assert result["data"] is None
    assert result["metadata"]["failed_stage"] == "参数校验"

    tool = JiangsuOpsMetricsTool()
    result = await tool.execute(
        measures=["QcTaskStatus.count"], order={"QcTaskStatus.rid": "asc"}
    )
    assert result["status"] == "failed"
    assert result["data"] is None
    assert "参数校验失败" in result["summary"]

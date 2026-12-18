"""语义层指标查询工具（jiangsu_query_metrics）回归。

覆盖成员校验口径（全量成员）、结果投影与外置、分页上限、四态语义
（成功/空/失败/校验失败）、失败原因脱敏与项目注册。
"""

import json
import sys
from types import SimpleNamespace

import httpx
import pytest

from app.tools.query.jiangsu_cube_metrics.result_contract import validate_result
from app.tools.query.jiangsu_cube_metrics.tool import JiangsuQueryMetricsTool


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
    tool = JiangsuQueryMetricsTool()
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
async def test_query_rows_before_model_and_session_delivery(monkeypatch):
    rows = [
        {
            "WorkOrder.cityName": {"value": city},
            "WorkOrder.responseWithin2hRate": {"value": 92.5},
            "WorkOrder.count": {"value": 120},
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
        assert {"WorkOrder.cityName", "WorkOrder.responseWithin2hRate", "WorkOrder.count"} <= set(row)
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
async def test_large_result_is_saved_before_model_delivery(monkeypatch):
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
    assert all(
        {"WorkOrder.cityName", "WorkOrder.count"} <= set(row) for row in saved["data"]
    )
    assert len(result["data"]) == 24


@pytest.mark.asyncio
async def test_limit_is_capped_to_max_limit(monkeypatch):
    tool, _ = _prepare(monkeypatch, [])
    result = await tool.execute(measures=["WorkOrder.count"], limit=5000)
    assert result["success"] is True, result["summary"]
    assert result["limit"] == 1000
    # 多取一行用于判定结果是否被截断。
    assert _FakeClient.last_payload["query"]["limit"] == 1001


# ---------------------------------------------------------------- 注册
def test_tool_is_registered_for_the_jiangsu_project(monkeypatch):
    from app.project_config.loader import load_project_context
    from app.tools import create_global_tool_registry
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    registered = set(create_global_tool_registry(context=load_project_context("jiangsu-ops")).list_tools())
    assert "jiangsu_query_metrics" in registered
    # 受限聚合入口已于 2026-12-16 退出助手面并退役，不应再注册。
    assert "query_jiangsu_ops_metrics" not in registered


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

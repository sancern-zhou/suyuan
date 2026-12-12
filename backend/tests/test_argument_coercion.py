"""Tests for the tool-argument coercion boundary."""
import json
from types import SimpleNamespace

import pytest

from app.tools.agent_tools.run_agent_workflow import RunAgentWorkflowTool
from app.tools.social.assistant_runs.tool import ManageAssistantRunsTool
from app.tools.visualization.create_business_chart.tool import CreateBusinessChartTool
from app.utils.argument_coercion import (
    coerce_bool_flag,
    coerce_json_object,
    coerce_json_value,
    coerce_number,
)


def test_bool_flag_default_when_missing():
    assert coerce_bool_flag(None, default=True) is True
    assert coerce_bool_flag(None, default=False) is False


def test_bool_flag_real_booleans_pass_through():
    assert coerce_bool_flag(True, default=False) is True
    assert coerce_bool_flag(False, default=True) is False
    assert coerce_bool_flag(1, default=False) is True
    assert coerce_bool_flag(0, default=True) is False


def test_bool_flag_strings_read_by_meaning_not_truthiness():
    """bool("false") 是 True：字符串必须按字面读（历史轨迹实测的误判源）。"""
    assert coerce_bool_flag("false", default=True) is False
    assert coerce_bool_flag("False", default=True) is False
    assert coerce_bool_flag(" false ", default=True) is False
    assert coerce_bool_flag("true", default=False) is True
    assert coerce_bool_flag("0", default=True) is False
    assert coerce_bool_flag("1", default=False) is True


def test_json_object_accepts_mapping_and_json_text():
    mapping = {"workflow_id": "wf", "nodes": []}
    assert coerce_json_object(mapping) is mapping
    assert coerce_json_object('{"workflow_id": "wf"}') == {"workflow_id": "wf"}


def test_json_object_rejects_non_object_payloads():
    assert coerce_json_object('["nodes"]') is None
    assert coerce_json_object('"plain"') is None
    assert coerce_json_object('{broken') is None
    assert coerce_json_object(123) is None
    assert coerce_json_object(None) is None


def test_number_reads_numeric_text_and_keeps_unreadable_values():
    """历史轨迹实测：wait_seconds="180"、limit="20000" 被严格类型校验拒成“须为数字”。"""
    assert coerce_number("180") == 180
    assert coerce_number(" 20000 ") == 20000
    assert coerce_number("2.5") == 2.5
    assert coerce_number(7) == 7
    assert coerce_number(None) is None
    # 读不出数字、布尔值都不改写：交回调用方自己的参数校验。
    assert coerce_number("soon") == "soon"
    assert coerce_number("") == ""
    assert coerce_number(True) is True


def test_json_value_parses_containers_but_leaves_plain_text():
    assert coerce_json_value('["a", "b"]') == ["a", "b"]
    assert coerce_json_value('{"dry_run": true}') == {"dry_run": True}
    # 普通字符串不能被当成 JSON 数字/字面量改写。
    assert coerce_json_value("2026") == "2026"
    assert coerce_json_value("true") == "true"
    assert coerce_json_value("{broken") == "{broken"
    assert coerce_json_value(["x"]) == ["x"]


@pytest.mark.asyncio
async def test_manage_assistant_runs_reads_numeric_text_arguments():
    captured = {}

    class FakeService:
        async def command(self, context, **kwargs):
            captured.update(kwargs)
            return {"ok": True}

    tool = ManageAssistantRunsTool(FakeService())
    context = SimpleNamespace(runtime_mode="assistant")

    result = await tool.execute(context, action="get", run_id="delegation_x", wait_seconds="180")
    assert result["success"] is True, result
    assert captured["wait_seconds"] == 180

    result = await tool.execute(context, action="result", run_id="delegation_x", limit="20000")
    assert result["success"] is True, result
    assert captured["limit"] == 20000


@pytest.mark.asyncio
async def test_manage_assistant_runs_still_rejects_non_numeric_wait():
    class FakeService:
        async def command(self, context, **kwargs):
            raise AssertionError("invalid arguments must not reach the service")

    result = await ManageAssistantRunsTool(FakeService()).execute(
        SimpleNamespace(runtime_mode="assistant"), action="get", run_id="delegation_x", wait_seconds="soon"
    )
    assert result["success"] is False
    assert "须为数字" in result["error"]


@pytest.mark.asyncio
async def test_business_chart_reads_json_text_options_and_notes():
    """历史轨迹实测：options / notes 整体被序列化成 JSON 字符串，dict("<json>") 直接抛错。"""
    result = await CreateBusinessChartTool().execute(
        chart_type="pollutant_calendar", title="日历", data={"values": [1]},
        options='{"dry_run": true}', notes='["口径说明"]',
    )
    assert result["success"] is True, result
    assert result["data"]["render_mode"] == "dry_run"
    assert result["data"]["notes"] == ["口径说明"]


@pytest.mark.asyncio
async def test_workflow_tool_assembles_top_level_nodes(monkeypatch):
    """历史轨迹实测：DAG 的 workflow_id 与 nodes 被摊在顶层，nodes 还是 JSON 字符串，
    报“请提供 workflow DAG 定义”。"""
    captured = {}

    async def fake_execute(self, context=None, **kwargs):
        captured.update(kwargs)
        return {"status": "success", "success": True, "data": {}, "summary": "ok"}

    monkeypatch.setattr(RunAgentWorkflowTool, "_execute_untracked", fake_execute)
    monkeypatch.setattr(RunAgentWorkflowTool, "_record_route_decision", lambda self, context, kwargs: None)
    tool = RunAgentWorkflowTool()
    nodes = [{"task_id": "n1", "target_mode": "office", "goal": "排版成稿"}]

    result = await tool.execute(
        nodes=json.dumps(nodes, ensure_ascii=False),
        workflow_id="gd-vocs-monthly-202609-audit",
        max_concurrency=3,
    )
    assert result["success"] is True, result
    assert captured["workflow"] == {"workflow_id": "gd-vocs-monthly-202609-audit", "nodes": nodes}
    assert "nodes" not in captured and "workflow_id" not in captured
    assert captured["max_concurrency"] == 3

    # 显式给了 workflow 时以它为准，顶层 nodes 不并入。
    explicit = {"workflow_id": "wf", "nodes": nodes}
    await tool.execute(workflow=explicit, nodes=[])
    assert captured["workflow"] == explicit


@pytest.mark.asyncio
async def test_business_chart_reads_json_text_data(monkeypatch):
    """历史轨迹实测：data 也被整体序列化成 JSON 字符串——只解 options/notes 会在这里再失败一次。"""
    import app.tools.visualization.create_business_chart.renderer as renderer

    captured = {}

    def fake_render(**kwargs):
        captured.update(kwargs)
        return {"visuals": [], "summary": "ok", "metadata": {}}

    monkeypatch.setattr(renderer, "render_business_chart", fake_render)
    payload = {"records": [{"name": "东城", "value": 1502.3}]}
    result = await CreateBusinessChartTool().execute(
        chart_type="pollutant_calendar", title="分布", data=json.dumps(payload, ensure_ascii=False)
    )
    assert result["success"] is True, result
    assert captured["data"] == payload

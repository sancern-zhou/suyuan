"""The active Xuchang assistant must direct monitoring analysis, not only delegate."""

import pytest

from config.settings import settings
from app.agent.prompts.prompt_builder import build_react_system_prompt
from app.agent.prompts.tool_registry import get_tools_by_mode


@pytest.fixture(autouse=True)
def xuchang(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "xuchang")


def test_assistant_directs_monitoring_and_keeps_coordination_tools():
    prompt = build_react_system_prompt("assistant")
    for text in ("直接执行", "监测取数", "xuchang_cube_metrics", "xuchang_station_catalog",
                 "create_scheduled_task", "manage_assistant_runs", "综合助手"):
        assert text in prompt
    for obsolete in ("不直接查询业务或气象数据", "不生成业务图表", "manage_assistant_schedule"):
        assert obsolete not in prompt
    tools = get_tools_by_mode("assistant")
    assert {"call_sub_agent", "run_agent_workflow", "create_scheduled_task",
            "manage_scheduled_tasks", "query_scheduled_task_results",
            "read_file", "edit_file", "manage_assistant_runs"}.issubset(tools)
    assert {"bash", "browser", "manage_assistant_memory", "manage_assistant_schedule",
            "send_notification", "spawn", "wait_task"}.isdisjoint(tools)


def test_actual_registered_schemas_only_expose_specialists():
    from app.tools import global_tool_registry
    for name in ("create_scheduled_task", "manage_scheduled_tasks", "query_scheduled_task_results",
                 "execute_python", "create_business_chart"):
        assert global_tool_registry.get_tool(name) is not None
    for name in ("call_sub_agent", "run_agent_workflow"):
        tool = global_tool_registry.get_tool(name)
        properties = tool.get_function_schema()["parameters"]["properties"]
        if name == "run_agent_workflow":
            properties = properties["workflow"]["properties"]["nodes"]["items"]["properties"]
        targets = set(properties["target_mode"]["enum"])
        assert {"query", "expert", "report", "chart"}.isdisjoint(targets)
        assert {"query_monitoring_station", "query_monitoring_city", "query_forecast",
                "expert_meteorology", "expert_analysis"}.issubset(targets)

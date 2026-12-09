from types import SimpleNamespace

import pytest

from app.agent.prompts.prompt_builder import build_react_system_prompt
from app.agent.prompts.tool_registry import get_tools_by_mode
from app.agent.workflow.delegation import delegation_error
from app.agent.workflow.profiles import get_agent_profile
from app.agent.workflow.target_mode_contract import target_mode_values
from config.settings import settings


@pytest.mark.parametrize("project", ["default", "guangdong"])
def test_assistant_and_office_roles_cannot_be_expanded_by_project_tools(monkeypatch, project):
    from app.agent.prompts import tool_registry

    monkeypatch.setattr(settings, "project_id", project)
    forbidden = {
        "execute_postgres_sql_query",
        "query_xcai_city_history",
        "get_weather_data",
        "get_weather_forecast",
        "create_business_chart",
        "create_report_package",
        "knowledge_qa_workflow",
        "knowledge_document_reader",
        "bash",
        "manage_assistant_memory",
    }
    for mode in ("assistant", "office"):
        assert forbidden.isdisjoint(get_tools_by_mode(mode))
    assert "execute_python" not in get_tools_by_mode("assistant")
    assert {"read_file", "edit_file"}.issubset(get_tools_by_mode("assistant"))
    assert {"spawn", "wait_task", "manage_assistant_runs"}.issubset(get_tools_by_mode("assistant"))
    assert {"spawn", "wait_task"}.isdisjoint(get_tools_by_mode("office"))
    assert "execute_python" in get_tools_by_mode("office")
    assert {"call_sub_agent", "run_agent_workflow"}.isdisjoint(get_tools_by_mode("office"))
    monkeypatch.setattr(
        tool_registry, "_get_project_tool_names_by_mode", lambda mode: list(forbidden)
    )
    assert forbidden.isdisjoint(get_tools_by_mode("assistant"))
    assert forbidden.isdisjoint(get_tools_by_mode("office"))


def test_office_is_a_leaf_child_of_assistant_and_retains_explicit_session_reuse():
    from app.tools.agent_tools.call_sub_agent import CallSubAgentTool

    assert "office" in target_mode_values()
    assert {"assistant", "social"}.isdisjoint(target_mode_values())
    assert delegation_error("assistant", ["office"]) is None
    assert delegation_error("query", ["office"])
    assert delegation_error("office", ["knowledge"])
    assert delegation_error("assistant", ["assistant"])
    assert not get_agent_profile("office", profile="orchestrator").allow_delegation
    tool = CallSubAgentTool()
    assert not tool._should_auto_reuse_session("office", None, False, False)
    assert not tool._should_auto_reuse_session("office", "existing-office-session", False, False)
    assert get_tools_by_mode("assistant") != get_tools_by_mode("office")
    assert get_agent_profile("assistant").allow_delegation
    assert "面向环境监测分析和运维管理的智能体" in build_react_system_prompt("assistant")


@pytest.mark.parametrize("mode", ["assistant", "office"])
def test_extra_tools_cannot_restore_professional_execution(mode):
    from app.agent.runtime.agent_runtime import AgentRuntime
    from app.agent.runtime.types import RunState

    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.config = SimpleNamespace(
        extra_tool_names=["execute_postgres_sql_query", "create_report_package"]
    )
    runtime.executor = SimpleNamespace(tool_registry={"submit_result": object()})
    tools = runtime._allowed_tool_names_for_state(
        RunState(session_id="role-test", user_query="test", mode=mode)
    )
    assert "execute_postgres_sql_query" not in tools
    assert "create_report_package" not in tools
    assert "submit_result" in tools


@pytest.mark.parametrize("project", ["default", "guangdong"])
def test_assistant_media_contract_survives_project_prompt_overrides(monkeypatch, project):
    from app.agent.prompts.assistant_role_contract import ASSISTANT_MEDIA_CONTRACT

    monkeypatch.setattr(settings, "project_id", project)
    prompt = build_react_system_prompt("assistant")
    assert ASSISTANT_MEDIA_CONTRACT in prompt
    if project == "default":
        assert "所有图片、图表、文件必须主动发送给用户" not in prompt
        assert "{backend_host} + 相对路径" not in prompt
    assert "不使用通用 read_file、edit_file" not in prompt


def test_web_assistant_routes_formal_reports_to_the_platform_and_keeps_workspace_handoffs(monkeypatch):
    from app.agent.prompts import prompt_builder
    from config.settings import settings

    # 共享默认契约：未声明 assistant_sub_agent_modes 的项目保持轻任务可委派。
    # 广东的重任务委派版由项目侧测试守护。
    monkeypatch.setattr(settings, "project_id", "default")
    monkeypatch.setattr(prompt_builder, "load_project_mode_prompt", lambda mode: "项目自定义助手提示词")
    web_prompt = build_react_system_prompt("assistant", web_assistant_interactive=True)
    legacy_prompt = build_react_system_prompt("assistant")

    assert "项目自定义助手提示词" in web_prompt
    assert "引导用户到项目已开放的「报告」模式完成" in web_prompt
    assert web_prompt.index("1. 正式报告") < web_prompt.index("2. 范围清楚")
    # 委派判据已收敛到工具描述（call_sub_agent / run_agent_workflow）；
    # 提示词只保留「直接做优先、必要时才委派」的分工原则（两版共有）。
    assert "范围清楚且能用当前能力在对话内交付的任务，直接完成" in web_prompt
    assert "报告在报告模式或委派内完成" not in web_prompt
    assert "报告在报告模式或委派内完成" in legacy_prompt
    for mode in ("report", "query", "expert"):
        assert delegation_error("assistant", [mode])
    for mode in ("ppt", "board"):
        assert delegation_error("assistant", [mode]) is None
    assert "幻灯片和画板沿用工作空间升级" in web_prompt


def test_guangdong_scoped_contract_converges_routing_to_tool_descriptions(monkeypatch):
    """广东重任务委派版：提示词不写工具路由，只指向工具描述。"""
    from app.agent.prompts import prompt_builder
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "guangdong")
    monkeypatch.setattr(prompt_builder, "load_project_mode_prompt", lambda mode: "项目自定义助手提示词")
    web_prompt = build_react_system_prompt("assistant", web_assistant_interactive=True)

    # 分工原则保留在提示词
    assert "办公文档阅读与整理、监测与运维取数、知识问答、专家分析、报告正文与文档制作都由你直接完成" in web_prompt
    assert "只有重任务才委派" in web_prompt
    # 具体路由指向工具描述，提示词不再复述判据与文档做法
    assert "run_agent_workflow 描述里的判据" in web_prompt
    for leaked in ("create_report_package", "python-docx", "validate_office", "output_formats"):
        assert leaked not in web_prompt, leaked

"""助手定位：面向环境监测分析和运维管理的智能体，不保留人格与个人事管理。

守三件事：个人事工具不进助手白名单（项目覆盖也恢复不了）、人格与个人档案不进
上下文、助手不召回个人长期记忆。执法备考模式仍保留个人记忆与档案，不受影响。
"""

from unittest.mock import Mock

import pytest

from app.agent.context.context_builder import SimplifiedContextBuilder
from app.agent.prompts import tool_registry
from app.agent.prompts.prompt_builder import build_react_system_prompt
from app.agent.prompts.tool_registry import get_tools_by_mode
from app.agent.react_agent import PERSONAL_MEMORY_MODES, USER_ISOLATED_SESSION_MODES
from config.settings import settings

# 个人事管理：个人记忆与档案、提醒与后台计划、主动通知、事项跟进、使用指导建议。
PERSONAL_AFFAIRS_TOOLS = {
    "manage_assistant_memory",
    "manage_assistant_schedule",
    "send_notification",
    "manage_assistant_tasks",
    "manage_assistant_coaching",
}
# 任务协调与专业能力：委派运行管理、后台派发、历史检索。
PROFESSIONAL_TOOLS = {
    "manage_assistant_runs",
    "spawn",
    "wait_task",
    "session_search",
    "call_sub_agent",
    "run_agent_workflow",
    "list_skills",
    "view_skill",
    "read_file",
    "edit_file",
    "list_session_resources",
    "publish_session_file",
    "read_session_resource",
    "web_search",
    "web_fetch",
    "ask_user_question",
    # 定时任务管理：平台级能力，与个人事管理（提醒/事项跟进）无关。
    "create_scheduled_task",
    "manage_scheduled_tasks",
    "query_scheduled_task_results",
}


@pytest.mark.parametrize("project", ["default", "guangdong", "jiangxi"])
def test_assistant_whitelist_has_no_personal_affairs_tools(monkeypatch, project):
    monkeypatch.setattr(settings, "project_id", project)

    tools = set(get_tools_by_mode("assistant"))

    assert tools.isdisjoint(PERSONAL_AFFAIRS_TOOLS)
    assert PROFESSIONAL_TOOLS <= tools
    # 运行异常查询属定时任务工具配置，不随助手常驻。
    assert "query_runtime_anomalies" not in tools


def test_project_declarations_cannot_restore_personal_tools(monkeypatch):
    monkeypatch.setattr(
        tool_registry, "_get_project_tool_names_by_mode", lambda mode: sorted(PERSONAL_AFFAIRS_TOOLS)
    )
    monkeypatch.setattr(
        tool_registry, "_get_project_extra_tool_names_by_mode", lambda mode: sorted(PERSONAL_AFFAIRS_TOOLS)
    )

    assert set(get_tools_by_mode("assistant")).isdisjoint(PERSONAL_AFFAIRS_TOOLS)


def test_assistant_prompt_states_positioning_and_execution_order():
    prompt = build_react_system_prompt("assistant")

    assert "面向环境监测分析和运维管理的智能体" in prompt
    # 执行方式按顺序判断：直接做 → 已启用插件 → 委派/工作流 → 专属界面 → 如实说明
    order = ["基础工具能直接完成的，直接做", "已启用插件能完成的，直接做", "委派子 Agent 或发起工作流", "申请工作空间升级", "如实说明缺什么能力"]
    positions = [prompt.index(rule) for rule in order]
    assert positions == sorted(positions)
    assert "不编造数据或结论" in prompt


def test_assistant_prompt_carries_no_persona_or_personal_management():
    prompt = build_react_system_prompt("assistant")

    for marker in (
        "用户助理",
        "助理灵魂",
        "像朋友一样",
        "陪伴与做事方式",
        "我如何使用记忆",
        "个人档案",
        "事项",
        "使用教练",
        "MEMORY.md",
        "USER.md",
        # 个人提醒工具名；"到点提醒"作为定时任务的一种用法是合法的，不在此列
        "manage_assistant_schedule",
        "send_notification",
    ):
        assert marker not in prompt, marker


def test_assistant_still_delegates_office_work_and_keeps_media_rules():
    prompt = build_react_system_prompt("assistant")

    assert "格式化文档制作、批量加工交给 office 子 Agent" in prompt
    assert "manage_assistant_runs 查询真实状态" in prompt
    assert "[[chart:已发布文件路径]]" in prompt


def _builder():
    return SimplifiedContextBuilder(Mock(), Mock(), {})


def test_assistant_context_strips_profile_fields_even_if_set_upstream():
    builder = _builder()
    builder.user_preferences = {"assistant_name": "苏小环"}
    builder.user_context = "姓名：张三"
    builder.board_context = {"current_xml": "<xml/>"}
    builder.map_context = {"events": []}

    builder._apply_mode_context_policy("assistant")

    assert builder.user_preferences is None and builder.user_context is None
    assert builder.board_context is None and builder.map_context is None
    assert not hasattr(builder, "soul_context") and not hasattr(builder, "heartbeat_context")


def test_exam_mode_keeps_its_profile_and_preferences():
    builder = _builder()
    builder.current_mode = "enforcement_exam"
    builder.user_preferences = {"assistant_name": "执法备考助手"}
    builder.user_context = "姓名：张三"

    builder._apply_mode_context_policy("enforcement_exam")

    assert builder.user_preferences == {"assistant_name": "执法备考助手"}
    assert builder.user_context == "姓名：张三"
    assert "<user_profile>" in builder._build_long_term_memory_layer()


def test_assistant_never_renders_a_user_profile_layer():
    builder = _builder()
    builder.current_mode = "assistant"
    builder.user_context = "姓名：张三"

    builder._apply_mode_context_policy("assistant")

    assert builder._build_long_term_memory_layer() == ""


def test_assistant_uses_isolated_session_storage_without_personal_memory():
    assert "assistant" not in PERSONAL_MEMORY_MODES
    assert PERSONAL_MEMORY_MODES == {"enforcement_exam"}
    assert USER_ISOLATED_SESSION_MODES == {"assistant", "enforcement_exam"}


async def test_web_assistant_context_no_longer_loads_persona_files(tmp_path, monkeypatch):
    from app.social import user_preferences as user_preferences_module
    from app.social.web_assistant import assistant_personal_context

    monkeypatch.setattr(user_preferences_module, "get_social_dir", lambda: tmp_path / "social")

    context = assistant_personal_context("web:someone")

    assert set(context) == {"user_identifier", "assistant_memory_store", "assistant_user_preferences"}
    assert not (tmp_path / "social" / "memory").joinpath("web_someone", "soul.md").exists()


def test_analyze_no_longer_accepts_persona_parameters():
    import inspect

    from app.agent.react_agent import ReActAgent

    parameters = inspect.signature(ReActAgent.analyze).parameters

    assert {"assistant_soul_file_path", "assistant_user_file_path", "assistant_heartbeat_file_path", "assistant_soul_context"}.isdisjoint(parameters)
    # 执法备考仍需要用户偏好与档案
    assert {"assistant_user_preferences", "assistant_user_context"} <= set(parameters)

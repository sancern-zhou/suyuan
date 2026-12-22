"""工作台对话浮窗的项目侧契约：独立交互模式、只读工具面与提示词职责。"""

from pathlib import Path

import pytest

from app.agent.prompts.prompt_builder import build_react_system_prompt
from app.agent.prompts.tool_registry import get_tool_order
from app.project_config.loader import load_project_context
from app.tools import create_global_tool_registry
from config.settings import settings

REPO_ROOT = Path(__file__).resolve().parents[3]
PROMPT_DIR = REPO_ROOT / "projects" / "jiangsu-ops" / "prompts"

WORK_ORDER_MODE = "jiangsu_work_order_review_chat"
EVENT_MODE = "jiangsu_smart_event_chat"

WORK_ORDER_TOOLS = {
    "read_file",
    "read_session_resource",
    "list_skills",
    "view_skill",
    "workbench_view",
    "jiangsu_fetch_work_order_review_context",
    "jiangsu_fetch_fault_work_orders",
    "jiangsu_fetch_fault_work_order_detail",
    "jiangsu_fetch_review_evidence",
    "jiangsu_fetch_station_data",
    "jiangsu_fetch_qc_task_status",
}
EVENT_TOOLS = {
    "read_session_resource",
    "list_skills",
    "view_skill",
    "workbench_view",
    "jiangsu_smart_event_workspace",
    "jiangsu_fetch_event_judgment",
    "jiangsu_update_smart_event_dispatch_draft",
    "jiangsu_fetch_station_data",
    "jiangsu_fetch_alarm_records",
    "jiangsu_fetch_station_alarm_logs",
    "jiangsu_fetch_station_environment_history",
    "jiangsu_fetch_qc_task_history",
    "jiangsu_fetch_qc_task_status",
    "jiangsu_fetch_fault_work_orders",
    "jiangsu_fetch_fault_work_order_detail",
}
# 项目声明的交互提问模式自动获得 ask_user_question（只提问，不代表批准业务操作）。
INTERACTION_TOOLS = {"ask_user_question"}
# 工作台协作只到意见草稿与待派发工单草稿；正式提交、审核、派单、归档与文件/代码写操作都不进交互工具面。
FORBIDDEN_WRITE_TOOLS = {
    "submit_task_review",
    "jiangsu_submit_fault_work_order_review",
    "jiangsu_submit_smart_event_judgment",
    "jiangsu_prepare_fault_work_order",
    "submit_fault_work_order_review",
    "publish_report",
    "create_report_package",
    "render_report_package",
    "validate_report_package",
    "execute_python",
    "execute_echarts_python",
    "write_file",
    "edit_file",
    "publish_session_file",
}


def _context():
    return load_project_context("jiangsu-ops", repo_root=REPO_ROOT)


def test_workbench_modes_are_registered_as_project_modes_without_navigation_cards():
    context = _context()
    frontend = context.manifest.frontend

    bindings = context.manifest.backend.admin_workbench_modes
    assert bindings[WORK_ORDER_MODE].workbench_id == "jiangsu-fault-work-order-review"
    assert bindings[WORK_ORDER_MODE].kind == "fault_work_order"
    assert bindings[EVENT_MODE].workbench_id == "jiangsu-smart-event-review"
    assert bindings[EVENT_MODE].kind == "smart_event"
    assert WORK_ORDER_MODE in frontend.agent_modes
    assert EVENT_MODE in frontend.agent_modes
    # 只给工作台对话用：没有展示 override，平台首页/侧栏不会多出入口卡片。
    assert WORK_ORDER_MODE not in frontend.agent_mode_overrides
    assert EVENT_MODE not in frontend.agent_mode_overrides
    assert frontend.default_agent_mode == "ops"
    # 运行中纠偏（引导）与结构化提问都按声明开放给两个工作台模式。
    assert frontend.steerable_followup_modes == [WORK_ORDER_MODE, EVENT_MODE]
    backend = context.manifest.backend
    assert backend.steerable_modes == [WORK_ORDER_MODE, EVENT_MODE]
    assert backend.interactive_question_modes == [WORK_ORDER_MODE, EVENT_MODE]


def test_workbench_modes_have_independent_read_only_tool_surfaces():
    context = _context()
    tools_by_mode = context.manifest.backend.agent_mode_tools

    assert set(tools_by_mode[WORK_ORDER_MODE]) == WORK_ORDER_TOOLS
    assert set(tools_by_mode[EVENT_MODE]) == EVENT_TOOLS
    assert WORK_ORDER_MODE != EVENT_MODE
    for mode, expected in ((WORK_ORDER_MODE, WORK_ORDER_TOOLS), (EVENT_MODE, EVENT_TOOLS)):
        assert "workbench_view" in expected
        assert ("read_file" in expected) == (mode == WORK_ORDER_MODE)
        assert not (FORBIDDEN_WRITE_TOOLS & set(tools_by_mode[mode])), mode
    # 工单不暴露事件列表/对照/任务跳转；事件侧保留只读事件查询。
    assert "jiangsu_smart_event_workspace" not in set(tools_by_mode[WORK_ORDER_MODE])
    assert "jiangsu_smart_event_workspace" in set(tools_by_mode[EVENT_MODE])
    # 待派发工单草稿修改只开放给事件工作台，且不包含提交派单工具。
    assert "jiangsu_update_smart_event_dispatch_draft" in set(tools_by_mode[EVENT_MODE])
    assert "jiangsu_update_smart_event_dispatch_draft" not in set(tools_by_mode[WORK_ORDER_MODE])
    # 门禁平台未接入（2026-09-22 下线），事件协作模式不得假装能取门禁数据。
    assert "jiangsu_fetch_door_access_records" not in set(tools_by_mode[EVENT_MODE])
    assert "jiangsu_fetch_door_access_records" not in set(tools_by_mode[WORK_ORDER_MODE])
    # 两个模式都只开放只读补查，不开放正式任务会话或提交工具。
    for mode in (WORK_ORDER_MODE, EVENT_MODE):
        assert context.manifest.backend.admin_workbench_modes[mode].kind in {
            "fault_work_order", "smart_event"
        }

    registry = create_global_tool_registry(context=context)
    registered = set(registry.list_tools())
    for name in WORK_ORDER_TOOLS | EVENT_TOOLS:
        assert name in registered, name


def test_workbench_modes_load_their_prompt_and_exact_tool_order(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")

    expected_titles = {
        WORK_ORDER_MODE: "江苏故障工单审核协作智能体",
        EVENT_MODE: "江苏智能事件研判协作智能体",
    }
    expected_tools = {WORK_ORDER_MODE: WORK_ORDER_TOOLS, EVENT_MODE: EVENT_TOOLS}
    for mode in (WORK_ORDER_MODE, EVENT_MODE):
        order = get_tool_order(mode)
        assert set(order) == expected_tools[mode] | INTERACTION_TOOLS
        # 视图工具、只读上下文工具与提问工具都在最终注入顺序里。
        assert "workbench_view" in order
        assert "ask_user_question" in order
        prompt = build_react_system_prompt(mode)
        assert expected_titles[mode] in prompt
        # 模式提示词是业务口径，不是工具手册；预算守卫另有全模式扫描。
        assert len(prompt) < 12_000


def test_workbench_prompts_follow_business_boundaries_without_tool_manuals():
    work_order_prompt = (PROMPT_DIR / "jiangsu_work_order_review_chat.md").read_text(encoding="utf-8")
    event_prompt = (PROMPT_DIR / "jiangsu_smart_event_chat.md").read_text(encoding="utf-8")

    assert "工单流转" in work_order_prompt
    assert "申报" in work_order_prompt
    assert "实际修复" in work_order_prompt or "现场修复" in work_order_prompt
    assert "数据恢复" in work_order_prompt
    assert "补传" in work_order_prompt
    assert "不得提交审核结论" in work_order_prompt
    assert "人工" in work_order_prompt

    assert "业务时间线" in event_prompt
    assert "已有研判" in event_prompt
    assert "审核版本" in event_prompt
    assert "不得提交正式研判" in event_prompt
    assert "待派发工单" in event_prompt
    assert "保存草稿不等于派单" in event_prompt
    assert "页面回执" in event_prompt
    rules = (PROMPT_DIR.parent / "skills/smart-event-judgment/references/workbench-judgment-rules.md").read_text(encoding="utf-8")
    assert all(term in rules for term in ("工单内容", "现象", "影响", "可能的原因", "120 字"))
    assert "人工" in event_prompt

    # 新提示词写业务口径和输出，不在系统提示词里堆工具名/参数说明。
    for prompt in (work_order_prompt, event_prompt):
        assert "submit_task_review" not in prompt
        assert "jiangsu_submit_" not in prompt
        assert "execute_python" not in prompt
        assert "write_file" not in prompt
        assert "edit_file" not in prompt


def test_station_fault_prompt_keeps_only_normal_diagnosis_guidance():
    prompt = (PROMPT_DIR / "station_fault_diagnosis.md").read_text(encoding="utf-8")

    assert "<work_item>" not in prompt
    assert "workbench_view" not in prompt
    assert "工单号" not in prompt
    assert "人工接管" not in prompt
    # 普通站点诊断职责和工单草案能力仍在。
    assert "站点故障" in prompt
    assert "jiangsu_prepare_fault_work_order" in prompt
    assert "取证顺序" in prompt
    assert "输出结构" in prompt


def test_background_task_modes_keep_their_original_contracts():
    from app.scheduled_tasks.jiangsu_default_tasks import (
        build_jiangsu_fault_work_order_review_task,
        build_jiangsu_smart_event_task,
    )

    work_order_task = build_jiangsu_fault_work_order_review_task()
    assert work_order_task.execution_mode == "custom"
    assert work_order_task.skill_id == "fault-work-order-review"
    assert "jiangsu_submit_fault_work_order_review" in work_order_task.prompt

    event_task = build_jiangsu_smart_event_task()
    assert event_task.execution_mode == "smart_event_external"
    assert event_task.skill_id == "smart-event-judgment"
    assert "jiangsu_submit_smart_event_judgment" in event_task.prompt


def test_workbench_definitions_use_their_own_modes_and_are_open_to_all_users():
    work_order = (REPO_ROOT / "frontend" / "src" / "components" / "management"
                  / "jiangsuFaultWorkOrderReviewWorkbench.js").read_text(encoding="utf-8")
    event = (REPO_ROOT / "frontend" / "src" / "components" / "management"
             / "jiangsuSmartEventWorkbench.js").read_text(encoding="utf-8")

    assert f"agentMode: '{WORK_ORDER_MODE}'" in work_order
    assert f"agentMode: '{EVENT_MODE}'" in event
    assert "adminOnly" not in work_order
    assert "adminOnly" not in event
    # 工作台对话不绑定正式任务会话，只声明模式与标题。
    assert "sessionId" not in work_order
    assert "sessionId" not in event


def test_workbench_judgment_rules_are_declared_and_reachable():
    """P0-03：专业规则从技能引用文件按需读取，SOP 只按可信 sop_id 解析。"""
    from app.tools.jiangsu.workbench_review_context import SOP_INDEX

    skills = REPO_ROOT / "projects" / "jiangsu-ops" / "skills"
    for skill_id, section in (
        ("fault-work-order-review", "工作台只读协作"),
        ("smart-event-judgment", "工作台只读协作"),
    ):
        skill = (skills / skill_id / "SKILL.md").read_text(encoding="utf-8")
        assert section in skill
        assert "references/workbench-judgment-rules.md" in skill
        rules = (skills / skill_id / "references" / "workbench-judgment-rules.md").read_text(encoding="utf-8")
        assert len(rules) > 400

    for sop_id, item in SOP_INDEX.items():
        reference = REPO_ROOT / item["reference"]
        assert reference.is_file(), sop_id
        assert item["title"]

    # 提示词不再承载完整 SOP 正文，只保留职责/流程/输出/边界与技能路由。
    prompt = (PROMPT_DIR / "jiangsu_work_order_review_chat.md").read_text(encoding="utf-8")
    assert "fault-work-order-review" in prompt
    assert "sop_id" in prompt
    assert "M1" not in prompt and "E1" not in prompt and "T1" not in prompt


def test_workbench_modes_are_steerable_and_can_ask_questions(monkeypatch):
    """P0-06：同对象同版本的运行中纠偏按声明开放，其他模式不受影响。"""
    from app.agent.runtime.steering import is_steerable_mode

    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    assert is_steerable_mode(WORK_ORDER_MODE) is True
    assert is_steerable_mode(EVENT_MODE) is True
    # 未声明的江苏模式与共享模式行为不变。
    assert is_steerable_mode("station_fault_diagnosis") is False
    assert is_steerable_mode("assistant") is True
    assert is_steerable_mode("query") is False


@pytest.mark.asyncio
async def test_runtime_accepts_steering_for_same_work_item(monkeypatch):
    """同对象同版本的补充说明进入当前运行；切项后的输入被拒投。"""
    from types import SimpleNamespace

    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")

    import app.agent.runtime.steering as steering_module
    from app.agent.runtime import agent_runtime as runtime_module
    from app.agent.runtime.agent_runtime import AgentRuntime, AgentRuntimeConfig
    from app.agent.runtime.steering import InMemorySteeringStore
    from app.agent.runtime.types import RunState

    class FakeSession:
        def __init__(self):
            self.messages = []

        def add_user_message(self, content):
            self.messages.append(content)

        def add_assistant_message(self, content, **_kwargs):
            self.messages.append(content)

        def get_messages_for_llm(self):
            return list(self.messages)

    class FakeMemory:
        session_id = "session-wb-steer"

        def __init__(self):
            self.session = FakeSession()

        def add_iteration(self, **_kwargs):
            return None

    work_item = {"subject_id": "EVT-1", "review_id": "review_EVT-1",
                 "view": {"instance": "a" * 32, "version": "review_EVT-1:2:awaiting_review"}}
    executor = SimpleNamespace(runtime_metadata={"work_item": work_item})
    runtime = AgentRuntime(AgentRuntimeConfig(
        memory_manager=FakeMemory(), planner=object(), tool_executor=executor,
        context_builder=object(),
    ))
    registry = steering_module.SteeringRegistry(store=InMemorySteeringStore())
    monkeypatch.setattr(runtime_module, "steering_registry", registry)
    state = RunState(session_id="session-wb-steer", user_query="研判", mode=EVENT_MODE,
                     run_id="run-wb-steer")
    await registry.register(state.session_id, state.run_id, state.mode)
    await registry.add_input(state.session_id, "现场正在洒水", work_item=work_item)
    await registry.add_input(
        state.session_id, "另一个事件的补充",
        work_item={"subject_id": "EVT-2", "review_id": "review_EVT-2"},
    )

    events = [event async for event in runtime._apply_steering_inputs(state)]

    kinds = [event["type"] for event in events]
    assert "steering_rejected" in kinds
    assert "steering_applied" in kinds
    applied = next(event for event in events if event["type"] == "steering_applied")
    # R3 起同对象合法选区随输入同步，注入文本带同步说明。
    assert applied["data"]["messages"][0].startswith("现场正在洒水")
    assert "已同步" in applied["data"]["messages"][0]
    assert applied["data"]["inputs"][0]["view_updated"] is True
    # 只有同对象的补充进入上下文；切项输入不在其中。
    assert any(
        message.startswith("【执行中用户补充】现场正在洒水")
        for message in runtime.writer.session.messages
    )
    assert not any("另一个事件" in message for message in runtime.writer.session.messages)


def test_event_modes_delegate_judgment_method_to_skill():
    for name in ("smart_event_external", "smart_event_instrument", "jiangsu_smart_event_chat"):
        text = (PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8")
        assert [line for line in text.splitlines() if line.startswith("## ")] == [
            "## 智能体定位", "## 工作目标", "## 行为边界"]
        assert "smart-event-judgment" in text
        for duplicate in ("六小时", "6 小时", "120 字", "取证顺序", "完全解释", "疑似仪器故障", "rebuttals", "submit_task_review"):
            assert duplicate not in text, (name, duplicate)
        if name != EVENT_MODE:
            assert "受信后台任务" in text and "普通对话" in text

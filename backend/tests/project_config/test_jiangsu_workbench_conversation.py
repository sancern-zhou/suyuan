"""工作台对话浮窗的项目侧契约：独立交互模式、只读工具面与提示词职责。"""

from pathlib import Path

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
    "jiangsu_smart_event_workspace",
    "jiangsu_fetch_fault_work_orders",
    "jiangsu_fetch_fault_work_order_detail",
    "jiangsu_fetch_review_evidence",
    "jiangsu_fetch_station_data",
    "jiangsu_fetch_qc_task_status",
}
EVENT_TOOLS = {
    "read_file",
    "jiangsu_smart_event_workspace",
    "jiangsu_fetch_event_judgment",
    "jiangsu_fetch_station_data",
    "jiangsu_fetch_alarm_records",
    "jiangsu_fetch_station_alarm_logs",
    "jiangsu_fetch_station_environment_history",
    "jiangsu_fetch_qc_task_history",
    "jiangsu_fetch_qc_task_status",
    "jiangsu_fetch_fault_work_orders",
    "jiangsu_fetch_fault_work_order_detail",
}
# 工作台协作只到意见草稿，正式提交、审核、派单、归档与写操作都不进交互工具面。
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


def test_workbench_modes_have_independent_read_only_tool_surfaces():
    context = _context()
    tools_by_mode = context.manifest.backend.agent_mode_tools

    assert set(tools_by_mode[WORK_ORDER_MODE]) == WORK_ORDER_TOOLS
    assert set(tools_by_mode[EVENT_MODE]) == EVENT_TOOLS
    assert WORK_ORDER_MODE != EVENT_MODE
    for mode, expected in ((WORK_ORDER_MODE, WORK_ORDER_TOOLS), (EVENT_MODE, EVENT_TOOLS)):
        assert "jiangsu_smart_event_workspace" in expected
        assert "read_file" in expected
        assert not (FORBIDDEN_WRITE_TOOLS & set(tools_by_mode[mode])), mode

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
        assert set(get_tool_order(mode)) == expected_tools[mode]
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
    assert "外界环境" in event_prompt
    assert "仪器" in event_prompt
    assert "已有研判" in event_prompt
    assert "审核版本" in event_prompt
    assert "不得提交正式研判" in event_prompt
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


def test_workbench_definitions_use_their_own_modes_and_keep_admin_scope():
    work_order = (REPO_ROOT / "frontend" / "src" / "components" / "management"
                  / "jiangsuFaultWorkOrderReviewWorkbench.js").read_text(encoding="utf-8")
    event = (REPO_ROOT / "frontend" / "src" / "components" / "management"
             / "jiangsuSmartEventWorkbench.js").read_text(encoding="utf-8")

    assert f"agentMode: '{WORK_ORDER_MODE}'" in work_order
    assert f"agentMode: '{EVENT_MODE}'" in event
    assert "adminOnly: true" in work_order
    assert "adminOnly: true" in event
    # 工作台对话不绑定正式任务会话，只声明模式与标题。
    assert "sessionId" not in work_order
    assert "sessionId" not in event

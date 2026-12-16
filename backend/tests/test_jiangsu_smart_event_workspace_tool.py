"""Tests for the Jiangsu smart-event workspace agent tool."""

from unittest.mock import AsyncMock, Mock

import pytest

from app.agent.context.execution_context import ExecutionContext
from app.tools.jiangsu import smart_event_workspace
from app.tools.jiangsu.smart_event_workspace import JiangsuSmartEventWorkspaceTool


class _FakeService:
    def __init__(self, event=None):
        self._event = event

    async def get_event(self, event_id):
        assert event_id == "evt-1"
        return self._event


@pytest.mark.asyncio
async def test_show_operation_history_returns_operation_records(monkeypatch):
    event = {
        "event_id": "evt-1",
        "event_status": "已反馈",
        "operation_records": [
            {
                "operation_id": "operation:a",
                "action": "dispatch_order",
                "summary": "已派单维修",
                "actor": {"user_id": "u1", "username": "张三"},
                "created_at": "2026-09-17T10:00:00+08:00",
                "details": {"order_type": "Fault", "assignee": "李四"},
            },
            "not-a-dict",
        ],
    }
    monkeypatch.setattr(
        "app.tools.jiangsu.smart_event_workspace.JiangsuSmartEventService",
        lambda: _FakeService(event),
    )
    result = await JiangsuSmartEventWorkspaceTool().execute(
        command="show_operation_history", event_id="evt-1"
    )

    assert result["success"] is True
    assert result["data"]["event_status"] == "已反馈"
    assert result["data"]["operation_records"] == [
        {
            "operation_id": "operation:a",
            "action": "dispatch_order",
            "summary": "已派单维修",
            "actor": "张三",
            "created_at": "2026-09-17T10:00:00+08:00",
            "details": {"order_type": "Fault", "assignee": "李四"},
        }
    ]
    assert result["data"]["ui_command"]["type"] == "show_operation_history"
    assert "1 条处置记录" in result["summary"]


@pytest.mark.asyncio
async def test_show_operation_history_reports_empty_records(monkeypatch):
    monkeypatch.setattr(
        "app.tools.jiangsu.smart_event_workspace.JiangsuSmartEventService",
        lambda: _FakeService({"event_id": "evt-1", "event_status": "待复核", "operation_records": []}),
    )
    result = await JiangsuSmartEventWorkspaceTool().execute(
        command="show_operation_history", event_id="evt-1"
    )

    assert result["success"] is True
    assert result["data"]["operation_records"] == []
    assert "暂无处置记录" in result["summary"]


@pytest.mark.asyncio
async def test_show_operation_history_fails_for_missing_event(monkeypatch):
    monkeypatch.setattr(
        "app.tools.jiangsu.smart_event_workspace.JiangsuSmartEventService",
        lambda: _FakeService(None),
    )
    result = await JiangsuSmartEventWorkspaceTool().execute(
        command="show_operation_history", event_id="evt-1"
    )

    assert result["success"] is False
    assert "未找到事件" in result["summary"]


@pytest.mark.asyncio
async def test_show_operation_history_requires_event_id():
    result = await JiangsuSmartEventWorkspaceTool().execute(command="show_operation_history")

    assert result["success"] is False
    assert "event_id" in result["summary"]


@pytest.mark.asyncio
async def test_open_event_detail_returns_alarm_content_and_clue_texts(monkeypatch):
    event = {
        "event_id": "evt-1",
        "event_name": "示例站仪器报警线索待研判事件",
        "site_name": "示例站",
        "event_status": "未研判",
        "alarm_content": "PM2.5-TH-2000PM-采样流量的值为15.942L/min，低于限定值【16.199】",
        "primary_clue_tag": "仪器状态超上下限报警",
        "source_alarm_rule_type": "仪器状态超上下限报警",
        "clue_tags": [
            {"tag_id": "a:alarm", "tag_display_text": "报警：仪器状态超上下限报警（采样流量低于限定值）"},
            {"tag_id": "b:alarm", "tag_display_text": "报警：偏差报警（PM2.5 偏差 34.29%）"},
            "not-a-dict",
        ],
    }
    monkeypatch.setattr(
        "app.tools.jiangsu.smart_event_workspace.JiangsuSmartEventService",
        lambda: _FakeService(event),
    )
    result = await JiangsuSmartEventWorkspaceTool().execute(
        command="open_event_detail", event_id="evt-1"
    )

    assert result["success"] is True
    event_payload = result["data"]["event"]
    assert event_payload["alarm_content"] == "PM2.5-TH-2000PM-采样流量的值为15.942L/min，低于限定值【16.199】"
    assert event_payload["clue_texts"] == [
        "报警：仪器状态超上下限报警（采样流量低于限定值）",
        "报警：偏差报警（PM2.5 偏差 34.29%）",
    ]
    assert "alarm_content" in result["summary"]
    assert result["data"]["ui_command"]["type"] == "open_event_detail"


@pytest.mark.asyncio
async def test_open_event_detail_fails_for_missing_event(monkeypatch):
    class _MissingService:
        async def get_event(self, event_id):
            return None

    monkeypatch.setattr(
        "app.tools.jiangsu.smart_event_workspace.JiangsuSmartEventService",
        lambda: _MissingService(),
    )
    result = await JiangsuSmartEventWorkspaceTool().execute(
        command="open_event_detail", event_id="evt-404"
    )

    assert result["success"] is False
    assert "未找到事件" in result["summary"]


class _FakeListService:
    async def list_events(self, **kwargs):
        return {
            "events": [
                {
                    "event_id": "evt-1",
                    "event_name": "示例站偏差报警线索待研判事件",
                    "alarm_content": "数据偏差：PM2.5浓度偏差34.29%，超出20%。",
                    "primary_clue_tag": "偏差报警",
                    "clue_tags": [
                        {"tag_id": "t1", "tag_display_text": "报警：偏差报警（PM2.5 偏差 34.29%）"},
                        {"tag_id": "t2", "tag_display_text": "数据：数据突升（PM10 由 61 变为 90）"},
                    ],
                }
            ],
            "total": 1,
        }


@pytest.mark.asyncio
async def test_event_list_summary_carries_alarm_content_and_clue_texts(monkeypatch):
    monkeypatch.setattr("app.tools.jiangsu.smart_event_workspace.demo_freeze_active", lambda: False)
    monkeypatch.setattr(
        "app.tools.jiangsu.smart_event_workspace.JiangsuSmartEventService",
        lambda: _FakeListService(),
    )
    result = await JiangsuSmartEventWorkspaceTool().execute(command="show_event_list")

    assert result["success"] is True
    event = result["data"]["events"][0]
    assert event["alarm_content"] == "数据偏差：PM2.5浓度偏差34.29%，超出20%。"
    assert event["primary_clue_tag"] == "偏差报警"
    assert event["clue_texts"] == [
        "报警：偏差报警（PM2.5 偏差 34.29%）",
        "数据：数据突升（PM10 由 61 变为 90）",
    ]
    # 原始标签结构不进列表摘要，只保留文本投影
    assert "clue_tags" not in event
    assert result["data"]["ui_command"]["type"] == "show_event_list"


@pytest.fixture
def workbench_context():
    context = ExecutionContext(session_id="test-event", iteration=0, data_manager=None)
    context.runtime_mode = "jiangsu_smart_event_chat"
    context.runtime_metadata["work_item"] = {"subject_id": "evt-1"}
    return context


@pytest.mark.asyncio
@pytest.mark.parametrize("command, args", [
    ("show_event_list", {}),
    ("filter_event_list", {"filters": {"station": "示例站"}}),
    ("compare_events", {"event_ids": ["evt-1", "evt-2"]}),
    ("open_task", {"event_id": "evt-1"}),
    ("open_task", {"task_id": "task-1"}),
    ("open_event_detail", {"event_id": "evt-1"}),
    ("focus_evidence", {"event_id": "evt-1"}),
    ("show_operation_history", {"event_id": "evt-1"}),
    ("workbench_view", {"nodes": ["N"]}),
])
async def test_workbench_blocks_legacy_commands(command, args, workbench_context, monkeypatch):
    service = Mock(side_effect=AssertionError("blocked command must not read data"))
    view = AsyncMock(side_effect=AssertionError("blocked command must not change view"))
    monkeypatch.setattr(smart_event_workspace, "JiangsuSmartEventService", service)
    monkeypatch.setattr(smart_event_workspace, "workbench_view", view)
    result = await JiangsuSmartEventWorkspaceTool().execute(
        command=command, context=workbench_context, runtime_mode="assistant", **args,
    )

    assert result["status"] == "failed"
    assert result["success"] is False
    assert "query_current_event" in result["summary"]
    assert "ui_command" not in result and not result.get("data")
    service.assert_not_called()
    view.assert_not_awaited()


@pytest.mark.asyncio
async def test_tool_adapter_uses_runtime_context_and_returns_current_event_only(workbench_context, monkeypatch):
    from app.agent import tool_adapter

    tool = JiangsuSmartEventWorkspaceTool()
    registry = Mock()
    registry.get_tool.return_value = tool
    registry.get_tool_data.return_value = {"tool": tool, "requires_context": tool.requires_context}
    monkeypatch.setattr(tool_adapter, "global_tool_registry", registry)
    event = {
        "event_id": "evt-1",
        "alarm_content": "采样流量低于限定值",
        "clue_tags": [{"tag_display_text": "PM2.5 仪器报警"}],
        "operation_records": [{"action": "dispatch_order", "summary": "已派单维修"}],
    }
    get_event = AsyncMock(return_value=event)
    monkeypatch.setattr(smart_event_workspace, "JiangsuSmartEventService", lambda: Mock(get_event=get_event))

    blocked = await tool_adapter.call_llm_tool(
        tool.name, __execution_context=workbench_context,
        command="compare_events", event_ids=["evt-1", "evt-2"], context={"runtime_mode": "assistant"},
    )
    assert blocked["status"] == "failed"
    assert "ui_command" not in blocked
    get_event.assert_not_awaited()

    result = await tool_adapter.call_llm_tool(
        tool.name, __execution_context=workbench_context, command="query_current_event",
    )
    get_event.assert_awaited_once_with("evt-1")
    assert result["status"] == "success"
    assert result["data"]["event"]["event_id"] == "evt-1"
    assert result["data"]["event"]["alarm_content"] == "采样流量低于限定值"
    assert result["data"]["event"]["clue_texts"] == ["PM2.5 仪器报警"]
    assert result["data"]["operation_records"][0]["summary"] == "已派单维修"
    assert "ui_command" not in result and "ui_command" not in result["data"]


@pytest.mark.asyncio
async def test_query_current_event_exposes_left_panel_work_order_view(workbench_context, monkeypatch):
    from types import SimpleNamespace

    event = {
        "event_id": "evt-1", "review_id": "review-evt-1", "event_status": "待复核",
        "event_name": "示例站智能事件", "site_name": "示例站", "event_type": "数据异常",
        "event_start_time": "2026-12-10T08:00:00+08:00", "event_end_time": "2026-12-10T09:00:00+08:00",
        "ai_event_type": "疑似仪器故障", "ai_data_impact": "数据无效",
        "alarm_content": "原始告警", "clue_tags": [{"tag_display_text": "疑似仪器故障"}],
        "dispatch_draft_override": {"title": "人工偏好标题"},
        "operation_records": [{
            "operation_id": "op:feedback", "action": "event_feedback", "summary": "收到平台工单反馈",
            "actor": {"username": "system"}, "created_at": "2026-12-10T10:00:00+08:00",
            "details": {"source": "platform_sync", "feedback": "现场已处置", "attachments": ["现场.jpg"]},
        }],
    }

    class _Service:
        async def get_event(self, event_id):
            assert event_id == "evt-1"
            return event

    review = {
        "review_id": "review-evt-1", "version": 2,
        "human_decision": {"action": "reject", "comment": "补证", "actor": {"username": "审核员"}},
    }
    monkeypatch.setattr(smart_event_workspace, "JiangsuSmartEventService", lambda: _Service())
    monkeypatch.setattr(
        "app.services.task_review.load_reviews",
        lambda review_ids, columns=None: {review["review_id"]: review},
    )
    context = SimpleNamespace(
        runtime_mode="jiangsu_smart_event_chat",
        runtime_metadata={"work_item": {"subject_id": "evt-1"}},
    )
    result = await JiangsuSmartEventWorkspaceTool().execute(
        command="query_current_event", context=context, runtime_mode="jiangsu_smart_event_chat",
    )

    assert result["success"] is True
    data = result["data"]
    assert data["event"]["ai_event_type"] == "疑似仪器故障"
    assert data["event"]["ai_data_impact"] == "数据无效"
    work_order = data["work_order"]
    assert work_order["dispatched"] is False
    assert work_order["pending_dispatch"]["title"] == "人工偏好标题"
    assert work_order["pending_dispatch_editable"] is True
    assert work_order["flow_records"][0]["action_label"] == "平台工单反馈"
    assert work_order["flow_records"][0]["feedback"] == "现场已处置"
    assert work_order["human_decision"]["action_label"] == "退回重研"


@pytest.mark.asyncio
@pytest.mark.parametrize("work_item, event_id", [({}, None), ({"subject_id": "evt-1"}, "evt-2")])
async def test_current_event_query_rejects_unbound_or_different_event(work_item, event_id, workbench_context, monkeypatch):
    workbench_context.runtime_metadata["work_item"] = work_item
    service = Mock(side_effect=AssertionError("query must not read an unbound event"))
    monkeypatch.setattr(smart_event_workspace, "JiangsuSmartEventService", service)
    result = await JiangsuSmartEventWorkspaceTool().execute(
        command="query_current_event", event_id=event_id, context=workbench_context,
        work_item={"subject_id": "evt-2"},
    )

    assert result["status"] == "failed" and result["data"] is None
    assert "ui_command" not in result
    service.assert_not_called()


@pytest.mark.asyncio
async def test_work_item_and_tool_arguments_do_not_change_nonworkbench_mode(workbench_context):
    workbench_context.runtime_mode = "smart_inspection"
    result = await JiangsuSmartEventWorkspaceTool().execute(
        command="compare_events", event_ids=["evt-1", "evt-2"],
        context=workbench_context, runtime_mode="jiangsu_smart_event_chat",
    )

    assert result["success"] is True
    assert result["data"]["ui_command"] == {"type": "compare_events", "event_ids": ["evt-1", "evt-2"]}

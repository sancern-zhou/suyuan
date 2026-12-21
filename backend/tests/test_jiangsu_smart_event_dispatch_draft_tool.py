"""Tests for modifying a smart event's pending dispatch draft from workbench chat."""

from types import SimpleNamespace

import pytest

from app.tools.jiangsu.smart_event_dispatch_draft import (
    JiangsuUpdateSmartEventDispatchDraftTool,
)
from config.settings import settings


def _context(**overrides):
    metadata = {
        "work_item": {
            "workbench_id": "jiangsu-smart-event-review",
            "kind": "smart_event",
            "subject_id": "EVT-1",
            "review_id": "review-1",
            "review_version": 2,
            "view": {"version": "review-1:2:awaiting_review"},
        },
        "authenticated_user_id": "u1",
    }
    metadata.update(overrides)
    return SimpleNamespace(runtime_mode="jiangsu_smart_event_chat", runtime_metadata=metadata)


@pytest.fixture(autouse=True)
def _project(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")


@pytest.fixture(autouse=True)
def _not_stale(monkeypatch):
    async def fresh(work_item):
        return {"review_id": "review-1", "version": 2, "summary": "研判摘要"}, False

    monkeypatch.setattr(
        "app.tools.jiangsu.smart_event_dispatch_draft._review_context", fresh
    )


@pytest.mark.asyncio
async def test_update_draft_saves_only_patch_and_returns_refresh_command(monkeypatch):
    calls = {}
    event = {
        "event_id": "EVT-1", "event_status": "待复核", "site_name": "甲站",
        "ai_event_type": "疑似雾炮喷淋",
        "ai_judgment": {"final_response": "研判结论"},
        "dispatch_draft_override": {"title": "人工偏好的标题"},
        "dispatch_draft_updated_at": "2026-12-16T10:00:00+08:00",
        "operation_records": [],
    }

    def fake_update(self, event_id, patch, *, actor=None):
        calls["args"] = (event_id, patch, actor)
        return {**event, "dispatch_draft_override": {**event["dispatch_draft_override"], **patch}}

    monkeypatch.setattr(
        "app.services.jiangsu_smart_event.JiangsuSmartEventService.update_dispatch_draft",
        fake_update,
    )
    result = await JiangsuUpdateSmartEventDispatchDraftTool().execute(
        context=_context(),
        title="新标题",
        urgency_type="紧急",
        description="新的现场核查要求",
    )

    assert result["success"] is True
    assert calls["args"] == (
        "EVT-1",
        {"title": "新标题", "urgency_type": "紧急", "description": "新的现场核查要求"},
        {"user_id": "u1", "username": "u1"},
    )
    assert result["data"]["dispatch_draft"]["title"] == "新标题"
    assert result["data"]["dispatch_draft"]["description"] == "新的现场核查要求"
    assert result["data"]["work_order"]["dispatched"] is False
    assert result["ui_command"] == {"type": "workbench_refresh", "subject": "EVT-1"}
    assert result["data"]["ui_command"] == result["ui_command"]
    assert "尚未提交派单" in result["summary"] and "人工" in result["summary"]


@pytest.mark.asyncio
async def test_update_draft_rejects_unbound_context_modes_and_targets(monkeypatch):
    monkeypatch.setattr(
        "app.services.jiangsu_smart_event.JiangsuSmartEventService.update_dispatch_draft",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not save")),
    )
    tool = JiangsuUpdateSmartEventDispatchDraftTool()

    wrong_mode = _context()
    wrong_mode.runtime_mode = "jiangsu_work_order_review_chat"
    cases = [
        (wrong_mode, {"title": "x"}, "只能在智能事件研判工作台"),
        (SimpleNamespace(runtime_mode="jiangsu_smart_event_chat", runtime_metadata={}), {"title": "x"}, "当前事件"),
        (_context(work_item={"subject_id": "EVT-1"}), {"title": "x"}, "未绑定智能事件研判工作台"),
        (_context(work_item={"workbench_id": "other", "kind": "smart_event", "subject_id": "EVT-1"}), {"title": "x"}, "未绑定智能事件研判工作台"),
        (_context(), {}, "至少提供一项"),
        (SimpleNamespace(runtime_mode="jiangsu_smart_event_chat", runtime_metadata={"scheduled_task": {"task_id": "t"}, "work_item": {"subject_id": "EVT-1"}}), {"title": "x"}, "只能在智能事件工作台对话"),
    ]
    for context, kwargs, expected in cases:
        result = await tool.execute(context=context, **kwargs)
        assert result["success"] is False, (context, kwargs)
        assert expected in result["summary"]


@pytest.mark.asyncio
async def test_update_draft_reports_stale_page_and_service_rejections(monkeypatch):
    tool = JiangsuUpdateSmartEventDispatchDraftTool()

    async def stale(work_item):
        return {"review_id": "review-1", "version": 3}, True

    monkeypatch.setattr("app.tools.jiangsu.smart_event_dispatch_draft._review_context", stale)
    result = await tool.execute(context=_context(), title="新标题")
    assert result["success"] is False and "刷新工作台" in result["summary"]

    async def fresh(work_item):
        return {"review_id": "review-1", "version": 2}, False

    monkeypatch.setattr("app.tools.jiangsu.smart_event_dispatch_draft._review_context", fresh)
    for code, expected in (
        ("smart_event_already_dispatched", "已派单"),
        ("smart_event_dispatch_not_allowed", "当前事件状态不允许"),
        ("smart_event_archived", "已归档"),
    ):
        def raise_error(self, event_id, patch, *, actor=None, code=code):
            raise ValueError(code)

        monkeypatch.setattr(
            "app.services.jiangsu_smart_event.JiangsuSmartEventService.update_dispatch_draft",
            raise_error,
        )
        result = await tool.execute(context=_context(), title="新标题")
        assert result["success"] is False and expected in result["summary"]

    def raise_validation(self, event_id, patch, *, actor=None):
        raise ValueError("工单标题不能为空。")

    monkeypatch.setattr(
        "app.services.jiangsu_smart_event.JiangsuSmartEventService.update_dispatch_draft",
        raise_validation,
    )
    result = await tool.execute(context=_context(), title=" ")
    assert result["success"] is False and "工单标题" in result["summary"]

"""智能事件派单微信群推送挂接测试：入队字段、跳过原因、失败不影响派单响应。"""

from __future__ import annotations

import json

import pytest

from app.api.jiangsu_smart_event_routes import _enqueue_dispatch_wechat_push
from app.api.jiangsu_smart_event_routes import SmartEventDispatchOrderRequest
from app.scenarios.jiangsu_wechat_push import dispatch_routing
from app.scenarios.jiangsu_wechat_push import wechat_push_queue as queue


def _request(**overrides) -> SmartEventDispatchOrderRequest:
    payload = {
        "order_type": "InstrumentFault",
        "urgency_type": "Urgent",
        "issued_types": ["App"],
        "assignee": "张运维",
        "title": "示范站仪器故障处置",
        "description": "仪器数据中断，需现场排查。",
    }
    payload.update(overrides)
    return SmartEventDispatchOrderRequest(**payload)


def _event(**overrides) -> dict:
    event = {
        "id": "evt-1",
        "event_id": "evt-1",
        "site_id": "320382004",
        "site_name": "示范站",
        "city_name": "徐州市",
        "district_name": "贾汪区",
        "platform_order_type": "InstrumentFault",
    }
    event.update(overrides)
    return event


def _patch_registry(monkeypatch, tmp_path):
    monkeypatch.setattr(
        queue, "get_data_registry", lambda: tmp_path
    )


def test_enqueue_dispatch_push_queues_message_with_target_group(
    tmp_path, monkeypatch
):
    _patch_registry(monkeypatch, tmp_path)

    async def fake_resolve(site_id, *, root=None, pg_dsn=None):
        assert site_id == "320382004"
        return {"ok": True, "unit_name": "江苏苏力", "group_name": "江苏苏力运维群"}

    monkeypatch.setattr(dispatch_routing, "resolve_station_group", fake_resolve)

    push = _await_(
        _enqueue_dispatch_wechat_push(
            event_id="evt-1",
            event=_event(),
            request=_request(),
            platform_result={"status": "synced", "work_order_code": "FA2601"},
        )
    )

    assert push["status"] == "queued"
    assert push["target_group"] == "江苏苏力运维群"
    assert push["operation_unit"] == "江苏苏力"
    assert push["message_id"]
    pending = queue.list_pending_messages(root=tmp_path)
    assert len(pending) == 1
    message = pending[0]
    assert message["kind"] == "smart_event_dispatch"
    assert message["target_group"] == "江苏苏力运维群"
    assert message["text"].startswith("【智能事件派单】")
    assert "示范站（320382004）" in message["text"]
    assert "FA2601（已同步）" in message["text"]
    assert message["metadata"]["event_id"] == "evt-1"
    assert message["metadata"]["operation_unit"] == "江苏苏力"
    assert message["metadata"]["platform_order_code"] == "FA2601"
    stored = json.loads(
        (tmp_path / queue.QUEUE_DIR_NAME / queue.PENDING_DIR / f"{message['id']}.json")
        .read_text(encoding="utf-8")
    )
    assert stored["target_group"] == "江苏苏力运维群"


def test_enqueue_dispatch_push_skips_when_unit_unresolved(tmp_path, monkeypatch):
    _patch_registry(monkeypatch, tmp_path)

    async def fake_resolve(site_id, *, root=None, pg_dsn=None):
        return {"ok": False, "reason": "operation_unit_not_found"}

    monkeypatch.setattr(dispatch_routing, "resolve_station_group", fake_resolve)

    push = _await_(
        _enqueue_dispatch_wechat_push(
            event_id="evt-1",
            event=_event(),
            request=_request(),
            platform_result=None,
        )
    )

    assert push == {"status": "skipped", "reason": "operation_unit_not_found"}
    assert queue.list_pending_messages(root=tmp_path) == []


def test_enqueue_dispatch_push_failure_does_not_raise(tmp_path, monkeypatch):
    _patch_registry(monkeypatch, tmp_path)

    async def fake_resolve(site_id, *, root=None, pg_dsn=None):
        return {"ok": True, "unit_name": "江苏苏力", "group_name": "江苏苏力运维群"}

    monkeypatch.setattr(dispatch_routing, "resolve_station_group", fake_resolve)

    def broken_enqueue(*args, **kwargs):
        raise RuntimeError("磁盘写失败")

    monkeypatch.setattr(queue, "enqueue_wechat_message", broken_enqueue)

    push = _await_(
        _enqueue_dispatch_wechat_push(
            event_id="evt-1",
            event=_event(),
            request=_request(),
            platform_result=None,
        )
    )

    assert push == {"status": "failed", "reason": "enqueue_failed"}


def test_enqueue_dispatch_push_reports_unit_query_failure(tmp_path, monkeypatch):
    """数据库不可达时区别于入队失败：unit_query_failed，派单响应不受影响。"""
    _patch_registry(monkeypatch, tmp_path)

    async def failing_resolve(site_id, *, root=None, pg_dsn=None):
        raise RuntimeError("OPS_MART_DATABASE_URL 未配置")

    monkeypatch.setattr(dispatch_routing, "resolve_station_group", failing_resolve)

    push = _await_(
        _enqueue_dispatch_wechat_push(
            event_id="evt-1",
            event=_event(),
            request=_request(),
            platform_result=None,
        )
    )

    assert push == {"status": "failed", "reason": "unit_query_failed"}
    assert queue.list_pending_messages(root=tmp_path) == []


def _await_(coro):
    import asyncio

    return asyncio.run(coro)

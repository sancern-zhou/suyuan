import json

import pytest
from fastapi import HTTPException

from app.core.routing import ROUTER_REGISTRY, project_router_specs


def test_smart_event_router_is_registered():
    # 江苏路由登记在项目扩展点（projects/jiangsu-ops/backend/routes），不在共享注册表。
    assert "app.api.jiangsu_smart_event_routes" not in {spec.module for spec in ROUTER_REGISTRY}
    assert any(
        spec.module == "app.api.jiangsu_smart_event_routes"
        for spec in project_router_specs("jiangsu-ops")
    )


def test_video_image_helpers_pick_rows_from_evidence_package_and_legacy():
    from app.api.jiangsu_smart_event_routes import _pick_video_image_row, _video_image_rows

    event = {"evidence_package": {"sources": {"video": {"data": [
        {"alarm_id": 5, "image_path": "backend/data/p5.jpg", "image_available": True},
        {"alarm_id": 6, "image_available": True},
    ]}}}}
    rows = _video_image_rows(event)
    assert [row["alarm_id"] for row in rows] == [5, 6]
    assert _pick_video_image_row(rows, index=0, alarm_id=None)["alarm_id"] == 5
    assert _pick_video_image_row(rows, index=0, alarm_id="6")["alarm_id"] == 6
    assert _pick_video_image_row(rows, index=5, alarm_id=None) is None
    legacy = {"evidence": {"video": {"metadata": {"image_path": "legacy.png"}}}}
    assert _video_image_rows(legacy)[0]["image_path"] == "legacy.png"
    assert _video_image_rows({"evidence": {"video": [{"image_path": "a.png"}]}})[0]["image_path"] == "a.png"


def test_smart_event_router_exposes_workbench_queue_and_detail_routes():
    from app.api.jiangsu_smart_event_routes import router

    paths = [route.path for route in router.routes]
    methods_by_path = {route.path: tuple(sorted(route.methods or [])) for route in router.routes}
    assert methods_by_path["/api/jiangsu/smart-events/workbench"] == ("GET",)
    assert methods_by_path["/api/jiangsu/smart-events/{event_id}/workbench"] == ("GET",)
    # /workbench 必须排在 /{event_id} 之前，否则被当成事件编号
    assert paths.index("/api/jiangsu/smart-events/workbench") < paths.index("/api/jiangsu/smart-events/{event_id}")


async def test_workbench_queue_route_maps_argument_errors_to_422(monkeypatch):
    from app.api import jiangsu_smart_event_routes as routes
    from app.services import jiangsu_smart_event_db as smart_event_db

    # 参数在取数前校验：不接数据库，协程在当前事件循环上直接跑
    async def passthrough(coroutine):
        return await coroutine

    monkeypatch.setattr(smart_event_db, "smart_event_db_enabled", lambda: True)
    monkeypatch.setattr("app.db.sync_bridge.run_db_async", passthrough)
    for query in ({"stage": "pending"}, {"date_from": "2026-13-01"}, {"date_to": "not-a-date"}):
        with pytest.raises(HTTPException) as rejected:
            await routes.list_smart_event_workbench(user=None, **query)
        assert rejected.value.status_code == 422


async def test_smart_event_workbench_detail_returns_current_review_and_dispatch_draft(monkeypatch):
    from app.api import jiangsu_smart_event_routes as routes

    event = {"event_id": "e1", "event_status": "待复核", "review_id": "r1", "site_name": "甲站",
             "event_type": "疑似雾炮喷淋", "ai_event_type": "疑似雾炮喷淋",
             "clue_tags": [{"tag_id": "t1", "tag_name": "疑似雾炮喷淋"}]}
    review = {"review_id": "r1", "status": "pending_review", "version": 2, "sections": [], "history": [{"big": True}]}

    class FakeService:
        async def get_event(self, event_id, **query):
            assert event_id == "e1"
            return dict(event)

        async def alarm_push_state(self):
            return {"alarm_notifications": {
                "t1": {"status": "queued", "message_id": "wx-alarm-" + "a" * 32, "group": "江苏苏力",
                       "count": 1, "queued_at": "2026-12-25T01:10:00+08:00", "at": "2026-12-25T01:00:00+08:00"}}}

    captured = {}

    def fake_load_reviews(ids, *, columns=None):
        captured["ids"], captured["columns"] = ids, columns
        return {"r1": review}

    from app.scenarios.jiangsu_wechat_push import wechat_push_queue
    monkeypatch.setattr(routes, "JiangsuSmartEventService", FakeService)
    monkeypatch.setattr(routes, "load_reviews", fake_load_reviews)
    monkeypatch.setattr(wechat_push_queue, "message_status", lambda message_id, **kw: "sent")
    monkeypatch.setattr(wechat_push_queue, "find_message", lambda message_id, **kw: {"text": "【智能事件告警】甲站\n推送正文"})
    from types import SimpleNamespace
    response = await routes.get_smart_event_workbench("e1", user=SimpleNamespace(username="运维甲"))
    payload = json.loads(response.body)
    assert captured["ids"] == ["r1"]
    assert "history" not in captured["columns"] and "sections" in captured["columns"]
    assert payload["review"] == review
    assert payload["platform_order_types"][0] == {"value": "PersonIntrusion", "label": "人员入侵报警"}
    assert payload["event"]["platform_order_type"] == "FogCannon"
    assert payload["event"]["platform_order_type_label"] == "雾炮喷淋报警"
    assert payload["event"]["dispatch_draft"]["assignee"] == "运维处置人员"
    assert payload["event"]["dispatch_draft"]["title"] == "甲站智能事件处置工单"
    push, = payload["event"]["alarm_pushes"]
    assert push["delivery"] == "sent" and push["group"] == "江苏苏力" and push["tag_ids"] == ["t1"]
    # 推送正文按 message_id 从推送队列取回，随详情接口下发（时间线「推送告警」弹窗用）
    assert push["content"] == "【智能事件告警】甲站\n推送正文"
    assert payload["event"]["alarm_notices"]["t1"]["status"] == "queued"
    # 装饰字段写回的是返回给前端的副本，原始事件对象不被改动
    assert "dispatch_draft" not in event
    assert "alarm_pushes" not in event

    async def missing(event_id, **query):
        return None

    monkeypatch.setattr(routes, "JiangsuSmartEventService", type("MissingService", (), {"get_event": staticmethod(missing)}))
    with pytest.raises(HTTPException) as not_found:
        await routes.get_smart_event_workbench("e404", user=None)
    assert not_found.value.status_code == 404


def test_smart_event_router_exposes_human_closure_routes():
    from app.api.jiangsu_smart_event_routes import router

    paths = {(route.path, tuple(sorted(route.methods or []))) for route in router.routes}
    assert ("/api/jiangsu/smart-events/{event_id}/ai-judgments", ("POST",)) not in paths
    assert ("/api/jiangsu/smart-events/{event_id}/operations", ("POST",)) in paths
    assert ("/api/jiangsu/smart-events/{event_id}/archive", ("POST",)) not in paths
    from app.api.task_review_routes import router as review_router
    review_paths = {(route.path, tuple(sorted(route.methods or []))) for route in review_router.routes}
    assert ("/api/task-reviews/{review_id}/decision", ("POST",)) in review_paths


def test_smart_event_router_exposes_manual_ai_dispatch_route():
    from app.api.jiangsu_smart_event_routes import router

    paths = {(route.path, tuple(sorted(route.methods or []))) for route in router.routes}
    assert ("/api/jiangsu/smart-events/{event_id}/ai-dispatch", ("POST",)) in paths


def test_smart_event_router_exposes_disposal_closure_routes():
    from app.api.jiangsu_smart_event_routes import router

    paths = {(route.path, tuple(sorted(route.methods or []))) for route in router.routes}
    assert ("/api/jiangsu/smart-events/{event_id}/dispatch-order", ("POST",)) in paths
    # 事件反馈不再由人工提交：平台工单完结时由回流抓取器自动写入并触发增量研判
    assert ("/api/jiangsu/smart-events/{event_id}/feedback", ("POST",)) not in paths


def test_smart_event_worker_router_exposes_dispatch_internal_route_only():
    from app.api.jiangsu_smart_event_worker_routes import router

    paths = {(route.path, tuple(sorted(route.methods or []))) for route in router.routes}
    assert ("/internal/jiangsu/smart-events/{event_id}/feedback", ("POST",)) not in paths
    assert ("/internal/jiangsu/smart-events/{event_id}/ai-dispatch", ("POST",)) in paths


def test_worker_proxy_covers_dispatch_suffix_only():
    from app.core.jiangsu_smart_event_worker_proxy import (
        build_worker_jiangsu_smart_event_dispatch_url,
        should_proxy_jiangsu_smart_event_dispatch,
    )

    assert should_proxy_jiangsu_smart_event_dispatch(
        "/api/jiangsu/smart-events/alarm:1/ai-dispatch", "POST", "web"
    )
    assert not should_proxy_jiangsu_smart_event_dispatch(
        "/api/jiangsu/smart-events/alarm:1/feedback", "POST", "web"
    )
    assert not should_proxy_jiangsu_smart_event_dispatch(
        "/api/jiangsu/smart-events/alarm:1/feedback", "GET", "web"
    )
    assert not should_proxy_jiangsu_smart_event_dispatch(
        "/api/jiangsu/smart-events/alarm:1/feedback", "POST", "worker"
    )
    assert build_worker_jiangsu_smart_event_dispatch_url(
        "http://worker:8012", "/api/jiangsu/smart-events/alarm:1/ai-dispatch"
    ) == "http://worker:8012/internal/jiangsu/smart-events/alarm:1/ai-dispatch"

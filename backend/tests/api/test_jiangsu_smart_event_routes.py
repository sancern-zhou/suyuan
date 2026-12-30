import asyncio
import json
from pathlib import Path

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


def test_smart_event_router_exposes_on_demand_qc_task_detail_route():
    from app.api.jiangsu_smart_event_routes import router

    paths = {(route.path, tuple(sorted(route.methods or []))) for route in router.routes}
    # 质控详情按需现查，只读；建包接口（POST /{event_id}/qc-tasks）不存在
    assert ("/api/jiangsu/smart-events/{event_id}/qc-tasks/{r_id}", ("GET",)) in paths
    assert ("/api/jiangsu/smart-events/{event_id}/qc-tasks/{r_id}", ("POST",)) not in paths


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


async def test_maintenance_counts_are_scoped_to_each_event(monkeypatch):
    from app.api import jiangsu_smart_event_routes as routes

    class Service:
        async def list_events(self, **kwargs):
            return {"events": [{"clue_tags": [{"tag_id": 1}, {"tag_id": 2}, {"tag_id": 1}]},
                               {"clue_tags": [{"tag_id": 3}]}]}

        async def alarm_push_state(self):
            return {"alarm_notifications": {"1": {"reason": "maintenance"}, "2": {"status": "queued"},
                                            "3": {"status": "repeat"}, "4": {"status": "maintenance"}}}

    monkeypatch.setattr(routes, "JiangsuSmartEventService", Service)
    result = await routes.list_smart_events(refresh=False)
    assert [row["maintenance_count"] for row in result["events"]] == [1, 0]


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


async def test_workbench_detail_attaches_app_fault_order_views_without_server_paths(monkeypatch, tmp_path):
    """关联故障单带完整视图；附件只留元数据，本机路径与平台文件路径不出接口；没有视图的单为 None。"""
    from app.api import jiangsu_smart_event_routes as routes
    from app.services import jiangsu_smart_event_app_orders as orders

    event = {"event_id": "e1", "event_status": "待反馈", "app_fault_orders": {
        "FA1": {"workingOrderCode": "FA1", "orderStatus": "Doing"}, "FA2": {"workingOrderCode": "FA2"}}}
    monkeypatch.setattr(orders, "get_data_registry", lambda: tmp_path)
    orders.view_path("FA1").parent.mkdir(parents=True, exist_ok=True)
    orders.view_path("FA1").write_text(json.dumps({"built_at": "2026-12-27T09:00:00+08:00", "data": {
        "order": {"workingOrderCode": "FA1", "orderTitle": "CO 零点漂移"},
        "wo": {"workingOrderCode": "FA1"}, "details": [{"processStatus": "已处理"}],
        "attachments": [{"fileName": "现场.jpg", "filePath": "/NewFiles/x/a1.jpg", "download_status": "success",
                         "local_path": "backend/data/x.jpg", "content_type": "image/jpeg", "size_bytes": 10}],
    }}, ensure_ascii=False), encoding="utf-8")

    class FakeService:
        async def get_event(self, event_id, **query):
            assert event_id == "e1"
            return dict(event)

        async def alarm_push_state(self):
            return {}

    monkeypatch.setattr(routes, "JiangsuSmartEventService", FakeService)
    monkeypatch.setattr(routes, "load_reviews", lambda ids, *, columns=None: {})
    response = await routes.get_smart_event_workbench("e1", user=None)
    linked = json.loads(response.body)["event"]["app_fault_orders"]
    assert linked["FA1"]["view"]["built_at"] == "2026-12-27T09:00:00+08:00"
    assert linked["FA1"]["view"]["data"]["order"]["orderTitle"] == "CO 零点漂移"
    assert linked["FA1"]["view"]["data"]["attachments"] == [
        {"fileName": "现场.jpg", "download_status": "success", "content_type": "image/jpeg", "size_bytes": 10}]
    assert linked["FA2"]["view"] is None
    body = response.body.decode("utf-8")
    assert "local_path" not in body and "NewFiles" not in body and "x.jpg" not in body


async def test_app_fault_order_attachment_route_serves_only_linked_order_files(monkeypatch, tmp_path):
    """附件接口只认本事件关联的单，文件必须在该单的附件目录内且已下载成功。"""
    from app.api import jiangsu_smart_event_routes as routes
    from app.services import jiangsu_smart_event_app_orders as orders
    from app.services.jiangsu_smart_event import JiangsuSmartEventService

    registry = tmp_path
    order_dir = registry / "work_order_review_attachments" / "FA1"
    order_dir.mkdir(parents=True)
    target = order_dir / "abc-现场.jpg"
    target.write_bytes(b"jpeg-bytes")
    outside = registry / "outside.jpg"
    outside.write_bytes(b"x")
    monkeypatch.setattr(orders, "get_data_registry", lambda: registry)
    monkeypatch.setattr("app.tools.jiangsu.fault_diagnosis.get_data_registry", lambda: registry)
    orders.view_path("FA1").parent.mkdir(parents=True, exist_ok=True)
    orders.view_path("FA1").write_text(json.dumps({"built_at": "t", "data": {"attachments": [
        {"fileName": "现场.jpg", "download_status": "success", "local_path": str(target),
         "content_type": "image/jpeg", "size_bytes": 10},
        {"fileName": "未下载.jpg", "download_status": "failed"},
        {"fileName": "越界.jpg", "download_status": "success", "local_path": str(outside)},
    ]}}, ensure_ascii=False), encoding="utf-8")
    event = {"event_id": "e1", "app_fault_orders": {"FA1": {"workingOrderCode": "FA1"}}}

    class FakeService:
        async def aload_store(self, *, event_ids=None):
            assert event_ids == {"e1"}
            return {"events": [dict(event)]}

        _stored_event = staticmethod(JiangsuSmartEventService._stored_event)

    monkeypatch.setattr(routes, "JiangsuSmartEventService", FakeService)
    served = await routes.get_smart_event_app_fault_order_attachment("e1", "FA1", 0, user=None)
    assert Path(served.path) == target and served.media_type == "image/jpeg"
    assert served.headers["x-content-type-options"] == "nosniff"
    # 未下载成功、文件不在该单附件目录内：都是 404「不可用」；越界序号：404「不存在」
    # 未下载成功、文件不在该单附件目录内：都是 404「不可用」；越界序号：404「不存在」
    for index, detail in ((1, "attachment_not_available"), (2, "attachment_not_available"), (3, "attachment_not_found"),
                          (-1, "attachment_not_found")):
        with pytest.raises(HTTPException) as rejected:
            await routes.get_smart_event_app_fault_order_attachment("e1", "FA1", index, user=None)
        assert (rejected.value.status_code, rejected.value.detail) == (404, detail)
    with pytest.raises(HTTPException) as unlinked:
        await routes.get_smart_event_app_fault_order_attachment("e1", "FA9", 0, user=None)
    assert (unlinked.value.status_code, unlinked.value.detail) == (404, "app_fault_order_not_found")

    class MissingService(FakeService):
        async def aload_store(self, *, event_ids=None):
            return {"events": []}

    monkeypatch.setattr(routes, "JiangsuSmartEventService", MissingService)
    with pytest.raises(HTTPException) as missing:
        await routes.get_smart_event_app_fault_order_attachment("e404", "FA1", 0, user=None)
    assert missing.value.status_code == 404


QC_ROW = {
    "rId": "qc-0001", "rStart": "2026-12-04T07:00:00", "rStartStr": "2026-12-04 07:00:00", "endTimeStr": "2026-12-04 07:31:58",
    "stationCode": "3093A", "stationName": "甲站", "uniqueCode": "U3093A", "poll": "PM2.5", "qcType": "跨度检查",
    "qcResult": "不合格，相对误差超控制限", "tStatus": 0, "tStatusStr": "执行完成", "rValue": "335.90", "inac": "-0.160000",
}
QC_EVENT = {"event_id": "e1", "evidence_package": {"sources": {"qc_history": {"status": "success", "data": [QC_ROW, "坏行", {"rId": "qc-0002"}]}}}}


def _qc_service(event):
    class FakeService:
        async def get_event(self, event_id, **query):
            assert event_id == "e1"
            return dict(event) if event is not None else None

    return FakeService


async def test_qc_task_detail_route_reads_local_bundle_for_tasks_in_event_evidence(monkeypatch):
    """质控详情按需现查：只认事件证据里出现过的任务，r_start 取证据行；详情结构与对话侧 qc_task_detail 同构。"""
    from app.api import jiangsu_smart_event_routes as routes
    from app.tools.jiangsu import fault_diagnosis as fd

    calls = []

    async def bundle(r_id, r_start):
        calls.append((r_id, r_start))
        return (
            {"rId": r_id, "stationCode": "3093A", "stationName": "甲站", "uniqueCode": "U3093A", "poll": "PM2.5", "qcType": "跨度检查"},
            {"HistoryDetail": {"TaskStatus": 0, "QCResult": "不合格，相对误差超控制限", "RelevantValue": 335.9, "Inaccuracy": -0.16,
                               "TaskTypeName": "跨度检查"},
             "Steps": [{"StepName": "采样", "Status": 2, "Actions": [{"ActionName": "流量检查", "ActionParameter": "2.1", "Status": 2}]}],
             "ResultValues": [{"DataName": "斜率", "DataValue": "1.02"}],
             "StrStartTime": "2026-12-04 07:00:00", "StrEndTime": "2026-12-04 07:31:58", "ZeroAirFlow": "3000 SCCM"},
            [{"recordTime": "2026-12-04 07:05:00", "target": "流量", "message": "开始检查", "strEvent": "", "userName": "sys"}],
            [{"dataValue": "1.2", "timePoint": "2026-12-04 07:01:00", "unit": "ppb", "isQCing": True}],
        )

    monkeypatch.setattr(routes, "JiangsuSmartEventService", _qc_service(QC_EVENT))
    monkeypatch.setattr(fd, "_load_qc_task_bundle", bundle)
    response = await routes.get_smart_event_qc_task_detail("e1", " qc-0001 ", user=None)
    payload = json.loads(response.body)
    assert calls == [("qc-0001", "2026-12-04T07:00:00")]
    assert payload["status"] == "success" and payload["message"] is None
    task = payload["detail"]["task"]
    assert (task["r_id"], task["station_name"], task["qc_type"], task["poll"]) == ("qc-0001", "甲站", "跨度检查", "PM2.5")
    assert task["qc_result"] == "不合格，相对误差超控制限" and task["task_status_label"] == "结束"
    assert task["relevant_value"] == 335.9 and task["inaccuracy"] == -0.16
    assert payload["detail"]["steps"] == [{"name": "采样", "status": 2.0, "actions": [{"name": "流量检查", "value": "2.1", "status": 2.0}]}]
    assert payload["detail"]["result_values"] == [{"name": "斜率", "value": "1.02"}]
    assert payload["detail"]["run_logs"][0]["record_time"] == "2026-12-04 07:05:00"
    assert payload["detail"]["curve"] == [{"time_point": "2026-12-04 07:01:00", "value": 1.2, "unit": "ppb", "is_qcing": True, "flag": None}]


async def test_qc_task_detail_route_degrades_to_summary_until_local_tables_sync(monkeypatch):
    """本地状态表按日同步：任务还没同步到时不报错，回 pending_sync 与证据行里已有的任务概要。"""
    from app.api import jiangsu_smart_event_routes as routes
    from app.tools.jiangsu import fault_diagnosis as fd

    async def missing(r_id, r_start):
        raise ValueError(f"本地同步表未找到该质控任务状态(rid={r_id})")

    monkeypatch.setattr(routes, "JiangsuSmartEventService", _qc_service(QC_EVENT))
    monkeypatch.setattr(fd, "_load_qc_task_bundle", missing)
    response = await routes.get_smart_event_qc_task_detail("e1", "qc-0001", user=None)
    payload = json.loads(response.body)
    assert payload["status"] == "pending_sync" and "还没同步到" in payload["message"]
    task = payload["detail"]["task"]
    assert (task["station_name"], task["qc_type"], task["qc_result"]) == ("甲站", "跨度检查", "不合格，相对误差超控制限")
    assert task["task_status_label"] == "执行完成" and task["relevant_value"] == 335.9 and task["inaccuracy"] == -0.16
    assert (task["start_time"], task["end_time"]) == ("2026-12-04 07:00:00", "2026-12-04 07:31:58")
    assert (payload["detail"]["steps"], payload["detail"]["curve"], payload["detail"]["run_logs"]) == ([], [], [])


async def test_qc_task_detail_route_only_serves_tasks_listed_in_the_event(monkeypatch):
    from app.api import jiangsu_smart_event_routes as routes
    from app.tools.jiangsu import fault_diagnosis as fd

    async def unexpected(r_id, r_start):
        raise AssertionError("不在事件证据里的任务不应查库")

    monkeypatch.setattr(fd, "_load_qc_task_bundle", unexpected)
    monkeypatch.setattr(routes, "JiangsuSmartEventService", _qc_service(QC_EVENT))
    for r_id in ("qc-9", "", "   ", "x" * 65):
        with pytest.raises(HTTPException) as rejected:
            await routes.get_smart_event_qc_task_detail("e1", r_id, user=None)
        assert rejected.value.status_code == 404
        assert rejected.value.detail == {"code": "qc_task_not_in_event", "message": "该质控任务不在本事件的证据里"}
    monkeypatch.setattr(routes, "JiangsuSmartEventService", _qc_service(None))
    with pytest.raises(HTTPException) as missing_event:
        await routes.get_smart_event_qc_task_detail("e1", "qc-0001", user=None)
    assert missing_event.value.status_code == 404
    assert missing_event.value.detail["code"] == "smart_event_not_found"
    # 证据包缺质控来源或整包缺失：同样视为任务不在事件里
    assert routes._qc_history_row({"evidence_package": {"sources": {}}}, "qc-0001") is None
    assert routes._qc_history_row({"evidence_package": None}, "qc-0001") is None


async def test_qc_task_detail_route_maps_storage_failures_to_503(monkeypatch):
    """库连不上、超时、库未配置都不是「还没同步」：按暂时不可用回 503，不能让一次点击变成 500 或误导成等待同步。"""
    from app.api import jiangsu_smart_event_routes as routes
    from app.tools.jiangsu import fault_diagnosis as fd

    monkeypatch.setattr(routes, "JiangsuSmartEventService", _qc_service(QC_EVENT))

    async def broken(r_id, r_start):
        raise ConnectionError("ods down")

    async def unconfigured(r_id, r_start):
        raise ValueError("DATABASE_URL 未配置, 无法查询本地同步表")

    async def stalled(r_id, r_start):
        await asyncio.sleep(5)

    for fake in (broken, unconfigured, stalled):
        monkeypatch.setattr(routes, "QC_DETAIL_TIMEOUT", 0.05)
        monkeypatch.setattr(fd, "_load_qc_task_bundle", fake)
        with pytest.raises(HTTPException) as unavailable:
            await routes.get_smart_event_qc_task_detail("e1", "qc-0001", user=None)
        assert unavailable.value.status_code == 503
        assert unavailable.value.detail == {"code": "qc_detail_unavailable", "message": "质控详情暂时无法读取，请稍后重试。"}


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

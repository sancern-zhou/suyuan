import asyncio
import json
from datetime import datetime, timedelta

import pytest

from app.services import jiangsu_smart_event_app_orders as orders
from app.services.jiangsu_smart_event_marks import (
    DEFINITIONS, SILENT, maintenance_index, silent_marks,
)
from app.fetchers.jiangsu_smart_event_evidence import JiangsuSmartEventEvidenceFetcher
from app.services.jiangsu_smart_event_digest import _source_lines


@pytest.mark.parametrize("code", list(DEFINITIONS) + ["X", "Lsp", "M,PCB"])
def test_mark_policy(code):
    now = datetime(2026, 12, 24, 10, 12).astimezone()
    data = {"station_5minute": {"success": True, "data": [
        {"timePoint": "2026-12-24T10:15", "stationCode": "A", "sO2_Mark": code},
        {"timePoint": "2026-12-24T10:15", "stationCode": "B", "cO_Mark": "M"}]}}
    index = maintenance_index({"sources": {"monitoring": {"data": data}}}, "A")
    assert bool(silent_marks(index, now, ["SO2"])) == (code in SILENT or code == "M,PCB")
    assert not silent_marks(index, now, ["CO"])
    assert not silent_marks(index, now - timedelta(minutes=5), ["SO2"])


@pytest.mark.asyncio
async def test_five_minute_only_marks_reach_digest(tmp_path):
    class Tool:
        async def fetch_raw_records(self, data_kind, **kwargs):
            row = {"timePoint": "2026-12-24 10:15:00", "sO2": "12(M)", "o3_Mark": "R,r,Lsp"}
            return ([row] if data_kind == "station_5minute" else []), {}

    fetcher = JiangsuSmartEventEvidenceFetcher(station_data_tool=Tool())
    result = await fetcher._monitoring("A", {"day": {"start": "a", "end": "b"}})
    from app.services.jiangsu_smart_event_store import write_package_dir
    path = write_package_dir(tmp_path, {"event_id": "E", "sources": {"monitoring": result}}, with_digest=True)
    assert "M=设备维护" in (path.parent / "digest-00-index.txt").read_text(encoding="utf8")
    text = "\n".join(_source_lines("monitoring", result, {}))
    for label in ("M=设备维护", "R=数据突变", "r=数据不变", "Lsp=数据超下限", "12-24 10:15", "so2=M"):
        assert label in text


@pytest.mark.asyncio
async def test_cross_day_feedback_and_no_writeback(monkeypatch):
    now = datetime.now().astimezone()
    row = {"workingOrderCode": "F1", "stationCodeStr": "A", "orderType": "Fault",
           "createTime": "2026-12-23T22:55:00"}
    assert not orders.order_link(row, "2026-12-24")
    link = orders.order_link(row, "2026-12-23")
    event = {"event_id": "evt", "app_fault_orders": {"F1": link}, "archived": True}

    class Service:
        async def aload_store(self, **kwargs):
            return {"events": [event]}

        async def asave_store(self, store):
            pass

    async def detail(code):
        assert code == "F1"
        submitted = {"isSubmit": True, "submitRemark": "更换采样泵", "faultProcessType": 1,
                     "processUserName": "李四", "processTimeStr": "2026-12-24 09:00:00",
                     "faultDto": {"isRemote": 0}}
        return {"wo": {"orderStatus": "Finish", "createUserName": "张三"}, "workFlowInfo": {"stepList": [
            {"formCode": "FaultProcess", "orderDetailDto": {"isSubmit": False, "submitRemark": "草稿"}},
            {"formCode": "Approve", "orderDetailDto": {"isSubmit": True, "submitRemark": "审核"}},
            {"formCode": "FaultProcess", "orderDetailDto": submitted},
        ]}}

    monkeypatch.setattr(orders, "read_detail", detail)

    async def no_view(code, link, *, now):
        raise RuntimeError("platform down")

    monkeypatch.setattr(orders, "build_view", no_view)
    first = await orders.refresh(Service(), now)
    assert first["checked"] == 1 and first["view_failed"] == 1
    assert [f["remark"] for f in link["forms"]] == ["更换采样泵"]
    form = link["forms"][0]
    assert form["process_type_label"] == "现场维修" and form["operator"] == "李四" and form["remote"] == 0
    assert link["creator"] == "张三"
    # 完整视图取不到只记 view_error，处理表单照常回填
    assert link["view_error"] == "RuntimeError" and "view_at" not in link
    assert event["archived"] and "ai_data_impact" not in event
    assert (await orders.refresh(Service(), now))["checked"] == 0


def test_station_day_is_only_posterior_and_not_ground_truth():
    from app.services.jiangsu_review_evaluation_history import station_day_signals
    link = {"match": "station_day", "createTime": "2026-12-24 10:10:00",
            "forms": [{"remark": "private", "operator": "private"}]}
    event = {"event_id": "E", "app_fault_orders": {"F12": link}}
    row = {"event_id": "E", "completed_at": "2026-12-24 10:09:59"}
    review = {"version": 1, "subject_id": "E"}
    signal, = station_day_signals(event, row, review)
    assert signal["strength"] == "station_day" and signal["form_count"] == 1
    assert "private" not in str(signal) and "F12" not in str(signal)
    assert not station_day_signals(event, dict(row, completed_at=link["createTime"]), review)
    link["orderStatus"] = "Invalid"
    assert not station_day_signals(event, row, review)


@pytest.mark.asyncio
async def test_refresh_records_submitted_form_and_voids_with_order(tmp_path, monkeypatch):
    """回查到已提交的处理表单：记为现场反馈并排增量研判；表单未变不重复；工单作废让结论失效。"""
    from app.services.jiangsu_smart_event import SMART_EVENT_TASK_ID, JiangsuSmartEventService
    from app.services.jiangsu_smart_event_cases import business_case

    monkeypatch.setattr("app.services.task_review.get_data_registry", lambda: tmp_path)
    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=object())
    now = datetime.now().astimezone()
    store = service._load_store()
    store["events"].append({
        "event_id": "evt-form", "deviceId": 10, "site_id": "A", "site_name": "示范站", "event_status": "待复核",
        "ai_event_type": "疑似仪器故障",
        "ai_judgment": {"task_id": SMART_EVENT_TASK_ID, "execution_id": "exec:1", "status": "success",
                        "final_response": "上一轮结论"},
        "app_fault_orders": {"F1": {"workingOrderCode": "F1", "deviceId": "10", "stationCode": "A", "orderStatus": "Doing",
                                    "match": "station_day"}},
    })
    service._save_store(store)
    detail = {"wo": {"orderStatus": "Doing"}, "workFlowInfo": {"stepList": [
        {"formCode": "FaultProcess", "orderDetailDto": {
            "isSubmit": True, "submitRemark": "更换采样泵", "faultProcessType": 1,
            "processUserName": "李四", "processTimeStr": "2026-12-27 09:00:00"}}]}}

    async def read(code):
        return detail

    monkeypatch.setattr(orders, "read_detail", read)

    async def no_view(code, link, *, now):
        return {"built_at": now.isoformat(), "data": {}}, False, "U1"

    monkeypatch.setattr(orders, "build_view", no_view)

    def stored():
        return service._load_store()["events"][0]

    first = await orders.refresh(service, now)
    assert (first["checked"], first["form_feedback"], first["voided"], first["view_failed"]) == (1, 1, 0, 0)
    assert stored()["app_fault_orders"]["F1"]["uniqueCode"] == "U1"
    assert stored()["app_fault_orders"]["F1"]["forms"][0]["remark"] == "更换采样泵"
    assert stored()["event_status"] == "已反馈" and stored()["has_field_result"] is False
    assert business_case(stored()) is None  # 现场已填报，尚未审核
    card, = service._load_store()["tasks"]
    assert card["continuity"]["feedback"]["source"] == orders.FORM_SOURCE

    later = now + timedelta(hours=2)
    assert (await orders.refresh(service, later))["form_feedback"] == 0
    assert len([op for op in stored()["operation_records"] if op["action"] == "event_feedback"]) == 1
    assert len(service._load_store()["tasks"]) == 1

    detail["wo"]["orderStatus"] = "Invalid"
    voided = await orders.refresh(service, later + timedelta(hours=2))
    assert (voided["form_feedback"], voided["voided"]) == (0, 1)
    assert stored()["app_fault_orders"]["F1"]["orderStatus"] == "Invalid"
    assert stored()["has_field_result"] is False and business_case(stored()) is None
    card, = service._load_store()["tasks"]
    assert stored()["event_status"] == "待复核"
    assert card["status"] == "已取消"
    assert service._continuity_context(stored(), card)["feedback"] is None


def test_void_preserves_other_feedback_and_new_clues(tmp_path, monkeypatch):
    from app.services.jiangsu_smart_event import JiangsuSmartEventService

    monkeypatch.setattr("app.services.task_review.get_data_registry", lambda: tmp_path)
    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=object())
    store = service._load_store()
    store["events"].append({
        "app_fault_orders": {code: {"match": orders.MATCHED} for code in ("F1", "F2")},
        "event_id": "mixed", "site_id": "A", "event_status": "待复核",
        "ai_judgment": {"status": "success", "execution_id": "exec:1", "final_response": "首判"},
        "pending_delta": {"clue_ids": ["extra"]}, "clue_tags": [{"tag_id": "extra"}],
    })
    service._save_store(store)

    def context():
        snapshot = service._load_store()
        card, = snapshot["tasks"]
        assert card["status"] == "待执行"
        return service._continuity_context(snapshot["events"][0], card)

    for code, text in [("F1", "旧意见"), ("F2", "保留意见"), ("F1", "更正意见")]:
        assert service.record_fault_order_form("mixed", work_order_code=code, feedback=text,
                                               field_conclusion=text)[1]
    assert all(text in context()["feedback"]["feedback"] for text in ("旧意见", "更正意见", "保留意见"))
    # 模拟升级前已经合并为一段正文的卡。
    snapshot = service._load_store()
    snapshot["tasks"][0]["continuity"].pop("feedback_parts")
    service._save_store(snapshot)
    service.record_platform_order_sync("mixed", work_order_code="f1", order_status="Invalid")
    assert context()["feedback"]["feedback"] == "保留意见"
    service.record_platform_order_sync("mixed", work_order_code="F2", order_status="Invalid")
    assert context()["feedback"] is None
    assert context()["new_clue_tags"] == [{"tag_id": "extra"}]


def test_active_fault_orders_skip_voided_orders():
    event = {"app_fault_orders": {"A": {"match": orders.MATCHED, "orderStatus": "Doing"}, "B": {"match": orders.MATCHED, "orderStatus": "Invalid"}}}
    assert set(orders.active_fault_orders(event)) == {"A"}
    assert orders.active_fault_orders({}) == {} and orders.active_fault_orders({"app_fault_orders": []}) == {}


@pytest.mark.asyncio
async def test_build_view_mirrors_review_shape_and_reuses_attachments(tmp_path, monkeypatch):
    """完整视图与故障审核页 work_order 来源同构；已下载且未变的附件不重复下载。"""
    from app.tools.jiangsu import fault_diagnosis as fd

    calls = {"detail": [], "downloads": []}
    attachments = [
        {"id": "a1", "fileName": "现场.jpg", "filePath": "/NewFiles/x/a1.jpg", "typeCode": "Image"},
        {"id": "a2", "fileName": "仪器.jpg", "filePath": "/NewFiles/x/a2.jpg", "typeCode": "Image"},
    ]

    class Api:
        def __init__(self, *, source):
            assert source == "ops"

        async def get(self, path, params):
            calls["detail"].append((path, dict(params)))
            return {"result": [{
                "wo": {"workingOrderCode": "F1", "orderTitle": "CO 异常", "btnEdit": True},
                "details": [{"processStatus": "已处理"}],
                "workFlowInfo": {"stepList": [
                    {"formCode": "FaultProcess", "guid": "s1", "orderDetailDto": {"x": 1}}]},
                "faultDevice": {"deviceName": "CO 分析仪"},
                "commonFile": attachments,
            }]}

        async def download_file(self, path, params, *, max_bytes, retry_unauthorized=True):
            remote = dict(params)["filePath"]
            calls["downloads"].append(remote)
            return b"image-bytes-" + remote.encode(), "image/jpeg"

    monkeypatch.setattr(fd, "_JiangsuAuthenticatedApi", Api)
    monkeypatch.setattr(fd, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(orders, "get_data_registry", lambda: tmp_path)
    now = datetime.now().astimezone()
    link = orders.order_link({
        "workingOrderCode": "F1", "uniqueCode": "U1", "stationCodeStr": "A", "orderType": "Fault",
        "createTime": "2026-12-26 09:00:00", "orderTitle": "CO 异常", "forms": [{"remark": "内部"}],
        "checked_at": now.isoformat(), "match": "station_day",
    }, "2026-12-26")

    view, changed, unique = await orders.build_view("F1", link, now=now)
    assert (changed, unique) == (True, "U1")
    assert calls["detail"] == [(fd.JiangsuFaultWorkOrdersTool._PATH, {"uniqueCode": "U1", "take": "20"})]
    assert sorted(calls["downloads"]) == [item["filePath"] for item in attachments]
    data = view["data"]
    assert {"order", "wo", "details", "workFlowInfo", "faultDevice", "attachments"} <= set(data)
    assert data["order"]["workingOrderCode"] == "F1" and data["order"]["uniqueCode"] == "U1"
    # 关联字段里的内部状态不进视图；平台界面字段与表单原始 DTO 的裁剪口径同工单审核
    assert "forms" not in data["order"] and "checked_at" not in data["order"] and "match" not in data["order"]
    assert "btnEdit" not in data["wo"] and "orderDetailDto" not in data["workFlowInfo"]["stepList"][0]
    assert [item["download_status"] for item in data["attachments"]] == ["success", "success"]
    assert all(item["local_path"] and item["size_bytes"] == len(b"image-bytes-" + item["filePath"].encode())
               for item in data["attachments"])
    assert orders.load_view("F1")["data"] == data

    # 内容没变：不重新下载，也不算变化
    again, changed_again, _ = await orders.build_view("F1", link, now=now + timedelta(minutes=10))
    assert changed_again is False and len(calls["downloads"]) == 2 and again["data"] == data

    # 平台新增一个附件：只下载新的那个
    attachments.append({"id": "a3", "fileName": "回单.jpg", "filePath": "/NewFiles/x/a3.jpg"})
    third, changed_third, _ = await orders.build_view("F1", link, now=now + timedelta(minutes=20))
    assert changed_third is True and len(calls["downloads"]) == 3 and calls["downloads"][-1].endswith("a3.jpg")
    assert [item["download_status"] for item in third["data"]["attachments"]] == ["success"] * 3

    public = orders.public_view(third)
    assert "local_path" not in json.dumps(public) and "filePath" not in json.dumps(public)
    assert [item["fileName"] for item in public["data"]["attachments"]] == ["现场.jpg", "仪器.jpg", "回单.jpg"]
    path, item = orders.attachment_file("F1", 0)
    assert path is not None and path.is_file() and item["fileName"] == "现场.jpg"
    assert orders.attachment_file("F1", 3)[0] is None and orders.attachment_file("F9", 0)[0] is None
    assert orders.public_view(None) is None and orders.public_view(orders.load_view("F9")) is None

    # 文件被挪出该单的附件目录后不再对外提供
    moved = tmp_path / "elsewhere.jpg"
    stored = orders.load_view("F1")
    real = tmp_path / "work_order_review_attachments" / "F1" / path.name
    real.replace(moved)
    stored["data"]["attachments"][0]["local_path"] = str(moved)
    orders.view_path("F1").write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")
    assert orders.attachment_file("F1", 0)[0] is None


@pytest.mark.asyncio
async def test_legacy_link_resolves_unique_code_once_then_keeps_it(monkeypatch, tmp_path):
    """关联时没留 uniqueCode 的老单：回查时按单号定位一次清单，之后写回关联字段沿用。"""
    from app.tools.jiangsu import fault_diagnosis as fd

    listed = []

    class Tool:
        async def _resolve_review_order(self, code):
            listed.append(code)
            return {"workingOrderCode": code, "uniqueCode": "U9"}

    class Api:
        def __init__(self, *, source):
            pass

        async def get(self, path, params):
            assert dict(params)["uniqueCode"] == "U9"
            return {"result": [{"wo": {"workingOrderCode": "F1"}, "details": []}]}

    monkeypatch.setattr(fd, "JiangsuReviewEvidenceTool", Tool)
    monkeypatch.setattr(fd, "_JiangsuAuthenticatedApi", Api)
    monkeypatch.setattr(fd, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(orders, "get_data_registry", lambda: tmp_path)
    link = {"workingOrderCode": "F1", "stationCode": "A", "orderStatus": "Doing", "match": "station_day"}
    event = {"event_id": "evt", "app_fault_orders": {"F1": link}}

    class Service:
        async def aload_store(self, **kwargs):
            return {"events": [event]}

        async def asave_store(self, store):
            pass

    async def read(code):
        return {"wo": {"orderStatus": "Doing"}, "workFlowInfo": {"stepList": []}}

    monkeypatch.setattr(orders, "read_detail", read)
    now = datetime.now().astimezone()
    result = await orders.refresh(Service(), now)
    assert (result["checked"], result["view_failed"]) == (1, 0)
    assert listed == ["F1"] and link["uniqueCode"] == "U9" and link["view_at"] == now.isoformat()
    assert link["view_error"] is None and link["checked_at"] == now.isoformat()
    assert orders.load_view("F1")["data"]["order"]["uniqueCode"] == "U9"


@pytest.mark.asyncio
async def test_in_progress_orders_refresh_every_ten_minutes_and_finished_daily(monkeypatch):
    now = datetime(2026, 12, 27, 10, 0).astimezone()
    doing = {"workingOrderCode": "D1", "orderStatus": "Doing", "view_at": "t",
             "checked_at": (now - timedelta(minutes=9)).isoformat()}
    finished = {"workingOrderCode": "F1", "match": orders.MATCHED, "orderStatus": "Finish", "view_at": "t",
                "closed_at": (now - timedelta(days=2)).isoformat(),
                "checked_at": (now - timedelta(minutes=30)).isoformat()}
    event = {"event_id": "evt", "app_fault_orders": {"D1": doing, "F1": finished}}
    updated_at = []

    class Service:
        async def aload_store(self, **kwargs):
            return {"events": [event]}

        async def asave_store(self, store):
            updated_at.append(event.get("updated_at"))

    seen = []
    changed = {"view": False}

    async def read(code):
        seen.append(code)
        return {"wo": {"orderStatus": "Finish" if code == "F1" else "Doing"}, "workFlowInfo": {"stepList": []}}

    async def view(code, link, *, now):
        return {"built_at": now.isoformat(), "data": {"order": {}}}, changed["view"], "U"

    monkeypatch.setattr(orders, "read_detail", read)
    monkeypatch.setattr(orders, "build_view", view)
    assert (await orders.refresh(Service(), now))["checked"] == 0 and updated_at == []
    # 在办单 11 分钟后到期；已完成单半小时前查过、关闭未满 7 天，仍按天复查
    assert (await orders.refresh(Service(), now + timedelta(minutes=2)))["checked"] == 1
    assert seen == ["D1"] and doing["checked_at"] == (now + timedelta(minutes=2)).isoformat()
    # 首次回填给关联字段补了表单、视图时间与 uniqueCode：算一次变化
    assert set(updated_at) == {(now + timedelta(minutes=2)).isoformat()}
    # 再到期一次：视图重新打了时间戳但内容没变、表单状态也没变，不更新事件时间
    assert (await orders.refresh(Service(), now + timedelta(minutes=13)))["checked"] == 1
    assert doing["view_at"] == (now + timedelta(minutes=13)).isoformat()
    assert set(updated_at) == {(now + timedelta(minutes=2)).isoformat()}
    # 视图内容变了（新的处置记录或附件）：更新事件时间，让打开着的工作台刷新
    changed["view"] = True
    assert (await orders.refresh(Service(), now + timedelta(minutes=24)))["checked"] == 1
    assert set(updated_at) == {(now + timedelta(minutes=2)).isoformat(), (now + timedelta(minutes=24)).isoformat()}
    doing["orderStatus"] = "Invalid"
    assert set(orders.active_fault_orders(event)) == {"F1"}


@pytest.mark.asyncio
async def test_links_linked_before_full_view_existed_are_backfilled_next_tick(monkeypatch):
    """完整视图上线前关联的单（没有 view_at / view_error）：即使刚回查过、已完成按天复查，也下一轮就补视图。"""
    now = datetime(2026, 12, 27, 10, 0).astimezone()
    legacy_done = {"workingOrderCode": "F1", "orderStatus": "Finish", "closed_at": (now - timedelta(days=1)).isoformat(),
                   "checked_at": (now - timedelta(minutes=5)).isoformat()}
    tried = {"workingOrderCode": "F2", "orderStatus": "Finish", "view_error": "ValueError",
             "checked_at": (now - timedelta(minutes=5)).isoformat()}
    too_old = {"workingOrderCode": "F3", "orderStatus": "Invalid", "closed_at": (now - timedelta(days=30)).isoformat(),
               "checked_at": (now - timedelta(minutes=5)).isoformat()}
    event = {"event_id": "evt", "app_fault_orders": {"F1": legacy_done, "F2": tried, "F3": too_old}}

    class Service:
        async def aload_store(self, **kwargs):
            return {"events": [event]}

        async def asave_store(self, store):
            pass

    seen = []

    async def read(code):
        seen.append(code)
        return {"wo": {"orderStatus": "Finish"}, "workFlowInfo": {"stepList": []}}

    async def view(code, link, *, now):
        return {"built_at": now.isoformat(), "data": {}}, True, "U"

    monkeypatch.setattr(orders, "read_detail", read)
    monkeypatch.setattr(orders, "build_view", view)
    result = await orders.refresh(Service(), now)
    # 上线前关联的已完结单补视图；取过且失败的按常规间隔；关闭超过 7 天的不补
    assert (result["checked"], seen) == (1, ["F1"])
    assert legacy_done["view_at"] == now.isoformat()


@pytest.mark.asyncio
async def test_refresh_has_separate_detail_and_view_budgets(monkeypatch):
    links = {key: {"workingOrderCode": key} for key in ("slow", "fast", "other")}
    event = {"event_id": "evt", "app_fault_orders": links, "archived": True}
    cancelled = set()

    class Service:
        async def aload_store(self, **kwargs):
            return {"events": [event]}

        async def asave_store(self, store):
            pass

    async def hang(key):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.add(key)

    async def detail(code):
        if code == "slow":
            await hang(code)
        return {"wo": {"orderStatus": "Doing"}, "workFlowInfo": {"stepList": []}}

    async def view(code, link, *, now):
        if code == "other":
            await hang(code)
        return {"built_at": now.isoformat()}, True, "U"

    monkeypatch.setattr(orders, "DETAIL_BUDGET", 0.05)
    monkeypatch.setattr(orders, "VIEW_BUDGET", 0.05)
    monkeypatch.setattr(orders, "read_detail", detail)
    monkeypatch.setattr(orders, "build_view", view)
    result = await asyncio.wait_for(orders.refresh(Service(), datetime.now().astimezone()), 2)
    assert cancelled == {"slow", "other"}
    assert result["checked"] == 2 and result["remaining"] == 1 and result["view_failed"] == 1
    assert "checked_at" not in links["slow"]
    assert links["fast"]["uniqueCode"] == "U"
    assert links["other"]["orderStatus"] == "Doing" and links["other"]["view_error"] == "TimeoutError"


@pytest.mark.asyncio
async def test_bounded_fetch_isolates_failures_and_joins_on_cancel():
    running = set()
    full = asyncio.Event()

    async def fetch(key):
        if key == "bad":
            raise ValueError("bad")
        if key == "ok":
            return key
        running.add(key)
        if len(running) == 2:
            full.set()
        try:
            await asyncio.Event().wait()
        finally:
            running.remove(key)

    result = await orders.bounded_fetch(["bad", "ok"], fetch, concurrency=1, budget=2)
    assert isinstance(result["bad"], ValueError) and result["ok"] == "ok"
    task = asyncio.create_task(orders.bounded_fetch(["a", "b", "c"], fetch, concurrency=2, budget=10))
    await asyncio.wait_for(full.wait(), timeout=1)
    assert running == {"a", "b"}
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not running


def test_device_id_conflict_wins_over_equal_names_and_unknown_is_not_a_match():
    from app.services.jiangsu_smart_event import normalize_alarm_event
    from app.services.jiangsu_smart_event_closure import device_match, MATCHED, changes
    event = normalize_alarm_event({"id": "a", "code": "A", "alarmtime": "2026-12-20 00:00:00",
                                   "deviceId": 7, "deviceName": "一号仪器"})
    assert device_match(event, {"deviceId": "7"}) == MATCHED
    assert device_match(event, {"deviceId": 8, "deviceName": "一号仪器"}) == "device_mismatch"
    assert device_match(event, {}) == "device_unknown"
    assert not changes(event)
    event.update(ai_event_type="故障", ai_data_impact="无数据影响",
                 judgment_history=[{"event_type": "故障", "data_impact": "待确认"}])
    assert changes(event) == ["数据影响 待确认 → 无数据影响"]


@pytest.mark.parametrize("flag,expected", [
    ("  TRUE ", True), ("false", False), ("0", False), ("1", True),
    (False, False), (1, True), (0, False), (1.0, None), ("yes", None), ([], None),
])
def test_platform_flags_are_strict(flag, expected):
    assert orders.parse_flag(flag) is expected


def test_only_final_provincial_approval_closes_matching_order():
    from app.services.jiangsu_smart_event_closure import approval, closure_blocker, APPROVED, REJECTED, MATCHED
    from app.services.jiangsu_smart_event_workbench import project_workbench_event

    dto = {"isSubmit": True, "processStatus": True}
    step = {"formCode": "FaultReview", "orderDetailDto": dto}
    detail = {"wo": {"orderStatus": "Finish"}, "workFlowInfo": {"stepList": [step]}}
    assert approval(detail) != APPROVED
    step["formCode"] = "FaultApprove"
    detail["wo"]["orderStatus"] = "Doing"
    assert approval(detail) != APPROVED
    detail["wo"]["orderStatus"] = "Finish"
    assert approval(detail) == APPROVED
    dto["isSubmit"] = "false"
    assert approval(detail) != APPROVED
    dto["isSubmit"] = True
    detail["details"] = [{"processStep": "FaultApprove", "isSubmit": True, "processStatus": "false"}]
    assert approval(detail) == REJECTED
    link = {"match": MATCHED, "orderStatus": "Finish", "approval": APPROVED, "fault_relation": "同一故障"}
    event = {"event_id": "E", "event_status": "已反馈", "app_fault_orders": {"A": link}}
    review = {"review_id": "r", "version": 1, "status": "pending_review"}
    assert project_workbench_event(event, review)["actions"]["archive"]
    event["app_fault_orders"]["B"] = dict(link, approval=REJECTED)
    assert closure_blocker(event) == REJECTED
    assert not project_workbench_event(event, review)["actions"]["archive"]
    event["app_fault_orders"]["B"]["fault_relation"] = "不同故障"
    assert not closure_blocker(event)


def test_workflow_rounds_use_actual_submissions_and_keep_returns():
    def row(step, hour, passed, submitted=True):
        return dict(processStep=step, processEdtTime=f"2026-09-10 {hour}:00:00",
                    processStatus=passed, isSubmit=submitted, submitRemark="审核说明")
    review = row("FaultReview", 10, False)
    detail = {"details": [review, row("FaultProcess", 11, True), row("FaultReview", 12, True),
                          row("FaultApprove", 13, "false"), row("FaultApprove", 14, True, False)],
              "workFlowInfo": {"stepList": [{"formCode": "FaultReview", "orderDetailDto": review}]}}
    assert [(r["stage"], r["passed"]) for r in orders.workflow_rounds(detail)] == [
        ("review", False), ("process", True), ("review", True), ("approve", False)]


def test_review_only_change_does_not_trigger_evidence_delta():
    from app.services.jiangsu_smart_event_automation import evidence_signature

    def signature(status):
        return evidence_signature({"sources": {"compliance": {"status": "success", "data": [
            {"orderType": "Fault", "orderStatus": status}]}}})
    assert signature("Doing") == signature("Finish")


@pytest.mark.asyncio
async def test_approval_invalidates_old_monitoring_once(monkeypatch):
    now = datetime.now().astimezone()
    link = dict(workingOrderCode="A", deviceId="D", match=orders.MATCHED, orderStatus="Doing")
    event = dict(event_id="E", tracking_since=now.isoformat(), deviceId="D",
                 evidence_fingerprint="old", app_fault_orders={"A": link})

    class Service:
        async def aload_store(self, **kwargs):
            return {"events": [event]}

        async def asave_store(self, store):
            pass

    async def read(code):
        return {"wo": {"orderStatus": "Finish"}, "details": [
            dict(processStep="FaultApprove", isSubmit=True, processStatus=True)]}

    async def view(code, link, *, now):
        return {"built_at": now.isoformat()}, False, "U"

    monkeypatch.setattr(orders, "read_detail", read)
    monkeypatch.setattr(orders, "build_view", view)
    await orders.refresh(Service(), now)
    assert link["approval"] == orders.APPROVED and "evidence_fingerprint" not in event
    event["evidence_fingerprint"] = "fresh"
    await orders.refresh(Service(), now + timedelta(days=1))
    assert event["evidence_fingerprint"] == "fresh"
    assert (await orders.refresh(Service(), now + timedelta(days=7)))["checked"] == 0

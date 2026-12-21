"""智能事件平台工单反馈回流：真实反馈写入、幂等、状态跟踪与详单失败重试。"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.services.jiangsu_smart_event import (
    JiangsuSmartEventService,
    normalize_alarm_event,
)


@pytest.fixture()
def service(tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.task_review.get_data_registry", lambda: tmp_path)
    return JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=object())


def _seed_event(service, *, event_id="evt-feedback", site="320382004"):
    store = service._load_store()
    event = normalize_alarm_event({
        "id": event_id, "code": site, "stationName": "示范站",
        "alarmtime": "2026-10-23 08:00:00", "ddRuleType": "仪器报警",
    })
    event["event_status"] = "待复核"
    event["event_type"] = event["ai_event_type"] = "疑似仪器故障"
    store.setdefault("events", []).append(event)
    service._save_store(store)
    store = service._load_store()
    return next(item for item in store["events"] if item["site_id"] == site)


def _dispatch(service, event_id, work_order_code="AL2601"):
    service.dispatch_order(event_id, title="示范站仪器故障处置")
    return service.record_platform_dispatch(
        event_id,
        {"status": "synced", "work_order_code": work_order_code, "order_type": "InstrumentFault"},
    )


def test_record_platform_order_sync_finish_uses_platform_feedback_and_is_idempotent(service):
    event = _seed_event(service)
    _dispatch(service, event["event_id"])
    result = service.record_platform_order_sync(
        event["event_id"], work_order_code="AL2601", order_status="Finish", node_name="省中心审核",
        feedback="故障处理（张三）\n处理方式：现场维修", attachments=["现场照片.jpg"])
    assert result["event_status"] == "已反馈"
    feedback_records = [op for op in result["operation_records"] if op["action"] == "event_feedback"]
    assert len(feedback_records) == 1
    details = feedback_records[0]["details"]
    assert details["source"] == "platform_sync"
    assert details["work_order_code"] == "AL2601"
    assert details["feedback"] == "故障处理（张三）\n处理方式：现场维修"
    assert details["attachments"] == ["现场照片.jpg"]
    assert feedback_records[0]["summary"].startswith("收到平台工单反馈")
    cards = [task for task in service._load_store()["tasks"] if task["event_id"] == event["event_id"]]
    card_feedback = next(
        task["continuity"]["feedback"] for task in cards
        if task["task_type"] == "ai_judgment" and task.get("continuity", {}).get("feedback")
    )
    assert card_feedback["feedback"] == "故障处理（张三）\n处理方式：现场维修"
    assert card_feedback["attachments"] == ["现场照片.jpg"]
    task_count = len(service._load_store()["tasks"])

    again = service.record_platform_order_sync(
        event["event_id"], work_order_code="AL2601", order_status="Finish", node_name="省中心审核",
        feedback="故障处理（张三）\n处理方式：现场维修", attachments=["现场照片.jpg"])
    assert len([op for op in again["operation_records"] if op["action"] == "event_feedback"]) == 1
    assert len(service._load_store()["tasks"]) == task_count


def test_record_platform_order_sync_finish_without_detail_keeps_generic_notice(service):
    event = _seed_event(service)
    _dispatch(service, event["event_id"])
    result = service.record_platform_order_sync(
        event["event_id"], work_order_code="AL2601", order_status="Finish", node_name="省中心审核")
    record = next(op for op in result["operation_records"] if op["action"] == "event_feedback")
    assert record["details"]["feedback"] == "平台工单 AL2601 已完成（运维处置闭环），请复盘处置结论。"
    assert record["details"]["attachments"] == []


def test_platform_finish_merges_new_metadata_when_feedback_text_matches(service):
    existing = {"feedback": "相同正文", "source": "manual", "attachments": ["人工.jpg"]}
    incoming = {"feedback": "相同正文", "source": "platform_sync",
                "work_order_code": "AL2602", "attachments": ["平台.jpg"]}
    merged = JiangsuSmartEventService._merge_feedback_payload(existing, incoming)
    assert merged["feedback"] == "相同正文"
    assert merged["source"] == "platform_sync"
    assert merged["work_order_code"] == "AL2602"
    assert set(merged["attachments"]) == {"人工.jpg", "平台.jpg"}


def test_platform_finish_merges_into_pending_reject_feedback_card(service):
    event = _seed_event(service)
    _dispatch(service, event["event_id"])
    # 反馈来源只剩平台工单完结回流与审核退回；退回反馈的增量卡未执行时，平台完结反馈并入同一张卡。
    service._record_feedback(
        event["event_id"], feedback="审核退回：请核对现场后重判", attachments=["人工照片.jpg"],
        source="review_reject", actor={"user_id": "u1", "username": "op"})
    service.record_platform_order_sync(
        event["event_id"], work_order_code="AL2601", order_status="Finish", node_name="省中心审核",
        feedback="故障处理：更换采样泵", attachments=["平台照片.jpg"])
    cards = [task for task in service._load_store()["tasks"]
             if task["event_id"] == event["event_id"] and task["task_type"] == "ai_judgment"]
    assert len(cards) == 1
    merged = cards[0]["continuity"]["feedback"]
    assert "审核退回：请核对现场后重判" in merged["feedback"]
    assert "故障处理：更换采样泵" in merged["feedback"]
    assert set(merged["attachments"]) == {"人工照片.jpg", "平台照片.jpg"}


def _alarm_detail(code: str = "AL2601", *, order_type: str = "InstrumentFault",
                  submit_remark: str = "更换采样泵并复测", attachments: list[dict] | None = None) -> dict:
    return {
        "wo": {"workingOrderCode": code, "orderType": order_type, "orderStatus": "Finish"},
        "details": [],
        "workFlowInfo": {"stepList": [
            {"guid": "process", "formCode": f"{order_type}Process", "taskName": "现场处理",
             "orderDetailDto": {
                 "isSubmit": True, "isHistory": True,
                 "processUserName": "张三", "processTimeStr": "2026-12-05 10:00:00",
                 "alarmJudgments": [
                     {"sequence": 1, "isJudgmentNormal": False, "isAffectData": True,
                      "isStranger": False, "entryPersonType": "运维人员",
                      "isAlarmInfoCorrect": True, "isSprayedSamplingArea": False},
                 ],
                 "isUnplannedEntry": True, "alarmHandlingMethod": "现场维修",
                 "submitRemark": submit_remark, "isRecommendDeleteData": True,
                 "suggestedDeleteData": [{"factor": "PM2.5", "date": "2026-12-05", "startTime": 1, "endTime": 3}],
             },
             "commonFile": attachments if attachments is not None else [
                 {"fileName": "现场照片.jpg", "filePath": "/secret/现场照片.jpg"},
             ]},
        ]},
    }


def _wire_fetcher(monkeypatch, tmp_path, service, *, list_rows: list[dict], detail: dict | None = None,
                  detail_error: Exception | None = None):
    from app.fetchers import jiangsu_smart_event_platform_sync as fetcher_module
    from app.tools.jiangsu import platform_workflow as module
    from config.settings import settings

    monkeypatch.setattr(settings, "jiangsu_platform_writeback_enabled", True)
    monkeypatch.setattr("app.utils.path_config.get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(module, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr("app.services.jiangsu_smart_event.JiangsuSmartEventService",
                        lambda **_kwargs: service)

    class FakeApi:
        def __init__(self):
            self.gets: list[tuple[str, list[tuple[str, str]]]] = []

        async def get(self, path, params):
            self.gets.append((path, list(params)))
            if "WflWorkFlow" in path:
                return {"result": {"stepList": [{"guid": "step-2", "taskName": "故障处理"}]}}
            if path == module._ALARM_ORDER_DETAIL_PATH:
                if detail_error is not None:
                    raise detail_error
                return {"result": detail}
            return {"result": {"items": list_rows}}

    api = FakeApi()
    monkeypatch.setattr(fetcher_module, "_JiangsuAuthenticatedApi", lambda source: api)
    return api


def test_platform_sync_fetcher_finish_reads_detail_feedback(tmp_path, monkeypatch):
    from app.fetchers import jiangsu_smart_event_platform_sync as fetcher_module
    from app.tools.jiangsu import platform_workflow as module

    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=object())
    event = _seed_event(service)
    _dispatch(service, event["event_id"])
    api = _wire_fetcher(
        monkeypatch, tmp_path, service,
        list_rows=[{"workingOrderCode": "AL2601", "orderStatus": "Finish",
                    "currentPoint": "step-2", "updateTime": "2026-12-05 12:00:00"}],
        detail=_alarm_detail("AL2601"),
    )
    result = asyncio.run(fetcher_module.JiangsuSmartEventPlatformSyncFetcher().fetch_and_store())
    assert result["synced_events"] == 1
    assert result["finished_events"] == 1
    assert result["failed_queries"] == 0
    assert any(path == module._ALARM_ORDER_DETAIL_PATH
               and ("workingOrderCode", "AL2601") in params for path, params in api.gets)
    stored = next(ev for ev in service._load_store()["events"] if ev["event_id"] == event["event_id"])
    assert stored["event_status"] == "已反馈"
    feedback_record = next(op for op in stored["operation_records"] if op["action"] == "event_feedback")
    assert feedback_record["details"]["source"] == "platform_sync"
    assert "更换采样泵并复测" in feedback_record["details"]["feedback"]
    assert feedback_record["details"]["attachments"] == ["现场照片.jpg"]
    assert "已完成（运维处置闭环）" not in feedback_record["details"]["feedback"]
    card = next(task for task in service._load_store()["tasks"]
                if task["event_id"] == event["event_id"] and task["task_type"] == "ai_judgment")
    assert card["continuity"]["feedback"]["work_order_code"] == "AL2601"


def test_platform_sync_fetcher_finish_detail_failure_keeps_waiting(tmp_path, monkeypatch):
    from app.fetchers import jiangsu_smart_event_platform_sync as fetcher_module

    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=object())
    event = _seed_event(service)
    _dispatch(service, event["event_id"])
    _wire_fetcher(
        monkeypatch, tmp_path, service,
        list_rows=[{"workingOrderCode": "AL2601", "orderStatus": "Finish",
                    "currentPoint": "step-2", "updateTime": "2026-12-05 12:00:00"}],
        detail=None,
        detail_error=RuntimeError("detail unavailable"),
    )
    result = asyncio.run(fetcher_module.JiangsuSmartEventPlatformSyncFetcher().fetch_and_store())
    assert result["synced_events"] == 0
    assert result["finished_events"] == 0
    assert result["failed_queries"] == 1
    stored = next(ev for ev in service._load_store()["events"] if ev["event_id"] == event["event_id"])
    assert stored["event_status"] == "待反馈"
    assert not any(op["action"] == "event_feedback" for op in stored["operation_records"])
    state = json.loads((tmp_path / "jiangsu_smart_event_platform_sync" / "state.json")
                       .read_text(encoding="utf-8"))
    assert "AL2601" not in state


def test_platform_sync_fetcher_tracks_feedback_event_until_platform_finish(tmp_path, monkeypatch):
    from app.fetchers import jiangsu_smart_event_platform_sync as fetcher_module

    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=object())
    event = _seed_event(service)
    _dispatch(service, event["event_id"])
    # 审核退回反馈会把事件置为「已反馈」，但平台工单仍可能在办：按平台工单号继续跟踪。
    service._record_feedback(
        event["event_id"], feedback="审核退回：请核对现场后重判", attachments=["人工照片.jpg"],
        source="review_reject", actor={"user_id": "u1", "username": "op"})
    stored = next(ev for ev in service._load_store()["events"] if ev["event_id"] == event["event_id"])
    assert stored["event_status"] == "已反馈"

    api = _wire_fetcher(
        monkeypatch, tmp_path, service,
        list_rows=[{"workingOrderCode": "AL2601", "orderStatus": "Finish",
                    "currentPoint": "step-2", "updateTime": "2026-12-05 12:00:00"}],
        detail=_alarm_detail("AL2601", submit_remark="平台现场反馈：更换采样泵"),
    )
    fetcher = fetcher_module.JiangsuSmartEventPlatformSyncFetcher()
    result = asyncio.run(fetcher.fetch_and_store())
    assert result["tracked_events"] == 1
    assert result["finished_events"] == 1
    stored = next(ev for ev in service._load_store()["events"] if ev["event_id"] == event["event_id"])
    feedback_records = [op for op in stored["operation_records"] if op["action"] == "event_feedback"]
    assert [op["details"]["source"] for op in feedback_records] == ["review_reject", "platform_sync"]
    assert "更换采样泵" in feedback_records[-1]["details"]["feedback"]
    card = next(task for task in service._load_store()["tasks"]
                if task["event_id"] == event["event_id"] and task["task_type"] == "ai_judgment")
    assert "审核退回：请核对现场后重判" in card["continuity"]["feedback"]["feedback"]
    assert "更换采样泵" in card["continuity"]["feedback"]["feedback"]

    calls = len(api.gets)
    again = asyncio.run(fetcher.fetch_and_store())
    assert again["status"] == "empty"
    assert len(api.gets) == calls


def test_platform_sync_fetcher_tracks_new_order_after_old_order_feedback(tmp_path, monkeypatch):
    from app.fetchers import jiangsu_smart_event_platform_sync as fetcher_module
    from app.tools.jiangsu import platform_workflow as module

    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=object())
    event = _seed_event(service)
    _dispatch(service, event["event_id"], "AL2601")
    service.record_platform_order_sync(
        event["event_id"], work_order_code="AL2601", order_status="Finish",
        feedback="旧工单反馈")
    service.dispatch_order(event["event_id"], title="再次派单")
    service.record_platform_dispatch(
        event["event_id"],
        {"status": "synced", "work_order_code": "AL2602", "order_type": "InstrumentFault"})

    api = _wire_fetcher(
        monkeypatch, tmp_path, service,
        list_rows=[{"workingOrderCode": "AL2602", "orderStatus": "Finish",
                    "currentPoint": "step-2", "updateTime": "2026-12-05 12:00:00"}],
        detail=_alarm_detail("AL2602", submit_remark="新工单现场反馈"),
    )
    result = asyncio.run(fetcher_module.JiangsuSmartEventPlatformSyncFetcher().fetch_and_store())
    assert result["tracked_events"] == 1
    assert result["finished_events"] == 1
    assert any(path == module._ALARM_ORDER_DETAIL_PATH
               and ("workingOrderCode", "AL2602") in params for path, params in api.gets)
    stored = next(ev for ev in service._load_store()["events"] if ev["event_id"] == event["event_id"])
    feedbacks = [op for op in stored["operation_records"]
                 if op["action"] == "event_feedback" and op["details"].get("source") == "platform_sync"]
    assert [op["details"]["work_order_code"] for op in feedbacks] == ["AL2601", "AL2602"]


def test_platform_sync_fetcher_voided_order_returns_event_to_review_and_stops_tracking(tmp_path, monkeypatch):
    from app.fetchers import jiangsu_smart_event_platform_sync as fetcher_module

    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=object())
    event = _seed_event(service)
    _dispatch(service, event["event_id"], "AL2601")
    api = _wire_fetcher(
        monkeypatch, tmp_path, service,
        list_rows=[{"workingOrderCode": "AL2601", "orderStatus": "Invalid",
                    "currentPoint": "step-2", "updateTime": "2026-12-05 12:00:00"}],
    )
    fetcher = fetcher_module.JiangsuSmartEventPlatformSyncFetcher()
    result = asyncio.run(fetcher.fetch_and_store())
    assert (result["synced_events"], result["finished_events"], result["failed_queries"]) == (1, 0, 0)
    stored = next(ev for ev in service._load_store()["events"] if ev["event_id"] == event["event_id"])
    # 平台工单作废：事件回到待复核（可重新派单或归档），不写反馈、不排增量研判
    assert stored["event_status"] == "待复核"
    assert stored["platform_order_code"] == "AL2601"
    assert stored["operation_records"][-1]["summary"] == "平台工单已作废"
    assert not [task for task in service._load_store()["tasks"] if task.get("task_type") == "ai_judgment"]
    # 作废的工单不会再有完结反馈：下一轮不再查询平台
    calls = len(api.gets)
    again = asyncio.run(fetcher.fetch_and_store())
    assert again["status"] == "empty"
    assert len(api.gets) == calls


@pytest.mark.parametrize("order_type", ["Fault", "InstrumentFault"])
def test_validate_completed_detail_checks_shared_workflow_contract(order_type):
    from app.fetchers.jiangsu_smart_event_platform_sync import JiangsuSmartEventPlatformSyncFetcher

    detail = {
        "wo": {"workingOrderCode": "WO2601"},
        "workFlowInfo": {"stepList": [
            {"formCode": "CreateOrder", "orderDetailDto": {"isSubmit": True}},
            {"formCode": "InstrumentFaultProcess", "orderDetailDto": {"isSubmit": True}},
        ]},
    }
    JiangsuSmartEventPlatformSyncFetcher._validate_completed_detail(
        detail, "WO2601", order_type, "Finish")
    detail["workFlowInfo"]["stepList"] = [{
        "formCode": "CreateOrder", "orderDetailDto": {"isSubmit": True},
    }]
    with pytest.raises(ValueError, match="没有已提交的处置节点"):
        JiangsuSmartEventPlatformSyncFetcher._validate_completed_detail(
            detail, "WO2601", order_type, "Finish")


def test_platform_sync_fetcher_retries_incomplete_alarm_detail(tmp_path, monkeypatch):
    from app.fetchers import jiangsu_smart_event_platform_sync as fetcher_module

    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=object())
    event = _seed_event(service)
    _dispatch(service, event["event_id"])
    fetcher_module_detail = _alarm_detail("AL2601")
    fetcher_module_detail["workFlowInfo"]["stepList"] = []
    api = _wire_fetcher(
        monkeypatch, tmp_path, service,
        list_rows=[{"workingOrderCode": "AL2601", "orderStatus": "Finish",
                    "currentPoint": "step-2", "updateTime": "2026-12-05 12:00:00"}],
        detail=fetcher_module_detail)

    fetcher = fetcher_module.JiangsuSmartEventPlatformSyncFetcher()
    result = asyncio.run(fetcher.fetch_and_store())
    assert result["failed_queries"] == 1
    assert result["finished_events"] == 0
    stored = next(ev for ev in service._load_store()["events"] if ev["event_id"] == event["event_id"])
    assert stored["event_status"] == "待反馈"
    assert not any(op["action"] == "event_feedback" for op in stored["operation_records"])

    api.gets.clear()
    complete = _alarm_detail("AL2601", submit_remark="第二次取得有效平台反馈")
    for step in complete["workFlowInfo"]["stepList"]:
        if step.get("formCode") == "InstrumentFaultProcess":
            step["orderDetailDto"]["alarmJudgments"] = []
            step["orderDetailDto"]["alarmHandlingMethod"] = ""
    _wire_fetcher(monkeypatch, tmp_path, service,
                  list_rows=[{"workingOrderCode": "AL2601", "orderStatus": "Finish",
                              "currentPoint": "step-2", "updateTime": "2026-12-05 12:01:00"}],
                  detail=complete)
    result = asyncio.run(fetcher.fetch_and_store())
    assert result["finished_events"] == 1
    stored = next(ev for ev in service._load_store()["events"] if ev["event_id"] == event["event_id"])
    record = next(op for op in stored["operation_records"] if op["action"] == "event_feedback")
    assert "第二次取得有效平台反馈" in record["details"]["feedback"]

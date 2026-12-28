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
    assert "更换采样泵并复测" in feedback_record["details"]["field_conclusion"]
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


def test_case_lifecycle_and_rendered_comparison(service):
    from app.services.jiangsu_smart_event_cases import business_case, related_cases
    from app.scheduled_tasks.executor.task_executor import _render_event_context
    from app.scheduled_tasks.models.event import TaskEvent

    old = _seed_event(service)
    assert business_case(old) is None
    assert business_case({**old, "event_status": "已反馈", "operation_records": [
        {"action": "event_feedback", "details": {"source": "review_reject", "feedback": "重判"}}
    ]}) is None
    assert business_case({**old, "archived": True})["result"] is None
    _dispatch(service, old["event_id"])
    saved = service.record_platform_order_sync(
        old["event_id"], order_status="Finish", work_order_code="AL2601",
        feedback="维修人姓名及附件", field_conclusion="更换采样泵并复测")
    assert business_case(saved)["order"] == "AL2601"
    index = service._load_list_store()["events"]
    current = {**old, "event_id": "new", "merged_alarm_ids": ["new"]}
    assert not related_cases(old, index, service._load_store)
    assert not related_cases({**current, "primary_clue_tag": "不同症状"}, index, service._load_store)
    refs = related_cases(current, index * 3, service._load_store)
    assert list(refs) == [old["event_id"]]
    text = _render_event_context(TaskEvent(event_id="new", event_type="jiangsu.smart_event.alarm",
                                         payload={"historical_comparison": refs}))
    assert "更换采样泵并复测" in text
    assert "疑似仪器故障" not in text and "维修人姓名" not in text


def test_case_ignores_completion_notice(service):
    from app.services.jiangsu_smart_event_cases import business_case
    event = _seed_event(service)
    _dispatch(service, event["event_id"])
    saved = service.record_platform_order_sync(event["event_id"], order_status="Finish",
                                               work_order_code="AL2601")
    assert business_case(saved) is None


def test_case_prefers_different_field_results():
    from app.services.jiangsu_smart_event_cases import related_cases
    def example(key, result):
        return dict(event_id=key, primary_clue_tag="断数", site_id="S", has_field_result=True,
                    operation_records=[dict(action="event_feedback", details=dict(
                        source="platform_sync", work_order_code=key, field_conclusion=result))])
    rows = [example("a", "检修供电"), example("b", "修复网络"), example("c", "修复网络")]
    refs = related_cases(example("new", ""), rows, lambda **kw: {"events": rows})
    assert list(refs) == ["c", "a"]


# ---------------------------------------------------------------- 现场结论的有效性


def _finish(service, event_id, remark="更换采样泵并复测", *, code="AL2601", feedback=None):
    return service.record_platform_order_sync(
        event_id, work_order_code=code, order_status="Finish", node_name="省中心审核",
        feedback=feedback if feedback is not None else f"现场处理：{remark}", field_conclusion=remark)


def _platform_records(event):
    return [op for op in event["operation_records"] if op["action"] in {"event_feedback", "platform_order_sync"}]


def _stored(service, event_id):
    return next(ev for ev in service._load_store()["events"] if ev["event_id"] == event_id)


def _judged(service, key, remark):
    """由智能事件研判任务处置过、平台工单已完结的事件：持久化的研判结果是任务归属的依据。"""
    from app.services.jiangsu_smart_event import SMART_EVENT_TASK_ID

    event = _seed_event(service, event_id=f"evt-{key}", site=f"3203820{key:02d}")
    store = service._load_store()
    target = next(item for item in store["events"] if item["event_id"] == event["event_id"])
    target["ai_judgment"] = {"task_id": SMART_EVENT_TASK_ID, "execution_id": f"exec:{key}", "status": "success"}
    service._save_store(store)
    _dispatch(service, event["event_id"], f"AL-{key}")
    return _finish(service, event["event_id"], remark=remark, code=f"AL-{key}")


def test_conclusion_validity_follows_appended_platform_records(service):
    """现场结论现在是否有效，由追加的操作记录重放得出；更正、撤回、作废、退回重做都走真实回流入口。"""
    from app.services.jiangsu_smart_event_cases import business_case, case_from_event

    event = _seed_event(service)
    _dispatch(service, event["event_id"])
    first = _finish(service, event["event_id"])
    assert first["event_status"] == "已反馈" and first["has_field_result"] is True
    original = case_from_event(first)
    assert original.field_conclusion and business_case(first)["result"] == "更换采样泵并复测"
    # 同一结论重复完结：幂等，不追加记录，版本不变。
    repeated = _finish(service, event["event_id"])
    assert len(_platform_records(repeated)) == 1 and case_from_event(repeated).version == original.version

    # 更正：追加一条新反馈取代旧结论，旧记录保留供追溯。
    corrected = _finish(service, event["event_id"], remark="更换采样泵并复测，复测不合格，已报修仪器")
    records = _platform_records(corrected)
    assert [op["action"] for op in records] == ["event_feedback", "event_feedback"]
    assert records[0]["details"]["field_conclusion"] == "更换采样泵并复测"
    assert business_case(corrected)["result"] == "更换采样泵并复测，复测不合格，已报修仪器"
    assert business_case(corrected)["operation_id"] == records[1]["operation_id"]
    assert case_from_event(corrected).version != original.version

    # 撤回：平台再次完结时现场结论被清空，事件不再有有效结论，也不再是案例。
    withdrawn = _finish(service, event["event_id"], remark="", feedback="平台已清空现场结论")
    last = _platform_records(withdrawn)[-1]
    assert "field_conclusion" not in last["details"] and withdrawn["has_field_result"] is False
    assert business_case(withdrawn) is None and case_from_event(withdrawn) is None
    # 撤回后又补回同一结论：结论重新有效，即使内容一致也属于新的生效阶段。
    restored = _finish(service, event["event_id"])
    assert business_case(restored)["result"] == "更换采样泵并复测"
    assert case_from_event(restored).version != original.version

    # 作废：已完结的工单被平台作废，结论失效；审计记录里保留"平台工单已作废"。
    voided = service.record_platform_order_sync(event["event_id"], work_order_code="AL2601", order_status="Invalid")
    assert _platform_records(voided)[-1]["summary"] == "平台工单已作废"
    assert voided["has_field_result"] is False and business_case(voided) is None

    # 退回重做：已完结的工单又回到流转中，结论在再次完结前不作数。
    reopened_event = _seed_event(service, event_id="evt-reopen", site="320382005")
    _dispatch(service, reopened_event["event_id"], "AL2602")
    _finish(service, reopened_event["event_id"], code="AL2602", remark="检修供电")
    reopened = service.record_platform_order_sync(
        reopened_event["event_id"], work_order_code="AL2602", order_status="Doing", node_name="现场处理")
    assert _platform_records(reopened)[-1]["details"]["order_status"] == "Doing"
    assert reopened["has_field_result"] is False and business_case(reopened) is None
    redone = _finish(service, reopened_event["event_id"], code="AL2602", remark="检修供电并更换开关")
    assert business_case(redone)["result"] == "检修供电并更换开关"

    # 两张工单：新工单作废后，旧工单仍然有效的结论重新成为当前结论。
    two = _seed_event(service, event_id="evt-two-orders", site="320382006")
    _dispatch(service, two["event_id"], "AL2603")
    _finish(service, two["event_id"], code="AL2603", remark="旧工单结论")
    service.dispatch_order(two["event_id"], title="再次派单")
    service.record_platform_dispatch(
        two["event_id"], {"status": "synced", "work_order_code": "AL2604", "order_type": "InstrumentFault"})
    newest = _finish(service, two["event_id"], code="AL2604", remark="新工单结论")
    assert business_case(newest)["order"] == "AL2604"
    back = service.record_platform_order_sync(two["event_id"], work_order_code="AL2604", order_status="Invalid")
    assert business_case(back)["order"] == "AL2603" and business_case(back)["result"] == "旧工单结论"

    # 已归档的事件不再接受平台回流：以归档时仍有效的结论为准（上面作废过的事件只剩归档事实）。
    store = service._load_store()
    target = next(item for item in store["events"] if item["event_id"] == event["event_id"])
    target.update(archived=True, event_status="已归档", archived_at="2026-12-06T09:00:00+08:00")
    service._save_store(store)
    frozen = business_case(_stored(service, event["event_id"]))
    assert frozen["archived"] is True and frozen["result"] is None
    with pytest.raises(ValueError, match="smart_event_archived"):
        service.record_platform_order_sync(event["event_id"], work_order_code="AL2601", order_status="Finish")


def test_published_memory_stops_referencing_voided_corrected_or_withdrawn_cases(tmp_path):
    """已发布经验引用的案例在平台作废、更正或撤回后立即失效：引用核验不过，这条经验不再注入。"""
    from pathlib import Path

    from app.scheduled_tasks.business_memory import (
        REFERENCE_CHANGED,
        REFERENCE_MISSING,
        REFERENCE_VALID,
        BusinessMemoryStorage,
        consolidate_task,
        read_business_memory,
    )
    from app.scheduled_tasks.business_memory.consolidation import STATUS_CANDIDATE_PUBLISHED
    from app.scheduled_tasks.business_memory.eligibility import EXPERIENCE_CHECK_HINT
    from app.scheduled_tasks.jiangsu_default_tasks import build_jiangsu_smart_event_task
    from app.scheduled_tasks.models import BusinessMemoryMode, TaskEvent
    from app.services.jiangsu_smart_event_cases import JiangsuSmartEventCaseSource

    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=object())
    events = [_judged(service, key, f"现场结论{key}") for key in (1, 2, 3)]
    ids = [item["event_id"] for item in events]
    source = JiangsuSmartEventCaseSource(service)
    task = build_jiangsu_smart_event_task()
    task.business_memory.mode = BusinessMemoryMode.ACTIVE
    storage = BusinessMemoryStorage(task, base_dir=Path(tmp_path) / "bm", namespace="jiangsu-ops")

    async def model(prompt):
        return json.dumps({"experiences": [{
            "type": EXPERIENCE_CHECK_HINT, "check_hint": "核查站房供电与UPS记录", "applies_to": {"症状": "仪器报警"},
            "support_case_ids": ids, "counter_case_ids": [], "different_outcome_case_ids": [],
            "explanation": "", "limitations": "仅限已反馈的同类事件"}]}, ensure_ascii=False)

    result = asyncio.run(consolidate_task(task, storage=storage, source=source, model_call=model))
    assert result.status == STATUS_CANDIDATE_PUBLISHED and result.case_count == 3 and result.excluded == {}
    storage.approve(1, approver="张审核")
    references = [case.reference() for case in source.list_cases(task).cases]
    fresh = TaskEvent(event_id="evt-new", event_type="jiangsu.smart_event.alarm",
                      attributes={"smart_event_id": "evt-new"})
    assert read_business_memory(task, fresh, storage=storage, source=source).audit["injected_entries"] == 1

    # 作废：该事件未归档且不再有有效结论，不再是案例；引用失效，这条经验整条不注入。
    service.record_platform_order_sync(ids[0], work_order_code="AL-1", order_status="Invalid")
    validity = source.verify_references(task, references)
    assert validity[ids[0]] == REFERENCE_MISSING
    assert [validity[case_id] for case_id in ids[1:]] == [REFERENCE_VALID, REFERENCE_VALID]
    skipped = read_business_memory(task, fresh, storage=storage, source=source)
    assert skipped.section is None and skipped.audit["reason"] == "no_injectable_entries"
    assert skipped.audit["skipped"] == {"reference_invalid": 1}

    # 更正：补回一条不同的结论后案例恢复，但版本已变，旧引用仍不放行。
    _finish(service, ids[0], code="AL-1", remark="更正后的结论")
    assert source.verify_references(task, references)[ids[0]] == REFERENCE_CHANGED
    assert read_business_memory(task, fresh, storage=storage, source=source).section is None

    # 撤回：再次完结时结论被清空，案例再次失去资格。
    _finish(service, ids[1], code="AL-2", remark="")
    assert source.verify_references(task, references)[ids[1]] == REFERENCE_MISSING
    assert source.verify_references(task, references)[ids[2]] == REFERENCE_VALID


# ---------------------------------------------------------------- 完结后的平台复查


def _row(status="Finish", point="step-2", code="AL2601"):
    return {"workingOrderCode": code, "orderStatus": status, "currentPoint": point,
            "updateTime": "2026-12-05 12:00:00"}


def _clock(monkeypatch):
    """给抓取器一个可拨动的时钟。事件记录的时间取真实时间，时钟从当前时刻起算。"""
    from datetime import datetime, timedelta

    from app.fetchers import jiangsu_smart_event_platform_sync as fetcher_module

    clock = {"now": datetime.now().astimezone(), "hours": 0.0}
    monkeypatch.setattr(
        fetcher_module.JiangsuSmartEventPlatformSyncFetcher, "_now",
        staticmethod(lambda: clock["now"] + timedelta(hours=clock["hours"])))
    return clock


def _finished_order(monkeypatch, tmp_path):
    """平台工单已完结回流过一次的事件，以及可就地修改的平台列表行与详单。"""
    from app.fetchers import jiangsu_smart_event_platform_sync as fetcher_module

    clock = _clock(monkeypatch)
    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=object())
    event = _seed_event(service)
    _dispatch(service, event["event_id"])
    rows, detail = [_row()], _alarm_detail("AL2601")
    api = _wire_fetcher(monkeypatch, tmp_path, service, list_rows=rows, detail=detail)
    fetcher = fetcher_module.JiangsuSmartEventPlatformSyncFetcher()
    assert asyncio.run(fetcher.fetch_and_store())["finished_events"] == 1
    return service, event["event_id"], rows, detail, api, fetcher, clock


def _process_step(detail):
    return next(step for step in detail["workFlowInfo"]["stepList"]
                if step.get("formCode") == "InstrumentFaultProcess")


def _run(fetcher):
    return asyncio.run(fetcher.fetch_and_store())


def test_platform_sync_fetcher_catches_void_after_finish_within_watch_window(tmp_path, monkeypatch):
    """完结后平台作废：复查间隔内不查，到期后追上并使结论失效；作废后不再查询。"""
    from app.services.jiangsu_smart_event_cases import business_case, case_from_event

    service, event_id, rows, _detail, api, fetcher, clock = _finished_order(monkeypatch, tmp_path)
    assert case_from_event(_stored(service, event_id)).field_conclusion
    clock["hours"] = 1
    calls = len(api.gets)
    assert _run(fetcher)["status"] == "empty" and len(api.gets) == calls
    clock["hours"] = 25
    rows[0].update(orderStatus="Invalid")
    result = _run(fetcher)
    assert (result["watched_events"], result["synced_events"], result["failed_queries"]) == (1, 1, 0)
    stored = _stored(service, event_id)
    assert [op["summary"] for op in stored["operation_records"]
            if op["action"] == "platform_order_sync"] == ["平台工单已作废"]
    assert stored["has_field_result"] is False and business_case(stored) is None
    assert case_from_event(stored) is None
    calls = len(api.gets)
    clock["hours"] = 49
    assert _run(fetcher)["status"] == "empty" and len(api.gets) == calls


def test_platform_sync_fetcher_recheck_skips_unchanged_and_records_corrected_conclusion(tmp_path, monkeypatch):
    from app.services.jiangsu_smart_event_cases import business_case, case_from_event

    service, event_id, _rows, detail, api, fetcher, clock = _finished_order(monkeypatch, tmp_path)
    original = case_from_event(_stored(service, event_id))
    clock["hours"] = 25
    unchanged = _run(fetcher)
    assert (unchanged["watched_events"], unchanged["rechecked_events"], unchanged["synced_events"]) == (1, 1, 0)
    assert [op["action"] for op in _platform_records(_stored(service, event_id))] == ["event_feedback"]
    assert case_from_event(_stored(service, event_id)).version == original.version
    # 复查间隔内不再查询。
    clock["hours"] = 30
    calls = len(api.gets)
    assert _run(fetcher)["status"] == "empty" and len(api.gets) == calls
    # 平台更正了现场填报：下一次到期复查追加一条取代旧结论的反馈。
    clock["hours"] = 50
    _process_step(detail)["orderDetailDto"]["submitRemark"] = "更换采样泵并复测，复测不合格已报修"
    result = _run(fetcher)
    assert (result["watched_events"], result["finished_events"], result["failed_queries"]) == (1, 1, 0)
    stored = _stored(service, event_id)
    feedbacks = [op for op in stored["operation_records"] if op["action"] == "event_feedback"]
    assert len(feedbacks) == 2 and feedbacks[0]["details"]["field_conclusion"].endswith("更换采样泵并复测")
    assert business_case(stored)["result"].endswith("更换采样泵并复测，复测不合格已报修")
    assert case_from_event(stored).version != original.version


def test_platform_sync_fetcher_recheck_records_withdrawn_conclusion(tmp_path, monkeypatch):
    """平台再次完结时现场填报被清空：按撤回处理，结论失效，不追加作废或更正。"""
    from app.services.jiangsu_smart_event_cases import business_case

    service, event_id, _rows, detail, _api, fetcher, clock = _finished_order(monkeypatch, tmp_path)
    clock["hours"] = 25
    dto = _process_step(detail)["orderDetailDto"]
    dto.update(alarmJudgments=[], alarmHandlingMethod="", submitRemark="")
    dto.pop("isUnplannedEntry", None)
    result = _run(fetcher)
    assert (result["finished_events"], result["failed_queries"]) == (1, 0)
    stored = _stored(service, event_id)
    assert [op["action"] for op in stored["operation_records"][-2:]] == ["event_feedback", "event_feedback"]
    assert "field_conclusion" not in stored["operation_records"][-1]["details"]
    assert stored["has_field_result"] is False and business_case(stored) is None


def test_platform_sync_fetcher_tracks_reopened_order_until_it_finishes_again(tmp_path, monkeypatch):
    """退回重做的工单按未完结跟踪，不受复查间隔限制；再次完结后结论重新有效。"""
    from app.services.jiangsu_smart_event_cases import business_case, case_from_event

    service, event_id, rows, _detail, _api, fetcher, clock = _finished_order(monkeypatch, tmp_path)
    original = case_from_event(_stored(service, event_id))
    clock["hours"] = 25
    rows[0].update(orderStatus="Doing", currentPoint="step-1")
    reopened = _run(fetcher)  # 这一次是到期复查，查到工单已退回流转中
    assert (reopened["tracked_events"], reopened["watched_events"], reopened["synced_events"]) == (1, 1, 1)
    stored = _stored(service, event_id)
    assert stored["operation_records"][-1]["action"] == "platform_order_sync"
    assert stored["has_field_result"] is False and business_case(stored) is None
    rows[0].update(orderStatus="Finish", currentPoint="step-2")
    refinished = _run(fetcher)  # 时钟未动：未完结的工单每轮都查
    assert (refinished["watched_events"], refinished["finished_events"]) == (0, 1)
    stored = _stored(service, event_id)
    assert business_case(stored)["result"] == original.handling["现场反馈"]
    assert case_from_event(stored).version != original.version


def test_platform_sync_fetcher_stops_rechecking_after_watch_window(tmp_path, monkeypatch):
    service, _event_id, _rows, _detail, api, fetcher, clock = _finished_order(monkeypatch, tmp_path)
    clock["hours"] = 24 * 7 + 1
    calls = len(api.gets)
    assert _run(fetcher)["status"] == "empty" and len(api.gets) == calls


def test_platform_sync_fetcher_recheck_retries_failed_detail_after_interval(tmp_path, monkeypatch):
    """复查时详单不可用：记为失败，按复查间隔重试，不每轮重查；首次完结回流仍每轮重试。"""
    service, event_id, _rows, detail, api, fetcher, clock = _finished_order(monkeypatch, tmp_path)
    clock["hours"] = 25
    _process_step(detail)["orderDetailDto"]["isSubmit"] = False
    failed = _run(fetcher)
    assert (failed["watched_events"], failed["failed_queries"], failed["synced_events"]) == (1, 1, 0)
    assert len(_platform_records(_stored(service, event_id))) == 1
    clock["hours"] = 26
    calls = len(api.gets)
    assert _run(fetcher)["status"] == "empty" and len(api.gets) == calls
    clock["hours"] = 50
    _process_step(detail)["orderDetailDto"]["isSubmit"] = True
    retried = _run(fetcher)
    assert (retried["rechecked_events"], retried["failed_queries"]) == (1, 0)


def test_same_text_new_order_and_reconfirmation():
    from app.services.jiangsu_smart_event_cases import case_from_event

    def feedback(code, at):
        return dict(action="event_feedback", created_at=at, details=dict(
            source="platform_sync", work_order_code=code, field_conclusion="恢复供电"))

    ops = [feedback("A", "2026-01-01")]
    event = dict(event_id="E", operation_records=ops)
    first = case_from_event(event)
    ops.append(feedback("A", "2026-01-02"))
    assert case_from_event(event).version == first.version
    ops.append(dict(action="platform_order_sync", details=dict(work_order_code="A", order_status="Invalid")))
    ops.append(feedback("B", "2026-02-01"))
    second = case_from_event(event)
    assert second.version != first.version
    assert second.field_effective_at == "2026-02-01"
    ops.append(dict(action="platform_order_sync", details=dict(work_order_code="B", order_status="Redo")))
    ops.append(feedback("B", "2026-02-01"))
    assert case_from_event(event).version != second.version


@pytest.mark.parametrize("archived", [False, True])
def test_memory_reference_rechecked_without_dispatch(tmp_path, monkeypatch, archived):
    from app.fetchers import jiangsu_smart_event_platform_sync as sync
    from app.services.jiangsu_smart_event_cases import business_case

    service, event_id, rows, detail, api, fetcher, clock = _finished_order(monkeypatch, tmp_path)
    monkeypatch.setattr(sync, "_memory_references", lambda: {event_id})
    store = service._load_store()
    target = next(e for e in store["events"] if e["event_id"] == event_id)
    if archived:
        target.update(archived=True, event_status="已归档")
        service._save_store(store)
    before = service._load_store()["tasks"]
    clock["hours"] = 24 * 9
    _process_step(detail)["orderDetailDto"]["submitRemark"] = "复查更正"
    assert _run(fetcher)["synced_events"] == 1
    assert "复查更正" in business_case(_stored(service, event_id))["result"]
    assert _run(fetcher)["status"] == "empty"
    clock["hours"] += 24 * 8
    rows[0]["orderStatus"] = "Invalid"
    assert _run(fetcher)["synced_events"] == 1
    case = business_case(_stored(service, event_id))
    if archived:
        assert case["archived"] and case["result"] is None
    else:
        assert case is None
    assert service._load_store()["tasks"] == before


def test_long_term_recheck_retries_after_failure(tmp_path, monkeypatch):
    from app.fetchers import jiangsu_smart_event_platform_sync as sync

    service, event_id, rows, detail, api, fetcher, clock = _finished_order(monkeypatch, tmp_path)
    monkeypatch.setattr(sync, "_memory_references", lambda: {event_id})
    clock["hours"] = 24 * 9
    _process_step(detail)["orderDetailDto"]["isSubmit"] = False
    assert _run(fetcher)["failed_queries"] == 1
    assert _run(fetcher)["status"] == "empty"
    clock["hours"] += 25
    _process_step(detail)["orderDetailDto"]["isSubmit"] = True
    assert _run(fetcher)["rechecked_events"] == 1


# ---------------------------------------------------------------- 关联故障单的现场处理表单


def _form(remark="更换采样泵", process_type=1, **extra):
    from app.services import jiangsu_smart_event_app_orders as orders

    return [{"remark": remark, "process_type": process_type,
             "process_type_label": orders._process_type_label(process_type),
             "operator": "李四", "processed_at": "2026-12-27 09:00:00", "remote": 0, **extra}]


def _form_event(service, key, *, status="待复核", judged=True):
    """由智能事件研判任务处置过、关联了一张尚未回填处理表单的 APP 故障单的事件。"""
    from app.services.jiangsu_smart_event import SMART_EVENT_TASK_ID

    event = _seed_event(service, event_id=f"evt-form-{key}", site=f"3203821{key:02d}")
    store = service._load_store()
    target = next(item for item in store["events"] if item["event_id"] == event["event_id"])
    target["event_status"] = status
    if judged:
        target["ai_judgment"] = {"task_id": SMART_EVENT_TASK_ID, "execution_id": f"exec:form{key}",
                                 "status": "success", "final_response": "上一轮结论"}
    else:
        # 种子事件自带 AI 事件类型，会被当成已有研判：未研判场景要去掉。
        target.pop("ai_event_type", None)
    target["app_fault_orders"] = {"FA-FORM": {
        "workingOrderCode": "FA-FORM", "stationCode": target["site_id"], "orderStatus": "Doing",
        "match": "station_day_device", "createTime": "2026-12-27T08:30:00"}}
    service._save_store(store)
    return _stored(service, event["event_id"])


def _record_form(service, event_id, forms, code="FA-FORM"):
    from app.services import jiangsu_smart_event_app_orders as orders

    return service.record_fault_order_form(
        event_id, work_order_code=code, feedback=orders.form_feedback(code, forms),
        field_conclusion=orders.form_conclusion(forms))


def _form_records(event):
    return [op for op in event["operation_records"]
            if op["action"] == "event_feedback" and op["details"].get("source") == "app_fault_order"]


def _form_cards(service, event_id):
    return [task for task in service._load_store()["tasks"]
            if task["event_id"] == event_id and task["task_type"] == "ai_judgment"]


def test_fault_order_form_records_conclusion_and_queues_incremental_round(service):
    """运维提交处理表单：记为待核实现场反馈，排一轮增量研判，不发群消息。"""
    from app.services import jiangsu_smart_event_app_orders as orders
    from app.services.jiangsu_smart_event_automation import incremental_ready_at, is_human_review_continuation
    from app.services.jiangsu_smart_event_brief import render_round_brief
    from app.services.jiangsu_smart_event_cases import business_case, case_from_event, platform_order_states
    from app.services.jiangsu_smart_event_workbench import work_order_view

    event = _form_event(service, 1)
    assert business_case(event) is None
    forms = _form(remote=1, change_time="2026-12-27 10:00:00")
    recorded, changed = _record_form(service, event["event_id"], forms)
    assert changed is True
    assert recorded["event_status"] == "已反馈" and recorded["has_field_result"] is False
    conclusion = "处理方式：现场维修；远程处理：是；换机时间：2026-12-27 10:00:00；处理说明：更换采样泵"
    record, = _form_records(recorded)
    assert record["details"]["field_conclusion"] == conclusion
    assert record["details"]["work_order_code"] == "FA-FORM"
    assert record["summary"].startswith("收到故障工单处理反馈")
    # 案例与反馈都不带操作人；反馈正文比结论多带处理时间。
    assert "李四" not in record["details"]["feedback"] + record["details"]["field_conclusion"]
    assert "处理时间：2026-12-27 09:00:00" in record["details"]["feedback"]
    assert "处理时间" not in record["details"]["field_conclusion"]
    card, = _form_cards(service, event["event_id"])
    assert card["continuity"]["reason"] == "feedback"
    assert card["continuity"]["feedback"]["source"] == orders.FORM_SOURCE
    # 与人工反馈同一待遇：不等静默窗，也不被自动研判水位线与告警闸门拦下。
    assert is_human_review_continuation(card)
    assert incremental_ready_at(recorded, card, service.load_config()) is None

    assert platform_order_states(recorded)["fa-form"]["state"] == "finished"
    assert business_case(recorded) is None
    recorded["app_fault_orders"]["FA-FORM"].update(orderStatus="Finish", approval="省中心审核通过")
    assert business_case(recorded) is None
    recorded["app_fault_orders"]["FA-FORM"]["fault_relation"] = "同一故障"
    assert business_case(recorded)["result"] == conclusion
    assert case_from_event(recorded).field_conclusion and case_from_event(recorded).handling == {"现场反馈": conclusion}
    brief = render_round_brief(reason="feedback", previous=None, ledger=[], new_clues=[],
                               feedback=card["continuity"]["feedback"], instruction="按反馈更新结论")
    assert "- 故障工单处理反馈（" in brief and "更换采样泵" in brief and "李四" not in brief
    flow = next(item for item in work_order_view(recorded)["flow_records"] if item["action"] == "event_feedback")
    assert flow["action_label"] == "故障工单处理反馈" and flow["source"] == orders.FORM_SOURCE


def test_fault_order_form_is_idempotent_then_tracks_correction_and_void(service):
    from app.services import jiangsu_smart_event_app_orders as orders
    from app.services.jiangsu_smart_event_cases import business_case, case_from_event

    event = _form_event(service, 2)
    store = service._load_store()
    store["events"][0]["app_fault_orders"]["FA-FORM"].update(
        orderStatus="Finish", approval="省中心审核通过", fault_relation="同一故障")
    service._save_store(store)
    forms = _form()
    first = _record_form(service, event["event_id"], forms)[0]
    version = case_from_event(first).version
    cards = len(_form_cards(service, event["event_id"]))
    recorded, changed = _record_form(service, event["event_id"], forms)
    assert changed is False and len(_form_records(recorded)) == 1
    assert len(_form_cards(service, event["event_id"])) == cards
    assert case_from_event(_stored(service, event["event_id"])).version == version

    # 追加一次处理：新反馈取代旧结论，案例版本变化。
    corrected = _record_form(service, event["event_id"], forms + _form("返厂维修，已换回原机", 3))[0]
    assert [op["details"]["field_conclusion"] for op in _form_records(corrected)] == [
        "处理方式：现场维修；处理说明：更换采样泵",
        "第1次处理：处理方式：现场维修；处理说明：更换采样泵。"
        "第2次处理：处理方式：换回原机；处理说明：返厂维修，已换回原机"]
    assert business_case(corrected)["result"].startswith("第1次处理")
    assert case_from_event(corrected).version != version
    # 上一张增量卡还没执行：更正后的反馈并入同一张卡（两段各自带来源标签），不重复排队。
    card, = _form_cards(service, event["event_id"])
    assert card["status"] == "待执行"
    assert card["continuity"]["feedback"]["feedback"].count(f"【{orders.FORM_LABEL}】") == 2

    # 工单作废：结论失效，未归档的事件不再是案例。
    voided = service.record_platform_order_sync(
        event["event_id"], work_order_code="FA-FORM", order_status="Invalid")
    assert voided["has_field_result"] is False and business_case(voided) is None
    assert _platform_records(voided)[-1]["summary"] == "平台工单已作废"


def test_fault_order_form_void_reaches_event_back_in_review(service):
    """人工退回后事件回到待复核：此时工单被作废，已记的结论照样失效。"""
    from app.services.jiangsu_smart_event_cases import business_case

    event = _form_event(service, 3)
    _record_form(service, event["event_id"], _form())
    store = service._load_store()
    next(item for item in store["events"] if item["event_id"] == event["event_id"])["event_status"] = "待复核"
    service._save_store(store)
    voided = service.record_platform_order_sync(
        event["event_id"], work_order_code="FA-FORM", order_status="Invalid")
    assert voided["event_status"] == "待复核" and voided["has_field_result"] is False
    assert business_case(voided) is None


def test_fault_order_form_waits_until_the_event_can_take_it(service):
    """尚无研判、有研判在执行、已归档：先不记，留给具备条件后的下一次回查。"""
    from app.services.jiangsu_smart_event_cases import business_case

    unjudged = _form_event(service, 4, status="未研判", judged=False)
    recorded, changed = _record_form(service, unjudged["event_id"], _form())
    assert changed is False and not _form_records(recorded) and recorded["event_status"] == "未研判"

    event = _form_event(service, 5)
    card = service._create_ai_task(event)
    card["status"] = "执行中"
    store = service._load_store()
    store["tasks"].append(card)
    service._save_store(store)
    recorded, changed = _record_form(service, event["event_id"], _form())
    assert changed is False and not _form_records(recorded)
    store = service._load_store()
    next(item for item in store["tasks"] if item["task_id"] == card["task_id"])["status"] = "已完成"
    service._save_store(store)
    assert _record_form(service, event["event_id"], _form())[1] is True

    archived = _form_event(service, 6, status="已归档")
    store = service._load_store()
    next(item for item in store["events"] if item["event_id"] == archived["event_id"])["archived"] = True
    service._save_store(store)
    recorded, changed = _record_form(service, archived["event_id"], _form())
    assert changed is False and business_case(recorded)["result"] is None


def test_fault_order_form_without_handling_content_is_not_a_conclusion(service):
    """只有流程状态、远程或换机时间的表单不构成现场结论；仅有处理说明的构成。"""
    from app.services import jiangsu_smart_event_app_orders as orders

    assert orders.form_conclusion([]) == ""
    assert orders.form_conclusion([{"remote": 1, "change_time": "2026-12-27 10:00:00"}]) == ""
    event = _form_event(service, 7)
    recorded, changed = _record_form(service, event["event_id"], [{"remote": 1, "processed_at": "2026-12-27 09:00:00"}])
    assert changed is False and not _form_records(recorded) and recorded["event_status"] == "待复核"
    recorded, changed = _record_form(service, event["event_id"], _form("重启数采后恢复", None))
    assert changed is True
    assert _form_records(recorded)[0]["details"]["field_conclusion"] == "处理说明：重启数采后恢复"


def test_fault_order_form_is_accepted_for_events_awaiting_archive(service):
    event = _form_event(service, 8, status="待归档")
    recorded, changed = _record_form(service, event["event_id"], _form())
    assert changed is True and recorded["event_status"] == "已反馈"


def test_fault_order_form_round_enqueues_no_alarm_push(service, monkeypatch):
    """表单触发的这一轮不对应任何待推送告警：研判出结果后也不发群消息。"""
    from datetime import datetime

    from app.services import jiangsu_smart_event_notifications as notices

    enqueued = []

    async def fake_enqueue(*args, **kwargs):
        enqueued.append(args)
        return {"id": "wx-1"}

    monkeypatch.setattr(notices.wechat_push_queue, "enqueue_wechat_message", fake_enqueue)
    event = _form_event(service, 9)
    _record_form(service, event["event_id"], _form())
    result = asyncio.run(notices.notify(service, datetime.now().astimezone(), {"alarm_push_enabled": True}))
    assert result == {"status": "success", "outcomes": []}
    assert enqueued == []
    # 推送记录视图里只有告警自己的消息：这一轮没有留下任何推送。
    view = notices.push_view(_stored(service, event["event_id"]), {"alarm_notifications": {}})
    assert view["alarm_pushes"] == [] and view["alarm_notices"] == {}


def test_returned_platform_order_revokes_unconsumed_feedback(service):
    event_id = _seed_event(service)["event_id"]
    _dispatch(service, event_id)
    service.record_platform_order_sync(event_id, work_order_code="AL2601", order_status="Finish",
                                       feedback="首次完工", field_conclusion="首次完工")
    updated = service.record_platform_order_sync(event_id, work_order_code="AL2601", order_status="Doing")
    assert updated["event_status"] == "待反馈" and not updated["has_field_result"]
    card, = _form_cards(service, event_id)
    assert card["status"] == "已取消"
    assert service._continuity_context(updated, card)["feedback"] is None


def test_receipt_distinguishes_definite_failure_from_unknown(service):
    from app.services.jiangsu_smart_event_closure import closure_blocker

    event_id = _seed_event(service)["event_id"]
    service.dispatch_order(event_id, title="首次")
    failed = service.record_platform_dispatch(event_id, {"status": "failed", "not_created": True})
    assert failed["event_status"] == "待复核" and failed["dispatch_state"] == "failed"
    service.dispatch_order(event_id, title="重试")
    unknown = service.record_platform_dispatch(event_id, {"status": "synced", "work_order_code": ""})
    assert closure_blocker(unknown) == "平台派单待回查"
    with pytest.raises(ValueError):
        service.dispatch_order(event_id, title="不允许重复派单")
    resolved = service.record_platform_dispatch(event_id, {"status": "linked", "work_order_code": "AL1"})
    assert resolved["platform_order_code"] == "AL1" and resolved["dispatch_state"] == "confirmed"


def test_rejected_app_order_drops_card_feedback_and_allows_resubmission(service):
    from app.services.jiangsu_smart_event_app_orders import reconcile
    from app.services.jiangsu_smart_event_closure import REJECTED

    event = _form_event(service, 12)
    code = "FA-FORM"
    link = event["app_fault_orders"][code]
    link["forms"] = _form()
    assert reconcile(service, event, code) == "form"
    card, = _form_cards(service, event["event_id"])
    context = service._continuity_context(event, card)
    assert context["fault_order_codes"] == [code]
    assert "同设备不代表同一故障" in context["instruction"]
    event = _stored(service, event["event_id"])
    event["app_fault_orders"][code]["approval"] = REJECTED
    assert reconcile(service, event, code) == "voided"
    assert _form_cards(service, event["event_id"])[0]["status"] == "已取消"
    event["app_fault_orders"][code].update(approval="待省中心审核", forms=_form("复查后更换"))
    assert reconcile(service, event, code) == "form"

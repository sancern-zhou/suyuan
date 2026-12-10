"""Integration tests for the Jiangsu workbench judgment and feedback loop."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from app import scheduled_tasks
from app.scheduled_tasks.jiangsu_default_tasks import build_jiangsu_fault_work_order_review_task
from app.scheduled_tasks.models.event import TaskEvent
from app.scheduled_tasks.models.execution import ExecutionStatus, TaskExecution
from app.scheduled_tasks.storage import ExecutionStorage, TaskCaseStorage, TaskStorage
from app.services import jiangsu_fault_work_order_review_feedback as worker
from app.services import jiangsu_work_order_review as orders
from app.services import jiangsu_work_order_review_workbench as workbench
from app.services import jiangsu_task_review_hooks, task_review, task_review_hooks, task_review_learning
from app.services.jiangsu_work_order_review_ingest import ingest_event_evidence
from app.tools.jiangsu import platform_workflow
from app.tools.jiangsu.submit_fault_work_order_review import SubmitFaultWorkOrderReviewTool
from app.tools.task_management.submit_task_review import SubmitTaskReviewTool
from app.utils.path_config import format_agent_path, resolve_agent_path
from config.settings import settings

ORDER_CODE = "FA260902001"
OTHER_CODE = "FA260902002"
SOP = "SOP-01"
TASK_ID = "jiangsu_fault_work_order_review"
EVENT_TYPE = "jiangsu.fault_work_order.review_requested"
FIRST_EVENT = "jsworev_first"
SUBMIT_TOOL = "jiangsu_submit_fault_work_order_review"
ACTOR = {"user_id": "u1", "username": "reviewer"}
FIRST_REASON = "缺少小时剔除边界来源，暂不能确认数据处置。"
FAIL_REASON = "复测已恢复，请按质控记录核对剔除区间起止。"
REVISED_REASON = "质控记录支持首段小时剔除，工单申报需修正。"
CREATED_AT = "2026-09-02T00:10:00+08:00"


@pytest.fixture(autouse=True)
def isolated_registry(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_registry_dir", str(tmp_path))
    monkeypatch.setenv("TASK_REVIEW_STORAGE", "file")
    monkeypatch.setattr(task_review_hooks, "_submission_validators", [])
    monkeypatch.setattr(task_review_hooks, "_decision_listeners", [])
    jiangsu_task_review_hooks.register_task_review_hooks()


@pytest.fixture(autouse=True)
def platform_writeback(monkeypatch):
    monkeypatch.setattr(settings, "jiangsu_platform_writeback_enabled", True)
    submit = AsyncMock(side_effect=AssertionError("工作台反馈不应调用平台写回"))
    monkeypatch.setattr(platform_workflow, "submit_review_decision", submit)
    yield submit
    submit.assert_not_called()


@pytest.fixture(autouse=True)
def distill(monkeypatch):
    stub = AsyncMock(side_effect=AssertionError("测试未配置反馈提炼结果"))
    monkeypatch.setattr(task_review_learning, "_distill", stub)
    return stub


@pytest.fixture
def scheduled_service(monkeypatch):
    service = scheduled_tasks.ScheduledTaskService(
        task_storage=TaskStorage(),
        execution_storage=ExecutionStorage(),
        event_delivery=object(),
        conversation_persistence=object(),
    )
    service.task_storage.create(build_jiangsu_fault_work_order_review_task())
    # The real publisher claims the event. The test controls when its Agent starts.
    monkeypatch.setattr(service, "_execute_event_task", AsyncMock())
    monkeypatch.setattr(scheduled_tasks, "get_scheduled_task_service", lambda: service)
    return service


def _evidence_pack(code=ORDER_CODE, event_id=FIRST_EVENT, *, declared_no_removal=False):
    order = {"workingOrderCode": code, "createTime": "2026-09-02 00:10:00"}
    remark = "无异常数据剔除" if declared_no_removal else "申请剔除 9 月 2 日 00:00 至 01:00"
    return {
        "event_id": event_id,
        "work_order_code": code,
        "sop_id": SOP,
        "summary": "江宁九龙湖 NO 跨度质控异常",
        "station": {"station_code": "3001A", "station_name": "江宁九龙湖"},
        "pollutants_detected_from_text": ["NO"],
        "evidence_time_window": {"start": "2026-09-02 00:00:00", "end": "2026-09-02 23:59:59"},
        "work_order": {
            "list_item": order,
            "detail": {"data": [{"wo": order, "details": [{
                "processStep": "FaultProcess", "processTimeStr": "2026-09-02 01:00:00",
                "submitRemark": remark,
            }]}]},
        },
    }


def _store_event(root, *, code=ORDER_CODE, event_id=FIRST_EVENT, declared_no_removal=False):
    pack = _evidence_pack(code, event_id, declared_no_removal=declared_no_removal)
    path = root / "work_order_review_events" / event_id / "review_evidence_pack.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(pack, ensure_ascii=False), encoding="utf-8")
    ingest_event_evidence(pack, event_dir=path.parent)
    return TaskEvent(
        event_id=event_id,
        event_type=EVENT_TYPE,
        occurred_at=datetime.fromisoformat("2026-09-02T08:30:00+08:00"),
        attributes={"work_order_code": code, "sop_id": SOP},
        payload={
            "work_order_code": code, "sop_id": SOP, "evidence_pack_path": format_agent_path(path),
            "review_submit_tool": SUBMIT_TOOL,
        },
    )


def _running_context(service, event, execution_id):
    claim = service.claim_storage.get(TASK_ID, event.event_id)
    # While the Agent runs, production marks the claim running before it has an execution_id.
    service.claim_storage.mark_status(claim.claim_id, "running")
    task = service.get_task(TASK_ID)
    execution = service.execution_storage.create(TaskExecution(
        execution_id=execution_id, task_id=TASK_ID, task_name=task.name,
        session_id=f"session-{execution_id}", status=ExecutionStatus.RUNNING, total_steps=1,
        trigger_type="event", event_id=event.event_id, event_type=event.event_type,
        event_attributes=event.attributes,
    ))
    return SimpleNamespace(
        session_id=execution.session_id,
        scheduled_task_context=service.executor._runtime_metadata(task, execution)["scheduled_task"],
    )


def _judgment(*, revised=False):
    return {
        "decision": "reject" if revised else "needs_evidence",
        "key_reason": REVISED_REASON if revised else FIRST_REASON,
        "timeline": [{"stage": "created", "at": CREATED_AT, "text": "平台创建质控异常工单"}],
        "data_impact": [{
            "pollutant": "NO", "decision": "partial_exclude", "basis": "小时原始记录与质控日志一致",
            "start": "2026-09-02T00:00:00+08:00", "end": "2026-09-02T01:00:00+08:00",
            "boundary_sources": ["质控任务起止记录", "小时原始记录"],
            "reasonableness_status": "pass", "reasonableness_basis": "异常仅在质控首小时出现",
        }] if revised else [{"pollutant": "NO", "decision": "needs_evidence", "basis": FIRST_REASON}],
    }


async def _submit_first_result(service, event, execution_id):
    claim = service.claim_storage.try_claim(TASK_ID, event)
    assert claim is not None
    context = _running_context(service, event, execution_id)
    result = await SubmitFaultWorkOrderReviewTool().execute(context=context, **_judgment())
    assert result["success"] is True, result
    execution = service.get_execution(execution_id)
    execution.status = ExecutionStatus.SUCCESS
    service.execution_storage.update(execution)
    service.claim_storage.mark_status(claim.claim_id, "succeeded", execution_id=execution_id)
    return task_review.load_review(result["data"]["review_id"])


@pytest_asyncio.fixture
async def first_review(tmp_path, scheduled_service):
    return await _submit_first_result(scheduled_service, _store_event(tmp_path), "exec-first")


async def _feedback(review, verdict, reason=""):
    # Match the synchronous API handler's thread so a stray platform call is observable.
    return await asyncio.to_thread(
        workbench.submit_feedback, ORDER_CODE, review_id=review["review_id"], version=review["version"],
        verdict=verdict, reason=reason, actor=ACTOR,
    )


def test_compact_submission_schema_exposes_only_judgment_fields():
    tool = SubmitFaultWorkOrderReviewTool()
    schema = tool.get_function_schema()
    assert schema["name"] == SUBMIT_TOOL
    assert tool.requires_context
    expected = {"decision", "key_reason", "timeline", "data_impact"}
    assert set(schema["parameters"]["properties"]) == expected
    assert set(schema["parameters"]["required"]) == expected
    assert schema["parameters"]["additionalProperties"] is False


async def test_pass_preserves_ai_judgment_and_does_not_dispatch(first_review, scheduled_service):
    before = workbench.workbench_order(ORDER_CODE)
    assert before["entry"]["review_state"] == "awaiting_review"
    assert before["index"]["judgment"]["key_reason"] == FIRST_REASON

    passed = await _feedback(first_review, "pass")

    assert passed["status"] == "已通过"
    assert passed["review_state"] == "passed"
    assert passed["decision"] == "needs_evidence"
    assert passed["review_id"] == first_review["review_id"]
    assert passed["review_version"] == first_review["version"] + 1
    assert passed["feedback_verdict"] == "pass"
    assert workbench.workbench_order(ORDER_CODE)["entry"] == passed
    saved = task_review.load_review(first_review["review_id"])
    assert saved["submission"] == first_review["submission"]
    assert saved["human_decision"]["actor"] == ACTOR
    assert not saved["human_decision"].get("rerun_event_id")
    assert (await worker.consume_pending_feedback(service=scheduled_service))["dispatched"] == 0


async def test_feedback_rejects_stale_version_wrong_order_and_blank_reason(
    first_review, scheduled_service, tmp_path,
):
    other = await _submit_first_result(
        scheduled_service, _store_event(tmp_path, code=OTHER_CODE, event_id="jsworev_other"), "exec-other",
    )
    newer = await _submit_first_result(
        scheduled_service, _store_event(tmp_path, event_id="jsworev_newer"), "exec-newer",
    )
    assert newer["review_id"] == first_review["review_id"]
    assert newer["version"] > first_review["version"]

    with pytest.raises(workbench.ReviewConflict):
        await _feedback(first_review, "fail", FAIL_REASON)
    with pytest.raises(workbench.ReviewConflict):
        await _feedback(other, "pass")
    with pytest.raises(ValueError, match="原因"):
        await _feedback(newer, "fail", " \t\n ")

    assert task_review.load_review(newer["review_id"]) == newer
    assert task_review.load_review(other["review_id"]) == other


@pytest.mark.parametrize("mismatch", ["session", "claim_status", "order_code"])
async def test_compact_submit_rejects_unbound_execution(scheduled_service, tmp_path, mismatch):
    event = _store_event(tmp_path)
    claim = scheduled_service.claim_storage.try_claim(TASK_ID, event)
    context = _running_context(scheduled_service, event, "exec-unbound")
    if mismatch == "session":
        context.session_id = "another-session"
    elif mismatch == "claim_status":
        scheduled_service.claim_storage.mark_status(claim.claim_id, "claimed")
    else:
        execution = scheduled_service.get_execution("exec-unbound")
        execution.event_attributes["work_order_code"] = OTHER_CODE
        scheduled_service.execution_storage.update(execution)

    result = await SubmitFaultWorkOrderReviewTool().execute(context=context, **_judgment())

    assert result["success"] is False, result
    assert task_review.list_reviews(pending_only=False, category="工单审核") == []
    assert workbench.workbench_order(ORDER_CODE)["entry"]["review_state"] == "awaiting_judgment"


@pytest.mark.parametrize("declared_no_removal", [True, False], ids=["conflict", "agreement"])
async def test_compact_submit_checks_removal_declaration_in_the_bound_snapshot(
    scheduled_service, tmp_path, declared_no_removal,
):
    event = _store_event(tmp_path, declared_no_removal=declared_no_removal)
    assert scheduled_service.claim_storage.try_claim(TASK_ID, event) is not None
    context = _running_context(scheduled_service, event, "exec-verify-removal")
    # Recollection has the opposite declaration. Only the running claim's evidence can decide.
    _store_event(tmp_path, event_id="jsworev_refreshed", declared_no_removal=not declared_no_removal)
    judgment = {
        **_judgment(revised=True), "decision": "approve",
        "key_reason": "质控记录与工单申报的小时处置一致。",
    }

    result = await SubmitFaultWorkOrderReviewTool().execute(context=context, **judgment)

    if declared_no_removal:
        assert result["success"] is False, result
        assert "剔除申报与核定数据处置不一致" in result["summary"]
        assert task_review.list_reviews(pending_only=False, category="工单审核") == []
    else:
        assert result["success"] is True, result
        saved = task_review.load_review(result["data"]["review_id"])
        assert saved["evidence"][0]["path"] == event.payload["evidence_pack_path"]
        assert saved["data_impact"][0]["decision"] == "partial_exclude"


async def test_failure_dispatches_once_and_rerun_keeps_review_identity_and_history(
    first_review, scheduled_service, monkeypatch, distill,
):
    review_id = first_review["review_id"]
    queued = await _feedback(first_review, "fail", f"  {FAIL_REASON}  ")
    assert queued["review_state"] == "rerun_queued"
    assert queued["feedback_verdict"] == "fail"
    assert queued["feedback_reason"] == FAIL_REASON
    assert await _feedback(first_review, "fail", FAIL_REASON) == queued
    with pytest.raises(workbench.ReviewConflict):
        await _feedback(first_review, "fail", "修改已提交的反馈原因")

    failed = task_review.load_review(review_id)
    event_id = failed["human_decision"]["rerun_event_id"]
    feedback_id = failed["human_feedback"]["feedback_id"]
    assert event_id != FIRST_EVENT
    assert failed["human_feedback"]["status"] == "pending"
    assert scheduled_service.claim_storage.get(TASK_ID, event_id) is None

    publish = AsyncMock(wraps=scheduled_service.publish_event)
    monkeypatch.setattr(scheduled_service, "publish_event", publish)
    assert (await worker.consume_pending_feedback(service=scheduled_service))["dispatched"] == 1
    assert (await worker.consume_pending_feedback(service=scheduled_service))["dispatched"] == 0
    publish.assert_awaited_once()
    claim = scheduled_service.claim_storage.get(TASK_ID, event_id)
    assert claim.status == "claimed"
    assert claim.attempt == 1
    rerun = TaskEvent.model_validate(claim.event_snapshot)
    assert rerun.event_id == event_id
    assert rerun.attributes == {"work_order_code": ORDER_CODE, "sop_id": SOP}
    assert rerun.payload["review_submit_tool"] == SUBMIT_TOOL
    assert rerun.payload["source_event_id"] == FIRST_EVENT
    assert rerun.payload["evidence_pack_path"] == first_review["evidence"][0]["path"]
    continuity = rerun.payload["continuity_context"]
    assert continuity["reason"] == "review_reject"
    assert continuity["review_id"] == review_id
    assert continuity["review_version"] == failed["version"]
    assert continuity["feedback_id"] == feedback_id
    feedback = json.loads(resolve_agent_path(continuity["feedback_path"]).read_text(encoding="utf-8"))
    assert feedback["work_order_code"] == ORDER_CODE
    assert feedback["review_version"] == first_review["version"]
    assert feedback["human_feedback"] == {"verdict": "fail", "reason": FAIL_REASON}
    assert feedback["previous_submission"]["decision"] == first_review["decision"]
    assert feedback["previous_submission"]["key_reason"] == FIRST_REASON
    assert feedback["previous_submission"]["timeline"][0]["value"] == "平台创建质控异常工单"
    assert feedback["previous_submission"]["data_impact"] == first_review["data_impact"]

    context = _running_context(scheduled_service, rerun, "exec-rerun")
    assert workbench.workbench_order(ORDER_CODE)["entry"]["review_state"] == "rerun_running"
    submitted = await SubmitFaultWorkOrderReviewTool().execute(context=context, **_judgment(revised=True))
    assert submitted["success"] is True, submitted
    assert submitted["data"] == {"review_id": review_id, "version": failed["version"] + 1}

    current = task_review.load_review(review_id)
    assert current["event_id"] == event_id
    assert current["execution_id"] == "exec-rerun"
    assert current["status"] == "pending_review"
    assert current["decision"] == "reject"
    previous, = current["history"]
    assert previous["submission"] == first_review["submission"]
    assert previous["human_decision"] == failed["human_decision"]
    assert previous["human_feedback"]["feedback_id"] == feedback_id
    detail = workbench.workbench_order(ORDER_CODE)
    assert detail["entry"]["review_state"] == "awaiting_review"
    assert detail["entry"]["review_version"] == current["version"]
    assert detail["index"]["judgment"]["key_reason"] == REVISED_REASON
    assert detail["entry"]["data_impact_decisions"] == ["partial_exclude"]

    # Learning can arrive after the next judgment moved its original feedback into history.
    cases = TaskCaseStorage(TASK_ID)
    old_memory = "# 任务记忆\n\n先核对原始取证快照。"
    new_memory = old_memory + "\n核实小时处置的质控边界来源。"
    cases.write_memory(old_memory, {"version": 1})
    distilled = {"case_brief": "按人工反馈补核剔除区间边界", "findings": ["核对质控记录"]}
    distill.side_effect = None
    distill.return_value = (distilled, new_memory)
    task = scheduled_service.get_task(TASK_ID)
    await task_review_learning.consume_feedback(review_id, task, feedback_id=feedback_id)
    await task_review_learning.consume_feedback(review_id, task, feedback_id=feedback_id)

    distill.assert_awaited_once()
    _, memory_arg, review_arg = distill.await_args.args
    assert memory_arg == old_memory
    assert review_arg["event_id"] == FIRST_EVENT
    assert review_arg["human_feedback"]["comment"] == FAIL_REASON
    case, = cases.read_cases()
    assert case["feedback_id"] == feedback_id
    assert case["trigger"] == {"type": "human_feedback", "event_id": FIRST_EVENT}
    assert case["human_feedback"]["ai"]["key_reason"] == FIRST_REASON
    assert case["human_feedback"]["comment"] == FAIL_REASON
    assert case["distilled"] == distilled
    assert cases.read_memory() == new_memory
    assert cases.read_meta()["version"] == 2
    assert cases.read_meta()["last_human_feedback_id"] == feedback_id
    learned = task_review.load_review(review_id)
    assert learned["version"] == current["version"]
    assert learned["history"][0]["human_feedback"]["status"] == "completed"


def _legacy_submission():
    return {
        "subject_id": ORDER_CODE, "event_id": "legacy-event", "category": "工单审核",
        "title": "历史故障工单", "summary": FIRST_REASON, "decision": "needs_evidence", "comment": FIRST_REASON,
        "checks": [{"name": "数据核验", "status": "uncertain", "basis": FIRST_REASON}],
        "review_basis": [SOP],
    }


async def test_generic_submit_blocks_work_orders_but_preserves_other_reviews(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    tool = SubmitTaskReviewTool()
    context = SimpleNamespace(session_id="chat-test")
    blocked = await tool.execute(context=context, **_legacy_submission())
    assert blocked["success"] is False
    assert "故障工单审核工作台" in blocked["summary"]
    assert task_review.list_reviews(pending_only=False) == []

    diagnosis = {
        **_legacy_submission(), "subject_id": "diagnosis-1", "event_id": "alarm-1",
        "category": "故障诊断", "title": "站点监测异常核验",
        "summary": "待核对仪器日志", "comment": "需要现场核验", "review_basis": [],
    }
    accepted = await tool.execute(context=context, **diagnosis)
    assert accepted["success"] is True, accepted
    saved = task_review.load_review(accepted["data"]["review_id"])
    assert saved["category"] == "故障诊断"
    assert saved["subject_id"] == diagnosis["subject_id"]


async def test_legacy_review_without_claim_reruns_from_workbench_snapshot(
    scheduled_service, distill, monkeypatch,
):
    ingest_event_evidence(_evidence_pack(event_id="legacy-event"))
    legacy = task_review.submit_review(_legacy_submission(), {
        "task_id": "ops_conversational_review", "execution_id": "chat-legacy-000000000001",
    })
    assert scheduled_service.claim_storage.get(TASK_ID, legacy["event_id"]) is None
    assert workbench.workbench_order(ORDER_CODE)["entry"]["review_id"] == legacy["review_id"]
    queued = await _feedback(legacy, "fail", FAIL_REASON)
    assert queued["review_state"] == "rerun_queued"

    # Older conversational records are learned under the new scheduled task's own memory.
    distill.side_effect = None
    distill.return_value = ({"case_brief": "历史工单回顾", "findings": []}, "# 历史工单经验")
    stats = await worker.consume_pending_feedback(service=scheduled_service)
    assert stats["dispatched"] == 1
    monkeypatch.setattr(
        "app.scheduled_tasks.storage.TaskStorage", lambda: SimpleNamespace(get=scheduled_service.get_task),
    )
    await task_review_learning.consume_pending_feedback()
    distill.assert_awaited_once()
    assert distill.await_args.args[0].task_id == TASK_ID
    saved = task_review.load_review(legacy["review_id"])
    claim = scheduled_service.claim_storage.get(TASK_ID, saved["human_decision"]["rerun_event_id"])
    rerun = TaskEvent.model_validate(claim.event_snapshot)
    # The legacy hook may create a new workbench index with its judgment linked.
    workbench_entry = orders.get_order(ORDER_CODE)["entry"]
    assert rerun.payload["evidence_pack_path"] == workbench_entry["index_path"]
    source = resolve_agent_path(rerun.payload["evidence_sources"]["work_order"])
    assert source == resolve_agent_path(workbench_entry["index_path"]).parent / "sources" / "work_order.json"
    assert json.loads(source.read_text(encoding="utf-8"))["data"]["wo"]["workingOrderCode"] == ORDER_CODE

    context = _running_context(scheduled_service, rerun, "exec-legacy-rerun")
    result = await SubmitFaultWorkOrderReviewTool().execute(context=context, **_judgment(revised=True))
    assert result["success"] is True, result
    assert result["data"]["review_id"] == legacy["review_id"]
    latest = task_review.load_review(legacy["review_id"])
    assert latest["history"][-1]["human_decision"]["comment"] == FAIL_REASON
    assert latest["history"][-1]["human_feedback"]["status"] == "completed"
    assert TaskCaseStorage(TASK_ID).read_memory() == "# 历史工单经验"


def test_workbench_list_keeps_one_current_row_for_recollected_order(first_review):
    ingest_event_evidence(_evidence_pack(event_id="jsworev_recollected"))
    ingest_event_evidence(_evidence_pack(code=OTHER_CODE, event_id="jsworev_other"))

    listed = workbench.list_workbench_orders(limit=10, offset=0)
    assert listed["total"] == 2
    assert sorted(row["working_order_code"] for row in listed["orders"]) == [ORDER_CODE, OTHER_CODE]
    pending = workbench.list_workbench_orders(limit=1, offset=0, status="待人工反馈")
    assert pending["total"] == 1
    row, = pending["orders"]
    assert row["working_order_code"] == ORDER_CODE
    assert row["review_id"] == first_review["review_id"]
    assert row == workbench.workbench_order(ORDER_CODE)["entry"]


def test_feedback_route_requires_admin_and_blocks_legacy_decision(first_review, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import jiangsu_work_order_review_routes, task_review_routes
    from app.auth.dependencies import require_current_user
    from app.auth.models import CurrentUser

    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    app = FastAPI()
    app.include_router(jiangsu_work_order_review_routes.router)
    app.include_router(task_review_routes.router)
    review_id = first_review["review_id"]
    version = first_review["version"]
    detail_path = f"/api/jiangsu/work-order-reviews/{ORDER_CODE}"
    feedback_path = f"{detail_path}/feedback"
    request = {"review_id": review_id, "version": version, "verdict": "pass"}
    user = CurrentUser(id=ACTOR["user_id"], username=ACTOR["username"], display_name="测试审核员")

    with TestClient(app) as client:
        assert client.get(detail_path).status_code == 401
        assert client.post(feedback_path, json=request).status_code == 401
        app.dependency_overrides[require_current_user] = lambda: user
        assert client.get(detail_path).status_code == 200
        assert client.post(feedback_path, json=request).status_code == 403
        assert task_review.load_review(review_id) == first_review

        admin = user.model_copy(update={"is_admin": True})
        app.dependency_overrides[require_current_user] = lambda: admin
        legacy = client.post(f"/api/task-reviews/{review_id}/decision", json={
            "action": "confirm", "version": version, "data_impact": [],
        })
        assert legacy.status_code == 409
        assert task_review.load_review(review_id) == first_review

        accepted = client.post(feedback_path, json=request)
        assert accepted.status_code == 200
        assert accepted.json()["entry"]["status"] == "已通过"
        assert task_review.load_review(review_id)["human_decision"]["actor"] == ACTOR

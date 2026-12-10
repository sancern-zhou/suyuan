"""Dispatch workbench corrections as event-task reruns from their durable review records."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime

import structlog

from app.scheduled_tasks.models.event import TaskEvent
from app.services import jiangsu_work_order_review as orders, task_review
from app.services.jiangsu_work_order_review_workbench import (
    EVENT_TYPE, FEEDBACK_SCOPE, SUBMIT_TOOL, TASK_ID, current_review, previous_result, work_order_lock,
)
from app.utils.path_config import format_agent_path, get_data_registry

logger = structlog.get_logger(__name__)
POLL_SCHEDULE = os.getenv("JIANGSU_FAULT_WORK_ORDER_REVIEW_FEEDBACK_CRON", "* * * * *")
MAX_ENTRIES_PER_RUN = int(os.getenv("JIANGSU_FAULT_WORK_ORDER_REVIEW_FEEDBACK_MAX_PER_RUN", "5"))


def _is_rerun(record: dict) -> bool:
    human = record.get("human_decision") or {}
    return (record.get("status") == "rejected" and human.get("scope") == FEEDBACK_SCOPE
            and bool(human.get("rerun_event_id")) and not human.get("rerun_error"))


async def _db_rerun_candidates() -> list[dict]:
    from sqlalchemy import select

    from app.db.models.jiangsu_task_review_db import TaskReviewDB
    from app.db.sync_bridge import bridge_session

    async with bridge_session() as session:
        statement = select(TaskReviewDB.review_id, TaskReviewDB.subject_id, TaskReviewDB.human_decision).where(
            TaskReviewDB.status == "rejected",
            TaskReviewDB.human_decision["scope"].astext == FEEDBACK_SCOPE,
            TaskReviewDB.human_decision["rerun_event_id"].astext.is_not(None),
            TaskReviewDB.human_decision["rerun_error"].astext.is_(None),
        ).order_by(TaskReviewDB.updated_at.asc())
        return [dict(row) for row in (await session.execute(statement)).mappings()]


def _rerun_candidates() -> list[dict]:
    if task_review._use_db():
        from app.db.sync_bridge import run_db

        return run_db(_db_rerun_candidates())
    return [record for record in reversed(task_review.list_reviews(pending_only=False, category="工单审核"))
            if _is_rerun(record)]


def _build_event(candidate: dict) -> TaskEvent | None:
    review_id, code = candidate["review_id"], candidate["subject_id"]
    expected_event_id = candidate["human_decision"]["rerun_event_id"]
    with work_order_lock(code), task_review.review_lock(review_id):
        record = current_review(orders.get_order_entry(code))
        if not record or record.get("review_id") != review_id or not _is_rerun(record):
            return None
        human = record["human_decision"]
        if human["rerun_event_id"] != expected_event_id:
            return None
        evidence = human["evidence"]
        case = record["human_feedback"]
        feedback_path = get_data_registry() / "work_order_review_events" / "feedback" / f"{expected_event_id}.json"
        from app.services.jiangsu_smart_event_store import atomic_json

        if not feedback_path.is_file():
            atomic_json(feedback_path, {
                "work_order_code": code, "review_id": review_id, "review_version": human["version"],
                "previous_submission": case.get("ai") or previous_result(record),
                "human_feedback": {"verdict": "fail", "reason": human["comment"]},
            })
        return TaskEvent(
            event_id=expected_event_id, event_type=EVENT_TYPE,
            occurred_at=datetime.fromisoformat(human["occurred_at"]),
            attributes={"work_order_code": code, "sop_id": evidence["sop_id"]},
            payload={
                **evidence, "review_submit_tool": SUBMIT_TOOL,
                "continuity_context": {
                    "reason": "review_reject", "review_id": review_id, "review_version": record["version"],
                    "feedback_id": case["feedback_id"], "feedback_path": format_agent_path(feedback_path),
                },
            },
        )


def _record_dispatch_failure(candidate: dict, message: str) -> None:
    review_id, code = candidate["review_id"], candidate["subject_id"]
    with work_order_lock(code), task_review.review_lock(review_id):
        record = task_review.load_review(review_id)
        if record and _is_rerun(record):
            human = record["human_decision"]
            if human["rerun_event_id"] == candidate["human_decision"]["rerun_event_id"]:
                human["rerun_error"] = message
                task_review.save_review(record)


async def consume_pending_feedback(*, limit: int = MAX_ENTRIES_PER_RUN, service=None) -> dict[str, int]:
    from app.scheduled_tasks import get_scheduled_task_service

    service = service or get_scheduled_task_service()
    stats = {"dispatched": 0, "failed": 0}
    task = await asyncio.to_thread(service.get_task, TASK_ID)
    if task is None:
        return stats
    candidates = await asyncio.to_thread(_rerun_candidates)
    attempted = 0
    for candidate in candidates:
        event_id = candidate["human_decision"]["rerun_event_id"]
        claim = await asyncio.to_thread(service.claim_storage.get, TASK_ID, event_id)
        if claim:
            if claim.status in {"failed", "succeeded"}:
                message = ("增量研判结束，但未保存新版审核结果。" if claim.status == "succeeded"
                           else "增量研判执行失败，已保留上一版结果和反馈。")
                await asyncio.to_thread(_record_dispatch_failure, candidate, message)
            continue
        if attempted >= limit:
            break
        attempted += 1
        try:
            event = await asyncio.to_thread(_build_event, candidate)
            if event is None:
                continue
            dispatch = await service.publish_event(event, target_task_id=TASK_ID)
            if TASK_ID in dispatch.accepted_task_ids:
                stats["dispatched"] += 1
            elif TASK_ID not in dispatch.duplicate_task_ids:
                await asyncio.to_thread(_record_dispatch_failure, candidate, "故障工单研判任务未接收此次反馈。")
                stats["failed"] += 1
        except Exception as exc:
            # A transient storage/dispatch failure leaves the intent in place for the next worker tick.
            logger.warning("work_order_review_feedback_dispatch_failed", event_id=event_id, error=str(exc))
            stats["failed"] += 1

    return stats

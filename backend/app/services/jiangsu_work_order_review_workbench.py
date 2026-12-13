"""Current result, feedback and evidence references for the Jiangsu workbench."""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path

import fcntl

from app.scheduled_tasks.models.event import TaskEvent
from app.services import jiangsu_work_order_review as orders, task_review
from app.utils.path_config import format_agent_path, get_data_registry, is_path_within, resolve_agent_path

TASK_ID = "jiangsu_fault_work_order_review"
EVENT_TYPE = "jiangsu.fault_work_order.review_requested"
SUBMIT_TOOL = "jiangsu_submit_fault_work_order_review"
FEEDBACK_SCOPE = "work_order_workbench"
SOP_IDS = {"SOP-01", "SOP-02", "SOP-03"}
TIMELINE_TITLE = "事件脉络"
SUBMISSION_CHECK_NAME = "工单研判提交"
PENDING_REVIEW = {"pending_review", "in_disposal"}
_compact_submission_subject: ContextVar[str | None] = ContextVar("jiangsu_compact_review_subject", default=None)
STATUS_TEXT = {
    "awaiting_judgment": "待研判",
    "awaiting_review": "待人工反馈",
    "passed": "已通过",
    "rerun_queued": "待增量研判",
    "rerun_running": "增量研判中",
    "rerun_failed": "增量研判失败",
    "legacy_rejected": "已退回",
}


class ReviewConflict(ValueError):
    """The workbench no longer shows the result version sent by the client."""


def review_id_for(code: str, task_id: str = TASK_ID) -> str:
    identity = json.dumps([task_id, code], ensure_ascii=False).encode()
    return "review_" + hashlib.sha256(identity).hexdigest()[:32]


def is_fault_work_order_record(record: dict) -> bool:
    code = str(record.get("subject_id") or "")
    return record.get("task_id") == TASK_ID or (
        record.get("category") == "工单审核" and (code.startswith("FA") or orders.has_order(code))
    )


@contextmanager
def work_order_lock(code: str):
    folder = get_data_registry() / "jiangsu_work_order_reviews" / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / (hashlib.sha256(code.encode()).hexdigest() + ".lock")).open("a") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def is_compact_submission(record: dict) -> bool:
    """True only during a trusted submission by the fault-work-order tool."""
    return _compact_submission_subject.get() == record.get("subject_id") and bool(record.get("subject_id"))


def persist_workbench_review(submission: dict, source: dict) -> dict:
    code = submission["subject_id"]
    token = _compact_submission_subject.set(code)
    try:
        record = task_review.submit_review(submission, source)
    finally:
        _compact_submission_subject.reset(token)
    orders.link_review(code, record)
    return record


def _candidate_ids(entry: dict, *, code: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(rid for rid in (entry.get("review_id"), review_id_for(code)) if rid))


def current_review(entry: dict, *, records: dict | None = None) -> dict | None:
    code = entry["working_order_code"]
    ids = _candidate_ids(entry, code=code)
    if records is None:
        records = task_review.load_reviews(ids)
    for rid in ids:
        record = records.get(rid)
        if record and record.get("subject_id") == code and record.get("category") == "工单审核":
            return record
    return None


def _claim(event_id: str):
    from app.scheduled_tasks.storage.event_claim_storage import EventClaimStorage

    return EventClaimStorage().get(TASK_ID, event_id)


def feedback_rerun_active(record: dict) -> bool:
    human = record.get("human_decision") or {}
    if human.get("scope") != FEEDBACK_SCOPE or record.get("status") != "rejected":
        return False
    state, _ = _result_state(record, human)
    return state in {"rerun_queued", "rerun_running"}


def has_workbench_review_in_progress(code: str) -> bool:
    try:
        entry = orders.get_order_entry(code)
    except KeyError:
        return False
    record = current_review(entry)
    return bool(record and (record.get("status") in PENDING_REVIEW or feedback_rerun_active(record)))


def _result_state(record: dict, feedback: dict) -> tuple[str, str | None]:
    status = record.get("status")
    if status in PENDING_REVIEW:
        return "awaiting_review", None
    if status == "archived":
        return "passed", None
    event_id = feedback.get("rerun_event_id")
    if status != "rejected" or not event_id:
        return "legacy_rejected", None
    if feedback.get("rerun_error"):
        return "rerun_failed", feedback["rerun_error"]
    claim = _claim(event_id)
    if claim is None or claim.status == "claimed":
        return "rerun_queued", None
    if claim.status == "running":
        return "rerun_running", None
    if claim.status == "succeeded":
        return "rerun_failed", "增量研判结束，但未保存新版审核结果。"
    return "rerun_failed", "增量研判执行失败，已保留上一版结果和反馈。"


def project_entry(entry: dict, record: dict | None, *, judgment: dict | None = None) -> dict:
    feedback = (record or {}).get("human_decision") or {}
    if feedback.get("scope") != FEEDBACK_SCOPE:
        feedback = {}
    if record:
        state, error = _result_state(record, feedback)
        decision = record.get("decision")
    else:
        state = {"已归档": "passed"}.get(entry.get("status"), "awaiting_judgment")
        error = None
        decision = entry.get("decision")
    impacts = (record or judgment or {}).get("data_impact") or []
    result = {key: entry.get(key) for key in (
        "working_order_code", "title", "site_name", "site_id", "pollutant",
        "window_start", "window_end", "collected_at", "updated_at",
    )}
    return {
        **result,
        "updated_at": (record or {}).get("updated_at") or result["updated_at"],
        "status": STATUS_TEXT[state],
        "decision": decision,
        "review_id": (record or {}).get("review_id"),
        "review_version": (record or {}).get("version"),
        "review_state": state,
        "data_impact_decisions": sorted({item["decision"] for item in impacts if item.get("decision")}),
        "feedback_verdict": feedback.get("verdict"),
        "feedback_reason": feedback.get("comment"),
        "rerun_error": error,
        "attention": {"kind": "blocked", "reason": "rerun_failed",
                      "summary": "重研未成功，请核查执行记录"} if state == "rerun_failed" else None,
    }


def list_workbench_orders(*, limit: int, offset: int, status=None, keyword=None, start_date=None, end_date=None) -> dict:
    raw = orders.list_orders(limit=None, offset=0, keyword=keyword, start_date=start_date, end_date=end_date)
    entries = raw["orders"]
    # The workbench requests pages without a status filter. Load only their review rows.
    page = entries if status else entries[offset:offset + limit]
    ids = {rid for row in page for rid in _candidate_ids(row, code=row["working_order_code"])}
    records = task_review.load_reviews(ids, columns=(
        "review_id", "subject_id", "category", "decision", "status", "version",
        "updated_at", "data_impact", "human_decision",
    ))
    projected = [project_entry(row, current_review(row, records=records)) for row in page]
    if status:
        projected = [row for row in projected if row["status"] == status]
        total = len(projected)
        projected = projected[offset:offset + limit]
    else:
        total = raw["total"]
    return {"orders": projected, "total": total, "statuses": list(STATUS_TEXT.values())}


def workbench_order(code: str) -> dict:
    doc = orders.get_order(code)
    entry, index = doc["entry"], doc["index"]
    record = current_review(entry)
    judgment = index.get("judgment") or {}
    if record:
        judgment = {
            key: record.get(key) for key in (
                "review_id", "version", "decision", "comment", "data_impact", "checks",
                "sections", "review_basis", "title", "summary",
            )
        }
        judgment["judged_at"] = record.get("updated_at")
        # A recent version may have been saved even if the legacy package projection failed.
        if (index.get("judgment") or {}).get("review_id") != record["review_id"] or (
            (index.get("judgment") or {}).get("version") != record["version"]
        ):
            index["mark_areas"] = orders._mark_areas_from_data_impact(record.get("data_impact"))
        if (record.get("checks") or [{}])[0].get("name") == SUBMISSION_CHECK_NAME:
            judgment["key_reason"] = record.get("comment")
        index["judgment"] = judgment
    public_entry = project_entry(entry, record, judgment=judgment)
    index["status"] = public_entry["status"]
    decision = (record or {}).get("human_decision") or {}
    return {
        "entry": public_entry,
        "index": index,
        # Existing archives can still have a separately approved interval layer.
        "human_decision": decision if decision.get("action") == "confirm" else None,
    }


def _evidence_json(path_value: str, root: Path, allowed_names: set[str]) -> tuple[Path, dict]:
    if not path_value:
        raise ValueError("缺少审核证据路径")
    path = resolve_agent_path(path_value)
    if path.name not in allowed_names or not is_path_within(path, [root]) or not path.is_file():
        raise ValueError("审核证据文件不存在或与当前审核范围不符")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("审核证据不是有效对象")
    return path, value


def load_event_evidence(event: TaskEvent) -> tuple[Path, dict]:
    code = event.attributes.get("work_order_code")
    sop = event.attributes.get("sop_id")
    payload = event.payload
    if (event.event_type != EVENT_TYPE or not code or code != payload.get("work_order_code")
            or sop not in SOP_IDS or sop != payload.get("sop_id")):
        raise ValueError("执行事件的工单号或 SOP 无法核对")
    registry = get_data_registry()
    if (payload.get("continuity_context") or {}).get("reason") == "review_reject" and payload.get("evidence_sources") is not None:
        root = registry / "jiangsu_work_order_reviews"
        path, index = _evidence_json(payload.get("evidence_pack_path"), root, {"index.json"})
        if index.get("working_order_code") != code:
            raise ValueError("历史证据索引的工单号与本轮不同")
        work_path = path.parent / "sources" / "work_order.json"
        _, source = _evidence_json(str(work_path), root, {"work_order.json"})
        return path, {"station": index.get("station"), "detail": source.get("data") or {}, "title": index.get("title")}
    path, pack = _evidence_json(payload.get("evidence_pack_path"), registry / "work_order_review_events", {"review_evidence_pack.json"})
    if (pack.get("work_order_code") != code or pack.get("sop_id") != sop
            or pack.get("event_id") != payload.get("source_event_id", event.event_id)):
        raise ValueError("取证快照与本轮绑定的工单、SOP 或原事件不符")
    work = pack.get("work_order") or {}
    detail_rows = (work.get("detail") or {}).get("data") or []
    detail = detail_rows[0] if detail_rows and isinstance(detail_rows[0], dict) else {}
    return path, {
        "station": pack.get("station"), "device": pack.get("device"),
        "detail": {**detail, "order": work.get("list_item") or {}}, "title": pack.get("summary"),
    }


def _workbench_evidence(entry: dict, record: dict, code: str) -> dict:
    from app.fetchers.jiangsu_fault_work_order_review_event import _review_route

    root = get_data_registry() / "jiangsu_work_order_reviews"
    path, index = _evidence_json(entry.get("index_path"), root, {"index.json"})
    if index.get("working_order_code") != code:
        raise ValueError("当前证据不属于该工单")
    source_paths = {
        source.stem: format_agent_path(source) for source in sorted((path.parent / "sources").glob("*.json"))
    }
    _, raw = _evidence_json(str(path.parent / "sources" / "work_order.json"), root, {"work_order.json"})
    detail = raw.get("data") or {}
    sop = next((sid for sid in record.get("review_basis") or [] if sid in SOP_IDS), None)
    if sop is None:
        sop = next((field.get("value") for section in record.get("sections") or []
                    for field in section.get("fields") or []
                    if field.get("key") == "sop_id" and field.get("value") in SOP_IDS), None)
    if sop is None:
        sop = (_review_route(detail.get("order") or detail.get("wo") or {}, detail) or {}).get("sop_id")
    if sop not in SOP_IDS:
        raise ValueError("缺少可核验的 SOP，无法基于历史证据生成复研任务")
    return {"work_order_code": code, "sop_id": sop, "evidence_pack_path": format_agent_path(path),
            "evidence_sources": source_paths, "station": index.get("station") or {}}


def _rerun_evidence(entry: dict, record: dict, code: str) -> dict:
    claim = _claim(record["event_id"]) if record.get("event_id") else None
    if claim:
        original = TaskEvent.model_validate(claim.event_snapshot)
        load_event_evidence(original)
        if original.attributes.get("work_order_code") != code:
            raise ValueError("原执行事件与当前工单不符")
        payload = original.payload
        keys = ("work_order_code", "sop_id", "evidence_pack_path", "evidence_sources", "station")
        result = {key: payload[key] for key in keys if key in payload}
        if "evidence_sources" not in result:
            result["source_event_id"] = payload.get("source_event_id", original.event_id)
        return result
    return _workbench_evidence(entry, record, code)


def previous_result(record: dict) -> dict:
    return {
        "decision": record.get("decision"),
        "key_reason": record.get("comment") or record.get("summary"),
        "timeline": [field for section in record.get("sections") or []
                     for field in section.get("fields") or [] if str(field.get("key") or "").startswith("event_")],
        "data_impact": record.get("data_impact") or [],
    }


def _check_feedback_repeat(record: dict, version: int, verdict: str, reason: str) -> bool:
    for candidate in (record, *(record.get("history") or [])):
        decision = candidate.get("human_decision") or {}
        if decision.get("scope") == FEEDBACK_SCOPE and decision.get("version") == version:
            if (decision.get("verdict"), decision.get("comment")) == (verdict, reason):
                return True
            raise ReviewConflict("该版本已收到反馈，请刷新后查看")
    return False


def submit_feedback(code: str, *, review_id: str, version: int, verdict: str, reason: str, actor: dict) -> dict:
    reason = reason.strip() if verdict == "fail" else ""
    if verdict not in {"pass", "fail"} or (verdict == "fail" and not reason):
        raise ValueError("请选择通过或不通过。不通过时必须填写原因。")
    with work_order_lock(code), task_review.review_lock(review_id):
        entry = orders.get_order_entry(code)
        record = current_review(entry)
        if not record or record["review_id"] != review_id:
            raise ReviewConflict("工单研判结果已更新，请刷新后反馈")
        if _check_feedback_repeat(record, version, verdict, reason):
            return project_entry(entry, record)
        if record["version"] != version or record.get("status") not in PENDING_REVIEW:
            raise ReviewConflict("工单研判结果已更新，请刷新后反馈")

        now = datetime.now().astimezone().isoformat()
        feedback_id = f"human_{review_id}_{version + 1}"
        human = {
            "action": "feedback_pass" if verdict == "pass" else "feedback_fail",
            "scope": FEEDBACK_SCOPE, "version": version, "verdict": verdict,
            "decision": record.get("decision") if verdict == "pass" else "当前AI研判不通过，需增量复核",
            "comment": reason, "actor": actor, "occurred_at": now,
        }
        if verdict == "fail":
            human["rerun_event_id"] = "jsworev_feedback_" + hashlib.sha256(feedback_id.encode()).hexdigest()[:24]
            try:
                human["evidence"] = _rerun_evidence(entry, record, code)
            except (KeyError, OSError, ValueError) as exc:
                # Preserve a valid human correction even when the original evidence cannot be replayed.
                human["rerun_error"] = str(exc)
        record.update(
            status="archived" if verdict == "pass" else "rejected", version=version + 1,
            updated_at=now, human_decision=human,
            human_feedback={
                "feedback_id": feedback_id, "task_id": TASK_ID, "review_id": review_id,
                "event_id": record.get("event_id"), "subject_id": code, "occurred_at": now,
                "actor": actor, "comment": reason, "ai": previous_result(record),
                "human": {key: human[key] for key in ("scope", "verdict", "decision", "comment")},
                "status": "pending", "attempts": 0,
            },
        )
        record.setdefault("operations", []).append({key: value for key, value in human.items() if key != "evidence"})
        # A single durable update supplies both the worker's rerun intent and task learning.
        # Feedback on a judgment has no platform workflow action.
        task_review.save_review(record)
        return project_entry(entry, record)

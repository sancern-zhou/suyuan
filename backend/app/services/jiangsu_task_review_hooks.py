"""江苏审核提交的证据同步和一致性校验，以及智能事件人工退回重跑。"""
import structlog

from app.services.jiangsu_work_order_review_workbench import is_compact_submission, is_fault_work_order_record
from app.services.task_review_hooks import (
    register_decision_listener,
    register_decision_validator,
    register_submission_validator,
)

logger = structlog.get_logger()


def is_work_order_review(record: dict) -> bool:
    return is_fault_work_order_record(record)


def _sync_evidence_listener(record, decision, actor, session_id=None) -> None:
    """把工单审核的 AI 提交/人工决策同步到证据包；失败不阻断审核主流程。"""
    if not is_work_order_review(record):
        return
    if decision is None and is_compact_submission(record):
        # Compact submissions already link their review directly. Do not duplicate the evidence files.
        return
    from app.services.jiangsu_work_order_review import sync_review_record

    try:
        sync_review_record(record, decision)
    except KeyError:
        # 尚未采集证据包的工单审核（例如未走 jiangsu_fetch_review_evidence）跳过同步。
        logger.debug("work_order_review_package_missing", subject_id=record.get("subject_id"))
    except Exception as exc:
        logger.warning("work_order_review_sync_failed", error=str(exc),
                       subject_id=record.get("subject_id"))


def _removal_declaration_validator(submission) -> None:
    """工单审核结论语义：通过的前提是剔除申报一致；申报无剔除而建议剔除时拒绝 approve。"""
    if not is_work_order_review(submission):
        return
    if is_compact_submission(submission):
        # The compact tool has already validated against this run's pinned evidence.
        return
    from app.services.jiangsu_work_order_review import validate_removal_declaration_consistency

    validate_removal_declaration_consistency(submission)


def _smart_event_compact_validator(submission) -> None:
    """智能事件研判只接受紧凑提交工具生成的结果。

    建议等级、AI 建议与详情区块由系统推导，通用 ``submit_task_review`` 拼不出这套结构，
    在提交入口直接拒绝并指回专用工具。
    """
    if submission.get("category") != "智能事件":
        return
    from app.tools.jiangsu.submit_smart_event_judgment import is_smart_event_compact_submission

    if not is_smart_event_compact_submission(submission):
        raise ValueError(
            "智能事件研判不能用 submit_task_review 提交：请调用 jiangsu_submit_smart_event_judgment，"
            "只填事件类型、数据影响、合规解释、结论、复核建议、事件脉络与核验记录，建议等级由系统推导。")


def _reject_rerun_listener(record, decision, actor, session_id=None) -> None:
    """智能事件人工退回后自动触发以审核意见为基准的增量 AI 研判（尽力而为）。"""
    if not decision or decision.get("action") != "reject":
        return
    from app.services.jiangsu_smart_event import queue_review_reject_rerun

    try:
        queue_review_reject_rerun(record, decision, actor)
    except Exception as exc:
        logger.warning("smart_event_review_reject_rerun_hook_failed", error=str(exc))


def _check_event_closure(record, decision):
    from app.services.jiangsu_smart_event import JiangsuSmartEventService, SMART_EVENT_TASK_ID
    from app.services.jiangsu_smart_event_closure import closure_blocker

    if record.get("task_id") != SMART_EVENT_TASK_ID or decision.get("action") != "confirm":
        return
    event_id = record.get("subject_id")
    service = JiangsuSmartEventService()
    store = service._load_store(event_ids={event_id})
    event = service._stored_event(store, event_id)
    if not event or event.get("review_id") != record.get("review_id"):
        raise ValueError("事件或研判版本已更新，请刷新后再归档")
    reason = closure_blocker(event)
    if reason:
        raise ValueError(f"{reason}，暂不可归档")
    if any(card.get("event_id") == event_id and card.get("task_type") == "ai_judgment"
           and card.get("status") in {"待执行", "待调度", "执行中"} for card in store.get("tasks", [])):
        raise ValueError("研判尚未完成，暂不可归档")


def register_task_review_hooks() -> None:
    """把江苏审核生命周期钩子注册进共享注册表（幂等）。"""
    register_submission_validator(_removal_declaration_validator)
    register_submission_validator(_smart_event_compact_validator)
    register_decision_validator(_check_event_closure)
    register_decision_listener(_sync_evidence_listener)
    register_decision_listener(_reject_rerun_listener)

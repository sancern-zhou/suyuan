"""Workbench projection for the Jiangsu smart-event review workbench.

The workbench queue lists events that already carry an AI judgment next to
their current task review (status / version / decision), mirroring what
``jiangsu_work_order_review_workbench`` does for fault work orders.  Stages
are derived from existing facts only: the review record plus the event's
incremental judgment cards.

数据库模式在 SQL 里重算同一套口径（``jiangsu_smart_event_db``.
``query_workbench_events_async``），文件模式在这里逐行计算；改这里的判定
时两处要一起改。
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any

from app.tools.jiangsu.alarm_order_types import platform_order_type_label, resolve_platform_order_type

# 研判任务卡的非终态：事件反馈、审核退回或新线索触发的增量研判正在排队或执行
ACTIVE_CARD_STATUSES = ("待执行", "待调度", "执行中")
REVIEW_STATES = ("awaiting_review", "rerunning", "rejected", "rerun_failed", "archived")
# 与工作台骨架的队列阶段词表同一口径（frontend workbenchCore.WORKBENCH_STAGES），数组顺序即置顶顺序
STAGE_ORDER = ("review", "blocked", "working", "queued", "done")
ALL_STAGES = "all"
# 用户口径只有三个阶段：待我处理（等人工派单/反馈/归档）、待研判（AI 还没出结论，含增量研判排队、
# 进行中、人工已退回待重判与研判失败）、已完成（已归档）。研判排队/研判中/失败是内部状态，
# 不作为阶段暴露给用户，行上的事件状态列仍显示具体状态
STAGE_BY_STATE = {
    "awaiting_review": "review",
    "rerunning": "working",
    "rejected": "working",
    "rerun_failed": "working",
    "archived": "done",
}
# 与 JiangsuSmartEventService.dispatch_order / _record_feedback / task_review.decide_review 的准入状态同一口径
DISPATCH_STATUSES = frozenset({"待复核", "已反馈"})
FEEDBACK_STATUSES = frozenset({"待复核", "待反馈", "已反馈"})
ARCHIVE_REVIEW_STATUSES = frozenset({"pending_review", "in_disposal"})
# 工作台详情随事件返回的审核记录字段（history 逐版带全量提交，不进详情）
WORKBENCH_REVIEW_COLUMNS = (
    "review_id", "subject_id", "category", "title", "summary", "status", "decision", "comment",
    "version", "updated_at", "review_basis", "checks", "data_impact", "sections", "actions",
    "human_decision",
)
# 派单表单的系统默认值：下发方式与指派人员沿用研判中心派单弹窗的默认项
DEFAULT_ISSUED_TYPES = ("App",)
DEFAULT_ASSIGNEE = "运维处置人员"


def states_for_stage(stage: str | None) -> tuple[str, ...] | None:
    """阶段筛选 → 审核状态集合。

    None 表示不限（全部阶段）；空串是工作台的默认视图，只看未结束的事件；
    ``blocked``/``queued`` 没有对应事件（用户口径没有这两个阶段，队列只收已出研判的事件），
    返回空元组。
    """
    stage = str(stage or "")
    if stage == "attention":
        return ("rerun_failed",)
    if stage == ALL_STAGES:
        return None
    if not stage:
        return tuple(state for state in REVIEW_STATES if state != "archived")
    if stage not in STAGE_ORDER:
        raise ValueError(f"unknown_workbench_stage:{stage}")
    return tuple(state for state in REVIEW_STATES if STAGE_BY_STATE[state] == stage)


def day_window(date_from=None, date_to=None) -> tuple[datetime | None, datetime | None]:
    """「完成日期」筛选 → 更新时间的半开区间 [当日 0 点, 次日 0 点)，按服务器本地时区。"""
    def parse(value):
        try:
            return date.fromisoformat(str(value).strip())
        except (ValueError, TypeError):
            raise ValueError(f"invalid_workbench_date:{value}") from None

    low = datetime.combine(parse(date_from), time.min) if date_from else None
    high = datetime.combine(parse(date_to) + timedelta(days=1), time.min) if date_to else None
    return low, high


def effective_event_status(event: dict[str, Any], review: dict[str, Any] | None) -> str:
    """与 JiangsuSmartEventService._with_review_states 同口径的有效事件状态。"""
    status = (review or {}).get("status")
    if event.get("archived") is True or event.get("event_status") == "已归档" or status == "archived":
        return "已归档"
    if status == "in_disposal":
        return "已反馈" if event.get("event_status") == "已反馈" else "待反馈"
    if status == "rejected":
        return "待复核"
    return str(event.get("event_status") or "")


def card_status_of(cards: list[dict[str, Any]] | None) -> str | None:
    """最新一张研判卡的状态摘要：活动卡返回其状态；最新卡失败且重试耗尽时为 failed。

    只看最新一张：早先轮次失败且重试耗尽的卡，不应盖住之后已经排上或完成的新一轮研判。
    """
    cards = [card for card in cards or [] if card.get("task_type") == "ai_judgment"]
    latest = max(cards, key=lambda card: str(card.get("created_at") or "")) if cards else None
    if latest is None:
        return None
    if latest.get("status") in ACTIVE_CARD_STATUSES:
        return latest["status"]
    if latest.get("status") == "执行失败" and latest.get("retry_exhausted"):
        return "failed"
    return None


def review_state_of(event: dict[str, Any], review: dict[str, Any] | None,
                    card_status: str | None = None) -> str:
    if effective_event_status(event, review) == "已归档":
        return "archived"
    if card_status in ACTIVE_CARD_STATUSES:
        return "rerunning"
    if card_status == "failed":
        return "rerun_failed"
    # 退回后没有排上增量卡（正常情况下退回即自动排队）：仍按已退回显示
    if (review or {}).get("status") == "rejected":
        return "rejected"
    return "awaiting_review"


def state_label(state: str, status: str, card_status: str | None = None) -> str:
    if state == "archived":
        return "已归档"
    if state == "rerunning":
        return "增量研判中" if card_status == "执行中" else "待增量研判"
    if state == "rejected":
        return "已退回"
    if state == "rerun_failed":
        return "增量研判失败"
    return status or "待复核"


def dispatch_draft(event: dict[str, Any], review: dict[str, Any] | None = None) -> dict[str, Any]:
    """系统按事件预填的待派发工单，与研判中心派单弹窗的默认值同一口径。

    报警类型按事件线索匹配平台类型枚举，与派单接口 ``dispatch_order`` 的归一
    用同一个函数；队列行与详情页读同一份预填。
    """
    judgment = (event.get("ai_judgment") or {}) if isinstance(event.get("ai_judgment"), dict) else {}
    order_type = resolve_platform_order_type(event)
    return {
        "order_type": order_type,
        "order_type_label": platform_order_type_label(order_type),
        "urgency_type": "Urgent" if event.get("ai_task_priority") == "urgent" else "Middle",
        "issued_types": list(DEFAULT_ISSUED_TYPES),
        "assignee": DEFAULT_ASSIGNEE,
        "title": f"{event.get('site_name') or ''}智能事件处置工单",
        "description": (
            judgment.get("final_response")
            or (review or {}).get("summary")
            or event.get("ai_data_impact")
            or event.get("primary_clue_tag")
            or "请根据事件证据完成现场核查与处置。"
        ),
    }


def workbench_event_fields(event: dict[str, Any], review: dict[str, Any] | None = None) -> dict[str, Any]:
    """工作台详情随事件返回的展示字段：平台工单类型（派单表单展示用）与派单预填。"""
    order_type = str(event.get("platform_order_type") or "").strip() or resolve_platform_order_type(event)
    return {
        "platform_order_type": order_type,
        "platform_order_type_label": platform_order_type_label(order_type),
        "dispatch_draft": dispatch_draft(event, review),
    }


def project_workbench_event(event: dict[str, Any], review: dict[str, Any] | None = None,
                            *, card_status: str | None = None) -> dict[str, Any]:
    status = effective_event_status(event, review)
    state = review_state_of(event, review, card_status)
    review_status = (review or {}).get("status")
    human = (review or {}).get("human_decision") or {}
    updated_at = (review or {}).get("updated_at") or event.get("updated_at")
    # 增量研判进行中不提供事件反馈与归档：上一条反馈还没被消化、当前审核版本即将被替换。
    # 派单不看审核版本，只按派单接口的状态准入（待复核 / 已反馈），研判中照常可派。
    idle = state != "rerunning"
    current = state == "awaiting_review"
    return {
        "event_id": event.get("event_id"),
        "event_name": event.get("event_name") or event.get("initial_event_name") or event.get("event_id"),
        "initial_event_name": event.get("initial_event_name"),
        "site_id": event.get("site_id"),
        "site_name": event.get("site_name"),
        "event_type": event.get("ai_event_type") or event.get("event_type"),
        "ai_suggested_level": event.get("ai_suggested_level"),
        "ai_data_impact": event.get("ai_data_impact"),
        "event_start_time": event.get("event_start_time"),
        "occurred_at": event.get("latest_occurrence_time") or event.get("event_start_time") or "",
        "status": state_label(state, status, card_status),
        "event_status": status,
        "review_state": state,
        "stage": STAGE_BY_STATE[state],
        "attention": {"kind": "blocked", "reason": "retry_exhausted",
                      "summary": "增量研判重试已耗尽"} if state == "rerun_failed" else None,
        "review_id": (review or {}).get("review_id") or event.get("review_id"),
        "review_version": (review or {}).get("version"),
        "review_status": review_status,
        "decision": (review or {}).get("decision"),
        "ai_summary": (review or {}).get("summary"),
        # AI 的复核建议（审核记录的 comment）：归档确认框里带出来，归档前最后看一眼
        "ai_advice": (review or {}).get("comment") or None,
        # 人工意见（确认归档可空、退回必有）
        "human_comment": human.get("comment") or None,
        "dispatch_draft": dispatch_draft(event, review),
        "platform_order_type": event.get("platform_order_type"),
        "platform_order_code": event.get("platform_order_code"),
        "pending_delta": event.get("pending_delta") if isinstance(event.get("pending_delta"), dict) else None,
        "clue_count": event.get("clue_count"),
        "archived": state == "archived",
        "actions": {
            "dispatch": status in DISPATCH_STATUSES,
            "feedback": idle and status in FEEDBACK_STATUSES,
            "archive": current and bool(review) and review_status in ARCHIVE_REVIEW_STATUSES,
        },
        "updated_at": updated_at,
    }


def _time_value(value: Any) -> float:
    if isinstance(value, datetime):
        return value.timestamp()
    text = str(value or "")
    if not text:
        return float("-inf")
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return float("-inf")


def sort_key(row: dict[str, Any]) -> tuple:
    """阶段置顶顺序 → 更新时间倒序 → 事件编号，与工作台骨架的队列排序一致。"""
    stage = STAGE_BY_STATE.get(row.get("review_state"), "review")
    return STAGE_ORDER.index(stage), -_time_value(row.get("updated_at")), str(row.get("event_id") or "")


def matches_workbench_filters(row: dict[str, Any], *, keyword=None, site=None, status=None, event_type=None,
                              event_types=None, level=None, decision=None, data_impact=None,
                              date_from=None, date_to=None) -> bool:
    keyword = str(keyword or "").strip().lower()
    if keyword:
        haystack = " ".join(str(row.get(key) or "") for key in (
            "event_id", "event_name", "initial_event_name", "site_name", "site_id",
        )).lower()
        if keyword not in haystack:
            return False
    if site and (row.get("site_name") or row.get("site_id")) != site:
        return False
    if status and row.get("event_status") != status:
        return False
    types = [str(item).strip() for item in (event_types or []) if str(item).strip()]
    if types and row.get("event_type") not in types:
        return False
    if event_type and row.get("event_type") != event_type:
        return False
    if level and row.get("ai_suggested_level") != level:
        return False
    if decision and row.get("decision") != decision:
        return False
    if data_impact and row.get("ai_data_impact") != data_impact:
        return False
    if date_from or date_to:
        low, high = day_window(date_from, date_to)
        updated = _time_value(row.get("updated_at"))
        # 缺少更新时间的行不受日期窗口排除，保持列表契约稳定
        if updated == float("-inf"):
            return True
        if low is not None and updated < low.timestamp():
            return False
        if high is not None and updated >= high.timestamp():
            return False
    return True

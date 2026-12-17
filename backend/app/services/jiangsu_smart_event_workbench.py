"""Workbench projection for the Jiangsu smart-event review workbench.

The workbench queue lists events that already carry an AI judgment next to
their current task review (status / version / decision), mirroring what
``jiangsu_work_order_review_workbench`` does for fault work orders.  Stages
are derived from existing facts only: the review record plus the event's
incremental judgment cards.

数据库模式（``jiangsu_smart_event_db``.``query_workbench_events_async``）先取
轻量行，再复用这里的同一组函数逐行判定与投影：两种存储共用一套口径。
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, Mapping

from app.tools.jiangsu.alarm_order_types import (
    ALARM_ORDER_TYPE_LABELS,
    LEGACY_ORDER_TYPE_LABELS,
    platform_order_type_label,
    resolve_platform_order_type,
)

# 研判任务卡的非终态：平台工单反馈、审核退回或新线索触发的增量研判正在排队或执行
ACTIVE_CARD_STATUSES = ("待执行", "待调度", "执行中")
REVIEW_STATES = ("awaiting_review", "rerunning", "rejected", "rerun_failed", "archived")
# 与工作台骨架的队列阶段词表同一口径（frontend workbenchCore.WORKBENCH_STAGES），数组顺序即置顶顺序
STAGE_ORDER = ("review", "blocked", "working", "queued", "done")
ALL_STAGES = "all"
# 用户口径只有三个阶段：待我处理（等人工派单/归档）、待研判（AI 还没出结论，含增量研判排队、
# 进行中、人工已退回待重判与研判失败）、已完成（已归档）。研判排队/研判中/失败是内部状态，
# 不作为阶段暴露给用户，行上的事件状态列仍显示具体状态
STAGE_BY_STATE = {
    "awaiting_review": "review",
    "rerunning": "working",
    "rejected": "working",
    "rerun_failed": "working",
    "archived": "done",
}
# 与 JiangsuSmartEventService.dispatch_order / task_review.decide_review 的准入状态同一口径。
# 人工处置只有派单与归档：事件反馈由平台工单完结回流自动写入，不提供人工入口。
DISPATCH_STATUSES = frozenset({"待复核", "已反馈"})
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
# 待派发工单草稿可修改字段；工单提交仍由人工在队列「派单」确认。
DISPATCH_DRAFT_FIELDS = ("order_type", "urgency_type", "issued_types", "assignee", "title", "description")
DISPATCH_DRAFT_LIMITS = {"assignee": 120, "title": 240, "description": 120}
# 系统预填工单内容要完整覆盖三段叙事（告警 300 + 成因 400 + 影响 300 字）
WORK_ORDER_CONTENT_LIMIT = 1200
URGENCY_TYPE_LABELS = {"Normal": "一般", "Middle": "中等", "Urgent": "紧急"}
ISSUED_TYPE_LABELS = {"App": "App 推送", "SMS": "短信", "Mail": "邮件"}
# 与前端 jiangsuSmartEventTimeline.js 的 OPERATION_ACTION_LABELS 保持同口径（含平台反馈特例）
FLOW_ACTION_LABELS = {
    "dispatch_order": "派单处置",
    "platform_dispatch": "平台工单创建",
    "platform_order_sync": "平台工单流转",
    "event_feedback": "事件反馈",
    "archive_event": "事件归档",
    "confirm_ai_judgment": "人工确认研判",
    "save_ai_judgment_draft": "保存确认草稿",
}
HUMAN_DECISION_LABELS = {"confirm": "确认归档", "reject": "退回重研"}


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


def _normalise_order_type(value: Any) -> str:
    text = str(value or "").strip()
    if text in ALARM_ORDER_TYPE_LABELS:
        return text
    if text in LEGACY_ORDER_TYPE_LABELS:
        return LEGACY_ORDER_TYPE_LABELS[text]
    for code, label in ALARM_ORDER_TYPE_LABELS.items():
        if text == label:
            return code
    choices = "、".join(f"{code}（{label}）" for code, label in ALARM_ORDER_TYPE_LABELS.items())
    raise ValueError(f"报警类型 {text or '（空）'} 无效；可选值：{choices}。")


def _normalise_urgency(value: Any) -> str:
    text = str(value or "").strip()
    for code, label in URGENCY_TYPE_LABELS.items():
        if text == code or text.lower() == code.lower() or text == label:
            return code
    choices = "、".join(f"{code}（{label}）" for code, label in URGENCY_TYPE_LABELS.items())
    raise ValueError(f"紧急程度 {text or '（空）'} 无效；可选值：{choices}。")


def _normalise_issued_types(value: Any) -> list[str]:
    if isinstance(value, str):
        raw = [value]
    elif isinstance(value, (list, tuple)):
        raw = list(value)
    else:
        raise ValueError("下发方式须为列表；可选值：App（App 推送）、SMS（短信）、Mail（邮件）。")
    aliases = {
        "app": "App", "app 推送": "App", "app推送": "App",
        "sms": "SMS", "短信": "SMS",
        "mail": "Mail", "邮件": "Mail",
    }
    resolved: list[str] = []
    for item in raw:
        text = str(item or "").strip()
        code = aliases.get(text.casefold()) or aliases.get(text)
        if not code:
            raise ValueError(
                f"下发方式 {text or '（空）'} 无效；可选值：App（App 推送）、SMS（短信）、Mail（邮件）。"
            )
        if code not in resolved:
            resolved.append(code)
    if not resolved:
        raise ValueError("下发方式至少保留一项；可选值：App（App 推送）、SMS（短信）、Mail（邮件）。")
    return resolved


def _required_draft_text(value: Any, label: str, limit: int) -> str:
    text = str(value if value is not None else "").strip()
    if not text:
        raise ValueError(f"{label}不能为空。")
    if len(text) > limit:
        raise ValueError(f"{label}不能超过 {limit} 字。")
    return text


def normalize_dispatch_draft_patch(patch: Mapping[str, Any] | None) -> dict[str, Any]:
    """校验并归一待派发工单草稿修改值；只返回本次要覆盖的字段。"""
    if not isinstance(patch, Mapping):
        raise ValueError("待派发工单修改内容须为对象。")
    unknown = set(patch) - set(DISPATCH_DRAFT_FIELDS)
    if unknown:
        raise ValueError(
            f"不支持修改的字段：{'、'.join(sorted(str(item) for item in unknown))}；"
            f"可修改字段：{'、'.join(DISPATCH_DRAFT_FIELDS)}。"
        )
    result: dict[str, Any] = {}
    if patch.get("order_type") is not None:
        result["order_type"] = _normalise_order_type(patch["order_type"])
    if patch.get("urgency_type") is not None:
        result["urgency_type"] = _normalise_urgency(patch["urgency_type"])
    if patch.get("issued_types") is not None:
        result["issued_types"] = _normalise_issued_types(patch["issued_types"])
    if patch.get("assignee") is not None:
        result["assignee"] = _required_draft_text(
            patch["assignee"], "指派人员", DISPATCH_DRAFT_LIMITS["assignee"]
        )
    if patch.get("title") is not None:
        result["title"] = _required_draft_text(patch["title"], "工单标题", DISPATCH_DRAFT_LIMITS["title"])
    if patch.get("description") is not None:
        result["description"] = _required_draft_text(
            patch["description"], "工单内容", DISPATCH_DRAFT_LIMITS["description"]
        )
    if not result:
        raise ValueError(
            "至少提供一项待派发工单修改内容（报警类型、紧急程度、下发方式、指派人员、工单标题、工单内容）。"
        )
    return result


def _clip_text(value: Any, limit: int = 1200) -> str:
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return f"{text[:max(0, limit - 1)]}…"


def _work_order_narrative(event: Mapping[str, Any], review: Mapping[str, Any] | None) -> dict[str, str]:
    """取研判叙事中的告警/成因/影响三段；事件结构化字段优先，旧记录回退审核区块。"""
    values = {"event_alarm": "", "event_cause": "", "event_impact": ""}
    structured = event.get("ai_structured_judgment")
    narrative = structured.get("narrative") if isinstance(structured, Mapping) else None
    if isinstance(narrative, Mapping):
        for key, aliases in (
            ("event_alarm", ("event_alarm", "alarm")),
            ("event_cause", ("event_cause", "cause")),
            ("event_impact", ("event_impact", "impact")),
        ):
            for alias in aliases:
                value = _clip_text(narrative.get(alias))
                if value:
                    values[key] = value
                    break
    if isinstance(review, Mapping):
        for section in review.get("sections") or []:
            if not isinstance(section, Mapping):
                continue
            for field in section.get("fields") or []:
                if not isinstance(field, Mapping):
                    continue
                key = str(field.get("key") or "")
                if key in values and not values[key]:
                    values[key] = _clip_text(field.get("value"))
    return values


def _work_order_content(
    event: Mapping[str, Any],
    review: Mapping[str, Any] | None,
    judgment: Mapping[str, Any],
) -> str:
    """面向现场运维的工单内容：现象、影响、可能原因组成一段话。"""
    narrative = _work_order_narrative(event, review)
    if not any(narrative.values()):
        return ""
    summary = (
        str(judgment.get("final_response") or "").strip()
        or str((review or {}).get("summary") or "").strip()
        or str(event.get("ai_diagnosis_note") or "").strip()
    )
    clue = narrative["event_alarm"] or _clip_text(event.get("primary_clue_tag"))
    impact = narrative["event_impact"] or _clip_text(event.get("ai_data_impact"))
    cause = narrative["event_cause"] or _clip_text(summary) or _clip_text(event.get("primary_clue_tag"))
    sections = []
    if clue:
        sections.append(("现象", clue))
    if impact:
        sections.append(("影响", impact))
    if cause:
        sections.append(("可能原因", cause))
    return _compose_work_order_content(sections, WORK_ORDER_CONTENT_LIMIT)


def _compose_work_order_content(sections: list[tuple[str, str]], limit: int) -> str:
    """拼接工单内容；超长时按段分配预算，避免靠前的段落挤掉后面段落。"""
    cleaned = []
    for label, body in sections:
        text = str(body or "").strip().rstrip("。；;，,")
        if text:
            cleaned.append((label, text))
    sections = cleaned
    if not sections:
        return ""
    joined = "；".join(f"{label}：{body}" for label, body in sections) + "。"
    if len(joined) <= limit:
        return joined
    overhead = sum(len(label) + 1 for label, _ in sections) + max(0, len(sections) - 1) + 1
    remaining = max(0, limit - overhead)
    lengths = [len(body) for _, body in sections]
    budgets = [0] * len(sections)
    order = sorted(range(len(sections)), key=lambda index: lengths[index])
    for position, index in enumerate(order):
        share = remaining // (len(order) - position)
        budgets[index] = min(lengths[index], share)
        remaining -= budgets[index]
    trimmed = []
    for (label, body), budget in zip(sections, budgets):
        if budget <= 0:
            continue
        trimmed.append(f"{label}：{body if len(body) <= budget else _clip_text(body, budget)}")
    return "；".join(trimmed) + "。" if trimmed else ""


def dispatch_draft(event: dict[str, Any], review: dict[str, Any] | None = None) -> dict[str, Any]:
    """系统按事件预填的待派发工单，与研判中心派单弹窗的默认值同一口径。

    报警类型按事件线索匹配平台类型枚举，与派单接口 ``dispatch_order`` 的归一
    用同一个函数；队列行与详情页读同一份预填。工作台协作修改待派发草稿时只保存
    相对默认值的覆盖字段（``dispatch_draft_override``），未改字段仍跟随事件与审核
    记录的最新默认值；真正提交派单前不创建平台工单。

    工单内容优先由研判叙事三段组成一段给现场运维定位问题的话（现象、影响、
    可能原因）；旧记录没有结构化叙事时退回到研判结论、审核摘要等原有口径。
    """
    judgment = (event.get("ai_judgment") or {}) if isinstance(event.get("ai_judgment"), dict) else {}
    order_type = resolve_platform_order_type(event)
    description = _work_order_content(event, review, judgment) or (
        judgment.get("final_response")
        or (review or {}).get("summary")
        or event.get("ai_data_impact")
        or event.get("primary_clue_tag")
        or "请根据事件证据完成现场核查与处置。"
    )
    draft = {
        "order_type": order_type,
        "order_type_label": platform_order_type_label(order_type),
        "urgency_type": "Urgent" if event.get("ai_task_priority") == "urgent" else "Middle",
        "issued_types": list(DEFAULT_ISSUED_TYPES),
        "assignee": DEFAULT_ASSIGNEE,
        "title": f"{event.get('site_name') or ''}智能事件处置工单",
        "description": description,
    }
    override = event.get("dispatch_draft_override")
    if isinstance(override, Mapping):
        overridden_order_type = override.get("order_type")
        if isinstance(overridden_order_type, str) and overridden_order_type in ALARM_ORDER_TYPE_LABELS:
            draft["order_type"] = overridden_order_type
            draft["order_type_label"] = platform_order_type_label(overridden_order_type)
        overridden_urgency = override.get("urgency_type")
        if isinstance(overridden_urgency, str) and overridden_urgency in URGENCY_TYPE_LABELS:
            draft["urgency_type"] = overridden_urgency
        overridden_issued = override.get("issued_types")
        if isinstance(overridden_issued, list):
            valid = [item for item in overridden_issued if item in ISSUED_TYPE_LABELS]
            if valid:
                draft["issued_types"] = list(dict.fromkeys(valid))
        for key in ("assignee", "title", "description"):
            value = override.get(key)
            if isinstance(value, str) and value.strip():
                draft[key] = value.strip()
    return draft


def workbench_event_fields(event: dict[str, Any], review: dict[str, Any] | None = None) -> dict[str, Any]:
    """工作台详情随事件返回的展示字段：平台工单类型（派单表单展示用）与派单预填。"""
    order_type = str(event.get("platform_order_type") or "").strip() or resolve_platform_order_type(event)
    return {
        "platform_order_type": order_type,
        "platform_order_type_label": platform_order_type_label(order_type),
        "dispatch_draft": dispatch_draft(event, review),
        "dispatch_draft_updated_at": event.get("dispatch_draft_updated_at"),
    }


def _flow_record_view(record: dict[str, Any]) -> dict[str, Any]:
    """左侧「工单流转记录 / 事件处置记录」的单条投影，保留页面展示所需的关键信息。"""
    details = record.get("details") if isinstance(record.get("details"), dict) else {}
    action = str(record.get("action") or "")
    label = FLOW_ACTION_LABELS.get(action, action or "事件操作")
    if action == "event_feedback" and details.get("source") == "platform_sync":
        label = "平台工单反馈"
    actor = record.get("actor") if isinstance(record.get("actor"), dict) else {}
    item: dict[str, Any] = {
        "action": action,
        "action_label": label,
        "summary": record.get("summary") or "",
        "actor": actor.get("username"),
        "created_at": record.get("created_at"),
    }
    if action == "event_feedback":
        item["feedback"] = details.get("feedback") or record.get("summary") or ""
        item["attachments"] = list(details.get("attachments") or [])
        if details.get("source"):
            item["source"] = details.get("source")
        if details.get("work_order_code"):
            item["work_order_code"] = details.get("work_order_code")
    elif action == "platform_order_sync":
        for key in ("work_order_code", "order_status", "node", "order_type"):
            if details.get(key) not in (None, ""):
                item[key] = details.get(key)
    return item


def work_order_view(event: dict[str, Any], review: dict[str, Any] | None = None) -> dict[str, Any]:
    """页面左侧「工单」区块的只读投影：工单信息、待派发工单、工单流转记录与复核意见。"""
    fields = workbench_event_fields(event, review)
    records = [record for record in event.get("operation_records") or [] if isinstance(record, dict)]
    ordered = sorted(records, key=lambda record: _time_value(record.get("created_at")))
    dispatch_record = next((record for record in ordered if record.get("action") == "dispatch_order"), None)
    dispatched = bool(event.get("platform_order_code") or dispatch_record)
    archived = event.get("archived") is True or event.get("event_status") == "已归档"
    dispatch = None
    if dispatch_record is not None:
        details = dispatch_record.get("details") if isinstance(dispatch_record.get("details"), dict) else {}
        order_type = str(details.get("order_type") or event.get("platform_order_type") or "").strip()
        actor = dispatch_record.get("actor") if isinstance(dispatch_record.get("actor"), dict) else {}
        dispatch = {
            "order_type": order_type or None,
            "order_type_label": platform_order_type_label(order_type) if order_type else None,
            "urgency_type": details.get("urgency_type"),
            "issued_types": list(details.get("issued_types") or []),
            "assignee": details.get("assignee"),
            "title": details.get("title"),
            "description": details.get("description") or dispatch_record.get("summary"),
            "dispatched_at": dispatch_record.get("created_at"),
            "dispatched_by": actor.get("username"),
        }
    human = review.get("human_decision") if isinstance(review, dict) else None
    human_decision = None
    if isinstance(human, dict) and human:
        human_actor = human.get("actor") if isinstance(human.get("actor"), dict) else {}
        action = human.get("action")
        human_decision = {
            "action": action,
            "action_label": HUMAN_DECISION_LABELS.get(action, action),
            "comment": human.get("comment") or "",
            "occurred_at": human.get("occurred_at"),
            "actor": human_actor.get("username"),
        }
    editable = bool(
        not dispatched and not archived and event.get("event_status") in DISPATCH_STATUSES
    )
    return {
        "dispatched": dispatched,
        "platform_order_code": event.get("platform_order_code") or None,
        "platform_order_type": fields["platform_order_type"],
        "platform_order_type_label": fields["platform_order_type_label"],
        "dispatch": dispatch,
        # 与左侧「待派发工单」区块的展示条件一致：仅可派单的未派发事件展示待派发草稿。
        "pending_dispatch": fields["dispatch_draft"] if editable else None,
        "pending_dispatch_editable": editable,
        "dispatch_draft_updated_at": fields["dispatch_draft_updated_at"],
        "flow_records": [_flow_record_view(record) for record in ordered if record is not dispatch_record],
        "human_decision": human_decision,
    }


def project_workbench_event(event: dict[str, Any], review: dict[str, Any] | None = None,
                            *, card_status: str | None = None) -> dict[str, Any]:
    status = effective_event_status(event, review)
    state = review_state_of(event, review, card_status)
    review_status = (review or {}).get("status")
    human = (review or {}).get("human_decision") or {}
    updated_at = (review or {}).get("updated_at") or event.get("updated_at")
    # 增量研判进行中不提供归档：当前审核版本即将被替换。
    # 派单不看审核版本，只按派单接口的状态准入（待复核 / 已反馈），研判中照常可派。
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
        "dispatch_draft_updated_at": event.get("dispatch_draft_updated_at"),
        "platform_order_type": event.get("platform_order_type"),
        "platform_order_code": event.get("platform_order_code"),
        "pending_delta": event.get("pending_delta") if isinstance(event.get("pending_delta"), dict) else None,
        "clue_count": event.get("clue_count"),
        "archived": state == "archived",
        "actions": {
            "dispatch": status in DISPATCH_STATUSES,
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

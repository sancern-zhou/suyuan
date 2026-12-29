"""增量研判卡的反馈合并、来源追溯与按单撤销。"""
from typing import Any

from app.services.jiangsu_smart_event_app_orders import FORM_LABEL, FORM_SOURCE


def merge_feedback_payload(existing: Any, incoming: dict[str, Any]) -> dict[str, Any]:
    """Merge a newly arrived feedback into a pending card without dropping earlier text."""
    if not isinstance(existing, dict):
        return incoming
    if not str(existing.get("feedback") or "").strip():
        merged = {**existing, **incoming}
        merged["attachments"] = list(dict.fromkeys(
            [*(existing.get("attachments") or []), *(incoming.get("attachments") or [])]
        ))[:20]
        return merged
    old_text = str(existing.get("feedback") or "").strip()
    new_text = str(incoming.get("feedback") or "").strip()
    merged = {**existing, **incoming}
    if new_text and new_text != old_text:
        labels = {"platform_sync": "平台工单反馈", "review_reject": "审核退回反馈",
                  FORM_SOURCE: FORM_LABEL}
        old_label = labels.get(existing.get("source"), "事件反馈")
        new_label = labels.get(incoming.get("source"), "事件反馈")
        merged["feedback"] = f"【{old_label}】{old_text}\n【{new_label}】{new_text}"
    else:
        merged["feedback"] = old_text or new_text
    attachments: list[str] = []
    for item in [*(existing.get("attachments") or []), *(incoming.get("attachments") or [])]:
        text = str(item).strip()
        if text and text not in attachments:
            attachments.append(text)
    merged["attachments"] = attachments[:20]
    if existing.get("human_decision") and not merged.get("human_decision"):
        merged["human_decision"] = existing["human_decision"]
    return merged

def feedback_parts(event, continuity):
    if continuity.get("feedback_parts"):
        return continuity["feedback_parts"]
    feedback = continuity.get("feedback")
    if not feedback:
        return []
    # 旧卡只保存合并正文。按审计记录逆序找出能精确重放该正文的反馈，不拆用户文本。
    text = feedback.get("feedback") or ""
    if text.startswith("【"):
        parts = []
        for record in reversed(event.get("operation_records") or []):
            if record.get("action") != "event_feedback":
                continue
            details = record.get("details") or {}
            if not details.get("feedback") or details["feedback"] not in text:
                continue
            part = {key: value for key, value in details.items() if key != "field_conclusion"}
            part["submitted_at"] = record.get("created_at")
            parts.insert(0, part)
            merged = parts[0]
            for item in parts[1:]:
                merged = merge_feedback_payload(merged, item)
            if merged["feedback"] == text:
                return parts
            if len(merged["feedback"]) >= len(text):
                break
    return [feedback]

def set_card_feedback(continuity, parts):
    """按来源保留合并前的反馈，作废时可单独撤销某张单，模型只接收合并结果。"""
    continuity.pop("feedback_parts", None)
    if not parts:
        continuity.pop("feedback", None)
        return
    merged = parts[0]
    for part in parts[1:]:
        merged = merge_feedback_payload(merged, part)
    if len(parts) > 1:
        continuity["feedback_parts"] = parts
    continuity["feedback"] = merged

def withdraw_order_feedback(store, event, code, now):
    for card in store.get("tasks", []):
        if (card.get("event_id") != event["event_id"] or card.get("task_type") != "ai_judgment"
                or card.get("status") not in {"待执行", "待调度", "执行失败"}):
            continue
        continuity = card.get("continuity") or {}
        feedback = continuity.get("feedback")
        if not feedback:
            continue
        parts = feedback_parts(event, continuity)
        kept = [part for part in parts if not (
            part.get("source") in {FORM_SOURCE, "platform_sync"}
            and str(part.get("work_order_code") or "").casefold() == code.casefold())]
        if len(kept) == len(parts):
            continue
        set_card_feedback(continuity, kept)
        card["updated_at"] = now
        if not kept and continuity.get("reason") == "feedback":
            if event.get("pending_delta"):
                continuity["reason"] = "merged_new_clues"
            else:
                card.update(status="已取消", cancel_reason="工单作废，撤销待研判反馈")

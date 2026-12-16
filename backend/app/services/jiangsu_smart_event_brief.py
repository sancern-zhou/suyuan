"""智能事件研判的简报：把已落库的结构化结果渲染成模型和人都读得懂的内部文档。

模型不额外写文档。每轮提交即建档（审核记录），这里从审核记录与事件档案确定性渲染
两样东西——「上一轮结论」和派发时生成的「本轮简报」。简报只陈述已提交的事实与系统
已知的差异，不替模型做判断。
"""
from __future__ import annotations

import re
from typing import Any

from app.services import jiangsu_smart_event_judgment as rules

NARRATIVE_KEY = re.compile(r"^event_(onset|recovered|alarm|cause|impact)(?:@(.+))?$")
RECENT_ROUNDS = 5
MAX_BRIEF_CLUES = 12
REASON_LABELS = {
    "merged_new_clues": "合并了新线索",
    "delayed_evidence": "证据更新",
    "feedback": "现场反馈",
    "review_reject": "人工审核退回",
    "first_round": "首次研判",
}
SAME_CAUSE_LABELS = {"true": "同因", "false": "不同原因", "待确认": "待确认"}
LEDGER_KEYS = ("round", "event_type", "data_impact", "suggested_level", "reason", "completed_at")


def _fields_of(record: dict | None) -> dict:
    fields = {}
    for section in (record or {}).get("sections") or []:
        if not isinstance(section, dict):
            continue
        for field in section.get("fields") or []:
            if isinstance(field, dict) and field.get("key"):
                fields.setdefault(str(field["key"]), field)
    return fields


def _clock(value: Any) -> str:
    """2026-12-11T10:58:46+08:00 / 2026-12-04 09:00:00 → 12-11 10:58。"""
    text = str(value or "")
    match = re.search(r"(?:\d{4}-)?(\d{2})-(\d{2})[T ](\d{2}):(\d{2})", text)
    return f"{match.group(1)}-{match.group(2)} {match.group(3)}:{match.group(4)}" if match else text


def judgment_brief(record: dict | None) -> dict | None:
    """审核记录 → 上一轮结论的结构化简报。存量记录按 key 宽容读取，缺什么就不写什么。"""
    if not isinstance(record, dict) or not record.get("review_id"):
        return None
    fields = _fields_of(record)

    def text(key: str) -> str | None:
        return str(fields[key].get("value") or "").strip() if key in fields else None

    narrative = []
    for key, field in fields.items():
        stage = NARRATIVE_KEY.match(str(key))
        if stage:
            narrative.append({"stage": stage.group(1), "at": stage.group(2),
                              "label": str(field.get("label") or "").strip(), "value": text(key)})
    gaps = [
        {"name": str(check.get("name") or "核验"),
         "missing": [str(item) for item in check.get("missing_evidence") or []]}
        for check in record.get("checks") or []
        if isinstance(check, dict) and check.get("missing_evidence")
    ]
    return {
        "version": record.get("version"),
        "judged_at": record.get("updated_at"),
        "event_type": text("event_type"),
        "data_impact": text("data_impact"),
        "suggested_level": text("suggested_level"),
        "level_basis": text("level_basis"),
        "compliance": text("compliance_explanation_result"),
        "summary": str(record.get("summary") or "").strip() or None,
        "advice": str(record.get("comment") or "").strip() or None,
        "narrative": narrative,
        "analysis": {key: text(key) for key, _ in rules.ANALYSIS_KEYS if text(key)},
        "gaps": gaps,
        "actions": [str(item) for item in record.get("actions") or [] if str(item or "").strip()],
        "same_cause": text("same_cause"),
        "continuity_basis": text("continuity_basis"),
    }


def _narrative_line(item: dict) -> str:
    label = item.get("label") or rules.NARRATIVE_DEFAULT_NOTES.get(f"event_{item['stage']}", item["stage"])
    if item["stage"] in {"onset", "recovered"} and item.get("at"):
        label = f"{label} {_clock(item['at'])}"
    return f"- {label}：{item['value']}" if item["value"] else f"- {label}"


def render_judgment_brief(brief: dict | None) -> str:
    """上一轮结论的正文（不含小节标题，由调用方摆放）。"""
    if not brief:
        return "（没有找到上一轮的审核记录）"
    lines = [
        f"- 事件类型：{brief.get('event_type') or '未填写'}",
        f"- 数据影响：{brief.get('data_impact') or '未填写'}",
        "- 建议等级：" + (f"{brief['suggested_level']}" + (f"（{brief['level_basis']}）" if brief.get("level_basis") else "")
                     if brief.get("suggested_level") else "未填写"),
        f"- 合规解释：{brief.get('compliance') or '未填写'}",
    ]
    if brief.get("same_cause"):
        relation = SAME_CAUSE_LABELS.get(brief["same_cause"], brief["same_cause"])
        basis = f"（{brief['continuity_basis']}）" if brief.get("continuity_basis") else ""
        lines.append(f"- 与再上一轮的关系：{relation}{basis}")
    lines.append(f"- 一句结论：{brief.get('summary') or '未填写'}")
    if brief.get("advice"):
        lines.append(f"- 人工复核建议：{brief['advice']}")
    if brief.get("narrative"):
        lines += ["", "### 上一轮的事件脉络", *(_narrative_line(item) for item in brief["narrative"])]
    if brief.get("analysis"):
        lines += ["", "### 上一轮的数据分析"]
        lines += [f"- {label}：{brief['analysis'][key]}" for key, label in rules.ANALYSIS_KEYS if brief["analysis"].get(key)]
    lines += ["", "### 上一轮登记的证据缺口"]
    lines += ([f"- {gap['name']}：{'；'.join(gap['missing'])}" for gap in brief["gaps"]]
              if brief.get("gaps") else ["- 无（上一轮没有登记未闭合的缺口）"])
    if brief.get("actions"):
        lines += ["", "### 上一轮的处置建议", *(f"- {action}" for action in brief["actions"])]
    return "\n".join(lines)


def round_ledger(event: dict) -> list[dict]:
    """研判历程：已归档的各轮加上当前结论，按轮次排序。

    ``judgment_history`` 的旧条目没有事件类型等字段时只渲染轮次与时间。
    """
    rounds = [{key: item.get(key) for key in LEDGER_KEYS}
              for item in event.get("judgment_history") or [] if isinstance(item, dict)]
    current = event.get("ai_judgment") if isinstance(event.get("ai_judgment"), dict) else {}
    if current.get("final_response"):
        structured = event.get("ai_structured_judgment") if isinstance(event.get("ai_structured_judgment"), dict) else {}
        rounds.append({
            "round": len(rounds) + 1,
            "event_type": structured.get("event_type") or event.get("ai_event_type"),
            "data_impact": structured.get("data_impact") or event.get("ai_data_impact"),
            "suggested_level": structured.get("suggested_level") or event.get("ai_suggested_level"),
            "reason": event.get("last_round_reason"),
            "completed_at": current.get("completed_at"),
        })
    return rounds


def _changes(before: dict | None, after: dict) -> str:
    if before is None:
        return ""
    parts = []
    for key, label in (("event_type", "事件类型"), ("data_impact", "数据影响"), ("suggested_level", "建议等级")):
        old, new = before.get(key), after.get(key)
        if old and new and old != new:
            parts.append(f"{label} {old}→{new}")
    return "；".join(parts)


def render_round_ledger(rounds: list[dict]) -> list[str]:
    lines = []
    previous = None
    for item in rounds[-RECENT_ROUNDS:]:
        facts = " · ".join(str(item[key]) for key in ("event_type", "data_impact", "suggested_level") if item.get(key))
        reason = REASON_LABELS.get(item.get("reason"), item.get("reason") or "研判")
        changes = _changes(previous, item)
        tail = f"；较上一轮变化：{changes}" if changes else ("；结论未变" if previous and facts else "")
        lines.append(f"- 第 {item.get('round')} 轮 {_clock(item.get('completed_at'))}（{reason}）：{facts or '无结论字段'}{tail}")
        previous = item
    if len(rounds) > RECENT_ROUNDS:
        lines.insert(0, f"- （更早的 {len(rounds) - RECENT_ROUNDS} 轮略）")
    return lines


def _clue_line(tag: dict) -> str:
    name = str(tag.get("tag_name") or "线索")
    start = _clock(tag.get("tag_start_time"))
    detail = str(tag.get("tag_object") or tag.get("tag_display_text") or "").strip()
    when = f"{start} " if start else ""
    return f"- {when}{name}：{detail}" if detail else f"- {when}{name}"


def _nature(reason: Any, new_count: int, clue_count: Any) -> str:
    if reason == "review_reject":
        return "人工审核退回后的增量研判：审核员退回了上一轮结论并给出人工判定意见。"
    if reason == "feedback":
        return "现场反馈后的增量研判：运维或现场人员提交了处理反馈。"
    if reason == "delayed_evidence":
        return "证据更新后的增量研判：事件证据包在上一轮研判后有更新。"
    total = f"（事件累计 {clue_count} 条线索）" if clue_count else ""
    return f"事件在上一轮研判后又合并了 {new_count} 条新线索{total}。"


def render_round_brief(*, reason: Any, previous: dict | None, ledger: list[dict], new_clues: list[dict],
                       clue_count: Any = None, evidence_changed: bool | None = None,
                       feedback: dict | None = None, instruction: str) -> str:
    """本轮简报：本轮性质、上一轮结论、相比上一轮的变化、研判历程与本轮要求。"""
    lines = ["# 智能事件增量研判 · 本轮简报", "", "## 一、本轮性质", _nature(reason, len(new_clues), clue_count), ""]
    lines += [f"## 二、上一轮结论（审核版本 v{previous.get('version')}，{_clock(previous.get('judged_at'))}）"
              if previous else "## 二、上一轮结论", render_judgment_brief(previous), ""]
    lines.append("## 三、相比上一轮的变化")
    if new_clues:
        lines.append(f"新增线索 {len(new_clues)} 条：")
        # 简报须一次读完（read_file 单次完整返回的体积有限），成批到达的同类线索只列前几条全文。
        lines += [_clue_line(tag) for tag in new_clues[:MAX_BRIEF_CLUES]]
        if len(new_clues) > MAX_BRIEF_CLUES:
            lines.append(f"- 其余 {len(new_clues) - MAX_BRIEF_CLUES} 条未逐条列出，见证据导读的合并线索告警。")
    else:
        lines.append("- 没有新增线索。")
    if evidence_changed is not None:
        lines.append("- 证据包：" + ("已刷新，上一轮引用的数值可能变化，涉及结论的数值须重新核对。" if evidence_changed
                                 else "未变化。"))
    if feedback:
        who = (feedback.get("human_decision") or {}).get("actor") or {}
        actor = f"（{who.get('username') or '审核员'}）" if feedback.get("source") == "review_reject" else ""
        if feedback.get("source") == "review_reject":
            label = "审核退回意见"
        elif feedback.get("source") == "platform_sync":
            label = "平台工单反馈"
        else:
            label = "现场反馈"
        lines.append(f"- {label}{actor}（{_clock(feedback.get('submitted_at'))}）：{feedback.get('feedback')}")
        if feedback.get("attachments"):
            lines.append(f"- 反馈附件：{'、'.join(str(item) for item in feedback['attachments'])}")
    lines += ["", "## 四、研判历程（最近几轮）"]
    lines += render_round_ledger(ledger) or ["- 这是本事件的第一次研判。"]
    lines += ["", "## 五、本轮要求", f"1. {instruction}"]
    lines += [
        "2. 上一轮结论是待复核的起点，不是事实基准：新增线索、反馈或证据变化涉及到的判断必须用证据重新核验；"
        "未受影响的分析可以沿用上一轮表述，但不得保留与新证据矛盾的结论。",
        "3. 提交覆盖全部已核验线索的完整结论，不丢弃历史线索；不同原因的新线索仍归并在本事件里分项描述。",
        "4. 建议等级与 AI 建议由系统按定级表推导，你只判断事实；证据不足时如实填待确认并写明缺口，不套用低风险等级。",
    ]
    return "\n".join(lines) + "\n"

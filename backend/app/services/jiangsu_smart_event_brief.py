"""智能事件研判的简报：把已落库的结构化结果渲染成模型和人都读得懂的内部文档。

模型不额外写文档。每轮提交即建档（审核记录），这里从审核记录与事件档案确定性渲染
两样东西——「上一轮结论」和派发时生成的「本轮简报」。简报只陈述已提交的事实与系统
已知的差异，不替模型做判断。
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.services import jiangsu_smart_event_judgment as rules
from app.services.jiangsu_smart_event_app_orders import FORM_LABEL, FORM_SOURCE
from app.services.jiangsu_smart_event_digest import instrument_series_summary

NARRATIVE_KEY = re.compile(r"^event_(onset|recovered|alarm|cause|impact)(?:@(.+))?$")
RECENT_ROUNDS = 5
MAX_BRIEF_CLUES = 12
MAX_RAW_ROW_CHARS = 600
RAW_ROW_LEAD = ("id", "alarmtime", "ddRuleType", "content", "alarmlevel", "ddalarmstate", "ddalarmstateName")
_TIME_SHAPED = re.compile(r"^\d{1,4}[-/]\d{1,2}[-/]\d{1,4}[T ]\d{1,2}:\d{2}")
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
        rounds.append({
            "round": len(rounds) + 1,
            "event_type": event.get("ai_event_type"),
            "data_impact": event.get("ai_data_impact"),
            "suggested_level": event.get("ai_suggested_level"),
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


def raw_alarm_rows(event: dict, tags: list[dict]) -> dict[str, dict]:
    """线索 → 落库时同步存下的原始告警行（``evidence.alarms``），按 tag_id 取。

    同一条告警每次扫描都会再存一版（处理状态、消除时间会变），按存入顺序取最后一版；
    工单、门禁等合规线索不留原始行，对不上的线索不出现在结果里。
    """
    latest: dict[str, dict] = {}
    for record in (event.get("evidence") or {}).get("alarms") or []:
        if isinstance(record, dict):
            key = str(record.get("id") or record.get("alarmId") or record.get("callId") or "")
            if key:
                latest[key] = record
    return {str(tag.get("tag_id")): latest[str(tag.get("clue_id"))]
            for tag in tags if str(tag.get("clue_id") or "") in latest}


def _raw_time(value: str) -> str:
    """平台 ``alarmtime`` 是美式 12 小时制（12/26/2026 11:00:00 PM），原样给模型容易读错。"""
    from app.services.jiangsu_smart_event import _format_time, _parse_time

    parsed = _parse_time(value)
    return _format_time(parsed.replace(microsecond=0)) if parsed else value


def render_raw_alarm_row(record: dict) -> str:
    """一条原始告警行：编号、告警时间、规则类型、内容、等级、状态排前面，其余按存储顺序；字段名保持原样，不解读。"""
    parts = []
    for key in [*(key for key in RAW_ROW_LEAD if key in record), *(key for key in record if key not in RAW_ROW_LEAD)]:
        value = record[key]
        if value is None or value == "" or value == [] or value == {}:
            continue
        if isinstance(value, str) and _TIME_SHAPED.match(value):
            value = _raw_time(value)
        elif not isinstance(value, (str, int, float, bool)):
            value = json.dumps(value, ensure_ascii=False, default=str)
        parts.append(f"{key}={value}")
    text = "｜".join(parts)
    if len(text) > MAX_RAW_ROW_CHARS:
        text = text[:MAX_RAW_ROW_CHARS] + f"…（该行共 {len(text)} 字符，已截断）"
    return text


def _nature(reason: Any, new_count: int, clue_count: Any) -> str:
    if reason == "case_closure":
        return "省中心复核通过，最终闭环研判并更新案例。"
    if reason == "review_reject":
        return "人工审核退回后的增量研判：审核员退回了上一轮结论并给出人工判定意见。"
    if reason == "feedback":
        return "现场反馈后的增量研判：运维或现场人员提交了处理反馈。"
    if reason == "delayed_evidence":
        return "证据更新后的增量研判：事件证据包在上一轮研判后有更新。"
    total = f"（事件累计 {clue_count} 条线索）" if clue_count else ""
    return f"事件在上一轮研判后又合并了 {new_count} 条新线索{total}。"


def evidence_facts(package: dict | None) -> dict:
    """证据包的紧凑确定性事实快照，用于增量轮做上一轮/本轮差异判断（不替模型下结论）。"""
    if not isinstance(package, dict):
        return {}
    sources = package.get("sources")
    if not isinstance(sources, dict):
        return {}
    facts = {"sources": {}, "monitoring_hours": [], "instrument": []}
    for name, source in sources.items():
        if not isinstance(source, dict):
            continue
        facts["sources"][str(name)] = {
            "status": str(source.get("status") or ""),
            "record_count": source.get("record_count"),
        }
        data = source.get("data")
        if name == "monitoring":
            rows = data.get("station_hour", {}).get("data") if isinstance(data, dict) else data
            if isinstance(rows, dict):
                rows = rows.get("data")
            hours = [str(row.get("timePoint")) for row in (rows or [])
                     if isinstance(row, dict) and row.get("timePoint")]
            facts["monitoring_hours"] = sorted(set(hours))
        elif name == "instrument_status" and isinstance(data, dict):
            for resolution in ("five_minute", "hour"):
                block = data.get(resolution)
                if not isinstance(block, dict):
                    continue
                for series in block.get("series") or []:
                    summary = instrument_series_summary(resolution, series)
                    if summary is None:
                        continue
                    facts["instrument"].append({
                        "resolution": resolution,
                        "p": summary["p"],
                        "param": summary["param"],
                        "unit": summary["unit"],
                        "total": summary["total"],
                        "abnormal_count": summary["abnormal_count"],
                        "values": summary["values"],
                        "marks": summary["marks"],
                        "query_start": summary["query_start"],
                        "query_end": summary["query_end"],
                        "abnormal_start": summary["abnormal_start"],
                        "abnormal_end": summary["abnormal_end"],
                        "runs": [
                            {"kind": run["kind"], "start": run["start"], "end": run["end"],
                             "count": run["count"], "times": run["times"] if run["kind"] == "discrete" else []}
                            for run in summary["runs"]
                        ],
                    })
    return facts


def _instrument_key(item: dict) -> tuple:
    return tuple(str(item.get(key) or "") for key in ("resolution", "p", "param", "unit"))


def _instrument_label(item: dict) -> str:
    parts = [str(item.get("resolution") or "").strip(), str(item.get("p") or "").strip(),
             str(item.get("param") or "").strip()]
    label = " ".join(part for part in parts if part) or "仪器参数"
    if item.get("unit"):
        label += f"（{item['unit']}）"
    return label


def _instrument_runs_text(item: dict) -> str:
    runs = item.get("runs") or []
    chunks = []
    discrete = []
    for run in runs:
        if not isinstance(run, dict):
            continue
        if run.get("kind") == "continuous":
            if discrete:
                chunks.append(f"离散 {len(discrete)}点（{'、'.join(discrete)}）")
                discrete.clear()
            chunks.append(f"连续 {run.get('start')}~{run.get('end')}（{run.get('count')}点）")
        else:
            discrete.extend(str(t) for t in (run.get("times") or [run.get("start")]) if t)
    if discrete:
        chunks.append(f"离散 {len(discrete)}点（{'、'.join(discrete)}）")
    if chunks:
        return "；".join(chunks)
    start, end = item.get("abnormal_start"), item.get("abnormal_end")
    return f"{start}~{end}" if start or end else "时间未提供"


def render_evidence_diff(previous: dict | None, current: dict | None) -> list[str]:
    """把上一轮与当前证据事实的差异渲染成简报条目；无法比对时明确说明，不假装已核对。"""
    if not isinstance(current, dict) or not current:
        return []
    if not isinstance(previous, dict) or not previous:
        return ["- 未保存上一轮证据事实快照，无法做确定性前后对比；"
                "请按当前证据导读重新核验新增线索及与上一轮结论相关的证据。"]
    lines = []
    previous_sources = previous.get("sources") if isinstance(previous.get("sources"), dict) else {}
    current_sources = current.get("sources") if isinstance(current.get("sources"), dict) else {}
    for name in sorted(set(previous_sources) | set(current_sources)):
        old = previous_sources.get(name) or {}
        new = current_sources.get(name) or {}
        if old.get("status") != new.get("status"):
            lines.append(f"- 来源 {name} 状态变化：{old.get('status') or '—'}→{new.get('status') or '—'}")
        if old.get("record_count") != new.get("record_count"):
            old_count = old.get("record_count")
            new_count = new.get("record_count")
            lines.append(f"- 来源 {name} 记录数变化：{'—' if old_count is None else old_count}"
                         f"→{'—' if new_count is None else new_count}")
    previous_hours = set(previous.get("monitoring_hours") or [])
    current_hours = set(current.get("monitoring_hours") or [])
    added_hours = sorted(current_hours - previous_hours)
    removed_hours = sorted(previous_hours - current_hours)
    if added_hours:
        shown = "、".join(added_hours[:12]) + (f" 等 {len(added_hours)} 个" if len(added_hours) > 12 else "")
        lines.append(f"- 本站小时监测新增时次：{shown}")
    if removed_hours:
        shown = "、".join(removed_hours[:12]) + (f" 等 {len(removed_hours)} 个" if len(removed_hours) > 12 else "")
        lines.append(f"- 本站小时监测不再出现时次：{shown}")
    previous_items = {_instrument_key(item): item for item in (previous.get("instrument") or [])
                      if isinstance(item, dict)}
    current_items = {_instrument_key(item): item for item in (current.get("instrument") or [])
                     if isinstance(item, dict)}
    for key in sorted(current_items):
        old = previous_items.get(key)
        new = current_items[key]
        label = _instrument_label(new)
        if old is None:
            lines.append(f"- 新增仪器异常参数：{label}，异常 {new.get('abnormal_count')} 点"
                         f"（{_instrument_runs_text(new)}）")
        elif old != new:
            lines.append(f"- 仪器异常参数变化：{label}，异常点数 {old.get('abnormal_count')}→"
                         f"{new.get('abnormal_count')}（{_instrument_runs_text(new)}）")
    for key in sorted(set(previous_items) - set(current_items)):
        old = previous_items[key]
        lines.append(f"- 上一轮列出的仪器异常参数本轮不在异常清单：{_instrument_label(old)}"
                     f"（上轮异常 {old.get('abnormal_count')} 点）")
    if not lines:
        lines.append("- 证据包结构化事实无变化；仍需按新增线索及受影响判断核验。")
    return lines


def render_round_brief(*, reason: Any, previous: dict | None, ledger: list[dict], new_clues: list[dict],
                       clue_count: Any = None, evidence_changed: bool | None = None,
                       feedback: dict | None = None, instruction: str,
                       evidence_diff: list[str] | None = None,
                       raw_rows: dict[str, dict] | None = None) -> str:
    """反馈和变化先于历史模型推断。"""
    lines = ["# 智能事件增量研判 · 本轮简报", "", "## 一、本轮性质", _nature(reason, len(new_clues), clue_count), ""]
    if feedback:
        who = (feedback.get("human_decision") or {}).get("actor") or {}
        actor = f"（{who.get('username') or '审核员'}）" if feedback.get("source") == "review_reject" else ""
        if feedback.get("source") == "review_reject":
            label = "审核退回意见"
        elif feedback.get("source") == "platform_sync":
            label = "平台工单反馈"
        elif feedback.get("source") == FORM_SOURCE:
            label = FORM_LABEL
        else:
            label = "现场反馈"
        lines.append(f"- {label}{actor}（{_clock(feedback.get('submitted_at'))}）：{feedback.get('feedback')}")
        if feedback.get("attachments"):
            lines.append(f"- 反馈附件：{'、'.join(str(item) for item in feedback['attachments'])}")
    lines.append("## 二、相比上一轮的变化")
    if new_clues:
        # 简报须一次读完（read_file 单次完整返回的体积有限），成批到达的同类线索只列前几条全文。
        listed = new_clues[:MAX_BRIEF_CLUES]
        lines.append(f"新增线索 {len(new_clues)} 条：")
        if any((raw_rows or {}).get(str(tag.get("tag_id"))) for tag in listed):
            # 新增告警的原始行只留在事件档案里，证据包的告警来源不一定收得到这条记录。
            lines.append("（「原始告警行」是该线索落库时的平台告警记录原文：字段名保持原样、时间为北京时间，"
                         "同一告警多次同步取最新一版。）")
        for tag in listed:
            lines.append(_clue_line(tag))
            record = (raw_rows or {}).get(str(tag.get("tag_id")))
            if record:
                lines.append(f"  - 原始告警行：{render_raw_alarm_row(record)}")
        if len(new_clues) > MAX_BRIEF_CLUES:
            lines.append(f"- 其余 {len(new_clues) - MAX_BRIEF_CLUES} 条未逐条列出，见证据导读的合并线索告警。")
    else:
        lines.append("- 没有新增线索。")
    if evidence_changed is not None:
        lines.append("- 证据包：" + ("已刷新，上一轮引用的数值可能变化，涉及结论的数值须重新核对。" if evidence_changed
                                 else "未变化。"))
    if evidence_diff:
        lines.append("- 证据事实差异（系统确定性比对上一轮与本轮证据快照）：")
        lines.extend(evidence_diff)
    lines += [f"## 三、上一轮结论（审核版本 v{previous.get('version')}，{_clock(previous.get('judged_at'))}）"
              if previous else "## 三、上一轮结论", render_judgment_brief(previous), ""]
    lines += ["", "## 四、研判历程（最近几轮）"]
    lines += render_round_ledger(ledger) or ["- 这是本事件的第一次研判。"]
    lines += ["", "## 五、本轮要求", f"1. {instruction}"]
    lines += [
        "2. 上一轮结论是待复核的起点，不是事实基准：新增线索、反馈或证据变化涉及到的判断必须用证据重新核验；"
        "未受影响的分析可以沿用上一轮表述，但不得保留与新证据矛盾的结论。",
        "3. 提交覆盖全部已核验线索的完整结论，不丢弃历史线索；不同原因的新线索仍归并在本事件里分项描述。",
        "4. 建议等级与 AI 建议由系统按定级表推导，你只判断事实；证据不足时如实填待确认并写明缺口，不套用低风险等级。",
        "5. 同一事件内不同仪器或参数的异常要分别核验：按异常对象写明异常时段、数据影响与可能原因，"
        "再判断是否同因及事件整体结论，不把同事件自动等同于同一故障。",
    ]
    return "\n".join(lines) + "\n"

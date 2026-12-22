"""取江苏智能事件的研判结论、审核记录与研判过程摘要。

工作台对话浮窗只随消息带上工作项定位事实（event_id 等），结论、过程与证据
由智能体按需调用本工具获取。工具只读，不修改任何业务数据。
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.tools.base import LLMTool, ToolCategory

# 各段文本的上限：一次回答里塞入整段研判原文会挤占上下文，超出部分让用户到面板查看。
MAX_CONCLUSION_CHARS = 2000
MAX_REVIEW_TEXT_CHARS = 800
MAX_SECTION_FIELDS = 20
MAX_CHECKS = 20
MAX_HISTORY_ROUNDS = 10
# 过程摘要只留每轮的关键动作：首条任务指令开头、各条最终回答、工具名与一行参数。
MAX_PROCESS_STEPS = 80
MAX_TASK_HEAD_CHARS = 600
MAX_STEP_ARGS_CHARS = 160

REVIEW_SUMMARY_FIELDS = (
    "review_id",
    "title",
    "summary",
    "decision",
    "comment",
    "review_basis",
    "status",
    "category",
    "execution_id",
    "version",
    "updated_at",
)

# 证据目录：来源名 → 业务名。来自智能事件证据包（jiangsu_smart_event_digest）。
EVIDENCE_TITLES = {
    "monitoring": "本站小时监测",
    "comparison": "区域对比与逐小时对齐",
    "instrument_status": "仪器状态量程与异常点",
    "environment": "站房动力环境历史",
    "acquisition_alarm": "数采诊断告警明细",
    "station_alarm": "站房设备告警统计",
    "weather": "城市气象小时序列",
    "compliance": "合规运维工单",
    "qc_history": "质控严重记录",
    "door": "门禁进出记录",
    "video": "安防告警记录（视频画面）",
}
# 这些来源即使缺失也必须显式说明未接入/无结果，不能用推断补齐。
# weather 同样列入：原包缺气象时不得虚构天气过程，只能记为缺口。
NEVER_INFER_SOURCES = {"video", "door", "weather"}
ABSENT_SOURCE_NOTES = {
    "video": "安防告警未接入或本次无结果；不得推断画面内容。",
    "door": "门禁记录未接入或本次无结果；无记录不等于无人到场。",
    "weather": "城市气象未接入或本次无结果；不得虚构天气过程，只能记为缺口。",
}
MAX_EVIDENCE_ITEMS = 60


def _text(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else f"{text[:limit]}…"


def _judgment_of(event: dict[str, Any]) -> dict[str, Any]:
    judgment = event.get("ai_judgment") if isinstance(event.get("ai_judgment"), dict) else {}
    return {
        "event_id": event.get("event_id"),
        "event_name": event.get("event_name") or event.get("initial_event_name"),
        "site_name": event.get("site_name"),
        "event_status": event.get("event_status"),
        "event_start_time": event.get("event_start_time"),
        "latest_occurrence_time": event.get("latest_occurrence_time"),
        "ai_event_type": event.get("ai_event_type"),
        "ai_suggested_level": event.get("ai_suggested_level"),
        "ai_data_impact": event.get("ai_data_impact"),
        "ai_diagnosis_note": _text(event.get("ai_diagnosis_note"), MAX_CONCLUSION_CHARS),
        "conclusion": _text(judgment.get("final_response"), MAX_CONCLUSION_CHARS) or None,
        "judged_at": judgment.get("completed_at"),
        "judgment_task_id": judgment.get("task_id"),
        "review_id": event.get("review_id"),
    }


def _history_of(event: dict[str, Any]) -> list[dict[str, Any]]:
    history = [item for item in event.get("judgment_history") or [] if isinstance(item, dict)]
    return [
        {
            "round": item.get("round"),
            "conclusion": _text(item.get("final_response"), MAX_CONCLUSION_CHARS),
            "completed_at": item.get("completed_at"),
            "archived_at": item.get("archived_at"),
            "reason": item.get("reason"),
        }
        for item in history[-MAX_HISTORY_ROUNDS:]
    ]


def _review_version_entry(record: dict[str, Any], *, is_current: bool) -> dict[str, Any]:
    human = record.get("human_decision") if isinstance(record.get("human_decision"), dict) else {}
    return {
        "version": record.get("version"),
        "is_current": is_current,
        "review_id": record.get("review_id"),
        "decision": record.get("decision"),
        "comment": _text(record.get("comment"), MAX_REVIEW_TEXT_CHARS),
        "status": record.get("status"),
        "updated_at": record.get("updated_at"),
        "data_impact": [item for item in record.get("data_impact") or [] if isinstance(item, dict)][:MAX_CHECKS],
        "human_decision": (
            {
                "action": human.get("action"),
                "verdict": human.get("verdict"),
                "comment": _text(human.get("comment"), MAX_REVIEW_TEXT_CHARS),
                "actor": (human.get("actor") or {}).get("username"),
                "occurred_at": human.get("occurred_at"),
            }
            if human else None
        ),
    }


def _review_versions(record: dict[str, Any]) -> list[dict[str, Any]]:
    history = [item for item in record.get("history") or [] if isinstance(item, dict)]
    return [_review_version_entry(item, is_current=False) for item in reversed(history)] + [
        _review_version_entry(record, is_current=True)
    ]


def _review_diff(current: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    if previous is None:
        return {"previous_version": None, "changes": [], "comparable": False}
    changes = []
    for field, label in (
        ("decision", "研判结论"),
        ("comment", "关键原因"),
        ("status", "审核状态"),
        ("data_impact", "数据影响"),
    ):
        before, after = previous.get(field), current.get(field)
        if before != after:
            changes.append({"field": field, "label": label, "from": before, "to": after})
    before_human = (previous.get("human_decision") or {}).get("action")
    after_human = (current.get("human_decision") or {}).get("action")
    if before_human != after_human:
        changes.append({
            "field": "human_decision", "label": "人工决定",
            "from": before_human, "to": after_human,
        })
    return {
        "previous_version": previous.get("version"),
        "current_version": current.get("version"),
        "comparable": True,
        "changes": changes,
    }


def _source_status(source: dict[str, Any]) -> str:
    evidence_state = str(source.get("evidence_state") or "").strip().lower()
    if evidence_state in {"success_no_abnormal", "success_unclassified", "abnormal"}:
        return evidence_state
    status = str(source.get("status") or "").strip().lower()
    count = int(source.get("record_count") or 0)
    if status == "partial":
        return "partial"
    if source.get("truncated") or source.get("partial"):
        return "truncated"
    if status in {"failed", "error", "unavailable"}:
        return "failed"
    if status == "skipped":
        return "skipped"
    if status in {"not_connected", "not_supported", "disabled"}:
        return "not_connected"
    if status == "empty":
        return "empty"
    if count > 0:
        return "success"
    if status in {"success", "ok"}:
        return "empty"
    return "not_connected"


def _evidence_catalog(event: dict[str, Any], limit: int) -> dict[str, Any]:
    package = event.get("evidence_package") if isinstance(event.get("evidence_package"), dict) else {}
    sources = package.get("sources") if isinstance(package.get("sources"), dict) else {}
    catalog = []
    for name, source in sources.items():
        if not isinstance(source, dict):
            continue
        data = source.get("data") if isinstance(source.get("data"), dict) else {}
        item = {
            "name": name,
            "title": EVIDENCE_TITLES.get(name, name),
            "status": _source_status(source),
            "record_count": int(source.get("record_count") or 0),
            "summary": _text(source.get("summary"), 300),
            "coverage": {},
        }
        if source.get("evidence_state"):
            item["evidence_state"] = source["evidence_state"]
        if isinstance(data, dict):
            for key in ("parameter_count", "abnormal_count", "normal_parameter_count", "normal_record_count"):
                value = data.get(key)
                if value is not None:
                    item["coverage"][key] = value
        for key in (
            "station_codes", "scope", "district_name", "failures", "gaps",
            "city_name", "valid_station_count", "missing_station_count",
            "start_time", "end_time", "unit", "data_type", "granularity",
        ):
            if data.get(key) not in (None, "", [], {}):
                item["coverage"][key] = data.get(key)
        catalog.append(item)
    covered = {item["name"] for item in catalog}
    gaps = []
    for name in sorted(NEVER_INFER_SOURCES - covered):
        gaps.append({
            "source": name,
            "status": "not_connected",
            "note": ABSENT_SOURCE_NOTES.get(
                name, f"{EVIDENCE_TITLES.get(name, name)}未接入或本次无结果。"
            ),
        })
    for item in catalog:
        if item["name"] in NEVER_INFER_SOURCES and item["status"] in {"empty", "failed", "not_connected"}:
            gaps.append({
                "source": item["name"],
                "status": item["status"],
                "note": ABSENT_SOURCE_NOTES.get(
                    item["name"],
                    f"{EVIDENCE_TITLES.get(item['name'], item['name'])}为空/未接入/读取失败。"
                ),
            })
        if item["status"] == "failed":
            gaps.append({"source": item["name"], "status": "failed", "note": "该来源本次读取失败，不能当作反证。"})
        elif item["status"] == "truncated":
            gaps.append({"source": item["name"], "status": "truncated", "note": "该来源只返回部分记录，覆盖不完整。"})
        elif item["status"] == "not_connected":
            gaps.append({"source": item["name"], "status": "not_connected", "note": "该来源未接入或无可用结果，不能推断其内容。"})
    return {
        "available": bool(sources),
        "persisted_path": package.get("persisted_path"),
        "event_window": {
            "start": event.get("event_start_time"),
            "latest": event.get("latest_occurrence_time"),
        },
        "station": {
            "site_name": event.get("site_name"),
            "site_id": event.get("site_id"),
        },
        "sources": catalog[:MAX_EVIDENCE_ITEMS],
        "gaps": gaps[:MAX_EVIDENCE_ITEMS],
        "limit": limit,
    }


def _bounded_source(name: str, source: dict[str, Any], limit: int) -> dict[str, Any]:
    data = source.get("data") if isinstance(source.get("data"), dict) else source.get("data")
    if isinstance(data, dict):
        bounded = {}
        for key, value in data.items():
            if isinstance(value, list):
                bounded[key] = value[:limit]
                if len(value) > limit:
                    bounded[f"{key}_omitted"] = len(value) - limit
            else:
                bounded[key] = value
        data = bounded
    elif isinstance(data, list):
        data = data[:limit]
    return {
        "source": name,
        "status": _source_status(source),
        "record_count": int(source.get("record_count") or 0),
        "summary": _text(source.get("summary"), 300),
        "data": data,
    }


def _source_answer(event, data, name, version, offset, limit):
    """来源查询不再附带研判全文；摘要即使独立显示也包含取数口径。"""
    from app.services.jiangsu_smart_event_presence import parse_time

    detail = data.get("evidence_detail")
    selected = data.get("selected_version") or {}
    historical = version is not None and not selected.get("is_current")
    package = {} if historical else event.get("evidence_package") or {}
    window = (package.get("time_windows") or {}).get("day")
    result = {key: data[key] for key in ("notes", "refresh_required", "page_version", "current_version",
                                        "evidence_traceable", "evidence_detail")}
    result["selected_version"] = {"version": selected.get("version")} if selected else None
    status = detail["status"] if detail else "unavailable"
    count = returned = None
    first = last = next_offset = None
    if detail:
        payload = detail.get("data")
        rows = payload.get("list") if isinstance(payload, dict) else payload
        if isinstance(rows, list) and (rows or status in {"success", "empty"}):
            field = {"door": "eventTime", "video": "captured_at", "compliance": "createTime"}[name]
            times = [parse_time(row.get(field)) for row in rows if isinstance(row, dict)]
            valid = [at for at in times if at]
            if valid:
                first, last = min(valid).isoformat(), max(valid).isoformat()
            if status in {"success", "empty", "truncated", "partial"} or rows:
                count = max(len(rows), detail.get("record_count") or 0)
                if rows and status == "empty":
                    status = "success"
                start = max(0, int(offset))
                page = rows[start:start + min(limit, 8)]
                returned = len(page)
                if start + returned < len(rows):
                    next_offset = start + returned
                detail["data"] = {**payload, "list": page} if isinstance(payload, dict) else page
        elif status == "empty":
            count = returned = 0
        detail.update(status=status, record_count=count)
    meta = {"event_id": event["event_id"], "site_name": event.get("site_name"), "source": name,
            "version": version if historical else data.get("current_version"), "status": status,
            "scope": "历史版本" if historical else "当前证据包（事件自然日）", "window": window,
            "collected_at": package.get("collected_at"), "total_count": count,
            "returned_count": returned, "next_offset": next_offset, "first": first, "last": last}
    version_label = f"v{meta['version']}" if meta['version'] is not None else "版本未登记"
    summary = (f"{meta['event_id']} {meta['site_name'] or ''} {meta['scope']} {version_label} {name}：{status}；"
               + (f"共{count}条，本页{returned}条" if count is not None else "记录数未知，不得报零"))
    if first:
        summary += f"；记录首末 {first} 至 {last}（不表示持续在场）"
    if status in {"truncated", "partial"}:
        summary += "；来源仅部分覆盖，数量为已知数"
    if next_offset is not None:
        summary += f"；按需续查 offset={next_offset}"
    return {"status": "success", "success": True, "summary": summary, "data": {"query_meta": meta, **result}}


def _review_of(record: dict[str, Any] | None) -> dict[str, Any] | None:
    if not record:
        return None
    review = {key: record.get(key) for key in REVIEW_SUMMARY_FIELDS if record.get(key) not in (None, "", [])}
    review["comment"] = _text(record.get("comment"), MAX_REVIEW_TEXT_CHARS) or None
    review["summary"] = _text(record.get("summary"), MAX_REVIEW_TEXT_CHARS) or None
    sections = []
    for section in record.get("sections") or []:
        if not isinstance(section, dict):
            continue
        fields = [
            {"label": field.get("label") or field.get("key"), "value": _text(field.get("value"), MAX_REVIEW_TEXT_CHARS)}
            for field in (section.get("fields") or [])[:MAX_SECTION_FIELDS]
            if isinstance(field, dict) and (field.get("value") or "").strip()
        ]
        sections.append({"title": section.get("title"), "fields": fields})
    review["sections"] = sections
    review["checks"] = [
        {
            "name": check.get("name") or check.get("label") or check.get("key"),
            "result": check.get("result") or check.get("status"),
            "detail": _text(check.get("basis") or check.get("detail") or check.get("note"), MAX_REVIEW_TEXT_CHARS) or None,
            **({"missing_evidence": check["missing_evidence"]} if check.get("missing_evidence") else {}),
        }
        for check in (record.get("checks") or [])[:MAX_CHECKS]
        if isinstance(check, dict)
    ]
    evidence = []
    for item in record.get("evidence") or []:
        if isinstance(item, dict):
            evidence.append({"label": item.get("label") or item.get("title"), "path": item.get("path")})
        elif isinstance(item, str):
            evidence.append({"path": item})
    review["evidence"] = evidence
    review["data_impact"] = [
        item for item in record.get("data_impact") or [] if isinstance(item, dict)
    ]
    human = record.get("human_decision") if isinstance(record.get("human_decision"), dict) else None
    review["human_decision"] = (
        {
            "action": human.get("action"),
            "comment": _text(human.get("comment"), MAX_REVIEW_TEXT_CHARS) or None,
            "actor": (human.get("actor") or {}).get("username"),
            "occurred_at": human.get("occurred_at"),
        }
        if human
        else None
    )
    return review


def _content_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    return ""


def _tool_call_of(message: dict[str, Any]) -> str:
    data = message.get("data") if isinstance(message.get("data"), dict) else {}
    name = data.get("tool_name") or data.get("name") or ""
    arguments = data.get("arguments") or data.get("input") or {}
    if not name:
        return ""
    line = arguments if isinstance(arguments, str) else str(arguments)
    return f"{name} {_text(line, MAX_STEP_ARGS_CHARS)}".strip()


def summarize_process(messages: list[dict[str, Any]]) -> list[str]:
    """把执行会话压成可读的步骤：任务指令开头、各轮最终回答、工具调用名与一行参数。"""
    steps: list[str] = []
    task_head_done = False
    for message in messages:
        if len(steps) >= MAX_PROCESS_STEPS:
            steps.append("（过程较长，以下略；完整记录见对话记录页签）")
            break
        if not isinstance(message, dict):
            continue
        kind = str(message.get("type") or message.get("role") or "").lower()
        if kind == "user":
            text = _text(_content_text(message), MAX_TASK_HEAD_CHARS)
            if text and not task_head_done:
                steps.append(f"任务指令：{text}")
                task_head_done = True
            continue
        if kind == "tool_use":
            call = _tool_call_of(message)
            if call:
                steps.append(f"调用工具：{call}")
            continue
        if kind in {"final", "assistant"}:
            text = _text(_content_text(message), MAX_CONCLUSION_CHARS)
            if text:
                steps.append(f"回答：{text}")
    return steps


class JiangsuEventJudgmentTool(LLMTool):
    wants_context = True

    def __init__(self) -> None:
        super().__init__(
            name="jiangsu_fetch_event_judgment",
            description="按事件 ID 取江苏智能事件的研判结论、人工审核记录与研判过程摘要。只读。",
            category=ToolCategory.QUERY,
            function_schema={
                "name": "jiangsu_fetch_event_judgment",
                "description": (
                    "按 event_id 读取智能事件的研判结论、审核记录、历史审核版本、证据目录与（可选）执行过程摘要。"
                    "工作台对话浮窗会在每轮带上 work_item（含 subject_id 即 event_id），用户问“这个事件为什么这样判”"
                    "“研判依据是什么”“上一轮结论是什么”“视频/门禁有没有结果”时先调本工具，不要凭上下文里的工作项事实推断。"
                    "event_id 取 work_item.subject_id 或事件中心返回的事件 ID，不要让用户提供。"
                    "证据目录区分成功、空结果、部分缺失、失败和未接入；视频与门禁缺失时明确说明，不推断画面或到场。"
                    "过程取不到时其余段照常返回，回答时说明过程不可追溯即可。本工具只读，不能修改事件或提交审核。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "event_id": {"type": "string", "description": "事件 ID，取自当前工作项或事件中心"},
                        "include_process": {
                            "type": "boolean",
                            "description": "是否附带产出本次审核的执行过程摘要，默认 true；只要结论时传 false",
                        },
                        "review_version": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "要读取的审核历史版本；省略时读当前版本",
                        },
                        "include_versions": {
                            "type": "boolean",
                            "description": "是否返回全部审核版本列表，默认 true",
                        },
                        "include_diff": {
                            "type": "boolean",
                            "description": "是否返回所选版本与上一版本的差异，默认在指定版本时为 true",
                        },
                        "include_evidence": {
                            "type": "boolean",
                            "description": "是否返回证据目录与缺口，默认 true",
                        },
                        "evidence_source": {
                            "type": "string",
                            "description": "需要读取明细的证据来源名，如 weather、comparison、door、video、qc_history",
                        },
                        "offset": {"type": "integer", "minimum": 0, "description": "门禁、安防或工单明细起始行，默认0，每页最多8条"},
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 1000,
                            "description": "证据明细的最大条数，默认 200",
                        },
                    },
                    "required": ["event_id"],
                },
            },
        )

    async def execute(
        self,
        event_id: str,
        include_process: bool = True,
        review_version: int | None = None,
        include_versions: bool = True,
        include_diff: bool | None = None,
        include_evidence: bool = True,
        evidence_source: str | None = None,
        limit: int = 200,
        offset: int = 0,
        context=None,
        **_: Any,
    ) -> dict[str, Any]:
        event_id = str(event_id or "").strip()
        if not event_id:
            return {"status": "failed", "success": False, "summary": "需要 event_id，取自当前工作项或事件中心。"}
        metadata = getattr(context, "runtime_metadata", {}) or {}
        trusted_item = metadata.get("work_item") if isinstance(metadata.get("work_item"), dict) else {}
        trusted_subject = str(trusted_item.get("subject_id") or "").strip()
        if trusted_subject and trusted_subject != event_id:
            return {
                "status": "failed", "success": False,
                "summary": (
                    f"当前工作项是事件 {trusted_subject}，不能读取事件 {event_id}；"
                    "切换事件后必须按当前事件重新取证。"
                ),
            }

        from app.services.jiangsu_smart_event import JiangsuSmartEventService

        event = await JiangsuSmartEventService().get_event(event_id)
        if event is None:
            return {"status": "failed", "success": False, "summary": f"未找到事件 {event_id}。"}

        data: dict[str, Any] = {
            "judgment": _judgment_of(event),
            "judgment_history": _history_of(event),
            "review": None,
            "review_versions": [],
            "selected_version": None,
            "review_diff": None,
            "evidence": None,
            "evidence_detail": None,
            "evidence_traceable": None,
            "page_version": None,
            "current_version": None,
            "refresh_required": False,
            "process": [],
            "process_note": None,
            "notes": [],
        }
        review_id = str(event.get("review_id") or "").strip()
        record: dict[str, Any] | None = None
        selected_full: dict[str, Any] | None = None
        if review_id:
            from app.services import task_review

            # load_review 是同步函数（内部可能走 run_db），在 async 里必须落到线程。
            record = await asyncio.to_thread(task_review.load_review, review_id)
            data["review"] = _review_of(record)
            if record:
                data["current_version"] = record.get("version")
                # 完整记录按版本索引：历史条目本身就是不可变的完整版本记录。
                history_full = [
                    item for item in record.get("history") or [] if isinstance(item, dict)
                ]
                version_records = {int(item.get("version") or 0): item
                                   for item in (*reversed(history_full), record)}
                if include_versions:
                    data["review_versions"] = _review_versions(record)
                target_full = record
                if review_version is not None:
                    target_full = version_records.get(int(review_version))
                    if target_full is None:
                        data["notes"].append(
                            f"审核记录中没有版本 {review_version}；历史可能已截断，未用当前版本替代。"
                        )
                if target_full is not None:
                    selected_full = target_full
                    data["selected_version"] = _review_version_entry(
                        target_full, is_current=target_full is record
                    )
                    versions = _review_versions(record)
                    # 默认给出与上一版的差异：这是"上一版为什么退回、这版改了什么"的关键依据。
                    provide_diff = (
                        include_diff if include_diff is not None
                        else (review_version is not None or len(versions) > 1)
                    )
                    if provide_diff:
                        current_version = int(target_full.get("version") or 0)
                        position = next(
                            (index for index, item in enumerate(versions)
                             if int(item.get("version") or 0) == current_version),
                            None,
                        )
                        previous = (
                            versions[position - 1] if position is not None and position > 0 else None
                        )
                        data["review_diff"] = _review_diff(target_full, previous)
                        if previous is None:
                            data["notes"].append("所选版本没有更早的历史版本，无法列出差异。")
        if record is None:
            data["notes"].append("该事件暂无正式审核记录；不能把历史对话或上一轮研判当作当前审核结论。")

        # 页面停留版本 vs 服务端版本：落后即要求刷新，旧页暂停草稿带入。
        trusted_view = trusted_item.get("view") if isinstance(trusted_item.get("view"), dict) else {}
        version_parts = str(trusted_view.get("version") or "").split(":")
        page_review_id = page_version = None
        if len(version_parts) == 3 and version_parts[1].isdigit():
            page_review_id, page_version = version_parts[0], int(version_parts[1])
        if record:
            data["page_version"] = page_version
            stale = (
                (trusted_subject == event_id and page_review_id
                 and page_review_id != str(record.get("review_id")))
                or bool(page_version and record.get("version")
                        and page_version != record.get("version"))
            )
            if stale:
                data["refresh_required"] = True
                data["notes"].append(
                    "页面停留的审核版本落后于服务端当前版本；旧页暂停草稿带入，"
                    "请刷新工作台后继续（历史版本仍可只读查看）。"
                )

        evidence_limit = max(1, min(int(limit or 200), 1000))
        selected_is_current = bool(record) and selected_full is record
        focused = evidence_source in {"door", "video", "compliance"}
        if include_evidence and not focused:
            data["evidence"] = _evidence_catalog(event, evidence_limit)
            if selected_full is not None:
                data["evidence"]["version_scope"] = {
                    "selected_version": selected_full.get("version"),
                    "is_current": selected_is_current,
                    "catalog": "current_version" if selected_is_current else "current_package",
                }
                if not selected_is_current:
                    data["notes"].append(
                        "证据目录、导读入口与摘要均属当前证据包；"
                        "所选历史版本以其记录登记的不可变证据引用为准。"
                    )
            if not data["evidence"]["available"]:
                data["notes"].append(
                    "该事件没有可定位的证据包；视频、门禁、气象等来源均无法核实，不得推断其内容。"
                )
        if evidence_source and review_version is not None and selected_full is None:
            # 显式指定版本但查不到：返回缺口，禁止落入当前证据包分支。
            data["evidence_traceable"] = False
            data["notes"].append(
                f"指定的审核版本 v{review_version} 不存在或历史已截断；"
                f"证据来源 {evidence_source} 无法按该版本核实，不使用当前证据包替代。"
            )
        elif evidence_source and selected_full is not None and not selected_is_current:
            # 历史版本只按该版本记录登记的不可变证据引用解析；不可定位时如实返回缺口，
            # 绝不静默使用当前证据包替代。
            data["evidence_detail"], data["evidence_traceable"] = await self._read_version_evidence(
                selected_full, evidence_source, 1000 if focused else evidence_limit
            )
            if data["evidence_traceable"] is False:
                data["notes"].append(
                    f"所选版本 v{selected_full.get('version')} 的原始证据 {evidence_source} 不可定位；"
                    "已如实返回缺口，不使用当前证据包替代。"
                )
            if include_evidence and not focused:
                data["notes"].append(
                    "上方证据目录来自当前证据包；所选历史版本以上述按版本解析的证据为准。"
                )
        elif evidence_source:
            package = event.get("evidence_package") if isinstance(event.get("evidence_package"), dict) else {}
            sources = package.get("sources") if isinstance(package.get("sources"), dict) else {}
            source = sources.get(evidence_source)
            if not isinstance(source, dict):
                data["notes"].append(
                    f"证据来源 {evidence_source} 未接入或本次无结果；"
                    "视频/门禁不得推断，其他来源只能记为证据缺口。"
                )
            else:
                data["evidence_detail"] = _bounded_source(evidence_source, source, 1000 if focused else evidence_limit)
                if selected_full is not None:
                    data["evidence_traceable"] = True

        if focused:
            return _source_answer(event, data, evidence_source, review_version, offset, evidence_limit)

        from app.services.jiangsu_smart_event_brief import judgment_brief, render_judgment_brief, round_ledger

        data["judgment_brief"] = render_judgment_brief(judgment_brief(record)) if record else None
        data["round_ledger"] = round_ledger(event)
        package = event.get("evidence_package") or {}
        package_ref = package.get("persisted_path")
        if package_ref:
            from app.services.jiangsu_smart_event_digest import ENTRY_NAME, PAGE_SUFFIX
            from app.utils.path_config import format_agent_path, resolve_agent_path

            entry = resolve_agent_path(package_ref).parent / f"{ENTRY_NAME}{PAGE_SUFFIX}"
            data["evidence_entry_path"] = format_agent_path(entry) if await asyncio.to_thread(entry.is_file) else None
        if include_process and selected_full is not None:
            data["process"], data["process_note"] = await self._load_process(selected_full)

        summary = self._summary_text(event_id, data)
        return {"status": "success", "success": True, "data": data, "summary": summary}

    @staticmethod
    async def _read_version_evidence(record: dict[str, Any], source_name: str, limit: int):
        """按所选版本记录登记的不可变引用读取证据；不可定位返回缺口。"""
        from app.utils.path_config import get_data_registry, is_path_within, resolve_agent_path

        ref_item = None
        for item in record.get("evidence") or []:
            if isinstance(item, dict) and str(item.get("path") or "").endswith(f"{source_name}.json"):
                ref_item = item
                break
        if ref_item is None:
            return None, False
        try:
            path = resolve_agent_path(str(ref_item.get("path")))
        except (OSError, ValueError):
            return None, False
        if not is_path_within(path, [get_data_registry()]) or not path.is_file():
            return None, False

        def _load():
            import json as _json

            return _json.loads(path.read_text(encoding="utf-8"))

        try:
            payload = await asyncio.to_thread(_load)
        except (OSError, ValueError):
            return None, False
        payload = payload if isinstance(payload, dict) else {}
        data = payload.get("data")
        detail = _bounded_source(
            source_name,
            {"data": data if data is not None else {}, **{k: v for k, v in payload.items() if k != "data"}},
            limit,
        )
        detail["from_version"] = record.get("version")
        detail["path"] = str(ref_item.get("path"))
        return detail, True

    async def _load_process(self, record: dict[str, Any]) -> tuple[list[str], str | None]:
        from app.services.task_review import resolve_review_conversation_session_id

        try:
            session_id = await resolve_review_conversation_session_id(record)
        except Exception as cause:  # 过程取不到不影响结论与审核记录
            return [], f"解析执行会话失败：{cause}"
        if not session_id:
            return [], "本次审核没有可追溯的执行会话（执行记录可能已清理或为手工提交）。"
        from app.db.session_repository import SessionRepository

        try:
            session = await SessionRepository().get_session_with_messages(session_id, include_artifacts=False)
        except Exception as cause:
            return [], f"读取执行会话失败：{cause}"
        if not session:
            return [], "执行会话已不存在，过程无法追溯。"
        steps = summarize_process(session.get("conversation_history") or [])
        return steps, None

    @staticmethod
    def _summary_text(event_id: str, data: dict[str, Any]) -> str:
        judgment = data["judgment"]
        parts = [f"已读取事件 {event_id} 的研判结论"]
        if judgment.get("ai_event_type"):
            parts.append(f"（{judgment['ai_event_type']}，{judgment.get('ai_suggested_level') or '未定级'}）")
        if data["judgment_history"]:
            parts.append(f"，另有 {len(data['judgment_history'])} 轮历史结论")
        parts.append("；" + ("附审核记录" if data["review"] else "暂无审核记录"))
        if data.get("review_versions"):
            parts.append(f"，共 {len(data['review_versions'])} 个审核版本")
        if data.get("review_diff"):
            parts.append(f"，版本差异 {len(data['review_diff'].get('changes') or [])} 处")
        if data.get("evidence"):
            gaps = len(data["evidence"].get("gaps") or [])
            parts.append(f"，证据来源 {len(data['evidence'].get('sources') or [])} 个"
                         + (f"、缺口 {gaps} 项" if gaps else ""))
        if data["process"]:
            parts.append(f"，过程摘要 {len(data['process'])} 步")
        elif data["process_note"]:
            parts.append(f"，过程不可用：{data['process_note']}")
        return "".join(parts) + "。"
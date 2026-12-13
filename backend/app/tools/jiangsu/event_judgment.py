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
    "video": "视频线索画面",
}
# 这些来源即使缺失也必须显式说明未接入/无结果，不能用推断补齐。
NEVER_INFER_SOURCES = {"video", "door"}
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
    status = str(source.get("status") or "").strip().lower()
    count = int(source.get("record_count") or 0)
    if source.get("truncated") or source.get("partial"):
        return "truncated"
    if status in {"failed", "error", "unavailable"}:
        return "failed"
    if status in {"not_connected", "not_supported", "disabled"}:
        return "not_connected"
    if status in {"empty", "skipped"}:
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
            "note": (
                "视频结果未接入或本次无结果；不得推断画面内容。"
                if name == "video" else
                "门禁记录未接入或本次无结果；无门禁记录不等于无人到场。"
            ),
        })
    for item in catalog:
        if item["name"] in NEVER_INFER_SOURCES and item["status"] in {"empty", "failed", "not_connected"}:
            gaps.append({
                "source": item["name"],
                "status": item["status"],
                "note": (
                    "视频结果为空/未接入/读取失败；不得推断画面内容。"
                    if item["name"] == "video" else
                    "门禁记录为空/未接入/读取失败；无记录不等于无人到场。"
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
        **_: Any,
    ) -> dict[str, Any]:
        event_id = str(event_id or "").strip()
        if not event_id:
            return {"status": "failed", "success": False, "summary": "需要 event_id，取自当前工作项或事件中心。"}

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
            "process": [],
            "process_note": None,
            "notes": [],
        }
        review_id = str(event.get("review_id") or "").strip()
        record: dict[str, Any] | None = None
        if review_id:
            from app.services import task_review

            # load_review 是同步函数（内部可能走 run_db），在 async 里必须落到线程。
            record = await asyncio.to_thread(task_review.load_review, review_id)
            data["review"] = _review_of(record)
            if record and include_versions:
                data["review_versions"] = _review_versions(record)
            if record:
                target = record
                versions = _review_versions(record)
                if review_version is not None:
                    target = next(
                        (item for item in versions if int(item.get("version") or 0) == int(review_version)),
                        None,
                    )
                    if target is None:
                        data["notes"].append(
                            f"审核记录中没有版本 {review_version}；历史可能已截断，未用当前版本替代。"
                        )
                        target = None
                if target is not None:
                    data["selected_version"] = target
                    # 默认给出与上一版的差异：这是"上一版为什么退回、这版改了什么"的关键依据。
                    provide_diff = (
                        include_diff if include_diff is not None
                        else (review_version is not None or len(versions) > 1)
                    )
                    if provide_diff:
                        ordered = versions
                        current_version = int(target.get("version") or 0)
                        position = next(
                            (index for index, item in enumerate(ordered)
                             if int(item.get("version") or 0) == current_version),
                            None,
                        )
                        previous = (
                            ordered[position - 1] if position is not None and position > 0 else None
                        )
                        data["review_diff"] = _review_diff(target, previous)
                        if previous is None:
                            data["notes"].append("所选版本没有更早的历史版本，无法列出差异。")
        if record is None:
            data["notes"].append("该事件暂无正式审核记录；不能把历史对话或上一轮研判当作当前审核结论。")

        evidence_limit = max(1, min(int(limit or 200), 1000))
        if include_evidence:
            data["evidence"] = _evidence_catalog(event, evidence_limit)
            if not data["evidence"]["available"]:
                data["notes"].append(
                    "该事件没有可定位的证据包；视频、门禁、气象等来源均无法核实，不得推断其内容。"
                )
        if evidence_source:
            package = event.get("evidence_package") if isinstance(event.get("evidence_package"), dict) else {}
            sources = package.get("sources") if isinstance(package.get("sources"), dict) else {}
            source = sources.get(evidence_source)
            if not isinstance(source, dict):
                data["notes"].append(
                    f"证据来源 {evidence_source} 未接入或本次无结果；"
                    "视频/门禁不得推断，其他来源只能记为证据缺口。"
                )
            else:
                data["evidence_detail"] = _bounded_source(evidence_source, source, evidence_limit)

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
        if include_process and record:
            data["process"], data["process_note"] = await self._load_process(record)

        summary = self._summary_text(event_id, data)
        return {"status": "success", "success": True, "data": data, "summary": summary}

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
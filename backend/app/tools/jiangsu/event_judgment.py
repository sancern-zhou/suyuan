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
    "updated_at",
)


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
                    "按 event_id 读取智能事件的研判结论、审核记录与（可选）产出本次审核的执行过程。"
                    "工作台对话浮窗会在每轮带上 work_item（含 subject_id 即 event_id），用户问“这个事件为什么这样判”"
                    "“研判依据是什么”“上一轮结论是什么”时先调本工具，不要凭上下文里的工作项事实推断。"
                    "event_id 取 work_item.subject_id 或事件中心返回的事件 ID，不要让用户提供。"
                    "过程取不到时其余两段照常返回，回答时说明过程不可追溯即可。本工具只读，不能修改事件或提交审核。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "event_id": {"type": "string", "description": "事件 ID，取自当前工作项或事件中心"},
                        "include_process": {
                            "type": "boolean",
                            "description": "是否附带产出本次审核的执行过程摘要，默认 true；只要结论时传 false",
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
            "process": [],
            "process_note": None,
        }
        review_id = str(event.get("review_id") or "").strip()
        record: dict[str, Any] | None = None
        if review_id:
            from app.services import task_review

            # load_review 是同步函数（内部可能走 run_db），在 async 里必须落到线程。
            record = await asyncio.to_thread(task_review.load_review, review_id)
            data["review"] = _review_of(record)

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
        if data["process"]:
            parts.append(f"，过程摘要 {len(data['process'])} 步")
        elif data["process_note"]:
            parts.append(f"，过程不可用：{data['process_note']}")
        return "".join(parts) + "。"
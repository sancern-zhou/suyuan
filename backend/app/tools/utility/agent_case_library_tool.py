"""Agent-managed case library tool."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4
from contextvars import ContextVar

from app.agent.memory.agent_case_library import AgentCaseLibrary
from app.tools.base.tool_interface import LLMTool, ToolCategory

_case_context: ContextVar[str | None] = ContextVar(
    "agent_case_library_context", default=None
)


class AgentCaseLibraryTool(LLMTool):
    """Let an Agent decide which feedback-derived cases to record and reuse."""


    def __init__(self) -> None:
        super().__init__(
            name="agent_case_library",
            description="Search or record reusable cases for the current Agent mode.",
            category=ToolCategory.TASK_MANAGEMENT,
            function_schema={
                "name": "agent_case_library",
                "description": (
                    "由 Agent 主动检索或记录当前模式的案例库；"
                    "仅沉淀经用户反馈确认的判定型案例（用户真实判定 + 下次遇到什么证据如何判定），"
                    "任务流程与报告生成步骤不入库。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["search", "record"]},
                        "scenario": {
                            "type": "string",
                            "description": "案例场景标识；工单审核案例固定传 ops_work_order_audit。",
                        },
                        "query": {"type": "string", "description": "检索关键词。"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 10},
                        "title": {
                            "type": "string",
                            "description": "案例标题，须指向具体判定对象（规则/字段/证据类型），不用流水式标题。",
                        },
                        "user_feedback": {
                            "type": "string",
                            "description": "用户本轮真实判定与原话理由摘要；未附理由时如实注明，不得用流程描述替代。",
                        },
                        "lesson": {
                            "type": "string",
                            "description": "下次遇到什么证据应如何判定的判定经验，写明规则/字段/设备依据。",
                        },
                        "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 20},
                        "source_refs": {
                            "type": "array",
                            "items": {"type": "string"},
                            "maxItems": 20,
                        },
                    },
                    "required": ["action"],
                },
            },
            version="1.0.0",
            requires_context=False,
        )

    @classmethod
    def set_case_context(cls, mode: str) -> None:
        _case_context.set(mode)

    @classmethod
    def clear_case_context(cls) -> None:
        _case_context.set(None)

    async def execute(
        self,
        action: str,
        scenario: str = "",
        query: str = "",
        limit: int = 10,
        title: str = "",
        user_feedback: str = "",
        lesson: str = "",
        tags: list[str] | None = None,
        source_refs: list[str] | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        mode = _case_context.get()
        if not mode:
            return {"success": False, "error": "case_library_context_missing"}
        library = AgentCaseLibrary(mode)
        if action == "search":
            cases = library.search(query=query, scenario=scenario, limit=limit)
            return {
                "success": True,
                "mode": mode,
                "cases": cases,
                "match_count": len(cases),
                "total_cases": library.count(),
            }
        if action != "record":
            return {"success": False, "error": "invalid_case_library_action"}
        if not title.strip() or not lesson.strip():
            return {"success": False, "error": "case_title_and_lesson_required"}
        record = {
            "case_id": f"case_{uuid4().hex}",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "mode": mode,
            "scenario": scenario.strip() or "generic",
            "title": title.strip()[:500],
            "user_feedback": user_feedback.strip()[:4000],
            "lesson": lesson.strip()[:4000],
            "tags": [
                str(tag).strip()[:120]
                for tag in (tags or [])
                if str(tag).strip()
            ][:20],
            "source_refs": [
                str(ref).strip()[:1000]
                for ref in (source_refs or [])
                if str(ref).strip()
            ][:20],
        }
        library.append(record)
        return {
            "success": True,
            "case_id": record["case_id"],
            "mode": mode,
            "total_cases": library.count(),
            "summary": f"案例已记录：{record['title']}",
        }

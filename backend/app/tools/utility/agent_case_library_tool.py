"""Agent-managed case library tool."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from app.agent.memory.agent_case_library import AgentCaseLibrary
from app.agent.memory.memory_paths import USER_SCOPED_MEMORY_MODES
from app.tools.base.tool_interface import LLMTool, ToolCategory


def case_library_mode(context: Any) -> str | None:
    """Mode whose case library this run reads or writes; ``None`` means it has none.

    A memory-carrying run uses its own scope's mode. The consolidator runs without
    memory of its own, so the scope on its context is the target bound by the caller.
    Memory-less runs (scheduled tasks, sub-agents) fall back to their runtime mode.
    The library is shared inside a mode, so user-scoped scopes have no case library,
    and the consolidator's own mode never becomes a target.
    """
    scope = getattr(context, "memory_scope", None)
    if scope is not None and scope.user_id is not None:
        return None
    mode = (
        scope.mode if scope is not None
        else getattr(context, "runtime_mode", None)
    )
    if not mode or mode in USER_SCOPED_MEMORY_MODES or mode == "memory_consolidator":
        return None
    return mode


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
        # 供 adapter 以 kwargs 注入 ExecutionContext：目标模式取自运行上下文。
        self.wants_context = True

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
        context: Any = None,
        **_: Any,
    ) -> dict[str, Any]:
        mode = case_library_mode(context)
        if not mode:
            if getattr(getattr(context, "memory_scope", None), "user_id", None):
                # 整合器对用户隔离范围（助手、备考）运行时可能按提示词来查案例库：
                # 明确告知这里不需要，避免它换个动作原地重试。
                return {
                    "success": False,
                    "error": "用户隔离的记忆范围没有案例库（案例库按模式共享），本次运行无需检索或记录案例",
                }
            return {"success": False, "error": "case_library_context_missing"}

        # 读取与追加都是整文件 IO 且要等文件锁：放线程里执行，不占事件循环。
        if action == "search":
            def _search() -> dict[str, Any]:
                library = AgentCaseLibrary(mode)
                cases = library.search(query=query, scenario=scenario, limit=limit)
                return {
                    "success": True,
                    "mode": mode,
                    "cases": cases,
                    "match_count": len(cases),
                    "total_cases": library.count(),
                }

            return await asyncio.to_thread(_search)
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

        def _record() -> dict[str, Any]:
            library = AgentCaseLibrary(mode)
            library.append(record)
            return {
                "success": True,
                "case_id": record["case_id"],
                "mode": mode,
                "total_cases": library.count(),
                "summary": f"案例已记录：{record['title']}",
            }

        return await asyncio.to_thread(_record)

"""Agent-managed case library tool."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from app.agent.memory.agent_case_library import CASE_LIBRARY_WRITER_STAMP, AgentCaseLibrary
from app.agent.memory.memory_paths import USER_SCOPED_MEMORY_MODES
from app.tools.base.tool_interface import LLMTool, ToolCategory


def case_library_mode(context: Any) -> str | None:
    """Mode whose case library this run reads or writes; ``None`` means it has none.

    A memory-carrying run uses its own scope's mode. The consolidator runs without
    memory of its own, so the scope on its context is the target bound by the caller.
    Memory-less runs (scheduled tasks, sub-agents) fall back to their runtime mode.
    The library is shared inside a mode, so user-scoped scopes have no case library,
    and the consolidator's own mode never becomes a target.

    Callers may also bind an explicit target through ``runtime_metadata.case_library_mode``:
    custom-mode runs have no business mode of their own, and without this binding their
    feedback cases would land in ``memory/custom/`` where the business reviewer never
    reads them.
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
    if mode == "custom":
        bound = _bound_case_library_mode(context)
        return bound or mode
    return mode


def _bound_case_library_mode(context: Any) -> str | None:
    """读取调用方绑定的案例库目标模式（仅 custom 运行使用）。"""
    runtime_metadata = getattr(context, "runtime_metadata", None)
    if not isinstance(runtime_metadata, dict):
        return None
    bound = runtime_metadata.get("case_library_mode")
    if not isinstance(bound, str) or not bound.strip():
        return None
    bound = bound.strip()
    if bound in USER_SCOPED_MEMORY_MODES or bound == "memory_consolidator":
        return None
    return bound


def _case_value_rejection(
    *,
    title: str,
    user_feedback: str,
    lesson: str,
    scenario: str,
    existing_titles: list[str],
) -> dict[str, Any] | None:
    """入库价值校验：退回流水账、无用户判定、与既有案例重复的条目。

    案例库只沉淀"用户做过判定 + 下次遇到什么证据如何判"的判定型经验。出现过
    两类无效写入：把审核过程写成案例（"本周审核完成""报告已定稿"），以及同一
    件事两分钟内连写数条（标题仅批次不同）。这里给出具体拒绝原因与改写指引，
    模型下一步就能改对，而不是换措辞重试。
    """
    normalized_title = " ".join(title.split())
    normalized_lesson = " ".join(lesson.split())
    if not normalized_lesson:
        return {
            "reason": "empty_lesson",
            "message": "lesson 为空。案例必须写明“下次遇到什么证据应如何判定”。",
        }

    # 流水式标题：指向批次/报告节点而非判定对象。
    process_markers = (
        "本周审核", "本轮审核", "审核完成", "报告定稿", "报告生成", "重出报告",
        "重新出报告", "完成审核", "处理完成", "任务完成", "本轮任务", "流程",
    )
    if any(marker in normalized_title for marker in process_markers):
        return {
            "reason": "process_title",
            "message": (
                f"标题「{normalized_title}」描述的是审核流程/报告节点，不是判定对象。"
                "请改写成具体判定对象：规则名或 rule_id、表单字段、设备型号、证据类型，"
                "例如“METONE 无采样管温度检查项的判定”。"
            ),
        }

    # 用户判定缺失：user_feedback 只写流程、未体现任何判定。
    feedback = " ".join(user_feedback.split())
    no_feedback_markers = ("无补充说明", "未附理由", "无理由", "未说明理由")
    has_explicit_absence = any(marker in feedback for marker in no_feedback_markers)
    if not feedback and not has_explicit_absence:
        return {
            "reason": "missing_user_feedback",
            "message": (
                "user_feedback 为空。请忠实记录用户本轮的真实判定与原话理由；"
                "用户确实没给理由时，也必须写明“无补充说明”，不能用流程描述替代。"
            ),
        }

    # 重复：与既有案例同标题（归一化后），或标题几乎相同只在批次上不同。
    def _fingerprint(value: str) -> str:
        return "".join(ch for ch in value.casefold() if ch.isalnum())

    title_key = _fingerprint(normalized_title)
    for existing in existing_titles:
        existing_key = _fingerprint(" ".join(str(existing).split()))
        if not existing_key:
            continue
        if title_key == existing_key:
            return {
                "reason": "duplicate_case",
                "message": (
                    f"案例库已有同名案例「{existing}」。同一判定对象的经验请更新既有案例的认知，"
                    "不要重复写入；确属不同判定对象时，请在标题中写明区分依据（规则/字段/设备）。"
                ),
            }
    return None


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
                    # 库内条目来源计数：unstamped>0 表示有绕过本工具的直写。
                    "library_audit": library.audit(),
                }

            return await asyncio.to_thread(_search)
        if action != "record":
            return {"success": False, "error": "invalid_case_library_action"}
        if not title.strip() or not lesson.strip():
            return {"success": False, "error": "case_title_and_lesson_required"}

        def _collect_titles() -> list[str]:
            library = AgentCaseLibrary(mode)
            return [
                str(case.get("title") or "")
                for case in library.search(limit=100)
                if str(case.get("title") or "").strip()
            ]

        existing_titles = await asyncio.to_thread(_collect_titles)
        rejection = _case_value_rejection(
            title=title,
            user_feedback=user_feedback,
            lesson=lesson,
            scenario=scenario,
            existing_titles=existing_titles,
        )
        if rejection is not None:
            return {
                "status": "rejected",
                "success": False,
                "error": rejection["reason"],
                "result": rejection["message"],
                "summary": f"案例未入库（{rejection['reason']}），请按提示改写后重试",
                "data": {"rejected": rejection["reason"], "existing_case_count": len(existing_titles)},
            }

        record = {
            "case_id": f"case_{uuid4().hex}",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "mode": mode,
            "scenario": scenario.strip() or "generic",
            "title": title.strip()[:500],
            "user_feedback": user_feedback.strip()[:4000],
            "lesson": lesson.strip()[:4000],
            "written_by": CASE_LIBRARY_WRITER_STAMP,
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

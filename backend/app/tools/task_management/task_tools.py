"""Whole-snapshot todo tools for the current assistant session."""

from __future__ import annotations

from typing import Any

from app.agent.context.execution_context import ExecutionContext
from app.agent.task.todo_store import (
    InvalidTodoSessionId,
    read_todos,
    replace_todos,
    validate_todos,
)
from app.tools.base import LLMTool, ToolCategory


class TodoReadTool(LLMTool):
    def __init__(self) -> None:
        super().__init__(
            name="todo_read",
            description=(
                "读取当前会话待办清单；仅在复杂多步骤工作确有跟踪价值时使用，"
                "简单查询或一次性任务无需调用。"
            ),
            category=ToolCategory.TASK_MANAGEMENT,
            requires_context=False,
            concurrency_policy="parallel_read",
            function_schema={
                "name": "todo_read",
                "description": "读取当前会话待办清单。续办复杂任务或需要核对进度时使用。简单查询通常无需调用。",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        )
        self.wants_context = True

    async def execute(self, context: ExecutionContext | None = None) -> dict[str, Any]:
        context_error = _validate_tool_context(context)
        if context_error is not None:
            return context_error
        try:
            todos = await read_todos(context.session_id)
        except InvalidTodoSessionId:
            return _invalid_session_error()
        except (OSError, ValueError) as exc:
            return _store_error(exc)
        return {
            "status": "success",
            "success": True,
            "data": {"todos": todos},
            "summary": f"当前会话待办共 {len(todos)} 项。",
        }


class TodoWriteTool(LLMTool):
    def __init__(self) -> None:
        item_schema = {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "待办内容，不能为空。"},
                "status": {
                    "type": "string",
                    "enum": ["pending", "in_progress", "completed"],
                    "description": "状态；仅在该业务事项确实完成后标记 completed。",
                },
                "priority": {
                    "type": "string",
                    "enum": ["high", "medium", "low"],
                    "description": "待办优先级。",
                },
            },
            "required": ["content", "status", "priority"],
            "additionalProperties": False,
        }
        super().__init__(
            name="todo_write",
            description=(
                "整体替换当前会话的待办清单；仅复杂多步骤工作确有跟踪价值时使用，"
                "简单查询或一次性任务无需调用，避免连续调用待办工具。新清单须清除过期旧计划；"
                "真实业务完成后保留 completed 事项，未真正完成不得标为 completed。"
                "建议一次只将一个事项标记为 in_progress，但允许并行事项。"
            ),
            category=ToolCategory.TASK_MANAGEMENT,
            requires_context=False,
            function_schema={
                "name": "todo_write",
                "description": (
                    "整体替换当前会话待办；空数组会清空。仅复杂多步骤工作使用，简单查询无需调用，"
                    "避免连续调用待办工具。清除过期旧计划，真实业务完成后保留 completed 事项，"
                    "未完成不得标记 completed。建议一次只标记一个 in_progress，但不强制。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {"todos": {"type": "array", "items": item_schema}},
                    "required": ["todos"],
                    "additionalProperties": False,
                },
            },
        )
        self.wants_context = True
        self.concurrency_policy = "serial"

    async def execute(
        self,
        todos: list[dict[str, Any]],
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        context_error = _validate_tool_context(context)
        if context_error is not None:
            return context_error
        try:
            validated = validate_todos(todos)
            from app.agent.runtime.cancellation import await_unkillable
            from app.agent.runtime.ownership import run_ownership_registry

            run_id = getattr(getattr(context, "tool_executor", None), "resource_run_id", None)
            owned, old_todos = await run_ownership_registry.execute_if_owner(
                context.session_id,
                run_id,
                lambda: await_unkillable(replace_todos(context.session_id, validated)),
            )
            if not owned:
                return {
                    "status": "failed",
                    "success": False,
                    "error": "stale_run_write_skipped",
                    "data": {"todos": []},
                    "summary": "当前运行已失去会话写入权限，待办清单未更改。",
                }
        except InvalidTodoSessionId:
            return _invalid_session_error()
        except (OSError, ValueError) as exc:
            return _store_error(exc)

        summary = _summarize_todos(validated)
        return {
            "status": "success",
            "success": True,
            "data": {"todos": validated, "oldTodos": old_todos, "summary": summary},
            "summary": (
                f"已整体更新当前会话待办：共 {summary['total']} 项，"
                f"待处理 {summary['pending']} 项，进行中 {summary['inProgress']} 项，"
                f"已完成 {summary['completed']} 项。"
            ),
        }


def _summarize_todos(todos: list[dict[str, str]]) -> dict[str, int]:
    return {
        "total": len(todos),
        "pending": sum(todo["status"] == "pending" for todo in todos),
        "inProgress": sum(todo["status"] == "in_progress" for todo in todos),
        "completed": sum(todo["status"] == "completed" for todo in todos),
    }


_TODO_ALLOWED_MODES = frozenset({
    "assistant",
    "deliberation_meteorology",
    "deliberation_monitoring",
    "deliberation_chemistry",
    "deliberation_reviewer",
})


def _validate_tool_context(context: ExecutionContext | None) -> dict[str, Any] | None:
    if not isinstance(context, ExecutionContext):
        return _context_error()
    session_id = getattr(context, "session_id", None)
    if not isinstance(session_id, str) or not session_id:
        return _context_error()
    # Manual and social/file-helper execution contexts may not carry a mode.
    # If a mode is present, fail closed for professional modes.
    mode = getattr(context, "runtime_mode", None)
    if mode is not None and mode not in _TODO_ALLOWED_MODES:
        return {
            "status": "failed",
            "success": False,
            "data": {"todos": []},
            "summary": "当前运行模式不允许访问待办清单；未更改任何待办。",
        }
    return None


def _invalid_session_error() -> dict[str, Any]:
    return {
        "status": "failed",
        "success": False,
        "data": {"todos": []},
        "summary": "当前会话标识不支持待办快照存储；未更改任何待办。",
    }


def _context_error() -> dict[str, Any]:
    return {
        "status": "failed",
        "success": False,
        "data": {"todos": []},
        "summary": "待办工具需要当前有效的会话上下文；未更改任何待办。",
    }


def _store_error(exc: Exception) -> dict[str, Any]:
    # Keep internal paths and OS details out of model-visible tool results.
    if isinstance(exc, PermissionError):
        message = "待办存储路径未通过安全校验；未更改任何待办。"
    elif isinstance(exc, ValueError):
        message = f"待办数据无效或会话标识不合法：{exc}"
    else:
        message = "无法读取或保存当前会话待办；未更改任何待办。"
    return {"status": "failed", "success": False, "data": {"todos": []}, "summary": message}


# Explicit serial execution is reinforced by the store's atomic read/replace lock.
todo_read_tool = TodoReadTool()
todo_write_tool = TodoWriteTool()

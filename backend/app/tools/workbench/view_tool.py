"""Shared workbench view control tool.

The generic ability to locate nodes, compare nodes, zoom a time window or show
a draft note belongs to the workbench framework, not to one business scenario.
Scenario-specific query commands stay in each project's own tools.

The tool never claims the view changed: it emits a command and registers a
short-lived pending receipt.  The authenticated receipt endpoint resolves it;
the runtime injects the actual outcome before the next model call.
"""

from __future__ import annotations

import re
from typing import Any

from app.agent.runtime.view_receipts import PendingViewRequest, view_receipt_registry
from app.tools.base import LLMTool, ToolCategory

VIEW_TOOL_NAME = "workbench_view"
MAX_NODES = 2
MAX_NOTE_CHARS = 500


def _fail(reason: str) -> dict[str, Any]:
    return {"status": "failed", "success": False, "summary": reason}


def _node_ids(raw_nodes: list) -> list[str]:
    """view.nodes 每行是 ``id | 时间戳 | 标题``，可提交的节点编号只取 `` | `` 之前的部分。"""
    return [str(line).split(" | ", 1)[0] for line in raw_nodes]


def _invalid_nodes_message(submitted: Any, raw_nodes: list) -> str:
    values = submitted if isinstance(submitted, list) else [submitted]
    shown = "、".join(str(value)[:60] for value in values[:3]) or "空"
    sample = "、".join(_node_ids(raw_nodes)[:6])
    tail = " 等。" if len(raw_nodes) > 6 else "。"
    return (
        f"节点编号无效（收到：{shown}）。"
        "请从本轮 work_item.view.nodes 每行第一个 \" | \" 之前的部分选取一至两个节点编号，"
        f"不要传整行、标题或时间戳。可用编号：{sample}{tail}"
    )


def _window_bounds(view: dict) -> tuple[int, int] | None:
    numbers = [int(token) for token in re.findall(r"\d{10,}", str(view.get("window") or ""))]
    return (numbers[0], numbers[1]) if len(numbers) == 2 and numbers[0] < numbers[1] else None


def _trusted_identity(context) -> tuple[str, str, str]:
    metadata = getattr(context, "runtime_metadata", {}) or {}
    session_id = str(getattr(context, "session_id", "") or "")
    run_id = str(metadata.get("run_id") or "")
    user_id = str(metadata.get("authenticated_user_id") or "")
    if not user_id:
        account = metadata.get("authenticated_account")
        if isinstance(account, dict):
            user_id = str(account.get("user_id") or account.get("id") or "")
    return session_id, run_id, user_id


async def prepare_view_command(context, nodes, note, window) -> dict[str, Any]:
    """Build and register a reversible view proposal for the current turn.

    Exposed as a function so the legacy Jiangsu event-workspace tool can keep
    accepting ``command=workbench_view`` without a second implementation.
    """
    metadata = getattr(context, "runtime_metadata", {}) or {}
    item = metadata.get("work_item") or {}
    view = item.get("view") or {}

    if not view or not item.get("subject_id") or metadata.get("scheduled_task") or metadata.get("agent_depth"):
        return _fail("需要用户在当前工作台详情发起协作。")
    if not view.get("following"):
        return _fail("用户已停止跟随，保留文字建议，不能控制视图。")
    nodes = [] if nodes is None else nodes
    raw_nodes = view.get("nodes") or []
    available = set(_node_ids(raw_nodes))
    if not isinstance(nodes, list) or len(nodes) > MAX_NODES or any(
        not isinstance(key, str) or key not in available for key in nodes
    ):
        return _fail(_invalid_nodes_message(nodes, raw_nodes))
    if window is not None and (
        not isinstance(window, list)
        or len(window) != 2
        or any(type(t) is not int for t in window)
        or window[0] >= window[1]
    ):
        return _fail("时间窗须为递增的两个毫秒时间戳。")
    if window is not None:
        bounds = _window_bounds(view)
        if bounds and (window[0] < bounds[0] or window[1] > bounds[1]):
            return _fail(
                f"时间窗超出可用证据范围（{bounds[0]} 至 {bounds[1]} 毫秒）；"
                "请改取该范围内的起止毫秒时间戳。"
            )
    if note is not None and (not isinstance(note, str) or len(note) > MAX_NOTE_CHARS):
        return _fail("意见草稿限 500 字。")
    if not nodes and not window and not (note or "").strip():
        return _fail("至少提供节点、时间窗或意见草稿之一。")

    session_id, run_id, user_id = _trusted_identity(context)
    request_id = view_receipt_registry.new_request_id()
    if session_id and run_id and user_id:
        pending = await view_receipt_registry.pending_for_run(
            run_id, max_iteration=int(getattr(context, "iteration", 0) or 0)
        )
        instance = str(view.get("instance") or "")
        if any(item.instance == instance for item in pending):
            return _fail("上一个视图请求尚未收到页面回执，请先根据回执继续，不要连续下发。")
        registered = await view_receipt_registry.register(
            PendingViewRequest(
                request_id=request_id,
                session_id=session_id,
                run_id=run_id,
                user_id=user_id,
                workbench_id=str(item.get("workbench_id") or ""),
                subject_id=str(item.get("subject_id") or ""),
                review_id=str(item.get("review_id") or ""),
                version=str(view.get("version") or ""),
                instance=instance,
                revision=int(view.get("revision") or 0),
                iteration=int(getattr(context, "iteration", 0) or 0),
            )
        )
        if not registered:
            return _fail("视图回执通道暂不可用，请稍后重试；当前不能确认页面是否已更新。")
        receipt_expected = True
        summary = "已下发视图请求，正在等待页面回执；收到回执前不能声称已定位或已更新。"
    else:
        receipt_expected = False
        summary = "已生成视图请求，但当前运行缺少可核验的用户或运行标识，无法确认页面是否应用。"

    command = {
        "type": "workbench_view",
        "subject": item["subject_id"],
        "request": request_id,
        **{key: view[key] for key in ("instance", "revision", "version")},
        "nodes": nodes,
        "note": (note or "").strip()[:MAX_NOTE_CHARS],
        "window": window,
    }
    return {
        "status": "success",
        "success": True,
        "ui_command": command,
        "data": {
            "ui_command": command,
            "receipt_request_id": request_id,
            "receipt_expected": receipt_expected,
        },
        "summary": summary + " 草稿未经审核，未写业务系统。",
    }


class WorkbenchViewTool(LLMTool):
    wants_context = True

    def __init__(self) -> None:
        super().__init__(
            name=VIEW_TOOL_NAME,
            description=(
                "在当前智能体工作台定位或对照业务节点、调整时间窗、展示意见草稿。"
                "只改变视图，不修改业务记录；未收到页面回执前不得声称已应用。"
            ),
            category=ToolCategory.PLANNING,
            function_schema={
                "name": VIEW_TOOL_NAME,
                "description": (
                    "工作台视图协作：当前 work_item.view 存在时，按视图提供的节点编号定位一至两个节点、"
                    "调整时间窗、展示意见草稿。本轮会等待页面回执，回执结果会出现在下一轮上下文；"
                    "用户改选、停止跟随或版本变化时命令失效。"
                    "该工具只控制视图，不执行审核、反馈、派单或归档，也不能把草稿提交为业务操作。"
                    "业务查询请使用本场景的专用查询工具。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "nodes": {
                            "type": "array",
                            "maxItems": MAX_NODES,
                            "items": {"type": "string"},
                            "description": (
                                "节点编号列表，最多两个；编号取本轮 work_item.view.nodes 每行"
                                "第一个 \" | \" 之前的部分（形如 process:248436、chain:recovered:1796784300000），"
                                "不要传整行、标题或时间戳"
                            ),
                        },
                        "window": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "minItems": 2,
                            "maxItems": 2,
                            "description": "视图起止时间戳（毫秒），须在 work_item.view.window 范围内且递增",
                        },
                        "note": {
                            "type": "string",
                            "maxLength": MAX_NOTE_CHARS,
                            "description": "待人核对的意见或补充请求，最多 500 字；不会自动提交",
                        },
                    },
                    "required": [],
                },
            },
        )

    async def execute(
        self,
        context=None,
        nodes=None,
        note=None,
        window=None,
        **_: Any,
    ) -> dict[str, Any]:
        result = await prepare_view_command(context, nodes, note, window)
        if result.get("success"):
            result.setdefault("metadata", {})["receipt_timeout_note"] = (
                "页面回执超时只表示未确认，不阻塞本轮任务，也不会自动重试。"
            )
        return result

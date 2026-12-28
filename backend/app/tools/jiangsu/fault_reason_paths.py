"""诊断图谱主动查询工具（阶段 C3）：只展开本轮派发冻结的获准路径。

服务端绑定：事件、轮次、知识版本都取自当前执行的派发快照（``read_dispatch`` 按派发令牌与
摘要核对），模型不传事件编号、文件路径、SQL 或版本，schema 也不接受任何参数。读取行为
（谁在何轮展开了哪些关系）追加进只读轨迹文件，不改写已冻结内容。

指引是待核假设，不能作为本案证据引用；空匹配与图谱未运行都显式说明，不暗示已排除故障。
"""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import structlog

from app.scheduled_tasks.models.execution import ExecutionStatus
from app.services.jiangsu_smart_event import SMART_EVENT_TASK_ID
from app.tools.base import LLMTool, ToolCategory

if TYPE_CHECKING:
    from app.agent.context.execution_context import ExecutionContext

logger = structlog.get_logger()

TOOL_NAME = "jiangsu_query_fault_reason_paths"
QUERY_TOOL_KEY = "fault_reason_graph_query_tool_enabled"

DESCRIPTION = (
    "展开本轮派发冻结的诊断图谱获准路径：待核解释、下一项鉴别检查、支持与削弱条件、适用限制与知识版本。"
    "不接受任何参数：事件、轮次与知识版本由服务端按当前研判执行绑定。"
    "返回内容是待核假设，用于决定接下来查什么，不能作为本案证据引用。"
)


def _round_context(context: "ExecutionContext | None") -> tuple[str, dict[str, Any]]:
    """核对可信执行上下文，返回 (事件编号, 派发属性)。模型侧不可控。"""
    source = getattr(context, "scheduled_task_context", None) or {}
    if source.get("task_id") != SMART_EVENT_TASK_ID or not source.get("execution_id") \
            or not getattr(context, "session_id", None):
        raise ValueError("此工具仅用于智能事件研判执行中")
    from app.scheduled_tasks import get_scheduled_task_service

    execution = get_scheduled_task_service().get_execution(source["execution_id"])
    if (not execution or execution.status != ExecutionStatus.RUNNING
            or execution.task_id != SMART_EVENT_TASK_ID
            or execution.session_id != getattr(context, "session_id", None)
            or not execution.event_id or execution.trigger_type != "event"):
        raise ValueError("没有进行中的智能事件研判执行")
    attrs = dict(execution.event_attributes or {})
    if not attrs.get("smart_event_dispatch_token") or not attrs.get("dispatch_snapshot_sha256"):
        raise ValueError("本轮执行没有派发快照，无法查询冻结的诊断路径")
    return str(execution.event_id), attrs


def _record_payload(record: dict[str, Any]) -> dict[str, Any]:
    """把冻结记录整理成模型可读的路径明细。"""
    asset = record.get("asset") or {}
    detail = record.get("detail") or {}
    paths = detail.get("paths") or []
    return {
        "asset": {"version": asset.get("version"), "released": asset.get("released"),
                  "content_digest": asset.get("content_digest")},
        "judgment_attempt": record.get("judgment_attempt"),
        "block_text": (record.get("block") or {}).get("text") or "",
        "paths": paths,
        "gaps": detail.get("gaps") or [],
        "omitted": detail.get("omitted") or [],
        "edge_ids": sorted({edge for path in paths for edge in path.get("tail_edge_ids") or []}),
    }


class JiangsuQueryFaultReasonPathsTool(LLMTool):
    """只读：按当前研判执行展开本轮获准路径；不写任何业务数据。"""

    def __init__(self):
        super().__init__(
            name=TOOL_NAME, description=DESCRIPTION, category=ToolCategory.QUERY,
            requires_context=True,
            function_schema={"name": TOOL_NAME, "description": DESCRIPTION,
                             "parameters": {"type": "object", "properties": {},
                                            "additionalProperties": False}},
        )

    async def execute(self, context=None, **kwargs) -> dict[str, Any]:
        if kwargs:
            return {"success": False, "status": "failed",
                    "summary": "本工具不接受任何参数：事件、轮次与知识版本由服务端绑定，防止跨事件越权查询。"}
        try:
            return await asyncio.to_thread(self._read_round, context)
        except ValueError as exc:
            return {"success": False, "status": "failed", "summary": str(exc)}
        except Exception as exc:  # noqa: BLE001 - 查询失败如实回执，不编造路径
            logger.warning("jiangsu_fault_reason_paths_query_failed", error=f"{type(exc).__name__}: {str(exc)[:160]}")
            return {"success": False, "status": "failed",
                    "summary": f"诊断路径查询失败：{type(exc).__name__}。按本案证据继续研判，稍后可重试。"}

    def _read_round(self, context) -> dict[str, Any]:
        from app.services.jiangsu_fault_reason_graph.shadow import log_query_read
        from app.services.jiangsu_smart_event_store import read_dispatch

        event_id, attrs = _round_context(context)
        service = _smart_event_service()
        root = service.packages.root
        config = service.load_config()
        if config.get(QUERY_TOOL_KEY) is not True:
            return {"success": False, "status": "failed",
                    "summary": "诊断图谱主动查询未开启；按本案证据继续研判。"}
        data = read_dispatch(root, event_id, attrs)
        record = (data.get("payload") or {}).get("diagnostic_guidance")
        if not record:
            return {"success": True, "status": "empty", "summary": "本轮派发没有诊断图谱记录"
                    "（图谱预检索未开启或未运行）；这不表示已排除任何故障，按本案证据继续研判。",
                    "data": {"event_id": event_id, "paths": []}}
        payload = _record_payload(record)
        log_error = None
        try:
            # 读轨迹与详细文件同目录（数据注册表根部），不放进派发目录。
            log_query_read(service.data_root, record, execution_id=str(_execution_id(context)),
                           edge_ids=payload["edge_ids"])
        except Exception as exc:  # noqa: BLE001 - 轨迹写不下不吞查询结果
            log_error = f"{type(exc).__name__}: {str(exc)[:120]}"
            logger.warning("jiangsu_fault_reason_paths_log_failed", error=log_error)
        if not payload["paths"]:
            payload["gaps"] = payload["gaps"] or ((record.get("retrieval") or {}).get("gaps") or [])
            return {"success": True, "status": "empty",
                    "summary": "本轮图谱没有匹配到已发布路径；这不表示已排除任何故障，按本案证据继续研判。",
                    "data": {"event_id": event_id, "paths": [], "gaps": payload["gaps"],
                             "asset": payload["asset"], **({"read_log_error": log_error} if log_error else {})}}
        summary = (f"已展开本轮 {len(payload['paths'])} 条获准路径（知识版本 {payload['asset']['version']}，"
                   f"released={payload['asset']['released']}）；待核假设不能作为本案证据引用。")
        if payload["omitted"]:
            summary += f" 另有{len(payload['omitted'])}条路径本轮未获准展示。"
        return {"success": True, "status": "success", "summary": summary,
                "data": {"event_id": event_id, **payload,
                         **({"read_log_error": log_error} if log_error else {})}}


def _execution_id(context) -> str:
    source = getattr(context, "scheduled_task_context", None) or {}
    return str(source.get("execution_id") or "")


def _smart_event_service():
    from app.services.jiangsu_smart_event import JiangsuSmartEventService

    return JiangsuSmartEventService()

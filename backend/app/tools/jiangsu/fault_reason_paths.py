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
    gaps = detail.get("gaps") or (record.get("retrieval") or {}).get("gaps") or []
    return {
        "asset": {"version": asset.get("version"), "released": asset.get("released"),
                  "content_digest": asset.get("content_digest")},
        "judgment_attempt": record.get("judgment_attempt"),
        "block_text": (record.get("block") or {}).get("text") or "",
        "paths": paths,
        "gaps": gaps,
        "omitted": detail.get("omitted") or [],
        "edge_ids": sorted({edge for path in paths for edge in path.get("tail_edge_ids") or []}),
    }


def _delivery_policy_problem(record: dict[str, Any], config: dict[str, Any]) -> str | None:
    """发布隔离与版本复核（评审 10.1 P0）：交付前确认当前仍以已发布的同一版本资产服务。

    ``production_asset_digest`` 按生产闸门加载当前配置的资产：未发布、已撤回（retired 过不了
    闸门）、缺失或校验失败都返回错误原因；摘要与冻结记录不一致即视为版本已切换，停止引用。
    """
    from app.services.jiangsu_fault_reason_graph.shadow import (
        ALLOW_UNRELEASED_KEY, ASSET_KEY, production_asset_digest)

    if config.get(ALLOW_UNRELEASED_KEY) is True:
        return "配置处于允许未发布资产的隔离影子模式"
    asset = record.get("asset") or {}
    if asset.get("released") is not True:
        return "本轮记录使用的资产未发布"
    digest, error = production_asset_digest(str(config.get(ASSET_KEY) or ""))
    if error:
        return f"当前知识资产不可用：{error[:120]}"
    if digest != asset.get("content_digest"):
        return "知识版本已变化"
    return None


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
            return _failed("本工具不接受任何参数：事件、轮次与知识版本由服务端绑定，防止跨事件越权查询。")
        try:
            return await asyncio.to_thread(self._read_round, context)
        except ValueError as exc:
            return _failed(str(exc))
        except Exception as exc:  # noqa: BLE001 - 查询失败如实回执，不编造路径
            logger.warning("jiangsu_fault_reason_paths_query_failed", error=f"{type(exc).__name__}: {str(exc)[:160]}")
            return _failed(f"诊断路径查询失败：{type(exc).__name__}。按本案证据继续研判，稍后可重试。",
                           reason="query_error")

    def _read_round(self, context) -> dict[str, Any]:
        from app.services.jiangsu_fault_reason_graph.shadow import ENABLED_KEY, log_query_read
        from app.services.jiangsu_smart_event_store import read_dispatch

        event_id, attrs = _round_context(context)
        service = _smart_event_service()
        root = service.packages.root
        config = service.load_config()
        if config.get(QUERY_TOOL_KEY) is not True:
            return _failed("诊断图谱主动查询未开启；按本案证据继续研判。", event_id=event_id, reason="disabled")
        if service._graph_config_conflict():
            return _failed("执行记忆与本轮图谱交付存在配置冲突；本轮不交付图谱，按本案证据继续研判。",
                           event_id=event_id, reason="history_learning_conflict")
        data = read_dispatch(root, event_id, attrs)
        record = (data.get("payload") or {}).get("diagnostic_guidance")
        if not record:
            if config.get(ENABLED_KEY) is True:
                # 图谱预检索开着却没有留下记录：按失败回执，不报空命中（评审 12.1）。
                return _failed("本轮派发开启了诊断图谱预检索但没有留下记录；不返回路径，"
                               "这不表示已排除任何故障，按本案证据继续研判。",
                               event_id=event_id, reason="record_missing")
            return {
                "status": "empty", "success": True,
                "summary": "本轮派发没有诊断图谱记录（图谱预检索未开启或未运行）；"
                           "这不表示已排除任何故障，按本案证据继续研判。",
                "data": {"event_id": event_id, "paths": [], "gaps": []},
                "metadata": {"tool_name": TOOL_NAME, "event_id": event_id, "path_count": 0, "attempt": None},
            }
        if record.get("error") is not None:
            # 派发链验证失败的记录（资产不可用、已冻结的记录不可用、换版等）：不返回路径，
            # 也不报空命中——失败原因如实带回，图谱不可用不解释为排除任何故障（评审 12.1）。
            detail = str((record.get("error") or {}).get("message") or "未知原因")[:160]
            logger.warning("jiangsu_fault_reason_paths_failed_record", event_id=event_id,
                           code=str((record.get("error") or {}).get("code") or ""))
            return _failed(f"本轮诊断图谱记录为失败记录（{detail}）；不返回路径，"
                           "这不表示已排除任何故障，按本案证据继续研判。",
                           event_id=event_id, reason=str((record.get("error") or {}).get("code") or "guidance_failed"))
        blocked = record.get("delivery_blocked")
        if blocked:
            return _failed(f"本轮图谱未交付（{blocked}）；不返回路径，这不表示已排除任何故障，按本案证据继续研判。",
                           event_id=event_id, reason=str(blocked))
        problem = _delivery_policy_problem(record, config)
        if problem:
            logger.warning("jiangsu_fault_reason_paths_rejected", event_id=event_id, reason=problem)
            return _failed(f"本轮冻结的诊断路径不再可交付（{problem}）；已停止引用，按本案证据继续研判。",
                           event_id=event_id, reason=problem)
        payload = _record_payload(record)
        expected = (record.get("retrieval") or {}).get("path_count")
        if not payload["paths"] and isinstance(expected, int) and not isinstance(expected, bool) and expected > 0:
            # 评审 14.1 P2：检索记着有命中却没有交付明细（渲染失败或记录损坏）——按失败回执，不报空命中。
            logger.warning("jiangsu_fault_reason_paths_detail_missing", event_id=event_id, path_count=expected)
            return _failed(f"本轮图谱命中 {expected} 条路径，但交付明细不可用（记录损坏或渲染失败）；"
                           "不返回路径，这不表示已排除任何故障，按本案证据继续研判。",
                           event_id=event_id, reason="detail_missing")
        log_error = None
        try:
            # 读轨迹与详细文件同目录（数据注册表根部），不放进派发目录。
            # 当前令牌取自已核验的执行属性（read_dispatch 已按它核对快照）；冻结记录里保留的是
            # 首试令牌，由 log_query_read 另记为来源（评审 12.2）。
            log_query_read(service.data_root, record, execution_id=str(_execution_id(context)),
                           edge_ids=payload["edge_ids"],
                           dispatch_token=str(attrs["smart_event_dispatch_token"]))
        except Exception as exc:  # noqa: BLE001 - 轨迹写不下不吞查询结果
            log_error = f"{type(exc).__name__}: {str(exc)[:120]}"
            logger.warning("jiangsu_fault_reason_paths_log_failed", error=log_error)
        metadata = {
            "tool_name": TOOL_NAME, "event_id": event_id, "path_count": len(payload["paths"]),
            "gap_count": len(payload["gaps"]), "attempt": payload["judgment_attempt"],
            "asset_version": payload["asset"]["version"], "asset_digest": payload["asset"]["content_digest"],
            **({"read_log_error": log_error} if log_error else {}),
        }
        if not payload["paths"]:
            return {
                "status": "empty", "success": True,
                "summary": "本轮图谱没有匹配到已发布路径；这不表示已排除任何故障，按本案证据继续研判。",
                "data": {"event_id": event_id, "paths": [], "gaps": payload["gaps"],
                         "asset": payload["asset"]},
                "metadata": metadata,
            }
        summary = (f"已展开本轮 {len(payload['paths'])} 条获准路径（知识版本 {payload['asset']['version']}）；"
                   "待核假设不能作为本案证据引用。")
        if payload["omitted"]:
            summary += f" 另有{len(payload['omitted'])}条路径本轮未获准展示。"
        status = "partial" if payload["gaps"] else "success"
        if payload["gaps"]:
            summary += f" 部分线索组没有已发布路径（{len(payload['gaps'])} 项缺口），按本案证据继续研判。"
        return {"status": status, "success": True, "summary": summary,
                "data": {"event_id": event_id, **payload}, "metadata": metadata}


def _failed(summary: str, *, event_id: str | None = None, reason: str | None = None) -> dict[str, Any]:
    """执行失败 / 拒绝交付：data 置空，不下发任何路径（查询规范四态之 failed）。"""
    metadata: dict[str, Any] = {"tool_name": TOOL_NAME}
    if event_id:
        metadata["event_id"] = event_id
    if reason:
        metadata["reason"] = reason
    return {"status": "failed", "success": False, "summary": summary, "data": None, "metadata": metadata}


def _execution_id(context) -> str:
    source = getattr(context, "scheduled_task_context", None) or {}
    return str(source.get("execution_id") or "")


def _smart_event_service():
    from app.services.jiangsu_smart_event import JiangsuSmartEventService

    return JiangsuSmartEventService()

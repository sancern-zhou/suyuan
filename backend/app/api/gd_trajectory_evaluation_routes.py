"""「评测标注 → 调用轨迹」页签的后端接口：全库报告作业、按运行检索与单次运行诊断。

挂在工单评测路由下（同一管理员守卫、同一功能开关），页面入口是同一个管理面板。
报告与逐运行索引来自 `app.tools.guangdong.trajectory_report` 缓存的子进程产物；
单次运行的上下文诊断复用共享层 `context_assessment`（只读，管理员可看任意会话，访问留日志）。
"""
from __future__ import annotations

import asyncio

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.agent.evaluation.context_assessment import assess_context_page, assess_context_run
from app.auth.dependencies import require_admin_user
from app.auth.models import CurrentUser
from app.services.context_trajectory import ContextTrajectoryStore
from app.services.model_trajectory import ModelTrajectoryStore
from app.tools.guangdong.trajectory_report import ReportBusy, TrajectoryReportManager

# 相对父路由（/api/gd/ops-audit-evaluation）的前缀；由 gd_ops_audit_evaluation_routes 挂载。
router = APIRouter(prefix="/trajectory", tags=["gd-ops-audit-evaluation"],
                   dependencies=[Depends(require_admin_user)])
logger = structlog.get_logger()
_SESSION_SCAN = 5000


class ReportRequest(BaseModel):
    since: str | None = Field(default=None, max_length=10)


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, ReportBusy):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    logger.warning("gd_trajectory_evaluation_api_failed", error_type=type(exc).__name__, error=str(exc))
    return HTTPException(status_code=500, detail="调用轨迹接口内部错误")


def _compact_step(record: dict) -> dict:
    events = record.get("events") or []
    assembly = next((event for event in events if event["type"] == "assembly"), {})
    return {
        "step_id": record.get("step_id"), "iteration": record.get("iteration"), "phase": record.get("phase"),
        "started_at": record.get("started_at"), "finished_at": record.get("finished_at"),
        "duration_ms": record.get("duration_ms"), "status": record.get("status"),
        "model_calls": sum(event["type"] == "model_call" for event in events),
        "tool_uses": [{"tool": event.get("tool"), "tool_call_id": event.get("tool_call_id")}
                      for event in events if event["type"] == "tool_use"],
        "tool_results": [{"tool": event.get("tool"), "success": event.get("success"),
                          "tool_call_id": event.get("tool_call_id")}
                         for event in events if event["type"] == "tool_result"],
        "token_estimates": assembly.get("token_estimates"),
        "visible_tools": len(assembly.get("tools") or []),
        "delivery": next((event for event in events if event["type"] == "delivery"), None),
        "dropped_events": record.get("dropped_events", 0),
    }


def _assessment(session_id: str, run_id: str) -> dict:
    """有上下文步骤记录的运行给完整诊断；早于记录启用的运行明确说明原因。"""
    steps, models = ContextTrajectoryStore(), ModelTrajectoryStore()
    probe = steps.read(session_id, run_id=run_id, limit=1, scan_limit=_SESSION_SCAN)
    if not probe["records"]:
        return {"session_id": session_id, "run_id": run_id, "steps_recorded": False,
                "summary": None, "reason": "no_context_steps"}
    return {"session_id": session_id, "run_id": run_id, "steps_recorded": True, "reason": None,
            "summary": assess_context_run(session_id, run_id, steps=steps, models=models)}


def _steps(session_id: str, run_id: str, before: str | None, limit: int) -> dict:
    steps, models = ContextTrajectoryStore(), ModelTrajectoryStore()
    page = steps.read(session_id, run_id=run_id, before=before, limit=limit, scan_limit=_SESSION_SCAN)
    return {
        "session_id": session_id, "run_id": run_id,
        "records": [_compact_step(record) for record in page["records"]],
        "assessment": assess_context_page(session_id, run_id, before=before, limit=limit, steps=steps, models=models),
        "has_more": page["has_more"], "oldest_step_id": page["oldest_step_id"],
    }


@router.get("/report")
async def get_report(user: CurrentUser = Depends(require_admin_user)) -> dict:
    """最近一次报告与作业状态；没有报告时 `report` 为 null。"""
    return await asyncio.to_thread(TrajectoryReportManager().report)


@router.post("/report", status_code=202)
async def start_report(body: ReportRequest, user: CurrentUser = Depends(require_admin_user)) -> dict:
    """后台重新生成。全库扫描首次 3~5 分钟、缓存热后约 1 分钟，页面按状态轮询，不经网关长连接等待。"""
    try:
        return await TrajectoryReportManager().start(since=body.since, requested_by=user.id)
    except Exception as exc:
        raise _http(exc) from exc


@router.get("/report/compare")
async def compare_report(user: CurrentUser = Depends(require_admin_user)) -> dict:
    try:
        return await asyncio.to_thread(TrajectoryReportManager().compare_previous)
    except Exception as exc:
        raise _http(exc) from exc


@router.get("/runs")
async def list_runs(user: CurrentUser = Depends(require_admin_user)) -> dict:
    """逐运行索引（与最近一次报告同一范围、同时生成）。"""
    return await asyncio.to_thread(TrajectoryReportManager().runs)


@router.get("/runs/assessment")
async def run_assessment(
    session_id: str = Query(..., min_length=1, max_length=128),
    run_id: str = Query(..., min_length=1, max_length=128),
    user: CurrentUser = Depends(require_admin_user),
) -> dict:
    logger.info("gd_trajectory_run_read", user=user.id, session_id=session_id, run_id=run_id, part="assessment")
    return await asyncio.to_thread(_assessment, session_id, run_id)


@router.get("/runs/steps")
async def run_steps(
    session_id: str = Query(..., min_length=1, max_length=128),
    run_id: str = Query(..., min_length=1, max_length=128),
    before: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=25, ge=1, le=50),
    user: CurrentUser = Depends(require_admin_user),
) -> dict:
    logger.info("gd_trajectory_run_read", user=user.id, session_id=session_id, run_id=run_id, part="steps")
    return await asyncio.to_thread(_steps, session_id, run_id, before, limit)


__all__ = ["router"]

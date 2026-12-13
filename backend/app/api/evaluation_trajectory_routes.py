"""Shared Agent trajectory report, run lookup and context diagnostics API."""
from __future__ import annotations

import asyncio
import json

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.agent.evaluation.context_assessment import (
    EVALUATOR_NAME, EVALUATOR_VERSION, assess_context_page, assess_context_run,
)
from app.agent.evaluation.contracts import EvaluationTarget, EvaluatorVersion, RunManifest
from app.agent.evaluation.runner import run_evaluation
from app.agent.evaluation.store import EvaluationStore
from app.agent.evaluation.trace_evaluator import EVALUATOR_VERSION as SCORE_VERSION, score_context_diagnostic
from app.agent.evaluation.trajectory_report_jobs import ReportBusy, TrajectoryReportManager
from app.api.project_config_routes import get_project_context
from app.auth.dependencies import require_admin_user
from app.auth.models import CurrentUser
from app.project_config.models import ProjectContext
from app.services.context_trajectory import ContextTrajectoryStore
from app.services.model_trajectory import ModelTrajectoryStore
from app.utils.path_config import get_data_registry

router = APIRouter(prefix="/trajectory", tags=["evaluation"],
                   dependencies=[Depends(require_admin_user)])
logger = structlog.get_logger()
_SESSION_SCAN = 5000
_OUTPUT_STAGE = "context_diagnostics"


class ReportRequest(BaseModel):
    since: str | None = Field(default=None, max_length=10)


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, ReportBusy):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    logger.warning("evaluation_trajectory_api_failed", error_type=type(exc).__name__, error=str(exc))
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
        incomplete = probe["scan_truncated"] or probe["unreadable_records"] > 0
        result = {"session_id": session_id, "run_id": run_id, "steps_recorded": False,
                  "summary": None, "reason": "context_scan_incomplete" if incomplete else "no_context_steps"}
        if incomplete:
            result["coverage"] = {"scan_truncated": probe["scan_truncated"],
                                  "unreadable_records": probe["unreadable_records"]}
        return result
    return {"session_id": session_id, "run_id": run_id, "steps_recorded": True, "reason": None,
            "summary": assess_context_run(session_id, run_id, steps=steps, models=models)}


async def _score_trace(store: EvaluationStore, session_id: str, run_id: str) -> dict:
    reference = json.dumps([session_id, run_id], ensure_ascii=False, separators=(",", ":"))
    diagnostic = await asyncio.to_thread(_assessment, session_id, run_id)
    case = {"id": "trace", "session_id": session_id, "run_id": run_id, "diagnostic": diagnostic}
    snapshot = {"evaluator": {"name": EVALUATOR_NAME, "version": SCORE_VERSION}}
    dataset_id = await asyncio.to_thread(
        store.put, "dataset", {"schema_version": 1, "target": "agent_trace", "cases": [case]},
    )
    snapshot_id = await asyncio.to_thread(store.put, "snapshot", snapshot)
    manifest = RunManifest(
        target=EvaluationTarget("agent_trace", reference),
        evaluator=EvaluatorVersion(EVALUATOR_NAME, SCORE_VERSION),
        output_stage=_OUTPUT_STAGE,
        versions={"trace_schema": 1, "context_assessment": EVALUATOR_VERSION, "score_evaluator": SCORE_VERSION},
        source_trace={"session_id": session_id, "run_id": run_id},
    )

    async def execute(evaluated_case: dict, _snapshot: dict) -> dict:
        return evaluated_case["diagnostic"]

    async def evaluate(evaluated_case: dict, output: dict):
        return score_context_diagnostic(evaluated_case, output)

    evaluation_run_id = await run_evaluation(
        store, dataset_id, snapshot_id, execute, evaluate, manifest=manifest, continue_on_case_error=True,
    )
    run = await asyncio.to_thread(store.get, "run", evaluation_run_id)
    score_id = run["score_ids"]["trace"]
    score = await asyncio.to_thread(store.get, "score", score_id)
    return {"dataset_id": dataset_id, "snapshot_id": snapshot_id, "run_id": evaluation_run_id,
            "score_id": score_id, "score": score, "manifest": run["manifest"]}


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
    """后台重新生成。扫描耗时与范围内数据量成正比（实测约 7MB/s、30 分钟硬超时），
    范围体量超上限时直接拒绝并提示改用更近的 since；页面按状态轮询，不经网关长连接等待。"""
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
    logger.info("evaluation_trajectory_run_read", user=user.id, session_id=session_id, run_id=run_id, part="assessment")
    return await asyncio.to_thread(_assessment, session_id, run_id)


@router.post("/runs/score")
async def score_run(
    session_id: str = Query(..., min_length=1, max_length=128),
    run_id: str = Query(..., min_length=1, max_length=128),
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    project_id = project.manifest.project
    store = EvaluationStore(get_data_registry() / "evaluations", project_id, user.id)
    try:
        return await _score_trace(store, session_id, run_id)
    except Exception as exc:
        raise _http(exc) from exc


@router.get("/runs/scores/{evaluation_run_id}")
async def get_run_score(
    evaluation_run_id: str,
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    project_id = project.manifest.project
    store = EvaluationStore(get_data_registry() / "evaluations", project_id, user.id)
    try:
        run = await asyncio.to_thread(store.get, "run", evaluation_run_id)
        score_id = run["score_ids"]["trace"]
        score = await asyncio.to_thread(store.get, "score", score_id)
        return {"run_id": evaluation_run_id, "score_id": score_id, "score": score,
                "manifest": run.get("manifest")}
    except Exception as exc:
        raise _http(exc) from exc


@router.get("/runs/steps")
async def run_steps(
    session_id: str = Query(..., min_length=1, max_length=128),
    run_id: str = Query(..., min_length=1, max_length=128),
    before: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=25, ge=1, le=50),
    user: CurrentUser = Depends(require_admin_user),
) -> dict:
    logger.info("evaluation_trajectory_run_read", user=user.id, session_id=session_id, run_id=run_id, part="steps")
    return await asyncio.to_thread(_steps, session_id, run_id, before, limit)


__all__ = ["router"]

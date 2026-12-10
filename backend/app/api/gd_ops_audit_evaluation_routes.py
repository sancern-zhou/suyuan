"""广东工单审核评测标注页的后端接口。

页面只服务管理员与评测工具同一个人工流程：冻结、诊断、待标注清单、判定写入、
评分作业。所有存储访问都经评测工具与评测包，接口本身不复制业务逻辑。

同一面板的「调用轨迹」页签（全库模型调用报告、按运行诊断）在
`gd_trajectory_evaluation_routes`，挂在本文档 router 之下，共用管理员守卫。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.agent.evaluation import EvaluationStore
from app.agent.evaluation.jobs import EvaluationRequestError
from app.api.gd_trajectory_evaluation_routes import router as trajectory_router
from app.api.scheduled_task_routes import _can_view_task
from app.auth.dependencies import require_admin_user
from app.auth.models import CurrentUser
from app.scheduled_tasks.service import get_scheduled_task_service
from app.tools.guangdong import ops_audit_evaluation as evaluation
from app.tools.guangdong import ops_audit_eval_labeling as labeling
from app.tools.guangdong.ops_audit_eval_diagnostics import (
    WORKLIST_SCHEMA_VERSION, find_artifact, load_worklist, progress_summary, resolve_case_evidence, with_progress,
)
from app.utils.path_config import get_data_registry

router = APIRouter(prefix="/api/gd/ops-audit-evaluation", tags=["gd-ops-audit-evaluation"],
                   dependencies=[Depends(require_admin_user)])
router.include_router(trajectory_router)
logger = structlog.get_logger()


class FreezeRequest(BaseModel):
    task_id: str = Field(..., min_length=1)
    execution_id: str = Field(..., min_length=1)
    name: str | None = Field(default=None, max_length=120)
    order_codes: list[str] | None = None


class LabelRequest(BaseModel):
    case_ids: list[str] = Field(..., min_length=1, max_length=500)
    label: str
    cause: str = "undetermined"
    standard_ref: str = Field(default="", max_length=2000)
    note: str = Field(default="", max_length=4000)
    evidence: list[str] = Field(default_factory=list, max_length=20)


class ScoreRequest(BaseModel):
    stage: Literal["final_issue_list", "rf_weekly_range"] | None = None


def _internal(exc: Exception) -> HTTPException:
    """存储里没有该工件按 404；业务校验失败按 400 返回原文；其余按 500 记录。"""
    if isinstance(exc, FileNotFoundError):
        # 不把存储路径回给页面：owner 隔离下"别人的工件"与"不存在的工件"表现一致。
        return HTTPException(status_code=404, detail="artifact_not_found")
    if isinstance(exc, (ValueError, EvaluationRequestError)):
        return HTTPException(status_code=400, detail=str(exc))
    logger.warning("gd_ops_audit_evaluation_api_failed", error_type=type(exc).__name__, error=str(exc))
    return HTTPException(status_code=500, detail="评测接口内部错误")


def _context(user: CurrentUser) -> SimpleNamespace:
    return SimpleNamespace(user_identifier=user.id, current_user=user, session_id=None)


async def _run(user: CurrentUser, action: str, **args: Any) -> dict:
    """与对话内的评测工具共用一个入口，异步边界只有一次。"""
    try:
        return await asyncio.to_thread(
            lambda: evaluation.GuangdongOpsAuditEvaluationTool()._execute_sync(_context(user), action, args))
    except Exception as exc:
        raise _internal(exc) from exc


def _store(user: CurrentUser) -> EvaluationStore:
    return EvaluationStore(get_data_registry() / "evaluations", evaluation.PROJECT_ID, user.id)


def _family_latest(entries: list[dict]) -> list[dict]:
    """同一版本族按创建时间排序，最新一版作为代表，旧版列入 versions 供追溯。"""
    families: dict[str, list[dict]] = {}
    for entry in entries:
        families.setdefault(entry.get("dataset_key") or entry["snapshot_id"], []).append(entry)
    latest = []
    for members in families.values():
        members.sort(key=lambda row: row.get("created_at") or "", reverse=True)
        head = dict(members[0])
        head["versions"] = [member["dataset_id"] for member in members]
        latest.append(head)
    return sorted(latest, key=lambda row: row.get("created_at") or "", reverse=True)


@router.get("/audit-tasks")
async def list_audit_tasks(user: CurrentUser = Depends(require_admin_user)) -> dict:
    """可冻结为评测数据的审核任务。

    只列 evaluation.AUDIT_TASK_IDS 这一份权威白名单。此前还按 "work_order_audit"
    模糊匹配，把不可评测的 gd_fault_work_order_audit 也列进了下拉，管理员选中后
    executions 一进来就按白名单拒绝，报"审核任务不存在或当前用户无权查看"
    （2026-12-10 线上反馈）。可评测任务必须是有 ops_audit 工件的审核任务，故障单
    没有该工件，属另一类产物，不应出现在这里。
    """
    def read() -> dict:
        service = get_scheduled_task_service()
        tasks = [task for task in service.list_tasks() if task.task_id in evaluation.AUDIT_TASK_IDS]
        return {"tasks": [{"task_id": task.task_id, "name": task.name, "enabled": task.enabled,
                           "execution_mode": task.execution_mode,
                           "last_run_at": task.last_run_at.isoformat() if task.last_run_at else None}
                          for task in sorted(tasks, key=lambda row: row.task_id)
                          if _can_view_task(task, user)]}

    return await asyncio.to_thread(read)


@router.get("/executions")
async def list_executions(task_id: str = Query(..., min_length=1), user: CurrentUser = Depends(require_admin_user)) -> dict:
    return await _run(user, "executions", task_id=task_id, limit=20)


@router.post("/datasets")
async def freeze_dataset(body: FreezeRequest, user: CurrentUser = Depends(require_admin_user)) -> dict:
    """按执行目录冻结：优先用原始快照，没有时按历史工件导入。"""
    executions = await _run(user, "executions", task_id=body.task_id, limit=20)
    match = next((row for row in executions["executions"] if row["execution_id"] == body.execution_id), None)
    if match is None:
        raise HTTPException(status_code=404, detail="execution_not_found")
    paths = match.get("original_snapshot_paths") or []
    if paths:
        args: dict[str, Any] = {"audit_path": paths[-1]}
    elif match.get("legacy"):
        args = {"audit_path": match["legacy"]["audit_path"], "dataset_path": match["legacy"]["dataset_path"], "legacy": True}
    else:
        raise HTTPException(status_code=400, detail="该执行没有可冻结的审核工件")
    args.update(task_id=body.task_id, name=body.name or f"{body.task_id} {body.execution_id}")
    if body.order_codes:
        args["order_codes"] = body.order_codes
    return await _run(user, "freeze", **args)


@router.get("/datasets")
async def list_datasets(task_id: str | None = None, user: CurrentUser = Depends(require_admin_user)) -> dict:
    def read() -> dict:
        store = _store(user)
        entries = [store.get("dataset_index", artifact_id) for artifact_id in store.list_ids("dataset_index")]
        selected = [entry for entry in entries
                    if not entry.get("stage") and (not task_id or entry.get("task_id") == task_id)]
        return {"datasets": _family_latest(selected)}

    return await asyncio.to_thread(read)


@router.get("/datasets/{dataset_id}/diagnostics")
async def get_diagnostics(dataset_id: str, user: CurrentUser = Depends(require_admin_user)) -> dict:
    return await _run(user, "diagnose", dataset_id=dataset_id)


@router.get("/datasets/{dataset_id}/worklist")
async def get_worklist(dataset_id: str, kind: str | None = None, offset: int = 0, limit: int = 20,
                       user: CurrentUser = Depends(require_admin_user)) -> dict:
    return await _run(user, "worklist", dataset_id=dataset_id, kind=kind, offset=offset, limit=limit)


@router.get("/datasets/{dataset_id}/progress")
async def get_progress(dataset_id: str, user: CurrentUser = Depends(require_admin_user)) -> dict:
    def read() -> dict:
        store = _store(user)
        dataset, snapshot = evaluation._load_pair(store, dataset_id)
        _, record = load_worklist(store, dataset, lambda: snapshot)
        items = with_progress(record["items"], dataset)
        return {"dataset_id": dataset_id, "totals": record["totals"], "progress": progress_summary(items)}

    try:
        return await asyncio.to_thread(read)
    except Exception as exc:
        raise _internal(exc) from exc


@router.get("/datasets/{dataset_id}/cases/{case_id}")
async def get_case(dataset_id: str, case_id: str, user: CurrentUser = Depends(require_admin_user)) -> dict:
    def read() -> dict:
        store = _store(user)
        dataset, snapshot = evaluation._load_pair(store, dataset_id)
        case = next((row for row in dataset["cases"] if row["id"] == case_id), None)
        found = find_artifact(store, "worklist", dataset["snapshot_id"], WORKLIST_SCHEMA_VERSION)
        if found is None:
            _, record = load_worklist(store, dataset, lambda: snapshot)
        else:
            _, record = found
        if case is None:
            # 清单里按需创建的案例还没进数据集，从清单证据里取标识重建。
            case = labeling.materialize_case((record.get("evidence", {}).get(case_id) or {}).get("case") or {})
        if case is None:
            raise HTTPException(status_code=404, detail="case_not_found")
        return resolve_case_evidence(snapshot, case, record.get("evidence", {}).get(case_id))

    try:
        return await asyncio.to_thread(read)
    except HTTPException:
        raise
    except Exception as exc:
        raise _internal(exc) from exc


@router.post("/datasets/{dataset_id}/labels")
async def submit_labels(dataset_id: str, body: LabelRequest, user: CurrentUser = Depends(require_admin_user)) -> dict:
    def write() -> dict:
        reviewer = {"user_id": user.id, "username": user.username, "display_name": user.display_name}
        return labeling.apply_human_labels(_store(user), dataset_id, body.model_dump(), reviewer)

    try:
        return await asyncio.to_thread(write)
    except Exception as exc:
        raise _internal(exc) from exc


@router.post("/datasets/{dataset_id}/score")
async def submit_score(dataset_id: str, body: ScoreRequest, user: CurrentUser = Depends(require_admin_user)) -> dict:
    """历史清单评分：直接沿用工具的历史阶段评分。"""
    if body.stage and body.stage != "final_issue_list":
        raise HTTPException(status_code=400, detail="该接口只提交历史最终清单评分，量程实验请用 run")
    return await _run(user, "score", dataset_id=dataset_id)


@router.get("/datasets/{dataset_id}/runs")
async def list_runs(dataset_id: str, user: CurrentUser = Depends(require_admin_user)) -> dict:
    def read() -> dict:
        store = _store(user)
        dataset = store.get("dataset", dataset_id)
        # 版本族内任一班次的评分都能回看：作业请求里存的是当次的数据集版本。
        family = dataset.get("dataset_key")
        versions = {dataset_id}
        for artifact_id in store.list_ids("dataset_index"):
            entry = store.get("dataset_index", artifact_id)
            if entry.get("dataset_key") == family:
                versions.add(entry["dataset_id"])
        jobs, _ = evaluation.get_evaluation_jobs().list_jobs(store.project_id, store.owner_id,
                                                             kind=evaluation.JOB_KIND, limit=100)
        rows = []
        for job in jobs:
            request = job.request or {}
            if request.get("dataset_id") not in versions:
                continue
            rows.append({"job_id": job.job_id, "status": job.status, "progress": job.progress,
                         "dataset_id": request.get("dataset_id"), "created_at": job.created_at,
                         "updated_at": job.updated_at, "error": job.error,
                         "run_id": (job.result or {}).get("run_id")})
        return {"dataset_id": dataset_id, "dataset_key": family, "runs": rows}

    try:
        return await asyncio.to_thread(read)
    except Exception as exc:
        raise _internal(exc) from exc


@router.get("/jobs/{job_id}")
async def get_job(job_id: str, user: CurrentUser = Depends(require_admin_user)) -> dict:
    return await _run(user, "job", job_id=job_id)


@router.get("/runs/{run_id}/result")
async def get_run_result(run_id: str, order_code: str | None = None, offset: int = 0, limit: int = 30,
                         user: CurrentUser = Depends(require_admin_user)) -> dict:
    return await _run(user, "result", run_id=run_id, order_code=order_code, offset=offset, limit=limit)


@router.get("/comparisons")
async def list_comparisons(task_id: str | None = None, user: CurrentUser = Depends(require_admin_user)) -> dict:
    return await _run(user, "list", task_id=task_id, limit=50)


@router.get("/comparisons/{comparison_id}")
async def get_comparison(comparison_id: str, user: CurrentUser = Depends(require_admin_user)) -> dict:
    def read() -> dict:
        try:
            return {"comparison_id": comparison_id, **_store(user).get("audit_comparison", comparison_id)}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="comparison_not_found") from exc

    return await asyncio.to_thread(read)


__all__ = ["router", "LABEL_STATES", "VALID_CAUSES"]

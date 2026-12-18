"""广东工单审核评测标注页的后端接口。

页面只服务管理员与评测工具同一个人工流程：冻结、诊断、待标注清单、判定写入、
评分作业。所有存储访问都经评测工具与评测包，接口本身不复制业务逻辑。

同一面板的「调用轨迹」页签（全库模型调用报告、按运行诊断）在
`gd_trajectory_evaluation_routes`，挂在本文档 router 之下，共用管理员守卫。
"""
from __future__ import annotations

import asyncio
import base64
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
from app.services.ops_audit import vision_store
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
    stage: Literal["final_issue_list", "rf_weekly_range", "attachment_visual"] | None = None
    run_id: str | None = None


class SampleRequest(BaseModel):
    sample_size: int = Field(default=100, ge=1, le=2000)
    rare_floor: int = Field(default=3, ge=1, le=50)
    seed: int | None = None


class VisualChange(BaseModel):
    path: list[str | int] = Field(..., min_length=1)
    value: Any = None


class VisualRunRequest(BaseModel):
    variant: Literal["baseline", "candidate"]
    visual_changes: list[VisualChange] | None = None
    repeat: int = Field(default=1, ge=1, le=3)
    max_vision_calls: int = Field(default=1000, ge=1, le=20000)


class SealRequest(BaseModel):
    reseal: bool = False


class PrelabelRequest(BaseModel):
    rule_ids: list[str] | None = None
    max_vision_calls: int = Field(default=1000, ge=1, le=20000)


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


def _visual_counts(store: EvaluationStore, dataset_id: str) -> dict:
    """图片案例数与是否已抽样。索引里已有就直接取；改版前建的索引没有这两项，整份读一次补建。"""
    entry = evaluation.dataset_index_entry(store, dataset_id)
    if "visual_case_count" in entry:
        return {key: entry[key] for key in ("visual_case_count", "sampled")}
    entry = evaluation._index_dataset(store, dataset_id, store.get("dataset", dataset_id))
    return {key: entry[key] for key in ("visual_case_count", "sampled")}


@router.get("/datasets")
async def list_datasets(task_id: str | None = None, user: CurrentUser = Depends(require_admin_user)) -> dict:
    def read() -> dict:
        store = _store(user)
        entries = [store.get("dataset_index", artifact_id) for artifact_id in store.list_ids("dataset_index")]
        selected = [entry for entry in entries
                    if not entry.get("stage") and (not task_id or entry.get("task_id") == task_id)]
        return {"datasets": [{**head, **_visual_counts(store, head["dataset_id"])}
                             for head in _family_latest(selected)]}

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
        dataset = store.get("dataset", dataset_id)
        # 清单按快照缓存，命中时不加载几十 MB 的冻结快照（与 diagnose 的惰性加载同约定）。
        _, record = load_worklist(store, dataset,
                                  lambda: store.get("snapshot", dataset["snapshot_id"]))
        items = with_progress(record["items"], dataset)
        # 与 worklist 同一口径：图片识别的判定也要计入顶部进度。
        visual = evaluation._visual_worklist(store, dataset)
        visual_items = with_progress(visual["items"], dataset) if visual.get("run_id") else []
        return {"dataset_id": dataset_id, "totals": record["totals"],
                "progress": progress_summary([*items, *visual_items])}

    try:
        return await asyncio.to_thread(read)
    except Exception as exc:
        raise _internal(exc) from exc


@router.get("/datasets/{dataset_id}/cases/{case_id}")
async def get_case(dataset_id: str, case_id: str, user: CurrentUser = Depends(require_admin_user)) -> dict:
    def read() -> dict:
        store = _store(user)
        dataset = store.get("dataset", dataset_id)
        case = next((row for row in dataset["cases"] if row["id"] == case_id), None)
        found = find_artifact(store, "worklist", dataset["snapshot_id"], WORKLIST_SCHEMA_VERSION)
        if found is None:
            _, record = load_worklist(store, dataset, lambda: store.get("snapshot", dataset["snapshot_id"]))
        else:
            _, record = found
        cached = record.get("evidence", {}).get(case_id)
        if case is None:
            # 清单里按需创建的案例还没进数据集，从清单证据里取标识重建；其证据已随清单缓存。
            case = labeling.materialize_case(cached and (cached.get("case") or {}) or {})
            cached = None
        if case is None:
            raise HTTPException(status_code=404, detail="case_not_found")
        if cached is not None:
            evidence = {**cached, "label": case.get("label")}
        else:
            # 清单外或清单证据缺席的案例现算：快照在这里才加载。
            evidence = resolve_case_evidence(store.get("snapshot", dataset["snapshot_id"]), case, None)
        return {**evidence, **labeling.display_labels(case, evidence)}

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
    """历史清单评分：直接沿用工具的历史阶段评分。

    图片识别阶段按当前人工标签重评已有回放：零模型调用，必须指明那次回放的 run_id。
    """
    if body.stage == "attachment_visual":
        if not body.run_id:
            raise HTTPException(status_code=400, detail="图片识别阶段重评须提供回放的 run_id")
        return await _run(user, "score", dataset_id=dataset_id, stage="attachment_visual", run_id=body.run_id)
    if body.stage and body.stage != "final_issue_list":
        raise HTTPException(status_code=400, detail="该接口只提交历史最终清单评分，量程实验请用 run")
    return await _run(user, "score", dataset_id=dataset_id)


# ---- 图片识别阶段 ----


@router.get("/datasets/{dataset_id}/visual-plan")
async def get_visual_plan(dataset_id: str, user: CurrentUser = Depends(require_admin_user)) -> dict:
    """抽样前的分布：各候选表单层有多少工单。只枚举任务，不封存、不调模型。"""
    return await _run(user, "visual_plan", dataset_id=dataset_id)


@router.post("/datasets/{dataset_id}/sample")
async def sample_dataset(dataset_id: str, body: SampleRequest, user: CurrentUser = Depends(require_admin_user)) -> dict:
    """分层抽样：生成一个新数据集版本（抽中工单的既有案例 + 这些工单的图片识别案例）。"""
    return await _run(user, "sample", dataset_id=dataset_id, sample_size=body.sample_size,
                      rare_floor=body.rare_floor, seed=body.seed)


@router.post("/datasets/{dataset_id}/seal")
async def submit_seal(dataset_id: str, body: SealRequest, user: CurrentUser = Depends(require_admin_user)) -> dict:
    """封存候选照片（异步作业）：只取图落盘，不调模型；完成后给出调用量上界。"""
    return await _run(user, "seal", dataset_id=dataset_id, reseal=body.reseal)


@router.post("/datasets/{dataset_id}/prelabel")
async def submit_prelabel(dataset_id: str, body: PrelabelRequest,
                          user: CurrentUser = Depends(require_admin_user)) -> dict:
    """盲评预标（异步作业）：模型只看照片、规则问题与表单值。"""
    return await _run(user, "prelabel", dataset_id=dataset_id, rule_ids=body.rule_ids,
                      max_vision_calls=body.max_vision_calls)


@router.post("/datasets/{dataset_id}/visual-runs")
async def submit_visual_run(dataset_id: str, body: VisualRunRequest,
                            user: CurrentUser = Depends(require_admin_user)) -> dict:
    """图片识别回放（异步作业）：封存图片上识别 → 判定 → 附件语义复核。"""
    args: dict[str, Any] = {"stage": "attachment_visual", "variant": body.variant,
                            "repeat": body.repeat, "max_vision_calls": body.max_vision_calls}
    if body.visual_changes is not None:
        args["visual_changes"] = [change.model_dump() for change in body.visual_changes]
    return await _run(user, "run", dataset_id=dataset_id, **args)


@router.get("/datasets/{dataset_id}/visual-cases/{case_id}")
async def get_visual_case(dataset_id: str, case_id: str, user: CurrentUser = Depends(require_admin_user)) -> dict:
    """抽检页的单例证据：照片、规则问题、表单值与当前标签（不含识别、命中与复核结论）。"""
    return await _run(user, "case_evidence", dataset_id=dataset_id, case_id=case_id)


@router.get("/datasets/{dataset_id}/visual-cases/{case_id}/prelabel")
async def reveal_prelabel(dataset_id: str, case_id: str, user: CurrentUser = Depends(require_admin_user)) -> dict:
    """先判定、后揭晓：案例提交明确判定后才返回预标结论与是否一致。"""
    return await _run(user, "reveal", dataset_id=dataset_id, case_id=case_id)


@router.get("/images/{sha256}")
async def get_sealed_image(sha256: str, user: CurrentUser = Depends(require_admin_user)) -> dict:
    """封存的现场照片：只按内容哈希取图，且该哈希必须出现在当前用户名下的封存记录里。

    返回 JSON 的 data URL：页面上图片与 PDF 附件共用一条内联通路，不必为 MIME 类型另开分支。
    """
    def read() -> dict:
        store = _store(user)
        allowed = set()
        for artifact_id in store.list_ids("visual_seal"):
            record = store.get("visual_seal", artifact_id)
            allowed.update(image.get("sha256") for image in (record.get("images") or {}).values())
        if sha256 not in allowed:
            # 与"不存在"同一响应：不暴露他人数据集里的图片是否封存过。
            raise HTTPException(status_code=404, detail="image_not_found")
        loaded = vision_store.load_image(sha256)
        if loaded is None:
            raise HTTPException(status_code=404, detail="image_not_found")
        data, media_type = loaded
        return {"sha256": sha256, "media_type": media_type,
                "data_url": f"data:{media_type};base64,{base64.b64encode(data).decode('ascii')}"}

    return await asyncio.to_thread(read)


@router.get("/runs/{run_id}/visual")
async def get_visual_result(run_id: str, rule_id: str | None = None, reason: str | None = None,
                            order_code: str | None = None, labeled: bool = False, offset: int = 0, limit: int = 30,
                            user: CurrentUser = Depends(require_admin_user)) -> dict:
    """图片识别回放的结论数据：漏斗、用量、重复一致性、逐条规则门槛与逐例明细。"""
    return await _run(user, "result", run_id=run_id, field="visual_details", rule_id=rule_id, reason=reason,
                      order_code=order_code, labeled=labeled, offset=offset, limit=limit)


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
                         "mode": request.get("mode"), "stage": (job.result or {}).get("stage"),
                         "rescored_from": (job.result or {}).get("rescored_from"),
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

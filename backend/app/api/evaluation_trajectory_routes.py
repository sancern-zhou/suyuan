"""Shared Agent trajectory report, run lookup and context diagnostics API."""
from __future__ import annotations

import asyncio
import json
import re

import structlog
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.agent.evaluation.context_assessment import (
    EVALUATOR_NAME, EVALUATOR_VERSION, assess_context_page, assess_context_run,
)
from app.agent.evaluation import dataset_catalog as dataset_catalog_service
from app.agent.evaluation import experiments as experiment_service
from app.agent.evaluation import query_experiments as query_experiment_service
from app.agent.evaluation.contracts import EvaluationTarget, EvaluatorVersion, RunManifest
from app.agent.evaluation.runner import run_evaluation
from app.agent.evaluation.store import EvaluationStore
from app.agent.evaluation.trace_dataset import (
    build_frozen_dataset, dataset_digest, dataset_summary, is_frozen_dataset, normalize_run_refs,
)
from app.agent.evaluation.jobs import get_evaluation_jobs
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


class DatasetRunRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(..., min_length=1, max_length=128)
    run_id: str = Field(..., min_length=1, max_length=128)


class DatasetPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=80)
    runs: list[DatasetRunRef] = Field(..., min_length=1, max_length=20)


class DatasetCreateRequest(DatasetPreviewRequest):
    preview_hash: str = Field(..., pattern="^[0-9a-f]{64}$")


class ExperimentEvaluatorRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=120)
    version: str = Field(..., min_length=1, max_length=40)


class ExperimentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: str = Field(..., pattern="^[0-9a-f]{64}$")
    evaluator: ExperimentEvaluatorRef


class ExperimentCompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baseline_job_id: str = Field(..., min_length=1, max_length=64)
    candidate_job_id: str = Field(..., min_length=1, max_length=64)


class QueryExperimentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: str = Field(..., pattern="^[0-9a-f]{64}$")
    kind: str = Field(..., pattern="^(query_feedback_rescore|query_answer_rescore)$")
    evaluator: ExperimentEvaluatorRef
    variant: str | None = Field(default=None, min_length=1, max_length=40)


class QueryExperimentCompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baseline_job_id: str = Field(..., min_length=1, max_length=64)
    candidate_job_id: str = Field(..., min_length=1, max_length=64)




class DatasetConflict(Exception):
    """预览后证据或选择发生变化，必须重新预览。"""


class DatasetReportUnavailable(Exception):
    """当前部署还没有可用的运行索引。"""


class DatasetNotFound(Exception):
    """冻结数据集不存在、超出当前范围或不是本接口的类型。"""


def _experiment_http(exc: Exception) -> HTTPException:
    if isinstance(exc, experiment_service.ExperimentJobNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, experiment_service.ExperimentDatasetNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, experiment_service.ExperimentDatasetInvalid):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, experiment_service.ExperimentParameterError):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, (experiment_service.ExperimentResultCorrupt,
                        experiment_service.ExperimentConflict)):
        return HTTPException(status_code=409, detail=str(exc))
    return _http(exc)


def _query_experiment_http(exc: Exception) -> HTTPException:
    if isinstance(exc, query_experiment_service.QueryExperimentNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, query_experiment_service.QueryExperimentDatasetNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, query_experiment_service.QueryExperimentDatasetInvalid):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, query_experiment_service.QueryExperimentParameterError):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, (query_experiment_service.QueryExperimentResultCorrupt,
                        query_experiment_service.QueryExperimentConflict)):
        return HTTPException(status_code=409, detail=str(exc))
    return _http(exc)


def _catalog_http(exc: Exception) -> HTTPException:
    if isinstance(exc, dataset_catalog_service.DatasetCatalogNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, dataset_catalog_service.DatasetImportError):
        return HTTPException(status_code=422, detail={"message": exc.message, "errors": exc.errors})
    if isinstance(exc, dataset_catalog_service.DatasetPreviewConflict):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=422, detail=str(exc))
    return _http(exc)


async def _read_query_dataset_body(request) -> bytes:
    """Read and bound the raw JSON body; parsing/validation runs off the event loop."""
    max_bytes = dataset_catalog_service.MAX_PAYLOAD_BYTES
    raw_length = request.headers.get("content-length")
    try:
        length = int(raw_length) if raw_length else 0
    except ValueError:
        length = 0
    if length > max_bytes:
        raise dataset_catalog_service.DatasetImportError(
            [{"field": "body", "message": f"请求体不能超过 {max_bytes // 1024}KB"}], "请求体过大")
    body = await request.body()
    if len(body) > max_bytes:
        raise dataset_catalog_service.DatasetImportError(
            [{"field": "body", "message": f"请求体不能超过 {max_bytes // 1024}KB"}], "请求体过大")
    if not body:
        raise dataset_catalog_service.DatasetImportError([{"field": "body", "message": "请求体不能为空"}])
    return body


def _query_dataset_fields(body: bytes, *, require_hash: bool) -> tuple[str, str, object, str | None]:
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise dataset_catalog_service.DatasetImportError(
            [{"field": "body", "message": "请求体必须是合法 JSON"}]) from None
    if not isinstance(payload, dict):
        raise dataset_catalog_service.DatasetImportError(
            [{"field": "body", "message": "请求体顶层必须是 JSON 对象"}])
    allowed = {"stage", "name", "cases", "preview_hash"} if require_hash else {"stage", "name", "cases"}
    errors = []
    extra = sorted(set(payload) - allowed)
    if extra:
        errors.append({"field": "body", "message": f"包含不允许的字段：{', '.join(extra)}"})
    stage = payload.get("stage")
    if not isinstance(stage, str) or not stage or len(stage) > 40:
        errors.append({"field": "stage", "message": "stage 必须是非空字符串且不超过 40 字符"})
    name = payload.get("name")
    if not isinstance(name, str) or len(name) > 80:
        errors.append({"field": "name", "message": "name 必须是字符串且不超过 80 字符"})
    cases = payload.get("cases")
    if not isinstance(cases, list):
        errors.append({"field": "cases", "message": "cases 必须是案例列表"})
    preview_hash = payload.get("preview_hash")
    if require_hash and (not isinstance(preview_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", preview_hash)):
        errors.append({"field": "preview_hash", "message": "预览摘要必须是 64 位十六进制字符串"})
    if errors:
        raise dataset_catalog_service.DatasetImportError(errors)
    return stage, name, cases, preview_hash


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, DatasetConflict):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, DatasetReportUnavailable):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, DatasetNotFound):
        return HTTPException(status_code=404, detail=str(exc))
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


def _assessment_with(session_id: str, run_id: str, steps: ContextTrajectoryStore,
                     models: ModelTrajectoryStore) -> dict:
    """有上下文步骤记录的运行给完整诊断；早于记录启用的运行明确说明原因。"""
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


def _assessment(session_id: str, run_id: str) -> dict:
    return _assessment_with(session_id, run_id, ContextTrajectoryStore(), ModelTrajectoryStore())


def _report_run_pairs() -> set[tuple[str, str]]:
    """当前报告索引里的运行对，作为本批冻结的来源白名单（每批只读一次）。"""
    index = TrajectoryReportManager().runs()
    pairs = set()
    for row in index.get("runs") or ():
        if not isinstance(row, dict):
            continue
        session_id, run_id = row.get("session_id"), row.get("run_id")
        if isinstance(session_id, str) and session_id and isinstance(run_id, str) and run_id:
            pairs.add((session_id, run_id))
    return pairs


def _build_dataset_from_refs(name: str, runs: list[dict]) -> dict:
    pairs = normalize_run_refs(runs)
    index = _report_run_pairs()
    if not index:
        raise DatasetReportUnavailable("尚无运行索引，请先生成调用轨迹报告")
    if any(pair not in index for pair in pairs):
        raise ValueError("所选运行不在当前报告索引中，请刷新运行索引后重试")
    steps, models = ContextTrajectoryStore(), ModelTrajectoryStore()
    entries = []
    for session_id, run_id in pairs:
        try:
            diagnostic = _assessment_with(session_id, run_id, steps, models)
        except Exception as exc:  # noqa: BLE001 — 读取失败阻止整批，错误不外泄路径
            logger.warning("evaluation_dataset_diagnostic_failed", error_type=type(exc).__name__)
            raise ValueError("诊断读取失败，未写入数据集") from None
        entries.append((session_id, run_id, diagnostic))
    return build_frozen_dataset(name, entries)


def _preview_dataset(name: str, runs: list[dict]) -> dict:
    dataset = _build_dataset_from_refs(name, runs)
    return {"preview_hash": dataset_digest(dataset), **dataset_summary(dataset)}


def _create_dataset(store: EvaluationStore, name: str, runs: list[dict], preview_hash: str) -> dict:
    dataset = _build_dataset_from_refs(name, runs)
    if dataset_digest(dataset) != preview_hash:
        raise DatasetConflict("所选证据已变化，请重新预览后再保存")
    dataset_id = store.put("dataset", dataset)
    return {"dataset_id": dataset_id, **dataset_summary(dataset)}


def _read_dataset(store: EvaluationStore, dataset_id: str) -> dict:
    try:
        dataset = store.get("dataset", dataset_id)
    except FileNotFoundError:
        raise DatasetNotFound("数据集不存在") from None
    except ValueError:
        raise DatasetNotFound("数据集不存在") from None
    if not is_frozen_dataset(dataset):
        # 其他场景或旧单次评分的单例数据集不属于本接口。
        raise DatasetNotFound("数据集不存在")
    return {"dataset_id": dataset_id, **dataset_summary(dataset)}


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


@router.post("/datasets/preview")
async def preview_dataset(
    body: DatasetPreviewRequest,
    user: CurrentUser = Depends(require_admin_user),
) -> dict:
    """无状态预览：只用当前报告索引内的运行，读取一次诊断批量，不写文件。"""
    logger.info("evaluation_dataset_preview", user=user.id, runs=len(body.runs))
    try:
        return await asyncio.to_thread(
            _preview_dataset, body.name, [run.model_dump() for run in body.runs],
        )
    except Exception as exc:
        raise _http(exc) from exc


@router.post("/datasets", status_code=201)
async def create_dataset(
    body: DatasetCreateRequest,
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    """核对预览摘要后一次性保存；证据或用例变化返回 409，要求重新预览。"""
    store = EvaluationStore(get_data_registry() / "evaluations", project.manifest.project, user.id)
    logger.info("evaluation_dataset_create", user=user.id, runs=len(body.runs))
    try:
        return await asyncio.to_thread(
            _create_dataset, store, body.name, [run.model_dump() for run in body.runs],
            body.preview_hash,
        )
    except Exception as exc:
        raise _http(exc) from exc


@router.get("/datasets/{dataset_id}")
async def get_dataset(
    dataset_id: str = Path(..., pattern=r"^[0-9a-f]{64}$"),
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    """从已保存内容生成冻结摘要；不回查实时轨迹，也不返回旧单例数据集。"""
    store = EvaluationStore(get_data_registry() / "evaluations", project.manifest.project, user.id)
    logger.info("evaluation_dataset_read", user=user.id, dataset_id=dataset_id)
    try:
        return await asyncio.to_thread(_read_dataset, store, dataset_id)
    except Exception as exc:
        raise _http(exc) from exc


@router.get("/query-experiments/evaluators")
async def list_query_experiment_evaluators(
    user: CurrentUser = Depends(require_admin_user),
) -> dict:
    """问数两个阶段各自唯一内置评分器；不支持自定义代码。"""
    return {"evaluators": [
        {"stage": query_experiment_service.STAGE_FEEDBACK,
         **{key: query_experiment_service.FEEDBACK_EVALUATOR[key]
            for key in ("name", "version", "method")},
         "variants": list(query_experiment_service.FEEDBACK_VARIANTS),
         "planned_item": query_experiment_service.PLANNED_ITEM},
        {"stage": query_experiment_service.STAGE_ANSWER,
         **{key: query_experiment_service.ANSWER_EVALUATOR[key]
            for key in ("name", "version", "method")},
         "note": "回答需真实执行或脱敏录制；开放文本交人工复核"},
    ]}


@router.post("/query-experiments", status_code=202)
async def create_query_experiment(
    body: QueryExperimentRequest,
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    store = EvaluationStore(get_data_registry() / "evaluations", project.manifest.project, user.id)
    logger.info("query_experiment_submit", user=user.id, dataset_id=body.dataset_id, kind=body.kind)
    try:
        job = await asyncio.to_thread(
            query_experiment_service.enqueue_query_experiment,
            get_evaluation_jobs(), store, project.manifest.project, user.id,
            dataset_id=body.dataset_id, kind=body.kind,
            evaluator_name=body.evaluator.name, evaluator_version=body.evaluator.version,
            variant=body.variant,
        )
        return {"job_id": job.job_id, "status": job.status}
    except Exception as exc:
        raise _query_experiment_http(exc) from exc


@router.get("/query-experiments")
async def list_query_experiments(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=10, ge=1, le=50),
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    try:
        return await asyncio.to_thread(
            query_experiment_service.list_query_experiments,
            get_evaluation_jobs(), project.manifest.project, user.id,
            offset=offset, limit=limit,
        )
    except Exception as exc:
        raise _query_experiment_http(exc) from exc


@router.post("/query-experiments/compare")
async def compare_query_experiments(
    body: QueryExperimentCompareRequest,
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    store = EvaluationStore(get_data_registry() / "evaluations", project.manifest.project, user.id)
    try:
        return await asyncio.to_thread(
            query_experiment_service.compare_query_experiments,
            get_evaluation_jobs(), store, project.manifest.project, user.id,
            body.baseline_job_id, body.candidate_job_id,
        )
    except Exception as exc:
        raise _query_experiment_http(exc) from exc


@router.get("/query-experiments/{job_id}")
async def get_query_experiment(
    job_id: str = Path(..., pattern=r"^[0-9a-f]{32}$"),
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    store = EvaluationStore(get_data_registry() / "evaluations", project.manifest.project, user.id)
    try:
        return await asyncio.to_thread(
            query_experiment_service.get_query_experiment_detail,
            get_evaluation_jobs(), store, project.manifest.project, user.id, job_id,
        )
    except Exception as exc:
        raise _query_experiment_http(exc) from exc


@router.post("/query-experiments/{job_id}/cancel")
async def cancel_query_experiment(
    job_id: str = Path(..., pattern=r"^[0-9a-f]{32}$"),
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    try:
        return await asyncio.to_thread(
            query_experiment_service.cancel_query_experiment,
            get_evaluation_jobs(), project.manifest.project, user.id, job_id,
        )
    except Exception as exc:
        raise _query_experiment_http(exc) from exc


@router.get("/experiments/evaluators")
async def list_experiment_evaluators(
    user: CurrentUser = Depends(require_admin_user),
) -> dict:
    """当前唯一内置评分器；不支持自定义代码或任意版本号。"""
    return {"evaluators": [dict(experiment_service.EVALUATOR)]}


@router.post("/experiments", status_code=202)
async def create_experiment(
    body: ExperimentRequest,
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    store = EvaluationStore(get_data_registry() / "evaluations", project.manifest.project, user.id)
    logger.info("evaluation_experiment_submit", user=user.id, dataset_id=body.dataset_id)
    try:
        job = await asyncio.to_thread(
            experiment_service.enqueue_experiment,
            get_evaluation_jobs(), store, project.manifest.project, user.id,
            body.dataset_id, body.evaluator.name, body.evaluator.version,
        )
        return {"job_id": job.job_id, "status": job.status}
    except Exception as exc:
        raise _experiment_http(exc) from exc


@router.get("/experiments")
async def list_experiments(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=10, ge=1, le=50),
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    try:
        return await asyncio.to_thread(
            experiment_service.list_experiments,
            get_evaluation_jobs(), project.manifest.project, user.id,
            offset=offset, limit=limit,
        )
    except Exception as exc:
        raise _experiment_http(exc) from exc


@router.post("/experiments/compare")
async def compare_experiments(
    body: ExperimentCompareRequest,
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    store = EvaluationStore(get_data_registry() / "evaluations", project.manifest.project, user.id)
    try:
        return await asyncio.to_thread(
            experiment_service.compare_experiments,
            get_evaluation_jobs(), store, project.manifest.project, user.id,
            body.baseline_job_id, body.candidate_job_id,
        )
    except Exception as exc:
        raise _experiment_http(exc) from exc


@router.get("/experiments/{job_id}")
async def get_experiment(
    job_id: str = Path(..., pattern=r"^[0-9a-f]{32}$"),
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    store = EvaluationStore(get_data_registry() / "evaluations", project.manifest.project, user.id)
    try:
        return await asyncio.to_thread(
            experiment_service.get_experiment_detail,
            get_evaluation_jobs(), store, project.manifest.project, user.id, job_id,
        )
    except Exception as exc:
        raise _experiment_http(exc) from exc


@router.post("/experiments/{job_id}/cancel")
async def cancel_experiment(
    job_id: str = Path(..., pattern=r"^[0-9a-f]{32}$"),
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    try:
        return await asyncio.to_thread(
            experiment_service.cancel_experiment,
            get_evaluation_jobs(), project.manifest.project, user.id, job_id,
        )
    except Exception as exc:
        raise _experiment_http(exc) from exc


@router.get("/dataset-catalog")
async def list_dataset_catalog(
    type: str | None = Query(default=None, max_length=40),
    q: str | None = Query(default=None, max_length=128),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=50),
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    """List the caller's frozen diagnostic and query datasets (filter before paging)."""
    store = EvaluationStore(get_data_registry() / "evaluations", project.manifest.project, user.id)
    try:
        result = await asyncio.to_thread(
            dataset_catalog_service.list_dataset_catalog, store,
            type_filter=type, query=q, offset=offset, limit=limit,
        )
        logger.info("dataset_catalog_scanned", user=user.id, scanned=result.get("scanned"),
                    total=result.get("total"), corrupt_count=result.get("corrupt_count"),
                    scan_seconds=result.get("scan_seconds"))
        return result
    except Exception as exc:
        raise _catalog_http(exc) from exc


@router.get("/dataset-catalog/{dataset_id}")
async def get_dataset_catalog_detail(
    dataset_id: str = Path(..., pattern=r"^[0-9a-f]{64}$"),
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    """Read-only metadata and sanitized case summary for one catalog dataset."""
    store = EvaluationStore(get_data_registry() / "evaluations", project.manifest.project, user.id)
    try:
        return await asyncio.to_thread(
            dataset_catalog_service.get_dataset_catalog_detail, store, dataset_id,
        )
    except Exception as exc:
        raise _catalog_http(exc) from exc


@router.post("/query-datasets/preview")
async def preview_query_dataset(
    request: Request,
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    """Validate and preview a sanitized query sample set without writing anything."""
    try:
        body = await _read_query_dataset_body(request)
        stage, name, cases, _ = await asyncio.to_thread(
            _query_dataset_fields, body, require_hash=False)
        logger.info("query_dataset_preview", user=user.id, stage=stage, cases=len(cases))
        result = await asyncio.to_thread(
            dataset_catalog_service.build_query_dataset_preview, stage, name, cases,
        )
    except Exception as exc:
        raise _catalog_http(exc) from exc
    return {key: value for key, value in result.items() if key != "dataset"}


@router.post("/query-datasets", status_code=201)
async def create_query_dataset(
    request: Request,
    user: CurrentUser = Depends(require_admin_user),
    project: ProjectContext = Depends(get_project_context),
) -> dict:
    """Rebuild and verify the preview digest before saving into the caller's store."""
    store = EvaluationStore(get_data_registry() / "evaluations", project.manifest.project, user.id)
    try:
        body = await _read_query_dataset_body(request)
        stage, name, cases, preview_hash = await asyncio.to_thread(
            _query_dataset_fields, body, require_hash=True)
        logger.info("query_dataset_create", user=user.id, stage=stage, cases=len(cases))
        return await asyncio.to_thread(
            dataset_catalog_service.save_query_dataset,
            store, stage, name, cases, preview_hash,
        )
    except Exception as exc:
        raise _catalog_http(exc) from exc


__all__ = ["router"]

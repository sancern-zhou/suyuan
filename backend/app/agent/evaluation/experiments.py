"""Frozen trace re-scoring experiments (phase 2 C1).

One built-in evaluator re-scores an already frozen diagnostic dataset through the
shared evaluation queue, store and runner. It never re-reads live sessions or
calls a model: the executor returns ``case.diagnostic`` verbatim.
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict
from typing import Any

from app.utils.path_config import get_data_registry

from .context_assessment import EVALUATOR_NAME as CONTEXT_ASSESSMENT_NAME
from .context_assessment import EVALUATOR_VERSION as CONTEXT_ASSESSMENT_VERSION
from .contracts import EvaluationTarget, EvaluatorVersion, RunManifest
from .jobs import (
    EvaluationJob,
    EvaluationRequestError,
    get_evaluation_jobs,
    register_evaluation_handler,
)
from .runner import compare_runs, read_case_scores, run_evaluation
from .store import EvaluationStore
from .trace_dataset import MAX_CASES, STATUSES, is_frozen_dataset
from .trace_evaluator import EVALUATOR_VERSION as SCORE_EVALUATOR_VERSION
from .trace_evaluator import score_context_diagnostic

KIND = "frozen_trace_rescore"
OUTPUT_STAGE = "context_diagnostics"
EVALUATOR = {
    "name": CONTEXT_ASSESSMENT_NAME,
    "version": SCORE_EVALUATOR_VERSION,
    "method": "code",
    "output_stage": OUTPUT_STAGE,
    "purpose": "冻结诊断复评：只对已冻结的诊断摘要重新评分，不重新执行智能体。",
}
_SAFE_ERROR_CHARS = 500


class ExperimentJobNotFound(Exception):
    """作业不存在、属于其他项目/用户，或不是本实验的 kind。"""


class ExperimentDatasetNotFound(Exception):
    """数据集不存在、属于其他范围，或不是冻结诊断数据集。"""


class ExperimentDatasetInvalid(Exception):
    """冻结数据集结构损坏或案例不可用。"""


class ExperimentParameterError(Exception):
    """请求参数与内置评分器或实验约束不符（422）。"""


class ExperimentResultCorrupt(Exception):
    """作业结果引用的运行/评分与作业或数据集不一致（409）。"""


class ExperimentConflict(Exception):
    """作业未完成、数据集或评分身份不一致，不能比较（409）。"""


def evaluator_matches(name: Any, version: Any) -> bool:
    return (name, version) == (EVALUATOR["name"], EVALUATOR["version"])


def _case_ids(dataset: dict) -> set[str]:
    return {case["id"] for case in dataset["cases"]}


def load_frozen_dataset(store: EvaluationStore, dataset_id: Any) -> dict:
    """Read and validate a frozen dataset from the given scope (enqueue and worker)."""
    if not isinstance(dataset_id, str):
        raise ExperimentParameterError("数据集 ID 无效")
    try:
        dataset = store.get("dataset", dataset_id)
    except FileNotFoundError:
        raise ExperimentDatasetNotFound("数据集不存在") from None
    except ValueError:
        raise ExperimentDatasetNotFound("数据集不存在") from None
    if not is_frozen_dataset(dataset):
        raise ExperimentDatasetNotFound("数据集不存在")
    cases = dataset.get("cases")
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_CASES:
        raise ExperimentDatasetInvalid("冻结数据集的案例数量不在 1–20 范围内")
    seen: set[str] = set()
    for case in cases:
        if not isinstance(case, dict):
            raise ExperimentDatasetInvalid("冻结数据集包含无效案例")
        case_id = case.get("id")
        if not isinstance(case_id, str) or not case_id or case_id in seen:
            raise ExperimentDatasetInvalid("冻结数据集的案例 ID 必须唯一且非空")
        seen.add(case_id)
        for key in ("session_id", "run_id"):
            if not isinstance(case.get(key), str) or not case[key]:
                raise ExperimentDatasetInvalid("冻结数据集案例缺少来源标识")
        if not isinstance(case.get("diagnostic"), dict):
            raise ExperimentDatasetInvalid("冻结数据集案例缺少诊断内容")
        evaluator = case.get("diagnostic_evaluator")
        if not isinstance(evaluator, dict) or not evaluator.get("name") or not evaluator.get("version"):
            raise ExperimentDatasetInvalid("冻结数据集案例缺少诊断评分器版本")
    return dataset


def _dataset_versions(dataset: dict) -> dict:
    source = sorted({
        (str(case["diagnostic_evaluator"]["name"]), str(case["diagnostic_evaluator"]["version"]))
        for case in dataset["cases"]
    })
    return {
        "frozen_dataset_schema": dataset["schema_version"],
        "source_diagnostics": [{"name": name, "version": version} for name, version in source],
        "context_assessment": CONTEXT_ASSESSMENT_VERSION,
        "score_evaluator": SCORE_EVALUATOR_VERSION,
    }


def _build_snapshot(dataset_id: str, dataset: dict) -> dict:
    return {
        "kind": KIND,
        "dataset_id": dataset_id,
        "frozen_dataset_schema": dataset["schema_version"],
        "evaluator": {key: EVALUATOR[key] for key in ("name", "version", "method")},
        "output_stage": OUTPUT_STAGE,
        "versions": _dataset_versions(dataset),
        "executor": "frozen_diagnostic_rescore",
    }


async def frozen_trace_rescore_handler(job: EvaluationJob, progress) -> dict:
    """Queue handler: validate, snapshot, score frozen diagnostics, return references."""
    request = job.request if isinstance(job.request, dict) else {}
    dataset_id = request.get("dataset_id")
    evaluator = request.get("evaluator") if isinstance(request.get("evaluator"), dict) else {}
    if not evaluator_matches(evaluator.get("name"), evaluator.get("version")):
        # Never silently switch to the current evaluator for an already queued job.
        raise EvaluationRequestError("评分器版本不可用，请按当前内置评分器重新提交实验")
    store = EvaluationStore(get_data_registry() / "evaluations", job.project_id, job.owner_id)
    try:
        dataset = await asyncio.to_thread(load_frozen_dataset, store, dataset_id)
    except (ExperimentDatasetNotFound, ExperimentDatasetInvalid) as exc:
        raise EvaluationRequestError(str(exc)) from None

    snapshot_id = await asyncio.to_thread(store.put, "snapshot", _build_snapshot(dataset_id, dataset))
    manifest = RunManifest(
        target=EvaluationTarget("agent_trace", dataset_id),
        evaluator=EvaluatorVersion(EVALUATOR["name"], EVALUATOR["version"], EVALUATOR["method"]),
        output_stage=OUTPUT_STAGE,
        versions=_dataset_versions(dataset),
        job_id=job.job_id,
    )
    total_cases = len(dataset["cases"])

    async def on_progress(done: int, total: int) -> None:
        total = total or total_cases
        await progress(min(99, int(done * 100 / max(1, total))))

    async def execute(case: dict, _snapshot: dict) -> dict:
        # Re-score the frozen evidence only; never re-read sessions or call a model.
        return case["diagnostic"]

    def evaluate(case: dict, diagnostic: dict):
        return score_context_diagnostic(case, diagnostic)

    evaluation_run_id = await run_evaluation(
        store, dataset_id, snapshot_id, execute, evaluate,
        manifest=manifest, on_progress=on_progress, continue_on_case_error=True,
    )
    return {"evaluation_run_id": evaluation_run_id, "snapshot_id": snapshot_id}


def register_experiment_handlers(project_id: str) -> None:
    """Idempotently expose the built-in handler to the worker of this project."""
    register_evaluation_handler(project_id, KIND, frozen_trace_rescore_handler)


def _job_store(job: EvaluationJob) -> EvaluationStore:
    return EvaluationStore(get_data_registry() / "evaluations", job.project_id, job.owner_id)


def _job_view(job: EvaluationJob) -> dict:
    request = job.request if isinstance(job.request, dict) else {}
    evaluator = request.get("evaluator") if isinstance(request.get("evaluator"), dict) else {}
    run_id = (job.result or {}).get("evaluation_run_id") if job.status == "completed" else None
    return {
        "job_id": job.job_id,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "dataset_id": request.get("dataset_id"),
        "evaluator": {"name": evaluator.get("name"), "version": evaluator.get("version")},
        "progress": job.progress,
        "status": job.status,
        "evaluation_run_id": run_id if isinstance(run_id, str) else None,
    }


def enqueue_experiment(jobs, store: EvaluationStore, project_id: str, owner_id: str,
                       dataset_id: Any, evaluator_name: Any, evaluator_version: Any) -> EvaluationJob:
    if not evaluator_matches(evaluator_name, evaluator_version):
        raise ExperimentParameterError("只支持当前内置评分器及其版本")
    load_frozen_dataset(store, dataset_id)
    return jobs.submit(project_id, owner_id, KIND, {
        "dataset_id": dataset_id,
        "evaluator": {"name": evaluator_name, "version": evaluator_version},
    })


def get_experiment_job(jobs, project_id: str, owner_id: str, job_id: str) -> EvaluationJob:
    job = jobs.get(job_id, project_id, owner_id)
    if job is None or job.kind != KIND:
        raise ExperimentJobNotFound("实验作业不存在")
    return job


def list_experiments(jobs, project_id: str, owner_id: str, *, offset: int = 0,
                     limit: int = 10) -> dict:
    rows, total = jobs.list_jobs(project_id, owner_id, kind=KIND, offset=offset, limit=limit)
    return {"total": total, "offset": max(0, offset), "limit": min(100, max(1, limit)),
            "jobs": [_job_view(job) for job in rows]}


def _verified_run(store: EvaluationStore, job: EvaluationJob, dataset: dict) -> dict:
    result = job.result if isinstance(job.result, dict) else {}
    run_id = result.get("evaluation_run_id")
    request = job.request if isinstance(job.request, dict) else {}
    dataset_id = request.get("dataset_id")
    requested = request.get("evaluator") if isinstance(request.get("evaluator"), dict) else {}
    if not isinstance(run_id, str) or not run_id:
        raise ExperimentResultCorrupt("实验结果的运行引用缺失")
    try:
        run = store.get("run", run_id)
    except (FileNotFoundError, ValueError):
        raise ExperimentResultCorrupt("实验结果的运行引用已不可读") from None
    manifest = run.get("manifest") if isinstance(run.get("manifest"), dict) else {}
    target = manifest.get("target") if isinstance(manifest.get("target"), dict) else {}
    evaluator = manifest.get("evaluator") if isinstance(manifest.get("evaluator"), dict) else {}
    result = job.result if isinstance(job.result, dict) else {}
    snapshot_id = run.get("snapshot_id")
    # 历史评分身份以「作业请求 + 运行 manifest + 已保存快照」为准，不引用当前内置评分器：
    # 服务升级后旧作业仍可读取，但身份必须三者一致。
    if (
        run.get("dataset_id") != dataset_id
        or manifest.get("job_id") != job.job_id
        or target.get("kind") != "agent_trace"
        or target.get("reference") != dataset_id
        or not isinstance(requested.get("name"), str) or not requested["name"]
        or not isinstance(requested.get("version"), str) or not requested["version"]
        or evaluator.get("name") != requested["name"]
        or evaluator.get("version") != requested["version"]
        or not isinstance(evaluator.get("method"), str) or not evaluator["method"]
        or not isinstance(manifest.get("output_stage"), str) or not manifest["output_stage"]
        or not isinstance(snapshot_id, str) or not snapshot_id
        or result.get("snapshot_id") != snapshot_id
    ):
        raise ExperimentResultCorrupt("实验结果的运行归属或评分身份与作业不一致")
    try:
        snapshot = store.get("snapshot", snapshot_id)
    except (FileNotFoundError, ValueError):
        raise ExperimentResultCorrupt("实验结果的评分配置快照已不可读") from None
    snapshot_evaluator = snapshot.get("evaluator") if isinstance(snapshot.get("evaluator"), dict) else {}
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("kind") != KIND
        or snapshot.get("dataset_id") != dataset_id
        or snapshot_evaluator != {
            "name": evaluator["name"], "version": evaluator["version"], "method": evaluator["method"],
        }
        or snapshot.get("output_stage") != manifest["output_stage"]
    ):
        raise ExperimentResultCorrupt("实验结果的评分配置快照与运行不一致")
    try:
        scores = read_case_scores(store, run, _case_ids(dataset))
    except (ValueError, FileNotFoundError, OSError):
        raise ExperimentResultCorrupt("实验结果的评分引用缺失或与数据集案例不一致") from None
    return {
        "run": run,
        "scores": scores,
        "snapshot_id": snapshot_id,
        "versions": manifest.get("versions") if isinstance(manifest.get("versions"), dict) else {},
        "identity": {
            "name": evaluator["name"], "version": evaluator["version"],
            "method": evaluator["method"], "output_stage": manifest["output_stage"],
        },
    }


def _summary_view(data: dict) -> dict:
    scores = data["scores"]
    total = len(scores)
    counts = {status: 0 for status in STATUSES}
    cases = []
    for case_id in sorted(scores):
        score = scores[case_id]
        status = score.get("status", "scored")
        counts[status] = counts.get(status, 0) + 1
        cases.append({"case_id": case_id, "status": status, "metrics": score.get("metrics") or {}})
    return {
        "snapshot_id": data["snapshot_id"],
        "versions": data["versions"],
        "total": total,
        "counts": counts,
        "coverage": counts["scored"] / total if total else None,
        "cases": cases,
    }


def get_experiment_detail(jobs, store: EvaluationStore, project_id: str, owner_id: str,
                          job_id: str) -> dict:
    job = get_experiment_job(jobs, project_id, owner_id, job_id)
    view = _job_view(job)
    view["error"] = (job.error or "")[:_SAFE_ERROR_CHARS] or None
    if job.status != "completed":
        view["result"] = None
        return view
    dataset = load_frozen_dataset(store, job.request.get("dataset_id"))
    data = _verified_run(store, job, dataset)
    summary = _summary_view(data)
    summary["evaluation_run_id"] = (job.result or {}).get("evaluation_run_id")
    view["result"] = summary
    return view


def cancel_experiment(jobs, project_id: str, owner_id: str, job_id: str) -> dict:
    job = get_experiment_job(jobs, project_id, owner_id, job_id)
    updated = jobs.cancel(job.job_id, project_id, owner_id) or job
    return {"job_id": updated.job_id, "status": updated.status}


def compare_experiments(jobs, store: EvaluationStore, project_id: str, owner_id: str,
                        baseline_job_id: str, candidate_job_id: str) -> dict:
    if baseline_job_id == candidate_job_id:
        raise ExperimentParameterError("基线和候选必须是两个不同的作业")
    baseline_job = get_experiment_job(jobs, project_id, owner_id, baseline_job_id)
    candidate_job = get_experiment_job(jobs, project_id, owner_id, candidate_job_id)
    for job in (baseline_job, candidate_job):
        if job.status != "completed":
            raise ExperimentConflict("只有已完成的实验才能比较")
    baseline_dataset_id = baseline_job.request.get("dataset_id")
    candidate_dataset_id = candidate_job.request.get("dataset_id")
    if baseline_dataset_id != candidate_dataset_id:
        raise ExperimentConflict("两次实验使用的数据集不同，不能比较")
    dataset = load_frozen_dataset(store, baseline_dataset_id)
    baseline_data = _verified_run(store, baseline_job, dataset)
    candidate_data = _verified_run(store, candidate_job, dataset)
    if baseline_data["identity"] != candidate_data["identity"]:
        raise ExperimentConflict("两次实验的评分器名称、版本或输出阶段不同，不能比较")
    try:
        comparison = compare_runs(store, baseline_job.result["evaluation_run_id"],
                                  candidate_job.result["evaluation_run_id"])
    except ValueError as exc:
        raise ExperimentConflict(str(exc)) from None
    return {
        "dataset_id": baseline_dataset_id,
        "evaluator": baseline_data["identity"],
        "comparison": asdict(comparison),
    }

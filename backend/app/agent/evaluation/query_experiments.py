"""P1 问数实验服务：独立 kind/阶段，复用队列、存储、runner 与共享差异报告。

反馈阶段经 query_weather_replay 走 get_weather_data 生产路径离线回放（唯一计划
变化是反馈处理逻辑候选版本）；回答阶段按变体选取录制的实际回答，两侧录制输出
以变体引用关联到相同输入，快照记录所选变体与录制摘要。
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict
from typing import Any

import structlog

from app.utils.path_config import get_data_registry

from .contracts import CaseScore, EvaluationTarget, EvaluatorVersion, RunManifest
from .diff_report import build_comparison_report
from .jobs import EvaluationJob, EvaluationRequestError
from .query_eval import (
    ANSWER_EVALUATOR,
    FEEDBACK_EVALUATOR,
    FEEDBACK_VARIANTS,
    PLANNED_ITEM,
    PLANNED_ITEM_ANSWER,
    STAGE_ANSWER,
    STAGE_FEEDBACK,
    KIND_ANSWER,
    KIND_FEEDBACK,
    ExperimentDatasetInvalid as _DatasetInvalid,
    ExperimentDatasetNotFound as _DatasetNotFound,
    ExperimentParameterError as _ParameterError,
    load_query_dataset,
    score_query_answer,
    score_query_feedback,
)
from .query_weather_replay import preflight_frozen_coverage, replay_query_feedback
from .runner import compare_runs, run_evaluation
from .store import EvaluationStore, _canonical_json, _digest

logger = structlog.get_logger(__name__)
_MAX_PROGRESS = 99
_KIND_STAGE = {KIND_FEEDBACK: STAGE_FEEDBACK, KIND_ANSWER: STAGE_ANSWER}
_KIND_EVALUATOR = {KIND_FEEDBACK: FEEDBACK_EVALUATOR, KIND_ANSWER: ANSWER_EVALUATOR}


class QueryExperimentNotFound(Exception):
    """作业不存在、属于其他项目/用户或不是问数实验 kind。"""


class QueryExperimentDatasetNotFound(Exception):
    """数据集不存在、属于其他范围或不是该阶段的冻结数据集。"""


class QueryExperimentDatasetInvalid(Exception):
    """冻结数据集结构损坏或案例不可用。"""


class QueryExperimentParameterError(Exception):
    """请求参数与内置评分器、阶段或变体不符（422）。"""


class QueryExperimentResultCorrupt(Exception):
    """作业结果引用的运行/评分与作业不一致（409）。"""


class QueryExperimentConflict(Exception):
    """作业未完成、数据集或评分身份不一致，不能比较（409）。"""


def stage_for_kind(kind: Any) -> str:
    stage = _KIND_STAGE.get(kind)
    if stage is None:
        raise QueryExperimentNotFound("实验作业不存在")
    return stage


def evaluator_for_stage(stage: str) -> dict:
    return FEEDBACK_EVALUATOR if stage == STAGE_FEEDBACK else ANSWER_EVALUATOR


def normalize_variant(variant: Any, stage: str) -> str | None:
    if stage == STAGE_FEEDBACK:
        if variant not in FEEDBACK_VARIANTS:
            raise QueryExperimentParameterError("反馈阶段变体必须是 legacy 或 gap_communicated")
        return variant
    if not isinstance(variant, str) or not variant:
        raise QueryExperimentParameterError("回答阶段必须选择一个已录制的回答变体")
    return variant


def _variant_available(dataset: dict, stage: str, variant: str | None) -> bool:
    if stage != STAGE_ANSWER:
        return True
    return all(isinstance(case.get("answer_variants"), dict)
               and variant in case["answer_variants"] for case in dataset["cases"])


def _dataset_answer_source(dataset: dict) -> str:
    sources = {case.get("answer_source") or "recorded" for case in dataset.get("cases") or []}
    if sources == {"recorded"}:
        return "recorded"
    if sources == {"synthetic"}:
        return "synthetic"
    if len(sources) > 1:
        return "mixed"
    return "unknown"


def enqueue_query_experiment(jobs, store: EvaluationStore, project_id: str, owner_id: str,
                             *, dataset_id: Any, kind: str, evaluator_name: Any,
                             evaluator_version: Any, variant: Any = None) -> EvaluationJob:
    stage = stage_for_kind(kind)
    builtin = evaluator_for_stage(stage)
    if (evaluator_name, evaluator_version) != (builtin["name"], builtin["version"]):
        raise QueryExperimentParameterError(
            f"只支持当前内置评分器 {builtin['name']} v{builtin['version']}")
    variant = normalize_variant(variant, stage)
    try:
        dataset = load_query_dataset(store, dataset_id, stage)
    except (_DatasetNotFound, _DatasetInvalid) as exc:
        raise QueryExperimentDatasetNotFound(str(exc)) from None
    if not _variant_available(dataset, stage, variant):
        raise QueryExperimentParameterError(
            f"数据集缺少变体 {variant} 的录制回答；请核对录制版本后重新提交")
    request = {"dataset_id": dataset_id,
               "evaluator": {"name": builtin["name"], "version": builtin["version"]}}
    if variant is not None:
        request["variant"] = variant
    if stage == STAGE_ANSWER:
        request["answer_source"] = _dataset_answer_source(dataset)
    return jobs.submit(project_id, owner_id, kind, request)


_FINGERPRINTS: dict | None = None


def query_code_fingerprints() -> dict:
    """反馈执行代码指纹（回放驱动 + 生产工具）：缺失依赖时显式报错，不打桩。"""
    global _FINGERPRINTS
    if _FINGERPRINTS is None:
        import hashlib
        from pathlib import Path

        import app.agent.evaluation.query_weather_replay as replay_module
        import app.tools.query.get_weather_data.tool as tool_module

        _FINGERPRINTS = {
            "replay_code": hashlib.sha256(Path(replay_module.__file__).read_bytes()).hexdigest(),
            "tool_code": hashlib.sha256(Path(tool_module.__file__).read_bytes()).hexdigest(),
        }
    return _FINGERPRINTS


def make_query_experiment_handler(store: EvaluationStore):
    """Build a handler bound to the given store scope (offline CLI/tests and worker)."""

    async def query_experiment_handler(job: EvaluationJob, progress) -> dict:
        request = job.request if isinstance(job.request, dict) else {}
        stage = stage_for_kind(job.kind)
        builtin = evaluator_for_stage(stage)
        evaluator = request.get("evaluator") if isinstance(request.get("evaluator"), dict) else {}
        if (evaluator.get("name"), evaluator.get("version")) != (builtin["name"], builtin["version"]):
            raise EvaluationRequestError(
                f"评分器版本不可用，请按当前内置评分器 {builtin['name']} v{builtin['version']} 重新提交")
        variant = normalize_variant(request.get("variant"), stage)
        dataset = await asyncio.to_thread(load_query_dataset, store, request.get("dataset_id"), stage)
        versions = {"dataset_schema": dataset["schema_version"], "scorer": evaluator["version"],
                    "stage": stage, "variant": variant}
        if stage == STAGE_FEEDBACK:
            # 反馈执行代码指纹：比较时用于验证差异确由变体引起（非计划差异拒绝对照）。
            versions.update(await asyncio.to_thread(query_code_fingerprints))
        if stage == STAGE_ANSWER:
            recordings = {}
            for case in dataset["cases"]:
                answer = case["answer_variants"][variant]
                recordings[case["id"]] = {
                    "digest": _digest(_canonical_json(answer)),
                    "shape": "open_text" if isinstance(answer, str) else "structured",
                    "source": case.get("answer_source") or "recorded",
                }
            versions["recordings"] = recordings
        snapshot = {"kind": job.kind, "dataset_id": request.get("dataset_id"),
                    "stage": stage, "evaluator": dict(builtin),
                    "versions": versions, "variant": variant}
        snapshot_id = await asyncio.to_thread(store.put, "snapshot", snapshot)
        manifest = RunManifest(
            target=EvaluationTarget("task_result", request.get("dataset_id")),
            evaluator=EvaluatorVersion(builtin["name"], builtin["version"], builtin["method"]),
            output_stage=stage,
            versions=versions,
            job_id=job.job_id,
            execution_details={"answer_source": "recorded_offline"} if stage == STAGE_ANSWER else {},
        )
        total_cases = len(dataset["cases"])
        if stage == STAGE_FEEDBACK:
            # 作业级预检：夹具未命中直接使作业失败并明确报缺证，不让
            # continue_on_case_error 把缺口吞成单案例评分失败。
            for case in dataset["cases"]:
                await asyncio.to_thread(preflight_frozen_coverage, case)

        async def on_progress(done: int, total: int) -> None:
            total = total or total_cases
            await progress(min(_MAX_PROGRESS, int(done * 100 / max(1, total))))

        async def execute(case: dict, _snapshot: dict) -> dict:
            # 执行器只拿业务输入白名单（params + 冻结数据源）；expected 不进入执行路径。
            if stage == STAGE_FEEDBACK:
                return await replay_query_feedback(case, variant=variant)
            # 回答阶段：按变体选取录制的实际回答（同 dataset_id 两侧可不同）。
            return {"answer": case["answer_variants"][variant],
                    "answer_variant": variant,
                    "answer_source": case.get("answer_source") or "recorded"}

        def evaluate(case: dict, output: dict) -> CaseScore:
            if stage == STAGE_FEEDBACK:
                return score_query_feedback(case, output["feedback"])
            return score_query_answer(case, output["answer"])

        evaluation_run_id = await run_evaluation(
            store, request["dataset_id"], snapshot_id, execute, evaluate,
            manifest=manifest, on_progress=on_progress, continue_on_case_error=True,
        )
        return {"evaluation_run_id": evaluation_run_id, "snapshot_id": snapshot_id}

    return query_experiment_handler


def _deployment_handler(job: EvaluationJob, progress) -> dict:
    """部署 worker 使用的 handler：按 job 项目/所有者打开对应范围的存储。"""
    store = EvaluationStore(get_data_registry() / "evaluations", job.project_id, job.owner_id)
    return make_query_experiment_handler(store)(job, progress)


def register_query_handlers(project_id: str) -> None:
    """Idempotently expose both query kinds to the worker of this project."""
    from .jobs import register_evaluation_handler

    register_evaluation_handler(project_id, KIND_FEEDBACK, _deployment_handler)
    register_evaluation_handler(project_id, KIND_ANSWER, _deployment_handler)


def get_query_experiment_job(jobs, project_id: str, owner_id: str, job_id: str) -> EvaluationJob:
    job = jobs.get(job_id, project_id, owner_id)
    if job is None or job.kind not in (KIND_FEEDBACK, KIND_ANSWER):
        raise QueryExperimentNotFound("实验作业不存在")
    return job


def list_query_experiments(jobs, project_id: str, owner_id: str, *, offset: int = 0,
                           limit: int = 10) -> dict:
    """两阶段合并时间线：一次 SQL 统一排序截页，total 同条件（避免双重分页）。"""
    rows, total = jobs.list_jobs_multi(project_id, owner_id,
                                       kinds=(KIND_FEEDBACK, KIND_ANSWER),
                                       offset=offset, limit=limit)
    return {"total": total, "offset": max(0, offset),
            "limit": min(100, max(1, limit)), "jobs": [_job_view(job) for job in rows]}


def _job_view(job: EvaluationJob) -> dict:
    request = job.request if isinstance(job.request, dict) else {}
    evaluator = request.get("evaluator") if isinstance(request.get("evaluator"), dict) else {}
    run_id = (job.result or {}).get("evaluation_run_id") if job.status == "completed" else None
    stage = stage_for_kind(job.kind) if job.kind in _KIND_STAGE else job.kind
    source = request.get("answer_source") if stage == STAGE_ANSWER else "offline_replay"
    if not isinstance(source, str) or not source:
        source = "unknown"
    return {
        "job_id": job.job_id,
        "kind": job.kind,
        "stage": stage,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "dataset_id": request.get("dataset_id"),
        "evaluator": {"name": evaluator.get("name"), "version": evaluator.get("version")},
        "variant": request.get("variant") if isinstance(request.get("variant"), str) else None,
        "source": source,
        "progress": job.progress,
        "status": job.status,
        "evaluation_run_id": run_id if isinstance(run_id, str) else None,
    }


def _verified_query_run(store: EvaluationStore, job: EvaluationJob, dataset: dict) -> dict:
    result = job.result if isinstance(job.result, dict) else {}
    run_id = result.get("evaluation_run_id")
    request = job.request if isinstance(job.request, dict) else {}
    dataset_id = request.get("dataset_id")
    stage = stage_for_kind(job.kind)
    requested = request.get("evaluator") if isinstance(request.get("evaluator"), dict) else {}
    if not isinstance(run_id, str) or not run_id:
        raise QueryExperimentResultCorrupt("实验结果的运行引用缺失")
    try:
        run = store.get("run", run_id)
    except (FileNotFoundError, ValueError):
        raise QueryExperimentResultCorrupt("实验结果的运行引用已不可读") from None
    manifest = run.get("manifest") if isinstance(run.get("manifest"), dict) else {}
    target = manifest.get("target") if isinstance(manifest.get("target"), dict) else {}
    evaluator = manifest.get("evaluator") if isinstance(manifest.get("evaluator"), dict) else {}
    snapshot_id = run.get("snapshot_id")
    result_snapshot_id = result.get("snapshot_id")
    if (
        run.get("dataset_id") != dataset_id
        or manifest.get("job_id") != job.job_id
        or target.get("kind") != "task_result"
        or target.get("reference") != dataset_id
        or not isinstance(requested.get("name"), str) or not requested["name"]
        or not isinstance(requested.get("version"), str) or not requested["version"]
        or evaluator.get("name") != requested["name"]
        or evaluator.get("version") != requested["version"]
        or not isinstance(evaluator.get("method"), str) or not evaluator["method"]
        or not isinstance(manifest.get("output_stage"), str) or not manifest["output_stage"]
        or not isinstance(snapshot_id, str) or not snapshot_id
        or result_snapshot_id != snapshot_id
    ):
        raise QueryExperimentResultCorrupt("实验结果的运行归属或评分身份与作业不一致")
    try:
        snapshot = store.get("snapshot", snapshot_id)
    except (FileNotFoundError, ValueError):
        raise QueryExperimentResultCorrupt("实验结果的评分配置快照已不可读") from None
    snapshot_evaluator = snapshot.get("evaluator") if isinstance(snapshot.get("evaluator"), dict) else {}
    manifest_versions = manifest.get("versions") if isinstance(manifest.get("versions"), dict) else {}
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("kind") != job.kind
        or snapshot.get("dataset_id") != dataset_id
        or snapshot.get("stage") != manifest["output_stage"]
        or snapshot.get("variant") != request.get("variant")
        or manifest_versions.get("variant") != request.get("variant")
        or snapshot_evaluator != {
            "name": evaluator["name"], "version": evaluator["version"], "method": evaluator["method"],
        }
    ):
        raise QueryExperimentResultCorrupt("实验结果的评分配置快照与运行不一致")
    if stage == STAGE_FEEDBACK and not (
        isinstance(manifest_versions.get("replay_code"), str) and manifest_versions["replay_code"]
        and isinstance(manifest_versions.get("tool_code"), str) and manifest_versions["tool_code"]
    ):
        raise QueryExperimentResultCorrupt("反馈实验缺少执行代码指纹，无法验证版本身份")
    from .runner import read_case_scores

    case_ids = {case["id"] for case in dataset["cases"]}
    try:
        scores = read_case_scores(store, run, case_ids)
    except (ValueError, FileNotFoundError, OSError):
        raise QueryExperimentResultCorrupt("实验结果的评分引用缺失或与数据集案例不一致") from None
    return {
        "run": run,
        "scores": scores,
        "snapshot_id": snapshot_id,
        "versions": manifest.get("versions") if isinstance(manifest.get("versions"), dict) else {},
        "identity": {"name": evaluator["name"], "version": evaluator["version"],
                     "method": evaluator["method"], "output_stage": manifest["output_stage"]},
    }


def _query_output_projector(value: Any) -> Any:
    """按字段白名单投影问数输出：不透传完整嵌套结构，也不盲目截断。

    反馈输出保留工具原始返回摘要与模型可见消息摘要（生产序列化），证明 partial
    缺口等关键信息最终到达模型。
    """
    if not isinstance(value, dict):
        return value
    raw = value.get("feedback_raw")
    message = value.get("feedback")
    answer = value.get("answer")
    if isinstance(raw, dict):
        projected = {key: raw[key] for key in
                     ("status", "success", "record_count", "error", "summary",
                      "data_complete", "coverage", "missing_note") if key in raw}
        data = raw.get("data")
        if isinstance(data, list):
            projected["data_rows"] = len(data)
            projected["data_head"] = data[:3]
        if isinstance(value.get("data_source_returns"), list):
            projected["data_source_returns"] = value["data_source_returns"]
        if isinstance(message, str):
            projected["model_message_chars"] = len(message)
            projected["model_message_head"] = message[:240]
        return projected
    if answer is not None:
        if isinstance(answer, dict):
            projected = {key: answer[key] for key in ("status", "scope", "key_figures")
                         if key in answer}
            projected["shape"] = "structured"
            return projected
        return {"open_answer": str(answer)[:300], "shape": "open_text"}
    return value


def get_query_experiment_detail(jobs, store: EvaluationStore, project_id: str, owner_id: str,
                                job_id: str) -> dict:
    job = get_query_experiment_job(jobs, project_id, owner_id, job_id)
    stage = stage_for_kind(job.kind)
    view = _job_view(job)
    view["error"] = (job.error or "")[:500] or None
    if job.status != "completed":
        view["result"] = None
        return view
    try:
        dataset = load_query_dataset(store, job.request.get("dataset_id"), stage)
    except (_DatasetNotFound, _DatasetInvalid) as exc:
        raise QueryExperimentResultCorrupt(str(exc)) from None
    data = _verified_query_run(store, job, dataset)
    request = job.request if isinstance(job.request, dict) else {}
    scores = data["scores"]
    counts = {status: 0 for status in ("scored", "unknown", "unsupported", "failed")}
    cases = []
    for case_id in sorted(scores):
        score = scores[case_id]
        status = score.get("status", "scored")
        counts[status] = counts.get(status, 0) + 1
        cases.append({"case_id": case_id, "status": status, "metrics": score.get("metrics") or {}})
    total = len(cases)
    result_source = "offline_replay"
    if stage == STAGE_ANSWER:
        recordings = data["versions"].get("recordings")
        sources = {
            entry.get("source") for entry in (recordings or {}).values()
            if isinstance(entry, dict) and isinstance(entry.get("source"), str)
        }
        result_source = (sources.pop() if len(sources) == 1
                         else "mixed" if sources else "unknown")
    view["result"] = {
        "evaluation_run_id": (job.result or {}).get("evaluation_run_id"),
        "snapshot_id": data["snapshot_id"],
        "versions": data["versions"],
        "variant": data["versions"].get("variant", request.get("variant")),
        "source": result_source,
        "total": total,
        "counts": counts,
        "coverage": counts["scored"] / total if total else None,
        "cases": cases,
    }
    return view


def cancel_query_experiment(jobs, project_id: str, owner_id: str, job_id: str) -> dict:
    job = get_query_experiment_job(jobs, project_id, owner_id, job_id)
    updated = jobs.cancel(job.job_id, project_id, owner_id) or job
    return {"job_id": updated.job_id, "status": updated.status}


def compare_query_experiments(jobs, store: EvaluationStore, project_id: str, owner_id: str,
                              baseline_job_id: str, candidate_job_id: str) -> dict:
    if baseline_job_id == candidate_job_id:
        raise QueryExperimentParameterError("基线和候选必须是两个不同的作业")
    baseline_job = get_query_experiment_job(jobs, project_id, owner_id, baseline_job_id)
    candidate_job = get_query_experiment_job(jobs, project_id, owner_id, candidate_job_id)
    stage = stage_for_kind(baseline_job.kind)
    if candidate_job.kind != baseline_job.kind:
        raise QueryExperimentConflict("反馈与回答实验分属不同阶段，不能直接比较")
    for job in (baseline_job, candidate_job):
        if job.status != "completed":
            raise QueryExperimentConflict("只有已完成的实验才能比较")
    baseline_dataset_id = baseline_job.request.get("dataset_id")
    candidate_dataset_id = candidate_job.request.get("dataset_id")
    if baseline_dataset_id != candidate_dataset_id:
        raise QueryExperimentConflict("两次实验使用的数据集不同，不能比较")
    try:
        dataset = load_query_dataset(store, baseline_dataset_id, stage)
    except (_DatasetNotFound, _DatasetInvalid) as exc:
        raise QueryExperimentConflict(str(exc)) from None
    baseline_data = _verified_query_run(store, baseline_job, dataset)
    candidate_data = _verified_query_run(store, candidate_job, dataset)
    if baseline_data["identity"] != candidate_data["identity"]:
        raise QueryExperimentConflict("两次实验的评分器名称、版本或输出阶段不同，不能比较")
    try:
        comparison = compare_runs(store, baseline_job.result["evaluation_run_id"],
                                  candidate_job.result["evaluation_run_id"])
    except ValueError as exc:
        raise QueryExperimentConflict(str(exc)) from None

    planned_changes = []
    baseline_variant = baseline_data["versions"].get("variant")
    candidate_variant = candidate_data["versions"].get("variant")
    if stage == STAGE_FEEDBACK:
        # 非计划差异守门：两侧反馈执行代码指纹必须一致，差异才能归因于变体。
        fingerprints = ("replay_code", "tool_code")
        if any(baseline_data["versions"].get(key) != candidate_data["versions"].get(key)
               for key in fingerprints):
            raise QueryExperimentConflict(
                "两次实验的反馈执行代码指纹不一致：差异不能归因于变体，请用同一代码重新执行")
        if baseline_variant != candidate_variant:
            planned_changes = [{"item": PLANNED_ITEM,
                                "baseline": baseline_variant, "candidate": candidate_variant}]
    elif stage == STAGE_ANSWER and baseline_variant != candidate_variant:
        # 回答阶段也记录两侧实际选择；来源（recorded/synthetic）随录制摘要一并归档，
        # 合成对不得归因为真实模型改进。
        def _side_source(versions: dict) -> str:
            recordings = versions.get("recordings") if isinstance(versions.get("recordings"), dict) else {}
            sources = {entry.get("source") for entry in recordings.values() if isinstance(entry, dict)}
            return sources.pop() if len(sources) == 1 else ("mixed" if sources else "unknown")

        planned_changes = [{
            "item": PLANNED_ITEM_ANSWER,
            "baseline": baseline_variant, "candidate": candidate_variant,
            "baseline_source": _side_source(baseline_data["versions"]),
            "candidate_source": _side_source(candidate_data["versions"]),
        }]
    report = build_comparison_report(
        scenario=stage, stage=stage, dataset_id=baseline_dataset_id,
        dataset_name=dataset.get("name"),
        dataset_digest=baseline_dataset_id,
        baseline={"job_id": baseline_job.job_id, "run_id": baseline_job.result["evaluation_run_id"],
                  "snapshot_id": baseline_data["snapshot_id"], "evaluator": baseline_data["identity"],
                  "versions": baseline_data["versions"], "scores": baseline_data["scores"],
                  "outputs": baseline_data["run"].get("outputs") or {},
                  "dataset_digest": baseline_dataset_id},
        candidate={"job_id": candidate_job.job_id, "run_id": candidate_job.result["evaluation_run_id"],
                   "snapshot_id": candidate_data["snapshot_id"], "evaluator": candidate_data["identity"],
                   "versions": candidate_data["versions"], "scores": candidate_data["scores"],
                   "outputs": candidate_data["run"].get("outputs") or {},
                   "dataset_digest": baseline_dataset_id},
        comparison=asdict(comparison), dataset_cases=dataset["cases"],
        planned_changes=planned_changes, binary_metric="correct",
        expected_of=lambda case: case.get("expected"),
        evidence_of=lambda case: case.get("source_refs") or None,
        output_projector=_query_output_projector,
    )
    return {"dataset_id": baseline_dataset_id, "stage": stage, "report": report}

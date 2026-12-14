"""Frozen trace re-scoring experiments: worker handler and comparison flow."""
import asyncio
import json
import sqlite3

import pytest

from app.agent.evaluation import experiments
from app.agent.evaluation.context_assessment import EVALUATOR_NAME, EVALUATOR_VERSION
from app.agent.evaluation.jobs import EvaluationJobs
from app.agent.evaluation.store import EvaluationStore, _filesystem_path
from app.agent.evaluation.trace_dataset import build_frozen_dataset

PROJECT, OWNER = "exp-project", "exp-owner"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(experiments, "get_data_registry", lambda: tmp_path)
    store = EvaluationStore(tmp_path / "evaluations", PROJECT, OWNER)
    jobs = EvaluationJobs(tmp_path / "evaluations")
    return store, jobs


def _scored_diagnostic():
    return {
        "steps_recorded": True, "reason": None,
        "summary": {
            "evaluator": {"name": EVALUATOR_NAME, "version": EVALUATOR_VERSION, "method": "code"},
            "status": "available",
            "checks": {"pass": 1, "fail": 0, "unknown": 0},
            "checks_by_name": {"context_assembly": {"pass": 1, "fail": 0, "unknown": 0}},
            "process": {"tool_calls": 1, "failed_tool_calls": 0, "repeated_tool_calls": 0},
            "coverage": {"session_steps": 1},
            "run": {"status": "completed"},
        },
    }


def _no_context_diagnostic():
    return {"steps_recorded": False, "reason": "no_context_steps", "summary": None}


def _incomplete_diagnostic():
    return {"steps_recorded": False, "reason": "context_scan_incomplete", "summary": None,
            "coverage": {"scan_truncated": True, "unreadable_records": 0}}


def _build_dataset(store, diagnostics):
    entries = [
        (f"session-{index}", f"run-{index}", diagnostic)
        for index, diagnostic in enumerate(diagnostics)
    ]
    dataset = build_frozen_dataset("实验集", entries)
    return store.put("dataset", dataset)


def _submit(jobs, dataset_id, *, version=None, kind=experiments.KIND):
    return jobs.submit(PROJECT, OWNER, kind, {
        "dataset_id": dataset_id,
        "evaluator": {"name": experiments.EVALUATOR["name"],
                      "version": version or experiments.EVALUATOR["version"]},
    })


async def _consume(jobs, project=PROJECT):
    return await jobs.poll_once(project, {experiments.KIND: experiments.frozen_trace_rescore_handler})


@pytest.mark.asyncio
async def test_two_jobs_score_frozen_diagnostics_and_compare_is_identical(env):
    store, jobs = env
    dataset_id = _build_dataset(store, [
        _scored_diagnostic(), _no_context_diagnostic(), _incomplete_diagnostic(),
    ])
    first = await _consume_with_submit(jobs, dataset_id)
    second = await _consume_with_submit(jobs, dataset_id)
    assert first.status == second.status == "completed"
    assert first.result["evaluation_run_id"] != second.result["evaluation_run_id"]
    run = store.get("run", first.result["evaluation_run_id"])
    assert run["manifest"]["job_id"] == first.job_id
    assert run["manifest"]["target"] == {"kind": "agent_trace", "reference": dataset_id}
    assert run["manifest"]["evaluator"]["name"] == experiments.EVALUATOR["name"]
    assert run["manifest"]["versions"]["frozen_dataset_schema"] == 1
    assert run["manifest"]["versions"]["score_evaluator"] == experiments.EVALUATOR["version"]
    statuses = sorted(
        store.get("score", score_id)["status"] for score_id in run["score_ids"].values()
    )
    assert statuses == ["scored", "unknown", "unsupported"]

    comparison = experiments.compare_experiments(
        jobs, store, PROJECT, OWNER, first.job_id, second.job_id)
    result = comparison["comparison"]
    assert result["total_cases"] == 3
    assert result["paired_count"] == 1
    assert result["paired_coverage"] == pytest.approx(1 / 3)
    assert result["deltas"] and all(value == 0 for value in result["deltas"].values())
    assert all(case["relation"] in {"paired", "lost_scoring", "gained_scoring", "unscored_both"}
               for case in result["cases"])


async def _consume_with_submit(jobs, dataset_id):
    job = _submit(jobs, dataset_id)
    finished = await _consume(jobs)
    assert finished is not None and finished.job_id == job.job_id
    return finished


@pytest.mark.asyncio
async def test_single_case_failure_keeps_the_case_but_job_completes(env, monkeypatch):
    store, jobs = env
    dataset_id = _build_dataset(store, [_scored_diagnostic(), _scored_diagnostic()])
    dataset = store.get("dataset", dataset_id)
    broken_case = dataset["cases"][0]["id"]
    real = experiments.score_context_diagnostic

    def flaky(case, diagnostic):
        if case.get("id") == broken_case:
            raise RuntimeError("single case failed")
        return real(case, diagnostic)

    monkeypatch.setattr(experiments, "score_context_diagnostic", flaky)
    finished = await _consume_with_submit(jobs, dataset_id)
    assert finished.status == "completed"
    run = store.get("run", finished.result["evaluation_run_id"])
    statuses = sorted(
        store.get("score", score_id)["status"] for score_id in run["score_ids"].values()
    )
    assert statuses == ["failed", "scored"]
    assert len(run["score_ids"]) == 2


@pytest.mark.asyncio
async def test_unavailable_evaluator_version_fails_without_switching(env):
    store, jobs = env
    dataset_id = _build_dataset(store, [_scored_diagnostic()])
    _submit(jobs, dataset_id, version="0")
    finished = await _consume(jobs)
    assert finished.status == "failed"
    assert "评分器版本不可用" in (finished.error or "")
    assert finished.result is None


@pytest.mark.asyncio
async def test_wrong_purpose_or_broken_dataset_fails_the_batch(env):
    store, jobs = env
    legacy = store.put("dataset", {"schema_version": 1, "target": "agent_trace",
                                   "cases": [{"id": "trace"}]})
    _submit(jobs, legacy)
    finished = await _consume(jobs)
    assert finished.status == "failed" and finished.result is None

    broken = store.put("dataset", {
        "schema_version": 1, "target": "agent_trace",
        "purpose": "frozen_trace_diagnostics", "name": "broken",
        "cases": [{"id": "same", "session_id": "s", "run_id": "r",
                   "diagnostic": {"steps_recorded": False},
                   "diagnostic_evaluator": {"name": "x", "version": "1"}},
                  {"id": "same", "session_id": "s", "run_id": "r2",
                   "diagnostic": {"steps_recorded": False},
                   "diagnostic_evaluator": {"name": "x", "version": "1"}}],
    })
    _submit(jobs, broken)
    finished = await _consume(jobs)
    assert finished.status == "failed" and finished.result is None


@pytest.mark.asyncio
async def test_cancelled_jobs_never_publish_results(env):
    store, jobs = env
    dataset_id = _build_dataset(store, [_scored_diagnostic()])

    queued = _submit(jobs, dataset_id)
    jobs.cancel(queued.job_id, PROJECT, OWNER)
    assert await _consume(jobs) is None
    assert jobs.get(queued.job_id, PROJECT, OWNER).status == "cancelled"

    # 运行中取消：handler 仍会写出运行工件，但终态与结果必须保持 cancelled/None。
    real_run = experiments.run_evaluation
    started, release = asyncio.Event(), asyncio.Event()

    async def gated(*args, **kwargs):
        run_id = await real_run(*args, **kwargs)
        started.set()
        await release.wait()
        return run_id

    import app.agent.evaluation.experiments as experiments_module
    original = experiments_module.run_evaluation
    experiments_module.run_evaluation = gated
    try:
        running = _submit(jobs, dataset_id)
        consume = asyncio.create_task(_consume(jobs))
        await asyncio.wait_for(started.wait(), timeout=10)
        jobs.cancel(running.job_id, PROJECT, OWNER)
        release.set()
        finished = await consume
    finally:
        experiments_module.run_evaluation = original
    assert finished.status == "cancelled"
    assert finished.result is None
    detail = experiments.get_experiment_detail(jobs, store, PROJECT, OWNER, running.job_id)
    assert detail["status"] == "cancelled" and detail["result"] is None


@pytest.mark.asyncio
async def test_experiments_are_scoped_by_project_user_and_kind(env):
    store, jobs = env
    dataset_id = _build_dataset(store, [_scored_diagnostic()])
    job = _submit(jobs, dataset_id)
    assert jobs.get(job.job_id, "other-project", OWNER) is None
    assert jobs.get(job.job_id, PROJECT, "other-owner") is None
    other_kind = _submit(jobs, dataset_id, kind="other_kind")
    with pytest.raises(experiments.ExperimentJobNotFound):
        experiments.get_experiment_job(jobs, PROJECT, OWNER, other_kind.job_id)
    with pytest.raises(experiments.ExperimentJobNotFound):
        experiments.get_experiment_job(jobs, PROJECT, OWNER, "0" * 32)
    # 本实验队列先被消费；剩下的其他 kind 不会被本实验的 handlers 认领。
    finished = await _consume(jobs)
    assert finished is not None and finished.kind == experiments.KIND
    assert await jobs.poll_once(PROJECT, {experiments.KIND: experiments.frozen_trace_rescore_handler}) is None


@pytest.mark.asyncio
async def test_coverage_drop_and_zero_pairing_are_reported(env, monkeypatch):
    store, jobs = env
    dataset_id = _build_dataset(store, [_scored_diagnostic() for _ in range(10)])
    dataset = store.get("dataset", dataset_id)
    lost_ids = {dataset["cases"][8]["id"], dataset["cases"][9]["id"]}
    real = experiments.score_context_diagnostic

    baseline = await _consume_with_submit(jobs, dataset_id)

    def fail_two(case, diagnostic):
        if case.get("id") in lost_ids:
            raise RuntimeError("evaluation failed")
        return real(case, diagnostic)

    monkeypatch.setattr(experiments, "score_context_diagnostic", fail_two)
    candidate = await _consume_with_submit(jobs, dataset_id)

    def fail_all(case, diagnostic):
        raise RuntimeError("all failed")

    monkeypatch.setattr(experiments, "score_context_diagnostic", fail_all)
    all_failed = await _consume_with_submit(jobs, dataset_id)

    dropped = experiments.compare_experiments(
        jobs, store, PROJECT, OWNER, baseline.job_id, candidate.job_id)["comparison"]
    assert dropped["total_cases"] == 10
    assert dropped["baseline_coverage"] == 1.0
    assert dropped["candidate_coverage"] == 0.8
    assert dropped["paired_count"] == 8
    assert dropped["paired_coverage"] == pytest.approx(0.8)
    lost = {case["case_id"] for case in dropped["cases"] if case["relation"] == "lost_scoring"}
    assert lost == lost_ids
    assert all(value == 0 for value in dropped["deltas"].values())

    empty = experiments.compare_experiments(
        jobs, store, PROJECT, OWNER, baseline.job_id, all_failed.job_id)["comparison"]
    assert empty["paired_count"] == 0
    assert empty["mean_comparison"] == "no_paired_cases"
    assert empty["baseline"] == {} and empty["candidate"] == {} and empty["deltas"] == {}


@pytest.mark.asyncio
async def test_worker_loop_registers_the_builtin_handler_before_fetching(tmp_path, monkeypatch):
    from app.agent.evaluation import jobs as jobs_module
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "exp-worker-project")
    seen = {}
    stop = asyncio.Event()

    class FakeJobs:
        async def poll_once(self, project_id, handlers):
            seen["project"] = project_id
            seen["handlers"] = dict(handlers)
            stop.set()
            return None

    monkeypatch.setattr(jobs_module, "get_evaluation_jobs", lambda: FakeJobs())
    try:
        await jobs_module.evaluation_worker_loop(stop)
    finally:
        jobs_module._handlers.pop("exp-worker-project", None)
    assert seen["project"] == "exp-worker-project"
    assert seen["handlers"][experiments.KIND] is experiments.frozen_trace_rescore_handler


@pytest.mark.asyncio
async def test_historical_identity_remains_readable_after_upgrade(env, monkeypatch):
    store, jobs = env
    dataset_id = _build_dataset(store, [_scored_diagnostic(), _no_context_diagnostic()])
    first = await _consume_with_submit(jobs, dataset_id)
    second = await _consume_with_submit(jobs, dataset_id)
    v1 = dict(experiments.EVALUATOR)
    queued_v1 = _submit(jobs, dataset_id)  # 升级前入队，仍带 v1

    monkeypatch.setattr(experiments, "EVALUATOR", {**v1, "version": "2"})

    # 旧详情仍可按历史身份读取（不依赖当前内置评分器）。
    detail = experiments.get_experiment_detail(jobs, store, PROJECT, OWNER, first.job_id)
    assert detail["status"] == "completed"
    assert detail["result"]["evaluation_run_id"] == first.result["evaluation_run_id"]
    assert detail["evaluator"]["version"] == "1"

    # v1 对 v1 比较仍可读，且标注 v1。
    comparison = experiments.compare_experiments(
        jobs, store, PROJECT, OWNER, first.job_id, second.job_id)
    assert comparison["evaluator"]["version"] == "1"
    assert comparison["evaluator"]["output_stage"] == experiments.OUTPUT_STAGE

    # 排队中的 v1 作业在 v2 服务上明确失败，不静默切换。
    failed = await _consume(jobs)
    assert failed.job_id == queued_v1.job_id and failed.status == "failed"
    assert "评分器版本不可用" in (failed.error or "")

    # 新 v2 作业成功后，v1 对 v2 被拒绝。
    v2_job = await _consume_with_submit(jobs, dataset_id)
    assert v2_job.status == "completed"
    with pytest.raises(experiments.ExperimentConflict):
        experiments.compare_experiments(jobs, store, PROJECT, OWNER, first.job_id, v2_job.job_id)


@pytest.mark.asyncio
async def test_corrupt_snapshot_or_score_references_are_reported_safely(env):
    store, jobs = env
    dataset_id = _build_dataset(store, [_scored_diagnostic(), _scored_diagnostic()])
    job = await _consume_with_submit(jobs, dataset_id)
    detail = experiments.get_experiment_detail(jobs, store, PROJECT, OWNER, job.job_id)
    snapshot_id = detail["result"]["snapshot_id"]
    _filesystem_path(store._path("snapshot", snapshot_id)).unlink()
    with pytest.raises(experiments.ExperimentResultCorrupt) as snapshot_error:
        experiments.get_experiment_detail(jobs, store, PROJECT, OWNER, job.job_id)
    assert "快照" in str(snapshot_error.value)
    assert str(store.root) not in str(snapshot_error.value)

    second = await _consume_with_submit(jobs, dataset_id)
    run = store.get("run", second.result["evaluation_run_id"])
    lost_score = next(iter(run["score_ids"].values()))
    _filesystem_path(store._path("score", lost_score)).unlink()
    with pytest.raises(experiments.ExperimentResultCorrupt) as score_error:
        experiments.get_experiment_detail(jobs, store, PROJECT, OWNER, second.job_id)
    assert "评分引用" in str(score_error.value)
    assert str(store.root) not in str(score_error.value)

    # 作业与运行身份错配：把第三个作业的结果指向第二个作业的运行。
    third = await _consume_with_submit(jobs, dataset_id)
    with sqlite3.connect(jobs.directory / "jobs.sqlite3") as conn:
        conn.execute(
            "UPDATE evaluation_jobs SET result=? WHERE job_id=?",
            (json.dumps({"evaluation_run_id": second.result["evaluation_run_id"]}), third.job_id),
        )
    with pytest.raises(experiments.ExperimentResultCorrupt) as mismatch_error:
        experiments.get_experiment_detail(jobs, store, PROJECT, OWNER, third.job_id)
    assert "归属或评分身份" in str(mismatch_error.value)


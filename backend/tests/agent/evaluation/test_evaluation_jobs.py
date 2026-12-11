import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.agent.evaluation import CaseScore, EvaluationStore, EvaluationTarget, EvaluatorVersion, RunManifest, compare_runs, run_evaluation
from app.agent.evaluation import jobs as jobs_module
from app.agent.evaluation.jobs import EvaluationJobs, RetryEvaluation


@pytest.mark.asyncio
async def test_versioned_run_keeps_failures_and_pairs_only_scored_cases(tmp_path):
    store = EvaluationStore(tmp_path, "demo", "owner")
    dataset_id = store.put("dataset", {"cases": [{"id": code} for code in ("a", "b", "c")]})
    snapshot_id = store.put("snapshot", {"value": 1})
    manifest = RunManifest(EvaluationTarget("rule_model", "batch"), EvaluatorVersion("test", "2"),
                           "checker", {"code": "v1"}, source_trace={"session_id": "source", "run_id": "r1"})
    progress = []

    def baseline(case, _):
        if case["id"] == "b":
            raise RuntimeError("fixture execution failed")
        return {"score": 1}

    def candidate(case, _):
        return {"score": 0 if case["id"] == "a" else 1}

    def evaluator(case, output):
        if case["id"] == "c":
            return CaseScore(status="unknown", details={"reason": "no label"})
        return CaseScore({"accuracy": output["score"]})

    baseline_id = await run_evaluation(store, dataset_id, snapshot_id, baseline, evaluator,
                                       manifest=manifest, continue_on_case_error=True,
                                       on_progress=lambda done, total: progress.append((done, total)))
    candidate_id = await run_evaluation(store, dataset_id, snapshot_id, candidate, evaluator,
                                        manifest=manifest, continue_on_case_error=True)
    assert progress == [(1, 3), (2, 3), (3, 3)]
    run = store.get("run", baseline_id)
    assert run["manifest"]["source_trace"]["run_id"] == "r1"
    assert run["attempt_id"] and run["duration_ms"] >= 0
    assert store.get("score", run["score_ids"]["b"])["status"] == "failed"
    assert store.get("score", run["score_ids"]["b"])["metrics"] == {}
    comparison = compare_runs(store, baseline_id, candidate_id)
    assert comparison.paired_count == 1
    assert comparison.deltas == {"accuracy": -1.0}
    other_manifest = RunManifest(EvaluationTarget("task_result", "batch"), manifest.evaluator,
                                 "final", {"code": "v1"})
    other_id = await run_evaluation(store, dataset_id, snapshot_id, candidate, evaluator, manifest=other_manifest)
    with pytest.raises(ValueError, match="same target"):
        compare_runs(store, baseline_id, other_id)
    repeat = await run_evaluation(store, dataset_id, snapshot_id, candidate, evaluator, manifest=manifest)
    assert repeat != candidate_id


@pytest.mark.asyncio
async def test_durable_job_scope_progress_and_cancel(tmp_path):
    jobs = EvaluationJobs(tmp_path, lease_seconds=10)
    other_process = EvaluationJobs(tmp_path, lease_seconds=10)
    job = jobs.submit("demo", "owner", "rule", {"input_id": "frozen"})
    assert other_process.get(job.job_id, "demo", "other") is None
    started, release = asyncio.Event(), asyncio.Event()

    async def handler(current, progress):
        assert current.request == {"input_id": "frozen"}
        await progress(30)
        started.set()
        await release.wait()
        return {"run_id": "late-result"}

    consumer = asyncio.create_task(other_process.poll_once("demo", {"rule": handler}))
    await started.wait()
    assert jobs.get(job.job_id, "demo", "owner").progress == 30
    assert await jobs.poll_once("demo", {"rule": handler}) is None
    assert jobs.cancel(job.job_id, "demo", "other") is None
    assert jobs.cancel(job.job_id, "demo", "owner").status == "cancelled"
    release.set()
    finished = await consumer
    assert finished.status == "cancelled" and finished.result is None
    assert jobs.attempts(job.job_id, "demo", "owner")[0]["status"] == "cancelled"


def test_reclaim_after_lease_expiry_and_fence_stale_writer(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(jobs_module.time, "time", lambda: clock[0])
    jobs = EvaluationJobs(tmp_path, lease_seconds=10)
    job = jobs.submit("demo", "owner", "rule", {}, max_attempts=2)
    with ThreadPoolExecutor(max_workers=4) as pool:
        claims = list(pool.map(lambda _: EvaluationJobs(tmp_path, lease_seconds=10)._claim("demo", ("rule",)), range(4)))
    first, token1 = next(claim for claim in claims if claim)
    assert sum(claim is not None for claim in claims) == 1
    clock[0] += 11
    second, token2 = jobs._claim("demo", ("rule",))
    assert second.attempt == 2
    jobs._finish(first, token1, result={"run_id": "stale"})
    assert jobs.get(job.job_id, "demo", "owner").status == "running"
    jobs._finish(second, token2, result={"run_id": "fresh"})
    assert jobs.get(job.job_id, "demo", "owner").result == {"run_id": "fresh"}
    assert [item["status"] for item in jobs.attempts(job.job_id, "demo", "owner")] == ["interrupted", "completed"]


@pytest.mark.asyncio
async def test_transient_retry_is_bounded(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(jobs_module.time, "time", lambda: clock[0])
    jobs = EvaluationJobs(tmp_path)
    job = jobs.submit("demo", "owner", "rule", {}, max_attempts=2)

    async def handler(current, progress):
        raise RetryEvaluation("temporary")

    handlers = {"rule": handler}
    first = await jobs.poll_once("demo", handlers)
    assert first.status == "queued" and first.attempt == 1
    assert await jobs.poll_once("demo", handlers) is None
    clock[0] += 5
    second = await jobs.poll_once("demo", handlers)
    assert second.status == "failed" and second.attempt == 2
    assert [item["status"] for item in jobs.attempts(job.job_id, "demo", "owner")] == ["failed", "failed"]

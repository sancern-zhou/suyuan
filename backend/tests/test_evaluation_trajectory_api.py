"""调用轨迹页签接口：管理员守卫、报告作业（子进程 + 文件状态）、按运行诊断。"""
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.dependencies import require_admin_user, require_current_user
from app.auth.models import CurrentUser
from app.api.project_config_routes import get_project_context
from app.services.context_trajectory import ContextTrajectoryStore
from app.services.model_trajectory import ModelTrajectoryStore
from app.agent.evaluation import trajectory_report_jobs
from app.agent.evaluation.context_assessment import EVALUATOR_NAME, EVALUATOR_VERSION
from app.agent.evaluation.contracts import EvaluationTarget, EvaluatorVersion, RunManifest
from app.agent.evaluation.runner import compare_runs, run_evaluation
from app.agent.evaluation.store import EvaluationStore, _filesystem_path
from app.agent.evaluation import experiments
from app.agent.evaluation.jobs import EvaluationJobs
from app.agent.evaluation.trace_dataset import build_frozen_dataset, dataset_digest
from app.agent.evaluation.trace_evaluator import EVALUATOR_VERSION as SCORE_VERSION
from app.agent.evaluation.trace_evaluator import score_context_diagnostic
from app.agent.evaluation.trajectory_report_jobs import TrajectoryReportManager
from app.agent.evaluation.trajectory_report_jobs import normalize_since

@pytest.mark.parametrize("name,expected", [
    ("20261210T051603-all.json", "2026-12-10T05:16:03+00:00"),
    ("20261210T051603123456Z-all.json", "2026-12-10T05:16:03.123456+00:00"),
    ("unknown-all.json", "unknown-all.json"),
])
def test_archive_time_accepts_legacy_and_generation_names(name, expected):
    assert trajectory_report_jobs._archive_time(name) == expected


ADMIN = CurrentUser(id="ops-suncereltd", username="suncereltd", display_name="管理员", is_admin=True)
VIEWER = CurrentUser(id="viewer", username="viewer", display_name="普通用户", is_admin=False)
BASE = "/api/evaluation/trajectory"
DATASET_ID = "0" * 64
DATASET_RUNS = [{"session_id": "s", "run_id": "r"}]
DATASET_PREVIEW_BODY = {"name": "冻结数据集", "runs": DATASET_RUNS}
DATASET_CREATE_BODY = {**DATASET_PREVIEW_BODY, "preview_hash": DATASET_ID}
TRAJECTORY_PATHS = [
    "GET /report", "POST /report", "GET /report/compare", "GET /runs",
    "GET /runs/assessment?session_id=s&run_id=r", "GET /runs/steps?session_id=s&run_id=r",
    "POST /runs/score?session_id=s&run_id=r", "GET /runs/scores/evaluation-run",
    f"GET /datasets/{DATASET_ID}", "POST /datasets/preview", "POST /datasets",
    "GET /experiments/evaluators", "GET /experiments",
    f"GET /experiments/{'0' * 32}", f"POST /experiments/{'0' * 32}/cancel",
    "POST /experiments", "POST /experiments/compare",
    "GET /query-experiments/evaluators", "GET /query-experiments",
    f"GET /query-experiments/{'0' * 32}", f"POST /query-experiments/{'0' * 32}/cancel",
    "POST /query-experiments", "POST /query-experiments/compare",
    "GET /dataset-catalog", f"GET /dataset-catalog/{DATASET_ID}",
    "POST /query-datasets/preview", "POST /query-datasets",
]
REQUEST = "0000000000000-" + "a" * 32
DEAD_PID = 424242


@pytest.fixture
def registry(tmp_path, monkeypatch):
    import app.services.context_trajectory as context_trajectory
    import app.services.model_trajectory as model_trajectory

    monkeypatch.setattr(model_trajectory, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(context_trajectory, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(trajectory_report_jobs, "get_data_registry", lambda: tmp_path)
    import app.api.evaluation_trajectory_routes as routes
    import app.agent.evaluation.experiments as experiments_module
    monkeypatch.setattr(routes, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(routes, "get_evaluation_jobs",
                        lambda: EvaluationJobs(tmp_path / "evaluations"))
    monkeypatch.setattr(experiments_module, "get_data_registry", lambda: tmp_path)
    return tmp_path


def _app(user: CurrentUser, project: str = "test-project") -> FastAPI:
    from app.api import evaluation_trajectory_routes as routes

    app = FastAPI()
    app.include_router(routes.router, prefix="/api/evaluation")
    app.dependency_overrides[require_current_user] = lambda: user
    app.dependency_overrides[get_project_context] = lambda: SimpleNamespace(
        manifest=SimpleNamespace(project=project),
    )
    return app


@pytest.fixture
def client(registry):
    # 事件循环在整个用例期间存活：报告作业是请求之外的后台任务。
    with TestClient(_app(ADMIN)) as test_client:
        yield test_client


def _write_call(session_id, request_name, *, run_id="run-1", messages=None, response=None, started_at=None):
    record = {
        "session_id": session_id, "root_session_id": session_id, "run_id": run_id, "source": "main",
        "request_id": f"0000000000000-{request_name:0<32}",
        "started_at": started_at or "2026-12-09T08:00:00+00:00", "status": "completed",
        "provider": "testprov", "model": "test-model", "token_usage_mode": "chat_completions",
        "request": {"messages": messages or [], "tools": []},
        "response": {"content": (response or {}).get("content", []), "usage": {"input_tokens": 10, "output_tokens": 1}},
        "duration_ms": 1000.0,
    }
    ModelTrajectoryStore().write(record)


def _write_step(session_id, run_id, order, *, phase="iteration", events=None):
    ContextTrajectoryStore().write({
        "schema_version": 1, "session_id": session_id, "run_id": run_id,
        "step_id": f"{order:0>20}-{'0' * 31}1", "mode": "expert", "phase": phase, "iteration": order,
        "started_at": "2026-12-09T08:00:00+00:00", "finished_at": "2026-12-09T08:00:01+00:00",
        "status": "completed", "duration_ms": 1000.0, "events": events or [], "dropped_events": 0,
    })


def _wait_state(client, timeout=60):
    deadline = time.time() + timeout
    status = None
    while time.time() < deadline:
        status = client.get(f"{BASE}/report").json()["status"]
        if status and status.get("state") != "running":
            return status
        time.sleep(0.1)
    raise AssertionError(f"report job did not finish: {status}")


def _generate(client, since=None):
    accepted = client.post(f"{BASE}/report", json={"since": since})
    assert accepted.status_code == 202, accepted.text
    status = _wait_state(client)
    assert status["state"] == "succeeded", status
    return status


def _seed_job_file(directory, **status):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "running.lock").write_text(str(status.get("pid", DEAD_PID)), encoding="utf-8")
    (directory / "status.json").write_text(json.dumps({
        "state": "running", "since": None, "pid": DEAD_PID, "report_pid": None,
        "started_at": "2026-12-10T00:00:00+00:00", "finished_at": None, "requested_by": "someone",
        "scan_seconds": None, "error": None, "archive": None, **status,
    }), encoding="utf-8")


def test_every_trajectory_route_rejects_non_admin(registry):
    client = TestClient(_app(VIEWER))
    bodies = {
        "POST /datasets/preview": DATASET_PREVIEW_BODY,
        "POST /datasets": DATASET_CREATE_BODY,
        "POST /experiments": {"dataset_id": DATASET_ID,
                              "evaluator": {"name": "context_trajectory_checks", "version": "1"}},
        "POST /experiments/compare": {"baseline_job_id": "0" * 32, "candidate_job_id": "1" * 32},
        "POST /query-experiments": {"dataset_id": DATASET_ID, "kind": "query_feedback_rescore",
                                    "evaluator": {"name": "query_feedback_scorer", "version": "1"}},
        "POST /query-experiments/compare": {"baseline_job_id": "0" * 32,
                                            "candidate_job_id": "1" * 32},
        "POST /query-datasets/preview": {"stage": "query_feedback", "name": "样例", "cases": []},
        "POST /query-datasets": {"stage": "query_feedback", "name": "样例", "cases": [],
                                 "preview_hash": DATASET_ID},
    }
    codes = {}
    for path in TRAJECTORY_PATHS:
        method, url = path.split(" ", 1)
        body = bodies.get(path, {"since": None} if method == "POST" else None)
        response = client.request(method, BASE + url, **({"json": body} if method == "POST" else {}))
        codes[path] = response.status_code
    assert codes == {path: 403 for path in TRAJECTORY_PATHS}


def test_report_is_null_before_first_run_and_compare_explains_why(client):
    assert client.get(f"{BASE}/report").json() == {"status": None, "report": None}
    response = client.get(f"{BASE}/report/compare")
    assert response.status_code == 404 and response.json()["detail"] == "report_not_generated"
    assert client.get(f"{BASE}/runs").json() == {"since": None, "generated_at": None, "runs": []}


def test_start_rejects_malformed_and_future_since(client):
    assert client.post(f"{BASE}/report", json={"since": "2026/12/01"}).status_code == 400
    future = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 400 * 86400))
    response = client.post(f"{BASE}/report", json={"since": future})
    assert response.status_code == 400 and "不能晚于今天" in response.json()["detail"]
    assert client.get(f"{BASE}/report").json()["status"] is None  # 校验失败不留半截作业


def test_start_rejects_scope_beyond_scan_budget_before_any_job(client, registry, monkeypatch):
    _write_call("session-1", "a")
    monkeypatch.setattr(trajectory_report_jobs, "MAX_SCAN_INPUT_BYTES", 10)
    response = client.post(f"{BASE}/report", json={"since": None})
    assert response.status_code == 400
    assert "统计范围" in response.json()["detail"] and "30" in response.json()["detail"]
    assert client.get(f"{BASE}/report").json()["status"] is None  # 守卫在锁与作业之前，不占锁
    monkeypatch.setattr(trajectory_report_jobs, "MAX_SCAN_INPUT_BYTES", 10**12)
    assert client.post(f"{BASE}/report", json={"since": None}).status_code == 202
    assert _wait_state(client)["state"] == "succeeded"


def test_scope_input_bytes_matches_scanner_mtime_cutoff(tmp_path, monkeypatch):
    import app.services.model_trajectory as model_trajectory
    monkeypatch.setattr(model_trajectory, "get_data_registry", lambda: tmp_path)
    store = ModelTrajectoryStore()
    store.directory.mkdir(parents=True, exist_ok=True)
    fresh = store.directory / "fresh.json"
    stale = store.directory / "stale.json"
    fresh.write_bytes(b"x" * 300)
    stale.write_bytes(b"y" * 700)
    # scanner 的 since 截止按 UTC 日期折算 epoch；把 stale 的 mtime 拨到 2026-11-01 之前。
    old = datetime(2026, 10, 31, tzinfo=timezone.utc).timestamp()
    os.utime(stale, (old, old))
    os.utime(fresh, (datetime(2026, 12, 5, tzinfo=timezone.utc).timestamp(),) * 2)
    assert trajectory_report_jobs.scope_input_bytes(store, None) == 1000
    assert trajectory_report_jobs.scope_input_bytes(store, "2026-12-01") == 300
    assert trajectory_report_jobs.scope_input_bytes(store, "2027-01-01") == 0


def test_real_cli_job_produces_report_runs_archive_and_comparison(client, registry):
    issue = {"type": "tool_use", "id": "call-1", "name": "read_file", "input": {"path": "facts"}}
    failed = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call-1", "is_error": True,
                                           "content": "文件不存在: facts"}]}
    _write_call("session-1", "a", response={"content": [issue]})
    _write_call("session-1", "b", messages=[failed], started_at="2026-12-09T08:00:05+00:00")
    _write_call("session-2", "c", run_id="run-2", started_at="2026-11-01T08:00:00+00:00")

    first = _generate(client)

    assert first["requested_by"] == ADMIN.id and first["error"] is None
    assert first["model_calls"] == 3 and first["scan_seconds"] >= 0
    report = client.get(f"{BASE}/report").json()["report"]
    assert report["overview"]["model_calls"] == 3
    assert report["tool_calls"]["failure_causes"][0]["cause"].startswith("文件不存在")
    runs = client.get(f"{BASE}/runs").json()
    assert [(run["run_id"], run["tool_errors"]) for run in runs["runs"]] == [("run-1", 1), ("run-2", 0)]
    assert runs["runs"][0]["failures"][0]["input_head"] == '{"path": "facts"}'

    # 锁已释放；同一范围再生成一次 → 有了上一份归档，可对比
    assert not TrajectoryReportManager()._lock_is_held()
    second = _generate(client)
    assert second["archive"] != first["archive"]

    comparison = client.get(f"{BASE}/report/compare").json()
    assert comparison["scope"] == "all"
    assert comparison["previous"]["archive"] == first["archive"]
    assert comparison["current"]["archive"] == second["archive"]
    assert comparison["comparison"]["delta"]["tool_error_rate"] == 0.0
    assert comparison["comparison"]["failure_cause_deltas"] == [
        {"cause": "文件不存在: facts", "baseline": 1, "candidate": 1, "delta": 0}]

    # 换一个范围：只统计窗口内的调用，且没有同范围的上一份可比
    _generate(client, since="2026-12-01")
    assert client.get(f"{BASE}/report").json()["report"]["overview"]["model_calls"] == 2
    response = client.get(f"{BASE}/report/compare")
    assert response.status_code == 404 and response.json()["detail"] == "no_previous_report"


def test_failed_subprocess_surfaces_its_stderr_and_releases_the_lock(client, registry):
    command = [sys.executable, "-c", "import sys; sys.stderr.write('scan exploded'); sys.exit(3)"]

    status = client.portal.call(
        partial(TrajectoryReportManager().start, since=None, requested_by=ADMIN.id, command=command))

    assert status["state"] == "running"
    finished = _wait_state(client)
    assert finished["state"] == "failed" and "scan exploded" in finished["error"]
    assert not TrajectoryReportManager()._lock_is_held()


def test_job_runs_under_a_selector_event_loop_like_uvicorn_on_windows(registry):
    """守门：线上 uvicorn 在 Windows 用 SelectorEventLoop，它不支持
    asyncio.create_subprocess_exec（会直接抛 NotImplementedError）。报告作业必须用
    同步 Popen + to_thread；TestClient 的默认循环发现不了这个差异（2026-12-10 线上实测）。
    """
    script = (
        "import json, pathlib\n"
        f"root = pathlib.Path({str(registry / 'trajectory_report' / 'generations')!r})\n"
        "target = next(root.iterdir())\n"
        "(target / 'report.json').write_text(json.dumps("
        "{'since': None, 'overview': {'model_calls': 1}, 'scan_seconds': 0.1}), encoding='utf-8')\n"
        "(target / 'runs.json').write_text(json.dumps("
        "{'since': None, 'generated_at': None, 'runs': []}), encoding='utf-8')\n"
    )

    async def scenario():
        manager = TrajectoryReportManager()
        await manager.start(since=None, requested_by=ADMIN.id, command=[sys.executable, "-c", script])
        for _ in range(600):
            status = await asyncio.to_thread(manager.status)
            if status and status.get("state") != "running":
                return status
            await asyncio.sleep(0.05)
        raise AssertionError("job did not finish")

    loop = asyncio.SelectorEventLoop() if os.name == "nt" else asyncio.new_event_loop()
    try:
        status = loop.run_until_complete(scenario())
    finally:
        loop.run_until_complete(asyncio.sleep(0))
        loop.close()

    assert status["state"] == "succeeded", status
    assert "NotImplementedError" not in (status.get("error") or "")


def test_interrupted_job_is_reported_and_its_stale_lock_is_replaced(client, registry):
    _seed_job_file(registry / "trajectory_report")

    status = client.get(f"{BASE}/report").json()["status"]

    assert status["state"] == "interrupted" and status["recovered"] is True
    # 持有作业的 web 进程已不在：锁是残留，允许直接发起新作业
    assert _generate(client)["state"] == "succeeded"


def test_status_recovers_when_the_cli_finished_after_its_owner_died(client, registry):
    directory = registry / "trajectory_report"
    _seed_job_file(directory)
    report_path = directory / "report.json"
    report_path.write_text(json.dumps({"overview": {"model_calls": 7}, "scan_seconds": 3.5}), encoding="utf-8")
    runs_path = directory / "runs.json"
    runs_path.write_text(json.dumps({"since": None, "runs": []}), encoding="utf-8")
    stamp = time.time() + 5  # 完整报告对晚于作业开始时间
    os.utime(report_path, (stamp, stamp))
    os.utime(runs_path, (stamp, stamp))

    status = client.get(f"{BASE}/report").json()["status"]

    assert status["state"] == "succeeded" and status["scan_seconds"] == 3.5
    assert client.get(f"{BASE}/report").json()["report"]["overview"]["model_calls"] == 7


def test_running_job_blocks_a_second_start(client, registry, monkeypatch):
    monkeypatch.setattr(TrajectoryReportManager, "_job_is_alive", lambda self, status: True)
    _seed_job_file(registry / "trajectory_report")

    response = client.post(f"{BASE}/report", json={"since": None})

    assert response.status_code == 409 and "正在生成" in response.json()["detail"]


def test_cross_process_lock_blocks_start_before_status_is_written(registry, monkeypatch):
    manager = TrajectoryReportManager()
    ready, release = threading.Event(), threading.Event()
    write_json = trajectory_report_jobs._write_json

    def pause_initial_status(path, payload):
        if path == manager.status_path and payload.get("state") == "running":
            ready.set()
            assert release.wait(timeout=10)
        write_json(path, payload)

    monkeypatch.setattr(trajectory_report_jobs, "_write_json", pause_initial_status)

    def hold_lock():
        manager._acquire(None, "first")
        manager._finish(manager._job_id, "interrupted", error="test cleanup")

    with ThreadPoolExecutor(max_workers=1) as executor:
        holder = executor.submit(hold_lock)
        try:
            assert ready.wait(timeout=5)
            assert not manager.status_path.exists()
            with pytest.raises(trajectory_report_jobs.ReportBusy):
                TrajectoryReportManager()._acquire(None, "second")
            probe = subprocess.run([
                sys.executable, "-c",
                "import portalocker, sys\n"
                "try:\n"
                "    portalocker.Lock(sys.argv[1], mode='a', timeout=0).acquire()\n"
                "except portalocker.exceptions.LockException:\n"
                "    sys.exit(23)\n",
                str(manager.lock_path),
            ], capture_output=True, timeout=5)
            assert probe.returncode == 23, probe.stderr.decode("utf-8", "replace")
        finally:
            release.set()
            holder.result(timeout=5)
    assert not manager._lock_is_held()


def test_dead_owner_with_live_scanner_blocks_restart(registry, monkeypatch):
    manager = TrajectoryReportManager()
    _seed_job_file(manager.directory, job_id="a" * 32, report_pid=12345,
                   started_at=trajectory_report_jobs._now())
    monkeypatch.setattr(trajectory_report_jobs, "_pid_alive", lambda pid: pid == 12345)

    assert manager.status()["state"] == "running"
    with pytest.raises(trajectory_report_jobs.ReportBusy):
        manager._acquire(None, "replacement")
    assert not manager._lock_is_held()
    monkeypatch.setattr(trajectory_report_jobs, "_pid_alive", lambda pid: False)
    manager._acquire(None, "replacement")
    manager._finish(manager._job_id, "interrupted", error="test cleanup")


def test_os_lock_is_released_when_owner_process_dies(registry):
    manager = TrajectoryReportManager()
    manager.directory.mkdir(parents=True)
    process = subprocess.Popen([
        sys.executable, "-u", "-c",
        "import portalocker, sys\n"
        "lock = portalocker.Lock(sys.argv[1], mode='a', timeout=0)\n"
        "lock.acquire()\n"
        "print('locked', flush=True)\n"
        "sys.stdin.read()\n",
        str(manager.lock_path),
    ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert process.stdout.readline().strip() == b"locked"
        with pytest.raises(trajectory_report_jobs.ReportBusy):
            manager._acquire(None, "replacement")
        process.kill()
        process.communicate(timeout=5)
        manager._acquire(None, "replacement")
        manager._finish(manager._job_id, "interrupted", error="test cleanup")
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)


def test_wrong_ownership_token_cannot_finish_or_publish(registry):
    manager = TrajectoryReportManager()
    manager._acquire(None, "first")
    job_id = manager._job_id
    try:
        manager._finish("b" * 32, "failed")
        with pytest.raises(RuntimeError, match="ownership"):
            manager._save("b" * 32, report_pid=1)
        with pytest.raises(RuntimeError, match="ownership"):
            manager._finish_succeeded("b" * 32)
        assert manager.status()["job_id"] == job_id
        assert manager._lock_is_held()
    finally:
        manager._finish(job_id, "interrupted", error="test cleanup")


def test_partial_generation_keeps_legacy_pair_until_atomic_publication(registry):
    manager = TrajectoryReportManager()
    manager.directory.mkdir(parents=True)
    legacy_report = {"since": None, "overview": {"model_calls": 1}}
    legacy_runs = {"since": None, "generated_at": "old", "runs": [{"run_id": "old"}]}
    trajectory_report_jobs._write_json(manager.report_path, legacy_report)
    trajectory_report_jobs._write_json(manager.runs_path, legacy_runs)
    manager._acquire("2026-12-01", "first")
    job_id = manager._job_id
    generation = manager.generations_dir / job_id
    report = {"since": "2026-12-01", "overview": {"model_calls": 2}}
    runs = {"since": "2026-12-01", "generated_at": "new", "runs": [{"run_id": "new"}]}
    try:
        trajectory_report_jobs._write_json(generation / "report.json", report)
        with pytest.raises(ValueError, match="both report and run index"):
            manager._finish_succeeded(job_id)
        assert manager.report()["report"] == legacy_report
        assert manager.runs() == legacy_runs
        assert not manager.manifest_path.exists()
        trajectory_report_jobs._write_json(generation / "runs.json", {**runs, "since": None})
        with pytest.raises(ValueError, match="scopes"):
            manager._finish_succeeded(job_id)
        assert manager.report()["report"] == legacy_report
        assert manager.runs() == legacy_runs
        trajectory_report_jobs._write_json(generation / "runs.json", runs)
        manager._finish_succeeded(job_id)
        assert manager.report()["report"] == report
        assert manager.runs() == runs
        assert trajectory_report_jobs._read_json(manager.report_path) == legacy_report
        assert trajectory_report_jobs._read_json(manager.runs_path) == legacy_runs
    finally:
        manager._finish(job_id, "interrupted", error="test cleanup")


def test_report_manifest_never_serves_a_mismatched_generation(client, registry):
    manager = TrajectoryReportManager()
    first = _generate(client)
    previous = client.get(f"{BASE}/runs").json()
    second = _generate(client, since="2026-12-01")
    assert first["job_id"] != second["job_id"]

    report = client.get(f"{BASE}/report").json()["report"]
    runs = client.get(f"{BASE}/runs").json()
    assert report["since"] == runs["since"] == "2026-12-01"
    assert runs != previous

    manifest = json.loads(manager.manifest_path.read_text(encoding="utf-8"))
    assert manifest["generation_id"] == second["job_id"]
    assert (manager.generations_dir / manifest["generation_id"] / "report.json").is_file()
    assert (manager.generations_dir / manifest["generation_id"] / "runs.json").is_file()


@pytest.mark.asyncio
async def test_cancelled_report_job_reaps_scanner_and_releases_lock(registry, monkeypatch):
    manager = TrajectoryReportManager()
    manager._acquire(None, "first")
    job_id = manager._job_id
    saved = asyncio.Event()
    process_ids = []
    save = manager._save
    loop = asyncio.get_running_loop()

    def remember_scanner(token, **changes):
        save(token, **changes)
        process_ids.append(changes["report_pid"])
        loop.call_soon_threadsafe(saved.set)

    monkeypatch.setattr(manager, "_save", remember_scanner)
    task = asyncio.create_task(manager._execute([
        sys.executable, "-c", "import time; time.sleep(60)",
    ], job_id))
    try:
        await asyncio.wait_for(saved.wait(), timeout=5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not trajectory_report_jobs._pid_alive(process_ids[0])
    assert not manager._lock_is_held()
    assert manager.status()["state"] == "interrupted"


def test_failed_generation_keeps_previous_published_pair(client, registry):
    first = _generate(client)
    manager = TrajectoryReportManager()
    manifest = trajectory_report_jobs._read_json(manager.manifest_path)
    report, runs = manager.report()["report"], manager.runs()
    client.portal.call(partial(manager.start, command=[sys.executable, "-c", "pass"]))

    failed = _wait_state(client)

    assert failed["state"] == "failed"
    assert failed["job_id"] != first["job_id"]
    assert trajectory_report_jobs._read_json(manager.manifest_path) == manifest
    assert manager.report()["report"] == report
    assert manager.runs() == runs
    assert not manager._lock_is_held()


def test_recovery_requires_the_published_generation_token(registry):
    manager = TrajectoryReportManager()
    manager.directory.mkdir(parents=True)
    job_id = "a" * 32
    generation = manager.generations_dir / job_id
    generation.mkdir(parents=True)
    trajectory_report_jobs._write_json(generation / "report.json", {"since": None, "scan_seconds": 3.5})
    trajectory_report_jobs._write_json(generation / "runs.json", {"since": None, "runs": []})
    _seed_job_file(manager.directory, job_id=job_id)
    assert manager.status()["state"] == "interrupted"
    trajectory_report_jobs._write_json(manager.manifest_path, {
        "generation_id": job_id, "since": None, "archive": "saved-all.json",
    })
    recovered = manager.status()
    assert recovered["state"] == "succeeded" and recovered["scan_seconds"] == 3.5
    assert recovered["archive"] == "saved-all.json"
    _seed_job_file(manager.directory, job_id="b" * 32)
    assert manager.status()["state"] == "interrupted"


def test_report_recovery_rejects_incomplete_or_mismatched_legacy_pair(client, registry):
    directory = registry / "trajectory_report"
    _seed_job_file(directory)
    report = {"since": None, "overview": {"model_calls": 7}, "scan_seconds": 3.5}
    (directory / "report.json").write_text(json.dumps(report), encoding="utf-8")
    (directory / "runs.json").write_text(json.dumps({"since": "2026-12-01", "runs": []}), encoding="utf-8")

    status = client.get(f"{BASE}/report").json()["status"]

    assert status["state"] == "interrupted"
    assert "完整报告未发布" in status["error"]


def test_run_diagnosis_distinguishes_runs_with_and_without_context_steps(client):
    _write_call("session-1", "a", response={"content": [
        {"type": "tool_use", "id": "call-1", "name": "read_file", "input": {"path": "x"}}]})
    _write_step("session-1", "run-1", 1, events=[
        {"type": "model_call", "sequence": 1, "request_id": REQUEST, "source": "main"},
        {"type": "assembly", "sequence": 2, "token_estimates": {"total": 1200}, "tools": [{"name": "read_file"}]},
        {"type": "tool_use", "sequence": 3, "tool_call_id": "call-1", "tool": "read_file"},
        {"type": "tool_result", "sequence": 4, "tool_call_id": "call-1", "tool": "read_file", "success": True},
    ])
    _write_step("session-1", "run-1", 2, phase="run", events=[{"type": "delivery", "sequence": 1, "status": "completed"}])
    run = {"session_id": "session-1", "run_id": "run-1"}

    missing = client.get(f"{BASE}/runs/assessment", params={**run, "run_id": "run-9"})
    assert missing.json() == {"session_id": "session-1", "run_id": "run-9", "steps_recorded": False,
                              "summary": None, "reason": "no_context_steps"}

    found = client.get(f"{BASE}/runs/assessment", params=run).json()
    assert found["steps_recorded"] is True and found["reason"] is None
    summary = found["summary"]
    assert summary["run"]["status"] == "completed"
    assert summary["tools"]["calls"] == 1 and summary["tools"]["failed_calls"] == 0

    steps = client.get(f"{BASE}/runs/steps", params=run).json()
    assert [step["phase"] for step in steps["records"]] == ["iteration", "run"]
    assert steps["records"][0]["model_calls"] == 1
    assert steps["records"][0]["visible_tools"] == 1
    assert steps["records"][0]["tool_results"] == [{"tool": "read_file", "success": True, "tool_call_id": "call-1"}]
    assert steps["records"][0]["token_estimates"] == {"total": 1200}
    assert steps["records"][1]["delivery"]["status"] == "completed"
    assert steps["has_more"] is False and steps["assessment"]["step_count"] == 2

    newest = client.get(f"{BASE}/runs/steps", params={**run, "limit": 1}).json()
    assert [step["phase"] for step in newest["records"]] == ["run"] and newest["has_more"] is True
    older = client.get(f"{BASE}/runs/steps", params={**run, "limit": 1, "before": newest["oldest_step_id"]}).json()
    assert [step["phase"] for step in older["records"]] == ["iteration"]

    assert client.get(f"{BASE}/runs/steps", params={"session_id": "session-1"}).status_code == 422
    assert client.get(f"{BASE}/runs/steps", params={"session_id": "x" * 129, "run_id": "r"}).status_code == 422


def test_run_diagnosis_includes_workflow_node_lineage(client, registry, monkeypatch):
    import app.agent.evaluation.context_assessment as assessment

    monkeypatch.setattr(assessment, "get_sessions_dir", lambda: registry / "sessions")
    _write_step("session-wf", "run-wf", 1, events=[
        {"type": "tool_use", "sequence": 1, "tool_call_id": "wf-call", "tool": "run_agent_workflow"},
    ])
    ModelTrajectoryStore().write({
        "session_id": "child-wf", "root_session_id": "session-wf", "root_run_id": "run-wf",
        "run_id": "child-run-wf", "parent_session_id": "session-wf",
        "parent_run_id": "run-wf", "parent_tool_call_id": "wf-call",
        "source": "subagent", "request_id": "00000000000000000001-" + "c" * 32,
        "started_at": "2026-12-10T00:00:00+00:00", "status": "completed",
        "provider": "testprov", "model": "test-model", "token_usage_mode": "chat_completions",
        "request": {"messages": [], "tools": []},
        "response": {"content": [], "usage": {"input_tokens": 10, "output_tokens": 1}},
        "duration_ms": 100.0,
    })
    data_dir = registry / "sessions" / "agent_session_session-wf" / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "workflow_wf-api_node_results.json").write_text(json.dumps({
        "workflow_id": "wf-api", "status": "succeeded",
        "parent_run": {"session_id": "session-wf", "run_id": "run-wf", "tool_call_id": "wf-call"},
        "definition": {"nodes": [{"task_id": "node-a", "target_mode": "expert_analysis"}]},
        "node_results": {"node-a": {"status": "success", "success": True,
                                    "result": json.dumps({"status": "failed"})}},
        "node_runs": {"node-a": [
            {"session_id": "child-wf", "run_id": "child-run-wf", "attempt": 1},
        ]},
        "node_statuses": {"node-a": "succeeded"},
    }), encoding="utf-8")

    response = client.get(f"{BASE}/runs/assessment", params={
        "session_id": "session-wf", "run_id": "run-wf",
    })
    assert response.status_code == 200, response.text
    summary = response.json()["summary"]
    workflow = summary["workflows"][0]
    assert workflow["association"]["status"] == "linked"
    assert workflow["nodes"][0]["execution_status"] == "succeeded"
    assert workflow["nodes"][0]["result_status"] == "failed"
    assert workflow["nodes"][0]["model_calls"] == 1
    assert summary["child_runs"][0]["workflow"]["task_id"] == "node-a"


def test_trace_score_saves_immutable_diagnostic_and_marks_missing_context_unsupported(client, registry):
    response = client.post(f"{BASE}/runs/score", params={"session_id": "session-1", "run_id": "legacy-run"})

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["score"]["status"] == "unsupported"
    assert result["score"]["details"]["reason"] == "no_context_steps"
    dataset = __import__("app.agent.evaluation.store", fromlist=["EvaluationStore"]).EvaluationStore(
        registry / "evaluations", "test-project", ADMIN.id,
    ).get("dataset", result["dataset_id"])
    assert dataset["cases"][0]["diagnostic"]["reason"] == "no_context_steps"


@pytest.mark.parametrize("scan_truncated,unreadable", [(True, 0), (False, 1)])
def test_incomplete_context_scan_is_unknown_through_assessment_and_score(client, monkeypatch, scan_truncated, unreadable):
    monkeypatch.setattr(ContextTrajectoryStore, "read", lambda self, *args, **kwargs: {
        "records": [], "scan_truncated": scan_truncated, "unreadable_records": unreadable,
        "has_more": scan_truncated, "oldest_step_id": None,
    })
    params = {"session_id": "older-session", "run_id": "older-run"}
    diagnostic = client.get(f"{BASE}/runs/assessment", params=params).json()
    coverage = {"scan_truncated": scan_truncated, "unreadable_records": unreadable}
    assert diagnostic == {
        **params, "steps_recorded": False, "summary": None,
        "reason": "context_scan_incomplete", "coverage": coverage,
    }
    response = client.post(f"{BASE}/runs/score", params=params)
    assert response.status_code == 200, response.text
    score = response.json()["score"]
    assert score["status"] == "unknown" and not score["metrics"]
    assert score["details"] == {"reason": "context_scan_incomplete", "coverage": coverage}


def test_trace_score_records_observed_checks_in_shared_evaluation_store(client, registry):
    _write_step("session-score", "run-score", 1, events=[
        {"type": "assembly", "sequence": 1, "tools": []},
        {"type": "tool_use", "sequence": 2, "tool_call_id": "tool-1", "tool": "query_data"},
    ])
    response = client.post(f"{BASE}/runs/score", params={"session_id": "session-score", "run_id": "run-score"})

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["score"]["status"] == "scored"
    # One observed assembly, one call to a tool the model never saw, and one link the records cannot confirm.
    assert result["score"]["metrics"] == {
        "observed_check_pass_rate": 0.5, "observed_check_count": 2.0, "known_failure_count": 1.0,
        "tool_calls": 1.0, "repeated_tool_calls": 0.0, "failed_tool_calls": 0.0,
    }
    assert result["score"]["details"]["checks_by_name"] == {
        "context_assembly": {"pass": 1, "fail": 0, "unknown": 0},
        "model_call_link": {"pass": 0, "fail": 0, "unknown": 1},
        "tool_visible": {"pass": 0, "fail": 1, "unknown": 0},
    }
    saved = client.get(f"{BASE}/runs/scores/{result['run_id']}")
    assert saved.status_code == 200
    assert saved.json()["score_id"] == result["score_id"]
    assert saved.json()["score"] == result["score"]
    assert saved.json()["manifest"]["target"] == {
        "kind": "agent_trace", "reference": '["session-score","run-score"]',
    }
    assert saved.json()["manifest"]["source_trace"] == {"session_id": "session-score", "run_id": "run-score"}
    assert saved.json()["manifest"]["versions"]["context_assessment"] == EVALUATOR_VERSION


def test_manager_command_runs_the_shared_cli_with_the_deployment_store(registry):
    command = TrajectoryReportManager().command("2026-12-01")

    assert command[:5] == [sys.executable, "-X", "utf8", "-m", "app.agent.evaluation.model_trace_report"]
    assert command[command.index("--store-dir") + 1] == str(registry / "model_trajectory")
    assert command[command.index("--since") + 1] == "2026-12-01"
    assert command[command.index("--output") + 1] == str(registry / "trajectory_report" / "report.json")
    assert command[command.index("--runs-output") + 1] == str(registry / "trajectory_report" / "runs.json")
    staged = TrajectoryReportManager().command("2026-12-01", generation_id="a" * 32)
    generation = registry / "trajectory_report" / "generations" / ("a" * 32)
    assert staged[staged.index("--output") + 1] == str(generation / "report.json")
    assert staged[staged.index("--runs-output") + 1] == str(generation / "runs.json")
    assert "--since" not in TrajectoryReportManager().command(None)

    assert normalize_since("") is None
    assert normalize_since("20261201") == "2026-12-01"
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        normalize_since("yesterday")


SCORED_SESSION, SCORED_RUN = "dataset-scored-session", "dataset-scored-run"
EMPTY_SESSION, EMPTY_RUN = "dataset-empty-session", "dataset-empty-run"
TRUNCATED_SESSION, TRUNCATED_RUN = "dataset-truncated-session", "dataset-truncated-run"


def _dataset_files(registry):
    return sorted((registry / "evaluations").rglob("kind-dataset/*.json"))


def _seed_dataset_sources(monkeypatch):
    """有观测检查 / 无上下文 / 扫描不完整各一条，并伪造当前报告索引。"""
    _write_step(SCORED_SESSION, SCORED_RUN, 1, events=[
        {"type": "assembly", "sequence": 1, "tools": []},
        {"type": "tool_use", "sequence": 2, "tool_call_id": "call-1", "tool": "read_file"},
        {"type": "tool_result", "sequence": 3, "tool_call_id": "call-1", "tool": "read_file", "success": True},
    ])
    real_read = ContextTrajectoryStore.read

    def fake_read(self, session_id, **options):
        if session_id == TRUNCATED_SESSION:
            return {"records": [], "has_more": True, "oldest_step_id": None,
                    "scan_truncated": True, "unreadable_records": 0}
        return real_read(self, session_id, **options)

    monkeypatch.setattr(ContextTrajectoryStore, "read", fake_read)
    pairs = [(SCORED_SESSION, SCORED_RUN), (EMPTY_SESSION, EMPTY_RUN), (TRUNCATED_SESSION, TRUNCATED_RUN)]

    class FakeReportManager:
        def runs(self):
            return {"since": None, "generated_at": None,
                    "runs": [{"session_id": s, "run_id": r} for s, r in pairs]}

    import app.api.evaluation_trajectory_routes as routes
    monkeypatch.setattr(routes, "TrajectoryReportManager", FakeReportManager)
    return pairs


def _preview(client, runs, name="冻结三例"):
    response = client.post(f"{BASE}/datasets/preview", json={"name": name, "runs": runs})
    assert response.status_code == 200, response.text
    return response.json()


def _create(client, runs, preview_hash, name="冻结三例"):
    return client.post(f"{BASE}/datasets",
                       json={"name": name, "runs": runs, "preview_hash": preview_hash})


def test_dataset_preview_create_and_read_mixed_statuses(client, registry, monkeypatch):
    pairs = _seed_dataset_sources(monkeypatch)
    runs = [{"session_id": pair[0], "run_id": pair[1]} for pair in pairs]

    preview = _preview(client, runs, "  冻结三例  ")
    assert preview["name"] == "冻结三例"
    assert preview["total"] == 3
    assert preview["counts"] == {"scored": 1, "unknown": 1, "unsupported": 1, "failed": 0}
    assert preview["scorable_ratio"] == pytest.approx(1 / 3)
    assert preview["checks_failed"] == 1
    status_by_session = {case["session_id"]: case["status"] for case in preview["cases"]}
    assert status_by_session == {
        SCORED_SESSION: "scored", EMPTY_SESSION: "unsupported", TRUNCATED_SESSION: "unknown",
    }
    assert [case["case_id"] for case in preview["cases"]] == \
        sorted(case["case_id"] for case in preview["cases"])
    assert all("diagnostic" not in case for case in preview["cases"])
    assert _dataset_files(registry) == []  # 预览不落盘

    # 逆序、重复引用与相同名称得到同一个预览摘要和数据集 ID。
    shuffled = _preview(client, [runs[2], runs[0], runs[1], runs[0]], "冻结三例")
    assert shuffled["preview_hash"] == preview["preview_hash"]

    created = _create(client, runs, preview["preview_hash"])
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["dataset_id"] == preview["preview_hash"]
    assert body["total"] == 3
    assert body["cases"] == preview["cases"]
    assert dataset_digest(store_dataset(registry, body["dataset_id"])) == body["dataset_id"]

    again = _create(client, list(reversed(runs)) + [runs[0]], preview["preview_hash"])
    assert again.status_code == 201, again.text
    assert again.json()["dataset_id"] == body["dataset_id"]
    assert len(_dataset_files(registry)) == 1
    stored_text = _filesystem_path(_dataset_files(registry)[0]).read_text(encoding="utf-8")
    assert "messages" not in stored_text and "tool_result" not in stored_text

    fetched = client.get(f"{BASE}/datasets/{body['dataset_id']}")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json() == body


def store_dataset(registry, dataset_id):
    return EvaluationStore(registry / "evaluations", "test-project", ADMIN.id).get("dataset", dataset_id)


def test_frozen_dataset_rescores_after_live_trajectory_removal(client, registry, monkeypatch):
    pairs = _seed_dataset_sources(monkeypatch)
    runs = [{"session_id": pair[0], "run_id": pair[1]} for pair in pairs]
    preview = _preview(client, runs)
    created = _create(client, runs, preview["preview_hash"])
    assert created.status_code == 201, created.text
    dataset_id = created.json()["dataset_id"]

    # 实时轨迹被清理后，GET 仍只读已保存内容。
    def removed(*args, **kwargs):
        raise OSError("trajectory removed")

    monkeypatch.setattr(ContextTrajectoryStore, "read", removed)
    monkeypatch.setattr(ModelTrajectoryStore, "iter_session_records", removed)
    fetched = client.get(f"{BASE}/datasets/{dataset_id}")
    assert fetched.status_code == 200
    assert fetched.json()["dataset_id"] == dataset_id

    store = EvaluationStore(registry / "evaluations", "test-project", ADMIN.id)
    snapshot_id = store.put("snapshot", {})
    manifest = RunManifest(
        EvaluationTarget("agent_trace", dataset_id),
        EvaluatorVersion(EVALUATOR_NAME, SCORE_VERSION),
        "context_diagnostics", {"trace_schema": 1},
    )

    async def execute(case, _snapshot):
        return case["diagnostic"]

    def evaluate(case, diagnostic):
        return score_context_diagnostic(case, diagnostic)

    async def rescore_twice():
        first = await run_evaluation(store, dataset_id, snapshot_id, execute, evaluate, manifest=manifest)
        second = await run_evaluation(store, dataset_id, snapshot_id, execute, evaluate, manifest=manifest)
        return compare_runs(store, first, second)

    comparison = asyncio.run(rescore_twice())
    assert comparison.total_cases == 3
    assert comparison.paired_count == 1
    assert comparison.paired_coverage == pytest.approx(1 / 3)
    assert comparison.deltas and all(value == 0 for value in comparison.deltas.values())


def test_dataset_requires_fresh_preview_after_evidence_or_selection_change(client, registry, monkeypatch):
    pairs = _seed_dataset_sources(monkeypatch)
    runs = [{"session_id": pair[0], "run_id": pair[1]} for pair in pairs]
    preview = _preview(client, runs)
    created = _create(client, runs, preview["preview_hash"])
    assert created.status_code == 201, created.text
    dataset_id = created.json()["dataset_id"]

    # 预览后篡改选择。
    conflict = _create(client, runs[:2], preview["preview_hash"])
    assert conflict.status_code == 409, conflict.text
    # 预览后新增步骤改变诊断。
    _write_step(SCORED_SESSION, SCORED_RUN, 2, events=[
        {"type": "tool_use", "sequence": 1, "tool_call_id": "call-2", "tool": "read_file"},
    ])
    conflict = _create(client, runs, preview["preview_hash"])
    assert conflict.status_code == 409, conflict.text

    fresh = _preview(client, runs)
    assert fresh["preview_hash"] != preview["preview_hash"]
    recreated = _create(client, runs, fresh["preview_hash"])
    assert recreated.status_code == 201, recreated.text
    assert recreated.json()["dataset_id"] != dataset_id
    # 旧版本仍可打开原值。
    old = client.get(f"{BASE}/datasets/{dataset_id}")
    assert old.status_code == 200
    assert old.json()["cases"] == created.json()["cases"]


def test_dataset_rejects_foreign_scopes_forged_sources_and_old_singletons(client, registry, monkeypatch):
    pairs = _seed_dataset_sources(monkeypatch)
    runs = [{"session_id": pair[0], "run_id": pair[1]} for pair in pairs]
    preview = _preview(client, runs)

    # 伪造来源：整批拒绝且不写文件。
    before = _dataset_files(registry)
    forged = client.post(f"{BASE}/datasets/preview",
                         json={"name": "伪造", "runs": [{"session_id": "evil", "run_id": "run"}]})
    assert forged.status_code == 400
    forged_create = client.post(f"{BASE}/datasets", json={
        "name": "伪造", "runs": [{"session_id": "evil", "run_id": "run"}],
        "preview_hash": preview["preview_hash"]})
    assert forged_create.status_code == 400
    assert _dataset_files(registry) == before

    # 无效 ID 与旧单例类型。
    assert client.get(f"{BASE}/datasets/not-a-digest").status_code == 422
    legacy_id = EvaluationStore(registry / "evaluations", "test-project", ADMIN.id).put(
        "dataset", {"schema_version": 1, "target": "agent_trace", "cases": [{"id": "trace"}]})
    assert client.get(f"{BASE}/datasets/{legacy_id}").status_code == 404

    created = _create(client, runs, preview["preview_hash"])
    assert created.status_code == 201, created.text
    dataset_id = created.json()["dataset_id"]

    # 跨所有者与跨项目不可读。
    other_owner = TestClient(_app(CurrentUser(id="other-admin", username="other",
                                              display_name="其他管理员", is_admin=True)))
    assert other_owner.get(f"{BASE}/datasets/{dataset_id}").status_code == 404
    other_project = TestClient(_app(ADMIN, project="other-project"))
    assert other_project.get(f"{BASE}/datasets/{dataset_id}").status_code == 404

    # 无运行索引时提示先生成报告。
    class EmptyReportManager:
        def runs(self):
            return {"since": None, "generated_at": None, "runs": []}

    import app.api.evaluation_trajectory_routes as routes
    monkeypatch.setattr(routes, "TrajectoryReportManager", EmptyReportManager)
    no_index = client.post(f"{BASE}/datasets/preview", json={"name": "无索引", "runs": runs})
    assert no_index.status_code == 409
    assert "先生成" in no_index.json()["detail"]


def test_dataset_requests_reject_extra_fields(client, registry, monkeypatch):
    _seed_dataset_sources(monkeypatch)
    variants = [
        {"name": "冻结", "runs": DATASET_RUNS, "owner": "other"},
        {"name": "冻结", "runs": [{**DATASET_RUNS[0], "path": "/etc/passwd"}]},
        {"name": "冻结", "runs": DATASET_RUNS, "diagnostic": {"steps_recorded": True}},
    ]
    for body in variants:
        response = client.post(f"{BASE}/datasets/preview", json=body)
        assert response.status_code == 422, (body, response.text)
    create = client.post(f"{BASE}/datasets", json={**DATASET_CREATE_BODY, "project": "other"})
    assert create.status_code == 422
    assert _dataset_files(registry) == []


def test_dataset_api_strips_extra_diagnostic_content(client, registry, monkeypatch):
    _write_step(SCORED_SESSION, SCORED_RUN, 1, events=[{"type": "assembly", "sequence": 1, "tools": []}])
    import app.api.evaluation_trajectory_routes as routes

    class FakeReportManager:
        def runs(self):
            return {"since": None, "generated_at": None,
                    "runs": [{"session_id": SCORED_SESSION, "run_id": SCORED_RUN}]}

    monkeypatch.setattr(routes, "TrajectoryReportManager", FakeReportManager)
    diagnostic = {
        "session_id": SCORED_SESSION, "run_id": SCORED_RUN,
        "steps_recorded": True, "reason": None, "secret": "SECRET-BODY",
        "summary": {
            "evaluator": {"name": EVALUATOR_NAME, "version": EVALUATOR_VERSION, "method": "code"},
            "status": "available",
            "checks": {"pass": 1, "fail": 0, "unknown": 0},
            "checks_by_name": {"context_assembly": {"pass": 1, "fail": 0, "unknown": 0}},
            "process": {"tool_calls": 1, "failed_tool_calls": 0, "repeated_tool_calls": 0},
            "coverage": {"session_steps": 1},
            "run": {"status": "completed"},
            "finding_examples": [{"evidence": "SECRET-TOOL-ARGS"}],
            "model_calls": [{"request": {"messages": "SECRET-MESSAGES"}}],
        },
    }
    monkeypatch.setattr(routes, "_assessment_with",
                        lambda session_id, run_id, steps, models: diagnostic)
    runs = [{"session_id": SCORED_SESSION, "run_id": SCORED_RUN}]
    preview = _preview(client, runs)
    assert "SECRET" not in json.dumps(preview)
    assert preview["cases"][0]["status"] == "scored"
    created = _create(client, runs, preview["preview_hash"])
    assert created.status_code == 201, created.text
    assert "SECRET" not in created.text
    stored_text = _filesystem_path(_dataset_files(registry)[0]).read_text(encoding="utf-8")
    assert "SECRET" not in stored_text


def test_dataset_concurrent_saves_are_content_addressed(client, registry, monkeypatch):
    pairs = _seed_dataset_sources(monkeypatch)
    runs = [{"session_id": pair[0], "run_id": pair[1]} for pair in pairs]
    preview = _preview(client, runs)
    created = _create(client, runs, preview["preview_hash"])
    assert created.status_code == 201, created.text
    dataset_id = created.json()["dataset_id"]

    store = EvaluationStore(registry / "evaluations", "test-project", ADMIN.id)
    dataset = store.get("dataset", dataset_id)

    def put(_):
        return store.put("dataset", dataset)

    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = set(pool.map(put, range(8)))
    assert ids == {dataset_id}
    assert len(_dataset_files(registry)) == 1


def _experiment_diagnostic(kind):
    if kind == "scored":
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
    if kind == "unsupported":
        return {"steps_recorded": False, "reason": "no_context_steps", "summary": None}
    return {"steps_recorded": False, "reason": "context_scan_incomplete", "summary": None,
            "coverage": {"scan_truncated": True, "unreadable_records": 0}}


def _seed_experiment_dataset(registry, kinds=("scored", "unsupported", "unknown")):
    entries = [(f"exp-session-{index}", f"exp-run-{index}", _experiment_diagnostic(kind))
               for index, kind in enumerate(kinds)]
    return EvaluationStore(registry / "evaluations", "test-project", ADMIN.id).put(
        "dataset", build_frozen_dataset("实验集", entries))


def _submit_experiment(client, dataset_id):
    response = client.post(f"{BASE}/experiments", json={
        "dataset_id": dataset_id,
        "evaluator": {"name": experiments.EVALUATOR["name"],
                      "version": experiments.EVALUATOR["version"]},
    })
    assert response.status_code == 202, response.text
    return response.json()["job_id"]


def _drain_experiment_jobs(registry):
    jobs = EvaluationJobs(registry / "evaluations")

    async def drain():
        while True:
            job = await jobs.poll_once(
                "test-project", {experiments.KIND: experiments.frozen_trace_rescore_handler})
            if job is None:
                return

    asyncio.run(drain())


def test_experiment_submit_list_detail_flow(client, registry):
    evaluators = client.get(f"{BASE}/experiments/evaluators").json()["evaluators"]
    assert [item["name"] for item in evaluators] == [experiments.EVALUATOR["name"]]
    assert evaluators[0]["purpose"]

    dataset_id = _seed_experiment_dataset(registry)
    job_id = _submit_experiment(client, dataset_id)
    queued = client.get(f"{BASE}/experiments").json()
    assert queued["total"] == 1
    assert queued["jobs"][0]["status"] == "queued"
    assert queued["jobs"][0]["evaluation_run_id"] is None

    _drain_experiment_jobs(registry)
    listed = client.get(f"{BASE}/experiments", params={"limit": 5}).json()
    assert listed["total"] == 1
    job = listed["jobs"][0]
    assert job["job_id"] == job_id and job["status"] == "completed"
    assert job["progress"] == 100 and job["evaluation_run_id"]

    detail = client.get(f"{BASE}/experiments/{job_id}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["status"] == "completed" and body["error"] is None
    result = body["result"]
    assert result["counts"] == {"scored": 1, "unknown": 1, "unsupported": 1, "failed": 0}
    assert result["coverage"] == pytest.approx(1 / 3)
    assert len(result["cases"]) == 3
    assert result["versions"]["frozen_dataset_schema"] == 1
    assert result["versions"]["score_evaluator"] == experiments.EVALUATOR["version"]
    text = detail.text
    for forbidden in ("\"request\"", "\"manifest\"", "\"diagnostic\"",
                      "\"details\"", "traceback"):
        assert forbidden not in text


def test_experiment_cancel_keeps_terminal_state(client, registry):
    dataset_id = _seed_experiment_dataset(registry)
    job_id = _submit_experiment(client, dataset_id)
    cancelled = client.post(f"{BASE}/experiments/{job_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    _drain_experiment_jobs(registry)
    body = client.get(f"{BASE}/experiments/{job_id}").json()
    assert body["status"] == "cancelled" and body["result"] is None

    completed_id = _submit_experiment(client, dataset_id)
    _drain_experiment_jobs(registry)
    after = client.post(f"{BASE}/experiments/{completed_id}/cancel").json()
    assert after["status"] == "completed"


def test_experiment_compare_two_successful_jobs(client, registry):
    dataset_id = _seed_experiment_dataset(registry)
    baseline = _submit_experiment(client, dataset_id)
    candidate = _submit_experiment(client, dataset_id)
    _drain_experiment_jobs(registry)

    response = client.post(f"{BASE}/experiments/compare", json={
        "baseline_job_id": baseline, "candidate_job_id": candidate})
    assert response.status_code == 200, response.text
    comparison = response.json()["comparison"]
    assert comparison["total_cases"] == 3
    assert comparison["paired_count"] == 1
    assert comparison["paired_coverage"] == pytest.approx(1 / 3)
    assert comparison["deltas"] and all(value == 0 for value in comparison["deltas"].values())

    same = client.post(f"{BASE}/experiments/compare", json={
        "baseline_job_id": baseline, "candidate_job_id": baseline})
    assert same.status_code == 422

    pending = _submit_experiment(client, dataset_id)
    incomplete = client.post(f"{BASE}/experiments/compare", json={
        "baseline_job_id": baseline, "candidate_job_id": pending})
    assert incomplete.status_code == 409

    other_dataset = _seed_experiment_dataset(registry, kinds=("scored",))
    other_job = _submit_experiment(client, other_dataset)
    _drain_experiment_jobs(registry)
    mismatch = client.post(f"{BASE}/experiments/compare", json={
        "baseline_job_id": baseline, "candidate_job_id": other_job})
    assert mismatch.status_code == 409


def test_experiment_scope_and_corrupt_references(client, registry):
    dataset_id = _seed_experiment_dataset(registry)
    job_id = _submit_experiment(client, dataset_id)
    _drain_experiment_jobs(registry)

    other_owner = TestClient(_app(CurrentUser(id="other-admin", username="other",
                                              display_name="其他管理员", is_admin=True)))
    assert other_owner.get(f"{BASE}/experiments/{job_id}").status_code == 404
    other_project = TestClient(_app(ADMIN, project="other-project"))
    assert other_project.get(f"{BASE}/experiments/{job_id}").status_code == 404

    jobs = EvaluationJobs(registry / "evaluations")
    other_kind = jobs.submit("test-project", ADMIN.id, "other_kind", {"dataset_id": dataset_id})
    assert client.get(f"{BASE}/experiments/{other_kind.job_id}").status_code == 404

    detail = client.get(f"{BASE}/experiments/{job_id}").json()
    run_id = detail["result"]["evaluation_run_id"]
    store = EvaluationStore(registry / "evaluations", "test-project", ADMIN.id)
    _filesystem_path(store._path("run", run_id)).unlink()
    corrupt = client.get(f"{BASE}/experiments/{job_id}")
    assert corrupt.status_code == 409

    second = _submit_experiment(client, dataset_id)
    _drain_experiment_jobs(registry)
    broken_compare = client.post(f"{BASE}/experiments/compare", json={
        "baseline_job_id": job_id, "candidate_job_id": second})
    assert broken_compare.status_code == 409


def test_experiment_submit_validation(client, registry):
    store = EvaluationStore(registry / "evaluations", "test-project", ADMIN.id)
    legacy_id = store.put("dataset", {"schema_version": 1, "target": "agent_trace",
                                      "cases": [{"id": "trace"}]})
    wrong_type = client.post(f"{BASE}/experiments", json={
        "dataset_id": legacy_id,
        "evaluator": {"name": experiments.EVALUATOR["name"],
                      "version": experiments.EVALUATOR["version"]}})
    assert wrong_type.status_code == 404

    dataset_id = _seed_experiment_dataset(registry)
    bad_version = client.post(f"{BASE}/experiments", json={
        "dataset_id": dataset_id,
        "evaluator": {"name": experiments.EVALUATOR["name"], "version": "0"}})
    assert bad_version.status_code == 422
    extra = client.post(f"{BASE}/experiments", json={
        "dataset_id": dataset_id,
        "evaluator": {"name": experiments.EVALUATOR["name"],
                      "version": experiments.EVALUATOR["version"]},
        "owner": "other"})
    assert extra.status_code == 422

    broken_id = store.put("dataset", {
        "schema_version": 1, "target": "agent_trace",
        "purpose": "frozen_trace_diagnostics", "name": "broken",
        "cases": [{"id": "same", "session_id": "s", "run_id": "r",
                   "diagnostic": {"steps_recorded": False},
                   "diagnostic_evaluator": {"name": "x", "version": "1"}},
                  {"id": "same", "session_id": "s", "run_id": "r2",
                   "diagnostic": {"steps_recorded": False},
                   "diagnostic_evaluator": {"name": "x", "version": "1"}}],
    })
    broken = client.post(f"{BASE}/experiments", json={
        "dataset_id": broken_id,
        "evaluator": {"name": experiments.EVALUATOR["name"],
                      "version": experiments.EVALUATOR["version"]}})
    assert broken.status_code == 400
    assert client.get(f"{BASE}/experiments").json()["total"] == 0


def test_experiment_missing_snapshot_is_a_safe_conflict(client, registry):
    dataset_id = _seed_experiment_dataset(registry)
    job_id = _submit_experiment(client, dataset_id)
    _drain_experiment_jobs(registry)
    detail = client.get(f"{BASE}/experiments/{job_id}").json()
    snapshot_id = detail["result"]["snapshot_id"]
    store = EvaluationStore(registry / "evaluations", "test-project", ADMIN.id)
    _filesystem_path(store._path("snapshot", snapshot_id)).unlink()
    response = client.get(f"{BASE}/experiments/{job_id}")
    assert response.status_code == 409
    assert "快照" in response.json()["detail"]
    assert str(registry) not in response.text


# ---- C2 P1 问数实验接口 ----
QUERY_EVALUATORS_BODY = {"evaluators": []}


def _seed_query_dataset(registry, kinds=(0, 3)):
    from tests.agent.evaluation.query_case_fixtures import FEEDBACK_CASES as DEMO_FEEDBACK_CASES
    from app.agent.evaluation.query_eval import build_query_feedback_dataset
    cases = [DEMO_FEEDBACK_CASES[index] for index in kinds]
    return EvaluationStore(registry / "evaluations", "test-project", ADMIN.id).put(
        "dataset", build_query_feedback_dataset("问数接口集", cases))


def _submit_query_experiment(client, dataset_id, *, kind="query_feedback_rescore", version=None,
                             variant=None, extra=None):
    from app.agent.evaluation.query_eval import ANSWER_EVALUATOR, FEEDBACK_EVALUATOR
    builtin = FEEDBACK_EVALUATOR if kind == "query_feedback_rescore" else ANSWER_EVALUATOR
    body = {"dataset_id": dataset_id, "kind": kind,
            "evaluator": {"name": builtin["name"], "version": version or builtin["version"]}}
    if variant:
        body["variant"] = variant
    if extra:
        body.update(extra)
    return client.post(f"{BASE}/query-experiments", json=body)


def _drain_query_jobs(registry, kinds=("query_feedback_rescore",)):
    store = EvaluationStore(registry / "evaluations", "test-project", ADMIN.id)
    jobs = EvaluationJobs(registry / "evaluations")
    handlers = {kind: __import__("app.agent.evaluation.query_experiments", fromlist=["make_query_experiment_handler"])
                .make_query_experiment_handler(store) for kind in kinds}

    async def drain():
        while True:
            job = await jobs.poll_once("test-project", handlers)
            if job is None:
                return

    asyncio.run(drain())


def test_query_experiment_endpoints_flow(client, registry):
    evaluators = client.get(f"{BASE}/query-experiments/evaluators").json()["evaluators"]
    assert [item["stage"] for item in evaluators] == ["query_feedback", "query_answer"]
    assert evaluators[0]["variants"] == ["legacy", "gap_communicated"]

    dataset_id = _seed_query_dataset(registry)
    accepted = _submit_query_experiment(client, dataset_id, variant="legacy")
    assert accepted.status_code == 202, accepted.text
    baseline_job = accepted.json()["job_id"]
    accepted = _submit_query_experiment(client, dataset_id, variant="gap_communicated")
    candidate_job = accepted.json()["job_id"]

    listed = client.get(f"{BASE}/query-experiments").json()
    assert listed["total"] == 2
    assert all(item["stage"] == "query_feedback" for item in listed["jobs"])

    _drain_query_jobs(registry)
    detail = client.get(f"{BASE}/query-experiments/{baseline_job}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["status"] == "completed"
    assert body["result"]["counts"]["scored"] == 2
    text = detail.text
    for forbidden in ("\"request\"", "manifest", "diagnostic", "details"):
        assert forbidden not in text

    comparison = client.post(f"{BASE}/query-experiments/compare", json={
        "baseline_job_id": baseline_job, "candidate_job_id": candidate_job})
    assert comparison.status_code == 200, comparison.text
    report = comparison.json()["report"]
    assert report["experiment"]["planned_changes"][0]["item"] == "partial_gap_communication"
    assert report["business_changes"]["declared"] is True

    # 非法参数与未知数据集（未知数据集用当前内置评分器版本，确保到达数据集查找）
    assert client.post(f"{BASE}/query-experiments", json={
        "dataset_id": dataset_id, "kind": "query_feedback_rescore",
        "evaluator": {"name": "query_feedback_scorer", "version": "9"}}).status_code == 422
    from app.agent.evaluation.query_eval import FEEDBACK_EVALUATOR_VERSION
    assert client.post(f"{BASE}/query-experiments", json={
        "dataset_id": "0" * 64, "kind": "query_feedback_rescore",
        "evaluator": {"name": "query_feedback_scorer", "version": FEEDBACK_EVALUATOR_VERSION},
        "variant": "legacy"}).status_code == 404
    assert client.post(f"{BASE}/query-experiments", json={
        "dataset_id": dataset_id, "kind": "query_feedback_rescore",
        "evaluator": {"name": "query_feedback_scorer", "version": "1"},
        "owner": "other"}).status_code == 422
    assert client.get(f"{BASE}/query-experiments/{'0' * 32}").status_code == 404


def test_query_experiment_cancel_and_compare_guards(client, registry):
    dataset_id = _seed_query_dataset(registry, kinds=(4,))  # 数据源失败
    job_id = _submit_query_experiment(client, dataset_id, variant="gap_communicated").json()["job_id"]
    cancelled = client.post(f"{BASE}/query-experiments/{job_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    _drain_query_jobs(registry)
    body = client.get(f"{BASE}/query-experiments/{job_id}").json()
    assert body["status"] == "cancelled" and body["result"] is None

    first = _submit_query_experiment(client, dataset_id, variant="legacy").json()["job_id"]
    _submit_query_experiment(client, dataset_id, variant="legacy")
    _drain_query_jobs(registry)
    same = client.post(f"{BASE}/query-experiments/compare", json={
        "baseline_job_id": first, "candidate_job_id": first})
    assert same.status_code == 422
    mismatch = client.post(f"{BASE}/query-experiments/compare", json={
        "baseline_job_id": first, "candidate_job_id": "0" * 32})
    assert mismatch.status_code == 404


# ---- 数据集目录与问数样例导入（首版） ----
def _query_preview_body(stage="query_feedback", cases=None, name="导入样例"):
    from tests.agent.evaluation.query_case_fixtures import (
        ANSWER_CASES as DEMO_ANSWER_CASES,
        FEEDBACK_CASES as DEMO_FEEDBACK_CASES)
    source = DEMO_FEEDBACK_CASES if stage == "query_feedback" else DEMO_ANSWER_CASES
    return {"stage": stage, "name": name, "cases": cases if cases is not None else [source[0]]}


def _dataset_files_all(registry):
    return sorted((registry / "evaluations").rglob("kind-dataset/*.json"))


def test_dataset_catalog_and_detail_isolate_scope(client, registry):
    from app.agent.evaluation.query_eval import build_query_feedback_dataset
    from tests.agent.evaluation.query_case_fixtures import FEEDBACK_CASES as DEMO_FEEDBACK_CASES
    from app.agent.evaluation.trace_dataset import build_frozen_dataset

    store = EvaluationStore(registry / "evaluations", "test-project", ADMIN.id)
    diagnostic_id = store.put("dataset", build_frozen_dataset("冻结诊断", [
        ("trace-session-raw", "trace-run-raw", {
            "steps_recorded": False, "reason": "no_context_steps",
        }),
    ]))
    feedback_id = store.put("dataset", build_query_feedback_dataset("问数反馈", DEMO_FEEDBACK_CASES))
    legacy_id = store.put("dataset", {"schema_version": 1, "target": "agent_trace",
                                      "cases": [{"id": "trace"}]})
    other_store = EvaluationStore(registry / "evaluations", "test-project", "other-admin")
    other_store.put("dataset", build_query_feedback_dataset("别的管理员", DEMO_FEEDBACK_CASES))

    catalog = client.get(f"{BASE}/dataset-catalog").json()
    assert catalog["total"] == 2 and catalog["corrupt_count"] == 0
    assert {item["dataset_id"] for item in catalog["items"]} == {diagnostic_id, feedback_id}
    assert "trace-session-raw" not in json.dumps(catalog)

    filtered = client.get(f"{BASE}/dataset-catalog?type=query_feedback").json()
    assert [item["dataset_id"] for item in filtered["items"]] == [feedback_id]
    assert client.get(f"{BASE}/dataset-catalog?type=bogus").status_code == 422
    paged = client.get(f"{BASE}/dataset-catalog?offset=1&limit=1").json()
    assert paged["total"] == 2 and len(paged["items"]) == 1

    detail = client.get(f"{BASE}/dataset-catalog/{feedback_id}").json()
    assert detail["available_versions"] == ["legacy", "gap_communicated"]
    assert detail["cases"] and set(detail["cases"][0]) == {
        "case_id", "verification_status", "evidence_refs"}
    assert client.get(f"{BASE}/dataset-catalog/{legacy_id}").status_code == 404
    assert client.get(f"{BASE}/dataset-catalog/{'0' * 64}").status_code == 404
    assert client.get(f"{BASE}/dataset-catalog/not-a-digest").status_code == 422

    other_client = TestClient(_app(CurrentUser(id="other-admin", username="other",
                                               display_name="其他管理员", is_admin=True)))
    assert other_client.get(f"{BASE}/dataset-catalog/{feedback_id}").status_code == 404
    assert other_client.get(f"{BASE}/dataset-catalog").json()["total"] == 1
    other_project = TestClient(_app(ADMIN, project="other-project"))
    assert other_project.get(f"{BASE}/dataset-catalog/{feedback_id}").status_code == 404
    assert other_project.get(f"{BASE}/dataset-catalog/{feedback_id}").json()["detail"]


def test_query_dataset_preview_import_and_validation(client, registry):
    from tests.agent.evaluation.query_case_fixtures import FEEDBACK_CASES as DEMO_FEEDBACK_CASES

    before = _dataset_files_all(registry)
    body = _query_preview_body()
    preview = client.post(f"{BASE}/query-datasets/preview", json=body)
    assert preview.status_code == 200, preview.text
    payload = preview.json()
    assert payload["preview_hash"] and len(payload["preview_hash"]) == 64
    assert payload["total"] == 1 and payload["stage"] == "query_feedback"
    assert payload["available_versions"] == ["legacy", "gap_communicated"]
    assert _dataset_files_all(registry) == before  # preview never writes

    conflict = client.post(f"{BASE}/query-datasets", json={**body, "preview_hash": "0" * 64})
    assert conflict.status_code == 409
    assert _dataset_files_all(registry) == before

    created = client.post(f"{BASE}/query-datasets", json={**body, "preview_hash": payload["preview_hash"]})
    assert created.status_code == 201, created.text
    dataset_id = created.json()["dataset_id"]
    assert dataset_id == payload["preview_hash"]
    assert len(_dataset_files_all(registry)) == len(before) + 1
    detail = client.get(f"{BASE}/dataset-catalog/{dataset_id}").json()
    assert detail["stage"] == "query_feedback" and detail["case_count"] == 1
    # 同一内容再次保存得到相同 ID，不重复写文件。
    again = client.post(f"{BASE}/query-datasets", json={**body, "preview_hash": payload["preview_hash"]})
    assert again.status_code == 201 and again.json()["dataset_id"] == dataset_id

    invalid_cases = [
        {**DEMO_FEEDBACK_CASES[0], "question": "查看 https://example.com 轨迹"},
        {**DEMO_FEEDBACK_CASES[0], "unknown_field": 1},
        {**DEMO_FEEDBACK_CASES[0], "frozen_sources": []},
    ]
    for case in invalid_cases:
        response = client.post(f"{BASE}/query-datasets/preview", json=_query_preview_body(cases=[case]))
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["message"]
        assert response.json()["detail"]["errors"]
    assert client.post(f"{BASE}/query-datasets/preview", json={
        "stage": "query_feedback", "name": "超限",
        "cases": [DEMO_FEEDBACK_CASES[0]] * 21,
    }).status_code == 422
    assert client.post(f"{BASE}/query-datasets/preview", json={
        "stage": "query_feedback", "name": "多字段", "cases": [], "owner": "other",
    }).status_code == 422
    oversized = {**DEMO_FEEDBACK_CASES[0], "question": "x" * 300000}
    assert client.post(f"{BASE}/query-datasets/preview",
                       json=_query_preview_body(cases=[oversized])).status_code == 422
    assert client.post(f"{BASE}/query-datasets", json={
        **_query_preview_body(), "preview_hash": "0" * 64, "project": "other",
    }).status_code == 422
    # 非法请求不写文件。
    assert len(_dataset_files_all(registry)) == len(before) + 1
    # 错误体不回显敏感输入内容（超限/多字段/坏 JSON 均只回字段级原因）。
    secret_payload = {"stage": "query_feedback", "name": "SECRETNAME",
                      "cases": [{"question": "SECRETTOKEN"}] * 21}
    secret_response = client.post(f"{BASE}/query-datasets/preview", json=secret_payload)
    assert secret_response.status_code == 422
    assert "SECRETTOKEN" not in secret_response.text
    assert "SECRETNAME" not in secret_response.text
    extra_secret = client.post(f"{BASE}/query-datasets/preview", json={
        "stage": "query_feedback", "name": "合法", "cases": [], "SECRETKEY": "SECRETVAL",
    })
    assert extra_secret.status_code == 422 and "SECRETVAL" not in extra_secret.text
    bad_json = client.post(f"{BASE}/query-datasets/preview", content=b"{SECRETBROKEN",
                           headers={"Content-Type": "application/json"})
    assert bad_json.status_code == 422 and "SECRETBROKEN" not in bad_json.text


def test_query_dataset_import_requires_explicit_answer_source(client, registry):
    from tests.agent.evaluation.query_case_fixtures import ANSWER_CASES as DEMO_ANSWER_CASES
    case = {key: value for key, value in DEMO_ANSWER_CASES[0].items() if key != "answer_source"}
    response = client.post(f"{BASE}/query-datasets/preview",
                           json=_query_preview_body("query_answer", [case]))
    assert response.status_code == 422
    assert any("answer_source" in item["field"] for item in response.json()["detail"]["errors"])
    valid = client.post(f"{BASE}/query-datasets/preview",
                        json=_query_preview_body("query_answer", [DEMO_ANSWER_CASES[0]]))
    assert valid.status_code == 200
    assert valid.json()["source_type"] == "query_answer_synthetic"
    assert valid.json()["pending_manual_count"] >= 0


def test_query_experiment_views_expose_variant_and_source(client, registry):
    dataset_id = _seed_query_dataset(registry)
    baseline = _submit_query_experiment(client, dataset_id, variant="legacy").json()["job_id"]
    _submit_query_experiment(client, dataset_id, variant="gap_communicated")
    listed = client.get(f"{BASE}/query-experiments").json()["jobs"]
    assert {item["variant"] for item in listed} == {"legacy", "gap_communicated"}
    assert {item["source"] for item in listed} == {"offline_replay"}
    _drain_query_jobs(registry)
    detail = client.get(f"{BASE}/query-experiments/{baseline}").json()
    assert detail["variant"] == "legacy"
    assert detail["result"]["variant"] == "legacy"
    assert detail["result"]["source"] == "offline_replay"


def test_query_experiment_scope_isolation(client, registry):
    dataset_id = _seed_query_dataset(registry)
    job_id = _submit_query_experiment(client, dataset_id, variant="legacy").json()["job_id"]
    other_owner = TestClient(_app(CurrentUser(id="other-admin", username="other",
                                              display_name="其他管理员", is_admin=True)))
    assert other_owner.get(f"{BASE}/query-experiments/{job_id}").status_code == 404
    assert other_owner.get(f"{BASE}/query-experiments").json()["total"] == 0
    other_project = TestClient(_app(ADMIN, project="other-project"))
    assert other_project.get(f"{BASE}/query-experiments/{job_id}").status_code == 404

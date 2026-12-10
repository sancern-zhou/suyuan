"""调用轨迹页签接口：管理员守卫、报告作业（子进程 + 文件状态）、按运行诊断。"""
import asyncio
import json
import os
import sys
import time
from functools import partial

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.dependencies import require_current_user
from app.auth.models import CurrentUser
from app.services.context_trajectory import ContextTrajectoryStore
from app.services.model_trajectory import ModelTrajectoryStore
from app.tools.guangdong import trajectory_report
from app.tools.guangdong.trajectory_report import TrajectoryReportManager

ADMIN = CurrentUser(id="ops-suncereltd", username="suncereltd", display_name="管理员", is_admin=True)
VIEWER = CurrentUser(id="viewer", username="viewer", display_name="普通用户", is_admin=False)
BASE = "/api/gd/ops-audit-evaluation/trajectory"
TRAJECTORY_PATHS = [
    "GET /report", "POST /report", "GET /report/compare", "GET /runs",
    "GET /runs/assessment?session_id=s&run_id=r", "GET /runs/steps?session_id=s&run_id=r",
]
REQUEST = "0000000000000-" + "a" * 32
DEAD_PID = 424242


@pytest.fixture
def registry(tmp_path, monkeypatch):
    import app.services.context_trajectory as context_trajectory
    import app.services.model_trajectory as model_trajectory

    monkeypatch.setattr(model_trajectory, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(context_trajectory, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(trajectory_report, "get_data_registry", lambda: tmp_path)
    return tmp_path


def _app(user: CurrentUser) -> FastAPI:
    from app.api import gd_ops_audit_evaluation_routes as routes

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[require_current_user] = lambda: user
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
    codes = {}
    for path in TRAJECTORY_PATHS:
        method, url = path.split(" ", 1)
        response = client.request(method, BASE + url, **({"json": {"since": None}} if method == "POST" else {}))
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
    assert not (registry / "trajectory_report" / "running.lock").exists()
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
    assert not (registry / "trajectory_report" / "running.lock").exists()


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
    stamp = time.time() + 5  # 报告晚于作业开始时间
    os.utime(report_path, (stamp, stamp))

    status = client.get(f"{BASE}/report").json()["status"]

    assert status["state"] == "succeeded" and status["scan_seconds"] == 3.5
    assert client.get(f"{BASE}/report").json()["report"]["overview"]["model_calls"] == 7


def test_running_job_blocks_a_second_start(client, registry, monkeypatch):
    monkeypatch.setattr(TrajectoryReportManager, "_job_is_alive", lambda self, status: True)
    _seed_job_file(registry / "trajectory_report")

    response = client.post(f"{BASE}/report", json={"since": None})

    assert response.status_code == 409 and "正在生成" in response.json()["detail"]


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


def test_job_runs_under_a_selector_event_loop_like_uvicorn_on_windows(registry):
    """守门：线上 uvicorn 在 Windows 用 SelectorEventLoop，它不支持
    asyncio.create_subprocess_exec（会抛 NotImplementedError）。报告作业必须改用
    同步 Popen + to_thread，才能在真实服务里跑起来——TestClient 的默认循环发现不了这点。
    """
    report_path = registry / "trajectory_report" / "report.json"

    async def scenario():
        manager = TrajectoryReportManager()
        await manager.start(since=None, requested_by=ADMIN.id,
                            command=[sys.executable, "-c", f"open(r'{report_path}', 'w').write('{{}}')"])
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
    assert not (registry / "trajectory_report" / "running.lock").exists()


def test_manager_command_runs_the_shared_cli_with_the_deployment_store(registry):
    command = TrajectoryReportManager().command("2026-12-01")

    assert command[:5] == [sys.executable, "-X", "utf8", "-m", "app.agent.evaluation.model_trace_report"]
    assert command[command.index("--store-dir") + 1] == str(registry / "model_trajectory")
    assert command[command.index("--since") + 1] == "2026-12-01"
    assert command[command.index("--output") + 1] == str(registry / "trajectory_report" / "report.json")
    assert command[command.index("--runs-output") + 1] == str(registry / "trajectory_report" / "runs.json")
    assert "--since" not in TrajectoryReportManager().command(None)

    assert trajectory_report.normalize_since("") is None
    assert trajectory_report.normalize_since("20261201") == "2026-12-01"
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        trajectory_report.normalize_since("yesterday")

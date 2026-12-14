"""Delegation lineage through the real CallSubAgentTool entry and task boundary.

External model calls are replaced with a fixture call, but the trajectory scope,
asyncio scheduling and write/read path are the production ones.
"""
import asyncio
from types import SimpleNamespace

import pytest

from app.agent.evaluation.context_assessment import assess_context_run
from app.services import model_trajectory as trajectory
from app.services.context_trajectory import ContextTrajectoryStore, capture_context_step
from app.services.model_trajectory import ModelTrajectoryStore
from app.agent.workflow.background_tasks import background_task_registry
from app.tools.agent_tools.call_sub_agent import CallSubAgentTool


class _FakeModel:
    provider = "fixture"
    model = "fixture-model"
    api_mode = "chat_completions"

    @trajectory.trace_model_call
    async def call(self, messages, system=None):
        return {
            "content": [{"type": "text", "text": "child answer"}],
            "usage": {"input_tokens": 10, "output_tokens": 2},
        }


@pytest.fixture
def stores(tmp_path, monkeypatch):
    import app.services.context_trajectory as context_trajectory

    models = ModelTrajectoryStore(tmp_path / "model_trajectory")
    steps = ContextTrajectoryStore(tmp_path / "context_trajectory")
    monkeypatch.setattr(trajectory, "ModelTrajectoryStore", lambda: models)
    monkeypatch.setattr(context_trajectory, "ContextTrajectoryStore", lambda: steps)
    monkeypatch.setattr(
        "app.agent.evaluation.context_assessment.get_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    monkeypatch.setattr(CallSubAgentTool, "_record_route_decision", lambda self, context, kwargs: None)
    return models, steps


def _fake_child(goal, session_id=None):
    child_session = session_id or f"child-session-{goal}"
    run_id = f"child-run-{goal}"
    return child_session, run_id


@pytest.fixture
def child_runner(monkeypatch):
    async def run(self, **kwargs):
        child_session, run_id = _fake_child(
            str(kwargs.get("goal") or "task"), kwargs.get("session_id")
        )
        with trajectory.trajectory_scope(child_session, run_id=run_id):
            await _FakeModel().call([{"role": "user", "content": child_session}])
        return {
            "status": "success", "success": True,
            "result": "done",
            "data": {"result_envelope": {"status": "completed", "summary": "done"}},
            "metadata": {"session_id": child_session},
        }
    monkeypatch.setattr(CallSubAgentTool, "_execute_foreground_as_subagent", run)


async def _launch(tool, call_id, goal, **kwargs):
    context = SimpleNamespace(runtime_mode="expert", session_id="parent-session")
    with trajectory.trajectory_tool_scope(call_id):
        result = await tool.execute(
            context=context, target_mode="office", goal=goal, run_in_background=True, **kwargs,
        )
    task_id = result["data"]["background_task"]["task_id"]
    task = background_task_registry._tasks[task_id]["task"]
    await task
    return result


@pytest.mark.asyncio
async def test_parallel_delegations_keep_their_own_parent_tool_call(stores, child_runner):
    models, steps = stores
    async with capture_context_step("parent-session", "parent-run", "expert", 1) as step:
        step.record("tool_use", tool="call_sub_agent", tool_call_id="delegation-1")
        step.record("tool_use", tool="call_sub_agent", tool_call_id="delegation-2")
        with trajectory.trajectory_scope("parent-session", run_id="parent-run"):
            tool = CallSubAgentTool()
            await asyncio.gather(
                _launch(tool, "delegation-1", "one"),
                _launch(tool, "delegation-2", "two"),
            )

    summary = assess_context_run("parent-session", "parent-run", steps=steps, models=models)
    rows = {row["run_id"]: row for row in summary["child_runs"]}
    assert rows["child-run-one"]["parent_run_id"] == "parent-run"
    assert rows["child-run-one"]["parent_session_id"] == "parent-session"
    assert rows["child-run-one"]["parent_tool_call_id"] == "delegation-1"
    assert rows["child-run-one"]["association"]["status"] == "linked"
    assert rows["child-run-one"]["association"]["parent_tool"] == "call_sub_agent"
    assert rows["child-run-two"]["parent_tool_call_id"] == "delegation-2"
    assert rows["child-run-two"]["association"]["status"] == "linked"
    # 落盘记录本身也要带父会话标识（修复复核发现的采集缺口）。
    stored, = models.read("child-session-one")["records"]
    assert stored["parent_session_id"] == "parent-session"
    assert stored["parent_run_id"] == "parent-run"


@pytest.mark.asyncio
async def test_one_child_session_can_hold_two_runs_with_distinct_parents(stores, child_runner):
    models, steps = stores
    async with capture_context_step("parent-session", "parent-run", "expert", 1) as step:
        step.record("tool_use", tool="call_sub_agent", tool_call_id="delegation-1")
        step.record("tool_use", tool="call_sub_agent", tool_call_id="delegation-2")
        with trajectory.trajectory_scope("parent-session", run_id="parent-run"):
            tool = CallSubAgentTool()
            await _launch(tool, "delegation-1", "first", session_id="shared-child")
            await _launch(tool, "delegation-2", "second", session_id="shared-child")

    summary = assess_context_run("parent-session", "parent-run", steps=steps, models=models)
    rows = {row["run_id"]: row for row in summary["child_runs"]}
    assert set(rows) == {"child-run-first", "child-run-second"}
    assert rows["child-run-first"]["session_id"] == rows["child-run-second"]["session_id"] == "shared-child"
    assert rows["child-run-first"]["parent_tool_call_id"] == "delegation-1"
    assert rows["child-run-second"]["parent_tool_call_id"] == "delegation-2"


@pytest.mark.asyncio
async def test_cancelled_delegation_does_not_leak_parent_ids_into_the_next_task(stores, child_runner):
    models, steps = stores
    context = SimpleNamespace(runtime_mode="expert", session_id="parent-session")
    async with capture_context_step("parent-session", "parent-run", "expert", 1) as step:
        step.record("tool_use", tool="call_sub_agent", tool_call_id="delegation-old")
        step.record("tool_use", tool="call_sub_agent", tool_call_id="delegation-new")
        with trajectory.trajectory_scope("parent-session", run_id="parent-run"):
            tool = CallSubAgentTool()
            with trajectory.trajectory_tool_scope("delegation-old"):
                launched = await tool.execute(
                    context=context, target_mode="office", goal="cancelled", run_in_background=True,
                )
            old_task = background_task_registry._tasks[
                launched["data"]["background_task"]["task_id"]
            ]["task"]
            old_task.cancel()
            await asyncio.gather(old_task, return_exceptions=True)
            await _launch(tool, "delegation-new", "after-cancel")

    summary = assess_context_run("parent-session", "parent-run", steps=steps, models=models)
    assert [row["run_id"] for row in summary["child_runs"]] == ["child-run-after-cancel"]
    assert summary["child_runs"][0]["parent_tool_call_id"] == "delegation-new"


@pytest.mark.asyncio
async def test_failed_delegation_does_not_leak_parent_ids_into_the_next_task(stores, monkeypatch):
    models, steps = stores
    context = SimpleNamespace(runtime_mode="expert", session_id="parent-session")

    async def run(self, **kwargs):
        if kwargs.get("goal") == "boom":
            raise RuntimeError("child failed before producing a trajectory")
        child_session, run_id = _fake_child(str(kwargs.get("goal")))
        with trajectory.trajectory_scope(child_session, run_id=run_id):
            await _FakeModel().call([{"role": "user", "content": child_session}])
        return {"status": "success", "success": True, "metadata": {"session_id": child_session}}

    monkeypatch.setattr(CallSubAgentTool, "_execute_foreground_as_subagent", run)
    async with capture_context_step("parent-session", "parent-run", "expert", 1) as step:
        step.record("tool_use", tool="call_sub_agent", tool_call_id="delegation-bad")
        step.record("tool_use", tool="call_sub_agent", tool_call_id="delegation-good")
        with trajectory.trajectory_scope("parent-session", run_id="parent-run"):
            tool = CallSubAgentTool()
            with trajectory.trajectory_tool_scope("delegation-bad"):
                launched = await tool.execute(
                    context=context, target_mode="office", goal="boom", run_in_background=True,
                )
            failed_task = background_task_registry._tasks[
                launched["data"]["background_task"]["task_id"]
            ]["task"]
            with pytest.raises(RuntimeError):
                await failed_task
            await _launch(tool, "delegation-good", "good")

    summary = assess_context_run("parent-session", "parent-run", steps=steps, models=models)
    assert [row["run_id"] for row in summary["child_runs"]] == ["child-run-good"]
    assert summary["child_runs"][0]["parent_tool_call_id"] == "delegation-good"

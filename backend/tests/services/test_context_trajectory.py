import asyncio
import json
from types import SimpleNamespace

import pytest

from app.agent.evaluation.context_assessment import assess_context_page, assess_context_run
from app.services import context_trajectory as context
from app.services import model_trajectory as trajectory


@pytest.fixture
def stores(tmp_path, monkeypatch):
    steps = context.ContextTrajectoryStore(tmp_path / "steps")
    models = trajectory.ModelTrajectoryStore(tmp_path / "models")
    monkeypatch.setattr(context, "ContextTrajectoryStore", lambda: steps)
    monkeypatch.setattr(trajectory, "ModelTrajectoryStore", lambda: models)
    return steps, models


class Model:
    provider = "fixture"
    model = "fixture-model"
    api_mode = "anthropic_messages"

    @trajectory.trace_model_call
    async def complete(self, messages, system=None, tools=None):
        await trajectory.record_provider_request(self, {"messages": messages, "system": system, "tools": tools})
        trajectory.record_request_budget(SimpleNamespace(
            provider=self.provider, model=self.model, estimated_tokens=100, available_input_tokens=400,
            reserved_output_tokens=64,
        ), within_budget=True)
        return {"content": [], "usage": {"input_tokens": 20, "output_tokens": 3, "cache_read_input_tokens": 5}}


@pytest.mark.asyncio
async def test_step_links_model_attempt_budget_and_context_events(stores):
    steps, models = stores
    schema = {"name": "tool_search", "parameters": {"type": "object"}}
    system = [{'text': '<context_layer name="mode_policy" priority="1">private mode prompt</context_layer>'}]
    history = [{"role": "user", "content": "private history"}]
    with trajectory.trajectory_scope("session", run_id="run"):
        async with context.capture_context_step("session", "run", "query", 1) as step:
            await step.record_assembly({
                "totals": {"total_with_tools_est": 100},
                "context_layers": [{"name": "mode_policy", "scope": "system", "active": True}],
            }, system, "private current turn", [schema], set(), {"selected_skill": "private skill"}, history)
            await Model().complete(history, system=system, tools=[schema])
            await step.record_runtime_event({"type": "tool_use", "data": {
                "tool_name": "tool_search", "tool_use_id": "call-1", "input": {"query": "private search"},
            }})
            await step.record_runtime_event({"type": "tool_result", "data": {
                "tool_name": "tool_search", "tool_use_id": "call-1", "result": {
                    "success": True, "data": {"tools": [{"schema": {"name": "station_query"}}]},
                },
            }})
            await step.record_runtime_event({"type": "tool_result", "data": {
                "tool_name": "view_skill", "tool_use_id": "call-2", "result": {
                    "success": True, "data": {"name": "report", "content": "private skill body"},
                    "resource_tracking": {"durable": True, "resource_ids": ["resource-1"]},
                },
            }})

    step_record, = steps.read("session", run_id="run")["records"]
    call_record, = models.read("session")["records"]
    assert call_record["context_step_id"] == step_record["step_id"] == step.step_id
    assert models.read_request("session", call_record["request_id"]) == call_record
    assert models.read_request("different-session", call_record["request_id"]) is None
    assert models.read_request("session", "../unknown") is None
    events = {event["type"]: event for event in step_record["events"]}
    assembly = events["assembly"]
    assert assembly["layers"][0]["content_sha256"] == context.content_digest(system[0]["text"])
    assert assembly["dynamic_sources"]["selected_skill"] == context.content_digest("private skill")
    assert events["model_call"]["request_id"] == call_record["request_id"]
    assert events["tool_discovery"]["tools"][0]["name"] == "station_query"
    assert events["skill_read"]["content_sha256"] == context.content_digest("private skill body")
    assert events["resources_published"]["resource_ids"] == ["resource-1"]
    provider_request, = call_record["provider_requests"]
    assert provider_request["tools"][0]["name"] == "tool_search"
    assert provider_request["payload_sha256"] == context.content_digest({"messages": history, "system": system, "tools": [schema]})
    assert "private" not in json.dumps([step_record, provider_request])

    assessment = assess_context_page("session", "run", steps=steps, models=models)
    assert assessment["coverage"] == {"observed_model_calls": 1, "linked_model_calls": 1, "usage_reported_model_calls": 1}
    assert assessment["reported_usage"] == {"input_tokens": 25, "output_tokens": 3}
    assert {row["check"] for row in assessment["findings"] if row["status"] == "fail"} == set()
    assert "private" not in json.dumps(assessment)


@pytest.mark.asyncio
async def test_run_filter_paginates_before_limit_and_missing_link_is_unknown(stores):
    steps, models = stores
    async with context.capture_context_step("session", "selected", "query", 1) as older:
        pass
    async with context.capture_context_step("session", "selected", "query", 2) as newer:
        newer.record_model_call("00000000000000000000-" + "0" * 32, "main", None)
    async with context.capture_context_step("session", "different", "query", 1):
        pass
    page = steps.read("session", run_id="selected", limit=1)
    assert [row["step_id"] for row in page["records"]] == [newer.step_id]
    assert page["has_more"]
    previous = steps.read("session", run_id="selected", limit=1, before=page["oldest_step_id"])
    assert [row["step_id"] for row in previous["records"]] == [older.step_id]
    assert not previous["has_more"]
    assessment = assess_context_page("session", "selected", limit=1, steps=steps, models=models)
    assert assessment["coverage"]["linked_model_calls"] == 0
    assert assessment["reported_usage"]["input_tokens"] is None
    assert assessment["checks"]["pass"] == assessment["checks"]["fail"] == 0
    assert any(row["check"] == "model_call_link" and row["status"] == "unknown" for row in assessment["findings"])
    assert assess_context_page("other", "selected", steps=steps, models=models)["status"] == "unknown"


@pytest.mark.asyncio
async def test_nested_and_concurrent_steps_keep_session_and_tool_identity(stores):
    steps, models = stores

    async def run_parent():
        with trajectory.trajectory_scope("parent", run_id="parent-run"):
            async with context.capture_context_step("parent", "parent-run", "assistant", 1) as parent:
                with trajectory.trajectory_tool_scope("delegation-call"):
                    await Model().complete([])
                    with trajectory.trajectory_scope("child", run_id="child-run"):
                        async with context.capture_context_step("child", "child-run", "expert", 1):
                            with trajectory.trajectory_tool_scope("child-tool"):
                                await Model().complete([])
                assert context.current_context_step() is parent

    async def run_other():
        with trajectory.trajectory_scope("other", run_id="other-run"):
            async with context.capture_context_step("other", "other-run", "query", 1):
                await Model().complete([])

    await asyncio.gather(run_parent(), run_other())
    child, = models.read("child")["records"]
    assert child["root_run_id"] == child["parent_run_id"] == "parent-run"
    assert child["parent_tool_call_id"] == "delegation-call"
    assert child["tool_call_id"] == "child-tool"
    for session in ("parent", "child", "other"):
        row, = steps.read(session)["records"]
        event, = row["events"]
        assert models.read_request(session, event["request_id"])["context_step_id"] == row["step_id"]


@pytest.mark.asyncio
async def test_step_persistence_failure_does_not_break_execution(stores, monkeypatch):
    steps, _ = stores

    def fail(record):
        raise OSError("disk full")

    monkeypatch.setattr(steps, "write", fail)
    async with context.capture_context_step("session", "run", "query", 1) as step:
        step.record("observation")
    assert context.current_context_step() is None
    assert steps.read("session")["records"] == []


@pytest.mark.asyncio
async def test_assessment_checks_the_sent_tool_list_and_budget(stores):
    steps, models = stores
    async with context.capture_context_step("session", "run", "query", 1) as step:
        request_id = "00000000000000000001-" + "f" * 32
        step.record("assembly", tools=[{"name": "query_data"}])
        step.record_model_call(request_id, "main", None)
        await asyncio.to_thread(models.write, {
            "session_id": "session", "root_session_id": "session", "run_id": "run",
            "request_id": request_id, "context_step_id": step.step_id, "status": "completed",
            "provider_requests": [{"payload_sha256": "fixture-hash", "tools": []}],
            "budget_checks": [{"within_budget": False}],
            "response": {"content": [{"type": "tool_use", "name": "query_data", "id": "call-1"}]},
        })

    assessment = assess_context_page("session", "run", steps=steps, models=models)
    failures = {finding["check"]: finding["evidence"] for finding in assessment["findings"] if finding["status"] == "fail"}
    assert set(failures) == {"tool_visible_at_send", "request_budget"}
    assert failures["tool_visible_at_send"]["tool_call_id"] == "call-1"
    assert failures["tool_visible_at_send"]["request_id"] == request_id


@pytest.mark.asyncio
async def test_run_summary_counts_root_and_child_calls_without_opening_child_context(stores):
    steps, models = stores
    with trajectory.trajectory_scope("root", run_id="target"):
        async with context.capture_context_step("root", "target", "assistant", 0, phase="run") as lifecycle:
            async with context.capture_context_step("root", "target", "assistant", 1) as step:
                await Model().complete([])
                step.record("tool_use", tool="tool_search", tool_call_id="search")
                step.record("tool_attempt", tool="tool_search", tool_call_id="search", duration_ms=4)
                step.record("tool_attempt", tool="tool_search", tool_call_id="search", duration_ms=6)
                step.record("tool_result", tool="tool_search", tool_call_id="search", success=True)
                step.record("tool_discovery", tool_call_id="search", tools=[])
                with trajectory.trajectory_scope("child", run_id="child-run"):
                    async with context.capture_context_step("child", "child-run", "query", 1):
                        await Model().complete([])
            await lifecycle.record_runtime_event({"type": "complete", "data": {"answer": "private answer"}})

    with trajectory.trajectory_scope("root", run_id="different"):
        async with context.capture_context_step("root", "different", "assistant", 1):
            await Model().complete([])

    result = assess_context_run("root", "target", steps=steps, models=models)
    assert result["scope"] == "run" and result["status"] == "available"
    assert result["run"]["status"] == "completed"
    assert result["run"]["wall_ms"] >= 0
    assert result["coverage"]["session_steps"] == 2
    assert result["coverage"]["child_runs_with_model_records"] == result["coverage"]["child_model_calls"] == 1
    assert result["models"]["logical_calls"] == result["models"]["provider_requests_observed"] == 2
    assert result["models"]["linked_to_session_steps"] == 1
    assert result["models"]["reported_usage"] == {"status": "reported", "input_tokens": 50, "output_tokens": 6}
    assert result["models"]["cache"]["read_share_of_reported_input"] == 0.2
    assert result["models_by_source"]["subagent"]["logical_calls"] == 1
    assert result["tools"]["by_tool"]["tool_search"]["retries_observed"] == 1
    assert result["tools"]["cumulative_execution_ms"] == 10
    assert "private answer" not in json.dumps(result)


@pytest.mark.asyncio
async def test_run_summary_keeps_partial_usage_and_prefers_verified_step_link(stores):
    steps, models = stores
    missing = "00000000000000000001-" + "0" * 32
    request_id = "00000000000000000002-" + "f" * 32
    async with context.capture_context_step("root", "run", "query", 1) as old:
        old.record_model_call(request_id, "main", None)
        old.record_model_call(missing, "main", None)
    async with context.capture_context_step("root", "run", "query", 2) as valid:
        valid.record_model_call(request_id, "main", None)
        await asyncio.to_thread(models.write, {
            "session_id": "root", "root_session_id": "root", "run_id": "run", "request_id": request_id,
            "context_step_id": valid.step_id, "status": "completed", "token_usage_mode": "chat_completions",
            "provider_requests": [{"payload_sha256": "first", "tools": []}, {"payload_sha256": "second", "tools": []}],
            "response": {"usage": {"input_tokens": 30, "output_tokens": 0, "cache_read_input_tokens": 10}},
        })
    result = assess_context_run("root", "run", steps=steps, models=models)
    assert result["status"] == "partial"
    assert result["coverage"]["missing_model_records"] == 1
    assert result["models"]["linked_to_session_steps"] == 1
    assert result["models"]["additional_provider_sends_observed"] == 1
    assert result["models"]["reported_usage"] == {"status": "partial", "input_tokens": 30, "output_tokens": 0}
    assert result["models"]["cache"]["read_tokens"] == 10
    assert result["run"]["wall_ms"] is None

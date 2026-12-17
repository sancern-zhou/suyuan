import asyncio
import json
from types import SimpleNamespace

import pytest

from app.agent.evaluation import context_assessment as assessment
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
    assert result["child_runs"] == [{
        "session_id": "child", "run_id": "child-run", "parent_session_id": "root",
        "parent_run_id": "target", "parent_tool_call_id": None, "model_calls": 1,
        "association": {"status": "unknown", "reason": "partial_parent_ids", "parent_tool": None},
    }]
    assert result["child_runs_truncated"] is False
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


def _tool_call(step, call_id, tool, digest, success):
    step.record("tool_use", tool_call_id=call_id, tool=tool, input_sha256=digest)
    step.record("tool_result", tool_call_id=call_id, tool=tool, success=success)


def _process_checks(stores, run_id, check):
    records = stores[0].read("session", run_id=run_id)["records"]
    findings = assessment._process_findings(records, "session", stores[0])[0]
    return {row["evidence"]["tool_call_id"]: row for row in findings if row["check"] == check}


@pytest.mark.asyncio
async def test_run_summary_judges_stub_calls_by_recorded_contract_delivery(stores):
    steps, models = stores
    tools = [{"name": "tool_search"}, {"name": "mart_sql", "stub": True}, {"name": "run_report", "stub": True}]
    async with context.capture_context_step("session", "run", "query", 1) as search:
        search.record("assembly", tools=tools)
        search.record("tool_result", tool="tool_search", tool_call_id="search", success=True)
        search.record("tool_discovery", tool_call_id="search", tools=[{"name": "mart_sql"}])
    async with context.capture_context_step("session", "run", "query", 2) as queried:
        queried.record("assembly", tools=tools)
        _tool_call(queried, "sql", "mart_sql", context.content_digest({"sql": "private sql"}), True)
        _tool_call(queried, "report", "run_report", "first", False)
    async with context.capture_context_step("session", "run", "query", 3) as retried:
        retried.record("assembly", tools=tools)
        _tool_call(retried, "report-retry", "run_report", "second", True)

    result = assess_context_run("session", "run", steps=steps, models=models)
    assert result["evaluator"] == {"name": "context_trajectory_checks", "version": "3", "method": "code"}
    assert result["checks_by_name"]["stub_call"] == {"pass": 2, "fail": 0, "unknown": 1}
    stubs = _process_checks(stores, "run", "stub_call")
    assert stubs["sql"]["status"] == "pass"
    assert stubs["sql"]["evidence"]["delivery"] == {"step_id": search.step_id, "tool_call_id": "search"}
    # A failed call without recorded delivery has no structured cause to establish a contract issue.
    assert stubs["report"]["status"] == "unknown"
    assert stubs["report"]["evidence"]["contract_delivered_before"] is False
    assert stubs["report"]["evidence"]["success"] is False
    assert stubs["report"]["evidence"]["reason"] == "failure_cause_unknown"
    # Success is recorded even when no earlier contract delivery was captured.
    assert stubs["report-retry"]["status"] == "pass"
    assert stubs["report-retry"]["evidence"]["contract_delivered_before"] is False
    assert result["process"] == {
        "tool_calls": 3, "failed_tool_calls": 1, "repeated_tool_calls": 0,
        "stub_calls": 3, "stub_calls_without_recorded_delivery": 2,
    }
    assert "private" not in json.dumps(result)


@pytest.mark.asyncio
async def test_stub_call_accepts_contract_delivered_in_an_earlier_run_of_the_session(stores, monkeypatch):
    steps, models = stores
    async with context.capture_context_step("session", "earlier", "query", 1) as first:
        first.record("tool_result", tool="tool_search", tool_call_id="search", success=True)
        first.record("tool_discovery", tool_call_id="search", tools=[{"name": "mart_sql"}])
    async with context.capture_context_step("session", "later", "query", 1) as step:
        step.record("assembly", tools=[{"name": "mart_sql", "stub": True}])
        _tool_call(step, "sql", "mart_sql", "query", False)

    delivered, = _process_checks(stores, "later", "stub_call").values()
    assert delivered["status"] == "pass"
    assert delivered["evidence"]["delivery"]["step_id"] == first.step_id

    read = steps.read

    def scan_stopped_before_delivery(session_id, **options):
        # A session scan that stopped early saw none of the earlier run's steps.
        if options.get("run_id") is None:
            return {"records": [], "has_more": True, "oldest_step_id": None, "scan_truncated": True, "unreadable_records": 0}
        return read(session_id, **options)

    monkeypatch.setattr(steps, "read", scan_stopped_before_delivery)
    unread, = _process_checks(stores, "later", "stub_call").values()
    assert unread["status"] == "unknown"
    assert unread["evidence"]["reason"] == "session_history_incomplete"


@pytest.mark.asyncio
async def test_run_summary_judges_repeats_and_retries_from_recorded_outcomes(stores, monkeypatch):
    steps, models = stores
    tools = [{"name": name} for name in ("read_file", "query_data", "export", "run_report", "plot_chart")]

    async def iteration(number, *calls):
        async with context.capture_context_step("session", "run", "query", number) as step:
            step.record("assembly", tools=tools)
            for call in calls:
                if call[0] == "compact":
                    step.record("compaction_finished", history_tokens_estimate=10)
                    continue
                _tool_call(step, *call)
            return step

    await iteration(1, ("read", "read_file", "same", True), ("query", "query_data", "wrong", False),
                    ("export", "export", "same", False))
    await iteration(2, ("read-again", "read_file", "same", True), ("query-fixed", "query_data", "fixed", True),
                    ("export-retry", "export", "same", True))
    await iteration(3, ("compact",), ("read-after-compact", "read_file", "same", True),
                    ("report", "run_report", "report", False))
    await iteration(4, ("report-retry", "run_report", "report", False), ("chart", "plot_chart", "chart", False))
    await iteration(5, ("chart-fixed", "plot_chart", "chart-fixed", False), ("lonely", "export", "other", False))

    result = assess_context_run("session", "run", steps=steps, models=models)
    repeats = {call_id: row["status"] for call_id, row in _process_checks(stores, "run", "tool_call_repeat").items()}
    # Identical inputs do not establish whether another call was necessary, regardless of outcome.
    assert repeats == {
        "read-again": "unknown",
        "export-retry": "unknown",
        "read-after-compact": "unknown",
        "report-retry": "unknown",
    }
    recovery = _process_checks(stores, "run", "tool_failure_recovery")
    assert set(recovery) == {"query", "export", "report", "chart", "report-retry", "chart-fixed", "lonely"}
    assert recovery["export"]["status"] == "pass"
    assert recovery["export"]["evidence"]["reason"] == "identical_retry_succeeded"
    assert recovery["export"]["evidence"]["retry"]["tool_call_id"] == "export-retry"
    assert recovery["report"]["status"] == "unknown"
    # The source iteration contains a history reset, so this retry's evidence is incomplete.
    assert recovery["report"]["evidence"]["reason"] == "retry_evidence_incomplete"
    assert recovery["report"]["evidence"]["retry"]["tool_call_id"] == "report-retry"
    # Changed inputs and unmatched failures leave the relationship to later calls unresolved.
    for call_id in ("query", "chart", "report-retry", "chart-fixed", "lonely"):
        assert recovery[call_id]["status"] == "unknown"
        assert recovery[call_id]["evidence"]["reason"] == "retry_relationship_unknown"
        assert "retry" not in recovery[call_id]["evidence"]
    assert result["checks_by_name"]["tool_call_repeat"] == {"pass": 0, "fail": 0, "unknown": 4}
    assert result["checks_by_name"]["tool_failure_recovery"] == {"pass": 1, "fail": 0, "unknown": 6}
    assert result["process"]["tool_calls"] == 12
    assert result["process"]["failed_tool_calls"] == 7
    assert result["process"]["repeated_tool_calls"] == 4

    monkeypatch.setattr(assessment, "_MAX_FINDING_EXAMPLES", 2)
    examples = assess_context_run("session", "run", steps=steps, models=models)
    assert examples["finding_examples"] == result["finding_examples"][:2]
    assert examples["finding_examples_truncated"] is True
    assert result["finding_examples_truncated"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("first_outcomes,next_outcomes", [
    ([False, True], []),
    ([False], [True, True]),
    ([False, False], [True, True]),
])
async def test_parallel_identical_calls_leave_repeat_necessity_and_recovery_unknown(
    stores, first_outcomes, next_outcomes,
):
    steps, models = stores
    for number, outcomes in enumerate((first_outcomes, next_outcomes), start=1):
        if not outcomes:
            continue
        async with context.capture_context_step("session", "run", "query", number) as step:
            step.record("assembly", tools=[{"name": "query_data"}])
            for index, success in enumerate(outcomes):
                _tool_call(step, f"call-{number}-{index}", "query_data", "same", success)

    result = assess_context_run("session", "run", steps=steps, models=models)
    repeats = _process_checks(stores, "run", "tool_call_repeat")
    recovery = _process_checks(stores, "run", "tool_failure_recovery")
    assert len(repeats) == len(first_outcomes) + len(next_outcomes) - 1
    assert {row["status"] for row in repeats.values()} == {"unknown"}
    assert len(recovery) == first_outcomes.count(False)
    for finding in recovery.values():
        assert finding["status"] == "unknown"
        assert finding["evidence"]["reason"] == "retry_relationship_unknown"
        assert "retry" not in finding["evidence"]
    assert result["checks"]["fail"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("next_success", [True, False])
async def test_same_tool_with_unrelated_changed_input_has_unknown_recovery(stores, next_success):
    steps, _ = stores
    async with context.capture_context_step("session", "run", "query", 1) as first:
        _tool_call(first, "failed", "query_data", context.content_digest({"station": "A"}), False)
    async with context.capture_context_step("session", "run", "query", 2) as following:
        _tool_call(following, "other-query", "query_data", context.content_digest({"station": "B"}), next_success)

    assert _process_checks(stores, "run", "tool_call_repeat") == {}
    recovery = _process_checks(stores, "run", "tool_failure_recovery")
    assert recovery["failed"]["status"] == "unknown"
    assert recovery["failed"]["evidence"]["reason"] == "retry_relationship_unknown"
    assert "retry" not in recovery["failed"]["evidence"]


@pytest.mark.asyncio
async def test_failed_identical_retry_has_unknown_recovery(stores):
    steps, _ = stores
    async with context.capture_context_step("session", "run", "query", 1) as first:
        _tool_call(first, "failed", "query_data", "same", False)
    async with context.capture_context_step("session", "run", "query", 2) as following:
        _tool_call(following, "failed-again", "query_data", "same", False)

    recovery = _process_checks(stores, "run", "tool_failure_recovery")
    assert recovery["failed"]["status"] == "unknown"
    assert recovery["failed"]["evidence"]["reason"] == "identical_retry_failed"
    assert recovery["failed"]["evidence"]["retry"] == {
        "step_id": following.step_id, "tool_call_id": "failed-again",
    }
    assert recovery["failed-again"]["status"] == "unknown"
    assert recovery["failed-again"]["evidence"]["reason"] == "retry_relationship_unknown"
    repeat, = _process_checks(stores, "run", "tool_call_repeat").values()
    assert repeat["status"] == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize("next_iteration,reset_event,dropped_step", [
    (3, None, None),
    (1, None, None),
    (0, None, None),
    (2, "compaction_finished", None),
    (2, "steering_applied", None),
    (2, "runtime_event_unavailable", None),
    (2, None, "first"),
    (2, None, "following"),
])
async def test_identical_success_after_incomplete_retry_evidence_stays_unknown(
    stores, next_iteration, reset_event, dropped_step,
):
    steps, _ = stores
    async with context.capture_context_step("session", "run", "query", 1) as first:
        _tool_call(first, "failed", "query_data", "same", False)
        if dropped_step == "first":
            first.dropped_events = 1
    async with context.capture_context_step("session", "run", "query", next_iteration) as following:
        if reset_event:
            following.record(reset_event)
        _tool_call(following, "candidate", "query_data", "same", True)
        if dropped_step == "following":
            following.dropped_events = 1

    repeat, = _process_checks(stores, "run", "tool_call_repeat").values()
    assert repeat["status"] == "unknown"
    recovered, = _process_checks(stores, "run", "tool_failure_recovery").values()
    assert recovered["status"] == "unknown"
    assert recovered["evidence"]["reason"] == "retry_evidence_incomplete"
    assert recovered["evidence"]["retry"] == {
        "step_id": following.step_id, "tool_call_id": "candidate",
    }

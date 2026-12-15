"""DAG node lineage and result-state diagnosis from existing artifacts."""
import json

import pytest

from app.agent.evaluation.context_assessment import assess_context_run
from app.services.context_trajectory import ContextTrajectoryStore
from app.services.model_trajectory import ModelTrajectoryStore

ROOT_SESSION = "root-session"
ROOT_RUN = "root-run"


def _request_id(number):
    return f"{number:020d}-{'0' * 31}1"


def _write_model(store, session_id, run_id, number, *, parent_session=None,
                 parent_run=None, parent_call=None, response_blocks=None):
    store.write({
        "session_id": session_id,
        "root_session_id": ROOT_SESSION,
        "root_run_id": ROOT_RUN,
        "run_id": run_id,
        "source": "subagent" if session_id != ROOT_SESSION else "main",
        "request_id": _request_id(number),
        "started_at": "2026-12-10T00:00:00+00:00",
        "status": "completed",
        "provider": "fixture", "model": "fixture", "token_usage_mode": "chat_completions",
        "request": {"messages": [], "tools": []},
        "response": {"content": response_blocks or [], "usage": {"input_tokens": 10, "output_tokens": 1}},
        "duration_ms": 10.0,
        **({"parent_session_id": parent_session} if parent_session else {}),
        **({"parent_run_id": parent_run} if parent_run else {}),
        **({"parent_tool_call_id": parent_call} if parent_call else {}),
    })


def _write_step(store, events):
    store.write({
        "schema_version": 1, "session_id": ROOT_SESSION, "run_id": ROOT_RUN,
        "step_id": f"{1:0>20}-{'0' * 31}1", "mode": "expert", "phase": "iteration", "iteration": 1,
        "started_at": "2026-12-10T00:00:00+00:00", "finished_at": "2026-12-10T00:00:01+00:00",
        "status": "completed", "duration_ms": 1000.0, "events": events, "dropped_events": 0,
    })


def _workflow_record(node_runs=None, node_sessions=None, node_results=None):
    return {
        "workflow_id": "wf-1",
        "status": "succeeded",
        "parent_run": {"session_id": ROOT_SESSION, "run_id": ROOT_RUN, "tool_call_id": "wf-call"},
        "definition": {"nodes": [
            {"task_id": "node-a", "target_mode": "expert_analysis"},
            {"task_id": "node-b", "target_mode": "expert_analysis"},
            {"task_id": "node-c", "target_mode": "expert_analysis"},
        ]},
        "node_results": node_results if node_results is not None else {
            "node-a": {"status": "success", "success": True,
                       "result": json.dumps({"status": "success", "station": "A"})},
            "node-b": {"status": "success", "success": True,
                       "result": json.dumps({"status": "failed", "error": "placeholder"})},
            "node-c": {"status": "success", "success": True, "result": "自然语言结论，没有状态字段"},
        },
        "node_errors": {},
        "node_lineage": {
            "node-a": {"artifact_source_sessions": ["child-a"]},
            "node-b": {"artifact_source_sessions": ["child-b"]},
            "node-c": {"artifact_source_sessions": ["child-c"]},
        },
        "node_statuses": {"node-a": "succeeded", "node-b": "succeeded", "node-c": "succeeded"},
        "node_sessions": node_sessions or {},
        "node_runs": node_runs or {},
    }


def _seed_counts(store, start=1):
    number = start
    number = _seed_run(store, "child-a", "child-run-a", 4, number)
    number = _seed_run(store, "child-b", "child-run-b", 3, number)
    number = _seed_run(store, "child-c", "child-run-c", 4, number)
    number = _seed_run(store, "child-other", "child-run-other", 35, number)
    return number


def _seed_run(store, session_id, run_id, count, number, *, parent_session=ROOT_SESSION,
              parent_run=ROOT_RUN, parent_call="wf-call", with_parent=True):
    for _ in range(count):
        _write_model(
            store, session_id, run_id, number,
            parent_session=parent_session if with_parent else None,
            parent_run=parent_run if with_parent else None,
            parent_call=parent_call if with_parent else None,
        )
        number += 1
    return number


@pytest.mark.asyncio
async def test_dag_nodes_resolve_unique_child_runs_and_exclude_other_calls(tmp_path):
    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    _write_step(steps, [
        {"type": "tool_use", "sequence": 1, "tool_call_id": "wf-call", "tool": "run_agent_workflow"},
    ])
    _write_model(models, ROOT_SESSION, ROOT_RUN, 0)
    _seed_counts(models)

    summary = assess_context_run(
        ROOT_SESSION, ROOT_RUN, steps=steps, models=models,
        workflow_records=[_workflow_record()],
    )
    workflow = summary["workflows"][0]
    nodes = {node["task_id"]: node for node in workflow["nodes"]}
    assert workflow["association"]["status"] == "linked"
    assert workflow["association"]["parent_tool"] == "run_agent_workflow"
    assert [nodes[key]["model_calls"] for key in ("node-a", "node-b", "node-c")] == [4, 3, 4]
    assert workflow["model_calls"] == {"attributable": 11, "unresolved": 0, "out_of_scope": 35}
    assert all(node["association"]["status"] == "session_only" for node in nodes.values())
    assert all(node["association"]["reason"] == "node_run_not_recorded" for node in nodes.values())
    assert nodes["node-a"]["execution_status"] == "succeeded"
    assert nodes["node-a"]["result_status"] == "success"
    assert nodes["node-b"]["execution_status"] == "succeeded"
    assert nodes["node-b"]["result_status"] == "failed"
    assert nodes["node-c"]["result_status"] is None
    # Child runs keep the node/workflow annotation, and the 35 other calls stay out of the DAG.
    annotated = {row["run_id"]: row for row in summary["child_runs"]}
    assert annotated["child-run-a"]["workflow"]["task_id"] == "node-a"
    assert "child-run-other" not in {row["run_id"] for row in summary["child_runs"]
                                     if row.get("workflow")}
    assert summary["coverage"]["workflow_artifacts_skipped_other_run"] == 0


@pytest.mark.asyncio
async def test_node_runs_keep_retry_attempts_without_double_counting(tmp_path):
    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    _write_step(steps, [{"type": "tool_use", "sequence": 1, "tool_call_id": "wf-call",
                         "tool": "run_agent_workflow"}])
    _write_model(models, ROOT_SESSION, ROOT_RUN, 0)
    number = _seed_run(models, "child-a", "run-1", 4, 1)
    _seed_run(models, "child-a", "run-2", 3, number)
    record = _workflow_record(node_runs={
        "node-a": [
            {"session_id": "child-a", "run_id": "run-1", "attempt": 1},
            {"session_id": "child-a", "run_id": "run-2", "attempt": 2},
            {"session_id": "child-a", "run_id": "run-2", "attempt": 2},
        ],
    }, node_results={"node-a": {"status": "success", "success": True,
                                "result": json.dumps({"status": "success"})}})

    summary = assess_context_run(ROOT_SESSION, ROOT_RUN, steps=steps, models=models,
                                 workflow_records=[record])
    node = summary["workflows"][0]["nodes"][0]
    assert node["association"]["status"] == "linked"
    assert node["attempts"] == [1, 2]
    assert node["model_calls"] == 7
    assert [(row["run_id"], row["model_calls"]) for row in node["child_runs"]] == [
        ("run-1", 4), ("run-2", 3),
    ]


@pytest.mark.asyncio
async def test_no_model_node_keeps_execution_evidence_and_unattributed_runs_are_reported(tmp_path):
    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    _write_step(steps, [{"type": "tool_use", "sequence": 1, "tool_call_id": "wf-call",
                         "tool": "run_agent_workflow"}])
    _write_model(models, ROOT_SESSION, ROOT_RUN, 0)
    number = _seed_run(models, "child-a", "run-1", 2, 1)
    _seed_run(models, "child-a", "run-2", 3, number)
    record = _workflow_record(node_runs={
        "node-a": [{"session_id": "child-empty", "run_id": "empty-run", "attempt": 1}],
        "node-b": [{"session_id": "child-a", "run_id": "run-1", "attempt": 1}],
        "node-c": [{"session_id": "child-a", "run_id": "run-2", "attempt": 1}],
    }, node_results={"node-a": {"status": "success", "success": True}})

    summary = assess_context_run(ROOT_SESSION, ROOT_RUN, steps=steps, models=models,
                                 workflow_records=[record])
    nodes = {node["task_id"]: node for node in summary["workflows"][0]["nodes"]}
    assert nodes["node-a"]["execution_status"] == "succeeded"
    assert nodes["node-a"]["model_calls"] == 0
    assert nodes["node-a"]["child_runs"][0]["model_records_observed"] is False
    assert nodes["node-b"]["model_calls"] == 2
    assert nodes["node-c"]["model_calls"] == 3
    assert summary["workflows"][0]["model_calls"]["out_of_scope"] == 0


@pytest.mark.asyncio
async def test_conflicting_node_mapping_and_parent_ids_stay_visible(tmp_path):
    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    _write_step(steps, [{"type": "tool_use", "sequence": 1, "tool_call_id": "wf-call",
                         "tool": "run_agent_workflow"}])
    _write_model(models, ROOT_SESSION, ROOT_RUN, 0)
    _seed_run(models, "child-a", "run-1", 2, 1)
    record = _workflow_record(node_runs={
        "node-a": [
            {"session_id": "child-a", "run_id": "run-1", "attempt": 1},
            {"session_id": "child-b", "run_id": "run-2", "attempt": 1},
        ],
    }, node_results={"node-a": {"status": "success", "success": True}})

    summary = assess_context_run(ROOT_SESSION, ROOT_RUN, steps=steps, models=models,
                                 workflow_records=[record])
    node = summary["workflows"][0]["nodes"][0]
    assert node["association"] == {"status": "conflict", "reason": "node_attempt_sessions_conflict"}
    assert node["model_calls"] is None
    assert summary["workflows"][0]["model_calls"]["unresolved"] == 2


@pytest.mark.asyncio
async def test_retry_attempt_in_a_new_session_keeps_both_attributions(tmp_path):
    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    _write_step(steps, [{"type": "tool_use", "sequence": 1, "tool_call_id": "wf-call",
                         "tool": "run_agent_workflow"}])
    _write_model(models, ROOT_SESSION, ROOT_RUN, 0)
    number = _seed_run(models, "child-first", "run-1", 4, 1)
    _seed_run(models, "child-retry", "run-2", 1, number)
    record = _workflow_record(node_runs={"node-a": [
        {"session_id": "child-first", "run_id": "run-1", "attempt": 1},
        {"session_id": "child-retry", "run_id": "run-2", "attempt": 2},
    ]}, node_results={"node-a": {"status": "success", "success": True,
                                 "result": json.dumps({"status": "success"})}})
    record["node_lineage"] = {"node-a": {"artifact_source_sessions": ["child-first"]}}

    summary = assess_context_run(ROOT_SESSION, ROOT_RUN, steps=steps, models=models,
                                 workflow_records=[record])
    node = summary["workflows"][0]["nodes"][0]
    assert node["association"] == {"status": "linked", "reason": None}
    assert node["attempts"] == [1, 2]
    assert node["model_calls"] == 5
    assert [(row["session_id"], row["model_calls"]) for row in node["child_runs"]] == [
        ("child-first", 4), ("child-retry", 1),
    ]
    assert summary["workflows"][0]["model_calls"] == {
        "attributable": 5, "unresolved": 0, "out_of_scope": 0,
    }


@pytest.mark.asyncio
async def test_result_status_rejects_damaged_and_oversized_payloads(tmp_path):
    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    _write_step(steps, [{"type": "tool_use", "sequence": 1, "tool_call_id": "wf-call",
                         "tool": "run_agent_workflow"}])
    _write_model(models, ROOT_SESSION, ROOT_RUN, 0)
    record = _workflow_record(node_results={
        "node-a": {"status": "success", "success": True,
                   "result": '{"status": "failed", "error": "truncated'},
        "node-b": {"status": "success", "success": True,
                   "result": json.dumps({"status": "failed", "pad": "x" * 70_000})},
        "node-c": {"status": "success", "success": True, "result": "没有结构化状态"},
    })

    summary = assess_context_run(ROOT_SESSION, ROOT_RUN, steps=steps, models=models,
                                 workflow_records=[record])
    nodes = {node["task_id"]: node for node in summary["workflows"][0]["nodes"]}
    assert [nodes[key]["result_status"] for key in ("node-a", "node-b", "node-c")] == [None, None, None]
    assert all(node["execution_status"] == "succeeded" for node in nodes.values())


@pytest.mark.asyncio
async def test_workflow_for_another_run_is_not_attached(tmp_path):
    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    _write_step(steps, [{"type": "tool_use", "sequence": 1, "tool_call_id": "wf-call",
                         "tool": "run_agent_workflow"}])
    _write_model(models, ROOT_SESSION, ROOT_RUN, 0)
    other = _workflow_record()
    other["workflow_id"] = "wf-other"
    other["parent_run"] = {"session_id": ROOT_SESSION, "run_id": "another-run",
                           "tool_call_id": "other-call"}

    summary = assess_context_run(ROOT_SESSION, ROOT_RUN, steps=steps, models=models,
                                 workflow_records=[other])
    assert summary["workflows"] == []
    assert summary["coverage"]["workflow_artifacts_skipped_other_run"] == 1


@pytest.mark.asyncio
async def test_missing_parent_ids_are_session_only_and_never_guess_a_call(tmp_path):
    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    _write_step(steps, [{"type": "tool_use", "sequence": 1, "tool_call_id": "wf-call",
                         "tool": "run_agent_workflow"}])
    # The root response names the child session from two different delegations.
    _write_model(models, ROOT_SESSION, ROOT_RUN, 0, response_blocks=[
        {"type": "tool_use", "id": "delegation-1", "name": "call_sub_agent",
         "input": {"target_mode": "office", "session_id": "legacy-child"}},
        {"type": "tool_use", "id": "delegation-2", "name": "call_sub_agent",
         "input": {"target_mode": "office", "session_id": "legacy-child"}},
    ])
    # Historical record: no parent_run_id / parent_tool_call_id at all.
    for number in range(1, 4):
        _write_model(models, "legacy-child", "legacy-run", number)

    summary = assess_context_run(ROOT_SESSION, ROOT_RUN, steps=steps, models=models)
    row = summary["child_runs"][0]
    assert row["parent_run_id"] is None and row["parent_tool_call_id"] is None
    assert row["association"]["status"] == "session_only"
    assert row["association"]["reason"] == "multiple_delegations_share_session"
    assert row["association"]["delegation_tool_call_ids"] == ["delegation-1", "delegation-2"]
    assert "parent_tool_call_id" not in row["association"]


def test_coordinator_node_run_refs_survive_snapshot_and_dedup():
    from app.agent.workflow.coordinator import WorkflowCoordinator

    definition = {
        "workflow_id": "wf-snapshot",
        "nodes": [{"task_id": "node-a", "target_mode": "expert_analysis", "goal": "分析"}],
    }
    coordinator = WorkflowCoordinator(definition, executor=lambda *args: {})
    coordinator._record_node_runs("node-a", 1, {"child_run_refs": [
        {"session_id": "child-a", "run_id": "run-1"},
    ]})
    coordinator._record_node_runs("node-a", 2, {"child_run_refs": [
        {"session_id": "child-a", "run_id": "run-1"},
        {"session_id": "child-a", "run_id": "run-2"},
    ]})
    assert coordinator.node_runs["node-a"] == [
        {"session_id": "child-a", "run_id": "run-1", "attempt": 1},
        {"session_id": "child-a", "run_id": "run-2", "attempt": 2},
    ]

    restored = WorkflowCoordinator(
        definition, executor=lambda *args: {}, snapshot=coordinator.snapshot(),
    )
    assert restored.node_runs == coordinator.node_runs
    restored._record_node_runs("node-a", 2, {"child_run_refs": [
        {"session_id": "child-a", "run_id": "run-2"},
    ]})
    assert len(restored.node_runs["node-a"]) == 2


@pytest.mark.asyncio
async def test_duplicate_request_mirrors_are_counted_once(tmp_path):
    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    _write_step(steps, [])
    _write_model(models, ROOT_SESSION, ROOT_RUN, 0)
    _write_model(models, "child-a", "ran-a", 1, parent_session=ROOT_SESSION,
                 parent_run=ROOT_RUN, parent_call="delegation-a")
    recorded = models.read(ROOT_SESSION, limit=10)["records"]
    child = next(record for record in recorded if record["session_id"] == "child-a")

    class DuplicateModels:
        def iter_session_records(self, _session_id):
            return iter([*recorded, child])  # child mirror appears twice

    summary = assess_context_run(ROOT_SESSION, ROOT_RUN, steps=steps, models=DuplicateModels())
    assert summary["coverage"]["child_model_calls"] == 1
    assert summary["child_runs"][0]["model_calls"] == 1
    assert summary["models"]["logical_calls"] == 2


@pytest.mark.asyncio
async def test_unreadable_workflow_artifact_marks_scan_incomplete(tmp_path, monkeypatch):
    import app.agent.evaluation.context_assessment as assessment

    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    _write_step(steps, [])
    _write_model(models, ROOT_SESSION, ROOT_RUN, 0)
    monkeypatch.setattr(assessment, "get_sessions_dir", lambda: tmp_path / "sessions")
    data_dir = tmp_path / "sessions" / f"agent_session_{ROOT_SESSION}" / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "workflow_bad_node_results.json").write_text("{not json", encoding="utf-8")

    summary = assess_context_run(ROOT_SESSION, ROOT_RUN, steps=steps, models=models)
    assert summary["coverage"]["workflow_files_observed"] == 1
    assert summary["coverage"]["workflow_files_unreadable"] == 1
    assert summary["workflow_scan"]["unreadable_files"] == 1
    assert summary["status"] == "partial"


def _workflow_claiming(workflow_id, call_id, task_id, node_runs, node_lineage=None):
    record = _workflow_record(node_runs=node_runs, node_results={
        task_id: {"status": "success", "success": True,
                  "result": json.dumps({"status": "success"})},
    })
    record["workflow_id"] = workflow_id
    record["parent_run"] = {"session_id": ROOT_SESSION, "run_id": ROOT_RUN,
                            "tool_call_id": call_id}
    record["definition"] = {"nodes": [{"task_id": task_id, "target_mode": "expert_analysis"}]}
    record["node_lineage"] = node_lineage or {}
    return record


@pytest.mark.asyncio
async def test_shared_child_run_between_workflows_is_attributed_once(tmp_path):
    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    _write_step(steps, [
        {"type": "tool_use", "sequence": 1, "tool_call_id": "wf-a-call", "tool": "run_agent_workflow"},
        {"type": "tool_use", "sequence": 2, "tool_call_id": "wf-b-call", "tool": "run_agent_workflow"},
    ])
    _write_model(models, ROOT_SESSION, ROOT_RUN, 0)
    _seed_run(models, "child-shared", "run-shared", 6, 1, parent_call="wf-a-call")
    workflow_a = _workflow_claiming("wf-a", "wf-a-call", "node-a", {
        "node-a": [{"session_id": "child-shared", "run_id": "run-shared", "attempt": 1}],
    })
    # Contradictory bookkeeping: the second DAG recorded the same run for its own node.
    workflow_b = _workflow_claiming("wf-b", "wf-b-call", "node-b", {
        "node-b": [{"session_id": "child-shared", "run_id": "run-shared", "attempt": 1}],
    })

    def diagnose(order):
        return assess_context_run(ROOT_SESSION, ROOT_RUN, steps=steps, models=models,
                                  workflow_records=order)

    first = diagnose([workflow_a, workflow_b])
    by_id = {workflow["workflow_id"]: workflow for workflow in first["workflows"]}
    child_row = next(row for row in first["child_runs"] if row["run_id"] == "run-shared")
    assert by_id["wf-a"]["nodes"][0]["association"] == {"status": "linked", "reason": None}
    assert by_id["wf-a"]["nodes"][0]["model_calls"] == 6
    assert by_id["wf-a"]["model_calls"] == {"attributable": 6, "unresolved": 0, "out_of_scope": 0}
    assert by_id["wf-b"]["nodes"][0]["association"] == {
        "status": "conflict", "reason": "parent_call_evidence_conflict"}
    assert by_id["wf-b"]["nodes"][0]["model_calls"] is None
    assert by_id["wf-b"]["model_calls"] == {"attributable": 0, "unresolved": 0, "out_of_scope": 6}
    # The shared run is attributed exactly once across both DAGs.
    assert sum(wf["model_calls"]["attributable"] for wf in by_id.values()) == 6
    assert first["coverage"]["child_model_calls"] == 6
    assert child_row["workflow"]["workflow_id"] == "wf-a"
    assert child_row["workflow"]["association"] == {"status": "linked", "reason": None}

    second = diagnose([workflow_b, workflow_a])
    assert sorted(second["workflows"], key=lambda wf: wf["workflow_id"]) == \
        sorted(first["workflows"], key=lambda wf: wf["workflow_id"])
    assert second["child_runs"] == first["child_runs"]
    assert {wf["workflow_id"]: wf["model_calls"] for wf in second["workflows"]} == \
        {wf["workflow_id"]: wf["model_calls"] for wf in first["workflows"]}


@pytest.mark.asyncio
async def test_session_only_workflow_claim_yields_to_matching_parent_evidence(tmp_path):
    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    _write_step(steps, [{"type": "tool_use", "sequence": 1, "tool_call_id": "wf-a-call",
                         "tool": "run_agent_workflow"}])
    _write_model(models, ROOT_SESSION, ROOT_RUN, 0)
    _seed_run(models, "child-shared", "run-shared", 3, 1, parent_call="wf-a-call")
    workflow_a = _workflow_claiming("wf-a", "wf-a-call", "node-a", {
        "node-a": [{"session_id": "child-shared", "run_id": "run-shared", "attempt": 1}],
    })
    # Legacy artifact: only the session lineage names the shared child session.
    workflow_b = _workflow_claiming("wf-b", "wf-b-call", "node-b", {}, node_lineage={
        "node-b": {"artifact_source_sessions": ["child-shared"]},
    })
    workflow_b["parent_run"] = {}

    summary = assess_context_run(ROOT_SESSION, ROOT_RUN, steps=steps, models=models,
                                 workflow_records=[workflow_a, workflow_b])
    by_id = {workflow["workflow_id"]: workflow for workflow in summary["workflows"]}
    assert by_id["wf-a"]["model_calls"]["attributable"] == 3
    assert by_id["wf-b"]["nodes"][0]["association"] == {
        "status": "conflict", "reason": "run_claimed_by_another_workflow"}
    assert by_id["wf-b"]["model_calls"]["attributable"] == 0
    assert sum(wf["model_calls"]["attributable"] for wf in by_id.values()) == 3


@pytest.mark.asyncio
async def test_child_evidence_for_another_call_excludes_loaded_workflow(tmp_path):
    """复核必选场景：子运行明确属于调用 A，仅加载工作流 B 时也不得计入。"""
    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    _write_step(steps, [
        {"type": "tool_use", "sequence": 1, "tool_call_id": "wf-a-call", "tool": "run_agent_workflow"},
        {"type": "tool_use", "sequence": 2, "tool_call_id": "wf-b-call", "tool": "run_agent_workflow"},
    ])
    _write_model(models, ROOT_SESSION, ROOT_RUN, 0)
    # 4 次模型调用，父证据明确指向调用 A。
    _seed_run(models, "child-of-a", "run-of-a", 4, 1, parent_call="wf-a-call")
    workflow_b = _workflow_claiming("wf-b", "wf-b-call", "node-b", {
        "node-b": [{"session_id": "child-of-a", "run_id": "run-of-a", "attempt": 1}],
    })

    only_b = assess_context_run(ROOT_SESSION, ROOT_RUN, steps=steps, models=models,
                                workflow_records=[workflow_b])
    node_b = only_b["workflows"][0]["nodes"][0]
    assert node_b["association"] == {"status": "conflict", "reason": "parent_call_evidence_conflict"}
    assert node_b["model_calls"] is None
    # 4 次调用不被错误计入：归属 0，也不算无法归属（证据说明它属于别的工作流）。
    assert only_b["workflows"][0]["model_calls"] == {
        "attributable": 0, "unresolved": 0, "out_of_scope": 4}
    child_row = next(row for row in only_b["child_runs"] if row["run_id"] == "run-of-a")
    assert "workflow" not in child_row  # 无归属即无工作流标注
    assert child_row["association"]["parent_tool"] == "run_agent_workflow"

    # 对照：A 的工件同时在场时，4 次调用归属 A，B 依旧为 0。
    workflow_a = _workflow_claiming("wf-a", "wf-a-call", "node-a", {
        "node-a": [{"session_id": "child-of-a", "run_id": "run-of-a", "attempt": 1}],
    })
    both = assess_context_run(ROOT_SESSION, ROOT_RUN, steps=steps, models=models,
                              workflow_records=[workflow_b, workflow_a])
    by_id = {workflow["workflow_id"]: workflow for workflow in both["workflows"]}
    assert by_id["wf-a"]["model_calls"]["attributable"] == 4
    assert by_id["wf-b"]["model_calls"]["attributable"] == 0


@pytest.mark.asyncio
async def test_unresolvable_cross_workflow_claims_are_conflicts(tmp_path):
    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    _write_step(steps, [
        {"type": "tool_use", "sequence": 1, "tool_call_id": "wf-a-call", "tool": "run_agent_workflow"},
        {"type": "tool_use", "sequence": 2, "tool_call_id": "wf-b-call", "tool": "run_agent_workflow"},
    ])
    _write_model(models, ROOT_SESSION, ROOT_RUN, 0)
    # 旧记录没有父证据：两个 DAG 的逐次引用等强且矛盾，无法裁决。
    _seed_run(models, "child-shared", "run-shared", 6, 1, with_parent=False)
    workflow_a = _workflow_claiming("wf-a", "wf-a-call", "node-a", {
        "node-a": [{"session_id": "child-shared", "run_id": "run-shared", "attempt": 1}],
    })
    workflow_b = _workflow_claiming("wf-b", "wf-b-call", "node-b", {
        "node-b": [{"session_id": "child-shared", "run_id": "run-shared", "attempt": 1}],
    })

    summary = assess_context_run(ROOT_SESSION, ROOT_RUN, steps=steps, models=models,
                                 workflow_records=[workflow_b, workflow_a])
    by_id = {workflow["workflow_id"]: workflow for workflow in summary["workflows"]}
    for workflow_id in ("wf-a", "wf-b"):
        workflow = by_id[workflow_id]
        assert workflow["nodes"][0]["association"] == {
            "status": "conflict", "reason": "run_claimed_by_multiple_workflows"}
        assert workflow["nodes"][0]["model_calls"] is None
        assert workflow["model_calls"] == {"attributable": 0, "unresolved": 6, "out_of_scope": 0}
    assert sum(wf["model_calls"]["attributable"] for wf in by_id.values()) == 0
    child_row = next(row for row in summary["child_runs"] if row["run_id"] == "run-shared")
    assert child_row["workflow"]["association"] == {
        "status": "conflict", "reason": "run_claimed_by_multiple_workflows"}
    assert child_row["workflow"]["workflow_id"] == "wf-a"  # deterministic tie-break

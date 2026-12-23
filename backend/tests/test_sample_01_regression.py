"""Synthetic reconstructions of the field samples' aggregate counts.

The field samples are desensitized and do not ship the original stores; these
tests rebuild only the counts the audit document needs to keep stable.
"""
import pytest

from app.agent.evaluation.context_assessment import assess_context_run
from app.services.context_trajectory import ContextTrajectoryStore
from app.services.model_trajectory import ModelTrajectoryStore

SESSION = "sample-01-session"
RUN = "sample-01-run"


def _request_id(number):
    return f"{number:020d}-{'0' * 31}1"


@pytest.mark.asyncio
async def test_sample_01_counts_requests_tools_and_steps(tmp_path):
    models = ModelTrajectoryStore(tmp_path / "models")
    steps = ContextTrajectoryStore(tmp_path / "steps")
    tool_number = 0
    for iteration in range(1, 14):
        step = {
            "schema_version": 1, "session_id": SESSION, "run_id": RUN,
            "step_id": f"{iteration:0>20}-{'0' * 31}1", "mode": "assistant",
            "phase": "iteration", "iteration": iteration,
            "started_at": "2026-12-10T00:00:00+00:00", "finished_at": "2026-12-10T00:00:01+00:00",
            "status": "completed", "duration_ms": 1000.0, "events": [], "dropped_events": 0,
        }
        request_id = _request_id(iteration)
        step["events"].append({"type": "model_call", "sequence": 1, "request_id": request_id})
        models.write({
            "session_id": SESSION, "root_session_id": SESSION, "run_id": RUN,
            "request_id": request_id, "context_step_id": step["step_id"], "status": "completed",
            "source": "main", "provider": "fixture", "model": "fixture",
            "token_usage_mode": "chat_completions",
            "request": {"messages": [], "tools": []},
            "response": {"content": [], "usage": {"input_tokens": 10, "output_tokens": 1}},
            "duration_ms": 10.0,
        })
        # 16 tool calls across 13 iterations: the last three iterations carry two.
        calls = 1 if iteration <= 10 else 2
        for offset in range(calls):
            tool_number += 1
            call_id = f"tool-{tool_number}"
            step["events"].append({"type": "tool_use", "sequence": len(step["events"]) + 1,
                                   "tool_call_id": call_id, "tool": "query_data"})
            step["events"].append({"type": "tool_result", "sequence": len(step["events"]) + 1,
                                   "tool_call_id": call_id, "tool": "query_data", "success": True})
        steps.write(step)
    steps.write({
        "schema_version": 1, "session_id": SESSION, "run_id": RUN,
        "step_id": f"{0:0>20}-{'0' * 31}1", "mode": "assistant", "phase": "run", "iteration": 0,
        "started_at": "2026-12-10T00:00:00+00:00", "finished_at": "2026-12-10T00:00:02+00:00",
        "status": "completed", "duration_ms": 2000.0, "dropped_events": 0,
        "events": [{"type": "delivery", "sequence": 1, "status": "completed"}],
    })

    summary = assess_context_run(SESSION, RUN, steps=steps, models=models)
    assert summary["coverage"]["session_steps"] == 14
    assert summary["event_counts"]["model_call"] == 13
    assert summary["event_counts"]["delivery"] == 1
    assert summary["tools"]["calls"] == 16
    assert summary["run"]["status"] == "completed"
    assert summary["status"] == "available"

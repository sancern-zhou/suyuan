"""Frozen trace datasets: projection, determinism and scoring equivalence."""
import copy
import hashlib
import json

import pytest

from app.agent.evaluation.context_assessment import EVALUATOR_NAME, EVALUATOR_VERSION
from app.agent.evaluation.trace_dataset import (
    build_frozen_dataset,
    case_id_for,
    dataset_digest,
    dataset_summary,
    is_frozen_dataset,
    normalize_run_refs,
    project_diagnostic,
)
from app.agent.evaluation.trace_evaluator import score_context_diagnostic

SECRET = "SECRET-USER-BODY"


def _scored_diagnostic(**overrides):
    diagnostic = {
        "session_id": "session-a", "run_id": "run-a",
        "steps_recorded": True, "reason": None,
        "summary": {
            "evaluator": {"name": EVALUATOR_NAME, "version": EVALUATOR_VERSION, "method": "code"},
            "status": "available",
            "checks": {"pass": 1, "fail": 0, "unknown": 0},
            "checks_by_name": {"context_assembly": {"pass": 1, "fail": 0, "unknown": 0}},
            "process": {
                "tool_calls": 1, "failed_tool_calls": 0, "repeated_tool_calls": 0,
                "stub_calls": 0, "stub_calls_without_recorded_delivery": 0,
            },
            "coverage": {"session_steps": 1, "dropped_step_events": 0},
            "run": {"status": "completed"},
        },
    }
    diagnostic.update(overrides)
    return diagnostic


def test_case_id_is_a_stable_tuple_digest_not_an_index():
    assert case_id_for("s", "r") == case_id_for("s", "r")
    assert case_id_for("s", "r") != case_id_for("s", "r2")  # 同一会话不同轮次可区分
    assert case_id_for("s", "r") != case_id_for("s2", "r")
    expected = hashlib.sha256(
        json.dumps(["s", "r"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    assert case_id_for("s", "r") == expected


def test_dataset_build_is_order_and_duplicate_invariant():
    entries = [
        ("session-a", "run-a", _scored_diagnostic()),
        ("session-b", "run-b", {"steps_recorded": False, "reason": "no_context_steps", "summary": None}),
    ]
    first = build_frozen_dataset("  周检冻结  ", entries)
    shuffled = build_frozen_dataset("周检冻结", [entries[1], entries[0], entries[0]])
    assert first["name"] == "周检冻结"
    assert dataset_digest(first) == dataset_digest(shuffled)
    assert [case["id"] for case in first["cases"]] == sorted(case["id"] for case in first["cases"])
    assert len(first["cases"]) == 2  # 重复引用只生成一例
    assert is_frozen_dataset(first)


def test_projection_drops_content_but_keeps_scoring_result():
    diagnostic = _scored_diagnostic()
    diagnostic["secret_extra"] = SECRET
    diagnostic["summary"]["finding_examples"] = [{"evidence": SECRET}]
    diagnostic["summary"]["model_calls"] = [{"request": {"messages": SECRET}}]
    diagnostic["summary"]["steps"] = [{"tool_result": SECRET}]

    original = score_context_diagnostic({}, diagnostic)
    projected = project_diagnostic(diagnostic)
    scored = score_context_diagnostic({}, projected)

    assert projected["summary"]["evaluator"] == {
        "name": EVALUATOR_NAME, "version": EVALUATOR_VERSION,
    }
    assert SECRET not in json.dumps(projected, ensure_ascii=False)
    assert set(projected) == {"steps_recorded", "summary"}
    assert scored.status == original.status
    assert scored.metrics == original.metrics
    assert scored.details == original.details


def test_projection_keeps_no_context_and_incomplete_scan_reasons():
    no_context = project_diagnostic(
        {"steps_recorded": False, "reason": "no_context_steps", "summary": None})
    assert no_context == {"steps_recorded": False, "reason": "no_context_steps"}
    assert score_context_diagnostic({}, no_context).status == "unsupported"

    incomplete = project_diagnostic({
        "steps_recorded": False, "reason": "context_scan_incomplete", "summary": None,
        "coverage": {"scan_truncated": True, "unreadable_records": 2},
    })
    score = score_context_diagnostic({}, incomplete)
    assert score.status == "unknown"
    assert score.details["reason"] == "context_scan_incomplete"
    assert score.details["coverage"] == {"scan_truncated": True, "unreadable_records": 2}


def test_dataset_summary_counts_statuses_and_checks():
    dataset = build_frozen_dataset("三例", [
        ("session-a", "run-a", _scored_diagnostic()),
        ("session-b", "run-b", {"steps_recorded": False, "reason": "no_context_steps", "summary": None}),
        ("session-c", "run-c", {
            "steps_recorded": False, "reason": "context_scan_incomplete", "summary": None,
            "coverage": {"scan_truncated": True, "unreadable_records": 0},
        }),
    ])
    summary = dataset_summary(dataset)
    assert summary["total"] == 3
    assert summary["counts"] == {"scored": 1, "unknown": 1, "unsupported": 1, "failed": 0}
    assert summary["scorable_ratio"] == pytest.approx(1 / 3)
    assert summary["checks_failed"] == 0
    for case in summary["cases"]:
        assert "diagnostic" not in case
        assert case["status"] in {"scored", "unknown", "unsupported"}


def test_projection_and_build_reject_invalid_inputs():
    with pytest.raises(ValueError, match="名称"):
        build_frozen_dataset("   ", [])
    with pytest.raises(ValueError, match="1–20"):
        normalize_run_refs([])
    with pytest.raises(ValueError, match="1–20"):
        normalize_run_refs([{"session_id": "s", "run_id": str(i)} for i in range(21)])
    with pytest.raises(ValueError, match="无效"):
        normalize_run_refs([{"session_id": "s" * 129, "run_id": "r"}])
    with pytest.raises(ValueError, match="摘要缺失"):
        project_diagnostic({"steps_recorded": True, "summary": None})
    with pytest.raises(ValueError, match="计数"):
        broken = _scored_diagnostic()
        broken["summary"].pop("checks")
        project_diagnostic(broken)
    with pytest.raises(ValueError, match="评分器标识"):
        broken = _scored_diagnostic()
        broken["summary"].pop("evaluator")
        project_diagnostic(broken)
    assert project_diagnostic(copy.deepcopy(_scored_diagnostic()))["steps_recorded"] is True

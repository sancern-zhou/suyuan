from app.agent.evaluation.context_assessment import EVALUATOR_NAME, EVALUATOR_VERSION
from app.agent.evaluation.contracts import CaseScore
from app.agent.evaluation.trace_evaluator import score_context_diagnostic

_CHECKS_BY_NAME = {"context_assembly": {"pass": 1, "fail": 0, "unknown": 0}}
_PROCESS = {
    "tool_calls": 12, "failed_tool_calls": 7, "repeated_tool_calls": 4,
    "stub_calls": 0, "stub_calls_without_recorded_delivery": 0,
}


def _diagnostic(**changes) -> dict:
    summary = {
        "evaluator": {"name": EVALUATOR_NAME, "version": EVALUATOR_VERSION, "method": "code"},
        "status": "available", "checks": {"pass": 4, "fail": 1, "unknown": 3},
        "checks_by_name": _CHECKS_BY_NAME, "process": _PROCESS,
        "coverage": {"session_steps": 5}, "run": {"status": "completed"},
        **changes,
    }
    return {"steps_recorded": True, "reason": None, "summary": summary}


def test_unrecorded_context_steps_are_unsupported_and_carry_no_metrics():
    missing = {"steps_recorded": False, "reason": "no_context_steps", "summary": None}

    assert score_context_diagnostic({}, missing) == CaseScore(
        status="unsupported", details={"reason": "no_context_steps"},
    )


def test_incomplete_context_scan_is_unknown_and_carries_no_metrics():
    coverage = {"session_scan_truncated": True, "unreadable_context_records_in_scan": 1}
    incomplete = {
        "steps_recorded": False, "reason": "context_scan_incomplete",
        "summary": None, "coverage": coverage,
    }

    assert score_context_diagnostic({}, incomplete) == CaseScore(
        status="unknown", details={"reason": "context_scan_incomplete", "coverage": coverage},
    )


def test_diagnostic_from_another_assessment_version_is_not_scored_as_zeros():
    older = _diagnostic(evaluator={"name": EVALUATOR_NAME, "version": "2", "method": "code"})

    score = score_context_diagnostic({}, older)

    assert score.status == "unsupported" and not score.metrics
    assert score.details == {
        "reason": "diagnostic_version_mismatch", "expected": EVALUATOR_VERSION, "recorded": "2",
    }


def test_unknown_checks_stay_out_of_the_pass_rate_and_process_counts_are_reported():
    score = score_context_diagnostic({}, _diagnostic())

    assert score.status == "scored"
    assert score.metrics == {
        "observed_check_pass_rate": 0.8, "observed_check_count": 5.0, "known_failure_count": 1.0,
        "tool_calls": 12.0, "repeated_tool_calls": 4.0, "failed_tool_calls": 7.0,
    }
    assert score.details == {
        "diagnostic_status": "available", "checks": {"pass": 4, "fail": 1, "unknown": 3},
        "checks_by_name": _CHECKS_BY_NAME, "process": _PROCESS,
        "coverage": {"session_steps": 5}, "run_status": "completed",
    }


def test_run_without_any_observed_check_is_unknown_not_a_pass():
    score = score_context_diagnostic({}, _diagnostic(checks={"pass": 0, "fail": 0, "unknown": 2}))

    assert score.status == "unknown" and not score.metrics
    assert score.details["checks"] == {"pass": 0, "fail": 0, "unknown": 2}

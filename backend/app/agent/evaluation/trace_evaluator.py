"""Deterministic scores for captured Agent context-trace diagnostics."""
from __future__ import annotations

from app.agent.evaluation.context_assessment import EVALUATOR_NAME, EVALUATOR_VERSION as DIAGNOSTIC_VERSION
from app.agent.evaluation.contracts import CaseScore

EVALUATOR_VERSION = "1"


def score_context_diagnostic(case: dict, diagnostic: dict) -> CaseScore:
    """Score only observed checks and keep incomplete coverage explicit."""
    if not diagnostic.get("steps_recorded"):
        reason = diagnostic.get("reason", "no_context_steps")
        if reason == "context_scan_incomplete":
            return CaseScore(status="unknown", details={"reason": reason, "coverage": diagnostic["coverage"]})
        return CaseScore(status="unsupported", details={"reason": reason})

    summary = diagnostic["summary"]
    recorded = summary.get("evaluator") or {}
    if (recorded.get("name"), recorded.get("version")) != (EVALUATOR_NAME, DIAGNOSTIC_VERSION):
        # The metrics read fields this diagnostic version defines; a capture made by
        # another version is not comparable and must not be scored as zeros.
        return CaseScore(status="unsupported", details={
            "reason": "diagnostic_version_mismatch", "expected": DIAGNOSTIC_VERSION, "recorded": recorded.get("version"),
        })

    checks = summary["checks"]
    passed, failed, unknown = checks["pass"], checks["fail"], checks["unknown"]
    observed = passed + failed
    details = {
        "diagnostic_status": summary["status"],
        "checks": {"pass": passed, "fail": failed, "unknown": unknown},
        "checks_by_name": summary["checks_by_name"],
        "process": summary["process"],
        "coverage": summary["coverage"],
        "run_status": summary["run"]["status"],
    }
    if observed == 0:
        return CaseScore(status="unknown", details=details)

    process = summary["process"]
    return CaseScore(
        metrics={
            "observed_check_pass_rate": passed / observed,
            "observed_check_count": float(observed),
            "known_failure_count": float(failed),
            "tool_calls": float(process["tool_calls"]),
            "repeated_tool_calls": float(process["repeated_tool_calls"]),
            "failed_tool_calls": float(process["failed_tool_calls"]),
        },
        details=details,
    )

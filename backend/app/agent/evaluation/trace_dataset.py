"""Frozen evaluation datasets built from saved trace diagnostics (phase 2B).

A frozen dataset keeps only the projection ``score_context_diagnostic`` reads,
so it can be re-scored later even after the live trajectory is gone. The dataset
is content-addressed: the same name and evidence always yield the same ID.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from .context_assessment import EVALUATOR_NAME as DIAGNOSTIC_NAME
from .context_assessment import EVALUATOR_VERSION as DIAGNOSTIC_VERSION
from .store import _canonical_json, _digest
from .trace_evaluator import score_context_diagnostic

TARGET = "agent_trace"
#: 与旧单次评分产生的单例数据集（无 purpose）区分，避免被当成批数据集读取。
PURPOSE = "frozen_trace_diagnostics"
SCHEMA_VERSION = 1
MAX_CASES = 20
MAX_NAME_LENGTH = 80
MAX_ID_LENGTH = 128
STATUSES = ("scored", "unknown", "unsupported", "failed")

#: score_context_diagnostic 在 details 里原样带出的覆盖率字段；全部为计数或布尔。
_COVERAGE_KEYS = (
    "session_steps", "session_steps_truncated", "session_scan_truncated", "model_scan_truncated",
    "unreadable_context_records_in_scan", "unreadable_model_records_in_scan",
    "dropped_step_events", "malformed_model_references", "missing_model_records",
    "unlinked_session_model_calls", "child_runs_with_model_records", "child_model_calls",
    "child_runs_linked", "child_runs_session_only", "child_runs_unknown", "child_runs_conflict",
    "workflow_files_observed", "workflow_files_read", "workflow_files_unreadable",
    "workflow_files_skipped_oversized", "workflow_files_truncated",
    "workflow_artifacts_skipped_other_run",
)
#: 评分器读取的 process 字段（其余 process 明细不落盘）。
_PROCESS_KEYS = (
    "tool_calls", "failed_tool_calls", "repeated_tool_calls",
    "stub_calls", "stub_calls_without_recorded_delivery",
)
_CHECK_STATUSES = ("pass", "fail", "unknown")


def normalize_name(name: Any) -> str:
    if not isinstance(name, str):
        raise ValueError("数据集名称必须是字符串")
    normalized = name.strip()
    if not 1 <= len(normalized) <= MAX_NAME_LENGTH:
        raise ValueError(f"数据集名称长度须为 1–{MAX_NAME_LENGTH} 个字符")
    return normalized


def normalize_run_refs(runs: Any) -> list[tuple[str, str]]:
    """Validate and de-duplicate (session_id, run_id) pairs; order is irrelevant."""
    if not isinstance(runs, list) or not 1 <= len(runs) <= MAX_CASES:
        raise ValueError(f"每次冻结须选择 1–{MAX_CASES} 条运行")
    pairs = []
    seen = set()
    for item in runs:
        if not isinstance(item, dict):
            raise ValueError("运行引用格式无效")
        session_id, run_id = item.get("session_id"), item.get("run_id")
        for value in (session_id, run_id):
            if not isinstance(value, str) or not value or len(value) > MAX_ID_LENGTH:
                raise ValueError("运行引用的会话或运行标识无效")
        key = (session_id, run_id)
        if key not in seen:
            seen.add(key)
            pairs.append(key)
    return pairs


def case_id_for(session_id: str, run_id: str) -> str:
    """Stable case ID from the canonical JSON tuple, never an index or concatenation."""
    return _digest(_canonical_json([session_id, run_id]))


def _number(value) -> int | bool | None:
    return value if type(value) in (int, bool) else None


def _counts(value, keys) -> dict[str, int] | None:
    if not isinstance(value, dict):
        return None
    projected = {}
    for key in keys:
        number = _number(value.get(key))
        if number is not None:
            projected[key] = number
    return projected


def _required_counts(value, keys) -> dict[str, int]:
    projected = _counts(value, keys) if isinstance(value, dict) else None
    if projected is None or any(key not in projected for key in keys):
        raise ValueError("诊断摘要缺少评分所需的计数")
    return projected


def project_diagnostic(diagnostic: Any) -> dict[str, Any]:
    """Keep only the fields the scorer reads; drop messages, tools, paths and details."""
    if not isinstance(diagnostic, dict):
        raise ValueError("诊断内容无效")
    steps_recorded = diagnostic.get("steps_recorded") is True
    projected: dict[str, Any] = {"steps_recorded": steps_recorded}
    reason = diagnostic.get("reason")
    if isinstance(reason, str) and reason:
        projected["reason"] = reason[:120]
    if not steps_recorded:
        coverage = _counts(diagnostic.get("coverage"), ("scan_truncated", "unreadable_records"))
        if coverage:
            projected["coverage"] = coverage
        return projected

    summary = diagnostic.get("summary")
    if not isinstance(summary, dict):
        raise ValueError("诊断摘要缺失")
    evaluator = summary.get("evaluator")
    if not isinstance(evaluator, dict) or not evaluator.get("name") or not evaluator.get("version"):
        raise ValueError("诊断缺少评分器标识")
    status = summary.get("status")
    run = summary.get("run")
    if not isinstance(status, str):
        raise ValueError("诊断缺少状态")
    if not isinstance(run, dict) or not isinstance(run.get("status"), str):
        raise ValueError("诊断缺少运行交付状态")
    projected_summary = {
        "evaluator": {"name": str(evaluator["name"])[:80], "version": str(evaluator["version"])[:40]},
        "status": status[:40],
        "checks": _required_counts(summary.get("checks"), _CHECK_STATUSES),
        "process": _required_counts(summary.get("process"), _PROCESS_KEYS[:3]),
        "run": {"status": run["status"][:40]},
    }
    if isinstance(summary.get("process"), dict):
        remaining = _counts(summary["process"], _PROCESS_KEYS[3:])
        if remaining:
            projected_summary["process"].update(remaining)
    by_name = summary.get("checks_by_name")
    if isinstance(by_name, dict):
        check_rows = {}
        for name, row in by_name.items():
            counts = _counts(row, _CHECK_STATUSES)
            if counts:
                check_rows[str(name)[:80]] = counts
        projected_summary["checks_by_name"] = check_rows
    coverage = _counts(summary.get("coverage"), _COVERAGE_KEYS)
    if coverage:
        projected_summary["coverage"] = coverage
    projected["summary"] = projected_summary
    return projected


def build_frozen_dataset(name: Any, entries) -> dict:
    """Build the deterministic dataset payload; ``entries`` are (session, run, diagnostic)."""
    normalized_name = normalize_name(name)
    cases = []
    seen = set()
    for session_id, run_id, diagnostic in entries:
        case_id = case_id_for(session_id, run_id)
        if case_id in seen:
            continue
        seen.add(case_id)
        cases.append({
            "id": case_id,
            "session_id": session_id,
            "run_id": run_id,
            "diagnostic_evaluator": {"name": DIAGNOSTIC_NAME, "version": DIAGNOSTIC_VERSION},
            "diagnostic": project_diagnostic(diagnostic),
        })
    if not cases:
        raise ValueError("至少需要一条有效案例")
    cases.sort(key=lambda case: case["id"])
    return {
        "schema_version": SCHEMA_VERSION,
        "target": TARGET,
        "purpose": PURPOSE,
        "name": normalized_name,
        "cases": cases,
    }


def dataset_digest(dataset: dict) -> str:
    return _digest(_canonical_json(dataset))


def is_frozen_dataset(dataset: Any) -> bool:
    return (
        isinstance(dataset, dict)
        and dataset.get("schema_version") == SCHEMA_VERSION
        and dataset.get("target") == TARGET
        and dataset.get("purpose") == PURPOSE
        and isinstance(dataset.get("name"), str)
        and isinstance(dataset.get("cases"), list)
    )


def _case_view(case: dict) -> dict[str, Any]:
    diagnostic = case["diagnostic"]
    score = score_context_diagnostic({}, diagnostic)
    summary = diagnostic.get("summary")
    summary = summary if isinstance(summary, dict) else {}
    checks = summary.get("checks")
    coverage = summary.get("coverage") if summary else diagnostic.get("coverage")
    return {
        "case_id": case["id"],
        "session_id": case["session_id"],
        "run_id": case["run_id"],
        "status": score.status,
        "reason": diagnostic.get("reason"),
        "checks": checks if isinstance(checks, dict) else None,
        "coverage": coverage if isinstance(coverage, dict) else None,
        "diagnostic_evaluator": case.get("diagnostic_evaluator"),
    }


def dataset_summary(dataset: dict) -> dict[str, Any]:
    """Project a stored dataset into the preview/read response (no live lookup)."""
    cases = dataset["cases"]
    views = [_case_view(case) for case in cases]
    counts = Counter(view["status"] for view in views)
    total = len(views)
    checks_failed = sum(
        (view["checks"] or {}).get("fail", 0) for view in views if view["checks"]
    )
    return {
        "name": dataset["name"],
        "schema_version": dataset["schema_version"],
        "target": dataset["target"],
        "total": total,
        "counts": {status: counts[status] for status in STATUSES},
        "scorable_ratio": counts["scored"] / total if total else None,
        "checks_failed": checks_failed,
        "cases": views,
    }

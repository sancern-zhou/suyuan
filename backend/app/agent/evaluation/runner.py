"""Execute a saved dataset against a saved snapshot and compare scored runs."""

from __future__ import annotations

import asyncio
import inspect
import math
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from statistics import mean
from typing import Any, TypeVar
from uuid import uuid4

from .contracts import CaseScore, RunManifest
from .store import EvaluationStore, _canonical_json, _digest

Executor = Callable[[dict, dict], Any]
Evaluator = Callable[[dict, Any], dict[str, float] | CaseScore | Awaitable[dict[str, float] | CaseScore]]
Progress = Callable[[int, int], Any]
_T = TypeVar("_T")

_SCORE_STATUSES = ("scored", "unknown", "unsupported", "failed")


@dataclass(frozen=True, slots=True)
class RunComparison:
    """Unweighted per-case means and candidate-minus-baseline deltas by metric.

    Means and deltas still pair only cases scored on both sides. Status counts and
    scoring coverage use the full dataset as their denominator so partially scored
    runs stay visible; ``cases`` holds one stable entry per dataset case.
    """

    baseline_run_id: str
    candidate_run_id: str
    baseline: dict[str, float]
    candidate: dict[str, float]
    deltas: dict[str, float]
    paired_count: int = 0
    total_cases: int = 0
    baseline_counts: dict[str, int] = field(default_factory=dict)
    candidate_counts: dict[str, int] = field(default_factory=dict)
    baseline_coverage: float | None = None
    candidate_coverage: float | None = None
    paired_coverage: float | None = None
    cases: list[dict[str, Any]] = field(default_factory=list)
    mean_comparison: str = "paired_means"


def _dataset_cases(dataset: dict) -> list[dict]:
    cases = dataset.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("Dataset must contain a nonempty cases list")
    seen: set[str] = set()
    for case in cases:
        case_id = case.get("id") if isinstance(case, dict) else None
        if not isinstance(case_id, str) or not case_id or case_id in seen:
            raise ValueError("Every dataset case must have a unique, nonempty string id")
        seen.add(case_id)
    return cases


def _metrics(value: Any) -> dict[str, float]:
    if not isinstance(value, dict) or not value:
        raise ValueError("Evaluator must return a nonempty dict of numeric metrics")
    metrics: dict[str, float] = {}
    for name, score in value.items():
        if not isinstance(name, str) or not name or type(score) not in (int, float):
            raise ValueError("Metrics require nonempty string names and finite numeric values")
        try:
            numeric_score = float(score)
        except OverflowError as exc:
            raise ValueError("Metric value must fit in a finite float") from exc
        if not math.isfinite(numeric_score):
            raise ValueError("Metric value must fit in a finite float")
        metrics[name] = numeric_score
    return metrics


async def _invoke(fn: Callable[..., _T | Awaitable[_T]], *args: Any) -> _T:
    if inspect.iscoroutinefunction(fn):
        return await fn(*args)
    result = await asyncio.to_thread(fn, *args)
    return await result if inspect.isawaitable(result) else result


async def run_evaluation(
    store: EvaluationStore,
    dataset_id: str,
    snapshot_id: str,
    executor: Executor,
    evaluator: Evaluator,
    *,
    manifest: RunManifest | None = None,
    on_progress: Progress | None = None,
    continue_on_case_error: bool = False,
) -> str:
    """Execute a frozen dataset and publish its outputs and scores atomically by reference.

    Manifest-backed runs have an identity per attempt. Legacy numeric-only callers
    retain their content IDs. Failed cases have explicit scores when opted in.
    """
    run_context = asdict(manifest) if manifest is not None else None
    attempt_id = uuid4().hex if run_context is not None else None
    started_at = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()
    dataset = await asyncio.to_thread(store.get, "dataset", dataset_id)
    snapshot = await asyncio.to_thread(store.get, "snapshot", snapshot_id)
    cases = _dataset_cases(dataset)
    outputs: dict[str, Any] = {}
    scores: dict[str, dict] = {}
    metric_names: set[str] | None = None
    for index, case in enumerate(cases, 1):
        case_id = case["id"]
        case_started = time.monotonic()
        try:
            inputs = await asyncio.to_thread(deepcopy, (case, snapshot))
            output = await _invoke(executor, *inputs)
            saved_output, inputs = await asyncio.to_thread(lambda: (deepcopy(output), deepcopy((case, output))))
            output_hash = await asyncio.to_thread(lambda: _digest(_canonical_json(saved_output)))
            value = await _invoke(evaluator, *inputs)
        except Exception as exc:
            if not continue_on_case_error:
                raise
            saved_output = None
            output_hash = _digest(b"null")
            value = CaseScore(status="failed", details={"error_type": type(exc).__name__})
        try:
            if isinstance(value, CaseScore):
                metrics = _metrics(value.metrics) if value.status == "scored" else {}
                extra = {"status": value.status, "details": await asyncio.to_thread(deepcopy, value.details)}
            else:
                metrics = _metrics(value)
                extra = {"status": "scored"} if run_context is not None else {}
            await asyncio.to_thread(_canonical_json, extra)
            if metrics and metric_names is not None and metrics.keys() != metric_names:
                raise ValueError("Each scored case in a run must have the same metric names")
        except (ValueError, TypeError, OverflowError) as exc:
            if not continue_on_case_error:
                raise
            metrics = {}
            extra = {"status": "failed", "details": {"error_type": type(exc).__name__}}
        if metrics:
            metric_names = set(metrics)
        outputs[case_id] = saved_output
        scores[case_id] = {
            "dataset_id": dataset_id,
            "snapshot_id": snapshot_id,
            "case_id": case_id,
            "output_hash": output_hash,
            "metrics": metrics,
            **extra,
        }
        if run_context is not None:
            scores[case_id]["schema_version"] = 2
            scores[case_id]["attempt_id"] = attempt_id
            scores[case_id]["evaluator"] = run_context["evaluator"]
            scores[case_id]["output_stage"] = run_context["output_stage"]
            scores[case_id]["duration_ms"] = round((time.monotonic() - case_started) * 1000, 2)
        if on_progress is not None:
            await _invoke(on_progress, index, len(cases))

    def publish() -> str:
        score_ids = {case_id: store.put("score", score) for case_id, score in scores.items()}
        result = {
            "dataset_id": dataset_id,
            "snapshot_id": snapshot_id,
            "score_ids": score_ids,
            "outputs": outputs,
        }
        if run_context is not None:
            result.update(schema_version=2, attempt_id=attempt_id, manifest=run_context,
                          started_at=started_at, finished_at=datetime.now(timezone.utc).isoformat(),
                          duration_ms=round((time.monotonic() - started) * 1000, 2))
        return store.put("run", result)

    return await asyncio.to_thread(publish)


def read_case_scores(store: EvaluationStore, run: dict, case_ids: set[str]) -> dict[str, dict]:
    """Read and verify score references before aggregating or pairing cases."""
    score_ids, outputs = run.get("score_ids"), run.get("outputs")
    if not isinstance(score_ids, dict) or score_ids.keys() != case_ids:
        raise ValueError("Run must have one score ID per dataset case")
    if not isinstance(outputs, dict) or outputs.keys() != case_ids:
        raise ValueError("Run must have one output per dataset case")
    verified = {}
    for case_id, score_id in score_ids.items():
        score = store.get("score", score_id)
        if (
            score.get("case_id") != case_id
            or score.get("dataset_id") != run["dataset_id"]
            or score.get("snapshot_id") != run["snapshot_id"]
            or score.get("output_hash") != _digest(_canonical_json(outputs[case_id]))
        ):
            raise ValueError("Run score does not match its case, dataset, snapshot, and output")
        manifest = run.get("manifest")
        if manifest and (score.get("evaluator") != manifest["evaluator"]
                         or score.get("output_stage") != manifest["output_stage"]
                         or (score.get("schema_version") == 2 and score.get("attempt_id") != run.get("attempt_id"))):
            raise ValueError("Run score does not match its evaluator and output stage")
        verified[case_id] = score
    return verified


def _run_means(metrics_by_case: list[dict[str, float]]) -> dict[str, float]:
    values: dict[str, list[float]] = {}
    for metrics in metrics_by_case:
        if values and metrics.keys() != values.keys():
            raise ValueError("Each case in a run must have the same metric names")
        for name, value in metrics.items():
            values.setdefault(name, []).append(value)
    return {name: mean(values[name]) for name in sorted(values)}


def _scored_metrics(scores: dict[str, dict], statuses: dict[str, str]) -> dict[str, dict[str, float]]:
    """Validate every scored record once, including cases whose counterpart is unscored.

    A ``scored`` record with empty or malformed metrics must fail the comparison
    instead of silently inflating scoring coverage outside the paired means.
    """
    return {
        case_id: _metrics(scores[case_id].get("metrics"))
        for case_id, status in statuses.items() if status == "scored"
    }


def require_comparable_runs(baseline: dict, candidate: dict) -> None:
    if baseline["dataset_id"] != candidate["dataset_id"]:
        raise ValueError("Runs must use the same dataset to be compared")
    left, right = baseline.get("manifest"), candidate.get("manifest")
    if bool(left) != bool(right) or (left and any(
        left[key] != right[key] for key in ("target", "evaluator", "output_stage")
    )):
        raise ValueError("Runs must use the same target, evaluator version, and output stage")


def _score_status(score: dict) -> str:
    status = score.get("status", "scored")
    if status not in _SCORE_STATUSES:
        raise ValueError("Run score has an unsupported evaluation status")
    return status


def _compare_cases(baseline_status: dict[str, str], candidate_status: dict[str, str],
                   baseline_metrics: dict[str, dict[str, float]],
                   candidate_metrics: dict[str, dict[str, float]],
                   case_ids: set[str]) -> list[dict[str, Any]]:
    """One stable entry per dataset case; deltas only when both sides are scored."""
    rows = []
    for case_id in sorted(case_ids):
        baseline_state, candidate_state = baseline_status[case_id], candidate_status[case_id]
        row: dict[str, Any] = {
            "case_id": case_id,
            "baseline_status": baseline_state,
            "candidate_status": candidate_state,
        }
        if baseline_state == "scored" and candidate_state == "scored":
            left, right = baseline_metrics[case_id], candidate_metrics[case_id]
            if left.keys() != right.keys():
                raise ValueError("Paired cases must have the same metric names on both sides")
            deltas = {name: right[name] - left[name] for name in sorted(left)}
            if not all(map(math.isfinite, deltas.values())):
                raise ValueError("Metric delta must fit in a finite float")
            row["relation"] = "paired"
            row["metric_deltas"] = deltas
        elif baseline_state == "scored":
            row["relation"] = "lost_scoring"
        elif candidate_state == "scored":
            row["relation"] = "gained_scoring"
        else:
            row["relation"] = "unscored_both"
        rows.append(row)
    return rows


def compare_runs(
    store: EvaluationStore, baseline_run_id: str, candidate_run_id: str
) -> RunComparison:
    """Compare complete runs with the same dataset and metric names."""
    baseline = store.get("run", baseline_run_id)
    candidate = store.get("run", candidate_run_id)
    require_comparable_runs(baseline, candidate)
    cases = _dataset_cases(store.get("dataset", baseline["dataset_id"]))
    case_ids = {case["id"] for case in cases}
    baseline_scores = read_case_scores(store, baseline, case_ids)
    candidate_scores = read_case_scores(store, candidate, case_ids)
    baseline_status = {case_id: _score_status(score) for case_id, score in baseline_scores.items()}
    candidate_status = {case_id: _score_status(score) for case_id, score in candidate_scores.items()}
    # Validate every scored record once before coverage is computed; single-sided
    # scored cases must not bypass the shared metric contract.
    baseline_metrics = _scored_metrics(baseline_scores, baseline_status)
    candidate_metrics = _scored_metrics(candidate_scores, candidate_status)
    paired = sorted(case_id for case_id in case_ids
                    if baseline_status[case_id] == "scored"
                    and candidate_status[case_id] == "scored")
    baseline_means = _run_means([baseline_metrics[case_id] for case_id in paired])
    candidate_means = _run_means([candidate_metrics[case_id] for case_id in paired])
    if baseline_means.keys() != candidate_means.keys():
        raise ValueError("Runs must have the same metric names to be compared")
    deltas = {name: candidate_means[name] - baseline_means[name] for name in baseline_means}
    if not all(map(math.isfinite, deltas.values())):
        raise ValueError("Metric delta must fit in a finite float")

    total_cases = len(case_ids)
    baseline_counts = Counter(baseline_status.values())
    candidate_counts = Counter(candidate_status.values())
    coverage = lambda scored: scored / total_cases if total_cases else None
    return RunComparison(
        baseline_run_id,
        candidate_run_id,
        baseline_means,
        candidate_means,
        deltas,
        len(paired),
        total_cases=total_cases,
        baseline_counts={status: baseline_counts[status] for status in _SCORE_STATUSES},
        candidate_counts={status: candidate_counts[status] for status in _SCORE_STATUSES},
        baseline_coverage=coverage(baseline_counts["scored"]),
        candidate_coverage=coverage(candidate_counts["scored"]),
        paired_coverage=coverage(len(paired)),
        cases=_compare_cases(baseline_status, candidate_status, baseline_metrics, candidate_metrics, case_ids),
        mean_comparison="no_paired_cases" if not paired else "paired_means",
    )

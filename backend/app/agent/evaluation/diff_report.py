"""Shared scenario comparison report over two completed evaluation runs (phase 2 C2).

Pure projection: inputs are already-verified runs, scores and outputs; the report
adds business-change statistics and a review list on top of A's ``comparison``.
No replay, scoring or persistence happens here.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Callable

_MAX_TEXT = 500
_CHANGE_KEYS = ("fixed", "regressed", "same_correct", "same_error")
_REVIEW_ORDER = ("regressed", "lost_scoring", "gained_scoring", "unscored_both",
                 "execution_failed", "insufficient_evidence", "unsupported")


def _summarize_output(value: Any) -> Any:
    """Keep structure, bound long text: reports carry evidence summaries, not payloads."""
    if isinstance(value, str):
        return value[:_MAX_TEXT] + ("…" if len(value) > _MAX_TEXT else "")
    if isinstance(value, list):
        return [_summarize_output(item) for item in value[:50]]
    if isinstance(value, dict):
        return {key: _summarize_output(item) for key, item in value.items()}
    return value


def _status(score: dict | None) -> str:
    return (score or {}).get("status", "scored")


def check_experiment_comparability(baseline: dict, candidate: dict, *,
                                   planned_changes: list | None = None,
                                   dataset_digest: str | None = None,
                                   extra_fatal_reasons: list[str] | None = None
                                   ) -> tuple[bool, list[str], list[str]]:
    """Scenario-level checks beyond A's dataset/evaluator/stage validation.

    Returns ``(comparable, fatal_reasons, notes)``. Notes record a declared
    reproduction check (no actual change) instead of blocking the comparison;
    the note only appears when there are no fatal reasons (an incomparable
    comparison must not be presented as a reproduction).
    """
    reasons: list[str] = []
    notes: list[str] = []
    if baseline.get("job_id") and baseline["job_id"] == candidate.get("job_id"):
        reasons.append("baseline_and_candidate_are_the_same_job")
    if baseline.get("run_id") and baseline["run_id"] == candidate.get("run_id"):
        reasons.append("baseline_and_candidate_are_the_same_run")
    if baseline.get("evaluator") != candidate.get("evaluator"):
        reasons.append("evaluator_identity_mismatch")
    if dataset_digest and dataset_digest != candidate.get("dataset_digest"):
        reasons.append("dataset_digest_mismatch")
    reasons.extend(str(reason) for reason in (extra_fatal_reasons or []))
    if not planned_changes and not reasons:
        notes.append("no_planned_change_declared_reproduction_check")
    return not reasons, reasons, notes


def _business_change(baseline_score: dict, candidate_score: dict, metric: str) -> str:
    before = baseline_score.get("metrics", {}).get(metric)
    after = candidate_score.get("metrics", {}).get(metric)
    for value in (before, after):
        if value not in (0, 1, 0.0, 1.0):
            raise ValueError(f"二元判据指标 {metric} 只能为 0 或 1，实际值：{value!r}")
    return {(0, 1): "fixed", (1, 0): "regressed",
            (1, 1): "same_correct", (0, 0): "same_error"}[(int(before), int(after))]


def build_comparison_report(*, scenario: str, stage: str, dataset_id: str,
                            dataset_name: str | None = None,
                            baseline: dict, candidate: dict, comparison: dict,
                            dataset_cases: list[dict],
                            planned_changes: list | None = None,
                            binary_metric: str | None = "correct",
                            expected_of: Callable[[dict], Any] | None = None,
                            evidence_of: Callable[[dict], Any] | None = None,
                            extra_review: list[dict] | None = None,
                            output_projector: Callable[[Any], Any] | None = None,
                            dataset_digest: str | None = None,
                            extra_fatal_reasons: list[str] | None = None) -> dict:
    """Project two verified runs into the shared difference report.

    ``baseline``/``candidate``: ``{job_id, run_id, snapshot_id, evaluator, versions,
    scores, outputs, dataset_digest?}`` where ``scores`` maps case_id → score record
    (from ``read_case_scores``) and ``outputs`` maps case_id → the run's saved output.
    ``comparison`` is A's ``compare_runs`` result (asdict). Dataset cases carry the
    frozen expected value; candidate outputs never feed expectations.
    ``evidence_of`` projects each dataset case into a sanitized evidence locator
    (falls back to the case's own ``source``/``evidence`` keys).
    """
    baseline = {**baseline}
    candidate = {**candidate}
    if dataset_digest:
        baseline["dataset_digest"] = dataset_digest
        candidate.setdefault("dataset_digest", dataset_digest)
    comparable, reasons, notes = check_experiment_comparability(
        baseline, candidate, planned_changes=planned_changes,
        dataset_digest=dataset_digest, extra_fatal_reasons=extra_fatal_reasons)

    changes: dict[str, list[str]] = {key: [] for key in _CHANGE_KEYS}
    # 不可比时不给出业务结论：逐例 business_change 为空、业务分类不计数；
    # 两侧事实（状态/关系/实际输出/原因）与不可比原因保留。
    declared = bool(binary_metric) and comparable
    rows = []
    review: dict[str, list[str]] = {kind: [] for kind in _REVIEW_ORDER}
    for case in dataset_cases:
        case_id = case["id"]
        for side, scores in (("baseline", baseline["scores"]), ("candidate", candidate["scores"])):
            if case_id not in scores:
                raise ValueError(f"{side} 运行缺少案例评分记录：{case_id}")
        baseline_score = baseline["scores"].get(case_id)
        candidate_score = candidate["scores"].get(case_id)
        baseline_status, candidate_status = _status(baseline_score), _status(candidate_score)
        if baseline_status == "scored" and candidate_status == "scored":
            relation = "paired"
        elif candidate_status != "scored" and baseline_status == "scored":
            relation = "lost_scoring"
        elif baseline_status != "scored" and candidate_status == "scored":
            relation = "gained_scoring"
        else:
            relation = "unscored_both"
        # 待复核清单只收需要人工跟进的类型；正常 paired 不进 review（逐例区已可回查）。
        if relation in ("lost_scoring", "gained_scoring", "unscored_both"):
            review[relation].append(case_id)
        business_change = None
        if relation == "paired" and declared:
            business_change = _business_change(baseline_score or {}, candidate_score or {}, binary_metric)
            changes[business_change].append(case_id)
            if business_change == "regressed":
                # 退化进入待复核清单：不自动采用，仅列出具体案例。
                review.setdefault("regressed", []).append(case_id)
        projector = output_projector or _summarize_output
        for side, status in (("baseline", baseline_status), ("candidate", candidate_status)):
            if status == "failed":
                review["execution_failed"].append(f"{side}:{case_id}")
            elif status == "unknown":
                review["insufficient_evidence"].append(f"{side}:{case_id}")
            elif status == "unsupported":
                review["unsupported"].append(f"{side}:{case_id}")
        expected = expected_of(case) if expected_of else case.get("expected")
        rows.append({
            "case_id": case_id,
            "baseline_status": baseline_status,
            "candidate_status": candidate_status,
            "relation": relation,
            "business_change": business_change,
            "expected": expected,
            "baseline_output": projector((baseline["outputs"] or {}).get(case_id)),
            "candidate_output": projector((candidate["outputs"] or {}).get(case_id)),
            "reasons": {
                "baseline": (baseline_score or {}).get("details", {}).get("reason"),
                "candidate": (candidate_score or {}).get("details", {}).get("reason"),
            },
            "evidence": evidence_of(case) if evidence_of else (case.get("source") or case.get("evidence")),
        })

    review_items = [{"kind": kind, "case_ids": ids, "count": len(ids)}
                    for kind, ids in review.items() if ids]
    for item in extra_review or []:
        review_items.append({**item})

    # 四态计数与覆盖率以本次评分记录重算（与 A 同口径），均值/差值沿用 A 的 comparison。
    total_cases = len(dataset_cases)
    baseline_counts = Counter(_status(baseline["scores"].get(case_id))
                              for case in dataset_cases for case_id in [case["id"]])
    candidate_counts = Counter(_status(candidate["scores"].get(case_id))
                               for case in dataset_cases for case_id in [case["id"]])
    paired_count = sum(1 for row in rows if row["relation"] == "paired")

    def _ratio(part: int) -> float | None:
        return part / total_cases if total_cases else None

    embedded_comparison = {
        **comparison,
        "total_cases": total_cases,
        "paired_count": paired_count,
        "paired_coverage": _ratio(paired_count),
        "baseline_coverage": _ratio(baseline_counts["scored"]),
        "candidate_coverage": _ratio(candidate_counts["scored"]),
        "baseline_counts": {status: baseline_counts[status] for status in
                            ("scored", "unknown", "unsupported", "failed")},
        "candidate_counts": {status: candidate_counts[status] for status in
                             ("scored", "unknown", "unsupported", "failed")},
    }

    return {
        "experiment": {
            "scenario": scenario,
            "stage": stage,
            "dataset_id": dataset_id,
            "dataset_name": dataset_name,
            "baseline": {"job_id": baseline.get("job_id"), "run_id": baseline.get("run_id"),
                         "snapshot_id": baseline.get("snapshot_id"),
                         "evaluator": baseline.get("evaluator"),
                         "versions": baseline.get("versions") or {},
                         "role": "baseline"},
            "candidate": {"job_id": candidate.get("job_id"), "run_id": candidate.get("run_id"),
                          "snapshot_id": candidate.get("snapshot_id"),
                          "evaluator": candidate.get("evaluator"),
                          "versions": candidate.get("versions") or {},
                          "role": "candidate"},
            "planned_changes": planned_changes or [],
            "comparable": comparable,
            "not_comparable_reasons": reasons,
            "notes": notes,
        },
        "comparison": embedded_comparison,
        "business_changes": {
            "metric": binary_metric if declared else None,
            "declared": declared,
            **{key: changes[key] for key in _CHANGE_KEYS},
        },
        "cases": rows,
        "review": review_items,
    }

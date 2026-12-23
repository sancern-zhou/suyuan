"""Shared difference report tests (phase 2 C2, generic layer)."""
import pytest

from app.agent.evaluation.diff_report import build_comparison_report, check_experiment_comparability

EVALUATOR = {"name": "demo_scorer", "version": "1", "method": "code"}


def _run_ctx(run_id, *, job_id=None, evaluator=EVALUATOR, versions=None, scores=None, outputs=None):
    return {"job_id": job_id or "job-" + run_id, "run_id": run_id, "snapshot_id": "snap-" + run_id,
            "evaluator": evaluator, "versions": versions or {"code": "v1"},
            "scores": scores or {}, "outputs": outputs or {}}


def _score(case_id, status="scored", correct=None, reason=None):
    score = {"case_id": case_id, "status": status, "metrics": {}, "details": {}}
    if reason:
        score["details"]["reason"] = reason
    if status == "scored":
        score["metrics"] = {"correct": correct} if correct is not None else {"value": 1.0}
    return score


def _cases(ids):
    return [{"id": case_id, "expected": f"预期 {case_id}",
             "source": {"order_code": case_id.upper()}} for case_id in ids]


def _scores(statuses, correct=None):
    scores = {}
    for case_id, status in statuses.items():
        scores[case_id] = _score(case_id, status,
                                 correct=None if status != "scored" else (correct or {}).get(case_id, 1))
    return scores


def _report(baseline_scores, candidate_scores, *, cases=None, evaluator_b=EVALUATOR,
            evaluator_c=EVALUATOR, planned_changes=None, binary_metric="correct",
            extra_fatal_reasons=None):
    ids = list((baseline_scores or {}).keys()) or list((candidate_scores or {}).keys())
    cases = cases or _cases(ids)
    baseline = _run_ctx("run-base", job_id="job-base", evaluator=evaluator_b,
                        scores=baseline_scores or {},
                        outputs={case["id"]: {"answer": f"基线 {case['id']} 的实际输出"} for case in cases})
    candidate = _run_ctx("run-cand", job_id="job-cand", evaluator=evaluator_c,
                         scores=candidate_scores or {},
                         outputs={case["id"]: {"answer": f"候选 {case['id']} 的实际输出"} for case in cases})
    comparison = {"total_cases": len(cases), "paired_count": 0, "paired_coverage": 0.0,
                  "baseline_coverage": 0.0, "candidate_coverage": 0.0,
                  "baseline_counts": {"scored": 0, "unknown": 0, "unsupported": 0, "failed": 0},
                  "candidate_counts": {"scored": 0, "unknown": 0, "unsupported": 0, "failed": 0},
                  "baseline": {}, "candidate": {}, "deltas": {}, "mean_comparison": "paired_means",
                  "cases": []}
    return build_comparison_report(
        scenario="demo", stage="demo_stage", dataset_id="dataset-1", dataset_name="演示数据集",
        baseline=baseline, candidate=candidate, comparison=comparison, dataset_cases=cases,
        planned_changes=planned_changes, binary_metric=binary_metric,
        extra_fatal_reasons=extra_fatal_reasons)


def test_two_scored_failures_drop_coverage_and_list_lost_ids():
    statuses_b = {f"case-{i}": "scored" for i in range(1, 11)}
    statuses_c = dict(statuses_b)
    statuses_c["case-9"] = statuses_c["case-10"] = "failed"
    correct_b = {**{f"case-{i}": 1 for i in range(1, 9)}, "case-9": 1, "case-10": 1}
    report = _report(_scores(statuses_b, correct_b), _scores(statuses_c, correct_b))
    assert report["business_changes"]["declared"]
    assert report["comparison"]["baseline_coverage"] == 1.0
    assert report["comparison"]["candidate_coverage"] == 0.8
    lost = {row["case_id"] for row in report["cases"] if row["relation"] == "lost_scoring"}
    assert lost == {"case-9", "case-10"}
    kinds = {item["kind"]: item["case_ids"] for item in report["review"]}
    assert kinds["lost_scoring"] == ["case-9", "case-10"]
    assert kinds["execution_failed"] == ["candidate:case-9", "candidate:case-10"]


def test_fixed_and_regressed_cancel_out_but_stay_visible():
    statuses = {"case-a": "scored", "case-b": "scored"}
    # a：0→1 fixed；b：1→0 regressed，均值差相互抵消但逐例保留。
    baseline = _scores(statuses, {"case-a": 0, "case-b": 1})
    candidate = _scores(statuses, {"case-a": 1, "case-b": 0})
    report = _report(baseline, candidate)
    assert report["comparison"]["deltas"] == {} or all(
        value == 0 for value in report["comparison"]["deltas"].values())
    changes = report["business_changes"]
    assert changes["fixed"] == ["case-a"] and changes["regressed"] == ["case-b"]
    review = {item["kind"]: item["count"] for item in report["review"]}
    assert review["regressed"] == 1


def test_zero_pairs_report_no_means_and_relations_survive():
    baseline = _scores({"case-a": "scored"})
    candidate = _scores({"case-a": "unsupported"})
    report = _report(baseline, candidate)
    assert report["comparison"]["paired_count"] == 0
    row = report["cases"][0]
    assert row["relation"] == "lost_scoring" and row["business_change"] is None
    assert row["expected"] == "预期 case-a"
    kinds = {item["kind"] for item in report["review"]}
    assert "lost_scoring" in kinds


def test_mixed_statuses_are_listed_for_review():
    baseline = _scores({"a": "scored", "b": "unknown", "c": "scored"})
    candidate = _scores({"a": "scored", "b": "scored", "c": "unsupported"})
    report = _report(baseline, candidate)
    kinds = {item["kind"]: item["count"] for item in report["review"]}
    assert kinds["insufficient_evidence"] == 1  # baseline:b unknown
    assert kinds["unsupported"] == 1            # candidate:c unsupported
    assert kinds["gained_scoring"] == 1         # b: unknown → scored


def test_invalid_binary_metric_value_is_rejected():
    baseline = _run_ctx("run-1", scores=_scores({"a": "scored"}))
    candidate = _run_ctx("run-2", scores=_scores({"a": "scored"}))
    baseline["scores"]["a"]["metrics"]["correct"] = 0.5
    with pytest.raises(ValueError, match="correct"):
        _report(baseline["scores"], candidate["scores"])


def test_comparability_checks_versions_roles_and_planned_changes():
    base = _run_ctx("run-1", job_id="job-1")
    cand = _run_ctx("run-1", job_id="job-1", evaluator={"name": "other", "version": "9"})
    comparable, reasons, notes = check_experiment_comparability(base, cand, planned_changes=[])
    assert comparable is False
    assert "baseline_and_candidate_are_the_same_job" in reasons
    assert "evaluator_identity_mismatch" in reasons
    # 不可比时不得同时给出复现提示。
    assert "no_planned_change_declared_reproduction_check" not in notes
    ok, reasons, notes = check_experiment_comparability(
        _run_ctx("run-1", job_id="job-1"), _run_ctx("run-2", job_id="job-2"),
        planned_changes=[{"item": "range_max", "from": 100, "to": 110}])
    assert ok is True and reasons == [] and notes == []
    # 同版无计划变化：复现提示给出。
    ok, reasons, notes = check_experiment_comparability(
        _run_ctx("run-1", job_id="job-1"), _run_ctx("run-2", job_id="job-2"),
        planned_changes=[])
    assert ok is True and notes == ["no_planned_change_declared_reproduction_check"]


def test_incomparable_report_stops_business_conclusions():
    """不可比（计划与实际路径不一致）且存在真实 0→1 变化：逐例 business_change 为空、
    业务分类不计数，两侧事实与不可比原因保留；可比对照仍显示一次修复。"""
    statuses = {"case-a": "scored", "case-b": "scored"}
    baseline = _scores(statuses, {"case-a": 0, "case-b": 1})
    candidate = _scores(statuses, {"case-a": 1, "case-b": 1})
    report = _report(baseline, candidate, planned_changes=[{"item": "range_threshold"}],
                     extra_fatal_reasons=["planned_change_unverified"])
    assert report["experiment"]["comparable"] is False
    assert report["business_changes"] == {"metric": None, "declared": False,
                                          "fixed": [], "regressed": [],
                                          "same_correct": [], "same_error": []}
    assert all(row["business_change"] is None for row in report["cases"])
    # 两侧事实保留：逐例关系与两侧实际输出可回查（0→1 仍可见，只是不给业务结论）。
    row_a = next(row for row in report["cases"] if row["case_id"] == "case-a")
    assert row_a["relation"] == "paired"
    assert row_a["baseline_output"] and row_a["candidate_output"]
    assert row_a["baseline_status"] == row_a["candidate_status"] == "scored"
    # 可比对照：同样的 0→1 正常显示一次修复。
    control = _report(baseline, candidate, planned_changes=[{"item": "range_threshold"}])
    assert control["experiment"]["comparable"] is True
    assert control["business_changes"]["fixed"] == ["case-a"]
    assert control["cases"][0]["business_change"] == "fixed"


def test_extra_fatal_reasons_mark_report_incomparable():
    """显式不可比（如计划变化无法归因）：comparable=false、无复现提示，报告仍可产出。"""
    statuses = {"case-a": "scored", "case-b": "scored"}
    report = _report(_scores(statuses, {"case-a": 1, "case-b": 1}),
                     _scores(statuses, {"case-a": 1, "case-b": 1}),
                     planned_changes=[], extra_fatal_reasons=["planned_change_unverified"])
    assert report["experiment"]["comparable"] is False
    assert report["experiment"]["not_comparable_reasons"] == ["planned_change_unverified"]
    assert report["experiment"]["notes"] == []


def test_missing_score_records_are_rejected_not_silently_lost():
    baseline = _scores({"case-a": "scored", "case-b": "scored"})
    candidate = _scores({"case-a": "scored"})  # 缺 case-b，可能丢失案例
    with pytest.raises(ValueError, match="case-b"):
        _report(baseline, candidate)


def test_report_is_deterministic_and_carries_expected_and_actual():
    statuses = {"case-a": "scored", "case-b": "unsupported"}
    report_one = _report(_scores(statuses, {"case-a": 1}), _scores(statuses, {"case-a": 1}))
    report_two = _report(_scores(statuses, {"case-a": 1}), _scores(statuses, {"case-a": 1}))
    assert report_one == report_two
    row = report_one["cases"][0]
    assert row["baseline_output"] == {"answer": "基线 case-a 的实际输出"}
    assert row["expected"] == "预期 case-a"
    assert row["evidence"] == {"order_code": "CASE-A"}


def test_review_does_not_list_normal_paired_cases():
    """正常 paired 案例只在逐例区可回查，不进待复核；退化/缺口仍单列。"""
    statuses = {"case-a": "scored", "case-b": "scored", "case-c": "scored"}
    report = _report(_scores(statuses, {"case-a": 1, "case-b": 1, "case-c": 0}),
                     _scores(statuses, {"case-a": 1, "case-b": 1, "case-c": 0}))
    kinds = {item["kind"]: item["case_ids"] for item in report["review"]}
    assert "paired" not in kinds  # 收敛：正常配对不产生 review 条目
    assert all("case-a" not in ids and "case-b" not in ids
               for ids in kinds.values())
    # 逐例区仍可回查两侧实际输出与关系。
    row = report["cases"][0]
    assert row["relation"] == "paired" and row["business_change"] == "same_correct"

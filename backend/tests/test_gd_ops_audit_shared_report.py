"""P0 广东周检量程：共享差异报告的投影回归（不依赖完整 freeze 流程）。

共享模块在 main；按 C2 跨树流程，广东分支合入前本文件显式跳过，
临时副本（main 共享代码叠加广东文件）中完整运行。
"""
import pytest

pytest.importorskip("app.agent.evaluation.diff_report",
                    reason="main 共享差异报告未合入广东分支；在临时副本或合入后运行")
from app.agent.evaluation.diff_report import build_comparison_report

STAGE = "rf_weekly_range"


def _cases():
    return [{"id": "case-a", "label": {"label": "no_issue", "source": "human_feedback"},
             "order_code": "A", "table": "RF_W_GASEOUSCHECK_CO", "row_index": 0,
             "field": "SO2_CONC", "rule_id": "RF_RANGE_OUT_OF_SPEC"},
            {"id": "case-b", "label": {"label": "issue", "source": "human_feedback"},
             "order_code": "B", "table": "RF_W_GASEOUSCHECK_CO", "row_index": 0,
             "field": "NOX_CONC", "rule_id": "RF_RANGE_OUT_OF_SPEC", "severity": "高"}]


def _scores():
    baseline = {"case-a": {"status": "scored", "metrics": {"correct": 1.0},
                           "details": {"truth": "no_issue", "prediction": "no_issue"}},
                "case-b": {"status": "scored", "metrics": {"correct": 1.0},
                           "details": {"truth": "issue", "prediction": "issue"}}}
    candidate = {"case-a": {"status": "scored", "metrics": {"correct": 1.0},
                            "details": {"truth": "no_issue", "prediction": "no_issue"}},
                 "case-b": {"status": "scored", "metrics": {"correct": 0.0},
                            "details": {"truth": "issue", "prediction": "no_issue"}}}
    return baseline, candidate


def _report(**overrides):
    baseline_scores, candidate_scores = _scores()
    params = dict(
        scenario=f"gd_ops_audit_{STAGE}", stage=STAGE, dataset_id="dataset-1",
        baseline={"job_id": "job-b", "run_id": "run-b", "snapshot_id": "snap-b",
                  "evaluator": {"name": "gd_ops_audit", "version": "2", "method": "code"},
                  "versions": {"variant": "baseline"}, "scores": baseline_scores,
                  "outputs": {"case-a": {"prediction": "no_issue"},
                              "case-b": {"prediction": "issue"}}},
        candidate={"job_id": "job-c", "run_id": "run-c", "snapshot_id": "snap-c",
                   "evaluator": {"name": "gd_ops_audit", "version": "2", "method": "code"},
                   "versions": {"variant": "candidate"}, "scores": candidate_scores,
                   "outputs": {"case-a": {"prediction": "no_issue"},
                               "case-b": {"prediction": "no_issue"}}},
        comparison={"total_cases": 2, "paired_count": 2, "paired_coverage": 1.0,
                    "baseline_coverage": 1.0, "candidate_coverage": 1.0,
                    "deltas": {"correct": -1.0}},
        dataset_cases=_cases(),
        planned_changes=[{"item": "range_threshold", "from": 100, "to": 110}],
        binary_metric="correct",
        expected_of=lambda case: (case.get("label") or {}).get("label"),
        evidence_of=lambda case: {key: case[key] for key in
                                  ("order_code", "table", "row_index", "field")
                                  if case.get(key) is not None} | {
            "label_source": case["label"]["source"]},
        extra_review=[{"kind": "new_false_negatives", "case_ids": ["case-b"], "count": 1},
                      {"kind": "high_risk_new_false_negatives", "case_ids": ["case-b"], "count": 1}],
    )
    params.update(overrides)
    return build_comparison_report(**params)


def test_shared_report_flags_new_false_negative_and_lost_coverage_separately():
    lost_coverage_ids = ["case-b"]
    report = _report(extra_review=[
        {"kind": "lost_coverage", "case_ids": lost_coverage_ids, "count": 1},
        {"kind": "new_false_negatives", "case_ids": ["case-b"], "count": 1},
        {"kind": "high_risk_new_false_negatives", "case_ids": ["case-b"], "count": 1},
    ])

    assert report["experiment"]["comparable"] is True
    assert report["experiment"]["scenario"] == f"gd_ops_audit_{STAGE}"
    assert report["experiment"]["planned_changes"][0]["to"] == 110
    changes = report["business_changes"]
    assert changes["regressed"] == ["case-b"]  # 新增 FN 即退化
    assert changes["fixed"] == []
    kinds = {item["kind"]: item["case_ids"] for item in report["review"]}
    assert kinds["regressed"] == ["case-b"]
    # 新增漏报与高风险漏报列明 ID；lost_coverage 单列，不混入 A 的 lost_scoring。
    assert kinds["new_false_negatives"] == ["case-b"]
    assert kinds["high_risk_new_false_negatives"] == ["case-b"]
    assert kinds["lost_coverage"] == ["case-b"]
    assert all(item["kind"] != "lost_scoring" or not item["case_ids"]
               for item in report["review"])
    # 正常 paired 案例不进待复核（逐例区可回查）。
    assert "paired" not in kinds
    # 逐例可回查预期、两侧实际与脱敏证据定位（表行 + 标签来源）。
    row_b = next(row for row in report["cases"] if row["case_id"] == "case-b")
    assert row_b["expected"] == "issue"
    assert row_b["baseline_output"]["prediction"] == "issue"
    assert row_b["candidate_output"]["prediction"] == "no_issue"
    assert row_b["evidence"]["order_code"] == "B"
    assert row_b["evidence"]["field"] == "NOX_CONC"
    assert row_b["evidence"]["label_source"] == "human_feedback"
    assert report["comparison"]["deltas"]["correct"] == -1.0


def test_report_deterministic_across_calls():
    results = [_report() for _ in range(2)]
    assert results[0] == results[1]

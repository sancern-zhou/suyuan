"""广东例行工单审核成效指标（一期）：选择、去重、缺口、覆盖率与状态契约。"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from app.tools.query.guangdong_audit_effectiveness.artifacts import load_batch_detail
from app.tools.query.guangdong_audit_effectiveness.core import (
    build_summary_payload,
    detect_overlap_pairs,
    filter_batches,
    merged_due_intervals,
    select_valid_batches,
    summarize_effectiveness,
    validate_task_scope,
)
from app.tools.query.guangdong_audit_effectiveness.tool import (
    QueryGuangdongAuditEffectivenessTool,
    TaskScopeError,
)

REGULAR = "gd_routine_work_order_audit"
SUP = "gd_sup_station_work_order_audit"
TOOL_NAME = "query_guangdong_routine_audit_effectiveness"
_UNSET = object()


def _metrics(
    *,
    start: str = "2026-12-01 00:00:00",
    end: str = "2026-12-08 00:00:00",
    order_count: int = 10,
    affected: int = 2,
    issues: int = 3,
    order_type_count: int = 6,
    code_filter: bool = False,
    report_ready: Any = True,
    coverage: str = "complete",
) -> dict:
    rule = {
        "report_issue_count": issues,
        "reportable_issue_count": issues + 5,
        "affected_order_count": affected,
        "final_issue_count": issues + 99,
        "order_count": order_count,
        "order_type_count": order_type_count,
        "has_order_code_filter": code_filter,
        "audit_window_start": start,
        "audit_window_end": end,
        "coverage_status": coverage,
    }
    if report_ready is not _UNSET:
        rule["report_ready"] = report_ready
    return {"ops_audit_run_rules": rule}


def _record(
    execution_id: str,
    *,
    task_id: str = REGULAR,
    status: str = "success",
    completed_at: str = "2026-12-08 10:00:00",
    metrics: dict | None = None,
    session_owner_user_id: Any = "system",
) -> dict:
    record = {
        "execution_id": execution_id,
        "task_id": task_id,
        "status": status,
        "completed_at": completed_at,
        "started_at": completed_at,
        "metrics": metrics if metrics is not None else _metrics(),
    }
    if session_owner_user_id is not _UNSET:
        record["session_owner_user_id"] = session_owner_user_id
    return record


def _due(*intervals):
    return {
        interval: {"count": count, "reason": None}
        for interval, count in intervals
    }


def test_selects_only_routine_full_batches_and_last_valid_round():
    records = [
        _record("e1", completed_at="2026-12-08 10:00:00",
                metrics=_metrics(order_count=10, affected=2, issues=3)),
        # 同窗口最后一轮整批
        _record("e2", completed_at="2026-12-09 10:00:00",
                metrics=_metrics(order_count=10, affected=1, issues=2)),
        # 局部复查：工单类型子集 / 指定单号；晚于整批也不得覆盖
        _record("e3", completed_at="2026-12-10 10:00:00",
                metrics=_metrics(order_type_count=1)),
        _record("e4", completed_at="2026-12-11 10:00:00",
                metrics=_metrics(code_filter=True)),
        # 失败执行
        _record("e5", status="failed", completed_at="2026-12-12 10:00:00"),
        # 组分站整批
        _record("e6", task_id=SUP, completed_at="2026-12-08 11:00:00",
                metrics=_metrics(order_type_count=2, order_count=4, affected=1, issues=1)),
        # 故障审核（不属于两条例行审核线）
        _record("e7", task_id="gd_fault_work_order_audit"),
        # 会话归属非系统或无法核实：按真实数据模型排除
        _record("e8", session_owner_user_id="alice"),
        _record("e9", session_owner_user_id=None),
    ]
    selection = select_valid_batches(records)
    selected_ids = [batch["execution_id"] for batch in selection["batches"]]
    assert selected_ids == ["e2", "e6"]
    assert selection["excluded"]["failed_execution"] == 1
    assert selection["excluded"]["partial_order_type_subset"] == 1
    assert selection["excluded"]["partial_order_code_filter"] == 1
    assert selection["excluded"]["non_routine_task"] == 1
    assert selection["excluded"]["user_owned_task"] == 1
    assert selection["excluded"]["missing_session_owner"] == 1
    assert selection["excluded"]["superseded_rounds"] == 1
    assert {gap["code"] for gap in selection["gaps"]} == {"missing_session_owner"}


def test_missing_metrics_and_window_without_full_batch_are_explicit_gaps():
    records = [
        _record("bad-metrics", metrics={}),
        _record(
            "only-partial",
            metrics=_metrics(order_type_count=2),
        ),
    ]
    selection = select_valid_batches(records)
    assert selection["batches"] == []
    codes = {gap["code"] for gap in selection["gaps"]}
    assert "missing_metrics" in codes
    assert "no_valid_full_batch" in codes
    summary = summarize_effectiveness(selection)
    payload = build_summary_payload(summary, tool_name=TOOL_NAME)
    assert payload["status"] == "empty"
    assert payload["data"] == []
    assert payload["metadata"]["row_count"] == 0
    assert payload["metadata"]["excluded"]["partial_order_type_subset"] == 1


def test_overlap_with_details_dedups_by_business_key_and_sums_report_issue_count():
    records = [
        _record("w1", metrics=_metrics(
            start="2026-12-01 00:00:00", end="2026-12-08 00:00:00",
            order_count=3, affected=2, issues=4)),
        _record("w2", completed_at="2026-12-09 10:00:00", metrics=_metrics(
            start="2026-12-05 00:00:00", end="2026-12-12 00:00:00",
            order_count=2, affected=1, issues=2)),
    ]
    selection = select_valid_batches(records)
    assert len(selection["batches"]) == 2
    assert len(detect_overlap_pairs(selection["batches"])) == 1
    details = {
        "w1": {"order_codes": ["A", "B", "C"], "affected_order_codes": ["A", "B"]},
        "w2": {"order_codes": ["C", "D"], "affected_order_codes": ["C"]},
    }
    due = _due((("regular", "2026-12-01 00:00:00", "2026-12-12 00:00:00"), 4))
    summary = summarize_effectiveness(selection, details=details, due_totals=due)
    row = summary["totals"]
    assert row["audited_order_count"] == 4  # A/B/C/D, C 去重
    assert row["suspected_abnormal_order_count"] == 3  # A/B/C
    assert row["identified_issue_count"] == 6  # 4+2，归并后 report_issue_count
    assert row["dedup_basis"] == "business_key"
    assert row["coverage"]["evaluable"] is True
    assert row["coverage"]["rate_percent"] == 100.0
    # 互不包含的重叠窗口：工单数按业务键去重，问题线索只能按批次相加，必须明示重复风险
    assert [gap["code"] for gap in row["gaps"]] == ["overlap_issue_sum"]
    payload = build_summary_payload(summary, tool_name=TOOL_NAME)
    assert payload["status"] == "partial"
    assert payload["success"] is True
    assert "重复计入" in payload["summary"]


def test_overlap_without_detail_returns_partial_with_unavailable_dedup_counts():
    records = [
        _record("w1", metrics=_metrics(
            start="2026-12-01 00:00:00", end="2026-12-08 00:00:00", issues=4)),
        _record("w2", completed_at="2026-12-09 10:00:00", metrics=_metrics(
            start="2026-12-05 00:00:00", end="2026-12-12 00:00:00", issues=2)),
    ]
    selection = select_valid_batches(records)
    summary = summarize_effectiveness(selection, details={}, due_totals=None)
    row = summary["totals"]
    assert row["audited_order_count"] is None
    assert row["suspected_abnormal_order_count"] is None
    assert row["identified_issue_count"] == 6
    assert row["dedup_basis"] == "unavailable_overlap_without_detail"
    codes = {gap["code"] for gap in summary["gaps"]}
    assert "overlap_without_detail" in codes
    assert "detail_missing" in codes
    payload = build_summary_payload(summary, tool_name=TOOL_NAME)
    assert payload["status"] == "partial"
    assert payload["success"] is True
    assert "重叠" in payload["summary"] or "缺口" in payload["summary"]


def test_missing_detail_without_overlap_keeps_metric_counts_but_reports_gap():
    records = [
        _record("w1", metrics=_metrics(
            start="2026-12-01 00:00:00", end="2026-12-08 00:00:00",
            order_count=3, affected=1, issues=2)),
        _record("w2", completed_at="2026-12-09 10:00:00", metrics=_metrics(
            start="2026-12-08 00:00:00", end="2026-12-15 00:00:00",
            order_count=4, affected=2, issues=1)),
    ]
    selection = select_valid_batches(records)
    due = _due(
        (("regular", "2026-12-01 00:00:00", "2026-12-08 00:00:00"), 3),
        (("regular", "2026-12-08 00:00:00", "2026-12-15 00:00:00"), 4),
    )
    summary = summarize_effectiveness(selection, details={}, due_totals=due)
    row = summary["totals"]
    assert row["audited_order_count"] == 7
    assert row["suspected_abnormal_order_count"] == 3
    assert row["identified_issue_count"] == 3
    assert row["dedup_basis"] == "metrics_disjoint_windows"
    assert row["coverage"]["rate_percent"] == 100.0
    assert "detail_missing" in {gap["code"] for gap in summary["gaps"]}
    assert build_summary_payload(summary, tool_name=TOOL_NAME)["status"] == "partial"


def test_coverage_rate_uses_real_denominator_and_explains_zero_or_missing():
    records = [_record("w1", metrics=_metrics(order_count=5, affected=1, issues=2))]
    selection = select_valid_batches(records)
    details = {"w1": {
        "order_codes": ["A", "B", "C", "D", "E"],
        "affected_order_codes": ["A"],
    }}
    interval = ("regular", "2026-12-01 00:00:00", "2026-12-08 00:00:00")

    ok = summarize_effectiveness(
        selection, details=details, due_totals=_due((interval, 10)),
    )
    row = ok["totals"]
    assert row["coverage"]["evaluable"] is True
    assert row["coverage"]["denominator"] == 10
    assert row["coverage"]["rate_percent"] == 50.0
    assert build_summary_payload(ok, tool_name=TOOL_NAME)["status"] == "success"

    zero = summarize_effectiveness(
        selection, details=details, due_totals=_due((interval, 0)),
    )
    assert zero["totals"]["coverage"]["evaluable"] is False
    assert zero["totals"]["coverage"]["denominator"] == 0
    assert zero["totals"]["coverage"]["rate_percent"] is None
    assert "为 0" in zero["totals"]["coverage"]["reason"]
    assert build_summary_payload(zero, tool_name=TOOL_NAME)["status"] == "partial"

    missing = summarize_effectiveness(
        selection, details=details,
        due_totals={interval: {"count": None, "reason": "数据源未配置"}},
    )
    assert missing["totals"]["coverage"]["evaluable"] is False
    assert missing["totals"]["coverage"]["denominator"] is None
    assert "数据源未配置" in missing["totals"]["coverage"]["reason"]
    assert "coverage_denominator_missing" in {
        gap["code"] for gap in missing["gaps"]
    }


def test_date_range_and_monthly_grouping():
    records = [
        _record("oct", completed_at="2026-11-02 10:00:00", metrics=_metrics(
            start="2026-10-19 00:00:00", end="2026-11-01 00:00:00",
            order_count=2, affected=1, issues=1)),
        _record("nov", completed_at="2026-12-07 10:00:00", metrics=_metrics(
            start="2026-11-23 00:00:00", end="2026-12-01 00:00:00",
            order_count=3, affected=2, issues=4)),
        _record("dec", completed_at="2026-12-14 10:00:00", metrics=_metrics(
            start="2026-12-01 00:00:00", end="2026-12-08 00:00:00",
            order_count=1, affected=0, issues=0)),
    ]
    selection = select_valid_batches(records)
    details = {
        "oct": {"order_codes": ["A", "B"], "affected_order_codes": ["A"]},
        "nov": {"order_codes": ["C", "D", "E"], "affected_order_codes": ["C", "D"]},
        "dec": {"order_codes": ["F"], "affected_order_codes": []},
    }
    due = _due(
        (("regular", "2026-10-19 00:00:00", "2026-11-01 00:00:00"), 2),
        (("regular", "2026-11-23 00:00:00", "2026-12-01 00:00:00"), 3),
        (("regular", "2026-12-01 00:00:00", "2026-12-08 00:00:00"), 1),
    )
    monthly = summarize_effectiveness(
        selection, details=details, due_totals=due, granularity="monthly",
    )
    assert [row["month"] for row in monthly["rows"]] == ["2026-10", "2026-11", "2026-12"]
    assert [row["audited_order_count"] for row in monthly["rows"]] == [2, 3, 1]
    assert monthly["totals"]["audited_order_count"] == 6
    assert monthly["totals"]["identified_issue_count"] == 5

    ranged = summarize_effectiveness(
        selection, details=details, due_totals=due,
        start_date="2026-11-01", end_date="2026-11-30",
        granularity="monthly",
    )
    assert [row["month"] for row in ranged["rows"]] == ["2026-11"]
    assert ranged["totals"]["audited_order_count"] == 3
    assert ranged["totals"]["identified_issue_count"] == 4
    assert ranged["scope"]["date_basis"] == "audit_window_start"

    line_only = summarize_effectiveness(
        selection, details=details, due_totals=due, audit_line="sup",
    )
    assert line_only["rows"] == []

    with pytest.raises(ValueError):
        summarize_effectiveness(selection, granularity="weekly")
    with pytest.raises(ValueError):
        filter_batches(selection["batches"], start_date="2026-13-01")


def test_report_ready_false_new_round_does_not_overwrite_older_ready_full_batch():
    records = [
        _record(
            "old-ready",
            completed_at="2026-12-08 10:00:00",
            metrics=_metrics(order_count=100, affected=10, issues=20, report_ready=True),
        ),
        _record(
            "new-not-ready",
            completed_at="2026-12-09 10:00:00",
            metrics=_metrics(order_count=3, affected=1, issues=1, report_ready=False),
        ),
    ]
    selection = select_valid_batches(records)
    assert [b["execution_id"] for b in selection["batches"]] == ["old-ready"]
    batch = selection["batches"][0]
    assert batch["order_count"] == 100
    assert batch["report_ready"] is True
    assert selection["excluded"]["report_not_ready"] == 1
    assert "report_not_ready" in {gap["code"] for gap in selection["gaps"]}
    payload = build_summary_payload(
        summarize_effectiveness(selection), tool_name=TOOL_NAME,
    )
    assert payload["data"][0]["audited_order_count"] == 100
    assert payload["status"] == "partial"


@pytest.mark.parametrize(
    ("report_ready_value", "expected_gap", "expected_excluded"),
    [
        (False, "report_not_ready", "report_not_ready"),
        (_UNSET, "missing_report_ready", "missing_report_ready"),
        (None, "missing_report_ready", "missing_report_ready"),
        ("true", "missing_report_ready", "missing_report_ready"),
        (1, "missing_report_ready", "missing_report_ready"),
    ],
)
def test_report_ready_requires_explicit_true_and_never_overwrites_ready_batch(
    report_ready_value, expected_gap, expected_excluded,
):
    records = [
        _record(
            "old-ready",
            completed_at="2026-12-08 10:00:00",
            metrics=_metrics(order_count=100, affected=10, issues=20, report_ready=True),
        ),
        _record(
            "new-incomplete",
            completed_at="2026-12-09 10:00:00",
            metrics=_metrics(order_count=0, affected=0, issues=0, report_ready=report_ready_value),
        ),
    ]
    selection = select_valid_batches(records)
    assert [b["execution_id"] for b in selection["batches"]] == ["old-ready"]
    assert selection["batches"][0]["order_count"] == 100
    assert selection["excluded"][expected_excluded] == 1
    assert expected_gap in {gap["code"] for gap in selection["gaps"]}


def test_only_not_ready_or_missing_report_ready_is_gap_not_zero_or_complete():
    records = [
        _record(
            "not-ready",
            metrics=_metrics(order_count=0, affected=0, issues=0, report_ready=False),
        ),
        _record(
            "missing-ready",
            completed_at="2026-12-09 10:00:00",
            metrics=_metrics(order_count=5, report_ready=_UNSET),
        ),
    ]
    selection = select_valid_batches(records)
    assert selection["batches"] == []
    gap_codes = {gap["code"] for gap in selection["gaps"]}
    assert {"report_not_ready", "missing_report_ready", "no_valid_full_batch"} <= gap_codes
    assert selection["excluded"]["report_not_ready"] == 1
    assert selection["excluded"]["missing_report_ready"] == 1
    summary = summarize_effectiveness(selection)
    assert summary["rows"] == []
    assert summary["totals"] is None
    payload = build_summary_payload(summary, tool_name=TOOL_NAME)
    assert payload["status"] == "empty"
    assert payload["data"] == []
    assert "不能视为审核 0 单或已完整覆盖" in payload["summary"]
    assert "report_ready" in payload["summary"] or "缺口" in payload["summary"]


def test_session_owner_isolation_requires_system_owner_and_exposes_missing_gap():
    records = [
        _record("sys-ok", session_owner_user_id="system"),
        _record("user-owned", session_owner_user_id="alice"),
        _record("no-owner", session_owner_user_id=None),
        _record("absent-owner", session_owner_user_id=_UNSET),
    ]
    selection = select_valid_batches(records)
    assert [b["execution_id"] for b in selection["batches"]] == ["sys-ok"]
    assert selection["excluded"]["user_owned_task"] == 1
    assert selection["excluded"]["missing_session_owner"] == 2
    assert "missing_session_owner" in {gap["code"] for gap in selection["gaps"]}


def test_coverage_incomplete_marks_partial_and_ready_batch_is_kept():
    records = [_record("w1", metrics=_metrics(
        order_count=1, affected=0, issues=0, coverage="incomplete", report_ready=True))]
    selection = select_valid_batches(records)
    details = {"w1": {"order_codes": ["A"], "affected_order_codes": []}}
    due = _due((("regular", "2026-12-01 00:00:00", "2026-12-08 00:00:00"), 1))
    summary = summarize_effectiveness(selection, details=details, due_totals=due)
    assert "coverage_incomplete" in {gap["code"] for gap in summary["gaps"]}
    payload = build_summary_payload(summary, tool_name=TOOL_NAME)
    assert payload["status"] == "partial"
    assert "仍计入" not in payload["summary"]
    assert payload["data"][0]["batch_count"] == 1


def test_zero_row_and_zero_value_are_distinguished():
    zero_records = [_record("w1", metrics=_metrics(
        order_count=0, affected=0, issues=0))]
    selection = select_valid_batches(zero_records)
    details = {"w1": {"order_codes": [], "affected_order_codes": []}}
    due = _due((("regular", "2026-12-01 00:00:00", "2026-12-08 00:00:00"), 0))
    zero = summarize_effectiveness(selection, details=details, due_totals=due)
    zero_payload = build_summary_payload(zero, tool_name=TOOL_NAME)
    # 有效整批存在、统计值为 0：success 而非 empty；覆盖率分母 0 不可计算并说明
    assert zero_payload["status"] == "success" or zero_payload["status"] == "partial"
    assert zero_payload["data"][0]["audited_order_count"] == 0
    assert zero_payload["data"][0]["identified_issue_count"] == 0
    assert zero_payload["data"][0]["coverage"]["evaluable"] is False
    assert zero_payload["metadata"]["row_count"] == 1

    empty_payload = build_summary_payload(
        summarize_effectiveness(select_valid_batches([])), tool_name=TOOL_NAME,
    )
    assert empty_payload["status"] == "empty"
    assert empty_payload["data"] == []


def test_merged_due_intervals_dedup_overlaps_per_line():
    batches = [
        {"line": "regular", "audit_window_start": "2026-12-01 00:00:00",
         "audit_window_end": "2026-12-08 00:00:00"},
        {"line": "regular", "audit_window_start": "2026-12-05 00:00:00",
         "audit_window_end": "2026-12-12 00:00:00"},
        {"line": "sup", "audit_window_start": "2026-12-01 00:00:00",
         "audit_window_end": "2026-12-08 00:00:00"},
    ]
    assert merged_due_intervals(batches) == [
        ("regular", "2026-12-01 00:00:00", "2026-12-12 00:00:00"),
        ("sup", "2026-12-01 00:00:00", "2026-12-08 00:00:00"),
    ]
    from app.tools.query.guangdong_audit_effectiveness.core import required_due_intervals

    assert required_due_intervals(batches) == merged_due_intervals(batches)
    cross_month = [
        {"line": "regular", "audit_window_start": "2026-11-30 00:00:00",
         "audit_window_end": "2026-12-06 00:00:00"},
        {"line": "regular", "audit_window_start": "2026-12-04 00:00:00",
         "audit_window_end": "2026-12-11 00:00:00"},
    ]
    monthly = required_due_intervals(cross_month, "monthly")
    assert ("regular", "2026-11-30 00:00:00", "2026-12-06 00:00:00") in monthly
    assert ("regular", "2026-12-04 00:00:00", "2026-12-11 00:00:00") in monthly
    assert ("regular", "2026-11-30 00:00:00", "2026-12-11 00:00:00") in monthly


def test_artifact_detail_loader_reads_business_keys_and_fails_closed(tmp_path: Path):
    ops = (tmp_path / "scheduled_tasks" / "executions" / REGULAR / "exec1" / "ops_audit")
    ops.mkdir(parents=True)
    (ops / "latest_finished_work_orders_dataset.json").write_text(json.dumps({
        "orders": [
            {"WORKINGORDERCODE": "A"}, {"WORKINGORDERCODE": "B"},
            {"WORKINGORDERCODE": "A"},
        ],
    }), encoding="utf-8")
    (ops / "latest_finished_work_orders_report_input.json").write_text(json.dumps({
        "items": [
            {"working_order_code": "A"}, {"working_order_code": "A"},
        ],
    }), encoding="utf-8")
    detail = load_batch_detail(tmp_path, REGULAR, "exec1")
    assert detail is not None
    assert detail["order_codes"] == ["A", "B"]
    assert detail["affected_order_codes"] == ["A"]

    # 报告输入缺失 → 明细不可用，不能猜数
    (ops / "latest_finished_work_orders_report_input.json").unlink()
    assert load_batch_detail(tmp_path, REGULAR, "exec1") is None
    assert load_batch_detail(tmp_path, REGULAR, "missing") is None


def test_due_sql_scopes_match_routine_lines():
    from app.tools.query.guangdong_audit_effectiveness.core import build_due_sql

    regular_sql, regular_params = build_due_sql(REGULAR)
    sup_sql, sup_params = build_due_sql(SUP)
    assert "mart_work_order_analysis" in regular_sql
    assert "dim_station" in sup_sql
    for order_type in ("Check", "SECCheck", "SECCheckCnemc", "SECFlightCheck",
                       "Inspection", "WorkRectify"):
        assert order_type in regular_params
    assert {"Finish", "Doing", "Wait"} <= set(regular_params)
    assert "202805贝瑟" in sup_params
    assert "SupCheck" in sup_params and "SupSECCheck" in sup_params


def test_dbt_mart_filters_report_ready_before_ranking_and_verifies_system_owner():
    path = Path(__file__).resolve().parents[2] / (
        "projects/guangdong/data-ops/dbt/models/mart_routine_audit_effectiveness.sql"
    )
    sql = path.read_text(encoding="utf-8")
    stripped = re.sub(r"--[^\n]*", "", sql)
    assert "public.conversation_catalog" in stripped
    assert "c.owner_user_id = 'system'" in stripped
    assert "(m -> 'report_ready') = 'true'::jsonb" in stripped
    assert "report_ready is true" in stripped
    assert stripped.index("report_ready is true") < stripped.index("row_number() over")
    assert "'gd_routine_work_order_audit'" in stripped
    assert "'gd_sup_station_work_order_audit'" in stripped
    # 与工具同一套有效整批规则：指标自相矛盾不算有效；被更晚整批完全包含的批次在标记重叠前剔除
    assert "and affected_order_count <= order_count" in stripped
    assert stripped.index("valid_full as (") < stripped.index("effective as (") < stripped.index(
        "with_overlap as ("
    )
    assert "t.audit_window_start <= s.audit_window_start" in stripped
    assert "t.audit_window_end >= s.audit_window_end" in stripped
    assert "from effective b" in stripped
    # 互不包含的重叠两侧都要标记：既看前面批次的终点，也看后面批次的起点
    assert "rows between unbounded preceding and 1 preceding" in stripped
    assert "rows between 1 following and unbounded following" in stripped
    # 源表没有这些列，SQL 不得编造/引用
    assert "project_id" not in stripped
    assert "r.owner_user_id" not in stripped


@pytest.mark.asyncio
async def test_tool_execute_fails_closed_when_task_scope_unverifiable(monkeypatch):
    tool = QueryGuangdongAuditEffectivenessTool()

    async def scope_failure():
        raise TaskScopeError("任务定义缺失，无法核实")

    monkeypatch.setattr(tool, "_load_records", scope_failure)
    result = await tool.execute()
    assert result["status"] == "failed"
    assert result["success"] is False
    assert result["data"] is None
    assert "无法核实广东系统公共审核任务范围" in result["summary"]
    assert "任务定义缺失" in result["summary"]


@pytest.mark.asyncio
async def test_tool_execute_returns_five_core_fields_and_distinguishes_statuses(
    monkeypatch, tmp_path,
):
    tool = QueryGuangdongAuditEffectivenessTool()
    tool._registry_root_override = tmp_path
    records = [
        _record("w1", metrics=_metrics(order_count=2, affected=1, issues=3)),
    ]
    details = {"w1": {"order_codes": ["A", "B"], "affected_order_codes": ["A"]}}
    interval = ("regular", "2026-12-01 00:00:00", "2026-12-08 00:00:00")
    due_map = {interval: {"count": 4, "reason": None}}

    async def fake_load_records():
        return records

    async def fake_load_details(batches):
        return {str(b["execution_id"]): details.get(str(b["execution_id"])) for b in batches}

    async def fake_load_due(intervals):
        return {tuple(i): due_map[tuple(i)] for i in intervals}

    monkeypatch.setattr(tool, "_load_records", fake_load_records)
    monkeypatch.setattr(tool, "_load_details", fake_load_details)
    monkeypatch.setattr(tool, "_load_due_totals", fake_load_due)

    result = await tool.execute()
    assert set(result) >= {"status", "success", "data", "metadata", "summary"}
    assert result["status"] == "success"
    assert result["data"][0]["audited_order_count"] == 2
    assert result["data"][0]["coverage"]["rate_percent"] == 50.0
    assert result["metadata"]["tool_name"] == TOOL_NAME

    monthly = await tool.execute(granularity="monthly")
    assert monthly["status"] == "success"
    assert monthly["data"][0]["month"] == "2026-12"

    # 零行：空记录返回 empty，data=[]
    monkeypatch.setattr(tool, "_load_records", lambda: _async_value([]))
    empty = await tool.execute()
    assert empty["status"] == "empty"
    assert empty["success"] is True
    assert empty["data"] == []
    assert empty["metadata"]["row_count"] == 0

    # 参数无效：failed，未执行取数
    invalid = await tool.execute(granularity="weekly")
    assert invalid["status"] == "failed"
    assert invalid["success"] is False
    assert invalid["data"] is None

    # 数据源异常：failed，data=None
    async def failing_load():
        raise RuntimeError("db down: password=secret")

    monkeypatch.setattr(tool, "_load_records", failing_load)
    failed = await tool.execute()
    assert failed["status"] == "failed"
    assert failed["success"] is False
    assert failed["data"] is None
    assert "secret" not in failed["summary"]


def _async_value(value):
    async def _inner():
        return value

    return _inner()


@pytest.mark.asyncio
async def test_tool_partial_status_reaches_adapter_and_session_memory(
    monkeypatch, tmp_path,
):
    from app.agent.memory.session_memory import SessionMemory
    from app.agent.tool_adapter import _standardize_tool_result

    tool = QueryGuangdongAuditEffectivenessTool()
    tool._registry_root_override = tmp_path
    records = [
        _record("w1", metrics=_metrics(
            start="2026-12-01 00:00:00", end="2026-12-08 00:00:00")),
        _record("w2", completed_at="2026-12-09 10:00:00", metrics=_metrics(
            start="2026-12-05 00:00:00", end="2026-12-12 00:00:00")),
    ]

    async def fake_records():
        return records

    async def fake_details(batches):
        return {str(b["execution_id"]): None for b in batches}

    async def fake_due(intervals):
        return {tuple(i): {"count": None, "reason": "数据源未配置"} for i in intervals}

    monkeypatch.setattr(tool, "_load_records", fake_records)
    monkeypatch.setattr(tool, "_load_details", fake_details)
    monkeypatch.setattr(tool, "_load_due_totals", fake_due)
    raw = await tool.execute()
    assert raw["status"] == "partial"
    assert raw["success"] is True

    standard = _standardize_tool_result(TOOL_NAME, raw, 0.1)
    assert standard["status"] == "partial"
    assert standard["success"] is True
    assert standard["data"] == raw["data"]
    session = SessionMemory("audit-effectiveness-status", base_dir=tmp_path)
    session.add_user_message("查例行工单审核成效")
    session.add_streaming_tool_results([{
        "tool_name": TOOL_NAME,
        "tool_use_id": "toolu_audit_effect",
        "tool_input": {"granularity": "cumulative"},
        "result": standard,
    }])
    view = json.loads(session.get_messages_for_llm()[-1]["content"][0]["content"])
    assert view["status"] == "partial"
    assert view["summary"] == raw["summary"]
    assert "缺口" in view["summary"] or "覆盖" in view["summary"]

    # 零值有效整批：success，data 中为 0 而非空行
    async def zero_records():
        return [_record("z1", metrics=_metrics(order_count=0, affected=0, issues=0))]

    async def zero_details(batches):
        return {"z1": {"order_codes": [], "affected_order_codes": []}}

    async def zero_due(intervals):
        return {tuple(i): {"count": 0, "reason": None} for i in intervals}

    monkeypatch.setattr(tool, "_load_records", zero_records)
    monkeypatch.setattr(tool, "_load_details", zero_details)
    monkeypatch.setattr(tool, "_load_due_totals", zero_due)
    zero = await tool.execute()
    assert zero["status"] == "success"
    assert zero["success"] is True
    assert zero["data"][0]["audited_order_count"] == 0


@pytest.mark.asyncio
async def test_due_totals_provider_reports_missing_datasource_config(monkeypatch):
    tool = QueryGuangdongAuditEffectivenessTool()
    monkeypatch.delenv("OPS_MART_DATABASE_URL", raising=False)
    totals = tool._query_due_totals([
        ("regular", "2026-12-01 00:00:00", "2026-12-08 00:00:00"),
    ])
    entry = totals[("regular", "2026-12-01 00:00:00", "2026-12-08 00:00:00")]
    assert entry["count"] is None
    assert "OPS_MART_DATABASE_URL" in entry["reason"]


def test_task_scope_requires_guangdong_project_and_public_system_tasks():
    root = Path(__file__).resolve().parents[2]
    from app.scheduled_tasks.models.task import ScheduledTask

    tasks = {
        task_id: ScheduledTask.model_validate_json(
            (root / "projects/guangdong/scheduled_tasks" / f"{task_id}.json").read_text(
                encoding="utf-8"
            )
        )
        for task_id in (REGULAR, SUP)
    }
    declared = [REGULAR, SUP]
    assert validate_task_scope(
        project_id="guangdong", declared_task_ids=declared, tasks=tasks,
    ) == []

    errors = validate_task_scope(
        project_id="jiangsu", declared_task_ids=declared, tasks=tasks,
    )
    assert any("不是广东项目" in error for error in errors)

    missing = dict(tasks)
    missing.pop(REGULAR)
    errors = validate_task_scope(
        project_id="guangdong", declared_task_ids=declared, tasks=missing,
    )
    assert any(REGULAR in error and "未找到" in error for error in errors)

    user_owned = dict(tasks)
    user_owned[REGULAR] = tasks[REGULAR].model_copy(update={
        "owner_user_id": "alice", "created_by": "alice",
    })
    errors = validate_task_scope(
        project_id="guangdong", declared_task_ids=declared, tasks=user_owned,
    )
    assert any("不是系统任务" in error for error in errors)

    private_entry = dict(tasks)
    private_entry[SUP] = tasks[SUP].model_copy(update={
        "workspace_entry": {"enabled": False, "title": ""},
    })
    errors = validate_task_scope(
        project_id="guangdong", declared_task_ids=declared, tasks=private_entry,
    )
    assert any("公开入口" in error for error in errors)


@pytest.mark.asyncio
async def test_tool_scope_rejects_foreign_project_or_unverifiable_task_definitions(monkeypatch):
    tool = QueryGuangdongAuditEffectivenessTool()
    monkeypatch.setattr(tool, "_active_project_id", lambda: "jiangsu")
    with pytest.raises(TaskScopeError, match="不是广东项目"):
        await tool._verify_task_scope()

    monkeypatch.setattr(tool, "_active_project_id", lambda: "guangdong")
    monkeypatch.setattr(tool, "_load_project_declared_tasks", lambda: [REGULAR, SUP])

    def unavailable_tasks():
        raise RuntimeError("service not initialized")

    monkeypatch.setattr(tool, "_load_runtime_task_definitions", unavailable_tasks)
    with pytest.raises(TaskScopeError, match="无法读取运行时任务定义"):
        await tool._verify_task_scope()


@pytest.mark.asyncio
async def test_tool_load_records_reads_real_model_and_excludes_unverified_sessions(
    monkeypatch, tmp_path,
):
    """实际读取路径：ScheduledTaskResultDB 真实列 + conversation_catalog 归属核实。"""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.conversations.models import ConversationCatalogDB
    from app.db.models.scheduled_task_result_db import ScheduledTaskResultDB
    from app.db import session_database
    from app.scheduled_tasks.models.task import ScheduledTask

    assert not hasattr(ScheduledTaskResultDB, "project_id")
    assert not hasattr(ScheduledTaskResultDB, "owner_user_id")

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'read_path.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(ScheduledTaskResultDB.__table__.create)
        await conn.run_sync(ConversationCatalogDB.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime(2026, 12, 10, 10, 0, 0)
    rows = [
        ScheduledTaskResultDB(
            execution_id="sys-ok", task_id=REGULAR, task_name="", session_id="s-sys",
            status="success", started_at=now, completed_at=now,
            metrics=_metrics(order_count=4, affected=1, issues=2), created_at=now, updated_at=now,
        ),
        ScheduledTaskResultDB(
            execution_id="user-owned", task_id=REGULAR, task_name="", session_id="s-user",
            status="success", started_at=now, completed_at=now,
            metrics=_metrics(order_count=4), created_at=now, updated_at=now,
        ),
        ScheduledTaskResultDB(
            execution_id="no-catalog", task_id=REGULAR, task_name="", session_id="s-missing",
            status="success", started_at=now, completed_at=now,
            metrics=_metrics(order_count=4), created_at=now, updated_at=now,
        ),
        ScheduledTaskResultDB(
            execution_id="other-task", task_id="gd_fault_work_order_audit", task_name="",
            session_id="s-fault", status="success", started_at=now, completed_at=now,
            metrics=_metrics(order_count=4), created_at=now, updated_at=now,
        ),
    ]
    catalogs = [
        ConversationCatalogDB(
            session_id="s-sys", owner_user_id="system", owner_username="system",
            owner_display_name="system", source="web", created_at=now, updated_at=now,
        ),
        ConversationCatalogDB(
            session_id="s-user", owner_user_id="alice", owner_username="alice",
            owner_display_name="alice", source="web", created_at=now, updated_at=now,
        ),
        ConversationCatalogDB(
            session_id="s-fault", owner_user_id="system", owner_username="system",
            owner_display_name="system", source="web", created_at=now, updated_at=now,
        ),
    ]
    async with factory() as session:
        session.add_all(rows + catalogs)
        await session.commit()

    monkeypatch.setattr(session_database, "session_async_session", factory)
    tool = QueryGuangdongAuditEffectivenessTool()
    monkeypatch.setattr(tool, "_active_project_id", lambda: "guangdong")
    monkeypatch.setattr(tool, "_load_project_declared_tasks", lambda: [REGULAR, SUP])
    root = Path(__file__).resolve().parents[2]
    tasks = {
        task_id: ScheduledTask.model_validate_json(
            (root / "projects/guangdong/scheduled_tasks" / f"{task_id}.json").read_text(
                encoding="utf-8"
            )
        )
        for task_id in (REGULAR, SUP)
    }
    monkeypatch.setattr(tool, "_load_runtime_task_definitions", lambda: tasks)

    records = await tool._load_records()
    # 读取查询只筛两条广东任务 ID；会话归属由外连接 conversation_catalog 提供。
    assert {record["execution_id"] for record in records} == {
        "sys-ok", "user-owned", "no-catalog",
    }
    for record in records:
        assert "project_id" not in record
        assert "owner_user_id" not in record
        assert "session_owner_user_id" in record
    selection = select_valid_batches(records)
    assert [b["execution_id"] for b in selection["batches"]] == ["sys-ok"]
    assert selection["excluded"]["user_owned_task"] == 1
    assert selection["excluded"]["missing_session_owner"] == 1
    # The SQL task allowlist already excluded the unrelated row.
    assert "non_routine_task" not in selection["excluded"]
    await engine.dispose()


def test_new_cube_registered_in_semantic_governance_and_assistant_scope():
    from app.services.semantic_governance import cube_metadata, load_catalog
    from app.tools.query.guangdong_cube_metrics.tool import (
        CATALOG_PATH, FRESHNESS_COLUMN,
    )
    from app.tools.query.guangdong_ops_metrics.tool import (
        ALLOWED_MEMBERS, TIME_DIMENSIONS,
    )
    from app.utils.path_config import resolve_agent_path
    from app.services.semantic_governance import load_registry

    catalog = load_catalog(CATALOG_PATH)
    registry = load_registry(
        resolve_agent_path("projects/guangdong/data-ops/semantic/registry.yaml")
    )
    assert "RoutineAuditEffectiveness" in catalog["cubes"]
    assert "RoutineAuditEffectiveness" in registry["cubes"]
    assert FRESHNESS_COLUMN["RoutineAuditEffectiveness"] == (
        "mart_routine_audit_effectiveness", "refreshed_at",
    )
    assert "RoutineAuditEffectiveness" in ALLOWED_MEMBERS
    assert set(TIME_DIMENSIONS["RoutineAuditEffectiveness"]) == {
        "auditWindowStart", "auditWindowEnd",
    }
    metadata = cube_metadata(registry, "RoutineAuditEffectiveness", catalog)
    assert metadata["measures"]["coverageRate"]["denominator"] == "dueOrderCount"
    assert metadata["measures"]["identifiedIssueCount"]["definition"].startswith(
        "归并后报告问题条目数"
    )
    limitations = " ".join(metadata["limitations"])
    assert "report_ready 非明确 true" in limitations
    assert "没有 project_id/owner_user_id 列" in limitations
    assert "conversation_catalog.owner_user_id='system'" in limitations


def test_tool_registered_in_plugin_and_available_to_assistant(
    monkeypatch, rebind_project_bound_state,
):
    from app.agent.plugins.loader import load_plugin_catalog
    from app.agent.plugins.runtime import resolve_host_plugins
    from app.agent.tool_adapter import get_tool_schemas
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "guangdong")
    with rebind_project_bound_state():
        catalog = load_plugin_catalog("guangdong")
        by_id = {plugin.id: plugin for plugin in catalog.plugins}
        assert "guangdong_ops_metrics" in by_id
        plugin = by_id["guangdong_ops_metrics"]
        assert TOOL_NAME in plugin.deferred
        assert TOOL_NAME in plugin.manifest.tools.deferred
        resolution = resolve_host_plugins(
            "assistant", None, project_id="guangdong", entry_id=None,
            )
        assert resolution is not None
        tools = set(resolution.enabled.resident_tools) | set(resolution.enabled.deferred_tools)
        assert TOOL_NAME in tools
        schemas = get_tool_schemas(mode="assistant", allowed_tool_names=[TOOL_NAME])
        assert [schema["name"] for schema in schemas] == [TOOL_NAME]


def test_assistant_can_describe_routine_audit_cube():
    import asyncio

    from app.tools.query.guangdong_ops_metrics.tool import QueryGuangdongOpsMetricsTool

    payload = asyncio.run(
        QueryGuangdongOpsMetricsTool().execute(describe_cube="RoutineAuditEffectiveness")
    )
    assert payload["success"] is True
    definitions = payload["semantic_context"]["metric_definitions"]
    assert "coverageRate" in definitions
    assert "identifiedIssueCount" in definitions
    assert "executionId" not in json.dumps(payload["semantic_context"], ensure_ascii=False)


def test_monthly_keeps_gaps_that_only_the_total_row_reports():
    """按月模式不能丢掉总行缺口（曾把 partial 报成 success）。"""
    interval = ("regular", "2026-12-07 00:00:00", "2026-12-14 00:00:00")

    missing = [_record("w1", metrics=_metrics(
        start="2026-12-07 00:00:00", end="2026-12-14 00:00:00"))]
    monthly = build_summary_payload(summarize_effectiveness(
        select_valid_batches(missing), details={"w1": None},
        due_totals=_due((interval, 12)), granularity="monthly",
    ), tool_name=TOOL_NAME)
    assert monthly["status"] == "partial"
    assert [gap["code"] for gap in monthly["metadata"]["gaps"]] == ["detail_missing"]

    incomplete = [_record("w1", metrics=_metrics(
        start="2026-12-07 00:00:00", end="2026-12-14 00:00:00", coverage="partial"))]
    details = {"w1": {"order_codes": [f"O{i}" for i in range(10)],
                      "affected_order_codes": ["O0", "O1"]}}
    monthly = build_summary_payload(summarize_effectiveness(
        select_valid_batches(incomplete), details=details,
        due_totals=_due((interval, 12)), granularity="monthly",
    ), tool_name=TOOL_NAME)
    assert monthly["status"] == "partial"
    assert [gap["code"] for gap in monthly["metadata"]["gaps"]] == ["coverage_incomplete"]


def test_contained_earlier_batch_is_superseded_by_later_month_end_rerun():
    """真实案例：12-07 10:00 按整周 11-23~11-30 出报告，16:43 按月末扩展窗口 11-23~12-01 重跑。"""
    week = _metrics(start="2026-11-23 00:00:00", end="2026-11-30 00:00:00",
                    order_count=399, affected=17, issues=17)
    month_end = _metrics(start="2026-11-23 00:00:00", end="2026-12-01 00:00:00",
                         order_count=460, affected=14, issues=14)
    records = [
        _record("week", completed_at="2026-12-07 10:11:25", metrics=week),
        _record("month-end", completed_at="2026-12-07 16:56:47", metrics=month_end),
        _record("next-week", completed_at="2026-12-21 10:37:49", metrics=_metrics(
            start="2026-12-07 00:00:00", end="2026-12-14 00:00:00",
            order_count=391, affected=16, issues=20)),
    ]
    selection = select_valid_batches(records)
    assert [b["execution_id"] for b in selection["batches"]] == ["month-end", "next-week"]
    assert selection["excluded"]["superseded_by_later_overlap"] == 1
    assert selection["superseded"] == [{
        "execution_id": "week", "task_id": REGULAR, "line_name": "常规站",
        "audit_window_start": "2026-11-23 00:00:00",
        "audit_window_end": "2026-11-30 00:00:00",
        "order_count": 399, "report_issue_count": 17,
        "superseded_by_execution_id": "month-end",
    }]
    # 被覆盖的窗口有过有效整批，不能再报"缺少可计入的完整整批"
    assert selection["gaps"] == []
    details = {
        "month-end": {"order_codes": [f"O{i}" for i in range(460)],
                      "affected_order_codes": [f"A{i}" for i in range(14)]},
        "next-week": {"order_codes": [f"P{i}" for i in range(391)],
                      "affected_order_codes": [f"B{i}" for i in range(16)]},
    }
    due = _due(
        (("regular", "2026-11-23 00:00:00", "2026-12-01 00:00:00"), 461),
        (("regular", "2026-12-07 00:00:00", "2026-12-14 00:00:00"), 400),
    )
    summary = summarize_effectiveness(selection, details=details, due_totals=due)
    row = summary["totals"]
    assert row["identified_issue_count"] == 34  # 14 + 20，先跑整批的 17 条已被覆盖
    assert row["audited_order_count"] == 851
    assert row["gaps"] == []
    payload = build_summary_payload(summary, tool_name=TOOL_NAME)
    assert payload["status"] == "success"
    assert "已被更晚完成" in payload["summary"]
    assert payload["metadata"]["superseded"][0]["execution_id"] == "week"
    assert [b["execution_id"] for b in payload["metadata"]["batches"]] == [
        "month-end", "next-week",
    ]

    # 反过来：被包含的批次完成得更晚（对其中一周的补审），不代表更大窗口的结论，不算被覆盖
    later_week = select_valid_batches([
        _record("month-end", completed_at="2026-12-07 10:00:00", metrics=month_end),
        _record("week", completed_at="2026-12-09 10:00:00", metrics=week),
    ])
    assert {b["execution_id"] for b in later_week["batches"]} == {"month-end", "week"}
    assert later_week["superseded"] == []
    row = summarize_effectiveness(later_week, details={
        "month-end": details["month-end"],
        "week": {"order_codes": [f"O{i}" for i in range(399)],
                 "affected_order_codes": [f"A{i}" for i in range(17)]},
    })["totals"]
    assert [gap["code"] for gap in row["gaps"] if gap["code"].startswith("overlap")] == [
        "overlap_issue_sum",
    ]


def test_excluded_counts_and_undated_gaps_follow_date_range_and_line():
    records = [
        _record("oct-not-ready", completed_at="2026-11-02 10:00:00", metrics=_metrics(
            start="2026-10-19 00:00:00", end="2026-10-26 00:00:00", report_ready=False)),
        _record("dec", completed_at="2026-12-21 10:00:00", metrics=_metrics(
            start="2026-12-07 00:00:00", end="2026-12-14 00:00:00")),
        _record("sup-partial", task_id=SUP, completed_at="2026-12-21 11:00:00",
                metrics=_metrics(start="2026-12-07 00:00:00", end="2026-12-14 00:00:00",
                                 order_type_count=1)),
        _record("failed-no-session", status="failed", completed_at="2026-10-25 15:00:23",
                session_owner_user_id=None),
    ]
    selection = select_valid_batches(records)
    # 失败执行没有会话登记时原因是执行失败，不是归属无法核实
    assert selection["excluded"] == {
        "report_not_ready": 1, "partial_order_type_subset": 1, "failed_execution": 1,
    }
    assert [gap["code"] for gap in selection["gaps"]] == [
        "report_not_ready", "no_valid_full_batch", "no_valid_full_batch",
    ]
    everything = build_summary_payload(
        summarize_effectiveness(selection), tool_name=TOOL_NAME,
    )
    assert everything["status"] == "partial"
    assert everything["metadata"]["excluded"]["failed_execution"] == 1

    # 只看 12 月常规站：10 月的未就绪、组分站的局部复查、无窗口的失败执行都不混入
    dec = build_summary_payload(summarize_effectiveness(
        selection,
        details={"dec": {"order_codes": [f"O{i}" for i in range(10)],
                         "affected_order_codes": ["O0", "O1"]}},
        due_totals=_due((("regular", "2026-12-07 00:00:00", "2026-12-14 00:00:00"), 12)),
        start_date="2026-12-01", end_date="2026-12-31", audit_line="regular",
    ), tool_name=TOOL_NAME)
    assert dec["status"] == "success"
    assert dec["metadata"]["excluded"] == {}
    assert dec["metadata"]["gaps"] == []

    # 只看 12 月组分站：只剩组分站自己的局部复查与缺整批缺口
    sup = build_summary_payload(summarize_effectiveness(
        selection, start_date="2026-12-01", audit_line="sup",
    ), tool_name=TOOL_NAME)
    assert sup["status"] == "empty"
    assert sup["metadata"]["excluded"] == {"partial_order_type_subset": 1}
    assert [gap["code"] for gap in sup["metadata"]["gaps"]] == ["no_valid_full_batch"]


def test_contradictory_metrics_are_invalid_not_reported_as_numbers():
    """真实案例：一次执行审核 9 单、问题工单 50 单，指标自相矛盾。"""
    selection = select_valid_batches([_record(
        "broken", metrics=_metrics(order_count=9, affected=50, issues=81),
    )])
    assert selection["batches"] == []
    assert selection["excluded"] == {"invalid_metrics": 1}
    assert [gap["code"] for gap in selection["gaps"]] == [
        "invalid_metrics", "no_valid_full_batch",
    ]
    assert "自相矛盾" in selection["gaps"][0]["message"]
    payload = build_summary_payload(
        summarize_effectiveness(selection), tool_name=TOOL_NAME,
    )
    assert payload["status"] == "empty"
    assert "指标非法 1 条" in payload["summary"]


def test_coverage_over_100_percent_is_flagged():
    selection = select_valid_batches([_record(
        "w1", metrics=_metrics(order_count=12, affected=1, issues=1),
    )])
    details = {"w1": {"order_codes": [f"O{i}" for i in range(12)],
                      "affected_order_codes": ["O0"]}}
    interval = ("regular", "2026-12-01 00:00:00", "2026-12-08 00:00:00")
    summary = summarize_effectiveness(selection, details=details, due_totals=_due((interval, 10)))
    row = summary["totals"]
    assert row["coverage"]["evaluable"] is True
    assert row["coverage"]["rate_percent"] == 120.0
    assert [gap["code"] for gap in row["gaps"]] == ["coverage_over_100"]
    payload = build_summary_payload(summary, tool_name=TOOL_NAME)
    assert payload["status"] == "partial"
    assert "超过 100%" in payload["summary"]


def test_unreliable_detail_only_blocks_overlapping_pairs():
    # 互不包含的重叠对（12-01~12-08 与 12-04~12-11），其中一批明细数量与指标不一致
    records = [
        _record("x", completed_at="2026-12-08 10:00:00", metrics=_metrics(
            start="2026-12-01 00:00:00", end="2026-12-08 00:00:00",
            order_count=3, affected=2, issues=4)),
        _record("y", completed_at="2026-12-11 10:00:00", metrics=_metrics(
            start="2026-12-04 00:00:00", end="2026-12-11 00:00:00",
            order_count=2, affected=1, issues=2)),
    ]
    stale_x = {"order_codes": ["A"], "affected_order_codes": ["A"]}  # 指标是 3 / 2
    reliable_y = {"order_codes": ["C", "D"], "affected_order_codes": ["C"]}
    selection = select_valid_batches(records)
    assert selection["superseded"] == []
    summary = summarize_effectiveness(selection, details={"x": stale_x, "y": reliable_y})
    row = summary["totals"]
    assert row["audited_order_count"] is None
    assert row["suspected_abnormal_order_count"] is None
    assert row["dedup_basis"] == "unavailable_overlap_without_detail"
    assert {"overlap_without_detail", "detail_count_mismatch"} <= {
        gap["code"] for gap in row["gaps"]
    }
    payload = build_summary_payload(summary, tool_name=TOOL_NAME)
    assert payload["status"] == "partial"
    assert "审核工单 无法准确计算 条" in payload["summary"]
    assert "None 条" not in payload["summary"]

    # 没有重叠时，不可靠的明细不参与去重，直接用指标数
    single = summarize_effectiveness(
        select_valid_batches(records[:1]), details={"x": stale_x},
    )["totals"]
    assert single["audited_order_count"] == 3
    assert single["suspected_abnormal_order_count"] == 2
    assert single["dedup_basis"] == "metrics_disjoint_windows"
    assert [gap["code"] for gap in single["gaps"] if gap["code"].startswith("detail")] == [
        "detail_count_mismatch", "detail_count_mismatch",
    ]

    # 重叠对都可靠、范围外另一批缺明细：该批不与任何批次重叠，计数直接相加，不置空
    records.append(_record("z", completed_at="2026-12-21 10:00:00", metrics=_metrics(
        start="2026-12-11 00:00:00", end="2026-12-18 00:00:00",
        order_count=5, affected=1, issues=1)))
    reliable_x = {"order_codes": ["A", "B", "C"], "affected_order_codes": ["A", "B"]}
    row = summarize_effectiveness(
        select_valid_batches(records), details={"x": reliable_x, "y": reliable_y},
    )["totals"]
    assert row["audited_order_count"] == 9  # |{A,B,C} ∪ {C,D}| + 5
    assert row["suspected_abnormal_order_count"] == 4  # |{A,B} ∪ {C}| + 1
    assert row["dedup_basis"] == "business_key"
    assert {"detail_missing", "overlap_issue_sum"} <= {gap["code"] for gap in row["gaps"]}
    assert "overlap_without_detail" not in {gap["code"] for gap in row["gaps"]}


def test_dataset_guide_does_not_repeat_the_generated_table_label():
    root = Path(__file__).resolve().parents[2]
    text = (root / "projects/guangdong/data-ops/sync/datasets"
            / "mart_routine_audit_effectiveness.yaml").read_text(encoding="utf-8")
    guide = text.split("\nguide:", 1)[1].split("\naccess_policy:", 1)[0].strip()
    assert guide.startswith("来源 ")
    assert "被更晚完成" in guide

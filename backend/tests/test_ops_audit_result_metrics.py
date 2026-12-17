"""ops_audit_run_rules 的 metrics：报告口径计数、批次窗口与审核范围随结果返回。"""

from pathlib import Path

from app.services.ops_audit.result_metrics import AUDIT_RULE_TOOL_NAME, build_audit_metrics
from app.services.ops_audit.rule_engine import run_rule_engine


def _inputs(**order_filter_overrides) -> tuple[dict, dict, dict]:
    order_filter = {
        "working_order_codes": [],
        "station_ids": [],
        "operation_units": [],
        "order_types": ["Check", "SECCheck"],
        "create_time_start": "2026-12-01 00:00:00",
        "create_time_end": "2026-12-07 00:00:00",
    }
    order_filter.update(order_filter_overrides)
    report_input = {
        "report_ready": False,
        "summary": {
            "report_issue_count": 26,
            "reportable_issue_count": 28,
            "affected_order_count": 21,
            "pending_review_count": 9,
            "coverage_status": "complete",
        },
    }
    final_issue_list = {"issue_count": 37}
    dataset = {"query_info": {"order_filter": order_filter}, "orders": [{}, {}, {}]}
    return report_input, final_issue_list, dataset


def test_build_audit_metrics_carries_scope_facts_not_inferred_flags() -> None:
    # 范围只带事实：整批与否是相对任务自身范围而言的，单条记录不能推断。
    # 局部复核（只审一类、指定单号、单位/站点筛选）在事实层面逐一可见。
    narrowed = build_audit_metrics(*_inputs(
        order_types=["Check"],
        working_order_codes=["WO-1"],
        operation_units=["某运维单位"],
    ))
    full = build_audit_metrics(*_inputs())
    assert narrowed["order_type_count"] == 1
    assert narrowed["has_order_code_filter"] is True
    assert full["order_type_count"] == 2
    assert full["has_order_code_filter"] is False
    # 单位筛选不是局部标志：组分站审核的整批轮次本就按运维单位清单取数。
    assert "audit_scope" not in build_audit_metrics(*_inputs(operation_units=["某运维单位"]))


def test_build_audit_metrics_report_caliber_and_batch_identity() -> None:
    metrics = build_audit_metrics(*_inputs())
    # 口径：报告列出的问题是 report_issue_count；规则全部命中另记 final_issue_count。
    assert metrics["report_issue_count"] == 26
    assert metrics["reportable_issue_count"] == 28
    assert metrics["final_issue_count"] == 37
    assert metrics["report_ready"] is False
    assert metrics["coverage_status"] == "complete"
    # 批次身份随指标返回：同一批次多轮复核窗口相同，按它分组后才能去重求和。
    assert metrics["audit_window_start"] == "2026-12-01 00:00:00"
    assert metrics["audit_window_end"] == "2026-12-07 00:00:00"
    assert metrics["order_count"] == 3
    # 结果层只收标量：metrics 里不能混进清单或明细。
    assert all(
        value is None or isinstance(value, (bool, int, float, str))
        for value in metrics.values()
    )


def _dataset() -> dict:
    return {
        "query_info": {
            "order_filter": {
                "status": "all",
                "create_time_start": "2026-12-01 00:00:00",
                "create_time_end": "2026-12-07 00:00:00",
                "order_types": ["Check"],
            }
        },
        "orders": [
            {
                "WORKINGORDERCODE": "WO-METRICS",
                "STATIONID": "1007",
                "DEVICEID": "DEV-1",
                "CREATETIME": "2026-12-02 10:00:00",
                "FINISHTIME": "2026-12-02 11:00:00",
                "DDWORKINGORDERTYPE": "Check",
                "DDWORKINGORDERSTATUS": "Finish",
                "CURRENTWORKFLOWSTATUS": "Finish",
                "MAINTENANCETYPE": "Week",
                "ORDERTITLE": "计划任务单",
                "ORDERCONTENT": "计划任务单",
            }
        ],
        "details": [
            {"WORKINGORDERCODE": "WO-METRICS", "PROCESSSTEP": "CreateOrder", "SUBMITREMARK": ""},
            {"WORKINGORDERCODE": "WO-METRICS", "PROCESSSTEP": "CheckOrder", "SUBMITREMARK": ""},
        ],
        "rf_forms": {"RF_W_PMCHECK": [{
            "WORKINGORDERCODE": "WO-METRICS",
            "DEVICEMODEL": "BAM1020",
            "POLLUTANTTYPE": "PM10",
            "TAPEUSAGEDISPOSAL": "足够一周使用",
        }]},
        "attachments": [],
        "wo_commonfile": [],
        "device_history": {"orders": [], "rf_forms": {}},
    }


def test_run_rule_engine_returns_aggregatable_metrics() -> None:
    result = run_rule_engine(
        _dataset(),
        output_dir=Path("backend/backend_data_registry/memory/ops/audit"),
        persist_outputs=False,
    )

    metrics = result["metrics"]
    # 口径：报告列出的问题是 report_issue_count；规则全部命中另记 final_issue_count。
    assert metrics["report_issue_count"] == result["report_issue_count"]
    assert metrics["final_issue_count"] == result["final_issue_count"]
    assert metrics["pending_review_count"] == result["pending_review_count"]
    assert metrics["report_ready"] is bool(result["report_ready"])
    # 批次身份随指标返回，同一批次多轮复核据此去重。
    assert metrics["audit_window_start"] == "2026-12-01 00:00:00"
    assert metrics["audit_window_end"] == "2026-12-07 00:00:00"
    assert metrics["order_count"] == 1
    assert metrics["order_type_count"] == 1
    assert metrics["has_order_code_filter"] is False
    # 结果层只收标量：metrics 里不能混进清单或明细。
    assert all(
        value is None or isinstance(value, (bool, int, float, str))
        for value in metrics.values()
    )


def _engine_result() -> dict:
    return run_rule_engine(
        _dataset(),
        output_dir=Path("backend/backend_data_registry/memory/ops/audit"),
        persist_outputs=False,
    )


def test_live_extraction_groups_metrics_under_the_registered_tool_name() -> None:
    from datetime import datetime

    from app.scheduled_tasks.models import ExecutionStatus, TaskExecution
    from app.scheduled_tasks.result_extraction import extract_task_result
    from app.tools.analysis.ops_work_order_audit.tool import OpsAuditRunRulesTool

    tool_name = OpsAuditRunRulesTool().name
    # 历史回填没有工具调用上下文，只能用常量当分组键：它必须就是实时链路的注册名，
    # 否则同一任务的新旧记录结构不一致（2026-12-16 回填首版即因此写成平铺结构）。
    assert tool_name == AUDIT_RULE_TOOL_NAME

    engine_result = _engine_result()
    live = extract_task_result(
        execution=TaskExecution(
            execution_id="exec-metrics",
            task_id="task-metrics",
            task_name="例行工单审核",
            status=ExecutionStatus.SUCCESS,
            started_at=datetime(2026, 12, 16, 10, 0, 0),
            total_steps=1,
        ),
        event=None,
        agent_result={"tool_calls": [{
            "tool": tool_name, "success": True, "result": {"data": engine_result},
        }]},
        case=None,
    ).metrics
    assert live == {AUDIT_RULE_TOOL_NAME: engine_result["metrics"]}

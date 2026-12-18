"""审核批次指标：规则执行与历史回填共用的单一口径定义。

指标由工具在返回体顶层以 ``metrics`` 声明，定时任务结果层确定性收集入库
（见 ``app/scheduled_tasks/result_extraction.py``），助手即可直接对数求和、
按批次去重，不必回读问题清单或报告重算。
"""

from __future__ import annotations

from typing import Any

# 汇总"审核识别了多少问题"时唯一应当引用的指标名。
REPORT_ISSUE_COUNT_METRIC = "report_issue_count"

# 指标在结果记录里按工具名分组；历史回填没有工具调用上下文，必须用实时链路
# 同一个注册名，否则同一任务的新旧记录结构不一致（见 test_ops_audit_result_metrics）。
AUDIT_RULE_TOOL_NAME = "ops_audit_run_rules"


def build_audit_metrics(
    report_input: dict[str, Any],
    final_issue_list: dict[str, Any],
    dataset: dict[str, Any],
    audit_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """本批次的可聚合指标（全标量）。

    口径：``report_issue_count`` 只计达报告标准、最终列入报告的问题条目
    （归并后的报告行）；规则全部命中另记 ``final_issue_count``，两者不可
    混用。

    批次身份是 ``audit_window_start``：同一批次多轮复核窗口相同。但同一
    窗口下既有整批重跑，也有只审部分单号/运维单位/工单类型的局部复核，
    后者不代表该批次的问题总数。"整批"是相对任务自身范围而言的，单条
    记录无法可靠推断，因此这里如实携带范围事实（``order_type_count``、
    ``has_order_code_filter``、``order_count``）：同一任务内 ``order_type_count``
    达到该任务最大值的轮次才是整批轮次，去重时只在整批轮次里取最后一轮。

    视觉指标取自 ``audit_info.visual_stats``：``visual_call_count`` 是发出的
    识别请求数（含缓存命中），实际调用量 = ``visual_call_count`` -
    ``visual_cache_hit_count``。视觉关闭或旧结果没有统计时各项为 0。
    """
    order_filter = (dataset.get("query_info") or {}).get("order_filter") or {}
    summary = report_input["summary"]
    return {
        "report_ready": bool(report_input["report_ready"]),
        REPORT_ISSUE_COUNT_METRIC: summary["report_issue_count"],
        "reportable_issue_count": summary["reportable_issue_count"],
        "affected_order_count": summary["affected_order_count"],
        "pending_review_count": summary["pending_review_count"],
        "visual_pending_count": int(summary.get("visual_pending_count") or 0),
        **visual_metrics(audit_info),
        "final_issue_count": final_issue_list.get("issue_count", 0),
        "order_count": len(dataset.get("orders") or []),
        "order_type_count": len(order_filter.get("order_types") or []),
        "has_order_code_filter": bool(order_filter.get("working_order_codes")),
        "audit_window_start": order_filter.get("create_time_start"),
        "audit_window_end": order_filter.get("create_time_end"),
        "coverage_status": summary.get("coverage_status"),
    }


def visual_metrics(audit_info: dict[str, Any] | None) -> dict[str, Any]:
    """视觉运行的可聚合指标；视觉关闭或旧结果没有统计时计数全为 0。"""

    stats = (audit_info or {}).get("visual_stats") or {}
    calls = int(stats.get("calls") or 0)
    success = int(stats.get("success") or 0)
    if stats.get("status"):
        status = str(stats["status"])
    elif audit_info is not None and audit_info.get("enable_visual") is False:
        status = "disabled"
    else:
        status = "unknown"
    return {
        "visual_status": status,
        "visual_task_count": int(stats.get("task_count") or 0),
        "visual_call_count": calls,
        "visual_call_failed_count": max(0, calls - success),
        "visual_cache_hit_count": sum(int(value) for value in (stats.get("cache_hits") or {}).values()),
    }

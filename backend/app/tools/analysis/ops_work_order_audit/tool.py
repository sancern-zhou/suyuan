"""Agent tools for interactive operations work order audits."""

from __future__ import annotations

import asyncio
import fcntl
from pathlib import Path
from typing import Any, Dict, Optional

from datetime import datetime
import structlog

from app.utils.error_sanitizer import sanitize_error_text

from app.services.ops_work_order_audit import (
    OUTPUT_DIR,
    OpsWorkOrderAuditConfig,
    fetch_ops_audit_dataset,
    inspect_ops_audit,
    list_ops_audit_rules,
    run_ops_audit_rules,
)
from app.agent.context.data_files import safe_file_stem
from app.services.ops_audit.review_artifacts import VISUAL_PENDING_POLICIES
from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.utils.path_config import get_data_registry, resolve_agent_path
from app.tools.resource_refs import build_data_file_ref, build_file_ref, merge_refs

logger = structlog.get_logger()

_OUTPUT_PATH_FIELDS = (
    "original_snapshot_path",
    "dataset_path",
    "audit_result_path",
    "semantic_candidates_path",
    "semantic_review_tasks_path",
    "semantic_review_results_path",
    "final_issue_list_path",
    "report_input_path",
)

# 报告上下文里图片待核验项的字段与条数上限。
_VISUAL_PENDING_CONTEXT_LIMIT = 50
_VISUAL_PENDING_ITEM_FIELDS = (
    "rule_id",
    "working_order_code",
    "station_name",
    "message",
    "attachment_filename",
)
_VISUAL_PENDING_REVIEW_FIELDS = (
    "rule_id",
    "working_order_code",
    "conclusion",
)


def _scheduled_audit_output_dir(context: Any) -> Path | None:
    scheduled = getattr(context, "scheduled_task_context", None)
    if not isinstance(scheduled, dict):
        return None
    task_id = str(scheduled.get("task_id") or "").strip()
    execution_id = str(scheduled.get("execution_id") or "").strip()
    if not task_id or not execution_id:
        return None
    return (
        get_data_registry()
        / "scheduled_tasks"
        / "executions"
        / safe_file_stem(task_id)
        / safe_file_stem(execution_id)
        / "ops_audit"
    ).resolve()


def _effective_audit_output_dir(context: Any, requested: str | None) -> Path | None:
    scheduled_dir = _scheduled_audit_output_dir(context)
    if scheduled_dir is not None:
        return scheduled_dir
    if requested:
        return resolve_agent_path(requested)
    session_id = getattr(context, "session_id", None)
    if session_id:
        return get_data_registry() / "sessions" / f"agent_session_{safe_file_stem(session_id)}" / "data" / "ops_audit"
    return None


def _declared_resource_refs(data: Dict[str, Any]) -> Dict[str, list[Dict[str, Any]]]:
    files = []
    for field in _OUTPUT_PATH_FIELDS:
        path = data.get(field)
        if not isinstance(path, str) or not path:
            continue
        metadata: Dict[str, Any] = {
            "label": field.replace("_", " ").title(),
            "role": "output",
        }
        if field == "final_issue_list_path":
            metadata.update(
                {
                    "logical_key": "ops_audit.final_issue_list",
                    "label": "Final issue list",
                    "importance": "high",
                }
            )
        files.append(build_file_ref(path, **metadata))
    data_refs = []
    if isinstance(data.get("file_path"), str) and data["file_path"]:
        ref = build_data_file_ref(data["file_path"], usage="primary")
        ref.update({"label": "Operations audit summary", "role": "primary"})
        data_refs.append(ref)
    return merge_refs({"files": files}, {"data": data_refs})


def _standard_success(tool_name: str, summary: str, data: Dict[str, Any]) -> Dict[str, Any]:
    metadata = {
        "tool_name": tool_name,
        "generator": tool_name,
    }
    file_path = data.get("file_path") if isinstance(data, dict) else None
    if file_path:
        metadata["file_path"] = file_path

    result = {
        "status": "success",
        "success": True,
        "summary": summary,
        "data": data,
        "metadata": metadata,
        "refs": _declared_resource_refs(data),
    }
    if file_path:
        result["file_path"] = file_path
    return result


def _standard_failure(
    tool_name: str, summary: str, error: str, data: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    return {
        "status": "failed",
        "success": False,
        "summary": summary,
        "data": data or {"error": error},
        "metadata": {
            "tool_name": tool_name,
            "generator": tool_name,
            "error": error,
        },
    }


class OpsAuditFetchDatasetTool(LLMTool):
    """Fetch aligned work order data by status without auditing it."""

    def __init__(self) -> None:
        super().__init__(
            name="ops_audit_fetch_dataset",
            description="Fetch operations work orders with workflow, RF forms, and attachments by status, time, station, and type.",
            category=ToolCategory.QUERY,
            function_schema={
                "name": "ops_audit_fetch_dataset",
                "description": "抽取并对齐工单、流程、RF表单和附件，只返回数据覆盖情况，不执行审核规则。支持按状态、时间、站点、类型等多维度过滤。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "limit": {
                            "type": "integer",
                            "description": "工单数量，默认200，最大3000。",
                        },
                        "order_statuses": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "工单状态列表，支持 Finish/Doing/Wait/Invalid，不填默认查所有状态工单。",
                        },
                        "create_time_start": {
                            "type": "string",
                            "description": "创建时间起始，包含该时间，如 2026-05-22 00:00:00。用户说按创建时间、创建/发起/生成的工单时使用；若同时要求已完成，另传 order_statuses=['Finish']。",
                        },
                        "create_time_end": {
                            "type": "string",
                            "description": "创建时间结束，不包含该时间，如 2026-06-01 00:00:00。用户说按创建时间、创建/发起/生成的工单时使用；若同时要求已完成，另传 order_statuses=['Finish']。",
                        },
                        "finish_time_start": {
                            "type": "string",
                            "description": "完成时间起始，包含该时间，如 2026-05-22 00:00:00。仅当用户说这段时间完成/办结/结束的工单时使用；不要仅因用户说已完成工单就使用。",
                        },
                        "finish_time_end": {
                            "type": "string",
                            "description": "完成时间结束，不包含该时间，如 2026-06-01 00:00:00。仅当用户说这段时间完成/办结/结束的工单时使用；不要仅因用户说已完成工单就使用。",
                        },
                        "audit_window_preset": {
                            "type": "string",
                            "description": "审核窗口预设：weekly_created 按自然周回看上上周一 00:00 至上周一 00:00 创建的工单（不限完成状态，周一运行审核上上周完整周，如 2026-10-26 运行审核 10-12~10-18 创建的工单；若该完整周为月末最后一个完整周、当月剩余日期不足一个完整周，窗口自动扩展至月末一次审完，如 2026-11-02 运行审核 10-19~10-31，下一轮只承接跨月周中属于新月份的日期）；none 关闭默认窗口。仅用于周期审核/周审核窗口，不用于用户要求某段时间完成/办结的工单。",
                        },
                        "evidence_level": {
                            "type": "string",
                            "enum": ["summary", "detail", "raw"],
                            "description": "证据层级：summary 默认，detail 加载结构化明细，raw 仅保存引用。",
                        },
                        "station_id": {
                            "type": "string",
                            "description": "单个站点ID；如需多个站点使用 station_ids。",
                        },
                        "station_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "站点ID列表。",
                        },
                        "operation_units": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "运维单位名称列表（与站点档案精确匹配，如 202805贝瑟）；主网按 dim_station 档案、组分站按组分网日检档案过滤站点。需要多个运维单位时本参数与 station_ids 可同时使用（取交集）。",
                        },
                        "order_type": {
                            "type": "string",
                            "description": "单个工单类型，如 Check、Fault；如需多个类型使用 order_types。",
                        },
                        "order_types": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "工单类型列表。",
                        },
                        "maintenance_type": {
                            "type": "string",
                            "description": "单个维护类型，如 Week、Month；如需多个类型使用 maintenance_types。",
                        },
                        "maintenance_types": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "维护类型列表。",
                        },
                        "working_order_codes": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "指定工单编号列表；用于精确抽取目标工单。",
                        },
                        "output_dir": {
                            "type": "string",
                            "description": "输出目录；交互执行不填时使用配置的数据目录，定时执行始终按 execution_id 自动隔离。",
                        },
                    },
                    "required": [],
                },
            },
            version="0.3.0",
            requires_context=True,
        )

    async def execute(
        self,
        context=None,
        limit: int = 200,
        order_statuses: Optional[list[str]] = None,
        create_time_start: Optional[str] = None,
        create_time_end: Optional[str] = None,
        finish_time_start: Optional[str] = None,
        finish_time_end: Optional[str] = None,
        audit_window_preset: Optional[str] = "weekly_created",
        evidence_level: str = "summary",
        station_id: Optional[str] = None,
        station_ids: Optional[list[str]] = None,
        operation_units: Optional[list[str]] = None,
        order_type: Optional[str] = None,
        order_types: Optional[list[str]] = None,
        maintenance_type: Optional[str] = None,
        maintenance_types: Optional[list[str]] = None,
        working_order_codes: Optional[list[str]] = None,
        output_dir: Optional[str] = None,
        **_: Any,
    ) -> Dict[str, Any]:
        try:
            config = OpsWorkOrderAuditConfig(
                limit=max(1, min(int(limit or 200), 3000)),
                order_statuses=_merge_single_and_many(None, order_statuses),
                create_time_start=create_time_start,
                create_time_end=create_time_end,
                finish_time_start=finish_time_start,
                finish_time_end=finish_time_end,
                audit_window_preset=audit_window_preset,
                station_ids=_merge_single_and_many(station_id, station_ids),
                operation_units=_as_list(operation_units),
                order_types=_merge_single_and_many(order_type, order_types),
                maintenance_types=_merge_single_and_many(maintenance_type, maintenance_types),
                working_order_codes=_as_list(working_order_codes),
                evidence_level=evidence_level,
                output_dir=_effective_audit_output_dir(context, output_dir),
            )
            # 源库取数为同步 pyodbc（单次可达数十秒）：不得占用事件循环
            # （AGENTS.md 后台任务与事件循环隔离），与规则工具一致走线程。
            result = await asyncio.to_thread(fetch_ops_audit_dataset, config)
            summary_text = self._summary_text(result)
            result["summary_text"] = summary_text
            envelope = _standard_success(self.name, summary_text, result)
            # 抽取引擎的 data_coverage 标记部分表查询失败（查询失败的表不得解释为
            # "无表单"）：必须 partial 并点名失败表，不能把不完整的抽取当完整成功。
            # 旧引擎无该字段时防御式跳过，行为不变。
            coverage = result.get("data_coverage") or {}
            failed_tables = coverage.get("failed_tables") or []
            if coverage.get("status") == "incomplete" or failed_tables:
                envelope["status"] = "partial"
                table_note = (
                    "以下表查询失败，相关结论不得视为完整：" + "、".join(failed_tables)
                    if failed_tables else "部分数据表查询失败，相关结论不得视为完整"
                )
                envelope["summary"] = summary_text + "；" + table_note
                envelope["metadata"]["coverage_status"] = "incomplete"
            elif coverage.get("status") == "complete" and (result.get("summary") or {}).get("order_count", 0) == 0:
                # 窗口内匹配 0 单是决定审核结论的关键事实：单独标记 empty
                envelope["status"] = "empty"
            return envelope
        except Exception as exc:
            logger.error("ops_audit_fetch_dataset_failed", error=str(exc), exc_info=True)
            return _standard_failure(
                self.name,
                f"工单审核数据抽取失败: {sanitize_error_text(exc)}",
                sanitize_error_text(exc),
            )

    def _summary_text(self, result: Dict[str, Any]) -> str:
        summary = result.get("summary", {})
        order_filter = result.get("query_info", {}).get("order_filter", {})
        audit_window = result.get("audit_window") or {}
        window_text = ""
        if order_filter.get("finish_time_start") or order_filter.get("finish_time_end"):
            window_text = (
                f"筛选范围：完成时间 {order_filter.get('finish_time_start')} 至 "
                f"{order_filter.get('finish_time_end')}；"
            )
        elif order_filter.get("create_time_start") or order_filter.get("create_time_end"):
            window_text = (
                f"筛选范围：创建时间 {order_filter.get('create_time_start')} 至 "
                f"{order_filter.get('create_time_end')}；"
            )
        elif audit_window:
            window_text = (
                f"审核窗口：创建时间 {audit_window.get('create_time_start')} 至 "
                f"{audit_window.get('create_time_end')}；"
            )
        order_count = summary.get("order_count", 0)
        # 规范（query-tool-development §2 边界表）：命中条数上限要说明可能还有记录
        requested_limit = (result.get("query_info", {}).get("limit")
                           or (result.get("summary", {}) or {}).get("limit"))
        limit_note = (
            f"；已达抽取上限 {requested_limit} 条，可能还有工单未纳入本次数据集"
            if requested_limit and order_count >= int(requested_limit) else ""
        )
        # 逐表抽查失败（_query_error）会让相关审核规则缺输入，必须在模型可见摘要里点名
        rf_query_errors = sorted({
            str(row.get("_query_error"))
            for rows in (result.get("rf_forms") or {}).values()
            for row in rows if isinstance(row, dict) and row.get("_query_error")
        })
        rf_error_note = (
            f"；{len(rf_query_errors)} 类 RF 抽查查询失败，相关 RF 规则缺少输入"
            "（详见 data.rf_forms 的 _query_error）"
            if rf_query_errors else ""
        )
        return (
            window_text + f"已抽取 {order_count} 条工单，"
            f"流程 {summary.get('detail_count', 0)} 条，RF记录 {summary.get('rf_record_count', 0)} 条，"
            f"附件 {summary.get('attachment_count', 0)} 条，通用文件 {summary.get('wo_commonfile_count', 0)} 条，"
            f"设备 {summary.get('device_count', 0)} 条，"
            f"同设备历史工单 {summary.get('device_history_order_count', 0)} 条{limit_note}{rf_error_note}。"
            f"数据集：{result.get('dataset_path')}"
        )


def _as_list(values: Optional[list[str] | str]) -> list[str] | None:
    if values is None:
        return None
    if isinstance(values, str):
        parts = [part.strip() for part in values.split(",")]
    else:
        parts = [str(value).strip() for value in values]
    cleaned = [part for part in parts if part]
    return cleaned or None


def _merge_single_and_many(single: Optional[str], many: Optional[list[str]]) -> list[str] | None:
    values = []
    if single:
        values.append(single)
    if many:
        values.extend(many)
    return _as_list(values)


def _context_summary_record(result: Dict[str, Any]) -> Dict[str, Any]:
    business = result.get("business_review", {})
    visual_stats = (result.get("audit_info") or {}).get("visual_stats") or {}
    return {
        "dataset_path": result.get("dataset_path"),
        "audit_result_path": result.get("audit_result_path"),
        "original_snapshot_path": result.get("original_snapshot_path"),
        "semantic_candidates_path": result.get("semantic_candidates_path"),
        "semantic_review_tasks_path": result.get("semantic_review_tasks_path"),
        "semantic_review_results_path": result.get("semantic_review_results_path"),
        "final_issue_list_path": result.get("final_issue_list_path"),
        "report_input_path": result.get("report_input_path"),
        "report_ready": result.get("report_ready"),
        "pending_review_count": result.get("pending_review_count", 0),
        "visual_pending_count": result.get("visual_pending_count", 0),
        "report_issue_count": result.get("report_issue_count", 0),
        "enable_visual": result.get("enable_visual", False),
        "visual_rule_id": result.get("visual_rule_id"),
        "visual_pending_policy": result.get("visual_pending_policy"),
        "visual_review": {
            "status": visual_stats.get("status"),
            "task_count": visual_stats.get("task_count", 0),
            "metrics": result.get("metrics", {}),
        } if result.get("enable_visual", False) else None,
        "enable_non_visual": result.get("enable_non_visual", True),
        "classification_counts": result.get("summary", {}).get("audit_level_counts", {}),
        "semantic_candidate_count": result.get("semantic_candidate_count", 0),
        "semantic_review_task_count": result.get("semantic_review_task_count", 0),
        "semantic_review_result_count": result.get("semantic_review_result_count", 0),
        "final_issue_count": result.get("final_issue_count", 0),
        "final_affected_order_count": result.get("final_affected_order_count", 0),
        "confirmed_issue_types": len(business.get("confirmed_issues", [])),
        "candidate_issue_types": len(business.get("candidate_issues", [])),
    }


def _report_context_payload(result: Dict[str, Any]) -> Dict[str, Any] | None:
    """Return the small, report-facing context registered for the Agent.

    The full report input remains a durable artifact.  This projection is the
    context-safe copy: it contains only fields needed to write the report and
    never asks the Agent to parse raw evidence or discover intermediate files.
    """
    report_path = result.get("report_input_path")
    if not report_path:
        return None
    try:
        import json

        report = json.loads(Path(str(report_path)).read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return None
    items = []
    for item in report.get("items", []):
        if not isinstance(item, dict):
            continue
        items.append(
            {
                key: item.get(key)
                for key in (
                    "issue_id",
                    "working_order_code",
                    "station_name",
                    "operation_unit",
                    "rf_form_name",
                    "message",
                    "rule_id",
                    "attachment_filename",
                    "display_evidence",
                    "remark_context",
                )
                if item.get(key) not in (None, "", [], {})
            }
        )
    # 图片待核验（separate 模式）不属于正式报告问题，但综述必须如实交代：
    # 只带写一句话需要的字段，条数上限防止上下文膨胀，总数在 summary 里。
    visual_pending: list[Dict[str, Any]] = []
    if report.get("visual_pending_policy") == "separate":
        for kind, rows, fields in (
            ("item", report.get("visual_pending_items", []), _VISUAL_PENDING_ITEM_FIELDS),
            ("review", report.get("visual_pending_reviews", []), _VISUAL_PENDING_REVIEW_FIELDS),
        ):
            for row in rows[:_VISUAL_PENDING_CONTEXT_LIMIT]:
                if not isinstance(row, dict):
                    continue
                visual_pending.append(
                    {"kind": kind}
                    | {
                        key: row.get(key)
                        for key in fields
                        if row.get(key) not in (None, "", [], {})
                    }
                )
    # 多点校准曲线原图：报告“供人工确认”章节直接引用，路径交给 create_report_package 作 assets。
    curve_attachments = [
        {
            key: row.get(key)
            for key in (
                "working_order_code",
                "station_name",
                "operation_unit",
                "rf_form_name",
                "pollutant_type",
                "reference_dates",
                "watermark_status",
                "watermark_date",
                "filename",
                "local_path",
            )
            if row.get(key) not in (None, "", [], {})
        }
        for row in (report.get("curve_attachments") or [])
        if isinstance(row, dict) and row.get("status") == "success"
    ]
    return {
        "schema_version": "ops_audit_report_context.v1",
        "source_report_input_path": str(Path(str(report_path)).resolve()),
        "summary": report.get("summary", {}),
        "report_ready": report.get("report_ready"),
        "items": items,
        "visual_pending": visual_pending,
        # 仅保存精简字段到会话文件，工具返回路径。失败行不占用成功图名额。
        "curve_attachments": curve_attachments,
        "curve_attachment_total": int(
            (report.get("summary") or {}).get("curve_attachment_count") or 0
        ),
    }


def _latest_dataset_path() -> Optional[Path]:
    candidates = [
        path
        for path in OUTPUT_DIR.parent.rglob("latest_finished_work_orders_dataset.json")
        if path.is_file()
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


def _resolve_dataset_path(dataset_path: Path) -> Path:
    resolved = resolve_agent_path(dataset_path)
    if resolved.exists():
        return resolved
    latest = _latest_dataset_path()
    if latest and dataset_path.name in {"latest_finished_work_orders_dataset.json"}:
        return latest.resolve()
    return resolved


def _run_ops_audit_rules_with_lock(
    dataset_path: Path,
    *,
    output_dir: Optional[Path],
    evidence_level: str,
    enable_visual: bool,
    enable_non_visual: bool,
    visual_rule_id: Optional[str],
    visual_pending_policy: str,
    source_execution: dict | None = None,
) -> Dict[str, Any]:
    effective_output_dir = (output_dir or dataset_path.parent).resolve()
    effective_output_dir.mkdir(parents=True, exist_ok=True)
    lock_path = effective_output_dir / ".ops_audit_run_rules.lock"
    with lock_path.open("a+b") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        return run_ops_audit_rules(
            dataset_path,
            output_dir=output_dir,
            evidence_level=evidence_level,
            enable_visual=enable_visual,
            enable_non_visual=enable_non_visual,
            visual_rule_id=visual_rule_id,
            visual_pending_policy=visual_pending_policy,
            source_execution=source_execution,
        )


class OpsAuditRunRulesTool(LLMTool):
    """Run deterministic audit rules against an existing dataset."""

    def __init__(self) -> None:
        super().__init__(
            name="ops_audit_run_rules",
            description="Run selected visual and non-visual operations work order audit rules against a fetched dataset and assemble the final issue list.",
            category=ToolCategory.ANALYSIS,
            function_schema={
                "name": "ops_audit_run_rules",
                "description": (
                    "基于已抽取数据集按开关执行非视觉规则和图片视觉审核，并生成 final_issue_list 供报告消费。"
                    "组织审核报告前先 view_skill: ops_work_order_audit。"
                    "返回值里的 artifact_readability 说明每个 *_path 的用途："
                    "报告数据一律读返回的 report_context_path（精简上下文，含报告问题 items、"
                    "待人工核验与多点曲线原图完整清单）；report_input_path 与其余 *_path 均为"
                    "工具内部产物（体量大、未筛选），禁止 read_file/execute_python 分页整读，"
                    "需要核查命中原因时用 ops_audit_inspect 定向取样。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "dataset_path": {
                            "type": "string",
                            "description": "ops_audit_fetch_dataset 返回的数据集JSON路径。",
                        },
                        "output_dir": {
                            "type": "string",
                            "description": "审核结果输出目录；不填使用数据集所在目录，定时执行始终按 execution_id 自动隔离。",
                        },
                        "evidence_level": {
                            "type": "string",
                            "enum": ["summary", "detail", "raw"],
                            "description": "证据层级：summary 默认，detail 加载结构化明细，raw 仅引用原始证据路径。",
                        },
                        "enable_visual": {
                            "type": "boolean",
                            "description": "是否执行流量/读数照片视觉识别与组分站水印核验；默认 false（不执行视觉识别，仅非视觉规则）。仅当用户明确要求图片视觉审核/水印核验时传 true。",
                            "default": False,
                        },
                        "enable_non_visual": {
                            "type": "boolean",
                            "description": "是否执行表单字段、数值、附件清单、XLS及O3历史证据等非视觉规则；默认 true。传 false 且 enable_visual=true 时仅执行视觉审核。",
                            "default": True,
                        },
                        "visual_rule_id": {
                            "type": "string",
                            "description": "可选。单独触发一个视觉识别规则；传入后本次只构建和输出该规则的多模态审核任务（需同时 enable_visual=true）。多点校准曲线不做多模态识别，只在配置了在线OCR时核验照片水印日期；曲线原图始终附入报告供人工确认。",
                            "enum": [
                                "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH",
                                "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH",
                                "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH",
                                "ATTACHMENT_FLOW_PHOTO_WATERMARK_TIME_MISMATCH",
                                "ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW",
                                "ATTACHMENT_O3_TRANSFER_SIX_POINT_REVIEW",
                                "ATTACHMENT_TW_CLEANING_PHOTO_TIME_OUTSIDE_MAINTENANCE",
                                "ATTACHMENT_HY_STATION_PHOTO_DATE_OUTSIDE_MAINTENANCE",
                                "SUP_ATTACHMENT_WATERMARK_STATION",
                            ],
                        },
                        "visual_pending_policy": {
                            "type": "string",
                            "enum": ["block", "separate"],
                            "description": "图片识别产生的待核验项如何处理。block（默认）：与其他待核验项一样阻断 report_ready，需人工核验后才能出报告；separate：图片待核验项单列为 visual_pending_items，不阻断正式问题清单，报告中如实说明有图片待核验。仅在 enable_visual=true 时生效。",
                            "default": "block",
                        },
                    },
                    "required": ["dataset_path"],
                },
            },
            version="0.4.0",
            requires_context=True,
        )

    async def execute(
        self,
        context=None,
        dataset_path: str = "",
        output_dir: Optional[str] = None,
        evidence_level: str = "summary",
        enable_visual: bool = False,
        enable_non_visual: bool = True,
        visual_rule_id: Optional[str] = None,
        visual_pending_policy: str = "block",
        **_: Any,
    ) -> Dict[str, Any]:
        if not dataset_path:
            return _standard_failure(self.name, "请提供 dataset_path。", "missing_dataset_path")
        try:
            requested_dataset_path = Path(dataset_path)
            resolved_dataset_path = _resolve_dataset_path(requested_dataset_path)
            # 规范（query-tool-development §4）：latest 别名回退到"全库最新"是猜测式换条件，
            # 保留该便利行为但必须在结果里声明实际用了哪份数据
            dataset_substitution = None
            if resolved_dataset_path != requested_dataset_path.resolve() and resolved_dataset_path.exists():
                dataset_substitution = {
                    "requested": str(requested_dataset_path),
                    "resolved": str(resolved_dataset_path),
                    "resolved_mtime": datetime.fromtimestamp(
                        resolved_dataset_path.stat().st_mtime
                    ).isoformat(),
                }
            if not resolved_dataset_path.exists():
                return _standard_failure(
                    self.name,
                    f"数据集文件不存在：{dataset_path}。请使用 ops_audit_fetch_dataset 返回的 data.dataset_path 原值。",
                    "dataset_path_not_found",
                    {
                        "dataset_path": dataset_path,
                        "latest_dataset_path": str(_latest_dataset_path())
                        if _latest_dataset_path()
                        else None,
                    },
                )
            visual_enabled = _coerce_bool(enable_visual, default=False)
            non_visual_enabled = _coerce_bool(enable_non_visual, default=True)
            pending_policy = str(visual_pending_policy or "block").strip().lower()
            if pending_policy not in VISUAL_PENDING_POLICIES:
                return _standard_failure(
                    self.name,
                    f"visual_pending_policy 只支持 {'/'.join(VISUAL_PENDING_POLICIES)}。",
                    "invalid_visual_pending_policy",
                )
            effective_output_dir = _effective_audit_output_dir(context, output_dir)
            from app.services.model_trajectory import current_trajectory_ref

            scheduled = getattr(context, "scheduled_task_context", None) or {}
            executor = getattr(context, "tool_executor", None)
            trace = current_trajectory_ref() or {}
            source_execution = {
                "session_id": getattr(context, "session_id", None),
                "run_id": getattr(executor, "resource_run_id", None) or trace.get("run_id"),
                "root_session_id": trace.get("root_session_id"),
                "task_id": scheduled.get("task_id"), "execution_id": scheduled.get("execution_id"),
                "enable_non_visual": non_visual_enabled, "enable_visual": visual_enabled,
            }
            result = await asyncio.to_thread(
                _run_ops_audit_rules_with_lock,
                resolved_dataset_path,
                output_dir=effective_output_dir,
                evidence_level=evidence_level,
                enable_visual=visual_enabled,
                enable_non_visual=non_visual_enabled,
                visual_rule_id=str(visual_rule_id).strip() if visual_rule_id else None,
                visual_pending_policy=pending_policy,
                source_execution=source_execution,
            )
            if context and hasattr(context, "save_data"):
                result["file_path"] = context.save_data(
                    data=[_context_summary_record(result)],
                    schema="ops_audit_rule_summary",
                    metadata={"tool": self.name, "dataset_path": str(resolved_dataset_path)},
                )
                report_context = _report_context_payload(result)
                if report_context is not None:
                    result["report_context_path"] = context.save_data(
                        data=report_context,
                        schema="ops_audit_report_context",
                        metadata={
                            "tool": self.name,
                            "source_report_input_path": result.get("report_input_path"),
                        },
                    )
            summary_text = self._summary_text(result)
            envelope = _standard_success(self.name, summary_text, result)
            # 视觉链路预检失败时整批图片未审核：必须 partial 并写明原因，
            # 不能让"未审核"被读成"图片无问题"。
            visual_stats = (result.get("audit_info") or {}).get("visual_stats") or {}
            if visual_enabled and visual_stats.get("status") == "skipped":
                envelope["status"] = "partial"
                visual_note = (
                    f"图片视觉审核未执行（{visual_stats.get('skip_reason')}："
                    f"{visual_stats.get('skip_error')}），涉及 {visual_stats.get('skipped_order_count')} 单，"
                    "这些工单的图片问题不在本次结论内。"
                )
                if visual_stats.get("executed_task_count"):
                    visual_note += (
                        f"其中 {visual_stats.get('executed_task_count')} 个多点曲线归档任务仍已执行，"
                        "曲线原图照常附入报告。"
                    )
                envelope["summary"] = summary_text + "；" + visual_note
                envelope["metadata"]["visual_review_status"] = "skipped"
            if dataset_substitution:
                result["dataset_substitution"] = dataset_substitution
                envelope["summary"] += (
                    f"（注意：数据集按 latest 别名解析为 {dataset_substitution['resolved']}，"
                    f"修改时间 {dataset_substitution['resolved_mtime']}）"
                )
            result["summary_text"] = envelope["summary"]
            return envelope
        except Exception as exc:
            logger.error("ops_audit_run_rules_failed", error=str(exc), exc_info=True)
            return _standard_failure(
                self.name,
                f"工单确定性规则执行失败: {sanitize_error_text(exc)}",
                sanitize_error_text(exc),
            )

    def _summary_text(self, result: Dict[str, Any]) -> str:
        levels = result.get("summary", {}).get("audit_level_counts", {})
        top_rules = result.get("summary", {}).get("top_rules", [])[:5]
        business = result.get("business_review", {})
        no_form_count = result.get("summary", {}).get("form_data_missing_order_count", 0)
        no_form_text = (
            f"其中 {no_form_count} 单无任何RF表单数据（FORM_DATA_MISSING，表单类规则无法审核，需核实填报或数据同步）。"
            if no_form_count
            else ""
        )
        visual_stats = (result.get("audit_info") or {}).get("visual_stats") or {}
        if not result.get("enable_visual", True):
            visual_text = "图片视觉审核已关闭"
        elif visual_stats.get("status") == "skipped":
            visual_text = "图片视觉审核未执行（预检失败）"
        elif visual_stats:
            real_calls = int(visual_stats.get("calls") or 0) - sum(
                int(value) for value in (visual_stats.get("cache_hits") or {}).values()
            )
            visual_text = (
                f"图片视觉审核已执行：识别任务 {visual_stats.get('task_count', 0)} 个，"
                f"实际调用模型 {real_calls} 次，失败 {visual_stats.get('calls', 0) - visual_stats.get('success', 0)} 次"
            )
        else:
            visual_text = "图片视觉审核已执行"
        visual_pending_text = (
            f"图片待核验 {result.get('visual_pending_count', 0)} 条（单列，不阻断报告）。"
            if result.get("visual_pending_policy") == "separate"
            else ""
        )
        curve_count = int(
            ((result.get("audit_info") or {}).get("visual_stats") or {}).get("curve_attachment_count") or 0
        )
        curve_text = (
            f"多点校准曲线原图 {curve_count} 张（只附原图，不做曲线识别）。" if curve_count else ""
        )
        non_visual_text = (
            "非视觉规则已执行"
            if result.get("enable_non_visual", True)
            else "非视觉规则已关闭"
        )
        level_text = "，".join(f"{key}{value}条" for key, value in levels.items())
        rule_text = "，".join(f"{rule_id}({count})" for rule_id, count in top_rules)
        return (
            f"{non_visual_text}，{visual_text}。分类分布：{level_text}。{no_form_text}"
            f"备注语义候选 {result.get('semantic_candidate_count', 0)} 条。"
            f"备注语义复核结果 {result.get('semantic_review_result_count', 0)} 条（仅用于闭环说明辅助定性）。"
            f"备注语义复核任务 {result.get('semantic_review_task_count', 0)} 条。"
            f"最终问题清单 {result.get('final_issue_count', 0)} 条，"
            f"涉及工单 {result.get('final_affected_order_count', 0)} 条。"
            f"报告问题 {result.get('report_issue_count', 0)} 条，"
            f"待人工核验 {result.get('pending_review_count', 0)} 条。{visual_pending_text}{curve_text}"
            f"确定问题 {len(business.get('confirmed_issues', []))} 类，"
            f"待确认问题 {len(business.get('candidate_issues', []))} 类。"
            f"附件清单问题 {result.get('attachment_issue_count', 0)} 条，"
            f"附件复核候选 {result.get('attachment_review_candidate_count', 0)} 条。"
            f"高频规则：{rule_text}。结果文件："
            f"dataset={result.get('dataset_path')}；"
            f"audit={result.get('audit_result_path')}；"
            f"semantic_candidates={result.get('semantic_candidates_path')}；"
            f"semantic_tasks={result.get('semantic_review_tasks_path')}；"
            f"semantic_results={result.get('semantic_review_results_path')}；"
            f"final_issue_list={result.get('final_issue_list_path')}；"
            f"report_input={result.get('report_input_path')}；"
            f"report_ready={result.get('report_ready')}"
        )


def _coerce_bool(value: Any, *, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in {"false", "0", "no", "off", "disabled", "关闭", "否"}:
        return False
    if text in {"true", "1", "yes", "on", "enabled", "开启", "是"}:
        return True
    return default


class OpsAuditInspectTool(LLMTool):
    """Inspect rules, audit records, samples, and semantic candidates."""

    def __init__(self) -> None:
        super().__init__(
            name="ops_audit_inspect",
            description="Inspect work order audit rules and existing audit outputs for conversation and calibration.",
            category=ToolCategory.ANALYSIS,
            function_schema={
                "name": "ops_audit_inspect",
                "description": "查看确定性规则目录、抽样命中问题、查看单个工单证据或获取语义审核候选。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "mode": {
                            "type": "string",
                            "enum": [
                                "rules",
                                "order",
                                "sample_rule",
                                "risk",
                                "semantic_candidates",
                                "semantic_review_results",
                                "review_samples",
                            ],
                            "description": "查看模式。",
                        },
                        "audit_result_path": {
                            "type": "string",
                            "description": "审核结果JSON路径；rules模式不需要。",
                        },
                        "dataset_path": {
                            "type": "string",
                            "description": "可选：原始数据集JSON路径，用于返回主表/流程/RF证据。",
                        },
                        "working_order_code": {
                            "type": "string",
                            "description": "order模式使用的工单编号。",
                        },
                        "rule_id": {
                            "type": "string",
                            "description": "sample_rule模式使用的规则ID。",
                        },
                        "risk_level": {
                            "type": "string",
                            "description": "risk模式使用的风险等级，如 高风险/需补正。",
                        },
                        "limit": {"type": "integer", "description": "返回条数，默认10，最大50。"},
                    },
                    "required": ["mode"],
                },
            },
            version="0.2.0",
            requires_context=True,
        )

    async def execute(
        self,
        context=None,
        mode: str = "rules",
        audit_result_path: Optional[str] = None,
        dataset_path: Optional[str] = None,
        working_order_code: Optional[str] = None,
        rule_id: Optional[str] = None,
        risk_level: Optional[str] = None,
        limit: int = 10,
        **_: Any,
    ) -> Dict[str, Any]:
        try:
            if mode == "rules":
                result = list_ops_audit_rules()
            else:
                if not audit_result_path:
                    return _standard_failure(
                        self.name, "该模式需要 audit_result_path。", "missing_audit_result_path"
                    )
                result = inspect_ops_audit(
                    resolve_agent_path(audit_result_path),
                    dataset_path=resolve_agent_path(dataset_path) if dataset_path else None,
                    mode=mode,
                    working_order_code=working_order_code,
                    rule_id=rule_id,
                    risk_level=risk_level,
                    limit=max(1, min(int(limit or 10), 50)),
                )
            summary_text = self._summary_text(mode, result)
            result["summary_text"] = summary_text
            return _standard_success(self.name, summary_text, result)
        except Exception as exc:
            logger.error("ops_audit_inspect_failed", error=str(exc), exc_info=True)
            return _standard_failure(
                self.name,
                f"工单审核结果查看失败: {sanitize_error_text(exc)}",
                sanitize_error_text(exc),
            )

    def _summary_text(self, mode: str, result: Dict[str, Any]) -> str:
        if mode == "rules":
            return f"当前确定性规则 {result.get('rule_count', 0)} 条，可用于规则解释和口径校准。"
        if mode == "semantic_candidates":
            return f"已返回 {result.get('count', 0)} 条备注语义复核候选；候选不是最终结论，需结合闭环说明复核。"
        if mode == "semantic_review_results":
            return f"已返回 {result.get('count', 0)} 条备注语义复核结果；最终报告以 final_issue_list 为准。"
        if mode == "review_samples":
            return f"已返回 {result.get('count', 0)} 条抽样复核证据，可用于校准规则口径和最终结论。"
        return f"已返回 {result.get('count', 0)} 条 {mode} 检查结果。"


async def ops_audit_fetch_dataset(context=None, **kwargs: Any) -> Dict[str, Any]:
    """Function export for callers that invoke the audit tool directly."""
    return await OpsAuditFetchDatasetTool().execute(context=context, **kwargs)


async def ops_audit_run_rules(context=None, **kwargs: Any) -> Dict[str, Any]:
    """Function export for callers that invoke the audit tool directly."""
    return await OpsAuditRunRulesTool().execute(context=context, **kwargs)


async def ops_audit_inspect(context=None, **kwargs: Any) -> Dict[str, Any]:
    """Function export for callers that invoke the audit tool directly."""
    return await OpsAuditInspectTool().execute(context=context, **kwargs)


__all__ = [
    "OpsAuditFetchDatasetTool",
    "OpsAuditRunRulesTool",
    "OpsAuditInspectTool",
    "ops_audit_fetch_dataset",
    "ops_audit_run_rules",
    "ops_audit_inspect",
]

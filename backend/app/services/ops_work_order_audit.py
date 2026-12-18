"""工单审核服务入口。取数、规则执行和结果检查由 ops_audit 模块负责。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from app.services.ops_work_order_audit_engine import (
    OUTPUT_DIR,
)
from app.services.ops_audit.dataset_fetcher import (
    DatasetFetchRequest,
    _dataset_coverage,
    fetch_ops_audit_dataset as modular_fetch_ops_audit_dataset,
)
from app.services.ops_audit.rule_engine import (
    inspect_rule_engine,
    list_rule_catalog as modular_list_rule_catalog,
    run_rule_engine as modular_run_rule_engine,
)

RULE_CATALOG = modular_list_rule_catalog().get("rules", [])


@dataclass
class OpsWorkOrderAuditConfig:
    """Configuration for a deterministic work order audit run."""

    limit: int = 200
    order_statuses: Optional[list[str]] = (
        None  # 工单状态列表，支持 Finish/Doing/Wait/Invalid，不填默认查所有状态工单
    )
    create_time_start: Optional[str] = None
    create_time_end: Optional[str] = None
    finish_time_start: Optional[str] = None
    finish_time_end: Optional[str] = None
    audit_window_preset: Optional[str] = "weekly_created"
    station_ids: Optional[list[str]] = None
    operation_units: Optional[list[str]] = None
    order_types: Optional[list[str]] = None
    maintenance_types: Optional[list[str]] = None
    working_order_codes: Optional[list[str]] = None
    output_dir: Optional[Path] = None
    input_dataset_path: Optional[Path] = None
    evidence_level: str = "summary"
    enable_visual: bool = True
    enable_non_visual: bool = True
    visual_rule_id: Optional[str] = None
    persist_dataset: bool = True
    persist_outputs: bool = True


def list_ops_audit_rules() -> dict[str, Any]:
    """Return deterministic rule metadata for discussion and calibration."""

    result = modular_list_rule_catalog()
    result["calibration_notes"] = [
        "RF_AUDITOR_EMPTY 是否计为问题，需要按当前业务流程确认。",
        "MAIN_CONTENT_EMPTY 若 RF 表单完整，可考虑从中风险降为提示。",
    ]
    return result


def fetch_ops_audit_dataset(config: Optional[OpsWorkOrderAuditConfig] = None) -> dict[str, Any]:
    """Fetch and persist the aligned dataset without running audit rules."""
    config = config or OpsWorkOrderAuditConfig()
    request = DatasetFetchRequest(
        limit=config.limit,
        order_statuses=config.order_statuses,
        create_time_start=config.create_time_start,
        create_time_end=config.create_time_end,
        finish_time_start=config.finish_time_start,
        finish_time_end=config.finish_time_end,
        audit_window_preset=config.audit_window_preset,
        station_ids=config.station_ids,
        operation_units=config.operation_units,
        order_types=config.order_types,
        maintenance_types=config.maintenance_types,
        working_order_codes=config.working_order_codes,
        evidence_level=config.evidence_level,
        output_dir=config.output_dir,
        persist_dataset=config.persist_dataset,
    )
    return modular_fetch_ops_audit_dataset(request)


def run_ops_audit_rules(
    dataset_path: Path,
    output_dir: Optional[Path] = None,
    *,
    persist_outputs: bool = True,
    evidence_level: str = "summary",
    enable_visual: bool = True,
    enable_non_visual: bool = True,
    visual_rule_id: Optional[str] = None,
    visual_pending_policy: str = "block",
    source_execution: dict | None = None,
) -> dict[str, Any]:
    """Run audit rules against an existing dataset and assemble final issues."""
    resolved_dataset_path = dataset_path.resolve()
    dataset = json.loads(resolved_dataset_path.read_text(encoding="utf-8"))
    result = modular_run_rule_engine(
        dataset,
        output_dir=output_dir or resolved_dataset_path.parent,
        persist_outputs=persist_outputs,
        evidence_level=evidence_level,
        enable_visual=enable_visual,
        enable_non_visual=enable_non_visual,
        visual_rule_id=visual_rule_id,
        visual_pending_policy=visual_pending_policy,
        source_execution=source_execution,
    )
    result["dataset_path"] = str(resolved_dataset_path)
    result["calibration_questions"] = [
        "RF 表单审批人为空是否在当前业务流程中必须判为问题，还是仅作为提示？",
        "巡检类工单主表内容为空但 RF 表完整时，是否应降低风险等级？",
        "缺少 Review 是否对全部 Check/SupCheck 生效，还是只对部分维护类型生效？",
        "流程备注为空是否直接判不规范，还是交给语义审核结合 RF 表和附件判断？",
    ]
    return result


def inspect_ops_audit(
    audit_result_path: Path,
    *,
    dataset_path: Optional[Path] = None,
    mode: str = "sample_rule",
    working_order_code: Optional[str] = None,
    rule_id: Optional[str] = None,
    risk_level: Optional[str] = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Inspect existing audit output for conversation and calibration."""
    return inspect_rule_engine(
        audit_result_path,
        dataset_path=dataset_path,
        mode=mode,
        working_order_code=working_order_code,
        rule_id=rule_id,
        risk_level=risk_level,
        limit=limit,
    )


def run_ops_work_order_deterministic_audit(
    config: Optional[OpsWorkOrderAuditConfig] = None,
) -> dict[str, Any]:
    """Run the complete deterministic audit chain.

    Chain:
    1. load/fetch recent finished work orders and related records
    2. execute deterministic rules
    3. build semantic audit candidates
    4. persist dataset, audit JSON, candidates JSON, and markdown report
    """

    config = config or OpsWorkOrderAuditConfig()
    fetch_result = None
    if config.input_dataset_path:
        dataset_path = config.input_dataset_path.resolve()
    else:
        fetch_result = fetch_ops_audit_dataset(config)
        dataset_path = Path(fetch_result["dataset_path"])

    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    result = modular_run_rule_engine(
        dataset,
        output_dir=config.output_dir or OUTPUT_DIR,
        persist_outputs=config.persist_outputs,
        evidence_level="summary",
        enable_visual=config.enable_visual,
        enable_non_visual=config.enable_non_visual,
        visual_rule_id=config.visual_rule_id,
    )
    result["generated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if fetch_result is None:
        result["coverage"] = _dataset_coverage(dataset)
    else:
        result["audit_window"] = fetch_result.get("audit_window")
        result["coverage"] = fetch_result.get("coverage")
    result["paths"] = {
        "output_dir": str((config.output_dir or OUTPUT_DIR).resolve()),
        "dataset": str(dataset_path),
        "audit_json": result.get("audit_result_path"),
        "semantic_candidates": result.get("semantic_candidates_path"),
        "semantic_review_tasks": result.get("semantic_review_tasks_path"),
    }
    if fetch_result is not None:
        result["paths"]["report_input"] = result.get("report_input_path")
    return result

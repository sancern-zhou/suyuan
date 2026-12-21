"""Dataset extraction helpers for operations work order audits."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from app.services.ops_audit.audit_window import calculate_weekly_created_window
from app.services.ops_audit.config import load_audit_window_config
from app.services.ops_audit.evidence_builder import build_dataset_evidence, build_summary_evidence
import structlog

from app.services.ops_work_order_audit_engine import (
    OUTPUT_DIR,
    SUP_AUDIT_ORDER_TYPES,
    WorkOrderDatasetFilter,
    _clean_values,
    fetch_dataset,
)


logger = structlog.get_logger()

# 审核数据源模式（直查改造 6.3；2026-12-01 物理清理后 local 模式移除——
# 本地原始表单副本已 drop，本地取数实现一并删除，回滚改为恢复 Git 后
# 从源库 --full 全量重建）：
#   hybrid（默认） 源库事实 + 本地统一维度（dim_station/dim_device 元数据解析），
#                  operation_units 先经本地维度解析为站点集合；
#                  失败显式报告进覆盖缺口，不互退。
#   source         纯源库直查（站点/设备元数据也查源库）。
_AUDIT_DATA_SOURCE_MODES = {"source", "hybrid"}


def _audit_data_source_mode() -> str:
    value = os.getenv("OPS_AUDIT_DATA_SOURCE", "hybrid").strip().lower()
    if value not in _AUDIT_DATA_SOURCE_MODES:
        raise ValueError(
            f"OPS_AUDIT_DATA_SOURCE 非法值 {value!r}（可选 source | hybrid；"
            "local 模式已随本地副本物理清理移除）"
        )
    return value


@dataclass
class DatasetFetchRequest:
    """Request parameters for a work order dataset fetch."""

    limit: int = 200
    order_statuses: list[str] | None = None
    create_time_start: str | None = None
    create_time_end: str | None = None
    finish_time_start: str | None = None
    finish_time_end: str | None = None
    audit_window_preset: str | None = "weekly_created"
    station_ids: list[str] | None = None
    operation_units: list[str] | None = None
    order_types: list[str] | None = None
    maintenance_types: list[str] | None = None
    working_order_codes: list[str] | None = None
    evidence_level: str = "summary"
    output_dir: Path | None = None
    persist_dataset: bool = True
    # 证据包执行 ID（6.4）：缺省自动生成；定时任务可传任务执行 ID 关联
    execution_id: str | None = None


def _fetch_dataset_with_source(filter_config: WorkOrderDatasetFilter) -> dict[str, Any]:
    """按 OPS_AUDIT_DATA_SOURCE 分发取数（hybrid 默认）。

    hybrid/source 模式下本地副本与源库互不回退（6.3.8）：源库失败是显式错误，
    不得静默改查本地副本。
    """
    mode = _audit_data_source_mode()
    if mode == "hybrid":
        dataset = fetch_dataset_hybrid(filter_config)
        logger.info("ops_audit_dataset_source", source="hybrid",
                    orders=len(dataset.get("orders", [])),
                    coverage_status=(dataset.get("coverage") or {}).get("status"))
        return dataset
    dataset = fetch_dataset(filter_config)
    logger.info("ops_audit_dataset_source", source="source",
                orders=len(dataset.get("orders", [])))
    return dataset


def fetch_dataset_hybrid(filter_config: WorkOrderDatasetFilter) -> dict[str, Any]:
    """hybrid 取数：源库事实 + 本地统一维度（直查改造 6.3）。

    - operation_units 先经本地 dim_station 解析为站点集合再查源库；
      解析零命中显式失败（空跑审核比报错更危险），部分命中随批次返回缺口；
    - 站点/设备元数据走本地 dim_station/dim_device；
    - 原始事实（工单/流程/附件/表单/任务项）全部源库直查。
    """
    from app.services.ops_audit.hybrid_dims import resolve_operation_units_to_stations

    units = _clean_values(filter_config.operation_units)
    station_ids = _clean_values(filter_config.station_ids)
    requested_order_types = _clean_values(filter_config.order_types)
    sup_mode = bool(requested_order_types) and (
        set(requested_order_types) <= set(SUP_AUDIT_ORDER_TYPES)
    )

    unit_resolution: dict[str, Any] | None = None
    if units:
        unit_resolution = resolve_operation_units_to_stations(units)
        resolved = unit_resolution.get("station_ids") or []
        if not resolved:
            raise ValueError(
                f"运维单位解析零命中：{units} 在本地统一站点目录中无匹配站点，"
                "批次中止；请核对单位名称或先补充统一站点目录"
            )
        # 与显式站点过滤取并集（两者语义都是范围缩小）
        filter_config.station_ids = sorted(set(resolved) | set(station_ids))
        # 单位已解析为站点集合：清空单位过滤再下传。fetch_dataset 的守卫只拦
        # "未解析"的单位名，不清空会把已解析的批次一并拦下；单位名与解析
        # 缺口仍经下方 query_info / coverage 回传。
        filter_config.operation_units = None

    dataset = fetch_dataset(filter_config, sup_mode=sup_mode, dims_source="local")
    dataset["query_info"]["data_source_mode"] = "hybrid"
    dataset["query_info"]["operation_units"] = units or None
    if unit_resolution is not None:
        summary_block = {
            "unit_matches": unit_resolution.get("unit_matches", {}),
            "unmatched_units": unit_resolution.get("unmatched_units", []),
            "coverage_status": unit_resolution.get("coverage_status"),
        }
        dataset["query_info"]["operation_units_resolution"] = summary_block
        coverage = dataset.setdefault("coverage", {})
        coverage["operation_units_resolution"] = summary_block
        if summary_block["unmatched_units"]:
            coverage["unit_resolution_gap"] = (
                "以下运维单位在统一站点目录中零命中，其站点未纳入本次审核范围："
                + "、".join(summary_block["unmatched_units"])
            )
    return dataset


def fetch_ops_audit_dataset(request: DatasetFetchRequest) -> dict[str, Any]:
    """Fetch a dataset using creation-time centric audit windows."""

    request = _apply_window_defaults(request)
    limit = max(1, min(int(request.limit or 200), 3000))
    dataset = _fetch_dataset_with_source(WorkOrderDatasetFilter(
        limit=limit,
        order_statuses=request.order_statuses,
        create_time_start=request.create_time_start,
        create_time_end=request.create_time_end,
        finish_time_start=request.finish_time_start,
        finish_time_end=request.finish_time_end,
        station_ids=request.station_ids,
        operation_units=request.operation_units,
        order_types=request.order_types,
        maintenance_types=request.maintenance_types,
        working_order_codes=request.working_order_codes,
    ))
    order_limit_reached = limit <= len(dataset.get("orders") or [])
    if order_limit_reached:
        # 结果条数触及单次上限：如实标记可能截断，不允许覆盖状态继续报 complete 掩盖。
        gap = (
            f"取数达到单次上限 {limit} 条，结果可能不完整；请提高 limit 重新取数，"
            "或核对窗口内工单总量后再出报告。"
        )
        coverage = dataset.setdefault("coverage", {})
        coverage["order_limit_reached"] = True
        coverage["order_limit_gap"] = gap

    output_dir = (request.output_dir or OUTPUT_DIR).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    dataset_path = output_dir / "latest_finished_work_orders_dataset.json"
    evidence_info: dict[str, Any] | None = None
    if request.persist_dataset:
        dataset_path.write_text(
            json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        # 不可变证据包（直查改造 6.4）：按执行隔离持久化到数据 registry，
        # 用于复核"当时看到了什么"；latest_finished_*.json 仅作兼容指针。
        evidence_info = _write_evidence_package(dataset, request)

    summary = _build_dataset_summary(dataset)
    evidence = build_dataset_evidence(dataset, evidence_level=request.evidence_level)
    return {
        "success": True,
        "dataset_path": str(dataset_path),
        "query_info": dataset.get("query_info", {}),
        "audit_window": _current_audit_window(request),
        "coverage": {**_dataset_coverage(dataset), "order_limit_reached": order_limit_reached},
        "data_coverage": dataset.get("coverage", {}),
        "evidence_package": evidence_info,
        "summary": summary,
        "evidence": evidence,
        "sample_orders": dataset.get("orders", [])[:8],
    }


_EVIDENCE_SOURCE_LABEL = "Operation_SC_GD（源库逻辑名，凭据不入证据）"


def _write_evidence_package(dataset: dict[str, Any], request: DatasetFetchRequest) -> dict[str, Any] | None:
    """按执行写不可变证据包：<DATA_REGISTRY_DIR>/ops_audit/evidence/<execution_id>/。

    manifest 记录执行身份、契约指纹、查询范围与逐表覆盖；source_dataset.json 是
    全量原始取数；coverage.json 是覆盖状态。同执行重复调用不覆盖既有目录（返回
    既有包信息），历史执行永不改写。
    """
    try:
        from config.settings import Settings
        registry_dir = str(Settings().data_registry_dir or "").strip()
    except Exception as exc:  # noqa: BLE001
        logger.warning("ops_audit_evidence_registry_unavailable", error=str(exc))
        return None
    if not registry_dir:
        logger.warning("ops_audit_evidence_registry_unconfigured")
        return None

    execution_id = (request.execution_id or "").strip() or (
        f"{datetime.now():%Y%m%d%H%M%S}-{uuid.uuid4().hex[:8]}"
    )
    evidence_root = Path(registry_dir) / "ops_audit" / "evidence"
    evidence_dir = evidence_root / execution_id
    manifest_path = evidence_dir / "manifest.json"
    if manifest_path.is_file():
        # 同执行 ID 已有证据包：不覆盖，返回既有包（幂等）
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        return {
            "execution_id": execution_id,
            "dir": str(evidence_dir),
            "manifest_path": str(manifest_path),
            "reused": True,
            "dataset_path": existing.get("artifacts", {}).get("source_dataset"),
        }
    evidence_dir.mkdir(parents=True, exist_ok=True)

    source_path = evidence_dir / "source_dataset.json"
    coverage_path = evidence_dir / "coverage.json"
    source_payload = json.dumps(dataset, ensure_ascii=False, indent=2)
    source_path.write_text(source_payload, encoding="utf-8")
    coverage_path.write_text(
        json.dumps(dataset.get("coverage", {}), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    contract_fingerprint = ""
    try:
        from app.utils.path_config import resolve_agent_path

        policy_path = Path(resolve_agent_path(
            "projects/guangdong/data-ops/sync/generated/access_policy.json"
        ))
        if policy_path.is_file():
            contract_fingerprint = hashlib.sha256(
                policy_path.read_bytes()
            ).hexdigest()[:16]
    except Exception:  # noqa: BLE001
        contract_fingerprint = ""

    manifest = {
        "schema_version": "ops_audit_evidence.v1",
        "execution_id": execution_id,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "data_source_mode": (dataset.get("query_info") or {}).get(
            "data_source_mode", _audit_data_source_mode()),
        "source_label": _EVIDENCE_SOURCE_LABEL,
        "contract_fingerprint_sha256_16": contract_fingerprint,
        "query_filter": (dataset.get("query_info") or {}).get("order_filter", {}),
        "operation_units_resolution": (dataset.get("query_info") or {}).get(
            "operation_units_resolution"),
        "order_count": len(dataset.get("orders", [])),
        "coverage": {
            "status": (dataset.get("coverage") or {}).get("status"),
            "failed_tables": (dataset.get("coverage") or {}).get("failed_tables", []),
            "empty_tables": (dataset.get("coverage") or {}).get("empty_tables", []),
        },
        "source_dataset_sha256": hashlib.sha256(
            source_payload.encode("utf-8")
        ).hexdigest(),
        "artifacts": {
            "source_dataset": str(source_path),
            "coverage": str(coverage_path),
        },
        "audit_result": str(evidence_dir / "audit_result.json"),
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    # 最新证据指针：可覆盖，历史执行目录不可覆盖
    (evidence_root / "latest_evidence.json").write_text(
        json.dumps({
            "execution_id": execution_id,
            "dir": str(evidence_dir),
            "generated_at": manifest["generated_at"],
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    dataset["evidence"] = {
        "execution_id": execution_id,
        "dir": str(evidence_dir),
    }
    return {
        "execution_id": execution_id,
        "dir": str(evidence_dir),
        "manifest_path": str(manifest_path),
        "reused": False,
        "dataset_path": str(source_path),
    }


def _apply_window_defaults(request: DatasetFetchRequest) -> DatasetFetchRequest:
    has_explicit_time = any(
        [
            request.create_time_start,
            request.create_time_end,
            request.finish_time_start,
            request.finish_time_end,
            request.working_order_codes,
        ]
    )
    preset = (request.audit_window_preset or "").strip().lower()
    if preset in {"", "none", "off", "disabled"} or has_explicit_time:
        return request
    if preset != "weekly_created":
        raise ValueError(f"不支持的审核窗口预设：{request.audit_window_preset}")
    # 周窗口覆盖一整周的工单量（广东常规站一周 400~700 单）：默认单次上限 200 是按日口径定的，
    # 会把周审核静默截断（2026-12-21 组分站周审核实测 398 单只取到 200，覆盖状态仍报 complete）。
    # 周审核把有效上限提到 1000，仍受 3000 硬上限约束；显式传入的更大 limit 不被压小。
    request.limit = max(int(request.limit or 200), 1000)

    window_config = load_audit_window_config().get("audit_window", {})
    anchor_weekday = _weekday_index(window_config.get("anchor_weekday", "Monday"))
    finish_start_offset = window_config.get("finish_start_offset_days")
    finish_end_offset = window_config.get("finish_end_offset_days")
    window = calculate_weekly_created_window(
        timezone=str(window_config.get("timezone") or "Asia/Shanghai"),
        anchor_weekday=anchor_weekday,
        created_start_offset_days=int(window_config.get("created_start_offset_days", 14)),
        created_end_offset_days=int(window_config.get("created_end_offset_days", 7)),
        order_statuses=list(window_config.get("order_statuses", ["Finish"])),
        finish_start_offset_days=(
            int(finish_start_offset) if finish_start_offset is not None else None
        ),
        finish_end_offset_days=(
            int(finish_end_offset) if finish_end_offset is not None else None
        ),
        merge_month_end=bool(window_config.get("merge_month_end", True)),
    )
    request.create_time_start = window.create_time_start
    request.create_time_end = window.create_time_end
    if window.finish_time_start:
        request.finish_time_start = window.finish_time_start
    if window.finish_time_end:
        request.finish_time_end = window.finish_time_end
    if not request.order_statuses:
        request.order_statuses = window.order_statuses
    return request


def _current_audit_window(request: DatasetFetchRequest) -> dict[str, Any] | None:
    if not request.create_time_start and not request.create_time_end:
        return None
    return {
        "preset": request.audit_window_preset,
        "create_time_start": request.create_time_start,
        "create_time_end": request.create_time_end,
        "finish_time_start": request.finish_time_start,
        "finish_time_end": request.finish_time_end,
        "order_statuses": request.order_statuses,
    }


def _weekday_index(name: Any) -> int:
    value = str(name or "").strip().lower()
    weekdays = {
        "monday": 0,
        "tuesday": 1,
        "wednesday": 2,
        "thursday": 3,
        "friday": 4,
        "saturday": 5,
        "sunday": 6,
    }
    return weekdays.get(value, 0)


def _build_dataset_summary(dataset: dict[str, Any]) -> dict[str, Any]:
    orders = dataset.get("orders", [])
    details = dataset.get("details", [])
    attachments = dataset.get("attachments", [])
    wo_commonfile = dataset.get("wo_commonfile", [])
    devices = dataset.get("devices", [])
    device_history = dataset.get("device_history") or {}
    rf_forms = dataset.get("rf_forms", {})
    rf_table_counts = {
        table: len([row for row in rows if not row.get("_query_error")])
        for table, rows in rf_forms.items()
        if any(not row.get("_query_error") for row in rows)
    }
    order_type_counts = _count_field(orders, "DDWORKINGORDERTYPE")
    maintenance_type_counts = _count_field(orders, "MAINTENANCETYPE")
    return {
        "order_count": len(orders),
        "detail_count": len(details),
        "attachment_count": len(attachments),
        "wo_commonfile_count": len(wo_commonfile),
        "device_count": len(devices),
        "device_history_order_count": len(device_history.get("orders", [])),
        "rf_record_count": sum(rf_table_counts.values()),
        "order_type_counts": order_type_counts,
        "maintenance_type_counts": maintenance_type_counts,
        "rf_table_counts": rf_table_counts,
    }


def _dataset_coverage(dataset: dict[str, Any]) -> dict[str, Any]:
    orders = dataset.get("orders", [])
    create_times = sorted(str(order.get("CREATETIME")) for order in orders if order.get("CREATETIME"))
    finish_times = sorted(str(order.get("FINISHTIME")) for order in orders if order.get("FINISHTIME"))
    station_ids = {str(order.get("STATIONID")) for order in orders if order.get("STATIONID")}
    return {
        "query_info": dataset.get("query_info", {}),
        "actual_create_time_start": create_times[0] if create_times else None,
        "actual_create_time_end": create_times[-1] if create_times else None,
        "actual_finish_time_start": finish_times[0] if finish_times else None,
        "actual_finish_time_end": finish_times[-1] if finish_times else None,
        "station_count": len(station_ids),
        "station_sample": sorted(station_ids)[:20],
        "has_orders": bool(orders),
    }


def _count_field(records: list[dict[str, Any]], field: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for record in records:
        key = str(record.get(field) or "<空>")
        counts[key] = counts.get(key, 0) + 1
    return counts

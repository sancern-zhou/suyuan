#!/usr/bin/env python3
"""Fetch and audit recent finished operations work orders.

The script intentionally keeps the first pass deterministic: it only checks
field completeness, status/time consistency, workflow coverage, and obvious RF
form quality issues. Semantic judgement can consume the produced JSON later.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import Counter, defaultdict
from dataclasses import dataclass, asdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyodbc


ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from config.settings import Settings  # noqa: E402
from app.services.ops_audit.hybrid_dims import (  # noqa: E402
    discover_sup_source_form_tables,
    fetch_device_dims,
    fetch_station_dims,
)
from app.services.ops_audit.attachment_sources import (  # noqa: E402
    drop_mirrored_attachments,
    merge_attachment_records,
)
from app.services.ops_audit.config import (  # noqa: E402
    load_audit_history_profiles,
    load_brand_aliases,
    load_low_value_remarks,
    load_rf_field_profiles,
)
from app.services.ops_audit.models import Issue  # noqa: E402
from app.services.ops_audit.report_writer import write_report as modular_write_report  # noqa: E402
from app.services.ops_audit.rule_taxonomy import is_excluded_rule  # noqa: E402
from app.services.ops_audit.rules.device_history import merge_device_history  # noqa: E402
from app.services.ops_audit.rules.base import add_issue  # noqa: E402
from app.services.ops_audit.rules.attachment_rules import (  # noqa: E402
    attachment_review_candidate_rule_ids,
    check_attachment_requirements,
)
from app.services.ops_audit.rules.attachment_ocr_rules import (  # noqa: E402
    PM_MEMBRANE_VISUAL_RULE_TABLES,
    PM_TEMP_PRESSURE_VISUAL_RULE_TABLES,
    build_flow_visual_tasks,
    build_two_week_cleaning_photo_tasks,
    build_halfyear_station_photo_tasks,
    run_flow_visual_task,
)
from app.services.ops_audit.rules.multipoint_curve_visual_rules import (  # noqa: E402
    build_multipoint_curve_visual_tasks,
    run_multipoint_curve_visual_task,
)
from app.services.ops_audit.semantic.ocr_adapter import flow_visual_provider_summary  # noqa: E402
from app.services.ops_audit.rules.o3_transfer_quality_rules import check_o3_transfer_quality_values  # noqa: E402
from app.services.ops_audit.sup_station_geo import fill_missing_station_coordinates  # noqa: E402
from app.services.ops_audit.rules.o3_value_pass_xls_rules import (  # noqa: E402
    build_o3_upper_standard_history_conflicts,
    check_o3_value_pass_xls_values,
)
from app.services.ops_audit.rules.rf_abnormal_remark_rules import check_rf_abnormal_remarks  # noqa: E402
from app.services.ops_audit.rules.rf_calibration_date_rules import check_rf_calibration_dates  # noqa: E402
from app.services.ops_audit.rules.rf_enum_rules import check_rf_enum_values  # noqa: E402
from app.services.ops_audit.rules.rf_formula_rules import check_rf_formula_values  # noqa: E402
from app.services.ops_audit.rules.rf_humidity_rules import check_rf_environment_humidity_values  # noqa: E402
from app.services.ops_audit.rules.rf_multipoint_rules import check_rf_multipoint_values  # noqa: E402
from app.services.ops_audit.rules.rf_pm_pressure_rules import check_rf_pm_pressure_values  # noqa: E402
from app.services.ops_audit.rules.rf_position_rules import check_rf_field_positions  # noqa: E402
from app.services.ops_audit.rules.rf_range_rules import check_rf_range_values  # noqa: E402
from app.services.ops_audit.rules.rf_required_rules import check_rf_required_fields  # noqa: E402
from app.services.ops_audit.rules.rf_time_rules import check_rf_time_ranges  # noqa: E402
from app.services.ops_audit.rules.sup_form_rules import check_sup_form_rules  # noqa: E402
from app.services.ops_audit.rules.sup_attachment_rules import check_sup_attachment_rules  # noqa: E402
from app.services.ops_audit.rules.sup_watermark_rules import (  # noqa: E402
    build_sup_watermark_tasks,
    run_sup_watermark_task,
)
from app.services.ops_audit.rules.rf_unit_rules import check_rf_unit_values  # noqa: E402
from app.services.ops_audit.rules.rf_visibility_rules import check_rf_visibility_values  # noqa: E402
from app.services.ops_audit.rules.form_presence_rules import (  # noqa: E402
    FORM_COMPLETED_STATUSES,
    check_form_data_missing,
)
from app.services.ops_audit.rules.work_order_duration_rules import check_monthly_dynamic_calibration_duration  # noqa: E402
from app.services.ops_audit.scoring import (  # noqa: E402
    COMMON_PATTERN_ELIGIBLE_RULES,
    COMMON_PATTERN_MIN_AFFECTED_ORDERS,
    COMMON_PATTERN_ORDER_RATIO,
    CRITICAL_HARD_ERROR_RULES,
    HARD_ERROR_RULES,
    SEVERITY_PENALTY,
    apply_rule_pattern_assessment as modular_apply_rule_pattern_assessment,
    classify_rule_patterns as modular_classify_rule_patterns,
)
from app.services.ops_audit.semantic_candidates import build_semantic_candidates as modular_build_semantic_candidates  # noqa: E402
from app.services.ops_audit.semantic.reviewer import build_semantic_review_results as modular_build_semantic_review_results  # noqa: E402
from app.services.ops_audit.semantic.reviewer import build_semantic_review_tasks as modular_build_semantic_review_tasks  # noqa: E402
from app.utils.path_config import get_memory_dir  # noqa: E402


OUTPUT_DIR = get_memory_dir() / "ops" / "audit"
logger = logging.getLogger(__name__)

RF_TABLES = [
    # Only include RF tables that are keyed by WORKINGORDERCODE. Standalone
    # quality-control ledgers (qa_*) and obsolete/missing form tables must be
    # queried by their own business keys, not as work-order RF evidence.
    "RF_W_GASEOUSCHECK_CO",
    "RF_W_GASEOUSCHECK_NOX",
    "RF_W_GASEOUSCHECK_O3",
    "RF_W_GASEOUSCHECK_SO2",
    "RF_W_GrainCalibrationCheck_PM10",
    "RF_W_GrainCalibrationCheck_PM25",
    "RF_W_GrainCalibrationCheckAttach",
    "RF_W_INSPECTION",
    "RF_W_INSPECTIONSUMMARY",
    "RF_W_LONGOPTICALPATH",
    "RF_W_OTHERDEVICECHECK",
    "RF_W_PMCHECK",
    "RF_W_STANDARD_ALL",
    "RF_TW_CleanCuttingHead",
    "RF_TW_PmFlowCalibrate",
    "RF_TW_PmFlowCheck",
    "RF_M_GASEOUSCALICHECK",
    "RF_M_GASEOUSCALIDEVICECHECK",
    "RF_M_GASEOUSFLOWCHECK",
    "RF_M_MANUALCOMPARISON",
    "RF_M_MANUALCOMPARISONDETAIL",
    "RF_M_MEMBRANEWEIGHING",
    "RF_M_PMDEVICEMAINTAIN",
    "RF_M_STATIONDEVICEMAINTAIN",
    "RF_M_StationMaintainCheck",
    "RF_Q_GASEOUSMULTIPOINT_CO",
    "RF_Q_GASEOUSMULTIPOINT_NO2",
    "RF_Q_GASEOUSMULTIPOINT_O3",
    "RF_Q_GASEOUSMULTIPOINT_SO2",
    "RF_Q_GASEOUSPRECISION_CO",
    "RF_Q_GASEOUSPRECISION_NO2",
    "RF_Q_GASEOUSPRECISION_O3",
    "RF_Q_GASEOUSPRECISION_SO2",
    "RF_Q_GaseousFlowCheck",
    "RF_Q_LONGOPTICALPATH_NO2",
    "RF_Q_LONGOPTICALPATH_O3",
    "RF_Q_LONGOPTICALPATH_SO2",
    "RF_Q_PM10RUNSTATUSCHECK",
    "RF_Q_PM25RUNSTATUSCHECK",
    "RF_Q_PMPRESSURE",
    "RF_Q_STATIONDEVICECLEAN",
    "RF_Q_StationMaintainCheck",
    "RF_Y_DEVICECHANGE",
    "RF_Y_DEVICEREPAIR",
    "RF_Y_PreventiveMaintenance",
    "RF_SEC_INSPECTION",
    "RF_SEC_INSTRUMENTRECORD",
    "RF_SEC_MONITORINGCHECK",
    "RF_PM1MonitorInspection",
    "RF_BCMonitorInspection",
    "SEC_CHECKSCORE",
    "SEC_CHECKSCORE_SX",
    "SEC_CHECKSCORE_SXNEW",
    "Sup_RF_MonthNepheloMeterCheck",
    "Sup_RF_NepheloMeterCalibration",
    "RF_HY_EnvironmentHumidity",
    "RF_HY_GASEOUSCALIDEVICECHECK",
    "RF_HY_STATIONDEVICEMAINTAIN",
    "RF_HY_O3VALUEPASS",
    "RF_HY_VISIBILITYCALI",
    "RF_HY_NOXCONVERSIONRATE",
]

LOW_VALUE_REMARKS = load_low_value_remarks()
BRAND_ALIASES = load_brand_aliases()
RF_FIELD_PROFILES = load_rf_field_profiles()
AUDIT_HISTORY_PROFILE = load_audit_history_profiles()
EXCLUDED_AUDIT_ORDER_TYPES = {"SupCheck"}
# 组分站审核路径：请求类型全部落在该集合时，本地取数走 sup_rf_common 通用表单宽表
# （组分网表单不落主网 RF_W_* 分表），表单以 SUP_RF_COMMON 键进入 rf_forms 供通用规则消费。
SUP_AUDIT_ORDER_TYPES = frozenset({"SupCheck", "SupSECCheck"})
SUP_RF_COMMON_TABLE = "SUP_RF_COMMON"

# sup 表单头信息列家族（casefold -> 大写键）：本地小写列与源库原生大小写列
# 统一归一到大写键，通用规则按大写字段名匹配 profile 组；题目项列不归一，
# 保留原样（本地路径保留小写原样，源库路径保留原生大小写原样）。
_SUP_FORM_HEAD_FIELD_MAP = {
    name.casefold(): name
    for name in (
        "ID", "DETAILID", "WORKINGORDERCODE", "STATIONID", "STATIONCODE",
        "UNIQUECODE", "DEVICEID", "RULEITEMTAG", "POLLUTANTTYPE",
        "OPERATIONUNITID", "CHECKDATE", "DEVICEBRAND", "DEVICEMODEL",
        "DEVICECODE", "PREPAREUSERID", "PREPARETIME", "REVIEWUSERID",
        "REVIEWTIME", "AUDITUSERID", "AUDITTIME", "PROCESSTYPE",
        "CREATEUSERID", "CREATETIME", "UPDATEUSERID", "UPDATETIME",
    )
}


def normalize_sup_form_row(record: dict[str, Any]) -> dict[str, Any]:
    """sup 表单行头信息列大写化（大小写不敏感匹配；原键保留，供对照）。"""
    row = dict(record)
    for key, value in record.items():
        upper = _SUP_FORM_HEAD_FIELD_MAP.get(str(key).casefold())
        if upper and upper not in row and value is not None:
            row[upper] = value
    return row


# 质控计划任务项（Sup_Mtc_TaskItem）审核消费列（casefold -> 大写键）。
_SUP_TASKITEM_FIELD_MAP = {
    name.casefold(): name
    for name in (
        "WORKINGORDERCODE", "RULEITEMTAG", "POLLUTANTTYPE",
        "PLANFINISHTIME", "FINISHTIME", "STATUS",
    )
}


def normalize_sup_taskitem_row(record: dict[str, Any]) -> dict[str, Any]:
    row = dict(record)
    for key, value in record.items():
        upper = _SUP_TASKITEM_FIELD_MAP.get(str(key).casefold())
        if upper and upper not in row and value is not None:
            row[upper] = value
    return row

FORM_RANGE_PROFILES = {
    "RF_W_GASEOUSCHECK_CO": {
        "form_name": "一氧化碳（CO）分析仪运行状况检查记录表（每周）",
        "pollutant_type": "CO",
        "enabled_brands": {"THERMO"},
        "fields": {
            "sample_pressure": {
                "label": "采样压力",
                "db_field": "CYYLCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 250, "max": 1000, "unit": "mmHg"},
                },
            },
            "sample_flow": {
                "label": "采样流量",
                "db_field": "CYLLCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 0.350, "max": 1.500, "unit": "L/min"},
                },
            },
            "sample_temperature": {
                "label": "样品温度",
                "db_field": "FYCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 8, "max": 47, "unit": "℃"},
                },
            },
            "optical_temperature": {
                "label": "光室温度",
                "db_field": "GSWDCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 40, "max": 52, "unit": "℃"},
                },
            },
            "slope": {
                "label": "斜率",
                "db_field": "YLCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 0.500, "max": 2.000},
                },
            },
            "offset": {
                "label": "截距",
                "db_field": "JGCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": -10.75, "max": None, "operator": ">"},
                },
            },
        },
    },
    "RF_W_GASEOUSCHECK_O3": {
        "form_name": "臭氧（O3）分析仪运行状况检查记录表（每周）",
        "pollutant_type": "O3",
        "enabled_brands": {"THERMO"},
        "fields": {
            "measurement_signal_a": {
                "label": "测量信号A",
                "db_field": "GYCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 45000, "max": 150000, "unit": "HZ"},
                },
            },
            "measurement_signal_b": {
                "label": "测量信号B",
                "db_field": "GYBCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 45000, "max": 150000, "unit": "HZ"},
                },
            },
            "reference_signal_a": {
                "label": "参比信号A",
                "db_field": "ZWDCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 45000, "max": 150000, "unit": "HZ"},
                },
            },
            "reference_signal_b": {
                "label": "参比信号B",
                "db_field": "ZWDBCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 45000, "max": 150000, "unit": "HZ"},
                },
            },
            "sample_pressure": {
                "label": "压力",
                "db_field": "CYYLCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 200, "max": 1000, "unit": "mmHg"},
                },
            },
            "sample_flow_a": {
                "label": "采样流量A",
                "db_field": "CYLLCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 0.400, "max": 1.400, "unit": "L/min"},
                },
            },
            "sample_flow_b": {
                "label": "采样流量B",
                "db_field": "CYLLBCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 0.400, "max": 1.400, "unit": "L/min"},
                },
            },
            "sample_temperature": {
                "label": "样品温度",
                "db_field": "FYCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 15, "max": 45, "unit": "℃"},
                },
            },
            "slope": {
                "label": "斜率",
                "db_field": "YLCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 0.500, "max": 2.000},
                },
            },
            "offset": {
                "label": "截距",
                "db_field": "JGCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": -26.5, "max": None, "operator": ">"},
                },
            },
        },
    },
    "RF_W_GASEOUSCHECK_NOX": {
        "form_name": "氮氧化物（NOx）分析仪运行状况检查记录表（每周）",
        "pollutant_type": "NOX",
        "enabled_brands": {"API"},
        "fields": {
            "sample_flow": {
                "label": "采样流量",
                "db_field": "CYLLCHECKVALUE",
                "ranges": {
                    "API": {"min": 450, "max": 550, "unit": "ml/min"},
                },
            },
            "ozone_flow": {
                "label": "臭氧流量",
                "db_field": "CYLLIANGCHECKVALUE",
                "ranges": {
                    "API": {"min": 65, "max": 95, "unit": "ml/min"},
                },
            },
            "reference_pmt_signal": {
                "label": "参考PMT信号",
                "db_field": "PMTCHECKVALUE",
                "ranges": {
                    "API": {"min": 0, "max": 5000, "unit": "mV"},
                },
            },
            "high_voltage": {
                "label": "高压电源",
                "db_field": "GYCHECKVALUE",
                "ranges": {
                    "API": {"min": 450, "max": 900, "unit": "V"},
                },
            },
            "reaction_temperature": {
                "label": "反应室温度",
                "db_field": "FYCHECKVALUE",
                "ranges": {
                    "API": {"min": 49, "max": 51, "unit": "℃"},
                },
            },
            "converter_temperature": {
                "label": "转化炉温度",
                "db_field": "ZHLCHECKVALUE",
                "ranges": {
                    "API": {"min": 310, "max": 320, "unit": "℃"},
                },
            },
            "reaction_pressure": {
                "label": "反应室压力",
                "db_field": "FYSHICHECKVALUE",
                "ranges": {
                    "API": {"max": 10, "operator": "<", "unit": "In-Hg-A"},
                },
            },
            "sample_pressure": {
                "label": "采样压力",
                "db_field": "CYYLCHECKVALUE",
                "ranges": {
                    "API": {"min": 25, "max": 30, "unit": "In-Hg-A"},
                },
            },
            "nox_slope": {
                "label": "NOx斜率",
                "db_field": "NOXYLCHECKVALUE",
                "ranges": {
                    "API": {"min": 0.7, "max": 1.3},
                },
            },
            "nox_offset": {
                "label": "NOx截距",
                "db_field": "NOXJGCHECKVALUE",
                "ranges": {
                    "API": {"min": -10, "max": 150, "unit": "mV"},
                },
            },
            "no_slope": {
                "label": "NO斜率",
                "db_field": "NOYLCHECKVALUE",
                "ranges": {
                    "API": {"min": 0.7, "max": 1.3},
                },
            },
            "no_offset": {
                "label": "NO截距",
                "db_field": "NOJGCHECKVALUE",
                "ranges": {
                    "API": {"min": -50, "max": 150, "unit": "mV"},
                },
            },
        },
    },
    "RF_W_GASEOUSCHECK_SO2": {
        "form_name": "二氧化硫（SO2）分析仪运行状况检查记录表（每周）",
        "pollutant_type": "SO2",
        "enabled_brands": {"THERMO"},
        "fields": {
            "sample_pressure": {
                "label": "采样压力",
                "db_field": "CYYLCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 400, "max": 1000, "unit": "mmHg"},
                },
            },
            "sample_flow": {
                "label": "室采样流量",
                "db_field": "CYLLCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 0.350, "max": 0.750, "unit": "L/min"},
                },
            },
            "uv_lamp_intensity": {
                "label": "紫外灯光强",
                "db_field": "ZWDCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 40, "max": 100, "unit": "%"},
                },
            },
            "slope": {
                "label": "斜率",
                "db_field": "YLCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 0.500, "max": 2.000},
                },
            },
            "offset": {
                "label": "截距",
                "db_field": "JGCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 0, "max": None, "operator": ">"},
                },
            },
            "high_voltage": {
                "label": "高压电源",
                "db_field": "GYCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": -1200, "max": -500, "unit": "V"},
                },
            },
            "reaction_temperature": {
                "label": "反应室温度",
                "db_field": "FYCHECKVALUE",
                "ranges": {
                    "THERMO": {"min": 43, "max": 47, "unit": "℃"},
                },
            },
        },
    },
    "RF_W_PMCHECK": {
        "form_name": "颗粒物 PM10/PM2.5 自动监测分析仪运行状况检查记录（每周）",
        "pollutant_types": {"PM10", "PM2.5", "PM25"},
        "enabled_brands": {"THERMO"},
        "fields": {
            "main_flow": {
                "label": "流量(Main Flow)",
                "db_field": "MAINFLOWVALUE",
                "optional_when_remark_contains": {"无流量检查", "无测流量"},
                "ranges": {
                    "THERMO": {"min": 15.87, "max": 17.54, "unit": "L/min"},
                },
            },
            "air_temperature": {
                "label": "采样管温度(Air.Temp)",
                "db_field": "AIRTEMPVALUE",
                "ranges": {
                    "THERMO": {"max": 50, "operator": "<=", "unit": "℃"},
                },
            },
        },
    }
}

def _ops_database_label() -> str:
    """审计数据集标注的源库标识（跟随 OPS_SQLSERVER_DATABASE 配置）。"""
    try:
        return Settings().ops_sqlserver_database
    except Exception:
        return "AirPollutionAnalysis"


def connect() -> pyodbc.Connection:
    settings = Settings()
    return pyodbc.connect(settings.ops_sqlserver_connection_string, timeout=30)


def rows(cursor: pyodbc.Cursor, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    cursor.execute(sql, *(params or []))
    columns = [column[0] for column in cursor.description]
    result = []
    for row in cursor.fetchall():
        record = dict(zip(columns, row))
        for key, value in list(record.items()):
            if isinstance(value, datetime):
                record[key] = value.strftime("%Y-%m-%d %H:%M:%S")
            elif isinstance(value, Decimal):
                record[key] = float(value)
            elif isinstance(value, bytes):
                record[key] = value.hex()
        result.append(record)
    return result


def select_final_rf_form_versions(table: str, forms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return RF rows unchanged while validating whether version filtering is needed."""

    return forms


def _select_rf_forms_with_filter_stats(
    table: str,
    forms: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    selected = select_final_rf_form_versions(table, forms)
    raw_count = len(forms)
    selected_count = len(selected)
    query_error = next((form.get("_query_error") for form in selected if form.get("_query_error")), None)
    stats = {
        "raw_count": raw_count,
        "selected_count": selected_count,
        "filtered_count": max(0, raw_count - selected_count),
        "query_error": query_error,
    }
    logger.info(
        "ops_audit_rf_form_filter_stats table=%s raw_count=%s selected_count=%s filtered_count=%s query_error=%s",
        table,
        stats["raw_count"],
        stats["selected_count"],
        stats["filtered_count"],
        stats["query_error"],
        extra={
            "table": table,
            "raw_count": stats["raw_count"],
            "selected_count": stats["selected_count"],
            "filtered_count": stats["filtered_count"],
            "query_error": stats["query_error"],
        },
    )
    return selected, stats


def _rf_business_identity(table: str, form: dict[str, Any]) -> tuple[str, Any] | None:
    normalized_table = re.sub(r"[^A-Z0-9]", "", table.upper())
    normalized_without_pollutant = re.sub(r"(CO|NOX|NO2|O3|SO2|PM10|PM25)$", "", normalized_table)
    preferred_keys = [
        f"{normalized_table}ID",
        f"{normalized_without_pollutant}ID",
    ]
    excluded = {
        "WORKINGORDERID",
        "WORKINGORDERCODE",
        "STATIONID",
        "DEVICEID",
        "AREAID",
        "OPERATIONSUNITID",
        "PREPARERUSERID",
        "REVIEWUSERID",
        "AUDITORUSERID",
    }
    for key in preferred_keys:
        if key in form and _has_value(form.get(key)):
            return (key, form.get(key))
    for key, value in form.items():
        upper_key = key.upper()
        if upper_key.endswith("ID") and upper_key not in excluded and _has_value(value):
            return (key, value)
    return None


def _deduplicate_rf_forms(forms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[tuple[str, str], ...]] = set()
    deduplicated: list[dict[str, Any]] = []
    for form in forms:
        signature = tuple(sorted((str(key), str(value)) for key, value in form.items()))
        if signature in seen:
            continue
        seen.add(signature)
        deduplicated.append(form)
    return deduplicated


def _has_value(value: Any) -> bool:
    return value is not None and str(value).strip() != ""


@dataclass
class WorkOrderDatasetFilter:
    limit: int = 200
    order_statuses: list[str] | None = None  # 工单状态列表，支持 Finish/Doing/Wait/Invalid，不填默认查所有状态工单
    create_time_start: str | None = None
    create_time_end: str | None = None
    finish_time_start: str | None = None
    finish_time_end: str | None = None
    station_ids: list[str] | None = None
    operation_units: list[str] | None = None  # 运维单位名称列表，按站点档案过滤；仅本地 guangdong_mart 数据源支持
    order_types: list[str] | None = None
    maintenance_types: list[str] | None = None
    working_order_codes: list[str] | None = None


def _clean_values(values: list[str] | None) -> list[str]:
    if not values:
        return []
    return [str(value).strip() for value in values if str(value).strip()]


def effective_audit_order_types(order_types: list[str] | None) -> list[str] | None:
    if order_types is None:
        return None
    return [order_type for order_type in _clean_values(order_types) if order_type not in EXCLUDED_AUDIT_ORDER_TYPES]


def _station_meta_by_id(stations: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    meta: dict[str, dict[str, Any]] = {}
    for station in stations:
        station_id = _first_non_empty(
            station,
            ["STATIONID", "StationID", "station_id", "stationid", "ID", "id"],
        )
        if station_id is None:
            continue
        meta[str(station_id)] = {
            "station_id": str(station_id),
            "station_name": _first_non_empty(
                station,
                ["STATIONNAME", "StationName", "station_name", "stationname", "NAME", "Name", "name"],
            ),
            "operation_unit": _first_non_empty(
                station,
                [
                    "OPERATIONUNIT",
                    "OPERATION_UNIT",
                    "OperationUnit",
                    "operation_unit",
                    "operationUnit",
                    "MAINTENANCEUNIT",
                    "MAINTENANCE_UNIT",
                    "maintenance_unit",
                    "运维单位",
                ],
            ),
            # 组分站水印试点用：城市/地址参与地点比对，坐标参与距离比对（组分站台账
            # 常缺失，缺失时由 sup_station_geo 从 geo_mappings.station_coordinates 回退补齐）。
            "city_name": _first_non_empty(station, ["CITYNAME", "CityName", "city_name", "cityname", "CITY", "city"]),
            "address": _first_non_empty(station, ["ADDRESS", "Address", "address"]),
            "longitude": _first_non_empty(station, ["LONGITUDE", "Longitude", "longitude"]),
            "latitude": _first_non_empty(station, ["LATITUDE", "Latitude", "latitude"]),
        }
    fill_missing_station_coordinates(meta)
    return meta


def _first_non_empty(record: dict[str, Any], keys: list[str]) -> Any:
    for key in keys:
        value = record.get(key)
        if value is not None and str(value).strip():
            return value
    return None


def _in_clause(column: str, values: list[str], params: list[Any]) -> str:
    placeholders = ", ".join("?" for _ in values)
    params.extend(values)
    return f"{column} IN ({placeholders})"


def _not_in_clause(column: str, values: list[str], params: list[Any]) -> str:
    placeholders = ", ".join("?" for _ in values)
    params.extend(values)
    return f"({column} IS NULL OR {column} NOT IN ({placeholders}))"


def _normalize_dataset_filter(filter_config: WorkOrderDatasetFilter | int) -> WorkOrderDatasetFilter:
    if isinstance(filter_config, int):
        return WorkOrderDatasetFilter(limit=filter_config)
    return filter_config


def fetch_dataset(
    filter_config: WorkOrderDatasetFilter | int,
    *,
    sup_mode: bool | None = None,
    dims_source: str = "source",
) -> dict[str, Any]:
    """源库直读取数（source / hybrid 模式共用）。

    sup_mode：组分站审核请求（类型全部属于 SUP_AUDIT_ORDER_TYPES）时自动判定；
    表单改读源库 Sup_RF_* 专用分表（清单由访问契约驱动）与 Sup_Mtc_TaskItem
    质控计划任务项。None 时按请求类型自动判定。

    dims_source：站点/设备元数据来源。hybrid 模式传 "local"——本地
    dim_station/dim_device 只承担元数据解析（直查改造 6.3.2），原始事实仍全量
    源库直查；"source" 保持历史行为（base_station/base_device 源库查询）。
    """
    filters = _normalize_dataset_filter(filter_config)
    if _clean_values(filters.operation_units):
        # hybrid 模式由调用方先经本地统一维度解析为站点集合（hybrid_dims），
        # 单位名不直达源库；走到这里说明解析链路有缺口，显式失败不放行。
        raise ValueError(
            "operation_units 过滤须先经本地统一维度解析为 station_ids"
            "（hybrid 模式由 fetch_dataset_hybrid 承接）"
        )
    limit = max(1, min(int(filters.limit or 200), 3000))
    station_ids = _clean_values(filters.station_ids)
    requested_order_types = _clean_values(filters.order_types)
    if sup_mode is None:
        sup_mode = bool(requested_order_types) and (
            set(requested_order_types) <= set(SUP_AUDIT_ORDER_TYPES)
        )
    order_types = (
        list(requested_order_types) if sup_mode
        else effective_audit_order_types(requested_order_types)
    )
    maintenance_types = _clean_values(filters.maintenance_types)
    working_order_codes = _clean_values(filters.working_order_codes)
    order_statuses = _clean_values(filters.order_statuses)
    if working_order_codes:
        limit = max(limit, min(len(working_order_codes), 3000))

    order_params: list[Any] = []
    where_parts: list[str] = []

    # 状态过滤：传入状态时按状态筛选；不传时保留所有状态。
    if order_statuses:
        where_parts.append(_in_clause("DDWORKINGORDERSTATUS", order_statuses, order_params))

    if filters.create_time_start:
        where_parts.append("CREATETIME >= ?")
        order_params.append(filters.create_time_start)
    if filters.create_time_end:
        where_parts.append("CREATETIME < ?")
        order_params.append(filters.create_time_end)
    if filters.finish_time_start:
        where_parts.append("FINISHTIME >= ?")
        order_params.append(filters.finish_time_start)
    if filters.finish_time_end:
        where_parts.append("FINISHTIME < ?")
        order_params.append(filters.finish_time_end)
    if station_ids:
        where_parts.append(_in_clause("STATIONID", station_ids, order_params))
    if order_types:
        where_parts.append(_in_clause("DDWORKINGORDERTYPE", order_types, order_params))
    elif requested_order_types:
        where_parts.append("1 = 0")
    if not sup_mode:
        where_parts.append(_not_in_clause("DDWORKINGORDERTYPE", sorted(EXCLUDED_AUDIT_ORDER_TYPES), order_params))
    if maintenance_types:
        where_parts.append(_in_clause("MAINTENANCETYPE", maintenance_types, order_params))
    if working_order_codes:
        where_parts.append(_in_clause("WORKINGORDERCODE", working_order_codes, order_params))

    where_sql = " AND ".join(where_parts) if where_parts else "1 = 1"
    fetch_started = time.time()
    logger.info(
        "ops_source_query_started",
        extra={
            "sup_mode": sup_mode,
            "dims_source": dims_source,
            "order_statuses": order_statuses,
            "create_time_start": filters.create_time_start,
            "create_time_end": filters.create_time_end,
            "station_ids_count": len(station_ids),
            "limit": limit,
        },
    )
    with connect() as conn:
        cursor = conn.cursor()
        orders = rows(
            cursor,
            f"""
            SELECT TOP {limit}
                WORKINGORDERID, STATIONID, DEVICEID, WORKINGORDERCODE,
                CREATETIME, UPDATETIME, DDORDERCREATETYPE, DDWORKINGORDERTYPE,
                DDURGENCYTYPE, DDWORKINGORDERSTATUS, DDISSUEDTYPE, ORDERTITLE,
                ORDERCONTENT, CURRENTWORKFLOWSTATUS, CURRENTWORKFLOWPOINT,
                FINISHTIME, PLANFINISHTIME, MAINTENANCETYPE, TOTALOVERTIME,
                TOTALEXPENSE
            FROM dbo.working_orders
            WHERE {where_sql}
            ORDER BY FINISHTIME DESC, CREATETIME DESC
            """,
            order_params,
        )
        codes = [row["WORKINGORDERCODE"] for row in orders if row.get("WORKINGORDERCODE")]
        if not codes:
            return {
                "query_info": {
                    "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "database": _ops_database_label(),
                    "order_filter": {
                        "status": order_statuses or "all",
                        "create_time_start": filters.create_time_start,
                        "create_time_end": filters.create_time_end,
                        "finish_time_start": filters.finish_time_start,
                        "finish_time_end": filters.finish_time_end,
                        "station_ids": station_ids,
                        "order_types": order_types,
                        "maintenance_types": maintenance_types,
                        "working_order_codes": working_order_codes,
                    },
                    "order_by": "FINISHTIME DESC, CREATETIME DESC",
                    "limit": limit,
                },
                "orders": [],
                "details": [],
                "attachments": [],
                "wo_commonfile": [],
                "stations": [],
                "devices": [],
                "device_history": {"orders": [], "rf_forms": {}, "query_info": {"skipped": True, "reason": "no_orders"}},
                "rf_forms": {},
                "sup_taskitems": [],
                "coverage": {
                    "status": "complete",
                    "note": "窗口内无工单（rows=0 为显式空结果，非查询失败）",
                },
            }

        code_placeholders = ", ".join("?" for _ in codes)
        details = rows(
            cursor,
            f"""
            SELECT
                WORKINGORDERCODE, PROCESSSTEP, PROCESSSTARTDATETIME,
                PROCESSENDDATETIME, PROCESSUSERID, PROCESSSTATUS,
                SUBMITREMARK, DESCRIPTIONTA, EXPENSE, PROCESSTIME
            FROM dbo.working_order_details
            WHERE WORKINGORDERCODE IN ({code_placeholders})
            ORDER BY WORKINGORDERCODE, PROCESSSTARTDATETIME, PROCESSSTEP
            """,
            codes,
        )
        attachments = rows(
            cursor,
            f"""
            SELECT TOP 6000 *
            FROM dbo.wo_commonfile_links
            WHERE refid IN ({code_placeholders}) OR remark IN ({code_placeholders})
            ORDER BY createdate DESC
            """,
            codes + codes,
        )

        wo_commonfile = rows(
            cursor,
            f"""
            SELECT TOP 6000 *
            FROM dbo.WO_COMMONFILE
            WHERE REFID IN ({code_placeholders})
            ORDER BY CREATEDATE DESC
            """,
            codes,
        )

        station_ids_for_query = sorted({str(row.get("STATIONID")) for row in orders if row.get("STATIONID")})
        stations = []
        if station_ids_for_query:
            if dims_source == "local":
                # hybrid：站点元数据走本地统一目录 dim_station（城市/运维单位解析
                # 契约的唯一来源），不再查源库 base_station。
                stations = fetch_station_dims(station_ids_for_query)
            else:
                station_placeholders = ", ".join("?" for _ in station_ids_for_query)
                try:
                    stations = rows(
                        cursor,
                        f"""
                        SELECT TOP 3000
                            bs.STATIONID,
                            bs.NAME,
                            bs.CODE,
                            bs.UNIQUECODE,
                            op.DEPARTMENTID AS OPERATIONUNITID,
                            op.DEPARTMENTNAME AS OPERATIONUNIT
                        FROM dbo.base_station bs
                        OUTER APPLY (
                            SELECT TOP 1 sd.DEPARTMENTID, sd.DEPARTMENTNAME
                            FROM dbo.base_department_station bds
                            JOIN dbo.sys_department sd
                              ON bds.DEPARTMENTID = sd.DEPARTMENTID
                            WHERE bds.STATIONID = CAST(bs.STATIONID AS NVARCHAR(64))
                              AND sd.USERTYPE = '3'
                            ORDER BY
                                CASE WHEN sd.PARENTID = 'Default-3-OperationUnit' THEN 0 ELSE 1 END,
                                sd.DEPARTMENTNAME
                        ) op
                        WHERE CAST(bs.STATIONID AS NVARCHAR(64)) IN ({station_placeholders})
                        """,
                        station_ids_for_query,
                    )
                except Exception:
                    logger.exception("ops_audit_station_fetch_failed")
                    conn.rollback()

        rf_forms: dict[str, list[dict[str, Any]]] = {}
        rf_form_filter_stats: dict[str, dict[str, Any]] = {}
        form_table_outcomes: dict[str, dict[str, Any]] = {}
        sup_taskitems: list[dict[str, Any]] = []

        def _record_form_outcome(table_key: str, selected_rows: list[dict[str, Any]],
                                 error: str | None = None) -> None:
            """逐表记录取数结果：rows=0 是显式空结果，与查询失败强区分（6.3.7）。"""
            if error is not None:
                form_table_outcomes[table_key] = {
                    "status": "error", "rows": 0, "error": error,
                }
            else:
                form_table_outcomes[table_key] = {
                    "status": "rows" if selected_rows else "empty",
                    "rows": len(selected_rows),
                }

        if sup_mode:
            # 组分站：表单体分布在源库 Sup_RF_Common 通用宽表与 Sup_RF_* 专用分表，
            # 清单由访问契约驱动（hybrid_dims.discover_sup_source_form_tables），
            # 不做源库系统表发现。个别分表缺 workingordercode 列（契约口径外差异）：
            # 该表按"不可按工单寻址"记 skip，不算审核失败。
            sup_tables = discover_sup_source_form_tables()
            for table in sup_tables:
                table_key = table.upper()
                try:
                    table_rows = rows(
                        cursor,
                        f"""
                        SELECT TOP 3000 *
                        FROM dbo.{table}
                        WHERE WORKINGORDERCODE IN ({code_placeholders})
                        """,
                        codes,
                    )
                except Exception as exc:
                    message = str(exc)
                    conn.rollback()
                    # 源库驱动错误消息随 locale 变化（中文为"列名 … 无效"），
                    # 按 ODBC SqlState 判定（驱动消息内固定形如 [42S22]，pyodbc
                    # 元组内的裸码带引号不可作子串）：42S22=列不存在（缺工单列
                    # 不可按工单寻址）、42S02=对象不存在（源库已改名/退役，契约外差异）。
                    not_order_addressable = (
                        "[42S22" in message and "WORKINGORDERCODE" in message.upper()
                    ) or "[42S02" in message
                    if not_order_addressable:
                        form_table_outcomes[table_key] = {
                            "status": "skip",
                            "rows": 0,
                            "error": message,
                            "note": (
                                "源库缺 workingordercode 列或表不存在，无法按工单寻址"
                                "（契约外差异，已跳过；不算审核失败）"
                            ),
                        }
                        logger.warning("ops_audit_sup_table_not_order_addressable",
                                       extra={"table": table, "error": message})
                        continue
                    error_rows = [{"_query_error": message}]
                    selected_rows, stats = _select_rf_forms_with_filter_stats(table_key, error_rows)
                    rf_forms[table_key] = selected_rows
                    rf_form_filter_stats[table_key] = stats
                    _record_form_outcome(table_key, [], error=message)
                    logger.warning(
                        "ops_source_query_failed",
                        extra={"table": table, "error": message},
                    )
                    continue
                selected_rows, stats = _select_rf_forms_with_filter_stats(
                    table_key, [normalize_sup_form_row(row) for row in table_rows],
                )
                rf_forms[table_key] = selected_rows
                rf_form_filter_stats[table_key] = stats
                _record_form_outcome(table_key, selected_rows)

            # 质控计划任务项（阶段 2.4）：按工单号整取，计划口径替换表单侧代理口径。
            try:
                taskitem_rows = rows(
                    cursor,
                    f"""
                    SELECT TOP 6000 *
                    FROM dbo.Sup_Mtc_TaskItem
                    WHERE WORKINGORDERCODE IN ({code_placeholders})
                    """,
                    codes,
                )
                sup_taskitems = [normalize_sup_taskitem_row(row) for row in taskitem_rows]
            except Exception as exc:
                conn.rollback()
                sup_taskitems = [{"_query_error": str(exc)}]
                form_table_outcomes["SUP_MTC_TASKITEM"] = {
                    "status": "error", "rows": 0, "error": str(exc),
                }
                logger.warning("ops_audit_source_sup_taskitems_failed",
                               extra={"error": str(exc)})
        else:
            for table in RF_TABLES:
                try:
                    table_rows = rows(
                        cursor,
                        f"""
                        SELECT TOP 3000 *
                        FROM dbo.{table}
                        WHERE WORKINGORDERCODE IN ({code_placeholders})
                        """,
                        codes,
                    )
                    selected_rows, stats = _select_rf_forms_with_filter_stats(table, table_rows)
                    rf_forms[table] = selected_rows
                    rf_form_filter_stats[table] = stats
                    _record_form_outcome(table, selected_rows)
                except Exception as exc:  # keep extraction useful if one table drifts
                    message = str(exc)
                    error_rows = [{"_query_error": message}]
                    selected_rows, stats = _select_rf_forms_with_filter_stats(table, error_rows)
                    rf_forms[table] = selected_rows
                    rf_form_filter_stats[table] = stats
                    _record_form_outcome(table, [], error=message)
                    conn.rollback()
                    logger.warning("ops_source_query_failed",
                                   extra={"table": table, "error": message})

        failed_tables = sorted(
            table for table, outcome in form_table_outcomes.items()
            if outcome.get("status") == "error"
        )
        empty_tables = sorted(
            table for table, outcome in form_table_outcomes.items()
            if outcome.get("status") == "empty"
        )
        coverage = {
            "status": "incomplete" if failed_tables else "complete",
            "form_tables": form_table_outcomes,
            "failed_tables": failed_tables,
            "empty_tables": empty_tables,
            "note": (
                "查询失败的表不得解释为'无表单'；批次覆盖不完整时相关审核结论"
                "不得发布为完整结论（report_ready 将被覆盖门控阻断）"
                if failed_tables else ""
            ),
        }

        device_ids = {str(row.get("DEVICEID")) for row in orders if row.get("DEVICEID")}
        device_codes = {
            str(form.get("DEVICECODE") or form.get("DEVICECODEN"))
            for forms in rf_forms.values()
            for form in forms
            if form.get("DEVICECODE") or form.get("DEVICECODEN")
        }
        device_where_parts = []
        device_params: list[Any] = []
        if device_ids:
            device_where_parts.append(_in_clause("DEVICEID", sorted(device_ids), device_params))
        if device_codes:
            device_where_parts.append(_in_clause("DEVICECODE", sorted(device_codes), device_params))
        devices = []
        if device_where_parts:
            if dims_source == "local":
                # hybrid：设备台账走本地统一维度 dim_device。
                devices = fetch_device_dims(
                    sorted(device_ids), sorted(device_codes),
                )
            else:
                devices = rows(
                    cursor,
                    f"""
                    SELECT
                        DEVICEID, DEVICEBRAND, DEVICEMODEL, DEVICECODE,
                        STATIONID, POLLUTANTID, DEVICETYPE
                    FROM dbo.base_device
                    WHERE {" OR ".join(device_where_parts)}
                    """,
                    device_params,
                )
        device_history = _fetch_device_history(
            cursor,
            orders,
            rf_forms,
            limit=int(AUDIT_HISTORY_PROFILE.get("history_limit", 500)),
        )

    logger.info(
        "ops_source_query_finished",
        extra={
            "elapsed_ms": int((time.time() - fetch_started) * 1000),
            "sup_mode": sup_mode,
            "dims_source": dims_source,
            "order_count": len(orders),
            "detail_count": len(details),
            "attachment_count": len(attachments),
            "form_table_count": len(rf_forms),
            "form_table_outcomes": form_table_outcomes,
            "coverage_status": coverage.get("status"),
            "failed_tables": coverage.get("failed_tables", []),
            "empty_tables": coverage.get("empty_tables", []),
        },
    )
    return {
        "query_info": {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "database": _ops_database_label(),
            "order_filter": {
                "status": order_statuses or "all",
                "create_time_start": filters.create_time_start,
                "create_time_end": filters.create_time_end,
                "finish_time_start": filters.finish_time_start,
                "finish_time_end": filters.finish_time_end,
                "station_ids": station_ids,
                "order_types": order_types,
                "maintenance_types": maintenance_types,
                "working_order_codes": working_order_codes,
            },
            "rf_form_filter_stats": rf_form_filter_stats,
            "sup_mode": sup_mode,
            "dims_source": dims_source,
            "order_by": "FINISHTIME DESC, CREATETIME DESC",
            "limit": limit,
        },
        "orders": orders,
        "details": details,
        "attachments": attachments,
        "wo_commonfile": wo_commonfile,
        "stations": stations,
        "devices": devices,
        "device_history": device_history,
        "rf_forms": rf_forms,
        "sup_taskitems": sup_taskitems,
        "coverage": coverage,
    }


def _history_identity(value: Any) -> str:
    return str(value or "").strip()


def _history_target_tables(rf_forms: dict[str, list[dict[str, Any]]]) -> list[str]:
    match_fields = AUDIT_HISTORY_PROFILE.get("history_match_fields", {}) or {}
    configured = {
        str(table)
        for table in AUDIT_HISTORY_PROFILE.get("history_rf_tables", [])
        if str(table) in RF_TABLES and match_fields.get(str(table))
    }
    return sorted(table for table in configured if rf_forms.get(table))


def _history_form_seeds(
    orders: list[dict[str, Any]],
    rf_forms: dict[str, list[dict[str, Any]]],
    target_tables: list[str],
) -> list[dict[str, Any]]:
    """Build one earliest cutoff per table, station, and form device identity."""

    orders_by_code = {
        str(order.get("WORKINGORDERCODE")): order
        for order in orders
        if order.get("WORKINGORDERCODE")
    }
    match_fields = AUDIT_HISTORY_PROFILE.get("history_match_fields", {}) or {}
    seeds_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    for table in target_tables:
        for form in rf_forms.get(table, []):
            order = orders_by_code.get(str(form.get("WORKINGORDERCODE") or ""))
            if not order:
                continue
            cutoff = parse_time(order.get("CREATETIME"))
            if not cutoff:
                continue
            station_id = _history_identity(form.get("STATIONID") or order.get("STATIONID")).upper()
            if not station_id:
                continue
            for field in match_fields.get(table, []):
                field = str(field)
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", field):
                    continue
                device_key = _history_identity(form.get(field)).upper()
                if not device_key or device_key in {"/", "-", "N.A", "N.A."}:
                    continue
                key = (table, station_id, device_key)
                previous = seeds_by_key.get(key)
                if previous is None or cutoff < previous["cutoff"]:
                    seeds_by_key[key] = {
                        "table": table,
                        "station_id": station_id,
                        "device_key": device_key,
                        "match_field": str(field),
                        "cutoff": cutoff,
                    }
                break

    return sorted(
        seeds_by_key.values(),
        key=lambda seed: (seed["table"], seed["station_id"], seed["device_key"]),
    )


_HISTORY_ORDER_ALIASES = {
    "WORKINGORDERID": "HISTORY_WO_WORKINGORDERID",
    "STATIONID": "HISTORY_WO_STATIONID",
    "DEVICEID": "HISTORY_WO_DEVICEID",
    "WORKINGORDERCODE": "HISTORY_WO_WORKINGORDERCODE",
    "CREATETIME": "HISTORY_WO_CREATETIME",
    "UPDATETIME": "HISTORY_WO_UPDATETIME",
    "DDORDERCREATETYPE": "HISTORY_WO_DDORDERCREATETYPE",
    "DDWORKINGORDERTYPE": "HISTORY_WO_DDWORKINGORDERTYPE",
    "DDURGENCYTYPE": "HISTORY_WO_DDURGENCYTYPE",
    "DDWORKINGORDERSTATUS": "HISTORY_WO_DDWORKINGORDERSTATUS",
    "DDISSUEDTYPE": "HISTORY_WO_DDISSUEDTYPE",
    "ORDERTITLE": "HISTORY_WO_ORDERTITLE",
    "ORDERCONTENT": "HISTORY_WO_ORDERCONTENT",
    "CURRENTWORKFLOWSTATUS": "HISTORY_WO_CURRENTWORKFLOWSTATUS",
    "CURRENTWORKFLOWPOINT": "HISTORY_WO_CURRENTWORKFLOWPOINT",
    "FINISHTIME": "HISTORY_WO_FINISHTIME",
    "PLANFINISHTIME": "HISTORY_WO_PLANFINISHTIME",
    "MAINTENANCETYPE": "HISTORY_WO_MAINTENANCETYPE",
    "TOTALOVERTIME": "HISTORY_WO_TOTALOVERTIME",
    "TOTALEXPENSE": "HISTORY_WO_TOTALEXPENSE",
}


def _history_order_from_form_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        field: row.get(alias)
        for field, alias in _HISTORY_ORDER_ALIASES.items()
    }


def _history_form_from_joined_row(row: dict[str, Any]) -> dict[str, Any]:
    aliases = set(_HISTORY_ORDER_ALIASES.values()) | {"HISTORY_RANK"}
    return {key: value for key, value in row.items() if key not in aliases}


def _fetch_device_history(
    cursor: pyodbc.Cursor,
    orders: list[dict[str, Any]],
    rf_forms: dict[str, list[dict[str, Any]]],
    limit: int = 500,
) -> dict[str, Any]:
    """Fetch a bounded history for the same devices and selected RF tables."""

    target_tables = _history_target_tables(rf_forms)
    if not target_tables:
        return {
            "orders": [],
            "rf_forms": {},
            "query_info": {"skipped": True, "reason": "no_configured_history_forms_in_batch"},
        }

    seeds = _history_form_seeds(orders, rf_forms, target_tables)
    if not seeds:
        return {
            "orders": [],
            "rf_forms": {},
            "query_info": {
                "skipped": True,
                "reason": "missing_device_identity",
                "history_rf_tables": target_tables,
            },
        }

    total_limit = max(1, min(int(limit or 500), 1000))
    per_device_limit = max(
        1,
        min(int(AUDIT_HISTORY_PROFILE.get("recent_per_device_limit", 5) or 5), 20),
    )
    seed_batch_size = 250
    history_orders_by_code: dict[str, dict[str, Any]] = {}
    history_rf_forms: dict[str, list[dict[str, Any]]] = {table: [] for table in target_tables}
    query_batch_count = 0
    for table in target_tables:
        table_seeds = [seed for seed in seeds if seed["table"] == table]
        for match_field in sorted({str(seed["match_field"]) for seed in table_seeds}):
            field_seeds = [seed for seed in table_seeds if seed["match_field"] == match_field]
            for offset in range(0, len(field_seeds), seed_batch_size):
                batch = field_seeds[offset : offset + seed_batch_size]
                seed_selects: list[str] = []
                params: list[Any] = []
                for seed in batch:
                    seed_selects.append(
                        "SELECT CAST(? AS NVARCHAR(128)) AS STATIONID, "
                        "CAST(? AS NVARCHAR(256)) AS DEVICE_KEY, CAST(? AS DATETIME2) AS CUTOFF"
                    )
                    params.extend(
                        [
                            seed["station_id"],
                            seed["device_key"],
                            seed["cutoff"].strftime("%Y-%m-%d %H:%M:%S"),
                        ]
                    )
                try:
                    query_batch_count += 1
                    joined_rows = rows(
                        cursor,
                        f"""
                        WITH form_device_seeds AS (
                            {" UNION ALL ".join(seed_selects)}
                        ), ranked_history AS (
                            SELECT
                                rf.*,
                                {", ".join(f"wo.{field} AS {alias}" for field, alias in _HISTORY_ORDER_ALIASES.items())},
                                ROW_NUMBER() OVER (
                                    PARTITION BY seed.STATIONID, seed.DEVICE_KEY
                                    ORDER BY wo.CREATETIME DESC, wo.WORKINGORDERID DESC
                                ) AS HISTORY_RANK
                            FROM dbo.{table} rf
                            JOIN dbo.working_orders wo
                              ON wo.WORKINGORDERCODE = rf.WORKINGORDERCODE
                            JOIN form_device_seeds seed
                              ON UPPER(LTRIM(RTRIM(CAST(rf.STATIONID AS NVARCHAR(128))))) = seed.STATIONID
                             AND UPPER(LTRIM(RTRIM(CAST(rf.{match_field} AS NVARCHAR(256))))) = seed.DEVICE_KEY
                            WHERE wo.CREATETIME < seed.CUTOFF
                              AND wo.DDWORKINGORDERSTATUS = 'Finish'
                        )
                        SELECT TOP {total_limit} *
                        FROM ranked_history
                        WHERE HISTORY_RANK <= {per_device_limit}
                        ORDER BY HISTORY_WO_CREATETIME DESC, HISTORY_WO_WORKINGORDERID DESC
                        """,
                        params,
                    )
                    for joined_row in joined_rows:
                        history_order = _history_order_from_form_row(joined_row)
                        code = str(history_order.get("WORKINGORDERCODE") or "")
                        if code and code not in history_orders_by_code:
                            history_orders_by_code[code] = history_order
                        history_rf_forms[table].append(_history_form_from_joined_row(joined_row))
                except Exception as exc:
                    history_rf_forms[table].append({"_query_error": str(exc)})
                    cursor.connection.rollback()

        history_rf_forms[table], _ = _select_rf_forms_with_filter_stats(table, history_rf_forms[table])

    history_orders = sorted(
        history_orders_by_code.values(),
        key=lambda order: parse_time(order.get("CREATETIME")) or datetime.min,
        reverse=True,
    )[:total_limit]
    allowed_codes = {
        str(order.get("WORKINGORDERCODE"))
        for order in history_orders
        if order.get("WORKINGORDERCODE")
    }
    for table, forms in history_rf_forms.items():
        history_rf_forms[table] = [
            form
            for form in forms
            if form.get("_query_error") or str(form.get("WORKINGORDERCODE") or "") in allowed_codes
        ]

    return {
        "orders": history_orders,
        "rf_forms": history_rf_forms,
        "query_info": {
            "strategy": "previous_same_form_device",
            "history_rf_tables": target_tables,
            "recent_per_device_limit": per_device_limit,
            "history_limit": total_limit,
            "seed_identity_count": len(seeds),
            "query_batch_count": query_batch_count,
            "order_count": len(history_orders),
        },
    }


def is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(str(value), fmt)
        except ValueError:
            continue
    return None


def first_present(form: dict[str, Any], candidates: list[str]) -> tuple[str | None, Any]:
    for field in candidates:
        if field in form:
            return field, form.get(field)
    return None, None


def _group_records_by_order_code(records: list[dict[str, Any]], fields: list[str]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        grouped_keys = set()
        for field in fields:
            value = record.get(field)
            if value is not None and str(value).strip():
                grouped_keys.add(str(value).strip())
        for key in grouped_keys:
            grouped[key].append(record)
    return grouped


def _rf_attachment_typecodes(records: list[dict[str, Any]]) -> list[str]:
    typecodes: set[str] = set()
    for record in records:
        for field in ("TYPECODE", "typecode", "TypeCode"):
            value = record.get(field)
            if value is not None and str(value).strip().lower().startswith("rf_"):
                typecodes.add(str(value).strip())
                break
    return sorted(typecodes)


def has_meaningful_text(value: Any) -> bool:
    if is_blank(value):
        return False
    return str(value).strip() not in LOW_VALUE_REMARKS


def normalize_device_brand(brand: Any, model: Any = None) -> str | None:
    brand_text = str(brand or "").strip()
    model_text = str(model or "").strip()
    if not brand_text and not model_text:
        return None

    brand_upper = brand_text.upper()
    model_upper = model_text.upper()
    for canonical, aliases in BRAND_ALIASES.items():
        if brand_upper in aliases:
            return canonical

    if model_upper.startswith(("43", "48", "49")) and brand_upper in {"", "TE", "THERMO"}:
        return "THERMO"
    return None


def parse_check_number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float, Decimal)):
        return float(value)
    text = str(value).strip()
    if not text or text in {"/", "-", "无", "NA", "N/A"}:
        return None
    match = re.search(r"[-+]?\d+(?:\.\d+)?", text)
    if not match:
        return None
    return float(match.group(0))


def range_text(spec: dict[str, Any]) -> str:
    lower = spec.get("min")
    upper = spec.get("max")
    unit = spec.get("unit") or ""
    if spec.get("operator") == ">" and lower is not None:
        return f">{lower}{unit}"
    if spec.get("operator") == ">=" and lower is not None:
        return f">={lower}{unit}"
    if spec.get("operator") == "<" and upper is not None:
        return f"<{upper}{unit}"
    if spec.get("operator") == "<=" and upper is not None:
        return f"<={upper}{unit}"
    if lower is not None and upper is not None:
        return f"{lower}～{upper}{unit}"
    if lower is not None:
        return f">={lower}{unit}"
    if upper is not None:
        return f"<={upper}{unit}"
    return f"未配置{unit}"


def is_value_in_range(value: float, spec: dict[str, Any]) -> bool:
    lower = spec.get("min")
    upper = spec.get("max")
    operator = spec.get("operator")
    if operator == ">" and lower is not None:
        return value > float(lower)
    if operator == ">=" and lower is not None:
        return value >= float(lower)
    if operator == "<" and upper is not None:
        return value < float(upper)
    if operator == "<=" and upper is not None:
        return value <= float(upper)
    if lower is not None and value < float(lower):
        return False
    if upper is not None and value > float(upper):
        return False
    return True


def resolve_device_context(
    order: dict[str, Any],
    form: dict[str, Any],
    devices_by_id: dict[str, dict[str, Any]] | None,
    devices_by_code: dict[str, dict[str, Any]] | None,
) -> dict[str, Any]:
    device_id = str(order.get("DEVICEID") or "").strip()
    device_code = str(form.get("DEVICECODE") or form.get("DEVICECODEN") or "").strip()
    if device_id and devices_by_id and device_id in devices_by_id:
        return devices_by_id[device_id]
    if device_code and devices_by_code and device_code in devices_by_code:
        return devices_by_code[device_code]
    return {}


def check_form_range_profile(
    table: str,
    order: dict[str, Any],
    form: dict[str, Any],
    issues: list[Issue],
    devices_by_id: dict[str, dict[str, Any]] | None = None,
    devices_by_code: dict[str, dict[str, Any]] | None = None,
) -> None:
    profile = FORM_RANGE_PROFILES.get(table)
    if not profile:
        return
    pollutant = str(form.get("POLLUTANTTYPE") or "").upper()
    expected_pollutant = profile.get("pollutant_type")
    expected_pollutants = {str(item).upper() for item in profile.get("pollutant_types", set())}
    if expected_pollutant and pollutant != str(expected_pollutant).upper():
        return
    if expected_pollutants and pollutant not in expected_pollutants:
        return

    device_context = resolve_device_context(order, form, devices_by_id, devices_by_code)
    raw_brand_value = form.get("DEVICEBRAND") or device_context.get("DEVICEBRAND")
    raw_model_value = form.get("DEVICEMODEL") or device_context.get("DEVICEMODEL")
    brand = normalize_device_brand(raw_brand_value, raw_model_value)
    raw_brand = str(raw_brand_value or "").strip()
    model = str(raw_model_value or "").strip()
    device_code = str(form.get("DEVICECODE") or form.get("DEVICECODEN") or "").strip()
    device_source = "rf_form" if form.get("DEVICEBRAND") or form.get("DEVICEMODEL") else ("base_device" if device_context else "missing")
    if not brand:
        add_issue(
            issues,
            "RF_RANGE_BRAND_UNKNOWN",
            "表单结果合理性",
            "低",
            f"{table}.DEVICEBRAND",
            f"{profile['form_name']}仪器品牌无法匹配范围配置",
            f"brand={raw_brand or '<空>'}, model={model or '<空>'}, device_code={device_code or '<空>'}, source={device_source}",
        )
        return
    if brand not in profile.get("enabled_brands", set()):
        return

    for field_config in profile["fields"].values():
        ranges = field_config.get("ranges", {})
        spec = ranges.get(brand)
        if not spec:
            add_issue(
                issues,
                "RF_RANGE_PROFILE_MISSING",
                "表单结果合理性",
                "低",
                f"{table}.{field_config['db_field']}",
                f"{field_config['label']}缺少{brand}品牌正常范围配置",
                f"brand={raw_brand or '<空>'}, normalized_brand={brand}, model={model or '<空>'}, source={device_source}",
            )
            continue

        raw_value = form.get(field_config["db_field"])
        value = parse_check_number(raw_value)
        remark = str(form.get("REMARK") or form.get("REMARKS") or "")
        if value is None:
            optional_tokens = field_config.get("optional_when_remark_contains") or set()
            if any(token in remark for token in optional_tokens):
                continue
            add_issue(
                issues,
                "RF_RANGE_VALUE_MISSING",
                "表单完整性",
                "高",
                f"{table}.{field_config['db_field']}",
                f"{field_config['label']}检查值为空，无法按{brand}正常范围审核",
                f"value={raw_value}, expected_range={range_text(spec)}, brand={raw_brand or '<空>'}, model={model or '<空>'}, source={device_source}",
            )
            if not has_meaningful_text(remark):
                add_issue(
                    issues,
                    "RF_ABNORMAL_VALUE_NO_REMARK",
                    "结果合理性",
                    "中",
                    f"{table}.{field_config['db_field']}",
                    f"{field_config['label']}检查值为空且无有效说明",
                    f"value={raw_value}, expected_range={range_text(spec)}, remark={remark or '<空>'}",
                )
            continue

        if not is_value_in_range(value, spec):
            add_issue(
                issues,
                "RF_RANGE_OUT_OF_SPEC",
                "表单结果合理性",
                "高",
                f"{table}.{field_config['db_field']}",
                f"{field_config['label']}检查值超出{brand}正常范围",
                f"value={value}, expected_range={range_text(spec)}, brand={raw_brand or '<空>'}, model={model or '<空>'}, source={device_source}",
            )
            if not has_meaningful_text(remark):
                add_issue(
                    issues,
                    "RF_ABNORMAL_VALUE_NO_REMARK",
                    "结果合理性",
                    "中",
                    f"{table}.{field_config['db_field']}",
                    f"{field_config['label']}检查值超出正常范围且无有效说明",
                    f"value={value}, expected_range={range_text(spec)}, remark={remark or '<空>'}",
                )


def check_form_common_fields(table: str, form: dict[str, Any], issues: list[Issue]) -> None:
    prefix = table

    temperature_field, temperature = first_present(
        form,
        RF_FIELD_PROFILES.get("temperature_fields", []),
    )
    humidity_field, humidity = first_present(
        form,
        RF_FIELD_PROFILES.get("humidity_fields", []),
    )
    if temperature_field and is_blank(temperature):
        add_issue(
            issues,
            "RF_ENV_TEMP_HUMIDITY_EMPTY",
            "表单完整性",
            "中",
            f"{prefix}.{temperature_field}",
            "RF 表单室内温度未填",
            "",
        )
    if humidity_field and is_blank(humidity):
        add_issue(
            issues,
            "RF_ENV_TEMP_HUMIDITY_EMPTY",
            "表单完整性",
            "中",
            f"{prefix}.{humidity_field}",
            "RF 表单室内湿度未填",
            "",
        )

    check_field, check_value = first_present(form, RF_FIELD_PROFILES.get("check_time_fields", []))
    start_field, start_value = first_present(form, RF_FIELD_PROFILES.get("start_time_fields", []))
    end_field, end_value = first_present(form, RF_FIELD_PROFILES.get("end_time_fields", []))
    check_time = parse_time(check_value)
    start_time = parse_time(start_value)
    end_time = parse_time(end_value)
    if check_field and start_field and end_field and check_time and start_time and end_time:
        if check_time < start_time or check_time > end_time:
            add_issue(
                issues,
                "RF_CHECK_TIME_OUTSIDE_RANGE",
                "时间合理性",
                "高",
                f"{prefix}.{check_field}",
                "RF 表单检查时间不在开始结束时间内",
                f"check={check_time}, start={start_time}, end={end_time}",
            )


def check_rf_forms(
    order: dict[str, Any],
    forms: list[tuple[str, dict[str, Any]]],
    issues: list[Issue],
    devices_by_id: dict[str, dict[str, Any]] | None = None,
    devices_by_code: dict[str, dict[str, Any]] | None = None,
    rf_attachment_typecodes: list[str] | None = None,
    attachment_records: list[dict[str, Any]] | None = None,
) -> None:
    has_tw_cleaning_photo = _has_tw_cleaning_photo(attachment_records or [])
    tw_cleaning_candidate_added = False
    for table, form in forms:
        if form.get("_query_error"):
            continue
        prefix = table
        station = form.get("STATIONID")
        if station and str(station) != str(order.get("STATIONID")):
            add_issue(issues, "RF_STATION_MISMATCH", "一致性", "高", f"{prefix}.STATIONID", "RF 表单站点与工单站点不一致", f"form={station}, order={order.get('STATIONID')}")

        if "AUDITORUSERID" in form and is_blank(form.get("AUDITORUSERID")):
            add_issue(issues, "RF_AUDITOR_EMPTY", "表单完整性", "低", f"{prefix}.AUDITORUSERID", "表单审批人为空", "")

        if table == "RF_TW_CleanCuttingHead":
            if form.get("PollutantType") and form.get("PM_DeviceType") and str(form["PollutantType"]).upper() != str(form["PM_DeviceType"]).upper():
                add_issue(issues, "RF_TW_POLLUTANT_MISMATCH", "一致性", "高", "PollutantType/PM_DeviceType", "污染物类型与设备类型不一致", f"{form['PollutantType']} vs {form['PM_DeviceType']}")
            if not has_tw_cleaning_photo and not tw_cleaning_candidate_added:
                evidence = {
                    "working_order_code": order.get("WORKINGORDERCODE"),
                    "rf_table": table,
                    "field": "CleaningRemark",
                    "remark_candidates": _tw_cleaning_remarks(forms),
                    "attachment_summary": _attachment_summary(attachment_records or []),
                    "needs_semantic_review": True,
                    "review_basis": "未识别到切割头清洗照片，需语义复核备注是否说明无照片或清洗证据不足的合理原因。",
                }
                add_issue(
                    issues,
                    "RF_TW_REMARK_LOW_VALUE",
                    "填报规范性",
                    "中",
                    "rf.RF_TW_CleanCuttingHead.CleaningRemark",
                    "双周切割头清洗未识别到清洗照片，需语义复核备注说明是否合理",
                    json.dumps(evidence, ensure_ascii=False, default=str),
                )
                tw_cleaning_candidate_added = True

        if table.startswith("RF_Q_GASEOUSMULTIPOINT"):
            for field in ["XL", "JU", "XGXS"]:
                if field in form and is_blank(form.get(field)):
                    add_issue(issues, "RF_Q_MULTIPOINT_METRIC_EMPTY", "表单完整性", "高", field, "多点校准关键指标为空", "")
            if str(form.get("XZJG")) in {"0", "0.0"} and is_blank(form.get("REMARKS")):
                add_issue(issues, "RF_Q_PENDING_NO_REMARK", "结果合理性", "高", "XZJG/REMARKS", "校准结果待定/不合格但无说明", f"XZJG={form.get('XZJG')}")


def _has_tw_cleaning_photo(records: list[dict[str, Any]]) -> bool:
    for record in records:
        typecode = str(record.get("TYPECODE") or record.get("typecode") or record.get("TypeCode") or "").strip().upper()
        if not typecode.startswith("RF_TW_CLEANCUTTINGHEAD"):
            continue
        text = _attachment_text(record)
        if _attachment_looks_like_image(text) or any(keyword in text for keyword in ("清洁", "清洗", "切割器", "切割头")):
            return True
    return False


def _attachment_text(record: dict[str, Any]) -> str:
    fields = (
        "filename",
        "FILENAME",
        "FileName",
        "filepath",
        "FILEPATH",
        "file_url",
        "FILE_URL",
        "TYPECODE",
        "typecode",
        "TypeCode",
    )
    return " ".join(str(record.get(field) or "") for field in fields).strip()


def _attachment_looks_like_image(text: str) -> bool:
    normalized = text.lower()
    return any(ext in normalized for ext in (".jpg", ".jpeg", ".png", ".bmp", ".webp"))


def _tw_cleaning_remarks(forms: list[tuple[str, dict[str, Any]]]) -> dict[str, list[str]]:
    remarks: dict[str, list[str]] = {}
    for table, form in forms:
        if table != "RF_TW_CleanCuttingHead" or form.get("_query_error"):
            continue
        values = []
        for field in ("CleaningRemark", "REMARK", "REMARKS", "SUBMITREMARK"):
            if field in form:
                values.append(f"{field}={str(form.get(field) or '').strip()}")
        key = str(form.get("PollutantType") or form.get("PM_DeviceType") or "unknown")
        remarks.setdefault(key, []).extend(value for value in values if value not in remarks.get(key, []))
    return remarks


def _attachment_summary(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    summary = []
    for record in records[:20]:
        summary.append(
            {
                "typecode": record.get("TYPECODE") or record.get("typecode") or record.get("TypeCode"),
                "filename": record.get("FILENAME") or record.get("filename") or record.get("FileName"),
                "createdate": record.get("CREATEDATE") or record.get("createdate"),
            }
        )
    return summary


def severity_score(issues: list[Issue] | list[dict[str, Any]]) -> int:
    return 0 if issues else 100


def risk_level(score: int, issues: list[Issue] | list[dict[str, Any]]) -> str:
    issue_rule_ids = {
        issue.rule_id if isinstance(issue, Issue) else issue.get("rule_id")
        for issue in issues
    }
    return "有问题" if issue_rule_ids else ""


def dedupe_issues(issues: list[Issue]) -> list[Issue]:
    """Keep one issue for each rule/field/message emitted by legacy and modular rules."""

    deduped: list[Issue] = []
    seen: set[tuple[str, str, str]] = set()
    for issue in issues:
        key = (issue.rule_id, issue.field, issue.message)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(issue)
    return deduped


def _run_flow_visual_tasks(
    tasks: list[dict[str, Any]],
    record_issues_by_code: dict[str, list[Issue]],
) -> None:
    total = len(tasks)
    concurrency = max(1, int(os.getenv("OPS_AUDIT_FLOW_VISUAL_CONCURRENCY", "8") or "8"))
    selected_rule_ids = {str(task.get("visual_rule_id") or "").strip() for task in tasks}
    if selected_rule_ids - {""}:
        concurrency = 1
    concurrency = min(concurrency, max(total, 1))
    provider_limits = flow_visual_provider_summary()
    active_target = provider_limits[0] if provider_limits else {}
    for task in tasks:
        task["llm_target"] = active_target
    logger.info(
        "ops_audit_flow_visual_tasks_selected candidate_image_count=%s concurrency=%s providers=%s",
        total,
        concurrency,
        json.dumps(provider_limits, ensure_ascii=False),
    )
    if not tasks:
        return

    started_at = time.monotonic()
    completed = 0
    issue_count = 0
    progress_every = max(1, int(os.getenv("OPS_AUDIT_FLOW_VISUAL_PROGRESS_EVERY", "10") or "10"))
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        future_to_task = {executor.submit(_run_one_flow_visual_task, task): task for task in tasks}
        for future in as_completed(future_to_task):
            task = future_to_task[future]
            code = str(task.get("working_order_code") or "")
            completed += 1
            try:
                issues = future.result()
            except Exception as exc:
                logger.exception(
                    "ops_audit_flow_visual_task_failed working_order_code=%s filename=%s",
                    code,
                    (task.get("item") or {}).get("filename"),
                )
                issues = [
                    Issue(
                        "ATTACHMENT_FLOW_VISUAL_ERROR",
                        "附件读数一致性",
                        "低",
                        "attachment.vision.error",
                        f"流量照片视觉识别失败：{exc}",
                        json.dumps(
                            {
                                "working_order_code": code,
                                "filename": (task.get("item") or {}).get("filename"),
                                "source": (task.get("item") or {}).get("source_path"),
                                "error": str(exc),
                            },
                            ensure_ascii=False,
                            default=str,
                        ),
                        "稍后重试视觉识别，或人工核对该附件。",
                    )
                ]
            if issues:
                record_issues_by_code.setdefault(code, []).extend(issues)
                issue_count += len(issues)
            if completed == total or completed % progress_every == 0:
                logger.info(
                    "ops_audit_flow_visual_progress completed=%s total=%s issue_count=%s elapsed_seconds=%s",
                    completed,
                    total,
                    issue_count,
                    round(time.monotonic() - started_at, 2),
                )


def _run_one_flow_visual_task(task: dict[str, Any]) -> list[Issue]:
    issues: list[Issue] = []
    target = task.get("llm_target") or {}
    if target.get("provider") and target.get("model"):
        from app.services.llm_service import llm_service

        with llm_service.use_provider_model(target["provider"], target["model"]):
            if task.get("task_type") == "multipoint_curve_visual":
                run_multipoint_curve_visual_task(task, issues)
            elif task.get("task_type") == "sup_watermark":
                run_sup_watermark_task(task, issues)
            else:
                run_flow_visual_task(task, issues)
    elif task.get("task_type") == "multipoint_curve_visual":
        run_multipoint_curve_visual_task(task, issues)
    elif task.get("task_type") == "sup_watermark":
        run_sup_watermark_task(task, issues)
    else:
        run_flow_visual_task(task, issues)
    selected_rule_id = str(task.get("visual_rule_id") or "").strip()
    if selected_rule_id:
        issues = [issue for issue in issues if issue.rule_id == selected_rule_id]
    return issues


def _select_visual_tasks(tasks: list[dict[str, Any]], visual_rule_id: str | None) -> list[dict[str, Any]]:
    selected = str(visual_rule_id or "").strip()
    if not selected:
        return tasks
    selected_tasks = []
    for task in tasks:
        task_rules = set(task.get("visual_rule_ids") or [])
        if not task_rules:
            task_rules = _visual_rule_ids_for_task(task)
        if selected not in task_rules:
            continue
        task["visual_rule_id"] = selected
        selected_tasks.append(task)
    return selected_tasks


def _visual_rule_ids_for_task(task: dict[str, Any]) -> set[str]:
    task_type = task.get("task_type")
    if task_type == "two_week_cleaning_photo_time":
        return {"ATTACHMENT_TW_CLEANING_PHOTO_TIME_OUTSIDE_MAINTENANCE"}
    if task_type == "halfyear_station_photo_date":
        return {"ATTACHMENT_HY_STATION_PHOTO_DATE_OUTSIDE_MAINTENANCE"}
    if task_type == "multipoint_curve_visual":
        return {"ATTACHMENT_MULTIPOINT_GRADIENT_REVIEW", "ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW"}
    tables = {str(table) for table, _ in task.get("forms", [])}
    if "RF_TW_PmFlowCalibrate" in tables:
        return {"ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH"}
    if "RF_HY_O3VALUEPASS" in tables:
        return {"ATTACHMENT_O3_TRANSFER_SIX_POINT_REVIEW"}
    if tables & {"RF_M_GASEOUSFLOWCHECK", "RF_Q_GaseousFlowCheck"}:
        return {
            "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH",
            "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH",
            "ATTACHMENT_FLOW_PHOTO_WATERMARK_TIME_MISMATCH",
        }
    if tables & PM_MEMBRANE_VISUAL_RULE_TABLES:
        return {"ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH"}
    if tables & PM_TEMP_PRESSURE_VISUAL_RULE_TABLES:
        return {"ATTACHMENT_PM_TEMP_PRESSURE_VALUE_MISMATCH"}
    return set()


def _sup_watermark_run_cap() -> int | None:
    """组分站水印试点的运行级视觉调用上限（超出部分丢弃，先到先得）。"""

    raw = os.getenv("OPS_AUDIT_SUP_WATERMARK_MAX_TASKS", "")
    if not raw.strip():
        return None
    try:
        return max(0, int(raw))
    except ValueError:
        return None


def _is_void_order(order: dict[str, Any], forms: list[tuple[str, dict[str, Any]]]) -> bool:
    if str(order.get("DDWORKINGORDERSTATUS") or "").strip().lower() == "invalid":
        return True

    order_void_remark = re.compile(r"(?:此|本|该)工单(?:已)?作废[。！!\s]*")
    void_remark = re.compile(r"(?:此|本|该)?工单(?:已)?作废[。！!\s]*|(?:已)?作废[。！!\s]*")
    if any(
        void_remark.fullmatch(str(order.get(field) or "").strip())
        for field in ("ORDERTITLE", "ORDERCONTENT")
    ):
        return True

    valid_forms = [form for _, form in forms if not form.get("_query_error")]
    if any(
        order_void_remark.fullmatch(str(form.get(field) or "").strip())
        for form in valid_forms
        for field in ("REMARKS", "REMARK")
    ):
        return True
    return bool(valid_forms) and all(
        any(
            void_remark.fullmatch(str(form.get(field) or "").strip())
            for field in ("REMARKS", "REMARK")
        )
        for form in valid_forms
    )


def audit_dataset(
    dataset: dict[str, Any],
    *,
    enable_visual: bool = True,
    enable_non_visual: bool = True,
    visual_evidence_dir: Path | None = None,
    visual_rule_id: str | None = None,
) -> dict[str, Any]:
    visual_evidence_dir = (visual_evidence_dir or (OUTPUT_DIR / "visual_evidence" / "multipoint_curves")).resolve()
    details_by_code = defaultdict(list)
    for detail in dataset.get("details", []):
        details_by_code[detail.get("WORKINGORDERCODE")].append(detail)

    station_meta_by_id = _station_meta_by_id(dataset.get("stations", []))
    devices_by_id = {
        str(device.get("DEVICEID")): device
        for device in dataset.get("devices", [])
        if device.get("DEVICEID")
    }
    devices_by_code = {
        str(device.get("DEVICECODE")): device
        for device in dataset.get("devices", [])
        if device.get("DEVICECODE")
    }

    forms_by_code = defaultdict(list)
    for table, forms in dataset.get("rf_forms", {}).items():
        for form in forms:
            code = form.get("WORKINGORDERCODE")
            if code:
                forms_by_code[code].append((table, form))
    void_current_codes = {
        str(order["WORKINGORDERCODE"])
        for order in dataset.get("orders", [])
        if order.get("WORKINGORDERCODE") and _is_void_order(order, forms_by_code.get(order["WORKINGORDERCODE"], []))
    }
    history = dataset.get("device_history") or {}
    history_forms_by_code = defaultdict(list)
    for table, forms in history.get("rf_forms", {}).items():
        for form in forms:
            if form.get("WORKINGORDERCODE"):
                history_forms_by_code[str(form["WORKINGORDERCODE"])].append((table, form))
    void_history_codes = {
        str(order["WORKINGORDERCODE"])
        for order in history.get("orders", [])
        if order.get("WORKINGORDERCODE")
        and _is_void_order(order, history_forms_by_code.get(str(order["WORKINGORDERCODE"]), []))
    }
    void_order_codes = void_current_codes | void_history_codes
    audit_source = dataset
    if void_order_codes:
        audit_source = {
            **dataset,
            "orders": [
                order for order in dataset.get("orders", [])
                if str(order.get("WORKINGORDERCODE")) not in void_order_codes
            ],
            "rf_forms": {
                table: [
                    form for form in forms
                    if str(form.get("WORKINGORDERCODE")) not in void_order_codes
                ]
                for table, forms in dataset.get("rf_forms", {}).items()
            },
            "device_history": {
                **history,
                "orders": [
                    order for order in history.get("orders", [])
                    if str(order.get("WORKINGORDERCODE")) not in void_order_codes
                ],
                "rf_forms": {
                    table: [
                        form for form in forms
                        if str(form.get("WORKINGORDERCODE")) not in void_order_codes
                    ]
                    for table, forms in history.get("rf_forms", {}).items()
                },
            },
        }
    attachments_by_code = _group_records_by_order_code(dataset.get("attachments", []), ["refid", "REFID", "remark", "REMARK"])
    # WO_COMMONFILE 与 wo_commonfile_links 互为镜像：先剔除已被 links 覆盖的行，否则下游
    # 规则拼接两表时每份附件被计两次（附件数、证据清单翻倍）。
    wo_commonfile_by_code = drop_mirrored_attachments(
        attachments_by_code,
        _group_records_by_order_code(dataset.get("wo_commonfile", []), ["REFID", "refid"]),
    )
    sup_taskitems_by_code = _group_records_by_order_code(dataset.get("sup_taskitems", []), ["WORKINGORDERCODE", "workingordercode"])
    all_history_orders: list[dict[str, Any]] = []
    all_forms_by_code: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    o3_history_conflicts_by_code: dict[str, list[Issue]] = {}
    if enable_non_visual:
        all_history_orders, all_forms_by_code = merge_device_history(audit_source)
        current_order_codes = {
            str(order.get("WORKINGORDERCODE"))
            for order in audit_source.get("orders", [])
            if order.get("WORKINGORDERCODE")
        }
        o3_history_conflicts_by_code = build_o3_upper_standard_history_conflicts(
            all_forms_by_code,
            current_order_codes,
        )

    records = []
    record_issues_by_code: dict[str, list[Issue]] = {}
    flow_visual_tasks: list[dict[str, Any]] = []
    attachment_read_cache: dict[tuple[Any, ...], dict[str, Any]] = {}
    for order in audit_source.get("orders", []):
        code = order.get("WORKINGORDERCODE")
        station_meta = station_meta_by_id.get(str(order.get("STATIONID") or ""), {})
        issues: list[Issue] = list(o3_history_conflicts_by_code.get(str(code), []))
        forms = forms_by_code.get(code, [])
        details = details_by_code.get(code, [])
        attachment_rf_typecodes = _rf_attachment_typecodes(attachments_by_code.get(str(code), [])) + _rf_attachment_typecodes(
            wo_commonfile_by_code.get(str(code), [])
        )

        range_checks: list[dict[str, Any]] = []
        if enable_non_visual:
            check_form_data_missing(order, forms, issues)
            check_monthly_dynamic_calibration_duration(order, details, issues)
            check_rf_required_fields(order, forms, issues)
            check_rf_time_ranges(order, forms, issues)
            check_rf_unit_values(order, forms, issues)
            check_rf_range_values(order, forms, issues, range_checks=range_checks)
            check_rf_formula_values(order, forms, issues)
            check_rf_environment_humidity_values(order, forms, issues)
            check_rf_multipoint_values(
                order,
                forms,
                issues,
                all_orders=all_history_orders,
                forms_by_code=all_forms_by_code,
            )
            check_rf_pm_pressure_values(order, forms, issues)
            check_rf_field_positions(order, forms, issues)
            check_rf_enum_values(order, forms, issues)
            check_rf_visibility_values(order, forms, issues)
            check_rf_abnormal_remarks(order, forms, issues)
            check_rf_calibration_dates(
                order,
                forms,
                issues,
                all_orders=all_history_orders,
                forms_by_code=all_forms_by_code,
            )
            # 组分站档案驱动规则：仅对带 RULEITEMTAG 的 sup_rf_common 表单生效。
            # 附件传两份来源合并去重后的全量清单（周期及时性按附件文件名取质控数据日期）；
            # 去重后 WO_COMMONFILE 分组只保留 links 未覆盖的行，单传会漏掉镜像文件。
            check_sup_form_rules(
                order,
                forms,
                issues,
                merge_attachment_records(
                    attachments_by_code.get(str(code), []),
                    wo_commonfile_by_code.get(str(code), []),
                ),
                sup_taskitems_by_code.get(str(code), []),
            )
            check_sup_attachment_rules(
                order,
                forms,
                attachments_by_code.get(str(code), []),
                wo_commonfile_by_code.get(str(code), []),
                issues,
            )

            check_rf_forms(
                order,
                forms,
                issues,
                devices_by_id,
                devices_by_code,
                attachment_rf_typecodes,
                attachments_by_code.get(str(code), []) + wo_commonfile_by_code.get(str(code), []),
            )
            check_attachment_requirements(
                order,
                forms,
                attachments_by_code.get(str(code), []),
                wo_commonfile_by_code.get(str(code), []),
                issues,
            )
            check_o3_value_pass_xls_values(
                order,
                forms,
                attachments_by_code.get(str(code), []),
                wo_commonfile_by_code.get(str(code), []),
                issues,
                attachment_read_cache=attachment_read_cache,
            )
            check_o3_transfer_quality_values(order, forms, issues)
        if enable_visual:
            order_flow_tasks = build_flow_visual_tasks(
                order,
                forms,
                attachments_by_code.get(str(code), []),
                wo_commonfile_by_code.get(str(code), []),
            )
            for task in order_flow_tasks:
                task["working_order_code"] = code
            flow_visual_tasks.extend(_select_visual_tasks(order_flow_tasks, visual_rule_id))
            cleaning_photo_tasks = build_two_week_cleaning_photo_tasks(
                order,
                forms,
                details,
                attachments_by_code.get(str(code), []),
                wo_commonfile_by_code.get(str(code), []),
            )
            for task in cleaning_photo_tasks:
                task["working_order_code"] = code
            flow_visual_tasks.extend(_select_visual_tasks(cleaning_photo_tasks, visual_rule_id))
            halfyear_station_photo_tasks = build_halfyear_station_photo_tasks(
                order,
                forms,
                details,
                attachments_by_code.get(str(code), []),
                wo_commonfile_by_code.get(str(code), []),
            )
            for task in halfyear_station_photo_tasks:
                task["working_order_code"] = code
            flow_visual_tasks.extend(_select_visual_tasks(halfyear_station_photo_tasks, visual_rule_id))
            multipoint_tasks = build_multipoint_curve_visual_tasks(
                order,
                forms,
                attachments_by_code.get(str(code), []),
                wo_commonfile_by_code.get(str(code), []),
                evidence_dir=visual_evidence_dir,
            )
            for task in multipoint_tasks:
                task["working_order_code"] = code
            flow_visual_tasks.extend(_select_visual_tasks(multipoint_tasks, visual_rule_id))
            # 组分站水印试点（阶段 2.3）：问题触发 + 抽检，视觉调用量受运行级硬顶约束。
            sup_watermark_tasks = build_sup_watermark_tasks(
                order,
                forms,
                attachments_by_code.get(str(code), []),
                wo_commonfile_by_code.get(str(code), []),
                station_meta,
                has_prior_issues=bool(issues),
            )
            for task in sup_watermark_tasks:
                task["working_order_code"] = code
            flow_visual_tasks.extend(_select_visual_tasks(sup_watermark_tasks, visual_rule_id))
        record_issues_by_code[str(code)] = issues
        issues_for_record = [issue for issue in dedupe_issues(issues) if not is_excluded_rule(issue.rule_id)]
        attachment_review_rules = sorted(
            {
                issue.rule_id
                for issue in issues_for_record
                if issue.rule_id in attachment_review_candidate_rule_ids()
            }
        )
        records.append(
            {
                "working_order_code": code,
                "station_id": order.get("STATIONID"),
                "station_name": station_meta.get("station_name"),
                "operation_unit": station_meta.get("operation_unit"),
                "order_type": order.get("DDWORKINGORDERTYPE"),
                "order_status": order.get("DDWORKINGORDERSTATUS"),
                "create_type": order.get("DDORDERCREATETYPE"),
                "maintenance_type": order.get("MAINTENANCETYPE"),
                "create_time": order.get("CREATETIME"),
                "finish_time": order.get("FINISHTIME"),
                "plan_finish_time": order.get("PLANFINISHTIME"),
                "issue_count": len(issues_for_record),
                "issues": [asdict(issue) for issue in issues_for_record],
                "range_checks": range_checks,
                "workflow_steps": [d.get("PROCESSSTEP") for d in details_by_code.get(code, [])],
                "rf_tables": sorted({table for table, _ in forms_by_code.get(code, [])}),
                "rf_attachment_typecodes": sorted(set(attachment_rf_typecodes)),
                "attachment_count": len(attachments_by_code.get(str(code), [])) + len(wo_commonfile_by_code.get(str(code), [])),
                "attachment_review_rules": attachment_review_rules,
                "attachment_review_required": bool(attachment_review_rules),
            }
        )

    if enable_visual:
        sup_watermark_cap = _sup_watermark_run_cap()
        if sup_watermark_cap is not None:
            kept: list[dict[str, Any]] = []
            extra: list[dict[str, Any]] = []
            for task in flow_visual_tasks:
                if task.get("task_type") == "sup_watermark":
                    if len(kept) < sup_watermark_cap:
                        kept.append(task)
                    continue
                extra.append(task)
            flow_visual_tasks = extra + kept
        _run_flow_visual_tasks(flow_visual_tasks, record_issues_by_code)
    for record in records:
        code = str(record.get("working_order_code") or "")
        issues = [issue for issue in dedupe_issues(record_issues_by_code.get(code, [])) if not is_excluded_rule(issue.rule_id)]
        attachment_review_rules = sorted(
            {
                issue.rule_id
                for issue in issues
                if issue.rule_id in attachment_review_candidate_rule_ids()
            }
        )
        record["issue_count"] = len(issues)
        record["issues"] = [asdict(issue) for issue in issues]
        record["attachment_review_rules"] = attachment_review_rules
        record["attachment_review_required"] = bool(attachment_review_rules)

    rule_patterns = classify_rule_patterns(records)
    apply_rule_pattern_assessment(records, rule_patterns)

    issue_counter = Counter()
    deterministic_issue_counter = Counter()
    candidate_issue_counter = Counter()
    technical_diagnostic_counter = Counter()
    severity_counter = Counter()
    category_counter = Counter()
    assessment_counter = Counter()
    level_counter = Counter(record["audit_level"] for record in records if record.get("audit_level"))
    attachment_issue_count = 0
    attachment_review_candidate_count = 0
    for record in records:
        record["raw_issue_count"] = record.get("issue_count", len(record.get("issues", [])))
        record["issue_count"] = record.get("scoring_issue_count", 0)
        if record.get("attachment_review_required"):
            attachment_review_candidate_count += 1
        for issue in record["issues"]:
            assessment = issue.get("assessment", "unclassified_issue")
            assessment_counter[assessment] += 1
            if assessment == "technical_diagnostic":
                technical_diagnostic_counter[issue["rule_id"]] += 1
                continue
            issue_counter[issue["rule_id"]] += 1
            severity_counter[issue["severity"]] += 1
            category_counter[issue["category"]] += 1
            if str(issue["rule_id"]).startswith("ATTACHMENT_"):
                attachment_issue_count += 1
        for issue in record.get("deterministic_issues", []):
            deterministic_issue_counter[issue["rule_id"]] += 1
        for issue in record.get("candidate_issues", []):
            candidate_issue_counter[issue["rule_id"]] += 1

    # 无表单统计只覆盖已闭环工单：未闭环（Doing/Wait）本就允许表单尚未提交，
    # 计入会把正常在办工单放大成"数据缺口"（与 FORM_DATA_MISSING 规则口径对齐）。
    no_form_data_records = [
        record
        for record in records
        if not record.get("rf_tables")
        and str(record.get("order_status") or "").strip().lower()
        in FORM_COMPLETED_STATUSES
    ]
    return {
        "audit_info": {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "order_count": len(records),
            "excluded_void_order_count": len(void_current_codes),
            "rule_stage": (
                "deterministic_and_candidate_classification"
                if enable_non_visual
                else ("visual_only" if enable_visual else "rules_disabled")
            ),
            "enable_visual": enable_visual,
            "visual_rule_id": visual_rule_id,
            "enable_non_visual": enable_non_visual,
        },
        "summary": {
            "excluded_void_order_count": len(void_current_codes),
            "audit_level_counts": dict(level_counter),
            "severity_counts": dict(severity_counter),
            "category_counts": dict(category_counter),
            "assessment_counts": dict(assessment_counter),
            "form_data_missing_order_count": len(no_form_data_records),
            "form_data_missing_order_codes": [
                record.get("working_order_code") for record in no_form_data_records[:20]
            ],
            "top_rules": issue_counter.most_common(20),
            "deterministic_top_rules": deterministic_issue_counter.most_common(20),
            "candidate_top_rules": candidate_issue_counter.most_common(20),
            "technical_diagnostic_top_rules": technical_diagnostic_counter.most_common(20),
            "technical_diagnostic_count": sum(technical_diagnostic_counter.values()),
            "common_patterns": [],
            "attachment_issue_count": attachment_issue_count,
            "attachment_review_candidate_count": attachment_review_candidate_count,
        },
        "rule_patterns": rule_patterns,
        "records": records,
    }


def classify_rule_patterns(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    order_count = max(len(records), 1)
    raw_counter = Counter()
    affected_orders: dict[str, set[str]] = defaultdict(set)
    severity_by_rule: dict[str, Counter] = defaultdict(Counter)
    category_by_rule: dict[str, Counter] = defaultdict(Counter)
    order_type_by_rule: dict[str, Counter] = defaultdict(Counter)

    for record in records:
        code = record.get("working_order_code")
        for issue in record.get("issues", []):
            rule_id = issue.get("rule_id")
            raw_counter[rule_id] += 1
            affected_orders[rule_id].add(code)
            severity_by_rule[rule_id][issue.get("severity")] += 1
            category_by_rule[rule_id][issue.get("category")] += 1
            order_type_by_rule[rule_id][record.get("order_type") or "<空>"] += 1

    patterns: dict[str, dict[str, Any]] = {}
    for rule_id, raw_hit_count in raw_counter.items():
        affected_count = len(affected_orders[rule_id])
        affected_ratio = affected_count / order_count
        eligible = rule_id in COMMON_PATTERN_ELIGIBLE_RULES and rule_id not in HARD_ERROR_RULES
        is_common = (
            eligible
            and affected_count >= COMMON_PATTERN_MIN_AFFECTED_ORDERS
            and affected_ratio >= COMMON_PATTERN_ORDER_RATIO
        )
        if is_common:
            pattern_type = "common_pattern"
            recommendation = "命中覆盖面较高，建议先确认是否为系统字段设计、流程常态或历史填报习惯；确认前不作为高风险计分依据。"
        elif rule_id in HARD_ERROR_RULES:
            pattern_type = "deterministic_issue"
            recommendation = "该规则属于硬性结构/逻辑问题，可作为确定性问题处理。"
        else:
            pattern_type = "candidate_issue"
            recommendation = "该规则为疑似异常，可结合样例、RF表、附件和语义审核进一步判断。"

        patterns[rule_id] = {
            "rule_id": rule_id,
            "raw_hit_count": raw_hit_count,
            "affected_order_count": affected_count,
            "affected_order_ratio": round(affected_ratio, 4),
            "pattern_type": pattern_type,
            "eligible_for_common_pattern": eligible,
            "dominant_severity": severity_by_rule[rule_id].most_common(1)[0][0],
            "dominant_category": category_by_rule[rule_id].most_common(1)[0][0],
            "order_type_counts": dict(order_type_by_rule[rule_id]),
            "recommendation": recommendation,
        }
    return patterns


def apply_rule_pattern_assessment(records: list[dict[str, Any]], rule_patterns: dict[str, dict[str, Any]]) -> None:
    for record in records:
        scoring_by_rule: dict[str, dict[str, Any]] = {}
        common_pattern_rules = []
        candidate_rules = []
        deterministic_rules = []

        for issue in record.get("issues", []):
            pattern = rule_patterns.get(issue.get("rule_id"), {})
            pattern_type = pattern.get("pattern_type", "candidate_issue")
            issue["pattern_type"] = pattern_type
            if pattern_type == "common_pattern":
                issue["assessment"] = "common_pattern_pending_calibration"
                issue["score_effect"] = "excluded_pending_calibration"
                common_pattern_rules.append(issue.get("rule_id"))
                continue
            if _requires_semantic_assessment(issue):
                pattern_type = "candidate_issue"
            if pattern_type == "deterministic_issue":
                issue["assessment"] = "deterministic_issue"
                deterministic_rules.append(issue.get("rule_id"))
            else:
                issue["assessment"] = "candidate_issue"
                candidate_rules.append(issue.get("rule_id"))
            issue["score_effect"] = "scored"

            # Score each rule only once per work order, keeping the highest severity.
            existing = scoring_by_rule.get(issue["rule_id"])
            if existing is None or SEVERITY_PENALTY.get(issue["severity"], 0) > SEVERITY_PENALTY.get(existing["severity"], 0):
                scoring_by_rule[issue["rule_id"]] = issue

        scoring_issues = list(scoring_by_rule.values())
        score = severity_score(scoring_issues)
        record["score"] = score
        record["audit_level"] = risk_level(score, scoring_issues)
        record["scoring_issue_count"] = len(scoring_issues)
        record["scoring_issues"] = scoring_issues
        record["common_pattern_rules"] = sorted(set(common_pattern_rules))
        record["candidate_rules"] = sorted(set(candidate_rules))
        record["deterministic_rules"] = sorted(set(deterministic_rules))


def _requires_semantic_assessment(issue: dict[str, Any]) -> bool:
    evidence = issue.get("evidence")
    if not isinstance(evidence, str):
        return False
    return '"needs_semantic_review": true' in evidence or '"needs_semantic_review":true' in evidence


def write_report(audit: dict[str, Any], path: Path) -> None:
    summary = audit["summary"]
    records = audit["records"]
    high_risk = [record for record in records if record["audit_level"] == "高风险"]
    need_fix = [record for record in records if record["audit_level"] == "需补正"]

    lines = [
        "# 最近已完成工单确定性规则审核报告",
        "",
        f"- 生成时间：{audit['audit_info']['generated_at']}",
        f"- 审核阶段：{audit['audit_info']['rule_stage']}",
        f"- 工单数量：{audit['audit_info']['order_count']}",
        "",
        "## 总体分布",
        "",
    ]
    for key, value in summary["audit_level_counts"].items():
        lines.append(f"- {key}：{value}")
    lines.extend(["", "## 问题类别分布", ""])
    for key, value in summary["category_counts"].items():
        lines.append(f"- {key}：{value}")
    lines.extend(["", "## 高频规则", ""])
    for rule_id, count in summary["top_rules"][:10]:
        lines.append(f"- {rule_id}：{count}")
    if summary.get("common_patterns"):
        lines.extend(["", "## 群体常态/规则口径待确认", ""])
        for pattern in summary["common_patterns"][:10]:
            lines.append(
                f"- {pattern['rule_id']}：影响 {pattern['affected_order_count']} 个工单，"
                f"覆盖率 {pattern['affected_order_ratio']:.1%}；{pattern['recommendation']}"
            )

    lines.extend(["", "## 高风险/需补正工单", ""])
    for record in high_risk + need_fix:
        issue_list = record.get("scoring_issues") or record.get("issues") or []
        first_issue = issue_list[0]["message"] if issue_list else ""
        lines.append(
            f"- {record['working_order_code']} | 站点 {record['station_id']} | "
            f"{record['order_type']}/{record['maintenance_type']} | "
            f"{record['audit_level']} | {record['score']}分 | {first_issue}"
        )

    lines.extend(["", "## 后续语义审核输入建议", ""])
    lines.append("- 对存在备注信息量低、报警/故障处置闭环不足的工单，进入大模型语义审核。")
    lines.append("- 语义审核重点判断备注是否覆盖原因、措施、结果，报警是否说明数据有效性和恢复情况。")
    lines.append("- 大模型只消费确定性规则筛出的异常工单，降低成本并减少误判面。")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_semantic_candidates(audit: dict[str, Any]) -> dict[str, Any]:
    semantic_rule_ids = {
        "RF_TW_REMARK_LOW_VALUE",
        "RF_Q_PENDING_NO_REMARK",
        "RF_ENV_TEMP_HUMIDITY_EMPTY",
        "RF_CHECK_TIME_OUTSIDE_RANGE",
        "RF_ABNORMAL_VALUE_NO_REMARK",
    }
    candidates = []
    for record in audit["records"]:
        matched_issues = [
            issue
            for issue in record.get("scoring_issues", [])
            if issue.get("assessment") != "common_pattern_pending_calibration"
            and (issue["rule_id"] in semantic_rule_ids or issue["severity"] == "高")
        ]
        if not matched_issues:
            continue
        candidates.append(
            {
                "working_order_code": record["working_order_code"],
                "station_id": record["station_id"],
                "order_type": record["order_type"],
                "maintenance_type": record["maintenance_type"],
                "finish_time": record["finish_time"],
                "deterministic_score": record["score"],
                "deterministic_level": record["audit_level"],
                "workflow_steps": record["workflow_steps"],
                "rf_tables": record["rf_tables"],
                "semantic_focus": sorted({issue["rule_id"] for issue in matched_issues}),
                "evidence_issues": matched_issues[:12],
            }
        )
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "purpose": "input_candidates_for_llm_semantic_audit",
        "candidate_count": len(candidates),
        "candidates": candidates,
    }


# Phase 2 migration: keep legacy definitions in place for now, but route the
# public engine names through the modular ops_audit package.
classify_rule_patterns = modular_classify_rule_patterns
apply_rule_pattern_assessment = modular_apply_rule_pattern_assessment
write_report = modular_write_report
build_semantic_candidates = modular_build_semantic_candidates
build_semantic_review_tasks = modular_build_semantic_review_tasks
build_semantic_review_results = modular_build_semantic_review_results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--create-time-start")
    parser.add_argument("--create-time-end")
    parser.add_argument("--finish-time-start")
    parser.add_argument("--finish-time-end")
    parser.add_argument("--station-id", action="append", dest="station_ids")
    parser.add_argument("--order-type", action="append", dest="order_types")
    parser.add_argument("--maintenance-type", action="append", dest="maintenance_types")
    parser.add_argument("--working-order-code", action="append", dest="working_order_codes")
    parser.add_argument("--visual-rule-id", help="仅触发一个多模态视觉规则")
    parser.add_argument("--input", type=Path, help="Use an existing fetched dataset JSON instead of querying SQL Server")
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR)
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    if args.input:
        dataset = json.loads(args.input.read_text(encoding="utf-8"))
    else:
        dataset = fetch_dataset(
            WorkOrderDatasetFilter(
                limit=args.limit,
                create_time_start=args.create_time_start,
                create_time_end=args.create_time_end,
                finish_time_start=args.finish_time_start,
                finish_time_end=args.finish_time_end,
                station_ids=args.station_ids,
                order_types=args.order_types,
                maintenance_types=args.maintenance_types,
                working_order_codes=args.working_order_codes,
            )
        )
        (args.output_dir / "latest_finished_work_orders_dataset.json").write_text(
            json.dumps(dataset, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    audit = audit_dataset(dataset, visual_rule_id=args.visual_rule_id)
    (args.output_dir / "latest_finished_work_orders_deterministic_audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    semantic_candidates = build_semantic_candidates(audit)
    (args.output_dir / "latest_finished_work_orders_semantic_candidates.json").write_text(
        json.dumps(semantic_candidates, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    semantic_review_tasks = build_semantic_review_tasks(audit)
    (args.output_dir / "latest_finished_work_orders_semantic_review_tasks.json").write_text(
        json.dumps(semantic_review_tasks, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    semantic_review_results = build_semantic_review_results(audit, dataset)
    (args.output_dir / "latest_finished_work_orders_semantic_review_results.json").write_text(
        json.dumps(semantic_review_results, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    write_report(
        audit,
        args.output_dir / "latest_finished_work_orders_deterministic_report.md",
        dataset=dataset,
    )
    print(json.dumps(audit["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

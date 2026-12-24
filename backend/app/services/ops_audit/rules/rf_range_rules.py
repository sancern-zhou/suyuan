"""RF form range check rules for operations work order audits."""

from __future__ import annotations

import json
import math
import re
from typing import Any

from app.services.ops_audit.config import load_yaml_config
from app.services.ops_audit.models import Issue
from app.services.ops_audit.rules.base import add_issue

RANGE_PROFILES = load_yaml_config("rf_range_profiles.yaml", {})
COMMON_BRAND_ALIASES = RANGE_PROFILES.get("brand_aliases", {})
MONTHLY_GASEOUS_FLOW_FIELDS = [
    ("SO2", "FLOWRANGSO2", ["DISPLAYVALUESO2", "MEASUREDVALUESO2"]),
    ("NO2", "FLOWRANGNO2", ["DISPLAYVALUENO2", "MEASUREDVALUENO2"]),
    ("CO", "FLOWRANGCO", ["DISPLAYVALUECO", "MEASUREDVALUECO"]),
    ("O3", "FLOWRANGO3", ["DISPLAYVALUEO3", "MEASUREDVALUEO3"]),
]
RANGE_UNIT_MISMATCH_RULE_ID = "RF_RANGE_UNIT_MISMATCH"
RANGE_UNIT_AMBIGUOUS_RULE_ID = "RF_RANGE_UNIT_AMBIGUOUS_FLOW"
RANGE_NUMBER_FORMAT_AMBIGUOUS_RULE_ID = "RF_RANGE_NUMBER_FORMAT_AMBIGUOUS"
MONTHLY_GASEOUS_FLOW_RANGE_MISSING_RULE_ID = "RF_M_GASEOUS_FLOW_RANGE_MISSING"


def check_rf_range_values(
    order: dict[str, Any],
    forms: list[tuple[str, dict[str, Any]]],
    issues: list[Issue],
    *,
    range_profiles: dict[str, Any] | None = None,
    range_checks: list[dict[str, Any]] | None = None,
    weekly_only: bool = False,
) -> None:
    """Check RF form range values for completeness and validity.

    This rule identifies:
    - RF_RANGE_OUT_OF_SPEC: check value is outside the source view's brand range
    - RF_RANGE_BY_GAS_TYPE_MISMATCH: gas type doesn't match the table profile
    - RF_RANGE_UNIT_MISMATCH: value unit cannot be compared with the profile unit
    - RF_RANGE_BRAND_PROFILE_UNCOVERED: brand has no configured range for a
      submitted field (technical diagnostic, does not count as a work-order issue)
    - RF_M_GASEOUS_FLOW_RANGE_MISSING: monthly flow range text is missing

    Thresholds are configured via rf_range_profiles.yaml.
    """

    profiles = RANGE_PROFILES if range_profiles is None else range_profiles
    check_value_fields = profiles.get("check_value_fields", {})
    brand_ranges = profiles.get("brand_ranges", {})
    gas_type_mapping = profiles.get("gas_type_mapping", {})
    structured_weekly_profiles = {}
    structured_weekly_profiles.update(profiles.get("o3_weekly_check_profiles", {}))
    structured_weekly_profiles.update(profiles.get("co_weekly_check_profiles", {}))
    structured_weekly_profiles.update(profiles.get("nox_weekly_check_profiles", {}))
    structured_weekly_profiles.update(profiles.get("so2_weekly_check_profiles", {}))
    structured_weekly_profiles.update(profiles.get("pm_weekly_check_profiles", {}))

    row_counts: dict[str, int] = {}
    for table, form in forms:
        row_index = row_counts.get(table, 0)
        row_counts[table] = row_index + 1
        if form.get("_query_error"):
            continue

        if not weekly_only and table == "RF_M_GASEOUSFLOWCHECK":
            _check_monthly_gaseous_flow_range_missing(order, table, form, issues)
            _check_monthly_gaseous_flow_range_text(order, table, form, issues)

        _check_weekly_structured_ranges(
            order, table, form, structured_weekly_profiles, issues,
            common_brand_aliases=profiles.get("brand_aliases", {}),
            range_checks=range_checks, row_index=row_index,
        )
        if weekly_only:
            continue
        _check_gas_type_mismatch(order, table, form, gas_type_mapping, issues)

        if table not in check_value_fields:
            continue

        value_fields = check_value_fields.get(table, [])
        if not value_fields:
            continue

        _check_missing_values(order, table, form, value_fields, issues)
        _check_value_out_of_spec(order, table, form, brand_ranges, gas_type_mapping, issues)


def _check_weekly_structured_ranges(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    profiles: dict[str, Any],
    issues: list[Issue],
    *,
    common_brand_aliases: dict[str, Any] | None = None,
    range_checks: list[dict[str, Any]] | None = None,
    row_index: int = 0,
) -> None:
    profile = profiles.get(table)
    if not profile:
        return

    pollutant_field = str(profile.get("pollutant_field") or "")
    allowed_pollutants = {
        str(item).strip().upper()
        for item in profile.get("pollutant_values", [])
        if str(item).strip()
    }
    pollutant = str(form.get(pollutant_field) or "").strip().upper()
    if allowed_pollutants and pollutant and pollutant not in allowed_pollutants:
        return

    raw_brand = form.get(profile.get("brand_field") or "DEVICEBRAND") or form.get("BRAND")
    model_text = _profile_model_text(form)
    aliases = {**(COMMON_BRAND_ALIASES if common_brand_aliases is None else common_brand_aliases), **profile.get("brand_aliases", {})}
    brand = _normalize_profile_brand(raw_brand, aliases, model_text) or ""
    model_brand = _model_brand_hint(model_text)
    if brand and model_brand and model_brand != brand:
        # A conflicting model is stronger evidence that the selected brand
        # range profile is not trustworthy. Do not turn a profile mismatch
        # into a business abnormal-value issue.
        _add_brand_profile_uncovered_issue(
            order,
            table,
            profile,
            brand,
            _profile_value_fields(form, profile),
            issues,
            reason="brand_model_conflict",
            model_brand=model_brand,
        )
        return

    def record_check(field: str, status: str, spec: dict[str, Any], value: Any) -> None:
        if range_checks is not None:
            bounds = [spec[key] for key in ("min", "max") if spec.get(key) is not None]
            try:
                if not bounds or not all(math.isfinite(float(bound)) for bound in bounds) or not math.isfinite(value):
                    return
                operator = str(spec.get("operator") or "").strip()
                if (operator in {">", ">="} and spec.get("min") is None
                        or operator in {"<", "<="} and spec.get("max") is None
                        or len(bounds) == 2 and float(bounds[0]) > float(bounds[1])):
                    return
            except (TypeError, ValueError, OverflowError):
                return
            range_checks.append({
                "working_order_code": str(order.get("WORKINGORDERCODE") or ""),
                "rule_id": "RF_RANGE_OUT_OF_SPEC", "table": table, "row_index": row_index,
                "field": field, "status": status, "raw_value": form.get(field),
                "normalized_value": value, "expected_range": dict(spec),
            })

    out_of_spec_values = []
    uncovered_fields = []
    unit_ambiguous_fields = []
    format_ambiguous_fields = []
    for field_config in profile.get("fields", []):
        field_name = str(field_config.get("field") or "")
        if not field_name or field_name not in form:
            continue
        value = _parse_numeric(form.get(field_name))
        if value is None:
            if field_config.get("semantic_required_when_blank") and _is_explicit_blank_placeholder(form.get(field_name)):
                _add_blank_structured_value_semantic_candidate(order, table, form, field_config, issues)
            continue
        if _field_model_uncovered(model_text, field_config):
            # 型号未覆盖：品牌档案阈值不适用于该型号（如 AC32e 采样压力 mV 口径、
            # AQMS-400 相关轮温度），按技术诊断登记，不计工单问题。
            uncovered_fields.append(
                {
                    "field": field_name,
                    "label": field_config.get("label") or field_name,
                    "raw_value": form.get(field_name),
                    "reason": "model_range_not_configured",
                    "model": model_text,
                }
            )
            continue
        spec = _structured_range_spec_for_field(form, field_name, field_config, brand)
        if not spec:
            # A submitted value that has no brand/default range must not be
            # silently skipped; record it as a technical diagnostic.
            uncovered_fields.append(
                {
                    "field": field_name,
                    "label": field_config.get("label") or field_name,
                    "raw_value": form.get(field_name),
                }
            )
            continue
        comparison_result = _comparison_text_satisfies_spec(form.get(field_name), spec)
        if comparison_result is True:
            record_check(field_name, "no_issue", spec, value)
            continue
        raw_unit = _extract_value_unit(form.get(field_name))
        unit_status = _unit_comparison_status(raw_unit, spec.get("unit"))
        if unit_status == "incompatible":
            _add_range_unit_mismatch_issue(
                order,
                table,
                profile,
                brand,
                field_config,
                field_name,
                form.get(field_name),
                raw_unit,
                spec,
                issues,
            )
            continue
        converted_value = _convert_structured_value_to_spec_unit(form, field_config, form.get(field_name), value, spec, brand)
        conversion_applied = converted_value is not None and converted_value != value
        if converted_value is not None:
            value = converted_value
        if _is_value_in_spec(value, spec):
            record_check(field_name, "no_issue", spec, value)
            continue
        alternative_flow = next(
            (
                candidate
                for candidate in ([] if raw_unit else _flow_unit_alternatives(value, spec))
                if _is_value_in_spec(candidate[1], spec)
            ),
            None,
        )
        if alternative_flow:
            # 填表单位站点级双义（同型号 48i 有站填 mL/min 面板读数、有站填 L/min）：
            # 无单位读数按另一流量单位读法落在范围内时属单位歧义，不判工单问题，
            # 出技术诊断留痕（2026-11 海丰牛黄山 400 vs 新丰丰城 0.996 双向实证）。
            unit_ambiguous_fields.append(
                {
                    "field": field_name,
                    "label": field_config.get("label") or field_name,
                    "raw_value": form.get(field_name),
                    "readings": {
                        "as_spec_unit": value,
                        "alternative_unit": alternative_flow[0],
                        "alternative_value": alternative_flow[1],
                    },
                    "range": _range_spec_text({"min": spec.get("min"), "max": spec.get("max"), "operator": spec.get("operator"), "unit": spec.get("unit")}),
                }
            )
            continue
        alternative_number = next(
            (
                candidate
                for candidate in _comma_number_readings(form.get(field_name))
                if _is_value_in_spec(candidate[1], spec)
            ),
            None,
        )
        if alternative_number:
            # 带逗号的数值被截成首段数字后越界，但按小数逗号或千分位读法落在范围内：
            # 数值写法有歧义，同样不判工单问题，出技术诊断留痕
            #（2026-12-21 黄沙路边站 "0,502" 被解析成 0 后误报超范围）。
            format_ambiguous_fields.append(
                {
                    "field": field_name,
                    "label": field_config.get("label") or field_name,
                    "raw_value": form.get(field_name),
                    "readings": {
                        "as_parsed": value,
                        "alternative_format": alternative_number[0],
                        "alternative_value": alternative_number[1],
                    },
                    "range": _range_spec_text({"min": spec.get("min"), "max": spec.get("max"), "operator": spec.get("operator"), "unit": spec.get("unit")}),
                }
            )
            continue
        record_check(field_name, "issue", spec, value)
        out_of_spec_values.append(
            {
                "field": field_name,
                "label": field_config.get("label") or field_name,
                "value": value,
                "raw_value": form.get(field_name),
                "min": spec.get("min"),
                "max": spec.get("max"),
                "operator": spec.get("operator"),
                "unit": spec.get("unit", ""),
                "raw_unit": raw_unit,
                "unit_status": unit_status,
                "unit_source": "value" if raw_unit else "profile_default",
                "unit_conversion_applied": conversion_applied,
            }
        )

    if uncovered_fields:
        _add_brand_profile_uncovered_issue(
            order,
            table,
            profile,
            brand,
            uncovered_fields,
            issues,
        )

    if unit_ambiguous_fields:
        first = unit_ambiguous_fields[0]
        evidence = {
            "working_order_code": order.get("WORKINGORDERCODE"),
            "rf_table": table,
            "brand": brand,
            "fields": unit_ambiguous_fields[:20],
            "report_classification": "technical_diagnostic",
            "counts_as_work_order_issue": False,
        }
        add_issue(
            issues,
            RANGE_UNIT_AMBIGUOUS_RULE_ID,
            "一致性",
            "低",
            f"rf.{table}.{first['field']}",
            (
                f"{profile.get('display_name') or table}周检{first['label']}检查值"
                f"({first['raw_value']})按档案单位越界、按另一流量单位读法在范围内，"
                f"填表单位歧义不判问题，建议统一填表单位"
            ),
            json.dumps(evidence, ensure_ascii=False, default=str),
        )

    if format_ambiguous_fields:
        first = format_ambiguous_fields[0]
        evidence = {
            "working_order_code": order.get("WORKINGORDERCODE"),
            "rf_table": table,
            "brand": brand,
            "fields": format_ambiguous_fields[:20],
            "report_classification": "technical_diagnostic",
            "counts_as_work_order_issue": False,
        }
        add_issue(
            issues,
            RANGE_NUMBER_FORMAT_AMBIGUOUS_RULE_ID,
            "一致性",
            "低",
            f"rf.{table}.{first['field']}",
            (
                f"{profile.get('display_name') or table}周检{first['label']}检查值"
                f"({first['raw_value']})按{_NUMBER_FORMAT_LABELS[first['readings']['alternative_format']]}读法为"
                f"{first['readings']['alternative_value']}在范围内、按首段数字读为"
                f"{first['readings']['as_parsed']}越界，数值写法歧义不判问题，建议按小数点规范填写"
            ),
            json.dumps(evidence, ensure_ascii=False, default=str),
        )

    for item in out_of_spec_values:
        handling_record_candidates = _handling_record_candidates(form, item.get("field"))
        evidence = {
            "working_order_code": order.get("WORKINGORDERCODE"),
            "rf_table": table,
            "brand": brand,
            "pollutant_type": form.get(pollutant_field),
            "field": item["field"],
            "field_label": item["label"],
            "observed_value": {
                "raw_value": item["raw_value"],
                "normalized_value": item["value"],
                "raw_unit": item["raw_unit"],
                "normalized_unit": item["unit"],
                "unit_conversion_applied": _unit_conversion_applied(item),
            },
            "expected_range": {
                "min": item["min"],
                "max": item["max"],
                "operator": item["operator"],
                "unit": item["unit"],
                "text": _range_spec_text(item),
            },
            "out_of_spec_values": [item],
            "handling_record_candidates": handling_record_candidates,
            "needs_semantic_review": True,
        }
        add_issue(
            issues,
            "RF_RANGE_OUT_OF_SPEC",
            "表单结果合理性",
            "高",
            f"rf.{table}.{item['field']}",
            (
                f"{profile.get('display_name') or table}周检{item['label']}检查值"
                f"({_out_of_spec_value_text(item)})"
                f"超出{brand or '当前'}品牌正常范围({_range_spec_text(item)})"
            ),
            json.dumps(evidence, ensure_ascii=False, default=str),
        )


def _profile_value_fields(form: dict[str, Any], profile: dict[str, Any]) -> list[dict[str, Any]]:
    fields = []
    for field_config in profile.get("fields", []):
        field_name = str(field_config.get("field") or "")
        if not field_name or field_name not in form:
            continue
        if _parse_numeric(form.get(field_name)) is None:
            continue
        fields.append(
            {
                "field": field_name,
                "label": field_config.get("label") or field_name,
                "raw_value": form.get(field_name),
            }
        )
    return fields


def _add_brand_profile_uncovered_issue(
    order: dict[str, Any],
    table: str,
    profile: dict[str, Any],
    brand: str,
    fields: list[dict[str, Any]],
    issues: list[Issue],
    reason: str = "brand_range_not_configured",
    model_brand: str | None = None,
) -> None:
    if not fields:
        return
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": table,
        "brand": brand,
        "model_brand": model_brand,
        "reason": reason,
        "uncovered_fields": fields,
        "report_classification": "technical_diagnostic",
        "counts_as_work_order_issue": False,
    }
    labels = "、".join(str(item.get("label") or item.get("field")) for item in fields[:5])
    if reason == "brand_model_conflict":
        reason_text = "品牌与型号冲突"
    elif any(item.get("reason") == "model_range_not_configured" for item in fields):
        model_text = next(
            (str(item.get("model") or "") for item in fields if item.get("model")), ""
        )
        reason_text = f"型号{model_text}正常范围未配置"
        evidence["reason"] = "model_range_not_configured"
    else:
        reason_text = "品牌正常范围未配置"
    add_issue(
        issues,
        "RF_RANGE_BRAND_PROFILE_UNCOVERED",
        "一致性",
        "低",
        f"rf.{table}.brand_profile",
        (
            f"{profile.get('display_name') or table}周检{reason_text}"
            f"({brand or '<空>'}): {labels}"
        ),
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _add_range_unit_mismatch_issue(
    order: dict[str, Any],
    table: str,
    profile: dict[str, Any],
    brand: str,
    field_config: dict[str, Any],
    field_name: str,
    raw_value: Any,
    raw_unit: str,
    spec: dict[str, Any],
    issues: list[Issue],
) -> None:
    label = str(field_config.get("label") or field_name)
    spec_unit = str(spec.get("unit") or "").strip()
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": table,
        "brand": brand,
        "field": field_name,
        "label": label,
        "raw_value": raw_value,
        "raw_unit": raw_unit,
        "expected_unit": spec_unit,
        "expected_range": _range_spec_text(
            {
                "min": spec.get("min"),
                "max": spec.get("max"),
                "operator": spec.get("operator"),
                "unit": spec_unit,
            }
        ),
        "report_classification": "technical_diagnostic",
        "counts_as_work_order_issue": False,
    }
    add_issue(
        issues,
        RANGE_UNIT_MISMATCH_RULE_ID,
        "一致性",
        "中",
        f"rf.{table}.{field_name}",
        (
            f"{profile.get('display_name') or table}周检{label}检查值({raw_value})单位为{raw_unit}，"
            f"但{brand}品牌正常范围单位为{spec_unit}，单位不一致，无法进行范围比对"
        ),
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _add_blank_structured_value_semantic_candidate(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    field_config: dict[str, Any],
    issues: list[Issue],
) -> None:
    field_name = str(field_config.get("field") or "")
    label = str(field_config.get("label") or field_name)
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": table,
        "reason_rule_id": "RF_RANGE_VALUE_MISSING",
        "abnormal_field": f"rf.{table}.{field_name}",
        "abnormal_message": f"{label}检查值为空，需要结合备注判断是否有合理免填依据。",
        "remark_candidates": {
            key: form.get(key)
            for key in ("REMARK", "REMARKS", "CHECKREMARK")
            if key in form
        },
        "needs_semantic_review": True,
    }
    add_issue(
        issues,
        "RF_ABNORMAL_VALUE_NO_REMARK",
        "结果合理性",
        "高",
        f"rf.{table}.remark",
        f"RF表单{label}检查值为空，需语义判断备注是否说明免填依据",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _check_missing_values(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    value_fields: list[str],
    issues: list[Issue],
) -> None:
    """Check if expected check values are missing."""

    missing_fields = []
    for field in value_fields:
        if field in form:
            value = form.get(field)
            if value is None or str(value).strip() in {"", "/", "-", "0"}:
                missing_fields.append(field)

    if not missing_fields:
        return

    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": table,
        "missing_fields": missing_fields,
        "all_value_fields": value_fields,
    }

    add_issue(
        issues,
        "RF_RANGE_VALUE_MISSING",
        "表单完整性",
        "高",
        f"rf.{table}.range_values",
        f"RF表单应检项目检查值为空: {', '.join(missing_fields[:3])}",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _check_value_out_of_spec(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    brand_ranges: dict[str, Any],
    gas_type_mapping: dict[str, Any],
    issues: list[Issue],
) -> None:
    """Check if check value exceeds brand normal range."""

    brand = _normalize_brand(form.get("DEVICEBRAND") or form.get("BRAND"))
    if not brand or brand not in brand_ranges:
        return

    gas_type_info = gas_type_mapping.get(table, {})
    if not gas_type_info:
        return

    gas_type = gas_type_info.get("gas_type")
    if not gas_type:
        return

    range_config = brand_ranges.get(brand, {}).get(gas_type)
    if not range_config:
        return

    min_value = range_config.get("min")
    max_value = range_config.get("max")
    unit = range_config.get("unit", "")

    if min_value is None or max_value is None:
        return

    value_candidates = ["DISPLAYVALUE", "MEASUREVALUE", "SENSORVALUE",
                        "PMDISPLAYVALUE", "PMMEASUREVALUE", "PMSENSORVALUE"]

    out_of_spec_values = []
    for field in value_candidates:
        if field in form:
            value = _parse_numeric(form.get(field))
            if value is not None and (value < min_value or value > max_value):
                out_of_spec_values.append({
                    "field": field,
                    "value": value,
                    "min": min_value,
                    "max": max_value,
                })

    if not out_of_spec_values:
        return

    handling_record_candidates = _handling_record_candidates(form)
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": table,
        "brand": brand,
        "gas_type": gas_type,
        "unit": unit,
        "out_of_spec_values": out_of_spec_values,
        "handling_record_candidates": handling_record_candidates,
        "needs_semantic_review": True,
    }

    sample = out_of_spec_values[0]
    add_issue(
        issues,
        "RF_RANGE_OUT_OF_SPEC",
        "表单结果合理性",
        "高",
        f"rf.{table}.value_out_of_spec",
        f"RF表单检查值({sample['value']})超出{brand}品牌{gas_type}正常范围({min_value}-{max_value} {unit})",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _check_monthly_gaseous_flow_range_text(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    issues: list[Issue],
) -> None:
    """Check monthly gas flow display/measured values against range text."""

    out_of_spec_values = []
    for gas_type, range_field, value_fields in MONTHLY_GASEOUS_FLOW_FIELDS:
        parsed_range = _parse_flow_range_text(form.get(range_field))
        if not parsed_range:
            continue
        min_value, max_value, unit = parsed_range
        for field in value_fields:
            value = _parse_numeric(form.get(field))
            if value is None:
                continue
            comparison_value = _normalize_monthly_flow_value_to_range_unit(value, unit, min_value, max_value)
            if comparison_value < min_value or comparison_value > max_value:
                out_of_spec_value = {
                    "gas_type": gas_type,
                    "range_field": range_field,
                    "raw_range": form.get(range_field),
                    "field": field,
                    "value": comparison_value,
                    "min": min_value,
                    "max": max_value,
                    "unit": unit,
                }
                if comparison_value != value:
                    out_of_spec_value["raw_value"] = value
                out_of_spec_values.append(
                    out_of_spec_value
                )

    if not out_of_spec_values:
        return

    handling_record_candidates = _handling_record_candidates(form)
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": table,
        "out_of_spec_values": out_of_spec_values,
        "handling_record_candidates": handling_record_candidates,
        "needs_semantic_review": True,
    }
    sample = out_of_spec_values[0]
    add_issue(
        issues,
        "RF_RANGE_OUT_OF_SPEC",
        "表单结果合理性",
        "高",
        f"rf.{table}.{sample['field']}",
        (
            f"月度气体流量检查{sample['gas_type']} {sample['field']}={sample['value']}"
            f"超出流量范围({sample['min']}-{sample['max']} {sample['unit']})"
        ),
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _check_monthly_gaseous_flow_range_missing(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    issues: list[Issue],
) -> None:
    missing = []
    for gas_type, range_field, _value_fields in MONTHLY_GASEOUS_FLOW_FIELDS:
        if range_field not in form:
            continue
        value = str(form.get(range_field) or "").strip()
        if value in {"", "/", "-", "无", "无此参数", "不适用"}:
            missing.append({"gas_type": gas_type, "field": range_field, "value": value})
    if not missing:
        return

    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": table,
        "missing_ranges": missing,
    }
    gases = "、".join(item["gas_type"] for item in missing)
    fields = "、".join(item["field"] for item in missing)
    add_issue(
        issues,
        MONTHLY_GASEOUS_FLOW_RANGE_MISSING_RULE_ID,
        "表单完整性",
        "高",
        f"rf.{table}.flow_range",
        f"月度气体流量检查{gases}流量范围未填写或无效: {fields}",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _normalize_monthly_flow_value_to_range_unit(
    value: float,
    range_unit: str,
    min_value: float,
    max_value: float,
) -> float:
    canonical_unit = _canonical_unit(range_unit)
    if canonical_unit == "ml/min" and max_value >= 50 and 0 < value < 10:
        return value * 1000
    if canonical_unit == "l/min" and max_value <= 10 and value >= 50:
        return value / 1000
    return value


def _check_gas_type_mismatch(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    gas_type_mapping: dict[str, Any],
    issues: list[Issue],
) -> None:
    """Check configured gas or pollutant type fields against the RF table profile."""

    gas_type_info = gas_type_mapping.get(table, {})
    expected_gas_type = str(gas_type_info.get("gas_type") or "").strip().upper()
    gas_type_field = gas_type_info.get("field")
    if not expected_gas_type or not gas_type_field:
        return

    actual_value = form.get(str(gas_type_field))
    if actual_value is None or str(actual_value).strip() == "":
        return

    actual_gas_type = str(actual_value).strip().upper()
    aliases = {
        str(alias).strip().upper()
        for alias in gas_type_info.get("aliases", [])
        if str(alias).strip()
    }
    allowed_values = aliases | {expected_gas_type}
    if actual_gas_type in allowed_values:
        return

    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": table,
        "field": gas_type_field,
        "actual_gas_type": actual_value,
        "expected_gas_type": expected_gas_type,
        "allowed_values": sorted(allowed_values),
    }
    add_issue(
        issues,
        "RF_RANGE_BY_GAS_TYPE_MISMATCH",
        "一致性",
        "高",
        f"rf.{table}.{gas_type_field}",
        f"RF表单气体类型{actual_value}与{table}配置量程{expected_gas_type}不匹配",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _normalize_brand(brand: Any) -> str | None:
    """Normalize brand name for range lookup."""
    if not brand:
        return None
    brand_str = str(brand).strip().upper()
    if "THERMO" in brand_str or brand_str in {"TE", "热电"}:
        return "THERMO"
    if "API" in brand_str:
        return "API"
    return brand_str


def _normalize_profile_brand(brand: Any, aliases: dict[str, Any], model: Any = None) -> str | None:
    if not brand:
        return None
    brand_text = str(brand).strip()
    if not brand_text:
        return None
    brand_upper = brand_text.upper()
    if brand_upper == "TH":
        return "TH" if _is_tianhong_200xh_model(model) else "THERMO"
    for normalized, values in aliases.items():
        candidates = {str(value).strip().upper() for value in values if str(value).strip()}
        candidates.add(str(normalized).strip().upper())
        if brand_upper in candidates:
            return str(normalized)
    if "THERMO" in brand_upper or brand_upper in {"TE", "热电"}:
        return "THERMO"
    if "API" in brand_upper:
        return "API"
    return brand_upper


def _profile_model_text(form: dict[str, Any]) -> str:
    fields = (
        "DEVICEMODEL",
        "DEVICE_MODEL",
        "MODEL",
        "DEIVCEMODEL",
        "DEMODEL",
        "DEVICEMODELO3",
        "DEVICEMODELNO2",
        "DEVICEMODELSO2",
        "DEVICEMODELCO",
    )
    return " ".join(str(form.get(field) or "") for field in fields).strip()


def _model_brand_hint(model: Any) -> str | None:
    normalized = re.sub(r"[^A-Z0-9]+", "", str(model or "").upper())
    if not normalized:
        return None
    if re.search(r"(?:^|THERMO|TE)(?:42|43|48|49)I(?:PS)?$", normalized) or any(
        token in normalized for token in ("SHARP5030", "5014I")
    ):
        return "THERMO"
    if re.fullmatch(r"T(?:100|200|300|400|500)(?:U)?", normalized):
        return "API"
    if normalized.startswith("AQMS"):
        return "FPI"
    if re.fullmatch(r"200[1-4]H", normalized):
        return "TH"
    return None


def _is_tianhong_200xh_model(model: Any) -> bool:
    model_text = str(model or "").upper()
    return any(marker in model_text for marker in ("2001H", "2002H", "2003H", "2004H"))


def _parse_numeric(value: Any) -> float | None:
    """Parse numeric value from various formats."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if text in {"", "/", "-", "无", "无该项指标", "无此参数"}:
        return None
    match = re.search(r"[-+]?\d+(?:\.\d+)?", text)
    if not match:
        return None
    try:
        return float(match.group(0))
    except (ValueError, TypeError):
        return None


def _is_explicit_blank_placeholder(value: Any) -> bool:
    """True only for an explicitly marked blank ("/", "无", ...), not an empty input.

    The platform uses "/" or "无" to declare a check item not applicable, which
    needs a remark; a truly empty input is treated as "not filled" and stays
    optional (matching the historical PM flow behaviour).
    """
    if value is None:
        return False
    return str(value).strip() in {"/", "-", "无", "无该项指标", "无此参数", "不适用"}


def _convert_value_to_spec_unit(raw_value: Any, numeric: float, spec: dict[str, Any]) -> float | None:
    return _convert_unit(numeric, _extract_value_unit(raw_value), spec.get("unit"))


# 采样管温度上限的通用口径为 ≤50℃；SHARP5030 的加热上限为 60℃。范围比对与
# "采样管温度异常"事实检查（rf_abnormal_remark_rules）共用这一份口径，避免两条规则
# 各写一个数而漂移（2026-12-21 东莞塘厦等 3 站：范围比对已放行，事实检查仍按 50℃ 报错）。
PM_SAMPLE_TUBE_TEMP_DEFAULT_MAX = 50
PM_SAMPLE_TUBE_TEMP_MODEL_MAX = {"SHARP5030": 60}


def _pm_sample_tube_temp_model_max(model_text: Any) -> int | None:
    normalized = str(model_text or "").upper()
    for token, upper in PM_SAMPLE_TUBE_TEMP_MODEL_MAX.items():
        if token in normalized:
            return upper
    return None


def pm_sample_tube_temp_max(form: dict[str, Any]) -> int:
    """采样管温度上限（℃）：型号有更高加热上限的取型号值，否则取通用口径。"""
    model_max = _pm_sample_tube_temp_model_max(_profile_model_text(form))
    return PM_SAMPLE_TUBE_TEMP_DEFAULT_MAX if model_max is None else model_max


def _structured_range_spec_for_field(
    form: dict[str, Any],
    field_name: str,
    field_config: dict[str, Any],
    brand: str,
) -> dict[str, Any] | None:
    spec = (
        _inline_range_spec_for_field(form, field_name)
        or _inline_range_spec_for_label(form, field_config.get("label") or field_name)
        or _model_range_spec_for_field(form, field_config, brand)
        or (field_config.get("ranges") or {}).get(brand)
        or (field_config.get("ranges") or {}).get("default")
    )
    if not spec:
        return None
    spec = dict(spec)
    if (
        brand == "ESA"
        and str(field_config.get("key") or "") in {"reaction_pressure", "sample_pressure"}
        and _canonical_unit(_extract_value_unit(form.get(field_name))) == "hpa"
        and _canonical_unit(spec.get("unit")) == "mv"
    ):
        return None
    temp_max = _pm_sample_tube_temp_model_max(_profile_model_text(form))
    if (
        field_name == "AIRTEMPVALUE"
        and str(field_config.get("key") or "") == "air_temperature"
        and temp_max is not None
    ):
        spec["max"] = temp_max
        spec["operator"] = "<="
        spec["unit"] = spec.get("unit") or "℃"
    return spec


def _convert_structured_value_to_spec_unit(
    form: dict[str, Any],
    field_config: dict[str, Any],
    raw_value: Any,
    numeric: float,
    spec: dict[str, Any],
    brand: str,
) -> float | None:
    converted = _convert_value_to_spec_unit(raw_value, numeric, spec)
    if converted is not None:
        return converted
    raw_unit = _extract_value_unit(raw_value)
    key = str(field_config.get("key") or "")
    target_unit = _canonical_unit(spec.get("unit"))
    if not raw_unit and key == "ozone_flow" and target_unit == "ml/min" and 0 < numeric < 1:
        return numeric * 1000.0
    if not raw_unit and key == "sample_pressure" and brand == "XH" and target_unit == "kpa" and 20 <= numeric <= 35:
        return _convert_unit(numeric, "inHg", "kPa")
    # 字段级「无单位读数按另一量纲读」声明（spec 的 unitless_as_unit/unitless_below）：
    # 该字段现场存在仪表面板量与信号量两套填法且站点长期稳定（如 AF22e 紫外灯光强
    # V 口径 2.6/2.7 与 mV 口径 131/219 并存），无单位读数落在量级阈值内即按声明
    # 单位换算。阈值化声明只在读数小到不可能以规格单位读出时生效，
    # 不会吞掉「120」这类真越界（120 mV 仍判超限）。
    unitless_unit = spec.get("unitless_as_unit")
    unitless_below = spec.get("unitless_below")
    if not raw_unit and unitless_unit and unitless_below is not None:
        if abs(numeric) < float(unitless_below):
            return _convert_unit(numeric, unitless_unit, spec.get("unit"))
    return None


def _normalized_model_text(model: Any) -> str:
    return re.sub(r"[^A-Z0-9]+", "", str(model or "").upper())


def _model_matches(model_text: Any, pattern: Any) -> bool:
    normalized = _normalized_model_text(model_text)
    target = _normalized_model_text(pattern)
    if not normalized or not target:
        return False
    return target in normalized


def _field_model_uncovered(model_text: Any, field_config: dict[str, Any]) -> bool:
    """型号在档案 uncovered_models 名单内：该字段不做品牌阈值比对。"""
    patterns = field_config.get("uncovered_models") or []
    if isinstance(patterns, str):
        patterns = [patterns]
    return any(_model_matches(model_text, pattern) for pattern in patterns)


def _model_range_spec_for_field(
    form: dict[str, Any],
    field_config: dict[str, Any],
    brand: str,
) -> dict[str, Any] | None:
    """型号级阈值（新版设备说明书口径，优先于品牌级阈值）。

    配置形态：
        model_ranges:
          ESA:
            O342E: {min: 500, max: 3000, unit: mV}

    仅当品牌命中且型号子串命中时生效。表单自带的“厂家文件范围”类
    inline 文本仍优先（见 _structured_range_spec_for_field 的解析顺序）。
    """
    model_ranges = field_config.get("model_ranges") or {}
    if not brand or not isinstance(model_ranges, dict):
        return None
    brand_model_ranges = model_ranges.get(brand)
    if not isinstance(brand_model_ranges, dict) or not brand_model_ranges:
        return None
    model_text = _profile_model_text(form)
    for model_pattern, spec in brand_model_ranges.items():
        if isinstance(spec, dict) and _model_matches(model_text, model_pattern):
            return dict(spec)
    return None


def _flow_unit_alternatives(value: float, spec: dict[str, Any]) -> list[tuple[str, float]]:
    """无单位流量读数的其他流量单位读法（L/min ↔ mL/min ↔ L/h）。

    L/h 规格（新版 ESA e 型号）要同时看两种读法：按 L/min 读（×60）与按
    mL/min 读（×60/1000）。工单实测两种都存在——站点 1444 填 0.8（L/min 读法
    48 L/h 合格）、站点 1558 填 579.619（mL/min 读法 34.8 L/h 合格），
    只回算 L/min 会把后者误判成越界（2026-12 核对）。
    """
    unit = _canonical_unit(spec.get("unit"))
    if unit == "l/min":
        return [("ml/min", value / 1000.0)]
    if unit == "ml/min":
        return [("l/min", value * 1000.0)]
    if unit == "l/h":
        return [("l/min", value * 60.0), ("ml/min", value * 60.0 / 1000.0)]
    if unit == "ml/h":
        return [("l/min", value / 60000.0), ("ml/min", value / 60.0)]
    return []


# 纯"数字,数字"文本（半角或全角逗号），不带单位或其他说明
_COMMA_NUMBER = re.compile(r"^\s*([-+]?\d+(?:[,，]\d+)+)\s*$")
_NUMBER_FORMAT_LABELS = {"decimal_comma": "小数逗号", "thousands_separator": "千分位"}


def _comma_number_readings(value: Any) -> list[tuple[str, float]]:
    """带逗号数值的其他读法：小数逗号、千分位。

    ``_parse_numeric`` 只取首段数字，"0,502" 会被静默截成 0。带逗号的写法没有唯一
    读法（"0,502" 读作 0.502 还是 502 取决于填报习惯），这里列出全部读法，由调用方
    判断是否有读法落在正常范围内。
    """
    if value is None or isinstance(value, (int, float)):
        return []
    match = _COMMA_NUMBER.match(str(value))
    if not match:
        return []
    number = match.group(1).replace("，", ",")
    readings = []
    for label, text in (
        ("decimal_comma", number.replace(",", ".")),
        ("thousands_separator", number.replace(",", "")),
    ):
        try:
            readings.append((label, float(text)))
        except ValueError:
            # 多个逗号（"1,234,567"）没有小数逗号读法
            continue
    return readings


def _comparison_text_satisfies_spec(value: Any, spec: dict[str, Any]) -> bool | None:
    if value is None or isinstance(value, (int, float)):
        return None
    text = str(value).strip()
    if not text:
        return None

    match = re.match(r"^\s*(>=|<=|＞=|＜=|≥|≤|＞|＜|>|<)\s*([-+]?\d+(?:\.\d+)?)", text)
    if not match:
        return None

    raw_operator = _normalize_comparison_operator(match.group(1))
    try:
        threshold = float(match.group(2))
    except (ValueError, TypeError):
        return None
    converted_threshold = _convert_unit(threshold, _extract_value_unit(text), spec.get("unit"))
    if converted_threshold is not None:
        threshold = converted_threshold

    spec_operator = str(spec.get("operator") or "").strip()
    min_value = spec.get("min")
    max_value = spec.get("max")

    if raw_operator in {">", ">="} and min_value is not None:
        spec_min = float(min_value)
        if spec_operator == ">":
            if raw_operator == ">" and threshold >= spec_min:
                return True
            if raw_operator == ">=" and threshold > spec_min:
                return True
        if spec_operator == ">=" and threshold >= spec_min:
            return True

    if raw_operator in {"<", "<="} and max_value is not None:
        spec_max = float(max_value)
        if spec_operator == "<":
            if raw_operator == "<" and threshold <= spec_max:
                return True
            if raw_operator == "<=" and threshold < spec_max:
                return True
        if spec_operator == "<=" and threshold <= spec_max:
            return True

    return None


def _extract_value_unit(value: Any) -> str:
    if value is None or isinstance(value, (int, float)):
        return ""
    text = str(value)
    match = re.search(
        r"(In-Hg-A|inHgA|inHg|in-Hg|hPa|HPA|KPa|kPa|mmHg|TORR|torr|PSIA|psia|"
        r"ml/min|mL/min|l/min|L/min|mL/h|L/h|lph|LPH|sccm|SCCM|scc|SLPM|mA|mV|V|%|℃|°C)",
        text,
        flags=re.IGNORECASE,
    )
    return match.group(1) if match else ""


def _unit_comparison_status(source_unit: Any, target_unit: Any) -> str:
    source = _canonical_unit(source_unit)
    target = _canonical_unit(target_unit)
    if not source or not target:
        return "unknown"
    if source == target or _convert_unit(1.0, source, target) is not None:
        return "compatible"
    return "incompatible"


def _convert_unit(value: float, source_unit: Any, target_unit: Any) -> float | None:
    source = _canonical_unit(source_unit)
    target = _canonical_unit(target_unit)
    if not source or not target or source == target:
        return value if source and target and source == target else None
    pressure_to_kpa = {
        "kpa": 1.0,
        "hpa": 0.1,
        "mmhg": 0.133322368,
        "torr": 0.133322368,
        "inhg": 3.38638867,
        "psia": 6.89475729,
    }
    if source in pressure_to_kpa and target in pressure_to_kpa:
        return value * pressure_to_kpa[source] / pressure_to_kpa[target]
    factors = {
        "l/min": {"ml/min": 1000.0, "l/h": 60.0, "ml/h": 60000.0},
        "ml/min": {"l/min": 0.001, "l/h": 0.06, "ml/h": 60.0},
        "l/h": {"l/min": 1.0 / 60.0, "ml/min": 1000.0 / 60.0, "ml/h": 1000.0},
        "ml/h": {"l/h": 0.001, "ml/min": 1.0 / 60.0, "l/min": 1.0 / 60000.0},
        "v": {"mv": 1000.0},
        "mv": {"v": 0.001},
    }
    factor = factors.get(source, {}).get(target)
    if factor is None:
        return None
    return value * factor


def _canonical_unit(unit: Any) -> str:
    text = str(unit or "").strip()
    if not text:
        return ""
    normalized = text.replace("／", "/").replace("升", "L").replace("毫升", "mL")
    lower = normalized.lower()
    if lower in {"l/min", "lpm", "slpm"}:
        return "l/min"
    if lower in {"ml/min", "mlpm", "sccm", "scc"}:
        return "ml/min"
    if lower in {"l/h", "l/hr", "lph"}:
        return "l/h"
    if lower in {"ml/h", "ml/hr"}:
        return "ml/h"
    if lower == "ma":
        return "ma"
    if lower == "v":
        return "v"
    if lower == "mv":
        return "mv"
    if lower in {"℃", "°c", "celsius"}:
        return "celsius"
    if lower == "kpa":
        return "kpa"
    if lower == "hpa":
        return "hpa"
    if lower in {"mmhg"}:
        return "mmhg"
    if lower == "torr":
        return "torr"
    if lower in {"in-hg-a", "inhga", "inhg", "in-hg"}:
        return "inhg"
    if lower == "psia":
        return "psia"
    return lower


def _inline_range_spec_for_field(form: dict[str, Any], field_name: str) -> dict[str, Any] | None:
    row_field = _row_field_for_value_field(field_name)
    if not row_field:
        return None
    return _parse_inline_range_spec(form.get(row_field))


def _inline_range_spec_for_label(form: dict[str, Any], label: Any) -> dict[str, Any] | None:
    label_text = str(label or "").strip()
    if not label_text:
        return None
    for field in ("REMARK", "REMARKS", "CHECKREMARK", "DESCRIPTION"):
        text = str(form.get(field) or "").strip()
        if not text or label_text not in text:
            continue
        for segment in re.split(r"[;；。,\n\r]+", text):
            if label_text not in segment:
                continue
            spec = _parse_inline_range_spec(segment)
            if spec:
                return spec
    return None


def _row_field_for_value_field(field_name: str) -> str | None:
    if not field_name.endswith("VALUE"):
        return None
    return f"{field_name[:-5]}ROW"


def _parse_inline_range_spec(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or "范围" not in text:
        return None
    unit_match = re.search(
        r"(In-Hg-A|inHgA|inHg|in-Hg|hPa|HPA|KPa|kPa|PSIA|psia|mmHg|TORR|torr|"
        r"sccm|SCCM|ml/min|mL/min|L/min|SLPM|mV|V|%)",
        text,
    )
    unit = unit_match.group(1) if unit_match else ""

    range_match = re.search(
        r"([-+]?\d+(?:\.\d+)?)\s*(?:~|～|-|－|—|至|到)\s*([-+]?\d+(?:\.\d+)?)",
        text,
    )
    if range_match:
        left = float(range_match.group(1))
        right = float(range_match.group(2))
        return {"min": min(left, right), "max": max(left, right), "unit": unit, "source": "inline_row"}

    plus_minus_match = re.search(r"([-+]?\d+(?:\.\d+)?)\s*(?:±|\+/-)\s*([-+]?\d+(?:\.\d+)?)", text)
    if plus_minus_match:
        center = float(plus_minus_match.group(1))
        delta = float(plus_minus_match.group(2))
        return {"min": center - delta, "max": center + delta, "unit": unit, "source": "inline_row"}

    return None


def _normalize_comparison_operator(operator: str) -> str:
    return (
        operator.replace("＞=", ">=")
        .replace("＜=", "<=")
        .replace("≥", ">=")
        .replace("≤", "<=")
        .replace("＞", ">")
        .replace("＜", "<")
    )


def _is_value_in_spec(value: float, spec: dict[str, Any]) -> bool:
    operator = str(spec.get("operator") or "").strip()
    min_value = spec.get("min")
    max_value = spec.get("max")
    if operator == ">":
        return min_value is None or value > float(min_value)
    if operator == ">=":
        return min_value is None or value >= float(min_value)
    if operator == "<":
        return max_value is None or value < float(max_value)
    if operator == "<=":
        return max_value is None or value <= float(max_value)
    if min_value is not None and value < float(min_value):
        return False
    if max_value is not None and value > float(max_value):
        return False
    return True


def _range_spec_text(spec: dict[str, Any]) -> str:
    operator = spec.get("operator")
    min_value = spec.get("min")
    max_value = spec.get("max")
    unit = spec.get("unit", "")
    if operator in {">", ">="} and min_value is not None and max_value is None:
        return f"{operator}{min_value} {unit}".strip()
    if operator in {"<", "<="} and max_value is not None and min_value is None:
        return f"{operator}{max_value} {unit}".strip()
    if min_value is not None and max_value is not None:
        return f"{min_value}-{max_value} {unit}".strip()
    if min_value is not None:
        return f">={min_value} {unit}".strip()
    if max_value is not None:
        return f"<={max_value} {unit}".strip()
    return str(unit or "未配置")


def _unit_conversion_applied(item: dict[str, Any]) -> bool:
    if item.get("unit_conversion_applied") is True:
        return True
    raw_unit = _canonical_unit(item.get("raw_unit"))
    normalized_unit = _canonical_unit(item.get("unit"))
    return bool(raw_unit and normalized_unit and raw_unit != normalized_unit)


def _out_of_spec_value_text(item: dict[str, Any]) -> str:
    raw_value = item.get("raw_value")
    if not _unit_conversion_applied(item):
        return str(raw_value)
    normalized_value = item.get("value")
    if isinstance(normalized_value, float):
        normalized_text = f"{normalized_value:g}"
    else:
        normalized_text = str(normalized_value)
    normalized_unit = str(item.get("unit") or "").strip()
    converted = f"{normalized_text} {normalized_unit}".strip()
    return f"{raw_value}，换算为{converted}"


def _parse_flow_range_text(value: Any) -> tuple[float, float, str] | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None

    normalized = (
        text.replace("％", "%")
        .replace("＋", "+")
        .replace("－", "-")
        .replace("—", "-")
        .replace("–", "-")
        .replace("~", "～")
        .replace("至", "～")
        .replace("／", "/")
    )
    normalized = re.sub(r"\s+", "", normalized)
    unit = _extract_flow_unit(normalized)

    plus_minus_match = re.search(
        r"([-+]?\d+(?:\.\d+)?)\s*(?:±|\+/-)\s*([-+]?\d+(?:\.\d+)?)(%)?",
        normalized,
        flags=re.IGNORECASE,
    )
    if plus_minus_match:
        center = float(plus_minus_match.group(1))
        tolerance = float(plus_minus_match.group(2))
        if plus_minus_match.group(3):
            delta = abs(center) * tolerance / 100
        else:
            delta = tolerance
        return center - delta, center + delta, unit

    range_match = re.search(
        r"([-+]?\d+(?:\.\d+)?)\s*(?:～|-)\s*([-+]?\d+(?:\.\d+)?)",
        normalized,
    )
    if not range_match:
        return None
    first = float(range_match.group(1))
    second = float(range_match.group(2))
    return min(first, second), max(first, second), unit


def _handling_record_candidates(form: dict[str, Any], value_field: Any = None) -> dict[str, Any]:
    candidates: dict[str, Any] = {}
    for field, value in form.items():
        if str(field).upper() == "PROCESSTYPE":
            continue
        if _is_handling_record_field(field):
            candidates[str(field)] = value
    for field in _field_specific_remark_fields(value_field):
        if field in form and field not in candidates:
            candidates[field] = form.get(field)
    return candidates


def _field_specific_remark_fields(value_field: Any) -> list[str]:
    field = str(value_field or "").strip()
    if not field:
        return []
    upper = field.upper()
    candidates = []
    if upper.endswith("BCHECKVALUE"):
        candidates.append(field[: -len("BCHECKVALUE")] + "CHECKROW")
    if upper.endswith("VALUE"):
        candidates.append(field[: -len("VALUE")] + "ROW")
    if upper.endswith("CHECKVALUE"):
        candidates.append(field[: -len("CHECKVALUE")] + "CHECKROW")
    candidates.append(f"{field}ROW")
    deduped = []
    for candidate in candidates:
        if candidate and candidate not in deduped:
            deduped.append(candidate)
    return deduped


def _is_handling_record_field(field: Any) -> bool:
    upper = str(field or "").upper()
    tokens = (
        "EXCEPTION",
        "ABNORMAL",
        "HANDLE",
        "HANDLING",
        "PROCESS",
        "DISPOSAL",
        "TREAT",
        "RECORD",
        "REMARK",
        "CHECKREMARK",
        "DESCRIPTION",
        "异常",
        "处理",
        "处置",
        "记录",
        "备注",
        "说明",
    )
    return any(token in upper for token in tokens)


def _extract_flow_unit(text: str) -> str:
    lower = text.lower()
    if re.search(r"(?:ml|毫升)/(?:min|分钟)|(?:ml|毫升)(?:/)?(?:min|分钟)", lower):
        return "ml/min"
    if re.search(r"(?:l|升)/(?:min|分钟)|(?:l|升)(?:/)?(?:min|分钟)", lower):
        return "L/min"
    return ""

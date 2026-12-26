"""OCR-backed attachment content rules for operations work order audits."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Any, Callable

from app.services.ops_audit.models import Issue
from app.services.ops_audit.rules.base import add_issue
from app.services.ops_audit.rules.rf_range_rules import _canonical_unit, _convert_unit
from app.services.ops_audit.semantic.attachment_classifier import classify_attachment_metadata
from app.services.ops_audit.semantic.ocr_adapter import extract_attachment_json
from app.services.ops_audit.semantic.reviewer import check_photo_watermark, review_attachment_quality
from app.services.ops_audit.config import load_attachment_requirements, load_semantic_review_profiles
from app.services.ops_audit.visual_config import flow_visual_enabled_rule_ids, visual_profile, visual_prompt


ATTACHMENT_PROFILE = load_attachment_requirements()
PM_MEMBRANE_VISUAL_RULE_TABLES = {"RF_Q_PM10RUNSTATUSCHECK", "RF_Q_PM25RUNSTATUSCHECK"}
PM_TEMP_PRESSURE_VISUAL_RULE_TABLES = {"RF_Q_PMPRESSURE"}
FLOW_PHOTO_WATERMARK_TIME_RULE_ID = "ATTACHMENT_FLOW_PHOTO_WATERMARK_TIME_MISMATCH"
CLEANING_PHOTO_TIME_RULE_ID = "ATTACHMENT_TW_CLEANING_PHOTO_TIME_OUTSIDE_MAINTENANCE"
HALFYEAR_STATION_PHOTO_DATE_RULE_ID = "ATTACHMENT_HY_STATION_PHOTO_DATE_OUTSIDE_MAINTENANCE"
O3_TRANSFER_SIX_POINT_RULE_ID = "ATTACHMENT_O3_TRANSFER_SIX_POINT_REVIEW"
FLOW_VISUAL_RULE_TABLES = {
    "RF_TW_PmFlowCalibrate",
    "RF_M_GASEOUSFLOWCHECK",
    "RF_Q_GaseousFlowCheck",
    *PM_MEMBRANE_VISUAL_RULE_TABLES,
    *PM_TEMP_PRESSURE_VISUAL_RULE_TABLES,
    "RF_HY_O3VALUEPASS",
}
OCR_RULE_IDS = {
    "ATTACHMENT_CERT_INCOMPLETE",
    "ATTACHMENT_WATERMARK_INCOMPLETE",
    "REPORT_TOC_NOT_UPDATED",
    "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH",
    "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH",
    "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH",
    "ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH",
    "ATTACHMENT_PM_TEMP_PRESSURE_VALUE_MISMATCH",
    O3_TRANSFER_SIX_POINT_RULE_ID,
    FLOW_PHOTO_WATERMARK_TIME_RULE_ID,
    HALFYEAR_STATION_PHOTO_DATE_RULE_ID,
    "RF_REFERENCE_FLOWMETER_CERT_DATE_MISMATCH",
}


def _enabled_flow_visual_rule_ids() -> set[str]:
    # 评测候选实验可以按上下文覆盖启用清单（不改部署配置）；没有覆盖时读部署配置。
    override = flow_visual_enabled_rule_ids()
    if override is not None:
        return override
    configured = load_semantic_review_profiles().get("flow_visual_enabled_rule_ids")
    if not isinstance(configured, list):
        return set(OCR_RULE_IDS)
    return {str(rule_id) for rule_id in configured if str(rule_id).strip()}


def _flow_visual_rule_enabled(rule_id: str) -> bool:
    return rule_id in _enabled_flow_visual_rule_ids()


# 流程图片任务会触发的规则：表单 → 规则。识别分派（_check_flow_visual_values）与
# 评测枚举（工单 × 规则 × 附件案例）共用这一份，避免两处各写一份而走样。
GAS_FLOW_VISUAL_RULE_IDS = (
    "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH",
    "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH",
    FLOW_PHOTO_WATERMARK_TIME_RULE_ID,
)
FLOW_VISUAL_RULES_BY_TABLE: dict[str, tuple[str, ...]] = {
    "RF_TW_PmFlowCalibrate": ("ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH",),
    "RF_HY_O3VALUEPASS": (O3_TRANSFER_SIX_POINT_RULE_ID,),
    "RF_M_GASEOUSFLOWCHECK": GAS_FLOW_VISUAL_RULE_IDS,
    "RF_Q_GaseousFlowCheck": GAS_FLOW_VISUAL_RULE_IDS,
    **{table: ("ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH",) for table in PM_MEMBRANE_VISUAL_RULE_TABLES},
    **{table: ("ATTACHMENT_PM_TEMP_PRESSURE_VALUE_MISMATCH",) for table in PM_TEMP_PRESSURE_VISUAL_RULE_TABLES},
}


def flow_visual_rule_targets(task: dict[str, Any]) -> list[tuple[str, tuple[str, ...]]]:
    """一张流程图片对应的 (表单, 规则) 组合，与识别时的分派同口径。"""
    targets = []
    for table, _form in _forms_for_attachment(task["forms"], task["item"]):
        rules = FLOW_VISUAL_RULES_BY_TABLE.get(table)
        if rules:
            targets.append((table, rules))
    return targets


def flow_visual_recognition_task(rule_id: str, table: str) -> str | None:
    """读数类规则用哪个识别任务；评测据此判断规则是否真的看了这张图。"""
    if rule_id == "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH":
        return "pm_flow_calibration_value"
    if rule_id in GAS_FLOW_VISUAL_RULE_IDS:
        return f"gas_flow_display_value_{table}"
    if rule_id == O3_TRANSFER_SIX_POINT_RULE_ID:
        return "o3_transfer_six_point_review"
    if rule_id == "ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH":
        return f"pm_membrane_value_{table}"
    if rule_id == "ATTACHMENT_PM_TEMP_PRESSURE_VALUE_MISMATCH":
        return f"pm_temp_pressure_value_{table}"
    return None


def _watermark_confidence_min() -> float:
    """水印读数低于此置信度不产生候选（semantic_review.yaml: visual_rules）。"""

    return float(visual_profile()["watermark_confidence_min"])


def _promotion_confidence_min() -> float:
    """识别结果进入复核与清单的最低识别置信度（semantic_review.yaml: visual_rules）。"""

    return float(visual_profile()["promotion_confidence_min"])


def check_attachment_ocr_quality(
    order: dict[str, Any],
    forms: list[tuple[str, dict[str, Any]]],
    attachments: list[dict[str, Any]],
    wo_commonfiles: list[dict[str, Any]],
    issues: list[Issue],
) -> None:
    """Run bounded flow-photo vision checks for attachment contents.

    Certificate, report, and watermark OCR checks are intentionally not
    scheduled here. The current production path only validates flow readings
    recognized from calibration/check photos.
    """

    tasks = build_flow_visual_tasks(order, forms, attachments, wo_commonfiles)
    for task in tasks:
        run_flow_visual_task(task, issues)


def build_halfyear_station_photo_tasks(
    order: dict[str, Any],
    forms: list[tuple[str, dict[str, Any]]],
    details: list[dict[str, Any]],
    attachments: list[dict[str, Any]],
    wo_commonfiles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if (
        order.get("DDWORKINGORDERTYPE") != "Check"
        or order.get("MAINTENANCETYPE") != "HalfYear"
        or not any(table == "RF_HY_STATIONDEVICEMAINTAIN" and not form.get("_query_error") for table, form in forms)
    ):
        return []
    windows = []
    for detail in details:
        if detail.get("PROCESSSTEP") != "CheckOrder":
            continue
        start = _parse_datetime_value(detail.get("PROCESSSTARTDATETIME"))
        end = _parse_datetime_value(detail.get("PROCESSENDDATETIME"))
        if start and end and start <= end:
            windows.append((start.date(), end.date()))
    if not windows:
        return []
    items = _attachment_items(attachments, wo_commonfiles)
    photos = [
        item for item in items
        if str(item.get("typecode") or "").upper().startswith("RF_HY_STATIONDEVICEMAINTAIN")
        and "photo" in set(item.get("types", []))
        and item.get("source_path")
    ]
    max_items = max(1, int(visual_profile()["max_attachments_per_order"]))
    return [
        {"task_type": "halfyear_station_photo_date", "order": order, "item": item, "windows": windows}
        for item in photos[:max_items]
    ]


def build_flow_visual_tasks(
    order: dict[str, Any],
    forms: list[tuple[str, dict[str, Any]]],
    attachments: list[dict[str, Any]],
    wo_commonfiles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build flow-photo vision tasks without calling the vision model."""

    if not _has_flow_visual_forms(forms):
        return []

    items = _attachment_items(attachments, wo_commonfiles)
    if not items:
        return []

    max_items = max(1, int(visual_profile()["max_attachments_per_order"]))
    prioritized_items = _prioritized_items(items)
    flow_items = [
        item
        for item in prioritized_items
        if "photo" in set(item.get("types", []))
        and _is_flow_visual_candidate(item)
        and _monthly_flow_photo_brand_allowed(forms, item)
        # 没有视觉规则消费的照片（如站点维护表的流量检查照片）识别后不进任何比对，
        # 却会占每单识别名额，把排在其后的可比对照片截掉。
        and flow_visual_rule_targets({"forms": forms, "item": item})
    ]
    tasks = []
    for item in flow_items[:max_items]:
        if item.get("source_path"):
            tasks.append({"task_type": "flow_visual", "order": order, "forms": forms, "item": item})
    tasks.extend(_build_reference_flowmeter_certificate_tasks(order, forms, prioritized_items, max_items=max_items))
    return tasks


def run_flow_visual_task(task: dict[str, Any], issues: list[Issue]) -> None:
    """Run one pre-filtered flow-photo vision task."""

    if task.get("task_type") == "two_week_cleaning_photo_time":
        _check_two_week_cleaning_photo_time(task, issues)
        return
    if task.get("task_type") == "halfyear_station_photo_date":
        _check_halfyear_station_photo_date(task, issues)
        return
    if task.get("task_type") == "reference_flowmeter_certificate":
        _check_reference_flowmeter_certificate(task["order"], task["forms"], task, issues)
        return
    _check_flow_visual_values(task["order"], task["forms"], task["item"], issues)


def build_two_week_cleaning_photo_tasks(
    order: dict[str, Any],
    forms: list[tuple[str, dict[str, Any]]],
    attachments: list[dict[str, Any]],
    wo_commonfiles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """构建两周清洗照片的打卡日期核验任务，参照取清洗表单填写的检查日期。

    不用流程时段：2026-12-25 核对历史 146 单，"检查"步骤的起点全部等于建单时间，约六成
    表单的检查时间早于它（现场先清洗拍照、回办公室建单是常态）。拿流程时段比会把正常作业
    判成打卡越界。表单 ``CHECKDATE`` 带时刻、PM10 与 PM2.5 各一行，382 张已识别照片与
    同污染物检查时刻的中位差为 0 分钟。
    """

    if (
        order.get("DDWORKINGORDERTYPE") != "Check"
        or order.get("MAINTENANCETYPE") != "TwoWeek"
        or not any(table == "RF_TW_CleanCuttingHead" and not form.get("_query_error") for table, form in forms)
    ):
        return []

    check_datetimes = _cleaning_check_datetimes(forms)
    if not check_datetimes:
        return []

    items = _attachment_items(attachments, wo_commonfiles)
    photos = [
        item for item in items
        if str(item.get("typecode") or "").upper().startswith("RF_TW_CLEANCUTTINGHEAD")
        and "photo" in set(item.get("types", []))
        and item.get("source_path")
    ]
    max_items = max(1, int(visual_profile()["max_attachments_per_order"]))
    every_check = sorted({value for values in check_datetimes.values() for value in values})
    tasks = []
    for item in photos[:max_items]:
        pollutant = _normalize_pm_pollutant(item.get("typecode"))
        # 照片按污染物对应表单行；辨不出污染物、或该污染物没有表单行时，退回该工单全部检查日期。
        reference = check_datetimes.get(pollutant) if pollutant else None
        if not reference:
            pollutant = None
            reference = every_check
        tasks.append(
            {
                "task_type": "two_week_cleaning_photo_time",
                "order": order,
                "item": item,
                "pollutant": pollutant,
                "form_check_datetimes": reference,
                "check_dates": sorted({value[:10] for value in reference}),
            }
        )
    return tasks


def _cleaning_check_datetimes(forms: list[tuple[str, dict[str, Any]]]) -> dict[str, list[str]]:
    """清洗表单的检查时刻，按污染物归组：``{"PM10": ["2026-12-15 10:52:00"], ...}``。"""

    by_pollutant: dict[str, set[str]] = {}
    for table, form in forms:
        if table != "RF_TW_CleanCuttingHead" or form.get("_query_error"):
            continue
        # 保留检查时刻：证据里要让人看到表单填的具体时间，不能只剩日期。
        check_dt = _parse_datetime_value(form.get("CHECKDATE"))
        if check_dt is None:
            continue
        pollutant = _normalize_pm_pollutant(form.get("PollutantType") or form.get("PM_DeviceType")) or ""
        by_pollutant.setdefault(pollutant, set()).add(check_dt.isoformat(sep=" "))
    return {pollutant: sorted(values) for pollutant, values in by_pollutant.items()}


def _check_two_week_cleaning_photo_time(task: dict[str, Any], issues: list[Issue]) -> None:
    item = task["item"]
    result = extract_attachment_json(
        str(item["source_path"]),
        provider="flow_visual",
        task="two_week_cleaning_photo_time",
        prompt=visual_prompt("two_week_cleaning_photo_time"),
    )
    if result.get("status") != "success":
        # 识别失败要留痕：此前这里静默返回，调用全部 400 时表现成"没有问题"。
        _add_visual_diagnostic_issue(issues, task["order"], "RF_TW_CleanCuttingHead", item, result)
        return
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    confidence = _float_or_none(data.get("watermark_confidence"))
    captured_at = _parse_watermark_datetime(data)
    if confidence is None or confidence < _watermark_confidence_min() or captured_at is None:
        return
    # 只比日期、不设时刻容差（2026-12-25 确认）：同一天即视为当天现场拍摄。
    captured_date = captured_at.date().isoformat()
    check_dates = [str(value) for value in task.get("check_dates") or []]
    if not check_dates or captured_date in check_dates:
        return

    evidence = {
        "working_order_code": task["order"].get("WORKINGORDERCODE"),
        "rf_table": "RF_TW_CleanCuttingHead",
        "pollutant": task.get("pollutant"),
        "filename": item.get("filename"),
        "source": item.get("source_path"),
        "watermark_text": data.get("watermark_text"),
        "captured_at": captured_at.isoformat(sep=" "),
        "captured_date": captured_date,
        "date_only_watermark": not _watermark_has_time(data),
        "watermark_confidence": confidence,
        "vision_image_sha256": result.get("image_sha256"),
        "check_dates": check_dates,
        "form_check_datetimes": [str(value) for value in task.get("form_check_datetimes") or []],
    }
    shown = "、".join(check_dates)
    add_issue(
        issues,
        CLEANING_PHOTO_TIME_RULE_ID,
        "附件时间一致性",
        "中",
        "attachment.RF_TW_CleanCuttingHead.watermark_datetime",
        f"两周清洗照片打卡日期 {captured_date} 与表单填写的检查日期 {shown} 不在同一天",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _check_halfyear_station_photo_date(task: dict[str, Any], issues: list[Issue]) -> None:
    item = task["item"]
    result = extract_attachment_json(
        str(item["source_path"]),
        provider="flow_visual",
        task="halfyear_station_photo_date",
        prompt=visual_prompt("halfyear_station_photo_date"),
    )
    if result.get("status") != "success":
        _add_visual_diagnostic_issue(issues, task["order"], "RF_HY_STATIONDEVICEMAINTAIN", item, result)
        return
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    confidence = _float_or_none(data.get("watermark_confidence"))
    captured = _parse_date_value(data.get("watermark_date")) or _parse_date_value(data.get("watermark_text"))
    if confidence is None or confidence < _watermark_confidence_min() or captured is None:
        return
    if any(start <= captured <= end for start, end in task["windows"]):
        return
    evidence = {
        "working_order_code": task["order"].get("WORKINGORDERCODE"),
        "rf_table": "RF_HY_STATIONDEVICEMAINTAIN",
        "filename": item.get("filename"),
        "source": item.get("source_path"),
        "watermark_date": captured.isoformat(),
        "watermark_text": data.get("watermark_text"),
        "watermark_confidence": confidence,
        "vision_image_sha256": result.get("image_sha256"),
        "maintenance_date_windows": [
            {"start": start.isoformat(), "end": end.isoformat()} for start, end in task["windows"]
        ],
    }
    add_issue(
        issues,
        HALFYEAR_STATION_PHOTO_DATE_RULE_ID,
        "附件时间一致性",
        "中",
        "attachment.RF_HY_STATIONDEVICEMAINTAIN.watermark_date",
        f"站点设备半年维护照片水印日期{captured.isoformat()}不在维护日期范围内",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _check_certificate(order: dict[str, Any], item: dict[str, Any], issues: list[Issue]) -> None:
    review = review_attachment_quality(str(item["source_path"]), "cert")
    if review.get("unreviewed"):
        return
    if review.get("ocr_result", {}).get("status") != "success":
        return
    if review.get("is_complete", True):
        return
    _add_attachment_issue(
        issues,
        "ATTACHMENT_CERT_INCOMPLETE",
        "证书只附封面或不完整",
        order,
        item,
        review,
    )


def _check_report(order: dict[str, Any], item: dict[str, Any], issues: list[Issue]) -> None:
    review = review_attachment_quality(str(item["source_path"]), "report")
    if review.get("unreviewed"):
        return
    if review.get("ocr_result", {}).get("status") != "success":
        return
    issue_text = " ".join(str(issue) for issue in review.get("issues", []))
    if review.get("is_complete", True) or "目录" not in issue_text:
        return
    _add_attachment_issue(
        issues,
        "REPORT_TOC_NOT_UPDATED",
        "报告目录未更新",
        order,
        item,
        review,
    )


def _check_photo(order: dict[str, Any], item: dict[str, Any], issues: list[Issue]) -> None:
    review = check_photo_watermark(str(item["source_path"]))
    if review.get("ocr_result", {}).get("status") != "success":
        return
    if review.get("has_date"):
        return
    _add_attachment_issue(
        issues,
        "ATTACHMENT_WATERMARK_INCOMPLETE",
        "照片水印时间缺日期",
        order,
        item,
        review,
    )


def _check_flow_visual_values(
    order: dict[str, Any],
    forms: list[tuple[str, dict[str, Any]]],
    item: dict[str, Any],
    issues: list[Issue],
) -> None:
    for table, form in _forms_for_attachment(forms, item):
        if form.get("_query_error"):
            continue
        # 分派表与 FLOW_VISUAL_RULES_BY_TABLE 的键同源：新增表单只改一处。
        checker = _FLOW_VISUAL_CHECKERS_BY_TABLE.get(table)
        if checker is not None:
            checker(order, table, form, item, issues)


def _check_o3_transfer_six_point_visual(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    item: dict[str, Any],
    issues: list[Issue],
) -> None:
    """Review O3 transfer screenshots for stale six-point results.

    This is intentionally a manual-review rule: the model must explicitly see
    an updated initial concentration and stale transfer rows at high
    confidence before an issue is emitted.
    """

    if not _flow_visual_rule_enabled(O3_TRANSFER_SIX_POINT_RULE_ID):
        return
    filename_text = str(item.get("filename") or "").upper().replace(" ", "")
    # Individual concentration/zero-point photos are evidence for a single
    # transfer point, not the six-row transfer summary this rule audits.
    if any(token in filename_text for token in ("实测", "零点", "流量测", "流量示")):
        return
    result = extract_attachment_json(
        str(item["source_path"]),
        provider="flow_visual",
        task="o3_transfer_six_point_review",
        prompt=visual_prompt("o3_transfer_six_point_review", filename=item.get("filename")),
    )
    if result.get("status") != "success":
        _add_visual_diagnostic_issue(issues, order, table, item, result)
        return
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    confidence = _float_or_none(data.get("confidence"))
    if not data.get("is_o3_transfer_record") or confidence is None or confidence < _promotion_confidence_min():
        return
    if data.get("initial_concentration_updated") is not True or data.get("six_results_refreshed") is not False:
        return

    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": table,
        "attachment_filename": item.get("filename"),
        "attachment_source": item.get("source_path"),
        "initial_concentration": data.get("initial_concentration"),
        "initial_concentration_updated": data.get("initial_concentration_updated"),
        "six_results_count": data.get("six_results_count"),
        "six_results_refreshed": data.get("six_results_refreshed"),
        "stale_result_rows": data.get("stale_result_rows") or [],
        "vision_confidence": confidence,
        "vision_reason": data.get("reason"),
        "needs_manual_review": True,
    }
    add_issue(
        issues,
        O3_TRANSFER_SIX_POINT_RULE_ID,
        "附件质量问题",
        "中",
        f"attachment.vision.{O3_TRANSFER_SIX_POINT_RULE_ID}",
        "O3初始浓度更新后，六次传递结果疑似未全部重新更新，需人工复核",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _build_reference_flowmeter_certificate_tasks(
    order: dict[str, Any],
    forms: list[tuple[str, dict[str, Any]]],
    items: list[dict[str, Any]],
    *,
    max_items: int,
) -> list[dict[str, Any]]:
    if not any(table == "RF_M_GASEOUSFLOWCHECK" and not form.get("_query_error") for table, form in forms):
        return []
    monthly_items = [item for item in items if _is_monthly_gaseous_flow_attachment(item)]
    certificate_items = [item for item in monthly_items if _is_reference_flowmeter_certificate_candidate(item)]
    material_items = [item for item in monthly_items if _is_reference_flowmeter_material_candidate(item)]
    if not certificate_items or not material_items:
        return []
    return [
        {
            "task_type": "reference_flowmeter_certificate",
            "order": order,
            "forms": forms,
            "certificate_items": certificate_items[:max_items],
            "material_items": material_items[:max_items],
        }
    ]


def _check_reference_flowmeter_certificate(
    order: dict[str, Any],
    forms: list[tuple[str, dict[str, Any]]],
    task: dict[str, Any],
    issues: list[Issue],
) -> None:
    if not any(table == "RF_M_GASEOUSFLOWCHECK" and not form.get("_query_error") for table, form in forms):
        return
    material_reviews = [
        _extract_reference_flowmeter_material(item)
        for item in task.get("material_items", [])
        if item.get("source_path")
    ]
    material_reviews = [review for review in material_reviews if review.get("is_reference_flowmeter_material") and review.get("factory_code")]
    if not material_reviews:
        return

    certificate_reviews = [
        _extract_reference_flowmeter_certificate(item)
        for item in task.get("certificate_items", [])
        if item.get("source_path")
    ]
    certificate_reviews = [review for review in certificate_reviews if review.get("is_flowmeter_certificate") and review.get("factory_code")]
    if not certificate_reviews:
        return

    comparisons = []
    for material in material_reviews:
        material_code = _normalize_factory_code(material.get("factory_code"))
        if not material_code:
            continue
        matched_certificate = next(
            (
                certificate
                for certificate in certificate_reviews
                if _normalize_factory_code(certificate.get("factory_code")) == material_code
            ),
            None,
        )
        if not matched_certificate:
            continue
        comparisons.extend(_compare_reference_flowmeter_dates(material, matched_certificate))

    mismatches = [
        comparison
        for comparison in comparisons
        if comparison.get("status") in {"mismatch", "missing_certificate_date", "missing_material_date", "missing_date"}
    ]
    if not mismatches:
        return
    first = mismatches[0]
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": "RF_M_GASEOUSFLOWCHECK",
        "comparisons": comparisons,
    }
    add_issue(
        issues,
        "RF_REFERENCE_FLOWMETER_CERT_DATE_MISMATCH",
        "时间合理性",
        "高",
        f"attachment.reference_flowmeter_certificate.{first.get('field')}",
        "月度气态流量检查参考流量计资料与匹配证书首页校准日期不一致或证书首页未提取到校准日期",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _extract_reference_flowmeter_material(item: dict[str, Any]) -> dict[str, Any]:
    result = extract_attachment_json(
        str(item["source_path"]),
        provider="document",
        task="monthly_reference_flowmeter_material",
        prompt=(
            f"附件文件名：{item.get('filename') or ''}。"
            "请判断该附件是否为月度气态流量检查中的参考流量计资料、流量计资料、标准流量计资料或参考标准器资料。"
            "如是，请提取参考流量计出厂编号/设备编号、上次校准日期、下次校准日期或有效期至。"
            "只输出JSON，格式："
            "{\"is_reference_flowmeter_material\": true/false, "
            "\"factory_code\": \"出厂编号或空\", "
            "\"last_calibration_date\": \"YYYY-MM-DD或空\", "
            "\"next_calibration_date\": \"YYYY-MM-DD或空\", "
            "\"confidence\": 0到1, \"reason\": \"简短依据\"}"
        ),
    )
    data = result.get("data") if result.get("status") == "success" else {}
    return {
        **(data if isinstance(data, dict) else {}),
        "source_filename": item.get("filename"),
        "source_path": item.get("source_path"),
        "ocr_status": result.get("status"),
    }


def _extract_reference_flowmeter_certificate(item: dict[str, Any]) -> dict[str, Any]:
    result = extract_attachment_json(
        str(item["source_path"]),
        provider="document",
        task="reference_flowmeter_certificate",
        prompt=(
            f"附件文件名：{item.get('filename') or ''}。"
            "只识别证书首页，不要识别或推断后续页面。"
            "请判断首页是否为流量计、参考流量计、标准流量计或质量流量计的校准/检定证书。"
            "请只提取首页中明确出现的设备出厂编号/序列号、校准日期或检定日期、有效期至或建议下次校准日期。"
            "如果首页没有对应日期字段，请返回空字符串，不要根据附件文件名、其他页面或常规有效期推断日期。"
            "只输出JSON，格式："
            "{\"is_flowmeter_certificate\": true/false, "
            "\"factory_code\": \"出厂编号或序列号或空\", "
            "\"calibration_date\": \"YYYY-MM-DD或空\", "
            "\"valid_until\": \"YYYY-MM-DD或空\", "
            "\"next_calibration_date\": \"YYYY-MM-DD或空\", "
            "\"confidence\": 0到1, \"reason\": \"简短依据\"}"
        ),
    )
    data = result.get("data") if result.get("status") == "success" else {}
    if isinstance(data, dict) and not data.get("factory_code"):
        data = {**data, "factory_code": _factory_code_from_filename(str(item.get("filename") or ""))}
    if isinstance(data, dict) and _is_reference_flowmeter_certificate_candidate(item):
        data = {**data, "is_flowmeter_certificate": bool(data.get("is_flowmeter_certificate", True))}
    return {
        **(data if isinstance(data, dict) else {}),
        "source_filename": item.get("filename"),
        "source_path": item.get("source_path"),
        "ocr_status": result.get("status"),
    }


def _compare_reference_flowmeter_dates(material: dict[str, Any], certificate: dict[str, Any]) -> list[dict[str, Any]]:
    comparisons = []
    last_material = _parse_date_text(material.get("last_calibration_date"))
    cert_calibration = _parse_date_text(certificate.get("calibration_date"))
    if last_material and cert_calibration:
        comparisons.append(
            _reference_date_comparison(
                "last_calibration_date",
                material,
                certificate,
                last_material,
                cert_calibration,
            )
        )
    elif last_material:
        comparisons.append(
            _reference_missing_certificate_date(
                "last_calibration_date",
                material,
                certificate,
                last_material,
            )
        )
    elif cert_calibration:
        comparisons.append(
            _reference_missing_material_date(
                "last_calibration_date",
                material,
                certificate,
                cert_calibration,
            )
        )
    else:
        comparisons.append(
            _reference_missing_both_date(
                "last_calibration_date",
                material,
                certificate,
            )
        )
    next_material = _parse_date_text(material.get("next_calibration_date"))
    cert_next = _parse_date_text(certificate.get("next_calibration_date")) or _parse_date_text(certificate.get("valid_until"))
    if next_material and cert_next:
        comparisons.append(
            _reference_date_comparison(
                "next_calibration_date",
                material,
                certificate,
                next_material,
                cert_next,
            )
        )
    elif next_material:
        comparisons.append(
            _reference_missing_certificate_date(
                "next_calibration_date",
                material,
                certificate,
                next_material,
            )
        )
    elif cert_next:
        comparisons.append(
            _reference_missing_material_date(
                "next_calibration_date",
                material,
                certificate,
                cert_next,
            )
        )
    else:
        comparisons.append(
            _reference_missing_both_date(
                "next_calibration_date",
                material,
                certificate,
            )
        )
    return comparisons


def _reference_date_comparison(
    field: str,
    material: dict[str, Any],
    certificate: dict[str, Any],
    material_date: str,
    certificate_date: str,
) -> dict[str, Any]:
    return {
        "field": field,
        "factory_code": material.get("factory_code"),
        "material_date": material_date,
        "certificate_date": certificate_date,
        "status": "match" if material_date == certificate_date else "mismatch",
        "material_filename": material.get("source_filename"),
        "certificate_filename": certificate.get("source_filename"),
    }


def _reference_missing_certificate_date(
    field: str,
    material: dict[str, Any],
    certificate: dict[str, Any],
    material_date: str,
) -> dict[str, Any]:
    return {
        "field": field,
        "factory_code": material.get("factory_code"),
        "material_date": material_date,
        "certificate_date": "",
        "status": "missing_certificate_date",
        "reason": "证书首页OCR未提取到对应校准日期信息",
        "material_filename": material.get("source_filename"),
        "certificate_filename": certificate.get("source_filename"),
        "certificate_ocr_status": certificate.get("ocr_status"),
    }


def _reference_missing_material_date(
    field: str,
    material: dict[str, Any],
    certificate: dict[str, Any],
    certificate_date: str,
) -> dict[str, Any]:
    return {
        "field": field,
        "factory_code": material.get("factory_code"),
        "material_date": "",
        "certificate_date": certificate_date,
        "status": "missing_material_date",
        "reason": "参考流量计资料OCR未提取到对应校准日期信息",
        "material_filename": material.get("source_filename"),
        "certificate_filename": certificate.get("source_filename"),
        "material_ocr_status": material.get("ocr_status"),
    }


def _reference_missing_both_date(
    field: str,
    material: dict[str, Any],
    certificate: dict[str, Any],
) -> dict[str, Any]:
    return {
        "field": field,
        "factory_code": material.get("factory_code"),
        "material_date": "",
        "certificate_date": "",
        "status": "missing_date",
        "reason": "参考流量计资料或证书首页OCR未提取到对应校准日期信息",
        "material_filename": material.get("source_filename"),
        "certificate_filename": certificate.get("source_filename"),
        "material_ocr_status": material.get("ocr_status"),
        "certificate_ocr_status": certificate.get("ocr_status"),
    }


def _check_pm_flow_calibration_visual(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    item: dict[str, Any],
    issues: list[Issue],
) -> None:
    if not _flow_visual_rule_enabled("ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH"):
        return

    result = extract_attachment_json(
        str(item["source_path"]),
        provider="flow_visual",
        task="pm_flow_calibration_value",
        prompt=visual_prompt("pm_flow_calibration_value"),
    )
    if result.get("status") != "success":
        _add_visual_diagnostic_issue(issues, order, table, item, result)
        return
    data = result.get("data") or {}
    if not data.get("is_flow_calibration_photo"):
        return
    _check_flow_photo_watermark_time(order, table, form, item, result, issues)

    comparisons = []
    calibration_fields = _pm_flow_calibration_comparison_fields(item)
    for label, reading in (("before_flow", data.get("before_flow")), ("after_flow", data.get("after_flow"))):
        comparisons.extend(_compare_pm_flow_reading(label, reading, data.get("unit"), form, calibration_fields))
    if not comparisons:
        # 照片没有校准前/后标识时，模型把读数只放进 visible_flow_values、前后字段留空
        # （M3 首批 13 张里 9 张），此前这些照片一次比对都不发生。可见读数对同一组校准字段
        # 比对，口径不变：任一字段一致即视为与记录一致。模型给了前/后读数时仍以它为准。
        for entry in data.get("visible_flow_values") or []:
            if isinstance(entry, dict):
                comparisons.extend(
                    _compare_pm_flow_reading(
                        "visible_flow", entry.get("value"), entry.get("unit") or data.get("unit"),
                        form, calibration_fields,
                    )
                )
    comparisons = _prefer_matched_comparisons(comparisons)
    violations = [item for item in comparisons if item.get("status") == "mismatch"]
    if not violations:
        if not comparisons:
            # 一次可比对的读数都没有：单位不可比时留痕，说明"没有比对"而不是"核对一致"。
            _add_unit_incomparable_diagnostic(
                issues, order, table, item,
                _incomparable_flow_readings(("before_flow", data.get("before_flow"), data.get("unit")),
                                            ("after_flow", data.get("after_flow"), data.get("unit")),
                                            *[("visible_flow", entry.get("value"), entry.get("unit") or data.get("unit"))
                                              for entry in data.get("visible_flow_values") or [] if isinstance(entry, dict)]),
            )
        return

    _add_visual_value_issue(
        issues,
        "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH",
        "流量校准前后照片读数与表单填写值不一致",
        order,
        table,
        item,
        result,
        comparisons,
    )


def _check_gas_flow_display_visual(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    item: dict[str, Any],
    issues: list[Issue],
) -> None:
    allowed_gases = _monthly_flow_allowed_gases(form) if table == "RF_M_GASEOUSFLOWCHECK" else None
    if allowed_gases is not None and not allowed_gases:
        return
    display_rule_enabled = _flow_visual_rule_enabled("ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH")
    measured_rule_enabled = _flow_visual_rule_enabled("ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH")
    if not display_rule_enabled and not measured_rule_enabled:
        return

    result = extract_attachment_json(
        str(item["source_path"]),
        provider="flow_visual",
        task=f"gas_flow_display_value_{table}",
        prompt=visual_prompt("gas_flow_display_value", filename=item.get("filename")),
    )
    if result.get("status") != "success":
        _add_visual_diagnostic_issue(issues, order, table, item, result)
        return
    data = result.get("data") or {}
    if not data.get("is_gas_flow_panel_photo"):
        return
    _check_flow_photo_watermark_time(order, table, form, item, result, issues)

    display_values = data.get("display_values") if isinstance(data.get("display_values"), dict) else {}
    measured_values = data.get("measured_values") if isinstance(data.get("measured_values"), dict) else {}
    display_units = data.get("display_units") if isinstance(data.get("display_units"), dict) else {}
    measured_units = data.get("measured_units") if isinstance(data.get("measured_units"), dict) else {}
    display_comparisons = []
    measured_comparisons = []
    photo_value_role = _gas_flow_photo_value_role(item)
    filename_pollutants = _gas_flow_filename_pollutants(item)
    if table == "RF_M_GASEOUSFLOWCHECK":
        for gas in ("SO2", "NO2", "CO", "O3"):
            if filename_pollutants and gas not in filename_pollutants:
                continue
            if gas not in allowed_gases:
                continue
            form_unit = _monthly_flow_form_unit(form, gas)
            if photo_value_role != "measured":
                display_comparisons.extend(
                    _compare_monthly_flow_reading(
                        gas,
                        display_values.get(gas),
                        display_units.get(gas),
                        form_unit,
                        form,
                        [f"DISPLAYVALUE{gas}"],
                    )
                )
            if photo_value_role != "display":
                measured_comparisons.extend(
                    _compare_monthly_measured_flow_candidates(
                        gas,
                        form,
                        measured_values.get(gas),
                        (
                            display_values.get(gas)
                            if photo_value_role == "measured" and measured_values.get(gas) is not None
                            else None
                        ),
                        measured_unit=measured_units.get(gas),
                        alternate_unit=display_units.get(gas),
                        form_unit=form_unit,
                    )
                )
    elif table == "RF_Q_GaseousFlowCheck":
        point_role = _quarterly_flow_point_role(item)
        if point_role is None:
            return
        point, photo_role = point_role
        # 文件名没写角色（``8500流量``）：读数与示值、测值任一槽位一致即确认；都对不上才报，
        # 归测值规则（这类照片与示值照片成对拍摄，拍的是流量计）。没辨出点位（``实测8.5L``）：
        # 与该角色的全部点位比对。
        roles = (photo_role,) if photo_role else ("measured", "display")
        points = (point,) if point else _QUARTERLY_FLOW_POINTS
        # 手持流量计照片读数与表单誊写值的实测偏差可达 ~1.4%（80.84 对 79.71），
        # 全局 1% 容差会把这类正常照片判成不一致；季度分支用独立容差（候选变量）。
        relative_tolerance = visual_profile()["quarterly_value_rel_tolerance"]
        rows = []
        for role in roles:
            prefix = "DF" if role == "display" else "RF"
            fields = [f"{prefix}_Valuve_{name}" for name in points]
            for reading, unit in _quarterly_flow_reading_candidates(data, point, role):
                rows.extend(
                    _compare_visual_value(
                        f"{role}_{point or 'any'}",
                        reading,
                        form,
                        fields,
                        relative_tolerance=relative_tolerance,
                        unit=unit,
                    )
                )
        rows = _prefer_matched_comparisons(rows)
        display_comparisons = rows if photo_role == "display" else []
        measured_comparisons = rows if photo_role in ("measured", None) else []

    display_violations = [item for item in display_comparisons if item.get("status") == "mismatch"]
    if display_rule_enabled and display_violations:
        _add_visual_value_issue(
            issues,
            "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH",
            "气体流量检查照片仪器显示值与表单填写值不一致",
            order,
            table,
            item,
            result,
            display_comparisons,
        )

    measured_violations = [item for item in measured_comparisons if item.get("status") == "mismatch"]
    if measured_rule_enabled and measured_violations:
        _add_visual_value_issue(
            issues,
            "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH",
            "气体流量检查照片流量计测量值与表单填写值不一致",
            order,
            table,
            item,
            result,
            measured_comparisons,
        )

    if not display_comparisons and not measured_comparisons and table == "RF_M_GASEOUSFLOWCHECK":
        # 一次可比对的读数都没有时，单位不可比要留痕：没有比对不等于核对一致。
        _add_unit_incomparable_diagnostic(
            issues, order, table, item,
            [
                row
                for gas in ("SO2", "NO2", "CO", "O3")
                for row in _incomparable_flow_readings(
                    (f"display_{gas}", display_values.get(gas), display_units.get(gas)),
                    (f"measured_{gas}", measured_values.get(gas), measured_units.get(gas)),
                )
            ],
        )


def _check_pm_membrane_visual(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    item: dict[str, Any],
    issues: list[Issue],
) -> None:
    if not _flow_visual_rule_enabled("ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH"):
        return

    if not _is_pm_membrane_visual_candidate(item):
        return

    result = extract_attachment_json(
        str(item["source_path"]),
        provider="flow_visual",
        task=f"pm_membrane_value_{table}",
        prompt=visual_prompt("pm_membrane_value", filename=item.get("filename")),
    )
    if result.get("status") != "success":
        _add_visual_diagnostic_issue(issues, order, table, item, result)
        return
    data = result.get("data") or {}
    if not data.get("is_pm_membrane_photo"):
        return

    profile = _pm_membrane_profile(table)
    if not profile:
        return

    comparisons = _membrane_value_comparisons(data, form, profile)

    value_violations = [item for item in comparisons if item.get("status") == "mismatch"]
    if value_violations:
        _add_visual_value_issue(
            issues,
            "ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH",
            "颗粒物校准膜照片读数与表单填写值不一致",
            order,
            table,
            item,
            result,
            comparisons,
        )


def _check_pm_temp_pressure_visual(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    item: dict[str, Any],
    issues: list[Issue],
) -> None:
    if not _flow_visual_rule_enabled("ATTACHMENT_PM_TEMP_PRESSURE_VALUE_MISMATCH"):
        return

    if not _is_pm_temp_pressure_visual_candidate(item):
        return

    result = extract_attachment_json(
        str(item["source_path"]),
        provider="flow_visual",
        task=f"pm_temp_pressure_value_{table}",
        prompt=visual_prompt("pm_temp_pressure_value", filename=item.get("filename")),
    )
    if result.get("status") != "success":
        _add_visual_diagnostic_issue(issues, order, table, item, result)
        return
    data = result.get("data") or {}
    if not data.get("is_pm_temp_pressure_photo"):
        return

    values = data.get("values") if isinstance(data.get("values"), dict) else {}
    filename_profile = _pm_temp_pressure_filename_profile(item)
    comparisons = []
    for pollutant in filename_profile["pollutants"]:
        pollutant_values = values.get(pollutant) if isinstance(values.get(pollutant), dict) else {}
        for metric, field_label, has_flag in (
            ("temperature", "TEMP", "temperature"),
            ("pressure", "PRES", "pressure"),
        ):
            if not filename_profile[has_flag]:
                continue
            reading = _pm_temp_pressure_value_for_role(pollutant_values, metric, filename_profile["value_role"])
            rows = []
            for slot in ("1", "2"):
                rows.extend(
                    _compare_pm_temp_pressure_value(
                        f"{pollutant}.{metric}_{filename_profile['value_role']}",
                        reading,
                        form,
                        f"{pollutant}CHECK{field_label}{slot}VALUE",
                    )
                )
            comparisons.extend(_prefer_matched_comparisons(rows))

    value_violations = [item for item in comparisons if item.get("status") == "mismatch"]
    if value_violations:
        _add_visual_value_issue(
            issues,
            "ATTACHMENT_PM_TEMP_PRESSURE_VALUE_MISMATCH",
            "颗粒物温度压力照片读数与表单填写值不一致",
            order,
            table,
            item,
            result,
            comparisons,
        )


def _check_flow_photo_watermark_time(
    order: dict[str, Any],
    rf_table: str,
    form: dict[str, Any],
    item: dict[str, Any],
    result: dict[str, Any],
    issues: list[Issue],
) -> None:
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    confidence = _float_or_none(data.get("watermark_confidence"))
    if confidence is None or confidence < _watermark_confidence_min():
        return
    watermark_dt = _parse_watermark_datetime(data)
    if watermark_dt is None:
        return
    windows = _flow_photo_reference_windows(form)
    if not windows:
        return
    # 季度气表没有 CHECKDATE，检查日期记在 CREATEDATE。只认纯日期的 CREATEDATE（时刻 0 点）：
    # 带时刻的是建单时间，可以晚于现场日期，拿它当检查日会误报日期不一致。
    # 日期只在表单给出时分窗口时才用得到：月度气表两者皆无，照旧不评估。
    created = _parse_datetime_value(form.get("CREATEDATE"))
    check_date = _parse_date_value(form.get("CHECKDATE"))
    if check_date is None and created is not None and not (created.hour or created.minute or created.second):
        check_date = created.date()
    if check_date is None:
        return
    reference_fields = _flow_photo_reference_window_fields(form)
    reference_dates = {item["date"] for item in reference_fields if item.get("date")}

    has_time = _watermark_has_time(data)
    date_matched = watermark_dt.date() == check_date
    time_matched, nearest_delta_minutes = _watermark_datetime_matches_rf_window_clock(watermark_dt, windows)
    # 只读出日期的水印只按日期比：把缺时刻当成 0 点去比时刻窗，会把当天合规照片误报（实测 1/25）。
    if date_matched and (time_matched or not has_time):
        return
    mismatch_level = _flow_photo_watermark_mismatch_level(date_matched, time_matched)

    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": rf_table,
        "filename": item.get("filename"),
        "source": item.get("source_path"),
        "watermark_date": watermark_dt.date().isoformat(),
        "parsed_watermark_datetime": watermark_dt.isoformat(sep=" "),
        "date_only_watermark": not has_time,
        "watermark_datetime": data.get("watermark_datetime"),
        "watermark_time": data.get("watermark_time"),
        "watermark_text": data.get("watermark_text"),
        "watermark_confidence": confidence,
        "check_date": check_date.isoformat(),
        "date_matched": date_matched,
        "time_window_matched": time_matched,
        "reference_dates": sorted(value.isoformat() for value in reference_dates),
        "reference_time_fields": reference_fields,
        "reference_windows": [
            {"start": start_dt.isoformat(sep=" "), "end": end_dt.isoformat(sep=" ")}
            for start_dt, end_dt in windows
        ],
        "reference_clock_windows": [
            {
                "start": start_dt.time().strftime("%H:%M:%S"),
                "end": end_dt.time().strftime("%H:%M:%S"),
            }
            for start_dt, end_dt in windows
        ],
        "mismatch_level": mismatch_level,
        "nearest_delta_minutes": nearest_delta_minutes,
        "vision_confidence": data.get("confidence"),
        "vision_reason": data.get("reason"),
    }
    if mismatch_level == "date":
        message = (
            f"流量/校准照片水印日期 {watermark_dt.date().isoformat()} "
            f"与RF表单检查日期 {check_date.isoformat()} 不一致"
        )
    elif mismatch_level == "time_window":
        message = (
            f"流量/校准照片水印时分 {watermark_dt.time().strftime('%H:%M:%S')} "
            f"不在RF表单运维时分窗口内，最近偏差 {nearest_delta_minutes} 分钟"
        )
    else:
        message = (
            f"流量/校准照片水印时间 {watermark_dt.strftime('%Y-%m-%d %H:%M:%S')} "
            f"与RF表单检查日期及运维时分窗口均不一致，最近偏差 {nearest_delta_minutes} 分钟"
        )
    add_issue(
        issues,
        FLOW_PHOTO_WATERMARK_TIME_RULE_ID,
        "附件时间一致性",
        "中",
        f"attachment.vision.{FLOW_PHOTO_WATERMARK_TIME_RULE_ID}.{rf_table}",
        message,
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _flow_photo_reference_time_fields(form: dict[str, Any]) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    operation_fields = (
        ("CHECKTIME", "point"),
        ("CHECKDATETIME", "point"),
        ("CHECKDATE", "point"),
        ("SdtTime", "point"),
        ("SDTTIME", "point"),
        ("CheckSdt", "window_start"),
        ("CHECKSDT", "window_start"),
        ("STARTTIME", "window_start"),
        ("STARTDATETIME", "window_start"),
        ("CheckEdt", "window_end"),
        ("CHECKEDT", "window_end"),
        ("ENDTIME", "window_end"),
        ("ENDDATETIME", "window_end"),
    )
    for field, kind in operation_fields:
        _append_flow_photo_reference_time_field(fields, form, field, kind)
    if not fields:
        _append_flow_photo_reference_time_field(fields, form, "CREATEDATE", "rf_created_fallback")
    return fields


def _flow_photo_reference_window_fields(form: dict[str, Any]) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    for field in _FLOW_PHOTO_WINDOW_START_FIELDS:
        _append_flow_photo_reference_time_field(fields, form, field, "window_start")
    for field in _FLOW_PHOTO_WINDOW_END_FIELDS:
        _append_flow_photo_reference_time_field(fields, form, field, "window_end")
    return fields


def _append_flow_photo_reference_time_field(
    fields: list[dict[str, Any]],
    form: dict[str, Any],
    field: str,
    kind: str,
) -> None:
    value = form.get(field)
    if value not in (None, ""):
        parsed_dt = _parse_datetime_value(value)
        parsed_date = parsed_dt.date() if parsed_dt else _parse_date_value(value)
        fields.append(
            {
                "source": "rf_form",
                "field": field,
                "value": value,
                "kind": kind,
                "parsed_datetime": parsed_dt.isoformat(sep=" ") if parsed_dt else None,
                "date": parsed_date,
            }
        )


def _watermark_datetime_matches_rf_window_clock(
    watermark_dt: datetime,
    windows: list[tuple[datetime, datetime]],
) -> tuple[bool, int | None]:
    watermark_clock = watermark_dt.time()
    deltas: list[int] = []
    for start_dt, end_dt in windows:
        start_clock = start_dt.time()
        end_clock = end_dt.time()
        if _clock_in_window(watermark_clock, start_clock, end_clock):
            return True, None
        deltas.append(min(_clock_delta_minutes(watermark_clock, start_clock), _clock_delta_minutes(watermark_clock, end_clock)))
    return False, min(deltas) if deltas else None


# 运维时分窗口的起止列。季度气表填的是 SdtTime/EdtTime（M3 首批 6 单全是，此前不在表里，
# 15 张季度照片因此一次都没评估）；其余是各流程表单出现过的写法。
_FLOW_PHOTO_WINDOW_START_FIELDS = ("CheckSdt", "CHECKSDT", "STARTTIME", "STARTDATETIME", "SdtTime")
_FLOW_PHOTO_WINDOW_END_FIELDS = ("CheckEdt", "CHECKEDT", "ENDTIME", "ENDDATETIME", "EdtTime")


def _flow_photo_watermark_mismatch_level(date_matched: bool, time_matched: bool) -> str:
    if not date_matched and not time_matched:
        return "date_and_time_window"
    if not date_matched:
        return "date"
    return "time_window"


def _clock_in_window(value: Any, start: Any, end: Any) -> bool:
    if start <= end:
        return start <= value <= end
    return value >= start or value <= end


def _clock_delta_minutes(left: Any, right: Any) -> int:
    left_minutes = left.hour * 60 + left.minute + left.second / 60
    right_minutes = right.hour * 60 + right.minute + right.second / 60
    delta = abs(left_minutes - right_minutes)
    return int(round(min(delta, 1440 - delta)))


def _flow_photo_reference_windows(form: dict[str, Any]) -> list[tuple[datetime, datetime]]:
    windows: list[tuple[datetime, datetime]] = []
    starts = [_parse_datetime_value(form.get(field)) for field in _FLOW_PHOTO_WINDOW_START_FIELDS]
    ends = [_parse_datetime_value(form.get(field)) for field in _FLOW_PHOTO_WINDOW_END_FIELDS]
    for start_dt in [value for value in starts if value is not None]:
        for end_dt in [value for value in ends if value is not None]:
            if end_dt < start_dt:
                end_dt = end_dt + timedelta(days=1)
            windows.append((start_dt, end_dt))
    return windows


def _minutes_between(left: datetime, right: datetime) -> int:
    return int(round(abs((left - right).total_seconds()) / 60))


# 校准表 Prev/Next 流量的填写单位；表单没有独立的单位列，读数比对一直按这个单位进行。
_PM_FLOW_FORM_UNIT = "l/min"


def _compare_pm_flow_reading(
    label: str,
    reading: Any,
    unit: Any,
    form: dict[str, Any],
    candidate_fields: list[str],
) -> list[dict[str, Any]]:
    """校准流量读数先换算到表单单位再比对，明细保留照片上的原值与原单位。

    照片上的流量单位随仪器而异：1006 l/h 就是 16.77 L/min，直接比数值会把单位写法不同
    判成记录不一致（2026-12-25 历史回放 …7301001）。单位缺失按原值比（明细无单位，
    证据门槛会拦）；单位非流量（识别错成浓度等）视为不可比，不产一致/不一致结论。
    """

    number = _parse_number(reading)
    if number is None:
        return []
    if str(unit or "").strip() and not _is_flow_unit(unit):
        return []
    converted = _convert_unit(number, unit, _PM_FLOW_FORM_UNIT) if number is not None and unit else None
    if converted is None or converted == number:
        return _compare_visual_value(label, reading, form, candidate_fields, unit=unit)
    rows = _compare_visual_value(label, round(converted, 6), form, candidate_fields, unit=unit)
    # 与月度气表同一口径：visual_value 是照片原读数，换算后的值单列。
    return [
        {**row, "visual_value": number, "raw_visual_value": number, "converted_visual_value": row["visual_value"]}
        for row in rows
    ]


def _compare_visual_value(
    label: str,
    visual_value: Any,
    form: dict[str, Any],
    candidate_fields: list[str],
    *,
    relative_tolerance: float | None = None,
    unit: Any = None,
) -> list[dict[str, Any]]:
    # ``visual_unit`` 是照片上读到的单位。最终清单的证据门槛要求不一致明细带明确单位
    # （final_issue_list._flow_visual_mismatch_has_strong_evidence）；此前这里写死空串，
    # 读数规则的命中过不了门槛。模型没给出单位时保持为空，由门槛照常拦截。
    visual_number = _parse_number(visual_value)
    if visual_number is None:
        return []

    comparisons = []
    for field in candidate_fields:
        form_value = form.get(field)
        form_number = _parse_number(form_value)
        if form_number is None:
            continue
        if relative_tolerance is None:
            matched = _numbers_close(visual_number, form_number)
        else:
            tolerance = float(visual_profile()["value_tolerance"])
            matched = abs(visual_number - form_number) <= max(
                tolerance, abs(form_number) * float(relative_tolerance)
            )
        comparisons.append(
            {
                "label": label,
                "field": field,
                "visual_value": visual_number,
                "raw_visual_value": visual_number,
                "visual_unit": str(unit or "").strip(),
                "form_value": form_number,
                "difference": round(abs(visual_number - form_number), 6),
                "status": "matched" if matched else "mismatch",
            }
        )
    if any(item["status"] == "matched" for item in comparisons):
        return [item for item in comparisons if item["status"] == "matched"]
    return comparisons


def _prefer_matched_comparisons(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """多读数×多槽位比对后的聚合：有任何一致即视为记录一致，只保留一致行。"""

    matched = [row for row in rows if row.get("status") == "matched"]
    return matched or rows


def _monthly_flow_brand_allowed(form: dict[str, Any], gas: str | None = None) -> bool:
    """月度气表只对读数面板约定成熟的热电/API 系分析仪做视觉比对。

    表单没有独立品牌字段：型号按污染物记在 ``DEVICEMODEL<gas>``（4 个周快照 316 份
    表单全部填写），``DEVICEBRAND``/``BRAND`` 保留为将来平台补字段时的首选。
    """

    fields = [f"DEVICEMODEL{gas}"] if gas else []
    fields.extend(["DEVICEBRAND", "BRAND"])
    return any(_model_in_visual_flow_scope(form.get(field)) for field in fields)


def _monthly_flow_allowed_gases(form: dict[str, Any]) -> set[str]:
    return {gas for gas in ("SO2", "NO2", "CO", "O3") if _monthly_flow_brand_allowed(form, gas)}


def _model_in_visual_flow_scope(value: Any) -> bool:
    text = str(value or "").strip().upper().replace(" ", "")
    if not text:
        return False
    if text in {"TE", "API"} or "THERMO" in text or "热电" in str(value or ""):
        return True
    if re.search(r"(?:TE[-_])?\d{2}I$", text):  # 43i / TE-43I / 热电48i
        return True
    return bool(re.search(r"API[-_]?T\d{3}", text) or re.search(r"^T\d{3}$", text))


def _monthly_flow_photo_brand_allowed(
    forms: list[tuple[str, dict[str, Any]]], item: dict[str, Any]
) -> bool:
    if not _is_monthly_gaseous_flow_attachment(item):
        return True
    monthly_forms = [form for table, form in forms if table == "RF_M_GASEOUSFLOWCHECK" and not form.get("_query_error")]
    return any(_monthly_flow_brand_allowed(form, gas) for form in monthly_forms for gas in ("SO2", "NO2", "CO", "O3"))


def _compare_monthly_measured_flow_candidates(
    gas: str,
    form: dict[str, Any],
    measured_value: Any,
    alternate_value: Any = None,
    *,
    measured_unit: Any = None,
    alternate_unit: Any = None,
    form_unit: str = "",
) -> list[dict[str, Any]]:
    field = f"MEASUREDVALUE{gas}"
    comparisons = _compare_monthly_flow_reading(gas, measured_value, measured_unit, form_unit, form, [field])
    if alternate_value is not None:
        comparisons.extend(_compare_monthly_flow_reading(gas, alternate_value, alternate_unit, form_unit, form, [field]))
    if any(item.get("status") == "matched" for item in comparisons):
        return [item for item in comparisons if item.get("status") == "matched"]
    return comparisons


# 识别给出的面板流量单位里，rf_range_rules 单位表没收录的写法（1 cc = 1 ml）。
# ``CCM`` 是仪器面板对 cc/min 的简称（历史 79 次识别里出现过 CCM、CCM*、CCM Air），
# 不归一会让月度气表把 801 CCM 与 0.801 L/min 判成不一致。
_VISION_FLOW_UNIT_ALIASES = {
    "CC/M": "ml/min",
    "CC/MIN": "ml/min",
    "CCM": "ml/min",
    "CCM*": "ml/min",
    "CCM AIR": "ml/min",
}
# 参与流量比对的单位集合；之外的单位视为不可比。
_FLOW_UNITS = frozenset({"l/min", "ml/min", "l/h", "ml/h"})


def _vision_flow_unit(unit: Any) -> str:
    return _canonical_unit(_VISION_FLOW_UNIT_ALIASES.get(str(unit or "").strip().upper(), unit))


def _is_flow_unit(unit: Any) -> bool:
    return _vision_flow_unit(unit) in _FLOW_UNITS


def _monthly_flow_form_unit(form: dict[str, Any], gas: str) -> str:
    """表单量程字段末尾声明的流量单位（``650±10% ml/min``、``0.35-1.5 L/min``）；没声明返回空串。"""

    match = re.search(r"([A-Za-z]+(?:/[A-Za-z]+)?)\s*$", str(form.get(f"FLOWRANG{gas}") or "").strip())
    return _canonical_unit(match.group(1)) if match else ""


def _compare_monthly_flow_reading(
    label: str,
    value: Any,
    unit: Any,
    form_unit: str,
    form: dict[str, Any],
    fields: list[str],
) -> list[dict[str, Any]]:
    """月度气表读数先统一单位再比对。

    面板单位随仪器而异（Teledyne T300 样品流量显示 801 CC/M），表单按量程声明的单位填写：
    ``650±10% ml/min`` 的站照抄 685，``0.35-1.5 L/min`` 的站填 0.801。单位不同、数值一致是
    写法不同，不是记录不一致（12-16 预跑 …174962 靠语义复核撤销）。

    先统一单位：原实现先按裸数比、一致即返回，650 mL/min 与表单 650 L/min 会被判一致，
    掩盖千倍差异。单位缺失、未知或不兼容时视为不可比，既不判一致也不作为不一致证据。
    """

    number = _parse_number(value)
    if number is None:
        return []
    reading_unit = _vision_flow_unit(unit)
    if reading_unit and reading_unit not in _FLOW_UNITS:
        return []
    if number and reading_unit and form_unit and reading_unit != form_unit:
        converted = _convert_unit(number, reading_unit, form_unit)
        if converted is None:
            return []
        rows = _compare_visual_value(label, round(converted, 6), form, fields, unit=unit)
        # visual_value 保留照片原读数，换算后的值单列，证据门槛仍按原单位校验。
        return [
            {**row, "visual_value": number, "raw_visual_value": number, "converted_visual_value": row["visual_value"]}
            for row in rows
        ]
    return _compare_visual_value(label, value, form, fields, unit=unit)


def _incomparable_flow_readings(*readings: tuple[Any, Any, Any]) -> list[dict[str, Any]]:
    """单位存在但不可换算为流量的读数：既不判一致，也不算不一致证据。"""

    incomparable = []
    for label, value, unit in readings:
        if _parse_number(value) is None or not str(unit or "").strip():
            continue
        if _is_flow_unit(unit):
            continue
        incomparable.append({"label": str(label), "value": value, "unit": str(unit)})
    return incomparable


def _add_unit_incomparable_diagnostic(
    issues: list[Issue],
    order: dict[str, Any],
    rf_table: str,
    item: dict[str, Any],
    readings: list[dict[str, Any]],
) -> None:
    """照片上的单位不是流量时留痕（技术诊断）：说明这次没有比对，而不是"核对通过"。"""

    if not readings:
        return
    add_issue(
        issues,
        "ATTACHMENT_FLOW_VISUAL_DIAGNOSTIC",
        "附件读数一致性",
        "低",
        f"attachment.vision.diagnostic.unit_incomparable.{rf_table}",
        f"照片读数单位不是流量（{'、'.join(sorted({row['unit'] for row in readings}))}），本次未与表单比对",
        json.dumps(
            {
                "working_order_code": order.get("WORKINGORDERCODE"),
                "rf_table": rf_table,
                "filename": item.get("filename"),
                "source": item.get("source_path"),
                "readings": readings[:6],
                "vision_failure_type": "unit_incomparable",
                "report_classification": "technical_diagnostic",
                "counts_as_work_order_issue": False,
            },
            ensure_ascii=False,
            default=str,
        ),
    )


def _compare_pm_membrane_value(
    label: str,
    visual_value: Any,
    form: dict[str, Any],
    field: str,
) -> list[dict[str, Any]]:
    visual_number = _parse_number(visual_value)
    form_number = _parse_number(form.get(field))
    if visual_number is None or form_number is None:
        return []
    tolerance = float(visual_profile()["pm_membrane_value_tolerance"])
    matched = abs(visual_number - form_number) <= tolerance
    return [
        {
            "label": label,
            "field": field,
            "visual_value": visual_number,
            "raw_visual_value": visual_number,
            "visual_unit": "",
            "form_value": form_number,
            "difference": round(abs(visual_number - form_number), 6),
            "status": "matched" if matched else "mismatch",
        }
    ]


def _membrane_value_comparisons(
    data: dict[str, Any],
    form: dict[str, Any],
    profile: dict[str, str],
) -> list[dict[str, Any]]:
    """照片读数对表单原始/检查两个槽位都比对，任一一致即视为记录一致。

    模型分不清 K 系数与 ABS 读数该进哪个槽位（实测 8 次比对错 2 次，错全在槽位：
    屏幕上 ABS 0.843 与 K 0.986 并存时选了 K）：结构化槽位读不到时用可见读数兜底，
    两个槽位都对不上才报不一致。容差 0.001 下"错槽撞对"不可能发生（两槽位值差远大于容差）。
    """

    readings: list[tuple[str, Any]] = [
        ("original_value", data.get("original_value")),
        ("check_value", data.get("check_value")),
    ]
    visible = data.get("visible_values")
    visible_entries = [
        (str(entry.get("label") or f"visible_{index}"), entry.get("value"))
        for index, entry in enumerate(visible[:6])
        if isinstance(entry, dict)
    ] if isinstance(visible, list) else []
    # 膜片标签值（每张膜的印刷标签，与本表单无关）与标准膜读数恒不参与比对；
    # 出现"标签"字样说明拍的是膜包而非仪器屏，手写记号是批号也不是读数
    # （实测裁决：膜包照片只有标签 4.950/6.960mg/cm² 与手写批号，表单值 2.01 来自别的照片；
    # 而仪器屏照片里手写的 0.843 正是检查读数）。
    filtered_visible = [
        (label, value)
        for label, value in visible_entries
        if "标签" not in label and "校准膜" not in label
    ]
    if any("标签" in label for label, _ in visible_entries):
        filtered_visible = [(label, value) for label, value in filtered_visible if "手写" not in label]
    readings.extend(filtered_visible)
    rows: list[dict[str, Any]] = []
    for reading_name, value in readings:
        for slot_name, field in (
            ("original", profile["original_field"]),
            ("check", profile["check_field"]),
        ):
            rows.extend(_compare_pm_membrane_value(f"{reading_name}~{slot_name}", value, form, field))
    return _prefer_matched_comparisons(rows)


def _pm_membrane_filename_slot(item: dict[str, Any]) -> str | None:
    filename = str(item.get("filename") or "").strip()
    normalized = filename.upper().replace(" ", "")
    if not any(keyword in normalized for keyword in ("膜片检查", "膜检", "校准膜", "标准膜")):
        if not any(keyword in normalized for keyword in ("原始值", "初始值", "膜前", "结果", "检查值", "实测值", "膜后")):
            return None
    if any(keyword in normalized for keyword in ("原始值", "初始值", "膜前")):
        return "original"
    if any(keyword in normalized for keyword in ("结果", "检查值", "实测值", "膜后")):
        return "check"
    if re.search(r"(?:检查|膜检|膜片|校准膜|标准膜)[_\\-（(]?(?:1|一)[）)]?", normalized):
        return "original"
    if re.search(r"(?:检查|膜检|膜片|校准膜|标准膜)[_\\-（(]?(?:2|二)[）)]?", normalized):
        return "check"
    return None


def _compare_pm_temp_pressure_value(
    label: str,
    visual_value: Any,
    form: dict[str, Any],
    field: str,
) -> list[dict[str, Any]]:
    visual_number = _parse_number(visual_value)
    form_value = form.get(field)
    form_number = _parse_number(form_value)
    if visual_number is None or form_number is None:
        return []
    comparable_visual, visual_unit = _normalize_pm_temp_pressure_value_for_comparison(
        label,
        visual_number,
        form_number,
        form_value,
    )
    comparable_form = _normalize_pm_temp_pressure_form_value_for_comparison(
        form_value,
        form_number,
    )
    matched = comparable_visual == comparable_form
    return [
        {
            "label": label,
            "field": field,
            "visual_value": round(comparable_visual, 6),
            "raw_visual_value": visual_number,
            "visual_unit": visual_unit,
            "form_value": comparable_form,
            "raw_form_value": form_number,
            "difference": round(abs(comparable_visual - comparable_form), 6),
            "status": "matched" if matched else "mismatch",
        }
    ]


def _pm_temp_pressure_filename_profile(item: dict[str, Any]) -> dict[str, Any]:
    text = _attachment_search_text(item)
    has_pm25 = "PM2.5" in text or "PM25" in text
    has_pm10 = "PM10" in text
    pollutants: list[str]
    if has_pm25 and not has_pm10:
        pollutants = ["PM25"]
    elif has_pm10 and not has_pm25:
        pollutants = ["PM10"]
    elif has_pm10 and has_pm25:
        pollutants = ["PM10", "PM25"]
    else:
        pollutants = ["PM10", "PM25"]

    has_pollutant_marker = has_pm10 or has_pm25
    return {
        "pollutants": pollutants,
        "value_role": "display" if has_pollutant_marker else "standard",
        "field_slot": "1" if has_pollutant_marker else "2",
        "temperature": _pm_temp_pressure_filename_has_temperature(text),
        "pressure": _pm_temp_pressure_filename_has_pressure(text),
    }


def _pm_temp_pressure_value_for_role(values: dict[str, Any], metric: str, role: str) -> Any:
    primary = values.get(f"{metric}_{role}")
    if primary is not None:
        return primary
    fallback_role = "standard" if role == "display" else "display"
    return values.get(f"{metric}_{fallback_role}")


def _pm_temp_pressure_filename_has_temperature(text: str) -> bool:
    return any(keyword in text for keyword in ("温度", "气温", "温湿度", "温压"))


def _pm_temp_pressure_filename_has_pressure(text: str) -> bool:
    return any(keyword in text for keyword in ("压力", "气压", "大气压", "温压"))


def _numbers_close(left: float, right: float) -> bool:
    profile = visual_profile()
    tolerance = float(profile["value_tolerance"])
    relative_tolerance = float(profile["value_rel_tolerance"])
    return abs(left - right) <= max(tolerance, abs(right) * relative_tolerance)


def _parse_number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_watermark_datetime(data: dict[str, Any]) -> datetime | None:
    parsed = _parse_datetime_value(data.get("watermark_datetime"))
    if parsed is not None:
        return parsed
    date_text = data.get("watermark_date")
    time_text = data.get("watermark_time")
    if date_text and time_text:
        parsed = _parse_datetime_value(f"{date_text} {time_text}")
        if parsed is not None:
            return parsed
    # 水印文本里日期与时刻常被"星期X/地点"隔开（实测 "2026.12.04 星期五 19:20"）：
    # 日期与时刻都抓到才组合，先于整段文本解析——后者会落成当日 0 点。
    text = str(data.get("watermark_text") or "")
    date_match = re.search(r"(20\d{2})[.\-/年](\d{1,2})[.\-/月](\d{1,2})", text)
    time_match = re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", text)
    if date_match and time_match:
        try:
            return datetime(
                int(date_match.group(1)),
                int(date_match.group(2)),
                int(date_match.group(3)),
                int(time_match.group(1)),
                int(time_match.group(2)),
                int(time_match.group(3) or 0),
            )
        except ValueError:
            return None
    parsed = _parse_datetime_value(data.get("watermark_text"))
    if parsed is not None:
        return parsed
    parsed = _parse_datetime_value(data.get("watermark_text"))
    if parsed is not None:
        return parsed
    # 只有日期的 watermark_date：返回当日 0 点，调用方用 _watermark_has_time 决定只按日期比。
    return _parse_datetime_value(date_text)


def _watermark_has_time(data: dict[str, Any]) -> bool:
    """水印里是否读出了时刻。只有日期时按日期比，不把缺时刻当成 0 点。"""

    for key in ("watermark_datetime", "watermark_time", "watermark_text"):
        if re.search(r"\d{1,2}:\d{2}", str(data.get(key) or "")):
            return True
    return False


def _parse_datetime_value(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time())
    text = str(value).strip()
    if not text:
        return None
    normalized = text.replace("年", "-").replace("月", "-").replace("日", "")
    normalized = normalized.replace("/", "-").replace(".", "-")
    normalized = re.sub(r"\s+", " ", normalized)
    candidates = [normalized]
    iso_match = re.search(r"20\d{2}-\d{1,2}-\d{1,2}[ T]\d{1,2}:\d{2}(?::\d{2})?", normalized)
    if iso_match:
        candidates.insert(0, iso_match.group(0).replace("T", " "))
    date_match = re.search(r"20\d{2}-\d{1,2}-\d{1,2}", normalized)
    if date_match:
        candidates.append(date_match.group(0))
    for candidate in candidates:
        for fmt in (
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d",
            "%m %d %Y %I:%M%p",
            "%m %d %Y %H:%M",
        ):
            try:
                return datetime.strptime(candidate[:19], fmt)
            except ValueError:
                continue
        try:
            parsed = datetime.fromisoformat(candidate)
            return parsed.replace(tzinfo=None)
        except ValueError:
            continue
    return None


def _parse_date_value(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    parsed_dt = _parse_datetime_value(text)
    if parsed_dt is not None:
        return parsed_dt.date()
    normalized = text.replace("年", "-").replace("月", "-").replace("日", "")
    normalized = normalized.replace("/", "-").replace(".", "-")
    normalized = re.sub(r"\s+", " ", normalized)
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
    ):
        try:
            return datetime.strptime(normalized[:19], fmt).date()
        except ValueError:
            continue
    match = re.search(r"(20\d{2})[-](\d{1,2})[-](\d{1,2})", normalized)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _normalize_pm_temp_pressure_value_for_comparison(
    label: str,
    visual_number: float,
    form_number: float,
    form_value: Any,
) -> tuple[float, str]:
    lower_label = label.lower()
    precision = _decimal_places(form_value)
    if (
        "pressure" in lower_label
        and 900 <= abs(visual_number) <= 1100
        and 80 <= abs(form_number) <= 120
    ):
        # 空盒气压表按 hPa 读数（实测 1014.8 hPa 对表单 101.48 kPa）
        return round(visual_number / 10, precision), "hPa->kPa"
    if (
        "pressure" in lower_label
        and 600 <= abs(visual_number) <= 850
        and 80 <= abs(form_number) <= 120
    ):
        return round(visual_number * 0.133322368, precision), "mmHg->kPa"
    return round(visual_number, precision), ""


def _normalize_pm_temp_pressure_form_value_for_comparison(form_value: Any, form_number: float) -> float:
    return round(form_number, _decimal_places(form_value))


def _decimal_places(value: Any) -> int:
    text = str(value).strip()
    match = re.search(r"-?\d+(?:\.(\d+))?", text)
    if not match or match.group(1) is None:
        return 0
    return len(match.group(1))


def _gas_flow_photo_value_role(item: dict[str, Any]) -> str | None:
    text = _attachment_search_text(item)
    filename = str(item.get("filename") or "").strip()
    if re.search(r"(?:SO2|NO2|NO|NOX|CO|O3)测(?:\.[^.]+)?$", filename, flags=re.IGNORECASE):
        return "measured"
    if any(token in text for token in ("流量计测值", "流量计读数", "测量流量", "流量测量", "测量值", "测量", "实测", "测值")):
        return "measured"
    if any(token in text for token in ("仪器示值", "显示流量", "流量显示", "显示值", "显示", "分析仪示值", "仪器显示", "示值")):
        return "display"
    return None


def _gas_flow_filename_pollutants(item: dict[str, Any]) -> set[str]:
    filename = str(item.get("filename") or "").strip().upper().replace(" ", "")
    if not filename:
        return set()
    stem = re.sub(r"\.[^.]+$", "", filename)
    pollutants: set[str] = set()
    if re.search(r"(^|[^A-Z0-9])SO2?(?=[^A-Z0-9]|实测|测量|显示|流量|$)", stem):
        pollutants.add("SO2")
    if re.search(r"(^|[^A-Z0-9])(NO2|NOX|NO)(?=[^A-Z0-9]|实测|测量|显示|流量|$)", stem):
        pollutants.add("NO2")
    if re.search(r"(^|[^A-Z0-9])CO(?=[^A-Z0-9]|实测|测量|显示|流量|$)", stem):
        pollutants.add("CO")
    if re.search(r"(^|[^A-Z0-9])O3(?=[^A-Z0-9]|实测|测量|显示|流量|$)", stem):
        pollutants.add("O3")
    if "二氧化硫" in stem:
        pollutants.add("SO2")
    if "氮氧" in stem or "一氧化氮" in stem:
        pollutants.add("NO2")
    if "一氧化碳" in stem:
        pollutants.add("CO")
    if "臭氧" in stem:
        pollutants.add("O3")
    return pollutants


_QUARTERLY_FLOW_POINT_TOKENS = (("8500", "85"), ("6000", "60"), ("3500", "35"))
# 量程点：表单列名就是点位（DF_Valuve_85 / RF_Valuve_80 …）。
_QUARTERLY_FLOW_POINTS = ("85", "60", "35", "80", "50", "20")


def _quarterly_flow_point_role(item: dict[str, Any]) -> tuple[str | None, str | None] | None:
    """从文件名解析季度气表照片的点位与角色（示值=仪器显示 DF，测值=流量计测量 RF）。

    实测文件名规律：``8500示值``/``6000测值``/``零气35%测值``/``80测值``/``6.0大流量显示``/
    ``标气50%流量计读数``/``20%标气流量检查``/``8500流量``/``实测8.5L``。模型从不按 "85/60/…"
    的键返回，季度分支此前因此 0 比对；带单位的数字（``50ml流量测值``）不是点位。

    文件名缺角色时角色为 None，由比对分支拿读数对示值、测值两个槽位确认（读数与任一槽位一致即确认）：
    ``8500流量``/``6000大流量`` 与 ``8500示值`` 成对拍摄，读数逐张等于测值槽，但文件名本身没有角色词。
    缺点位时只有文件名点明流量的照片（``实测8.5L``/``50ml流量示值``）才按该角色的全部点位比对。
    """

    filename = str(item.get("filename") or "").strip()
    if not filename:
        return None
    stem = re.sub(r"\.[^.]+$", "", filename).upper().replace(" ", "")
    if re.search(r"示值|显示", stem):
        role = "display"
    elif re.search(r"测值|实测|测量|流量计读数|流量检查", stem):
        # 流量计读数与测值同义（与月度分支的角色词一致）；流量检查拍的是流量计读数：
        # 6 张读数与测值槽逐张相等（20.09 / 3570 / 3498 / 19.8 / 81.75 / 82.55）。
        role = "measured"
    else:
        role = None
    point = None
    for token, name in _QUARTERLY_FLOW_POINT_TOKENS:
        if token in stem:
            point = name
            break
    if point is None and re.search(r"(?<!\d)6\.0L?|(?<![\d.])6L(?!\d)", stem):
        point = "60"  # 6.0大流量显示 / 6L实测流量 = 6000 SCCM 点
    if point is None:
        # 带百分号的点位直接可信：60、85 只有 6000/8500 一种写法时才辨得出，``零气60%流量计读数`` 会漏。
        percent = re.search(r"(?<![\d.])(85|60|35|80|50|20)%(?!\d)", stem)
        point = percent.group(1) if percent else None
    if point is None:
        match = re.search(r"(?<![\d.%])(35|80|50|20)(?!ML)(?![\d.])", stem)
        point = match.group(1) if match else None
    if _gas_flow_filename_pollutants(item) or re.search(r"PM(?:10|2\.5)", stem):
        # 点了污染物或 PM（月度、校准照片的命名）：不是季度点位照片。
        return None
    if point is None and not re.search(r"流量|实测", stem):
        # 没辨出点位时，文件名还须点明是流量照片：``温湿度计显示`` 的画面里带分析仪采样流量
        # （4.75 L/min），拿去对全部点位会报出与季度点位无关的不一致（12-14 预跑 …478379）。
        return None
    return point, role


def _quarterly_flow_reading_candidates(data: dict[str, Any], point: str | None, role: str) -> list[tuple[float, str]]:
    """该点位/角色的读数候选（统一为 SCCM）：角色槽位优先，可见读数兜底。"""

    candidates: list[tuple[float, str]] = []
    slots = data.get("display_values" if role == "display" else "measured_values")
    slots = slots if isinstance(slots, dict) else {}
    units = data.get("display_units" if role == "display" else "measured_units")
    units = units if isinstance(units, dict) else {}
    # 校准器面板照片的读数会按通道名入槽（MGC101 的 SO2=49.957 CCM），可见读数里可能只剩
    # 未用通道的 0：槽位里同角色的读数都是候选，点位槽位优先，按槽位单位统一成 SCCM
    # （12-17 预跑 …761518 靠语义复核撤销）。
    for key in [point] + [name for name in slots if name != point]:
        if key not in slots:
            continue
        number = _parse_number(slots.get(key))
        if number is None:
            continue
        slot_unit = str(units.get(key) or "").strip().upper()
        if slot_unit in {"LPM", "SLPM", "L/MIN", "LMIN"}:
            number *= 1000.0
            slot_unit = "SCCM"
        elif slot_unit in {"CCM", "ML/MIN"}:
            slot_unit = "SCCM"
        # 槽位读数同样带上照片上的单位；模型没给单位时为空，由证据门槛照常拦截。
        candidates.append((number, slot_unit))
    for entry in data.get("visible_flow_values") or []:
        if not isinstance(entry, dict):
            continue
        number = _parse_number(entry.get("value"))
        if number is None:
            continue
        unit = str(entry.get("unit") or "").strip().upper()
        # SLPM（标准升流量）与 LPM 同量纲：Alicat 同屏显示两种读数，只归一 LPM 时 SLPM 会被拿去直接比 SCCM。
        if unit in {"LPM", "SLPM", "L/MIN", "LMIN"}:
            number *= 1000.0
            unit = "SCCM"
        elif unit in {"CCM", "ML/MIN", ""}:
            unit = "SCCM"
        candidates.append((number, unit))
    deduped: list[tuple[float, str]] = []
    seen: set[tuple[float, str]] = set()
    for number, unit in candidates:
        key = (round(number, 6), unit)
        if key not in seen:
            seen.add(key)
            deduped.append((number, unit))
    return deduped[:6]


def _pm_membrane_profile(table: str) -> dict[str, str] | None:
    if table == "RF_Q_PM25RUNSTATUSCHECK":
        return {
            "pollutant": "PM2.5",
            "original_field": "PM25CHECKTEMP1VALUE",
            "check_field": "PM25CHECKTEMP2VALUE",
            "error_field": "PM25CHECKTEMP3VALUE",
        }
    if table == "RF_Q_PM10RUNSTATUSCHECK":
        return {
            "pollutant": "PM10",
            "original_field": "PM10CHECKTEMP1VALUE",
            "check_field": "PM10CHECKTEMP2VALUE",
            "error_field": "PM10CHECKTEMP3VALUE",
        }
    return None


def _pm_flow_calibration_fields_for_attachment(item: dict[str, Any]) -> tuple[list[str], list[str]]:
    role = _pm_flow_photo_value_role(item)
    before_fields = ["Prev_S", "Prev_A", "Prev_B"]
    after_fields = ["Next_S", "Next_A", "Next_B"]
    if role == "before":
        return before_fields, before_fields
    if role == "after":
        return after_fields, after_fields
    return before_fields, after_fields


def _pm_flow_photo_value_role(item: dict[str, Any]) -> str | None:
    text = _attachment_search_text(item)
    if any(token in text for token in ("校准前", "校前", "流量检查", "检查")):
        return "before"
    if any(token in text for token in ("校准后", "校后")):
        return "after"
    return None


def _pm_flow_pollutant_from_attachment(item: dict[str, Any]) -> str | None:
    return _normalize_pm_pollutant(_attachment_search_text(item))


def _pm_flow_form_pollutant(form: dict[str, Any]) -> str | None:
    for field in ("PollutantType", "PM_DeviceType", "pollutant_type", "pollutantType"):
        pollutant = _normalize_pm_pollutant(form.get(field))
        if pollutant:
            return pollutant
    return None


def _pm_flow_calibration_comparison_fields(item: dict[str, Any]) -> list[str]:
    """校准读数对 Prev/Next × S/A/B 六个字段任一比对，角色命中的字段组排前。

    照片分不清是校准前还是校准后（实测 11/11 读数精确等于某表单字段，但按角色
    收窄后只有 3 次比对发生）：读数与任一字段一致即视为与记录一致。
    """

    role = _pm_flow_photo_value_role(item)
    before_fields = ["Prev_S", "Prev_A", "Prev_B"]
    after_fields = ["Next_S", "Next_A", "Next_B"]
    if role == "after":
        return [*after_fields, *before_fields]
    return [*before_fields, *after_fields]


def _normalize_pm_pollutant(value: Any) -> str | None:
    text = str(value or "").upper().replace(" ", "")
    if "PM2.5" in text or "PM25" in text:
        return "PM2.5"
    if "PM10" in text:
        return "PM10"
    return None


def _add_visual_value_issue(
    issues: list[Issue],
    rule_id: str,
    message: str,
    order: dict[str, Any],
    rf_table: str,
    item: dict[str, Any],
    result: dict[str, Any],
    comparisons: list[dict[str, Any]],
) -> None:
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": rf_table,
        "filename": item.get("filename"),
        "source": item.get("source_path"),
        "attachment_filename": item.get("filename"),
        "attachment_original_path": item.get("source_path"),
        "types": item.get("types", []),
        "vision_status": result.get("status"),
        "vision_task": result.get("task"),
        "vision_image_sha256": result.get("image_sha256"),
        "vision_confidence": (result.get("data") or {}).get("confidence"),
        "vision_reason": (result.get("data") or {}).get("reason"),
        "vision_data": result.get("data"),
        "comparisons": comparisons,
        "needs_visual_review": True,
        "promotion_policy": "视觉识别结果需满足高置信度、明确字段、明确单位后才进入最终问题清单；否则仅作为视觉复核候选。",
    }
    first = next((item for item in comparisons if item.get("status") == "mismatch"), comparisons[0])
    reading = str(first.get("visual_value"))
    if first.get("converted_visual_value") is not None:
        # 换算过的读数要带上原单位与折合值，否则"图片值 1006 / 表单 16.748"会被当成严重不符。
        reading = (
            f"{first.get('visual_value')} {first.get('visual_unit') or ''}".strip()
            + f"（折合 {first.get('converted_visual_value')} L/min）"
        )
    add_issue(
        issues,
        rule_id,
        "附件读数一致性",
        "高",
        f"attachment.vision.{rule_id}.{rf_table}",
        f"{message}: {first.get('label')} 图片值 {reading} / 表单 {first.get('field')}={first.get('form_value')}",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _add_visual_diagnostic_issue(
    issues: list[Issue],
    order: dict[str, Any],
    rf_table: str,
    item: dict[str, Any],
    result: dict[str, Any],
) -> None:
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": rf_table,
        "filename": item.get("filename"),
        "source": item.get("source_path"),
        "types": item.get("types", []),
        "vision_provider": result.get("provider"),
        "vision_task": result.get("task"),
        "vision_image_sha256": result.get("image_sha256"),
        "vision_status": result.get("status"),
        # failure_type 区分请求失败/模型拒收/输出截断/图片取不到，诊断统计按它分组。
        "vision_failure_type": result.get("failure_type") or "",
        "vision_error": result.get("error"),
        "report_classification": "technical_diagnostic",
        "counts_as_work_order_issue": False,
    }
    add_issue(
        issues,
        "ATTACHMENT_FLOW_VISUAL_DIAGNOSTIC",
        "附件读数一致性",
        "低",
        f"attachment.vision.diagnostic.{rf_table}",
        f"流量照片视觉识别未执行成功: {item.get('filename') or item.get('source_path')}",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _add_attachment_issue(
    issues: list[Issue],
    rule_id: str,
    message: str,
    order: dict[str, Any],
    item: dict[str, Any],
    review: dict[str, Any],
) -> None:
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "filename": item.get("filename"),
        "source": item.get("source_path"),
        "types": item.get("types", []),
        "ocr_status": review.get("ocr_result", {}).get("status"),
        "ocr_confidence": review.get("ocr_result", {}).get("confidence"),
        "review_confidence": review.get("confidence"),
        "issues": review.get("issues") or review.get("suggestion"),
        "ocr_text_excerpt": str(review.get("ocr_result", {}).get("text") or "")[:500],
    }
    add_issue(
        issues,
        rule_id,
        "附件内容质量",
        "中",
        f"attachment.ocr.{rule_id}",
        f"{message}: {item.get('filename') or item.get('source_path')}",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _attachment_items(attachments: list[dict[str, Any]], wo_commonfiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for record in list(attachments) + list(wo_commonfiles):
        filename = _first_present(record, _name_fields())
        source_path = _first_present(
            record,
            ["file_url", "fileUrl", "FILEURL", "FILE_URL", "FILEPATH", "filepath", "URL", "url", "PATH", "path"],
        )
        key = (str(filename or "").strip(), _normalize_source_key(source_path))
        if key in seen:
            continue
        seen.add(key)
        descriptor = " ".join(str(value) for value in [filename, source_path, record.get("REMARK"), record.get("remark")] if value)
        classified = classify_attachment_metadata(
            descriptor,
            filename=str(filename or ""),
            global_keywords=ATTACHMENT_PROFILE.get("global_keywords", {}),
            photo_extensions=ATTACHMENT_PROFILE.get("photo_extensions", []),
        )
        items.append(
            {
                "filename": filename,
                "source_path": source_path,
                "descriptor": descriptor,
                "typecode": _first_present(record, ["TYPECODE", "typecode", "TypeCode"]),
                "types": classified.get("types", []),
            }
        )
    return items


def _forms_for_attachment(
    forms: list[tuple[str, dict[str, Any]]],
    item: dict[str, Any],
) -> list[tuple[str, dict[str, Any]]]:
    matched = [(table, form) for table, form in forms if _attachment_matches_table(item, table)]
    candidates = matched or forms
    pollutant = _pm_flow_pollutant_from_attachment(item)
    if pollutant:
        pollutant_matched = [
            (table, form)
            for table, form in candidates
            if table == "RF_TW_PmFlowCalibrate" and _pm_flow_form_pollutant(form) == pollutant
        ]
        if pollutant_matched:
            return pollutant_matched
    return candidates


def _attachment_matches_table(item: dict[str, Any], table: str) -> bool:
    attachment_table = _attachment_table_hint(item)
    if not attachment_table:
        return False
    attachment_normalized = _normalize_table_name(attachment_table)
    table_normalized = _normalize_table_name(table)
    return attachment_normalized == table_normalized or attachment_normalized.startswith(table_normalized)


def _attachment_table_hint(item: dict[str, Any]) -> str:
    typecode = str(item.get("typecode") or "").strip()
    if typecode:
        return typecode
    text = _attachment_search_text(item)
    for table in FLOW_VISUAL_RULE_TABLES:
        if _normalize_table_name(table) in _normalize_table_name(text):
            return table
    return ""


def _normalize_table_name(value: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def _prioritized_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    priority = {"certificate": 0, "report": 1, "photo": 2, "curve": 3}

    def sort_key(item: dict[str, Any]) -> tuple[int, str]:
        types = set(item.get("types", []))
        best = min([priority.get(item_type, 9) for item_type in types] or [9])
        return (best, str(item.get("filename") or item.get("source_path") or ""))

    return sorted(items, key=sort_key)


def _is_flow_visual_candidate(item: dict[str, Any]) -> bool:
    filename_normalized = str(item.get("filename") or "").upper().replace(" ", "")
    text = " ".join(
        str(value or "")
        for value in (
            item.get("filename"),
            item.get("source_path"),
            item.get("descriptor"),
        )
    )
    normalized = text.upper().replace(" ", "")
    if _is_pm_temp_pressure_visual_candidate(item):
        return True
    if _is_pm_membrane_visual_candidate(item):
        return True
    if any(keyword in normalized for keyword in ("证书", "编号", "标签", "合格证", ".PDF")):
        return False
    if any(
        keyword in normalized
        for keyword in (
            "实测",
            "显示",
            "测量",
            "测值",
            "示值",
            "检查值",
            "流量检查",
            "流量校准",
            "校准流量",
            "读数",
            "仪器流量",
            "仪器显示",
            "仪器测量",
            "量值传递",
            "臭氧传递",
            "臭氧发生器",
            "工作标准",
            "动态校准仪",
            "浓度数采",
        )
    ):
        return True
    if re.search(r"(?<![\d.])(?:8500|6000|3500|85|80|60|50|35|20)%?(?:大|小)?流量", normalized):
        # 季度点位按流量命名（``8500流量``/``6000大流量``/``20小流量``）：没有角色关键词，读数由规则对槽位确认。
        return True
    if re.search(r"(?:SO2|SO|NO2|NOX|NO|CO|O3|臭氧|二氧化硫|一氧化碳|氮氧).{0,4}测(?:\.|_|-|$)", normalized):
        return True
    if re.search(r"^(?:SO2|SO|NO2|NOX|NO|CO|O3|臭氧)(?:\.[A-Z0-9]+)?$", filename_normalized):
        return True
    return False


def _is_reference_flowmeter_certificate_candidate(item: dict[str, Any]) -> bool:
    filename_text = str(item.get("filename") or "").upper().replace(" ", "")
    descriptor_text = str(item.get("descriptor") or "").upper().replace(" ", "")
    if ".PDF" not in filename_text and "CERTIFICATE" not in filename_text and "证书" not in filename_text:
        return False
    return any(keyword in filename_text or keyword in descriptor_text for keyword in ("流量计", "FLOWMETER", "THM", "标准流量", "参考流量", "质量流量"))


def _is_reference_flowmeter_material_candidate(item: dict[str, Any]) -> bool:
    text = _attachment_search_text(item)
    if _is_reference_flowmeter_certificate_candidate(item):
        return False
    return any(keyword in text for keyword in ("参考流量计", "流量计资料", "标准流量计", "参考标准器", "THM"))


def _attachment_search_text(item: dict[str, Any]) -> str:
    return " ".join(
        str(value or "")
        for value in (
            item.get("filename"),
            item.get("source_path"),
            item.get("descriptor"),
        )
    ).upper().replace(" ", "")


def _is_monthly_gaseous_flow_attachment(item: dict[str, Any]) -> bool:
    text = _attachment_search_text(item)
    return "RF_M_GASEOUSFLOWCHECK" in text


def _is_pm_temp_pressure_visual_candidate(item: dict[str, Any]) -> bool:
    normalized = _attachment_search_text(item)
    if any(keyword in normalized for keyword in ("证书", "编号", "标签", "合格证", ".PDF")):
        return False
    if "PMPRESSURE" in normalized:
        return True
    has_metric = _pm_temp_pressure_filename_has_temperature(normalized) or _pm_temp_pressure_filename_has_pressure(normalized)
    if not has_metric:
        return False
    return any(keyword in normalized for keyword in ("PM10", "PM25", "PM2.5", "颗粒物")) or not _pm_temp_pressure_has_unrelated_keyword(normalized)


def _pm_temp_pressure_has_unrelated_keyword(text: str) -> bool:
    return any(keyword in text for keyword in ("采样管", "采样总管", "采样支管", "风机", "清洗", "多点", "曲线", "结果"))


def _is_pm_membrane_visual_candidate(item: dict[str, Any]) -> bool:
    text = " ".join(
        str(value or "")
        for value in (
            item.get("filename"),
            item.get("source_path"),
            item.get("descriptor"),
        )
    )
    normalized = text.upper().replace(" ", "")
    if any(keyword in normalized for keyword in ("证书", "编号", "标签", "合格证", ".PDF")):
        return False
    if not any(
        keyword in normalized
        for keyword in (
            "RF_Q_PM25RUNSTATUSCHECK",
            "RF_Q_PM10RUNSTATUSCHECK",
            "PM25RUNSTATUS",
            "PM10RUNSTATUS",
            "PM2.5",
            "PM25",
            "PM10",
        )
    ):
        return False
    return any(
        keyword in normalized
        for keyword in (
            "校准膜",
            "标准膜",
            "膜片",
            "膜检",
            "膜前",
            "膜后",
            "原始值",
            "初始值",
        )
    )


def _has_flow_visual_forms(forms: list[tuple[str, dict[str, Any]]]) -> bool:
    return any(table in FLOW_VISUAL_RULE_TABLES and not form.get("_query_error") for table, form in forms)


def _name_fields() -> list[str]:
    return [
        "FILENAME",
        "filename",
        "FileName",
        "FILE_NAME",
        "NAME",
        "name",
        "ORIGINALFILENAME",
        "originalfilename",
        "COMMONFILENAME",
        "commonfilename",
        "TITLE",
        "title",
    ]


def _first_present(record: dict[str, Any], fields: list[str]) -> Any:
    for field in fields:
        value = record.get(field)
        if value is not None and str(value).strip():
            return value
    return None


def _normalize_source_key(source_path: Any) -> str:
    text = str(source_path or "").strip()
    if not text:
        return ""
    match = re.search(r"/WebFiles/.+$", text, flags=re.IGNORECASE)
    if match:
        return match.group(0)
    return text


def _factory_code_from_filename(filename: str) -> str:
    return _factory_code_from_text(filename)


def _factory_code_from_text(text: Any) -> str:
    value = str(text or "")
    label_match = re.search(
        r"(?:出厂编号|出厂号|设备编号|序列号|编号|Serial\s*No\.?|S/?N)[:：\s]*([A-Z0-9][A-Z0-9\-_/]{4,})",
        value,
        flags=re.IGNORECASE,
    )
    if label_match:
        return _normalize_factory_code(label_match.group(1))
    generic_match = re.search(r"\b[A-Z]\d{6,}[A-Z0-9]*\b", value, flags=re.IGNORECASE)
    if generic_match:
        return _normalize_factory_code(generic_match.group(0))
    return ""


def _normalize_factory_code(value: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def _parse_date_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    match = re.search(r"([0-9]{4})[-/年.]([0-9]{1,2})[-/月.]([0-9]{1,2})", text)
    if not match:
        return ""
    year, month, day = match.groups()
    return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"


# 表单 → 识别入口。放在全部规则函数之后定义；键必须与 FLOW_VISUAL_RULES_BY_TABLE 一致，
# 否则评测枚举出的案例与识别实际执行的表单对不上。
_FLOW_VISUAL_CHECKERS_BY_TABLE: dict[str, Callable[..., None]] = {
    "RF_TW_PmFlowCalibrate": _check_pm_flow_calibration_visual,
    "RF_HY_O3VALUEPASS": _check_o3_transfer_six_point_visual,
    "RF_M_GASEOUSFLOWCHECK": _check_gas_flow_display_visual,
    "RF_Q_GaseousFlowCheck": _check_gas_flow_display_visual,
    **{table: _check_pm_membrane_visual for table in PM_MEMBRANE_VISUAL_RULE_TABLES},
    **{table: _check_pm_temp_pressure_visual for table in PM_TEMP_PRESSURE_VISUAL_RULE_TABLES},
}
assert set(_FLOW_VISUAL_CHECKERS_BY_TABLE) == set(FLOW_VISUAL_RULES_BY_TABLE)

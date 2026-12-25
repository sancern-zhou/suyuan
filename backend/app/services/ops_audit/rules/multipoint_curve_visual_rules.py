"""Archive multipoint calibration curve photos for manual review.

会议口径（2026-12-24）：多点校准曲线不做多模态识别。历史回看 111 次识别里
PASS 82、疑似 22、资料不足 7，最近一次每日视觉审核 44 条多点结论全部停在
"待人工确认"，没有一条可报告；其中 13 条 reason_code 是提示词明确要求不要判的
POLLUTANT_MISMATCH。继续识别只消耗调用与人工注意力，不如把原图直接放进报告。

本模块因此只做两件事：

1. 曲线图片一律归档（不再依赖识别命中），由清单透传到报告，供人工看原图；
2. 已配置在线 OCR 时读取照片水印日期，与 RF 表单检查日期比对；未配置 OCR 时
   不调用任何模型，只归档图片，并在视觉统计里写明水印核验未执行。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from app.services.ops_audit.config import load_semantic_review_profiles
from app.services.ops_audit.models import Issue
from app.services.ops_audit.remote_fetch import guarded_get
from app.services.ops_audit.rules.attachment_ocr_rules import (
    _add_visual_diagnostic_issue,
    _flow_photo_reference_windows,
    _parse_date_value,
)
from app.services.ops_audit.rules.base import add_issue
from app.services.ops_audit.semantic.ocr_adapter import (
    extract_attachment_json,
    ocr_enabled_for,
    sealed_image,
)
from app.services.ops_audit.visual_config import flow_visual_enabled_rule_ids, visual_prompt


WATERMARK_RULE_ID = "ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW"
# 只读水印日期的识别任务：配置了在线 OCR 时走 qwen-vl-ocr，不读曲线内容。
DATE_TASK = "multipoint_curve_photo_date"
MULTIPOINT_TABLES = {
    "RF_Q_GASEOUSMULTIPOINT_CO": ("CO", "ppm"),
    "RF_Q_GASEOUSMULTIPOINT_NO2": ("NO2", "ppb"),
    "RF_Q_GASEOUSMULTIPOINT_O3": ("O3", "ppb"),
    "RF_Q_GASEOUSMULTIPOINT_SO2": ("SO2", "ppb"),
}
CONCENTRATION_FIELDS = ("MCLBZ10", "MCLBZ20", "MCLBZ40", "MCLBZ60", "MCLBZ80")
# 历史多点表单没有 CHECKDATE（64 单全部为空），校准日期与各浓度点作业时段记在这些列上。
REFERENCE_DATE_FIELDS = ("CALIBRATIONDATE", "CHECKDATE")
REFERENCE_WINDOW_START_FIELDS = (
    *(f"MCLSDTDATE{point}" for point in ("10", "20", "40", "60", "80")),
    "LINGDIANSDTDATE",
    "CheckSdt",
    "CHECKSDT",
    "SdtTime",
)
REFERENCE_WINDOW_END_FIELDS = (
    *(f"MCLEDTDATE{point}" for point in ("10", "20", "40", "60", "80")),
    "LINGDIANEDTDATE",
    "CheckEdt",
    "CHECKEDT",
    "EdtTime",
)
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
CURVE_KEYWORDS = ("曲线", "梯度图", "gradient", "curve")
EXCLUDED_IMAGE_KEYWORDS = ("记录表", "计算表", "结果表")
SKIP_VALUES = {"", "/", "-", "无", "不适用", "none", "null", "nan"}


def build_multipoint_curve_visual_tasks(
    order: dict[str, Any],
    forms: list[tuple[str, dict[str, Any]]],
    attachments: list[dict[str, Any]],
    wo_commonfiles: list[dict[str, Any]],
    *,
    evidence_dir: Path,
) -> list[dict[str, Any]]:
    """Build one archive task for each quarterly gas multipoint form.

    任务不受启用规则清单约束：曲线原图要进报告，归档不依赖是否做水印核验。
    """

    items = _attachment_items(attachments, wo_commonfiles)
    tasks = []
    seen_forms: set[tuple[Any, ...]] = set()
    for table, form in forms:
        if table not in MULTIPOINT_TABLES or form.get("_query_error"):
            continue
        signature = _form_signature(table, form)
        if signature in seen_forms:
            continue
        seen_forms.add(signature)
        pollutant, unit = MULTIPOINT_TABLES[table]
        candidates = [
            item
            for item in items
            if _attachment_matches_table(item, table) and _is_curve_candidate(item)
        ]
        tasks.append(
            {
                "task_type": "multipoint_curve_visual",
                "order": order,
                "table": table,
                "form": form,
                "pollutant": pollutant,
                "unit": unit,
                "form_concentrations": _form_concentrations(form),
                "candidate_items": candidates,
                "evidence_dir": str(evidence_dir.resolve()),
            }
        )
    return tasks


def run_multipoint_curve_visual_task(task: dict[str, Any], issues: list[Issue]) -> None:
    """Archive curve photos for the report and optionally check the watermark date."""

    candidates = list(task.get("candidate_items") or [])
    archived = [_archive_candidate(task, item) for item in candidates]
    task["reference_dates"] = sorted(_reference_dates(task))
    task["curve_evidence"] = archived
    _report_archive_failures(task, archived, issues)
    task["watermark_status"] = "skipped_rule_disabled"
    if WATERMARK_RULE_ID not in _enabled_rule_ids():
        return
    if not ocr_enabled_for(DATE_TASK):
        # 会议口径：不做多模态识别。没有 OCR 就只归档原图，不调用任何模型。
        task["watermark_status"] = "skipped_no_ocr"
        return
    reference_dates = set(task["reference_dates"])
    if not reference_dates:
        task["watermark_status"] = "skipped_no_reference_date"
        return
    task["watermark_status"] = "executed"
    for archived_item in archived:
        if archived_item.get("status") != "success":
            continue
        archived_item["watermark_status"] = _check_watermark_date(
            task, archived_item, reference_dates, issues
        )


def _report_archive_failures(
    task: dict[str, Any],
    archived: list[dict[str, Any]],
    issues: list[Issue],
) -> None:
    """取图失败只记技术诊断：报告会缺这些原图，必须留痕，但不计入工单问题。"""

    failed = [item for item in archived if item.get("status") != "success"]
    if not failed:
        return
    add_issue(
        issues,
        "ATTACHMENT_FLOW_VISUAL_DIAGNOSTIC",
        "附件读数一致性",
        "低",
        f"attachment.vision.diagnostic.{task.get('table')}",
        f"多点曲线原图获取失败 {len(failed)} 张，报告缺少这些原图",
        json.dumps(
            {
                "working_order_code": _working_order_code(task),
                "rf_table": task.get("table"),
                "pollutant_type": task.get("pollutant"),
                "failed_count": len(failed),
                "failures": [
                    {"filename": item.get("filename"), "source": item.get("source"), "error": item.get("error")}
                    for item in failed[:10]
                ],
                "report_classification": "technical_diagnostic",
                "counts_as_work_order_issue": False,
            },
            ensure_ascii=False,
            default=str,
        ),
    )


def _check_watermark_date(
    task: dict[str, Any],
    archived_item: dict[str, Any],
    reference_dates: set[str],
    issues: list[Issue],
) -> str:
    """逐图记录识别结果，不用首张图片代表整组。"""

    result = extract_attachment_json(
        str(archived_item["local_path"]),
        provider="flow_visual",
        task=DATE_TASK,
        prompt=visual_prompt(DATE_TASK),
    )
    if result.get("status") != "success":
        _add_visual_diagnostic_issue(
            issues,
            task["order"],
            task["table"],
            {**archived_item, "source_path": archived_item.get("source"), "types": ["photo"]},
            result,
        )
        return "ocr_failed"
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    watermark_date = _parse_date_value(data.get("watermark_date")) or _parse_date_value(
        data.get("watermark_text")
    )
    if watermark_date is None:
        # 看不清就没结论：与清洗/半年口径一致，不把读不出日期当成问题。
        return "unreadable"
    archived_item["watermark_date"] = watermark_date.isoformat()
    if watermark_date.isoformat() in reference_dates:
        return "matched"

    evidence = {
        "working_order_code": _working_order_code(task),
        "station_id": task.get("order", {}).get("STATIONID"),
        "rf_table": task.get("table"),
        "pollutant_type": task.get("pollutant"),
        "form_concentrations": task.get("form_concentrations", []),
        "concentration_unit": task.get("unit"),
        "attachment_filename": archived_item.get("filename"),
        "source": archived_item.get("source"),
        "attachment_local_path": archived_item.get("local_path"),
        "watermark_date": watermark_date.isoformat(),
        "watermark_text": data.get("watermark_text"),
        "watermark_confidence": data.get("watermark_confidence"),
        "vision_image_sha256": result.get("image_sha256"),
        "reference_dates": sorted(reference_dates),
        "needs_manual_review": True,
        "review_basis": "曲线照片水印日期与表单检查日期不一致，需人工核验照片拍摄时间。",
    }
    add_issue(
        issues,
        WATERMARK_RULE_ID,
        "附件时间一致性",
        "中",
        f"attachment.multipoint.{str(task.get('pollutant') or '').lower()}.watermark_date",
        (
            f"多点校准曲线照片“{archived_item.get('filename')}”水印日期"
            f"{watermark_date.isoformat()}与RF表单检查日期"
            f"{'、'.join(sorted(reference_dates))}不一致，需人工核验"
        ),
        json.dumps(evidence, ensure_ascii=False, default=str),
    )
    return "mismatch"


def _reference_dates(task: dict[str, Any]) -> set[str]:
    """表单可接受的拍摄日期：校准日期与各浓度点作业时段覆盖的日期。

    两边都取不到时不评估——多点表单的 CHECKDATE 历史上恒为空，只认它会让核验形同虚设。
    """

    form = task.get("form") if isinstance(task.get("form"), dict) else {}
    dates: set[str] = set()
    for field in REFERENCE_DATE_FIELDS:
        parsed = _parse_date_value(form.get(field))
        if parsed is not None:
            dates.add(parsed.isoformat())
    for field in (*REFERENCE_WINDOW_START_FIELDS, *REFERENCE_WINDOW_END_FIELDS):
        parsed = _parse_date_value(form.get(field))
        if parsed is not None:
            dates.add(parsed.isoformat())
    for start, end in _flow_photo_reference_windows(form):
        dates.add(start.date().isoformat())
        dates.add(end.date().isoformat())
    return dates


def _archive_candidate(task: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    """把一张曲线图落盘到证据目录；不调用模型。"""

    try:
        archived = _persist_attachment(task, item)
    except Exception as exc:
        return {
            "working_order_code": _working_order_code(task),
            "rf_table": task.get("table"),
            "pollutant": task.get("pollutant"),
            "filename": item.get("filename"),
            "source": item.get("source_path"),
            "status": "failed",
            "error": str(exc)[:200],
        }
    return {
        "working_order_code": _working_order_code(task),
        "rf_table": task.get("table"),
        "pollutant": task.get("pollutant"),
        "filename": item.get("filename"),
        "source": item.get("source_path"),
        "status": "success",
        "local_path": archived["attachment_local_path"],
    }


def _enabled_rule_ids() -> set[str]:
    """启用的视觉规则清单；评测候选实验按上下文覆盖，否则读部署配置。"""

    override = flow_visual_enabled_rule_ids()
    if override is not None:
        return override
    return {
        str(rule_id)
        for rule_id in load_semantic_review_profiles().get("flow_visual_enabled_rule_ids", [])
    }


def _form_signature(table: str, form: dict[str, Any]) -> tuple[Any, ...]:
    record_id = next(
        (
            form.get(field)
            for field in ("RFQGASEOUSCHECKID", "ID", "id")
            if form.get(field) not in (None, "")
        ),
        None,
    )
    if record_id is not None:
        return (table, "id", str(record_id))
    return (
        table,
        str(form.get("WORKINGORDERCODE") or ""),
        str(form.get("POLLUTANTTYPE") or ""),
        *(_number(form.get(field)) for field in CONCENTRATION_FIELDS),
    )


def _form_concentrations(form: dict[str, Any]) -> list[float]:
    values = []
    for field in CONCENTRATION_FIELDS:
        parsed = _number(form.get(field))
        if parsed is not None:
            values.append(parsed)
    return values


def _number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if text.lower() in SKIP_VALUES:
        return None
    match = re.fullmatch(r"[-+]?\d+(?:\.\d+)?", text.replace(",", ""))
    return float(match.group(0)) if match else None


def _attachment_items(
    attachments: list[dict[str, Any]],
    wo_commonfiles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    items = []
    seen = set()
    for record in [*attachments, *wo_commonfiles]:
        filename = _first(record, "filename", "FILENAME")
        original_path = _first(record, "filepath", "FILEPATH", "path", "PATH")
        url = _first(record, "file_url", "FILEURL", "url", "URL")
        typecode = _first(record, "typecode", "TYPECODE", "TypeCode")
        source = url or original_path
        key = (str(filename or ""), str(source or ""))
        if key in seen:
            continue
        seen.add(key)
        items.append(
            {
                "filename": filename,
                "source_path": source,
                "original_path": original_path,
                "url": url,
                "typecode": typecode,
            }
        )
    return items


def _first(record: dict[str, Any], *fields: str) -> Any:
    for field in fields:
        if record.get(field) not in (None, ""):
            return record[field]
    return None


def _attachment_matches_table(item: dict[str, Any], table: str) -> bool:
    typecode = _normalized_table(item.get("typecode"))
    return bool(typecode) and typecode == _normalized_table(table)


def _normalized_table(value: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def _is_curve_candidate(item: dict[str, Any]) -> bool:
    filename = str(item.get("filename") or "").strip()
    if Path(filename).suffix.lower() not in IMAGE_EXTENSIONS:
        return False
    normalized = filename.lower().replace(" ", "")
    if any(keyword in normalized for keyword in EXCLUDED_IMAGE_KEYWORDS):
        return False
    if any(keyword in normalized for keyword in CURVE_KEYWORDS):
        return True
    # Production attachments often use concise names such as ``O3多点.png``
    # or ``四气态多点.png``.  Keep single-point screenshots such as
    # ``O3多点90.jpg`` excluded because they do not show the full curve.
    return "多点" in normalized and not re.search(r"多点\d+", normalized)


def _persist_attachment(task: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    target_dir = (
        Path(task["evidence_dir"])
        / _safe_component(_working_order_code(task))
        / _safe_component(str(task["pollutant"]))
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    source = str(item.get("source_path") or "").strip()
    if not source:
        raise ValueError("附件路径为空")
    filename = _safe_filename(str(item.get("filename") or Path(source).name or "curve.jpg"))
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()[:10]
    target = target_dir / f"{Path(filename).stem}_{digest}{Path(filename).suffix.lower()}"
    if not target.exists():
        # 评测回放：来源已封存时用封存内容落盘，不访问附件源。
        sealed = sealed_image(source)
        if sealed is not None:
            if sealed.get("status") != "success":
                raise ValueError(str(sealed.get("error") or "封存图片不可用"))
            target.write_bytes(sealed["data"])
        elif source.startswith(("http://", "https://")):
            response = guarded_get(source, timeout=30)
            response.raise_for_status()
            target.write_bytes(response.content)
        else:
            local_source = _resolve_local_source(source)
            if local_source is not None:
                shutil.copy2(local_source, target)
            else:
                remote_url = _relative_source_url(source)
                if not remote_url:
                    raise FileNotFoundError(source)
                response = guarded_get(remote_url, timeout=30)
                response.raise_for_status()
                target.write_bytes(response.content)
    if target.stat().st_size == 0:
        raise ValueError("附件内容为空")
    return {
        **_attachment_evidence(item),
        "attachment_local_path": str(target.resolve()),
    }


def _resolve_local_source(source: str) -> Path | None:
    path = Path(source).expanduser()
    if path.is_file():
        return path
    root = str(os.getenv("OPS_ATTACHMENT_ROOT") or os.getenv("ATTACHMENT_ROOT") or "").strip()
    if root:
        rooted = Path(root).expanduser() / source.lstrip("/")
        if rooted.is_file():
            return rooted
    return None


def _relative_source_url(source: str) -> str:
    base_url = str(os.getenv("OPS_ATTACHMENT_BASE_URL") or os.getenv("ATTACHMENT_BASE_URL") or "").strip()
    if not base_url or not source.startswith("/"):
        return ""
    return urljoin(base_url.rstrip("/") + "/", source.lstrip("/"))


def _attachment_evidence(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "attachment_filename": item.get("filename"),
        "attachment_original_path": item.get("original_path"),
        "attachment_url": item.get("url"),
        "attachment_local_path": item.get("attachment_local_path"),
    }


def _safe_filename(filename: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", filename).strip(" .")
    return cleaned or "curve.jpg"


def _safe_component(value: str) -> str:
    return _safe_filename(value).replace(".", "_")


def _working_order_code(task: dict[str, Any]) -> str:
    return str(
        task.get("order", {}).get("WORKINGORDERCODE")
        or task.get("form", {}).get("WORKINGORDERCODE")
        or "unknown"
    )

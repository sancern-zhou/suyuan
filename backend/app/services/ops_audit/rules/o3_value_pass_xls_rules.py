"""O3 value-pass XLS attachment checks."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

from app.services.ops_audit.models import Issue
from app.services.ops_audit.remote_fetch import guarded_get
from app.services.ops_audit.rules.base import add_issue

RULE_ID = "ATTACHMENT_O3_VALUE_PASS_XLS_VALUE_MISMATCH"
READ_FAILED_DIAGNOSTIC_RULE_ID = "ATTACHMENT_XLS_READ_FAILED_DIAGNOSTIC"
MISSING_XLS_REVIEW_RULE_ID = "ATTACHMENT_O3_VALUE_PASS_XLS_MISSING_REVIEW"
ENCRYPTED_XLS_REVIEW_RULE_ID = "ATTACHMENT_O3_VALUE_PASS_XLS_ENCRYPTED_REVIEW"
HISTORY_CONFLICT_REVIEW_RULE_ID = "RF_O3_UPPER_STANDARD_HISTORY_CONFLICT_REVIEW"
UNPARSEABLE_FORMULA_REVIEW_RULE_ID = "ATTACHMENT_O3_UPPER_FORMULA_UNPARSEABLE_REVIEW"
FLOW_MISSING_RULE_ID = "RF_O3_VALUE_PASS_FLOW_VALUE_MISSING"
FIELD_POSITION_RULE_ID = "RF_O3_VALUE_PASS_FIELD_POSITION_SUSPECT"
RF_TABLE = "RF_HY_O3VALUEPASS"
XLSX_SCAN_MAX_ROWS = 200
XLSX_SCAN_MAX_COLUMNS = 8
_ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ENCRYPTED_PACKAGE_STREAM = "EncryptedPackage".encode("utf-16-le")

COMPARISONS = [
    {"field": "DEVICEDELIVERMODEL", "label": "斜率", "cell": "F"},
    {"field": "DELIVERFC", "label": "截距(ppb)", "cell": "F"},
    {"field": "DENSITY1VALUE", "label": "相对于前一次传递的改变(%)", "cell": "F"},
]

UPPER_STANDARD_COMPARISONS = (
    {"field": "WORKDENSITY6VALUE", "label": "上级标准传递日期", "comparison_type": "date"},
    {"field": "DELIVERTO6VALUE", "label": "上级标准传递公式", "comparison_type": "formula"},
    {"field": "BVALUE", "label": "上级标准有效期", "comparison_type": "date"},
)
UPPER_STANDARD_FIELDS = (
    "DELIVER6VALUE",
    "DELIVERFROM6VALUE",
    "AVALUE",
    "WORKDENSITY6VALUE",
    "DELIVERTO6VALUE",
    "BVALUE",
)

UPPER_STANDARD_SECTION_LABELS = ("上级臭氧传递标准", "参考光电仪")
UPPER_STANDARD_LABEL_FIELDS = {
    "型号": "DELIVER6VALUE",
    "设备号": "DELIVERFROM6VALUE",
    "序列号": "AVALUE",
    "传递日期": "WORKDENSITY6VALUE",
    "认证日期": "WORKDENSITY6VALUE",
    "传递公式": "DELIVERTO6VALUE",
    "认证公式": "DELIVERTO6VALUE",
    "传递有效期限": "BVALUE",
    "认证有效期限": "BVALUE",
}


def check_o3_value_pass_xls_values(
    order: dict[str, Any],
    forms: list[tuple[str, dict[str, Any]]],
    attachments: list[dict[str, Any]],
    wo_commonfiles: list[dict[str, Any]],
    issues: list[Issue],
    *,
    attachment_read_cache: dict[tuple[Any, ...], dict[str, Any]] | None = None,
    enable_value_comparison: bool = True,
) -> None:
    """Compare RF_HY_O3VALUEPASS values with the uploaded XLS first sheet."""

    relevant_forms = [form for table, form in forms if table == RF_TABLE and not form.get("_query_error")]
    if not relevant_forms:
        return

    records = attachments + wo_commonfiles
    xls_items = _xls_items(records)
    pdf_items = _pdf_items(records)
    read_cache = attachment_read_cache if attachment_read_cache is not None else {}
    for form in relevant_forms:
        _check_o3_value_pass_form_fields(order, form, issues)
        if not xls_items:
            _add_missing_xls_review_issue(order, form, records, issues)
        if not enable_value_comparison:
            continue
        selected_xls = _select_matching_xls_item(form, xls_items, read_cache=read_cache)
        selected_items = [item for item in (selected_xls, _select_item(pdf_items)) if item]
        if not selected_items:
            continue
        for item in selected_items:
            cell_values = _read_cells_cached(item, read_cache)
            if cell_values.get("status") != "success":
                error_text = str(cell_values.get("error") or "")
                if cell_values.get("error_kind") == "encrypted_workbook":
                    _add_encrypted_xls_review_issue(order, form, item, error_text, issues)
                    continue
                if item.get("attachment_kind") == "pdf" or _is_unavailable_attachment_source_error(error_text):
                    continue
                if _is_missing_dependency_error(error_text):
                    _add_read_failed_diagnostic_issue(order, form, item, error_text, issues)
                    continue
                _add_issue(order, form, item, [{"status": "xls_read_error", "error": cell_values.get("error")}], issues)
                continue

            comparisons = _compare_values(form, cell_values["cells"])
            failed = [comparison for comparison in comparisons if comparison["status"] != "match"]
            unparseable = [comparison for comparison in failed if comparison["status"] == "formula_unparseable"]
            mismatches = [comparison for comparison in failed if comparison["status"] != "formula_unparseable"]
            if mismatches:
                _add_issue(order, form, item, mismatches, issues)
            if unparseable:
                _add_unparseable_formula_review_issue(order, form, item, unparseable, issues)


def build_o3_upper_standard_history_conflicts(
    forms_by_code: dict[str, list[tuple[str, dict[str, Any]]]],
    current_codes: set[str],
) -> dict[str, list[Issue]]:
    grouped: dict[
        tuple[Any, ...],
        dict[tuple[str, str], list[dict[str, Any]]],
    ] = defaultdict(lambda: defaultdict(list))

    for code, forms in forms_by_code.items():
        for table, form in forms:
            if table != RF_TABLE or form.get("_query_error"):
                continue
            fingerprint = _upper_standard_fingerprint(form)
            identity = _upper_standard_identity_pair(form)
            if fingerprint is None or identity is None:
                continue
            grouped[fingerprint][identity].append(
                {
                    "working_order_code": str(code),
                    "model": form.get("DELIVER6VALUE"),
                    "device_number": form.get("DELIVERFROM6VALUE"),
                    "serial_number": form.get("AVALUE"),
                    "transfer_date": form.get("WORKDENSITY6VALUE"),
                    "transfer_formula": form.get("DELIVERTO6VALUE"),
                    "expiry_date": form.get("BVALUE"),
                }
            )

    issues_by_code: dict[str, list[Issue]] = defaultdict(list)
    for fingerprint, alternatives_by_identity in grouped.items():
        if len(alternatives_by_identity) < 2:
            continue
        alternatives = []
        affected_codes = set()
        for records in alternatives_by_identity.values():
            order_codes = sorted({record["working_order_code"] for record in records})
            affected_codes.update(order_codes)
            alternatives.append(
                {
                    "model": records[0]["model"],
                    "device_number": records[0]["device_number"],
                    "order_codes": order_codes,
                }
            )
        alternatives.sort(key=lambda item: (str(item.get("model") or ""), str(item.get("device_number") or "")))
        sample_records = next(iter(alternatives_by_identity.values()))
        sample = sample_records[0]
        for code in sorted(affected_codes & current_codes):
            evidence = {
                "current_working_order_code": code,
                "rf_table": RF_TABLE,
                "needs_manual_review": True,
                "review_reason": "same_upper_standard_batch_has_conflicting_identity",
                "fingerprint": {
                    "serial_number": sample["serial_number"],
                    "transfer_date": sample["transfer_date"],
                    "transfer_formula": sample["transfer_formula"],
                    "expiry_date": sample["expiry_date"],
                    "normalized": list(fingerprint),
                },
                "alternatives": alternatives,
            }
            issue_list: list[Issue] = []
            add_issue(
                issue_list,
                HISTORY_CONFLICT_REVIEW_RULE_ID,
                "跨工单证据复核",
                "中",
                "rf.RF_HY_O3VALUEPASS.upper_standard_identity",
                "同一O3上级标准批次存在不同型号/设备号填法，需结合证书人工确认",
                json.dumps(evidence, ensure_ascii=False, default=str),
            )
            issues_by_code[code].extend(issue_list)
    return dict(issues_by_code)


def _upper_standard_fingerprint(form: dict[str, Any]) -> tuple[Any, ...] | None:
    serial_number = _normalize_identity_text(form.get("AVALUE"))
    if serial_number in {"", "NA", "NONE", "NULL"}:
        return None
    transfer_formula = _parse_linear_formula(form.get("DELIVERTO6VALUE"))
    transfer_date = _normalize_date_value(form.get("WORKDENSITY6VALUE"))
    expiry_date = _normalize_date_value(form.get("BVALUE"))
    if transfer_formula is None or len(transfer_date) < 3 or len(expiry_date) < 3:
        return None
    return (
        serial_number,
        round(transfer_formula[0], 8),
        round(transfer_formula[1], 8),
        transfer_date,
        expiry_date,
    )


def _upper_standard_identity_pair(form: dict[str, Any]) -> tuple[str, str] | None:
    model = _normalize_identity_text(form.get("DELIVER6VALUE"))
    if not model:
        return None
    raw_device = str(form.get("DELIVERFROM6VALUE") or "").strip()
    device = _normalize_identity_text(raw_device)
    if raw_device in {"", "/", "-", "\\"} or device in {"", "NA", "NONE", "NULL"}:
        device = "NO_DEVICE_NUMBER"
    return model, device


def _add_missing_xls_review_issue(
    order: dict[str, Any],
    form: dict[str, Any],
    records: list[dict[str, Any]],
    issues: list[Issue],
) -> None:
    upper_standard = {
        "model": form.get("DELIVER6VALUE"),
        "device_number": form.get("DELIVERFROM6VALUE"),
        "serial_number": form.get("AVALUE"),
        "transfer_date": form.get("WORKDENSITY6VALUE"),
        "transfer_formula": form.get("DELIVERTO6VALUE"),
        "expiry_date": form.get("BVALUE"),
    }
    available_attachments = []
    for record in records:
        sources = _source_candidates(record)
        available_attachments.append(
            {
                "filename": _first_present(record, ["FILENAME", "filename", "FileName", "NAME", "name"]),
                "source_path": sources[0] if sources else None,
                "source_paths": sources,
            }
        )
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE") or form.get("WORKINGORDERCODE"),
        "rf_table": RF_TABLE,
        "needs_manual_review": True,
        "review_reason": "missing_o3_transfer_workbook",
        "upper_standard": upper_standard,
        "available_attachments": available_attachments,
    }
    add_issue(
        issues,
        MISSING_XLS_REVIEW_RULE_ID,
        "附件证据复核",
        "中",
        f"attachment.{RF_TABLE}.xls",
        "O3量值传递工单缺少XLS/XLSX计算附件，当前传递斜率及上级标准身份需人工复核",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _check_o3_value_pass_form_fields(
    order: dict[str, Any],
    form: dict[str, Any],
    issues: list[Issue],
) -> None:
    missing = []
    position_suspects = []
    # In the current RF_HY_O3VALUEPASS template, groups 4-6 store metadata such
    # as dates, model, serial number, and formula fragments. Only groups 1-3
    # are stable enough for deterministic transfer-flow completeness checks.
    for point in range(1, 4):
        flow_field = f"DELIVER{point}VALUE"
        related_fields = [
            f"WORKDENSITY{point}VALUE",
            f"DELIVERFROM{point}VALUE",
            f"DELIVERTO{point}VALUE",
        ]
        raw_flow = form.get(flow_field)
        related_values = {field: form.get(field) for field in related_fields if field in form}
        if _is_low_value(raw_flow) and any(not _is_low_value(value) for value in related_values.values()):
            missing.append(
                {
                    "point": point,
                    "field": flow_field,
                    "value": raw_flow,
                    "related_values": related_values,
                }
            )
        if _looks_like_non_flow_value(raw_flow):
            position_suspects.append(
                {
                    "point": point,
                    "field": flow_field,
                    "value": raw_flow,
                    "suggested_check": "传递流量字段疑似填入日期或设备信息",
                }
            )
    if missing:
        _add_form_field_issue(
            order,
            form,
            FLOW_MISSING_RULE_ID,
            "表单完整性",
            "高",
            f"rf.{RF_TABLE}.{missing[0]['field']}",
            f"O3量值传递第{missing[0]['point']}组传递流量未填写",
            missing,
            issues,
        )
    if position_suspects:
        _add_form_field_issue(
            order,
            form,
            FIELD_POSITION_RULE_ID,
            "表单数值逻辑",
            "高",
            f"rf.{RF_TABLE}.{position_suspects[0]['field']}",
            "O3量值传递传递流量字段疑似填入日期或设备信息",
            position_suspects,
            issues,
        )


def _add_form_field_issue(
    order: dict[str, Any],
    form: dict[str, Any],
    rule_id: str,
    category: str,
    severity: str,
    field: str,
    message: str,
    violations: list[dict[str, Any]],
    issues: list[Issue],
) -> None:
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE") or form.get("WORKINGORDERCODE"),
        "rf_table": RF_TABLE,
        "violations": violations[:20],
    }
    add_issue(
        issues,
        rule_id,
        category,
        severity,
        field,
        message,
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _is_low_value(value: Any) -> bool:
    return str(value or "").strip() in {"", "/", "-", "无", "NA", "N/A", "nan", "NaN", "null", "None"}


def _looks_like_non_flow_value(value: Any) -> bool:
    text = str(value or "").strip()
    if not text or _is_low_value(text):
        return False
    if re.search(r"\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}", text):
        return True
    upper = text.upper()
    return any(token in upper for token in ("TE-", "49I", "146I", "CM", "LGH", "MODEL", "????"))


def _xls_items(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items = []
    for record in records:
        name = _first_present(record, ["FILENAME", "filename", "FileName", "NAME", "name", "TITLE", "title"])
        sources = _source_candidates(record)
        source = sources[0] if sources else None
        if not _is_xls_attachment(name, sources):
            continue
        items.append({"filename": name, "source_path": source, "source_paths": sources, "raw": record})
    return items


def _pdf_items(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items = []
    for record in records:
        name = _first_present(record, ["FILENAME", "filename", "FileName", "NAME", "name", "TITLE", "title"])
        sources = _source_candidates(record)
        source = sources[0] if sources else None
        if not _is_pdf_attachment(name, sources):
            continue
        descriptor = " ".join(str(value or "") for value in [name, *sources]).lower()
        if "o3" not in descriptor and "臭氧" not in descriptor:
            continue
        items.append({"filename": name, "source_path": source, "source_paths": sources, "raw": record, "attachment_kind": "pdf"})
    return items


def _is_xls_attachment(name: Any, sources: list[str]) -> bool:
    for value in [name, *sources]:
        suffix = Path(urlparse(str(value or "")).path).suffix.lower()
        if suffix in {".xls", ".xlsx"}:
            return True
    return False


def _is_pdf_attachment(name: Any, sources: list[str]) -> bool:
    for value in [name, *sources]:
        suffix = Path(urlparse(str(value or "")).path).suffix.lower()
        if suffix == ".pdf":
            return True
    return False


def _select_item(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not items:
        return None
    return sorted(items, key=lambda item: str(item.get("filename") or item.get("source_path") or ""))[0]


def _select_matching_xls_item(
    form: dict[str, Any],
    items: list[dict[str, Any]],
    *,
    read_cache: dict[tuple[Any, ...], dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Select the XLS whose structure and values best represent the RF form.

    An O3 transfer order can contain both the operator's transfer worksheet and
    a supplier/authority report.  Filename ordering is not a reliable way to
    distinguish them (and previously selected the GDEEMC report in some
    orders).  Parse every candidate and rank by comparison quality first;
    filename hints are only a deterministic tie-breaker.
    """
    if not items:
        return None

    read_cache = read_cache if read_cache is not None else {}
    ranked: list[tuple[tuple[int, int, int, int, str], dict[str, Any]]] = []
    for item in items:
        read_result = _read_cells_cached(item, read_cache)
        if read_result.get("status") != "success":
            ranked.append(((0, 0, -1, _xls_filename_priority(item), _item_name(item)), item))
            continue
        comparisons = _compare_values(form, read_result.get("cells", {}))
        comparable = [comparison for comparison in comparisons if comparison.get("field") in {
            "DEVICEDELIVERMODEL", "DELIVERFC", "DENSITY1VALUE"
        }]
        matches = sum(comparison.get("status") == "match" for comparison in comparable)
        populated = sum(comparison.get("status") != "missing_xls_value" for comparison in comparable)
        problems = sum(comparison.get("status") not in {"match"} for comparison in comparable)
        # More complete/matching templates win.  A name hint is only used when
        # the parsed evidence is otherwise tied.
        key = (matches, populated, -problems, _xls_filename_priority(item), _item_name(item))
        ranked.append((key, item))
    return max(ranked, key=lambda pair: pair[0])[1]


def _item_name(item: dict[str, Any]) -> str:
    return str(item.get("filename") or item.get("source_path") or "")


def _xls_filename_priority(item: dict[str, Any]) -> int:
    """Use naming conventions only as a tie-breaker, never as the selector."""
    name = _item_name(item).lower()
    score = 0
    if "报告" in name or "gdeemc" in name:
        score -= 2
    if "标准传递" in name or "valuepass" in name:
        score += 1
    return score


def _read_cells(item: dict[str, Any]) -> dict[str, Any]:
    if item.get("attachment_kind") == "pdf":
        return _read_cells_from_pdf_item(item)
    sources = item.get("source_paths")
    if not isinstance(sources, list) or not sources:
        sources = [item.get("source_path")]
    errors = []
    for source_value in sources:
        source = str(source_value or "").strip()
        if not source:
            continue
        resolved = _resolve_source(source)
        if resolved.get("status") == "success":
            return _read_cells_from_path(Path(str(resolved["path"])))
        errors.append(f"{source}: {resolved.get('error')}")
    return {"status": "error", "error": "；".join(errors) or "附件路径为空"}


def _read_cells_cached(
    item: dict[str, Any],
    cache: dict[tuple[Any, ...], dict[str, Any]],
) -> dict[str, Any]:
    cache_key = _attachment_read_cache_key(item)
    if cache_key not in cache:
        cache[cache_key] = _read_cells(item)
    return cache[cache_key]


def _attachment_read_cache_key(item: dict[str, Any]) -> tuple[Any, ...]:
    sources = item.get("source_paths")
    if not isinstance(sources, list) or not sources:
        sources = [item.get("source_path")]
    source_keys = sorted(
        {
            _source_cache_identity(str(source or "").strip())
            for source in sources
            if str(source or "").strip()
        },
        key=repr,
    )
    if not source_keys:
        source_keys = [("filename", _item_name(item))]
    return (str(item.get("attachment_kind") or "xls"), *source_keys)


def _source_cache_identity(source: str) -> tuple[Any, ...]:
    parsed = urlparse(source)
    if parsed.scheme in {"http", "https"}:
        return "url", source
    path = Path(source).expanduser()
    if path.is_file():
        stat = path.stat()
        return "file", str(path.resolve()), stat.st_size, stat.st_mtime_ns
    return "source", source


def _read_cells_from_pdf_item(item: dict[str, Any]) -> dict[str, Any]:
    result = _read_pdf_text(item)
    if result.get("status") != "success":
        return result
    return {"status": "success", "cells": _cells_from_pdf_text(str(result.get("text") or ""))}


def _read_pdf_text(item: dict[str, Any]) -> dict[str, Any]:
    sources = item.get("source_paths")
    if not isinstance(sources, list) or not sources:
        sources = [item.get("source_path")]
    errors = []
    for source_value in sources:
        source = str(source_value or "").strip()
        if not source:
            continue
        resolved = _resolve_source(source)
        if resolved.get("status") != "success":
            errors.append(f"{source}: {resolved.get('error')}")
            continue
        path = Path(str(resolved["path"]))
        try:
            completed = subprocess.run(
                ["pdftotext", "-layout", str(path), "-"],
                check=True,
                capture_output=True,
                text=True,
                timeout=20,
            )
        except Exception as exc:
            errors.append(f"{source}: {exc}")
            continue
        return {"status": "success", "text": completed.stdout}
    return {"status": "error", "error": "；".join(errors) or "PDF附件路径为空"}


def _cells_from_pdf_text(text: str) -> dict[str, list[dict[str, Any]]]:
    cells = {
        "__source_type": "pdf_text",
        "DEVICEDELIVERMODEL": [],
        "DELIVERFC": [],
        "DENSITY1VALUE": [],
        "TRANSFER_FORMULA": [],
    }
    for index, line in enumerate(text.splitlines(), start=1):
        normalized = _normalize_label(line)
        if not normalized:
            continue
        if "斜率" in normalized and not cells["DEVICEDELIVERMODEL"]:
            cells["DEVICEDELIVERMODEL"].append({"cell": f"pdf:{index}", "value": _first_number_text(line)})
        if "截距" in normalized and not cells["DELIVERFC"]:
            cells["DELIVERFC"].append({"cell": f"pdf:{index}", "value": _first_number_text(line)})
        if "改变" in normalized and "前一次" in normalized:
            cells["DENSITY1VALUE"].append({"cell": f"pdf:{index}", "value": _first_number_text(line)})
        if "公式" in normalized and ("传递" in normalized or "拟合" in normalized or "线性" in normalized):
            cells["TRANSFER_FORMULA"].append({"cell": f"pdf:{index}", "value": line.strip()})
    return cells


def _first_number_text(text: str) -> str:
    match = re.search(r"[-+]?\d+(?:\.\d+)?%?", str(text or ""))
    return match.group(0) if match else ""


def _read_cells_from_path(path: Path) -> dict[str, Any]:
    # 以文件头判定真实格式：源库存在扩展名为 .xlsx 实为 OLE2 容器（老 .xls 或加密
    # OOXML）的附件，也有 .xls 后缀实为 ZIP 的情况，按扩展名选解析器会误报。
    workbook_format = _workbook_format(path)
    if workbook_format == "encrypted":
        return {
            "status": "error",
            "error": "附件为加密的Excel工作簿（设置了打开密码），无法自动读取比对",
            "error_kind": "encrypted_workbook",
        }
    try:
        if workbook_format == "xlsx":
            from openpyxl import load_workbook

            # 传文件句柄：openpyxl 仅对字符串/Path 参数按 .xls 后缀直接拒绝，
            # 而源库存在后缀错误但内容为 OOXML 的附件，已由文件头判定为 xlsx。
            with path.open("rb") as handle:
                wb = load_workbook(handle, data_only=True, read_only=True)
                try:
                    cells = _worksheet_dynamic_cells(wb.worksheets[0])
                finally:
                    wb.close()
            return {"status": "success", "cells": cells}
        if workbook_format == "xls":
            import xlrd

            book = xlrd.open_workbook(str(path))
            sheet = book.sheet_by_index(0)
            cells = _xls_sheet_dynamic_cells(sheet)
            return {"status": "success", "cells": cells}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}
    if workbook_format == "unreadable":
        return {"status": "error", "error": "无法读取附件文件"}
    return {"status": "error", "error": f"无法识别的附件格式（非XLS/XLSX文件头）：{path.suffix.lower()}"}


def _workbook_format(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            header = handle.read(8)
    except OSError:
        return "unreadable"
    if header.startswith(_ZIP_MAGICS):
        return "xlsx"
    if not header.startswith(_OLE2_MAGIC):
        return "unknown"
    return "encrypted" if _contains_encrypted_package_stream(path) else "xls"


def _contains_encrypted_package_stream(path: Path) -> bool:
    """加密 OOXML 存放在 OLE2 容器中，目录项必含 EncryptedPackage 流名（UTF-16LE）。"""
    overlap = len(_ENCRYPTED_PACKAGE_STREAM) - 1
    tail = b""
    try:
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    return False
                window = tail + chunk
                if _ENCRYPTED_PACKAGE_STREAM in window:
                    return True
                tail = window[-overlap:] if overlap > 0 else b""
    except OSError:
        return False


def _source_candidates(record: dict[str, Any]) -> list[str]:
    candidates = []
    for field in (
        "file_url",
        "fileUrl",
        "FILEURL",
        "FILE_URL",
        "URL",
        "url",
        "FILEPATH",
        "filepath",
        "PATH",
        "path",
    ):
        value = record.get(field)
        if value is None:
            continue
        source = str(value).strip()
        if source and source not in candidates:
            candidates.append(source)
    return candidates


def _worksheet_dynamic_cells(ws: Any) -> dict[str, list[dict[str, Any]]]:
    row_count = min(int(ws.max_row or 0), XLSX_SCAN_MAX_ROWS)
    if row_count <= 0:
        return _tabular_dynamic_cells([])
    rows = list(
        ws.iter_rows(
            min_row=1,
            max_row=row_count,
            min_col=1,
            max_col=XLSX_SCAN_MAX_COLUMNS,
            values_only=True,
        )
    )
    return _tabular_dynamic_cells(rows)


def _tabular_dynamic_cells(rows: list[tuple[Any, ...]]) -> dict[str, list[dict[str, Any]]]:
    def value_at(row_index: int, column_index: int) -> Any:
        if row_index < 1 or row_index > len(rows):
            return None
        row = rows[row_index - 1]
        if column_index < 1 or column_index > len(row):
            return None
        return row[column_index - 1]

    slope_row, intercept_row = _find_o3_value_pass_rows(
        (row_index, value_at(row_index, 4)) for row_index in range(1, len(rows) + 1)
    )
    cells = _dynamic_value_cells(
        slope_row,
        intercept_row,
        lambda row_index: value_at(row_index, 6),
    )
    formula_row = _find_formula_row(
        (row_index, value_at(row_index, 4)) for row_index in range(1, len(rows) + 1)
    )
    if formula_row is not None:
        cells["TRANSFER_FORMULA"] = [{"cell": f"F{formula_row}", "value": value_at(formula_row, 6)}]
    cells.update(
        _upper_standard_cells(
            len(rows),
            XLSX_SCAN_MAX_COLUMNS,
            value_at,
        )
    )
    return cells


def _xls_sheet_dynamic_cells(sheet: Any) -> dict[str, list[dict[str, Any]]]:
    slope_row, intercept_row = _find_o3_value_pass_rows(
        (row_index + 1, sheet.cell_value(row_index, 3)) for row_index in range(sheet.nrows)
    )
    cells = _dynamic_value_cells(
        slope_row,
        intercept_row,
        lambda row_index: sheet.cell_value(row_index - 1, 5) if row_index <= sheet.nrows else None,
    )
    formula_row = _find_formula_row((row_index + 1, sheet.cell_value(row_index, 3)) for row_index in range(sheet.nrows))
    if formula_row is not None:
        cells["TRANSFER_FORMULA"] = [
            {"cell": f"F{formula_row}", "value": sheet.cell_value(formula_row - 1, 5) if formula_row <= sheet.nrows else None}
        ]
    cells.update(
        _upper_standard_cells(
            sheet.nrows,
            min(sheet.ncols, 8),
            lambda row_index, column_index: sheet.cell_value(row_index - 1, column_index - 1),
        )
    )
    return cells


def _upper_standard_cells(row_count: int, column_count: int, value_at: Any) -> dict[str, list[dict[str, Any]]]:
    cells = {field: [] for field in UPPER_STANDARD_FIELDS}
    anchor_row = None
    for row_index in range(1, row_count + 1):
        row_text = "".join(_normalize_label(value_at(row_index, column_index)) for column_index in range(1, column_count + 1))
        if any(section_label in row_text for section_label in UPPER_STANDARD_SECTION_LABELS):
            anchor_row = row_index
    if anchor_row is None:
        return cells

    last_row = min(row_count, anchor_row + 10)
    for row_index in range(anchor_row + 1, last_row + 1):
        for column_index in range(1, column_count + 1):
            label = _normalize_label(value_at(row_index, column_index)).rstrip(":：")
            field = UPPER_STANDARD_LABEL_FIELDS.get(label)
            if field is None:
                continue
            value_column, value = _next_nonempty_cell(value_at, row_index, column_index + 1, column_count)
            if value_column is None:
                continue
            cells[field].append(
                {
                    "cell": f"{_column_letter(value_column)}{row_index}",
                    "value": value,
                }
            )
    return cells


def _next_nonempty_cell(
    value_at: Any,
    row_index: int,
    first_column: int,
    column_count: int,
) -> tuple[int | None, Any]:
    for column_index in range(first_column, column_count + 1):
        value = value_at(row_index, column_index)
        if not _is_blank(value):
            if _normalize_label(value).rstrip(":：") in UPPER_STANDARD_LABEL_FIELDS:
                return None, None
            return column_index, value
    return None, None


def _column_letter(column_index: int) -> str:
    result = ""
    value = column_index
    while value:
        value, remainder = divmod(value - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _find_o3_value_pass_rows(labels: Any) -> tuple[int | None, int | None]:
    slope_row = None
    intercept_row = None
    for row_index, value in labels:
        label = _normalize_label(value)
        if slope_row is None and "斜率" in label:
            slope_row = row_index
        if intercept_row is None and "截距" in label:
            intercept_row = row_index
        if slope_row is not None and intercept_row is not None:
            break
    return slope_row, intercept_row


def _find_formula_row(labels: Any) -> int | None:
    for row_index, value in labels:
        label = _normalize_label(value)
        if not label:
            continue
        if "公式" in label and ("传递" in label or "拟合" in label or "线性" in label):
            return row_index
    return None


def _dynamic_value_cells(
    slope_row: int | None,
    intercept_row: int | None,
    value_at: Any,
) -> dict[str, list[dict[str, Any]]]:
    cells = {
        "DEVICEDELIVERMODEL": [],
        "DELIVERFC": [],
        "DENSITY1VALUE": [],
    }
    if slope_row is not None:
        cells["DEVICEDELIVERMODEL"].append({"cell": f"F{slope_row}", "value": value_at(slope_row)})
    if intercept_row is not None:
        cells["DELIVERFC"].append({"cell": f"F{intercept_row}", "value": value_at(intercept_row)})
        cells["DENSITY1VALUE"].extend(
            {"cell": f"F{row_index}", "value": value_at(row_index)}
            for row_index in range(intercept_row + 1, intercept_row + 4)
        )
    return cells


def _normalize_label(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).replace("（", "(").replace("）", ")")


def _resolve_source(source: str) -> dict[str, Any]:
    if not source:
        return {"status": "error", "error": "附件路径为空"}

    parsed = urlparse(source)
    if parsed.scheme in {"http", "https"}:
        return _download_to_temp(source)

    path = Path(source).expanduser()
    if path.exists():
        return {"status": "success", "path": str(path)}

    attachment_root = os.getenv("OPS_ATTACHMENT_ROOT") or os.getenv("ATTACHMENT_ROOT")
    if attachment_root:
        rooted = Path(attachment_root).expanduser() / source.lstrip("/")
        if rooted.exists():
            return {"status": "success", "path": str(rooted)}

    attachment_base_url = os.getenv("OPS_ATTACHMENT_BASE_URL") or os.getenv("ATTACHMENT_BASE_URL")
    if attachment_base_url and source.startswith("/"):
        return _download_to_temp(urljoin(attachment_base_url.rstrip("/") + "/", source.lstrip("/")))

    return {"status": "error", "error": f"文件不存在且未配置附件根路径/基础URL：{source}"}


def _download_to_temp(url: str) -> dict[str, Any]:
    try:
        response = guarded_get(url, timeout=30)
        response.raise_for_status()
    except requests.RequestException as exc:
        return {"status": "error", "error": f"下载附件失败：{exc}"}
    suffix = Path(urlparse(url).path).suffix or ".xls"
    handle = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    try:
        handle.write(response.content)
        return {"status": "success", "path": handle.name}
    finally:
        handle.close()


def _is_unavailable_attachment_source_error(error: Any) -> bool:
    text = str(error or "")
    return (
        "附件路径为空" in text
        or "文件不存在且未配置附件根路径/基础URL" in text
        or "下载附件失败" in text
        or "附件主机无法解析" in text
    )


def _is_missing_dependency_error(error: Any) -> bool:
    text = str(error or "")
    return "No module named" in text or "ModuleNotFoundError" in text


def _add_encrypted_xls_review_issue(
    order: dict[str, Any],
    form: dict[str, Any],
    item: dict[str, Any],
    error_text: str,
    issues: list[Issue],
) -> None:
    """加密工作簿是附件可读性问题，不能据此判定表单数值与附件不一致。"""
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE") or form.get("WORKINGORDERCODE"),
        "rf_table": RF_TABLE,
        "attachment": item,
        "error": error_text,
        "needs_manual_review": True,
        "review_reason": "encrypted_workbook",
    }
    add_issue(
        issues,
        ENCRYPTED_XLS_REVIEW_RULE_ID,
        "附件证据复核",
        "中",
        f"attachment.{RF_TABLE}.xls",
        "O3量值传递XLS附件为加密工作簿（需打开密码），无法自动读取比对，需人工复核或提供未加密副本",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _add_read_failed_diagnostic_issue(
    order: dict[str, Any],
    form: dict[str, Any],
    item: dict[str, Any],
    error_text: str,
    issues: list[Issue],
) -> None:
    """依赖缺失属于运行环境问题而非工单问题，走技术诊断通道，不入业务问题清单。"""
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE") or form.get("WORKINGORDERCODE"),
        "rf_table": RF_TABLE,
        "attachment": item,
        "error": error_text,
        "report_classification": "technical_diagnostic",
    }
    add_issue(
        issues,
        READ_FAILED_DIAGNOSTIC_RULE_ID,
        "附件读数一致性",
        "低",
        f"attachment.{RF_TABLE}.xls",
        f"XLS附件读取失败（环境依赖缺失，需运维处理，不计入工单问题）：{error_text[:120]}",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _compare_values(form: dict[str, Any], cells: dict[str, Any]) -> list[dict[str, Any]]:
    comparisons = []
    for comparison in COMPARISONS:
        field = comparison["field"]
        if cells.get("__source_type") == "pdf_text" and not cells.get(field):
            continue
        cell = comparison["cell"]
        form_raw = form.get(field)
        if field == "DENSITY1VALUE" and _is_explicit_not_applicable(form_raw):
            continue
        form_value = _number(form_raw)
        form_precision = _decimal_places(form_raw)
        cell_candidates = _cell_candidates(cells.get(field), comparison)
        if field == "DENSITY1VALUE":
            cell_candidates = [
                item
                for item in cell_candidates
                if _parse_linear_formula(item.get("value")) is None
            ]
        matched_cell = _matched_cell(form_value, form_precision, cell_candidates, field)
        first_numeric_cell = next((item for item in cell_candidates if item["number"] is not None), None)
        used_cell = first_numeric_cell or (
            cell_candidates[0] if cell_candidates else {"cell": cell, "value": None, "number": None}
        )
        if form_value is None:
            status = "missing_form_value"
        elif matched_cell is not None:
            status = "match"
            used_cell = matched_cell
        elif first_numeric_cell is None:
            status = "missing_xls_value"
        else:
            status = "mismatch"
        comparisons.append(
            {
                **comparison,
                "configured_cell": cell,
                "candidate_cells": [item["cell"] for item in cell_candidates],
                "cell_candidates": [
                    {"cell": item["cell"], "value": item["value"], "number": item["number"]}
                    for item in cell_candidates
                ],
                "cell": used_cell["cell"],
                "form_value": form_raw,
                "xls_value": used_cell["value"],
                "form_number": form_value,
                "xls_number": used_cell["number"],
                "comparison_number": used_cell.get("comparison_number"),
                "comparison_transform": used_cell.get("comparison_transform", ""),
                "form_precision": form_precision,
                "status": status,
            }
        )
    comparisons.extend(_compare_transfer_formula(form, cells.get("TRANSFER_FORMULA")))
    comparisons.extend(_compare_upper_standard_values(form, cells))
    return comparisons


def _compare_upper_standard_values(form: dict[str, Any], cells: dict[str, Any]) -> list[dict[str, Any]]:
    results = []
    for comparison in UPPER_STANDARD_COMPARISONS:
        field = comparison["field"]
        candidates = cells.get(field) or []
        if not candidates:
            continue
        candidate = next((item for item in candidates if not _is_blank(item.get("value"))), candidates[0])
        form_value = form.get(field)
        xls_value = candidate.get("value")
        if _is_blank(form_value):
            status = "missing_form_value"
        else:
            status = _upper_standard_comparison_status(
                form_value,
                xls_value,
                comparison["comparison_type"],
                field=field,
            )
        results.append(
            {
                **comparison,
                "configured_cell": candidate.get("cell"),
                "candidate_cells": [item.get("cell") for item in candidates],
                "cell_candidates": candidates,
                "cell": candidate.get("cell"),
                "form_value": form_value,
                "xls_value": xls_value,
                "status": status,
            }
        )
    return results


def _upper_standard_comparison_status(
    form_value: Any,
    xls_value: Any,
    comparison_type: str,
    *,
    field: str = "",
) -> str:
    if comparison_type == "formula":
        form_formula = _parse_linear_formula(form_value)
        xls_formula = _parse_linear_formula(xls_value)
        if form_formula is None or xls_formula is None:
            return "formula_unparseable"
        matched = all(
            abs(left - right) <= 1e-9 for left, right in zip(form_formula, xls_formula, strict=True)
        )
        return "match" if matched else "mismatch"
    if comparison_type == "date":
        form_date = _normalize_date_value(form_value)
        xls_date = _normalize_date_value(xls_value)
        return "match" if _date_values_match(form_date, xls_date) else "mismatch"
    if field == "DELIVER6VALUE":
        matched = _normalize_upper_standard_model(form_value) == _normalize_upper_standard_model(xls_value)
    else:
        matched = _normalize_identity_text(form_value) == _normalize_identity_text(xls_value)
    return "match" if matched else "mismatch"


def _normalize_identity_text(value: Any) -> str:
    text = str(value or "").upper().strip()
    if re.fullmatch(r"[+-]?\d+\.0+", text):
        text = text.split(".", 1)[0]
    return re.sub(r"[^A-Z0-9]+", "", text)


def _normalize_upper_standard_model(value: Any) -> str:
    normalized = _normalize_identity_text(value)
    match = re.fullmatch(r"(?:TE|THERMO|THERMOSCIENTIFIC)?(49IPS)(?:DZAA)?", normalized)
    return match.group(1) if match else normalized


def _normalize_date_value(value: Any) -> tuple[int, ...]:
    if isinstance(value, datetime):
        return value.year, value.month, value.day
    if isinstance(value, (int, float)) and 20000 <= float(value) <= 80000:
        date_value = datetime(1899, 12, 30) + timedelta(days=float(value))
        return date_value.year, date_value.month, date_value.day
    text = str(value or "").strip()
    numbers = [int(item) for item in re.findall(r"\d+", text)]
    if len(numbers) >= 6 and numbers[0] >= 1900 and numbers[3] >= 1900:
        return tuple(numbers[:6])
    if len(numbers) == 4 and numbers[0] >= 1900:
        year, month, start_day, end_day = numbers
        return year, month, start_day, year, month, end_day
    if len(numbers) == 5 and numbers[0] >= 1900 and _has_abbreviated_date_range(text):
        year, month, start_day, end_month, end_day = numbers
        return year, month, start_day, year, end_month, end_day
    if len(numbers) >= 3 and numbers[0] >= 1900:
        return tuple(numbers[:3])
    if len(numbers) >= 3 and numbers[2] >= 1900:
        first, second, year = numbers[:3]
        if first > 12:
            return year, second, first
        return year, first, second
    return tuple(numbers)


def _date_values_match(left: tuple[int, ...] | None, right: tuple[int, ...] | None) -> bool:
    if not left or not right:
        return False
    if left == right:
        return True
    shorter, longer = (left, right) if len(left) < len(right) else (right, left)
    if len(shorter) != 3 or len(longer) != 6:
        return False
    # 附件常见"YYYY/M/D to D"式认证区间：表单单日期落在区间内即视为一致
    #（2026-11 新湖街道反馈：表单 2025-12-16 vs 附件 2025/12/11to16 被误判不一致）。
    return tuple(longer[:3]) <= tuple(shorter) <= tuple(longer[3:])


def _has_abbreviated_date_range(value: str) -> bool:
    return bool(
        re.search(r"(?:~|～|至|\bto\b|\d\?+\d)", value, flags=re.IGNORECASE)
        or re.search(r"\d\s*-\s*\d{1,2}[./]\d{1,2}\s*$", value)
    )


def _compare_transfer_formula(form: dict[str, Any], cell_data: Any) -> list[dict[str, Any]]:
    cell_candidates = _cell_candidates(cell_data, {"cell": "F", "field": "TRANSFER_FORMULA"})
    formula_cell = next((item for item in cell_candidates if str(item.get("value") or "").strip()), None)
    if formula_cell is None:
        return []

    form_slope = _number(form.get("DEVICEDELIVERMODEL"))
    form_intercept = _number(form.get("DELIVERFC"))
    parsed = _parse_linear_formula(formula_cell.get("value"))
    base = {
        "field": "TRANSFER_FORMULA",
        "label": "最佳拟合线性的传递公式",
        "configured_cell": "F",
        "candidate_cells": [item["cell"] for item in cell_candidates],
        "cell_candidates": [
            {"cell": item["cell"], "value": item["value"], "number": item["number"]}
            for item in cell_candidates
        ],
        "cell": formula_cell["cell"],
        "form_value": f"斜率={_display_value(form.get('DEVICEDELIVERMODEL'))}, 截距={_display_value(form.get('DELIVERFC'))}",
        "xls_value": formula_cell.get("value"),
        "form_number": None,
        "xls_number": None,
        "comparison_number": None,
        "comparison_transform": "linear_formula",
        "form_precision": max(_decimal_places(form.get("DEVICEDELIVERMODEL")), _decimal_places(form.get("DELIVERFC"))),
    }
    if form_slope is None or form_intercept is None:
        return [{**base, "status": "missing_form_value"}]
    if parsed is None:
        return [{**base, "status": "formula_unparseable"}]
    formula_slope, formula_intercept = parsed
    slope_precision = _decimal_places(form.get("DEVICEDELIVERMODEL"))
    intercept_precision = _decimal_places(form.get("DELIVERFC"))
    if (
        round(formula_slope, slope_precision) == round(form_slope, slope_precision)
        and round(formula_intercept, intercept_precision) == round(form_intercept, intercept_precision)
    ):
        return [{**base, "status": "match", "formula_slope": formula_slope, "formula_intercept": formula_intercept}]
    return [{**base, "status": "mismatch", "formula_slope": formula_slope, "formula_intercept": formula_intercept}]


# 真实工单里同一公式存在多种等价写法：全角括号/加号、"×"乘号、"显示值"等前缀、
# "真实浓度pp"等变量名。先归一化再解析，避免仅格式差异被当成数值不一致。
_FORMULA_VARIABLE_TOKENS = ("真实浓度", "实际浓度", "显示浓度", "测定浓度", "浓度")


def _normalize_formula_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    for token in _FORMULA_VARIABLE_TOKENS:
        text = text.replace(token, "x")
    text = text.replace("×", "*").replace("·", "*").replace("⋅", "*")
    return re.sub(r"\s+", "", text)


def _parse_linear_formula(value: Any) -> tuple[float, float] | None:
    text = _normalize_formula_text(value)
    if not text:
        return None
    match = re.search(r"([-+]?\d+(?:\.\d+)?)\*?[()]*[xX][()]?", text)
    if not match:
        return None
    slope = float(match.group(1))
    tail = text[match.end():]
    intercept_match = re.search(r"([-+])[()]?(\d+(?:\.\d+)?)[)]?", tail)
    if not intercept_match:
        return None
    return slope, float(f"{intercept_match.group(1)}{intercept_match.group(2)}")


def _cell_candidates(cell_data: Any, comparison: dict[str, Any]) -> list[dict[str, Any]]:
    if isinstance(cell_data, list):
        raw_items = cell_data
    elif isinstance(cell_data, dict):
        raw_items = [cell_data]
    else:
        raw_items = [{"cell": comparison["cell"], "value": cell_data}]

    candidates = []
    for item in raw_items:
        if isinstance(item, dict):
            cell = str(item.get("cell") or comparison["cell"])
            value = item.get("value")
        else:
            cell = str(comparison["cell"])
            value = item
        candidates.append({"cell": cell, "value": value, "number": _number(value)})
    return candidates


def _matched_cell(
    form_value: float | None,
    form_precision: int,
    candidates: list[dict[str, Any]],
    field: str,
) -> dict[str, Any] | None:
    if form_value is None:
        return None
    for candidate in candidates:
        for comparison_number, transform in _comparison_numbers(candidate.get("number"), field):
            if round(comparison_number, form_precision) == round(form_value, form_precision):
                matched = dict(candidate)
                matched["comparison_number"] = comparison_number
                matched["comparison_transform"] = transform
                return matched
    return None


def _comparison_numbers(value: float | None, field: str) -> list[tuple[float, str]]:
    if value is None:
        return []
    values = [(value, "")]
    if field == "DENSITY1VALUE":
        values.append((value * 100, "percent_scale"))
    return values


def _decimal_places(value: Any) -> int:
    text = str(value or "").strip()
    match = re.search(r"[-+]?\d+(?:\.(\d+))?", text)
    if not match or match.group(1) is None:
        return 0
    return len(match.group(1))


def _add_issue(
    order: dict[str, Any],
    form: dict[str, Any],
    item: dict[str, Any] | None,
    comparisons: list[dict[str, Any]],
    issues: list[Issue],
) -> None:
    for comparison in comparisons:
        evidence = {
            "working_order_code": order.get("WORKINGORDERCODE") or form.get("WORKINGORDERCODE"),
            "rf_table": RF_TABLE,
            "attachment": item,
            "comparison": comparison,
            "comparisons": [comparison],
        }
        comparison_field = str(comparison.get("field") or comparison.get("cell") or "xls")
        add_issue(
            issues,
            RULE_ID,
            "附件读数一致性",
            "高",
            f"attachment.{RF_TABLE}.{comparison_field}",
            _issue_message([comparison]),
            json.dumps(evidence, ensure_ascii=False, default=str),
        )


def _add_unparseable_formula_review_issue(
    order: dict[str, Any],
    form: dict[str, Any],
    item: dict[str, Any] | None,
    comparisons: list[dict[str, Any]],
    issues: list[Issue],
) -> None:
    """公式文本解析不出斜率/截距时无法数值比对，转人工复核而非判定数值错误。"""
    for comparison in comparisons:
        evidence = {
            "working_order_code": order.get("WORKINGORDERCODE") or form.get("WORKINGORDERCODE"),
            "rf_table": RF_TABLE,
            "attachment": item,
            "comparison": comparison,
            "comparisons": [comparison],
            "needs_manual_review": True,
            "review_reason": "formula_unparseable",
        }
        comparison_field = str(comparison.get("field") or comparison.get("cell") or "xls")
        add_issue(
            issues,
            UNPARSEABLE_FORMULA_REVIEW_RULE_ID,
            "附件证据复核",
            "中",
            f"attachment.{RF_TABLE}.{comparison_field}",
            _unparseable_formula_message([comparison]),
            json.dumps(evidence, ensure_ascii=False, default=str),
        )


def _unparseable_formula_message(comparisons: list[dict[str, Any]]) -> str:
    details = [_comparison_detail(comparison) for comparison in comparisons[:3]]
    details = [detail for detail in details if detail]
    if details:
        return f"O3量值传递公式无法解析，需人工比对：{'；'.join(details)}"
    return "O3量值传递公式无法解析，需人工比对"


def _issue_message(comparisons: list[dict[str, Any]]) -> str:
    details = [_comparison_detail(comparison) for comparison in comparisons[:3]]
    details = [detail for detail in details if detail]
    if details:
        return f"O3量值传递表单与XLS附件不一致：{'；'.join(details)}"
    return "O3量值传递表单与XLS附件不一致"


def _comparison_detail(comparison: dict[str, Any]) -> str:
    status = comparison.get("status")
    if status == "xls_read_error":
        return f"XLS附件读取失败，原因：{_display_value(comparison.get('error'))}"
    if status == "missing_xls_attachment":
        return "未找到O3量值传递XLS附件"

    label = _display_value(comparison.get("label"))
    field = _display_value(comparison.get("field"))
    cell = _display_value(comparison.get("cell") or comparison.get("configured_cell"))
    form_value = _display_value(comparison.get("form_value"))
    xls_value = _display_value(comparison.get("xls_value"))

    if status == "mismatch":
        return f"{label}不一致：表单字段{field}表单值{form_value}，XLS {cell}值{xls_value}"
    if status == "missing_form_value":
        return f"{label}表单字段{field}为空，XLS {cell}值{xls_value}"
    if status == "missing_xls_value":
        return f"{label}XLS {cell}为空，表单字段{field}值{form_value}"
    if status == "formula_unparseable":
        return f"{label}公式无法解析出斜率和截距，表单字段{field}值{form_value}，XLS {cell}值{xls_value}"
    return f"{label}异常：{_display_value(status)}"


def _display_value(value: Any) -> str:
    text = str(value).strip() if value is not None else ""
    return text or "空"


def _first_present(record: dict[str, Any], fields: list[str]) -> Any:
    for field in fields:
        value = record.get(field)
        if value is not None and str(value).strip():
            return value
    return None


def _number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        # 单元格直接给出数值（含科学计数法如 4.28949333422995e-05）时不走文本正则，
        # 否则尾数被截断、指数丢失，把 4.29e-05 误读成 4.29（田心山 CH2611231795440713129）。
        return None if value != value else float(value)
    text = str(value).strip()
    if not text or text in {"/", "-", "无", "NA", "N/A"}:
        return None
    text = text.replace("％", "%")
    try:
        return float(text)
    except ValueError:
        pass
    # 文本形态也要接受指数：附件单元格可能以文本存储 "4.289e-05"/"1.2E-3"。
    match = re.search(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", text)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _is_explicit_not_applicable(value: Any) -> bool:
    return re.sub(r"[^A-Z]+", "", str(value or "").upper()) == "NA"


def _is_blank(value: Any) -> bool:
    return value is None or not str(value).strip()

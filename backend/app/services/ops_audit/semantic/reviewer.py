"""Semantic and visual review helpers for ops audits."""

from __future__ import annotations

import asyncio
import json
import math
import re
import threading
from concurrent.futures import TimeoutError
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from datetime import datetime
from hashlib import sha1
from typing import Any

import structlog

from app.agent.memory.agent_case_library import AgentCaseLibrary
from app.services.llm_service import LLMService, llm_service
from app.services.ops_audit.config import load_semantic_review_profiles, rules_for_review_stage
from app.services.ops_audit.semantic.document_text import extract_pdf_text_excerpts
from app.services.ops_audit.semantic.ocr_adapter import extract_attachment_text
from app.services.ops_audit.semantic.prompts import (
    ATTACHMENT_ISSUE_REVIEW_PROMPT,
    ATTACHMENT_ISSUE_SEMANTIC_JSON_PROMPT,
    ATTACHMENT_QUALITY_JSON_PROMPT,
    ATTACHMENT_REVIEW_PROMPT,
    FILENAME_BATCH_SEMANTIC_JSON_PROMPT,
    NO_DEVICE_BATCH_JSON_PROMPT,
    ORDER_DESCRIPTION_SEMANTIC_JSON_PROMPT,
    ORDER_DESCRIPTION_BATCH_JSON_PROMPT,
    PM_TAPE_USAGE_BATCH_JSON_PROMPT,
    REMARK_BATCH_SEMANTIC_JSON_PROMPT,
    REMARK_REVIEW_PROMPT,
    REMARK_SEMANTIC_JSON_PROMPT,
)
from app.services.ops_audit.issue_linking import issue_link_metadata

logger = structlog.get_logger()


REMARK_REVIEW_RULE_IDS = rules_for_review_stage("semantic_remark")
ATTACHMENT_SEMANTIC_REVIEW_RULE_IDS = rules_for_review_stage("attachment_semantic_review")
# 兼容旧命名：附件图片/视觉识别规则统一走 LLM 语义复核。
ATTACHMENT_REVIEW_RULE_IDS = ATTACHMENT_SEMANTIC_REVIEW_RULE_IDS
SPECIALIZED_REMARK_REVIEW_RULE_IDS = {
    "RF_NO_DEVICE_WITHOUT_REMARK",
    "RF_PM_TAPE_USAGE_INVALID",
    "ATTACHMENT_STATION_MAINTAIN_PHOTO_SEMANTIC_MISSING",
}
GENERIC_REMARK_REVIEW_RULE_IDS = REMARK_REVIEW_RULE_IDS - SPECIALIZED_REMARK_REVIEW_RULE_IDS

SEMANTIC_REVIEW_RULE_IDS = REMARK_REVIEW_RULE_IDS | ATTACHMENT_SEMANTIC_REVIEW_RULE_IDS

SEMANTIC_PROFILES = load_semantic_review_profiles()
_SEMANTIC_CACHE: dict[str, dict[str, Any]] = {}
_SEMANTIC_CACHE_LIMIT = 128
SEMANTIC_LLM_CALL_TIMEOUT_SECONDS = 240
SEMANTIC_BATCH_MAX_ITEMS = 8
SEMANTIC_BATCH_MAX_CHARS = 12000
SEMANTIC_CASE_LIMIT = 6

STATION_MAINTAIN_TYPE_DEFINITIONS = {
    "particle_clock_photo": "颗粒物仪器、监测仪器或仪器显示数据及时间相关现场照片",
    # 站房数采通常运行在数据采集工控机上，现场照片常直接命名为"工控机"；
    # 类型定义必须显式承认该业务俗称，否则文件名语义复核会把工控机照片判成
    # 数采时钟缺失（2026-12-07 吴川振文/吴川梅岭误报复盘）。
    "data_logger_clock_photo": (
        "数据采集仪、数采仪、数据采集工控机（工控机，含数采系统屏幕显示数据及时间）"
        "显示数据及时间或时间一致性相关现场照片"
    ),
    "filter_cleaning_photo": "空调滤网、仪器防尘网、过滤网、滤膜网清洗相关现场照片",
}

STATION_MAINTAIN_TYPE_LABELS = {
    "particle_clock_photo": "颗粒物仪器时钟",
    "data_logger_clock_photo": "数据采集仪时钟",
    "filter_cleaning_photo": "过滤网/防尘网清洗",
}


def _station_maintain_type_label(attachment_type: str) -> str:
    label = STATION_MAINTAIN_TYPE_LABELS.get(attachment_type)
    return f"{label}（{attachment_type}）" if label else attachment_type


_PARTICLE_FILENAME_TOKENS = ("颗粒物", "pm10", "pm2.5", "pm1")
_PARTICLE_FILENAME_CONTEXT_TOKENS = (
    "时钟",
    "时间",
    "显示",
    "参数",
    "平台",
    "检查",
    "流量",
    "气密性",
    "加热",
    "测漏",
    "压头",
    "采样",
    "状态",
)


def _particle_clock_filename_matches(filenames: list[str]) -> list[str]:
    """按类型定义匹配颗粒物仪器照片（含显示数据/仪器检查类文件名）。"""

    return [
        name
        for name in filenames
        if any(token in str(name).lower() for token in _PARTICLE_FILENAME_TOKENS)
        and any(token in str(name) for token in _PARTICLE_FILENAME_CONTEXT_TOKENS)
    ]


_DATA_LOGGER_FILENAME_TOKENS = (
    "数采",
    "数据采集",
    "时间一致性",
    "时钟一致性",
    "数据和时间一致",
    # 站房数采系统运行在数据采集工控机上，现场照片常直接命名为"工控机"。
    # 文件名复核只按名称判断、不推断图片内容，缺此别名仍会把工控机照片
    # 误判成数采时钟缺失（2026-12-07 吴川振文/吴川梅岭）。
    "工控机",
)


def _data_logger_clock_filename_matches(filenames: list[str]) -> list[str]:
    """按类型定义匹配数采时钟照片（含"时间一致性"类文件名）。

    "颗粒物时间一致性检查"同时含颗粒物与时间一致性，模型只归到颗粒物时钟，
    会把 data_logger_clock_photo 误判缺失（2026-11-18 博罗罗阳）。
    """

    return [
        name
        for name in filenames
        if any(token in str(name) for token in _DATA_LOGGER_FILENAME_TOKENS)
    ]


def review_remark_semantic(remark: str, context: dict | None = None) -> dict[str, Any]:
    """Judge whether a remark is relevant to the current review point and evidence-consistent."""

    remark_text = str(remark or "").strip()
    if not remark_text:
        return {
            "judgment_type": "missing",
            "is_complete": False,
            "has_cause": False,
            "has_action": False,
            "has_result": False,
            "problem_description": "未填写与当前审核点相关的说明。",
            "confidence": 0.0,
        }

    semantic_context = _context_with_agent_case_guidance(context)
    cache_key = _cache_key("remark", remark_text, semantic_context)
    if cache_key in _SEMANTIC_CACHE:
        return dict(_SEMANTIC_CACHE[cache_key])

    llm_result = _call_semantic_llm_json(
        REMARK_SEMANTIC_JSON_PROMPT,
        remark_text,
        context=semantic_context,
    )
    if llm_result:
        parsed = _normalize_remark_result(llm_result, remark_text)
        _cache_store(cache_key, parsed)
        return parsed

    unreviewed = {
        "judgment_type": "unreviewed",
        "is_complete": False,
        "has_cause": False,
        "has_action": False,
        "has_result": False,
        "problem_description": "语义复核模型不可用，未完成备注语义复核。",
        "confidence": 0.0,
        "remark": remark_text,
    }
    _cache_store(cache_key, unreviewed)
    return unreviewed


def review_order_description_semantic(
    order: dict[str, Any],
    rf_forms: list[tuple[str, dict[str, Any]]],
    details: list[dict[str, Any]],
    context: dict | None = None,
) -> dict[str, Any]:
    """Judge whether generic order title/content is sufficient for the work context."""

    title = str(order.get("ORDERTITLE") or order.get("title") or "").strip()
    content = str(order.get("ORDERCONTENT") or order.get("content") or "").strip()
    payload = {
        "title": title,
        "content": content,
        "order_type": order.get("DDWORKINGORDERTYPE") or order.get("order_type"),
        "maintenance_type": order.get("MAINTENANCETYPE") or order.get("maintenance_type"),
        "rf_tables": [table for table, _form in rf_forms[:20]],
        "workflow_steps": [
            _first_present(detail, ["STEPNAME", "step_name", "NODENAME", "node_name"])
            for detail in details[:20]
        ],
    }
    semantic_context = _context_with_agent_case_guidance(context)
    cache_key = _cache_key(
        "order_description",
        json.dumps(payload, ensure_ascii=False, default=str),
        semantic_context,
    )
    if cache_key in _SEMANTIC_CACHE:
        return dict(_SEMANTIC_CACHE[cache_key])

    llm_result = _call_semantic_llm_json(
        ORDER_DESCRIPTION_SEMANTIC_JSON_PROMPT,
        json.dumps(payload, ensure_ascii=False, default=str),
        context=semantic_context,
    )
    if llm_result:
        parsed = _normalize_order_description_result(llm_result)
        _cache_store(cache_key, parsed)
        return parsed

    return {
        "is_sufficient": False,
        "has_task_object": False,
        "has_task_type": False,
        "reason": "未完成工单描述语义复核。",
        "problem_description": "未完成工单主表标题和内容的语义复核。",
        "confidence": 0.0,
    }


def review_attachment_quality(attachment_path: str, attachment_type: str) -> dict[str, Any]:
    """Check attachment completeness using OCR text and semantic review."""

    attachment_type = str(attachment_type or "report").strip().lower() or "report"
    ocr_type = _ocr_provider_for_attachment_type(attachment_type)
    ocr_result = extract_attachment_text(attachment_path, provider=ocr_type)
    if ocr_result.get("status") != "success":
        return {
            "is_complete": False,
            "issues": [ocr_result.get("error") or "OCR识别失败"],
            "problem_description": "附件 OCR 识别失败，无法判断附件内容完整性。",
            "confidence": 0.0,
            "ocr_result": ocr_result,
        }

    text = str(ocr_result.get("text") or "").strip()
    if not text:
        return {
            "is_complete": False,
            "issues": ["OCR未识别到有效文本"],
            "problem_description": "附件 OCR 未识别到有效文本，无法判断附件是否完整。",
            "confidence": 0.1,
            "ocr_result": ocr_result,
        }

    context = {
        "attachment_type": attachment_type,
        "source": attachment_path,
        "ocr_text": text[:6000],
    }
    llm_result = _call_semantic_llm_json(
        ATTACHMENT_QUALITY_JSON_PROMPT,
        text,
        context=context,
    )
    if llm_result:
        parsed = _normalize_attachment_quality_result(llm_result, attachment_type, text)
        parsed["ocr_result"] = ocr_result
        return parsed

    unreviewed = {
        "is_complete": False,
        "issues": [],
        "problem_description": "附件语义复核模型不可用，未完成附件完整性复核。",
        "confidence": 0.0,
        "unreviewed": True,
        "ocr_result": ocr_result,
    }
    return unreviewed


def check_photo_watermark(photo_path: str) -> dict[str, Any]:
    """Check whether photo watermark text includes a date."""

    ocr_result = extract_attachment_text(photo_path, provider="general")
    if ocr_result.get("status") != "success":
        return {
            "has_watermark": False,
            "has_date": False,
            "date_text": "",
            "problem_description": "照片水印 OCR 识别失败，无法判断是否包含日期。",
            "confidence": 0.0,
            "ocr_result": ocr_result,
        }

    text = str(ocr_result.get("text") or "")
    date_text = _first_date_text(text)
    has_watermark = bool(
        date_text or _contains_any(text, SEMANTIC_PROFILES["attachment_keywords"]["watermark"])
    )
    has_date = bool(date_text)
    confidence = 0.8 if has_date else 0.55 if has_watermark else 0.3
    return {
        "has_watermark": has_watermark,
        "has_date": has_date,
        "date_text": date_text,
        "problem_description": "" if has_date else "照片 OCR 文本未识别到明确日期水印。",
        "confidence": confidence,
        "ocr_result": ocr_result,
    }


def check_attachment_value_consistency(attachment_path: str, form_value: str) -> dict[str, Any]:
    """Check whether the attachment value is consistent with the form value."""

    ocr_result = extract_attachment_text(attachment_path, provider="general")
    if ocr_result.get("status") != "success":
        return {
            "is_consistent": False,
            "attachment_value": "",
            "form_value": str(form_value or ""),
            "difference": None,
            "problem_description": "附件读数 OCR 识别失败，无法与表单值比对。",
            "confidence": 0.0,
            "ocr_result": ocr_result,
        }

    attachment_text = str(ocr_result.get("text") or "")
    attachment_value = _extract_numeric_text(attachment_text)
    form_numeric = _parse_numeric(form_value)
    if attachment_value is None or form_numeric is None:
        return {
            "is_consistent": False,
            "attachment_value": attachment_value if attachment_value is not None else "",
            "form_value": str(form_value or ""),
            "difference": None,
            "problem_description": "附件读数或表单值无法解析为数值，无法完成一致性比对。",
            "confidence": 0.4,
            "ocr_result": ocr_result,
        }

    difference = abs(attachment_value - form_numeric)
    tolerance = float(SEMANTIC_PROFILES.get("value_tolerance", 0.05))
    scale = max(abs(form_numeric), 1.0)
    is_consistent = difference <= max(tolerance, scale * tolerance)
    return {
        "is_consistent": is_consistent,
        "attachment_value": _format_number(attachment_value),
        "form_value": _format_number(form_numeric),
        "difference": round(difference, 6),
        "problem_description": "" if is_consistent else "附件读数与表单填写值不一致。",
        "confidence": 0.85 if is_consistent else 0.75,
        "ocr_result": ocr_result,
    }


def build_semantic_review_tasks(audit: dict[str, Any]) -> dict[str, Any]:
    """Build remark-closure and attachment-image semantic review tasks."""

    tasks = []
    for record in audit.get("records", []):
        matched_issues = [
            issue
            for issue in record.get("scoring_issues", [])
            if issue.get("rule_id") in SEMANTIC_REVIEW_RULE_IDS
        ]
        if not matched_issues:
            continue

        attachment_issues = [
            issue
            for issue in matched_issues
            if issue.get("rule_id") in ATTACHMENT_SEMANTIC_REVIEW_RULE_IDS
        ]
        remark_issues = [
            issue
            for issue in matched_issues
            if issue.get("rule_id") not in ATTACHMENT_SEMANTIC_REVIEW_RULE_IDS
        ]

        if remark_issues:
            tasks.append(
                {
                    "working_order_code": record["working_order_code"],
                    "station_id": record["station_id"],
                    "order_type": record["order_type"],
                    "maintenance_type": record["maintenance_type"],
                    "finish_time": record["finish_time"],
                    "review_kind": "remark_semantics",
                    "semantic_focus": sorted(
                        {issue["rule_id"] for issue in remark_issues}
                    ),
                    "review_issues": remark_issues,
                    "evidence_summary": _build_evidence_summary(record, remark_issues),
                    "confidence_hint": _confidence_hint(record, remark_issues),
                    "model_judgment": "needs_review",
                    "prompt": REMARK_REVIEW_PROMPT,
                    "attachment_review_rules": record.get("attachment_review_rules", []),
                }
            )

        # 附件图片/视觉识别规则按"工单+规则+附件"拆成独立复核项：
        # 同一工单可能有多个图片识别问题，逐项结论才能分别确认/撤销/转人工。
        for index, issue in enumerate(attachment_issues):
            code = record["working_order_code"]
            tasks.append(
                {
                    "working_order_code": code,
                    "station_id": record["station_id"],
                    "order_type": record["order_type"],
                    "maintenance_type": record["maintenance_type"],
                    "finish_time": record["finish_time"],
                    "review_kind": "attachment_issue_semantic",
                    "semantic_focus": [str(issue.get("rule_id"))],
                    "review_issues": [issue],
                    "evidence_summary": _build_evidence_summary(record, [issue]),
                    "confidence_hint": _confidence_hint(record, [issue]),
                    "model_judgment": "needs_review",
                    "prompt": ATTACHMENT_ISSUE_REVIEW_PROMPT,
                    "attachment_review_rules": record.get("attachment_review_rules", []),
                    "review_item_id": _attachment_review_item_id(code, issue, index),
                    "source_issue": issue,
                }
            )

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "purpose": "remark_closure_semantic_review_queue",
        "task_count": len(tasks),
        "tasks": tasks,
    }


def _attachment_review_item_id(
    working_order_code: str, issue: dict[str, Any], index: int
) -> str:
    """Stable per-issue identity for attachment image recognition reviews."""

    evidence = _issue_evidence(issue)
    return "::".join(
        [
            str(working_order_code or ""),
            str(issue.get("rule_id") or ""),
            str(issue.get("field") or ""),
            str(evidence.get("filename") or evidence.get("source") or ""),
            str(index),
        ]
    )


def build_semantic_review_results(
    audit: dict[str, Any],
    dataset: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build completed remark-closure semantic review results for the current audit batch."""

    dataset = dataset or {}
    tasks_bundle = build_semantic_review_tasks(audit)
    audit_records = {
        record.get("working_order_code"): record for record in audit.get("records", [])
    }
    dataset_orders = {
        order.get("WORKINGORDERCODE"): order
        for order in dataset.get("orders", [])
        if order.get("WORKINGORDERCODE")
    }
    details_by_code = _group_details_by_order_code(dataset.get("details", []))
    rf_forms_by_code = _group_rf_forms_by_order_code(dataset.get("rf_forms", {}))

    results = []
    tasks = list(tasks_bundle.get("tasks", []))
    batch_results = _review_batch_semantic_tasks(
        tasks,
        audit_records,
        dataset_orders,
        details_by_code,
        rf_forms_by_code,
    )
    handled_codes = {
        str(result.get("working_order_code"))
        for result in batch_results.values()
        if result.get("working_order_code")
    }
    handled_keys = set(batch_results)
    results.extend(batch_results.values())

    for task in tasks:
        code = task.get("working_order_code")
        review_item_id = str(task.get("review_item_id") or "")
        if review_item_id:
            if review_item_id in handled_keys:
                continue
        elif code in handled_codes:
            continue
        # 未被批次覆盖的任务按边界约束降级为待人工确认，不做关键词兜底判定。
        unhandled = _fallback_semantic_results(
            [task], audit_records, dataset_orders, "unhandled_batch", None
        )
        results.extend(unhandled.values())

    summary = _summarize_semantic_review_results(results)
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "purpose": "remark_closure_semantic_review_results",
        "result_count": len(results),
        "summary": summary,
        "results": results,
    }


def _review_batch_semantic_tasks(
    tasks: list[dict[str, Any]],
    audit_records: dict[str, dict[str, Any]],
    dataset_orders: dict[str, dict[str, Any]],
    details_by_code: dict[str, list[dict[str, Any]]],
    rf_forms_by_code: dict[str, list[tuple[str, dict[str, Any]]]],
) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    attachment_issue_tasks = [
        task
        for task in tasks
        if task.get("review_kind") == "attachment_issue_semantic"
    ]
    remaining_tasks = [
        task
        for task in tasks
        if task.get("review_kind") != "attachment_issue_semantic"
    ]
    order_description_tasks = [
        task
        for task in remaining_tasks
        if _is_order_description_review(task.get("semantic_focus", []))
    ]
    no_device_tasks = [
        task
        for task in remaining_tasks
        if "RF_NO_DEVICE_WITHOUT_REMARK" in set(task.get("semantic_focus", []))
    ]
    pm_tape_tasks = [
        task
        for task in remaining_tasks
        if "RF_PM_TAPE_USAGE_INVALID" in set(task.get("semantic_focus", []))
    ]
    filename_attachment_tasks = [
        task
        for task in remaining_tasks
        if "ATTACHMENT_STATION_MAINTAIN_PHOTO_SEMANTIC_MISSING"
        in set(task.get("semantic_focus", []))
    ]
    remark_tasks = _expand_generic_remark_tasks(remaining_tasks)

    batch_calls = [
        (
            attachment_issue_tasks,
            _review_attachment_issue_tasks_batch,
            (
                attachment_issue_tasks,
                audit_records,
                dataset_orders,
                details_by_code,
                rf_forms_by_code,
            ),
        ),
        (
            order_description_tasks,
            _review_order_description_tasks_batch,
            (
                order_description_tasks,
                audit_records,
                dataset_orders,
                details_by_code,
                rf_forms_by_code,
            ),
        ),
        (
            no_device_tasks,
            _review_no_device_tasks_batch,
            (no_device_tasks, audit_records, dataset_orders, details_by_code, rf_forms_by_code),
        ),
        (
            pm_tape_tasks,
            _review_pm_tape_usage_tasks_batch,
            (pm_tape_tasks, audit_records, dataset_orders, details_by_code, rf_forms_by_code),
        ),
        (
            filename_attachment_tasks,
            _review_filename_attachment_tasks_batch,
            (
                filename_attachment_tasks,
                audit_records,
                dataset_orders,
                details_by_code,
                rf_forms_by_code,
            ),
        ),
        (
            remark_tasks,
            _review_remark_tasks_batch,
            (remark_tasks, audit_records, dataset_orders, details_by_code, rf_forms_by_code),
        ),
    ]
    active_calls = []
    for task_group, fn, args in batch_calls:
        for offset in range(0, len(task_group), SEMANTIC_BATCH_MAX_ITEMS):
            chunk = task_group[offset : offset + SEMANTIC_BATCH_MAX_ITEMS]
            active_calls.append((chunk, fn, (chunk, *args[1:])))
    if len(active_calls) <= 1:
        for task_group, fn, args in active_calls:
            try:
                results.update(fn(*args))
            except Exception as exc:
                status = "timeout" if isinstance(exc, TimeoutError) else "failed"
                results.update(
                    _fallback_semantic_results(
                        task_group, audit_records, dataset_orders, status, exc
                    )
                )
        return results

    executor = ThreadPoolExecutor(
        max_workers=min(4, len(active_calls)), thread_name_prefix="ops-semantic-batch"
    )
    future_to_call = {
        executor.submit(copy_context().run, fn, *args): (task_group, fn.__name__)
        for task_group, fn, args in active_calls
    }
    try:
        # Each model call owns its timeout; queued batches must not expire while waiting.
        for completed in as_completed(future_to_call):
            task_group, _name = future_to_call[completed]
            try:
                results.update(completed.result())
            except Exception as exc:
                status = "timeout" if isinstance(exc, TimeoutError) else "failed"
                results.update(
                    _fallback_semantic_results(
                        task_group, audit_records, dataset_orders, status, exc
                    )
                )
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    return results


def _fallback_semantic_results(
    tasks: list[dict[str, Any]],
    audit_records: dict[str, dict[str, Any]],
    dataset_orders: dict[str, dict[str, Any]],
    status: str,
    exc: BaseException | None,
) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    reason = (
        "语义复核批次超时，已降级为待人工确认。"
        if status == "timeout"
        else "语义复核批次失败，已降级为待人工确认。"
    )
    if status == "incomplete_response":
        reason = "模型未返回当前条目的有效独立结论，需重新复核，不能据此认定备注无效。"
    if exc:
        reason = f"{reason} {type(exc).__name__}: {str(exc)[:200]}"
    for task in tasks:
        code = str(task.get("working_order_code") or "")
        result_key = str(task.get("review_item_id") or code)
        result = _build_semantic_task_result(
            task,
            audit_records.get(code, {}),
            dataset_orders.get(code, {}),
            "needs_followup",
            reason,
            0.0,
            {
                "is_complete": False,
                "has_cause": False,
                "has_action": False,
                "has_result": False,
                "problem_description": reason,
                "confidence": 0.0,
                "remark": "",
            },
            [],
            "",
        )
        result["review_status"] = status
        result["review_item_id"] = result_key
        results[result_key] = result
    return results


def _review_order_description_tasks_batch(
    tasks: list[dict[str, Any]],
    audit_records: dict[str, dict[str, Any]],
    dataset_orders: dict[str, dict[str, Any]],
    details_by_code: dict[str, list[dict[str, Any]]],
    rf_forms_by_code: dict[str, list[tuple[str, dict[str, Any]]]],
) -> dict[str, dict[str, Any]]:
    if not tasks:
        return {}
    items = []
    for task in tasks:
        code = task.get("working_order_code")
        order = dataset_orders.get(code, {})
        rf_forms = rf_forms_by_code.get(code, [])
        details = details_by_code.get(code, [])
        items.append(
            {
                "working_order_code": code,
                "title": order.get("ORDERTITLE") or order.get("title"),
                "content": order.get("ORDERCONTENT") or order.get("content"),
                "order_type": order.get("DDWORKINGORDERTYPE") or task.get("order_type"),
                "maintenance_type": order.get("MAINTENANCETYPE") or task.get("maintenance_type"),
                "rf_tables": [table for table, _form in rf_forms[:20]],
                "workflow_steps": [
                    _first_present(
                        detail, ["PROCESSSTEP", "STEPNAME", "step_name", "NODENAME", "node_name"]
                    )
                    for detail in details[:20]
                ],
            }
        )
    raw = _call_semantic_llm_json(
        ORDER_DESCRIPTION_BATCH_JSON_PROMPT,
        json.dumps({"items": items}, ensure_ascii=False, default=str),
        context={"review_kind": "order_description_batch", "rule_ids": []},
    )
    parsed_by_code = _batch_results_by_key(raw, "working_order_code")
    results: dict[str, dict[str, Any]] = {}
    for task in tasks:
        code = task.get("working_order_code")
        parsed = _normalize_order_description_result(parsed_by_code.get(str(code), {}))
        remark_review = _remark_review_from_order_description(parsed)
        judgment, conclusion, confidence = _judge_semantic_result(
            "remark_semantics", remark_review, [], task
        )
        results[str(code)] = _build_semantic_task_result(
            task,
            audit_records.get(code, {}),
            dataset_orders.get(code, {}),
            judgment,
            conclusion,
            confidence,
            remark_review,
            [],
            _compose_review_text(
                dataset_orders.get(code, {}),
                details_by_code.get(code, []),
                rf_forms_by_code.get(code, []),
            ),
            order_description_review=parsed,
        )
    return results


def _review_no_device_tasks_batch(
    tasks: list[dict[str, Any]],
    audit_records: dict[str, dict[str, Any]],
    dataset_orders: dict[str, dict[str, Any]],
    details_by_code: dict[str, list[dict[str, Any]]],
    rf_forms_by_code: dict[str, list[tuple[str, dict[str, Any]]]],
) -> dict[str, dict[str, Any]]:
    candidates = []
    task_by_item: dict[str, dict[str, Any]] = {}
    for task in tasks:
        for issue in task.get("evidence_summary", {}).get("sample_issues", []):
            if issue.get("rule_id") != "RF_NO_DEVICE_WITHOUT_REMARK":
                continue
            for index, violation in enumerate(_issue_violations(issue)):
                item_id = f"{task.get('working_order_code')}::{index}"
                candidates.append(
                    {
                        "item_id": item_id,
                        "working_order_code": task.get("working_order_code"),
                        **violation,
                    }
                )
                task_by_item[item_id] = task
    if not candidates:
        return {}
    raw = _call_semantic_llm_json(
        NO_DEVICE_BATCH_JSON_PROMPT,
        json.dumps({"items": candidates}, ensure_ascii=False, default=str),
        context={
            "review_kind": "no_device_explanation_batch",
            "rule_id": "RF_NO_DEVICE_WITHOUT_REMARK",
        },
    )
    parsed_by_item = _batch_results_by_key(raw, "item_id")
    insufficient_by_code: dict[str, list[dict[str, Any]]] = {}
    reviewed_by_code: dict[str, list[dict[str, Any]]] = {}
    for candidate in candidates:
        item_id = str(candidate["item_id"])
        parsed = parsed_by_item.get(item_id, {})
        if _is_plain_no_device_situation(
            candidate.get("situation_value"),
            candidate.get("model_value"),
        ):
            model_text = str(candidate.get("model_value") or "").strip() or "空"
            situation_text = str(candidate.get("situation_value") or "").strip() or "空"
            parsed = {
                **parsed,
                "is_explained": True,
                "reason": f"型号“{model_text}”、运行情况“{situation_text}”按当前口径视为无对应设备。",
                "problem_description": "",
                "confidence": max(_bounded_confidence(parsed.get("confidence"), default=0.0), 0.95),
            }
        confidence = _bounded_confidence(parsed.get("confidence"), default=0.0)
        reviewed = {**candidate, **parsed, "confidence": confidence}
        code = str(candidate.get("working_order_code") or "")
        reviewed_by_code.setdefault(code, []).append(reviewed)
        if confidence >= 0.7 and not bool(parsed.get("is_explained")):
            insufficient_by_code.setdefault(code, []).append(reviewed)

    results: dict[str, dict[str, Any]] = {}
    for code, task in {str(task.get("working_order_code")): task for task in tasks}.items():
        confirmed = insufficient_by_code.get(code, [])
        if confirmed:
            judgment = "confirmed_issue"
            problem_description = _compose_no_device_problem_description(confirmed)
            conclusion = problem_description
            confidence = max(item.get("confidence", 0.0) for item in confirmed)
            remark_review = {
                "is_complete": False,
                "has_cause": False,
                "has_action": False,
                "has_result": False,
                "problem_description": problem_description,
                "confidence": confidence,
                "remark": json.dumps(confirmed, ensure_ascii=False, default=str),
            }
        else:
            judgment = "cleared"
            conclusion = "运行情况已能合理解释型号字段缺失或占位原因。"
            confidence = max(
                [item.get("confidence", 0.0) for item in reviewed_by_code.get(code, [])] or [0.7]
            )
            remark_review = {
                "is_complete": True,
                "has_cause": True,
                "has_action": True,
                "has_result": True,
                "problem_description": "",
                "confidence": confidence,
                "remark": json.dumps(
                    reviewed_by_code.get(code, []), ensure_ascii=False, default=str
                ),
            }
        result = _build_semantic_task_result(
            task,
            audit_records.get(code, {}),
            dataset_orders.get(code, {}),
            judgment,
            conclusion,
            confidence,
            remark_review,
            [],
            json.dumps(reviewed_by_code.get(code, []), ensure_ascii=False, default=str),
        )
        _attach_no_device_rf_context(result, confirmed or reviewed_by_code.get(code, []))
        results[code] = result
        _limit_supported_rule_ids(results[code], "RF_NO_DEVICE_WITHOUT_REMARK")
    return results


def _is_plain_no_device_situation(value: Any, model_value: Any = None) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    normalized = text.replace(" ", "")
    if normalized in {
        "无",
        "无设备",
        "无此设备",
        "无该设备",
        "无对应设备",
        # 能见度设备运行情况字段的口语化写法，语义等同"无能见度设备"。
        "无能见度",
        "无能见度设备",
        "无能见度仪",
        "无能见度仪器",
        "未配置",
        "未安装",
        "不适用",
    }:
        return True
    # 型号字段已明确填"无"时，运行情况"暂无"是现场常用的"无此设备"简写。
    # 2026-11-30 核实：湛江蓝盾海大/东山/东南/石头村四站 base_device 均无
    # 气象、能见度、城市摄像设备，2026-09 起稳定填"无/暂无"；同批次同文案
    # 曾 3 判成立、1 判通过，属模型口径不稳定，按无对应设备处理。
    if normalized == "暂无":
        model = str(model_value or "").strip().replace(" ", "")
        return model in {
            "无",
            "无设备",
            "无此设备",
            "无该设备",
            "无对应设备",
            "未配置",
            "未安装",
            "不适用",
        }
    return False


def _attach_no_device_rf_context(result: dict[str, Any], items: list[dict[str, Any]]) -> None:
    if not items:
        return
    item = items[0]
    model_field = str(item.get("model_field") or "").strip()
    result["rf_table"] = "RF_W_OTHERDEVICECHECK"
    if model_field:
        result["rf_field"] = model_field
        result["field"] = f"rf.RF_W_OTHERDEVICECHECK.{model_field}"
        result["rf_record_key"] = "::".join(
            part
            for part in (
                str(result.get("working_order_code") or "").strip(),
                "RF_W_OTHERDEVICECHECK",
                model_field,
            )
            if part
        )
    label = str(item.get("label") or "").strip()
    if label:
        result["field_label"] = label


def _review_remark_tasks_batch(
    tasks: list[dict[str, Any]],
    audit_records: dict[str, dict[str, Any]],
    dataset_orders: dict[str, dict[str, Any]],
    details_by_code: dict[str, list[dict[str, Any]]],
    rf_forms_by_code: dict[str, list[tuple[str, dict[str, Any]]]],
    *,
    prompt_override: str | None = None,
    llm_json=None,
) -> dict[str, dict[str, Any]]:
    if not tasks:
        return {}
    items = []
    text_by_code = {}
    remark_text_by_item = {}
    results: dict[str, dict[str, Any]] = {}
    for task in tasks:
        code = str(task.get("working_order_code") or "")
        review_item_id = str(task.get("review_item_id") or code)
        issue_payload = _generic_remark_issue_payload(task)
        remark_text_by_item[review_item_id] = _remark_candidates_text(
            issue_payload.get("remark_candidates")
        )
        relevant_forms = _rf_forms_for_issue(
            rf_forms_by_code.get(code, []), issue_payload.get("rf_table")
        )
        text = _compose_review_text(
            dataset_orders.get(code, {}), details_by_code.get(code, []), relevant_forms
        )
        text_by_code[review_item_id] = text
        deterministic = _deterministic_remark_semantic_result(
            task,
            audit_records.get(code, {}),
            dataset_orders.get(code, {}),
            text,
        )
        if deterministic is not None:
            results[review_item_id] = deterministic
            continue
        items.append(
            {
                "review_item_id": review_item_id,
                "working_order_code": code,
                "semantic_focus": task.get("semantic_focus", []),
                "issue": issue_payload,
                "order_type": task.get("order_type"),
                "maintenance_type": task.get("maintenance_type"),
            }
        )
    if not items:
        return results
    call = _call_semantic_llm_json if llm_json is None else llm_json
    raw = call(
        REMARK_BATCH_SEMANTIC_JSON_PROMPT if prompt_override is None else prompt_override,
        json.dumps({"items": items}, ensure_ascii=False, default=str),
        context={"review_kind": "remark_semantics_batch"},
    )
    parsed_by_item = _batch_results_by_key(raw, "review_item_id")
    parsed_by_code = _batch_results_by_key(raw, "working_order_code")
    code_counts = {}
    for item in items:
        code = item["working_order_code"]
        code_counts[code] = code_counts.get(code, 0) + 1
    for task in tasks:
        code = str(task.get("working_order_code") or "")
        review_item_id = str(task.get("review_item_id") or code)
        if review_item_id in results:
            continue
        raw_result = parsed_by_item.get(review_item_id)
        if not raw_result and code_counts.get(code) == 1:
            legacy_result = parsed_by_code.get(code, {})
            if not legacy_result.get("review_item_id"):
                raw_result = legacy_result
        if (
            not raw_result
            or raw_result.get("working_order_code", code) != code
            or not (
                raw_result.get("judgment_type") in REMARK_JUDGMENT_TYPES
                or isinstance(raw_result.get("is_complete"), bool)
            )
        ):
            results.update(
                _fallback_semantic_results(
                    [task],
                    audit_records,
                    dataset_orders,
                    "incomplete_response",
                    None,
                )
            )
            continue
        parsed = _normalize_remark_result(raw_result, remark_text_by_item.get(review_item_id, ""))
        judgment, conclusion, confidence = _judge_semantic_result(
            "remark_semantics", parsed, [], task
        )
        results[review_item_id] = _build_semantic_task_result(
            task,
            audit_records.get(code, {}),
            dataset_orders.get(code, {}),
            judgment,
            conclusion,
            confidence,
            parsed,
            [],
            text_by_code.get(review_item_id, ""),
        )
        assessment = str(raw_result.get("abnormal_fact_assessment") or "unchanged")
        if assessment == "not_applicable" and not _has_supported_non_applicability(task):
            assessment = "needs_verification"
        if judgment == "cleared" and assessment in {"not_applicable", "needs_verification"}:
            results[review_item_id]["abnormal_fact_assessment"] = assessment
            results[review_item_id]["abnormal_fact_reason"] = str(
                raw_result.get("abnormal_fact_reason")
                or "备注提出当前检查项范围或适用性存在差异，需核验依据。"
            )
    return results


def _remark_candidates_text(value: Any) -> str:
    if not isinstance(value, dict):
        return str(value or "").strip()
    lines = []
    for _field, raw_value in value.items():
        text = str(raw_value or "").strip()
        if text:
            lines.append(text)
    return "\n".join(lines)


def _deterministic_remark_semantic_result(
    task: dict[str, Any],
    audit_record: dict[str, Any],
    order: dict[str, Any],
    evidence_text: str,
) -> dict[str, Any] | None:
    explanation = _field_level_range_explanation_for_abnormal_value(task)
    non_applicability_reason = _supported_nonapplicability_reason(task)
    operational_normal_note = _supported_operational_normal_note(task)
    if non_applicability_reason:
        explanation = non_applicability_reason
    elif operational_normal_note:
        explanation = operational_normal_note
    if not explanation:
        return None
    remark_review = {
        "judgment_type": "valid",
        "is_complete": True,
        "has_cause": True,
        "has_action": True,
        "has_result": True,
        "problem_description": "",
        "confidence": 0.9,
        "remark": explanation,
    }
    result = _build_semantic_task_result(
        task,
        audit_record,
        order,
        "cleared",
        "字段级备注已说明表单范围、单位或厂家参数配置与现场设备不一致，可解释该异常值候选。",
        0.92,
        remark_review,
        [],
        evidence_text or explanation,
    )
    range_override_reason = _supported_range_override_reason(task, explanation)
    if non_applicability_reason or operational_normal_note or range_override_reason:
        result["abnormal_fact_assessment"] = "not_applicable"
        result["abnormal_fact_reason"] = (
            range_override_reason or non_applicability_reason or operational_normal_note
        )
    else:
        result["abnormal_fact_assessment"] = "needs_verification"
        result["abnormal_fact_reason"] = explanation
    return result


def _field_level_range_explanation_for_abnormal_value(task: dict[str, Any]) -> str:
    if "RF_ABNORMAL_VALUE_NO_REMARK" not in set(task.get("semantic_focus", [])):
        return ""
    for issue in _focus_issues(task, "RF_ABNORMAL_VALUE_NO_REMARK"):
        evidence = _issue_evidence(issue)
        if str(evidence.get("reason_rule_id") or "") != "RF_RANGE_OUT_OF_SPEC":
            continue
        candidates = evidence.get("remark_candidates")
        if not isinstance(candidates, dict):
            continue
        for field, value in candidates.items():
            field_name = str(field or "").strip()
            text = str(value or "").strip()
            if not _is_specific_field_note(field_name) or not _has_range_mismatch_explanation(text):
                continue
            return f"{field_name}:{text}"
    return ""


def _has_supported_non_applicability(task: dict[str, Any]) -> bool:
    """Require both device identity and an explicit field-inapplicability statement."""

    return bool(_supported_nonapplicability_reason(task))


def _supported_nonapplicability_reason(task: dict[str, Any]) -> str:
    """Return an auditable reason when the identified device lacks the checked item."""

    for issue in _focus_issues(task, "RF_ABNORMAL_VALUE_NO_REMARK"):
        evidence = _issue_evidence(issue)
        fact_evidence = _linked_abnormal_fact_evidence(task, evidence)
        identity = next(
            (
                fact_evidence.get(key) or evidence.get(key)
                for key in (
                    "device_model",
                    "DEVICEMODEL",
                    "device_type",
                    "instrument_type",
                    "brand",
                )
                if str(fact_evidence.get(key) or evidence.get(key) or "").strip()
            ),
            None,
        )
        candidates = evidence.get("remark_candidates") or evidence.get("handling_record_candidates")
        explanation = _remark_candidates_text(candidates)
        if identity and _contains_any(
            explanation,
            [
                "无该功能",
                "无此功能",
                "没有该功能",
                "无该显示",
                "没有该显示",
                "无采样管",
                "无纸带",
                "非该类仪器",
                "字段不适用",
                "项目不适用",
            ],
        ):
            return (
                f"已识别设备{identity}，且字段说明明确该设备{explanation}，当前通用检查项不适用。"
            )
    return ""


def _supported_range_override_reason(task: dict[str, Any], explanation: str) -> str:
    """Accept a filed manufacturer range when the recorded value is inside it."""

    source = _first_focus_issue(task, "RF_ABNORMAL_VALUE_NO_REMARK")
    source_evidence = _issue_evidence(source)
    if str(source_evidence.get("reason_rule_id") or "") != "RF_RANGE_OUT_OF_SPEC":
        return ""
    fact_evidence = _linked_abnormal_fact_evidence(task, source_evidence)
    observed = fact_evidence.get("observed_value")
    observed = observed if isinstance(observed, dict) else {}
    value = _float_or_none(observed.get("normalized_value"))
    observed_unit = str(observed.get("normalized_unit") or "")
    if value is None:
        outliers = fact_evidence.get("out_of_spec_values") or []
        first = outliers[0] if outliers and isinstance(outliers[0], dict) else {}
        value = _float_or_none(first.get("value"))
        observed_unit = observed_unit or str(first.get("unit") or "")
    filed_range = _extract_explained_range(explanation)
    if value is None or filed_range is None:
        return ""
    minimum, maximum, range_unit = filed_range
    if range_unit and observed_unit and _semantic_unit(range_unit) != _semantic_unit(observed_unit):
        return ""
    if minimum <= value <= maximum:
        unit = f" {range_unit or observed_unit}".rstrip()
        return f"实测值{value:g}位于字段说明给出的厂家备案范围{minimum:g}-{maximum:g}{unit}内，通用范围不适用。"
    return ""


def _supported_operational_normal_note(task: dict[str, Any]) -> str:
    """Handle the known TH O3 signal fields whose generic profile is not applicable."""

    source = _first_focus_issue(task, "RF_ABNORMAL_VALUE_NO_REMARK")
    source_evidence = _issue_evidence(source)
    if str(source_evidence.get("reason_rule_id") or "") != "RF_RANGE_OUT_OF_SPEC":
        return ""
    fact_evidence = _linked_abnormal_fact_evidence(task, source_evidence)
    field = str(source_evidence.get("abnormal_field") or "").upper()
    if str(fact_evidence.get("brand") or "").upper() != "TH":
        return ""
    if str(fact_evidence.get("pollutant_type") or "").upper() != "O3":
        return ""
    if not field.endswith(("GYCHECKVALUE", "GYBCHECKVALUE", "ZWDCHECKVALUE", "ZWDBCHECKVALUE")):
        return ""
    candidates = source_evidence.get("remark_candidates")
    if not isinstance(candidates, dict):
        return ""
    for candidate_field, value in candidates.items():
        note = str(value or "").strip()
        if not _is_specific_field_note(str(candidate_field or "")):
            continue
        if not _contains_any(
            note, ["仪器显示数值正常", "仪器显示正常", "仪器正常测量", "仪器正常运行"]
        ):
            continue
        if _contains_any(note, ["故障", "异常", "维修", "更换", "采购", "待处理"]):
            continue
        return f"{candidate_field}:{note}；当前记录为TH品牌O3信号检查项，现场说明确认仪器显示及测量正常。"
    return ""


def _linked_abnormal_fact_evidence(
    task: dict[str, Any],
    source_evidence: dict[str, Any],
) -> dict[str, Any]:
    embedded = source_evidence.get("abnormal_evidence")
    if isinstance(embedded, dict) and embedded:
        return embedded
    reason_rule_id = str(source_evidence.get("reason_rule_id") or "")
    abnormal_field = str(source_evidence.get("abnormal_field") or "")
    summary = task.get("evidence_summary") or {}
    for key in ("abnormal_fact_issues", "value_abnormal_issues"):
        for issue in summary.get(key, []) or []:
            if not isinstance(issue, dict):
                continue
            if reason_rule_id and str(issue.get("rule_id") or "") != reason_rule_id:
                continue
            if abnormal_field and str(issue.get("field") or "") != abnormal_field:
                continue
            evidence = _issue_evidence(issue)
            if evidence:
                return evidence
    return {}


def _extract_explained_range(text: str) -> tuple[float, float, str] | None:
    match = re.search(
        r"([-+]?\d+(?:\.\d+)?)\s*(?:~|～|-|－|—|至|到)\s*([-+]?\d+(?:\.\d+)?)",
        text,
    )
    if not match:
        return None
    left, right = float(match.group(1)), float(match.group(2))
    suffix = text[match.end() :]
    unit_match = re.match(r"\s*(sccm|ml/min|mL/min|L/min|SLPM|mV|V|%)", suffix, flags=re.IGNORECASE)
    return min(left, right), max(left, right), unit_match.group(1) if unit_match else ""


def _float_or_none(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _semantic_unit(value: Any) -> str:
    unit = str(value or "").strip().lower()
    if unit in {"sccm", "scc", "ml/min", "mlpm"}:
        return "ml/min"
    if unit in {"slpm", "l/min", "lpm"}:
        return "l/min"
    return unit


def _is_specific_field_note(field: str) -> bool:
    upper = field.upper()
    if upper in {"REMARK", "REMARKS", "SUBMITREMARK", "PROCESSREMARK"}:
        return False
    return (
        upper.endswith("ROW")
        or upper.endswith("EXCEPTION")
        or upper.endswith("ABNORMAL")
        or upper.endswith("DESCRIPTION")
    )


def _has_range_mismatch_explanation(text: str) -> bool:
    if not text or text in {"/", "-", "无"}:
        return False
    return _contains_any(
        text,
        [
            "表格范围有误",
            "表格参数有误",
            "表单范围有误",
            "厂家实际参数",
            "厂家备案",
            "厂家备案参数",
            "厂家备案范围",
            "厂家报备",
            "厂家报备参数",
            "实际参数范围",
            "厂家参数",
            "参数范围是",
            "单位不一致",
            "表格范围",
            "表单范围",
            "设备页面",
            "仪器界面",
            "界面参数",
        ],
    )


def _compose_no_device_problem_description(items: list[dict[str, Any]]) -> str:
    descriptions = [
        str(item.get("problem_description") or "").strip()
        for item in items
        if str(item.get("problem_description") or "").strip()
    ]
    if descriptions:
        return "；".join(descriptions)

    fallback_parts = []
    for item in items:
        label = str(item.get("label") or "其他设备").strip()
        model_value = str(item.get("model_value") or "<空>").strip()
        situation_value = str(item.get("situation_value") or "<空>").strip()
        reason = str(item.get("reason") or "").strip()
        text = f"{label}型号填写为{model_value}，运行情况为“{situation_value}”"
        if reason:
            text = f"{text}，{reason}"
        else:
            text = f"{text}，未解释型号字段为何缺失或占位。"
        fallback_parts.append(text)
    if fallback_parts:
        return "；".join(fallback_parts)
    return "其他设备型号为占位值，运行情况未解释型号字段为何缺失或占位。"


def _review_pm_tape_usage_tasks_batch(
    tasks: list[dict[str, Any]],
    audit_records: dict[str, dict[str, Any]],
    dataset_orders: dict[str, dict[str, Any]],
    details_by_code: dict[str, list[dict[str, Any]]],
    rf_forms_by_code: dict[str, list[tuple[str, dict[str, Any]]]],
) -> dict[str, dict[str, Any]]:
    candidates = []
    task_by_item: dict[str, dict[str, Any]] = {}
    issue_by_item: dict[str, dict[str, Any]] = {}
    immediate_results: dict[str, dict[str, Any]] = {}
    for task in tasks:
        code = str(task.get("working_order_code") or "")
        for index, issue in enumerate(_focus_issues(task, "RF_PM_TAPE_USAGE_INVALID")):
            evidence = _issue_evidence(issue)
            value = str(evidence.get("value") or "").strip()
            field = str(evidence.get("field") or issue.get("field") or "PM_CONSUMABLE")
            pollutant_type = str(evidence.get("pollutant_type") or index or "").strip()
            item_id = f"{code}::{pollutant_type or index}::{field}"
            if value in {"", "/"}:
                problem_reason = str(evidence.get("problem_reason") or "").strip()
                if not problem_reason:
                    problem_reason = f"{evidence.get('field_label') or '耗材使用/处置字段'}为空或/，无法判断对应耗材状态。"
                immediate_results[item_id] = _pm_tape_semantic_result(
                    task,
                    audit_records.get(code, {}),
                    dataset_orders.get(code, {}),
                    issue=issue,
                    is_valid=False,
                    reason=problem_reason,
                    problem_description=problem_reason,
                    evidence_text=value or "<空>",
                )
                continue
            candidates.append(
                {
                    "item_id": item_id,
                    "working_order_code": code,
                    "pollutant_type": evidence.get("pollutant_type"),
                    "device_model": evidence.get("device_model"),
                    "instrument_type": evidence.get("instrument_type"),
                    "field": field,
                    "field_label": evidence.get("field_label"),
                    "field_value": value,
                }
            )
            task_by_item[item_id] = task
            issue_by_item[item_id] = issue

    raw = None
    if candidates:
        raw = _call_semantic_llm_json(
            PM_TAPE_USAGE_BATCH_JSON_PROMPT,
            json.dumps({"items": candidates}, ensure_ascii=False, default=str),
            context={
                "review_kind": "pm_consumable_usage_batch",
                "rule_id": "RF_PM_TAPE_USAGE_INVALID",
            },
        )
    parsed_by_item = _batch_results_by_key(raw, "item_id")
    results: dict[str, dict[str, Any]] = dict(immediate_results)
    for candidate in candidates:
        item_id = str(candidate["item_id"])
        task = task_by_item[item_id]
        code = str(candidate.get("working_order_code") or "")
        issue = issue_by_item[item_id]
        parsed = parsed_by_item.get(item_id, {})
        if not parsed:
            results[item_id] = _pm_tape_semantic_result(
                task,
                audit_records.get(code, {}),
                dataset_orders.get(code, {}),
                issue=issue,
                is_valid=True,
                reason="未完成耗材使用/处置情况语义复核，非空自然语言描述暂不作为最终问题。",
                problem_description="非空自然语言描述尚未完成语义复核，暂不确认为问题。",
                evidence_text=str(candidate.get("field_value") or ""),
                judgment="needs_followup",
            )
            continue
        is_valid = bool(parsed.get("is_valid"))
        results[item_id] = _pm_tape_semantic_result(
            task,
            audit_records.get(code, {}),
            dataset_orders.get(code, {}),
            issue=issue,
            is_valid=is_valid,
            reason=str(
                parsed.get("reason")
                or ("耗材使用/处置说明充分。" if is_valid else "耗材使用/处置说明不足。")
            ),
            problem_description=str(
                parsed.get("problem_description")
                or parsed.get("reason")
                or ("" if is_valid else "耗材使用/处置说明不足，无法判断对应耗材状态。")
            ),
            evidence_text=str(candidate.get("field_value") or ""),
        )
    for result_item_id, result in results.items():
        # 待复核结果必须携带稳定 review_item_id，才能进入待确认面板并被人工反馈消除。
        result.setdefault("review_item_id", result_item_id)
    return results


def _pm_tape_semantic_result(
    task: dict[str, Any],
    audit_record: dict[str, Any],
    order: dict[str, Any],
    *,
    issue: dict[str, Any],
    is_valid: bool,
    reason: str,
    problem_description: str,
    evidence_text: str,
    judgment: str | None = None,
) -> dict[str, Any]:
    if judgment is None:
        judgment = "cleared" if is_valid else "confirmed_issue"
    remark_review = {
        "is_complete": is_valid,
        "has_cause": is_valid,
        "has_action": is_valid,
        "has_result": is_valid,
        "problem_description": problem_description,
        "confidence": None,
        "remark": reason,
    }
    evidence = _issue_evidence(issue)
    field_label = evidence.get("field_label") or "耗材使用/处置情况"
    conclusion = (
        f"{field_label}说明充分。"
        if is_valid
        else f"{field_label}填写不规范，无法判断对应耗材状态。"
    )
    if judgment == "needs_followup":
        conclusion = "耗材使用/处置情况语义复核未完成，暂不进入最终问题清单。"
    result = _build_semantic_task_result(
        task,
        audit_record,
        order,
        judgment,
        conclusion,
        None,
        remark_review,
        [],
        evidence_text,
    )
    result["field"] = issue.get("field") or evidence.get("field")
    result["rf_table"] = evidence.get("rf_table")
    result["rf_field"] = evidence.get("field")
    result["rf_record_key"] = "::".join(
        part
        for part in [
            str(evidence.get("working_order_code") or "").strip(),
            str(evidence.get("rf_table") or "").strip(),
            str(evidence.get("pollutant_type") or "").strip(),
            str(evidence.get("field") or "").strip(),
        ]
        if part
    )
    result["field_label"] = field_label
    result["pollutant_type"] = evidence.get("pollutant_type")
    result["device_model"] = evidence.get("device_model")
    result["instrument_type"] = evidence.get("instrument_type")
    _limit_supported_rule_ids(result, "RF_PM_TAPE_USAGE_INVALID")
    return result


def _limit_supported_rule_ids(result: dict[str, Any], rule_id: str) -> None:
    if result.get("judgment") == "confirmed_issue":
        result["supported_rule_ids"] = [rule_id]
        result["can_promote_to_final_issue"] = True
    else:
        result["supported_rule_ids"] = []
        result["can_promote_to_final_issue"] = False


def _review_attachment_issue_tasks_batch(
    tasks: list[dict[str, Any]],
    audit_records: dict[str, dict[str, Any]],
    dataset_orders: dict[str, dict[str, Any]],
    details_by_code: dict[str, list[dict[str, Any]]],
    rf_forms_by_code: dict[str, list[tuple[str, dict[str, Any]]]],
) -> dict[str, dict[str, Any]]:
    """LLM-review image-recognition findings before they enter the final list."""

    if not tasks:
        return {}
    items = [_attachment_issue_review_payload(task) for task in tasks]
    raw = _call_semantic_llm_json(
        ATTACHMENT_ISSUE_SEMANTIC_JSON_PROMPT,
        json.dumps({"items": items}, ensure_ascii=False, default=str),
        context={
            "review_kind": "attachment_issue_batch",
            "rule_ids": sorted(
                {str(task.get("semantic_focus", [""])[0]) for task in tasks}
            ),
        },
    )
    parsed_by_id = _batch_results_by_key(raw, "review_item_id")
    results: dict[str, dict[str, Any]] = {}
    for task in tasks:
        review_item_id = str(task.get("review_item_id") or "")
        rule_id = str((task.get("semantic_focus") or [""])[0])
        parsed = parsed_by_id.get(review_item_id, {})
        verdict = str(parsed.get("verdict") or "").strip().lower()
        confidence = _bounded_confidence(parsed.get("confidence"), default=0.0)
        reason = str(parsed.get("reason") or "").strip()
        source_issue = task.get("source_issue")
        if not isinstance(source_issue, dict):
            source_issue = _first_focus_issue(task, rule_id)
        original_message = str(
            (source_issue or {}).get("message") or "附件图片识别问题"
        )
        if verdict == "confirmed" and confidence >= 0.7:
            judgment = "confirmed_issue"
            conclusion = (
                f"{original_message}（语义复核确认"
                f"{'：' + reason if reason else ''}）"
            )
            problem_description = original_message
        elif verdict == "cleared" and confidence >= 0.7:
            judgment = "cleared"
            conclusion = (
                "附件图片识别问题经语义复核不成立："
                f"{reason or '证据显示规则结论不成立'}。"
            )
            problem_description = ""
        else:
            judgment = "needs_followup"
            conclusion = (
                "附件图片识别结果语义复核未完成或无法确认，转人工核验："
                f"{reason or '证据不足或模型未返回有效结论'}。"
            )
            problem_description = conclusion
        remark_review = {
            "is_complete": judgment == "cleared",
            "has_cause": judgment == "confirmed_issue",
            "has_action": judgment == "confirmed_issue",
            "has_result": judgment == "confirmed_issue",
            "problem_description": problem_description,
            "confidence": confidence,
            "remark": json.dumps(parsed, ensure_ascii=False, default=str),
        }
        evidence_text = json.dumps(
            {
                "review_item_id": review_item_id,
                "rule_id": rule_id,
                "verdict": verdict,
                "reason": reason,
                "confidence": confidence,
                "original_message": original_message,
            },
            ensure_ascii=False,
            default=str,
        )
        code = str(task.get("working_order_code") or "")
        result = _build_semantic_task_result(
            task,
            audit_records.get(code, {}),
            dataset_orders.get(code, {}),
            judgment,
            conclusion,
            confidence,
            remark_review,
            [],
            evidence_text,
        )
        result["attachment_issue_review"] = {
            "verdict": verdict or "missing",
            "reason": reason,
            "original_message": original_message,
        }
        result["supported_rule_ids"] = (
            [rule_id] if judgment == "confirmed_issue" and rule_id else []
        )
        result["can_promote_to_final_issue"] = bool(result["supported_rule_ids"])
        results[review_item_id or code] = result
    return results


def _attachment_issue_review_payload(task: dict[str, Any]) -> dict[str, Any]:
    """Build a bounded text payload: review evidence, never re-OCR the image."""

    source_issue = task.get("source_issue")
    if not isinstance(source_issue, dict):
        rule_id = str((task.get("semantic_focus") or [""])[0])
        source_issue = _first_focus_issue(task, rule_id)
    evidence = _issue_evidence(source_issue)
    compact = {
        key: value
        for key, value in evidence.items()
        if key not in _ATTACHMENT_REVIEW_EXCLUDED_EVIDENCE_KEYS
    }
    serialized = json.dumps(compact, ensure_ascii=False, default=str)
    if len(serialized) > _ATTACHMENT_REVIEW_EVIDENCE_BUDGET:
        compact = {
            "_truncated": True,
            "_excerpt": serialized[:_ATTACHMENT_REVIEW_EVIDENCE_BUDGET],
        }
    return {
        "review_item_id": task.get("review_item_id"),
        "working_order_code": task.get("working_order_code"),
        "rule_id": source_issue.get("rule_id"),
        "message": source_issue.get("message"),
        "field": source_issue.get("field"),
        "attachment": {
            "filename": evidence.get("filename")
            or evidence.get("attachment_filename"),
            "source": evidence.get("source")
            or evidence.get("attachment_original_path"),
            "types": evidence.get("types"),
        },
        "vision_confidence": evidence.get("vision_confidence"),
        "vision_reason": evidence.get("vision_reason"),
        "evidence": compact,
    }


_ATTACHMENT_REVIEW_EXCLUDED_EVIDENCE_KEYS = {"vision_data", "evidence_images"}
_ATTACHMENT_REVIEW_EVIDENCE_BUDGET = 6000


def _review_filename_attachment_tasks_batch(
    tasks: list[dict[str, Any]],
    audit_records: dict[str, dict[str, Any]],
    dataset_orders: dict[str, dict[str, Any]],
    details_by_code: dict[str, list[dict[str, Any]]],
    rf_forms_by_code: dict[str, list[tuple[str, dict[str, Any]]]],
) -> dict[str, dict[str, Any]]:
    if not tasks:
        return {}
    items = []
    required_types_by_code: dict[str, list[str]] = {}
    filenames_by_code: dict[str, list[str]] = {}
    attachment_texts_by_code: dict[str, list[dict[str, Any]]] = {}
    for task in tasks:
        code = str(task.get("working_order_code") or "")
        issue = _first_focus_issue(task, "ATTACHMENT_STATION_MAINTAIN_PHOTO_SEMANTIC_MISSING")
        evidence = _issue_evidence(issue)
        required_types = [
            str(item) for item in evidence.get("required_types", []) if str(item).strip()
        ]
        sample_attachments = [
            item for item in evidence.get("sample_attachments", []) if isinstance(item, dict)
        ]
        filenames = [
            str(item.get("name") or item.get("descriptor"))
            for item in sample_attachments
            if item.get("name") or item.get("descriptor")
        ]
        required_types_by_code[code] = required_types
        filenames_by_code[code] = filenames
        # 汇总 PDF 的检查项目标题/说明常是唯一可用证据；文件名只有车牌/月份。
        # 仅提取文本层，失败 fail-open，不阻断其他任务。
        attachment_texts = [
            {
                "filename": item.get("filename"),
                "text": item.get("text"),
                "page_count": item.get("page_count"),
            }
            for item in extract_pdf_text_excerpts(sample_attachments)
            if item.get("status") == "success" and str(item.get("text") or "").strip()
        ]
        if attachment_texts:
            attachment_texts_by_code[code] = attachment_texts
        rf_remarks = _station_maintain_rf_remarks(rf_forms_by_code.get(code, []))
        item = {
            "working_order_code": code,
            "required_types": required_types,
            "type_definitions": {
                key: STATION_MAINTAIN_TYPE_DEFINITIONS[key]
                for key in required_types
                if key in STATION_MAINTAIN_TYPE_DEFINITIONS
            },
            "filenames": filenames,
            "rf_remarks": rf_remarks,
            "exemption_review_required": bool(rf_remarks.strip()),
        }
        if attachment_texts:
            item["attachment_texts"] = attachment_texts
        items.append(item)
    raw = _call_semantic_llm_json(
        FILENAME_BATCH_SEMANTIC_JSON_PROMPT,
        json.dumps({"items": items}, ensure_ascii=False, default=str),
        context={"review_kind": "station_maintain_filename_batch"},
    )
    parsed_by_code = _batch_results_by_key(raw, "working_order_code")
    results: dict[str, dict[str, Any]] = {}
    for task in tasks:
        code = str(task.get("working_order_code") or "")
        parsed = parsed_by_code.get(code, {})
        confidence = _bounded_confidence(parsed.get("confidence"), default=0.0)
        missing_types = [
            str(item) for item in (parsed.get("missing_types") or []) if str(item).strip()
        ]
        # 颗粒物仪器照片的类型定义包含"监测仪器/显示数据/仪器检查相关"，
        # 模型对 PM10/PM2.5 气密性、参数、流量等文件名时判时不判；按文件名
        # 确定性兜底，避免同批次同类照片一部分通过一部分判缺失。
        covered_types = parsed.get("covered_types") if isinstance(parsed.get("covered_types"), dict) else {}
        if "particle_clock_photo" in required_types_by_code.get(code, []) and not covered_types.get(
            "particle_clock_photo"
        ):
            particle_matches = _particle_clock_filename_matches(filenames_by_code.get(code, []))
            if particle_matches:
                missing_types = [item for item in missing_types if item != "particle_clock_photo"]
                uncertain_types = [
                    item
                    for item in (parsed.get("uncertain_types") or [])
                    if str(item).strip() != "particle_clock_photo"
                ]
                parsed = {
                    **parsed,
                    "covered_types": {
                        **covered_types,
                        "particle_clock_photo": particle_matches[:5],
                    },
                    "uncertain_types": uncertain_types,
                }
        # "时间一致性"类文件名同时属于数采时钟类型定义；模型有时只归到颗粒物
        # 时钟，导致 data_logger_clock_photo 被误判缺失。
        covered_types = parsed.get("covered_types") if isinstance(parsed.get("covered_types"), dict) else {}
        if "data_logger_clock_photo" in required_types_by_code.get(code, []) and not covered_types.get(
            "data_logger_clock_photo"
        ):
            logger_matches = _data_logger_clock_filename_matches(filenames_by_code.get(code, []))
            if logger_matches:
                missing_types = [
                    item for item in missing_types if item != "data_logger_clock_photo"
                ]
                uncertain_types = [
                    item
                    for item in (parsed.get("uncertain_types") or [])
                    if str(item).strip() != "data_logger_clock_photo"
                ]
                parsed = {
                    **parsed,
                    "covered_types": {
                        **covered_types,
                        "data_logger_clock_photo": logger_matches[:5],
                    },
                    "uncertain_types": uncertain_types,
                }
        if attachment_texts_by_code.get(code):
            parsed = _apply_station_maintain_attachment_text_evidence(
                parsed,
                attachment_texts_by_code[code],
                required_types_by_code.get(code, []),
            )
            missing_types = [
                str(item) for item in (parsed.get("missing_types") or []) if str(item).strip()
            ]
        if bool(parsed.get("is_exempt")) and confidence >= 0.7:
            judgment = "cleared"
            conclusion = f"站点设备维护现场照片要求已豁免：{parsed.get('exemption_reason') or '语义复核确认存在合理豁免说明'}。"
            remark_review = {
                "is_complete": True,
                "has_cause": True,
                "has_action": True,
                "has_result": True,
                "problem_description": "",
                "confidence": confidence,
                "remark": json.dumps(parsed, ensure_ascii=False, default=str),
            }
        elif confidence >= 0.7 and missing_types:
            judgment = "confirmed_issue"
            missing_labels = "、".join(_station_maintain_type_label(item) for item in missing_types)
            conclusion = f"站点设备维护现场照片文件名未覆盖必需类型：{missing_labels}，需补充或重命名对应照片。"
            remark_review = {
                "is_complete": False,
                "has_cause": False,
                "has_action": False,
                "has_result": False,
                "problem_description": f"站点设备维护现场照片文件名未覆盖必需类型：{missing_labels}，审核人无法确认对应维护项已留下现场照片。",
                "confidence": confidence,
                "remark": json.dumps(parsed, ensure_ascii=False, default=str),
            }
        else:
            judgment = "cleared"
            conclusion = "附件文件名或PDF文本语义已覆盖站点设备维护现场照片要求。"
            remark_review = {
                "is_complete": True,
                "has_cause": True,
                "has_action": True,
                "has_result": True,
                "problem_description": "",
                "confidence": confidence,
                "remark": json.dumps(parsed, ensure_ascii=False, default=str),
            }
        results[code] = _build_semantic_task_result(
            task,
            audit_records.get(code, {}),
            dataset_orders.get(code, {}),
            judgment,
            conclusion,
            confidence,
            remark_review,
            [],
            json.dumps(parsed, ensure_ascii=False, default=str),
        )
        # 确认缺失的照片类型必须进入最终问题清单：该规则不在
        # GENERIC_REMARK_REVIEW_RULE_IDS 中，通用晋升逻辑会静默丢弃
        # confirmed_issue 结论（2026-11-16 复盘：7 单确认缺失未上报）。
        _limit_supported_rule_ids(
            results[code], "ATTACHMENT_STATION_MAINTAIN_PHOTO_SEMANTIC_MISSING"
        )
    return results


_STATION_MAINTAIN_CLOCK_TEXT_RE = re.compile(
    r"(?:仪器|分析仪)?时钟(?:及|和|、|与)(?:数采仪|数据采集仪)时钟"
)
_STATION_MAINTAIN_FILTER_EXEMPT_TEXT_RE = re.compile(
    r"(?:滤网|过滤网|防尘网)[^。；\n]{0,80}(?:无需|不需|不用)[^。；\n]{0,30}"
    r"(?:每月|每个月|月度)?(?:清理|清洗|执行)"
)


def _apply_station_maintain_attachment_text_evidence(
    parsed: dict[str, Any],
    text_items: list[dict[str, Any]],
    required_types: list[str],
) -> dict[str, Any]:
    """用 PDF 文本层的检查项目标题/豁免说明消解文件名语义误判。

    文件名只有车牌/月份时，模型看不到 PDF 内页。汇总 PDF 文本层明确出现
    "仪器时钟及数采仪时钟检查"或"滤网保存干净完好无需每个月清理"时，把
    对应类型从缺失中移除；仅在模型仍判缺失时兜底，不覆盖模型已有的明确
    豁免结论。
    """

    required = {str(item) for item in required_types if str(item).strip()}
    if not required or not text_items:
        return parsed
    combined = "".join(str(item.get("text") or "") for item in text_items)
    normalized = re.sub(r"\s+", "", combined)
    if not normalized:
        return parsed

    covered_types = dict(parsed.get("covered_types") or {})
    missing_types = [
        str(item) for item in (parsed.get("missing_types") or []) if str(item).strip()
    ]
    uncertain_types = [
        str(item) for item in (parsed.get("uncertain_types") or []) if str(item).strip()
    ]
    text_evidence = dict(parsed.get("attachment_text_evidence") or {})
    exemption_reasons: list[str] = []

    clock_match = _STATION_MAINTAIN_CLOCK_TEXT_RE.search(normalized)
    if clock_match:
        clock_evidence = f"PDF文本：{clock_match.group(0)[:80]}"
        for attachment_type in ("particle_clock_photo", "data_logger_clock_photo"):
            if attachment_type not in required:
                continue
            if not covered_types.get(attachment_type):
                covered_types[attachment_type] = [clock_evidence]
            missing_types = [item for item in missing_types if item != attachment_type]
            uncertain_types = [item for item in uncertain_types if item != attachment_type]
        text_evidence["clock_check_title"] = clock_match.group(0)[:120]

    filter_match = _STATION_MAINTAIN_FILTER_EXEMPT_TEXT_RE.search(normalized)
    if filter_match and "filter_cleaning_photo" in required:
        missing_types = [item for item in missing_types if item != "filter_cleaning_photo"]
        uncertain_types = [item for item in uncertain_types if item != "filter_cleaning_photo"]
        text_evidence["filter_exemption_text"] = filter_match.group(0)[:160]
        exemption_reasons.append("PDF文本说明滤网/防尘网无需每月清洗")

    if not text_evidence:
        return parsed

    logger.info(
        "ops_audit_station_maintain_text_evidence",
        evidence=text_evidence,
        missing_types=missing_types,
    )
    result = {
        **parsed,
        "covered_types": covered_types,
        "missing_types": missing_types,
        "uncertain_types": uncertain_types,
        "attachment_text_evidence": text_evidence,
    }
    if not missing_types and exemption_reasons and not parsed.get("is_exempt"):
        result["is_exempt"] = True
        result["exemption_reason"] = "；".join(exemption_reasons)
    return result


def _station_maintain_rf_remarks(rf_forms: list[tuple[str, dict[str, Any]]]) -> str:
    station_maintain_tables = {
        "RF_M_STATIONDEVICEMAINTAIN",
        "RF_M_StationMaintainCheck",
        "RF_HY_STATIONDEVICEMAINTAIN",
    }
    remark_fields = (
        "REMARK",
        "Remark",
        "remark",
        "REMARKS",
        "Remarks",
        "remarks",
        "DESCRIPTION",
        "Description",
        "DESCRIPTIONTA",
        "SITUATION",
        "Situation",
    )
    remarks: list[str] = []
    for table, form in rf_forms:
        if table not in station_maintain_tables or form.get("_query_error"):
            continue
        for field in remark_fields:
            value = str(form.get(field) or "").strip()
            if value and value not in remarks:
                remarks.append(value)
    return "\n".join(remarks)[:2000]


def _build_semantic_task_result(
    task: dict[str, Any],
    audit_record: dict[str, Any],
    order: dict[str, Any],
    judgment: str,
    conclusion: str,
    confidence: float,
    remark_review: dict[str, Any],
    attachment_reviews: list[dict[str, Any]],
    evidence_text: str,
    *,
    order_description_review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    semantic_focus = task.get("semantic_focus", [])
    supported_rule_ids = _supported_final_rule_ids(semantic_focus, judgment)
    reviewed_result = {
        "working_order_code": task.get("working_order_code"),
        "station_id": task.get("station_id"),
        "order_type": task.get("order_type"),
        "maintenance_type": task.get("maintenance_type"),
        "finish_time": task.get("finish_time"),
        "review_kind": task.get("review_kind", "remark_semantics"),
        "semantic_focus": semantic_focus,
        "review_status": "completed",
        "judgment": judgment,
        "conclusion": conclusion,
        "confidence": confidence,
        "remark_judgment": remark_review.get("judgment_type")
        if isinstance(remark_review, dict)
        else None,
        "remark_review": remark_review,
        "order_description_review": order_description_review,
        "attachment_reviews": attachment_reviews,
        "reviewed_attachment_count": len(attachment_reviews),
        "reviewed_issues": _build_reviewed_issue_list(
            task, remark_review, attachment_reviews, judgment
        ),
        "can_promote_to_final_issue": bool(supported_rule_ids),
        "supported_rule_ids": supported_rule_ids,
        "evidence_text": evidence_text[:2000],
        "evidence_summary": task.get("evidence_summary", {}),
        "source_rules": task.get("semantic_focus", []),
        "matched_rules": task.get("evidence_summary", {}).get("matched_rules", []),
        "audit_level": audit_record.get("audit_level"),
        "workflow_steps": audit_record.get("workflow_steps", []),
    }
    if task.get("review_item_id"):
        reviewed_result["review_item_id"] = task.get("review_item_id")
    if isinstance(task.get("source_issue"), dict):
        reviewed_result["source_issue"] = task.get("source_issue")
    if order:
        reviewed_result["order_title"] = order.get("ORDERTITLE") or order.get("title")
        reviewed_result["order_content"] = order.get("ORDERCONTENT") or order.get("content")
    return reviewed_result


def _batch_results_by_key(raw: dict[str, Any] | None, key: str) -> dict[str, dict[str, Any]]:
    results = raw.get("results", []) if isinstance(raw, dict) else []
    if not isinstance(results, list):
        return {}
    indexed = {}
    duplicates = set()
    for item in results:
        if not isinstance(item, dict) or item.get(key) is None:
            continue
        identity = str(item[key])
        if identity in indexed:
            duplicates.add(identity)
        indexed[identity] = item
    return {identity: item for identity, item in indexed.items() if identity not in duplicates}


def _issue_violations(issue: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        evidence = json.loads(issue.get("evidence") or "{}")
    except Exception:
        return []
    violations = evidence.get("violations") or []
    return [violation for violation in violations if isinstance(violation, dict)]


def _first_focus_issue(task: dict[str, Any], rule_id: str) -> dict[str, Any]:
    for issue in task.get("evidence_summary", {}).get("sample_issues", []):
        if issue.get("rule_id") == rule_id:
            return issue
    return {}


def _focus_issues(task: dict[str, Any], rule_id: str) -> list[dict[str, Any]]:
    return [
        issue
        for issue in task.get("evidence_summary", {}).get("sample_issues", [])
        if issue.get("rule_id") == rule_id
    ]


def _issue_evidence(issue: dict[str, Any]) -> dict[str, Any]:
    try:
        parsed = json.loads(issue.get("evidence") or "{}")
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _task_with_semantic_focus(task: dict[str, Any], focus: list[str]) -> dict[str, Any]:
    narrowed = dict(task)
    narrowed["semantic_focus"] = focus
    summary = dict(task.get("evidence_summary") or {})
    sample_issues = [
        issue
        for issue in summary.get("sample_issues", [])
        if isinstance(issue, dict) and issue.get("rule_id") in set(focus)
    ]
    summary["matched_rules"] = sorted(set(focus))
    summary["sample_issues"] = sample_issues
    narrowed["evidence_summary"] = summary
    return narrowed


def _expand_generic_remark_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    expanded: list[dict[str, Any]] = []
    for task in tasks:
        if task.get("review_kind") != "remark_semantics":
            continue
        issues = task.get("review_issues") or task.get("evidence_summary", {}).get(
            "sample_issues", []
        )
        for index, issue in enumerate(issues):
            if not isinstance(issue, dict):
                continue
            rule_id = str(issue.get("rule_id") or "")
            if rule_id not in GENERIC_REMARK_REVIEW_RULE_IDS:
                continue
            evidence = _issue_evidence(issue)
            code = str(task.get("working_order_code") or "")
            rf_table = str(evidence.get("rf_table") or "")
            field = str(evidence.get("abnormal_field") or issue.get("field") or "")
            review_item_id = "::".join([code, rule_id, rf_table, field, str(index)])
            narrowed = _task_with_semantic_focus(task, [rule_id])
            summary = dict(narrowed.get("evidence_summary") or {})
            summary["issue_count"] = 1
            summary["matched_rules"] = [rule_id]
            summary["sample_issues"] = [issue]
            narrowed["evidence_summary"] = summary
            narrowed["review_item_id"] = review_item_id
            narrowed["source_issue"] = issue
            expanded.append(narrowed)
    return expanded


def _generic_remark_issue_payload(task: dict[str, Any]) -> dict[str, Any]:
    source_issue = task.get("source_issue")
    if not isinstance(source_issue, dict):
        sample_issues = task.get("evidence_summary", {}).get("sample_issues", [])
        source_issue = (
            sample_issues[0] if sample_issues and isinstance(sample_issues[0], dict) else {}
        )
    evidence = _issue_evidence(source_issue)
    return {
        "rule_id": source_issue.get("rule_id"),
        "rf_table": evidence.get("rf_table"),
        "field": source_issue.get("field"),
        "message": source_issue.get("message"),
        "abnormal_field": evidence.get("abnormal_field"),
        "abnormal_message": evidence.get("abnormal_message"),
        "remark_candidates": evidence.get("remark_candidates") or {},
        "evidence": evidence,
    }


def _rf_forms_for_issue(
    rf_forms: list[tuple[str, dict[str, Any]]],
    rf_table: Any,
) -> list[tuple[str, dict[str, Any]]]:
    table = str(rf_table or "").strip()
    if not table:
        return rf_forms
    return [(name, form) for name, form in rf_forms if name == table]


def _call_semantic_llm_json(
    prompt: str, text: str, *, context: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """Call the project-wide LLM service for semantic JSON review."""

    if not getattr(llm_service, "base_url", "") or not getattr(llm_service, "model", ""):
        return None

    effective_context = _context_with_agent_case_guidance(context)

    # Split only at item boundaries: slicing serialized JSON loses evidence and identities.
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        payload = None
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        batches = []
        batch = []
        size = 0
        for item in payload["items"]:
            item_size = len(json.dumps(item, ensure_ascii=False, default=str))
            if batch and (
                len(batch) >= SEMANTIC_BATCH_MAX_ITEMS
                or size + item_size > SEMANTIC_BATCH_MAX_CHARS
            ):
                batches.append(batch)
                batch, size = [], 0
            batch.append(item)
            size += item_size
        if batch:
            batches.append(batch)
        if len(batches) > 1:
            merged = []
            # Task batches already share four workers; do not multiply provider concurrency.
            for batch in batches:
                try:
                    result = _call_semantic_llm_json(
                        prompt,
                        json.dumps({**payload, "items": batch}, ensure_ascii=False, default=str),
                        context=effective_context,
                    )
                except TimeoutError:
                    continue
                if isinstance(result, dict) and isinstance(result.get("results"), list):
                    merged.extend(result["results"])
            return {"results": merged}

    user_payload = {
        "prompt": prompt,
        "text": text,
        "context": effective_context,
    }
    full_prompt = (
        "你是运维工单审核语义复核员。你必须只输出一个JSON对象，不要输出解释文字，"
        "不要输出Markdown代码块。若 context 包含 agent_case_guidance，其中案例来自用户反馈，"
        "只在当前规则、设备型号或类型、字段及证据实质匹配时作为参考；当前工单证据优先，"
        "不得用案例补造当前证据中缺失的事实。\n\n"
        f"{json.dumps(user_payload, ensure_ascii=False)}"
    )
    try:
        parsed = _run_async_llm_json(full_prompt)
    except TimeoutError:
        raise
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def _context_with_agent_case_guidance(
    context: dict[str, Any] | None,
) -> dict[str, Any]:
    """Attach recent Agent-authored ops cases as bounded semantic guidance."""

    effective_context = dict(context or {})
    if "agent_case_guidance" in effective_context:
        return effective_context
    try:
        cases = AgentCaseLibrary("ops").search(
            scenario="ops_work_order_audit",
            limit=SEMANTIC_CASE_LIMIT,
        )
    except (OSError, ValueError):
        return effective_context
    compact_cases = []
    for case in cases:
        if not isinstance(case, dict) or not str(case.get("lesson") or "").strip():
            continue
        tags = case.get("tags") if isinstance(case.get("tags"), list) else []
        compact_cases.append({
            "case_id": str(case.get("case_id") or "")[:120],
            "title": str(case.get("title") or "")[:300],
            "user_feedback": str(case.get("user_feedback") or "")[:1000],
            "lesson": str(case.get("lesson") or "")[:1200],
            "tags": [
                str(tag)[:120]
                for tag in tags[:20]
                if str(tag).strip()
            ],
        })
    if compact_cases:
        effective_context["agent_case_guidance"] = {
            "source": "agent_maintained_user_feedback_cases",
            "cases": compact_cases,
        }
    return effective_context


def _run_async_llm_json(prompt: str) -> dict[str, Any]:
    async def call() -> dict[str, Any]:
        service = LLMService(request_timeout_seconds=SEMANTIC_LLM_CALL_TIMEOUT_SECONDS)
        from app.services.model_trajectory import trajectory_scope

        with trajectory_scope(source="ops_audit_semantic"):
            return await asyncio.wait_for(
                service.call_llm_with_json_response(prompt=prompt, max_retries=1),
                timeout=SEMANTIC_LLM_CALL_TIMEOUT_SECONDS,
            )

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(call())

    result: dict[str, Any] | None = None
    error: BaseException | None = None

    def runner() -> None:
        nonlocal result, error
        try:
            result = asyncio.run(call())
        except BaseException as exc:
            error = exc

    thread = threading.Thread(target=copy_context().run, args=(runner,), daemon=True)
    thread.start()
    thread.join(timeout=SEMANTIC_LLM_CALL_TIMEOUT_SECONDS)
    if thread.is_alive():
        raise TimeoutError(f"semantic LLM call exceeded {SEMANTIC_LLM_CALL_TIMEOUT_SECONDS}s")
    if error:
        raise error
    return result or {}


def _normalize_remark_result(raw: dict[str, Any], remark: str) -> dict[str, Any]:
    has_cause = bool(raw.get("has_cause"))
    has_action = bool(raw.get("has_action"))
    has_result = bool(raw.get("has_result"))
    reported_complete = (
        bool(raw.get("is_complete"))
        if "is_complete" in raw
        else all([has_cause, has_action, has_result])
    )
    judgment_type = _normalize_remark_judgment_type(raw, remark, reported_complete)
    is_complete = judgment_type == "valid"
    confidence = _bounded_confidence(raw.get("confidence"), default=0.75 if is_complete else 0.55)
    problem_description = str(
        raw.get("problem_description") or _remark_judgment_problem_description(judgment_type)
    ).strip()
    return {
        "judgment_type": judgment_type,
        "is_complete": is_complete,
        "has_cause": has_cause,
        "has_action": has_action,
        "has_result": has_result,
        "problem_description": problem_description,
        "confidence": confidence,
        "remark": remark,
    }


def _normalize_order_description_result(raw: dict[str, Any]) -> dict[str, Any]:
    is_sufficient = bool(raw.get("is_sufficient"))
    confidence = _bounded_confidence(raw.get("confidence"), default=0.75 if is_sufficient else 0.55)
    return {
        "is_sufficient": is_sufficient,
        "has_task_object": bool(raw.get("has_task_object")),
        "has_task_type": bool(raw.get("has_task_type")),
        "reason": str(raw.get("reason") or "").strip(),
        "problem_description": str(
            raw.get("problem_description")
            or raw.get("reason")
            or "工单主表标题和内容未充分说明作业对象、作业类型或任务目的。"
        ).strip(),
        "confidence": confidence,
    }


def _normalize_attachment_quality_result(
    raw: dict[str, Any], attachment_type: str, text: str
) -> dict[str, Any]:
    issues = raw.get("issues") or []
    if isinstance(issues, str):
        issues = [issues]
    issues = [str(item) for item in issues if str(item).strip()]
    is_complete = bool(raw.get("is_complete")) if "is_complete" in raw else not issues
    if not issues and not is_complete:
        issues = ["附件完整性复核未给出具体问题，需人工确认。"]
    return {
        "is_complete": is_complete,
        "issues": issues,
        "problem_description": str(
            raw.get("problem_description")
            or _attachment_problem_description(issues, attachment_type)
        ),
        "confidence": _bounded_confidence(
            raw.get("confidence"), default=0.75 if is_complete else 0.55
        ),
    }


def _attachment_problem_description(issues: list[str], attachment_type: str) -> str:
    if not issues:
        return "附件内容基本完整。"
    if attachment_type == "cert":
        return "证书附件疑似只包含封面或首页，缺少正文、编号、结论、有效期或签章等完整内容。"
    if attachment_type == "report":
        return "报告附件疑似目录或正文页码不完整，无法证明报告内容完整。"
    return "附件内容不完整或不清晰，无法支持工单结论。"


def _build_evidence_summary(record: dict[str, Any], issues: list[dict[str, Any]]) -> dict[str, Any]:
    sample_issues = _sample_issues_covering_rules(issues, limit=8)
    target_group_ids = {
        metadata["issue_group_id"]
        for issue in issues
        if (
            metadata := issue_link_metadata(
                issue, working_order_code=record.get("working_order_code")
            )
        )
    }
    split_issues = [
        _issue_with_link_metadata(issue, record.get("working_order_code"))
        for issue in record.get("scoring_issues", [])
    ]
    if target_group_ids:
        split_issues = [
            issue for issue in split_issues if issue.get("issue_group_id") in target_group_ids
        ]
    value_abnormal_issues = [
        issue for issue in split_issues if issue.get("issue_component") == "value_abnormal"
    ]
    abnormal_fact_issues = [
        issue
        for issue in split_issues
        if issue.get("issue_component")
        in {"value_abnormal", "value_missing", "abnormal_fact", "data_suspect"}
    ]
    abnormal_explanation_issues = [
        issue
        for issue in split_issues
        if issue.get("issue_component") == "abnormal_explanation_issue"
    ]
    return {
        "audit_level": record.get("audit_level"),
        "issue_count": len(issues),
        "deterministic_issue_count": record.get("deterministic_issue_count", 0),
        "candidate_issue_count": record.get("candidate_issue_count", 0),
        "attachment_count": record.get("attachment_count", 0),
        "attachment_review_rules": record.get("attachment_review_rules", []),
        "workflow_steps": record.get("workflow_steps", []),
        "rf_tables": record.get("rf_tables", []),
        "matched_rules": sorted({issue.get("rule_id") for issue in issues}),
        "sample_issues": sample_issues,
        "abnormal_fact_issues": abnormal_fact_issues,
        "value_abnormal_issues": value_abnormal_issues,
        "abnormal_explanation_issues": abnormal_explanation_issues,
    }


def _issue_with_link_metadata(issue: dict[str, Any], working_order_code: Any) -> dict[str, Any]:
    metadata = issue_link_metadata(issue, working_order_code=working_order_code)
    return {**issue, **metadata} if metadata else dict(issue)


def _sample_issues_covering_rules(
    issues: list[dict[str, Any]], *, limit: int
) -> list[dict[str, Any]]:
    sample = list(issues[:limit])
    seen_rules = {issue.get("rule_id") for issue in sample}
    for issue in issues[limit:]:
        rule_id = issue.get("rule_id")
        if rule_id in seen_rules:
            continue
        sample.append(issue)
        seen_rules.add(rule_id)
    return sample


def _supported_final_rule_ids(semantic_focus: list[str], judgment: str) -> list[str]:
    if judgment != "confirmed_issue":
        return []
    return sorted(
        {rule_id for rule_id in semantic_focus if rule_id in GENERIC_REMARK_REVIEW_RULE_IDS}
    )


def _is_order_description_review(semantic_focus: list[str]) -> bool:
    return False


def _remark_review_from_order_description(review: dict[str, Any]) -> dict[str, Any]:
    is_sufficient = bool(review.get("is_sufficient"))
    return {
        "is_complete": is_sufficient,
        "has_cause": is_sufficient,
        "has_action": is_sufficient,
        "has_result": is_sufficient,
        "problem_description": review.get("problem_description")
        or "工单主表描述不足，缺少作业对象、作业类型或任务目的。",
        "confidence": review.get("confidence", 0.0),
        "remark": review.get("reason") or "",
    }


def _compose_review_text(
    order: dict[str, Any],
    details: list[dict[str, Any]],
    rf_forms: list[tuple[str, dict[str, Any]]],
) -> str:
    parts: list[str] = []
    for field in ["ORDERTITLE", "title", "ORDERCONTENT", "content"]:
        value = order.get(field)
        if value and str(value).strip():
            parts.append(str(value).strip())

    for detail in details[:20]:
        for field in ["SUBMITREMARK", "REMARK", "COMMENT", "CONTENT", "PROCESSREMARK"]:
            value = detail.get(field)
            if value and str(value).strip():
                parts.append(str(value).strip())
                break

    for table, form in rf_forms[:12]:
        for field in ["REMARK", "REMARKS", "CleaningRemark", "SUBMITREMARK"]:
            value = form.get(field)
            if value and str(value).strip():
                parts.append(f"{table}:{str(value).strip()}")
                break
        for field, value in form.items():
            if not _is_field_level_explanation_field(field):
                continue
            if value and str(value).strip() and str(value).strip() not in {"/", "-", "无"}:
                parts.append(f"{table}.{field}:{str(value).strip()}")

    return "\n".join(parts).strip()


def _is_field_level_explanation_field(field: Any) -> bool:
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
        "DESCRIPTION",
        "异常",
        "处理",
        "处置",
        "记录",
        "备注",
        "说明",
    )
    return upper.endswith("ROW") or any(token in upper for token in tokens)


def _first_present(record: dict[str, Any], fields: list[str]) -> Any:
    for field in fields:
        value = record.get(field)
        if value is not None and str(value).strip():
            return value
    return None


def _infer_attachment_type(filename: str, typecode: str) -> str:
    text = f"{filename} {typecode}".lower()
    if _contains_any(text, ["证书", "cert", "检定", "校准"]):
        return "cert"
    if _contains_any(text, ["曲线", "线性", "多点", "curve"]):
        return "curve"
    if _contains_any(text, ["照片", "图片", "现场", "photo", "image", "jpg", "jpeg", "png"]):
        return "photo"
    if _contains_any(text, ["报告", "record", "检查单", "维护单", "pdf"]):
        return "report"
    return "general"


def _judge_semantic_result(
    review_kind: str,
    remark_review: dict[str, Any],
    attachment_reviews: list[dict[str, Any]],
    task: dict[str, Any],
) -> tuple[str, str, float]:
    remark_complete = bool(remark_review.get("is_complete"))
    has_attachment_issue = any(not review.get("is_complete", True) for review in attachment_reviews)
    has_attachment_complete = bool(attachment_reviews) and not has_attachment_issue
    if review_kind == "remark_semantics":
        if _is_order_description_review(task.get("semantic_focus", [])):
            if remark_complete:
                return (
                    "cleared",
                    "工单主表描述虽较泛化，但结合工单类型、周期或RF表可支持任务识别。",
                    min(0.92, float(remark_review.get("confidence", 0.7)) + 0.1),
                )
            return (
                "confirmed_issue",
                "工单主表描述不足，缺少作业对象、作业类型或任务目的。",
                min(0.92, float(remark_review.get("confidence", 0.6)) + 0.15),
            )
        judgment_type = str(
            remark_review.get("judgment_type") or ("valid" if remark_complete else "unrelated")
        )
        if judgment_type == "valid":
            return (
                "cleared",
                "备注与当前异常相关且不与证据矛盾，可作为有效说明。",
                min(0.92, float(remark_review.get("confidence", 0.7)) + 0.1),
            )
        return (
            "confirmed_issue",
            _remark_judgment_problem_description(judgment_type),
            min(0.92, float(remark_review.get("confidence", 0.6)) + 0.15),
        )
    if review_kind == "attachment_visual":
        if has_attachment_complete:
            return "cleared", "附件内容未见明显缺陷。", 0.8
        if has_attachment_issue:
            return "confirmed_issue", "附件内容或命名显示存在复核疑点。", 0.78
        return "needs_followup", "附件未能完成有效复核。", 0.55

    if remark_complete and has_attachment_complete:
        return "cleared", "备注与附件均未见明显复核缺陷。", 0.85
    if not remark_complete and has_attachment_issue:
        return "confirmed_issue", "备注和附件均存在复核疑点。", 0.9
    if not remark_complete:
        return "confirmed_issue", "备注语义不完整，需要补充闭环说明。", 0.82
    if has_attachment_issue:
        return "confirmed_issue", "附件复核存在疑点。", 0.8
    return "needs_followup", "语义复核证据不足，需人工确认。", 0.6


def _build_reviewed_issue_list(
    task: dict[str, Any],
    remark_review: dict[str, Any],
    attachment_reviews: list[dict[str, Any]],
    judgment: str,
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    semantic_focus = task.get("semantic_focus", [])
    if remark_review and judgment != "cleared":
        is_attachment_issue = task.get("review_kind") == "attachment_issue_semantic"
        source_issue = task.get("source_issue")
        if not isinstance(source_issue, dict):
            source_issue = _first_focus_issue(task, str((semantic_focus or [""])[0]))
        evidence = _issue_evidence(source_issue)
        issues.append(
            {
                "kind": "attachment_issue" if is_attachment_issue else "remark",
                "focus": semantic_focus,
                "is_complete": remark_review.get("is_complete"),
                "confidence": remark_review.get("confidence"),
                "problem_description": remark_review.get("problem_description"),
                **(
                    {
                        "filename": evidence.get("filename")
                        or evidence.get("attachment_filename"),
                        "source": evidence.get("source")
                        or evidence.get("attachment_original_path"),
                    }
                    if is_attachment_issue
                    else {}
                ),
            }
        )
    for review in attachment_reviews:
        if review.get("is_complete", True):
            continue
        issues.append(
            {
                "kind": "attachment",
                "focus": semantic_focus,
                "filename": review.get("filename"),
                "source": review.get("source"),
                "issues": review.get("issues", []),
                "confidence": review.get("confidence"),
            }
        )
    return issues


def _summarize_semantic_review_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {"cleared": 0, "confirmed_issue": 0, "needs_followup": 0}
    focus_counts: dict[str, int] = {}
    for result in results:
        judgment = str(result.get("judgment") or "needs_followup")
        counts[judgment] = counts.get(judgment, 0) + 1
        for focus in result.get("semantic_focus", []):
            focus_counts[focus] = focus_counts.get(focus, 0) + 1
    return {
        "judgment_counts": counts,
        "focus_counts": dict(sorted(focus_counts.items(), key=lambda item: item[0])),
        "reviewed_order_count": len(results),
        "confirmed_issue_count": counts.get("confirmed_issue", 0),
        "needs_followup_count": counts.get("needs_followup", 0),
    }


def _group_details_by_order_code(records: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        code = record.get("WORKINGORDERCODE")
        if not code:
            continue
        grouped.setdefault(str(code), []).append(record)
    return grouped


def _group_rf_forms_by_order_code(
    rf_forms: dict[str, list[dict[str, Any]]],
) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    grouped: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for table, rows in rf_forms.items():
        for row in rows:
            code = row.get("WORKINGORDERCODE")
            if not code:
                continue
            grouped.setdefault(str(code), []).append((table, row))
    return grouped


def _confidence_hint(record: dict[str, Any], issues: list[dict[str, Any]]) -> float:
    score = 0.5
    if record.get("attachment_review_required"):
        score += 0.2
    if any(issue.get("rule_id", "").startswith("ATTACHMENT_") for issue in issues):
        score += 0.15
    if any(issue.get("severity") == "高" for issue in issues):
        score += 0.1
    return round(min(score, 0.95), 2)


def _ocr_provider_for_attachment_type(attachment_type: str) -> str:
    if attachment_type in {"cert", "report"}:
        return "document"
    if attachment_type == "table":
        return "table"
    return "general"


def _contains_any(text: str, keywords: list[str]) -> bool:
    lowered = text.lower()
    return any(str(keyword).lower() in lowered for keyword in keywords)


def _first_date_text(text: str) -> str:
    for pattern in SEMANTIC_PROFILES.get("date_patterns", []):
        match = re.search(pattern, text)
        if match:
            return match.group(0)
    return ""


def _extract_numeric_text(text: str) -> float | None:
    match = re.search(r"[-+]?\d+(?:\.\d+)?", text.replace(",", ""))
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _parse_numeric(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"[-+]?\d+(?:\.\d+)?", str(value).replace(",", ""))
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _format_number(value: float) -> str:
    if math.isfinite(value) and float(value).is_integer():
        return str(int(value))
    return f"{value:.6g}"


def _remark_problem_description(has_cause: bool, has_action: bool, has_result: bool) -> str:
    missing = []
    if not has_cause:
        missing.append("原因")
    if not has_action:
        missing.append("处置措施")
    if not has_result:
        missing.append("处理结果")
    if not missing:
        return "备注已覆盖原因、处置措施和处理结果。"
    return f"备注未说明{'、'.join(missing)}。"


REMARK_JUDGMENT_TYPES = {"missing", "placeholder", "unrelated", "contradictory", "valid"}
REMARK_PLACEHOLDERS = {"", "/", "-", "--", "无", "未填", "不适用", "无备注", "暂无"}


def _normalize_remark_judgment_type(
    raw: dict[str, Any],
    remark: str,
    reported_complete: bool,
) -> str:
    value = str(raw.get("judgment_type") or raw.get("remark_judgment") or "").strip().lower()
    if value in REMARK_JUDGMENT_TYPES:
        return value
    if not str(remark or "").strip():
        return "missing"
    if _is_placeholder_remark(remark):
        return "placeholder"
    if reported_complete:
        return "valid"
    problem = str(raw.get("problem_description") or "")
    if any(token in problem for token in ("矛盾", "冲突", "不一致")):
        return "contradictory"
    return "unrelated"


def _is_placeholder_remark(value: Any) -> bool:
    parts = [part.strip().lower() for part in str(value or "").splitlines() if part.strip()]
    return bool(parts) and all(re.sub(r"\s+", "", part) in REMARK_PLACEHOLDERS for part in parts)


def _remark_judgment_problem_description(judgment_type: str) -> str:
    return {
        "missing": "未填写与当前异常相关的说明。",
        "placeholder": "备注仅为占位内容，未提供有效说明。",
        "unrelated": "备注内容与当前异常无关，不能解释该异常。",
        "contradictory": "备注内容与当前异常证据矛盾。",
        "valid": "备注与当前异常相关且不与证据矛盾，可作为有效说明。",
    }.get(judgment_type, "备注未能有效说明当前异常。")


def _bounded_confidence(value: Any, *, default: float) -> float:
    try:
        score = float(value)
    except (TypeError, ValueError):
        score = default
    return round(min(max(score, 0.0), 0.99), 2)


def _cache_key(prefix: str, text: str, context: dict[str, Any] | None) -> str:
    payload = json.dumps(
        {"prefix": prefix, "text": text, "context": context or {}},
        ensure_ascii=False,
        sort_keys=True,
    )
    return sha1(payload.encode("utf-8")).hexdigest()


def _cache_store(key: str, value: dict[str, Any]) -> None:
    if len(_SEMANTIC_CACHE) >= _SEMANTIC_CACHE_LIMIT:
        _SEMANTIC_CACHE.pop(next(iter(_SEMANTIC_CACHE)))
    _SEMANTIC_CACHE[key] = dict(value)

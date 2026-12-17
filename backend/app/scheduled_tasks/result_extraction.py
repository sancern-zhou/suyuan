"""Deterministic extraction of structured task results.

Builds a :class:`TaskResult` from the execution record, the executor's
collected agent materials and (when history learning ran) the distilled case.
The distilled values win: the consolidation LLM already normalized
city/station/pollutant names and produced a short conclusion; everything else
falls back to event attributes and mechanical extraction from visuals,
tool-call media/attachments and the final agent response.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .models.event import TaskEvent
from .models.execution import TaskExecution
from .models.result import TaskResult

CONCLUSION_FIRST_LINE_MAX_CHARS = 200

_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg"}
_DOCUMENT_EXTENSIONS = {".docx", ".pdf", ".xlsx", ".xls", ".csv", ".pptx"}

_DOCUMENT_PATH_PATTERN = re.compile(
    r"(?:[A-Za-z]:)?[A-Za-z0-9_./\\~-]+\.(?:docx|pdf|xlsx?|csv|pptx)",
    re.IGNORECASE,
)

_REPORT_TOOL_NAMES = {"create_report_package"}

_DIMENSION_ATTRIBUTE_KEYS = {
    "city": ("city", "city_name"),
    "station_id": ("station_id",),
    "station_name": ("station_name", "station"),
    "pollutant": ("pollutant", "target_pollutant"),
}

_EVIDENCE_PATH_KEYS = (
    "evidence_package_path",
    "source_evidence_package_path",
    "evidence_path",
)

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}

# 指标只收标量且限量：结果行会整页返回给模型，嵌套结构或长文本会把它撑成
# 又一份需要翻页的产物。
METRICS_MAX_KEYS_PER_TOOL = 64
METRICS_MAX_KEY_CHARS = 64

# 哨兵：区分"指标值为 None"（未知，保留）与"不是标量"（丢弃）。
_UNSCALAR = object()


def _first_str(*values: Any) -> str | None:
    for value in values:
        if value is None or isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            value = str(value)
        if isinstance(value, str):
            text = value.strip()
            if text:
                return text
    return None


def _event_attributes(event: TaskEvent | None) -> dict[str, Any]:
    if event is None:
        return {}
    attributes = dict(event.attributes or {})
    payload = event.payload if isinstance(event.payload, dict) else {}
    merge_keys = {
        candidate
        for keys in _DIMENSION_ATTRIBUTE_KEYS.values()
        for candidate in keys
    } | set(_EVIDENCE_PATH_KEYS)
    for key in merge_keys:
        if attributes.get(key) in (None, "") and payload.get(key) is not None:
            attributes[key] = payload[key]
    return attributes


def _dimension_from_case(case: dict | None, field: str) -> str | None:
    if not isinstance(case, dict):
        return None
    return _first_str(case.get(field))


def _dimension_from_distilled(case: dict | None, field: str) -> str | None:
    if not isinstance(case, dict):
        return None
    distilled = case.get("distilled")
    if not isinstance(distilled, dict):
        return None
    values = distilled.get(field)
    if isinstance(values, list) and values:
        return _first_str(values[0])
    return None


def _dimension(
    case: dict | None,
    distilled_field: str,
    case_field: str,
    attributes: dict[str, Any],
    attribute_keys: tuple[str, ...],
) -> str | None:
    # Event attributes are produced by the deterministic workflow and are the
    # authoritative identity for stations; historical LLM summaries may carry
    # stale aliases or display suffixes.
    if case_field == "station_name":
        return (
            _first_str(*(attributes.get(key) for key in attribute_keys))
            or _dimension_from_distilled(case, distilled_field)
            or _dimension_from_case(case, case_field)
        )
    return (
        _dimension_from_distilled(case, distilled_field)
        or _dimension_from_case(case, case_field)
        or _first_str(*(attributes.get(key) for key in attribute_keys))
    )


def _extract_findings(case: dict | None) -> list[str]:
    if not isinstance(case, dict):
        return []
    distilled = case.get("distilled")
    if not isinstance(distilled, dict):
        return []
    findings = []
    for item in distilled.get("findings") or []:
        text = _first_str(item)
        if text:
            findings.append(text)
    return findings[:5]


def _extract_evidence_paths(
    case: dict | None,
    attributes: dict[str, Any],
    agent_result: dict | None,
) -> list[str]:
    candidates: list[Any] = [attributes.get(key) for key in _EVIDENCE_PATH_KEYS]

    trigger = (case or {}).get("trigger") or {}
    trigger_attributes = trigger.get("attributes")
    if isinstance(trigger_attributes, dict):
        candidates.extend(trigger_attributes.get(key) for key in _EVIDENCE_PATH_KEYS)

    for call in (agent_result or {}).get("tool_calls") or []:
        if not isinstance(call, dict):
            continue
        result = call.get("result")
        if not isinstance(result, dict):
            continue
        data = result.get("data") if isinstance(result.get("data"), dict) else result
        for key in _EVIDENCE_PATH_KEYS:
            candidates.append(data.get(key))

    paths: list[str] = []
    seen: set[str] = set()
    for value in candidates:
        text = _first_str(value)
        if not text:
            continue
        normalized = text.replace("\\", "/")
        if normalized in seen:
            continue
        seen.add(normalized)
        paths.append(normalized)
    return paths


def _first_nonempty_line(text: str) -> str | None:
    """回退结论只取首个非空行：提示词约束 agent 首行输出一句话业务结论。"""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:CONCLUSION_FIRST_LINE_MAX_CHARS]
    return None


def _extract_conclusion(execution: TaskExecution, case: dict | None) -> tuple[str | None, str]:
    case_conclusion = _first_str((case or {}).get("conclusion"))
    if case_conclusion:
        return case_conclusion, "distilled"
    distilled = (case or {}).get("distilled")
    if isinstance(distilled, dict):
        distilled_conclusion = _first_str(distilled.get("case_brief"))
        if distilled_conclusion:
            return distilled_conclusion, "distilled"
    case_summary = _first_str((case or {}).get("summary"))
    if case_summary:
        return case_summary, "summary"
    if execution.steps:
        response = _first_str(execution.steps[-1].agent_response)
        if response:
            first_line = _first_nonempty_line(response)
            if first_line:
                return first_line, "agent_response"
    return None, "none"


def _extract_broadcast_content(agent_result: dict | None) -> tuple[str | None, list[str]]:
    """Extract delivered broadcast text and images, excluding report documents."""
    result = agent_result or {}
    workflow = result.get("workflow_result") if isinstance(result.get("workflow_result"), dict) else {}
    message = _first_str(workflow.get("final_message"), result.get("broadcast_message"), result.get("final_message"))
    details = workflow.get("tool_call_details") if isinstance(workflow.get("tool_call_details"), dict) else {}
    candidates = details.get("media") or result.get("broadcast_media") or []
    images: list[str] = []
    seen: set[str] = set()
    for value in candidates:
        if not isinstance(value, str) or not value.strip():
            continue
        normalized = value.strip().replace("\\", "/")
        if Path(normalized).suffix.lower() not in _IMAGE_SUFFIXES or normalized in seen:
            continue
        seen.add(normalized)
        images.append(normalized)
    return message, images


def _iter_media_paths(agent_result: dict | None) -> list[str]:
    paths: list[str] = []
    for call in (agent_result or {}).get("tool_calls") or []:
        if not isinstance(call, dict):
            continue
        for value in (call.get("media") or call.get("attachments") or []):
            if isinstance(value, str) and value.strip():
                paths.append(value.strip())
    return paths


def _extract_image_paths(agent_result: dict | None, execution: TaskExecution) -> list[str]:
    paths: list[str] = []
    for visual in (agent_result or {}).get("visuals") or []:
        if isinstance(visual, dict):
            for key in ("local_path", "path", "file_path"):
                candidate = _first_str(visual.get(key))
                if candidate:
                    paths.append(candidate)
                    break
    paths.extend(_iter_media_paths(agent_result))

    result: list[str] = []
    seen: set[str] = set()
    for path in paths:
        normalized = path.replace("\\", "/")
        suffix = Path(normalized).suffix.lower()
        if suffix not in _IMAGE_EXTENSIONS or normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result



def declared_file_paths(result: Any) -> list[str]:
    """Read explicit resource locators; support historical nested declarations."""
    if not isinstance(result, dict):
        return []
    data = result.get('data') if isinstance(result.get('data'), dict) else {}
    resources = result.get('resources') or data.get('resources') or []
    paths = []
    for resource in resources:
        if not isinstance(resource, dict):
            continue
        locator = resource.get('locator') if isinstance(resource.get('locator'), dict) else {}
        path = locator.get('path') or resource.get('path')
        if isinstance(path, str) and path and path not in paths:
            paths.append(path)
    return paths

def _extract_document_paths(
    agent_result: dict | None,
    execution: TaskExecution,
) -> tuple[list[str], list[dict]]:
    paths: list[str] = []
    report_refs: list[dict] = []
    seen: set[str] = set()

    def _add_path(value: Any) -> None:
        if not isinstance(value, str) or not value.strip():
            return
        normalized = value.strip().replace("\\", "/")
        suffix = Path(normalized).suffix.lower()
        if suffix not in _DOCUMENT_EXTENSIONS or normalized in seen:
            return
        seen.add(normalized)
        paths.append(normalized)

    for call in (agent_result or {}).get("tool_calls") or []:
        if not isinstance(call, dict):
            continue
        result = call.get("result")
        data = result.get("data") if isinstance(result, dict) and isinstance(result.get("data"), dict) else {}
        for path in declared_file_paths(result):
            _add_path(path)
        report_id = _first_str(data.get("report_id"))
        if report_id and call.get("tool") in _REPORT_TOOL_NAMES:
            report_refs.append({
                "kind": "report",
                "ref": report_id,
                "title": _first_str(data.get("title") or data.get("report_title")) or report_id,
            })
        for key in ("file_path", "report_dir"):
            candidate = _first_str(data.get(key))
            if candidate:
                report_refs.append({"kind": "report_dir", "ref": candidate})

    for media_path in _iter_media_paths(agent_result):
        _add_path(media_path)

    if execution.steps:
        response = execution.steps[-1].agent_response or ""
        for match in _DOCUMENT_PATH_PATTERN.findall(response):
            _add_path(match)

    unique_report_refs: list[dict] = []
    seen_refs: set[tuple[str, str]] = set()
    for item in report_refs:
        key = (str(item.get("kind")), str(item.get("ref")))
        if key in seen_refs:
            continue
        seen_refs.add(key)
        unique_report_refs.append(item)

    return paths, unique_report_refs[:10]


def _scalar_metric(value: Any) -> Any:
    """指标值只保留可比较、可求和的标量；嵌套结构不是指标，时间统一成 ISO 文本。"""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return _UNSCALAR


def _extract_metrics(agent_result: dict | None) -> dict[str, Any]:
    """收集工具在返回体顶层声明的 ``metrics``，按工具名分组。

    约定：工具在返回体（或其 ``data``）顶层给出 ``metrics: {指标名: 标量}``，
    即视为本次执行的可聚合指标。同名工具多次调用以最后一次成功为准——重跑、
    复核的终态才是该次执行的结果。失败调用与未声明的工具不产生条目。
    """
    metrics: dict[str, Any] = {}
    for call in (agent_result or {}).get("tool_calls") or []:
        if not isinstance(call, dict) or call.get("success") is False:
            continue
        result = call.get("result")
        if not isinstance(result, dict):
            continue
        payload = result.get("data") if isinstance(result.get("data"), dict) else {}
        declared = result.get("metrics")
        if not isinstance(declared, dict):
            declared = payload.get("metrics")
        if not isinstance(declared, dict):
            continue
        tool_name = _first_str(call.get("tool")) or "unknown"
        cleaned: dict[str, Any] = {}
        for key, value in declared.items():
            scalar = _scalar_metric(value)
            if scalar is _UNSCALAR:
                continue
            cleaned[str(key)[:METRICS_MAX_KEY_CHARS]] = scalar
            if len(cleaned) >= METRICS_MAX_KEYS_PER_TOOL:
                break
        if cleaned:
            metrics[tool_name] = cleaned
    return metrics


def extract_task_result(
    execution: TaskExecution,
    event: TaskEvent | None,
    agent_result: dict | None,
    case: dict | None = None,
) -> TaskResult:
    """Build the structured result record for one finished execution."""
    case = case if isinstance(case, dict) else None
    attributes = _event_attributes(event)
    conclusion, conclusion_source = _extract_conclusion(execution, case)
    document_paths, report_refs = _extract_document_paths(agent_result, execution)
    broadcast_message, broadcast_image_paths = _extract_broadcast_content(agent_result)

    return TaskResult(
        execution_id=execution.execution_id,
        task_id=execution.task_id,
        task_name=execution.task_name,
        session_id=execution.session_id,
        status=execution.status.value,
        started_at=execution.started_at,
        completed_at=execution.completed_at,
        city=_dimension(case, "cities", "city", attributes, _DIMENSION_ATTRIBUTE_KEYS["city"]),
        station_id=_dimension(
            case, "stations", "station_id", attributes, _DIMENSION_ATTRIBUTE_KEYS["station_id"]
        ),
        station_name=_dimension(
            case, "stations", "station_name", attributes, _DIMENSION_ATTRIBUTE_KEYS["station_name"]
        ),
        pollutant=_dimension(
            case, "pollutants", "pollutant", attributes, _DIMENSION_ATTRIBUTE_KEYS["pollutant"]
        ),
        conclusion=conclusion,
        conclusion_source=conclusion_source,
        findings=_extract_findings(case),
        image_paths=_extract_image_paths(agent_result, execution),
        document_paths=document_paths,
        evidence_package_paths=_extract_evidence_paths(case, attributes, agent_result),
        report_refs=report_refs,
        broadcast_message=broadcast_message,
        broadcast_image_paths=broadcast_image_paths,
        trigger_type=execution.trigger_type,
        event_id=execution.event_id,
        event_type=execution.event_type,
        metrics=_extract_metrics(agent_result),
        extra={
            "case": case,
            "event_attributes": attributes,
        },
    )

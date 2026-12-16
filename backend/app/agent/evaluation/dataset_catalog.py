"""Evaluation dataset catalog and strict query-dataset import helpers.

The catalog only exposes datasets already stored in an authenticated
``EvaluationStore`` scope. It never indexes or copies artifacts; one scan lists
dataset IDs once, reads entries with bounded concurrency, and reports corrupt
entries explicitly instead of treating them as empty.
"""
from __future__ import annotations

import math
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.config.weather_targets import resolve_weather_city_target

from .query_eval import (
    FEEDBACK_VARIANTS,
    PURPOSE_ANSWER,
    PURPOSE_FEEDBACK,
    STAGE_ANSWER,
    STAGE_FEEDBACK,
    build_query_answer_dataset,
    build_query_feedback_dataset,
)
from .query_weather_replay import _ERA5_ROW_FIELDS, _source_key
from .store import EvaluationStore, _canonical_json, _digest
from .trace_dataset import PURPOSE as TRACE_DIAGNOSTIC_PURPOSE
from .trace_dataset import is_frozen_dataset

CATALOG_TYPES = ("diagnostic", "query_feedback", "query_answer")
CATALOG_SCAN_WORKERS = 4
PREVIEW_HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")

MAX_CASES = 20
MAX_PAYLOAD_BYTES = 256 * 1024
MAX_QUESTION_CHARS = 500
MAX_BASIS_CHARS = 500
MAX_SOURCE_REFS = 10
MAX_SOURCE_REF_CHARS = 200
MAX_CITY_CHARS = 80
MAX_FAILURE_CHARS = 300
MAX_SOURCE_ROWS = 2000
MAX_CASE_ROWS = 5000
MAX_SOURCES_PER_CASE = 20
MAX_SPAN_DAYS = 31
MAX_ANSWER_VARIANTS = 5
MAX_ANSWER_TEXT_CHARS = 4000
MAX_ANSWER_LABEL_CHARS = 40
MAX_STRUCTURED_DEPTH = 6
MAX_KEY_FIGURE_CHARS = 120

_ALLOWED_CASE_FIELDS = frozenset({
    "question", "params", "frozen_sources", "expected", "expected_basis",
    "verification", "source_refs", "answer_variants", "answer_source",
})
_ALLOWED_PARAM_FIELDS = frozenset({
    "data_type", "city", "cities", "lat", "lon", "start_time", "end_time",
})
_ALLOWED_SOURCE_FIELDS = frozenset({
    "data_type", "city", "lat", "lon", "start_time", "end_time",
    "rows", "failure", "data_source",
})
_ALLOWED_ROW_FIELDS = frozenset({"time", *_ERA5_ROW_FIELDS})
_ALLOWED_EXPECTED_FIELDS = frozenset({
    "status", "success", "kind", "record_count", "missing_cities",
    "key_figures", "statistic", "zero_field", "zero_value",
})
_ALLOWED_ANSWER_FIELDS = frozenset({"status", "scope", "key_figures"})
_ALLOWED_SCOPE_FIELDS = frozenset({"missing_cities", "date", "unit"})
_ALLOWED_FROZEN_DATA_SOURCES = frozenset({"era5_reanalysis"})
_POSSIBLE_KINDS = ("normal", "legal_empty", "statistical_zero", "partial", "source_failed")

_FORBIDDEN_TEXT = (
    (re.compile(r"(?i)\b(?:https?|ftp|file|ws|wss)://"), "不允许包含网络地址或文件 URL"),
    (re.compile(r"(?i)\b(?:javascript|data)\s*:"), "不允许包含脚本协议"),
    (re.compile(r"(?i)<\s*script\b|<\s*iframe\b|on(?:error|load|click)\s*="), "不允许包含脚本内容"),
    (re.compile(r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?key|private[_-]?key|authorization|bearer|credential)\b"),
     "不允许包含凭据或密钥字段内容"),
    (re.compile(r"(?i)(?:[A-Za-z]:\\|\\\\|/etc/|/proc/|/var/|\.\./|\.\.\\)"), "不允许包含文件路径"),
    (re.compile(r"(?i)\b(?:subprocess|os\.system|eval|exec)\s*\("), "不允许包含可执行脚本"),
    (re.compile(r"(?i)\bselect\b[\s\S]{0,40}\bfrom\b"), "不允许包含 SQL 或外部数据源配置"),
)


class DatasetCatalogNotFound(Exception):
    """Dataset is absent, in another scope, or not part of the catalog."""


class DatasetImportError(ValueError):
    """Query dataset preview/save input failed validation (HTTP 422)."""

    def __init__(self, errors: list[dict[str, str]], message: str = "问数样例校验失败"):
        super().__init__(message)
        self.message = message
        self.errors = errors


class DatasetPreviewConflict(Exception):
    """Sample content changed after preview (HTTP 409)."""


@dataclass
class _Errors:
    items: list[dict[str, str]] = field(default_factory=list)

    def add(self, field_path: str, message: str) -> None:
        self.items.append({"field": field_path, "message": message})

    def raise_if_any(self) -> None:
        if self.items:
            raise DatasetImportError(self.items)


def _short_text(value: Any, limit: int = MAX_SOURCE_REF_CHARS) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text[:limit]


def _dataset_stage(dataset: dict) -> tuple[str, str] | None:
    """Return ``(stage, source_type)`` for catalog-eligible datasets."""
    if is_frozen_dataset(dataset):
        if not isinstance(dataset.get("cases"), list) or not 1 <= len(dataset["cases"]) <= MAX_CASES:
            return None
        return "context_diagnostics", "frozen_diagnostic"
    purpose = dataset.get("purpose")
    if purpose not in (PURPOSE_FEEDBACK, PURPOSE_ANSWER):
        return None
    if dataset.get("schema_version") != 2 or dataset.get("target") != "task_result":
        return None
    stage = dataset.get("stage")
    expected_stage = STAGE_FEEDBACK if purpose == PURPOSE_FEEDBACK else STAGE_ANSWER
    if stage != expected_stage or not isinstance(dataset.get("cases"), list):
        return None
    if not 1 <= len(dataset["cases"]) <= MAX_CASES:
        return None
    if stage == STAGE_ANSWER:
        return stage, _query_answer_source_type(dataset)
    return stage, "query_feedback_offline"


def _available_versions(dataset: dict, stage: str) -> list[str]:
    cases = dataset.get("cases") or []
    if stage == STAGE_FEEDBACK:
        return list(FEEDBACK_VARIANTS)
    if stage == STAGE_ANSWER:
        variants: set[str] | None = None
        for case in cases:
            labels = case.get("answer_variants") if isinstance(case, dict) else None
            if not isinstance(labels, dict):
                return []
            current = {label for label in labels if isinstance(label, str) and label}
            variants = current if variants is None else variants & current
        return sorted(variants or set())
    # Frozen diagnostics expose the frozen diagnostic evaluator versions.
    versions = set()
    for case in cases:
        evaluator = case.get("diagnostic_evaluator") if isinstance(case, dict) else None
        if isinstance(evaluator, dict) and isinstance(evaluator.get("version"), str):
            versions.add(f"{evaluator.get('name', 'diagnostic')}@{evaluator['version']}")
    return sorted(versions)


def _query_answer_source_type(dataset: dict) -> str:
    sources = {
        case.get("answer_source") or "recorded"
        for case in dataset.get("cases") or [] if isinstance(case, dict)
    }
    if sources == {"synthetic"}:
        return "query_answer_synthetic"
    if sources == {"recorded"}:
        return "query_answer_recorded"
    if not sources:
        return "query_answer_recorded"
    return "query_answer_mixed"


def _catalog_summary(dataset_id: str, dataset: dict) -> dict | None:
    classified = _dataset_stage(dataset)
    if classified is None:
        return None
    stage, source_type = classified
    case_count = len(dataset["cases"])
    return {
        "dataset_id": dataset_id,
        "name": dataset.get("name") if isinstance(dataset.get("name"), str) else "",
        "purpose": dataset.get("purpose"),
        "stage": stage,
        "case_count": case_count,
        "available_versions": _available_versions(dataset, stage),
        "source_type": source_type,
    }


def _read_catalog_entry(store: EvaluationStore, dataset_id: str) -> tuple[dict | None, bool]:
    try:
        dataset = store.get("dataset", dataset_id)
    except (FileNotFoundError, ValueError, OSError):
        return None, True
    if not isinstance(dataset, dict):
        return None, True
    purpose = dataset.get("purpose")
    if purpose in (TRACE_DIAGNOSTIC_PURPOSE, PURPOSE_FEEDBACK, PURPOSE_ANSWER):
        summary = _catalog_summary(dataset_id, dataset)
        if summary is None:
            return None, True
        return summary, False
    return None, False


def _normalize_catalog_type(value: str | None) -> str | None:
    if value in (None, "", "all"):
        return None
    if value not in CATALOG_TYPES:
        raise ValueError("type 必须是 diagnostic、query_feedback、query_answer 或 all")
    return value


def _type_matches(summary: dict, type_filter: str | None) -> bool:
    if type_filter is None:
        return True
    if type_filter == "diagnostic":
        return summary["stage"] == "context_diagnostics"
    if type_filter == "query_feedback":
        return summary["stage"] == STAGE_FEEDBACK
    return summary["stage"] == STAGE_ANSWER


def list_dataset_catalog(store: EvaluationStore, *, type_filter: str | None = None,
                         query: str | None = None, offset: int = 0,
                         limit: int = 20) -> dict:
    """Scan the caller's dataset scope, filter, then paginate stably."""
    started = time.perf_counter()
    type_filter = _normalize_catalog_type(type_filter)
    needle = query.strip().lower() if isinstance(query, str) else ""
    if len(needle) > 128:
        raise ValueError("搜索词过长")
    offset = max(0, offset)
    limit = min(50, max(1, limit))
    dataset_ids = store.list_ids("dataset")
    summaries: list[dict] = []
    corrupt = 0
    if dataset_ids:
        workers = min(CATALOG_SCAN_WORKERS, len(dataset_ids))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = pool.map(lambda dataset_id: _read_catalog_entry(store, dataset_id), dataset_ids)
            for summary, is_corrupt in results:
                if is_corrupt:
                    corrupt += 1
                elif summary is not None and _type_matches(summary, type_filter):
                    summaries.append(summary)
    if needle:
        summaries = [
            item for item in summaries
            if needle in item["name"].lower() or item["dataset_id"].startswith(needle)
        ]
    # Stable catalog order: stage, then name, then content ID; never presented as creation time.
    summaries.sort(key=lambda item: (item["stage"], item["name"].casefold(), item["dataset_id"]))
    total = len(summaries)
    items = summaries[offset:offset + limit]
    elapsed = round(time.perf_counter() - started, 4)
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "items": items,
        "scanned": len(dataset_ids),
        "corrupt_count": corrupt,
        "scan_seconds": elapsed,
    }


def _sanitize_evidence_refs(case: dict, stage: str) -> list[str]:
    refs: list[str] = []
    if stage in (STAGE_FEEDBACK, STAGE_ANSWER):
        raw = case.get("source_refs")
        if isinstance(raw, list):
            for item in raw[:MAX_SOURCE_REFS]:
                if isinstance(item, str) and item.strip():
                    refs.append(item.strip()[:MAX_SOURCE_REF_CHARS])
        return refs
    # Frozen diagnostics keep trace references hashed so the summary stays desensitized.
    for key in ("session_id", "run_id"):
        value = _short_text(case.get(key), 160)
        if value:
            refs.append(f"{key}:{_digest(value.encode('utf-8'))[:16]}")
    return refs


def get_dataset_catalog_detail(store: EvaluationStore, dataset_id: str) -> dict:
    if not isinstance(dataset_id, str) or not dataset_id:
        raise DatasetCatalogNotFound("数据集不存在")
    try:
        dataset = store.get("dataset", dataset_id)
    except (FileNotFoundError, ValueError, OSError):
        raise DatasetCatalogNotFound("数据集不存在") from None
    if not isinstance(dataset, dict):
        raise DatasetCatalogNotFound("数据集不存在")
    summary = _catalog_summary(dataset_id, dataset)
    if summary is None:
        raise DatasetCatalogNotFound("数据集不存在")
    stage = summary["stage"]
    cases = []
    manual_count = 0
    for case in dataset["cases"]:
        if not isinstance(case, dict):
            raise DatasetCatalogNotFound("数据集内容损坏")
        case_id = case.get("id")
        if not isinstance(case_id, str) or not case_id:
            raise DatasetCatalogNotFound("数据集内容损坏")
        verification = "frozen_diagnostic" if stage == "context_diagnostics" else str(
            case.get("verification") or "deterministic")
        if stage == STAGE_ANSWER:
            # Open-text answers cannot be scored deterministically and need manual review.
            if any(isinstance(value, str) for value in (case.get("answer_variants") or {}).values()):
                verification = "manual"
        if verification == "manual":
            manual_count += 1
        cases.append({
            "case_id": case_id,
            "verification_status": verification,
            "evidence_refs": _sanitize_evidence_refs(case, stage),
        })
    return {
        **summary,
        "schema_version": dataset.get("schema_version"),
        "target": dataset.get("target"),
        "manual_review_count": manual_count,
        "cases": cases,
    }


# ---------------------------------------------------------------------------
# Strict query-dataset import validation (preview and save share this builder)
# ---------------------------------------------------------------------------

def _check_text(value: Any, field_path: str, errors: _Errors, *,
                max_length: int, allow_empty: bool = True) -> str | None:
    if value is None:
        if allow_empty:
            return None
        errors.add(field_path, "必填")
        return None
    if not isinstance(value, str):
        errors.add(field_path, "必须是字符串")
        return None
    if len(value) > max_length:
        errors.add(field_path, f"长度不能超过 {max_length} 个字符")
        return None
    if not allow_empty and not value.strip():
        errors.add(field_path, "不能为空")
        return None
    for pattern, message in _FORBIDDEN_TEXT:
        if pattern.search(value):
            errors.add(field_path, message)
            return None
    return value


def _check_number(value: Any, field_path: str, errors: _Errors, *,
                  low: float | None = None, high: float | None = None) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        errors.add(field_path, "必须是数字")
        return None
    if not math.isfinite(float(value)):
        errors.add(field_path, "必须是有限数字")
        return None
    if low is not None and float(value) < low:
        errors.add(field_path, f"不能小于 {low}")
        return None
    if high is not None and float(value) > high:
        errors.add(field_path, f"不能大于 {high}")
        return None
    return float(value)


def _parse_iso(value: Any, field_path: str, errors: _Errors) -> datetime | None:
    if not isinstance(value, str) or not value or len(value) > 64:
        errors.add(field_path, "时间格式须为 ISO 8601 字符串")
        return None
    for pattern, message in _FORBIDDEN_TEXT:
        if pattern.search(value):
            errors.add(field_path, message)
            return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        errors.add(field_path, "时间格式须为 ISO 8601")
        return None


def _validate_json_value(value: Any, field_path: str, errors: _Errors, depth: int = 0) -> None:
    if depth > MAX_STRUCTURED_DEPTH:
        errors.add(field_path, "嵌套层级过深")
        return
    if isinstance(value, str):
        _check_text(value, field_path, errors, max_length=MAX_ANSWER_TEXT_CHARS)
    elif isinstance(value, bool) or value is None:
        return
    elif isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            errors.add(field_path, "数值必须有限")
    elif isinstance(value, list):
        if len(value) > 50:
            errors.add(field_path, "列表元素不能超过 50 个")
            return
        for index, item in enumerate(value):
            _validate_json_value(item, f"{field_path}[{index}]", errors, depth + 1)
    elif isinstance(value, dict):
        if len(value) > 50:
            errors.add(field_path, "字段不能超过 50 个")
            return
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 80:
                errors.add(field_path, "对象键名无效或过长")
                continue
            for pattern, message in _FORBIDDEN_TEXT:
                if pattern.search(key):
                    errors.add(f"{field_path}.{key}", message)
                    continue
            _validate_json_value(item, f"{field_path}.{key}", errors, depth + 1)
    else:
        errors.add(field_path, "仅支持 JSON 基本类型")


def _validate_params(case: dict, path: str, errors: _Errors) -> dict | None:
    params = case.get("params")
    if not isinstance(params, dict) or not params:
        errors.add(f"{path}.params", "必须是非空对象")
        return None
    unknown = set(params) - _ALLOWED_PARAM_FIELDS
    if unknown:
        errors.add(f"{path}.params", f"包含不允许的字段：{', '.join(sorted(unknown))}")
        return None
    if params.get("data_type") != "era5":
        errors.add(f"{path}.params.data_type", "问数首版仅支持 era5 冻结输入")
        return None
    start = _parse_iso(params.get("start_time"), f"{path}.params.start_time", errors)
    end = _parse_iso(params.get("end_time"), f"{path}.params.end_time", errors)
    if start and end:
        if end < start:
            errors.add(f"{path}.params.end_time", "不能早于 start_time")
        elif end - start > timedelta(days=MAX_SPAN_DAYS):
            errors.add(f"{path}.params", f"时间跨度不能超过 {MAX_SPAN_DAYS} 天")
    if "city" in params:
        _check_text(params.get("city"), f"{path}.params.city", errors,
                    max_length=MAX_CITY_CHARS, allow_empty=False)
    if "cities" in params:
        cities = params.get("cities")
        if not isinstance(cities, list) or not cities or len(cities) > 20:
            errors.add(f"{path}.params.cities", "必须是 1–20 个城市名称的列表")
        else:
            for index, city in enumerate(cities):
                _check_text(city, f"{path}.params.cities[{index}]", errors,
                            max_length=MAX_CITY_CHARS, allow_empty=False)
    has_cities = bool(params.get("city")) or bool(params.get("cities"))
    if not has_cities:
        lat = _check_number(params.get("lat"), f"{path}.params.lat", errors, low=-90, high=90)
        lon = _check_number(params.get("lon"), f"{path}.params.lon", errors, low=-180, high=180)
        if lat is None or lon is None:
            errors.add(f"{path}.params", "必须提供 city/cities 或完整的 lat/lon")
            return None
    else:
        if "lat" in params:
            _check_number(params.get("lat"), f"{path}.params.lat", errors, low=-90, high=90)
        if "lon" in params:
            _check_number(params.get("lon"), f"{path}.params.lon", errors, low=-180, high=180)
    return params


def _requested_source_keys(params: dict, path: str, errors: _Errors) -> set[str] | None:
    if not isinstance(params, dict):
        return None
    data_type = params.get("data_type")
    start = params.get("start_time")
    end = params.get("end_time")
    try:
        start_dt = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
        end_dt = datetime.fromisoformat(str(end).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    points: list[tuple[float, float, str]] = []
    cities = []
    if params.get("city"):
        cities.append(params["city"])
    if isinstance(params.get("cities"), list):
        cities.extend(params["cities"])
    if cities:
        for city in cities:
            target = resolve_weather_city_target(str(city))
            if target is None or target.era5_point is None:
                errors.add(f"{path}.params", f"城市 {city} 不在离线回放支持的 ERA5 目标中")
                return None
            points.append((float(target.era5_lat), float(target.era5_lon), str(city)))
    else:
        try:
            points.append((float(params["lat"]), float(params["lon"]), "coordinate"))
        except (KeyError, TypeError, ValueError):
            errors.add(f"{path}.params", "缺少可解析的经纬度")
            return None
    keys = set()
    for lat, lon, _label in points:
        try:
            keys.add(_source_key(data_type, lat, lon, start_dt, end_dt))
        except (TypeError, ValueError):
            errors.add(f"{path}.params", "请求参数无法规范化")
            return None
    return keys


def _validate_source_rows(source: dict, path: str, errors: _Errors, start: datetime | None,
                          end: datetime | None) -> int:
    rows = source.get("rows")
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        errors.add(f"{path}.rows", "必须是列表")
        return 0
    if len(rows) > MAX_SOURCE_ROWS:
        errors.add(f"{path}.rows", f"行数不能超过 {MAX_SOURCE_ROWS}")
        return 0
    for index, row in enumerate(rows):
        row_path = f"{path}.rows[{index}]"
        if not isinstance(row, dict):
            errors.add(row_path, "必须是对象")
            continue
        unknown = set(row) - _ALLOWED_ROW_FIELDS
        if unknown:
            errors.add(row_path, f"包含不允许的字段：{', '.join(sorted(unknown))}")
            continue
        row_time = _parse_iso(row.get("time"), f"{row_path}.time", errors)
        if row_time and start and end:
            # Compare aware instants; keep naive timestamps as given only if both are naive.
            try:
                if (row_time.tzinfo is start.tzinfo or (row_time.tzinfo and start.tzinfo)):
                    if row_time < start or row_time > end:
                        errors.add(f"{row_path}.time", "数据行时间超出冻结源时间窗")
            except TypeError:
                pass
        for field_name, value in row.items():
            if field_name == "time":
                continue
            if field_name == "data_source":
                text = _check_text(value, f"{row_path}.data_source", errors, max_length=80)
                if text is not None and text not in _ALLOWED_FROZEN_DATA_SOURCES:
                    errors.add(f"{row_path}.data_source", "仅允许 era5_reanalysis 冻结数据源")
            elif value is not None:
                _check_number(value, f"{row_path}.{field_name}", errors)
    return len(rows)


def _validate_frozen_source_matches(params: dict, sources: list[dict], path: str,
                                    errors: _Errors) -> None:
    requested = _requested_source_keys(params, path, errors)
    if requested is None:
        return
    frozen_keys: set[str] = set()
    for index, source in enumerate(sources):
        try:
            frozen_keys.add(_source_key(
                source["data_type"], float(source["lat"]), float(source["lon"]),
                source["start_time"], source["end_time"]))
        except (KeyError, TypeError, ValueError):
            errors.add(f"{path}[{index}]", "冻结数据源请求键无法解析")
    if errors.items:
        return
    if frozen_keys != requested:
        missing = requested - frozen_keys
        extra = frozen_keys - requested
        details = []
        if missing:
            details.append(f"缺少 {len(missing)} 个请求键对应的冻结响应")
        if extra:
            details.append(f"包含 {len(extra)} 个与请求参数不匹配的冻结响应")
        errors.add(f"{path}.frozen_sources", "；".join(details) or "请求键与冻结响应不匹配")


def _validate_frozen_sources(case: dict, params: dict | None, path: str, errors: _Errors) -> int:
    sources = case.get("frozen_sources")
    if not isinstance(sources, list) or not sources:
        errors.add(f"{path}.frozen_sources", "必须是非空列表")
        return 0
    if len(sources) > MAX_SOURCES_PER_CASE:
        errors.add(f"{path}.frozen_sources", f"数据源不能超过 {MAX_SOURCES_PER_CASE} 个")
        return 0
    total_rows = 0
    parsed_sources: list[dict] = []
    for index, source in enumerate(sources):
        source_path = f"{path}.frozen_sources[{index}]"
        if not isinstance(source, dict):
            errors.add(source_path, "必须是对象")
            continue
        unknown = set(source) - _ALLOWED_SOURCE_FIELDS
        if unknown:
            errors.add(source_path, f"包含不允许的字段：{', '.join(sorted(unknown))}")
            continue
        if source.get("data_type") != "era5":
            errors.add(f"{source_path}.data_type", "仅允许 era5 冻结输入")
            continue
        _check_text(source.get("city"), f"{source_path}.city", errors,
                    max_length=MAX_CITY_CHARS, allow_empty=False)
        _check_number(source.get("lat"), f"{source_path}.lat", errors, low=-90, high=90)
        _check_number(source.get("lon"), f"{source_path}.lon", errors, low=-180, high=180)
        start = _parse_iso(source.get("start_time"), f"{source_path}.start_time", errors)
        end = _parse_iso(source.get("end_time"), f"{source_path}.end_time", errors)
        if start and end:
            if end < start:
                errors.add(f"{source_path}.end_time", "不能早于 start_time")
            elif end - start > timedelta(days=MAX_SPAN_DAYS):
                errors.add(source_path, f"时间跨度不能超过 {MAX_SPAN_DAYS} 天")
        data_source = source.get("data_source")
        if data_source is not None:
            text = _check_text(data_source, f"{source_path}.data_source", errors, max_length=80)
            if text is not None and text not in _ALLOWED_FROZEN_DATA_SOURCES:
                errors.add(f"{source_path}.data_source", "仅允许 era5_reanalysis 冻结数据源")
        failure = source.get("failure")
        if failure is not None:
            _check_text(failure, f"{source_path}.failure", errors, max_length=MAX_FAILURE_CHARS)
        rows = source.get("rows")
        if not isinstance(rows, list) and not isinstance(failure, str):
            errors.add(f"{source_path}", "缺少数据行或失败原因")
        if isinstance(rows, list):
            rows_count = _validate_source_rows(source, source_path, errors, start, end)
            total_rows += rows_count
        if len(source.get("failure") or "") and isinstance(rows, list) and rows:
            errors.add(f"{source_path}", "失败源不能同时提供数据行")
        parsed_sources.append(source)
    if total_rows > MAX_CASE_ROWS:
        errors.add(f"{path}.frozen_sources", f"单案例数据行不能超过 {MAX_CASE_ROWS}")
    if params is not None and parsed_sources:
        _validate_frozen_source_matches(params, parsed_sources, f"{path}.frozen_sources", errors)
    return total_rows


def _validate_expected(case: dict, path: str, errors: _Errors) -> dict | None:
    expected = case.get("expected")
    if not isinstance(expected, dict):
        errors.add(f"{path}.expected", "必须是对象")
        return None
    unknown = set(expected) - _ALLOWED_EXPECTED_FIELDS
    if unknown:
        errors.add(f"{path}.expected", f"包含不允许的字段：{', '.join(sorted(unknown))}")
        return None
    _check_text(expected.get("status"), f"{path}.expected.status", errors,
                max_length=40, allow_empty=False)
    if expected.get("kind") not in _POSSIBLE_KINDS:
        errors.add(f"{path}.expected.kind",
                   f"必须是 {'、'.join(_POSSIBLE_KINDS)} 之一")
    if "success" in expected and not isinstance(expected["success"], bool):
        errors.add(f"{path}.expected.success", "必须是布尔值")
    if "record_count" in expected:
        count = expected["record_count"]
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            errors.add(f"{path}.expected.record_count", "必须是非负整数")
    if "missing_cities" in expected:
        cities = expected["missing_cities"]
        if not isinstance(cities, list):
            errors.add(f"{path}.expected.missing_cities", "必须是城市名称列表")
        else:
            for index, city in enumerate(cities):
                _check_text(city, f"{path}.expected.missing_cities[{index}]", errors,
                            max_length=MAX_CITY_CHARS, allow_empty=False)
    if "key_figures" in expected:
        figures = expected["key_figures"]
        if not isinstance(figures, dict):
            errors.add(f"{path}.expected.key_figures", "必须是对象")
        else:
            for key, value in figures.items():
                if not isinstance(key, str) or len(key) > MAX_KEY_FIGURE_CHARS:
                    errors.add(f"{path}.expected.key_figures", "字段名无效或过长")
                elif not _check_text(key, f"{path}.expected.key_figures.{key}", errors, max_length=MAX_KEY_FIGURE_CHARS):
                    continue
                elif isinstance(value, str):
                    _check_text(value, f"{path}.expected.key_figures.{key}", errors,
                                max_length=MAX_KEY_FIGURE_CHARS)
                elif isinstance(value, bool) or value is None:
                    pass
                elif not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                    errors.add(f"{path}.expected.key_figures.{key}", "仅支持数字、布尔、文本或空值")
    if "statistic" in expected:
        statistic = expected["statistic"]
        if not isinstance(statistic, dict) or set(statistic) - {"field", "op", "threshold"}:
            errors.add(f"{path}.expected.statistic", "仅允许 field、op、threshold")
        else:
            _check_text(statistic.get("field"), f"{path}.expected.statistic.field", errors,
                        max_length=80, allow_empty=False)
            if statistic.get("op") not in (">", ">=", "<", "<="):
                errors.add(f"{path}.expected.statistic.op", "必须是 >、>=、< 或 <=")
            _check_number(statistic.get("threshold"), f"{path}.expected.statistic.threshold", errors)
    if "zero_value" in expected:
        zero = expected["zero_value"]
        if isinstance(zero, bool) or not isinstance(zero, (int, float)) or not math.isfinite(float(zero)):
            errors.add(f"{path}.expected.zero_value", "必须是有限数字")
    if "zero_field" in expected:
        _check_text(expected.get("zero_field"), f"{path}.expected.zero_field", errors, max_length=80)
    return expected


def _validate_answer_variants(case: dict, path: str, errors: _Errors) -> None:
    variants = case.get("answer_variants")
    if not isinstance(variants, dict) or not variants:
        errors.add(f"{path}.answer_variants", "回答数据集必须提供录制/合成回答变体")
        return
    if len(variants) > MAX_ANSWER_VARIANTS:
        errors.add(f"{path}.answer_variants", f"回答变体不能超过 {MAX_ANSWER_VARIANTS} 个")
        return
    for label, answer in variants.items():
        variant_path = f"{path}.answer_variants.{label}"
        if not isinstance(label, str) or not label or len(label) > MAX_ANSWER_LABEL_CHARS:
            errors.add(f"{path}.answer_variants", "变体标签必须为非空字符串且不超过 40 字符")
            continue
        for pattern, message in _FORBIDDEN_TEXT:
            if pattern.search(label):
                errors.add(variant_path, message)
                continue
        if isinstance(answer, str):
            _check_text(answer, variant_path, errors, max_length=MAX_ANSWER_TEXT_CHARS, allow_empty=False)
        elif isinstance(answer, dict):
            unknown = set(answer) - _ALLOWED_ANSWER_FIELDS
            if unknown:
                errors.add(variant_path, f"包含不允许的字段：{', '.join(sorted(unknown))}")
                continue
            _check_text(answer.get("status"), f"{variant_path}.status", errors,
                        max_length=40, allow_empty=False)
            scope = answer.get("scope")
            if scope is not None:
                if not isinstance(scope, dict) or set(scope) - _ALLOWED_SCOPE_FIELDS:
                    errors.add(f"{variant_path}.scope",
                               "仅允许 missing_cities、date、unit")
                else:
                    for key, value in scope.items():
                        if key == "missing_cities":
                            if not isinstance(value, list):
                                errors.add(f"{variant_path}.scope.missing_cities",
                                           "必须是城市名称列表")
                            else:
                                for city_index, city in enumerate(value):
                                    _check_text(city, f"{variant_path}.scope.missing_cities[{city_index}]",
                                                errors, max_length=MAX_CITY_CHARS, allow_empty=False)
                        else:
                            _check_text(value, f"{variant_path}.scope.{key}", errors, max_length=80)
            if "key_figures" in answer:
                if not isinstance(answer["key_figures"], dict):
                    errors.add(f"{variant_path}.key_figures", "必须是对象")
                else:
                    _validate_json_value(answer["key_figures"], f"{variant_path}.key_figures", errors)
        else:
            errors.add(variant_path, "回答必须是字符串或结构化对象")


def _validate_query_cases(stage: str, cases: Any, errors: _Errors) -> list[dict]:
    if not isinstance(cases, list):
        errors.add("cases", "必须是案例列表")
        return []
    if not 1 <= len(cases) <= MAX_CASES:
        errors.add("cases", f"案例数量须为 1–{MAX_CASES}")
        return []
    normalized: list[dict] = []
    for index, case in enumerate(cases):
        path = f"cases[{index}]"
        if not isinstance(case, dict):
            errors.add(path, "必须是对象")
            continue
        unknown = set(case) - _ALLOWED_CASE_FIELDS
        if unknown:
            errors.add(path, f"包含不允许的字段：{', '.join(sorted(unknown))}")
            continue
        _check_text(case.get("question"), f"{path}.question", errors,
                    max_length=MAX_QUESTION_CHARS, allow_empty=False)
        _check_text(case.get("expected_basis"), f"{path}.expected_basis", errors,
                    max_length=MAX_BASIS_CHARS, allow_empty=False)
        verification = case.get("verification", "deterministic")
        if verification not in ("deterministic", "manual"):
            errors.add(f"{path}.verification", "必须是 deterministic 或 manual")
        refs = case.get("source_refs", [])
        if not isinstance(refs, list) or len(refs) > MAX_SOURCE_REFS:
            errors.add(f"{path}.source_refs", f"必须是不超过 {MAX_SOURCE_REFS} 项的列表")
        else:
            for ref_index, ref in enumerate(refs):
                _check_text(ref, f"{path}.source_refs[{ref_index}]", errors,
                            max_length=MAX_SOURCE_REF_CHARS, allow_empty=False)
        params = _validate_params(case, path, errors)
        _validate_frozen_sources(case, params, path, errors)
        _validate_expected(case, path, errors)
        if stage == STAGE_ANSWER:
            source = case.get("answer_source")
            if source not in ("recorded", "synthetic"):
                errors.add(f"{path}.answer_source",
                           "回答案例必须显式标注 answer_source 为 recorded 或 synthetic")
            _validate_answer_variants(case, path, errors)
        elif "answer_variants" in case or "answer_source" in case:
            errors.add(path, "反馈数据集不应包含 answer_variants 或 answer_source")
        normalized.append(case)
    return normalized


def _effective_source_type(stage: str, cases: list[dict]) -> str:
    if stage == STAGE_FEEDBACK:
        return "query_feedback_offline"
    sources = {case.get("answer_source") for case in cases}
    if sources == {"synthetic"}:
        return "query_answer_synthetic"
    if sources == {"recorded"}:
        return "query_answer_recorded"
    return "query_answer_mixed"


def _available_versions_for_cases(stage: str, cases: list[dict]) -> list[str]:
    if stage == STAGE_FEEDBACK:
        return list(FEEDBACK_VARIANTS)
    labels: set[str] | None = None
    for case in cases:
        variants = case.get("answer_variants")
        current = set(variants) if isinstance(variants, dict) else set()
        labels = current if labels is None else labels & current
    return sorted(labels or set())


def _manual_review_count(stage: str, cases: list[dict]) -> int:
    count = 0
    for case in cases:
        if case.get("verification") == "manual":
            count += 1
            continue
        if stage == STAGE_ANSWER and any(
                isinstance(value, str) for value in (case.get("answer_variants") or {}).values()):
            count += 1
    return count


def _preview_summary(stage: str, dataset: dict, cases: list[dict]) -> dict:
    source_type = _effective_source_type(stage, cases)
    sources = Counter()
    if stage == STAGE_ANSWER:
        sources.update(case.get("answer_source") for case in cases)
    else:
        sources["offline_replay"] = len(cases)
    verification = Counter(case.get("verification", "deterministic") for case in cases)
    return {
        "stage": stage,
        "name": dataset.get("name"),
        "total": len(cases),
        "case_count": len(cases),
        "source_type": source_type,
        "sources": dict(sources),
        "verification": dict(verification),
        "pending_manual_count": _manual_review_count(stage, cases),
        "available_versions": _available_versions_for_cases(stage, cases),
        "errors": [],
    }


def build_query_dataset_preview(stage: str, name: Any, cases: Any) -> dict:
    """Validate and build a frozen query dataset without writing it."""
    errors = _Errors()
    if stage not in (STAGE_FEEDBACK, STAGE_ANSWER):
        errors.add("stage", "只支持 query_feedback 或 query_answer")
        errors.raise_if_any()
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
        errors.add("name", "数据集名称长度须为 1–80 个字符")
    try:
        payload_size = len(_canonical_json({"stage": stage, "name": name, "cases": cases}))
    except (TypeError, ValueError):
        payload_size = MAX_PAYLOAD_BYTES + 1
    if payload_size > MAX_PAYLOAD_BYTES:
        errors.add("cases", f"请求体不能超过 {MAX_PAYLOAD_BYTES // 1024}KB")
        errors.raise_if_any()
    normalized_cases = _validate_query_cases(stage, cases, errors)
    errors.raise_if_any()
    try:
        builder = build_query_feedback_dataset if stage == STAGE_FEEDBACK else build_query_answer_dataset
        dataset = builder(name, normalized_cases)
    except ValueError as exc:
        message = str(exc)
        if "完全重复" in message:
            message = "存在完全重复的案例（同问题、参数与冻结数据源）"
        errors.add("cases", message)
        errors.raise_if_any()
        raise AssertionError("unreachable")
    digest = _digest(_canonical_json(dataset))
    preview = _preview_summary(stage, dataset, dataset["cases"])
    return {"preview_hash": digest, "dataset": dataset, **preview}


def save_query_dataset(store: EvaluationStore, stage: str, name: Any, cases: Any,
                       preview_hash: Any) -> dict:
    if not isinstance(preview_hash, str) or not PREVIEW_HASH_PATTERN.fullmatch(preview_hash):
        raise DatasetImportError([{"field": "preview_hash", "message": "预览摘要必须是 64 位十六进制字符串"}])
    preview = build_query_dataset_preview(stage, name, cases)
    if preview["preview_hash"] != preview_hash:
        raise DatasetPreviewConflict("样例内容与预览摘要不一致，请重新预览后再保存")
    dataset_id = store.put("dataset", preview["dataset"])
    # Stored ID equals the content digest of the canonical dataset.
    assert dataset_id == preview["preview_hash"]
    return {"dataset_id": dataset_id, **{key: value for key, value in preview.items()
                                         if key not in ("preview_hash", "dataset")}}

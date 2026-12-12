"""Bound structured data before it enters the model context."""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, Iterable, List


INLINE_RECORD_LIMIT = 24
FIELD_SCHEMA_SCAN_LIMIT = 200
_RECORD_LIST_KEYS = ("data", "rows", "records", "resultData")
_PATH_KEYS = {
    "file_path",
    "file_paths",
    "report_file_path",
    "report_file_paths",
    "source_file_path",
    "source_file_paths",
}
_COUNT_KEYS = ("record_count", "count", "row_count", "total_count", "total_records", "original_count")


def _value_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def build_field_schema(records: Iterable[Any]) -> List[Dict[str, Any]]:
    """Describe the union of top-level fields without copying record values."""
    rows = records if isinstance(records, list) else list(records)
    field_order: List[str] = []
    stats: Dict[str, Dict[str, Any]] = {}

    for row in rows:
        if not isinstance(row, dict):
            continue
        for field, value in row.items():
            name = str(field)
            if name not in stats:
                field_order.append(name)
                stats[name] = {"present_count": 0, "null_count": 0, "types": Counter()}
            info = stats[name]
            info["present_count"] += 1
            value_type = _value_type(value)
            info["types"][value_type] += 1
            if value is None:
                info["null_count"] += 1

    schema: List[Dict[str, Any]] = []
    for name in field_order:
        info = stats[name]
        schema.append({
            "name": name,
            "types": list(info["types"].keys()),
            "present_count": info["present_count"],
            "null_count": info["null_count"],
        })
    return schema


def _head_tail_sample(records: List[Any]) -> List[Any]:
    head_count = INLINE_RECORD_LIMIT // 2
    tail_count = INLINE_RECORD_LIMIT - head_count
    return records[:head_count] + records[-tail_count:]


def _schema_sample(records: List[Any]) -> List[Any]:
    if len(records) <= FIELD_SCHEMA_SCAN_LIMIT:
        return records
    head_count = FIELD_SCHEMA_SCAN_LIMIT // 2
    tail_count = FIELD_SCHEMA_SCAN_LIMIT - head_count
    return records[:head_count] + records[-tail_count:]


def _has_file_path(value: Any) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _PATH_KEYS and item:
                return True
            if key in _RECORD_LIST_KEYS:
                continue
            if _has_file_path(item):
                return True
    elif isinstance(value, list):
        return any(_has_file_path(item) for item in value)
    return False


_DATA_FILE_SUFFIXES = (".json", ".jsonl", ".csv", ".parquet", ".xlsx", ".txt")


def _looks_like_data_path(value: Any) -> bool:
    """True for values that are plausibly readable file paths, not asset IDs."""
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or len(text) > 1024:
        return False
    if not (("/" in text) or ("\\" in text)):
        return False
    return text.lower().endswith(_DATA_FILE_SUFFIXES)


def _declared_record_count(result: Dict[str, Any], observed: int) -> int:
    candidates: List[int] = []
    for container in (result, result.get("metadata")):
        if not isinstance(container, dict):
            continue
        for key in _COUNT_KEYS:
            value = container.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= observed:
                candidates.append(value)
    return max(candidates, default=observed)


def _declares_incomplete_data(result: Dict[str, Any]) -> bool:
    metadata = result.get("metadata")
    containers = (result, metadata if isinstance(metadata, dict) else {})
    for container in containers:
        if container.get("data_complete") is False or container.get("truncated") is True:
            return True
        coverage = str(container.get("coverage_status") or "").lower()
        if coverage and coverage not in {"complete", "complete_no_file_path", "full"}:
            return True
    return False


def _is_directory_result(result: Dict[str, Any]) -> bool:
    """Directory/catalog pages are contract metadata, not row datasets."""
    return str(result.get("mode") or "").lower() in {
        "table_index", "table_directory", "directory", "catalog"
    }


def _is_supported_success(result: Any) -> bool:
    """Shape only successful dictionary results with record-list data."""
    if not isinstance(result, dict) or result.get("success") is not True:
        return False
    if str(result.get("status") or "").lower() in {"failed", "failure", "error"}:
        return False
    return not _is_directory_result(result)


def shape_data_result_for_context(result: Dict[str, Any]) -> Dict[str, Any]:
    """Apply the 24-record inline contract to supported successful results.

    Large lists are sampled only when the complete result has a file path. This
    prevents accidental data loss for tools that have not yet adopted the path
    contract. Existing upstream samples remain samples when their declared total
    (including legacy ``count``/``row_count`` fields) exceeds the observed rows.
    """
    if not _is_supported_success(result):
        return result

    containers: List[tuple[Dict[str, Any], str, List[Any]]] = []
    for key in _RECORD_LIST_KEYS:
        value = result.get(key)
        if isinstance(value, list):
            containers.append((result, key, value))

    data = result.get("data")
    if isinstance(data, dict):
        for key in _RECORD_LIST_KEYS[1:]:
            value = data.get(key)
            if isinstance(value, list):
                containers.append((data, key, value))

    containers = [
        (container, key, records)
        for container, key, records in containers
        if all(isinstance(row, dict) for row in records)
    ]
    if not containers:
        return result

    shaped = dict(result)
    shaped_metadata = dict(result.get("metadata") or {})
    if not shaped.get("file_path"):
        # Legacy SQL tools used data_id, and some wrappers nested the resource
        # handle in metadata. Each candidate is only adopted when it actually
        # looks like a filesystem path: legacy data_id values can be logical
        # asset handles (e.g. "chart_data:v1:abc"), which must not be presented
        # to the model as readable files.
        for candidate in (
            shaped.get("data_id"),
            shaped_metadata.get("file_path"),
            shaped_metadata.get("data_id"),
        ):
            if _looks_like_data_path(candidate):
                shaped["file_path"] = candidate
                break
    shaped["metadata"] = shaped_metadata
    if isinstance(data, dict):
        shaped_data = dict(data)
        shaped["data"] = shaped_data
        containers = [
            (shaped_data if container is data else shaped, key, records)
            for container, key, records in containers
        ]
    else:
        containers = [(shaped, key, records) for _, key, records in containers]

    has_path = _has_file_path(shaped)
    descriptions: List[Dict[str, Any]] = []
    for container, key, records in containers:
        observed = len(records)
        total = _declared_record_count(shaped, observed)
        declared_incomplete = _declares_incomplete_data(shaped)
        complete = total <= INLINE_RECORD_LIMIT and not declared_incomplete
        returned = observed
        strategy = "complete"
        if not complete and has_path and observed > INLINE_RECORD_LIMIT:
            container[key] = _head_tail_sample(records)
            returned = INLINE_RECORD_LIMIT
            strategy = "head_tail"
        elif not complete and has_path:
            strategy = "provided_sample"
        elif not complete:
            # Do not silently discard records when no durable full-data path exists.
            if observed == total and not declared_incomplete:
                complete = True
                strategy = "complete_no_file_path"
            else:
                strategy = "provided_sample_no_file_path"

        schema_records = _schema_sample(records)
        descriptions.append({
            "field": key,
            "data_complete": complete,
            "record_count": total,
            "returned_records": returned,
            "sample_strategy": strategy,
            "field_schema": build_field_schema(schema_records),
            "field_schema_scanned_records": len(schema_records),
        })

    primary = descriptions[0]
    shaped["data_complete"] = primary["data_complete"]
    shaped["record_count"] = primary["record_count"]
    shaped["returned_records"] = primary["returned_records"]
    shaped["sample_strategy"] = primary["sample_strategy"]
    structure = shaped.get("data_structure")
    if isinstance(structure, dict) and structure.get("record_contract") == "weather_hourly_v1":
        if primary["sample_strategy"] == "provided_sample" and structure.get("sample_strategy") == "head_tail":
            primary["sample_strategy"] = "head_tail"
            shaped["sample_strategy"] = "head_tail"
        shaped["data_structure"] = {
            **structure,
            **{key: primary[key] for key in ("data_complete", "record_count", "returned_records", "sample_strategy")},
            "file_root_type": "array" if has_path else None,
        }
    shaped["field_schema"] = primary["field_schema"]
    shaped_metadata["context_data"] = {
        "inline_record_limit": INLINE_RECORD_LIMIT,
        "datasets": descriptions,
    }
    return shaped


def persist_large_inline_data(
    result: Dict[str, Any],
    *,
    context: Any,
    tool_name: str,
) -> Dict[str, Any]:
    """Persist an unexternalized large top-level data list when context permits."""
    # 保持既有适用范围：任何工具的"成功 + 支持记录形态 + 无路径 + 非目录页"
    # 大列表都可自动外置；本次只收紧形态与成功判定，不缩窄工具范围。
    if (
        not _is_supported_success(result)
        or _has_file_path(result)
        or _is_directory_result(result)
    ):
        return result
    if any(isinstance(warning, dict) and warning.get("code") == "DATA_SAVE_FAILED"
           for warning in result.get("warnings", [])):
        return result
    records = result.get("data")
    if (
        not isinstance(records, list)
        or not records
        or not all(isinstance(row, dict) for row in records)
        or len(records) <= INLINE_RECORD_LIMIT
    ):
        return result
    if context is None or not hasattr(context, "save_data"):
        return result

    try:
        file_path = context.save_data(
            records,
            schema=f"{tool_name}_result",
            metadata={"source_tool": tool_name, "record_count": len(records)},
        )
        if not file_path:
            raise RuntimeError("save_data returned no resource path")
    except Exception as exc:
        persisted = dict(result)
        warnings = list(result.get("warnings") or [])
        warning = {
            "code": "DATA_SAVE_FAILED",
            "message": (
                "完整结果未能保存为会话资源；当前返回数据已保留，可能占用较多上下文。"
            ),
            "detail": f"{type(exc).__name__}: {exc}"[:300],
        }
        warnings.append(warning)
        persisted["warnings"] = warnings
        old_summary = str(result.get("summary") or "").strip()
        persisted["summary"] = (old_summary + "；" if old_summary else "") + warning["message"]
        return persisted

    persisted = dict(result)
    persisted["file_path"] = file_path
    metadata = dict(result.get("metadata") or {})
    metadata.setdefault("file_path", file_path)
    persisted["metadata"] = metadata
    return persisted


__all__ = [
    "FIELD_SCHEMA_SCAN_LIMIT",
    "INLINE_RECORD_LIMIT",
    "build_field_schema",
    "persist_large_inline_data",
    "shape_data_result_for_context",
]

"""Shared coverage diagnostics for exact string filters in SQL results.

The SQL tools only return row counts and data shape today. When a query filters a
dimension column with ``IN``/``=`` and only part of the requested values exist,
the result looks successful with fewer rows than requested. Agents then retry the
same SQL. This module turns that ambiguity into a deterministic result contract.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List


_IDENT = r'(?:"[^"]+"|`[^`]+`|\[[^\]]+\]|[A-Za-z_][\w$]*)'
_QUALIFIED_IDENT = rf"{_IDENT}(?:\s*\.\s*{_IDENT})*"
_WHERE_RE = re.compile(
    r"\bWHERE\b(.*?)(?=\bGROUP\s+BY\b|\bORDER\s+BY\b|\bHAVING\b|\bLIMIT\b|"
    r"\bUNION\b|\bEXCEPT\b|\bINTERSECT\b|;|$)",
    re.IGNORECASE | re.DOTALL,
)
_IN_RE = re.compile(
    rf"(?<![\w.])(?P<column>{_QUALIFIED_IDENT})\s+(?P<not>NOT\s+)?IN\s*\((?P<values>[^)]*)\)",
    re.IGNORECASE | re.DOTALL,
)
_EQ_RE = re.compile(
    rf"(?<![\w.])(?P<column>{_QUALIFIED_IDENT})\s*=\s*(?:N)?'(?P<value>(?:[^']|'')*)'",
    re.IGNORECASE,
)
_STRING_RE = re.compile(r"(?:N)?'((?:[^']|'')*)'", re.IGNORECASE)

_MAX_SUMMARY_VALUES = 8
_MAX_VALUE_CHARS = 40


@dataclass(frozen=True)
class FilterCoverage:
    column: str
    requested: List[str]
    matched: List[str]
    unmatched: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "column": self.column,
            "requested": list(self.requested),
            "matched": list(self.matched),
            "unmatched": list(self.unmatched),
        }


def _clean_identifier(raw: str) -> str:
    name = str(raw or "").strip()
    if "." in name:
        name = name.split(".")[-1].strip()
    return name.strip('`"[]')


def _where_clause(sql: str) -> str:
    match = _WHERE_RE.search(str(sql or ""))
    return match.group(1) if match else ""


def _quoted_in_values(raw_values: str) -> List[str]:
    quoted = [
        match.group(1).replace("''", "'")
        for match in _STRING_RE.finditer(str(raw_values or ""))
    ]
    if not quoted:
        return []
    remainder = _STRING_RE.sub("", str(raw_values or "")).replace(",", "").strip()
    if remainder:
        return []
    return [value for value in quoted if value != ""]


def extract_exact_filter_values(sql: str) -> Dict[str, List[str]]:
    """Return ``column -> requested exact values`` from simple WHERE predicates."""
    where = _where_clause(sql)
    if not where:
        return {}

    filters: Dict[str, List[str]] = {}
    for match in _IN_RE.finditer(where):
        if match.group("not"):
            continue
        column = _clean_identifier(match.group("column"))
        values = _quoted_in_values(match.group("values"))
        if column and values:
            filters.setdefault(column, []).extend(values)

    for match in _EQ_RE.finditer(where):
        column = _clean_identifier(match.group("column"))
        value = match.group("value").replace("''", "'")
        if column and value:
            filters.setdefault(column, []).append(value)

    return {
        column: list(dict.fromkeys(values))
        for column, values in filters.items()
        if values
    }


def build_filter_coverage(sql: str, rows: Any) -> List[FilterCoverage]:
    """Compare requested exact filter values with string values present in rows."""
    filters = extract_exact_filter_values(sql)
    if not filters or not isinstance(rows, list):
        return []

    row_dicts = [row for row in rows if isinstance(row, dict)]
    if not row_dicts:
        return []

    coverage: List[FilterCoverage] = []
    for column, requested in filters.items():
        returned_values = [
            row.get(column)
            for row in row_dicts
            if column in row and isinstance(row.get(column), str)
        ]
        if not returned_values:
            continue
        returned_by_casefold = {
            value.casefold(): value
            for value in returned_values
        }
        matched = [
            returned_by_casefold[value.casefold()]
            for value in requested
            if value.casefold() in returned_by_casefold
        ]
        unmatched = [
            value
            for value in requested
            if value.casefold() not in returned_by_casefold
        ]
        if unmatched:
            coverage.append(
                FilterCoverage(
                    column=column,
                    requested=list(requested),
                    matched=matched,
                    unmatched=unmatched,
                )
            )
    return coverage


def format_filter_coverage(coverage: List[FilterCoverage]) -> str:
    parts: List[str] = []
    for item in coverage:
        shown = [value[:_MAX_VALUE_CHARS] for value in item.unmatched[:_MAX_SUMMARY_VALUES]]
        remainder = len(item.unmatched) - len(shown)
        more = f" 等 {remainder} 个" if remainder > 0 else ""
        matched_text = (
            f"命中 {len(item.matched)} 个"
            if item.matched
            else "全部未命中"
        )
        parts.append(
            f"{item.column} 请求 {len(item.requested)} 个、{matched_text}；"
            f"未命中：{'、'.join(shown)}{more}"
        )
    if not parts:
        return ""
    return (
        " | 过滤值匹配：" + "；".join(parts)
        + "。结果仅包含已命中的过滤值，请勿原样重试；"
        "改用 LIKE/标准名称或先查维度目录确认可用值。"
    )


def augment_sql_result_with_filter_coverage(
    result: Any,
    sql: Any,
) -> Any:
    """Append filter coverage to a successful, non-externalized SQL result."""
    if not isinstance(result, dict) or not sql:
        return result
    if result.get("success") is not True:
        return result

    rows = result.get("data")
    if not isinstance(rows, list) or not rows:
        return result

    metadata = result.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    if metadata.get("externalized"):
        return result
    count = result.get("count")
    sample_count = result.get("sample_count")
    if (
        isinstance(count, int)
        and isinstance(sample_count, int)
        and sample_count < count
    ):
        return result

    coverage = build_filter_coverage(str(sql), rows)
    if not coverage:
        return result

    return {
        **result,
        "summary": f"{result.get('summary', '')}{format_filter_coverage(coverage)}",
        "metadata": {
            **metadata,
            "filter_coverage": [item.to_dict() for item in coverage],
        },
    }

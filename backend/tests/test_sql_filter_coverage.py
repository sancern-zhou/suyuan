"""Shared SQL exact-filter coverage diagnostics."""

from app.utils.sql_filter_coverage import (
    augment_sql_result_with_filter_coverage,
    build_filter_coverage,
    extract_exact_filter_values,
    format_filter_coverage,
)


SQL = """
SELECT PositionName, COUNT(*) AS n
FROM StationDay
WHERE Date >= '2026-01-01' AND Date <= '2026-11-13'
  AND PositionName IN ('许昌学院','开发区','芙蓉广场','新元大道996号','市一中','望田路111号')
GROUP BY PositionName
"""


def _rows():
    return [
        {"PositionName": "开发区", "n": 631},
        {"PositionName": "许昌学院", "n": 631},
        {"PositionName": "芙蓉广场", "n": 631},
        {"PositionName": "新元大道996号", "n": 631},
    ]


def test_extract_exact_filter_values_from_in_clause():
    filters = extract_exact_filter_values(SQL)

    assert filters["PositionName"] == [
        "许昌学院",
        "开发区",
        "芙蓉广场",
        "新元大道996号",
        "市一中",
        "望田路111号",
    ]


def test_extract_exact_filter_values_skips_not_in_and_like():
    sql = "SELECT * FROM t WHERE name NOT IN ('a','b') AND label LIKE 'x%'"

    assert extract_exact_filter_values(sql) == {}


def test_build_filter_coverage_reports_unmatched_values():
    coverage = build_filter_coverage(SQL, _rows())

    assert len(coverage) == 1
    item = coverage[0]
    assert item.column == "PositionName"
    assert item.matched == ["许昌学院", "开发区", "芙蓉广场", "新元大道996号"]
    assert item.unmatched == ["市一中", "望田路111号"]

    summary = format_filter_coverage(coverage)
    assert "PositionName 请求 6 个、命中 4 个" in summary
    assert "市一中" in summary
    assert "望田路111号" in summary
    assert "请勿原样重试" in summary


def test_augment_adds_structured_coverage_and_summary_suffix():
    result = {
        "success": True,
        "data": _rows(),
        "count": 4,
        "summary": "查询到 4 条记录。",
        "metadata": {"externalized": False},
    }

    augmented = augment_sql_result_with_filter_coverage(result, SQL)

    assert augmented["summary"].startswith("查询到 4 条记录。")
    assert "过滤值匹配" in augmented["summary"]
    assert augmented["metadata"]["filter_coverage"][0]["unmatched"] == [
        "市一中",
        "望田路111号",
    ]


def test_augment_skips_when_all_values_match():
    sql = "SELECT PositionName FROM StationDay WHERE PositionName IN ('开发区','许昌学院')"
    result = {"success": True, "data": _rows()[:2], "count": 2, "summary": "ok", "metadata": {}}

    assert augment_sql_result_with_filter_coverage(result, sql) == result


def test_augment_skips_externalized_sample_results():
    result = {
        "success": True,
        "data": _rows()[:2],
        "count": 100,
        "sample_count": 2,
        "summary": "查询到 100 条记录，返回样例 2 条。",
        "metadata": {"externalized": True},
    }

    assert augment_sql_result_with_filter_coverage(result, SQL) == result

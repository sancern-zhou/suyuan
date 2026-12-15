"""0 行查询的状态与空结果语义（execute_crawler_sql_query）。

背景：2026-12-10「对比禹州城区站点周边乡镇数据」会话里，禹州乡镇站早已离线，
12-07 之后按小时查询恒为 0 行；但工具把 0 行也报成 status=success，运行时又
把成功的空结果算作进展，导致 Agent 对相同条件重复查询 20+ 次才被熔断。
这里锁定两点契约：
1. 0 行结果 status="empty"，非 0 行 status="success"；
2. 标准结果经 tool_adapter 归一后仍保留 empty 状态（不被强制改回 success）。
"""

import pytest

from app.agent.tool_adapter import _standardize_tool_result
from app.tools.xuchang.execute_crawler_sql_query.tool import ExecuteCrawlerSQLQueryTool


def test_zero_row_result_is_marked_empty():
    tool = ExecuteCrawlerSQLQueryTool()

    result = tool._format_result(
        [], "SELECT Tsno FROM TownStationData WHERE 1=0", 100, None, tables=["TownStationData"]
    )

    assert result["status"] == "empty"
    assert result["success"] is True
    assert result["data"] == []
    assert result["count"] == 0


def test_non_zero_row_result_stays_success():
    tool = ExecuteCrawlerSQLQueryTool()

    result = tool._format_result(
        [{"Tsno": "411023101"}],
        "SELECT Tsno FROM TownStationData LIMIT 1",
        100,
        None,
        tables=["TownStationData"],
    )

    assert result["status"] == "success"
    assert result["success"] is True


def test_empty_status_survives_tool_adapter_standardization():
    tool = ExecuteCrawlerSQLQueryTool()
    formatted = tool._format_result(
        [], "SELECT Tsno FROM TownStationData WHERE 1=0", 100, None, tables=["TownStationData"]
    )

    standardized = _standardize_tool_result("execute_crawler_sql_query", formatted, 0.01)

    assert standardized["status"] == "empty"
    assert standardized["success"] is True


def test_default_and_explicit_limit_resolve_to_same_value():
    tool = ExecuteCrawlerSQLQueryTool()

    assert tool._resolve_limit(None) == 50
    assert tool._resolve_limit(50) == 50
    assert tool._sanitize_limit("SELECT 1", tool._resolve_limit(None)) == (
        "SELECT 1 LIMIT 50",
        None,
    )


def test_hit_limit_is_disclosed_without_claiming_confirmed_truncation():
    tool = ExecuteCrawlerSQLQueryTool()

    result = tool._format_result(
        [{"Tsno": "1"}, {"Tsno": "2"}],
        "SELECT Tsno FROM TownStationData LIMIT 2",
        2,
        None,
        tables=["TownStationData"],
    )

    assert result["status"] == "success"
    assert result["metadata"]["hit_limit"] is True
    assert result["metadata"]["result_is_likely_truncated"] is True
    assert "命中 LIMIT 2 行上限，可能还有更多记录" in result["summary"]


def test_below_limit_has_no_truncation_warning():
    tool = ExecuteCrawlerSQLQueryTool()

    result = tool._format_result(
        [{"Tsno": "1"}],
        "SELECT Tsno FROM TownStationData LIMIT 2",
        2,
        None,
        tables=["TownStationData"],
    )

    assert result["metadata"]["hit_limit"] is False
    assert "行上限" not in result["summary"]


class _CrawlerContext:
    def __init__(self, path="var/tmp/crawler.json", fail=False):
        self.path = path
        self.fail = fail
        self.saved = None

    def save_data(self, **kwargs):
        if self.fail:
            raise RuntimeError("disk full")
        self.saved = kwargs["data"]
        return self.path


def test_externalized_summary_includes_readable_reference():
    tool = ExecuteCrawlerSQLQueryTool()
    context = _CrawlerContext()
    rows = [{"Tsno": str(index)} for index in range(30)]

    result = tool._format_result(
        rows,
        "SELECT Tsno FROM TownStationData LIMIT 30",
        30,
        context,
        tables=["TownStationData"],
    )

    assert result["data_id"] == "var/tmp/crawler.json"
    assert result["metadata"]["externalized"] is True
    assert "var/tmp/crawler.json" in result["summary"]
    assert "load_data" in result["summary"]
    assert len(context.saved) == 30


def test_externalize_failure_does_not_silently_drop_notice():
    tool = ExecuteCrawlerSQLQueryTool()
    context = _CrawlerContext(fail=True)
    rows = [{"Tsno": str(index)} for index in range(30)]

    result = tool._format_result(
        rows,
        "SELECT Tsno FROM TownStationData LIMIT 30",
        30,
        context,
        tables=["TownStationData"],
    )

    assert len(result["data"]) == 30
    assert result["metadata"]["externalize_failed"] is True
    assert "落盘失败" in result["summary"]


@pytest.mark.asyncio
async def test_invalid_limit_is_rejected_with_legal_range():
    result = await ExecuteCrawlerSQLQueryTool().execute(
        sql="SELECT Tsno FROM TownStationData",
        limit=0,
    )

    assert result["status"] == "failed"
    assert "1~5000" in result["summary"]


@pytest.mark.asyncio
async def test_connection_error_uses_category_without_structure_hint(monkeypatch):
    tool = ExecuteCrawlerSQLQueryTool()

    async def fail_query(*_args, **_kwargs):
        raise RuntimeError("connect mysql://user:secret@10.0.0.6:3306/db failed")

    monkeypatch.setattr(tool, "_run_query", fail_query)
    result = await tool.execute(sql="SELECT Tsno FROM TownStationData")

    assert result["status"] == "failed"
    assert "10.0.0.6" not in result["summary"]
    assert "secret" not in result["summary"]
    assert "describe_table" not in result["summary"]
    assert "与表结构无关" in result["summary"]
    assert result["metadata"]["error_code"] == "execution_failed"


@pytest.mark.asyncio
async def test_column_error_keeps_real_column_hint(monkeypatch):
    tool = ExecuteCrawlerSQLQueryTool()

    async def fail_query(*_args, **_kwargs):
        raise RuntimeError("(1054, \"Unknown column 'DataTim' in 'field list'\")")

    monkeypatch.setattr(tool, "_run_query", fail_query)
    result = await tool.execute(sql="SELECT DataTim FROM SsfbCityHour")

    assert result["status"] == "failed"
    assert result["metadata"]["error_code"] == "column_error"
    assert "Unknown column" in result["summary"]
    assert "SsfbCityHour" in result["summary"]

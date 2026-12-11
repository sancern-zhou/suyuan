"""0 行查询的状态与空结果语义（execute_crawler_sql_query）。

背景：2026-12-10「对比禹州城区站点周边乡镇数据」会话里，禹州乡镇站早已离线，
12-07 之后按小时查询恒为 0 行；但工具把 0 行也报成 status=success，运行时又
把成功的空结果算作进展，导致 Agent 对相同条件重复查询 20+ 次才被熔断。
这里锁定两点契约：
1. 0 行结果 status="empty"，非 0 行 status="success"；
2. 标准结果经 tool_adapter 归一后仍保留 empty 状态（不被强制改回 success）。
"""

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

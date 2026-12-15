"""许昌企业运输管控平台 SQL 工具参数契约回归。"""

import pytest

from app.tools.xuchang.bigdata_sql_query.tool import ExecuteBigDataSQLQueryTool


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, -1, 1001, "bad"])
async def test_bigdata_sql_rejects_invalid_limit_with_bounds(limit):
    result = await ExecuteBigDataSQLQueryTool().execute(
        sql="SELECT TOP 1 qymc FROM Violation1",
        limit=limit,
    )

    assert result["status"] == "failed"
    assert result["success"] is False
    assert result["data"] is None
    assert "1~1000" in result["summary"]


def test_bigdata_sql_schema_limit_bounds():
    schema = ExecuteBigDataSQLQueryTool().get_function_schema()
    limit_schema = schema["parameters"]["properties"]["limit"]
    assert limit_schema["minimum"] == 1
    assert limit_schema["maximum"] == 1000

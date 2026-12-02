"""execute_crawler_sql_query 跨市同名区县硬校验：Ssfb* 按 County 过滤同名简称缺 City 直接拒绝。"""

import pytest

from app.tools.xuchang.execute_crawler_sql_query.tool import ExecuteCrawlerSQLQueryTool

IN_RANGE_ROWS = [
    {"DataTime": "2026-12-02T00:00:00", "City": "许昌市", "County": "示范区", "NO2": 33.0},
]


class _FakeDB:
    def __init__(self, *, user_rows=None):
        self.user_rows = user_rows if user_rows is not None else IN_RANGE_ROWS
        self.calls = []

    async def run(self, sql, parameters=None, tables=None):
        self.calls.append(sql)
        return self.user_rows


def _install(tool, **kwargs):
    db = _FakeDB(**kwargs)
    tool._run_query = db.run
    return db


@pytest.mark.asyncio
async def test_rejects_ambiguous_county_without_city():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)

    result = await tool.execute(
        sql=(
            "SELECT County, NO2 FROM SsfbCountyHour "
            "WHERE County IN ('示范区','城乡一体化示范区') ORDER BY County"
        )
    )

    assert result["success"] is False
    assert result["error_code"] == "ambiguous_county_missing_city"
    assert result["county_caliber"]["table"] == "SsfbCountyHour"
    assert set(result["county_caliber"]["ambiguous_counties"]) == {
        "示范区",
        "城乡一体化示范区",
    }
    assert "City" in result["summary"]
    assert "濮阳市" in result["summary"]
    assert "许昌示范区不存在'城乡一体化示范区'口径" in result["summary"]
    assert db.calls == []


@pytest.mark.asyncio
async def test_rejects_single_ambiguous_county_development_zone():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)

    result = await tool.execute(
        sql="SELECT County, NO2 FROM SsfbCountyDay WHERE County = '开发区'"
    )

    assert result["success"] is False
    assert result["county_caliber"]["ambiguous_counties"] == {
        "开发区": ["许昌市", "安阳市", "三门峡市", "驻马店市"]
    }
    assert db.calls == []


@pytest.mark.asyncio
async def test_allows_unique_county_without_city():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)

    result = await tool.execute(
        sql="SELECT County, NO2 FROM SsfbCountyDay WHERE County = '长葛市'"
    )

    assert result["success"] is True
    assert len(db.calls) == 1


@pytest.mark.asyncio
async def test_allows_ambiguous_county_with_city_filter():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)

    result = await tool.execute(
        sql=(
            "SELECT County, NO2 FROM SsfbCountyHour "
            "WHERE City = '许昌市' AND County = '示范区'"
        )
    )

    assert result["success"] is True
    assert len(db.calls) == 1


@pytest.mark.asyncio
async def test_allows_cross_city_compare_grouped_by_city():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)

    result = await tool.execute(
        sql=(
            "SELECT City, County, AVG(NO2) FROM SsfbCountyHour "
            "WHERE County = '示范区' GROUP BY City, County"
        )
    )

    assert result["success"] is True
    assert len(db.calls) == 1


@pytest.mark.asyncio
async def test_uses_exact_literal_match_not_substring():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)

    result = await tool.execute(
        sql=(
            "SELECT County, NO2 FROM SsfbCountyDay "
            "WHERE County = '城乡一体化示范区'"
        )
    )

    assert result["success"] is False
    assert set(result["county_caliber"]["ambiguous_counties"]) == {"城乡一体化示范区"}
    assert db.calls == []


@pytest.mark.asyncio
async def test_skips_guard_for_local_tables_and_multi_table_sql():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)

    local = await tool.execute(
        sql="SELECT StationName, NO2 FROM StationHour WHERE StationName = '示范区'"
    )
    assert local["success"] is True

    multi = await tool.execute(
        sql=(
            "SELECT a.County FROM SsfbCountyHour a JOIN CityHour b ON a.County = b.County "
            "WHERE a.County = '示范区'"
        )
    )
    assert multi["success"] is True
    assert len(db.calls) == 2

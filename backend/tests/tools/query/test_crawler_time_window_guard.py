"""execute_crawler_sql_query 时间窗口硬校验：越界日期直接拒绝，避免逐日空查。"""

from datetime import date

import pytest

from app.tools.xuchang.execute_crawler_sql_query import tool as crawler_tool
from app.tools.xuchang.execute_crawler_sql_query.tool import ExecuteCrawlerSQLQueryTool

COVERAGE = {"a": "2026-10-09T00:00:00", "b": "2026-11-29T00:00:00"}
IN_RANGE_ROWS = [
    {"DataTime": "2026-11-29T00:00:00", "County": "示范区", "AQI": 55},
]


@pytest.fixture(autouse=True)
def _reset_time_window_caches():
    crawler_tool._reset_time_window_caches()
    yield
    crawler_tool._reset_time_window_caches()


class _FakeDB:
    def __init__(
        self,
        *,
        coverage=COVERAGE,
        user_rows=None,
        fail_coverage=False,
        time_columns=("DataTime",),
    ):
        self.coverage = coverage
        self.user_rows = user_rows if user_rows is not None else IN_RANGE_ROWS
        self.fail_coverage = fail_coverage
        self.time_columns = time_columns
        self.calls = []

    async def run(self, sql, parameters=None, tables=None):
        self.calls.append(sql)
        if "information_schema.columns" in sql:
            return [{"c": column} for column in self.time_columns]
        if sql.lstrip().startswith("SELECT MIN("):
            if self.fail_coverage:
                raise RuntimeError("coverage probe unavailable")
            return [self.coverage] if self.coverage is not None else []
        return self.user_rows


def _install(tool, **kwargs):
    db = _FakeDB(**kwargs)
    tool._run_query = db.run
    return db


def _day_sql(day: str) -> str:
    return (
        "SELECT DataTime, County, AQI FROM SsfbCountyDay "
        f"WHERE City='许昌市' AND DataTime = '{day} 00:00:00' ORDER BY County"
    )


@pytest.mark.asyncio
async def test_rejects_date_before_coverage_and_skips_execution():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)

    result = await tool.execute(sql=_day_sql("2019-11-05"))

    assert result["success"] is False
    assert result["error_code"] == "time_window_out_of_range"
    time_range = result["time_range"]
    assert time_range["table"] == "SsfbCountyDay"
    assert time_range["column"] == "DataTime"
    assert time_range["coverage_start"] == "2026-10-09"
    assert time_range["coverage_end"] == "2026-11-29"
    assert time_range["requested_start"] == "2019-11-05"
    assert time_range["requested_end"] == "2019-11-05"
    assert time_range["suggested_date"] == "2026-10-09"
    assert "不要逐日回退试探" in result["summary"]
    assert not any("DataTime = '2019-11-05" in sql for sql in db.calls)


@pytest.mark.asyncio
async def test_rejects_date_after_coverage_with_latest_available_hint():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)

    result = await tool.execute(sql=_day_sql("2026-11-30"))

    assert result["success"] is False
    assert result["error_code"] == "time_window_out_of_range"
    assert result["time_range"]["suggested_date"] == "2026-11-29"
    assert "晚于" in result["summary"]
    assert not any("DataTime = '2026-11-30" in sql for sql in db.calls)


@pytest.mark.asyncio
async def test_allows_date_inside_coverage():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)

    result = await tool.execute(sql=_day_sql("2026-11-29"))

    assert result["success"] is True
    assert result["count"] == 1
    assert any("DataTime = '2026-11-29" in sql for sql in db.calls)


@pytest.mark.asyncio
async def test_allows_partially_overlapping_range():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)
    sql = (
        "SELECT DataTime, County, AQI FROM SsfbCountyDay "
        "WHERE DataTime >= '2019-01-01' AND DataTime <= '2026-11-01' LIMIT 50"
    )

    result = await tool.execute(sql=sql)

    assert result["success"] is True
    assert any("DataTime >= '2019-01-01'" in call for call in db.calls)


@pytest.mark.asyncio
async def test_skips_when_sql_does_not_reference_time_column():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)
    sql = "SELECT County FROM SsfbCountyDay WHERE County = '2019-11-05' LIMIT 5"

    result = await tool.execute(sql=sql)

    assert result["success"] is True
    assert any("County = '2019-11-05'" in call for call in db.calls)


@pytest.mark.asyncio
async def test_skips_multi_table_queries():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)
    sql = (
        "SELECT d.DataTime, d.County, h.AQI FROM SsfbCountyDay d "
        "JOIN SsfbCountyHour h ON d.County = h.County "
        "WHERE d.DataTime = '2019-11-05 00:00:00' LIMIT 20"
    )

    result = await tool.execute(sql=sql)

    assert result["success"] is True
    assert any("JOIN SsfbCountyHour" in call for call in db.calls)
    assert not any(sql.lstrip().startswith("SELECT MIN(") for sql in db.calls)


@pytest.mark.asyncio
async def test_probe_failure_fails_open_and_executes_query():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool, fail_coverage=True)

    result = await tool.execute(sql=_day_sql("2019-11-05"))

    assert result["success"] is True
    assert any("DataTime = '2019-11-05" in sql for sql in db.calls)


@pytest.mark.asyncio
async def test_coverage_probe_cached_across_queries():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)

    first = await tool.execute(sql=_day_sql("2019-11-05"))
    second = await tool.execute(sql=_day_sql("2019-11-04"))

    assert first["error_code"] == second["error_code"] == "time_window_out_of_range"
    assert sum(1 for sql in db.calls if sql.lstrip().startswith("SELECT MIN(")) == 1
    assert sum(1 for sql in db.calls if "information_schema.columns" in sql) == 1


@pytest.mark.asyncio
async def test_ignores_date_literals_far_from_time_column():
    tool = ExecuteCrawlerSQLQueryTool()
    db = _install(tool)
    padding = "x" * 200
    sql = (
        f"SELECT '2019-11-05' AS {padding}, County FROM SsfbCountyDay "
        "WHERE DataTime >= DATE_SUB(CURDATE(), INTERVAL 30 DAY) LIMIT 5"
    )

    result = await tool.execute(sql=sql)

    assert result["success"] is True
    assert any("DATE_SUB(CURDATE()" in call for call in db.calls)


def test_extract_date_literals_only_iso_dates():
    sql = (
        "WHERE DataTime >= '2019-11-05 00:00:00' AND DataTime <= '2026-11-29' "
        "AND County = '示范区' AND Note = '2026/11/30'"
    )

    assert crawler_tool._extract_date_literals(sql) == [
        date(2019, 11, 5),
        date(2026, 11, 29),
    ]


def test_extract_date_literals_can_filter_by_near_column():
    padding = "x" * 200
    sql = f"SELECT '2019-11-05' AS {padding} FROM SsfbCountyDay WHERE DataTime >= '2026-11-01'"

    assert crawler_tool._extract_date_literals(sql) == [
        date(2019, 11, 5),
        date(2026, 11, 1),
    ]
    assert crawler_tool._extract_date_literals(sql, near_column="DataTime") == [
        date(2026, 11, 1),
    ]

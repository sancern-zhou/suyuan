"""查询类工具失败结果契约：显式 failed、data=null、原因只给类别不透原始异常。

对应 backend/docs/query-tool-development.md 第 2、3 节。
"""

import json
from types import SimpleNamespace

import pyodbc
import pytest
from sqlalchemy.exc import OperationalError as SaOperationalError

from app.tools.query.execute_postgres_sql_query.tool import ExecutePostgresSQLQueryTool
from app.tools.query.execute_sql_query.tool import BaseSQLQueryTool
from app.tools.query.get_weather_data.tool import GetWeatherDataTool
from app.tools.query.query_failure import describe_query_failure

LEAKING_MESSAGE = 'password authentication failed for user "ops" PWD=secret-value'


def _sql_tool(validate_result):
    tool = BaseSQLQueryTool.__new__(BaseSQLQueryTool)
    tool.tool_name = "execute_sql_query"
    tool._table_types_cache = {}
    tool.allow_information_schema_sql = True
    tool.sql_validator = SimpleNamespace(
        extract_tables=lambda sql: ["dbo.station_info"],
        normalize_sql=lambda sql: sql,
        validate=lambda sql: validate_result,
        max_limit=1000,
    )
    tool._disallowed_table_hint = lambda sql: ""
    return tool


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (TimeoutError(LEAKING_MESSAGE), "查询超时"),
        (pyodbc.OperationalError("HYT00"), "查询超时"),
        (pyodbc.OperationalError("08001"), "连接数据源失败或连接中断"),
        (pyodbc.InterfaceError("IM002"), "连接数据源失败或连接中断"),
        (pyodbc.ProgrammingError("42S22"), "数据库拒绝了这条语句"),
        (
            SaOperationalError("SELECT 1", {}, Exception(LEAKING_MESSAGE)),
            "连接数据源失败或连接中断",
        ),
        (RuntimeError(LEAKING_MESSAGE), "处理查询时发生内部错误"),
    ],
)
def test_failure_reason_comes_from_exception_category(exc, reason):
    assert describe_query_failure(exc) == reason
    assert LEAKING_MESSAGE not in describe_query_failure(exc)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (pyodbc.OperationalError("08001"), "连接数据源失败或连接中断"),
        (RuntimeError(LEAKING_MESSAGE), "处理查询时发生内部错误"),
    ],
)
async def test_sqlserver_unclassified_failure_states_reason_without_raw_text(exc, reason):
    def failing(sql, database):
        raise exc

    tool = _sql_tool((True, ""))
    tool._execute_query = failing

    raw = await tool._execute_sql_query("SELECT Aqi FROM dbo.station_info", "XcAiDb", 100, None)

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert reason in raw["summary"]
    assert "无法确认是否有匹配记录" in raw["summary"]
    assert "password" not in raw["summary"]


@pytest.mark.asyncio
async def test_sqlserver_rejected_sql_is_failed_and_never_reported_as_zero_rows():
    executed = []
    tool = _sql_tool((False, "table not in whitelist"))
    tool._execute_query = lambda sql, database: executed.append(sql)

    raw = await tool._execute_sql_query("SELECT * FROM secret", "XcAiDb", 100, None)

    # 查询未执行：显式 failed，不能用空列表冒充“匹配 0 条”
    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert executed == []


@pytest.mark.asyncio
async def test_postgres_unclassified_failure_states_reason_without_raw_text(monkeypatch):
    tool = ExecutePostgresSQLQueryTool()

    async def failing(*args, **kwargs):
        raise SaOperationalError("SELECT id FROM permit_licenses", {}, Exception(LEAKING_MESSAGE))

    monkeypatch.setattr(tool, "_run_query", failing)

    raw = await tool._execute_sql("SELECT id FROM permit_licenses", 10, None)

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "连接数据源失败" in raw["summary"]
    assert "无法确认是否有匹配记录" in raw["summary"]
    assert "password" not in raw["summary"]


@pytest.mark.asyncio
async def test_postgres_rejected_sql_is_failed_with_null_data():
    raw = await ExecutePostgresSQLQueryTool()._execute_sql("SELECT * FROM users", 10, None)

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)


@pytest.mark.asyncio
async def test_weather_unclassified_failure_never_leaks_raw_exception(monkeypatch):
    tool = GetWeatherDataTool()
    # 本部署（广东）城市目录无南京市：城市需在当前目录内可解析，才能走到 _query_era5
    # 的异常路径（未解析城市走的是聚合层 failed，测不到未分类异常信封）
    async def failing(*args, **kwargs):
        raise RuntimeError(LEAKING_MESSAGE)

    monkeypatch.setattr(tool, "_query_era5", failing)
    monkeypatch.setattr(tool, "history", None)

    result = await tool.execute(
        context=None, data_type="era5", cities=["广州市"],
        start_time="2026-08-01T00:00:00", end_time="2026-08-01T23:59:59",
    )

    assert (result["status"], result["success"], result["data"]) == ("failed", False, None)
    assert "处理查询时发生内部错误" in result["summary"]
    assert "password" not in json.dumps(result, ensure_ascii=False, default=str)

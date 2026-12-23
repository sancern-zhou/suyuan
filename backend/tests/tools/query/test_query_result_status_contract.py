"""查询类工具五字段与状态语义回归（query-tool-development.md）。

覆盖：SQL 类工具的校验/执行失败分支显式返回 failed，不再依赖适配层推断；
零行返回 empty + success=True；上游成功但无数据不得报 failed。
"""

import pytest

from app.tools.query.execute_postgres_sql_query.tool import ExecutePostgresSQLQueryTool
from app.tools.query.execute_sql_query.tool import ExecuteSQLQueryTool
from app.tools.query.get_platform_weather_image.tool import (
    GetPlatformWeatherImageTool,
)
from app.tools.query.get_weather_forecast.tool import GetWeatherForecastTool
from app.tools.query.query_national_air_quality import tool_wrapper
from app.tools.xuchang.emission_inventory.tool import XuchangEmissionInventoryTool
from app.tools.xuchang.execute_crawler_sql_query.tool import ExecuteCrawlerSQLQueryTool


def _assert_result_contract(result, status, success):
    assert result["status"] == status
    assert result["success"] is success
    assert "metadata" in result
    assert result["summary"]


@pytest.mark.asyncio
async def test_postgres_validation_failure_is_explicit_failed():
    result = await ExecutePostgresSQLQueryTool().execute(sql="SELECT 1", describe_table="x")

    _assert_result_contract(result, "failed", False)
    assert result["data"] is None


def test_sqlserver_validation_failure_is_explicit_failed():
    tool = ExecuteSQLQueryTool.__new__(ExecuteSQLQueryTool)
    tool.tool_name = "execute_sql_query"
    tool.default_database = "XcAiDb"
    tool.allowed_databases = ["XcAiDb"]
    tool.sql_validator = type("V", (), {"ALLOWED_TABLES": []})()

    import asyncio

    result = asyncio.run(tool.execute(describe_table="x", sql="SELECT 1"))

    _assert_result_contract(result, "failed", False)
    assert result["data"] is None


@pytest.mark.asyncio
async def test_crawler_validation_failure_is_explicit_failed():
    result = await ExecuteCrawlerSQLQueryTool().execute(
        sql="SELECT 1", describe_table="TownStationData"
    )

    _assert_result_contract(result, "failed", False)
    assert result["data"] is None


def test_crawler_time_window_error_is_explicit_failed():
    from datetime import date

    result = ExecuteCrawlerSQLQueryTool._time_window_error(
        "TownStationData",
        "DataTime",
        date(2026, 1, 1),
        date(2026, 6, 1),
        date(2010, 1, 1),
        date(2010, 1, 2),
    )

    _assert_result_contract(result, "failed", False)
    assert result["data"] is None
    assert result["error_code"] == "time_window_out_of_range"


def test_crawler_ambiguous_county_error_is_explicit_failed():
    result = ExecuteCrawlerSQLQueryTool()._guard_county_caliber(
        "SELECT * FROM SsfbCountyHour WHERE County = '示范区'",
        ["SsfbCountyHour"],
    )

    assert result is not None
    _assert_result_contract(result, "failed", False)
    assert result["data"] is None


@pytest.mark.asyncio
async def test_national_province_empty_is_empty_not_failed(monkeypatch):
    class FakeClient:
        def query_province_data(self, **_kwargs):
            return []

    monkeypatch.setattr(
        "app.tools.query.query_national_air_quality.get_national_air_quality_tool",
        lambda: FakeClient(),
    )
    result = await tool_wrapper.QueryNationalProvinceAirQualityTool().execute(
        start_date="2026-10-01",
        end_date="2026-10-02",
    )

    _assert_result_contract(result, "empty", True)
    assert result["data"] == []
    assert result["metadata"]["total_count"] == 0


@pytest.mark.asyncio
async def test_weather_forecast_empty_keeps_success_true(monkeypatch):
    tool = GetWeatherForecastTool()

    async def fake_fetch(**_kwargs):
        return {"hourly": {"time": []}, "hourly_units": {}}

    monkeypatch.setattr(tool.client, "fetch_forecast", fake_fetch)
    result = await tool.execute(
        context=None,
        lat=34.0,
        lon=113.8,
        location_name="许昌",
        hourly=True,
        daily=False,
    )

    _assert_result_contract(result, "empty", True)
    assert result["data"] == []


def test_platform_weather_image_not_found_is_failed_with_error_code(monkeypatch):
    tool = GetPlatformWeatherImageTool()
    monkeypatch.setattr(tool, "_find_nmc_chart", lambda *args, **kwargs: None)
    monkeypatch.setattr(tool, "_nmc_available_dates", lambda *args, **kwargs: [])

    result = tool._execute_nmc_weather_chart(
        date="2010-01-01",
        time=None,
        download=False,
    )

    _assert_result_contract(result, "failed", False)
    assert result["data"] is None
    assert result["error_code"] == "CHART_NOT_CACHED"
    assert "无法回填历史日期" in result["summary"]


@pytest.mark.asyncio
async def test_emission_inventory_unavailable_is_failed():
    class BrokenRegistry:
        def load_dataset(self, *_args, **_kwargs):
            raise KeyError("inventory missing")

        def get_metadata(self, *_args, **_kwargs):
            raise KeyError("inventory missing")

    result = await XuchangEmissionInventoryTool(registry=BrokenRegistry()).execute()

    _assert_result_contract(result, "failed", False)
    assert result["data"] is None


@pytest.mark.asyncio
async def test_cube_catalog_and_bad_params_are_explicit():
    from app.tools.query.xuchang_cube_metrics.tool import XuchangCubeMetricsTool

    tool = XuchangCubeMetricsTool()
    catalog = await tool.execute(describe_cube="cubes")
    _assert_result_contract(catalog, "success", True)

    failed = await tool.execute(describe_cube="not_a_real_cube")
    _assert_result_contract(failed, "failed", False)
    assert failed["data"] is None

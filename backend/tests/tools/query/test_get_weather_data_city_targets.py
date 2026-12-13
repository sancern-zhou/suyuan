from datetime import datetime

import pytest

from app.config.weather_targets import (
    ERA5_CITY_HISTORY_FETCHER,
    get_observed_station_targets,
    iter_era5_city_targets,
    resolve_weather_city_target,
)
from app.tools.query.get_weather_data.tool import GetWeatherDataTool


def _tool_without_history_backfill() -> GetWeatherDataTool:
    """配置了城市历史补采的项目会先真实读库检查覆盖度；固定输入用例只验证城市聚合逻辑。"""
    tool = GetWeatherDataTool()
    tool.history = None
    return tool


def test_shared_catalog_resolves_city_alias_and_drives_fetch_targets():
    # 当前部署（广东）城市目录只维护 21 个地级市
    guangzhou = resolve_weather_city_target("广州")

    assert guangzhou is not None
    assert guangzhou.city == "广州市"
    assert (guangzhou.era5_lat, guangzhou.era5_lon) == (23.13, 113.26)
    assert guangzhou.observed_stations[0].provider == "NMC"

    main_fetch_cities = {
        target.city for target in iter_era5_city_targets(ERA5_CITY_HISTORY_FETCHER)
    }
    assert "广州市" in main_fetch_cities
    assert "佛山市" in main_fetch_cities
    assert len(get_observed_station_targets()) == 21



def test_weather_tool_schema_accepts_single_and_multiple_cities():
    properties = GetWeatherDataTool().function_schema["parameters"]["properties"]

    assert properties["city"]["type"] == "string"
    assert properties["cities"]["type"] == "array"


@pytest.mark.asyncio
async def test_era5_city_query_uses_shared_catalog_and_reports_partial_result(monkeypatch):
    tool = _tool_without_history_backfill()
    calls = []

    async def fake_query_era5(context, lat, lon, start_time, end_time, city=None):
        calls.append((lat, lon, city))
        return {
            "status": "success",
            "data": [{"timestamp": start_time.isoformat(), "temperature": 20.0}],
            "metadata": {
                "lat": round(lat * 4) / 4,
                "lon": round(lon * 4) / 4,
            },
        }

    monkeypatch.setattr(tool, "_query_era5", fake_query_era5)

    result = await tool.execute(
        context=None,
        data_type="era5",
        cities=["广州", "不存在市"],
        start_time="2026-08-01T00:00:00",
        end_time="2026-08-01T23:59:59",
    )

    assert calls == [(23.13, 113.26, "广州市")]
    assert result["status"] == "partial"
    assert result["success"] is True
    assert result["data"][0]["city"] == "广州市"
    assert result["metadata"]["resolved_cities"] == ["广州市"]
    assert result["metadata"]["unresolved_cities"] == ["不存在市"]
    assert result["metadata"]["targets"][0]["grid_lat"] == 23.25
    assert result["metadata"]["targets"][0]["grid_lon"] == 113.25


@pytest.mark.asyncio
async def test_era5_city_query_distinguishes_empty_and_failed_cities(monkeypatch):
    tool = _tool_without_history_backfill()

    # 广东城市目录无南京/苏州，按当前部署目录换成广州（零行）/ 佛山（失败）
    async def fake_query_era5(context, lat, lon, start_time, end_time, city=None):
        return {"status": "empty", "data": []} if city == "广州市" else {"status": "failed"}

    monkeypatch.setattr(tool, "_query_era5", fake_query_era5)
    result = await tool.execute(
        context=None, data_type="era5", cities=["广州", "佛山"],
        start_time="2026-08-01T00:00:00", end_time="2026-08-01T23:59:59",
    )

    assert (result["status"], result["success"]) == ("partial", True)
    assert result["metadata"]["no_data_cities"] == ["广州市"]
    assert result["metadata"]["incomplete_cities"] == ["佛山市"]

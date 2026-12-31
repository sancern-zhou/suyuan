"""广东结构化取数：真实客户端编码，模拟传输层，不访问平台。"""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from app.services.gd_suncere_api_client import GDSuncereAPIClient, observation_endpoint
from app.tools.query.query_gd_suncere import tool as gd, tool_wrapper as wrappers
from app.tools.query.query_gd_suncere.observations import normalize, select_hour_type
from app.tools.query.query_gd_suncere.time_grid import check_grid
from app.utils.data_standardizer import get_data_standardizer

DAY = "2025-01-02"
HOUR = DAY + " 00:00:00"


def row(code="440100", stamp=HOUR, source=1):
    return dict(code=code, name="甲", timePoint=stamp, dataType=source,
                no2=0, no2_Mark="A", co=0.4, so2=5, pM2_5=17, pm10=20,
                o3=9, o3_8H=10, aqi=23, temperature=-99)


def test_grid_counts_slots_across_objects_and_leap_day():
    grid = check_grid(["01", "02"], [("01", "2024-02-29"), ("01", "2024-02-29T08:00"),
                      ("03", "2024-02-28"), ("01", "bad")], "2024-02-28", "2024-03-01", False)
    assert grid == dict(expected_slots=6, observed_slots=1, missing_by_code={"01": 2, "02": 3},
                        duplicate_count=1, unexpected_count=1, invalid_count=1)


@pytest.mark.parametrize("end", ["2025-01-01", "2025-01-02T01:20", "invalid", HOUR+"Z"])
def test_invalid_hour_bounds(end):
    with pytest.raises(ValueError):
        select_hour_type(HOUR, end, 1, "structured")


def test_boundary_requires_explicit_hour_source():
    first = (date.today() - timedelta(days=4)).isoformat()
    last = (date.today() - timedelta(days=3)).isoformat()
    assert select_hour_type(first, first, None, "structured") == 1
    assert select_hour_type(last, last, None, "structured") == 0
    assert select_hour_type(first, last, 0, "structured") == 0
    with pytest.raises(ValueError):
        select_hour_type(first, last, None, "structured")


@pytest.mark.parametrize("fmt,source,ns", [("other", 1, 1), ("structured", 14, 1),
                                           ("structured", False, 1), ("structured", 1, 9)])
def test_reject_bad_policy(fmt, source, ns):
    with pytest.raises(ValueError):
        observation_endpoint("CityDay", fmt, source, ns)


@pytest.fixture
def capture(monkeypatch):
    calls, saved = [], []
    client = object.__new__(GDSuncereAPIClient)
    def request(endpoint, params, method, **kwargs):
        calls.append((endpoint, method, dict(params)))
        code = "1001A" if "Station" in endpoint else "440100001" if "District" in endpoint else "440100"
        rows = [row(code)]
        return dict(success=True, result=dict(items=rows, totalCount=1) if "Paged" in endpoint else rows)
    monkeypatch.setattr(client, "_make_request", request)
    monkeypatch.setattr(gd, "get_gd_suncere_api_client", lambda: client)
    def save_data(data, **kwargs):
        saved.append(data)
        return "sessions/test/data.json"
    manager = SimpleNamespace(save_data=save_data)
    monkeypatch.setattr(gd.GeoMappingResolver, "_get_full_station_code_map", lambda: {"甲站": "1001A"})
    return calls, saved, SimpleNamespace(save_data=save_data, data_manager=manager), client


@pytest.mark.asyncio
@pytest.mark.parametrize("dataset,tool,scope", [
    ("CityDay", wrappers.QueryGDSuncereCityDayTool, {"cities": ["广州"]}),
    ("CityHour", wrappers.QueryGDSuncereCityHourTool, {"cities": ["广州"]}),
    ("StationDay", wrappers.QueryGDSuncereStationDayTool, {"stations": ["1001A"]}),
    ("StationHour", wrappers.QueryGDSuncereStationHourTool, {"stations": ["1001A"]}),
    ("DistrictDay", wrappers.QueryGDSuncereDistrictDayTool, {"district_codes": ["440100001"]}),
])
async def test_registered_wrapper_to_wire(capture, dataset, tool, scope):
    calls, saved, ctx, _ = capture
    times = dict(start_date=DAY, end_date=DAY) if dataset in ("StationDay", "CityDay") else dict(start_time=HOUR, end_time=HOUR)
    result = await tool().execute(context=ctx, **times, **scope, response_format="structured", data_type=1, ns_type=1)
    assert len(calls) == 1, result.get("summary")
    route, method, payload = calls[0]
    suffix = "PagedListAsync" if dataset == "DistrictDay" else "ListAsync"
    assert route.endswith(f"/DAT{dataset}/GetDAT{dataset}{suffix}")
    assert method == ("POST" if "Station" in dataset else "GET")
    assert payload["dataType"] == payload["nsType"] == 1
    assert result["status"] == "success", result.get("summary")
    assert result["metadata"]["quality"]["coverage"]["observed_slots"] == 1
    assert result["metadata"]["response_format"] == "structured"
    item = result["data"][0]
    assert item["measurements"]["NO2"] == 0 and item["quality_marks"]["NO2"] == "A"
    assert item["measurements"]["CO"] == 0.4 and item["data_type"] == 1
    assert saved and saved[0][0]["measurements"]["NO2"] == 0


@pytest.mark.parametrize("changes", [{"dataType": 0}, {"code": "other"}, {"timePoint": "bad"},
                                     {"dataType": None}, {"timePoint": "2025-01-03"}])
def test_refuse_conflicting_rows(changes):
    with pytest.raises(ValueError):
        normalize([{**row(), **changes}], get_data_standardizer(), "city", expected=["440100"],
                  window=(DAY, DAY), response_format="structured", data_type=1)


def test_coverage_and_pagination():
    record = row()
    del record["so2"]
    _, quality, note = normalize([record, record], get_data_standardizer(), "station",
        expected=["440100", "002"], window=(HOUR, DAY+" 02:00"), hourly=True,
        response_format="structured", data_type=1)
    assert quality["coverage"]["expected_slots"] == 6
    assert quality["coverage"]["missing_by_code"] == {"440100": 2, "002": 3}
    assert "SO2" in note and "重复" in note and "002" in note
    _, quality, note = normalize([row()], get_data_standardizer(), "district", page=(0, 2),
        expected=["440100", "002"], window=(DAY, DAY), response_format="structured", data_type=1)
    assert "当前页" in note and "missing_codes" not in quality


def test_no_display_retry_or_save_on_mismatch(capture, monkeypatch):
    calls, saved, ctx, client = capture
    def request(endpoint, *args, **kwargs):
        calls.append(endpoint)
        return {"success": True, "result": [row(source=0)]}
    monkeypatch.setattr(client, "_make_request", request)
    result = gd.execute_query_gd_suncere_city_day(["广州"], DAY, DAY, ctx, data_type=1,
                                                 response_format="structured")
    assert result["status"] == "failed" and not saved and len(calls) == 1
    assert "Display" not in calls[0]


@pytest.mark.parametrize("failure", [{"success": False, "msg": "forbidden"},
                                      {"success": True, "result": None},
                                      {"success": True, "result": [dict(row(), no2="20(A)")]}])
def test_denied_or_wrong_shape_fails_closed(capture, monkeypatch, failure):
    calls, saved, ctx, client = capture
    def request(endpoint, *args, **kwargs):
        calls.append(endpoint)
        return failure
    monkeypatch.setattr(client, "_make_request", request)
    result = gd.execute_query_gd_suncere_city_day(["广州"], DAY, DAY, ctx, data_type=1,
                                                 response_format="structured")
    assert result["status"] == "failed" and result["data"] is None
    assert not saved and len(calls) == 1 and "Display" not in calls[0]


@pytest.mark.parametrize("partial", [False, True])
def test_daily_source_segments(capture, monkeypatch, partial):
    calls, saved, ctx, client = capture
    first = (date.today() - timedelta(days=4)).isoformat()
    last = (date.today() - timedelta(days=3)).isoformat()
    def request(endpoint, params, **kwargs):
        source = dict(params)["dataType"]
        calls.append(source)
        if partial and source == 0:
            raise TimeoutError()
        return {"success": True, "result": [row(stamp=first if source else last, source=source)]}
    monkeypatch.setattr(client, "_make_request", request)
    result = gd.execute_query_gd_suncere_city_day(["广州"], first, last, ctx, response_format="structured")
    assert calls == [1, 0]
    assert result["status"] == ("partial" if partial else "success"), result["summary"]
    assert "审核实况" in result["summary"] and first in result["summary"]
    assert ("时段查询失败" if partial else "原始实况") in result["summary"]
    assert result["metadata"]["quality"]["returned_data_types"] == ([1] if partial else [0, 1])
    assert len(saved[0]) == (1 if partial else 2)


def test_station_ambiguity_and_exact_code(monkeypatch):
    monkeypatch.setattr(gd.GeoMappingResolver, "_get_full_station_code_map",
                        lambda: {"甲东": "001", "甲西": "002"})
    codes, unresolved = gd.GeoMappingResolver.resolve_station_codes_with_unmatched(["甲", "002"])
    assert codes == ["002"] and unresolved == ["甲"]


def test_structured_quality_flags_preserved_without_fill_guess():
    item = dict(row(), no2=-99, no2_IAQI=-99, windSpeed=2.3)
    result, quality, note = normalize([item], get_data_standardizer(), "city",
        expected=["440100"], window=(DAY, DAY), response_format="structured", data_type=1)
    m = result[0]["measurements"]
    assert m["NO2"] is None and m["NO2_IAQI"] is None
    assert m["wind_speed"] == 2.3 and m["temperature"] is None
    assert quality["by_field"]["NO2"]["missing"] == 1 and "NO2" in note
    assert "is_filled" not in result[0]


@pytest.mark.asyncio
async def test_agent_wrapper_uses_structured_without_schema_option(capture):
    from app.tools.query.query_gd_suncere import tool_wrapper as wrappers
    calls, _, ctx, _ = capture
    schema = wrappers.QueryGDSuncereCityDayTool().function_schema
    assert "response_format" not in schema["parameters"]["properties"]
    result = await wrappers.QueryGDSuncereCityDayTool().execute(
        context=ctx, cities=["广州"], start_date=DAY, end_date=DAY, data_type=1, ns_type=1)
    assert result["status"] == "success"
    assert calls[0][0].endswith("GetDATCityDayListAsync")


@pytest.mark.parametrize("dataset,sand,area", [("CityDay", 1, 1), ("DistrictDay", 1, 5),
                                               ("StationDay", 2, None), ("CityDay", False, 0)])
def test_daily_policy_domains(dataset, sand, area):
    with pytest.raises(ValueError):
        gd.validate_daily_scope(dataset, sand, area)


def test_district_page_total_conflict_not_empty(capture, monkeypatch):
    _, saved, ctx, client = capture
    monkeypatch.setattr(client, "_make_request", lambda *args, **kwargs:
                        {"success": True, "result": {"items": [], "totalCount": 3}})
    result = gd.execute_query_gd_suncere_district_day(DAY, DAY, ctx, district_codes=["440100001"],
                                                     response_format="structured")
    assert result["status"] == "failed" and not saved

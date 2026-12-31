"""广东区县小时、城市发布、官方城市排名与数据中心发布接口的离线回归。"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.gd_suncere_api_client import (
    GDSuncereAPIClient, datacenter_endpoint, observation_endpoint, publish_endpoint, rank_endpoint,
)
from app.tools.query.query_gd_suncere import tool_wrapper as wrappers
from app.tools.query.query_gd_suncere.publication import (
    DAY_FIELDS, LONG_TERM_FIELDS, SHORT_FIELDS, normalize_period_time,
    normalize_publication_rows, normalize_publish_window,
)
from app.tools.query.query_gd_suncere.tool import QueryGDSuncereDataTool
from app.utils.data_standardizer import get_data_standardizer


def test_geo_mappings_districts_resolve_names_and_cities(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "config" / "geo_mappings.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    districts = data["districts"]
    assert len(districts) == 142
    assert districts["白云区"] == "440100001"
    assert districts["清城区"].startswith("4418")
    from app.tools.query.query_gd_suncere.tool import GeoMappingResolver
    monkeypatch.setattr(GeoMappingResolver, "_geo_mappings_loaded", False)
    monkeypatch.setattr(GeoMappingResolver, "_district_code_map_from_geo", {})
    monkeypatch.setattr(GeoMappingResolver, "_district_name_by_code_from_geo", {})
    monkeypatch.setattr(GeoMappingResolver, "_city_districts_map_from_geo", {})
    assert GeoMappingResolver.resolve_district_codes_with_unmatched(["白云区"]) == (["440100001"], [])
    codes, unmatched = GeoMappingResolver.resolve_district_codes_by_city_with_unmatched(["广州"])
    assert len(codes) == 11 and not unmatched
    all_codes, unmatched = GeoMappingResolver.resolve_district_codes_by_city_with_unmatched(["广东"])
    assert len(all_codes) == 142 and not unmatched


def test_get_token_rejects_error_text_and_does_not_cache(monkeypatch):
    from app.services import gd_suncere_api_client as client_module

    monkeypatch.setenv("GD_SUNCERE_API_USERNAME", "test-user")
    monkeypatch.setenv("GD_SUNCERE_API_PASSWORD", "test-password")

    class Resp:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    client = client_module.GDSuncereAPIClient()
    monkeypatch.setattr(
        client_module.requests, "get",
        lambda *args, **kwargs: Resp({"success": True, "result": "账号或密码错误！"}),
    )
    monkeypatch.setattr(
        client_module.requests, "post",
        lambda *args, **kwargs: Resp({"success": True, "result": "账号或密码错误！"}),
    )
    with pytest.raises(Exception) as exc:
        client.get_token(force_refresh=True)
    assert "账号或密码错误" in str(exc.value)
    assert client._token is None

    token = "d54458849825b60dcc04ee31abcdef01"
    monkeypatch.setattr(
        client_module.requests, "get",
        lambda *args, **kwargs: Resp({"success": True, "result": token}),
    )
    assert client.get_token(force_refresh=True) == token
    assert client._token == token


def test_empty_capability_notes_are_exposed_in_tool_schemas():
    publish_schema = wrappers.QueryGDSuncereCityPublishTool().function_schema
    rank_schema = wrappers.QueryGDSuncereCityRankTool().function_schema
    dc_schema = wrappers.QueryGDSuncereDataCenterPublishTool().function_schema
    assert "当前部署实测月/年发布接口返回空" in publish_schema["description"]
    assert "当前部署实测返回空" in publish_schema["parameters"]["properties"]["granularity"]["description"]
    assert "当前部署实测monthly/quarterly/yearly排名接口返回空" in rank_schema["description"]
    assert "当前部署实测返回空" in rank_schema["parameters"]["properties"]["granularity"]["description"]
    assert "当前部署实测monthly/quarterly/yearly接口返回空" in dc_schema["description"]
    assert "当前部署实测返回空" in dc_schema["parameters"]["properties"]["granularity"]["description"]


def test_endpoint_encoding():
    assert observation_endpoint("DistrictHour", "structured", 1, 2).endswith(
        "/DATDistrictHour/GetDATDistrictHourPagedListAsync")
    assert observation_endpoint("DistrictHour", "display", 1, 2).endswith(
        "/DATDistrictHour/GetDATDistrictHourDisplayPagedListAsync")
    assert publish_endpoint("hour", paged=True).endswith(
        "/DATCityPublishHour/GetDATCityPublishHourPagedAsync")
    assert publish_endpoint("month").endswith(
        "/DATCityPublishMonth/GetDATCityPublishMonthListAsync")
    assert rank_endpoint("daily").endswith("/CityRank/GetCityAQIRank")
    assert rank_endpoint("monthly").endswith("/CityRank/GetCityAQCIRank")
    assert rank_endpoint("any_range").endswith("/CityRank/GetCityAnyRangRank")
    assert datacenter_endpoint("hourly").endswith(
        "/DataCenter/GetCityPublishHourlyAirQualityAsync")
    assert datacenter_endpoint("any_range").endswith(
        "/DataCenter/GetCityPublishAnyTimeRangeAirQuality")
    with pytest.raises(ValueError):
        publish_endpoint("month", paged=True)
    with pytest.raises(ValueError):
        observation_endpoint("DistrictHour", "structured", 14, 2)


def test_time_validation_helpers():
    assert normalize_publish_window("hour", "2026-12-25 08:00") == {
        "start_time": "2026-12-25 08:00:00", "end_time": "2026-12-25 08:00:00",
        "display": "2026-12-25 08:00:00",
    }
    assert normalize_publish_window("day", "2026-12-01", "2026-12-25")["end_time"] == "2026-12-25 23:59:59"
    assert normalize_publish_window("month", "2026-11", "2026-12") == {
        "start_time": "2026-11-01 00:00:00", "end_time": "2026-12-31 23:59:59",
        "display": "2026-11 至 2026-12",
    }
    assert normalize_publish_window("year", "2026")["start_time"] == "2026-01-01"
    with pytest.raises(ValueError):
        normalize_publish_window("year", "2025", "2026")
    with pytest.raises(ValueError):
        normalize_publish_window("hour", "2026-12-25 08:30")
    assert normalize_period_time("hourly", time_point="2026-12-25 08:00")["time_point"] == "2026-12-25 08:00:00"
    assert normalize_period_time("monthly", time_point="2026-11")["time_point"] == "2026-11-01"
    assert normalize_period_time("quarterly", time_point="2026-Q4")["time_point"] == "2026-10-01"
    assert normalize_period_time("yearly", time_point="2026")["time_point"] == "2026-01-01"
    assert normalize_period_time("any_range", start_time="2026-12-01", end_time="2026-12-25")["display"] == (
        "2026-12-01 至 2026-12-25")
    with pytest.raises(ValueError):
        normalize_period_time("daily", time_point="2026-12-01", start_time="x")


def test_publication_missing_values_and_ranks_are_preserved():
    row = {
        "code": "440100", "name": "广州市", "time": "2026-12-25T08:00:00",
        "sO2": -99, "nO2": 15, "pM10": 5, "co": 0.8, "o3": 14, "pM25": 2, "aqi": 8,
        "type": "优", "primaryPollutant": "—", "sO2_level": 1, "sO2_per": "—",
        "sO2R": None, "nO2R": 16, "aqir": 1,
    }
    records, quality, note = normalize_publication_rows(
        [row], get_data_standardizer(), source="city_publish", kind="city", fields=SHORT_FIELDS,
        expected_codes=["440100", "440300"])
    record = records[0]
    assert record["city_code"] == "440100" and record["city"] == "广州市"
    assert record["timestamp"] == "2026-12-25 08:00:00"
    assert record["air_quality_level"] == "优" and "primary_pollutant" not in record
    m = record["measurements"]
    assert m["SO2"] is None and m["NO2"] == 15 and m["PM2_5"] == 2 and m["AQI"] == 8
    assert record["ranks"] == {"SO2": None, "NO2": 16.0, "AQI": 1.0}
    assert record["pollutant_levels"] == {"SO2": 1.0}
    assert record["pollutant_per"] == {"SO2": None}
    assert not record.get("no_valid_concentration")
    assert quality["by_field"]["SO2"]["missing"] == 1
    assert quality["missing_codes"] == ["440300"]
    assert "440300" in note and "SO2" in note and "缺测" in note


def test_long_term_normalization():
    row = {
        "code": "440100", "name": "广州市", "time": "2026-12-01T00:00:00",
        "timeFmt": "2026-12-01~2026-12-25", "sO2": 6, "nO2": 12, "pM10": 28,
        "co": 0.7, "o3": 50, "pM25": 8, "aqci": 1.17, "standardDays": 1,
        "primaryPollutant": "臭氧8小时", "aqcir": 1, "standarddaysr": 1,
    }
    records, quality, note = normalize_publication_rows(
        [row], get_data_standardizer(), source="city_rank", kind="city", fields=LONG_TERM_FIELDS)
    record = records[0]
    assert record["time_fmt"] == "2026-12-01~2026-12-25"
    assert record["measurements"]["AQCI"] == 1.17
    assert record["measurements"]["StandardDays"] == 1.0
    assert record["ranks"]["AQCI"] == 1.0
    assert record["primary_pollutant"] == "臭氧8小时"
    assert note == ""


@pytest.fixture
def captured(monkeypatch):
    calls, saved = [], []

    def request(endpoint, payload, method="GET", **kwargs):
        calls.append((endpoint, method, payload))
        if "DistrictHour" in endpoint:
            rows = [dict(
                code="440100001", name="白云区", timePoint="2025-01-02T00:00:00",
                dataType=1, sO2=5, nO2=4, pM10=20, co=0.5, o3=12, pM2_5=10, aqi=20,
            )]
            return {"success": True, "result": {"items": rows, "totalCount": 1}}
        if "GetDATCityPublishHourPagedAsync" in endpoint:
            row = dict(
                code="440100", name="广州市", time="2026-12-25T08:00:00",
                sO2=6, nO2=15, pM10=5, co=0.8, o3=14, pM25=2, aqi=8,
                primaryPollutant="—", type="优", sO2R=5, nO2R=16, aqir=1,
            )
            return {"success": True, "result": {"items": [row], "totalCount": 1}}
        if "GetDATCityPublishDayPagedAsync" in endpoint:
            row = dict(
                code="440100", name="广州市", time="2026-12-25T00:00:00",
                sO2=6, nO2=15, o3=41, o3_8H=41, co=0.7, pM10=15, pM25=9, aqi=21,
                primaryPollutant="—", type="优", aqir=3,
            )
            return {"success": True, "result": {"items": [row], "totalCount": 1}}
        if "GetDATCityPublishMonthListAsync" in endpoint or "GetDATCityPublishYearListAsync" in endpoint:
            rows = [dict(
                code="440100", name="广州市", time="2026-11-01T00:00:00",
                sO2=6, nO2=15, o3=50, co=0.7, pM10=28, pM25=8, aqci=1.5,
                standardDays=28, primaryPollutant="臭氧8小时", aqcir=2,
            ), dict(
                code="440300", name="深圳市", time="2026-11-01T00:00:00",
                sO2=5, nO2=12, o3=45, co=0.6, pM10=25, pM25=7, aqci=1.4,
                standardDays=29, primaryPollutant="臭氧8小时", aqcir=1,
            )]
            return {"success": True, "result": rows}
        if "CityRank/GetCityAQIRank" in endpoint:
            rows = [dict(
                code="440100", name="广州市", time="2026-12-25T08:00:00",
                sO2=5, nO2=15, pM10=5, co=0.8, o3=14, pM25=2, aqi=8,
                type="优", primaryPollutant="—", aqir=1,
            )]
            return {"success": True, "result": {"items": rows, "totalCount": 1}}
        if "CityRank/GetCityAnyRangRank" in endpoint:
            rows = [dict(
                code="440100", name="广州市", time="2026-12-01T00:00:00",
                timeFmt="2026-12-01~2026-12-25", sO2=6, nO2=12, pM10=28, co=0.7,
                o3=50, pM25=8, aqci=1.17, standardDays=1, primaryPollutant="臭氧8小时",
                aqcir=1,
            )]
            return {"success": True, "result": {"items": rows, "totalCount": 1}}
        if "DataCenter/GetCityPublishDailyAirQualityAsync" in endpoint:
            rows = [dict(
                code="440100", name="广州市", time="2026-12-25T00:00:00",
                sO2=6, nO2=15, o3=41, pM10=15, co=0.7, pM25=9, aqi=21,
                type="优", primaryPollutant="—", aqir=3,
            )]
            return {"success": True, "result": {"status": True, "message": "ok", "data": rows}}
        if "DataCenter/GetCityPublishAnyTimeRangeAirQuality" in endpoint:
            rows = [dict(
                code="440100", name="广州市", time="2026-12-01T00:00:00",
                sO2=6, nO2=12, pM10=28, co=0.7, o3=50, pM25=8,
                aqci=1.17, standardDays=1, primaryPollutant="臭氧8小时", aqcir=1,
            )]
            return {"success": True, "result": {"status": True, "message": "ok", "data": rows}}
        return {"success": True, "result": []}

    client = object.__new__(GDSuncereAPIClient)
    monkeypatch.setattr(client, "_make_request", request)
    import app.tools.query.query_gd_suncere.tool as gd_tool
    monkeypatch.setattr(gd_tool, "get_gd_suncere_api_client", lambda: client)
    manager = SimpleNamespace(save_data=lambda data, **kwargs: saved.append((data, kwargs)) or "sessions/test/data.json")
    ctx = SimpleNamespace(data_manager=manager, session_id="test-session")
    return calls, saved, ctx


@pytest.mark.asyncio
async def test_new_wrappers_to_wire(captured):
    calls, saved, ctx = captured

    district = await wrappers.QueryGDSuncereDistrictHourTool().execute(
        context=ctx, district_codes=["440100001"], start_time="2025-01-02 00:00:00",
        end_time="2025-01-02 00:00:00", data_type=1, ns_type=1, response_format="structured")
    assert district["status"] == "success", district.get("summary")
    assert calls[-1][0].endswith("/DATDistrictHour/GetDATDistrictHourPagedListAsync")
    assert district["data"][0]["district_code"] == "440100001"
    assert district["metadata"]["quality"]["coverage"]["observed_slots"] == 1

    publish = await wrappers.QueryGDSuncereCityPublishTool().execute(
        context=ctx, granularity="day", start_time="2026-12-25", cities=["广州"])
    assert publish["status"] == "success", publish.get("summary")
    assert calls[-1][0].endswith("/DATCityPublishDay/GetDATCityPublishDayPagedAsync")
    assert publish["data"][0]["measurements"]["O3_8h"] == 41
    assert publish["data"][0]["measurements"]["PM2_5"] == 9

    month = await wrappers.QueryGDSuncereCityPublishTool().execute(
        context=ctx, granularity="month", start_time="2026-11", cities=["广州"])
    assert month["status"] == "success", month.get("summary")
    assert calls[-1][0].endswith("/DATCityPublishMonth/GetDATCityPublishMonthListAsync")
    assert len(month["data"]) == 1 and month["data"][0]["city_code"] == "440100"
    assert month["data"][0]["measurements"]["AQCI"] == 1.5
    assert month["data"][0]["ranks"]["AQCI"] == 2.0

    rank = await wrappers.QueryGDSuncereCityRankTool().execute(
        context=ctx, granularity="daily", time_point="2026-12-25", area_code="440000")
    assert rank["status"] == "partial", rank.get("summary")
    assert calls[-1][0].endswith("/CityRank/GetCityAQIRank")
    assert rank["metadata"]["official_ranking"] is False
    assert "ranks" not in rank["data"][0] and "1/21" in rank["summary"]

    any_rank = await wrappers.QueryGDSuncereCityRankTool().execute(
        context=ctx, granularity="any_range", start_time="2026-12-01",
        end_time="2026-12-25", area_code="440000")
    assert any_rank["status"] == "partial", any_rank.get("summary")
    assert calls[-1][0].endswith("/CityRank/GetCityAnyRangRank")
    assert any_rank["data"][0]["time_fmt"] == "2026-12-01~2026-12-25"

    dc = await wrappers.QueryGDSuncereDataCenterPublishTool().execute(
        context=ctx, granularity="daily", time_point="2026-12-25", area_code="440000")
    assert dc["status"] == "partial", dc.get("summary")
    assert calls[-1][0].endswith("/DataCenter/GetCityPublishDailyAirQualityAsync")
    assert dc["data"][0]["measurements"]["AQI"] == 21
    assert len(saved) >= 5


@pytest.mark.asyncio
async def test_choice_and_failure_contracts(captured, monkeypatch):
    calls, _, ctx = captured
    client = object.__new__(GDSuncereAPIClient)
    responses = []

    def request(endpoint, payload, method="GET", **kwargs):
        calls.append((endpoint, method, payload))
        return responses.pop(0)

    monkeypatch.setattr(client, "_make_request", request)
    import app.tools.query.query_gd_suncere.tool as gd_tool
    monkeypatch.setattr(gd_tool, "get_gd_suncere_api_client", lambda: client)

    responses[:] = [{"success": True, "result": {"status": True, "data": []}}]
    empty = await wrappers.QueryGDSuncereDataCenterPublishTool().execute(
        context=ctx, granularity="monthly", time_point="2026-11")
    assert empty["status"] == "empty" and "原因未确认" in empty["summary"]
    assert "请勿反复重试" in empty["summary"]
    assert "当前部署实测" in empty["metadata"]["availability_note"]

    responses[:] = [{"success": True, "result": {"status": False, "message": "bad token", "data": []}}]
    failed = await wrappers.QueryGDSuncereDataCenterPublishTool().execute(
        context=ctx, granularity="daily", time_point="2026-12-25")
    assert failed["status"] == "failed" and "bad token" in failed["summary"]

    responses[:] = [{"success": True, "result": {"items": [], "totalCount": 0}}]
    empty_rank = await wrappers.QueryGDSuncereCityRankTool().execute(
        context=ctx, granularity="yearly", time_point="2026")
    assert empty_rank["status"] == "empty"
    assert "当前部署实测月/季/年排名接口返回空" in empty_rank["metadata"]["availability_note"]

    responses[:] = [{"success": True, "result": []}]
    empty_publish = await wrappers.QueryGDSuncereCityPublishTool().execute(
        context=ctx, granularity="year", start_time="2026")
    assert empty_publish["status"] == "empty" and "原因未确认" in empty_publish["summary"]
    assert "请勿反复重试获取" in empty_publish["summary"]
    assert "当前部署实测该月/年发布接口返回空" in empty_publish["metadata"]["availability_note"]

    bad_rank = await wrappers.QueryGDSuncereCityRankTool().execute(
        context=ctx, granularity="daily", time_point="2026-12-25", column_key="UNKNOWN")
    assert bad_rank["status"] == "failed"
    bad_area = await wrappers.QueryGDSuncereCityRankTool().execute(
        context=ctx, granularity="daily", time_point="2026-12-25", area_code="not-code")
    assert bad_area["status"] == "failed"


def test_missing_placeholders_are_not_zero_in_publish(captured):
    calls, saved, ctx = captured
    client = object.__new__(GDSuncereAPIClient)
    row = dict(
        code="440100", name="广州市", time="2026-12-25T08:00:00",
        sO2=-99, nO2=-99, pM10=-99, co=-99, o3=-99, pM25=-99, aqi=-99,
        primaryPollutant="—", type="—", aqir=None,
    )
    client._make_request = lambda endpoint, payload, method="GET", **kwargs: {
        "success": True, "result": {"items": [row], "totalCount": 1}}
    import app.tools.query.query_gd_suncere.tool as gd_tool
    old = gd_tool.get_gd_suncere_api_client
    gd_tool.get_gd_suncere_api_client = lambda: client
    try:
        result = QueryGDSuncereDataTool.query_city_publish_data(
            start_time="2026-12-25 08:00:00", context=ctx, granularity="hour",
            cities=["广州"])
    finally:
        gd_tool.get_gd_suncere_api_client = old
    assert result["status"] == "partial"
    assert result["data"][0]["measurements"]["SO2"] is None
    assert result["data"][0]["measurements"]["AQI"] is None
    assert result["data"][0]["no_valid_concentration"] is True
    assert "无有效浓度" in result["summary"] and "缺测" in result["summary"]


@pytest.mark.asyncio
async def test_rank_uses_platform_order_and_unexpected_code_fails(captured, monkeypatch):
    calls, _, ctx = captured
    client = object.__new__(GDSuncereAPIClient)
    monkeypatch.setattr(client, "_make_request", lambda endpoint, payload, **kwargs: {
        "success": True, "result": {"items": [{"code": "440100", "timePoint": "2026-12-25",
                                               "dataType": 1, "no2": 1}], "totalCount": 1}})
    import app.tools.query.query_gd_suncere.tool as gd_tool
    monkeypatch.setattr(gd_tool, "get_gd_suncere_api_client", lambda: client)
    bad = await wrappers.QueryGDSuncereDistrictHourTool().execute(
        context=ctx, district_codes=["440100001"],
        start_time="2025-01-02 00:00:00", end_time="2025-01-02 00:00:00",
        data_type=1, response_format="structured")
    assert bad["status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["full", "missing", "fraction", "negative", "zero", "duplicate", "filtered", "foreign"])
async def test_rank_integrity(captured, monkeypatch, case):
    import app.tools.query.query_gd_suncere.tool as gd
    _, saved, ctx = captured
    client = gd.get_gd_suncere_api_client()
    codes = sorted(set(QueryGDSuncereDataTool.geo_resolver.CITY_CODE_MAP.values()))
    rows = [dict(code=c, time="2026-12-25", so2=4, no2=8, pm10=10, pm25=5,
                 o3=8, co=1, aqi=10, aqir=i) for i, c in enumerate(codes, 1)]
    if case == "missing":
        rows[-1].pop("aqir")
    if case in ("fraction", "negative", "zero"):
        rows[-1]["aqir"] = {"fraction": 1.5, "negative": -1, "zero": 0}[case]
    if case in ("duplicate", "foreign"):
        rows[-1]["code"] = codes[0] if case == "duplicate" else "999999"
    monkeypatch.setattr(client, "_make_request", lambda *a, **kw: {
        "success": True, "result": {"items": rows, "totalCount": len(rows)}})
    if case == "filtered":
        out = QueryGDSuncereDataTool.query_city_rank_data(
            context=ctx, granularity="daily", time_point="2026-12-25", area_code="440000",
            keywords="广州")
    else:
        out = await wrappers.QueryGDSuncereCityRankTool().execute(
            context=ctx, granularity="daily", time_point="2026-12-25", area_code="440000")
    if case == "foreign":
        assert out["status"] == "failed" and not saved
    elif case == "full":
        assert out["status"] == "success", out["summary"]
        assert out["data"][0]["ranks"]["AQI"] == 1
    else:
        assert out["status"] == "partial" and not out["metadata"]["official_ranking"]
        assert all("ranks" not in row for row in saved[0][0])


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["wrong_date", "gap", "dc_wrong", "dc_full"])
async def test_publish_integrity(captured, monkeypatch, case):
    import app.tools.query.query_gd_suncere.tool as gd
    _, saved, ctx = captured
    client = gd.get_gd_suncere_api_client()
    original = client._make_request

    def reply(*args, **kwargs):
        result = original(*args, **kwargs)
        if case == "dc_full":
            first = result["result"]["data"][0]
            result["result"]["data"] = [dict(first, code=c) for c in set(
                QueryGDSuncereDataTool.geo_resolver.CITY_CODE_MAP.values())]
        return result

    monkeypatch.setattr(client, "_make_request", reply)
    if case.startswith("dc"):
        out = await wrappers.QueryGDSuncereDataCenterPublishTool().execute(
            context=ctx, granularity="daily", time_point="2026-12-25" if case == "dc_full" else "2026-12-24")
    else:
        out = await wrappers.QueryGDSuncereCityPublishTool().execute(
            context=ctx, granularity="day", start_time="2026-12-24",
            end_time="2026-12-24" if case == "wrong_date" else "2026-12-25",
            cities=["广州"])
    if case in ("dc_wrong", "wrong_date"):
        assert out["status"] == "failed" and not saved
    elif case == "dc_full":
        assert out["status"] == "success", out["summary"]
    else:
        assert out["status"] == "partial"
        assert out["metadata"]["quality"]["coverage"]["expected_slots"] == 2


@pytest.mark.asyncio
async def test_publish_autopagination_fetches_all_pages(captured, monkeypatch):
    import app.tools.query.query_gd_suncere.tool as gd
    _, saved, ctx = captured
    client = gd.get_gd_suncere_api_client()
    calls = []
    rows = [
        dict(code="440100", name="广州市", time="2026-12-24T00:00:00",
             sO2=6, nO2=15, pM10=15, co=0.7, o3=41, o3_8H=41, pM25=9, aqi=21,
             type="优", primaryPollutant="—"),
        dict(code="440100", name="广州市", time="2026-12-25T00:00:00",
             sO2=5, nO2=14, pM10=12, co=0.6, o3=38, o3_8H=38, pM25=8, aqi=19,
             type="优", primaryPollutant="—"),
    ]

    def reply(endpoint, payload, method="GET", **kwargs):
        params = dict(payload)
        skip = int(params.get("SkipCount", 0))
        calls.append(skip)
        page = rows[skip:skip + 1]
        return {"success": True, "result": {"items": page, "totalCount": len(rows)}}

    monkeypatch.setattr(client, "_make_request", reply)
    out = await wrappers.QueryGDSuncereCityPublishTool().execute(
        context=ctx, granularity="day", start_time="2026-12-24", end_time="2026-12-25",
        cities=["广州"])
    assert out["status"] == "success", out.get("summary")
    assert out["metadata"]["total_records"] == 2
    assert calls == [0, 1]
    assert len(saved[-1][0]) == 2


@pytest.mark.parametrize("unit,point,stamp,valid", [
    ("quarterly", "2026-Q2", "2026-06-30", True),
    ("quarterly", "2026-Q2", "2026-07-01", False),
    ("monthly", "2026-12", "2026-11-30", False),
    ("yearly", "2026", "2027-01-01", False),
    ("hourly", "2026-12-25 08:00", "2026-12-25 08:01", False),
    ("hourly", "2026-12-25 08:00", "2026-12-25 08:00:00+00:00", False),
])
def test_publication_business_period(unit, point, stamp, valid):
    from app.tools.query.query_gd_suncere.publication import audit_publication
    period = normalize_period_time(unit, time_point=point)
    rows = [dict(city_code="A", timestamp=stamp, measurements={"AQCI": 2}, ranks={"AQCI": 1})]
    if valid:
        assert not audit_publication(rows, {}, unit, period, codes={"A"}, rank_column="AQCIR")
    else:
        with pytest.raises(ValueError):
            audit_publication(rows, {}, unit, period, codes={"A"})


def test_range_requires_two_boundaries_and_aqci_rank():
    from app.tools.query.query_gd_suncere.publication import audit_publication
    period = normalize_period_time("any_range", start_time="2026-12-01", end_time="2026-12-25")
    row = dict(city_code="A", timestamp="2026-12-01", ranks={"AQI": 1})
    note = audit_publication([row], {}, "any_range", period, codes={"A"}, rank_column="AQCIR")
    assert "起止日期" in note and "AQCI" in note and "ranks" not in row
    row["time_fmt"] = "2026-12-01~2026-12-26"
    with pytest.raises(ValueError):
        audit_publication([row], {}, "any_range", period, codes={"A"})


@pytest.mark.asyncio
async def test_empty_page_with_nonzero_total_is_not_empty_dataset(captured, monkeypatch):
    import app.tools.query.query_gd_suncere.tool as gd
    _, saved, ctx = captured
    monkeypatch.setattr(gd.get_gd_suncere_api_client(), "_make_request", lambda *a, **kw: {
        "success": True, "result": {"items": [], "totalCount": 1}})
    result = await wrappers.QueryGDSuncereCityPublishTool().execute(
        context=ctx, granularity="day", start_time="2026-12-25", cities=["广州"])
    assert result["status"] == "failed" and not saved
    assert "分页提前为空" in result["summary"]


def test_frontend_only_params_removed_from_data_tool_schemas():
    wrapper_classes = [
        wrappers.QueryGDSuncereCityHourTool,
        wrappers.QueryGDSuncereStationHourTool,
        wrappers.QueryGDSuncereStationDayTool,
        wrappers.QueryGDSuncereRegionalComparisonTool,
        wrappers.QueryGDSuncereCityDayTool,
        wrappers.QueryGDSuncereDistrictDayTool,
        wrappers.QueryGDSuncereDistrictHourTool,
        wrappers.QueryGDSuncereCityPublishTool,
        wrappers.QueryGDSuncereCityRankTool,
        wrappers.QueryGDSuncereDataCenterPublishTool,
        wrappers.QueryGDSuncereDistrictReportTool,
    ]
    forbidden = {"skip_count", "max_result_count", "response_format", "sorting", "page", "page_size"}
    for cls in wrapper_classes:
        props = set(cls().function_schema["parameters"]["properties"])
        assert not props & forbidden, (cls.__name__, props & forbidden)
    rank_props = set(wrappers.QueryGDSuncereCityRankTool().function_schema["parameters"]["properties"])
    assert "keywords" not in rank_props
    from app.tools.guangdong.city_standard_report.tool import (
        QueryCityStandardReportTool, QueryCityStandardYoyReportTool,
    )
    for cls in (QueryCityStandardReportTool, QueryCityStandardYoyReportTool):
        props = set(cls().function_schema["parameters"]["properties"])
        assert not props & {"plan_type", "revise_type", "query_period", "comparison_period"}
    district_report = wrappers.QueryGDSuncereDistrictReportTool().function_schema["parameters"]["properties"]
    assert "area_type" not in district_report


@pytest.mark.asyncio
async def test_platform_rank_without_independent_roster(captured, monkeypatch):
    import app.tools.query.query_gd_suncere.tool as gd
    _, saved, ctx = captured
    client = gd.get_gd_suncere_api_client()
    original = client._make_request

    def reply(*args, **kwargs):
        result = original(*args, **kwargs)
        result["result"]["items"][0]["sO2"] = -99
        return result

    monkeypatch.setattr(client, "_make_request", reply)
    result = await wrappers.QueryGDSuncereCityRankTool().execute(
        context=ctx, granularity="daily", time_point="2026-12-25", area_code="000001")
    assert result["status"] == "success", result["summary"]
    assert result["metadata"]["quality"]["data_is_complete_for_requested_scope"] is None
    assert result["metadata"]["quality"]["roster_check"] == "unknown"
    assert "未独立核对" in result["summary"]
    assert result["data"][0]["ranks"]["AQI"] == saved[0][0][0]["ranks"]["AQI"] == 1


@pytest.mark.asyncio
async def test_data_center_range_has_no_timefmt(captured):
    _, _, ctx = captured
    result = await wrappers.QueryGDSuncereDataCenterPublishTool().execute(
        context=ctx, granularity="any_range", start_time="2026-12-01",
        end_time="2026-12-25", area_code="000001")
    assert result["status"] == "success", result["summary"]
    assert result["metadata"]["quality"]["period_evidence"] == "request"


def test_null_index_cannot_substantiate_first_place():
    from app.tools.query.query_gd_suncere.publication import audit_publication
    period = normalize_period_time("any_range", start_time="2026-12-01", end_time="2026-12-25")
    row = dict(city_code="A", time_fmt="2026-12-01~2026-12-25",
               measurements={"AQCI": None}, ranks={"AQCI": 1})
    quality = {}
    audit_publication([row], quality, "any_range", period, codes={"A"}, rank_column="AQCIR")
    assert quality["query_partial"] and "ranks" not in row

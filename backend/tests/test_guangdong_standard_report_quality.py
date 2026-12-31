"""第三阶段平台统计结果、参评范围与离线验收。"""
import importlib.util
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.tools.guangdong.city_standard_report import tool as city
from app.tools.guangdong.station_standard_report import tool as station
from app.tools.guangdong.report_members import audit_members
from app.tools.guangdong.report_quality import change, check_report
from app.utils.path_config import PROJECT_ROOT


def test_same_count_cannot_hide_duplicates():
    audit = audit_members(["01", "02", "03", "04"], ["01", "01", None, "05"])
    assert not audit["complete"] and audit["matched_count"] == 1
    assert audit["missing"] == ["02", "03", "04"] and audit["unexpected"] == ["05"]
    assert audit["duplicates"] == ["01"] and audit["unidentified_count"] == 1


@pytest.mark.parametrize("bad", [None, -99, "—", float("nan"), float("inf"), True])
def test_invalid_change(bad):
    assert change(10, bad) is None and change(bad, 10) is None


def test_rounding_and_points():
    assert change(81, 80) == Decimal("1.2")
    assert change(0, 30) == -100
    assert change(10, 0) is None
    assert change(10, 0, points=True) == 10
    assert city._pm25_reporting_value({"PM2_5_SingleIndex": 1, "PM2_5": 31}) is None


def client(monkeypatch, module, rows):
    calls = []
    def request(endpoint, payload, **kwargs):
        calls.append(payload)
        return {"success": True, "result": rows}
    monkeypatch.setattr(module, "get_gd_suncere_api_client", lambda: SimpleNamespace(_make_request=request))
    return calls


DATES = {"start_time": "2026-03-01", "end_time": "2026-03-31"}
PERIODS = {"time_point": ["2026-03-01", "2026-03-31"], "contrast_time": ["2025-03-01", "2025-03-31"]}


@pytest.mark.asyncio
async def test_province_includes_21_not_aggregate(monkeypatch):
    rows = [dict(cityName=name, compositeIndex=2 if i < 2 else 4, rank=1 if i < 2 else 3)
            for i, name in enumerate(city.ALL_CITIES)]
    rows.append(dict(cityName="全省", compositeIndex=3, rank=1))
    client(monkeypatch, city, rows)
    result = await city.execute_query_city_standard_report(**DATES, cities=city.ALL_CITIES)
    assert result["status"] == "success", result["summary"]
    assert result["metadata"]["participants"]["matched_count"] == 21
    assert len(result["data"]) == 21 and result["data"][2]["综合指数排名"] == 3
    rows.pop(1)
    result = await city.execute_query_city_standard_report(**DATES, cities=["全省"])
    assert result["status"] == "partial" and "20/21" in result["summary"]
    assert not result["metadata"]["data_is_complete_for_requested_scope"]
    assert all("综合指数排名" not in row for row in result["data"])


@pytest.mark.asyncio
async def test_bad_rank_does_not_escape_package(monkeypatch):
    rows = [dict(cityName="广州", pM2_5_Decimal="21.2", pM25Rank="2"),
            dict(cityName="深圳", pM2_5_Decimal="21.4", pM25Rank="1")]
    client(monkeypatch, city, rows)
    saved = []
    def save(data, **kwargs):
        saved.append(data)
        return "sessions/test/report.json"
    ctx = SimpleNamespace(save_data=save, session_id="test")
    result = await city.execute_query_city_standard_report(**DATES, cities=["广州", "深圳"], context=ctx)
    assert result["status"] == "partial" and "名次无法复核" in result["summary"]
    assert saved[0]["views"]["raw"] == rows
    assert all("PM2.5排名" not in r for r in saved[0]["views"]["reporting"])
    assert not result["metadata"]["data_is_complete_for_requested_scope"]


@pytest.mark.asyncio
async def test_compare_basis_and_decimal_result(monkeypatch):
    rows = [dict(cityName="广州", pM2_5=18, pM2_5_Compare=20, pM2_5_Increase="-10", pM2_5_Rank=1,
                 pM2_5_Decimal="18.5", pM2_5_Decimal_Compare=20, pM2_5_Decimal_Increase="-7.5",
                 fineRate=92, fineRate_Compare=90, fineRate_Increase="+2")]
    calls = client(monkeypatch, city, rows)
    result = await city.execute_query_city_standard_yoy_report(**PERIODS, cities=["广州"], report_rank_type=1,
                                                              pollutant_codes=["PM2.5", "FineRate"])
    assert result["status"] == "success", result["summary"]
    assert len(calls) == 1 and calls[0]["ReportRankType"] == 1
    assert {"StationCode", "CityCode", "PM2_5_Decimal_Compare", "pm2_5_Rank"} <= set(calls[0]["PollutantCode"])
    record = result["data"][0]
    assert record["PM2.5改善率（%）"] == 7.5 and record["优良率变化（百分点）"] == 2
    assert record["PM2.5修约值接口排名"] == 1


@pytest.mark.parametrize("base,rate,expected", [(10, "--", 0), (0, "--", None), (10, "+10", None), (10, "—", None)])
def test_station_percent_and_zero(monkeypatch, base, rate, expected):
    rows = [dict(stationCode="1001A", stationName="甲", no2=10, no2_Compare=base, no2_Increase=rate)]
    calls = client(monkeypatch, station, rows)
    result = station.execute_query_station_standard_yoy_report(**PERIODS, stations=["1001A"])
    assert calls[0]["ReportRankType"] == 0
    assert result["data"][0].get("NO2改善率（%）") == expected
    assert result["status"] == ("partial" if expected is None else "success")


def test_unknown_rank_type_never_calls(monkeypatch):
    calls = client(monkeypatch, station, [])
    result = station.execute_query_station_standard_yoy_report(**PERIODS, stations=["1001A"], report_rank_type=3)
    assert result["status"] == "failed" and not calls


def test_district_subset_withheld():
    envelope = {"metadata": {}, "status": "success", "summary": ""}
    rows = check_report(envelope, [{"DistrictCode": "A", "rank": 1, "CompositeIndex": 2}],
                        ["A", "B"], area="district")
    assert "rank" not in rows[0] and envelope["status"] == "partial"


def test_reconcile_cli(tmp_path, capsys):
    path = PROJECT_ROOT / "projects/guangdong/scripts/compare_exports.py"
    spec = importlib.util.spec_from_file_location("compare_exports", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    left, right = tmp_path/"a.json", tmp_path/"b.json"
    args = [str(left), str(right), "--keys", "code", "period", "--fields", "value"]
    row = {"code": "sensitive-id", "period": "2026-03", "value": "21.10"}
    left.write_text(json.dumps([row]))
    for value, status in [(21.1, 0), (21, 1), (None, 1)]:
        right.write_text(json.dumps([dict(row, value=value)]))
        assert module.main(args) == status
    right.write_text(json.dumps([row, row]))
    assert module.main(args) == 2
    left.write_text(json.dumps([dict(row, value=None)]))
    right.write_text(json.dumps([dict(row, value="—")]))
    assert module.main(args) == 1
    out = capsys.readouterr()
    assert "sensitive-id" not in out.out + out.err and str(tmp_path) not in out.out + out.err


@pytest.mark.asyncio
@pytest.mark.parametrize("valid,expected", [(None, "partial"), (0, "partial"), (26, "success")])
async def test_effective_days(monkeypatch, valid, expected):
    record = dict(cityName="广州", compositeIndex="3.0", rank=1)
    if valid is not None:
        record["validDays"] = valid
    calls = client(monkeypatch, city, [record])
    response = await city.execute_query_city_standard_report(**DATES, cities=["广州"], is_check_valid=True)
    assert calls[0]["IsCheckValid"] is True
    assert response["status"] == expected
    assert ("综合指数排名" in response["data"][0]) == (expected == "success")




@pytest.mark.asyncio
async def test_code_only_city(monkeypatch):
    code = city.QueryGDSuncereDataTool.get_city_code("广州")
    client(monkeypatch, city, [dict(StationCode=code, CompositeIndex=2, Rank=1)])
    result = await city.execute_query_city_standard_report(**DATES, cities=["广州"])
    assert result["status"] == "success" and result["data"][0]["城市"] == "广州"


def test_station_extra_filtered(monkeypatch):
    client(monkeypatch, station, [dict(stationCode=code, NO2=10, NO2_Compare=20, NO2_Increase="-50%")
                                  for code in ("1001A", "1002A")])
    result = station.execute_query_station_standard_yoy_report(**PERIODS, stations=["1001A"])
    assert result["status"] == "partial" and len(result["data"]) == 1
    assert result["data"][0]["NO2改善率（%）"] == 50


def test_unrelated_missing_change_preserves_verified_current_rank():
    envelope = {"metadata": {}, "status": "success", "summary": ""}
    source = [dict(stationCode="A", NO2=10, NO2_Compare=0, NO2_Increase="—",
                   SO2=20, SO2_Compare=20, SO2_Increase="--", SO2_Rank=1)]
    rows = check_report(envelope, source, ["A"], area="station", compare=True)
    assert "NO2_Increase" not in rows[0]
    assert rows[0]["so2_Rank"] == 1
    assert envelope["metadata"]["verified_rank_fields"] == ["so2_Rank"]

"""平台展示 DTO 到广东观测结果的离线契约。"""
import pytest

from app.services.gd_suncere_api_client import GDSuncereAPIClient
from app.tools.guangdong.city_standard_report.tool import (
    _extract_report_records, _normalize_pollutant_codes, _pm25_reporting_value,
)
from app.tools.query.query_gd_suncere.numeric_value import parse_value
from app.tools.query.query_gd_suncere.observations import normalize, require_rows
from app.utils.data_standardizer import get_data_standardizer


@pytest.mark.parametrize("token", [None, "", "—", "-", -99, "-99.0"])
def test_missing_is_not_zero(token):
    assert parse_value(token) == (None, None, "missing")


@pytest.mark.parametrize("token", [False, float("nan"), float("inf"), "3()", "2(a)(b)", "oops", {}])
def test_invalid_is_not_zero(token):
    assert parse_value(token) == (None, None, "invalid")


def test_actual_standardizer_preserves_station_data():
    src = {"Code": "001", "Name": "甲站", "DataType": 0, "NO2": "30(A)",
           "PM2_5": "0", "CO": "—", "WindSpeed": "2.4", "O3": "12", "AQI": "33"}
    rows, quality, note = normalize([src], get_data_standardizer(), "station",
                                    expected=["001", "002"], weather=False)
    row = rows[0]
    assert row["station_code"] == "001" and row["station_name"] == "甲站"
    assert row["data_type"] == 0 and row["quality_marks"]["NO2"] == "A"
    m = row["measurements"]
    assert m["NO2"] == 30 and m["PM2_5"] == 0 and m["CO"] is None
    assert m["AQI"] == 33 and "O3_8h" not in m
    assert "NO2" not in row.get("components", {})
    assert "WindSpeed" not in row and "WindSpeed" not in m
    assert quality["missing_codes"] == ["002"] and "002" in note and "CO" in note


def test_blank_records_are_not_claimed_as_platform_fill():
    rows, quality, note = normalize([{"NO2": "—", "PM2_5": None}], get_data_standardizer(), "city")
    assert quality["no_valid_concentration"] == 1 and "原因未确认" in note
    assert "is_filled" not in rows[0]


@pytest.mark.parametrize("value", [None, {}, "oops", [None], [{}]])
def test_malformed_is_not_empty(value):
    for parse in (require_rows, _extract_report_records):
        with pytest.raises(ValueError):
            parse(value)
        assert parse([]) == []


def test_filter_preserves_decimal_projection():
    assert _normalize_pollutant_codes(["PM2.5"]) == ["pm2_5", "PM2_5_Decimal"]
    assert float(_pm25_reporting_value({"PM2_5": 21, "PM2_5_Decimal": 21.4})) == 21.4


def test_segment_invalid_payload_and_real_request(monkeypatch):
    client = object.__new__(GDSuncereAPIClient)
    calls = []
    def request(endpoint, params, method):
        calls.append(dict(params))
        return {"success": True, "result": [{"Code": "001"}] if len(calls) == 1 else None}
    monkeypatch.setattr(client, "_make_request", request)
    result = client.query_city_day_data(["001"], "2020-12-31", "2021-01-01",
                                        data_type=1, ns_type=1, cal_area_type=3)
    assert len(calls) == 2
    assert all(c["nsType"] == 1 and c["calAreaType"] == 3 and "skipCount" not in c for c in calls)
    assert result["failed_segments"][0]["start"] == "2021-01-01"
    assert result["result"] == [{"Code": "001"}]
    assert client.query_city_day_data(["001"], "2020-12-31", "2021-01-01", data_type=1)["success"] is False

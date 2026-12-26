import pytest

from app.tools.jiangsu.review_station_selection import (
    select_district_stations, select_nearby_city_stations,
)


def row(code, district="D1", lon=120, lat=32, city="C1"):
    return {"stationCode": code, "districtCode": district, "districtName": "同名区",
            "cityCode": city, "cityName": city, "longitude": lon, "latitude": lat,
            "stationTypeName": "省控"}


def test_same_district_excludes_closer_outside_stations_and_sorts_all_neighbors():
    rows = [row("target"), row("outside", "D2", 120.001)]
    rows += [row(str(i), lon=120 + i / 100) for i in range(8, 0, -1)]
    rows += [row("1", lon=120.01), row("other-city", "D3", 120.002, city="C2")]
    selected = select_district_stations({"station_code": "target"}, rows)
    assert selected["station_codes"] == [str(i) for i in range(1, 9)] + ["target"]
    assert selected["nearest_station_code"] == "1"
    assert selected["comparison_stations"][0]["distance_km"] == pytest.approx(0.943, abs=0.002)
    assert selected["distance_ranking_complete"] is True


def test_unknown_coordinates_do_not_claim_absolute_nearest():
    selected = select_district_stations({"station_code": "target"}, [
        row("target"), row("known", lon=120.1), row("unknown", lon="NaN"), row("zero", lon=0, lat=0),
    ])
    assert selected["nearest_station_code"] == "known"
    assert selected["distance_ranking_complete"] is False
    assert selected["comparison_stations"][1]["distance_km"] is None
    assert "仅指" in selected["selection_note"]
    no_origin = select_district_stations({"station_code": "target"}, [row("target", lon=""), row("known")])
    assert no_origin["nearest_station_code"] is None


def test_missing_district_never_expands_to_city():
    with pytest.raises(ValueError, match="区县"):
        select_district_stations({"station_code": "absent", "city_name": "南京市"}, [])
    selected = select_district_stations({"station_code": "target"}, [row("target")])
    assert selected["comparison_stations"] == []


def test_name_fallback_requires_both_city_and_district():
    selected = select_district_stations({"station_code": "absent", "city_name": "C1", "district_name": "同名区"}, [
        row("same"), row("other", city="C2"),
    ])
    assert selected["station_codes"] == ["same", "absent"]


def test_same_district_comparison_excludes_non_provincial_station_types():
    selected = select_district_stations({"station_code": "target"}, [
        row("target"),
        row("national", lon=120.001) | {"stationTypeName": "国控"},
        row("township", lon=120.002) | {"stationTypeName": "乡镇"},
        row("provincial", lon=120.003),
    ])
    assert [item["station_code"] for item in selected["comparison_stations"]] == ["provincial"]
    assert all(item["station_type"] == "省控" for item in selected["comparison_stations"])


def test_nearby_city_fallback_keeps_nearest_two_provincial_stations_across_districts():
    rows = [row("target", lon=120, lat=32, district="D0")]
    # 其他区县但同市，按距离由近到远；含一个国控站与一个外市站要排除
    rows += [row("far", lon=121.0, lat=32, district="D2"), row("near", lon=120.01, lat=32, district="D1")]
    rows += [row("national", lon=120.001, lat=32, district="D1") | {"stationTypeName": "国控"},
             row("elsewhere", lon=121.5, lat=32, district="D3", city="C2")]
    selected = select_nearby_city_stations({"station_code": "target"}, rows)
    assert selected["comparison_scope"] == "same_city_nearest"
    assert [item["station_code"] for item in selected["comparison_stations"]] == ["near", "far"]
    assert selected["station_codes"] == ["near", "far", "target"]
    assert selected["nearest_station_code"] == "near"
    assert selected["distance_ranking_complete"] is True
    assert "同区无其他省控站" in selected["selection_note"]


def test_nearby_city_fallback_defaults_to_code_order_without_coordinates():
    rows = [row("target", lon="", lat=""), row("b", lon=120.1), row("a", lon=120.05)]
    selected = select_nearby_city_stations({"station_code": "target"}, rows)
    assert [item["station_code"] for item in selected["comparison_stations"]] == ["a", "b"]
    assert selected["nearest_station_code"] is None
    assert selected["distance_ranking_complete"] is False
    assert "缺少经纬度" in selected["selection_note"]
    empty = select_nearby_city_stations({"station_code": "target"}, [row("target")])
    assert empty["comparison_stations"] == []
    assert "都未找到" in empty["selection_note"]

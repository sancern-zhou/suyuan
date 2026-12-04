"""组分站坐标回退目录单测（sup_station_geo + 引擎站元数据接线）。"""

import math

import pytest

from app.services.ops_audit import sup_station_geo
from app.services.ops_audit.sup_station_geo import (
    fill_missing_station_coordinates,
    load_sup_station_coordinates,
)


@pytest.fixture(autouse=True)
def _reset_coordinate_cache():
    sup_station_geo._COORDINATES_CACHE = None
    yield
    sup_station_geo._COORDINATES_CACHE = None


# ---------------------------------------------------------------------------
# 静态目录加载（真实 geo_mappings.json）
# ---------------------------------------------------------------------------


def test_load_real_catalog_covers_component_stations():
    table = load_sup_station_coordinates()
    assert len(table) >= 99
    for name, (lon, lat) in table.items():
        assert 109.0 <= lon <= 122.0, name
        assert 20.0 <= lat <= 26.0, name
    # 台账派生与外部核对的关键站抽查
    assert "博罗石下" in table
    assert "鹤山花果山" in table
    assert "东莞市大气复合污染超级监测站" in table


def test_load_real_catalog_skips_uncoordinated_entries():
    table = load_sup_station_coordinates()
    assert "江门市环境空气自动监测系统挥发性有机物在线监测室" not in table


# ---------------------------------------------------------------------------
# fill_missing_station_coordinates
# ---------------------------------------------------------------------------


def test_fill_fills_missing_coordinates_and_records_source():
    meta = {"s1": {"station_id": "1", "station_name": "鹤山花果山", "longitude": None, "latitude": None}}
    filled = fill_missing_station_coordinates(meta)
    assert filled == ["鹤山花果山"]
    assert meta["s1"]["longitude"] == pytest.approx(112.929)
    assert meta["s1"]["latitude"] == pytest.approx(22.7279)
    assert meta["s1"]["coordinates_source"] == "geo_mappings:station_coordinates"


def test_fill_keeps_existing_ledger_coordinates():
    meta = {
        "s1": {"station_id": "1", "station_name": "鹤山花果山", "longitude": "113.0", "latitude": "22.0"},
        "s2": {"station_id": "2", "station_name": "鹤山花果山", "longitude": 113.0, "latitude": None},
    }
    filled = fill_missing_station_coordinates(meta)
    assert filled == ["鹤山花果山"]  # 两值齐全不动，单缺一值仍补
    assert meta["s1"]["longitude"] == "113.0"
    assert "coordinates_source" not in meta["s1"]
    assert meta["s2"]["latitude"] == pytest.approx(22.7279)


def test_fill_ignores_unknown_station_names():
    meta = {"s1": {"station_id": "1", "station_name": "不存在的站", "longitude": None, "latitude": None}}
    assert fill_missing_station_coordinates(meta) == []
    assert meta["s1"]["longitude"] is None


def test_fill_fail_open_when_catalog_empty():
    sup_station_geo._COORDINATES_CACHE = {}
    meta = {"s1": {"station_id": "1", "station_name": "鹤山花果山", "longitude": None, "latitude": None}}
    assert fill_missing_station_coordinates(meta) == []
    assert meta["s1"]["longitude"] is None


def test_fill_treats_invalid_values_as_missing():
    meta = {
        "s1": {"station_id": "1", "station_name": "鹤山花果山", "longitude": "", "latitude": None},
        "s2": {"station_id": "2", "station_name": "鹤山花果山", "longitude": float("nan"), "latitude": 22.0},
    }
    filled = fill_missing_station_coordinates(meta)
    assert len(filled) == 2


# ---------------------------------------------------------------------------
# 引擎站元数据接线
# ---------------------------------------------------------------------------


def test_station_meta_by_id_fills_component_station():
    from app.services.ops_work_order_audit_engine import _station_meta_by_id

    stations = [
        {"STATIONID": "14", "NAME": "市监测站", "CITYNAME": "云浮市", "LONGITUDE": None, "LATITUDE": None},
        {"STATIONID": "71", "NAME": "东莞市大气复合污染超级监测站", "CITYNAME": "东莞市"},
    ]
    meta = _station_meta_by_id(stations)
    assert meta["14"]["longitude"] == pytest.approx(112.015)
    assert meta["14"]["coordinates_source"] == "geo_mappings:station_coordinates"
    assert meta["71"]["longitude"] == pytest.approx(113.7920)


def test_catalog_entries_are_finite():
    table = load_sup_station_coordinates()
    for lon, lat in table.values():
        assert not math.isnan(lon) and not math.isnan(lat)

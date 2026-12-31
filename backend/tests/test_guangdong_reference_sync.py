"""广东平台基础参考数据本地同步表、契约与语义注册回归。"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DATA_OPS = ROOT / "projects" / "guangdong" / "data-ops"
SYNC_DIR = DATA_OPS / "sync"
SEMANTIC_DIR = DATA_OPS / "semantic"


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def ref_sync():
    return _load_module(SYNC_DIR / "sync_reference_data.py", "gd_sync_reference_data")


@pytest.fixture(scope="module")
def ref_validator():
    return _load_module(SEMANTIC_DIR / "validate_reference_registry.py", "gd_validate_reference")


def test_contract_schema_and_semantic_registry_are_consistent(ref_validator):
    errors, stats = ref_validator.validate()
    assert errors == []
    assert stats == {"datasets": 3, "tables": 3, "registry_datasets": 3}
    assert ref_validator.main() == 0


def test_schema_parser_and_missing_column_validation(ref_validator, tmp_path):
    tables = ref_validator.parse_schema_columns(
        (SYNC_DIR / "reference_schema.sql").read_text(encoding="utf-8")
    )
    assert set(tables) == {
        "guangdong_ods.ref_gd_region",
        "guangdong_ods.ref_gd_city",
        "guangdong_ods.ref_gd_station",
        "guangdong_sync.reference_sync_log",
        "guangdong_sync.reference_previous",
    }
    assert {"dataset", "replaced_at", "records"} <= tables["guangdong_sync.reference_previous"]
    assert "unique_code" in tables["guangdong_ods.ref_gd_station"]
    broken = tmp_path / "broken.sql"
    broken.write_text(
        "CREATE TABLE IF NOT EXISTS guangdong_ods.ref_gd_region (region_code text PRIMARY KEY);",
        encoding="utf-8",
    )
    errors, _ = ref_validator.validate(schema_path=broken)
    assert any("DDL missing columns" in error for error in errors)


def test_normalizes_guangdong_region_city_and_station_rows(ref_sync):
    stamp = "2026-12-31 12:00:00"
    regions = ref_sync.normalize_regions([
        {"areaCode": "440000", "areaName": "广东省", "parentID": "0", "level": 1, "orderID": 1},
        {"areaCode": "440100", "areaName": "广州", "parentID": "440000", "level": 2, "orderID": 1},
        {"areaCode": "440100001", "areaName": "白云区", "parentID": "440100", "level": 3, "orderID": 1},
        {"areaCode": "440001", "areaName": "全省", "parentID": "444444", "level": 5},
        {"areaCode": "810000", "areaName": "港澳", "parentID": None, "level": None},
    ], stamp)
    assert [row["region_code"] for row in regions] == ["440000", "440001", "440100", "440100001"]
    assert all(row["fetched_at"] == stamp for row in regions)

    cities = ref_sync.normalize_cities([
        {"code": "440100", "name": "广州市", "parentId": "440000", "level": "2", "cityJC": "GZS",
         "longitude": "113.264", "latitude": "23.1291"},
        {"code": "110000", "name": "北京市", "parentId": "110000", "level": "2"},
    ], stamp)
    assert len(cities) == 1 and cities[0]["city_code"] == "440100"
    assert cities[0]["city_name"] == "广州市" and cities[0]["longitude"] == 113.264
    deduped = ref_sync.normalize_cities([
        {"code": "440100", "name": "广州市", "parentId": "440000", "level": "2", "cityJC": "GZS",
         "longitude": "113.264", "latitude": "23.1291"},
        {"code": "440100", "name": "广州市", "parentId": "440000", "level": "3"},
    ], stamp)
    assert len(deduped) == 1 and deduped[0]["level"] == 2 and deduped[0]["city_jc"] == "GZS"
    with pytest.raises(ValueError, match="名称冲突"):
        ref_sync.normalize_cities([
            {"code": "440100", "name": "广州市", "level": "2"},
            {"code": "440100", "name": "别的市", "level": "3"},
        ], stamp)
    province = ref_sync.normalize_cities([
        {"code": "440000", "name": "广东", "parentId": "440000", "level": "1"},
        {"code": "440000", "name": "广东省", "parentId": "0", "level": "3"},
    ], stamp)
    assert len(province) == 1
    assert province[0]["city_name"] == "广东省" and province[0]["parent_code"] == "0"

    station = {
        "id": 597, "positionName": "广雅中学", "areaCode": "440100",
        "uniqueCode": "440100051", "stationCode": "1001A",
        "longitude": "113.2347", "latitude": "23.1422",
        "address": "广州市荔湾区西湾路1号", "stationTypeId": 1,
        "status": True, "isPublish": True, "isMonitor": False, "isContrast": False,
        "orderID": 440100001, "updateTime": "2026-12-02T11:37:51.013",
        "cityCode": "440000", "cityName": "广东省",
        "districtCode": "440100", "districtName": "广州",
        "stationMultiTypeId": "1,13",
    }
    stations = ref_sync.normalize_stations(
        [station, {"uniqueCode": "810000001", "stationCode": "9901A", "positionName": "港澳站",
                   "areaCode": "810000", "cityCode": "810000"}],
        stamp,
        region_names={r["region_code"]: r["region_name"] for r in regions},
        city_names={c["city_code"]: c["city_name"] for c in cities},
    )
    assert len(stations) == 1
    row = stations[0]
    assert row["unique_code"] == "440100051" and row["station_code"] == "1001A"
    assert row["city_code"] == "440100" and row["city_name"] == "广州市"
    assert row["province_code"] == "440000" and row["province_name"] == "广东省"
    assert row["district_code"] == "440100" and row["district_name"] == "广州"
    assert row["status"] is True and row["is_publish"] is True
    assert row["update_time"] == "2026-12-02 11:37:51"


def test_normalizers_fail_closed_on_missing_or_duplicate_keys(ref_sync):
    stamp = "2026-12-31 12:00:00"
    with pytest.raises(ValueError, match="重复"):
        ref_sync.normalize_regions([
            {"areaCode": "440000", "areaName": "广东省"},
            {"areaCode": "440000", "areaName": "广东省"},
        ], stamp)
    with pytest.raises(ValueError, match="缺少关键字段"):
        ref_sync.normalize_stations([{"areaCode": "440100", "uniqueCode": "x"}], stamp)
    with pytest.raises(ValueError, match="未返回广东"):
        ref_sync.normalize_regions([{"areaCode": "110000", "areaName": "北京市"}], stamp)


def test_build_and_write_snapshot_are_deterministic(ref_sync, tmp_path):
    fixtures = {
        "/api/airprovinceproduct/AirCityProductBase/GetBSDRegionAsync": [
            {"areaCode": "440000", "areaName": "广东省", "parentID": "0", "level": 1},
            {"areaCode": "440100", "areaName": "广州", "parentID": "440000", "level": 2},
            {"areaCode": "440100001", "areaName": "白云区", "parentID": "440100", "level": 3},
        ],
        "/api/airprovinceproduct/AirCityProductBase/GetBSDCityAsync": [
            {"code": "440100", "name": "广州市", "parentId": "440000", "level": "2"},
        ],
        "/api/airprovinceproduct/AirCityProductBase/GetAllBSDStationAsync": [
            {"id": 597, "positionName": "广雅中学", "areaCode": "440100",
             "uniqueCode": "440100051", "stationCode": "1001A",
             "status": True, "cityCode": "440000", "cityName": "广东省",
             "districtCode": "440100", "districtName": "广州"},
        ],
    }

    def fetch(endpoint):
        return fixtures[endpoint]

    snapshot = ref_sync.build_snapshot(fetch, fetched_at=dt.datetime(2026, 12, 31, 12, 0, 0))
    assert snapshot["fetched_at"] == "2026-12-31 12:00:00"
    assert {name: payload["row_count"] for name, payload in snapshot["datasets"].items()} == {
        "ref_gd_region": 3, "ref_gd_city": 1, "ref_gd_station": 1,
    }
    specs = ref_sync._load_dataset_specs()
    for dataset, payload in snapshot["datasets"].items():
        expected = set(specs[dataset]["columns"])
        assert payload["source_row_count"] >= payload["row_count"]
        for row in payload["rows"]:
            assert set(row) == expected, dataset
    paths = ref_sync.write_snapshot(snapshot, tmp_path)
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    assert manifest["datasets"]["ref_gd_station"]["row_count"] == 1
    assert json.loads((tmp_path / "ref_gd_region.json").read_text(encoding="utf-8"))[0]["region_code"] == "440000"


def test_reference_contract_and_semantic_registry_document_boundaries():
    contract = yaml.safe_load((SYNC_DIR / "reference_datasets.yaml").read_text(encoding="utf-8"))
    registry = yaml.safe_load((SEMANTIC_DIR / "reference_registry.yaml").read_text(encoding="utf-8"))
    assert contract["sync_script"] == "sync_reference_data.py"
    assert contract["schema_file"] == "reference_schema.sql"
    station = registry["reference_datasets"]["ref_gd_station"]
    text = "\n".join(station["limitations"])
    assert "停用站点" in text and "权限" in text
    assert station["column_semantics"]["district_code"]["meaning"]
    assert registry["reference_datasets"]["ref_gd_region"]["column_semantics"]["level"]["meaning"]


def _snapshot(mod):
    stamp = "2026-12-31 12:00:00"
    datasets = {}
    for name, endpoint in mod.ENDPOINTS.items():
        count = mod.MINIMUM_ROWS[name]
        keys = [] if name == "ref_gd_station" else sorted(mod.CITY_KEYS)
        keys.extend(str(900000 + i) for i in range(count - len(keys)))
        rows = [{**dict.fromkeys(mod.DATASET_ROW_KEYS[name]), mod.DATASET_PRIMARY_KEYS[name]: key,
                 "fetched_at": stamp} for key in keys]
        datasets[name] = dict(rows=rows, row_count=count, source_row_count=count, endpoint=endpoint)
    return dict(project="guangdong", version=1, fetched_at=stamp, datasets=datasets)


@pytest.mark.parametrize("bad", ["short", "duplicate", "city", "version", "dataset"])
def test_snapshot_preflight(ref_sync, bad):
    snap = _snapshot(ref_sync)
    ref_sync.validate_snapshot(snap)
    payload = snap["datasets"]["ref_gd_station"]
    if bad == "short":
        payload["rows"] = payload["rows"][:100]
        payload["row_count"] = 100
    elif bad == "duplicate":
        payload["rows"][1] = payload["rows"][0]
    elif bad == "city":
        snap["datasets"]["ref_gd_region"]["rows"][0]["region_code"] = "449999"
    elif bad == "version":
        payload["rows"][0]["fetched_at"] = "2026-01-01"
    else:
        snap["datasets"].pop("ref_gd_city")
    with pytest.raises(ValueError):
        ref_sync.validate_snapshot(snap)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["bootstrap", "lost", "older", "third_write"])
async def test_atomic_reference_sync(ref_sync, monkeypatch, case):
    import sys
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    events = []

    @asynccontextmanager
    async def transaction():
        events.append("begin")
        try:
            yield
        except Exception:
            events.append("rollback")
            raise
        else:
            events.append("commit")

    async def execute(sql, *args):
        assert "DELETE FROM" not in sql
        if "INSERT INTO guangdong_sync.reference_previous" in sql:
            events.append("backup")

    async def fetch(sql):
        events.append("check")
        if "ref_gd_station" in sql and case in ("lost", "older"):
            return [dict(unique_code="gone" if case == "lost" else "900000",
                         fetched_at=ref_sync.dt.datetime(2027, 1, 1))]
        return []

    async def write(sql, records):
        assert events.count("check") == 3
        events.append("write")
        if case == "third_write" and events.count("write") == 3:
            raise RuntimeError("simulated")

    async def close():
        events.append("close")

    async def connect(dsn):
        return SimpleNamespace(transaction=transaction, execute=execute, fetch=fetch,
                               executemany=write, close=close)

    monkeypatch.setitem(sys.modules, "asyncpg", SimpleNamespace(connect=connect))
    if case == "bootstrap":
        assert len(await ref_sync.apply_snapshot(_snapshot(ref_sync), "fake")) == 3
        assert events.count("backup") == events.count("write") == 3
        assert events[-2:] == ["commit", "close"]
    else:
        with pytest.raises(RuntimeError if case == "third_write" else ValueError):
            await ref_sync.apply_snapshot(_snapshot(ref_sync), "fake")
        assert events[-2:] == ["rollback", "close"]
        assert events.count("write") == (3 if case == "third_write" else 0)
    assert events.count("begin") == 1


def test_low_count_is_diagnostic_only_for_dry_run(ref_sync):
    snapshot = _snapshot(ref_sync)
    payload = snapshot["datasets"]["ref_gd_station"]
    payload["rows"] = payload["rows"][:100]
    payload["row_count"] = 100
    warnings = ref_sync.validate_snapshot(snapshot, dry_run=True)
    assert len(warnings) == 1 and "100" in warnings[0] and "621" in warnings[0]
    with pytest.raises(ValueError, match="基线"):
        ref_sync.validate_snapshot(snapshot)
    payload["rows"] = []
    payload["row_count"] = 0
    with pytest.raises(ValueError):
        ref_sync.validate_snapshot(snapshot, dry_run=True)

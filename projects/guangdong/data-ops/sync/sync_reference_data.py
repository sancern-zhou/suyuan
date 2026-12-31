#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Controlled reference-data snapshot sync for Guangdong platform base APIs.

Sources (read-only platform base data; external token env credentials):
  - /api/airprovinceproduct/AirCityProductBase/GetBSDRegionAsync
  - /api/airprovinceproduct/AirCityProductBase/GetBSDCityAsync
  - /api/airprovinceproduct/AirCityProductBase/GetAllBSDStationAsync

Target tables (PostgreSQL, see reference_schema.sql and reference_datasets.yaml):
  guangdong_ods.ref_gd_region / ref_gd_city / ref_gd_station
  guangdong_sync.reference_sync_log

Safety:
  - Default mode is dry-run + optional JSON snapshot output; DB writes require --apply.
  - --apply validates all keys and upserts three datasets atomically without deleting keys.
  - Credentials are read from GD_SUNCERE_API_USERNAME / GD_SUNCERE_API_PASSWORD only.
  - The snapshot is reference data for entity resolution; it is not monitoring data,
    and it does not assert the callers's platform permissions.

Usage:
  python sync_reference_data.py --dry-run --output-dir /tmp/gd-ref
  python sync_reference_data.py --apply --dsn postgresql://...   # remote real env
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Callable, Iterable

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

HERE = Path(__file__).resolve().parent
CONTRACT_PATH = HERE / "reference_datasets.yaml"
SCHEMA_PATH = HERE / "reference_schema.sql"
DEFAULT_BASE_URL = os.environ.get("GD_SUNCERE_API_URL", "http://113.108.142.147:20161")
TOKEN_ENDPOINT = "/api/airprovinceproduct/AirCityBaseCommon/GetExternalApiToken"

ENDPOINTS = {
    "ref_gd_region": "/api/airprovinceproduct/AirCityProductBase/GetBSDRegionAsync",
    "ref_gd_city": "/api/airprovinceproduct/AirCityProductBase/GetBSDCityAsync",
    "ref_gd_station": "/api/airprovinceproduct/AirCityProductBase/GetAllBSDStationAsync",
}

DATASET_PRIMARY_KEYS = {
    "ref_gd_region": "region_code",
    "ref_gd_city": "city_code",
    "ref_gd_station": "unique_code",
}

DATASET_ROW_KEYS = {
    "ref_gd_region": (
        "region_code", "region_name", "parent_code", "level", "area_jc",
        "order_id", "longitude", "latitude", "weather_code",
        "source_endpoint", "fetched_at",
    ),
    "ref_gd_city": (
        "city_code", "city_name", "parent_code", "level", "city_jc",
        "longitude", "latitude", "source_endpoint", "fetched_at",
    ),
    "ref_gd_station": (
        "unique_code", "station_code", "station_name", "platform_id",
        "province_code", "province_name", "city_code", "city_name",
        "district_code", "district_name", "town_code", "town_name",
        "address", "longitude", "latitude", "station_type_id",
        "station_type_name", "station_multi_type_id", "status",
        "is_publish", "is_monitor", "is_contrast", "operation_unit_id",
        "operation_unit_name", "build_date", "stop_time", "update_time",
        "update_user", "order_id", "source_endpoint", "fetched_at",
    ),
}


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return str(value)
    text = str(value).strip()
    return text or None


def _to_int(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or not number.is_integer():
        return None
    return int(number)


def _to_float(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _to_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    return None


def _to_timestamp(value: Any) -> str | None:
    if value is None or value == "":
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return parsed.replace(microsecond=0).isoformat(sep=" ")


def _fetched_at_text(value: dt.datetime | None = None) -> str:
    stamp = value or dt.datetime.now()
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return stamp.replace(microsecond=0).isoformat(sep=" ")


def normalize_regions(rows: list[dict], fetched_at: str) -> list[dict]:
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("GetBSDRegionAsync 结果不是对象列表")
    result: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        code = _clean(row.get("areaCode"))
        if not code or not code.startswith("44"):
            continue
        name = _clean(row.get("areaName"))
        if not name:
            raise ValueError(f"区域记录缺少名称: {code}")
        if code in seen:
            raise ValueError(f"区域编码重复: {code}")
        seen.add(code)
        result.append({
            "region_code": code,
            "region_name": name,
            "parent_code": _clean(row.get("parentID")),
            "level": _to_int(row.get("level")),
            "area_jc": _clean(row.get("areaJC")),
            "order_id": _to_int(row.get("orderID")),
            "longitude": _to_float(row.get("longitude")),
            "latitude": _to_float(row.get("latitude")),
            "weather_code": _clean(row.get("weatherCode")),
            "source_endpoint": ENDPOINTS["ref_gd_region"],
            "fetched_at": fetched_at,
        })
    if not result:
        raise ValueError("GetBSDRegionAsync 未返回广东区域记录")
    result.sort(key=lambda row: row["region_code"])
    return result


def normalize_cities(rows: list[dict], fetched_at: str) -> list[dict]:
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("GetBSDCityAsync 结果不是对象列表")
    groups: dict[str, list[tuple[tuple, dict]]] = {}
    for index, row in enumerate(rows):
        code = _clean(row.get("code"))
        if not code or not code.startswith("44"):
            continue
        name = _clean(row.get("name"))
        if not name:
            raise ValueError(f"行政区划记录缺少名称: {code}")
        record = {
            "city_code": code,
            "city_name": name,
            "parent_code": _clean(row.get("parentId")),
            "level": _to_int(row.get("level")),
            "city_jc": _clean(row.get("cityJC")),
            "longitude": _to_float(row.get("longitude")),
            "latitude": _to_float(row.get("latitude")),
            "source_endpoint": ENDPOINTS["ref_gd_city"],
            "fetched_at": fetched_at,
        }
        # 平台 GetBSDCityAsync 实测对部分地市同时返回 level=2 与 level=3 的同码同
        # 名称记录；控制表以 city_code 为主键，按层级优先(2 优先 3)与字段完整度
        # 确定性去重。省码 440000 另实测同时有“广东”(level=1,parentId=440000)与
        # “广东省”(level=3,parentId=0)，此时优先 parentId=0 的省级全称；其他
        # 同码不同名视为冲突拒绝。
        priority = (
            record["level"] if record["level"] is not None else 99,
            0 if record["city_jc"] else 1,
            0 if record["longitude"] is not None else 1,
            0 if record["latitude"] is not None else 1,
            index,
        )
        groups.setdefault(code, []).append((priority, record))
    result: list[dict] = []
    for code, items in groups.items():
        names = {record["city_name"] for _, record in items}
        if len(names) > 1:
            canonical = [
                record for _, record in items
                if code.endswith("0000")
                and record["city_name"].endswith("省")
                and record["parent_code"] == "0"
            ]
            if len(canonical) != 1:
                listed = " / ".join(sorted(names))
                raise ValueError(f"行政区划编码重复且名称冲突: {code} -> {listed}")
            result.append(canonical[0])
            continue
        result.append(min(items, key=lambda item: item[0])[1])
    if not result:
        raise ValueError("GetBSDCityAsync 未返回广东行政区划记录")
    result.sort(key=lambda row: row["city_code"])
    return result


def _station_is_guangdong(row: dict) -> bool:
    for key in ("areaCode", "districtCode", "cityCode", "provinceCode"):
        value = _clean(row.get(key))
        if value and value.startswith("44"):
            return True
    return _clean(row.get("cityName")) == "广东省"


def normalize_stations(
    rows: list[dict],
    fetched_at: str,
    region_names: dict[str, str] | None = None,
    city_names: dict[str, str] | None = None,
) -> list[dict]:
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("GetAllBSDStationAsync 结果不是对象列表")
    region_names = region_names or {}
    city_names = city_names or {}
    result: list[dict] = []
    seen_unique: set[str] = set()
    seen_station_codes: set[str] = set()
    for row in rows:
        if not _station_is_guangdong(row):
            continue
        unique_code = _clean(row.get("uniqueCode"))
        station_code = _clean(row.get("stationCode"))
        station_name = _clean(row.get("positionName"))
        if not unique_code or not station_code or not station_name:
            raise ValueError(
                f"站点记录缺少关键字段: unique={unique_code!r} code={station_code!r} name={station_name!r}"
            )
        if unique_code in seen_unique:
            raise ValueError(f"站点唯一编码重复: {unique_code}")
        if station_code in seen_station_codes:
            raise ValueError(f"站点编码重复: {station_code}")
        seen_unique.add(unique_code)
        seen_station_codes.add(station_code)
        area_code = _clean(row.get("areaCode"))
        city_name = city_names.get(area_code or "") or region_names.get(area_code or "")
        if not city_name:
            city_name = _clean(row.get("districtName")) if _clean(row.get("districtCode")) == area_code else None
        result.append({
            "unique_code": unique_code,
            "station_code": station_code,
            "station_name": station_name,
            "platform_id": _to_int(row.get("id")),
            "province_code": _clean(row.get("cityCode")),
            "province_name": _clean(row.get("cityName")),
            "city_code": area_code,
            "city_name": city_name,
            "district_code": _clean(row.get("districtCode")),
            "district_name": _clean(row.get("districtName")),
            "town_code": _clean(row.get("townCode")),
            "town_name": _clean(row.get("townName")),
            "address": _clean(row.get("address")),
            "longitude": _to_float(row.get("longitude")),
            "latitude": _to_float(row.get("latitude")),
            "station_type_id": _to_int(row.get("stationTypeId")),
            "station_type_name": _clean(row.get("stationTypeName")),
            "station_multi_type_id": _clean(row.get("stationMultiTypeId")),
            "status": _to_bool(row.get("status")),
            "is_publish": _to_bool(row.get("isPublish")),
            "is_monitor": _to_bool(row.get("isMonitor")),
            "is_contrast": _to_bool(row.get("isContrast")),
            "operation_unit_id": _to_int(row.get("operationUnitId")),
            "operation_unit_name": _clean(row.get("operationUnitName")),
            "build_date": _to_timestamp(row.get("buildDate")),
            "stop_time": _to_timestamp(row.get("stopTime")),
            "update_time": _to_timestamp(row.get("updateTime")),
            "update_user": _clean(row.get("updateUser")),
            "order_id": _to_int(row.get("orderID")),
            "source_endpoint": ENDPOINTS["ref_gd_station"],
            "fetched_at": fetched_at,
        })
    if not result:
        raise ValueError("GetAllBSDStationAsync 未返回广东站点记录")
    result.sort(key=lambda row: row["unique_code"])
    return result


def build_snapshot(
    fetch_fn: Callable[[str], list[dict]],
    fetched_at: dt.datetime | None = None,
) -> dict:
    """Fetch/normalize all reference datasets; fetch_fn is injectable for tests."""
    stamp = _fetched_at_text(fetched_at)
    raw_regions = fetch_fn(ENDPOINTS["ref_gd_region"])
    raw_cities = fetch_fn(ENDPOINTS["ref_gd_city"])
    raw_stations = fetch_fn(ENDPOINTS["ref_gd_station"])
    region_rows = normalize_regions(raw_regions, stamp)
    city_rows = normalize_cities(raw_cities, stamp)
    station_rows = normalize_stations(
        raw_stations,
        stamp,
        region_names={row["region_code"]: row["region_name"] for row in region_rows},
        city_names={row["city_code"]: row["city_name"] for row in city_rows},
    )
    return {
        "version": 1,
        "project": "guangdong",
        "fetched_at": stamp,
        "datasets": {
            "ref_gd_region": {
                "endpoint": ENDPOINTS["ref_gd_region"],
                "source_row_count": len(raw_regions),
                "row_count": len(region_rows),
                "rows": region_rows,
            },
            "ref_gd_city": {
                "endpoint": ENDPOINTS["ref_gd_city"],
                "source_row_count": len(raw_cities),
                "row_count": len(city_rows),
                "rows": city_rows,
            },
            "ref_gd_station": {
                "endpoint": ENDPOINTS["ref_gd_station"],
                "source_row_count": len(raw_stations),
                "row_count": len(station_rows),
                "rows": station_rows,
            },
        },
    }


def write_snapshot(snapshot: dict, output_dir: str | Path) -> dict[str, Path]:
    target = Path(output_dir)
    target.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    manifest = {
        "version": snapshot.get("version"),
        "project": snapshot.get("project"),
        "fetched_at": snapshot.get("fetched_at"),
        "datasets": {},
    }
    for name, payload in snapshot["datasets"].items():
        rows = payload["rows"]
        file_path = target / f"{name}.json"
        file_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        paths[name] = file_path
        manifest["datasets"][name] = {
            "endpoint": payload["endpoint"],
            "source_row_count": payload.get("source_row_count"),
            "row_count": len(rows),
            "file": file_path.name,
        }
    manifest_path = target / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    paths["manifest"] = manifest_path
    return paths


def _load_dataset_specs() -> dict[str, dict]:
    if yaml is None:
        raise RuntimeError("PyYAML 不可用，无法加载 reference_datasets.yaml")
    data = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8")) or {}
    specs = data.get("datasets") or {}
    if set(specs) != set(DATASET_ROW_KEYS):
        raise RuntimeError("reference_datasets.yaml 与同步脚本数据集不一致")
    return specs


def _split_sql_statements(sql_text: str) -> list[str]:
    without_comments = "\n".join(
        line.split("--", 1)[0] for line in sql_text.splitlines()
    )
    return [part.strip() for part in without_comments.split(";") if part.strip()]


def _db_value(value: Any, column_type: str) -> Any:
    if value is None:
        return None
    if column_type == "timestamp":
        if isinstance(value, dt.datetime):
            return value.replace(tzinfo=None)
        return dt.datetime.fromisoformat(str(value))
    if column_type in ("integer", "bigint"):
        return int(value)
    if column_type == "double precision":
        return float(value)
    if column_type == "boolean":
        return bool(value)
    return str(value)


# Conservative bootstrap floors from the reviewed 2026-12-31 dry run.
MINIMUM_ROWS = {"ref_gd_region": 170, "ref_gd_city": 141, "ref_gd_station": 621}
CITY_KEYS = {f"44{n:02d}00" for n in (*range(1, 10), 12, 13, 14, 15, 16, 17, 18, 19, 20, 51, 52, 53)}


def guard_keys(previous, incoming, minimum):
    """Empty previous is valid on bootstrap. A disappearance always needs review."""
    for name, keys in (("previous", previous), ("incoming", incoming)):
        if any(not isinstance(k, str) or not k.strip() or k != k.strip() for k in keys):
            raise ValueError(f"{name} contains an invalid key")
        if len(set(keys)) < len(keys):
            raise ValueError(f"{name} contains duplicate keys")
    if not incoming or len(incoming) < minimum:
        raise ValueError("快照条数低于已核对基线")
    missing = set(previous) - set(incoming)
    if missing:
        raise ValueError(f"缺少 {len(missing)} 个存量主键，停止同步并复核撤销或换码")


def validate_snapshot(snapshot, *, dry_run=False):
    warnings = []
    datasets = snapshot["datasets"]
    if snapshot.get("project") != "guangdong" or snapshot.get("version") != 1 or set(datasets) != set(ENDPOINTS):
        raise ValueError("快照项目、版本或数据集不匹配")
    dt.datetime.fromisoformat(snapshot["fetched_at"])
    for name, payload in datasets.items():
        rows = payload["rows"]
        if (payload["endpoint"] != ENDPOINTS[name] or payload["row_count"] != len(rows)
                or payload["source_row_count"] < len(rows)
                or any(row["fetched_at"] != snapshot["fetched_at"] for row in rows)):
            raise ValueError(f"{name} 快照来源、数量或版本不一致")
        keys = [row[DATASET_PRIMARY_KEYS[name]] for row in rows]
        minimum = MINIMUM_ROWS[name]
        guard_keys([], keys, 1 if dry_run else minimum)
        if len(keys) < minimum:
            warnings.append(f"{name} 仅 {len(keys)} 条，低于历史基线 {minimum}，禁止直接写库")
        if name in ("ref_gd_city", "ref_gd_region") and CITY_KEYS - set(keys):
            raise ValueError(f"{name} 缺少广东地市主键")
    return warnings


async def apply_snapshot(snapshot: dict, dsn: str) -> dict[str, dict]:
    """One transaction for all datasets, including the previous generation backup."""
    validate_snapshot(snapshot)
    import asyncpg
    specs = await asyncio.to_thread(_load_dataset_specs)
    schema = await asyncio.to_thread(SCHEMA_PATH.read_text, encoding="utf-8")
    applied = {}
    conn = await asyncpg.connect(dsn)
    try:
        for statement in _split_sql_statements(schema):
            await conn.execute(statement)
        started_at = dt.datetime.now()
        try:
            async with conn.transaction():
                # Always lock in the same order. Check all three before the first write.
                for dataset in ENDPOINTS:
                    table = specs[dataset]["table"]
                    pk = DATASET_PRIMARY_KEYS[dataset]
                    rows = snapshot["datasets"][dataset]["rows"]
                    await conn.execute(f"LOCK TABLE {table} IN SHARE ROW EXCLUSIVE MODE")
                    previous = await conn.fetch(f"SELECT {pk}, fetched_at FROM {table}")
                    guard_keys([r[pk] for r in previous], [r[pk] for r in rows], MINIMUM_ROWS[dataset])
                    stamp = dt.datetime.fromisoformat(snapshot["fetched_at"])
                    if any(r["fetched_at"] > stamp for r in previous):
                        raise ValueError("禁止旧版本覆盖较新的目录")
                for dataset in ENDPOINTS:
                    payload = snapshot["datasets"][dataset]
                    spec = specs[dataset]
                    table = spec["table"]
                    columns = list(spec["columns"])
                    column_types = {col: spec["columns"][col]["type"] for col in columns}
                    pk = DATASET_PRIMARY_KEYS[dataset]
                    rows = payload["rows"]
                    await conn.execute(
                        f"""INSERT INTO guangdong_sync.reference_previous (dataset, replaced_at, records)
                            SELECT $1, $2, COALESCE(jsonb_agg(to_jsonb(t)), '[]'::jsonb) FROM {table} t
                            ON CONFLICT (dataset) DO UPDATE SET
                            replaced_at=EXCLUDED.replaced_at, records=EXCLUDED.records""",
                        dataset, started_at,
                    )
                    placeholders = ", ".join(f"${idx + 1}" for idx in range(len(columns)))
                    updates = ", ".join(
                        f"{col} = EXCLUDED.{col}" for col in columns if col != pk
                    )
                    sql = (
                        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders}) "
                        f"ON CONFLICT ({pk}) DO UPDATE SET {updates}"
                    )
                    records = [
                        tuple(_db_value(row[col], column_types[col]) for col in columns)
                        for row in rows
                    ]
                    await conn.executemany(sql, records)
                    finished_at = dt.datetime.now()
                    await conn.execute(
                        """INSERT INTO guangdong_sync.reference_sync_log
                           (dataset, started_at, finished_at, status, rows_fetched,
                            rows_written, source_endpoint, error)
                           VALUES ($1,$2,$3,'OK',$4,$5,$6,NULL)
                           ON CONFLICT (dataset, started_at) DO UPDATE SET
                             finished_at=EXCLUDED.finished_at, status=EXCLUDED.status,
                             rows_fetched=EXCLUDED.rows_fetched, rows_written=EXCLUDED.rows_written,
                             source_endpoint=EXCLUDED.source_endpoint, error=NULL""",
                        dataset, started_at, finished_at, len(rows), len(records),
                        payload["endpoint"],
                    )
                    applied[dataset] = {"rows": len(records), "status": "OK"}
        except Exception as exc:
            try:
                await conn.execute(
                    """INSERT INTO guangdong_sync.reference_sync_log
                       (dataset, started_at, finished_at, status, rows_fetched,
                        rows_written, source_endpoint, error)
                       VALUES ($1,$2,$3,'FAILED',$4,0,$5,$6)""",
                    dataset, started_at, dt.datetime.now(),
                    len(snapshot["datasets"][dataset]["rows"]), ENDPOINTS[dataset], type(exc).__name__,
                )
            except Exception:
                pass
            raise
    finally:
        await conn.close()
    return applied


class PlatformBaseClient:
    """Minimal platform base-data GET client (env-credential only, no secret logging)."""

    def __init__(self, base_url: str | None = None, username: str | None = None,
                 password: str | None = None, timeout: int = 60):
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.username = username if username is not None else os.getenv("GD_SUNCERE_API_USERNAME", "")
        self.password = password if password is not None else os.getenv("GD_SUNCERE_API_PASSWORD", "")
        self.timeout = timeout
        self._token: str | None = None
        self._session = None

    @staticmethod
    def _valid_token(candidate: Any) -> bool:
        return (
            isinstance(candidate, str) and bool(candidate) and candidate.isascii()
            and candidate.isprintable() and not any(ch.isspace() for ch in candidate)
        )

    def _session_obj(self):
        if self._session is None:
            import requests  # lazy import
            self._session = requests.Session()
        return self._session

    def _refresh_token(self) -> str:
        if not self.username or not self.password:
            raise RuntimeError("GD_SUNCERE_API_USERNAME and GD_SUNCERE_API_PASSWORD are required")
        import requests
        session = self._session_obj()
        url = f"{self.base_url}{TOKEN_ENDPOINT}"
        headers = {"SysCode": "SunAirProvince", "syscode": "SunAirProvince"}
        params = {"UserName": self.username, "Pwd": self.password}
        invalid_message = None
        for method in ("get", "post"):
            try:
                if method == "get":
                    response = session.get(url, params=params, headers=headers, timeout=10)
                else:
                    response = session.post(url, data=params, headers=headers, timeout=10)
            except Exception as exc:
                raise RuntimeError(f"基础数据 Token 请求失败: {type(exc).__name__}") from exc
            if response.status_code != 200:
                continue
            try:
                data = response.json()
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("success") and data.get("result"):
                candidate = data["result"]
                if self._valid_token(candidate):
                    self._token = candidate
                    return candidate
                invalid_message = str(candidate)
        if invalid_message:
            raise RuntimeError(f"基础数据 Token 获取失败: {invalid_message}")
        raise RuntimeError("基础数据 Token 获取失败（GET 和 POST 均失败）")

    def fetch(self, endpoint: str) -> list[dict]:
        session = self._session_obj()
        token = self._token or self._refresh_token()
        url = f"{self.base_url}{endpoint}"
        headers = {
            "Authorization": f"Bearer {token}",
            "SysCode": "SunAirProvince",
            "syscode": "SunAirProvince",
        }
        for attempt in range(2):
            try:
                response = session.get(url, headers=headers, timeout=self.timeout)
            except Exception as exc:
                raise RuntimeError(f"基础数据请求失败 {endpoint}: {type(exc).__name__}") from exc
            if response.status_code == 401 and attempt == 0:
                self._token = None
                token = self._refresh_token()
                headers["Authorization"] = f"Bearer {token}"
                continue
            if response.status_code != 200:
                raise RuntimeError(f"基础数据请求失败 {endpoint}: HTTP {response.status_code}")
            try:
                data = response.json()
            except ValueError as exc:
                raise RuntimeError(f"基础数据响应非 JSON: {endpoint}") from exc
            if not isinstance(data, dict) or data.get("success") is not True:
                message = data.get("msg") if isinstance(data, dict) else None
                raise RuntimeError(f"基础数据响应失败 {endpoint}: {message or 'success!=true'}")
            rows = data.get("result")
            if not isinstance(rows, list):
                raise RuntimeError(f"基础数据响应 result 不是列表: {endpoint}")
            return rows
        raise RuntimeError(f"基础数据请求失败 {endpoint}: unauthorized")


def _resolve_dsn(explicit: str | None, config_path: str | None) -> str | None:
    if explicit:
        return explicit
    env_dsn = os.getenv("GUANGDONG_REF_DATABASE_URL")
    if env_dsn:
        return env_dsn.strip()
    path = Path(config_path) if config_path else (HERE / "sync_config.json")
    if path.is_file():
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
            dsn = (cfg.get("target") or {}).get("dsn")
            return str(dsn).strip() if dsn else None
        except (OSError, ValueError):
            return None
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync Guangdong platform base reference data")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="fetch/normalize and optionally write JSON only")
    mode.add_argument("--apply", action="store_true", help="write full snapshots into PostgreSQL")
    parser.add_argument("--output-dir", help="optional directory for JSON snapshot files")
    parser.add_argument("--dsn", help="PostgreSQL DSN for --apply (or env GUANGDONG_REF_DATABASE_URL / sync_config.json)")
    parser.add_argument("--config", help="runtime sync_config.json path")
    parser.add_argument("--base-url", help="platform base URL (default GD_SUNCERE_API_URL)")
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args(argv)

    if args.apply and args.output_dir:
        pass  # allowed: persist snapshot for audit, then apply
    apply = bool(args.apply)
    if apply:
        dsn = _resolve_dsn(args.dsn, args.config)
        if not dsn:
            print("ERROR: --apply 需要 --dsn、GUANGDONG_REF_DATABASE_URL 或 sync_config.json target.dsn")
            return 2

    client = PlatformBaseClient(base_url=args.base_url, timeout=args.timeout)
    try:
        snapshot = build_snapshot(client.fetch)
        warnings = validate_snapshot(snapshot, dry_run=not apply)
    except Exception as exc:
        print(f"REFERENCE_SYNC_FAILED: {exc}")
        return 1
    summary: dict[str, Any] = {
        "mode": "apply" if apply else "dry-run",
        "warnings": warnings,
        "fetched_at": snapshot["fetched_at"],
        "datasets": {name: payload["row_count"] for name, payload in snapshot["datasets"].items()},
    }
    if args.output_dir:
        paths = write_snapshot(snapshot, args.output_dir)
        summary["snapshot_dir"] = str(Path(args.output_dir).resolve())
        summary["files"] = sorted(path.name for path in paths.values())
    if apply:
        try:
            applied = asyncio.run(apply_snapshot(snapshot, dsn))
            summary["applied"] = applied
        except Exception as exc:
            print(f"REFERENCE_APPLY_FAILED: {exc}")
            return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

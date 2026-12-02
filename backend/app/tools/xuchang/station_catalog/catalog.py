"""
许昌空气监测站点目录

数据源：
- 大气环境监测数据接口中台：
  - 乡镇站：v_t_d_src 视图 distinct（站点编码为自定义编码，归属区县从站点名称前缀解析）
  - 国控站：station 表 areacode=411000
  - 区县：region 表 4110 前缀 level>=3
- 河南省实时发布系统（ssfb）：许昌县级站（市控/省控，剔除国控）与
  全省城市/区县目录（含济源），用于 SsfbCityHour/SsfbSiteHour 等采集
  表的编码解析。
- 许昌市空气质量管控平台：办事处站（tstype=9）与省控站（tstype=3），
  含归属、坐标和在线状态；中台隐藏清单只约束中台乡镇目录，不屏蔽这些来源。

目录构建结果缓存到 data registry，TTL 默认 7 天。
"""
from __future__ import annotations

import json
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

import structlog

from app.integrations.xuchang.henan_ssfb_client import (
    HenanSsfbClient,
    HenanSsfbError,
    city_groups_from_tree,
    site_leaves_from_tree,
)
from app.tools.xuchang.airdata_platform.client import (
    DATA_VIEW_QUERY_FIELDS,
    get_airdata_platform_client,
)
from app.utils.path_config import get_data_registry

from .coordinates import load_station_coordinates, normalize_station_name

logger = structlog.get_logger()

CITY_NAME = "许昌市"
CITY_CODE = "411000"
CITY_AREA_PREFIX = "4110"

TOWNSHIP_SOURCE_VIEW = "v_t_d_src"

TOWNSHIP_CODE_SUFFIX = "B"

STATION_TYPE_NAME_MAP = {1: "国控", 2: "省控", 3: "市控", 4: "区县控", 5: "乡镇控"}

# ssfb 站点树：仅采集"县级"根下许昌市的县级站（SK 市控/SCK 省控，GK 国控剔除）。
SSFB_SITE_TREE_ROOT = "县级"
SSFB_TARGET_CITIES = {"许昌市"}
SSFB_EXCLUDED_SITE_TYPES = {"GK"}
SSFB_SITE_TYPE_NAME_MAP = {"SK": "县级市控", "SCK": "县级省控"}

ZONE_NAME_ALIASES = ("示范区",)

CACHE_DIR_NAME = "xuchang_station_catalog"
CACHE_FILE_NAME = "catalog_cache.json"
CACHE_TTL_HOURS = 168.0
CATALOG_SCHEMA_VERSION = 2
TOWNSHIP_COORDINATES_FILE = Path(__file__).with_name("township_coordinates.tsv")
OFFICE_COORDINATES_FILE = Path(__file__).with_name("office_coordinates.tsv")
SHENGKONG_COORDINATES_FILE = Path(__file__).with_name("shengkong_coordinates.tsv")
HIDDEN_STATIONS_FILE = Path(__file__).with_name("hidden_stations.txt")


class StationCatalogError(RuntimeError):
    """站点目录构建或解析失败"""


def split_township_name(
    station_name: str, district_names: list[str]
) -> tuple[str, str]:
    """从乡镇站名称中拆出（归属区县, 乡镇名），按最长前缀匹配"""
    candidates = sorted(set(district_names) | set(ZONE_NAME_ALIASES), key=len, reverse=True)
    for district in candidates:
        district = str(district or "").strip()
        if district and station_name.startswith(district):
            return district, station_name[len(district):].strip()
    return "", station_name


def cache_path():
    return get_data_registry() / CACHE_DIR_NAME / CACHE_FILE_NAME


def _normalize_station_name(value: Any) -> str:
    """Normalize names shared by the platform view and the coordinate table."""
    return "".join(str(value or "").split()).replace("臺", "台")


@lru_cache(maxsize=1)
def load_township_coordinates() -> dict[str, dict[str, Any]]:
    """Load the supplied township coordinate table shipped with the tool."""
    coordinates: dict[str, dict[str, Any]] = {}
    try:
        lines = TOWNSHIP_COORDINATES_FILE.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        logger.warning("xuchang_township_coordinates_read_failed", error=str(exc))
        return coordinates

    for line in lines:
        if not line or line.startswith("#"):
            continue
        # The checked-in asset is TSV; tolerate the escaped separator used by
        # older generated copies as well.
        fields = line.split("\t") if "\t" in line else line.split(r"\t")
        if len(fields) != 4:
            continue
        name, address, longitude, latitude = (item.strip() for item in fields)
        try:
            lon = float(longitude)
            lat = float(latitude)
        except ValueError:
            continue
        record = {"address": address, "longitude": lon, "latitude": lat}
        coordinates[_normalize_station_name(name)] = record
        # Platform deployments have used both full administrative prefixes
        # and the shorter town name in the township view.
        for prefix in ("许昌市", "禹州市", "长葛市", "鄢陵县", "襄城县", "建安区", "示范区"):
            if name.startswith(prefix):
                coordinates.setdefault(_normalize_station_name(name[len(prefix):]), record)
                break
    return coordinates


def _load_platform_coordinates(path: Path) -> dict[str, dict[str, Any]]:
    """加载许昌市空气质量管控平台办事处/省控站坐标 TSV（listMap 权威拉取，GCJ-02）。

    列：站名<TAB>区县<TAB>经度<TAB>纬度；键用与 township 表相同的
    归一化（去空白、臺->台）。
    """
    coordinates: dict[str, dict[str, Any]] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        logger.warning("xuchang_platform_coordinates_read_failed",
                       file=path.name, error=str(exc))
        return coordinates
    for line in lines:
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t") if "\t" in line else line.split(r"\t")
        if len(fields) != 4:
            continue
        name, district, longitude, latitude = (item.strip() for item in fields)
        try:
            lon = float(longitude)
            lat = float(latitude)
        except ValueError:
            continue
        coordinates[_normalize_station_name(name)] = {
            "district": district,
            "longitude": lon,
            "latitude": lat,
        }
    return coordinates


@lru_cache(maxsize=1)
def load_office_coordinates() -> dict[str, dict[str, Any]]:
    """办事处站（tstype=9，31 个街道办事处）坐标表。"""
    return _load_platform_coordinates(OFFICE_COORDINATES_FILE)


@lru_cache(maxsize=1)
def load_shengkong_coordinates() -> dict[str, dict[str, Any]]:
    """省控站（tstype=3，8 站）坐标表。"""
    return _load_platform_coordinates(SHENGKONG_COORDINATES_FILE)


@lru_cache(maxsize=1)
def load_hidden_stations() -> dict[str, str]:
    """加载暂时隐藏的站点清单（编码 -> 站点名称）。

    用于排除中台已登记但长期无数据上报的街道站；清单文件带注释说明
    隐藏原因与恢复办法，站点恢复上报后删除对应行即可恢复展示。
    此清单只作用于中台乡镇目录，不屏蔽旧云平台已恢复采集的同名站点。
    """
    hidden: dict[str, str] = {}
    try:
        lines = HIDDEN_STATIONS_FILE.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        logger.warning("xuchang_hidden_stations_read_failed", error=str(exc))
        return hidden

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        code, _, comment = stripped.partition("#")
        code = code.strip()
        if code:
            hidden[code.upper()] = comment.strip()
    return hidden


def normalize_districts(region_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    districts: list[dict[str, Any]] = []
    for row in region_rows:
        areacode = str(row.get("areacode") or "").strip()
        areaname = str(row.get("areaname") or "").strip()
        try:
            level = int(row.get("level") or 0)
        except (TypeError, ValueError):
            level = 0
        if not areacode.startswith(CITY_AREA_PREFIX) or level < 3 or not areaname:
            continue
        districts.append({"areacode": areacode, "name": areaname})
    return sorted(districts, key=lambda item: item["areacode"])


def normalize_townships(
    rows: list[dict[str, Any]],
    district_names: list[str],
    coordinate_rows: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    townships: dict[str, dict[str, Any]] = {}
    coordinate_rows = coordinate_rows or {}
    hidden = load_hidden_stations()
    hidden_hits: list[str] = []
    for row in rows:
        code = str(row.get("code") or "").strip()
        name = str(row.get("name") or "").strip()
        if not code or not name or code in townships:
            continue
        if code.upper() in hidden:
            hidden_hits.append(code)
            continue
        district, town = split_township_name(name, district_names)
        coordinate = coordinate_rows.get(_normalize_station_name(name)) or coordinate_rows.get(
            _normalize_station_name(town)
        ) or {}
        townships[code] = {
            "station_code": code,
            "station_name": name,
            "district": district,
            "city": CITY_NAME,
            "station_type": "township",
            "type_name": "乡镇站",
            "longitude": coordinate.get("longitude"),
            "latitude": coordinate.get("latitude"),
            "address": coordinate.get("address", ""),
            "coordinate_source": "township_coordinates.xlsx" if coordinate else None,
            "data_source": f"airdata_platform:{TOWNSHIP_SOURCE_VIEW}",
        }
    if hidden_hits:
        logger.info(
            "xuchang_townships_hidden_filtered",
            count=len(hidden_hits),
            codes=hidden_hits,
        )
    return sorted(
        townships.values(), key=lambda item: (item["district"], item["station_name"])
    )


def normalize_regular_stations(
    rows: list[dict[str, Any]],
    districts: list[dict[str, Any]],
    station_coordinates: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    districts_by_code = {item["areacode"]: item["name"] for item in districts}
    station_coordinates = station_coordinates or {}
    stations: dict[str, dict[str, Any]] = {}
    for row in rows:
        code = str(row.get("stationcode") or "").strip()
        if not code or code.upper().endswith(TOWNSHIP_CODE_SUFFIX):
            continue
        try:
            type_id = int(row.get("stationtypeid") or 0)
        except (TypeError, ValueError):
            type_id = 0
        name = str(row.get("positionname") or "").strip() or code
        longitude = row.get("longitude")
        latitude = row.get("latitude")
        coordinate_source = None
        if longitude is None or latitude is None:
            fallback = station_coordinates.get(normalize_station_name(name)) or {}
            if fallback:
                longitude = fallback.get("longitude")
                latitude = fallback.get("latitude")
                coordinate_source = fallback.get("source")
        stations[code] = {
            "station_code": code,
            "unique_code": str(row.get("uniquecode") or "").strip(),
            "station_name": name,
            "district": districts_by_code.get(str(row.get("areacode") or "").strip(), ""),
            "city": CITY_NAME,
            "station_type": "regular",
            "type_name": STATION_TYPE_NAME_MAP.get(type_id, "国控站"),
            "longitude": longitude,
            "latitude": latitude,
            "address": str(row.get("address") or "").strip(),
            "coordinate_source": coordinate_source,
            "data_source": "airdata_platform:station",
        }
    return sorted(
        stations.values(), key=lambda item: (item["district"], item["station_name"])
    )


def normalize_county_stations(
    sites: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """把 ssfb 站点树叶子归一化为目录条目（station_type=county）。

    ``station_code`` 使用 ssfb 数字站点编码（字符串形式），并额外保留
    ``site_id`` 整数字段，供 SsfbSiteHour/SsfbSiteDay 查询直接使用。
    """
    stations: dict[str, dict[str, Any]] = {}
    for site in sites:
        site_id = int(site.get("site_id") or 0)
        name = str(site.get("site_name") or "").strip()
        if not site_id or not name or str(site_id) in stations:
            continue
        online_type = str(site.get("online_type") or "").strip()
        stations[str(site_id)] = {
            "station_code": str(site_id),
            "site_id": site_id,
            "station_name": name,
            "district": str(site.get("county") or "").strip(),
            "city": CITY_NAME,
            "station_type": "county",
            "type_name": SSFB_SITE_TYPE_NAME_MAP.get(online_type, "县级站"),
            "online_type": online_type or None,
            "longitude": None,
            "latitude": None,
            "address": "",
            "coordinate_source": None,
            "data_source": "henan_ssfb:station_tree",
        }
    return sorted(
        stations.values(), key=lambda item: (item["district"], item["station_name"])
    )


def build_henan_city_directory(tree: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """全省城市组目录：[{group_id, name, code}]，含济源市。"""
    groups = city_groups_from_tree(tree)
    return [
        {
            "group_id": group_id,
            "name": meta.get("name"),
            "code": meta.get("code"),
        }
        for group_id, meta in sorted(groups.items())
    ]


def build_henan_district_directory(tree: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """全省区县目录：[{city, name, code, system}]，system 为省辖市/县级体系。"""
    districts: dict[tuple[str, str], dict[str, Any]] = {}
    for root in tree:
        system = str(root.get("Name") or "").strip()
        for city in root.get("Children") or []:
            city_name = str(city.get("Name") or "").strip()
            if not city_name:
                continue
            for county in city.get("Children") or []:
                county_name = str(county.get("Name") or "").strip()
                if not county_name:
                    continue
                key = (city_name, county_name)
                if key in districts:
                    continue
                districts[key] = {
                    "city": city_name,
                    "name": county_name,
                    "code": str(county.get("Code") or "").strip() or None,
                    "system": system,
                }
    return sorted(districts.values(), key=lambda item: (item["city"], item["name"]))


def load_ssfb_directory(
    client: HenanSsfbClient | None = None,
) -> dict[str, Any]:
    """拉取 ssfb 目录（城市/区县/许昌县级站）；失败时降级为空块不阻断建目录。"""
    try:
        ssfb = client or HenanSsfbClient()
        city_tree = ssfb.city_tree()
        station_tree = ssfb.station_tree()
        sites = site_leaves_from_tree(
            station_tree,
            root_names={SSFB_SITE_TREE_ROOT},
            city_names=SSFB_TARGET_CITIES,
        )
        sites = [
            site for site in sites if site.get("online_type") not in SSFB_EXCLUDED_SITE_TYPES
        ]
        return {
            "henan_cities": build_henan_city_directory(city_tree),
            "henan_districts": build_henan_district_directory(station_tree),
            "county_stations": normalize_county_stations(sites),
        }
    except (HenanSsfbError, OSError, ValueError) as exc:
        logger.warning("xuchang_station_catalog_ssfb_unavailable", error=str(exc))
        return {"henan_cities": [], "henan_districts": [], "county_stations": []}


def load_oldcloud_township_directory() -> list[dict[str, Any]]:
    """许昌市空气质量管控平台乡镇目录；失败时保留中台目录，不阻断建目录。"""
    return load_oldcloud_station_directory("4")


def load_oldcloud_station_directory(tstype: str) -> list[dict[str, Any]]:
    """按平台类型读取目录，失败只降级该来源，不影响其他站网。"""
    try:
        from app.integrations.xuchang.town_cloud_client import TownCloudClient
        return TownCloudClient().fetch_station_directory(tstype)
    except Exception as exc:  # 平台验证码/网络故障不应拖垮既有中台目录
        logger.warning("xuchang_station_catalog_oldcloud_unavailable", tstype=tstype, error=str(exc))
        return []


def normalize_oldcloud_extra_stations(
    rows: list[dict[str, Any]], station_type: str
) -> list[dict[str, Any]]:
    """办事处/省控目录归一化；平台缺区县时用已核实的坐标 TSV 按站名补全。"""
    if station_type not in {"office", "shengkong"}:
        raise ValueError(f"unsupported oldcloud station type: {station_type}")
    coordinates = load_office_coordinates() if station_type == "office" else load_shengkong_coordinates()
    type_name = "办事处站" if station_type == "office" else "省控站"
    stations = []
    for row in rows:
        code = str(row.get("tsno") or "").strip()
        name = str(row.get("name") or "").strip()
        if not code or not name:
            continue
        coordinate = coordinates.get(_normalize_station_name(name)) or {}
        district = str(row.get("countyIdStr") or "").strip() or str(coordinate.get("district") or "")
        stations.append({
            "station_code": code,
            "station_name": name,
            "district": district,
            "city": CITY_NAME,
            "station_type": station_type,
            "type_name": type_name,
            "longitude": coordinate.get("longitude"),
            "latitude": coordinate.get("latitude"),
            "address": str(row.get("address") or "").strip(),
            "coordinate_source": f"oldcloud:{station_type}_coordinates.tsv" if coordinate else None,
            "data_source": "oldcloud:airNetwork/page",
            "platform_station_code": code,
            "platform_data_source": "oldcloud:airNetwork/page",
            "platform_networking_status": row.get("networkingStatusStr"),
            "platform_collection_time": row.get("collectionTime"),
        })
    return sorted(stations, key=lambda item: (item["district"], item["station_name"]))


def merge_oldcloud_townships(
    townships: list[dict[str, Any]], platform_rows: list[dict[str, Any]], district_names: list[str]
) -> list[dict[str, Any]]:
    """按正式站名关联中台 10xxB 与许昌市空气质量管控平台数字站码，保留两种采集编码。"""
    by_name = {
        _normalize_station_name(item.get("station_name")): item for item in townships
    }
    hidden = load_hidden_stations()
    hidden_names = {_normalize_station_name(name) for name in hidden.values()}
    for row in platform_rows:
        code = str(row.get("tsno") or "").strip()
        name = str(row.get("name") or "").strip()
        if not code or not name or code.upper() in hidden or _normalize_station_name(name) in hidden_names:
            continue
        item = by_name.get(_normalize_station_name(name))
        if item is None:
            district, _ = split_township_name(name, district_names)
            item = {
                "station_code": code, "station_name": name, "district": district,
                "city": CITY_NAME, "station_type": "township", "type_name": "乡镇站",
                "longitude": None, "latitude": None, "address": "",
                "coordinate_source": None, "data_source": "oldcloud:airNetwork/page",
            }
            townships.append(item)
            by_name[_normalize_station_name(name)] = item
        item["platform_station_code"] = code
        item["platform_data_source"] = "oldcloud:airNetwork/page"
        item["platform_networking_status"] = row.get("networkingStatusStr")
        item["platform_collection_time"] = row.get("collectionTime")
    return sorted(townships, key=lambda item: (item["district"], item["station_name"]))


def build_catalog() -> dict[str, Any]:
    """从中台拉取并构建站点目录（不读缓存）"""
    client = get_airdata_platform_client()

    region_rows = client.query_page("region", size=1000)["rows"]
    districts = normalize_districts(region_rows)
    district_names = [item["name"] for item in districts]

    town_rows = client.query_all(
        TOWNSHIP_SOURCE_VIEW,
        selected_fields=list(DATA_VIEW_QUERY_FIELDS),
        max_rows=5000,
    )["rows"]
    coordinate_rows = load_township_coordinates()
    station_coordinates = load_station_coordinates()
    station_rows = client.query_page(
        "station",
        filters=[
            {
                "field": "areacode",
                "operator": "like",
                "value": f"{CITY_AREA_PREFIX}%",
            }
        ],
        size=1000,
    )["rows"]

    townships = normalize_townships(town_rows, district_names, coordinate_rows)
    townships = merge_oldcloud_townships(
        townships, load_oldcloud_township_directory(), district_names
    )
    return {
        "schema_version": CATALOG_SCHEMA_VERSION,
        "generated_at": time.time(),
        "city": {"name": CITY_NAME, "areacode": CITY_CODE},
        "districts": districts,
        "townships": townships,
        "regular_stations": normalize_regular_stations(
            station_rows, districts, station_coordinates
        ),
        "office_stations": normalize_oldcloud_extra_stations(
            load_oldcloud_station_directory("9"), "office"
        ),
        "shengkong_stations": normalize_oldcloud_extra_stations(
            load_oldcloud_station_directory("3"), "shengkong"
        ),
        "hidden_station_count": len(load_hidden_stations()),
        **load_ssfb_directory(),
    }


def load_catalog(force_refresh: bool = False) -> dict[str, Any]:
    """加载站点目录：缓存未过期直接返回，否则重建并写缓存"""
    path = cache_path()
    if not force_refresh:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            generated_at = float(payload.get("generated_at") or 0)
            has_stations = payload.get("townships") or payload.get("regular_stations")
            # 部署目录扩展前生成的旧缓存缺少 ssfb 城市块，视为过期触发重建。
            has_henan_directory = payload.get("henan_cities") is not None
            # 旧缓存没有许昌市空气质量管控平台数字站码时重建，避免站名/辖区补全等待 7 天 TTL。
            has_platform_codes = any(
                item.get("platform_station_code") for item in payload.get("townships") or []
            )
            if (
                payload.get("schema_version") == CATALOG_SCHEMA_VERSION
                and has_stations
                and has_henan_directory
                and has_platform_codes
                and time.time() - generated_at < CACHE_TTL_HOURS * 3600
            ):
                payload["hidden_station_count"] = len(load_hidden_stations())
                payload["from_cache"] = True
                return payload
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("xuchang_station_catalog_cache_read_failed", error=str(exc))

    catalog = build_catalog()
    # 清单可能在不重建目录时被运维修改；以当前文件为准，避免陈旧元数据
    # 继续暗示有效旧云平台站点仍被隐藏。
    catalog["hidden_station_count"] = len(load_hidden_stations())
    catalog["from_cache"] = False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        logger.warning("xuchang_station_catalog_cache_write_failed", error=str(exc))
    return catalog


def iter_stations(catalog: dict[str, Any], station_type: str = "all") -> list[dict[str, Any]]:
    stations: list[dict[str, Any]] = []
    if station_type in ("all", "township"):
        stations.extend(catalog.get("townships") or [])
    if station_type in ("all", "regular"):
        stations.extend(catalog.get("regular_stations") or [])
    if station_type in ("all", "county"):
        stations.extend(catalog.get("county_stations") or [])
    if station_type in ("all", "office"):
        stations.extend(catalog.get("office_stations") or [])
    if station_type in ("all", "shengkong"):
        stations.extend(catalog.get("shengkong_stations") or [])
    return stations


def resolve_stations(
    catalog: dict[str, Any],
    station_names: list[str] | None = None,
    station_codes: list[str] | None = None,
    districts: list[str] | None = None,
    station_type: str = "all",
) -> list[dict[str, Any]]:
    """按名称（模糊）/编码/区县解析站点，编码支持站点编码与唯一编码"""
    pool = iter_stations(catalog, station_type)

    wanted_names = [str(item or "").strip() for item in (station_names or []) if str(item or "").strip()]
    wanted_codes = {str(item or "").strip() for item in (station_codes or []) if str(item or "").strip()}
    wanted_districts = [str(item or "").strip() for item in (districts or []) if str(item or "").strip()]

    def _district_match(payload: dict[str, Any]) -> bool:
        if not wanted_districts:
            return True
        district = str(payload.get("district") or "")
        return any(
            district == want
            or district.startswith(want)
            or want.startswith(district)
            for want in wanted_districts
            if district
        )

    def _name_match(payload: dict[str, Any]) -> bool:
        if not wanted_names:
            return False
        name = str(payload.get("station_name") or "")
        return any(want == name or want in name or name.endswith(want) for want in wanted_names)

    matched: list[dict[str, Any]] = []
    seen: set = set()
    has_name_or_code_filter = bool(wanted_names or wanted_codes)
    for payload in pool:
        if has_name_or_code_filter:
            code_hit = bool(wanted_codes) and (
                str(payload.get("station_code") or "") in wanted_codes
                or str(payload.get("platform_station_code") or "") in wanted_codes
                or str(payload.get("unique_code") or "") in wanted_codes
            )
            if not (code_hit or _name_match(payload)):
                continue
        if not _district_match(payload):
            continue
        key = str(payload.get("station_code"))
        if key in seen:
            continue
        seen.add(key)
        matched.append(payload)
    return matched


def henan_cities(catalog: dict[str, Any], names: list[str] | None = None) -> list[dict[str, Any]]:
    """全省城市组目录，可按名称（模糊）过滤。"""
    wanted = [str(item or "").strip() for item in (names or []) if str(item or "").strip()]
    rows = catalog.get("henan_cities") or []
    if not wanted:
        return list(rows)
    return [
        row
        for row in rows
        if any(
            want in str(row.get("name") or "")
            or str(row.get("name") or "").endswith(want)
            for want in wanted
        )
    ]


def henan_districts(catalog: dict[str, Any], cities: list[str] | None = None) -> list[dict[str, Any]]:
    """全省区县目录，可按所属城市（模糊）过滤。"""
    wanted = [str(item or "").strip() for item in (cities or []) if str(item or "").strip()]
    rows = catalog.get("henan_districts") or []
    if not wanted:
        return list(rows)
    return [
        row
        for row in rows
        if any(
            want in str(row.get("city") or "")
            or str(row.get("city") or "").endswith(want)
            for want in wanted
        )
    ]

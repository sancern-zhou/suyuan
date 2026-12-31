"""广东平台站点统计、排名与告警查询执行逻辑。

接口依据：
- StationDataStatisticQueryService（统计/排名）：传输率、有效率、接收率、
  实时数据状态、臭氧排名、超标天、站点/区县/城市排名。
- StationIntegrateAppService（站房一体化）：告警日志与当日告警态势。

所有数值、排名与时间限制均由适配层校验；保留 null，不将缺失或占位值折算为 0。
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from typing import Any, Callable, Iterable

import structlog

from app.services.gd_suncere_api_client import get_gd_suncere_api_client
from app.tools.guangdong.query_result_status import close_candidates, sanitize_error_text
from app.tools.query.query_gd_suncere.tool import GeoMappingResolver

from .normalize import (
    RANK_SENTINEL,
    add_field_status,
    clean_text,
    empty_field_stats,
    normalize_time_text,
    parse_number,
    parse_rank,
    snake_key,
)

logger = structlog.get_logger()

INTERNAL_PAGE_SIZE = 500
MAX_RATE_ROWS = 20000
MAX_OBJECTS = 100
MAX_RESOLVED_STATIONS = 200
MAX_RATE_RANGE_DAYS = 366
MAX_RANK_RANGE_DAYS = 366
MAX_ALARM_RANGE_DAYS = 31
MAX_ALARM_ROWS = 20000
STATION_TYPE_CHOICES = (
    "国控", "省控", "市控", "区县控", "乡镇控",
    "其他", "背景站", "区域站", "交通站", "专项站",
)

RATE_LABELS = {
    "transfer_rate": "传输率",
    "effective_rate": "有效率",
    "receive_rate": "接收率（日数据获取率）",
    "realtime_status": "实时小时数据与状态",
}
DATA_TYPE_LABELS = {0: "原始实况", 1: "审核实况", 2: "原始标况", 3: "审核标况"}

RATE_METRIC_FIELDS = {
    "transfer_rate": (
        ("SO2", "so2"),
        ("NO2", "no2"),
        ("PM2_5", "pm2_5"),
        ("PM10", "pm10"),
        ("CO", "co"),
        ("O3", "o3"),
    ),
    "effective_rate": (
        ("SO2", "so2"),
        ("NO2", "no2"),
        ("PM2_5", "pm2_5"),
        ("PM10", "pm10"),
        ("CO", "co"),
        ("O3", "o3"),
    ),
    "receive_rate": (
        ("SO2", "so2"),
        ("NO2", "no2"),
        ("PM2_5", "pm2_5"),
        ("PM10", "pm10"),
        ("CO", "co"),
        ("O3_8H", "o3_8h"),
        ("AQI", "aqi"),
        ("TotalReceiveRate", "totalreceiverate"),
    ),
}

REALTIME_CURRENT_FIELDS = (
    ("PM2_5", "pm2_5"),
    ("PM10", "pm10"),
    ("NO2", "no2"),
    ("SO2", "so2"),
    ("O3", "o3"),
    ("O3_8h", "o3_8h"),
    ("CO", "co"),
)
REALTIME_AVG_FIELDS = (
    ("PM2_5", "pm2_5_avg"),
    ("PM10", "pm10_avg"),
    ("NO2", "no2_avg"),
    ("SO2", "so2_avg"),
    ("CO", "co_avg"),
)
REALTIME_STATE_KEYS = (
    ("PM2_5", "pm2_5_state"),
    ("PM10", "pm10_state"),
    ("NO2", "no2_state"),
    ("SO2", "so2_state"),
    ("O3", "o3_state"),
    ("O3_8h", "o3_8h_state"),
    ("CO", "co_state"),
    ("PM2_5_Avg", "pm2_5_avg_state"),
    ("PM10_Avg", "pm10_avg_state"),
    ("NO2_Avg", "no2_avg_state"),
    ("SO2_Avg", "so2_avg_state"),
    ("CO_Avg", "co_avg_state"),
)

RANK_METRIC_SPECS = (
    ("PM2_5", "pm2_5", "PM2.5"),
    ("PM10", "pm10", "PM10"),
    ("O3_8h", "o3_8h", "O3-8h"),
    ("NO2", "no2", "NO2"),
    ("FineRate", "fine_rate", "优良率"),
    ("OverDay", "over_day", "超标天数"),
    ("PrimaryPollutant_PM2_5", "primary_pollutant_pm2_5", "PM2.5为首要污染物天数"),
    ("PrimaryPollutant_O3_8h", "primary_pollutant_o3_8h", "O3-8h为首要污染物天数"),
)
RANK_METRIC_UNITS = {
    "PM2_5": "μg/m³", "PM10": "μg/m³", "O3_8h": "μg/m³", "NO2": "μg/m³",
    "FineRate": "%", "OverDay": "天", "PrimaryPollutant_PM2_5": "天",
    "PrimaryPollutant_O3_8h": "天",
}
RANK_LABELS = {
    "station_over_day": "站点污染物超标天统计",
    "station_rank": "站点多指标排名统计",
    "station_o3_rank": "站点臭氧与超标天排序统计",
    "district_rank": "区县排名统计",
    "city_rank": "城市排名统计",
}
RANK_SCOPE_NOTE = "排名仅在本次请求对象集合内计算，不是全省/全市官方排名"
SAME_COMPARE_NOTE = "same_compare 为平台同期比（当前值/去年同期值×100，非变化率）"

ALARM_PROCESS_STATUS_MAP = {"unprocessed": "0", "processed": "1", "resolved": "2"}
ALARM_PROCESS_TEXT = {0: "未处理", 1: "已处理", 2: "已消缺"}


class PlatformDataError(RuntimeError):
    """平台响应不符合契约或统计结果无法解释。"""


def _failed(tool_name: str, message: str, metadata: dict[str, Any] | None = None):
    merged = {"tool_name": tool_name}
    if metadata:
        merged.update(metadata)
    return {
        "status": "failed",
        "success": False,
        "data": None,
        "metadata": merged,
        "summary": message,
    }


def _ensure_success(response: Any, action: str) -> dict[str, Any]:
    if not isinstance(response, dict):
        raise PlatformDataError(f"{action}响应结构异常，无法确认结果")
    if response.get("success") is not True:
        detail = clean_text(response.get("msg") or response.get("message"))
        raise PlatformDataError(f"{action}失败：{detail or '平台返回 success=false，未给出原因'}")
    return response


def _require_int(value: Any, label: str, allowed: Iterable[int], default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value not in allowed:
        raise ValueError(f"{label} 仅支持 {'、'.join(str(v) for v in allowed)}")
    return value


def _clean_objects(value: Any, label: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label} 必须为字符串数组")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value:
        if item is None:
            continue
        if isinstance(item, (dict, list, tuple, set)):
            raise ValueError(f"{label} 必须为字符串数组")
        text = str(item).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        cleaned.append(text)
    if len(cleaned) > MAX_OBJECTS:
        raise ValueError(f"{label} 一次最多 {MAX_OBJECTS} 个对象，请拆分查询")
    return cleaned


def _looks_like_station_code(text: str) -> bool:
    return bool(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{2,15}", text)
        and any(ch.isdigit() for ch in text)
        and any(ch.isalpha() for ch in text)
    )


def _dedupe(items: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item not in seen:
            result.append(item)
            seen.add(item)
    return result


def _resolve_explicit_stations(requested: list[str]) -> tuple[list[str], list[str], list[str]]:
    if not requested:
        return [], [], []
    codes, unmatched = GeoMappingResolver.resolve_station_codes_with_unmatched(requested)
    unverified: list[str] = []
    unresolved: list[str] = []
    for item in unmatched:
        if _looks_like_station_code(item):
            codes.append(item)
            unverified.append(item)
        else:
            unresolved.append(item)
    return _dedupe(codes), _dedupe(unresolved), _dedupe(unverified)


def _resolve_stations(stations: Any) -> tuple[list[str], list[str], list[str]]:
    requested = _clean_objects(stations, "stations")
    if not requested:
        raise ValueError("stations 不能为空，请提供站点名称或站点编码")
    return _resolve_explicit_stations(requested)


def _is_province_alias(text: str) -> bool:
    normalized = str(text or "").strip().replace("市", "")
    return normalized in ("广东", "广东省", "全省", "广东全省")


def _normalize_admin_name(name: Any) -> str:
    text = str(name or "").strip()
    return re.sub(r"[区县市旗]$", "", text)


def _station_city_prefix(meta: dict[str, Any], city_name_to_code: dict[str, str]) -> str | None:
    """优先用行政区划代码判定所属市，避免目录城市名个别错配。"""
    admin_code = str(meta.get("admin_code") or "").strip()
    if len(admin_code) == 6 and admin_code.isdigit():
        return admin_code[:4]
    city_name = str(meta.get("city") or "").strip()
    if not city_name:
        return None
    code = city_name_to_code.get(city_name)
    if not code:
        code = city_name_to_code.get(city_name.replace("市", ""))
    return code[:4] if code else None


def _resolve_station_scope(
    stations: Any = None,
    cities: Any = None,
    districts: Any = None,
    station_type: Any = None,
) -> dict[str, Any]:
    """解析查询站点范围：显式站点 + 城市/区县/站点类型从站点目录展开。

    用户只知城市、区县或站点类型时不必提供站点编码/名称；目录属性缺失的站点
    不会被地理筛选误命中，可通过显式站点补充。
    """
    station_list = _clean_objects(stations, "stations")
    city_list = _clean_objects(cities, "cities")
    district_list = _clean_objects(districts, "districts")
    type_text = clean_text(station_type)
    if not station_list and not city_list and not district_list and not type_text:
        raise ValueError(
            "需提供 stations，或至少提供 cities、districts、station_type 之一以解析站点范围"
        )

    explicit_codes, unresolved_stations, unverified = _resolve_explicit_stations(station_list)

    type_id: float | None = None
    type_name: str | None = None
    if type_text:
        type_id = GeoMappingResolver._parse_station_type(type_text)
        type_name = GeoMappingResolver._get_type_name(type_id)
        if str(type_text).strip() not in STATION_TYPE_CHOICES and not str(type_text).strip().replace(".", "", 1).isdigit():
            raise ValueError(
                f"station_type 仅支持：{'、'.join(STATION_TYPE_CHOICES)}（或目录类型ID）"
            )

    scope_meta: dict[str, Any] = {
        "stations_input": station_list,
        "cities_input": city_list,
        "districts_input": district_list,
        "station_type": type_text,
        "station_type_id": type_id,
        "station_type_name": type_name,
        "resolved_city_codes": [],
        "unmatched_cities": [],
        "resolved_district_codes": [],
        "unmatched_districts": [],
        "province_scope": False,
        "expanded_station_codes": [],
        "expanded_station_count": 0,
        "directory_station_count": 0,
        "directory_note": (
            "城市/区县/站点类型从本地站点目录解析；目录城市或区县属性缺失的站点不会被地理筛选命中，"
            "可用显式站点名称/编码补充"
        ),
    }
    expanded_codes: list[str] = []
    geo_filter_used = bool(city_list or district_list or type_text)

    if geo_filter_used:
        GeoMappingResolver._load_station_data_from_json()
        meta_map = getattr(GeoMappingResolver, "_station_meta_map", {}) or {}
        scope_meta["directory_station_count"] = len(meta_map)

        city_name_to_code = {
            name.replace("市", ""): code
            for name, code in GeoMappingResolver.CITY_CODE_MAP.items()
        }
        city_filter_active = bool(city_list)
        allowed_city_prefixes: set[str] = set()
        unmatched_cities: list[str] = []
        resolved_city_codes: list[str] = []
        if city_list:
            regular_cities: list[str] = []
            province_scope = False
            for city in city_list:
                if _is_province_alias(city):
                    province_scope = True
                else:
                    regular_cities.append(city)
            scope_meta["province_scope"] = province_scope
            if regular_cities:
                city_codes, unmatched_cities = GeoMappingResolver.resolve_city_codes_with_unmatched(regular_cities)
                resolved_city_codes = sorted(set(city_codes))
                allowed_city_prefixes = {code[:4] for code in resolved_city_codes}
            scope_meta["resolved_city_codes"] = resolved_city_codes
            scope_meta["unmatched_cities"] = unmatched_cities
            if province_scope:
                # 省范围由站点目录总量和单次上限约束；可与站点类型/区县组合收窄
                city_filter_active = False

        district_filter_active = bool(district_list)
        allowed_district_names: set[str] = set()
        unmatched_districts: list[str] = []
        if district_list:
            district_codes, unmatched_districts = GeoMappingResolver.resolve_district_codes_with_unmatched(district_list)
            # 用解析后的请求区县名称过滤，避免跨城市同名/模糊误纳入
            requested_names = [
                item for item in district_list
                if str(item).strip() and str(item).strip() not in unmatched_districts
                and not str(item).strip().isdigit()
            ]
            allowed_district_names = {
                _normalize_admin_name(item) for item in requested_names if item
            }
            if district_codes:
                name_by_code = getattr(GeoMappingResolver, "_district_name_by_code_from_geo", {}) or {}
                for code in district_codes:
                    name = name_by_code.get(code)
                    if name:
                        allowed_district_names.add(_normalize_admin_name(name))
            scope_meta["resolved_district_codes"] = district_codes
            scope_meta["unmatched_districts"] = unmatched_districts

        for code, meta in meta_map.items():
            if not isinstance(meta, dict):
                continue
            if type_id is not None and meta.get("type_id") != type_id:
                continue
            if city_filter_active:
                city_prefix = _station_city_prefix(meta, city_name_to_code)
                if not city_prefix or city_prefix not in allowed_city_prefixes:
                    continue
            if district_filter_active:
                district_name = _normalize_admin_name(meta.get("district"))
                if not district_name or district_name not in allowed_district_names:
                    continue
            expanded_codes.append(code)

    codes = _dedupe([*explicit_codes, *expanded_codes])
    if len(codes) > MAX_RESOLVED_STATIONS:
        raise ValueError(
            f"范围条件解析到 {len(codes)} 个站点，超过单次上限 {MAX_RESOLVED_STATIONS} 个，"
            "请缩小城市/区县范围、指定站点类型或直接提供站点名单"
        )
    scope_meta.update({
        "scope_mode": (
            "explicit+geo" if explicit_codes and geo_filter_used
            else "geo_filtered" if geo_filter_used
            else "explicit"
        ),
        "geo_filter_used": geo_filter_used,
        "expanded_station_codes": expanded_codes,
        "expanded_station_count": len(expanded_codes),
        "resolved_station_count": len(codes),
    })
    return {
        "codes": codes,
        "unresolved_stations": unresolved_stations,
        "unverified_codes": unverified,
        "scope_meta": scope_meta,
    }


def _scope_note(scope: dict[str, Any]) -> str:
    meta = scope["scope_meta"]
    if not meta.get("geo_filter_used"):
        return ""
    parts: list[str] = []
    if meta.get("cities_input"):
        if meta.get("province_scope"):
            parts.append("城市 广东全省")
        elif meta.get("resolved_city_codes"):
            parts.append("城市 " + "、".join(meta["cities_input"]))
    if meta.get("districts_input"):
        parts.append("区县 " + "、".join(meta["districts_input"]))
    if meta.get("station_type"):
        parts.append(f"站点类型 {meta['station_type_name'] or meta['station_type']}")
    scope_text = "、".join(parts) if parts else "范围条件"
    return (
        f"按{scope_text}从本地站点目录解析到 {meta.get('expanded_station_count', 0)} 个站点"
    )


def _scope_problem_notes(scope: dict[str, Any] | None) -> list[str]:
    if not scope:
        return []
    meta = scope["scope_meta"]
    notes: list[str] = []
    if scope.get("unresolved_stations"):
        notes.append("站点未在目录中匹配：" + "、".join(scope["unresolved_stations"]))
    if meta.get("unmatched_cities"):
        notes.append("城市未在目录中匹配：" + "、".join(meta["unmatched_cities"]))
    if meta.get("unmatched_districts"):
        notes.append("区县未在目录中匹配：" + "、".join(meta["unmatched_districts"]))
    if scope.get("unverified_codes"):
        notes.append("以下编码未在本地站点目录核验：" + "、".join(scope["unverified_codes"]))
    return notes


def _scope_has_unresolved(scope: dict[str, Any] | None) -> bool:
    if not scope:
        return False
    meta = scope["scope_meta"]
    return bool(
        scope.get("unresolved_stations")
        or scope.get("unverified_codes")
        or meta.get("unmatched_cities")
        or meta.get("unmatched_districts")
    )


def _scope_failure_message(scope: dict[str, Any]) -> str:
    meta = scope["scope_meta"]
    parts = _scope_problem_notes(scope)
    if not parts:
        if meta.get("geo_filter_used"):
            parts.append("范围条件未在本地站点目录匹配到站点（目录城市/区县属性缺失或该类型无站点）")
        else:
            parts.append("未提供有效站点范围")
    return "未能解析站点范围：" + "；".join(parts) + "，查询未执行"


def _attach_scope_to_result(result: dict[str, Any], scope: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(result, dict):
        return result
    metadata = result.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        result["metadata"] = metadata
    metadata["station_scope_resolution"] = scope["scope_meta"]
    if scope["scope_meta"].get("geo_filter_used") and not metadata.get("resolved_station_codes"):
        metadata["resolved_station_codes"] = scope["codes"]
    notes = _scope_problem_notes(scope)
    scope_note = _scope_note(scope)
    if result.get("status") in ("success", "partial", "empty") and (scope_note or notes):
        summary = str(result.get("summary") or "")
        if scope_note and scope_note not in summary:
            base = summary.rstrip("。") if summary else ""
            summary = f"{base}；范围解析：{scope_note}。" if base else f"范围解析：{scope_note}。"
        if notes:
            summary = summary.rstrip("。") + "；" + "；".join(notes) + "。"
        result["summary"] = summary
        metadata["station_scope_problem_notes"] = notes
    if result.get("status") in ("success", "empty") and _scope_has_unresolved(scope):
        result["status"] = "partial"
    return result


def _resolve_cities(cities: Any) -> tuple[list[str], list[str], bool]:
    requested = _clean_objects(cities, "cities")
    if not requested:
        raise ValueError("cities 不能为空，请提供城市名称或6位城市编码")
    expanded = False
    alias_items: list[str] = []
    regular_items: list[str] = []
    for item in requested:
        normalized = item.replace("市", "")
        if normalized in ("广东", "广东省", "全省", "广东全省"):
            expanded = True
        else:
            regular_items.append(item)
    codes, unmatched = GeoMappingResolver.resolve_city_codes_with_unmatched(regular_items)
    if expanded:
        codes = sorted(set(GeoMappingResolver.CITY_CODE_MAP.values())) + list(codes)
    return _dedupe(codes), _dedupe(unmatched), expanded


def _resolve_districts(districts: Any) -> tuple[list[str], list[str]]:
    requested = _clean_objects(districts, "districts")
    if not requested:
        raise ValueError("districts 不能为空，请提供区县名称或9位区县编码")
    codes, unmatched = GeoMappingResolver.resolve_district_codes_with_unmatched(requested)
    return _dedupe(codes), _dedupe(unmatched)


def _resolve_districts_by_cities(cities: Any) -> tuple[list[str], list[str], bool]:
    """城市名称/6位城市编码/广东全省 → 下辖区县编码。"""
    requested = _clean_objects(cities, "cities")
    if not requested:
        raise ValueError("cities 不能为空，请提供城市名称或6位城市编码")
    GeoMappingResolver._load_geo_mappings()
    district_by_code = getattr(GeoMappingResolver, "_district_name_by_code_from_geo", {}) or {}
    codes: list[str] = []
    unmatched: list[str] = []
    expanded_province = False
    for city in requested:
        if _is_province_alias(city):
            expanded_province = True
            codes.extend(district_by_code.keys())
            continue
        city_codes, un = GeoMappingResolver.resolve_city_codes_with_unmatched([city])
        if not city_codes:
            unmatched.extend(un or [city])
            continue
        for city_code in city_codes:
            for district_code in district_by_code:
                if str(district_code).startswith(str(city_code)):
                    codes.append(district_code)
    result = _dedupe(codes)
    if len(result) > MAX_RESOLVED_STATIONS:
        raise ValueError(
            f"按城市解析到 {len(result)} 个区县，超过单次上限 {MAX_RESOLVED_STATIONS} 个，"
            "请缩小城市范围"
        )
    return result, _dedupe(unmatched), expanded_province


def _unmatched_hint(names: list[str], options: Iterable[str]) -> str:
    pool = list(options)
    parts = []
    for name in names:
        candidates = close_candidates(name, pool)
        if candidates:
            parts.append(f"{name}（相近：{', '.join(candidates)}）")
        else:
            parts.append(name)
    return "、".join(parts)


def _station_options() -> list[str]:
    try:
        return list(GeoMappingResolver._get_full_station_code_map().keys())
    except Exception:
        return []


def _district_options() -> list[str]:
    try:
        GeoMappingResolver._load_geo_mappings()
        return list(GeoMappingResolver._district_code_map_from_geo.keys())
    except Exception:
        return []


def _city_options() -> list[str]:
    return [name for name in GeoMappingResolver.CITY_CODE_MAP if not name.endswith("市")]


def _parse_date_only(value: Any, label: str) -> date:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{label} 不能为空")
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"{label} 格式无效，请使用 YYYY-MM-DD") from exc


def _normalize_rate_window(statistic_type: str, start_time: Any, end_time: Any) -> dict[str, Any]:
    start_text = str(start_time or "").strip()
    end_text = str(end_time or "").strip()
    if not start_text or not end_text:
        raise ValueError(f"{RATE_LABELS[statistic_type]}查询需要 start_time 和 end_time")

    def _parse(value: str, label: str, *, end: bool) -> datetime:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                stamp = datetime.strptime(value, fmt)
                break
            except ValueError:
                continue
        else:
            raise ValueError(f"{label} 格式无效，请使用 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS")
        if fmt == "%Y-%m-%d":
            if statistic_type == "receive_rate":
                return datetime.combine(stamp.date(), time(0, 0, 0))
            return datetime.combine(stamp.date(), time(23 if end else 0, 0, 0))
        if statistic_type != "receive_rate" and (stamp.minute or stamp.second):
            raise ValueError(f"{label} 需为整点（分钟和秒为 0）")
        if statistic_type == "receive_rate":
            if stamp.hour or stamp.minute or stamp.second:
                raise ValueError(f"{label} 为日粒度，请使用日期 YYYY-MM-DD 或当日 00:00:00")
            return datetime.combine(stamp.date(), time(0, 0, 0))
        return stamp

    start_dt = _parse(start_text, "start_time", end=False)
    end_dt = _parse(end_text, "end_time", end=True)
    if start_dt > end_dt:
        raise ValueError("开始时间晚于结束时间")
    if (end_dt.date() - start_dt.date()).days > MAX_RATE_RANGE_DAYS:
        raise ValueError(f"统计区间最长 {MAX_RATE_RANGE_DAYS} 天，请缩小时间范围")
    if statistic_type == "receive_rate":
        send_start = start_dt.strftime("%Y-%m-%d")
        send_end = end_dt.strftime("%Y-%m-%d")
        display = f"{send_start} 至 {send_end}"
    else:
        send_start = start_dt.strftime("%Y-%m-%d %H:%M:%S")
        send_end = end_dt.strftime("%Y-%m-%d %H:%M:%S")
        display = f"{send_start} 至 {send_end}"
    return {
        "send_start": send_start,
        "send_end": send_end,
        "start": send_start,
        "end": send_end,
        "display": display,
    }


def _normalize_realtime_point(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError("realtime_status 查询需要 time_point（YYYY-MM-DD HH:00）")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            stamp = datetime.strptime(text, fmt)
            break
        except ValueError:
            continue
    else:
        raise ValueError("time_point 格式无效，请使用 YYYY-MM-DD HH:00 形式的整点")
    if stamp.minute or stamp.second:
        raise ValueError("time_point 须为整点（分钟和秒为 0）")
    return stamp.strftime("%Y-%m-%d %H:00:00")


def _normalize_alarm_window(start_time: Any, end_time: Any) -> tuple[str, str, str]:
    def _parse(value: Any, label: str, *, end: bool) -> datetime:
        text = str(value or "").strip()
        if not text:
            raise ValueError(f"{label} 不能为空")
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
            try:
                stamp = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            raise ValueError(f"{label} 格式无效，请使用 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS")
        if fmt == "%Y-%m-%d":
            return datetime.combine(stamp.date(), time(23, 59, 59) if end else time(0, 0, 0))
        return stamp

    start_dt = _parse(start_time, "start_time", end=False)
    end_dt = _parse(end_time, "end_time", end=True)
    if start_dt > end_dt:
        raise ValueError("开始时间晚于结束时间")
    if end_dt - start_dt > timedelta(days=MAX_ALARM_RANGE_DAYS):
        raise ValueError(
            f"告警日志单次最多查询 {MAX_ALARM_RANGE_DAYS} 天，请缩小时间范围；"
            "当前态势可用 mode=summary"
        )
    start = start_dt.strftime("%Y-%m-%d %H:%M:%S")
    end = end_dt.strftime("%Y-%m-%d %H:%M:%S")
    return start, end, f"{start} 至 {end}"


def _lower_map(row: dict[str, Any]) -> dict[str, Any]:
    return {str(k).lower(): v for k, v in row.items()}


def _api_error_metadata(tool_name: str, **extra: Any) -> dict[str, Any]:
    metadata: dict[str, Any] = {"tool_name": tool_name}
    metadata.update(extra)
    return metadata


# ---------------------------------------------------------------------------
# 站点统计：传输率 / 有效率 / 接收率 / 实时状态
# ---------------------------------------------------------------------------


def _fetch_rate_pages(
    client: Any,
    statistic_type: str,
    codes: list[str],
    window: dict[str, Any],
    data_type: int,
    ns_type: int,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, int]:
    rows: list[dict[str, Any]] = []
    expected_total: int | None = None
    average_row: dict[str, Any] | None = None
    skip = 0
    seen_codes: set[str] = set()
    label = RATE_LABELS[statistic_type]
    while True:
        response = client.query_station_rate_statistics(
            statistic_type=statistic_type,
            station_codes=codes,
            start_time=window["send_start"],
            end_time=window["send_end"],
            data_type=data_type,
            ns_type=ns_type,
            skip_count=skip,
            max_result_count=INTERNAL_PAGE_SIZE,
        )
        _ensure_success(response, label)
        payload = response.get("result")
        if not isinstance(payload, dict):
            raise PlatformDataError(f"{label}响应 result 不是分页对象，无法确认结果")
        total = payload.get("totalCount")
        items = payload.get("items")
        if type(total) is not int or total < 0:
            raise PlatformDataError(f"{label}响应 totalCount 无效，无法确认覆盖范围")
        if not isinstance(items, list):
            raise PlatformDataError(f"{label}响应 items 不是列表，无法确认结果")
        if expected_total is None:
            expected_total = total
            if total > MAX_RATE_ROWS:
                raise ValueError(
                    f"{label}结果共 {total} 条，超过单次完整取数上限 {MAX_RATE_ROWS} 条，"
                    "请减少站点数量"
                )
        elif total != expected_total:
            raise PlatformDataError(f"{label}分页 totalCount 前后不一致，无法确认覆盖范围")
        station_items: list[dict[str, Any]] = []
        page_average: dict[str, Any] | None = None
        for item in items:
            if not isinstance(item, dict) or not item:
                raise PlatformDataError(f"{label}分页包含无效记录，无法确认结果")
            if item.get("uniqueCode") == "站点平均值" and not clean_text(item.get("stationCode")):
                page_average = item
                continue
            station_items.append(item)
        if len(station_items) > INTERNAL_PAGE_SIZE:
            raise PlatformDataError(f"{label}单页站点行超过内部页长，分页契约异常")
        if skip + len(station_items) > expected_total:
            raise PlatformDataError(f"{label}分页站点行超过 totalCount，分页契约异常")
        if not station_items and skip < expected_total:
            raise PlatformDataError(f"{label}分页提前为空，无法确认覆盖范围")
        for item in station_items:
            code = clean_text(item.get("stationCode"))
            if code:
                if code in seen_codes:
                    raise PlatformDataError(f"{label}分页出现重复站点行（{code}），无法确认结果")
                seen_codes.add(code)
        rows.extend(station_items)
        if page_average is not None:
            average_row = page_average
        if len(rows) == expected_total:
            return rows, average_row, expected_total
        if len(rows) > expected_total:
            raise PlatformDataError(f"{label}分页累计行数超过 totalCount，无法确认结果")
        if not station_items:
            raise PlatformDataError(f"{label}分页无进展，无法确认覆盖范围")
        skip += len(station_items)


def _normalize_rate_metrics(
    statistic_type: str,
    row: dict[str, Any],
    field_stats: dict[str, dict[str, int]],
    *,
    count_stats: bool = True,
) -> dict[str, Any]:
    source = _lower_map(row)
    metrics: dict[str, Any] = {}
    for label, key in RATE_METRIC_FIELDS[statistic_type]:
        value, status = parse_number(source.get(key))
        metrics[label] = value
        if count_stats:
            add_field_status(field_stats, label, status)
    return metrics


def _handle_rate_result(
    statistic_type: str,
    raw_rows: list[dict[str, Any]],
    average_row: dict[str, Any] | None,
    total_count: int,
    codes: list[str],
    unresolved: list[str],
    unverified: list[str],
    window: dict[str, Any],
    data_type: int,
    ns_type: int,
) -> dict[str, Any]:
    tool_name = "query_station_data_statistics"
    label = RATE_LABELS[statistic_type]
    requested = set(codes)
    field_stats: dict[str, dict[str, int]] = {}
    records: list[dict[str, Any]] = []
    valid_codes: set[str] = set()
    invalid_rows = 0
    unexpected_codes: set[str] = set()
    duplicate_codes: set[str] = set()
    sentinel_ranks = 0
    for raw in raw_rows:
        code = clean_text(raw.get("stationCode"))
        name = clean_text(raw.get("stationName"))
        if not code or not name:
            invalid_rows += 1
            continue
        if code not in requested:
            unexpected_codes.add(code)
            continue
        if code in valid_codes:
            duplicate_codes.add(code)
            continue
        valid_codes.add(code)
        metrics = _normalize_rate_metrics(statistic_type, raw, field_stats)
        rank_raw = raw.get("rank")
        rank_value, _ = parse_number(rank_raw)
        if isinstance(rank_value, (int, float)) and int(rank_value) == RANK_SENTINEL:
            sentinel_ranks += 1
        rank = parse_rank(rank_raw)
        records.append({
            "station_code": code,
            "station_name": name,
            "unique_code": clean_text(raw.get("uniqueCode")),
            "city_code": clean_text(raw.get("cityCode")),
            "city_name": clean_text(raw.get("cityName")),
            "district_code": clean_text(raw.get("districtCode")),
            "district_name": clean_text(raw.get("districtName")),
            "time_point": clean_text(raw.get("timePoint")),
            "rank": rank,
            "metrics": metrics,
        })
    if unexpected_codes:
        raise PlatformDataError(
            "平台返回了请求范围外的站点：" + "、".join(sorted(unexpected_codes)[:5])
        )
    if duplicate_codes:
        raise PlatformDataError(
            "平台返回重复站点行：" + "、".join(sorted(duplicate_codes)[:5])
        )
    if total_count == 0 or (not raw_rows and not invalid_rows):
        return _failed(
            tool_name,
            f"{label}查询平台返回 0 条站点行，与请求站点数不符，无法确认统计结果",
            {
                "statistic_type": statistic_type,
                "resolved_codes": codes,
                "unresolved_inputs": unresolved,
            },
        )
    missing_codes = [code for code in codes if code not in valid_codes]
    if not records:
        return _failed(
            tool_name,
            (
                f"平台返回 {invalid_rows} 行但均缺少站点编码或名称（站点可能未启用/无权限或返回占位行），"
                "无法确认统计结果，不能按 0% 处理"
            ),
            {
                "statistic_type": statistic_type,
                "resolved_codes": codes,
                "unresolved_inputs": unresolved,
                "invalid_rows": invalid_rows,
                "row_count": 0,
            },
        )
    metric_value_count = sum(
        1 for record in records for value in record["metrics"].values() if value is not None
    )
    average_metrics = (
        _normalize_rate_metrics(statistic_type, average_row, field_stats, count_stats=False)
        if average_row
        else None
    )
    metadata: dict[str, Any] = {
        "tool_name": tool_name,
        "statistic_type": statistic_type,
        "statistic_label": label,
        "source": "StationDataStatisticQueryService",
        "data_type": data_type,
        "data_type_label": DATA_TYPE_LABELS[data_type],
        "ns_type": ns_type,
        "time_window": {"start": window["start"], "end": window["end"]},
        "requested_codes": codes,
        "resolved_codes": codes,
        "unresolved_inputs": unresolved,
        "unverified_codes": unverified,
        "platform_total_count": total_count,
        "row_count": len(records),
        "invalid_rows": invalid_rows,
        "missing_requested_codes": missing_codes,
        "sentinel_rank_values": sentinel_ranks,
        "rank_note": "平台 rank=99999 或非正数表示无排名，已转为 null",
        "unit": "%",
        "platform_average": (
            {"metrics": average_metrics, "note": "平台接口附带的站点平均值行，未混入站点记录"}
            if average_metrics is not None
            else None
        ),
        "quality": {
            "by_field": field_stats,
            "invalid_rows": invalid_rows,
            "missing_requested_codes": missing_codes,
            "no_valid_metric_values": metric_value_count == 0,
        },
    }
    notes: list[str] = []
    if unresolved:
        notes.append("未在目录中匹配：" + "、".join(unresolved))
    if unverified:
        notes.append("以下编码未在本地站点目录核验，按原值查询：" + "、".join(unverified))
    if invalid_rows:
        notes.append(
            f"平台有 {invalid_rows} 行缺少站点编码/名称（可能未启用或占位行），已剔除且未按 0 处理"
        )
    if missing_codes:
        notes.append("未返回有效站点行：" + "、".join(missing_codes))
    if metric_value_count == 0:
        notes.append("所有比率均为空或无效，不能解读为 0%")
    if average_metrics is not None:
        notes.append("平台附带的站点平均值见 metadata.platform_average")
    status = "partial" if (unresolved or unverified or invalid_rows or missing_codes) else "success"
    summary = (
        f"已查询 {len(codes)} 个站点 {window['display']} 的{label}"
        f"（{DATA_TYPE_LABELS[data_type]}，ns_type={ns_type}），"
        f"返回 {len(records)} 站有效记录（单位：%）。"
    )
    if notes:
        summary += "；".join(notes)
    return {
        "status": status,
        "success": True,
        "data": records,
        "metadata": metadata,
        "summary": summary,
    }


def _normalize_realtime_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    return None


def _handle_realtime_result(
    raw_rows: list[dict[str, Any]],
    codes: list[str],
    unresolved: list[str],
    unverified: list[str],
    time_point: str,
    data_type: int,
) -> dict[str, Any]:
    tool_name = "query_station_data_statistics"
    requested = set(codes)
    records: list[dict[str, Any]] = []
    field_stats: dict[str, dict[str, int]] = {}
    valid_codes: set[str] = set()
    invalid_rows = 0
    unexpected_codes: set[str] = set()
    duplicate_codes: set[str] = set()
    ignored_city_rows = 0
    for raw in raw_rows:
        station_name_raw = clean_text(raw.get("stationName"))
        if station_name_raw == "全市":
            ignored_city_rows += 1
            continue
        code = clean_text(raw.get("stationCode"))
        if not code or not station_name_raw:
            invalid_rows += 1
            continue
        if code not in requested:
            unexpected_codes.add(code)
            continue
        if code in valid_codes:
            duplicate_codes.add(code)
            continue
        valid_codes.add(code)
        source = {snake_key(k): v for k, v in raw.items()}
        measurements: dict[str, Any] = {}
        for label, key in REALTIME_CURRENT_FIELDS:
            value, status = parse_number(source.get(key))
            measurements[label] = value
            add_field_status(field_stats, label, status)
        averages: dict[str, Any] = {}
        for label, key in REALTIME_AVG_FIELDS:
            value, status = parse_number(source.get(key))
            averages[label] = value
            add_field_status(field_stats, f"{label}_Avg", status)
        states: dict[str, Any] = {}
        for label, key in REALTIME_STATE_KEYS:
            states[label] = _normalize_realtime_bool(source.get(key))
        records.append({
            "station_code": code,
            "station_name": station_name_raw,
            "time_point": normalize_time_text(raw.get("dateTimeString")) or time_point,
            "measurements": measurements,
            "averages": averages,
            "states": states,
        })
    if unexpected_codes:
        raise PlatformDataError(
            "平台返回了请求范围外的站点：" + "、".join(sorted(unexpected_codes)[:5])
        )
    if duplicate_codes:
        raise PlatformDataError(
            "平台返回重复站点行：" + "、".join(sorted(duplicate_codes)[:5])
        )
    if not raw_rows:
        return _failed(
            tool_name,
            "平台未返回任何站点实时统计行，与请求站点数不符，无法确认结果",
            {
                "statistic_type": "realtime_status",
                "resolved_codes": codes,
                "unresolved_inputs": unresolved,
            },
        )
    missing_codes = [code for code in codes if code not in valid_codes]
    if not records:
        return _failed(
            tool_name,
            "平台实时统计行均缺少站点编码或名称（站点可能未启用/无权限或为占位行），无法确认结果",
            {
                "statistic_type": "realtime_status",
                "resolved_codes": codes,
                "invalid_rows": invalid_rows,
                "row_count": 0,
            },
        )
    valid_value_count = sum(
        1
        for record in records
        for bucket in (record["measurements"], record["averages"])
        for value in bucket.values()
        if value is not None
    )
    metadata: dict[str, Any] = {
        "tool_name": tool_name,
        "statistic_type": "realtime_status",
        "statistic_label": RATE_LABELS["realtime_status"],
        "source": "StationDataStatisticQueryService",
        "data_type": data_type,
        "data_type_label": DATA_TYPE_LABELS[data_type],
        "time_point": time_point,
        "requested_codes": codes,
        "resolved_codes": codes,
        "unresolved_inputs": unresolved,
        "unverified_codes": unverified,
        "row_count": len(records),
        "invalid_rows": invalid_rows,
        "missing_requested_codes": missing_codes,
        "ignored_city_aggregate_rows": ignored_city_rows,
        "city_aggregate_note": (
            "平台在请求站点同属一市时附加“全市”行；其当前值取首条站点记录、均值口径不明确，"
            "本工具未将其当作城市汇总值"
            if ignored_city_rows
            else None
        ),
        "state_note": (
            "平台的 *_State 是 IAQI/浓度阈值状态位（当前项对应 IAQI≤100，均值项按浓度阈值），"
            "缺失时为 false；不能单独当作数据有效性或超标结论"
        ),
        "quality": {
            "by_field": field_stats,
            "invalid_rows": invalid_rows,
            "missing_requested_codes": missing_codes,
            "no_valid_measurements": valid_value_count == 0,
        },
    }
    notes: list[str] = []
    if unresolved:
        notes.append("未在目录中匹配：" + "、".join(unresolved))
    if unverified:
        notes.append("以下编码未在本地站点目录核验，按原值查询：" + "、".join(unverified))
    if invalid_rows:
        notes.append(f"平台有 {invalid_rows} 行缺少站点编码/名称（可能未启用或占位行），已剔除")
    if missing_codes:
        notes.append("未返回有效站点行：" + "、".join(missing_codes))
    if ignored_city_rows:
        notes.append("已剔除平台附加的“全市”行（其当前值为首站值、均值口径不明确）")
    if valid_value_count == 0:
        notes.append("所有当前值与均值均为空/无效，不能解读为 0")
    status = "partial" if (unresolved or unverified or invalid_rows or missing_codes) else "success"
    summary = (
        f"已查询 {len(codes)} 个站点 {time_point} 的实时小时数据与平台状态位"
        f"（{DATA_TYPE_LABELS[data_type]}），返回 {len(records)} 站有效记录；"
        "平台“—”按 null 保留，*_State 为平台 IAQI/浓度阈值状态位（缺测时不可据状态判断超标），均值从当日01:00累计至查询整点，"
        "不是数据有效性或超标结论。"
    )
    if notes:
        summary += "；".join(notes)
    return {
        "status": status,
        "success": True,
        "data": records,
        "metadata": metadata,
        "summary": summary,
    }


def execute_query_station_data_statistics(
    context: Any,
    statistic_type: str,
    stations: Any = None,
    start_time: Any = None,
    end_time: Any = None,
    time_point: Any = None,
    data_type: Any = 1,
    ns_type: Any = 2,
    cities: Any = None,
    districts: Any = None,
    station_type: Any = None,
) -> dict[str, Any]:
    tool_name = "query_station_data_statistics"
    metadata: dict[str, Any] = {"tool_name": tool_name, "statistic_type": statistic_type}
    scope: dict[str, Any] | None = None
    try:
        if statistic_type not in RATE_LABELS:
            raise ValueError(
                "statistic_type 仅支持 transfer_rate、effective_rate、receive_rate、realtime_status"
            )
        resolved_data_type = _require_int(data_type, "data_type", (0, 1, 2, 3), 1)
        resolved_ns_type = _require_int(ns_type, "ns_type", (1, 2), 2)
        scope = _resolve_station_scope(stations, cities, districts, station_type)
        codes = scope["codes"]
        unresolved = scope["unresolved_stations"]
        unverified = scope["unverified_codes"]
        metadata["station_scope_resolution"] = scope["scope_meta"]
        if not codes:
            return _attach_scope_to_result(
                _failed(
                    tool_name,
                    _scope_failure_message(scope),
                    {
                        "statistic_type": statistic_type,
                        "station_scope_resolution": scope["scope_meta"],
                    },
                ),
                scope,
            )
        metadata.update(
            requested_codes=codes,
            resolved_codes=codes,
            unresolved_inputs=unresolved,
            unverified_codes=unverified,
        )
        client = get_gd_suncere_api_client()
        if statistic_type == "realtime_status":
            normalized_point = _normalize_realtime_point(time_point)
            raw = client.query_station_realtime_statistics(
                codes, normalized_point, data_type=resolved_data_type, is_asc=True
            )
            _ensure_success(raw, RATE_LABELS[statistic_type])
            payload = raw.get("result")
            if not isinstance(payload, list):
                raise PlatformDataError("实时统计响应 result 不是列表，无法确认结果")
            for row in payload:
                if not isinstance(row, dict) or not row:
                    raise PlatformDataError("实时统计响应包含无效记录，无法确认结果")
            return _attach_scope_to_result(
                _handle_realtime_result(
                    payload, codes, unresolved, unverified, normalized_point, resolved_data_type
                ),
                scope,
            )
        window = _normalize_rate_window(statistic_type, start_time, end_time)
        raw_rows, average_row, total_count = _fetch_rate_pages(
            client, statistic_type, codes, window, resolved_data_type, resolved_ns_type
        )
        return _attach_scope_to_result(
            _handle_rate_result(
                statistic_type, raw_rows, average_row, total_count, codes,
                unresolved, unverified, window, resolved_data_type, resolved_ns_type,
            ),
            scope,
        )
    except ValueError as exc:
        return _failed(tool_name, f"参数无效，查询未执行：{sanitize_error_text(exc)}", metadata)
    except PlatformDataError as exc:
        return _attach_scope_to_result(
            _failed(tool_name, sanitize_error_text(exc), metadata), scope
        ) if scope else _failed(tool_name, sanitize_error_text(exc), metadata)
    except Exception as exc:
        logger.error(
            "station_data_statistics_failed",
            statistic_type=statistic_type,
            error_type=type(exc).__name__,
        )
        return _failed(
            tool_name,
            "查询失败，无法确认结果：" + sanitize_error_text(exc),
            metadata,
        )


# ---------------------------------------------------------------------------
# 站点/区县/城市排名统计
# ---------------------------------------------------------------------------


def _normalize_rank_rows(raw_rows: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for row in raw_rows:
        if not isinstance(row, dict) or not row:
            raise PlatformDataError("排名/超标天响应包含无效记录，无法确认结果")
        normalized.append({snake_key(k): v for k, v in row.items()})
    return normalized


def _metric_group_present(rows: list[dict[str, Any]], prefix: str, comparison: str) -> bool:
    suffix = "" if comparison == "current" else "_same_compare"
    value_key = prefix if comparison == "current" else f"{prefix}_same_compare"
    rank_key = f"{prefix}_rank" if comparison == "current" else f"{prefix}_same_compare_rank"
    name_keys = [
        f"{prefix}{suffix}_city_name",
        f"{prefix}{suffix}_district_name",
        f"{prefix}{suffix}_station_name",
    ]
    keys = {value_key, rank_key, *name_keys}
    return any(any(key in row for key in keys) for row in rows)


def _build_long_rank_records(
    rows: list[dict[str, Any]],
    statistic_type: str,
    resolved_codes: list[str],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    records: list[dict[str, Any]] = []
    field_stats: dict[str, dict[str, int]] = {}
    identity_missing = 0
    unidentifiable = 0
    platform_identity_omitted = 0
    single_unidentified = len(resolved_codes) == 1
    for metric_code, prefix, _label in RANK_METRIC_SPECS:
        for comparison in ("current", "same_compare"):
            if not _metric_group_present(rows, prefix, comparison):
                continue
            suffix = "" if comparison == "current" else "_same_compare"
            value_key = prefix if comparison == "current" else f"{prefix}_same_compare"
            rank_key = f"{prefix}_rank" if comparison == "current" else f"{prefix}_same_compare_rank"
            for row in rows:
                value, status = parse_number(row.get(value_key))
                add_field_status(field_stats, f"{metric_code}:{comparison}", status)
                rank = parse_rank(row.get(rank_key))
                if comparison == "current":
                    city_name = clean_text(row.get(f"{prefix}_city_name"))
                    district_name = clean_text(row.get(f"{prefix}_district_name"))
                    station_name = clean_text(row.get(f"{prefix}_station_name"))
                else:
                    city_name = clean_text(row.get(f"{prefix}_same_compare_city_name"))
                    district_name = clean_text(row.get(f"{prefix}_same_compare_district_name"))
                    station_name = clean_text(row.get(f"{prefix}_same_compare_station_name"))
                if statistic_type == "station_rank":
                    identity_present = bool(station_name)
                    identity_fields: dict[str, Any] = {
                        "city_name": city_name,
                        "district_name": district_name,
                        "station_name": station_name,
                    }
                elif statistic_type == "district_rank":
                    identity_present = bool(district_name or city_name)
                    identity_fields = {"city_name": city_name, "district_name": district_name}
                else:
                    identity_present = bool(city_name)
                    identity_fields = {"city_name": city_name}
                record = {
                    "date_time_string": clean_text(row.get("date_time_string")),
                    "metric": metric_code,
                    "comparison": comparison,
                    "rank": rank,
                    "value": value,
                    **identity_fields,
                }
                usable = value is not None or rank is not None
                if not identity_present:
                    platform_identity_omitted += 1
                    if single_unidentified:
                        record["object_code"] = resolved_codes[0]
                        record["identity_source"] = "request_only"
                    elif not usable:
                        record["object_identity_missing"] = True
                    else:
                        record["object_identity_missing"] = True
                        identity_missing += 1
                        unidentifiable += 1
                records.append(record)
    quality = {
        "by_field": field_stats,
        "identity_missing_records": identity_missing,
        "unidentifiable_records": unidentifiable,
        "platform_identity_omitted": platform_identity_omitted,
    }
    return records, quality


def _handle_rank_rows(
    statistic_type: str,
    raw_rows: list[Any],
    codes: list[str],
    unresolved: list[str],
    unverified: list[str],
    code_kind: str,
    start_date: str,
    end_date: str,
    data_type: int,
    order: str,
    pollutant_code: str | None,
    cal_area_type: int,
) -> dict[str, Any]:
    tool_name = "query_station_ranking_statistics"
    if not raw_rows:
        return _failed(
            tool_name,
            f"{statistic_type} 查询平台返回空列表，与请求 {len(codes)} 个对象不符，无法确认结果",
            {
                "statistic_type": statistic_type,
                "resolved_codes": codes,
                "unresolved_inputs": unresolved,
                "date_range": {"start": start_date, "end": end_date},
            },
        )
    if len(raw_rows) > len(codes):
        raise PlatformDataError(
            f"平台返回 {len(raw_rows)} 行，超过请求的 {len(codes)} 个对象，响应无法解释"
        )
    rows = _normalize_rank_rows(raw_rows)
    records: list[dict[str, Any]] = []
    quality: dict[str, Any] = {}
    if statistic_type == "station_over_day":
        seen_codes: set[str] = set()
        invalid_rows = 0
        for row in rows:
            code = clean_text(row.get("station_code"))
            name = clean_text(row.get("station_name"))
            if not code:
                invalid_rows += 1
                continue
            if code not in set(codes):
                raise PlatformDataError(f"平台返回了请求范围外的站点：{code}")
            if code in seen_codes:
                raise PlatformDataError(f"平台返回重复站点行：{code}")
            seen_codes.add(code)
            over_day, over_status = parse_number(row.get("over_day"))
            same_over, same_status = parse_number(row.get("same_compare_over_day"))
            records.append({
                "date_time_string": clean_text(row.get("date_time_string")),
                "station_code": code,
                "station_name": name,
                "city_name": clean_text(row.get("city_name")),
                "over_day": over_day,
                "same_compare_over_day": same_over,
                "rank": parse_rank(row.get("rank")),
            })
            quality.setdefault("by_field", {})
            add_field_status(quality["by_field"], "over_day", over_status)
            add_field_status(quality["by_field"], "same_compare_over_day", same_status)
        missing_codes = [code for code in codes if code not in seen_codes]
        quality.update({
            "invalid_rows": invalid_rows,
            "missing_requested_codes": missing_codes,
            "missing_station_names": sum(1 for r in records if not r.get("station_name")),
        })
    elif statistic_type == "station_o3_rank":
        seen_positions = len(rows)
        value_records: list[dict[str, Any]] = []
        overday_records: list[dict[str, Any]] = []
        field_stats: dict[str, dict[str, int]] = {}
        missing_identities = 0
        for index, row in enumerate(rows):
            value, value_status = parse_number(row.get("value"))
            same_value, same_status = parse_number(row.get("same_compare_value"))
            over_day, over_status = parse_number(row.get("over_day"))
            same_over, same_status = parse_number(row.get("same_compare_over_day"))
            for field, status in (
                ("value", value_status), ("same_compare_value", same_status),
                ("over_day", over_status), ("same_compare_over_day", same_status),
            ):
                add_field_status(field_stats, field, status)
            value_city = clean_text(row.get("city_name"))
            value_station = clean_text(row.get("station_name"))
            over_city = clean_text(row.get("over_day_city_name"))
            over_station = clean_text(row.get("over_day_station_name"))
            if not value_station:
                missing_identities += 1
            if not over_station:
                missing_identities += 1
            value_records.append({
                "date_time_string": clean_text(row.get("date_time_string")),
                "ranking_type": "o3_value",
                "rank_position": index + 1,
                "city_name": value_city,
                "station_name": value_station,
                "value": value,
                "same_compare_value": same_value,
            })
            overday_records.append({
                "date_time_string": clean_text(row.get("date_time_string")),
                "ranking_type": "o3_over_day",
                "rank_position": index + 1,
                "city_name": over_city,
                "station_name": over_station,
                "over_day": over_day,
                "same_compare_over_day": same_over,
            })
        records = value_records + overday_records
        quality = {
            "by_field": field_stats,
            "missing_identity_records": missing_identities,
            "platform_rows": seen_positions,
            "rank_position_note": (
                "rank_position 是平台返回列表中的顺序位置；平台分别按臭氧值和超标天排序，"
                "未返回显式名次字段，同一位置的两组排名对应不同排序列表"
            ),
        }
    else:
        records, quality = _build_long_rank_records(rows, statistic_type, codes)
        if quality["unidentifiable_records"] and len(codes) > 1:
            return _failed(
                tool_name,
                (
                    f"{statistic_type} 平台返回了 {quality['unidentifiable_records']} 条有数值/排名"
                    "但缺少对象名称的记录，无法归属到请求对象；查询结果不可用"
                    + ("（实测区县排名接口当前部署未回显区县名称，多个区县时无法归属）"
                       if statistic_type == "district_rank" else "")
                ),
                {
                    "statistic_type": statistic_type,
                    "resolved_codes": codes,
                    "unresolved_inputs": unresolved,
                    "date_range": {"start": start_date, "end": end_date},
                    "quality": quality,
                },
            )
        if len(codes) == 1 and quality["platform_identity_omitted"]:
            quality["identity_source"] = "request_only"
    missing_count = len(codes) - len(raw_rows)
    if missing_count < 0:
        raise PlatformDataError("响应行数与请求对象数不一致，无法确认覆盖范围")
    same_note = (
        "same_compare_over_day 为平台同期比（当前超标天数/去年同期超标天数×100，非变化率）"
        if statistic_type == "station_over_day" else SAME_COMPARE_NOTE
    )
    metadata: dict[str, Any] = {
        "tool_name": tool_name,
        "statistic_type": statistic_type,
        "source": "StationDataStatisticQueryService",
        "data_type": data_type,
        "data_type_label": DATA_TYPE_LABELS[data_type],
        "time_type": "AnyRange",
        "date_range": {"start": start_date, "end": end_date},
        "order": order,
        "object_type": code_kind,
        "requested_codes": codes,
        "resolved_codes": codes,
        "unresolved_inputs": unresolved,
        "unverified_codes": unverified,
        "platform_row_count": len(raw_rows),
        "row_count": len(records),
        "missing_requested_count": missing_count,
        "ranking_scope": "requested_objects_only",
        "ranking_scope_note": RANK_SCOPE_NOTE,
        "same_compare_note": same_note,
        "metric_units": RANK_METRIC_UNITS,
        "metric_labels": {code: label for code, _prefix, label in RANK_METRIC_SPECS},
        "quality": quality,
    }
    if statistic_type == "station_over_day":
        metadata["pollutant_code"] = pollutant_code
        metadata["metric_unit"] = "天"
    if statistic_type in ("district_rank", "city_rank"):
        metadata["cal_area_type"] = cal_area_type
    notes = [same_note]
    if unresolved:
        notes.append("未在目录中匹配：" + "、".join(unresolved))
    if unverified:
        notes.append("以下编码未在本地目录核验，按原值查询：" + "、".join(unverified))
    if missing_count:
        notes.append(f"平台少返回 {missing_count} 个请求对象")
    if quality.get("identity_missing_records"):
        notes.append(f"有 {quality['identity_missing_records']} 条记录缺少对象名称")
    if quality.get("missing_identity_records"):
        notes.append(f"有 {quality['missing_identity_records']} 条排序记录缺少对象名称")
    if quality.get("platform_identity_omitted") and len(codes) == 1:
        notes.append("平台未回显对象名称，因仅请求一个对象，按请求对象编码归属")
    if quality.get("missing_station_names"):
        notes.append(f"有 {quality['missing_station_names']} 条站点名称为空")
    status = "partial" if (
        unresolved or unverified or missing_count or quality.get("identity_missing_records")
        or quality.get("missing_identity_records") or quality.get("missing_station_names")
    ) else "success"
    summary = (
        f"已查询 {len(codes)} 个{code_kind} {start_date} 至 {end_date} 的"
        f"{RANK_LABELS[statistic_type]}（{DATA_TYPE_LABELS[data_type]}，{order}），"
        f"返回 {len(raw_rows)} 行、{len(records)} 条记录；{RANK_SCOPE_NOTE}。"
    )
    if notes:
        summary += "；".join(notes)
    return {
        "status": status,
        "success": True,
        "data": records,
        "metadata": metadata,
        "summary": summary,
    }


def execute_query_station_ranking_statistics(
    context: Any,
    statistic_type: str,
    start_date: Any,
    end_date: Any,
    stations: Any = None,
    districts: Any = None,
    cities: Any = None,
    pollutant_code: Any = None,
    data_type: Any = 1,
    order: Any = "ascend",
    cal_area_type: Any = 0,
    station_type: Any = None,
) -> dict[str, Any]:
    tool_name = "query_station_ranking_statistics"
    metadata: dict[str, Any] = {"tool_name": tool_name, "statistic_type": statistic_type}
    scope: dict[str, Any] | None = None
    try:
        allowed_types = {
            "station_over_day", "station_rank", "station_o3_rank",
            "district_rank", "city_rank",
        }
        if statistic_type not in allowed_types:
            raise ValueError(
                "statistic_type 仅支持 station_over_day、station_rank、station_o3_rank、"
                "district_rank、city_rank"
            )
        resolved_data_type = _require_int(data_type, "data_type", (0, 1, 2, 3), 1)
        order_text = str(order or "ascend").strip().lower()
        if order_text not in ("ascend", "descend"):
            raise ValueError("order 仅支持 ascend 或 descend")
        start = _parse_date_only(start_date, "start_date")
        end = _parse_date_only(end_date, "end_date")
        if start > end:
            raise ValueError("开始日期晚于结束日期")
        if (end - start).days > MAX_RANK_RANGE_DAYS:
            raise ValueError(f"排名统计区间最长 {MAX_RANK_RANGE_DAYS} 天，请缩小时间范围")
        resolved_cal_area_type = 0
        if statistic_type == "district_rank":
            resolved_cal_area_type = _require_int(cal_area_type, "cal_area_type", (0, 1, 2), 0)
            district_clean = _clean_objects(districts, "districts")
            if district_clean:
                codes, unresolved = _resolve_districts(district_clean)
                expanded_from_cities = False
            elif _clean_objects(cities, "cities"):
                codes, unresolved, expanded_from_cities = _resolve_districts_by_cities(cities)
                metadata["district_scope_source"] = "cities_expanded"
            else:
                raise ValueError(
                    "district_rank 需提供 districts（区县名称/编码），或提供 cities 展开下辖区县"
                )
            unverified = []
            code_kind = "区县"
            options = _district_options()
            if not codes:
                return _failed(
                    tool_name,
                    f"区县 {_unmatched_hint(unresolved, options)} 未在目录中匹配，查询未执行",
                    metadata,
                )
            normalized_pollutant = None
        elif statistic_type == "city_rank":
            resolved_cal_area_type = _require_int(cal_area_type, "cal_area_type", (0, 2, 3, 4, 5), 0)
            codes, unresolved, _expanded = _resolve_cities(cities)
            unverified = []
            code_kind = "城市"
            options = _city_options()
            if not codes:
                return _failed(
                    tool_name,
                    f"城市 {_unmatched_hint(unresolved, options)} 未在目录中匹配，查询未执行",
                    metadata,
                )
            normalized_pollutant = None
        else:
            scope = _resolve_station_scope(stations, cities, districts, station_type)
            codes = scope["codes"]
            unresolved = scope["unresolved_stations"]
            unverified = scope["unverified_codes"]
            metadata["station_scope_resolution"] = scope["scope_meta"]
            code_kind = "站点"
            if not codes:
                return _attach_scope_to_result(
                    _failed(tool_name, _scope_failure_message(scope), metadata), scope
                )
            if statistic_type == "station_over_day":
                if pollutant_code not in ("PM2_5", "O3_8h"):
                    raise ValueError(
                        "station_over_day 需要 pollutant_code，平台该接口仅实现 PM2_5 与 O3_8h"
                    )
                normalized_pollutant = pollutant_code
            else:
                normalized_pollutant = None
        metadata.update(
            requested_codes=codes,
            unresolved_inputs=unresolved,
            unverified_codes=unverified,
            date_range={"start": start.isoformat(), "end": end.isoformat()},
        )
        client = get_gd_suncere_api_client()
        raw = client.query_station_rank_statistics(
            statistic_type=statistic_type,
            object_codes=codes,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
            data_type=resolved_data_type,
            is_asc=order_text == "ascend",
            pollutant_code=normalized_pollutant,
            cal_area_type=resolved_cal_area_type,
        )
        _ensure_success(raw, "排名统计")
        payload = raw.get("result")
        if not isinstance(payload, list):
            raise PlatformDataError("排名统计响应 result 不是列表，无法确认结果")
        result = _handle_rank_rows(
            statistic_type, payload, codes, unresolved, unverified, code_kind,
            start.isoformat(), end.isoformat(), resolved_data_type, order_text,
            normalized_pollutant, resolved_cal_area_type,
        )
        if scope:
            result = _attach_scope_to_result(result, scope)
        return result
    except ValueError as exc:
        return _failed(tool_name, f"参数无效，查询未执行：{sanitize_error_text(exc)}", metadata)
    except PlatformDataError as exc:
        if scope:
            return _attach_scope_to_result(
                _failed(tool_name, sanitize_error_text(exc), metadata), scope
            )
        return _failed(tool_name, sanitize_error_text(exc), metadata)
    except Exception as exc:
        logger.error(
            "station_ranking_statistics_failed",
            statistic_type=statistic_type,
            error_type=type(exc).__name__,
        )
        return _failed(
            tool_name,
            "查询失败，无法确认结果：" + sanitize_error_text(exc),
            metadata,
        )


# ---------------------------------------------------------------------------
# 告警日志与当日告警态势
# ---------------------------------------------------------------------------


def _normalize_alarm_handle(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not value:
        return None
    source = {snake_key(k): v for k, v in value.items()}
    handle: dict[str, Any] = {}
    for key, target in (
        ("station_code", "station_code"),
        ("alarm_id", "alarm_id"),
        ("handle_time", "handle_time"),
        ("handler", "handler"),
        ("handle_type", "handle_type"),
        ("handle_result", "handle_result"),
        ("handle_content", "handle_content"),
    ):
        raw = source.get(key)
        if target in ("alarm_id", "handle_type", "handle_result"):
            number, _ = parse_number(raw)
            handle[target] = number
        elif target == "handle_time":
            handle[target] = normalize_time_text(raw)
        else:
            handle[target] = clean_text(raw)
    return handle


def _normalize_alarm_row(row: dict[str, Any]) -> dict[str, Any]:
    source = {snake_key(k): v for k, v in row.items()}
    process_number, _ = parse_number(source.get("process_status"))
    if isinstance(process_number, float) and process_number.is_integer():
        process_number = int(process_number)

    def _optional_int(key: str) -> int | None:
        value, status = parse_number(source.get(key))
        if status != "valid" or value is None:
            return None
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return value

    station_code = clean_text(source.get("station_code"))
    station_name = clean_text(source.get("station_name"))
    return {
        "id": _optional_int("id"),
        "u_id": clean_text(source.get("u_id")),
        "alarm_type": _optional_int("type"),
        "alarm_type_text": clean_text(source.get("type_str")),
        "sub_catalog": _optional_int("sub_catalog"),
        "critical_level": _optional_int("critical_level"),
        "critical_level_text": clean_text(source.get("critical_level_str")),
        "source": clean_text(source.get("source")),
        "description": clean_text(source.get("description_de")) or clean_text(source.get("description")),
        "warning_status": clean_text(source.get("warning_status")),
        "process_status": process_number,
        "process_status_text": clean_text(source.get("process_status_str")),
        "launch_time": normalize_time_text(source.get("lauch_time") or source.get("launch_time")),
        "last_detect_time": normalize_time_text(source.get("last_detect_time")),
        "resume_time": normalize_time_text(source.get("resume_time")),
        "city_code": clean_text(source.get("city_code")),
        "city_name": clean_text(source.get("city_name")),
        "district_code": clean_text(source.get("district_code")),
        "district_name": clean_text(source.get("district_name")),
        "station_code": station_code,
        "station_name": station_name,
        "unique_code": clean_text(source.get("unique_code")),
        "monitor_type": clean_text(source.get("monitor_type_str")),
        "handle": _normalize_alarm_handle(source.get("bsd_intellect_alarm_handle")),
    }


def _parse_time_for_range(text: Any) -> datetime | None:
    if not text:
        return None
    value = str(text).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def _handle_alarm_logs_result(
    raw_rows: list[Any],
    start: str,
    end: str,
    window_display: str,
    stations_provided: bool,
    unresolved: list[str],
    unverified: list[str],
    resolved_codes: list[str],
    process_status: str | None,
) -> dict[str, Any]:
    tool_name = "query_station_alarm_logs"
    if len(raw_rows) > MAX_ALARM_ROWS:
        return _failed(
            tool_name,
            f"告警日志共 {len(raw_rows)} 条，超过单次完整返回上限 {MAX_ALARM_ROWS} 条，"
            "请缩小时间范围或增加站点筛选",
            {"row_count": len(raw_rows)},
        )
    start_dt = _parse_time_for_range(start)
    end_dt = _parse_time_for_range(end)
    records: list[dict[str, Any]] = []
    out_of_range = 0
    unparseable_time = 0
    for raw in raw_rows:
        if not isinstance(raw, dict) or not raw:
            raise PlatformDataError("告警日志响应包含无效记录，无法确认结果")
        record = _normalize_alarm_row(raw)
        launch = _parse_time_for_range(record.get("launch_time"))
        if launch is None:
            unparseable_time += 1
        elif start_dt and end_dt and not (start_dt <= launch <= end_dt):
            out_of_range += 1
        records.append(record)
    if out_of_range:
        raise PlatformDataError(f"平台返回 {out_of_range} 条告警日志超出请求时间区间，结果不可信")
    status_counts = {"unprocessed": 0, "processed": 0, "resolved": 0, "unknown": 0}
    for record in records:
        status = record.get("process_status")
        if status == 0:
            status_counts["unprocessed"] += 1
        elif status == 1:
            status_counts["processed"] += 1
        elif status == 2:
            status_counts["resolved"] += 1
        else:
            status_counts["unknown"] += 1
    launch_times = [
        record["launch_time"] for record in records if record.get("launch_time") and _parse_time_for_range(record["launch_time"])
    ]
    earliest = min(launch_times) if launch_times else None
    latest = max(launch_times) if launch_times else None
    station_codes = sorted({r["station_code"] for r in records if r.get("station_code")})
    metadata: dict[str, Any] = {
        "tool_name": tool_name,
        "source": "StationIntegrateAppService.GetAlarmLogListAsync",
        "time_window": {"start": start, "end": end},
        "station_scope": (
            "specified_stations" if stations_provided else "platform_intellect_stations"
        ),
        "requested_station_codes": resolved_codes,
        "unresolved_inputs": unresolved,
        "unverified_codes": unverified,
        "process_status_filter": process_status,
        "row_count": len(records),
        "process_status_counts": status_counts,
        "distinct_station_codes": len(station_codes),
        "earliest_launch_time": earliest,
        "latest_launch_time": latest,
        "unparseable_launch_time": unparseable_time,
        "scope_note": (
            "未指定站点时平台默认只查智能站点范围（非全部站点），不是全省全量告警；"
            "结果可能包含资源监视、运行状况、安全监控等站房告警，不只监测数据异常"
            if not stations_provided
            else "结果可能包含资源监视、运行状况、安全监控等站房告警，不只监测数据异常"
        ),
    }
    notes: list[str] = []
    if unresolved:
        notes.append("未在目录中匹配：" + "、".join(unresolved))
    if unverified:
        notes.append("以下编码未在本地站点目录核验，按原值查询：" + "、".join(unverified))
    if unparseable_time:
        notes.append(f"{unparseable_time} 条告警首次告警时间无法解析")
    if not stations_provided:
        notes.append("未指定站点：平台仅查智能站点范围（非全部站点），包含资源/运行/安全等告警")
    status = "partial" if (unresolved or unverified or unparseable_time) else "success"
    if not records:
        summary = (
            f"已查询 {window_display} 的告警日志，平台返回 0 条"
            + ("（未指定站点时为智能站点范围，非全省全量）" if not stations_provided else "")
            + "。"
        )
        if notes:
            summary += "；".join(notes)
        return {
            "status": "partial" if (unresolved or unverified) else "empty",
            "success": True,
            "data": [],
            "metadata": metadata,
            "summary": summary,
        }
    summary = (
        f"已查询 {window_display} 的告警日志，平台返回 {len(records)} 条"
        f"（未处理 {status_counts['unprocessed']}、已处理 {status_counts['processed']}、"
        f"已消缺 {status_counts['resolved']}、未知状态 {status_counts['unknown']}）；"
        f"涉及 {len(station_codes)} 个站点。"
    )
    if earliest and latest:
        summary += f"首次告警时间范围：{earliest} 至 {latest}。"
    if notes:
        summary += "；".join(notes)
    return {
        "status": status,
        "success": True,
        "data": records,
        "metadata": metadata,
        "summary": summary,
    }


def _normalize_alarm_notice(row: Any) -> dict[str, Any] | None:
    if not isinstance(row, dict) or not row:
        return None
    source = {snake_key(k): v for k, v in row.items()}
    alarm_type, _ = parse_number(source.get("alarm_type"))
    if isinstance(alarm_type, float) and alarm_type.is_integer():
        alarm_type = int(alarm_type)
    status_text = clean_text(source.get("alarm_status"))
    status_label = {"0": "告警中", "1": "已恢复"}.get(status_text or "")
    return {
        "station_code": clean_text(source.get("station_code")),
        "station_name": clean_text(source.get("station_name")),
        "description": clean_text(source.get("description")),
        "alarm_type": alarm_type,
        "alarm_status": status_text,
        "alarm_status_text": status_label,
        "alarm_time": normalize_time_text(source.get("alarm_time")),
        "alarm_grade": clean_text(source.get("alarm_grade")),
    }


def execute_query_station_alarm_logs(
    context: Any,
    mode: Any = "logs",
    stations: Any = None,
    start_time: Any = None,
    end_time: Any = None,
    process_status: Any = None,
    cities: Any = None,
    districts: Any = None,
    station_type: Any = None,
) -> dict[str, Any]:
    tool_name = "query_station_alarm_logs"
    metadata: dict[str, Any] = {"tool_name": tool_name, "mode": mode}
    scope: dict[str, Any] | None = None
    try:
        mode_text = str(mode or "logs").strip().lower()
        if mode_text not in ("logs", "summary"):
            raise ValueError("mode 仅支持 logs 或 summary")
        if mode_text == "summary":
            if stations or cities or districts or station_type or start_time or end_time or process_status is not None:
                raise ValueError(
                    "mode=summary 只返回平台当日智能站点告警态势，不接受 stations/cities/"
                    "districts/station_type/start_time/end_time/process_status；"
                    "区间或站点/地理范围明细请用 mode=logs"
                )
            client = get_gd_suncere_api_client()
            raw = client.query_station_alarm_summary()
            _ensure_success(raw, "告警态势摘要")
            payload = raw.get("result")
            if not isinstance(payload, dict):
                raise PlatformDataError("告警态势摘要 result 不是对象，无法确认结果")
            source = {snake_key(k): v for k, v in payload.items()}
            notices_raw = source.get("alarm_notice")
            stats_raw = source.get("alarm_statistics")
            station_raw = source.get("station_statistics")
            if notices_raw is None and stats_raw is None and station_raw is None:
                raise PlatformDataError("告警态势摘要缺少 AlarmNotice/AlarmStatistics/StationStatistics 字段")
            if notices_raw is None:
                notices_raw = []
            if not isinstance(notices_raw, list):
                raise PlatformDataError("告警态势摘要 AlarmNotice 不是列表，无法确认结果")
            notices = []
            skipped_notices = 0
            for item in notices_raw:
                normalized = _normalize_alarm_notice(item)
                if normalized is None:
                    skipped_notices += 1
                else:
                    notices.append(normalized)
            alarm_stats: list[dict[str, Any]] = []
            if isinstance(stats_raw, list):
                for item in stats_raw:
                    if not isinstance(item, dict):
                        continue
                    item_norm = {snake_key(k): v for k, v in item.items()}
                    value, _ = parse_number(item_norm.get("value"))
                    if isinstance(value, float) and value.is_integer():
                        value = int(value)
                    alarm_stats.append({"name": clean_text(item_norm.get("name")), "value": value})
            station_stats: dict[str, Any] = {}
            if isinstance(station_raw, dict):
                for key, value in station_raw.items():
                    number, _ = parse_number(value)
                    if isinstance(number, float) and number.is_integer():
                        number = int(number)
                    station_stats[snake_key(key)] = number
            if not notices and stats_raw is None and station_raw is None:
                raise PlatformDataError("告警态势摘要没有可解释内容")
            metadata.update({
                "source": "StationIntegrateAppService.GetSummaryAlarmInfo",
                "alarm_statistics": alarm_stats,
                "station_statistics": station_stats,
                "row_count": len(notices),
                "skipped_notices": skipped_notices,
                "scope_note": (
                    "GetSummaryAlarmInfo 固定统计平台“当日”智能站点告警，并过滤为警报类型且"
                    "严重程度不低于轻微；不是指定时段全量告警日志"
                ),
            })
            stat_text = "、".join(
                f"{item['name']}={item['value']}" for item in alarm_stats if item.get("name")
            )
            station_labels = {
                "online_count": "在线站点",
                "offline_count": "离线站点",
                "general_count": "一般告警站点",
                "serious_count": "严重告警站点",
            }
            station_text = "、".join(
                f"{station_labels.get(key, key)}={value}"
                for key, value in station_stats.items()
                if value is not None
            )
            parts = [f"平台当日智能站点告警态势：告警通知 {len(notices)} 条"]
            if stat_text:
                parts.append(f"告警类型统计（{stat_text}）")
            if station_text:
                parts.append(f"站点状态（{station_text}）")
            summary = "；".join(parts) + "。该概览按平台当日实时范围生成，不等同于指定时段全量告警日志。"
            if skipped_notices:
                summary += f"；有 {skipped_notices} 条无效通知未纳入"
            return {
                "status": "success",
                "success": True,
                "data": notices,
                "metadata": metadata,
                "summary": summary,
            }

        if process_status is not None:
            status_text = str(process_status).strip().lower()
            if status_text not in ALARM_PROCESS_STATUS_MAP:
                raise ValueError(
                    "process_status 仅支持 unprocessed（未处理）、processed（已处理）、"
                    "resolved（已消缺）"
                )
            mapped_status: str | None = ALARM_PROCESS_STATUS_MAP[status_text]
        else:
            mapped_status = None
        start, end, window_display = _normalize_alarm_window(start_time, end_time)
        cleaned_stations = _clean_objects(stations, "stations")
        cleaned_cities = _clean_objects(cities, "cities")
        cleaned_districts = _clean_objects(districts, "districts")
        type_text = clean_text(station_type)
        resolved_codes: list[str] = []
        unresolved: list[str] = []
        unverified: list[str] = []
        if cleaned_stations or cleaned_cities or cleaned_districts or type_text:
            scope = _resolve_station_scope(cleaned_stations, cleaned_cities, cleaned_districts, type_text)
            resolved_codes = scope["codes"]
            unresolved = scope["unresolved_stations"]
            unverified = scope["unverified_codes"]
            metadata["station_scope_resolution"] = scope["scope_meta"]
            if not resolved_codes:
                return _attach_scope_to_result(
                    _failed(
                        tool_name,
                        _scope_failure_message(scope),
                        {"mode": "logs", "station_scope_resolution": scope["scope_meta"]},
                    ),
                    scope,
                )
        has_station_scope = bool(scope)
        metadata.update({
            "time_window": {"start": start, "end": end},
            "requested_station_codes": resolved_codes,
            "resolved_codes": resolved_codes,
            "unresolved_inputs": unresolved,
            "unverified_codes": unverified,
            "process_status_filter": mapped_status,
        })
        client = get_gd_suncere_api_client()
        raw = client.query_station_alarm_logs(
            start_time=start,
            end_time=end,
            station_codes=resolved_codes or None,
            process_status=mapped_status,
        )
        _ensure_success(raw, "告警日志")
        payload = raw.get("result")
        if not isinstance(payload, list):
            raise PlatformDataError("告警日志响应 result 不是列表，无法确认结果")
        result = _handle_alarm_logs_result(
            payload, start, end, window_display, has_station_scope,
            unresolved, unverified, resolved_codes, mapped_status,
        )
        if scope:
            result = _attach_scope_to_result(result, scope)
        return result
    except ValueError as exc:
        return _failed(tool_name, f"参数无效，查询未执行：{sanitize_error_text(exc)}", metadata)
    except PlatformDataError as exc:
        return _failed(tool_name, sanitize_error_text(exc), metadata)
    except Exception as exc:
        logger.error(
            "station_alarm_logs_failed",
            mode=mode,
            error_type=type(exc).__name__,
        )
        return _failed(
            tool_name,
            "查询失败，无法确认结果：" + sanitize_error_text(exc),
            metadata,
        )

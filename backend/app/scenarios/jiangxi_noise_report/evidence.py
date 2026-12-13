"""江西省声环境质量报告证据包：确定性取数、重算、绘图与清单。

Agent 只读取本模块产出的证据包写分析与成稿，不允许重新查库或自行计算，
从而避免缺测值 -99 被当作真实数值参与统计，也避免同一段绘图代码被反复重试。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.project_config.extensions.jiangxi.backend.noise.client import (
    JiangxiNoiseDataClient,
    JiangxiNoiseClientError,
    format_platform_time,
)
from app.scheduled_tasks.models.event import TaskEvent
from app.utils.path_config import format_agent_path, get_data_registry

from . import charts
from .constants import (
    AREA_CLASS_SERIES,
    CITY_CODES,
    CITY_NAME_BY_CODE,
    DAY_WEIGHT,
    EVENT_MONTHLY,
    EVENT_WEEKLY,
    FUNCTION_AREA_LIMITS,
    FUNCTION_AREA_ORDER,
    MISSING_VALUE,
    NIGHT_WEIGHT,
    SCHEMA_MONTHLY,
    SCHEMA_WEEKLY,
)

logger = logging.getLogger(__name__)

TZ = ZoneInfo("Asia/Shanghai")
REPORT_KINDS = {"weekly": SCHEMA_WEEKLY, "monthly": SCHEMA_MONTHLY}
EVENT_TYPES = {"weekly": EVENT_WEEKLY, "monthly": EVENT_MONTHLY}

AUDITED = 1
ANY_RANGE = 100
DAY_RANGE = 30
MONTH_RANGE = 40
REGION_CITY = 2

DETAIL_PAGE_SIZE = 500
DETAIL_MAX_PAGES = 40
EVENT_CHUNK_DAYS = 30

NUMERIC_STAT_KEYS = (
    "dayTimeComplianceCount",
    "nightTimeComplianceCount",
    "monitorStationDayCount",
    "monitorStationNightCount",
    "ld_Value",
    "ln_Value",
    "ldn_Value",
    "vdR_Value",
)


def resolve_period(kind: str, now: datetime | None = None) -> dict[str, str]:
    """按报告类型解析统计周期、环比周期、同比周期与趋势起点。"""
    now = now or datetime.now(TZ)
    today = now.date()
    if kind == "weekly":
        current_monday = today - timedelta(days=today.weekday())
        end = current_monday - timedelta(days=1)
        start = end - timedelta(days=6)
        prev_end, prev_start = start - timedelta(days=1), start - timedelta(days=7)
        yoy_end, yoy_start = end - timedelta(days=364), start - timedelta(days=364)
        trend_start = start - timedelta(weeks=5)
        label = f"{start:%Y年%m月%d日}—{end:%m月%d日}"
        granularity = "week"
    elif kind == "monthly":
        end = today.replace(day=1) - timedelta(days=1)
        start = end.replace(day=1)
        prev_end = start - timedelta(days=1)
        prev_start = prev_end.replace(day=1)
        try:
            yoy_start = start.replace(year=start.year - 1)
            yoy_end = end.replace(year=end.year - 1)
        except ValueError:
            yoy_start = start.replace(year=start.year - 1, day=28)
            yoy_end = end.replace(year=end.year - 1, day=28)
        month_index = start.year * 12 + start.month - 1 - 5
        trend_start = date(month_index // 12, month_index % 12 + 1, 1)
        label = f"{start:%Y年%m月}"
        granularity = "month"
    else:
        raise ValueError(f"unsupported report kind: {kind}")
    return {
        "kind": kind,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "label": label,
        "previous_start": prev_start.isoformat(),
        "previous_end": prev_end.isoformat(),
        "yoy_start": yoy_start.isoformat(),
        "yoy_end": yoy_end.isoformat(),
        "trend_start": trend_start.isoformat(),
        "granularity": granularity,
    }


def _number(value: Any) -> float | None:
    """把缺测值 -99、空串与非有限数统一归一为 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number == MISSING_VALUE:
        return None
    return number


def _round(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def _rate(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return round(numerator / denominator * 100, 1)


def _overall(day_rate: float | None, night_rate: float | None) -> float | None:
    parts = [(DAY_WEIGHT, day_rate), (NIGHT_WEIGHT, night_rate)]
    usable = [(weight, value) for weight, value in parts if value is not None]
    if not usable:
        return None
    total_weight = sum(weight for weight, _ in usable)
    return round(sum(weight * value for weight, value in usable) / total_weight, 1)


def _weighted(pairs: list[tuple[float | None, float | None]]) -> float | None:
    usable = [(value, weight) for value, weight in pairs
              if value is not None and weight is not None and weight > 0]
    if not usable:
        values = [value for value, _ in pairs if value is not None]
        return _round(sum(values) / len(values)) if values else None
    total = sum(weight for _, weight in usable)
    return _round(sum(value * weight for value, weight in usable) / total)


def _day(value: Any) -> str | None:
    text = str(value or "").strip()
    return text[:10] if len(text) >= 10 and text[4] == "-" else None


def _week_key(day: str) -> str:
    parsed = date.fromisoformat(day)
    iso = parsed.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def _week_label(day: str) -> str:
    parsed = date.fromisoformat(day)
    iso = parsed.isocalendar()
    return f"{iso.year}年第{iso.week}周"


def _month_key(day: str) -> str:
    return day[:7]


def _month_label(day: str) -> str:
    return f"{int(day[5:7])}月"


def _dimension(kind: str, day: str) -> tuple[str, str]:
    if kind == "monthly":
        return _month_key(day), _month_label(day)
    return _week_key(day), _week_label(day)


def _row_day(row: dict[str, Any]) -> str | None:
    return _day(row.get("timePoint")) or _day(row.get("monitorDate")) or _day(row.get("dateTimeStr"))


def _phase_totals(rows: list[dict[str, Any]], hit_key: str,
                  total_key: str) -> tuple[float, float]:
    """只对同时具备达标数与站点数的行累加，缺测行整行跳过以免污染分母。"""
    hit = total = 0.0
    for row in rows:
        value = _number(row.get(hit_key))
        station = _number(row.get(total_key))
        if value is None or station is None or station <= 0:
            continue
        hit += value
        total += station
    return hit, total


def aggregate_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """按站点数加权聚合区域统计行，缺测单元格被跳过而不是当作真实值。"""
    day_hit, day_total = _phase_totals(rows, "dayTimeComplianceCount", "monitorStationDayCount")
    night_hit, night_total = _phase_totals(rows, "nightTimeComplianceCount",
                                          "monitorStationNightCount")
    ld_pairs: list[tuple[float | None, float | None]] = []
    ln_pairs: list[tuple[float | None, float | None]] = []
    ldn_pairs: list[tuple[float | None, float | None]] = []
    vdr_pairs: list[tuple[float | None, float | None]] = []
    days: set[str] = set()
    cities: set[str] = set()
    for row in rows:
        station_day = _number(row.get("monitorStationDayCount"))
        station_night = _number(row.get("monitorStationNightCount"))
        fallback = station_day if station_day is not None else _number(row.get("buildStationCount"))
        ld_pairs.append((_number(row.get("ld_Value")), fallback))
        ln_pairs.append((_number(row.get("ln_Value")),
                         station_night if station_night is not None else fallback))
        ldn_pairs.append((_number(row.get("ldn_Value")), fallback))
        vdr_pairs.append((_number(row.get("vdR_Value")), fallback))
        row_day = _row_day(row)
        if row_day:
            days.add(row_day)
        code = str(row.get("cityCode") or "").strip()
        if code in CITY_NAME_BY_CODE:
            cities.add(code)
    day_rate = _rate(day_hit, day_total)
    night_rate = _rate(night_hit, night_total)
    return {
        "day_rate": day_rate,
        "night_rate": night_rate,
        "overall_rate": _overall(day_rate, night_rate),
        "day_count": int(day_hit),
        "day_total": int(day_total),
        "night_count": int(night_hit),
        "night_total": int(night_total),
        "ld": _weighted(ld_pairs),
        "ln": _weighted(ln_pairs),
        "ldn": _weighted(ldn_pairs),
        "vd_r_rate": _weighted(vdr_pairs),
        "valid_day_count": len(days),
        "city_count": len(cities),
        "row_count": len(rows),
    }


def _sum_field(rows: list[dict[str, Any]], name: str) -> float | None:
    total = 0.0
    seen = False
    for row in rows:
        value = _number(row.get(f"{name}_Count"))
        if value is None:
            continue
        total += value
        seen = True
    return total if seen else None


def aggregate_function_areas(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按功能区类别（30~35 后缀）汇总昼夜达标数与达标率。

    平台为每个类别分别给出达标站点数（dayTime_{code}_Count）与纳入统计的
    站点数（station_Day_{code}_Count），两者相除才是该类别的达标率。
    """
    result: list[dict[str, Any]] = []
    for code, name in AREA_CLASS_SERIES:
        day_hit = _sum_field(rows, f"dayTime_{code}")
        day_total = _sum_field(rows, f"station_Day_{code}")
        night_hit = _sum_field(rows, f"nightTime_{code}")
        night_total = _sum_field(rows, f"station_Night_{code}")
        day_rate = _rate(day_hit, day_total)
        night_rate = _rate(night_hit, night_total)
        limits = FUNCTION_AREA_LIMITS.get(name, (None, None))
        result.append({
            "code": code,
            "name": name,
            "day_count": None if day_hit is None else int(day_hit),
            "day_total": None if day_total is None else int(day_total),
            "day_rate": day_rate,
            "night_count": None if night_hit is None else int(night_hit),
            "night_total": None if night_total is None else int(night_total),
            "night_rate": night_rate,
            "day_limit": limits[0],
            "night_limit": limits[1],
            "ld": _weighted([(_number(row.get(f"ld_{code}_Value")),
                              _number(row.get(f"station_Day_{code}_Count"))) for row in rows]),
            "ln": _weighted([(_number(row.get(f"ln_{code}_Value")),
                              _number(row.get(f"station_Night_{code}_Count"))) for row in rows]),
            "has_data": day_rate is not None or night_rate is not None,
        })
    return result


def build_trend(kind: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 ISO 周或自然月分桶，输出与当前期口径一致的达标率序列。"""
    buckets: dict[str, list[dict[str, Any]]] = {}
    labels: dict[str, str] = {}
    for row in rows:
        row_day = _row_day(row)
        if not row_day:
            continue
        key, label = _dimension(kind, row_day)
        buckets.setdefault(key, []).append(row)
        labels[key] = label
    trend: list[dict[str, Any]] = []
    for key in sorted(buckets):
        summary = aggregate_rows(buckets[key])
        trend.append({
            "key": key,
            "label": labels[key],
            "day_rate": summary["day_rate"],
            "night_rate": summary["night_rate"],
            "overall_rate": summary["overall_rate"],
            "ld": summary["ld"],
            "ln": summary["ln"],
            "row_count": summary["row_count"],
            "valid_day_count": summary["valid_day_count"],
        })
    return trend


def city_ranking(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """11 个设区市固定顺序，缺数据保留 None 由前端/成稿标注为缺测。"""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        code = str(row.get("cityCode") or "").strip()
        if code in CITY_NAME_BY_CODE:
            grouped.setdefault(code, []).append(row)
    ranking: list[dict[str, Any]] = []
    for code, name in CITY_CODES:
        summary = aggregate_rows(grouped.get(code, []))
        ranking.append({
            "city_code": code,
            "city_name": name,
            "day_rate": summary["day_rate"],
            "night_rate": summary["night_rate"],
            "overall_rate": summary["overall_rate"],
            "ld": summary["ld"],
            "ln": summary["ln"],
            "ldn": summary["ldn"],
            "day_count": summary["day_count"],
            "day_total": summary["day_total"],
            "night_count": summary["night_count"],
            "night_total": summary["night_total"],
            "valid_day_count": summary["valid_day_count"],
            "has_data": bool(grouped.get(code)),
        })
    return ranking


def dedupe_detail(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 (stationCode, monitorDate) 去重，抵消未翻页导致的重复批次。"""
    seen: set[tuple[str, str]] = set()
    result: list[dict[str, Any]] = []
    for row in rows:
        station = str(row.get("stationCode") or "").strip()
        row_day = _day(row.get("monitorDate")) or _row_day(row)
        if not station or not row_day:
            continue
        key = (station, row_day)
        if key in seen:
            continue
        seen.add(key)
        result.append(row)
    result.sort(key=lambda item: (str(item.get("monitorDate") or ""), str(item.get("stationCode") or "")))
    return result


def _limits(row: dict[str, Any]) -> tuple[float | None, float | None]:
    area = str(row.get("functionAreaName") or "").strip()
    day_limit = _number(row.get("ldLimit"))
    night_limit = _number(row.get("lnLimit"))
    fallback = FUNCTION_AREA_LIMITS.get(area, (None, None))
    return (day_limit if day_limit is not None else fallback[0],
            night_limit if night_limit is not None else fallback[1])


def build_exceedances(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """逐条判定昼夜超标，产出明细与按站点聚合的超标排序。"""
    details: list[dict[str, Any]] = []
    by_station: dict[str, dict[str, Any]] = {}
    for row in rows:
        ld = _number(row.get("ld"))
        ln = _number(row.get("ln"))
        day_limit, night_limit = _limits(row)
        day_bad = row.get("dayQualified") is False or (
            ld is not None and day_limit is not None and ld > day_limit)
        night_bad = row.get("nightQualified") is False or (
            ln is not None and night_limit is not None and ln > night_limit)
        if not (day_bad or night_bad):
            continue
        station = str(row.get("stationCode") or "").strip()
        detail = {
            "station_code": station,
            "station_name": row.get("stationName"),
            "city_name": row.get("cityName"),
            "district_name": row.get("districtName"),
            "monitor_date": _day(row.get("monitorDate")),
            "function_area": row.get("functionAreaName"),
            "ld": ld,
            "ld_limit": day_limit,
            "day_exceed": bool(day_bad) and ld is not None and day_limit is not None,
            "ln": ln,
            "ln_limit": night_limit,
            "night_exceed": bool(night_bad) and ln is not None and night_limit is not None,
            "lmax": _number(row.get("lMax")),
            "day_over_by": _round(ld - day_limit) if ld is not None and day_limit is not None and day_bad else None,
            "night_over_by": _round(ln - night_limit) if ln is not None and night_limit is not None and night_bad else None,
        }
        details.append(detail)
        bucket = by_station.setdefault(station, {
            "station_code": station,
            "station_name": detail["station_name"],
            "city_name": detail["city_name"],
            "district_name": detail["district_name"],
            "function_area": detail["function_area"],
            "day_exceed_count": 0,
            "night_exceed_count": 0,
            "max_day_over": None,
            "max_night_over": None,
            "dates": [],
        })
        if detail["day_exceed"]:
            bucket["day_exceed_count"] += 1
        if detail["night_exceed"]:
            bucket["night_exceed_count"] += 1
        for key, over in (("max_day_over", detail["day_over_by"]),
                          ("max_night_over", detail["night_over_by"])):
            if over is not None and (bucket[key] is None or over > bucket[key]):
                bucket[key] = over
        if detail["monitor_date"]:
            bucket["dates"].append(detail["monitor_date"])
    summary = sorted(
        by_station.values(),
        key=lambda item: (item["day_exceed_count"] + item["night_exceed_count"],
                          item["max_day_over"] or 0.0, item["max_night_over"] or 0.0),
        reverse=True,
    )
    day_only = sum(1 for item in details if item["day_exceed"] and not item["night_exceed"])
    night_only = sum(1 for item in details if item["night_exceed"] and not item["day_exceed"])
    both = sum(1 for item in details if item["day_exceed"] and item["night_exceed"])
    return {
        "detail_count": len(details),
        "station_count": len(summary),
        "day_exceed_count": sum(1 for item in details if item["day_exceed"]),
        "night_exceed_count": sum(1 for item in details if item["night_exceed"]),
        "day_only_count": day_only,
        "night_only_count": night_only,
        "both_count": both,
        "details": details,
        "summary": summary,
    }


_SOURCE_NAME_KEYS = ("sourceTypeName", "sourceName", "typeName", "noiseSourceName",
                     "noiseSourceType", "name", "label", "categoryName")
_SOURCE_COUNT_KEYS = ("count", "value", "eventCount", "totalCount", "num", "number")
_SOURCE_RATIO_KEYS = ("ratio", "percent", "rate", "percentage", "proportion")


def _pick(row: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in row and row[key] not in (None, ""):
            return row[key]
    return None


def extract_sources(payload: Any) -> list[dict[str, Any]]:
    """容错解析声源结构返回，字段名以实测为准，缺失时自动补算占比。"""
    if isinstance(payload, dict):
        candidate = payload.get("pieData") or payload.get("data") or payload.get("rows")
        if isinstance(candidate, list):
            rows = candidate
        elif isinstance(payload, list):
            rows = payload
        else:
            rows = [payload]
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []
    result: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = _pick(row, _SOURCE_NAME_KEYS)
        count = _number(_pick(row, _SOURCE_COUNT_KEYS))
        ratio = _number(_pick(row, _SOURCE_RATIO_KEYS))
        if name is None and count is None:
            continue
        result.append({
            "name": str(name) if name is not None else "未标注",
            "count": count,
            "ratio": ratio,
        })
    total = sum(item["count"] for item in result if item["count"] is not None)
    for item in result:
        if item["ratio"] is None and item["count"] is not None and total > 0:
            item["ratio"] = round(item["count"] / total * 100, 1)
    result.sort(key=lambda item: (item["count"] is None, -(item["count"] or 0.0)))
    return result


def build_source_comparison(current: list[dict[str, Any]],
                            previous: list[dict[str, Any]]) -> dict[str, Any]:
    prev_map = {item["name"]: item for item in previous}
    rows: list[dict[str, Any]] = []
    for item in current:
        before = prev_map.get(item["name"], {})
        current_ratio = item.get("ratio")
        previous_ratio = before.get("ratio")
        change = (round(current_ratio - previous_ratio, 1)
                  if current_ratio is not None and previous_ratio is not None else None)
        rows.append({
            "name": item["name"],
            "count": item.get("count"),
            "ratio": current_ratio,
            "previous_ratio": previous_ratio,
            "ratio_change": change,
        })
    primary = None
    ranked = [item for item in rows if item["ratio"] is not None]
    if ranked:
        best = max(ranked, key=lambda item: item["ratio"])
        primary = {"name": best["name"], "ratio": best["ratio"]}
    return {
        "rows": rows,
        "ratio_change": {item["name"]: item["ratio_change"] for item in rows
                         if item.get("ratio_change") is not None},
        "primary": primary,
        "available": bool(rows),
    }


_EVENT_TIME_KEYS = ("startTime", "beginTime", "dataTime", "eventTime", "occurTime",
                    "monitorTime", "createTime", "timePoint")


def extract_events(payload: Any) -> list[dict[str, Any]]:
    """容错解析超标事件列表，按发生时间倒序，字段缺失时保留 None。"""
    if isinstance(payload, dict):
        candidate = payload.get("data") or payload.get("items") or payload.get("rows")
        rows = candidate if isinstance(candidate, list) else []
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []
    events: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        events.append({
            "time": _pick(row, _EVENT_TIME_KEYS),
            "station_name": _pick(row, ("stationName", "pointName", "name")),
            "city_name": _pick(row, ("cityName", "areaName")),
            "event_type": _pick(row, ("eventTypeName", "noiseTypeName", "eventType")),
            "exceed_value": _number(_pick(row, ("exceedValue", "overValue", "exceed", "ld"))),
            "duration_minutes": _number(_pick(row, ("duration", "durationMinutes", "lastTime"))),
        })
    events.sort(key=lambda item: str(item.get("time") or ""), reverse=True)
    return events


def build_data_quality(stat_rows: list[dict[str, Any]],
                       detail_rows: list[dict[str, Any]],
                       station_count: int) -> dict[str, Any]:
    """统计缺测比例与明细覆盖，作为口径说明和告警依据。"""
    missing = numeric = 0
    for row in stat_rows:
        for key in NUMERIC_STAT_KEYS:
            if key not in row:
                continue
            numeric += 1
            if _number(row.get(key)) is None:
                missing += 1
    detail_days = {_day(row.get("monitorDate")) for row in detail_rows}
    detail_days.discard(None)
    detail_stations = {str(row.get("stationCode") or "").strip() for row in detail_rows}
    detail_stations.discard("")
    return {
        "statistics_row_count": len(stat_rows),
        "numeric_cells": numeric,
        "missing_cells": missing,
        "missing_ratio": round(missing / numeric * 100, 1) if numeric else None,
        "detail_row_count": len(detail_rows),
        "detail_station_count": len(detail_stations),
        "detail_day_count": len(detail_days),
        "detail_days": sorted(detail_days),
        "station_count": station_count,
    }


def _client() -> JiangxiNoiseDataClient:
    return JiangxiNoiseDataClient.from_env()


async def _region_stats(client: JiangxiNoiseDataClient, start: str,
                        end: str) -> list[dict[str, Any]]:
    body = {
        "regionType": REGION_CITY,
        "includeProvince": False,
        "timeType": ANY_RANGE,
        "dataType": AUDITED,
        "timePoint": [f"{start} 00:00:00", f"{end} 23:59:59"],
        "codes": [code for code, _ in CITY_CODES],
    }
    payload = await client.query_platform_api("region_period_stats", json_body=body)
    return [row for row in payload.get("data", []) if isinstance(row, dict)]


async def fetch_stat_rows(client: JiangxiNoiseDataClient, start: str,
                          end: str) -> list[dict[str, Any]]:
    """按城市维度取区域周期统计；日粒度失败时回退到整段聚合。"""
    try:
        rows = await _region_stats(client, start, end)
        if rows:
            return rows
    except JiangxiNoiseClientError as exc:
        logger.warning("jiangxi_noise_region_stats_failed", extra={"code": exc.code})
    body = {
        "regionType": REGION_CITY,
        "includeProvince": False,
        "timeType": DAY_RANGE if start == end else MONTH_RANGE,
        "dataType": AUDITED,
        "timePoint": [f"{start} 00:00:00", f"{end} 23:59:59"],
        "codes": [code for code, _ in CITY_CODES],
    }
    payload = await client.query_platform_api("region_period_stats", json_body=body)
    return [row for row in payload.get("data", []) if isinstance(row, dict)]


async def fetch_quality_detail(client: JiangxiNoiseDataClient, start: str,
                               end: str) -> list[dict[str, Any]]:
    """翻页取监测明细并去重：缺页会让样本只剩首日，必须显式翻到 last page。"""
    collected: list[dict[str, Any]] = []
    for _ in range(DETAIL_MAX_PAGES):
        body = {
            "startTime": f"{start} 00:00:00",
            "endTime": f"{end} 23:59:59",
            "stationCodes": [],
            "skipCount": len(collected),
            "maxResultCount": DETAIL_PAGE_SIZE,
        }
        payload = await client.query_platform_api("quality_detail", json_body=body)
        rows = [row for row in payload.get("data", []) if isinstance(row, dict)]
        if not rows:
            break
        collected.extend(rows)
        total = payload.get("total_count")
        if isinstance(total, int) and len(collected) >= total:
            break
        if len(rows) < DETAIL_PAGE_SIZE:
            break
    return dedupe_detail(collected)


async def fetch_source_analysis(client: JiangxiNoiseDataClient, start: str,
                                end: str, dimension: str = "city") -> Any:
    params: dict[str, Any] = {
        "areaType": REGION_CITY,
        "skipCount": 0,
        "maxResultCount": 1000,
        "timePoint[0]": f"{start} 00:00:00",
        "timePoint[1]": f"{end} 23:59:59",
    }
    client.build_array_params(params, "codes", [code for code, _ in CITY_CODES])
    payload = await client.query_platform_api("source_analysis", params=params)
    return payload.get("data")


async def fetch_station_codes(client: JiangxiNoiseDataClient) -> list[str]:
    payload = await client.query_platform_api("station_directory")
    rows = payload.get("data") or []
    if isinstance(rows, dict):
        rows = rows.get("items") or rows.get("data") or []
    codes: list[str] = []
    seen: set[str] = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("uniqueCode") or row.get("stationCode") or "").strip()
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def _chunked(values: list[str], size: int) -> list[list[str]]:
    return [values[index:index + size] for index in range(0, len(values), size)]


async def fetch_events(client: JiangxiNoiseDataClient, start: str, end: str,
                       station_codes: list[str] | None = None) -> list[dict[str, Any]]:
    """按事件接口 31 天窗口与站点上限分段取数；接口异常时返回已取到的部分。"""
    if not station_codes:
        return []
    params_events: list[dict[str, Any]] = []
    for chunk in _chunked(station_codes, 40):
        params: dict[str, Any] = {
            "skipCount": 0,
            "maxResultCount": 1000,
            "isExceed": "false",
            "dataTime[0]": f"{start} 00:00:00",
            "dataTime[1]": f"{end} 23:59:59",
        }
        client.build_array_params(params, "codes", chunk)
        params_events.append(params)
    events: list[dict[str, Any]] = []
    for params in params_events:
        try:
            payload = await client.query_platform_api("event_list", params=params)
        except JiangxiNoiseClientError as exc:
            logger.warning("jiangxi_noise_event_list_unavailable",
                           extra={"code": exc.code})
            continue
        events.extend(extract_events(payload.get("data")))
    return events


def build_evidence(kind: str, sources: dict[str, Any], *, period: dict[str, str],
                   now: datetime | None = None) -> dict[str, Any]:
    """把各来源整理成一份自洽、可复算的事实快照。"""
    now = now or datetime.now(TZ)
    stat_rows = sources.get("stats", [])
    detail_rows = sources.get("detail", [])
    current = aggregate_rows(stat_rows)
    previous = aggregate_rows(sources.get("previous_stats", []))
    yoy = aggregate_rows(sources.get("yoy_stats", []))
    areas = aggregate_function_areas(stat_rows)
    trend = build_trend(kind, sources.get("trend_stats", []) or stat_rows)
    cities = city_ranking(stat_rows)
    exceedances = build_exceedances(detail_rows)
    source_rows = extract_sources(sources.get("source_current"))
    source_prev_rows = extract_sources(sources.get("source_previous"))
    source_comparison = build_source_comparison(source_rows, source_prev_rows)
    events = sources.get("events", [])
    quality = build_data_quality(stat_rows, detail_rows, sources.get("station_count", 0))

    warnings: list[str] = []
    if current["day_rate"] is None or current["night_rate"] is None:
        warnings.append("本期达标率缺失，报告正文不得给出达标率结论")
    if not trend:
        warnings.append("趋势序列为空，趋势分析需标注数据不足")
    missing_ratio = quality["missing_ratio"]
    if missing_ratio is not None and missing_ratio >= 20:
        warnings.append(f"统计单元缺测比例 {missing_ratio}%，结论口径须说明")
    expected_days = 1
    if kind == "weekly":
        expected_days = 7
    else:
        end = date.fromisoformat(period["end"])
        expected_days = end.day
    if quality["detail_day_count"] < expected_days:
        warnings.append(
            f"监测明细仅覆盖 {quality['detail_day_count']}/{expected_days} 天，"
            "超标明细不代表整期全量"
        )
    if not source_comparison["available"]:
        warnings.append("声源结构数据缺失，声源分析章节只能定性描述")
    if stat_rows and not events:
        warnings.append("超标事件接口未返回数据，事件列表留空")

    return {
        "schema_version": REPORT_KINDS[kind],
        "report_kind": kind,
        "period": period,
        "generated_at": now.isoformat(),
        "scope": {
            "province": "江西省",
            "city_count": len(CITY_CODES),
            "station_count": sources.get("station_count", 0),
        },
        "summary": current,
        "previous": previous,
        "year_on_year": yoy,
        "comparison": {
            "day_rate_change": _delta(current["day_rate"], previous["day_rate"]),
            "night_rate_change": _delta(current["night_rate"], previous["night_rate"]),
            "overall_rate_change": _delta(current["overall_rate"], previous["overall_rate"]),
            "day_rate_yoy": _delta(current["day_rate"], yoy["day_rate"]),
            "night_rate_yoy": _delta(current["night_rate"], yoy["night_rate"]),
            "ld_change": _delta(current["ld"], previous["ld"]),
            "ln_change": _delta(current["ln"], previous["ln"]),
        },
        "city_ranking": cities,
        "function_areas": areas,
        "function_area_order": list(FUNCTION_AREA_ORDER),
        "trend": trend,
        "exceedances": exceedances,
        "sources": source_rows,
        "source_comparison": source_comparison,
        "events": events,
        "data_quality": quality,
        "warnings": warnings,
    }


def _delta(current: float | None, base: float | None) -> float | None:
    if current is None or base is None:
        return None
    return round(current - base, 1)


def _brief(facts: dict[str, Any]) -> dict[str, Any]:
    """给 Agent 的上下文精简版：保留结论所需事实，截断长列表控制上下文体积。"""
    exceedances = facts["exceedances"]
    return {
        "schema_version": facts["schema_version"],
        "report_kind": facts["report_kind"],
        "period": facts["period"],
        "scope": facts["scope"],
        "summary": facts["summary"],
        "previous": facts["previous"],
        "year_on_year": facts["year_on_year"],
        "comparison": facts["comparison"],
        "city_ranking": facts["city_ranking"],
        "function_areas": facts["function_areas"],
        "trend": facts["trend"],
        "exceedance_summary": exceedances["summary"][:15],
        "exceedance_detail_top": exceedances["details"][:20],
        "exceedance_counts": {
            "detail_count": exceedances["detail_count"],
            "station_count": exceedances["station_count"],
            "day_exceed_count": exceedances["day_exceed_count"],
            "night_exceed_count": exceedances["night_exceed_count"],
            "both_count": exceedances["both_count"],
        },
        "sources": facts["sources"],
        "source_comparison": facts["source_comparison"],
        "events": facts["events"][:15],
        "data_quality": facts["data_quality"],
        "warnings": facts["warnings"],
    }


def render_charts(folder: Path, facts: dict[str, Any]) -> list[dict[str, Any]]:
    """按可用数据渲染图表，缺测序列自动跳过并记录原因。"""
    chart_dir = folder / "charts"
    chart_dir.mkdir(parents=True, exist_ok=True)
    kind = facts["report_kind"]
    trend = facts["trend"]
    cities = facts["city_ranking"]
    areas = [item for item in facts["function_areas"] if item["name"] in FUNCTION_AREA_ORDER]
    rendered: list[dict[str, Any]] = []

    def record(result: dict[str, Any], key: str, title: str) -> None:
        entry = {"key": key, "title": title, **result}
        if result.get("rendered") and result.get("name"):
            entry["path"] = format_agent_path(chart_dir / result["name"])
        rendered.append(entry)

    record(
        charts.render_rate_trend(
            chart_dir / "rate_trend.png",
            labels=[item["label"] for item in trend],
            day_rates=[item["day_rate"] for item in trend],
            night_rates=[item["night_rate"] for item in trend],
            title="昼夜达标率变化趋势",
            xlabel="统计周期",
        ),
        "rate_trend", "昼夜达标率变化趋势",
    )
    record(
        charts.render_level_trend(
            chart_dir / "level_trend.png",
            labels=[item["label"] for item in trend],
            day_levels=[item["ld"] for item in trend],
            night_levels=[item["ln"] for item in trend],
            title="昼间/夜间等效声级趋势",
            xlabel="统计周期",
        ),
        "level_trend", "昼间/夜间等效声级趋势",
    )
    record(
        charts.render_city_ranking(
            chart_dir / "city_ranking.png",
            cities=[item["city_name"] for item in cities],
            day_rates=[item["day_rate"] for item in cities],
            night_rates=[item["night_rate"] for item in cities],
            title=f"设区市达标率对比（{facts['period']['label']}）",
        ),
        "city_ranking", "设区市达标率对比",
    )
    record(
        charts.render_function_area(
            chart_dir / "function_area.png",
            areas=[item["name"] for item in areas if item["day_rate"] is not None or item["night_rate"] is not None],
            day_rates=[item["day_rate"] for item in areas if item["day_rate"] is not None or item["night_rate"] is not None],
            night_rates=[item["night_rate"] for item in areas if item["day_rate"] is not None or item["night_rate"] is not None],
            titles={item["name"]: f"{item['name']}\n昼{item['day_limit']:.0f}/夜{item['night_limit']:.0f}"
                    if item["day_limit"] and item["night_limit"] else item["name"] for item in areas},
            title="功能区类别达标率对比",
        ),
        "function_area", "功能区类别达标率对比",
    )
    record(
        charts.render_source_structure(
            chart_dir / "source_structure.png",
            labels=[item["name"] for item in facts["sources"]],
            counts=[item["count"] for item in facts["sources"]],
            title="噪声声源结构占比",
        ),
        "source_structure", "噪声声源结构占比",
    )
    top = sorted(facts["exceedances"]["summary"], key=lambda item: item["max_day_over"] or 0.0,
                 reverse=True)[:10]
    record(
        charts.render_exceedance_ranking(
            chart_dir / "exceedance_ranking.png",
            stations=[item["station_name"] or item["station_code"] for item in top],
            values=[item["max_day_over"] or item["max_night_over"] for item in top],
            title="昼间超标站点排序",
        ),
        "exceedance_ranking", "昼间超标站点排序",
    )
    return rendered


async def collect_sources(kind: str, period: dict[str, str]) -> dict[str, Any]:
    """并发拉取证据包所需的全部来源，单个来源失败不影响其余来源。"""
    client = _client()

    async def safe(coro: Any, label: str, default: Any) -> Any:
        try:
            return await coro
        except JiangxiNoiseClientError as exc:
            logger.warning("jiangxi_noise_source_failed",
                           extra={"source": label, "code": exc.code})
            return default

    station_codes = await safe(fetch_station_codes(client), "station_directory", [])
    detail, events, source_current, source_previous = await asyncio.gather(
        safe(fetch_quality_detail(client, period["start"], period["end"]), "quality_detail", []),
        safe(fetch_events(client, period["start"], period["end"], station_codes), "event_list", []),
        safe(fetch_source_analysis(client, period["start"], period["end"]), "source_analysis", None),
        safe(fetch_source_analysis(client, period["previous_start"], period["previous_end"]),
             "source_analysis_previous", None),
    )
    return {
        "stats": await safe(fetch_stat_rows(client, period["start"], period["end"]), "region_period_stats", []),
        "previous_stats": await safe(
            fetch_stat_rows(client, period["previous_start"], period["previous_end"]),
            "region_period_stats_previous", []),
        "yoy_stats": await safe(
            fetch_stat_rows(client, period["yoy_start"], period["yoy_end"]),
            "region_period_stats_yoy", []),
        "trend_stats": await safe(
            fetch_stat_rows(client, period["trend_start"], period["end"]),
            "region_period_stats_trend", []),
        "detail": detail,
        "events": events,
        "source_current": source_current,
        "source_previous": source_previous,
        "station_count": len(station_codes),
    }


def write_evidence_package(kind: str, sources: dict[str, Any] | None = None, *,
                           now: datetime | None = None,
                           registry: Path | None = None) -> dict[str, Any]:
    """落盘 facts/report_brief/manifest 与图表，返回事件 payload 需要的路径。"""
    now = now or datetime.now(TZ)
    period = resolve_period(kind, now)
    if sources is None:
        sources = asyncio.run(collect_sources(kind, period))
    facts = build_evidence(kind, sources, period=period, now=now)
    folder = ((registry or get_data_registry()) / "jiangxi_noise_situation"
              / f"{kind}_{date.fromisoformat(period['start']):%Y%m%d}_{uuid4().hex[:8]}")
    folder.mkdir(parents=True, exist_ok=False)
    rendered = render_charts(folder, facts)
    facts["charts"] = rendered
    facts_path = folder / "facts.json"
    facts_path.write_text(json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8")
    brief = _brief(facts)
    brief["charts"] = [item for item in rendered if item.get("rendered")]
    brief_path = folder / "report_brief.json"
    brief_path.write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest = {
        "schema_version": REPORT_KINDS[kind],
        "report_kind": kind,
        "period": period,
        "generated_at": now.isoformat(),
        "facts_path": format_agent_path(facts_path),
        "report_brief_path": format_agent_path(brief_path),
        "charts": brief["charts"],
        "chart_skipped": [{"key": item["key"], "reason": item.get("reason")}
                          for item in rendered if not item.get("rendered")],
        "warnings": facts["warnings"],
    }
    manifest_path = folder / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                             encoding="utf-8")
    return {
        "manifest_path": format_agent_path(manifest_path),
        "report_brief_path": format_agent_path(brief_path),
        "facts_path": format_agent_path(facts_path),
        "report_kind": kind,
        "period_label": period["label"],
        "start_date": period["start"],
        "end_date": period["end"],
        "chart_count": len(brief["charts"]),
        "warnings": facts["warnings"],
    }


def _event(kind: str, package: dict[str, Any], now: datetime) -> TaskEvent:
    stamp = f"{now:%Y%m%d}-{now:%H%M%S}-{uuid4().hex[:8]}"
    return TaskEvent(
        event_id=f"jiangxi-noise-{kind}-{stamp}",
        event_type=EVENT_TYPES[kind],
        occurred_at=now,
        attributes={
            "report_kind": kind,
            "start_date": package["start_date"],
            "end_date": package["end_date"],
        },
        payload={
            "report_kind": kind,
            "period_label": package["period_label"],
            "evidence_package_path": package["manifest_path"],
            "report_brief_path": package["report_brief_path"],
            "chart_count": package["chart_count"],
            "warning_count": len(package["warnings"]),
        },
    )


async def build_weekly_evidence_event(_task: Any = None) -> TaskEvent:
    now = datetime.now(TZ)
    package = await asyncio.to_thread(write_evidence_package, "weekly", None, now=now)
    return _event("weekly", package, now)


async def build_monthly_evidence_event(_task: Any = None) -> TaskEvent:
    now = datetime.now(TZ)
    package = await asyncio.to_thread(write_evidence_package, "monthly", None, now=now)
    return _event("monthly", package, now)

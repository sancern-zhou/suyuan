"""城市发布、官方排名与数据中心发布数据的字段适配与时间校验。

这些入口返回的是平台发布口径，不是常规观测（原始/审核实况、标况），
因此不携带 DataType/NsType；数值仍按 missing/invalid 与原值分开，
禁止把缺测或占位符折算成 0。
"""
from calendar import monthrange
from datetime import datetime

from .numeric_value import parse_value


POLLUTANT_FIELDS = ("SO2", "NO2", "PM10", "CO", "O3", "PM2_5", "O3_8h")
SHORT_FIELDS = ("SO2", "NO2", "PM10", "CO", "O3", "PM2_5", "AQI")
DAY_FIELDS = ("SO2", "NO2", "PM10", "CO", "O3", "PM2_5", "O3_8h", "AQI")
LONG_TERM_FIELDS = ("SO2", "NO2", "PM10", "CO", "O3", "PM2_5", "AQCI", "StandardDays")

_MEASUREMENT_ALIASES = {
    "SO2": ("so2",),
    "NO2": ("no2",),
    "PM10": ("pm10",),
    "CO": ("co",),
    "O3": ("o3",),
    "PM2_5": ("pm2_5", "pm25", "pm2.5"),
    "O3_8h": ("o3_8h",),
    "AQI": ("aqi",),
    "AQCI": ("aqci",),
    "StandardDays": ("standarddays",),
}
_RANK_ALIASES = {
    "SO2": "so2r",
    "NO2": "no2r",
    "O3": "o3r",
    "CO": "cor",
    "PM10": "pm10r",
    "PM2_5": "pm25r",
    "AQI": "aqir",
    "AQCI": "aqcir",
    "StandardDays": "standarddaysr",
}
_LEVEL_ALIASES = {
    "SO2": "so2_level",
    "NO2": "no2_level",
    "O3": "o3_level",
    "CO": "co_level",
    "PM10": "pm10_level",
    "PM2_5": "pm25_level",
}
_PER_ALIASES = {
    "SO2": "so2_per",
    "NO2": "no2_per",
    "O3": "o3_per",
    "CO": "co_per",
    "PM10": "pm10_per",
    "PM2_5": "pm25_per",
}
_NO_POLLUTANT_TEXT = frozenset({"", "-", "—", "None", "none"})

AREA_ALIASES = {
    "广东": "440000",
    "广东省": "440000",
    "全省": "440000",
    "全国": "000001",
    "全国城市": "000001",
    "168城市": "000002",
    "重点城市": "000002",
}
AREA_LABELS = {
    "440000": "广东省（21市）",
    "000001": "全国（平台返回338城）",
    "000002": "全国168重点城市",
}
SHORT_RANK_COLUMNS = frozenset(
    {"AQIR", "SO2R", "NO2R", "PM10R", "COR", "O3R", "PM25R",
     "AQI", "SO2", "NO2", "PM10", "CO", "O3", "PM25"}
)
LONG_RANK_COLUMNS = frozenset(
    {"AQCIR", "SO2R", "NO2R", "PM10R", "COR", "O3R", "PM25R",
     "AQCI", "SO2", "NO2", "PM10", "CO", "O3", "PM25"}
)
GRANULARITY_LABELS = {
    "hour": "小时", "day": "日", "month": "月", "year": "年",
    "hourly": "小时", "daily": "日", "monthly": "月",
    "quarterly": "季度", "yearly": "年", "any_range": "任意时段",
}


def clean_text(value):
    if value is None:
        return None
    if not isinstance(value, str):
        value = str(value)
    text = value.strip()
    return None if text in _NO_POLLUTANT_TEXT else text


def resolve_area_code(area_code) -> str:
    text = str(area_code or "").strip()
    if text in AREA_ALIASES:
        return AREA_ALIASES[text]
    if text.isdigit() and len(text) == 6:
        return text
    raise ValueError("area_code 仅支持6位行政区代码，或 广东/全国/168城市 别名")


def normalize_rank_column_key(column_key, granularity: str) -> str:
    default = "AQIR" if granularity in ("hourly", "daily") else "AQCIR"
    if column_key is None or not str(column_key).strip():
        return default
    key = str(column_key).strip().upper()
    allowed = SHORT_RANK_COLUMNS if granularity in ("hourly", "daily") else LONG_RANK_COLUMNS
    if key not in allowed:
        raise ValueError(f"{granularity} 排名的 column_key 不支持 {key}，可选：{'、'.join(sorted(allowed))}")
    return key


def normalize_order(order) -> str:
    value = str(order or "ascend").strip().lower()
    if value not in ("ascend", "descend"):
        raise ValueError("order 仅支持 ascend 或 descend")
    return value


def _parse_date(value, label: str) -> datetime:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{label} 不能为空")
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError(f"{label} 格式无效，请使用 YYYY-MM-DD")


def _parse_month(value, label: str) -> tuple[int, int]:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{label} 不能为空")
    if len(text) == 7 and text[4] == "-":
        try:
            year, month = (int(part) for part in text.split("-"))
        except ValueError:
            year = month = 0
        if 1 <= month <= 12:
            return year, month
    try:
        stamp = _parse_date(text, label)
    except ValueError as exc:
        raise ValueError(f"{label} 格式无效，请使用 YYYY-MM 或 YYYY-MM-DD") from exc
    return stamp.year, stamp.month


def _parse_year(value, label: str) -> int:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{label} 不能为空")
    if len(text) == 4 and text.isdigit():
        return int(text)
    stamp = _parse_date(text, label)
    return stamp.year


def normalize_period_time(granularity: str, *, time_point=None, start_time=None, end_time=None) -> dict:
    """校验并规范化排名/数据中心发布使用的时点或区间。"""
    if granularity == "any_range":
        if time_point is not None and str(time_point).strip():
            raise ValueError("any_range 使用 start_time/end_time，不使用 time_point")
        start = _parse_date(start_time, "start_time").date()
        end = _parse_date(end_time, "end_time").date()
        if start > end:
            raise ValueError("开始日期晚于结束日期")
        return {
            "time_point": None,
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
            "display": f"{start.isoformat()} 至 {end.isoformat()}",
        }
    if start_time is not None or end_time is not None:
        raise ValueError("仅 any_range 使用 start_time/end_time，其他粒度使用 time_point")
    if not str(time_point or "").strip():
        raise ValueError(f"{granularity} 查询需要 time_point（任意时段使用 start_time/end_time）")
    if granularity == "hourly":
        text = str(time_point).strip()
        stamp = None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
            try:
                stamp = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if stamp is None:
            raise ValueError("hourly 的 time_point 格式无效，请使用 YYYY-MM-DD HH:00")
        if stamp.minute or stamp.second:
            raise ValueError("hourly 的 time_point 须为整点")
        normalized = stamp.strftime("%Y-%m-%d %H:%M:%S")
        return {"time_point": normalized, "start_time": None, "end_time": None, "display": normalized}
    if granularity == "daily":
        stamp = _parse_date(time_point, "time_point").date()
        normalized = stamp.isoformat()
        return {"time_point": normalized, "start_time": None, "end_time": None, "display": normalized}
    if granularity in ("monthly", "quarterly"):
        if granularity == "quarterly":
            text = str(time_point).strip()
            year = quarter = None
            if len(text) == 7 and text[:4].isdigit() and text[4] == "-" and text[5] in ("Q", "q") and text[6].isdigit():
                year, quarter = int(text[:4]), int(text[6])
            elif len(text) == 6 and text[:4].isdigit() and text[4] in ("Q", "q") and text[5].isdigit():
                year, quarter = int(text[:4]), int(text[5])
            if year is not None:
                if not 1 <= quarter <= 4:
                    raise ValueError("季度须在1至4之间")
                month = (quarter - 1) * 3 + 1
            else:
                year, month = _parse_month(time_point, "time_point")
                month = (month - 1) // 3 * 3 + 1
        else:
            year, month = _parse_month(time_point, "time_point")
        normalized = f"{year:04d}-{month:02d}-01"
        return {"time_point": normalized, "start_time": None, "end_time": None, "display": normalized[:7]}
    if granularity == "yearly":
        year = _parse_year(time_point, "time_point")
        normalized = f"{year:04d}-01-01"
        return {"time_point": normalized, "start_time": None, "end_time": None, "display": f"{year:04d}"}
    raise ValueError("未知时间粒度")


def normalize_publish_window(granularity: str, start_time: str, end_time=None) -> dict:
    """校验城市发布查询时间；返回接口参数和展示文本。"""
    end_value = end_time if end_time is not None and str(end_time).strip() else start_time
    if granularity == "hour":
        def parse_hour(value):
            text = str(value or "").strip()
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
                try:
                    return datetime.strptime(text, fmt)
                except ValueError:
                    continue
            raise ValueError("小时发布时间格式无效，请使用 YYYY-MM-DD HH:MM:SS")
        start, end = parse_hour(start_time), parse_hour(end_value)
        if start.minute or start.second or end.minute or end.second:
            raise ValueError("小时发布查询须使用整点")
        if start > end:
            raise ValueError("开始时间晚于结束时间")
        start_param, end_param = start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S")
        display = start_param if start_param == end_param else f"{start_param} 至 {end_param}"
        return {"start_time": start_param, "end_time": end_param, "display": display}
    if granularity == "day":
        start = _parse_date(start_time, "start_time").date()
        end = _parse_date(end_value, "end_time").date()
        if start > end:
            raise ValueError("开始日期晚于结束日期")
        start_param, end_param = f"{start.isoformat()} 00:00:00", f"{end.isoformat()} 23:59:59"
        display = start.isoformat() if start == end else f"{start.isoformat()} 至 {end.isoformat()}"
        return {"start_time": start_param, "end_time": end_param, "display": display}
    if granularity == "month":
        start_year, start_month = _parse_month(start_time, "start_time")
        end_year, end_month = _parse_month(end_value, "end_time")
        if (start_year, start_month) > (end_year, end_month):
            raise ValueError("开始月份晚于结束月份")
        last_day = monthrange(end_year, end_month)[1]
        start_param = f"{start_year:04d}-{start_month:02d}-01 00:00:00"
        end_param = f"{end_year:04d}-{end_month:02d}-{last_day:02d} 23:59:59"
        start_label = f"{start_year:04d}-{start_month:02d}"
        end_label = f"{end_year:04d}-{end_month:02d}"
        display = start_label if start_label == end_label else f"{start_label} 至 {end_label}"
        return {"start_time": start_param, "end_time": end_param, "display": display}
    if granularity == "year":
        start_year = _parse_year(start_time, "start_time")
        end_year = _parse_year(end_value, "end_time")
        if start_year != end_year:
            raise ValueError("年度发布接口仅支持单一年度")
        start_param = f"{start_year:04d}-01-01"
        return {"start_time": start_param, "end_time": start_param, "display": f"{start_year:04d}年"}
    raise ValueError("发布粒度仅支持 hour、day、month、year")


def _normalize_timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("T", " ")
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return text
    if stamp.tzinfo is not None or stamp.microsecond:
        return stamp.isoformat(sep=" ")
    return stamp.strftime("%Y-%m-%d %H:%M:%S") if len(text) > 10 else stamp.date().isoformat()


def _normalize_sync_time(value):
    stamp = _normalize_timestamp(value)
    if not stamp or stamp.startswith("0001-"):
        return None
    return stamp


def _first_present(source, aliases):
    for key in aliases:
        if key in source:
            return key, source[key]
    return None, None


def normalize_publication_rows(
    rows,
    standardizer,
    *,
    source: str,
    kind: str = "city",
    fields=SHORT_FIELDS,
    expected_codes=(),
    page=None,
):
    """把发布/排名/数据中心记录转换为统一的 UDF 记录与质量统计。"""
    del standardizer  # 保留参数保持与 observations.normalize 一致的调用约定
    if not isinstance(rows, list) or any(not isinstance(row, dict) or not row for row in rows):
        raise ValueError("平台发布响应缺少有效记录列表，无法确认查询结果")
    records = []
    counts = {field: {"valid": 0, "invalid": 0, "missing": 0, "absent": 0} for field in fields}
    codes = set()
    duplicate_keys = set()
    duplicates = duplicates_count = 0
    empty_rows = 0
    notes = []
    for raw in rows:
        src = {str(key).lower(): value for key, value in raw.items()}
        code = clean_text(src.get("code") or src.get(kind + "code"))
        if not code:
            raise ValueError("发布数据缺少对象编码，无法确认查询对象")
        codes.add(code)
        timestamp = _normalize_timestamp(src.get("time") if "time" in src else src.get("timepoint"))
        key = (code, timestamp)
        if key in duplicate_keys:
            duplicates_count += 1
        duplicate_keys.add(key)

        name = clean_text(src.get("name") or src.get(kind + "name"))
        record = {
            "Code": code,
            kind + "_code": code,
            "name": name,
        }
        if name:
            record[kind] = name
        if timestamp:
            record["timestamp"] = timestamp
        time_fmt = clean_text(src.get("timefmt"))
        if time_fmt:
            record["time_fmt"] = time_fmt
        sync_time = _normalize_sync_time(src.get("synctime"))
        if sync_time:
            record["sync_time"] = sync_time
        air_level = clean_text(src.get("type") or src.get("air_quality_level"))
        if air_level:
            record["air_quality_level"] = air_level
        primary = clean_text(src.get("primarypollutant") or src.get("primary_pollutant"))
        if primary:
            record["primary_pollutant"] = primary
        measurements = {}
        any_valid_pollutant = False
        for field in fields:
            aliases = _MEASUREMENT_ALIASES[field]
            key_name, raw_value = _first_present(src, aliases)
            if key_name is None:
                counts[field]["absent"] += 1
                measurements[field] = None
                continue
            value, mark, status = parse_value(raw_value)
            measurements[field] = value
            counts[field][status] += 1
            if field in POLLUTANT_FIELDS and status == "valid":
                any_valid_pollutant = True
            if mark:
                record.setdefault("quality_marks", {})[field] = mark
        record["measurements"] = measurements
        if not any_valid_pollutant:
            empty_rows += 1
            record["no_valid_concentration"] = True

        ranks = {}
        for field, alias in _RANK_ALIASES.items():
            if alias in src:
                value, mark, _ = parse_value(src[alias])
                ranks[field] = value if value and value > 0 and value.is_integer() and not mark else None
        if ranks:
            record["ranks"] = ranks
        levels = {}
        for field, alias in _LEVEL_ALIASES.items():
            if alias in src:
                levels[field] = parse_value(src[alias])[0]
        if levels:
            record["pollutant_levels"] = levels
        per = {}
        for field, alias in _PER_ALIASES.items():
            if alias in src:
                per[field] = clean_text(src[alias])
        if per:
            record["pollutant_per"] = per
        for raw_key, target in (("longitude", "longitude"), ("latitude", "latitude")):
            if raw_key in src:
                number, _, status = parse_value(src[raw_key])
                if status == "valid":
                    record[target] = number
        records.append(record)

    quality = {
        "source": source,
        "row_count": len(rows),
        "by_field": counts,
        "no_valid_concentration": empty_rows,
        "duplicate_rows": duplicates_count,
    }
    if page is not None:
        quality["coverage_scope"] = "page"
        quality["page"] = {"skip_count": page[0], "returned": len(rows), "api_total_count": page[1]}
    if expected_codes and page is None:
        missing = sorted(set(map(str, expected_codes)) - codes)
        if missing:
            quality["missing_codes"] = missing
            notes.append("未返回编码 " + "、".join(missing[:10]))
    if duplicates_count:
        notes.append(f"{duplicates_count}条重复键，汇总前需核对")
    if empty_rows:
        notes.append(f"{empty_rows}条无有效浓度，原因未确认")
    for field in fields:
        stats = counts[field]
        if stats["invalid"] or stats["missing"] or stats["absent"]:
            notes.append(
                f"{field} 缺测{stats['missing']}、解析异常{stats['invalid']}、未返回{stats['absent']}"
            )
    return records, quality, ("；" + "；".join(notes) if notes else "")


def _period_index(text, unit):
    stamp = datetime.fromisoformat(text)
    if stamp.tzinfo is not None:
        raise ValueError("时间含未确认的时区，不按平台本地时间直接使用")
    if unit in ("hour", "hourly"):
        if len(text) < 13 or stamp.minute or stamp.second or stamp.microsecond:
            raise ValueError("发布小时缺少整点时间")
        return stamp.toordinal() * 24 + stamp.hour
    if unit in ("day", "daily"):
        return stamp.toordinal()
    if unit in ("month", "monthly"):
        return stamp.year * 12 + stamp.month
    if unit == "quarterly":
        return stamp.year * 4 + (stamp.month - 1) // 3
    if unit in ("year", "yearly"):
        return stamp.year
    raise ValueError("未知发布周期")


def coverage_state(expected, actual, filtered=False):
    """区分筛选、无独立名单、已确认缺员和名单齐全。重复与越界另查。"""
    if filtered:
        return "subset", []
    expected, actual = set(expected or ()), set(actual or ())
    if not expected:
        return "unknown", []
    missing = sorted(expected - actual)
    return ("incomplete", missing) if missing else ("complete", [])


def audit_publication(records, quality, unit, period, *, codes=None, page=None,
                      rank_column=None, filtered=False, prior_issue=False):
    """按对象及业务周期核对覆盖，不依赖响应自身的总数推断参评名单。"""
    issues = []
    expected = set(codes or ())
    actual = {row["city_code"] for row in records}
    if expected and actual - expected:
        raise ValueError("平台返回请求范围外城市，拒绝使用该批数据")
    state, missing_codes = coverage_state(expected, actual, filtered)
    quality["roster_check"] = state
    notices = []
    if state == "subset":
        issues.append("仅为关键词筛选结果，不能代表完整排名")
    elif state == "unknown":
        notices.append("按平台返回范围展示，未独立核对区域名单，不能据此确认全域覆盖")
    elif missing_codes and not page:
        quality["missing_codes"] = missing_codes
        issues.append(f"城市覆盖 {len(actual)}/{len(expected)}")
    if page:
        skip, total = page
        issues.append(f"仅获取分页记录，偏移 {skip}，本页 {len(records)}/{total}，不能据此汇总")
        quality["next_skip_count"] = skip + len(records) if skip + len(records) < total else None

    if unit == "any_range":
        start, end = period["start_time"], period["end_time"]
        first = last = 0
    else:
        point = period.get("time_point")
        first = _period_index(point or period["start_time"], unit)
        last = _period_index(point or period["end_time"], unit)
    seen = set()
    for row in records:
        if unit == "any_range":
            interval = row.get("time_fmt", "").replace(" ", "").replace("～", "~").replace("至", "~")
            if interval and interval != f"{start}~{end}":
                raise ValueError("返回区间与请求区间不一致")
            if not interval:
                # DataCenter 返回 AirQualityLongTerm，只有 CityRank 子类定义 TimeFmt。
                if quality.get("source") == "data_center_publish":
                    quality["period_evidence"] = "request"
                else:
                    issues.append("未返回完整起止日期，无法核实区间")
            if row.get("timestamp") and not (
                _period_index(start, "day") <= _period_index(row["timestamp"], "day") <= _period_index(end, "day")
            ):
                raise ValueError("时间超出请求区间")
            slot = 0
        else:
            if not row.get("timestamp"):
                raise ValueError("发布数据缺少时间，无法确认周期")
            slot = _period_index(row["timestamp"], unit)
            if not first <= slot <= last:
                raise ValueError("发布数据时间超出请求周期")
        seen.add((row["city_code"], slot))
    if len(records) != len(seen):
        issues.append("同一城市在同一周期重复返回")
    count = len(expected) * (last - first + 1) if expected and not filtered else None
    quality["coverage"] = {"expected_slots": count, "observed_slots": len(seen),
                           "duplicate_slots": len(records) - len(seen)}
    if count and not page and len(seen) < count:
        issues.append(f"城市与周期覆盖不足 {len(seen)}/{count}")
    if rank_column:
        metric = rank_column.removesuffix("R")
        metric = "PM2_5" if metric == "PM25" else metric
        # CityRank 的区间实现对空 AQCI 也可能计算出 1，不能据此认定第一。
        missing = sum(row.get("ranks", {}).get(metric) is None
                      or row.get("measurements", {}).get(metric) is None for row in records)
        quality["invalid_rank_count"] = missing
        if missing:
            issues.append(f"{metric} 参评值缺失或名次无效，共 {missing} 条")
    else:
        # 附带的等级、单个污染物缺测不等于漏取整批数据。
        if any(not any(value is not None for value in row["measurements"].values()) for row in records):
            issues.append("存在整行无可用发布值")
        if any(stats["invalid"] for stats in quality.get("by_field", {}).values()):
            issues.append("存在无法解析的发布值")
    complete = not issues and not prior_issue
    quality["query_partial"] = not complete
    quality["data_is_complete_for_requested_scope"] = complete if expected or not complete else None
    if not complete:
        for row in records:
            row.pop("ranks", None)
        if rank_column:
            issues.append("名次未通过完整性核验，已隐藏，禁止按列表顺序推算")
    return "".join("；" + reason for reason in dict.fromkeys(issues + notices))

"""广东观测接口的原始字段与 UDF 之间的边界。"""
from datetime import datetime, timedelta

from .time_grid import check_grid

from .numeric_value import parse_value

POLLUTANTS = ("PM2_5", "PM10", "NO2", "SO2", "CO", "O3", "O3_8h")
WEATHER = {"windspeed", "winddirect", "winddirection", "rainfall", "temperature",
           "humidity", "pressure", "airpressure", "relativehumidity", "precipitation",
           "visibility", "wind_speed_10m", "wind_direction_10m", "temperature_2m",
           "relative_humidity_2m", "surface_pressure", "wind_gusts_10m", "cloud_cover"}


def require_rows(value):
    if not isinstance(value, list) or any(not isinstance(r, dict) or not r for r in value):
        raise ValueError("平台响应缺少有效记录列表，无法确认查询结果")
    return value


def select_hour_type(start, end, requested, response_format):
    """只在未指定口径时自动选择，无法判定时不向平台发请求。"""
    if response_format == "structured":
        check_grid([], [], start, end, True)
    else:
        first_stamp, last_stamp = datetime.fromisoformat(start), datetime.fromisoformat(end)
        if first_stamp > last_stamp:
            raise ValueError("开始时间晚于结束时间")
    if requested is not None:
        return requested
    boundary = datetime.now().date() - timedelta(days=3)
    first, last = (datetime.fromisoformat(t).date() for t in (start, end))
    if first < boundary <= last and response_format == "structured":
        raise ValueError("跨原始与审核时间边界，请指定 data_type 或拆分时段")
    return 0 if last >= boundary else 1


def normalize(rows, standardizer, kind, *, weather=True, expected=(), gaps=(),
              window=None, hourly=False, response_format="display", data_type=None,
              ns_type=None, segments=(), page=None):
    structured = response_format == "structured"
    pairs = []
    returned_types = set()
    expected_codes = {str(code) for code in expected}
    if structured:
        # 在标准化和持久化前拒绝超范围记录，避免污染后续分析。
        for row in rows:
            source = {k.lower(): v for k, v in row.items()}
            code = str(source.get("code") or "").strip()
            if not code or code not in expected_codes:
                raise ValueError("结构化结果缺少编码或超出请求对象范围")
            moment = source.get("timepoint")
            actual = source.get("datatype")
            if type(actual) is not int or actual not in (0, 1, 2, 3):
                raise ValueError("结构化结果缺少有效 DataType，无法核对数据来源")
            intended = data_type
            if intended is None and isinstance(moment, str):
                intended = next((seg["data_type"] for seg in segments
                                 if seg["start"] <= moment[:10] <= seg["end"]), None)
            if segments and isinstance(moment, str) and not any(
                seg["start"] <= moment[:10] <= seg["end"] for seg in segments
            ):
                raise ValueError("结构化结果时刻不在成功请求的分段中")
            if actual != intended:
                raise ValueError("结构化结果 DataType 与请求口径不一致或时段无法核对")
            returned_types.add(actual)
            pairs.append((code, moment))
        coverage = check_grid(list(expected_codes), pairs, *window, hourly)
        if coverage["invalid_count"] or coverage["unexpected_count"]:
            raise ValueError("结构化结果时刻无效或超出查询范围")
    records = standardizer.standardize(rows)
    if len(records) != len(rows):
        # 通用批量标准化会跳过空字典。逐条重建，禁止把后续行的身份错配给缺测行。
        records = [standardizer.standardize(row) for row in rows]
        if any(not isinstance(record, dict) for record in records):
            raise ValueError("标准化输出结构异常")
    counts = {}
    codes = set()
    empty = duplicates = 0
    keys = set()
    missing_identity = 0
    for raw, record in zip(rows, records):
        src = {k.lower(): v for k, v in raw.items()}
        code = src.get("code", src.get(kind + "code"))
        if code is not None and str(code).strip():
            code = str(code).strip()
            codes.add(code)
            record[kind + "_code"] = code
            record["Code"] = code
            if src.get("timepoint"):
                key = (code, src["timepoint"], src.get("datatype"))
                duplicates += key in keys
                keys.add(key)

        elif expected:
            missing_identity += 1
        if not structured and window:
            pairs.append((str(code), src.get("timepoint")))
        name = src.get("name") or src.get(kind + "name") or record.get("name")
        if name:
            record["name"] = name
            record["station_name" if kind == "station" else kind] = name
        for key in ("DistrictCode", "UniqueCode"):
            if src.get(key.lower()) is not None:
                record[key] = str(src[key.lower()])
        if "datatype" in src:
            record["data_type"] = src["datatype"]
        m = record.setdefault("measurements", {})
        for bucket in (record, m, record.get("components", {})):
            for key in list(bucket):
                if (not weather and key.lower() in WEATHER) or key.lower() == "no2":
                    bucket.pop(key)
        if structured:
            for field in POLLUTANTS:
                token = field.lower() + "_iaqi"
                if token in src:
                    m[field + "_IAQI"] = parse_value(src[token])[0]
        if structured and weather:
            weather_keys = {"windspeed": "wind_speed", "winddirect": "wind_direction",
                            "pressure": "pressure", "temperature": "temperature",
                            "humidity": "humidity", "rainfall": "rainfall"}
            for field in list(record):
                if field.lower() in weather_keys:
                    record.pop(field)
            for field, target in weather_keys.items():
                if field in src:
                    m[target] = parse_value(src[field])[0]
        seen = valid = 0
        for field in POLLUTANTS + ("AQI",):
            token = field.lower()
            if token == "pm2_5" and token not in src:
                token = "pm2.5" if "pm2.5" in src else "pm25"
            if token not in src:
                continue
            if structured and isinstance(src[token], str):
                raise ValueError("结构化浓度或 AQI 返回字符串，需核对接口契约")
            value, mark, status = parse_value(src[token])
            m[field] = value
            if mark or src.get(token + "_mark"):
                record.setdefault("quality_marks", {})[field] = mark or src[token + "_mark"]
            if field != "AQI":
                seen += 1
                valid += status == "valid"
                stats = counts.setdefault(field, dict(valid=0, invalid=0, missing=0))
                stats[status] += 1
        if structured and not seen:
            raise ValueError("结构化观测记录未返回任何浓度字段")
        if not seen and not ({"aqi", "timepoint", "code", kind + "code"} & src.keys()):
            raise ValueError("无法识别平台观测字段")
        if not valid:
            empty += 1
            record["no_valid_concentration"] = True
    quality = dict(by_field=counts, no_valid_concentration=empty, duplicate_rows=duplicates)
    notes = []
    if missing_identity:
        quality["missing_identity"] = missing_identity
        notes.append(f"{missing_identity}条缺少对象编码，无法确认覆盖范围")
    quality.update(response_format=response_format, requested_ns_type=ns_type,
                   requested_data_type=data_type, completed_segments=list(segments))
    if structured:
        quality["returned_data_types"] = sorted(returned_types)
        for field in POLLUTANTS:
            if field != "O3_8h" or not hourly:
                counts.setdefault(field, dict(valid=0, invalid=0, missing=0))
    full_scope = page is None or (page[0] == 0 and page[1] == len(rows))
    if not full_scope:
        quality["coverage_scope"] = "page"
        if structured:
            notes.append(f"仅核对当前页 {len(rows)}/{page[1]} 条，未核对全量覆盖")
    elif window and expected_codes and (structured or (kind == "city" and not hourly)):
        if not structured:
            coverage = check_grid(list(expected_codes), pairs, *window, hourly)
        quality["coverage"] = coverage
        missing = coverage["missing_by_code"]
        if not hourly:
            quality["missing_days_by_code"] = missing
        if missing:
            unit = {"station": "站点", "city": "城市", "district": "区县"}[kind]
            unit += "小时" if hourly else "日"
            notes.append(f"有{sum(missing.values())}个{unit}未返回或无法核对")
        if coverage["invalid_count"] or coverage["unexpected_count"]:
            notes.append("存在无法核对的时刻或请求范围外的记录")
        duplicates = max(duplicates, coverage["duplicate_count"])
        quality["duplicate_rows"] = duplicates
    if gaps:
        quality["failed_segments"] = gaps
        ranges = "、".join(f"{g['start']}至{g['end']}" for g in gaps[:3])
        notes.append(f"{ranges}等{len(gaps)}个时段查询失败，不能作为完整周期")
    if full_scope and codes and expected:
        missing = sorted(set(map(str, expected)) - codes)
        if missing:
            quality["missing_codes"] = missing
            notes.append("未返回编码 " + "、".join(missing[:10]))
    if duplicates:
        notes.append(f"{duplicates}条重复键，汇总前需核对")
    # 缺测与请求范围分开。平台可以返回有意义的部分指标及合法缺测标记。
    grid = quality.get("coverage", {})
    quality["query_partial"] = bool(
        missing_identity or not full_scope or duplicates or gaps or quality.get("missing_codes")
        or grid.get("missing_by_code") or grid.get("invalid_count") or grid.get("unexpected_count")
        or empty == len(rows) or any(stats["invalid"] for stats in counts.values())
    )
    if empty:
        notes.append(f"{empty}条无有效浓度，原因未确认")
    for field, stats in counts.items():
        absent = len(rows) - sum(stats.values())
        stats["absent"] = absent
        if stats["invalid"] or stats["missing"] or absent:
            notes.append(f"{field} 缺测{stats['missing']}、解析异常{stats['invalid']}、未返回{absent}")
    return records, quality, ("；" + "；".join(notes) if notes else "")

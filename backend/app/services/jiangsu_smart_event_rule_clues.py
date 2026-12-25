"""江苏智能事件派生线索：质控不合格与监测数据负值/无效值。

两类线索不在平台 CallRecord 告警接口里，由本模块从本地数据源构造成与平台告警
同形的候选事件（``normalize_alarm_event`` 归一），再由
``JiangsuSmartEventService.sync_rule_clue_events`` 并入同站同日事件桶：

- 质控不合格：只触发测量类不合格中的重度/重复子集——相对误差超控制限、
  检查不通过，或同站同日 ≥2 项不合格；配气失败、校准仪离线、任务失败/超时、
  用户/远程终止、未执行等执行类结果不触发。
- 负值/无效值：小时值 <0 直接触发；0 值要求同站同参数同日 ≥2 个小时才触发；
  带 PS/PZ 等质控校准标识的时段排除，避免把校准动作当成数据异常。
"""
from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from datetime import date, datetime
from typing import Any, Iterable

import structlog

logger = structlog.get_logger(__name__)

QC_RULE_LABEL = "质控不合格"
VALUE_RULE_LABEL = "负值或无效值"
QC_FAILURE_CALL_TYPE = "QcFailure"
VALUE_FAILURE_CALL_TYPE = "InvalidValue"
QC_FAILED_PREFIX = "不合格"
QC_HEAVY_MARKERS = ("控制限", "检查不通过")
QC_MIN_SAME_DAY = 2
ZERO_MIN_SAME_DAY_HOURS = 2
# 零值只在“该参数本来有明显浓度”时才算异常；否则夜间 O3、洁净站点 SO2/NO2 的
# 低值取整为 0 会产生大量假告警。O3 夜间自然低值不按零值异常处理。
ZERO_BASELINE_MIN = {"PM10": 20.0, "PM2.5": 10.0, "SO2": 10.0, "NO2": 20.0, "CO": 0.5, "O3": 50.0}
O3_ZERO_DAYTIME_HOURS = range(9, 17)

# 平台小时数据字段 → 规范污染物名。
POLLUTANT_FIELDS: tuple[tuple[str, str], ...] = (
    ("sO2", "SO2"),
    ("nO2", "NO2"),
    ("pM10", "PM10"),
    ("co", "CO"),
    ("o3", "O3"),
    ("pM2_5", "PM2.5"),
)
# 与 app.fetchers.jiangsu_station_fault_event.JIANGSU_PREFECTURE_CITIES 一致；
# 独立一份避免把故障诊断 fetcher 的依赖带进本模块。
JIANGSU_CITIES = (
    "南京市", "无锡市", "徐州市", "常州市", "苏州市", "南通市", "连云港市",
    "淮安市", "盐城市", "扬州市", "镇江市", "泰州市", "宿迁市",
)
_FETCH_CONCURRENCY = 3
_NUMBER_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)")


def naive_local(value: datetime) -> datetime:
    """统一为本地裸时间（与智能事件库 naive timestamp 口径一致）。"""
    if value.tzinfo is not None:
        return value.astimezone().replace(tzinfo=None)
    return value


def parse_local_time(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return naive_local(value)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        return naive_local(datetime.fromisoformat(text))
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S"):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
    return None


def _number(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in {"—", "-", "--"}:
        return None
    match = _NUMBER_RE.match(text)
    if not match:
        return None
    try:
        number = float(match.group(1))
    except ValueError:
        return None
    # 平台缺测哨兵为 -99（含 -99.000 等写法）；真实负值远不会到 -99。
    if number == -99:
        return None
    return number


def _format_number(value: float) -> str:
    return f"{value:g}"


def _value_record(
    *,
    record_id: str,
    station_code: str,
    station_name: str | None,
    city_name: str | None,
    district_name: str | None,
    occurred: datetime,
    content: str,
    rule_label: str,
    call_type: str,
    object_name: str,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": record_id,
        "stacode": station_code,
        "positionName": station_name or station_code,
        "content": content,
        "alarmtime": occurred.strftime("%Y-%m-%d %H:%M:%S"),
        "alarmlevel": "一般",
        "ddRuleType": rule_label,
        "callType": call_type,
        "deviceName": object_name,
        "ddalarmstate": "1",
        "ddalarmstateName": "未处理",
    }
    if city_name:
        record["cityName"] = city_name
    if district_name:
        record["districtName"] = district_name
    return record


def _normalized_candidate(record: dict[str, Any]) -> dict[str, Any]:
    from app.services.jiangsu_smart_event import normalize_alarm_event

    candidate = normalize_alarm_event(record)
    candidate["station_type"] = "省控"
    return candidate


def build_qc_candidates(
    records: Iterable[dict[str, Any]],
    *,
    since: datetime,
    now: datetime,
) -> list[dict[str, Any]]:
    """把质控不合格记录归一为待合并事件候选。

    ``records`` 为 ``fetch_qc_failures`` 返回的字典列表，时间可为 datetime 或字符串。
    同站同日分组：相对误差超控制限/检查不通过，或同站同日 ≥2 项不合格，才把该日
    ``since <= occurrence <= now`` 的不合格记录都作为候选（同一事件桶内合并）。
    """
    since = naive_local(since)
    now = naive_local(now)
    failures: list[tuple[dict[str, Any], datetime]] = []
    for row in records:
        result = str(row.get("qc_result") or "").strip()
        if not result.startswith(QC_FAILED_PREFIX):
            continue
        occurred = parse_local_time(row.get("occurrence"))
        if occurred is None:
            continue
        failures.append((row, occurred))

    groups: dict[tuple[str, date], list[tuple[dict[str, Any], datetime]]] = defaultdict(list)
    for row, occurred in failures:
        station = str(row.get("station_code") or "").strip()
        if not station:
            continue
        groups[(station, occurred.date())].append((row, occurred))

    candidates: list[dict[str, Any]] = []
    for (station, _day), items in groups.items():
        heavy = any(
            any(marker in str(row.get("qc_result") or "") for marker in QC_HEAVY_MARKERS)
            for row, _ in items
        )
        if not heavy and len(items) < QC_MIN_SAME_DAY:
            continue
        for row, occurred in items:
            if occurred < since or occurred > now:
                continue
            poll = str(row.get("poll") or "").strip()
            qc_type = str(row.get("qc_type") or "").strip()
            qc_result = str(row.get("qc_result") or "").strip()
            values = []
            for label, key in (("示值", "tvalue"), ("测定", "rvalue"), ("相对误差", "relativeerror")):
                value = row.get(key)
                if value not in (None, ""):
                    suffix = "%" if key == "relativeerror" else ""
                    values.append(f"{label}{value}{suffix}")
            content = f"{occurred:%Y-%m-%d %H:%M} {poll} {qc_type} {qc_result}"
            if values:
                content += "（" + "，".join(values) + "）"
            rid = str(row.get("rid") or row.get("id") or f"{station}-{occurred.isoformat()}")
            safe_rid = re.sub(r"[^0-9A-Za-z_.-]+", "_", rid) or "unknown"
            record = _value_record(
                record_id=f"qc-{safe_rid}",
                station_code=station,
                station_name=row.get("station_name"),
                city_name=row.get("city_name"),
                district_name=row.get("district_name"),
                occurred=occurred,
                content=content[:500],
                rule_label=QC_RULE_LABEL,
                call_type=QC_FAILURE_CALL_TYPE,
                object_name=f"{poll} {qc_type}".strip(),
            )
            record.update({
                "rid": rid,
                "pollutant": poll,
                "qcType": qc_type,
                "qcResult": qc_result,
                "tValue": None if row.get("tvalue") is None else str(row.get("tvalue")),
                "rValue": None if row.get("rvalue") is None else str(row.get("rvalue")),
                "relativeError": None if row.get("relativeerror") is None else str(row.get("relativeerror")),
            })
            candidates.append(_normalized_candidate(record))
    candidates.sort(key=lambda item: str(item.get("event_start_time") or ""))
    return candidates


def _zero_is_abnormal(
    station: str, pollutant: str, hour: datetime, baseline_max: dict[tuple[str, str], float]
) -> bool:
    """零值异常判定：O3 仅昼间，且同站同参数本次窗口非零最大值达到合理基线。"""
    if pollutant == "O3" and hour.hour not in O3_ZERO_DAYTIME_HOURS:
        return False
    return baseline_max.get((station, pollutant), 0.0) >= ZERO_BASELINE_MIN.get(pollutant, 0.0)


def _silent_mark_codes_by_factor(row: dict[str, Any]) -> dict[str, set[str]]:
    from app.services.jiangsu_smart_event_marks import SILENT, factor, row_marks, tokens

    marks: dict[str, set[str]] = defaultdict(set)
    for name, value in row_marks(row):
        key = factor(name)
        for _raw, code in tokens(value):
            if code in SILENT:
                marks[key].add(code)
    return marks


def build_value_candidates(
    rows: Iterable[dict[str, Any]],
    *,
    allowed_stations: set[str] | None,
    since: datetime,
    now: datetime,
) -> list[dict[str, Any]]:
    """从省控小时数据中提取负值/无效值候选。

    - 负值：小时值 <0 直接触发（-99 为缺测哨兵，已剔除）；
    - 零值：同站同参数同自然日 ≥2 个小时为 0 才触发；
    - 排除带 PS/PZ/CZ/CS/M 等质控校准标识的时段（按参数各自判断）；
    - 仅产出 ``since <= hour <= now`` 的候选，首次启用不回填历史。
    """
    from app.services.jiangsu_smart_event_marks import factor

    since = naive_local(since)
    now = naive_local(now)
    allowed = {str(code).strip() for code in (allowed_stations or set()) if str(code).strip()}
    # (station, hour) 唯一化，避免城市接口重复返回。
    by_key: dict[tuple[str, datetime], dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        station = str(row.get("code") or row.get("stationCode") or row.get("station_code") or "").strip()
        if not station or (allowed and station not in allowed):
            continue
        hour = parse_local_time(row.get("timePoint") or row.get("time_point"))
        if hour is None:
            continue
        by_key[(station, hour)] = row

    negative_items: list[tuple[dict[str, Any], datetime, str, float]] = []
    zero_groups: dict[tuple[str, str, date], list[tuple[dict[str, Any], datetime, float]]] = defaultdict(list)
    baseline_max: dict[tuple[str, str], float] = {}
    for (station, hour), row in by_key.items():
        if hour > now:
            continue
        silent_marks = _silent_mark_codes_by_factor(row)
        for field, pollutant in POLLUTANT_FIELDS:
            if silent_marks.get(factor(pollutant)):
                continue
            value = _number(row.get(field))
            if value is None:
                continue
            baseline_max[(station, pollutant)] = max(baseline_max.get((station, pollutant), value), value)
            if value < 0:
                negative_items.append((row, hour, pollutant, value))
            elif value == 0:
                zero_groups[(station, pollutant, hour.date())].append((row, hour, value))

    candidates: list[tuple[datetime, dict[str, Any]]] = []
    for row, hour, pollutant, value in negative_items:
        if hour < since:
            continue
        station = str(row.get("code") or row.get("stationCode") or row.get("station_code") or "").strip()
        content = f"{hour:%Y-%m-%d %H}时 {pollutant} 小时值 {_format_number(value)}，出现负值"
        record = _value_record(
            record_id=f"neg-{station}-{factor(pollutant)}-{hour:%Y%m%d%H}",
            station_code=station,
            station_name=row.get("name") or row.get("stationName"),
            city_name=row.get("cityName") or row.get("city_name"),
            district_name=row.get("districtName") or row.get("district_name"),
            occurred=hour,
            content=content,
            rule_label=VALUE_RULE_LABEL,
            call_type=VALUE_FAILURE_CALL_TYPE,
            object_name=pollutant,
        )
        record.update({"pollutant": pollutant, "value": value, "hour": hour.strftime("%Y-%m-%d %H:%M:%S")})
        candidates.append((hour, _normalized_candidate(record)))

    for (station, pollutant, _day), items in zero_groups.items():
        # 同一小时多条记录按小时去重后计数；只在基线浓度非零、且非健康自然低值时触发。
        zero_hours = sorted({
            hour for _row, hour, _value in items
            if _zero_is_abnormal(station, pollutant, hour, baseline_max)
        })
        if len(zero_hours) < ZERO_MIN_SAME_DAY_HOURS:
            continue
        first_row = items[0][0]
        for hour in zero_hours:
            if hour < since or hour > now:
                continue
            content = (
                f"{hour:%Y-%m-%d %H}时 {pollutant} 小时值 0，"
                f"同日同参数已出现 {len(zero_hours)} 个零值小时"
            )
            record = _value_record(
                record_id=f"zero-{station}-{factor(pollutant)}-{hour:%Y%m%d%H}",
                station_code=station,
                station_name=first_row.get("name") or first_row.get("stationName"),
                city_name=first_row.get("cityName") or first_row.get("city_name"),
                district_name=first_row.get("districtName") or first_row.get("district_name"),
                occurred=hour,
                content=content,
                rule_label=VALUE_RULE_LABEL,
                call_type=VALUE_FAILURE_CALL_TYPE,
                object_name=pollutant,
            )
            record.update({"pollutant": pollutant, "value": 0.0, "hour": hour.strftime("%Y-%m-%d %H:%M:%S")})
            candidates.append((hour, _normalized_candidate(record)))

    candidates.sort(key=lambda item: (item[0], str(item[1].get("event_id") or "")))
    return [candidate for _hour, candidate in candidates]


async def fetch_provincial_station_codes() -> set[str]:
    """启用中的省控站编码（101 个，不含超站 7099A）。"""
    from sqlalchemy import text
    from app.db.sync_bridge import bridge_session, run_db_async

    async def query() -> set[str]:
        async with bridge_session() as session:
            rows = (await session.execute(text(
                "SELECT station_code FROM jiangsu_mart.dim_station "
                "WHERE is_active_provincial IS TRUE AND status IS TRUE"
            ))).scalars().all()
        return {str(code).strip() for code in rows if str(code).strip()}

    return await run_db_async(query())


async def fetch_qc_failures(start: datetime, end: datetime) -> list[dict[str, Any]]:
    """读取本地质控历史表中的不合格记录（省控口径）。"""
    from sqlalchemy import text
    from app.db.sync_bridge import bridge_session, run_db_async

    start = naive_local(start)
    end = naive_local(end)
    years = list(range(start.year, end.year + 1))
    sql = (
        "SELECT q.stationcode AS station_code, q.stationname AS station_name, q.poll, "
        "       q.qctype AS qc_type, q.qcresult AS qc_result, q.tvalue, q.rvalue, "
        "       q.relativeerror, coalesce(q.rstart, q.sstart) AS occurrence, q.rid, "
        "       ds.city_name "
        "FROM jiangsu_ods.qc_his_result_{year} q "
        "JOIN jiangsu_mart.dim_station ds ON ds.station_code = q.stationcode "
        "                              AND ds.is_active_provincial IS TRUE "
        "WHERE coalesce(q.rstart, q.sstart) >= :start "
        "  AND coalesce(q.rstart, q.sstart) < :end "
        "  AND q.qcresult LIKE '不合格%' "
        "ORDER BY occurrence, q.id"
    )

    async def query() -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for year in years:
            try:
                async with bridge_session() as session:
                    rows = (await session.execute(
                        text(sql.format(year=year)), {"start": start, "end": end}
                    )).mappings().all()
            except Exception as exc:  # 新年度分表尚未创建时跳过，其余年份照常
                logger.warning("smart_event_qc_table_unavailable", year=year, error=str(exc))
                if year == years[0] and len(years) == 1:
                    raise
                continue
            results.extend(dict(row) for row in rows)
        return results

    return await run_db_async(query())


async def fetch_hourly_records(station_tool: Any, start: datetime, end: datetime) -> list[dict[str, Any]]:
    """按地市批取省控站原始小时数据并去重。"""
    start = naive_local(start)
    end = naive_local(end)
    start_text = start.strftime("%Y-%m-%d %H:%M:%S")
    end_text = end.strftime("%Y-%m-%d %H:%M:%S")
    semaphore = asyncio.Semaphore(_FETCH_CONCURRENCY)

    async def fetch_city(city: str) -> list[dict[str, Any]]:
        async with semaphore:
            records, _payload = await station_tool.fetch_raw_records(
                data_kind="station_hour",
                city_names=[city],
                start_time=start_text,
                end_time=end_text,
                data_type=0,
                station_type="省控",
            )
            return [row for row in records if isinstance(row, dict)]

    results = await asyncio.gather(*(fetch_city(city) for city in JIANGSU_CITIES), return_exceptions=True)
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    errors: list[str] = []
    for city, result in zip(JIANGSU_CITIES, results):
        if isinstance(result, Exception):
            errors.append(f"{city}: {result}")
            continue
        for row in result:
            code = str(row.get("code") or row.get("stationCode") or "").strip()
            timestamp = str(row.get("timePoint") or row.get("time_point") or "")
            if code and timestamp:
                rows[(code, timestamp)] = row
    if errors and not rows:
        raise RuntimeError("小时数据查询失败：" + "；".join(errors[:3]))
    if errors:
        logger.warning("smart_event_hourly_partial_failure", errors=errors[:5], record_count=len(rows))
    return list(rows.values())

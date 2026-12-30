"""Collect read-only evidence packages for Jiangsu smart events.

The event generator only normalizes alarm clues.  This fetcher turns each
event into a bounded, auditable evidence package for a later Agent judgment.
Video-security alarms are read from the ops source table ``VDO_Alarm`` (read
only) and snapshot images are cached on demand; failures stay explicit gaps.

抓取窗口约定（窗口定义见 ``_windows``）：
- ``day``：事件自然日（当天）。小时监测数据、门禁、安防告警、气象、区域对比、
  数采报警、合规工单、质控记录使用该窗口。
- ``hour``：事件起止时间所在小时构成的完整整点区间（合并事件桶即首末线索所在
  小时之间的全部整点周期）。仪器状态、动环历史使用该窗口；
  动环历史仅在站房设备告警日志出现动环（动力环境）类告警时才抓取。
"""

from __future__ import annotations

import asyncio
import json
import re
import unicodedata
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any

from app.fetchers.weather.jiangsu_review_weather import fetch_city_weather
from app.tools.jiangsu.fault_diagnosis import (
    JiangsuFaultWorkOrdersTool,
    JiangsuQcTaskHistoryTool,
    JiangsuStationAlarmLogsTool,
    JiangsuStationEnvironmentHistoryDbTool,
)
from app.tools.jiangsu.legacy_evidence import JiangsuLegacyEvidenceAdapter, filter_diagnostic_alarm_rows
from app.tools.jiangsu.review_station_selection import select_district_stations, select_nearby_city_stations
from app.tools.jiangsu.security_alarm_source import (
    JiangsuSecurityAlarmSource,
    MAX_ALARM_RECORDS as VIDEO_MAX_RECORDS,
    MAX_PREFETCH_IMAGES as VIDEO_MAX_PREFETCH_IMAGES,
    SecurityAlarmSourceUnavailable,
)
from app.tools.jiangsu.station_data import JiangsuStationDataTool
from app.tools.jiangsu.station_type import station_type_from_row
from app.utils.path_config import format_agent_path

EVIDENCE_SCHEMA = "jiangsu_smart_event_evidence/v1"
MAX_INLINE_RECORDS = 500
VIDEO_IMAGE_CONCURRENCY = 4

# 原平台 StationIntegrateAppService.GetAlarmTypeCount 的告警分类：
# 动力环境（动环）= SubCatalog ∈ (1100, 1300)，排除水浸 1205、火警 1207、
# 采样总管温湿度 1218/1219；仪器状态 = (700, 800)。
POWER_ENVIRONMENT_ALARM_EXCLUDED_CODES = {1205, 1207, 1218, 1219}

# 质控记录无严重级别字段（原平台 NewQCHisResult 仅有 QCResult 文本），
# 平台侧质控告警即「质控不合格报警」，因此按文本关键词识别严重记录。
QC_SEVERE_KEYWORDS = ("不合格", "超差", "异常", "失败", "报警", "严重")

# 六项污染物规范名 → 上游字段名别名（按出现顺序取第一个存在的字段）。
POLLUTANT_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("PM10", ("pM10", "PM10", "pm10")),
    ("PM2.5", ("PM2.5", "pM2_5", "PM2_5", "pm2_5", "PM25", "pm25")),
    ("SO2", ("sO2", "SO2", "so2")),
    ("NO2", ("nO2", "NO2", "no2")),
    ("CO", ("co", "CO", "Co")),
    ("O3", ("o3", "O3")),
)

# 线索文本 → 规范污染物名。NO2 必须先于 NO 匹配，避免子串误命中。
_POLLUTANT_TEXT_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("PM10", ("PM10", "可吸入颗粒物")),
    ("PM2.5", ("PM2.5", "PM2_5", "PM25", "细颗粒物")),
    ("SO2", ("SO2", "二氧化硫")),
    ("NO2", ("NO2", "二氧化氮")),
    ("NO", ("NO", "一氧化氮")),
    ("CO", ("CO", "一氧化碳")),
    ("O3", ("O3", "臭氧")),
)
_INSTRUMENT_POLLUTANT_CODE_ALIASES: dict[str, tuple[str, ...]] = {
    "PM2.5": ("PM2_5", "PM2.5"),
}


_CHINA_TZ = timezone(timedelta(hours=8))


def _parse_time(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None

    def normalized(parsed: datetime) -> datetime:
        # 无时区值按江苏本地时间理解；不要对 1900 哨兵等远古日期调用 astimezone()，
        # Windows 的本地时区换算会对 1970 年前的时间抛 OSError [Errno 22]。
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=_CHINA_TZ)
        return parsed.astimezone(_CHINA_TZ)

    for candidate in (text, text.replace("Z", "+00:00")):
        try:
            return normalized(datetime.fromisoformat(candidate))
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%m/%d/%Y %I:%M:%S %p"):
        try:
            return normalized(datetime.strptime(text, fmt))
        except ValueError:
            pass
    return None


def _format_time(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _numeric(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    if number <= -900:  # 上游无效值哨兵。
        return None
    return number


def _record_time(record: dict[str, Any]) -> datetime | None:
    for key in ("timePoint", "TimePoint", "time", "Time"):
        if record.get(key) not in (None, ""):
            return _parse_time(record.get(key))
    return None


def _in_event_window(records: list[dict[str, Any]], window: dict[str, Any]) -> list[dict[str, Any]]:
    start = _parse_time(window.get("start"))
    end = _parse_time(window.get("end"))
    if start is None or end is None:
        return records
    kept: list[dict[str, Any]] = []
    for record in records:
        moment = _record_time(record)
        if moment is not None and start <= moment <= end:
            kept.append(record)
    return kept


def _pollutant_means(records: list[dict[str, Any]]) -> dict[str, float]:
    """按 V3.0 六参顺序计算每项污染物的事件窗口均值。"""
    sums: dict[str, float] = {}
    counts: dict[str, int] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        for canonical, aliases in POLLUTANT_FIELDS:
            for alias in aliases:
                if alias not in record:
                    continue
                value = _numeric(record.get(alias))
                if value is not None:
                    sums[canonical] = sums.get(canonical, 0.0) + value
                    counts[canonical] = counts.get(canonical, 0) + 1
                break
    return {
        canonical: round(sums[canonical] / counts[canonical], 3)
        for canonical, _ in POLLUTANT_FIELDS
        if canonical in counts
    }


def _hourly_pollutant_series(records: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Build timestamp-aligned pollutant means for trend comparison."""
    buckets: dict[str, dict[str, list[float]]] = {}
    for record in records:
        moment = _record_time(record)
        if moment is None:
            continue
        timestamp = moment.strftime("%Y-%m-%dT%H:00:00")
        values = buckets.setdefault(timestamp, {})
        for canonical, aliases in POLLUTANT_FIELDS:
            for alias in aliases:
                if alias not in record:
                    continue
                value = _numeric(record.get(alias))
                if value is not None:
                    values.setdefault(canonical, []).append(value)
                break
    return {
        timestamp: {
            pollutant: round(sum(values) / len(values), 3)
            for pollutant, values in row.items() if values
        }
        for timestamp, row in buckets.items()
    }


def _trend_direction(values: list[float]) -> str:
    if len(values) < 2:
        return "数据不足"
    change = values[-1] - values[0]
    threshold = max(0.001, sum(abs(value) for value in values) / len(values) * 0.05)
    if change > threshold:
        return "上升"
    if change < -threshold:
        return "下降"
    return "基本稳定"


# 事件窗口逐小时对齐序列向前后扩展的小时数，用于呈现异常开始前与结束后的走向。
ALIGNMENT_PADDING_HOURS = 3


def _event_hourly_alignment(
    event_window: dict[str, Any],
    target_records: list[dict[str, Any]],
    peer_records: list[dict[str, Any]],
    *,
    as_of: Any = None,
) -> list[dict[str, Any]]:
    """事件窗口（前后各扩 ``ALIGNMENT_PADDING_HOURS`` 小时）的逐小时对齐序列。

    每行给出同一整点本站（target）与周边站点均值（nearby）的六项污染物值，
    供研判直接核验异常开始、持续、结束时间上是否同步；某侧缺失数据时该侧
    为空对象，保持时间轴对齐。采集时刻之后的时段尚未发生，不生成空行。
    """
    start = _parse_time(event_window.get("start"))
    end = _parse_time(event_window.get("end"))
    if start is None or end is None:
        return []
    limit = _parse_time(as_of) if as_of is not None else None
    start = start.replace(minute=0, second=0, microsecond=0) - timedelta(hours=ALIGNMENT_PADDING_HOURS)
    end = end.replace(minute=0, second=0, microsecond=0) + timedelta(hours=ALIGNMENT_PADDING_HOURS)
    target = _hourly_pollutant_series(target_records)
    peer = _hourly_pollutant_series(peer_records)
    rows: list[dict[str, Any]] = []
    moment = start
    while moment <= end:
        if limit is not None and moment > limit:
            break
        timestamp = moment.strftime("%Y-%m-%dT%H:00:00")
        rows.append({
            "time": timestamp,
            "target": target.get(timestamp) or {},
            "nearby": peer.get(timestamp) or {},
        })
        moment += timedelta(hours=1)
    return rows


def _build_trend_comparison(
    target_records: list[dict[str, Any]], peer_records: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    target = _hourly_pollutant_series(target_records)
    peer = _hourly_pollutant_series(peer_records)
    result: dict[str, dict[str, Any]] = {}
    for canonical, _ in POLLUTANT_FIELDS:
        common = sorted(set(target) & set(peer))
        target_values = [target[t][canonical] for t in common if canonical in target[t] and canonical in peer[t]]
        peer_values = [peer[t][canonical] for t in common if canonical in target[t] and canonical in peer[t]]
        target_direction = _trend_direction(target_values)
        peer_direction = _trend_direction(peer_values)
        correlation: float | None = None
        if len(target_values) >= 3:
            target_mean = sum(target_values) / len(target_values)
            peer_mean = sum(peer_values) / len(peer_values)
            numerator = sum(
                (mine - target_mean) * (other - peer_mean)
                for mine, other in zip(target_values, peer_values)
            )
            target_scale = sum((value - target_mean) ** 2 for value in target_values) ** 0.5
            peer_scale = sum((value - peer_mean) ** 2 for value in peer_values) ** 0.5
            if target_scale and peer_scale:
                correlation = round(numerator / (target_scale * peer_scale), 3)
        if len(target_values) < 2:
            consistency = "数据不足"
        elif correlation is None:
            consistency = "一致" if target_direction == peer_direction else "不一致"
        elif correlation >= 0.7:
            consistency = "一致"
        elif correlation >= 0.3:
            consistency = "部分一致"
        else:
            consistency = "不一致"
        result[canonical] = {
            "target_direction": target_direction,
            "nearby_direction": peer_direction,
            "direction_consistent": consistency == "一致",
            "consistency": consistency,
            "pearson_correlation": correlation,
            "aligned_hours": len(target_values),
        }
    return result


def _pollutant_in_text(text: str, alias: str) -> bool:
    # 中文告警常写“SO2监测设备离线”；仅阻止紧邻 ASCII 字母/数字的代码子串。
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])", text, re.IGNORECASE) is not None


def _target_pollutants(event: dict[str, Any], *, default_all: bool = True) -> list[str]:
    """从全部合并告警提取目标污染物；调用方可拒绝未识别时扩展为全部污染物。"""
    texts = [
        str(event.get("primary_clue_tag") or ""),
        str(event.get("alarm_content") or ""),
        str(event.get("source_alarm_rule_type") or ""),
    ]
    for tag in event.get("clue_tags") or []:
        if isinstance(tag, dict) and not tag.get("detected") and (
            tag.get("tag_category") == "报警" or tag.get("tag_source") == "子站报警"
        ):
            texts.extend(
                str(tag.get(key) or "") for key in ("tag_name", "tag_object", "tag_display_text", "alarm_content")
            )
    evidence = event.get("evidence") or {}
    alarms = [*(evidence.get("alarms") or []), evidence.get("alarm")]
    for alarm in alarms:
        if isinstance(alarm, dict):
            texts.extend(str(alarm.get(key) or "") for key in (
                "content", "alarmContent", "description", "pollutantCode", "pollutantName",
            ))
    text = unicodedata.normalize("NFKC", " ".join(texts))
    found = [
        name
        for name, aliases in _POLLUTANT_TEXT_ALIASES
        if any(_pollutant_in_text(text, alias) for alias in aliases)
    ]
    return found or (["PM10", "PM2.5", "SO2", "NO2", "CO", "O3"] if default_all else [])


def _instrument_pollutant_codes(pollutants: list[str]) -> list[str]:
    return [
        code
        for name in pollutants
        for code in _INSTRUMENT_POLLUTANT_CODE_ALIASES.get(name, (name,))
    ]


def _is_power_environment_alarm(row: dict[str, Any]) -> bool:
    raw = next((row[k] for k in ("subCatalog", "SubCatalog", "alarmType", "AlarmType")
                if row.get(k) not in (None, "")), None)
    try:
        code = int(raw)
    except (TypeError, ValueError):
        return False
    return 1100 < code < 1300 and code not in POWER_ENVIRONMENT_ALARM_EXCLUDED_CODES


def _power_environment_alarms(result: Any) -> list[dict[str, Any]]:
    """从站房设备告警日志结果中提取全部动环（动力环境）类告警。"""
    rows: list[dict[str, Any]] = []
    data = result.get("data") if isinstance(result, dict) else None
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        inner = item.get("result") if isinstance(item.get("result"), dict) else {}
        for row in inner.get("alarmLogs") or []:
            if isinstance(row, dict) and _is_power_environment_alarm(row):
                rows.append(row)
    return rows


def _merge_alarm_sources(
    station_result: Any, acquisition_result: Any, event_window: dict[str, Any]
) -> dict[str, Any]:
    """可回放的两源诊断合并视图；来源窗口不同且无可靠逐条映射时不去重。"""
    station_rows = []
    for item in (station_result.get("data") or []) if isinstance(station_result, dict) else []:
        inner = item.get("result") if isinstance(item, dict) else None
        if isinstance(inner, dict):
            station_rows.extend(row for row in inner.get("alarmLogs") or [] if isinstance(row, dict))
    acquisition_rows = [row for row in (acquisition_result.get("data") or [])
                        if isinstance(row, dict)] if isinstance(acquisition_result, dict) else []
    merged = ([{**row, "source": "station_alarm"} for row in station_rows]
              + [{**row, "source": "acquisition_alarm"} for row in acquisition_rows])
    start, end = (_parse_time(event_window.get(key)) for key in ("start", "end"))
    overlaps = []
    for row in merged:
        alarm_start = _parse_time(row.get("alarmTime") or row.get("lauchTime") or row.get("lauchtime"))
        resumed = _parse_time(row.get("resumeTime") or row.get("ResumeTime") or row.get("resumetime"))
        # 1900 哨兵仅在 ODS 来源确认该约定时可解释为未恢复；这里保守当作缺失，
        # 不用它单独证明仍活动。发生时间本身在窗口内仍可计作时间重叠线索。
        if resumed is not None and resumed.year <= 1900:
            resumed = None
        overlaps.append(bool(start and end and alarm_start and alarm_start <= end
                             and (resumed >= start if resumed else alarm_start >= start)))
    station_window = _dict(_dict(station_result).get("metadata")).get("time_range")
    acquisition_query = _dict(_dict(acquisition_result).get("metadata")).get("query")
    acquisition_window = [acquisition_query.get("start_time"), acquisition_query.get("end_time")] if acquisition_query else None
    def normalized(window):
        return [_parse_time(value) for value in window] if isinstance(window, (tuple, list)) else []
    bounds = normalized(station_window)
    return {
        "records": merged,
        "station_record_count": len(station_rows),
        "acquisition_record_count": len(acquisition_rows),
        "station_time_range": station_window,
        "acquisition_time_range": acquisition_window,
        "event_overlap_count": sum(overlaps),
        "overlap_rule": "告警发生时间在事件终点前，且恢复时间在事件起点后；恢复时间缺失时只计发生时间位于事件窗内。",
        "same_window": len(bounds) == 2 and all(bounds) and bounds == normalized(acquisition_window),
        "note": "两源仅在实际查询范围完全一致时才称同窗；未验证逐条映射时仍分别保留来源记录。事件重叠数不代表两源记录匹配。",
    }


def _package_station_alarm_result(result: Any) -> Any:
    """入包副本过滤非诊断噪声并保留全部诊断明细及分类/状态信息。"""
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        return result
    if result.get("success") is False:
        return result
    source_count = 0
    diagnostic_count = 0
    env_count = 0
    new_data: list[Any] = []
    for item in result["data"]:
        if not isinstance(item, dict) or not isinstance(item.get("result"), dict):
            new_data.append(item)
            continue
        inner = item["result"]
        rows, stats = filter_diagnostic_alarm_rows(inner.get("alarmLogs") or [])
        env_rows = [row for row in rows if _is_power_environment_alarm(row)]
        source_count += stats["source_record_count"]
        diagnostic_count += stats["diagnostic_record_count"]
        env_count += len(env_rows)
        new_data.append({**item, "result": {**inner, "alarmLogs": rows}})
    suppressed = source_count - diagnostic_count
    metadata = dict(result.get("metadata")) if isinstance(result.get("metadata"), dict) else {}
    metadata["record_count"] = diagnostic_count
    metadata["alarm_filter"] = {
        "source_record_count": source_count,
        "diagnostic_record_count": diagnostic_count,
        "suppressed_record_count": suppressed,
    }
    metadata["station_alarm_trim"] = {
        "power_environment_record_count": env_count,
        "note": "站房明细保留全部过滤后的诊断行；动环门控使用完整明细。与数采源的查询范围不同，不作同窗或逐条同源匹配假设。",
    }
    packaged = {**result, "data": new_data, "metadata": metadata}
    packaged["summary"] = (
        f"站房告警查询完成：保留过滤后的诊断明细 {diagnostic_count} 条，"
        f"过滤非诊断系统告警 {suppressed} 条；其中动环类 {env_count} 条。"
    )
    return packaged


def _qc_record_is_severe(row: Any) -> bool:
    if not isinstance(row, dict):
        return False
    text = " ".join(
        str(row.get(key) or "")
        for key in ("qcResult", "QCResult", "qc_result", "tstatusStr", "TStatusStr", "result")
    ).strip()
    if not text:
        return False
    if any(keyword in text for keyword in QC_SEVERE_KEYWORDS):
        return True
    return "合格" not in text


def _qc_severe_only(result: dict[str, Any]) -> dict[str, Any]:
    """质控操作记录只保留严重告警类型（不合格/超差等非合格结果）。"""
    data = result.get("data")
    if not isinstance(data, list):
        return result
    total = result.get("record_count")
    total_text = total if total is not None else len(data)
    kept = [row for row in data if _qc_record_is_severe(row)]
    result["data"] = kept
    result["record_count"] = len(kept)
    result["returned_records"] = len(kept)
    metadata = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
    metadata["qc_severe_only"] = True
    metadata["total_record_count"] = total_text
    result["metadata"] = metadata
    result["status"] = "success" if kept else "empty"
    base_summary = str(result.get("summary") or "质控任务查询完成。").rstrip("。")
    result["summary"] = f"{base_summary}；仅保留严重告警类型记录 {len(kept)}/{total_text} 条。"
    return result


def _json_safe(value: Any) -> Any:
    """把 asyncpg/工具层泄漏的非 JSON 标量转成可序列化值。

    证据包整体以 JSONB 落库（smart_events.data / evidence 列），任何一个源带出
    Decimal（NUMERIC 列）或 datetime（时间戳列）都会让整批保存失败——保存异常
    被 tick 吞掉后表现为证据管线静默停摆、AI 卡全部滞留待执行
    （2026-10-21/22 事故根因：qc_history 严重质控行的 relativeError）。
    """
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _compact(value: Any, *, depth: int = 0, max_items: int = MAX_INLINE_RECORDS) -> Any:
    if isinstance(value, str):
        return value if len(value) <= 2000 else value[:2000] + "…[truncated]"
    if depth >= 5:
        return "[nested data omitted]" if isinstance(value, (dict, list)) else value
    if isinstance(value, list):
        return [_compact(item, depth=depth + 1, max_items=max_items) for item in value[:max_items]]
    if isinstance(value, dict):
        return {
            str(key): _compact(item, depth=depth + 1, max_items=max_items)
            for key, item in value.items()
        }
    return value


def _compact_result(result: Any, *, max_records: int = MAX_INLINE_RECORDS) -> dict[str, Any]:
    if isinstance(result, BaseException):
        return {"success": False, "status": "failed", "summary": str(result), "data": []}
    if not isinstance(result, dict):
        return {"success": False, "status": "failed", "summary": "返回格式异常", "data": []}
    data = result.get("data")
    metadata = _compact(result.get("metadata") or {})
    declared_count = metadata.get("record_count") if isinstance(metadata, dict) else None
    try:
        declared_count = int(declared_count) if declared_count is not None else None
    except (TypeError, ValueError):
        declared_count = None
    if isinstance(data, list):
        compact_data = [_compact(item, max_items=max_records) for item in data[:max_records]]
        record_count = declared_count if declared_count is not None else len(data)
    else:
        compact_data = _compact(data if data is not None else {})
        record_count = len(data) if isinstance(data, dict) else 0
    success = result.get("success")
    if success is None:
        # 气象等源不带 success 键，按正向 status 推断，避免成功结果被记为 gap。
        success = result.get("status") in {"success", "partial"}
    return {
        "success": bool(success),
        "status": result.get("status"),
        # 气象等源用 message 字段承载不可用原因，统一落到 summary 便于 gap 展示。
        "summary": result.get("summary") or result.get("message"),
        "metadata": metadata,
        "record_count": record_count,
        "returned_records": min(len(data), max_records) if isinstance(data, list) else record_count,
        "data": compact_data,
    }


INSTRUMENT_STATUS_PROJECTION = "instrument_status_series/v1"

# 宽表接口每行重复的内部/派生字段：入包前统一剔除，不交给 Agent 读原始行。
WIDE_ROW_NOISE_FIELDS = frozenset({"id", "createTime", "modifyTime"})

# 仪器状态长表每行重复的站点/污染物常量字段：提升到投影头部，不再逐行内联。
_INSTRUMENT_HEADER_FIELDS = (
    ("stationCode", "station_code"),
    ("stationName", "station_name"),
    ("areaName", "area_name"),
    ("cityName", "city_name"),
    ("uniqueCode", "unique_code"),
)


def _numeric(value: Any) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _stable_key(value: Any) -> str:
    return json.dumps(_compact(value, depth=4), ensure_ascii=False, sort_keys=True, default=str)


def _project_instrument_status_rows(rows: Any) -> dict[str, Any]:
    """把一个（污染物×仪器参数×时间点）长表投影为参数级统计 + 异常点。

    原始行有 19 个字段、>40% 恒定，且逐行内联内部 id 与重复站点字段；
    研判只需每个参数的量程与偏离正常标记的点，因此不再内联原始记录。
    """
    valid = [
        row for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict) and (row.get("pollutantCode") or row.get("pollutantName"))
    ]
    if not valid:
        return {"points": 0, "series": [], "abnormal_count": 0}
    header: dict[str, Any] = {}
    for source_key, target_key in _INSTRUMENT_HEADER_FIELDS:
        for row in valid:
            if row.get(source_key) not in (None, ""):
                header[target_key] = row[source_key]
                break
    pollutants: dict[str, dict[str, Any]] = {}
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in valid:
        pollutant = str(row.get("pollutantCode") or row.get("pollutantName") or "").strip()
        param = str(row.get("statusName") or "").strip()
        grouped.setdefault((pollutant, param), []).append(row)
        info = pollutants.setdefault(pollutant, {})
        if row.get("brand") not in (None, ""):
            info["brand"] = row.get("brand")
        if row.get("series") not in (None, ""):
            info["series"] = row.get("series")
    abnormal_series: list[dict[str, Any]] = []
    abnormal_count = 0
    abnormal_mark_count = 0
    for (pollutant, param), group in sorted(grouped.items()):
        timepoints = [str(row.get("timePoint") or "") for row in group]
        abnormal = [
            {"t": timepoint, "v": row.get("moniterValue"), "m": row.get("mark")}
            for row, timepoint in zip(group, timepoints, strict=True)
            if str(row.get("mark") or "N").strip().upper() not in {"", "N"}
            and timepoint.strip()
        ]
        abnormal_count += len(abnormal)
        if not abnormal:
            continue
        abnormal_mark_count += len(abnormal)
        abnormal_series.append({
            "p": pollutant,
            "param": param,
            "unit": group[0].get("targetUnit") or "",
            "n": len(group),
            "first_t": timepoints[0],
            "last_t": timepoints[-1],
            "abnormal": abnormal,
        })
    return {
        **header,
        "pollutants": pollutants,
        "points": len(valid),
        "parameter_count": len(grouped),
        "series": abnormal_series,
        "abnormal_count": abnormal_count,
        "normal_parameter_count": len(grouped) - len(abnormal_series),
    }


def _project_instrument_status(data: Any) -> Any:
    """只内联非 N 异常点；正常序列仅保留计数，不进入 Agent 证据正文。"""
    if not isinstance(data, dict):
        return data
    projection: dict[str, Any] = {"schema_version": INSTRUMENT_STATUS_PROJECTION}
    raw_points = 0
    parameter_count = 0
    abnormal_count = 0
    for resolution in ("five_minute", "hour"):
        rows = data.get(resolution)
        if isinstance(rows, list) and rows:
            projected = _project_instrument_status_rows(rows)
            projection[resolution] = projected
            raw_points += int(projected.get("points") or 0)
            parameter_count += int(projected.get("parameter_count") or 0)
            abnormal_count += int(projected.get("abnormal_count") or 0)
    if len(projection) == 1:  # 只有 schema_version，无可用分辨率
        return data
    projection.update({
        "raw_points": raw_points,
        "parameter_count": parameter_count,
        "abnormal_count": abnormal_count,
        "status": "abnormal" if abnormal_count else "success_no_abnormal",
        "note": (
            "状态查询成功；只内联带有效时间的非 N 标记异常点，正常参数序列仅计数、不提供明细。"
            "无异常标记仅表示本次查询范围内未发现已标记异常，不代表整台仪器正常。"
        ),
    })
    return projection


def _project_environment_result(result: Any) -> Any:
    """Keep only explicitly marked environment anomalies; summarize normal/unclassified rows."""
    if not isinstance(result, dict) or result.get("success") is not True:
        return result
    data = result.get("data")
    if not isinstance(data, dict):
        return result
    rows = data.get("tableData")
    if not isinstance(rows, list):
        return result
    marked = [
        row for row in rows
        if isinstance(row, dict)
        and str(row.get("mark", row.get("Mark", "")) or "").strip().upper() not in {"", "N"}
    ]
    mark_available = any(
        isinstance(row, dict) and ("mark" in row or "Mark" in row)
        for row in rows
    )
    state = "abnormal" if marked else ("success_no_abnormal" if mark_available else "success_unclassified")
    summary = (
        f"动环查询完成：返回 {len(rows)} 条小时记录，发现 {len(marked)} 条带非 N 标记异常记录。"
        if marked else
        f"动环查询成功：返回 {len(rows)} 条小时记录，未发现非 N 标记异常。"
        if mark_available else
        f"动环查询成功：返回 {len(rows)} 条小时记录，但来源未提供异常标记；不据此判定正常。"
    )
    metadata = dict(result.get("metadata")) if isinstance(result.get("metadata"), dict) else {}
    metadata["raw_record_count"] = len(rows)
    metadata["abnormal_record_count"] = len(marked)
    metadata["normal_record_count"] = len(rows) - len(marked) if mark_available else None
    metadata["abnormal_mark_available"] = mark_available
    return {
        **result,
        "evidence_state": state,
        "summary": summary,
        "record_count": len(marked),
        "data": {**data, "tableData": marked, "normal_record_count": len(rows) - len(marked) if mark_available else None},
        "metadata": metadata,
    }


def _project_wide_rows(rows: Any, *, hoist_constants: bool = False) -> dict[str, Any]:
    """剔除宽表内部字段（id/时间戳/IAQI 派生列），可选把逐行恒定列集中到常量头部。

    默认不搬移恒定列：监测序列消费者可能依赖某一恒定列判断缺测，搬移会改变语义。
    """
    if not isinstance(rows, list) or not rows:
        return {"rows": rows, "constants": {}, "dropped_fields": []}
    dict_rows = [row for row in rows if isinstance(row, dict)]
    if not dict_rows:
        return {"rows": rows, "constants": {}, "dropped_fields": []}
    keys = list(dict_rows[0].keys())
    noise = {key for key in keys if key in WIDE_ROW_NOISE_FIELDS or key.endswith("_IAQI")}
    constants: dict[str, Any] = {}
    variable: list[str] = []
    for key in keys:
        if key in noise:
            continue
        if hoist_constants and len({_stable_key(row.get(key)) for row in dict_rows}) == 1:
            constants[key] = dict_rows[0].get(key)
        else:
            variable.append(key)
    projected = [{key: row.get(key) for key in variable} for row in dict_rows]
    return {"rows": projected, "constants": constants, "dropped_fields": sorted(noise)}


def _project_monitoring_result(result: Any) -> Any:
    """监测接口按天返回宽表；剔除内部/派生列，减少内联体积而不改变序列语义。"""
    if not isinstance(result, dict):
        return result
    data = result.get("data")
    if not isinstance(data, dict):
        return result
    projected_data: dict[str, Any] = {}
    changed = False
    for name, inner in data.items():
        if not isinstance(inner, dict) or not isinstance(inner.get("data"), list):
            projected_data[name] = inner
            continue
        projection = _project_wide_rows(inner["data"])
        if projection.get("dropped_fields"):
            projected_data[name] = {
                **inner, "data": projection["rows"], "dropped_fields": projection["dropped_fields"],
            }
            changed = True
        else:
            projected_data[name] = inner
    if not changed:
        return result
    return {**result, "data": projected_data}


def _profile(event: dict[str, Any]) -> dict[str, Any]:
    trigger = str(event.get("clue_trigger_type") or event.get("event_trigger_type") or "").rsplit(
        ".", 1
    )[-1]
    if trigger not in {"power", "network", "environment", "instrument"}:
        primary = str(event.get("primary_clue_tag") or "")
        if "供电" in primary or "UPS" in primary:
            trigger = "power"
        elif "网络" in primary or "数采" in primary:
            trigger = "network"
        elif "环境" in primary:
            trigger = "environment"
        else:
            trigger = "instrument"
    profiles = {
        "power": {
            "name": "供电/UPS告警证据",
            "fetch": ["monitoring", "station_alarm", "acquisition_alarm", "environment", "comparison", "weather", "door", "compliance", "video"],
        },
        "network": {
            "name": "数采网络告警证据",
            "fetch": ["monitoring", "station_alarm", "acquisition_alarm", "comparison", "weather", "door", "compliance", "video"],
        },
        "environment": {
            "name": "站房环境告警证据",
            "fetch": ["monitoring", "station_alarm", "acquisition_alarm", "environment", "comparison", "weather", "door", "compliance", "video"],
        },
        "instrument": {
            "name": "仪器告警证据",
            "fetch": ["monitoring", "station_alarm", "acquisition_alarm", "instrument_status", "environment", "comparison", "weather", "door", "qc_history", "compliance", "video"],
        },
    }
    selected = profiles[trigger]
    return {"trigger": trigger, **selected}


class JiangsuSmartEventEvidenceFetcher:
    """Fetch one event's evidence with the same bounded style as SOP review."""

    def __init__(
        self,
        *,
        station_data_tool: JiangsuStationDataTool | None = None,
        station_alarm_tool: JiangsuStationAlarmLogsTool | None = None,
        environment_tool: JiangsuStationEnvironmentHistoryDbTool | None = None,
        work_order_tool: JiangsuFaultWorkOrdersTool | None = None,
        qc_history_tool: JiangsuQcTaskHistoryTool | None = None,
        legacy_adapter: JiangsuLegacyEvidenceAdapter | None = None,
        security_alarm_source: JiangsuSecurityAlarmSource | None = None,
        weather_fetcher: Callable[..., Awaitable[dict[str, Any]]] = fetch_city_weather,
    ) -> None:
        self.station_data_tool = station_data_tool or JiangsuStationDataTool()
        self.station_alarm_tool = station_alarm_tool or JiangsuStationAlarmLogsTool()
        self.environment_tool = environment_tool or JiangsuStationEnvironmentHistoryDbTool()
        self.work_order_tool = work_order_tool or JiangsuFaultWorkOrdersTool()
        self.qc_history_tool = qc_history_tool or JiangsuQcTaskHistoryTool()
        self.legacy_adapter = legacy_adapter or JiangsuLegacyEvidenceAdapter()
        self.security_alarm_source = security_alarm_source or JiangsuSecurityAlarmSource()
        self.weather_fetcher = weather_fetcher

    @staticmethod
    def _windows(event: dict[str, Any], config: dict[str, Any] | None = None) -> dict[str, Any]:
        start = _parse_time(event.get("event_start_time"))
        end = _parse_time(event.get("event_end_time")) or start
        if start is None:
            raise ValueError("事件缺少 event_start_time，无法计算证据窗口")
        end = end or start
        if end < start:
            end = start
        hour_start = start.replace(minute=0, second=0, microsecond=0)
        hour_end = end.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=59, seconds=59)
        day_start = datetime.combine(start.date(), time.min, tzinfo=start.tzinfo)
        day_end = datetime.combine(end.date(), time.max.replace(microsecond=0), tzinfo=end.tzinfo)
        tracking = _parse_time(event.get("tracking_since"))
        if tracking and not event.get("tracking_result"):
            until = min(datetime.now(tracking.tzinfo), tracking + timedelta(days=7))
            day_end = max(day_end, until.replace(microsecond=0))
        # 凌晨事件的“当日”接口可能只返回已过去的少量小时，向前扩展至少 6 小时。
        # 仅在自然日窗口不足 6 小时时跨日回溯，保证 01:00 从前一日 19:00 起抓取。
        if start - day_start < timedelta(hours=6):
            day_start = start - timedelta(hours=6)
        # 站房 ODS 的滚动 24 小时在本轮采集截止时刻固定，避免重跑漂移；
        # 其窗口独立于数采的 day 窗口，便于报告真实范围差异。
        station_alarm_end = datetime.now(start.tzinfo).replace(microsecond=0) if start.tzinfo else datetime.now().astimezone().replace(microsecond=0)
        station_alarm_start = station_alarm_end - timedelta(hours=24)
        return {
            "event": {"start": _format_time(start), "end": _format_time(end)},
            "hour": {"start": _format_time(hour_start), "end": _format_time(hour_end)},
            "day": {"start": _format_time(day_start), "end": _format_time(day_end)},
            "station_alarm": {"start": _format_time(station_alarm_start), "end": _format_time(station_alarm_end)},
        }

    @staticmethod
    async def _safe(label: str, operation: Awaitable[Any]) -> dict[str, Any]:
        try:
            result = await operation
            # 站房行嵌套在单站结果中，通用预览截断会使后面的动环告警无法触发取证。
            if isinstance(result, dict) and isinstance(result.get("data"), list):
                size = max((len(_dict(_dict(item).get("result")).get("alarmLogs") or [])
                            for item in result["data"]), default=0)
                return _compact_result(result, max_records=max(MAX_INLINE_RECORDS, size))
            return _compact_result(result)
        except Exception as exc:  # noqa: BLE001 - preserve a visible evidence gap
            return {
                "success": False,
                "status": "failed",
                "summary": f"{label}失败：{exc}",
                "data": [],
            }

    async def _monitoring(self, station_code: str, window: dict[str, Any]) -> dict[str, Any]:
        from app.services.jiangsu_smart_event_marks import DEFINITIONS, annotate, row_marks

        async def fetch(data_kind: str) -> dict[str, Any]:
            start, end, scope_label = window["day"]["start"], window["day"]["end"], "当天"
            try:
                records, payload = await self.station_data_tool.fetch_raw_records(
                    data_kind=data_kind,
                    station_codes=[station_code],
                    start_time=start,
                    end_time=end,
                    data_type=0,
                    station_type="全部",
                )
                if data_kind == "station_5minute":
                    # 只保留明细标识，避免在证据中展开全天数百行浓度宽表。
                    projected = []
                    for row in records:
                        point = {k: row[k] for k in ("stationCode", "code", "timePoint", "TimePoint", "time") if k in row}
                        for name, value in row_marks(row):
                            if value and str(value).strip().upper() != "N":
                                key = name + "_Mark"
                                point[key] = ",".join(dict.fromkeys(filter(None, (point.get(key), str(value)))))
                        projected.append(point)
                    records = projected
                return {
                    "success": True,
                    "status": "success" if records else "empty",
                    "summary": f"本站{data_kind}原始数据查询完成（{scope_label}）：{len(records)}条。",
                    "metadata": {
                        "time_range": [start, end],
                        "window_scope": scope_label,
                        "data_type": 0,
                        "station_code": station_code,
                        **_compact(payload),
                    },
                    "record_count": len(records),
                    "data": _compact(records),
                }
            except Exception as exc:  # noqa: BLE001
                return {
                    "success": False,
                    "status": "failed",
                    "summary": f"本站{data_kind}查询失败：{exc}",
                    "data": [],
                }

        hour, five = await asyncio.gather(fetch("station_hour"), fetch("station_5minute"))
        data = {"station_hour": hour, "station_5minute": five}
        ok = hour["success"] or five["success"]
        count = sum(part.get("record_count", 0) for part in data.values())
        status = ("success" if count else "empty") if hour["success"] and five["success"] else (
            "partial" if ok else "failed")
        return _project_monitoring_result({
            "success": ok, "status": status, "mark_definitions": annotate(data),
            "mark_dictionary": dict(DEFINITIONS),
            "summary": f"本站小时监测：{hour['summary']}；五分钟标识：{five['summary']}",
            "record_count": count, "data": data,
        })

    async def _compliance(self, station_code: str, day_window: dict[str, str]) -> dict[str, Any]:
        """Fetch every work-order type; an empty type list removes the platform filter."""
        return await self._safe(
            "合规工单",
            self.work_order_tool.execute(
                station_codes=[station_code],
                order_types=[],
                start_time=day_window["start"],
                end_time=day_window["end"],
                workflow_statuses=["ToAssign", "ToAccept", "Doing", "Finish"],
                order_statuses=["Wait", "Doing", "Finish"],
                fetch_all=True,
                page_size=50,
            ),
        )

    async def _fetch_hour_records(
        self, codes: list[str], window: dict[str, Any]
    ) -> list[dict[str, Any]]:
        records, _ = await self.station_data_tool.fetch_raw_records(
            data_kind="station_hour",
            station_codes=codes,
            start_time=window["day"]["start"],
            end_time=window["day"]["end"],
            data_type=0,
            station_type="省控",
        )
        rows = [item for item in records if isinstance(item, dict)]
        # The hour-data endpoint omits station identity when querying a
        # single station. The requested code is authoritative in that case.
        if len(codes) == 1:
            for row in rows:
                row.setdefault("stationCode", codes[0])
        return rows

    async def _city_rest_summary(
        self,
        event: dict[str, Any],
        station_code: str,
        directory: list[dict[str, Any]],
        window: dict[str, Any],
    ) -> dict[str, Any]:
        """全市其余省控站点的事件窗口均值（仅聚合，不落原始记录）。"""
        city_name = str(event.get("city_name") or "").strip()
        if not city_name:
            return {
                "status": "skipped",
                "reason": "事件缺少城市信息，无法计算全市背景。",
                "means": {},
            }
        codes: list[str] = []
        for row in directory:
            if not isinstance(row, dict):
                continue
            code = str(row.get("stationCode") or "").strip()
            if not code or code == station_code:
                continue
            if str(row.get("cityName") or "").strip() != city_name:
                continue
            if station_type_from_row(row) != "省控":
                continue
            codes.append(code)
        if not codes:
            return {"status": "empty", "reason": "目录中未找到同城其他省控站点。", "means": {}}
        try:
            records = await self._fetch_hour_records(codes, window)
        except Exception as exc:  # noqa: BLE001 - 全市背景失败不阻塞周边对比
            return {
                "status": "failed",
                "reason": f"全市背景查询失败：{exc}",
                "station_count": len(codes),
                "means": {},
            }
        means = _pollutant_means(_in_event_window(records, window["event"]))
        return {
            "status": "success" if means else "empty",
            "station_count": len(codes),
            "means": means,
        }

    @staticmethod
    def _build_regional_deltas(
        window: dict[str, Any],
        target_records: list[dict[str, Any]],
        peer_records: list[dict[str, Any]],
        city_rest: dict[str, Any],
        *,
        as_of: Any = None,
    ) -> dict[str, Any]:
        """V3.0 4.4：本站均值 - 周边站点/全市其余站点均值及差异比例。

        另附 ``event_trend_comparison``（事件窗口内趋势一致性）与
        ``event_hourly_alignment``（事件窗口逐小时对齐序列），用于核验异常
        开始、持续、结束时间上本站与周边站点是否同步。
        """
        event_window = window["event"]
        target_means = _pollutant_means(_in_event_window(target_records, event_window))
        peer_means = _pollutant_means(_in_event_window(peer_records, event_window))
        city_means = (city_rest or {}).get("means") or {}

        def build(
            other_means: dict[str, float],
        ) -> tuple[dict[str, float], dict[str, float | None]]:
            delta: dict[str, float] = {}
            pct: dict[str, float | None] = {}
            for canonical, _ in POLLUTANT_FIELDS:
                mine = target_means.get(canonical)
                other = other_means.get(canonical)
                if mine is None or other is None:
                    continue
                delta[canonical] = round(mine - other, 3)
                pct[canonical] = round((mine - other) / other * 100, 1) if other else None
            return delta, pct

        nearby_delta, nearby_pct = build(peer_means)
        city_delta, city_pct = build(city_means)
        nearby_trend = _build_trend_comparison(target_records, peer_records)
        event_trend = _build_trend_comparison(
            _in_event_window(target_records, event_window),
            _in_event_window(peer_records, event_window),
        )
        event_alignment = _event_hourly_alignment(event_window, target_records, peer_records, as_of=as_of)
        peer_codes = {
            str(record.get("stationCode") or record.get("code") or "").strip()
            for record in peer_records
        } - {""}
        return {
            "window": dict(event_window),
            "pollutant_order": [name for name, _ in POLLUTANT_FIELDS],
            "target_station": {"means": target_means},
            "nearby_stations": {
                "station_count": len(peer_codes),
                "means": peer_means,
                "status": "success" if peer_means else "empty",
            },
            "city_rest_stations": city_rest,
            "nearby_station_delta": nearby_delta,
            "nearby_station_delta_pct": nearby_pct,
            "same_city_delta": city_delta,
            "same_city_delta_pct": city_pct,
            "trend_comparison": nearby_trend,
            "event_trend_comparison": event_trend,
            "event_hourly_alignment": event_alignment,
            "trend_window": dict(window["day"]),
        }

    async def _comparison(
        self, event: dict[str, Any], station_code: str, window: dict[str, Any],
        *, as_of: Any = None,
    ) -> dict[str, Any]:
        try:
            directory = await self.station_data_tool.fetch_station_directory()
            station = {
                "station_code": station_code,
                "station_name": event.get("site_name") or station_code,
                "city_name": event.get("city_name"),
                "district_name": event.get("district_name"),
            }
            selection = select_district_stations(station, directory)
            codes = list(dict.fromkeys(selection.get("station_codes") or []))
            if not codes:
                return {"success": True, "status": "empty", **selection, "data": []}
            peer_codes = [code for code in codes if code != station_code]
            if not peer_codes:
                # 同区没有其他省控站（部分区县在省控网里只有一个站）：回退取同市最近的省控站，
                # 让每条事件都有对比曲线（工作台与推送共用此源）。
                fallback = select_nearby_city_stations(station, directory)
                fallback_peers = [code for code in fallback.get("station_codes") or [] if code != station_code]
                if fallback_peers:
                    peer_codes = fallback_peers
                    codes = [*fallback_peers, station_code]
                    selection = {
                        **selection,
                        "station_codes": codes,
                        "comparison_scope": fallback.get("comparison_scope"),
                        "comparison_stations": fallback.get("comparison_stations"),
                        "nearest_station_code": fallback.get("nearest_station_code"),
                        "distance_ranking_complete": fallback.get("distance_ranking_complete"),
                        "selection_note": fallback.get("selection_note"),
                    }
            target_task = self._fetch_hour_records([station_code], window)
            if peer_codes:
                peer_tasks = [self._fetch_hour_records([code], window) for code in peer_codes]
                target_records, *peer_batches = await asyncio.gather(target_task, *peer_tasks)
                peer_records = [row for batch in peer_batches for row in batch]
            else:
                target_records, peer_records = await target_task, []
            station_names = {
                str(row.get("stationCode") or "").strip(): str(
                    row.get("positionName") or row.get("stationName") or row.get("station_code") or ""
                ).strip()
                for row in directory
                if isinstance(row, dict) and str(row.get("stationCode") or "").strip()
            }
            station_names.setdefault(station_code, str(event.get("site_name") or station_code))
            for row in [*target_records, *peer_records]:
                code = str(row.get("stationCode") or row.get("code") or "").strip()
                if code:
                    row.setdefault("stationCode", code)
                    row.setdefault("stationName", station_names.get(code) or code)
            city_rest = await self._city_rest_summary(event, station_code, directory, window)
            regional_deltas = self._build_regional_deltas(
                window, target_records, peer_records, city_rest, as_of=as_of
            )
            records = peer_records + target_records
            payload = {
                "station_codes": codes,
                "peer_station_count": len(peer_codes),
                "city_rest_station_count": (city_rest or {}).get("station_count"),
            }
            return {
                "success": True,
                "status": "success" if records else "empty",
                **selection,
                "regional_deltas": regional_deltas,
                "metadata": {
                    "time_range": [window["day"]["start"], window["day"]["end"]],
                    **_compact(payload),
                },
                "record_count": len(records),
                "data": _compact(records),
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "success": False,
                "status": "failed",
                "summary": f"区域背景查询失败：{exc}",
                "data": [],
            }

    async def _instrument_status(self, event: dict[str, Any], station_code: str, window: dict[str, Any], *, pilot=False) -> dict[str, Any]:
        """先查询仪器告警；回看七天以覆盖跨小时、跨日尚未恢复的告警。"""
        start = datetime.fromisoformat(window["hour"]["start"])
        end = datetime.fromisoformat(window["hour"]["end"])
        lookback = (start - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        alarm_result = await self.legacy_adapter.instrument_alarm_logs(
            station_code=station_code, start_time=lookback, end_time=window["hour"]["end"],
        )
        gate = {"available": alarm_result.get("success") is True,
                "query_start": lookback, "query_end": window["hour"]["end"], "lookback_days": 7,
                "rule": "700 < subCatalog < 800，告警与事件整点窗口重叠"}
        if not gate["available"]:
            return {"success": False, "status": "failed", "record_count": 0, "data": [], "gate": gate,
                    "summary": "仪器告警查询失败，无法判定是否需要抓取状态数据。", "metadata": alarm_result.get("metadata", {})}
        event_type = str(event.get("ai_event_type") or event.get("event_type") or "").strip()
        initial_event_type = str(event.get("initial_event_name") or event.get("event_name") or "").strip()
        suspected_instrument_fault = "疑似仪器故障" in {event_type, initial_event_type}
        from app.services.jiangsu_fault_reason_graph.flow_pilot import alarm_hour
        flow_end = alarm_hour(event) if pilot else None
        if flow_end is not None and start <= flow_end <= end:
            suspected_instrument_fault = True
        else:
            flow_end = None
        targets = _target_pollutants(event, default_all=not suspected_instrument_fault)
        if flow_end is not None and "PM10" not in targets:
            targets.append("PM10")
        matched = []
        alarm_pollutants = set()
        def parse_time(value):
            if not value:
                return None
            try:
                parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                if parsed.tzinfo:
                    parsed = parsed.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
                return parsed
            except ValueError:
                return None
        for row in alarm_result.get("data") or []:
            try:
                code = int(row.get("subCatalog", row.get("SubCatalog", 0)))
            except (ValueError, TypeError):
                continue
            if not 700 < code < 800:
                continue
            began = parse_time(row.get("lauchTime", row.get("LauchTime")))
            resumed = parse_time(row.get("resumeTime", row.get("ResumeTime")))
            if began is None:
                return {"success": False, "status": "failed", "record_count": 0, "data": [], "gate": gate,
                        "summary": "仪器告警发生时间无效，无法判定是否需要抓取状态数据。"}
            if began > end or (resumed and resumed.year > 1900 and resumed < start):
                continue
            alarm_targets = _target_pollutants({"alarm_content": " ".join(str(row.get(k) or "") for k in (
                "source", "Source", "descriptionDE", "DescriptionDE",
            ))})
            if not set(targets).intersection(alarm_targets):
                continue
            alarm_pollutants.update(set(targets).intersection(alarm_targets))
            matched.append(row)
        query_targets = [name for name in targets if name in alarm_pollutants]
        if suspected_instrument_fault and not matched:
            query_targets = targets
        gate.update(
            alarm_count=len(matched),
            alarms=matched,
            pollutants=query_targets,
            fallback_reason=("疑似仪器故障：无匹配仪器告警，按已知目标污染物补查状态" if suspected_instrument_fault and not matched else None),
        )
        if not query_targets:
            reason = (
                "疑似仪器故障但无法从事件线索可靠确定目标污染物，未执行无范围仪器查询。"
                if suspected_instrument_fault else "未确定目标污染物，未抓取仪器状态。"
            )
            return {"success": True, "status": "skipped", "summary": reason,
                    "record_count": 0, "data": [], "gate": gate}
        if not matched and not suspected_instrument_fault:
            return {"success": True, "status": "skipped", "summary": "事件时段未命中目标污染物的仪器告警，未抓取仪器状态。",
                    "record_count": 0, "data": [], "gate": gate}
        query_start = window["hour"]["start"]
        if flow_end is not None and "PM10" in query_targets:
            query_start = min(query_start, _format_time(flow_end - timedelta(hours=1)))
            gate["status_query_start"] = query_start
        result = await self.legacy_adapter.instrument_status(
            station_code=station_code, start_time=query_start, end_time=window["hour"]["end"],
            pollutant_codes=_instrument_pollutant_codes(query_targets),
        )
        result["gate"] = gate
        raw_record_count = result.get("record_count")
        original_data = result.get("data")
        result["data"] = _project_instrument_status(original_data)
        projected = result["data"] if isinstance(result["data"], dict) else {}
        if flow_end is not None and result.get("success") is True and isinstance(original_data, dict):
            from app.services.jiangsu_fault_reason_graph.flow_pilot import flow_window
            projected["flow_window"] = flow_window(original_data.get("five_minute"), flow_end, station_code)
            projected["note"] = "flow_window 单列五分钟原始值及标记，series 仅含异常标记点。"
        abnormal_count = int(projected.get("abnormal_count") or 0)
        result["status"] = result.get("status") or ("success" if raw_record_count else "empty")
        if result.get("success") is True:
            result["summary"] = (
                f"仪器状态查询完成：返回 {raw_record_count or 0} 条原始点，覆盖 {projected.get('parameter_count', 0)} 个参数；"
                f"发现 {abnormal_count} 个带有效时间的非 N 标记异常点。"
                if abnormal_count else
                f"仪器状态查询成功：返回 {raw_record_count or 0} 条原始点，覆盖 {projected.get('parameter_count', 0)} 个参数，"
                "本次范围内未发现带有效时间的非 N 标记异常点；不代表整台仪器正常。"
            )
        metadata = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
        metadata["projection"] = INSTRUMENT_STATUS_PROJECTION
        metadata["raw_record_count"] = raw_record_count
        metadata["parameter_count"] = projected.get("parameter_count", 0)
        metadata["abnormal_count"] = abnormal_count
        result["metadata"] = metadata
        return result

    async def _environment(
        self,
        event: dict[str, Any],
        station_code: str,
        window: dict[str, Any],
        gate: Awaitable[dict[str, Any]],
    ) -> dict[str, Any]:
        """动环历史按门控抓取：站房设备告警日志出现动环类告警才查询。"""
        try:
            alarm_result = await gate
        except Exception as exc:  # noqa: BLE001
            return {
                "success": False,
                "status": "failed",
                "summary": f"动环告警判定失败：{exc}",
                "record_count": 0,
                "data": [],
            }
        if not isinstance(alarm_result, dict) or alarm_result.get("success") is not True:
            reason = alarm_result.get("summary") if isinstance(alarm_result, dict) else None
            return {
                "success": False,
                "status": "failed",
                "summary": "站房设备告警日志不可用，无法判定是否存在动环类告警，动环历史未抓取。",
                "record_count": 0,
                "data": [],
                "gate": {"available": False, "reason": reason},
            }
        env_alarms = _power_environment_alarms(alarm_result)
        if not env_alarms:
            return {
                "success": True,
                "status": "skipped",
                "summary": "站房查询窗口内未命中动环（动力环境）类告警，未抓取动环历史。",
                "record_count": 0,
                "data": [],
                "gate": {"environment_alarm_count": 0, "query_time_range": _dict(alarm_result.get("metadata")).get("time_range")},
            }
        result = await self._safe(
            "站房动环",
            self.environment_tool.execute(
                station_code=station_code,
                unique_code=event.get("unique_code"),
                start_time=window["hour"]["start"],
                end_time=window["hour"]["end"],
                time_type="h",
            ),
        )
        result["gate"] = {
            "environment_alarm_count": len(env_alarms),
            "query_time_range": _dict(alarm_result.get("metadata")).get("time_range"),
            "alarms": _compact(env_alarms),
        }
        return _project_environment_result(result)

    async def _video(
        self,
        station_code: str,
        window: dict[str, Any],
        *,
        event_window: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """安防告警按事件自然日读取源库 VDO_Alarm，并预缓存最相关的抓拍图片。"""
        day_window = window["day"]
        try:
            result = await self.security_alarm_source.fetch_window(
                station_code=station_code,
                start_time=day_window["start"],
                end_time=day_window["end"],
                limit=VIDEO_MAX_RECORDS,
            )
        except SecurityAlarmSourceUnavailable as exc:
            return {
                "success": False,
                "status": "unavailable",
                "summary": f"安防告警源不可用：{exc}",
                "record_count": 0,
                "data": [],
            }
        except Exception as exc:  # noqa: BLE001 - keep query failures visible as a gap
            return {
                "success": False,
                "status": "failed",
                "summary": f"安防告警查询失败：{exc}",
                "record_count": 0,
                "data": [],
            }
        raw_rows = result.get("rows") if isinstance(result, dict) else []
        rows: list[dict[str, Any]] = []
        image_candidates: list[tuple[int, dict[str, Any], str]] = []
        for raw in raw_rows if isinstance(raw_rows, list) else []:
            if not isinstance(raw, dict):
                continue
            row = {key: value for key, value in raw.items() if not str(key).startswith("_")}
            row["image_path"] = None
            rows.append(row)
            image_url = raw.get("_image_url")
            if row.get("image_available") and image_url:
                image_candidates.append((len(rows) - 1, row, str(image_url)))
        event_start = _parse_time((event_window or {}).get("start"))
        event_end = _parse_time((event_window or {}).get("end")) or event_start

        def relevance(item: tuple[int, dict[str, Any], str]) -> tuple[int, float, int]:
            index, row, _url = item
            captured = _parse_time(row.get("captured_at"))
            if captured is None or event_start is None:
                return (2, captured.timestamp() if captured is not None else 0.0, index)
            if captured < event_start:
                return (1, (event_start - captured).total_seconds(), index)
            if event_end is not None and captured > event_end:
                return (1, (captured - event_end).total_seconds(), index)
            return (0, (captured - event_start).total_seconds(), index)

        picked = sorted(image_candidates, key=relevance)[:VIDEO_MAX_PREFETCH_IMAGES]
        semaphore = asyncio.Semaphore(VIDEO_IMAGE_CONCURRENCY)

        async def prefetch(item: tuple[int, dict[str, Any], str]) -> None:
            _index, row, image_url = item
            alarm_id = row.get("alarm_id") or row.get("id")
            if alarm_id in (None, ""):
                return
            try:
                async with semaphore:
                    path = await self.security_alarm_source.ensure_image(
                        int(alarm_id), image_url=image_url
                    )
                row["image_path"] = format_agent_path(path)
            except Exception:  # noqa: BLE001 - one snapshot failure must not drop alarm rows
                row["image_path"] = None

        if picked:
            await asyncio.gather(*(prefetch(item) for item in picked))
        image_count = sum(1 for row in rows if row.get("image_available"))
        prefetched = sum(1 for row in rows if row.get("image_path"))
        truncated = bool(result.get("truncated")) if isinstance(result, dict) else False
        event_type_counts: dict[str, int] = {}
        for row in rows:
            label = str(row.get("event_type_label") or row.get("event_type") or "安防告警")
            event_type_counts[label] = event_type_counts.get(label, 0) + 1
        summary = (
            f"安防告警查询完成（事件自然日）：{len(rows)} 条"
            + ("（达到条数上限，已截断）" if truncated else "")
            + f"，其中 {image_count} 条有抓拍图片，已预缓存 {prefetched} 张。"
            if rows
            else "安防告警查询完成（事件自然日）：时间窗口内无安防告警记录。"
        )
        return {
            "success": True,
            "status": "success" if rows else "empty",
            "summary": summary,
            "metadata": {
                "time_range": [day_window["start"], day_window["end"]],
                "window_scope": "事件自然日（当天）",
                "station_code": station_code,
                "source_table": "opa_product_data.dbo.VDO_Alarm",
                "record_limit": VIDEO_MAX_RECORDS,
                "truncated": truncated,
                "image_count": image_count,
                "prefetched_image_count": prefetched,
                "event_type_counts": event_type_counts,
                "note": "AlarmEndTime 全空，无处理状态列；设备名称来自 VDO_Equipment，未包含其敏感连接字段。",
            },
            "record_count": len(rows),
            "truncated": truncated,
            "data": rows,
        }

    async def _resolve_city(self, station_code: str) -> str:
        """上游告警行可能不带城市名；从站点目录按站点编码补齐，供气象与区域对比使用。"""
        try:
            directory = await self.station_data_tool.fetch_station_directory()
        except Exception:  # noqa: BLE001 - 城市补齐失败不阻塞其余证据源
            return ""
        for row in directory:
            if isinstance(row, dict) and str(row.get("stationCode") or "").strip() == station_code:
                return str(row.get("cityName") or "").strip()
        return ""

    async def fetch(
        self, event: dict[str, Any], *, config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        station_code = str(event.get("site_id") or "").strip()
        windows = self._windows(event, config)
        profile = _profile(event)
        target_pollutants = _target_pollutants(event)
        collected_at = datetime.now().astimezone()
        day_window = windows["day"]
        package: dict[str, Any] = {
            "schema_version": EVIDENCE_SCHEMA,
            "package_version": 2,
            "event_id": event.get("event_id"),
            "event_context": {
                "site_id": event.get("site_id"),
                "site_name": event.get("site_name"),
                "event_type": event.get("event_type"),
                "primary_clue_tag": event.get("primary_clue_tag"),
                "source_alarm_id": event.get("source_alarm_id"),
            },
            "collected_at": collected_at.isoformat(),
            "profile": profile,
            "time_windows": windows,
            "collection_policy": {
                "monitoring_data_type": 0,
                "monitoring_station_type": "全部",
                "hour_window_scope": "事件起止时间所在整点小时区间",
                "day_window_scope": "事件发生至跟踪日" if event.get("tracking_since") else "事件自然日（当天）",
                "instrument_target_pollutants": target_pollutants,
                "instrument_gated_by": "目标污染物仪器告警（700 < subCatalog < 800）",
                "instrument_alarm_lookback_days": 7,
                "environment_gated_by": "站房查询窗口内的全部过滤后诊断明细中命中的动环类告警",
                "station_alarm_time_range": [windows["station_alarm"]["start"], windows["station_alarm"]["end"]],
                "acquisition_alarm_time_range": [day_window["start"], day_window["end"]],
                "qc_severe_only": True,
                "compliance_scope": "event_natural_day",
                "video_window_scope": "事件自然日（当天）",
                "video_source_table": "opa_product_data.dbo.VDO_Alarm",
                "video_max_records": VIDEO_MAX_RECORDS,
                "video_max_prefetch_images": VIDEO_MAX_PREFETCH_IMAGES,
                "max_inline_records": MAX_INLINE_RECORDS,
            },
            "sources": {},
            "gaps": [],
        }
        if not station_code:
            package["status"] = "failed"
            package["gaps"].append(
                {"source": "station", "status": "failed", "reason": "事件缺少站点编码。"}
            )
            package["gaps"].append(
                {"source": "video", "status": "unavailable", "reason": "事件缺少站点编码，未查询安防告警。"}
            )
            return package

        hour_window = windows["hour"]
        # 上游告警常缺城市名，先补齐再抓气象/区域对比。
        if not str(event.get("city_name") or "").strip():
            resolved_city = await self._resolve_city(station_code)
            if resolved_city:
                event = {**event, "city_name": resolved_city}
        sources: dict[str, Awaitable[Any]] = {}
        fetch_set = set(profile["fetch"])
        station_alarm_task: Awaitable[dict[str, Any]] | None = None
        if "station_alarm" in fetch_set or "environment" in fetch_set:
            # 站房 ODS 取本轮固定的滚动 24 小时窗口；数采仍按事件自然日窗口查询。
            station_alarm_task = asyncio.ensure_future(
                self._safe(
                    "站房告警", self.station_alarm_tool.execute(
                        station_codes=[station_code],
                        start_time=windows["station_alarm"]["start"],
                        end_time=windows["station_alarm"]["end"],
                    )
                )
            )
            if "station_alarm" in fetch_set:

                async def station_alarm_source() -> dict[str, Any]:
                    return _package_station_alarm_result(await station_alarm_task)

                sources["station_alarm"] = station_alarm_source()
        if "monitoring" in fetch_set:
            sources["monitoring"] = self._monitoring(station_code, windows)
        if "acquisition_alarm" in fetch_set:
            sources["acquisition_alarm"] = self.legacy_adapter.acquisition_alarms(
                station_code=station_code,
                start_time=day_window["start"],
                end_time=day_window["end"],
            )
        if "instrument_status" in fetch_set:
            from app.services.jiangsu_fault_reason_graph.flow_pilot import PILOT
            from app.services.jiangsu_fault_reason_graph.shadow import ShadowSettings
            settings = ShadowSettings.from_config(config or {})
            sources["instrument_status"] = self._instrument_status(
                event, station_code, windows, pilot=settings.enabled and settings.asset == PILOT)
        if "environment" in fetch_set:
            sources["environment"] = self._environment(
                event,
                station_code,
                windows,
                station_alarm_task
                or asyncio.ensure_future(
                    self._safe(
                        "站房告警", self.station_alarm_tool.execute(
                            station_codes=[station_code],
                            start_time=windows["station_alarm"]["start"],
                            end_time=windows["station_alarm"]["end"],
                        )
                    )
                ),
            )
        if "compliance" in fetch_set:
            sources["compliance"] = self._compliance(station_code, day_window)
        if "qc_history" in fetch_set:

            async def qc_history() -> dict[str, Any]:
                result = await self._safe(
                    "质控历史",
                    self.qc_history_tool.execute(
                        station_codes=[station_code],
                        start_time=day_window["start"],
                        end_time=day_window["end"],
                    ),
                )
                return _qc_severe_only(result)

            sources["qc_history"] = qc_history()
        if "comparison" in fetch_set:
            sources["comparison"] = self._comparison(event, station_code, windows, as_of=collected_at)
        if "weather" in fetch_set:
            sources["weather"] = self._safe(
                "城市气象",
                self.weather_fetcher(
                    city_name=event.get("city_name"),
                    start_time=day_window["start"],
                    end_time=day_window["end"],
                ),
            )
        if "door" in fetch_set:
            sources["door"] = self.legacy_adapter.door_records(
                station_code=station_code,
                start_time=day_window["start"],
                end_time=day_window["end"],
            )
        if "video" in fetch_set:
            sources["video"] = self._video(
                station_code, windows, event_window=windows["event"]
            )

        results = await asyncio.gather(*sources.values(), return_exceptions=True)
        for name, result in zip(sources, results, strict=True):
            package["sources"][name] = (
                result if isinstance(result, dict) else _compact_result(result)
            )
            if not package["sources"][name].get("success", False) or package["sources"][name].get("status") == "partial":
                package["gaps"].append(
                    {
                        "source": name,
                        "status": package["sources"][name].get("status", "failed"),
                        "reason": package["sources"][name].get("summary") or "未返回有效证据",
                    }
                )
        if "station_alarm" in sources and "acquisition_alarm" in sources:
            comparison = _merge_alarm_sources(package["sources"]["station_alarm"],
                                              package["sources"]["acquisition_alarm"], windows["hour"])
            comparison.pop("records")  # 原文保留在各自的来源页，不再次复制。
            package["alarm_comparison"] = comparison
        package["source_alarm"] = _compact(event.get("evidence", {}).get("alarm"))
        merged_alarms = event.get("evidence", {}).get("alarms")
        if isinstance(merged_alarms, list) and merged_alarms:
            package["source_alarms"] = _compact(merged_alarms)
        package["required_sources"] = list(profile["fetch"])
        package["source_status"] = {
            name: value.get("status", "failed") for name, value in package["sources"].items()
        }
        package["missing_sources"] = [
            name for name in profile["fetch"] if name not in package["sources"]
        ]
        package["status"] = "partial" if package["gaps"] else "success"
        package["collection_notes"] = [
            "监测数据同时保留小时值和五分钟标识，标识字典见 monitoring.mark_dictionary。不同粒度分别取数，不推断缺失标识。",
            "小时监测数据、门禁记录、安防告警、城市气象、区域对比、数采报警、合规工单、质控记录均按事件自然日（当天）抓取。",
            "仪器状态、动环历史按事件起止时间所在整点小时区间抓取（合并桶即首末线索所在小时之间）。",
            "仪器状态仅在事件窗口命中目标污染物仪器告警时抓取；告警回看七天并按恢复时间判断重叠，查询失败不视为无告警。",
            "动环历史仅在站房设备告警日志出现动环（动力环境）类告警时抓取。",
            "动环历史统一取自本地同步分片表（jiangsu_ods.integrated_h_<年>_<站>，小时级增量同步），"
            "覆盖启用省控站中 100 个有分片站点的小时分片 11 项动环指标（3072A、7099A 无分片，非省控站总数），数据截至最近一次同步整点；"
            "30 秒曲线与分片未覆盖项（钢瓶压力/烟感/水浸等）不在证据包内，分片缺失时记录为 failed gap。",
            "质控操作记录仅保留严重告警类型（不合格/超差等非合格结果）。",
            "站房告警按 time_windows.station_alarm 查询，数采报警按 time_windows.day 查询；两个实际范围分别记录，不假定同窗或逐条同源。站房保留过滤后的全部诊断明细，动环门控使用全部匹配行。",
            "平台告警源已移除：原 ALMsummary 仓储无平台 API 可查。",
            "合规工单按事件涉及自然日查询，用于判断同站点同日操作是否能够解释异常线索。",
            "区域对比按同区县省控站点取原始记录；全市其余省控站点仅计算事件窗口均值与差值，不落原始记录。",
            "安防告警按事件自然日从运维源库 opa_product_data.dbo.VDO_Alarm 抓取（站点编码+AlarmTime，最多 500 条）；"
            "设备名称经 VDO_Equipment.indexCode 关联；AlarmEndTime 全空、无处理状态列，处理字段仅少量行有值；"
            "抓拍图片预缓存最相关的前 20 张到数据注册表（image_path），其余有图告警由页面按 alarm_id 按需获取；"
            "FaceStrange/BehavioralAnalysis 是安防告警类型，不是雾炮喷淋/人员进入采样区等视频行为标签；无记录、失败或未配置分别记为 empty/failed/unavailable。",
        ]
        return _json_safe(package)

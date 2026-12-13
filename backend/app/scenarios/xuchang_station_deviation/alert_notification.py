"""Station-alert notification for Xuchang Scenario 1.

推送文案默认由 LLM 依据证据包生成 1~2 段精简总结（参考乡镇小时高值提醒），
有质控关联才写质控，无则不写；LLM 失败时回退到确定性 6 条目紧凑格式兜底。
微信群 RPA 对以【开头的文案不叠加全局前缀，故标题固定为【浓度告警】。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from app.scheduled_tasks.event_delivery import EventTaskDelivery
from app.scheduled_tasks.event_output import BroadcastPayload, EventTaskOutput
from app.scenarios.xuchang_station_deviation.wechat_push_queue import (
    enqueue_station_alert_wechat_message,
)
from app.utils.path_config import resolve_agent_path

logger = structlog.get_logger()

POLLUTANT_UNITS = {"CO": "毫克/立方米"}
DEFAULT_UNIT = "微克/立方米"

TZ_SHANGHAI = ZoneInfo("Asia/Shanghai")

# 16 方位（主方位在前、偏转在后），与推送文案「西北偏西风」口径一致。
WIND_BEARINGS = (
    "北", "东北偏北", "东北", "东北偏东", "东", "东南偏东", "东南", "东南偏南",
    "南", "西南偏南", "西南", "西南偏西", "西", "西北偏西", "西北", "西北偏北",
)


def _wind_bearing(degrees: Any) -> str:
    try:
        value = float(degrees)
    except (TypeError, ValueError):
        return "未知方向"
    return WIND_BEARINGS[int(((value % 360) + 11.25) // 22.5) % 16]


def _unit(pollutant: str) -> str:
    return POLLUTANT_UNITS.get(pollutant, DEFAULT_UNIT)


def _dec(value: Any, digits: int = 1) -> str:
    """定点小数格式化（保留尾零，如 40.0）；缺测/NaN 返回「缺测」。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "缺测"
    if number != number:  # NaN
        return "缺测"
    return f"{number:.{digits}f}"


def _fmt_time_cn(value: Any) -> str:
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return str(value or "未知时间")
    if moment.tzinfo is not None:
        moment = moment.astimezone(TZ_SHANGHAI)
    return moment.strftime("%Y年%m月%d日%H:%M")


def _parse_moment(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _station_name(alert: dict[str, Any], override: str | None = None) -> str:
    name = str(override or alert.get("station_name") or alert.get("station_id") or "未知站点")
    if alert.get("is_upgrade"):
        name = f"【升级】{name}"
    elif alert.get("is_renotify"):
        name = f"【持续】{name}"
    return name


def _deviation_fact(alert: dict[str, Any], name: str, unit: str) -> str:
    """站点离群事实句：实测、周边站均值、绝对偏差、相对偏差。"""
    parts = [f"{name}实测{_dec(alert.get('station_value'))}{unit}"]
    peer_mean = alert.get("peer_mean")
    if peer_mean is not None:
        count = _dec(alert.get("peer_station_count"), 0)
        label = f"周边{count}站均值" if count and count != "0" else "周边站均值"
        parts.append(f"{label}{_dec(peer_mean)}")
    if alert.get("absolute_delta") is not None:
        parts.append(f"绝对偏差{_dec(alert.get('absolute_delta'))}")
    if alert.get("deviation_percent") is not None:
        parts.append(f"相对偏差{_dec(alert.get('deviation_percent'))}%")
    return "，".join(parts)


def _rise_fact(alert: dict[str, Any], name: str, unit: str) -> str:
    """连续抬升事实句：实测、窗口抬升过程、累计抬升。"""
    parts = [f"{name}实测{_dec(alert.get('station_value'))}{unit}"]
    window = alert.get("rise_window_values") or []
    if window:
        if str(alert.get("measurement_granularity")) == "hour":
            count = alert.get("rise_count") or len(window) - 1
            parts.append(
                f"从{_dec(window[0])}连续{count}个小时节抬升至{_dec(window[-1])}"
            )
        else:
            parts.append(
                f"30分钟内从{_dec(window[0])}连续6个5分钟节抬升至{_dec(window[-1])}"
            )
    total_abs = alert.get("total_rise_abs")
    if total_abs is not None:
        sentence = f"累计抬升{_dec(total_abs)}"
        total_rate = alert.get("total_rise_rate")
        if total_rate is not None:
            sentence += f"（累计涨幅{_dec(float(total_rate) * 100)}%）"
        parts.append(sentence)
    return "，".join(parts)


def _sudden_fact(alert: dict[str, Any], name: str, unit: str) -> str:
    """单点突升事实句：实测、较近段基线抬升、触发阈值。"""
    detail = alert.get("detail") or {}
    parts = [f"{name}实测{_dec(alert.get('station_value'))}{unit}"]
    if detail.get("baseline") is not None:
        parts.append(f"较近段基线{_dec(detail.get('baseline'))}抬升{_dec(detail.get('delta'))}")
    if detail.get("threshold") is not None:
        parts.append(f"达到触发阈值{_dec(detail.get('threshold'))}")
    return "，".join(parts)


def _limit_fact(alert: dict[str, Any], name: str, unit: str) -> str:
    """限值突破事实句：实测、分档限值与触发口径。"""
    detail = alert.get("detail") or {}
    parts = [f"{name}实测{_dec(alert.get('station_value'))}{unit}"]
    threshold = detail.get("limit_threshold")
    if threshold is not None:
        bin_name = detail.get("limit_bin") or ""
        version = detail.get("limit_version") or "现行限值"
        parts.append(f"超{bin_name}档限值{_dec(threshold)}（{version}）")
    trigger = detail.get("trigger")
    if trigger:
        parts.append(str(trigger))
    return "，".join(parts)


def _multi_station_fact(alert: dict[str, Any], name: str, unit: str) -> str:
    """多站同步抬升事实句：主站事实 + 路径与覆盖说明（其余站由区域清单句渲染）。"""
    detail = alert.get("detail") or {}
    involved = detail.get("involved_stations") or []
    path = str(detail.get("path") or "co_rise")
    primary = next(
        (item for item in involved if str(item.get("station_id")) == str(alert.get("station_id"))),
        None,
    )
    parts = [f"{name}实测{_dec(alert.get('station_value'))}{unit}"]
    if primary is not None:
        if path in {"co_rise", "regional_trend"} and primary.get("baseline") is not None:
            parts.append(f"较基线{_dec(primary.get('baseline'))}抬升{_dec(primary.get('rise'))}")
        elif primary.get("peer_mean") is not None:
            parts.append(f"周边站均值{_dec(primary.get('peer_mean'))}，偏高{_dec(primary.get('delta'))}")
    if path == "regional_trend":
        hold = int(detail.get("trend_hold_slots") or 1)
        scope = "本小时同步抬升" if hold == 1 else f"连续{hold}个周期上升"
        parts.append(f"{scope}，共{len(involved)}站持续上升")
    else:
        parts.append(f"共{len(involved)}站{'同步抬升' if path == 'co_rise' else '一致偏高'}")
    parts.append("已覆盖涉事站点单站告警")
    return "，".join(parts)


def _alert_fact_sentence(alert: dict[str, Any]) -> str:
    """按 rule 类型选择事实句式；区域合并站清单由调用方另行追加。"""
    rule_type = str(alert.get("rule_type") or "")
    rule = str(alert.get("rule") or "")
    unit = _unit(str(alert.get("target_pollutant")))
    name = _station_name(alert)
    if rule_type == "multi_station_rise":
        return _multi_station_fact(alert, name, unit)
    if rule_type == "continuous_rise" or rule.startswith("six_consecutive"):
        return _rise_fact(alert, name, unit)
    if rule_type == "sudden_rise":
        return _sudden_fact(alert, name, unit)
    if rule_type == "limit_breach":
        return _limit_fact(alert, name, unit)
    return _deviation_fact(alert, name, unit)


def _region_station_facts(alert: dict[str, Any]) -> list[str]:
    """区域合并站逐站事实句（DS 合并站带基线抬升信息，CL 仅带实测值）。"""
    stations = (alert.get("detail") or {}).get("region_stations") or []
    unit = _unit(str(alert.get("target_pollutant")))
    facts: list[str] = []
    for item in stations:
        name = str(item.get("station_name") or item.get("station_id") or "未知站点")
        parts = [f"{name}实测{_dec(item.get('station_value'))}{unit}"]
        if item.get("baseline") is not None:
            rise = item.get("rise") if "rise" in item else item.get("delta")
            parts.append(f"较近段基线{_dec(item.get('baseline'))}抬升{_dec(rise)}")
        facts.append("，".join(parts))
    return facts


def _meteorology_clause(evidence: dict[str, Any], occurred_at: str) -> str:
    """取告警时刻前最近一条气象整点观测，缺测项省略。"""
    weather = evidence.get("observed_meteorology") or {}
    if weather.get("status") != "success":
        return "暂无可用气象观测"
    records = weather.get("station_hour_records") or []
    reference = _parse_moment(occurred_at)
    candidates = [
        (moment, record)
        for record in records
        if (moment := _parse_moment(record.get("time"))) is not None
        and (reference is None or moment <= reference)
    ]
    if not candidates:
        return "暂无可用气象观测"
    _, latest = max(candidates, key=lambda item: item[0])
    parts: list[str] = []
    if latest.get("temperature_2m") is not None:
        parts.append(f"温度{_dec(latest.get('temperature_2m'))}℃")
    if latest.get("relative_humidity_2m") is not None:
        parts.append(f"相对湿度{_dec(latest.get('relative_humidity_2m'), 0)}%")
    if latest.get("wind_direction_10m") is not None:
        parts.append(f"{_wind_bearing(latest.get('wind_direction_10m'))}风")
    if latest.get("wind_speed_10m") is not None:
        parts.append(f"风速{_dec(latest.get('wind_speed_10m'))}米/秒")
    return "，".join(parts) if parts else "暂无可用气象观测"


_POLLUTANT_MARK_FIELDS = {"PM2.5": "pm25_mark", "O3": "o3_mark", "NOX": "no2_mark"}


def _pollutant_mark_field(pollutant: str) -> str:
    return _POLLUTANT_MARK_FIELDS.get(pollutant) or f"{pollutant.lower()}_mark"


def _qc_record_in_alert_window(record: dict[str, Any], occurred_at: Any) -> bool:
    """分钟标记限告警时刻前 1 小时，小时标记限告警小时及前一小时。"""
    occurred = _parse_moment(occurred_at)
    moment = _parse_moment(record.get("time"))
    if occurred is None or moment is None:
        return False
    if occurred.tzinfo is None:
        occurred = occurred.replace(tzinfo=TZ_SHANGHAI)
    else:
        occurred = occurred.astimezone(TZ_SHANGHAI)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=TZ_SHANGHAI)
    else:
        moment = moment.astimezone(TZ_SHANGHAI)
    if record.get("source") == "hour":
        event_hour = occurred.replace(minute=0, second=0, microsecond=0)
        moment = moment.replace(minute=0, second=0, microsecond=0)
        elapsed = (event_hour - moment).total_seconds()
        return 0 <= elapsed <= 3600
    return 0 <= (occurred - moment).total_seconds() <= 3600


def _scoped_qc_records(alert: dict[str, Any], evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """质控关联按告警站点、因子和时段隔离；旧证据包也在渲染期收敛。"""
    station_id = str(alert.get("station_id") or "")
    mark_field = _pollutant_mark_field(str(alert.get("target_pollutant") or ""))
    context = evidence.get("air_quality_context") or {}
    qc = evidence.get("maintenance_qc_review") or context.get("maintenance_qc_review")
    records: list[dict[str, Any]] = list(qc.get("records") or []) if qc else []
    process = (evidence.get("computed_indicators") or {}).get("station_5min_process") or {}
    records.extend(process.get("marked_quality_records") or [])
    matched: list[dict[str, Any]] = []
    for record in records:
        if station_id and str(record.get("station_id") or "") != station_id:
            continue
        if not _qc_record_in_alert_window(record, alert.get("occurred_at")):
            continue
        marks = record.get("marks")
        if isinstance(marks, dict):
            if any(
                str(key) == mark_field and value not in (None, "")
                for key, value in marks.items()
            ):
                matched.append(record)
        elif record.get("mark") not in (None, ""):
            # marked_quality_records 在证据层已按告警因子过滤，站点匹配即可。
            matched.append(record)
    return matched


def _qc_hits(alerts: list[dict[str, Any]]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """逐告警项（站点×因子）隔离判断，只保留真正命中的质控标记记录。"""
    hits: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in alerts:
        alert = item.get("alert") or {}
        station = str(alert.get("station_name") or alert.get("station_id") or "未知站点")
        pollutant = str(alert.get("target_pollutant") or "未知因子")
        matched = _scoped_qc_records(alert, item.get("evidence") or {})
        if matched:
            hits.setdefault((station, pollutant), []).extend(matched)
    return hits


def _qc_clause(alerts: list[dict[str, Any]]) -> str:
    """第 6 条质控关联：命中才说明可能有影响。"""
    hits = _qc_hits(alerts)
    if not hits:
        return "告警站点及因子均无质控标记记录"
    parts: list[str] = []
    for (station, pollutant), records in hits.items():
        moments = [moment for moment in (_parse_moment(r.get("time")) for r in records) if moment]
        recent = f"（最近{max(moments).strftime('%m-%d %H:%M')}）" if moments else ""
        parts.append(f"{station}{pollutant}存在{len(records)}条质控标记记录{recent}")
    return f"{'；'.join(parts)}，相关时段数据可能受运维质控影响，须与污染事实区分"


def _traffic_clauses(alerts: list[dict[str, Any]]) -> list[str]:
    """NO2/CO 告警附告警前最近时隙路况；缺数/过期数据不输出本条目。"""
    clauses: list[str] = []
    seen: set[str] = set()
    for item in alerts:
        alert = item.get("alert") or {}
        if str(alert.get("target_pollutant") or "").upper() not in {"NO2", "CO"}:
            continue
        traffic = (item.get("evidence") or {}).get("traffic_context") or {}
        snapshots = traffic.get("snapshots") or []
        station_id = str(alert.get("station_id") or traffic.get("station_id") or "")
        if traffic.get("status") != "success" or not snapshots or station_id in seen:
            continue
        valid_snapshots = []
        occurred = _parse_moment(alert.get("occurred_at"))
        if occurred is None:
            continue
        for snapshot in snapshots:
            moment = _parse_moment(snapshot.get("slot_at"))
            if moment is None:
                continue
            age = (occurred - moment).total_seconds() / 60
            if 0 <= age <= 18:
                valid_snapshots.append((snapshot, moment, age))
        if not valid_snapshots:
            continue
        valid_snapshots.sort(key=lambda item: item[1], reverse=True)
        latest, moment, latest_age = valid_snapshots[0]
        seen.add(station_id)
        station = str(alert.get("station_name") or station_id or "未知站点")
        status = str(latest.get("evaluation_desc") or "路况未知")
        parts = [f"{station}周边1公里{status}"]
        congested = [
            (snapshot, slot) for snapshot, slot, age in valid_snapshots
            if (snapshot.get("congestion_section_count") or 0) > 0
            or snapshot.get("sections")
            or snapshot.get("evaluation_status") in (3, 4)
            or any(word in str(snapshot.get("evaluation_desc") or "") for word in ("拥堵", "缓行"))
        ]
        if len(valid_snapshots) > 1 and congested:
            first_slot = congested[-1][1]
            duration = round((moment - first_slot).total_seconds() / 60) + 6
            parts.append(f"告警前18分钟窗口内{len(congested)}个时隙有缓行/拥堵记录，本次记录持续约{duration}分钟")
        elif len(valid_snapshots) > 1:
            parts.append(f"告警前18分钟窗口内{len(valid_snapshots)}个时隙均未记录缓行/拥堵")
        sections = latest.get("sections") or []
        for section in sections[:3]:
            road = str(section.get("road_name") or "未知道路")
            details = []
            if section.get("speed_km_h") is not None:
                details.append(f"车速{_dec(section.get('speed_km_h'))}公里/小时")
            if section.get("congestion_distance_m") is not None:
                details.append(f"拥堵{_dec(section.get('congestion_distance_m'), 0)}米")
            if section.get("section_desc"):
                details.append(str(section.get("section_desc")))
            parts.append(road + ("（" + "、".join(details) + "）" if details else "存在拥堵路段"))
        if len(sections) > 3:
            parts.append(f"另有{len(sections) - 3}个拥堵路段")
        timestamp = moment.astimezone(TZ_SHANGHAI).strftime("%H:%M")
        age = round(latest_age)
        clauses.append(f"{timestamp}（较告警早{age}分钟）" + "；".join(parts))
    return clauses


def compose_station_alert_message(package: dict[str, Any]) -> str:
    """从证据包确定性渲染紧凑通报（微信 RPA/App 广播共用一份文案）。"""
    alerts = package.get("alerts") or []
    if not alerts:
        raise RuntimeError("证据包不含告警因子，无法生成通报")
    primary = alerts[0].get("alert") or {}
    first_evidence = alerts[0].get("evidence") or {}
    occurred_at = str(primary.get("occurred_at") or package.get("occurred_at") or "")

    primary_name = str(primary.get("station_name") or primary.get("station_id") or "未知站点")
    station_names = [primary_name]
    for item in alerts:
        detail = (item.get("alert") or {}).get("detail") or {}
        for entry in detail.get("region_stations") or []:
            name = str(entry.get("station_name") or entry.get("station_id") or "").strip()
            if name and name not in station_names:
                station_names.append(name)

    pollutants: list[str] = []
    for item in alerts:
        pollutant = str((item.get("alert") or {}).get("target_pollutant") or "").strip()
        if pollutant and pollutant not in pollutants:
            pollutants.append(pollutant)
    pollutant_line = "、".join(pollutants) or "未知因子"
    if str(primary.get("measurement_granularity")) == "hour":
        pollutant_line += "（小时数据）"

    facts: list[str] = []
    for item in alerts:
        alert = item.get("alert") or {}
        facts.append(_alert_fact_sentence(alert))
        facts.extend(_region_station_facts(alert))

    lines = [
        f"【浓度告警】1.告警站点：{'，'.join(station_names)}",
        f"2.告警时间：{_fmt_time_cn(occurred_at)}",
        f"3.污染指标：{pollutant_line}",
        f"4.告警情况：{'；'.join(facts)}",
        f"5.气象情况：{_meteorology_clause(first_evidence, occurred_at)}",
        f"6.质控关联：{_qc_clause(alerts)}",
    ]
    traffic_clauses = _traffic_clauses(alerts)
    if traffic_clauses:
        lines.append(f"7.周边路况（百度地图）：{'；'.join(traffic_clauses)}（反映道路拥堵而非直接车流量/排放量，仅作现场排查参考，不作为污染来源判定依据）")
    return "\n".join(lines)


def _compact_alert_item(alert: dict[str, Any]) -> dict[str, Any]:
    """收敛单个告警为概括性事实，避免把逐站“较基线抬升X”喂给 LLM。"""
    rule_type = str(alert.get("rule_type") or "")
    rule = str(alert.get("rule") or "")
    if not rule_type:
        if rule.startswith("six_consecutive"):
            rule_type = "continuous_rise"
        elif "multi_station" in rule or "synchronous" in rule:
            rule_type = "multi_station_rise"
        elif rule.startswith("relative_deviation") or rule.startswith("spatial_outlier"):
            rule_type = "spatial_outlier"
        elif alert.get("measurement_granularity") == "5min":
            rule_type = "sudden_rise"
        else:
            rule_type = "station_deviation"
    pollutant = str(alert.get("target_pollutant") or "")
    name = str(alert.get("station_name") or alert.get("station_id") or "未知站点")
    detail = alert.get("detail") or {}
    item: dict[str, Any] = {
        "station_name": name,
        "pollutant": pollutant,
        "unit": _unit(pollutant),
        "rule_type": rule_type,
        "air_quality_level": alert.get("air_quality_level"),
    }
    if alert.get("is_upgrade"):
        item["is_upgrade"] = True
    if alert.get("is_renotify"):
        item["is_renotify"] = True
    if rule_type == "multi_station_rise":
        involved = detail.get("involved_stations") or []
        records = [
            {
                "station_name": str(entry.get("station_name") or entry.get("station_id") or name),
                "station_value": entry.get("station_value"),
            }
            for entry in involved
        ] or [{"station_name": name, "station_value": alert.get("station_value")}]
        peak = max(records, key=lambda entry: float(entry.get("station_value") or 0))
        item.update({
            "involved_station_count": len(records),
            "involved_station_names": [entry["station_name"] for entry in records],
            "peak_station_name": peak["station_name"],
            "peak_station_value": _dec(peak.get("station_value")),
            "pattern": "一致偏高" if detail.get("path") == "co_deviation" else "同步抬升",
        })
    elif rule_type == "continuous_rise":
        window = alert.get("rise_window_values") or []
        if window:
            item.update({
                "rise_from": _dec(window[0]),
                "rise_to": _dec(window[-1]),
                "rise_slots": max(1, len(window) - 1),
            })
        if alert.get("total_rise_abs") is not None:
            item["rise_total"] = _dec(alert.get("total_rise_abs"))
    elif rule_type == "spatial_outlier":
        for key in ("peer_mean", "absolute_delta", "deviation_percent"):
            if alert.get(key) is not None:
                item[key] = _dec(alert.get(key))
    else:
        item["station_value"] = _dec(alert.get("station_value"))
        baseline, delta = detail.get("baseline"), detail.get("delta")
        if delta is not None:
            try:
                material = abs(float(delta)) >= abs(float(baseline or 0)) * 0.3
            except (TypeError, ValueError):
                material = True
            if material:
                item["delta"] = _dec(delta)
                if baseline is not None:
                    item["baseline"] = _dec(baseline)
    return item


def build_station_alert_evidence(package: dict[str, Any]) -> dict[str, Any]:
    """把证据包收敛成 LLM 可读的精简事实；无质控命中时不输出 qc 字段。"""
    alerts = package.get("alerts") or []
    if not alerts:
        raise RuntimeError("证据包不含告警因子，无法生成通报")
    primary = alerts[0].get("alert") or {}
    first_evidence = alerts[0].get("evidence") or {}
    occurred_at = str(primary.get("occurred_at") or package.get("occurred_at") or "")

    station_names = [str(primary.get("station_name") or primary.get("station_id") or "未知站点")]
    pollutants: list[str] = []
    alert_items: list[dict[str, Any]] = []
    for item in alerts:
        alert = item.get("alert") or {}
        compact = _compact_alert_item(alert)
        for name in compact.get("involved_station_names") or []:
            if name not in station_names:
                station_names.append(name)
        detail = alert.get("detail") or {}
        for entry in detail.get("region_stations") or []:
            name = str(entry.get("station_name") or entry.get("station_id") or "").strip()
            if name and name not in station_names:
                station_names.append(name)
        pollutant = compact["pollutant"]
        if pollutant and pollutant not in pollutants:
            pollutants.append(pollutant)
        alert_items.append(compact)

    evidence: dict[str, Any] = {
        "occurred_at": _fmt_time_cn(occurred_at),
        "granularity": "小时数据" if str(primary.get("measurement_granularity")) == "hour" else "5分钟数据",
        "station_names": station_names,
        "pollutants": pollutants,
        "alerts": alert_items,
        "meteorology": _meteorology_clause(first_evidence, occurred_at),
    }
    qc_hits = _qc_hits(alerts)
    if qc_hits:
        qc_records: list[dict[str, Any]] = []
        for (station, pollutant), records in qc_hits.items():
            moments = [moment for moment in (_parse_moment(r.get("time")) for r in records) if moment]
            qc_records.append({
                "station_name": station,
                "pollutant": pollutant,
                "record_count": len(records),
                "latest_time": max(moments).strftime("%m-%d %H:%M") if moments else None,
            })
        evidence["qc"] = qc_records
    traffic_clauses = _traffic_clauses(alerts)
    if traffic_clauses:
        evidence["traffic"] = traffic_clauses
    return evidence


async def render_station_alert_message(
    package: dict[str, Any], *, llm: Any | None = None
) -> str:
    """LLM 依据证据摘要生成 1~2 段精简提醒；无质控关联时不提及质控。"""
    if llm is None:
        from app.services.llm_service import llm_service
        llm = llm_service
    from app.scenarios.xuchang_pollution_cause.notification import _extract_response_text

    evidence = json.dumps(build_station_alert_evidence(package), ensure_ascii=False, indent=2)
    system = (
        "你是许昌市空气质量浓度告警通报编辑。证据包是唯一事实来源，不得补充、推断或修改任何数字或站名。"
        "请输出一条适合微信工作群的【浓度告警】，用一到两段话总结说明，全文约80至140个汉字，"
        "不要编号、列表、JSON或Markdown，首行以【浓度告警】开头。"
        "写法："
        "首先交代告警时间、涉及站点、污染物和主要事实，只写代表站（浓度最高或抬升最大）的实测值；"
        "多站同步抬升或一致偏高一律用“XX等N个站”概括，绝不逐站罗列，也不要写“各站较基线抬升X”这类逐站增量。"
        "只有抬升幅度显著（接近翻倍或明显跃升）时才写基线对比；轻微增量（如1.0、2.0微克/立方米）不要写具体数值，"
        "直接写“同步抬升”或“整体偏高”。"
        "随后用一句话带出气象情况（温度、风向、风速）；meteorology 为“暂无可用气象观测”时如实写明，不得编造。"
        "若证据包含 qc 字段，用一句话说明对应站点及因子存在质控标记记录、相关时段数据可能受运维质控影响、须与污染事实区分；"
        "若证据没有 qc 字段，绝对不要提及质控、质控标记或运维质控。"
        "若证据包含 traffic 字段，可一句话说明周边路况，并注明仅作现场排查参考、不作为污染来源判定依据；"
        "若没有 traffic 字段则完全不写路况。"
        "浓度单位以证据中 unit 为准，统一定点表达。"
        "结尾可用一句话提示重点排查上风向及站点周边污染源、从严管控工地及扬尘源、落实道路保洁抑尘。"
        "不要输出推理过程、证据包原文或与证据无关的内容。"
    )
    response = await llm.chat_anthropic(
        [{"role": "user", "content": f"请根据证据生成浓度告警提醒：\n```json\n{evidence}\n```"}],
        system=system,
        max_tokens=600,
    )
    message = llm.clean_thinking_tags(_extract_response_text(response)).strip()
    if not message:
        raise RuntimeError("LLM 未生成浓度告警提醒")
    if not message.startswith("【浓度告警】"):
        message = "【浓度告警】" + message
    return message


def compose_station_alert_fallback_message(package: dict[str, Any]) -> str:
    """兼容旧调用点：文案已收敛为单一确定性渲染器。"""
    return compose_station_alert_message(package)


def _collect_media(package: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for source in [package.get("dispatch_media") or []] + [
        (item.get("alert") or {}).get("dispatch_media")
        or (item.get("evidence") or {}).get("dispatch_media")
        or []
        for item in package.get("alerts") or []
    ]:
        for path in source:
            if path and path not in paths:
                paths.append(str(path))
    existing: list[str] = []
    for path in paths:
        try:
            if resolve_agent_path(path).is_file():
                existing.append(path)
        except (ValueError, OSError):
            continue
    return existing


def _load_package(path_value: str) -> dict[str, Any]:
    path = resolve_agent_path(path_value)
    return json.loads(Path(path).read_text(encoding="utf-8"))


async def run_station_alert_workflow(
    *,
    task: Any,
    execution: Any,
    event: Any,
    history_section: str | None = None,
    message_renderer: Any | None = None,
) -> dict[str, Any]:
    """Read the episode evidence package, render the notice and broadcast it."""
    payload = (event.payload if event is not None else {}) or {}
    package_path = str(payload.get("evidence_package_path") or "").strip()
    if not package_path:
        raise RuntimeError("事件 payload 缺少 evidence_package_path，工作流无法执行")

    package = await asyncio.to_thread(_load_package, package_path)
    renderer = message_renderer or render_station_alert_message
    try:
        message = await renderer(package)
    except Exception:
        logger.warning("xuchang_station_alert_llm_failed", exc_info=True)
        message = compose_station_alert_message(package)
    media = await asyncio.to_thread(_collect_media, package)

    # 微信群 RPA 推送：文案定稿即入队（含证据附图路径），先于现有投递；
    # 失败不影响 App/GeTui 主流程
    try:
        enqueued = enqueue_station_alert_wechat_message(
            package, message, media=media
        )
        if enqueued:
            logger.info("xuchang_wechat_push_enqueued", message_id=enqueued["id"])
    except Exception:
        logger.warning("xuchang_wechat_push_enqueue_failed", exc_info=True)

    output = EventTaskOutput(
        success=True,
        broadcast=BroadcastPayload(message=message, media=media),
    )
    delivery = EventTaskDelivery()
    recipients = await delivery.resolve_recipients(list(task.target_user_ids or []))
    if not recipients:
        raise RuntimeError("无可用社交接收对象，告警通报未投递")
    delivery_results = await delivery.deliver(
        task=task,
        event=event,
        execution=execution,
        output=output,
        recipients=recipients,
    )
    sent_count = sum(1 for row in delivery_results if row.get("sent"))
    pollutants = "、".join(
        str((item.get("alert") or {}).get("target_pollutant") or "未知因子")
        for item in package.get("alerts") or []
    )
    summary = (
        f"站点快速告警通报已生成并投递：{package.get('station_id', '')} "
        f"{package.get('station_name', '')}（{pollutants}），"
        f"接收对象{len(recipients)}个，投递成功{sent_count}个，附图{len(media)}张。"
    )
    if sent_count < len(recipients):
        raise RuntimeError(f"部分接收对象投递失败（{sent_count}/{len(recipients)}）")
    return {
        "summary": summary,
        "final_message": message,
        "data_ids": [],
        "tool_call_details": {
            "recipients": [row.get("user_id") for row in delivery_results],
            "media_count": len(media),
            "media": media,
            "evidence_package_path": package_path,
        },
    }

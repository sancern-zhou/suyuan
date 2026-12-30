"""江苏 5030i 单一流量报警。仅保留报警整点之前一小时的同型号读数。"""
import hashlib
import json
import math
import re
from datetime import datetime, timedelta, timezone

from .mapping import instrument_template_issue, parse_instrument_parameter_alarm

PILOT = "sharp5030i_flow_pilot.json"
VERSION = "sharp5030i-flow-1"
RELEASE_DIGEST = "6392ff30bd0dadec3e5ff3420b08ba9475f64d2e89fdce698c24c27fd0ff2fb0"
UNITS = {"采样流量": {"lpm", "l/min"}, "气路压差": {"kpa"}, "真空压力": {"kpa"},
         "斑点累积质量": {"ug/m3", "μg/m³", "μg/m3", "µg/m³"}}


def alarm_hour(event):
    tags = event.get("clue_tags")
    if not isinstance(tags, list) or len(tags) != 1 or not isinstance(tags[0], dict):
        return None
    tag = tags[0]
    parsed = parse_instrument_parameter_alarm(tag.get("tag_object"))
    if (tag.get("tag_name") != "仪器状态超上下限报警" or not parsed
            or (parsed.factor, parsed.device_model, parsed.parameter) != ("PM10", "TE-SHARP5030i", "采样流量")
            or parsed.unit.lower() not in UNITS["采样流量"] or instrument_template_issue(parsed)):
        return None
    try:
        end = datetime.fromisoformat(str(tag.get("tag_start_time")))
        if end.tzinfo:
            end = end.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
    except (ValueError, OverflowError):
        return None
    return end if end.year >= 2000 and not (end.minute or end.second or end.microsecond) else None


def slot(t, end):
    us = (end - t) // timedelta(microseconds=1)
    index, remainder = divmod(us, 300_000_000)
    return 11 - index if 0 <= index < 12 and not remainder else None


def compact_points(rows, end):
    points = {}
    for row in rows:
        try:
            t = datetime.fromisoformat(str(row.get("timePoint")))
            if t.tzinfo:
                t = t.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
            i = slot(t, end)
            value = float(str(row.get("moniterValue")))
        except (ValueError, OverflowError):
            continue
        if i is None or not math.isfinite(value):
            continue
        mark = str(row.get("mark") or "").strip()
        point = [value, mark if re.fullmatch("[A-Za-z0-9]{1,4}", mark) else "?"]
        series = points.setdefault(row["statusName"], [None] * 12)
        # 冲突点始终保留为缺失，即使后续再次遇到相同值。
        series[i] = point if series[i] is None or series[i] == point else False
    return {k: [v or None for v in series] for k, series in points.items() if any(series)}


def flow_window(rows, end, station):
    selected = []
    devices = set()
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or str(row.get("pollutantCode") or "").upper() != "PM10":
            continue
        if row.get("stationCode") and str(row["stationCode"]) != str(station):
            continue
        if (row.get("brand"), row.get("series")) != ("TE", "SHARP5030i"):
            continue
        if str(row.get("targetUnit") or "").strip().lower() not in UNITS.get(str(row.get("statusName")), ()):
            continue
        if row.get("deviceId"):
            devices.add(str(row["deviceId"]))
        selected.append(row)
    if len(devices) > 1:
        return {"end": end.isoformat(), "points": {}, "conflict": True}
    return {"end": end.isoformat(), "points": compact_points(selected, end)}


def assess(event, package):
    """只用派发快照，不联网。缺失参数不产生查询指令。"""
    end = alarm_hour(event)
    if end is None:
        return {"status": "outside_scope"}
    source = ((package or {}).get("sources") or {}).get("instrument_status") or {}
    if source.get("success") is not True or source.get("status") in ("failed", "skipped", "empty"):
        return {"status": source.get("status") or "unavailable"}
    data = source.get("data")
    window = data.get("flow_window") if isinstance(data, dict) else None
    if not isinstance(window, dict) or window.get("end") != end.isoformat():
        return {"status": "window_missing"}
    if window.get("conflict"):
        return {"status": "device_conflict"}
    points = window.get("points")
    if not isinstance(points, dict) or any(not isinstance(v, list) or len(v) != 12 for v in points.values()):
        return {"status": "invalid_window"}
    for key, series in points.items():
        if key not in UNITS:
            return {"status": "invalid_window"}
        for point in series:
            if point is None:
                continue
            if (not isinstance(point, list) or len(point) != 2 or type(point[0]) not in (float, int)
                    or not math.isfinite(point[0]) or not re.fullmatch(r"[A-Za-z0-9]{1,4}|[?]", str(point[1]))):
                return {"status": "invalid_window"}
    digest = hashlib.sha256(json.dumps(points, sort_keys=True).encode()).hexdigest()
    counts = {k: sum(v is not None for v in points[k]) for k in UNITS if k in points}
    overlap = {key: sum(a is not None and b is not None for a, b in zip(points.get("采样流量", []), values))
               for key, values in points.items()}
    n = counts.get("采样流量", 0)
    return {"status": "complete" if n == 12 else ("partial" if n else "flow_missing"),
            "counts": counts, "overlap": overlap, "end": window["end"], "digest": digest}


def pilot_text(audit, index, hits):
    """只使用检索命中且在本窗口有对应参数的机理，不下发现场操作清单。"""
    from .render import TITLE

    if audit["status"] not in ("complete", "partial") or audit["counts"]["采样流量"] < 2:
        return None
    counts = audit["overlap"]
    selected = []
    lines = [TITLE, "厂家手册｜对齐所附五分钟流量的变化和恢复时序。"]
    if "e.pmflow.spot_change" in hits:
        selected.append("e.pmflow.spot_change")
        lines.append(index.edges[selected[-1]].note.split("。")[0] + "。")
        if counts.get("斑点累积质量", 0) >= 2 and "e.spot_change.check_mass" in hits:
            selected.append("e.spot_change.check_mass")
            lines.append("核对同期质量复位，平台浓度与手册质量量纲不同。")
    if "e.sharp.measurement" in hits and (counts.get("气路压差") or counts.get("真空压力")):
        selected.append("e.sharp.measurement")
        lines.append(index.edges[selected[-1]].note.split("。")[0] + "。仅对照已有测点，同源信号合并看。")
    if "e.sharp.pump_path" in hits:
        selected.append("e.sharp.pump_path")
        lines.append("区分低流量和无流量。泵状态需独立证据，数据影响另查浓度与有效性。")
    audit["selected_edges"] = selected
    return "\n".join(lines) if selected else None


def evidence_fields(event, package, audit):
    """每项单独控制在可信入口上限内，缺点与实测零值分开。"""
    if not audit or audit.get("status") not in ("complete", "partial"):
        return {}
    if assess(event, package).get("digest") != audit.get("digest") or not audit.get("digest"):
        return {}
    rows = package["sources"]["instrument_status"]["data"]["flow_window"]["points"]
    fields = {"flow_period": f"北京时间截至{audit['end']}，前一小时左开右闭，依次12个五分钟点，值后为标记，缺为缺测。"}
    for name, unit in zip(UNITS, ("L/min", "kPa", "kPa", "μg/m³"), strict=True):
        if name not in rows:
            continue
        cells = ["缺" if v is None else f"{v[0]}{v[1]}" for v in rows[name]]
        text = ",".join(cells)
        if len(text) > 190:
            return {}
        fields[f"{name}({unit})"] = text
    return fields

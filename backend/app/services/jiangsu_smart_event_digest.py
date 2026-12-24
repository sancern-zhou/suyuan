"""江苏智能事件证据的确定性可读视图。原始 index 和来源数据始终是事实依据。"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import structlog

from app.services import jiangsu_smart_event_presence as presence
from app.utils.path_config import format_agent_path

logger = structlog.get_logger(__name__)

# 页面必须控制在 read_file 单条结果的预览预算内：实测 session_memory 的新鲜工具结果投影在
# 2000 字符处截断，超过就会附带“仅展示第 1-N 行，使用 offset=... 继续读取”续读提示，
# 模型（尤其 flash）会沿提示逐行/来回翻页空转。留 50 字符余量，单页不超过 1950 字符。
DIGEST_MAX_CHARS = 1990
PAGE_SUFFIX = ".txt"
ENTRY_NAME = "digest-00-index"
ENTRY_TITLE = "证据包导读"
SOURCE_TITLES = {
    "monitoring": "本站小时监测",
    "comparison": "区域对比与逐小时对齐",
    "instrument_status": "仪器状态量程与异常点",
    "environment": "站房动力环境历史",
    "acquisition_alarm": "数采诊断告警明细",
    "station_alarm": "站房设备告警统计",
    "weather": "城市气象小时序列",
    "compliance": "合规运维工单",
    "qc_history": "质控严重记录",
    "door": "门禁进出记录",
    "video": "安防告警记录（视频画面）",
}


def source_file_name(name: str) -> str:
    safe = re.sub(r"[^0-9A-Za-z_.-]", "_", str(name)) or "source"
    return f"{safe}.json"


def _dict(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _present(value):
    if isinstance(value, str):
        return bool(value.strip())
    return value is not None and value != [] and value != {}


# 只描述采集过程（调了哪个接口、什么时候查的），与研判无关；原文仍在来源文件里。
_PROVENANCE_KEYS = frozenset({
    "endpoint", "endpoints", "queried_at", "query", "filters", "page", "page_size", "fetch_all",
    "source", "query_mode", "defaults_applied", "order_type_default_applied", "review_finished",
    "total_count", "returned_records", "record_count",
})


def _slim(value):
    """递归去掉空值：它们不承载事实，只会把摘要撑大。"""
    if isinstance(value, dict):
        return {key: _slim(item) for key, item in value.items() if _present(item)}
    if isinstance(value, list):
        return [_slim(item) for item in value if _present(item)]
    return value


def _without_provenance(mapping):
    """只去掉 metadata 顶层的采集溯源字段；更深层里的 source 等是业务事实，保留。"""
    if not isinstance(mapping, dict):
        return mapping
    return {key: item for key, item in mapping.items() if key not in _PROVENANCE_KEYS}


def _cell(value):
    if not _present(value):
        return "—"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (list, dict)):
        value = json.dumps(_slim(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return str(value).replace("|", r"\|").replace("\r", r"\r").replace("\n", r"\n")


def _fields(mapping, keys):
    return "；".join(f"{key}={_cell(mapping[key])}" for key in keys if key in mapping)


def _table(headers, rows):
    """排版单元为 (跨页需重复的表头, 行)。过宽单行改用带字段名的明细。"""
    header = "|" + "|".join(headers) + "|\n|" + "---|" * len(headers)
    for row in rows:
        values = [_cell(value) for value in row]
        text = "|" + "|".join(values) + "|"
        if len(header) + len(text) > 1800:
            yield "；".join(f"{key}={value}" for key, value in zip(headers, values, strict=True))
        else:
            yield header, text


def _suffix(number):
    label = ""
    while number:
        number, digit = divmod(number - 1, 26)
        label = chr(97 + digit) + label
    return label


def _section(base, title, ref, lines):
    """按完整行分页。单个超长字段无损续行，首页和各续页均可定位到原文。"""
    prefix = f"# {title}\n> 原始数据：{ref}\n"
    # 文件名和页码留出空间，续页链接不参与正文预算。
    budget = DIGEST_MAX_CHARS - len(prefix) - len(base) - 80
    pages = []
    body = ""
    active = ""
    for line in lines:
        header, text = line if isinstance(line, tuple) else ("", line)
        if not text:
            continue
        for offset in range(0, len(text), 1800):
            part = text[offset:offset + 1800] + "\n"
            if offset:
                part = "（续）" + part
            start = (header + "\n" if header else "") if header != active else ""
            if body and len(body) + len(start) + len(part) > budget:
                pages.append(body)
                body = ""
                active = ""
                start = header + "\n" if header else ""
            body += start + part
            active = header
    if body:
        pages.append(body)
    names = [base if len(pages) == 1 or (base == ENTRY_NAME and i == 0)
             else f"{base}-{_suffix(i + 1)}" for i in range(len(pages))]
    for i, (name, page) in enumerate(zip(names, pages)):
        nav = f"> 第 {i + 1}/{len(pages)} 页" if len(pages) > 1 else ""
        if i + 1 < len(pages):
            nav += f"，仅缺关键事实时续见 {names[i + 1]}{PAGE_SUFFIX}，本页无变化勿重读"
        yield {"name": name, "title": title, "text": prefix + nav + "\n" + page}


# 仅展示源中实际出现的列。未识别的行/结构保留原字段，不能把它们误报为无记录。
_TIME = ("timePoint", "时间")
_STATION = (("stationCode", "站码"), ("stationName", "站名"))
_POLLUTANTS = (("pM10", "PM10"), ("pM2_5", "PM2.5"), ("sO2", "SO2"), ("nO2", "NO2"),
               ("no", "NO"), ("nOx", "NOX"), ("co", "CO"), ("o3", "O3"))
_WEATHER = (("temperature", "气温℃"), ("humidity", "湿度%"), ("pressure", "气压hPa"),
            ("windSpeed", "风速m/s"), ("windDirection", "风向°"), ("windDirect", "风向°"),
            ("rain", "降水mm"), ("precipitation", "降水"), ("rainFall", "rainFall"), ("visibility", "能见度"))
_ALARM = (("id", "ID"), ("alarmId", "告警标识"), ("lauchTime", "告警时间"), ("alarmTime", "告警时间"),
          ("lastDetectTime", "末次检测"), ("resumeTime", "恢复时间"), ("descriptionDE", "告警内容"),
          ("description", "告警内容"), ("criticalLevelStr", "级别"), ("alarmGrade", "级别"),
          ("source", "来源"), ("subCatalog", "分类码"), ("alarmType", "主类码"),
          ("processStatus", "处理状态"), ("processStatusStr", "处理状态"),
          ("warningStatus", "告警状态"), ("alarmStatus", "告警状态"))
_COLUMNS = {
    "station_alarm": _STATION + _ALARM,
    "acquisition_alarm": _STATION + _ALARM,
    "weather": (_TIME,) + _WEATHER,
    "compliance": (("workingOrderCode", "工单号"), ("id", "ID"), ("stationCodeStr", "站码"),
                   ("orderTypeStr", "类型"), ("orderCreateTypeStr", "创建方式"), ("ruleTypeName", "周期"),
                   ("orderStatusStr", "状态"), ("currentPointName", "当前节点"), ("workFlowStatusStr", "流程状态"),
                   ("createTime", "创建"), ("updateTime", "更新"), ("urgencyTypeStr", "紧急度"),
                   ("operationUnitName", "运维单位"), ("orderTitle", "标题"), ("orderContent", "内容"),
                   ("deviceInfo", "设备")),
    "qc_history": _STATION + (("id", "ID"), ("rId", "rId"), ("qcType", "质控类型"), ("poll", "污染物"),
                              ("qcResult", "结果"), ("relativeError", "相对误差"), ("tValue", "标准值"),
                              ("rValue", "实测值"), ("unit", "单位"), ("rStartStr", "开始"), ("rStart", "rStart"),
                              ("endTimeStr", "结束"), ("endTime", "endTime"), ("mrk", "标记"),
                              ("operationUnitName", "运维单位"), ("tStatusStr", "执行状态")),
    "door": (("personName", "姓名"), ("eventTime", "事件时间"), ("eventName", "事件名称"),
             ("eventType", "事件类型"), ("doorName", "门禁点"), ("devName", "设备"),
             ("inAndOutType", "进出标识"), ("receiveTime", "接收时间"), ("eventId", "事件ID")),
    "video": (("id", "ID"), ("event_type_label", "告警事件"), ("event_type", "事件类型码"),
              ("event_type_real", "实际类型"), ("camera_name", "设备名称"),
              ("camera_index_code", "cameraIndexCode"), ("captured_at", "时间"),
              ("title", "标题"), ("tag_name", "线索标签"), ("tag_confidence", "置信度"), ("summary", "摘要"),
              ("process_result", "处理结果"), ("process_user_name", "处理人员"),
              ("image_description", "画面描述"), ("image_path", "抓拍图片 image_path")),
}
_TREND_KEYS = ("target_direction", "nearby_direction", "pearson_correlation", "aligned_hours", "consistency",
               "direction_consistent")
_TREND_LABELS = {"target_direction": "本站方向", "nearby_direction": "邻站方向", "pearson_correlation": "相关系数",
                 "aligned_hours": "对齐小时", "consistency": "一致性", "direction_consistent": "方向一致"}
_WINDOW_LABELS = (("event", "事件窗口"), ("hour", "取证窗口"), ("day", "合规自然日"), ("station_alarm", "站房告警查询"))


def _fold_columns(headers, rows):
    """常量列和重复列折成说明行：站码、处理状态这类每行相同的值只写一次，不丢信息。"""
    if len(rows) < 2:
        return headers, rows, []
    cells = [[_cell(value) for value in row] for row in rows]
    twins, kept, constants = [], [], {}
    for index, header in enumerate(headers):
        values = [row[index] for row in cells]
        twin = next((other for other in kept if [row[other] for row in cells] == values), None)
        if twin is not None:
            # 两个逐行变化的列取值完全一样（如末次检测与告警时间）
            if headers[twin] != header:
                twins.append(f"{header}同{headers[twin]}")
        elif len(set(values)) == 1:
            constants.setdefault(values[0], []).append(header)
        else:
            kept.append(index)
    notes = [f"{'、'.join(labels)}={text}（各行相同）" for text, labels in constants.items()]
    return [headers[i] for i in kept], [[row[i] for i in kept] for row in cells], notes + twins


def _records(rows, columns=()):
    if not isinstance(rows, list):
        if _present(rows):
            yield _cell(rows)
        return
    selected = [(key, label) for key, label in columns if any(key in _dict(r) for r in rows)]
    if not selected:
        for i, row in enumerate(rows):
            yield f"[{i}] {_cell(row)}"
        return
    tabular = [(i, [row.get(key) for key, _ in selected]) for i, row in enumerate(rows)
               if any(key in _dict(row) for key, _ in selected)]
    headers, table_rows, notes = _fold_columns([label for _, label in selected], [item for _, item in tabular])
    if notes:
        yield "；".join(notes)
    position = 0
    for i, row in enumerate(rows):
        if position < len(tabular) and tabular[position][0] == i:
            # 折完只剩时间列也必须逐条保留：时间本身就是事实，不能因列折叠被静默丢弃。
            if headers:
                if headers == ["时间"]:
                    yield f"时间={_cell(table_rows[position][0])}"
                else:
                    yield from _table(headers, [table_rows[position]])
            position += 1
        else:
            yield f"[{i}] {_cell(row)}"


def _monitoring_rows(data):
    return _dict(_dict(data).get("station_hour")).get("data", data)


def _station_code(row):
    return row.get("stationCode") or row.get("code")


def _concentrations(row):
    marks = [f"{k}={v}" for k, v in sorted(row.items()) if str(k).endswith("_Mark") and _present(v)]
    return [row.get(key) for key, _ in _POLLUTANTS] + [row.get("aqi"), row.get("primaryPollutant"), ",".join(marks)]


def _hourly(rows, *, package=None, target=None):
    if not isinstance(rows, list):
        yield from _records(rows)
        return
    yield "浓度单位按事件图表口径：CO 为 mg/m³，其余表列污染物为 μg/m³。— 表示空值或未提供，负值按原文保留。"
    # 中心面板 comparisonChartOption 只从 comparison.data 建目标站曲线，不能删原始行。
    # 仅省略站码、时次及本表展示值均一致的本站行；无本站监测或值有差异时照录。
    duplicates = set()
    if package is not None:
        monitoring = _dict(_dict(package.get("sources")).get("monitoring"))
        for row in _list(_monitoring_rows(monitoring.get("data"))):
            if isinstance(row, dict) and row.get("timePoint") and target and (_station_code(row) or target) == target:
                duplicates.add(_cell([row["timePoint"], *_concentrations(row)]))
        yield "图表保留 comparison 原始行。与 sources/monitoring.json 同站同时且表列值相同的记录无需重复读本站行。"
    # 本站气象与污染物在同一行（同一个 timePoint），并进同一张表，时间列只写一次。
    weather = [item for item in _WEATHER if package is None and any(item[0] in _dict(row) for row in rows)]
    headers = ["站码", "时间", *[label for _, label in _POLLUTANTS], "AQI", "首要污染物", "数据标记",
               *[label for _, label in weather]]
    omitted = 0
    table = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or not any(key in row for key, _ in _POLLUTANTS + _WEATHER + (("aqi", ""),)):
            table.append((i, None))
            continue
        values = [_station_code(row), row.get("timePoint"), *_concentrations(row),
                  *(row.get(key) for key, _ in weather)]
        if duplicates and _station_code(row) == target and _cell(values[1:]) in duplicates:
            omitted += 1
            continue
        table.append((i, values))
    folded = [item for _, item in table if item is not None]
    headers, folded, notes = _fold_columns(headers, folded)
    if notes:
        yield "；".join(notes)
    position = 0
    for i, item in table:
        if item is None:
            yield f"[{i}] {_cell(rows[i])}"
        else:
            yield from _table(headers, [folded[position]])
            position += 1
    if omitted:
        yield f"已省略 {omitted} 条重复本站记录。"


def _regional(deltas):
    if not isinstance(deltas, dict):
        yield _cell(deltas)
        return
    yield "## index.sources.comparison.regional_deltas（index.json 原值，CO mg/m³，其余常规污染物 μg/m³）"
    yield _fields(deltas, ("window", "trend_window"))
    means = []
    for key in ("target_station", "nearby_stations", "city_rest_stations"):
        group = _dict(deltas.get(key))
        facts = _fields(group, sorted(set(group) - {"means"}))
        if facts:
            yield f"{key} {facts}"
        means.append(_dict(group.get("means")))
    values = means + [_dict(deltas.get(key)) for key in (
        "nearby_station_delta", "nearby_station_delta_pct", "same_city_delta", "same_city_delta_pct")]
    order = [p for p in _list(deltas.get("pollutant_order")) if isinstance(p, str) and p]
    pollutants = list(dict.fromkeys(order + sorted({p for group in values for p in group})))
    if any(values):
        yield from _table(["污染物", "本站均值", "邻站均值", "全市其余均值", "本站−邻站", "邻站Δ%", "本站−全市其余", "全市其余Δ%"],
                          [[p, *(group.get(p) for group in values)] for p in pollutants])
    for key, label in (("trend_comparison", "全天趋势"), ("event_trend_comparison", "事件窗口趋势")):
        trends = deltas.get(key)
        if not _present(trends):
            continue
        yield f"{label}（{key}）"
        if not isinstance(trends, dict):
            yield _cell(trends)
            continue
        # 逐污染物的趋势统计排成一张表，字段一个不少，只是不再逐个打印 JSON。
        items = [(p, item if isinstance(item, dict) else {"value": item}) for p, item in sorted(trends.items())]
        keys = [name for name in _TREND_KEYS if any(name in item for _, item in items)]
        keys += sorted({name for _, item in items for name in item} - set(keys))
        if len(items) > 1 and all(all(item.get(name) == items[0][1].get(name) for name in keys) for _, item in items):
            # 没有邻站时六项污染物的趋势统计完全一样，一句写完
            yield (f"{'、'.join(p for p, _ in items)}（{len(items)} 项）各项相同："
                   + "；".join(f"{_TREND_LABELS.get(name, name)}={_cell(items[0][1].get(name))}" for name in keys))
            continue
        yield from _table(["污染物", *(_TREND_LABELS.get(name, name) for name in keys)],
                          [[p, *(item.get(name) for name in keys)] for p, item in items])
    alignment = deltas.get("event_hourly_alignment")
    if not _present(alignment):
        yield "未提供逐小时对齐记录（event_hourly_alignment）。"
    else:
        yield "事件及前后逐小时对齐 event_hourly_alignment（本站 target，邻站 nearby 为邻站均值，— 表示该侧缺测）"
        table = []
        for row in _list(alignment):
            if not isinstance(row, dict):
                yield _cell(row)
                continue
            sides = {side: row[side] for side in ("target", "nearby")
                     if isinstance(row.get(side), dict) and row[side]}
            # 某一侧有值却不是「污染物→数值」的字典：原样输出，不猜结构。空的一侧不占列；
            # 两侧都空的小时只留时间行，说明该小时对齐记录里本站和邻站都缺测。
            if any(row.get(side) and side not in sides for side in ("target", "nearby")):
                yield _cell(row)
                continue
            extra = {k: v for k, v in row.items() if k not in ("time", "target", "nearby")}
            table.append((row.get("time"), sides, extra))
        # 只列对齐记录里实际出现的污染物，顺序沿用 pollutant_order。
        present = {p for _, sides, _ in table for values in sides.values() for p in values}
        names = [p for p in pollutants if p in present] + sorted(present - set(pollutants))
        used = [side for side in ("target", "nearby") if any(side in sides for _, sides, _ in table)]
        if table:
            # 每个小时一行，出现过的每一侧、每种污染物各一列：数值不变，体积约为逐格 JSON 的一半。
            headers = ["时间", *(f"{label} {p}" for p in names for side, label in (("target", "本站"), ("nearby", "邻站"))
                                 if side in used)]
            if any(extra for _, _, extra in table):
                headers.append("其他")
            yield from _table(headers, [
                [time, *(sides.get(side, {}).get(p) for p in names for side in used),
                 *([_cell(extra)] if len(headers) > 1 + len(names) * len(used) else [])]
                for time, sides, extra in table])
        if not isinstance(alignment, list):
            yield _cell(alignment)
    extra = set(deltas) - {"window", "trend_window", "pollutant_order", "target_station", "nearby_stations",
                          "city_rest_stations", "nearby_station_delta", "nearby_station_delta_pct", "same_city_delta",
                          "same_city_delta_pct", "trend_comparison", "event_trend_comparison", "event_hourly_alignment"}
    yield _fields(deltas, sorted(extra))


_INSTRUMENT_INTERVALS = {"five_minute": timedelta(minutes=5), "hour": timedelta(hours=1)}


def _unique_text(values):
    unique = []
    for value in values:
        text = _cell(value)
        if text not in unique:
            unique.append(text)
    return unique


def instrument_series_summary(resolution: str, item: dict) -> dict | None:
    """把一条异常仪器参数整理成可复算的事实：总点数、异常点数、异常时段与连续区间。

    摘要里的 n/first_t/last_t 是查询范围与全部采样点数，不是异常点数/异常时段；
    这里逐点解析 abnormal 数组，任何时间都不丢弃。时间无法解析时保留原始点以便回退展示。
    """
    if not isinstance(item, dict):
        return None
    rows = [row for row in _list(item.get("abnormal")) if isinstance(row, dict)]
    if not rows:
        return None
    parsed = []
    parse_ok = True
    for index, row in enumerate(rows):
        raw_t = "" if row.get("t") is None else str(row.get("t")).strip()
        moment = _parse_dt(raw_t) if raw_t else None
        if moment is None:
            parse_ok = False
            parsed.append((None, raw_t, index, row))
        else:
            parsed.append((moment, raw_t, index, row))
    if parse_ok:
        parsed.sort(key=lambda entry: (entry[0], entry[2]))
    interval = _INSTRUMENT_INTERVALS.get(resolution)
    runs = []
    if parse_ok and interval is not None:
        current = []
        for entry in parsed:
            if current and entry[0] - current[-1][0] == interval:
                current.append(entry)
            else:
                if current:
                    runs.append(current)
                current = [entry]
        if current:
            runs.append(current)
    else:
        runs = [[entry] for entry in parsed]
    def values_of(entries):
        return _unique_text([entry[3].get("v") for entry in entries])

    def marks_of(entries):
        return _unique_text([entry[3].get("m") for entry in entries])

    return {
        "resolution": resolution,
        "p": str(item.get("p") or "").strip(),
        "param": str(item.get("param") or "").strip(),
        "unit": str(item.get("unit") or "").strip(),
        "unit_present": "unit" in item,
        "total": item.get("n") if "n" in item else None,
        "abnormal_count": len(rows),
        "values": values_of(parsed),
        "marks": marks_of(parsed),
        "query_start": item.get("first_t"),
        "query_end": item.get("last_t"),
        "abnormal_start": parsed[0][1] if parsed else "",
        "abnormal_end": parsed[-1][1] if parsed else "",
        "parse_ok": parse_ok,
        "runs": [
            {
                "kind": "continuous" if len(run) >= 2 else "discrete",
                "start": run[0][1],
                "end": run[-1][1],
                "count": len(run),
                "times": [entry[1] for entry in run],
                "values": values_of(run),
                "marks": marks_of(run),
            }
            for run in runs
        ],
    }


def _instrument_series_lines(resolution: str, item: dict, summary: dict):
    fields = [
        f"p={_cell(summary['p'])}",
        f"param={_cell(summary['param'])}",
    ]
    if summary["unit_present"]:
        fields.append(f"unit={_cell(summary['unit'])}")
    if summary["total"] is not None:
        fields.append(f"采样点数={_cell(summary['total'])}")
    fields.append(f"异常点数={summary['abnormal_count']}")
    fields.append(f"异常取值={'、'.join(summary['values'])}")
    fields.append(f"异常标记={'、'.join(summary['marks'])}")
    if _present(summary["query_start"]) or _present(summary["query_end"]):
        fields.append(f"查询起止={_cell(summary['query_start'])}~{_cell(summary['query_end'])}")
    if summary["parse_ok"]:
        fields.append(f"异常起止={summary['abnormal_start']}~{summary['abnormal_end']}")
    yield f"{resolution} 异常参数 " + "；".join(fields)
    if not summary["parse_ok"]:
        # 时间解析不了时保留原始异常点表，绝不静默丢行。
        yield from _records(item["abnormal"], (("t", "时间"), ("v", "值"), ("m", "标记")))
        return
    chunks = []
    discrete = []

    def flush_discrete():
        if not discrete:
            return
        times = [item[0] for item in discrete]
        values = _unique_text(value for _, value, _ in discrete)
        marks = _unique_text(mark for _, _, mark in discrete)
        if len(values) <= 1 and len(marks) <= 1:
            chunks.append(f"离散 {len(discrete)}点（{'、'.join(times)}）")
        else:
            details = [f"{time}（值={value}；标记={mark}）" for time, value, mark in discrete]
            chunks.append(f"离散 {len(discrete)}点（{'、'.join(details)}）")
        discrete.clear()

    for run in summary["runs"]:
        if run["kind"] == "continuous":
            flush_discrete()
            text = f"连续 {run['start']}~{run['end']}（{run['count']}点"
            if len(summary["values"]) > 1 or len(run["values"]) > 1:
                text += f"；值={'、'.join(run['values'])}"
            if len(summary["marks"]) > 1 or len(run["marks"]) > 1:
                text += f"；标记={'、'.join(run['marks'])}"
            chunks.append(text + "）")
        else:
            # 相邻的离散异常点合并展示；逐点值/标记变化时写明每一时刻，不丢事实。
            value = run["values"][0] if len(run["values"]) == 1 else "、".join(run["values"])
            mark = run["marks"][0] if len(run["marks"]) == 1 else "、".join(run["marks"])
            discrete.append((run["start"], value, mark))
    flush_discrete()
    if chunks:
        yield f"{resolution} 异常时段 param={_cell(summary['param'])}：{'；'.join(chunks)}"


def _instrument(data):
    overall = {key: value for key, value in data.items() if key not in ("hour", "five_minute", "note", "schema_version")}
    if overall:
        yield "仪器状态摘要 " + _fields(overall, sorted(overall))
    for key, value in sorted(data.items()):
        if key not in ("hour", "five_minute") or not isinstance(value, dict):
            if key in ("note", "schema_version"):
                continue
            if key not in overall:
                yield f"{key}={_cell(value)}"
            continue
        series = [item for item in _list(value.get("series")) if isinstance(item, dict) and item.get("abnormal")]
        header = {name: item for name, item in value.items() if name != "series"}
        yield f"## {key} 摘要 " + _fields(header, sorted(header))
        if not series:
            yield f"{key} 无异常参数明细；只保留查询范围与计数，不展开正常序列。"
            continue
        for item in series:
            summary = instrument_series_summary(key, item)
            if summary is None:
                continue
            yield from _instrument_series_lines(key, item, summary)


def _count_note(count, rows):
    try:
        if isinstance(rows, list) and float(count) > len(rows):
            return f"数据缺口：报告共 {count} 行，包内仅有 {len(rows)} 行。"
    except (ValueError, TypeError, OverflowError):
        pass
    return ""


def _alarm_recovery_state(row):
    """归一化恢复状态；平台用 1900-01-01 表示尚未恢复，不能当成真实时间。"""
    value = str(row.get("resumeTime") or "").strip()
    if not value:
        return "未知"
    parsed = _parse_dt(value)
    if parsed is not None and parsed.year <= 1900:
        return "未恢复"
    if parsed is not None:
        return "已恢复"
    return f"恢复状态未解析：{value}"


def _alarm_group_key(row):
    """站房/数采/采集闸门告警按内容和状态分组；恢复/告警状态不同的记录必须分开。"""
    description = str(row.get("descriptionDE") or row.get("description") or row.get("alarmContent")
                      or row.get("content") or row.get("alarmType") or "未分类告警").strip()
    return (
        description,
        str(row.get("criticalLevelStr") or row.get("alarmGrade") or row.get("alarmLevelStr") or "").strip(),
        str(row.get("source") or "").strip(),
        str(row.get("subCatalog") or row.get("alarmType") or "").strip(),
        str(row.get("processStatusStr") or row.get("processStatus") or row.get("alarmStatus") or "").strip(),
        str(row.get("warningStatus") or "").strip(),
        _alarm_recovery_state(row),
    )


def _span_text(values):
    texts = [str(value) for value in values if _present(value)]
    if not texts:
        return ""
    if len(texts) == 1 or len(set(texts)) == 1:
        return texts[0]
    parsed = [(moment, text) for text in texts if (moment := _parse_dt(text)) is not None]
    if len(parsed) == len(texts):
        parsed.sort(key=lambda pair: pair[0])
        return f"{parsed[0][1]}~{parsed[-1][1]}"
    ordered = sorted(set(texts))
    return f"{ordered[0]}~{ordered[-1]}"


def _alarm_group_line(description: str, detail, rows):
    parts = [f"- {description}：{len(rows)} 条"]
    level, source, catalog, status, warning_status, recovery_state = detail
    if level:
        parts.append(f"级别={level}")
    if source:
        parts.append(f"来源={source}")
    if catalog:
        parts.append(f"分类码={catalog}")
    if status:
        parts.append(f"处理状态={status}")
    if warning_status:
        parts.append(f"告警状态={warning_status}")
    if recovery_state:
        parts.append(f"恢复状态={recovery_state}")
    times = _span_text(row.get("lauchTime") or row.get("alarmTime") for row in rows)
    if times:
        parts.append(f"告警时间={times}")
    last_detect = _span_text(row.get("lastDetectTime") for row in rows)
    if last_detect:
        parts.append(f"末次检测={last_detect}")
    resumed = _span_text(
        row.get("resumeTime") for row in rows if _alarm_recovery_state(row) == "已恢复"
    )
    if resumed:
        parts.append(f"恢复时间={resumed}")
    ids = [row.get("id", row.get("alarmId")) for row in rows if _present(row.get("id", row.get("alarmId")))]
    if ids:
        texts = [str(value) for value in ids]
        ordered = sorted(texts, key=lambda text: (0, int(text)) if text.isdigit() else (1, text))
        if len(set(ordered)) == 1:
            parts.append(f"ID={ordered[0]}")
        else:
            # 只列本组最小/最大 ID；中间 ID 未必属于本组（如跨度检查 67046、67076），
            # 不能写成 67046~67076 让人误以为连续覆盖。逐条 ID 见来源明细。
            parts.append(f"ID首末={ordered[0]}、{ordered[-1]}")
    return "；".join(parts)


def _gate_lines(source):
    """采集闸门：判定条件一行写完；触发采集的告警按告警明细的列展示，不照搬接口原始字段。

    大量同类历史告警（如连续多日的“其他监测设备离线”）按内容分组汇总，避免把研判核心
    事实挤出首屏；组内每条明细仍完整保存在 sources.instrument_status.json → gate.alarms。
    """
    gate = source.get("gate")
    if not isinstance(gate, dict):
        return
    rest = {key: item for key, item in gate.items() if key != "alarms"}
    if _present(rest):
        yield "gate=" + _cell(rest)
    alarms = [row for row in _list(gate.get("alarms")) if isinstance(row, dict)]
    if not alarms:
        return
    groups = {}
    order = []
    for row in alarms:
        key = _alarm_group_key(row)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(row)
    repeated = any(len(rows) > 1 for rows in groups.values())
    if not repeated:
        yield "触发采集的仪器告警（gate.alarms）："
        yield from _records(alarms, _ALARM)
        return
    yield (f"触发采集的仪器告警（gate.alarms）：共 {len(alarms)} 条，按告警内容分组汇总"
           "（逐条明细见 index.json → sources.instrument_status.gate.alarms）")
    singletons = []
    for key in order:
        rows = groups[key]
        description, level, source_name, catalog, status, warning_status, recovery_state = key
        if len(rows) == 1:
            singletons.append(rows[0])
            continue
        yield _alarm_group_line(
            description, (level, source_name, catalog, status, warning_status, recovery_state), rows)
    if singletons:
        yield from _records(singletons, _ALARM)


def _parse_dt(value):
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        pass
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _near_clue_lines(name, source, package):
    """线索时刻前后临近时段内的门禁/安防告警单独列出，供运维进站核验优先阅读。

    窗口取线索前后各 NEAR_MINUTES（6 小时）：触发后才到场的运维（如接报警后进站处置）
    同样要列出。每条注明相对线索的时刻，与入口页「在场与工单对齐」同一口径。
    """
    if name not in ("door", "video"):
        return
    alignment = presence.align(_dict(package.get("sources")), package)
    if alignment is None:
        return
    data = source.get("data")
    rows = _list(_dict(data).get("list")) if isinstance(data, dict) else _list(data)
    time_key = "eventTime" if name == "door" else "captured_at"
    near_times = {item.at for item in alignment.near}
    hits = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        at = presence.parse_time(row.get(time_key))
        if at is None or at not in near_times:
            continue
        hits.append((at, {**row, "相对线索": alignment.relation(at)}))
    if not hits:
        return
    hits.sort(key=lambda item: item[0])
    yield (f"## 线索时刻（{alignment.end:%Y-%m-%d %H:%M:%S}）前后{presence.window_text()}内的记录"
           "（运维进站优先核验：门禁看人员姓名，安防告警看抓拍图片）")
    yield from _records([row for _at, row in hits], (("相对线索", "相对线索"),) + _COLUMNS.get(name, ()))


def _grouped_alarm_lines(rows, *, source_hint):
    """长告警列表按内容分组汇总（保留时间跨度/状态/ID 范围），避免重复重试行撑爆 read_file 单次预览。"""
    groups = {}
    order = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = _alarm_group_key(row)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(row)
    yield f"共 {len(rows)} 条，按告警内容分组汇总（逐条明细见 {source_hint}）"
    for key in order:
        description, level, source_name, catalog, status, warning_status, recovery_state = key
        yield _alarm_group_line(
            description, (level, source_name, catalog, status, warning_status, recovery_state), groups[key])


def _source_lines(name, source, package):
    data = source.get("data")
    yield _fields(source, ("status", "record_count", "summary"))
    metadata = _without_provenance(source.get("metadata"))
    if _present(metadata):
        yield "metadata=" + _cell(metadata)
    if name != "instrument_status" or not isinstance(data, dict):
        yield from _gate_lines(source)
    if name == "comparison":
        target = source.get("target_station_code") or _dict(package.get("event_context")).get("site_id")
        yield _fields(source, ("target_station_code", "selection_note", "nearest_station_code"))
        yield from _records(source.get("comparison_stations"), (("station_code", "站码"), ("station_name", "站名"),
                            ("distance_km", "距离km"), ("is_nearest", "最近邻站")))
        if _present(source.get("regional_deltas")):
            yield from _regional(source["regional_deltas"])
        else:
            yield "未提供 regional_deltas。"
        if _present(data):
            yield "## comparison.data 逐站实测"
            yield _count_note(source.get("record_count"), data)
            yield from _hourly(data, package=package, target=target)
    elif name == "monitoring":
        legend = _dict(source.get("mark_definitions"))
        if legend:
            yield "标识说明：" + "；".join(f"{code}={meaning}" for code, meaning in legend.items())
        inner = _dict(_dict(data).get("station_hour"))
        rows = _monitoring_rows(data)
        yield _count_note(inner.get("record_count", source.get("record_count")), rows)
        yield from _hourly(rows)
        if inner:
            yield _fields(data, sorted(set(data) - {"station_hour", "station_5minute"}))
        five = _dict(_dict(data).get("station_5minute"))
        if five:
            yield "五分钟标识：" + str(five.get("status") or "未知")
            for row in _list(five.get("data")):
                flags = [f"{k[:-5]}={v}" for k, v in row.items()
                         if k.lower().endswith("_mark") and _present(v)]
                if flags:
                    when = row.get("timePoint") or row.get("TimePoint") or row.get("time")
                    yield f"{when} " + "；".join(flags)
    elif name == "instrument_status" and isinstance(data, dict):
        yield from _instrument(data)
        yield from _gate_lines(source)
    elif name == "environment" and isinstance(_dict(data).get("tableData"), list):
        rows = data["tableData"]
        marked = [row for row in rows if isinstance(row, dict)
                  and str(row.get("mark", row.get("Mark", "")) or "").strip().upper() not in {"", "N"}]
        summary = {key: data.get(key) for key in ("normal_record_count", "abnormal_mark_available") if key in data}
        yield f"动环查询摘要：返回 {len(rows)} 条，带非 N 标记异常 {len(marked)} 条；metadata={_cell(summary)}"
        if marked:
            yield "动环异常记录（仅异常项）："
            yield from _records(marked, (_TIME, ("timepoint", "时间"), ("stationName", "站名"),
                                         ("pollutantCode", "指标码"), ("itemCode", "指标码"), ("itemName", "指标"),
                                         ("monValue", "值"), ("value", "值"), ("unit", "单位"), ("mark", "标记")))
        else:
            yield "没有需要展开的动环异常行；不将未采集数据或缺少 mark 的行解释为正常。"
    elif name == "station_alarm" and isinstance(data, list):
        for index, item in enumerate(data):
            result = _dict(_dict(item).get("result"))
            if not result:
                yield _cell(item)
                continue
            yield _fields(item, ("station", "error"))
            yield _fields(result, sorted(set(result) - {"alarmLogs"}))
            rows = [row for row in _list(result.get("alarmLogs")) if isinstance(row, dict)]
            if len(rows) > 12:
                yield from _grouped_alarm_lines(
                    rows, source_hint=f"sources/station_alarm.json → data[{index}].result.alarmLogs")
            else:
                yield from _records(rows, _COLUMNS.get(name, ()))
    elif name == "acquisition_alarm" and isinstance(data, list):
        yield _count_note(source.get("record_count"), data)
        if len(data) > 12:
            yield from _grouped_alarm_lines(data, source_hint="sources/acquisition_alarm.json → data")
        else:
            yield from _records(data, _COLUMNS.get(name, ()))
    else:
        if isinstance(data, dict) and isinstance(data.get("list"), list):
            yield _fields(data, sorted(set(data) - {"list"}))
            yield _count_note(data.get("total"), data["list"])
            data = data["list"]
        yield _count_note(source.get("record_count"), data)
        yield from _records(data, _COLUMNS.get(name, ()))
    yield from _near_clue_lines(name, source, package)


def _windows(value):
    """三个时间窗口各写一行起止；结构不符时原样输出。"""
    if not isinstance(value, dict):
        return _fields({"time_windows": value}, ("time_windows",))
    labels = dict(_WINDOW_LABELS)
    parts = [f"{labels[key]} {window.get('start')}—{window.get('end')}"
             for key, window in value.items()
             if key in labels and isinstance(window, dict) and _present(window.get("start"))]
    extra = {key: item for key, item in value.items()
             if not (key in labels and isinstance(item, dict) and _present(item.get("start")))}
    if extra:
        parts.append(_fields(extra, sorted(extra)))
    return "time_windows：" + "；".join(parts)


def _monitoring_mark_hours(sources):
    """小时数据里带非 N 有效标识（H/B/M 等）的时次，供人员在场与异常时段对齐。"""
    rows = _list(_monitoring_rows(_dict(_dict(sources.get("monitoring")).get("data"))))
    labels = {key.lower(): label for key, label in _POLLUTANTS}
    order = {key.lower(): index for index, (key, _label) in enumerate(_POLLUTANTS)}
    marks = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        at = _parse_dt(row.get("timePoint"))
        if at is None:
            continue
        flagged = []
        for key, value in row.items():
            text_key = str(key)
            if not text_key.endswith("_Mark"):
                continue
            text = str(value if value is not None else "").strip()
            if not text or text.upper() == "N":
                continue
            base = text_key[:-5]
            flagged.append((base.lower(), labels.get(base.lower(), base), text))
        if flagged:
            flagged.sort(key=lambda item: order.get(item[0], 99))
            marks.append((at, [(label, text) for _, label, text in flagged]))
    marks.sort(key=lambda item: item[0])
    return marks


def _format_mark_hours(marks):
    groups = []
    for at, flagged in marks:
        by_mark = {}
        for pollutant, mark in flagged:
            by_mark.setdefault(mark, []).append(pollutant)
        detail = "、".join(f"{'/'.join(pollutants)} {mark}" for mark, pollutants in by_mark.items())
        groups.append(f"{at.strftime('%H:%M')} {detail}")
    if len(groups) <= 3:
        return "；".join(groups)
    return "；".join([*groups[:2], f"…（共{len(groups)}小时）", groups[-1]])


def _gap_text(at, anchor):
    seconds = int((at - anchor).total_seconds())
    if not seconds:
        return "同时"
    hours, rest = divmod(abs(seconds), 3600)
    minutes, seconds_left = divmod(rest, 60)
    return ("提前" if seconds < 0 else "滞后") + (f"{hours}小时" if hours else "") + f"{minutes}分{seconds_left}秒"


def _panorama(sources, package):
    """仅呈现观察值。各来源独立限量，避免高频记录淹没其他来源。"""
    alignment = presence.align(sources, package)
    marks = _monitoring_mark_hours(sources)
    timeline = []
    omitted = []

    def add(group, rows, limit):
        ordered = sorted((at, text) for at, text in rows if at)
        if len(ordered) > limit:
            omitted.append(f"{group}{len(ordered) - limit}项")
            ordered = ordered[:limit - 1] + ordered[-1:]
        timeline.extend(ordered)

    if marks:
        yield "监测标记（非已确认影响）：" + _format_mark_hours(marks)[:200]
        add("监测", [(presence.parse_time(at), f"监测标记 {len(flags)}项") for at, flags in marks], 3)
    if alignment:
        anchors = [("首告", alignment.start), ("末告", alignment.end)]
        if marks:
            anchors.insert(0, ("首个标记", presence.parse_time(marks[0][0])))
        yield "对齐基准：" + "；".join(f"{key} {at:%m-%d %H:%M:%S}" for key, at in anchors)
        add("线索", [(alignment.start, "首次告警"), (alignment.end, "末次告警")], 2)
        doors = [x for x in alignment.presence if x.kind == "door"]
        videos = [x for x in alignment.presence if x.kind == "capture"]
        yield (f"六小时窗口命中：门禁{len(alignment.doors_near)}条、抓拍"
               f"{len(alignment.captures_near)}条；仅按可解析时间计，不代表持续在场。")
        add("门禁", [(x.at, f"门禁 {x.who} {x.label} " + "；".join(
            f"较{key}{_gap_text(x.at, at)}" for key, at in anchors)) for x in doors], 3)
        groups = []
        for x in videos:
            if not groups or (x.at - groups[-1][-1]).total_seconds() > 1800:
                groups.append([])
            groups[-1].append(x.at)
        add("抓拍组", [(g[0], f"抓拍至{g[-1]:%m-%d %H:%M:%S} 共{len(g)}条（间隔超30分另组）")
                    for g in groups], 3)
        add("工单", [(o.created_at, f"建单 {str(o)[:55]}") for o in alignment.orders], 3)
    alarms = {}
    for row in _list(_dict(sources.get("acquisition_alarm")).get("data")):
        if not isinstance(row, dict):
            continue
        desc = str(row.get("descriptionDE") or row.get("typeStr") or "")
        if any(word in desc for word in ("离线", "重启", "断电", "中断")):
            at = presence.parse_time(row.get("lauchTime"))
            if at:
                alarms.setdefault(at, set()).add(desc)
            if _alarm_recovery_state(row) == "已恢复":
                resumed = presence.parse_time(row.get("resumeTime"))
                if resumed and at and resumed >= at:
                    alarms.setdefault(resumed, set()).add("恢复：" + desc)
    # 同刻多设备变化和重启优先，避免清晨零星短时告警占满首屏；展示仍按时序。
    def alarm_rank(at):
        critical = any("重启" in text or "断电" in text for text in alarms[at])
        distance = abs((at - alignment.start).total_seconds()) if alignment else 0
        return not critical, -len(alarms[at]), distance, at

    for at in sorted(alarms, key=alarm_rank)[:5]:
        timeline.append((at, "、".join(sorted(alarms[at]))[:64]))
    if len(alarms) > 5:
        omitted.append(f"设备{len(alarms) - 5}项")
    instruments = _dict(_dict(sources.get("instrument_status")).get("data"))
    changes = {}
    for resolution in ("five_minute", "hour"):
        for item in _list(_dict(instruments.get(resolution)).get("series")):
            info = instrument_series_summary(resolution, item)
            if not info or not info["parse_ok"]:
                continue
            points = sorted((r for r in item["abnormal"] if isinstance(r, dict)),
                            key=lambda r: presence.parse_time(r["t"]))
            values = str(points[0].get("v"))
            if len(points) > 1:
                values += f"→{points[-1].get('v')}（至{presence.parse_time(points[-1]['t']):%H:%M}）"
            key = (info["p"], info["param"])
            changes.setdefault(key, (presence.parse_time(info["abnormal_start"]),
                                     f"{info['p']} {info['param']} 异常点首末 {values}"[:70]))
    add("仪器", changes.values(), 7)
    yield "## 研判全景 · 时间线（明细按需查来源页）"
    budget = 980
    ordered = sorted(timeline)
    for index, (at, text) in enumerate(ordered):
        line = f"{at:%m-%d %H:%M:%S} {text}"
        budget -= len(line) + 1
        if budget < 0:
            omitted.append(f"后续{len(ordered) - index}项")
            break
        yield line
    if omitted:
        yield "未展开：" + "、".join(omitted)


def _index_lines(package, names, pages):
    sources = _dict(package.get("sources"))
    statuses = _dict(package.get("source_status"))
    yield _fields(package, ("event_id", "collected_at", "status", "missing_sources"))
    context = _dict(package.get("event_context"))
    yield _fields(context, ("site_id", "site_name", "primary_clue_tag"))
    yield _windows(package.get("time_windows"))
    yield "来源状态/条数：" + "；".join(
        f"{name}:{_dict(sources.get(name)).get('status') or statuses.get(name) or '未知'}/"
        f"{_dict(sources.get(name)).get('record_count', '—')}" for name in names)
    legend = _dict(_dict(sources.get("monitoring")).get("mark_definitions"))
    if legend:
        yield "本站监测标识：" + "；".join(f"{code}={meaning}" for code, meaning in legend.items())
    yield from _panorama(sources, package)
    yield from presence.alignment_lines(presence.align(sources, package))
    comparison = _dict(package.get("alarm_comparison"))
    if comparison:
        yield (f"站房/数采诊断明细 {comparison['station_record_count']}/{comparison['acquisition_record_count']} 条；"
               f"时段重叠 {comparison['event_overlap_count']} 条（未跨源去重）。")
    # 来源与摘要文件合成一张表：导读每轮必读，两处各列一遍来源名只会把它推过 2000 字符
    # （read_file 从 2000 字符起会附带“仅展示前 N 行”的续读提示）。
    yield "## 来源与摘要文件"
    yield ("状态：empty/failed/unavailable/skipped；— 为空值或未提供。"
           "原文：sources/<来源名>.json → data（无该文件时见 index.json → sources.<来源名>）。")
    headers = ["来源", "摘要文件", "状态", "记录数", "摘要/原因"]
    rows = []
    for name in names:
        source = _dict(sources.get(name))
        files = list(pages.get(name) or [])
        if files and source_file_name(name) != f"{name}.json":
            files.append(f"原文 sources/{source_file_name(name)} → data")
        title = SOURCE_TITLES.get(name)
        # 成功且已有摘要页的来源不再在首页重复 summary（每个摘要页首行都会再写一遍）：
        # 首页要留给「在场与工单对齐」，整页保持在 read_file 的 2000 字符预览以内。
        # 为空、失败、未采集与部分成功的来源没有可读正文，仍在这里写明原因。
        paged = source.get("status") == "success" and any(item.startswith("digest-") for item in files)
        if source:
            summary = (_fields(source, ("message", "error", "reason")) if paged
                       else _fields(source, ("summary", "message", "error", "reason")))
        else:
            summary = sources.get(name)
        rows.append([f"{name}（{title}）" if title else name, "、".join(files) or "—",
                     source.get("status") or statuses.get(name), source.get("record_count"), summary])
    if "collection_notes" in pages:
        rows.append(["采集口径说明（collection_notes）", "、".join(pages["collection_notes"]), "—", "—", "—"])
    yield from _table(headers, rows)
    for key, label in (("gaps", "缺口"), ("source_alarm", "触发告警"), ("source_alarms", "合并线索告警"),
                       ("ai_judgment", "历史研判"), ("ai_structured_judgment", "结构化研判")):
        if _present(package.get(key)):
            yield f"## {label}（{key}）"
            yield from _records(package[key])
    yield _fields(package, ("judgment_status", "judgment_updated_at"))


def _skipped_gates(package, names):
    """未采集来源的判定条件（采集闸门）。来源表里的 summary 已写明原因，闸门参数属于采集口径。"""
    sources = _dict(package.get("sources"))
    gates = []
    for name in names:
        source = _dict(sources.get(name))
        if not _present(source.get("data")) and source.get("gate"):
            gates.append(f"sources.{name}.gate={_cell(source['gate'])}")
    return gates


def build_evidence_digest(package: dict) -> list[dict]:
    """只引用包内事实。先构建各来源实际分片，再由固定入口列出来源与摘要文件。"""
    if not isinstance(package, dict) or not package:
        return []
    sources = _dict(package.get("sources"))
    names = [name for name in SOURCE_TITLES if name in sources] + sorted(set(sources) - set(SOURCE_TITLES))
    sections = []
    pages = {}
    section_number = 0
    for name in names:
        source = _dict(sources[name])
        if not _present(source.get("data")) and not (name == "comparison" and _present(source.get("regional_deltas"))):
            continue
        section_number += 1
        filename = source_file_name(name)
        ref = f"index.json → sources.{name}"
        if "data" in source:
            ref += f"，sources/{filename} → data"
        if name == "comparison":
            ref += "，index.sources.comparison.regional_deltas"
        base = f"digest-{section_number:02d}-{filename[:-5]}"
        built = list(_section(base, SOURCE_TITLES.get(name, "其他来源"), ref, _source_lines(name, source, package)))
        pages[name] = [item["name"] + PAGE_SUFFIX for item in built]
        sections.extend(built)
    # 采集口径（各来源为何抓取/跳过的通用说明，加上本次未采集来源的判定条件）不进每轮必读的导读：
    # 那里只留一行指向，正文单独成页。
    notes = [str(note) for note in _list(package.get("collection_notes")) if _present(note)]
    gates = _skipped_gates(package, names)
    if notes or gates:
        section_number += 1
        built = list(_section(f"digest-{section_number:02d}-collection_notes", "采集口径说明",
                              "index.json → collection_notes、sources.<来源名>.gate",
                              [*notes, *(["## 本次未采集来源的判定条件", *gates] if gates else [])]))
        pages["collection_notes"] = [item["name"] + PAGE_SUFFIX for item in built]
        sections.extend(built)
    names.extend(sorted(set(_dict(package.get("source_status"))) - set(names)))
    index = _section(ENTRY_NAME, ENTRY_TITLE, "index.json", _index_lines(package, names, pages))
    return [*index, *sections]


def _needs_publish(path: Path, text: str) -> bool:
    """已有页与当前渲染结果一致就不动它；读不了（撞上并发补写的共享冲突）按需要发布处理。"""
    try:
        return path.read_text(encoding="utf-8") != text
    except OSError:
        return True


def _publish(path: Path, text: str) -> int:
    """同目录临时文件写完再原子发布，返回落盘后的字符数。

    缺页用硬链接一次到位；已有但与当前渲染结果不同的页原子替换——摘要页是代码渲染的视图，
    渲染规则更新后旧页不让位，研判读到的就还是旧视图。读者正开着这一页时 Windows 不允许替换，
    留到下次调用再换并留下告警。原始 index 与来源文件不经过这里。
    """
    if path.is_file() and not _needs_publish(path, text):
        return len(text)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(name, path)
        except FileExistsError:
            if not path.is_file():
                raise
            if not _needs_publish(path, text):
                return len(text)
            try:
                os.replace(name, path)
            except OSError as exc:
                logger.warning("smart_event_digest_refresh_deferred", path=str(path), error=str(exc))
                try:
                    return len(path.read_text(encoding="utf-8"))
                except OSError:
                    return len(text)
    finally:
        try:
            Path(name).unlink(missing_ok=True)
        except PermissionError as exc:
            # Windows 上硬链接发布后，读者可短暂占用同一文件；仅重试临时名的清理。
            if getattr(exc, "winerror", None) != 32:
                raise
            import time
            for delay in (0.01, 0.03, 0.06):
                time.sleep(delay)
                try:
                    Path(name).unlink(missing_ok=True)
                    break
                except PermissionError as retry_error:
                    if getattr(retry_error, "winerror", None) != 32:
                        raise
            else:
                raise
    return len(text)


def ensure_evidence_digest(dir_path: Path, package: dict) -> list[dict] | None:
    """对重组后的完整包补齐派生文件，入口最后发布，旧 index 和原始来源不变。

    摘要页跟着当前代码的渲染结果走：缺的补上，内容过期的重新发布（2026-12-19 实测近 6 天
    71 个事件的最新证据包导读都停在旧格式，只重启不换页，研判读到的仍是旧视图）。
    """
    entries = build_evidence_digest(package)
    if not entries:
        return None
    dir_path.mkdir(parents=True, exist_ok=True)
    manifest = []
    for entry in reversed(entries):
        path = dir_path / f"{entry['name']}{PAGE_SUFFIX}"
        # 字符数按落盘的正文算；旧页被读者占着没能替换时，就是旧页的长度。
        manifest.append({"name": entry["name"], "path": format_agent_path(path),
                         "title": entry["title"], "chars": _publish(path, entry["text"])})
    return manifest[::-1]

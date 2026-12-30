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
# 告警类来源的明细不逐源罗列：同一条告警会在站房、数采、动环闸门、仪器闸门各有一份，平台还把
# 触发与恢复拆成两行（2026-12-25 实测一个事件 548 行记录只有 106 次告警）。四个来源合并成一份
# 去重后的汇总页，各来源页只留自己的非告警内容。
ALARM_DIGEST_NAME = "alarm_digest"
# 诊断告警汇总的取材窗口（线索前后各 6 小时），与在场判定窗口 presence.NEAR_MINUTES 无关：
# 在场窗口 2026-12-30 收回 3 小时，告警汇总口径不变。
ALARM_DIGEST_WINDOW_MINUTES = 360
ALARM_DIGEST_TITLE = "诊断告警汇总（站房/数采/动环闸门/仪器闸门去重）"
ALARM_FEEDS = ("instrument_status", "environment", "acquisition_alarm", "station_alarm")
# 来源表里给「明细全在汇总页」的来源写的指向文字（不是文件名）。
ALARM_POINTER = "明细见「诊断告警汇总」行"
# 页清单里记下汇总页覆盖了哪些来源的私有键，不对应任何来源。
ALARM_FEEDS_KEY = "_alarm_feeds"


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


def _monitoring_index(rows, site):
    """本站小时行按时刻索引。对比计算只认纯数值，带数据标记的读数（值本身就是 985(Hsp) 这样的文本）
    在均值、对齐、趋势里都被当成无值；摘要据此补注原文，免得模型把「—」读成缺测。"""
    index = {}
    for row in _list(rows):
        if not isinstance(row, dict) or (_station_code(row) or site) != site:
            continue
        at = presence.parse_time(row.get("timePoint"))
        if at is not None:
            index[at] = row
    return index


def _marked_reading(row, label):
    """该污染物带非 N 数据标记时的原始读数（原文自带标记后缀）；无值或无标记返回空串。"""
    key = next((key for key, name in _POLLUTANTS if name == label), None)
    if key is None or not isinstance(row, dict):
        return ""
    value = str(row.get(key) if row.get(key) is not None else "").strip()
    mark = next((str(item).strip() for name, item in row.items()
                 if str(name).lower() == f"{key.lower()}_mark"), "")
    return value if value and value != "—" and mark.upper() not in {"", "N"} else ""


def _regional(deltas, monitor=None):
    if not isinstance(deltas, dict):
        yield _cell(deltas)
        return
    # 标题只给原文位置，不写“原值”：导读与原始来源同值，写成“原值”会引导模型再回原始文件核对
    yield "## 区域对比（index.json → sources.comparison.regional_deltas；CO mg/m³，其余常规污染物 μg/m³）"
    yield _fields(deltas, ("window", "trend_window"))
    monitor = monitor if isinstance(monitor, dict) else {}
    window = deltas.get("window")
    low = presence.parse_time(_dict(window).get("start")) if isinstance(window, dict) else None
    high = presence.parse_time(_dict(window).get("end")) if isinstance(window, dict) else None
    means = []
    for key in ("target_station", "nearby_stations", "city_rest_stations"):
        group = _dict(deltas.get(key))
        facts = _fields(group, sorted(set(group) - {"means"}))
        if facts:
            yield f"{key} {facts}"
        means.append(_dict(group.get("means")))

    def target_mean(label):
        """本站均值为空且窗口内读数都带标记时写明原因，不留给模型猜是不是缺测。"""
        value = means[0].get(label)
        if _present(value) or low is None or high is None:
            return value
        readings = [f"{at:%H:%M} {_marked_reading(row, label)}" for at, row in sorted(monitor.items())
                    if low <= at <= high and _marked_reading(row, label)]
        if not readings:
            return value
        return ("—（窗口内读数带标记，未计入均值：" + "、".join(readings[:3])
                + ("…" if len(readings) > 3 else "") + "）")

    values = means + [_dict(deltas.get(key)) for key in (
        "nearby_station_delta", "nearby_station_delta_pct", "same_city_delta", "same_city_delta_pct")]
    order = [p for p in _list(deltas.get("pollutant_order")) if isinstance(p, str) and p]
    pollutants = list(dict.fromkeys(order + sorted({p for group in values for p in group})))
    if any(values):
        yield from _table(["污染物", "本站均值", "邻站均值", "全市其余均值", "本站−邻站", "邻站Δ%", "本站−全市其余", "全市其余Δ%"],
                          [[p, target_mean(p), *(group.get(p) for group in values[1:])] for p in pollutants])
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
        yield ("事件及前后逐小时对齐 event_hourly_alignment（本站 target，邻站 nearby 为邻站均值；"
               "— 表示该侧无可用值；形如 985(Hsp) 的本站值是带数据标记的原始读数，取自 monitoring，未参与对比计算）")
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

            def cells(time_text, sides, extra):
                at = presence.parse_time(time_text)
                row = [time_text]
                for p in names:
                    for side in used:
                        value = _dict(sides.get(side)).get(p)
                        if not _present(value) and side == "target" and at is not None:
                            value = _marked_reading(monitor.get(at), p) or None
                        row.append(value)
                if len(headers) > 1 + len(names) * len(used):
                    row.append(_cell(extra))
                return row

            yield from _table(headers, [cells(*item) for item in table])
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


def _alarm_description(row):
    return str(row.get("descriptionDE") or row.get("description") or row.get("alarmContent")
               or row.get("content") or row.get("alarmType") or "未分类告警").strip()


def _alarm_time(row):
    return row.get("lauchTime") or row.get("alarmTime")


def _alarm_level(row):
    return str(row.get("criticalLevelStr") or row.get("alarmGrade") or row.get("alarmLevelStr") or "").strip()


def _alarm_rows(name, source):
    """一个来源里的告警记录。结构不是告警列表时返回 None，由来源页按原样输出。"""
    data = source.get("data")
    if name in ("instrument_status", "environment"):
        alarms = _dict(source.get("gate")).get("alarms")
        return alarms if isinstance(alarms, list) else None
    if name == "acquisition_alarm":
        return data if isinstance(data, list) else None
    if name == "station_alarm" and isinstance(data, list):
        rows = []
        for item in data:
            logs = _dict(_dict(item).get("result")).get("alarmLogs")
            if not isinstance(logs, list):
                return None
            rows.extend(_list(logs))
        return rows
    return None


def _merge_alarms(sources, feeds):
    """各来源的告警记录按「告警内容 + 告警时间」合并成一次告警。

    平台把一次告警写成触发行和恢复行两笔（恢复行带真实 resumeTime，触发行是 1900 年哨兵），
    告警持续期间还每小时补一行触发行（告警时间不变、末次检测递增），同一告警又会出现在
    站房、数采和闸门多个来源里。只有内容与告警时间都相同才并作一次：一次告警就是一个键，
    恢复时间取各来源里真实出现过的，末次检测取最晚的。告警时间解析不了的记录单列，不丢。
    """
    events = {}
    order = []
    unparsed = {}
    counts = {}
    for name in feeds:
        source = _dict(sources.get(name))
        rows = _alarm_rows(name, source)
        if rows is None or not rows:
            continue
        counts[name] = len(rows)
        for row in rows:
            at = presence.parse_time(_alarm_time(row)) if isinstance(row, dict) else None
            if at is None:
                unparsed.setdefault(name, []).append(row)
                continue
            key = (_alarm_description(row), at)
            if key not in events:
                events[key] = {"recovered": {}, "last_detect": None, "level": "", "category": "",
                               "feeds": [], "stations": set()}
                order.append(key)
            event = events[key]
            if name not in event["feeds"]:
                event["feeds"].append(name)
            station = str(row.get("stationCode") or "").strip()
            if station:
                event["stations"].add(station)
            if _alarm_recovery_state(row) == "已恢复":
                resumed = str(row.get("resumeTime")).strip()
                # 各来源的时间格式不同（T 与空格分隔），按解析后的时刻去重，展示时再写成时分秒。
                event["recovered"][presence.parse_time(resumed) or resumed] = resumed
            detect = presence.parse_time(row.get("lastDetectTime"))
            if detect is not None and (event["last_detect"] is None or detect > event["last_detect"]):
                event["last_detect"] = detect
            event["level"] = event["level"] or _alarm_level(row)
            event["category"] = event["category"] or str(row.get("source") or "").strip()
    if "environment" in counts:
        # 动环闸门里的告警按采集口径就是动环类；这些行没有 source 字段。
        for event in events.values():
            event["category"] = event["category"] or ("动环监控" if "environment" in event["feeds"] else "")
    stations = {code for event in events.values() for code in event["stations"]}
    return {"events": events, "order": order, "unparsed": unparsed, "counts": counts,
            "multi_station": len(stations) > 1}


def _moment_text(moment, same_day=None):
    if moment is None:
        return ""
    return f"{moment:%H:%M:%S}" if same_day is not None and moment.date() == same_day.date() else f"{moment:%m-%d %H:%M:%S}"


def _occurrence_text(event, at, multi_station=False):
    """一次告警写成「时刻（恢复 …）」；仍未恢复的带上末次检测，说明它持续到了什么时候。"""
    text = _moment_text(at)
    if multi_station and event["stations"]:
        text = f"[{'/'.join(sorted(event['stations']))}] {text}"
    recovered = sorted(event["recovered"], key=lambda moment: moment if isinstance(moment, datetime) else at)
    if recovered:
        shown = [_moment_text(moment, at) if isinstance(moment, datetime) else event["recovered"][moment]
                 for moment in recovered]
        return f"{text}（恢复 {'、'.join(shown[:4])}{'…' if len(shown) > 4 else ''}）"
    detect = event["last_detect"]
    tail = f"；末次检测 {_moment_text(detect, at)}" if detect and detect > at else ""
    return f"{text}（未恢复{tail}）"


def _alarm_event_lines(events, keys, multi_station=False):
    """逐次列出：按来源分类、告警内容分组，同一内容的各次写在一行。"""
    groups = {}
    for key in keys:
        event = events[key]
        groups.setdefault((event["category"], key[0], event["level"]), []).append(key[1])
    ordered = sorted(groups, key=lambda group: min(groups[group]))
    for category in dict.fromkeys(group[0] for group in ordered):
        if category:
            yield f"## 来源：{category}"
        for group in (item for item in ordered if item[0] == category):
            label = group[1] + (f"（{group[2]}）" if group[2] else "")
            body = "；".join(_occurrence_text(events[(group[1], at)], at, multi_station)
                             for at in sorted(groups[group]))
            yield f"- {label}：{body}"


def _alarm_summary_lines(events, keys):
    """窗口外告警按内容分组列出每次的时刻与恢复状态，不展开原文。"""
    groups = {}
    for at, description in ((key[1], key[0]) for key in keys):
        groups.setdefault((events[(description, at)]["category"], description), []).append(at)
    for (_category, description), times in sorted(groups.items(), key=lambda item: min(item[1])):
        times = sorted(times)
        total = len(times)
        recovered = sum(1 for at in times if events[(description, at)]["recovered"])
        if recovered == total:
            state = "均已恢复" if total > 1 else "已恢复"
        elif not recovered:
            state = "均未恢复" if total > 1 else "未恢复"
        else:
            state = f"已恢复 {recovered}、未恢复 {total - recovered}"
        moments = "、".join(_moment_text(at) for at in times)
        yield f"- {description}：{moments}，共 {total} 次（{state}）"


def _alarm_digest_lines(merged, sources, package):
    events, order = merged["events"], merged["order"]
    counts = merged["counts"]
    for name, count in counts.items():
        source = _dict(sources.get(name))
        text = f"{SOURCE_TITLES.get(name, name)}（{name}）：{count} 条记录"
        summary = _fields(source, ("summary", "message"))
        if summary:
            text += f"；{summary}"
        time_range = _list(_dict(source.get("metadata")).get("time_range"))
        if len(time_range) == 2:
            text += f"；查询范围 {time_range[0]}—{time_range[1]}"
        yield text
    for index, item in enumerate(_list(_dict(sources.get("station_alarm")).get("data"))):
        item = _dict(item)
        result = _dict(item.get("result"))
        if item.get("error"):
            yield f"station_alarm data[{index}]：{_fields(item, ('station', 'error'))}"
        statistics = _list(result.get("alarmStatistics"))
        if statistics:
            yield "站房告警平台统计（含被过滤的非诊断告警）：" + "、".join(
                f"{_dict(entry).get('name')} {_dict(entry).get('count')}" for entry in statistics)
    total = sum(counts.values())
    yield (f"以上共 {total} 条记录，按「告警内容+告警时间」去重为 {len(order)} 次告警"
           f"（其余 {total - len(order)} 条是其他来源的同一告警、持续期间的补报或触发/恢复配对，不再重复列出）；"
           "逐条原文见各来源文件。")
    stations = {code for event in events.values() for code in event["stations"]}
    if len(stations) == 1:
        yield f"站码={next(iter(stations))}（全部相同）"
    multi_station = merged["multi_station"]
    if merged["unparsed"]:
        yield "## 告警时间无法解析的记录（原样保留）"
        for rows in merged["unparsed"].values():
            yield from _records(rows, _ALARM)
    alignment = presence.align(sources, package)
    if alignment is None:
        yield "线索时刻不可用，无法按临近时段筛选：以下列出全部告警。"
        yield from _alarm_event_lines(events, order, multi_station)
        return
    margin = timedelta(minutes=ALARM_DIGEST_WINDOW_MINUTES)
    low, high = alignment.start - margin, alignment.end + margin

    def near(key):
        event, at = events[key], key[1]
        detect = event["last_detect"]
        # 此前发生、到现在仍未恢复且末次检测落在时段内的告警同样相关（如持续离线、通讯失败）。
        return low <= at <= high or (bool(detect) and not event["recovered"] and detect >= low)

    hits = [key for key in order if near(key)]
    rest = [key for key in order if key not in hits]
    yield (f"## 线索前后{presence.window_text(ALARM_DIGEST_WINDOW_MINUTES)}内（{low:%m-%d %H:%M}—{high:%m-%d %H:%M}，"
           f"含此前发生且仍未恢复的告警）：{len(hits)} 次" + ("，逐次列出" if hits else ""))
    yield from _alarm_event_lines(events, hits, multi_station)
    if rest:
        yield (f"## 该时段之外另有 {len(rest)} 次告警（不解释本次线索，仅列出时刻；原文见来源文件）")
        yield from _alarm_summary_lines(events, rest)


def _gate_rest_lines(source, alarm_pages):
    """闸门的判定条件留在来源页；闸门里的告警只出现在去重汇总页。"""
    gate = _dict(source.get("gate"))
    rest = {key: item for key, item in gate.items() if key != "alarms"}
    if _present(rest):
        yield "gate=" + _cell(rest)
    alarms = _list(gate.get("alarms"))
    if alarms and alarm_pages:
        yield f"gate.alarms 共 {len(alarms)} 条，已并入诊断告警汇总（{'、'.join(alarm_pages)}），本页不再重复。"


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
    """线索时刻前后临近时段内的门禁记录、可查看的抓拍图片单独列出，供运维进站核验优先阅读。

    窗口取线索前后各 NEAR_MINUTES（与入口页「在场与工单对齐」同一口径）：触发后才到场的运维
    （如接报警后进站处置）同样要列出。每条注明相对线索的时刻。
    安防抓拍只列已缓存图片的记录（模型读图片路径就能看画面）；没有图片的抓拍时间已在
    上方的时间串里，不再逐行重复一遍。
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
        if name == "video" and not str(row.get("image_path") or "").strip():
            continue
        at = presence.parse_time(row.get(time_key))
        if at is None or at not in near_times:
            continue
        hits.append((at, {**row, "相对线索": alignment.relation(at)}))
    if not hits:
        return
    hits.sort(key=lambda item: item[0])
    moment = f"线索时刻（{alignment.end:%Y-%m-%d %H:%M:%S}）前后{presence.window_text()}内"
    if name == "video":
        yield (f"## {moment}已缓存的抓拍图片，共 {len(hits)} 条"
               "（运维进站优先核验：用 read_file 读取图片路径查看画面）")
    else:
        yield f"## {moment}的门禁记录（运维进站优先核验：看人员姓名）"
    yield from _records([row for _at, row in hits], (("相对线索", "相对线索"),) + _COLUMNS.get(name, ()))


# 抓拍列表只有这三列逐行不同时才压成时间串；带画面描述、处理结果等信息的行仍逐行成表。
_VIDEO_COMPACT = {"ID", "时间", "抓拍图片 image_path"}


def _video_lines(rows, alignment):
    """同质的抓拍列表压成时间串；不适合压缩时返回 None，调用方照常逐行成表。

    一天几十上百条人脸抓拍逐行成表要好几页，研判要的只是「哪些时段有人在、离线索多近、
    哪几张图能看」。按间隔 30 分钟分段，每段写明首末时刻与相对线索的位置，段内只列 ID 与时间。
    """
    if not isinstance(rows, list) or len(rows) < 2 or not all(isinstance(row, dict) for row in rows):
        return None
    selected = [(key, label) for key, label in _COLUMNS["video"] if any(key in row for row in rows)]
    if not selected or not all(any(key in row for key, _ in selected) for row in rows):
        return None
    headers, _folded, notes = _fold_columns([label for _, label in selected],
                                            [[row.get(key) for key, _ in selected] for row in rows])
    if not set(headers) <= _VIDEO_COMPACT:
        return None
    moments = [(presence.parse_time(row.get("captured_at")), row) for row in rows]
    if any(at is None for at, _ in moments):
        return None
    moments.sort(key=lambda item: item[0])
    lines = list(notes)
    relation = ""
    if alignment:
        relation = f"；已注明相对线索的时刻，线索前后{presence.window_text()}内的抓拍优先核验"
    lines.append(f"安防告警 {len(rows)} 条，间隔超过 30 分钟另起一段，每段只列 ID 与时间{relation}；有图片的见下方")
    runs = []
    for at, row in moments:
        if runs and (at - runs[-1][-1][0]).total_seconds() <= 1800:
            runs[-1].append((at, row))
        else:
            runs.append([(at, row)])

    def mark(at):
        return f"（{alignment.relation(at)}）" if alignment else ""

    for run in runs:
        first, last = run[0][0], run[-1][0]
        if len(run) == 1:
            lines.append(f"{_moment_text(first)}{mark(first)}，ID {_cell(run[0][1].get('id', run[0][1].get('alarm_id')))}")
            continue
        items = "、".join(f"{_cell(row.get('id', row.get('alarm_id')))} {_moment_text(at, first)}"
                         for at, row in run)
        lines.append(f"{_moment_text(first)}{mark(first)}—{_moment_text(last, first)}{mark(last)}，"
                     f"共 {len(run)} 条：{items}")
    return lines


def _feed_lines(name, source, alarm_pages):
    """告警类来源自己的摘要页：只留非告警内容，并指明告警明细并到了哪一页；没有可写内容时不出页。

    数采、站房两个来源只有告警明细，全部进汇总页，连状态行也在汇总页开头写一遍，这里不出页；
    仪器状态与动环还有各自的序列/异常行，出一页并指向汇总页。
    """
    data = source.get("data")
    rows = _alarm_rows(name, source)
    if name in ("instrument_status", "environment"):
        if not _present(data):
            # 只有闸门告警、没有数据：告警已在汇总页，这里没有别的可写。
            return
    elif rows is None:
        # 数采/站房不是告警列表结构（旧包、失败返回）：按原样输出，不猜。
        if not _present(data):
            return
        yield _fields(source, ("status", "record_count", "summary"))
        yield _count_note(source.get("record_count"), data)
        yield from _records(data, _COLUMNS.get(name, ()))
        return
    else:
        return
    yield _fields(source, ("status", "record_count", "summary"))
    metadata = _without_provenance(source.get("metadata"))
    if _present(metadata):
        yield "metadata=" + _cell(metadata)
    if name == "instrument_status" and isinstance(data, dict):
        yield from _instrument(data)
        yield from _gate_rest_lines(source, alarm_pages)
    elif name == "environment" and isinstance(_dict(data).get("tableData"), list):
        yield from _gate_rest_lines(source, alarm_pages)
        table = data["tableData"]
        marked = [row for row in table if isinstance(row, dict)
                  and str(row.get("mark", row.get("Mark", "")) or "").strip().upper() not in {"", "N"}]
        summary = {key: data.get(key) for key in ("normal_record_count", "abnormal_mark_available") if key in data}
        yield f"动环查询摘要：返回 {len(table)} 条，带非 N 标记异常 {len(marked)} 条；metadata={_cell(summary)}"
        if marked:
            yield "动环异常记录（仅异常项）："
            yield from _records(marked, (_TIME, ("timepoint", "时间"), ("stationName", "站名"),
                                         ("pollutantCode", "指标码"), ("itemCode", "指标码"), ("itemName", "指标"),
                                         ("monValue", "值"), ("value", "值"), ("unit", "单位"), ("mark", "标记")))
        else:
            yield "没有需要展开的动环异常行；不将未采集数据或缺少 mark 的行解释为正常。"
    else:
        yield from _gate_rest_lines(source, alarm_pages)
        yield _count_note(source.get("record_count"), data)
        yield from _records(data)


def _span(start, end):
    if start == end:
        return f"{start:%m-%d %H:%M}"
    if start.date() == end.date():
        return f"{start:%m-%d %H:%M}—{end:%H:%M}"
    return f"{start:%m-%d %H:%M}—{end:%m-%d %H:%M}"


def _flagged(key, value):
    """污染物数据标记非空且不是 N（正常）才算带标识。"""
    return str(key).lower().endswith("_mark") and _present(value) and str(value).strip().upper() != "N"


def _flag_ranges(rows):
    """五分钟标识按连续时段合并：相邻两点标识相同就写成一段，校准/跨度检查的起止一目了然。"""
    spans = []
    loose = []
    for row in rows:
        if not isinstance(row, dict):
            loose.append(_cell(row))
            continue
        flags = sorted({f"{str(key)[:-5].lower()}={value}" for key, value in row.items()
                        if _flagged(key, value)})
        if not flags:
            continue
        when = row.get("timePoint") or row.get("TimePoint") or row.get("time")
        at = presence.parse_time(when)
        if at is None:
            loose.append(f"{when} " + "；".join(flags))
        elif spans and spans[-1][2] == flags and timedelta(0) < at - spans[-1][1] <= timedelta(minutes=5):
            spans[-1][1] = at
        else:
            spans.append([at, at, flags])
    for start, end, flags in spans:
        yield f"{_span(start, end)} " + "；".join(flags)
    yield from loose


def _source_lines(name, source, package):
    data = source.get("data")
    yield _fields(source, ("status", "record_count", "summary"))
    metadata = _without_provenance(source.get("metadata"))
    if _present(metadata):
        yield "metadata=" + _cell(metadata)
    if name == "comparison":
        target = source.get("target_station_code") or _dict(package.get("event_context")).get("site_id")
        yield _fields(source, ("target_station_code", "selection_note", "nearest_station_code"))
        yield from _records(source.get("comparison_stations"), (("station_code", "站码"), ("station_name", "站名"),
                            ("distance_km", "距离km"), ("is_nearest", "最近邻站")))
        if _present(source.get("regional_deltas")):
            monitoring = _dict(_dict(package.get("sources")).get("monitoring"))
            yield from _regional(source["regional_deltas"],
                                 _monitoring_index(_monitoring_rows(monitoring.get("data")), target))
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
        flagged = [row for row in _list(five.get("data")) if isinstance(row, dict)
                   and any(_flagged(key, value) for key, value in row.items())]
        if five:
            yield ("五分钟标识：" + str(five.get("status") or "未知")
                   + (f"（{len(flagged)} 个五分钟点带标识，按连续时段合并）" if flagged else ""))
            yield from _flag_ranges(flagged)
    else:
        if isinstance(data, dict) and isinstance(data.get("list"), list):
            yield _fields(data, sorted(set(data) - {"list"}))
            yield _count_note(data.get("total"), data["list"])
            data = data["list"]
        yield _count_note(source.get("record_count"), data)
        compact = _video_lines(data, presence.align(_dict(package.get("sources")), package)) if name == "video" else None
        yield from compact if compact is not None else _records(data, _COLUMNS.get(name, ()))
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
        yield (f"{presence.window_text()}窗口命中：门禁{len(alignment.doors_near)}条、抓拍"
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


def _key_readings(sources, package):
    """线索所在整点及其前一个整点的本站读数（原始值，带数据标记）与邻站同期均值。

    研判最常回查的就是这几个数字（报警值是不是标记值、邻站同不同步），原先散在监测页和
    对比页里，对比页还把带标记的值留成「—」；放回导读首页，模型不必为它们翻页。
    """
    alignment = presence.align(sources, package)
    if alignment is None:
        return
    site = _dict(package.get("event_context")).get("site_id")
    monitor = _monitoring_index(_monitoring_rows(_dict(sources.get("monitoring")).get("data")), site)
    if not monitor:
        return
    nearby = {}
    for row in _list(_dict(_dict(sources.get("comparison")).get("regional_deltas")).get("event_hourly_alignment")):
        at = presence.parse_time(_dict(row).get("time"))
        if at is not None:
            nearby[at] = _dict(_dict(row).get("nearby"))
    hour = alignment.start.replace(minute=0, second=0, microsecond=0)
    hours = sorted({hour - timedelta(hours=1), hour,
                    alignment.end.replace(minute=0, second=0, microsecond=0)})
    lines = []
    for at in hours:
        row = monitor.get(at)
        if row is None:
            continue
        mine = [f"{label} {_cell(row.get(key))}" for key, label in _POLLUTANTS
                if _present(row.get(key)) and _cell(row.get(key)) != "—"]
        text = f"{at:%m-%d %H:%M} 本站 " + ("、".join(mine) if mine else "无常规污染物读数")
        peers = [f"{label} {_cell(nearby[at].get(label))}" for _key, label in _POLLUTANTS
                 if _present(nearby.get(at, {}).get(label))]
        if peers:
            text += "；邻站 " + "、".join(peers)
        lines.append(text)
    if lines:
        # 线索所在小时没有监测行时不留空标题。
        yield "## 线索时刻读数（本站原始值，括号内是数据标记；邻站为同期均值）"
        yield from lines


def _index_lines(package, names, pages):
    sources = _dict(package.get("sources"))
    statuses = _dict(package.get("source_status"))
    yield _fields(package, ("event_id", "collected_at", "status", "missing_sources"))
    context = _dict(package.get("event_context"))
    yield _fields(context, ("site_id", "site_name", "primary_clue_tag"))
    yield _windows(package.get("time_windows"))
    yield from _key_readings(sources, package)
    # 各来源的状态、条数在下方来源表里逐行都有；首页只点出没成功的，给线索时刻读数让位。
    troubled = []
    for name in names:
        source = _dict(sources.get(name))
        state = source.get("status") or statuses.get(name) or "未知"
        if state not in ("success", "empty"):
            troubled.append(f"{name}:{state}/{source.get('record_count', '—')}")
    if troubled:
        yield "未成功来源：" + "；".join(troubled)
    legend = _dict(_dict(sources.get("monitoring")).get("mark_definitions"))
    if legend:
        yield "本站监测标识：" + "；".join(f"{code}={meaning}" for code, meaning in legend.items())
    yield from _panorama(sources, package)
    yield from presence.alignment_lines(presence.align(sources, package))
    comparison = _dict(package.get("alarm_comparison"))
    if comparison:
        merged = any("alarm_digest" in file for files in pages.values() for file in files)
        yield (f"站房/数采诊断明细 {comparison['station_record_count']}/{comparison['acquisition_record_count']} 条；"
               f"时段重叠 {comparison['event_overlap_count']} 条（按取证小时计，未跨源去重）"
               + ("；摘要已把各来源告警按内容与时间去重合并" if merged else "") + "。")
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
        # 成功且已有摘要页（或明细并入了汇总页）的来源不再在首页重复 summary（摘要页首行都会再写一遍）：
        # 首页要留给「在场与工单对齐」，整页保持在 read_file 的 2000 字符预览以内。
        # 为空、失败、未采集与部分成功的来源没有可读正文，仍在这里写明原因。
        paged = source.get("status") == "success" and (
            any(item.startswith("digest-") for item in files) or ALARM_POINTER in files)
        if source:
            summary = (_fields(source, ("message", "error", "reason")) if paged
                       else _fields(source, ("summary", "message", "error", "reason")))
        else:
            summary = sources.get(name)
        rows.append([f"{name}（{title}）" if title else name, "、".join(files) or "—",
                     source.get("status") or statuses.get(name), source.get("record_count"), summary])
    if pages.get(ALARM_DIGEST_NAME):
        # 汇总页单列一行，排在它覆盖的第一个来源之前；各来源行不重复罗列它的文件名。
        feeds = [name for name in ALARM_FEEDS if name in pages.get(ALARM_FEEDS_KEY, ())]
        position = names.index(feeds[0]) if feeds else len(rows)
        rows.insert(position, [f"诊断告警汇总（{'、'.join(feeds) or '告警类来源'} 去重合并）",
                               "、".join(pages[ALARM_DIGEST_NAME]), "—", "—", "—"])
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
            # 闸门里的告警明细在诊断告警汇总页，这里只写判定条件。
            gate = {key: item for key, item in _dict(source["gate"]).items() if key != "alarms"}
            gates.append(f"sources.{name}.gate={_cell(gate)}")
    return gates


def _has_records(data):
    """data 里是否有任何记录行；空列表或只装着空列表的 dict（如门禁的空分页）都不算。"""
    if isinstance(data, dict):
        return any(_has_records(value) for value in data.values())
    return isinstance(data, list) and bool(data)


def build_evidence_digest(package: dict) -> list[dict]:
    """只引用包内事实。先构建各来源实际分片，再由固定入口列出来源与摘要文件。"""
    if not isinstance(package, dict) or not package:
        return []
    sources = _dict(package.get("sources"))
    names = [name for name in SOURCE_TITLES if name in sources] + sorted(set(sources) - set(SOURCE_TITLES))
    sections = []
    pages = {}
    section_number = 0
    merged = _merge_alarms(sources, [name for name in ALARM_FEEDS if name in names])
    alarm_pages: list[str] = []
    merged_emitted = False
    for name in names:
        source = _dict(sources[name])
        if name in ALARM_FEEDS and not merged_emitted:
            # 去重汇总页排在第一个告警类来源之前，来源页里才能直接写出它的文件名。
            merged_emitted = True
            if merged["counts"]:
                section_number += 1
                built = list(_section(
                    f"digest-{section_number:02d}-{ALARM_DIGEST_NAME}", ALARM_DIGEST_TITLE,
                    "index.json → sources.<来源名>.gate.alarms，sources/station_alarm.json、sources/acquisition_alarm.json → data",
                    _alarm_digest_lines(merged, sources, package)))
                alarm_pages = [item["name"] + PAGE_SUFFIX for item in built]
                pages[ALARM_DIGEST_NAME] = list(alarm_pages)
                pages[ALARM_FEEDS_KEY] = list(merged["counts"])
                sections.extend(built)
        if name in ALARM_FEEDS:
            lines = list(_feed_lines(name, source, alarm_pages))
            if not any(line[1] if isinstance(line, tuple) else line for line in lines):
                # 明细全在汇总页的来源不出空页，来源表里指向汇总页那一行。
                if name in merged["counts"]:
                    pages[name] = [ALARM_POINTER]
                continue
        elif not _present(source.get("data")) and not (name == "comparison" and _present(source.get("regional_deltas"))):
            continue
        elif source.get("status") == "empty" and not source.get("record_count") and not _has_records(source.get("data")):
            # 查询成功但没有记录（门禁常如此）：来源表里那一行已写明，不再出一页只有状态行的摘要。
            continue
        else:
            lines = _source_lines(name, source, package)
        section_number += 1
        filename = source_file_name(name)
        ref = f"index.json → sources.{name}"
        if "data" in source:
            ref += f"，sources/{filename} → data"
        if name == "comparison":
            ref += "，index.sources.comparison.regional_deltas"
        base = f"digest-{section_number:02d}-{filename[:-5]}"
        built = list(_section(base, SOURCE_TITLES.get(name, "其他来源"), ref, lines))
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
    71 个事件的最新证据包导读都停在旧格式，只重启不换页，研判读到的仍是旧视图）；
    新渲染不再产出的旧页一并删掉，否则模型按旧文件名还能读到被瘦身掉的明细。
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
    current = {f"{entry['name']}{PAGE_SUFFIX}" for entry in entries}
    for path in dir_path.glob(f"digest-*{PAGE_SUFFIX}"):
        if path.name in current:
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("smart_event_digest_stale_page_kept", path=str(path), error=str(exc))
    return manifest[::-1]

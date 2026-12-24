"""江苏监测标识。原始码保留大小写，尤其 R（突变）和 r（不变）。"""
import re
from datetime import timedelta

from app.services.jiangsu_smart_event_automation import parse_time

SILENT = {
    "M": "设备维护", "PZ": "零点检查", "PS": "跨度检查", "AS": "精度检查",
    "CZ": "零点校准", "CS": "跨度校准", "TZS": "检定零点漂移", "TSS": "检定跨度漂移",
    "TSL": "检定多点跨度", "TSR": "检定跨度重现性", "PF": "流量检查",
    "PM": "质量检查", "PT": "温度压力校准",
}
DEFINITIONS = {
    **SILENT, "D": "分析仪器离线（查询页另标有效数据不足）", "W": "等待数据恢复",
    "H": "有效数据不足", "E": "有效数据不足", "RM": "审核无效或已删除", "ZO": "已归零数据",
    "Re": "仪器回补数据", "B": "运行不良", "BB": "连接不良", "R": "数据突变",
    "r": "数据不变", "HSp": "数据超上限", "LSp": "数据超下限", "PCB": "跨度检查不通过",
    "GCE": "关闭源气失败", "LT": "缺仪器温度", "LP": "缺仪器压力", "NT": "无温度值",
    "NP": "无压力值", "N": "正常",
}
_ALIASES = {code.upper(): code for code in DEFINITIONS if code not in ("R", "r")}
_ALIASES.update({name: code for code, name in SILENT.items()})
_ALIASES.update({"维护": "M", "仪器维护": "M"})


def factor(key):
    return re.sub(r"[._]", "", key.upper())


def tokens(value):
    for raw in re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]+", str(value or "")):
        code = _ALIASES.get(raw.upper(), raw)
        yield raw, code


def row_marks(row):
    """兼容宽表独立标识列及数值中括号附带的标识。"""
    for key, value in row.items():
        if key.lower().endswith("_mark"):
            yield key[:-5], value
        elif factor(key) in {"SO2", "NO2", "CO", "O3", "PM25", "PM10", "NO", "NOX"}:
            for mark in re.findall(r"[（(]([^()（）]{1,40})[）)]", str(value or "")):
                yield key, mark


def annotate(data):
    legend = {}
    for kind in ("station_hour", "station_5minute"):
        for row in data[kind].get("data") or []:
            if not isinstance(row, dict):
                continue
            for _, value in row_marks(row):
                for raw, code in tokens(value):
                    legend[raw] = DEFINITIONS.get(code, "未知标识")
    return legend


def maintenance_index(package, site):
    source = (package.get("sources") or {}).get("monitoring") or {}
    data = source.get("data")
    result = {"five": {}, "hour": {}}
    if not isinstance(data, dict) or not site:
        return result
    for kind, key in (("station_5minute", "five"), ("station_hour", "hour")):
        part = data.get(kind) or {}
        if not isinstance(part, dict) or not part.get("success"):
            continue
        for row in part.get("data") or []:
            if not isinstance(row, dict):
                continue
            station = row.get("stationCode") or row.get("code") or (part.get("metadata") or {}).get("station_code")
            when = parse_time(row.get("timePoint") or row.get("TimePoint") or row.get("time"))
            if not when or str(station).upper() != str(site).upper():
                continue
            stamp = when.astimezone().strftime("%Y-%m-%d %H:%M" if key == "five" else "%Y-%m-%d %H")
            for name, value in row_marks(row):
                codes = {code for _, code in tokens(value) if code in SILENT}
                if codes:
                    marked = result[key].setdefault(stamp, {})
                    marked[factor(name)] = sorted(codes.union(marked.get(factor(name), [])))
    return result


def silent_marks(index, when, factors):
    """优先取告警时刻或其所在五分钟区间的结束点，小时作补充。"""
    if not factors:
        return None
    local = when.astimezone()
    end = local.replace(second=0, microsecond=0) + timedelta(minutes=(-local.minute) % 5)
    if end < local:
        end += timedelta(minutes=5)
    for kind, stamp in (("five", end.strftime("%Y-%m-%d %H:%M")), ("hour", local.strftime("%Y-%m-%d %H"))):
        found = index.get(kind, {}).get(stamp, {})
        if all(found.get(f) for f in factors):
            return {"source": kind, "time": stamp, "marks": {f: found[f] for f in factors}}
    return None

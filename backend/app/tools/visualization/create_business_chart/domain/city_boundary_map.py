"""Generic China city-level boundary choropleth renderer (chart_type: city_boundary_map).

全国任意城市集合的行政区填色地图：按 adcode/城市名匹配全国边界资产，视野随数据
自适应。本模块自包含分级/配色常量，不依赖任何项目专用地图实现。

render_mode="idw" 为插值示意面：采样点既可以是城市点（行政区中心），也可以是带
longitude/latitude 的站点记录。着色范围由 clip_region 显式指定，默认取数据城市
（站点模式为站点所在行政区）并集，或按 idw_clip="land" 铺满视野内陆地。
"""

from __future__ import annotations

import base64
import json
from io import BytesIO
from pathlib import Path
from typing import Any

import matplotlib.patheffects as path_effects
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.colors import to_rgb
from matplotlib.patches import Patch, Polygon as MplPolygon
from matplotlib.path import Path as MplPath

from app.services.map_assets import resolve_province_adcode
from app.tools.visualization.create_business_chart.text import normalize_matplotlib_label_text
from app.utils.environment_charts import AQI_COLORS
from app.utils.font_utils import apply_font_to_figure, configure_chinese_font

DEFAULT_BOUNDARY_ASSET = Path(__file__).resolve().parents[1] / "assets" / "china_city_boundaries.geojson"
# HJ 633-2026 appendix-A six-level palette, shared with execute_python charts.
COLORS = list(AQI_COLORS)
LEVELS = (50, 100, 150, 200, 300)
# HJ 633-2026 concentration breakpoints at IAQI 50/100/150/200/300.
# CO is mg/m3; the other pollutants are ug/m3. AQI itself uses LEVELS above.
CONCENTRATION_BREAKS = {
    "PM2_5": (35, 60, 115, 150, 250),
    "PM10": (50, 120, 250, 350, 420),
    "SO2": (50, 150, 475, 800, 1600),
    "NO2": (40, 80, 180, 280, 565),
    "CO": (2, 4, 14, 24, 36),
    "O3_8h": (100, 160, 215, 265, 800),
}
LEVEL_LABELS = ("优", "良", "轻度", "中度", "重度", "严重")
# 适用 HJ 633-2026 六级标准配色与等级图例的指标白名单：AQI 与六参数。
# 其他指标（VOCs、苯系物等）无标准分级，不得自动套用标准等级色与等级图例；
# 仅在调用方显式提供自定义 breaks 时以中性色带 + 数值区间图例渲染。
STANDARD_SIX_LEVEL_METRICS = frozenset({"AQI", "PM2_5", "PM10", "SO2", "NO2", "CO", "O3_8h"})
# 自定义分档（custom breaks）的中性连续色带：viridis 六档采样，与 HJ 633 等级色明显区分。
GENERIC_BAND_COLORS = ("#440154", "#414487", "#2a788e", "#22a884", "#7ad151", "#fde725")
GROUP_PRIMARY_EDGE = "#111827"
GROUP_PRIMARY_WIDTH = 1.4
GROUP_SECONDARY_EDGE = "#475569"
GROUP_SECONDARY_WIDTH = 0.65

# 可选 IDW 插值示意模式（render_mode="idw"）：城市点/站点点反距离加权插值的默认参数与底线。
IDW_POWER = 2.0
IDW_GRID_STEPS = 520
IDW_MIN_POINTS = 8
IDW_ROW_CHUNK = 64  # 分块插值，控制峰值内存
IDW_DOT_MIN_GAP_DEG = 0.25  # 相邻采样点最小间距（度）：密邻城市省略点，避免与相邻标签挤占混淆
# 插值面裁剪口径：cities=仅目标(数据)城市并集，目标范围外留白（默认，防止外推色被误读为无数据城市有值）；
# land=视野内全部陆地沿海岸线连续铺满（参考主流 AQI 分布图观感，外推语义靠注记声明）。
IDW_CLIP_MODES = ("cities", "land")
# 站点种子（记录带经纬度）：站点全部画点、不抽稀；标签只标数值最高的前 N 个（options.label_top，0 关闭）。
IDW_STATION_LABEL_TOP = 10
# 站点落在边界要素外（简化边界的沿海站点等）时，按最近边界归属的容差（度）。
IDW_STATION_EDGE_TOLERANCE_DEG = 0.1
_LON_KEYS = ("longitude", "lon", "lng", "经度")
_LAT_KEYS = ("latitude", "lat", "纬度")


def _city_key(value: Any) -> str:
    """城市名归一化：去首尾空白与尾部"市"（行政区数据口径与数据源列名的桥）。"""
    text = str(value or "").strip()
    return text[:-1] if text.endswith("市") and len(text) > 1 else text


def _metric_key(metric: str) -> str:
    normalized = str(metric or "AQI").strip().upper().replace(".", "_")
    aliases = {
        "PM2_5": "PM2_5",
        "PM25": "PM2_5",
        "PM10": "PM10",
        "O3": "O3_8h",
        "O3_8H": "O3_8h",
        "O3_8H_24H": "O3_8h",
        "臭氧": "O3_8h",
        "二氧化硫": "SO2",
        "二氧化氮": "NO2",
        "一氧化碳": "CO",
    }
    return aliases.get(normalized, normalized)


def _color_index(value: float, breaks: list[float]) -> int:
    for index, threshold in enumerate(breaks):
        if value <= threshold:
            return index
    return len(breaks)


def _band_interval_labels(breaks: list[float]) -> tuple[str, ...]:
    """自定义分档的数值区间图例标签（不使用 HJ 633 等级词，避免暗示标准分级）。"""
    labels = [f"≤{breaks[0]:g}"]
    for index in range(1, len(breaks)):
        labels.append(f"{breaks[index - 1]:g}~{breaks[index]:g}")
    labels.append(f">{breaks[-1]:g}")
    return tuple(labels)


def _records(data: dict[str, Any]) -> list[dict[str, Any]]:
    records = data.get("records")
    if isinstance(records, list):
        return [r for r in records if isinstance(r, dict)]
    # 站点取数与目录合并后的自然形态：站点列表直接以 stations/points 落盘。
    for key in ("stations", "points"):
        items = data.get(key)
        if isinstance(items, list) and any(isinstance(item, dict) for item in items):
            return [item for item in items if isinstance(item, dict)]
    values = data.get("values") or data.get("aqi")
    cities = data.get("cities") or data.get("labels")
    if isinstance(values, list) and isinstance(cities, list):
        return [
            {"city": city, "value": value}
            for city, value in zip(cities, values, strict=False)
        ]
    return []


def _field_key(value: Any) -> str:
    """字段名归一：大小写、下划线与点号不敏感（pm25 / PM25 / PM2.5 / PM2_5 视为同一字段）。"""
    return str(value or "").strip().lower().replace("_", "").replace(".", "")


def _record_value(record: dict[str, Any], metric: str, *, explicit_metric: bool = False) -> float | None:
    """解析记录数值：metric 键名（原样 → 归一化别名）优先，再退到通用 value/浓度。

    AQI/aqi 只在调用方未显式指定 metric（默认 AQI）时当作通用键；显式 metric 缺失时
    返回 None 交由调用方计入未匹配，避免把 AQI 值当成其他污染物绘制。
    """
    metric_keys = (metric, metric.replace(".", "_"), metric.lower(), metric.upper())
    wanted = _field_key(metric)

    def _readable(raw: Any) -> bool:
        return raw is not None and str(raw).strip() != ""

    for key in metric_keys:
        try:
            if _readable(record.get(key)):
                return float(record[key])
        except (TypeError, ValueError):
            continue
    if wanted:
        for key, raw in record.items():
            if _field_key(key) != wanted or not _readable(raw):
                continue
            try:
                return float(raw)
            except (TypeError, ValueError):
                continue
    generic_keys = ("value", "浓度") if explicit_metric else ("value", "浓度", "AQI", "aqi")
    for key in generic_keys:
        try:
            if _readable(record.get(key)):
                return float(record[key])
        except (TypeError, ValueError):
            continue
    return None


def _record_adcode(record: dict[str, Any]) -> int | None:
    raw = record.get("adcode")
    if raw is None or str(raw).strip() == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _numeric_field(record: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        try:
            value = record.get(key)
            if value is not None and str(value).strip() != "":
                return float(value)
        except (TypeError, ValueError):
            continue
    return None


def _record_lonlat(record: dict[str, Any]) -> tuple[float, float] | None:
    """记录的经纬度（longitude/lon/lng + latitude/lat）；缺失、占位 (0, 0) 或越界返回 None。"""
    lon = _numeric_field(record, _LON_KEYS)
    lat = _numeric_field(record, _LAT_KEYS)
    if lon is None or lat is None:
        return None
    if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0) or (lon == 0 and lat == 0):
        return None
    return lon, lat


def _station_name(record: dict[str, Any]) -> str:
    for key in ("name", "station_name", "station"):
        text = str(record.get(key) or "").strip()
        if text:
            return text
    return ""


def _record_seed_value(
    record: dict[str, Any], metric: str, value_mode: str, *, explicit_metric: bool = False
) -> tuple[float | None, bool]:
    """解析参与渲染的数值；value_mode="mid" 时优先取区间 min~max 中值。

    返回 (数值, 是否取自中值)。区间字段缺失时回退到常规数值解析（计入回退）。
    """
    if value_mode == "mid":
        low = _numeric_field(record, ("min", "min_value", "value_min"))
        high = _numeric_field(record, ("max", "max_value", "value_max"))
        if low is not None and high is not None:
            return (low + high) / 2.0, True
    return _record_value(record, metric, explicit_metric=explicit_metric), False


def _resolve_breaks(data: dict[str, Any], options: dict[str, Any], metric_key: str) -> tuple[list[float], str]:
    raw_breaks = options.get("breaks") or data.get("breaks")
    try:
        if raw_breaks:
            breaks = [float(x) for x in raw_breaks]
            if sorted(breaks) != breaks or len(breaks) != 5:
                raise ValueError("breaks 必须包含 5 个递增阈值。")
            return breaks, "custom"
        if metric_key == "AQI":
            return list(LEVELS), "AQI"
        if metric_key in CONCENTRATION_BREAKS:
            return list(CONCENTRATION_BREAKS[metric_key]), "HJ 633-2026 concentration breakpoints"
    except (TypeError, ValueError) as exc:
        if isinstance(exc, ValueError) and "递增" in str(exc):
            raise
        raise ValueError("breaks 必须是数字数组。") from None
    raise ValueError(
        f"未内置指标 {metric_key} 的标准分级：HJ 633-2026 六级标准配色与等级图例仅适用 AQI 与六参数"
        "（PM2.5、PM10、O3、SO2、NO2、CO）；其他指标（如 VOCs）请提供 options.breaks"
        "（5 个递增阈值），将以中性色带与数值区间图例渲染，不使用标准等级色。"
    )


def _boundary_feature_collections(
    data: dict[str, Any], options: dict[str, Any]
) -> tuple[dict[int, dict], dict[str, dict], str, list[dict]]:
    """返回 (adcode索引, 城市名索引, 资产来源描述, 全部要素列表)。"""
    geojson = data.get("geojson") or options.get("geojson")
    if isinstance(geojson, dict):
        source = "inline_geojson"
        features = [
            f for f in geojson.get("features", []) if isinstance(f, dict)
        ]
    else:
        if not DEFAULT_BOUNDARY_ASSET.exists():
            raise ValueError(f"全国城市边界资产不存在：{DEFAULT_BOUNDARY_ASSET}")
        source = str(DEFAULT_BOUNDARY_ASSET)
        features = json.loads(DEFAULT_BOUNDARY_ASSET.read_text(encoding="utf-8")).get("features", [])
    by_adcode: dict[int, dict] = {}
    by_name: dict[str, dict] = {}
    for feature in features:
        if not isinstance(feature, dict):
            continue
        props = feature.get("properties") or {}
        if feature.get("geometry") and feature["geometry"].get("coordinates"):
            try:
                by_adcode[int(props.get("adcode"))] = feature
            except (TypeError, ValueError):
                pass
            name_key = _city_key(props.get("name"))
            if name_key and name_key not in by_name:
                by_name[name_key] = feature
    return by_adcode, by_name, source, features


def _feature_rings(feature: dict) -> list:
    geometry = feature.get("geometry") or {}
    coordinates = geometry.get("coordinates") or []
    if geometry.get("type") == "MultiPolygon":
        return [polygon[0] for polygon in coordinates if polygon]
    if geometry.get("type") == "Polygon":
        return [coordinates[0]] if coordinates and coordinates[0] else []
    return []


class _RingIndex:
    """边界外环索引：先按外包框粗筛，再做点在环内/最近边界判定（站点归属行政区用）。"""

    def __init__(self, features: list[dict]) -> None:
        self.features = features
        self.points: list[np.ndarray] = []
        self.owners: list[int] = []  # 环所属要素在 features 中的序号
        boxes = []
        for position, feature in enumerate(features):
            if not isinstance(feature, dict):
                continue
            for ring in _feature_rings(feature):
                pts = np.asarray(ring, dtype=float)
                if pts.ndim != 2 or len(pts) < 4 or pts.shape[1] < 2:
                    continue
                self.points.append(pts)
                self.owners.append(position)
                boxes.append((pts[:, 0].min(), pts[:, 0].max(), pts[:, 1].min(), pts[:, 1].max()))
        box = np.asarray(boxes, dtype=float).reshape(-1, 4)
        self.min_lon, self.max_lon, self.min_lat, self.max_lat = (box[:, index] for index in range(4))
        self.paths = [MplPath(pts) for pts in self.points]

    def containing(self, lon: float, lat: float) -> list[int]:
        """包含该点的要素序号（按要素顺序去重）。"""
        rough = (
            (self.min_lon <= lon) & (lon <= self.max_lon)
            & (self.min_lat <= lat) & (lat <= self.max_lat)
        )
        hits: list[int] = []
        for ring_index in np.nonzero(rough)[0]:
            if not self.paths[ring_index].contains_points(np.array([[lon, lat]]))[0]:
                continue
            owner = self.owners[ring_index]
            if owner not in hits:
                hits.append(owner)
        return hits

    def nearest_within(self, lon: float, lat: float, tolerance: float) -> int | None:
        """点不在任何环内时，返回距点不超过 tolerance（度）的最近边界所属要素序号。"""
        rough = (
            (self.min_lon - tolerance <= lon) & (lon <= self.max_lon + tolerance)
            & (self.min_lat - tolerance <= lat) & (lat <= self.max_lat + tolerance)
        )
        best_owner: int | None = None
        best_distance = tolerance
        for ring_index in np.nonzero(rough)[0]:
            pts = self.points[ring_index]
            distance = float(np.min(np.hypot(pts[:, 0] - lon, pts[:, 1] - lat)))
            if distance <= best_distance:
                best_distance = distance
                best_owner = self.owners[ring_index]
        return best_owner


def _belongs_to_province(feature: dict, province: int) -> bool:
    """要素是否属于该省：本身是省级要素（直辖市/港澳台），或 province_adcode 指向该省。"""
    properties = feature.get("properties") or {}
    for key in ("adcode", "province_adcode"):
        try:
            if int(properties.get(key)) == province:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _resolve_region_features(
    items: Any, by_adcode: dict[int, dict], by_name: dict[str, dict], features: list[dict]
) -> list[dict]:
    """把 clip_region（城市 adcode/城市名或省级 adcode/省名）解析为边界要素，按输入顺序去重。"""
    if isinstance(items, (str, int)):
        items = [items]
    if not isinstance(items, list) or not items:
        raise ValueError('clip_region 须为行政区数组，例如 ["广东"]、[440000] 或 ["广州市", 440300]。')
    resolved: list[dict] = []
    seen: set[int] = set()
    missing: list[str] = []
    for item in items:
        text = str(item).strip()
        adcode = _record_adcode({"adcode": text})
        found: list[dict] = []
        if adcode is not None and adcode in by_adcode:
            found = [by_adcode[adcode]]
        if not found:
            province = resolve_province_adcode(text)
            if province is not None:
                found = [
                    feature for feature in features
                    if isinstance(feature, dict) and _belongs_to_province(feature, province)
                ]
        if not found:
            feature = by_name.get(_city_key(text))
            found = [feature] if feature else []
        if found:
            for feature in found:
                if id(feature) not in seen:
                    seen.add(id(feature))
                    resolved.append(feature)
        else:
            missing.append(text)
    if missing:
        raise ValueError(
            f"clip_region 未匹配到边界要素：{'、'.join(missing[:10])}；"
            "可用城市 adcode/城市名，或省份 adcode/省名（如 [\"广东\"]）。")
    return resolved


def _station_region_features(
    station: dict[str, Any],
    by_adcode: dict[int, dict],
    by_name: dict[str, dict],
    ring_index: _RingIndex,
) -> list[dict]:
    """站点所属行政区要素：几何归属优先，其次记录自带的 adcode/城市名，最后按容差取最近边界。"""
    lon, lat = station["anchor"]
    owners = ring_index.containing(lon, lat)
    if not owners:
        record = station.get("record") or {}
        adcode = _record_adcode(record)
        feature = by_adcode.get(adcode) if adcode is not None else None
        if feature is None:
            feature = by_name.get(_city_key(record.get("city") or record.get("city_name")))
        if feature is not None:
            return [feature]
        nearest = ring_index.nearest_within(lon, lat, IDW_STATION_EDGE_TOLERANCE_DEG)
        owners = [nearest] if nearest is not None else []
    return [ring_index.features[index] for index in owners]


def _entry_rings(entries: list[dict[str, Any]]) -> list:
    """条目的可渲染外环（过滤空环与点坐标形态异常的环）。"""
    return [
        ring for entry in entries for ring in entry["rings"]
        if ring and isinstance(ring[0], (list, tuple))
    ]


def _unique_features(features: list[dict]) -> list[dict]:
    """要素去重（保持首次出现顺序）。"""
    unique: list[dict] = []
    seen: set[int] = set()
    for feature in features:
        if id(feature) not in seen:
            seen.add(id(feature))
            unique.append(feature)
    return unique


def _label_top(options: dict[str, Any]) -> int:
    """站点标签数量：options.label_top（非负整数，0 关闭），默认标注数值最高的前 N 个站点。"""
    raw = options.get("label_top")
    if raw is None or str(raw).strip() == "":
        return IDW_STATION_LABEL_TOP
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = -1
    if value < 0:
        raise ValueError("label_top 须为非负整数（0 表示不标注站点）。")
    return value


def _group_order(records: list[dict[str, Any]], options: dict[str, Any]) -> list[str]:
    """分组顺序：options.group_order 优先，其余按首次出现顺序排在后面。"""
    seen: list[str] = []
    for record in records:
        group = str(record.get("group") or "").strip()
        if group and group not in seen:
            seen.append(group)
    specified = options.get("group_order")
    if isinstance(specified, list):
        ordered = [str(g) for g in specified if str(g) in seen]
        ordered += [g for g in seen if g not in ordered]
        return ordered
    return seen


def _estimate_label_size(
    text: str, fontsize: float, inch_per_lon: float, inch_per_lat: float
) -> tuple[float, float]:
    """按字符宽度估算标签占用的经纬度尺寸（中文全角 1.0、半角 0.55 字宽）。"""
    lines = text.split("\n")
    width_chars = max(sum(1.0 if ord(ch) > 127 else 0.55 for ch in line) for line in lines)
    width_in = width_chars * fontsize / 72.0
    height_in = len(lines) * fontsize / 72.0 * 1.4
    return width_in / max(inch_per_lon, 1e-9), height_in / max(inch_per_lat, 1e-9)


def _inches_per_degree(
    fig_width: float, xlim: tuple[float, float], ylim: tuple[float, float]
) -> tuple[float, float]:
    """等比投影下坐标轴一帧的经/纬度对应的英寸数（标签占位估算用）。"""
    lon_span = max(xlim[1] - xlim[0], 1e-9)
    axes_width_in = fig_width * 0.82
    return axes_width_in / lon_span, axes_width_in / lon_span


def _resolve_label_overlaps(
    labels: list[tuple[float, float, str, bool]],
    city_boxes: list[tuple[float, float, float, float]],
    fig_width: float,
    xlim: tuple[float, float],
    ylim: tuple[float, float],
    raise_above_anchor: bool = False,
) -> tuple[list[tuple[float, float, str, bool]], int, int]:
    """贪心标签避让：冲突时优先在城市自身 bbox 内做上下位移，位移不出去则保持原位。

    raise_above_anchor=True（IDW 插值模式）时文字整体抬到采样点上方，露出采样圆点。
    返回 (调整后标签, 位移数, 未能避让数)。bbox 约束保证标签不会被推出所属城市。
    """
    if not labels:
        return labels, 0, 0
    inch_per_lon, inch_per_lat = _inches_per_degree(fig_width, xlim, ylim)

    placed: list[tuple[float, float, float, float]] = []
    result: list[tuple[float, float, str, bool]] = []
    displaced = 0
    unplaced = 0

    def _conflicts(box: tuple[float, float, float, float]) -> bool:
        return any(
            not (box[2] <= other[0] or box[0] >= other[2]
                 or box[3] <= other[1] or box[1] >= other[3])
            for other in placed
        )

    for (lon, lat, text, is_primary), (min_lon, max_lon, min_lat, max_lat) in zip(labels, city_boxes):
        fontsize = 7.0 if is_primary else 6.8
        width, height = _estimate_label_size(text, fontsize, inch_per_lon, inch_per_lat)
        box_bottom = lat - height / 2 if not raise_above_anchor else lat
        box = (lon - width / 2, box_bottom, lon + width / 2, box_bottom + height)
        if _conflicts(box):
            moved = False
            # 优先向下（下邻多为视野边缘），再向上，再半步微调。
            for dy in (-height, height, -height * 0.55, height * 0.55):
                candidate = (box[0], box[1] + dy, box[2], box[3] + dy)
                within_city = (
                    candidate[0] >= min_lon - 0.04 and candidate[2] <= max_lon + 0.04
                    and candidate[1] >= min_lat - 0.04 and candidate[3] <= max_lat + 0.04
                )
                if within_city and not _conflicts(candidate):
                    box = candidate
                    displaced += 1
                    moved = True
                    break
            if not moved:
                unplaced += 1
        placed.append(box)
        result.append(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2, text, is_primary))
    return result, displaced, unplaced


def _place_station_labels(
    stations: list[dict[str, Any]], top: int, fig_width: float,
    xlim: tuple[float, float], ylim: tuple[float, float],
) -> tuple[list[tuple[float, float, str, str, str]], int]:
    """站点标签：按数值取前 top 个，由近及远十六向贪心避让，放不下的省略。

    已放标签与其他站点圆点都算障碍。返回 ((lon, lat, text, ha, va), 省略数)。
    站点本身已画点，标签只承担数值标注。
    """
    if top <= 0 or not stations:
        return [], 0
    inch_per_lon, inch_per_lat = _inches_per_degree(fig_width, xlim, ylim)
    fontsize = 6.8

    def _overlaps(box: tuple[float, float, float, float], others: list[tuple[float, float, float, float]]) -> bool:
        return any(
            not (box[2] <= other[0] or box[0] >= other[2] or box[3] <= other[1] or box[1] >= other[3])
            for other in others
        )

    # 站点圆点（直径 3.5pt）外扩后作为障碍，避免标签盖住邻近站点。
    dot_half = (3.5 / 72.0) / max(inch_per_lon, 1e-9) * 0.8
    dot_boxes = [
        (station["anchor"][0] - dot_half, station["anchor"][1] - dot_half,
         station["anchor"][0] + dot_half, station["anchor"][1] + dot_half)
        for station in stations
    ]
    placed_boxes: list[tuple[float, float, float, float]] = []
    placed: list[tuple[float, float, str, str, str]] = []
    skipped = 0
    for station in sorted(stations, key=lambda item: -item["value"])[:top]:
        lon, lat = station["anchor"]
        name = station.get("name") or ""
        text = f"{name} {station['value']:g}" if name else f"{station['value']:g}"
        width, height = _estimate_label_size(text, fontsize, inch_per_lon, inch_per_lat)
        padding = height * 0.15
        chosen = None
        for reach in (0.6, 1.6):
            gap = height * reach
            candidates = (
                (lon + gap, lat, "left", "center"),
                (lon - gap, lat, "right", "center"),
                (lon, lat + gap, "center", "bottom"),
                (lon, lat - gap, "center", "top"),
                (lon + gap, lat + gap, "left", "bottom"),
                (lon - gap, lat + gap, "right", "bottom"),
                (lon + gap, lat - gap, "left", "top"),
                (lon - gap, lat - gap, "right", "top"),
            )
            for x, y, ha, va in candidates:
                x0 = x if ha == "left" else x - width if ha == "right" else x - width / 2
                y0 = y if va == "bottom" else y - height if va == "top" else y - height / 2
                box = (x0, y0, x0 + width, y0 + height)
                padded = (box[0] - padding, box[1] - padding, box[2] + padding, box[3] + padding)
                if padded[0] < xlim[0] or padded[2] > xlim[1] or padded[1] < ylim[0] or padded[3] > ylim[1]:
                    continue
                if _overlaps(padded, placed_boxes) or _overlaps(padded, dot_boxes):
                    continue
                chosen = (x, y, text, ha, va)
                placed_boxes.append(padded)
                break
            if chosen is not None:
                break
        if chosen is None:
            skipped += 1
        else:
            placed.append(chosen)
    return placed, skipped


def _level_color_anchors(breaks: list[float]) -> list[float]:
    """分档色锚点值：各档中值 + 顶档外推值（AQI → [25, 75, 125, 175, 250, 400]）。

    连续色映射用：等级色作为控制点锚在这些代表值上，档间线性过渡。
    """
    values = [breaks[0] / 2.0]
    for index in range(1, len(breaks)):
        values.append((breaks[index - 1] + breaks[index]) / 2.0)
    values.append(breaks[-1] + (breaks[-1] - breaks[-2]) / 2.0)
    return values


def _continuous_level_colors(zi: "np.ndarray", anchors: list[float], colors: list[str] | None = None) -> "np.ndarray":
    """插值场 → 连续 RGB：分档色作锚点、档间线性插值（np.interp 端外截断）。

    colors 缺省为 HJ 633 六级标准色（标准分级专用）；自定义分档传中性色带。
    """
    if colors is None:
        colors = COLORS
    anchor_arr = np.asarray(anchors, dtype=float)
    rgb = np.empty(zi.shape + (3,), dtype=float)
    for channel in range(3):
        control = np.array([to_rgb(color)[channel] for color in colors], dtype=float)
        rgb[..., channel] = np.interp(zi, anchor_arr, control)
    return rgb


def _paint_idw_surface(
    ax: plt.Axes,
    seeds: list[dict[str, Any]],
    breaks: list[float],
    extent: tuple[float, float, float, float],
    *,
    clip_rings: list,
    outline_entries: list[dict[str, Any]],
    all_features: list[dict[str, Any]] | None = None,
    clip_mode: str = "cities",
    thin_dots: bool = True,
    scale_colors: list[str] | None = None,
) -> tuple[int, int]:
    """IDW 插值示意面：采样点反距离加权插值 → 分档色锚点连续色带 → 陆地/行政区并集裁剪。

    seeds 为采样点（anchor 经纬度 + value），城市点（行政区中心）与站点经纬度点通用。
    色带跟随调用方分档口径：标准分级（AQI/六参数）用 HJ 633 六级色，自定义 breaks 用中性色带。
    clip_mode="land" 时插值面铺满视野内全部陆地、沿海岸线精确裁剪（参考主流 AQI 分布图
    观感）；否则仅 clip_rings（数据城市或 clip_region 行政区并集）内着色，采样点之间均为
    连续过渡。数据面颜色仅为示意，不得当作模式网格或实测场引用（图内带角标）。
    thin_dots=True 时密邻采样点（间距 < IDW_DOT_MIN_GAP_DEG）省略点位（城市模式）；
    站点模式点位全部保留。outline_entries 的外环叠加描边。
    返回 (描边的外环数, 省略的采样点数)。
    """
    min_lon, max_lon, min_lat, max_lat = extent
    lon_span = max(max_lon - min_lon, 1e-9)
    lat_span = max(max_lat - min_lat, 1e-9)
    grid_nx = IDW_GRID_STEPS
    grid_ny = max(24, int(grid_nx * lat_span / lon_span))
    grid_x, grid_y = np.meshgrid(
        np.linspace(min_lon, max_lon, grid_nx),
        np.linspace(min_lat, max_lat, grid_ny),
    )
    sample_lon = np.array([entry["anchor"][0] for entry in seeds], dtype=float)
    sample_lat = np.array([entry["anchor"][1] for entry in seeds], dtype=float)
    sample_val = np.array([entry["value"] for entry in seeds], dtype=float)
    sample_val32 = sample_val.astype(np.float32)

    zi = np.empty(grid_x.shape, dtype=np.float32)
    inside = np.zeros(grid_x.shape, dtype=bool)
    grid_flat = np.column_stack([grid_x.ravel(), grid_y.ravel()])
    if clip_mode == "land" and all_features:
        # 陆地裁剪：视野内全部城市边界（含无数据城市），插值面沿海岸线连续铺满。
        clip_rings: list = []
        for feature in all_features:
            for ring in _feature_rings(feature):
                pts = np.asarray(ring, dtype=float)
                if pts.ndim != 2 or len(pts) < 4:
                    continue
                if (pts[:, 0].max() < min_lon or pts[:, 0].min() > max_lon
                        or pts[:, 1].max() < min_lat or pts[:, 1].min() > max_lat):
                    continue
                clip_rings.append(ring)
    else:
        clip_rings = [
            ring for ring in clip_rings if ring and isinstance(ring[0], (list, tuple))
        ]
    for start in range(0, grid_ny, IDW_ROW_CHUNK):
        stop = min(start + IDW_ROW_CHUNK, grid_ny)
        dx = grid_x[start:stop][..., None] - sample_lon
        dy = grid_y[start:stop][..., None] - sample_lat
        d2 = (dx * dx + dy * dy).astype(np.float32)
        exact = d2 < np.float32(1e-12)
        weights = np.float32(1.0) / np.maximum(d2, np.float32(1e-12)) ** np.float32(IDW_POWER / 2.0)
        block = (weights * sample_val32).sum(axis=-1) / weights.sum(axis=-1)
        exact_hit = exact.any(axis=-1)
        if exact_hit.any():
            block[exact_hit] = sample_val32[exact.argmax(axis=-1)[exact_hit]]
        zi[start:stop] = block
        chunk_points = grid_flat[start * grid_nx:stop * grid_nx]
        chunk_inside = np.zeros(chunk_points.shape[0], dtype=bool)
        for ring in clip_rings:
            chunk_inside |= MplPath(np.asarray(ring, dtype=float)).contains_points(chunk_points)
        inside[start:stop] = chunk_inside.reshape(stop - start, grid_nx)

    rgba = np.zeros((*grid_x.shape, 4), dtype=np.float32)
    rgba[..., :3] = _continuous_level_colors(zi.astype(float), _level_color_anchors(breaks), scale_colors)
    rgba[..., 3] = inside
    ax.imshow(
        rgba, extent=(min_lon, max_lon, min_lat, max_lat),
        origin="lower", interpolation="bilinear", aspect="auto", zorder=1,
    )

    for entry in outline_entries:
        edge = GROUP_PRIMARY_EDGE if entry["is_primary"] else GROUP_SECONDARY_EDGE
        linewidth = 0.9 if entry["is_primary"] else 0.4
        for ring in entry["rings"]:
            if ring and isinstance(ring[0], (list, tuple)):
                ax.add_patch(
                    MplPolygon(
                        ring, closed=True, facecolor="none", edgecolor=edge,
                        linewidth=linewidth, zorder=2,
                    )
                )
    visible_idx = []
    skipped_dots = 0
    if thin_dots:
        for index, entry in enumerate(seeds):
            lon, lat = entry["anchor"]
            if all(
                ((other["anchor"][0] - lon) ** 2 + (other["anchor"][1] - lat) ** 2) ** 0.5
                >= IDW_DOT_MIN_GAP_DEG
                for other_index, other in enumerate(seeds)
                if other_index != index
            ):
                visible_idx.append(index)
            else:
                skipped_dots += 1
    else:
        visible_idx = list(range(len(seeds)))
    if visible_idx:
        ax.plot(
            [seeds[i]["anchor"][0] for i in visible_idx],
            [seeds[i]["anchor"][1] for i in visible_idx],
            linestyle="", marker="o", markersize=4.5 if thin_dots else 3.5,
            markerfacecolor="#1e293b", markeredgecolor="white",
            markeredgewidth=1.1 if thin_dots else 0.7,
            alpha=0.9, zorder=8,  # 最高层：采样点在任何标签位移/描边组合下都必须可辨
        )
    return sum(len(entry["rings"]) for entry in outline_entries), skipped_dots


def render_city_boundary_map(
    title: str, data: dict[str, Any], options: dict[str, Any], output_context: str
) -> tuple[str, dict[str, Any], list[str]]:
    configure_chinese_font()
    metric = str(data.get("metric") or options.get("metric") or "AQI")
    metric_explicit = bool(data.get("metric") or options.get("metric"))
    metric_key = _metric_key(metric)
    breaks, classification_basis = _resolve_breaks(data, options, metric_key)
    # 标准六级色与等级图例只跟随内置标准分级表（AQI/六参数默认口径）；
    # 自定义 breaks 一律中性色带 + 数值区间图例，非标准指标永不自动套用 HJ 633 标准渲染。
    standard_scale = classification_basis != "custom"
    scale_colors = COLORS if standard_scale else GENERIC_BAND_COLORS
    render_mode = str(options.get("render_mode") or "choropleth").strip().lower()
    if render_mode not in ("choropleth", "idw"):
        raise ValueError("render_mode 仅支持 choropleth（默认行政区填色）或 idw（城市点或站点经纬度点插值示意）。")
    value_mode = str(options.get("value_mode") or "value").strip().lower()
    if value_mode not in ("value", "mid"):
        raise ValueError("value_mode 仅支持 value（默认）或 mid（取区间 min~max 中值）。")
    idw_clip = str(options.get("idw_clip") or "cities").strip().lower()
    if render_mode == "idw" and idw_clip not in IDW_CLIP_MODES:
        raise ValueError("idw_clip 仅支持 cities（目标城市并集，默认，范围外留白）或 land（视野内陆地）。")
    label_top = _label_top(options) if render_mode == "idw" else 0

    records = _records(data)
    if not records:
        raise ValueError(
            "city_boundary_map 需要 records：城市填色与城市点插值用 [{city|adcode, value}] 或 cities+values，"
            "站点插值（render_mode=idw）用 [{longitude, latitude, value}]。")

    by_adcode, by_name, boundary_asset, all_features = _boundary_feature_collections(data, options)
    warnings: list[str] = []
    matched: list[dict[str, Any]] = []
    unmatched: list[str] = []
    stations: list[dict[str, Any]] = []
    mid_used = 0
    has_station_records = any(_record_lonlat(record) is not None for record in records)
    for record in records:
        value, used_mid = _record_seed_value(record, metric, value_mode, explicit_metric=metric_explicit)
        if used_mid:
            mid_used += 1
        # 插值模式下带有效经纬度的记录是站点种子：采样点取站点坐标，不需要匹配行政区要素。
        if render_mode == "idw":
            lonlat = _record_lonlat(record)
            if lonlat is not None:
                label = _station_name(record)
                if value is None:
                    unmatched.append(label or f"{lonlat[0]:g},{lonlat[1]:g}")
                    continue
                stations.append({"anchor": lonlat, "value": value, "name": label, "record": record})
                continue
        feature = None
        adcode = _record_adcode(record)
        if adcode is not None:
            feature = by_adcode.get(adcode)
        if feature is None:
            name_key = _city_key(
                record.get("city") or record.get("city_name") or record.get("name")
            )
            feature = by_name.get(name_key)
        if feature is None or value is None:
            label = str(record.get("city") or record.get("name") or adcode or "unknown")
            unmatched.append(label)
            continue
        matched.append(
            {
                "feature": feature,
                "adcode": adcode if adcode is not None else int(
                    (feature.get("properties") or {}).get("adcode") or 0
                ),
                "name": _city_key(
                    record.get("city") or record.get("city_name") or record.get("name")
                )
                or _city_key((feature.get("properties") or {}).get("name")),
                "value": value,
                "group": str(record.get("group") or "").strip(),
            }
        )
    if unmatched:
        reason = "未匹配到边界要素或缺少有效数值" if has_station_records else "未匹配到边界要素"
        warnings.append(f"{len(unmatched)} 条记录{reason}，已跳过：{'、'.join(unmatched[:20])}")
    seed_count = len(matched) + len(stations)
    if not seed_count:
        hint = ""
        if has_station_records:
            hint = (
                "；站点经纬度记录仅在 render_mode=idw（插值示意）下作为采样点，"
                "行政区填色需要城市 adcode/城市名"
                if render_mode != "idw"
                else f"；站点记录缺少 {metric} 对应的数值字段（或 value）"
            )
        raise ValueError(
            "city_boundary_map：输入记录没有可渲染的行政区要素或站点采样点"
            "（检查 adcode/城市名/经纬度与数值）。" + hint
        )
    if render_mode == "idw" and seed_count < IDW_MIN_POINTS:
        raise ValueError(
            f"IDW 插值至少需要 {IDW_MIN_POINTS} 个有效采样点（城市或站点，当前 {seed_count}）；"
            "点过少时插值无意义，请使用默认填色模式或补充数据。"
        )
    if value_mode == "mid" and mid_used < seed_count:
        warnings.append(
            f"{seed_count - mid_used} 条记录缺少 min/max 区间字段，已回退为单值参与渲染。"
        )

    groups = _group_order(records, options)
    primary_group = groups[0] if groups else None
    star_adcode = options.get("star_adcode")
    try:
        star_adcode = int(star_adcode) if star_adcode is not None else None
    except (TypeError, ValueError):
        star_adcode = None

    # —— 插值面的着色范围（仅 idw 模式）：clip_region 显式指定，否则取站点所在行政区并集 ——
    region_features: list[dict] = []
    clip_region_option = options.get("clip_region")
    effective_clip = idw_clip
    station_outside = 0
    if clip_region_option and render_mode != "idw":
        warnings.append("clip_region 仅在 render_mode=idw 下生效，本次已忽略。")
    if render_mode == "idw" and clip_region_option:
        region_features = _resolve_region_features(clip_region_option, by_adcode, by_name, all_features)
        effective_clip = "cities"
        if idw_clip == "land":
            warnings.append("已指定 clip_region，插值面按该行政区裁剪，idw_clip=land 未生效。")
    elif render_mode == "idw" and stations:
        ring_index = _RingIndex(all_features)
        for station in stations:
            owners = _station_region_features(station, by_adcode, by_name, ring_index)
            if owners:
                region_features.extend(owners)
            else:
                station_outside += 1
        region_features = _unique_features(region_features)
        if station_outside:
            warnings.append(f"{station_outside} 个站点不在任何边界要素内（仍参与插值，不扩展着色范围）。")
        if not region_features and effective_clip != "land":
            raise ValueError(
                "没有站点落在边界要素内，无法确定着色范围：请用 options.clip_region 指定行政区"
                "（如 [\"广东\"]、[440100]），或改用 idw_clip: land 按视野内陆地着色。")

    fig_width = 9.0 if output_context == "word" else 10.5
    fig, ax = plt.subplots(figsize=(fig_width, 8.0))
    ax.set_facecolor("#f8fafc")

    # —— 采集环、锚点与标签（两种模式共用）——
    collected: list[dict[str, Any]] = []
    coords: list[tuple[float, float]] = []
    labels: list[tuple[float, float, str, bool]] = []
    city_boxes: list[tuple[float, float, float, float]] = []
    for item in matched:
        is_primary = bool(item["group"]) and item["group"] == primary_group
        rings = _feature_rings(item["feature"])
        ring_points = [
            (float(point[0]), float(point[1]))
            for ring in rings if ring and isinstance(ring[0], (list, tuple))
            for point in ring if len(point) >= 2
        ]
        if not ring_points:
            continue
        props = item["feature"].get("properties") or {}
        lonlat = props.get("centroid") or props.get("center")
        if lonlat:
            anchor = (float(lonlat[0]), float(lonlat[1]))
        else:
            anchor = (
                sum(p[0] for p in ring_points) / len(ring_points),
                sum(p[1] for p in ring_points) / len(ring_points),
            )
        coords.extend(ring_points)
        city_boxes.append((
            min(p[0] for p in ring_points), max(p[0] for p in ring_points),
            min(p[1] for p in ring_points), max(p[1] for p in ring_points),
        ))
        name = item["name"]
        if star_adcode is not None and item["adcode"] == star_adcode:
            name = f"★{name}"
        labels.append((anchor[0], anchor[1], f"{name}\n{item['value']:g}", is_primary))
        collected.append({
            "rings": rings, "anchor": anchor,
            "value": item["value"], "is_primary": is_primary,
        })

    # —— 着色范围内其余行政区：只参与裁剪、描边与视野，不标注城市名 ——
    matched_features = {id(item["feature"]) for item in matched}
    region_entries: list[dict[str, Any]] = []
    for feature in region_features:
        if id(feature) in matched_features:
            continue
        rings = _feature_rings(feature)
        ring_points = [
            (float(point[0]), float(point[1]))
            for ring in rings if ring and isinstance(ring[0], (list, tuple))
            for point in ring if len(point) >= 2
        ]
        if not ring_points:
            continue
        region_entries.append({
            "rings": rings, "anchor": None, "value": None, "is_primary": False,
        })
        coords.extend(ring_points)

    if not coords and stations:
        # land 口径下站点可能全部在边界要素外：以站点外包框为视野，插值面铺满其中陆地。
        coords = [station["anchor"] for station in stations]
    if not coords:
        plt.close(fig)
        raise ValueError("city_boundary_map：边界要素中没有可渲染的多边形。")

    min_lon = min(point[0] for point in coords)
    max_lon = max(point[0] for point in coords)
    min_lat = min(point[1] for point in coords)
    max_lat = max(point[1] for point in coords)

    if render_mode == "idw":
        outline_entries = collected + region_entries
        rendered_polygons, skipped_dots = _paint_idw_surface(
            ax, collected + stations, breaks, (min_lon, max_lon, min_lat, max_lat),
            clip_rings=_entry_rings(outline_entries), outline_entries=outline_entries,
            all_features=all_features, clip_mode=effective_clip, thin_dots=not stations,
            scale_colors=scale_colors,
        )
        if skipped_dots:
            warnings.append(
                f"{skipped_dots} 个城市因与相邻城市过近（<{IDW_DOT_MIN_GAP_DEG}°）省略了采样点标记，插值仍参与。"
            )
    else:
        rendered_polygons = 0
        for entry in collected:
            color = scale_colors[_color_index(entry["value"], breaks)]
            edge = GROUP_PRIMARY_EDGE if entry["is_primary"] else GROUP_SECONDARY_EDGE
            linewidth = GROUP_PRIMARY_WIDTH if entry["is_primary"] else GROUP_SECONDARY_WIDTH
            for ring in entry["rings"]:
                if ring and isinstance(ring[0], (list, tuple)):
                    ax.add_patch(
                        MplPolygon(
                            ring, closed=True, facecolor=color, edgecolor=edge,
                            linewidth=linewidth, zorder=4 if entry["is_primary"] else 3,
                        )
                    )
                    rendered_polygons += 1

    ax.set_title(str(normalize_matplotlib_label_text(title)), fontsize=15, pad=10)
    lon_padding = max(0.12, (max_lon - min_lon) * 0.035)
    lat_padding = max(0.12, (max_lat - min_lat) * 0.035)
    ax.set_xlim(min_lon - lon_padding, max_lon + lon_padding)
    ax.set_ylim(min_lat - lat_padding, max_lat + lat_padding)
    ax.set_aspect("equal", adjustable="box")
    ax.axis("off")

    aspect = (max_lat - min_lat) / max(max_lon - min_lon, 1e-6)
    fig_height = min(16.0, max(5.0, fig_width * aspect))
    fig.set_size_inches(fig_width, fig_height)

    labels, displaced, unplaced = _resolve_label_overlaps(
        labels, city_boxes, fig_width,
        ax.get_xlim(), ax.get_ylim(),
        raise_above_anchor=(render_mode == "idw"),
    )
    if displaced:
        warnings.append(f"{displaced} 个城市标签因相邻密集做了位移避让。")
    if unplaced:
        warnings.append(f"{unplaced} 个城市标签区域过密，未能完全避让，建议减少城市数量或拆分渲染。")

    for lon, lat, text, is_primary in labels:
        ax.text(
            lon, lat, text, ha="center", va="center",
            fontsize=7.0 if is_primary else 6.8,
            fontweight="bold" if is_primary else "normal",
            color="#111827", zorder=6, linespacing=1.15,
            path_effects=[path_effects.withStroke(linewidth=2.2, foreground="white")],
        )

    station_labels, station_unplaced = _place_station_labels(
        stations, label_top if stations else 0, fig_width, ax.get_xlim(), ax.get_ylim()
    )
    for lon, lat, text, ha, va in station_labels:
        ax.text(
            lon, lat, text, ha=ha, va=va, fontsize=6.8,
            color="#111827", zorder=6,
            path_effects=[path_effects.withStroke(linewidth=2.2, foreground="white")],
        )
    if station_unplaced:
        warnings.append(f"{station_unplaced} 个站点标签因过密未标注。")

    if standard_scale:
        legend_labels = LEVEL_LABELS
        legend_title = "AQI 分级" if metric_key == "AQI" else f"{metric} 浓度分级"
    else:
        legend_labels = _band_interval_labels(breaks)
        legend_title = f"{metric} 浓度分布"
    level_handles = [
        plt.Line2D(
            [0], [0], marker="s", linestyle="", markerfacecolor=color,
            markeredgecolor="#64748b", markersize=9, label=label,
        )
        for color, label in zip(scale_colors, legend_labels, strict=True)
    ]
    if len(groups) > 1:
        # 先建分组图例并固定为 artist，再让分级图例作为坐标轴图例——
        # 后一次 ax.legend() 会顶掉前一次，两组图例需分开持有。
        ring_handles = [
            Patch(facecolor="#cbd5e1", edgecolor=GROUP_PRIMARY_EDGE, linewidth=GROUP_PRIMARY_WIDTH, label=f"{primary_group}"),
            Patch(facecolor="#cbd5e1", edgecolor=GROUP_SECONDARY_EDGE, linewidth=GROUP_SECONDARY_WIDTH, label="其他分组"),
        ]
        group_legend = ax.legend(
            handles=ring_handles, loc="lower right", frameon=False, fontsize=7.5, title="分组"
        )
        ax.add_artist(group_legend)
    ax.legend(
        handles=level_handles, loc="lower left", ncol=3, frameon=False,
        fontsize=8, title=str(normalize_matplotlib_label_text(legend_title)),
    )
    if render_mode == "idw":
        if effective_clip == "land":
            clip_note = (
                "插值示意面覆盖视野内陆地（含无站点区域，为外推结果）" if stations
                else "插值示意面覆盖视野内陆地（含无数据城市，为外推结果）"
            )
        elif clip_region_option:
            clip_note = "仅 clip_region 指定行政区范围内着色"
        elif stations:
            clip_note = "仅站点所在行政区范围内着色"
        else:
            clip_note = "仅数据城市范围内着色"
        if stations and matched:
            seed_note = f"基于 {len(matched)} 个城市点和 {len(stations)} 个站点"
        elif stations:
            seed_note = f"基于 {len(stations)} 个站点"
        else:
            seed_note = "基于城市点"
        # 注记放图幅下方外部：左下角有六档图例、右下可能有分组图例，图内底边必碰撞。
        ax.text(
            0.5, -0.012,
            f"{seed_note} IDW 插值示意（power={IDW_POWER:g}），非模式网格数据；{clip_note}",
            transform=ax.transAxes, ha="center", va="top", fontsize=6.5,
            color="#64748b", zorder=7,
        )

    apply_font_to_figure(fig)
    buffer = BytesIO()
    fig.savefig(buffer, format="png", dpi=180, bbox_inches="tight", facecolor="white")
    plt.close(fig)

    metadata = {
        "metric": metric,
        "metric_key": metric_key,
        "city_count": len(matched) + len(region_entries),
        "unmatched_record_count": len(unmatched),
        "rendered_polygon_count": rendered_polygons,
        "boundary_asset": boundary_asset,
        "breaks": breaks,
        "classification_basis": classification_basis,
        "color_scale": "hj633_six_level" if standard_scale else "generic_band",
        "level_labels": list(legend_labels),
        "groups": groups,
        "render_mode": render_mode,
        "value_mode": value_mode,
        "seed_mid_used": mid_used,
        "scope": "station_level" if stations else "china_city_level",
        "seed_kind": "station" if stations else "city",
    }
    if stations:
        metadata["station_count"] = len(stations)
    if render_mode == "idw":
        metadata["idw"] = {
            "power": IDW_POWER,
            "grid_steps": IDW_GRID_STEPS,
            "min_points": IDW_MIN_POINTS,
            "skipped_dots": skipped_dots,
            "clip": effective_clip,
            "seed_count": seed_count,
        }
        if clip_region_option:
            items = clip_region_option if isinstance(clip_region_option, list) else [clip_region_option]
            metadata["idw"]["clip_region"] = [str(item) for item in items]
        if stations:
            metadata["idw"]["label_top"] = label_top
            metadata["idw"]["labeled"] = len(station_labels)
            metadata["idw"]["stations_outside_region"] = station_outside
    return base64.b64encode(buffer.getvalue()).decode("ascii"), metadata, warnings

"""共享地理边界资产：交互式 ECharts 地图的区域解析与 GeoJSON 供给。

数据源为 ``create_business_chart/assets/china_city_boundaries.geojson``（全国地级市
边界，随仓库提交、运行时只读零网络）。交互图表 ``series.type = "map"`` 引用的
``map`` 名称在此解析为省级边界 FeatureCollection（支持省全名/简称/拼音/adcode），
使前端与 App 端无需额外网络依赖即可渲染任意省份地图。

职责：
- ``resolve_province_adcode``：区域名归一化解析为省级 adcode；
- ``boundaries_for_region``：全国或单省边界 FeatureCollection（带缓存）；
- ``normalize_map_series_data``：把 map 系列 ``[name, value]`` 数组/字典数据
  转换为 ECharts map 系列要求的 ``{name, value}`` 结构；
- ``attach_map_assets``：chart-spec 快照序列化前内嵌 ``mapAssets``（map 名 -> GeoJSON），
  供离线端（App 内置 WebView）直接注册地图。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

ASSET_PATH = (
    Path(__file__).resolve().parents[1]
    / "tools"
    / "visualization"
    / "create_business_chart"
    / "assets"
    / "china_city_boundaries.geojson"
)

# (省级 adcode, 规范全名, 别名(简称/拼音))。资产 properties 的 province_name 由
# 供给侧脚本按首个城市要素填写（直辖市/港澳台除外），不可作为省份名依据，
# 因此这里维护权威的 adcode -> 省份名映射。
PROVINCE_CATALOG: tuple[tuple[int, str, tuple[str, ...]], ...] = (
    (110000, "北京市", ("北京", "beijing")),
    (120000, "天津市", ("天津", "tianjin")),
    (130000, "河北省", ("河北", "hebei")),
    (140000, "山西省", ("山西", "shanxi")),
    (150000, "内蒙古自治区", ("内蒙古", "neimenggu", "neimeng")),
    (210000, "辽宁省", ("辽宁", "liaoning")),
    (220000, "吉林省", ("吉林", "jilin")),
    (230000, "黑龙江省", ("黑龙江", "heilongjiang")),
    (310000, "上海市", ("上海", "shanghai")),
    (320000, "江苏省", ("江苏", "jiangsu")),
    (330000, "浙江省", ("浙江", "zhejiang")),
    (340000, "安徽省", ("安徽", "anhui")),
    (350000, "福建省", ("福建", "fujian")),
    (360000, "江西省", ("江西", "jiangxi")),
    (370000, "山东省", ("山东", "shandong")),
    (410000, "河南省", ("河南", "henan")),
    (420000, "湖北省", ("湖北", "hubei")),
    (430000, "湖南省", ("湖南", "hunan")),
    (440000, "广东省", ("广东", "guangdong")),
    (450000, "广西壮族自治区", ("广西", "guangxi")),
    (460000, "海南省", ("海南", "hainan")),
    (500000, "重庆市", ("重庆", "chongqing")),
    (510000, "四川省", ("四川", "sichuan")),
    (520000, "贵州省", ("贵州", "guizhou")),
    (530000, "云南省", ("云南", "yunnan")),
    (540000, "西藏自治区", ("西藏", "xizang", "tibet")),
    (610000, "陕西省", ("陕西", "shaanxi")),
    (620000, "甘肃省", ("甘肃", "gansu")),
    (630000, "青海省", ("青海", "qinghai")),
    (640000, "宁夏回族自治区", ("宁夏", "ningxia")),
    (650000, "新疆维吾尔自治区", ("新疆", "xinjiang")),
    (710000, "台湾省", ("台湾", "taiwan")),
    (810000, "香港特别行政区", ("香港", "xianggang", "hongkong")),
    (820000, "澳门特别行政区", ("澳门", "aomen", "macau", "macao")),
)

# 全国地图的保留名；命中的 region 返回完整全国边界。
NATIONAL_ALIASES: frozenset[str] = frozenset(
    {"", "china", "zhongguo", "中国", "全国", "all", "national", "country"}
)

_ALIAS_TO_ADCODE: dict[str, int] = {}
for _adcode, _full_name, _aliases in PROVINCE_CATALOG:
    _ALIAS_TO_ADCODE[_full_name.lower()] = _adcode
    for _alias in _aliases:
        _ALIAS_TO_ADCODE[_alias.lower()] = _adcode


def _normalize_text(value: Any) -> str:
    return str(value or "").strip().lower().replace(" ", "")


def resolve_province_adcode(value: Any) -> int | None:
    """把区域输入（省全名/简称/拼音/adcode 前缀）解析为省级 adcode。"""
    text = _normalize_text(value)
    if not text:
        return None
    adcode = _ALIAS_TO_ADCODE.get(text)
    if adcode is not None:
        return adcode
    if text.isdigit() and len(text) in (2, 4, 6):
        matches = [code for code, _, _ in PROVINCE_CATALOG if str(code).startswith(text)]
        if len(matches) == 1:
            return matches[0]
    return None


@lru_cache(maxsize=1)
def china_city_boundaries() -> dict[str, Any]:
    """全国地级市边界 FeatureCollection（只读共享缓存，调用方不得修改）。"""
    return json.loads(ASSET_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _national_boundaries() -> dict[str, Any]:
    return china_city_boundaries()


@lru_cache(maxsize=64)
def _province_boundaries(adcode: int) -> dict[str, Any] | None:
    features = [
        feature
        for feature in china_city_boundaries().get("features", [])
        if (feature.get("properties") or {}).get("province_adcode") == adcode
    ]
    if not features:
        return None
    return {"type": "FeatureCollection", "features": features}


def boundaries_for_region(region: str | None = None) -> dict[str, Any] | None:
    """全国（None/全国别名）或单省边界 FeatureCollection；未知区域返回 None。

    缓存键为 adcode，省全名/简称/拼音/数字前缀命中同一对象。
    """
    text = _normalize_text(region)
    if text in NATIONAL_ALIASES:
        return _national_boundaries()
    adcode = resolve_province_adcode(text)
    if adcode is None:
        return None
    return _province_boundaries(adcode)


def available_region_names() -> list[str]:
    return [full_name for _, full_name, _ in PROVINCE_CATALOG]


def _is_map_series(series: Any) -> bool:
    return isinstance(series, dict) and (
        series.get("type") == "map" or (not series.get("type") and series.get("map"))
    )


def _series_items(layer: Any) -> list[dict[str, Any]]:
    if not isinstance(layer, dict):
        return []
    series = layer.get("series")
    if isinstance(series, list):
        return [item for item in series if isinstance(item, dict)]
    if isinstance(series, dict):
        return [series]
    return []


def collect_map_series_names(option: Any) -> list[str]:
    """收集 option（含 timeline options/baseOption 与 geo 组件）引用的全部地图名。"""
    names: list[str] = []
    seen: set[str] = set()

    def _add(name: Any) -> None:
        text = str(name or "").strip()
        if text and text not in seen:
            seen.add(text)
            names.append(text)

    def _walk(layer: Any) -> None:
        if not isinstance(layer, dict):
            return
        for series in _series_items(layer):
            if _is_map_series(series):
                _add(series.get("map"))
        geo = layer.get("geo")
        geo_items = geo if isinstance(geo, list) else [geo] if isinstance(geo, dict) else []
        for item in geo_items:
            if isinstance(item, dict) and item.get("map"):
                _add(item.get("map"))
        if isinstance(layer.get("baseOption"), dict):
            _walk(layer["baseOption"])
        if isinstance(layer.get("options"), list):
            for child in layer["options"]:
                _walk(child)

    _walk(option)
    return names


def _normalize_series_payload(series: dict[str, Any]) -> None:
    data = series.get("data")
    if isinstance(data, list):
        converted = []
        changed = False
        for item in data:
            if isinstance(item, list) and item and isinstance(item[0], str):
                changed = True
                converted.append(
                    {"name": item[0], "value": item[1] if len(item) > 1 else None}
                )
            else:
                converted.append(item)
        if changed:
            series["data"] = converted
    elif isinstance(data, dict):
        series["data"] = [{"name": key, "value": value} for key, value in data.items()]


def normalize_map_series_data(option: Any) -> Any:
    """就地把 map 系列数据规范为 ``{name, value}``（timeline 层按 base 序号对齐）。

    ECharts map 系列的名称匹配只认数据项的 ``name`` 字段；``[name, value]`` 数组
    与 ``{城市: 值}`` 字典都不会命中区域，是地图渲染空白的常见根因。
    非地图系列（line/bar 等）的数组数据保持原样。
    """
    if not isinstance(option, dict):
        return option
    base_items = _series_items(option)
    map_flags = [_is_map_series(series) for series in base_items]
    for series in base_items:
        if _is_map_series(series):
            _normalize_series_payload(series)
    layers = option.get("options")
    if isinstance(layers, list):
        for layer in layers:
            if not isinstance(layer, dict):
                continue
            for index, series in enumerate(_series_items(layer)):
                if _is_map_series(series) or (index < len(map_flags) and map_flags[index]):
                    _normalize_series_payload(series)
    return option


def attach_map_assets(spec: dict[str, Any]) -> dict[str, Any]:
    """chart-spec 快照发布前内嵌 ``mapAssets``（map 名 -> 省级 GeoJSON）。

    仅当快照 ``data`` 含地图系列且解析成功时注入；全国地图（体积 ~3MB）不内嵌，
    由前端经共享资产接口按需获取。返回新字典，不修改入参。
    """
    if not isinstance(spec, dict):
        return spec
    option = spec.get("data")
    names = collect_map_series_names(option)
    if not names:
        return spec
    normalize_map_series_data(option)
    assets: dict[str, dict[str, Any]] = {}
    for name in names:
        if name.lower() in {alias for alias in NATIONAL_ALIASES if alias}:
            continue
        boundaries = boundaries_for_region(name)
        if boundaries is not None:
            assets[name] = boundaries
    if not assets:
        return spec
    attached = dict(spec)
    attached["mapAssets"] = assets
    return attached

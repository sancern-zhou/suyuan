"""共享地理边界资产：交互式 ECharts 地图的区域解析与 GeoJSON 供给。

数据源为 ``create_business_chart/assets/china_city_boundaries.geojson``（全国地级市
边界，随仓库提交、运行时只读零网络）。交互图表 ``series.type = "map"`` 引用的
``map`` 名称在此解析为省级边界 FeatureCollection（支持省全名/简称/拼音/adcode），
使前端与 App 端无需额外网络依赖即可渲染任意省份地图。

职责：
- ``resolve_province_adcode``：区域名归一化解析为省级 adcode；
- ``boundaries_for_region``：全国、项目声明的下级行政区（区县）资产或单省边界
  FeatureCollection（带缓存），项目资产在 projects/<id>/project.yaml 的
  ``backend.map_boundary_assets`` 声明，共享层不写死项目地名；
- ``normalize_map_series_data``：把 map 系列 ``[name, value]`` 数组/字典数据
  转换为 ECharts map 系列要求的 ``{name, value}`` 结构；
- ``canonicalize_map_series_data``：把数据项名称对齐到 GeoJSON 要素名（支持区县
  短名与全名互配（如“甲” -> “甲市”）、带父级前缀的名称（如“某市甲区” -> “甲区”）；
- ``attach_map_assets``：chart-spec 快照序列化前内嵌 ``mapAssets``（map 名 -> GeoJSON），
  供离线端（App 内置 WebView）直接注册地图。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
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


_ADMIN_SUFFIXES = (
    "特别行政区",
    "维吾尔自治区",
    "壮族自治区",
    "回族自治区",
    "自治区",
    "自治县",
    "自治旗",
    "市辖区",
    "地区",
    "盟",
    "省",
    "市",
    "县",
    "区",
    "旗",
)


def _district_key(value: Any) -> str:
    """行政区名归一化：去空白与尾部行政级别后缀（甲市/甲 -> 甲）。"""
    text = str(value or "").strip().replace(" ", "").replace("　", "")
    if not text:
        return ""
    for suffix in _ADMIN_SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[: -len(suffix)]
    return text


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


@dataclass(frozen=True)
class _BoundaryAsset:
    key: str
    aliases: tuple[str, ...]
    path: Path
    points: dict[str, list[list[float]]] | None = None


@lru_cache(maxsize=1)
def _configured_boundary_assets() -> tuple[_BoundaryAsset, ...]:
    """项目声明的下级行政区边界资产（projects/<id>/project.yaml）。

    读取失败或资产缺失时静默跳过：共享层不得因项目配置问题阻断其它地图。
    """
    try:
        from config.settings import settings
        from app.project_config.loader import load_project_context, repository_root

        manifest = load_project_context(settings.project_id).manifest
        root = repository_root().resolve()
    except Exception:
        return ()
    assets: list[_BoundaryAsset] = []
    for spec in manifest.backend.map_boundary_assets:
        path = (root / spec.path).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            continue
        assets.append(
            _BoundaryAsset(
                spec.key,
                tuple(spec.aliases),
                path,
                {name: [list(point) for point in points] for name, points in spec.points.items()},
            )
        )
    return tuple(assets)


def _alias_keys(value: Any) -> set[str]:
    text = _normalize_text(value)
    keys = {text} if text else set()
    base = _normalize_text(_district_key(value))
    if base:
        keys.add(base)
    return keys


@lru_cache(maxsize=1)
def _configured_alias_map() -> dict[str, _BoundaryAsset]:
    mapping: dict[str, _BoundaryAsset] = {}
    for asset in _configured_boundary_assets():
        for alias in (asset.key, *asset.aliases):
            for key in _alias_keys(alias):
                mapping.setdefault(key, asset)
        # 资产内要素名（区县全名）也可作为地图名解析到该资产。
        try:
            data = json.loads(asset.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for feature in data.get("features") or []:
            name = (feature.get("properties") or {}).get("name")
            for key in _alias_keys(name):
                mapping.setdefault(key, asset)
    return mapping


# 容量须容纳单个项目声明的全部资产（广东 21 个地级市），否则遍历各市时逐个挤出、反复读盘，
# 同一资产的别名也不再命中同一缓存对象。
@lru_cache(maxsize=64)
def _load_boundary_asset(asset_key: str) -> dict[str, Any] | None:
    asset = next(
        (item for item in _configured_boundary_assets() if item.key == asset_key), None
    )
    if asset is None:
        return None
    try:
        data = json.loads(asset.path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("type") != "FeatureCollection":
        return None
    if asset.points:
        # 无行政边界的功能区点位随资产下发；ECharts 注册地图时忽略该扩展字段。
        data.setdefault("pointRegions", asset.points)
    return data


def _configured_boundaries(key: str) -> dict[str, Any] | None:
    asset = _configured_alias_map().get(key)
    if asset is None:
        return None
    return _load_boundary_asset(asset.key)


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
    """全国、项目区县资产或单省边界的 FeatureCollection；未知区域返回 None。

    解析顺序：全国别名 -> 项目声明区县资产（key/别名/要素名）-> 省级 adcode。
    命中同一资产的省全名/简称/拼音/数字前缀共享同一缓存对象。
    """
    text = _normalize_text(region)
    if text in NATIONAL_ALIASES:
        return _national_boundaries()
    configured = _configured_boundaries(text) or _configured_boundaries(
        _normalize_text(_district_key(text))
    )
    if configured is not None:
        return configured
    adcode = resolve_province_adcode(text)
    if adcode is None:
        return None
    return _province_boundaries(adcode)


def available_region_names() -> list[str]:
    names = [full_name for _, full_name, _ in PROVINCE_CATALOG]
    names.extend(asset.key for asset in _configured_boundary_assets())
    return names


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


def _feature_names(geojson: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for feature in geojson.get("features") or []:
        name = (feature.get("properties") or {}).get("name")
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return names


def _canonical_name(
    value: Any, exact: set[str], by_key: dict[str, str], feature_names: list[str]
) -> str:
    text = str(value or "").strip()
    if not text:
        return text
    if text in exact:
        return text
    key = _district_key(text)
    if key in by_key:
        return by_key[key]
    # 数据可能带父级前缀（如“某市甲区”），取被包含的最长要素名。
    contained = [name for name in feature_names if name in text]
    if contained:
        return max(contained, key=len)
    return text


def _canonicalize_series(
    series: dict[str, Any], exact: set[str], by_key: dict[str, str], feature_names: list[str]
) -> None:
    data = series.get("data")
    if not isinstance(data, list):
        return
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            item["name"] = _canonical_name(item["name"], exact, by_key, feature_names)


def canonicalize_map_series_data(
    option: Any, geojson: dict[str, Any], map_name: str | None = None
) -> Any:
    """把 map 数据项名称对齐到 GeoJSON 要素名（支持区县短名/带父级前缀）。

    仅处理目标地图的系列（``map_name`` 为空时处理全部 map 系列），timeline 层
    按 base 序号对齐；非 map 系列不动。
    """
    if not isinstance(option, dict) or not isinstance(geojson, dict):
        return option
    feature_names = _feature_names(geojson)
    if not feature_names:
        return option
    exact = set(feature_names)
    by_key: dict[str, str] = {}
    for name in feature_names:
        by_key.setdefault(_district_key(name), name)
    target = None if map_name is None else str(map_name)

    def _match(series: dict[str, Any]) -> bool:
        return _is_map_series(series) and (
            target is None or str(series.get("map") or "") == target
        )

    base_items = _series_items(option)
    base_flags = [_match(series) for series in base_items]
    for series, hit in zip(base_items, base_flags, strict=False):
        if hit:
            _canonicalize_series(series, exact, by_key, feature_names)
    layers = option.get("options")
    if isinstance(layers, list):
        for layer in layers:
            for index, series in enumerate(_series_items(layer)):
                if (index < len(base_flags) and base_flags[index]) or _match(series):
                    _canonicalize_series(series, exact, by_key, feature_names)
    return option


def attach_map_assets(spec: dict[str, Any]) -> dict[str, Any]:
    """chart-spec 快照发布前内嵌 ``mapAssets``（map 名 -> 区域 GeoJSON）。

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
            canonicalize_map_series_data(option, boundaries, map_name=name)
    if not assets:
        return spec
    attached = dict(spec)
    attached["mapAssets"] = assets
    return attached

"""组分站坐标回退目录（运维台账缺经纬度时的静态增补）。

背景：dim_station / base_station 的组分站记录普遍未登记经纬度（地址也
为空），水印照片坐标比对（SUP_ATTACHMENT_WATERMARK_STATION）在组分站
上长期自动跳过。2026-12-03 以常规站台账同名同市/编码对齐为主、监测平台
快照与公开地名资料核对为辅，生成静态坐标目录写入 geo_mappings.json 的
station_coordinates 字段（station_coordinates_meta 为字段说明与已知源
数据问题清单）。

约定：站点台账已有坐标的一律以台账为准，本目录只补缺失值；目录缺失或
损坏时 fail-open（返回空表，行为回退为跳过坐标比对）。
"""

from __future__ import annotations

import json
import math
from typing import Any

import structlog

from app.utils.path_config import resolve_agent_path

logger = structlog.get_logger()

# 加载结果进程内缓存：geo_mappings.json 生命周期内不变。
_COORDINATES_CACHE: dict[str, tuple[float, float]] | None = None

# 广东经纬度合理范围（越界条目视为配置损坏，直接丢弃）。
_LAT_RANGE = (20.0, 26.0)
_LON_RANGE = (109.0, 122.0)


def _geo_mappings_candidates() -> list[str]:
    """与 particulate_geo_matcher 同优先级：部署侧仓库根维护版优先。"""
    return [
        "config/geo_mappings.json",
        "backend/config/geo_mappings.json",
    ]


def load_sup_station_coordinates() -> dict[str, tuple[float, float]]:
    """读取组分站静态坐标目录（站点名 → (经度, 纬度)），失败返回空表。"""
    global _COORDINATES_CACHE
    if _COORDINATES_CACHE is not None:
        return _COORDINATES_CACHE
    table: dict[str, tuple[float, float]] = {}
    try:
        path = None
        for candidate in _geo_mappings_candidates():
            resolved = resolve_agent_path(candidate)
            if resolved.is_file():
                path = resolved
                break
        if path is not None:
            data = json.loads(path.read_text(encoding="utf-8"))
            raw = data.get("station_coordinates") or {}
            for name, entry in raw.items():
                if not isinstance(entry, dict):
                    continue
                try:
                    lon, lat = float(entry.get("lon")), float(entry.get("lat"))
                except (TypeError, ValueError):
                    continue  # 无坐标条目（如待补录站）按缺失处理
                if not (math.isnan(lon) or math.isnan(lat)) and (
                    _LON_RANGE[0] <= lon <= _LON_RANGE[1]
                    and _LAT_RANGE[0] <= lat <= _LAT_RANGE[1]
                ):
                    table[str(name).strip()] = (lon, lat)
    except (OSError, ValueError, AttributeError):
        table = {}
        logger.warning("sup_station_coordinates_load_failed", fail_open=True)
    _COORDINATES_CACHE = table
    return table


def fill_missing_station_coordinates(meta_by_id: dict[str, dict[str, Any]]) -> list[str]:
    """就地补齐台账缺失经纬度的站点（按站点名查静态目录）。

    台账已有坐标的站点一律不动；补齐成功的 meta 附 coordinates_source
    便于审计证据溯源。返回补齐的站点名列表。
    """
    coords = load_sup_station_coordinates()
    if not coords:
        return []
    filled: list[str] = []
    for meta in meta_by_id.values():
        lon, lat = meta.get("longitude"), meta.get("latitude")
        try:
            if lon is not None and lat is not None and float(lon) == float(lon) and float(lat) == float(lat):
                continue
        except (TypeError, ValueError):
            pass
        name = str(meta.get("station_name") or "").strip()
        found = coords.get(name)
        if not found:
            continue
        meta["longitude"], meta["latitude"] = found
        meta["coordinates_source"] = "geo_mappings:station_coordinates"
        filled.append(name)
    if filled:
        logger.info("sup_station_coordinates_fallback", filled=len(filled), stations=filled)
    return filled

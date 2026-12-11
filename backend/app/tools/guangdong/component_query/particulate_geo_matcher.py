"""
超站组分站点地理映射器

用于广东超站API的组分数据查询：
- PM2.5组分查询（get_pm25_ionic, get_pm25_carbon, get_pm25_crustal）
- VOCs组分查询（get_vocs_data）

数据源：
- geo_mappings.json 的 stations 字段（包含超站组分站点编码，格式如 1025b）

与 GeoMatcher 的区别：
- GeoMatcher: 用于常规空气质量/气象站点，数据源是 station_district_results_with_type_id.json
- ParticulateGeoMatcher: 用于超站组分站点（PM2.5/VOCs），数据源是 geo_mappings.json
"""

import json
from pathlib import Path
from typing import Dict, List, Optional, Any
import structlog

logger = structlog.get_logger()


def _get_geo_mappings_path() -> Path:
    """Return the single maintained geo mappings file path.

    权威文件是仓库根下的 ``backend/config/geo_mappings.json``（受 git 跟踪）。
    模块从 ``app/utils/`` 迁到 ``app/tools/guangdong/component_query/`` 后，
    原先按 ``parent/config`` 逐级上溯的写法会先命中 ``backend/app/config/``
    下的被 gitignore 的旧副本（缺 station_coordinates，站点能力表也可能过期），
    因此改为显式锚定 PROJECT_ROOT。
    """
    from app.utils.path_config import PROJECT_ROOT

    return PROJECT_ROOT / "backend" / "config" / "geo_mappings.json"


# geo_mappings.json station_capabilities 的合法能力域：
# vocs=VOCs 组分监测（类别/物种/OFP），pm25=PM2.5 组分监测（离子/碳组分/地壳/微量元素/重构）。
CAPABILITY_DOMAINS: frozenset = frozenset({"vocs", "pm25"})


def load_capability_map() -> dict:
    """读取 geo_mappings.json 的 station_capabilities（站点名 -> 能力域元组）。

    能力标注按超站接口原始数据实测维护；缺失或为空的站点返回空元组
    （视为仅有站点名录，无能力结论）。
    """

    path = _get_geo_mappings_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    raw = data.get("station_capabilities") or {}
    result: dict = {}
    for name, domains in raw.items():
        if not isinstance(domains, (list, tuple)):
            continue
        cleaned = tuple(
            domain
            for domain in (str(item).strip().lower() for item in domains)
            if domain in CAPABILITY_DOMAINS
        )
        result[str(name).strip()] = cleaned
    return result


class ParticulateGeoMatcher:
    """颗粒物组分站点地理映射器（单例模式）"""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return

        # 核心数据结构
        self.station_codes: Dict[str, str] = {}  # 站点名称 -> 编码
        self.station_names: List[str] = []  # 站点名称列表（用于模糊匹配）

        self._load_data()
        self._initialized = True

    def _load_data(self):
        """从 geo_mappings.json 加载组分站点数据"""
        config_file = _get_geo_mappings_path()

        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                data = json.load(f)

            # 只加载 stations 字段
            stations = data.get("stations", {})

            for station_name, station_code in stations.items():
                self.station_codes[station_name] = station_code
                self.station_names.append(station_name)

            # 按名称长度降序排序（优先匹配更具体的名称）
            self.station_names.sort(key=len, reverse=True)

            logger.info(
                "particulate_geo_matcher_initialized",
                stations_count=len(self.station_codes),
                sample_stations=list(self.station_codes.keys())[:10]
            )

        except Exception as e:
            logger.error(
                "particulate_geo_matcher_load_failed",
                error=str(e),
                exc_info=True
            )

    def stations_to_codes(self, names: List[str]) -> List[str]:
        """
        站点名称映射到编码（只支持精确匹配）

        Args:
            names: 站点名称列表，如 ["公园前", "东城"]

        Returns:
            站点编码列表，如 ["1006b", "1037b"]

        Raises:
            ValueError: 如果站点名称不存在
        """
        codes = []
        for name in names:
            if name in self.station_codes:
                codes.append(self.station_codes[name])
            else:
                raise ValueError(
                    f"组分站点 '{name}' 不在组分站点映射表中。"
                    f"可用站点: {', '.join(list(self.station_codes.keys())[:20])}..."
                )
        return codes

    def find_station_by_substring(self, query: str) -> Optional[str]:
        """
        通过子串匹配查找站点名称

        Args:
            query: 查询字符串（如"公园"、"观测"）

        Returns:
            匹配的站点名称，如果没找到返回 None
        """
        # 直接匹配
        if query in self.station_codes:
            return query

        # 子串匹配（优先匹配长名称）
        for station_name in self.station_names:
            if query in station_name or station_name in query:
                return station_name

        return None

    def get_all_station_names(self) -> List[str]:
        """获取所有组分站点名称"""
        return list(self.station_codes.keys())


# 全局单例
_particulate_geo_matcher_instance = None


def get_particulate_geo_matcher() -> ParticulateGeoMatcher:
    """获取颗粒物组分站点地理映射器单例"""
    global _particulate_geo_matcher_instance
    if _particulate_geo_matcher_instance is None:
        _particulate_geo_matcher_instance = ParticulateGeoMatcher()
    return _particulate_geo_matcher_instance

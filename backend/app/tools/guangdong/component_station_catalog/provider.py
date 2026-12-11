"""广东组分体系站点地理目录（query_component 专用）。

数据源：`geo_mappings.json`（超站组分站点编码，格式如 1004b）及其
`station_geo` 城市/区县归属、`station_capabilities` 每站组分监测能力标注
（`vocs`=VOCs 组分、`pm25`=PM2.5 组分，按接口原始数据实测维护）、
`station_coordinates` 经纬度静态增补目录（运维台账组分站普遍缺坐标，
经 `load_sup_station_coordinates` 统一读取；派生站随母站同址回退）。
站点编码此前只用于组分接口取数，城市归属在此补齐后，组分问数才能按城市
展开站点；能力标注用于回答"某城市有无 VOCs/颗粒物组分站"——两者不是
同一批站（VOCs 监测网仅覆盖少数珠三角站点）。
"""

from __future__ import annotations

import json
import re
from typing import Any

import structlog

from app.services.ops_audit.sup_station_geo import load_sup_station_coordinates
from app.services.station_directory import (
    StationDirectoryProvider,
    StationQuery,
    StationRecord,
    matches_query,
)
from app.tools.guangdong.component_query.particulate_geo_matcher import _get_geo_mappings_path, load_capability_map

logger = structlog.get_logger()

# 派生站名后缀：对比方括注（如 "鹤山花果山 (对比方 1)"）与尾随序号
# （如 "鹤山花果山 3"），均与母站同址，坐标随母站回退。
_DERIVED_NAME_SUFFIX = re.compile(r"\s*[(（]对比方\s*\d+[)）]$|\s+\d+$")


class ComponentStationCatalogProvider(StationDirectoryProvider):
    """组分体系（geo_mappings）站点目录 provider。"""

    name = "component_station_catalog"

    def __init__(self) -> None:
        self._records: list[StationRecord] | None = None

    async def list_stations(self, query: StationQuery | None = None) -> list[StationRecord]:
        return [record for record in self._load() if matches_query(record, query)]

    def _load(self) -> list[StationRecord]:
        if self._records is not None:
            return self._records
        path = _get_geo_mappings_path()
        data = json.loads(path.read_text(encoding="utf-8"))
        stations: dict[str, str] = data.get("stations") or {}
        geo: dict[str, dict[str, Any]] = data.get("station_geo") or {}
        capabilities = load_capability_map()
        coordinates = load_sup_station_coordinates()
        records: list[StationRecord] = []
        for name, code in stations.items():
            city_info = geo.get(name) or {}
            lon, lat = self._resolve_coordinates(name, coordinates)
            records.append(
                StationRecord(
                    station_code=str(code or "").strip(),
                    station_name=name,
                    city=str(city_info.get("city") or "").strip(),
                    district=str(city_info.get("district") or "").strip(),
                    longitude=lon,
                    latitude=lat,
                    station_category="component",
                    data_domains=capabilities.get(name, ()),
                    source="component:geo_mappings",
                )
            )
        records.sort(key=lambda item: (item.city, item.district, item.station_name))
        self._records = records
        with_coords = sum(1 for item in records if item.longitude is not None)
        logger.info(
            "component_station_catalog_loaded",
            path=str(path),
            stations=len(records),
            with_coordinates=with_coords,
        )
        return records

    @staticmethod
    def _resolve_coordinates(
        name: str, coordinates: dict[str, tuple[float, float]]
    ) -> tuple[float, float] | None:
        """按站名查静态坐标目录；派生站（对比方/尾随序号）随母站同址回退。

        台账同名条目直接命中；无法解析母站的派生站保持缺坐标（None），
        与上游目录的 fail-open 口径一致。
        """

        name = name.strip()
        if (hit := coordinates.get(name)) is not None:
            return hit
        base = _DERIVED_NAME_SUFFIX.sub("", name)
        if base != name:
            return coordinates.get(base)
        return None

    def cities(self) -> list[str]:
        seen: list[str] = []
        for record in self._load():
            if record.city and record.city not in seen:
                seen.append(record.city)
        return seen

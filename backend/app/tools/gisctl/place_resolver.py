from __future__ import annotations

from dataclasses import dataclass

# 广东 21 地市坐标（纬度, 经度）——原属 pollution_evidence_package，报告链路退役后
# 仅 gisctl 地点解析仍在使用。
CITY_COORDS = {
    "广州": (23.1291, 113.2644),
    "深圳": (22.5431, 114.0579),
    "珠海": (22.2711, 113.5767),
    "汕头": (23.3541, 116.6819),
    "佛山": (23.0219, 113.1214),
    "韶关": (24.8104, 113.5975),
    "湛江": (21.2707, 110.3594),
    "肇庆": (23.0472, 112.4650),
    "江门": (22.5787, 113.0819),
    "茂名": (21.6630, 110.9255),
    "惠州": (23.1115, 114.4152),
    "梅州": (24.2886, 116.1226),
    "汕尾": (22.7862, 115.3753),
    "河源": (23.7437, 114.7007),
    "阳江": (21.8579, 111.9826),
    "清远": (23.6818, 113.0560),
    "东莞": (23.0205, 113.7518),
    "中山": (22.5176, 113.3928),
    "潮州": (23.6567, 116.6226),
    "揭阳": (23.5497, 116.3727),
    "云浮": (22.9151, 112.0445),
}


@dataclass(frozen=True)
class ResolvedPlace:
    name: str
    center: list[float]
    zoom: float | int
    scope: str
    cities: list[str]


REGION_TARGETS: tuple[ResolvedPlace, ...] = (
    ResolvedPlace(
        name="广东",
        center=[113.2665, 23.1322],
        zoom=7,
        scope="province",
        cities=[],
    ),
    ResolvedPlace(
        name="珠三角",
        center=[113.5, 22.8],
        zoom=8,
        scope="region",
        cities=[],
    ),
)


def resolve_place(value: str) -> ResolvedPlace | None:
    """Resolve a known place name to map view metadata.

    This intentionally does not classify natural-language operations. Agent intent
    selection happens through tool calling; this resolver only turns an explicit
    place argument such as "佛山" into coordinates.
    """
    normalized = (value or "").strip()
    if not normalized:
        return None

    for target in REGION_TARGETS:
        aliases = (target.name, f"{target.name}省") if target.name == "广东" else (target.name, "珠江三角洲")
        if normalized in aliases:
            return target

    for city in sorted(CITY_COORDS.keys(), key=len, reverse=True):
        if normalized in (city, f"{city}市"):
            lat, lon = CITY_COORDS[city]
            return ResolvedPlace(
                name=city,
                center=[lon, lat],
                zoom=10,
                scope="city",
                cities=[city],
            )

    return None

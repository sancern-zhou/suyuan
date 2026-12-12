"""Map payload helpers for the AMap visualization tool."""
from typing import List, Dict, Any, Optional
import structlog

logger = structlog.get_logger()


def _to_float(value: Any) -> Optional[float]:
    """Safely convert value to float."""
    if value is None:
        return None
    try:
        if isinstance(value, str):
            stripped = value.strip()
            if stripped == "":
                return None
            return float(stripped)
        return float(value)
    except (TypeError, ValueError):
        return None


def generate_map_payload(
    station: Dict[str, Any],
    enterprises: List[Dict[str, Any]],
    upwind_paths: Optional[List[Dict[str, Any]]] = None,
    sectors: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Generate AMap payload for displaying station, enterprises, and wind analysis.

    Args:
        station: Station info with lng, lat, name
        enterprises: List of enterprises with lng, lat, name, industry, score, etc.
        upwind_paths: Optional upwind trajectory paths
        sectors: Optional wind sectors

    Returns:
        AMap-compatible payload dict
    """
    # Default map center to station location
    # Support multiple field name variations for coordinates:
    # - longitude/latitude: standardized format (station-level)
    # - lng/lat: common abbreviation (enterprise data)
    # - lon/lat: city-level API format
    station_lng = _to_float(
        station.get("longitude") or
        station.get("lng") or
        station.get("lon") or
        station.get("经度")
    )
    station_lat = _to_float(
        station.get("latitude") or
        station.get("lat") or
        station.get("纬度")
    )

    if station_lng is None:
        station_lng = 113.3
    if station_lat is None:
        station_lat = 23.1

    map_center = {"lng": station_lng, "lat": station_lat}

    # Format station
    station_marker = {
        "lng": station_lng,
        "lat": station_lat,
        "name": station.get("station_name", station.get("name", "目标站点")),
    }

    # Format enterprises
    enterprise_markers = []
    for ent in enterprises:
        if not isinstance(ent, dict):
            continue

        # Support multiple field name variations for enterprise coordinates
        lng = _to_float(
            ent.get("longitude") or
            ent.get("lng") or
            ent.get("lon") or
            ent.get("经度")
        )
        lat = _to_float(
            ent.get("latitude") or
            ent.get("lat") or
            ent.get("纬度")
        )

        if lng is None or lat is None:
            logger.debug("map_enterprise_skipped", reason="invalid_coordinates", enterprise=ent.get("name"))
            continue

        marker = {
            "lng": lng,
            "lat": lat,
            "name": ent.get("name", ent.get("企业名称", "企业")),
            "industry": ent.get("industry", ent.get("行业", "")),
            "distance": ent.get("distance", ent.get("距离")),
        }

        # Optional fields
        if "score" in ent or "评分" in ent:
            marker["score"] = ent.get("score", ent.get("评分"))
        if "emissions" in ent or "排放信息" in ent:
            marker["emissions"] = ent.get("emissions", ent.get("排放信息"))

        enterprise_markers.append(marker)

    payload = {
        "map_center": map_center,
        "station": station_marker,
        "enterprises": enterprise_markers,
    }

    # Add optional elements
    if upwind_paths:
        payload["upwind_paths"] = upwind_paths
    if sectors:
        payload["sectors"] = sectors

    return payload

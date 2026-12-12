"""
Client wrappers for external API services.
"""
from typing import List, Dict, Any, Optional
from app.utils.http_client import http_client
from config.settings import settings
import structlog

logger = structlog.get_logger()


class StationAPIClient:
    """Client for Station & District Query API (port 9092)."""

    def __init__(self):
        self.base_url = settings.station_api_base_url

    async def get_station_by_name(
        self, station_name: str, top_k: int = 1
    ) -> Optional[Dict[str, Any]]:
        """
        Query station district info by name.

        Args:
            station_name: Station name (supports fuzzy matching)
            top_k: Number of top matches to return

        Returns:
            Station information dict
        """
        try:
            url = f"{self.base_url}/api/station-district/by-station-name"
            params = {"station_name": station_name, "top_k": top_k}
            response = await http_client.get(url, params=params)

            if response.get("status") == "success":
                data = response.get("data")
                return data if isinstance(data, dict) else (data[0] if data else None)
            return None
        except Exception as e:
            logger.error("station_query_failed", station_name=station_name, error=str(e))
            return None

    async def get_nearby_stations(
        self,
        station_name: str,
        max_distance: float = 10.0,
        max_results: int = 5,
    ) -> List[Dict[str, Any]]:
        """
        Query nearby stations by station name.

        Args:
            station_name: Reference station name
            max_distance: Maximum distance in kilometers
            max_results: Maximum number of results

        Returns:
            List of nearby stations
        """
        try:
            url = f"{self.base_url}/api/nearest-stations/by-station-name"
            params = {
                "station_name": station_name,
                "max_distance": max_distance,
                "max_results": max_results,
            }
            response = await http_client.get(url, params=params)

            if response.get("status") == "success":
                return response.get("data", [])
            return []
        except Exception as e:
            logger.error("nearby_stations_failed", station_name=station_name, error=str(e))
            return []

    async def get_city_stations(
        self,
        city_name: str,
        station_type_id: Optional[float] = None,
        fields: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Query all stations in a city with optional type filtering.

        Args:
            city_name: City name (supports fuzzy matching)
            station_type_id: Station type ID filter (1.0 = 国控站点)
            fields: Comma-separated field list (name,code,lat,lon,district,township,type_id)

        Returns:
            List of stations in the city
        """
        try:
            url = f"{self.base_url}/api/station-district/by-city"
            params = {"city_name": city_name}

            if station_type_id is not None:
                params["station_type_id"] = station_type_id

            if fields:
                params["fields"] = fields

            response = await http_client.get(url, params=params)

            if response.get("status") == "success":
                return response.get("data", [])
            return []
        except Exception as e:
            logger.error("city_stations_failed", city_name=city_name, error=str(e))
            return []

    async def get_nearby_cities(
        self,
        city_name: str,
        k: int = 3,
        station_type_id: Optional[float] = None,
        fields: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Query nearby cities and their stations (based on city centroid distance).

        Args:
            city_name: City name (supports fuzzy matching)
            k: Number of nearby cities to return (3-5)
            station_type_id: Station type ID filter (1.0 = 国控站点)
            fields: Comma-separated field list

        Returns:
            Dict with neighbors list containing city info and stations
        """
        try:
            url = f"{self.base_url}/api/nearest-stations/by-city-neighbors"
            params = {"city_name": city_name, "k": k}

            if station_type_id is not None:
                params["station_type_id"] = station_type_id

            if fields:
                params["fields"] = fields

            response = await http_client.get(url, params=params)

            if response.get("status") == "success":
                return response
            return {"neighbors": []}
        except Exception as e:
            logger.error("nearby_cities_failed", city_name=city_name, error=str(e))
            return {"neighbors": []}

    async def get_nearest_superstation(
        self,
        station_name: str,
        max_distance: float = 100.0,
        max_results: int = 1,
    ) -> Optional[Dict[str, Any]]:
        """
        Query nearest superstation (component station with code ending in 'B') by station name.

        Args:
            station_name: Regular station name (supports fuzzy matching)
            max_distance: Maximum distance in kilometers (default 100.0)
            max_results: Number of nearest superstations to return (default 1)

        Returns:
            Nearest superstation info dict, or None if not found
        """
        try:
            url = f"{self.base_url}/api/nearest-stations/by-station-name-nearest-super"
            params = {
                "station_name": station_name,
                "max_distance": max_distance,
                "max_results": max_results,
            }
            response = await http_client.get(url, params=params)

            if response.get("status") == "success":
                data = response.get("data", [])
                if data and len(data) > 0:
                    logger.info(
                        "nearest_superstation_found",
                        station_name=station_name,
                        superstation_name=data[0].get("站点名称"),
                        distance_km=data[0].get("距离"),
                    )
                    return data[0]
                else:
                    logger.warning(
                        "nearest_superstation_not_found",
                        station_name=station_name,
                        max_distance=max_distance,
                    )
                    return None
            return None
        except Exception as e:
            logger.error("nearest_superstation_failed", station_name=station_name, error=str(e))
            return None



# Global client instance
station_api = StationAPIClient()

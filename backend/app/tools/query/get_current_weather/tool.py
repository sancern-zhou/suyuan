"""
Get Current Weather Tool

LLM可调用的当前天气查询工具

功能：
- 实时调用 Open-Meteo Current Weather API
- 返回指定位置的当前实时天气状况
- 包含温度、湿度、风速、降水等实时数据
"""
from typing import Dict, Any, Optional
from datetime import datetime
import structlog

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.external_apis.openmeteo_client import OpenMeteoClient

logger = structlog.get_logger()


class GetCurrentWeatherTool(LLMTool):
    """
    当前天气查询工具

    给LLM提供获取当前实时天气的能力
    注意：此工具实时调用API，不从数据库读取
    """

    def __init__(self):
        function_schema = {
            "name": "get_current_weather",
            "description": "获取指定位置的当前实时天气状况，包含温度、湿度、风速、降水、气压等实时气象要素",
            "parameters": {
                "type": "object",
                "properties": {
                    "lat": {
                        "type": "number",
                        "description": "纬度"
                    },
                    "lon": {
                        "type": "number",
                        "description": "经度"
                    },
                    "location_name": {
                        "type": "string",
                        "description": "位置名称（用于显示）"
                    }
                },
                "required": ["lat", "lon"]
            }
        }

        super().__init__(
            name="get_current_weather",
            description="Get current weather conditions (real-time API call)",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0"
        )

        self.client = OpenMeteoClient()

    async def execute(
        self,
        lat: float,
        lon: float,
        location_name: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行当前天气查询

        Args:
            lat: 纬度
            lon: 经度
            location_name: 位置名称（用于显示）

        Returns:
            Dict: 当前天气数据，包含：
                - location: 位置信息
                - current: 当前天气数据
                - observation_time: 观测时间
        """
        try:
            logger.info(
                "current_weather_query_started",
                lat=lat,
                lon=lon,
                location=location_name
            )

            # 实时调用 API（不从数据库读取）
            weather_data = await self.client.fetch_current_weather(
                lat=lat,
                lon=lon
            )

            # 解析并格式化数据
            result = self._format_current_weather(
                weather_data=weather_data,
                lat=lat,
                lon=lon,
                location_name=location_name
            )

            logger.info(
                "current_weather_query_successful",
                lat=lat,
                lon=lon,
                temperature=result.get("current", {}).get("temperature_2m")
            )

            return result

        except Exception as e:
            logger.error(
                "current_weather_query_failed",
                lat=lat,
                lon=lon,
                error=str(e),
                exc_info=True
            )
            from app.schemas.unified import UnifiedData, DataType, DataStatus, DataMetadata
            return UnifiedData(
                status=DataStatus.FAILED,
                success=False,
                error=str(e),
                data=None,
                metadata=DataMetadata(
                    data_type=DataType.WEATHER,
                    schema_version="v2.0",  # ✅ UDF v2.0 标记
                    lat=lat,
                    lon=lon,
                    source="Open-Meteo Current Weather API",
                    scenario="current_weather_query",
                    generator="get_current_weather"
                ),
                summary=f"❌ 当前天气查询失败: {str(e)}"
            ).dict()

    def _format_current_weather(
        self,
        weather_data: Dict[str, Any],
        lat: float,
        lon: float,
        location_name: Optional[str]
    ) -> Dict[str, Any]:
        """
        格式化当前天气数据（UDF v2.0标准格式）

        Args:
            weather_data: API返回的原始数据
            lat: 纬度
            lon: 经度
            location_name: 位置名称

        Returns:
            Dict: UDF v2.0格式的当前天气数据
        """
        from app.schemas.unified import UnifiedData, DataStatus, DataType, DataMetadata, UnifiedDataRecord

        current = weather_data.get("current", {})
        if not isinstance(current, dict) or not current:
            return UnifiedData(
                status=DataStatus.FAILED,
                success=False,
                error="上游响应缺少 current 字段，无法解释实时天气结果",
                data=None,
                metadata=DataMetadata(
                    data_type=DataType.WEATHER,
                    schema_version="v2.0",
                    lat=lat,
                    lon=lon,
                    source="Open-Meteo Current Weather API",
                    scenario="current_weather_query",
                    generator="get_current_weather",
                ),
                summary="Open-Meteo 响应缺少 current 字段，本次未获得可解释的实时天气记录。",
            ).dict()

        # 上游 200 但缺 current 数据（HTTP 200 的空响应/异常响应）不是零行：
        # 按"无法解释的响应"报 failed，绝不用 NaN 填满字段后宣称成功
        if not current or current.get("temperature_2m") is None:
            logger.warning(
                "current_weather_missing_current",
                lat=lat,
                lon=lon,
                response_keys=list(weather_data.keys()) if isinstance(weather_data, dict) else type(weather_data).__name__,
            )
            return UnifiedData(
                status=DataStatus.FAILED,
                success=False,
                error="上游响应缺少 current 实时数据",
                data=None,
                metadata=DataMetadata(
                    data_type=DataType.WEATHER,
                    schema_version="v2.0",
                    lat=lat,
                    lon=lon,
                    source="Open-Meteo Current Weather API",
                    scenario="current_weather_query",
                    generator="get_current_weather"
                ),
                summary=(
                    f"上游未返回 {location_name or f'({lat}, {lon})'} 的 current 实时数据，"
                    "本次无法获取当前天气（响应结构无法解释）"
                ),
            ).dict()

        # 构建UnifiedDataRecord。规范（query-tool-development §2）：缺测保留 null，
        # 不用 NaN 占位——NaN 会原样进入模型可见 JSON，且与 weather 契约 number|null 不符
        def safe_float(value):
            """安全转换为float；上游缺测保留 None"""
            if value is None:
                return None
            return value

        record = UnifiedDataRecord(
            timestamp=current.get("time", datetime.now().isoformat()),
            lat=lat,
            lon=lon,
            measurements={
                "temperature_2m": safe_float(current.get("temperature_2m")),
                "relative_humidity_2m": safe_float(current.get("relative_humidity_2m")),
                "apparent_temperature": safe_float(current.get("apparent_temperature")),
                "is_day": current.get("is_day"),
                "precipitation": safe_float(current.get("precipitation")),
                "rain": safe_float(current.get("rain")),
                "showers": safe_float(current.get("showers")),
                "snowfall": safe_float(current.get("snowfall")),
                "weather_code": current.get("weather_code"),
                "cloud_cover": safe_float(current.get("cloud_cover")),
                "surface_pressure": safe_float(current.get("surface_pressure")),
                "wind_speed_10m": safe_float(current.get("wind_speed_10m")),
                "wind_direction_10m": safe_float(current.get("wind_direction_10m")),
                "wind_gusts_10m": safe_float(current.get("wind_gusts_10m")),
            }
        )

        # 要素完整度：数值类要素中上游实际返回的非空占比（is_day/weather_code 是代码不参与）
        expected_fields = [k for k in record.measurements if k not in ("is_day", "weather_code")]
        present_fields = [k for k in expected_fields if record.measurements.get(k) is not None]
        missing_fields = [k for k in expected_fields if k not in present_fields]
        quality_score = round(len(present_fields) / len(expected_fields), 2) if expected_fields else None

        # 构建元数据
        metadata = DataMetadata(
            data_type=DataType.WEATHER,
            schema_version="v2.0",  # ✅ UDF v2.0 标记
            record_count=1,
            lat=lat,
            lon=lon,
            source="Open-Meteo Current Weather API",
            # 规范 §2：metadata 保存程序实际事实——按本次实际返回的要素占比计算，
            # 不写硬编码虚构值
            quality_score=quality_score,
            # v2.0 新增字段
            scenario="current_weather_query",
            generator="get_current_weather"
        )

        # 构建摘要
        temp = current.get("temperature_2m")
        humidity = current.get("relative_humidity_2m")
        wind_speed = current.get("wind_speed_10m")
        summary = f"✅ 获取 {location_name or f'({lat}, {lon})'} 当前天气数据成功"
        if temp is not None:
            summary += f"：温度 {temp}°C"
        if humidity is not None:
            summary += f"，湿度 {humidity}%"
        if wind_speed is not None:
            summary += f"，风速 {wind_speed}km/h"
        # 规范 §2：影响结论的限制必须在模型可见内容中保留——缺测要素在 summary 点名
        if missing_fields:
            summary += f"。上游未返回 {len(missing_fields)} 项要素：{', '.join(missing_fields)}（为缺测，非零值）"

        # 返回UDF v2.0标准格式
        result = UnifiedData(
            status=DataStatus.SUCCESS,
            success=True,
            data=[record],
            metadata=metadata,
            summary=summary
        ).dict()
        result["metadata"]["quality_score_basis"] = (
            f"数值要素非空占比 {len(present_fields)}/{len(expected_fields)}"
        )
        return result

"""
广东省 Suncere API 查询工具注册模块

将现有的查询函数包装为 LLMTool，供 Agent 调用
"""
import asyncio
from typing import Dict, Any, List, Optional
import structlog
from datetime import datetime

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.agent.context.execution_context import ExecutionContext


logger = structlog.get_logger()


def _record_externalization(
    result: Dict[str, Any],
    *,
    file_path: Optional[str],
    original_count: int,
    sample_count: int,
) -> None:
    """外部化采样后在 summary / metadata 里声明总量、样本量与资源引用。

    展示采样本身不构成 partial：status / success 由底层结果决定，这里不改写。
    """
    metadata = result.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        result["metadata"] = metadata
    metadata["externalized"] = True
    metadata["sample_count"] = sample_count
    metadata["original_count"] = original_count
    if file_path:
        metadata["file_path"] = file_path

    original_summary = result.get("summary", "")
    externalization_note = (
        f"（共 {original_count} 条已全部保存至 {file_path}，当前展示 {sample_count} 条样例）"
    )
    if original_summary:
        result["summary"] = f"{original_summary}{externalization_note}"
    else:
        result["summary"] = f"查询完成{externalization_note}"


def _apply_externalization_if_needed(result: Dict[str, Any], context: ExecutionContext, tool_name: str) -> Dict[str, Any]:
    """
    应用数据外部化检查（通用函数）

    如果结果包含大量数据（>24条），自动进行采样和外部化。
    只做展示采样，不构成 partial；不改写底层 status/success/data 语义
    （empty / partial / failed 原样保留）。底层历史路径缺 status 时按
    success 推断补齐（success=True → success，False → failed）。

    Args:
        result: 原始查询结果
        context: 执行上下文
        tool_name: 工具名称（用于日志）

    Returns:
        处理后的结果（可能已外部化）
    """
    if not isinstance(result, dict):
        return result

    # 底层返回缺 status 的历史路径：按 success 推断补齐，不覆盖已有状态
    if "status" not in result:
        result["status"] = "failed" if result.get("success") is False else "success"

    # 检查是否有 file_path 且数据量大
    has_file_path = 'file_path' in result and result.get('file_path')
    data = result.get('data', [])

    if not isinstance(data, list):
        return result

    # 展示采样只作用于成功/部分结果；empty / failed 结果保持原样
    if result.get("status") not in ("success", "partial"):
        return result

    has_large_data = len(data) > 24

    if has_file_path and has_large_data:
        # 已外部化，只返回样本数据
        original_data = result['data']
        sample_data = original_data[:24]  # 前24条作为样本

        # 更新返回结果
        result['data'] = sample_data
        result['original_count'] = len(original_data)
        result['sample_count'] = len(sample_data)
        result['externalized'] = True
        _record_externalization(
            result,
            file_path=result.get('file_path'),
            original_count=len(original_data),
            sample_count=len(sample_data),
        )

        logger.info(
            "gd_suncere_tool_data_externalized",
            tool=tool_name,
            original_count=len(original_data),
            sample_count=len(sample_data),
            file_path=result.get('file_path')[:50] if result.get('file_path') else None
        )

    elif not has_file_path and has_large_data:
        # 未外部化但数据量大，需要外部化
        try:
            file_path = context.save_data(
                data=data,
                schema="air_quality_unified",
                metadata={
                    "tool": tool_name,
                    "record_count": len(data),
                    "auto_externalized": True
                }
            )

            sample_data = data[:24]
            result['data'] = sample_data
            result['file_path'] = file_path
            result['original_count'] = len(data)
            result['sample_count'] = len(sample_data)
            result['externalized'] = True
            _record_externalization(
                result,
                file_path=file_path,
                original_count=len(data),
                sample_count=len(sample_data),
            )

            logger.info(
                "gd_suncere_tool_auto_externalized",
                tool=tool_name,
                original_count=len(data),
                sample_count=len(sample_data),
                file_path=file_path[:50] if file_path else None
            )
        except Exception as save_error:
            logger.warning(
                "gd_suncere_tool_externalize_failed",
                tool=tool_name,
                error=str(save_error)
            )

    return result


class QueryGDSuncereCityHourTool(LLMTool):
    """
    广东省城市小时数据查询工具

    用于查询广东省城市级别的小时空气质量数据
    """

    def __init__(self):
        function_schema = {
            "name": "query_gd_suncere_city_hour",
            "description": (
                "查询广东省城市级小时空气质量数据，适合时序、过程追溯、区域传输和多城市小时对比。"
                "城市名自动映射编码；ns_type=2新国标、1旧国标；未指定 data_type 时按结束日期判断数据源；include_weather默认true。"
                "站点级小时数据用query_gd_suncere_station_hour_new。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "cities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "城市名称列表"
                    },
                    "start_time": {
                        "type": "string",
                        "description": "开始时间，格式 'YYYY-MM-DD HH:MM:SS'"
                    },
                    "end_time": {
                        "type": "string",
                        "description": "结束时间，格式 'YYYY-MM-DD HH:MM:SS'"
                    },
                    "include_weather": {
                        "type": "boolean",
                        "description": "是否包含气象字段，默认true"
                    },
                    "data_type": {
                        "type": "integer", "enum": [0, 1, 2, 3],
                        "description": "0原始实况，1审核实况，2原始标况，3审核标况。跨近期分界的小时查询请明确指定。"
                    },
                    "ns_type": {
                        "type": "integer",
                        "description": "标准类型：2=新国标，1=旧国标；默认2",
                        "enum": [1, 2],
                        "default": 2
                    },
                },
                "required": ["cities", "start_time", "end_time"]
            }
        }

        super().__init__(
            name="query_gd_suncere_city_hour",
            description="Query Guangdong city hourly air quality data - Suncere API",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True
        )

    async def execute(
        self,
        context: ExecutionContext,
        cities: List[str],
        start_time: str,
        end_time: str,
        include_weather: bool = True,
        ns_type: int = 2,
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行城市小时数据查询

        Args:
            context: 执行上下文
            cities: 城市名称列表
            start_time: 开始时间
            end_time: 结束时间
            include_weather: 是否包含气象字段
            ns_type: 标准类型（2新国标，1旧国标）

        Returns:
            UDF v2.0格式的查询结果
        """
        from app.tools.query.query_gd_suncere import execute_query_gd_suncere_station_hour

        logger.info(
            "query_gd_suncere_city_hour_tool_start",
            cities=cities,
            start_time=start_time,
            end_time=end_time,
            include_weather=include_weather,
            ns_type=ns_type,
            session_id=getattr(context, 'session_id', 'unknown')
        )

        result = await asyncio.to_thread(
            execute_query_gd_suncere_station_hour,
            response_format="structured",
            data_type=kwargs.get("data_type"),
            cities=cities,
            start_time=start_time,
            end_time=end_time,
            context=context,
            include_weather=include_weather,
            ns_type=ns_type,
        )

        # 应用数据外部化检查
        result = _apply_externalization_if_needed(result, context, "query_gd_suncere_city_hour")

        return result


class QueryGDSuncereStationHourTool(LLMTool):
    """
    广东省站点小时数据查询工具

    用于查询广东省站点级别的小时空气质量数据
    LLM 只传城市名，工具内部自动展开为站点代码
    """

    def __init__(self):
        function_schema = {
            "name": "query_gd_suncere_station_hour_new",
            "description": (
                "查询广东省站点级小时空气质量数据。"
                "用户提到具体站点或需要站点级小时数据时使用；城市聚合小时数据用query_gd_suncere_city_hour。"
                "通过ns_type选择标准：2新国标，1旧国标。cities和stations至少提供一个；station_type仅cities时生效；include_weather默认true。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "station_type": {
                        "type": "string",
                        "description": "站点类型，仅cities时生效，默认国控"
                    },
                    "cities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "城市列表，可自动展开站点"
                    },
                    "stations": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "站点名称列表，使用时不需要station_type"
                    },
                    "start_time": {
                        "type": "string",
                        "description": "开始时间，格式 'YYYY-MM-DD HH:MM:SS'"
                    },
                    "end_time": {
                        "type": "string",
                        "description": "结束时间，格式 'YYYY-MM-DD HH:MM:SS'"
                    },
                    "include_weather": {
                        "type": "boolean",
                        "description": "是否包含气象字段，默认true"
                    },
                    "data_type": {
                        "type": "integer",
                        "description": "数据类型：0原始实况，1审核实况，2原始标况，3审核标况；不传时自动判断",
                        "enum": [0, 1, 2, 3]
                    },
                    "ns_type": {
                        "type": "integer",
                        "description": "标准类型：2=新国标，1=旧国标；默认2",
                        "enum": [1, 2],
                        "default": 2
                    },
                },
                "required": ["start_time", "end_time"]
            }
        }

        super().__init__(
            name="query_gd_suncere_station_hour_new",
            description="Query Guangdong station hourly air quality data - Suncere API",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="2.0.0",
            requires_context=True
        )

    async def execute(
        self,
        context: ExecutionContext,
        start_time: str,
        end_time: str,
        station_type: Optional[str] = None,
        cities: Optional[List[str]] = None,
        stations: Optional[List[str]] = None,
        include_weather: bool = True,
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行站点小时数据查询

        Args:
            context: 执行上下文
            start_time: 开始时间
            end_time: 结束时间
            station_type: 站点类型（可选，仅在使用cities时有效，默认国控）
            cities: 城市名称列表（与stations至少提供一个）
            stations: 站点名称列表（与cities至少提供一个）
            include_weather: 是否包含气象字段

        Returns:
            UDF v2.0格式的查询结果
        """
        from app.tools.query.query_gd_suncere import execute_query_gd_suncere_station_hour_real

        # 验证cities或stations至少提供一个
        if not cities and not stations:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "summary": "必须提供cities或stations参数。为避免数据量过大，不支持全省查询。请指定具体城市或站点。",
                "metadata": {
                    "error": "Missing cities or stations parameter",
                    "suggestion": "请提供需要查询的城市或站点"
                }
            }

        # 智能推断 station_type
        # 规则1: 如果使用 stations 参数，不需要 station_type（站点名称已确定类型）
        # 规则2: 如果只使用 cities 参数且没有 station_type，默认使用"国控"
        if stations and not cities:
            # 场景1: 只提供站点名称，不需要 station_type
            if station_type:
                logger.warning(
                    "query_gd_suncere_station_hour_ignored_station_type",
                    reason="使用stations参数时，station_type将被忽略",
                    stations=stations,
                    provided_station_type=station_type
                )
            # 不传递 station_type
            effective_station_type = None
        elif cities and not stations:
            # 场景2: 只提供城市名称，使用默认的"国控"或用户指定的 station_type
            effective_station_type = station_type or "国控"
        else:
            # 场景3: 同时提供 cities 和 stations，使用用户指定的 station_type（如果有）
            effective_station_type = station_type

        logger.info(
            "query_gd_suncere_station_hour_tool_start",
            cities=cities,
            stations=stations,
            station_type=station_type,
            effective_station_type=effective_station_type,
            start_time=start_time,
            end_time=end_time,
            include_weather=include_weather,
            data_type=kwargs.get("data_type"),
            ns_type=kwargs.get("ns_type", 2),
            session_id=getattr(context, 'session_id', 'unknown')
        )

        result = await asyncio.to_thread(
            execute_query_gd_suncere_station_hour_real,
            response_format="structured",
            start_time=start_time,
            end_time=end_time,
            context=context,
            cities=cities,
            stations=stations,
            station_type=effective_station_type,
            include_weather=include_weather,
            data_type=kwargs.get("data_type"),
            ns_type=kwargs.get("ns_type", 2),
        )

        # 应用数据外部化检查
        result = _apply_externalization_if_needed(result, context, "query_gd_suncere_station_hour_new")

        return result


class QueryGDSuncereStationDayTool(LLMTool):
    """
    广东省站点日数据查询工具

    用于查询广东省站点级别的日空气质量数据
    """

    def __init__(self):
        function_schema = {
            "name": "query_gd_suncere_station_day_new",
            "description": (
                "查询广东省站点级日空气质量数据。"
                "用户提到具体站点或需要站点级日均数据时使用；城市聚合日数据用query_gd_suncere_city_day。"
                "通过ns_type选择标准：2新国标，1旧国标。cities和stations至少提供一个；station_type仅cities时生效。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "station_type": {
                        "type": "string",
                        "description": "站点类型，仅cities时生效，默认国控"
                    },
                    "cities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "城市列表，可自动展开站点"
                    },
                    "stations": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "站点名称列表，使用时不需要station_type"
                    },
                    "start_date": {
                        "type": "string",
                        "description": "开始日期，格式 'YYYY-MM-DD'"
                    },
                    "end_date": {
                        "type": "string",
                        "description": "结束日期，格式 'YYYY-MM-DD'"
                    },
                    "data_type": {
                        "type": "integer",
                        "description": "数据类型：0原始实况，1审核实况，2原始标况，3审核标况；不传时自动选择今天及此前3个自然日原始、更早审核",
                        "enum": [0, 1, 2, 3]
                    },
                    "sand_type": {
                        "type": "integer",
                        "description": "接口扣沙类型：0不扣沙，1扣沙；默认1（扣沙）",
                        "enum": [0, 1],
                        "default": 1
                    },
                    "ns_type": {
                        "type": "integer",
                        "description": "标准类型：2=新国标，1=旧国标；默认2",
                        "enum": [1, 2],
                        "default": 2
                    },
                },
                "required": ["start_date", "end_date"]
            }
        }

        super().__init__(
            name="query_gd_suncere_station_day_new",
            description="Query Guangdong station daily air quality data - Suncere API",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="2.0.0",
            requires_context=True
        )

    async def execute(
        self,
        context: ExecutionContext,
        start_date: str,
        end_date: str,
        station_type: Optional[str] = None,
        cities: Optional[List[str]] = None,
        stations: Optional[List[str]] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行站点日数据查询

        Args:
            context: 执行上下文
            start_date: 开始日期
            end_date: 结束日期
            station_type: 站点类型（可选，仅在使用cities时有效，默认国控）
            cities: 城市名称列表（与stations至少提供一个）
            stations: 站点名称列表（与cities至少提供一个）

        Returns:
            UDF v2.0格式的查询结果
        """
        from app.tools.query.query_gd_suncere import execute_query_gd_suncere_station_day

        # 验证cities或stations至少提供一个
        if not cities and not stations:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "summary": "必须提供cities或stations参数。为避免数据量过大，不支持全省查询。请指定具体城市或站点。",
                "metadata": {
                    "error": "Missing cities or stations parameter",
                    "suggestion": "请提供需要查询的城市或站点"
                }
            }

        # 智能推断 station_type
        # 规则1: 如果使用 stations 参数，不需要 station_type（站点名称已确定类型）
        # 规则2: 如果只使用 cities 参数且没有 station_type，默认使用"国控"
        if stations and not cities:
            # 场景1: 只提供站点名称，不需要 station_type
            if station_type:
                logger.warning(
                    "query_gd_suncere_station_day_ignored_station_type",
                    reason="使用stations参数时，station_type将被忽略",
                    stations=stations,
                    provided_station_type=station_type
                )
            # 不传递 station_type
            effective_station_type = None
        elif cities and not stations:
            # 场景2: 只提供城市名称，使用默认的"国控"或用户指定的 station_type
            effective_station_type = station_type or "国控"
        else:
            # 场景3: 同时提供 cities 和 stations，使用用户指定的 station_type（如果有）
            effective_station_type = station_type

        logger.info(
            "query_gd_suncere_station_day_tool_start",
            cities=cities,
            stations=stations,
            station_type=station_type,
            effective_station_type=effective_station_type,
            start_date=start_date,
            end_date=end_date,
            data_type=kwargs.get("data_type"),
            sand_type=kwargs.get("sand_type", 1),
            ns_type=kwargs.get("ns_type", 2),
            session_id=getattr(context, 'session_id', 'unknown')
        )

        result = await asyncio.to_thread(
            execute_query_gd_suncere_station_day,
            response_format="structured",
            start_date=start_date,
            end_date=end_date,
            context=context,
            cities=cities,
            stations=stations,
            station_type=effective_station_type,
            data_type=kwargs.get("data_type"),
            sand_type=kwargs.get("sand_type", 1),
            ns_type=kwargs.get("ns_type", 2),
        )

        # 应用数据外部化检查
        result = _apply_externalization_if_needed(result, context, "query_gd_suncere_station_day_new")

        return result


class QueryGDSuncereRegionalComparisonTool(LLMTool):
    """
    广东省区域对比数据查询工具

    用于查询目标城市与周边城市的对比数据
    """

    def __init__(self):
        function_schema = {
            "name": "query_gd_suncere_regional_comparison",
            "description": (
                "查询广东省目标城市与周边城市小时数据，用于区域传输、本地生成与外部输送对比。"
                "城市名自动映射编码；未指定 data_type 时按结束日期判断数据源。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "target_city": {
                        "type": "string",
                        "description": "目标城市名称"
                    },
                    "nearby_cities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "周边城市名称列表"
                    },
                    "start_time": {
                        "type": "string",
                        "description": "开始时间，格式 'YYYY-MM-DD HH:MM:SS'"
                    },
                    "end_time": {
                        "type": "string",
                        "description": "结束时间，格式 'YYYY-MM-DD HH:MM:SS'"
                    }
                },
                "required": ["target_city", "nearby_cities", "start_time", "end_time"]
            }
        }

        super().__init__(
            name="query_gd_suncere_regional_comparison",
            description="Query Guangdong regional comparison air quality data - Suncere API",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True
        )

    async def execute(
        self,
        context: ExecutionContext,
        target_city: str,
        nearby_cities: List[str],
        start_time: str,
        end_time: str,
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行区域对比数据查询

        Args:
            context: 执行上下文
            target_city: 目标城市名称
            nearby_cities: 周边城市名称列表
            start_time: 开始时间
            end_time: 结束时间

        Returns:
            UDF v2.0格式的查询结果
        """
        from app.tools.query.query_gd_suncere import execute_query_gd_suncere_regional_comparison

        logger.info(
            "query_gd_suncere_regional_comparison_tool_start",
            target_city=target_city,
            nearby_cities=nearby_cities,
            start_time=start_time,
            end_time=end_time,
            session_id=getattr(context, 'session_id', 'unknown')
        )

        result = await asyncio.to_thread(
            execute_query_gd_suncere_regional_comparison,
            target_city=target_city,
            nearby_cities=nearby_cities,
            start_time=start_time,
            end_time=end_time,
            context=context
        )

        # 应用数据外部化检查
        result = _apply_externalization_if_needed(result, context, "query_gd_suncere_regional_comparison")

        return result


class QueryGDSuncereCityDayTool(LLMTool):
    """
    广东省城市日数据查询工具

    用于查询广东省城市级别的日空气质量数据
    """

    def __init__(self):
        function_schema = {
            "name": "query_gd_suncere_city_day",
            "description": (
                "查询广东省城市级日空气质量数据，适合日变化、多城市日均对比和长时间序列分析。"
                "城市名自动映射编码；单接口通过ns_type选择标准：2新国标，1旧国标。"
                "cal_area_type默认0总站；data_type默认None自动选择今天及此前3个自然日原始、更早审核；sand_type透传接口扣沙参数。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "cities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "城市名称列表"
                    },
                    "start_date": {
                        "type": "string",
                        "description": "开始日期，格式 'YYYY-MM-DD'"
                    },
                    "end_date": {
                        "type": "string",
                        "description": "结束日期，格式 'YYYY-MM-DD'"
                    },
                    "data_type": {
                        "type": "integer",
                        "description": "数据类型：0原始实况，1审核实况，2原始标况，3审核标况；不传时自动选择今天及此前3个自然日原始、更早审核",
                        "enum": [0, 1, 2, 3]
                    },
                    "sand_type": {
                        "type": "integer",
                        "description": "接口扣沙类型：0不扣沙，1扣沙；默认1（扣沙）",
                        "enum": [0, 1],
                        "default": 1
                    },
                    "ns_type": {
                        "type": "integer",
                        "description": "标准类型：2=新国标，1=旧国标；默认2",
                        "enum": [1, 2],
                        "default": 2
                    },
                    "cal_area_type": {
                        "type": "integer",
                        "description": "统计类型：0=总站，2=省站，3=国控，4=国控+省控，5=国控+省控(除区域)；默认0",
                        "enum": [0, 2, 3, 4, 5],
                        "default": 0
                    },
                },
                "required": ["cities", "start_date", "end_date"]
            }
        }

        super().__init__(
            name="query_gd_suncere_city_day",
            description="Query Guangdong city daily air quality data - Suncere API",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True
        )

    async def execute(
        self,
        context: ExecutionContext,
        cities: List[str],
        start_date: str,
        end_date: str,
        data_type: Optional[int] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行城市日数据查询

        Args:
            context: 执行上下文
            cities: 城市名称列表
            start_date: 开始日期
            end_date: 结束日期
            data_type: 数据类型（0原始实况，1审核实况，2原始标况，3审核标况）；
                      None时自动近三天原始、三天外审核，默认None
            **kwargs: 工具参数
                - sand_type: 接口扣沙类型（0不扣沙，1扣沙）

        Returns:
            UDF v2.0格式的查询结果
        """
        from app.tools.query.query_gd_suncere import execute_query_gd_suncere_city_day

        # 提取可选参数
        sand_type = kwargs.get("sand_type", 1)  # 默认1（扣沙）
        ns_type = kwargs.get("ns_type", 2)
        cal_area_type = kwargs.get("cal_area_type", 0)

        logger.info(
            "query_gd_suncere_city_day_tool_start",
            cities=cities,
            start_date=start_date,
            end_date=end_date,
            data_type=data_type,
            sand_type=sand_type,
            ns_type=ns_type,
            cal_area_type=cal_area_type,
            session_id=getattr(context, 'session_id', 'unknown')
        )

        result = await asyncio.to_thread(
            execute_query_gd_suncere_city_day,
            response_format="structured",
            cities=cities,
            start_date=start_date,
            end_date=end_date,
            context=context,
            data_type=data_type,
            sand_type=sand_type,
            ns_type=ns_type,
            cal_area_type=cal_area_type,
        )

        # 应用数据外部化检查
        result = _apply_externalization_if_needed(result, context, "query_gd_suncere_city_day")

        return result


class QueryGDSuncereDistrictDayTool(LLMTool):
    """
    广东省区县日数据查询工具

    用于查询广东省区县级别的日空气质量数据。
    """

    def __init__(self):
        function_schema = {
            "name": "query_gd_suncere_district_day",
            "description": (
                "查询广东省区县级日空气质量数据，使用DATDistrictDay接口并传9位区县编码。"
                "支持区县名称到编码映射，也支持按城市名称展开为该城市下辖全部区县。"
                "适合区县排名、区县日均对比、城市内各区县过程分析。"
                "示例：districts=['清城区','清新区'] 或 cities=['清远']。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "districts": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "区县名称或9位区县编码列表，如 ['清城区', '清新区'] 或 ['441800005']"
                    },
                    "cities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "城市名称或6位城市编码列表；提供后自动展开为该城市下辖所有区县，如 ['清远']；查询全省传 ['广东']"
                    },
                    "district_codes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "9位区县编码列表，如 ['441800005', '441800006']"
                    },
                    "start_time": {
                        "type": "string",
                        "description": "开始时间，格式 'YYYY-MM-DD HH:MM:SS'"
                    },
                    "end_time": {
                        "type": "string",
                        "description": "结束时间，格式 'YYYY-MM-DD HH:MM:SS'"
                    },
                    "cal_area_type": {
                        "type": "integer",
                        "description": "统计类型：0=国控+省控，1=省控，2=国控；默认0",
                        "enum": [0, 1, 2],
                        "default": 0
                    },
                    "data_type": {
                        "type": "integer",
                        "description": "数据类型：0原始实况，1审核实况，2原始标况，3审核标况；默认1审核实况",
                        "enum": [0, 1, 2, 3],
                        "default": 1
                    },
                    "ns_type": {
                        "type": "integer",
                        "description": "标准类型：2=新国标，1=旧国标；默认2",
                        "enum": [1, 2],
                        "default": 2
                    },
                    "sand_type": {
                        "type": "integer",
                        "description": "接口扣沙类型：0不扣沙，1扣沙；默认1",
                        "enum": [0, 1],
                        "default": 1
                    },
                },
                "required": ["start_time", "end_time"]
            }
        }

        super().__init__(
            name="query_gd_suncere_district_day",
            description="Query Guangdong district daily air quality data - Suncere API",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True
        )

    async def execute(
        self,
        context: ExecutionContext,
        start_time: str,
        end_time: str,
        districts: Optional[List[str]] = None,
        cities: Optional[List[str]] = None,
        district_codes: Optional[List[str]] = None,
        data_type: int = 1,
        cal_area_type: int = 0,
        ns_type: int = 2,
        sand_type: int = 1,
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行区县日数据查询（内部自动完整分页）。
        """
        from app.tools.query.query_gd_suncere import execute_query_gd_suncere_district_day

        if not districts and not cities and not district_codes:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "summary": "必须提供districts、district_codes或cities参数。为避免数据量过大，不支持默认全省区县查询。",
                "metadata": {
                    "error": "Missing districts, district_codes or cities parameter",
                    "suggestion": "请提供区县名称、区县编码，或指定城市以展开下辖区县"
                }
            }

        logger.info(
            "query_gd_suncere_district_day_tool_start",
            districts=districts,
            cities=cities,
            district_codes=district_codes,
            start_time=start_time,
            end_time=end_time,
            data_type=data_type,
            cal_area_type=cal_area_type,
            ns_type=ns_type,
            sand_type=sand_type,
            session_id=getattr(context, 'session_id', 'unknown')
        )

        result = await asyncio.to_thread(
            execute_query_gd_suncere_district_day,
            response_format="structured",
            start_time=start_time,
            end_time=end_time,
            context=context,
            districts=districts,
            cities=cities,
            district_codes=district_codes,
            data_type=data_type,
            sand_type=sand_type,
            ns_type=ns_type,
            cal_area_type=cal_area_type,
        )

        return _apply_externalization_if_needed(result, context, "query_gd_suncere_district_day")




class QueryGDSuncereDistrictReportTool(LLMTool):
    """
    广东省区县统计报表查询工具。

    支持区县月度、年度、任意时段统计报表。
    """

    def __init__(self):
        function_schema = {
            "name": "query_gd_suncere_district_report",
            "description": (
                "查询广东省区县统计报表数据，支持月度(time_type=4)、年度(time_type=7)、"
                "任意时段(time_type=8，默认)。支持区县名称/编码，也支持按城市展开下辖区县。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "districts": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "区县名称或9位区县编码列表，如 ['清城区', '清新区'] 或 ['441800005']"
                    },
                    "cities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "城市名称或6位城市编码列表；提供后自动展开为该城市下辖所有区县，如 ['清远']；查询全省传 ['广东']"
                    },
                    "district_codes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "9位区县编码列表，如 ['441800005', '441800006']"
                    },
                    "start_time": {
                        "type": "string",
                        "description": "开始时间，格式 'YYYY-MM-DD HH:MM:SS'"
                    },
                    "end_time": {
                        "type": "string",
                        "description": "结束时间，格式 'YYYY-MM-DD HH:MM:SS'"
                    },
                    "time_type": {
                        "type": "integer",
                        "description": "报表类型：4=月度，7=年度，8=任意时段；默认8",
                        "enum": [4, 7, 8],
                        "default": 8
                    },
                    "cal_area_type": {
                        "type": "integer",
                        "description": "统计类型：0=国控+省控，1=省控，2=国控；默认0",
                        "enum": [0, 1, 2],
                        "default": 0
                    },
                    "data_source": {
                        "type": "integer",
                        "description": "数据源：0原始实况，1审核实况；默认1审核实况",
                        "enum": [0, 1],
                        "default": 1
                    },
                    "ns_type": {
                        "type": "integer",
                        "description": "标准类型：2=新国标，1=旧国标；默认2",
                        "enum": [1, 2],
                        "default": 2
                    },
                    "sand_type": {
                        "type": "integer",
                        "description": "扣沙类型：0不扣沙，1扣沙；默认1",
                        "enum": [0, 1],
                        "default": 1
                    },
                },
                "required": ["start_time", "end_time"]
            }
        }

        super().__init__(
            name="query_gd_suncere_district_report",
            description="Query Guangdong district statistical report data - Suncere API",
            summary="广东区县统计报表（月度/年度/任意时段）。",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True
        )

    async def execute(
        self,
        context: ExecutionContext,
        start_time: str,
        end_time: str,
        districts: Optional[List[str]] = None,
        cities: Optional[List[str]] = None,
        district_codes: Optional[List[str]] = None,
        time_type: int = 8,
        cal_area_type: int = 0,
        data_source: int = 1,
        ns_type: int = 2,
        sand_type: int = 1,
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行区县统计报表查询。
        """
        from app.tools.query.query_gd_suncere import execute_query_gd_suncere_district_report

        if not districts and not cities and not district_codes:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "summary": "必须提供districts、district_codes或cities参数。为避免数据量过大，不支持默认全省区县查询。",
                "metadata": {
                    "error": "Missing districts, district_codes or cities parameter",
                    "suggestion": "请提供区县名称、区县编码，或指定城市以展开下辖区县"
                }
            }

        result = await asyncio.to_thread(
            execute_query_gd_suncere_district_report,
            start_time=start_time,
            end_time=end_time,
            context=context,
            districts=districts,
            cities=cities,
            district_codes=district_codes,
            time_type=time_type,
            area_type=1,
            cal_area_type=cal_area_type,
            data_source=data_source,
            ns_type=ns_type,
            sand_type=sand_type,
        )

        return _apply_externalization_if_needed(result, context, "query_gd_suncere_district_report")


class QueryGDSuncereDistrictHourTool(LLMTool):
    """广东省区县小时数据查询工具。"""

    def __init__(self):
        function_schema = {
            "name": "query_gd_suncere_district_hour",
            "description": (
                "查询广东省区县小时空气质量数据，使用DATDistrictHour分页接口并传9位区县编码。"
                "支持区县名称/编码或按城市展开下辖区县；平台会为缺失小时补齐占位行，"
                "占位值(-99/—)按缺测保留为null，不折算为0。"
                "适合区县小时过程与对比分析，不替代区县日报表或城市发布口径。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "districts": {
                        "type": "array", "items": {"type": "string"},
                        "description": "区县名称或9位区县编码列表，如 ['白云区'] 或 ['440100001']"
                    },
                    "cities": {
                        "type": "array", "items": {"type": "string"},
                        "description": "城市名称或6位城市编码列表，自动展开为该市下辖区县，如 ['广州']；全省传 ['广东']"
                    },
                    "district_codes": {
                        "type": "array", "items": {"type": "string"},
                        "description": "9位区县编码列表"
                    },
                    "start_time": {"type": "string", "description": "开始时间，格式 'YYYY-MM-DD HH:MM:SS'，须为整点"},
                    "end_time": {"type": "string", "description": "结束时间，格式 'YYYY-MM-DD HH:MM:SS'，须为整点"},
                    "data_type": {
                        "type": "integer", "enum": [0, 1, 2, 3],
                        "description": "数据类型：0原始实况，1审核实况，2原始标况，3审核标况；不传时按结束日期自动选择（structured跨近3天边界需显式指定）"
                    },
                    "ns_type": {
                        "type": "integer", "enum": [1, 2], "default": 2,
                        "description": "标准类型：2=新国标，1=旧国标；默认2"
                    },
                    "cal_area_type": {
                        "type": "integer", "enum": [0, 1, 2], "default": 0,
                        "description": "统计类型：0=国控+省控，1=省控，2=国控；默认0"
                    },
                },
                "required": ["start_time", "end_time"]
            }
        }
        super().__init__(
            name="query_gd_suncere_district_hour",
            description="Query Guangdong district hourly air quality data - Suncere API",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True
        )

    async def execute(
        self,
        context: ExecutionContext,
        start_time: str,
        end_time: str,
        districts: Optional[List[str]] = None,
        cities: Optional[List[str]] = None,
        district_codes: Optional[List[str]] = None,
        data_type: Optional[int] = None,
        ns_type: int = 2,
        cal_area_type: int = 0,
        **kwargs
    ) -> Dict[str, Any]:
        from app.tools.query.query_gd_suncere import execute_query_gd_suncere_district_hour
        if not districts and not cities and not district_codes:
            return {
                "status": "failed", "success": False, "data": None,
                "summary": "必须提供districts、district_codes或cities参数，避免默认全省区县查询。",
                "metadata": {"error": "Missing districts, district_codes or cities parameter"},
            }
        result = await asyncio.to_thread(
            execute_query_gd_suncere_district_hour,
            start_time=start_time,
            end_time=end_time,
            context=context,
            districts=districts,
            cities=cities,
            district_codes=district_codes,
            data_type=data_type,
            ns_type=ns_type,
            cal_area_type=cal_area_type,
            response_format="structured",
        )
        return _apply_externalization_if_needed(result, context, "query_gd_suncere_district_hour")


class QueryGDSuncereCityPublishTool(LLMTool):
    """广东省城市官方发布数据查询工具。"""

    def __init__(self):
        function_schema = {
            "name": "query_gd_suncere_city_publish",
            "description": (
                "查询广东城市官方发布数据（DATCityPublish：小时/日/月/年），是平台发布口径，"
                "不是审核/原始监测观测，不接收data_type或ns_type。日/小时包含发布浓度、AQI、"
                "等级、首要污染物及发布排名原值；月/年包含综合指数(AQCI)、达标天数与排名。"
                "工具内部自动翻页取全量并核验覆盖，不向模型暴露分页参数。默认全省21市；月/年接口无城市过滤参数，取回后按城市本地筛选。"
                "当前部署实测月/年发布接口返回空（原因未确认），优先使用小时/日接口；"
                "遇到空列表按empty说明原因未确认，不要反复重试或用本地报表替代发布口径。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "granularity": {
                        "type": "string", "enum": ["hour", "day", "month", "year"],
                        "description": "发布粒度：hour小时、day日（当前部署可用）；month月、year年（当前部署实测返回空，原因未确认，勿反复尝试）"
                    },
                    "start_time": {
                        "type": "string",
                        "description": "开始时间：hour用'YYYY-MM-DD HH:MM:SS'整点；day用'YYYY-MM-DD'；month用'YYYY-MM'；year用'YYYY'"
                    },
                    "end_time": {
                        "type": "string",
                        "description": "可选结束时间，格式同start_time；省略时等于start_time；year仅支持同一年"
                    },
                    "cities": {
                        "type": "array", "items": {"type": "string"},
                        "description": "城市名称或6位编码列表，如 ['广州','深圳']；省略或传['广东']时为全省21市"
                    },
                },
                "required": ["granularity", "start_time"]
            }
        }
        super().__init__(
            name="query_gd_suncere_city_publish",
            description="Query Guangdong official city publish data (hour/day/month/year)",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True
        )

    async def execute(
        self,
        context: ExecutionContext,
        granularity: str,
        start_time: str,
        end_time: Optional[str] = None,
        cities: Optional[List[str]] = None,
        **kwargs
    ) -> Dict[str, Any]:
        from app.tools.query.query_gd_suncere import execute_query_gd_suncere_city_publish
        result = await asyncio.to_thread(
            execute_query_gd_suncere_city_publish,
            start_time=start_time,
            context=context,
            granularity=granularity,
            end_time=end_time,
            cities=cities,
        )
        return _apply_externalization_if_needed(result, context, "query_gd_suncere_city_publish")


class QueryGDSuncereCityRankTool(LLMTool):
    """广东省官方城市排名查询工具。"""

    def __init__(self):
        function_schema = {
            "name": "query_gd_suncere_city_rank",
            "description": (
                "查询平台官方城市排名（CityRank接口，由数据中心发布数据提供排名）："
                "hourly/daily 用AQI排名接口返回短期浓度、AQI与AQIR等名次；"
                "monthly/quarterly/yearly 用AQCI排名接口返回综合指数、达标天数与AQCIR等名次；"
                "any_range 返回区间AQCI排名。默认区域440000广东21市，可选000001全国（实测338城）、"
                "000002全国168重点城市（实测168城）。缺独立名单时仅引用平台名次，不宣称完整覆盖；确认缺员或目标指标无效时隐藏排名，不按顺序推算；"
                "本地报表口径排名分析仍用analyze_city_pollutant_rankings，两者不要混写。"
                "当前部署实测monthly/quarterly/yearly排名接口返回空（原因未确认），优先使用hourly/daily/any_range，勿反复尝试。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "granularity": {
                        "type": "string",
                        "enum": ["hourly", "daily", "monthly", "quarterly", "yearly", "any_range"],
                        "description": "排名粒度：hourly、daily、any_range（当前部署可用）；monthly、quarterly、yearly（当前部署实测返回空，原因未确认，勿反复尝试）"
                    },
                    "time_point": {
                        "type": "string",
                        "description": "时点：hourly用'YYYY-MM-DD HH:00'；daily用'YYYY-MM-DD'；monthly用'YYYY-MM'；quarterly用'YYYY-Q4'或'YYYY-MM'；yearly用'YYYY'；any_range不用此参数"
                    },
                    "start_time": {"type": "string", "description": "any_range开始日期'YYYY-MM-DD'"},
                    "end_time": {"type": "string", "description": "any_range结束日期'YYYY-MM-DD'"},
                    "area_code": {
                        "type": "string", "default": "440000",
                        "description": "区域代码：440000广东21市（默认）、000001全国（实测338城）、000002全国168重点城市；也支持别名广东/全国/168城市"
                    },
                    "column_key": {
                        "type": "string",
                        "description": "排序字段，默认短期AQIR、长期AQCIR；可传SO2R/NO2R/PM10R/COR/O3R/PM25R/AQIR/AQCIR或对应浓度字段(AQI/AQCI/SO2/NO2/PM10/CO/O3/PM25)"
                    },
                    "order": {
                        "type": "string", "enum": ["ascend", "descend"], "default": "ascend",
                        "description": "排序方向：ascend升序（排名1在前），descend降序"
                    }
                },
                "required": ["granularity"]
            }
        }
        super().__init__(
            name="query_gd_suncere_city_rank",
            description="Query official Guangdong/national city air quality rankings - CityRank API",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True
        )

    async def execute(
        self,
        context: ExecutionContext,
        granularity: str,
        time_point: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        area_code: str = "440000",
        column_key: Optional[str] = None,
        order: str = "ascend",
        **kwargs
    ) -> Dict[str, Any]:
        from app.tools.query.query_gd_suncere import execute_query_gd_suncere_city_rank
        result = await asyncio.to_thread(
            execute_query_gd_suncere_city_rank,
            context=context,
            granularity=granularity,
            time_point=time_point,
            start_time=start_time,
            end_time=end_time,
            area_code=area_code,
            column_key=column_key,
            order=order,
        )
        return _apply_externalization_if_needed(result, context, "query_gd_suncere_city_rank")


class QueryGDSuncereDataCenterPublishTool(LLMTool):
    """广东省数据中心城市发布数据查询工具。"""

    def __init__(self):
        function_schema = {
            "name": "query_gd_suncere_data_center_publish",
            "description": (
                "查询数据中心城市发布数据（DataCenter接口），支持小时/日/月/季度/年/任意时段。"
                "返回城市发布浓度、AQI或AQCI、等级、首要污染物与发布名次；"
                "区域440000广东21市（默认）、000001全国（实测338城）或000002全国168重点城市（实测168城）。"
                "该接口是平台数据中心发布口径，不是审核/原始观测；若平台status=false则按失败返回，"
                "覆盖不足时仅说明已返回范围，不能当作全省统计。若成功但data为空则如实说明无发布数据、不推断原因。"
                "当前部署实测monthly/quarterly/yearly接口返回空（原因未确认），优先使用hourly/daily/any_range，勿反复尝试。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "granularity": {
                        "type": "string",
                        "enum": ["hourly", "daily", "monthly", "quarterly", "yearly", "any_range"],
                        "description": "粒度：hourly、daily、any_range（当前部署可用）；monthly、quarterly、yearly（当前部署实测返回空，原因未确认，勿反复尝试）"
                    },
                    "time_point": {
                        "type": "string",
                        "description": "时点：hourly用整点'YYYY-MM-DD HH:00'；daily用'YYYY-MM-DD'；monthly用'YYYY-MM'；quarterly用'YYYY-Q4'或'YYYY-MM'；yearly用'YYYY'；any_range不用此参数"
                    },
                    "start_time": {"type": "string", "description": "any_range开始日期'YYYY-MM-DD'"},
                    "end_time": {"type": "string", "description": "any_range结束日期'YYYY-MM-DD'"},
                    "area_code": {
                        "type": "string", "default": "440000",
                        "description": "区域代码：440000广东21市（默认）、000001全国（实测338城）、000002全国168重点城市；也支持别名广东/全国/168城市"
                    }
                },
                "required": ["granularity"]
            }
        }
        super().__init__(
            name="query_gd_suncere_data_center_publish",
            description="Query city publish air quality data from platform DataCenter",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True
        )

    async def execute(
        self,
        context: ExecutionContext,
        granularity: str,
        time_point: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        area_code: str = "440000",
        **kwargs
    ) -> Dict[str, Any]:
        from app.tools.query.query_gd_suncere import execute_query_gd_suncere_data_center_publish
        result = await asyncio.to_thread(
            execute_query_gd_suncere_data_center_publish,
            context=context,
            granularity=granularity,
            time_point=time_point,
            start_time=start_time,
            end_time=end_time,
            area_code=area_code,
        )
        return _apply_externalization_if_needed(result, context, "query_gd_suncere_data_center_publish")

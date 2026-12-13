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
                "城市名自动映射编码；ns_type=2新国标、1旧国标；根据结束时间自动判断数据源；include_weather默认true。"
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
                    "ns_type": {
                        "type": "integer",
                        "description": "标准类型：2=新国标，1=旧国标；默认2",
                        "enum": [1, 2],
                        "default": 2
                    },
                    "skip_count": {
                        "type": "integer",
                        "description": "分页跳过数，默认0",
                        "default": 0
                    },
                    "max_result_count": {
                        "type": "integer",
                        "description": "最大返回条数，默认1000",
                        "default": 1000
                    }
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
        skip_count: int = 0,
        max_result_count: int = 1000,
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
            skip_count: 分页跳过数
            max_result_count: 最大返回条数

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
            skip_count=skip_count,
            max_result_count=max_result_count,
            session_id=getattr(context, 'session_id', 'unknown')
        )

        result = await asyncio.to_thread(
            execute_query_gd_suncere_station_hour,
            cities=cities,
            start_time=start_time,
            end_time=end_time,
            context=context,
            include_weather=include_weather,
            ns_type=ns_type,
            skip_count=skip_count,
            max_result_count=max_result_count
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
                    "skip_count": {
                        "type": "integer",
                        "description": "分页跳过数，默认0",
                        "default": 0
                    },
                    "max_result_count": {
                        "type": "integer",
                        "description": "最大返回条数，默认1000",
                        "default": 1000
                    }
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
            skip_count=kwargs.get("skip_count", 0),
            max_result_count=kwargs.get("max_result_count", 1000),
            session_id=getattr(context, 'session_id', 'unknown')
        )

        result = await asyncio.to_thread(
            execute_query_gd_suncere_station_hour_real,
            start_time=start_time,
            end_time=end_time,
            context=context,
            cities=cities,
            stations=stations,
            station_type=effective_station_type,
            include_weather=include_weather,
            data_type=kwargs.get("data_type"),
            ns_type=kwargs.get("ns_type", 2),
            skip_count=kwargs.get("skip_count", 0),
            max_result_count=kwargs.get("max_result_count", 1000)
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
                        "description": "数据类型：0原始实况，1审核实况，2原始标况，3审核标况；不传时自动选择近三天原始三天外审核",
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
                    "skip_count": {
                        "type": "integer",
                        "description": "分页跳过数，默认0",
                        "default": 0
                    },
                    "max_result_count": {
                        "type": "integer",
                        "description": "最大返回条数，默认1000",
                        "default": 1000
                    }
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
            skip_count=kwargs.get("skip_count", 0),
            max_result_count=kwargs.get("max_result_count", 1000),
            session_id=getattr(context, 'session_id', 'unknown')
        )

        result = await asyncio.to_thread(
            execute_query_gd_suncere_station_day,
            start_date=start_date,
            end_date=end_date,
            context=context,
            cities=cities,
            stations=stations,
            station_type=effective_station_type,
            data_type=kwargs.get("data_type"),
            sand_type=kwargs.get("sand_type", 1),
            ns_type=kwargs.get("ns_type", 2),
            skip_count=kwargs.get("skip_count", 0),
            max_result_count=kwargs.get("max_result_count", 1000)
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
                "城市名自动映射编码；根据结束时间自动判断数据源。"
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
                "cal_area_type默认0总站；data_type默认None自动选择近三天原始三天外审核；sand_type透传接口扣沙参数。"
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
                        "description": "数据类型：0原始实况，1审核实况，2原始标况，3审核标况；不传时自动选择近三天原始三天外审核",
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
                    "skip_count": {
                        "type": "integer",
                        "description": "分页跳过数，默认0",
                        "default": 0
                    },
                    "max_result_count": {
                        "type": "integer",
                        "description": "最大返回条数，默认1000",
                        "default": 1000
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
        skip_count = kwargs.get("skip_count", 0)
        max_result_count = kwargs.get("max_result_count", 1000)

        logger.info(
            "query_gd_suncere_city_day_tool_start",
            cities=cities,
            start_date=start_date,
            end_date=end_date,
            data_type=data_type,
            sand_type=sand_type,
            ns_type=ns_type,
            cal_area_type=cal_area_type,
            skip_count=skip_count,
            max_result_count=max_result_count,
            session_id=getattr(context, 'session_id', 'unknown')
        )

        result = await asyncio.to_thread(
            execute_query_gd_suncere_city_day,
            cities=cities,
            start_date=start_date,
            end_date=end_date,
            context=context,
            data_type=data_type,
            sand_type=sand_type,
            ns_type=ns_type,
            cal_area_type=cal_area_type,
            skip_count=skip_count,
            max_result_count=max_result_count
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
                    "skip_count": {
                        "type": "integer",
                        "description": "分页跳过数，默认0",
                        "default": 0
                    },
                    "max_result_count": {
                        "type": "integer",
                        "description": "最大返回条数，默认20",
                        "default": 20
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
        skip_count: int = 0,
        max_result_count: int = 20,
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行区县日数据查询。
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
            skip_count=skip_count,
            max_result_count=max_result_count,
            session_id=getattr(context, 'session_id', 'unknown')
        )

        result = await asyncio.to_thread(
            execute_query_gd_suncere_district_day,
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
            skip_count=skip_count,
            max_result_count=max_result_count
        )

        return _apply_externalization_if_needed(result, context, "query_gd_suncere_district_day")


class QueryGDSuncereReportTool(LLMTool):
    """
    广东省综合统计报表查询工具

    兼容保留工具。城市正式统计报表应优先使用 query_city_standard_report。
    用于查询广东省综合统计报表数据（周报、月报、季报、年报、任意时间）
    """

    def __init__(self):
        function_schema = {
            "name": "query_gd_suncere_report",
            "description": """
【兼容保留】查询广东省综合统计报表数据。

城市正式统计报表、空气质量通报核数、全省/珠三角/粤东西北区域汇总等场景，
请优先使用 query_city_standard_report；同比/环比请使用 query_city_standard_yoy_report。
本工具仅保留给站点/区县通用综合报表或历史兼容调用使用。

查询广东省综合统计报表数据。

【核心功能】
- 查询广东省综合统计报表数据（周报、月报、季报、年报、任意时间）
- 支持多城市并发查询
- 支持站点/区县/城市三种区域类型
- 支持污染物字段过滤
- 自动判断数据源类型

【使用场景】
- 城市空气质量周报、月报、季报、年报查询
- 任意时间段综合统计分析
- 多城市综合指数对比
- 污染物浓度统计汇总

【输入参数】
- cities: 城市名称列表（如 ["广州", "深圳", "佛山"]）
- start_time: 开始时间，格式 "YYYY-MM-DD HH:MM:SS"
- end_time: 结束时间，格式 "YYYY-MM-DD HH:MM:SS"
- time_type: 报表类型（可选，默认8）
  * 3=周报, 4=月报, 5=季报, 7=年报, 8=任意时间
- area_type: 区域类型（可选，默认2）
  * 0=站点, 1=区县, 2=城市
- pollutant_codes: 污染物代码列表（可选），如 ["PM2.5", "SO2"]

【重要】
- 工具会自动将城市名称转换为编码
- 工具会自动根据结束时间判断数据源类型
- 返回 UDF v2.0 标准格式数据
- 综合报表包含综合指数、污染物浓度、达标天数等统计指标

示例：
cities=["广州", "深圳", "佛山"]
start_time="2026-02-01 00:00:00"
end_time="2026-02-28 23:59:59"
time_type=8  # 任意时间报表

【返回数据】
- file_path: 数据引用ID（UDF v2.0格式）
- 包含多城市的综合统计数据
- 包含综合指数、各污染物浓度、达标天数等指标
            """.strip(),
            "parameters": {
                "type": "object",
                "properties": {
                    "cities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "城市名称列表，如 ['广州', '深圳', '佛山']"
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
                        "description": "报表类型：3=周报, 4=月报, 5=季报, 7=年报, 8=任意时间（默认8）",
                        "enum": [3, 4, 5, 7, 8]
                    },
                    "area_type": {
                        "type": "integer",
                        "description": "区域类型：0=站点, 1=区县, 2=城市（默认2）",
                        "enum": [0, 1, 2]
                    },
                    "pollutant_codes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "污染物代码列表（可选），如 ['PM2.5', 'SO2', 'NO2']"
                    }
                },
                "required": ["cities", "start_time", "end_time"]
            }
        }

        super().__init__(
            name="query_gd_suncere_report",
            description=(
                "Deprecated compatibility tool for Guangdong comprehensive statistical "
                "reports. Prefer query_city_standard_report for city official reports."
            ),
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
        time_type: int = 8,
        area_type: int = 2,
        pollutant_codes: Optional[List[str]] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行综合统计报表查询

        Args:
            context: 执行上下文
            cities: 城市名称列表
            start_time: 开始时间
            end_time: 结束时间
            time_type: 报表类型
            area_type: 区域类型
            pollutant_codes: 污染物代码列表

        Returns:
            UDF v2.0格式的查询结果
        """
        from app.tools.query.query_gd_suncere import execute_query_gd_suncere_report

        logger.info(
            "query_gd_suncere_report_tool_start",
            cities=cities,
            start_time=start_time,
            end_time=end_time,
            time_type=time_type,
            area_type=area_type,
            pollutant_codes=pollutant_codes,
            session_id=getattr(context, 'session_id', 'unknown')
        )

        result = await asyncio.to_thread(
            execute_query_gd_suncere_report,
            cities=cities,
            start_time=start_time,
            end_time=end_time,
            time_type=time_type,
            area_type=area_type,
            pollutant_codes=pollutant_codes,
            context=context
        )

        # 应用数据外部化检查
        result = _apply_externalization_if_needed(result, context, "query_gd_suncere_report")

        return result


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
                    "area_type": {
                        "type": "integer",
                        "description": "区域类型：1=区县；默认1",
                        "enum": [1],
                        "default": 1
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
                    "skip_count": {
                        "type": "integer",
                        "description": "分页跳过数，默认0",
                        "default": 0
                    },
                    "max_result_count": {
                        "type": "integer",
                        "description": "最大返回条数，默认20",
                        "default": 20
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
        area_type: int = 1,
        cal_area_type: int = 0,
        data_source: int = 1,
        ns_type: int = 2,
        sand_type: int = 1,
        skip_count: int = 0,
        max_result_count: int = 20,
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
            area_type=area_type,
            cal_area_type=cal_area_type,
            data_source=data_source,
            ns_type=ns_type,
            sand_type=sand_type,
            skip_count=skip_count,
            max_result_count=max_result_count
        )

        return _apply_externalization_if_needed(result, context, "query_gd_suncere_district_report")


class QueryGDSuncereReportCompareTool(LLMTool):
    """
    广东省对比分析报表查询工具

    兼容保留工具。城市正式同比/环比报表应优先使用 query_city_standard_yoy_report。
    用于查询广东省对比分析报表数据（月报、任意时间对比）
    """

    def __init__(self):
        function_schema = {
            "name": "query_gd_suncere_report_compare",
            "description": """
【兼容保留】查询广东省对比分析报表数据。

城市正式同比/环比、空气质量通报核数、全省/珠三角/粤东西北区域对比等场景，
请优先使用 query_city_standard_yoy_report。本工具仅保留给站点/区县通用对比报表
或历史兼容调用使用。

查询广东省对比分析报表数据。

【核心功能】
- 查询广东省对比分析报表数据（月报、任意时间对比）
- 支持多城市并发查询
- 支持站点/区县/城市三种区域类型
- 支持污染物字段过滤
- 返回当前时间段与对比时间段的数据对比

【使用场景】
- 同期对比分析（今年vs去年）
- 环比对比分析（本月vs上月）
- 季节性对比分析
- 污染物变化趋势分析

【输入参数】
- cities: 城市名称列表（如 ["广州", "深圳", "佛山"]）
- time_point: 当前时间范围，格式 ["YYYY-MM-DD HH:MM:SS", "YYYY-MM-DD HH:MM:SS"]
- contrast_time: 对比时间范围，格式 ["YYYY-MM-DD HH:MM:SS", "YYYY-MM-DD HH:MM:SS"]
- time_type: 报表类型（可选，默认8）
  * 4=月报, 8=任意时间
- area_type: 区域类型（可选，默认2）
  * 0=站点, 1=区县, 2=城市
- pollutant_codes: 污染物代码列表（可选）

【重要】
- 工具会自动将城市名称转换为编码
- 工具会自动根据时间判断数据源类型
- 返回数据包含当前值、对比值、增幅等对比指标
- 返回 UDF v2.0 标准格式数据

示例：
cities=["广州", "深圳", "佛山"]
time_point=["2026-02-01 00:00:00", "2026-02-28 23:59:59"]
contrast_time=["2025-02-01 00:00:00", "2025-02-28 23:59:59"]

【返回数据】
- file_path: 数据引用ID（UDF v2.0格式）
- 包含当前时间段和对比时间段的数据
- 包含对比值、增幅、排名变化等对比指标
            """.strip(),
            "parameters": {
                "type": "object",
                "properties": {
                    "cities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "城市名称列表，如 ['广州', '深圳', '佛山']"
                    },
                    "time_point": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "当前时间范围，格式 ['YYYY-MM-DD HH:MM:SS', 'YYYY-MM-DD HH:MM:SS']"
                    },
                    "contrast_time": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "对比时间范围，格式 ['YYYY-MM-DD HH:MM:SS', 'YYYY-MM-DD HH:MM:SS']"
                    },
                    "time_type": {
                        "type": "integer",
                        "description": "报表类型：4=月报, 8=任意时间（默认8）",
                        "enum": [4, 8]
                    },
                    "area_type": {
                        "type": "integer",
                        "description": "区域类型：0=站点, 1=区县, 2=城市（默认2）",
                        "enum": [0, 1, 2]
                    },
                    "pollutant_codes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "污染物代码列表（可选），如 ['PM2.5', 'SO2', 'NO2']"
                    }
                },
                "required": ["cities", "time_point", "contrast_time"]
            }
        }

        super().__init__(
            name="query_gd_suncere_report_compare",
            description=(
                "Deprecated compatibility tool for Guangdong comparative report data. "
                "Prefer query_city_standard_yoy_report for city official comparisons."
            ),
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True
        )

    async def execute(
        self,
        context: ExecutionContext,
        cities: List[str],
        time_point: List[str],
        contrast_time: List[str],
        time_type: int = 8,
        area_type: int = 2,
        pollutant_codes: Optional[List[str]] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行对比分析报表查询

        Args:
            context: 执行上下文
            cities: 城市名称列表
            time_point: 当前时间范围
            contrast_time: 对比时间范围
            time_type: 报表类型
            area_type: 区域类型
            pollutant_codes: 污染物代码列表

        Returns:
            UDF v2.0格式的查询结果
        """
        from app.tools.query.query_gd_suncere import execute_query_gd_suncere_report_compare

        logger.info(
            "query_gd_suncere_report_compare_tool_start",
            cities=cities,
            time_point=time_point,
            contrast_time=contrast_time,
            time_type=time_type,
            area_type=area_type,
            pollutant_codes=pollutant_codes,
            session_id=getattr(context, 'session_id', 'unknown')
        )

        result = await asyncio.to_thread(
            execute_query_gd_suncere_report_compare,
            cities=cities,
            time_point=time_point,
            contrast_time=contrast_time,
            time_type=time_type,
            area_type=area_type,
            pollutant_codes=pollutant_codes,
            context=context
        )

        # 应用数据外部化检查
        result = _apply_externalization_if_needed(result, context, "query_gd_suncere_report_compare")

        return result


class QueryStandardComparisonTool(LLMTool):
    """
    新旧标准对比查询工具

    用于查询任意时间段内新旧空气质量标准的统计指标对比
    """

    def __init__(self):
        function_schema = {
            "name": "query_standard_comparison",
            "description": (
                "【第一优先级】查询同一时间段的新旧空气质量标准统计对比。"
                "返回新旧标准综合指数、超标天数、达标率和统计浓度差异；不要手算。"
                "result可直接用于报告；完整 cities/province/result 视图保存在 report_file_path。"
                "本工具不保存日报明细；如需日数据，请调用城市日数据查询工具。"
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
                    "sand_type": {
                        "type": "integer",
                        "description": "接口扣沙类型：0不扣沙，1扣沙；默认1（扣沙）",
                        "enum": [0, 1],
                        "default": 1
                    }
                },
                "required": ["cities", "start_date", "end_date"]
            }
        }

        super().__init__(
            name="query_standard_comparison",
            description="Query air quality standard comparison",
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
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行新旧标准对比查询

        Args:
            context: 执行上下文
            cities: 城市名称列表
            start_date: 开始日期
            end_date: 结束日期
            **kwargs: 工具参数
                - sand_type: 接口扣沙类型（0不扣沙，1扣沙）

        Returns:
            新旧标准对比结果
        """
        from app.tools.query.query_gd_suncere.tool import execute_query_standard_comparison

        # 提取可选参数
        sand_type = kwargs.get("sand_type", 1)  # 默认1（扣沙）

        logger.info(
            "query_standard_comparison_tool_start",
            cities=cities,
            start_date=start_date,
            end_date=end_date,
            sand_type=sand_type,
            session_id=getattr(context, 'session_id', 'unknown')
        )

        # 调用核心实现函数
        result = await execute_query_standard_comparison(
            cities=cities,
            start_date=start_date,
            end_date=end_date,
            context=context,
            sand_type=sand_type
        )

        # 应用数据外部化检查
        result = _apply_externalization_if_needed(result, context, "query_standard_comparison")

        return result


class QueryGDSuncereCityDayOldStandardTool(LLMTool):
    """
    广东省城市日数据查询工具（旧标准：十三五/十四五）

    查询广东省城市日空气质量数据，支持十三五和十四五两种标准。
    """

    def __init__(self):
        function_schema = {
            "name": "query_gd_suncere_city_day_old_standard",
            "description": """
查询广东省城市日空气质量数据（旧标准：十三五/十四五）。

【核心功能】
- 查询广东省城市的日级别空气质量统计数据
- 支持十三五（planType=135）和十四五（planType=0）两种标准
- 返回综合统计报表数据

【规划类型】
- planType=0: 十四五标准（默认）
- planType=135: 十三五标准

【数据源】
- data_source=1: 审核实况（默认）
- data_source=0: 原始实况

【使用场景】
- 历史数据对比分析（十三五 vs 十四五）
- 旧标准数据查询
- 统计报表生成

【输入参数】
- cities: 城市名称列表（如 ["广州", "深圳", "佛山"]）
- start_date: 开始日期，格式 "YYYY-MM-DD"
- end_date: 结束日期，格式 "YYYY-MM-DD"
- plan_type: 规划类型（0=十四五默认, 135=十三五）
- data_source: 数据源（1=审核实况默认, 0=原始实况）

【重要】
- 返回综合统计数据，非原始日数据
- 返回 UDF v2.0 标准格式数据
- 可直接传递给可视化工具
            """.strip(),
            "parameters": {
                "type": "object",
                "properties": {
                    "cities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "城市名称列表，如 ['广州', '深圳', '佛山']"
                    },
                    "start_date": {
                        "type": "string",
                        "description": "开始日期，格式 'YYYY-MM-DD'"
                    },
                    "end_date": {
                        "type": "string",
                        "description": "结束日期，格式 'YYYY-MM-DD'"
                    },
                    "plan_type": {
                        "type": "integer",
                        "description": "规划类型：0=十四五（默认），135=十三五",
                        "enum": [0, 135]
                    },
                    "data_source": {
                        "type": "integer",
                        "description": "数据源：1=审核实况（默认），0=原始实况",
                        "enum": [0, 1]
                    }
                },
                "required": ["cities", "start_date", "end_date"]
            }
        }

        super().__init__(
            name="query_gd_suncere_city_day_old_standard",
            description="Query Guangdong city daily air quality data (Old Standard: 13th/14th Five-Year Plan)",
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
        plan_type: int = 0,
        data_source: int = 1,
        **kwargs
    ) -> Dict[str, Any]:
        """执行查询"""
        from app.tools.query.query_gd_suncere.tool_city_day_old_standard import execute_query_city_day_old_standard

        logger.info(
            "query_gd_suncere_city_day_old_standard_tool_start",
            cities=cities,
            start_date=start_date,
            end_date=end_date,
            plan_type=plan_type,
            data_source=data_source,
            session_id=getattr(context, 'session_id', 'unknown')
        )

        result = await execute_query_city_day_old_standard(
            cities=cities,
            start_date=start_date,
            end_date=end_date,
            context=context,
            plan_type=plan_type,
            data_source=data_source
        )

        # 应用数据外部化检查
        result = _apply_externalization_if_needed(result, context, "query_gd_suncere_city_day_old_standard")

        return result


class QueryGDSuncereOldStandardReportTool(LLMTool):
    """
    旧标准统计报表查询工具（HJ 633-2013）

    查询基于旧标准的空气质量统计报表，返回旧标准综合指数、超标天数、首要污染物等统计指标。
    """

    def __init__(self):
        function_schema = {
            "name": "query_old_standard_report",
            "description": (
                "【第一优先级】查询HJ 633-2013旧标准空气质量统计报表。"
                "用于综合指数、超标天数、达标率、六参数统计浓度、首要污染物等统计结果；不要手算。"
                "result返回统计汇总，可直接用于分析和报告；完整 cities/regions/province/result 视图保存在 report_file_path。"
                "本工具不保存日报明细；如需日数据，请调用城市日数据查询工具。"
                "默认旧综合指数算法为所有污染物权重1，可选使用新综合指数算法。"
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
                    "sand_type": {
                        "type": "integer",
                        "description": "接口扣沙类型：0不扣沙，1扣沙；默认1（扣沙）",
                        "enum": [0, 1],
                        "default": 1
                    },
                    "use_new_composite_algorithm": {
                        "type": "boolean",
                        "description": "是否使用新综合指数算法，默认false"
                    }
                },
                "required": ["cities", "start_date", "end_date"]
            }
        }

        super().__init__(
            name="query_old_standard_report",
            description="Query old standard (HJ 633-2013) air quality statistical report - Suncere API",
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
        **kwargs
    ) -> Dict[str, Any]:
        """执行旧标准统计报表查询"""
        from app.tools.query.query_gd_suncere.tool_city_day_old_standard_report import execute_query_old_standard_report

        # 提取可选参数
        sand_type = kwargs.get("sand_type", 1)  # 默认1（扣沙）
        use_new_composite_algorithm = kwargs.get("use_new_composite_algorithm", False)  # 默认false（使用旧算法）

        logger.info(
            "query_old_standard_report_tool_start",
            cities=cities,
            start_date=start_date,
            end_date=end_date,
            sand_type=sand_type,
            use_new_composite_algorithm=use_new_composite_algorithm,
            session_id=getattr(context, 'session_id', 'unknown')
        )

        # 调用核心实现函数（async）
        result = await execute_query_old_standard_report(
            cities=cities,
            start_date=start_date,
            end_date=end_date,
            sand_type=sand_type,
            use_new_composite_algorithm=use_new_composite_algorithm,
            context=context
        )

        # 应用数据外部化检查
        result = _apply_externalization_if_needed(result, context, "query_old_standard_report")

        return result

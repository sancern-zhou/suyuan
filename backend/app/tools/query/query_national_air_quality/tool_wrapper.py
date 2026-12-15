"""
全国省份空气质量数据查询工具注册模块

从参考项目 GDQFWS_SYS 获取全国各省份的六参数均值、AQI达标率和综合指数
"""
import asyncio
from typing import Dict, Any, List, Optional
import structlog

from app.utils.error_sanitizer import sanitize_error_text
from datetime import datetime

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.agent.context.execution_context import ExecutionContext


logger = structlog.get_logger()


class QueryNationalProvinceAirQualityTool(LLMTool):
    """
    全国省份空气质量数据查询工具

    从参考项目 GDQFWS_SYS 获取全国各省份的六参数均值、AQI达标率和综合指数
    """

    def __init__(self):
        function_schema = {
            "name": "query_national_province_air_quality",
            "description": (
                "查询全国省份空气质量统计数据，返回六参数均值、综合指数SumIndex和AQI达标率。"
                "用于省份排名、区域对比和达标率统计；数据来源为全国发布数据，-99表示缺失。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {
                        "type": "string",
                        "description": "开始日期，格式 'YYYY-MM-DD'"
                    },
                    "end_date": {
                        "type": "string",
                        "description": "结束日期，格式 'YYYY-MM-DD'"
                    },
                    "ns_type": {
                        "type": "string",
                        "description": "数据类型，默认NS",
                        "enum": ["NS", "NSDay", "OldNS"],
                        "default": "NS"
                    }
                },
                "required": ["start_date", "end_date"]
            }
        }

        super().__init__(
            name="query_national_province_air_quality",
            description="Query national province air quality statistics - GDQFWS System",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True  # 启用ExecutionContext以支持数据外部化
        )

    async def execute(
        self,
        context: Optional[ExecutionContext] = None,
        start_date: str = None,
        end_date: str = None,
        ns_type: str = "NS",
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行全国省份空气质量数据查询

        Args:
            context: 执行上下文（必需）
            start_date: 开始日期
            end_date: 结束日期
            ns_type: 数据类型

        Returns:
            查询结果字典（data外部化）
        """
        from app.tools.query.query_national_air_quality import get_national_air_quality_tool

        logger.info(
            "query_national_province_air_quality_start",
            start_date=start_date,
            end_date=end_date,
            ns_type=ns_type,
            session_id=getattr(context, 'session_id', 'unknown') if context else 'unknown'
        )

        try:
            # 获取工具实例
            tool = get_national_air_quality_tool()

            # 调用查询方法
            data = await asyncio.to_thread(
                tool.query_province_data,
                start_date=start_date,
                end_date=end_date,
                ns_type=ns_type,
            )

            logger.info(
                "query_national_province_air_quality_success",
                province_count=len(data)
            )

            query_metadata = {
                "tool_name": self.name,
                "source": "GDQFWS",
                "area_type": "province",
                "start_date": start_date,
                "end_date": end_date,
                "ns_type": ns_type,
                "total_count": len(data),
            }
            if not data:
                return {
                    "status": "empty",
                    "success": True,
                    "data": [],
                    "metadata": {**query_metadata, "returned_records": 0},
                    "summary": (
                        f"已查询 {start_date} 至 {end_date} 全国省份空气质量数据，匹配 0 条。"
                    ),
                }

            # 数据外部化存储
            if context and len(data) > 24:
                file_path = context.save_data(
                    data=data,
                    schema="national_province_statistics"
                )

                # 返回样本数据（前24条）
                sample_data = data[:24]

                return {
                    "status": "success",
                    "success": True,
                    "data": sample_data,  # 只返回样本数据
                    "file_path": file_path,    # 完整数据文件路径
                    "metadata": {
                        **query_metadata,
                        "sample_count": len(sample_data),
                        "returned_records": len(sample_data),
                        "schema": "national_province_statistics",
                        "schema_version": "v2.0",
                        "generator": "query_national_province_air_quality",
                        "field_mapping_applied": False
                    },
                    "summary": f"成功获取{len(data)}个省份的空气质量统计数据（已外部化，样本前24条）"
                }
            else:
                # 数据量小，直接返回（规范 §2：五个核心字段显式给全，不依赖适配层补默认）
                return {
                    "status": "success",
                    "success": True,
                    "data": data,
                    "metadata": {
                        **query_metadata,
                        "sample_count": len(data),
                        "returned_records": len(data),
                        "schema_version": "v2.0",
                        "generator": "query_national_province_air_quality",
                        "field_mapping_applied": False,
                    },
                    "summary": f"成功获取{len(data)}个省份的空气质量统计数据"
                }

        except Exception as e:
            safe_error = sanitize_error_text(e)
            logger.error(
                "query_national_province_air_quality_failed",
                error=str(e),
                error_type=type(e).__name__
            )
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {
                    "tool_name": "query_national_province_air_quality",
                    "error_type": type(e).__name__,
                },
                "summary": f"查询失败: {safe_error}"
            }


class QueryNationalCityAirQualityTool(LLMTool):
    """
    全国城市空气质量数据查询工具

    从参考项目 GDQFWS_SYS 获取全国各城市的六参数均值、AQI达标率和综合指数
    """

    def __init__(self):
        function_schema = {
            "name": "query_national_city_air_quality",
            "description": (
                "查询全国城市空气质量统计数据，返回六参数均值、综合指数SumIndex和AQI达标率。"
                "用于城市排名、城市对比和省内城市统计；可用province_code筛选，数据来源为全国发布数据。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {
                        "type": "string",
                        "description": "开始日期，格式 'YYYY-MM-DD'"
                    },
                    "end_date": {
                        "type": "string",
                        "description": "结束日期，格式 'YYYY-MM-DD'"
                    },
                    "province_code": {
                        "type": "string",
                        "description": "省份代码；不填查询全国城市"
                    },
                    "ns_type": {
                        "type": "string",
                        "description": "数据类型，默认NS",
                        "enum": ["NS", "NSDay", "OldNS"],
                        "default": "NS"
                    }
                },
                "required": ["start_date", "end_date"]
            }
        }

        super().__init__(
            name="query_national_city_air_quality",
            description="Query national city air quality statistics - GDQFWS System",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True  # 启用ExecutionContext以支持数据外部化
        )

    async def execute(
        self,
        context: Optional[ExecutionContext] = None,
        start_date: str = None,
        end_date: str = None,
        province_code: Optional[str] = None,
        ns_type: str = "NS",
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行全国城市空气质量数据查询

        Args:
            context: 执行上下文（必需）
            start_date: 开始日期
            end_date: 结束日期
            province_code: 省份代码（可选）
            ns_type: 数据类型

        Returns:
            查询结果字典（data外部化）
        """
        from app.tools.query.query_national_air_quality import get_national_air_quality_tool

        logger.info(
            "query_national_city_air_quality_start",
            start_date=start_date,
            end_date=end_date,
            province_code=province_code,
            ns_type=ns_type,
            session_id=getattr(context, 'session_id', 'unknown') if context else 'unknown'
        )

        try:
            # 获取工具实例
            tool = get_national_air_quality_tool()

            # 调用查询方法
            data = await asyncio.to_thread(
                tool.query_city_data,
                start_date=start_date,
                end_date=end_date,
                province_code=province_code,
                ns_type=ns_type,
            )

            logger.info(
                "query_national_city_air_quality_success",
                city_count=len(data)
            )

            query_metadata = {
                "tool_name": self.name,
                "source": "GDQFWS",
                "area_type": "city",
                "start_date": start_date,
                "end_date": end_date,
                "ns_type": ns_type,
                "province_code": province_code,
                "total_count": len(data),
            }
            if not data:
                return {
                    "status": "empty",
                    "success": True,
                    "data": [],
                    "metadata": {**query_metadata, "returned_records": 0},
                    "summary": (
                        f"已查询 {start_date} 至 {end_date} 全国城市空气质量数据，匹配 0 条。"
                    ),
                }

            # 数据外部化存储
            if context and len(data) > 24:
                file_path = context.save_data(
                    data=data,
                    schema="national_city_statistics"
                )

                # 返回样本数据（前24条）
                sample_data = data[:24]

                return {
                    "status": "success",
                    "success": True,
                    "data": sample_data,  # 只返回样本数据
                    "file_path": file_path,    # 完整数据文件路径
                    "metadata": {
                        **query_metadata,
                        "sample_count": len(sample_data),
                        "returned_records": len(sample_data),
                        "schema": "national_city_statistics",
                        "schema_version": "v2.0",
                        "generator": "query_national_city_air_quality",
                        "field_mapping_applied": False
                    },
                    "summary": f"成功获取{len(data)}个城市的空气质量统计数据（已外部化，样本前24条）"
                }
            else:
                # 数据量小，直接返回
                return {
                    "status": "success",
                    "success": True,
                    "data": data,
                    "metadata": {
                        **query_metadata,
                        "sample_count": len(data),
                        "returned_records": len(data),
                        "schema_version": "v2.0",
                        "generator": "query_national_city_air_quality",
                        "field_mapping_applied": False,
                    },
                    "summary": f"成功获取{len(data)}个城市的空气质量统计数据"
                }

        except Exception as e:
            safe_error = sanitize_error_text(e)
            logger.error(
                "query_national_city_air_quality_failed",
                error=str(e),
                error_type=type(e).__name__
            )
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {
                    "tool_name": self.name,
                    "source": "GDQFWS",
                    "area_type": "city",
                    "error_type": type(e).__name__,
                },
                "summary": f"查询失败: {safe_error}"
            }

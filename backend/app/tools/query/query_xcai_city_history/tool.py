"""
XcAiDb城市历史数据查询工具

查询全国城市历史空气质量数据（SQL Server XcAiDb数据库）

支持查询：
- 小时数据：CityAQIPublishHistory表（2017-01-01 至今）
- 日数据：CityDayAQIPublishHistory表（2021-06-25 至今）
- 多城市查询
- 自定义时间范围

返回格式：UDF v2.0标准（包含file_path供下游工具使用）
"""
from typing import Dict, Any, List, TYPE_CHECKING
import asyncio
import structlog

from app.utils.error_sanitizer import sanitize_error_text

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.utils.data_standardizer import get_data_standardizer

if TYPE_CHECKING:
    from app.agent.context.execution_context import ExecutionContext

from .sql_client import get_sql_server_client, normalize_city_names

logger = structlog.get_logger()

def _load_city_block_rule() -> tuple[frozenset[str], str]:
    """Load the per-project blocked-city rule from backend.tool_options.

    配置位于 projects/<id>/project.yaml 的 backend.tool_options.query_xcai_city_history：
    blocked_city_names（中文城市名单，归一化后匹配）/ blocked_guidance（拒绝文案与改道指引）。
    未配置时对全部城市开放——共享工具代码不得写死任何项目地名。
    """
    try:
        from app.project_config.loader import load_project_context
        from config.settings import settings

        options = (
            load_project_context(settings.project_id).manifest.backend.tool_options or {}
        ).get("query_xcai_city_history") or {}
        return (
            frozenset(str(name) for name in options.get("blocked_city_names") or []),
            str(options.get("blocked_guidance") or ""),
        )
    except Exception as exc:  # 配置缺失或加载失败一律回退为不屏蔽
        logger.warning("query_xcai_city_history_block_rule_unavailable", error=str(exc))
        return frozenset(), ""


_BLOCKED_CITY_NAMES, _BLOCKED_GUIDANCE = _load_city_block_rule()


def find_blocked_cities(cities: List[str]) -> List[str]:
    """Return configured blocked city names (short/full) present in the requested list."""
    return [
        name
        for name in normalize_city_names(cities)
        if name in _BLOCKED_CITY_NAMES
    ]


class QueryXcAiCityHistoryTool(LLMTool):
    """
    XcAiDb城市历史数据查询工具

    通过SQL Server查询全国城市历史空气质量数据
    """

    def __init__(self):
        function_schema = {
            "name": "query_xcai_city_history",
            "description": (
                "查询全国城市历史空气质量小时/日数据（XcAiDb SQL Server）。"
                "hour表自2017-01-01起，day表自2021-06-25起；返回file_path供下游读取。"
                "城市名用中文全称，时间格式为YYYY-MM-DD HH:MM:SS。"
                + (
                    "不支持已屏蔽城市：须改走项目配置的替代口径（见拒绝说明）。"
                    if _BLOCKED_CITY_NAMES
                    else ""
                )
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "cities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "城市名称列表，使用中文全称"
                    },
                    "data_type": {
                        "type": "string",
                        "enum": ["hour", "day"],
                        "description": "数据类型：hour小时，day日"
                    },
                    "start_time": {
                        "type": "string",
                        "description": "开始时间，格式YYYY-MM-DD HH:MM:SS"
                    },
                    "end_time": {
                        "type": "string",
                        "description": "结束时间，格式YYYY-MM-DD HH:MM:SS"
                    }
                },
                "required": ["cities", "data_type", "start_time", "end_time"]
            }
        }

        super().__init__(
            name="query_xcai_city_history",
            description="Query city history air quality data from XcAiDb SQL Server (UDF v2.0)",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True
        )

        self.sql_client = get_sql_server_client()

    async def execute(
        self,
        context: "ExecutionContext",
        cities: List[str],
        data_type: str,
        start_time: str,
        end_time: str,
        **kwargs
    ) -> Dict[str, Any]:
        """
        执行查询

        Args:
            context: 执行上下文
            cities: 城市名称列表
            data_type: 数据类型（hour/day）
            start_time: 开始时间
            end_time: 结束时间

        Returns:
            UDF v2.0格式的查询结果
        """
        blocked = find_blocked_cities(cities)
        if blocked:
            logger.warning(
                "query_xcai_city_history_city_blocked",
                cities=cities,
                blocked_cities=blocked,
                data_type=data_type
            )
            return {
                "status": "failed",
                "success": False,
                "error": _BLOCKED_GUIDANCE,
                "data": None,
                "metadata": {
                    "tool_name": "query_xcai_city_history",
                    "cities": cities,
                    "blocked_cities": blocked,
                    "data_type": data_type,
                    "time_range": f"{start_time} to {end_time}"
                },
                "summary": (
                    f"查询被拒绝：{', '.join(blocked)} 不在城市发布历史通道开放范围。"
                    f"{_BLOCKED_GUIDANCE}"
                )
            }

        logger.info(
            "query_xcai_city_history_start",
            cities=cities,
            data_type=data_type,
            start_time=start_time,
            end_time=end_time
        )

        try:
            # Step 1: 确定查询表名
            table_map = {
                "hour": "CityAQIPublishHistory",
                "day": "CityDayAQIPublishHistory"
            }
            table_name = table_map.get(data_type)
            if not table_name:
                raise ValueError(
                    f"不支持的数据类型: {data_type}，合法值 hour（小时）/ day（日）"
                )

            # Step 2: 执行SQL查询
            raw_records = await asyncio.to_thread(
                self.sql_client.query,
                cities=cities,
                start_time=start_time,
                end_time=end_time,
                table=table_name,
            )

            if not raw_records:
                logger.warning(
                    "query_xcai_city_history_no_data",
                    cities=cities,
                    data_type=data_type,
                    time_range=f"{start_time} to {end_time}"
                )
                return {
                    "status": "empty",
                    "success": True,
                    "data": [],
                    "metadata": {
                        "tool_name": "query_xcai_city_history",
                        "cities": cities,
                        "data_type": data_type,
                        "table": table_name,
                        "time_range": f"{start_time} to {end_time}",
                        "message": "查询成功但无数据返回"
                    },
                    "summary": f"未找到 {', '.join(cities)} 在指定时间段的{data_type}数据"
                }

            logger.info(
                "query_xcai_city_history_data_received",
                raw_count=len(raw_records)
            )

            # Step 3: 字段标准化（使用 data_standardizer）
            standardizer = get_data_standardizer()
            standardized_records = standardizer.standardize(raw_records)

            logger.info(
                "query_xcai_city_history_data_standardized",
                raw_count=len(raw_records),
                standardized_count=len(standardized_records)
            )

            # Step 4: 保存数据（返回 file_path）
            file_path = context.data_manager.save_data(
                data=standardized_records,
                schema="air_quality_unified",
                metadata={
                    "source": "xcai_sql_server",
                    "table": table_name,
                    "cities": cities,
                    "time_range": f"{start_time} to {end_time}",
                    "data_type": data_type,
                    "schema_version": "v2.0",
                    "field_mapping_applied": True,
                    "field_mapping_info": standardizer.get_field_mapping_info() if standardizer else {}
                }
            )

            logger.info(
                "query_xcai_city_history_data_saved",
                file_path=file_path,
                record_count=len(standardized_records)
            )

            # Step 5: 返回结果（前24条供预览）
            preview_count = min(24, len(standardized_records))
            return {
                "status": "success",
                "success": True,
                "data": standardized_records[:preview_count],
                "metadata": {
                    "tool_name": "query_xcai_city_history",
                    "file_path": file_path,
                    "total_records": len(standardized_records),
                    "returned_records": preview_count,
                    "cities": cities,
                    "data_type": data_type,
                    "table": table_name,
                    "time_range": f"{start_time} to {end_time}",
                    "schema_version": "v2.0",
                    "source": "xcai_sql_server",
                    "field_mapping_applied": True
                },
                "summary": (
                    f"成功查询 {', '.join(cities)} 的{data_type}数据共 {len(standardized_records)} 条，"
                    f"已保存为 {file_path}（当前返回前 {preview_count} 条样本，完整数据经 file_path 读取）"
                )
            }

        except Exception as e:
            # 规范（query-tool-development §3）：pyodbc 异常可含主机与连接串，须脱敏
            safe_error = sanitize_error_text(e)
            logger.error(
                "query_xcai_city_history_failed",
                error=str(e),
                error_type=type(e).__name__,
                cities=cities,
                data_type=data_type
            )
            return {
                "status": "failed",
                "success": False,
                "error": safe_error,
                "data": None,
                "metadata": {
                    "tool_name": "query_xcai_city_history",
                    "cities": cities,
                    "data_type": data_type,
                    "time_range": f"{start_time} to {end_time}"
                },
                "summary": f"XcAiDb城市历史数据查询失败: {safe_error}"
            }

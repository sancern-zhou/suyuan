"""
PM2.5碳组分查询工具（OC/EC）
查询有机碳(OC)和元素碳(EC)
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Union
import structlog

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.tools.guangdong.component_query.component_station_resolver import resolve_component_station
from app.tools.guangdong.component_query.particulate_api_client import get_particulate_api_client
from app.tools.guangdong.component_query.result_envelope import (
    client_failure_result,
    empty_result,
    externalization_note,
    failed_result,
    quality_digest,
    scope_text,
)
from app.utils.query_window_limits import describe_span_rule, describe_time_granularity

if TYPE_CHECKING:
    from app.agent.context import ExecutionContext

logger = structlog.get_logger()


def _filter_mark_fields(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """过滤掉所有 _Mark 字段

    Args:
        records: 原始记录列表

    Returns:
        过滤后的记录列表（不包含 _Mark 字段）
    """
    filtered_records = []
    for record in records:
        if isinstance(record, dict):
            # 创建新记录，排除所有 _Mark 字段
            filtered_record = {
                k: v for k, v in record.items()
                if not k.endswith('_Mark')
            }
            filtered_records.append(filtered_record)
        else:
            filtered_records.append(record)
    return filtered_records


class GetPM25CarbonTool(LLMTool):
    """PM2.5碳组分（OC/EC）查询工具"""

    def __init__(self) -> None:
        function_schema = {
            "name": "get_pm25_carbon",
            "description": (
                "查询广东省超级站组分站点的 PM2.5 碳组分数据（OC 有机碳、EC 元素碳，"
                "并附 PM2.5 浓度参考），用于一次/二次有机碳拆分（SOC 估算）、"
                "PMF 源解析输入和二次有机气溶胶分析。"
                "站点名→编码映射内置（组分站点编码以 b 结尾，与常规监测站点是两套体系）；"
                "每次只查询一个组分站点，多站点在同一轮并行多次调用。"
                "注意：数值数据仅在小时粒度返回，日/月粒度返回占位符。"
                "不要用于常规六参数/城市浓度查询（那是监测数据工具）。"
                + describe_span_rule(hourly_only=True)
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "station": {
                        "type": "string",
                        "description": "组分站点名称（如 新兴、鹤山花果山），自动映射站点编码；不接受城市名"
                    },
                    "locations": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "兼容参数：单个组分站点名的列表形式；多站点请并行调用"
                    },
                    "code": {
                        "type": "string",
                        "description": "组分站点编码（如 1042b）；传入 station 时可省略，只传 code 也可查询"
                    },
                    "start_time": {
                        "type": "string",
                        "description": "开始时间，格式 YYYY-MM-DD HH:MM:SS"
                    },
                    "end_time": {
                        "type": "string",
                        "description": "结束时间，格式 YYYY-MM-DD HH:MM:SS"
                    },
                    "time_granularity": {
                        "type": "integer",
                        "enum": [1, 2, 3, 5],
                        "description": describe_time_granularity() + "；数值仅小时粒度返回，其余粒度返回占位符",
                        "default": 1
                    },
                    "data_type": {
                        "type": "integer",
                        "enum": [0, 1],
                        "description": "数据质量：0原始（默认），1审核"
                    }
                },
                "required": ["start_time", "end_time"],
            },
        }

        super().__init__(
            name="get_pm25_carbon",
            description="Query PM2.5 carbon components (OC/EC) for PMF analysis.",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            requires_context=True,
        )

    async def execute(
        self,
        context: "ExecutionContext",
        start_time: str,
        end_time: str,
        locations: Union[List[str], None] = None,
        station: Union[str, None] = None,
        code: Union[str, None] = None,
        data_type: int = 0,
        time_granularity: Union[int, str] = 1,  # 支持字符串和数字
        **_: Any
    ) -> Dict[str, Any]:
        """执行碳组分查询"""

        # 时间粒度映射：字符串 -> 数字
        # 注意：碳组分数据只在 time_granularity=1 (小时) 时返回数值，其他粒度返回占位符
        time_granularity_map = {
            "hour": 1,
            "hourly": 1,
            "day": 1,    # 强制使用1（返回数值），而不是2（返回占位符）
            "daily": 1,
            "month": 1,
            "monthly": 1,
            "year": 1,
            "yearly": 1
        }

        # 如果是字符串，转换为数字
        if isinstance(time_granularity, str):
            original_value = time_granularity
            time_granularity = time_granularity_map.get(time_granularity.lower(), 1)
            logger.info(
                "time_granularity_converted",
                input=original_value,
                output=time_granularity
            )

        station, code, error = resolve_component_station(locations=locations, station=station, code=code)
        if error:
            return error

        scope = scope_text(
            station, code, start_time, end_time,
            data_type=data_type, granularity=time_granularity,
        )

        logger.info(
            "pm25_carbon_query_start",
            station=station,
            code=code,
            start_time=start_time,
            end_time=end_time,
            data_type=data_type,
            time_granularity=time_granularity,
            locations=locations
        )

        client = get_particulate_api_client()

        try:
            # 使用 particulate_api_client 的正确方法
            api_result = client.get_carbon_components(
                station=station,
                code=code,
                start_time=start_time,
                end_time=end_time,
                table_type=time_granularity,  # 直接传递时间粒度 (1=小时, 2=日, 3=月, 5=年)
                data_type=data_type  # 审计 G10：审核口径真实透传到 payload 的 dataType
            )

            if not api_result.get("success"):
                logger.error("carbon_api_call_failed", error=api_result.get("error"))
                return client_failure_result(
                    api_result, station=station, code=code,
                    start_time=start_time, end_time=end_time,
                )

            # 提取API响应
            api_response = api_result.get("api_response", {})
            if not api_response:
                return failed_result(
                    error="API返回空响应",
                    summary=f"{scope} 查询执行失败：上游返回空响应。",
                    station=station,
                    code=code,
                )

            # 提取记录 - 碳组分API返回特殊结构
            # 优先使用 resultData（原始数据），其次使用 resultAvg（平均值），最后兼容 resultOne
            records = []
            result = api_response.get("result", {})

            if "resultData" in result and result["resultData"]:
                records = result["resultData"]
                logger.info("carbon_using_resultData", record_count=len(records))
            elif "resultAvg" in result and result["resultAvg"]:
                # resultAvg 是单条记录，转换为列表
                avg_record = result["resultAvg"]
                if isinstance(avg_record, dict):
                    records = [avg_record]
                    logger.info("carbon_using_resultAvg", record_count=1)
            elif "resultOne" in result:
                # 兼容旧格式
                records = result.get("resultOne", [])
                logger.info("carbon_using_resultOne", record_count=len(records))
            else:
                logger.warning(
                    "carbon_unexpected_structure",
                    available_keys=list(result.keys())
                )

            # 审计 G2：查询正常完成但零行 → empty；结构异常键保留供排查
            if not records:
                return empty_result(
                    summary=f"已查询{scope}，碳组分（OC/EC）匹配 0 条。",
                    station=station,
                    code=code,
                    extra_metadata={
                        "data_type": data_type,
                        "time_granularity": time_granularity,
                        "row_count": 0,
                    },
                    api_structure=list(api_response.get("result", {}).keys()) if isinstance(api_response, dict) else [],
                )

            # 过滤掉所有 _Mark 字段
            records = _filter_mark_fields(records)
            logger.info("carbon_filtered", original_count=len(records), filtered_count=len(records))

            # 数据外部化：无条件保存完整数据到文件系统
            file_path = None
            file_path = None
            sample_data = records

            # 无条件外部化数据（确保下游分析工具能通过file_path获取数据）
            try:
                file_path = context.save_data(
                    data=records,
                    schema="particulate_unified",
                    metadata={
                        "component_type": "carbon",
                        "station": station,
                        "code": code,
                        "start_time": start_time,
                        "end_time": end_time,
                        "record_count": len(records),
                        "data_type": data_type,
                        "time_granularity": time_granularity
                    }
                )

                # 智能采样：超过24条时进行Head-Tail采样
                if len(records) <= 24:
                    sample_data = records
                else:
                    sample_count = 24
                    head_size = sample_count // 2
                    tail_size = sample_count - head_size
                    head = records[:head_size]
                    tail = records[-tail_size:]
                    sample_data = head + tail

                logger.info(
                    "pm25_carbon_data_externalized",
                    total_count=len(records),
                    sample_count=len(sample_data),
                    file_path=file_path
                )
            except Exception as save_error:
                logger.warning("pm25_carbon_save_failed", error=str(save_error))
                file_path = None

            # 分析数据质量
            quality_report = self._analyze_quality(records)

            # 生成数据样本（第一条记录，用于LLM快速了解数据结构）
            sample_record = None
            if records:
                first = records[0]
                sample_record = {
                    "timestamp": first.get("timestamp"),
                    "station_name": first.get("station_name"),
                    "measurements": first.get("measurements", {}),
                    "components": first.get("components")
                }

            # 构建返回消息（审计 G3/G4：summary 写执行范围与采样/落盘事实，要点进 metadata）
            summary_msg = (
                f"已查询{scope}，获取 {len(records)} 条PM2.5碳组分（OC/EC）数据"
                f"（{externalization_note(file_path, len(records), len(sample_data))}）。"
            )

            return {
                "status": "success",
                "success": True,
                "data": sample_data,  # 只返回样本数据
                "file_path": file_path,
                "count": len(records),
                "sample_count": len(sample_data),
                "station": station,
                "code": code,
                "data_type": data_type,
                "time_granularity": time_granularity,
                "quality_report": quality_report,
                "summary": summary_msg,
                "metadata": {
                    "sample_record": sample_record,
                    "station": station,
                    "code": code,
                    "data_type": data_type,
                    "time_granularity": time_granularity,
                    "total_count": len(records),
                    "sample_count": len(sample_data),
                    "externalized": file_path is not None,
                    "quality_digest": quality_digest(quality_report),
                }
            }

        except Exception as e:
            logger.error("pm25_carbon_query_failed", error=str(e))
            return failed_result(
                error=str(e),
                summary=f"{scope} 查询执行失败：结果解析异常。",
                station=station,
                code=code,
            )

    def _analyze_quality(self, records: List[Dict[str, Any]]) -> Dict[str, Any]:
        """分析数据质量"""
        if not records:
            return {}

        first = records[0]
        carbon_fields = [
            k for k in first.keys()
            if "OC" in k or "EC" in k or "碳" in k
        ]

        # 检查OC/EC字段
        oc_field = next((k for k in carbon_fields if "OC" in k), None)
        ec_field = next((k for k in carbon_fields if "EC" in k), None)

        result = {
            "total_records": len(records),
            "carbon_fields": len(carbon_fields),
            "field_names": list(carbon_fields)
        }

        if oc_field:
            valid_oc = sum(1 for r in records if r.get(oc_field) not in ["—", "", None])
            result["OC"] = {
                "field": oc_field,
                "valid_count": valid_oc,
                "total": len(records),
                "completeness": valid_oc / len(records)
            }

        if ec_field:
            valid_ec = sum(1 for r in records if r.get(ec_field) not in ["—", "", None])
            result["EC"] = {
                "field": ec_field,
                "valid_count": valid_ec,
                "total": len(records),
                "completeness": valid_ec / len(records)
            }

        return result


def __init__() -> None:
    return GetPM25CarbonTool()

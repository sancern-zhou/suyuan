"""广东平台站点统计、排名与告警工具。"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import structlog

from app.agent.context.execution_context import ExecutionContext
from app.tools.base.tool_interface import LLMTool, ToolCategory

from .service import (
    STATION_TYPE_CHOICES,
    execute_query_station_alarm_logs,
    execute_query_station_data_statistics,
    execute_query_station_ranking_statistics,
)

logger = structlog.get_logger()


def _apply_externalization(
    result: Dict[str, Any],
    context: ExecutionContext,
    tool_name: str,
    schema: str,
) -> Dict[str, Any]:
    """超过 24 条完整保存为会话资源，只返回前 24 条样例。"""
    if not isinstance(result, dict):
        return result
    if result.get("status") not in ("success", "partial"):
        return result
    data = result.get("data")
    if not isinstance(data, list) or len(data) <= 24:
        return result
    original_count = len(data)
    file_path = result.get("file_path")
    if not file_path:
        try:
            file_path = context.save_data(
                data=data,
                schema=schema,
                metadata={
                    "tool": tool_name,
                    "record_count": original_count,
                    "auto_externalized": True,
                },
            )
        except Exception as exc:
            logger.warning(
                "station_statistics_externalize_failed",
                tool=tool_name,
                error=str(exc),
            )
            return result
    sample = data[:24]
    metadata = result.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        result["metadata"] = metadata
    metadata.update({
        "externalized": True,
        "sample_count": len(sample),
        "original_count": original_count,
        "file_path": file_path,
    })
    result["data"] = sample
    result["file_path"] = file_path
    result["original_count"] = original_count
    result["sample_count"] = len(sample)
    result["externalized"] = True
    summary = result.get("summary", "")
    note = f"（共 {original_count} 条已全部保存至 {file_path}，当前展示 {len(sample)} 条样例）"
    result["summary"] = f"{summary}{note}" if summary else f"查询完成{note}"
    return result


class QueryStationDataStatisticsTool(LLMTool):
    """站点传输率、有效率、接收率与实时状态统计工具。"""

    def __init__(self):
        function_schema = {
            "name": "query_station_data_statistics",
            "description": (
                "查询广东平台站点数据质量与实时状态统计（StationDataStatisticQueryService）。"
                "statistic_type：transfer_rate 传输率、effective_rate 有效率、receive_rate 接收率"
                "（区间百分比）、realtime_status 指定整点小时值与平台状态位。"
                "站点范围支持直接给站点名称/编码（stations），也支持只给城市（cities）、区县（districts）"
                "或站点类型（station_type），由本地站点目录自动解析为站点编码；至少提供其中一类范围。"
                "传输/有效率按小时区间，接收率按日区间，实时统计按整点。"
                "缺失、“—”、NaN 均保留为 null，不折算 0；比率单位 %。"
                "传输/有效率接口附带的“站点平均值”单独放入 metadata.platform_average；"
                "实时均值从当日01:00累计至查询整点，非24小时均值；当前值缺测时不能按状态位判断超标。实时统计同市时平台附加的“全市”行当前值取首站值，已被剔除，不能当城市汇总。"
                "适合站点数据完整率、传输质量、实时值与状态位核查；正式考核仍以标准报表为准。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "statistic_type": {
                        "type": "string",
                        "enum": [
                            "transfer_rate",
                            "effective_rate",
                            "receive_rate",
                            "realtime_status",
                        ],
                        "description": (
                            "统计类型：transfer_rate 小时传输率、effective_rate 小时有效率、"
                            "receive_rate 日接收率、realtime_status 整点实时数据与状态位"
                        ),
                    },
                    "stations": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "站点名称或站点编码列表；可省略，改用 cities/districts/station_type 由本地站点目录解析",
                    },
                    "cities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "城市名称或6位城市编码列表，展开为该市站点；可与 districts/station_type 组合收窄",
                    },
                    "districts": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "区县名称或9位区县编码列表，展开为该区县站点；可与 cities/station_type 组合",
                    },
                    "station_type": {
                        "type": "string",
                        "enum": list(STATION_TYPE_CHOICES),
                        "description": "站点类型（如 国控、省控、市控、乡镇控等），按本地站点目录筛选；可单独或与城市/区县组合使用",
                    },
                    "start_time": {
                        "type": "string",
                        "description": (
                            "开始时间，用于传输/有效率（整点，YYYY-MM-DD HH:MM:SS，日期可写 YYYY-MM-DD）"
                            "或接收率（日期 YYYY-MM-DD）"
                        ),
                    },
                    "end_time": {
                        "type": "string",
                        "description": (
                            "结束时间，用于传输/有效率（整点；只写日期时到当日23:00）"
                            "或接收率（日期 YYYY-MM-DD）"
                        ),
                    },
                    "time_point": {
                        "type": "string",
                        "description": "realtime_status 的整点时点，格式 YYYY-MM-DD HH:00",
                    },
                    "data_type": {
                        "type": "integer",
                        "enum": [0, 1, 2, 3],
                        "default": 1,
                        "description": "数据口径：0原始实况、1审核实况（默认）、2原始标况、3审核标况",
                    },
                    "ns_type": {
                        "type": "integer",
                        "enum": [1, 2],
                        "default": 2,
                        "description": "标准类型：2新国标（默认）、1旧国标；实时统计不使用此参数",
                    },
                },
                "required": ["statistic_type"],
            },
        }
        super().__init__(
            name="query_station_data_statistics",
            description="Query Guangdong station data quality and realtime status statistics",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True,
        )

    async def execute(
        self,
        context: ExecutionContext,
        statistic_type: str,
        stations: Optional[List[str]] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        time_point: Optional[str] = None,
        data_type: int = 1,
        ns_type: int = 2,
        cities: Optional[List[str]] = None,
        districts: Optional[List[str]] = None,
        station_type: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        result = await asyncio.to_thread(
            execute_query_station_data_statistics,
            context=context,
            statistic_type=statistic_type,
            stations=stations,
            start_time=start_time,
            end_time=end_time,
            time_point=time_point,
            data_type=data_type,
            ns_type=ns_type,
            cities=cities,
            districts=districts,
            station_type=station_type,
        )
        return _apply_externalization(
            result, context, "query_station_data_statistics", "station_statistics"
        )


class QueryStationRankingStatisticsTool(LLMTool):
    """站点/区县/城市排名与超标天统计工具。"""

    def __init__(self):
        function_schema = {
            "name": "query_station_ranking_statistics",
            "description": (
                "查询广东平台站点/区县/城市排名、超标天与臭氧排名统计（StationDataStatisticQueryService）。"
                "statistic_type：station_over_day 站点污染物超标天（需 pollutant_code，平台仅实现 "
                "PM2_5 与 O3_8h）、station_rank 站点多指标排名、station_o3_rank 站点臭氧与超标天排序、"
                "district_rank 区县排名、city_rank 城市排名。"
                "站点类统计支持直接给站点名称/编码（stations），也支持只给城市（cities）、区县（districts）"
                "或站点类型（station_type），由本地站点目录解析为站点集合；district_rank 支持区县名称/编码"
                "或给 cities 展开下辖区县；city_rank 支持城市名称/编码与 广东/全省。"
                "排名只在本次请求对象集合内计算，不是全省/全市官方排名；单对象仅有效参评指标排第 1，缺测无名次。"
                "各指标与同比指标的排名由平台分别排序，工具已按 metric/comparison 拆成独立记录，"
                "不得把同一行拼成同一对象的综合结论。same_compare 为当前/去年同期×100。"
                "缺失/“—”保留为 null。当前部署区县排名接口未回显区县名称，多区县请求会失败，"
                "单区县可按请求对象编码归属。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "statistic_type": {
                        "type": "string",
                        "enum": [
                            "station_over_day",
                            "station_rank",
                            "station_o3_rank",
                            "district_rank",
                            "city_rank",
                        ],
                        "description": "统计类型",
                    },
                    "stations": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "站点名称或编码列表；station_over_day/station_rank/station_o3_rank 可省略，"
                            "改用 cities/districts/station_type 从本地站点目录解析"
                        ),
                    },
                    "station_type": {
                        "type": "string",
                        "enum": list(STATION_TYPE_CHOICES),
                        "description": "站点类型（国控/省控/市控等），仅站点类统计用于解析/补充站点范围",
                    },
                    "districts": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "区县名称或9位区县编码列表；district_rank 的对象（当前部署多区县因平台缺名称会失败），"
                            "或站点类统计的站点范围筛选"
                        ),
                    },
                    "cities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "城市名称或6位城市编码列表；city_rank 的对象（可传 广东/全省 展开21市），"
                            "或站点类统计的站点范围筛选、district_rank 展开下辖区县"
                        ),
                    },
                    "start_date": {
                        "type": "string",
                        "description": "开始日期，格式 YYYY-MM-DD",
                    },
                    "end_date": {
                        "type": "string",
                        "description": "结束日期，格式 YYYY-MM-DD（含当日）",
                    },
                    "pollutant_code": {
                        "type": "string",
                        "enum": ["PM2_5", "O3_8h"],
                        "description": "station_over_day 必填；仅支持 PM2_5 与 O3_8h",
                    },
                    "data_type": {
                        "type": "integer",
                        "enum": [0, 1, 2, 3],
                        "default": 1,
                        "description": "数据口径：0原始实况、1审核实况（默认）、2原始标况、3审核标况；平台排名接口内部固定不扣沙",
                    },
                    "order": {
                        "type": "string",
                        "enum": ["ascend", "descend"],
                        "default": "ascend",
                        "description": "排序方向：ascend（默认，浓度/超标天数小者在前）或 descend",
                    },
                    "cal_area_type": {
                        "type": "integer",
                        "enum": [0, 1, 2, 3, 4, 5],
                        "default": 0,
                        "description": (
                            "统计范围口径，仅 district_rank 支持 0/1/2、city_rank 支持 0/2/3/4/5；"
                            "其余类型忽略。含义同常规日数据 cal_area_type（0总站等）"
                        ),
                    },
                },
                "required": ["statistic_type", "start_date", "end_date"],
            },
        }
        super().__init__(
            name="query_station_ranking_statistics",
            description="Query Guangdong station/district/city ranking and exceedance-day statistics",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True,
        )

    async def execute(
        self,
        context: ExecutionContext,
        statistic_type: str,
        start_date: str,
        end_date: str,
        stations: Optional[List[str]] = None,
        districts: Optional[List[str]] = None,
        cities: Optional[List[str]] = None,
        pollutant_code: Optional[str] = None,
        data_type: int = 1,
        order: str = "ascend",
        cal_area_type: int = 0,
        station_type: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        result = await asyncio.to_thread(
            execute_query_station_ranking_statistics,
            context=context,
            statistic_type=statistic_type,
            start_date=start_date,
            end_date=end_date,
            stations=stations,
            districts=districts,
            cities=cities,
            pollutant_code=pollutant_code,
            data_type=data_type,
            order=order,
            cal_area_type=cal_area_type,
            station_type=station_type,
        )
        return _apply_externalization(
            result, context, "query_station_ranking_statistics", "station_statistics"
        )


class QueryStationAlarmLogsTool(LLMTool):
    """站房一体化告警日志与当日告警态势工具。"""

    def __init__(self):
        function_schema = {
            "name": "query_station_alarm_logs",
            "description": (
                "查询广东平台站房一体化告警（StationIntegrate）。mode=logs 查询指定时段告警日志，"
                "可按站点、城市、区县、站点类型与处理状态过滤（单次最多31天）；"
                "只给城市/区县/站点类型时由本地站点目录解析站点编码；"
                "mode=summary 返回平台当日智能站点告警态势（不接受筛选，用于快速看当前告警分布与站点状态）。"
                "未指定任何站点/地理范围时平台只查智能站点范围，不是全省全部站点；"
                "日志包含资源监视、运行状况、安全监控等站房告警，也包含站房自身的处理状态（未处理/已处理/已消缺）。"
                "告警日志不是监测数据异常或工单审核结论，不能据此推断超标或设备故障原因。"
                "该接口与 StationDataStatisticQueryService 统计接口不同。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["logs", "summary"],
                        "default": "logs",
                        "description": "logs 查询区间告警日志；summary 返回平台当日智能站点告警态势（无筛选）",
                    },
                    "stations": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "站点名称或编码列表；仅 mode=logs 可用；省略时可用 cities/districts/station_type 解析，全部省略则平台按智能站点范围查询",
                    },
                    "cities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "城市名称或6位城市编码列表，仅 mode=logs；展开为该市站点过滤",
                    },
                    "districts": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "区县名称或9位区县编码列表，仅 mode=logs；展开为该区县站点过滤",
                    },
                    "station_type": {
                        "type": "string",
                        "enum": list(STATION_TYPE_CHOICES),
                        "description": "站点类型（国控/省控/市控等），仅 mode=logs；按本地站点目录筛选",
                    },
                    "start_time": {
                        "type": "string",
                        "description": "mode=logs 开始时间，YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS",
                    },
                    "end_time": {
                        "type": "string",
                        "description": "mode=logs 结束时间，YYYY-MM-DD（含当日）或 YYYY-MM-DD HH:MM:SS",
                    },
                    "process_status": {
                        "type": "string",
                        "enum": ["unprocessed", "processed", "resolved"],
                        "description": "mode=logs 处理状态过滤：unprocessed 未处理、processed 已处理、resolved 已消缺",
                    },
                },
                "required": [],
            },
        }
        super().__init__(
            name="query_station_alarm_logs",
            description="Query Guangdong station-integrated alarm logs and daily alarm summary",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True,
        )

    async def execute(
        self,
        context: ExecutionContext,
        mode: str = "logs",
        stations: Optional[List[str]] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        process_status: Optional[str] = None,
        cities: Optional[List[str]] = None,
        districts: Optional[List[str]] = None,
        station_type: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        result = await asyncio.to_thread(
            execute_query_station_alarm_logs,
            context=context,
            mode=mode,
            stations=stations,
            start_time=start_time,
            end_time=end_time,
            process_status=process_status,
            cities=cities,
            districts=districts,
            station_type=station_type,
        )
        return _apply_externalization(
            result, context, "query_station_alarm_logs", "station_alarm_logs"
        )

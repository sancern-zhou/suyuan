"""
站点新旧国标统计报表接口查询工具。

直接调用广东联网统计报表接口，通过 nsType 选择新/旧国标口径，
不再基于本地站点日报数据重算统计指标。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Dict, List, Optional

import structlog

from app.agent.context.execution_context import ExecutionContext
from app.services.gd_suncere_api_client import get_gd_suncere_api_client
from app.tools.base import LLMTool, ToolCategory
from app.tools.guangdong.city_standard_report.tool import (
    _extract_report_records,
    _normalize_datetime,
    _normalize_pollutant_codes,
    build_station_reporting_records,
    get_standard_report_field_descriptions,
)
from app.tools.guangdong.report_quality import check_report, projection
from app.tools.guangdong.query_result_status import close_candidates, sanitize_error_text
from app.tools.query.query_gd_suncere.tool import QueryGDSuncereDataTool
from app.tools.query.report_data_package import save_report_data_package

logger = structlog.get_logger()


def _station_name_from_record(record: Dict[str, Any]) -> str:
    return str(
        record.get("stationName")
        or record.get("StationName")
        or record.get("name")
        or record.get("Name")
        or record.get("stationCode")
        or record.get("StationCode")
        or record.get("uniqueCode")
        or record.get("UniqueCode")
        or ""
    ).strip()


def _records_by_station(records: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    grouped: Dict[str, Dict[str, Any]] = {}
    for idx, record in enumerate(records):
        name = _station_name_from_record(record) or f"record_{idx + 1}"
        grouped[name if name not in grouped else f"{name}#{idx + 1}"] = record
    return grouped


def _dedupe(values: List[str]) -> List[str]:
    seen = set()
    result: List[str] = []
    for value in values:
        key = str(value).strip()
        if key and key not in seen:
            seen.add(key)
            result.append(key)
    return result


def _direct_station_code(value: str) -> Optional[str]:
    raw = str(value).strip()
    if not raw:
        return None
    upper = raw.upper()
    if len(upper) >= 5 and upper[:-1].isdigit() and upper[-1].isalpha():
        return upper
    return None


def _build_station_codes(
    *,
    cities: Optional[List[str]],
    stations: Optional[List[str]],
    station_type: Optional[str],
    tool_name: str,
) -> tuple[List[str], Dict[str, Any], Optional[Dict[str, Any]], List[str]]:
    requested_cities = list(cities or [])
    requested_stations = list(stations or [])
    station_codes: List[str] = []
    station_type_metadata: Dict[str, Any] = {}

    unresolved_stations: List[str] = []
    unresolved_cities: List[str] = []

    if requested_stations:
        direct_codes = [_direct_station_code(station) for station in requested_stations]
        unresolved_names = [
            station for station, code in zip(requested_stations, direct_codes) if not code
        ]
        station_codes.extend([code for code in direct_codes if code])
        if unresolved_names:
            resolved_codes, unmatched = (
                QueryGDSuncereDataTool.geo_resolver.resolve_station_codes_with_unmatched(unresolved_names)
            )
            station_codes.extend(resolved_codes)
            unresolved_stations.extend(unmatched)

    if requested_cities:
        if station_type:
            try:
                city_station_codes, station_type_metadata = (
                    QueryGDSuncereDataTool.geo_resolver.resolve_station_codes_by_type_with_unmatched(
                        station_type,
                        requested_cities,
                    )
                )
            except ValueError as exc:
                return [], {}, {
                    "status": "failed",
                    "success": False,
                    "data": None,
                    "metadata": {
                        "tool_name": tool_name,
                        "requested_cities": requested_cities,
                        "requested_stations": requested_stations,
                        "station_type": station_type,
                        "error": sanitize_error_text(exc),
                    },
                    "summary": sanitize_error_text(exc),
                }, []
            unresolved_cities.extend(station_type_metadata.get("unmatched_cities") or [])
            station_codes.extend(city_station_codes)
        else:
            city_codes, unmatched = (
                QueryGDSuncereDataTool.geo_resolver.resolve_station_codes_by_city_with_unmatched(requested_cities)
            )
            station_codes.extend(city_codes)
            unresolved_cities.extend(unmatched)

    station_codes = _dedupe(station_codes)
    if (requested_cities or requested_stations) and not station_codes:
        station_map = QueryGDSuncereDataTool.geo_resolver._get_full_station_code_map()
        candidates = {
            name: close_candidates(name, station_map.keys())
            for name in unresolved_stations
        }
        for name in unresolved_cities:
            candidates[name] = close_candidates(
                name, QueryGDSuncereDataTool.geo_resolver.CITY_CODE_MAP.keys()
            )
        candidate_note = "；".join(
            f"{name}（相近候选：{'、'.join(cands)}）" if cands else name
            for name, cands in candidates.items()
        )
        return [], station_type_metadata, {
            "status": "failed",
            "success": False,
            "data": None,
            "metadata": {
                "tool_name": tool_name,
                "requested_cities": requested_cities,
                "requested_stations": requested_stations,
                "station_type": station_type,
                "unresolved_stations": unresolved_stations,
                "unresolved_cities": unresolved_cities,
                "name_candidates": candidates,
                "error": "未找到有效站点编码，查询未执行",
            },
            "summary": (
                f"站点/城市 {candidate_note} 未匹配到站点编码，查询未执行"
            ),
        }, []

    return station_codes, station_type_metadata, None, unresolved_stations + unresolved_cities


def _resolve_ns_type(kwargs: Dict[str, Any]) -> int:
    ns_type = kwargs.get("ns_type")
    if ns_type is not None:
        return int(ns_type)
    standard_type = str(kwargs.get("standard_type") or "new").lower()
    return 1 if standard_type in {"old", "旧", "旧国标"} else 2


def execute_query_station_standard_report(
    *,
    cities: Optional[List[str]] = None,
    stations: Optional[List[str]] = None,
    start_time: str,
    end_time: str,
    station_type: Optional[str] = "国控",
    ns_type: int = 2,
    time_type: int = 8,
    pollutant_codes: Optional[List[str]] = None,
    plan_type: int = 0,
    data_source: int = 1,
    sand_type: int = 1,
    revise_type: int = 0,
    is_check_valid: bool = False,
    skip_count: int = 0,
    max_result_count: int = 200,
    context: Optional[ExecutionContext] = None,
) -> Dict[str, Any]:
    """查询站点统计报表。ns_type: 2=新国标，1=旧国标。"""
    tool_name = "query_station_standard_report"
    if ns_type not in (1, 2):
        return {
            "status": "failed",
            "success": False,
            "data": None,
            "metadata": {"tool_name": tool_name, "error": "Invalid ns_type"},
            "summary": "ns_type 参数错误：1=旧国标，2=新国标",
        }

    station_codes, station_type_metadata, code_error, unresolved_inputs = _build_station_codes(
        cities=cities,
        stations=stations,
        station_type=station_type if cities else None,
        tool_name=tool_name,
    )
    if code_error:
        return code_error

    start = _normalize_datetime(start_time)
    end = _normalize_datetime(end_time, end_of_day=True)
    effective_pollutants = _normalize_pollutant_codes(pollutant_codes)
    payload: Dict[str, Any] = {
        "TimeType": time_type,
        "AreaType": 0,
        "TimePoint": [start, end],
        "StationCode": station_codes,
        "planType": plan_type,
        "dataSource": data_source,
        "sandType": sand_type,
        "ReviseType": revise_type,
        "IsCheckValid": is_check_valid,
        "nsType": ns_type,
    }
    if effective_pollutants:
        payload["PollutantCode"] = projection(effective_pollutants, False, "station")

    try:
        if type(is_check_valid) is not bool:
            raise ValueError("is_check_valid 需要布尔值")
        if type(revise_type) is not int or revise_type not in (0, 1):
            raise ValueError("revise_type 只支持 0 或 1")
        if payload["TimePoint"][0] > payload["TimePoint"][1]:
            raise ValueError("本期开始时间晚于结束时间")
        contrast = payload.get("ContrastTime") or payload.get("contrastTime")
        if contrast and contrast[0] > contrast[1]:
            raise ValueError("对比期开始时间晚于结束时间")
        api_client = get_gd_suncere_api_client()
        response = api_client._make_request(
            "/api/airprovinceproduct/dataanalysis/ReportDataQuery/GetReportForRangeListFilterAsync",
            payload,
            method="POST",
            timeout=60,
        )
        if response.get("success") is not True:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {
                    "tool_name": tool_name,
                    "api_state": response.get("state"),
                    "api_msg": response.get("msg"),
                    "request_payload": payload,
                },
                "summary": f"站点统计报表接口查询失败：{response.get('msg') or '未知错误'}",
            }

        records = _extract_report_records(response.get("result"))
        standard_label = "新国标" if ns_type == 2 else "旧国标"
        metadata = {
            "schema_version": "v2.0",
            "tool_name": tool_name,
            "standard": standard_label,
            "ns_type": ns_type,
            "cities": cities or [],
            "stations": stations or [],
            "station_type": station_type,
            "station_type_metadata": station_type_metadata,
            "station_codes": station_codes,
            "time_range": f"{start} to {end}",
            "time_type": time_type,
            "area_type": 0,
            "plan_type": plan_type,
            "data_source": data_source,
            "sand_type": sand_type,
            "revise_type": revise_type,
            "is_check_valid": is_check_valid,
            "pollutant_codes": effective_pollutants,
            "total_records": len(records),
            "field_descriptions": get_standard_report_field_descriptions("station"),
            "request_payload": payload,
        }
        if unresolved_inputs:
            metadata["unresolved_stations_or_cities"] = unresolved_inputs
        result: Dict[str, Any] = {
            # 审计 P7：部分站点/城市未匹配编码 → partial 并点名未查询对象。
            # 规范（§2 边界表）：已解析对象零行 + 部分对象未解析 → partial，不是 empty
            "status": "partial" if unresolved_inputs else ("success" if records else "empty"),
            "success": True,
            "data": records[:24],
            "result": records,
            "metadata": metadata,
            "summary": (
                f"{standard_label}站点统计报表接口查询完成，{start} 至 {end}，返回 {len(records)} 条记录"
                + (
                    f"；{', '.join(unresolved_inputs)} 未匹配到站点编码，未查询"
                    if unresolved_inputs else ""
                )
            ),
        }

        checked = check_report(result, records, station_codes, area="station",
                               fields=effective_pollutants, revise_type=revise_type)
        grouped = _records_by_station(checked)
        reporting_records = build_station_reporting_records(checked, _station_name_from_record)
        result["data"] = reporting_records
        result.pop("result", None)
        report_file_path = save_report_data_package(
            context=context,
            tool_name=tool_name,
            query={
                "cities": cities or [],
                "stations": stations or [],
                "start_time": start,
                "end_time": end,
                "station_type": station_type,
                "station_codes": station_codes,
                "ns_type": ns_type,
                "time_type": time_type,
                "pollutant_codes": effective_pollutants,
                "plan_type": plan_type,
                "data_source": data_source,
                "sand_type": sand_type,
                "revise_type": revise_type,
                "is_check_valid": is_check_valid,
            },
            result=result,
            metadata=metadata,
            primary_view_name="stations",
            primary_name_field="station",
            primary_stats=grouped,
            extra_views={"reporting": reporting_records, "raw": records, "result": records},
            package_kind="station_standard_report_api",
        )
        if report_file_path:
            metadata["report_file_path"] = report_file_path
            metadata["result_externalized"] = True
            metadata["default_view"] = "reporting"
            preview = reporting_records[:5]
            # 审计 P6：总量、样本量与资源引用三要素齐备，preview_records 不冒充总数
            metadata["sample_count"] = len(preview)
            metadata["reporting_row_count"] = len(reporting_records)
            result["report_file_path"] = report_file_path
            result["data"] = preview
            result.pop("result", None)
            result["summary"] += (
                f" | 完整接口报表已保存为 report_file_path: {report_file_path}"
                f"（报告口径共 {len(reporting_records)} 行，data 为前 {len(preview)} 行预览）"
            )
        return result
    except Exception as exc:
        logger.error("query_station_standard_report_failed", error=str(exc), error_type=type(exc).__name__)
        return {
            "status": "failed",
            "success": False,
            "data": None,
            "metadata": {"tool_name": tool_name, "error": sanitize_error_text(exc), "request_payload": payload},
            "summary": f"站点统计报表接口查询失败：{sanitize_error_text(exc)}",
        }


def execute_query_station_standard_yoy_report(
    *,
    cities: Optional[List[str]] = None,
    stations: Optional[List[str]] = None,
    time_point: List[str],
    contrast_time: List[str],
    station_type: Optional[str] = "国控",
    ns_type: int = 2,
    time_type: int = 8,
    pollutant_codes: Optional[List[str]] = None,
    plan_type: int = 0,
    data_source: int = 1,
    sand_type: int = 1,
    revise_type: int = 0,
    is_check_valid: bool = False,
    report_rank_type: int = 0,
    skip_count: int = 0,
    max_result_count: int = 200,
    context: Optional[ExecutionContext] = None,
) -> Dict[str, Any]:
    """查询站点同比/环比统计报表。ns_type: 2=新国标，1=旧国标。"""
    tool_name = "query_station_standard_yoy_report"
    if ns_type not in (1, 2):
        return {
            "status": "failed",
            "success": False,
            "data": None,
            "metadata": {"tool_name": tool_name, "error": "Invalid ns_type"},
            "summary": "ns_type 参数错误：1=旧国标，2=新国标",
        }
    if len(time_point) != 2 or len(contrast_time) != 2:
        return {
            "status": "failed",
            "success": False,
            "data": None,
            "metadata": {"tool_name": tool_name, "error": "Invalid time ranges"},
            "summary": "time_point 和 contrast_time 都必须是两个时间组成的数组",
        }

    station_codes, station_type_metadata, code_error, unresolved_inputs = _build_station_codes(
        cities=cities,
        stations=stations,
        station_type=station_type if cities else None,
        tool_name=tool_name,
    )
    if code_error:
        return code_error

    current_range = [
        _normalize_datetime(time_point[0]),
        _normalize_datetime(time_point[1], end_of_day=True),
    ]
    comparison_range = [
        _normalize_datetime(contrast_time[0]),
        _normalize_datetime(contrast_time[1], end_of_day=True),
    ]
    if type(report_rank_type) is not int or report_rank_type not in (0, 1):
        return {"status": "failed", "success": False, "data": None,
                "metadata": {"error": "invalid_report_rank_type"},
                "summary": "report_rank_type 仅支持 0 本期值排名或 1 变化排名，未执行查询"}
    effective_pollutants = _normalize_pollutant_codes(pollutant_codes)
    payload: Dict[str, Any] = {
        "TimeType": time_type,
        "AreaType": 0,
        "TimePoint": current_range,
        "ContrastTime": comparison_range,
        "StationCode": station_codes,
        "planType": plan_type,
        "dataSource": data_source,
        "sandType": sand_type,
        "ReviseType": revise_type,
        "IsCheckValid": is_check_valid,
        "ReportRankType": report_rank_type,
        "nsType": ns_type,
    }
    if effective_pollutants:
        payload["PollutantCode"] = projection(effective_pollutants, True, "station")

    try:
        if type(is_check_valid) is not bool:
            raise ValueError("is_check_valid 需要布尔值")
        if type(revise_type) is not int or revise_type not in (0, 1):
            raise ValueError("revise_type 只支持 0 或 1")
        if payload["TimePoint"][0] > payload["TimePoint"][1]:
            raise ValueError("本期开始时间晚于结束时间")
        contrast = payload.get("ContrastTime") or payload.get("contrastTime")
        if contrast and contrast[0] > contrast[1]:
            raise ValueError("对比期开始时间晚于结束时间")
        api_client = get_gd_suncere_api_client()
        response = api_client._make_request(
            "/api/airprovinceproduct/dataanalysis/ReportDataQuery/GetReportForRangeCompareListFilterAsync",
            payload,
            method="POST",
            timeout=60,
        )
        if response.get("success") is not True:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {
                    "tool_name": tool_name,
                    "api_state": response.get("state"),
                    "api_msg": response.get("msg"),
                    "request_payload": payload,
                },
                "summary": f"站点同比统计报表接口查询失败：{response.get('msg') or '未知错误'}",
            }

        records = _extract_report_records(response.get("result"))
        standard_label = "新国标" if ns_type == 2 else "旧国标"
        metadata = {
            "schema_version": "v2.0",
            "tool_name": tool_name,
            "standard": standard_label,
            "ns_type": ns_type,
            "cities": cities or [],
            "stations": stations or [],
            "station_type": station_type,
            "station_type_metadata": station_type_metadata,
            "station_codes": station_codes,
            "time_point": current_range,
            "contrast_time": comparison_range,
            "time_type": time_type,
            "area_type": 0,
            "plan_type": plan_type,
            "data_source": data_source,
            "sand_type": sand_type,
            "revise_type": revise_type,
            "is_check_valid": is_check_valid,
            "report_rank_type": report_rank_type,
            "pollutant_codes": effective_pollutants,
            "total_records": len(records),
            "field_descriptions": get_standard_report_field_descriptions("station", comparative=True),
            "request_payload": payload,
        }
        if unresolved_inputs:
            metadata["unresolved_stations_or_cities"] = unresolved_inputs
        result: Dict[str, Any] = {
            # 规范（§2 边界表）：已解析对象零行 + 部分对象未解析 → partial，不是 empty
            "status": "partial" if unresolved_inputs else ("success" if records else "empty"),
            "success": True,
            "data": records[:24],
            "result": records,
            "metadata": metadata,
            "summary": (
                f"{standard_label}站点同比统计报表接口查询完成，"
                f"{current_range[0]} 至 {current_range[1]} 对比 "
                f"{comparison_range[0]} 至 {comparison_range[1]}，返回 {len(records)} 条记录"
                + (
                    f"；{', '.join(unresolved_inputs)} 未匹配到站点编码，未查询"
                    if unresolved_inputs else ""
                )
            ),
        }

        checked = check_report(result, records, station_codes, area="station",
                               fields=effective_pollutants, revise_type=revise_type, compare=True, rank_type=report_rank_type)
        grouped = _records_by_station(checked)
        reporting_records = build_station_reporting_records(checked, _station_name_from_record)
        result["data"] = reporting_records
        result.pop("result", None)
        report_file_path = save_report_data_package(
            context=context,
            tool_name=tool_name,
            query={
                "cities": cities or [],
                "stations": stations or [],
                "time_point": current_range,
                "contrast_time": comparison_range,
                "station_type": station_type,
                "station_codes": station_codes,
                "ns_type": ns_type,
                "time_type": time_type,
                "pollutant_codes": effective_pollutants,
                "plan_type": plan_type,
                "data_source": data_source,
                "sand_type": sand_type,
                "revise_type": revise_type,
                "is_check_valid": is_check_valid,
            },
            result=result,
            metadata=metadata,
            primary_view_name="stations",
            primary_name_field="station",
            primary_stats=grouped,
            extra_views={"reporting": reporting_records, "raw": records, "result": records},
            package_kind="station_standard_yoy_report_api",
        )
        if report_file_path:
            metadata["report_file_path"] = report_file_path
            metadata["result_externalized"] = True
            metadata["default_view"] = "reporting"
            preview = reporting_records[:5]
            # 审计 P6：总量、样本量与资源引用三要素齐备，preview_records 不冒充总数
            metadata["sample_count"] = len(preview)
            metadata["reporting_row_count"] = len(reporting_records)
            result["report_file_path"] = report_file_path
            result["data"] = preview
            result.pop("result", None)
            result["summary"] += (
                f" | 完整接口报表已保存为 report_file_path: {report_file_path}"
                f"（报告口径共 {len(reporting_records)} 行，data 为前 {len(preview)} 行预览）"
            )
        return result
    except Exception as exc:
        logger.error("query_station_standard_yoy_report_failed", error=str(exc), error_type=type(exc).__name__)
        return {
            "status": "failed",
            "success": False,
            "data": None,
            "metadata": {"tool_name": tool_name, "error": sanitize_error_text(exc), "request_payload": payload},
            "summary": f"站点同比统计报表接口查询失败：{sanitize_error_text(exc)}",
        }


class QueryStationStandardReportTool(LLMTool):
    """站点新旧国标统计报表接口查询工具。"""

    def __init__(self):
        function_schema = {
            "name": "query_station_standard_report",
            "description": (
                "【第一优先级】查询广东省站点统计报表接口，直接使用联网接口返回的新/旧国标统计结果，"
                "不进行本地日报重算。用于站点综合指数、达标/超标天数、污染物统计浓度、首要污染物、排名等统计报表。"
                "ns_type=2 表示新国标；ns_type=1 表示旧国标。"
                "cities 支持城市名或带“市”后缀的城市名，会按 station_type 自动映射为下辖站点编码，默认国控；"
                "stations 支持站点名称或站点编码。工具返回默认使用 reporting 报告口径视图，"
                "其中 PM2.5 已按信息公开规范取 pM2_5_Decimal 并保留1位小数；"
                "只有需要追溯原始接口字段时才读取 raw/result 视图。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "is_check_valid": {"type": "boolean", "default": False,
                        "description": "请求平台执行有效性检查。正式评价请按业务要求明确指定，默认沿用接口关闭值。"},
                    "cities": {"type": "array", "items": {"type": "string"}, "description": "城市列表，如 ['广州'] 或 ['广州市']；工具会自动映射为该城市下辖站点编码"},
                    "stations": {"type": "array", "items": {"type": "string"}, "description": "站点名称或站点编码列表，如 ['麓湖'] 或 ['1001A']"},
                    "station_type": {"type": "string", "description": "站点类型，仅 cities 时生效，用于筛选下辖站点；默认国控，常用值：国控、省控、市控"},
                    "start_time": {"type": "string", "description": "开始时间，支持 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS"},
                    "end_time": {"type": "string", "description": "结束时间，支持 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS"},
                    "ns_type": {"type": "integer", "description": "2=新国标，1=旧国标", "enum": [1, 2]},
                    "data_source": {"type": "integer", "description": "0原始实况，1审核实况，2原始标况，3审核标况；默认1", "enum": [0, 1, 2, 3]},
                },
                "required": [],
            },
        }
        super().__init__(
            name="query_station_standard_report",
            description="Query Guangdong station standard statistical report via Suncere API",
            summary="广东站点口径统计报表（新/旧国标）。",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True,
        )

    async def execute(self, context: ExecutionContext, **kwargs) -> Dict[str, Any]:
        start_time = kwargs.get("start_time") or kwargs.get("start_date")
        end_time = kwargs.get("end_time") or kwargs.get("end_date")
        if not start_time or not end_time:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": "query_station_standard_report", "error": "Missing time range"},
                "summary": "缺少必需参数：start_time/end_time",
            }
        if not kwargs.get("cities") and not kwargs.get("stations"):
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": "query_station_standard_report", "error": "Missing cities or stations"},
                "summary": "必须提供 cities 或 stations。为避免数据量过大，不支持默认全省站点查询。",
            }
        try:
            datetime.strptime(_normalize_datetime(start_time), "%Y-%m-%d %H:%M:%S")
            datetime.strptime(_normalize_datetime(end_time, end_of_day=True), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": "query_station_standard_report", "error": "Invalid datetime format"},
                "summary": "时间格式错误，期望 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS",
            }

        # 内部走 suncere 同步 requests（timeout=60），放线程池避免阻塞事件循环。
        return await asyncio.to_thread(
            execute_query_station_standard_report,
            cities=kwargs.get("cities"),
            stations=kwargs.get("stations"),
            start_time=start_time,
            end_time=end_time,
            station_type=kwargs.get("station_type", "国控"),
            ns_type=_resolve_ns_type(kwargs),
            time_type=int(kwargs.get("time_type", 8)),
            pollutant_codes=kwargs.get("pollutant_codes"),
            plan_type=int(kwargs.get("plan_type", 0)),
            data_source=int(kwargs.get("data_source", 1)),
            sand_type=int(kwargs.get("sand_type", 1)),
            revise_type=int(kwargs.get("revise_type", 0)),
            is_check_valid=kwargs.get("is_check_valid", False),
            skip_count=int(kwargs.get("skip_count", 0)),
            max_result_count=int(kwargs.get("max_result_count", 200)),
            context=context,
        )


class QueryStationStandardYoyReportTool(LLMTool):
    """站点新旧国标同比/环比统计报表接口查询工具。"""

    def __init__(self):
        function_schema = {
            "name": "query_station_standard_yoy_report",
            "description": (
                "【第一优先级】查询广东省站点同比/环比统计报表接口，直接调用联网接口返回当前值、对比值、增幅和排名等字段。"
                "不再本地计算站点新/旧国标双时段统计报表。ns_type=2 表示新国标；"
                "ns_type=1 表示旧国标。cities 支持城市名或带“市”后缀的城市名，会按 station_type 自动映射为下辖站点编码，默认国控；"
                "stations 支持站点名称或站点编码。适用于站点同比、环比、变化率、改善/恶化分析。"
                "工具返回默认使用 reporting 报告口径视图，"
                "其中 PM2.5 已按信息公开规范取 pM2_5_Decimal 并保留1位小数；"
                "只有需要追溯原始接口字段时才读取 raw/result 视图。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "is_check_valid": {"type": "boolean", "default": False,
                        "description": "请求平台执行有效性检查。正式评价请按业务要求明确指定，默认沿用接口关闭值。"},
                    "report_rank_type": {"type": "integer", "enum": [0, 1], "default": 0,
                        "description": "0按本期值排名，1按变化排名。PM2.5变化排名用修约浓度，区别于小数均值改善率。"},

                    "cities": {"type": "array", "items": {"type": "string"}, "description": "城市列表，如 ['广州'] 或 ['广州市']；工具会自动映射为该城市下辖站点编码"},
                    "stations": {"type": "array", "items": {"type": "string"}, "description": "站点名称或站点编码列表，如 ['麓湖'] 或 ['1001A']"},
                    "station_type": {"type": "string", "description": "站点类型，仅 cities 时生效，用于筛选下辖站点；默认国控，常用值：国控、省控、市控"},
                    "time_point": {"type": "array", "items": {"type": "string"}, "description": "当前时间范围，如 ['2026-05-08 00:00:00','2026-05-14 00:00:00']"},
                    "contrast_time": {"type": "array", "items": {"type": "string"}, "description": "对比时间范围，如 ['2025-05-08 00:00:00','2025-05-14 00:00:00']"},
                    "ns_type": {"type": "integer", "description": "2=新国标，1=旧国标", "enum": [1, 2]},
                    "data_source": {"type": "integer", "description": "0原始实况，1审核实况，2原始标况，3审核标况；默认1", "enum": [0, 1, 2, 3]},
                },
                "required": [],
            },
        }
        super().__init__(
            name="query_station_standard_yoy_report",
            description="Query Guangdong station standard YoY comparative report via Suncere API",
            summary="广东站点口径同比/环比报表。",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True,
        )

    async def execute(self, context: ExecutionContext, **kwargs) -> Dict[str, Any]:
        time_point = kwargs.get("time_point")
        contrast_time = kwargs.get("contrast_time")
        if not time_point:
            query_period = kwargs.get("query_period") or {}
            if query_period.get("start_date") and query_period.get("end_date"):
                time_point = [query_period["start_date"], query_period["end_date"]]
        if not contrast_time:
            comparison_period = kwargs.get("comparison_period") or {}
            if comparison_period.get("start_date") and comparison_period.get("end_date"):
                contrast_time = [comparison_period["start_date"], comparison_period["end_date"]]
        if not isinstance(time_point, list) or not isinstance(contrast_time, list):
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": "query_station_standard_yoy_report", "error": "Missing time ranges"},
                "summary": "缺少必需参数：time_point/contrast_time，或 query_period/comparison_period",
            }
        if not kwargs.get("cities") and not kwargs.get("stations"):
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": "query_station_standard_yoy_report", "error": "Missing cities or stations"},
                "summary": "必须提供 cities 或 stations。为避免数据量过大，不支持默认全省站点查询。",
            }
        try:
            for value, end_of_day in [
                (time_point[0], False),
                (time_point[1], True),
                (contrast_time[0], False),
                (contrast_time[1], True),
            ]:
                datetime.strptime(_normalize_datetime(value, end_of_day=end_of_day), "%Y-%m-%d %H:%M:%S")
        except (IndexError, ValueError):
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": "query_station_standard_yoy_report", "error": "Invalid datetime format"},
                "summary": "时间格式错误，期望 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS，且每个时间范围包含起止两个值",
            }

        # 内部走 suncere 同步 requests（timeout=60），放线程池避免阻塞事件循环。
        return await asyncio.to_thread(
            execute_query_station_standard_yoy_report,
            cities=kwargs.get("cities"),
            stations=kwargs.get("stations"),
            time_point=time_point,
            contrast_time=contrast_time,
            station_type=kwargs.get("station_type", "国控"),
            ns_type=_resolve_ns_type(kwargs),
            time_type=int(kwargs.get("time_type", 8)),
            pollutant_codes=kwargs.get("pollutant_codes"),
            plan_type=int(kwargs.get("plan_type", 0)),
            data_source=int(kwargs.get("data_source", 1)),
            sand_type=int(kwargs.get("sand_type", 1)),
            revise_type=int(kwargs.get("revise_type", 0)),
            is_check_valid=kwargs.get("is_check_valid", False),
            report_rank_type=kwargs.get("report_rank_type", 0),
            skip_count=int(kwargs.get("skip_count", 0)),
            max_result_count=int(kwargs.get("max_result_count", 200)),
            context=context,
        )

"""
旧标准统计报表查询工具

基于 HJ 633-2013 旧标准的空气质量统计报表查询工具

【核心功能】
- 旧标准综合指数计算（所有污染物权重均为1）
- 超标天数和达标率统计
- 六参数统计浓度（SO2_P98, NO2_P98, PM10_P95, PM2_5_P95, CO_P95, O3_8h_P90）
- 首要污染物分析

【旧标准特点】
- PM2.5断点：IAQI=100时75μg/m³（新标准60）
- PM10断点：IAQI=100时150μg/m³（新标准120）
- 超标判断：基于单项质量指数 > 1

【返回数据说明】
- result字段：统计汇总结果（综合指数、超标天数、首要污染物比例等）
- report_file_path字段：包含 cities/regions/province/result 结构化视图的完整统计报表包
- 本工具不保存日报明细；如需日数据，请调用城市日数据查询工具
"""

import asyncio
from datetime import datetime, timedelta
from typing import Dict, List, Tuple, Optional, Any
import re
import structlog

from app.tools.base import LLMTool, ToolCategory
from app.agent.context.execution_context import ExecutionContext
from app.utils.data_standardizer import DataStandardizer
from app.tools.query.query_gd_suncere.tool import (
    QueryGDSuncereDataTool,
    OLD_STANDARD_LIMITS,
    ANNUAL_STANDARD_LIMITS_OLD,
    WEIGHTS,
    IAQI_BREAKPOINTS_OLD,
    calculate_iaqi,
    safe_round,
    apply_rounding,
    format_pollutant_value
)
from app.services.gd_suncere_api_client import get_gd_suncere_api_client
from app.tools.guangdong.query_result_status import sanitize_error_text
from app.tools.query.report_data_package import (
    attach_report_data_id,
    save_report_data_package,
    stats_dict_to_view_rows,
)
from app.tools.guangdong.new_standard_report.tool import (
    calculate_date_segments,
    query_day_data_by_segment,
)

logger = structlog.get_logger()


# =============================================================================
# 广东省区域划分
# =============================================================================

GUANGDONG_REGIONS = {
    # 珠三角（9市）
    "珠三角": ["广州", "深圳", "珠海", "佛山", "惠州", "东莞", "中山", "江门", "肇庆"],
    # 粤东（4市）
    "粤东": ["汕头", "汕尾", "潮州", "揭阳"],
    # 粤西（3市）
    "粤西": ["湛江", "茂名", "阳江"],
    # 粤北（5市）
    "粤北": ["韶关", "河源", "梅州", "清远", "云浮"],
}

# 非珠三角 = 粤东 + 粤西 + 粤北
GUANGDONG_REGIONS["非珠三角"] = (
    GUANGDONG_REGIONS["粤东"] +
    GUANGDONG_REGIONS["粤西"] +
    GUANGDONG_REGIONS["粤北"]
)
GUANGDONG_REGIONS["粤东西北"] = GUANGDONG_REGIONS["非珠三角"]
GUANGDONG_REGIONS["全省"] = (
    GUANGDONG_REGIONS["珠三角"] +
    GUANGDONG_REGIONS["非珠三角"]
)
GUANGDONG_REGIONS["广东省"] = GUANGDONG_REGIONS["全省"]

# 城市到区域的反向映射（用于快速查找）
CITY_TO_REGION = {}
for region, cities in GUANGDONG_REGIONS.items():
    for city in cities:
        if city not in CITY_TO_REGION:
            CITY_TO_REGION[city] = []
        CITY_TO_REGION[city].append(region)


def expand_region_city_names(cities: List[str]) -> List[str]:
    """展开统计报表支持的区域别名，并按首次出现顺序去重。"""
    expanded = []
    seen = set()

    for item in cities:
        name = str(item).strip()
        region_cities = GUANGDONG_REGIONS.get(name)
        candidates = region_cities if region_cities is not None else [name]
        for city in candidates:
            if city not in seen:
                seen.add(city)
                expanded.append(city)

    return expanded


def parse_primary_pollutants(primary: Any) -> List[str]:
    """解析首要污染物字符串，支持双/多首要污染物的常见分隔写法。"""
    if not primary:
        return []

    aliases = {
        "PM2.5": "PM2_5",
        "PM2_5": "PM2_5",
        "PM25": "PM2_5",
        "PM10": "PM10",
        "SO2": "SO2",
        "NO2": "NO2",
        "CO": "CO",
        "O3": "O3_8h",
        "O3_8H": "O3_8h",
        "O3-8H": "O3_8h",
        "O3_8": "O3_8h",
        "臭氧": "O3_8h",
        "二氧化氮": "NO2",
        "二氧化硫": "SO2",
        "一氧化碳": "CO",
    }
    valid_pollutants = {"PM2_5", "PM10", "SO2", "NO2", "CO", "O3_8h"}

    normalized = str(primary).strip()
    if not normalized or normalized in {"-", "无", "None", "null"}:
        return []

    parts = re.split(r"[，,、；;/|]+|和|及|与|\s+", normalized)
    pollutants = []
    seen = set()
    for part in parts:
        token = part.strip()
        if not token:
            continue

        token_key = token.upper().replace(" ", "")
        token_key = token_key.replace("PM2.5", "PM2_5")
        pollutant = aliases.get(token) or aliases.get(token_key)

        if pollutant in valid_pollutants and pollutant not in seen:
            pollutants.append(pollutant)
            seen.add(pollutant)

    return pollutants


# =============================================================================
# 主函数
# =============================================================================

async def execute_query_old_standard_report(
    cities: List[str],
    start_date: str,
    end_date: str,
    sand_type: Optional[int] = 1,
    enable_sand_deduction: Optional[bool] = None,
    use_new_composite_algorithm: bool = False,
    context: Optional[ExecutionContext] = None
) -> Dict[str, Any]:
    """
    执行旧标准统计报表查询

    Args:
        cities: 城市列表
        start_date: 开始日期 (YYYY-MM-DD)
        end_date: 结束日期 (YYYY-MM-DD)
        sand_type: 接口扣沙类型（0不扣沙，1扣沙；默认1扣沙）
        enable_sand_deduction: 已废弃；扣沙由接口 sand_type 参数处理
        use_new_composite_algorithm: 是否使用新综合指数算法（默认False，使用旧算法）
            - False（默认）: 旧综合指数算法（所有污染物权重均为1）
            - True: 新综合指数算法（PM2.5权重3，NO2权重2，O3权重2，其他权重1）
        context: 执行上下文（可选）

    Returns:
        旧标准统计报表结果（UDF v2.0格式）
    """
    requested_cities = list(cities)
    cities = expand_region_city_names(cities)

    # 初始化
    if not context:
        return {
            "status": "failed",
            "success": False,
            "error": "缺少ExecutionContext参数",
            "data": None,
            "metadata": {},
            "summary": "缺少ExecutionContext参数"
        }

    logger.info(
        "old_standard_report_query_start",
        requested_cities=requested_cities,
        cities=cities,
        start_date=start_date,
        end_date=end_date,
        sand_type=sand_type,
        session_id=getattr(context, 'session_id', 'unknown')
    )

    try:
        # 步骤1: 直接查询接口日数据用于统计计算；不通过日数据工具保存/回读 data_id。
        api_client = get_gd_suncere_api_client()
        city_codes = []
        for city in cities:
            code = QueryGDSuncereDataTool.get_city_code(city)
            if code:
                city_codes.append(code)
            else:
                logger.warning("city_code_not_found", city=city)

        if not city_codes:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {
                    "schema_version": "v2.0",
                    "tool_name": "query_old_standard_report",
                    "error": "No valid city codes found"
                },
                "summary": "未找到有效的城市编码"
            }

        segments = calculate_date_segments(start_date, end_date)
        query_tasks = [
            query_day_data_by_segment(
                api_client,
                city_codes,
                seg_start,
                seg_end,
                data_type,
                sand_type=sand_type,
            )
            for seg_start, seg_end, data_type in segments
        ]

        all_daily_records = []
        # 规范（query-tool-development §2）：分段失败是"部分范围失败"，必须点名，
        # 不得吞成零行；全部分段失败是 failed
        failed_segments = []
        segment_results = await asyncio.gather(*query_tasks, return_exceptions=True)

        for i, result in enumerate(segment_results):
            if isinstance(result, Exception):
                logger.error(
                    "old_standard_segment_query_error",
                    segment=segments[i],
                    error=str(result),
                )
                failed_segments.append({
                    "date_range": f"{segments[i][0]} 至 {segments[i][1]}",
                    "error": sanitize_error_text(result),
                })
                continue

            all_daily_records.extend(result)

        failed_ranges = "、".join(item["date_range"] for item in failed_segments)
        if failed_segments and len(failed_segments) == len(segments):
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {
                    "cities": cities,
                    "date_range": f"{start_date} 至 {end_date}",
                    "failed_segments": failed_segments,
                    "schema_version": "v2.0",
                },
                "summary": (
                    f"旧标准统计报表查询失败：{len(failed_segments)} 个时间段全部查询失败"
                    f"（{failed_segments[0]['error']}），本次无法确认是否有记录"
                ),
            }

        logger.info(
            "old_standard_daily_data_collected",
            segments_count=len(segments),
            total_records=len(all_daily_records),
        )

        failed_note = (
            f"；另有 {len(failed_segments)} 个时间段查询失败，这些时段是否有记录未知：{failed_ranges}"
            if failed_segments else ""
        )
        if not all_daily_records:
            return {
                "status": "partial" if failed_segments else "empty",
                "success": True,
                "data": [],
                "metadata": {
                    "cities": cities,
                    "date_range": f"{start_date} to {end_date}",
                    "total_records": 0,
                    "failed_segments": failed_segments,
                    "schema_version": "v2.0"
                },
                "summary": (
                    f"已查询 {', '.join(cities)} {start_date} 至 {end_date} 的旧标准日数据，匹配 0 条"
                    + failed_note
                ),
            }

        # 步骤3: 标准化数据
        data_standardizer = DataStandardizer()
        standardized_data = []
        for record in all_daily_records:
            try:
                standardized = data_standardizer.standardize(record)
                standardized_data.append(standardized)
            except Exception as e:
                logger.warning("data_standardization_failed", record=record, error=str(e))
                standardized_data.append(record)

        # 步骤5: 重新计算旧标准 AQI、IAQI、首要污染物
        for record in standardized_data:
            measurements = record.get("measurements", {})
            original_primary_pollutants = parse_primary_pollutants(record.get("primary_pollutant", ""))

            # 提取浓度值
            def safe_float(value, default=0.0):
                if value is None or value == '' or value == '-':
                    return default
                try:
                    return float(value)
                except (TypeError, ValueError):
                    return default

            pm25_raw = safe_float(measurements.get("PM2_5") or measurements.get("pm2_5"))
            pm10_raw = safe_float(measurements.get("PM10") or measurements.get("pm10"))

            so2_raw = safe_float(measurements.get("SO2") or measurements.get("so2"))
            no2_raw = safe_float(measurements.get("NO2") or measurements.get("no2"))
            co_raw = safe_float(measurements.get("CO") or measurements.get("co"))
            o3_8h_raw = safe_float(measurements.get("O3_8h") or measurements.get("o3_8h"))

            # 按原始监测数据规则修约
            pm25 = apply_rounding(pm25_raw, 'PM2_5', 'raw_data')
            pm10 = apply_rounding(pm10_raw, 'PM10', 'raw_data')
            so2 = apply_rounding(so2_raw, 'SO2', 'raw_data')
            no2 = apply_rounding(no2_raw, 'NO2', 'raw_data')
            co = apply_rounding(co_raw, 'CO', 'raw_data')
            o3_8h = apply_rounding(o3_8h_raw, 'O3_8h', 'raw_data')

            # 计算旧标准IAQI并向上进位取整数
            import math
            pm25_iaqi_old = math.ceil(calculate_iaqi(pm25, 'PM2_5', 'old'))
            pm10_iaqi_old = math.ceil(calculate_iaqi(pm10, 'PM10', 'old'))
            so2_iaqi_old = math.ceil(calculate_iaqi(so2, 'SO2', 'old'))
            no2_iaqi_old = math.ceil(calculate_iaqi(no2, 'NO2', 'old'))
            co_iaqi_old = math.ceil(calculate_iaqi(co, 'CO', 'old'))
            o3_8h_iaqi_old = math.ceil(calculate_iaqi(o3_8h, 'O3_8h', 'old'))

            aqi_old = math.ceil(max(pm25_iaqi_old, pm10_iaqi_old, so2_iaqi_old,
                                   no2_iaqi_old, co_iaqi_old, o3_8h_iaqi_old))

            # 更新measurements中的IAQI（覆盖原始值）
            if isinstance(record.get("measurements"), dict):
                record["measurements"]["IAQI_PM2_5"] = pm25_iaqi_old
                record["measurements"]["IAQI_PM10"] = pm10_iaqi_old
                record["measurements"]["IAQI_SO2"] = so2_iaqi_old
                record["measurements"]["IAQI_NO2"] = no2_iaqi_old
                record["measurements"]["IAQI_CO"] = co_iaqi_old
                record["measurements"]["IAQI_O3_8h"] = o3_8h_iaqi_old

            record["AQI"] = aqi_old
            if "aqi" in record:
                record["aqi"] = aqi_old

            # 计算旧标准首要污染物
            pollutants_with_iaqi_old = {
                'PM2_5': pm25_iaqi_old, 'PM10': pm10_iaqi_old, 'SO2': so2_iaqi_old,
                'NO2': no2_iaqi_old, 'CO': co_iaqi_old, 'O3_8h': o3_8h_iaqi_old
            }

            primary_pollutants_this_day = []
            if aqi_old > 50:
                for pollutant, iaqi in pollutants_with_iaqi_old.items():
                    # 使用向上取整后的IAQI进行比较
                    if iaqi == aqi_old:
                        primary_pollutants_this_day.append(pollutant)

            use_api_primary_pollutants = len(original_primary_pollutants) > 1
            if use_api_primary_pollutants:
                record["primary_pollutant"] = ",".join(original_primary_pollutants)
                record["primary_pollutant_calc_old"] = ",".join(primary_pollutants_this_day) if primary_pollutants_this_day else None
            elif primary_pollutants_this_day:
                record["primary_pollutant"] = ",".join(primary_pollutants_this_day)
            else:
                record["primary_pollutant"] = None

            # 单项质量指数（新增字段，标识旧标准）
            pm25_index_old = safe_round(pm25 / OLD_STANDARD_LIMITS['PM2_5'], 3) if pm25 > 0 else 0
            pm10_index_old = safe_round(pm10 / OLD_STANDARD_LIMITS['PM10'], 3) if pm10 > 0 else 0
            so2_index_old = safe_round(so2 / OLD_STANDARD_LIMITS['SO2'], 3) if so2 > 0 else 0
            no2_index_old = safe_round(no2 / OLD_STANDARD_LIMITS['NO2'], 3) if no2 > 0 else 0
            co_index_old = safe_round(co / OLD_STANDARD_LIMITS['CO'], 3) if co > 0 else 0
            o3_8h_index_old = safe_round(o3_8h / OLD_STANDARD_LIMITS['O3_8h'], 3) if o3_8h > 0 else 0

            record["single_index_PM2_5_old"] = pm25_index_old
            record["single_index_PM10_old"] = pm10_index_old
            record["single_index_SO2_old"] = so2_index_old
            record["single_index_NO2_old"] = no2_index_old
            record["single_index_CO_old"] = co_index_old
            record["single_index_O3_8h_old"] = o3_8h_index_old

        # 步骤6: 按城市分组并计算旧标准统计
        from collections import defaultdict

        daily_data_by_city = defaultdict(list)
        for record in standardized_data:
            city_name = (
                record.get("city", "") or
                record.get("city_name", "") or
                record.get("cityName", "") or
                record.get("name", "")
            )
            if city_name:
                daily_data_by_city[city_name].append(record)

        # 容错：如果没有城市字段，使用查询参数
        if not daily_data_by_city and len(cities) == 1:
            daily_data_by_city[cities[0]] = standardized_data

        # 计算各城市的旧标准统计
        city_stats = {}

        for city, city_daily_records in daily_data_by_city.items():
            logger.info("calculating_old_standard_stats_for_city", city=city, day_count=len(city_daily_records))

            # 计算旧标准统计
            city_stat = calculate_old_standard_city_stats(
                city_daily_records, city,
                use_new_composite_algorithm=use_new_composite_algorithm
            )
            city_stats[city] = city_stat

        # 计算各区域汇总统计（多城市查询时）
        regional_stats = None
        province_wide_stats = None
        if len(cities) > 1:
            # 计算各区域汇总统计（珠三角、粤东、粤西、粤北、非珠三角、全省）
            regional_stats = calculate_regional_stats(city_stats)
            province_wide_stats = regional_stats.get("全省") if regional_stats else None

        # 步骤7: 统计报表工具只保存汇总报表包 report_data_id；如需日报明细，调用城市日数据工具。

        # 步骤8: 构建返回结果
        total_days = (datetime.strptime(end_date, "%Y-%m-%d") - datetime.strptime(start_date, "%Y-%m-%d")).days + 1

        # 综合指数算法说明
        composite_algorithm_desc = "新综合指数算法（PM2.5权重3，NO2权重2，O3权重2）" if use_new_composite_algorithm else "旧综合指数算法（所有权重均为1）"

        # 统计结果放在 result 字段；日报明细由专用日数据工具查询。
        if len(cities) == 1 and city_stats:
            city_name = list(city_stats.keys())[0]
            result_summary_data = city_stats[city_name]
            result_summary = f"旧标准统计报表查询完成（{composite_algorithm_desc}），{city_name} {start_date} 至 {end_date}（数据为审核实况，最近的3天自动使用原始数据） | 统计汇总指标已完整展示在 result 字段中"
        else:
            result_summary_data = city_stats
            result_summary = f"旧标准统计报表查询完成（{composite_algorithm_desc}），共{len(city_stats)}个城市（数据为审核实况，最近的3天自动使用原始数据） | 统计汇总指标已完整展示在 result 字段中"
            # 合并全省和各区域汇总到结果（按顺序：粤东、粤西、粤北、珠三角、非珠三角、全省）
            if regional_stats:
                result_summary_data["regional_stats"] = regional_stats
            if province_wide_stats:
                if "regional_stats" not in result_summary_data:
                    result_summary_data["regional_stats"] = {}
                result_summary_data["regional_stats"]["全省"] = province_wide_stats

        metadata = {
            "tool_name": "query_old_standard_report",
            "cities": cities,
            "requested_cities": requested_cities,
            "date_range": f"{start_date} to {end_date}",
            "schema_version": "v2.0",
            "total_days": total_days,
            "standard": "HJ 633-2013",  # 标识旧标准
            "composite_algorithm": "new" if use_new_composite_algorithm else "old",  # 综合指数算法标识
            "sand_type": sand_type
        }

        if failed_segments:
            result_summary += failed_note
            metadata["failed_segments"] = failed_segments
        result = {
            "status": "partial" if failed_segments else "success",
            "success": True,
            "data": None,
            "metadata": metadata,
            "summary": result_summary,
            "result": result_summary_data
        }

        report_data_id = save_report_data_package(
            context=context,
            tool_name="query_old_standard_report",
            query={
                "cities": cities,
                "requested_cities": requested_cities,
                "start_date": start_date,
                "end_date": end_date,
                "sand_type": sand_type,
                "use_new_composite_algorithm": use_new_composite_algorithm,
            },
            result=result,
            metadata=metadata,
            primary_view_name="cities",
            primary_name_field="city",
            primary_stats=city_stats,
            extra_views={
                "regions": stats_dict_to_view_rows(regional_stats or {}, "region"),
                "province": province_wide_stats or {},
            },
            exclude_primary_keys={"regional_stats", "province_wide"},
            package_kind="old_standard_report",
        )
        return attach_report_data_id(result, report_data_id, summary_label="旧标准统计报表")

    except Exception as e:
        logger.error(
            "old_standard_report_query_failed",
            error=str(e),
            error_type=type(e).__name__,
            exc_info=True
        )
        return QueryGDSuncereDataTool._create_error_response(str(e))


def calculate_old_standard_city_stats(
    daily_records: List[Dict],
    city_name: str,
    use_new_composite_algorithm: bool = False
) -> Dict[str, Any]:
    """
    计算单个城市的旧标准统计指标

    Args:
        daily_records: 日报数据列表（已清洗扣沙日、已标准化、已计算旧标准AQI/IAQI）
        city_name: 城市名称
        use_new_composite_algorithm: 是否使用新综合指数算法（默认False，使用旧算法）
            - False（默认）: 旧综合指数算法（所有污染物权重均为1）
            - True: 新综合指数算法（PM2.5权重3，NO2权重2，O3权重2，其他权重1）

    Returns:
        旧标准统计结果
    """
    if not daily_records:
        return {}

    logger.info("calculating_old_standard_city_stats", city=city_name, day_count=len(daily_records))

    # 初始化统计变量
    total_days = len(daily_records)
    exceed_days = 0
    exceed_details = []
    pm25_sum = 0
    pm10_sum = 0
    pm25_valid_count = 0  # PM2.5有效天数（剔除扣沙日）
    pm10_valid_count = 0  # PM10有效天数（剔除扣沙日）
    so2_sum = 0
    no2_sum = 0
    co_sum = 0
    o3_8h_sum = 0

    # 收集每日浓度值用于计算百分位数
    daily_co_values = []
    daily_o3_8h_values = []
    daily_so2_values = []
    daily_no2_values = []
    daily_pm10_values = []
    daily_pm25_values = []

    # 首要污染物统计
    primary_pollutant_days = {
        'PM2_5': 0, 'PM10': 0, 'SO2': 0, 'NO2': 0, 'CO': 0, 'O3_8h': 0
    }

    # 各污染物超标天数统计
    exceed_days_by_pollutant = {
        'PM2_5': 0, 'PM10': 0, 'SO2': 0, 'NO2': 0, 'CO': 0, 'O3_8h': 0
    }

    # 首要污染物超标天统计（某污染物既是首要污染物又超标）
    primary_pollutant_exceed_days = {
        'PM2_5': 0, 'PM10': 0, 'SO2': 0, 'NO2': 0, 'CO': 0, 'O3_8h': 0
    }

    # 有效天数统计（只要有一项污染物有数据就算有效天）
    valid_days = 0

    for record in daily_records:
        measurements = record.get("measurements", {})

        def safe_float(value, default=0.0):
            if value is None or value == '' or value == '-':
                return default
            try:
                return float(value)
            except (TypeError, ValueError):
                return default

        # 提取浓度值
        pm25_raw = safe_float(measurements.get("PM2_5") or measurements.get("pm2_5"))
        pm10_raw = safe_float(measurements.get("PM10") or measurements.get("pm10"))
        so2_raw = safe_float(measurements.get("SO2") or measurements.get("so2"))
        no2_raw = safe_float(measurements.get("NO2") or measurements.get("no2"))
        co_raw = safe_float(measurements.get("CO") or measurements.get("co"))
        o3_8h_raw = safe_float(measurements.get("O3_8h") or measurements.get("o3_8h"))

        # 按原始监测数据规则修约
        pm25 = apply_rounding(pm25_raw, 'PM2_5', 'raw_data')
        pm10 = apply_rounding(pm10_raw, 'PM10', 'raw_data')
        so2 = apply_rounding(so2_raw, 'SO2', 'raw_data')
        no2 = apply_rounding(no2_raw, 'NO2', 'raw_data')
        co = apply_rounding(co_raw, 'CO', 'raw_data')
        o3_8h = apply_rounding(o3_8h_raw, 'O3_8h', 'raw_data')

        # 累加修约后的浓度值
        if pm25 > 0:
            pm25_sum += pm25
            pm25_valid_count += 1
        if pm10 > 0:
            pm10_sum += pm10
            pm10_valid_count += 1

        # 其他污染物正常累加
        so2_sum += so2
        no2_sum += no2
        co_sum += co
        o3_8h_sum += o3_8h

        # 收集修约后的每日值（用于百分位数计算）
        if co > 0:
            daily_co_values.append(co)
        if o3_8h > 0:
            daily_o3_8h_values.append(o3_8h)
        if so2 > 0:
            daily_so2_values.append(so2)
        if no2 > 0:
            daily_no2_values.append(no2)
        if pm10 > 0:
            daily_pm10_values.append(pm10)
        if pm25 > 0:
            daily_pm25_values.append(pm25)

        # 计算旧标准单项质量指数 Ii = Ci / Si
        pm25_index_old = pm25 / OLD_STANDARD_LIMITS['PM2_5'] if pm25 > 0 else 0
        pm10_index_old = pm10 / OLD_STANDARD_LIMITS['PM10'] if pm10 > 0 else 0
        so2_index_old = so2 / OLD_STANDARD_LIMITS['SO2'] if so2 > 0 else 0
        no2_index_old = no2 / OLD_STANDARD_LIMITS['NO2'] if no2 > 0 else 0
        co_index_old = co / OLD_STANDARD_LIMITS['CO'] if co > 0 else 0
        o3_8h_index_old = o3_8h / OLD_STANDARD_LIMITS['O3_8h'] if o3_8h > 0 else 0

        # 判断该日是否超标
        max_single_index_old = max(pm25_index_old, pm10_index_old, so2_index_old,
                                   no2_index_old, co_index_old, o3_8h_index_old)

        # 统计首要污染物（从已计算的primary_pollutant字段获取）
        primary = record.get("primary_pollutant", "")
        for pollutant in parse_primary_pollutants(primary):
            primary_pollutant_days[pollutant] += 1

        # 统计各污染物超标天数（单项质量指数 > 1）
        if pm25_index_old > 1:
            exceed_days_by_pollutant['PM2_5'] += 1
        if pm10_index_old > 1:
            exceed_days_by_pollutant['PM10'] += 1
        if so2_index_old > 1:
            exceed_days_by_pollutant['SO2'] += 1
        if no2_index_old > 1:
            exceed_days_by_pollutant['NO2'] += 1
        if co_index_old > 1:
            exceed_days_by_pollutant['CO'] += 1
        if o3_8h_index_old > 1:
            exceed_days_by_pollutant['O3_8h'] += 1

        # 旧标准超标天数统计
        if max_single_index_old > 1:
            exceed_days += 1

            # 统计首要污染物超标天（某污染物既是首要污染物又超标）
            # 修复：需要检查首要污染物本身是否超标，而不是只检查当天是否有任何污染物超标
            primary_pollutant_indexes = {
                'PM2_5': pm25_index_old,
                'PM10': pm10_index_old,
                'SO2': so2_index_old,
                'NO2': no2_index_old,
                'CO': co_index_old,
                'O3_8h': o3_8h_index_old
            }

            primary = record.get("primary_pollutant", "")
            for pollutant in parse_primary_pollutants(primary):
                # 只有当首要污染物本身超标时才计入
                if primary_pollutant_indexes.get(pollutant, 0) > 1:
                    primary_pollutant_exceed_days[pollutant] += 1

            # 记录超标详情
            exceed_pollutants = []
            pollutants = {
                'PM2_5': (pm25, pm25_index_old), 'PM10': (pm10, pm10_index_old),
                'SO2': (so2, so2_index_old), 'NO2': (no2, no2_index_old),
                'CO': (co, co_index_old), 'O3_8h': (o3_8h, o3_8h_index_old)
            }
            for name, (conc, index) in pollutants.items():
                if index > 1:
                    exceed_pollutants.append({
                        'name': name, 'concentration': conc, 'index': safe_round(index, 3)
                    })
            exceed_detail = {
                'date': record.get("timestamp", "unknown"),
                'max_index': safe_round(max_single_index_old, 3),
                'exceed_pollutants': exceed_pollutants
            }
            exceed_details.append(exceed_detail)

        # 统计有效天数（只要有一项污染物有数据就算有效天）
        if pm25 > 0 or pm10 > 0 or so2 > 0 or no2 > 0 or co > 0 or o3_8h > 0:
            valid_days += 1

    # 计算平均浓度（按国家标准修约）
    avg_pm25 = apply_rounding(pm25_sum / pm25_valid_count if pm25_valid_count > 0 else 0, 'PM2_5', 'statistical_data_old')
    avg_pm10 = apply_rounding(pm10_sum / pm10_valid_count if pm10_valid_count > 0 else 0, 'PM10', 'statistical_data_old')
    avg_so2 = apply_rounding(so2_sum / total_days, 'SO2', 'statistical_data_old') if total_days > 0 else 0
    avg_no2_process = safe_round(no2_sum / total_days, 1) if total_days > 0 else 0
    avg_no2 = apply_rounding(no2_sum / total_days, 'NO2', 'statistical_data_old') if total_days > 0 else 0
    avg_co = apply_rounding(co_sum / total_days, 'CO', 'statistical_data_old') if total_days > 0 else 0
    avg_o3_8h = apply_rounding(o3_8h_sum / total_days, 'O3_8h', 'statistical_data_old') if total_days > 0 else 0

    # 计算百分位数
    def calculate_percentile(values, percentile):
        """计算百分位数"""
        if not values:
            return 0.0
        sorted_values = sorted(values)
        n = len(sorted_values)
        index = (percentile / 100) * (n - 1)
        lower = int(index)
        upper = lower + 1
        if upper >= n:
            return float(sorted_values[-1])
        weight = index - lower
        return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight

    # 计算百分位数（按国家标准修约）
    co_percentile_95 = apply_rounding(calculate_percentile(daily_co_values, 95), 'CO', 'statistical_data_old')
    o3_8h_percentile_90 = apply_rounding(calculate_percentile(daily_o3_8h_values, 90), 'O3_8h', 'statistical_data_old')
    so2_percentile_98 = apply_rounding(calculate_percentile(daily_so2_values, 98), 'SO2', 'statistical_data_old')
    no2_percentile_98 = apply_rounding(calculate_percentile(daily_no2_values, 98), 'NO2', 'statistical_data_old')
    pm10_percentile_95 = apply_rounding(calculate_percentile(daily_pm10_values, 95), 'PM10', 'statistical_data_old')
    pm25_percentile_95 = apply_rounding(calculate_percentile(daily_pm25_values, 95), 'PM2_5', 'statistical_data_old')

    # 计算旧标准综合指数
    old_standard_concentrations = {
        'PM2_5': avg_pm25, 'PM10': avg_pm10, 'SO2': avg_so2,
        'NO2': avg_no2, 'CO': co_percentile_95, 'O3_8h': o3_8h_percentile_90
    }

    # 计算旧标准单项质量指数 Ii = Ci / Si
    pm25_index = safe_round(old_standard_concentrations['PM2_5'] / ANNUAL_STANDARD_LIMITS_OLD['PM2_5'], 3)
    pm10_index = safe_round(old_standard_concentrations['PM10'] / ANNUAL_STANDARD_LIMITS_OLD['PM10'], 3)
    so2_index = safe_round(old_standard_concentrations['SO2'] / ANNUAL_STANDARD_LIMITS_OLD['SO2'], 3)
    no2_index = safe_round(old_standard_concentrations['NO2'] / ANNUAL_STANDARD_LIMITS_OLD['NO2'], 3)
    co_index = safe_round(old_standard_concentrations['CO'] / ANNUAL_STANDARD_LIMITS_OLD['CO'], 3)
    o3_8h_index = safe_round(old_standard_concentrations['O3_8h'] / ANNUAL_STANDARD_LIMITS_OLD['O3_8h'], 3)

    # 根据参数选择综合指数算法权重
    # use_new_composite_algorithm=False（默认）: 旧算法（所有权重均为1）
    # use_new_composite_algorithm=True: 新算法（PM2.5权重3，NO2权重2，O3权重2，其他权重1）
    if use_new_composite_algorithm:
        # 新综合指数算法：PM2.5权重3，NO2权重2，O3权重2，其他权重1
        composite_weights = WEIGHTS
    else:
        # 旧综合指数算法（默认）：所有权重均为1
        composite_weights = {
            'PM2_5': 1,
            'PM10': 1,
            'SO2': 1,
            'NO2': 1,
            'CO': 1,
            'O3_8h': 1
        }

    # 计算加权单项质量指数
    pm25_weighted_index = safe_round(pm25_index * composite_weights['PM2_5'], 3)
    pm10_weighted_index = safe_round(pm10_index * composite_weights['PM10'], 3)
    so2_weighted_index = safe_round(so2_index * composite_weights['SO2'], 3)
    no2_weighted_index = safe_round(no2_index * composite_weights['NO2'], 3)
    co_weighted_index = safe_round(co_index * composite_weights['CO'], 3)
    o3_8h_weighted_index = safe_round(o3_8h_index * composite_weights['O3_8h'], 3)

    # 计算综合指数
    avg_composite_index = safe_round(
        pm25_weighted_index + pm10_weighted_index + so2_weighted_index +
        no2_weighted_index + co_weighted_index + o3_8h_weighted_index, 3
    )

    # 计算达标率和超标率（百分比形式，保留1位小数）
    # valid_days 在循环中已经统计（只要有一项污染物有数据就算有效天）
    compliance_rate = safe_round((valid_days - exceed_days) / valid_days * 100, 1) if valid_days > 0 else 0
    exceed_rate = safe_round(exceed_days / valid_days * 100, 1) if valid_days > 0 else 0

    # 计算首要污染物比例
    total_primary_days = sum(primary_pollutant_days.values())
    primary_pollutant_ratio = {}
    if total_primary_days > 0:
        for pollutant, days in primary_pollutant_days.items():
            primary_pollutant_ratio[pollutant] = safe_round(days / total_primary_days * 100, 1)
    else:
        for pollutant in primary_pollutant_days.keys():
            primary_pollutant_ratio[pollutant] = 0.0

    # 计算各污染物超标率
    exceed_rate_by_pollutant = {}
    for pollutant, days in exceed_days_by_pollutant.items():
        if valid_days > 0:
            exceed_rate_by_pollutant[pollutant] = safe_round(days / valid_days * 100, 1)
        else:
            exceed_rate_by_pollutant[pollutant] = 0.0

    logger.info(
        "old_standard_city_stats_calculated",
        city=city_name,
        composite_index=avg_composite_index,
        exceed_days=exceed_days,
        compliance_rate=compliance_rate,
        sand_deduction_stats={
            "total_days": total_days,
            "pm25_valid_count": pm25_valid_count,
            "pm10_valid_count": pm10_valid_count
        }
    )

    return {
        "composite_index": avg_composite_index,
        "exceed_days": int(exceed_days),
        "exceed_details": exceed_details,
        "valid_days": int(valid_days),
        "exceed_rate": exceed_rate,
        "compliance_rate": compliance_rate,
        "total_days": int(total_days),
        # 六参数统计指标（直接使用 statistical_data_old 修约后的值，不进行二次修约）
        "SO2": avg_so2,
        "SO2_P98": so2_percentile_98,
        "NO2": avg_no2,
        "NO2_process_mean": avg_no2_process,
        "NO2_P98": no2_percentile_98,
        "PM10": avg_pm10,
        "PM10_P95": pm10_percentile_95,
        "PM2_5": avg_pm25,
        "PM2_5_P95": pm25_percentile_95,
        # CO和O3只展示百分位数
        "CO_P95": co_percentile_95,
        "O3_8h_P90": o3_8h_percentile_90,
        # 加权单项质量指数
        "single_indexes": {
            "SO2": so2_weighted_index, "NO2": no2_weighted_index,
            "PM10": pm10_weighted_index, "CO": co_weighted_index,
            "PM2_5": pm25_weighted_index, "O3_8h": o3_8h_weighted_index
        },
        # 首要污染物统计
        "primary_pollutant_days": {k: int(v) for k, v in primary_pollutant_days.items()},
        "primary_pollutant_ratio": primary_pollutant_ratio,
        "total_primary_days": int(total_primary_days),
        # 各污染物超标统计
        "exceed_days_by_pollutant": {k: int(v) for k, v in exceed_days_by_pollutant.items()},
        "exceed_rate_by_pollutant": exceed_rate_by_pollutant,
        # 首要污染物超标天统计（某污染物既是首要污染物又超标）
        "primary_pollutant_exceed_days": {k: int(v) for k, v in primary_pollutant_exceed_days.items()}
    }


def calculate_regional_stats(city_stats: Dict[str, Dict]) -> Dict[str, Dict]:
    """
    计算各区域汇总统计指标（珠三角、粤东、粤西、粤北、非珠三角）

    汇总规则：
    - **均值类指标**（各城市均值）：composite_index, single_indexes.*, SO2, NO2, PM10, PM2_5, CO_P95, O3_8h_P90等
    - **累加类指标**（各城市累加）：exceed_days, valid_days, exceed_days_by_pollutant.*, primary_pollutant_days.*, total_primary_days
    - **计算类指标**：exceed_rate, compliance_rate, exceed_rate_by_pollutant.*, primary_pollutant_ratio

    Args:
        city_stats: 各城市统计数据字典

    Returns:
        各区域汇总统计数据字典，key为区域名称，value为该区域的统计数据
    """
    if not city_stats:
        return {}

    logger.info("calculating_regional_stats", cities_count=len(city_stats))

    # 过滤有效城市数据
    valid_cities = {k: v for k, v in city_stats.items() if v and isinstance(v, dict)}
    if not valid_cities:
        return {}

    # 按区域分组城市
    regional_cities = {}
    for city_name in valid_cities.keys():
        # 查找城市所属区域（城市可能属于多个区域，如非珠三角）
        for region_name, region_cities in GUANGDONG_REGIONS.items():
            if city_name in region_cities:
                if region_name not in regional_cities:
                    regional_cities[region_name] = []
                regional_cities[region_name].append(city_name)
                # 不break，因为一个城市可能属于多个区域（如汕头属于粤东和非珠三角）

    # 计算各区域统计
    regional_stats = {}
    for region_name, region_city_list in regional_cities.items():
        if not region_city_list:
            continue

        # 获取该区域的城市统计数据
        region_city_stats = {city: valid_cities[city] for city in region_city_list}
        num_cities = len(region_city_stats)

        # ========== 累加类指标 ==========
        total_exceed_days = sum(s.get("exceed_days", 0) for s in region_city_stats.values())
        total_valid_days = sum(s.get("valid_days", 0) for s in region_city_stats.values())
        total_primary_days = sum(s.get("total_primary_days", 0) for s in region_city_stats.values())

        # 各污染物超标天累加
        exceed_days_by_pollutant = {
            'PM2_5': 0, 'PM10': 0, 'SO2': 0, 'NO2': 0, 'CO': 0, 'O3_8h': 0
        }
        for city_stats_data in region_city_stats.values():
            city_exceed = city_stats_data.get("exceed_days_by_pollutant", {})
            for pollutant in exceed_days_by_pollutant.keys():
                exceed_days_by_pollutant[pollutant] += int(city_exceed.get(pollutant, 0))

        # 首要污染物天数累加
        primary_pollutant_days = {
            'PM2_5': 0, 'PM10': 0, 'SO2': 0, 'NO2': 0, 'CO': 0, 'O3_8h': 0
        }
        for city_stats_data in region_city_stats.values():
            city_primary = city_stats_data.get("primary_pollutant_days", {})
            for pollutant in primary_pollutant_days.keys():
                primary_pollutant_days[pollutant] += int(city_primary.get(pollutant, 0))

        # 首要污染物超标天累加
        primary_pollutant_exceed_days = {
            'PM2_5': 0, 'PM10': 0, 'SO2': 0, 'NO2': 0, 'CO': 0, 'O3_8h': 0
        }
        for city_stats_data in region_city_stats.values():
            city_primary_exceed = city_stats_data.get("primary_pollutant_exceed_days", {})
            if city_primary_exceed:
                for pollutant in primary_pollutant_exceed_days.keys():
                    primary_pollutant_exceed_days[pollutant] += int(city_primary_exceed.get(pollutant, 0))

        # ========== 均值类指标 ==========
        # 综合指数均值
        composite_index_sum = sum(s.get("composite_index", 0) for s in region_city_stats.values())
        avg_composite_index = safe_round(composite_index_sum / num_cities, 3) if num_cities > 0 else 0

        # 各污染物浓度均值
        so2_sum = sum(s.get("SO2", 0) for s in region_city_stats.values())
        no2_sum = sum(s.get("NO2_process_mean", s.get("NO2", 0)) for s in region_city_stats.values())
        pm10_sum = sum(s.get("PM10", 0) for s in region_city_stats.values())
        pm25_sum = sum(s.get("PM2_5", 0) for s in region_city_stats.values())
        co_p95_sum = sum(s.get("CO_P95", 0) for s in region_city_stats.values())
        o3_8h_p90_sum = sum(s.get("O3_8h_P90", 0) for s in region_city_stats.values())

        so2_percentile_98_sum = sum(s.get("SO2_P98", 0) for s in region_city_stats.values())
        no2_percentile_98_sum = sum(s.get("NO2_P98", 0) for s in region_city_stats.values())
        pm10_percentile_95_sum = sum(s.get("PM10_P95", 0) for s in region_city_stats.values())
        pm25_percentile_95_sum = sum(s.get("PM2_5_P95", 0) for s in region_city_stats.values())

        # 计算均值并应用旧标准修约规则。
        # 区域 NO2 是各城市年均值的过程均值，保留 1 位，避免 18.2/22.5 被二次取整成 18/22。
        avg_so2 = apply_rounding(so2_sum / num_cities if num_cities > 0 else 0, 'SO2', 'statistical_data_old')
        avg_no2 = safe_round(no2_sum / num_cities if num_cities > 0 else 0, 1)
        avg_pm10 = apply_rounding(pm10_sum / num_cities if num_cities > 0 else 0, 'PM10', 'statistical_data_old')
        avg_pm25 = apply_rounding(pm25_sum / num_cities if num_cities > 0 else 0, 'PM2_5', 'statistical_data_old')
        avg_co_p95 = apply_rounding(co_p95_sum / num_cities if num_cities > 0 else 0, 'CO', 'statistical_data_old')
        avg_o3_8h_p90 = apply_rounding(o3_8h_p90_sum / num_cities if num_cities > 0 else 0, 'O3_8h', 'statistical_data_old')

        avg_so2_p98 = apply_rounding(so2_percentile_98_sum / num_cities if num_cities > 0 else 0, 'SO2', 'statistical_data_old')
        avg_no2_p98 = apply_rounding(no2_percentile_98_sum / num_cities if num_cities > 0 else 0, 'NO2', 'statistical_data_old')
        avg_pm10_p95 = apply_rounding(pm10_percentile_95_sum / num_cities if num_cities > 0 else 0, 'PM10', 'statistical_data_old')
        avg_pm25_p95 = apply_rounding(pm25_percentile_95_sum / num_cities if num_cities > 0 else 0, 'PM2_5', 'statistical_data_old')

        # 单项质量指数均值
        single_indexes_sums = {
            'SO2': 0, 'NO2': 0, 'PM10': 0, 'CO': 0, 'PM2_5': 0, 'O3_8h': 0
        }
        for city_stats_data in region_city_stats.values():
            city_indexes = city_stats_data.get("single_indexes", {})
            for pollutant in single_indexes_sums.keys():
                single_indexes_sums[pollutant] += city_indexes.get(pollutant, 0)

        single_indexes = {
            pollutant: safe_round(single_indexes_sums[pollutant] / num_cities, 3)
            for pollutant in single_indexes_sums.keys()
        } if num_cities > 0 else {p: 0 for p in single_indexes_sums.keys()}

        # ========== 计算类指标 ==========
        # 超标率和达标率
        exceed_rate = safe_round(total_exceed_days / total_valid_days * 100, 1) if total_valid_days > 0 else 0
        compliance_rate = safe_round((total_valid_days - total_exceed_days) / total_valid_days * 100, 1) if total_valid_days > 0 else 0

        # 各污染物超标率
        exceed_rate_by_pollutant = {}
        for pollutant, days in exceed_days_by_pollutant.items():
            exceed_rate_by_pollutant[pollutant] = safe_round(days / total_valid_days * 100, 1) if total_valid_days > 0 else 0

        # 首要污染物比例
        primary_pollutant_ratio = {}
        for pollutant, days in primary_pollutant_days.items():
            primary_pollutant_ratio[pollutant] = safe_round(days / total_primary_days * 100, 1) if total_primary_days > 0 else 0

        # 总天数累计
        total_days_sum = sum(s.get("total_days", 0) for s in region_city_stats.values())
        total_total_days = int(total_days_sum) if num_cities > 0 else 0

        # 构建区域汇总结果
        regional_stats[region_name] = {
            "composite_index": avg_composite_index,
            "exceed_days": int(total_exceed_days),
            "valid_days": int(total_valid_days),
            "exceed_rate": exceed_rate,
            "compliance_rate": compliance_rate,
            "total_days": int(total_total_days),
            # 六参数统计指标
            "SO2": avg_so2,
            "SO2_P98": avg_so2_p98,
            "NO2": avg_no2,
            "NO2_process_mean": avg_no2,
            "NO2_P98": avg_no2_p98,
            "PM10": avg_pm10,
            "PM10_P95": avg_pm10_p95,
            "PM2_5": avg_pm25,
            "PM2_5_P95": avg_pm25_p95,
            "CO_P95": avg_co_p95,
            "O3_8h_P90": avg_o3_8h_p90,
            # 单项质量指数
            "single_indexes": single_indexes,
            # 首要污染物统计
            "primary_pollutant_days": {k: int(v) for k, v in primary_pollutant_days.items()},
            "primary_pollutant_ratio": primary_pollutant_ratio,
            "total_primary_days": int(total_primary_days),
            # 各污染物超标统计
            "exceed_days_by_pollutant": {k: int(v) for k, v in exceed_days_by_pollutant.items()},
            "exceed_rate_by_pollutant": exceed_rate_by_pollutant,
            # 首要污染物超标天统计
            "primary_pollutant_exceed_days": primary_pollutant_exceed_days,
        }

        logger.info(
            "regional_stats_calculated",
            region=region_name,
            cities_count=num_cities,
            composite_index=avg_composite_index,
            exceed_days=total_exceed_days,
            valid_days=total_valid_days
        )

    # 按照指定顺序重新排列区域统计结果
    # 顺序：粤东、粤西、粤北、珠三角、非珠三角、全省、广东省
    region_order = ["粤东", "粤西", "粤北", "珠三角", "非珠三角", "全省", "广东省"]
    ordered_regional_stats = {}
    for region in region_order:
        if region in regional_stats:
            ordered_regional_stats[region] = regional_stats[region]

    return ordered_regional_stats

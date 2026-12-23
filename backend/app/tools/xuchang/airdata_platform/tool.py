"""
大气环境监测数据接口中台查询工具（许昌专属）

- query_airdata_platform：区域/站点基础表 + 城市/站点/乡镇日小时空气质量数据查询
- airdata_calc_report_summary：按时间范围统计站点/区县/城市/区域报表并输出同比对比
  默认只回传当期值常用字段投影（PM2.5 为 PM2_5_Curr_ForNow_R1，银行家算法保留一位小数），
  同比字段需 include_compare=true；完整数据（含 PM2_5_Curr/PM2_5_Curr_ForNow 双口径原始值）落盘 file_path
"""
import asyncio
import difflib
import json
import time
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Optional

import structlog

from app.agent.context.data_shape import shape_from_records

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.utils.error_sanitizer import sanitize_error_text

from .client import (
    ALL_API_CODES,
    DATA_API_CODES,
    DATA_VIEW_QUERY_FIELDS,
    REFERENCE_API_CODES,
    AirDataPlatformError,
    get_airdata_platform_client,
    get_filterable_fields,
)

if TYPE_CHECKING:
    from app.agent.context.execution_context import ExecutionContext

logger = structlog.get_logger()

PREVIEW_ROW_LIMIT = 24

# 报表同比四件套后缀（对比期/变幅/变幅类型），默认从回传结果中剥离，include_compare=true 时保留
REPORT_COMPARE_SUFFIXES = ("_Compare", "_Increase", "_ChangeType")

# 报表常用字段投影白名单（PascalCase，与中台年报模板一致；顺序即预览输出顺序）
REPORT_IDENTIFIER_COLUMNS = (
    "TimePoint",
    "CityName",
    "CityCode",
    "DistrictName",
    "DistrictCode",
    "StationName",
    "StationCode",
    "UniqueCode",
)
REPORT_CONCENTRATION_COLUMNS = (
    "SO2_Curr",
    "NO2_Curr",
    "PM10_Curr",
    "CO_Curr",
    "O3_8h_Curr",
    "PM2_5_Curr",
    "SO2_Curr_ForNow",
    "NO2_Curr_ForNow",
    "PM10_Curr_ForNow",
    "CO_Curr_ForNow",
    "O3_8h_Curr_ForNow",
    "PM2_5_Curr_ForNow",
)
REPORT_STAT_COLUMNS = (
    "SO2_P_Curr",
    "NO2_P_Curr",
    "PM10_P_Curr",
    "CO_P_Curr",
    "O3_8h_P_Curr",
    "PM2_5_P_Curr",
    "SO2_SingleIndex",
    "NO2_SingleIndex",
    "PM10_SingleIndex",
    "CO_SingleIndex",
    "O3_8h_SingleIndex",
    "PM2_5_SingleIndex",
    "CompositeIndex",
    "DayCounts_Curr",
    "EffectDays",
    "EffDay",
    "FineDays",
    "StandardDay",
    "StandardRate",
    "OverDays",
    "Lvl1",
    "Lvl2",
    "Lvl3",
    "Lvl4",
    "Lvl5",
    "Lvl6",
)
REPORT_COMMON_COLUMNS = (
    REPORT_IDENTIFIER_COLUMNS + REPORT_CONCENTRATION_COLUMNS + REPORT_STAT_COLUMNS
)

# PM2.5 报表口径：上下文回传银行家算法（四舍六入五成双）保留一位小数的新字段，
# PM2_5_Curr（取整）与 PM2_5_Curr_ForNow（全精度）原始双口径仅保留在落盘原始视图
PM2_5_REPORT_COLUMN = "PM2_5_Curr_ForNow_R1"
PM2_5_RAW_REPORT_COLUMNS = ("PM2_5_Curr", "PM2_5_Curr_ForNow")

# 同比对比期跨 2026-01-01 规划期分段时（当期 155 表、对比期 145 表），平台单表取不到对比期，
# 工具自动改查 145 表并对齐行、回填 *_Compare，浓度列再计算 *_Increase/_ChangeType
CROSS_CALIBER_TABLE_SUFFIX_155 = "155"
CROSS_CALIBER_TABLE_SUFFIX_145 = "145"
CROSS_CALIBER_BOUNDARY_YEAR = 2026
REPORT_MATCH_ID_COLUMNS = ("UniqueCode", "StationCode", "DistrictCode", "CityCode")


# 报表预览的字符量上限，超出后减少预览行数并把完整数据落盘
REPORT_PREVIEW_MAX_CHARS = 6000

# 乡镇站视图已下线：数据走本地语义层 xuchang_cube_metrics（TownHour/TownDay）。
# client 的 DATA_API_CODES 保留（station_catalog 目录构建与日报乡镇小时场景直连使用）。
TOWN_DATA_VIEWS = frozenset({"v_t_d_app", "v_t_d_src", "v_t_h_app", "v_t_h_src"})

_API_CODE_HINTS = {
    "region": "区域表（行政区划，含经纬度与气象编码）",
    "station": "站点表（站点名称/编码/坐标/地址）",
    "v_c_d_sb_145": "城市日数据-替代145口径（十四五分段 2021-07-01~2025-12-31，新国标）",
    "v_c_d_sb_155": "城市日数据-替代155口径（十五五分段 2026-01-01 至今，新国标，默认）",
    "v_c_d_src_155": "城市日数据-原始155口径（非新国标替代口径，仅近半月少量，不作默认）",
    "v_s_d_app_145": "站点日数据-审核145口径",
    "v_s_d_src_145": "站点日数据-原始145口径",
}

# 各中台视图实测数据时间范围（查询窗口超出即空结果）；口径分段见 _API_CODE_HINTS
VIEW_TIME_RANGES_NOTE = (
    "\n\n【中台各视图数据时间范围】（实测，超出即空结果）："
    "城市日按 v_c_d_sb_145（2021-07~2025-12）/v_c_d_sb_155（2026-01 起）口径分段；"
    "站点日 v_s_d_* 为十四五口径。查询更早历史请改用 execute_crawler_sql_query（2016/2018 起长历史）。"
)

# 许昌空气质量查询的三条数据通道同属中大国发平台，中台工具承担中台独有口径
DATA_SOURCE_NOTE = (
    "【数据源优先级】许昌数据三通道同属中大国发平台：①中大平台审核后数据（站点5分钟/小时、城市小时，"
    "高时效）②长历史采集库（历史归档最长）③大气监测接口中台（本工具，区域/站点基础表、城市/站点日、"
    "报表统计）。①②为第一优先级；本工具只查中台独有口径与①②未落库时段。"
)

# 状态口径默认实况，与原始/审核等其他维度独立
STATE_CALIBER_NOTE = (
    "【状态口径】用户未明确要求标况（标准状态/参比状态）时，仅查询并返回实况数据，不得并列返回两种口径；"
    "仅用户明确要求标况或实况/标况对比时才查标况并分别标注。状态口径与原始/审核、实时/定版、考核口径不得混同；"
    "数据源未说明差异原因时不得自行解释。"
)

# 官方口径唯一，不做跨源交叉比对
OFFICIAL_CALIBER_NOTE = (
    "【官方口径】中台返回即官方口径、唯一权威来源：勿引入外部源（榜单/模式/三方接口）交叉比对，"
    "也不据此改写或质疑官方值；仅用户明确要求时才对比并区分口径。"
)

# 禁止用时/日数据自行汇总月度和年度统计
AGGREGATION_RULE_NOTE = (
    "【统计口径硬规则】本接口与采集库均为明细通道，月度及以上统计禁止从小时/日明细自算。"
    "许昌市及县市区当月MTD、当年截至某日YTD、完整月/年及官方月报缺期数据，一律用"
    "xuchang_cube_metrics 的 HenanPlatformAqMonth/Year/Accumulate（Accumulate过滤periodType=mtd/ytd，"
    "三表均须过滤单一standard）；中台报表不支持区县市统计，不得调用或改查站点替代。"
)

# 城市日数据按 timepoint 互斥分区，新国标默认口径
CITY_NEW_STANDARD_NOTE = (
    "【城市日数据默认国标2（新国标）】城市日数据默认使用替代（新国标）口径，按数据时间分段选接口："
    "2026-01-01 及以后用 v_c_d_sb_155，2021-07-01~2025-12-31 用 v_c_d_sb_145；"
    "两个接口按 timepoint 互斥分区，跨 2026-01-01 的时间范围必须分两次调用后合并，不得只查一个；"
    "用户未指定国标时不要用 v_c_d_src_155（原始口径，仅近半月十余条，覆盖极不全），"
    "用户明确要求原始口径时才使用。"
)

# 回答中必须回传数据源与口径，便于溯源
DATA_SOURCE_DISCLOSURE_NOTE = (
    "【数据源声明】回答须说明实际数据源（中台/中大审核/采集库）与口径、时间范围；缺少视为未完成。"
)


def _describe_result(
    rows: list[dict[str, Any]],
    total: int | None,
    truncated: bool,
    schema: str,
    metadata: dict[str, Any],
    summary_prefix: str,
    file_path: str | None = None,
    *,
    fetched: int | None = None,
    written: int | None = None,
    partial: bool = False,
    error: str | None = None,
    failed_page: int | None = None,
    possible_more: bool = False,
) -> dict[str, Any]:
    preview_rows = rows[:PREVIEW_ROW_LIMIT]
    fetched_count = len(rows) if fetched is None else int(fetched)
    preview_count = len(preview_rows)
    written_count = written if written is not None else (fetched_count if file_path else 0)

    meta: dict[str, Any] = {
        **metadata,
        "source_total": total,
        "total_records": total,
        "fetched_records": fetched_count,
        "preview_records": preview_count,
        "returned_records": preview_count,
        "written_records": written_count,
        "preview_truncated": preview_count < fetched_count,
        "truncated": bool(truncated),
        "partial": bool(partial),
        "schema": schema,
    }
    if failed_page is not None:
        meta["failed_page"] = failed_page
    if possible_more:
        meta["possible_more"] = True

    safe_error = sanitize_error_text(error) if error else None
    if safe_error:
        meta["error"] = safe_error
    total_text = f"源端共 {total} 条" if total is not None else "源端总数未知"
    parts = [
        f"{summary_prefix}{total_text}，实际取得 {fetched_count} 条，预览 {preview_count} 条"
    ]
    if truncated:
        if total is not None and total > fetched_count:
            parts.append(f"因行数上限截断，缺少 {total - fetched_count} 条")
        else:
            parts.append("因行数上限截断，完整结果以后续分页为准")
    if partial:
        reason = f"：{safe_error}" if safe_error else ""
        page_text = f"（第 {failed_page} 页）" if failed_page is not None else ""
        parts.append(f"后续页获取失败{page_text}{reason}，请求范围不完整")
    if possible_more:
        parts.append(f"已命中行数上限 {fetched_count} 条，源端总数未知，可能还有记录")
    if file_path:
        parts.append(
            f"完整数据（{written_count} 条）已保存为 {file_path}"
            if not (truncated or partial or possible_more)
            else f"已保存实际取得的 {written_count} 条数据为 {file_path}，完整数据未取得"
        )
    elif preview_count < fetched_count:
        parts.append(f"完整结果未落盘，仅展示前 {preview_count} 条")
    elif total is not None and fetched_count == total and not (truncated or partial or possible_more):
        parts.append("已全部返回")
    else:
        parts.append("已展示实际取得的全部记录")

    result: dict[str, Any] = {
        "status": "partial" if (truncated or partial) else "success",
        "success": True,
        "data": preview_rows,
        "metadata": meta,
        "summary": "，".join(parts),
    }
    if file_path:
        result["file_path"] = file_path
    return result


def _round_bankers_1(value: Any) -> str | None:
    """按银行家算法（四舍六入五成双）保留一位小数，无效值返回 None"""
    if value is None or value == "" or value == "—":
        return None
    try:
        return str(Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN))
    except (InvalidOperation, ValueError):
        return None


def _strip_report_compare_fields(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """剥离同比字段（*_Compare/_Increase/_ChangeType），仅保留当期值与标识列"""
    return [
        {k: v for k, v in row.items() if not k.endswith(REPORT_COMPARE_SUFFIXES)}
        for row in rows
    ]


def _project_report_row(row: dict[str, Any], include_compare: bool) -> dict[str, Any]:
    """投影到常用字段；include_compare 时附带常用字段的同比对比（浓度列另带变幅与变幅类型）

    PM2_5_Curr/PM2_5_Curr_ForNow 原始双口径不进上下文，由 PM2_5_Curr_ForNow_R1 代替，
    原始值与其同比字段仅保留在落盘原始视图。
    """
    projected: dict[str, Any] = {}
    for col in REPORT_COMMON_COLUMNS:
        if col == "PM2_5_Curr_ForNow":
            rounded = _round_bankers_1(row.get(col))
            if rounded is not None:
                projected[PM2_5_REPORT_COLUMN] = rounded
                if include_compare:
                    rounded_compare = _round_bankers_1(row.get(f"{col}_Compare"))
                    if rounded_compare is not None:
                        projected[f"{PM2_5_REPORT_COLUMN}_Compare"] = rounded_compare
                        increase = _format_rate_increase(rounded, rounded_compare)
                        if increase is not None:
                            projected[f"{PM2_5_REPORT_COLUMN}_Increase"] = increase
                            projected[f"{PM2_5_REPORT_COLUMN}_ChangeType"] = "Rate"
            continue
        if col in PM2_5_RAW_REPORT_COLUMNS:
            continue
        if col in row:
            projected[col] = row[col]
        if not include_compare:
            continue
        compare_key = f"{col}_Compare"
        if compare_key in row:
            projected[compare_key] = row[compare_key]
        if col in REPORT_CONCENTRATION_COLUMNS:
            for suffix in ("_Increase", "_ChangeType"):
                key = f"{col}{suffix}"
                if key in row:
                    projected[key] = row[key]
    return projected


def _shift_date_year(date_str: str, year: int) -> str | None:
    """把日期字符串的年部分替换为指定年份（同比对比期 = 当期窗口平移到 year 年）"""
    text = str(date_str or "").strip()
    if len(text) >= 4 and text[:4].isdigit():
        return f"{year}{text[4:]}"
    return None


def _cross_caliber_table(input_table_name: str) -> str | None:
    """155 口径表返回对应的 145 口径表名；非 155 口径返回 None"""
    name = str(input_table_name or "").strip()
    prefix, sep, table = name.rpartition(".")
    if not table.endswith(CROSS_CALIBER_TABLE_SUFFIX_155):
        return None
    swapped = f"{table[: -len(CROSS_CALIBER_TABLE_SUFFIX_155)]}{CROSS_CALIBER_TABLE_SUFFIX_145}"
    return f"{prefix}{sep}{swapped}" if sep else swapped


def _has_compare_values(rows: list[dict[str, Any]]) -> bool:
    """任一行存在非空（非 —）的对比期值 *_Compare 即视为平台已给出同比"""
    return any(
        value not in (None, "", "—")
        for row in rows
        for key, value in row.items()
        if key.endswith("_Compare")
    )


def _to_decimal(value: Any) -> Decimal | None:
    if value is None or value == "" or value == "—":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _format_rate_increase(current: Any, compare: Any) -> str | None:
    """按平台比分口径计算变幅（%），保留一位小数；对比值为 0 或非数值时返回 None"""
    curr = _to_decimal(current)
    base = _to_decimal(compare)
    if curr is None or base is None or base == 0:
        return None
    rounded = ((curr - base) / base * Decimal("100")).quantize(
        Decimal("0.1"), rounding=ROUND_HALF_EVEN
    )
    return "0" if rounded == 0 else str(rounded)


def _merge_cross_caliber_compare(
    rows: list[dict[str, Any]],
    compare_rows: list[dict[str, Any]],
    requested_keys: set[str] | None = None,
) -> int:
    """把对比期行的当期值回填到当期行的 *_Compare，并计算浓度列变幅；返回合并行数"""
    if not rows or not compare_rows:
        return 0
    match_keys = [k for k in REPORT_MATCH_ID_COLUMNS if all(k in row for row in rows)]
    compare_index: dict[tuple, dict[str, Any]] = {}
    if match_keys:
        for compare_row in compare_rows:
            compare_index[tuple(compare_row.get(k) for k in match_keys)] = compare_row

    merged = 0
    for idx, row in enumerate(rows):
        if match_keys:
            compare_row = compare_index.get(tuple(row.get(k) for k in match_keys))
        elif idx < len(compare_rows):
            compare_row = compare_rows[idx]
        else:
            compare_row = None
        if not compare_row:
            continue
        touched = False
        for key in list(row.keys()):
            if not key.endswith("_Compare") or row[key] not in (None, "", "—"):
                continue
            if requested_keys is not None and key not in requested_keys:
                continue
            value = compare_row.get(key[: -len("_Compare")])
            if value in (None, "", "—"):
                continue
            row[key] = value
            touched = True
        for base_col in REPORT_CONCENTRATION_COLUMNS:
            if base_col not in row:
                continue
            increase_key = f"{base_col}_Increase"
            if requested_keys is not None and increase_key not in requested_keys:
                continue
            increase = _format_rate_increase(row.get(base_col), row.get(f"{base_col}_Compare"))
            if increase is None:
                continue
            row[increase_key] = increase
            row[f"{base_col}_ChangeType"] = "Rate"
            touched = True
        if touched:
            merged += 1
    return merged


def _limit_report_preview(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按行数与字符量限制预览规模，超出时从尾部截行"""
    preview = rows[:PREVIEW_ROW_LIMIT]
    while preview and len(json.dumps(preview, ensure_ascii=False)) > REPORT_PREVIEW_MAX_CHARS:
        preview.pop()
    return preview


class QueryAirDataPlatformTool(LLMTool):
    """大气环境监测数据接口中台通用数据查询工具"""

    def __init__(self):
        api_code_enum = [code for code in ALL_API_CODES if code not in TOWN_DATA_VIEWS]
        data_hint = "；".join(
            f"{code}={_API_CODE_HINTS[code]}" for code in DATA_API_CODES
            if code not in TOWN_DATA_VIEWS
        )
        function_schema = {
            "name": "query_airdata_platform",
            "description": (
                "查询大气环境监测数据接口中台的数据（许昌项目）。"
                f"可选接口：{'；'.join(f'{code}={_API_CODE_HINTS[code]}' for code in REFERENCE_API_CODES)}。"
                f"空气质量数据接口：{data_hint}。"
                f"{DATA_SOURCE_NOTE}"
                f"{VIEW_TIME_RANGES_NOTE}"
                f"{STATE_CALIBER_NOTE}"
                f"{OFFICIAL_CALIBER_NOTE}"
                f"{CITY_NEW_STANDARD_NOTE}"
                f"{AGGREGATION_RULE_NOTE}"
                f"{DATA_SOURCE_DISCLOSURE_NOTE}"
                "数据接口输出 32 字段：8 项污染物浓度（so2/no2/pm10/co/o3_8h/o3/pm2_5/no/nox）+ "
                "*_mark 标记 + *_iaqi 分指数 + aqi/qualitytype 等级/primarypollutant 首污；"
                "name/code 名称编码、timepoint 时间（日 yyyy-MM-dd，时 yyyy-MM-dd HH）。"
                "filters 多条件 AND；field 必须是可过滤字段（非法字段直接报错并列出可过滤字段）；"
                "同字段可传多条（如 gte+lte）。站点编码先用 xuchang_station_catalog 解析，勿凭名称猜。"
                "自动翻页聚合，>24 行完整数据落盘并返回 file_path。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "api_code": {
                        "type": "string",
                        "enum": api_code_enum,
                        "description": "接口编码",
                    },
                    "filters": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "field": {
                                    "type": "string",
                                    "description": "过滤字段，必须在接口可过滤字段内",
                                },
                                "operator": {
                                    "type": "string",
                                    "enum": ["eq", "like", "in", "between", "gte", "lte"],
                                    "description": "谓词，缺省 eq",
                                },
                                "value": {
                                    "description": "单值（eq/like/gte/lte）、数组或逗号分隔字符串（in）、起始值（between）",
                                },
                                "second_value": {
                                    "description": "结束值，仅 between 需要",
                                },
                            },
                            "required": ["field", "value"],
                        },
                        "description": "过滤条件数组，可选",
                    },
                    "selected_fields": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "返回字段编码数组，可选；传空或非法字段回退默认输出",
                    },
                    "sort_config": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "field": {"type": "string"},
                                "order": {
                                    "type": "string",
                                    "enum": ["asc", "desc"],
                                },
                            },
                            "required": ["field"],
                        },
                        "description": "排序配置，可选",
                    },
                    "max_rows": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 5000,
                        "description": "聚合查询最大行数，默认 2000，1~5000",
                    },
                },
                "required": ["api_code"],
            },
        }

        super().__init__(
            name="query_airdata_platform",
            description="Query AirDataPlatform datasets (region/station/city/station/town air quality)",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True,
        )

    async def execute(
        self,
        context: Optional["ExecutionContext"] = None,
        api_code: str = "",
        filters: list[dict[str, Any]] | None = None,
        selected_fields: list[str] | None = None,
        sort_config: list[dict[str, Any]] | None = None,
        max_rows: int = 2000,
        **kwargs,
    ) -> dict[str, Any]:
        started = time.monotonic()
        try:
            max_rows_value = int(max_rows)
        except (TypeError, ValueError):
            return self._failed(api_code, f"max_rows 需为 1~5000 的整数，收到: {max_rows!r}")
        if isinstance(max_rows, bool) or not 1 <= max_rows_value <= 5000:
            return self._failed(api_code, f"max_rows 需为 1~5000 的整数，收到: {max_rows!r}")
        effective_max_rows = max_rows_value
        logger.info(
            "query_airdata_platform_start",
            api_code=api_code,
            filter_count=len(filters or []),
            selected_field_count=len(selected_fields or []),
            sort_count=len(sort_config or []),
            max_rows=effective_max_rows,
        )
        try:
            filterable = get_filterable_fields(api_code)
            if filters is not None and not isinstance(filters, list):
                return self._failed(api_code, "filters 必须为过滤条件对象数组")
            for item in filters or []:
                if not isinstance(item, dict):
                    return self._failed(api_code, f"过滤条件必须是对象: {item!r}")
                field_name = str(item.get("field", "")).strip()
                if field_name and field_name not in filterable:
                    close = difflib.get_close_matches(field_name, list(filterable), n=3, cutoff=0.6)
                    hint = f"；相近字段: {', '.join(close)}" if close else ""
                    return self._failed(
                        api_code,
                        f"过滤字段 {field_name} 不支持；当前接口可过滤字段: {', '.join(filterable)}{hint}",
                    )
            if api_code in DATA_API_CODES and selected_fields:
                allowed_fields = set(DATA_VIEW_QUERY_FIELDS)
                unknown_fields = [str(f) for f in selected_fields if str(f) not in allowed_fields]
                if unknown_fields:
                    close = difflib.get_close_matches(
                        unknown_fields[0], sorted(allowed_fields), n=3, cutoff=0.6
                    )
                    hint = f"；相近字段: {', '.join(close)}" if close else ""
                    return self._failed(
                        api_code,
                        f"selected_fields 含未知字段: {', '.join(unknown_fields)}；"
                        f"可用字段: {', '.join(DATA_VIEW_QUERY_FIELDS)}{hint}",
                    )
            client = get_airdata_platform_client()
            result = await asyncio.to_thread(
                client.query_all,
                api_code,
                filters=filters,
                selected_fields=selected_fields,
                sort_config=sort_config,
                max_rows=effective_max_rows,
            )
            rows = result["rows"]
            metadata = {
                "tool_name": self.name,
                "api_code": api_code,
                "filterable_fields": list(filterable),
                "total": result["total"],
                "pages_fetched": result["pages_fetched"],
                "hit_max_rows": bool(result.get("hit_max_rows")),
            }
            if result.get("possible_more"):
                metadata["possible_more"] = True

            if not rows:
                return {
                    "status": "empty",
                    "success": True,
                    "data": [],
                    "metadata": {
                        **metadata,
                        "source_total": result["total"],
                        "total_records": result["total"],
                        "fetched_records": 0,
                        "preview_records": 0,
                        "returned_records": 0,
                        "written_records": 0,
                        "preview_truncated": False,
                        "truncated": False,
                        "partial": False,
                        "schema": "airdata_platform_query",
                        "message": "查询成功但无数据返回",
                    },
                    "summary": f"接口 {api_code} 在指定条件下无数据",
                }

            file_path = None
            data_shape = None
            if context is not None and len(rows) > PREVIEW_ROW_LIMIT:
                data_shape = shape_from_records(rows, len(rows), source="inferred")
                file_path = context.save_data(
                    data=rows,
                    schema="airdata_platform_query",
                    metadata={
                        "source": "airdata_platform",
                        "api_code": api_code,
                        "filters": filters,
                        "total": result["total"],
                        "fetched_records": len(rows),
                        "truncated": bool(result["truncated"]),
                        "partial": bool(result.get("partial")),
                        "data_shape": data_shape,
                    },
                )
                logger.info(
                    "query_airdata_platform_data_saved",
                    file_path=file_path,
                    record_count=len(rows),
                )

            response = _describe_result(
                rows,
                result["total"],
                bool(result["truncated"]),
                "airdata_platform_query",
                metadata,
                f"接口 {api_code} 查询成功，",
                file_path=file_path,
                fetched=len(rows),
                written=len(rows) if file_path else 0,
                partial=bool(result.get("partial")),
                error=result.get("error"),
                failed_page=result.get("failed_page"),
                possible_more=bool(result.get("possible_more")),
            )
            if file_path:
                response["data_shape"] = data_shape
            logger.info(
                "query_airdata_platform_complete",
                api_code=api_code,
                source_total=result["total"],
                fetched_records=len(rows),
                pages_fetched=result["pages_fetched"],
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
            return response
        except AirDataPlatformError as exc:
            return self._failed(api_code, str(exc))
        except Exception as exc:
            logger.error(
                "query_airdata_platform_failed",
                error=str(exc),
                error_type=type(exc).__name__,
            )
            return self._failed(api_code, str(exc))

    def _failed(self, api_code: str, message: str) -> dict[str, Any]:
        safe_message = sanitize_error_text(message, limit=300) or "中台请求失败"
        return {
            "status": "failed",
            "success": False,
            "error": safe_message,
            "data": None,
            "metadata": {
                "tool_name": self.name,
                "api_code": api_code,
            },
            "summary": f"中台数据查询失败: {safe_message}",
        }


class AirDataCalcReportSummaryTool(LLMTool):
    """中台报表汇总接口工具（同比统计）"""

    def __init__(self):
        table_hint = (
            "源表命名规则 view_dat_{city|station|town}_{day|hour}_{app|src|substitutionback|src}"
            "[_pantype{145|155}]，如 view_dat_city_day_substitutionback_pantype145、"
            "view_dat_station_day_app_pantype145、view_dat_town_hour_src"
        )
        function_schema = {
            "name": "airdata_calc_report_summary",
            "description": (
                "按时间范围对站点/乡镇/城市做空气质量报表统计，并与 year 同期同比（中台，许昌）。"
                "【不适用区县市】本接口不支持区县、县级市统计，area_type=1不可用；许昌市及县市区"
                "当月MTD、当年截至某日YTD、完整月/年及官方月报缺期数据，一律改用xuchang_cube_metrics的"
                "HenanPlatformAqMonth/Year/Accumulate，不得改查城市或站点结果替代。"
                "返回扁平字典（PascalCase 键，值为字符串，无效值 —）。默认仅投影：标识列+六参数浓度"
                "（*_Curr 取整/*_Curr_ForNow 全精度）；PM2.5 一律用 PM2_5_Curr_ForNow_R1"
                "（银行家修约 1 位小数），其原始双口径与同比只存落盘视图；"
                "同比字段（*_Compare/*_Increase/*_ChangeType）仅 include_compare=true 时返回。"
                "同比对比期跨 2026-01-01 规划期分段时工具自动改查 145 表对齐计算"
                "（metadata.compare_source=auto_cross_caliber_145 会说明），无需分两次调用。"
                "完整报表 300+ 统计项（极值/超标天数/首要污染物/沙尘/百分位 *_P_Curr/单项指数/"
                "CompositeIndex/天数统计等）：白名单外字段用 need_keys 精确指定（区分大小写），"
                "传入后跳过默认投影原样返回；投影省略或超限时完整数据自动落盘（metadata.file_path），"
                "可结合原始视图与 need_keys 二次查询。"
                f"{table_hint}。"
                "reportTimeType 决定粒度：4 月报、5 季度报、6 半年报、7 年报、8 任意时间段。"
                f"{DATA_SOURCE_NOTE}"
                f"{STATE_CALIBER_NOTE}"
                f"{OFFICIAL_CALIBER_NOTE}"
                "【统计口径硬规则】禁止用小时/日明细自算或修正统计结果。许昌市及县市区当月/当年累计、"
                "完整月/年和官方报表缺期一律走HenanPlatformAqMonth/Year/Accumulate；本接口不支持区县市，"
                "不得作为上述问题的调用或失败重试路径。站点/乡镇/城市报表未含字段用need_keys取，"
                "仍取不到才说明平台无该口径，不得明细手算。"
                "【国标口径】ns_type 默认 2（新国标），用户未指定时不要传 1；"
                "input_table_name 必须匹配规划期分段（pantype145=2021-2025，pantype155=2026 起），"
                "跨 2026-01-01 的窗口分两段统计后合并。"
                f"{DATA_SOURCE_DISCLOSURE_NOTE}"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start_time": {
                        "type": "string",
                        "description": "统计窗口开始时间，格式 yyyy-MM-dd",
                    },
                    "end_time": {
                        "type": "string",
                        "description": "统计窗口结束时间，格式 yyyy-MM-dd",
                    },
                    "input_table_name": {
                        "type": "string",
                        "description": "输入数据表名，可带 DataCrawler. 前缀",
                    },
                    "year": {
                        "type": "integer",
                        "description": (
                            "对比年份，取该年同月同日区间作为同比对比期；"
                            "同比报错“需要指定对比年份所采用的数据源yearInputTableName”时，"
                            "用 year_input_table_name 显式指定对比期数据源后重试"
                        ),
                    },
                    "area_type": {
                        "type": "integer",
                        "enum": [0, 2, 3],
                        "description": "区域类型：0 站点、2 城市、3 区域；1区县市不受支持，禁止传1，县市区统计改用HenanPlatformAq* Cube",
                    },
                    "report_time_type": {
                        "type": "integer",
                        "enum": [4, 5, 6, 7, 8],
                        "description": (
                            "报表时间类型：4 月报、5 季度报、6 半年报、7 年报、8 任意时间段；"
                            "问月度及以上统计时必传，月报用 4、年报用 7"
                        ),
                    },
                    "include_compare": {
                        "type": "boolean",
                        "description": (
                            "是否返回同比字段：*_Compare 对比期值、*_Increase 变幅、*_ChangeType 变幅类型"
                            "（浓度列含全套，其余常用列仅 *_Compare）；默认 false 只返回当期值"
                        ),
                    },
                    "is_rank": {
                        "type": "boolean",
                        "description": (
                            "是否返回 338 城/168 城/省内排名列（Rank_因子_338|168|Province，"
                            "因子含综合指数与 6 项浓度，含 _Compare 同比排名）。"
                            "口径性质：中台基于发布数据实时计算的排名，实时更新但仅作参考，"
                            "非官方定版；官方定版的 168 城排名是生态环境部逐月发布的月度排名"
                            "（本地语义层 Rank168CityMonthly，有发布滞后）。"
                            "注意：排名只在输入数据包含的城市范围内计算，"
                            "当前库内城市日数据仅覆盖许昌时排名恒为 1、无意义不要引用，"
                            "待中台侧提供全国城市数据后才产出有效实时排名"
                        ),
                    },
                    "ns_type": {
                        "type": "integer",
                        "enum": [1, 2],
                        "description": "国标类型：1 国标一（旧国标）、2 国标二（新国标），默认 2，不要改为 1",
                    },
                    "region_area": {
                        "type": "object",
                        "description": "区域编码映射 {区域编码: '城市编码1,城市编码2'}，area_type=3 时必传",
                    },
                    "region_area_name": {
                        "type": "object",
                        "description": "区域名称映射 {区域编码: 区域名称}，area_type=3 时必传",
                    },
                    "need_keys": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "精确指定返回字段（区分大小写），为空返回常用当期字段投影；"
                            "传入后跳过默认的同比剥离与字段投影，原样返回平台结果"
                        ),
                    },
                    "is_same_as_time_ranges": {
                        "type": "boolean",
                        "description": (
                            "对比期是否使用与当期相同的时间范围；不传由平台按 year 同月同日推断。"
                            "对比期与当期时间范围不同（自定义对比窗口）时必须传 false"
                        ),
                    },
                    "year_input_table_name": {
                        "type": "string",
                        "description": (
                            "同比对比期数据源表名（dat 风格视图，可带 DataCrawler. 前缀）。"
                            "对比期与当期不共用同一 timeRange/数据源时必须指定，"
                            "否则平台报“对比年份不使用相同的timeRange则需要指定对比年份所采用的数据源”"
                            "（典型：跨规划期分段对比，当期 pantype155 而 year=2025 需给 pantype145 表）"
                        ),
                    },
                    "year_input_db_source": {
                        "type": "string",
                        "description": (
                            "同比对比期数据源所属库（main/DataCrawler/publish），默认随 input_table_name "
                            "的库；仅 year_input_table_name 指定的表在另一个库时才需要传"
                        ),
                    },
                },
                "required": [
                    "start_time",
                    "end_time",
                    "input_table_name",
                    "year",
                    "area_type",
                    "report_time_type",
                ],
            },
        }

        super().__init__(
            name="airdata_calc_report_summary",
            description="Calc air quality report summary with YoY comparison via AirDataPlatform",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.3.0",
            requires_context=True,
        )

    def _maybe_fill_cross_caliber_compare(
        self,
        *,
        client: Any,
        data: list[dict[str, Any]],
        include_compare: bool,
        input_table_name: str,
        start_time: str,
        end_time: str,
        year: int,
        area_type: int,
        report_time_type: int,
        ns_type: int,
        region_area: dict[str, Any] | None,
        region_area_name: dict[str, Any] | None,
        need_keys: list[str] | None,
    ) -> dict[str, Any] | None:
        """同比对比期落在 145 口径时自动补查并回填同比；不适用返回 None"""
        if not include_compare or not data:
            return None
        compare_table = _cross_caliber_table(input_table_name)
        compare_start = _shift_date_year(start_time, year)
        compare_end = _shift_date_year(end_time, year)
        if not compare_table or not compare_start or not compare_end:
            return None
        try:
            compare_year = int(year)
        except (TypeError, ValueError):
            return None
        if compare_year >= CROSS_CALIBER_BOUNDARY_YEAR or _has_compare_values(data):
            return None

        compare_rows = client.calc_report_summary(
            start_time=compare_start,
            end_time=compare_end,
            input_table_name=compare_table,
            year=compare_year,
            area_type=int(area_type),
            report_time_type=int(report_time_type),
            ns_type=int(ns_type) if ns_type else 2,
            region_area=region_area,
            region_area_name=region_area_name,
            is_same_as_time_ranges=True,
        )
        if not compare_rows:
            note = (
                f"同比对比期（{compare_start} ~ {compare_end}）改查 145 表 {compare_table} 无数据，"
                "未回填同比字段"
            )
            return {
                "metadata": {
                    "compare_source": "missing_cross_caliber_145",
                    "compare_table_name": compare_table,
                    "compare_time_range": f"{compare_start} ~ {compare_end}",
                    "compare_missing": True,
                    "compare_note": note,
                },
                "summary": note,
            }

        requested = set(need_keys) if need_keys else None
        matched = _merge_cross_caliber_compare(data, compare_rows, requested)
        if not matched:
            note = (
                f"同比对比期（{compare_start} ~ {compare_end}）改查 145 表 {compare_table} "
                f"返回 {len(compare_rows)} 行，但未匹配当前统计行，未回填同比字段"
            )
            return {
                "metadata": {
                    "compare_source": "unmatched_cross_caliber_145",
                    "compare_table_name": compare_table,
                    "compare_time_range": f"{compare_start} ~ {compare_end}",
                    "compare_missing": True,
                    "compare_note": note,
                },
                "summary": note,
            }

        logger.info(
            "airdata_calc_report_summary_cross_caliber_compare",
            compare_table_name=compare_table,
            compare_time_range=f"{compare_start} ~ {compare_end}",
            matched_rows=matched,
        )
        note = (
            f"当期统计窗口属 155 口径，同比对比期（{compare_start} ~ {compare_end}）落在 145 口径，"
            f"已自动改查 145 表 {compare_table} 并对齐站点/区县/城市后计算同比"
        )
        return {
            "metadata": {
                "compare_source": "auto_cross_caliber_145",
                "compare_table_name": compare_table,
                "compare_time_range": f"{compare_start} ~ {compare_end}",
                "compare_note": note,
            },
            "summary": note,
        }

    async def execute(
        self,
        context: Optional["ExecutionContext"] = None,
        start_time: str = "",
        end_time: str = "",
        input_table_name: str = "",
        year: int = 0,
        area_type: int = 0,
        report_time_type: int = 8,
        ns_type: int = 2,
        region_area: dict[str, Any] | None = None,
        region_area_name: dict[str, Any] | None = None,
        need_keys: list[str] | None = None,
        include_compare: bool = False,
        is_rank: bool = False,
        is_same_as_time_ranges: bool | None = None,
        year_input_table_name: str = "",
        year_input_db_source: str = "",
        **kwargs,
    ) -> dict[str, Any]:
        logger.info(
            "airdata_calc_report_summary_start",
            start_time=start_time,
            end_time=end_time,
            input_table_name=input_table_name,
            year=year,
            area_type=area_type,
            report_time_type=report_time_type,
            include_compare=include_compare,
            is_rank=is_rank,
            need_keys=need_keys,
            is_same_as_time_ranges=is_same_as_time_ranges,
            year_input_table_name=year_input_table_name,
            year_input_db_source=year_input_db_source,
        )
        missing_report_params = [
            name for name, value in (
                ("start_time", start_time),
                ("end_time", end_time),
                ("input_table_name", input_table_name),
            ) if not str(value or "").strip()
        ]
        if missing_report_params:
            return self._failed(f"缺少必填参数: {', '.join(missing_report_params)}")
        try:
            client = get_airdata_platform_client()
            data = await asyncio.to_thread(
                client.calc_report_summary,
                start_time=start_time,
                end_time=end_time,
                input_table_name=input_table_name,
                year=year,
                area_type=int(area_type),
                report_time_type=int(report_time_type),
                ns_type=int(ns_type) if ns_type else 2,
                region_area=region_area,
                region_area_name=region_area_name,
                need_keys=need_keys,
                is_rank=bool(is_rank),
                is_same_as_time_ranges=is_same_as_time_ranges,
                year_input_table_name=year_input_table_name or None,
                year_input_db_source=year_input_db_source or None,
            )
            metadata = {
                "tool_name": self.name,
                "time_range": f"{start_time} ~ {end_time}",
                "input_table_name": input_table_name,
                "year": year,
                "area_type": area_type,
                "report_time_type": report_time_type,
                "ns_type": ns_type,
                "compare_year": year,
                "is_rank": bool(is_rank),
            }
            if is_same_as_time_ranges is not None:
                metadata["is_same_as_time_ranges"] = bool(is_same_as_time_ranges)
            if year_input_table_name:
                metadata["year_input_table_name"] = year_input_table_name

            if not data:
                return {
                    "status": "empty",
                    "success": True,
                    "data": [],
                    "metadata": {
                        **metadata,
                        "source_total": 0,
                        "total_records": 0,
                        "fetched_records": 0,
                        "preview_records": 0,
                        "returned_records": 0,
                        "written_records": 0,
                        "preview_truncated": False,
                        "truncated": False,
                        "message": "统计成功但无数据返回",
                    },
                    "summary": "报表统计完成但指定范围无数据",
                }

            compare_requested = bool(include_compare) or bool(
                need_keys and any(str(k).endswith(REPORT_COMPARE_SUFFIXES) for k in need_keys)
            )
            compare_failure_note = None
            try:
                cross_caliber_info = await asyncio.to_thread(
                    self._maybe_fill_cross_caliber_compare,
                    client=client,
                    data=data,
                    include_compare=compare_requested,
                    input_table_name=input_table_name,
                    start_time=start_time,
                    end_time=end_time,
                    year=year,
                    area_type=area_type,
                    report_time_type=report_time_type,
                    ns_type=ns_type,
                    region_area=region_area,
                    region_area_name=region_area_name,
                    need_keys=need_keys,
                )
            except Exception as exc:
                safe_error = sanitize_error_text(exc, limit=200) or "同比对比期补查失败"
                cross_caliber_info = None
                compare_failure_note = (
                    f"同比对比期补查失败：{safe_error}；本次仅返回当期统计，未回填同比字段"
                )
                metadata["compare_error"] = safe_error
                metadata["compare_missing"] = True
            cross_caliber_metadata = cross_caliber_info["metadata"] if cross_caliber_info else {}
            if cross_caliber_metadata:
                metadata.update(cross_caliber_metadata)

            # need_keys 显式指定时完全透传，不做剥离与投影；显式请求 PM2_5_Curr_ForNow_R1 时按原始全精度值计算
            explicit_keys = bool(need_keys)
            if explicit_keys and PM2_5_REPORT_COLUMN in need_keys:
                for row in data:
                    rounded = _round_bankers_1(row.get("PM2_5_Curr_ForNow"))
                    if rounded is not None:
                        row[PM2_5_REPORT_COLUMN] = rounded
            if explicit_keys or include_compare:
                filtered = data
            else:
                filtered = _strip_report_compare_fields(data)

            preview_rows = (
                filtered if explicit_keys else [_project_report_row(r, include_compare) for r in filtered]
            )
            if (
                compare_requested
                and not compare_failure_note
                and not cross_caliber_metadata.get("compare_missing")
                and not _has_compare_values(filtered)
            ):
                compare_failure_note = "本次请求了同比对比，但平台未返回任何对比期字段，未回填同比值"
                metadata["compare_missing"] = True
            total_fields = max(len(row) for row in filtered)
            preview_fields = max((len(row) for row in preview_rows), default=0)
            fields_omitted = not explicit_keys and preview_fields < total_fields
            full_count = len(filtered)

            preview_rows = _limit_report_preview(preview_rows)
            rows_truncated = full_count > len(preview_rows)

            file_path = None
            if context is not None and (rows_truncated or fields_omitted):
                data_shape = shape_from_records(filtered, full_count, source="inferred")
                file_path = context.save_data(
                    data=filtered,
                    schema="airdata_calc_report_summary",
                    metadata={
                        "source": "airdata_platform",
                        "time_range": f"{start_time} ~ {end_time}",
                        "input_table_name": input_table_name,
                        "year": year,
                        "area_type": area_type,
                        "report_time_type": report_time_type,
                        "include_compare": bool(include_compare) and not explicit_keys,
                        "columns": sorted(filtered[0].keys()) if filtered else [],
                        "record_count": full_count,
                        **cross_caliber_metadata,
                        "data_shape": data_shape,
                    },
                )

            metadata.update(
                {
                    "include_compare": bool(include_compare) and not explicit_keys,
                    "need_keys_passthrough": explicit_keys,
                    "source_total": full_count,
                    "total_records": full_count,
                    "fetched_records": full_count,
                    "preview_records": len(preview_rows),
                    "returned_records": len(preview_rows),
                    "written_records": full_count if file_path else 0,
                    "preview_truncated": rows_truncated,
                    "total_fields": total_fields,
                    "preview_fields": preview_fields,
                }
            )
            if rows_truncated:
                metadata["truncated"] = True
            if file_path:
                metadata["file_path"] = file_path
                metadata["data_shape"] = data_shape

            summary_parts = [f"报表统计成功，共 {full_count} 条"]
            if cross_caliber_info:
                summary_parts.append(cross_caliber_info["summary"])
            if compare_failure_note:
                summary_parts.append(compare_failure_note)
            if fields_omitted:
                if file_path:
                    summary_parts.append(
                        f"上下文仅展示 {preview_fields} 个常用当期字段，其余 {total_fields - preview_fields} 个统计项见落盘数据"
                    )
                else:
                    summary_parts.append(
                        f"上下文仅展示 {preview_fields} 个常用当期字段，其余 {total_fields - preview_fields} 个统计项未返回且未落盘"
                    )
            if explicit_keys:
                summary_parts.append(f"按 need_keys 原样返回 {preview_fields} 个字段")
            if rows_truncated:
                if file_path:
                    summary_parts.append(f"预览截断为 {len(preview_rows)} 条")
                else:
                    summary_parts.append(
                        f"预览截断为 {len(preview_rows)} 条，完整 {full_count} 条未落盘"
                    )
            if file_path:
                summary_parts.append(f"完整数据已保存为 {file_path}")

            partial = bool(compare_failure_note or metadata.get("compare_missing"))
            if partial:
                metadata["partial"] = True
            return {
                "status": "partial" if partial else "success",
                "success": True,
                "data": preview_rows,
                "metadata": metadata,
                "summary": "，".join(summary_parts),
                **({"file_path": file_path} if file_path else {}),
                **({"data_shape": data_shape} if file_path else {}),
            }
        except AirDataPlatformError as exc:
            return self._failed(str(exc))
        except Exception as exc:
            logger.error(
                "airdata_calc_report_summary_failed",
                error=str(exc),
                error_type=type(exc).__name__,
            )
            return self._failed(str(exc))

    def _failed(self, message: str) -> dict[str, Any]:
        safe_message = sanitize_error_text(message, limit=300) or "中台请求失败"
        return {
            "status": "failed",
            "success": False,
            "error": safe_message,
            "data": None,
            "metadata": {
                "tool_name": self.name,
            },
            "summary": f"报表统计失败: {safe_message}",
        }

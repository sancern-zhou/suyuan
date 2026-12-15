"""Read-only MySQL queries against the DataCrawler long-history monitoring database."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
import difflib
import re
from time import monotonic
from typing import Any, Dict, Optional, TYPE_CHECKING

import structlog
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.agent.context.data_shape import shape_summary_suffix
from app.tools.query.query_failure import describe_query_failure
from app.utils.error_sanitizer import sanitize_error_text
from app.utils.sql_validator import SQLValidator

if TYPE_CHECKING:
    from app.agent.context import ExecutionContext


logger = structlog.get_logger()


# DataCrawler（MySQL 8，采集库）：许昌本地长历史表 + 河南实时发布采集表（Ssfb*）。
# 注意：省平台"排名"无物理表——SsfbCityHourRank/SsfbCountyHourRank/SsfbCountyDayRank/
# SsfbSiteHourRank/SsfbSiteDayRank 是 cube 语义层对 Ssfb*Hour/Day 基表的窗口函数现算；
# SQL 兜底可直接对基表自写 RANK() OVER（MySQL 8），口径为升序并列、1=最优
#（与 Rank168CityMonthly 的倒序 1=最重 相反，勿混淆）。
CRAWLER_SQL_TABLES = [
    "StationHour",
    "CityHour",
    "StationDay",
    "CityDay",
    "CitySandDay",
    "CityYearPm25Avg",
    "Station",
    "SsfbCityHour",
    "SsfbCityDay",
    "SsfbSiteHour",
    "SsfbSiteDay",
    "SsfbCountyHour",
    "SsfbCountyDay",
    "SsfbCityRanking",
    "CountyMonthReport",
    "ProvinceMonthReport",
    "XuchangCityYearTarget",
    "XuchangCountyYearTarget",
    "HenanCityYearTarget",
    "Rank168CityMonthly",
    "TownStationData",
    "TownStationFiveMinute",
    "OfficeStationFiveMinute",
    "ShengkongStationHour",
    "HenanPlatformAqYearStat",
    "HenanPlatformAqMonthStat",
    "HenanPlatformAqAccumulateStat",
]

# 各表白名单对应的数据时间范围（实测），供 Agent 直接判断可查窗口、避免空查。
TABLE_TIME_RANGES: dict[str, str] = {
    "StationHour": "2016-01~2026-11-15，许昌 6 国控站逐小时（政府侧采集镜像，2026-11-15 起停更，勿用于最新值；"
                   "最新小时与 5 分钟实时数据走 execute_sql_query 的 dat_zhongda_station_hour/dat_zhongda_station_minute）",
    "CityHour": "2020-07 起，许昌市逐小时",
    "StationDay": "2018-09 起，许昌站点逐日",
    "CityDay": "2018-09 起，许昌市逐日",
    "CitySandDay": "2019-04 起，许昌市沙尘日清单（仅城市+日期，无数值列，累计约 200 天）",
    "CityYearPm25Avg": "2014-2025，许昌市 PM2.5 年均值（每年 1 行）",
    "Station": "许昌站点目录（覆盖有限，站名可能为空）",
    "SsfbCityHour": "2026-10-09 起，河南 18 城市组逐小时（含济源）",
    "SsfbCityDay": "2026-10-03 起，河南 18 城市组逐日（含济源）",
    "SsfbSiteHour": "2026-10-09 起，河南县级站逐小时（全省 18 市表，非仅许昌；"
                    "许昌仅禹州/襄城/鄢陵/长葛各 2 站入库；County 为全省短名，"
                    "示范区/开发区/城乡一体化示范区跨市同名，按 County 过滤必须带 City 条件）",
    "SsfbSiteDay": "2026-10-08 起，河南县级站逐日（全省 18 市表；County 跨市同名，"
                   "按 County 过滤示范区/开发区等必须带 City 条件）",
    "SsfbCountyHour": "2026-10-10 起，河南区县逐小时（189 区县含济源+功能区，"
                       "与省平台'区县'页签同源同口径；County/City 名称直接在行内；"
                       "County 使用短名如示范区/开发区/东城区；区县过程/对比优先 "
                       "xuchang_cube_metrics 的 SsfbCountyHour，避免误读基表重复行；"
                       "区县排名无物理表，可用窗口函数对基表现算；"
                       "全省表 County 简称跨市同名：示范区=许昌/濮阳/商丘/驻马店、"
                       "开发区=许昌/安阳/三门峡/驻马店，另有 8 市的城乡一体化示范区"
                       "与 5 市的高新区；按 County 过滤示范区/开发区等必须同时带 "
                       "City='许昌市'，许昌示范区没有'城乡一体化示范区'口径）",
    "SsfbCountyDay": "2026-10-09 起，河南区县逐日（次日白天陆续发布，个别区县偏晚靠回看补齐；"
                     "全省 18 市表，示范区/开发区/城乡一体化示范区 County 简称跨市同名，"
                     "按 County 过滤必须带 City 条件，许昌示范区口径=示范区）",
    "SsfbCityRanking": "2026-10-09 起（每日 06:10 对官方发布日值排序，仅 daily）",
    "CountyMonthReport": "2020-01 ~ 2026-09，许昌 10 县市区官方月报统计（剔除沙尘；"
                         "Scope=month 当月/cum 1-N月累计；重污染天 2023 起才有；"
                         "2020 年取自 2021 年月报同期列，SourceCol=prior）",
    "ProvinceMonthReport": "2025-12、2026-01~09 共 10 期河南省环境空气质量月报附表（官方口径："
                           "Level=city 19市(区)/district 88市辖区/county 101县市/province 全省；"
                           "Scope=month 当月/cum 1-N月累计；同比列 Xxx_YoY 为变化率）",
    "XuchangCityYearTarget": "2015-2026，许昌市年度目标 vs 实际（国家网考核定版；目标值唯一来源；"
                             "Year 过滤；无自动采集，随官方数据人工回补）",
    "XuchangCountyYearTarget": "2020-2025，许昌 10 县市区年度目标 vs 实际（官方考核剔沙尘定版；"
                               "2023 年重污染天与 CountyMonthReport 月报差 3~4 天系沙尘口径）",
    "HenanCityYearTarget": "2021-2025，河南 18 地市年度目标完成情况（省考核；优良天/重污染天"
                           " 2021/2022/2024 为天数、2023/2025 为比例%；2025 行未定稿）",
    "Rank168CityMonthly": "2026-01起，生态环境部 168 重点城市排名逐月+累计（01-07人工回补，"
                          "08起自动采集；PeriodType=month/cum；排名为倒序名次（*RankDesc）："
                          "1=污染最重，表述只按'倒序排名第N位（污染第N重）'口径，禁止换算"
                          "'第N好'、禁止得出'空气较好/最优'结论；仅用于全国排名与横向对比，"
                          "浓度绝对值以本地口径为准）",
    "TownStationData": "2024-01 起，许昌 76 乡镇站逐小时/逐日（IsHour=1 小时、0 日；"
                       "IsAudit=1 审核/0 原始，同站同刻各一行，聚合前必须先过滤口径；"
                       "-99 为无效值；日值约 2024-08 起；禹州 22 站 2026-11-19 起通讯中断；"
                       "数据现由许昌市空气质量管控平台替代抓取回写）；小时覆盖碎片化"
                       "（旧云平台断供史：部分月份仅约 1/4 天数，2026-05~08 整段缺失，"
                       "2026-09 起连续）——跨月历史对比勿假设连续覆盖，0 行多为真缺数",
    "TownStationFiveMinute": "2026-10-27 起，许昌乡镇站逐 5 分钟（滚动保留 30 天；"
                             "原始未审核口径，平台 5 分钟不发布 AQI 恒空；-99 为无效值）",
    "OfficeStationFiveMinute": "2026-11-23 起，许昌 31 办事处站5分钟与官方小时（仅 PM2.5/PM10 两因子；"
                                 "IsHour=0 五分钟、1 小时，必须过滤单一粒度与 IsAudit=0；"
                                 "滚动保留 30 天；AQI 需按 HJ633 推算并注明）",
    "ShengkongStationHour": "2026-11-23 起，许昌 8 省控站逐小时六参数（平台省控仅小时粒度；"
                              "2 个县'政府'站自 2026-04 起离线；滚动保留 30 天；AQI 需按 HJ633 推算并注明）",
    "HenanPlatformAqYearStat": "2020-2025，许昌市及9县市区年度统计（河南省城市空气质量大数据综合应用系统，"
                               "每日04:00同步；固定data_type='SK'、is_deduct=1，必须过滤单一standard；"
                               "非考核定版，年度考核仍以Xuchang*YearTarget为准）",
    "HenanPlatformAqMonthStat": "2020-01起，许昌市及9县市区自然月统计（省城市空气质量大数据综合应用系统本地副本；"
                                "固定data_type='SK'、is_deduct=1，必须过滤单一standard；补充官方月报缺期，非考核定版）",
    "HenanPlatformAqAccumulateStat": "许昌市及9县市区MTD/YTD累计（省城市空气质量大数据综合应用系统本地副本；"
                                     "固定data_type='SK'、is_deduct=1，必须过滤单一standard及period_type='mtd'/'ytd'；"
                                     "period_end为累计截止日，保留历史快照；非考核定版）",
}

MAX_LIMIT = 5000
DEFAULT_LIMIT = 50

# 时间窗口硬校验：日期参数整体越出表实际覆盖范围时直接拒绝，错误信息带可用区间与
# 最近可用日。覆盖范围用 MIN/MAX 探针获取并短缓存；探针失败 fail-open，不阻断原查询。
_TIME_COVERAGE_TTL_SECONDS = 300.0
_TIME_COLUMNS_TTL_SECONDS = 3600.0
_TIME_COVERAGE_CACHE: dict[tuple[str, str], tuple[date, date, float]] = {}
_TIME_COLUMNS_CACHE: dict[str, tuple[tuple[str, ...], float]] = {}
_TABLE_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DATE_LITERAL_RE = re.compile(
    r"'(\d{4}-\d{2}-\d{2})(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?'"
)

# 结果级口径标注：查询/查结构结果命中下列列名时，在 summary 末尾追加固定方向说明。
# 背景：Rank168CityMonthly 排名列带 Desc 后缀（倒序=按浓度从高到低，1=最差），
# 再在结果层强制注入方向说明，双保险防模型/用户误读为"第N好"。
COLUMN_CALIBER_NOTES: Dict[str, str] = {
    "compositeindexrankdesc": "倒序名次：1=污染最重（浓度最高），数值越大污染越轻。"
                              "表述规范：只说'倒序排名第N位（污染第N重）'，禁止换算为"
                              "'第N好/由好到差第N名'，禁止得出'空气较好/表现最优'类结论",
    "pm25rankdesc": "倒序名次：1=污染最重（浓度最高），数值越大污染越轻。"
                    "表述规范：只说'倒序排名第N位（污染第N重）'，禁止换算为"
                    "'第N好/由好到差第N名'，禁止得出'空气较好/表现最优'类结论",
}


# 全省同源 Ssfb 区县/站点表的跨市同名 County 简称（2026-12 实测 SsfbDimDistrict）。
# 背景：许昌示范区 NO2 曾被 County='示范区' 的 4 市混合均值稀释约 11 μg/m³，
# 且库里不存在"许昌市城乡一体化示范区"——该名是外地市功能区简称。
# 按 County 过滤下列简称且 SQL 未限定 City 时直接拒绝，防止跨市混算。
AMBIGUOUS_COUNTY_CITIES: dict[str, str] = {
    "示范区": "许昌市、濮阳市、商丘市、驻马店市",
    "城乡一体化示范区": "开封市、平顶山市、安阳市、鹤壁市、焦作市、漯河市、南阳市、周口市",
    "开发区": "许昌市、安阳市、三门峡市、驻马店市",
    "高新区": "郑州市、平顶山市、新乡市、南阳市、驻马店市",
}
_PROVINCE_WIDE_SSFB_TABLES = {"SsfbCountyHour", "SsfbCountyDay", "SsfbSiteHour", "SsfbSiteDay"}
_SQL_STRING_LITERAL_RE = re.compile(r"'([^']*)'")
_CITY_COLUMN_RE = re.compile(r"\bcity\b", re.IGNORECASE)


def _append_caliber_notes(summary: str, columns: Any) -> str:
    names = {str(column).strip().lower() for column in (columns or [])}
    notes: list[str] = []
    for note in dict.fromkeys(COLUMN_CALIBER_NOTES.get(name) for name in sorted(names)):
        if note:
            notes.append(note)
    if not notes:
        return summary
    return f"{summary} | 口径标注：{'；'.join(notes)}"


def _canonical_crawler_table(table: str) -> str:
    lowered = str(table).lower()
    for candidate in CRAWLER_SQL_TABLES:
        if candidate.lower() == lowered:
            return candidate
    return ""


def _extract_date_literals(sql: str, near_column: str = "") -> list[date]:
    """提取 SQL 中的 ISO 日期字符串字面量（只认 YYYY-MM-DD[ 时间]）。

    near_column 非空时只保留该列名附近（前后 120 字符）的字面量，避免把
    SELECT 标签、其他维度值里的日期误判成时间过滤条件。
    """
    text = sql or ""
    literals: list[date] = []
    for match in _DATE_LITERAL_RE.finditer(text):
        if near_column:
            window_start = max(0, match.start() - 120)
            window_end = min(len(text), match.end() + 120)
            window = text[window_start:window_end]
            if not re.search(rf"\b{re.escape(near_column)}\b", window, re.IGNORECASE):
                continue
        try:
            literals.append(date.fromisoformat(match.group(1)))
        except ValueError:
            continue
    return literals


def _coerce_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).date()
        except ValueError:
            try:
                return date.fromisoformat(value[:10])
            except ValueError:
                return None
    return None


def _reset_time_window_caches() -> None:
    """测试与配置热更新辅助。"""
    _TIME_COVERAGE_CACHE.clear()
    _TIME_COLUMNS_CACHE.clear()


_engine = None


def _get_engine():
    """Lazily create the shared async engine for the crawler MySQL database."""
    global _engine
    if _engine is None:
        from config.settings import settings

        # aiomysql 方言与 pool_pre_ping 不兼容（ping 缺 reconnect 参数），
        # 用较短的 pool_recycle 保证连接新鲜度。
        _engine = create_async_engine(
            settings.crawler_mysql_url,
            echo=False,
            pool_recycle=240,
            pool_timeout=30,
        )
    return _engine


class ExecuteCrawlerSQLQueryTool(LLMTool):
    """Execute read-only SQL against the DataCrawler MySQL long-history database."""

    def __init__(self) -> None:
        schema_description = (
            "大气监测采集库（MySQL）只读 SQL 查询工具：许昌本地长历史"
            "（站点/城市小时日、PM2.5 年均、沙尘日清单）+ 河南实时发布采集表"
            "（Ssfb*：18 城市组含济源小时/日/排名、许昌县级站）+ 官方月报/年度定版表。"
            "describe_table 查表结构（含数据时间范围），或 sql 执行 SELECT/CTE，二者二选一。"
            f"白名单表：{', '.join(CRAWLER_SQL_TABLES)}。只允许 SELECT（禁写/DDL/注释/多语句），"
            f"LIMIT 分页最大 {MAX_LIMIT} 条；不确定字段先 describe_table，禁查 information_schema。"
            "\n【查询优先级】常规指标、功能区区域过程/对比（示范区/开发区/东城区等"
            "用 SsfbCountyHour/Day）优先 xuchang_cube_metrics，不要对 SsfbCountyHour "
            "基表反复平均或自行去重；区县名用短名如示范区，非城乡一体化示范区；"
            "排名/最新值/县级站/乡镇站同样优先语义层；"
            "国控站日值（含昨日）优先 query_airdata_platform；国控站最近小时与 5 分钟实时数据"
            "走 execute_sql_query（dat_zhongda_station_hour/dat_zhongda_station_minute，实时在流）；"
            "本工具用于长历史、同比、跨年趋势与语义层未覆盖的明细"
            "（StationHour 镜像 2026-11-15 起停更，勿用于最新值）。"
            "\n【状态口径】用户未明确要求标况（标准状态/参比状态）时，仅查询并返回实况数据，不得并列返回两种口径；"
            "仅用户明确要求标况或实况/标况对比时才查标况并分别标注。状态口径与原始/审核、实时/定版、考核口径不得混同；"
            "数据源未说明差异原因时不得自行解释。"
            "\n【统计口径硬规则】月度/季度/年度等统计禁止从 CityDay/StationDay/Ssfb* 等明细自算："
            "许昌市及县市区当月MTD、当年截至某日YTD、完整月/年及官方报表缺期一律优先"
            "xuchang_cube_metrics 的 HenanPlatformAqMonth/Year/Accumulate（也可用本工具查同名Stat表，"
            "固定data_type='SK'、is_deduct=1、单一standard，累计另过滤period_type=mtd/ytd）；"
            "中台报表airdata_calc_report_summary不支持区县市，禁止调用或改查站点替代；"
            "河南官方月报 ProvinceMonthReport；许昌县市区已发布官方月报 CountyMonthReport；年均历史 CityYearPm25Avg；"
            "年度目标 XuchangCityYearTarget/XuchangCountyYearTarget/HenanCityYearTarget；"
            "168 城排名 Rank168CityMonthly。报表没有的口径如实说明，不得明细手算。"
            "\n【扣沙天】用 CitySandDay（仅城市+日期清单，无数值）过滤："
            "WHERE Date NOT IN (SELECT DayTime FROM CitySandDay)。"
            "\n【易错列名】StationHour 站点列=StationName；StationDay/CityDay 用 PositionName/Area。"
            "老表仅许昌单城市，Ssfb* 覆盖 18 城市，两套口径勿混算同比。"
            "\n示例：SELECT Date, Area, AQI, PM2_5 FROM CityDay "
            "WHERE Area LIKE '%许昌%' AND Date >= '2020-01-01' ORDER BY Date LIMIT 100"
        )
        function_schema = {
            "name": "execute_crawler_sql_query",
            "description": schema_description,
            "parameters": {
                "type": "object",
                "properties": {
                    "describe_table": {
                        "type": "string",
                        "enum": CRAWLER_SQL_TABLES,
                        "description": "查看白名单业务表的字段及一条样例；与 sql 二选一。",
                    },
                    "sql": {
                        "type": "string",
                        "description": "仅允许使用白名单表的 MySQL SELECT 或 WITH...SELECT 查询；与 describe_table 二选一。",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": MAX_LIMIT,
                        "default": DEFAULT_LIMIT,
                        "description": f"未在 SQL 中指定 LIMIT 时使用的返回上限；最大 {MAX_LIMIT}。",
                    },
                },
            },
        }
        super().__init__(
            name="execute_crawler_sql_query",
            description="Execute read-only MySQL queries against the DataCrawler long-history monitoring database",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True,
        )
        self.sql_validator = SQLValidator(
            max_limit=MAX_LIMIT,
            allowed_tables=CRAWLER_SQL_TABLES,
        )

    async def execute(
        self,
        context: Optional["ExecutionContext"] = None,
        describe_table: Optional[str] = None,
        sql: Optional[str] = None,
        limit: Optional[int] = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        del kwargs
        if bool(describe_table) == bool(sql):
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.name},
                "summary": "请且只能提供 describe_table 或 sql 其中一个参数。",
            }
        if describe_table is not None:
            return await self._describe_table(describe_table)
        return await self._execute_sql(sql or "", limit, context)

    async def _describe_table(self, table_name: str) -> dict[str, Any]:
        if table_name not in CRAWLER_SQL_TABLES:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.name},
                "summary": f"表 '{table_name}' 不在白名单中。可用表: {', '.join(CRAWLER_SQL_TABLES)}",
            }

        try:
            columns = await self._run_query(
                """
                SELECT column_name, data_type, is_nullable, column_default
                FROM information_schema.columns
                WHERE table_schema = DATABASE() AND table_name = :table_name
                ORDER BY ordinal_position
                """,
                {"table_name": table_name},
                tables=[table_name],
            )
            sample_rows = await self._run_query(
                f"SELECT * FROM {table_name} LIMIT 1", tables=[table_name]
            )
        except Exception as exc:
            logger.error("crawler_sql_describe_failed", table_name=table_name, error=str(exc))
            safe_error = sanitize_error_text(exc, limit=200) or "上游数据库错误"
            return {
                "status": "failed",
                "success": False,
                "error": safe_error,
                "data": None,
                "metadata": {"tool_name": self.name, "table": table_name},
                "summary": f"查询表结构失败: {safe_error}",
            }

        if not columns:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.name, "table": table_name},
                "summary": f"当前数据库中未找到白名单表 '{table_name}'。",
            }
        return {
            "status": "success",
            "success": True,
            "data": {
                "table_name": table_name,
                "columns": columns,
                "sample_data": sample_rows[0] if sample_rows else None,
                "time_range": TABLE_TIME_RANGES.get(table_name, "未登记"),
            },
            "metadata": {
                "tool_name": self.name,
                "table": table_name,
                "column_count": len(columns),
                "has_sample": bool(sample_rows),
            },
            "summary": _append_caliber_notes(
                f"表 {table_name} 共 {len(columns)} 个字段；已返回字段结构、一条样例与数据时间范围。",
                [column.get("column_name") for column in columns],
            ),
        }

    async def _execute_sql(
        self,
        sql: str,
        limit: Optional[int],
        context: Optional["ExecutionContext"],
    ) -> dict[str, Any]:
        normalized_sql = self.sql_validator.normalize_sql(sql)
        valid, error = self.sql_validator.validate(normalized_sql)
        if not valid:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.name},
                "summary": f"SQL 验证失败: {error}。字段不确定时请先调用 describe_table。",
            }

        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT
        ):
            message = f"limit 需为 1~{MAX_LIMIT} 的整数，收到: {limit!r}"
            return {
                "status": "failed",
                "success": False,
                "error": message,
                "data": None,
                "metadata": {"tool_name": self.name},
                "summary": message,
            }
        effective_limit = self._resolve_limit(limit)
        safe_sql, limit_error = self._sanitize_limit(normalized_sql, effective_limit)
        if limit_error:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.name},
                "summary": limit_error,
            }
        applied_match = re.search(r"\blimit\s+(\d+)\b", safe_sql, re.IGNORECASE)
        applied_limit = int(applied_match.group(1)) if applied_match else effective_limit

        referenced_tables = self.sql_validator.extract_tables(normalized_sql)

        caliber_error = self._guard_county_caliber(normalized_sql, referenced_tables)
        if caliber_error is not None:
            logger.info(
                "crawler_sql_ambiguous_county_rejected",
                table=caliber_error.get("county_caliber", {}).get("table"),
                counties=sorted(caliber_error.get("county_caliber", {}).get("ambiguous_counties", {})),
                session_id=getattr(context, "session_id", "unknown") if context else "unknown",
            )
            return caliber_error

        window_error = await self._guard_time_window(normalized_sql, referenced_tables)
        if window_error is not None:
            logger.info(
                "crawler_sql_time_window_rejected",
                table=window_error.get("time_range", {}).get("table"),
                requested_start=window_error.get("time_range", {}).get("requested_start"),
                requested_end=window_error.get("time_range", {}).get("requested_end"),
                coverage_start=window_error.get("time_range", {}).get("coverage_start"),
                coverage_end=window_error.get("time_range", {}).get("coverage_end"),
                session_id=getattr(context, "session_id", "unknown") if context else "unknown",
            )
            return window_error

        logger.info(
            "crawler_sql_query_start",
            sql_preview=normalized_sql[:200],
            limit=applied_limit,
            session_id=getattr(context, "session_id", "unknown") if context else "unknown",
        )
        try:
            rows = await self._run_query(safe_sql, tables=referenced_tables)
        except Exception as exc:
            logger.error("crawler_sql_query_failed", error=str(exc), sql_preview=normalized_sql[:200])
            original = getattr(exc, "orig", None)
            code = ""
            if original is not None and getattr(original, "args", None):
                code = str(original.args[0])
            sqlstate = str(
                getattr(original, "sqlstate", None)
                or getattr(exc, "sqlstate", "")
                or ""
            )
            if self._is_column_error(exc):
                safe_error = sanitize_error_text(exc, limit=200) or "上游数据库错误"
                summary = f"查询失败: {safe_error}。"
                hint = self._columns_hint(
                    referenced_tables,
                    unknown_column=self._unknown_column_name(exc),
                )
                if hint:
                    summary += (
                        "\n涉及表的真实字段（大小写以此为准，直接据此修正 SQL 重试，"
                        "无需再调用 describe_table）：\n" + hint
                    )
                else:
                    summary += "字段不确定时请先调用 describe_table。"
                error_code = "column_error"
            elif (
                code in {"1064", "1146"}
                or sqlstate.startswith("42")
                or any(
                    text in str(exc)
                    for text in ("Unknown table", "doesn't exist", "syntax", "Syntax error")
                )
            ):
                safe_error = sanitize_error_text(exc, limit=200) or "上游数据库错误"
                summary = (
                    f"查询失败: {safe_error}。语句未能通过数据库语法/名称解析，"
                    "请对照 describe_table 返回的真实表名/列名与 MySQL 方言改写。"
                )
                error_code = "statement_rejected"
            elif code in {"1264", "1265", "1292", "1366"} or sqlstate.startswith("22"):
                safe_error = sanitize_error_text(exc, limit=200) or "上游数据库错误"
                summary = (
                    f"查询失败: {safe_error}。参数值类型与列定义不符，"
                    "可用 describe_table 核对列类型后重写条件。"
                )
                error_code = "data_format_error"
            else:
                category = describe_query_failure(exc)
                safe_error = category
                summary = (
                    f"查询失败：{category}，本次无法确认是否有匹配记录。"
                    "本次失败与表结构无关，无需改写 SQL。"
                )
                error_code = "execution_failed"
            return {
                "status": "failed",
                "success": False,
                "error": safe_error,
                "data": None,
                "metadata": {
                    "tool_name": self.name,
                    "error_code": error_code,
                },
                "summary": summary,
            }

        result = self._format_result(
            rows, normalized_sql, applied_limit, context, tables=referenced_tables
        )
        if not rows:
            # 0 行不是执行失败，但也不是“有进展”：显式标 empty，让运行时把
            # 重复空查计入无进展熔断，而不是当作成功轮无限重试。
            result["status"] = "empty"
            result["empty_result"] = True
            if referenced_tables and len(referenced_tables) == 1:
                try:
                    diagnostic = await self._zero_row_diagnostic(
                        referenced_tables[0], normalized_sql
                    )
                except Exception as exc:
                    diagnostic = None
                    logger.info("crawler_sql_zero_row_probe_failed", error=str(exc))
                if diagnostic:
                    result["zero_row_diagnostic"] = diagnostic
                    verdict = diagnostic.get("text")
                    if verdict:
                        result["summary"] = "{} | 0 行判读：{}".format(
                            result.get("summary", ""), verdict
                        )
        return result

    @staticmethod
    def _is_column_error(exc: Exception) -> bool:
        """MySQL 1054 Unknown column / 1054 类错误识别。"""
        original = getattr(exc, "orig", None)
        if original is not None and getattr(original, "args", None):
            if str(original.args[0]) == "1054":
                return True
        text = str(exc)
        return "1054" in text or "Unknown column" in text

    @staticmethod
    def _unknown_column_name(exc: Exception) -> Optional[str]:
        """从 MySQL 1054 文案里解析未知列名（如 Unknown column 'DataTime'）。"""
        text = str(getattr(exc, "orig", None) or exc)
        match = re.search(r"Unknown column '([^']+)'", text)
        return match.group(1) if match else None

    def _columns_hint(
        self,
        tables: Optional[list],
        *,
        unknown_column: Optional[str] = None,
    ) -> str:
        """渲染涉及表的真实字段清单（优先取契约文件，逐表限量防刷屏）。

        命中 1054 时额外给出 difflib 最相近的真实列名（如 DataTime→TimePoint），
        让模型下一轮直接改对，而不是照原样重试或再走 describe_table。
        """
        from app.utils.table_contracts import table_columns

        lines: list[str] = []
        for table in (tables or [])[:4]:
            columns = table_columns(str(table))
            display_name = str(table)
            if not columns:
                # sql_validator.extract_tables 会把表名转小写，这里按大小写不敏感回查
                for candidate in CRAWLER_SQL_TABLES:
                    if candidate.lower() == str(table).lower():
                        columns = table_columns(candidate)
                        display_name = candidate
                        break
            if not columns:
                continue
            if unknown_column:
                close = difflib.get_close_matches(
                    str(unknown_column), list(columns), n=2, cutoff=0.5
                )
                if close:
                    lines.append(
                        f"未知列 '{unknown_column}'（表 {display_name}）疑似应为："
                        + "、".join(close)
                    )
                else:
                    lines.append(
                        f"未知列 '{unknown_column}'（表 {display_name}）不在契约中"
                    )
            rendered = ", ".join(columns)
            if len(rendered) > 700:
                rendered = rendered[:700] + " …"
            lines.append(f"{display_name}: {rendered}")
        return "\n".join(lines)

    @staticmethod
    def _resolve_limit(limit: Optional[int]) -> int:
        if limit is None:
            return DEFAULT_LIMIT
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            return DEFAULT_LIMIT
        return min(limit, MAX_LIMIT)

    @staticmethod
    def _sanitize_limit(sql: str, default_limit: int) -> tuple[str, Optional[str]]:
        if re.search(r"\b(fetch|offset)\b", sql, re.IGNORECASE):
            return "", "请仅使用 LIMIT 分页，不支持 FETCH 或 OFFSET。"
        if not re.search(r"\blimit\b", sql, re.IGNORECASE):
            return f"{sql.rstrip(' ;')} LIMIT {default_limit}", None

        limit_match = re.search(r"\blimit\s+(\d+)\b", sql, re.IGNORECASE)
        if not limit_match:
            return "", f"LIMIT 必须是 1 到 {MAX_LIMIT} 的整数。"
        limit_value = int(limit_match.group(1))
        if limit_value < 1:
            return "", "LIMIT 必须大于 0。"
        if limit_value <= MAX_LIMIT:
            return sql, None
        return (
            re.sub(r"\blimit\s+\d+\b", f"LIMIT {MAX_LIMIT}", sql, count=1, flags=re.IGNORECASE),
            None,
        )

    async def _run_query(
        self,
        sql: str,
        parameters: Optional[dict[str, Any]] = None,
        tables: Optional[list[str]] = None,
    ) -> list[dict[str, Any]]:
        async with _get_engine().connect() as connection:
            result = await connection.execute(text(sql), parameters or {})
            return [self._serialize_row(dict(row)) for row in result.mappings()]

    async def _time_columns_for(self, canonical_table: str) -> tuple[str, ...]:
        """返回表的时间列（契约优先，缺失时查 information_schema），带短缓存。"""
        now = monotonic()
        cached = _TIME_COLUMNS_CACHE.get(canonical_table)
        if cached and cached[1] > now:
            return cached[0]

        from app.utils.table_contracts import load_table_contracts

        contracts = load_table_contracts() or {}
        info = (contracts.get("tables") or {}).get(canonical_table) or {}
        columns = tuple(
            str(name) for name in (info.get("time_columns") or [])
            if _TABLE_IDENTIFIER_RE.fullmatch(str(name))
        )
        if not columns:
            try:
                rows = await self._run_query(
                    "SELECT column_name AS c FROM information_schema.columns "
                    "WHERE table_schema = DATABASE() AND table_name = :tbl "
                    "AND data_type IN ('datetime', 'date', 'timestamp') "
                    "ORDER BY ordinal_position",
                    {"tbl": canonical_table},
                    tables=[canonical_table],
                )
                columns = tuple(
                    str(row["c"]) for row in rows
                    if row.get("c") and _TABLE_IDENTIFIER_RE.fullmatch(str(row["c"]))
                )
            except Exception:
                return ()

        if columns:
            _TIME_COLUMNS_CACHE[canonical_table] = (columns, now + _TIME_COLUMNS_TTL_SECONDS)
        return columns

    async def _table_time_coverage(
        self, canonical_table: str, time_column: str
    ) -> Optional[tuple[date, date]]:
        key = (canonical_table, time_column)
        now = monotonic()
        cached = _TIME_COVERAGE_CACHE.get(key)
        if cached and cached[2] > now:
            return cached[0], cached[1]

        rows = await self._run_query(
            "SELECT MIN({col}) AS a, MAX({col}) AS b FROM {tbl}".format(
                col=time_column, tbl=canonical_table
            ),
            tables=[canonical_table],
        )
        if not rows:
            return None
        start = _coerce_date(rows[0].get("a"))
        end = _coerce_date(rows[0].get("b"))
        if start is None or end is None or start > end:
            return None
        _TIME_COVERAGE_CACHE[key] = (start, end, now + _TIME_COVERAGE_TTL_SECONDS)
        return start, end

    async def _guard_time_window(
        self, sql: str, referenced_tables: list[str]
    ) -> Optional[dict[str, Any]]:
        """单表日期查询的时间窗口硬校验。

        只有同时满足“单张白名单表 + SQL 引用时间列 + 存在 ISO 日期字面量”才检查；
        请求日期整体早于/晚于表实际覆盖范围时直接拒绝，避免模型逐日回退空查。
        任何探针异常一律 fail-open。
        """
        if len(referenced_tables) != 1:
            return None
        canonical = _canonical_crawler_table(referenced_tables[0])
        if not canonical:
            return None
        literals = _extract_date_literals(sql)
        if not literals:
            return None

        try:
            time_columns = await self._time_columns_for(canonical)
            if not time_columns:
                return None
            time_column = next(
                (
                    column for column in time_columns
                    if re.search(rf"\b{re.escape(column)}\b", sql, re.IGNORECASE)
                ),
                "",
            )
            if not time_column:
                return None
            literals = _extract_date_literals(sql, near_column=time_column)
            if not literals:
                return None
            coverage = await self._table_time_coverage(canonical, time_column)
        except Exception as exc:  # noqa: BLE001 - 守卫探针失败不阻断原查询
            logger.info(
                "crawler_sql_time_window_guard_failed",
                table=canonical,
                error=str(exc),
            )
            return None

        if coverage is None:
            return None
        coverage_start, coverage_end = coverage
        requested_start, requested_end = min(literals), max(literals)
        if requested_end < coverage_start or requested_start > coverage_end:
            return self._time_window_error(
                canonical,
                time_column,
                coverage_start,
                coverage_end,
                requested_start,
                requested_end,
            )
        return None

    @staticmethod
    def _time_window_error(
        canonical_table: str,
        time_column: str,
        coverage_start: date,
        coverage_end: date,
        requested_start: date,
        requested_end: date,
    ) -> dict[str, Any]:
        if requested_end < coverage_start:
            direction = "早于"
            suggested = coverage_start
        else:
            direction = "晚于"
            suggested = coverage_end
        return {
            "status": "failed",
            "success": False,
            "data": None,
            "error_code": "time_window_out_of_range",
            "metadata": {
                "tool_name": "execute_crawler_sql_query",
                "table": canonical_table,
                "time_range": {
                    "coverage_start": coverage_start.isoformat(),
                    "coverage_end": coverage_end.isoformat(),
                    "requested_start": requested_start.isoformat(),
                    "requested_end": requested_end.isoformat(),
                    "suggested_date": suggested.isoformat(),
                },
            },
            "summary": (
                f"时间窗口校验未通过：请求日期 {requested_start.isoformat()} ~ "
                f"{requested_end.isoformat()} 全部{direction}表 {canonical_table} 的实际数据"
                f"覆盖 {coverage_start.isoformat()} ~ {coverage_end.isoformat()}，继续执行只会"
                f"得到 0 行。请直接改用覆盖区间内的日期（最近可用日 {suggested.isoformat()}），"
                "或换用覆盖该时段的历史表；不要逐日回退试探。"
            ),
            "time_range": {
                "table": canonical_table,
                "column": time_column,
                "coverage_start": coverage_start.isoformat(),
                "coverage_end": coverage_end.isoformat(),
                "requested_start": requested_start.isoformat(),
                "requested_end": requested_end.isoformat(),
                "suggested_date": suggested.isoformat(),
            },
        }

    def _guard_county_caliber(
        self, sql: str, referenced_tables: list[str]
    ) -> Optional[dict[str, Any]]:
        """全省 Ssfb 表的跨市同名区县硬校验。

        SsfbCounty*/SsfbSite* 覆盖河南 18 市，County 使用全省短名：示范区/开发区/
        城乡一体化示范区/高新区被多个市共用（许昌示范区是简称"示范区"，无
        "城乡一体化示范区"口径）。SQL 按 County 过滤这些简称但全文未引用 City
        列时直接拒绝，要求补 City 条件（错误信息给出同名市清单，可自愈）。
        纯静态检查，不访问数据库，无 fail-open 风险。
        """
        if len(referenced_tables) != 1:
            return None
        canonical = _canonical_crawler_table(referenced_tables[0])
        if canonical not in _PROVINCE_WIDE_SSFB_TABLES:
            return None
        if _CITY_COLUMN_RE.search(sql):
            return None
        literals = {
            match.group(1).strip()
            for match in _SQL_STRING_LITERAL_RE.finditer(sql)
        }
        ambiguous = sorted(literals & set(AMBIGUOUS_COUNTY_CITIES))
        if not ambiguous:
            return None
        owners = "；".join(
            f"{name}={AMBIGUOUS_COUNTY_CITIES[name]}" for name in ambiguous
        )
        return {
            "status": "failed",
            "success": False,
            "data": None,
            "error_code": "ambiguous_county_missing_city",
            "metadata": {
                "tool_name": "execute_crawler_sql_query",
                "table": canonical,
                "ambiguous_counties": {
                    name: AMBIGUOUS_COUNTY_CITIES[name].split("、")
                    for name in ambiguous
                },
            },
            "summary": (
                "区县口径校验未通过：Ssfb* 为全省 18 市同源表，County 简称跨市同名"
                f"（{owners}）。当前 SQL 未限定 City，直接执行会把外地同名区县与"
                "目标市混算——真实案例：许昌示范区 NO2 被同名 4 市均值稀释约 "
                "11 μg/m³，且许昌示范区不存在'城乡一体化示范区'口径。请在 WHERE "
                "中补充 City 条件：单市用 City='许昌市'，跨市对比用 City IN (...) "
                "并按 City 分组输出；做全市域排名时也请显式写出城市集合。"
            ),
            "county_caliber": {
                "table": canonical,
                "ambiguous_counties": {
                    name: AMBIGUOUS_COUNTY_CITIES[name].split("、")
                    for name in ambiguous
                },
            },
        }

    # 0 行实体探针优先匹配的维度列名（不同表命名不一致，按契约实际列名命中）。
    _ENTITY_COLUMN_PRIORITY = (
        "Tsno",
        "SiteID",
        "SiteId",
        "SiteName",
        "StationName",
        "County",
    )
    # 契约未覆盖的表（如 TownStationData/OfficeStationFiveMinute 等采集表）用
    # 这份常见实体列名兜底，仍需与 SQL 中实际出现的列名逐字匹配。
    _FALLBACK_ENTITY_COLUMNS = (
        "Tsno",
        "SiteID",
        "SiteId",
        "SiteName",
        "StationName",
        "StationCode",
        "County",
        "City",
        "GroupID",
    )

    async def _zero_row_diagnostic(self, table: str, sql: str) -> dict[str, Any]:
        """0 行结果的可用性判读：表级覆盖 + 逐实体时间边界，返回结构化诊断。

        仅对单表白名单查询触发。探针失败一律 fail-open，不影响原结果。
        诊断包含：时间列覆盖、近 12 个月逐月行数、SQL 中命中实体（如 Tsno）
        的 MIN/MAX 时间，帮助模型区分“窗口内真缺数/实体已离线”与“口径/参数问题”。
        """
        canonical = _canonical_crawler_table(table)
        if not canonical:
            return {}
        time_cols = await self._time_columns_for(canonical)
        if not time_cols:
            return {}
        time_col = time_cols[0]

        range_rows = await self._run_query(
            "SELECT MIN({col}) AS a, MAX({col}) AS b, COUNT(*) AS n FROM {tbl}".format(
                col=time_col, tbl=canonical
            ),
            tables=[canonical],
        )
        if not range_rows:
            return {}
        a, b, n = range_rows[0].get("a"), range_rows[0].get("b"), range_rows[0].get("n") or 0
        if not n:
            text = "表 {} 当前整表无数据：请核对表名与口径，或该数据源尚未入库。".format(canonical)
            return {"table": canonical, "time_column": time_col, "rows": 0, "text": text}

        parts: list[str] = [
            "表 {} 实际数据覆盖 {} ~ {}（共 {} 行）。".format(canonical, a, b, n)
        ]
        months: Optional[dict[str, int]] = None
        try:
            month_rows = await self._run_query(
                "SELECT DATE_FORMAT({col}, '%Y-%m') AS m, COUNT(*) AS n FROM {tbl} "
                "WHERE {col} >= DATE_SUB(:b, INTERVAL 11 MONTH) GROUP BY m ORDER BY m".format(
                    col=time_col, tbl=canonical
                ),
                {"b": b},
                tables=[canonical],
            )
        except Exception:
            month_rows = []
        if month_rows:
            months = {str(r["m"]): int(r["n"]) for r in month_rows}
            pairs = ", ".join("{}:{}".format(r["m"], r["n"]) for r in month_rows)
            parts.append("近 12 个月逐月行数（全表全口径，未按你的 WHERE 过滤）：{}。".format(pairs))

        entity_probe = await self._probe_entity_coverage(canonical, time_col, sql)
        if entity_probe:
            parts.append(entity_probe["text"])

        parts.append(
            "判读：先核对上面的实体最后时间与时间列覆盖，再决定是否调整；"
            "若目标实体最后时间早于查询窗口或已离线/断供，应直接报告数据缺口（列明最后有效时间），"
            "不要用相同条件重复查询；仅当确认是口径组合（如 IsHour/IsAudit）缺失时才调整过滤。"
        )
        diagnostic: dict[str, Any] = {
            "table": canonical,
            "time_column": time_col,
            "coverage": {"min": a, "max": b, "rows": n},
            "text": "".join(parts),
        }
        if months is not None:
            diagnostic["months"] = months
        if entity_probe:
            diagnostic["entities"] = entity_probe.get("entities")
            diagnostic["entity_column"] = entity_probe.get("entity_column")
        return diagnostic

    async def _probe_entity_coverage(
        self, table: str, time_col: str, sql: str
    ) -> Optional[dict[str, Any]]:
        """探针：SQL 中出现的实体（如 Tsno）各自在库内的 MIN/MAX 时间。

        维度列取自表契约 dimension_columns；实体值从 SQL 字符串字面量提取
        （排除日期字面量），精确值走 IN、`%`/`_` 通配走 LIKE。全部走绑定参数。
        """
        try:
            from app.utils.table_contracts import load_table_contracts

            contracts = load_table_contracts() or {}
            info = (contracts.get("tables") or {}).get(table) or {}
            dims = [
                str(name)
                for name in (info.get("dimension_columns") or [])
                if _TABLE_IDENTIFIER_RE.fullmatch(str(name))
            ]
        except Exception:
            dims = []
        present = [c for c in dims if re.search(rf"\b{re.escape(c)}\b", sql, re.IGNORECASE)]
        if not present:
            # 契约缺失时的兜底：只认 SQL 里确实出现了的常见实体列名。
            present = [
                c
                for c in self._FALLBACK_ENTITY_COLUMNS
                if _TABLE_IDENTIFIER_RE.fullmatch(c)
                and re.search(rf"\b{re.escape(c)}\b", sql, re.IGNORECASE)
            ]
        if not present:
            return None

        entity_col = ""
        for preferred in self._ENTITY_COLUMN_PRIORITY:
            match = next((c for c in present if c.lower() == preferred.lower()), None)
            if match:
                entity_col = match
                break
        if not entity_col:
            entity_col = present[0]

        values: list[str] = []
        for literal in _SQL_STRING_LITERAL_RE.findall(sql or ""):
            value = literal.strip()
            if not value or len(value) > 64:
                continue
            if re.match(r"^\d{4}-\d{2}-\d{2}", value):
                continue
            if value not in values:
                values.append(value)
        values = values[:200]
        if not values:
            return None

        exact_values = [v for v in values if "%" not in v and "_" not in v]
        like_patterns = [v for v in values if "%" in v or "_" in v][:20]
        clauses: list[str] = []
        parameters: dict[str, Any] = {}
        if exact_values:
            clauses.append(f"{entity_col} IN :exact_values")
            parameters["exact_values"] = exact_values
        for index, pattern in enumerate(like_patterns):
            clauses.append(f"{entity_col} LIKE :like_pattern_{index}")
            parameters[f"like_pattern_{index}"] = pattern
        if not clauses:
            return None

        # 若原查询限定了 IsHour/IsAudit 口径，探针沿用同一口径，避免把
        # “小时值已断、但日值仍在回写”混在一起而误判最后时间。
        caliber_clauses: list[str] = []
        for column, flag in (("IsHour", "IsHour"), ("IsAudit", "IsAudit")):
            match = re.search(rf"\b{flag}\s*=\s*'?([01])'?", sql or "", re.IGNORECASE)
            if match:
                caliber_clauses.append(f"{column} = {match.group(1)}")
        where_sql = "(" + " OR ".join(clauses) + ")"
        if caliber_clauses:
            where_sql += " AND " + " AND ".join(caliber_clauses)

        statement_sql = (
            f"SELECT {entity_col} AS e, MIN({time_col}) AS a, MAX({time_col}) AS b, "
            f"COUNT(*) AS n FROM {table} WHERE {where_sql} "
            f"GROUP BY {entity_col} ORDER BY {entity_col}"
        )
        statement = text(statement_sql)
        if exact_values:
            statement = statement.bindparams(bindparam("exact_values", expanding=True))
        try:
            async with _get_engine().connect() as connection:
                result = await connection.execute(statement, parameters)
                rows = [self._serialize_row(dict(row)) for row in result.mappings()]
        except Exception as exc:
            logger.info(
                "crawler_sql_entity_probe_failed", table=table, error=str(exc)
            )
            return None
        if not rows:
            return None

        requested = _extract_date_literals(sql or "")
        requested_start = min(requested) if requested else None
        entity_parts: list[str] = []
        stale_count = 0
        for row in rows[:12]:
            entity_parts.append(
                "{} 最后 {}（{}行）".format(row.get("e"), row.get("b"), row.get("n"))
            )
            if requested_start is not None:
                last_date = _coerce_date(row.get("b"))
                if last_date is not None and last_date < requested_start:
                    stale_count += 1
        text_parts = [
            "实体时间边界（按 {}）：{}{}。".format(
                entity_col,
                "；".join(entity_parts),
                " 等{}个".format(len(rows)) if len(rows) > 12 else "",
            )
        ]
        if requested_start is not None:
            text_parts.append(
                "其中 {} 个实体最后时间早于查询窗口起点 {}，说明目标实体在该表无此窗口数据"
                "（可能离线或断供）。".format(stale_count, requested_start.isoformat())
            )
        return {
            "entity_column": entity_col,
            "entities": rows,
            "text": "".join(text_parts),
        }

    def _format_result(
        self,
        rows: list[dict[str, Any]],
        sql: str,
        limit: int,
        context: Optional["ExecutionContext"],
        tables: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        columns = list(rows[0]) if rows else []
        data_shape = self._build_data_shape(columns, rows, len(rows), tables)
        hit_limit = bool(rows) and len(rows) >= limit
        hit_note = ""
        externalize_failed = False
        if hit_limit:
            hit_note = (
                f"（命中 LIMIT {limit} 行上限，可能还有更多记录；"
                f"可增大 limit（上限 {MAX_LIMIT}）或缩小筛选范围）"
            )
        if context and len(rows) > 24:
            try:
                data_id = context.save_data(
                    data=rows,
                    schema="crawler_sql_query_result",
                    metadata={
                        "database": "datacrawler_mysql",
                        "sql": sql,
                        "row_count": len(rows),
                        "columns": columns,
                        "limit": limit,
                        "data_shape": data_shape,
                    },
                )
                if not data_id:
                    raise RuntimeError("save_data returned no resource path")
                sample = rows[:12] + rows[-12:]
                return {
                    "status": "success",
                    "success": True,
                    "data": sample,
                    "data_id": data_id,
                    "count": len(rows),
                    "sample_count": len(sample),
                    "summary": _append_caliber_notes(
                        f"查询到 {len(rows)} 条记录，本次取得的数据已保存为 {data_id}"
                        f"（可用 load_data 读取），当前返回 {len(sample)} 条样例。{hit_note}"
                        f"{shape_summary_suffix(data_shape)}",
                        columns,
                    ),
                    "data_shape": data_shape,
                    "metadata": {
                        "tool_name": self.name,
                        "columns": columns,
                        "row_count": len(rows),
                        "row_limit": limit,
                        "hit_limit": hit_limit,
                        "result_is_likely_truncated": hit_limit,
                        "externalized": True,
                    },
                }
            except Exception as exc:
                logger.warning("crawler_sql_externalize_failed", error=str(exc))
                externalize_failed = True
                externalize_note = (
                    "完整结果落盘失败，以下直接返回本次取得的全部 "
                    f"{len(rows)} 条记录。"
                )
        else:
            externalize_note = ""

        return {
            "status": "empty" if not rows else "success",
            "success": True,
            "data": rows,
            "count": len(rows),
            "summary": _append_caliber_notes(
                f"查询到 {len(rows)} 条记录。{hit_note}{externalize_note}"
                f"{shape_summary_suffix(data_shape)}",
                columns,
            ),
            "data_shape": data_shape,
            "metadata": {
                "tool_name": self.name,
                "columns": columns,
                "row_count": len(rows),
                "row_limit": limit,
                "hit_limit": hit_limit,
                "result_is_likely_truncated": hit_limit,
                "externalized": False,
                **({"externalize_failed": True} if externalize_failed else {}),
            },
        }

    def _build_data_shape(
        self,
        columns: list[str],
        rows: list[dict[str, Any]],
        row_count: int,
        tables: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """库侧精确类型优先（表契约），派生/跨表列回退样本推断。"""
        from app.agent.context.data_shape import (
            build_data_shape,
            infer_column_types,
        )
        from app.utils.table_contracts import (
            table_column_types,
        )

        exact_types: dict[str, str] = {}
        for table_name in tables or CRAWLER_SQL_TABLES:
            exact_types.update(table_column_types(str(table_name)))
        inferred_types = infer_column_types(rows, columns)
        columns_with_types = {
            str(name): exact_types.get(str(name)) or inferred_types.get(str(name), "str")
            for name in columns
        }
        source = "db" if exact_types else "inferred"
        return build_data_shape(columns_with_types, row_count, source)

    @staticmethod
    def _serialize_row(row: dict[str, Any]) -> dict[str, Any]:
        return {key: ExecuteCrawlerSQLQueryTool._serialize_value(value) for key, value in row.items()}

    @staticmethod
    def _serialize_value(value: Any) -> Any:
        if isinstance(value, (datetime, date, time)):
            return value.isoformat()
        if isinstance(value, Decimal):
            return float(value)
        if isinstance(value, bytes):
            return value.hex()
        return value

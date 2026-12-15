"""
通用SQL执行工具

支持Agent直接执行SQL查询语句访问SQL Server历史数据库。
复用SQLValidator进行安全验证。
"""

from dataclasses import dataclass, field
from difflib import get_close_matches
from typing import Dict, Any, Optional, TYPE_CHECKING, List
import asyncio
import re
import pyodbc
import structlog

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.agent.context.data_shape import (
    build_data_shape,
    infer_column_types,
    shape_summary_suffix,
)
from app.tools.query.query_failure import describe_query_failure
from app.utils.sql_validator import SQLValidator

if TYPE_CHECKING:
    from app.agent.context import ExecutionContext


logger = structlog.get_logger()


MONITORING_SQL_TABLES = [
    'era5_reanalysis_data',
    'observed_weather_data',
    'weather_stations',
    'weather_data_cache',
    'fire_hotspots',
    'dust_forecasts',
    'dust_events',
    'air_quality_forecast',
    'city_aqi_publish_history',
    'CityDayAQIPublishHistory',
    'CityAQIPublishHistory',
    'CurrentAirQuality',
    'OpenMeteoAirQualityForecast72h',
    'dbo.OpenMeteoAirQualityForecast72h',
    'dat_weather_hour',
    'dat_zhongda_station_minute',
    'dat_zhongda_station_hour',
    'dat_zhongda_city_hour',
    'WeatherForecast7Day',
    'city_168_statistics_new_standard',
    'city_168_statistics_old_standard',
    'province_statistics_new_standard',
    'province_statistics_old_standard',
    'noise_city_compliance_monthly',
    'noise_city_compliance_daily',
    'qc_history',
    'quality_control_records',
    'analysis_history',
    'BSD_STATION',
    'information_schema.columns',
    'information_schema.tables',
]

# 项目专属表目录（如许昌问数的受限子集）经 projects/<id>/project.yaml 的
# backend.tool_options.execute_sql_query.allowed_tables 注入，共享层不再内置
# 任何项目的白名单分支。


AIR_QUALITY_SCHEMA_GUIDE = (
    "\n\n【高频表口径规则】字段清单用 describe_table 获取，此处只列硬规则。"
    "城市/区划名称与代码从项目上下文获取，不得把 {city_name}/{city_code} 模板变量原样写进 SQL；"
    "不同表的城市字段不同，禁止跨表套用字段名。"
    "\n【数据源优先级】城市小时优先中大审核表 dat_zhongda_city_hour（滞后约1天），"
    "覆盖不足再用 CityAQIPublishHistory 补最新；城市日仅 CityDayAQIPublishHistory；"
    "站点5分钟数据中大独有。"
    "\n【字段陷阱】PM2.5 列名=PM2_5（非 PM25）；日值列带 _24h 后缀（臭氧为 O3_8h_24h）；"
    "中大表城市字段=area、站点=station_code、时间=time_point，须过滤 data_table_type='Act' "
    "AND parameter_type='gp'；无效值站点表 -99 / 城市表 -999，统计前必须排除；"
    "质量标记列（*_mark）非空表示带标记值，慎用于统计；dat_zhongda_city_hour 查 2026 年数据"
    "必须加 data_type_plan='155th'（用错规划期返回空）；city_168/province_statistics 同名双标准表注意新旧。"
)


def _load_sql_tool_options(project_id: str | None) -> dict[str, Any]:
    """读取项目 backend.tool_options 中的 execute_sql_query 覆盖。

    支持 keys：allowed_tables（表白名单整体替换）、exclude_tables（大小写不敏感剔除，
    自动连带 dbo. 前缀形式）、schema_description（工具描述整体替换）、
    alternate_table_hints（table->hint 软路由字典）。项目专属表目录与路由文案只允许
    出现在 projects/<id>/project.yaml；未配置时使用共享默认（MONITORING_SQL_TABLES）。
    """
    try:
        from app.project_config.loader import load_project_context
        from config.settings import settings

        resolved = project_id or settings.project_id
        manifest = load_project_context(resolved).manifest
        return manifest.backend.tool_options.get("execute_sql_query") or {}
    except Exception as exc:
        logger.warning("execute_sql_query_tool_options_unavailable", error=str(exc))
        return {}


# describe_table 结果中注入的表级口径注记：写明建表机制推导出的查询硬规则，
# 让模型一次写对 SQL，不做防御性冗余查询（如对唯一索引表再去重）。
TABLE_CALIBER_NOTES = {
    "XuchangNmcHourlyWeatherForecast": (
        "口径注记：本表 (station_id, forecast_time) 唯一（唯一索引 + MERGE upsert），"
        "每个预报时刻只保留最新起报的一行，publish_time 即该行当前起报时点——"
        "查询无需按 publish_time 去重，不要写 MAX(publish_time) 子查询或 JOIN；"
        "远期时段 publish_time 停留在较早起报属正常（NMC 滚动翻新，近端新、远端旧）。"
    ),
}


@dataclass
class OpsSQLContract:
    """项目侧注入的运维源库查询契约。

    共享工具只提供通用加载/校验机制（SELECT-only、白名单、describe_table、
    行数上限、结果元数据）；具体表清单与业务说明由项目 provider 注入
    （如广东由 data-ops access_policy 契约派生），避免在共享层维护项目表清单。

    - allowed_tables: 源库白名单表名（源库原名，大小写敏感）
    - schema_description: 工具描述中的路由与白名单说明（渐进式：长尾表靠 describe_table）
    - table_notes: 小写表名 -> 注入 describe_table 结果的表级业务说明
      （业务键/时间字段/查询红线；错误与空结果互斥语义等）
    - table_guides: 小写表名 -> 中文速查（表的中文名）。提供后 describe_table='tables'
      返回全量表目录，单表 describe 的表头带中文名，未知表名错误改为相近表名/中文名
      并指向目录，不再向模型倾倒裸白名单。
    - table_groups: 分组标签 -> 表名列表（目录的展示分组与顺序；未列入的表归入"其他"）。
    - data_source_label: 查询成功结果 metadata.data_source 的标识
    """

    allowed_tables: List[str]
    schema_description: str
    table_notes: Dict[str, str] = field(default_factory=dict)
    table_guides: Dict[str, str] = field(default_factory=dict)
    table_groups: Dict[str, List[str]] = field(default_factory=dict)
    data_source_label: str = "source_sqlserver"


OPS_SQL_TABLES = [
    # 系统管理
    'sys_user',
    'sys_department',
    'wfl_workflow',
    'wfl_task',
    # 运维工单与站点设备基础信息
    'working_orders',
    'working_order_details',
    'wo_commonfile_links',
    'WO_COMMONFILE',
    'base_station',
    'base_station_sup',
    'base_device',
    'base_user_station',
    'base_department_station',
    'base_contract_station',
    'BSD_STATION',
    # 周检表
    'RF_W_GASEOUSCHECK_CO',
    'RF_W_GASEOUSCHECK_NOX',
    'RF_W_GASEOUSCHECK_O3',
    'RF_W_GASEOUSCHECK_SO2',
    'RF_W_GrainCalibrationCheck_PM10',
    'RF_W_GrainCalibrationCheck_PM25',
    'RF_W_GrainCalibrationCheckAttach',
    'RF_W_INSPECTION',
    'RF_W_INSPECTIONSUMMARY',
    'RF_W_LONGOPTICALPATH',
    'RF_W_OTHERDEVICECHECK',
    'RF_W_PMCHECK',
    'RF_W_STANDARD_ALL',
    # 双周表
    'RF_TW_CleanCuttingHead',
    'RF_TW_PmFlowCalibrate',
    'RF_TW_PmFlowCheck',
    # 月检表
    'RF_M_GASEOUSCALICHECK',
    'RF_M_GASEOUSCALIDEVICECHECK',
    'RF_M_GASEOUSFLOWCHECK',
    'RF_M_MANUALCOMPARISON',
    'RF_M_MANUALCOMPARISONDETAIL',
    'RF_M_MEMBRANEWEIGHING',
    'RF_M_PMDEVICEMAINTAIN',
    'RF_M_STATIONDEVICEMAINTAIN',
    'RF_M_StationMaintainCheck',
    # 季检表
    'RF_Q_GASEOUSMULTIPOINT_CO',
    'RF_Q_GASEOUSMULTIPOINT_NO2',
    'RF_Q_GASEOUSMULTIPOINT_O3',
    'RF_Q_GASEOUSMULTIPOINT_SO2',
    'RF_Q_GASEOUSPRECISION_CO',
    'RF_Q_GASEOUSPRECISION_NO2',
    'RF_Q_GASEOUSPRECISION_O3',
    'RF_Q_GASEOUSPRECISION_SO2',
    'RF_Q_GaseousFlowCheck',
    'RF_Q_LONGOPTICALPATH_NO2',
    'RF_Q_LONGOPTICALPATH_O3',
    'RF_Q_LONGOPTICALPATH_SO2',
    'RF_Q_PM10RUNSTATUSCHECK',
    'RF_Q_PM25RUNSTATUSCHECK',
    'RF_Q_PMPRESSURE',
    'RF_Q_STATIONDEVICECLEAN',
    'RF_Q_StationMaintainCheck',
    # 其他现场表
    'RF_SEC_INSPECTION',
    'RF_SEC_INSTRUMENTRECORD',
    'RF_SEC_MONITORINGCHECK',
    'RF_PM1MonitorInspection',
    'RF_BCMonitorInspection',
    # 现场检查表
    'SEC_CHECKSCORE',
    'SEC_CHECKSCORE_SX',
    'SEC_CHECKSCORE_SXNEW',
    # 年度/应急维护表
    'RF_Y_DEVICECHANGE',
    'RF_Y_DEVICEREPAIR',
    'RF_Y_PreventiveMaintenance',
    # 超站表单
    'Sup_RF_MonthNepheloMeterCheck',
    'Sup_RF_NepheloMeterCalibration',
    # 海盐运维表单
    'RF_HY_EnvironmentHumidity',
    'RF_HY_GASEOUSCALIDEVICECHECK',
    'RF_HY_NOXCONVERSIONRATE',
    'RF_HY_O3VALUEPASS',
    'RF_HY_STATIONDEVICEMAINTAIN',
    'RF_HY_StationMaintainCheck',
    'RF_HY_VISIBILITYCALI',
    # 质控校准管理表
    'qa_appraisalcalibrationlog',
    'qa_appraisalcalibrationmanagem',
    'qa_calibrationpass',
    'qa_ozonecalibration',
    'qa_ozonetransfer',
    'qa_standardmateriallog',
    'qa_standardmaterialstorage',
]


TENDER_SQL_TABLES = [
    'tender_notices',
    'tender_candidates',
    'tender_fetch_runs',
]


class BaseSQLQueryTool(LLMTool):
    """
    通用SQL执行工具

    使用场景：
    - 直接执行SQL查询语句访问SQL Server历史数据库
    - 查看表结构信息
    - 支持复杂查询、JOIN、聚合等SQL操作

    安全机制：
    - 只允许SELECT查询
    - 禁止DROP/DELETE/UPDATE/INSERT等操作
    - 表名白名单验证
    - 最大返回1000条记录
    """

    # 默认返回记录数限制
    DEFAULT_LIMIT = 50

    # describe_table 取全量表目录的关键词；仅在项目契约提供 table_guides 时生效，
    # 未提供 guides 的部署保持历史行为（白名单写在工具说明里）。
    TABLE_INDEX_KEYWORDS = frozenset({"tables", "all", "index", "目录", "全部", "表目录", "表清单"})
    # 目录分块的单块字符上限：模型侧对单个字符串字段做 8K 截断，留出余量。
    TABLE_INDEX_BLOCK_CHARS = 6000

    def _contract_table_guides(self) -> Dict[str, str]:
        contract = getattr(self, "_contract", None)
        return dict(getattr(contract, "table_guides", None) or {})

    def _describe_param_description(self) -> str:
        text = "查看表结构（与sql二选一），输入目标表名"
        if self._contract_table_guides():
            text += (
                "；输入 'tables' 一次返回全部白名单表目录（表名 + 中文名），"
                "不确定表名时先取目录，不要按命名惯例猜表名"
            )
        return text

    def _is_table_index_request(self, describe_table: str) -> bool:
        return (
            str(describe_table or "").strip().lower() in self.TABLE_INDEX_KEYWORDS
            and bool(self._contract_table_guides())
        )

    def _table_guide_of(self, table_name: str) -> str:
        guides = self._contract_table_guides()
        bare = str(table_name or "").split(".")[-1].strip().strip("[]").lower()
        return guides.get(bare, "")

    def _unknown_table_summary(self, table_name: str) -> str:
        """未知表名的自愈提示；无中文目录的项目保持倾倒白名单的历史行为。"""
        allowed = list(self.sql_validator.ALLOWED_TABLES)
        guides = self._contract_table_guides()
        if not guides:
            return f"表 '{table_name}' 不在白名单中。可用表: {', '.join(allowed)}"
        by_lower = {name.lower(): name for name in allowed}
        close_tables = [
            by_lower[match]
            for match in get_close_matches(table_name.lower(), list(by_lower), n=3, cutoff=0.5)
        ]
        name_to_table: Dict[str, str] = {}
        for lower, guide in guides.items():
            name_to_table.setdefault(guide, by_lower.get(lower, lower))
        close_names = [
            f"{match}（{name_to_table[match]}）"
            for match in get_close_matches(table_name, list(name_to_table), n=3, cutoff=0.5)
        ]
        hints = []
        if close_tables:
            hints.append("相近表名：" + "、".join(close_tables))
        if close_names:
            hints.append("相近中文名：" + "、".join(close_names))
        return (
            f"表 '{table_name}' 不在白名单中。"
            + ("；".join(hints) + "。" if hints else "")
            + f" describe_table='tables' 返回全部 {len(allowed)} 张表目录（表名 + 中文名）。"
        )

    def _disallowed_table_hint(self, sql: str) -> str:
        """SQL 引用了非白名单表时的自愈提示（同步方法，项目可覆写为访问表单类型目录）。

        无中文目录的部署返回空串，沿用校验器原文（含完整白名单）；有目录时给相近表名/
        中文名并指向目录，不再把整份白名单倒进报错——那等于鼓励模型靠写错表名拉清单。
        """
        if not self._contract_table_guides():
            return ""
        return " ".join(self._unknown_table_summary(name) for name in self.sql_validator.disallowed_tables(sql))

    def _describe_table_index(self) -> Dict[str, Any]:
        """全量表目录：白名单表 + 契约中文速查。纯契约数据，不查库。

        模型侧对工具结果里的列表只保留前 24 项、对单个字符串截到 8K，因此目录按
        契约分组打包成若干文本块（每块一行一表：表名=中文名），不返回逐表对象列表。
        """
        allowed = list(self.sql_validator.ALLOWED_TABLES)
        guides = self._contract_table_guides()
        allowed_lower = {name.lower() for name in allowed}
        sections: List[tuple] = []
        grouped: set = set()
        for label, members in (getattr(self._contract, "table_groups", None) or {}).items():
            names = [n for n in members if n.lower() in allowed_lower and n.lower() not in grouped]
            grouped.update(name.lower() for name in names)
            if names:
                sections.append((label, names))
        rest = [name for name in allowed if name.lower() not in grouped]
        if rest:
            sections.append(("其他" if grouped else "全部表", rest))

        blocks: List[Dict[str, Any]] = []
        for label, names in sections:
            chunk: List[str] = []
            used = 0
            part = 1
            for name in names:
                line = f"{name}={guides.get(name.lower(), '') or '（未命名）'}"
                if chunk and used + len(line) + 1 > self.TABLE_INDEX_BLOCK_CHARS:
                    blocks.append({"group": f"{label}（{part}）", "count": len(chunk), "tables": "\n".join(chunk)})
                    chunk, used, part = [], 0, part + 1
                chunk.append(line)
                used += len(line) + 1
            suffix = f"（{part}）" if part > 1 else ""
            blocks.append({"group": label + suffix, "count": len(chunk), "tables": "\n".join(chunk)})

        overview = "、".join(f"{label} {len(names)} 张" for label, names in sections)
        return {
            "status": "success",
            "success": True,
            "mode": "table_index",
            "data": {"total": len(allowed), "groups": blocks},
            "metadata": {
                "tool_name": self.tool_name,
                "mode": "table_index",
                "table_count": len(allowed),
                "group_count": len(sections),
            },
            "summary": (
                f"源库白名单共 {len(allowed)} 张表：{overview}。"
                "每行一张表：等号左侧是表名（SQL 中直接使用），右侧是中文名；"
                "逐表字段结构与业务说明用 describe_table='表名'。"
            ),
        }

    def __init__(
        self,
        *,
        tool_name: str,
        tool_description: str,
        schema_description: str,
        allowed_tables: List[str],
        default_database: str = "XcAiDb",
        allow_information_schema_sql: bool = True,
        allowed_databases: Optional[List[str]] = None,
        alternate_table_hints: Optional[Dict[str, str]] = None,
    ):
        """初始化工具"""

        self.tool_name = tool_name
        self.default_database = default_database
        self.allow_information_schema_sql = allow_information_schema_sql
        # 未显式声明时保持历史行为（XcAi 服务器上的两个库）。
        self.allowed_databases = allowed_databases or ["XcAiDb", "AirPollutionAnalysis"]
        self.sql_validator = SQLValidator(max_limit=1000, allowed_tables=allowed_tables)
        self._table_types_cache: Dict[str, Dict[str, str]] = {}
        self.alternate_table_hints = {
            table.lower(): hint
            for table, hint in (alternate_table_hints or {}).items()
        }

        function_schema = {
            "name": tool_name,
            "description": schema_description,
            "parameters": {
                "type": "object",
                "properties": {
                    "describe_table": {
                        "type": "string",
                        "description": self._describe_param_description()
                    },
                    "sql": {
                        "type": "string",
                        "description": "SQL SELECT查询语句（与describe_table二选一）"
                    },
                    "database": {
                        "type": "string",
                        "description": f"数据库名称，默认{default_database}",
                        "enum": self.allowed_databases
                    },
                    "limit": {
                        "type": "integer",
                        "description": "返回记录数限制（默认50，最大1000，仅用于sql查询）",
                        "default": 50
                    }
                }
            }
        }

        super().__init__(
            name=tool_name,
            description=tool_description,
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="2.3.0",
            requires_context=True  # 启用ExecutionContext以支持数据外部化
        )

    async def execute(self, context: Optional["ExecutionContext"] = None, describe_table: Optional[str] = None, sql: Optional[str] = None, database: Optional[str] = None, limit: Optional[int] = None, **kwargs) -> Dict[str, Any]:
        """
        执行工具

        Args:
            context: 执行上下文（用于数据外部化）
            describe_table: 查看表结构（与sql二选一，不能为空）
            sql: SQL查询语句（与describe_table二选一）
            database: 数据库名称（可选，默认'XcAiDb'）
            limit: 返回记录数限制

        Returns:
            查询结果或表结构信息
        """

        # 参数验证：describe_table 和 sql 二选一
        if describe_table and sql:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.tool_name},
                "summary": "describe_table 和 sql 参数不能同时使用，请只提供其中一个"
            }

        if not describe_table and not sql:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.tool_name},
                "summary": "请提供 describe_table（查看表结构）或 sql（执行查询）参数，二者必选其一"
            }

        # describe_table 不能为空字符串
        if describe_table is not None and not describe_table.strip():
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.tool_name},
                "summary": "describe_table 参数不能为空，请输入有效的表名"
            }

        # 设置默认数据库
        if database is None:
            database = self.default_database

        # 验证数据库名称
        if database not in self.allowed_databases:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.tool_name, "database": database},
                "summary": f"不支持的数据库名称 '{database}'。支持的数据库：{'、'.join(self.allowed_databases)}"
            }

        # 判断是查看表结构还是执行SQL
        if describe_table and self._is_table_index_request(describe_table):
            return await asyncio.to_thread(self._describe_table_index)
        if describe_table:
            alternate_hint = self._alternate_table_hint([describe_table])
            if alternate_hint:
                return {
                    "status": "failed",
                    "success": False,
                    "data": None,
                    "metadata": {"tool_name": self.tool_name, "database": database},
                    "summary": alternate_hint,
                }
            return await asyncio.to_thread(self._describe_table, describe_table, database)
        else:
            return await self._execute_sql_query(sql, database, limit, context)

    def _describe_table(self, table_name: str, database: str) -> Dict[str, Any]:
        """
        查看表结构（动态从数据库获取）

        Args:
            table_name: 表名
            database: 数据库名称

        Returns:
            表结构信息 + 1条最新数据样例
        """
        # 验证表名是否在白名单中
        if table_name not in self.sql_validator.ALLOWED_TABLES:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.tool_name, "database": database, "table": table_name},
                "summary": self._unknown_table_summary(table_name)
            }

        # 过滤掉系统视图
        if table_name.startswith('information_schema'):
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.tool_name, "database": database, "table": table_name},
                "summary": f"不能查询系统视图 '{table_name}' 的结构"
            }

        try:
            # 动态查询表结构（支持多种schema：dbo, guest, sys等）
            # 先尝试查询表所在的schema
            schema_sql = f"""
                SELECT TABLE_SCHEMA
                FROM INFORMATION_SCHEMA.TABLES
                WHERE TABLE_NAME = '{table_name}'
            """
            schemas = self._execute_query(schema_sql, database)

            # 构建查询条件
            if schemas:
                # 如果找到表，使用找到的schema
                schema_list = [s['TABLE_SCHEMA'] for s in schemas]
                where_clause = " OR ".join([f"(TABLE_SCHEMA = '{s}' AND TABLE_NAME = '{table_name}')" for s in schema_list])
            else:
                # 如果没找到，尝试常见schema
                where_clause = f"(TABLE_SCHEMA = 'dbo' AND TABLE_NAME = '{table_name}') OR " \
                              f"(TABLE_SCHEMA = 'guest' AND TABLE_NAME = '{table_name}') OR " \
                              f"(TABLE_NAME = '{table_name}')"

            sql = f"""
                SELECT
                    COLUMN_NAME,
                    DATA_TYPE,
                    CHARACTER_MAXIMUM_LENGTH,
                    IS_NULLABLE,
                    COLUMN_DEFAULT,
                    TABLE_SCHEMA
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE {where_clause}
                ORDER BY TABLE_SCHEMA, ORDINAL_POSITION
            """

            columns = self._execute_query(sql, database)

            if not columns:
                # 如果还是找不到，列出数据库中所有表（用于调试）
                all_tables_sql = """
                    SELECT TABLE_SCHEMA, TABLE_NAME
                    FROM INFORMATION_SCHEMA.TABLES
                    WHERE TABLE_TYPE = 'BASE TABLE'
                    ORDER BY TABLE_SCHEMA, TABLE_NAME
                """
                all_tables = self._execute_query(all_tables_sql, database)

                # 查找可能相似的表名
                similar_tables = [t['TABLE_NAME'] for t in all_tables
                                 if table_name.lower() in t['TABLE_NAME'].lower()]

                hint = ""
                if similar_tables:
                    hint = f"\n\n相似的表名: {', '.join(similar_tables[:5])}"
                else:
                    # 列出前10个表作为参考
                    sample_tables = [f"{t['TABLE_SCHEMA']}.{t['TABLE_NAME']}" for t in all_tables[:10]]
                    hint = f"\n\n数据库中的前10个表: {', '.join(sample_tables)}"

                return {
                    "status": "failed",
                    "success": False,
                    "data": None,
                    "metadata": {"tool_name": self.tool_name, "database": database, "table": table_name},
                    "summary": f"未找到表 '{table_name}' 的结构信息。{hint}"
                }

            # 获取schema信息（使用第一个schema）
            table_schema = columns[0].get('TABLE_SCHEMA', 'dbo')
            full_table_name = f"{table_schema}.{table_name}"

            # 表级口径注记（唯一键/写入机制推导的查询硬规则）
            bare_name = table_name.split(".")[-1]
            caliber_note = TABLE_CALIBER_NOTES.get(table_name) or TABLE_CALIBER_NOTES.get(bare_name, "")
            note_section = f"\n{caliber_note}\n" if caliber_note else ""
            # 契约中文速查：模型按业务词从表目录定位到表后，先确认是不是要找的那张
            table_guide = self._table_guide_of(bare_name)
            guide_line = f"\n中文名: {table_guide}" if table_guide else ""
            # 项目契约注入的表级业务说明（业务键/时间字段/查询红线）
            contract = getattr(self, "_contract", None)
            if contract is not None:
                contract_note = (
                    contract.table_notes.get(table_name.lower())
                    or contract.table_notes.get(bare_name.lower())
                    or ""
                )
                if contract_note:
                    note_section += f"\n{contract_note}\n"

            # 获取1条最新数据样例（尝试通过日期字段排序）
            sample_sql = self._build_sample_sql(full_table_name, columns)
            sample_data = self._execute_query(sample_sql, database)

            # 格式化字段列表（包含schema信息）
            fields_text = "\n".join([
                f"  - {col['COLUMN_NAME']} ({col['DATA_TYPE']}{'(' + str(col['CHARACTER_MAXIMUM_LENGTH']) + ')' if col['CHARACTER_MAXIMUM_LENGTH'] else ''}, {'可空' if col['IS_NULLABLE'] == 'YES' else '非空'})"
                for col in columns
            ])

            # 格式化数据样例
            sample_text = ""
            if sample_data:
                sample_record = sample_data[0]
                sample_text = "\n最新数据样例:\n"
                for col in columns:
                    col_name = col['COLUMN_NAME']
                    value = sample_record.get(col_name, "NULL")
                    # 截断过长的字符串
                    if isinstance(value, str) and len(value) > 50:
                        value = value[:50] + "..."
                    sample_text += f"  {col_name}: {value}\n"
            else:
                sample_text = "\n数据样例: 表中暂无数据\n"

            result = {
                "status": "success",
                "success": True,
                "data": {
                    "table_name": table_name,
                    "full_table_name": full_table_name,
                    "table_schema": table_schema,
                    "database": database,
                    "columns": columns,
                    "sample_data": sample_data[0] if sample_data else None
                },
                "metadata": {
                    "tool_name": self.tool_name,
                    "database": database,
                    "table": full_table_name,
                    "column_count": len(columns),
                    "has_sample": bool(sample_data),
                },
                "summary": f"""表名: {full_table_name} (数据库: {database}){guide_line}

字段列表:
{fields_text}

字段总数: {len(columns)}
{note_section}{sample_text}提示：使用 {self.tool_name}(sql='SELECT TOP 200 * FROM {full_table_name}', database='{database}') 查看更多数据"""
            }

            logger.info(
                "table_schema_described",
                table_name=table_name,
                field_count=len(columns),
                has_sample=len(sample_data) > 0
            )

            return result

        except Exception as e:
            logger.error("describe_table_failed", table_name=table_name, error=str(e))
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.tool_name, "database": database, "table": table_name},
                "summary": f"查询表结构失败: {str(e)}"
            }

    async def _execute_sql_query(self, sql: str, database: str, limit: Optional[int], context: Optional["ExecutionContext"]) -> Dict[str, Any]:
        """
        执行SQL查询

        Args:
            sql: SQL查询语句
            database: 数据库名称
            limit: 返回记录数限制
            context: 执行上下文

        Returns:
            查询结果（data外部化）
        """

        # 设置默认限制
        if limit is None:
            limit = self.DEFAULT_LIMIT

        # 确保限制不超过最大值
        limit = min(limit, self.sql_validator.max_limit)

        logger.info(
            "sql_query_start",
            database=database,
            sql_preview=sql[:100] if len(sql) > 100 else sql,
            limit=limit,
            session_id=getattr(context, 'session_id', 'unknown') if context else 'unknown'
        )

        try:
            sql = self.sql_validator.normalize_sql(sql)

            # 运维模式不允许通过 information_schema 做表名发现式查询。
            # 查看单表字段请走 describe_table，表名以工具说明/表目录为准。
            if not self.allow_information_schema_sql:
                referenced_tables = self.sql_validator.extract_tables(sql)
                information_schema_tables = [
                    table for table in referenced_tables
                    if table.lower().startswith("information_schema.")
                ]
                if information_schema_tables:
                    return {
                        "status": "failed",
                        "success": False,
                        "data": None,
                        "metadata": {"tool_name": self.tool_name, "database": database},
                        "summary": (
                            "运维模式不允许表名发现式查询，不能直接查询 "
                            f"{', '.join(information_schema_tables)}。"
                            + (
                                "白名单表用 describe_table='tables' 一次取全量目录（表名 + 中文名）；"
                                if self._contract_table_guides()
                                else "请只使用 execute_ops_sql_query 工具说明中列出的白名单表单；"
                            )
                            + "如果字段不确定，请调用 "
                            f"execute_ops_sql_query(describe_table='白名单表名', database='{database}') "
                            "查看该表字段和样例。"
                        ),
                    }

            # 1. SQL安全验证
            is_valid, error_msg = self.sql_validator.validate(sql)
            if not is_valid:
                logger.warning(
                    "sql_validation_failed",
                    error=error_msg,
                    sql_preview=sql[:100]
                )
                alternate_hint = self._alternate_table_hint(
                    self.sql_validator.extract_tables(sql)
                )
                # 非白名单表：有目录的部署给相近表名/承载表（项目钩子可能访问目录，隔离到线程）
                table_hint = await asyncio.to_thread(self._disallowed_table_hint, sql)
                return {
                    "status": "failed",
                    "success": False,
                    "data": None,
                    "metadata": {"tool_name": self.tool_name, "database": database},
                    "summary": alternate_hint or (
                        f"SQL验证失败: {table_hint or error_msg + '。'}"
                        f"请使用 {self.tool_name}(describe_table='表名', database='{database}') "
                        "查看正确的表结构信息。"
                    ),
                }

            # 2. 添加TOP子句（SQL Server使用TOP而非LIMIT）
            safe_sql = self._sanitize_limit_for_sqlserver(sql, limit)

            # 3. 执行查询
            # pyodbc is synchronous. Run it outside the Agent event loop so
            # independent read-only query tools can actually execute in parallel.
            results = await asyncio.to_thread(self._execute_query, safe_sql, database)

            # 顶层 SELECT 的 TOP 只能说明可能仍有记录，不能据此推断总数。
            top_match = re.match(
                r"\s*SELECT\s+(?:(?:DISTINCT|ALL)\s+)?TOP\s+(\d+)\b",
                safe_sql,
                re.IGNORECASE,
            )
            effective_limit = int(top_match.group(1)) if top_match else None
            hit_cap = effective_limit is not None and len(results) == effective_limit
            source_meta: Dict[str, Any] = {
                "database": database,
                "row_count": len(results),
                "row_limit": effective_limit,
                "result_is_likely_truncated": hit_cap,
            }
            truncated_note = ""
            if hit_cap:
                truncated_note = f"（命中 {effective_limit} 行上限，可能还有匹配记录）"
            contract = getattr(self, "_contract", None)
            if contract is not None:
                from datetime import datetime
                source_meta.update({
                    "data_source": contract.data_source_label,
                    "queried_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                })

            logger.info(
                "sql_query_success",
                database=database,
                result_count=len(results),
                sql_preview=sql[:100]
            )

            # 4. 数据外部化：超过24条记录时采样
            sample_data = results
            file_path = None
            save_warning = None
            data_shape = await self._build_data_shape(results, sql, database)
            shape_suffix = shape_summary_suffix(data_shape)

            if context and len(results) > 24:
                try:
                    # 动态提取列名作为元数据
                    if results:
                        columns = list(results[0].keys())
                    else:
                        columns = []

                    # 保存完整数据
                    file_path = context.save_data(
                        data=results,
                        schema="sql_query_result",  # 通用schema
                        metadata={
                            "database": database,
                            "sql": sql,
                            "row_count": len(results),
                            "columns": columns,
                            "limit": limit,
                            "data_shape": data_shape,
                        }
                    )
                    if not file_path:
                        raise RuntimeError("save_data returned no resource path")

                    # 智能采样：前12条 + 后12条（Head-Tail采样）
                    sample_count = 24
                    head_size = sample_count // 2
                    tail_size = sample_count - head_size
                    head = results[:head_size]
                    tail = results[-tail_size:]
                    sample_data = head + tail

                    logger.info(
                        "sql_query_data_externalized",
                        total_count=len(results),
                        sample_count=len(sample_data),
                        file_path=file_path
                    )

                    return {
                        "status": "success",
                        "success": True,
                        "data": sample_data,  # 只返回样本数据
                        "file_path": file_path,    # 完整数据文件路径
                        "record_count": len(results),
                        "count": len(results),
                        "sample_count": len(sample_data),
                        "summary": f"本次返回的 {len(results)} 条记录已全部保存，当前展示 {len(sample_data)} 条样例。{shape_suffix}{truncated_note}",
                        "data_shape": data_shape,
                        "metadata": {
                            **source_meta,
                            "database": database,
                            "columns": columns,
                            "externalized": True,
                            "hint": "如果结果中包含英文代码值（如Fault、Check等），请转换为中文向用户展示"
                        }
                    }
                except Exception as save_error:
                    logger.warning("sql_query_save_failed", error=str(save_error))
                    # 外部化失败，保留完整查询行，并明确告知消费者不得把它当作已落盘样本。
                    file_path = None
                    save_warning = {
                        "code": "DATA_SAVE_FAILED",
                        "message": "完整结果保存失败；完整查询数据仍在当前返回结果中。",
                        "detail": f"{type(save_error).__name__}: {save_error}"[:300],
                    }

            # 未外部化，返回全部数据
            return {
                "status": "success" if results else "empty",
                "success": True,
                "data": results,
                "record_count": len(results),
                "count": len(results),
                "warnings": [save_warning] if save_warning else [],
                "summary": f"已在数据库 {database} 执行查询，匹配 {len(results)} 条记录。{shape_suffix}{truncated_note}"
                + (f"；{save_warning['message']}" if save_warning else ""),
                "data_shape": data_shape,
                "metadata": {
                    **source_meta,
                    "hint": "如果结果中包含英文代码值（如Fault、Check等），请转换为中文向用户展示"
                }
            }

        except pyodbc.ProgrammingError as e:
            # SQL语法错误或字段名错误
            error_msg = str(e)
            logger.error(
                "sql_syntax_error",
                error=error_msg,
                sql_preview=sql[:100]
            )

            sqlstate = str(e.args[0]) if e.args else ""
            alternate_hint = self._alternate_table_hint(
                self.sql_validator.extract_tables(sql)
            )
            if alternate_hint and ("42S02" in sqlstate or "Invalid object name" in error_msg):
                return {
                    "status": "failed",
                    "success": False,
                    "data": None,
                    "metadata": {"tool_name": self.tool_name, "database": database},
                    "summary": f"SQL执行失败: {error_msg}。{alternate_hint}",
                }

            # 提取表名
            table_name = self._extract_table_name(sql)
            hint = ""
            if table_name and sqlstate in {"42S02", "42S22"}:
                hint = f" 请使用 {self.tool_name}(describe_table='{table_name}', database='{database}') 查看正确的字段名。"

            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.tool_name, "database": database},
                "summary": f"SQL执行失败: {error_msg}.{hint}"
            }

        except Exception as e:
            logger.error(
                "sql_query_failed",
                error=str(e),
                error_type=type(e).__name__,
                sql_preview=sql[:100]
            )
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.tool_name, "database": database},
                "summary": f"数据库 {database} 查询失败（{describe_query_failure(e)}），本次无法确认是否有匹配记录。"
            }

    def _sanitize_limit_for_sqlserver(self, sql: str, limit: int) -> str:
        """
        为SQL Server添加TOP子句（SQL Server不支持LIMIT）

        Args:
            sql: SQL查询语句
            limit: 限制行数

        Returns:
            添加了TOP的SQL语句
        """
        import re

        # 检查是否已有TOP
        top_match = re.search(r'\bTOP\s+(\d+)', sql, re.IGNORECASE)
        if top_match:
            # 已有TOP，检查是否超过最大值
            top_value = int(top_match.group(1))
            if top_value > self.sql_validator.max_limit:
                # 替换为最大值
                sql = re.sub(
                    r'\bTOP\s+\d+',
                    f'TOP {self.sql_validator.max_limit}',
                    sql,
                    flags=re.IGNORECASE
                )
            return sql
        else:
            # 添加TOP子句
            # 匹配 SELECT 后面的内容，在 SELECT 和第一个字段之间插入 TOP
            select_match = re.search(r'\bSELECT\s+', sql, re.IGNORECASE)
            if select_match:
                select_end = select_match.end()
                # 检查是否已经有 DISTINCT 等关键字
                distinct_match = re.search(r'\bSELECT\s+(DISTINCT|ALL)\s+', sql, re.IGNORECASE)
                if distinct_match:
                    # 在 DISTINCT 之后插入 TOP
                    insert_pos = distinct_match.end()
                    return sql[:insert_pos] + f' TOP {limit} ' + sql[insert_pos:]
                else:
                    # 在 SELECT 之后直接插入 TOP
                    return sql[:select_end] + f'TOP {limit} ' + sql[select_end:]

            return sql

    def _build_sample_sql(self, table_name: str, columns: list) -> str:
        """
        构建获取最新数据样例的SQL（智能检测日期字段排序）

        Args:
            table_name: 表名
            columns: 字段信息列表

        Returns:
            SQL查询语句
        """
        # 检测常见的日期/时间字段名
        date_keywords = ['date', 'time', 'created', 'updated', 'modified', 'stat_date', 'create_time', 'update_time']
        date_column = None

        for col in columns:
            col_name_lower = col['COLUMN_NAME'].lower()
            # 检查是否是日期类型字段
            if col['DATA_TYPE'] in ('datetime', 'datetime2', 'date', 'timestamp'):
                # 优先匹配包含日期关键词的字段
                for keyword in date_keywords:
                    if keyword in col_name_lower:
                        date_column = col['COLUMN_NAME']
                        break
                # 如果还没找到，使用第一个日期类型字段
                if not date_column:
                    date_column = col['COLUMN_NAME']

        # 构建SQL
        if date_column:
            # 使用日期字段排序获取最新记录
            return f"SELECT TOP 1 * FROM {table_name} ORDER BY {date_column} DESC"
        else:
            # 没有日期字段，直接取1条
            return f"SELECT TOP 1 * FROM {table_name}"

    def _extract_table_name(self, sql: str) -> Optional[str]:
        """从SQL中提取表名"""
        referenced_tables = self.sql_validator.extract_tables(sql)
        for referenced_table in referenced_tables:
            for allowed_table in self.sql_validator.ALLOWED_TABLES:
                normalized_allowed = allowed_table.split(".")[-1].lower()
                if (
                    referenced_table.lower() == normalized_allowed
                    and not allowed_table.lower().startswith("information_schema")
                ):
                    return allowed_table

        return None

    def _alternate_table_hint(self, table_names: List[str]) -> Optional[str]:
        for table_name in table_names:
            normalized = table_name.strip().strip("[]").split(".")[-1].strip("[]").lower()
            hint = self.alternate_table_hints.get(normalized)
            if hint:
                return hint
        return None

    def _get_connection_string(self, database: str) -> str:
        """获取数据库连接字符串"""
        try:
            from config.settings import Settings
            settings = Settings()

            # 替换数据库名称
            conn_str = settings.sqlserver_connection_string
            # 替换 DATABASE=部分
            import re
            conn_str = re.sub(r'DATABASE=\w+', f'DATABASE={database}', conn_str, flags=re.IGNORECASE)

            return conn_str
        except Exception as e:
            logger.error("获取数据库配置失败", error=str(e))
            raise

    async def _build_data_shape(self, results: list, sql: str, database: str) -> Dict[str, Any]:
        """information_schema 精确类型优先（按 库+schema+表 缓存），派生列回退样本推断。

        与主查询一致走 asyncio.to_thread：首查未缓存表的元数据查询同样可能
        因网络抖动阻塞，不能卡住事件循环上的其他并行问数节点。
        """
        import re as _re

        try:
            tables = self.sql_validator.extract_tables(sql)
            exact_types: Dict[str, str] = {}
            for table in tables:
                table = str(table)
                if not _re.fullmatch(r"[A-Za-z0-9_\.]+", table):
                    continue
                parts = table.split(".")
                table_name = parts[-1]
                # 显式 schema 前缀优先；未限定时按 SQL Server 默认 schema 解析，
                # 防止同库跨 schema（乃至跨库同表名经缓存串味）互相污染列类型。
                schema_name = parts[-2] if len(parts) >= 2 else "dbo"
                cache_key = f"{database}|{table}"
                if cache_key not in self._table_types_cache:
                    try:
                        rows = await asyncio.to_thread(
                            self._execute_query,
                            "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
                            f"WHERE TABLE_NAME = '{table_name}' AND TABLE_SCHEMA = '{schema_name}'",
                            database,
                        )
                        self._table_types_cache[cache_key] = {
                            str(row["COLUMN_NAME"]): str(row["DATA_TYPE"]) for row in rows
                        }
                    except Exception:
                        self._table_types_cache[cache_key] = {}
                exact_types.update(self._table_types_cache.get(cache_key) or {})
            columns = list(results[0].keys()) if results else []
            inferred = infer_column_types(results, columns)
            columns_with_types = {
                str(name): exact_types.get(str(name)) or inferred.get(str(name), "str")
                for name in columns
            }
            return build_data_shape(
                columns_with_types, len(results), "db" if exact_types else "inferred"
            )
        except Exception:
            return build_data_shape(infer_column_types(results), len(results), "inferred")

    def _execute_query(self, sql: str, database: str) -> list:
        """执行SQL查询"""
        connection_string = self._get_connection_string(database)

        conn = pyodbc.connect(connection_string, timeout=30)
        cursor = conn.cursor()

        try:
            cursor.execute(sql)

            # 转换为字典列表
            columns = [column[0] for column in cursor.description]
            results = []
            for row in cursor.fetchall():
                record = dict(zip(columns, row))

                # 转换datetime为字符串
                for key, value in record.items():
                    if hasattr(value, 'strftime'):
                        record[key] = value.strftime('%Y-%m-%d %H:%M:%S')

                results.append(record)

            return results

        finally:
            cursor.close()
            conn.close()


class ExecuteSQLQueryTool(BaseSQLQueryTool):
    """问数/监测数据专用SQL查询工具。"""

    def __init__(self, project_id: str | None = None):
        options = _load_sql_tool_options(project_id)

        allowed_tables = list(options.get("allowed_tables") or MONITORING_SQL_TABLES)
        exclude_tables = {str(name).lower() for name in options.get("exclude_tables") or []}
        if exclude_tables:
            # 大小写不敏感剔除，自动连带 dbo. 前缀形式（与既有许昌 openmeteo 过滤语义一致）。
            excluded = exclude_tables | {f"dbo.{name}" for name in exclude_tables}
            allowed_tables = [
                table for table in allowed_tables
                if table.lower() not in excluded
            ]
        schema_guide = AIR_QUALITY_SCHEMA_GUIDE
        schema_description = (
            "监测数据SQL Server查询工具。二选一：describe_table 查表结构，或 sql 执行 SELECT。"
            "硬约束：只允许 SELECT（禁写/DDL）；最大返回 1000 条；中文字符串加 N 前缀（如 N'广东'），"
            "分页用 TOP 不支持 LIMIT。database 默认 XcAiDb；质控/站点基础信息用 AirPollutionAnalysis。"
            "字段不确定先 describe_table；高频表口径硬规则见下。"
            "\n【常用表索引】XcAiDb：WeatherForecast7Day(7天预报)/CityAQIPublishHistory·"
            "CityDayAQIPublishHistory(城市小时·日)/CurrentAirQuality(当前+今明摘要)/"
            "dat_zhongda_station_minute·hour·city_hour(中大平台)/city_168_statistics_*·"
            "province_statistics_*(全国省级统计)/noise_city_compliance_*(噪声)。"
            "AirPollutionAnalysis：qc_history/quality_control_records/BSD_STATION/analysis_history。"
            "运维表单用 execute_ops_sql_query。各表字段与样例行用 describe_table 获取。"
            + schema_guide
        )
        # 项目专属描述（如许昌的路由规则文本）经 tool_options.schema_description 整体替换。
        schema_description = str(options.get("schema_description") or schema_description)
        alternate_hints = options.get("alternate_table_hints") or None
        super().__init__(
            tool_name="execute_sql_query",
            tool_description="Execute monitoring SQL queries on SQL Server database or get table structure",
            schema_description=schema_description,
            allowed_tables=allowed_tables,
            default_database="XcAiDb",
            alternate_table_hints=dict(alternate_hints) if alternate_hints else None,
        )


class ExecuteOpsSQLQueryTool(BaseSQLQueryTool):
    """运维模式专用SQL查询工具。

    支持项目契约注入（contract 参数）：白名单、工具描述与 describe_table
    表级业务说明由项目 provider 提供；不传时使用共享默认契约（OPS_SQL_TABLES
    + 历史内置表说明），行为与历史版本一致。
    """

    def __init__(self, contract: Optional[OpsSQLContract] = None):
        from config.settings import Settings
        settings = Settings()
        # 配置了独立运维库（OPS_SQLSERVER_HOST）时，工具整体切换到运维库连接，
        # 数据库白名单收敛为运维库名；未配置时保持历史行为（XcAi 服务器上的两个库）。
        self._use_ops_connection = settings.ops_sqlserver_configured
        ops_database = settings.ops_sqlserver_database
        allowed_databases = (
            [ops_database] if self._use_ops_connection else None
        )
        if contract is None:
            contract = OpsSQLContract(
                allowed_tables=list(OPS_SQL_TABLES),
                schema_description=self._default_schema_description(ops_database),
            )
        self._contract = contract
        schema_description = contract.schema_description
        super().__init__(
            tool_name="execute_ops_sql_query",
            tool_description="Execute operations SQL queries on SQL Server database or get table structure",
            schema_description=schema_description,
            allowed_tables=contract.allowed_tables,
            default_database=ops_database,
            allowed_databases=allowed_databases,
            allow_information_schema_sql=False,
        )

    @staticmethod
    def _default_schema_description(ops_database: str) -> str:
        return (
            "运维表单SQL Server查询工具。支持二选一：describe_table查看表结构，或sql执行SELECT查询。"
            "用于运维模式查询工单、站点设备、周检、双周、月检、季检、现场巡检等运维表单。"
            "不确定字段/表结构时先用describe_table动态查询，不要依赖记忆中的字段名。"
            "只能查询下方列出的运维白名单表单；禁止通过information_schema.tables、information_schema.columns等元数据表做表名发现式查询。"
            "如果不知道中文业务表单对应哪个白名单表名，不要猜表名或模糊搜索系统表，应说明映射不明确。"
            "硬约束：只允许SELECT；禁止DROP/DELETE/INSERT/UPDATE；最大返回1000条。"
            "SQL Server语法：中文字符串必须加N前缀，如 N'完成'；分页/限制用TOP，不支持LIMIT。"
            f"database默认为{ops_database}。"
            "\n\n常用表说明："
            "\n【系统管理】"
            "\n- sys_user：用户信息（CREATEUSERID, CURRENTUSERID, PREVUSERID, NEXTUSERID）"
            "\n- sys_department：部门信息（DEPARTMENTID, FIELDDEPARTMENTID）"
            "\n- wfl_workflow：工作流程定义（WORKFLOWID）"
            "\n- wfl_task：任务节点定义（STARTTASKID）"
            "\n【工单与站点设备】"
            "\n- working_orders/working_order_details：运维工单及详情"
            "\n- wo_commonfile_links：工单/运维表单通用附件关联"
            "\n- WO_COMMONFILE：工单通用文件表"
            "\n- BSD_STATION/base_station/base_station_sup：站点基础信息"
            "\n- base_device：设备基础信息"
            "\n- base_user_station/base_department_station/base_contract_station：用户/部门/合同-站点关联"
            "\n【周检表】"
            "\n- RF_W_GASEOUSCHECK_CO：周检-CO检查"
            "\n- RF_W_GASEOUSCHECK_NOX：周检-NOX检查"
            "\n- RF_W_GASEOUSCHECK_O3：周检-O3检查"
            "\n- RF_W_GASEOUSCHECK_SO2：周检-SO2检查"
            "\n- RF_W_GrainCalibrationCheck_PM10：周检-PM10颗粒物监测仪校准检查"
            "\n- RF_W_GrainCalibrationCheck_PM25：周检-PM2.5颗粒物监测仪校准检查"
            "\n- RF_W_GrainCalibrationCheckAttach：颗粒物监测仪校准检查附件"
            "\n- RF_W_INSPECTION：周检-站点巡检记录"
            "\n- RF_W_INSPECTIONSUMMARY：周检-巡检汇总"
            "\n- RF_W_LONGOPTICALPATH：周检-长光程分析仪器运行状况检查"
            "\n- RF_W_OTHERDEVICECHECK：周检-其他设备"
            "\n- RF_W_PMCHECK：周检-PM2.5自动监测分析仪运行状况检查"
            "\n- RF_W_STANDARD_ALL：周检-流量检查的仪器设备和标准流量"
            "\n【双周表】"
            "\n- RF_TW_CleanCuttingHead：双周-切割头清洗"
            "\n- RF_TW_PmFlowCalibrate：双周-PM流量校准"
            "\n- RF_TW_PmFlowCheck：双周-PM流量检查"
            "\n【月检表】"
            "\n- RF_M_GASEOUSCALICHECK：月检-气态校准检查"
            "\n- RF_M_GASEOUSCALIDEVICECHECK：月检-气态校准设备检查"
            "\n- RF_M_GASEOUSFLOWCHECK：月检-气态流量检查"
            "\n- RF_M_MANUALCOMPARISON：月检-手工比对"
            "\n- RF_M_MANUALCOMPARISONDETAIL：月检-手工比对明细"
            "\n- RF_M_MEMBRANEWEIGHING：月检-滤膜称重"
            "\n- RF_M_PMDEVICEMAINTAIN：月检-PM设备维护"
            "\n- RF_M_STATIONDEVICEMAINTAIN：月检-站点设备维护"
            "\n- RF_M_StationMaintainCheck：月检-站点维护检查"
            "\n【季检表】"
            "\n- RF_Q_GASEOUSMULTIPOINT_CO/NO2/O3/SO2：季检-气态多点校准"
            "\n- RF_Q_GASEOUSPRECISION_CO/NO2/O3/SO2：季检-气态精密度"
            "\n- RF_Q_GaseousFlowCheck：季检-气态流量检查"
            "\n- RF_Q_LONGOPTICALPATH_NO2/O3/SO2：长光路校准"
            "\n- RF_Q_PM10RUNSTATUSCHECK：PM10运行状态检查"
            "\n- RF_Q_PM25RUNSTATUSCHECK：PM2.5运行状态检查"
            "\n- RF_Q_PMPRESSURE：PM压力/流量"
            "\n- RF_Q_STATIONDEVICECLEAN：季检-站点设备清洁"
            "\n- RF_Q_StationMaintainCheck：季检-站点维护检查"
            "\n【年度/应急维护表】"
            "\n- RF_Y_DEVICECHANGE：年度-备机更换记录"
            "\n- RF_Y_DEVICEREPAIR：年度-空气自动监测仪器设备检修"
            "\n- RF_Y_PreventiveMaintenance：年度-预防性维护"
            "\n【现场表】"
            "\n- RF_SEC_INSPECTION：现场巡检"
            "\n- RF_SEC_INSTRUMENTRECORD：仪器记录"
            "\n- RF_SEC_MONITORINGCHECK：监测检查"
            "\n- RF_PM1MonitorInspection：PM1监测巡检"
            "\n- RF_BCMonitorInspection：BC监测巡检"
            "\n- SEC_CHECKSCORE：运维情况现场质控检查评分"
            "\n- SEC_CHECKSCORE_SX：运维情况现场质控检查评分(山西)"
            "\n- SEC_CHECKSCORE_SXNEW：运维情况现场质控检查评分(山西新版)"
            "\n【超站表单】"
            "\n- Sup_RF_MonthNepheloMeterCheck：超站-浊度计巡检维护记录"
            "\n- Sup_RF_NepheloMeterCalibration：超站-浊度计零点跨度检查校准"
            "\n【海盐运维表单】"
            "\n- RF_HY_EnvironmentHumidity：海盐-环境湿度校准"
            "\n- RF_HY_GASEOUSCALIDEVICECHECK：海盐-气体校准设备检查"
            "\n- RF_HY_NOXCONVERSIONRATE：海盐-NOx转化率"
            "\n- RF_HY_O3VALUEPASS：臭氧（O3）校准仪（工作标准）量值传递记录表（每季度）"
            "\n- RF_HY_STATIONDEVICEMAINTAIN：海盐-站点设备维护"
            "\n- RF_HY_StationMaintainCheck：海盐-站点维护检查"
            "\n- RF_HY_VISIBILITYCALI：海盐-能见度校准"
            "\n【质控校准管理表】"
            "\n- qa_appraisalcalibrationlog：评价校准操作日志"
            "\n- qa_appraisalcalibrationmanagem：评价校准管理"
            "\n- qa_calibrationpass：校准通过记录"
            "\n- qa_ozonecalibration：臭氧校准记录"
            "\n- qa_ozonetransfer：臭氧传递记录"
            "\n- qa_standardmateriallog：标准物质日志"
            "\n- qa_standardmaterialstorage：标准物质库存/存储"
            "\n\n提示：使用describe_table可查看白名单表的完整字段结构。空气质量监测统计请使用execute_sql_query。"
        )

    def _get_connection_string(self, database: str) -> str:
        """获取运维库连接字符串（独立运维库配置优先）。"""
        try:
            import re
            from config.settings import Settings
            settings = Settings()
            conn_str = (
                settings.ops_sqlserver_connection_string
                if self._use_ops_connection
                else settings.sqlserver_connection_string
            )
            # 替换 DATABASE=部分
            conn_str = re.sub(r'DATABASE=\w+', f'DATABASE={database}', conn_str, flags=re.IGNORECASE)
            return conn_str
        except Exception as e:
            logger.error("获取数据库配置失败", error=str(e))
            raise


class ExecuteTenderSQLQueryTool(BaseSQLQueryTool):
    """助手模式招投标数据专用SQL查询工具。"""

    def __init__(self):
        schema_description = (
            "招投标数据SQL Server查询工具。支持二选一：describe_table查看表结构，或sql执行SELECT查询。"
            "用于通用助手查询已入库招标、中标、候选和更正公告，包含仅有列表信息及已补充完整详情的记录。"
            "只能查询下方列出的招投标白名单表；禁止查询其他业务库表。"
            "硬约束：只允许SELECT；禁止DROP/DELETE/INSERT/UPDATE；最大返回1000条。"
            "SQL Server语法：中文字符串必须加N前缀，如 N'生态环境局'；分页/限制用TOP，不支持LIMIT。"
            "database默认为XcAiDb。"
            "\n\n常用表说明："
            "\n- tender_notices：清洗后的目标公告主表，也是回答“某天有多少条招投标公告/有哪些公告”的最终事实表。包含title、notice_type、project_name、purchaser、winning_bidder、budget_amount、winning_amount、province、city、publish_date、project_category、summary、key_requirements_json、extraction_meta_json等字段。"
            "\n- 公告内容已合并到tender_notices，不再查询tender_notice_contents。raw_content为正文/列表文本；detail_fetched_at非空表示已获取知了详情，空值不能视为完整正文。detail_json保存详情API的data和meta，attachment_urls_json为附件JSON数组，detail_cost_units为最近一次详情请求积分，detail_fetched_at为UTC时间。"
            "\n- 查询具体项目先SELECT TOP 20 id,bid_id,title,purchaser,publish_date,url,detail_fetched_at FROM tender_notices WHERE title LIKE N'%具体项目名%' ORDER BY publish_date DESC；需要服务要求、技术指标、标段明细等正文信息时，将确认的bid_id传给zhiliao_tender_detail工具，工具自动获取并入库，多个同名公告应先确认，不猜测。"
            "\n- 列表统计不要SELECT *或读取大型raw_content/detail_json；仅选择所需独立列。money为API原始元金额，money_wan为原始万元金额；最终中标金额仍用winning_amount_wan_yuan，元金额可由它乘10000。"
            "\n- tender_candidates：列表页候选公告表，用于判断初筛和补录闭环状态。accepted候选表示已通过初筛或保留策略，不能据此认定与核心业务相关；accepted候选LEFT JOIN tender_notices后n.url IS NULL的数量，才表示仍缺详情/仍未入库。"
            "\n- API信息已有独立列：county区县、bid_id、caller_id、agency_name、winner_names中标/候选供应商原始列表、winner_ids、winner_moneys原始元金额列表、sm_names标的物列表、brand_names品牌列表、tender_names等；采购单位仍用purchaser，公告链接用url，省市用province/city。"
            "\n- 分类优先读取独立列business_type、content_tags、classification_status、notice_stage；原始副本仍保留在extraction_meta_json.classification。content_tags、winner_names、sm_names、brand_names等独立列为JSON数组，可用OPENJSON展开后精确匹配和GROUP BY统计；一次只展开所需数组，避免多个数组笛卡尔积。"
            "\n- winner_names包括API候选供应商，统计最终中标须筛选notice_stage='final_result'并按公告ID去重；统计金额用winning_amount_wan_yuan，不使用含义未确认的money/money_wan。不要把公告数当项目数，也不要把候选或更正金额重复计入中标合计。"
            "\n- 知了API回补与旧千里马记录可能包含同一公告。统计知了回补范围时增加bid_id IS NOT NULL，并按bid_id去重；跨来源统计须先明确去重口径，不直接累加两个来源的公告数。"
            "\n- tender_fetch_runs：抓取执行日志表，可能保留初次失败、补录中断、重试成功等多轮历史记录。它只用于排障，不是最终业务状态；不要累加saved_notices，不要仅因旧run存在detail_fetch_failures就判断补录未完成。"
            "\n\n判断口径："
            "\n- 最终入库数量：只统计tender_notices，按publish_date去重后的事实表结果为准。"
            "\n- 补录是否完成：统计accepted候选中尚未在tender_notices出现的数量；为0表示已入库闭环，即使历史run仍有失败日志；不表示已获取详情或所有业务分类均确认，仍需查看classification_status。"
            "\n- run状态解读：tender_fetch_runs.status=partial_failed/failed/interrupted只说明该执行批次有错误或被中断，不代表该日期最终未完成；需要结合最终入库和accepted_missing_notice判断。"
            "\n\n常见查询："
            "\n- 某日最终入库公告：SELECT TOP 50 title, notice_type, purchaser, publish_date FROM tender_notices WHERE publish_date = '2026-07-01' ORDER BY id DESC"
            "\n- 某日最终闭环统计：SELECT COUNT(*) AS accepted, SUM(CASE WHEN n.url IS NOT NULL THEN 1 ELSE 0 END) AS accepted_with_notice, SUM(CASE WHEN n.url IS NULL THEN 1 ELSE 0 END) AS accepted_missing_notice FROM tender_candidates c LEFT JOIN tender_notices n ON n.url = c.url WHERE c.publish_date = '2026-07-01' AND c.filter_status = 'accepted'"
            "\n- 某日候选初筛统计：SELECT filter_status, decision_source, COUNT(*) AS cnt FROM tender_candidates WHERE publish_date = '2026-07-01' GROUP BY filter_status, decision_source"
            "\n- 最近执行日志排障：SELECT TOP 10 id, target_date, status, total_candidates, detail_fetch_failures, saved_notices, started_at, finished_at FROM tender_fetch_runs ORDER BY started_at DESC"
            "\n\n提示：使用describe_table可查看白名单表的完整字段结构。"
        )
        from app.services.tenders.taxonomy import BUSINESS_TYPES, CONTENT_TAGS
        schema_description += (
            "\n- business_type类型合法值：" + "、".join(BUSINESS_TYPES) + "。"
            "\n- content_tags内容标签合法值：" + "、".join(CONTENT_TAGS) + "。"
            "\n- classification_status为classified或needs_review；待复核记录也保留，除非用户指定不要默认过滤。"
            "notice_stage为final_result最终结果、candidate候选、correction更正、contract合同、tender招标、other或unknown。"
            "\n- 分类查询示例：SELECT TOP 50 bid_id,title,business_type,content_tags,publish_date FROM tender_notices WHERE business_type=N'运维服务' ORDER BY publish_date DESC。"
            "\n- 标签查询示例：SELECT TOP 50 n.bid_id,n.title,n.publish_date FROM tender_notices n WHERE EXISTS (SELECT 1 FROM OPENJSON(n.content_tags) t WHERE t.value=N'AI') ORDER BY n.publish_date DESC。"
            "\n- 省份城市区县用province/city/county；供应商名称匹配用winner_names的OPENJSON，不把包含候选的原始名单都当最终中标。日期区间建议publish_date>=开始日期 AND publish_date<下月首日。"
        )
        super().__init__(
            tool_name="execute_tender_sql_query",
            tool_description="Execute tender information SQL queries on SQL Server database or get table structure",
            schema_description=schema_description,
            allowed_tables=TENDER_SQL_TABLES,
            default_database="XcAiDb",
            allow_information_schema_sql=False,
        )

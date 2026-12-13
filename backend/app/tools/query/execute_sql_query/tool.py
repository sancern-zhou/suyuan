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
import threading
import time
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


class SQLQueryTimeoutError(TimeoutError):
    """数据库语句超过配置的执行时间。"""


class SQLQueryOverloadError(RuntimeError):
    """数据源并发槽位在等待期限内不可用。"""


class _QueryCancelledError(RuntimeError):
    """查询在异步调用方取消后停止。"""


class _QueryExecutionState:
    """在线程间共享当前连接的 best-effort 取消句柄。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._connection = None
        self._cursor = None
        self.cancelled = False

    def attach(self, connection, cursor) -> bool:
        with self._lock:
            if self.cancelled:
                return False
            self._connection = connection
            self._cursor = cursor
            return True

    def detach(self, cursor) -> None:
        with self._lock:
            if self._cursor is cursor:
                self._cursor = None
                self._connection = None

    def cancel(self) -> None:
        # pyodbc 允许从另一个线程调用 Cursor.cancel；连接关闭是补充措施，
        # 实际取消速度仍取决于ODBC驱动/服务器，不能承诺立即终止。
        with self._lock:
            self.cancelled = True
            connection = self._connection
            cursor = self._cursor

        if cursor is not None:
            try:
                cursor.cancel()
            except Exception as exc:
                logger.warning("sql_query_cursor_cancel_failed", error=str(exc))
        if connection is not None:
            try:
                connection.close()
            except Exception as exc:
                logger.warning("sql_query_connection_cancel_close_failed", error=str(exc))


class _SourceSemaphoreRegistry:
    """进程级源库信号量；线程安全实现可跨事件循环共享，不绑定loop。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._semaphores: Dict[str, threading.BoundedSemaphore] = {}

    def get(self, source_key: str, max_concurrency: int) -> threading.BoundedSemaphore:
        with self._lock:
            semaphore = self._semaphores.get(source_key)
            if semaphore is None:
                semaphore = threading.BoundedSemaphore(max_concurrency)
                self._semaphores[source_key] = semaphore
            return semaphore


_QUERY_SEMAPHORES = _SourceSemaphoreRegistry()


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
TABLE_CALIBER_NOTES: dict[str, str] = {}


@dataclass
class OpsSQLContract:
    """项目侧注入的运维源库查询契约。

    共享工具只提供通用加载/校验机制（SELECT-only、白名单、describe_table、
    行数上限、结果元数据）；具体表清单与业务说明由项目 provider 注入
    （如广东由 data-ops access_policy 契约派生），避免在共享层维护项目表清单。

    - allowed_tables: 源库白名单表名（源库原名，匹配时大小写不敏感）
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
            "success": True,
            "mode": "table_index",
            "data": {"total": len(allowed), "groups": blocks},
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

        from config.settings import Settings

        runtime_settings = Settings()
        self.tool_name = tool_name
        self.default_database = default_database
        self.allow_information_schema_sql = allow_information_schema_sql
        # 未显式声明时保持历史行为（XcAi 服务器上的两个库）。
        self.allowed_databases = allowed_databases or ["XcAiDb", "AirPollutionAnalysis"]
        self.sql_validator = SQLValidator(max_limit=1000, allowed_tables=allowed_tables)
        self._query_timeout_seconds = runtime_settings.sqlserver_query_timeout_seconds
        self._query_max_concurrency = runtime_settings.sqlserver_query_max_concurrency
        self._query_acquire_timeout_seconds = runtime_settings.sqlserver_query_acquire_timeout_seconds
        self._query_state_local = threading.local()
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
                        "default": 50,
                        "minimum": 1,
                        "maximum": 1000,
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
                "summary": "describe_table 和 sql 参数不能同时使用，请只提供其中一个"
            }

        if not describe_table and not sql:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "summary": "请提供 describe_table（查看表结构）或 sql（执行查询）参数，二者必选其一"
            }

        # describe_table 不能为空字符串
        if describe_table is not None and not describe_table.strip():
            return {
                "status": "failed",
                "success": False,
                "data": None,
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
                    "summary": alternate_hint,
                }
            return await self._run_database_call(
                self._describe_table, database, describe_table
            )
        else:
            return await self._execute_sql_query(sql, database, limit, context)

    @staticmethod
    def _split_table_identifier(table_name: str) -> Optional[List[str]]:
        parts = [
            part.strip().strip('[]').strip()
            for part in table_name.strip().split('.')
        ]
        if len(parts) not in (1, 2):
            return None
        if any(not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', part) for part in parts):
            return None
        return parts

    def _resolve_describe_table(self, table_name: str):
        """按大小写不敏感、schema不放宽的方式解析白名单表。"""
        requested_parts = self._split_table_identifier(table_name)
        if requested_parts is None:
            return None
        requested_schema = requested_parts[-2].lower() if len(requested_parts) == 2 else None
        requested_bare = requested_parts[-1].lower()

        for allowed in self.sql_validator.ALLOWED_TABLES:
            allowed_parts = self._split_table_identifier(str(allowed))
            if allowed_parts is None or allowed_parts[-1].lower() != requested_bare:
                continue
            allowed_schema = allowed_parts[-2].lower() if len(allowed_parts) == 2 else None
            if (
                requested_schema is not None
                and allowed_schema is not None
                and requested_schema != allowed_schema
            ):
                continue
            effective_schema = requested_schema or allowed_schema
            return str(allowed), effective_schema, allowed_parts[-1]
        return None

    def _describe_table(self, table_name: str, database: str) -> Dict[str, Any]:
        """
        查看表结构（动态从数据库获取）

        Args:
            table_name: 表名
            database: 数据库名称

        Returns:
            表白名单内的字段结构，不返回样例数据或其他表名
        """
        resolved = self._resolve_describe_table(table_name)
        if resolved is None:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "summary": self._unknown_table_summary(table_name)
            }

        canonical_name, requested_schema, bare_name = resolved
        # 过滤掉系统视图（大小写和schema处理与SQL验证保持一致）
        if (
            canonical_name.lower().startswith('information_schema.')
            or (requested_schema or '').lower() == 'information_schema'
        ):
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "summary": f"不能查询系统视图 '{table_name}' 的结构"
            }

        try:
            # 表白名单校验后再参数化查询元数据；若调用方指定schema则严格限定。
            schema_sql = """
                SELECT TABLE_SCHEMA
                FROM INFORMATION_SCHEMA.TABLES
                WHERE TABLE_NAME = ?
            """
            schema_params = [bare_name]
            if requested_schema:
                schema_sql += " AND TABLE_SCHEMA = ?"
                schema_params.append(requested_schema)
            schema_sql += " ORDER BY TABLE_SCHEMA"
            schemas = self._execute_query(schema_sql, database, schema_params)

            if not schemas:
                return {
                    "status": "failed",
                    "success": False,
                    "data": None,
                    "summary": f"未找到白名单表 '{canonical_name}' 的结构信息，请核对表名和schema。"
                }

            # 同名表存在于多个schema时只描述一个确定目标，避免混合不同表的字段。
            table_schema = schemas[0]['TABLE_SCHEMA']
            sql = """
                SELECT
                    COLUMN_NAME,
                    DATA_TYPE,
                    CHARACTER_MAXIMUM_LENGTH,
                    IS_NULLABLE,
                    COLUMN_DEFAULT,
                    TABLE_SCHEMA
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ?
                ORDER BY ORDINAL_POSITION
            """
            columns = self._execute_query(
                sql, database, [table_schema, bare_name]
            )

            if not columns:
                return {
                    "status": "failed",
                    "success": False,
                    "data": None,
                    "summary": f"未找到白名单表 '{canonical_name}' 的结构信息，请核对表名和schema。"
                }

            full_table_name = f"{table_schema}.{bare_name}"

            # 表级口径注记（唯一键/写入机制推导的查询硬规则）
            caliber_note = (
                TABLE_CALIBER_NOTES.get(canonical_name)
                or TABLE_CALIBER_NOTES.get(bare_name, "")
            )
            note_section = f"\n{caliber_note}\n" if caliber_note else ""
            # 契约中文速查：模型按业务词从表目录定位到表后，先确认是不是要找的那张
            table_guide = self._table_guide_of(bare_name)
            guide_line = f"\n中文名: {table_guide}" if table_guide else ""
            # 项目契约注入的表级业务说明（业务键/时间字段/查询红线）
            contract = getattr(self, "_contract", None)
            if contract is not None:
                contract_note = (
                    contract.table_notes.get(canonical_name.lower())
                    or contract.table_notes.get(bare_name.lower())
                    or ""
                )
                if contract_note:
                    note_section += f"\n{contract_note}\n"

            # 格式化字段列表（包含schema信息）；describe_table 不读取业务数据行。
            fields_text = "\n".join([
                f"  - {col['COLUMN_NAME']} ({col['DATA_TYPE']}{'(' + str(col['CHARACTER_MAXIMUM_LENGTH']) + ')' if col['CHARACTER_MAXIMUM_LENGTH'] else ''}, {'可空' if col['IS_NULLABLE'] == 'YES' else '非空'})"
                for col in columns
            ])

            result = {
                "success": True,
                "data": {
                    "table_name": canonical_name,
                    "full_table_name": full_table_name,
                    "table_schema": table_schema,
                    "database": database,
                    "columns": columns,
                    # 保留既有返回键；为避免敏感数据泄露，不再查询或返回样例。
                    "sample_data": None
                },
                "summary": f"""表名: {full_table_name} (数据库: {database}){guide_line}

字段列表:
{fields_text}

字段总数: {len(columns)}
{note_section}提示：使用 {self.tool_name}(sql='SELECT TOP 200 * FROM {full_table_name}', database='{database}') 按需查询白名单字段"""
            }

            logger.info(
                "table_schema_described",
                table_name=canonical_name,
                table_schema=table_schema,
                field_count=len(columns),
                has_sample=False
            )

            return result

        except Exception as e:
            logger.error("describe_table_failed", table_name=table_name, error=str(e))
            return {
                "status": "failed",
                "success": False,
                "data": None,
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

        # 设置默认限制；显式非法值直接失败，避免负数TOP或静默改变调用方意图。
        if limit is None:
            limit = self.DEFAULT_LIMIT
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "summary": "limit 必须是大于等于1的整数"
            }

        # 保持历史兼容：大于上限的值收敛到1000，而不是放宽硬上限。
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
                    "summary": alternate_hint or (
                        f"SQL验证失败: {table_hint or error_msg + '。'}"
                        f"请使用 {self.tool_name}(describe_table='表名', database='{database}') "
                        "查看正确的表结构信息。"
                    ),
                }

            # 2. 始终在原查询外层限制 limit+1，不能信任任意嵌套位置已有的TOP。
            safe_sql = self._sanitize_limit_for_sqlserver(sql, limit)

            # 3. pyodbc同步调用离开事件循环，并受源库并发及语句超时约束。
            fetched_results = await self._run_database_call(
                self._execute_query, database, safe_sql
            )
            truncated = len(fetched_results) > limit
            results = fetched_results[:limit]

            # 结果元数据：来源库、实际行数与截断状态显式声明。
            # limit+1 探测到额外行才判定截断；恰好 limit 行即为完整结果。
            source_meta: Dict[str, Any] = {
                "database": database,
                "row_count": len(results),
                "row_limit": limit,
                "result_is_likely_truncated": truncated,
            }
            truncated_note = ""
            if truncated:
                truncated_note = (
                    f"（注意：结果超过 {limit} 行上限，已截断；"
                    "请分页、分批或加业务键/时间范围缩小范围后重查，不得当作完整结果使用）"
                )
            contract = getattr(self, "_contract", None)
            if contract is not None:
                from datetime import datetime
                source_meta.update({
                    "data_source": contract.data_source_label,
                    "queried_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "truncated": truncated,
                    "coverage_status": "row_limit_hit" if truncated else "complete",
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

        except SQLQueryTimeoutError as e:
            logger.warning("sql_query_timeout", database=database, error=str(e))
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "summary": f"查询超时：{e}。已请求取消数据库语句并关闭连接，请缩小查询范围后重试。"
            }

        except SQLQueryOverloadError as e:
            logger.warning("sql_query_overloaded", database=database, error=str(e))
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "summary": f"数据源繁忙：{e}。请稍后重试或缩小查询范围。"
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
                "summary": f"数据库 {database} 查询失败（{describe_query_failure(e)}），本次无法确认是否有匹配记录。"
            }

    @staticmethod
    def _has_top_level_clause(sql: str, pattern: str) -> bool:
        """检测括号外的SQL子句，忽略字符串、引用标识符和子查询/CTE内部。"""
        masked = SQLValidator._mask_quoted_regions(sql)
        matches = list(re.finditer(pattern, masked, re.IGNORECASE))
        if not matches:
            return False

        match_index = 0
        depth = 0
        for index, char in enumerate(masked):
            while match_index < len(matches) and matches[match_index].start() == index:
                if depth == 0:
                    return True
                match_index += 1
            if char == '(':
                depth += 1
            elif char == ')':
                depth = max(0, depth - 1)
        return False

    def _split_leading_cte(self, sql: str) -> tuple[str, str]:
        """把WITH前缀留在派生表之外，返回 (CTE前缀, 最终SELECT查询)。"""
        if not re.match(r'^\s*WITH\b', sql, re.IGNORECASE):
            return "", sql
        masked = SQLValidator._mask_quoted_regions(sql)
        matches = list(re.finditer(r'\bSELECT\b', masked, re.IGNORECASE))
        match_index = 0
        depth = 0
        for index, char in enumerate(masked):
            while match_index < len(matches) and matches[match_index].start() == index:
                if depth == 0:
                    select_start = matches[match_index].start()
                    return sql[:select_start], sql[select_start:]
                match_index += 1
            if char == '(':
                depth += 1
            elif char == ')':
                depth = max(0, depth - 1)
        return "", sql

    def _sanitize_limit_for_sqlserver(self, sql: str, limit: int) -> str:
        """用派生表在最外层执行TOP(limit+1)，保留原查询的TOP/UNION/CTE语义。

        SQL Server要求带顶层ORDER BY的派生表同时使用TOP/OFFSET。仅在已有
        顶层排序但缺少这两个子句时补 OFFSET 0；无排序的原始SELECT保持不变。
        """
        effective_limit = min(max(int(limit), 1), self.sql_validator.max_limit)
        normalized_sql = sql.rstrip().rstrip(';').rstrip()
        cte_prefix, inner_sql = self._split_leading_cte(normalized_sql)
        has_order = self._has_top_level_clause(inner_sql, r'\bORDER\s+BY\b')
        has_offset = self._has_top_level_clause(inner_sql, r'\bOFFSET\b')
        has_top = self._has_top_level_clause(inner_sql, r'\bTOP\b')

        if has_order and not has_offset and not has_top:
            inner_sql += "\nOFFSET 0 ROWS"

        return (
            f"{cte_prefix}SELECT TOP {effective_limit + 1} * FROM (\n"
            f"{inner_sql}\n"
            ") AS _suyuan_row_limit"
        )

    def _query_source_key(self, database: str) -> str:
        source = "ops" if getattr(self, "_use_ops_connection", False) else "sqlserver"
        return f"{source}:{database.casefold()}"

    @staticmethod
    def _release_query_slot_when_done(task, semaphore) -> None:
        # 超时只取消调用方等待；真正的worker结束后才能释放源库名额。
        semaphore.release()
        if not task.cancelled():
            # 调用方已离开时也消费异常，避免未观察任务异常日志噪声。
            task.exception()

    async def _cancel_database_call(self, state: _QueryExecutionState) -> None:
        # ODBC取消/关闭也可能阻塞，绝不直接在事件循环线程执行。
        cancellation = asyncio.create_task(asyncio.to_thread(state.cancel))
        try:
            await asyncio.wait_for(asyncio.shield(cancellation), timeout=2.0)
        except TimeoutError:
            logger.warning("sql_query_cancel_cleanup_timeout")

    def _call_with_query_state(self, state, function, *args):
        if not hasattr(self, "_query_state_local"):
            self._query_state_local = threading.local()
        self._query_state_local.state = state
        try:
            return function(*args)
        finally:
            self._query_state_local.state = None

    async def _acquire_query_slot(self, semaphore, database: str, timeout: float) -> None:
        """以非阻塞尝试+异步睡眠等待进程级名额，不占额外线程或绑定事件循环。"""
        deadline = time.monotonic() + timeout
        while True:
            if semaphore.acquire(blocking=False):
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SQLQueryOverloadError(
                    f"数据库 {database} 的并发名额在 {timeout} 秒内不可用"
                )
            await asyncio.sleep(min(0.05, remaining))

    async def _run_database_call(self, function, database: str, *args):
        """在进程内源库并发上限内运行同步ODBC调用，并提供有界等待。"""
        semaphore = _QUERY_SEMAPHORES.get(
            self._query_source_key(database),
            getattr(self, "_query_max_concurrency", 4),
        )
        await self._acquire_query_slot(
            semaphore,
            database,
            getattr(self, "_query_acquire_timeout_seconds", 5.0),
        )

        state = _QueryExecutionState()
        worker = asyncio.create_task(asyncio.to_thread(
            self._call_with_query_state, state, function, *args, database
        ))
        worker.add_done_callback(
            lambda task: self._release_query_slot_when_done(task, semaphore)
        )
        try:
            return await asyncio.wait_for(
                asyncio.shield(worker),
                timeout=getattr(self, "_query_timeout_seconds", 30),
            )
        except TimeoutError as exc:
            await self._cancel_database_call(state)
            raise SQLQueryTimeoutError(
                f"数据库 {database} 超过 "
                f"{getattr(self, '_query_timeout_seconds', 30)} 秒语句超时"
            ) from exc
        except asyncio.CancelledError:
            # 调用方取消时保持worker任务本身运行，由cancel/close促使其尽快退出；
            # 其完成回调负责释放并发名额，不能直接cancel任务造成名额提前释放。
            await self._cancel_database_call(state)
            raise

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
                        rows = await self._run_database_call(
                            self._execute_query,
                            database,
                            "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
                            f"WHERE TABLE_NAME = '{table_name}' AND TABLE_SCHEMA = '{schema_name}'",
                        )
                        self._table_types_cache[cache_key] = {
                            str(row["COLUMN_NAME"]): str(row["DATA_TYPE"]) for row in rows
                        }
                    except Exception as exc:
                        logger.warning(
                            "sql_query_type_metadata_failed",
                            database=database,
                            table=table,
                            error=str(exc),
                        )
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
        except Exception as exc:
            logger.warning("sql_query_data_shape_failed", database=database, error=str(exc))
            return build_data_shape(infer_column_types(results), len(results), "inferred")

    def _execute_query(self, sql: str, database: str, parameters: Optional[list] = None) -> list:
        """执行SQL查询；Connection.timeout 是语句超时，connect timeout 仅控制登录。"""
        connection_string = self._get_connection_string(database)
        state = getattr(getattr(self, "_query_state_local", None), "state", None)
        query_timeout = getattr(self, "_query_timeout_seconds", 30)
        conn = None
        cursor = None

        try:
            if state is not None and state.cancelled:
                raise _QueryCancelledError("查询已在连接前取消")
            conn = pyodbc.connect(connection_string, timeout=30)
            conn.timeout = query_timeout
            cursor = conn.cursor()
            if state is not None and not state.attach(conn, cursor):
                raise _QueryCancelledError("查询已在执行前取消")

            if parameters is None:
                cursor.execute(sql)
            else:
                cursor.execute(sql, *parameters)
            if state is not None and state.cancelled:
                raise _QueryCancelledError("查询已取消")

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
            if state is not None:
                state.detach(cursor)
            if cursor is not None:
                try:
                    cursor.close()
                except Exception as exc:
                    logger.warning("sql_query_cursor_close_failed", error=str(exc))
            if conn is not None:
                try:
                    conn.close()
                except Exception as exc:
                    logger.warning("sql_query_connection_close_failed", error=str(exc))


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
            "运维表单用 execute_ops_sql_query。各表字段用 describe_table 获取。"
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

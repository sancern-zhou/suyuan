"""项目工具按共享注册阶段挂接，保留同优先级工具的插入顺序。"""

from app.tools import _loading_tool, is_project_tool_enabled, logger
from config.settings import Settings


def build_ops_tool():
    if not Settings().ops_sqlserver_configured:
        return None
    # 继续沿用广东原有的策略加载失败处理，保留告警与历史白名单。
    try:
        from app.tools.query.guangdong_ops_source_contract import (
            GuangdongOpsSQLQueryTool,
            build_guangdong_ops_contract,
        )
        contract = build_guangdong_ops_contract()
        logger.info(
            "ops_sql_contract_loaded", source="guangdong_access_policy",
            tables=len(contract.allowed_tables), notes=len(contract.table_notes),
        )
    except Exception as exc:
        logger.warning("ops_sql_contract_load_failed", error=str(exc))
        from app.tools.query.execute_sql_query.tool import ExecuteOpsSQLQueryTool
        return ExecuteOpsSQLQueryTool()
    return GuangdongOpsSQLQueryTool(contract=contract)


def register_components(registry, context):
    with _loading_tool("get_vocs_data"):
        from app.tools.guangdong.component_query.get_vocs_data import GetVOCsDataTool
        registry.register(GetVOCsDataTool(), priority=61)

    with _loading_tool("get_pm25_ionic"):
        from app.tools.guangdong.component_query.get_pm25_ionic.tool import GetPM25IonicTool
        registry.register(GetPM25IonicTool(), priority=63)

    with _loading_tool("get_pm25_carbon"):
        from app.tools.guangdong.component_query.get_pm25_carbon.tool import GetPM25CarbonTool
        registry.register(GetPM25CarbonTool(), priority=64)

    with _loading_tool("get_pm25_crustal"):
        from app.tools.guangdong.component_query.get_pm25_crustal.tool import GetPM25CrustalTool
        registry.register(GetPM25CrustalTool(), priority=65)

    with _loading_tool("get_vocs_species"):
        from app.tools.guangdong.component_query.get_vocs_species.tool import GetVOCsSpeciesTool
        registry.register(GetVOCsSpeciesTool(), priority=66)

    with _loading_tool("get_vocs_ofp"):
        from app.tools.guangdong.component_query.get_vocs_ofp.tool import GetVOCsOFPTool
        registry.register(GetVOCsOFPTool(), priority=67)

    with _loading_tool("get_ofp_top10"):
        from app.tools.guangdong.component_query.get_ofp_top10.tool import GetOFPTop10Tool
        registry.register(GetOFPTop10Tool(), priority=68)

    with _loading_tool("get_pm25_recovery"):
        from app.tools.guangdong.component_query.get_pm25_recovery.tool import GetPM25RecoveryTool
        registry.register(GetPM25RecoveryTool(), priority=69)

    with _loading_tool("get_pm25_trace"):
        from app.tools.guangdong.component_query.get_pm25_trace.tool import GetPM25TraceTool
        registry.register(GetPM25TraceTool(), priority=71)


def register_monitoring(registry, context):
    gd_suncere_tool_registrations = (
        ("query_gd_suncere_city_hour", "QueryGDSuncereCityHourTool", 32),
        ("query_gd_suncere_station_hour_new", "QueryGDSuncereStationHourTool", 33),
        ("query_gd_suncere_station_day_new", "QueryGDSuncereStationDayTool", 34),
        ("query_gd_suncere_regional_comparison", "QueryGDSuncereRegionalComparisonTool", 35),
        ("query_gd_suncere_city_day", "QueryGDSuncereCityDayTool", 36),
        ("query_gd_suncere_district_day", "QueryGDSuncereDistrictDayTool", 36),
        ("query_gd_suncere_district_hour", "QueryGDSuncereDistrictHourTool", 36),
        ("query_gd_suncere_city_publish", "QueryGDSuncereCityPublishTool", 37),
        ("query_gd_suncere_city_rank", "QueryGDSuncereCityRankTool", 37),
        ("query_gd_suncere_data_center_publish", "QueryGDSuncereDataCenterPublishTool", 37),
        ("query_gd_suncere_district_report", "QueryGDSuncereDistrictReportTool", 37),
    )
    gd_legacy_module = "app.tools.query.query_gd_suncere.tool_wrapper"
    if is_project_tool_enabled(context, "legacy", "query_gd_suncere"):
        for tool_name, class_name, priority in gd_suncere_tool_registrations:
            try:
                module = __import__(gd_legacy_module, fromlist=[class_name])
                registry.register(getattr(module, class_name)(), priority=priority)
                logger.info("tool_loaded", tool=tool_name)
            except ImportError as e:
                logger.warning("tool_import_failed", tool=tool_name, error=str(e))

    station_statistic_registrations = (
        ("query_station_data_statistics", "QueryStationDataStatisticsTool", 38),
        ("query_station_ranking_statistics", "QueryStationRankingStatisticsTool", 38),
        ("query_station_alarm_logs", "QueryStationAlarmLogsTool", 38),
    )
    station_statistic_module = "app.tools.guangdong.station_statistics.tool"
    if is_project_tool_enabled(context, "legacy", "query_gd_suncere"):
        for tool_name, class_name, priority in station_statistic_registrations:
            try:
                module = __import__(station_statistic_module, fromlist=[class_name])
                registry.register(getattr(module, class_name)(), priority=priority)
                logger.info("tool_loaded", tool=tool_name)
            except ImportError as e:
                logger.warning("tool_import_failed", tool=tool_name, error=str(e))


def register_catalogs(registry, context):
    try:
        from app.agent.evaluation.jobs import register_evaluation_handler
        from app.tools.guangdong.ops_audit_evaluation import (
            JOB_KIND, GuangdongOpsAuditEvaluationTool, run_audit_evaluation_job,
        )
        registry.register(GuangdongOpsAuditEvaluationTool(), priority=52)
        register_evaluation_handler("guangdong", JOB_KIND, run_audit_evaluation_job)
        logger.info("tool_loaded", tool="gd_ops_audit_evaluation")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="gd_ops_audit_evaluation", error=str(e))
    with _loading_tool("execute_guangdong_mart_sql"):
        from app.tools.query.guangdong_ops_sql_query.tool import ExecuteGuangdongMartSQLTool
        registry.register(ExecuteGuangdongMartSQLTool(), priority=47)
    with _loading_tool("guangdong_query_metrics"):
        from app.tools.query.guangdong_cube_metrics.tool import GuangdongQueryMetricsTool
        registry.register(GuangdongQueryMetricsTool(), priority=47)
    # Web 助手受限聚合入口：成员受允许名单约束，口径、质量门与审计同上。
    with _loading_tool("query_guangdong_ops_metrics"):
        from app.tools.query.guangdong_ops_metrics.tool import QueryGuangdongOpsMetricsTool
        registry.register(QueryGuangdongOpsMetricsTool(), priority=47)
    # 广东例行工单审核成效确定性汇总（累计/按月/业务键去重/覆盖率/缺口）。
    with _loading_tool("query_guangdong_routine_audit_effectiveness"):
        from app.tools.query.guangdong_audit_effectiveness import (
            QueryGuangdongAuditEffectivenessTool,
        )
        registry.register(QueryGuangdongAuditEffectivenessTool(), priority=47)

    # 广东站点目录查询（provider + tool 成对注册进共享站点目录服务，模式同许昌）
    if is_project_tool_enabled(context, "legacy", "guangdong_station_catalog"):
        try:
            from app.services.station_directory import get_station_directory_registry
            from app.tools.guangdong.station_catalog.provider import (
                GuangdongStationCatalogProvider,
            )
            from app.tools.guangdong.station_catalog.tool import GuangdongStationCatalogTool

            station_provider = GuangdongStationCatalogProvider()
            get_station_directory_registry().register(
                station_provider, projects=["guangdong"]
            )
            registry.register(
                GuangdongStationCatalogTool(provider=station_provider), priority=47
            )
            logger.info("tool_loaded", tool="guangdong_station_catalog")
        except (ImportError, KeyError) as e:
            logger.warning(
                "tool_import_failed",
                tool="guangdong_station_catalog",
                error=str(e),
            )

    # 广东监测体系站点地理目录（与运维台账/组分体系并列的第三套站点体系，
    # 复用 station_directory 底座；按名注册，不改写项目的目录绑定）
    if is_project_tool_enabled(context, "legacy", "monitoring_station_catalog"):
        try:
            from app.services.station_directory import get_station_directory_registry
            from app.tools.guangdong.monitoring_station_catalog.provider import (
                MonitoringStationCatalogProvider,
            )
            from app.tools.guangdong.monitoring_station_catalog.tool import (
                MonitoringStationCatalogTool,
            )

            monitoring_provider = MonitoringStationCatalogProvider()
            get_station_directory_registry().register(monitoring_provider)
            registry.register(
                MonitoringStationCatalogTool(provider=monitoring_provider), priority=47
            )
            logger.info("tool_loaded", tool="monitoring_station_catalog")
        except (ImportError, KeyError) as e:
            logger.warning(
                "tool_import_failed",
                tool="monitoring_station_catalog",
                error=str(e),
            )

    # 广东组分体系站点地理目录（geo_mappings + 城市归属，服务 query_component）
    if is_project_tool_enabled(context, "legacy", "component_station_catalog"):
        try:
            from app.services.station_directory import get_station_directory_registry
            from app.tools.guangdong.component_station_catalog.provider import (
                ComponentStationCatalogProvider,
            )
            from app.tools.guangdong.component_station_catalog.tool import (
                ComponentStationCatalogTool,
            )

            component_provider = ComponentStationCatalogProvider()
            get_station_directory_registry().register(component_provider)
            registry.register(
                ComponentStationCatalogTool(provider=component_provider), priority=47
            )
            logger.info("tool_loaded", tool="component_station_catalog")
        except (ImportError, KeyError) as e:
            logger.warning(
                "tool_import_failed",
                tool="component_station_catalog",
                error=str(e),
            )


def register_reports(registry, context):
    # 城市标准报表工具（直接调用统计查询 API，不本地重算）
    try:
        from app.tools.guangdong.city_standard_report.tool import (
            QueryCityStandardReportTool,
            QueryCityStandardYoyReportTool,
        )
        registry.register(QueryCityStandardReportTool(), priority=47)
        registry.register(QueryCityStandardYoyReportTool(), priority=47)
        logger.info("tool_loaded", tool="query_city_standard_report")
        logger.info("tool_loaded", tool="query_city_standard_yoy_report")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="query_city_standard_report", error=str(e))

    try:
        from app.tools.guangdong.station_standard_report.tool import (
            QueryStationStandardReportTool,
            QueryStationStandardYoyReportTool,
        )
        registry.register(QueryStationStandardReportTool(), priority=47)
        registry.register(QueryStationStandardYoyReportTool(), priority=47)
        logger.info("tool_loaded", tool="query_station_standard_report")
        logger.info("tool_loaded", tool="query_station_standard_yoy_report")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="query_station_standard_report", error=str(e))


def register_station_reports(registry, context):
    with _loading_tool("station_operation_daily"):
        from .station_operation_daily import StationOperationDailyTool

        registry.register(StationOperationDailyTool(), priority=298)


REGISTRARS = {
    "station_reports": register_station_reports,
    "components": register_components,
    "monitoring": register_monitoring,
    "catalogs": register_catalogs,
    "reports": register_reports,
}

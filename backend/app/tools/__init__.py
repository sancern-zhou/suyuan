"""
LLM Tools

给LLM提供可调用的函数（Function Calling）

工具分类：
1. Query Tools - 查询工具（从数据库读取数据）
   - get_air_quality - 空气质量查询
   - get_weather_data - 气象数据查询
   - get_weather_forecast - 天气预报查询
   - get_current_weather - 实时天气查询
   - get_fire_hotspots - 火点数据查询
   - get_dust_data - 扬尘数据查询
   - get_component_data - 组分数据查询（VOCs/颗粒物，广东省超级站，已废弃）
   - get_vocs_data - VOCs组分数据查询（端口9092）
   - get_5min_data - 5分钟数据查询（站点污染物浓度和气象数据）

2. Analysis Tools - 分析工具（执行计算和分析）
   - calculate_pm_pmf - PM2.5/PM10颗粒物PMF源解析（广东省超级站）
   - calculate_vocs_pmf - VOCs挥发性有机物PMF源解析（仅用于臭氧溯源）

3. Visualization Tools - 可视化工具（生成图表和地图配置）
   - execute_echarts_python - 生成前端交互式 ECharts 图表
   - create_business_chart - 绘制特定业务图型和固定报告模板
   - create_data_chart - 用结构化数据绘制趋势、对比与占比图（不执行代码）
   - generate_map - 生成高德地图配置

4. Task Management Tools - 任务管理工具（housekeeping状态管理）
   - TaskCreate / TaskUpdate / TaskList / TaskGet - 增量管理当前会话任务清单

**工具选择决策：**
- 问数模式主要绘图、前端交互式图表 → execute_echarts_python
- 专家/报告模式主要绘图 → execute_python（共享报告主题）
- 已支持的专用业务图型 → 所有模式必须使用 create_business_chart，优先于模式默认工具
"""

import structlog

from app.project_config.loader import load_project_context
from app.project_config.models import ProjectContext
from app.tools.base.registry import ToolRegistry
from config.settings import settings

logger = structlog.get_logger()

GIS_TOOL_NAMES = frozenset({
    "generate_map",
    "create_map_point_asset",
    "visual_interaction",
    "resolve_map_data_asset",
    "get_map_program_receipt",
    "wait_map_program_receipt",
    "spatial_analysis",
    "spatial_interpolation",
})


def is_project_tool_enabled(
    context: ProjectContext,
    owner: str,
    tool_name: str,
) -> bool:
    """Return whether a project explicitly enables a tool owned by a module."""
    return (
        owner in context.enabled_modules
        and tool_name in context.manifest.backend.tools
    )


def is_project_tool_disabled(context: ProjectContext, tool_name: str) -> bool:
    """Return whether the active project explicitly disables a shared tool."""
    return tool_name in context.manifest.backend.disabled_tools


def _register_gis_tools(registry: ToolRegistry) -> None:
    registrations = (
        (
            "app.tools.visualization.generate_map.tool",
            "GenerateMapTool",
            210,
            "generate_map",
        ),
        (
            "app.tools.gisctl.create_map_point_asset_tool",
            "CreateMapPointAssetTool",
            213,
            "create_map_point_asset",
        ),
        ("app.tools.gisctl.tool", "GisctlTool", 214, "visual_interaction"),
        (
            "app.tools.gisctl.asset_resolver_tool",
            "ResolveMapDataAssetTool",
            215,
            "resolve_map_data_asset",
        ),
        (
            "app.tools.spatial.spatial_analysis.tool",
            "SpatialAnalysisTool",
            218,
            "spatial_analysis",
        ),
        (
            "app.tools.spatial.spatial_interpolation.tool",
            "SpatialInterpolationTool",
            219,
            "spatial_interpolation",
        ),
    )
    for module_name, class_name, priority, tool_name in registrations:
        try:
            module = __import__(module_name, fromlist=[class_name])
            registry.register(getattr(module, class_name)(), priority=priority)
            logger.info("tool_loaded", tool=tool_name)
        except ImportError as exc:
            logger.warning("tool_import_failed", tool=tool_name, error=str(exc))

    try:
        from app.tools.gisctl.map_program_receipt_tool import (
            MapProgramReceiptTool,
            WaitMapProgramReceiptTool,
        )

        registry.register(MapProgramReceiptTool(), priority=216)
        registry.register(WaitMapProgramReceiptTool(), priority=217)
        logger.info("tool_loaded", tool="get_map_program_receipt")
        logger.info("tool_loaded", tool="wait_map_program_receipt")
    except ImportError as exc:
        logger.warning("tool_import_failed", tool="get_map_program_receipt", error=str(exc))


def create_global_tool_registry(context: ProjectContext | None = None) -> ToolRegistry:
    """
    创建并初始化全局工具注册表

    Returns:
        ToolRegistry: 已注册所有可用工具的注册表
    """
    registry = ToolRegistry(registry_name="global")
    context = context or load_project_context(settings.project_id)

    # ========================================
    # Query Tools（查询工具）
    # ========================================

    try:
        from app.tools.query.get_air_quality.tool import GetAirQualityTool
        registry.register(GetAirQualityTool(), priority=10)
        logger.info("tool_loaded", tool="get_air_quality")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="get_air_quality", error=str(e))

    try:
        from app.tools.query.get_weather_data.tool import GetWeatherDataTool
        registry.register(GetWeatherDataTool(), priority=20)
        logger.info("tool_loaded", tool="get_weather_data")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="get_weather_data", error=str(e))

    if not is_project_tool_disabled(context, "get_weather_forecast"):
        try:
            from app.tools.query.get_weather_forecast.tool import GetWeatherForecastTool
            registry.register(GetWeatherForecastTool(), priority=30)
            logger.info("tool_loaded", tool="get_weather_forecast")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="get_weather_forecast", error=str(e))

    try:
        from app.tools.query.get_current_weather.tool import GetCurrentWeatherTool
        registry.register(GetCurrentWeatherTool(), priority=15)
        logger.info("tool_loaded", tool="get_current_weather")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="get_current_weather", error=str(e))

    try:
        from app.tools.query.get_platform_weather_image.tool import GetPlatformWeatherImageTool
        registry.register(GetPlatformWeatherImageTool(), priority=17)
        logger.info("tool_loaded", tool="get_platform_weather_image")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="get_platform_weather_image", error=str(e))

    try:
        from app.tools.query.get_fire_hotspots.tool import GetFireHotspotsTool
        registry.register(GetFireHotspotsTool(), priority=40)
        logger.info("tool_loaded", tool="get_fire_hotspots")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="get_fire_hotspots", error=str(e))

    try:
        from app.tools.query.get_dust_data.tool import GetDustDataTool
        registry.register(GetDustDataTool(), priority=50)
        logger.info("tool_loaded", tool="get_dust_data")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="get_dust_data", error=str(e))


    # ========================================
    # VOCs and Particulate Data Tools (V2.0 - Split)
    # ========================================

    try:
        from app.tools.query.get_vocs_data import GetVOCsDataTool
        registry.register(GetVOCsDataTool(), priority=61)
        logger.info("tool_loaded", tool="get_vocs_data")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="get_vocs_data", error=str(e))

    # ========================================
    # PM2.5 Component Query Tools (Structured)
    # ========================================

    try:
        from app.tools.query.get_pm25_ionic.tool import GetPM25IonicTool
        registry.register(GetPM25IonicTool(), priority=63)
        logger.info("tool_loaded", tool="get_pm25_ionic")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="get_pm25_ionic", error=str(e))

    try:
        from app.tools.query.get_pm25_carbon.tool import GetPM25CarbonTool
        registry.register(GetPM25CarbonTool(), priority=64)
        logger.info("tool_loaded", tool="get_pm25_carbon")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="get_pm25_carbon", error=str(e))

    try:
        from app.tools.query.get_pm25_crustal.tool import GetPM25CrustalTool
        registry.register(GetPM25CrustalTool(), priority=65)
        logger.info("tool_loaded", tool="get_pm25_crustal")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="get_pm25_crustal", error=str(e))

    # ========================================
    # Super-station Component Query Tools (Phase 2: species/OFP/recovery/trace)
    # 广东超站组分查询二期，模块本体在 backend/app/tools/guangdong/component_query/，
    # 仅广东部署注册（工具名不变，project.yaml 白名单按名引用不受迁移影响）。
    # ========================================

    if getattr(context.manifest, "project", "") == "guangdong":
        try:
            from app.tools.guangdong.component_query.get_vocs_species.tool import GetVOCsSpeciesTool
            registry.register(GetVOCsSpeciesTool(), priority=66)
            logger.info("tool_loaded", tool="get_vocs_species")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="get_vocs_species", error=str(e))

        try:
            from app.tools.guangdong.component_query.get_vocs_ofp.tool import GetVOCsOFPTool
            registry.register(GetVOCsOFPTool(), priority=67)
            logger.info("tool_loaded", tool="get_vocs_ofp")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="get_vocs_ofp", error=str(e))

        try:
            from app.tools.guangdong.component_query.get_ofp_top10.tool import GetOFPTop10Tool
            registry.register(GetOFPTop10Tool(), priority=68)
            logger.info("tool_loaded", tool="get_ofp_top10")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="get_ofp_top10", error=str(e))

        try:
            from app.tools.guangdong.component_query.get_pm25_recovery.tool import GetPM25RecoveryTool
            registry.register(GetPM25RecoveryTool(), priority=69)
            logger.info("tool_loaded", tool="get_pm25_recovery")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="get_pm25_recovery", error=str(e))

        try:
            from app.tools.guangdong.component_query.get_pm25_trace.tool import GetPM25TraceTool
            registry.register(GetPM25TraceTool(), priority=71)
            logger.info("tool_loaded", tool="get_pm25_trace")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="get_pm25_trace", error=str(e))

    try:
        from app.tools.query.get_nearby_stations.tool import GetNearbyStationsTool
        registry.register(GetNearbyStationsTool(), priority=70)
        logger.info("tool_loaded", tool="get_nearby_stations")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="get_nearby_stations", error=str(e))

    try:
        from app.tools.query.get_universal_meteorology.tool import UniversalMeteorologyTool
        registry.register(UniversalMeteorologyTool(), priority=25)
        logger.info("tool_loaded", tool="get_universal_meteorology")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="get_universal_meteorology", error=str(e))

    if not is_project_tool_disabled(context, "get_observed_meteorology"):
        try:
            from app.tools.query.get_observed_meteorology.tool import GetObservedMeteorologyTool
            registry.register(GetObservedMeteorologyTool(), priority=26)
            logger.info("tool_loaded", tool="get_observed_meteorology")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="get_observed_meteorology", error=str(e))

    # 济宁国控站清单属数据工作专用工具，不属于任何部署项目的业务链路，
    # 按项目声明启用（modules 声明 jining-air-quality 且 backend.tools 列出工具名）。
    if is_project_tool_enabled(context, "jining-air-quality", "get_jining_regular_stations"):
        try:
            from app.tools.query.get_jining_regular_stations.tool import GetJiningRegularStationsTool
            registry.register(GetJiningRegularStationsTool(), priority=31)
            logger.info("tool_loaded", tool="get_jining_regular_stations")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="get_jining_regular_stations", error=str(e))

    if is_project_tool_enabled(context, "legacy", "analyze_city_pollutant_rankings"):
        try:
            from app.tools.query.city_pollutant_rankings.tool import CityPollutantRankingsTool
            registry.register(CityPollutantRankingsTool(), priority=45)
            logger.info("tool_loaded", tool="analyze_city_pollutant_rankings")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="analyze_city_pollutant_rankings", error=str(e))

    # 广东省 Suncere API 查询工具（项目专属，默认不注册；
    # 需要的项目在 manifest 的 modules 中启用 legacy 并在 backend.tools 中声明）
    gd_suncere_tool_registrations = (
        ("query_gd_suncere_city_hour", "QueryGDSuncereCityHourTool", 32),
        ("query_gd_suncere_station_hour_new", "QueryGDSuncereStationHourTool", 33),
        ("query_gd_suncere_station_day_new", "QueryGDSuncereStationDayTool", 34),
        ("query_gd_suncere_regional_comparison", "QueryGDSuncereRegionalComparisonTool", 35),
        ("query_gd_suncere_city_day", "QueryGDSuncereCityDayTool", 36),
        ("query_gd_suncere_district_day", "QueryGDSuncereDistrictDayTool", 36),
        ("query_gd_suncere_district_report", "QueryGDSuncereDistrictReportTool", 37),
        ("query_gd_suncere_report_compare", "QueryGDSuncereReportCompareTool", 38),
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

    # 全国省份/城市空气质量查询工具（GDQFWS参考项目）
    try:
        from app.tools.query.query_national_air_quality.tool_wrapper import QueryNationalProvinceAirQualityTool
        registry.register(QueryNationalProvinceAirQualityTool(), priority=46)
        logger.info("tool_loaded", tool="query_national_province_air_quality")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="query_national_province_air_quality", error=str(e))

    # 【暂时下线 2026-10-27】国家城市环境空气质量发布数据查询不对 Agent 暴露，恢复时取消注释
    # try:
    #     from app.tools.query.query_national_air_quality.tool_wrapper import QueryNationalCityAirQualityTool
    #     registry.register(QueryNationalCityAirQualityTool(), priority=47)
    #     logger.info("tool_loaded", tool="query_national_city_air_quality")
    # except ImportError as e:
    #     logger.warning("tool_import_failed", tool="query_national_city_air_quality", error=str(e))

    try:
        from app.tools.query.get_satellite_data.tool import GetSatelliteDataTool
        registry.register(GetSatelliteDataTool(), priority=43)
        logger.info("tool_loaded", tool="get_satellite_data")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="get_satellite_data", error=str(e))

    if is_project_tool_enabled(context, "satellite", "get_gems_image"):
        try:
            from app.tools.query.get_gems_image.tool import GetGemsImageTool
            registry.register(GetGemsImageTool(), priority=43)
            logger.info("tool_loaded", tool="get_gems_image")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="get_gems_image", error=str(e))

    if is_project_tool_enabled(context, "satellite", "get_sentinel5p_image"):
        try:
            from app.tools.query.get_sentinel5p_image.tool import GetSentinel5PImageTool
            registry.register(GetSentinel5PImageTool(), priority=43)
            logger.info("tool_loaded", tool="get_sentinel5p_image")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="get_sentinel5p_image", error=str(e))

    # 江西项目专属噪声数据查询工具
    if is_project_tool_enabled(
        context,
        "jiangxi-noise",
        "get_jiangxi_noise_data",
    ):
        try:
            from app.tools.query.query_jiangxi_noise.tool import GetJiangxiNoiseDataTool

            registry.register(GetJiangxiNoiseDataTool(), priority=48)
            logger.info("tool_loaded", tool="get_jiangxi_noise_data")
        except ImportError as e:
            logger.warning(
                "tool_import_failed",
                tool="get_jiangxi_noise_data",
                error=str(e),
            )

    # XcAiDb SQL Server 城市历史数据查询工具
    try:
        from app.tools.query.query_xcai_city_history.tool import QueryXcAiCityHistoryTool
        registry.register(QueryXcAiCityHistoryTool(), priority=44)
        logger.info("tool_loaded", tool="query_xcai_city_history")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="query_xcai_city_history", error=str(e))

    # 通用SQL执行工具
    try:
        from app.tools.query.execute_sql_query.tool import ExecuteOpsSQLQueryTool, ExecuteSQLQueryTool, ExecuteTenderSQLQueryTool
        registry.register(ExecuteSQLQueryTool(project_id=context.manifest.project), priority=47)
        logger.info("tool_loaded", tool="execute_sql_query")
        registry.register(ExecuteTenderSQLQueryTool(), priority=47)
        logger.info("tool_loaded", tool="execute_tender_sql_query")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="execute_sql_query", error=str(e))

    # 江苏运维主题数据集受控SQL（部署新增: jiangsu_mart 语义层, agent_reader 只读）
    try:
        from app.tools.query.jiangsu_ops_sql_query.tool import ExecuteJiangsuOpsSQLQueryTool
        registry.register(ExecuteJiangsuOpsSQLQueryTool(), priority=47)
        logger.info("tool_loaded", tool="execute_jiangsu_mart_sql")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="execute_jiangsu_mart_sql", error=str(e))

    # 江苏运维指标语义层（部署新增 2026-10-02: Cube Core REST, 口径唯一免SQL）
    try:
        from app.tools.query.jiangsu_cube_metrics.tool import JiangsuQueryMetricsTool
        registry.register(JiangsuQueryMetricsTool(), priority=47)
        logger.info("tool_loaded", tool="jiangsu_query_metrics")
        # Web 助手受限聚合入口：成员受允许名单约束，口径、质量门与审计同上。
        from app.tools.query.jiangsu_ops_metrics.tool import JiangsuOpsMetricsTool
        registry.register(JiangsuOpsMetricsTool(), priority=47)
        logger.info("tool_loaded", tool="query_jiangsu_ops_metrics")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="jiangsu_query_metrics", error=str(e))

    # 智能事件中心 PostgreSQL 结构化查询工具（按模式注入事件中心表白名单）。
    if is_project_tool_enabled(context, "legacy", "execute_smart_event_sql_query"):
        try:
            from app.tools.jiangsu.execute_smart_event_sql_query.tool import ExecuteSmartEventSQLQueryTool

            registry.register(ExecuteSmartEventSQLQueryTool(), priority=47)
            logger.info("tool_loaded", tool="execute_smart_event_sql_query")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="execute_smart_event_sql_query", error=str(e))

    # PostgreSQL/KingbaseES 只读 SQL 查询工具（bigdata_system + sound_data 双库）
    try:
        from app.tools.query.execute_postgres_sql_query.tool import ExecutePostgresSQLQueryTool
        registry.register(ExecutePostgresSQLQueryTool(), priority=47)
        logger.info("tool_loaded", tool="execute_postgres_sql_query")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="execute_postgres_sql_query", error=str(e))

    # 监测数据 SQL Server 工具（XcAiDb）：仅在部署配置了 XCAI 连接时注册。
    # 背景：3cab8916（回合江西 SQL 工具双库适配）删除本注册块后，许昌问数模式
    # 丢失监测数据唯一通道（国控站 5 分钟/小时 = dat_zhongda_station_minute/hour），
    # 2026-11-26 恢复；未配 SQL Server 的部署保持不注册。
    try:
        from app.integrations.xcai_station_sql import xcai_connection_string

        xcai_connection_string()
        from app.tools.query.execute_sql_query.tool import ExecuteSQLQueryTool

        registry.register(ExecuteSQLQueryTool(project_id=context.manifest.project), priority=47)
        logger.info("tool_loaded", tool="execute_sql_query")
    except (ImportError, RuntimeError, OSError) as e:
        logger.warning("tool_import_failed", tool="execute_sql_query", error=str(e))

    # 运维源库 SQL 工具：江苏始终加载项目 provider，执行时强制校验 OPS 配置；
    # 其他项目仅在配置 OPS_SQLSERVER_* 后注册。禁止回退到共享默认表白名单。
    try:
        from config.settings import Settings

        if getattr(context.manifest, "project", "") == "jiangsu-ops":
            from app.tools.query.jiangsu_ops_source_contract import (
                JiangsuSourceSQLQueryTool,
                build_jiangsu_ops_contract,
            )

            registry.register(
                JiangsuSourceSQLQueryTool(contract=build_jiangsu_ops_contract()),
                priority=47,
            )
            logger.info("tool_loaded", tool="execute_ops_sql_query")
        elif Settings().ops_sqlserver_configured:
            # 广东：源库直查契约由 data-ops access_policy 派生（直查改造 6.2）——
            # 白名单覆盖策略内全部 source_only/hybrid 表 + 源库原生长尾表，
            # describe_table 注入业务键/时间字段/查询红线。契约加载失败回退默认
            # 契约（历史白名单）并高声告警：注册失败会让 ops 模式完全失去源库
            # 通道，fail-open 到历史行为比直接不可用可取，但必须留痕排查。
            ops_contract = None
            if getattr(context.manifest, "project", "") == "guangdong":
                try:
                    from app.tools.query.guangdong_ops_source_contract import (
                        GuangdongOpsSQLQueryTool,
                        build_guangdong_ops_contract,
                    )
                    ops_contract = build_guangdong_ops_contract()
                    logger.info(
                        "ops_sql_contract_loaded",
                        source="guangdong_access_policy",
                        tables=len(ops_contract.allowed_tables),
                        notes=len(ops_contract.table_notes),
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("ops_sql_contract_load_failed", error=str(exc))
            if ops_contract is not None:
                # 广东：子类在通用执行外补充 ops_source_query_* 结构化事件（6.8）
                registry.register(
                    GuangdongOpsSQLQueryTool(contract=ops_contract), priority=47)
            else:
                from app.tools.query.execute_sql_query.tool import ExecuteOpsSQLQueryTool

                registry.register(ExecuteOpsSQLQueryTool(), priority=47)
            logger.info("tool_loaded", tool="execute_ops_sql_query")
    except (ImportError, RuntimeError, OSError) as e:
        logger.warning("tool_import_failed", tool="execute_ops_sql_query", error=str(e))

    # 企业运输管控平台 Big_Data SQL Server 查询工具（道闸违规/在线/通行记录）
    try:
        from app.tools.query.execute_bigdata_sql_query.tool import ExecuteBigDataSQLQueryTool
        registry.register(ExecuteBigDataSQLQueryTool(), priority=47)
        logger.info("tool_loaded", tool="execute_bigdata_sql_query")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="execute_bigdata_sql_query", error=str(e))

    try:
        from app.tools.query.zhiliao_tender_detail.tool import ZhiliaoTenderDetailTool
        registry.register(ZhiliaoTenderDetailTool(), priority=46)
        logger.info("tool_loaded", tool="zhiliao_tender_detail")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="zhiliao_tender_detail", error=str(e))

    try:
        from app.tools.analysis.ops_work_order_audit.tool import (
            OpsAuditFetchDatasetTool,
            OpsAuditInspectTool,
            OpsAuditRunRulesTool,
        )
        registry.register(OpsAuditFetchDatasetTool(), priority=48)
        logger.info("tool_loaded", tool="ops_audit_fetch_dataset")
        registry.register(OpsAuditRunRulesTool(), priority=49)
        logger.info("tool_loaded", tool="ops_audit_run_rules")
        registry.register(OpsAuditInspectTool(), priority=50)
        logger.info("tool_loaded", tool="ops_audit_inspect")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="ops_audit_tools", error=str(e))

    if any(is_project_tool_enabled(context, "legacy", tool_name) for tool_name in {
        "jiangsu_fetch_station_data",
        "jiangsu_fetch_city_data",
        "jiangsu_fetch_district_data",
        "jiangsu_query_statistics",
    }):
        try:
            from app.tools.jiangsu.station_data import JiangsuStationDataTool
            from app.tools.jiangsu.query_tools import (
                JiangsuCityDataTool,
                JiangsuDistrictDataTool,
                JiangsuStatisticsTool,
            )
            for tool in (JiangsuStationDataTool(), JiangsuCityDataTool(), JiangsuDistrictDataTool(), JiangsuStatisticsTool()):
                registry.register(tool, priority=50)
                logger.info("tool_loaded", tool=tool.name)
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_data_tools", error=str(e))

    if is_project_tool_enabled(context, "legacy", "jiangsu_resolve_geography"):
        try:
            from app.tools.jiangsu.query_tools import JiangsuGeographyResolverTool
            registry.register(JiangsuGeographyResolverTool(), priority=50)
            logger.info("tool_loaded", tool="jiangsu_resolve_geography")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_resolve_geography", error=str(e))

    if is_project_tool_enabled(context, "legacy", "jiangsu_fetch_alarm_records"):
        try:
            from app.tools.jiangsu.alarm_records import JiangsuAlarmRecordsTool
            registry.register(JiangsuAlarmRecordsTool(), priority=51)
            logger.info("tool_loaded", tool="jiangsu_fetch_alarm_records")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_fetch_alarm_records", error=str(e))

    if is_project_tool_enabled(context, "legacy", "jiangsu_smart_event_workspace"):
        try:
            from app.tools.jiangsu.smart_event_workspace import JiangsuSmartEventWorkspaceTool

            registry.register(JiangsuSmartEventWorkspaceTool(), priority=51)
            logger.info("tool_loaded", tool="jiangsu_smart_event_workspace")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_smart_event_workspace", error=str(e))

    if is_project_tool_enabled(context, "legacy", "jiangsu_fetch_event_judgment"):
        try:
            from app.tools.jiangsu.event_judgment import JiangsuEventJudgmentTool

            registry.register(JiangsuEventJudgmentTool(), priority=51)
            logger.info("tool_loaded", tool="jiangsu_fetch_event_judgment")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_fetch_event_judgment", error=str(e))

    if any(is_project_tool_enabled(context, "legacy", tool_name) for tool_name in {
        "jiangsu_fetch_attendance_records", "jiangsu_fetch_station_directory",
        "jiangsu_query_operations_graph", "jiangsu_analyze_work_order_tracks",
        "jiangsu_fetch_door_access_records", "jiangsu_fetch_device_ledger",
    }):
        try:
            from app.tools.jiangsu.operations_analysis import (
                JiangsuAttendanceRecordsTool,
                JiangsuDeviceLedgerTool,
                JiangsuDoorAccessRecordsTool,
                JiangsuWorkOrderTrackAnalysisTool,
                JiangsuOperationsKnowledgeGraphTool,
                JiangsuStationDirectoryTool,
            )
            for tool in (
                JiangsuAttendanceRecordsTool(),
                JiangsuWorkOrderTrackAnalysisTool(),
                JiangsuStationDirectoryTool(),
                JiangsuOperationsKnowledgeGraphTool(),
                JiangsuDoorAccessRecordsTool(),
                JiangsuDeviceLedgerTool(),
            ):
                if is_project_tool_enabled(context, "legacy", tool.name):
                    registry.register(tool, priority=52)
                    logger.info("tool_loaded", tool=tool.name)
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_operations_analysis_tools", error=str(e))

    if any(is_project_tool_enabled(context, "legacy", tool_name) for tool_name in {
        "jiangsu_get_device_control_state",
        "jiangsu_prepare_device_control",
        "jiangsu_execute_device_control",
        "jiangsu_prepare_fault_work_order",
    }):
        try:
            from app.tools.jiangsu.device_control import (
                JiangsuDeviceControlExecuteTool,
                JiangsuDeviceControlPrepareTool,
                JiangsuDeviceControlStateTool,
            )
            from app.tools.jiangsu.work_order_dispatch import JiangsuFaultWorkOrderDraftTool
            for tool in (
                JiangsuDeviceControlStateTool(),
                JiangsuDeviceControlPrepareTool(),
                JiangsuDeviceControlExecuteTool(),
                JiangsuFaultWorkOrderDraftTool(),
            ):
                if is_project_tool_enabled(context, "legacy", tool.name):
                    registry.register(tool, priority=53)
                    logger.info("tool_loaded", tool=tool.name)
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_device_control_tools", error=str(e))

    if any(is_project_tool_enabled(context, "legacy", tool_name) for tool_name in {
        "jiangsu_fetch_station_alarm_logs",
        "jiangsu_fetch_fault_work_orders",
        "jiangsu_fetch_fault_work_order_detail",
        "jiangsu_fetch_auto_inspection",
        "jiangsu_fetch_network_inspection_summary",
        "jiangsu_fetch_station_environment_history",
        "jiangsu_fetch_qc_task_history",
        "jiangsu_fetch_qc_task_status",
        "jiangsu_fetch_qc_run_logs",
        "jiangsu_fetch_qc_monitoring_curve",
        "jiangsu_fetch_review_evidence",
    }):
        try:
            from app.tools.jiangsu.fault_diagnosis import (
                JiangsuAutoInspectionTool,
                JiangsuFaultWorkOrderDetailTool,
                JiangsuFaultWorkOrdersTool,
                JiangsuNetworkInspectionSummaryTool,
                JiangsuReviewEvidenceTool,
                JiangsuStationEnvironmentHistoryTool,
                JiangsuQcMonitoringCurveTool,
                JiangsuQcRunLogTool,
                JiangsuQcTaskHistoryTool,
                JiangsuQcTaskStatusTool,
                JiangsuStationAlarmLogsTool,
            )
            for tool in (
                JiangsuStationAlarmLogsTool(), JiangsuFaultWorkOrdersTool(), JiangsuFaultWorkOrderDetailTool(),
                JiangsuAutoInspectionTool(),
                JiangsuNetworkInspectionSummaryTool(), JiangsuStationEnvironmentHistoryTool(),
                JiangsuQcTaskHistoryTool(), JiangsuQcTaskStatusTool(), JiangsuQcRunLogTool(), JiangsuQcMonitoringCurveTool(),
                JiangsuReviewEvidenceTool(),
            ):
                if is_project_tool_enabled(context, "legacy", tool.name):
                    registry.register(tool, priority=54)
                    logger.info("tool_loaded", tool=tool.name)
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_fault_diagnosis_tools", error=str(e))

    if any(is_project_tool_enabled(context, "legacy", tool_name) for tool_name in {
        "jiangsu_ops_audit_fetch_dataset",
        "jiangsu_ops_audit_run_rules",
    }):
        try:
            from app.tools.jiangsu.ops_audit_review import (
                JiangsuOpsAuditFetchTool,
                JiangsuOpsAuditRunRulesTool,
            )
            for tool in (JiangsuOpsAuditFetchTool(), JiangsuOpsAuditRunRulesTool()):
                if is_project_tool_enabled(context, "legacy", tool.name):
                    registry.register(tool, priority=55)
                    logger.info("tool_loaded", tool=tool.name)
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_ops_audit_tools", error=str(e))

    try:
        from app.tools.analysis.ops_audit_retrospective.tool import (
            OpsAuditReconcileChecklistTool,
            OpsAuditRetrospectiveStatsTool,
        )
        registry.register(OpsAuditReconcileChecklistTool(), priority=51)
        logger.info("tool_loaded", tool="ops_audit_reconcile_checklist")
        registry.register(OpsAuditRetrospectiveStatsTool(), priority=52)
        logger.info("tool_loaded", tool="ops_audit_retrospective_stats")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="ops_audit_retrospective_tools", error=str(e))

    # 广东运维工单数据集 SQL 查询 + 指标语义层（guangdong 分支专属模块，仅 guangdong 项目加载）
    if getattr(context.manifest, "project", "") == "guangdong":
        try:
            from app.tools.query.guangdong_ops_sql_query.tool import ExecuteGuangdongMartSQLTool
            registry.register(ExecuteGuangdongMartSQLTool(), priority=47)
            logger.info("tool_loaded", tool="execute_guangdong_mart_sql")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="execute_guangdong_mart_sql", error=str(e))
        try:
            from app.tools.query.guangdong_cube_metrics.tool import GuangdongQueryMetricsTool
            registry.register(GuangdongQueryMetricsTool(), priority=47)
            logger.info("tool_loaded", tool="guangdong_query_metrics")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="guangdong_query_metrics", error=str(e))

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

    try:
        from app.tools.knowledge.knowledge_graph_query.tool import KnowledgeGraphQueryTool
        registry.register(KnowledgeGraphQueryTool(), priority=51)
        logger.info("tool_loaded", tool="knowledge_graph_query")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="knowledge_graph_query", error=str(e))

    try:
        from app.tools.knowledge.knowledge_graph_build.tool import KnowledgeGraphBuildTool
        registry.register(KnowledgeGraphBuildTool(), priority=52)
        logger.info("tool_loaded", tool="knowledge_graph_build")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="knowledge_graph_build", error=str(e))

    # 城市标准报表工具（直接调用统计查询 API，不本地重算）
    try:
        from app.tools.query.query_city_standard_report.tool import (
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
        from app.tools.query.query_station_standard_report.tool import (
            QueryStationStandardReportTool,
            QueryStationStandardYoyReportTool,
        )
        registry.register(QueryStationStandardReportTool(), priority=47)
        registry.register(QueryStationStandardYoyReportTool(), priority=47)
        logger.info("tool_loaded", tool="query_station_standard_report")
        logger.info("tool_loaded", tool="query_station_standard_yoy_report")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="query_station_standard_report", error=str(e))

    # 5分钟数据查询工具（项目专属，默认不注册）
    if is_project_tool_enabled(context, "legacy", "get_5min_data"):
        try:
            from app.tools.query.get_5min_data.tool import Get5MinDataTool
            registry.register(Get5MinDataTool(), priority=48)
            logger.info("tool_loaded", tool="get_5min_data")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="get_5min_data", error=str(e))

    # ========================================
    # External Data Tools（外部数据工具）
    # ========================================

    try:
        from app.tools.external_data.gfs_downloader.tool import GFSDownloaderTool
        registry.register(GFSDownloaderTool(), priority=80)
        logger.info("tool_loaded", tool="download_gfs_data")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="download_gfs_data", error=str(e))

    try:
        from app.tools.external_data.gfs_processor.tool import GFSProcessorTool
        registry.register(GFSProcessorTool(), priority=85)
        logger.info("tool_loaded", tool="process_gfs_data")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="process_gfs_data", error=str(e))

    # ========================================
    # Analysis Tools（分析工具）
    # ========================================

    try:
        # Import PM2.5/PM10颗粒物PMF工具
        from app.tools.analysis.calculate_pm_pmf.tool import CalculatePMFTool
        registry.register(CalculatePMFTool(), priority=110)
        logger.info("tool_loaded", tool="calculate_pm_pmf", version="v2_context")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="calculate_pm_pmf", error=str(e))

    try:
        # Import VOCs PMF工具（臭氧溯源专用）
        from app.tools.analysis.calculate_vocs_pmf.tool import CalculateVOCSPMFTool
        registry.register(CalculateVOCSPMFTool(), priority=111)
        logger.info("tool_loaded", tool="calculate_vocs_pmf", version="v2_context")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="calculate_vocs_pmf", error=str(e))

    # ========================================
    # OBM/EKMA Tools (基于RACM2完整化学机理)
    # ========================================

    try:
        from app.tools.analysis.meteorological_trajectory_analysis.tool import MeteorologicalTrajectoryAnalysisTool
        registry.register(MeteorologicalTrajectoryAnalysisTool(), priority=130)
        logger.info("tool_loaded", tool="meteorological_trajectory_analysis", version="noaa_api")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="meteorological_trajectory_analysis", error=str(e))

    try:
        from app.tools.analysis.trajectory_source_analysis.tool import TrajectorySourceAnalysisTool
        registry.register(TrajectorySourceAnalysisTool(), priority=135)
        logger.info("tool_loaded", tool="analyze_trajectory_sources", version="v1.0")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="analyze_trajectory_sources", error=str(e))

    # IAQI计算功能已整合到 aggregate_data 工具（使用新标准 HJ 633-2026）
    # 旧的 iaqi_calculator 工具已删除

    try:
        from app.tools.analysis.ml_predictor.tool import MLPredictorTool
        registry.register(MLPredictorTool(), priority=150)
        logger.info("tool_loaded", tool="predict_air_quality")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="predict_air_quality", error=str(e))

    # ========================================
    # PM2.5 Analysis Tools（PM2.5分析工具 - 基于参考项目）
    # ========================================
    # 新增的5个PM2.5分析工具，填补现有分析能力空白

    try:
        from app.tools.analysis.calculate_reconstruction.calculate_reconstruction import CalculateReconstructionTool
        registry.register(CalculateReconstructionTool(), priority=160)
        logger.info("tool_loaded", tool="calculate_reconstruction")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="calculate_reconstruction", error=str(e))

    try:
        from app.tools.analysis.calculate_carbon.calculate_carbon import CalculateCarbonTool
        registry.register(CalculateCarbonTool(), priority=161)
        logger.info("tool_loaded", tool="calculate_carbon")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="calculate_carbon", error=str(e))

    try:
        from app.tools.analysis.calculate_soluble.calculate_soluble import CalculateSolubleTool
        registry.register(CalculateSolubleTool(), priority=162)
        logger.info("tool_loaded", tool="calculate_soluble")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="calculate_soluble", error=str(e))

    try:
        from app.tools.analysis.calculate_crustal.calculate_crustal import CalculateCrustalTool
        registry.register(CalculateCrustalTool(), priority=163)
        logger.info("tool_loaded", tool="calculate_crustal")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="calculate_crustal", error=str(e))

    try:
        from app.tools.analysis.calculate_trace.calculate_trace import CalculateTraceTool
        registry.register(CalculateTraceTool(), priority=164)
        logger.info("tool_loaded", tool="calculate_trace")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="calculate_trace", error=str(e))

    # ========================================
    # Analysis Tools（数据分析工具）
    # ========================================

    try:
        from app.tools.analysis.aggregate_data.tool import AggregateDataTool
        registry.register(AggregateDataTool(), priority=75)
        logger.info("tool_loaded", tool="aggregate_data")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="aggregate_data", error=str(e))

    # ========================================
    # Visualization Tools（可视化工具）
    # ========================================

    if context.manifest.backend.gis_tools_enabled:
        _register_gis_tools(registry)
    else:
        logger.info("gis_tools_registration_skipped", project=context.manifest.project)

    # ===== create_diagram_artifact 已废弃，使用画板模式替代 =====
    # 画板模式通过 call_sub_agent(target_mode="board") 调用
    # 流程图、架构图、步骤图、决策树等由画板Agent生成draw.io图并返回图片文件

    try:
        from app.tools.visualization.create_drawio_board import CreateDrawioBoardTool
        registry.register(CreateDrawioBoardTool(), priority=212)
        logger.info("tool_loaded", tool="create_drawio_board")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="create_drawio_board", error=str(e))

    try:
        from app.tools.visualization.create_drawio_board import RenderDrawioBoardCandidateTool
        registry.register(RenderDrawioBoardCandidateTool(), priority=213)
        logger.info("tool_loaded", tool="render_drawio_board_candidate")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="render_drawio_board_candidate", error=str(e))

    try:
        from app.tools.visualization.create_drawio_board import AcceptDrawioBoardCandidateTool
        registry.register(AcceptDrawioBoardCandidateTool(), priority=214)
        logger.info("tool_loaded", tool="accept_drawio_board_candidate")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="accept_drawio_board_candidate", error=str(e))

    try:
        from app.tools.visualization.create_business_chart import CreateBusinessChartTool
        registry.register(CreateBusinessChartTool(), priority=213)
        logger.info("tool_loaded", tool="create_business_chart")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="create_business_chart", error=str(e))

    try:
        from app.tools.visualization.create_data_chart import CreateDataChartTool
        registry.register(CreateDataChartTool(), priority=214)
        logger.info("tool_loaded", tool="create_data_chart")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="create_data_chart", error=str(e))

    try:
        from app.tools.analysis.station_operation_daily import StationOperationDailyTool
        registry.register(StationOperationDailyTool(), priority=298)
        logger.info("tool_loaded", tool="station_operation_daily")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="station_operation_daily", error=str(e))

    # ========================================
    # Utility Tools（实用工具）
    # ========================================

    try:
        from app.tools.utility.list_session_resources_tool import ListSessionResourcesTool
        registry.register(ListSessionResourcesTool(), priority=299)
        logger.info("tool_loaded", tool="list_session_resources")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="list_session_resources", error=str(e))

    try:
        from app.tools.utility.read_session_resource_tool import ReadSessionResourceTool
        registry.register(ReadSessionResourceTool(), priority=299)
        logger.info("tool_loaded", tool="read_session_resource")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="read_session_resource", error=str(e))

    try:
        from app.tools.utility.bash_tool import BashTool
        registry.register(BashTool(), priority=300)  # 修复: 500->300
        logger.info("tool_loaded", tool="bash")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="bash", error=str(e))

    try:
        from app.tools.utility.execute_python_tool import ExecuteEChartsPythonTool, ExecutePythonTool
        registry.register(ExecutePythonTool(), priority=301)  # 修复: 501->301
        logger.info("tool_loaded", tool="execute_python")
        registry.register(ExecuteEChartsPythonTool(), priority=301)
        logger.info("tool_loaded", tool="execute_echarts_python")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="execute_python", error=str(e))

    # ========================================
    # File & Image Tools（文件和图片工具）
    # ========================================

    try:
        from app.tools.utility.read_file_tool import ReadFileTool
        registry.register(ReadFileTool(), priority=302)  # 修复: 501->302
        logger.info("tool_loaded", tool="read_file")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="read_file", error=str(e))

    try:
        from app.tools.utility.analyze_image_tool import AnalyzeImageTool
        registry.register(AnalyzeImageTool(), priority=303)  # 修复: 502->303
        logger.info("tool_loaded", tool="analyze_image")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="analyze_image", error=str(e))

    try:
        from app.tools.utility.edit_file_tool_v2 import EditFileToolV2 as EditFileTool
        registry.register(EditFileTool(), priority=304)  # 修复: 503->304
        logger.info("tool_loaded", tool="edit_file", version="v2")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="edit_file", version="v2", error=str(e))

    try:
        from app.tools.utility.grep_tool import GrepTool
        registry.register(GrepTool(), priority=305)  # 修复: 504->305
        logger.info("tool_loaded", tool="grep")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="grep", error=str(e))

    try:
        from app.tools.utility.write_file_tool import WriteFileTool
        registry.register(WriteFileTool(), priority=306)  # 修复: 505->306
        logger.info("tool_loaded", tool="write_file")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="write_file", error=str(e))

    try:
        from app.tools.utility.publish_session_file_tool import PublishSessionFileTool
        registry.register(PublishSessionFileTool(), priority=306)
        logger.info("tool_loaded", tool="publish_session_file")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="publish_session_file", error=str(e))

    try:
        from app.tools.utility.glob_tool import GlobTool
        registry.register(GlobTool(), priority=307)  # 修复: 506->307
        logger.info("tool_loaded", tool="search_files")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="search_files", error=str(e))

    try:
        from app.tools.utility.list_directory_tool import ListDirectoryTool
        registry.register(ListDirectoryTool(), priority=308)  # 修复: 507->308
        logger.info("tool_loaded", tool="list_directory")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="list_directory", error=str(e))

    try:
        from app.tools.utility.vectorize_document_tool import VectorizeDocumentTool
        registry.register(VectorizeDocumentTool(), priority=309)  # 修复: 512->309
        logger.info("tool_loaded", tool="vectorize_document")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="vectorize_document", error=str(e))

    try:
        from app.tools.utility.skill_management.list_skills_tool import ListSkillsTool
        registry.register(ListSkillsTool(), priority=310)  # 修复: 508->310
        logger.info("tool_loaded", tool="list_skills")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="list_skills", error=str(e))

    try:
        from app.tools.utility.skill_management.view_skill_tool import ViewSkillTool
        registry.register(ViewSkillTool(), priority=311)
        logger.info("tool_loaded", tool="view_skill")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="view_skill", error=str(e))

    try:
        from app.tools.utility.skill_management.create_skill_draft_tool import CreateSkillDraftTool
        registry.register(CreateSkillDraftTool(), priority=312)
        logger.info("tool_loaded", tool="create_skill_draft")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="create_skill_draft", error=str(e))

    try:
        from app.tools.utility.parse_pdf_tool import create_parse_pdf_tool
        registry.register(create_parse_pdf_tool(), priority=313)  # 修复: 509->313
        logger.info("tool_loaded", tool="parse_pdf")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="parse_pdf", error=str(e))

    # ========================================
    # Office Automation Tools
    # ========================================

    try:
        from app.tools.office.read_pptx_tool import ReadPptxTool
        registry.register(ReadPptxTool(), priority=345)  # 修复: 594->345
        logger.info("tool_loaded", tool="read_pptx")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="read_pptx", error=str(e))

    try:
        from app.tools.office.validate_pptx_tool import ValidatePptxTool
        registry.register(ValidatePptxTool(), priority=350)  # 修复: 592->350
        logger.info("tool_loaded", tool="validate_pptx")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="validate_pptx", error=str(e))

    try:
        from app.tools.office.validate_office_tool import ValidateOfficeTool
        registry.register(ValidateOfficeTool(), priority=351)
        logger.info("tool_loaded", tool="validate_office")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="validate_office", error=str(e))

    try:
        from app.tools.office.read_xlsx_tool import ReadXlsxTool
        registry.register(ReadXlsxTool(), priority=346)
        logger.info("tool_loaded", tool="read_xlsx")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="read_xlsx", error=str(e))

    try:
        from app.tools.office.wecom_cli import WeComCliTool
        registry.register(WeComCliTool(), priority=354)
        logger.info("tool_loaded", tool="wecom_cli")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="wecom_cli", error=str(e))


    # ========================================
    # Scheduled Tasks Tools（定时任务工具）
    # ========================================

    from app.tools.scheduled_tasks.manage_scheduled_tasks import manage_scheduled_tasks_tool
    registry.register(manage_scheduled_tasks_tool, priority=361)

    from app.tools.task_management.submit_task_review import SubmitTaskReviewTool
    registry.register(SubmitTaskReviewTool(), priority=359)

    try:
        from app.tools.scheduled_tasks import create_scheduled_task_tool
        registry.register(create_scheduled_task_tool, priority=360)  # 修复: 700->360
        logger.info("tool_loaded", tool="create_scheduled_task")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="create_scheduled_task", error=str(e))

    try:
        from app.tools.scheduled_tasks import search_scheduled_task_history_tool
        registry.register(
            search_scheduled_task_history_tool,
            priority=365,
            metadata={
                "data_type": "scheduled_task_history",
                "requires_handle": False,
                "supports_batch": False,
                "system_managed": True,
            },
        )
        logger.info("tool_loaded", tool="search_scheduled_task_history")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="search_scheduled_task_history", error=str(e))

    try:
        from app.tools.runtime_monitor.tool import query_runtime_anomalies_tool
        registry.register(
            query_runtime_anomalies_tool,
            priority=366,
            metadata={
                "data_type": "runtime_anomalies",
                "requires_handle": False,
                "supports_batch": False,
                "system_managed": True,
            },
        )
        logger.info("tool_loaded", tool="query_runtime_anomalies")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="query_runtime_anomalies", error=str(e))

    try:
        from app.tools.runtime_monitor.self_heal import (
            retry_scheduled_task_tool,
            trigger_fetcher_tool,
        )
        registry.register(
            retry_scheduled_task_tool,
            priority=367,
            metadata={
                "data_type": "self_heal",
                "requires_handle": False,
                "supports_batch": False,
                "system_managed": True,
            },
        )
        registry.register(
            trigger_fetcher_tool,
            priority=367,
            metadata={
                "data_type": "self_heal",
                "requires_handle": False,
                "supports_batch": False,
                "system_managed": True,
            },
        )
        logger.info("tool_loaded", tool="retry_scheduled_task")
        logger.info("tool_loaded", tool="trigger_fetcher")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="runtime_monitor_self_heal", error=str(e))

    try:
        from app.tools.runtime_monitor.report import submit_monitor_report_tool
        registry.register(
            submit_monitor_report_tool,
            priority=368,
            metadata={
                "data_type": "monitor_report",
                "requires_handle": False,
                "supports_batch": False,
                "system_managed": True,
            },
        )
        logger.info("tool_loaded", tool="submit_monitor_report")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="submit_monitor_report", error=str(e))

    try:
        from app.tools.runtime_monitor.service_ops import (
            restart_service_tool,
            verify_service_health_tool,
        )
        registry.register(
            restart_service_tool,
            priority=368,
            metadata={
                "data_type": "service_ops",
                "requires_handle": False,
                "supports_batch": False,
                "system_managed": True,
            },
        )
        registry.register(
            verify_service_health_tool,
            priority=368,
            metadata={
                "data_type": "service_ops",
                "requires_handle": False,
                "supports_batch": False,
                "system_managed": True,
            },
        )
        logger.info("tool_loaded", tool="restart_service")
        logger.info("tool_loaded", tool="verify_service_health")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="runtime_monitor_service_ops", error=str(e))

    try:
        from app.tools.scheduled_tasks import query_scheduled_task_results_tool
        registry.register(
            query_scheduled_task_results_tool,
            priority=366,
            metadata={
                "data_type": "scheduled_task_results",
                "requires_handle": False,
                "supports_batch": False,
                "system_managed": True,
            },
        )
        logger.info("tool_loaded", tool="query_scheduled_task_results")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="query_scheduled_task_results", error=str(e))

    try:
        from app.tools.social.ask_user_question_tool import AskUserQuestionTool
        registry.register(AskUserQuestionTool(), priority=367)
        logger.info("tool_loaded", tool="ask_user_question")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="ask_user_question", error=str(e))

    # ========================================
    # Social Mode Tools（社交模式工具 - 呼吸式Agent）
    # ========================================

    try:
        from app.tools.social.schedule_task.tool import ScheduleTaskTool
        registry.register(ScheduleTaskTool(), priority=361)  # 修复: 701->361
        logger.info("tool_loaded", tool="schedule_task")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="schedule_task", error=str(e))

    try:
        from app.tools.exam.exam_practice import ExamPracticeTool
        registry.register(ExamPracticeTool(), priority=361)
        logger.info("tool_loaded", tool="exam_practice")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="exam_practice", error=str(e))

    try:
        from app.tools.exam.exam_bank import GenerateExamBankTool
        registry.register(GenerateExamBankTool(), priority=362)
        logger.info("tool_loaded", tool="generate_exam_bank")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="generate_exam_bank", error=str(e))

    try:
        from app.tools.social.send_notification.tool import SendNotificationTool
        registry.register(SendNotificationTool(), priority=362)  # 修复: 702->362
        logger.info("tool_loaded", tool="send_notification")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="send_notification", error=str(e))

    try:
        from app.tools.social.broadcast.tool import BroadcastSocialUsersTool
        registry.register(BroadcastSocialUsersTool(), priority=363)
        logger.info("tool_loaded", tool="broadcast_social_users")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="broadcast_social_users", error=str(e))

    try:
        from app.tools.social.search_history.tool import SearchHistoryTool
        registry.register(SearchHistoryTool(), priority=364)  # 修复: 704->364
        logger.info("tool_loaded", tool="search_history")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="search_history", error=str(e))

    try:
        from app.tools.social.session_search.tool import SessionSearchTool
        registry.register(SessionSearchTool(), priority=365)
        logger.info("tool_loaded", tool="session_search")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="session_search", error=str(e))

    try:
        from app.tools.social.remember_fact.tool import RememberFactTool
        registry.register(RememberFactTool(), priority=371)  # 修复: 720->371
        logger.info("tool_loaded", tool="remember_fact")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="remember_fact", error=str(e))

    try:
        from app.tools.social.replace_memory.tool import ReplaceMemoryTool
        registry.register(ReplaceMemoryTool(), priority=372)  # 修复: 721->372
        logger.info("tool_loaded", tool="replace_memory")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="replace_memory", error=str(e))

    try:
        from app.tools.social.remove_memory.tool import RemoveMemoryTool
        registry.register(RemoveMemoryTool(), priority=373)  # 修复: 722->373
        logger.info("tool_loaded", tool="remove_memory")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="remove_memory", error=str(e))

    try:
        from app.tools.utility.agent_case_library_tool import AgentCaseLibraryTool
        registry.register(AgentCaseLibraryTool(), priority=374)
        logger.info("tool_loaded", tool="agent_case_library")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="agent_case_library", error=str(e))

    try:
        from app.tools.social.web_search.tool import WebSearchTool
        registry.register(WebSearchTool(), priority=375)  # 修复: 705->375
        logger.info("tool_loaded", tool="web_search")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="web_search", error=str(e))

    try:
        from app.tools.social.web_search.tool import WebFetchTool
        registry.register(WebFetchTool(), priority=376)  # 修复: 706->376
        logger.info("tool_loaded", tool="web_fetch")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="web_fetch", error=str(e))

    # ========================================
    # Social Mode Tools - Background Tasks（后台任务工具）
    # ========================================

    try:
        from app.tools.social.spawn.tool import SpawnTool
        registry.register(SpawnTool(), priority=377)  # 修复: 710->377
        logger.info("tool_loaded", tool="spawn")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="spawn", error=str(e))

    try:
        from app.tools.social.wait_task.tool import WaitTaskTool
        registry.register(WaitTaskTool(), priority=378)
        logger.info("tool_loaded", tool="wait_task")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="wait_task", error=str(e))

    try:
        from app.tools.social.assistant_tasks.tool import ManageAssistantTasksTool
        registry.register(ManageAssistantTasksTool(), priority=378)
        logger.info("tool_loaded", tool="manage_assistant_tasks")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="manage_assistant_tasks", error=str(e))

    try:
        from app.tools.social.assistant_coaching.tool import ManageAssistantCoachingTool
        registry.register(ManageAssistantCoachingTool(), priority=378)
        logger.info("tool_loaded", tool="manage_assistant_coaching")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="manage_assistant_coaching", error=str(e))

    try:
        from app.tools.social.assistant_schedule.tool import ManageAssistantScheduleTool
        registry.register(ManageAssistantScheduleTool(), priority=378)
        logger.info("tool_loaded", tool="manage_assistant_schedule")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="manage_assistant_schedule", error=str(e))

    try:
        from app.tools.social.assistant_memory.tool import ManageAssistantMemoryTool
        from app.tools.social.assistant_runs.tool import ManageAssistantRunsTool

        registry.register(ManageAssistantMemoryTool(), priority=378)
        registry.register(ManageAssistantRunsTool(), priority=378)
    except ImportError as e:
        logger.warning("tool_import_failed", tool="assistant_memory_and_runs", error=str(e))

    try:
        from app.tools.social.cli_session.tool import CliSessionTool
        registry.register(CliSessionTool(), priority=379)
        logger.info("tool_loaded", tool="cli_session")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="cli_session", error=str(e))

    try:
        from app.tools.social.terminal_session.tool import TerminalSessionTool
        registry.register(TerminalSessionTool(), priority=380)
        logger.info("tool_loaded", tool="terminal_session")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="terminal_session", error=str(e))

    # ========================================
    # Task Management Tools（任务管理工具）
    # ========================================

    try:
        from app.tools.task_management.task_tools import (
            task_create_tool,
            task_get_tool,
            task_list_tool,
            task_update_tool,
        )
        registry.register(task_create_tool, priority=381)
        registry.register(task_update_tool, priority=382)
        registry.register(task_list_tool, priority=383)
        registry.register(task_get_tool, priority=384)
        logger.info("tool_loaded", tool="TaskCreate")
        logger.info("tool_loaded", tool="TaskUpdate")
        logger.info("tool_loaded", tool="TaskList")
        logger.info("tool_loaded", tool="TaskGet")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="task_management", error=str(e))

    # ========================================
    # Browser Tools（浏览器工具 - Office Assistant Pattern）
    # ========================================

    try:
        from app.tools.browser.tool import BrowserTool
        registry.register(BrowserTool(), priority=320)  # 修复: 550->320
        logger.info("tool_loaded", tool="browser")
    except (ImportError, ValueError) as e:
        # 捕获导入错误和 schema 验证错误
        logger.warning(
            "tool_registration_failed",
            tool="browser",
            error_type=type(e).__name__,
            error=str(e)
        )

    # ========================================
    # Agent Tools（Agent间调用工具）
    # ========================================

    try:
        from app.tools.agent_tools.call_sub_agent import CallSubAgentTool
        from app.tools.agent_tools.run_agent_workflow import RunAgentWorkflowTool
        # 注意：CallSubAgentTool需要延迟初始化（在ReActLoop中注入依赖）
        # 这里创建一个占位符工具，真实的工具实例在executor中创建
        call_sub_agent_tool = CallSubAgentTool()
        registry.register(call_sub_agent_tool, priority=385)  # 修复: 900->385
        logger.info("tool_loaded", tool="call_sub_agent")
        registry.register(RunAgentWorkflowTool(), priority=387)
        logger.info("tool_loaded", tool="run_agent_workflow")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="call_sub_agent", error=str(e))

    # ========================================
    # Code Tools（编程模式工具）
    # ========================================

    try:
        from app.tools.code.validate_tool import ValidateToolTool
        registry.register(ValidateToolTool(), priority=386)  # 修复: 850->386
        logger.info("tool_loaded", tool="validate_tool")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="validate_tool", error=str(e))

    # ========================================
    # Workflow Tools（工作流工具 - 统一架构）
    # ========================================

    try:
        from app.tools.workflow.deep_trace_workflow import DeepTraceWorkflow
        registry.register(DeepTraceWorkflow(), priority=47)
        logger.info("tool_loaded", tool="deep_trace_workflow")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="deep_trace_workflow", error=str(e))

    # ========================================
    # Report Tools（报告工具）
    # ========================================

    try:
        from app.tools.report.read_docx.tool import ReadDocxTool
        registry.register(ReadDocxTool(), priority=387)  # 修复: 459->387
        logger.info("tool_loaded", tool="read_docx")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="read_docx", error=str(e))

    try:
        from app.tools.report.report_package.tool import (
            CreateReportPackageTool,
            PublishReportTool,
            RenderReportPackageTool,
            ValidateReportPackageTool,
        )
        registry.register(CreateReportPackageTool(), priority=388)
        registry.register(RenderReportPackageTool(), priority=389)
        registry.register(ValidateReportPackageTool(), priority=390)
        registry.register(PublishReportTool(), priority=391)
        logger.info("tool_loaded", tool="report_package_tools")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="report_package_tools", error=str(e))

    try:
        from app.tools.html_artifact import CreateHtmlArtifactTool
        registry.register(CreateHtmlArtifactTool(), priority=389)
        logger.info("tool_loaded", tool="create_html_artifact")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="create_html_artifact", error=str(e))

    try:
        from app.tools.workflow.knowledge_qa_workflow import KnowledgeQAWorkflow
        registry.register(KnowledgeQAWorkflow(), priority=48)
        logger.info("tool_loaded", tool="knowledge_qa_workflow")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="knowledge_qa_workflow", error=str(e))

    try:
        from app.tools.workflow.knowledge_document_reader import KnowledgeDocumentReader
        registry.register(KnowledgeDocumentReader(), priority=49)
        logger.info("tool_loaded", tool="knowledge_document_reader")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="knowledge_document_reader", error=str(e))

    try:
        from app.tools.workflow.jiangsu_network_inspection_workflow import JiangsuNetworkInspectionWorkflow
        registry.register(JiangsuNetworkInspectionWorkflow(), priority=50)
        logger.info("tool_loaded", tool="jiangsu_network_inspection_workflow")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="jiangsu_network_inspection_workflow", error=str(e))

    logger.info(
        "global_tool_registry_created",
        total_tools=len(registry.list_tools()),
        tools=registry.list_tools()
    )

    return registry


# 创建全局注册表实例
global_tool_registry = create_global_tool_registry()


__all__ = [
    "GIS_TOOL_NAMES",
    "global_tool_registry",
    "create_global_tool_registry"
]

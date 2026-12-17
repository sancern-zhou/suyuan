"""
LLM Tools

给LLM提供可调用的函数（Function Calling）

工具分类：
1. Query Tools - 查询工具（从数据库读取数据）
   - get_weather_data - 气象数据查询
   - get_weather_forecast - 天气预报查询
   - get_current_weather - 实时天气查询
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
   - todo_read / todo_write - 读取与整体替换当前会话待办快照

**工具选择决策：**
- 问数模式主要绘图、前端交互式图表 → execute_echarts_python
- 专家/报告模式主要绘图 → execute_python（共享报告主题）
- 已支持的专用业务图型 → 所有模式必须使用 create_business_chart，优先于模式默认工具
"""
from contextlib import contextmanager

import importlib

import structlog

from app.project_config.extensions import load_extension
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


@contextmanager
def _loading_tool(name: str, **details):
    """可选依赖缺失时跳过当前工具。其他注册错误照常抛出。"""
    try:
        yield
        logger.info("tool_loaded", tool=name, **details)
    except ImportError as exc:
        logger.warning("tool_import_failed", tool=name, error=str(exc))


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


def _register_project_specific_tools(context: ProjectContext, registry: ToolRegistry) -> None:
    """Load the active project's own tool registration module, if any.

    共享层只提供入口；项目专属工具实现与注册放在 ``app.tools.<project>`` 项目路径下，
    其他项目分支不会导入，避免项目代码进入共享层。
    """
    project = (getattr(context.manifest, "project", "") or "").replace("-", "_")
    if not project:
        return
    module_path = f"app.tools.{project}.registration"
    try:
        module = importlib.import_module(module_path)
    except ModuleNotFoundError as exc:
        if exc.name == module_path:
            return
        logger.warning("project_tool_module_failed", project=project, error=str(exc))
        return
    except Exception as exc:  # noqa: BLE001
        logger.warning("project_tool_module_failed", project=project, error=str(exc))
        return
    register = getattr(module, "register_project_tools", None)
    if register is None:
        return
    try:
        register(registry, context)
    except Exception as exc:  # noqa: BLE001
        logger.warning("project_tools_registration_failed", project=project, error=str(exc))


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
    extension = load_extension(context.manifest.project, "tools")

    def register_project_tools(group: str) -> bool:
        # 按原注册顺序插入项目工具，保证同优先级工具的顺序稳定。
        if extension is None or group not in extension.REGISTRARS:
            return False
        extension.REGISTRARS[group](registry, context)
        return True

    # 查询工具

    try:
        from app.tools.query.get_weather_data.tool import GetWeatherDataTool
        registry.register(GetWeatherDataTool(), priority=20)
        logger.info("tool_loaded", tool="get_weather_data")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="get_weather_data", error=str(e))

    if not is_project_tool_disabled(context, "get_weather_forecast"):
        with _loading_tool("get_weather_forecast"):
            from app.tools.query.get_weather_forecast.tool import GetWeatherForecastTool
            registry.register(GetWeatherForecastTool(), priority=30)

    with _loading_tool("get_current_weather"):
        from app.tools.query.get_current_weather.tool import GetCurrentWeatherTool
        registry.register(GetCurrentWeatherTool(), priority=15)

    with _loading_tool("get_platform_weather_image"):
        from app.tools.query.get_platform_weather_image.tool import GetPlatformWeatherImageTool
        registry.register(GetPlatformWeatherImageTool(), priority=17)

    if not register_project_tools("components"):
        # 旧部署的后台取证和管理接口仍使用这组实现。
        with _loading_tool("get_vocs_data"):
            from app.tools.query.get_vocs_data import GetVOCsDataTool
            registry.register(GetVOCsDataTool(), priority=61)

        with _loading_tool("get_pm25_ionic"):
            from app.tools.query.get_pm25_ionic.tool import GetPM25IonicTool
            registry.register(GetPM25IonicTool(), priority=63)

        with _loading_tool("get_pm25_carbon"):
            from app.tools.query.get_pm25_carbon.tool import GetPM25CarbonTool
            registry.register(GetPM25CarbonTool(), priority=64)

        with _loading_tool("get_pm25_crustal"):
            from app.tools.query.get_pm25_crustal.tool import GetPM25CrustalTool
            registry.register(GetPM25CrustalTool(), priority=65)

    with _loading_tool("get_universal_meteorology"):
        from app.tools.query.get_universal_meteorology.tool import UniversalMeteorologyTool
        registry.register(UniversalMeteorologyTool(), priority=25)

    if not is_project_tool_disabled(context, "get_observed_meteorology"):
        with _loading_tool("get_observed_meteorology"):
            from app.tools.query.get_observed_meteorology.tool import GetObservedMeteorologyTool
            registry.register(GetObservedMeteorologyTool(), priority=26)

    if is_project_tool_enabled(context, "legacy", "analyze_city_pollutant_rankings"):
        with _loading_tool("analyze_city_pollutant_rankings"):
            from app.tools.query.city_pollutant_rankings.tool import CityPollutantRankingsTool
            registry.register(CityPollutantRankingsTool(), priority=45)

    register_project_tools("monitoring")

    # 全国省份/城市空气质量查询工具（GDQFWS参考项目）
    try:
        from app.tools.query.query_national_air_quality.tool_wrapper import QueryNationalProvinceAirQualityTool
        registry.register(QueryNationalProvinceAirQualityTool(), priority=46)
        logger.info("tool_loaded", tool="query_national_province_air_quality")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="query_national_province_air_quality", error=str(e))

    register_project_tools("regional_queries")

    # 许昌项目专属：大气环境监测数据接口中台查询工具
    if is_project_tool_enabled(
        context,
        "xuchang-air-quality",
        "query_airdata_platform",
    ):
        try:
            from app.tools.xuchang.airdata_platform.tool import QueryAirDataPlatformTool

            registry.register(QueryAirDataPlatformTool(), priority=48)
            logger.info("tool_loaded", tool="query_airdata_platform")
        except (ImportError, KeyError) as e:
            logger.warning(
                "tool_import_failed",
                tool="query_airdata_platform",
                error=str(e),
            )

    if is_project_tool_enabled(
        context,
        "xuchang-air-quality",
        "airdata_calc_report_summary",
    ):
        try:
            from app.tools.xuchang.airdata_platform.tool import AirDataCalcReportSummaryTool

            registry.register(AirDataCalcReportSummaryTool(), priority=48)
            logger.info("tool_loaded", tool="airdata_calc_report_summary")
        except (ImportError, KeyError) as e:
            logger.warning(
                "tool_import_failed",
                tool="airdata_calc_report_summary",
                error=str(e),
            )

    if is_project_tool_enabled(
        context,
        "xuchang-air-quality",
        "xuchang_station_catalog",
    ):
        try:
            from app.services.station_directory import get_station_directory_registry
            from app.tools.xuchang.station_catalog.provider import (
                XuchangStationCatalogProvider,
            )
            from app.tools.xuchang.station_catalog.tool import XuchangStationCatalogTool

            station_provider = XuchangStationCatalogProvider()
            get_station_directory_registry().register(
                station_provider, projects=[context.manifest.project]
            )
            registry.register(
                XuchangStationCatalogTool(provider=station_provider), priority=48
            )
            logger.info("tool_loaded", tool="xuchang_station_catalog")
        except (ImportError, KeyError) as e:
            logger.warning(
                "tool_import_failed",
                tool="xuchang_station_catalog",
                error=str(e),
            )

    if is_project_tool_enabled(
        context,
        "xuchang-air-quality",
        "xuchang_cube_metrics",
    ):
        try:
            from app.tools.query.xuchang_cube_metrics.tool import XuchangCubeMetricsTool

            registry.register(XuchangCubeMetricsTool(), priority=48)
            logger.info("tool_loaded", tool="xuchang_cube_metrics")
        except (ImportError, KeyError) as e:
            logger.warning(
                "tool_import_failed",
                tool="xuchang_cube_metrics",
                error=str(e),
            )

    if is_project_tool_enabled(
        context,
        "xuchang-air-quality",
        "query_xuchang_traffic_status",
    ):
        try:
            from app.tools.xuchang.traffic_status.tool import XuchangTrafficStatusTool

            registry.register(XuchangTrafficStatusTool(), priority=48)
            logger.info("tool_loaded", tool="query_xuchang_traffic_status")
        except (ImportError, KeyError) as e:
            logger.warning(
                "tool_import_failed",
                tool="query_xuchang_traffic_status",
                error=str(e),
            )

    # XcAiDb SQL Server 城市历史数据查询工具
    try:
        from app.tools.query.query_xcai_city_history.tool import QueryXcAiCityHistoryTool
        registry.register(QueryXcAiCityHistoryTool(), priority=44)
        logger.info("tool_loaded", tool="query_xcai_city_history")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="query_xcai_city_history", error=str(e))

    register_project_tools("queries")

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
    if registry.get_tool("execute_sql_query") is None:
        try:
            from app.integrations.xcai_station_sql import xcai_connection_string

            xcai_connection_string()
            from app.tools.query.execute_sql_query.tool import ExecuteSQLQueryTool

            registry.register(ExecuteSQLQueryTool(project_id=context.manifest.project), priority=47)
            logger.info("tool_loaded", tool="execute_sql_query")
        except (ImportError, RuntimeError, OSError) as e:
            logger.warning("tool_import_failed", tool="execute_sql_query", error=str(e))

    # 专属运维库契约由项目提供。共享工具只在部署配置了运维连接时加载。
    try:
        from config.settings import Settings

        build_ops = getattr(extension, "build_ops_tool", None)
        if build_ops:
            ops_tool = build_ops()
        elif Settings().ops_sqlserver_configured:
            from app.tools.query.execute_sql_query.tool import ExecuteOpsSQLQueryTool

            ops_tool = ExecuteOpsSQLQueryTool()
        else:
            ops_tool = None
        if ops_tool is not None:
            registry.register(ops_tool, priority=47)
            logger.info("tool_loaded", tool="execute_ops_sql_query")
    except (ImportError, RuntimeError, OSError) as e:
        logger.warning("tool_import_failed", tool="execute_ops_sql_query", error=str(e))

    # MySQL 采集库长历史数据查询工具（许昌本地站点/城市小时、逐日、PM2.5 年均值）：
    # 模块本体与数据源均属许昌（backend/app/tools/xuchang/），按项目声明启用。
    # 共享 main 不注册（其他部署无许昌采集库，注册也查不到数据）。
    if is_project_tool_enabled(context, "xuchang-air-quality", "execute_crawler_sql_query"):
        try:
            from app.tools.xuchang.execute_crawler_sql_query.tool import ExecuteCrawlerSQLQueryTool
            registry.register(ExecuteCrawlerSQLQueryTool(), priority=47)
            logger.info("tool_loaded", tool="execute_crawler_sql_query")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="execute_crawler_sql_query", error=str(e))

    # 企业运输管控平台 Big_Data SQL Server 查询工具已删除（合并进 execute_postgres_sql_query 双库）。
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

    register_project_tools("audit")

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

    register_project_tools("catalogs")

    with _loading_tool("knowledge_graph_query"):
        from app.tools.knowledge.knowledge_graph_query.tool import KnowledgeGraphQueryTool
        registry.register(KnowledgeGraphQueryTool(), priority=51)

    with _loading_tool("knowledge_graph_build"):
        from app.tools.knowledge.knowledge_graph_build.tool import KnowledgeGraphBuildTool
        registry.register(KnowledgeGraphBuildTool(), priority=52)

    register_project_tools("reports")

    # 5分钟数据查询工具（项目专属，默认不注册）
    if is_project_tool_enabled(context, "legacy", "get_5min_data"):
        try:
            from app.tools.query.get_5min_data.tool import Get5MinDataTool
            registry.register(Get5MinDataTool(), priority=48)
            logger.info("tool_loaded", tool="get_5min_data")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="get_5min_data", error=str(e))

    # ========================================
    # Analysis Tools（分析工具）
    # ========================================

    if is_project_tool_enabled(
        context,
        "xuchang-air-quality",
        "analyze_xuchang_upwind_permit_sources",
    ):
        try:
            from app.tools.analysis.xuchang_upwind_permit_sources.tool import (
                AnalyzeXuchangUpwindPermitSourcesTool,
            )

            registry.register(AnalyzeXuchangUpwindPermitSourcesTool(), priority=101)
            logger.info("tool_loaded", tool="analyze_xuchang_upwind_permit_sources")
        except (ImportError, KeyError) as e:
            logger.warning(
                "tool_import_failed",
                tool="analyze_xuchang_upwind_permit_sources",
                error=str(e),
            )

    if is_project_tool_enabled(
        context,
        "xuchang-air-quality",
        "query_xuchang_emission_inventory",
    ):
        try:
            from app.tools.xuchang.emission_inventory.tool import XuchangEmissionInventoryTool

            registry.register(XuchangEmissionInventoryTool(), priority=102)
            logger.info("tool_loaded", tool="query_xuchang_emission_inventory")
        except (ImportError, KeyError) as e:
            logger.warning(
                "tool_import_failed",
                tool="query_xuchang_emission_inventory",
                error=str(e),
            )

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

    with _loading_tool("meteorological_trajectory_analysis", version="noaa_api"):
        from app.tools.analysis.meteorological_trajectory_analysis.tool import MeteorologicalTrajectoryAnalysisTool
        registry.register(MeteorologicalTrajectoryAnalysisTool(), priority=130)

    with _loading_tool("analyze_trajectory_sources", version="v1.0"):
        from app.tools.analysis.trajectory_source_analysis.tool import TrajectorySourceAnalysisTool
        registry.register(TrajectorySourceAnalysisTool(), priority=135)

    # IAQI计算功能已整合到 aggregate_data 工具（使用新标准 HJ 633-2026）
    # 旧的 iaqi_calculator 工具已删除

    with _loading_tool("predict_air_quality"):
        from app.tools.analysis.ml_predictor.tool import MLPredictorTool
        registry.register(MLPredictorTool(), priority=150)

    # ========================================
    # PM2.5 Analysis Tools（PM2.5分析工具 - 基于参考项目）
    # ========================================
    # 新增的5个PM2.5分析工具，填补现有分析能力空白

    with _loading_tool("calculate_reconstruction"):
        from app.tools.analysis.calculate_reconstruction.calculate_reconstruction import CalculateReconstructionTool
        registry.register(CalculateReconstructionTool(), priority=160)

    with _loading_tool("calculate_carbon"):
        from app.tools.analysis.calculate_carbon.calculate_carbon import CalculateCarbonTool
        registry.register(CalculateCarbonTool(), priority=161)

    with _loading_tool("calculate_soluble"):
        from app.tools.analysis.calculate_soluble.calculate_soluble import CalculateSolubleTool
        registry.register(CalculateSolubleTool(), priority=162)

    with _loading_tool("calculate_crustal"):
        from app.tools.analysis.calculate_crustal.calculate_crustal import CalculateCrustalTool
        registry.register(CalculateCrustalTool(), priority=163)

    with _loading_tool("calculate_trace"):
        from app.tools.analysis.calculate_trace.calculate_trace import CalculateTraceTool
        registry.register(CalculateTraceTool(), priority=164)

    # ========================================
    # Analysis Tools（数据分析工具）
    # ========================================

    with _loading_tool("aggregate_data"):
        from app.tools.analysis.aggregate_data.tool import AggregateDataTool
        registry.register(AggregateDataTool(), priority=75)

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

    with _loading_tool("create_drawio_board"):
        from app.tools.visualization.create_drawio_board import CreateDrawioBoardTool
        registry.register(CreateDrawioBoardTool(), priority=212)

    with _loading_tool("render_drawio_board_candidate"):
        from app.tools.visualization.create_drawio_board import RenderDrawioBoardCandidateTool
        registry.register(RenderDrawioBoardCandidateTool(), priority=213)

    with _loading_tool("accept_drawio_board_candidate"):
        from app.tools.visualization.create_drawio_board import AcceptDrawioBoardCandidateTool
        registry.register(AcceptDrawioBoardCandidateTool(), priority=214)

    with _loading_tool("create_business_chart"):
        from app.tools.visualization.create_business_chart import CreateBusinessChartTool
        registry.register(CreateBusinessChartTool(), priority=213)

    with _loading_tool("create_data_chart"):
        from app.tools.visualization.create_data_chart import CreateDataChartTool
        registry.register(CreateDataChartTool(), priority=214)

    register_project_tools("station_reports")

    # ========================================
    # Utility Tools（实用工具）
    # ========================================

    with _loading_tool("list_session_resources"):
        from app.tools.utility.list_session_resources_tool import ListSessionResourcesTool
        registry.register(ListSessionResourcesTool(), priority=299)

    with _loading_tool("read_data"):
        from app.tools.utility.read_data_tool import ReadDataTool
        registry.register(ReadDataTool(), priority=299)

    with _loading_tool("read_session_resource"):
        from app.tools.utility.read_session_resource_tool import ReadSessionResourceTool
        registry.register(ReadSessionResourceTool(), priority=299)

    with _loading_tool("bash"):
        from app.tools.utility.bash_tool import BashTool
        registry.register(BashTool(), priority=300)  # 修复: 500->300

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

    with _loading_tool("read_file"):
        from app.tools.utility.read_file_tool import ReadFileTool
        registry.register(ReadFileTool(), priority=302)  # 修复: 501->302

    with _loading_tool("analyze_image"):
        from app.tools.utility.analyze_image_tool import AnalyzeImageTool
        registry.register(AnalyzeImageTool(), priority=303)  # 修复: 502->303

    try:
        from app.tools.utility.edit_file_tool_v2 import EditFileToolV2 as EditFileTool
        registry.register(EditFileTool(), priority=304)  # 修复: 503->304
        logger.info("tool_loaded", tool="edit_file", version="v2")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="edit_file", version="v2", error=str(e))

    with _loading_tool("grep"):
        from app.tools.utility.grep_tool import GrepTool
        registry.register(GrepTool(), priority=305)  # 修复: 504->305

    with _loading_tool("write_file"):
        from app.tools.utility.write_file_tool import WriteFileTool
        registry.register(WriteFileTool(), priority=306)  # 修复: 505->306

    with _loading_tool("publish_session_file"):
        from app.tools.utility.publish_session_file_tool import PublishSessionFileTool
        registry.register(PublishSessionFileTool(), priority=306)

    with _loading_tool("search_files"):
        from app.tools.utility.glob_tool import GlobTool
        registry.register(GlobTool(), priority=307)  # 修复: 506->307

    with _loading_tool("list_directory"):
        from app.tools.utility.list_directory_tool import ListDirectoryTool
        registry.register(ListDirectoryTool(), priority=308)  # 修复: 507->308

    with _loading_tool("list_skills"):
        from app.tools.utility.skill_management.list_skills_tool import ListSkillsTool
        registry.register(ListSkillsTool(), priority=310)  # 修复: 508->310

    with _loading_tool("view_skill"):
        from app.tools.utility.skill_management.view_skill_tool import ViewSkillTool
        registry.register(ViewSkillTool(), priority=311)

    with _loading_tool("parse_pdf"):
        from app.tools.utility.parse_pdf_tool import create_parse_pdf_tool
        registry.register(create_parse_pdf_tool(), priority=313)  # 修复: 509->313

    # ========================================
    # Office Automation Tools
    # ========================================

    with _loading_tool("read_pptx"):
        from app.tools.office.read_pptx_tool import ReadPptxTool
        registry.register(ReadPptxTool(), priority=345)  # 修复: 594->345

    with _loading_tool("validate_pptx"):
        from app.tools.office.validate_pptx_tool import ValidatePptxTool
        registry.register(ValidatePptxTool(), priority=350)  # 修复: 592->350

    with _loading_tool("validate_office"):
        from app.tools.office.validate_office_tool import ValidateOfficeTool
        registry.register(ValidateOfficeTool(), priority=351)

    with _loading_tool("read_xlsx"):
        from app.tools.office.read_xlsx_tool import ReadXlsxTool
        registry.register(ReadXlsxTool(), priority=346)


    # ========================================
    # Scheduled Tasks Tools（定时任务工具）
    # ========================================

    from app.tools.scheduled_tasks.manage_scheduled_tasks import manage_scheduled_tasks_tool
    registry.register(manage_scheduled_tasks_tool, priority=361)

    from app.tools.task_management.submit_task_review import SubmitTaskReviewTool
    registry.register(SubmitTaskReviewTool(), priority=359)

    with _loading_tool("create_scheduled_task"):
        from app.tools.scheduled_tasks import create_scheduled_task_tool
        registry.register(create_scheduled_task_tool, priority=360)  # 修复: 700->360

    with _loading_tool("search_scheduled_task_history"):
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

    with _loading_tool("query_runtime_anomalies"):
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

    with _loading_tool("submit_monitor_report"):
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

    with _loading_tool("query_scheduled_task_results"):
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

    with _loading_tool("ask_user_question"):
        from app.tools.social.ask_user_question_tool import AskUserQuestionTool
        registry.register(AskUserQuestionTool(), priority=367)

    # 场景工作台的通用视图控制：只服务带 work_item.view 的工作台对话轮次，
    # 普通模式即使可见也不会产生命令（工具内部按可信运行上下文拒绝）。
    with _loading_tool("workbench_view"):
        from app.tools.workbench.view_tool import WorkbenchViewTool
        registry.register(WorkbenchViewTool(), priority=368)

    # ========================================
    # Social Mode Tools（社交模式工具 - 呼吸式Agent）
    # ========================================

    with _loading_tool("schedule_task"):
        from app.tools.social.schedule_task.tool import ScheduleTaskTool
        registry.register(ScheduleTaskTool(), priority=361)  # 修复: 701->361

    with _loading_tool("exam_practice"):
        from app.tools.exam.exam_practice import ExamPracticeTool
        registry.register(ExamPracticeTool(), priority=361)

    with _loading_tool("generate_exam_bank"):
        from app.tools.exam.exam_bank import GenerateExamBankTool
        registry.register(GenerateExamBankTool(), priority=362)

    with _loading_tool("send_notification"):
        from app.tools.social.send_notification.tool import SendNotificationTool
        registry.register(SendNotificationTool(), priority=362)  # 修复: 702->362

    with _loading_tool("broadcast_social_users"):
        from app.tools.social.broadcast.tool import BroadcastSocialUsersTool
        registry.register(BroadcastSocialUsersTool(), priority=363)

    with _loading_tool("session_search"):
        from app.tools.social.session_search.tool import SessionSearchTool
        registry.register(SessionSearchTool(), priority=365)

    with _loading_tool("remember_fact"):
        from app.tools.social.remember_fact.tool import RememberFactTool
        registry.register(RememberFactTool(), priority=371)  # 修复: 720->371

    with _loading_tool("replace_memory"):
        from app.tools.social.replace_memory.tool import ReplaceMemoryTool
        registry.register(ReplaceMemoryTool(), priority=372)  # 修复: 721->372

    with _loading_tool("remove_memory"):
        from app.tools.social.remove_memory.tool import RemoveMemoryTool
        registry.register(RemoveMemoryTool(), priority=373)  # 修复: 722->373

    with _loading_tool("agent_case_library"):
        from app.tools.utility.agent_case_library_tool import AgentCaseLibraryTool
        registry.register(AgentCaseLibraryTool(), priority=374)

    with _loading_tool("web_search"):
        from app.tools.social.web_search.tool import WebSearchTool
        registry.register(WebSearchTool(), priority=375)  # 修复: 705->375

    with _loading_tool("web_fetch"):
        from app.tools.social.web_search.tool import WebFetchTool
        registry.register(WebFetchTool(), priority=376)  # 修复: 706->376

    # ========================================
    # Social Mode Tools - Background Tasks（后台任务工具）
    # ========================================

    with _loading_tool("spawn"):
        from app.tools.social.spawn.tool import SpawnTool
        registry.register(SpawnTool(), priority=377)  # 修复: 710->377

    with _loading_tool("wait_task"):
        from app.tools.social.wait_task.tool import WaitTaskTool
        registry.register(WaitTaskTool(), priority=378)

    try:
        from app.tools.social.assistant_runs.tool import ManageAssistantRunsTool

        registry.register(ManageAssistantRunsTool(), priority=378)
    except ImportError as e:
        logger.warning("tool_import_failed", tool="assistant_memory_and_runs", error=str(e))

    # ========================================
    # Task Management Tools（任务管理工具）
    # ========================================

    try:
        from app.tools.task_management.task_tools import todo_read_tool, todo_write_tool

        registry.register(todo_read_tool, priority=381)
        registry.register(todo_write_tool, priority=382)
        logger.info("tool_loaded", tool="todo_read")
        logger.info("tool_loaded", tool="todo_write")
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

    # ========================================
    # Workflow Tools（工作流工具 - 统一架构）
    # ========================================

    # ========================================
    # Report Tools（报告工具）
    # ========================================

    with _loading_tool("read_docx"):
        from app.tools.report.read_docx.tool import ReadDocxTool
        registry.register(ReadDocxTool(), priority=387)  # 修复: 459->387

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

    with _loading_tool("create_html_artifact"):
        from app.tools.html_artifact import CreateHtmlArtifactTool
        registry.register(CreateHtmlArtifactTool(), priority=389)

    with _loading_tool("knowledge_qa_workflow"):
        from app.tools.workflow.knowledge_qa_workflow import KnowledgeQAWorkflow
        registry.register(KnowledgeQAWorkflow(), priority=48)

    with _loading_tool("knowledge_document_reader"):
        from app.tools.workflow.knowledge_document_reader import KnowledgeDocumentReader
        registry.register(KnowledgeDocumentReader(), priority=49)

    register_project_tools("workflows")

    _register_project_specific_tools(context, registry)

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

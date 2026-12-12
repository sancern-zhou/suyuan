"""
全局调度器和生命周期管理

统一管理Fetchers和LLM Tools的生命周期
注意：工具注册已迁移到 app.tools.__init__.py 的 global_tool_registry
此处仅负责初始化和提供访问接口
"""
import structlog

from app.fetchers.air_quality_data_quality_monitor import (
    AirQualityDataQualityFetcher,  # 空气质量数据质量巡检
)
from app.fetchers.base.scheduler import FetcherScheduler
from app.fetchers.city_pollution_event_monitor import CityPollutionEventFetcher  # 城市污染过程告警
from app.fetchers.consultation import (  # 会商文件批量更新、月度完整会商文件
    ConsultationFileFetcher,
    MonthlyConsultationFileFetcher,
)
from app.fetchers.consultation.annual_ytd import (
    AnnualYtdConsultationFileFetcher,  # 年度累计会商文件
)
from app.fetchers.dust.cams_dust_fetcher import CAMSDustFetcher
from app.fetchers.fault_diagnosis import FaultDiagnosisFetcher
from app.fetchers.quick_trace import JiningQuickTraceFetcher  # 济宁市快速溯源报告每日生成
from app.fetchers.satellite.nasa_firms_fetcher import NASAFirmsFetcher
from app.fetchers.weather.city_air_quality_forecast_fetcher import CityAirQualityForecastFetcher
from app.fetchers.weather.era5_fetcher import ERA5Fetcher
from app.fetchers.weather.jining_era5_fetcher import JiningERA5Fetcher
from app.fetchers.weather.nmc_observed_fetcher import NMCObservedWeatherFetcher
from app.fetchers.weather.nmc_weather_chart_fetcher import NMCWeatherChartFetcher
from app.fetchers.weather.observed_daily_fetcher import ObservedWeatherDailyFetcher
from app.fetchers.weather.observed_fetcher import ObservedWeatherFetcher
from app.project_config.loader import load_project_context
from app.fetchers.task_review_feedback import TaskReviewFeedbackFetcher

# 导入单一工具注册源
from app.tools import global_tool_registry
from config.settings import settings

logger = structlog.get_logger()

# 全局实例
fetcher_scheduler = FetcherScheduler()
# 注意：不再创建独立的 tool_registry，统一使用 global_tool_registry

# 链路未完成的巡检管线（盘点与处置记录见 AGENTS.md「后台 fetcher 管线」）：证据包
# 指向的技能文档不存在、组分站点映射未入库、event_conclusion.json 没有写入方，
# 三个 fetcher 的小时级产物在仓内没有任何消费方。项目未声明 backend.fetchers 时
# 不自动启用它们；显式声明后照常注册，补全链路或整条清除都不被堵死。
INCOMPLETE_PIPELINE_FETCHERS = frozenset({
    "city_pollution_event_monitor",
    "air_quality_data_quality_monitor",
    "fault_diagnosis",
})

def initialize_fetchers() -> bool:
    """
    初始化并启动数据获取后台

    注册所有Fetchers并启动调度器
    """
    try:
        project_context = load_project_context(settings.project_id)
        if not project_context.manifest.backend.fetchers_enabled:
            logger.info(
                "fetchers_disabled_by_project",
                project=settings.project_id,
            )
            return False

        # An omitted list retains the legacy deployment behaviour.  A project
        # can instead declare an explicit (including empty) fetcher allowlist.
        fetchers = _configured_fetchers(project_context)
        for fetcher in fetchers:
            fetcher_scheduler.register(fetcher)

        logger.info(
            "fetchers_registered",
            fetchers=fetcher_scheduler.list_fetchers(),
            project=settings.project_id,
        )

        # 启动调度器
        fetcher_scheduler.start()

        logger.info("fetcher_scheduler_started")
        return True

    except Exception as e:
        logger.error("fetchers_initialization_failed", error=str(e), exc_info=True)
        raise


def _configured_fetchers(project_context):
    """Instantiate only fetchers declared by a project manifest."""
    factories = {
        "task_review_feedback": TaskReviewFeedbackFetcher,
        "era5": ERA5Fetcher,
        "observed_weather": ObservedWeatherFetcher,
        "jining_era5": JiningERA5Fetcher,
        "nmc_observed_weather": NMCObservedWeatherFetcher,
        "nmc_weather_chart": NMCWeatherChartFetcher,
        "observed_weather_daily": ObservedWeatherDailyFetcher,
        "city_air_quality_forecast": CityAirQualityForecastFetcher,
        "nasa_firms": NASAFirmsFetcher,
        "cams_dust": CAMSDustFetcher,
        "air_quality_data_quality_monitor": AirQualityDataQualityFetcher,
        "city_pollution_event_monitor": CityPollutionEventFetcher,
        "jining_quick_trace": JiningQuickTraceFetcher,
        "consultation": ConsultationFileFetcher,
        "monthly_consultation": MonthlyConsultationFileFetcher,
        "annual_ytd_consultation": AnnualYtdConsultationFileFetcher,
        "fault_diagnosis": FaultDiagnosisFetcher,
    }
    configured = project_context.manifest.backend.fetchers
    from app.services.station_operation_monitor.runtime import config_path
    if config_path().is_file():
        from app.fetchers.station_operation_monitor import StationOperationMonitorFetcher
        factories["station_operation_monitor"] = StationOperationMonitorFetcher
    history_config = project_context.manifest.backend.weather_history
    if history_config is not None:
        from app.fetchers.weather.city_history_fetcher import CityHistoryFetcher
        factories["city_weather_history"] = lambda: CityHistoryFetcher(
            history_config, project_context.manifest.project
        )
    if configured is None:
        # 其余 fetcher 保留历史部署行为：未声明即启用（风清气智的济宁试点等依赖它）。
        selected = [name for name in factories if name not in INCOMPLETE_PIPELINE_FETCHERS]
        withheld = sorted(INCOMPLETE_PIPELINE_FETCHERS & factories.keys())
        if withheld:
            logger.warning(
                "fetchers_withheld_incomplete_pipeline",
                fetchers=withheld,
                project=settings.project_id,
                hint="declare them in backend.fetchers to register",
            )
    else:
        selected = configured

    unknown = [name for name in selected if name not in factories]
    if unknown:
        raise ValueError("unknown project fetchers: " + ", ".join(unknown))
    return [factories[name]() for name in selected]


def stop_fetchers():
    """
    停止数据获取后台
    """
    try:
        if fetcher_scheduler.is_running():
            fetcher_scheduler.stop()
            logger.info("fetcher_scheduler_stopped")
    except Exception as e:
        logger.error("fetchers_stop_failed", error=str(e))


def initialize_llm_tools():
    """
    初始化LLM工具

    注意：工具注册已迁移到 app.tools.__init__.py
    此处仅验证注册表状态和准备 Function Schemas
    """
    try:
        # 验证 global_tool_registry 状态
        tools = global_tool_registry.list_tools()
        if not tools:
            logger.warning(
                "global_tool_registry_empty",
                message="global_tool_registry 为空，工具可能未正确注册"
            )
        else:
            logger.info(
                "llm_tools_status",
                tools=tools,
                count=len(tools)
            )

        # 获取所有工具的Function Calling schemas
        schemas = global_tool_registry.get_function_schemas()
        logger.info(
            "function_schemas_prepared",
            count=len(schemas)
        )

        # 验证工具合规性
        for tool_name in tools:
            compliance = global_tool_registry.validate_tool_compliance(tool_name)
            if not compliance["valid"]:
                logger.error(
                    "tool_compliance_failed",
                    tool=tool_name,
                    errors=compliance["errors"]
                )

    except Exception as e:
        logger.error("tools_initialization_failed", error=str(e), exc_info=True)
        raise


def get_tool_registry():
    """
    获取全局工具注册表实例

    Returns:
        global_tool_registry: 单一工具注册源
    """
    return global_tool_registry


def get_fetcher_scheduler() -> FetcherScheduler:
    """
    获取全局Fetcher调度器实例

    Returns:
        FetcherScheduler: 全局调度器
    """
    return fetcher_scheduler

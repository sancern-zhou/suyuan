"""
全局调度器和生命周期管理

统一管理Fetchers和LLM Tools的生命周期
注意：工具注册已迁移到 app.tools.__init__.py 的 global_tool_registry
此处仅负责初始化和提供访问接口
"""
import structlog

# 广东分支适配（2026-12-01 合并 main 许昌清理批次）：本分支为精简部署，
# 已删除 era5/cams_dust/fault_diagnosis/quick_trace/nasa_firms/tenders 等
# 其他项目专属 fetcher 模块，对应导入与注册随之移除；共享层新结构以 main 为准，
# 广东项目特有块（station_operation_monitor 可选导入、会商排除）见下方标注。


from app.fetchers.base.scheduler import FetcherScheduler
from app.fetchers.consultation import (  # 会商文件批量更新、月度完整会商文件
    ConsultationFileFetcher,
    MonthlyConsultationFileFetcher,
)
from app.fetchers.consultation.annual_ytd import (
    AnnualYtdConsultationFileFetcher,  # 年度累计会商文件
)
from app.fetchers.weather.nmc_observed_fetcher import NMCObservedWeatherFetcher
from app.fetchers.weather.observed_daily_fetcher import ObservedWeatherDailyFetcher
from app.project_config.loader import load_project_context
from app.fetchers.task_review_feedback import TaskReviewFeedbackFetcher

# 导入单一工具注册源
from app.tools import global_tool_registry
from config.settings import settings

logger = structlog.get_logger()

# 全局实例
fetcher_scheduler = FetcherScheduler()
# 注意：不再创建独立的 tool_registry，统一使用 global_tool_registry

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
                                "nmc_observed_weather": NMCObservedWeatherFetcher,
                "observed_weather_daily": ObservedWeatherDailyFetcher,
                                                                "consultation": ConsultationFileFetcher,
        "monthly_consultation": MonthlyConsultationFileFetcher,
        "annual_ytd_consultation": AnnualYtdConsultationFileFetcher,
            }
    configured = project_context.manifest.backend.fetchers
    # 站点小时采集已改为计划任务 gd_station_operation_hourly_collect；
    # 本分支删除该 fetcher 模块，main 仍有，故按可选导入处理（广东项目块）。
    from app.services.station_operation_monitor.runtime import config_path
    if config_path().is_file():
        try:
            from app.fetchers.station_operation_monitor import StationOperationMonitorFetcher
        except ImportError:
            StationOperationMonitorFetcher = None
        if StationOperationMonitorFetcher is not None:
            factories["station_operation_monitor"] = StationOperationMonitorFetcher
    history_config = project_context.manifest.backend.weather_history
    if history_config is not None:
        from app.fetchers.weather.city_history_fetcher import CityHistoryFetcher
        factories["city_weather_history"] = lambda: CityHistoryFetcher(
            history_config, project_context.manifest.project
        )
    if configured is None:
        selected = list(factories)
    else:
        selected = configured
    # 广东部署（项目块）：会商模板 xlsx 未随部署提供（M:	mp\A会商文件\模板\ 为空），
    # 三个会商 fetcher 每晚必然失败；业务补放模板后移除本排除
    if str(project_context.manifest.project) == "guangdong":
        selected = [name for name in selected
                    if name not in ("consultation", "monthly_consultation", "annual_ytd_consultation")]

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

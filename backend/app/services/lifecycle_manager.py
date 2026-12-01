"""
全局调度器和生命周期管理

统一管理Fetchers和LLM Tools的生命周期
注意：工具注册已迁移到 app.tools.__init__.py 的 global_tool_registry
此处仅负责初始化和提供访问接口
"""
import os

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
from app.fetchers.jiangsu_data_audit_review_event import (
    JiangsuDataAuditReviewEventFetcher,
)
from app.fetchers.jiangsu_fault_work_order_review_event import (
    JiangsuFaultWorkOrderReviewEventFetcher,
)
from app.fetchers.jiangsu_fault_work_order_review_feedback import (
    JiangsuFaultWorkOrderReviewFeedbackFetcher,
)
from app.fetchers.jiangsu_smart_event_alarm_sync import JiangsuSmartEventAlarmSyncFetcher
from app.fetchers.jiangsu_smart_event_platform_sync import JiangsuSmartEventPlatformSyncFetcher
from app.fetchers.jiangsu_station_fault_event import JiangsuStationFaultEventFetcher
from app.fetchers.quick_trace import JiningQuickTraceFetcher  # 济宁市快速溯源报告每日生成
from app.fetchers.satellite.gems_hcho_data_fetcher import GemsHchoDataFetcher
from app.fetchers.satellite.gems_image_fetcher import GemsImageFetcher
from app.fetchers.satellite.nasa_firms_fetcher import NASAFirmsFetcher
from app.fetchers.task_review_feedback import TaskReviewFeedbackFetcher
from app.fetchers.tenders import MonthlyTenderInformationFetcher
from app.fetchers.weather.city_air_quality_forecast_fetcher import CityAirQualityForecastFetcher
from app.fetchers.weather.era5_fetcher import ERA5Fetcher
from app.fetchers.weather.jiangsu_nmc_observed_fetcher import (
    JiangsuNMCObservedWeatherFetcher,
)
from app.fetchers.weather.jining_era5_fetcher import JiningERA5Fetcher
from app.fetchers.weather.nmc_observed_fetcher import NMCObservedWeatherFetcher
from app.fetchers.weather.nmc_weather_chart_fetcher import NMCWeatherChartFetcher
from app.fetchers.weather.observed_daily_fetcher import ObservedWeatherDailyFetcher
from app.fetchers.weather.observed_fetcher import ObservedWeatherFetcher
from app.fetchers.weather.open_meteo_air_quality_forecast_fetcher import (
    OpenMeteoAirQualityForecastFetcher,
)
from app.fetchers.xuchang_annual_attainment_forecast import XuchangAnnualAttainmentForecastFetcher
from app.fetchers.xuchang_city_exceedance import XuchangCityExceedanceFetcher
from app.fetchers.xuchang_daily_attainment_forecast import XuchangDailyAttainmentForecastFetcher
from app.fetchers.xuchang_henan_county_publish import XuchangHenanCountyPublishFetcher
from app.fetchers.xuchang_henan_month_year_accumulate import XuchangHenanMonthYearAccumulateFetcher
from app.fetchers.xuchang_henan_platform_aq_sync import XuchangHenanPlatformAqSyncFetcher
from app.fetchers.xuchang_henan_ranking_recalc import XuchangHenanRankingRecalcFetcher
from app.fetchers.xuchang_henan_ssfb_publish import (
    XuchangHenanSsfbCityPublishFetcher,
    XuchangHenanSsfbSitePublishFetcher,
)
from app.fetchers.xuchang_nmc_hourly_forecast import XuchangNmcHourlyForecastFetcher
from app.fetchers.xuchang_station_daily_exceedance import XuchangStationDailyExceedanceFetcher
from app.fetchers.xuchang_station_daily_pollution import XuchangStationDailyPollutionFetcher
from app.fetchers.xuchang_station_deviation_alert import XuchangStationDeviationAlertFetcher
from app.fetchers.xuchang_screen_snapshot import XuchangScreenSnapshotFetcher
from app.fetchers.xuchang_transport_analysis import XuchangTransportAnalysisFetcher
from app.fetchers.xuchang_weather_com_daily_forecast import XuchangWeatherComDailyForecastFetcher
from app.fetchers.xuchang_weather_situation import (
    XuchangAirQualityForecastFetcher, XuchangWeatherSituationEvidenceFetcher,
)
try:
    from app.fetchers.xuchang_pollution_cause_trigger import XuchangPollutionCauseTriggerFetcher
    from app.fetchers.xuchang_monthly_review_evidence import XuchangMonthlyReviewEvidenceFetcher
    from app.fetchers.xuchang_enterprise_clue_weekly import XuchangEnterpriseClueWeeklyFetcher
    from app.fetchers.xuchang_town_five_minute import XuchangTownFiveMinuteFetcher
    from app.fetchers.xuchang_town_hour_day import XuchangTownAirDataFetcher
    from app.fetchers.xuchang_oldcloud_extra_stations import (
        XuchangOfficeFiveMinuteFetcher,
        XuchangOfficeHourFetcher,
        XuchangShengkongStationFetcher,
    )
    from app.fetchers.xuchang_town_high_value_alert import XuchangTownHighValueAlertFetcher
except ImportError:  # xuchang 分支专属模块，main 工作树上不存在（可选导入）
    XuchangPollutionCauseTriggerFetcher = None
    XuchangMonthlyReviewEvidenceFetcher = None
    XuchangEnterpriseClueWeeklyFetcher = None
    XuchangTownFiveMinuteFetcher = None
    XuchangTownAirDataFetcher = None
    XuchangOfficeFiveMinuteFetcher = None
    XuchangOfficeHourFetcher = None
    XuchangShengkongStationFetcher = None
    XuchangTownHighValueAlertFetcher = None
from app.fetchers.xuchang_zhongda_station import (
    XuchangZhongdaCityFetcher,
    XuchangZhongdaStationFetcher,
)
from app.project_config.loader import load_project_context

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
    enabled_modules = project_context.enabled_modules
    # Customer-specific fetchers must be explicitly enabled by the owning
    # project manifest.  They must never enter the legacy/default deployment
    # through the historical "all fetchers" fallback.
    explicit_project_fetchers = {
        "jiangsu_fault_work_order_review_event",
        "jiangsu_fault_work_order_review_feedback",
        "jiangsu_station_fault_event",
        "jiangsu_nmc_observed_weather",
        "jiangsu_smart_event_alarm_sync",
        "jiangsu_smart_event_platform_sync",
        "jiangsu_data_audit_review_event",
    }
    factories = {
        "task_review_feedback": TaskReviewFeedbackFetcher,
        "era5": ERA5Fetcher,
        "observed_weather": ObservedWeatherFetcher,
        "jining_era5": JiningERA5Fetcher,
        "nmc_observed_weather": NMCObservedWeatherFetcher,
        "nmc_weather_chart": NMCWeatherChartFetcher,
        "observed_weather_daily": ObservedWeatherDailyFetcher,
        "open_meteo_air_quality_forecast": OpenMeteoAirQualityForecastFetcher,
        "city_air_quality_forecast": CityAirQualityForecastFetcher,
        "nasa_firms": NASAFirmsFetcher,
        "cams_dust": CAMSDustFetcher,
        "air_quality_data_quality_monitor": AirQualityDataQualityFetcher,
        "city_pollution_event_monitor": CityPollutionEventFetcher,
        "tender_information": MonthlyTenderInformationFetcher,
        "jining_quick_trace": JiningQuickTraceFetcher,
        "jiangsu_fault_work_order_review_event": JiangsuFaultWorkOrderReviewEventFetcher,
        "jiangsu_fault_work_order_review_feedback": JiangsuFaultWorkOrderReviewFeedbackFetcher,
        "jiangsu_station_fault_event": JiangsuStationFaultEventFetcher,
        "jiangsu_smart_event_alarm_sync": JiangsuSmartEventAlarmSyncFetcher,
        "jiangsu_smart_event_platform_sync": JiangsuSmartEventPlatformSyncFetcher,
        "jiangsu_nmc_observed_weather": JiangsuNMCObservedWeatherFetcher,
        "jiangsu_data_audit_review_event": JiangsuDataAuditReviewEventFetcher,
        "consultation": ConsultationFileFetcher,
        "monthly_consultation": MonthlyConsultationFileFetcher,
        "annual_ytd_consultation": AnnualYtdConsultationFileFetcher,
        "fault_diagnosis": FaultDiagnosisFetcher,
        "xuchang_daily_attainment_forecast_fetcher": XuchangDailyAttainmentForecastFetcher,
        "xuchang_annual_attainment_forecast_fetcher": XuchangAnnualAttainmentForecastFetcher,
        "xuchang_city_exceedance_fetcher": XuchangCityExceedanceFetcher,
        "xuchang_henan_month_year_accumulate_fetcher": XuchangHenanMonthYearAccumulateFetcher,
        "xuchang_henan_platform_aq_sync_fetcher": XuchangHenanPlatformAqSyncFetcher,
        "xuchang_henan_ranking_recalc_fetcher": XuchangHenanRankingRecalcFetcher,
        "xuchang_henan_ssfb_city_publish_fetcher": XuchangHenanSsfbCityPublishFetcher,
        "xuchang_henan_ssfb_site_publish_fetcher": XuchangHenanSsfbSitePublishFetcher,
        "xuchang_henan_county_publish_fetcher": XuchangHenanCountyPublishFetcher,
        "xuchang_nmc_hourly_forecast_fetcher": XuchangNmcHourlyForecastFetcher,
        "xuchang_weather_com_daily_forecast_fetcher": XuchangWeatherComDailyForecastFetcher,
        "xuchang_air_quality_forecast_fetcher": XuchangAirQualityForecastFetcher,
        "xuchang_air_quality_forecast_fetcher_noon": lambda: XuchangAirQualityForecastFetcher(
            name="xuchang_air_quality_forecast_fetcher_noon",
            schedule="0 12 * * *",
        ),
        "xuchang_weather_situation_evidence_fetcher": XuchangWeatherSituationEvidenceFetcher,
        "xuchang_station_deviation_alert_fetcher": XuchangStationDeviationAlertFetcher,
        "xuchang_station_daily_pollution_fetcher": XuchangStationDailyPollutionFetcher,
        "xuchang_station_daily_exceedance_fetcher": XuchangStationDailyExceedanceFetcher,
        "xuchang_transport_analysis_fetcher": XuchangTransportAnalysisFetcher,
        "xuchang_screen_snapshot_fetcher": XuchangScreenSnapshotFetcher,
        "xuchang_zhongda_station_minute_fetcher": XuchangZhongdaStationFetcher,
        "xuchang_zhongda_station_hour_fetcher":
            lambda: XuchangZhongdaStationFetcher(data_kind="hour"),
        "xuchang_zhongda_city_hour_fetcher": XuchangZhongdaCityFetcher,
        "gems_xuchang_image_fetcher": GemsImageFetcher,
    }
    # xuchang 分支专属 fetcher：仅 xuchang 工作树提供模块；main 工作树跳过注册。
    if XuchangTownFiveMinuteFetcher is not None:
        factories["xuchang_town_five_minute_fetcher"] = XuchangTownFiveMinuteFetcher
    if XuchangTownAirDataFetcher is not None:
        factories["xuchang_town_hour_fetcher"] = lambda: XuchangTownAirDataFetcher(data_kind="hour")
        factories["xuchang_town_day_fetcher"] = lambda: XuchangTownAirDataFetcher(data_kind="day")
    if XuchangOfficeFiveMinuteFetcher is not None:
        factories["xuchang_office_five_minute_fetcher"] = XuchangOfficeFiveMinuteFetcher
    if XuchangOfficeHourFetcher is not None:
        factories["xuchang_office_hour_fetcher"] = XuchangOfficeHourFetcher
    if XuchangShengkongStationFetcher is not None:
        factories["xuchang_shengkong_station_fetcher"] = XuchangShengkongStationFetcher
    if XuchangPollutionCauseTriggerFetcher is not None:
        factories["xuchang_pollution_cause_trigger_fetcher"] = XuchangPollutionCauseTriggerFetcher
    if XuchangMonthlyReviewEvidenceFetcher is not None:
        factories["xuchang_monthly_review_evidence_fetcher"] = XuchangMonthlyReviewEvidenceFetcher
    if XuchangEnterpriseClueWeeklyFetcher is not None:
        factories["xuchang_enterprise_clue_weekly_fetcher"] = XuchangEnterpriseClueWeeklyFetcher
    if XuchangTownHighValueAlertFetcher is not None:
        factories["xuchang_town_high_value_alert_fetcher"] = XuchangTownHighValueAlertFetcher
    from app.services.station_operation_monitor.runtime import config_path
    if config_path().is_file():
        from app.fetchers.station_operation_monitor import StationOperationMonitorFetcher
        factories["station_operation_monitor"] = StationOperationMonitorFetcher
    configured = project_context.manifest.backend.fetchers
    history_config = project_context.manifest.backend.weather_history
    if history_config is not None:
        from app.fetchers.weather.city_history_fetcher import CityHistoryFetcher
        factories["city_weather_history"] = lambda: CityHistoryFetcher(
            history_config, project_context.manifest.project
        )
    if configured is None:
        selected = [
            name for name in factories
            if name not in explicit_project_fetchers
        ]
        # xuchang 专属 fetcher 只在 xuchang 项目运行（其余项目缺 ZHONGDA 等凭据，
        # 只会产生周期性空转报错；2026-10-25 广东 worker 日志 109 条/夜均源于此）
        if "xuchang-air-quality" not in enabled_modules:
            selected = [name for name in selected
                        if not name.startswith("xuchang_")
                        and name != "gems_xuchang_image_fetcher"]
        if "xuchang-satellite" in enabled_modules:
            selected.append("gems_image")
            if os.getenv("GEMS_HCHO_DATA_FETCH_ENABLED", "false").lower() == "true":
                selected.append("gems_hcho_data")
            factories["gems_image"] = GemsImageFetcher
            factories["gems_hcho_data"] = GemsHchoDataFetcher
    else:
        selected = configured

    # 许昌场景三 NOAA 后向轨迹 fetcher 运行开关（默认开启保持既有行为；部署侧可在
    # .env 设 XUCHANG_TRANSPORT_ANALYSIS_ENABLED=false 关闭）。2026-11-11 该任务因
    # NOAA 证书链错误全天空转（约 2.1 万次失败/日），且单轮拖到 15+ 分钟与下一轮
    # 重叠、挤占 ssfb/Crawler MySQL 错峰窗口，先停调度止血，SSL 修复后再开启。
    if os.getenv("XUCHANG_TRANSPORT_ANALYSIS_ENABLED", "true").lower() != "true":
        selected = [name for name in selected if name != "xuchang_transport_analysis_fetcher"]
        logger.info("xuchang_transport_analysis_fetcher_disabled_by_env")

    # 中大平台三 fetcher 运行开关（默认开启保持既有行为）。2026-11-16 平台侧
    # 账号被长锁（密码更新前 36h+ 失败登录触发，远超宣传的 10 分钟），部署侧
    # 在 .env 设 XUCHANG_ZHONGDA_FETCH_ENABLED=false 停止自动重试，避免继续
    # 刷平台登录计数延长锁定；平台方确认解锁后再改回 true 并重启 worker。
    if os.getenv("XUCHANG_ZHONGDA_FETCH_ENABLED", "true").lower() != "true":
        zhongda_names = {
            "xuchang_zhongda_station_minute_fetcher",
            "xuchang_zhongda_station_hour_fetcher",
            "xuchang_zhongda_city_hour_fetcher",
        }
        selected = [name for name in selected if name not in zhongda_names]
        logger.info(
            "xuchang_zhongda_fetchers_disabled_by_env",
            disabled=sorted(zhongda_names),
        )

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

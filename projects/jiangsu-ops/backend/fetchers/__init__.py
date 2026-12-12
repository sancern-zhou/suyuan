"""江苏运维抓取器仅按本项目清单显式注册。"""

from app.fetchers.jiangsu_data_audit_review_event import JiangsuDataAuditReviewEventFetcher
from app.fetchers.jiangsu_fault_work_order_review_event import JiangsuFaultWorkOrderReviewEventFetcher
from app.fetchers.jiangsu_fault_work_order_review_feedback import JiangsuFaultWorkOrderReviewFeedbackFetcher
from app.fetchers.jiangsu_smart_event_alarm_sync import JiangsuSmartEventAlarmSyncFetcher
from app.fetchers.jiangsu_smart_event_platform_sync import JiangsuSmartEventPlatformSyncFetcher
from app.fetchers.jiangsu_station_fault_event import JiangsuStationFaultEventFetcher
from app.fetchers.weather.jiangsu_nmc_observed_fetcher import JiangsuNMCObservedWeatherFetcher

FETCHERS = {
    "jiangsu_fault_work_order_review_event": JiangsuFaultWorkOrderReviewEventFetcher,
    "jiangsu_fault_work_order_review_feedback": JiangsuFaultWorkOrderReviewFeedbackFetcher,
    "jiangsu_station_fault_event": JiangsuStationFaultEventFetcher,
    "jiangsu_smart_event_alarm_sync": JiangsuSmartEventAlarmSyncFetcher,
    "jiangsu_smart_event_platform_sync": JiangsuSmartEventPlatformSyncFetcher,
    "jiangsu_nmc_observed_weather": JiangsuNMCObservedWeatherFetcher,
    "jiangsu_data_audit_review_event": JiangsuDataAuditReviewEventFetcher,
}

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from app.fetchers.jiangsu_smart_event_alarm_sync import (
    JiangsuSmartEventAlarmSyncFetcher,
    previous_hour_window,
)

TZ = ZoneInfo("Asia/Shanghai")


def test_previous_hour_window_covers_the_last_completed_hour():
    now = datetime(2026, 9, 9, 5, 10, 32, tzinfo=TZ)
    start, end = previous_hour_window(now, overlap_minutes=5)
    assert start == datetime(2026, 9, 9, 3, 55, 0, tzinfo=TZ)
    assert end == datetime(2026, 9, 9, 5, 0, 0, tzinfo=TZ)


def test_previous_hour_window_defaults_to_local_timezone():
    now = datetime(2026, 9, 9, 5, 10, tzinfo=UTC)
    start, end = previous_hour_window(now)
    assert start.tzinfo is not None
    assert end == datetime(2026, 9, 9, 5, 0, 0, tzinfo=UTC)
    assert (end - start).total_seconds() == 65 * 60


def test_fetcher_defaults_to_minute_queue_tick():
    fetcher = JiangsuSmartEventAlarmSyncFetcher()
    assert fetcher.name == "jiangsu_smart_event_alarm_sync"
    assert fetcher.schedule == "* * * * *"


@pytest.mark.asyncio
async def test_fetcher_runs_automation_tick(monkeypatch):
    calls = []
    sentinel_service = object()
    class FakeAutomation:
        def __init__(self, service):
            assert service is sentinel_service
        async def tick(self):
            calls.append("tick")
            return {"status": "success", "ai_queue": {"dispatched": 1}}
    monkeypatch.setattr("app.services.jiangsu_smart_event_automation.JiangsuSmartEventAutomation", FakeAutomation)
    result = await JiangsuSmartEventAlarmSyncFetcher(service=sentinel_service).fetch_and_store()
    assert calls == ["tick"]
    assert result["ai_queue"]["dispatched"] == 1


@pytest.mark.asyncio
async def test_fetcher_logs_every_tick_phase_that_failed(monkeypatch):
    # 阶段名单要跟着 automation._tick 走：新增阶段失败不落日志，停摆就无人知晓（2026-10-21 事故）。
    import structlog

    logged = []

    class FakeAutomation:
        def __init__(self, service):
            pass

        async def tick(self):
            return {"status": "partial",
                    "evidence": {"status": "failed", "error": "boom"},
                    "alarm_notice": {"status": "failed", "error": "classify down"},
                    "alarm_push": {"status": "failed", "error": "queue down"},
                    "app_orders": {"status": "failed", "error": "TimeoutError"}}

    class Logger:
        def warning(self, event, **fields):
            logged.append((event, fields["phase"]))

    monkeypatch.setattr("app.services.jiangsu_smart_event_automation.JiangsuSmartEventAutomation", FakeAutomation)
    monkeypatch.setattr(structlog, "get_logger", lambda *args, **kwargs: Logger())
    await JiangsuSmartEventAlarmSyncFetcher(service=object()).fetch_and_store()
    assert logged == [("smart_event_tick_phase_failed", phase)
                      for phase in ("evidence", "alarm_notice", "alarm_push", "app_orders")]

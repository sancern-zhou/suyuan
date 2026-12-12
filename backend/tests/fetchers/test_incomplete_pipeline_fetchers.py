from types import SimpleNamespace

from structlog.testing import capture_logs

from app.fetchers import create_scheduler
from app.services import lifecycle_manager
from app.services.lifecycle_manager import INCOMPLETE_PIPELINE_FETCHERS

# 声明名 → fetcher 实例名
PIPELINE_FETCHER_NAMES = {
    "city_pollution_event_monitor": "city_pollution_event_fetcher",
    "air_quality_data_quality_monitor": "air_quality_data_quality_fetcher",
    "fault_diagnosis": "fault_diagnosis_fetcher",
}


def _context(fetchers):
    manifest = SimpleNamespace(
        backend=SimpleNamespace(fetchers=fetchers, weather_history=None),
        project="default",
    )
    return SimpleNamespace(manifest=manifest)


def test_undeclared_project_does_not_auto_enable_incomplete_pipeline(monkeypatch):
    """未声明 fetchers 的项目保留历史默认行为，但不自动启用链路未完成的三个巡检 fetcher。"""
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "default")

    with capture_logs() as logs:
        selected = [
            fetcher.name for fetcher in lifecycle_manager._configured_fetchers(_context(None))
        ]

    assert "era5_fetcher" in selected
    assert not set(selected) & set(PIPELINE_FETCHER_NAMES.values())
    withheld = [log for log in logs if log["event"] == "fetchers_withheld_incomplete_pipeline"]
    assert withheld[0]["fetchers"] == sorted(INCOMPLETE_PIPELINE_FETCHERS)


def test_declared_project_still_registers_pipeline_fetchers():
    """止血只收掉未声明时的自动启用：显式声明的项目照常注册。"""
    fetchers = lifecycle_manager._configured_fetchers(_context(["fault_diagnosis"]))

    assert [fetcher.name for fetcher in fetchers] == ["fault_diagnosis_fetcher"]
    assert fetchers[0].schedule == "10 * * * *"


def test_scheduler_factory_applies_the_same_selection(monkeypatch):
    """手动/接口建调度器与生命周期启动走同一份选择，不会绕过止血。"""
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "default")

    scheduler = create_scheduler()

    assert "era5_fetcher" in scheduler.fetchers
    assert not set(scheduler.fetchers) & set(PIPELINE_FETCHER_NAMES.values())

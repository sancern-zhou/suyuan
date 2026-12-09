import asyncio
from datetime import date, timedelta

import pytest

from app.fetchers.base import fetcher_interface
from app.fetchers.base.fetcher_interface import DataFetcher, FetcherStatus


class BlockingFetcher(DataFetcher):
    def __init__(self):
        super().__init__("blocking", "blocking", "* * * * *")
        self.calls = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def fetch_and_store(self):
        self.calls += 1
        self.started.set()
        await self.release.wait()


class FlakyFetcher(DataFetcher):
    def __init__(self, fail_plan, daily_failure_limit: int | None = None):
        super().__init__(
            "flaky", "flaky", "*/5 * * * *", daily_failure_limit=daily_failure_limit
        )
        self.fail_plan = list(fail_plan)
        self.calls = 0

    async def fetch_and_store(self):
        self.calls += 1
        if self.fail_plan and self.fail_plan.pop(0):
            raise RuntimeError("boom")


@pytest.fixture(autouse=True)
def _silence_side_effects(monkeypatch):
    monkeypatch.setattr(fetcher_interface, "record_fetcher_run", lambda **kwargs: None)

    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(fetcher_interface, "emit_fetcher_failure", _noop)
    monkeypatch.setattr(fetcher_interface, "reset_fetcher_streak", _noop)


@pytest.mark.asyncio
async def test_overlapping_fetcher_run_is_skipped_instead_of_queued():
    fetcher = BlockingFetcher()
    first = asyncio.create_task(fetcher.run())
    await fetcher.started.wait()

    await fetcher.run()

    assert fetcher.calls == 1
    assert fetcher.status == FetcherStatus.RUNNING
    fetcher.release.set()
    await first
    assert fetcher.status == FetcherStatus.IDLE


@pytest.mark.asyncio
async def test_pauses_for_rest_of_day_after_consecutive_failures():
    fetcher = FlakyFetcher([True] * 99, daily_failure_limit=2)

    await fetcher.run()
    assert fetcher.calls == 1
    assert fetcher._paused_on_date is None

    await fetcher.run()
    assert fetcher.calls == 2
    assert fetcher._paused_on_date == date.today()

    # 当天后续调度直接被跳过，不再触发抓取
    await fetcher.run()
    await fetcher.run()
    assert fetcher.calls == 2


@pytest.mark.asyncio
async def test_resumes_on_next_day_after_pause():
    fetcher = FlakyFetcher([True] * 99, daily_failure_limit=2)
    await fetcher.run()
    await fetcher.run()
    assert fetcher.calls == 2
    assert fetcher._paused_on_date == date.today()

    fetcher._paused_on_date = date.today() - timedelta(days=1)
    await fetcher.run()

    assert fetcher.calls == 3
    # 跨天重新计数：本次只累计到 1，尚未触发新的当天暂停
    assert fetcher._consecutive_failures == 1
    assert fetcher._paused_on_date is None


@pytest.mark.asyncio
async def test_success_resets_consecutive_failure_counter():
    fetcher = FlakyFetcher([True, False, True], daily_failure_limit=2)

    await fetcher.run()  # 第一次失败
    assert fetcher._consecutive_failures == 1

    await fetcher.run()  # 第二次成功，计数清零
    assert fetcher._consecutive_failures == 0
    assert fetcher._paused_on_date is None

    await fetcher.run()  # 再次失败只累计到 1，不触发当天暂停
    assert fetcher._consecutive_failures == 1
    assert fetcher._paused_on_date is None


@pytest.mark.asyncio
async def test_without_limit_failures_never_pause():
    fetcher = FlakyFetcher([True] * 99)

    for _ in range(3):
        await fetcher.run()

    assert fetcher.calls == 3
    assert fetcher._paused_on_date is None


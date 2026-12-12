"""
Data Fetcher Interface

数据获取后台的基础接口
"""
from abc import ABC, abstractmethod
from datetime import date, datetime
from typing import Optional
from enum import Enum
import asyncio
import structlog

from app.fetchers.base.run_log import record_fetcher_run
from app.monitoring.anomaly_emitter import (
    emit_fetcher_failure,
    reset_fetcher_streak,
)

logger = structlog.get_logger()


class FetcherStatus(Enum):
    """Fetcher状态"""
    IDLE = "idle"
    RUNNING = "running"
    DISABLED = "disabled"
    ERROR = "error"


class DataFetcher(ABC):
    """
    数据获取后台基类

    所有定时数据获取任务都应继承此类
    """

    def __init__(
        self,
        name: str,
        description: str,
        schedule: str,  # Cron表达式
        version: str = "1.0.0",
        daily_failure_limit: Optional[int] = None,
    ):
        self.name = name
        self.description = description
        self.schedule = schedule
        self.version = version
        self.enabled = True
        self.status = FetcherStatus.IDLE
        self._run_lock = asyncio.Lock()
        # None 表示不限；设为 N 时，连续失败 N 次后当天不再重试，次日首个
        # 调度周期自动恢复。计数随执行结果在进程内维护，不跨进程持久化。
        self.daily_failure_limit = daily_failure_limit
        self._consecutive_failures = 0
        self._paused_on_date: Optional[date] = None

    @abstractmethod
    async def fetch_and_store(self):
        """
        获取数据并存储到数据库

        这是Fetcher的核心方法，每个Fetcher必须实现
        """
        pass

    def is_available(self) -> bool:
        """检查Fetcher是否可用"""
        return self.enabled and self.status == FetcherStatus.IDLE

    def _paused_today(self) -> bool:
        """是否因连续失败而在当天剩余时间暂停重试。

        跨天后自动解除暂停并清零计数。未配置 ``daily_failure_limit`` 时恒为
        False。
        """
        if self.daily_failure_limit is None or self._paused_on_date is None:
            return False
        if datetime.now().date() > self._paused_on_date:
            self._paused_on_date = None
            self._consecutive_failures = 0
            logger.info("fetcher_daily_pause_expired", fetcher=self.name)
            return False
        return True

    def disable(self, reason: str = ""):
        """禁用Fetcher"""
        self.enabled = False
        self.status = FetcherStatus.DISABLED
        logger.info(f"fetcher_disabled", fetcher=self.name, reason=reason)

    def enable(self):
        """启用Fetcher"""
        self.enabled = True
        self.status = FetcherStatus.IDLE
        logger.info(f"fetcher_enabled", fetcher=self.name)

    async def run(self):
        """运行Fetcher（由调度器调用）"""
        # A manual trigger and a cron tick may arrive at the same time.  Skip
        # the later invocation instead of queuing or running the same poll in
        # parallel; project fetchers persist their cursor only after a full
        # successful run, so overlap could otherwise duplicate events.
        if self._run_lock.locked():
            logger.warning(
                "fetcher_run_skipped_already_running",
                fetcher=self.name,
            )
            return

        async with self._run_lock:
            await self._run_once()

    async def _run_once(self):
        """Run one protected fetch cycle."""
        if self._paused_today():
            logger.warning(
                "fetcher_paused_until_next_day",
                fetcher=self.name,
                consecutive_failures=self._consecutive_failures,
                paused_on=str(self._paused_on_date),
            )
            return

        # 自动恢复机制：如果状态是 ERROR，重置为 IDLE 再执行
        if self.status == FetcherStatus.ERROR and self.enabled:
            logger.info(
                "fetcher_auto_recovering",
                fetcher=self.name,
                previous_status="error"
            )
            self.status = FetcherStatus.IDLE

        if not self.is_available():
            logger.warning(
                "fetcher_not_available",
                fetcher=self.name,
                status=self.status.value
            )
            return

        self.status = FetcherStatus.RUNNING
        logger.info("fetcher_started", fetcher=self.name)
        started_at = datetime.now()

        try:
            await self.fetch_and_store()
            self.status = FetcherStatus.IDLE
            self._consecutive_failures = 0
            self._paused_on_date = None
            record_fetcher_run(
                fetcher=self.name,
                started_at=started_at,
                finished_at=datetime.now(),
                status="success",
            )
            # Fast Path：成功清零连续失败计数（发射器内部静默降级）。
            await reset_fetcher_streak(self.name)
            logger.info("fetcher_completed", fetcher=self.name)
        except Exception as e:
            self.status = FetcherStatus.ERROR
            self._consecutive_failures += 1
            if (
                self.daily_failure_limit is not None
                and self._consecutive_failures >= self.daily_failure_limit
            ):
                self._paused_on_date = datetime.now().date()
                logger.warning(
                    "fetcher_paused_after_consecutive_failures",
                    fetcher=self.name,
                    consecutive_failures=self._consecutive_failures,
                    resume_after=str(self._paused_on_date),
                )
            record_fetcher_run(
                fetcher=self.name,
                started_at=started_at,
                finished_at=datetime.now(),
                status="failed",
                error=str(e),
            )
            # Fast Path：连续失败达到阈值才发射异常事件（单次抖动不触发）。
            await emit_fetcher_failure(self.name, str(e))
            logger.error(
                "fetcher_failed",
                fetcher=self.name,
                error=str(e),
                exc_info=True
            )

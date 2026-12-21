"""接入 worker 后台调度生命周期：每日检查启用任务，另提供按任务强制重建入口。

启动、停止、超时与取消都随 ScheduledTaskService 走，不依赖下一次执行收尾才发现
归档。按现有 worker 并发预算串行起步：逐个任务检查。
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import structlog

from ..models.task import BusinessMemoryMode
from .consolidation import ConsolidationResult, consolidate_task

logger = structlog.get_logger()

JOB_ID = "scheduled_task_business_memory_daily_check"


def _check_time() -> tuple[int, int]:
    hour = os.getenv("BUSINESS_MEMORY_CHECK_HOUR", "3")
    minute = os.getenv("BUSINESS_MEMORY_CHECK_MINUTE", "30")
    try:
        return max(0, min(23, int(hour))), max(0, min(59, int(minute)))
    except ValueError:
        return 3, 30


class BusinessMemoryWorker:
    """挂在定时任务服务上的业务记忆检查器。"""

    def __init__(self, service: Any, *, hour: int | None = None, minute: int | None = None):
        self._service = service
        default_hour, default_minute = _check_time()
        self._hour = default_hour if hour is None else hour
        self._minute = default_minute if minute is None else minute
        self._started = False
        self._running: asyncio.Task | None = None

    def _scheduler(self):
        return getattr(getattr(self._service, "scheduler", None), "scheduler", None)

    def start(self) -> None:
        if self._started:
            return
        scheduler = self._scheduler()
        if scheduler is None:
            logger.warning("scheduled_task_business_memory_worker_unavailable", reason="no scheduler")
            return
        try:
            scheduler.add_job(
                self.run_daily_checks,
                "cron",
                hour=self._hour,
                minute=self._minute,
                id=JOB_ID,
                max_instances=1,
                coalesce=True,
                replace_existing=True,
            )
        except Exception as error:  # noqa: BLE001 - 记忆检查失败不得阻断定时任务服务启动
            logger.warning("scheduled_task_business_memory_worker_start_failed", error=str(error))
            return
        self._started = True
        logger.info("scheduled_task_business_memory_worker_started", hour=self._hour, minute=self._minute)

    async def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        scheduler = self._scheduler()
        if scheduler is not None:
            try:
                if scheduler.get_job(JOB_ID):
                    scheduler.remove_job(JOB_ID)
            except Exception:  # noqa: BLE001
                logger.warning("scheduled_task_business_memory_worker_stop_failed")
        running, self._running = self._running, None
        if running is not None and not running.done():
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)

    def _read_task(self, task_id: str):
        """同步读取任务定义（JSON 文件）。只在线程里调用，见 ``_load``。"""
        return self._service.task_storage.get(task_id)

    async def _load(self, task_id: str):
        # 任务存储与业务记忆目录都是文件读写：放到线程里，不在事件循环上做阻塞 IO。
        return await asyncio.to_thread(self._read_task, task_id)

    def _filter_candidates(self) -> list[str]:
        """同步读取任务清单。只在线程里调用，见 ``candidate_task_ids``。"""
        try:
            tasks = self._service.task_storage.list(enabled_only=True)
        except Exception as error:  # noqa: BLE001
            logger.warning("scheduled_task_business_memory_task_list_failed", error=str(error))
            return []
        return [
            task.task_id for task in tasks or []
            if getattr(getattr(task, "business_memory", None), "mode", BusinessMemoryMode.OFF)
            in (BusinessMemoryMode.SHADOW, BusinessMemoryMode.ACTIVE)
        ]

    async def candidate_task_ids(self) -> list[str]:
        """需要检查的任务：已启用且业务记忆为 shadow 或 active。禁用的任务停止调度。"""
        return await asyncio.to_thread(self._filter_candidates)

    async def run_daily_checks(self) -> dict[str, ConsolidationResult]:
        """串行检查全部启用任务；单任务失败不影响其他任务。记录在途任务供停止时取消。"""
        self._running = asyncio.current_task()
        results: dict[str, ConsolidationResult] = {}
        try:
            for task_id in await self.candidate_task_ids():
                results[task_id] = await self.consolidate(task_id)
        finally:
            self._running = None
        return results

    async def consolidate(self, task_id: str, *, force: bool = False) -> ConsolidationResult | None:
        task = await self._load(task_id)
        if task is None:
            logger.info("scheduled_task_business_memory_task_missing", task_id=task_id)
            return None
        if not force and (not task.enabled or task.business_memory.mode == BusinessMemoryMode.OFF):
            return None
        try:
            # 整合流程自己用 to_thread 调用 loader，所以这里传同步读取函数。
            return await consolidate_task(task, force=force, task_loader=lambda: self._read_task(task_id))
        except Exception as error:  # noqa: BLE001 - 单任务异常不中断整轮检查
            logger.warning("scheduled_task_business_memory_consolidate_crashed", task_id=task_id, error=str(error))
            return None

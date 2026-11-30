"""江西声环境质量周报/月报证据包 fetcher。

调度任务不再由 Agent 现场查数：fetcher 在固定时刻生成确定性证据包并发布事件，
任务侧只读证据包写文字分析与成稿。
"""

from __future__ import annotations

import structlog

from app.fetchers.base.fetcher_interface import DataFetcher
from app.scenarios.jiangxi_noise_report.evidence import (
    build_monthly_evidence_event,
    build_weekly_evidence_event,
)
from app.scheduled_tasks import get_scheduled_task_service

logger = structlog.get_logger()


class JiangxiNoiseWeeklyEvidenceFetcher(DataFetcher):
    def __init__(self) -> None:
        super().__init__(
            name="jiangxi_noise_weekly_evidence_fetcher",
            description="江西省声环境质量周报证据快照（上一自然周）",
            schedule="5 8 * * 1",
            version="1.0.0",
        )

    async def fetch_and_store(self) -> dict:
        event = await build_weekly_evidence_event()
        await get_scheduled_task_service().publish_event(event)
        logger.info("jiangxi_noise_weekly_evidence_published", **event.payload)
        return event.payload


class JiangxiNoiseMonthlyEvidenceFetcher(DataFetcher):
    def __init__(self) -> None:
        super().__init__(
            name="jiangxi_noise_monthly_evidence_fetcher",
            description="江西省声环境质量月报证据快照（上一自然月）",
            schedule="10 8 2 * *",
            version="1.0.0",
        )

    async def fetch_and_store(self) -> dict:
        event = await build_monthly_evidence_event()
        await get_scheduled_task_service().publish_event(event)
        logger.info("jiangxi_noise_monthly_evidence_published", **event.payload)
        return event.payload


__all__ = [
    "JiangxiNoiseWeeklyEvidenceFetcher",
    "JiangxiNoiseMonthlyEvidenceFetcher",
    "build_weekly_evidence_event",
    "build_monthly_evidence_event",
]

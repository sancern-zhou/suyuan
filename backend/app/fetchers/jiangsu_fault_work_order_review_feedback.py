"""Consume queued fault work order review decision feedback confirmations."""

from __future__ import annotations

import structlog

from app.fetchers.base.fetcher_interface import DataFetcher
from app.services.jiangsu_fault_work_order_review_feedback import (
    POLL_SCHEDULE,
    consume_pending_feedback,
)
from app.tools.jiangsu.demo_freeze import demo_freeze_active, demo_freeze_skip_result

logger = structlog.get_logger(__name__)


class JiangsuFaultWorkOrderReviewFeedbackFetcher(DataFetcher):
    """每分钟派发工作台“不通过”反馈对应的增量研判事件。"""

    def __init__(self) -> None:
        super().__init__(
            name="jiangsu_fault_work_order_review_feedback",
            description="领取工作台不通过反馈并触发故障工单增量研判",
            schedule=POLL_SCHEDULE,
            version="1.0.0",
        )

    async def fetch_and_store(self) -> dict[str, int]:
        if demo_freeze_active():
            return demo_freeze_skip_result(self.name)
        stats = await consume_pending_feedback()
        if any(stats.values()):
            logger.info("work_order_review_feedback_cycle", **stats)
        return stats

"""Worker-only endpoint for the Jiangsu smart-event manual AI dispatch."""

from __future__ import annotations

from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, HTTPException

from app.auth.dependencies import require_current_user
from app.auth.models import CurrentUser
from app.services.jiangsu_smart_event import JiangsuSmartEventService

router = APIRouter(
    prefix="/internal/jiangsu/smart-events",
    tags=["jiangsu-smart-event-worker"],
)
logger = structlog.get_logger()


@router.post("/{event_id}/ai-dispatch")
async def dispatch_jiangsu_smart_event_ai_on_worker(
    event_id: str,
    user: Annotated[CurrentUser, Depends(require_current_user)],
) -> dict:
    """Run the dispatch in the worker process that owns ScheduledTaskService."""
    logger.info(
        "jiangsu_smart_event_worker_dispatch_started",
        event_id=event_id,
        user_id=user.id,
    )
    service = JiangsuSmartEventService()
    try:
        result = {
            "status": "dispatched",
            **await service.run_ai_judgment(
                event_id,
                actor={"user_id": user.id, "username": user.username},
            ),
        }
        logger.info(
            "jiangsu_smart_event_worker_dispatch_accepted",
            event_id=event_id,
            dispatches=result.get("dispatches"),
        )
        return result
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="smart_event_not_found") from exc

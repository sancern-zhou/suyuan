"""任务内对话续跑完成后，把失败执行记录单向升级为已完成。

一次定时执行的会话支持在任务中心继续对话；续跑一轮正常完成（complete 事件）
即视为该执行的交付完成，执行记录随之升级。规则：

- 单向升级：仅 ``failed`` / ``timeout`` → ``success``；已是成功、或续跑运行
  本身失败/被中断时不改写记录；
- 原失败状态、完成时间与升级来源完整保留在 ``extra.continuation_completed``，
  可追溯，不伪造"一次成功"的历史；
- 任务 ID 与执行记录不一致时不升级（防御会话元数据错位）；
- ``conclusion`` 取续跑答复的首行（与结果抽取的首行口径一致），
  ``conclusion_source="continuation"``。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

import structlog

from .models.result import TaskResult
from .storage.task_result_storage_db import DatabaseTaskResultStorage

logger = structlog.get_logger()

# 与 result_extraction.CONCLUSION_FIRST_LINE_MAX_CHARS 同一口径。
CONCLUSION_FIRST_LINE_MAX_CHARS = 200

_UPGRADABLE_STATUSES = frozenset({"failed", "timeout"})


def _first_nonempty_line(text: str) -> Optional[str]:
    for line in str(text or "").splitlines():
        candidate = line.strip()
        if candidate:
            return candidate[:CONCLUSION_FIRST_LINE_MAX_CHARS]
    return None


def upgrade_failed_execution_from_continuation(
    *,
    execution_id: str,
    task_id: str = "",
    answer: str = "",
    session_id: str = "",
    completed_at: Optional[datetime] = None,
    storage: Optional[DatabaseTaskResultStorage] = None,
) -> bool:
    """把续跑完成的失败执行记录升级为已完成；未升级返回 False。

    同步函数（存储层走同步桥接），调用方在事件循环里应用 ``asyncio.to_thread``。
    """
    if not execution_id:
        return False
    storage = storage or DatabaseTaskResultStorage()
    existing = storage.get(execution_id)
    if existing is None:
        return False
    if existing.status not in _UPGRADABLE_STATUSES:
        # 成功记录不重写；未知状态不猜。
        return False
    if task_id and existing.task_id and existing.task_id != task_id:
        logger.warning(
            "scheduled_continuation_upgrade_task_mismatch",
            execution_id=execution_id,
            expected_task_id=task_id,
            recorded_task_id=existing.task_id,
        )
        return False

    finished_at = completed_at or datetime.now()
    extra = dict(existing.extra or {})
    extra["continuation_completed"] = {
        "completed_at": finished_at.isoformat(timespec="seconds"),
        "session_id": session_id or "",
        "previous_status": existing.status,
        "previous_completed_at": (
            existing.completed_at.isoformat(timespec="seconds")
            if existing.completed_at else ""
        ),
    }
    upgraded = existing.model_copy(
        update={
            "status": "success",
            "conclusion": _first_nonempty_line(answer) or existing.conclusion,
            "conclusion_source": "continuation",
            "completed_at": finished_at,
            "extra": extra,
        }
    )
    storage.upsert(upgraded)
    logger.info(
        "scheduled_execution_upgraded_by_continuation",
        execution_id=execution_id,
        task_id=existing.task_id,
        previous_status=existing.status,
        session_id=session_id,
    )
    return True

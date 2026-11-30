"""把最初以 schedule 型播种的江西噪声周报/月报任务升级为事件驱动契约。"""

from __future__ import annotations

import structlog

from app.scheduled_tasks.models import ScheduledTask
from app.utils.path_config import PROJECT_ROOT

from .constants import EVENT_MONTHLY, EVENT_WEEKLY

logger = structlog.get_logger()
TASK_IDS = {
    "task_jiangxi_noise_weekly_report": EVENT_WEEKLY,
    "task_jiangxi_noise_monthly_report": EVENT_MONTHLY,
}
OLD_PROMPT_MARKER = "get_jiangxi_noise_statistics"
MIGRATED_FIELDS = (
    "description", "tool_names", "trigger_type", "schedule_type", "event_type",
    "event_filters", "prompt", "history_learning", "timeout_seconds", "skill_id",
)


def migrate_noise_report_task(service) -> bool:
    """运行态任务为准：只升级仍是旧 schedule 型种子的两条已知任务。"""
    migrated = False
    for task_id, event_type in TASK_IDS.items():
        current = service.task_storage.get(task_id)
        if current is None or current.event_type == event_type:
            continue
        if current.trigger_type != "schedule" or OLD_PROMPT_MARKER not in current.prompt:
            logger.warning("jiangxi_noise_task_customized_skip_migration", task_id=task_id)
            continue
        seed_path = (PROJECT_ROOT / "projects" / "jiangxi" / "scheduled_tasks"
                     / f"{task_id}.json")
        seed = ScheduledTask.model_validate_json(seed_path.read_text(encoding="utf-8"))
        data = current.model_dump()
        for field in MIGRATED_FIELDS:
            data[field] = getattr(seed, field)
        service.update_task(ScheduledTask.model_validate(data))
        logger.info("jiangxi_noise_task_migrated_to_evidence", task_id=task_id)
        migrated = True
    return migrated

"""Scheduled task lifecycle extracted from app/main.py.

Dependency note:
- The scheduled task service receives an Agent factory.
- Start it after LLM tools have been initialized so task-created Agents see the
  current tool registry.
"""

import structlog

from typing import Any

logger = structlog.get_logger()


def register_project_workflow_handlers(project: str) -> None:
    """Workflow-mode task seeds run as deterministic code units.

    The owning project module registers its handlers here so both the web
    process (workflow listing/validation) and the worker process (execution)
    see the same registry before the scheduler starts.  Handlers must match
    the ``handler(task, execution, **kwargs)`` calling contract of
    ``execute_workflow_task``; scenario functions that expose keyword-only
    parameters get a thin positional adapter.
    """
    from app.project_config.extensions import load_extension

    extension = load_extension(project, "workflows")
    if extension is not None:
        extension.register()


async def start_scheduled_task_service() -> None:
    """Initialize and start scheduled task service."""
    try:
        from app.project_config.loader import load_project_context
        from config.settings import settings

        context = load_project_context(settings.project_id)
        if not context.manifest.scheduled_tasks_enabled:
            logger.info("scheduled_task_service_disabled_by_project", project=settings.project_id)
            return

        from app.agent.react_agent import create_react_agent
        from app.scheduled_tasks import init_service, start_service
        from app.scheduled_tasks.event_result_hooks import register_event_result_handler

        agent_factory = create_react_agent
        if context.manifest.project == "jiangsu-ops":
            from app.services.jiangsu_fault_reason_graph.detail_access import register_detail_read_guard
            from app.services.jiangsu_smart_event import persist_scheduled_task_result
            from app.services.jiangsu_task_review_hooks import register_task_review_hooks
            from app.tools.jiangsu.submit_fault_work_order_review import work_order_agent_factory

            register_task_review_hooks()
            # 阶段 C2 详细文件的读取护栏：只有当前研判执行能读本轮快照登记的详细文件。
            register_detail_read_guard()
            register_event_result_handler(persist_scheduled_task_result)
            agent_factory = work_order_agent_factory(create_react_agent)

        # 定时任务无人值守：默认无步数上限的交互式语义不适用，保留迭代
        # 兜底上限防止失控运行（任务编排可显式覆盖）。
        def _scheduled_agent_factory(**kwargs):
            kwargs.setdefault("max_iterations", 120)
            return agent_factory(**kwargs)

        service = init_service(agent_factory=_scheduled_agent_factory)
        from app.scheduled_tasks.jiangsu_default_tasks import ensure_project_default_tasks
        from app.scheduled_tasks.project_tasks import sync_project_scheduled_tasks
        from app.utils.path_config import PROJECT_ROOT

        register_project_workflow_handlers(context.manifest.project)

        # JSON 种子（projects/<project>/scheduled_tasks/*.json）优先生效；
        # 其余任务仍由代码内默认任务工厂引导并随代码刷新。
        definition_root = PROJECT_ROOT / "projects" / context.manifest.project / "scheduled_tasks"
        json_seeded = {
            task_id for task_id in context.manifest.scheduled_tasks
            if (definition_root / f"{task_id}.json").is_file()
        }
        created = ensure_project_default_tasks(
            service, [tid for tid in context.manifest.scheduled_tasks if tid not in json_seeded]
        )
        synced = sync_project_scheduled_tasks(
            project_id=context.manifest.project,
            task_ids=[tid for tid in context.manifest.scheduled_tasks if tid in json_seeded],
            service=service,
        )
        start_service()
        from app.social.assistant_notifications import start_result_replies

        start_result_replies(service.scheduler.scheduler, settings.project_id, service)
        if settings.assistant_followups_enabled:
            from app.social.assistant_followup_worker import start_assistant_followups

            start_assistant_followups(service.scheduler.scheduler, settings.project_id)
        logger.info(
            "scheduled_task_service_started",
            default_tasks_created=created,
            project_tasks_synced=synced,
        )
    except Exception as e:
        logger.error("scheduled_task_service_failed", error=str(e), exc_info=True)
        logger.warning("continuing_without_scheduled_tasks")


async def stop_scheduled_task_service() -> None:
    """Stop scheduled task service."""
    try:
        from app.project_config.loader import load_project_context
        from config.settings import settings

        if not load_project_context(settings.project_id).manifest.scheduled_tasks_enabled:
            return

        from app.scheduled_tasks import stop_service_async, get_scheduled_task_service

        if settings.assistant_followups_enabled:
            from app.social.assistant_followup_worker import stop_assistant_followups

            service = get_scheduled_task_service()
            if service:
                await stop_assistant_followups(service.scheduler.scheduler)

        await stop_service_async()
        logger.info("scheduled_task_service_stopped")
    except Exception as e:
        logger.warning("scheduled_task_service_stop_failed", error=str(e))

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
    from app.scheduled_tasks.workflow_tasks import register_workflow_handler

    # station_operation_monitor 日报为广东专属工作流（存量项目层例外），仅广东部署注册；
    # 注册本身是幂等登记，无匹配任务时不执行，非广东部署空转无意义。
    if project == "guangdong":
        from app.services.station_operation_monitor.workflow import register_daily_report_workflow
        register_daily_report_workflow()

    if project == "xuchang":
        from app.fetchers.xuchang_weather_situation import build_weather_evidence_event
        from app.scenarios.xuchang_weather_report.constants import EVENT_TYPE
        from app.scheduled_tasks.event_builders import register_manual_event_builder
        from app.scenarios.xuchang_station_deviation.alert_notification import (
            run_station_alert_workflow,
        )
        from app.scenarios.xuchang_pollution_cause.notification import (
            run_pollution_cause_workflow,
        )
        from app.scenarios.xuchang_monthly_review.notification import (
            run_monthly_review_workflow,
        )
        from app.scenarios.xuchang_enterprise_clue.notification import (
            run_enterprise_clue_weekly_workflow,
        )

        register_manual_event_builder(EVENT_TYPE, build_weather_evidence_event)

        async def run_xuchang_station_alert(
            task: Any,
            execution: Any,
            event: Any = None,
            history_section: str | None = None,
        ) -> dict[str, Any]:
            return await run_station_alert_workflow(
                task=task,
                execution=execution,
                event=event,
                history_section=history_section,
            )

        register_workflow_handler(
            "xuchang_station_deviation_alert", run_xuchang_station_alert
        )

        async def run_xuchang_pollution_cause(
            task: Any,
            execution: Any,
            event: Any = None,
            history_section: str | None = None,
        ) -> dict[str, Any]:
            return await run_pollution_cause_workflow(
                task=task,
                execution=execution,
                event=event,
                history_section=history_section,
            )

        register_workflow_handler(
            "xuchang_pollution_cause_analysis", run_xuchang_pollution_cause
        )

        from app.scenarios.xuchang_pollution_cause.wechat_delivery import (
            register_pollution_cause_wechat_sink,
        )

        register_pollution_cause_wechat_sink()

        async def run_xuchang_monthly_review(
            task: Any,
            execution: Any,
            event: Any = None,
            history_section: str | None = None,
        ) -> dict[str, Any]:
            return await run_monthly_review_workflow(
                task=task,
                execution=execution,
                event=event,
                history_section=history_section,
            )

        register_workflow_handler(
            "xuchang_monthly_review_analysis", run_xuchang_monthly_review
        )

        async def run_xuchang_enterprise_clue_weekly(
            task: Any,
            execution: Any,
            event: Any = None,
            history_section: str | None = None,
        ) -> dict[str, Any]:
            return await run_enterprise_clue_weekly_workflow(
                task=task,
                execution=execution,
                event=event,
                history_section=history_section,
            )

        register_workflow_handler(
            "xuchang_enterprise_clue_weekly", run_xuchang_enterprise_clue_weekly
        )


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

        # 江苏智能事件结果落库回调：项目域经 event_result_hooks 订阅共享事件引擎
        # （该机制本就为项目解耦设计），仅江苏部署注册；回调进程本地，web 与 worker
        # 都执行本函数，注册语义不变。
        if context.manifest.project == "jiangsu-ops":
            from app.services.jiangsu_smart_event import persist_scheduled_task_result
            from app.services.jiangsu_task_review_hooks import register_task_review_hooks

            # 审核生命周期钩子（证据包同步/剔除申报硬校验/会话反馈/退回重跑）
            # 同样仅在江苏部署注册；web 进程的审核 API 与 worker 的工具调用
            # 都依赖本注册。
            register_task_review_hooks()
            register_event_result_handler(persist_scheduled_task_result)

        # 定时任务无人值守：默认无步数上限的交互式语义不适用，保留迭代
        # 兜底上限防止失控运行（任务编排可显式覆盖）。
        def _scheduled_agent_factory(**kwargs):
            kwargs.setdefault("max_iterations", 120)
            return create_react_agent(**kwargs)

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
        if context.manifest.project == "xuchang":
            from app.scenarios.xuchang_weather_report.task_migration import migrate_weather_task
            migrate_weather_task(service)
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

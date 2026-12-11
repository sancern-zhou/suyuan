"""查询上一时段后台运行异常工具（只读）。

入口与门禁：
1. 定时任务上下文（主入口）——与"运行监控"任务配套：Agent 先调用本工具拿
   结构化异常数据，分析后自行决定是否调用 broadcast_social_users 推送结论，
   无异常时直接结束、不打扰用户；
2. 非定时任务上下文——仅运维白名单用户（settings 配置
   RUNTIME_MONITOR_QUERY_USERS）可通过，默认回看 12 小时。2026-12-03 起
   本工具移出助手白名单（属定时任务工具配置），该路径不再随助手暴露，
   门禁保留作兜底。

自愈工具（retry_scheduled_task/trigger_fetcher）不随此放宽：无人值守的
自动动作必须保留定时任务门禁与硬缰绳。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import structlog

from app.tools.base import LLMTool, ToolCategory

logger = structlog.get_logger(__name__)


class QueryRuntimeAnomaliesTool(LLMTool):
    """Collect anomalies in the window since the monitor task's last success."""

    def __init__(self):
        function_schema = {
            "name": "query_runtime_anomalies",
            "description": (
                "查询后台运行异常与告警情况，"
                "包括：定时任务失败/超时、Agent 会话错误、数据抓取（Fetcher）失败、"
                "LLM 限流与供应商失败计数、百度路况配额余量。"
                "返回结构化数据与 has_anomalies 总体标记。"
                "运行监控定时任务可调用（窗口=上次成功以来）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "window_minutes": {
                        "type": "integer",
                        "description": (
                            "可选。显式指定回看窗口分钟数（从现在往回）；"
                            "不传则自动使用上次成功执行以来的完整窗口"
                        ),
                        "minimum": 1,
                        "maximum": 4320,
                    },
                },
            },
        }
        super().__init__(
            name="query_runtime_anomalies",
            description="查询上一时段后台运行异常与告警情况",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True,
        )

    async def execute(
        self,
        context=None,
        window_minutes: Optional[int] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        scheduled_context = getattr(context, "scheduled_task_context", None)
        is_scheduled_run = isinstance(scheduled_context, dict) and bool(
            scheduled_context.get("task_id")
        )
        if not is_scheduled_run:
            # 交互会话路径：仅白名单用户可质询（运维在助手对话中查询运行异常）。
            # 白名单为空时整体关闭交互路径，行为与旧版一致。
            # 身份源（任一命中即通过）：assistant 会话的服务端认证身份
            # runtime_metadata.authenticated_account.username（user_identifier
            # 在 assistant 模式是 web:<sha256> 记忆 ID，不含业务工号），
            # 以及 user_identifier 本体/冒号尾段（兼容 app:android:xxx 形态）。
            from config.settings import settings

            allowed = settings.runtime_monitor_query_users_set
            identities = []
            user_identifier = str(getattr(context, "user_identifier", "") or "")
            if user_identifier:
                identities.append(user_identifier)
                identities.append(user_identifier.rsplit(":", 1)[-1])
            account = (getattr(context, "runtime_metadata", None) or {}).get(
                "authenticated_account"
            )
            if isinstance(account, dict):
                username = str(account.get("username") or "").strip()
                if username:
                    identities.append(username)
            if not allowed or not (set(identities) & allowed):
                return {
                    "status": "failed",
                    "success": False,
                    "data": {"has_anomalies": False},
                    "summary": "当前不是定时任务执行上下文，且当前用户不在运行监控查询白名单，不能查询运行异常",
                }

        task_id = str(scheduled_context.get("task_id")) if is_scheduled_run else "task_runtime_monitor"
        execution_id = scheduled_context.get("execution_id") if is_scheduled_run else None
        try:
            from app.scheduled_tasks.service import get_scheduled_task_service

            service = get_scheduled_task_service()
            execution_storage = service.execution_storage

            from app.tools.runtime_monitor import collector

            if not is_scheduled_run and not window_minutes:
                # 交互质询没有"上次成功执行"锚点，默认回看 12 小时。
                window_minutes = 720
            window = await collector.resolve_window(
                execution_storage,
                task_id=task_id,
                current_execution_id=str(execution_id) if execution_id else None,
                window_minutes=window_minutes,
            )
            since, until = window["start"], window["end"]

            task_failures = await collector.collect_scheduled_task_failures(
                execution_storage,
                since=since,
                until=until,
                exclude_task_id=task_id,
            )
            session_errors = await collector.collect_agent_session_errors(
                since=since, until=until
            )
            fetcher_failures = collector.collect_fetcher_failures(
                since=since, until=until
            )
            llm_failures = await collector.collect_llm_failures(since=since)
            baidu_quota = await collector.collect_baidu_traffic_quota()

            quota_warning = bool(
                baidu_quota.get("available") and baidu_quota.get("warning")
            )
            has_anomalies = any(
                section.get("count", 0) > 0
                for section in (
                    task_failures,
                    session_errors,
                    fetcher_failures,
                    llm_failures,
                )
            ) or quota_warning

            data = {
                "window": {
                    "start": since.isoformat(timespec="seconds"),
                    "end": until.isoformat(timespec="seconds"),
                    "source": window["source"],
                },
                "scheduled_task_failures": task_failures,
                "agent_session_errors": session_errors,
                "fetcher_failures": fetcher_failures,
                "llm_failures": llm_failures,
                "baidu_traffic_quota": baidu_quota,
                "has_anomalies": has_anomalies,
            }
            logger.info(
                "runtime_anomalies_queried",
                task_id=task_id,
                execution_id=execution_id,
                window_source=window["source"],
                has_anomalies=has_anomalies,
            )
            summary = (
                f"窗口 {data['window']['start']} ~ {data['window']['end']}："
                f"任务失败 {task_failures.get('count', 0)}，会话错误 "
                f"{session_errors.get('count', 0)}，抓取失败 "
                f"{fetcher_failures.get('count', 0)}，LLM 失败 "
                f"{llm_failures.get('count', 0)}"
                + ("，百度路况配额紧张" if quota_warning else "")
                + ("；存在异常" if has_anomalies else "；未发现异常")
            )
            return {
                "status": "success",
                "success": True,
                "data": data,
                "metadata": {
                    "tool_name": self.name,
                    "task_id": task_id,
                    "execution_id": execution_id,
                },
                "summary": summary,
            }
        except Exception as exc:  # noqa: BLE001 - 工具错误以结构化结果返回
            logger.error(
                "runtime_anomalies_query_failed",
                task_id=task_id,
                error=str(exc),
                exc_info=True,
            )
            return {
                "status": "failed",
                "success": False,
                "data": {"has_anomalies": False},
                "metadata": {"tool_name": self.name, "task_id": task_id},
                "summary": f"运行异常查询失败：{str(exc)[:120]}",
            }


query_runtime_anomalies_tool = QueryRuntimeAnomaliesTool()

"""广东例行工单审核成效确定性汇总（Web 助手插件 guangdong_ops_metrics）。

口径来源：
  - 审核批次事实：``scheduled_task_results.metrics.ops_audit_run_rules``；
  - 业务键明细：执行产物目录中的数据集与报告输入投影（可选，缺失时明示缺口）；
  - 独立应审分母：``guangdong_mart.mart_work_order_analysis``（同范围真实工单），
    仅用于覆盖率；分母缺失或为零时不计算覆盖率并说明原因。

真实数据模型与隔离：
  - ``scheduled_task_results`` 没有 project_id / owner_user_id 列，只有 task_id、
    session_id、status、completed_at、metrics 等；不得用模拟列冒充隔离。
  - 只接受广东两条例行审核任务 ID，并在取数前核实当前部署项目为 guangdong、
    两条任务已在 project.yaml scheduled_tasks 声明且运行时任务仍是启用公开入口的
    系统公共任务（owner_user_id/created_by 为 system，遵循既有公共任务可见规则）；
    缺少依据或任务被改为用户任务时直接返回 failed，不读取结果。
  - 读取结果时外连接 conversation_catalog 核实执行会话归属（scheduled task
    executor 按 task.owner_user_id 登记会话），仅接受 owner_user_id=system 的记录；
    未登记会话归属的记录按缺口排除。
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Mapping, Sequence, Tuple, TYPE_CHECKING

import structlog

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.tools.guangdong.query_result_status import sanitize_error_text
from app.tools.query.guangdong_audit_effectiveness.artifacts import load_batch_detail
from app.tools.query.guangdong_audit_effectiveness.core import (
    PROJECT_ID,
    ROUTINE_TASK_IDS,
    build_summary_payload,
    due_count_for_interval,
    filter_batches,
    required_due_intervals,
    select_valid_batches,
    summarize_effectiveness,
    validate_task_scope,
)

if TYPE_CHECKING:
    from app.agent.context import ExecutionContext

logger = structlog.get_logger()

TOOL_NAME = "query_guangdong_routine_audit_effectiveness"


class TaskScopeError(RuntimeError):
    """无法核实广东项目与系统公共审核任务范围时拒绝取数。"""


def _record_from_row(row: Any, session_owner_user_id: Any = None) -> Dict[str, Any]:
    """只映射 scheduled_task_results 的真实列，并附带 join 得到的会话归属。"""
    return {
        "execution_id": getattr(row, "execution_id", None),
        "task_id": getattr(row, "task_id", None),
        "status": getattr(row, "status", None),
        "started_at": getattr(row, "started_at", None),
        "completed_at": getattr(row, "completed_at", None),
        "metrics": getattr(row, "metrics", None) or {},
        "session_owner_user_id": session_owner_user_id,
    }


class QueryGuangdongAuditEffectivenessTool(LLMTool):
    """助手模式直查：广东例行工单审核成效累计/按月确定性汇总。"""

    def __init__(self) -> None:
        self.tool_name = TOOL_NAME
        function_schema = {
            "name": self.tool_name,
            "description": (
                "查询广东例行工单（常规站/组分站周审核）的审核成效确定性汇总："
                "审核工单数、疑似异常工单数、识别问题线索数、覆盖率（已审/同范围独立应审）。"
                "口径复用定时任务结果 metrics.ops_audit_run_rules：仅例行审核两线，"
                "排除失败执行、report_ready 非明确 true 的未就绪/缺字段执行、局部复查与自相矛盾的指标，"
                "按审核窗口取最后有效整批，被更晚完成且窗口完全包含它的整批覆盖的批次不重复计入；"
                "审核工单数即已出正式报告批次的工单数，未就绪或失败的批次不计入也不代表未审核。"
                "累计/按月按业务键"
                "（工单号）去重，问题线索用归并后 report_issue_count。"
                "支持审核窗口起始日期范围（start_date/end_date，YYYY-MM-DD）与"
                "granularity=cumulative（默认，区间累计）或 monthly（按月）。"
                "仅在广东部署项目、且两条例行审核任务核实为项目系统公共任务时取数；"
                "重叠窗口缺少明细、覆盖率分母缺失或为零等无法准确计算的情况会返回 "
                "partial 并明确列出缺口；零行返回 empty，零值返回 success。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {
                        "type": "string",
                        "description": "可选：审核窗口起始日期下界（YYYY-MM-DD，含当日，按 audit_window_start 日期过滤）",
                    },
                    "end_date": {
                        "type": "string",
                        "description": "可选：审核窗口起始日期上界（YYYY-MM-DD，含当日，按 audit_window_start 日期过滤）",
                    },
                    "granularity": {
                        "type": "string",
                        "enum": ["cumulative", "monthly"],
                        "description": "汇总粒度：cumulative 区间累计（默认）；monthly 按审核窗口起始月份分组",
                        "default": "cumulative",
                    },
                    "audit_line": {
                        "type": "string",
                        "enum": ["all", "regular", "sup"],
                        "description": "可选：审核线过滤，all=常规站+组分站（默认），regular=常规站，sup=组分站",
                        "default": "all",
                    },
                },
                "required": [],
            },
        }
        super().__init__(
            name=self.tool_name,
            description="查询广东例行工单审核成效确定性汇总（累计/按月/覆盖率/缺口）",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True,
        )
        self._registry_root_override: Optional[Path] = None

    # ------------------------------------------------------------ data loaders
    @staticmethod
    def _active_project_id() -> str:
        from config.settings import settings

        return str(settings.project_id or "").strip()

    @staticmethod
    def _load_project_declared_tasks() -> List[str]:
        from app.project_config.loader import load_project_context

        manifest = load_project_context(PROJECT_ID).manifest
        return list(manifest.scheduled_tasks or [])

    @staticmethod
    def _load_runtime_task_definitions() -> Dict[str, Any]:
        from app.scheduled_tasks.service import get_scheduled_task_service

        service = get_scheduled_task_service()
        return {task_id: service.get_task(task_id) for task_id in ROUTINE_TASK_IDS}

    async def _verify_task_scope(self) -> None:
        """核实广东部署项目与两条系统公共任务；依据不足时拒绝取数。"""
        project_id = self._active_project_id()
        if project_id != PROJECT_ID:
            raise TaskScopeError(
                f"当前部署项目为 {project_id or '未知'}，不是广东项目（{PROJECT_ID}），"
                "拒绝查询广东例行工单审核成效"
            )

        def _resolve() -> None:
            try:
                declared = self._load_project_declared_tasks()
            except Exception as exc:  # noqa: BLE001 - 无法核实项目声明即拒绝
                raise TaskScopeError(
                    f"无法读取广东项目 scheduled_tasks 声明（{type(exc).__name__}）"
                ) from exc
            try:
                tasks = self._load_runtime_task_definitions()
            except Exception as exc:  # noqa: BLE001 - 服务未初始化或存储不可用即拒绝
                raise TaskScopeError(
                    f"无法读取运行时任务定义核实系统公共任务（{type(exc).__name__}）"
                ) from exc
            errors = validate_task_scope(
                project_id=project_id,
                declared_task_ids=declared,
                tasks=tasks,
            )
            if errors:
                raise TaskScopeError("；".join(errors))

        await asyncio.to_thread(_resolve)

    async def _load_records(self) -> List[Dict[str, Any]]:
        """核实范围后读取两条广东系统任务的真实结果记录。"""
        await self._verify_task_scope()

        from sqlalchemy import select

        from app.conversations.models import ConversationCatalogDB
        from app.db.models.scheduled_task_result_db import ScheduledTaskResultDB
        from app.db.session_database import session_async_session

        async with session_async_session() as session:
            stmt = (
                select(
                    ScheduledTaskResultDB,
                    ConversationCatalogDB.owner_user_id,
                )
                .outerjoin(
                    ConversationCatalogDB,
                    ConversationCatalogDB.session_id
                    == ScheduledTaskResultDB.session_id,
                )
                .where(
                    ScheduledTaskResultDB.task_id.in_(list(ROUTINE_TASK_IDS))
                )
            )
            rows = (await session.execute(stmt)).all()
        return [
            _record_from_row(row[0], row[1])
            for row in rows
        ]

    def _registry_root(self) -> Path:
        if self._registry_root_override is not None:
            return self._registry_root_override
        from app.utils.path_config import get_data_registry

        return get_data_registry()

    async def _load_details(
        self, batches: Sequence[Mapping[str, Any]]
    ) -> Dict[str, Optional[Dict[str, Any]]]:
        if not batches:
            return {}
        root = self._registry_root()

        def _load(batch: Mapping[str, Any]):
            try:
                return load_batch_detail(
                    root, str(batch.get("task_id") or ""), str(batch.get("execution_id") or "")
                )
            except Exception as exc:  # noqa: BLE001 - 明细缺失走缺口，不阻断汇总
                logger.warning(
                    "guangdong_audit_effectiveness_detail_failed",
                    execution_id=batch.get("execution_id"),
                    error=str(exc),
                )
                return None

        semaphore = asyncio.Semaphore(8)

        async def _load_limited(batch: Mapping[str, Any]):
            async with semaphore:
                return await asyncio.to_thread(_load, batch)

        results = await asyncio.gather(*[
            _load_limited(batch) for batch in batches
        ])
        return {
            str(batch.get("execution_id")): detail
            for batch, detail in zip(batches, results)
        }

    def _query_due_totals(
        self, intervals: Sequence[Tuple[str, str, str]]
    ) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
        result: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        if not intervals:
            return result
        dsn = os.getenv("OPS_MART_DATABASE_URL", "").strip()
        if not dsn:
            reason = "独立应审分母数据源未配置（OPS_MART_DATABASE_URL 缺失）"
            return {interval: {"count": None, "reason": reason} for interval in intervals}
        try:
            import psycopg2

            conn = psycopg2.connect(dsn.replace("+asyncpg", ""), connect_timeout=15)
        except Exception as exc:  # noqa: BLE001
            reason = f"独立应审分母数据库连接失败（{type(exc).__name__}）"
            logger.warning("guangdong_audit_effectiveness_due_connect_failed", error=str(exc))
            return {interval: {"count": None, "reason": reason} for interval in intervals}
        try:
            for interval in intervals:
                line, start, end = interval
                try:
                    count = due_count_for_interval(conn, line, start, end)
                    result[interval] = {"count": count, "reason": None}
                except Exception as exc:  # noqa: BLE001
                    conn.rollback()
                    result[interval] = {
                        "count": None,
                        "reason": f"独立应审总量查询失败（{type(exc).__name__}）",
                    }
        finally:
            conn.close()
        return result

    async def _load_due_totals(
        self, intervals: Sequence[Tuple[str, str, str]]
    ) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
        if not intervals:
            return {}
        return await asyncio.to_thread(self._query_due_totals, list(intervals))

    # ------------------------------------------------------------ execute
    async def execute(
        self,
        context: Optional["ExecutionContext"] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        granularity: str = "cumulative",
        audit_line: str = "all",
        **_: Any,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        try:
            # 参数校验先于任何数据源访问：失败时明确表示未执行取数
            gran = str(granularity or "cumulative").strip().lower()
            if gran not in {"cumulative", "monthly"}:
                raise ValueError("granularity 只支持 cumulative 或 monthly")
            filter_batches(
                [], start_date=start_date, end_date=end_date, audit_line=audit_line,
            )
            records = await self._load_records()
            selection = select_valid_batches(records)
            selected = filter_batches(
                selection.get("batches") or [],
                start_date=start_date,
                end_date=end_date,
                audit_line=audit_line,
            )
            details = await self._load_details(selected)
            intervals = required_due_intervals(selected, gran)
            due_totals = await self._load_due_totals(intervals)
            summary = summarize_effectiveness(
                selection,
                details=details,
                due_totals=due_totals,
                start_date=start_date,
                end_date=end_date,
                granularity=gran,
                audit_line=audit_line,
            )
            payload = build_summary_payload(summary, tool_name=self.tool_name)
            logger.info(
                "guangdong_audit_effectiveness_query",
                status=payload["status"],
                rows=len(payload["data"]),
                gaps=len(payload["metadata"].get("gaps") or []),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            return payload
        except TaskScopeError as exc:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {
                    "tool_name": self.tool_name,
                    "error_type": "TaskScopeError",
                },
                "summary": f"无法核实广东系统公共审核任务范围：{exc}，本次未读取审核结果。",
            }
        except ValueError as exc:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.tool_name, "error_type": "ValueError"},
                "summary": f"参数校验失败：{exc}",
            }
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "guangdong_audit_effectiveness_failed",
                error=sanitize_error_text(exc),
                exc_info=True,
            )
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "metadata": {"tool_name": self.tool_name, "error_type": type(exc).__name__},
                "summary": (
                    f"查询失败：{sanitize_error_text(exc)}，"
                    "本次无法确认是否有匹配的审核批次。"
                ),
            }

"""Structured scheduled task result query tool for agents."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional

import structlog

from app.scheduled_tasks.service import get_scheduled_task_service
from app.tools.base import LLMTool, ToolCategory

logger = structlog.get_logger()

# 跨任务扫描（未限定 task_id）时结论正文与产物路径按整页返回会迅速占满上下文：
# 2026-12-16 一次未带 task_id 的 100 条查询即返回约 17 万字符，整轮 67 次迭代。
UNSCOPED_PAGE_SIZE_CAP = 20
# 紧凑模式只回可聚合字段：供求和、按批次去重、跨期对比时直接取 metrics。
COMPACT_FIELDS = (
    "execution_id",
    "task_id",
    "task_name",
    "status",
    "completed_at",
    "metrics",
)


def _parse_date(value: Optional[str]) -> Optional[datetime]:
    if not value or not str(value).strip():
        return None
    try:
        return datetime.fromisoformat(str(value).strip())
    except ValueError:
        return None


class QueryScheduledTaskResultsTool(LLMTool):
    """Query structured execution results (conclusions) of scheduled tasks."""

    def __init__(self):
        function_schema = {
            "name": "query_scheduled_task_results",
            "description": (
                "查询定时任务的结构化执行结论（存储于数据库）。每次执行一条记录，"
                "包含：结论时间、城市、站点、污染物、LLM 最终结论、关键事实发现、"
                "图片路径、报告文档路径、证据包路径、报告引用，以及 metrics"
                "（工具产出的可聚合指标，按工具名分组）。支持按任务、城市、站点、"
                "污染物、状态与时间范围过滤。\n"
                "取数方式：知道任务就传 task_id（任务清单用 manage_scheduled_tasks 的 list）；"
                "不带 task_id 是跨任务扫描全库，每页最多 20 条，只适合探查有哪些任务。\n"
                "汇总类问题（某周期共识别多少条问题、某任务成功几次、各批次对比）传 "
                "compact=true：每条只回时间、任务、状态与 metrics，直接对这些数求和或"
                "按批次去重；不要取回结论正文逐条数，也不要去读产物文件重新计算。"
                "结论正文里的数字是摘要口径，与 metrics 不是同一口径，汇总一律以 metrics 为准。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {
                        "type": "string",
                        "description": "可选：限定单个任务ID",
                    },
                    "city": {
                        "type": "string",
                        "description": "可选：按城市名称筛选",
                    },
                    "station_id": {
                        "type": "string",
                        "description": "可选：按站点ID筛选",
                    },
                    "pollutant": {
                        "type": "string",
                        "description": "可选：按污染物名称筛选（如 PM2.5、O3）",
                    },
                    "status": {
                        "type": "string",
                        "description": "可选：按执行状态筛选（success/failed/timeout）",
                    },
                    "start": {
                        "type": "string",
                        "description": "可选：结论时间起始，格式 YYYY-MM-DD 或 ISO 时间（含）",
                    },
                    "end": {
                        "type": "string",
                        "description": "可选：结论时间截止，格式 YYYY-MM-DD 或 ISO 时间（含）",
                    },
                    "compact": {
                        "type": "boolean",
                        "description": (
                            "可选，默认 false。汇总/计数/对比类问题传 true：每条只回"
                            "时间、任务、状态与 metrics，不回结论正文、findings 与产物路径"
                        ),
                        "default": False,
                    },
                    "page": {
                        "type": "integer",
                        "description": "页码，默认 1",
                        "default": 1,
                        "minimum": 1,
                    },
                    "page_size": {
                        "type": "integer",
                        "description": "每页数量，默认 20，最大 100",
                        "default": 20,
                        "minimum": 1,
                        "maximum": 100,
                    },
                },
                "required": [],
            },
        }
        super().__init__(
            name="query_scheduled_task_results",
            description="查询定时任务的结构化执行结论与可聚合指标（结论时间/城市/站点/污染物/结论/metrics）",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.1.0",
            requires_context=True,
        )

    async def execute(
        self,
        context=None,
        task_id: Optional[str] = None,
        city: Optional[str] = None,
        station_id: Optional[str] = None,
        pollutant: Optional[str] = None,
        status: Optional[str] = None,
        start: Optional[str] = None,
        end: Optional[str] = None,
        compact: bool = False,
        page: int = 1,
        page_size: int = 20,
        **kwargs,
    ) -> Dict[str, Any]:
        try:
            service = get_scheduled_task_service()
        except RuntimeError:
            return {
                "status": "failed",
                "success": False,
                "data": {"results": [], "count": 0},
                "summary": "定时任务服务未初始化",
            }

        task_filter = (task_id or "").strip() or None
        compact = bool(compact)
        page = max(int(page or 1), 1)
        try:
            page_size = min(max(int(page_size or 20), 1), 100)
        except (TypeError, ValueError):
            page_size = 20
        requested_page_size = page_size
        # 跨任务扫描按页返回结论正文会撑爆上下文；收敛页大小并在 summary 说明，
        # 定位到任务后再按 task_id 取全量。
        if task_filter is None and not compact:
            page_size = min(page_size, UNSCOPED_PAGE_SIZE_CAP)

        try:
            records, total = service.list_task_results(
                task_id=task_filter,
                city=(city or None),
                station_id=(station_id or None),
                pollutant=(pollutant or None),
                status=(status or None),
                started_after=_parse_date(start),
                started_before=_parse_date(end),
                page=page,
                page_size=page_size,
            )
        except Exception as exc:  # noqa: BLE001 - 工具错误要以结构化结果返回
            logger.error(
                "scheduled_task_results_query_failed",
                error=str(exc),
                exc_info=True,
            )
            return {
                "status": "failed",
                "success": False,
                "data": {"results": [], "count": 0},
                "summary": f"执行结论查询失败：{str(exc)[:120]}",
            }

        results = []
        for record in records:
            item = record.model_dump(mode="json")
            if compact:
                item = {key: item.get(key) for key in COMPACT_FIELDS}
            else:
                item.pop("extra", None)
            results.append(item)

        notes = []
        if compact:
            without_metrics = sum(1 for item in results if not item.get("metrics"))
            if results and without_metrics == len(results):
                notes.append(
                    "本页记录均无结构化指标（该任务未声明 metrics）；"
                    "需要结论正文请去掉 compact 再查"
                )
        if task_filter is None:
            notes.append(
                "本次为跨任务查询（未限定 task_id）"
                + (f"，每页已按上限 {page_size} 条返回" if page_size < requested_page_size else "")
                + "；定位到任务后请带 task_id 再查，汇总类问题用 compact=true"
            )

        summary = (
            f"查询到 {len(results)} 条执行结论（共 {total} 条，第 {page} 页）。"
            + ("紧凑模式：仅含时间、任务、状态与 metrics。" if compact else
               "字段包含结论时间、城市、站点、污染物、结论文本、metrics、图片、文档与证据包路径。")
            + "".join(f"{note}。" for note in notes)
        )
        return {
            "status": "success",
            "success": True,
            "data": {
                "results": results,
                "count": len(results),
                "total": total,
                "page": page,
                "page_size": page_size,
            },
            "metadata": {
                "schema_version": "v1.1",
                "tool_name": self.name,
            },
            "summary": summary,
        }


query_scheduled_task_results_tool = QueryScheduledTaskResultsTool()

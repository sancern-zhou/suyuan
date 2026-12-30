"""Agent command tool for the Jiangsu smart-event workspace.

In the event review workbench this tool only reads the current event. Outside
that mode it also emits legacy event-center commands and resolves matching
event and task identifiers. It never changes event data.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from app.services.jiangsu_smart_event import AI_EVENT_TYPES, JiangsuSmartEventService
from app.tools.base import LLMTool, ToolCategory
from app.tools.jiangsu.demo_freeze import demo_freeze_active, demo_freeze_window

if TYPE_CHECKING:
    from app.agent.context.execution_context import ExecutionContext


WORKBENCH_MODE = "jiangsu_smart_event_chat"
CURRENT_EVENT_QUERY = "query_current_event"

COMMANDS = {
    CURRENT_EVENT_QUERY,
    "workbench_view",
    "show_event_list",
    "filter_event_list",
    "open_event_detail",
    "focus_evidence",
    "compare_events",
    "open_task",
    "show_operation_history",
}

FILTER_FIELDS = (
    "start_time", "end_time", "station", "status", "event_type", "event_types", "level", "keyword"
)

EXTERNAL_ENVIRONMENT_EVENT_TYPES = (
    "疑似雾炮喷淋",
    "疑似人员进入采样区干扰操作",
    "疑似外界环境影响",
)

EVENT_SUMMARY_FIELDS = (
    "event_id",
    "event_name",
    "initial_event_name",
    "site_name",
    "site_id",
    "event_status",
    "ai_event_type",
    "ai_suggested_level",
    "latest_occurrence_time",
    "event_start_time",
    "alarm_content",
    "primary_clue_tag",
    "source_alarm_rule_type",
)

# 列表摘要与详情返回的线索文本上限：线索标签文本已含设备、报警内容与阈值。
MAX_LIST_CLUE_TEXTS = 20
MAX_DETAIL_CLUE_TEXTS = 40


def _clue_texts(event: dict[str, Any], cap: int) -> list[str]:
    tags = [tag for tag in event.get("clue_tags", []) or [] if isinstance(tag, dict)]
    return [
        str(tag.get("tag_display_text") or tag.get("tag_name") or tag.get("tag_id") or "").strip()
        for tag in tags[:cap]
    ]


def _event_detail(event: dict[str, Any], work_order_fields: dict[str, Any] | None = None) -> dict[str, Any]:
    fields = work_order_fields if isinstance(work_order_fields, dict) else {}
    return {
        "event_id": event.get("event_id"),
        "event_name": event.get("event_name") or event.get("initial_event_name"),
        "site_name": event.get("site_name"),
        "site_id": event.get("site_id"),
        "event_status": event.get("event_status"),
        "event_start_time": event.get("event_start_time"),
        "event_end_time": event.get("event_end_time"),
        "latest_occurrence_time": event.get("latest_occurrence_time"),
        "alarm_content": event.get("alarm_content"),
        "primary_clue_tag": event.get("primary_clue_tag"),
        "source_alarm_rule_type": event.get("source_alarm_rule_type"),
        "ai_event_type": event.get("ai_event_type"),
        "ai_suggested_level": event.get("ai_suggested_level"),
        "ai_data_impact": event.get("ai_data_impact"),
        "platform_order_code": event.get("platform_order_code"),
        "platform_order_type": fields.get("platform_order_type") or event.get("platform_order_type"),
        "platform_order_type_label": fields.get("platform_order_type_label"),
        "clue_texts": _clue_texts(event, MAX_DETAIL_CLUE_TEXTS),
    }


def _operation_records(event: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "operation_id": record.get("operation_id"),
            "action": record.get("action"),
            "summary": record.get("summary"),
            "actor": (record.get("actor") or {}).get("username"),
            "created_at": record.get("created_at"),
            "details": record.get("details") or {},
        }
        for record in (event.get("operation_records") or [])
        if isinstance(record, dict)
    ]


def _first_value(filters: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = filters.get(key)
        text = str(value).strip() if value is not None else ""
        if text:
            return text
    return None


def _normalize_filters(filters: dict[str, Any]) -> dict[str, Any]:
    """Merge user-habit filter slots into the list query contract."""
    keyword_parts = [
        _first_value(filters, "keyword", "query"),
        _first_value(filters, "station", "station_name", "site_name", "station_code"),
    ]
    normalized = {
        "start_time": _first_value(filters, "start_time", "startTime", "from"),
        "end_time": _first_value(filters, "end_time", "endTime", "to"),
        "status": _first_value(filters, "status", "event_status"),
        "event_type": _first_value(filters, "event_type", "ai_event_type", "type"),
        "level": _first_value(filters, "level", "ai_suggested_level", "severity"),
        "keyword": " ".join(part for part in keyword_parts if part) or None,
    }
    event_types = filters.get("event_types")
    if isinstance(event_types, list):
        normalized["event_types"] = [
            str(item).strip() for item in event_types if str(item).strip()
        ]
    return {key: value for key, value in normalized.items() if value}


async def workbench_view(context, nodes, note, window):
    """Legacy entry: delegate to the shared workbench view implementation.

    The generic view command now belongs to the shared layer
    (``app.tools.workbench.view_tool``) so every scenario uses the same
    validation, receipt and expiry rules.  Kept as a function for older callers
    and for the event workspace's ``command=workbench_view`` compatibility.
    """
    from app.tools.workbench.view_tool import prepare_view_command

    return await prepare_view_command(context, nodes, note, window)


class JiangsuSmartEventWorkspaceTool(LLMTool):
    def __init__(self) -> None:
        super().__init__(
            name="jiangsu_smart_event_workspace",
            description="只读查询江苏智能事件。事件复核工作台仅查询当前事件（含工单信息、待派发工单、工单流转记录）；其他入口兼容事件中心导航命令。",
            category=ToolCategory.QUERY,
            requires_context=True,
            function_schema={
                "name": "jiangsu_smart_event_workspace",
                "description": (
                    "事件复核工作台仅用 query_current_event 读取当前 work_item 的原始告警、线索、工单信息、"
                    "待派发工单草稿、工单流转记录和处置记录，无需传 event_id，不切换页面。"
                    "调整当前视图请调用独立的 workbench_view 工具，"
                    "研判结论和证据目录请用 jiangsu_fetch_event_judgment。"
                    "修改待派发工单草稿请用 jiangsu_update_smart_event_dispatch_draft（不提交派单）。"
                    "其他入口可用 show_event_list / filter_event_list 按 filters 找事件，使用返回的 event_id "
                    "打开详情、聚焦证据、对比事件、查看处置历史或定位关联任务，无需向用户索要 ID。"
                    "事件摘要及详情含原始报警 alarm_content 和逐条线索 clue_texts；"
                    "show_operation_history 同时返回处置记录 operation_records。此工具不修改事件或确认处置。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "nodes": {"type": "array", "maxItems": 2, "items": {"type": "string"},
                                  "description": "仅 command=workbench_view（旧入口）使用：要定位的时间线节点编号，一至两个；编号取本轮 work_item.view.nodes 每行第一个 \" | \" 之前的部分（每行格式为 id | 时间戳 | 标题），不要传整行或标题。事件复核工作台请改用 workbench_view 工具。"},
                        "window": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2,
                                   "description": "视图起止时间戳（毫秒）"},
                        "note": {"type": "string", "maxLength": 500, "description": "待人核对的意见或补充请求"},
                        "command": {
                            "type": "string",
                            "enum": sorted(COMMANDS),
                            "description": "事件复核工作台只支持 query_current_event；其余为旧入口展示命令。",
                        },
                        "event_id": {"type": "string", "description": "事件 ID（来自本工具 events 返回，不让用户提供）"},
                        "event_ids": {"type": "array", "items": {"type": "string"}, "description": "对比事件 ID 列表（来自本工具 events 返回）"},
                        "task_id": {"type": "string", "description": "任务卡片 ID 或调度任务 ID（来自本工具返回，不让用户提供）"},
                        "focus": {"type": "string", "description": "证据焦点，例如 alarm、timeline、impact"},
                        "filters": {
                            "type": "object",
                            "description": "事件列表筛选条件，字段：start_time、end_time（ISO 时间）、"
                            "station（站点名称）、status（事件状态）、event_type（AI最终研判类型）、"
                            "event_types（多个AI最终研判类型）、"
                            "level（等级）、keyword（关键词）。event_type 必须严格使用以下标准值："
                            + "、".join(AI_EVENT_TYPES)
                            + "。雾炮、喷淋、人员进入采样区等是原始线索，不是 event_type。"
                            "「疑似外界环境影响」指真实外界环境污染过程（超限或与周边站点同步升高），"
                            "「疑似雾炮喷淋」「疑似人员进入采样区干扰操作」指人为干扰，三类不可混用。"
                            "用户说“外界环境识别结果”时，应查询外界环境相关的三个标准类型："
                            "疑似雾炮喷淋、疑似人员进入采样区干扰操作、疑似外界环境影响；"
                            "此时使用 event_types 一次传入这三个值，不要只选其中一个。"
                            "不要自行省略“疑似”，也不要把未完成 AI 研判的事件当作已识别结果。",
                            "properties": {
                                **{
                                    field: {
                                        "type": "string",
                                        **({"enum": list(AI_EVENT_TYPES)} if field == "event_type" else {}),
                                    }
                                    for field in FILTER_FIELDS if field != "event_types"
                                },
                                "event_types": {
                                    "type": "array",
                                    "items": {"type": "string", "enum": list(AI_EVENT_TYPES)},
                                    "uniqueItems": True,
                                },
                            },
                        },
                    },
                    "required": ["command"],
                },
            },
        )

    async def _query_events(self, normalized: dict[str, Any]) -> dict[str, Any]:
        if demo_freeze_active():
            start_at, end_at = demo_freeze_window()
        else:
            end_at = datetime.now().astimezone()
            start_at = end_at - timedelta(days=7)
        service = JiangsuSmartEventService()
        query_args = {
            "start_time": normalized.get("start_time") or start_at.isoformat(),
            "end_time": normalized.get("end_time") or end_at.isoformat(),
            "status": normalized.get("status"),
            "keyword": normalized.get("keyword"),
            "level": normalized.get("level"),
            "limit": 20,
            "page": 1,
            "summary": True,
            "refresh": False,
        }
        event_types = normalized.get("event_types") or [normalized.get("event_type")]
        event_types = [item for item in event_types if item]
        payloads = await asyncio.gather(*(
            service.list_events(**query_args, event_type=event_type)
            for event_type in (event_types or [None])
        ))
        payload = payloads[0]
        if len(payloads) > 1:
            merged = {
                str(event.get("event_id")): event
                for item in payloads
                for event in item.get("events", [])
                if isinstance(event, dict) and event.get("event_id")
            }
            payload = {
                "events": sorted(
                    merged.values(),
                    key=lambda item: item.get("latest_occurrence_time") or item.get("event_start_time") or "",
                    reverse=True,
                )[:20],
                "total": sum(int(item.get("total") or 0) for item in payloads),
            }
        events = []
        for value_dict in payload.get("events", []):
            if not isinstance(value_dict, dict):
                continue
            projected = {key: value for key, value in value_dict.items() if key in EVENT_SUMMARY_FIELDS}
            projected["clue_texts"] = _clue_texts(value_dict, MAX_LIST_CLUE_TEXTS)
            events.append(projected)
        return {
            "events": events,
            "total": payload.get("total", len(events)),
            "filters": normalized,
        }

    async def _query_current_event(
        self, context: ExecutionContext, requested_id: str | None,
    ) -> dict[str, Any]:
        item = context.runtime_metadata.get("work_item")
        event_id = str(item.get("subject_id") or "").strip() if isinstance(item, dict) else ""
        if not event_id:
            return {"status": "failed", "success": False, "data": None,
                    "summary": "本轮未绑定当前事件，未执行查询。请从事件复核详情发起协作。"}
        if str(requested_id or "").strip() not in ("", event_id):
            return {"status": "failed", "success": False, "data": None,
                    "summary": f"只允许查询当前事件 {event_id}。请省略 event_id 后调用 query_current_event。"}
        event = await JiangsuSmartEventService().get_event(event_id)
        if event is None:
            return {"status": "failed", "success": False, "data": None, "summary": f"未找到当前事件 {event_id}。"}
        review = None
        review_id = str(event.get("review_id") or "").strip()
        if review_id:
            from app.services.jiangsu_smart_event_workbench import WORKBENCH_REVIEW_COLUMNS
            from app.services.task_review import load_reviews

            records_by_id = await asyncio.to_thread(
                load_reviews, [review_id], columns=WORKBENCH_REVIEW_COLUMNS
            )
            review = records_by_id.get(review_id)
        from app.services.jiangsu_smart_event_workbench import (
            work_order_view,
            workbench_event_fields,
        )
        from app.services.jiangsu_station_assignee import suggested_assignee_for

        suggested = await suggested_assignee_for(event.get("site_id"))
        order_fields = workbench_event_fields(event, review, suggested_assignee=suggested)
        work_order = work_order_view(event, review, suggested_assignee=suggested)
        records = _operation_records(event)
        history = f"共 {len(records)} 条处置记录" if records else "暂无处置记录"
        return {
            "status": "success",
            "success": True,
            "data": {
                "event": _event_detail(event, order_fields),
                "operation_records": records,
                "work_order": work_order,
            },
            "metadata": {"event_id": event_id, "operation_record_count": len(records)},
            "summary": (
                f"已查询当前事件 {event_id} 的原始告警和线索（最多 {MAX_DETAIL_CLUE_TEXTS} 条），"
                f"并读取左侧工单信息与流转记录（{history}）。"
            ),
        }

    async def execute(
        self,
        command_or_context: str | ExecutionContext | None = None,
        /,
        event_id: str | None = None,
        event_ids: list[str] | None = None,
        task_id: str | None = None,
        focus: str | None = None,
        filters: dict[str, Any] | None = None,
        context: ExecutionContext | None = None, nodes=None, note=None, window=None,
        *,
        command: str | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        # The adapter injects its context positionally so a tool argument named
        # context cannot replace it. Older direct callers can pass command positionally.
        if isinstance(command_or_context, str):
            command = command_or_context if command is None else command
        elif command_or_context is not None:
            context = command_or_context
        command = str(command or "").strip()
        if getattr(context, "runtime_mode", None) == WORKBENCH_MODE:
            if command == CURRENT_EVENT_QUERY:
                return await self._query_current_event(context, event_id)
            return {
                "status": "failed",
                "success": False,
                "summary": "事件复核工作台仅支持 query_current_event 查询当前事件。"
                           "调整当前视图请调用独立的 workbench_view 工具。",
            }
        if command == CURRENT_EVENT_QUERY:
            return {
                "status": "failed",
                "success": False,
                "summary": "query_current_event 仅用于事件复核工作台。后台研判任务读当前事件请直接读本轮"
                           "证据包导读（read_file digest 页与增量简报）；查同站历史事件可用"
                           " show_event_list / filter_event_list。",
            }
        if command == "workbench_view":
            return await workbench_view(context, nodes, note, window)
        if command not in COMMANDS:
            return {"status": "failed", "success": False, "summary": f"不支持的事件工作区命令：{command}"}
        if command == "open_event_detail" and not str(event_id or "").strip():
            return {"status": "failed", "success": False, "summary": "打开事件详情需要 event_id。"}
        if command in {"focus_evidence", "show_operation_history"} and not str(event_id or "").strip():
            return {"status": "failed", "success": False, "summary": f"{command} 需要 event_id。"}
        if command == "compare_events" and len([item for item in (event_ids or []) if str(item).strip()]) < 2:
            return {"status": "failed", "success": False, "summary": "事件对比至少需要两个 event_ids。"}
        if command == "open_task" and not str(task_id or "").strip() and not str(event_id or "").strip():
            return {"status": "failed", "success": False, "summary": "打开任务工作区需要 task_id 或 event_id。"}

        normalized = _normalize_filters(filters or {})
        summary_text = "已调度江苏智能事件工作区展示。"
        data: dict[str, Any] = {}

        if command in {"show_event_list", "filter_event_list"}:
            query = await self._query_events(normalized)
            data["events"] = query["events"]
            data["total"] = query["total"]
            data["filters"] = query["filters"]
            summary_text = (
                f"已在智能事件中心打开事件列表（共 {query['total']} 条）。"
                "events 返回了事件摘要及 event_id，后续 open_event_detail / focus_evidence / "
                "compare_events / show_operation_history / open_task 请使用这些 event_id。"
            )
        elif command == "open_task" and not str(task_id or "").strip():
            tasks = JiangsuSmartEventService().list_tasks(event_id=str(event_id).strip(), limit=5)
            if not tasks:
                return {"status": "failed", "success": False, "summary": "该事件暂无关联任务卡片。"}
            task_id = str(tasks[0].get("task_id") or "").strip()
            data["tasks"] = [
                {key: task.get(key) for key in ("task_id", "scheduled_task_id", "title", "status", "event_id") if task.get(key) is not None}
                for task in tasks
            ]
            summary_text = "已打开事件关联的任务卡片，tasks 返回了 task_id。"
        elif command == "open_event_detail":
            event = await JiangsuSmartEventService().get_event(str(event_id).strip())
            if event is None:
                return {"status": "failed", "success": False, "summary": f"未找到事件 {event_id}。"}
            data["event"] = _event_detail(event)
            summary_text = (
                f"已打开事件 {event_id} 详情。event.alarm_content 与 event.clue_texts 是原始报警内容与逐条线索文本"
                "（含报警设备、报警文本与阈值），可直接引用回答；超过上限的线索以面板展示为准。"
            )
        elif command == "show_operation_history":
            event = await JiangsuSmartEventService().get_event(str(event_id).strip())
            if event is None:
                return {"status": "failed", "success": False, "summary": f"未找到事件 {event_id}。"}
            data["operation_records"] = _operation_records(event)
            data["event_status"] = event.get("event_status")
            if data["operation_records"]:
                summary_text = (
                    f"事件 {event_id}（当前状态：{data['event_status']}）共 {len(data['operation_records'])} 条处置记录，"
                    "operation_records 返回了每条记录的动作、摘要、操作人和时间，可在回答中据此汇总研判、派单与反馈进展。"
                )
            else:
                summary_text = f"事件 {event_id}（当前状态：{data['event_status']}）暂无处置记录。"

        payload = {
            "type": command,
            "event_id": str(event_id).strip() if event_id else None,
            "event_ids": [str(item).strip() for item in (event_ids or []) if str(item).strip()],
            "task_id": str(task_id).strip() if task_id else None,
            "focus": str(focus).strip() if focus else None,
            "filters": normalized,
        }
        data["ui_command"] = {key: value for key, value in payload.items() if value not in (None, [], {})}
        return {
            "status": "success",
            "success": True,
            "data": data,
            "summary": summary_text,
        }

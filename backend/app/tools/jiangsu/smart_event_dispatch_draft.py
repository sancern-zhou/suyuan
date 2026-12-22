"""修改江苏智能事件待派发工单草稿的协作工具（不提交派单）。

只允许在当前智能事件研判工作台对话中、针对当前工作项、且事件尚未派发时使用。
修改保存为事件上的草稿覆盖字段，队列与详情读取的 ``dispatch_draft`` 同步变化；
正式派单、创建平台工单仍由人工在工作台点击「提交派单」完成。
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.tools.base import LLMTool, ToolCategory

WORKBENCH_MODE = "jiangsu_smart_event_chat"
FIELD_LABELS = {
    "order_type": "报警类型",
    "urgency_type": "紧急程度",
    "issued_types": "下发方式",
    "assignee": "指派人员",
    "title": "工单标题",
    "description": "工单内容",
}
ERROR_MESSAGES = {
    "smart_event_already_dispatched": "该事件已派单，待派发工单已锁定，不能修改已提交的派单信息。",
    "smart_event_dispatch_not_allowed": "当前事件状态不允许修改待派发工单（仅待复核或已反馈状态可修改）。",
    "smart_event_dispatch_type_not_allowed": "当前事件类型不生成待派发工单，不能修改。",
    "smart_event_archived": "该事件已归档，不能修改待派发工单。",
}


def _failed(reason: str) -> dict[str, Any]:
    return {"status": "failed", "success": False, "data": None, "summary": reason}


def _actor_of(metadata: dict[str, Any]) -> dict[str, Any] | None:
    user_id = str(metadata.get("authenticated_user_id") or "").strip()
    account = metadata.get("authenticated_account")
    account = account if isinstance(account, dict) else {}
    username = str(
        account.get("username") or account.get("display_name") or account.get("name") or user_id or ""
    ).strip()
    if not user_id and not username:
        return None
    return {key: value for key, value in (("user_id", user_id), ("username", username)) if value}


def _workbench_binding():
    from app.project_config.loader import load_project_context
    from config.settings import settings

    bindings = load_project_context(settings.project_id).manifest.backend.admin_workbench_modes
    return bindings.get(WORKBENCH_MODE)


async def _review_context(work_item: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
    """返回当前审核记录与页面版本是否已落后。"""
    review_id = str(work_item.get("review_id") or "").strip()
    if not review_id:
        return None, False
    from app.services.jiangsu_smart_event_workbench import WORKBENCH_REVIEW_COLUMNS
    from app.services.task_review import load_reviews

    records = await asyncio.to_thread(load_reviews, [review_id], columns=WORKBENCH_REVIEW_COLUMNS)
    record = records.get(review_id)
    if record is None:
        return None, False
    current_version = record.get("version")
    try:
        current_int = int(current_version)
    except (TypeError, ValueError):
        current_int = None
    page_version = work_item.get("review_version")
    page_int = page_version if isinstance(page_version, int) and not isinstance(page_version, bool) else None
    view = work_item.get("view") if isinstance(work_item.get("view"), dict) else {}
    parts = str(view.get("version") or "").split(":")
    view_review_id = parts[0] if len(parts) == 3 else ""
    view_version = int(parts[1]) if len(parts) == 3 and parts[1].isdigit() else None
    stale = False
    if current_int is not None:
        if page_int is not None and page_int != current_int:
            stale = True
        if view_version is not None and view_version != current_int:
            stale = True
    if view_review_id and str(record.get("review_id") or "") != view_review_id:
        stale = True
    return record, stale


class JiangsuUpdateSmartEventDispatchDraftTool(LLMTool):
    wants_context = True

    def __init__(self) -> None:
        super().__init__(
            name="jiangsu_update_smart_event_dispatch_draft",
            description=(
                "修改当前智能事件的待派发工单草稿（报警类型、紧急程度、下发方式、指派人员、工单标题、工单内容）。"
                "只保存草稿，不提交派单、不创建平台工单；正式派单仍需人工在工作台确认提交。"
            ),
            category=ToolCategory.PLANNING,
            function_schema={
                "name": "jiangsu_update_smart_event_dispatch_draft",
                "description": (
                    "用户要求修改当前事件的待派发工单标题、内容、报警类型、紧急程度、下发方式或指派人员时调用。"
                    "只允许修改当前工作项对应、尚未派发的待派发工单草稿；修改保存后页面左侧待派发工单与"
                    "队列派单表单预填同步更新，未提到的字段保持不变。"
                    "工单内容须写成一段面向现场运维的文字，说明现象、影响和可能的原因（或排查方向），只概括关键现象，不逐条罗列全部信息，控制在 120 字以内，简练不啰嗦。"
                    "不得用本工具提交派单、创建平台工单或修改已派发/已归档事件；正式派单由人工在工作台完成。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "order_type": {
                            "type": "string",
                            "description": (
                                "报警类型：PersonIntrusion（人员入侵报警）、FogCannon（雾炮喷淋报警）、"
                                "InstrumentFault（仪器故障报警）；也可传对应中文名。"
                            ),
                        },
                        "urgency_type": {
                            "type": "string",
                            "description": "紧急程度：Normal（一般）、Middle（中等）、Urgent（紧急）；也可传对应中文名。",
                        },
                        "issued_types": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "maxItems": 3,
                            "description": "下发方式列表，至少一项：App（App 推送）、SMS（短信）、Mail（邮件）；也可传对应中文名。",
                        },
                        "assignee": {
                            "type": "string",
                            "description": "指派人员姓名或岗位，最多 120 字。",
                        },
                        "title": {
                            "type": "string",
                            "description": "工单标题，最多 240 字。",
                        },
                        "description": {
                            "type": "string",
                            "maxLength": 120,
                            "description": (
                                "工单内容：一段面向现场运维人员的连续文字（不分点、不用 Markdown），"
                                "简明说明现象（站点、时间、监测项或设备及异常表现）、影响（受影响指标、时段与"
                                "数据有效性）和可能的原因或排查方向（证据不足时说明需现场核实，不得编造）；"
                                "只概括关键现象，不逐条罗列全部信息，控制在 120 字以内，简练不啰嗦。"
                            ),
                        },
                    },
                    "required": [],
                },
            },
        )

    async def execute(
        self,
        context=None,
        order_type: str | None = None,
        urgency_type: str | None = None,
        issued_types: list[str] | None = None,
        assignee: str | None = None,
        title: str | None = None,
        description: str | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        metadata = getattr(context, "runtime_metadata", {}) or {}
        if metadata.get("scheduled_task") or metadata.get("agent_depth"):
            return _failed("只能在智能事件工作台对话中修改待派发工单草稿。")
        mode = str(getattr(context, "runtime_mode", "") or metadata.get("mode") or "").strip()
        if mode != WORKBENCH_MODE:
            return _failed("只能在智能事件研判工作台对话中修改待派发工单草稿。")
        work_item = metadata.get("work_item")
        if not isinstance(work_item, dict):
            return _failed("需要从智能事件工作台的当前事件发起对话后才能修改待派发工单。")
        subject = str(work_item.get("subject_id") or "").strip()
        if not subject:
            return _failed("当前对话未绑定事件，不能修改待派发工单。")
        try:
            binding = _workbench_binding()
        except Exception:
            binding = None
        if (
            binding is None
            or work_item.get("workbench_id") != binding.workbench_id
            or work_item.get("kind") != binding.kind
        ):
            return _failed("当前对话未绑定智能事件研判工作台，不能修改待派发工单。")

        patch: dict[str, Any] = {}
        for key, value in (
            ("order_type", order_type),
            ("urgency_type", urgency_type),
            ("issued_types", issued_types),
            ("assignee", assignee),
            ("title", title),
            ("description", description),
        ):
            if value is not None:
                patch[key] = value
        if not patch:
            return _failed(
                "至少提供一项要修改的待派发工单内容（报警类型、紧急程度、下发方式、指派人员、工单标题、工单内容）。"
            )

        review, stale = await _review_context(work_item)
        if stale:
            return _failed("当前页面审核版本已落后于最新审核记录，请刷新工作台后再修改待派发工单草稿。")

        from app.services.jiangsu_smart_event import JiangsuSmartEventService
        from app.services.jiangsu_smart_event_workbench import dispatch_draft, work_order_view
        from app.services.jiangsu_station_assignee import suggested_assignee_for

        service = JiangsuSmartEventService()
        try:
            event = await asyncio.to_thread(
                service.update_dispatch_draft, subject, patch, actor=_actor_of(metadata)
            )
        except KeyError:
            return _failed(f"未找到当前事件 {subject}。")
        except ValueError as exc:
            reason = str(exc).strip() or "修改待派发工单失败。"
            return _failed(ERROR_MESSAGES.get(reason, reason))

        suggested = await suggested_assignee_for(event.get("site_id"))
        draft = dispatch_draft(event, review, suggested_assignee=suggested)
        order_view = work_order_view(event, review, suggested_assignee=suggested)
        changed_labels = "、".join(
            FIELD_LABELS[key] for key in FIELD_LABELS if key in patch
        )
        summary = (
            f"已保存待派发工单草稿修改（{changed_labels}）；尚未提交派单，"
            "请人工在工作台核对后点击提交派单。"
        )
        command = {"type": "workbench_refresh", "subject": subject}
        return {
            "status": "success",
            "success": True,
            "data": {
                "event_id": subject,
                "dispatch_draft": draft,
                "work_order": order_view,
                "updated_fields": list(patch),
                "ui_command": command,
            },
            "ui_command": command,
            "metadata": {"event_id": subject, "persisted": True},
            "summary": summary,
        }

"""Compact judgment submission for the Jiangsu work-order event task."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import Field, model_validator

from app.scheduled_tasks.models.event import TaskEvent
from app.scheduled_tasks.models.execution import ExecutionStatus
from app.services import jiangsu_work_order_review as orders, task_review
from app.services.jiangsu_smart_event_judgment import SMART_EVENT_SUBMIT_TOOL
from app.services.jiangsu_work_order_review_workbench import (
    EVENT_TYPE, FEEDBACK_SCOPE, SUBMISSION_CHECK_NAME, SUBMIT_TOOL, TASK_ID, TIMELINE_TITLE,
    current_review, feedback_rerun_active, load_event_evidence, persist_workbench_review,
    review_id_for, work_order_lock,
)
from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.utils.path_config import format_agent_path

NODE_LABELS = {
    "fault": "故障开始", "created": "创建工单", "fix_start": "运维填报开始",
    "fix_end": "运维填报结束", "recovered": "数据恢复", "retest": "运维审核", "closed": "省中心审核",
}
CHINA_TZ = timezone(timedelta(hours=8))
# 走紧凑提交的定时任务及其提交工具：智能事件研判与故障工单审核。
COMPACT_SUBMIT_TOOLS = frozenset({SUBMIT_TOOL, SMART_EVENT_SUBMIT_TOOL})


class TimelineNote(task_review.ReviewModel):
    stage: Literal["fault", "created", "fix_start", "fix_end", "recovered", "retest", "closed"]
    at: datetime = Field(description="平台流转节点照录原时刻，故障开始和数据恢复取监测证据时刻")
    text: str = Field(min_length=1, max_length=320)


class HourImpact(task_review.ReviewModel):
    pollutant: str = Field(min_length=1, max_length=20, description="一项只写一个污染物，如 PM2.5、NO2")
    decision: Literal["keep", "partial_exclude", "exclude", "missing_no_delete", "not_applicable", "needs_evidence"]
    basis: str = Field(min_length=1, max_length=320)
    start: datetime | None = None
    end: datetime | None = None
    boundary_sources: list[str] = Field(default_factory=list, max_length=8)
    reasonableness_status: Literal["pass", "uncertain", "fail"] | None = None
    reasonableness_basis: str | None = Field(default=None, max_length=260)

    @model_validator(mode="after")
    def validate_hours(self):
        from app.tools.jiangsu.review_evidence import POLLUTANT_ROW_KEYS

        if self.pollutant not in POLLUTANT_ROW_KEYS:
            raise ValueError("每项小时处置只填写一个标准污染物编码，例如 PM2.5、NO2")
        if self.boundary_sources and any(not source.strip() for source in self.boundary_sources):
            raise ValueError("边界来源不能包含空白条目")
        impact = task_review.DataImpact.model_validate(self.model_dump())
        if impact.start and impact.end:
            if impact.start >= impact.end:
                raise ValueError("小时区间采用左闭右开，结束整点必须晚于开始整点")
            if any(value.astimezone(CHINA_TZ).minute or value.second or value.microsecond
                   for value in (impact.start, impact.end)):
                raise ValueError("小时区间的 start/end 必须为整点，5 分钟异常不能直接取整作为边界")
        return self


class WorkOrderJudgment(task_review.ReviewModel):
    decision: Literal["approve", "reject", "needs_evidence"] = Field(
        description="审核建议：approve 建议通过；reject 建议退回（不通过）；needs_evidence 现有证据不足以判断，需要人工补证。"
    )
    key_reason: str = Field(min_length=1, max_length=400, description="一两句说明建议的关键依据或缺口")
    timeline: list[TimelineNote] = Field(max_length=32, description="只写有证据支持的节点，一节点一条解读")
    data_impact: list[HourImpact] = Field(max_length=32, description="逐污染物填写小时处置，无影响可为空")


def _local_time(value: datetime) -> datetime:
    return (value.replace(tzinfo=CHINA_TZ) if value.tzinfo is None else value.astimezone(CHINA_TZ))


def _parse_platform_time(value) -> datetime | None:
    if not value:
        return None
    try:
        return _local_time(datetime.fromisoformat(str(value)))
    except ValueError:
        return None


def _platform_times(detail: dict) -> dict[str, list[datetime]]:
    order = {**(detail.get("order") or {}), **(detail.get("wo") or {})}
    return {
        "created": [parsed] if (parsed := _parse_platform_time(order.get("createTime"))) else [],
        "closed": [parsed] if (parsed := _parse_platform_time(order.get("finishTime"))) else [],
        "fix_start": _detail_times(detail, "FaultProcess", "故障处理", ("processSdtTime",)),
        "fix_end": _detail_times(detail, "FaultProcess", "故障处理", ("processEdtTime", "processTimeStr")),
        "retest": _detail_times(detail, "FaultReview", "运维单位复核", ("processTimeStr",)),
    }


def _detail_times(detail: dict, step: str, step_name: str, keys: tuple[str, ...]) -> list[datetime]:
    return [
        parsed for row in detail.get("details") or []
        if isinstance(row, dict) and (row.get("processStep") == step or row.get("processStepName") == step_name)
        for key in keys if (parsed := _parse_platform_time(row.get(key))) is not None
    ]


def _timeline_fields(notes: list[TimelineNote], detail: dict) -> list[dict]:
    platform_times = _platform_times(detail)
    fields = {}
    for note in sorted(notes, key=lambda item: _local_time(item.at)):
        when = _local_time(note.at)
        label = NODE_LABELS[note.stage]
        if note.stage in platform_times:
            matches = [record for record in platform_times[note.stage]
                       if abs((when - record).total_seconds()) < 1]
            if not matches:
                raise ValueError(f"{label}的时刻必须对应工单原始流转记录，没有该记录时省略此节点")
            when = matches[0]
        key = f"event_{note.stage}@{when.isoformat(timespec='seconds')}"
        if key in fields:
            raise ValueError(f"{label}在 {when:%Y-%m-%d %H:%M:%S} 重复，只保留一条解读")
        fields[key] = {"key": key, "label": label, "value": note.text}
    return list(fields.values())


def _execution_event(context) -> TaskEvent:
    from app.scheduled_tasks import get_scheduled_task_service

    source = getattr(context, "scheduled_task_context", None) or {}
    if source.get("task_id") != TASK_ID or not source.get("execution_id"):
        raise ValueError("此工具仅用于故障工单审核事件任务")
    service = get_scheduled_task_service()
    execution = service.get_execution(source["execution_id"])
    if (not execution or execution.status != ExecutionStatus.RUNNING or execution.task_id != TASK_ID
            or execution.session_id != getattr(context, "session_id", None) or not execution.event_id
            or execution.event_type != EVENT_TYPE or execution.trigger_type != "event"):
        raise ValueError("没有匹配的故障工单审核执行上下文")
    # The initial claim becomes running before task execution, its execution_id is filled after the agent returns.
    claim = service.claim_storage.get(TASK_ID, execution.event_id)
    if not claim or claim.status != "running":
        raise ValueError("未找到此执行对应的工单审核事件")
    event = TaskEvent.model_validate(claim.event_snapshot)
    for field in ("work_order_code", "sop_id"):
        if execution.event_attributes.get(field) != event.attributes.get(field):
            raise ValueError("执行属性与事件快照不一致")
    if event.event_id != execution.event_id:
        raise ValueError("执行与取证事件不一致")
    return event


def _persist_judgment(judgment: WorkOrderJudgment, context) -> dict:
    event = _execution_event(context)
    path, evidence = load_event_evidence(event)
    code = event.attributes["work_order_code"]
    sop = event.attributes["sop_id"]
    fields = _timeline_fields(judgment.timeline, evidence["detail"])
    sections = [{"title": "审核对象", "fields": [
        {"key": "work_order_no", "label": "工单号", "value": code},
        {"key": "sop_id", "label": "审核 SOP", "value": sop},
    ]}]
    if fields:
        sections.append({"title": TIMELINE_TITLE, "fields": fields})
    station = evidence.get("station") or {}
    device = evidence.get("device") or {}
    # The source platform uses both a display code and unique code. The chart consumes the display code.
    impacts = []
    for impact in judgment.data_impact:
        payload = impact.model_dump()
        for key in ("start", "end"):
            if payload[key] is not None:
                payload[key] = payload[key].astimezone(CHINA_TZ)
        impacts.append(task_review.DataImpact(
            **payload, station_code=station.get("site_id") or station.get("station_code"),
            device_id=device.get("device_id"),
        ).model_dump(mode="json"))
    submission = {
        "subject_id": code, "event_id": event.event_id, "category": "工单审核",
        "title": str(evidence.get("title") or "故障工单审核")[:240],
        "summary": judgment.key_reason, "comment": judgment.key_reason, "decision": judgment.decision,
        "review_basis": [sop], "sections": sections, "data_impact": impacts,
        "checks": [{"name": SUBMISSION_CHECK_NAME, "status": "pass", "scope": "supporting",
                    "basis": "系统已核对本次提交的工单身份和结构化字段。"}],
        "evidence": [{"label": "本轮取证快照", "path": format_agent_path(path)}],
    }
    orders.validate_removal_declaration_consistency(submission, work_order=evidence["detail"])
    source = dict(context.scheduled_task_context)
    with work_order_lock(code):
        entry = orders.get_order_entry(code)
        current = current_review(entry)
        continuity = event.payload.get("continuity_context") or {}
        if continuity.get("reason") == "review_reject":
            human = (current or {}).get("human_decision") or {}
            if (not current or current.get("review_id") != continuity.get("review_id")
                    or review_id_for(code, current["task_id"]) != current.get("review_id")):
                raise ValueError("本次反馈关联的研判已被替换，请核对工作台当前版本")
            if current.get("execution_id") != source["execution_id"]:
                if (current.get("status") != "rejected" or human.get("scope") != FEEDBACK_SCOPE
                        or human.get("rerun_event_id") != event.event_id
                        or current.get("version") != continuity.get("review_version")):
                    raise ValueError("此反馈已由更新的研判处理，请核对工作台当前版本")
            source.update(task_id=current["task_id"], task_name=current.get("task_name") or source["task_name"])
        elif current and current.get("execution_id") != source["execution_id"] and feedback_rerun_active(current):
            raise ValueError("此工单已有人工反馈的增量研判，等待其完成后再取证")
        return persist_workbench_review(submission, source)


class SubmitFaultWorkOrderReviewTool(LLMTool):
    # 定时任务执行器的结果契约闸门据此识别"业务交付工具"：
    # 声明了 result_requirements 的任务必须成功调用过此类工具才算完成。
    expects_submission = True

    def __init__(self):
        description = "提交本轮故障工单的工作台研判。只填审核建议、关键原因、事件节点解读及小时处置。"
        super().__init__(
            name=SUBMIT_TOOL, description=description, category=ToolCategory.TASK_MANAGEMENT,
            requires_context=True, function_schema={"name": SUBMIT_TOOL, "description": description,
                                                    "parameters": WorkOrderJudgment.model_json_schema()},
        )

    async def execute(self, context=None, data_context_manager=None, **kwargs):
        try:
            judgment = WorkOrderJudgment.model_validate(kwargs)
            record = await asyncio.to_thread(_persist_judgment, judgment, context)
        except (KeyError, OSError, ValueError) as exc:
            return {"success": False, "status": "failed", "summary": str(exc)}
        return {
            "success": True, "status": record["status"], "summary": "已保存工单研判，等待人工反馈。",
            "metadata": {"generator": self.name},
            "data": {"review_id": record["review_id"], "version": record["version"]},
            "ui_command": {"type": "open_work_order_review", "working_order_code": record["subject_id"]},
        }


def work_order_agent_factory(factory):
    """Restrict compact-submit tasks to their own submission tool.

    引擎会给每个定时任务自动追加通用 ``submit_task_review``；注册表里出现任一紧凑提交
    工具时，说明本次运行属于紧凑提交任务，通用工具从本轮注册表里摘掉。
    """
    def create_agent(**kwargs):
        registry = kwargs.get("tool_registry")
        if registry and COMPACT_SUBMIT_TOOLS & registry.keys():
            kwargs["tool_registry"] = {name: tool for name, tool in registry.items()
                                       if name != "submit_task_review"}
        return factory(**kwargs)

    return create_agent

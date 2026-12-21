"""Compact judgment submission for the Jiangsu smart-event AI task.

模型只判断事实，建议等级、AI 建议、标题与详情区块由系统推导（见
``jiangsu_smart_event_judgment``）。事件编号取自可信执行上下文，模型不传。
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Literal

import structlog
from pydantic import Field, model_validator

from app.scheduled_tasks.models.event import TaskEvent
from app.scheduled_tasks.models.execution import ExecutionStatus
from app.services import jiangsu_smart_event_judgment as rules
from app.services import jiangsu_smart_event_presence as presence
from app.services import task_review
from app.services.jiangsu_smart_event import (
    SMART_EVENT_EVENT_TYPE, SMART_EVENT_TASK_ID, JiangsuSmartEventService, _card_accepts_execution,
)
from app.tools.base.tool_interface import LLMTool, ToolCategory

logger = structlog.get_logger()

SUBMIT_TOOL = rules.SMART_EVENT_SUBMIT_TOOL
DECISION_LABELS = {"needs_action": "建议处置", "approve": "建议通过", "needs_evidence": "需人工补证"}
ANALYSIS_HINT = "、".join(key for key, _ in rules.ANALYSIS_KEYS)


class Narrative(task_review.ReviewModel):
    onset: datetime | None = Field(
        default=None, description="异常开始：本站小时数据首个明显偏离背景水平的整点，本地时间；判定不了不填")
    recovered: datetime | None = Field(
        default=None, description="数据恢复：指标回到事件前水平的整点，本地时间；截至证据末尾仍未恢复不填")
    onset_note: str = Field(default="", max_length=120, description="异常开始的解读，写事实与依据；没有更具体的事实时留空")
    recovered_note: str = Field(default="", max_length=120, description="数据恢复的解读，写事实与依据；没有更具体的事实时留空")
    alarm: str = Field(min_length=1, max_length=300, description="告警与数据：各条线索告警与数据异常是否对得上、有无缺报或误报")
    cause: str = Field(min_length=1, max_length=400, description="成因判断：最可能的原因及关键依据，一两句话")
    impact: str = Field(min_length=1, max_length=300, description="数据影响：受影响污染物与时段，是否波及区域")


class Analysis(task_review.ReviewModel):
    station_series_analysis: str = Field(min_length=1, max_length=400, description="本站时序：异常起止、污染物与量级")
    regional_comparison_analysis: str = Field(min_length=1, max_length=400, description="区域背景：与同区邻站的逐小时对比结论")
    data_impact_assessment: str = Field(min_length=1, max_length=400, description="数据影响判断：受影响污染物、时段与程度")
    logic_direction_check: str = Field(min_length=1, max_length=400, description="事件与数据变化方向是否一致")


class Check(task_review.ReviewModel):
    name: str = Field(min_length=1, max_length=20, description="核验点名称，如仪器状态、区域对比")
    basis: str = Field(min_length=1, max_length=200, description="一句话写核验到的事实与判断，不复述结论")
    missing_evidence: list[str] = Field(
        default_factory=list, max_length=3, description="本项未能核验的原因，即证据缺口；没有则留空")


class OnsiteRebuttal(task_review.ReviewModel):
    category: Literal["non_maintenance", "non_presence", "time_mismatch", "interference", "other"]
    source: Literal["door", "video", "compliance"]
    record_id: str = Field(min_length=1, max_length=100)
    start: datetime
    end: datetime
    direction: str = Field(min_length=1, max_length=200)


class SmartEventJudgment(task_review.ReviewModel):
    event_type: rules.EventType = Field(description="研判得到的事件类型，取事件类型字典中的固定值")
    data_impact: rules.DataImpact = Field(description="监测数据是否受损；无法确认时填待确认并说明缺口")
    compliance_explanation_result: rules.ComplianceResult = Field(
        description="合规记录对相关事实的解释程度；报备存在本身不代表解释成立")
    residual_risk: bool | None = Field(
        default=None, description="无数据影响时必填：是否仍存在未消除的设备、环境或行为风险（有为 P2，无为 P3）")
    evidence_insufficient_reason: str | None = Field(
        default=None, max_length=200, description="数据影响为待确认或事件类型待定时必填：缺哪项关键证据")
    summary: str = Field(
        min_length=1, max_length=300, description="一句话结论：研判结论 + 数据影响 + 核心原因，供列表与首屏阅读")
    advice: str = Field(
        min_length=1, max_length=600,
        description="人工复核建议，一段话写研判结果、处置意见和核心依据，不预判系统等级")
    work_order_content: str = Field(
        min_length=1, max_length=120,
        description=(
            "待派发工单的工单内容：一段面向现场运维人员的连续文字（不分点、不用 Markdown），"
            "写明现象、影响和可能的原因或排查方向（证据不足时说明需现场核实，不得编造）；"
            "只概括关键现象，不逐条罗列全部信息，全文不超过 120 字"))
    narrative: Narrative = Field(description="事件脉络：把研判过程挂到事件链的节点上")
    analysis: Analysis | None = Field(
        default=None, description="有数据影响时必填的四段分析；无数据影响时不填，核验过程写进 checks")
    checks: list[Check] = Field(min_length=1, max_length=12, description="核验记录：每项一句话事实与判断")
    actions: list[str] = Field(default_factory=list, max_length=5, description="给人的处置建议，不写约束性声明")
    history_comparison: str | None = Field(default=None, max_length=300, description="与历史案例的对照结论；没有就不填")
    same_cause: Literal["true", "false", "待确认"] | None = Field(
        default=None, description="仅增量研判填写：新增线索与上一轮事件是否同一原因")
    continuity_basis: str | None = Field(default=None, max_length=300, description="仅增量研判填写：同因、不同原因或无法确认的依据")
    onsite_om_note: str | None = Field(
        default=None, max_length=200,
        description="在场与运维工单核验的补充说明；仅作说明，不作为结构化反证的替代")
    rebuttals: list["OnsiteRebuttal"] = Field(
        default_factory=list, max_length=5,
        description="当轮结构化反证；只引用证据包里有唯一编号且时间可核对的记录。证据不足或不可核实时走待定人工补证")

    @model_validator(mode="after")
    def validate_combination(self):
        if self.data_impact == "无数据影响" and self.residual_risk is None:
            raise ValueError(
                "无数据影响时必须填写 residual_risk：是否仍存在未消除的设备、环境或行为风险（有为 P2，无为 P3）")
        if self.data_impact == "有数据影响" and self.analysis is None:
            raise ValueError(f"有数据影响时必须填写 analysis，包含 {ANALYSIS_HINT}")
        if rules.needs_insufficient_reason(self.event_type, self.data_impact) and not (self.evidence_insufficient_reason or "").strip():
            raise ValueError(
                f"事件类型为「{self.event_type}」或数据影响为待定时，必须填写 evidence_insufficient_reason，说明缺哪项关键证据")
        return self


def _execution_event(context) -> tuple[TaskEvent, object]:
    """核对可信执行上下文，返回本轮事件快照与执行记录。"""
    from app.scheduled_tasks import get_scheduled_task_service

    source = getattr(context, "scheduled_task_context", None) or {}
    if source.get("task_id") != SMART_EVENT_TASK_ID or not source.get("execution_id") or not getattr(context, "session_id", None):
        raise ValueError("此工具仅用于智能事件 AI 研判事件任务")
    service = get_scheduled_task_service()
    execution = service.get_execution(source["execution_id"])
    if (not execution or execution.status != ExecutionStatus.RUNNING or execution.task_id != SMART_EVENT_TASK_ID
            or execution.session_id != getattr(context, "session_id", None) or not execution.event_id
            or execution.event_type != SMART_EVENT_EVENT_TYPE or execution.trigger_type != "event"):
        raise ValueError("没有匹配的智能事件研判执行上下文")
    # 执行中的研判在 Agent 返回后才回填 execution_id，此处按 running 的认领取事件快照。
    claim = service.claim_storage.get(SMART_EVENT_TASK_ID, execution.event_id)
    if not claim or claim.status != "running":
        raise ValueError("未找到此执行对应的智能事件研判卡")
    event = TaskEvent.model_validate(claim.event_snapshot)
    for field in ("smart_event_id", "smart_event_task_id", "smart_event_dispatch_token"):
        if execution.event_attributes.get(field) != event.attributes.get(field):
            raise ValueError("执行属性与事件快照不一致")
    if event.event_id != execution.event_id:
        raise ValueError("执行与研判事件不一致")
    return event, execution


def _round_problems(judgment: SmartEventJudgment, smart_event: dict, continuity: dict | None) -> list[str]:
    """依赖事件上下文的校验：脉络时刻落在事件自然日内，增量轮给出连续性判断。"""
    problems = []
    stamp = smart_event.get("event_start_time") or smart_event.get("created_at")
    try:
        day = rules.local_time(datetime.fromisoformat(str(stamp).replace("Z", "+00:00")))
    except ValueError:
        return ["事件上下文缺少有效的事件发生时间，无法核对事件自然日"]
    onset, recovered = judgment.narrative.onset, judgment.narrative.recovered
    for name, when in (("onset", onset), ("recovered", recovered)):
        if when is None:
            continue
        local = rules.local_time(when)
        if local.minute or local.second or local.microsecond:
            problems.append(f"narrative.{name} 必须取整到小时，当前为 {when.isoformat()}")
        elif day is not None and local.date() != day.date():
            problems.append(f"narrative.{name} 必须落在事件自然日 {day.date().isoformat()} 内，当前为 {when.isoformat()}")
    if onset is not None and recovered is not None and rules.local_time(recovered) <= rules.local_time(onset):
        problems.append("narrative.recovered 必须晚于 narrative.onset；数据未恢复时不要填 recovered")
    if continuity and continuity.get("mode") == "incremental":
        if judgment.same_cause is None or not judgment.continuity_basis:
            problems.append("增量研判必须填写 same_cause 与 continuity_basis，判断新增线索与上一轮是否同一原因")
    return problems


def _onsite_review_problem(payload: dict, judgment: SmartEventJudgment) -> str | None:
    """核对锁定证据包与结构化反证；不可读时明确要求重取证或人工补证。"""
    if judgment.event_type in rules.PENDING_EVENT_TYPES and not judgment.rebuttals:
        return None  # 缺口由模型组合校验强制填写，交人工补证。
    path = payload.get("evidence_package_path")
    if not path:
        return "缺少当轮证据包，无法验证 rebuttals。" if judgment.rebuttals else None
    try:
        alignment = presence.load_alignment(str(path))
    except (OSError, ValueError, TypeError) as exc:
        logger.warning("smart_event_onsite_review_unavailable", path=str(path), error=str(exc))
        return ("本轮锁定的在场与工单证据包不可读取，无法完成提交复核。请先重取本轮证据；"
                "仍不可用时选择待定结论并提交人工补证，onsite_om_note 可补充说明。")
    if alignment is None and judgment.rebuttals:
        return "本轮证据缺少线索时刻，无法验证 rebuttals。"
    invalid = [index for index, item in enumerate(judgment.rebuttals)
               if not presence.validate_rebuttal(alignment, item)]
    if invalid:
        return (f"rebuttals[{invalid[0]}] 未通过当轮证据核对：类别、唯一记录引用及适用时段必须匹配本轮证据包，"
                "并填写该证据如何改变处置方向。请修正引用；证据不足或无法核实时清空 rebuttals，"
                "以「数据异常待研判」和 evidence_insufficient_reason 提交人工补证。")
    return presence.review_problem(
        alignment, event_type=judgment.event_type,
        compliance=judgment.compliance_explanation_result, rebuttals=judgment.rebuttals)


def _build_submission(judgment: SmartEventJudgment, *, event_id: str, execution_event_id: str, site_name: str,
                      continuity: dict | None) -> tuple[dict, str, str, list[str]]:
    level, level_basis = rules.derive_level(
        judgment.event_type, judgment.data_impact, judgment.compliance_explanation_result, judgment.residual_risk)
    ignored = []
    if level == "待确认":
        level_basis = f"{level_basis}：{judgment.evidence_insufficient_reason}"
    elif judgment.evidence_insufficient_reason:
        ignored.append("evidence_insufficient_reason")
    analysis = judgment.analysis.model_dump() if judgment.analysis else None
    if analysis is not None and judgment.data_impact != "有数据影响":
        ignored.append("analysis")
        analysis = None
    incremental = bool(continuity) and continuity.get("mode") == "incremental"
    same_cause, continuity_basis = judgment.same_cause, judgment.continuity_basis
    if not incremental and (same_cause is not None or continuity_basis):
        ignored.extend(key for key, value in (("same_cause", same_cause), ("continuity_basis", continuity_basis)) if value)
        same_cause, continuity_basis = None, None

    sections = [
        rules.conclusion_section(judgment.event_type, judgment.data_impact, level,
                                 judgment.compliance_explanation_result, level_basis),
        rules.narrative_section(
            onset=judgment.narrative.onset, recovered=judgment.narrative.recovered,
            onset_note=judgment.narrative.onset_note, recovered_note=judgment.narrative.recovered_note,
            alarm=judgment.narrative.alarm, cause=judgment.narrative.cause, impact=judgment.narrative.impact),
        rules.work_order_section(judgment.work_order_content),
    ]
    if analysis is not None:
        sections.append(rules.analysis_section(analysis))
    if judgment.history_comparison:
        sections.append(rules.history_section(judgment.history_comparison))
    if incremental:
        sections.append(rules.continuity_section(same_cause, continuity_basis or ""))
    submission = {
        "subject_id": event_id,
        "event_id": execution_event_id,
        "category": rules.CATEGORY,
        "title": f"{site_name}{judgment.event_type}（{judgment.data_impact}）",
        "summary": judgment.summary,
        "comment": judgment.advice,
        "decision": rules.LEVEL_DECISIONS[level],
        "sections": sections,
        # 智能事件只研判事件类型、原因与数据影响，不输出剔除时间段。
        "checks": [{
            "name": check.name,
            "status": "uncertain" if check.missing_evidence else "pass",
            "basis": check.basis,
            "missing_evidence": check.missing_evidence,
        } for check in judgment.checks]
        # 说明与结构化反证分开保存，便于人工复核，不参与反证放行判断。
        + ([{"name": presence.NOTE_CHECK_NAME, "status": "uncertain",
             "basis": judgment.onsite_om_note.strip(), "missing_evidence": []}]
           if (judgment.onsite_om_note or "").strip() else [])
        + ([{"name": "在场反证", "status": "uncertain",
             "basis": "；".join(
                 f"{item.category}｜{item.source}:{item.record_id}｜{item.start.isoformat()}—{item.end.isoformat()}｜{item.direction}"
                 for item in judgment.rebuttals), "missing_evidence": []}]
           if judgment.rebuttals else []),
        "actions": judgment.actions,
    }
    return submission, level, level_basis, ignored


def _persist_judgment(judgment: SmartEventJudgment, context) -> dict:
    event, execution = _execution_event(context)
    attributes = event.attributes
    payload = event.payload if isinstance(event.payload, dict) else {}
    smart_event = payload.get("smart_event") if isinstance(payload.get("smart_event"), dict) else {}
    event_id = attributes.get("smart_event_id")
    if (not event_id or event.event_id != event_id or smart_event.get("event_id") != event_id
            or payload.get("evidence_event_id") != event_id):
        raise ValueError("事件上下文不一致：任务携带的事件编号与本次研判事件不符，请停止并报告")
    # 与结果回写同一口径：被更新的一次派发取代的执行，结果不再保存为当前版本。
    service = JiangsuSmartEventService()
    store = service._load_store(event_ids={event_id})
    current = service._stored_event(store, event_id)
    card = next((item for item in store.get("tasks", [])
                 if item.get("task_id") == attributes.get("smart_event_task_id")), None)
    if (current is None or current.get("archived") or current.get("event_status") == "已归档"
            or card is None or card.get("event_id") != event_id or card.get("status") != "执行中"
            or not attributes.get("smart_event_dispatch_token")
            or not _card_accepts_execution(card, attributes, getattr(execution, "started_at", None))):
        raise ValueError("本轮研判已取消、归档或被更新的一次派发取代，结果不再保存")
    continuity = payload.get("continuity_context") or None
    problems = _round_problems(judgment, smart_event, continuity)
    if problems:
        raise ValueError("；".join(problems))
    onsite_problem = _onsite_review_problem(payload, judgment)
    if onsite_problem:
        raise ValueError(onsite_problem)
    submission, level, level_basis, ignored = _build_submission(
        judgment, event_id=event_id, execution_event_id=event.event_id,
        site_name=str(attributes.get("site_name") or smart_event.get("site_name") or ""), continuity=continuity)
    task_source = context.scheduled_task_context
    source = {**task_source, "review_subject_bound": True,
              "expected_subject_id": event_id, "allow_archived_review_reopen": False,
              # 紧凑提交自带完整契约；任务定义里残留的通用字段要求（如证据标签）不再适用，
              # 只保留项目可配置的事件类型字典校验。
              "result_requirements": [rule for rule in task_source.get("result_requirements") or []
                                      if rule.get("field") == "sections.event_type"]}
    with _trusted_submission(event_id):
        record = task_review.submit_review(submission, source)
    return {"record": record, "level": level, "level_basis": level_basis, "ignored": ignored}


# 受信提交标记：提交校验据此放行本工具生成的智能事件结果，其余途径（通用提交工具）一律拒绝。
_compact_subject: ContextVar[str | None] = ContextVar("smart_event_compact_subject", default=None)


@contextmanager
def _trusted_submission(subject_id: str):
    token = _compact_subject.set(subject_id)
    try:
        yield
    finally:
        _compact_subject.reset(token)


def is_smart_event_compact_submission(record: dict) -> bool:
    """仅在本工具为同一事件落库期间为真。"""
    subject = record.get("subject_id")
    return bool(subject) and _compact_subject.get() == subject


class SubmitSmartEventJudgmentTool(LLMTool):
    # 定时任务执行器的结果契约闸门据此识别"业务交付工具"：
    # 声明了 result_requirements 的任务必须成功调用过此类工具才算完成。
    expects_submission = True

    def __init__(self):
        description = "提交本轮智能事件研判结论。只填判断出的事实与解读；建议等级、AI 建议与标题由系统推导。"
        super().__init__(
            name=SUBMIT_TOOL, description=description, category=ToolCategory.TASK_MANAGEMENT,
            requires_context=True, function_schema={"name": SUBMIT_TOOL, "description": description,
                                                    "parameters": SmartEventJudgment.model_json_schema()},
        )

    async def execute(self, context=None, data_context_manager=None, **kwargs):
        try:
            judgment = SmartEventJudgment.model_validate(kwargs)
            result = await asyncio.to_thread(_persist_judgment, judgment, context)
        except ValueError as exc:
            return {"success": False, "status": "failed", "summary": _error_text(exc)}
        record = result["record"]
        return {
            "success": True, "status": record["status"],
            "summary": (
                f"已提交人工审核：{judgment.event_type}，{judgment.data_impact}，"
                f"建议 {result['level']}（{DECISION_LABELS[rules.LEVEL_DECISIONS[result['level']]]}）。"),
            "metadata": {"generator": self.name},
            "data": {
                "review_id": record["review_id"], "version": record["version"],
                "suggested_level": result["level"], "level_basis": result["level_basis"],
                "ignored": result["ignored"],
            },
        }


def _error_text(exc: ValueError) -> str:
    """校验错误压成一行，模型下一步就能改对。"""
    from pydantic import ValidationError

    if isinstance(exc, ValidationError):
        return "；".join(
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}" for item in exc.errors())
    return str(exc)

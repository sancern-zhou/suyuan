"""Compact judgment submission for the Jiangsu smart-event AI task.

模型只判断事实，建议等级、标题与详情区块由系统推导（见
``jiangsu_smart_event_judgment``）。事件编号取自可信执行上下文，模型不传。
"""
from __future__ import annotations

import asyncio
import re
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timedelta
from types import UnionType
from typing import Annotated, Literal, Union, get_args, get_origin

import structlog
from annotated_types import MaxLen
from pydantic import BaseModel, Field, ValidationError, model_validator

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
ANALYSIS_HINT = "、".join(key for key, _ in rules.ANALYSIS_KEYS)


class Narrative(task_review.ReviewModel):
    onset: datetime | None = Field(
        default=None,
        description="异常开始：本站小时数据首个明显偏离背景水平的整点，本地时间；判定不了不填（填到非整点时系统向下取整到小时）")
    recovered: datetime | None = Field(
        default=None,
        description="数据恢复：本站监测指标回到事件前水平的整点，本地时间，不能用维修完成时间代替。通常限事件当天，跟踪事件可跨日至证据检查时间与跟踪起点后7天中较早者。未证实恢复不填，非整点向下取整到小时。")
    onset_note: str = Field(default="", max_length=120, description="异常开始的解读，写事实与依据；没有更具体的事实时留空")
    recovered_note: str = Field(default="", max_length=120, description="数据恢复的解读，写事实与依据；没有更具体的事实时留空")
    alarm: str = Field(min_length=1, max_length=300, description="告警与数据：各条线索告警与数据异常是否对得上、有无缺报或误报")
    cause: str = Field(
        min_length=1, max_length=150,
        description="成因判断：一两句话写最可能的原因与关键依据，不逐条罗列证据、不复述结论；运维人员只看要点")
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


class SmartEventJudgment(task_review.ReviewModel):
    fault_relations: dict[str, Literal["同一故障", "不同故障", "待核实"]] = Field(
        default_factory=dict, description="仅对本轮反馈的 APP 故障工单逐单判断与本事件的关系，键为工单号。")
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
        min_length=1, max_length=300,
        description="人工复核建议：两三句话写研判结果、处置方向与最关键依据，不复述过程、不逐条展开，不预判系统等级")
    work_order_content: str = Field(
        min_length=1, max_length=120,
        description=(
            "待派发工单的工单内容：一段面向现场运维人员的连续文字（不分点、不用 Markdown），"
            "写明现象、影响和可能的原因或排查方向（证据不足时说明需现场核实，不得编造）；"
            "只概括关键现象，不逐条罗列全部信息，全文不超过 120 字（按字符计，标点也算），建议写到 100 字以内"))
    narrative: Narrative = Field(description="事件脉络：把研判过程挂到事件链的节点上")
    analysis: Analysis | None = Field(
        default=None, description="有数据影响时必填的四段分析；无数据影响时不填，核验过程写进 checks")
    checks: list[Check] = Field(min_length=1, max_length=12, description="核验记录：每项一句话事实与判断")
    actions: list[Annotated[str, MaxLen(80)]] = Field(
        default_factory=list, max_length=5,
        description="给人的处置建议：每条一句话、不超过 80 字，至多 5 条，不写约束性声明")
    history_comparison: str | None = Field(default=None, max_length=300, description="与历史案例的对照结论；没有就不填")
    same_cause: Literal["true", "false", "待确认"] | None = Field(
        default=None, description="仅增量研判填写：新增线索与上一轮事件是否同一原因")
    continuity_basis: str | None = Field(default=None, max_length=300, description="仅增量研判填写：同因、不同原因或无法确认的依据")
    onsite_om_note: str | None = Field(
        default=None, max_length=200,
        description="说明在场、作业与异常的关系，区分已知事实和未核实原因")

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
    """依赖事件上下文的校验：跟踪事件允许恢复时间跨日，增量轮给出连续性判断。"""
    problems = []
    stamp = smart_event.get("event_start_time") or smart_event.get("created_at")
    try:
        day = rules.local_time(datetime.fromisoformat(str(stamp).replace("Z", "+00:00")))
    except ValueError:
        return ["事件上下文缺少有效的事件发生时间，无法核对事件自然日"]
    onset, recovered = judgment.narrative.onset, judgment.narrative.recovered
    recovery_limit = None
    if smart_event.get("tracking_since") and smart_event.get("evidence_checked_at"):
        try:
            anchor = rules.local_time(datetime.fromisoformat(smart_event["tracking_since"]))
            checked = rules.local_time(datetime.fromisoformat(smart_event["evidence_checked_at"]))
            recovery_limit = min(checked, anchor + timedelta(days=7))
        except (ValueError, TypeError):
            pass  # 无可靠跟踪窗口，仍按事件自然日校验。
    for name, when in (("onset", onset), ("recovered", recovered)):
        if name == "recovered" and when and recovery_limit and day.date() < rules.local_time(when).date():
            if rules.local_time(when) > recovery_limit:
                problems.append(f"narrative.recovered 超出跟踪证据截止时间 {recovery_limit.isoformat()}")
            continue
        if when is not None and day is not None and rules.local_time(when).date() != day.date():
            problems.append(f"narrative.{name} 必须落在事件自然日 {day.date().isoformat()} 内，当前为 {when.isoformat()}")
    if onset is not None and recovered is not None and rules.local_time(recovered) <= rules.local_time(onset):
        problems.append("narrative.recovered 必须晚于 narrative.onset；数据未恢复时不要填 recovered")
    if continuity and continuity.get("mode") == "incremental":
        if judgment.same_cause is None or not judgment.continuity_basis:
            problems.append("增量研判必须填写 same_cause 与 continuity_basis，判断新增线索与上一轮是否同一原因")
    return problems


def normalize_narrative_times(judgment: SmartEventJudgment) -> tuple[SmartEventJudgment, list[str]]:
    """脉络时刻取整到小时是无歧义的格式要求：由代码归一化并回执告知，不占模型的纠错轮次。

    2026-12-26 实测：模型照抄线索时刻 ``02:45:06`` 被拒后工具即停，一次研判因此没有交付。
    """
    notes = []
    for name in ("onset", "recovered"):
        when = getattr(judgment.narrative, name)
        if when is not None and (when.minute or when.second or when.microsecond):
            floored = when.replace(minute=0, second=0, microsecond=0)
            setattr(judgment.narrative, name, floored)
            notes.append(f"narrative.{name} 已由系统取整到小时：{when.isoformat()} → {floored.isoformat()}")
    return judgment, notes


def _plain(annotation):
    if get_origin(annotation) in (Union, UnionType):
        args = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(args) == 1:
            return args[0]
    return annotation


def _unannotated(annotation):
    """剥掉 Annotated 包装（Annotated[str, MaxLen(80)] → str），供条目类型与约束判断用。"""
    while getattr(annotation, "__metadata__", None):
        annotation = get_args(annotation)[0]
    return annotation


def _label(path: tuple) -> str:
    text = "".join(f"[{part}]" if type(part) is int else f".{part}" for part in path).lstrip(".")
    return f"工单内容 {text}" if text == "work_order_content" else text


def _clip_text(text: str, limit: int) -> str:
    """在上限内按句读收尾：先找句末标点，其次分号、逗号，都没有才硬切；分句标点不留在句尾。"""
    head = text[:limit]
    for marks in ("。！？", "；;", "，,、"):
        cut = max(head.rfind(mark) for mark in marks)
        if cut >= limit // 2:
            return head[:cut + 1] if marks == "。！？" else head[:cut].rstrip()
    return head.rstrip()


def _fit_to_limits(model: type[BaseModel], data: dict, path: tuple = (), notes=None, candidates=None):
    """按字段声明的上限裁出一份候选副本，并记下每处超限；模型原稿不改。

    模型数不准字数：只告诉它“当前 141 字、上限 120 字”，它会一轮轮盲缩
    （2026-12-26 实测连拒 8 次 141→122，或 126 字原样重提 7 次后熔断）。候选由代码量好，
    模型照抄即可；超限不替模型截断，候选经模型确认后才落库。
    """
    notes = [] if notes is None else notes
    candidates = {} if candidates is None else candidates
    fitted = deepcopy(data)

    def walk(model, data, path):
        for name, field in model.model_fields.items():
            if name not in data or data[name] is None:
                continue
            annotation = _plain(field.annotation)
            limit = next((item.max_length for item in field.metadata if isinstance(item, MaxLen)), None)
            loc = path + (name,)
            value = data[name]
            if isinstance(annotation, type) and issubclass(annotation, BaseModel) and isinstance(value, dict):
                walk(annotation, value, loc)
            elif get_origin(annotation) is list and isinstance(value, list):
                item_type = _plain(get_args(annotation)[0])
                if isinstance(item_type, type) and issubclass(item_type, BaseModel):
                    for index, item in enumerate(value):
                        if isinstance(item, dict):
                            walk(item_type, item, loc + (index,))
                if limit is not None and len(value) > limit:
                    notes.append(f"{_label(loc)}：当前 {len(value)} 项，超过上限 {limit} 项，可直接沿用前 {limit} 项")
                    candidates[".".join(str(part) for part in loc)] = value[:limit]
                    data[name] = value[:limit]
                # list[str] 单条上限（如 actions 每条 ≤80 字）：逐条量好候选，回执与 str 字段同一口径。
                raw_item = get_args(annotation)[0]
                item_type = _plain(_unannotated(raw_item))
                item_limit = next((meta.max_length for meta in getattr(raw_item, "__metadata__", ())
                                   if getattr(meta, "max_length", None) is not None), None) if item_type is str else None
                if item_limit is not None:
                    for index, item in enumerate(value):
                        if isinstance(item, str) and len(item) > item_limit:
                            clipped = _clip_text(item, item_limit)
                            item_loc = loc + (index,)
                            notes.append(f"{_label(item_loc)}：当前 {len(item)} 字，超过单条上限 {item_limit} 字。"
                                         f"可直接沿用（{len(clipped)} 字）：「{clipped}」")
                            candidates[".".join(str(part) for part in item_loc)] = clipped
                            value[index] = clipped
            elif annotation is str and isinstance(value, str) and limit is not None and len(value) > limit:
                candidate = _clip_text(value, limit)
                notes.append(f"{_label(loc)}：当前 {len(value)} 字，超过上限 {limit} 字。"
                             f"可直接沿用（{len(candidate)} 字）：「{candidate}」")
                candidates[".".join(str(part) for part in loc)] = candidate
                data[name] = candidate

    walk(model, fitted, path)
    return fitted, notes, candidates


def _onsite_review_problem(payload: dict, judgment: SmartEventJudgment) -> str | None:
    """核对当轮在场事实，不推导事件类型。"""
    if judgment.event_type in rules.PENDING_EVENT_TYPES:
        return None  # 缺口由模型组合校验强制填写，交人工补证。
    path = payload.get("evidence_package_path")
    if not path:
        return None  # 兼容未提供文件引用的旧任务
    try:
        alignment = presence.load_alignment(str(path))
    except (OSError, ValueError, TypeError) as exc:
        logger.warning("smart_event_onsite_review_unavailable", path=str(path), error=str(exc))
        return ("本轮锁定的在场与工单证据包不可读取，无法完成提交复核。请先重取本轮证据；"
                "仍不可用时选择待定结论并提交人工补证，onsite_om_note 可补充说明。")
    return presence.review_problem(alignment, event_type=judgment.event_type,
                                   compliance=judgment.compliance_explanation_result,
                                   note=judgment.onsite_om_note)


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
    if judgment.fault_relations:
        sections.append({"title": "工单关联", "fields": [
            {"key": f"fault_relation@{code}", "label": code, "value": relation}
            for code, relation in judgment.fault_relations.items()]})
    submission = {
        "subject_id": event_id,
        "event_id": execution_event_id,
        "category": rules.CATEGORY,
        "title": f"{site_name}{judgment.event_type}（{judgment.data_impact}）",
        "summary": judgment.summary,
        "comment": judgment.advice,
        # 智能事件不再输出 AI 建议（decision 留空）：等级与结论已经说明处置方向，
        # 展示面不再需要「建议通过/退回」这类标签。
        "sections": sections,
        # 智能事件只研判事件类型、原因与数据影响，不输出剔除时间段。
        "checks": [{
            "name": check.name,
            "status": "uncertain" if check.missing_evidence else "pass",
            "basis": check.basis,
            "missing_evidence": check.missing_evidence,
        } for check in judgment.checks]
        + ([{"name": presence.NOTE_CHECK_NAME, "status": "uncertain",
             "basis": judgment.onsite_om_note.strip(), "missing_evidence": []}]
           if (judgment.onsite_om_note or "").strip() else []),
        "actions": judgment.actions,
    }
    return submission, level, level_basis, ignored


# 引用护栏（方案 4.3）：核验记录是"本案证据"的唯一落点，知识图谱标识与诊断指引是待核假设、
# 其他事件的编号不是本案证据。只拦这几类明确错位的引用；语义是否支持成因由评测与人工复核判断。
_KNOWLEDGE_REF = re.compile(r"\b(?:cause|phenomenon|factor|edge)[.:][A-Za-z0-9_.:-]+")
_GUIDANCE_MARKERS = ("诊断指引", "diagnostic_guidance", "trusted_guidance")
_OTHER_EVENT_REF = re.compile(r"\balarm:\d+")


def _guidance_citation_problems(judgment: SmartEventJudgment, event_id: str) -> list[str]:
    problems = []
    texts = [f"核验记录[{check.name}]" for check in judgment.checks if _bad_citation(check.basis, event_id)]
    for note, name in ((judgment.narrative.onset_note, "narrative.onset_note"),
                       (judgment.narrative.recovered_note, "narrative.recovered_note")):
        if note and _bad_citation(note, event_id):
            texts.append(name)
    for name in texts:
        problems.append(f"{name} 引用了诊断图谱指引或其他事件的编号：指引是待核假设，不能作为本案证据，"
                        "只用于决定接下来查什么；请改写为本案证据事实（其他事件仅供查漏，不能背书）。")
    return problems


def _bad_citation(text: str, event_id: str) -> bool:
    if _KNOWLEDGE_REF.search(text) or any(marker in text for marker in _GUIDANCE_MARKERS):
        return True
    return any(match.group(0) != event_id for match in _OTHER_EVENT_REF.finditer(text))


def _check_round(judgment: SmartEventJudgment, context) -> tuple[TaskEvent, dict | None]:
    """落库前与事件上下文有关的全部校验：模型可改的问题合并成一条回执，一轮改完。"""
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
    problems.extend(_guidance_citation_problems(judgment, str(event_id)))
    expected_codes = set((continuity or {}).get("fault_order_codes") or [])
    if set(judgment.fault_relations) != expected_codes:
        problems.append("fault_relations 须逐单填写本轮 APP 反馈工单，范围为 " + "、".join(sorted(expected_codes)))
    for code in expected_codes:
        link = (current.get("app_fault_orders") or {}).get(code) or {}
        version = (continuity.get("fault_order_versions") or {}).get(code)
        if (link.get("match") != "station_day_device" or link.get("form_version") != version
                or link.get("orderStatus") == "Invalid" or link.get("approval") == "省中心已退回"):
            problems.append(f"工单 {code} 已失效，停止本轮提交")
    onsite_problem = _onsite_review_problem(payload, judgment)
    if onsite_problem:
        problems.append(onsite_problem)
    if problems:
        raise ValueError("；".join(problems))
    return event, continuity


def _persist_judgment(judgment: SmartEventJudgment, context) -> dict:
    """已通过全部校验的研判落库。"""
    event, continuity = _check_round(judgment, context)
    attributes = event.attributes
    payload = event.payload if isinstance(event.payload, dict) else {}
    smart_event = payload.get("smart_event") if isinstance(payload.get("smart_event"), dict) else {}
    event_id = attributes.get("smart_event_id")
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
        description = "提交本轮智能事件研判结论。只填判断出的事实与解读；建议等级与标题由系统推导。"
        super().__init__(
            name=SUBMIT_TOOL, description=description, category=ToolCategory.TASK_MANAGEMENT,
            requires_context=True, function_schema={"name": SUBMIT_TOOL, "description": description,
                                                    "parameters": SmartEventJudgment.model_json_schema()},
        )

    async def execute(self, context=None, data_context_manager=None, **kwargs):
        fitted, overlong, candidates = _fit_to_limits(SmartEventJudgment, kwargs)
        try:
            # 用裁到上限内的副本走完全部校验：超长不掩盖其它问题，模型一轮改完。
            judgment = SmartEventJudgment.model_validate(fitted)
            judgment, adjusted = normalize_narrative_times(judgment)
            await asyncio.to_thread(_check_round, judgment, context)
        except ValueError as exc:
            detail = _error_text(exc) if isinstance(exc, ValidationError) else str(exc)
            return {"success": False, "status": "failed", "summary": "；".join([*overlong, detail]),
                    "data": {"candidates": candidates}}
        if overlong:
            # 超限不替模型截断：候选已量好字数，模型确认后重提；此处没有记录落库。
            return {"success": False, "status": "failed", "summary": "；".join(overlong),
                    "data": {"candidates": candidates}}
        try:
            result = await asyncio.to_thread(_persist_judgment, judgment, context)
        except ValueError as exc:
            return {"success": False, "status": "failed", "summary": str(exc)}
        record = result["record"]
        return {
            "success": True, "status": record["status"],
            "summary": (
                f"已提交人工审核：{judgment.event_type}，{judgment.data_impact}，建议等级 {result['level']}。"),
            "metadata": {"generator": self.name},
            "data": {
                "review_id": record["review_id"], "version": record["version"],
                "suggested_level": result["level"], "level_basis": result["level_basis"],
                "ignored": result["ignored"], "adjusted": adjusted,
            },
        }


def _extra_hint(field: str) -> str:
    """多传字段按已知错位给出位置提示（12-29 当日 3 次拒绝全是字段放错层级，模型靠猜重试）。"""
    leaf = field.rsplit('.', 1)[-1]
    if field.startswith('narrative.'):
        return f"{leaf} 不是 narrative 的子字段，请放到提交参数顶层"
    if leaf in {'alarm', 'cause', 'impact', 'onset', 'recovered', 'onset_note', 'recovered_note'}:
        return f"{leaf} 属于 narrative 的子字段，请放进 narrative"
    return '提交契约里没有这个字段，删除后重提'


def _error_text(exc: ValueError) -> str:
    """Pydantic 校验错误压成一行中文回执：写明哪个字段差多少。长度超限由 ``_fit_to_limits`` 给候选。"""
    if not isinstance(exc, ValidationError):
        return str(exc)
    parts = []
    for item in exc.errors():
        field = ".".join(str(part) for part in item["loc"])
        value, context = item.get("input"), item.get("ctx") if isinstance(item.get("ctx"), dict) else {}
        if item.get("type") in {"string_too_short", "too_short"} and isinstance(value, (str, list)):
            unit = "字" if isinstance(value, str) else "项"
            parts.append(f"{field}：当前 {len(value)} {unit}，至少要有 {context.get('min_length')} {unit}")
        elif item.get("type") == "extra_forbidden":
            parts.append(f"{field}: {item['msg']}（{_extra_hint(field)}）")
        else:
            parts.append(f"{field}: {item['msg']}")
    return "；".join(parts)

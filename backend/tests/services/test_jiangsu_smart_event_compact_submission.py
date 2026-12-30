"""Smart-event compact submission, trusted identity, briefs and debounce regressions."""
import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import get_args

import pytest
from pydantic import ValidationError

from app.services import task_review, task_review_hooks
from app.services import jiangsu_smart_event_judgment as rules
from app.services.jiangsu_smart_event import AI_EVENT_TYPES, SMART_EVENT_TASK_ID, SMART_EVENT_EVENT_TYPE
from app.services.jiangsu_smart_event_automation import AUTOMATION_DEFAULTS, incremental_ready_at
from app.services.jiangsu_smart_event_brief import (
    evidence_facts, judgment_brief, raw_alarm_rows, render_evidence_diff, render_judgment_brief,
    render_raw_alarm_row, render_round_brief,
)
from app.services.jiangsu_task_review_hooks import _smart_event_compact_validator
from app.scheduled_tasks.models.event import TaskEvent
from app.scheduled_tasks.models.execution import ExecutionStatus
from app.tools.jiangsu import submit_smart_event_judgment as tool


def judgment(**overrides):
    return {
        "event_type": "疑似仪器故障", "data_impact": "无数据影响",
        "compliance_explanation_result": "无合规记录", "residual_risk": True,
        "summary": "疑似仪器故障，无数据影响，采样压力持续偏低。",
        "advice": "建议现场核查采样压力。\n小时数据完整，仪器参数仍有风险。",
        "work_order_content": "现象：采样压力持续偏低；影响：小时数据完整；可能原因：采样管路堵塞。",
        "narrative": {"alarm": "参数报警与采样压力对应。", "cause": "采样压力偏低。", "impact": "小时数据完整。"},
        "checks": [{"name": "小时有效性", "basis": "六项小时值完整。", "missing_evidence": ["现场压力计读数"]}],
        "actions": ["现场核查采样压力"],
        **overrides,
    }


@pytest.mark.parametrize("event_type,impact,compliance,risk,expected", [
    ("疑似雾炮喷淋", "有数据影响", "无合规记录", None, "P0"),
    ("疑似人员进入采样区干扰操作", "有数据影响", "部分解释", None, "P0"),
    ("疑似仪器故障", "有数据影响", "不能解释", None, "P1"),
    ("合规运维核查", "有数据影响", "完全解释", None, "P2"),
    ("疑似仪器故障", "无数据影响", "无合规记录", True, "P2"),
    ("疑似外界环境影响", "无数据影响", "无合规记录", False, "P3"),
    ("疑似仪器故障", "待确认", "不能解释", None, "待确认"),
    ("数据异常待研判", "有数据影响", "无合规记录", None, "待确认"),
])
def test_level_table(event_type, impact, compliance, risk, expected):
    level, basis = rules.derive_level(event_type, impact, compliance, risk)
    assert level == expected
    assert basis


def test_enum_and_output_contract():
    assert get_args(rules.EventType) == AI_EVENT_TYPES
    model = tool.SmartEventJudgment.model_validate(judgment(same_cause="true", continuity_basis="首轮误填"))
    submission, level, basis, ignored = tool._build_submission(
        model, event_id="alarm:1", execution_event_id="alarm:1", site_name="甲站", continuity=None)
    validated = task_review.ReviewSubmission.model_validate(submission)
    fields = {f.key: f.value for s in validated.sections for f in s.fields}
    assert level == "P2"
    # 智能事件不再输出 AI 建议（decision 留空），等级与结论已说明处置方向
    assert validated.decision is None
    assert fields["level_basis"] == basis
    assert fields["work_order_content"] == model.work_order_content
    assert any(section.title == rules.WORK_ORDER_TITLE for section in validated.sections)
    assert {"event_alarm", "event_cause", "event_impact"} <= fields.keys()
    assert "same_cause" not in fields and "primary_evidence_tags" not in fields
    assert set(ignored) == {"same_cause", "continuity_basis"}
    assert validated.checks[0].status == "uncertain"
    assert validated.evidence == [] and validated.data_impact == []
    assert all(f.key for s in validated.sections for f in s.fields)


@pytest.mark.parametrize("change,match", [
    ({"residual_risk": None}, "residual_risk"),
    ({"data_impact": "有数据影响"}, "analysis"),
    ({"data_impact": "待确认"}, "evidence_insufficient_reason"),
    ({"event_type": "其他待人工复核"}, "evidence_insufficient_reason"),
    ({"suggested_level": "P3"}, "Extra inputs"),
    ({"work_order_content": "字" * 121}, "at most 120 characters"),
])
def test_invalid_semantics_are_rejected(change, match):
    with pytest.raises(ValidationError, match=match):
        tool.SmartEventJudgment.model_validate(judgment(**change))


def test_round_checks_beijing_natural_day_and_continuity():
    model = tool.SmartEventJudgment.model_validate(judgment())
    event = {"event_start_time": "2026-12-11T00:00:00+08:00"}
    assert not tool._round_problems(model, event, None)
    assert "same_cause" in tool._round_problems(model, event, {"mode": "incremental"})[0]
    model.narrative.onset = datetime.fromisoformat("2026-12-10T16:00:00+00:00")
    assert not tool._round_problems(model, event, None)
    model.narrative.recovered = datetime.fromisoformat("2026-12-12T00:30:00+08:00")
    assert "自然日" in tool._round_problems(model, event, None)[0]
    event.update(tracking_since=event["event_start_time"], evidence_checked_at="2026-12-12T01:00:00+08:00")
    assert not tool._round_problems(model, event, None)
    model.narrative.recovered = datetime.fromisoformat("2026-12-12T02:00:00+08:00")
    assert "截止时间" in tool._round_problems(model, event, None)[0]


def test_narrative_times_are_floored_by_code():
    """取整到小时是无歧义的格式要求：代码归一化并说明，不再占用模型的纠错轮次。"""
    model = tool.SmartEventJudgment.model_validate(judgment(narrative={
        "alarm": "a", "cause": "b", "impact": "c", "onset": "2026-12-11T01:45:06",
        "recovered": "2026-12-11T03:59:59.999"}))
    model, notes = tool.normalize_narrative_times(model)
    assert model.narrative.onset == datetime(2026, 12, 11, 1)
    assert model.narrative.recovered == datetime(2026, 12, 11, 3)
    assert notes == ["narrative.onset 已由系统取整到小时：2026-12-11T01:45:06 → 2026-12-11T01:00:00",
                     "narrative.recovered 已由系统取整到小时：2026-12-11T03:59:59.999000 → 2026-12-11T03:00:00"]
    assert tool.normalize_narrative_times(model)[1] == []


@pytest.fixture
def running(tmp_path, monkeypatch):
    monkeypatch.setenv("TASK_REVIEW_STORAGE", "file")
    monkeypatch.setattr(task_review, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(task_review_hooks, "_submission_validators", [_smart_event_compact_validator])
    monkeypatch.setattr(task_review_hooks, "_decision_listeners", [])
    attrs = {"smart_event_id": "alarm:1", "smart_event_task_id": "card:1",
             "smart_event_dispatch_token": "token:1", "site_name": "甲站"}
    event = TaskEvent(event_id="alarm:1", event_type=SMART_EVENT_EVENT_TYPE,
                      occurred_at=datetime(2026, 12, 11, 1), attributes=attrs,
                      payload={"smart_event": {"event_id": "alarm:1", "event_start_time": "2026-12-11T01:00:00"},
                               "evidence_event_id": "alarm:1"})
    execution = SimpleNamespace(status=ExecutionStatus.RUNNING, task_id=SMART_EVENT_TASK_ID,
        session_id="session:1", event_id=event.event_id, event_type=event.event_type,
        trigger_type="event", event_attributes=attrs, started_at=datetime(2026, 12, 11, 2))
    claim = SimpleNamespace(status="running", event_snapshot=event.model_dump(mode="json"))
    scheduler = SimpleNamespace(get_execution=lambda _: execution,
                               claim_storage=SimpleNamespace(get=lambda *_: claim))
    monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service", lambda: scheduler)
    current = {"event_id": "alarm:1", "archived": False}
    card = {"task_id": "card:1", "event_id": "alarm:1", "status": "执行中", "dispatch_token": "token:1"}
    store = {"events": [current], "tasks": [card]}
    monkeypatch.setattr(tool.JiangsuSmartEventService, "_load_store", lambda *_a, **_kw: store)
    context = SimpleNamespace(session_id="session:1", scheduled_task_context={
        "task_id": SMART_EVENT_TASK_ID, "execution_id": "exec:1", "allow_archived_review_reopen": False})
    return context, execution, claim, current, card


@pytest.mark.asyncio
async def test_overlong_fields_get_measured_candidates_without_persisting(running):
    """超限不替模型截断：回执给出量好字数的候选，模型确认后重提；此处没有记录落库。

    2026-12-26 实测：只报“当前 141 字、上限 120 字”时模型一轮轮盲缩（141→122 连拒 8 次），
    它数不准字数；候选由代码量好，照抄即可。
    """
    context, *_ = running
    text = "现象：采样压力持续偏低；影响：小时数据完整；可能原因：采样管路堵塞。" * 5
    result = await tool.SubmitSmartEventJudgmentTool().execute(
        context=context, **judgment(work_order_content=text, actions=["建议"] * 6))
    assert result["success"] is False and result["status"] == "failed"
    candidate = result["data"]["candidates"]["work_order_content"]
    # 候选在上限内按句读收尾：保留三个完整句子，不在句中硬切
    assert len(text) == 170 and candidate == text[:102]
    assert result["summary"].startswith(
        f"工单内容 work_order_content：当前 {len(text)} 字，超过上限 120 字。"
        f"可直接沿用（{len(candidate)} 字）：「{candidate}」")
    assert "actions：当前 6 项，超过上限 5 项，可直接沿用前 5 项" in result["summary"]
    assert result["data"]["candidates"]["actions"] == ["建议"] * 5
    assert task_review.list_reviews(pending_only=False) == []
    # 非 Pydantic 校验错误原样返回
    assert tool._error_text(ValueError("本轮已提交")) == "本轮已提交"
    with pytest.raises(ValidationError) as caught:
        tool.SmartEventJudgment.model_validate(judgment(summary=""))
    assert tool._error_text(caught.value) == "summary：当前 0 字，至少要有 1 字"


@pytest.mark.asyncio
async def test_overlong_does_not_mask_other_problems(running):
    """校验一次报全：超长与自然日等问题在同一条回执里，模型一轮改完。"""
    context, *_ = running
    result = await tool.SubmitSmartEventJudgmentTool().execute(
        context=context, **judgment(work_order_content="字" * 139, advice="字" * 660,
                                   narrative={"alarm": "a", "cause": "b", "impact": "c",
                                              "onset": "2026-12-12T01:00:00"}))
    assert result["success"] is False
    notes = result["summary"].split("；")
    assert "工单内容 work_order_content：当前 139 字，超过上限 120 字。可直接沿用（120 字）：「" + "字" * 120 + "」" in notes
    assert notes[-1] == "narrative.onset 必须落在事件自然日 2026-12-11 内，当前为 2026-12-12T01:00:00"
    assert any(note.startswith("advice：当前 660 字，超过上限 300 字。可直接沿用（300 字）") for note in notes)
    assert task_review.list_reviews(pending_only=False) == []


@pytest.mark.asyncio
async def test_cause_and_action_item_limits_get_candidates(running):
    """cause 收紧到 150 字、actions 单条上限 80 字：超限时逐条量好候选，不落库。"""
    context, *_ = running
    result = await tool.SubmitSmartEventJudgmentTool().execute(
        context=context, **judgment(narrative={"alarm": "a", "cause": "字" * 160, "impact": "c"},
                                    actions=["短建议", "字" * 95]))
    assert result["success"] is False
    notes = result["summary"].split("；")
    assert any(note.startswith("narrative.cause：当前 160 字，超过上限 150 字。可直接沿用（150 字）") for note in notes)
    assert any(note.startswith("actions[1]：当前 95 字，超过单条上限 80 字。可直接沿用（80 字）") for note in notes)
    assert result["data"]["candidates"]["narrative.cause"] == "字" * 150
    assert result["data"]["candidates"]["actions.1"] == "字" * 80
    assert task_review.list_reviews(pending_only=False) == []


@pytest.mark.asyncio
async def test_non_hour_narrative_times_are_normalized_on_success(running):
    """照抄线索时刻（带分秒）不再被拒：落库的是取整后的整点，回执告知做了什么。"""
    context, *_ = running
    result = await tool.SubmitSmartEventJudgmentTool().execute(
        context=context, **judgment(narrative={"alarm": "a", "cause": "b", "impact": "c",
                                              "onset": "2026-12-11T01:45:06"}))
    assert result["success"], result
    assert result["data"]["adjusted"] == [
        "narrative.onset 已由系统取整到小时：2026-12-11T01:45:06 → 2026-12-11T01:00:00"]
    record = task_review.load_review(result["data"]["review_id"])
    stored = task_review.ReviewSubmission.model_validate(record["submission"])
    assert "event_onset@2026-12-11T01:00:00" in {field.key for section in stored.sections for field in section.fields}


@pytest.mark.asyncio
async def test_actual_submission_is_derived_and_idempotent(running):
    context, *_ = running
    submit = tool.SubmitSmartEventJudgmentTool()
    first = await submit.execute(context=context, **judgment())
    assert first["success"], first
    second = await submit.execute(context=context, **judgment())
    assert second["data"]["version"] == first["data"]["version"] == 1
    record = task_review.load_review(first["data"]["review_id"])
    assert record["subject_id"] == record["event_id"] == "alarm:1"
    assert record["decision"] is None
    changed = await submit.execute(context=context, **judgment(summary="修改后的结论"))
    assert changed["success"] is False and "本轮已提交" in changed["summary"]
    with pytest.raises(ValueError, match="jiangsu_submit_smart_event_judgment"):
        task_review.submit_review(record["submission"], {"task_id": SMART_EVENT_TASK_ID, "execution_id": "generic"})


STALE_REQUIREMENTS = [
    {"field": field, "label": field, "required": True, "allowed_values": values}
    for field, values in [("title", []), ("summary", []), ("sections.event_type", []),
                          ("sections.suggested_level", ["P0", "P1", "P2", "P3", "待确认"]),
                          ("sections.primary_evidence_tags", []), ("sections.supporting_evidence_tags", [])]]


@pytest.mark.asyncio
async def test_stale_task_requirements_do_not_block_compact_submission(running):
    """线上任务定义可能仍是旧版（运营端持有、不随代码刷新）：通用字段要求不再适用。"""
    context, *_ = running
    context.scheduled_task_context["result_requirements"] = STALE_REQUIREMENTS
    result = await tool.SubmitSmartEventJudgmentTool().execute(context=context, **judgment())
    assert result["success"], result
    record = task_review.load_review(result["data"]["review_id"])
    assert record["title"] == "甲站疑似仪器故障（无数据影响）"


@pytest.mark.asyncio
async def test_project_event_type_dictionary_is_still_enforced(running):
    """事件类型字典是项目可配置的落库校验，紧凑提交继续沿用。"""
    context, *_ = running
    context.scheduled_task_context["result_requirements"] = [
        {**STALE_REQUIREMENTS[2], "label": "AI 事件类型", "allowed_values": ["疑似外界环境影响"]}]
    result = await tool.SubmitSmartEventJudgmentTool().execute(context=context, **judgment())
    assert result["success"] is False
    assert "AI 事件类型（sections.event_type）必须是：疑似外界环境影响" in result["summary"]
    assert task_review.list_reviews(pending_only=False) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["session", "claim", "archived", "cancelled", "token", "identity"])
async def test_rejects_stale_or_mismatched_execution(running, change):
    context, execution, claim, current, card = running
    if change == "session":
        context.session_id = "other"
    elif change == "claim":
        claim.status = "succeeded"
    elif change == "archived":
        current["archived"] = True
    elif change == "cancelled":
        card["status"] = "已取消"
    elif change == "token":
        card.update(dispatch_token="new", dispatched_at="2026-12-11T03:00:00")
    else:
        claim.event_snapshot["payload"]["evidence_event_id"] = "other"
    result = await tool.SubmitSmartEventJudgmentTool().execute(context=context, **judgment())
    assert not result["success"], result
    assert task_review.list_reviews(pending_only=False) == []


def _pin_evidence_package(running, tmp_path, *, door_at="2026-12-11T00:53:26", video_at="2026-12-11 00:59:53",
                           with_door=True, with_orders=True):
    """给本轮执行挂一份证据包。默认：门禁与抓拍都在触发前 3 小时内，当日有同站计划工单。"""
    context, _execution, claim, _current, _card = running
    index = tmp_path / "evidence" / "index.json"
    index.parent.mkdir(exist_ok=True)
    index.write_text(json.dumps({
        "time_windows": {"event": {"start": "2026-12-11 01:00:00", "end": "2026-12-11 01:00:00"}},
        "sources": {
            "door": {"status": "success", "data": {"list": [
                {"personName": "王亚运", "eventTime": door_at, "eventName": "acs.acs.eventType.successCard"}]}
                if with_door else []},
            "video": {"status": "success", "data": [
                {"alarm_id": 1, "captured_at": video_at, "event_type": "FaceStrange",
                 "image_path": "backend/x/1.jpg"}]},
            "compliance": {"status": "success", "data": [
                {"workingOrderCode": "CH1", "ruleTypeName": "季度", "orderTypeStr": "巡检单",
                 "orderCreateTypeStr": "计划", "createTime": "2026-12-11T00:23:57.433",
                 "orderStatusStr": "处理中", "orderTitle": "计划任务单"}] if with_orders else []},
        },
    }, ensure_ascii=False), encoding="utf-8")
    claim.event_snapshot["payload"]["evidence_package_path"] = str(index)
    context.scheduled_task_context["evidence_package_path"] = str(index)
    return context


@pytest.mark.asyncio
async def test_conclusion_contradicting_onsite_alignment_needs_explicit_review(running, tmp_path):
    """到场记录存在时不允许报无记录；合规类型不能与合规解释矛盾。"""
    context = _pin_evidence_package(running, tmp_path)
    submit = tool.SubmitSmartEventJudgmentTool()
    for kind, compliance in (("疑似仪器故障", "无合规记录"), ("合规运维核查", "不能解释")):
        result = await submit.execute(context=context, **judgment(event_type=kind, compliance_explanation_result=compliance))
        assert result["success"] is False, result
        assert "在场与工单对齐" in result["summary"] and "onsite_om_note" in result["summary"]
    assert task_review.list_reviews(pending_only=False) == []


@pytest.mark.asyncio
async def test_cannot_explain_with_nearby_presence_needs_stated_reason(running, tmp_path):
    """命中在场时「不能解释」要写明独立依据：代码只要求写明，依据是否成立留给人工复核。

    2026-12-26 评审：此前只拦「无合规记录」，模型改以「无作业记录」为由填不能解释过关。
    """
    context = _pin_evidence_package(running, tmp_path)
    submit = tool.SubmitSmartEventJudgmentTool()
    rejected = await submit.execute(context=context, **judgment(compliance_explanation_result="不能解释"))
    assert rejected["success"] is False, rejected
    assert "onsite_om_note 写明依据" in rejected["summary"] and "部分解释" in rejected["summary"]
    result = await submit.execute(context=context, **judgment(
        compliance_explanation_result="不能解释",
        onsite_om_note="进站记录在触发后 8 小时，属处置行为，与参数越限无因果。"))
    assert result["success"], result


@pytest.mark.asyncio
async def test_pending_with_onsite_requests_evidence(running, tmp_path):
    context = _pin_evidence_package(running, tmp_path)
    submit = tool.SubmitSmartEventJudgmentTool()
    # 待定原因/类型可走人工补证路径，不会因在场提示而被锁死；等级沿原规则仍为待确认。
    pending = judgment(event_type="数据异常待研判", data_impact="有数据影响",
                       compliance_explanation_result="不能解释",
                       evidence_insufficient_reason="未取得与整站断数同窗的公共采集或平台入库证据。",
                       analysis={"station_series_analysis": "本站六项数据同时缺行。",
                                 "regional_comparison_analysis": "两个邻站该时次有记录。",
                                 "data_impact_assessment": "本站该时段有数据影响。",
                                 "logic_direction_check": "尚无公共链路直接证据。"})
    pending_result = await submit.execute(context=context, **pending)
    assert pending_result["success"] and pending_result["data"]["suggested_level"] == "待确认"


@pytest.mark.asyncio
async def test_compliant_submission_level(running, tmp_path):
    context = _pin_evidence_package(running, tmp_path)
    submit = tool.SubmitSmartEventJudgmentTool()
    compliant = judgment(event_type="合规运维核查", data_impact="有数据影响",
                         compliance_explanation_result="完全解释",
                         analysis={"station_series_analysis": "SO2 11—12 时带无效标识。",
                                   "regional_comparison_analysis": "邻站平稳。",
                                   "data_impact_assessment": "限 SO2 11—12 时。",
                                   "logic_direction_check": "巡检校准期间的状态越限与数据无效标识同窗。"})
    result = await submit.execute(context=context, **compliant)
    assert result["success"], result
    assert result["data"]["suggested_level"] == "P2"


@pytest.mark.asyncio
async def test_onsite_override_note_is_kept_on_the_review_card(running, tmp_path):
    context = _pin_evidence_package(running, tmp_path)
    rebuttal = {"category": "non_maintenance", "source": "door", "record_id": "door-1",
                "start": "2026-12-11T00:53:26", "end": "2026-12-11T00:53:26",
                "direction": "门禁身份核对为保洁人员，不能支持运维到场解释。"}
    # 增加稳定的当轮引用 ID 到证据快照。
    import json
    path = __import__("pathlib").Path(context.scheduled_task_context["evidence_package_path"])
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["sources"]["door"]["data"]["list"][0]["eventId"] = "door-1"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    submit = tool.SubmitSmartEventJudgmentTool()
    rejected = await submit.execute(context=context, **judgment(rebuttals=[rebuttal]))
    assert not rejected["success"] and "rebuttals" in rejected["summary"]
    result = await submit.execute(context=context, **judgment(compliance_explanation_result="部分解释",
                                                            onsite_om_note="已到场，故障是否独立待复核。"))
    assert result["success"], result
    record = task_review.load_review(result["data"]["review_id"])
    note = next(check for check in record["checks"] if check["name"] == "在场与运维工单")
    assert "故障是否独立" in note["basis"] and note["status"] == "uncertain"
    assert not any(check["name"] == "在场反证" for check in record["checks"])


@pytest.mark.asyncio
async def test_onsite_review_stays_quiet_without_nearby_presence(running, tmp_path):
    """门禁与抓拍离触发都在 3 小时以外：当日有计划单也不催促，仍由模型判断。"""
    context = _pin_evidence_package(running, tmp_path, door_at="2026-12-10T18:00:00",
                                    video_at="2026-12-11 08:00:00")
    result = await tool.SubmitSmartEventJudgmentTool().execute(context=context, **judgment())
    assert result["success"], result
    assert all(check["name"] != "在场与运维工单" for check in task_review.load_review(result["data"]["review_id"])["checks"])


@pytest.mark.asyncio
async def test_captures_without_door_or_plan_order_still_need_compliance_review(running, tmp_path):
    """只有安防抓拍、没有门禁记录和计划单：计划工单非必须，事件类型定为合规运维核查，不能直接判仪器故障或人为干扰。"""
    context = _pin_evidence_package(running, tmp_path, with_door=False, with_orders=False)
    submit = tool.SubmitSmartEventJudgmentTool()
    result = await submit.execute(context=context, **judgment())
    assert result["success"] is False, result
    assert "线索前后3小时内" in result["summary"] and "事件类型定为合规运维核查" in result["summary"]
    assert task_review.list_reviews(pending_only=False) == []
    result = await submit.execute(
        context=context, **judgment(event_type="疑似人员进入采样区干扰操作",
                                    compliance_explanation_result="无合规记录",
                                    summary="疑似人员进入采样区干扰操作，无数据影响，触发前有抓拍。"))
    assert result["success"] is False, result
    result = await submit.execute(
        context=context, **judgment(event_type="合规运维核查", compliance_explanation_result="部分解释",
                                    summary="合规运维核查，无数据影响，抓拍疑似运维人员巡查。"))
    assert result["success"], result
    assert result["data"]["suggested_level"] == "P2"


def test_brief_includes_submitted_evidence_and_full_delta():
    model = tool.SmartEventJudgment.model_validate(judgment())
    submission, *_ = tool._build_submission(model, event_id="alarm:1", execution_event_id="alarm:1", site_name="甲站", continuity=None)
    record = {**submission, "review_id": "r", "version": 3, "updated_at": "2026-12-11T02:00:00"}
    brief = judgment_brief(record)
    text = render_round_brief(reason="merged_new_clues", previous=brief, ledger=[],
        new_clues=[{"tag_name": "新参数报警", "tag_object": "完整对象" * 150}], instruction="核对新增线索")
    assert "现场压力计读数" in text and "采样压力持续偏低" in text
    assert "完整对象" * 150 in text
    assert "5. 同一事件内不同仪器或参数的异常要分别核验" in text
    assert render_judgment_brief(None)


def test_brief_attaches_raw_alarm_row_for_new_clues():
    first = {"id": 7, "content": "SO2 样气流量 801.2", "alarmtime": "12/26/2026 9:00:00 PM", "alarmlevel": "一般",
             "ddalarmstate": 1, "ddalarmstateName": "未处理", "removetime": None, "handleusername": None}
    handled = {**first, "ddalarmstate": 2, "ddalarmstateName": "已处理", "handleusername": "张三"}
    event = {"evidence": {"alarms": [first, {"id": 8, "content": "总管静压突变"}, handled]}}
    alarm = {"tag_id": "alarm:7:alarm", "clue_id": 7, "tag_name": "仪器状态超上下限报警",
             "tag_object": "SO2 样气流量 801.2", "tag_start_time": "2026-12-26T21:00:00"}
    order = {"tag_id": "compliance:order:x:1", "clue_id": "compliance:order:x:1", "tag_name": "故障工单",
             "tag_object": "巡检"}
    # 同一条告警存了多版时取最后一版；合规线索不留原始行，对不上就不附。
    rows = raw_alarm_rows(event, [alarm, order])
    assert rows == {"alarm:7:alarm": handled}
    assert raw_alarm_rows({"evidence": None}, [alarm]) == {}
    text = render_round_brief(reason="merged_new_clues", previous=judgment_brief(None), ledger=[],
                              new_clues=[alarm, order], instruction="核对新增线索", raw_rows=rows)
    raw = next(line for line in text.splitlines() if "原始告警行：" in line)
    assert text.index("- 12-26 21:00 仪器状态超上下限报警：SO2 样气流量 801.2") < text.index(raw) < text.index("- 故障工单：巡检")
    # 字段名保持原样、空字段不列；美式告警时间统一成 ISO，处理状态取最新一版；关键字段排前面。
    assert raw == ("  - 原始告警行：id=7｜alarmtime=2026-12-26T21:00:00｜content=SO2 样气流量 801.2｜alarmlevel=一般"
                   "｜ddalarmstate=2｜ddalarmstateName=已处理｜handleusername=张三")
    assert "removetime" not in raw and "未处理" not in raw and "id=8" not in raw
    assert "「原始告警行」是该线索落库时的平台告警记录原文" in text
    alone = render_round_brief(reason="merged_new_clues", previous=judgment_brief(None), ledger=[],
                               new_clues=[order], instruction="核对新增线索", raw_rows=rows)
    assert "原始告警行" not in alone
    # 超长原始行截断并注明，简报仍能一次读完。
    long_row = render_raw_alarm_row({"id": 9, "content": "长" * 2000})
    assert long_row.startswith("id=9｜content=" + "长" * 587) and "该行共 2013 字符，已截断" in long_row


def test_incremental_evidence_diff_reports_new_instrument_abnormality():
    previous_package = {"sources": {
        "monitoring": {"status": "success", "record_count": 8,
                       "data": {"station_hour": {"data": [{"timePoint": "2026-12-21T01:00:00"}]}}},
        "instrument_status": {"status": "success", "record_count": 100, "data": {}},
    }}
    current_package = {"sources": {
        "monitoring": {"status": "success", "record_count": 9,
                       "data": {"station_hour": {"data": [
                           {"timePoint": "2026-12-21T01:00:00"}, {"timePoint": "2026-12-21T10:00:00"},
                       ]}}},
        "instrument_status": {"status": "success", "record_count": 3627, "data": {
            "five_minute": {"series": [
                {"p": "PM10", "param": "采样流量", "unit": "L/min", "n": 108,
                 "first_t": "2026-12-21T01:00:00", "last_t": "2026-12-21T09:55:00",
                 "abnormal": [
                     *({"t": f"2026-12-21T{hour:02d}:00:00", "v": "0.000", "m": "L"} for hour in range(1, 7)),
                     *({"t": f"2026-12-21T{6 + minute // 60:02d}:{minute % 60:02d}:00", "v": "0.000", "m": "L"}
                       for minute in range(10, 240, 5)),
                 ]},
            ]},
        }},
    }}
    previous = evidence_facts(previous_package)
    current = evidence_facts(current_package)
    diff = render_evidence_diff(previous, current)
    joined = "\n".join(diff)
    assert "来源 instrument_status 记录数变化：100→3627" in joined
    assert "本站小时监测新增时次：2026-12-21T10:00:00" in joined
    assert "新增仪器异常参数：five_minute PM10 采样流量（L/min），异常 52 点" in joined
    assert "离散 6点（2026-12-21T01:00:00、2026-12-21T02:00:00、2026-12-21T03:00:00、" in joined
    assert "连续 2026-12-21T06:10:00~2026-12-21T09:55:00（46点）" in joined
    # 没有上一轮快照时明确说明无法比对，不假装已核对。
    assert "未保存上一轮证据事实快照" in "\n".join(render_evidence_diff(None, current))
    assert "证据事实差异" in render_round_brief(
        reason="merged_new_clues", previous=judgment_brief(None), ledger=[], new_clues=[],
        instruction="核对新增线索", evidence_diff=diff)


def test_debounce_slides_but_is_bounded_and_human_is_immediate():
    now = datetime(2026, 12, 11, 9, tzinfo=timezone(timedelta(hours=8)))
    card = {"created_at": now.isoformat(), "continuity": {"mode": "incremental", "reason": "merged_new_clues"}}
    event = {"pending_delta": {"marked_at": now.isoformat(), "updated_at": (now + timedelta(minutes=55)).isoformat()}}
    assert incremental_ready_at(event, card, AUTOMATION_DEFAULTS) == now + timedelta(minutes=60)
    human = deepcopy(card)
    human["continuity"]["feedback"] = {"feedback": "现场已修复"}
    assert incremental_ready_at(event, human, AUTOMATION_DEFAULTS) is None
    manual = {"continuity": {"reason": "manual_rerun"}, "created_at": now.isoformat()}
    assert incremental_ready_at(event, manual, AUTOMATION_DEFAULTS) is None
    assert incremental_ready_at(event, {**card, "automatic_attempts": 1}, AUTOMATION_DEFAULTS) is None
    assert incremental_ready_at(event, card, {**AUTOMATION_DEFAULTS, "incremental_debounce_minutes": 0}) is None

@pytest.mark.asyncio
async def test_checks_citing_guidance_or_other_events_are_rejected(running):
    """引用护栏：知识图谱标识、诊断指引与其他事件编号不能写进核验记录当证据。"""
    context, *_ = running
    submit = tool.SubmitSmartEventJudgmentTool()
    result = await submit.execute(context=context, **judgment(checks=[
        {"name": "成因", "basis": "诊断指引认为 cause.env_change 支持", "missing_evidence": []}]))
    assert result["success"] is False and "不能作为本案证据" in result["summary"]
    assert task_review.list_reviews(pending_only=False) == []
    result = await submit.execute(context=context, **judgment(checks=[
        {"name": "对比", "basis": "与 alarm:190263 同因", "missing_evidence": []}]))
    assert result["success"] is False and "不能作为本案证据" in result["summary"]
    # 本事件自己的编号可以出现；指引只用于决定查什么，不进核验记录
    ok = await submit.execute(context=context, **judgment(checks=[
        {"name": "一致", "basis": "alarm:1 的告警与小时数据对得上", "missing_evidence": []}]))
    assert ok["success"], ok


@pytest.mark.asyncio
async def test_narrative_notes_citing_guidance_are_rejected(running):
    context, *_ = running
    result = await tool.SubmitSmartEventJudgmentTool().execute(context=context, **judgment(
        narrative={"alarm": "a", "cause": "b", "impact": "c",
                   "onset_note": "按 diagnostic_guidance 的候选确定 01:00 开始"}))
    assert result["success"] is False and "不能作为本案证据" in result["summary"]

@pytest.mark.asyncio
async def test_app_order_match_is_bound_to_current_feedback_and_archive(running, monkeypatch):
    from app.services.jiangsu_task_review_hooks import _check_event_closure
    from app.services.jiangsu_smart_event_closure import MATCHED, APPROVED

    context, execution, claim, current, card = running
    claim.event_snapshot["payload"]["continuity_context"] = {
        "mode": "incremental", "fault_order_codes": ["FA1"], "fault_order_versions": {"FA1": "v1"}}
    link = {"match": MATCHED, "form_version": "v1", "orderStatus": "Doing", "forms": [{"remark": "核查"}]}
    current["app_fault_orders"] = {"FA1": link}
    submit = tool.SubmitSmartEventJudgmentTool()
    args = judgment(same_cause="true", continuity_basis="设备和时段一致")
    for relations in ({}, {"FA2": "同一故障"}):
        result = await submit.execute(context=context, **args, fault_relations=relations)
        assert not result["success"] and "fault_relations" in result["summary"]
    link["form_version"] = "v2"
    assert not (await submit.execute(context=context, **args, fault_relations={"FA1": "同一故障"}))["success"]
    link["form_version"] = "v1"
    result = await submit.execute(context=context, **args, fault_relations={"FA1": "同一故障"})
    assert result["success"], result
    review_id = current["review_id"] = result["data"]["review_id"]
    record = task_review.load_review(review_id)
    assert any(field["key"] == "fault_relation@FA1" and field["value"] == "同一故障"
               for section in record["sections"] for field in section["fields"])
    card["status"] = "已完成"
    monkeypatch.setattr(task_review_hooks, "_decision_validators", [_check_event_closure])
    decision = {"action": "archive", "version": record["version"], "comment": "", "data_impact": []}
    with pytest.raises(ValueError, match="省中心"):
        task_review.decide_review(review_id, decision, {"user_id": "user"})
    assert task_review.load_review(review_id)["status"] == "pending_review"
    link.update(orderStatus="Finish", approval=APPROVED)
    assert task_review.decide_review(review_id, decision, {"user_id": "user"})["status"] == "archived"

"""智能事件业务记忆来源：任务归属、案例资格、版本与引用核验，以及与案例查询共用的校验。"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from app.scheduled_tasks.business_memory import (
    REFERENCE_CHANGED,
    REFERENCE_MISSING,
    REFERENCE_VALID,
    BusinessMemoryStorage,
    consolidate_task,
    read_business_memory,
    registry,
    resolve_task_source,
)
from app.scheduled_tasks.business_memory.consolidation import STATUS_CANDIDATE_PUBLISHED
from app.scheduled_tasks.business_memory.eligibility import EXPERIENCE_CHECK_HINT
from app.scheduled_tasks.jiangsu_default_tasks import (
    JIANGSU_SMART_EVENT_TASK_ID,
    build_jiangsu_smart_event_task,
    ensure_project_default_tasks,
)
from app.scheduled_tasks.models import BusinessMemoryConfig, BusinessMemoryMode, ScheduledTask, TaskEvent
from app.services.jiangsu_smart_event import JiangsuSmartEventService, normalize_alarm_event
from app.services.jiangsu_smart_event_cases import (
    JIANGSU_SMART_EVENT_CASE_SOURCE,
    JiangsuSmartEventCaseSource,
    business_case,
    case_from_event,
    register_case_source,
    related_cases,
)

EVENT_TYPE = "jiangsu.smart_event.alarm"
OTHER_TASK = "jiangsu_station_fault_diagnosis"


@pytest.fixture()
def service(tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.task_review.get_data_registry", lambda: tmp_path)
    return JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=object())


@pytest.fixture(autouse=True)
def clean_registry():
    registry._sources.clear()
    yield
    registry._sources.clear()


def _feedback(key, text, *, source="platform_sync", created="2026-10-24T09:00:00"):
    details = {"feedback": "张三现场处理并附照片", "attachments": ["现场照片.jpg"], "source": source}
    if source == "platform_sync":
        details["work_order_code"] = f"AL-{key}"
    if text is not None:
        details["field_conclusion"] = text
    return {
        "operation_id": f"operation:{uuid.uuid4().hex}", "action": "event_feedback", "summary": "收到平台工单反馈",
        "actor": {"user_id": "system", "username": "system"}, "created_at": created, "details": details,
    }


def _card(key, task_id):
    return {
        "task_id": f"task:{uuid.uuid4().hex}", "event_id": key, "task_type": "ai_judgment",
        "scheduled_task_id": task_id, "status": "已完成",
        "created_at": "2026-10-23T08:10:00", "updated_at": "2026-10-23T09:00:00",
    }


_BY_CARD = object()


def _seed(service, key, *, field=None, archived=False, card_task=JIANGSU_SMART_EVENT_TASK_ID,
          alarmtime="2026-10-23 08:00:00", records=(), judged_by=_BY_CARD):
    """judged_by 是事件上持久化的研判结果出自哪个任务（None 表示没有研判结果）；默认与工作卡一致。"""
    judged_by = card_task if judged_by is _BY_CARD else judged_by
    store = service._load_store()
    event = normalize_alarm_event({
        "id": key, "code": "320382004", "stationName": "示范站", "alarmtime": alarmtime, "ddRuleType": "仪器报警",
    })
    event["event_status"] = "已归档" if archived else "待复核"
    if judged_by:
        event["ai_judgment"] = {"task_id": judged_by, "execution_id": f"exec:{key}", "status": "success"}
    if field:
        event["has_field_result"] = True
        event.setdefault("operation_records", []).append(_feedback(key, field))
    event.setdefault("operation_records", []).extend(records)
    store.setdefault("events", []).append(event)
    if card_task is not None:
        store.setdefault("tasks", []).append(_card(event["event_id"], card_task))
    service._save_store(store)
    return next(item for item in service._load_store()["events"] if item["event_id"] == event["event_id"])


def _rewrite(service, event_id, **changes):
    store = service._load_store()
    event = next(item for item in store["events"] if item["event_id"] == event_id)
    event.update(changes)
    service._save_store(store)


def _task(**overrides):
    task = build_jiangsu_smart_event_task()
    values = {"mode": BusinessMemoryMode.SHADOW}
    values.update(overrides)
    for key, value in values.items():
        setattr(task.business_memory, key, value)
    return task


def _model(text):
    async def call(prompt):
        call.prompts.append(prompt)
        return text

    call.prompts = []
    return call


def _entry(support, hint="核查门禁与动环记录"):
    return {"type": EXPERIENCE_CHECK_HINT, "check_hint": hint, "applies_to": {"症状": "仪器报警"},
            "support_case_ids": list(support), "counter_case_ids": [], "different_outcome_case_ids": [],
            "explanation": "", "limitations": "仅限已反馈的同类事件"}


def test_ownership_and_eligibility_are_decided_from_authoritative_records(service):
    """归属只认事件上持久化的研判结果；工作卡上的任务标识、审核退回与空完结通知都不足以定归属。"""
    owned = _seed(service, "e1", field="更换采样泵并复测")
    _seed(service, "e2", field="修复网络", card_task=OTHER_TASK)            # 同站同症状，但属于别的任务
    _seed(service, "e3", field="检修供电", card_task=None)                  # 没有任何工作卡
    archived = _seed(service, "e4", archived=True)                           # 仅归档
    _seed(service, "e5", records=[_feedback("e5", "请核对后重判", source="review_reject")])
    _seed(service, "e6", records=[_feedback("e6", None)])                    # 空完结通知
    # 工作卡写着本任务（旧库加载时曾统一补写），但没有研判结果佐证：单列，不计入案例。
    _seed(service, "e7", field="旧库补写的工作卡", judged_by=None)
    _seed(service, "e8", field="补写后实为别的任务研判", judged_by=OTHER_TASK)
    # 当前一轮是别的任务重判的，但早期一轮确由本任务研判：归属成立。
    earlier = _seed(service, "e9", field="早期一轮由本任务研判", card_task=OTHER_TASK)
    _rewrite(service, earlier["event_id"], judgment_history=[
        {"round": 1, "task_id": JIANGSU_SMART_EVENT_TASK_ID, "final_response": "首轮结论"}])
    source = JiangsuSmartEventCaseSource(service)
    task = _task()

    snapshot = source.list_cases(task)
    assert snapshot.is_ok
    assert sorted(case.case_id for case in snapshot.cases) == sorted(
        [owned["event_id"], archived["event_id"], earlier["event_id"]])
    assert snapshot.excluded == {"no_task_ownership": 2, "ownership_unverified": 2, "not_qualified": 2}
    # 卡片声称属于本任务、但无研判佐证的事件：引用一律按失效处理。
    unverified = [{"case_id": f"alarm:{key}", "version": "any"} for key in ("e7", "e8")]
    assert set(source.verify_references(task, unverified).values()) == {REFERENCE_MISSING}

    field_case = next(case for case in snapshot.cases if case.case_id == owned["event_id"])
    assert field_case.supports == (EXPERIENCE_CHECK_HINT,) and field_case.field_conclusion
    assert field_case.verified_facts == {} and field_case.field_effective_at == "2026-10-24T09:00:00"
    assert set(field_case.context) == {"症状", "影响对象", "站点"} and field_case.context["站点"] == "示范站"
    assert field_case.context["症状"] == owned["primary_clue_tag"]
    assert field_case.handling == {"现场反馈": "更换采样泵并复测"}
    assert {ref["kind"] for ref in field_case.evidence_refs} == {"operation", "work_order"}
    # 审核意见、操作人与附件不进入归纳输入。
    projection = json.dumps(field_case.projection(), ensure_ascii=False)
    assert "张三" not in projection and "现场照片" not in projection and "system" not in projection
    # 仅归档：是案例，但不支持任何经验，也没有现场事实。
    archive_case = next(case for case in snapshot.cases if case.case_id == archived["event_id"])
    assert archive_case.archived and archive_case.supports == () and archive_case.handling == {}


def test_repeated_feedback_rounds_count_once_and_version_tracks_business_content(service):
    """一次事件多轮反馈只计一例；版本跟业务内容走，不随轮次、人员或附件变化。"""
    event = _seed(service, "e1", field="更换采样泵并复测", records=[
        _feedback("e1", "更换采样泵并复测", created="2026-10-24T10:00:00"),
        _feedback("e1", "更换采样泵并复测", created="2026-10-24T11:00:00"),
    ])
    source = JiangsuSmartEventCaseSource(service)
    task = _task()
    snapshot = source.list_cases(task)
    assert len(snapshot.cases) == 1
    first = snapshot.cases[0]
    # 再投递一次相同结论：不计例，版本也不变。
    store = service._load_store()
    next(item for item in store["events"] if item["event_id"] == event["event_id"])[
        "operation_records"].append(_feedback("e1", "更换采样泵并复测", created="2026-10-24T12:00:00"))
    service._save_store(store)
    again = source.list_cases(task).cases
    assert len(again) == 1 and again[0].version == first.version
    # 叙事文字、附件变了不算业务更正；现场结论变了才算。
    store = service._load_store()
    target = next(item for item in store["events"] if item["event_id"] == event["event_id"])
    target["operation_records"][-1]["details"]["feedback"] = "李四补充说明"
    target["operation_records"][-1]["details"]["attachments"] = ["新增照片.jpg"]
    service._save_store(store)
    assert source.list_cases(task).cases[0].version == first.version
    store = service._load_store()
    target = next(item for item in store["events"] if item["event_id"] == event["event_id"])
    target["operation_records"][-1]["details"]["field_conclusion"] = "更换采样泵并复测，复测合格"
    service._save_store(store)
    corrected = source.list_cases(task).cases[0].version
    assert corrected != first.version
    # 事件上的其他更新（同步时间、回填的工单号等与结论无关的变化）不改变版本。
    _rewrite(service, event["event_id"], updated_at="2026-12-31T23:59:59+08:00", platform_order_code="AL-9")
    assert source.list_cases(task).cases[0].version == corrected


def test_version_uses_the_full_conclusion_not_the_display_projection(service):
    """版本按现场结论全文计算：只在展示上限之后才不同的两个结论是两个版本。"""
    from app.scheduled_tasks.business_memory.contracts import PROJECTION_TEXT_CHARS

    head = "现场逐项核查后确认，" * 80
    first = _seed(service, "long-a", field=head + "结论甲", alarmtime="2026-09-01 08:00:00")
    second = _seed(service, "long-b", field=head + "结论乙", alarmtime="2026-09-02 08:00:00")
    source, task = JiangsuSmartEventCaseSource(service), _task()
    cases = {case.case_id: case for case in source.list_cases(task).cases}
    case_a, case_b = cases[first["event_id"]], cases[second["event_id"]]
    assert len(case_a.handling["现场反馈"]) > PROJECTION_TEXT_CHARS
    assert case_a.projection()["handling"] == case_b.projection()["handling"]   # 模型看到的前缀相同
    assert case_a.version != case_b.version                                    # 版本仍然不同
    assert case_a.handling["现场反馈"].endswith("结论甲") and case_b.handling["现场反馈"].endswith("结论乙")
    # 与结论无关的更新不改变版本：再投递、改叙事、改附件、更新事件时间都一样。
    before = case_a.version
    _rewrite(service, first["event_id"], updated_at="2026-12-31T23:59:59+08:00")
    store = service._load_store()
    target = next(item for item in store["events"] if item["event_id"] == first["event_id"])
    target["operation_records"].append({
        "operation_id": "operation:dispatch", "action": "platform_dispatch", "summary": "平台告警工单已创建",
        "actor": {"user_id": "system", "username": "system"}, "created_at": "2026-10-25T09:00:00",
        "details": {"result": {"status": "synced", "work_order_code": "AL-1"}},
    })
    service._save_store(store)
    assert source.list_cases(task).cases[0].version == before


def test_loading_legacy_store_does_not_assign_cards_to_the_task(service):
    """旧库加载不再给工作卡统一补写 scheduled_task_id：卡片属于哪个任务只能由研判结果证实。"""
    from app.services.jiangsu_smart_event_cases import ownership_reason, owned_event_ids

    def legacy(key, day):
        event = normalize_alarm_event({"id": key, "code": "320382004", "stationName": "示范站",
                                       "alarmtime": f"2026-10-{day} 08:00:00", "ddRuleType": "仪器报警"})
        return {"task_id": f"task:{key}", "event_id": event["event_id"], "task_type": "ai_judgment",
                "status": "已完成"}, event

    judged_card, judged = legacy("judged", "23")
    manual_card, manual = legacy("manual", "20")
    judged["ai_judgment"] = {"task_id": JIANGSU_SMART_EVENT_TASK_ID, "execution_id": "exec:1", "status": "success"}
    service.store_path.parent.mkdir(parents=True)
    service.store_path.write_text(json.dumps({
        "schema_version": "jiangsu_smart_events/v1", "events": [judged, manual],
        "tasks": [judged_card, manual_card],
    }, ensure_ascii=False), encoding="utf-8")

    store = service._load_store()
    assert all("scheduled_task_id" not in card for card in store["tasks"])
    assert owned_event_ids(store, JIANGSU_SMART_EVENT_TASK_ID) == {judged["event_id"]}
    manual_event = next(item for item in store["events"] if item["event_id"] == manual["event_id"])
    assert ownership_reason(store, manual_event, JIANGSU_SMART_EVENT_TASK_ID) == "no_task_ownership"


def test_reference_verification_reflects_withdrawal_correction_and_lost_ownership(service):
    field = _seed(service, "e1", field="更换采样泵并复测")
    archived = _seed(service, "e2", archived=True)
    source = JiangsuSmartEventCaseSource(service)
    task = _task()
    refs = [case.reference() for case in source.list_cases(task).cases]
    assert set(source.verify_references(task, refs).values()) == {REFERENCE_VALID}
    assert source.verify_references(task, refs + [{"case_id": "missing", "version": "x"}])["missing"] == (
        REFERENCE_MISSING
    )

    # 归档失效：仅归档的案例不再是案例，引用立即失效。
    _rewrite(service, archived["event_id"], event_status="待复核", archived=False)
    assert source.verify_references(task, refs)[archived["event_id"]] == REFERENCE_MISSING
    # 现场结论被更正：版本变化。
    store = service._load_store()
    target = next(item for item in store["events"] if item["event_id"] == field["event_id"])
    target["operation_records"][0]["details"]["field_conclusion"] = "市电中断，已恢复供电"
    service._save_store(store)
    assert source.verify_references(task, refs)[field["event_id"]] == REFERENCE_CHANGED
    # 归档失效但仍有有效现场反馈：只保留现场事实。
    assert case_from_event({**field, "archived": False, "event_status": "待反馈"}).field_conclusion
    # 两项均失效：不再形成案例。
    assert business_case({**field, "event_status": "待反馈", "operation_records": []}) is None


def test_field_first_then_archive_is_still_one_case(service):
    """先反馈后归档仍只有一个业务键：归档只补充资格，不增加样本，也不放开新的经验类型。"""
    field = _seed(service, "e1", field="更换采样泵并复测")
    source = JiangsuSmartEventCaseSource(service)
    task = _task()
    first = source.list_cases(task).cases
    assert len(first) == 1
    assert first[0].archived is False and first[0].field_conclusion
    _rewrite(service, field["event_id"], event_status="已归档", archived=True)
    second = source.list_cases(task).cases
    assert len(second) == 1 and second[0].case_id == first[0].case_id
    assert second[0].archived and second[0].field_conclusion and second[0].supports == first[0].supports
    assert second[0].version != first[0].version
    assert source.verify_references(task, [first[0].reference()])[first[0].case_id] == REFERENCE_CHANGED
    # 反馈撤回但仍归档：撤销相应结论，只剩归档事实，不再支持任何经验。
    _rewrite(service, field["event_id"], has_field_result=False, operation_records=[])
    withdrawn = source.list_cases(task).cases
    assert len(withdrawn) == 1 and withdrawn[0].archived and withdrawn[0].supports == ()


def test_consolidation_and_read_for_smart_event_task(service, tmp_path):
    """江苏加测事件合并与审核退回：合并前的旧事件已不存在，其引用失效且不重复计例。"""
    kept = [_seed(service, f"e{index}", field=f"现场结论{index}", alarmtime=f"2026-0{index}-03 08:00:00")
            for index in (5, 6, 8, 9)]
    merged_away = _seed(service, "e7", field="被并入 e8 的旧事件", alarmtime="2026-07-03 08:00:00")
    store = service._load_store()
    for event in list(store["events"]):
        if event["event_id"] == merged_away["event_id"]:
            store["events"].remove(event)
    survivor = next(item for item in store["events"] if item["event_id"] == kept[2]["event_id"])
    survivor["merged_alarm_ids"] = [str(merged_away["event_id"])]
    service._save_store(store)
    _seed(service, "e10", records=[_feedback("e10", "审核退回：请重判", source="review_reject")])

    source = JiangsuSmartEventCaseSource(service)
    task = _task()
    storage = BusinessMemoryStorage(task, base_dir=Path(tmp_path) / "bm", namespace="jiangsu-ops")
    ids = [event["event_id"] for event in kept]
    model = _model(json.dumps({"experiences": [_entry(ids[:3]), _entry((ids[0], ids[2], ids[3]), hint="核对站房供电")]},
                              ensure_ascii=False))
    result = asyncio_run(consolidate_task(task, storage=storage, source=source, model_call=model))
    assert result.status == STATUS_CANDIDATE_PUBLISHED
    assert result.case_count == 4 and result.excluded == {"not_qualified": 1}
    assert result.entries == 2 and len(model.prompts) == 1
    document = storage.read_candidate(1)
    assert sorted(ref["case_id"] for ref in document["case_refs"]) == sorted(ids)
    assert "被并入" not in model.prompts[0] and "审核退回" not in model.prompts[0]
    storage.approve(1, approver="张审核")

    # 关闭时不注入；独立案例查询不受影响。
    task.business_memory.mode = BusinessMemoryMode.OFF
    assert read_business_memory(task, storage=storage, source=source).audit["reason"] == "mode_off"
    task.business_memory.mode = BusinessMemoryMode.ACTIVE
    # 当前事件（含其重跑与增量轮）出现在支持里：该条不回灌本次执行。
    current = TaskEvent(event_id=ids[1], event_type=EVENT_TYPE,
                        attributes={"smart_event_id": ids[1], "continuity_mode": "incremental"})
    read = read_business_memory(task, current, storage=storage, source=source)
    assert read.audit["injected_entries"] == 1 and read.audit["skipped"] == {"references_current_case": 1}
    assert "核对站房供电" in read.section and "核查门禁与动环记录" not in read.section
    fresh = TaskEvent(event_id="evt-new", event_type=EVENT_TYPE, attributes={"smart_event_id": "evt-new"})
    assert read_business_memory(task, fresh, storage=storage, source=source).audit["injected_entries"] == 2
    # 合并前的旧事件被重新引用时已不存在：立即失效。
    assert source.verify_references(task, [{"case_id": merged_away["event_id"], "version": "any"}]) == {
        merged_away["event_id"]: REFERENCE_MISSING,
    }


def test_independent_case_lookup_shares_ownership_check(service):
    """案例查询与业务记忆共用归属校验；关闭记忆不能关闭案例查询。"""
    current = _seed(service, "new", card_task=None)
    owned = _seed(service, "old", field="更换采样泵并复测")
    other = _seed(service, "other", field="修复网络", card_task=OTHER_TASK)
    # 列表索引里只有工作卡声称的任务，没有研判结果：初筛会命中，加载后必须复核剔除。
    claimed = _seed(service, "claimed", field="旧库补写的卡", judged_by=None, alarmtime="2026-10-24 08:00:00")
    source = JiangsuSmartEventCaseSource(service)
    index = service._load_list_store()["events"]
    assert {row["event_id"] for row in index} == {
        current["event_id"], owned["event_id"], other["event_id"], claimed["event_id"]}

    references = source.related(current, index)
    assert list(references) == [owned["event_id"]]
    assert references[owned["event_id"]]["现场反馈"] == "更换采样泵并复测"
    # 不经过来源的旧入口不做归属校验，未证实的归属也会被带出来：这正是派发改走来源的原因。
    assert claimed["event_id"] in related_cases(current, index, service._load_store)
    task = build_jiangsu_smart_event_task()
    assert task.business_memory.mode == BusinessMemoryMode.OFF
    assert source.related(current, index)  # 与任务是否开启业务记忆无关


def asyncio_run(awaitable):
    import asyncio

    return asyncio.run(awaitable)


def test_project_extension_registers_the_source_for_worker_and_cli(monkeypatch):
    """独立运行的管理命令没有启动同步：来源由项目扩展包注册后才能解析。"""
    from config.settings import settings

    monkeypatch.setattr(registry, "_project_loaded", False)
    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    task = build_jiangsu_smart_event_task()
    source = resolve_task_source(task)
    assert isinstance(source, JiangsuSmartEventCaseSource)
    assert source.task_ids == {JIANGSU_SMART_EVENT_TASK_ID}
    assert source.experience_types == {EXPERIENCE_CHECK_HINT}


class _FakeService:
    def __init__(self):
        self.tasks: dict[str, ScheduledTask] = {}

    def get_task(self, task_id):
        return self.tasks.get(task_id)

    def create_task(self, task):
        self.tasks[task.task_id] = task
        return task

    def update_task(self, task):
        self.tasks[task.task_id] = task
        return task


def test_default_task_declares_source_and_sync_keeps_deployed_mode():
    """只为明确的智能事件任务声明来源；启动同步保留部署选择的模式，不每次覆盖。"""
    task = build_jiangsu_smart_event_task()
    assert task.business_memory.source == JIANGSU_SMART_EVENT_CASE_SOURCE
    assert task.business_memory.mode == BusinessMemoryMode.OFF
    assert task.history_learning.enabled is False and task.history_learning.active_retrieval_enabled is False
    source = register_case_source()
    assert resolve_task_source(task) is source
    assert register_case_source() is not None
    # 来源只服务这一个任务：其他任务即使写同一来源也解析不到。
    other = ScheduledTask(task_id="jiangsu_data_audit_review", name="数据审核", description="审核",
                          execution_mode="ops", schedule_type="daily_8am", prompt="审核",
                          business_memory={"mode": "shadow", "source": JIANGSU_SMART_EVENT_CASE_SOURCE})
    assert resolve_task_source(other) is None

    service = _FakeService()
    ensure_project_default_tasks(service, [JIANGSU_SMART_EVENT_TASK_ID])
    deployed = service.tasks[JIANGSU_SMART_EVENT_TASK_ID]
    assert deployed.business_memory.source == JIANGSU_SMART_EVENT_CASE_SOURCE
    deployed.business_memory.mode = BusinessMemoryMode.SHADOW
    deployed.business_memory.memory_char_budget = 2500
    ensure_project_default_tasks(service, [JIANGSU_SMART_EVENT_TASK_ID])
    kept = service.tasks[JIANGSU_SMART_EVENT_TASK_ID]
    assert kept.business_memory.mode == BusinessMemoryMode.SHADOW
    assert kept.business_memory.memory_char_budget == 2500
    # 旧部署的定义没有来源声明：同步补上来源，模式保持默认关闭。
    legacy = build_jiangsu_smart_event_task()
    legacy.business_memory = BusinessMemoryConfig()
    service.tasks[JIANGSU_SMART_EVENT_TASK_ID] = legacy
    ensure_project_default_tasks(service, [JIANGSU_SMART_EVENT_TASK_ID])
    synced = service.tasks[JIANGSU_SMART_EVENT_TASK_ID]
    assert synced.business_memory.source == JIANGSU_SMART_EVENT_CASE_SOURCE
    assert synced.business_memory.mode == BusinessMemoryMode.OFF


def test_recheck_collects_latest_candidate_and_published_only(tmp_path, monkeypatch):
    from app.fetchers.jiangsu_smart_event_platform_sync import _memory_references
    from app.scheduled_tasks.storage import TaskStorage
    from app.scheduled_tasks.business_memory import storage as bm

    task = _task()
    monkeypatch.setattr(TaskStorage, "__init__", lambda self: None)
    monkeypatch.setattr(TaskStorage, "get", lambda self, key: task)
    monkeypatch.setattr(bm, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(bm, "deployment_namespace", lambda: "jiangsu-ops")
    store = BusinessMemoryStorage(task)
    for case_id in ("approved", "obsolete", "latest"):
        token = store.acquire_lease(60)
        doc = {"entries": [{"support": [{"case_id": case_id}], "counter": [{"case_id": "other"}]}]}
        store.publish_candidate(doc, lease_token=token)
        store.release_lease(token)
    store.approve(1, approver="review")
    assert _memory_references() == {"approved", "latest", "other"}
    task.business_memory.mode = BusinessMemoryMode.OFF
    assert not _memory_references()

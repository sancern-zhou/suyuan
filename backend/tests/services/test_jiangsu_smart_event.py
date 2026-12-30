import json

from datetime import datetime
from types import SimpleNamespace

import pytest
from app.fetchers.jiangsu_smart_event_evidence import JiangsuSmartEventEvidenceFetcher
from app.scheduled_tasks.jiangsu_default_tasks import build_jiangsu_smart_event_task
from app.scheduled_tasks.models import ExecutionStatus, StepExecution, TaskEvent, TaskExecution
from app.scheduled_tasks.service import EventDispatchResult
from app.services.jiangsu_smart_event import (
    JiangsuSmartEventService,
    _event_fingerprint,
    normalize_alarm_event,
    persist_scheduled_task_result,
    normalize_compliance_tag,
    NAMING_LABELS,
    COMPLIANCE_TAG_RULES,
    _primary_tag,
)


@pytest.fixture(autouse=True)
def reset_background_sync_state(monkeypatch, tmp_path):
    monkeypatch.setattr("app.services.task_review.get_data_registry", lambda: tmp_path)
    monkeypatch.setattr("app.fetchers.jiangsu_smart_event_evidence.JiangsuSmartEventEvidenceFetcher", FakeEvidenceFetcher)
    JiangsuSmartEventService._background_sync_task = None
    JiangsuSmartEventService._background_sync_started_at = None
    yield
    pending = JiangsuSmartEventService._background_sync_task
    if pending is not None and not pending.done():
        pending.cancel()
    JiangsuSmartEventService._background_sync_task = None
    JiangsuSmartEventService._background_sync_started_at = None


@pytest.mark.parametrize(("fields", "expected"), [
    ({"id": 0, "alarmId": 42}, "0"),
    ({"id": "", "alarmId": 42, "callId": 99}, "42"),
    ({"alarmId": None, "callId": 99}, "99"),
])
def test_normalize_alarm_clue_uses_platform_alarm_id(fields, expected):
    event = normalize_alarm_event({**fields, "code": "A", "alarmtime": "2026-09-09 08:00:00"})
    assert event["event_id"] == f"alarm:{expected}"
    assert event["clue_tags"][0]["clue_id"] == expected


def test_normalize_alarm_keeps_pending_status_and_source_tag():
    event = normalize_alarm_event({
        "id": 12,
        "code": "5006A",
        "stationName": "海安监测站",
        "alarmtime": "2026-09-09 08:00:00",
        "ddRuleType": "供电报警",
        "content": "UPS 电源报警",
    })

    assert event["event_id"] == "alarm:12"
    assert event["event_status"] == "未研判"
    assert event["event_type"] == "待 AI 研判"
    assert event["clue_tags"][0]["tag_source"] == "子站报警"
    assert event["clue_tags"][0]["tag_name"] == "供电报警"
    assert event["event_trigger_type"] == "jiangsu.smart_event.alarm"
    assert event["clue_trigger_type"] == "jiangsu.smart_event.alarm.power"
    assert "疑似" not in event["initial_event_name"]


def test_normalize_alarm_parses_operations_api_us_datetime_and_station_code():
    event = normalize_alarm_event({
        "id": 161345,
        "stacode": "3011A",
        "positionName": "沛县汉源宾馆",
        "alarmtime": "9/9/2026 1:20:01 PM",
        "ddalarmstateName": "未处理",
        "content": "数据偏差：PM2.5 浓度异常",
    })

    assert event["site_id"] == "3011A"
    assert event["event_start_time"].startswith("2026-09-09T13:20:01")
    assert event["source_alarm_state"] == "未处理"


def test_normalize_alarm_uses_rule_type_when_content_is_not_descriptive():
    event = normalize_alarm_event({
        "id": 2,
        "stacode": "3011A",
        "positionName": "示例站点",
        "alarmtime": "2026-09-09 12:00:00",
        "content": "平台检测到异常",
        "ddRuleType": "断数报警",
    })

    assert event["primary_clue_tag"] == "断数报警"


def test_normalize_alarm_uses_v3_initial_naming_template():
    event = normalize_alarm_event({
        "id": 3,
        "code": "5006A",
        "stationName": "海安监测站",
        "alarmtime": "2026-09-09 08:00:00",
        "ddRuleType": "供电报警",
        "content": "UPS 电源报警",
    })

    assert event["initial_event_name"] == "海安监测站供电断数线索待研判事件"
    assert event["event_name"] == event["initial_event_name"]
    assert event["merged_alarm_ids"] == [event["event_id"]]
    assert len(event["evidence"]["alarms"]) == 1


class FakeAlarmTool:
    async def execute(self, **kwargs):
        return {"success": True, "data": [{"id": 1, "code": "A", "content": "仪器报警"}], "metadata": {"x": 1}}


class CapturingAlarmTool(FakeAlarmTool):
    def __init__(self):
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        return await super().execute(**kwargs)


class FailingAlarmTool:
    async def execute(self, **kwargs):
        return {"success": False, "summary": "平台暂不可用", "data": []}


class CapturingScheduledTaskService:
    def __init__(self):
        self.events = []
        self.force_retries = []

    async def publish_event(self, event, *, wait=False, force_retry=False):
        self.events.append((event, wait))
        self.force_retries.append(force_retry)
        return EventDispatchResult(
            matched_task_ids=["jiangsu_smart_event_ai_judgment"],
            accepted_task_ids=["jiangsu_smart_event_ai_judgment"],
        )


@pytest.mark.asyncio
async def test_service_filters_normalized_events(tmp_path):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
    )
    payload = await service.list_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
        keyword="仪器",
        refresh=False,
    )
    assert payload["total"] == 1
    assert payload["source"] == "alarm_adapter_store"
    assert payload["capabilities"]["platform_event_api"] is False


@pytest.mark.asyncio
async def test_sync_creates_one_pending_ai_task_per_new_event(tmp_path):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    first = await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
    )
    second = await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
    )

    assert len(first["created_tasks"]) == 1
    assert second["created_tasks"] == []
    tasks = service.list_tasks()
    assert len(tasks) == 1
    assert tasks[0]["event_id"] == "alarm:1"
    assert tasks[0]["status"] == "待执行"
    assert tasks[0]["conversation_id"].startswith("conversation:")


@pytest.mark.asyncio
async def test_last_sync_records_new_event_count(tmp_path):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
    )
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
    )
    last_sync = service._load_store()["last_sync"]
    assert last_sync["new_event_count"] == 0
    assert last_sync["new_event_ids"] == []


@pytest.mark.asyncio
async def test_smart_event_sync_queries_all_provincial_stations_without_fixed_codes(tmp_path):
    alarm_tool = CapturingAlarmTool()
    service = JiangsuSmartEventService(alarm_tool, data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09 00:00:00",
        end_time="2026-09-09 23:59:59",
    )

    assert alarm_tool.calls[0]["station_codes"] is None
    assert alarm_tool.calls[0]["station_type"] == "省控"


@pytest.mark.asyncio
async def test_sync_publishes_event_to_matching_scheduled_task(monkeypatch, tmp_path):
    scheduled = CapturingScheduledTaskService()
    monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service", lambda: scheduled)
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    result = await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
    )
    assert result["dispatches"][0]["accepted_task_ids"] == ["jiangsu_smart_event_ai_judgment"]
    assert scheduled.events[0][0].event_type == "jiangsu.smart_event.alarm"
    assert scheduled.events[0][0].payload["smart_event"]["event_id"] == "alarm:1"


@pytest.mark.asyncio
async def test_event_center_refresh_returns_store_first_and_syncs_in_background(monkeypatch, tmp_path):
    scheduled = CapturingScheduledTaskService()
    monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service", lambda: scheduled)
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)

    payload = await service.list_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
        refresh=True,
    )

    # The response renders the stored events immediately without waiting for
    # the upstream alarm API; the sync runs in the background task.
    assert payload["total"] == 0
    assert payload["source_metadata"]["sync"]["in_progress"] is True
    assert JiangsuSmartEventService._background_sync_task is not None
    await JiangsuSmartEventService._background_sync_task

    store = service._load_store()
    assert len(store["events"]) == 1
    assert scheduled.events == []
    assert service.list_tasks()[0]["status"] == "待执行"
    assert store["last_sync"]["new_event_count"] == 1
    assert store["last_sync"]["new_event_ids"] == ["alarm:1"]
    assert store["events"][0]["evidence_package"]["status"] == "success"


@pytest.mark.asyncio
async def test_background_sync_deduplicates_concurrent_triggers(tmp_path):
    class SlowAlarmTool(FakeAlarmTool):
        def __init__(self):
            self.calls = 0

        async def execute(self, **kwargs):
            import asyncio

            self.calls += 1
            await asyncio.sleep(0.05)
            return await super().execute(**kwargs)

    alarm_tool = SlowAlarmTool()
    service = JiangsuSmartEventService(alarm_tool, data_root=tmp_path)
    window = {"start_time": "2026-09-09T00:00:00+08:00", "end_time": "2026-09-09T23:59:59+08:00"}

    first = service.start_background_sync(**window)
    second = service.start_background_sync(**window)

    assert first["triggered"] is True
    assert second["triggered"] is False
    assert second["in_progress"] is True
    snapshot = await service.list_events(**window, refresh=False)
    assert snapshot["source_metadata"]["sync"]["in_progress"] is True
    await JiangsuSmartEventService._background_sync_task
    snapshot = await service.list_events(**window, refresh=False)
    assert snapshot["source_metadata"]["sync"]["in_progress"] is False
    assert alarm_tool.calls == 1
    assert JiangsuSmartEventService.background_sync_status()["in_progress"] is False


@pytest.mark.asyncio
async def test_manual_ai_judgment_dispatches_only_selected_event_with_evidence(monkeypatch, tmp_path):
    scheduled = CapturingScheduledTaskService()
    monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service", lambda: scheduled)
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
        dispatch_ai=False,
    )
    store = service._load_store()
    event = store["events"][0]
    event["evidence_package"] = {"sources": {"monitoring": {"status": "success", "data": []}}}
    event["evidence_fingerprint"] = _event_fingerprint(event)
    service._save_store(store)
    result = await service.run_ai_judgment(event["event_id"])

    assert result["task"]["event_id"] == event["event_id"]
    assert len(scheduled.events) == 1
    dispatched = scheduled.events[0][0]
    from app.utils.path_config import resolve_agent_path
    package = json.loads(resolve_agent_path(dispatched.payload["evidence_package_path"]).read_text())
    assert package["event_id"] == event["event_id"]
    assert package["sources"]["monitoring"]["status"] == "success"
    assert "evidence_package" not in dispatched.payload
    assert "evidence_package" not in dispatched.payload["smart_event"]
    assert service._load_store()["events"][0]["event_status"] == "未研判"


def test_create_task_requires_a_stored_event(tmp_path):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    with pytest.raises(KeyError):
        service.create_task("alarm:missing")






@pytest.mark.asyncio
async def test_list_uses_stale_store_when_alarm_api_is_temporarily_unavailable(tmp_path):
    writer = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    await writer.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
    )
    reader = JiangsuSmartEventService(FailingAlarmTool(), data_root=tmp_path)
    payload = await reader.list_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
    )
    # 响应先返回已存储事件，不等待上游；后台同步失败后把错误写入 last_sync。
    assert payload["events"][0]["event_id"] == "alarm:1"
    assert payload["source"] == "alarm_adapter_store"
    assert JiangsuSmartEventService._background_sync_task is not None
    await JiangsuSmartEventService._background_sync_task

    stale = await reader.list_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
        refresh=False,
    )
    assert stale["source"] == "alarm_adapter_store_stale"
    assert stale["capabilities"]["upstream_available"] is False
    assert stale["source_metadata"]["upstream_error"] == "平台暂不可用"
    assert stale["events"][0]["event_id"] == "alarm:1"


def test_config_round_trip(tmp_path):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    saved = service.save_config({"event_merge_window_minutes": 90})
    loaded = service.load_config()
    assert saved["event_merge_window_minutes"] == 90
    assert loaded["event_merge_window_minutes"] == 90
    assert json.loads(service.config_path.read_text(encoding="utf-8"))["version"] == 1


class SameDayAlarmsTool:
    """同站点同一天的两条告警。"""

    def __init__(self, rows=None):
        self.rows = rows or [
            {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "ddRuleType": "供电报警", "content": "UPS 电源报警"},
            {"id": 2, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 15:00:00", "ddRuleType": "仪器状态超上下限报警", "content": "SO2 分析仪故障报警"},
        ]

    async def execute(self, **kwargs):
        return {"success": True, "data": self.rows, "metadata": {}}


class FakeEvidenceFetcher:
    def __init__(self):
        self.fetched = []
        self.snapshots = []

    async def fetch(self, event, **kwargs):
        self.fetched.append(event.get("event_id"))
        self.snapshots.append(json.loads(json.dumps(event)))
        return {
            "schema_version": "jiangsu_smart_event_evidence/v1",
            "status": "success",
            "sources": {},
            "gaps": [],
        }


def _submit_result(summary, execution_id, *, same_cause=None, level=None):
    from app.services.task_review import submit_review
    fields = [{"key": "event_type", "label": "事件类型", "value": "疑似仪器故障"}]
    if level is not None:
        fields.append({"key": "suggested_level", "label": "等级", "value": level})
    if same_cause is not None:
        fields.append({"key": "same_cause", "label": "连续性", "value": str(same_cause).lower()})
    return submit_review({
        "subject_id": "alarm:1", "event_id": "alarm:1", "category": "智能事件",
        "title": "测试研判事件", "summary": summary, "decision": "needs_action", "comment": "核查仪器状态",
        "checks": [{"name": "证据一致性", "status": "pass", "basis": "设备日志"}],
        "sections": [{"title": "结论", "fields": fields}],
    }, {"task_id": "jiangsu_smart_event_ai_judgment", "task_name": "江苏智能事件AI研判", "execution_id": execution_id, "allow_archived_review_reopen": False})


def _finished_execution(response: str, *, execution_id: str = "exec:merge", same_cause=None, level=None) -> TaskExecution:
    _submit_result(response, execution_id, same_cause=same_cause, level=level)
    return TaskExecution(
        execution_id=execution_id,
        task_id="jiangsu_smart_event_ai_judgment",
        task_name="江苏智能事件AI研判",
        status=ExecutionStatus.SUCCESS,
        total_steps=1,
        event_id="unused",
        event_type="jiangsu.smart_event.alarm",
        steps=[
            StepExecution(
                step_id="task",
                status=ExecutionStatus.SUCCESS,
                agent_prompt="prompt",
                agent_response=response,
            )
        ],
    )


@pytest.mark.asyncio
async def test_same_site_same_day_alarms_merge_into_one_event(tmp_path):
    service = JiangsuSmartEventService(SameDayAlarmsTool(), data_root=tmp_path)
    result = await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
        dispatch_ai=False,
    )

    assert result["stored_event_count"] == 1
    store = service._load_store()
    event = store["events"][0]
    assert event["event_id"] == "alarm:1"
    assert event["clue_count"] == 2
    assert event["merged_alarm_ids"] == ["alarm:1", "alarm:2"]
    assert event["event_start_time"].startswith("2026-09-09T08:00:00")
    assert event["latest_occurrence_time"].startswith("2026-09-09T15:00:00")
    assert event["event_end_time"].startswith("2026-09-09T15:00:00")
    assert event["primary_clue_tag"] == "供电报警"
    assert event["initial_event_name"] == "示例站供电断数线索待研判事件"
    assert len(event["evidence"]["alarms"]) == 2
    # 合并后仍只有一张待执行任务卡，等待触发研判时分析完整事件。
    assert len(service.list_tasks()) == 1
    assert service.list_tasks()[0]["event_id"] == "alarm:1"


@pytest.mark.asyncio
async def test_cross_day_and_cross_site_alarms_stay_separate(tmp_path):
    tool = SameDayAlarmsTool(rows=[
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "content": "UPS 电源报警"},
        {"id": 2, "code": "B", "stationName": "邻站", "alarmtime": "2026-09-09 09:00:00", "content": "UPS 电源报警"},
        {"id": 3, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-10 08:00:00", "content": "UPS 电源报警"},
    ])
    service = JiangsuSmartEventService(tool, data_root=tmp_path)
    result = await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-10T23:59:59+08:00",
        dispatch_ai=False,
    )

    assert result["stored_event_count"] == 3
    assert len(service.list_tasks()) == 3


@pytest.mark.asyncio
async def test_unjudged_merge_reuses_single_task_card(tmp_path):
    service = JiangsuSmartEventService(SameDayAlarmsTool(rows=[
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "content": "UPS 电源报警"},
    ]), data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    service.alarm_tool = SameDayAlarmsTool()
    second = await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )

    assert second["merged_event_count"] == 1
    store = service._load_store()
    assert len(store["events"]) == 1
    assert store["events"][0]["clue_count"] == 2
    # 未研判事件不新增任务卡，沿用原待执行卡。
    assert len(service.list_tasks()) == 1
    assert "pending_delta" not in store["events"][0]


@pytest.mark.asyncio
async def test_merged_clues_on_judged_event_create_incremental_task(tmp_path):
    tool = SameDayAlarmsTool(rows=[
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "content": "UPS 电源报警"},
    ])
    service = JiangsuSmartEventService(tool, data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    service.apply_task_execution("alarm:1", build_jiangsu_smart_event_task(), _finished_execution("第一轮结论：疑似站房停电。"))

    tool.rows = tool.rows + [
        {"id": 3, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 15:00:00", "content": "SO2 分析仪故障报警"},
    ]
    result = await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )

    assert result["merged_event_count"] == 1
    store = service._load_store()
    event = store["events"][0]
    assert event["event_id"] == "alarm:1"
    assert event["clue_count"] == 2
    assert event["pending_delta"]["clue_ids"] == ["alarm:3:alarm"]
    tasks = service.list_tasks()
    assert len(tasks) == 2
    first, incremental = tasks[0], tasks[1]
    assert first["status"] == "已完成"
    assert incremental["status"] == "待执行"
    assert incremental["title"].startswith("AI增量研判：")
    assert incremental["continuity"]["mode"] == "incremental"
    assert incremental["continuity"]["base_task_id"] == first["task_id"]
    # 增量研判在之前的对话基础上继续。
    assert incremental["conversation_id"] == first["conversation_id"]


def _deviation_row(row_id, code, alarmtime, content=None):
    return {
        "id": row_id,
        "code": code,
        "stationName": "示例站",
        "alarmtime": alarmtime,
        "ddRuleType": "偏差报警",
        "content": content or "数据偏差：PM2.5浓度为42μg/m3，与50公里内站点均值60μg/m3相比较，偏差为30%，超出20%。",
    }


@pytest.mark.asyncio
async def test_deviation_alarms_do_not_create_events(tmp_path):
    tool = SameDayAlarmsTool(rows=[
        _deviation_row(1, "A", "2026-09-09 08:00:00"),
        _deviation_row(2, "A", "2026-09-09 09:00:00"),
    ])
    service = JiangsuSmartEventService(tool, data_root=tmp_path)
    result = await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
        dispatch_ai=False,
    )

    store = service._load_store()
    assert store["events"] == []
    assert service.list_tasks() == []
    assert result["deviation_clues"]["fetched"] == 2
    # 当日无事件桶，线索按丢弃计数，不落库。
    assert result["deviation_clues"]["dropped"] == 2
    assert result["deviation_clues"]["attached"] == 0
    assert store["last_sync"]["deviation_clues"]["dropped"] == 2
    assert store["last_deviation_sync"]["fetched"] == 2


@pytest.mark.asyncio
async def test_deviation_alarms_attach_as_compliance_clues_to_same_day_bucket(tmp_path):
    tool = SameDayAlarmsTool(rows=[
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "ddRuleType": "供电报警", "content": "UPS 电源报警"},
        _deviation_row(2, "A", "2026-09-09 10:00:00"),
    ])
    service = JiangsuSmartEventService(tool, data_root=tmp_path)
    result = await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
        dispatch_ai=False,
    )

    store = service._load_store()
    assert len(store["events"]) == 1
    event = store["events"][0]
    assert event["event_id"] == "alarm:1"
    assert event["primary_clue_tag"] == "供电报警"
    assert event["clue_count"] == 2
    assert result["deviation_clues"]["attached"] == 1
    assert result["deviation_clues"]["attached_sites"] == ["A"]
    deviation_tag = next(tag for tag in event["clue_tags"] if tag["tag_id"].startswith("compliance:偏差告警:"))
    assert deviation_tag["tag_source"] == "合规记录"
    assert deviation_tag["tag_category"] == "合规"
    assert deviation_tag["tag_name"] == "偏差报警"
    assert deviation_tag["compliance_source"] == "偏差告警"
    # 合规线索不参与事件起止计算，边界仍锚定真实告警。
    assert event["event_start_time"].startswith("2026-09-09T08:00:00")
    assert event["event_end_time"].startswith("2026-09-09T08:00:00")
    # 未研判桶仍是原一张待执行卡，挂靠不新增卡片。
    assert len(service.list_tasks()) == 1


@pytest.mark.asyncio
async def test_deviation_clue_on_judged_bucket_skips_incremental_task(tmp_path):
    tool = SameDayAlarmsTool(rows=[
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "ddRuleType": "供电报警", "content": "UPS 电源报警"},
    ])
    service = JiangsuSmartEventService(tool, data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    service.apply_task_execution("alarm:1", build_jiangsu_smart_event_task(), _finished_execution("第一轮结论：疑似站房停电。"))

    tool.rows = tool.rows + [_deviation_row(3, "A", "2026-09-09 15:00:00")]
    result = await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )

    assert result["merged_event_count"] == 0
    assert result["deviation_clues"]["attached"] == 1
    store = service._load_store()
    event = store["events"][0]
    assert event["clue_count"] == 2
    # 旁证线索不记 pending_delta、不建增量研判卡。
    assert "pending_delta" not in event
    tasks = service.list_tasks()
    assert len(tasks) == 1
    assert tasks[0]["status"] == "已完成"


@pytest.mark.asyncio
async def test_deviation_clue_dedup_on_resync(tmp_path):
    rows = [
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "ddRuleType": "供电报警", "content": "UPS 电源报警"},
        _deviation_row(2, "A", "2026-09-09 10:00:00"),
    ]
    service = JiangsuSmartEventService(SameDayAlarmsTool(rows=rows), data_root=tmp_path)
    window = {"start_time": "2026-09-09T00:00:00+08:00", "end_time": "2026-09-09T23:59:59+08:00"}
    await service.sync_alarm_events(**window, dispatch_ai=False)
    second = await service.sync_alarm_events(**window, dispatch_ai=False)

    assert second["deviation_clues"]["attached"] == 0
    assert second["deviation_clues"]["dropped"] == 0
    store = service._load_store()
    event = store["events"][0]
    assert event["clue_count"] == 2
    assert len([tag for tag in event["clue_tags"] if tag["tag_name"] == "偏差报警"]) == 1


def test_deviation_clue_detected_by_content_prefix_without_rule_type():
    event = normalize_alarm_event({
        "id": 9,
        "code": "A",
        "stationName": "示例站",
        "alarmtime": "2026-09-09 08:00:00",
        "content": "数据偏差：PM2.5浓度为9μg/m3，与50公里内站点均值21μg/m3相比较，偏差为12μg，超出限低偏差值12μg。",
    })

    from app.services.jiangsu_smart_event import _is_deviation_clue
    assert _is_deviation_clue(event)
    powered = normalize_alarm_event({
        "id": 10,
        "code": "A",
        "stationName": "示例站",
        "alarmtime": "2026-09-09 08:00:00",
        "ddRuleType": "供电报警",
        "content": "UPS 电源报警",
    })
    assert not _is_deviation_clue(powered)


def _prepare_card_with_dispatch(service, *, token, dispatched_at):
    store = service._load_store()
    card = next(item for item in store["tasks"] if item.get("task_type") == "ai_judgment")
    card["dispatch_token"] = token
    card["dispatched_at"] = dispatched_at
    card["status"] = "执行中"
    service._save_store(store)
    return card


@pytest.mark.asyncio
async def test_resumed_execution_with_stale_token_still_writes_back(tmp_path):
    """重启后恢复的执行带着旧 claim 快照 token，仍是卡片最新一轮，结果必须回填。"""

    service = JiangsuSmartEventService(SameDayAlarmsTool(rows=[
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "content": "UPS 电源报警"},
    ]), data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    card = _prepare_card_with_dispatch(service, token="token-retry", dispatched_at="2026-09-11T00:28:00+08:00")
    _submit_result("重启后恢复执行的研判结论。", "exec:resumed")
    execution = SimpleNamespace(
        execution_id="exec:resumed",
        event_attributes={
            "smart_event_task_id": card["task_id"],
            "smart_event_dispatch_token": "token-first-attempt",
        },
        status="success",
        started_at="2026-09-11T01:09:07",
        completed_at=datetime(2026, 9, 11, 1, 18, 22),
    )

    service.apply_task_execution("alarm:1", build_jiangsu_smart_event_task(), execution)

    store = service._load_store()
    event = store["events"][0]
    assert event["ai_judgment"]["execution_id"] == "exec:resumed"
    assert event["ai_judgment"]["final_response"] == "重启后恢复执行的研判结论。"
    updated_card = next(item for item in store["tasks"] if item["task_id"] == card["task_id"])
    assert updated_card["status"] == "已完成"


@pytest.mark.asyncio
async def test_execution_superseded_by_newer_dispatch_is_dropped(tmp_path):
    """卡片已重新派发（dispatched_at 晚于执行开始时间）时，迟到的旧结果必须丢弃。"""

    service = JiangsuSmartEventService(SameDayAlarmsTool(rows=[
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "content": "UPS 电源报警"},
    ]), data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    card = _prepare_card_with_dispatch(service, token="token-new-run", dispatched_at="2026-09-11T02:00:00+08:00")
    _submit_result("过期执行的结果。", "exec:stale")
    execution = SimpleNamespace(
        execution_id="exec:stale",
        event_attributes={
            "smart_event_task_id": card["task_id"],
            "smart_event_dispatch_token": "token-old-run",
        },
        status="success",
        started_at="2026-09-11T01:09:07",
        completed_at=datetime(2026, 9, 11, 1, 18, 22),
    )

    before = service.store_path.read_bytes()
    service.apply_task_execution("alarm:1", build_jiangsu_smart_event_task(), execution)

    assert service.store_path.read_bytes() == before
    store = service._load_store()
    assert not (store["events"][0].get("ai_judgment") or {}).get("final_response")
    updated_card = next(item for item in store["tasks"] if item["task_id"] == card["task_id"])
    assert updated_card["status"] == "执行中"


@pytest.mark.asyncio
async def test_incremental_dispatch_carries_continuity_context(tmp_path, monkeypatch):
    scheduled = CapturingScheduledTaskService()
    monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service", lambda: scheduled)
    tool = SameDayAlarmsTool(rows=[
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "content": "UPS 电源报警"},
    ])
    service = JiangsuSmartEventService(tool, data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    store = service._load_store()
    first_event = store["events"][0]
    first_card = store["tasks"][0]
    previous_facts = {"sources": {"monitoring": {"status": "success", "record_count": 1}},
                      "monitoring_hours": ["2026-09-09T08:00:00"], "instrument": []}
    first_card["input_evidence_facts"] = previous_facts
    service._save_store(store)
    service.apply_task_execution("alarm:1", build_jiangsu_smart_event_task(), _finished_execution("第一轮结论。"))
    assert service._load_store()["events"][0]["judged_evidence_facts"] == previous_facts
    # 同步直接派发路径也支持关闭防抖；默认等待与到期在调度测试中覆盖。
    service.save_config({"incremental_debounce_minutes": 0})
    tool.rows = tool.rows + [
        {"id": 3, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 16:00:00", "ddRuleType": "断数报警", "content": "数采仪离线"},
    ]
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=True
    )

    assert len(scheduled.events) == 1
    dispatched = scheduled.events[0][0]
    context = dispatched.payload["continuity_context"]
    assert context["mode"] == "incremental"
    assert context["previous_final_response"] == "第一轮结论。"
    assert [tag["tag_name"] for tag in context["new_clue_tags"]] == ["断数报警"]
    assert "same_cause" in context["instruction"]
    from app.utils.path_config import resolve_agent_path
    brief = resolve_agent_path(context["round_brief_path"]).read_text(encoding="utf-8")
    assert "第一轮结论。" in brief and "数采仪离线" in brief
    assert "证据事实差异" in brief
    # 新增线索下方直接附落库时的原始告警行，模型不必再去证据目录翻找。
    raw = next(line for line in brief.splitlines() if "原始告警行：" in line)
    assert raw.startswith("  - 原始告警行：id=3｜alarmtime=2026-09-09T16:00:00｜ddRuleType=断数报警｜content=数采仪离线"), brief
    assert set(raw.split("｜")) == {"  - 原始告警行：id=3", "alarmtime=2026-09-09T16:00:00", "ddRuleType=断数报警",
                                   "content=数采仪离线", "code=A", "stationName=示例站"}
    incremental_card = next(item for item in reversed(service._load_store()["tasks"])
                           if (item.get("continuity") or {}).get("mode") == "incremental")
    assert "input_evidence_facts" in incremental_card
    assert context["previous"]["event_type"] == "疑似仪器故障"
    assert resolve_agent_path(dispatched.payload["evidence_entry_path"]).is_file()


@pytest.mark.asyncio
async def test_apply_task_execution_continuity_same_cause_updates_base_card(tmp_path):
    tool = SameDayAlarmsTool(rows=[
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "content": "UPS 电源报警"},
    ])
    service = JiangsuSmartEventService(tool, data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    service.apply_task_execution("alarm:1", build_jiangsu_smart_event_task(), _finished_execution("第一轮结论。", execution_id="exec:1"))
    tool.rows = tool.rows + [
        {"id": 3, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 15:00:00", "content": "UPS 持续报警"},
    ]
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    service.apply_task_execution(
        "alarm:1", build_jiangsu_smart_event_task(),
        _finished_execution("第二轮结论：供电异常持续。", execution_id="exec:2", same_cause=True),
    )

    store = service._load_store()
    event = store["events"][0]
    assert event["event_status"] == "待复核"
    assert event["last_continuity_result"] == "same_cause"
    assert event["judgment_history"][0]["final_response"] == "第一轮结论。"
    assert event["ai_judgment"]["final_response"].startswith("第二轮结论")
    assert event["judged_clue_ids"] == ["alarm:1:alarm", "alarm:3:alarm"]
    assert "pending_delta" not in event
    base_card, incremental_card = store["tasks"][0], store["tasks"][1]
    assert incremental_card["continuity_result"] == "same_cause"
    # 同一原因延续：原待办任务卡片更新为最新结论。
    assert base_card["final_response"].startswith("第二轮结论")


@pytest.mark.asyncio
async def test_apply_task_execution_continuity_new_cause_keeps_base_card(tmp_path):
    tool = SameDayAlarmsTool(rows=[
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "content": "UPS 电源报警"},
    ])
    service = JiangsuSmartEventService(tool, data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    service.apply_task_execution("alarm:1", build_jiangsu_smart_event_task(), _finished_execution("第一轮结论。", execution_id="exec:1"))
    tool.rows = tool.rows + [
        {"id": 3, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 15:00:00", "content": "SO2 分析仪故障报警"},
    ]
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    service.apply_task_execution(
        "alarm:1", build_jiangsu_smart_event_task(),
        _finished_execution("第二轮结论：独立仪器故障。", execution_id="exec:2", same_cause=False),
    )

    store = service._load_store()
    event = store["events"][0]
    assert event["last_continuity_result"] == "new_cause"
    base_card, incremental_card = store["tasks"][0], store["tasks"][1]
    # 新事件：原任务卡片保留上一轮结论，增量卡为独立研判轮次。
    assert base_card["final_response"] == "第一轮结论。"
    assert incremental_card["continuity_result"] == "new_cause"
    assert incremental_card["final_response"].startswith("第二轮结论")


@pytest.mark.asyncio
async def test_sync_refetches_merged_bucket_before_ai_judgment(tmp_path, monkeypatch):
    scheduled = CapturingScheduledTaskService()
    monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service", lambda: scheduled)
    evidence = FakeEvidenceFetcher()
    tool = SameDayAlarmsTool(rows=[
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "content": "UPS 电源报警"},
    ])
    service = JiangsuSmartEventService(tool, data_root=tmp_path, evidence_fetcher=evidence)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    assert evidence.fetched == ["alarm:1"]
    assert scheduled.events == []
    await service.run_ai_judgment("alarm:1")
    assert len(evidence.fetched) == 1

    tool.rows = [
        {"id": 3, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 15:00:00", "content": "数采仪离线"},
    ]
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    assert evidence.fetched == ["alarm:1", "alarm:1"]
    assert evidence.snapshots[-1]["merged_alarm_ids"] == ["alarm:1", "alarm:3"]
    assert evidence.snapshots[-1]["event_end_time"].startswith("2026-09-09T15:00:00")
    await service.run_ai_judgment("alarm:1")

    # 合并后证据指纹失效：扩展时间窗口重新抓取，仍是同一个证据包文件。
    assert len(evidence.fetched) == 2
    event = service._load_store()["events"][0]
    assert event["evidence_fingerprint"] == _event_fingerprint(event)


STRUCTURED_RESPONSE = """研判结论：疑似 SO2 仪器故障，有数据影响，建议 P1。
关键证据：SO2 分析仪报警与恒值同时出现。
```json
{
  "event_type": "疑似仪器故障",
  "data_impact": "有数据影响",
  "suggested_level": "P1",
  "diagnosis_note": "SO2 分析仪报警与小时数据恒值同窗，其余因子正常，建议核查仪器状态与校准记录。",
  "manual_review_suggestion": "人工复核 SO2 分析仪流量与近期质控记录。",
  "disposal_suggestions": ["派单核查 SO2 分析仪", "复核校准记录"],
  "primary_evidence_tags": ["报警：仪器报警"],
  "supporting_evidence_tags": ["数据：SO2 恒值"],
  "compliance_explanation_result": "无合规记录",
  "data_analysis": {
    "station_series_analysis": "SO2 在事件窗口内持续恒值，其余因子正常波动。",
    "regional_comparison_analysis": "本站 SO2 明显低于周边站点。",
    "data_impact_assessment": "SO2 事件窗口内小时值建议标记无效。",
    "logic_direction_check": "仪器故障对应单污染物恒值，方向一致。"
  }
}
```"""








def test_legacy_store_merges_same_day_events_and_repoints_tasks(tmp_path):
    store_dir = tmp_path / "jiangsu_smart_events"
    store_dir.mkdir(parents=True)
    first = normalize_alarm_event({"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "ddRuleType": "供电报警", "content": "UPS 电源报警"})
    second = normalize_alarm_event({"id": 2, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 15:00:00", "ddRuleType": "仪器状态超上下限报警", "content": "SO2 分析仪故障报警"})
    second_task = {"task_id": "task:second", "event_id": "alarm:2", "task_type": "ai_judgment", "status": "待执行"}
    (store_dir / "store.json").write_text(json.dumps({
        "schema_version": "jiangsu_smart_events/v1",
        "events": [first, second],
        "tasks": [second_task],
    }, ensure_ascii=False), encoding="utf-8")

    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    store = service._load_store()

    assert len(store["events"]) == 1
    event = store["events"][0]
    assert event["event_id"] == "alarm:1"
    assert event["clue_count"] == 2
    assert set(event["merged_alarm_ids"]) == {"alarm:1", "alarm:2"}
    assert event["initial_event_name"] == "示例站供电断数线索待研判事件"
    assert [card["event_id"] for card in store["tasks"]] == ["alarm:1"]


@pytest.mark.asyncio
async def test_dispatch_order_moves_event_to_dispatching_state(tmp_path):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    actor = {"user_id": "u1", "username": "operator"}
    service.apply_task_execution("alarm:1", build_jiangsu_smart_event_task(), _finished_execution("待复核", execution_id="exec:before-dispatch"))
    event = service.dispatch_order(
        "alarm:1",
        title="现场核查喷淋作业",
        order_type="现场核查",
        urgency_type="Urgent",
        issued_types=["App", "SMS"],
        assignee="站点运维",
        description="核查喷淋位置与持续时间",
        actor=actor,
    )

    assert event["event_status"] == "待反馈"
    operation = event["operation_records"][-1]
    assert operation["action"] == "dispatch_order"
    assert operation["details"]["assignee"] == "站点运维"
    assert operation["details"]["urgency_type"] == "Urgent"
    assert operation["details"]["issued_types"] == ["App", "SMS"]
    review = _submit_result("结论", "exec:archive")
    service.apply_task_execution("alarm:1", build_jiangsu_smart_event_task(), _finished_execution("结论", execution_id="exec:archive"))
    from app.services.task_review import decide_review
    decide_review(review["review_id"], {"version": review["version"], "action": "confirm", "decision": "approve", "comment": "完成", "data_impact": []}, actor)
    with pytest.raises(ValueError, match="smart_event_archived"):
        service.dispatch_order("alarm:1", title="归档后不可派单", actor=actor)


def test_update_dispatch_draft_persists_override_and_clears_after_dispatch(tmp_path):
    from app.services.jiangsu_smart_event_workbench import dispatch_draft

    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    event = {
        "event_id": "EVT-DRAFT", "event_name": "草稿测试事件", "site_name": "甲站",
        "event_status": "待复核",
        "event_type": "疑似雾炮喷淋", "ai_event_type": "疑似雾炮喷淋",
        "clue_tags": [{"tag_name": "疑似雾炮喷淋"}],
        "ai_judgment": {"final_response": "原研判结论"},
        "ai_task_priority": "urgent",
        "event_start_time": "2026-12-10T08:00:00+08:00",
        "latest_occurrence_time": "2026-12-10T09:00:00+08:00",
        "updated_at": "2026-12-10T09:00:00+08:00",
        "operation_records": [],
    }
    service._save_store({"events": [event], "tasks": []})

    updated = service.update_dispatch_draft(
        "EVT-DRAFT",
        {
            "order_type": "雾炮喷淋报警", "urgency_type": "中等",
            "issued_types": ["App", "SMS"], "assignee": "张三",
            "title": "调整后的标题", "description": "调整后的工单内容",
        },
        actor={"user_id": "u1", "username": "operator"},
    )
    assert updated["dispatch_draft_override"]["order_type"] == "FogCannon"
    assert updated["dispatch_draft_updated_by"] == {"user_id": "u1", "username": "operator"}
    assert updated["dispatch_draft_updated_at"]
    draft = dispatch_draft(updated, None)
    assert draft["order_type"] == "FogCannon" and draft["order_type_label"] == "雾炮喷淋报警"
    assert draft["urgency_type"] == "Middle" and draft["title"] == "调整后的标题"
    assert draft["assignee"] == "张三" and draft["issued_types"] == ["App", "SMS"]
    assert draft["description"] == "调整后的工单内容"

    reloaded = service._load_store(event_ids={"EVT-DRAFT"})["events"][0]
    assert dispatch_draft(reloaded, None)["title"] == "调整后的标题"
    listed = next(item for item in service._load_list_store()["events"] if item["event_id"] == "EVT-DRAFT")
    assert listed["dispatch_draft_override"]["title"] == "调整后的标题"
    assert listed["dispatch_draft_updated_at"]

    with pytest.raises(ValueError, match="至少提供一项"):
        service.update_dispatch_draft("EVT-DRAFT", {})
    with pytest.raises(ValueError, match="报警类型"):
        service.update_dispatch_draft("EVT-DRAFT", {"order_type": "不存在"})

    dispatched = service.dispatch_order(
        "EVT-DRAFT", title="正式派单标题", order_type="FogCannon",
        urgency_type="Middle", issued_types=["App"], assignee="运维处置人员",
        description="正式工单内容", actor={"user_id": "u1", "username": "operator"},
    )
    assert "dispatch_draft_override" not in dispatched
    assert "dispatch_draft_updated_at" not in dispatched
    assert dispatch_draft(dispatched, None)["title"] == "甲站智能事件处置工单"
    with pytest.raises(ValueError, match="smart_event_already_dispatched"):
        service.update_dispatch_draft("EVT-DRAFT", {"title": "已派单后不可再改"})


def test_update_dispatch_draft_rejects_archived_and_non_dispatchable_events(tmp_path):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    base = {
        "event_name": "状态测试事件", "site_name": "乙站", "event_start_time": "2026-12-10T08:00:00+08:00",
        "latest_occurrence_time": "2026-12-10T09:00:00+08:00",
        "updated_at": "2026-12-10T09:00:00+08:00", "operation_records": [],
    }
    service._save_store({"events": [
        {**base, "event_id": "EVT-ARCHIVED", "event_status": "已归档", "archived": True},
        {**base, "event_id": "EVT-DISPATCHED", "event_status": "待反馈"},
        {**base, "event_id": "EVT-COMPLIANCE", "event_status": "待复核",
         "event_type": "合规运维核查", "ai_event_type": "合规运维核查"},
    ], "tasks": []})
    with pytest.raises(ValueError, match="smart_event_archived"):
        service.update_dispatch_draft("EVT-ARCHIVED", {"title": "归档后修改"})
    with pytest.raises(ValueError, match="smart_event_dispatch_not_allowed"):
        service.update_dispatch_draft("EVT-DISPATCHED", {"title": "待反馈不可改"})
    with pytest.raises(ValueError, match="smart_event_dispatch_type_not_allowed"):
        service.update_dispatch_draft("EVT-COMPLIANCE", {"title": "非可派单类型不可改"})
    with pytest.raises(ValueError, match="smart_event_dispatch_type_not_allowed"):
        service.dispatch_order("EVT-COMPLIANCE", title="非可派单类型不可派")


@pytest.mark.asyncio
async def test_platform_feedback_starts_incremental_round_and_replaces_conclusion(tmp_path):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path, evidence_fetcher=FakeEvidenceFetcher())
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    first_card = service.list_tasks()[0]
    service.apply_task_execution("alarm:1", build_jiangsu_smart_event_task(), _finished_execution("第一轮结论。", execution_id="exec:1"))

    # 人工不再直接提交事件反馈：反馈由平台工单完结回流写入，同样排队一轮增量研判。
    assert not hasattr(service, "submit_feedback")
    event = service.record_platform_order_sync(
        "alarm:1", work_order_code="FA2601", order_status="Finish",
        feedback="现场确认喷淋作业，已停用并提交照片。", attachments=["现场照片.jpg"],
    )

    assert event["event_status"] == "已反馈"
    assert event["operation_records"][-1]["action"] == "event_feedback"
    feedback_card = next(
        task for task in service._load_store()["tasks"]
        if task["event_id"] == "alarm:1" and task["task_type"] == "ai_judgment"
        and (task.get("continuity") or {}).get("reason") == "feedback"
    )
    # 反馈是增量对话：复用上一轮会话，标记反馈原因。
    assert feedback_card["conversation_id"] == first_card["conversation_id"]
    assert feedback_card["continuity"]["feedback"]["source"] == "platform_sync"
    assert feedback_card["continuity"]["feedback"]["attachments"] == ["现场照片.jpg"]

    # 反馈增量研判完成后：上一轮结论进入历史，新结论替换，状态保持已反馈。
    service.apply_task_execution(
        "alarm:1", build_jiangsu_smart_event_task(),
        _finished_execution("反馈复核后的更新结论。", execution_id="exec:2"),
    )
    store = service._load_store()
    event = store["events"][0]
    assert event["event_status"] == "已反馈"
    assert event["ai_judgment"]["final_response"] == "反馈复核后的更新结论。"
    assert event["judgment_history"][0]["final_response"] == "第一轮结论。"


@pytest.mark.asyncio
async def test_review_reject_auto_queues_incremental_rerun_with_human_baseline(tmp_path, monkeypatch):
    # 退回重跑钩子经 task_review_hooks 注册表触发；直调 decide_review 的测试
    # 用 monkeypatch 作用域注册真实监听器（与 lifecycle 注册点行为一致）。
    from app.services import task_review_hooks as hooks_mod
    from app.services import jiangsu_task_review_hooks as jiangsu_hooks
    monkeypatch.setattr(
        hooks_mod,
        "_decision_listeners",
        [jiangsu_hooks._sync_evidence_listener, jiangsu_hooks._reject_rerun_listener],
    )
    scheduled = CapturingScheduledTaskService()
    monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service", lambda: scheduled)
    # 退回钩子在 task_review 内部新建 service，走默认数据目录，须指向测试目录。
    monkeypatch.setattr("app.services.jiangsu_smart_event.get_data_registry", lambda: tmp_path)
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path, evidence_fetcher=FakeEvidenceFetcher())
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    first_card = service.list_tasks()[0]
    service.apply_task_execution(
        "alarm:1", build_jiangsu_smart_event_task(),
        _finished_execution("第一轮结论：数据异常待研判。", execution_id="exec:1"),
    )
    from app.services.task_review import decide_review, load_review

    event = service._load_store()["events"][0]
    review = load_review(event["review_id"])

    # 审核员退回修改：人工判定为外界环境影响。
    decide_review(review["review_id"], {
        "version": review["version"], "action": "reject", "decision": "reject",
        "comment": "判定为外界环境影响，更新结论。", "data_impact": [],
    }, {"user_id": "u1", "username": "reviewer"})

    store = service._load_store()
    event = store["events"][0]
    assert load_review(event["review_id"])["status"] == "rejected"
    assert event["event_status"] == "待复核"
    # 退回自动排队增量研判卡：复用上一轮会话，携带人工判定作为权威基准。
    rerun = store["tasks"][-1]
    assert rerun["status"] == "待执行"
    assert rerun["conversation_id"] == first_card["conversation_id"]
    assert rerun["continuity"]["reason"] == "feedback"
    assert rerun["continuity"]["feedback"]["source"] == "review_reject"
    assert rerun["continuity"]["feedback"]["feedback"] == "判定为外界环境影响，更新结论。"
    assert rerun["continuity"]["feedback"]["human_decision"]["decision"] == "reject"
    assert event["operation_records"][-1]["action"] == "event_feedback"
    assert event["operation_records"][-1]["details"]["source"] == "review_reject"

    # 派发时的增量指令以人工判定为权威基准。
    await service._dispatch_pending_tasks(service._load_store(event_ids={"alarm:1"}), event_ids={"alarm:1"})
    dispatched = scheduled.events[-1][0]
    context = dispatched.payload["continuity_context"]
    assert context["feedback"]["source"] == "review_reject"
    assert context["feedback"]["human_decision"]["comment"] == "判定为外界环境影响，更新结论。"
    assert "人工判定意见是权威基准" in context["instruction"]

    # 增量轮完成后：新结论按人工基准替换旧结论，事件回到待复核等待再次审核。
    service.apply_task_execution(
        "alarm:1", build_jiangsu_smart_event_task(),
        _finished_execution("按人工判定更新：疑似外界环境影响。", execution_id="exec:reject-1"),
    )
    event = service._load_store()["events"][0]
    assert event["event_status"] == "待复核"
    assert event["ai_judgment"]["final_response"] == "按人工判定更新：疑似外界环境影响。"
    assert event["judgment_history"][0]["final_response"] == "第一轮结论：数据异常待研判。"
    assert load_review(event["review_id"])["status"] == "pending_review"


@pytest.mark.asyncio
async def test_manual_rerun_starts_fresh_conversation_and_cancels_stale_cards(tmp_path, monkeypatch):
    scheduled = CapturingScheduledTaskService()
    monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service", lambda: scheduled)
    tool = SameDayAlarmsTool(rows=[
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "content": "UPS 电源报警"},
    ])
    service = JiangsuSmartEventService(tool, data_root=tmp_path, evidence_fetcher=FakeEvidenceFetcher())
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    first_card = service.list_tasks()[0]
    service.apply_task_execution("alarm:1", build_jiangsu_smart_event_task(), _finished_execution("第一轮结论。", execution_id="exec:1"))
    # 合并新线索挂起一张增量卡。
    tool.rows = tool.rows + [
        {"id": 3, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 15:00:00", "content": "数采仪离线"},
    ]
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    incremental = service.list_tasks()[-1]
    assert incremental["status"] == "待执行"

    # 人工“AI 重新研判”：全新会话，增量卡被取消。
    result = await service.run_ai_judgment("alarm:1")

    fresh = result["task"]
    assert fresh["conversation_id"] != first_card["conversation_id"]
    assert "continuity" not in fresh
    assert fresh["title"].startswith("AI研判：")
    store = service._load_store()
    statuses = {card["task_id"]: card["status"] for card in store["tasks"]}
    assert statuses[incremental["task_id"]] == "已取消"
    # 全新研判的派发不带增量上下文。
    dispatched = scheduled.events[-1][0]
    assert scheduled.force_retries[-1] is True
    assert dispatched.payload["continuity_context"] is None
    # 完成后旧结论被替换进历史。
    service.apply_task_execution("alarm:1", build_jiangsu_smart_event_task(), _finished_execution("全新结论。", execution_id="exec:3"))
    event = service._load_store()["events"][0]
    assert event["event_status"] == "待复核"
    assert event["ai_judgment"]["final_response"] == "全新结论。"
    assert event["judgment_history"][0]["final_response"] == "第一轮结论。"


@pytest.mark.asyncio
async def test_manual_rerun_on_unjudged_event_without_pending_card_starts_new_round(tmp_path, monkeypatch):
    """未研判的事件只剩「已完成」的卡时，人工重判同样开新一轮。

    2026-12-28 实例：研判结论回写被回扫覆盖，卡片「已完成」而事件「未研判」，
    人工重判既找不到可复用的卡也不新建，直接报错。
    """
    scheduled = CapturingScheduledTaskService()
    monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service", lambda: scheduled)
    tool = SameDayAlarmsTool(rows=[
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00", "content": "UPS 电源报警"},
    ])
    service = JiangsuSmartEventService(tool, data_root=tmp_path, evidence_fetcher=FakeEvidenceFetcher())
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    first_card = service.list_tasks()[0]
    store = service._load_store()
    for card in store["tasks"]:
        card["status"] = "已完成"
    service._save_store(store)
    assert service._load_store()["events"][0]["event_status"] == "未研判"

    result = await service.run_ai_judgment("alarm:1")

    cards = {card["task_id"]: card for card in service._load_store()["tasks"]}
    fresh = cards[result["task"]["task_id"]]
    assert fresh["task_id"] != first_card["task_id"]
    assert fresh["rerun_of_task_id"] == first_card["task_id"]
    assert "continuity" not in fresh
    assert cards[first_card["task_id"]]["status"] == "已完成"
    assert scheduled.events[-1][0].attributes["smart_event_task_id"] == fresh["task_id"]




def test_smart_event_task_disables_execution_history():
    task = build_jiangsu_smart_event_task()
    assert task.event_type == "jiangsu.smart_event.alarm"
    assert task.history_learning.enabled is False
    assert task.history_learning.active_retrieval_enabled is False


@pytest.mark.asyncio
async def test_submitted_review_is_persisted_to_event_detail(tmp_path, monkeypatch):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00",
        end_time="2026-09-09T23:59:59+08:00",
    )
    monkeypatch.setattr("app.services.jiangsu_smart_event.get_data_registry", lambda: tmp_path)
    task = build_jiangsu_smart_event_task()
    execution = TaskExecution(
        execution_id="exec:1",
        task_id=task.task_id,
        task_name=task.name,
        status=ExecutionStatus.SUCCESS,
        total_steps=1,
        event_id="alarm:1",
        event_type="jiangsu.smart_event.alarm",
        steps=[
            StepExecution(
                step_id="task",
                status=ExecutionStatus.SUCCESS,
                agent_prompt="prompt",
                agent_response="研判结论：建议核查仪器状态和校准记录。",
            )
        ],
    )
    _submit_result("研判结论：来自通用提交而非最终回复", execution.execution_id)
    await persist_scheduled_task_result(
        task,
        TaskEvent(event_id="alarm:1", event_type="jiangsu.smart_event.alarm"),
        execution,
    )
    event = service._load_store()["events"][0]
    assert event["event_status"] == "待复核"
    assert event["ai_judgment"]["final_response"].startswith("研判结论")
    assert event["ai_diagnosis_note"] == event["ai_judgment"]["final_response"]


# ---------------------------------------------------------------------------
# Phase 4: NAMING_LABELS extension & normalize_compliance_tag
# ---------------------------------------------------------------------------


def test_naming_labels_covers_new_tag_types():
    assert NAMING_LABELS["站点级断数"] == "供电断数"
    assert NAMING_LABELS["多仪器断数"] == "公共系统报警"
    assert NAMING_LABELS["单仪器断数"] == "仪器报警"
    assert NAMING_LABELS["浓度超限"] == "超限报警"
    assert NAMING_LABELS["预警超限"] == "超限报警"
    assert NAMING_LABELS["数据突升"] == "数据异常"
    assert NAMING_LABELS["离群异常"] == "数据异常"
    assert NAMING_LABELS["恒值异常"] == "数据异常"
    assert NAMING_LABELS["负值或无效值"] == "数据异常"
    assert NAMING_LABELS["人员进入采样区"] == "人员进入采样区"
    assert NAMING_LABELS["雾炮喷淋"] == "雾炮喷淋"


def test_primary_tag_ranks_station_level_missing_above_instrument_alarm():
    unjudged_bucket = {
        "clue_tags": [
            {"tag_id": "t1", "tag_name": "站点级断数", "tag_category": "断数"},
            {"tag_id": "t2", "tag_name": "仪器报警", "tag_category": "告警"},
        ],
        "primary_clue_tag": None,
        "event_name": None,
        "clue_count": 2,
    }
    priority = ["人员进入采样区", "雾炮喷淋", "供电断数", "公共系统报警", "站房环境",
                "仪器报警", "超限报警", "数据异常"]
    primary = _primary_tag(unjudged_bucket["clue_tags"], priority)
    assert primary is not None
    assert primary["tag_name"] == "站点级断数"


def test_primary_tag_ignores_compliance_clues_attached_before_the_alarm():
    # 挂靠的偏差合规线索早于真实告警，且与它并列（都不在优先级表里）。
    compliance = {"tag_id": "compliance:偏差告警:偏差报警:alarm:9", "tag_source": "合规记录",
                  "tag_category": "合规", "tag_name": "偏差报警", "tag_start_time": "2026-12-23T00:20:01"}
    alarm = {"tag_id": "alarm:192341:alarm", "tag_source": "子站报警", "tag_category": "报警",
             "tag_name": "仪器状态超上下限报警", "tag_start_time": "2026-12-23T18:00:00"}
    priority = ["人员进入采样区", "雾炮喷淋", "供电断数", "公共系统报警", "站房环境",
                "仪器报警", "超限报警", "数据异常"]

    assert _primary_tag([compliance, alarm], priority)["tag_name"] == "仪器状态超上下限报警"
    assert _primary_tag([compliance], priority) is None


def test_normalize_compliance_tag_work_order_matches_keywords():
    row = {"orderType": "维修", "orderTitle": "分析仪更换", "workingOrderCode": "WO-2026-001"}
    tag = normalize_compliance_tag(row, source_hint="工单")
    assert tag is not None
    assert tag["tag_name"] == "维修记录"
    assert tag["tag_source"] == "合规记录"
    assert tag["tag_display_text"] == "合规：维修记录（分析仪更换）"
    assert "WO-2026-001" in tag["tag_id"]


def test_normalize_compliance_tag_calibration():
    row = {"missionName": "季度校准与质控比对", "id": "qc-1"}
    tag = normalize_compliance_tag(row, source_hint="质控")
    assert tag is not None
    assert tag["tag_name"] == "校准记录"


def test_normalize_compliance_tag_door_defaults_to_visit():
    row = {"personName": "张三", "eventType": "刷卡"}
    tag = normalize_compliance_tag(row, source_hint="门禁")
    assert tag is not None
    assert tag["tag_name"] == "进站记录"


def test_normalize_compliance_tag_unmatched_returns_none():
    row = {"orderType": "其他", "orderTitle": "随机内容"}
    tag = normalize_compliance_tag(row, source_hint="工单")
    assert tag is None


# ---------------------------------------------------------------------------
# Phase 4: _attach_tags_to_bucket
# ---------------------------------------------------------------------------


def test_attach_tags_deduplicates_by_tag_id(tmp_path):
    tool = SameDayAlarmsTool()
    service = JiangsuSmartEventService(tool, data_root=tmp_path, evidence_fetcher=FakeEvidenceFetcher())
    store = service._load_store()
    bucket = {
        "event_id": "evt-1", "site_name": "示例站", "site_id": "A",
        "alarm_time": "2026-09-09T08:00:00+08:00",
        "event_start_time": "2026-09-09T08:00:00+08:00", "event_end_time": "2026-09-09T08:00:00+08:00",
        "clue_tags": [{"tag_id": "existing-1", "tag_name": "仪器报警", "tag_category": "告警"}],
        "primary_clue_tag": "仪器报警", "clue_count": 1,
        "event_status": "未研判", "created_at": "2026-09-09T08:00:00+08:00", "updated_at": "2026-09-09T08:00:00+08:00",
    }
    store["events"] = [bucket]
    service._save_store(store)

    tags = [
        {"tag_id": "existing-1", "tag_name": "仪器报警", "tag_category": "告警", "tag_source": "告警"},
        {"tag_id": "new-compliance", "tag_name": "维修记录", "tag_category": "合规", "tag_source": "合规记录",
         "tag_start_time": "2026-09-09 10:00:00", "tag_end_time": "2026-09-09 10:00:00",
         "tag_object": "分析仪更换", "tag_confidence": None, "clue_id": "new-compliance",
         "tag_display_text": "合规：维修记录"},
    ]
    added = service._attach_tags_to_bucket(store, bucket, tags)
    assert added == ["new-compliance"]
    assert len(bucket["clue_tags"]) == 2


def test_attach_tags_pending_delta_on_judged_bucket(tmp_path):
    tool = SameDayAlarmsTool()
    service = JiangsuSmartEventService(tool, data_root=tmp_path, evidence_fetcher=FakeEvidenceFetcher())
    store = service._load_store()
    bucket = {
        "event_id": "evt-2", "site_name": "B站", "site_id": "B",
        "alarm_time": "2026-09-09T08:00:00+08:00",
        "event_start_time": "2026-09-09T08:00:00+08:00", "event_end_time": "2026-09-09T08:00:00+08:00",
        "clue_tags": [{"tag_id": "t1", "tag_name": "仪器报警"}],
        "primary_clue_tag": "仪器报警", "clue_count": 1,
        "event_status": "AI 已研判", "created_at": "2026-09-09T08:00:00+08:00", "updated_at": "2026-09-09T08:00:00+08:00",
    }
    store["events"] = [bucket]
    service._save_store(store)

    tags = [{"tag_id": "det:site:comp:maint", "tag_name": "维修记录", "tag_category": "合规",
             "tag_source": "合规记录", "tag_display_text": "合规：维修记录"}]
    added = service._attach_tags_to_bucket(store, bucket, tags)
    assert added == ["det:site:comp:maint"]
    assert bucket["pending_delta"]["clue_ids"] == ["det:site:comp:maint"]
    assert len(store["tasks"]) == 1
    assert store["tasks"][0]["task_type"] == "ai_judgment"
    assert store["tasks"][0]["event_id"] == "evt-2"


def test_attach_tags_no_new_cards_when_active_card_exists(tmp_path):
    tool = SameDayAlarmsTool()
    service = JiangsuSmartEventService(tool, data_root=tmp_path, evidence_fetcher=FakeEvidenceFetcher())
    store = service._load_store()
    bucket = {
        "event_id": "evt-3", "site_name": "C站", "site_id": "C",
        "alarm_time": "2026-09-09T08:00:00+08:00",
        "event_start_time": "2026-09-09T08:00:00+08:00", "event_end_time": "2026-09-09T08:00:00+08:00",
        "clue_tags": [{"tag_id": "t1", "tag_name": "仪器报警"}],
        "primary_clue_tag": "仪器报警", "clue_count": 1,
        "event_status": "AI 已研判", "created_at": "2026-09-09T08:00:00+08:00", "updated_at": "2026-09-09T08:00:00+08:00",
    }
    store["events"] = [bucket]
    store["tasks"] = [{"event_id": "evt-3", "task_type": "ai_judgment", "status": "执行中"}]
    service._save_store(store)

    tags = [{"tag_id": "det:new", "tag_name": "维修记录", "tag_category": "合规",
             "tag_source": "合规记录", "tag_display_text": "合规：维修记录"}]
    added = service._attach_tags_to_bucket(store, bucket, tags)
    assert len(added) == 1
    task_count = len([t for t in store["tasks"] if t.get("event_id") == "evt-3"])
    assert task_count == 1  # the pre-existing active card, no new one


# ---------------------------------------------------------------------------
# Phase 4: sync_compliance_clues
#
# 假工具按真实工具的返回契约造数据：工单列表行带 stationCodeStr / orderTypeStr，
# 质控行带 stationCode / qcType，门禁适配器返回 {list, pageNo, pageSize, total} 分页对象。
# 2026-12-23 前这里的假数据与被测代码的假设自洽、却与真实工具不符，合规挂靠上线后
# 恒为 0 而测试全绿。
# ---------------------------------------------------------------------------


class FakeStationRowsTool:
    """按请求的站点编码过滤行，与真实工具只返回所查站点记录的行为一致。"""

    _station_key = "stationCodeStr"

    def __init__(self, rows=None, result=None):
        self.rows = rows or []
        self.result = result
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        if self.result is not None:
            return self.result
        codes = set(kwargs.get("station_codes") or [])
        rows = [row for row in self.rows if str(row.get(self._station_key) or "") in codes]
        return {"status": "success", "success": True, "data": rows, "metadata": {}}


class FakeWorkOrderTool(FakeStationRowsTool):
    _station_key = "stationCodeStr"


class FakeQcTool(FakeStationRowsTool):
    _station_key = "stationCode"


def paged_door_result(rows):
    """JiangsuLegacyEvidenceAdapter.door_records 的真实形态：行在 data["list"]。"""
    return {"status": "success" if rows else "empty", "success": True,
            "data": {"list": rows, "pageNo": 1, "pageSize": 1000, "total": len(rows)}, "metadata": {}}


class FakeDoorAdapter:
    def __init__(self, rows=None, result=None):
        self.rows = rows or []
        self.result = result
        self.calls = []

    async def door_records(self, **kwargs):
        self.calls.append(kwargs)
        if self.result is not None:
            return self.result
        return paged_door_result(self.rows)


class FakeEvidenceFetcherWithTools(FakeEvidenceFetcher):
    def __init__(self, work_orders=None, qc_rows=None, door_rows=None,
                 work_order_result=None, qc_result=None, door_result=None):
        super().__init__()
        self.work_order_tool = FakeWorkOrderTool(work_orders or [], work_order_result)
        self.qc_history_tool = FakeQcTool(qc_rows or [], qc_result)
        self.legacy_adapter = FakeDoorAdapter(door_rows or [], door_result)


def inspection_plan_row(station="A", code="IF20260909001"):
    """平台工单列表行：orderType 是枚举码，中文类型在 orderTypeStr，站点在 stationCodeStr。"""
    return {"workingOrderCode": code, "orderType": "Check", "orderTypeStr": "巡检单",
            "orderTitle": "计划任务单", "stationCodeStr": station, "stationName": "示例站",
            "createTime": "2026-09-09 09:55:00"}


def door_row(person, event_time="2026-09-09 09:54:12", event_id="E1"):
    """门禁适配器脱敏后的行（_DOOR_SAFE_KEYS）。"""
    return {"eventId": event_id, "devName": "站房门", "doorName": "前门", "eventTime": event_time,
            "eventName": "进站", "eventType": 1, "inAndOutType": 1, "personName": person}


def _seed_buckets(service, station_codes, day="2026-09-09"):
    store = service._load_store()
    store["events"] = [
        {"event_id": f"alarm:{code}", "site_id": code, "site_name": f"站点{code}",
         "event_start_time": f"{day}T08:00:00+08:00", "event_end_time": f"{day}T08:00:00+08:00",
         "clue_tags": [{"tag_id": f"alarm:{code}:alarm", "tag_source": "子站报警", "tag_category": "报警",
                        "tag_name": "仪器状态超上下限报警", "tag_start_time": f"{day}T08:00:00+08:00"}],
         "primary_clue_tag": "仪器状态超上下限报警", "clue_count": 1,
         "event_status": "未研判", "created_at": f"{day}T08:00:00+08:00", "updated_at": f"{day}T08:00:00+08:00"}
        for code in station_codes
    ]
    service._save_store(store)


def test_normalize_compliance_tag_reads_platform_order_list_row():
    # 平台工单列表行：orderType 是枚举码，中文类型在 orderTypeStr。
    row = {"workingOrderCode": "IF20260909001", "orderType": "Check", "orderTypeStr": "巡检单",
           "orderTitle": "计划任务单", "stationCodeStr": "3009A"}
    tag = normalize_compliance_tag(row, source_hint="工单")
    assert tag is not None
    assert tag["tag_name"] == "进站记录"
    assert "IF20260909001" in tag["tag_id"]


@pytest.mark.asyncio
async def test_sync_compliance_clues_attaches_to_matching_bucket(tmp_path):
    work_orders = [inspection_plan_row(station="A")]
    evidence = FakeEvidenceFetcherWithTools(work_orders=work_orders)
    service = JiangsuSmartEventService(SameDayAlarmsTool(), data_root=tmp_path, evidence_fetcher=evidence)
    _seed_buckets(service, ["A"])

    await service.collect_event_evidence("alarm:A")
    result = await service.sync_compliance_clues(date="2026-09-09")
    assert result["status"] == "synced"
    assert result["errors"] == []
    assert result["attached"] == 1
    assert result["stations"] == 1
    assert result["sources"]["工单"] == {"fetched": 1, "matched": 1}
    assert result["evidence"] == {"collected": 1, "failed": 0}
    assert evidence.fetched == ["alarm:A", "alarm:A"]
    assert evidence.snapshots[-1]["clue_tags"][-1]["tag_name"] == "进站记录"
    assert evidence.snapshots[-1]["primary_clue_tag"] == "仪器状态超上下限报警"
    repeated = await service.sync_compliance_clues(date="2026-09-09")
    assert repeated["evidence"]["collected"] == 0

    reloaded = service._load_store()
    reloaded_bucket = reloaded["events"][0]
    assert len(reloaded_bucket["clue_tags"]) == 2
    assert reloaded_bucket["clue_tags"][-1]["tag_name"] == "进站记录"
    # 挂靠的合规线索不改写主线索与事件名。
    assert reloaded_bucket["primary_clue_tag"] == "仪器状态超上下限报警"


@pytest.mark.asyncio
async def test_sync_compliance_clues_reads_paged_door_records_per_person(tmp_path):
    door_rows = [door_row("张三", event_time="2026-09-09 09:54:12", event_id="E1"),
                 door_row("张三", event_time="2026-09-09 11:20:40", event_id="E2"),
                 door_row("李四", event_time="2026-09-09 10:05:00", event_id="E3")]
    evidence = FakeEvidenceFetcherWithTools(door_rows=door_rows)
    service = JiangsuSmartEventService(SameDayAlarmsTool(), data_root=tmp_path, evidence_fetcher=evidence)
    _seed_buckets(service, ["A"])

    result = await service.sync_compliance_clues(date="2026-09-09")

    assert result["sources"]["门禁"] == {"fetched": 3, "matched": 2}
    assert result["attached"] == 2
    names = sorted(tag["tag_object"] for tag in service._load_store()["events"][0]["clue_tags"]
                   if tag["tag_source"] == "合规记录")
    assert names == ["张三", "李四"]


@pytest.mark.asyncio
async def test_sync_compliance_clues_batches_stations_and_uses_tool_time_format(tmp_path):
    codes = [f"S{index:02d}" for index in range(1, 12)]
    evidence = FakeEvidenceFetcherWithTools(
        work_orders=[inspection_plan_row("S11", "IF20260909011")],
        qc_rows=[{"id": 7, "stationCode": "S01", "qcType": "零点检查", "createTime": "2026-09-09 00:10:00"}],
    )
    service = JiangsuSmartEventService(SameDayAlarmsTool(), data_root=tmp_path, evidence_fetcher=evidence)
    _seed_buckets(service, codes)

    result = await service.sync_compliance_clues(date="2026-09-09")

    # 工具单次最多 10 个站：11 个站要分两批，且不能漏站。
    for tool in (evidence.work_order_tool, evidence.qc_history_tool):
        batches = [call["station_codes"] for call in tool.calls]
        assert [len(batch) for batch in batches] == [10, 1]
        assert sorted(code for batch in batches for code in batch) == codes
        assert all(call["start_time"] == "2026-09-09 00:00:00" for call in tool.calls)
        assert all(call["end_time"] == "2026-09-09 23:59:59" for call in tool.calls)
    # 不传 order_types 时工具默认只查故障单，巡检等计划工单会被漏掉。
    assert all(call["order_types"] == [] for call in evidence.work_order_tool.calls)
    assert sorted(call["station_code"] for call in evidence.legacy_adapter.calls) == codes
    assert result["attached"] == 1
    assert result["attached_sites"] == ["S11"]
    # 自动质控任务名（零点/跨度检查）不在现行关键词规则内：如实计入取数、不挂靠。
    assert result["sources"]["质控"] == {"fetched": 1, "matched": 0}


@pytest.mark.asyncio
async def test_sync_compliance_clues_reports_source_failures(tmp_path):
    evidence = FakeEvidenceFetcherWithTools(
        door_rows=[door_row("张三")],
        work_order_result={"status": "failed", "success": False, "data": None, "summary": "故障工单查询失败：平台超时"},
        qc_result={"status": "failed", "success": False, "data": None, "error": "3002A：naive/aware"},
    )
    service = JiangsuSmartEventService(SameDayAlarmsTool(), data_root=tmp_path, evidence_fetcher=evidence)
    _seed_buckets(service, ["A"])

    result = await service.sync_compliance_clues(date="2026-09-09")

    assert result["status"] == "partial"
    assert result["sources"] == {"门禁": {"fetched": 1, "matched": 1}}
    assert any(error.startswith("工单：") and "平台超时" in error for error in result["errors"])
    assert any(error.startswith("质控：") and "naive/aware" in error for error in result["errors"])
    assert service._load_store()["last_compliance_sync"]["errors"] == result["errors"]


@pytest.mark.asyncio
async def test_sync_compliance_clues_all_sources_failed_is_not_reported_as_synced(tmp_path):
    # 门禁适配器失败时只带 summary、不带 error（见 JiangsuLegacyEvidenceAdapter.door_records）。
    evidence = FakeEvidenceFetcherWithTools(
        work_order_result={"status": "failed", "success": False, "data": None, "summary": "平台不可用"},
        qc_result={"status": "failed", "success": False, "data": None, "error": "naive/aware"},
        door_result={"success": False, "status": "failed", "summary": "门禁记录查询失败：超时",
                     "record_count": 0, "data": None},
    )
    service = JiangsuSmartEventService(SameDayAlarmsTool(), data_root=tmp_path, evidence_fetcher=evidence)
    _seed_buckets(service, ["A"])

    result = await service.sync_compliance_clues(date="2026-09-09")

    assert result["status"] == "failed"
    assert result["sources"] == {}
    assert result["attached"] == 0
    assert sorted(error.split("：", 1)[0] for error in result["errors"]) == ["工单", "质控", "门禁 A"]


@pytest.mark.asyncio
async def test_sync_compliance_clues_skips_missing_buckets(tmp_path):
    work_orders = [inspection_plan_row(station="Z")]
    evidence = FakeEvidenceFetcherWithTools(work_orders=work_orders)
    service = JiangsuSmartEventService(SameDayAlarmsTool(), data_root=tmp_path, evidence_fetcher=evidence)
    result = await service.sync_compliance_clues(date="2026-09-09")
    assert result["attached"] == 0
    assert result["stations"] == 0


@pytest.mark.asyncio
async def test_sync_compliance_clues_unmatched_orders_not_attached(tmp_path):
    work_orders = [{"workingOrderCode": "WO-003", "orderType": "Fault", "orderTypeStr": "故障单",
                    "orderTitle": "随机任务", "stationCodeStr": "A"}]
    evidence = FakeEvidenceFetcherWithTools(work_orders=work_orders)
    service = JiangsuSmartEventService(SameDayAlarmsTool(), data_root=tmp_path, evidence_fetcher=evidence)
    _seed_buckets(service, ["A"])

    result = await service.sync_compliance_clues(date="2026-09-09")
    assert result["attached"] == 0
    assert result["sources"]["工单"] == {"fetched": 1, "matched": 0}


# ---------------------------------------------------------------------------
# Phase 4: fetcher integration — alarm sync calls compliance sync
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_alarm_sync_fetcher_calls_compliance_sync(tmp_path, monkeypatch):
    from app.fetchers.jiangsu_smart_event_alarm_sync import JiangsuSmartEventAlarmSyncFetcher

    evidence = FakeEvidenceFetcherWithTools()
    service = JiangsuSmartEventService(SameDayAlarmsTool(), data_root=tmp_path, evidence_fetcher=evidence)
    fetcher = JiangsuSmartEventAlarmSyncFetcher(service=service)
    result = await fetcher.fetch_and_store()
    assert "compliance_sync" in result
    assert all(item["status"] in {"no_buckets", "synced"} for item in result["compliance_sync"])


async def test_sync_collects_each_bucket_once_and_reuses_unchanged_evidence(tmp_path):
    evidence = FakeEvidenceFetcher()
    tool = SameDayAlarmsTool()
    service = JiangsuSmartEventService(tool, data_root=tmp_path, evidence_fetcher=evidence)
    window = {"start_time": "2026-09-09T00:00:00+08:00", "end_time": "2026-09-09T23:59:59+08:00", "dispatch_ai": False}

    first = await service.sync_alarm_events(**window)
    repeated = await service.sync_alarm_events(**window)

    assert first["evidence"] == {"collected": 1, "failed": 0}
    assert repeated["evidence"]["collected"] == 0
    assert evidence.fetched == ["alarm:1"]
    assert len(evidence.snapshots[0]["clue_tags"]) == 2
    assert first["dispatches"] == []

    # An existing alarm can widen the window without introducing a new tag.
    tool.rows[-1]["alarmtime"] = "2026-09-09 16:00:00"
    extended = await service.sync_alarm_events(**window)
    assert extended["merged_event_count"] == 0
    assert extended["evidence"]["collected"] == 1
    assert evidence.snapshots[-1]["event_end_time"].startswith("2026-09-09T16:00:00")


@pytest.mark.asyncio
async def test_failed_collection_keeps_event_and_retries_on_sync(tmp_path):
    class FailingOnceFetcher(FakeEvidenceFetcher):
        async def fetch(self, event, **kwargs):
            package = await super().fetch(event, **kwargs)
            # Events must be committed before upstream evidence collection.
            assert service._stored_event(service._load_store(), event["event_id"]) is not None
            if len(self.fetched) == 1:
                raise RuntimeError("evidence source unavailable")
            return package

    evidence = FailingOnceFetcher()
    service = JiangsuSmartEventService(SameDayAlarmsTool(), data_root=tmp_path, evidence_fetcher=evidence)
    window = {"start_time": "2026-09-09T00:00:00+08:00", "end_time": "2026-09-09T23:59:59+08:00", "dispatch_ai": False}
    first = await service.sync_alarm_events(**window)
    assert first["evidence"] == {"collected": 1, "failed": 1}
    event = service._load_store()["events"][0]
    assert event["event_status"] == "未研判"
    assert event["evidence_package"]["gaps"][0]["reason"] == "evidence source unavailable"
    retried = await service.sync_alarm_events(**window)
    assert retried["evidence"] == {"collected": 1, "failed": 0}
    assert evidence.fetched == ["alarm:1", "alarm:1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("package", [None, {"status": "failed"}, {"status": "success"}])
async def test_manual_ai_dispatch_never_collects_missing_or_stale_evidence(tmp_path, monkeypatch, package):
    scheduled = CapturingScheduledTaskService()
    monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service", lambda: scheduled)
    evidence = FakeEvidenceFetcher()
    service = JiangsuSmartEventService(SameDayAlarmsTool(), data_root=tmp_path, evidence_fetcher=evidence)
    event = normalize_alarm_event(SameDayAlarmsTool().rows[0])
    event["evidence_package"] = package
    event["evidence_fingerprint"] = "stale"
    service._upsert_events([event])

    result = await service.run_ai_judgment(event["event_id"])

    assert evidence.fetched == []
    assert len(scheduled.events) == 1
    assert result["task"]["status"] == "执行中"


@pytest.mark.asyncio
async def test_evidence_collection_preserves_judgment_and_new_events_written_during_fetch(tmp_path):
    class ConcurrentWriterFetcher(FakeEvidenceFetcher):
        async def fetch(self, event, **kwargs):
            writer = JiangsuSmartEventService(data_root=tmp_path)
            writer.apply_task_execution(event["event_id"], build_jiangsu_smart_event_task(), _finished_execution("并发完成的研判"))
            writer._upsert_events([normalize_alarm_event({
                "id": 99, "code": "B", "alarmtime": "2026-09-09 15:00:00", "content": "仪器报警",
            })])
            return await super().fetch(event, **kwargs)

    service = JiangsuSmartEventService(SameDayAlarmsTool(), data_root=tmp_path, evidence_fetcher=ConcurrentWriterFetcher())
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False,
    )
    store = service._load_store()
    assert {event["event_id"] for event in store["events"]} == {"alarm:1", "alarm:99"}
    event = service._stored_event(store, "alarm:1")
    assert event["ai_judgment"]["final_response"] == "并发完成的研判"
    assert event["evidence_package"]["status"] == "success"
    assert service.list_tasks(event_id="alarm:1")[0]["status"] == "已完成"


@pytest.mark.asyncio
async def test_older_collection_does_not_replace_newer_merged_evidence(tmp_path):
    class MergeDuringFetch(FakeEvidenceFetcher):
        async def fetch(self, event, **kwargs):
            newer = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=FakeEvidenceFetcher())
            newer._upsert_events([normalize_alarm_event(SameDayAlarmsTool().rows[1])])
            await newer.collect_event_evidence(event["event_id"])
            package = await super().fetch(event, **kwargs)
            package["obsolete"] = True
            return package

    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=MergeDuringFetch())
    service._upsert_events([normalize_alarm_event(SameDayAlarmsTool().rows[0])])
    result = await service.collect_event_evidence("alarm:1")
    event = result["event"]
    assert event["clue_count"] == 2
    assert event["evidence_fingerprint"] == _event_fingerprint(event)
    assert "obsolete" not in event["evidence_package"]
    persisted = json.loads(service._evidence_package_path("alarm:1").read_text())
    assert "obsolete" not in persisted


@pytest.mark.asyncio
async def test_bulk_evidence_repairs_missing_failed_and_stale_packages_only(tmp_path):
    evidence = FakeEvidenceFetcher()
    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=evidence)
    events = []
    for index, state in enumerate(["missing", "failed", "stale", "ready", "archived"]):
        event = normalize_alarm_event({"id": index, "code": state, "alarmtime": "2026-09-09 08:00:00"})
        if state != "missing":
            event["evidence_package"] = {"status": "failed" if state == "failed" else "success"}
        if state == "ready":
            event["evidence_fingerprint"] = _event_fingerprint(event)
        if state == "archived":
            event["archived"] = True
        events.append(event)
    service._upsert_events(events)

    result = await service.collect_all_event_evidence()

    assert result["collected"] == 3
    assert evidence.fetched == ["alarm:0", "alarm:1", "alarm:2"]
    assert all(event["evidence_fingerprint"] == _event_fingerprint(event) for event in result["events"])


@pytest.mark.asyncio
async def test_list_pages_are_small_and_filter_before_pagination(tmp_path, monkeypatch):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    events = [{"event_id": str(i), "event_name": f"事件{i}", "event_status": "待研判",
               "event_type": "数据" if i % 2 else "运维", "site_id": f"station-{i % 3}",
               "evidence_package": {"large": "x" * 10000},
               "ai_judgment": {"final_response": "" if i % 3 == 0 else "x" * 10000}}
              for i in range(23)]
    service._save_store({"events": events, "tasks": []})
    window = {"start_time": "2026-09-10", "end_time": "2026-09-11", "refresh": False}
    first = await service.list_events(**window, limit=10, page=1, summary=True)
    second = await service.list_events(**window, limit=10, page=2, summary=True)
    assert first["total"] == second["total"] == 23
    assert len(first["events"]) == len(second["events"]) == 10
    assert set(item["event_id"] for item in first["events"]).isdisjoint(item["event_id"] for item in second["events"])
    assert len(json.dumps(first).encode()) < 10000
    assert "evidence_package" not in first["events"][0]
    last = await service.list_events(**window, limit=10, page=3, summary=True)
    assert len(last["events"]) == 3
    filtered = await service.list_events(**window, limit=10, page=2, summary=True, event_type="数据")
    assert filtered["total"] == 11
    assert [item["event_id"] for item in filtered["events"]] == ["21"]
    assert filtered["stats"] == {"total": 11, "pending": 4, "stations": 3}
    assert filtered["filters"]["types"] == ["数据", "运维"]
    first_filtered = await service.list_events(**window, limit=10, page=1, summary=True, event_type="数据")
    assert first_filtered["stats"] == filtered["stats"]
    assert filtered["filters"]["types"] == ["数据", "运维"]
    multi = await service.list_events(**window, limit=10, page=1, summary=True, event_types=["数据", "不存在"])
    assert multi["total"] == 11
    assert multi["stats"] == filtered["stats"]
    detail = await service.get_event("21", **window)
    assert detail["evidence_package"]["large"] == "x" * 10000


@pytest.mark.asyncio
async def test_file_list_stats_follow_filters_when_db_is_unavailable(tmp_path, monkeypatch):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    service._save_store({"events": [
        {"event_id": "a", "event_name": "目标事件甲", "event_type": "数据", "event_status": "待研判",
         "site_id": "A", "latest_occurrence_time": "2026-09-09T08:00:00", "has_judgment": True},
        {"event_id": "b", "event_name": "目标事件乙", "event_type": "数据", "event_status": "待研判",
         "site_id": "B", "latest_occurrence_time": "2026-09-10T08:00:00"},
        {"event_id": "c", "event_name": "其他事件", "event_type": "数据", "event_status": "待研判",
         "site_id": "C", "latest_occurrence_time": "2026-09-10T08:00:00"},
        {"event_id": "d", "event_name": "目标历史事件", "event_type": "数据", "event_status": "待研判",
         "site_id": "D", "latest_occurrence_time": "2026-09-01T08:00:00"},
    ], "tasks": []})

    from app.services import jiangsu_smart_event_db as db_module

    async def immediate(coro, timeout=30.0):
        return await coro

    async def unavailable(**kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(db_module, "smart_event_db_enabled", lambda: True)
    monkeypatch.setattr("app.db.sync_bridge.run_db_async", immediate)
    monkeypatch.setattr(db_module, "query_events_overview_async", unavailable)
    monkeypatch.setattr(service, "_db_mode", lambda: False)
    window = {"start_time": "2026-09-09T00:00:00", "end_time": "2026-09-11T00:00:00", "refresh": False}

    first = await service.list_events(**window, limit=1, page=1, summary=True,
                                      keyword="目标事件", event_types=["数据", "不存在"])
    second = await service.list_events(**window, limit=1, page=2, summary=True,
                                       keyword="目标事件", event_types=["数据", "不存在"])

    assert [item["event_id"] for item in first["events"]] == ["b"]
    assert [item["event_id"] for item in second["events"]] == ["a"]
    assert first["total"] == second["total"] == 2
    assert first["stats"] == second["stats"] == {"total": 2, "pending": 1, "stations": 2}
    assert first["filters"]["types"] == ["数据"]

    unmatched = await service.list_events(**window, summary=True, keyword="不存在")
    assert unmatched["stats"] == {"total": 0, "pending": 0, "stations": 0}


@pytest.mark.asyncio
async def test_db_list_syncs_review_archive_state_and_filters_by_effective_status(tmp_path, monkeypatch):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    archived_id = "review_" + "a" * 32
    pending_id = "review_" + "b" * 32
    reviews = {archived_id: {"status": "archived"}, pending_id: {"status": "pending_review"}}
    events = [
        {"event_id": "alarm:1", "event_name": "已归档事件", "event_status": "待复核",
         "review_id": archived_id, "archived": False, "site_id": "A"},
        {"event_id": "alarm:2", "event_name": "待复核事件", "event_status": "待复核",
         "review_id": pending_id, "archived": False, "site_id": "B"},
    ]

    from app.services import jiangsu_smart_event_db as db_module

    monkeypatch.setattr(db_module, "smart_event_db_enabled", lambda: True)
    monkeypatch.setattr("app.services.task_review.load_reviews",
                        lambda review_ids: {rid: reviews[rid] for rid in review_ids if rid in reviews})

    async def immediate(coro, timeout=30.0):
        return await coro

    monkeypatch.setattr("app.db.sync_bridge.run_db_async", immediate)

    def effective_status(event):
        review = reviews.get(event["review_id"], {})
        if review.get("status") == "archived":
            return "已归档"
        return event["event_status"]

    async def fake_overview(**kwargs):
        matched = [json.loads(json.dumps(event)) for event in events]
        if kwargs.get("status"):
            matched = [event for event in matched if effective_status(event) == kwargs["status"]]
        total = len(matched)
        offset, limit = kwargs.get("offset", 0), kwargs.get("limit")
        return {"events": matched[offset:offset + limit] if limit is not None else matched[offset:],
                "total": total,
                "stats": {"total": total, "pending": 0,
                          "stations": len({event["site_id"] for event in matched})},
                "filters": {"statuses": ["待复核"], "types": [], "levels": []}, "last_sync": None}

    monkeypatch.setattr(db_module, "query_events_overview_async", fake_overview)

    window = {"start_time": "2026-09-10", "end_time": "2026-09-11", "refresh": False}
    payload = await service.list_events(**window, limit=10, page=1, summary=True)
    by_id = {item["event_id"]: item for item in payload["events"]}
    assert by_id["alarm:1"]["event_status"] == "已归档"
    assert by_id["alarm:1"]["archived"] is True
    assert by_id["alarm:2"]["event_status"] == "待复核"

    archived_only = await service.list_events(**window, limit=10, page=1, summary=True, status="已归档")
    assert [item["event_id"] for item in archived_only["events"]] == ["alarm:1"]
    assert archived_only["total"] == 1
    assert archived_only["stats"] == {"total": 1, "pending": 0, "stations": 1}

    pending_only = await service.list_events(**window, limit=10, page=1, summary=True, status="待复核")
    assert [item["event_id"] for item in pending_only["events"]] == ["alarm:2"]


@pytest.mark.asyncio
async def test_get_event_hydrates_stub_evidence_package_from_file(tmp_path, monkeypatch):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    event = normalize_alarm_event({"id": 9, "code": "3011A", "alarmtime": "2026-09-13 08:00:00"})
    event["evidence_package"] = {
        "event_id": event["event_id"],
        "status": "partial",
        "collected_at": "2026-09-13T08:05:00+08:00",
        "gaps": [],
        "source_status": {"monitoring": "success"},
        "sources": {"monitoring": {"status": "success", "data": {"rows": [1, 2, 3]}}},
    }
    service._upsert_events([event])

    stored = service._load_store(event_ids={event["event_id"]})["events"][0]
    # 模拟 DB 主模式落库：重载荷只留在本地证据文件，事件里仅剩轻量 stub
    service.packages.write_evidence_only(stored)
    stub = stored["evidence_package"]
    assert "sources" not in stub
    assert stub.get("persisted_path")
    monkeypatch.setattr(service, "_load_store", lambda **kwargs: {"events": [stored], "tasks": []})

    detail = await service.get_event(event["event_id"])

    assert detail["evidence_package"]["sources"]["monitoring"]["data"]["rows"] == [1, 2, 3]
    assert detail["evidence_package"]["status"] == "partial"
    assert detail["evidence_package"]["persisted_path"] == stub["persisted_path"]


@pytest.mark.asyncio
async def test_get_event_keeps_stub_when_evidence_file_missing(tmp_path, monkeypatch):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    event = normalize_alarm_event({"id": 10, "code": "3011A", "alarmtime": "2026-09-13 08:00:00"})
    event["evidence_package"] = {
        "event_id": event["event_id"],
        "status": "partial",
        "sources": {"monitoring": {"status": "success"}},
    }
    service._upsert_events([event])

    stored = service._load_store(event_ids={event["event_id"]})["events"][0]
    service.packages.write_evidence_only(stored)
    from app.utils.path_config import resolve_agent_path

    resolve_agent_path(stored["evidence_package"]["persisted_path"]).unlink()
    monkeypatch.setattr(service, "_load_store", lambda **kwargs: {"events": [stored], "tasks": []})

    detail = await service.get_event(event["event_id"])

    assert "sources" not in detail["evidence_package"]
    assert detail["evidence_package"]["status"] == "partial"


@pytest.mark.asyncio
async def test_list_index_serves_pages_without_loading_store_or_starting_sync(tmp_path, monkeypatch):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    service._save_store({"events": [{"event_id": str(i), "ai_judgment": {"final_response": "done"},
                                    "evidence_package": {"large": "x" * 100000}} for i in range(23)],
                         "tasks": [{"task_id": "task", "event_id": "0"}]})
    def forbidden(*args, **kwargs):
        raise AssertionError("List must not read the full store or start upstream work")
    monkeypatch.setattr(service, "_load_store", forbidden)
    monkeypatch.setattr(service, "start_background_sync", forbidden)
    payload = await service.list_events(start_time="2026-09-10", end_time="2026-09-11",
                                        limit=10, page=2, summary=True, refresh=True)
    assert [item["event_id"] for item in payload["events"]] == [str(i) for i in range(10, 20)]
    assert payload["stats"]["pending"] == 0
    assert service.list_tasks(event_id="0")[0]["task_id"] == "task"
    assert service.list_index_path.stat().st_size < 10000


def test_list_index_tracks_worker_writes_and_repairs_external_changes(tmp_path):
    writer = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    reader = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    writer._save_store({"events": [{"event_id": "first"}], "tasks": []})
    assert reader._load_list_store()["events"][0]["event_id"] == "first"
    writer._save_store({"events": [{"event_id": "second"}], "tasks": []})
    assert reader._load_list_store()["events"][0]["event_id"] == "second"
    writer.store_path.write_text(json.dumps({"events": [], "tasks": []}))
    assert reader._load_list_store()["events"] == []
    writer.list_index_path.write_text("broken")
    assert reader._load_list_store()["events"] == []


@pytest.mark.asyncio
async def test_plain_successful_reply_does_not_create_review_or_judgment(tmp_path):
    from app.services.task_review import list_reviews
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    await service.sync_alarm_events(start_time='2026-09-09T00:00:00+08:00', end_time='2026-09-09T23:59:59+08:00', dispatch_ai=False)
    task = build_jiangsu_smart_event_task()
    execution = TaskExecution(execution_id='unsubmitted', task_id=task.task_id, task_name=task.name,
        status=ExecutionStatus.SUCCESS, total_steps=1,
        steps=[StepExecution(step_id='task', status=ExecutionStatus.SUCCESS, agent_prompt='p',
                             agent_response='```json\n{"success":true,"diagnosis_note":"伪结论"}\n```')])
    service.apply_task_execution('alarm:1', task, execution)
    assert list_reviews() == []
    event = service._stored_event(service._load_store(), 'alarm:1')
    assert not event['ai_judgment']['final_response']
    assert event['event_status'] == '未研判'


@pytest.mark.asyncio
async def test_generic_human_archive_updates_event_detail_and_list(tmp_path):
    from app.services.task_review import decide_review, list_reviews
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    await service.sync_alarm_events(start_time='2026-09-09T00:00:00+08:00', end_time='2026-09-09T23:59:59+08:00', dispatch_ai=False)
    service.apply_task_execution('alarm:1', build_jiangsu_smart_event_task(), _finished_execution('需人工确认'))
    record = list_reviews()[0]
    decide_review(record['review_id'], dict(version=1, action='confirm', decision='approve', comment='核验完成', data_impact=[]), {'username': 'operator'})
    assert not list_reviews()
    assert (await service.get_event('alarm:1'))['event_status'] == '已归档'
    event = next(e for e in service._load_list_store()['events'] if e['event_id'] == 'alarm:1')
    assert event['archived'] is True
    with pytest.raises(ValueError, match='smart_event_archived'):
        service.dispatch_order('alarm:1', title='不可派单')


@pytest.mark.asyncio
@pytest.mark.parametrize("summary", [False, True])
async def test_latest_occurrence_from_legacy_clues_sorted_before_pagination(tmp_path, summary):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    service._save_store({"events": [
        {"event_id": "older", "event_start_time": "2026-09-09T10:00:00+08:00"},
        {"event_id": "missing"},
        {"event_id": "merged", "event_start_time": "2026-09-09T08:00:00+08:00",
         "clue_tags": [{"tag_start_time": "2026-09-09T15:00:00+08:00"}]},
        {"event_id": "newer", "event_start_time": "2026-09-10T09:00:00+08:00"},
    ], "tasks": []})
    window = dict(start_time="2026-09-09", end_time="2026-09-11", refresh=False,
                  summary=summary, limit=2)
    first = await service.list_events(**window, page=1)
    second = await service.list_events(**window, page=2)
    assert [item["event_id"] for item in first["events"]] == ["newer", "merged"]
    assert [item["event_id"] for item in second["events"]] == ["older", "missing"]
    assert "T15:00:00" in first["events"][1]["latest_occurrence_time"]
    assert "T08:00:00" in first["events"][1]["event_start_time"]


def test_merge_and_attach_keep_latest_occurrence_with_out_of_order_clues(tmp_path):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    def alarm(identifier, hour):
        return normalize_alarm_event({"id": identifier, "code": "5006A",
                                      "alarmtime": f"2026-09-09 {hour}:00:00"})
    bucket = alarm(1, "10")
    service._merge_event_into(bucket, alarm(2, "15"))
    service._merge_event_into(bucket, alarm(3, "08"))
    assert "T15:00:00" in bucket["latest_occurrence_time"]
    assert "T08:00:00" in bucket["event_start_time"]
    store = {"events": [bucket], "tasks": []}
    service._attach_tags_to_bucket(store, bucket, [
        {"tag_id": "late", "tag_start_time": "2026-09-09T17:00:00+08:00",
         "tag_end_time": "2026-09-09T18:00:00+08:00"},
        {"tag_id": "early", "tag_start_time": "2026-09-09T09:00:00+08:00"},
    ])
    assert "T17:00:00" in bucket["latest_occurrence_time"]
    assert "T08:00:00" in bucket["event_start_time"]
    assert "T18:00:00" in bucket["event_end_time"]


@pytest.mark.asyncio
async def test_legacy_latest_display_time_does_not_truncate_evidence_window(tmp_path):
    class WindowFetcher:
        async def fetch(self, event, **kwargs):
            self.windows = JiangsuSmartEventEvidenceFetcher._windows(event)
            return {"status": "success", "sources": {}, "time_windows": self.windows}

    fetcher = WindowFetcher()
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path, evidence_fetcher=fetcher)
    service._save_store({"events": [{
        "event_id": "legacy-window", "site_id": "5006A",
        "event_start_time": "2026-09-09T15:20:00+08:00",
        "event_end_time": "2026-09-09T15:30:00+08:00",
        "clue_tags": [
            {"tag_id": "first", "tag_start_time": "2026-09-09T08:10:00+08:00",
             "tag_end_time": "2026-09-09T08:20:00+08:00"},
            {"tag_id": "last", "tag_start_time": "2026-09-09T15:20:00+08:00",
             "tag_end_time": "2026-09-09T15:30:00+08:00"},
        ],
    }], "tasks": []})
    result = await service.collect_event_evidence("legacy-window")
    assert fetcher.windows["event"] == {"start": "2026-09-09 08:10:00", "end": "2026-09-09 15:30:00"}
    assert fetcher.windows["hour"] == {"start": "2026-09-09 08:00:00", "end": "2026-09-09 15:59:59"}
    assert "T15:20:00" in result["event"]["latest_occurrence_time"]
    reread = service._load_store()["events"][0]
    assert "T08:10:00" in reread["event_start_time"]
    assert "T15:30:00" in reread["event_end_time"]


@pytest.mark.parametrize('level,expected', [('P0', '待复核'), ('P1', '待复核'), ('P2', '待复核'), ('P3', '待归档')])
def test_judgment_level_routes_business_status_and_failure_preserves_result(tmp_path, level, expected):
    from types import SimpleNamespace
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    service._upsert_events([normalize_alarm_event({'id': 1, 'code': 'A', 'alarmtime': '2026-09-09 08:00:00'})])
    task = build_jiangsu_smart_event_task()
    assert task.allow_archived_review_reopen is False
    service.apply_task_execution('alarm:1', task, _finished_execution('原结论', level=level))
    event = service._load_store()['events'][0]
    assert event['event_status'] == expected
    assert event['event_type'] == event['ai_event_type'] == '疑似仪器故障'
    service.apply_task_execution('alarm:1', task, SimpleNamespace(execution_id='failed-rerun', completed_at=None))
    event = service._load_store()['events'][0]
    assert event['event_status'] == expected
    assert event['ai_judgment']['final_response'] == '原结论'


def test_unjudged_event_cannot_dispatch_and_pending_order_cannot_duplicate(tmp_path):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    service._upsert_events([normalize_alarm_event({'id': 1, 'code': 'A', 'alarmtime': '2026-09-09 08:00:00'})])
    with pytest.raises(ValueError, match='dispatch_not_allowed'):
        service.dispatch_order('alarm:1', title='尚未研判')
    task = build_jiangsu_smart_event_task()
    service.apply_task_execution('alarm:1', task, _finished_execution('初步结论'))
    assert service.dispatch_order('alarm:1', title='核查')['event_status'] == '待反馈'
    with pytest.raises(ValueError, match='dispatch_not_allowed'):
        service.dispatch_order('alarm:1', title='重复派单')
    service.apply_task_execution('alarm:1', task, _finished_execution('补充结论', execution_id='exec:second'))
    assert service._load_store()['events'][0]['event_status'] == '待反馈'


def test_linked_app_fault_order_blocks_dispatch_until_voided(tmp_path):
    """运维已自建故障单时后端拒绝再派单（给出可读原因）；工单作废后恢复。"""
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    service._upsert_events([normalize_alarm_event({'id': 1, 'code': 'A', 'alarmtime': '2026-09-09 08:00:00'})])
    service.apply_task_execution('alarm:1', build_jiangsu_smart_event_task(), _finished_execution('初步结论'))

    def link(status):
        store = service._load_store()
        store['events'][0]['app_fault_orders'] = {'FA1': {
            'workingOrderCode': 'FA1', 'orderStatus': status, 'match': 'station_day_device',
        }}
        service._save_store(store)

    link('Doing')
    with pytest.raises(ValueError, match='已关联运维故障单') as rejected:
        service.dispatch_order('alarm:1', title='再派一张')
    assert 'dispatch_not_allowed' not in str(rejected.value)
    assert service._load_store()['events'][0]['event_status'] == '待复核'
    assert not [op for op in service._load_store()['events'][0].get('operation_records') or []
                if op.get('action') == 'dispatch_order']
    link('Invalid')
    assert service.dispatch_order('alarm:1', title='工单作废后可派')['event_status'] == '待反馈'


@pytest.mark.asyncio
async def test_archive_blocks_late_ai_writeback_and_rescan_of_merged_alarm(tmp_path):
    from app.services.task_review import decide_review, list_reviews
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    rows = [normalize_alarm_event({'id': identity, 'code': 'A', 'alarmtime': f'2026-09-09 {hour}:00:00'})
            for identity, hour in [(1, '08'), (2, '15')]]
    service._upsert_events(rows)
    task = build_jiangsu_smart_event_task()
    execution = _finished_execution('已确认的结论')
    service.apply_task_execution('alarm:1', task, execution)
    review = list_reviews()[0]
    decide_review(review['review_id'], {'version': review['version'], 'action': 'confirm',
                  'decision': 'approve', 'comment': '确认归档', 'data_impact': []}, {'username': 'operator'})
    before = service.store_path.read_bytes()
    service.apply_task_execution('alarm:1', task, execution)
    assert service.store_path.read_bytes() == before
    with pytest.raises(ValueError, match='已归档'):
        _finished_execution('迟到的覆盖结论', execution_id='exec:late')
    new_row = normalize_alarm_event({'id': 3, 'code': 'A', 'alarmtime': '2026-09-09 18:00:00'})
    service._upsert_events([rows[1], new_row])
    events = {item['event_id']: item for item in service._load_store()['events']}
    assert set(events) == {'alarm:1', 'alarm:3'}
    assert events['alarm:1']['event_status'] == '已归档'
    assert events['alarm:1']['clue_count'] == 2
    assert events['alarm:1']['ai_judgment']['final_response'] == '已确认的结论'
    assert events['alarm:3']['event_status'] == '未研判'


@pytest.mark.asyncio
async def test_archive_during_evidence_fetch_discards_late_package(tmp_path):
    from app.services.task_review import decide_review, list_reviews
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    service._upsert_events([normalize_alarm_event({'id': 1, 'code': 'A', 'alarmtime': '2026-09-09 08:00:00'})])
    service.apply_task_execution('alarm:1', build_jiangsu_smart_event_task(), _finished_execution('归档前'))
    class ArchiveWhileFetching:
        async def fetch(self, event, **kwargs):
            review = list_reviews()[0]
            decide_review(review['review_id'], {'version': review['version'], 'action': 'confirm',
                          'decision': 'approve', 'comment': '确认', 'data_impact': []}, {})
            return {'status': 'success', 'sources': {'late': {'data': 'must not overwrite'}}}
    service.evidence_fetcher = ArchiveWhileFetching()
    result = await service.collect_event_evidence('alarm:1')
    assert result['collected'] == 0
    event = service._load_store()['events'][0]
    assert event['archived'] is True
    assert 'late' not in event['evidence_package']['sources']


def test_same_day_merge_ignores_minute_threshold_and_keeps_next_day_separate(tmp_path):
    service = JiangsuSmartEventService(FakeAlarmTool(), data_root=tmp_path)
    service.save_config({'event_merge_window_minutes': 1})
    rows = [normalize_alarm_event({'id': identity, 'code': 'A', 'alarmtime': time}) for identity, time in [
        (1, '2026-09-09 08:00:00'), (2, '2026-09-09 23:59:00'), (3, '2026-09-10 00:00:00')]]
    service._upsert_events(rows)
    events = service._load_store()['events']
    assert len(events) == 2
    assert events[0]['clue_count'] == 2
    assert 'T08:00:00' in events[0]['event_start_time']
    assert 'T23:59:00' in events[0]['event_end_time']
    assert 'T23:59:00' in events[0]['latest_occurrence_time']

@pytest.mark.asyncio
async def test_validated_review_writes_event_fields_and_minimal_structured_judgment(tmp_path):
    from app.services.task_review import submit_review, list_reviews
    from app.scheduled_tasks.jiangsu_default_tasks import build_jiangsu_smart_event_task
    service = JiangsuSmartEventService(SameDayAlarmsTool(), data_root=tmp_path)
    await service.sync_alarm_events(start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False)
    task = build_jiangsu_smart_event_task()
    source = {"task_id": task.task_id, "execution_id": "exec:validated", "review_subject_bound": True,
              "expected_subject_id": "alarm:1", "result_requirements": [r.model_dump() for r in task.result_requirements]}
    values = {"event_type": "疑似仪器故障", "data_impact": "有数据影响", "suggested_level": "P1",
              "compliance_explanation_result": "无合规记录",
              "work_order_content": "现象：SO2 断数；影响：小时数据受损；可能原因：疑似采样管路堵塞。",
              "same_cause": "待确认", "continuity_basis": "缺少设备日志"}
    def payload():
        return {"subject_id": "alarm:1", "event_id": "alarm:1", "category": "智能事件", "title": "示例站疑似仪器故障",
                "summary": "出现断数，需要人工核验。", "decision": "needs_action", "comment": "补设备日志",
                "checks": [{"name": "断数", "status": "pass", "basis": "小时实测"}],
                "sections": [{"title": "结论", "fields": [{"key": k, "label": k, "value": v} for k, v in values.items()]}]}
    # 存量通用提交的读取与回填继续兼容；新提交工具的四段分析校验由专用工具测试覆盖。
    assert list_reviews() == []
    for key in ("station_series_analysis", "regional_comparison_analysis", "data_impact_assessment", "logic_direction_check"):
        values[key] = "实测事实与缺口：" + key
    bad = payload()
    bad["subject_id"] = "alarm:wrong"
    with pytest.raises(ValueError, match="业务编号"):
        submit_review(bad, source)
    review = submit_review(payload(), source)
    execution = TaskExecution(execution_id="exec:validated", task_id=task.task_id, task_name=task.name,
                              status=ExecutionStatus.SUCCESS, total_steps=1, event_attributes={"smart_event_id": "alarm:1"})
    service.apply_task_execution("alarm:1", task, execution)
    event = await service.get_event("alarm:1")
    assert event["review_id"] == review["review_id"]
    assert event["ai_event_type"] == event["event_type"] == "疑似仪器故障"
    assert event["ai_data_impact"] == "有数据影响"
    assert event["ai_suggested_level"] == "P1"
    assert event["ai_diagnosis_note"] == "出现断数，需要人工核验。"
    result = event["ai_structured_judgment"]
    assert result == {
        "work_order_content": "现象：SO2 断数；影响：小时数据受损；可能原因：疑似采样管路堵塞。",
        "has_unresolved_evidence": False,
    }
    assert event["event_status"] == "待复核"


@pytest.mark.asyncio
async def test_scheduled_mode_missing_submission_fails_execution_and_schedules_retry(tmp_path, monkeypatch):
    """完整调度执行路径：提交工具可用但未调用时，执行必须 failed、无审核记录、卡片按配置重试。"""
    from app.scheduled_tasks.executor import ScheduledTaskExecutor
    from app.scheduled_tasks.models import ScheduledTask, TaskEvent
    from app.scheduled_tasks.storage import ExecutionStorage, TaskStorage
    from app.services import task_review

    monkeypatch.setattr(
        "app.scheduled_tasks.executor.task_executor.ScheduledTaskExecutor._get_case_storage",
        lambda self, task: None,
    )
    service = JiangsuSmartEventService(SameDayAlarmsTool(rows=[
        {"id": 1, "code": "A", "stationName": "示例站", "alarmtime": "2026-09-09 08:00:00",
         "content": "UPS 电源报警"},
    ]), data_root=tmp_path)
    await service.sync_alarm_events(
        start_time="2026-09-09T00:00:00+08:00", end_time="2026-09-09T23:59:59+08:00", dispatch_ai=False
    )
    store = service._load_store()
    card = next(item for item in store["tasks"] if item.get("task_type") == "ai_judgment")
    card.update({
        "status": "执行中",
        "automatic_attempts": 1,
        "dispatch_token": "tok-contract",
        "dispatched_at": "2026-09-11T00:00:00+08:00",
        "continuity": {"mode": "incremental", "base_task_id": "task:base", "reason": "merged_new_clues"},
    })
    service._save_store(store)

    class _SubmissionTool:
        expects_submission = True

    class NoSubmitAgent:
        def __init__(self):
            self.executor = SimpleNamespace(tool_registry={
                "jiangsu_submit_smart_event_judgment": _SubmissionTool(),
                "read_file": object(),
            })

        async def analyze(self, prompt, **kwargs):
            yield {"type": "complete", "data": {"answer": "模型只写了文本总结，没有调用提交工具。"}}

    class _NoopPersistence:
        async def persist_agent_session(self, **kwargs):
            return True

        async def ensure_terminal_session(self, **kwargs):
            return False

        async def publish_conversation(self, **kwargs):
            return True

    task = ScheduledTask(
        task_id="jiangsu_smart_event_ai_judgment", name="江苏智能事件AI研判", description="研判",
        prompt="研判",
        execution_mode="smart_event_external",
        trigger_type="event", event_type="jiangsu.smart_event.alarm",
        result_requirements=[{"field": "title", "label": "事件名称"}],
        timeout_seconds=30,
    )
    task_storage = TaskStorage(storage_dir=tmp_path / "scheduled_tasks")
    task_storage.create(task)
    executor = ScheduledTaskExecutor(
        task_storage=task_storage,
        execution_storage=ExecutionStorage(storage_dir=tmp_path / "scheduled_executions"),
        agent_factory=lambda: NoSubmitAgent(),
        conversation_persistence=_NoopPersistence(),
    )
    event = TaskEvent(
        event_id="alarm:1", event_type="jiangsu.smart_event.alarm",
        attributes={
            "agent_mode": "smart_event_external",
            "smart_event_task_id": card["task_id"],
            "smart_event_dispatch_token": "tok-contract",
        },
        payload={},
    )
    execution = await executor.execute_task(task, event=event, update_stats=False)

    assert execution.status.value == "failed"
    assert "结果契约未满足" in (execution.error_message or "")
    assert task_review.list_reviews(pending_only=False, task_id=task.task_id) == []

    service.apply_task_execution("alarm:1", task, execution)
    updated_store = service._load_store()
    updated_card = next(item for item in updated_store["tasks"] if item["task_id"] == card["task_id"])
    assert updated_card["status"] == "执行失败"
    assert "结果契约未满足" in updated_card["last_error"]
    assert updated_card["next_retry_at"]
    assert updated_card["retry_exhausted"] is False
    assert not updated_store["events"][0].get("review_id")


@pytest.mark.asyncio
async def test_associate_all_station_day_fault_orders_without_text_filter(tmp_path):
    base = {"orderType": "Fault", "stationCodeStr": "A", "createTime": "2026-09-09 23:59:59"}
    rows = [dict(base, workingOrderCode=c) for c in ("F1", "F2")]
    rows.extend([dict(base, workingOrderCode="F3", createTime="2026-09-10 00:00:00"),
                 dict(base, workingOrderCode="F4", stationCodeStr="B")])
    evidence = FakeEvidenceFetcherWithTools(work_orders=rows)
    service = JiangsuSmartEventService(SameDayAlarmsTool(), data_root=tmp_path, evidence_fetcher=evidence)
    _seed_buckets(service, ["A"])
    for expected in (2, 0):
        result = await service.sync_compliance_clues(date="2026-09-09", fetch_evidence=False)
        assert result["linked_fault_orders"] == expected
        event = service._load_store()["events"][0]
        assert set(event["app_fault_orders"]) == {"F1", "F2"}
        assert not event.get("platform_order_code")


@pytest.mark.asyncio
async def test_overnight_alarm_and_next_day_order(tmp_path):
    row = dict(orderType="Fault", stationCodeStr="A", createTime="2026-09-10 09:00:00",
               workingOrderCode="F", deviceId="D")
    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=FakeEvidenceFetcherWithTools(
        work_orders=[row, dict(row, workingOrderCode="G", deviceId="other")]))
    def alarm(code, time):
        return normalize_alarm_event(dict(id=code, alarmId=code, stationCode="A", deviceId="D",
                                          alarmTime=time, content="采样流量异常"))
    service._upsert_events([alarm("1", "2026-09-09 23:20:00"), alarm("2", "2026-09-10 00:30:00")])
    event, = service._load_store()["events"]
    assert event["cross_day"] and len(event["clue_tags"]) == 2
    result = await service.sync_compliance_clues(date="2026-09-10", fetch_evidence=False)
    assert result["orders_complete"]
    assert set(service._load_store()["events"][0]["app_fault_orders"]) == {"F"}


def test_overnight_tracking_limits_and_failed_scan():
    from datetime import timedelta
    from app.services.jiangsu_smart_event_automation import update_tracking
    from app.services.jiangsu_smart_event_cases import case_from_event
    start = datetime(2026, 9, 9, 23, 30).astimezone()
    event = dict(event_id="a", event_start_time=start.isoformat())
    linked = dict(event, event_id="b", app_fault_orders={"F": {"match": "station_day_device"}})
    store = {"events": [event, linked]}
    scans = [dict(date="2026-09-09", orders_complete=True), dict(date="2026-09-10", orders_complete=True)]
    update_tracking(store, start, [])
    update_tracking(store, start + timedelta(days=1), scans)
    assert not event.get("archived")
    update_tracking(store, start + timedelta(hours=25), scans[:1])
    assert not event.get("archived")
    update_tracking(store, start + timedelta(hours=26), scans)
    assert event["archived"] and case_from_event(event) is None
    assert not linked.get("tracking_result")
    update_tracking(store, start + timedelta(days=7), [])
    assert linked["tracking_result"] == "未闭环·跟踪超期" and not linked.get("archived")


def test_closure_card_and_case_update(tmp_path, monkeypatch):
    from app.services.jiangsu_smart_event_automation import queue_closure
    from app.services.jiangsu_smart_event_cases import case_from_event, FORM_SOURCE
    from app.services.jiangsu_smart_event_closure import APPROVED, REJECTED
    from app.services import task_review
    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=object())
    order = dict(match="station_day_device", orderStatus="Finish", approval=REJECTED, fault_relation="同一故障")
    event = dict(event_id="E", tracking_since="2026-09-09T23:00:00+08:00", app_fault_orders={"F": order},
                 ai_judgment={"task_id": "T", "final_response": "初判"}, operation_records=[
                     dict(action="event_feedback", details=dict(work_order_code="F", source=FORM_SOURCE,
                                                              field_conclusion="更换采样泵"))])
    cards = []
    assert not queue_closure(service, event, cards)
    order["approval"] = APPROVED
    before = case_from_event(event)
    for _ in range(2):
        assert queue_closure(service, event, cards)
    card, = cards
    order["approval"] = REJECTED
    assert not queue_closure(service, event, cards)
    assert card["status"] == "已取消"
    order["approval"] = APPROVED
    assert queue_closure(service, event, cards)
    card = cards[-1]
    order["rounds"] = [dict(stage="approve", at="2026-09-10 09:00", passed=True, note="同意处理")]
    context = service._continuity_with_brief(event, card)
    assert context["fault_order_codes"] == ["F"] and "省中心" in context["instruction"]
    brief, = tmp_path.rglob("*.txt")
    assert "同意处理" in brief.read_text(encoding="utf8")
    store = dict(events=[event], tasks=cards)
    monkeypatch.setattr(service, "_load_store", lambda **kw: store)
    monkeypatch.setattr(service, "_save_store", lambda *a: None)
    monkeypatch.setattr(task_review, "list_reviews", lambda **kw: [
        dict(subject_id="E", execution_id="X", summary="泵更换后流量恢复", review_id="R", sections=[])])
    service._apply_task_execution_locked("E", SimpleNamespace(task_id="T"), SimpleNamespace(
        execution_id="X", event_attributes={"smart_event_task_id": card["task_id"]}))
    after = case_from_event(event)
    assert event["tracking_result"] == "已闭环"
    assert after.version != before.version and after.case_id == before.case_id
    assert not after.verified_facts and "泵更换后流量恢复" in after.context.values()
    assert not queue_closure(service, event, cards)

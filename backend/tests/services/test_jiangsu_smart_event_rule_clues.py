"""派生线索（质控不合格 / 负值无效值）构建、接入与推送门槛测试。"""
from datetime import datetime, timedelta

import pytest

from app.services import jiangsu_smart_event_rule_clues as rule_clues
from app.services.jiangsu_smart_event import JiangsuSmartEventService, normalize_alarm_event


def _stub(value):
    async def _call(*args, **kwargs):
        return value
    return _call


def _qc(rid="rid-1", station="3011A", poll="NO", qc_type="跨度检查",
        result="不合格，相对误差超控制限", occurrence="2026-12-25 08:45:00", **extra):
    row = {
        "station_code": station, "station_name": "测试站", "poll": poll,
        "qc_type": qc_type, "qc_result": result, "occurrence": occurrence,
        "tvalue": "400.00", "rvalue": "375.60", "relativeerror": "-6.10",
        "rid": rid, "city_name": "徐州市",
    }
    row.update(extra)
    return row


def _hour(code="3011A", hour="2026-12-25T10:00:00", **values):
    row = {
        "code": code, "name": "测试站", "timePoint": hour, "dataType": "0",
        "sO2": "3", "nO2": "24", "pM10": "115", "co": "1.068", "o3": "46", "pM2_5": "79",
        "sO2_Mark": "", "nO2_Mark": "", "pM10_Mark": "", "cO_Mark": "", "o3_Mark": "",
        "pM2_5_Mark": "", "cityName": "徐州市", "districtName": "云龙区",
    }
    row.update(values)
    return row


def test_qc_builder_triggers_only_heavy_or_repeated_same_day_failures():
    since = datetime(2026, 12, 25, 0, 0)
    now = datetime(2026, 12, 25, 23, 0)
    heavy = rule_clues.build_qc_candidates(
        [_qc(result="不合格，相对误差超控制限")], since=since, now=now)
    assert len(heavy) == 1
    event = heavy[0]
    assert event["source_alarm_rule_type"] == "质控不合格"
    assert event["primary_clue_tag"] == "质控不合格"
    assert event["event_name"] == "测试站质控不合格线索待研判事件"
    assert event["site_id"] == "3011A"
    assert event["event_start_time"].startswith("2026-12-25T08:45:00")
    tag = event["clue_tags"][0]
    assert tag["tag_source"] == "子站报警" and tag["tag_name"] == "质控不合格"
    assert "NO" in tag["tag_display_text"] and "跨度检查" in tag["tag_display_text"]

    # 单条警告限不触发；同日第二条警告限出现才触发（整组两条都作为候选）
    one_warn = rule_clues.build_qc_candidates(
        [_qc(rid="w1", result="不合格，相对误差超警告限", occurrence="2026-12-25 06:45:00")],
        since=since, now=now)
    assert one_warn == []
    two_warn = rule_clues.build_qc_candidates([
        _qc(rid="w1", result="不合格，相对误差超警告限", occurrence="2026-12-25 06:45:00"),
        _qc(rid="w2", result="不合格，相对误差超警告限", occurrence="2026-12-25 12:45:00"),
    ], since=since, now=now)
    assert len(two_warn) == 2
    # 检查不通过单条触发
    assert len(rule_clues.build_qc_candidates(
        [_qc(rid="x1", result="不合格，检查不通过")], since=since, now=now)) == 1
    # 执行类异常不是“不合格…”结果，不触发
    for result in ("终止质控，校准仪配气失败", "任务失败：已超过计划开始时间1小时",
                   "任务终止：用户终止", "未执行校准，仪器未稳定"):
        assert rule_clues.build_qc_candidates(
            [_qc(rid="e1", result=result)], since=since, now=now) == []


def test_qc_builder_respects_same_day_scope_and_since_floor():
    since = datetime(2026, 12, 25, 0, 0)
    now = datetime(2026, 12, 25, 23, 0)
    # 跨自然日的两条警告限不算同日≥2
    cross_day = rule_clues.build_qc_candidates([
        _qc(rid="a", result="不合格，相对误差超警告限", occurrence="2026-12-24 23:45:00"),
        _qc(rid="b", result="不合格，相对误差超警告限", occurrence="2026-12-25 00:45:00"),
    ], since=since, now=now)
    assert cross_day == []
    # 启用水位线之前的不回填；整天统计仍能看到同日另一条
    floor = datetime(2026, 12, 25, 9, 0)
    got = rule_clues.build_qc_candidates([
        _qc(rid="old", result="不合格，相对误差超警告限", occurrence="2026-12-25 06:45:00"),
        _qc(rid="new", result="不合格，相对误差超警告限", occurrence="2026-12-25 10:45:00"),
    ], since=floor, now=now)
    assert [e["event_id"] for e in got] == ["alarm:qc-new"]


def test_value_builder_triggers_negative_immediately_and_zero_requires_same_day_repeat():
    since = datetime(2026, 12, 25, 0, 0)
    now = datetime(2026, 12, 25, 23, 0)
    neg = rule_clues.build_value_candidates(
        [_hour(pM10="-1.2", hour="2026-12-25T10:00:00")],
        allowed_stations={"3011A"}, since=since, now=now)
    assert len(neg) == 1
    event = neg[0]
    assert event["event_id"] == "alarm:neg-3011A-PM10-2026122510"
    assert event["source_alarm_rule_type"] == "负值或无效值"
    assert event["primary_clue_tag"] == "负值或无效值"
    assert event["event_name"] == "测试站数据异常线索待研判事件"
    assert event["clue_tags"][0]["tag_name"] == "负值或无效值"
    assert "PM10" in event["alarm_content"] and "-1.2" in event["alarm_content"]

    # 缺测哨兵 -99 与空值不触发
    assert rule_clues.build_value_candidates(
        [_hour(pM10="-99", co="—", sO2="")],
        allowed_stations={"3011A"}, since=since, now=now) == []

    # 单个小时零值不触发；同站同参数同日两个零值小时触发两个候选
    one_zero = rule_clues.build_value_candidates([
        _hour(pM10="80", hour="2026-12-25T09:00:00"),
        _hour(pM10="0", hour="2026-12-25T10:00:00"),
    ], allowed_stations={"3011A"}, since=since, now=now)
    assert one_zero == []
    two_zero = rule_clues.build_value_candidates([
        _hour(pM10="80", hour="2026-12-25T00:00:00"),
        _hour(pM10="0", hour="2026-12-25T01:00:00"),
        _hour(pM10="0", hour="2026-12-25T10:00:00"),
        _hour(code="3002A", pM10="0", hour="2026-12-25T10:00:00"),
    ], allowed_stations={"3011A", "3002A"}, since=since, now=now)
    assert sorted(e["event_id"] for e in two_zero) == [
        "alarm:zero-3011A-PM10-2026122501",
        "alarm:zero-3011A-PM10-2026122510",
    ]


def test_value_builder_excludes_qc_marks_sentinels_and_floor():
    since = datetime(2026, 12, 25, 9, 0)
    now = datetime(2026, 12, 25, 23, 0)
    # PS/PZ 质控标识时段排除（按参数分别判断）；其他参数不被连坐
    rows = [
        _hour(o3="100", hour="2026-12-25T09:00:00"),
        _hour(pM10="-2", pM10_Mark="PS", hour="2026-12-25T10:00:00"),
        _hour(pM10="0", pM10_Mark="PZ", hour="2026-12-25T11:00:00"),
        _hour(pM10="0", pM10_Mark="", hour="2026-12-25T12:00:00"),
        _hour(o3="0", o3_Mark="", hour="2026-12-25T10:00:00"),
        _hour(o3="0", o3_Mark="", hour="2026-12-25T11:00:00"),
    ]
    got = rule_clues.build_value_candidates(
        rows, allowed_stations={"3011A"}, since=since, now=now)
    assert [e["event_id"] for e in got] == [
        "alarm:zero-3011A-O3-2026122510",
        "alarm:zero-3011A-O3-2026122511",
    ]
    # O3 夜间零值不触发（自然低值）；低基线下的 SO2 零值也不触发
    night = rule_clues.build_value_candidates([
        _hour(o3="120", hour="2026-12-25T17:00:00"),
        _hour(o3="0", hour="2026-12-25T22:00:00"),
        _hour(o3="0", hour="2026-12-25T23:00:00"),
        _hour(sO2="3", hour="2026-12-25T10:00:00"),
        _hour(sO2="0", hour="2026-12-25T11:00:00"),
        _hour(sO2="0", hour="2026-12-25T12:00:00"),
    ], allowed_stations={"3011A"}, since=since, now=now)
    assert night == []
    # 启用水位线前的小时不回填
    old = rule_clues.build_value_candidates(
        [_hour(pM10="-1", hour="2026-12-25T08:00:00")],
        allowed_stations={"3011A"}, since=since, now=now)
    assert old == []
    # 站范围过滤
    blocked = rule_clues.build_value_candidates(
        [_hour(code="7099A", pM10="-1", hour="2026-12-25T10:00:00")],
        allowed_stations={"3011A"}, since=since, now=now)
    assert blocked == []


class _FakeEvidence:
    def __init__(self):
        self.station_data_tool = object()


@pytest.mark.asyncio
async def test_service_sync_rule_events_merges_into_same_station_day_bucket(tmp_path, monkeypatch):
    monkeypatch.setenv("SMART_EVENT_STORAGE", "file")
    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=_FakeEvidence())
    since = datetime(2026, 12, 25, 12, 0)
    monkeypatch.setattr(rule_clues, "fetch_provincial_station_codes", _stub({"3011A", "3002A", "3003A"}))
    monkeypatch.setattr(rule_clues, "fetch_qc_failures", _stub([]))
    monkeypatch.setattr(rule_clues, "fetch_hourly_records", _stub([]))
    initialized = await service.sync_rule_clue_events(now=since.astimezone(), lookback_hours=24)
    assert initialized["status"] == "success" and initialized["created_events"] == 0

    qc_rows = [_qc(rid="qr-1", station="3011A", occurrence="2026-12-25 13:45:00")]
    hourly_rows = [
        _hour(code="3002A", pM10="-1.5", hour="2026-12-25T14:00:00"),
        _hour(code="3003A", o3="80", hour="2026-12-25T12:00:00"),
        _hour(code="3003A", o3="0", hour="2026-12-25T13:00:00"),
        _hour(code="3003A", o3="0", hour="2026-12-25T14:00:00"),
    ]
    monkeypatch.setattr(rule_clues, "fetch_qc_failures", _stub(qc_rows))
    monkeypatch.setattr(rule_clues, "fetch_hourly_records", _stub(hourly_rows))
    result = await service.sync_rule_clue_events(now=(since + timedelta(hours=3)).astimezone(), lookback_hours=24)
    assert result["status"] == "success"
    assert result["qc_triggers"] == 1 and result["negative_triggers"] == 1 and result["zero_triggers"] == 2
    assert result["created_events"] == 3 and result["merged_events"] == 1
    store = service._load_store()
    events = {event["site_id"]: event for event in store["events"]}
    assert set(events) == {"3011A", "3002A", "3003A"}
    qc_event = events["3011A"]
    assert qc_event["event_name"] == "测试站质控不合格线索待研判事件"
    assert qc_event["source_alarm_rule_type"] == "质控不合格"
    neg_event = events["3002A"]
    assert neg_event["event_name"] == "测试站数据异常线索待研判事件"
    assert neg_event["source_alarm_rule_type"] == "负值或无效值"
    zero_event = events["3003A"]
    assert zero_event["clue_count"] == 2
    assert {tag["tag_name"] for tag in zero_event["clue_tags"]} == {"负值或无效值"}
    assert store["rule_clue_state"]["started_at"] == since.isoformat()
    assert store["last_rule_clue_sync"]["created_events"] == 3

    # 同窗口再次扫描不重复建事件/不重复加标签
    repeat = await service.sync_rule_clue_events(now=(since + timedelta(hours=4)).astimezone(), lookback_hours=24)
    assert repeat["created_events"] == 0 and repeat["merged_events"] == 0
    events_again = service._load_store()["events"]
    assert len(events_again) == 3
    assert sum(len(event["clue_tags"]) for event in events_again) == 4


@pytest.mark.asyncio
async def test_service_sync_merges_with_existing_platform_alarm_event(tmp_path, monkeypatch):
    monkeypatch.setenv("SMART_EVENT_STORAGE", "file")
    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=_FakeEvidence())
    monkeypatch.setattr(rule_clues, "fetch_provincial_station_codes", _stub({"3011A"}))
    monkeypatch.setattr(rule_clues, "fetch_qc_failures", _stub([]))
    monkeypatch.setattr(rule_clues, "fetch_hourly_records", _stub([]))
    since = datetime(2026, 12, 25, 12, 0)
    await service.sync_rule_clue_events(now=since.astimezone(), lookback_hours=24)
    # 同站同日已有平台告警事件桶
    service._upsert_events([normalize_alarm_event({
        "id": 9001, "stacode": "3011A", "positionName": "测试站",
        "alarmtime": "2026-12-25 09:00:00", "ddRuleType": "仪器状态超上下限报警",
        "content": "NO2-TE-42-采样流量的值为0.300l/min，低于限定值【0.400】",
    })])
    monkeypatch.setattr(
        rule_clues, "fetch_qc_failures",
        _stub([_qc(rid="qr-2", station="3011A", occurrence="2026-12-25 13:45:00")]),
    )
    result = await service.sync_rule_clue_events(now=(since + timedelta(hours=2)).astimezone(), lookback_hours=24)
    assert result["created_events"] == 0 and result["merged_events"] == 1
    store = service._load_store()
    assert len(store["events"]) == 1
    event = store["events"][0]
    assert event["event_id"] == "alarm:9001"
    assert {tag["tag_name"] for tag in event["clue_tags"]} == {"仪器状态超上下限报警", "质控不合格"}


@pytest.mark.asyncio
async def test_qc_alarm_bypasses_maintenance_mark_suppression(tmp_path, monkeypatch):
    from app.services import jiangsu_smart_event_notifications as n

    monkeypatch.setenv("SMART_EVENT_STORAGE", "file")
    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=_FakeEvidence())
    monkeypatch.setattr(service, "_needs_event_evidence", lambda item: False)
    now = datetime(2026, 12, 25, 14, 0).astimezone()
    event = {
        "event_id": "alarm:qc-qr-3", "site_id": "3011A", "event_start_time": "2026-12-25T13:45:00",
        "event_end_time": "2026-12-25T13:45:00", "evidence_checked_at": now.isoformat(),
        "operation_marks": {"hour": {now.strftime("%Y-%m-%d %H"): {"NO": ["PS"]}}, "five": {}},
        "clue_tags": [{
            "tag_id": "alarm:qc-qr-3:alarm", "tag_source": "子站报警", "tag_category": "报警",
            "tag_name": "质控不合格", "tag_display_text": "报警：质控不合格（NO 跨度检查 不合格，相对误差超控制限）",
            "tag_start_time": now.isoformat(),
        }],
    }
    store = {"events": [event], "tasks": []}
    service._save_store(store)
    config = {"alarm_push_enabled": True, "rescan_lookback_hours": 24,
              "alarm_push_start": (now - timedelta(days=1)).isoformat()}
    result = await n.classify_alarms(service, now, config)
    assert result["classified"] == {"maintenance": 0, "repeat": 0, "pending": 1}
    assert service._load_store()["alarm_push_state"]["alarm_notifications"][
        "alarm:qc-qr-3:alarm"]["status"] == "pending"


@pytest.mark.asyncio
async def test_qc_push_requires_p1_or_data_impact(monkeypatch, tmp_path):
    from app.services import jiangsu_smart_event_notifications as n

    now = datetime.now().astimezone().replace(minute=0, second=0, microsecond=0)
    event = {
        "event_id": "ev-qc", "site_id": "3011A", "event_name": "测试站质控不合格线索待研判事件",
        "clue_tags": [{
            "tag_id": "qc-1", "tag_source": "子站报警", "tag_category": "报警",
            "tag_name": "质控不合格", "tag_display_text": "报警：质控不合格（NO 跨度检查 不合格）",
            "tag_start_time": now.isoformat(),
        }],
    }
    store = {"events": [event], "tasks": [], "alarm_push_state": {"alarm_notifications": {
        "qc-1": {"status": "pending", "at": now.isoformat(), "wait_from": now.isoformat()},
    }}}

    class Service:
        async def aload_store(self):
            return store

        async def asave_store(self, value):
            assert value is store

        def _needs_event_evidence(self, item):
            return False

    async def resolve(site):
        return {"ok": True, "group_name": "测试组"}

    monkeypatch.setattr(n.dispatch_routing, "resolve_station_group", resolve)
    queue = n.wechat_push_queue
    enqueue = queue.enqueue_wechat_message
    monkeypatch.setattr(queue, "enqueue_wechat_message", lambda *a, **kw: enqueue(*a, **kw, root=tmp_path))
    cfg = {"alarm_push_enabled": True, "rescan_lookback_hours": 24,
           "alarm_push_start": (now - timedelta(days=1)).isoformat()}

    # 研判结论：无数据影响且 P2 -> 不推送，记 filtered
    event.update({"judged_clue_ids": ["qc-1"], "ai_judgment": {"execution_id": "e"},
                  "ai_data_impact": "无数据影响", "ai_suggested_level": "P2"})
    result = await n.notify(Service(), now, cfg)
    assert result["filtered"] == 1 and result["outcomes"] == []
    entry = store["alarm_push_state"]["alarm_notifications"]["qc-1"]
    assert entry["status"] == "filtered" and entry["reason"] == "qc_not_p1_or_impact"
    assert not queue.list_pending_messages(root=tmp_path)

    # 研判 P1 或有数据影响 -> 推送
    for idx, update in enumerate((
        {"ai_data_impact": "无数据影响", "ai_suggested_level": "P1"},
        {"ai_data_impact": "有数据影响", "ai_suggested_level": "P3"},
    ), start=2):
        tag_id = f"qc-{idx}"
        event["clue_tags"] = [{
            "tag_id": tag_id, "tag_source": "子站报警", "tag_category": "报警",
            "tag_name": "质控不合格", "tag_display_text": "报警：质控不合格（NO 跨度检查 不合格）",
            "tag_start_time": now.isoformat(),
        }]
        event.update({"judged_clue_ids": [tag_id], **update})
        store["alarm_push_state"]["alarm_notifications"][tag_id] = {
            "status": "pending", "at": now.isoformat(), "wait_from": now.isoformat(),
        }
        pushed = await n.notify(Service(), now, cfg)
        assert len(pushed["outcomes"]) == 1 and pushed["outcomes"][0]["status"] == "queued"
        assert store["alarm_push_state"]["alarm_notifications"][tag_id]["status"] == "queued"
    assert len(queue.list_pending_messages(root=tmp_path)) == 2


@pytest.mark.asyncio
async def test_sync_rule_events_reports_partial_failure_and_keeps_other_source(tmp_path, monkeypatch):
    monkeypatch.setenv("SMART_EVENT_STORAGE", "file")
    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=_FakeEvidence())
    since = datetime(2026, 12, 25, 12, 0)
    monkeypatch.setattr(rule_clues, "fetch_provincial_station_codes", _stub({"3011A"}))
    monkeypatch.setattr(rule_clues, "fetch_qc_failures", _stub([]))
    monkeypatch.setattr(rule_clues, "fetch_hourly_records", _stub([]))
    await service.sync_rule_clue_events(now=since.astimezone(), lookback_hours=24)

    async def broken(start, end):
        raise RuntimeError("质控表不可用")

    monkeypatch.setattr(rule_clues, "fetch_qc_failures", broken)
    monkeypatch.setattr(
        rule_clues, "fetch_hourly_records",
        _stub([_hour(pM10="-1", hour="2026-12-25T14:00:00")]),
    )
    result = await service.sync_rule_clue_events(now=(since + timedelta(hours=3)).astimezone(), lookback_hours=24)
    assert result["status"] == "partial"
    assert result["negative_triggers"] == 1 and result["created_events"] == 1
    assert result["errors"] and "质控表不可用" in result["errors"][0]

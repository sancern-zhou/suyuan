"""智能事件工作台队列：阶段口径、库内查询与文件模式、派单预填。"""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime

import pytest
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.schema import CreateTable


@compiles(JSONB, "sqlite")
def compile_jsonb_as_sqlite_json(type_, compiler, **kwargs):
    return "JSON"


from app.db.models.jiangsu_smart_event_db import SmartEventDB, SmartEventTaskDB
from app.db.models.jiangsu_task_review_db import TaskReviewDB
from app.services import jiangsu_smart_event_db as smart_event_db
from app.services.jiangsu_smart_event_workbench import (
    ACTIVE_CARD_STATUSES,
    STAGE_BY_STATE,
    STAGE_ORDER,
    WORKBENCH_REVIEW_COLUMNS,
    card_status_of,
    day_window,
    dispatch_draft,
    effective_event_status,
    matches_workbench_filters,
    project_workbench_event,
    review_state_of,
    sort_key,
    state_label,
    states_for_stage,
    workbench_event_fields,
)


def test_fault_order_form_feedback_gets_its_own_flow_label():
    """关联故障单的处理表单反馈在处置记录里有自己的名称，不与平台工单反馈混淆。"""
    from app.services.jiangsu_smart_event_workbench import _flow_record_view

    view = _flow_record_view({"action": "event_feedback", "summary": "收到故障工单处理反馈：更换采样泵",
                              "details": {"source": "app_fault_order", "feedback": "更换采样泵",
                                          "work_order_code": "FA-FORM"}})
    assert view["action_label"] == "故障工单处理反馈" and view["work_order_code"] == "FA-FORM"
    assert view["feedback"] == "更换采样泵"


def test_states_for_stage_matches_workbench_stage_vocabulary():
    assert STAGE_ORDER == ("review", "blocked", "working", "queued", "done")
    assert set(STAGE_BY_STATE) == {
        "awaiting_review", "rerunning", "rejected", "rerun_failed", "archived"
    }
    # 默认视图只看未结束的事件；queued 只收未出研判的事件，队列为空
    assert states_for_stage("") == ("awaiting_review", "rerunning", "rejected", "rerun_failed")
    assert states_for_stage(None) == ("awaiting_review", "rerunning", "rejected", "rerun_failed")
    assert states_for_stage("all") is None
    assert states_for_stage("review") == ("awaiting_review",)
    # 用户口径没有"受阻"：已退回与研判失败都归入"待研判"（working）
    assert states_for_stage("working") == ("rerunning", "rejected", "rerun_failed")
    assert states_for_stage("blocked") == ()
    assert states_for_stage("done") == ("archived",)
    assert states_for_stage("queued") == ()
    with pytest.raises(ValueError, match="unknown_workbench_stage"):
        states_for_stage("pending")


def test_day_window_is_local_half_open_range():
    assert day_window(None, None) == (None, None)
    assert day_window("2026-12-10", "2026-12-10") == (
        datetime(2026, 12, 10), datetime(2026, 12, 11),
    )
    assert day_window(date_from="2026-12-10")[0] == datetime(2026, 12, 10)
    assert day_window(date_to="2026-12-10")[1] == datetime(2026, 12, 11)
    with pytest.raises(ValueError, match="invalid_workbench_date"):
        day_window("2026-13-01", None)


@pytest.mark.parametrize("event_status", ["待复核", "待归档", "待反馈", "已反馈", "已归档", "未研判"])
@pytest.mark.parametrize("archived", [False, True])
@pytest.mark.parametrize("review_status", [None, "pending_review", "in_disposal", "rejected", "archived"])
def test_effective_status_agrees_with_service_review_states(monkeypatch, event_status, archived, review_status):
    """队列的有效状态必须与事件列表同口径（JiangsuSmartEventService._with_review_states）。"""
    from app.services.jiangsu_smart_event import JiangsuSmartEventService
    from app.services import task_review

    review = {"review_id": "r1", "status": review_status} if review_status else None
    monkeypatch.setattr(task_review, "load_reviews", lambda ids, **kwargs: {"r1": review} if review else {})
    event = {"event_id": "e1", "event_status": event_status, "archived": archived}
    if review_status:
        event["review_id"] = "r1"
    expected = JiangsuSmartEventService._with_review_states({"events": [dict(event)]})["events"][0]["event_status"]
    assert effective_event_status(event, review) == expected


def test_card_status_only_reads_the_latest_judgment_card():
    failed = {"task_type": "ai_judgment", "status": "执行失败", "retry_exhausted": True, "created_at": "2026-12-10T08:00:00"}
    # 早先轮次失败且重试耗尽，之后新一轮已排队：按最新一张算
    assert card_status_of([failed, {"task_type": "ai_judgment", "status": "待执行", "created_at": "2026-12-10T09:00:00"}]) == "待执行"
    # 乱序传入也按创建时间取最新
    assert card_status_of([
        {"task_type": "ai_judgment", "status": "已完成", "created_at": "2026-12-10T09:00:00"}, failed,
    ]) is None
    assert card_status_of([failed]) == "failed"
    # 最新卡失败但还会自动重试：不算受阻
    assert card_status_of([{**failed, "retry_exhausted": False}]) is None
    for status in ACTIVE_CARD_STATUSES:
        assert card_status_of([{"task_type": "ai_judgment", "status": status, "created_at": "2026-12-10T09:00:00"}]) == status
    # 其他类型的任务卡不参与
    assert card_status_of([{"task_type": "evidence", "status": "执行中"}]) is None
    assert card_status_of([]) is None


def test_review_state_precedence():
    event = {"event_id": "e1", "event_status": "已反馈"}
    assert review_state_of(event, {"status": "pending_review"}, "执行中") == "rerunning"
    # 退回后增量研判失败：说清失败比说清退回更有用
    assert review_state_of(event, {"status": "rejected"}, "failed") == "rerun_failed"
    assert review_state_of(event, {"status": "rejected"}, None) == "rejected"
    assert review_state_of(event, {"status": "pending_review"}, "failed") == "rerun_failed"
    assert review_state_of(event, {"status": "pending_review"}) == "awaiting_review"
    # 已归档优先于仍在排队的卡
    assert review_state_of({"event_id": "e1", "event_status": "待复核"}, {"status": "archived"}, "待执行") == "archived"


def test_state_labels():
    assert state_label("archived", "已归档") == "已归档"
    assert state_label("rerunning", "已反馈", "执行中") == "增量研判中"
    assert state_label("rerunning", "已反馈", "待执行") == "待增量研判"
    assert state_label("rejected", "待复核") == "已退回"
    assert state_label("rerun_failed", "待复核") == "增量研判失败"
    assert state_label("awaiting_review", "待归档") == "待归档"
    assert state_label("awaiting_review", "") == "待复核"


def test_row_actions_follow_backend_admission_statuses():
    def row(event_status, review_status, card_status=None, version=1, event_type="疑似仪器故障"):
        review = {"review_id": "r1", "status": review_status, "version": version, "decision": "approve",
                  "summary": "研判结论", "updated_at": "2026-12-10T10:00:00"} if review_status else None
        return project_workbench_event(
            {"event_id": "e1", "event_status": event_status, "site_name": "甲站", "review_id": "r1",
             "event_type": event_type, "ai_event_type": event_type},
            review, card_status=card_status,
        )

    # 人工处置只有派单与归档；事件反馈由平台工单完结回流写入，行上不给出反馈入口
    # 待复核：派单、归档都可以
    assert row("待复核", "pending_review")["actions"] == {"dispatch": True, "archive": True}
    assert row("已反馈", "pending_review")["actions"] == {"dispatch": True, "archive": True}
    # 待反馈（已派单）：不能再派单，可以归档
    assert row("待反馈", "pending_review")["actions"] == {"dispatch": False, "archive": True}
    # 增量研判中：派单不看审核版本照常可派；归档等新一轮结论
    working = row("已反馈", "rejected", "待执行")
    assert working["actions"] == {"dispatch": True, "archive": False}
    assert (working["status"], working["review_state"], working["stage"]) == ("待增量研判", "rerunning", "working")
    # 增量研判失败：可以直接派单，不能归档；阶段归入"待研判"，不暴露"受阻"
    failed = row("已反馈", "rejected", "failed")
    assert failed["actions"] == {"dispatch": True, "archive": False}
    assert (failed["status"], failed["stage"]) == ("增量研判失败", "working")
    # 已归档：处置入口全部关闭
    archived = row("待复核", "archived")
    assert archived["actions"] == {"dispatch": False, "archive": False}
    assert (archived["status"], archived["archived"], archived["stage"]) == ("已归档", True, "done")
    # 已退回且没有排上增量卡：仍可派单
    assert row("已反馈", "rejected")["actions"] == {"dispatch": True, "archive": False}
    # 没有审核记录：不能归档
    assert row("待复核", None)["actions"]["archive"] is False
    # in_disposal 是存量状态，事件有效状态折算为待反馈
    legacy = row("待复核", "in_disposal")
    assert legacy["event_status"] == "待反馈" and legacy["actions"] == {"dispatch": False, "archive": True}
    # 仅平台三类告警工单对应的最终事件类型自动生成待派发工单；其他类型无草稿且不能派单
    for event_type in ("合规运维核查", "疑似外界环境影响", "数据异常待研判", "其他待人工复核"):
        other = row("待复核", "pending_review", event_type=event_type)
        assert other["actions"] == {"dispatch": False, "archive": True}
        assert other["dispatch_draft"] is None


def test_dispatch_draft_is_prefilled_from_event_and_review():
    draft = dispatch_draft(
        {"site_name": "甲站", "event_type": "疑似雾炮喷淋", "ai_event_type": "疑似雾炮喷淋",
         "clue_tags": [{"tag_name": "疑似雾炮喷淋"}], "ai_task_priority": "urgent",
         "ai_data_impact": "无数据影响"},
        {"summary": "研判结论全文"},
    )
    assert draft == {
        "order_type": "FogCannon", "order_type_label": "雾炮喷淋报警", "urgency_type": "Urgent",
        "issued_types": ["App"], "assignee": "运维处置人员", "title": "甲站智能事件处置工单",
        "description": "研判结论全文",
    }
    # 没有研判结论时依次退到数据影响、线索标签、固定说明；已记录的平台类型优先
    fallback = dispatch_draft({"site_name": "乙站", "ai_event_type": "疑似仪器故障",
                               "ai_judgment": {"final_response": "研判全文"},
                               "platform_order_type": "InstrumentFault"})
    assert (fallback["order_type"], fallback["order_type_label"], fallback["urgency_type"]) == (
        "InstrumentFault", "仪器故障报警", "Middle",
    )
    assert fallback["description"] == "研判全文" and fallback["title"] == "乙站智能事件处置工单"
    assert dispatch_draft({"primary_clue_tag": "疑似仪器故障",
                           "ai_event_type": "疑似仪器故障"})["description"] == "疑似仪器故障"
    assert dispatch_draft({}) is None
    # 只有三类可派单事件自动生成待派发工单；其余事件类型不生成
    for event_type in ("合规运维核查", "疑似外界环境影响", "数据异常待研判", "其他待人工复核"):
        assert dispatch_draft({"site_name": "丁站", "ai_event_type": event_type}) is None
    # 设备故障类（仪器故障分类）仍映射到仪器故障报警
    assert dispatch_draft({"ai_event_type": "疑似公共系统异常"})["order_type"] == "InstrumentFault"
    # 详情接口的装饰字段与队列预填同源
    fields = workbench_event_fields({"site_name": "丙站", "ai_event_type": "疑似人员进入采样区干扰操作",
                                     "platform_order_type": "PersonIntrusion"}, None)
    assert fields == {
        "platform_order_type": "PersonIntrusion", "platform_order_type_label": "人员入侵报警",
        "dispatch_draft": dispatch_draft({"site_name": "丙站", "ai_event_type": "疑似人员进入采样区干扰操作",
                                          "platform_order_type": "PersonIntrusion"}, None),
        "dispatch_draft_updated_at": None, "dispatch_allowed": True, "closure_blocker": "", "round_changes": [],
    }
    assert workbench_event_fields({"ai_event_type": "疑似人员进入采样区干扰操作"})["platform_order_type_label"] == "人员入侵报警"
    other_fields = workbench_event_fields({"ai_event_type": "合规运维核查"})
    assert other_fields["dispatch_draft"] is None and other_fields["dispatch_allowed"] is False
    assert other_fields["platform_order_type"] is None and other_fields["platform_order_type_label"] == ""
    # 待派发草稿覆盖只改指定字段，其余仍跟随事件/审核默认值；修改时间随详情与队列返回
    event = {
        "site_name": "丙站", "ai_event_type": "疑似人员进入采样区干扰操作",
        "platform_order_type": "PersonIntrusion", "ai_task_priority": "urgent",
        "ai_judgment": {"final_response": "研判全文"},
        "dispatch_draft_override": {
            "order_type": "FogCannon", "urgency_type": "Normal",
            "title": "自定义标题", "assignee": "张三", "issued_types": ["App", "SMS"],
        },
        "dispatch_draft_updated_at": "2026-12-16T10:00:00+08:00",
    }
    overridden = dispatch_draft(event, None)
    assert overridden["order_type"] == "FogCannon" and overridden["order_type_label"] == "雾炮喷淋报警"
    assert overridden["urgency_type"] == "Normal"
    assert overridden["title"] == "自定义标题" and overridden["assignee"] == "张三"
    assert overridden["issued_types"] == ["App", "SMS"]
    assert overridden["description"] == "研判全文"
    fields = workbench_event_fields(event, None)
    assert fields["dispatch_draft_updated_at"] == "2026-12-16T10:00:00+08:00"
    assert fields["dispatch_draft"]["title"] == "自定义标题"


def test_dispatch_draft_description_prefers_llm_work_order_content_and_falls_back():
    event = {
        "site_name": "甲站", "ai_event_type": "疑似仪器故障",
        "primary_clue_tag": "疑似仪器故障", "ai_data_impact": "有数据影响",
        "ai_judgment": {"final_response": "研判摘要"},
        "ai_structured_judgment": {
            "work_order_content": "现象：NO2 采样流量偏低；影响：小时数据受损；可能原因：疑似采样管路堵塞。",
            "narrative": {
                "event_alarm": "12 月 10 日 08–09 时 PM2.5 小时值持续偏低，伴采样流量低报警",
                "event_cause": "疑似采样管路堵塞",
                "event_impact": "PM2.5 小时数据有效性受影响",
            },
        },
    }
    assert dispatch_draft(event)["description"] == "现象：NO2 采样流量偏低；影响：小时数据受损；可能原因：疑似采样管路堵塞。"
    # 旧事件没有模型生成的工单内容时退回研判结论/审核摘要，不再从叙事三段拼接
    legacy_event = {"site_name": "乙站", "ai_event_type": "疑似仪器故障",
                    "primary_clue_tag": "疑似仪器故障",
                    "ai_structured_judgment": {"narrative": {"event_alarm": "NO2 小时值异常"}}}
    assert dispatch_draft(legacy_event, {"summary": "研判摘要"})["description"] == "研判摘要"
    partial = dispatch_draft(
        {"ai_event_type": "疑似雾炮喷淋", "primary_clue_tag": "疑似雾炮喷淋", "ai_data_impact": "无数据影响",
         "ai_structured_judgment": {"narrative": {"event_alarm": "站点周边有喷淋作业线索"}},
         "ai_judgment": {"final_response": "无数据影响，疑似区域外源影响"}},
    )["description"]
    assert partial == "无数据影响，疑似区域外源影响"


def test_normalize_dispatch_draft_patch_validates_and_self_heals():
    from app.services.jiangsu_smart_event_workbench import normalize_dispatch_draft_patch

    patch = normalize_dispatch_draft_patch({
        "order_type": "雾炮喷淋报警", "urgency_type": "紧急", "issued_types": ["App", "短信", "App"],
        "assignee": " 张三 ", "title": " 工单标题 ", "description": " 内容 ",
    })
    assert patch == {
        "order_type": "FogCannon", "urgency_type": "Urgent",
        "issued_types": ["App", "SMS"], "assignee": "张三", "title": "工单标题", "description": "内容",
    }
    assert normalize_dispatch_draft_patch({"order_type": "PersonIntrusion"}) == {"order_type": "PersonIntrusion"}
    with pytest.raises(ValueError, match="报警类型"):
        normalize_dispatch_draft_patch({"order_type": "不存在"})
    with pytest.raises(ValueError, match="紧急程度"):
        normalize_dispatch_draft_patch({"urgency_type": "High"})
    with pytest.raises(ValueError, match="下发方式"):
        normalize_dispatch_draft_patch({"issued_types": []})
    with pytest.raises(ValueError, match="工单标题"):
        normalize_dispatch_draft_patch({"title": "  "})
    assert normalize_dispatch_draft_patch({"description": "字" * 120}) == {"description": "字" * 120}
    with pytest.raises(ValueError, match="工单内容"):
        normalize_dispatch_draft_patch({"description": "字" * 121})
    with pytest.raises(ValueError, match="不支持修改的字段"):
        normalize_dispatch_draft_patch({"unknown": "x"})
    with pytest.raises(ValueError, match="至少提供一项"):
        normalize_dispatch_draft_patch({})


def test_work_order_view_reads_left_panel_work_order_flow_and_pending_draft():
    from app.services.jiangsu_smart_event_workbench import work_order_view

    feedback = {
        "operation_id": "op:feedback", "action": "event_feedback", "summary": "收到平台工单反馈",
        "actor": {"username": "system"}, "created_at": "2026-12-10T10:00:00+08:00",
        "details": {"source": "platform_sync", "feedback": "现场已清理", "attachments": ["现场.jpg"]},
    }
    sync = {
        "operation_id": "op:sync", "action": "platform_order_sync", "summary": "平台工单流转：处置中",
        "actor": {"username": "system"}, "created_at": "2026-12-10T10:05:00+08:00",
        "details": {"work_order_code": "WO-1", "order_status": "Processing", "node": "处置中", "order_type": "FogCannon"},
    }
    pending_event = {
        "event_id": "EVT-1", "event_status": "待复核", "site_name": "丙站",
        "ai_event_type": "疑似人员进入采样区干扰操作",
        "platform_order_type": "PersonIntrusion",
        "dispatch_draft_override": {"title": "草稿标题"},
        "operation_records": [feedback, sync],
    }
    review = {
        "human_decision": {
            "action": "reject", "comment": "补充现场核实", "occurred_at": "2026-12-10T09:00:00+08:00",
            "actor": {"username": "审核员"},
        },
    }
    view = work_order_view(pending_event, review)
    assert view["dispatched"] is False and view["dispatch"] is None
    assert view["pending_dispatch"]["title"] == "草稿标题"
    assert view["pending_dispatch"]["order_type"] == "PersonIntrusion"
    assert view["pending_dispatch_editable"] is True
    assert [record["action"] for record in view["flow_records"]] == ["event_feedback", "platform_order_sync"]
    assert view["flow_records"][0]["action_label"] == "平台工单反馈"
    assert view["flow_records"][0]["feedback"] == "现场已清理"
    assert view["flow_records"][0]["attachments"] == ["现场.jpg"]
    assert view["flow_records"][1]["node"] == "处置中"
    assert view["human_decision"] == {
        "action": "reject", "action_label": "退回重研", "comment": "补充现场核实",
        "occurred_at": "2026-12-10T09:00:00+08:00", "actor": "审核员",
    }

    dispatch_record = {
        "operation_id": "op:dispatch", "action": "dispatch_order", "summary": "派单处置：已派单标题",
        "actor": {"username": "审核员"}, "created_at": "2026-12-10T09:30:00+08:00",
        "details": {
            "order_type": "FogCannon", "urgency_type": "Urgent", "issued_types": ["App"],
            "assignee": "张三", "title": "已派单标题", "description": "请现场核实",
        },
    }
    dispatched_event = {
        "event_id": "EVT-1", "event_status": "待反馈", "site_name": "丙站",
        "platform_order_code": "WO-9", "platform_order_type": "FogCannon",
        "operation_records": [dispatch_record, feedback],
    }
    dispatched = work_order_view(dispatched_event, None)
    assert dispatched["dispatched"] is True and dispatched["pending_dispatch"] is None
    assert dispatched["pending_dispatch_editable"] is False
    assert dispatched["platform_order_code"] == "WO-9"
    assert dispatched["dispatch"]["title"] == "已派单标题"
    assert dispatched["dispatch"]["urgency_type"] == "Urgent"
    assert dispatched["dispatch"]["dispatched_by"] == "审核员"
    assert [record["action"] for record in dispatched["flow_records"]] == ["event_feedback"]
    # 非三类可派单事件：即使未派单、状态待复核，也不显示待派发工单
    other_pending = work_order_view({
        "event_id": "EVT-2", "event_status": "待复核", "site_name": "丁站",
        "ai_event_type": "合规运维核查", "operation_records": [],
    }, None)
    assert other_pending["pending_dispatch"] is None and other_pending["pending_dispatch_editable"] is False


def test_linked_app_fault_order_closes_the_dispatch_entry_until_voided():
    """关联到运维自建的故障单：队列不给派单、左栏收起待派发工单；作废后恢复；已派单照旧。"""
    from app.services.jiangsu_smart_event_workbench import (
        project_workbench_event, work_order_view, workbench_event_fields,
    )

    linked = {
        "event_id": "EVT-1", "event_status": "待复核", "site_name": "丙站",
        "ai_event_type": "疑似仪器故障",
        "app_fault_orders": {"FA1": {"workingOrderCode": "FA1", "match": "station_day_device", "orderStatus": "Doing"}},
    }
    review = {"review_id": "r1", "status": "pending_review", "version": 1}
    row = project_workbench_event(linked, review)
    assert row["actions"] == {"dispatch": False, "archive": False} and row["app_fault_order_count"] == 1
    view = work_order_view(linked, review)
    assert view["pending_dispatch"] is None and view["pending_dispatch_editable"] is False
    assert workbench_event_fields(linked, review)["dispatch_allowed"] is False

    voided = dict(linked, app_fault_orders={"FA1": {"workingOrderCode": "FA1", "orderStatus": "Invalid"}})
    assert project_workbench_event(voided, review)["actions"]["dispatch"] is True
    assert work_order_view(voided, review)["pending_dispatch"] is not None
    assert workbench_event_fields(voided, review)["dispatch_allowed"] is True

    dispatched = dict(linked, event_status="待反馈", platform_order_code="WO-9")
    dispatched_view = work_order_view(dispatched, None)
    assert dispatched_view["dispatched"] is True and dispatched_view["platform_order_code"] == "WO-9"
    assert project_workbench_event(dispatched, review)["actions"] == {"dispatch": False, "archive": False}


def test_detail_review_columns_exclude_history_and_submission():
    assert "history" not in WORKBENCH_REVIEW_COLUMNS and "submission" not in WORKBENCH_REVIEW_COLUMNS
    assert "review_id" in WORKBENCH_REVIEW_COLUMNS


def test_file_mode_rows_sort_by_stage_then_update_time():
    def row(event_id, state, updated_at, **overrides):
        base = {"event_id": event_id, "review_state": state, "updated_at": updated_at, "event_status": "待复核",
                "event_name": event_id, "site_name": "甲站", "event_type": "数据异常", "decision": "approve"}
        return {**base, **overrides}

    rows = [
        row("done", "archived", "2026-12-10T12:00:00"),
        row("review-old", "awaiting_review", "2026-12-10T09:00:00"),
        row("review-new", "awaiting_review", "2026-12-10T11:00:00"),
        row("blocked", "rerun_failed", "2026-12-10T08:00:00"),
        row("review-untimed", "awaiting_review", None),
    ]
    assert [item["event_id"] for item in sorted(rows, key=sort_key)] == [
        "review-new", "review-old", "review-untimed", "blocked", "done",
    ]
    assert all(STAGE_ORDER.index(STAGE_BY_STATE[item["review_state"]]) >= 0 for item in rows)


def test_file_mode_filters():
    row = {
        "event_id": "EV-1", "event_name": "甲站数据异常", "initial_event_name": "甲站数据异常", "site_id": "S1",
        "site_name": "甲站", "event_status": "待复核", "event_type": "数据异常", "ai_suggested_level": "P1",
        "decision": "approve", "updated_at": "2026-12-10T10:20:00",
    }
    assert matches_workbench_filters(row, keyword="数据")
    assert matches_workbench_filters(row, keyword=" s1 ")
    assert matches_workbench_filters(row, site="甲站", status="待复核", event_types=["数据异常"],
                                     decision="approve", date_from="2026-12-10", date_to="2026-12-10")
    assert not matches_workbench_filters(row, keyword="乙站")
    assert not matches_workbench_filters(row, site="乙站")
    assert not matches_workbench_filters(row, status="已归档")
    assert not matches_workbench_filters(row, event_type="站房环境")
    assert not matches_workbench_filters(row, level="P3")
    assert not matches_workbench_filters(row, decision="reject")
    assert not matches_workbench_filters(row, date_from="2026-12-11")
    assert not matches_workbench_filters(row, date_to="2026-12-09")
    # 缺少更新时间的行不受日期窗口排除
    assert matches_workbench_filters({**row, "updated_at": None}, date_from="2026-12-11")


def _file_service(monkeypatch, store, reviews):
    """文件模式的队列不碰磁盘：事件库与审核记录都从内存给。"""
    from app.services import task_review
    from app.services.jiangsu_smart_event import JiangsuSmartEventService

    service = JiangsuSmartEventService.__new__(JiangsuSmartEventService)
    monkeypatch.setattr(service, "_load_list_store", lambda: store)
    monkeypatch.setattr(task_review, "load_reviews", lambda ids, **kwargs: reviews)
    return service


def _stored(event_id, status, review_id, updated, **extra):
    return {
        "event_id": event_id, "event_status": status, "review_id": review_id, "site_name": "甲站",
        "event_name": event_id, "event_type": "数据异常", "ai_suggested_level": "P1", "updated_at": updated, **extra,
    }


STORE = {
    "events": [
        _stored("review-1", "待复核", "r1", "2026-12-10T09:00:00"),
        _stored("review-2", "待复核", "r2", "2026-12-10T11:00:00"),
        _stored("feedback", "已反馈", "r3", "2026-12-10T12:00:00"),
        _stored("archived", "已归档", "r4", "2026-12-10T07:00:00"),
        _stored("unjudged", "未研判", None, "2026-12-10T14:00:00"),
    ],
    "tasks": [
        {"task_id": "t3", "event_id": "feedback", "task_type": "ai_judgment", "status": "待执行",
         "created_at": "2026-12-10T12:01:00"},
    ],
}
REVIEWS = {
    "r1": {"review_id": "r1", "status": "pending_review", "version": 1, "decision": "approve", "summary": "结论 1",
           "updated_at": "2026-12-10T10:00:00"},
    "r2": {"review_id": "r2", "status": "pending_review", "version": 1, "decision": "needs_action",
           "updated_at": "2026-12-10T11:00:00"},
    "r3": {"review_id": "r3", "status": "rejected", "version": 2, "decision": "reject",
           "updated_at": "2026-12-10T12:00:00"},
    "r4": {"review_id": "r4", "status": "archived", "version": 2, "updated_at": "2026-12-10T07:30:00"},
}


async def test_file_mode_queue_counts_filters_and_pages(monkeypatch):
    service = _file_service(monkeypatch, STORE, REVIEWS)
    default_view = await asyncio.to_thread(
        service._list_workbench_events_from_files, states=states_for_stage(""), limit=10, offset=0,
        keyword=None, site=None, status=None, event_type=None, event_types=None, level=None,
        decision=None, date_from=None, date_to=None,
    )
    assert [row["event_id"] for row in default_view["events"]] == ["review-2", "review-1", "feedback"]
    assert default_view["total"] == 3
    assert default_view["counts"] == {"review": 2, "blocked": 0, "working": 1, "queued": 0, "done": 1}
    assert default_view["filters"] == {"sites": ["甲站"], "types": ["数据异常"], "statuses": sorted(["待复核", "已归档"])}
    working = default_view["events"][2]
    assert (working["status"], working["review_state"]) == ("待增量研判", "rerunning")
    # 更新时间取审核记录的（没有审核记录时退回事件的）
    assert [row["updated_at"] for row in default_view["events"]] == [
        "2026-12-10T11:00:00", "2026-12-10T10:00:00", "2026-12-10T12:00:00",
    ]

    everything = await asyncio.to_thread(
        service._list_workbench_events_from_files, states=states_for_stage("all"), limit=2, offset=2,
        keyword=None, site=None, status=None, event_type=None, event_types=None, level=None,
        decision=None, date_from=None, date_to=None,
    )
    assert [row["event_id"] for row in everything["events"]] == ["feedback", "archived"] and everything["total"] == 4
    only_approve = await asyncio.to_thread(
        service._list_workbench_events_from_files, states=states_for_stage("all"), limit=10, offset=0,
        keyword=None, site=None, status=None, event_type=None, event_types=None, level=None,
        decision="approve", date_from=None, date_to=None,
    )
    assert [row["event_id"] for row in only_approve["events"]] == ["review-1"]


async def test_list_workbench_events_falls_back_to_file_store_and_adds_order_types(monkeypatch):
    from app.services import jiangsu_smart_event_db as smart_event_db

    service = _file_service(monkeypatch, STORE, REVIEWS)
    monkeypatch.setattr(smart_event_db, "smart_event_db_enabled", lambda: False)
    payload = await service.list_workbench_events(stage="review")
    assert [row["event_id"] for row in payload["events"]] == ["review-2", "review-1"]
    assert payload["platform_order_types"] == [
        {"value": "PersonIntrusion", "label": "人员入侵报警"},
        {"value": "FogCannon", "label": "雾炮喷淋报警"},
        {"value": "InstrumentFault", "label": "仪器故障报警"},
    ]
    with pytest.raises(ValueError, match="unknown_workbench_stage"):
        await service.list_workbench_events(stage="pending")


def _event(event_id, *, site, status, review_id=None, event_type="数据异常", clue=None, updated,
           occurred="2026-12-10T06:00:00", structured=None):
    data = {
        "event_id": event_id, "event_status": status, "review_id": review_id,
        "clue_tags": [{"tag_name": clue}] if clue else [], "ai_task_priority": "normal",
        "ai_data_impact": "无数据影响", "clue_count": 2,
    }
    if structured is not None:
        data["ai_structured_judgment"] = structured
    return SmartEventDB(
        event_id=event_id,
        data=data,
        event_name=f"{site}{event_type}", initial_event_name=f"{site}{event_type}", event_status=status,
        event_type=event_type, ai_event_type=event_type, ai_suggested_level="P1", site_id=f"code-{site}",
        site_name=site, event_start_time=datetime.fromisoformat(occurred),
        latest_occurrence_time=datetime.fromisoformat(occurred), updated_at=datetime.fromisoformat(updated),
    )


def _card(task_id, event_id, status, created, *, exhausted=False):
    return SmartEventTaskDB(
        task_id=task_id, event_id=event_id, status=status, created_at=datetime.fromisoformat(created),
        data={"task_type": "ai_judgment", "retry_exhausted": exhausted},
    )


def _review(review_id, subject_id, status, *, version=1, decision="approve", updated):
    return TaskReviewDB(
        review_id=review_id, subject_id=subject_id, event_id=subject_id, category="智能事件", status=status,
        decision=decision, summary=f"{subject_id} 研判结论", version=version,
        updated_at=datetime.fromisoformat(updated),
    )


async def _create_tables(engine, *tables):
    # smart_events 的有效时间索引带 NULLS LAST，SQLite 建不了；测试只验证查询结果，不建索引
    async with engine.begin() as connection:
        for table in tables:
            await connection.run_sync(lambda conn, table=table: conn.execute(CreateTable(table)))


@pytest.fixture
async def workbench_db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'workbench.db').as_posix()}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def isolated_session():
        async with sessions() as session:
            yield session

    monkeypatch.setattr("app.db.sync_bridge.bridge_session", isolated_session)
    await _create_tables(engine, SmartEventDB.__table__, SmartEventTaskDB.__table__, TaskReviewDB.__table__)
    async with sessions() as session:
        session.add_all([
            _event("review-a", site="甲站", status="待复核", review_id="r-a", clue="疑似雾炮喷淋",
                   event_type="疑似雾炮喷淋", updated="2026-12-10T09:55:00",
                   structured={"work_order_content": "现象：PM2.5 持续偏低；影响：小时数据有效性受影响；"
                                                     "可能原因：疑似采样管路堵塞。"}),
            _event("review-b", site="乙站", status="待归档", review_id="r-b", event_type="站房环境",
                   updated="2026-12-10T11:05:00"),
            _event("review-dispatch", site="丙站", status="待反馈", review_id="r-f",
                   event_type="疑似仪器故障", updated="2026-12-10T09:05:00"),
            _event("review-missing", site="丁站", status="待复核", review_id="r-missing",
                   event_type="疑似仪器故障", updated="2026-12-09T08:30:00"),
            _event("working", site="甲站", status="已反馈", review_id="r-c",
                   event_type="疑似仪器故障", updated="2026-12-10T12:05:00"),
            _event("failed", site="丙站", status="已反馈", review_id="r-d",
                   event_type="疑似仪器故障", updated="2026-12-10T13:05:00"),
            # 事件表状态列滞后：归档只记在审核记录上
            _event("archived", site="戊站", status="待复核", review_id="r-e", updated="2026-12-10T07:00:00"),
            _event("unjudged", site="己站", status="未研判", updated="2026-12-10T14:00:00"),
        ])
        session.add_all([
            _review("r-a", "review-a", "pending_review", version=2, updated="2026-12-10T10:00:00"),
            _review("r-b", "review-b", "pending_review", decision="needs_evidence", updated="2026-12-10T11:00:00"),
            _review("r-f", "review-dispatch", "pending_review", updated="2026-12-10T09:00:00"),
            _review("r-c", "working", "rejected", version=3, decision="reject", updated="2026-12-10T12:00:00"),
            _review("r-d", "failed", "rejected", version=2, decision="reject", updated="2026-12-10T13:00:00"),
            _review("r-e", "archived", "archived", updated="2026-12-10T07:30:00"),
        ])
        session.add_all([
            # review-a 早先一轮失败且重试耗尽，之后新一轮已完成：按最新一张卡算，不算受阻
            _card("t-a-1", "review-a", "执行失败", "2026-12-10T08:00:00", exhausted=True),
            _card("t-a-2", "review-a", "已完成", "2026-12-10T09:50:00"),
            _card("t-c", "working", "待执行", "2026-12-10T12:00:00"),
            _card("t-d", "failed", "执行失败", "2026-12-10T13:00:00", exhausted=True),
        ])
        await session.commit()
    try:
        yield smart_event_db
    finally:
        await engine.dispose()


def _ids(payload):
    return [row["event_id"] for row in payload["events"]]


@pytest.mark.asyncio
async def test_workbench_query_counts_stages_and_pages_in_stage_order(workbench_db):
    default_view = await workbench_db.query_workbench_events_async(states=states_for_stage(""))
    assert default_view["counts"] == {"review": 4, "blocked": 0, "working": 2, "queued": 0, "done": 1}
    assert default_view["total"] == 6
    # 阶段置顶顺序同工作台骨架：待我处理 → 待研判（含已退回与研判失败） → 已结束
    assert _ids(default_view) == ["review-b", "review-a", "review-dispatch", "review-missing", "failed", "working"]

    first = await workbench_db.query_workbench_events_async(states=states_for_stage(""), limit=2)
    second = await workbench_db.query_workbench_events_async(states=states_for_stage(""), limit=2, offset=2)
    assert _ids(first) == ["review-b", "review-a"] and first["total"] == 6
    assert _ids(second) == ["review-dispatch", "review-missing"] and second["total"] == 6

    everything = await workbench_db.query_workbench_events_async(states=states_for_stage("all"))
    assert everything["total"] == 7 and _ids(everything)[-1] == "archived"
    assert _ids(await workbench_db.query_workbench_events_async(states=states_for_stage("done"))) == ["archived"]
    # 用户口径没有"受阻"：已退回与研判失败都在"待研判"里
    assert _ids(await workbench_db.query_workbench_events_async(states=states_for_stage("working"))) == ["failed", "working"]
    assert _ids(await workbench_db.query_workbench_events_async(states=states_for_stage("blocked"))) == []
    page = await workbench_db.query_workbench_events_async(states=states_for_stage("attention"))
    assert _ids(page) == ["failed"]
    assert page["attention_count"] == page["total"] == 1
    assert page["events"][0]["attention"]["reason"] == "retry_exhausted"


@pytest.mark.asyncio
async def test_workbench_rows_carry_review_state_and_actions(workbench_db):
    payload = await workbench_db.query_workbench_events_async(states=states_for_stage("all"), limit=50)
    rows = {row["event_id"]: row for row in payload["events"]}
    assert "unjudged" not in rows

    review_a = rows["review-a"]
    assert (review_a["status"], review_a["event_status"], review_a["review_state"], review_a["stage"]) == (
        "待复核", "待复核", "awaiting_review", "review",
    )
    assert (review_a["review_id"], review_a["review_version"], review_a["decision"]) == ("r-a", 2, "approve")
    assert review_a["ai_summary"] == "review-a 研判结论"
    assert review_a["actions"] == {"dispatch": True, "archive": True}
    assert review_a["updated_at"] == "2026-12-10T10:00:00"
    assert review_a["dispatch_draft"]["order_type"] == "FogCannon"
    assert review_a["dispatch_draft"]["description"] == (
        "现象：PM2.5 持续偏低；影响：小时数据有效性受影响；可能原因：疑似采样管路堵塞。"
    )
    assert review_a["dispatch_draft"]["title"] == "甲站智能事件处置工单"
    assert (review_a["site_name"], review_a["site_id"], review_a["event_type"], review_a["ai_suggested_level"]) == (
        "甲站", "code-甲站", "疑似雾炮喷淋", "P1",
    )

    assert rows["review-b"]["status"] == "待归档" and rows["review-b"]["decision"] == "needs_evidence"
    assert rows["review-dispatch"]["actions"] == {"dispatch": False, "archive": True}
    working = rows["working"]
    assert (working["status"], working["review_state"], working["stage"]) == ("待增量研判", "rerunning", "working")
    assert working["actions"] == {"dispatch": True, "archive": False}
    failed = rows["failed"]
    assert (failed["status"], failed["event_status"], failed["stage"]) == ("增量研判失败", "待复核", "working")
    assert failed["actions"] == {"dispatch": True, "archive": False}
    archived = rows["archived"]
    assert (archived["status"], archived["archived"], archived["stage"]) == ("已归档", True, "done")
    assert archived["actions"] == {"dispatch": False, "archive": False}
    # 审核记录缺失的历史事件：照常列出，但按"没有审核记录"处理，不提供归档
    missing = rows["review-missing"]
    assert missing["review_id"] == "r-missing" and missing["review_status"] is None
    assert missing["actions"] == {"dispatch": True, "archive": False}
    assert missing["updated_at"] == "2026-12-09T08:30:00"


@pytest.mark.asyncio
async def test_workbench_filters_apply_to_rows_and_counts(workbench_db):
    by_site = await workbench_db.query_workbench_events_async(site="甲站")
    assert _ids(by_site) == ["review-a", "working"]
    assert by_site["counts"] == {"review": 1, "blocked": 0, "working": 1, "queued": 0, "done": 0}
    assert by_site["total"] == 2

    assert _ids(await workbench_db.query_workbench_events_async(keyword="站房环境")) == ["review-b"]
    assert _ids(await workbench_db.query_workbench_events_async(keyword="code-丙站", states=states_for_stage("all"))) == [
        "review-dispatch", "failed",
    ]
    assert _ids(await workbench_db.query_workbench_events_async(status="待反馈")) == ["review-dispatch"]
    assert _ids(await workbench_db.query_workbench_events_async(decision="reject")) == ["failed", "working"]
    assert _ids(await workbench_db.query_workbench_events_async(event_types=["站房环境"])) == ["review-b"]
    assert _ids(await workbench_db.query_workbench_events_async(level="P2")) == []

    day = await workbench_db.query_workbench_events_async(date_from="2026-12-10", date_to="2026-12-10")
    assert "review-missing" not in _ids(day) and day["counts"]["review"] == 3
    assert _ids(await workbench_db.query_workbench_events_async(date_from="2026-12-11", states=states_for_stage("all"))) == []
    # 筛选项取自已出研判的全部事件，不随其他条件收缩
    assert by_site["filters"] == {
        "sites": sorted(["甲站", "乙站", "丙站", "丁站", "戊站"]),
        "types": sorted(["数据异常", "站房环境", "疑似仪器故障", "疑似雾炮喷淋"]),
        "statuses": sorted(["待复核", "待归档", "待反馈", "已归档"]),
    }
    with pytest.raises(ValueError, match="invalid_workbench_date"):
        await workbench_db.query_workbench_events_async(date_from="not-a-date")

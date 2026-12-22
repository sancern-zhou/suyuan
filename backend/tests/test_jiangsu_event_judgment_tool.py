"""江苏智能事件研判取数工具的契约：结论、历史、审核记录、过程摘要与降级。"""

import json

import pytest

from app.tools.jiangsu import event_judgment as module
from app.tools.jiangsu.event_judgment import JiangsuEventJudgmentTool


class _FakeEventService:
    def __init__(self, event):
        self._event = event
        self.calls = []

    async def get_event(self, event_id):
        self.calls.append(event_id)
        return self._event


def _event(**overrides):
    event = {
        "event_id": "EVT-1",
        "event_name": "泰兴站疑似站房环境影响",
        "site_name": "泰兴站",
        "event_status": "待复核",
        "event_start_time": "2026-12-04 08:00:00",
        "latest_occurrence_time": "2026-12-04 09:00:00",
        "ai_event_type": "疑似仪器故障",
        "ai_suggested_level": "P3",
        "ai_data_impact": "无数据影响",
        "ai_diagnosis_note": "站房温度异常",
        "ai_judgment": {"task_id": "task-1", "final_response": "判定为仪器故障。", "completed_at": "2026-12-04 10:00:00"},
        "judgment_history": [
            {"round": 1, "task_id": "task-0", "final_response": "首轮结论。", "completed_at": "2026-12-03 10:00:00"},
        ],
        "review_id": "review_EVT-1",
    }
    event.update(overrides)
    return event


def _review(**overrides):
    review = {
        "review_id": "review_EVT-1",
        "title": "泰兴站疑似站房环境影响",
        "summary": "AI 研判建议归档",
        "decision": "approve",
        "comment": "证据一致",
        "review_basis": ["SOP-01"],
        "status": "pending_review",
        "category": "智能事件",
        "execution_id": "run_EVT-1",
        "updated_at": "2026-12-04T10:00:00+08:00",
        "sections": [
            {"title": "事件类型与等级", "fields": [
                {"label": "建议等级", "value": "P3"},
                {"label": "空值", "value": ""},
            ]},
        ],
        "checks": [{"name": "同类数据传输", "result": "通过", "detail": ""}],
        "evidence": [{"label": "小时曲线", "path": "backend/data/x.png"}, "backend/data/y.png"],
        "data_impact": [{"pollutant": "SO2", "decision": "keep"}],
        "human_decision": {"action": "reject", "comment": "需补充核查", "actor": {"username": "张三"}, "occurred_at": "2026-12-04T12:00:00+08:00"},
    }
    review.update(overrides)
    return review


@pytest.fixture
def patch_services(monkeypatch):
    """替换事件服务、审核读取与会话查询，不让单测碰数据库。"""

    def install(*, event, review=None, session=None, session_error=None):
        service = _FakeEventService(event)
        monkeypatch.setattr(
            "app.services.jiangsu_smart_event.JiangsuSmartEventService",
            lambda: service,
        )
        from app.services import task_review

        monkeypatch.setattr(task_review, "load_review", lambda review_id: review if review_id == "review_EVT-1" else None)

        async def resolve_session_id(record):
            return "sess-EVT-1" if session is not None or session_error else None

        monkeypatch.setattr(task_review, "resolve_review_conversation_session_id", resolve_session_id)

        from app.db import session_repository

        class Repository:
            async def get_session_with_messages(self, session_id, include_artifacts=True):
                if session_error:
                    raise session_error
                return session if session_id == "sess-EVT-1" else None

        monkeypatch.setattr(session_repository, "SessionRepository", Repository)
        return service

    return install


@pytest.mark.asyncio
async def test_reads_conclusion_history_and_review(patch_services):
    patch_services(event=_event(), review=_review(), session={"conversation_history": []})
    result = await JiangsuEventJudgmentTool().execute(event_id="EVT-1")

    assert result["success"] is True
    data = result["data"]
    assert data["judgment"]["conclusion"] == "判定为仪器故障。"
    assert data["judgment"]["review_id"] == "review_EVT-1"
    assert data["judgment_history"] == [
        {"round": 1, "conclusion": "首轮结论。", "completed_at": "2026-12-03 10:00:00", "archived_at": None, "reason": None}
    ]
    review = data["review"]
    assert review["decision"] == "approve"
    # 空字段不返回，证据里的字符串与对象统一成契约形状
    assert review["sections"] == [{"title": "事件类型与等级", "fields": [{"label": "建议等级", "value": "P3"}]}]
    assert review["checks"] == [{"name": "同类数据传输", "result": "通过", "detail": None}]
    assert review["evidence"] == [{"label": "小时曲线", "path": "backend/data/x.png"}, {"path": "backend/data/y.png"}]
    assert review["human_decision"] == {
        "action": "reject", "comment": "需补充核查", "actor": "张三", "occurred_at": "2026-12-04T12:00:00+08:00"
    }
    assert "已读取事件 EVT-1 的研判结论" in result["summary"]


@pytest.mark.asyncio
async def test_empty_event_id_fails_without_query(patch_services):
    service = patch_services(event=_event(), review=_review())
    result = await JiangsuEventJudgmentTool().execute(event_id="  ")

    assert result["success"] is False
    assert "需要 event_id" in result["summary"]
    assert service.calls == []


@pytest.mark.asyncio
async def test_missing_event_fails(patch_services):
    patch_services(event=None)
    result = await JiangsuEventJudgmentTool().execute(event_id="EVT-404")

    assert result["success"] is False
    assert "未找到事件 EVT-404" in result["summary"]


@pytest.mark.asyncio
async def test_event_without_review_returns_judgment_only(patch_services):
    event = _event(review_id=None, judgment_history=[])
    patch_services(event=event, review=None)
    result = await JiangsuEventJudgmentTool().execute(event_id="EVT-1")

    assert result["success"] is True
    assert result["data"]["review"] is None
    assert result["data"]["judgment_history"] == []
    assert result["data"]["process"] == []
    assert "暂无审核记录" in result["summary"]


@pytest.mark.asyncio
async def test_process_summary_keeps_task_head_final_answers_and_tool_calls(patch_services):
    history = [
        {"type": "user", "content": "请研判泰兴站本次事件"},
        {"type": "thought", "content": "内部思考不展开"},
        {"type": "tool_use", "data": {"tool_name": "jiangsu_fetch_station_data", "arguments": {"station": "泰兴站"}}},
        {"type": "tool_result", "content": "{}"},
        {"type": "final", "content": "判定为仪器故障。"},
        {"type": "user", "content": "补充反馈：已恢复"},
        {"type": "final", "content": "维持原结论。"},
    ]
    patch_services(event=_event(), review=_review(), session={"conversation_history": history})
    result = await JiangsuEventJudgmentTool().execute(event_id="EVT-1")

    steps = result["data"]["process"]
    assert steps[0] == "任务指令：请研判泰兴站本次事件"
    assert any(step.startswith("调用工具：jiangsu_fetch_station_data") for step in steps)
    assert "回答：判定为仪器故障。" in steps
    assert "回答：维持原结论。" in steps
    assert not any("内部思考" in step for step in steps)
    # 只有首条任务指令进过程摘要，后续用户补充反馈不重复列出
    assert sum(step.startswith("任务指令：") for step in steps) == 1
    assert result["data"]["process_note"] is None


@pytest.mark.asyncio
async def test_process_can_be_skipped(patch_services):
    patch_services(event=_event(), review=_review(), session={"conversation_history": [{"type": "final", "content": "x"}]})
    result = await JiangsuEventJudgmentTool().execute(event_id="EVT-1", include_process=False)

    assert result["data"]["process"] == []
    assert result["data"]["process_note"] is None


@pytest.mark.asyncio
async def test_process_degrades_when_session_unavailable(patch_services):
    patch_services(event=_event(), review=_review(), session_error=RuntimeError("db down"))
    result = await JiangsuEventJudgmentTool().execute(event_id="EVT-1")

    # 过程取不到时结论与审核记录照常返回
    assert result["success"] is True
    assert result["data"]["judgment"]["conclusion"] == "判定为仪器故障。"
    assert result["data"]["review"]["decision"] == "approve"
    assert result["data"]["process"] == []
    assert "读取执行会话失败" in result["data"]["process_note"]
    assert "过程不可用" in result["summary"]


@pytest.mark.asyncio
async def test_process_notes_missing_session(patch_services):
    patch_services(event=_event(), review=_review(), session=None)
    result = await JiangsuEventJudgmentTool().execute(event_id="EVT-1")

    assert result["data"]["process"] == []
    assert "没有可追溯的执行会话" in result["data"]["process_note"]


def test_process_summary_caps_length():
    long_text = "很长的结论" * 900
    steps = module.summarize_process([
        {"type": "user", "content": long_text},
        *({"type": "tool_use", "data": {"tool_name": "x", "arguments": long_text}} for _ in range(200)),
    ])

    assert len(steps) == module.MAX_PROCESS_STEPS + 1
    assert steps[-1].startswith("（过程较长")
    assert len(steps[0]) <= len("任务指令：") + module.MAX_TASK_HEAD_CHARS + 1
    assert len(steps[1]) <= len("调用工具：x ") + module.MAX_STEP_ARGS_CHARS + 1


def test_evidence_catalog_distinguishes_no_abnormal_and_unclassified():
    event = _event_with_evidence()
    event["evidence_package"]["sources"].update({
        "instrument_status": {
            "status": "success", "evidence_state": "success_no_abnormal", "record_count": 0,
            "summary": "成功查询，未发现异常标记。",
            "data": {"parameter_count": 2, "abnormal_count": 0, "normal_parameter_count": 2},
        },
        "environment": {
            "status": "success", "evidence_state": "success_unclassified", "record_count": 0,
            "summary": "成功查询，但来源没有异常标记。",
            "data": {"normal_record_count": None, "abnormal_mark_available": False},
        },
        "instrument_skipped": {"status": "skipped", "record_count": 0, "summary": "未采集。", "data": []},
    })
    catalog = module._evidence_catalog(event, 200)
    by_name = {item["name"]: item for item in catalog["sources"]}
    assert by_name["instrument_status"]["status"] == "success_no_abnormal"
    assert by_name["instrument_status"]["coverage"]["parameter_count"] == 2
    assert by_name["environment"]["status"] == "success_unclassified"
    assert by_name["instrument_skipped"]["status"] == "skipped"


def test_judgment_is_read_only_tool():
    tool = JiangsuEventJudgmentTool()

    assert tool.category.value == "query"
    assert tool.is_read_only() is True
    assert tool.get_function_schema()["name"] == "jiangsu_fetch_event_judgment"

# ---- P0-04：证据目录、缺口说明与审核版本 ----

def _evidence_review(**overrides):
    v1 = _review(version=1, decision="reject", comment="证据不足",
                 human_decision={"action": "feedback_fail", "comment": "请核对门禁与视频",
                                 "actor": {"username": "审核员"}, "occurred_at": "2026-12-04T12:00:00+08:00"})
    v2 = _review(version=2, decision="approve", comment="已核对门禁与气象，维持归档建议。",
                 history=[v1])
    v2.update(overrides)
    return v2


def _event_with_evidence():
    package = {
        "persisted_path": "backend_data_registry/jiangsu_smart_events/packages/EVT-1/index.json",
        "sources": {
            "monitoring": {"status": "success", "record_count": 24,
                           "data": {"start_time": "2026-12-04 00:00:00", "end_time": "2026-12-04 23:00:00",
                                    "station_codes": ["3077A"], "unit": "μg/m³", "data_type": 0}},
            "comparison": {"status": "success", "record_count": 20, "truncated": True,
                           "data": {"station_codes": ["3078A", "3079A"], "scope": "same_district",
                                    "valid_station_count": 2, "failures": ["3079A 10 时缺测"]}},
            "weather": {"status": "success", "record_count": 24, "data": {"city_name": "泰州市"}},
            "door": {"status": "empty", "record_count": 0, "data": {}},
            "qc_history": {"status": "failed", "record_count": 0, "data": {}},
        },
    }
    return _event(evidence_package=package)


@pytest.mark.asyncio
async def test_evidence_catalog_reports_status_and_never_infer_gaps(patch_services):
    patch_services(event=_event_with_evidence(), review=_evidence_review())
    result = await JiangsuEventJudgmentTool().execute(event_id="EVT-1")

    evidence = result["data"]["evidence"]
    by_name = {item["name"]: item for item in evidence["sources"]}
    assert by_name["monitoring"]["status"] == "success"
    assert by_name["monitoring"]["coverage"]["station_codes"] == ["3077A"]
    assert by_name["monitoring"]["coverage"]["data_type"] == 0
    assert by_name["comparison"]["status"] == "truncated"
    assert by_name["comparison"]["coverage"]["failures"] == ["3079A 10 时缺测"]
    assert by_name["door"]["status"] == "empty"
    assert by_name["qc_history"]["status"] == "failed"
    gaps = {(item["source"], item["status"]): item["note"] for item in evidence["gaps"]}
    assert "无记录不等于无人到场" in gaps[("door", "empty")]
    assert "读取失败" in gaps[("qc_history", "failed")]
    assert "覆盖不完整" in gaps[("comparison", "truncated")]
    # 未接入来源显式报告：video 不在包里，也不得推断画面。
    assert ("video", "not_connected") in gaps
    assert "不得推断画面" in gaps[("video", "not_connected")]


@pytest.mark.asyncio
async def test_event_without_package_reports_no_inference(patch_services):
    patch_services(event=_event(), review=_review())
    result = await JiangsuEventJudgmentTool().execute(event_id="EVT-1")

    evidence = result["data"]["evidence"]
    assert evidence["available"] is False
    assert any("没有可定位的证据包" in note for note in result["data"]["notes"])
    assert {item["source"] for item in evidence["gaps"]} >= {"video", "door"}


@pytest.mark.asyncio
async def test_evidence_source_detail_is_bounded(patch_services):
    package = {
        "persisted_path": "backend_data_registry/x/index.json",
        "sources": {
            "monitoring": {"status": "success", "record_count": 5,
                           "data": {"points": list(range(5)), "unit": "μg/m³"}},
        },
    }
    patch_services(event=_event(evidence_package=package), review=_review())
    result = await JiangsuEventJudgmentTool().execute(
        event_id="EVT-1", evidence_source="monitoring", limit=3
    )

    detail = result["data"]["evidence_detail"]
    assert detail["data"]["points"] == [0, 1, 2]
    assert detail["data"]["points_omitted"] == 2
    assert detail["data"]["unit"] == "μg/m³"


@pytest.mark.asyncio
async def test_unknown_evidence_source_reports_gap(patch_services):
    patch_services(event=_event_with_evidence(), review=_review())
    result = await JiangsuEventJudgmentTool().execute(event_id="EVT-1", evidence_source="video")

    assert result["data"]["evidence_detail"] is None
    assert any("未接入或本次无结果" in note for note in result["data"]["notes"])


@pytest.mark.asyncio
async def test_review_versions_and_diff_are_selectable(patch_services):
    patch_services(event=_event_with_evidence(), review=_evidence_review())
    tool = JiangsuEventJudgmentTool()

    current = await tool.execute(event_id="EVT-1")
    versions = current["data"]["review_versions"]
    assert [item["version"] for item in versions] == [1, 2]
    assert versions[-1]["is_current"] is True
    assert versions[0]["human_decision"]["comment"] == "请核对门禁与视频"

    old = await tool.execute(event_id="EVT-1", review_version=1)
    assert old["data"]["selected_version"]["version"] == 1
    # 最老版本没有更早历史：如实说明不可比，不拿当前版本顶替。
    assert old["data"]["review_diff"]["comparable"] is False
    assert any("没有更早的历史版本" in note for note in old["data"]["notes"])

    # 当前版本与上一版的差异解释"这版改变了什么"；上一版的人工反馈解释"为什么退回"。
    current_diff = current["data"]["review_diff"]
    assert current_diff["comparable"] is True
    changed = {item["field"]: item for item in current_diff["changes"]}
    assert changed["decision"]["from"] == "reject"
    assert changed["decision"]["to"] == "approve"
    assert changed["human_decision"]["from"] == "feedback_fail"


@pytest.mark.asyncio
async def test_missing_review_version_is_not_replaced(patch_services):
    patch_services(event=_event(), review=_evidence_review())
    result = await JiangsuEventJudgmentTool().execute(event_id="EVT-1", review_version=9)

    assert result["data"]["selected_version"] is None
    assert any("没有版本 9" in note for note in result["data"]["notes"])
    assert "未用当前版本替代" in " ".join(result["data"]["notes"])


# ---- R2：事件侧按版本解析证据/过程与页面版本核对（复核返工） ----

@pytest.fixture
def isolated_registry(tmp_path, monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "data_registry_dir", str(tmp_path))
    return tmp_path


def _event_context(event_id="EVT-1", view_version=None):
    from types import SimpleNamespace

    work_item = {"workbench_id": "jiangsu-smart-event-review", "kind": "smart_event",
                 "subject_id": event_id}
    if view_version:
        work_item["view"] = {"instance": "a" * 32, "revision": 2, "version": view_version,
                             "following": True, "nodes": []}
    return SimpleNamespace(session_id="wb-session", iteration=1,
                           runtime_metadata={"work_item": work_item,
                                             "authenticated_user_id": "alice"})


def _seed_event_versions(isolated_registry, *, v1_traceable=True):
    """v1/v2 同一 review_id；v1 带指向自己证据文件的引用与独立执行会话。"""
    from app.utils.path_config import format_agent_path

    v1_source = isolated_registry / "event_evidence" / "v1" / "monitoring.json"
    v1_source.parent.mkdir(parents=True)
    v1_source.write_text(json.dumps(
        {"source": "monitoring", "data": {"points": [{"time": "2026-12-04 08:00", "value": 33}]}},
        ensure_ascii=False), encoding="utf-8")

    v1 = _review(version=1, decision="reject", comment="首版退回：证据不足。",
                 human_decision={"action": "feedback_fail", "comment": "请补门禁",
                                 "actor": {"username": "审核员"}, "occurred_at": "2026-12-04T12:00:00+08:00"})
    v1["execution_id"] = "exec-1"
    v1["evidence"] = (
        [{"label": "小时监测", "path": format_agent_path(v1_source)}]
        if v1_traceable else
        [{"label": "小时监测", "path": "backend_data_registry/missing/v1/monitoring.json"}]
    )
    v2 = _review(version=2, decision="approve", comment="补证后改判。",
                 history=[v1])
    v2["execution_id"] = "exec-2"
    return v1, v2, v1_source


@pytest.mark.asyncio
async def test_event_wrong_object_is_rejected(patch_services, isolated_registry):
    patch_services(event=_event(), review=_review())
    result = await JiangsuEventJudgmentTool().execute(
        event_id="EVT-1", context=_event_context(event_id="EVT-9"),
    )

    assert result["success"] is False
    assert "EVT-9" in result["summary"] and "EVT-1" in result["summary"]


@pytest.mark.asyncio
async def test_event_historical_version_uses_own_evidence_and_process(
    patch_services, isolated_registry, monkeypatch,
):
    from app.db import session_repository
    from app.services import task_review

    patch_services(event=_event(), review=_review(), session={"conversation_history": []})
    v1, v2, v1_source = _seed_event_versions(isolated_registry)
    seen_records = []

    async def resolve_session_id(record):
        seen_records.append(record.get("execution_id"))
        return f"sess-{record.get('execution_id')}"

    monkeypatch.setattr(task_review, "resolve_review_conversation_session_id", resolve_session_id)

    class Repository:
        async def get_session_with_messages(self, session_id, include_artifacts=True):
            return {"conversation_history": [
                {"type": "user", "content": f"任务 {session_id}"}]}

    monkeypatch.setattr(session_repository, "SessionRepository", Repository)
    monkeypatch.setattr(task_review, "load_review", lambda review_id: v2)

    result = await JiangsuEventJudgmentTool().execute(
        event_id="EVT-1",
        context=_event_context(view_version=f"{v2['review_id']}:2:awaiting_review"),
        review_version=1, evidence_source="monitoring", include_process=True,
    )
    assert result["success"] is True, result.get("summary")

    data = result["data"]
    assert data["selected_version"]["version"] == 1
    detail = data["evidence_detail"]
    assert detail is not None and detail["data"]["points"][0]["value"] == 33
    assert detail["from_version"] == 1
    assert data["evidence_traceable"] is True
    # 过程按所选版本的执行会话追溯，不用当前版本顶替。
    assert seen_records == ["exec-1"]
    assert "任务 sess-exec-1" in data["process"][0]
    assert data["refresh_required"] is False


@pytest.mark.asyncio
async def test_event_stale_page_and_untraceable_history(
    patch_services, isolated_registry, monkeypatch,
):
    from app.services import task_review

    patch_services(event=_event(), review=_review())
    v1, v2, _source = _seed_event_versions(isolated_registry, v1_traceable=False)
    monkeypatch.setattr(task_review, "load_review", lambda review_id: v2)

    result = await JiangsuEventJudgmentTool().execute(
        event_id="EVT-1",
        context=_event_context(view_version=f"{v2['review_id']}:1:awaiting_review"),
        review_version=1, evidence_source="monitoring",
    )
    assert result["success"] is True, result.get("summary")

    data = result["data"]
    assert data["refresh_required"] is True
    assert data["page_version"] == 1
    assert data["current_version"] == 2
    assert any("刷新" in note for note in data["notes"])
    assert data["evidence_detail"] is None
    assert data["evidence_traceable"] is False
    assert any("不可定位" in note for note in data["notes"])
    # 当前证据包不顶替历史版本。
    assert "998877" not in json.dumps(data.get("evidence_detail"), ensure_ascii=False)


# ---- 其余证据：原包缺气象/门禁时的缺口路径（P0-04） ----

@pytest.mark.asyncio
async def test_missing_weather_and_door_reported_not_fabricated(patch_services):
    package = {
        "persisted_path": "backend_data_registry/x/index.json",
        "sources": {
            "monitoring": {"status": "success", "record_count": 6,
                           "data": {"points": [{"time": "2026-12-04 08:00", "value": 60}]}},
        },
    }
    patch_services(event=_event(evidence_package=package), review=_review())
    result = await JiangsuEventJudgmentTool().execute(event_id="EVT-1")

    evidence = result["data"]["evidence"]
    names = {item["name"] for item in evidence["sources"]}
    assert "weather" not in names and "door" not in names and "video" not in names
    gaps = {item["source"]: item for item in evidence["gaps"]}
    assert gaps["weather"]["status"] == "not_connected"
    assert "不得虚构天气过程" in gaps["weather"]["note"]
    assert "无记录不等于无人到场" in gaps["door"]["note"]
    assert "不得推断画面" in gaps["video"]["note"]


# ---- 第二轮复核 A：指定版本缺失不得回落到当前明细 ----

@pytest.mark.asyncio
async def test_missing_requested_version_never_falls_back_to_current_detail(patch_services):
    package = {
        "persisted_path": "backend_data_registry/x/index.json",
        "sources": {
            "monitoring": {"status": "success", "record_count": 1,
                           "data": {"station_codes": ["3077A"],
                                    "points": [{"time": "2026-12-04 08:00", "value": 998877}]}},
        },
    }
    patch_services(event=_event_with_evidence(), review=_evidence_review())
    result = await JiangsuEventJudgmentTool().execute(
        event_id="EVT-1", review_version=99, evidence_source="monitoring",
        include_process=False,
    )

    data = result["data"]
    assert data["selected_version"] is None
    assert data["evidence_detail"] is None
    assert data["evidence_traceable"] is False
    assert any("没有版本 99" in note for note in data["notes"])
    # 当前包（含 3077A / 哨兵值）不得出现在明细里。
    assert "3077A" not in json.dumps(data.get("evidence_detail"), ensure_ascii=False)
    assert "998877" not in json.dumps(data.get("evidence_detail"), ensure_ascii=False)


@pytest.mark.asyncio
async def test_missing_version_without_review_record_reports_gap(patch_services):
    patch_services(event=_event(review_id=None), review=None)
    result = await JiangsuEventJudgmentTool().execute(
        event_id="EVT-1", review_version=2, evidence_source="monitoring",
    )
    data = result["data"]
    assert data["evidence_detail"] is None
    assert data["evidence_traceable"] is False
    assert any("v2 不存在" in note or "无法按版本解析" in note for note in data["notes"])


@pytest.mark.asyncio
async def test_current_version_detail_still_works(patch_services):
    package = {
        "persisted_path": "backend_data_registry/x/index.json",
        "sources": {
            "monitoring": {"status": "success", "record_count": 1,
                           "data": {"station_codes": ["3077A"],
                                    "points": [{"time": "2026-12-04 08:00", "value": 42}]}},
        },
    }
    patch_services(event=_event(evidence_package=package), review=_evidence_review())
    result = await JiangsuEventJudgmentTool().execute(
        event_id="EVT-1", evidence_source="monitoring", include_process=False,
    )
    data = result["data"]
    assert data["evidence_detail"]["data"]["points"][0]["value"] == 42
    assert data["evidence_traceable"] is True


@pytest.mark.asyncio
async def test_historical_query_marks_material_ownership(patch_services, isolated_registry, monkeypatch):
    from app.services import task_review

    v1, v2, _source = _seed_event_versions(isolated_registry)
    patch_services(event=_event_with_evidence(), review=v2)
    monkeypatch.setattr(task_review, "load_review", lambda review_id: v2)

    result = await JiangsuEventJudgmentTool().execute(
        event_id="EVT-1", review_version=1, include_process=False,
    )
    data = result["data"]
    scope = data["evidence"]["version_scope"]
    assert scope["selected_version"] == 1
    assert scope["is_current"] is False
    assert scope["catalog"] == "current_package"
    assert any("当前证据包" in note for note in data["notes"])


@pytest.mark.asyncio
@pytest.mark.parametrize("name,total", [("door", 2), ("video", 69)])
async def test_presence_source_survives_history_projection(patch_services, name, total):
    from app.agent.memory.session_memory import _prepare_tool_result_for_history

    rows = [{"id": i, "eventTime": "2026-12-22T11:15:36", "captured_at": "2026-12-22T09:02:08",
             "camera_name": "x" * 500} for i in range(total)]
    package = {"sources": {name: {"status": "success", "record_count": total,
                                 "data": {"list": rows} if name == "door" else rows}}}
    patch_services(event=_event(evidence_package=package), review=_review())
    tool = JiangsuEventJudgmentTool()
    response = await tool.execute(event_id="EVT-1", evidence_source=name, limit=50)
    result = _prepare_tool_result_for_history(response)
    assert f"共{total}条" in result["summary"]
    assert "review" not in result["data"]
    meta = result["data"]["query_meta"]
    assert meta["total_count"] == total and meta["returned_count"] == min(8, total)
    if name == "video":
        more = await tool.execute(event_id="EVT-1", evidence_source=name, offset=meta["next_offset"])
        assert more["data"]["evidence_detail"]["data"][0]["id"] == 8

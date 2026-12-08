"""江苏智能事件研判取数工具的契约：结论、历史、审核记录、过程摘要与降级。"""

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


def test_judgment_is_read_only_tool():
    tool = JiangsuEventJudgmentTool()

    assert tool.category.value == "query"
    assert tool.is_read_only() is True
    assert tool.get_function_schema()["name"] == "jiangsu_fetch_event_judgment"
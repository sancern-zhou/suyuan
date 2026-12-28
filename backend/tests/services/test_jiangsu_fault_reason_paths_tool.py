"""诊断图谱主动查询工具（阶段 C3）：服务端绑定事件/轮次/版本，只展开本轮获准路径。"""
import json
from types import SimpleNamespace

import pytest

from app.scheduled_tasks.models.execution import ExecutionStatus
from app.services.jiangsu_smart_event import SMART_EVENT_EVENT_TYPE, SMART_EVENT_TASK_ID, JiangsuSmartEventService
from app.tools.jiangsu.fault_reason_paths import JiangsuQueryFaultReasonPathsTool

EVENT_ID = "alarm:9"
TOKEN = "token:9"
CARD = {"task_id": "card:9", "event_id": EVENT_ID, "dispatch_token": TOKEN,
        "dispatched_at": "2026-12-28T08:00:00+08:00", "input_clue_ids": ["tag:1"]}
PAYLOAD = {"smart_event": {"event_id": EVENT_ID, "event_start_time": "2026-12-28T08:00:00"},
           "evidence_package_path": "backend/backend_data_registry/jiangsu_smart_events/events/x/index.json",
           "evidence_event_id": EVENT_ID}


def record(*, with_paths=True):
    base = {
        "schema_version": "jiangsu_fault_reason_shadow/v1", "mode": "shadow",
        "event_id": EVENT_ID, "dispatch_token": TOKEN, "judgment_attempt": 1,
        "asset": {"ref": "synthetic_pm_high.json", "version": "t-1", "content_digest": "abc", "released": False},
        "retrieval": {"status": "empty" if not with_paths else "success", "gaps": [], "omitted": []},
        "summary": "", "budget": {"class": "single"}, "timing": {"total_ms": 1}, "error": None,
    }
    if not with_paths:
        base["retrieval"]["gaps"] = ["phenomenon 未登记"]
        return base
    base["block"] = {"text": "诊断指引｜待核假设，不能作证\n- 候选A：查比对邻站", "chars": 30,
                     "budget_class": "single", "limit": 350, "fits": True,
                     "degraded": [], "included_causes": ["cause.a"], "omitted_causes": [], "gaps": []}
    base["detail"] = {"paths": [{
        "cause_id": "cause.a", "cause_name": "候选A", "phenomenon_id": "p", "subject": {"factor": "PM10"},
        "applicability": "（限PM10）", "checks": ["查比对邻站"], "supports": [], "weakens": ["本地与平台读数一致则削弱"],
        "may_explain_edge_id": "e1", "tail_edge_ids": ["e1", "t1", "w1"]}], "gaps": [], "omitted": ["cause.b"]}
    return base


def attrs_for(sha: str) -> dict:
    return {"smart_event_id": EVENT_ID, "smart_event_task_id": CARD["task_id"],
            "smart_event_dispatch_token": TOKEN, "dispatch_snapshot_sha256": sha,
            "evidence_package_path": PAYLOAD["evidence_package_path"]}


@pytest.fixture
def round_env(tmp_path, monkeypatch):
    """按需冻结一轮真实派发快照；执行上下文按当前 running 执行绑定。"""
    monkeypatch.setattr("app.services.jiangsu_smart_event.get_data_registry", lambda: tmp_path)
    service = JiangsuSmartEventService()

    def make_round(guidance, *, sha_override=None):
        from app.services.jiangsu_smart_event_store import freeze_dispatch

        sha = freeze_dispatch(service.packages.root, CARD, dict(PAYLOAD), guidance=guidance)
        execution = SimpleNamespace(status=ExecutionStatus.RUNNING, task_id=SMART_EVENT_TASK_ID,
                                    session_id="session:9", event_id=EVENT_ID, event_type=SMART_EVENT_EVENT_TYPE,
                                    trigger_type="event", event_attributes=attrs_for(sha_override or sha))
        monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service",
                            lambda: SimpleNamespace(get_execution=lambda _: execution))
        context = SimpleNamespace(session_id="session:9", scheduled_task_context={
            "task_id": SMART_EVENT_TASK_ID, "execution_id": "exec:9"})
        return context

    return service, make_round


@pytest.mark.asyncio
async def test_expands_only_the_frozen_round_paths_and_logs_the_read(round_env):
    service, make_round = round_env
    service.save_config({"fault_reason_graph_query_tool_enabled": True})
    context = make_round(record())
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context)
    assert result["success"] is True and result["status"] == "success"
    data = result["data"]
    assert [item["cause_id"] for item in data["paths"]] == ["cause.a"]
    assert data["asset"]["version"] == "t-1" and data["asset"]["released"] is False
    assert data["block_text"].startswith("诊断指引｜待核假设，不能作证")
    assert data["edge_ids"] == ["e1", "t1", "w1"] and data["judgment_attempt"] == 1
    assert "本轮 1 条获准路径" in result["summary"] and "另有1条路径本轮未获准展示" in result["summary"]
    log_file = service.data_root / "jiangsu_smart_events" / "diagnostic_guidance" / "reads.jsonl"
    entry = json.loads(log_file.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["execution_id"] == "exec:9" and entry["event_id"] == EVENT_ID
    assert entry["edge_ids"] == ["e1", "t1", "w1"] and entry["asset_version"] == "t-1"


@pytest.mark.asyncio
async def test_query_switch_defaults_off(round_env):
    service, make_round = round_env
    context = make_round(record())
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context)
    assert result["success"] is False and "未开启" in result["summary"]
    assert not (service.data_root / "jiangsu_smart_events" / "diagnostic_guidance" / "reads.jsonl").exists()


@pytest.mark.asyncio
async def test_rejects_any_model_supplied_arguments(round_env):
    service, make_round = round_env
    service.save_config({"fault_reason_graph_query_tool_enabled": True})
    context = make_round(record())
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context, event_id="alarm:8")
    assert result["success"] is False and "不接受任何参数" in result["summary"]
    schema = JiangsuQueryFaultReasonPathsTool().function_schema["parameters"]
    assert schema["properties"] == {} and schema["additionalProperties"] is False


@pytest.mark.asyncio
async def test_rejects_contexts_outside_a_running_smart_event_round(tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.jiangsu_smart_event.get_data_registry", lambda: tmp_path)
    JiangsuSmartEventService()
    tool = JiangsuQueryFaultReasonPathsTool()
    # 手工会话没有定时任务上下文
    result = await tool.execute(context=SimpleNamespace(session_id="s", scheduled_task_context=None))
    assert result["success"] is False and "仅用于智能事件研判执行" in result["summary"]
    # 非运行状态的执行
    execution = SimpleNamespace(status=ExecutionStatus.SUCCESS, task_id=SMART_EVENT_TASK_ID,
                                session_id="s", event_id=EVENT_ID, trigger_type="event", event_attributes={})
    monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service",
                        lambda: SimpleNamespace(get_execution=lambda _: execution))
    result = await tool.execute(context=SimpleNamespace(session_id="s", scheduled_task_context={
        "task_id": SMART_EVENT_TASK_ID, "execution_id": "exec:x"}))
    assert result["success"] is False and "没有进行中" in result["summary"]


@pytest.mark.asyncio
async def test_empty_round_reports_explicitly_without_fabricating_paths(round_env):
    service, make_round = round_env
    service.save_config({"fault_reason_graph_query_tool_enabled": True})
    context = make_round(record(with_paths=False))
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context)
    assert result["success"] is True and result["status"] == "empty"
    assert result["data"]["paths"] == [] and "不表示已排除任何故障" in result["summary"]
    assert result["data"]["gaps"] == ["phenomenon 未登记"]


@pytest.mark.asyncio
async def test_round_without_guidance_record_reports_missing(round_env):
    service, make_round = round_env
    service.save_config({"fault_reason_graph_query_tool_enabled": True})
    context = make_round(None)
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context)
    assert result["success"] is True and result["status"] == "empty"
    assert "没有诊断图谱记录" in result["summary"] and result["data"]["paths"] == []


@pytest.mark.asyncio
async def test_tampered_snapshot_is_rejected(round_env):
    service, make_round = round_env
    service.save_config({"fault_reason_graph_query_tool_enabled": True})
    context = make_round(record(), sha_override="0" * 64)
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context)
    assert result["success"] is False and "摘要不符" in result["summary"]


@pytest.mark.asyncio
async def test_round_without_dispatch_token_is_rejected(round_env, monkeypatch):
    service, _ = round_env
    service.save_config({"fault_reason_graph_query_tool_enabled": True})
    execution = SimpleNamespace(status=ExecutionStatus.RUNNING, task_id=SMART_EVENT_TASK_ID,
                                session_id="session:9", event_id=EVENT_ID, trigger_type="event",
                                event_attributes={"smart_event_id": EVENT_ID})
    monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service",
                        lambda: SimpleNamespace(get_execution=lambda _: execution))
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=SimpleNamespace(
        session_id="session:9", scheduled_task_context={"task_id": SMART_EVENT_TASK_ID, "execution_id": "exec:9"}))
    assert result["success"] is False and "派发快照" in result["summary"]


@pytest.mark.asyncio
async def test_read_log_failure_does_not_swallow_paths(round_env, monkeypatch):
    from app.services.jiangsu_fault_reason_graph import shadow

    service, make_round = round_env
    service.save_config({"fault_reason_graph_query_tool_enabled": True})
    context = make_round(record())
    monkeypatch.setattr(shadow, "log_query_read",
                        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("locked")))
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context)
    assert result["success"] is True and result["status"] == "success"
    assert result["data"]["read_log_error"].startswith("OSError")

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
        "asset": {"ref": "synthetic_pm_high.json", "version": "t-1", "content_digest": "abc", "released": True},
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


def attrs_for(sha: str, *, token: str = TOKEN) -> dict:
    return {"smart_event_id": EVENT_ID, "smart_event_task_id": CARD["task_id"],
            "smart_event_dispatch_token": token, "dispatch_snapshot_sha256": sha,
            "evidence_package_path": PAYLOAD["evidence_package_path"]}


def _enable(service, **extra):
    """打开查询开关（配置合法：只配资产 + 查询开关，不涉及未发布影子模式）。"""
    return service.save_config({"fault_reason_graph_asset": "synthetic_pm_high.json",
                                "fault_reason_graph_query_tool_enabled": True, **extra})


@pytest.fixture
def round_env(tmp_path, monkeypatch):
    """按需冻结一轮真实派发快照；执行上下文按当前 running 执行绑定。"""
    monkeypatch.setattr("app.services.jiangsu_smart_event.get_data_registry", lambda: tmp_path)
    # 发行闸门由发布隔离用例单独覆盖；这里把当前资产视作与冻结记录同一版本（已发布）
    monkeypatch.setattr("app.services.jiangsu_fault_reason_graph.shadow.production_asset_digest",
                        lambda ref, **kwargs: ("abc", None))
    service = JiangsuSmartEventService()
    executions: dict = {}

    def make_round(guidance, *, sha_override=None, token=TOKEN, execution_id="exec:9", attempts=1,
                   attribute_token=None):
        """按需冻结一轮真实派发快照；执行上下文按当前 running 执行绑定（令牌、执行编号可指定）。

        ``attribute_token`` 可让执行属性带上与快照不同的（旧）令牌，用来验证令牌与快照必须对得上。
        ``make_round.executions`` 按执行编号保存造出的执行，供用例改状态（如首试执行已结束）。
        """
        from app.services.jiangsu_smart_event_store import freeze_dispatch

        card = {**CARD, "dispatch_token": token, "automatic_attempts": attempts}
        sha = freeze_dispatch(service.packages.root, card, dict(PAYLOAD), guidance=guidance)
        execution = SimpleNamespace(status=ExecutionStatus.RUNNING, task_id=SMART_EVENT_TASK_ID,
                                    session_id="session:9", event_id=EVENT_ID, event_type=SMART_EVENT_EVENT_TYPE,
                                    trigger_type="event",
                                    event_attributes=attrs_for(sha_override or sha, token=attribute_token or token))
        executions[execution_id] = execution
        monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service",
                            lambda: SimpleNamespace(get_execution=executions.get))
        context = SimpleNamespace(session_id="session:9", scheduled_task_context={
            "task_id": SMART_EVENT_TASK_ID, "execution_id": execution_id})
        return context

    make_round.executions = executions
    return service, make_round


@pytest.mark.asyncio
async def test_expands_only_the_frozen_round_paths_and_logs_the_read(round_env):
    service, make_round = round_env
    _enable(service)
    context = make_round(record())
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context)
    assert result["success"] is True and result["status"] == "success"
    data = result["data"]
    assert [item["cause_id"] for item in data["paths"]] == ["cause.a"]
    assert data["asset"]["version"] == "t-1" and data["asset"]["released"] is True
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
    _enable(service)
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
    _enable(service)
    context = make_round(record(with_paths=False))
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context)
    assert result["success"] is True and result["status"] == "empty"
    assert result["data"]["paths"] == [] and "不表示已排除任何故障" in result["summary"]
    assert result["data"]["gaps"] == ["phenomenon 未登记"]


@pytest.mark.asyncio
async def test_round_without_guidance_record_reports_missing(round_env):
    service, make_round = round_env
    _enable(service)
    context = make_round(None)
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context)
    assert result["success"] is True and result["status"] == "empty"
    assert "没有诊断图谱记录" in result["summary"] and result["data"]["paths"] == []


@pytest.mark.asyncio
async def test_tampered_snapshot_is_rejected(round_env):
    service, make_round = round_env
    _enable(service)
    context = make_round(record(), sha_override="0" * 64)
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context)
    assert result["success"] is False and "摘要不符" in result["summary"]


@pytest.mark.asyncio
async def test_round_without_dispatch_token_is_rejected(round_env, monkeypatch):
    service, _ = round_env
    _enable(service)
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
    _enable(service)
    context = make_round(record())
    monkeypatch.setattr(shadow, "log_query_read",
                        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("locked")))
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context)
    assert result["success"] is True and result["status"] == "success"
    assert result["metadata"]["read_log_error"].startswith("OSError")


# ---------- 评审 10.1 整改：发布隔离、版本复核、配置冲突、四态 ----------

@pytest.mark.asyncio
async def test_rejects_when_the_asset_version_changed(round_env, monkeypatch):
    """知识版本已切换：停止引用冻结结果，不静默换版。"""
    service, make_round = round_env
    _enable(service)
    context = make_round(record())
    monkeypatch.setattr("app.services.jiangsu_fault_reason_graph.shadow.production_asset_digest",
                        lambda ref, **kwargs: ("changed-digest", None))
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context)
    assert result["status"] == "failed" and result["success"] is False
    assert "知识版本已变化" in result["summary"] and result["data"] is None


@pytest.mark.asyncio
async def test_rejects_when_the_record_used_an_unreleased_asset(round_env):
    service, make_round = round_env
    _enable(service)
    stale = record()
    stale["asset"] = {**stale["asset"], "released": False}
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=make_round(stale))
    assert result["status"] == "failed" and "未发布" in result["summary"] and result["data"] is None


@pytest.mark.asyncio
async def test_rejects_in_unreleased_shadow_mode_even_with_old_config(round_env):
    """整改前落盘的旧配置（允许未发布 + 查询开关）在运行时同样被拦。"""
    import json

    service, make_round = round_env
    service.save_config({"fault_reason_graph_shadow_enabled": True, "fault_reason_graph_asset": "synthetic_pm_high.json",
                         "fault_reason_graph_shadow_allow_unreleased": True})
    cfg = {**json.loads(service.config_path.read_text(encoding="utf-8")), "fault_reason_graph_query_tool_enabled": True}
    service.config_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=make_round(record()))
    assert result["status"] == "failed" and "影子模式" in result["summary"]


@pytest.mark.asyncio
async def test_rejects_on_history_learning_conflict(round_env, monkeypatch):
    service, make_round = round_env
    _enable(service)
    monkeypatch.setattr(JiangsuSmartEventService, "_graph_config_conflict",
                        lambda self: "history_learning_enabled")
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=make_round(record()))
    assert result["status"] == "failed" and "配置冲突" in result["summary"]


@pytest.mark.asyncio
async def test_partial_round_reports_paths_with_gaps_and_five_fields(round_env):
    """命中但部分组有缺口：status=partial（success=True），五个核心字段齐全。"""
    service, make_round = round_env
    _enable(service)
    partial = record()
    partial["detail"] = {**partial["detail"], "gaps": ["无已发布的适用路径"]}
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=make_round(partial))
    assert result["status"] == "partial" and result["success"] is True
    assert {"status", "success", "data", "metadata", "summary"} <= set(result)
    assert result["data"]["gaps"] == ["无已发布的适用路径"] and len(result["data"]["paths"]) == 1
    assert result["metadata"]["path_count"] == 1 and result["metadata"]["gap_count"] == 1
    assert "缺口" in result["summary"]


# ---------- 评审 12.1：失败的记录不得报空命中；12.2：查询轨迹区分当前派发与冻结来源 ----------

def _failed_round_record(*, code, message):
    """派发链验证失败时写进快照的记录：failed + 交付拦截标记（与派发链写入的形状一致）。"""
    from app.services.jiangsu_fault_reason_graph import shadow

    record = shadow.failed_record({"event_id": EVENT_ID}, card=CARD,
                                  settings=shadow.ShadowSettings(True, "synthetic_pm_high.json", False),
                                  problems=[message], code=code)
    record["delivery_blocked"] = code
    return record


@pytest.mark.asyncio
@pytest.mark.parametrize("code, message", [
    ("frozen_record_unavailable",
     "冻结记录文件不可读：FileNotFoundError；本轮冻结的知识版本已变化（t-1 → 当前资产），停止引用冻结结果；新轮次重新检索"),
    ("unreleased_asset", "知识资产未发布，且未允许影子使用未发布版本：缺少审核引用"),
    ("asset_changed", "本轮冻结的知识版本已变化（t-1 → 当前资产），停止引用冻结结果；新轮次重新检索"),
    (None, "旧记录没有类别码"),
])
async def test_failed_round_record_is_reported_as_failed_never_as_an_empty_hit(round_env, code, message):
    """评审 12.1：派发链验证失败 → C3 不返回路径，且不得报空命中：failed、data=None、原因如实带回。"""
    service, make_round = round_env
    _enable(service)
    context = make_round(_failed_round_record(code=code, message=message))
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context)
    assert result["status"] == "failed" and result["success"] is False and result["data"] is None
    assert message in result["summary"] and "不表示已排除任何故障" in result["summary"]
    assert result["metadata"]["reason"] == (code or "guidance_failed")
    assert not (service.data_root / "jiangsu_smart_events" / "diagnostic_guidance" / "reads.jsonl").exists()


@pytest.mark.asyncio
async def test_shadow_enabled_round_without_a_record_is_a_failure_not_an_empty_hit(round_env):
    """评审 12.1：预检索开着却没留下记录（派发链整体失败）→ failed；预检索未开启才是 empty。"""
    service, make_round = round_env
    _enable(service, fault_reason_graph_shadow_enabled=True)
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=make_round(None))
    assert result["status"] == "failed" and result["data"] is None
    assert result["metadata"]["reason"] == "record_missing" and "不表示已排除任何故障" in result["summary"]


@pytest.mark.asyncio
async def test_read_log_separates_the_current_dispatch_from_the_frozen_source(round_env):
    """评审 12.2：首次 A、同卡重试 B（复用首试冻结记录）各查询一次 → 两条日志 A/A、B/A；冻结文件字节不变。"""
    from app.services.jiangsu_fault_reason_graph import shadow
    from app.utils import path_config

    service, make_round = round_env
    _enable(service)
    tool = JiangsuQueryFaultReasonPathsTool()
    first = record()
    first["dispatch_token"] = "token:A"
    # 首试 A 真实落盘影子记录与详细文件（同卡重试要复用的冻结对象）
    shadow_path = shadow.write_record(service.data_root, first)
    detail_path = shadow.write_detail_file(service.data_root, first)
    frozen_bytes = (shadow_path.read_bytes(), detail_path.read_bytes())

    result_a = await tool.execute(context=make_round(first, token="token:A", execution_id="exec:A"))
    assert result_a["status"] == "success"
    # 同卡重试 B：快照里是复用记录（按设计保留首试令牌 A 与原记录内容），本次派发令牌是 B
    reused = {**first, "frozen_reuse": True, "record_ref": path_config.format_agent_path(shadow_path)}
    context_b = make_round(reused, token="token:B", execution_id="exec:B", attempts=2)
    result_b = await tool.execute(context=context_b)
    assert result_b["status"] == "success" and result_b["data"] == result_a["data"]

    log_file = service.data_root / "jiangsu_smart_events" / "diagnostic_guidance" / "reads.jsonl"
    lines = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    assert [(line["execution_id"], line["dispatch_token"], line["source_dispatch_token"]) for line in lines] == [
        ("exec:A", "token:A", "token:A"), ("exec:B", "token:B", "token:A")]
    assert [line["frozen_reuse"] for line in lines] == [False, True]
    assert lines[0]["edge_ids"] == lines[1]["edge_ids"] == ["e1", "t1", "w1"]
    assert all(line["event_id"] == EVENT_ID and line["asset_version"] == "t-1" for line in lines)
    # 查询只追加轨迹，不改写冻结对象
    assert (shadow_path.read_bytes(), detail_path.read_bytes()) == frozen_bytes

    # 旧令牌不得在新执行中获得授权：新执行 B 的快照配旧令牌 A 的属性 → 摘要对不上，拒绝且不记轨迹
    forged = make_round(reused, token="token:B2", execution_id="exec:B2", attribute_token="token:A")
    denied = await tool.execute(context=forged)
    assert denied["status"] == "failed" and denied["data"] is None and "摘要不符" in denied["summary"]
    # 首试执行结束后，它的上下文在新一轮里也不再授权
    make_round.executions["exec:A"].status = ExecutionStatus.FAILED
    stale = await tool.execute(context=SimpleNamespace(session_id="session:9", scheduled_task_context={
        "task_id": SMART_EVENT_TASK_ID, "execution_id": "exec:A"}))
    assert stale["status"] == "failed" and "没有进行中" in stale["summary"]
    assert len(log_file.read_text(encoding="utf-8").splitlines()) == 2


def test_tool_stays_unregistered_until_project_yaml_declares_it():
    """评审 10.1 P1 C3/Skill：§9.7 定义层补丁未落地前，项目工具门控使工具不注册、模式白名单不含它。"""
    from app.project_config.loader import load_project_context
    from app.tools import is_project_tool_enabled

    ctx = load_project_context("jiangsu-ops")
    assert is_project_tool_enabled(ctx, "legacy", "jiangsu_query_fault_reason_paths") is False
    for mode in ("smart_event_external", "smart_event_instrument"):
        assert "jiangsu_query_fault_reason_paths" not in ctx.manifest.backend.agent_mode_tools.get(mode, [])
        assert "jiangsu_query_fault_reason_paths" not in ctx.manifest.backend.agent_mode_deferred_tools.get(mode, [])


# ---------- 评审 14.1：命中数与交付明细矛盾时不得报空命中 ----------

@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["detail_removed", "render_failed"])
async def test_paths_without_delivery_detail_report_failure_not_empty(round_env, damage):
    """快照记录命中数>0 但没有交付明细（损坏或渲染失败）→ C3 返回 failed，不报空命中。"""
    service, make_round = round_env
    _enable(service)
    broken = record()
    broken["retrieval"] = {**broken["retrieval"], "path_count": len(broken["detail"]["paths"])}
    broken.pop("detail")
    if damage == "render_failed":
        broken["block"] = None
        broken["render_error"] = "RuntimeError: boom"
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=make_round(broken))
    assert result["status"] == "failed" and result["success"] is False and result["data"] is None
    assert "交付明细" in result["summary"] and "不表示已排除任何故障" in result["summary"]
    assert result["metadata"]["reason"] == "detail_missing"
    assert not (service.data_root / "jiangsu_smart_events" / "diagnostic_guidance" / "reads.jsonl").exists()

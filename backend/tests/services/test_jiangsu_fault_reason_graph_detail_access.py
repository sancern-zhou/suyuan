"""阶段 C2 详细文件的通用读取护栏（评审 10.1 P1 C2 授权）。

详细文件在数据注册表（通用可读面）里：只在当前**正在运行的**智能事件研判执行读取
本轮快照登记的那一个文件时放行；跨会话、跨事件、旧轮次、身份缺失、版本变化一律拒绝。
验证走通用读取入口（is_agent_readable_path 与 read_file），不只测专用工具。
"""
import json
from types import SimpleNamespace

import pytest

from app.scheduled_tasks.models.execution import ExecutionStatus
from app.services.jiangsu_fault_reason_graph import detail_access
from app.services.jiangsu_smart_event import SMART_EVENT_EVENT_TYPE, SMART_EVENT_TASK_ID, JiangsuSmartEventService
from app.tools.utility.read_file_tool import ReadFileTool
from app.utils import path_config

EVENT_ID = "alarm:9"
TOKEN = "token:9"
CARD = {"task_id": "card:9", "event_id": EVENT_ID, "dispatch_token": TOKEN,
        "dispatched_at": "2026-12-28T08:00:00+08:00", "input_clue_ids": ["tag:1"]}


def _record():
    return {
        "schema_version": "jiangsu_fault_reason_shadow/v1", "mode": "shadow",
        "event_id": EVENT_ID, "dispatch_token": TOKEN, "judgment_attempt": 1,
        "asset": {"ref": "synthetic_pm_high.json", "version": "t-1", "content_digest": "abc", "released": True},
        "retrieval": {"status": "success", "gaps": [], "omitted": []},
        "block": {"text": "诊断指引｜待核假设，不能作证\n- 候选A：查比对邻站"},
        "detail": {"paths": [{"cause_id": "cause.a", "tail_edge_ids": ["e1"]}], "gaps": [], "omitted": []},
        "summary": "", "budget": {"class": "single"}, "timing": {"total_ms": 1}, "error": None,
    }


def _attrs(sha):
    return {"smart_event_id": EVENT_ID, "smart_event_task_id": CARD["task_id"],
            "smart_event_dispatch_token": TOKEN, "dispatch_snapshot_sha256": sha,
            "evidence_package_path": "backend/x/index.json"}


@pytest.fixture
def guarded(tmp_path, monkeypatch):
    """一轮真实冻结快照 + 已写的详细文件 + 已注册的读取护栏（全部落在 tmp 注册表）。"""
    monkeypatch.setattr("app.services.jiangsu_smart_event.get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(path_config, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr("app.services.jiangsu_fault_reason_graph.shadow.production_asset_digest",
                        lambda ref, **kwargs: ("abc", None))
    service = JiangsuSmartEventService()
    detail_path = tmp_path / "jiangsu_smart_events" / "diagnostic_guidance" / "aa" / ("bb" + ".json")
    detail_path.parent.mkdir(parents=True, exist_ok=True)
    detail_path.write_text(json.dumps(_record(), ensure_ascii=False), encoding="utf-8")
    payload = {"smart_event": {"event_id": EVENT_ID, "event_start_time": "2026-12-28T08:00:00"},
               "evidence_package_path": "backend/x/index.json", "evidence_event_id": EVENT_ID,
               "diagnostic_guidance_path": path_config.format_agent_path(detail_path)}
    from app.services.jiangsu_smart_event_store import freeze_dispatch

    sha = freeze_dispatch(service.packages.root, CARD, payload, guidance=_record())
    execution = SimpleNamespace(status=ExecutionStatus.RUNNING, task_id=SMART_EVENT_TASK_ID,
                                session_id="session:9", event_id=EVENT_ID, event_type=SMART_EVENT_EVENT_TYPE,
                                trigger_type="event", event_attributes=_attrs(sha))
    monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service",
                        lambda: SimpleNamespace(get_execution=lambda _: execution))
    # 评审 12.3：护栏每次读取都复核当前配置里的详情开关；夹具默认把它打开（合法组合：影子 + 详情文件）。
    service.save_config({"fault_reason_graph_shadow_enabled": True, "fault_reason_graph_asset": "synthetic_pm_high.json",
                         "fault_reason_graph_detail_file_enabled": True})
    path_config.register_read_guard(path_config.get_data_registry() / detail_access.DETAIL_DIRNAME,
                                    detail_access.detail_read_guard)
    context = SimpleNamespace(session_id="session:9", scheduled_task_context={
        "task_id": SMART_EVENT_TASK_ID, "execution_id": "exec:9"})
    return tmp_path, detail_path, context


def _raw_config(**overrides):
    """绕过 save_config 直接落盘：模拟缺项、非布尔值等保存校验拦不住的配置形态。"""
    service = JiangsuSmartEventService()
    cfg = {key: value for key, value in service.load_config().items()
           if key != "fault_reason_graph_detail_file_enabled"}
    cfg.update(overrides)
    service.config_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")


def _readable(path, tmp_path):
    return path_config.is_agent_readable_path(path, roots=[tmp_path])


def _read_under(path, tmp_path, context):
    token = path_config.set_current_execution_context(context)
    try:
        return _readable(path, tmp_path)
    finally:
        path_config.reset_current_execution_context(token)


@pytest.mark.parametrize("state, readable", [
    ("on", True), ("off", False), ("missing", False), ("truthy_string", False), ("read_failure", False),
])
def test_detail_switch_gates_every_read_of_the_same_registered_snapshot(guarded, monkeypatch, state, readable):
    """评审 12.3：同一已登记快照、同一执行上下文，开关开启且授权才可读；关闭、缺项、非布尔真值、读取失败一律拒绝。"""
    tmp_path, detail_path, context = guarded
    service = JiangsuSmartEventService()
    if state == "off":
        service.save_config({"fault_reason_graph_detail_file_enabled": False})
    elif state == "missing":
        _raw_config()
    elif state == "truthy_string":
        _raw_config(fault_reason_graph_detail_file_enabled="true")
    # 守卫拿到的是同一个服务实例：下面数的是守卫自己读配置的次数
    monkeypatch.setattr("app.tools.jiangsu.fault_reason_paths._smart_event_service", lambda: service)
    calls = []
    real = JiangsuSmartEventService.load_config

    def counting(self):
        calls.append(1)
        return real(self)

    monkeypatch.setattr(JiangsuSmartEventService, "load_config", counting)
    if state == "read_failure":
        def locked(self):
            raise OSError("config locked")
        monkeypatch.setattr(JiangsuSmartEventService, "load_config", locked)
    # 开关关闭后读取立即停止：连通用 read_file 入口与路径授权谓词都拒绝
    assert _read_under(detail_path, tmp_path, context) is readable
    if state != "read_failure":
        assert len(calls) == 1           # 同一次校验只用一份配置
    tool = ReadFileTool()
    tool.allowed_dirs = [tmp_path]
    token = path_config.set_current_execution_context(context)
    try:
        resolved = tool._resolve_path(str(detail_path))
    finally:
        path_config.reset_current_execution_context(token)
    assert (resolved is not None) is readable


def test_current_round_detail_file_is_readable_with_running_context(guarded):
    tmp_path, detail_path, context = guarded
    token = path_config.set_current_execution_context(context)
    try:
        assert _readable(detail_path, tmp_path) is True
        # 同一目录下另一个未登记的文件不放行
        other = detail_path.parent / "cc.json"
        other.write_text("{}", encoding="utf-8")
        assert _readable(other, tmp_path) is False
        # 未注册守卫的其他注册表文件不受影响
        plain = tmp_path / "jiangsu_smart_events" / "shadow_guidance" / "x.json"
        plain.parent.mkdir(parents=True, exist_ok=True)
        plain.write_text("{}", encoding="utf-8")
        assert _readable(plain, tmp_path) is True
    finally:
        path_config.reset_current_execution_context(token)


def test_identity_missing_or_wrong_session_is_denied(guarded):
    tmp_path, detail_path, context = guarded
    assert _readable(detail_path, tmp_path) is False          # 无执行上下文（手工/其他会话）
    assert _readable(detail_path, tmp_path) is False
    for bad in (SimpleNamespace(session_id="session:OTHER", scheduled_task_context=context.scheduled_task_context),
                SimpleNamespace(session_id="session:9", scheduled_task_context=None),
                SimpleNamespace(session_id="session:9",
                                scheduled_task_context={"task_id": "other.task", "execution_id": "exec:9"})):
        token = path_config.set_current_execution_context(bad)
        try:
            assert _readable(detail_path, tmp_path) is False
        finally:
            path_config.reset_current_execution_context(token)


def test_cross_event_and_stale_round_are_denied(guarded, monkeypatch):
    tmp_path, detail_path, context = guarded
    # 同路径但在另一个事件/另一轮的执行下（令牌不同）→ 拒绝
    other_attrs = {**_attrs("0" * 64), "smart_event_id": "alarm:other", "smart_event_dispatch_token": "token:other"}
    execution = SimpleNamespace(status=ExecutionStatus.RUNNING, task_id=SMART_EVENT_TASK_ID,
                                session_id="session:9", event_id="alarm:other", event_type=SMART_EVENT_EVENT_TYPE,
                                trigger_type="event", event_attributes=other_attrs)
    monkeypatch.setattr("app.scheduled_tasks.get_scheduled_task_service",
                        lambda: SimpleNamespace(get_execution=lambda _: execution))
    token = path_config.set_current_execution_context(context)
    try:
        assert _readable(detail_path, tmp_path) is False
    finally:
        path_config.reset_current_execution_context(token)


def test_version_change_or_conflict_denies_reading(guarded, monkeypatch):
    tmp_path, detail_path, context = guarded
    token = path_config.set_current_execution_context(context)
    try:
        assert _readable(detail_path, tmp_path) is True
        monkeypatch.setattr("app.services.jiangsu_fault_reason_graph.shadow.production_asset_digest",
                            lambda ref, **kwargs: ("changed", None))
        assert _readable(detail_path, tmp_path) is False
        monkeypatch.setattr("app.services.jiangsu_fault_reason_graph.shadow.production_asset_digest",
                            lambda ref, **kwargs: ("abc", None))
        monkeypatch.setattr(JiangsuSmartEventService, "_graph_config_conflict",
                            lambda self: "history_learning_enabled")
        assert _readable(detail_path, tmp_path) is False
    finally:
        path_config.reset_current_execution_context(token)


def test_read_file_generic_entry_enforces_the_guard(guarded):
    """通用文件读取入口（read_file）同样拦截：上下文不对读不到，上下文正确才可读。"""
    from app.tools.utility.read_file_tool import ReadFileTool

    tmp_path, detail_path, context = guarded
    tool = ReadFileTool()
    tool.allowed_dirs = [tmp_path]
    assert tool._resolve_path(str(detail_path)) is None       # 无上下文 → 拒绝
    token = path_config.set_current_execution_context(context)
    try:
        resolved = tool._resolve_path(str(detail_path))
        assert resolved is not None and resolved.resolve() == detail_path.resolve()
    finally:
        path_config.reset_current_execution_context(token)


@pytest.mark.asyncio
async def test_execute_python_declared_input_goes_through_the_same_guard(guarded, monkeypatch):
    """评审 12.3：execute_python 的声明输入与代码里的字面量直读走同一护栏（真实执行，不替换工具）。
    无执行上下文读不到；上下文正确且开关开启才读到；开关关闭后同一上下文的读取立即被拒。"""
    from app.tools.utility.execute_python_tool import ExecutePythonTool

    tmp_path, detail_path, context = guarded
    monkeypatch.setattr("app.tools.utility.execute_python_tool.agent_declared_input_roots", lambda: [tmp_path])
    tool = ExecutePythonTool()
    session = SimpleNamespace(
        data_manager=SimpleNamespace(memory=SimpleNamespace(session=SimpleNamespace(data_dir=tmp_path / "session"))),
        available_file_paths=[], authorized_input_paths=[])
    code = f"print('READ', open(input_files[0]).read())"

    async def run(ctx):
        token = path_config.set_current_execution_context(ctx)
        try:
            return await tool.execute(context=session, input_files=[str(detail_path)], code=code)
        finally:
            path_config.reset_current_execution_context(token)

    denied = await run(SimpleNamespace(session_id="session:OTHER", scheduled_task_context=None))
    assert denied["success"] is False and denied["error_code"] == "INVALID_INPUT_FILES"
    assert "受保护" in denied["error"]
    allowed = await run(context)
    assert allowed["success"] is True, allowed
    assert "READ" in allowed["data"]["output"]
    # 代码里不声明、直接字面量打开同一个文件：同样过护栏
    literal = f"print('READ', open({str(detail_path)!r}).read())"
    token = path_config.set_current_execution_context(SimpleNamespace(session_id="session:OTHER", scheduled_task_context=None))
    try:
        blocked = await tool.execute(context=session, input_files=[], code=literal)
    finally:
        path_config.reset_current_execution_context(token)
    assert blocked["success"] is False and "受保护" in blocked["error"]
    # 关闭详情开关：同一上下文的声明读取立即被拒
    JiangsuSmartEventService().save_config({"fault_reason_graph_detail_file_enabled": False})
    off = await run(context)
    assert off["success"] is False and "受保护" in off["error"]

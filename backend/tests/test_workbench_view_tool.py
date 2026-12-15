"""通用工作台视图工具与同轮回执机制（共享层）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.agent.runtime.view_receipts import (
    InMemoryViewReceiptStore,
    PendingViewRequest,
    ViewReceiptRegistry,
)
from app.tools.workbench.view_tool import WorkbenchViewTool, prepare_view_command


def _context(**metadata):
    return SimpleNamespace(
        session_id="session-1",
        iteration=2,
        runtime_metadata={
            "run_id": "run-1",
            "authenticated_user_id": "alice",
            "work_item": {
                "workbench_id": "wb",
                "subject_id": "WO-1",
                "review_id": "review-1",
                "view": {
                    "instance": "a" * 32,
                    "revision": 3,
                    "version": "review-1:2:awaiting_review",
                    "following": True,
                    "nodes": ["N1 | 1700000000000 | 开始", "N2 | 1700003600000 | 恢复"],
                },
            },
            **metadata,
        },
    )


@pytest.fixture
def registry(monkeypatch):
    store = InMemoryViewReceiptStore()
    registry = ViewReceiptRegistry(store=store)
    import app.tools.workbench.view_tool as view_tool

    monkeypatch.setattr(view_tool, "view_receipt_registry", registry)
    return registry


@pytest.mark.asyncio
async def test_tool_returns_command_and_registers_pending_receipt(registry):
    result = await WorkbenchViewTool().execute(
        context=_context(), nodes=["N1"], note="核对这段", window=None
    )

    assert result["success"] is True
    command = result["ui_command"]
    assert command["type"] == "workbench_view"
    assert command["subject"] == "WO-1"
    assert command["nodes"] == ["N1"]
    assert len(command["request"]) == 32
    pending = await registry.pending_for_run("run-1", max_iteration=2)
    assert [item.request_id for item in pending] == [command["request"]]
    assert pending[0].user_id == "alice"
    assert pending[0].subject_id == "WO-1"
    assert "等待页面回执" in result["summary"]


@pytest.mark.asyncio
async def test_tool_never_applies_before_receipt(registry):
    result = await prepare_view_command(_context(), nodes=["N1"], note="", window=None)
    assert result["data"]["receipt_expected"] is True
    assert "已应用" not in result["summary"]


@pytest.mark.asyncio
async def test_tool_rejects_stop_following_wrong_node_and_unknown_node(registry):
    stopped = _context()
    stopped.runtime_metadata["work_item"]["view"]["following"] = False
    assert (await WorkbenchViewTool().execute(context=stopped, nodes=["N1"]))["success"] is False

    result = await WorkbenchViewTool().execute(context=_context(), nodes=["N9"])
    assert result["success"] is False
    assert "work_item.view.nodes" in result["summary"]

    too_many = await WorkbenchViewTool().execute(
        context=_context(), nodes=["N1", "N2", "N1"]
    )
    assert too_many["success"] is False


@pytest.mark.asyncio
async def test_invalid_nodes_error_is_self_healing(registry):
    tool = WorkbenchViewTool()
    # 整行、标题、裸时间戳都会被拒：回显收到的值并给出可用节点编号，模型下一步能改对。
    for submitted in (["N1 | 1700000000000 | 开始"], ["开始"], ["1700000000000"]):
        result = await tool.execute(context=_context(), nodes=submitted)
        assert result["success"] is False
        summary = result["summary"]
        assert submitted[0] in summary
        assert "work_item.view.nodes" in summary
        assert "N1" in summary and "N2" in summary
    # 校验失败不占用待回执名额，紧接着用正确编号仍能下发。
    ok = await tool.execute(context=_context(), nodes=["N1"])
    assert ok["success"] is True
    pending = await registry.pending_for_run("run-1", max_iteration=2)
    assert len(pending) == 1


@pytest.mark.asyncio
async def test_window_outside_view_range_is_rejected_with_bounds(registry):
    context = _context()
    context.runtime_metadata["work_item"]["view"]["window"] = "1700000000000 – 1700003600000"
    result = await WorkbenchViewTool().execute(
        context=context, window=[1699999999999, 1700003600000]
    )
    assert result["success"] is False
    assert "1700000000000" in result["summary"] and "1700003600000" in result["summary"]
    ok = await WorkbenchViewTool().execute(
        context=context, window=[1700000000000, 1700003600000]
    )
    assert ok["success"] is True


@pytest.mark.asyncio
async def test_tool_requires_trusted_work_item_and_identity(registry):
    empty = SimpleNamespace(session_id="s", iteration=1, runtime_metadata={})
    result = await WorkbenchViewTool().execute(context=empty, nodes=["N1"])
    assert result["success"] is False

    no_identity = _context(authenticated_user_id="")
    result = await WorkbenchViewTool().execute(context=no_identity, nodes=["N1"])
    assert result["success"] is True
    assert result["data"]["receipt_expected"] is False
    assert "无法确认" in result["summary"]


@pytest.mark.asyncio
async def test_second_command_waits_for_previous_receipt(registry):
    first = await WorkbenchViewTool().execute(context=_context(), nodes=["N1"])
    second = await WorkbenchViewTool().execute(context=_context(), nodes=["N2"])
    assert first["success"] is True
    assert second["success"] is False
    assert "尚未收到页面回执" in second["summary"]


@pytest.mark.asyncio
async def test_registry_resolves_once_and_waits_for_receipt():
    registry = ViewReceiptRegistry()
    request = PendingViewRequest(
        request_id="a" * 32,
        session_id="s",
        run_id="r",
        user_id="u",
        workbench_id="wb",
        subject_id="WO-1",
        iteration=1,
    )
    assert await registry.register(request) is True

    async def resolve_soon():
        await asyncio.sleep(0.05)
        await registry.resolve(
            request.request_id, outcome="applied", receipt={"nodes": ["N1"]}
        )

    task = asyncio.create_task(resolve_soon())
    resolved, pending = await registry.wait_for_run("r", max_iteration=1, timeout_seconds=1)
    await task
    assert not pending
    assert [item.outcome for item in resolved] == ["applied"]
    assert (await registry.take_receipts("r", max_iteration=1)) == []


@pytest.mark.asyncio
async def test_registry_timeout_does_not_consume_pending_as_receipt():
    registry = ViewReceiptRegistry()
    await registry.register(
        PendingViewRequest(
            request_id="b" * 32,
            session_id="s",
            run_id="r",
            user_id="u",
            workbench_id="wb",
            subject_id="WO-1",
            iteration=1,
        )
    )
    resolved, pending = await registry.wait_for_run("r", max_iteration=1, timeout_seconds=0.05)
    assert resolved == []
    assert [item.request_id for item in pending] == ["b" * 32]


@pytest.mark.asyncio
async def test_receipts_are_bound_to_iteration_and_run():
    registry = ViewReceiptRegistry()
    await registry.register(
        PendingViewRequest(
            request_id="c" * 32,
            session_id="s",
            run_id="r",
            user_id="u",
            workbench_id="wb",
            subject_id="WO-1",
            iteration=5,
        )
    )
    assert await registry.take_receipts("r", max_iteration=4) == []
    await registry.unregister_run("r")
    assert await registry.pending_for_run("r", max_iteration=10) == []


@pytest.mark.asyncio
async def test_receipt_endpoint_rejects_another_owner_before_consuming(monkeypatch):
    from app.agent.runtime.view_receipts import (
        InMemoryViewReceiptStore,
        ViewReceiptRegistry,
        view_receipt_registry,
    )
    from app.api import agent as routes
    from app.auth.models import CurrentUser

    registry = ViewReceiptRegistry(store=InMemoryViewReceiptStore())
    import app.agent.runtime.view_receipts as receipts_module

    monkeypatch.setattr(receipts_module, "view_receipt_registry", registry)
    await registry.register(
        PendingViewRequest(
            request_id="e" * 32,
            session_id="session-1",
            run_id="run-1",
            user_id="alice",
            workbench_id="wb",
            subject_id="WO-1",
            instance="b" * 32, revision=3, version="v2",
        )
    )

    catalog = SimpleNamespace(require_write=lambda *args: asyncio.sleep(0))
    alice = CurrentUser(id="alice", username="alice", display_name="Alice")
    bob = CurrentUser(id="bob", username="bob", display_name="Bob")
    request = routes.WorkbenchViewReceiptRequest(
        request_id="e" * 32, status="applied", nodes=["N1"], note_shown=True,
        instance="b" * 32, revision=3, version="v2",
    )

    with pytest.raises(routes.HTTPException) as denied:
        await routes.submit_workbench_view_receipt("session-1", request, bob, catalog)
    assert denied.value.status_code == 403
    # 越权尝试不能消耗请求。
    assert (await registry.get("e" * 32)).status == "pending"

    result = await routes.submit_workbench_view_receipt("session-1", request, alice, catalog)
    assert result["success"] is True
    assert result["business_object"] == "WO-1"
    assert (await registry.get("e" * 32)).status == "resolved"

    with pytest.raises(routes.HTTPException) as again:
        await routes.submit_workbench_view_receipt("session-1", request, alice, catalog)
    assert again.value.status_code == 409


def test_receipt_request_rejects_client_identity_and_bad_window():
    from app.api import agent as routes
    from pydantic import ValidationError

    for payload in (
        {"request_id": "e" * 32, "status": "applied", "user_id": "mallory"},
        {"request_id": "no", "status": "applied"},
        {"request_id": "e" * 32, "status": "ok"},
        {"request_id": "e" * 32, "status": "applied", "window": [1]},
    ):
        with pytest.raises(ValidationError):
            routes.WorkbenchViewReceiptRequest(**payload)


# ---- 第二轮复核 C：applied 回执必须匹配登记的视图绑定 ----

def _registered_request(registry, *, instance="b" * 32, revision=3, version="v2",
                        request_id="7a" * 16):
    from app.agent.runtime.view_receipts import PendingViewRequest

    request = PendingViewRequest(
        request_id=request_id, session_id="session-1", run_id="run-1",
        user_id="alice", workbench_id="wb", subject_id="WO-1",
        review_id="review-1", version=version, instance=instance,
        revision=revision, iteration=1,
    )
    registry.register_sync = None  # 保持异步接口一致
    return request


@pytest.mark.asyncio
async def test_applied_receipt_with_mismatched_binding_is_rejected_without_consuming(monkeypatch):
    import app.agent.runtime.view_receipts as receipts_module
    from app.api import agent as routes
    from app.auth.models import CurrentUser
    from app.agent.runtime.view_receipts import (
        InMemoryViewReceiptStore, ViewReceiptRegistry,
    )

    registry = ViewReceiptRegistry(store=InMemoryViewReceiptStore())
    monkeypatch.setattr(receipts_module, "view_receipt_registry", registry)
    await registry.register(_registered_request(registry))

    alice = CurrentUser(id="alice", username="alice", display_name="Alice")
    catalog = SimpleNamespace(require_write=lambda *args: asyncio.sleep(0))

    def submit(**overrides):
        payload = {"request_id": "7a" * 16, "status": "applied",
                   "instance": "b" * 32, "revision": 3, "version": "v2"}
        payload.update(overrides)
        return routes.submit_workbench_view_receipt(
            "session-1", routes.WorkbenchViewReceiptRequest(**payload), alice, catalog,
        )

    # 单字段错误
    for overrides in (
        {"instance": "c" * 32}, {"revision": 1}, {"version": "v1"},
    ):
        with pytest.raises(routes.HTTPException) as mismatch:
            await submit(**overrides)
        assert mismatch.value.status_code == 409
        assert mismatch.value.detail == "view_receipt_binding_mismatch"
    # 字段缺失（空值）
    for overrides in ({"instance": ""}, {"revision": 0}, {"version": ""}):
        with pytest.raises(routes.HTTPException) as missing:
            await submit(**overrides)
        assert missing.value.status_code == 409
    # 错误响应不得抢占合法回执：存储仍是 pending，正确 applied 随后成功。
    pending = await registry.get("7a" * 16)
    assert pending.status == "pending"
    ok = await submit()
    assert ok["success"] is True
    final = await registry.get("7a" * 16)
    assert final.status == "resolved" and final.outcome == "applied"
    taken = await registry.take_receipts("run-1", max_iteration=1)
    assert [item.request_id for item in taken] == ["7a" * 16]
    assert await registry.take_receipts("run-1", max_iteration=1) == []
    # 重复提交同一请求
    with pytest.raises(routes.HTTPException) as again:
        await submit()
    assert again.value.status_code == 409


@pytest.mark.asyncio
async def test_negative_receipts_report_state_without_binding_match(monkeypatch):
    """stale/rejected 是对当前状态的负向报告，不要求绑定一致，也不抢占合法回执之外的请求。"""
    import app.agent.runtime.view_receipts as receipts_module
    from app.api import agent as routes
    from app.auth.models import CurrentUser
    from app.agent.runtime.view_receipts import (
        InMemoryViewReceiptStore, ViewReceiptRegistry,
    )

    registry = ViewReceiptRegistry(store=InMemoryViewReceiptStore())
    monkeypatch.setattr(receipts_module, "view_receipt_registry", registry)
    await registry.register(_registered_request(registry, request_id="8b" * 16))

    alice = CurrentUser(id="alice", username="alice", display_name="Alice")
    catalog = SimpleNamespace(require_write=lambda *args: asyncio.sleep(0))
    rejected = await routes.submit_workbench_view_receipt(
        "session-1",
        routes.WorkbenchViewReceiptRequest(
            request_id="8b" * 16, status="rejected",
            instance="d" * 32, revision=0, version="", reason="用户已接管",
        ),
        alice, catalog,
    )
    assert rejected["success"] is True
    final = await registry.get("8b" * 16)
    assert final.outcome == "rejected"


@pytest.mark.asyncio
async def test_mismatch_attempt_keeps_timeout_path_and_model_input(monkeypatch):
    """错误 applied 不消费请求；随后运行时按超时收口并在模型输入中如实说明。"""
    import app.agent.runtime.view_receipts as receipts_module
    from app.api import agent as routes
    from app.auth.models import CurrentUser
    from app.agent.runtime.view_receipts import (
        InMemoryViewReceiptStore, ViewReceiptRegistry, view_receipt_registry,
    )
    from app.agent.runtime.types import RunState

    registry = ViewReceiptRegistry(store=InMemoryViewReceiptStore())
    monkeypatch.setattr(receipts_module, "view_receipt_registry", registry)

    class FakeSession:
        def __init__(self):
            self.receipts = []
            self.messages = []

        def add_user_message(self, content):
            self.messages.append(content)

        def add_workbench_receipt(self, content):
            self.receipts.append(content)
            self.messages.append(content)

        def get_messages_for_llm(self):
            return list(self.messages)

    class FakeMemory:
        session_id = "session-1"

        def __init__(self):
            self.session = FakeSession()

    class FakeExecutor:
        runtime_metadata = {}

    from app.agent.runtime.agent_runtime import AgentRuntime, AgentRuntimeConfig

    memory = FakeMemory()
    runtime = AgentRuntime(AgentRuntimeConfig(
        memory_manager=memory, planner=object(), tool_executor=FakeExecutor(),
        context_builder=object(),
    ))
    await registry.register(_registered_request(registry))
    alice = CurrentUser(id="alice", username="alice", display_name="Alice")
    catalog = SimpleNamespace(require_write=lambda *args: asyncio.sleep(0))
    with pytest.raises(routes.HTTPException):
        await routes.submit_workbench_view_receipt(
            "session-1",
            routes.WorkbenchViewReceiptRequest(
                request_id="7a" * 16, status="applied",
                instance="c" * 32, revision=1, version="v1",
            ),
            alice, catalog,
        )

    state = RunState(session_id="session-1", user_query="定位",
                     mode="jiangsu_smart_event_chat", run_id="run-1")
    state.iteration = 2
    from config.settings import settings as app_settings

    previous = app_settings.workbench_view_receipt_timeout_seconds
    app_settings.workbench_view_receipt_timeout_seconds = 0.01
    try:
        events = [event async for event in runtime._apply_view_receipts(state)]
    finally:
        app_settings.workbench_view_receipt_timeout_seconds = previous

    content = "\n".join(memory.session.receipts)
    assert "timeout" in content and "applied" not in content
    assert events[0]["data"]["pending"][0]["request_id"] == "7a" * 16


# ---- 第三轮复核 #3：缺省 revision 不得被当作合法绑定 ----

@pytest.mark.asyncio
async def test_applied_receipt_with_omitted_revision_is_rejected_without_consuming(monkeypatch):
    import app.agent.runtime.view_receipts as receipts_module
    from app.api import agent as routes
    from app.auth.models import CurrentUser
    from app.agent.runtime.view_receipts import (
        InMemoryViewReceiptStore, PendingViewRequest, ViewReceiptRegistry,
    )

    registry = ViewReceiptRegistry(store=InMemoryViewReceiptStore())
    monkeypatch.setattr(receipts_module, "view_receipt_registry", registry)
    await registry.register(PendingViewRequest(
        request_id="6c" * 16, session_id="session-1", run_id="run-1",
        user_id="alice", workbench_id="wb", subject_id="WO-1",
        review_id="review-1", version="v2", instance="b" * 32, revision=0, iteration=1,
    ))
    alice = CurrentUser(id="alice", username="alice", display_name="Alice")
    catalog = SimpleNamespace(require_write=lambda *args: asyncio.sleep(0))

    # 完全省略 revision：即使登记值恰为 0，也不得被默认值冒充合法绑定。
    omitted = routes.WorkbenchViewReceiptRequest(
        request_id="6c" * 16, status="applied",
        instance="b" * 32, version="v2",
    )
    assert "revision" not in omitted.model_fields_set
    with pytest.raises(routes.HTTPException) as missing:
        await routes.submit_workbench_view_receipt("session-1", omitted, alice, catalog)
    assert missing.value.status_code == 409
    assert missing.value.detail == "view_receipt_binding_mismatch"
    assert (await registry.get("6c" * 16)).status == "pending"

    # 显式 0 且与登记一致：成功消费。
    explicit = routes.WorkbenchViewReceiptRequest(
        request_id="6c" * 16, status="applied",
        instance="b" * 32, revision=0, version="v2",
    )
    assert "revision" in explicit.model_fields_set
    ok = await routes.submit_workbench_view_receipt("session-1", explicit, alice, catalog)
    assert ok["success"] is True
    assert (await registry.get("6c" * 16)).outcome == "applied"

    # 重复提交仍拒绝。
    with pytest.raises(routes.HTTPException) as again:
        await routes.submit_workbench_view_receipt("session-1", explicit, alice, catalog)
    assert again.value.status_code == 409


@pytest.mark.asyncio
async def test_negative_receipt_without_revision_still_reports_state(monkeypatch):
    import app.agent.runtime.view_receipts as receipts_module
    from app.api import agent as routes
    from app.auth.models import CurrentUser
    from app.agent.runtime.view_receipts import (
        InMemoryViewReceiptStore, PendingViewRequest, ViewReceiptRegistry,
    )

    registry = ViewReceiptRegistry(store=InMemoryViewReceiptStore())
    monkeypatch.setattr(receipts_module, "view_receipt_registry", registry)
    await registry.register(PendingViewRequest(
        request_id="5d" * 16, session_id="session-1", run_id="run-1",
        user_id="alice", workbench_id="wb", subject_id="WO-1",
        review_id="review-1", version="v2", instance="b" * 32, revision=3, iteration=1,
    ))
    alice = CurrentUser(id="alice", username="alice", display_name="Alice")
    catalog = SimpleNamespace(require_write=lambda *args: asyncio.sleep(0))

    result = await routes.submit_workbench_view_receipt(
        "session-1",
        routes.WorkbenchViewReceiptRequest(request_id="5d" * 16, status="rejected",
                                           reason="用户已接管"),
        alice, catalog,
    )
    assert result["success"] is True
    assert (await registry.get("5d" * 16)).outcome == "rejected"

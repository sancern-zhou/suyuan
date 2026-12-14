"""同轮视图回执在真实运行时边界注入下一次模型输入。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.agent.runtime.agent_runtime import AgentRuntime, AgentRuntimeConfig
from app.agent.runtime.view_receipts import (
    InMemoryViewReceiptStore,
    PendingViewRequest,
    ViewReceiptRegistry,
    view_receipt_registry,
)
from app.agent.runtime.types import RunState


class FakeSession:
    def __init__(self) -> None:
        self.messages = []
        self.receipts = []

    def add_user_message(self, content):
        self.messages.append(content)

    def add_workbench_receipt(self, content):
        self.receipts.append(content)
        self.messages.append(content)

    def get_messages_for_llm(self):
        return list(self.messages)


class FakeMemory:
    def __init__(self) -> None:
        self.session_id = "session-receipts"
        self.session = FakeSession()


class FakeExecutor:
    runtime_metadata = {}


@pytest.fixture(autouse=True)
def isolated_registry():
    previous = view_receipt_registry.store
    view_receipt_registry.store = InMemoryViewReceiptStore()
    try:
        yield
    finally:
        view_receipt_registry.store = previous


def make_runtime(memory: FakeMemory) -> AgentRuntime:
    return AgentRuntime(
        AgentRuntimeConfig(
            memory_manager=memory,
            planner=object(),
            tool_executor=FakeExecutor(),
            context_builder=object(),
        )
    )


def _request(iteration: int = 1, request_id: str = "d" * 32) -> PendingViewRequest:
    return PendingViewRequest(
        request_id=request_id,
        session_id="session-receipts",
        run_id="run-receipts",
        user_id="alice",
        workbench_id="wb",
        subject_id="WO-1",
        review_id="review-1",
        version="review-1:2:awaiting_review",
        instance="a" * 32,
        revision=3,
        iteration=iteration,
    )


@pytest.mark.asyncio
async def test_receipt_enters_next_model_input_without_second_user_message():
    memory = FakeMemory()
    runtime = make_runtime(memory)
    state = RunState(
        session_id=memory.session_id,
        user_query="定位两个节点",
        mode="jiangsu_work_order_review_chat",
        run_id="run-receipts",
    )
    state.iteration = 2
    await view_receipt_registry.register(_request(iteration=1))

    async def resolve_soon():
        await asyncio.sleep(0.05)
        await view_receipt_registry.resolve(
            "d" * 32,
            outcome="applied",
            receipt={
                "status": "applied",
                "nodes": ["N1", "N2"],
                "window": [1700000000000, 1700003600000],
                "note_shown": True,
                "reason": "视图已更新，未提交业务操作",
            },
        )

    task = asyncio.create_task(resolve_soon())
    events = [event async for event in runtime._apply_view_receipts(state)]
    await task

    assert [event["type"] for event in events] == ["workbench_view_receipt"]
    assert events[0]["data"]["resolved"][0]["outcome"] == "applied"
    assert len(memory.session.receipts) == 1
    content = memory.session.receipts[0]
    assert "<workbench_view_receipt>" in content
    assert "applied" in content
    assert "N1" in content and "N2" in content
    assert "未提交业务操作" in content
    # 回执不是用户消息：没有第二次用户输入。
    assert all(not message.startswith("【执行中用户补充】") for message in memory.session.messages)
    assert await view_receipt_registry.pending_for_run("run-receipts", max_iteration=2) == []


@pytest.mark.asyncio
async def test_timeout_is_reported_as_unconfirmed_and_not_retried():
    memory = FakeMemory()
    runtime = make_runtime(memory)
    state = RunState(
        session_id=memory.session_id,
        user_query="定位节点",
        mode="jiangsu_work_order_review_chat",
        run_id="run-receipts",
    )
    state.iteration = 2
    await view_receipt_registry.register(_request(iteration=1))

    from config.settings import settings as app_settings

    previous = app_settings.workbench_view_receipt_timeout_seconds
    app_settings.workbench_view_receipt_timeout_seconds = 0.05
    try:
        events = [event async for event in runtime._apply_view_receipts(state)]
    finally:
        app_settings.workbench_view_receipt_timeout_seconds = previous

    content = memory.session.receipts[0]
    assert "timeout" in content
    assert "不得声称已定位" in content
    # 超时请求被关闭：不自动重试，也不会在后续轮次反复注入。
    assert len(events[0]["data"]["pending"]) == 1
    assert memory.session.messages == [content]
    assert await view_receipt_registry.pending_for_run("run-receipts", max_iteration=2) == []
    assert await view_receipt_registry.take_receipts("run-receipts", max_iteration=2) == []


@pytest.mark.asyncio
async def test_previous_round_receipt_is_not_injected_before_it_exists():
    memory = FakeMemory()
    runtime = make_runtime(memory)
    state = RunState(
        session_id=memory.session_id,
        user_query="第一轮",
        mode="jiangsu_work_order_review_chat",
        run_id="run-receipts",
    )
    state.iteration = 1
    await view_receipt_registry.register(_request(iteration=1))
    # 第 1 轮开始时工具还没执行，没有上一轮回执可注入。
    events = [event async for event in runtime._apply_view_receipts(state)]
    assert events == []
    assert memory.session.messages == []


@pytest.mark.asyncio
async def test_tool_runtime_and_endpoint_close_the_loop_in_one_run(monkeypatch):
    """可控闭环：工具登记 → 运行时等待 → 回执端点消费 → 下轮模型输入有匹配回执。"""
    import app.agent.runtime.view_receipts as receipts_module
    from app.api import agent as routes
    from app.auth.models import CurrentUser
    from app.tools.workbench.view_tool import WorkbenchViewTool

    registry = ViewReceiptRegistry(store=InMemoryViewReceiptStore())
    monkeypatch.setattr(receipts_module, "view_receipt_registry", registry)
    import app.tools.workbench.view_tool as view_tool

    monkeypatch.setattr(view_tool, "view_receipt_registry", registry)

    memory = FakeMemory()
    runtime = make_runtime(memory)
    runtime.executor.runtime_metadata = {
        "run_id": "run-receipts",
        "authenticated_user_id": "alice",
        "work_item": {
            "workbench_id": "jiangsu-smart-event-review",
            "subject_id": "EVT-1",
            "review_id": "review_EVT-1",
            "view": {
                "instance": "a" * 32,
                "revision": 4,
                "version": "review_EVT-1:3:awaiting_review",
                "following": True,
                "nodes": ["线索A | 1700000000000 | 发生", "线索B | 1700003600000 | 处置"],
            },
        },
    }
    context = SimpleNamespace(
        session_id=memory.session_id,
        iteration=2,
        runtime_metadata=dict(runtime.executor.runtime_metadata),
    )

    tool_result = await WorkbenchViewTool().execute(context=context, nodes=["线索A"], note="请放大这一段")
    assert tool_result["success"] is True
    request_id = tool_result["data"]["receipt_request_id"]

    state = RunState(
        session_id=memory.session_id, user_query="定位节点",
        mode="jiangsu_smart_event_chat", run_id="run-receipts",
    )
    state.iteration = 3

    async def browser_applies():
        await asyncio.sleep(0.05)
        user = CurrentUser(id="alice", username="alice", display_name="Alice")
        catalog = SimpleNamespace(require_write=lambda *args: asyncio.sleep(0))
        return await routes.submit_workbench_view_receipt(
            memory.session_id,
            routes.WorkbenchViewReceiptRequest(
                request_id=request_id, status="applied",
                nodes=["线索A"], window=[1700000000000, 1700003600000],
                note_shown=True, reason="视图已更新，未提交业务操作",
                instance="a" * 32, revision=4,
                version="review_EVT-1:3:awaiting_review",
            ),
            user, catalog,
        )

    task = asyncio.create_task(browser_applies())
    events = [event async for event in runtime._apply_view_receipts(state)]
    receipt_response = await task

    assert receipt_response["success"] is True
    assert receipt_response["business_object"] == "EVT-1"
    assert events[0]["data"]["resolved"][0]["request_id"] == request_id
    content = memory.session.receipts[0]
    assert request_id in content
    assert "applied" in content
    assert "线索A" in content
    # 回执不是用户发言，期间没有第二条用户消息。
    assert memory.session.messages == [content]
    assert await registry.pending_for_run("run-receipts", max_iteration=3) == []
# ---- R4：同轮回执竞态（复核返工） ----

class RaceSweepStore(InMemoryViewReceiptStore):
    """在截止时刻的两趟扫描之间注入回执落地，复现截止竞态。"""

    def __init__(self) -> None:
        super().__init__()
        self.sweeps = 0

    async def snapshot_for_run(self, run_id, *, max_iteration):
        self.sweeps += 1
        if self.sweeps == 2:
            await self.resolve("d" * 32, outcome="applied",
                               receipt={"status": "applied", "reason": "最后一刻回执"})
        return await super().snapshot_for_run(run_id, max_iteration=max_iteration)


class CloseRaceStore(InMemoryViewReceiptStore):
    """回执在快照判定挂起之后、运行时关闭超时之前落地。"""

    def __init__(self) -> None:
        super().__init__()
        self.closed = False

    async def close_timeout(self, request_id: str) -> bool:
        if not self.closed:
            self.closed = True
            await self.resolve(request_id, outcome="applied",
                               receipt={"status": "applied", "reason": "页面在超时判定前回传"})
        return await super().close_timeout(request_id)


def _pending_request(request_id: str = "d" * 32, iteration: int = 1) -> PendingViewRequest:
    return PendingViewRequest(
        request_id=request_id, session_id="session-receipts", run_id="run-receipts",
        user_id="alice", workbench_id="wb", subject_id="WO-1",
        review_id="review-1", version="review-1:2:awaiting_review",
        instance="a" * 32, revision=3, iteration=iteration,
    )


@pytest.mark.asyncio
async def test_deadline_race_still_reports_applied():
    registry = ViewReceiptRegistry(store=RaceSweepStore())
    await registry.register(_pending_request())

    resolved, pending = await registry.wait_for_run(
        "run-receipts", max_iteration=1, timeout_seconds=0.0
    )

    assert pending == []
    assert [item.outcome for item in resolved] == ["applied"]
    assert (await registry.take_receipts("run-receipts", max_iteration=1)) == []


@pytest.mark.asyncio
async def test_close_race_yields_single_applied_receipt_in_model_input(monkeypatch):
    registry = ViewReceiptRegistry(store=CloseRaceStore())
    import app.agent.runtime.view_receipts as receipts_module
    import app.tools.workbench.view_tool as view_tool

    monkeypatch.setattr(receipts_module, "view_receipt_registry", registry)
    monkeypatch.setattr(view_tool, "view_receipt_registry", registry)
    memory = FakeMemory()
    runtime = make_runtime(memory)
    state = RunState(session_id=memory.session_id, user_query="定位",
                     mode="jiangsu_smart_event_chat", run_id="run-receipts")
    state.iteration = 2
    await registry.register(_pending_request())

    from config.settings import settings as app_settings

    previous = app_settings.workbench_view_receipt_timeout_seconds
    app_settings.workbench_view_receipt_timeout_seconds = 0.01
    try:
        events = [event async for event in runtime._apply_view_receipts(state)]
    finally:
        app_settings.workbench_view_receipt_timeout_seconds = previous

    content = "\n".join(memory.session.receipts)
    assert "applied" in content
    assert "timeout" not in content
    assert events[0]["data"]["pending"] == []
    assert len(events[0]["data"]["resolved"]) == 1
    final = await registry.get("d" * 32)
    assert final.outcome == "applied"
    assert final.receipt.get("consumed") is True


@pytest.mark.asyncio
async def test_duplicate_resolve_keeps_single_terminal_state():
    registry = ViewReceiptRegistry()
    await registry.register(_pending_request("e" * 32))
    first = await registry.resolve("e" * 32, outcome="applied", receipt={"status": "applied"})
    second = await registry.resolve("e" * 32, outcome="rejected", receipt={"status": "rejected"})

    assert first is not None and first.outcome == "applied"
    assert second is None
    resolved, pending = await registry.wait_for_run(
        "run-receipts", max_iteration=1, timeout_seconds=0.0
    )
    assert [item.outcome for item in resolved] == ["applied"]
    assert pending == []


@pytest.mark.asyncio
async def test_cancelled_run_returns_without_hang():
    registry = ViewReceiptRegistry()
    await registry.register(_pending_request("f" * 32))
    await registry.unregister_run("run-receipts")

    resolved, pending = await registry.wait_for_run(
        "run-receipts", max_iteration=1, timeout_seconds=5
    )

    assert resolved == [] and pending == []


@pytest.mark.asyncio
async def test_multi_round_injection_only_carries_new_receipts():
    registry = ViewReceiptRegistry()
    await registry.register(_pending_request("a1" * 16, iteration=1))
    await registry.resolve("a1" * 16, outcome="applied", receipt={"status": "applied"})
    first, pending = await registry.wait_for_run("run-receipts", max_iteration=1, timeout_seconds=0.0)
    assert [item.request_id for item in first] == ["a1" * 16] and pending == []

    await registry.register(_pending_request("b2" * 16, iteration=2))
    await registry.resolve("b2" * 16, outcome="stale", receipt={"status": "stale"})
    second, pending = await registry.wait_for_run("run-receipts", max_iteration=2, timeout_seconds=0.0)

    assert pending == []
    # 第一轮已消费的回执不重复注入，第二轮只带新增回执。
    assert [item.request_id for item in second] == ["b2" * 16]


class FakeRedis:
    """最小 Redis 语义：只实现 view_receipt 脚本需要的命令。"""

    def __init__(self) -> None:
        self.hashes = {}
        self.sets = {}

    async def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)

    async def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    async def smembers(self, key):
        return set(self.sets.get(key, set()))

    async def aclose(self):
        return None

    async def eval(self, script, numkeys, *args):
        marker = script.splitlines()[0].split()[1]
        keys = [str(item) for item in args[:numkeys]]
        argv = [str(item) for item in args[numkeys:]]
        if marker == "view_receipt:register":
            request_key, run_key = keys
            self.hashes[request_key] = dict(zip(argv[1:-1:2], argv[2::2]))
            self.sets.setdefault(run_key, set()).add(argv[0])
            return 1
        if marker == "view_receipt:resolve":
            record = self.hashes.get(keys[0])
            if not record or record.get("status") != "pending":
                return 0
            record.update(status="resolved", outcome=argv[0], receipt=argv[1], resolved_at=argv[2])
            return 1
        if marker in {"view_receipt:consume", "view_receipt:close_timeout"}:
            record = self.hashes.get(keys[0])
            if not record:
                return 0
            if marker == "view_receipt:consume":
                if record.get("status") != "resolved" or record.get("consumed") == "1":
                    return 0
                record["consumed"] = "1"
                return 1
            if record.get("status") != "pending":
                return 0
            record.update(status="resolved", outcome="timeout",
                          receipt='{"reason": "receipt_timeout"}', consumed="1")
            return 1
        if marker == "view_receipt:unregister":
            run_key = keys[0]
            for member in self.sets.get(run_key, set()):
                self.hashes.pop(argv[0] + member, None)
            self.sets.pop(run_key, None)
            return 1
        raise AssertionError(f"unexpected script {marker}")


@pytest.mark.asyncio
async def test_cross_process_store_roundtrip_and_run_membership():
    """两个 store 实例共享一份 Redis 状态：A 进程登记，B 进程回执，A 进程等到 applied。"""
    from app.agent.runtime.view_receipts import RedisViewReceiptStore

    redis = FakeRedis()
    runner = ViewReceiptRegistry(store=RedisViewReceiptStore(redis, key_prefix="wbview"))
    endpoint = ViewReceiptRegistry(store=RedisViewReceiptStore(redis, key_prefix="wbview"))

    await runner.register(_pending_request("9c" * 16, iteration=2))
    # run 集合必须登记真实 request id，而不是字段名。
    members = await redis.smembers("wbview:run:run-receipts")
    assert members == {"9c" * 16}

    ack = await endpoint.resolve("9c" * 16, outcome="applied", receipt={"status": "applied"})
    assert ack is not None

    resolved, pending = await runner.wait_for_run("run-receipts", max_iteration=2, timeout_seconds=1)

    assert pending == []
    assert [item.outcome for item in resolved] == ["applied"]
    assert await runner.take_receipts("run-receipts", max_iteration=2) == []

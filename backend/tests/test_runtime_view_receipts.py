"""同轮视图回执在真实运行时边界注入下一次模型输入。"""

from __future__ import annotations

import asyncio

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

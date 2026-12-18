"""首轮规划失败后必须先落本轮用户消息，再进入重试/终局。

2026-12-18 广东实测：唤醒 prompt 不落 transcript，首轮 429 静默重试后，重试轮
的 user_conversation 为空（查询只随第 1 轮注入），请求只剩以 assistant 收尾的
历史，go 网关按 assistant prefill 拒绝（400 code 10013），两次确定性错误熔断，
委派结果没有送达用户。成功路径在首个工具交换前由 _ensure_user_message_written
补写用户消息（_run_iteration 工具分支），失败路径此前没有对应动作。
"""

import asyncio
from types import SimpleNamespace

from app.agent.runtime.agent_runtime import AgentRuntime
from app.agent.runtime.event_bus import RuntimeEventBus
from app.agent.runtime.types import RunState


class _RecordingWriter:
    def __init__(self) -> None:
        self.messages: list = []

    def add_user_message(self, content) -> None:
        self.messages.append(content)

    def load_initial_history_if_needed(self, messages) -> None:
        return None


class _Finalizer:
    def __init__(self) -> None:
        self.calls: list = []

    async def fatal_error(self, state, error):
        self.calls.append(error)
        yield {"type": "fatal_error", "data": {"error": str(error)}}


async def _no_events(state):
    if False:
        yield None


async def _close_steering(state):
    return None


def _history_ending_with_assistant() -> list[dict]:
    """唤醒会话的典型历史尾部：上一轮以 assistant final 收尾。"""
    return [
        {"role": "user", "content": "上一轮问题"},
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "已暂停，等待用户回答后继续。"}],
        },
    ]


def _runtime(failing_error: Exception, *, max_iterations: int) -> AgentRuntime:
    runtime = object.__new__(AgentRuntime)
    runtime.config = SimpleNamespace(
        agent_logger=None,
        max_iterations=max_iterations,
        is_interruption=False,
        runtime_mode="assistant",
        # 共享层 _run 会读 config.runtime_metadata 构建时间预算（None=不限）。
        runtime_metadata=None,
    )
    runtime.context_builder = SimpleNamespace(first_turn_evidence=False)
    runtime.planner = SimpleNamespace(is_interruption=False)
    # 真实 _ensure_user_message_written 经 _history_tail_is_preseeded_user_turn
    # 读取历史判定预建去重；历史含 assistant 消息时必须照常写入。
    runtime.memory = SimpleNamespace(
        session=SimpleNamespace(get_messages_for_llm=_history_ending_with_assistant)
    )
    runtime.writer = _RecordingWriter()
    runtime.events = RuntimeEventBus()
    runtime.finalizer = _Finalizer()

    async def failing_iteration(state):
        raise failing_error
        yield

    runtime._raise_if_cancelled = lambda: None
    runtime._close_steering_event = _close_steering
    runtime._apply_steering_inputs = _no_events
    runtime._run_iteration = failing_iteration
    return runtime


def _run(runtime: AgentRuntime) -> tuple[list[dict], RunState]:
    state = RunState(session_id="s", user_query="汇报委派整合结论", mode="assistant")

    async def collect() -> list[dict]:
        return [event async for event in runtime._run(state, None)]

    return asyncio.run(collect()), state


def test_transient_first_iteration_failure_persists_user_turn():
    runtime = _runtime(RuntimeError("Error code: 429 - Too Many Requests"), max_iterations=1)
    events, state = _run(runtime)

    assert runtime.writer.messages == ["汇报委派整合结论"]
    assert state.user_message_written is True
    assert any(event["type"] == "fatal_error" for event in events)


def test_deterministic_first_iteration_failure_persists_user_turn_once():
    # 与事故同型：400 invalid request 计满 2 次熔断；查询只允许落一次。
    runtime = _runtime(
        RuntimeError("Error code: 400 - assistant prefill is not supported"),
        max_iterations=3,
    )
    events, state = _run(runtime)

    assert runtime.writer.messages == ["汇报委派整合结论"]
    assert state.user_message_written is True
    assert events[-1]["type"] == "fatal_error"
    assert "已熔断" in events[-1]["data"]["error"]

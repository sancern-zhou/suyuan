"""上游截断工具参数的自愈：必须回灌失败往返，且不允许无限空转。"""

import asyncio
from types import SimpleNamespace

from app.agent.memory.session_memory import SessionMemory
from app.agent.runtime.agent_runtime import AgentRuntime
from app.agent.runtime.conversation_writer import ConversationWriter
from app.agent.runtime.event_bus import RuntimeEventBus
from app.agent.runtime.types import RunState
from app.services.chat_completions_adapter import ToolCallArgumentsError


class _Finalizer:
    def __init__(self) -> None:
        self.calls: list = []

    async def fatal_error(self, state, error):
        self.calls.append(error)
        yield {"type": "fatal_error", "data": {"error": str(error)}}

    async def timeout(self, state, reason=None):
        self.calls.append("timeout")
        yield {"type": "incomplete", "data": {"reason": reason}}

    async def no_progress(self, state):
        self.calls.append("no_progress")
        yield {"type": "incomplete", "data": {"reason": "no_progress"}}


def _runtime(tmp_path):
    runtime = object.__new__(AgentRuntime)
    memory = SimpleNamespace(session=SessionMemory("trunc", base_dir=tmp_path))
    runtime.memory = memory
    runtime.writer = ConversationWriter(memory)
    runtime.events = RuntimeEventBus()
    runtime.config = SimpleNamespace(agent_logger=None)
    return runtime


def test_memory_records_failed_exchange(tmp_path):
    session = SessionMemory("trunc-mem", base_dir=tmp_path)
    session.add_user_message("画图")
    session.add_truncated_tool_call_recovery(
        "call_1", "execute_echarts_python", "参数被截断", received_chars=120,
    )
    messages = session.get_messages_for_llm()
    assistant = [m for m in messages if m["role"] == "assistant"][-1]
    user = messages[-1]
    assert assistant["content"][0]["type"] == "tool_use"
    assert assistant["content"][0]["id"] == "call_1"
    assert user["role"] == "user"
    assert user["content"][0]["type"] == "tool_result"
    assert user["content"][0]["tool_use_id"] == "call_1"
    assert user["content"][0]["is_error"] is True


def test_same_signature_allows_bounded_retries_then_stops(tmp_path):
    runtime = _runtime(tmp_path)
    state = RunState(session_id="s", user_query="q", mode="expert")
    error = ToolCallArgumentsError('{"code": ', tool_name="execute_python", truncated=True)
    absorbed = 0
    while runtime._recover_truncated_tool_call(state, error) is not None:
        absorbed += 1
        assert absorbed <= AgentRuntime.MAX_REPEATED_TRUNCATED_SIGNATURE
    assert absorbed == AgentRuntime.MAX_REPEATED_TRUNCATED_SIGNATURE
    assert state.truncated_tool_call_recoveries == AgentRuntime.MAX_REPEATED_TRUNCATED_SIGNATURE
    assert state.truncated_signature_repeats == AgentRuntime.MAX_REPEATED_TRUNCATED_SIGNATURE + 1


def test_signature_change_resets_repeat_counter(tmp_path):
    runtime = _runtime(tmp_path)
    state = RunState(session_id="s", user_query="q", mode="expert")
    short = ToolCallArgumentsError('{"code": ', tool_name="execute_python", truncated=True)
    long = ToolCallArgumentsError('{"code": "' + "x" * 500, tool_name="execute_python", truncated=True)
    assert runtime._recover_truncated_tool_call(state, short) is not None
    assert runtime._recover_truncated_tool_call(state, short) is not None
    assert state.truncated_signature_repeats == 2
    assert runtime._recover_truncated_tool_call(state, long) is not None
    assert state.truncated_signature_repeats == 1


def test_truncated_errors_are_not_deterministic_but_malformed_are(tmp_path):
    truncated = ToolCallArgumentsError('{"code": ', tool_name="execute_python", truncated=True)
    malformed = ToolCallArgumentsError('{"code": ', tool_name="execute_python")
    assert AgentRuntime._is_deterministic_model_error(truncated) is False
    assert AgentRuntime._is_deterministic_model_error(malformed) is True

    state = RunState(session_id="s", user_query="q", mode="report")
    state.progress_seq += 1
    assert AgentRuntime._is_truncated_arguments_error(truncated) is True
    assert AgentRuntime._is_truncated_arguments_error(malformed) is False


def test_non_truncated_arguments_error_is_not_absorbed(tmp_path):
    runtime = _runtime(tmp_path)
    state = RunState(session_id="s", user_query="q", mode="expert")
    error = ToolCallArgumentsError('{"code": ', tool_name="execute_python")
    assert runtime._recover_truncated_tool_call(state, error) is None


def _loop_runtime(error: Exception, max_iterations: int = 10, tmp_path=None):
    runtime = object.__new__(AgentRuntime)
    runtime.config = SimpleNamespace(
        agent_logger=None,
        max_iterations=max_iterations,
        is_interruption=False,
        runtime_mode="report",
        runtime_metadata=None,
    )
    runtime.planner = SimpleNamespace(is_interruption=False)
    memory = SimpleNamespace(session=SessionMemory("trunc-loop", base_dir=tmp_path))
    runtime.memory = memory
    runtime.writer = ConversationWriter(memory)
    runtime.events = RuntimeEventBus()
    runtime.finalizer = _Finalizer()
    runtime._raise_if_cancelled = lambda: None
    runtime._ensure_user_message_written = lambda state: None

    async def close_steering(state):
        return None

    async def no_events(state):
        if False:
            yield None

    async def failing_iteration(state):
        raise error
        yield

    async def no_sleep(seconds):
        return None

    runtime._close_steering_event = close_steering
    runtime._apply_steering_inputs = no_events
    runtime._run_iteration = failing_iteration
    runtime._sleep_with_cancel_check = no_sleep
    return runtime


def test_repeated_truncation_ends_with_explicit_gateway_message(tmp_path):
    error = ToolCallArgumentsError('{"code": ', tool_name="execute_python", truncated=True)
    runtime = _loop_runtime(error, tmp_path=tmp_path)
    state = RunState(session_id="s", user_query="q", mode="report")

    async def collect():
        return [event async for event in runtime._run(state, None)]

    events = asyncio.run(collect())

    assert events[-1]["type"] == "fatal_error"
    assert "持续截断" in events[-1]["data"]["error"]
    assert "已熔断" not in events[-1]["data"]["error"]
    # 每次自愈都必须把失败往返写回上下文，事件流里能看到等量的 tool_result
    assert len([e for e in events if e["type"] == "tool_result"]) == 3

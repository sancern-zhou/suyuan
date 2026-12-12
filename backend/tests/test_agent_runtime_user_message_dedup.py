"""定时任务预建会话时，运行时不得把同一用户消息再写一份进历史。

2026-11-28 江苏工单审核实测：task_executor.create_running_agent_session 先用
prompt 预建会话，运行时 _ensure_user_message_written 又写一次；此后每次模型调用
都带两份同内容用户消息（13.5K 字符 ×2 × 38 次调用），落库时被去重才看不出。
"""
from types import SimpleNamespace

from app.agent.runtime.agent_runtime import AgentRuntime
from app.agent.runtime.types import RunState


class _FakeWriter:
    def __init__(self):
        self.messages = []

    def add_user_message(self, content):
        self.messages.append(content)


def _runtime_with_history(history):
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.memory = SimpleNamespace(
        session=SimpleNamespace(get_messages_for_llm=lambda: list(history))
    )
    runtime.writer = _FakeWriter()
    return runtime


def _state(*, query="任务提示", persisted=None):
    state = RunState(session_id="s", user_query=query, mode="assistant")
    state.persisted_user_message_content = persisted
    return state


def test_preseeded_user_turn_is_not_written_twice():
    runtime = _runtime_with_history([{"role": "user", "content": "任务提示"}])
    state = _state()

    runtime._ensure_user_message_written(state)

    assert runtime.writer.messages == []
    assert state.user_message_written is True


def test_fresh_session_still_writes_user_turn():
    runtime = _runtime_with_history([])
    state = _state()

    runtime._ensure_user_message_written(state)

    assert runtime.writer.messages == ["任务提示"]
    assert state.user_message_written is True


def test_failed_turn_retry_with_same_query_is_still_written():
    runtime = _runtime_with_history([
        {"role": "user", "content": "继续"},
        {"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
        {"role": "user", "content": "继续"},
    ])
    state = _state(query="继续")

    runtime._ensure_user_message_written(state)

    assert runtime.writer.messages == ["继续"]


def test_attachment_turn_never_dedupes_against_plain_preseed_text():
    runtime = _runtime_with_history([{"role": "user", "content": "看图"}])
    state = _state(query="看图", persisted=[{"type": "text", "text": "看图"}])

    runtime._ensure_user_message_written(state)

    assert runtime.writer.messages == [[{"type": "text", "text": "看图"}]]

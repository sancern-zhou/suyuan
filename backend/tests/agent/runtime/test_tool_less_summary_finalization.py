"""停摆/步数耗尽时应「停用工具 + 强制模型文本收尾」，而不是直接回兜底文案。

对齐 opencode `steps` 机制：最后一步移除工具，让模型自己总结。
"""

import pytest

from app.agent.runtime.agent_runtime import AgentRuntime, AgentRuntimeConfig
from app.agent.runtime.types import RunState


class FakeSession:
    def __init__(self) -> None:
        self.messages = []

    def add_user_message(self, content):
        self.messages.append(content)

    def add_assistant_response(self, content):
        self.messages.append(content)

    def add_assistant_message(self, content, **_kwargs):
        self.messages.append(content)

    def get_messages_for_llm(self):
        return list(self.messages)


class FakeMemory:
    def __init__(self) -> None:
        self.session_id = "session-tool-less-summary"
        self.session = FakeSession()

    def add_iteration(self, **_kwargs):
        return None


class FakeContextBuilder:
    async def build_for_thought_action(self, **_kwargs):
        return {
            "system_prompt": "system",
            "user_conversation": "对比禹州城区站点周边乡镇数据",
            "tokens": {},
        }


class FakePlanner:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def think_and_action(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


def _runtime(planner) -> AgentRuntime:
    return AgentRuntime(
        AgentRuntimeConfig(
            memory_manager=FakeMemory(),
            planner=planner,
            tool_executor=object(),
            context_builder=FakeContextBuilder(),
        )
    )


@pytest.mark.asyncio
async def test_tool_less_summary_completes_with_model_text():
    planner = FakePlanner(
        {
            "thought": "需要收尾",
            "action": {
                "type": "PLAIN_TEXT_REPLY",
                "answer": "禹州乡镇站小时数据止于 2026-11-19，目标窗口无数据。",
            },
        }
    )
    runtime = _runtime(planner)
    state = RunState(session_id="s", user_query="对比禹州城区周边乡镇数据", mode="expert")

    events = [
        event
        async for event in runtime._finalize_with_tool_less_summary(
            state, reason="连续多轮空结果"
        )
    ]

    assert state.task_completed is True
    assert "2026-11-19" in state.response_text
    assert events[-1]["type"] == "complete"
    # 收尾回合必须停用工具
    assert planner.calls[0]["tools"] == []
    assert "系统收尾指令" in planner.calls[0]["user_conversation"]


@pytest.mark.asyncio
async def test_tool_less_summary_empty_returns_without_completion():
    planner = FakePlanner({"thought": "", "action": {"type": "PLAIN_TEXT_REPLY", "answer": ""}})
    runtime = _runtime(planner)
    state = RunState(session_id="s", user_query="q", mode="expert")

    events = [
        event
        async for event in runtime._finalize_with_tool_less_summary(state, reason="测试")
    ]

    assert state.task_completed is False
    assert events == []

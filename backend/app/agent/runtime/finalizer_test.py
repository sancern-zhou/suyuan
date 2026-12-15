"""Finalizer 收尾契约：正常收尾不得静默无正文。"""

import pytest

from app.agent.runtime.event_bus import RuntimeEventBus
from app.agent.runtime.finalizer import Finalizer
from app.agent.runtime.types import RunState


class _Session:
    def __init__(self):
        self.messages = []

    def add_assistant_response(self, text):
        self.messages.append(("response", text))

    def add_assistant_message(self, text, thought=None, thinking_blocks=None):
        self.messages.append(("message", text))

    def add_user_message(self, *args, **kwargs):
        pass


class _Writer:
    def __init__(self):
        self.session = _Session()

    def add_iteration(self, *args, **kwargs):
        pass

    def add_final_assistant_message(self, state, planner_result, thought=None):
        if state.assistant_message_written or not state.response_text:
            return
        self.session.add_assistant_message(state.response_text)
        state.assistant_message_written = True


@pytest.mark.asyncio
async def test_complete_without_user_text_emits_explanatory_answer():
    """模型空收尾：complete 必须带可读说明，而不是让用户看到"运行结束但无内容"。"""
    writer = _Writer()
    finalizer = Finalizer(writer, RuntimeEventBus())
    state = RunState(session_id="s", user_query="问一个问题", mode="assistant")

    events = [event async for event in finalizer.complete(state, "")]

    complete = [event for event in events if event.get("type") == "complete"]
    assert complete
    answer = complete[0]["data"]["answer"]
    assert answer.strip()
    assert "没有生成面向用户的结论" in answer
    assert writer.session.messages  # 说明也写进了会话，刷新页面仍可见


@pytest.mark.asyncio
async def test_structured_result_may_complete_without_user_text():
    """结构化交付（工作流节点）允许空正文，不注入面向用户的说明。"""
    writer = _Writer()
    finalizer = Finalizer(writer, RuntimeEventBus())
    state = RunState(session_id="s", user_query="节点任务", mode="expert_analysis")

    events = [
        event async for event in finalizer.complete(
            state, "", structured_result=True
        )
    ]

    complete = [event for event in events if event.get("type") == "complete"]
    assert complete
    assert complete[0]["data"]["answer"] == ""

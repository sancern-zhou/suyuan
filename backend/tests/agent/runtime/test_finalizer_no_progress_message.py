"""无进展熔断的 finalizer 只负责兜底：正常收尾由 runtime 强制模型总结。"""

import asyncio

from app.agent.runtime.event_bus import RuntimeEventBus
from app.agent.runtime.finalizer import Finalizer
from app.agent.runtime.types import RunState


def _state(**overrides) -> RunState:
    state = RunState(session_id="s", user_query="q", mode="expert")
    state.assistant_message_written = True
    for key, value in overrides.items():
        setattr(state, key, value)
    return state


def _run(state: RunState) -> list[dict]:
    finalizer = Finalizer(writer=None, event_bus=RuntimeEventBus())

    async def run() -> list[dict]:
        return [event async for event in finalizer.no_progress(state)]

    return asyncio.run(run())


def test_no_progress_emits_fallback_and_incomplete_reason():
    state = _state()

    events = _run(state)

    assert "已停止继续调用工具" in state.response_text
    assert "无成功的工具调用" not in state.response_text
    assert events[-1]["type"] == "complete"
    assert events[-1]["data"]["reason"] == "no_progress_detected"

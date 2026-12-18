"""停摆/步数耗尽统一走「停用工具 + 强制模型文本收尾」，固定文案仅作最后兜底。"""

import pytest

from app.agent.runtime.agent_runtime import AgentRuntime, AgentRuntimeConfig
from app.agent.runtime.types import RunState


class FakeSession:
    def __init__(self) -> None:
        self.messages = []

    def add_user_message(self, content):
        self.messages.append(("user", content))

    def add_assistant_response(self, content):
        self.messages.append(("response", content))

    def add_assistant_message(self, content, **_kwargs):
        self.messages.append(("assistant", content))

    def get_messages_for_llm(self):
        return []


class FakeMemory:
    def __init__(self) -> None:
        self.session_id = "session-tool-less-summary"
        self.session = FakeSession()

    def add_iteration(self, **_kwargs):
        return None


class FakeContextBuilder:
    first_turn_evidence = False

    async def build_for_thought_action(self, **_kwargs):
        return {
            "system_prompt": "system",
            "user_conversation": "对比禹州城区站点周边乡镇数据",
            "tokens": {},
        }

    def apply_model_budget(self, *_args, **_kwargs):
        return None


class FakePlanner:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    async def think_and_action(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.result


async def _no_events(state, **_kwargs):
    if False:
        yield None


async def _no_close_steering(state):
    return []


def _runtime(planner, **config_overrides) -> AgentRuntime:
    runtime = AgentRuntime(
        AgentRuntimeConfig(
            memory_manager=FakeMemory(),
            planner=planner,
            tool_executor=object(),
            context_builder=FakeContextBuilder(),
            **config_overrides,
        )
    )
    runtime._raise_if_cancelled = lambda: None
    runtime._apply_steering_inputs = _no_events
    runtime._apply_view_receipts = _no_events
    runtime._close_steering = _no_close_steering
    return runtime


def _answer_result(answer: str) -> dict:
    return {
        "thought": "需要收尾",
        "action": {"type": "PLAIN_TEXT_REPLY", "answer": answer},
    }


@pytest.mark.asyncio
async def test_tool_less_summary_completes_with_model_text():
    planner = FakePlanner(_answer_result("城区站点小时数据止于 2026-11-19，目标窗口无数据。"))
    runtime = _runtime(planner)
    state = RunState(session_id="s", user_query="对比城区周边乡镇数据", mode="expert")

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
    assert "连续多轮空结果" in planner.calls[0]["user_conversation"]


@pytest.mark.asyncio
async def test_tool_less_summary_empty_returns_without_completion():
    planner = FakePlanner(
        {"thought": "", "action": {"type": "PLAIN_TEXT_REPLY", "answer": ""}}
    )
    runtime = _runtime(planner)
    state = RunState(session_id="s", user_query="q", mode="expert")

    events = [
        event
        async for event in runtime._finalize_with_tool_less_summary(state, reason="测试")
    ]

    assert state.task_completed is False
    assert events == []
    assert state.response_text == ""


@pytest.mark.asyncio
async def test_tool_less_summary_planner_failure_returns_without_completion():
    planner = FakePlanner(error=RuntimeError("gateway down"))
    runtime = _runtime(planner)
    state = RunState(session_id="s", user_query="q", mode="expert")

    events = [
        event
        async for event in runtime._finalize_with_tool_less_summary(state, reason="测试")
    ]

    assert state.task_completed is False
    assert events == []
    assert state.response_text == ""


@pytest.mark.asyncio
async def test_no_progress_breaker_summarizes_without_tools_instead_of_fixed_text():
    calls = 0

    async def stalled(state):
        nonlocal calls
        calls += 1
        if False:
            yield None

    planner = FakePlanner(_answer_result("已取得的数据显示目标站点无有效小时值。"))
    runtime = _runtime(planner)
    runtime._run_iteration = stalled
    state = RunState(session_id="s", user_query="run", mode="expert")

    events = [event async for event in runtime._run(state, None)]

    assert calls == 9  # NO_PROGRESS_ITERATION_LIMIT(8) + 提醒放行 1 轮
    assert len(planner.calls) == 1
    assert planner.calls[0]["tools"] == []
    assert state.task_completed is True
    assert "目标站点无有效小时值" in state.response_text
    assert events[-1]["type"] == "complete"
    assert events[-1]["data"].get("status") != "incomplete"


@pytest.mark.asyncio
async def test_no_progress_breaker_falls_back_when_summary_empty():
    async def stalled(state):
        if False:
            yield None

    planner = FakePlanner(
        {"thought": "", "action": {"type": "PLAIN_TEXT_REPLY", "answer": ""}}
    )
    runtime = _runtime(planner)
    runtime._run_iteration = stalled
    state = RunState(session_id="s", user_query="run", mode="expert")

    events = [event async for event in runtime._run(state, None)]

    assert len(planner.calls) == 1
    assert planner.calls[0]["tools"] == []
    assert events[-1]["data"]["status"] == "incomplete"
    assert events[-1]["data"]["reason"] == "no_progress_detected"
    assert "已停止继续调用工具" in state.response_text


@pytest.mark.asyncio
async def test_step_limit_summarizes_without_tools_instead_of_fixed_text():
    async def iterating(state):
        state.progress_seq += 1  # 持续有进展，排除无进展熔断干扰
        if False:
            yield None

    planner = FakePlanner(_answer_result("已完成部分查询，以下为当前结论与缺口。"))
    runtime = _runtime(planner, max_iterations=2)
    runtime._run_iteration = iterating
    state = RunState(session_id="s", user_query="run", mode="expert")

    events = [event async for event in runtime._run(state, None)]

    assert len(planner.calls) == 1
    assert planner.calls[0]["tools"] == []
    assert "已达到本轮允许的最大步骤数" in planner.calls[0]["user_conversation"]
    assert state.task_completed is True
    assert "当前结论与缺口" in state.response_text
    assert events[-1]["type"] == "complete"
    assert events[-1]["data"].get("status") != "incomplete"


@pytest.mark.asyncio
async def test_step_limit_falls_back_when_summary_fails():
    async def iterating(state):
        state.progress_seq += 1
        if False:
            yield None

    planner = FakePlanner(error=RuntimeError("gateway down"))
    runtime = _runtime(planner, max_iterations=2)
    runtime._run_iteration = iterating
    state = RunState(session_id="s", user_query="run", mode="expert")

    events = [event async for event in runtime._run(state, None)]

    assert len(planner.calls) == 1
    assert events[-1]["data"]["status"] == "incomplete"
    assert events[-1]["data"]["reason"] == "max_iterations_reached"
    assert "已停止本轮分析" in state.response_text
    assert "分析任务较复杂" not in state.response_text

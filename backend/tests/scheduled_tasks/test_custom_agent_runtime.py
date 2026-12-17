from types import SimpleNamespace

import pytest

from app.agent import tool_adapter
from app.agent.prompts.prompt_builder import build_react_system_prompt
from app.agent.prompts.tool_registry import AGENT_HIDDEN_TOOL_NAMES
from app.agent.react_agent import create_react_agent
from app.agent.runtime.agent_runtime import (
    _round_progress,
    _round_tool_signatures,
    AgentRuntime,
    CustomAgentTerminalError,
)
from app.agent.runtime.types import RunState


class FakeTool:
    def __init__(self, name):
        self.name = name

    def is_available(self):
        return True

    def get_function_schema(self):
        return {"name": self.name, "description": self.name, "parameters": {"type": "object"}}


class FakeRegistry:
    def __init__(self):
        self.tools = [FakeTool("alpha"), FakeTool("beta"), FakeTool("gamma")]

    def get_all_tools(self):
        return [{"tool": tool} for tool in self.tools]


def test_custom_prompt_is_minimal_and_uses_no_business_role_prompt(monkeypatch):
    from app.agent.prompts.custom_prompt import build_custom_prompt
    from config.settings import settings

    # 共享平台段落受项目开关控制（声环境项目关闭空气质量过渡段），
    # 本用例验证的是共享默认装配，固定到默认项目。
    monkeypatch.setattr(settings, "project_id", "default")

    base = build_custom_prompt(["alpha"])
    prompt = build_react_system_prompt("custom", available_tools=["alpha"])

    assert "按用户任务执行" in base
    assert "只能调用运行时提供的工具" in base
    assert "空气质量" not in base
    assert "社交" not in base
    assert len(base) < 900
    # The minimal role still receives the common platform contracts.
    assert prompt.startswith(base.rstrip())
    assert "环境空气质量标准过渡实施阶段" in prompt


def test_custom_tool_schemas_are_exact_and_keep_user_order(monkeypatch):
    monkeypatch.setattr(tool_adapter, "global_tool_registry", FakeRegistry())

    schemas = tool_adapter.get_tool_schemas(
        mode="custom",
        allowed_tool_names=["gamma", "alpha"],
    )

    assert [schema["name"] for schema in schemas] == ["gamma", "alpha"]


def test_custom_tool_schemas_exclude_agent_hidden_tools(monkeypatch):
    hidden_tool = next(iter(AGENT_HIDDEN_TOOL_NAMES))
    registry = FakeRegistry()
    registry.tools.append(FakeTool(hidden_tool))
    monkeypatch.setattr(tool_adapter, "global_tool_registry", registry)

    schemas = tool_adapter.get_tool_schemas(
        mode="custom",
        allowed_tool_names=[hidden_tool, "alpha"],
    )

    assert [schema["name"] for schema in schemas] == ["alpha"]


def test_react_agent_factory_accepts_an_explicit_registry(monkeypatch):
    explicit_registry = {"alpha": lambda: None}

    class FakeAgent:
        def __init__(self, tool_registry, **kwargs):
            self.tool_registry = tool_registry
            self.kwargs = kwargs

    monkeypatch.setattr("app.agent.react_agent.ReActAgent", FakeAgent)

    agent = create_react_agent(tool_registry=explicit_registry, enable_memory=False)

    assert agent.tool_registry is explicit_registry
    assert agent.kwargs["enable_memory"] is False


def test_missing_tool_rule_stays_custom_only():
    """工具不存在/不可用的终止规则仍为 custom 专属，其他模式回传自纠。"""
    state = RunState(session_id="s", user_query="q", mode="assistant")
    records = [{
        "tool_name": "alpha",
        "tool_input": {},
        "result": {"success": False, "error": "工具不存在: alpha"},
    }]

    AgentRuntime._enforce_custom_tool_terminal_rules(state, {}, records)


def test_loop_block_termination_applies_to_all_modes():
    """同签名连续两次 loop-block 对普通对话模式同样强制终止。"""
    state = RunState(session_id="s", user_query="q", mode="assistant")
    action = {"type": "TOOL_CALL", "tool": "alpha", "args": {"value": 1}}
    records = [{
        "tool_name": "alpha",
        "tool_input": {"value": 1},
        "result": {"loop_guard": True, "severity": "block"},
    }]

    AgentRuntime._enforce_custom_tool_terminal_rules(state, action, records)
    with pytest.raises(CustomAgentTerminalError, match="工具循环已终止"):
        AgentRuntime._enforce_custom_tool_terminal_rules(state, action, records)


def test_missing_tool_rule_stays_custom_only():
    """工具不存在/不可用的终止规则仍为 custom 专属，其他模式回传自纠。"""
    state = RunState(session_id="s", user_query="q", mode="assistant")
    records = [{
        "tool_name": "alpha",
        "tool_input": {},
        "result": {"success": False, "error": "工具不存在: alpha"},
    }]

    AgentRuntime._enforce_custom_tool_terminal_rules(state, {}, records)


def test_custom_runtime_stops_if_a_selected_tool_becomes_unavailable():
    state = RunState(session_id="s", user_query="run", mode="custom")
    records = [{
        "tool_name": "alpha",
        "tool_input": {},
        "result": {"success": False, "error": "工具不可用: alpha"},
    }]

    with pytest.raises(CustomAgentTerminalError, match="工具状态已变化"):
        AgentRuntime._enforce_custom_tool_terminal_rules(state, {}, records)


def test_custom_runtime_allows_first_missing_tool_call_for_self_correction():
    state = RunState(session_id="s", user_query="run", mode="custom")
    records = [{
        "tool_name": "read",
        "tool_input": {"path": "backend/backend_data_registry/x/manifest.json"},
        "result": {
            "success": False,
            "error": "工具不存在: read",
            "available_tools": ["read_file", "execute_python"],
        },
    }]

    AgentRuntime._enforce_custom_tool_terminal_rules(state, {}, records)

    assert state.last_missing_tool_signature is not None


def test_custom_runtime_terminates_on_repeated_identical_missing_tool_call():
    state = RunState(session_id="s", user_query="run", mode="custom")
    records = [{
        "tool_name": "read",
        "tool_input": {"path": "backend/x/manifest.json"},
        "result": {"success": False, "error": "工具不存在: read"},
    }]

    AgentRuntime._enforce_custom_tool_terminal_rules(state, {}, records)
    with pytest.raises(CustomAgentTerminalError, match="工具不存在且重复调用"):
        AgentRuntime._enforce_custom_tool_terminal_rules(state, {}, records)


@pytest.mark.parametrize("message", [
    "HTTP 400 Bad Request",
    "status code: 400 invalid request",
    "Error code: 400 - invalid tool schema",
    "HTTP 401 Unauthorized",
    "HTTP 403 Forbidden",
])
def test_deterministic_model_errors_are_recognized(message):
    assert AgentRuntime._is_deterministic_model_error(RuntimeError(message)) is True


@pytest.mark.parametrize("message", [
    "已达到 Token Plan 用量上限：请升级 Token Plan 套餐或购买积分补充用量。 (2056)",
    "insufficient_quota: billing limit reached",
    "HTTP 402 Payment Required",
])
def test_exhausted_quota_errors_are_terminal(message):
    assert AgentRuntime._is_terminal_quota_error(RuntimeError(message)) is True


@pytest.mark.asyncio
async def test_ppt_runtime_stops_immediately_when_token_plan_is_exhausted():
    calls = 0

    class FakeFinalizer:
        async def fatal_error(self, state, error):
            yield {"type": "fatal_error", "data": {"error": str(error)}}

    async def no_events(state):
        if False:
            yield None

    async def close_steering(state):
        return None

    async def failing_iteration(state):
        nonlocal calls
        calls += 1
        raise RuntimeError("Error code: 429 - 已达到 Token Plan 用量上限")
        yield

    runtime = object.__new__(AgentRuntime)
    runtime.config = SimpleNamespace(agent_logger=None, max_iterations=80, is_interruption=False, runtime_metadata={})
    # 共享层 _run 读 context_builder.first_turn_evidence 决定是否首轮预取证据包；本替身不预取。
    runtime.context_builder = SimpleNamespace(first_turn_evidence=False)
    runtime.planner = SimpleNamespace(is_interruption=False)
    runtime.writer = SimpleNamespace(load_initial_history_if_needed=lambda messages: None)
    runtime.events = SimpleNamespace(
        start=lambda state: {"type": "start"},
        error=lambda state, error: {"type": "error", "data": {"error": str(error)}},
    )
    runtime.finalizer = FakeFinalizer()
    runtime._raise_if_cancelled = lambda: None
    runtime._ensure_user_message_written = lambda state: None
    runtime._close_steering = close_steering
    runtime._apply_steering_inputs = no_events
    runtime._run_iteration = failing_iteration
    state = RunState(session_id="s", user_query="run", mode="ppt")

    events = [event async for event in runtime._run(state, None)]

    assert calls == 1
    assert events[-1]["type"] == "fatal_error"
    assert "额度" in events[-1]["data"]["error"]


@pytest.mark.asyncio
async def test_ppt_runtime_breaks_after_two_deterministic_model_failures():
    calls = 0

    class FakeFinalizer:
        async def fatal_error(self, state, error):
            yield {"type": "fatal_error", "data": {"error": str(error)}}

    async def no_events(state):
        if False:
            yield None

    async def close_steering(state):
        return None

    async def failing_iteration(state):
        nonlocal calls
        calls += 1
        raise RuntimeError("HTTP 400 Bad Request")
        yield

    runtime = object.__new__(AgentRuntime)
    runtime.config = SimpleNamespace(agent_logger=None, max_iterations=80, is_interruption=False, runtime_metadata={})
    # 共享层 _run 读 context_builder.first_turn_evidence 决定是否首轮预取证据包；本替身不预取。
    runtime.context_builder = SimpleNamespace(first_turn_evidence=False)
    runtime.planner = SimpleNamespace(is_interruption=False)
    runtime.writer = SimpleNamespace(load_initial_history_if_needed=lambda messages: None)
    runtime.events = SimpleNamespace(
        start=lambda state: {"type": "start"},
        error=lambda state, error: {"type": "error", "data": {"error": str(error)}},
    )
    runtime.finalizer = FakeFinalizer()
    runtime._raise_if_cancelled = lambda: None
    runtime._ensure_user_message_written = lambda state: None
    runtime._close_steering = close_steering
    runtime._apply_steering_inputs = no_events
    runtime._run_iteration = failing_iteration
    state = RunState(session_id="s", user_query="run", mode="ppt")

    events = [event async for event in runtime._run(state, None)]

    assert calls == 2
    assert events[-1]["type"] == "fatal_error"
    assert "已熔断" in events[-1]["data"]["error"]


@pytest.mark.asyncio
async def test_custom_iteration_limit_emits_fatal_failure_not_continue_prompt():
    class FakeFinalizer:
        async def fatal_error(self, state, error):
            yield {"type": "fatal_error", "data": {"error": str(error)}}

        async def timeout(self, state):
            yield {"type": "complete", "data": {"answer": "是否继续？"}}

    async def no_events(state):
        if False:
            yield None

    runtime = object.__new__(AgentRuntime)
    runtime.config = SimpleNamespace(agent_logger=None, max_iterations=1, is_interruption=False, runtime_metadata={})
    # 共享层 _run 读 context_builder.first_turn_evidence 决定是否首轮预取证据包；本替身不预取。
    runtime.context_builder = SimpleNamespace(first_turn_evidence=False)
    runtime.planner = SimpleNamespace(is_interruption=False)
    runtime.writer = SimpleNamespace(load_initial_history_if_needed=lambda messages: None)
    runtime.events = SimpleNamespace(start=lambda state: {"type": "start"})
    runtime.finalizer = FakeFinalizer()
    runtime._raise_if_cancelled = lambda: None
    runtime._ensure_user_message_written = lambda state: None
    runtime._apply_steering_inputs = no_events
    runtime._run_iteration = no_events
    state = RunState(session_id="s", user_query="run", mode="custom")

    events = [event async for event in runtime._run(state, None)]

    assert events[-1]["type"] == "fatal_error"
    assert "未形成成功或失败终态" in events[-1]["data"]["error"]


@pytest.mark.asyncio
async def test_custom_runtime_breaks_after_two_deterministic_model_failures():
    calls = 0

    class FakeFinalizer:
        async def fatal_error(self, state, error):
            yield {"type": "fatal_error", "data": {"error": str(error)}}

    async def no_events(state):
        if False:
            yield None

    async def failing_iteration(state):
        nonlocal calls
        calls += 1
        raise RuntimeError("Error code: 400 - invalid request body")
        yield

    runtime = object.__new__(AgentRuntime)
    runtime.config = SimpleNamespace(agent_logger=None, max_iterations=120, is_interruption=False, runtime_metadata={})
    # 共享层 _run 读 context_builder.first_turn_evidence 决定是否首轮预取证据包；本替身不预取。
    runtime.context_builder = SimpleNamespace(first_turn_evidence=False)
    runtime.planner = SimpleNamespace(is_interruption=False)
    runtime.writer = SimpleNamespace(load_initial_history_if_needed=lambda messages: None)
    runtime.events = SimpleNamespace(
        start=lambda state: {"type": "start"},
        error=lambda state, error: {"type": "error", "data": {"error": str(error)}},
    )
    runtime.finalizer = FakeFinalizer()
    runtime._raise_if_cancelled = lambda: None
    runtime._ensure_user_message_written = lambda state: None
    runtime._apply_steering_inputs = no_events
    runtime._run_iteration = failing_iteration
    state = RunState(session_id="s", user_query="run", mode="custom")

    events = [event async for event in runtime._run(state, None)]

    assert calls == 2
    assert events[-1]["type"] == "fatal_error"
    assert "已熔断" in events[-1]["data"]["error"]


# --------------------------------------------------------------------- #
# 纯重复轮进度判定（重复成功调用型空转的兜底）
# --------------------------------------------------------------------- #

def _tool_record(tool="alpha", args=None, success=True):
    return {
        "tool_name": tool,
        "tool_input": args or {"value": 1},
        "result": {"success": success},
    }


def test_round_progress_new_call_counts():
    progress, baseline = _round_progress([_tool_record()], None)
    assert progress is True
    assert baseline is not None


def test_round_progress_identical_round_does_not_count_even_on_success():
    _, baseline = _round_progress([_tool_record()], None)
    progress, kept = _round_progress([_tool_record()], baseline)
    assert progress is False  # 重复成功调用：无新信息，交给无进展熔断
    assert kept == baseline


def test_round_progress_new_signature_counts_again():
    _, baseline = _round_progress([_tool_record()], None)
    progress, baseline = _round_progress(
        [_tool_record(), _tool_record(args={"value": 2})], baseline
    )
    assert progress is True  # 出现新调用（参数不同）即算进展


def test_round_progress_failed_results_never_count():
    progress, _ = _round_progress([_tool_record(success=False)], None)
    assert progress is False


def test_round_progress_empty_result_does_not_count_after_arguments_change():
    first = _tool_record(args={"city": "A"})
    first["result"]["status"] = "empty"
    progress, baseline = _round_progress([first], None)
    assert progress is False

    second = _tool_record(args={"city": "B"})
    second["result"]["status"] = "empty"
    progress, _ = _round_progress([second], baseline)
    assert progress is False


def test_round_progress_empty_records_keep_baseline():
    _, baseline = _round_progress([_tool_record()], None)
    progress, kept = _round_progress([], baseline)
    assert progress is False  # 空 records（压缩轮等）无进展
    assert kept == baseline   # 但基准不变，后续同签名轮仍判纯重复


def test_round_tool_signatures_ignores_key_order():
    a = [{"tool_name": "alpha", "tool_input": {"x": 1, "y": 2}}]
    b = [{"tool_name": "alpha", "tool_input": {"y": 2, "x": 1}}]
    assert _round_tool_signatures(a) == _round_tool_signatures(b)

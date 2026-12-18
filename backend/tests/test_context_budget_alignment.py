from types import SimpleNamespace

import pytest

from app.agent.context.context_builder import SimplifiedContextBuilder
from app.utils.token_budget import estimate_final_request_input_tokens


@pytest.mark.asyncio
async def test_build_context_counts_tool_schema_tokens_in_total_and_fixed_budget():
    builder = object.__new__(SimplifiedContextBuilder)
    builder.max_context_tokens = 100
    builder.compression_threshold = 0.8
    builder.current_mode = "assistant"
    builder.last_context_layers = []
    builder.last_system_prompt_blocks = []
    builder._last_fixed_context_tokens = 0
    builder.selected_skill_context = None
    builder.page_context = None
    builder.work_item = None
    builder.current_turn_resource_context = None
    builder._apply_mode_context_policy = lambda mode: None

    async def maybe_graph(*args, **kwargs):
        return None

    builder._maybe_build_graph_entry_context = maybe_graph
    builder._build_system_prompt = lambda: "system prompt"
    builder._build_user_conversation = lambda **kwargs: "user prompt"
    builder._estimate_messages_tokens = lambda history: 100
    builder._append_message_layer_metadata = lambda history: None
    captured = {}

    async def compress(history, *, fixed_tokens, **kwargs):
        captured["fixed_tokens"] = fixed_tokens
        return history

    builder._compress_and_persist_history = compress

    result = await builder.build_for_thought_action(
        query="question",
        iteration=1,
        conversation_history=[{"role": "user", "content": "history"}],
        mode="assistant",
        tool_schema_tokens=300,
    )

    assert result["tokens"]["tools"] == 300
    assert result["tokens"]["total_with_tools"] == result["tokens"]["total"] + 300
    assert captured["fixed_tokens"] == (
        result["tokens"]["system"] + result["tokens"]["user"] + 300
    )
    assert builder._last_fixed_context_tokens == captured["fixed_tokens"]


@pytest.mark.asyncio
async def test_force_compact_history_uses_fixed_tokens_and_checks_remaining_budget():
    builder = object.__new__(SimplifiedContextBuilder)
    builder.max_context_tokens = 1000
    builder.compression_threshold = 0.8
    builder._last_fixed_context_tokens = 700
    builder.memory = SimpleNamespace(
        session=SimpleNamespace(
            get_messages_for_llm=lambda: [{"role": "user", "content": "x" * 200}]
        )
    )
    builder._estimate_messages_tokens = lambda messages: sum(
        len(str(message.get("content") or "")) for message in messages
    )
    captured = {}

    async def compress(history, *, force_reason, fixed_tokens=None):
        captured["fixed_tokens"] = fixed_tokens
        return [{"role": "user", "content": "y" * 50}]

    builder._compress_and_persist_history = compress

    assert await builder.force_compact_history() is True
    assert captured["fixed_tokens"] == 700

    builder._last_fixed_context_tokens = 760
    assert await builder.force_compact_history() is False


def test_planner_tool_schema_estimate_matches_hard_budget_estimator():
    from app.agent.runtime.agent_runtime import AgentRuntime

    runtime = object.__new__(AgentRuntime)
    runtime.config = SimpleNamespace(llm_provider="openai", llm_model="test-model")
    schemas = [{
        "name": "execute_python",
        "description": "run python",
        "parameters": {"type": "object", "properties": {"code": {"type": "string"}}},
    }]

    assert runtime._estimate_planner_tool_schema_tokens(schemas) == (
        estimate_final_request_input_tokens(
            messages=[],
            tools=schemas,
            provider="openai",
            model="test-model",
            system="",
        )
    )
    assert runtime._estimate_planner_tool_schema_tokens([]) == 0


@pytest.mark.asyncio
async def test_runtime_build_context_passes_tool_schema_tokens_to_builder():
    from app.agent.runtime.agent_runtime import AgentRuntime

    runtime = object.__new__(AgentRuntime)
    runtime.config = SimpleNamespace(
        llm_provider="openai",
        llm_model="test-model",
        is_interruption=False,
    )
    runtime.memory = SimpleNamespace(
        session=SimpleNamespace(get_messages_for_llm=lambda: []),
    )
    runtime.transcript_repairer = SimpleNamespace(repair=lambda history: history)
    captured = {}

    class BuilderSpy:
        def apply_model_budget(self, *args, **kwargs):
            return None

        async def build_for_thought_action(self, **kwargs):
            captured.update(kwargs)
            return {"tokens": {}, "system_prompt": "s", "user_conversation": "u"}

    runtime.context_builder = BuilderSpy()
    schemas = [{
        "name": "execute_python",
        "description": "run python",
        "parameters": {"type": "object", "properties": {"code": {"type": "string"}}},
    }]
    state = SimpleNamespace(
        last_observation=None,
        iteration=1,
        user_query="question",
        mode="assistant",
    )

    await AgentRuntime._build_context(runtime, state, tool_schemas=schemas)

    expected = AgentRuntime._estimate_planner_tool_schema_tokens(runtime, schemas)
    assert expected > 0
    assert captured["tool_schema_tokens"] == expected

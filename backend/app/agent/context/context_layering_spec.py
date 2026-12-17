import asyncio
from unittest.mock import Mock, patch

import pytest

from app.agent.context.context_builder import (
    MESSAGE_CONTEXT_LAYER_ORDER,
    SYSTEM_CACHE_CHECKPOINT_KEY,
    SYSTEM_CONTEXT_LAYER_ORDER,
    SimplifiedContextBuilder,
)
from app.agent.context.context_diagnostics import ContextDiagnostics
from app.agent.memory.context_compressor import ContextCompressor


def _layer_position(prompt: str, name: str) -> int:
    return prompt.index(f'<context_layer name="{name}"')


def test_system_context_uses_one_explicit_precedence_order():
    builder = SimplifiedContextBuilder(Mock(), Mock(), {})
    builder.current_mode = "assistant"
    builder.selected_skill_context = "skill-marker"
    builder.fixed_policy_context = "policy-marker"
    builder.acceptance_context = "acceptance-marker"
    builder.session_resource_context = "resource-marker"
    builder.memory_context = "memory-marker"

    with patch(
        "app.agent.prompts.prompt_builder.build_react_system_prompt",
        return_value="mode-marker",
    ) as build_mode_prompt:
        prompt = builder._build_system_prompt()

    # 空层（knowledge_evidence/graph_entry 未填充）不渲染；对实际渲染的层断言
    # 固定优先级顺序
    present_layers = [
        name for name in SYSTEM_CONTEXT_LAYER_ORDER
        if f'<context_layer name="{name}"' in prompt
    ]
    assert present_layers
    assert [_layer_position(prompt, name) for name in present_layers] == sorted(
        _layer_position(prompt, name) for name in present_layers
    )
    for marker in (
        "mode-marker",
        "policy-marker",
        "acceptance-marker",
        "resource-marker",
        "memory-marker",
    ):
        assert prompt.count(marker) == 1
    assert "skill-marker" not in prompt

    kwargs = build_mode_prompt.call_args.kwargs
    assert "memory_context" not in kwargs
    assert kwargs["board_context"] is None
    # 助手不保留人格与个人档案：不向提示词构建器传用户偏好，也不传档案上下文
    assert kwargs["user_preferences"] is None
    assert "user_context" not in kwargs
    assert [item["name"] for item in builder.last_context_layers] == present_layers


def test_system_prompt_blocks_cache_static_prefix_before_dynamic_layers():
    builder = SimplifiedContextBuilder(Mock(), Mock(), {})
    builder.current_mode = "assistant"
    builder.selected_skill_context = "skill-marker"
    builder.fixed_policy_context = "policy-marker"
    builder.session_resource_context = "resource-marker"
    builder.memory_context = "memory-marker"

    with patch(
        "app.agent.prompts.prompt_builder.build_react_system_prompt",
        return_value="mode-marker",
    ):
        prompt = builder._build_system_prompt()

    blocks = builder.last_system_prompt_blocks
    checkpoint_blocks = [
        block for block in blocks if block.get(SYSTEM_CACHE_CHECKPOINT_KEY)
    ]
    assert len(checkpoint_blocks) == 1
    assert "mode-marker" in checkpoint_blocks[0]["text"]
    assert "skill-marker" not in prompt
    assert "policy-marker" not in checkpoint_blocks[0]["text"]
    assert "resource-marker" not in checkpoint_blocks[0]["text"]
    assert "memory-marker" not in checkpoint_blocks[0]["text"]
    assert _layer_position(prompt, "mode_policy") < _layer_position(
        prompt, "long_term_memory"
    )


def test_turn_scoped_skill_and_runtime_metadata_live_in_current_turn_message():
    builder = SimplifiedContextBuilder(Mock(), Mock(), {})
    builder.current_mode = "assistant"
    builder.selected_skill_context = "skill-marker"

    with patch(
        "app.agent.prompts.prompt_builder.build_react_system_prompt",
        return_value="mode-marker",
    ):
        system_prompt = builder._build_system_prompt()
        first_turn = builder._build_user_conversation(
            query="分析数据",
            iteration=1,
            latest_observation="",
            conversation_history=[
                {"type": "user", "role": "user", "content": "更早的轮次"},
            ],
        )
        later_iteration = builder._build_user_conversation(
            query="分析数据",
            iteration=3,
            latest_observation="",
            conversation_history=[
                {"type": "user", "role": "user", "content": "分析数据"},
            ],
        )

    assert system_prompt.count("skill-marker") == 0
    assert "<selected_skill>" in first_turn
    assert first_turn.count("skill-marker") == 1
    assert "<runtime_metadata>" in first_turn
    assert "系统参考时间" in first_turn
    assert "系统参考时间" not in later_iteration
    assert "<selected_skill>" not in later_iteration


def test_board_state_is_only_in_the_session_resources_layer():
    builder = SimplifiedContextBuilder(Mock(), Mock(), {})
    builder.current_mode = "board"
    builder.board_context = {"current_xml": "board-state-marker"}

    with patch(
        "app.agent.prompts.prompt_builder.build_react_system_prompt",
        return_value="mode-marker",
    ) as build_mode_prompt:
        prompt = builder._build_system_prompt()

    assert prompt.count("board-state-marker") == 1
    assert _layer_position(prompt, "mode_policy") < _layer_position(prompt, "session_resources")
    assert build_mode_prompt.call_args.kwargs["board_context"] is None


def test_assistant_never_injects_a_user_profile_layer():
    """用户档案链路已移除：即使上游误设，也不会进入上下文。"""
    builder = SimplifiedContextBuilder(Mock(), Mock(), {})
    builder.current_mode = "assistant"
    builder.memory_context = "memory-marker"

    with patch(
        "app.agent.prompts.prompt_builder.build_react_system_prompt",
        return_value="mode-marker",
    ) as build_mode_prompt:
        prompt = builder._build_system_prompt()

    assert "<user_profile>" not in prompt
    assert prompt.count("memory-marker") == 1
    assert _layer_position(prompt, "mode_policy") < _layer_position(prompt, "long_term_memory")
    assert "memory_context" not in build_mode_prompt.call_args.kwargs
    assert "user_context" not in build_mode_prompt.call_args.kwargs
    assert not hasattr(builder, "user_context")


def test_exam_mode_has_no_user_profile_layer():
    builder = SimplifiedContextBuilder(Mock(), Mock(), {})
    builder.current_mode = "enforcement_exam"
    builder.memory_context = "memory-marker"

    with patch(
        "app.agent.prompts.prompt_builder.build_react_system_prompt",
        return_value="mode-marker",
    ):
        prompt = builder._build_system_prompt()

    assert "<user_profile>" not in prompt
    assert prompt.count("memory-marker") == 1


@pytest.mark.parametrize("mode", [
    "assistant",
    "ppt",
    "expert",
    "query",
    "report",
    "assistant",
    "board",
    "ops",
    "graph",
    "custom",
    "memory_consolidator",
    "deliberation_meteorology",
    "deliberation_monitoring",
    "deliberation_chemistry",
    "deliberation_reviewer",
])
def test_long_term_memory_uses_the_same_layer_in_every_mode(mode):
    builder = SimplifiedContextBuilder(Mock(), Mock(), {})
    builder.current_mode = mode
    builder.memory_context = "cross-mode-memory-marker"

    prompt = builder._build_system_prompt()

    assert prompt.count("cross-mode-memory-marker") == 1
    assert _layer_position(prompt, "mode_policy") < _layer_position(
        prompt, "long_term_memory"
    )


def test_compacted_history_places_summary_before_anchor_and_recent_messages():
    llm_client = Mock()
    llm_client.api_mode = "chat_completions"
    llm_client.anthropic_client = None

    # 压缩摘要现走 chat_anthropic 的结构化响应契约（content blocks + stop_reason）
    async def _chat_anthropic(**_kwargs):
        return {
            "content": [{"type": "text", "text": "<memory>summary-marker</memory>"}],
            "stop_reason": "end_turn",
            "model": "test-model",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }

    llm_client.chat_anthropic = _chat_anthropic
    compressor = ContextCompressor(llm_client)
    messages = []
    for index in range(6):
        messages.extend([
            {"type": "user", "role": "user", "content": f"user-{index} " + "背景说明。" * 60},
            {"type": "assistant", "role": "assistant", "content": f"assistant-{index} " + "阶段结论。" * 60},
        ])
    anchor = [{"type": "user", "role": "user", "content": "anchor-marker"}]

    result = asyncio.run(compressor._harness_compact(
        messages_to_compress=messages,
        protected_messages=[],
        anchor_messages=anchor,
        original_count=len(messages),
    ))

    assert result[0]["type"] == "compact_memory"
    assert "summary-marker" in result[0]["content"]
    assert result[1]["content"] == "anchor-marker"
    assert result[0]["metadata"]["ui_visibility"] == "hidden"
    assert result[0]["metadata"]["provider_visibility"] == "visible"


def test_fallback_compaction_boundary_precedes_preserved_history():
    """回退不再丢消息也不重排：边界提示在前，原历史（含锚点）原样在后。"""
    compressor = ContextCompressor(Mock())
    messages = [
        {"type": "user", "role": "user", "content": ContextCompressor.ANCHOR_PREFIX + "anchor-marker"},
        *({"type": "user", "role": "user", "content": f"user-{index}"} for index in range(8)),
    ]

    result = compressor._fallback_compact(
        messages=messages,
        original_count=len(messages),
        error=RuntimeError("forced"),
    )

    assert result[0]["type"] == "system"
    assert result[0]["metadata"]["compression_type"] == "fallback"
    assert result[0]["metadata"]["history_preserved"] is True
    assert result[1:] == messages


def test_context_diagnostics_reports_layer_metadata_without_bodies():
    layers = [{"name": "platform_policy", "priority": 1, "chars": 120, "tokens": 30}]
    report = ContextDiagnostics().build_report(
        mode="assistant",
        iteration=1,
        context_tokens={"total": 10},
        tool_schemas=[],
        conversation_history=[],
        context_layers=layers,
    )

    assert report["context_layers"] == layers


def test_context_result_reports_summary_then_recent_messages_then_current_turn():
    builder = SimplifiedContextBuilder(Mock(), Mock(), {})
    history = [
        {
            "type": "compact_memory",
            "role": "user",
            "content": "summary",
            "metadata": {"compact_memory": True},
        },
        {"type": "assistant", "role": "assistant", "content": "recent"},
    ]

    with patch(
        "app.agent.prompts.prompt_builder.build_react_system_prompt",
        return_value="mode-marker",
    ):
        result = asyncio.run(builder.build_for_thought_action(
            query="current",
            iteration=1,
            conversation_history=history,
            mode="assistant",
        ))

    message_layers = [
        item for item in result["context_layers"] if item["scope"] == "messages"
    ]
    assert [item["name"] for item in message_layers] == list(MESSAGE_CONTEXT_LAYER_ORDER)
    assert all(item["active"] for item in message_layers)


def test_first_planner_turn_keeps_query_and_current_turn_attachment_facts():
    builder = SimplifiedContextBuilder(Mock(), Mock(), {})
    builder.current_turn_resource_context = (
        "1. index (1).html\n"
        "   资源 ID: html-resource\n"
        "   类型: text/html\n"
        "   路径: backend_data_registry/uploads/index.html"
    )

    with patch(
        "app.agent.prompts.prompt_builder.build_react_system_prompt",
        return_value="mode-marker",
    ):
        result = asyncio.run(builder.build_for_thought_action(
            query="阅读",
            iteration=1,
            conversation_history=[
                {"type": "assistant", "role": "assistant", "content": "older turn"},
            ],
            mode="assistant",
        ))

    conversation = result["user_conversation"]
    assert "## 当前进行的任务\n阅读" in conversation
    assert "## 本轮用户附件" in conversation
    assert "index (1).html" in conversation
    assert "html-resource" in conversation


def test_later_planner_iterations_do_not_repeat_current_turn_attachment_facts():
    builder = SimplifiedContextBuilder(Mock(), Mock(), {})
    builder.current_turn_resource_context = "1. index (1).html"

    with patch(
        "app.agent.prompts.prompt_builder.build_react_system_prompt",
        return_value="mode-marker",
    ):
        result = asyncio.run(builder.build_for_thought_action(
            query="阅读",
            iteration=2,
            conversation_history=[
                {"type": "user", "role": "user", "content": "阅读"},
            ],
            mode="assistant",
        ))

    assert "本轮用户附件" not in result["user_conversation"]
    assert "index (1).html" not in result["user_conversation"]


def test_compact_floor_keeps_summary_and_anchor_pinned():
    builder = SimplifiedContextBuilder(Mock(), Mock(), {})
    # 硬下限带 max(1024, …) 钳制：预算需取真实量级（1024 以上）才能触发收缩
    builder.max_context_tokens = 8000
    builder.compression_threshold = 0.5
    builder._estimate_messages_tokens = lambda messages: sum(
        len(str(message.get("content") or "")) for message in messages
    )

    compact = {
        "type": "compact_memory",
        "role": "user",
        "content": ContextCompressor.COMPACT_MEMORY_PREFIX + "summary-marker",
    }
    anchor = {
        "role": "user",
        "content": ContextCompressor.ANCHOR_PREFIX + "original-task",
    }
    recent = [
        {"role": "user", "content": "x" * 700}
        for _ in range(8)
    ]

    trimmed = builder._enforce_compact_floor([compact, anchor] + recent)

    assert compact in trimmed
    assert anchor in trimmed
    assert len(trimmed) < 10
    assert builder._estimate_messages_tokens(trimmed) <= 4000

"""无步数上限模式的压缩收敛保障。

- `_enforce_compact_floor`：LLM 摘要后仍超阈值时确定性丢弃中段，保证收敛；
- `force_compact_history`：provider 溢出续跑路径的公开入口，返回是否实际缩减。
"""

from types import SimpleNamespace

import pytest

from app.agent.context.context_builder import SimplifiedContextBuilder


def _builder_with_estimate(estimate):
    builder = object.__new__(SimplifiedContextBuilder)
    builder.max_context_tokens = 100_000
    builder.compression_threshold = 0.8  # max_allowed = 80_000
    builder.memory = SimpleNamespace(session_id="s")
    builder._estimate_messages_tokens = estimate
    return builder


def test_compact_floor_returns_messages_unchanged_when_under_threshold():
    messages = [{"role": "user", "content": "hi"}]
    builder = _builder_with_estimate(lambda msgs: 10)

    assert builder._enforce_compact_floor(messages) is messages


def test_compact_floor_trims_middle_until_under_threshold():
    messages = [{"role": "user", "content": f"msg{i}"} for i in range(10)]
    # 模拟"摘要本身膨胀"：全量 100k 超限；保留首条 + 尾部 3 条以内才回到阈值下
    def estimate(msgs):
        if len(msgs) <= 4:
            return 50_000
        return 100_000

    builder = _builder_with_estimate(estimate)

    trimmed = builder._enforce_compact_floor(messages)

    assert trimmed[0] is messages[0]  # 首条（compact_memory/锚点）保留
    assert trimmed[-3:] == messages[-3:]  # 最近尾部保留
    assert len(trimmed) == 4


def test_compact_floor_stops_at_hard_floor_of_two_messages():
    messages = [{"role": "user", "content": f"msg{i}"} for i in range(10)]

    def estimate(msgs):
        return 100_000  # 永远超限：任何裁剪都救不回来

    builder = _builder_with_estimate(estimate)

    trimmed = builder._enforce_compact_floor(messages)

    # 硬下限 2 条：不再无限收缩，交由上层判定"无可压缩空间"
    assert len(trimmed) == 2
    assert trimmed[0] is messages[0]
    assert trimmed[-1] is messages[-1]


@pytest.mark.asyncio
async def test_force_compact_history_reports_whether_history_shrank(monkeypatch):
    builder = object.__new__(SimplifiedContextBuilder)
    original = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    builder.memory = SimpleNamespace(
        session_id="s",
        session=SimpleNamespace(get_messages_for_llm=lambda: list(original)),
    )

    async def compressing(history, *, force_reason):
        assert force_reason == "provider_context_overflow"
        return history[:1]

    builder._compress_and_persist_history = compressing
    assert await builder.force_compact_history() is True

    async def no_shrink(history, *, force_reason):
        return list(history)

    builder._compress_and_persist_history = no_shrink
    assert await builder.force_compact_history() is False

    builder.memory.session = SimpleNamespace(get_messages_for_llm=lambda: [])
    assert await builder.force_compact_history() is False


@pytest.mark.asyncio
async def test_force_compact_history_counts_content_shrink_with_same_message_count():
    """条数不变但内容显著缩短也算进展（避免误判“无法缩减”终止运行）。"""
    builder = object.__new__(SimplifiedContextBuilder)
    long_messages = [{"role": "user", "content": "x" * 4000}, {"role": "assistant", "content": "y" * 4000}]
    builder.memory = SimpleNamespace(
        session_id="s",
        session=SimpleNamespace(get_messages_for_llm=lambda: list(long_messages)),
    )

    async def compacted_shorter(history, *, force_reason):
        return [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}]

    builder._compress_and_persist_history = compacted_shorter
    assert await builder.force_compact_history() is True


def test_compact_floor_reserves_fixed_context_tokens():
    """固定上下文（系统/用户/工具）占用越大，历史可用预算越小。"""
    messages = [{"role": "user", "content": f"msg{i}"} for i in range(10)]

    def estimate(msgs):
        return len(msgs) * 9_000  # 每条 9k：8 条=72k，9 条=81k

    builder = _builder_with_estimate(estimate)
    # 历史预算 80k：收缩到 8 条；扣掉 20k 固定上下文后仅剩 60k → 收缩到 6 条
    assert len(builder._enforce_compact_floor(messages)) == 8
    assert len(builder._enforce_compact_floor(messages, fixed_tokens=20_000)) == 6


def test_apply_model_budget_clamps_to_global_window(monkeypatch):
    """模型窗口与全局窗口取较小者；压缩线比例沿用模型预算。"""
    from app.utils.token_budget import ModelBudget, token_budget_manager

    builder = object.__new__(SimplifiedContextBuilder)
    builder.max_context_tokens = 200_000
    builder.safety_buffer = 5_000
    builder.compression_threshold = 0.8

    monkeypatch.setattr(token_budget_manager, "max_context_tokens", 200_000)
    monkeypatch.setattr(
        "app.utils.token_budget.resolve_model_budget",
        lambda provider, model: ModelBudget(
            provider or "p", model or "m", context_window=128_000,
            input_limit=128_000, output_limit=8192, safety_margin=1280,
            compact_threshold=102_400,
        ),
    )
    builder.apply_model_budget("deepseek", "deepseek-v4-flash")
    assert builder.max_context_tokens == 128_000
    assert abs(builder.compression_threshold - 0.8) < 1e-9
    assert builder.safety_buffer == 1280

    monkeypatch.setattr(
        "app.utils.token_budget.resolve_model_budget",
        lambda provider, model: ModelBudget(
            provider or "p", model or "m", context_window=400_000,
            input_limit=400_000, output_limit=32768, safety_margin=4000,
            compact_threshold=320_000,
        ),
    )
    builder.apply_model_budget("openai", "gpt-5.6")
    assert builder.max_context_tokens == 200_000  # 全局窗口是部署上限


def test_context_budget_error_is_classified_as_overflow():
    from app.agent.runtime.agent_runtime import AgentRuntime
    from app.utils.token_budget import ContextBudgetExceeded

    error = ContextBudgetExceeded(
        available_input_tokens=1000,
        provider="deepseek",
        model="deepseek-v4",
        estimated_tokens=1200,
        input_limit=1000,
        context_window=128000,
        output_limit=8192,
        reserved_output_tokens=8192,
    )
    assert AgentRuntime._is_context_overflow_error(error) is True

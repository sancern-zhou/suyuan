import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.llm_service import LLMService, SYSTEM_CACHE_CHECKPOINT_KEY
from app.services import llm_failover
from config.settings import Settings
from app.utils.token_budget import (
    ContextBudgetExceeded,
    check_request_budget,
    estimate_final_request_input_tokens,
    resolve_model_budget,
)


def test_model_budget_explicit_profile_and_final_request_estimate(monkeypatch):
    from app.utils import token_budget
    monkeypatch.setattr(token_budget.settings, "llm_model_budgets", {
        "vendor/custom-model": {"context_window": 4096, "input_limit": 3000, "output_limit": 512},
    })
    budget = resolve_model_budget("vendor", "custom-model")
    assert (budget.context_window, budget.input_limit, budget.output_limit) == (4096, 3000, 512)
    messages = [{"role": "user", "content": "hello"}]
    assert estimate_final_request_input_tokens(messages, tools=[{"name": "f", "input_schema": {}}]) > 0
    with pytest.raises(ContextBudgetExceeded):
        check_request_budget([{"role": "user", "content": "x" * 40000}], provider="vendor", model="custom-model")


def test_mimo_default_base_url_uses_anthropic_endpoint():
    settings = Settings(_env_file=None)

    assert settings.mimo_base_url == "https://api.xiaomimimo.com/anthropic"


def test_agent_modes_use_the_normal_model_chains_without_multimodal_override(monkeypatch):
    monkeypatch.delenv("AGNES_BASE_URL", raising=False)
    monkeypatch.delenv("AGNES_MODEL", raising=False)
    monkeypatch.delenv("AGNES_API_MODE", raising=False)
    monkeypatch.delenv("LLM_MULTIMODAL_MODELS", raising=False)
    settings = Settings(_env_file=None)

    assert settings.agnes_base_url == "https://apihub.agnes-ai.com/v1"
    assert settings.agnes_model == "agnes-2.0-flash"
    assert settings.agnes_api_mode == "chat_completions"
    assert settings.llm_multimodal_models == ""


def test_add_cache_control_uses_explicit_system_checkpoint():
    service = object.__new__(LLMService)
    params = {
        "system": [
            {
                "type": "text",
                "text": "stable platform and mode",
                SYSTEM_CACHE_CHECKPOINT_KEY: True,
            },
            {"type": "text", "text": "dynamic session resources"},
        ],
        "messages": [{"role": "user", "content": "hi"}],
    }

    result = service._add_cache_control(params)

    assert SYSTEM_CACHE_CHECKPOINT_KEY not in str(result["system"])
    assert result["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in result["system"][1]


def test_anthropic_params_strip_system_checkpoint_when_cache_control_is_unsupported():
    service = object.__new__(LLMService)
    service.provider = "deepseek"
    service.model = "deepseek-test"

    params = service._build_anthropic_api_params(
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        max_tokens=1024,
        temperature=0.2,
        system=[
            {
                "type": "text",
                "text": "stable platform and mode",
                SYSTEM_CACHE_CHECKPOINT_KEY: True,
            },
            {"type": "text", "text": "dynamic session resources"},
        ],
    )

    assert SYSTEM_CACHE_CHECKPOINT_KEY not in str(params["system"])
    assert "cache_control" not in str(params["system"])


@pytest.mark.asyncio
async def test_chat_anthropic_calls_messages_create_once():
    service = object.__new__(LLMService)
    service.provider = "mimo"
    service.base_url = "https://mimo.example/anthropic"
    service.api_key = "test-key"
    service.model = "mimo-test"
    service._provider_state_lock = asyncio.Lock()
    service.anthropic_client = SimpleNamespace(
        messages=SimpleNamespace(
            create=AsyncMock(
                return_value=SimpleNamespace(
                    content=[],
                    model="mimo-test",
                    usage=SimpleNamespace(input_tokens=7, output_tokens=3),
                    stop_reason="end_turn",
                )
            )
        )
    )

    result = await service.chat_anthropic(
        messages=[{"role": "user", "content": "hello"}],
        tools=None,
        temperature=0.3,
        system="test system",
    )

    assert service.anthropic_client.messages.create.await_count == 1
    assert result["usage"]["input_tokens"] == 7
    assert result["usage"]["output_tokens"] == 3
    assert result["usage"]["context_window"] > 0


@pytest.mark.asyncio
async def test_chat_anthropic_rebuilds_params_for_fallback_candidate(monkeypatch):
    class ProviderError(Exception):
        status_code = 402

    first_create = AsyncMock(side_effect=ProviderError("billing failed"))
    second_create = AsyncMock(
        return_value=SimpleNamespace(
            content=[],
            model="deepseek-test",
            usage=SimpleNamespace(input_tokens=11, output_tokens=5),
            stop_reason="end_turn",
        )
    )

    service = object.__new__(LLMService)
    service.provider = "mimo"
    service.base_url = "https://mimo.example/anthropic"
    service.api_key = "test-key"
    service.model = "mimo-test"
    service._provider_state_lock = asyncio.Lock()
    service.anthropic_client = SimpleNamespace(messages=SimpleNamespace(create=first_create))

    def fake_load_provider_config():
        if service.provider == "deepseek":
            service.base_url = "https://deepseek.example/anthropic"
            service.api_key = "test-key"
            service.anthropic_client = SimpleNamespace(messages=SimpleNamespace(create=second_create))

    monkeypatch.setattr(LLMService, "_load_provider_config", lambda self: fake_load_provider_config())
    monkeypatch.setattr(llm_failover.settings, "llm_fallbacks", "deepseek/deepseek-test")
    monkeypatch.setattr(llm_failover.settings, "llm_failover_cooldown_seconds", 0)

    result = await service.chat_anthropic(
        messages=[
            {"role": "user", "content": "hello"},
            {"role": "system", "content": "[上下文已压缩]"},
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "internal"},
                    {"type": "text", "text": "visible"},
                ],
            },
        ],
        tools=None,
        temperature=0.3,
        system="test system",
    )

    assert result["model"] == "deepseek-test"
    assert first_create.await_count == 1
    assert second_create.await_count == 1

    first_params = first_create.await_args.kwargs
    second_params = second_create.await_args.kwargs

    assert first_params["model"] == "mimo-test"
    assert second_params["model"] == "deepseek-test"
    assert all(msg["role"] in {"user", "assistant"} for msg in second_params["messages"])
    assert all(msg["role"] != "system" for msg in second_params["messages"])
    assert second_params["extra_body"]["thinking"] == {"type": "disabled"}
    assert "cache_control" not in str(second_params)

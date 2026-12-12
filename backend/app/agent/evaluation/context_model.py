"""Context-suite adapter contract and explicit LLMService integration."""
from __future__ import annotations

import math
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal, Protocol


@dataclass(frozen=True, slots=True)
class ProviderUsage:
    """Provider counts, with cache reads and writes included in total input."""

    input_tokens: int | None
    output_tokens: int | None
    cache_read_input_tokens: int | None = None
    cache_creation_input_tokens: int | None = None

    def __post_init__(self) -> None:
        counts = (self.input_tokens, self.output_tokens, self.cache_read_input_tokens,
                  self.cache_creation_input_tokens)
        if any(n is not None and (type(n) is not int or n < 0) for n in counts):
            raise ValueError("Provider token counts must be nonnegative integers when reported")


@dataclass(frozen=True, slots=True)
class ModelReply:
    """Normalized text/tool_use blocks, with optional provider measurements."""

    content: list[dict]
    usage: ProviderUsage | None = None
    stop_reason: str = "end_turn"
    provider_requests: int | None = None
    response_model: str | None = None


class ContextModel(Protocol):
    """Async adapter. Set name to a versioned adapter/model ID for reproducibility.

    Messages use role/content with Anthropic-style tool_use and tool_result
    pairs. A tool schema is {name, description, parameters}. Adapt these for
    your provider. Use ProviderUsage only for provider-reported counts.
    """

    name: str

    async def complete(
        self, *, messages: list[dict], tools: list[dict],
        purpose: Literal["answer", "summary"], options: dict,
    ) -> ModelReply: ...


class ProviderRequestError(RuntimeError):
    def __init__(self, error_type: str, provider_requests: int):
        super().__init__(error_type)
        self.error_type = error_type
        self.provider_requests = provider_requests


class RequestBudgetExceeded(ProviderRequestError):
    def __init__(self, provider_requests: int):
        super().__init__(type(self).__name__, provider_requests)


class ModelConfigurationError(ValueError):
    pass


def _provider_usage(raw: Any, api_mode: str) -> ProviderUsage | None:
    if not isinstance(raw, dict):
        return None

    def count(key: str) -> int | None:
        value = raw.get(key)
        return value if type(value) is int and value >= 0 else None

    input_tokens, output_tokens = count("input_tokens"), count("output_tokens")
    read, write = count("cache_read_input_tokens"), count("cache_creation_input_tokens")
    if api_mode == "anthropic_messages":
        # The native Messages API returns uncached input separately from cache activity.
        if input_tokens is not None:
            input_tokens += (read or 0) + (write or 0)
    # Chat Completions prompt_tokens already includes cache hits.
    if all(value is None for value in (input_tokens, output_tokens, read, write)):
        return None
    return ProviderUsage(input_tokens, output_tokens, read, write)


class LLMContextModel:
    """One fixed LLMService provider chain, with per-send accounting and a run-wide cap."""

    ANSWER_MAX_TOKENS = 1024

    def __init__(self, service, *, temperature: float, max_requests: int | None):
        from app.utils.token_budget import resolve_model_budget

        self._service = service
        self._max_requests = max_requests
        self._requests = 0
        self._provider = service.provider
        self._model = service.model
        self._temperature = temperature
        self.api_mode = service.api_mode
        self.name = f"llm-service-v1:{self._provider}/{self._model}"
        budget = resolve_model_budget(self._provider, self._model)
        self.configuration = {
            "provider": self._provider, "model": self._model, "api_mode": self.api_mode,
            "temperature": temperature, "context_window": budget.context_window,
            "input_limit": budget.input_limit, "output_limit": budget.output_limit,
            "answer_max_tokens": min(self.ANSWER_MAX_TOKENS, budget.output_limit),
            "max_requests": max_requests,
        }

    @classmethod
    @asynccontextmanager
    async def open(cls, *, provider: str, model: str, temperature: float = 0,
                   max_requests: int | None = None):
        if not provider.strip() or not model.strip():
            raise ModelConfigurationError("An explicit provider and model are required")
        if not math.isfinite(temperature) or not 0 <= temperature <= 1:
            raise ModelConfigurationError("Temperature must be in [0, 1]")
        if max_requests is not None and (type(max_requests) is not int or max_requests < 1):
            raise ModelConfigurationError("Maximum requests must be a positive integer")

        from app.services.llm_service import LLMService

        provider, model = provider.strip().lower(), model.strip()
        if provider not in LLMService.PROVIDER_CONFIG:
            raise ModelConfigurationError("The selected provider is not supported by LLMService")
        service = LLMService()
        default_client = service.anthropic_client
        # The baseline must retain its history. Let overflow remain a failed
        # observation instead of implicitly inserting the treatment.
        service._reactive_compact_attempted = True
        try:
            # Empty string disables configured fallback. None re-enables it.
            with service.use_provider_chain(provider, model, fallbacks=""):
                if (service.provider, service.model) != (provider, model):
                    raise ModelConfigurationError("LLMService did not select the requested provider and model")
                try:
                    if service.api_mode == "anthropic_messages":
                        client = service.anthropic_client
                        if client is None:
                            raise ModelConfigurationError("LLMService did not initialize the selected Messages client")
                        # SDK retries bypass the service hook. The clone shares the transport.
                        service.anthropic_client = client.with_options(max_retries=0)
                    yield cls(service, temperature=temperature, max_requests=max_requests)
                finally:
                    if service.anthropic_client is not None:
                        client = service.anthropic_client
                        service.anthropic_client = None
                        await client.close()
        finally:
            if default_client is not None:
                await default_client.close()

    async def complete(self, *, messages, tools, purpose, options) -> ModelReply:
        from app.services.llm_failover import LLMResponseRejectedError
        from app.services.model_trajectory import observe_provider_requests, plain

        sent = 0
        rejected = None

        def before_send(provider: str, model: str) -> None:
            nonlocal sent, rejected
            if (provider, model) != (self._provider, self._model):
                rejected = ModelConfigurationError.__name__
            elif self._max_requests is not None and self._requests >= self._max_requests:
                rejected = RequestBudgetExceeded.__name__
            if rejected:
                # This evaluation guard is local. Do not record a provider cooldown.
                raise LLMResponseRejectedError(rejected)
            self._requests += 1
            sent += 1

        if self._max_requests is not None and self._requests >= self._max_requests:
            raise ProviderRequestError(RequestBudgetExceeded.__name__, sent)

        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        dialogue = [m for m in messages if m["role"] != "system"]
        tool_schemas = [{"name": t["name"], "description": t.get("description", ""),
                         "input_schema": t["parameters"]} for t in tools]
        try:
            with observe_provider_requests(before_send):
                response = await self._service.chat_anthropic(
                    messages=dialogue, system=system or None, tools=tool_schemas or None,
                    max_tokens=options.get("max_tokens", self.ANSWER_MAX_TOKENS),
                    temperature=self._temperature, thinking=options.get("thinking", False),
                    enforce_context_budget=True,
                )
            usage = _provider_usage(response.get("usage"), self.api_mode)
            return ModelReply(
                content=plain(response["content"]), usage=usage,
                stop_reason=response.get("stop_reason") or "", provider_requests=sent,
                response_model=response.get("model") or None,
            )
        except Exception as exc:
            # Provider exceptions can include headers, endpoint URLs and remote
            # response bodies. Save only the class and what crossed the send hook.
            raise ProviderRequestError(rejected or type(exc).__name__, sent) from None

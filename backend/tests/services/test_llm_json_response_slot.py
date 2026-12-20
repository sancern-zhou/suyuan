"""JSON 调用的并发槽位回归：Anthropic 兼容模式下不得同桶嵌套占位。

背景（2026-12-20）：主通道配额耗尽后持续 429，AIMD 把该通道桶的并发上限压到 1。
``call_llm_with_json_response`` 外层先取 ``json_response`` 槽位，内层 ``_run_anthropic_with_fallback``
再取 ``llm_chat`` 槽位：外层占住唯一名额、内层永远等不到，调用一直挂到调用方超时
（广东工单视觉审核的语义复核 240 秒后整批降级为待人工确认）。
"""
import asyncio
import time

import pytest

from app.services import llm_failover
from app.services.llm_concurrency import get_llm_concurrency_governor
from app.services.llm_service import LLMService

PROVIDER = "slot-test"
MODEL = "slot-test-model"


def make_anthropic_json_service(monkeypatch, create):
    monkeypatch.setattr("app.services.llm_service.get_cooldown_failure", lambda provider: None)
    llm_failover._cooldowns.clear()
    service = LLMService()
    service.provider = PROVIDER
    service.model = MODEL
    # JSON 路径按 base_url 判定走 Anthropic 兼容分支；真正的请求由下面的 chat_completions 桩返回。
    service.base_url = "https://example.test/anthropic"
    service.api_mode = "chat_completions"
    service.request_fallbacks = ""
    service.anthropic_client = object()
    service._chat_completions_create = create
    return service


@pytest.mark.asyncio
async def test_json_response_does_not_deadlock_when_bucket_cap_is_one(monkeypatch):
    controller = get_llm_concurrency_governor().bucket_controller(PROVIDER, MODEL)
    while controller.cap > 1:
        # 持续 429：AIMD 乘性收缩，直到下限 1
        controller.throttled(time.monotonic(), controller.epoch)
    assert controller.cap == 1
    calls = []

    async def create(**kwargs):
        calls.append(kwargs)
        return {"content": [{"type": "text", "text": '{"ok": true}'}], "model": MODEL}

    service = make_anthropic_json_service(monkeypatch, create)

    result = await asyncio.wait_for(service.call_llm_with_json_response("返回 JSON", max_retries=1), timeout=5)

    assert result == {"ok": True}
    assert len(calls) == 1
    assert controller.in_flight == 0


@pytest.mark.asyncio
async def test_json_response_openai_compatible_path_still_takes_a_slot(monkeypatch):
    """非 Anthropic 分支直接发请求、没有内层槽位：外层 json_response 槽位照旧生效。"""
    governor = get_llm_concurrency_governor()
    controller = governor.bucket_controller(PROVIDER, MODEL)
    while controller.cap > 1:
        controller.throttled(time.monotonic(), controller.epoch)
    monkeypatch.setattr("app.services.llm_service.get_cooldown_failure", lambda provider: None)
    llm_failover._cooldowns.clear()
    service = LLMService()
    service.provider = PROVIDER
    service.model = MODEL
    service.base_url = "https://example.test/v1"
    service.request_fallbacks = ""
    service.anthropic_client = None

    async def once(prompt, max_retries=2):
        return {"ok": True}

    service._call_llm_with_json_response_once = once
    holder_started = asyncio.Event()

    async def hold_slot():
        async with governor.request_slot(PROVIDER, MODEL):
            holder_started.set()
            await asyncio.sleep(0.5)

    holder = asyncio.create_task(hold_slot())
    await holder_started.wait()
    call = asyncio.create_task(service.call_llm_with_json_response("返回 JSON"))
    await asyncio.sleep(0.1)

    assert not call.done()
    await holder
    assert await asyncio.wait_for(call, timeout=5) == {"ok": True}

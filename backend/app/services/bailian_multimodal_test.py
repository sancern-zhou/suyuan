"""The Anthropic-compatible vision client must work with the installed SDK (0.39).

That SDK has no typed ``thinking`` argument on ``messages.create``: passing the
field at the top level raises ``TypeError``. With the visual audit on a thinking
model this silently degraded every call to "thinking on" — 27 s per image and
JSON truncated at ``max_tokens`` (2026-12-18 probe on scnet/DeepSeek-V4.1-Flash).
"""

from types import SimpleNamespace

import pytest

from app.services import bailian_multimodal


class _Client:
    def __init__(self, response):
        self.response = response
        self.create_kwargs = None
        self.closed = False

    @property
    def messages(self):
        return self

    def create(self, **kwargs):
        self.create_kwargs = kwargs
        if "thinking" in kwargs:
            raise TypeError("Messages.create() got an unexpected keyword argument 'thinking'")
        return self.response

    def close(self):
        self.closed = True


def _response(*, block_types=("text",), stop_reason="end_turn", usage=None):
    blocks = [
        SimpleNamespace(type=kind, text='{"value": 1}' if kind == "text" else "reasoning…")
        for kind in block_types
    ]
    return SimpleNamespace(
        content=blocks,
        stop_reason=stop_reason,
        usage=SimpleNamespace(
            model_dump=lambda: {"input_tokens": 1200, "output_tokens": 300,
                                "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
        ) if usage is None else usage,
    )


def _patch_client(monkeypatch, client):
    monkeypatch.setattr(bailian_multimodal, "Anthropic", lambda **kwargs: client)


def test_thinking_field_travels_in_extra_body(monkeypatch):
    client = _Client(_response())
    _patch_client(monkeypatch, client)

    text, raw = bailian_multimodal.call_bailian_vision_sync(
        image_url="data:image/png;base64,AAAA", prompt="p", api_key="k",
        base_url="https://example.test", model="m", timeout=5,
    )

    assert "thinking" not in client.create_kwargs
    assert client.create_kwargs["extra_body"] == {"thinking": {"type": "disabled"}}
    assert text == '{"value": 1}'
    assert client.closed is True


def test_thinking_can_be_omitted_for_gateways_that_reject_it(monkeypatch):
    client = _Client(_response())
    _patch_client(monkeypatch, client)

    bailian_multimodal.call_bailian_vision_sync(
        image_url="data:image/png;base64,AAAA", prompt="p", api_key="k",
        base_url="https://example.test", model="m", timeout=5, thinking="auto",
    )

    assert "extra_body" not in client.create_kwargs
    assert bailian_multimodal._thinking_extra_body("auto") is None


def test_response_summary_keeps_text_stop_reason_and_usage(monkeypatch):
    client = _Client(_response(block_types=("thinking", "text")))
    _patch_client(monkeypatch, client)

    _text, raw = bailian_multimodal.call_bailian_vision_sync(
        image_url="data:image/png;base64,AAAA", prompt="p", api_key="k",
        base_url="https://example.test", model="m", timeout=5,
    )

    # 思考块只记类型不记正文；用量与停止原因保留给调用方核算成本与截断。
    assert [block["type"] for block in raw["content"]] == ["thinking", "text"]
    assert "text" not in raw["content"][0]
    assert raw["stop_reason"] == "end_turn"
    assert raw["usage"] == {"input_tokens": 1200, "output_tokens": 300}


def test_request_sends_base64_image_block_and_text(monkeypatch):
    client = _Client(_response())
    _patch_client(monkeypatch, client)

    bailian_multimodal.call_bailian_vision_sync(
        image_url="data:image/png;base64,AAAA", prompt="读数", api_key="k",
        base_url="https://example.test", model="m", timeout=5, max_tokens=256,
        extra_headers={"User-Agent": "suyuan-agent/1.0"},
    )

    message = client.create_kwargs["messages"][0]
    assert message["content"][0] == {
        "type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}
    }
    assert message["content"][1] == {"type": "text", "text": "读数"}
    assert client.create_kwargs["max_tokens"] == 256
    assert client.create_kwargs["model"] == "m"


@pytest.mark.asyncio
async def test_async_vision_call_uses_the_same_extra_body(monkeypatch):
    client = _Client(_response())

    def create(**kwargs):
        client.create_kwargs = kwargs
        return _AsyncCreate(kwargs, client.response)

    client.create = create
    monkeypatch.setattr(bailian_multimodal, "AsyncAnthropic", lambda **kwargs: client)

    class _Close:
        async def __call__(self):
            client.closed = True

    client.close = _Close()
    _text, raw = await bailian_multimodal.call_bailian_vision(
        image_url="data:image/png;base64,AAAA", prompt="p", api_key="k",
        base_url="https://example.test", model="m", timeout=5,
    )

    assert client.create_kwargs["extra_body"] == {"thinking": {"type": "disabled"}}
    assert client.closed is True


class _AsyncCreate:
    def __init__(self, kwargs, response):
        self.kwargs, self.response = kwargs, response

    def __await__(self):
        async def run():
            if "thinking" in self.kwargs:
                raise TypeError("Messages.create() got an unexpected keyword argument 'thinking'")
            return self.response
        return run().__await__()


def test_build_image_block_accepts_http_and_data_urls():
    http_block = bailian_multimodal.build_anthropic_image_block("https://example.test/a.jpg")
    data_block = bailian_multimodal.build_anthropic_image_block("data:image/jpeg;base64,/9j/4AAQ")
    assert http_block["source"] == {"type": "url", "url": "https://example.test/a.jpg"}
    assert data_block["source"] == {"type": "base64", "media_type": "image/jpeg", "data": "/9j/4AAQ"}
    with pytest.raises(ValueError):
        bailian_multimodal.build_anthropic_image_block("ftp://example.test/a.jpg")

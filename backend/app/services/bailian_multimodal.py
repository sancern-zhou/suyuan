"""Shared Anthropic-compatible multimodal calls for Alibaba Cloud Bailian."""

from __future__ import annotations

import base64
import io
from typing import Any

from anthropic import Anthropic, AsyncAnthropic
from PIL import Image

SUPPORTED_IMAGE_MEDIA_TYPES = {
    "image/jpeg",
    "image/png",
    "image/gif",
    "image/webp",
}


def build_anthropic_image_block(image_url: str) -> dict[str, Any]:
    """Convert an HTTP or data URL into an Anthropic image content block."""

    if image_url.startswith("data:"):
        header, separator, data = image_url.partition(",")
        if not separator or ";base64" not in header:
            raise ValueError("Invalid base64 image data URL")
        media_type = header[5:].split(";", 1)[0].lower()
        if media_type == "image/jpg":
            media_type = "image/jpeg"
        elif media_type in {"image/bmp", "image/x-ms-bmp"}:
            try:
                image = Image.open(io.BytesIO(base64.b64decode(data)))
                output = io.BytesIO()
                image.convert("RGB").save(output, format="PNG")
                data = base64.b64encode(output.getvalue()).decode("ascii")
                media_type = "image/png"
            except Exception as exc:
                raise ValueError("Invalid BMP image data") from exc
        if not media_type.startswith("image/") or not data:
            raise ValueError("Invalid image media type or empty image data")
        if media_type not in SUPPORTED_IMAGE_MEDIA_TYPES:
            raise ValueError(f"Unsupported Anthropic image media type: {media_type}")
        source = {"type": "base64", "media_type": media_type, "data": data}
    elif image_url.startswith(("http://", "https://")):
        source = {"type": "url", "url": image_url}
    else:
        raise ValueError("Bailian vision input must be an HTTP URL or image data URL")
    return {"type": "image", "source": source}


def _request_params(*, image_url: str, prompt: str, model: str, max_tokens: int) -> dict[str, Any]:
    return {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [
            {
                "role": "user",
                "content": [
                    build_anthropic_image_block(image_url),
                    {"type": "text", "text": prompt},
                ],
            }
        ],
    }


def _thinking_extra_body(thinking: str) -> dict[str, Any] | None:
    """Structured attachment checks need a short, machine-readable answer.

    Thinking models otherwise spend the output budget in a `thinking` block and
    the JSON payload gets cut off at ``max_tokens``. The installed SDK (0.39) has
    no typed ``thinking`` argument, so the field travels in ``extra_body`` — the
    same convention the chat path uses in ``llm_service``. ``thinking="auto"``
    omits the field for gateways that reject it.
    """

    if thinking == "disabled":
        return {"thinking": {"type": "disabled"}}
    return None


def _response_text(response: Any) -> str:
    parts: list[str] = []
    for block in getattr(response, "content", []) or []:
        block_type = getattr(block, "type", None)
        text = getattr(block, "text", None)
        if isinstance(block, dict):
            block_type = block.get("type")
            text = block.get("text")
        if block_type == "text" and text:
            parts.append(str(text))
    return "\n".join(parts).strip()


def _response_dict(response: Any) -> dict[str, Any]:
    """Summarize the answer for callers: text blocks by type, stop reason and token usage.

    ``model_dump()`` is deliberately not used: reasoning models return
    ``thinking`` blocks the installed SDK's typed model cannot serialize, which
    emits a Pydantic warning on every call and loses the usage figures.
    """

    blocks: list[dict[str, Any]] = []
    for block in getattr(response, "content", []) or []:
        if isinstance(block, dict):
            entry = {"type": block.get("type")}
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                entry["text"] = block["text"]
            blocks.append(entry)
            continue
        block_type = getattr(block, "type", None)
        entry = {"type": block_type}
        text = getattr(block, "text", None)
        if block_type == "text" and isinstance(text, str):
            entry["text"] = text
        blocks.append(entry)
    usage = getattr(response, "usage", None)
    usage_dict: dict[str, Any] = {}
    if usage is not None:
        usage_dict = usage.model_dump() if hasattr(usage, "model_dump") else dict(usage)
    return {
        "content": blocks,
        "stop_reason": getattr(response, "stop_reason", None),
        "usage": {key: value for key, value in usage_dict.items() if value},
    }


def call_bailian_vision_sync(
    *,
    image_url: str,
    prompt: str,
    api_key: str,
    base_url: str,
    model: str,
    timeout: float,
    max_tokens: int = 4096,
    thinking: str = "disabled",
    extra_headers: dict[str, str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Call an Anthropic-compatible multimodal endpoint synchronously.

    Shared by Bailian and by other Anthropic-compatible providers (``thinking``
    and ``extra_headers`` let the caller adapt to gateways that reject the
    thinking field or require session headers).
    """

    client = Anthropic(
        api_key=api_key, base_url=base_url.rstrip("/"), timeout=timeout, max_retries=2,
        default_headers=extra_headers or None,
    )
    try:
        request = _request_params(image_url=image_url, prompt=prompt, model=model, max_tokens=max_tokens)
        extra_body = _thinking_extra_body(thinking)
        if extra_body is not None:
            request["extra_body"] = extra_body
        response = client.messages.create(**request)
        return _response_text(response), _response_dict(response)
    finally:
        client.close()


async def call_bailian_vision(
    *,
    image_url: str,
    prompt: str,
    api_key: str,
    base_url: str,
    model: str,
    timeout: float,
    max_tokens: int = 4096,
) -> tuple[str, dict[str, Any]]:
    """Call Bailian's Anthropic-compatible multimodal API asynchronously."""

    client = AsyncAnthropic(api_key=api_key, base_url=base_url.rstrip("/"), timeout=timeout, max_retries=2)
    try:
        request = _request_params(image_url=image_url, prompt=prompt, model=model, max_tokens=max_tokens)
        request["extra_body"] = _thinking_extra_body("disabled")
        response = await client.messages.create(**request)
        return _response_text(response), _response_dict(response)
    finally:
        await client.close()

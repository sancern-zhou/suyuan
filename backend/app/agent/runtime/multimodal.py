"""Helpers for native multimodal runtime messages."""

from __future__ import annotations

import base64
from functools import lru_cache
from io import BytesIO
from mimetypes import guess_type
from pathlib import Path
from typing import Any, Dict, List, Optional

import structlog

logger = structlog.get_logger(__name__)

MAX_INLINE_IMAGE_BYTES = 5 * 1024 * 1024
# 上游对超过 ~1.15MP 的图片会自行降采样；本地 1~2MB 的工单证据截图先行降采样，
# 请求体显著缩小且不损失模型可用的有效分辨率（2026-12-11 江苏 13MB→预计 <2MB）。
DOWNSCALE_LONG_EDGE = 1568
DOWNSCALE_TRIGGER_BYTES = 512 * 1024
DOWNSCALE_JPEG_QUALITY = 85
# 单次运行经工具提取并内联的图片上限：正常图表/画板/PPT 参考远低于此值，
# 只拦截失控循环（2026-12-11 工单审核单会话累积 13 张图触发全量重发）。
MAX_IMAGES_PER_RUN = 24


def build_anthropic_user_content(
    text: str,
    attachments: Optional[List[Dict[str, Any]]] = None,
) -> str | List[Dict[str, Any]]:
    """Build Anthropic content blocks for a user turn.

    Native multimodal modes use Anthropic-compatible endpoints, so image
    attachments should be sent as native image blocks instead of as text paths
    that the model cannot inspect.
    """
    if not attachments:
        return text

    blocks: List[Dict[str, Any]] = [{"type": "text", "text": text}]
    for attachment in attachments:
        if not isinstance(attachment, dict):
            continue
        if attachment.get("type") != "image":
            continue

        image_block = _build_image_block(attachment)
        if not image_block:
            name = str(attachment.get("name") or "image")
            raise ValueError(f"native_image_build_failed: {name}")
        blocks.append(image_block)

    return blocks if len(blocks) > 1 else text


def build_base64_user_content(
    text: str,
    attachments: Optional[List[Dict[str, Any]]] = None,
) -> str | List[Dict[str, Any]]:
    """Build Anthropic content blocks forcing local image bytes.

    Used only as a current-turn fallback when a provider cannot fetch a remote
    signed URL. The returned content must never be persisted to history.
    """
    if not attachments:
        return text

    blocks: List[Dict[str, Any]] = [{"type": "text", "text": text}]
    for attachment in attachments:
        if not isinstance(attachment, dict):
            continue
        if attachment.get("type") != "image":
            continue
        image_block = _build_local_base64_image_block(attachment)
        if not image_block:
            name = str(attachment.get("name") or "image")
            raise ValueError(f"native_image_build_failed: {name}")
        blocks.append(image_block)

    return blocks if len(blocks) > 1 else text


def _build_image_block(attachment: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    local_path = attachment.get("local_path") or attachment.get("path")
    if local_path:
        image_block = _build_local_base64_image_block(attachment)
        if image_block:
            return image_block

    url = attachment.get("url")
    if isinstance(url, str) and (url.startswith("http://") or url.startswith("https://")):
        return {
            "type": "image",
            "source": {
                "type": "url",
                "url": url,
            },
        }

    return None


def _build_local_base64_image_block(attachment: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    local_path = attachment.get("local_path") or attachment.get("path")
    if not local_path:
        return None
    path = Path(str(local_path))
    try:
        stat = path.stat()
    except OSError:
        return None
    if not path.is_file():
        return None
    media_type = _media_type(attachment, path)
    cached = _cached_inline_image(
        str(path.resolve()), stat.st_mtime_ns, stat.st_size, media_type
    )
    if cached is None:
        return None
    encoded, media_type = cached
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": media_type,
            "data": encoded,
        },
    }


def _downscale_image(data: bytes, media_type: str) -> tuple[bytes, str]:
    """超限图片按长边降采样并重编码为 JPEG；解码/编码失败保持原字节。"""
    if len(data) <= DOWNSCALE_TRIGGER_BYTES:
        return data, media_type
    try:
        from PIL import Image

        with Image.open(BytesIO(data)) as image:
            image.load()
            if max(image.size) > DOWNSCALE_LONG_EDGE:
                image.thumbnail((DOWNSCALE_LONG_EDGE, DOWNSCALE_LONG_EDGE))
            converted = image.convert("RGB")
        out = BytesIO()
        converted.save(out, format="JPEG", quality=DOWNSCALE_JPEG_QUALITY, optimize=True)
        encoded = out.getvalue()
        if 0 < len(encoded) < len(data):
            return encoded, "image/jpeg"
    except Exception as exc:
        # 坏图/解码失败不能让整轮对话失败：退回原字节，由上游自行处理。
        logger.warning(
            "image_downscale_failed", error_type=type(exc).__name__, bytes=len(data)
        )
    return data, media_type


@lru_cache(maxsize=32)
def _cached_inline_image(
    path: str, mtime_ns: int, size: int, media_type: str
) -> Optional[tuple[str, str]]:
    """降采样并 base64 编码，按 (路径, mtime, 大小) 缓存。

    同一张证据图片会随迭代被重复构建（2026-12-11 实测单运行 38 次调用里
    13 张图重复编码），缓存避免每轮重新解码大图。
    """
    data = Path(path).read_bytes()
    if not data:
        return None
    data, media_type = _downscale_image(data, media_type)
    if len(data) > MAX_INLINE_IMAGE_BYTES:
        return None
    return base64.b64encode(data).decode("ascii"), media_type


def build_persisted_user_content(
    text: str,
    attachments: Optional[List[Dict[str, Any]]] = None,
) -> str | List[Dict[str, Any]]:
    """Build compact history content for a native multimodal user turn."""
    if not attachments:
        return text

    blocks: List[Dict[str, Any]] = [{"type": "text", "text": text}]
    for attachment in attachments:
        if not isinstance(attachment, dict):
            continue
        if attachment.get("type") != "image":
            continue
        name = str(attachment.get("name") or "image")
        media_type = str(attachment.get("mime_type") or attachment.get("content_type") or "image")
        blocks.append(
            {
                "type": "text",
                "text": f"[用户发送了一张图片：{name}，{media_type}，已在当前轮以原生多模态方式提供。]",
            }
        )

    return blocks if len(blocks) > 1 else text


def extract_multimodal_attachments(observation: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extract image attachments emitted by tools for the next native multimodal turn."""
    attachments: List[Dict[str, Any]] = []

    def collect(value: Any) -> None:
        if not isinstance(value, dict):
            return

        if value.get("type") == "multimodal_attachment":
            candidates = value.get("attachments")
            if not candidates and isinstance(value.get("data"), dict):
                candidates = value["data"].get("attachments")
            if isinstance(candidates, list):
                for item in candidates:
                    if not isinstance(item, dict):
                        continue
                    if item.get("type") != "image":
                        continue
                    if item.get("url") or item.get("local_path") or item.get("path"):
                        attachments.append(item)

        for item in value.get("tool_results", []) or []:
            if isinstance(item, dict):
                collect(item.get("result"))

    collect(observation)
    return attachments


def _media_type(attachment: Dict[str, Any], path: Path) -> str:
    value = attachment.get("mime_type") or attachment.get("content_type")
    if isinstance(value, str) and value.startswith("image/"):
        return value

    guessed, _ = guess_type(path.name)
    if guessed and guessed.startswith("image/"):
        return guessed
    return "image/png"

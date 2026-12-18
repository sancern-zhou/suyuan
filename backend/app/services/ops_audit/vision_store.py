"""Content-addressed cache for attachment images and multimodal recognition results.

The recognition call is the only step of the visual audit that costs money, takes
time and is non-deterministic. Persisting "the image bytes actually sent to the
model" and "the answer the model gave" by content hash means that tolerance
changes, comparison-logic changes and evaluation replays never call the model
again, and that a frozen sample and its replays see the same image input.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

import structlog

from app.utils.path_config import get_data_registry

logger = structlog.get_logger(__name__)

VISION_CACHE_DIRNAME = Path("ops_audit") / "vision"
# 与对话侧内联图片同一上限，超过的图片不再送模型（请求体过大且上游同样会拒收）。
MAX_IMAGE_BYTES = 5 * 1024 * 1024
_EXTENSION_BY_MEDIA_TYPE = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}

_lock = threading.Lock()


def cache_enabled() -> bool:
    raw = os.getenv("OPS_AUDIT_VISION_CACHE_ENABLED", "1").strip().lower()
    return raw not in {"0", "false", "off", "no"}


def vision_root() -> Path:
    return get_data_registry() / VISION_CACHE_DIRNAME


def content_sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _shard(value: str) -> str:
    return value[:2]


def _write_atomic(path: Path, payload: bytes) -> None:
    """同目录临时文件 + 原子替换：并发任务写同一键时读方不会看到半截文件。"""
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(dir=path.parent, prefix="tmp", suffix=".part")
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_name, path)
        except BaseException:
            try:
                os.unlink(temporary_name)
            except OSError:
                pass
            raise


def media_type_for(name: str, fallback: str = "image/jpeg") -> str:
    guessed = mimetypes.guess_type(str(name or ""))[0]
    if guessed and guessed.startswith("image/"):
        return guessed
    return fallback


def store_image(data: bytes, media_type: str) -> dict[str, Any]:
    """落盘送模型的图片字节；返回图片身份。写盘失败不影响本次调用，只是不复用。"""

    digest = content_sha256(data)
    identity = {"sha256": digest, "media_type": media_type, "bytes": len(data)}
    if not cache_enabled():
        return {**identity, "persisted": False}
    extension = _EXTENSION_BY_MEDIA_TYPE.get(media_type, ".img")
    path = vision_root() / "images" / _shard(digest) / f"{digest}{extension}"
    try:
        if not path.is_file():
            _write_atomic(path, data)
    except OSError as exc:
        logger.warning("ops_audit_vision_image_store_failed", error_type=type(exc).__name__, error=str(exc))
        return {**identity, "persisted": False}
    return {**identity, "persisted": True, "path": str(path)}


def load_image(digest: str) -> tuple[bytes, str] | None:
    """按内容哈希取回图片字节与媒体类型；不存在或校验不符返回 None。"""

    digest = str(digest or "").strip().lower()
    if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
        return None
    directory = vision_root() / "images" / _shard(digest)
    if not directory.is_dir():
        return None
    for path in sorted(directory.glob(f"{digest}.*")):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if content_sha256(data) != digest:
            logger.warning("ops_audit_vision_image_corrupt", path=str(path))
            continue
        return data, media_type_for(path.name, "image/jpeg")
    return None


def result_key(image_sha256: str, prompt: str, target: dict[str, Any], task: str) -> str:
    """识别结果的缓存键：同一张图、同一提示词、同一模型与协议、同一任务才是同一结果。"""

    material = {
        "image": str(image_sha256),
        "prompt": str(prompt),
        "target": {
            "provider": str(target.get("provider") or ""),
            "model": str(target.get("model") or ""),
            "api_mode": str(target.get("api_mode") or ""),
        },
        "task": str(task or ""),
    }
    canonical = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def get_result(key: str) -> dict[str, Any] | None:
    if not cache_enabled():
        return None
    path = vision_root() / "results" / _shard(key) / f"{key}.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("status") != "success":
        return None
    return {**payload, "cache": "persistent"}


def put_result(key: str, value: dict[str, Any]) -> None:
    """只缓存成功且有内容的识别结果；空回答不落盘，避免把一次偶发失败永久固定。"""

    if not cache_enabled() or value.get("status") != "success" or not str(value.get("text") or "").strip():
        return
    path = vision_root() / "results" / _shard(key) / f"{key}.json"
    try:
        _write_atomic(path, json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))
    except OSError as exc:
        logger.warning("ops_audit_vision_result_store_failed", error_type=type(exc).__name__, error=str(exc))

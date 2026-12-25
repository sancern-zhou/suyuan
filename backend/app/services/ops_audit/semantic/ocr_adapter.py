"""Multimodal attachment adapter for operations work-order visual audits.

Every visual rule goes through :func:`extract_attachment_json`. The adapter owns
four concerns the rules should not know about:

- which model answers (the active task model chain, or the optional
  ``OPS_AUDIT_VISION_PROVIDER`` / ``OPS_AUDIT_VISION_MODEL`` override). The
  request itself goes through ``llm_service``: the conversation entry, its
  ``LLM_FALLBACKS`` chain, and each candidate's own wire protocol,
- getting the attachment into the request as local bytes (downloaded through the
  SSRF guard and downscaled) instead of handing the provider an http URL,
- the content-addressed cache of images and recognition answers
  (:mod:`app.services.ops_audit.vision_store`),
- per-run call statistics and the one-image capability preflight.

Evaluation replays and tests inject a client through :func:`use_vision_client`;
the production path is unchanged by the seam.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import threading
import time
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urljoin, urlparse, urlsplit

import requests
import structlog
from datetime import datetime

from config.settings import settings
from app.services.bailian_multimodal import build_anthropic_image_block
from app.services.ops_audit import vision_store
from app.services.ops_audit.remote_fetch import guarded_get  # noqa: E402
from app.services.ops_audit.vision_store import MAX_IMAGE_BYTES
from app.services.ops_audit.visual_config import visual_profile


DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_FLOW_VISUAL_TIMEOUT_SECONDS = 90
DEFAULT_PROMPT = "请识别图片中的所有文字内容，按原文输出，不要添加任何解释。"
PDF_FIRST_PAGE_RENDER_DPI = 180
PREFLIGHT_TASK = "preflight"
# 预检图里印的数字：读得出这四个数字才说明链路真的在看图，而不是只回文字。
PREFLIGHT_DIGITS = "7319"
PREFLIGHT_PROMPT = "只输出图片中的数字，不要添加任何解释。"
_OCR_CACHE: dict[str, dict[str, Any]] = {}
_OCR_CACHE_LIMIT = 64

VisionClient = Callable[..., dict[str, Any]]
# 真实调用模型前的通知点：收到图片哈希、提示词、任务名与调用目标，可抛错中止。
VisionCallGuard = Callable[[dict[str, Any]], None]

_VISION_CLIENT: ContextVar[VisionClient | None] = ContextVar(
    "ops_audit_vision_client_override", default=None
)
_VISION_STATS: ContextVar["VisionStats | None"] = ContextVar("ops_audit_vision_stats", default=None)
# 评测回放的三个上下文设置（生产路径均为空，行为不变）：
# 来源路径 → 封存图片哈希；真实调用前的通知点；是否跳过结果缓存读取。
_VISION_IMAGE_MAP: ContextVar[dict[str, str] | None] = ContextVar("ops_audit_vision_image_map", default=None)
_VISION_CALL_GUARD: ContextVar["VisionCallGuard | None"] = ContextVar("ops_audit_vision_call_guard", default=None)
_VISION_CACHE_BYPASS: ContextVar[bool] = ContextVar("ops_audit_vision_cache_bypass", default=False)
# 识别成功后的观察点：评测回放用它记录每次识别的原始输出，比较重复识别是否稳定。
_VISION_OBSERVER: ContextVar["VisionCallGuard | None"] = ContextVar("ops_audit_vision_observer", default=None)

logger = structlog.get_logger(__name__)


class VisionStats:
    """Thread-safe call statistics for one visual run."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.outcomes: Counter[str] = Counter()
        self.cache_hits: Counter[str] = Counter()
        self.by_task: Counter[str] = Counter()
        self.failed_by_task: Counter[str] = Counter()
        self.tokens: Counter[str] = Counter()
        self.latencies: list[float] = []
        self.errors: list[dict[str, str]] = []
        self.preflight: dict[str, Any] | None = None

    def record(
        self,
        outcome: str,
        *,
        task: str,
        latency_ms: float | None = None,
        cache: str | None = None,
        error: str | None = None,
        usage: dict[str, int] | None = None,
    ) -> None:
        with self._lock:
            self.outcomes[outcome] += 1
            self.by_task[task] += 1
            if cache:
                self.cache_hits[cache] += 1
            if latency_ms is not None:
                self.latencies.append(latency_ms)
            for name, value in (usage or {}).items():
                self.tokens[name] += int(value or 0)
            if outcome != "success":
                self.failed_by_task[task] += 1
                if error and len(self.errors) < 20:
                    self.errors.append({"task": task, "outcome": outcome, "error": error[:200]})

    def reclassify(self, previous: str, outcome: str, *, task: str, error: str | None = None) -> None:
        """把一次已登记的调用改记为另一种结果（模型应答成功，但输出不可解析）。

        同一次请求只能计一次：既不能把无效 JSON 再加一条让请求数翻倍，也不能
        让它留在 success 里。
        """
        with self._lock:
            if self.outcomes[previous] > 0:
                self.outcomes[previous] -= 1
                if self.outcomes[previous] == 0:
                    del self.outcomes[previous]
            self.outcomes[outcome] += 1
            if outcome != "success":
                self.failed_by_task[task] += 1
                if error and len(self.errors) < 20:
                    self.errors.append({"task": task, "outcome": outcome, "error": error[:200]})

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            latencies = sorted(self.latencies)
            return {
                "calls": sum(self.outcomes.values()),
                "success": int(self.outcomes.get("success", 0)),
                "outcomes": dict(self.outcomes),
                "cache_hits": dict(self.cache_hits),
                "by_task": dict(self.by_task),
                "failed_by_task": dict(self.failed_by_task),
                "tokens": dict(self.tokens),
                "latency_ms": _latency_summary(latencies),
                "errors": [dict(item) for item in self.errors],
                "preflight": self.preflight,
            }


def _latency_summary(latencies: list[float]) -> dict[str, Any]:
    if not latencies:
        return {"count": 0, "p50": None, "p95": None, "max": None, "total": None}
    def pick(fraction: float) -> float:
        index = min(len(latencies) - 1, int(round(fraction * (len(latencies) - 1))))
        return round(latencies[index], 1)
    return {
        "count": len(latencies),
        "p50": pick(0.5),
        "p95": pick(0.95),
        "max": round(latencies[-1], 1),
        "total": round(sum(latencies), 1),
    }


@contextmanager
def vision_run_scope() -> Iterator[VisionStats]:
    """开启一次视觉运行的统计范围；线程池任务用 :func:`use_vision_stats` 延续同一份统计。"""

    stats = VisionStats()
    token = _VISION_STATS.set(stats)
    try:
        yield stats
    finally:
        _VISION_STATS.reset(token)


@contextmanager
def use_vision_stats(stats: VisionStats) -> Iterator[None]:
    token = _VISION_STATS.set(stats)
    try:
        yield
    finally:
        _VISION_STATS.reset(token)


@contextmanager
def use_vision_client(client: VisionClient) -> Iterator[None]:
    """评测回放与测试的注入点：替换模型调用，其余解析与缓存逻辑不变。"""
    token = _VISION_CLIENT.set(client)
    try:
        yield
    finally:
        _VISION_CLIENT.reset(token)


def current_vision_client() -> VisionClient | None:
    """当前上下文注入的客户端（未注入为 None）。

    视觉任务在线程池里执行，工作线程不继承提交线程的上下文变量：引擎用这个
    访问器把注入点显式带进任务，否则评测回放会绕过注入、照常调真实模型。
    """
    return _VISION_CLIENT.get()


def current_vision_stats() -> VisionStats | None:
    return _VISION_STATS.get()


@contextmanager
def use_vision_image_map(mapping: dict[str, str] | None) -> Iterator[None]:
    """评测回放用：来源路径 → 封存图片的内容哈希。命中的来源不再访问附件源。"""
    token = _VISION_IMAGE_MAP.set(mapping)
    try:
        yield
    finally:
        _VISION_IMAGE_MAP.reset(token)


@contextmanager
def use_vision_call_guard(guard: VisionCallGuard | None) -> Iterator[None]:
    """评测回放用：每次真实调用模型之前的通知点（限额、用量、取消）。通知点抛错即中止调用。"""
    token = _VISION_CALL_GUARD.set(guard)
    try:
        yield
    finally:
        _VISION_CALL_GUARD.reset(token)


@contextmanager
def use_vision_cache_bypass() -> Iterator[None]:
    """评测回放用：跳过识别结果缓存读取（仍写入），用于重复识别的稳定性检查。"""
    token = _VISION_CACHE_BYPASS.set(True)
    try:
        yield
    finally:
        _VISION_CACHE_BYPASS.reset(token)


@contextmanager
def use_vision_result_observer(observer: VisionCallGuard | None) -> Iterator[None]:
    """评测回放用：每次识别成功后收到原始输出（图片哈希、任务、提示词、文本）。"""
    token = _VISION_OBSERVER.set(observer)
    try:
        yield
    finally:
        _VISION_OBSERVER.reset(token)


def vision_context() -> dict[str, Any]:
    """带走当前上下文里与视觉相关的全部设置。

    线程池工作线程不继承提交线程的上下文（Python 3.11）：评测回放的注入点、
    候选参数覆盖如果不显式传递，在线程里读不到——注入被绕过会照常调真实模型，
    候选实验则在规则里静默不生效。
    """

    return {
        "stats": _VISION_STATS.get(),
        "client": _VISION_CLIENT.get(),
        "image_map": _VISION_IMAGE_MAP.get(),
        "call_guard": _VISION_CALL_GUARD.get(),
        "cache_bypass": _VISION_CACHE_BYPASS.get(),
        "observer": _VISION_OBSERVER.get(),
    }


@contextmanager
def enter_vision_context(captured: dict[str, Any] | None) -> Iterator[None]:
    """在线程池工作线程里复原 :func:`vision_context` 带走的设置。"""
    from contextlib import ExitStack

    captured = captured or {}
    with ExitStack() as stack:
        if captured.get("stats") is not None:
            stack.enter_context(use_vision_stats(captured["stats"]))
        if captured.get("client") is not None:
            stack.enter_context(use_vision_client(captured["client"]))
        if captured.get("image_map") is not None:
            stack.enter_context(use_vision_image_map(captured["image_map"]))
        if captured.get("call_guard") is not None:
            stack.enter_context(use_vision_call_guard(captured["call_guard"]))
        if captured.get("observer") is not None:
            stack.enter_context(use_vision_result_observer(captured["observer"]))
        if captured.get("cache_bypass"):
            stack.enter_context(use_vision_cache_bypass())
        yield


def sealed_image(source: str) -> dict[str, Any] | None:
    """来源在封存映射里时返回 ``{status, data, media_type}``；不在映射里返回 None。

    规则自己取图落盘的路径（多点曲线）用它取封存内容，回放时同样不访问附件源。
    """
    return _sealed_image(source)


def seal_image(source: str, *, mode: str = "flow_visual") -> dict[str, Any]:
    """评测封存：取回一张附件图片、降采样并写入内容寻址存储，返回身份。

    回放按 ``image_sha256`` 使用封存内容，不再依赖附件源；同一张图在冻结、
    基线、候选各次运行中的输入因此完全一致。
    """

    loaded = _load_and_store(source, _normalize_mode(mode))
    if loaded.get("status") != "success":
        return loaded
    return {"status": "success", **{key: loaded[key] for key in ("sha256", "media_type", "bytes", "persisted")}}


def extract_attachment_text(source: str, *, provider: str | None = None) -> dict[str, Any]:
    """Use the configured OCR model to extract text from an attachment."""

    ocr_mode = _normalize_mode(provider)
    target = _resolve_target(ocr_mode)
    return _call_vision_model(source, target=target, mode=ocr_mode, prompt=DEFAULT_PROMPT, task="ocr_text")


def extract_attachment_json(
    source: str,
    *,
    prompt: str,
    task: str,
    provider: str | None = None,
) -> dict[str, Any]:
    """Use the configured multimodal model to extract structured JSON from an attachment."""

    ocr_mode = _normalize_mode(provider)
    target = _resolve_target(ocr_mode)
    result = _call_vision_model(source, target=target, mode=ocr_mode, prompt=prompt, task=task)
    if result.get("status") != "success":
        return result

    parsed = _extract_json_from_text(str(result.get("text") or ""))
    if not isinstance(parsed, dict):
        result["status"] = "error"
        result["error"] = "多模态识别结果不是有效JSON"
        result["failure_type"] = "invalid_json"
        result["data"] = {}
        stats = _VISION_STATS.get()
        if stats is not None:
            stats.reclassify("success", "invalid_json", task=task, error=result["error"])
        return result
    result["data"] = parsed
    return result


def preflight_vision_target(*, timeout: float | None = None) -> dict[str, Any]:
    """Probe the active visual target with one synthetic digit image.

    A text-only model on the chain used to answer every visual task with HTTP 400
    and the run only showed "no findings". The preflight makes that visible up
    front: when it fails the engine skips the visual tasks and reports why.
    Skipped when a client is injected (evaluation replay, tests).
    """

    if _VISION_CLIENT.get() is not None:
        return {"status": "skipped", "reason": "injected_client"}
    # 与实际识别同一目标（含 OPS_AUDIT_VISION_PROVIDER/_MODEL 的固定）：
    # 预检查的就是"将要答题的链路"能不能读图，而不是当前对话链路。
    target = _effective_target()
    report: dict[str, Any] = {"status": "failed", "target": _public_target(target)}
    if not target["api_key"]:
        report["error"] = f"未配置 {target['provider']} 视觉模型 API Key"
        report["failure_type"] = "missing_api_key"
        return report
    started = time.monotonic()
    try:
        text, _raw = _invoke_target(
            target,
            _data_url(_preflight_image(), "image/png"),
            PREFLIGHT_PROMPT,
            timeout or _request_timeout_seconds("flow_visual"),
        )
    except Exception as exc:  # 探针的任何失败都要变成可读原因，而不是让整次审核抛错
        report["error"] = _clip_error(exc)
        report["failure_type"] = _failure_type(exc)
        report["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        return report
    report["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
    report["text_excerpt"] = str(text or "")[:80]
    digits = re.sub(r"\D", "", str(text or ""))
    if digits != PREFLIGHT_DIGITS:
        report["error"] = "模型未读出预检图中的数字，当前模型链路可能不支持图片输入"
        report["failure_type"] = "image_not_read"
        return report
    report["status"] = "ok"
    return report


def _preflight_image() -> bytes:
    from io import BytesIO

    from PIL import Image, ImageDraw

    image = Image.new("RGB", (320, 120), "white")
    draw = ImageDraw.Draw(image)
    draw.text((24, 40), " ".join(PREFLIGHT_DIGITS), fill="black")
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _call_vision_model(source: str, *, target: dict[str, str], mode: str, prompt: str, task: str) -> dict[str, Any]:
    """Recognize one attachment image with the configured multimodal model."""

    stats = _VISION_STATS.get()

    injected = _VISION_CLIENT.get()
    if injected is not None:
        # 与真实调用同一道输入校验：封存映射里有这个来源、但封存内容不可用时，不调用。
        mapping = _VISION_IMAGE_MAP.get()
        digest = mapping.get(str(source)) if mapping else None
        sealed = _sealed_image(str(source))
        if sealed is not None and sealed.get("status") != "success":
            return _failed(stats, task, _error_result(source, "", sealed["error"]), "sealed_image_unavailable")
        # 限额与取消对注入客户端同样生效：离线回放走的是与生产相同的调用闸口。
        guard = _VISION_CALL_GUARD.get()
        if guard is not None:
            guard({"image_sha256": digest, "prompt": prompt, "task": task,
                   "provider": "injected", "model": "injected"})
        result = injected(str(source), prompt=prompt, task=task, mode=mode)
        # 注入客户端的调用同样计入本次运行：统计说明的是运行处理了多少识别请求，
        # 与由谁应答无关。结果里带 latency_ms / usage / cache 时一并登记。
        if stats is not None and isinstance(result, dict):
            if result.get("status") == "success":
                stats.record(
                    "success",
                    task=task,
                    latency_ms=result.get("latency_ms"),
                    cache=result.get("cache"),
                    usage=result.get("usage"),
                )
            else:
                _failed(
                    stats, task, result, str(result.get("failure_type") or "error"),
                    latency_ms=result.get("latency_ms"),
                    error=str(result.get("error") or ""),
                    usage=result.get("usage"),
                )
        # 注入路径也经过观察点并带上封存图片的身份：回放的识别记录与生产路径同一口径。
        if isinstance(result, dict) and result.get("status") == "success":
            if not result.get("image_sha256") and digest:
                result["image_sha256"] = digest
            return _observed(result, str(source), prompt, task, mode)
        return result

    provider_id = target["provider"]
    model = target["model"]

    sealed = _sealed_image(str(source))
    if sealed is not None and sealed.get("status") != "success":
        return _failed(stats, task, _error_result(source, model, sealed["error"]), "sealed_image_unavailable")
    resolved = None if sealed is not None else _resolve_source(source)
    if resolved is not None and resolved.get("status") != "success":
        return _failed(stats, task, _error_result(source, model, str(resolved.get("error") or "附件路径不可用")), "source_unresolved")
    api_key = target["api_key"]
    if not api_key:
        return _failed(stats, task, _error_result(source, model, f"未配置 {provider_id} 视觉模型 API Key"), "missing_api_key")

    if sealed is not None:
        # 评测回放：输入就是封存的那份图片内容，不再访问附件源。
        data, media_type = sealed["data"], sealed["media_type"]
    else:
        loaded = _load_and_store(source, mode, resolved=resolved)
        if loaded.get("status") != "success":
            return _failed(stats, task, _error_result(source, model, loaded["error"]), loaded["failure_type"])
        data, media_type = loaded["data"], loaded["media_type"]
    identity = vision_store.store_image(data, media_type)

    key = vision_store.result_key(identity["sha256"], prompt, target, task)
    provider_key = f"{provider_id}/{model}:{hashlib.sha1(key.encode('utf-8')).hexdigest()[:16]}"
    bypass = _VISION_CACHE_BYPASS.get()
    cached = None if bypass else _OCR_CACHE.get(provider_key)
    if cached:
        _record("success", task=task, cache="process")
        return _observed({**cached, "original_source": source, "cache": "process"}, source, prompt, task, mode)
    persisted = None if bypass else vision_store.get_result(key)
    if persisted is not None:
        result = {**persisted, "original_source": source}
        _OCR_CACHE[provider_key] = result
        _trim_process_cache()
        _record("success", task=task, cache="persistent")
        return _observed({**result, "cache": "persistent"}, source, prompt, task, mode)

    # 真实调用之前的通知点：评测回放在这里执行调用限额、用量统计与取消检查。
    guard = _VISION_CALL_GUARD.get()
    if guard is not None:
        guard({
            "image_sha256": identity["sha256"],
            "prompt": prompt,
            "task": task,
            "provider": provider_id,
            "model": model,
            "bytes": identity["bytes"],
        })

    started = time.monotonic()
    try:
        if ocr_enabled_for(task):
            text, raw_response = _invoke_ocr(data, media_type, timeout=_request_timeout_seconds(mode))
        else:
            text, raw_response = _invoke_target(
                target, _data_url(data, media_type), prompt, _request_timeout_seconds(mode), task=task
            )
    except Exception as exc:
        latency = (time.monotonic() - started) * 1000
        return _failed(
            stats, task,
            _error_result(source, model, f"OCR 请求失败：{_clip_error(exc)}", failure_type=_failure_type(exc)),
            "request_failed", latency_ms=latency, error=_clip_error(exc),
        )
    latency = (time.monotonic() - started) * 1000
    usage = _normalized_usage(raw_response)

    failure_type = "service_error"
    service_error = _extract_service_error(raw_response)
    # 思考型模型会把输出预算耗在思考块上，JSON 在 max_tokens 处被截断：文本解析不出
    # 有效对象时原因在这里，而不是笼统的"不是有效JSON"。
    if not service_error and isinstance(raw_response, dict) and raw_response.get("stop_reason") == "max_tokens":
        service_error = "模型输出超过长度上限被截断（max_tokens），识别结果不完整"
        failure_type = "output_truncated"
    if service_error:
        return _failed(
            stats, task,
            _error_result(source, model, service_error, raw_response=raw_response, failure_type=failure_type),
            failure_type, latency_ms=latency, error=service_error, usage=usage,
        )

    confidence = _estimate_confidence(text, raw_response)
    result = {
        # 在线 OCR 的结果要能从识别模型字段上看出来，证据和审核信息里才分得清是谁读的。
        "provider": "aliyun-ocr" if raw_response.get("transport") == "aliyun_ocr" else model,
        "provider_id": provider_id,
        "api_mode": target.get("api_mode") or "",
        "mode": mode,
        "task": task,
        "input_mode": "sealed" if sealed is not None else resolved.get("kind"),
        "status": "success",
        "source": (f"sealed:{identity['sha256']}" if sealed is not None
                   else str(resolved.get("path") or resolved.get("url") or source)),
        "original_source": source,
        "text": text,
        "confidence": confidence,
        "raw_response": raw_response,
        "usage": usage,
        "image_sha256": identity["sha256"],
        "image_bytes": identity["bytes"],
        "image_media_type": media_type,
        "image_persisted": identity["persisted"],
        "latency_ms": round(latency, 1),
        "cache": "miss",
    }
    vision_store.put_result(key, {name: value for name, value in result.items() if name != "raw_response"})
    _OCR_CACHE[provider_key] = {name: value for name, value in result.items() if name != "raw_response"}
    _trim_process_cache()
    _record("success", task=task, latency_ms=latency, usage=usage)
    return _observed(result, source, prompt, task, mode)


def _observed(result: dict[str, Any], source: str, prompt: str, task: str, mode: str) -> dict[str, Any]:
    """识别成功（含缓存命中）后的观察点：评测回放据此记录每个识别请求的输出。"""
    observer = _VISION_OBSERVER.get()
    if observer is not None:
        observer({"image_sha256": result.get("image_sha256"), "task": task, "prompt": prompt,
                  "source": str(source), "mode": mode, "text": result.get("text"),
                  "cache": result.get("cache")})
    return result


def _sealed_image(source: str) -> dict[str, Any] | None:
    """来源在封存映射里时返回封存的图片内容；不在映射里返回 None（走正常取图）。"""
    mapping = _VISION_IMAGE_MAP.get()
    if not mapping or source not in mapping:
        return None
    loaded = vision_store.load_image(mapping[source])
    if loaded is None:
        # 封存内容缺失或被改动：不能悄悄回到附件源重新取图，那会让回放输入悄悄变化。
        return {"status": "error", "error": f"封存图片缺失或内容校验失败（{str(mapping[source])[:12]}）"}
    data, media_type = loaded
    return {"status": "success", "data": data, "media_type": media_type}


def _load_and_store(source: str, mode: str, *, resolved: dict[str, Any] | None = None) -> dict[str, Any]:
    """取图 → 降采样 → 写入内容寻址存储。失败返回带 failure_type 的错误结果。"""
    if resolved is None:
        resolved = _resolve_source(source)
        if resolved.get("status") != "success":
            return {"status": "error", "failure_type": "source_unresolved",
                    "error": str(resolved.get("error") or "附件路径不可用")}
    image = _load_image_bytes(resolved, timeout=_request_timeout_seconds(mode))
    if image.get("status") != "success":
        return {"status": "error", "failure_type": "image_load_failed",
                "error": str(image.get("error") or "图片载荷构建失败")}
    data, media_type = _downscale(image["data"], image["media_type"])
    if len(data) > MAX_IMAGE_BYTES:
        return {"status": "error", "failure_type": "image_too_large",
                "error": f"图片超过 {MAX_IMAGE_BYTES // (1024 * 1024)}MB，未送模型"}
    identity = vision_store.store_image(data, media_type)
    return {"status": "success", "data": data, "media_type": media_type, **identity}


def _normalized_usage(raw_response: Any) -> dict[str, int]:
    """Token usage under one vocabulary for both wire protocols."""

    usage = raw_response.get("usage") if isinstance(raw_response, dict) else None
    if not isinstance(usage, dict):
        return {}
    input_tokens = usage.get("input_tokens", usage.get("prompt_tokens"))
    output_tokens = usage.get("output_tokens", usage.get("completion_tokens"))
    return {
        "input_tokens": int(input_tokens or 0),
        "output_tokens": int(output_tokens or 0),
    }


def _invoke_target(
    target: dict[str, str], image_url: str, prompt: str, timeout: float, task: str | None = None
) -> tuple[str, dict[str, Any]]:
    """经对话模型服务（llm_service）发图片消息：同一入口、同一 LLM_FALLBACKS 回退链路。

    协议（Anthropic 图片块 / OpenAI image_url）、网关会话头、思考开关都由各候选通道
    自己处理，适配器不直连端点。默认用对话模型；备用开关只是换到同一套通道配置里的
    另一条，仍然走这条链路。
    """

    messages = [
        {
            "role": "user",
            "content": [build_anthropic_image_block(image_url), {"type": "text", "text": prompt}],
        }
    ]
    response = _chat_with_image(
        messages,
        provider=str(target.get("provider") or ""),
        model=str(target.get("model") or ""),
        timeout=timeout,
        task=task,
    )
    raw_response = {
        "transport": "llm_service",
        "model": response.get("model"),
        "stop_reason": response.get("stop_reason"),
        "usage": response.get("usage"),
    }
    return _text_of_blocks(response.get("content")), raw_response


# ---- 在线文字识别（阿里云百炼 qwen-vl-ocr）与不带思考的水印识别 ----
# 只读水印日期/时刻的任务不必让多模态模型长篇思考：2026-12-20 用识别缓存里的真实照片实测，
# DeepSeek-V4.1-Flash 关闭思考后 48 张清洗照片、18 张组分站水印照片读出的日期时刻全部一致
# （只是日期写法有无补零、秒位有无的区别，规则解析两种都认），输出 token 从 1812~2541 降到 57、
# 507~889 降到 43。读数类提示词关闭思考会认不出校准照片（30 张里 7 张），不在此列。
# GLM-5.3-Flash 在 scnet 网关上关不掉思考（Anthropic / OpenAI 两种协议的开关参数都实测无效）。
WATERMARK_ONLY_TASKS = frozenset({
    "two_week_cleaning_photo_time",
    "halfyear_station_photo_date",
    "sup_watermark",
    # 多点校准曲线不做模态识别：只读水印日期，没有 OCR 就不调用任何模型。
    "multipoint_curve_photo_date",
})
# 配置了 OPS_AUDIT_OCR_API_KEY 时，这些只读日期/时刻的任务改用在线 OCR；组分站水印还要
# 地点和经纬度，继续用多模态模型。OCR 失败按识别失败留痕，不回退到多模态模型。
OCR_WATERMARK_TASKS = WATERMARK_ONLY_TASKS - {"sup_watermark"}
# 阿里云百炼（DashScope）OpenAI 兼容端点上的 qwen-vl-ocr：只做文字识别，不支持工具与系统提示词。
DASHSCOPE_OCR_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
OCR_INSTRUCTION = "Read all the text in this image."
_OCR_DATE_RE = re.compile(r"(20\d{2})[.\-/年](\d{1,2})[.\-/月](\d{1,2})日?")
_OCR_TIME_RE = re.compile(r"(?<!\d)(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\d)")
# "今日水印"等相机把时刻单独放在日期旁边一行（"10:06"），正文里独立的时刻行按它配对。
_OCR_STANDALONE_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
# 水印相机文字行的特征。照片里其他带日期的文字（屏幕、标牌、证书）没有这些词。
_OCR_WATERMARK_HINT_RE = re.compile(r"星期|周[一二三四五六日天]|经纬度|经度|纬度|地址|海拔|今日水印|打卡|[晴阴雨雪]")

OCRProvider = Callable[..., str]
# 评测回放与用例注入 OCR 应答的接缝（返回识别出的文字）；生产路径为空。
_OCR_CLIENT: ContextVar[OCRProvider | None] = ContextVar("ops_audit_ocr_client_override", default=None)


@contextmanager
def use_ocr_client(client: OCRProvider | None) -> Iterator[None]:
    """在当前上下文里换掉 OCR 调用（评测回放、用例）；退出后恢复。"""

    token = _OCR_CLIENT.set(client)
    try:
        yield
    finally:
        _OCR_CLIENT.reset(token)


def _ocr_config() -> dict[str, str]:
    """阿里云在线 OCR 的接入配置。密钥为空即未启用，水印任务照旧用多模态模型。"""

    return {
        "api_key": os.getenv("OPS_AUDIT_OCR_API_KEY", "").strip(),
        "url": os.getenv("OPS_AUDIT_OCR_BASE_URL", "").strip() or DASHSCOPE_OCR_URL,
        "model": os.getenv("OPS_AUDIT_OCR_MODEL", "").strip() or "qwen-vl-ocr",
    }


def ocr_enabled_for(task: str) -> bool:
    """这个识别任务是否走在线 OCR：只读日期/时刻的水印任务，且已配置 OCR 密钥（或注入了客户端）。"""

    config = _ocr_config()
    return task in OCR_WATERMARK_TASKS and bool(config["api_key"] or _OCR_CLIENT.get() is not None)


def _watermark_json_from_ocr(lines: list[str], confidence: Any) -> dict[str, Any]:
    """把 OCR 文字条整理成水印任务的识别结果；日期与时刻的语义仍由规则解析。

    日期只取带完整日期的文字行，时刻只从这些行（或标了"时间"的行）里取，避免把照片里其他
    文字上的时间（屏幕时钟、门牌号）当成打卡时刻。几行都带日期时，有水印特征词的优先，
    否则取最后一行——水印通常叠在照片底部。
    """

    dated = [line for line in lines if _OCR_DATE_RE.search(line)]
    preferred = [line for line in dated if _OCR_WATERMARK_HINT_RE.search(line)] or dated[-1:]
    # 时刻只从日期所在行取；取不到再配对整段文字里只写时刻的那一行（水印相机的排版，不是正文）。
    # 不从"营业时间 8:00-17:30"这类正文行兜底取时刻，那会把营业时间当成打卡时间。
    time_match = next((match for match in map(_OCR_TIME_RE.search, preferred) if match), None)
    if time_match is None:
        time_match = next((match for match in map(_OCR_STANDALONE_TIME_RE.match, lines) if match), None)
    date_match = next((match for match in map(_OCR_DATE_RE.search, preferred) if match), None)
    result: dict[str, Any] = {
        "watermark_text": "\n".join(preferred),
        "watermark_confidence": confidence,
        "ocr_text": lines,
    }
    if date_match:
        year, month, day = (int(part) for part in date_match.group(1, 2, 3))
        try:
            datetime(year, month, day)
        except ValueError:
            return result
        result["watermark_date"] = f"{year:04d}-{month:02d}-{day:02d}"
        if time_match:
            result["watermark_datetime"] = (
                f"{result['watermark_date']} {int(time_match.group(1)):02d}:{time_match.group(2)}:{time_match.group(3) or '00'}"
            )
    return result


def _invoke_ocr(data: bytes, media_type: str, *, timeout: float) -> tuple[str, dict[str, Any]]:
    """调阿里云 qwen-vl-ocr 读图上的文字，返回（水印任务 JSON 文本, 应答摘要）。失败抛错，由调用方记为识别失败。"""

    injected = _OCR_CLIENT.get()
    if injected is not None:
        text = injected(data, media_type=media_type)
    else:
        config = _ocr_config()
        payload = {
            "model": config["model"],
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": _data_url(data, media_type)}},
                {"type": "text", "text": OCR_INSTRUCTION},
            ]}],
        }
        response = requests.post(
            config["url"],
            headers={"Authorization": f"Bearer {config['api_key']}"},
            json=payload,
            timeout=timeout,
        )
        if response.status_code != 200:
            raise RuntimeError(f"在线OCR HTTP {response.status_code}：{response.text[:200]}")
        try:
            body = response.json()
        except ValueError as exc:
            raise RuntimeError(f"在线OCR应答不是JSON：{response.text[:200]}") from exc
        choice = (body.get("choices") or [{}])[0]
        text = str(((choice.get("message") or {}).get("content")) or "").strip()
        if not text:
            raise RuntimeError("在线OCR没有读出文字")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # qwen-vl-ocr 不给置信度：按"在线文字识别读得清楚"给整档置信度，规则的阈值门槛照常生效。
    confidence = 0.95 if lines else 0.0
    return (
        json.dumps(_watermark_json_from_ocr(lines, confidence), ensure_ascii=False),
        {"transport": "aliyun_ocr", "line_count": len(lines)},
    )


def _recognition_scope(task: str | None):
    """水印专用识别任务不带思考（flash 挡位）；其余识别任务沿用调用方的思考开关。

    识别任务跑在线程池里，会继承调用方（如定时任务的 auto 档位）的思考开关，不显式关掉的话
    读一张打卡照片也要先思考上千 token。
    """

    from contextlib import nullcontext

    from app.services.llm_service import llm_service

    if task not in WATERMARK_ONLY_TASKS:
        return nullcontext()
    return llm_service.use_model_tier("flash")


def _chat_with_image(
    messages: list[dict[str, Any]], *, provider: str, model: str, timeout: float, task: str | None = None
) -> dict[str, Any]:
    """同步等一次带图对话。视觉任务跑在线程池里，每次调用起私有事件循环。"""

    from app.services.llm_service import LLMService, llm_service
    from app.services.model_trajectory import trajectory_scope

    # 单候选的请求超时由实例承担；整条回退链另设总时长上限，兜住线程池里的工作线程。
    overall_timeout = timeout * 2

    async def call() -> dict[str, Any]:
        # 引擎用请求级状态（use_provider_model）为本次任务选定通道，而 LLMService() 的
        # 初始化会把请求级状态重置成默认通道。实例只在一次性上下文里构造，请求在本次调用
        # 自己的请求级上下文里发出：选定的通道与回退链路都不受影响，也不改写外层状态。
        with _recognition_scope(task):
            with llm_service.use_provider_model(provider, model):
                service = LLMService(request_timeout_seconds=timeout)
            with llm_service.use_provider_model(provider, model):
                try:
                    with trajectory_scope(source="ops_audit_visual"):
                        return await asyncio.wait_for(
                            service.chat_anthropic(messages=messages, temperature=service.temperature),
                            timeout=overall_timeout,
                        )
                finally:
                    await _release_anthropic_client(service)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(call())

    result: dict[str, Any] | None = None
    error: BaseException | None = None

    def runner() -> None:
        nonlocal result, error
        try:
            result = asyncio.run(call())
        except BaseException as exc:  # 异常交回调用线程原样抛出
            error = exc

    thread = threading.Thread(target=copy_context().run, args=(runner,), daemon=True)
    thread.start()
    thread.join(timeout=overall_timeout + 5)
    if thread.is_alive():
        raise TimeoutError(f"vision call exceeded {overall_timeout + 5:.0f}s")
    if error:
        raise error
    return result or {}


async def _release_anthropic_client(service: Any) -> None:
    """循环关闭前释放本次调用创建的异步客户端，避免连接滞留到循环之外。"""

    client = getattr(service, "anthropic_client", None)
    try:
        service.anthropic_client = None
    except Exception as exc:  # 释放失败不影响识别结果，但要留痕
        logger.warning("ops_audit_vision_client_reset_failed", error_type=type(exc).__name__, error=str(exc))
    close = getattr(client, "close", None)
    if not callable(close):
        return
    try:
        await close()
    except Exception as exc:
        logger.warning("ops_audit_vision_client_close_failed", error_type=type(exc).__name__, error=str(exc))


def _text_of_blocks(content: Any) -> str:
    """拼接对话返回里的文本块（SDK 对象与字典两种形态）。"""

    texts: list[str] = []
    for block in content or []:
        kind = block.get("type") if isinstance(block, dict) else getattr(block, "type", None)
        text = block.get("text") if isinstance(block, dict) else getattr(block, "text", None)
        if kind == "text" and text:
            texts.append(str(text))
    return "".join(texts)


def _normalize_mode(provider: str | None) -> str:
    value = str(provider or "general").strip().lower()
    if value in {"document", "table", "general", "flow_visual"}:
        return value
    return "general"


def _resolve_target(mode: str) -> dict[str, str]:
    from app.services.llm_service import llm_service

    return {
        "provider": llm_service.provider,
        "model": llm_service.model,
        "base_url": llm_service.base_url,
        "api_key": llm_service.api_key,
        "api_mode": str(getattr(llm_service, "api_mode", None) or "chat_completions"),
    }


def _public_target(target: dict[str, str]) -> dict[str, str]:
    return {key: target.get(key) or "" for key in ("provider", "model", "api_mode")}


def vision_target_override() -> tuple[str, str]:
    """审核专用视觉路由的备用开关（默认空＝沿用对话模型链路）。"""

    provider = os.getenv("OPS_AUDIT_VISION_PROVIDER", "").strip().lower()
    model = os.getenv("OPS_AUDIT_VISION_MODEL", "").strip()
    return provider, model


def _effective_target() -> dict[str, str]:
    """对话链路的当前通道，或 OPS_AUDIT_VISION_PROVIDER/_MODEL 指定的备用通道。"""

    target = _resolve_target("flow_visual")
    provider, model = vision_target_override()
    if provider:
        target["provider"] = provider
        target["model"] = model or target["model"]
    return target


def flow_visual_provider_summary() -> list[dict[str, Any]]:
    """Return the provider/model the visual checks will use.

    Defaults to the active task model chain; ``OPS_AUDIT_VISION_PROVIDER`` /
    ``OPS_AUDIT_VISION_MODEL`` pin a dedicated route instead (the engine wraps
    every task in ``use_provider_model`` so the request-scoped config follows).
    """

    target = _effective_target()
    return [{key: target[key] for key in ("provider", "model", "base_url")}]


def vision_target_summary() -> dict[str, str]:
    """调用目标的公开形态（协议、通道、模型，不含密钥与地址），写入审核信息。"""

    return _public_target(_effective_target())


def _request_timeout_seconds(mode: str) -> int:
    if mode != "flow_visual":
        return DEFAULT_TIMEOUT_SECONDS
    # 视觉超时与容差、并发一样是可调项：取当前上下文生效的参数（评测候选可覆盖）。
    try:
        return max(1, int(visual_profile()["timeout_seconds"]))
    except (TypeError, ValueError):
        return DEFAULT_FLOW_VISUAL_TIMEOUT_SECONDS


def _resolve_source(source: str) -> dict[str, Any]:
    text = str(source or "").strip()
    if not text:
        return {"status": "error", "error": "附件路径为空"}

    parsed = urlparse(text)
    if parsed.scheme in {"http", "https"}:
        return {"status": "success", "kind": "url", "url": text}

    path = Path(text).expanduser()
    if path.exists():
        return {"status": "success", "kind": "file", "path": str(path)}

    attachment_root = (
        os.getenv("OPS_ATTACHMENT_ROOT")
        or os.getenv("ATTACHMENT_ROOT")
        or getattr(settings, "ops_attachment_root", "")
        or getattr(settings, "attachment_root", "")
    )
    if attachment_root:
        rooted = Path(attachment_root).expanduser() / text.lstrip("/")
        if rooted.exists():
            return {"status": "success", "kind": "file", "path": str(rooted)}

    attachment_base_url = (
        os.getenv("OPS_ATTACHMENT_BASE_URL")
        or os.getenv("ATTACHMENT_BASE_URL")
        or getattr(settings, "ops_attachment_base_url", "")
        or getattr(settings, "attachment_base_url", "")
    )
    if attachment_base_url and text.startswith("/"):
        full_url = urljoin(attachment_base_url.rstrip("/") + "/", text.lstrip("/"))
        return {"status": "success", "kind": "url", "url": full_url}

    return {"status": "error", "error": f"文件不存在且未配置附件根路径/基础URL：{source}"}


def _build_image_url_payload(resolved: dict[str, Any]) -> dict[str, Any]:
    """Backward-compatible payload builder: returns a base64 data URL for the image."""

    image = _load_image_bytes(resolved, timeout=DEFAULT_TIMEOUT_SECONDS)
    if image.get("status") != "success":
        return {"status": "error", "error": str(image.get("error") or "图片载荷构建失败")}
    return {"status": "success", "url": _data_url(image["data"], image["media_type"])}


def _load_image_bytes(resolved: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    """取回附件的图片字节。图片一律本地取回；PDF 取首页渲染图。"""

    if resolved.get("kind") == "url" and resolved.get("url"):
        url = str(resolved["url"])
        if _looks_like_pdf_source(url):
            try:
                response = guarded_get(url, timeout=DEFAULT_TIMEOUT_SECONDS)
                response.raise_for_status()
            except requests.Timeout as exc:
                return {"status": "error", "error": f"下载PDF首页失败，请求超时：{exc}"}
            except requests.RequestException as exc:
                return {"status": "error", "error": f"下载PDF首页失败：{exc}"}
            except ValueError as exc:
                return {"status": "error", "error": f"PDF地址不可用：{exc}"}
            return _pdf_first_page_image(response.content)
        try:
            response = guarded_get(url, timeout=timeout)
            response.raise_for_status()
        except requests.Timeout as exc:
            return {"status": "error", "error": f"下载附件失败，请求超时：{exc}"}
        except requests.RequestException as exc:
            return {"status": "error", "error": f"下载附件失败：{exc}"}
        except ValueError as exc:
            # SSRF 守卫拒绝：地址指向受限网段或主机无法解析
            return {"status": "error", "error": f"附件地址不可用：{exc}"}
        data = response.content
        return {
            "status": "success", "data": data,
            "media_type": _sniff_media_type(data, vision_store.media_type_for(urlsplit(url).path)),
        }

    source_path = Path(str(resolved.get("path") or "")).expanduser()
    if not source_path.exists():
        return {"status": "error", "error": f"文件不存在：{source_path}"}
    if not source_path.is_file():
        return {"status": "error", "error": f"指定路径不是文件：{source_path}"}
    try:
        data = source_path.read_bytes()
    except Exception as exc:
        return {"status": "error", "error": f"读取文件失败：{exc}"}
    if _looks_like_pdf_source(str(source_path)):
        return _pdf_first_page_image(data)
    if not data:
        return {"status": "error", "error": f"图片内容为空：{source_path}"}
    return {"status": "success", "data": data, "media_type": _sniff_media_type(data, vision_store.media_type_for(source_path.name))}


def _sniff_media_type(data: bytes, fallback: str) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:2] == b"BM":
        return "image/bmp"
    return fallback


def _downscale(data: bytes, media_type: str) -> tuple[bytes, str]:
    """超过阈值的大图按长边降采样后重编码；参数与对话侧内联图片保持一致。"""

    # 复用对话侧的降采样实现（app/agent/runtime/multimodal.py），两条通路看到同一套参数。
    from app.agent.runtime.multimodal import DOWNSCALE_TRIGGER_BYTES, _downscale_image

    if len(data) <= DOWNSCALE_TRIGGER_BYTES:
        return data, media_type
    return _downscale_image(data, media_type)


def _data_url(data: bytes, media_type: str) -> str:
    return f"data:{media_type};base64,{base64.b64encode(data).decode('utf-8')}"


def _looks_like_pdf_source(source: str) -> bool:
    path = urlparse(str(source or "")).path or str(source or "")
    return path.lower().endswith(".pdf")


def _pdf_first_page_image(pdf_payload: bytes) -> dict[str, Any]:
    if not pdf_payload:
        return {"status": "error", "error": "PDF内容为空，无法识别首页"}
    try:
        import fitz

        doc = fitz.open(stream=pdf_payload, filetype="pdf")
        if doc.page_count < 1:
            doc.close()
            return {"status": "error", "error": "PDF没有可识别页面"}
        page = doc.load_page(0)
        matrix = fitz.Matrix(PDF_FIRST_PAGE_RENDER_DPI / 72, PDF_FIRST_PAGE_RENDER_DPI / 72)
        pixmap = page.get_pixmap(matrix=matrix, alpha=False)
        png_payload = pixmap.tobytes("png")
        doc.close()
    except Exception as exc:
        return {"status": "error", "error": f"PDF首页转图片失败：{exc}"}
    return {"status": "success", "data": png_payload, "media_type": "image/png"}


def _extract_service_error(raw_response: dict[str, Any]) -> str | None:
    code = raw_response.get("code")
    message = raw_response.get("message")

    if code and str(code).strip() not in {"", "Success", "200", "0"}:
        return f"{code}: {message or 'OCR 调用失败'}"

    output = raw_response.get("output", {})
    if isinstance(output, dict):
        finish_reason = output.get("finish_reason")
        if finish_reason and finish_reason != "stop":
            return f"OCR 未正常完成: {finish_reason}"

    return None


def _extract_json_from_text(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    if not stripped:
        return None
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped, flags=re.I)
        stripped = re.sub(r"\s*```$", "", stripped)
    try:
        parsed = json.loads(stripped)
    except Exception:
        match = re.search(r"\{.*\}", stripped, flags=re.S)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
        except Exception:
            return None
    return parsed if isinstance(parsed, dict) else None


def _estimate_confidence(text: str, raw_response: dict[str, Any]) -> float:
    if not text.strip():
        return 0.0

    output = raw_response.get("output", {})
    if isinstance(output, dict):
        choices = output.get("choices", [])
        if choices and isinstance(choices, list):
            first_choice = choices[0]
            if isinstance(first_choice, dict):
                finish_reason = first_choice.get("finish_reason", "")
                if finish_reason != "stop":
                    return 0.5

    data_size = len(text.strip())
    if data_size > 100:
        return 0.95
    if data_size > 20:
        return 0.9
    return 0.8


def _error_result(
    source: str,
    provider: str,
    message: str,
    *,
    raw_response: dict[str, Any] | None = None,
    failure_type: str = "",
) -> dict[str, Any]:
    result = {
        "provider": provider,
        "status": "error",
        "source": source,
        "text": "",
        "confidence": 0.0,
        "error": message,
        "failure_type": failure_type,
        "cache": "miss",
    }
    if raw_response is not None:
        result["raw_response"] = raw_response
    return result


def _failed(
    stats: VisionStats | None,
    task: str,
    result: dict[str, Any],
    outcome: str,
    *,
    latency_ms: float | None = None,
    error: str | None = None,
    usage: dict[str, int] | None = None,
) -> dict[str, Any]:
    if stats is not None:
        stats.record(outcome, task=task, latency_ms=latency_ms, usage=usage,
                     error=error or str(result.get("error") or ""))
    return result


def _record(
    outcome: str, *, task: str, latency_ms: float | None = None, cache: str | None = None,
    error: str | None = None, usage: dict[str, int] | None = None,
) -> None:
    stats = _VISION_STATS.get()
    if stats is not None:
        stats.record(outcome, task=task, latency_ms=latency_ms, cache=cache, error=error, usage=usage)


def _trim_process_cache() -> None:
    while len(_OCR_CACHE) > _OCR_CACHE_LIMIT:
        _OCR_CACHE.pop(next(iter(_OCR_CACHE)))


def _clip_error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:600]


def _failure_type(exc: BaseException) -> str:
    status = _status_code(exc)
    if status == 400:
        return "bad_request"
    if status == 401 or status == 403:
        return "auth_failed"
    if status == 429:
        return "rate_limited"
    if (
        status == 408
        or isinstance(exc, (requests.Timeout, asyncio.TimeoutError))
        or "timeout" in type(exc).__name__.lower()
    ):
        return "timeout"
    return "request_failed"


def _status_code(exc: BaseException) -> int | None:
    """HTTP 状态码：SDK/httpx 异常直接带；回退链全部失败时取最后一个候选的。"""

    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    if status is None:
        attempts = getattr(exc, "attempts", None)
        if isinstance(attempts, list) and attempts and isinstance(attempts[-1], dict):
            status = attempts[-1].get("status")
    return status if isinstance(status, int) else None


__all__ = [
    "DEFAULT_FLOW_VISUAL_TIMEOUT_SECONDS",
    "DEFAULT_PROMPT",
    "DEFAULT_TIMEOUT_SECONDS",
    "PREFLIGHT_TASK",
    "VisionStats",
    "extract_attachment_json",
    "extract_attachment_text",
    "flow_visual_provider_summary",
    "preflight_vision_target",
    "current_vision_client",
    "current_vision_stats",
    "use_vision_client",
    "use_vision_stats",
    "use_vision_image_map",
    "use_vision_call_guard",
    "use_vision_result_observer",
    "use_vision_cache_bypass",
    "vision_run_scope",
    "vision_target_override",
    "vision_target_summary",
    "vision_context",
    "enter_vision_context",
    "seal_image",
    "sealed_image",
]

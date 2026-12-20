import asyncio
import base64
from io import BytesIO

import fitz
import pytest
from PIL import Image

from app.services.ops_audit import vision_store
from app.services.ops_audit.semantic import ocr_adapter


def _write_pdf(path):
    doc = fitz.open()
    page = doc.new_page(width=240, height=120)
    page.insert_text((24, 60), "first page")
    doc.save(path)
    doc.close()


def _png_bytes(color=(200, 30, 30), size=(64, 48)):
    output = BytesIO()
    Image.new("RGB", size, color).save(output, format="PNG")
    return output.getvalue()


class _FakeLlmService:
    """Stand-in for llm_service inside the adapter's request-scoped target resolution."""

    provider = "go"
    model = "test-vision"
    base_url = "https://example.test/v1"
    api_key = "task-key"
    api_mode = "chat_completions"


def _use_fake_service(monkeypatch, **overrides):
    service = _FakeLlmService()
    for key, value in overrides.items():
        setattr(service, key, value)
    monkeypatch.setattr("app.services.llm_service.llm_service", service)
    return service


def _tmp_registry(monkeypatch, tmp_path):
    monkeypatch.setattr(vision_store, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(ocr_adapter, "_OCR_CACHE", {})
    return tmp_path


def _use_fake_chat(monkeypatch, text, **response):
    """替换"经对话模型服务读图"这一处接缝；解析、缓存、统计逻辑照常执行。"""

    calls = []

    def fake_chat(messages, *, provider, model, timeout, task=None):
        calls.append({"messages": messages, "provider": provider, "model": model, "timeout": timeout})
        return {
            "content": [{"type": "text", "text": text}],
            "model": model,
            "stop_reason": "end_turn",
            **response,
        }

    monkeypatch.setattr(ocr_adapter, "_chat_with_image", fake_chat)
    return calls


def _use_fake_llm_service(monkeypatch):
    """让对话模型服务不出网：记录调用时生效的通道，并返回一帧固定应答。"""

    seen = {"services": [], "clients": []}

    class _Client:
        closed = False

        async def close(self):
            self.closed = True

    class _Service:
        temperature = 0.3

        def __init__(self, *, request_timeout_seconds=None):
            self._request_timeout_seconds = request_timeout_seconds
            self.anthropic_client = _Client()
            seen["services"].append(self)
            seen["clients"].append(self.anthropic_client)

        async def chat_anthropic(self, messages, temperature=None, **kwargs):
            from app.services import llm_service as module

            seen["route"] = (module.llm_service.provider, module.llm_service.model)
            seen["request_fallbacks"] = module.llm_service.request_fallbacks
            seen["messages"] = messages
            seen["temperature"] = temperature
            seen["request_timeout_seconds"] = self._request_timeout_seconds
            return {
                "content": [{"type": "text", "text": '{"value": 7}'}],
                "model": "answering-model",
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 10, "output_tokens": 2},
            }

    monkeypatch.setattr("app.services.llm_service.LLMService", _Service)
    return seen


def test_build_image_payload_renders_url_pdf_first_page(tmp_path, monkeypatch):
    pdf_path = tmp_path / "cert.pdf"
    _write_pdf(pdf_path)

    class _Response:
        content = pdf_path.read_bytes()

        def raise_for_status(self):
            return None

    # 附件下载走带 SSRF 校验的 guarded_get；这里只替换下载本身，校验逻辑另有测试。
    monkeypatch.setattr(ocr_adapter, "guarded_get", lambda *args, **kwargs: _Response())

    payload = ocr_adapter._build_image_url_payload(
        {"status": "success", "kind": "url", "url": "http://example.test/cert.pdf"}
    )

    assert payload["status"] == "success"
    assert payload["url"].startswith("data:image/png;base64,")
    image_bytes = base64.b64decode(payload["url"].split(",", 1)[1])
    assert image_bytes.startswith(b"\x89PNG")


def test_visual_target_follows_active_llm_context(monkeypatch):
    _use_fake_service(monkeypatch)

    target = ocr_adapter._resolve_target("flow_visual")
    assert target == {
        "provider": "go",
        "model": "test-vision",
        "base_url": "https://example.test/v1",
        "api_key": "task-key",
        "api_mode": "chat_completions",
    }


def test_vision_target_override_is_opt_in(monkeypatch):
    _use_fake_service(monkeypatch)
    monkeypatch.delenv("OPS_AUDIT_VISION_PROVIDER", raising=False)
    monkeypatch.delenv("OPS_AUDIT_VISION_MODEL", raising=False)

    assert ocr_adapter.vision_target_override() == ("", "")
    assert ocr_adapter.flow_visual_provider_summary() == [
        {"provider": "go", "model": "test-vision", "base_url": "https://example.test/v1"}
    ]

    monkeypatch.setenv("OPS_AUDIT_VISION_PROVIDER", "Doubao")
    monkeypatch.setenv("OPS_AUDIT_VISION_MODEL", "vision-x")
    assert ocr_adapter.vision_target_override() == ("doubao", "vision-x")
    assert ocr_adapter.flow_visual_provider_summary()[0]["model"] == "vision-x"


def test_image_goes_inline_through_the_conversation_model(monkeypatch, tmp_path):
    _use_fake_service(monkeypatch, api_mode="anthropic_messages")
    _tmp_registry(monkeypatch, tmp_path)
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(_png_bytes())
    calls = _use_fake_chat(
        monkeypatch, '{"before_flow": 1.25}', model="answering-model", usage={"input_tokens": 1200, "output_tokens": 40}
    )

    result = ocr_adapter.extract_attachment_json(
        str(image_path), prompt="read", task="unit_probe", provider="flow_visual"
    )

    assert result["status"] == "success"
    assert result["data"] == {"before_flow": 1.25}
    image_block, text_block = calls[0]["messages"][0]["content"]
    # 图片以本地字节内联，不再把 http 地址交给模型端下载；协议转换由 llm_service 按候选通道处理。
    assert image_block["type"] == "image"
    assert image_block["source"]["type"] == "base64"
    assert image_block["source"]["media_type"] == "image/png"
    assert base64.b64decode(image_block["source"]["data"]) == _png_bytes()
    assert text_block == {"type": "text", "text": "read"}
    assert (calls[0]["provider"], calls[0]["model"]) == ("go", "test-vision")
    # 应答模型、结束原因与用量随原始响应带回：回退到别的候选、输出被截断都看得出来。
    assert result["raw_response"]["model"] == "answering-model"
    assert result["usage"] == {"input_tokens": 1200, "output_tokens": 40}
    assert result["image_sha256"] == vision_store.content_sha256(_png_bytes())


def test_chat_completions_mode_uses_the_same_conversation_entry(monkeypatch, tmp_path):
    _use_fake_service(monkeypatch)
    _tmp_registry(monkeypatch, tmp_path)
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(_png_bytes())
    calls = _use_fake_chat(monkeypatch, '{"ok": true}')

    result = ocr_adapter.extract_attachment_json(
        str(image_path), prompt="read", task="unit_probe", provider="flow_visual"
    )

    assert result["status"] == "success"
    assert result["data"] == {"ok": True}
    assert calls[0]["messages"][0]["content"][0]["type"] == "image"
    assert (calls[0]["provider"], calls[0]["model"]) == ("go", "test-vision")


def test_transport_calls_the_conversation_service_with_the_selected_route(monkeypatch):
    from app.services.llm_service import llm_service

    seen = _use_fake_llm_service(monkeypatch)
    encoded = base64.b64encode(_png_bytes()).decode("ascii")

    # 引擎为每个视觉任务选定的通道：默认是对话模型，评测备用开关可以换成别的通道。
    with llm_service.use_provider_model("go2", "pinned-model"):
        text, raw = ocr_adapter._invoke_target(
            {"provider": llm_service.provider, "model": llm_service.model},
            f"data:image/png;base64,{encoded}",
            "read",
            90,
        )
        assert (llm_service.provider, llm_service.model) == ("go2", "pinned-model")

    assert text == '{"value": 7}'
    assert raw == {
        "transport": "llm_service",
        "model": "answering-model",
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 10, "output_tokens": 2},
    }
    assert seen["route"] == ("go2", "pinned-model")
    # 选定通道之后仍是对话配置的回退链路，而不是把这一条通道固定死。
    assert seen["request_fallbacks"] is None
    assert seen["request_timeout_seconds"] == 90
    assert seen["messages"][0]["content"][0]["source"]["data"] == encoded


def test_transport_releases_its_client_before_the_loop_closes(monkeypatch):
    seen = _use_fake_llm_service(monkeypatch)

    ocr_adapter._chat_with_image([{"role": "user", "content": []}], provider="go", model="test-vision", timeout=5)

    service = seen["services"][-1]
    # 每次调用的私有事件循环结束前关掉客户端，连接不会滞留到循环之外。
    assert seen["clients"][-1].closed is True
    assert service.anthropic_client is None
    assert service._request_timeout_seconds == 5


def test_transport_also_works_on_a_running_event_loop(monkeypatch):
    seen = _use_fake_llm_service(monkeypatch)

    async def main():
        # 工具把审核放在 to_thread 里；若调用点本身在循环线程上，也不能让 asyncio.run 报错。
        return ocr_adapter._chat_with_image(
            [{"role": "user", "content": []}], provider="go", model="test-vision", timeout=5
        )

    response = asyncio.run(main())

    assert response["model"] == "answering-model"
    assert seen["route"] == ("go", "test-vision")


def test_persistent_cache_hit_skips_the_model_call(monkeypatch, tmp_path):
    _use_fake_service(monkeypatch)
    registry = _tmp_registry(monkeypatch, tmp_path)
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(_png_bytes())
    calls = _use_fake_chat(monkeypatch, '{"value": 42}')
    monkeypatch.setattr(ocr_adapter, "_OCR_CACHE", {})
    _use_fake_service(monkeypatch, api_mode="anthropic_messages")

    first = ocr_adapter.extract_attachment_json(
        str(image_path), prompt="read", task="unit_probe", provider="flow_visual"
    )
    monkeypatch.setattr(ocr_adapter, "_OCR_CACHE", {})  # 进程内缓存清空，只剩落盘缓存
    second = ocr_adapter.extract_attachment_json(
        str(image_path), prompt="read", task="unit_probe", provider="flow_visual"
    )

    assert first["cache"] == "miss"
    assert second["cache"] == "persistent"
    assert second["data"] == {"value": 42}
    assert len(calls) == 1
    assert list((registry / "ops_audit" / "vision" / "images").rglob("*.png"))
    assert list((registry / "ops_audit" / "vision" / "results").rglob("*.json"))


def test_persistent_cache_is_keyed_by_prompt(monkeypatch, tmp_path):
    _use_fake_service(monkeypatch, api_mode="anthropic_messages")
    _tmp_registry(monkeypatch, tmp_path)
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(_png_bytes())
    calls = _use_fake_chat(monkeypatch, '{"value": 1}')

    for prompt in ("prompt-a", "prompt-b"):
        ocr_adapter.extract_attachment_json(
            str(image_path), prompt=prompt, task="unit_probe", provider="flow_visual"
        )

    assert [call["messages"][0]["content"][1]["text"] for call in calls] == ["prompt-a", "prompt-b"]


def test_empty_answer_and_failures_are_not_cached(monkeypatch, tmp_path):
    _use_fake_service(monkeypatch, api_mode="anthropic_messages")
    registry = _tmp_registry(monkeypatch, tmp_path)
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(_png_bytes())
    _use_fake_chat(monkeypatch, "")

    ocr_adapter.extract_attachment_json(
        str(image_path), prompt="read", task="unit_probe", provider="flow_visual"
    )

    assert not list((registry / "ops_audit" / "vision" / "results").rglob("*.json"))


def test_injected_client_replaces_the_model_call(monkeypatch, tmp_path):
    _use_fake_service(monkeypatch)
    _tmp_registry(monkeypatch, tmp_path)
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(_png_bytes())
    seen = []

    def injected(source, *, prompt, task, mode):
        seen.append((source, prompt, task, mode))
        return {"status": "success", "text": '{"before_flow": 3}', "confidence": 0.9}

    with ocr_adapter.use_vision_client(injected):
        result = ocr_adapter.extract_attachment_json(
            str(image_path), prompt="p", task="unit_probe", provider="flow_visual"
        )

    assert result["data"] == {"before_flow": 3}
    assert seen == [(str(image_path), "p", "unit_probe", "flow_visual")]


def test_injected_client_calls_are_counted_in_run_stats(monkeypatch, tmp_path):
    """评测回放经注入点应答：请求数、失败、缓存命中与用量同样进本次运行的统计。"""
    _use_fake_service(monkeypatch)
    _tmp_registry(monkeypatch, tmp_path)
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(_png_bytes())

    def injected(source, *, prompt, task, mode):
        if prompt == "failed":
            return {"status": "error", "failure_type": "request_failed", "error": "boom", "latency_ms": 3.0}
        if prompt == "garbage":
            return {"status": "success", "text": "not json"}
        return {
            "status": "success",
            "text": '{"value": 1}',
            "latency_ms": 5.0,
            "usage": {"input_tokens": 10, "output_tokens": 2},
            "cache": "persistent",
        }

    with ocr_adapter.vision_run_scope() as stats, ocr_adapter.use_vision_client(injected):
        for prompt in ("cached", "failed", "garbage"):
            ocr_adapter.extract_attachment_json(
                str(image_path), prompt=prompt, task="unit_probe", provider="flow_visual"
            )

    snapshot = stats.snapshot()
    assert snapshot["calls"] == 3
    assert snapshot["success"] == 1
    assert snapshot["outcomes"] == {"success": 1, "request_failed": 1, "invalid_json": 1}
    assert snapshot["cache_hits"] == {"persistent": 1}
    assert snapshot["tokens"] == {"input_tokens": 10, "output_tokens": 2}
    # 带耗时的两次调用（缓存命中与失败）都进了分位统计；无效 JSON 的应答没有耗时字段。
    assert snapshot["latency_ms"]["count"] == 2
    assert snapshot["latency_ms"]["total"] == 8.0
    assert snapshot["preflight"] is None


def test_current_accessors_expose_the_context_seams(tmp_path):
    assert ocr_adapter.current_vision_client() is None
    assert ocr_adapter.current_vision_stats() is None

    def injected(source, *, prompt, task, mode):
        return {"status": "error", "error": "unused"}

    with ocr_adapter.vision_run_scope() as stats, ocr_adapter.use_vision_client(injected):
        assert ocr_adapter.current_vision_client() is injected
        assert ocr_adapter.current_vision_stats() is stats
        assert ocr_adapter.preflight_vision_target() == {"status": "skipped", "reason": "injected_client"}

    assert ocr_adapter.current_vision_client() is None
    assert ocr_adapter.current_vision_stats() is None


def test_invalid_json_answer_is_reported_as_failure(monkeypatch, tmp_path):
    _use_fake_service(monkeypatch, api_mode="anthropic_messages")
    _tmp_registry(monkeypatch, tmp_path)
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(_png_bytes())
    _use_fake_chat(monkeypatch, "not json")

    with ocr_adapter.vision_run_scope() as stats:
        result = ocr_adapter.extract_attachment_json(
            str(image_path), prompt="read", task="unit_probe", provider="flow_visual"
        )

    assert result["status"] == "error"
    assert result["failure_type"] == "invalid_json"
    snapshot = stats.snapshot()
    # 同一次请求只计一次，且不再留在 success 里。
    assert snapshot["calls"] == 1
    assert snapshot["success"] == 0
    assert snapshot["outcomes"] == {"invalid_json": 1}
    assert snapshot["failed_by_task"] == {"unit_probe": 1}


def test_run_stats_count_outcomes_and_cache_levels(monkeypatch, tmp_path):
    _use_fake_service(monkeypatch, api_mode="anthropic_messages")
    _tmp_registry(monkeypatch, tmp_path)
    missing = tmp_path / "missing.jpg"
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(_png_bytes())
    _use_fake_chat(monkeypatch, '{"value": 1}')

    with ocr_adapter.vision_run_scope() as stats:
        ocr_adapter.extract_attachment_json(str(missing), prompt="p", task="t", provider="flow_visual")
        ocr_adapter.extract_attachment_json(str(image_path), prompt="p", task="t", provider="flow_visual")
        monkeypatch.setattr(ocr_adapter, "_OCR_CACHE", {})
        ocr_adapter.extract_attachment_json(str(image_path), prompt="p", task="t", provider="flow_visual")

    snapshot = stats.snapshot()
    assert snapshot["calls"] == 3
    assert snapshot["outcomes"] == {"source_unresolved": 1, "success": 2}
    assert snapshot["cache_hits"] == {"persistent": 1}
    assert snapshot["failed_by_task"] == {"t": 1}
    assert snapshot["latency_ms"]["count"] == 1
    assert stats.snapshot()["calls"] == 3  # 统计范围之外不再累计


def test_model_service_failures_are_classified_and_not_retried(monkeypatch, tmp_path):
    from app.services.llm_failover import LLMFailoverError

    _use_fake_service(monkeypatch, api_mode="anthropic_messages")
    _tmp_registry(monkeypatch, tmp_path)
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(_png_bytes())
    attempts = []

    class _Rejected(Exception):
        status_code = 400

    def rejected(messages, **kwargs):
        attempts.append(kwargs)
        raise _Rejected("image not supported")

    monkeypatch.setattr(ocr_adapter, "_chat_with_image", rejected)

    def recognize():
        return ocr_adapter.extract_attachment_json(
            str(image_path), prompt="p", task="t", provider="flow_visual"
        )

    # 回退与重试都由对话模型服务负责；适配器只给最终失败归类，一次识别只占一条统计。
    assert recognize()["failure_type"] == "bad_request"
    assert len(attempts) == 1

    exhausted = LLMFailoverError([
        {"provider": "scnet", "model": "m", "reason": "overloaded", "status": 503, "error": "upstream down"},
        {"provider": "go2", "model": "m", "reason": "rate_limit", "status": 429, "error": "slow down"},
    ])

    def all_failed(messages, **kwargs):
        raise exhausted

    monkeypatch.setattr(ocr_adapter, "_chat_with_image", all_failed)
    result = recognize()
    assert result["failure_type"] == "rate_limited"
    assert "fallback candidates failed" in result["error"]

    def timed_out(messages, **kwargs):
        raise asyncio.TimeoutError()

    monkeypatch.setattr(ocr_adapter, "_chat_with_image", timed_out)
    assert recognize()["failure_type"] == "timeout"


def test_preflight_reports_why_the_chain_cannot_read_images(monkeypatch):
    _use_fake_service(monkeypatch)

    class _Rejected(Exception):
        status_code = 400

    def rejected(*args, **kwargs):
        raise _Rejected("image_url is not supported")

    monkeypatch.setattr(ocr_adapter, "_invoke_target", rejected)
    report = ocr_adapter.preflight_vision_target()
    assert report["status"] == "failed"
    assert report["failure_type"] == "bad_request"
    assert "image_url is not supported" in report["error"]
    assert report["target"] == {"provider": "go", "model": "test-vision", "api_mode": "chat_completions"}

    monkeypatch.setattr(ocr_adapter, "_invoke_target", lambda *args, **kwargs: ("7319", {}))
    assert ocr_adapter.preflight_vision_target()["status"] == "ok"

    # 文本模型"装作"读了图：数字对不上，一样判定失败。
    monkeypatch.setattr(ocr_adapter, "_invoke_target", lambda *args, **kwargs: ("我看不到图片", {}))
    assert ocr_adapter.preflight_vision_target()["failure_type"] == "image_not_read"


def test_preflight_probes_the_pinned_vision_target_not_the_dialog_chain(monkeypatch):
    """预检与实际识别同一目标：任务切到 GLM 后，OPS_AUDIT_VISION_* 固定的 DeepSeek 才是答题链路。"""
    _use_fake_service(monkeypatch)
    monkeypatch.delenv("OPS_AUDIT_VISION_PROVIDER", raising=False)
    monkeypatch.delenv("OPS_AUDIT_VISION_MODEL", raising=False)
    targets = []

    def record_target(_target, image_url, prompt, timeout):
        targets.append(dict(_target))
        return "7319", {}

    monkeypatch.setattr(ocr_adapter, "_invoke_target", record_target)

    monkeypatch.setenv("OPS_AUDIT_VISION_PROVIDER", "scnet")
    monkeypatch.setenv("OPS_AUDIT_VISION_MODEL", "DeepSeek-V4.1-Flash")
    assert ocr_adapter.preflight_vision_target()["status"] == "ok"
    assert targets[-1]["provider"] == "scnet"
    assert targets[-1]["model"] == "DeepSeek-V4.1-Flash"

    # 没有固定时预检跟随当前对话链路（任务作用域里的 GLM）
    monkeypatch.delenv("OPS_AUDIT_VISION_PROVIDER", raising=False)
    monkeypatch.delenv("OPS_AUDIT_VISION_MODEL", raising=False)
    assert ocr_adapter.preflight_vision_target()["status"] == "ok"
    assert targets[-1]["provider"] == "go"
    assert targets[-1]["model"] == "test-vision"


def test_preflight_is_skipped_for_injected_clients_and_missing_keys(monkeypatch):
    _use_fake_service(monkeypatch)

    def never(*args, **kwargs):  # pragma: no cover - 调用到即失败
        raise AssertionError("injected client must not hit the model")

    with ocr_adapter.use_vision_client(never):
        assert ocr_adapter.preflight_vision_target() == {"status": "skipped", "reason": "injected_client"}

    _use_fake_service(monkeypatch, api_key="")
    report = ocr_adapter.preflight_vision_target()
    assert report["status"] == "failed"
    assert report["failure_type"] == "missing_api_key"


def test_vision_store_round_trip_and_integrity(tmp_path, monkeypatch):
    monkeypatch.setattr(vision_store, "get_data_registry", lambda: tmp_path)
    payload = _png_bytes()

    identity = vision_store.store_image(payload, "image/png")
    assert identity["persisted"] is True
    assert vision_store.load_image(identity["sha256"]) == (payload, "image/png")
    assert vision_store.load_image("0" * 64) is None
    assert vision_store.load_image("not-a-digest") is None

    # 落盘文件被改坏：按哈希校验拒收，而不是把坏图送给模型。
    path = tmp_path / "ops_audit" / "vision" / "images" / identity["sha256"][:2] / f"{identity['sha256']}.png"
    path.write_bytes(b"tampered")
    assert vision_store.load_image(identity["sha256"]) is None


def test_vision_store_results_only_keep_success(tmp_path, monkeypatch):
    monkeypatch.setattr(vision_store, "get_data_registry", lambda: tmp_path)
    target = {"provider": "go", "model": "m", "api_mode": "chat_completions"}

    key = vision_store.result_key("a" * 64, "p", target, "t")
    assert key == vision_store.result_key("a" * 64, "p", target, "t")
    assert key != vision_store.result_key("a" * 64, "p", {**target, "model": "m2"}, "t")
    assert key != vision_store.result_key("b" * 64, "p", target, "t")

    vision_store.put_result(key, {"status": "error", "text": ""})
    vision_store.put_result(key, {"status": "success", "text": "  "})
    assert vision_store.get_result(key) is None

    vision_store.put_result(key, {"status": "success", "text": '{"value": 1}'})
    assert vision_store.get_result(key)["text"] == '{"value": 1}'

    monkeypatch.setenv("OPS_AUDIT_VISION_CACHE_ENABLED", "0")
    assert vision_store.get_result(key) is None
    assert vision_store.store_image(b"x", "image/png")["persisted"] is False


def test_downscale_and_media_sniff(monkeypatch, tmp_path):
    _use_fake_service(monkeypatch)
    assert ocr_adapter._sniff_media_type(b"\xff\xd8\xff\xe0", "image/png") == "image/jpeg"
    assert ocr_adapter._sniff_media_type(b"\x89PNG\r\n\x1a\n", "image/jpeg") == "image/png"
    assert ocr_adapter._sniff_media_type(b"????", "image/gif") == "image/gif"


def test_truncated_output_is_a_distinct_failure(monkeypatch, tmp_path):
    _use_fake_service(monkeypatch, api_mode="anthropic_messages")
    registry = _tmp_registry(monkeypatch, tmp_path)
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(_png_bytes())
    # 思考占满输出预算时的真实形态：JSON 在 max_tokens 处断掉。
    _use_fake_chat(monkeypatch, '{"value": 1', stop_reason="max_tokens", usage={"input_tokens": 900, "output_tokens": 4096})

    with ocr_adapter.vision_run_scope() as stats:
        result = ocr_adapter.extract_attachment_json(
            str(image_path), prompt="read", task="unit_probe", provider="flow_visual"
        )

    assert result["status"] == "error"
    assert result["failure_type"] == "output_truncated"
    assert "截断" in result["error"]
    assert stats.snapshot()["outcomes"] == {"output_truncated": 1}
    assert stats.snapshot()["tokens"] == {"input_tokens": 900, "output_tokens": 4096}
    assert not list((registry / "ops_audit" / "vision" / "results").rglob("*.json"))


def test_usage_is_normalized_for_both_protocols(monkeypatch, tmp_path):
    _use_fake_service(monkeypatch, api_mode="anthropic_messages")
    _tmp_registry(monkeypatch, tmp_path)
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(_png_bytes())
    _use_fake_chat(monkeypatch, '{"value": 1}', usage={"input_tokens": 1100, "output_tokens": 320})
    result = ocr_adapter.extract_attachment_json(
        str(image_path), prompt="read", task="unit_probe", provider="flow_visual"
    )
    assert result["usage"] == {"input_tokens": 1100, "output_tokens": 320}

    # 回退到 chat_completions 协议的候选时，用量是 OpenAI 词表。
    _use_fake_service(monkeypatch, api_mode="chat_completions")
    monkeypatch.setattr(ocr_adapter, "_OCR_CACHE", {})
    _use_fake_chat(monkeypatch, '{"value": 2}', usage={"prompt_tokens": 77, "completion_tokens": 21, "total_tokens": 98})
    result = ocr_adapter.extract_attachment_json(
        str(image_path), prompt="read", task="unit_probe", provider="flow_visual"
    )
    assert result["usage"] == {"input_tokens": 77, "output_tokens": 21}


def test_watermark_json_from_ocr_lines():
    def picked(lines):
        result = ocr_adapter._watermark_json_from_ocr(lines, 0.95)
        return result.get("watermark_date"), result.get("watermark_datetime")

    # 今日水印相机：时刻、日期、星期天气在同一行
    assert picked(["10:06 | 2026-12-14 星期一 晴 17℃", "中山市·云衢中学", "经纬度: 22.494523°N,113.516226°E"]) == (
        "2026-12-14", "2026-12-14 10:06:00")
    # 同一相机的另一种 OCR 排版：时刻单独一行，日期单独一行
    assert picked(["10:06", "中山市·云衢中学", "2026-12-14", "星期一 晴 17℃", "经纬度: 22.494523°N,113.516226°E"]) == (
        "2026-12-14", "2026-12-14 10:06:00")
    # 另一种水印相机：日期时刻在"时间："行
    assert picked(["经度：112.093424", "纬度：24.569341", "地址：广东省清远市", "时间：2026-12-17 12:17:49"]) == (
        "2026-12-17", "2026-12-17 12:17:49")
    # 点分日期、月日时不补零
    assert picked(["新湖街道站", "时间：2026.12.15 12:03", "地点：深圳市光明区"]) == ("2026-12-15", "2026-12-15 12:03:00")
    # 照片里其他文字上的时间不能当成打卡时刻：营业时间不是时刻行，也不是独立时刻行
    assert picked(["营业时间 8:00-17:30", "2026-12-16 星期三 阴 15℃", "中山市·怡景路"]) == ("2026-12-16", None)
    # 几行都带日期时取有水印特征词的那行，而不是屏幕上的日期
    assert picked(["2026-12-15 16:20", "08:48 | 2026-12-16 星期三 阴 15℃"]) == ("2026-12-16", "2026-12-16 08:48:00")
    # 没有日期的水印
    assert picked(["中山市·怡景路", "海拔：38.9米"]) == (None, None)


def test_ocr_is_off_until_a_key_or_an_injected_client_is_present(monkeypatch):
    monkeypatch.delenv("OPS_AUDIT_OCR_API_KEY", raising=False)
    assert ocr_adapter.ocr_enabled_for("two_week_cleaning_photo_time") is False

    monkeypatch.setenv("OPS_AUDIT_OCR_API_KEY", "dashscope-key")
    assert ocr_adapter.ocr_enabled_for("two_week_cleaning_photo_time") is True
    assert ocr_adapter.ocr_enabled_for("halfyear_station_photo_date") is True
    # 组分站水印还要地点和经纬度，读数类任务更不能只靠文字识别
    assert ocr_adapter.ocr_enabled_for("sup_watermark") is False
    assert ocr_adapter.ocr_enabled_for("gas_flow_display_value_RF_Q_GaseousFlowCheck") is False


def test_watermark_task_reads_through_ocr_and_other_tasks_stay_on_the_model(monkeypatch, tmp_path):
    monkeypatch.delenv("OPS_AUDIT_OCR_API_KEY", raising=False)
    _use_fake_service(monkeypatch, api_mode="anthropic_messages")
    _tmp_registry(monkeypatch, tmp_path)
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(_png_bytes())
    model_calls = _use_fake_chat(monkeypatch, '{"watermark_datetime": "2000-01-01 00:00:00"}')
    ocr_calls = []

    def fake_ocr(data, *, media_type):
        ocr_calls.append((len(data), media_type))
        return "\n".join(["10:06", "中山市·云衢中学", "2026-12-14", "星期一 晴 17℃", "今日水印"])

    with ocr_adapter.use_ocr_client(fake_ocr):
        result = ocr_adapter.extract_attachment_json(
            str(image_path), prompt="读取水印", task="two_week_cleaning_photo_time", provider="flow_visual"
        )
        ocr_adapter.extract_attachment_json(
            str(image_path), prompt="读取流量", task="gas_flow_display_value_RF_Q_GaseousFlowCheck", provider="flow_visual"
        )

    assert result["status"] == "success"
    assert result["provider"] == "aliyun-ocr"
    assert result["data"]["watermark_datetime"] == "2026-12-14 10:06:00"
    assert result["data"]["watermark_date"] == "2026-12-14"
    assert result["data"]["watermark_confidence"] == 0.95
    assert result["data"]["ocr_text"][0] == "10:06"
    assert len(ocr_calls) == 1 and ocr_calls[0][1] == "image/png"
    assert [call["messages"][0]["content"][1]["text"] for call in model_calls] == ["读取流量"]


def test_ocr_http_failure_is_recorded_as_a_recognition_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("OPS_AUDIT_OCR_API_KEY", "dashscope-key")
    _use_fake_service(monkeypatch, api_mode="anthropic_messages")
    registry = _tmp_registry(monkeypatch, tmp_path)
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(_png_bytes())
    model_calls = _use_fake_chat(monkeypatch, '{"watermark_datetime": "2000-01-01 00:00:00"}')
    posted = []

    class _Response:
        status_code = 401
        text = '{"error":"InvalidApiKey","message":"无效的API-key"}'

    def fake_post(url, **kwargs):
        posted.append((url, kwargs))
        return _Response()

    monkeypatch.setattr(ocr_adapter.requests, "post", fake_post)

    result = ocr_adapter.extract_attachment_json(
        str(image_path), prompt="读取水印", task="two_week_cleaning_photo_time", provider="flow_visual"
    )

    # 不回退到多模态模型：失败原样留痕，也不入缓存。
    assert result["status"] == "error"
    assert "401" in result["error"]
    assert model_calls == []
    assert not list((registry / "ops_audit" / "vision" / "results").rglob("*.json"))
    assert posted[0][0] == ocr_adapter.DASHSCOPE_OCR_URL
    assert posted[0][1]["headers"] == {"Authorization": "Bearer dashscope-key"}
    content = posted[0][1]["json"]["messages"][0]["content"]
    assert content[0]["type"] == "image_url" and content[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert content[1]["text"] == ocr_adapter.OCR_INSTRUCTION


def test_watermark_only_recognition_runs_without_thinking(monkeypatch):
    from app.services import llm_service as llm_service_module

    _use_fake_llm_service(monkeypatch)
    tiers = []
    real_scope = llm_service_module.llm_service.use_model_tier

    def recording_scope(tier, **kwargs):
        tiers.append(tier)
        return real_scope(tier, **kwargs)

    monkeypatch.setattr(llm_service_module.llm_service, "use_model_tier", recording_scope)
    messages = [{"role": "user", "content": []}]

    ocr_adapter._chat_with_image(messages, provider="go", model="m", timeout=5, task="two_week_cleaning_photo_time")
    ocr_adapter._chat_with_image(messages, provider="go", model="m", timeout=5, task="sup_watermark")
    ocr_adapter._chat_with_image(messages, provider="go", model="m", timeout=5, task="gas_flow_display_value_RF_Q")
    ocr_adapter._chat_with_image(messages, provider="go", model="m", timeout=5)  # 预检不带任务名

    assert tiers == ["flash", "flash"]

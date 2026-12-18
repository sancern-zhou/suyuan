import base64
import io
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from PIL import Image

from app.agent.core.planner import ReActPlanner
from app.agent.react_agent import ReActAgent
from app.agent.runtime.mode_capabilities import supports_native_multimodal
from app.agent.runtime.multimodal import build_anthropic_user_content
from app.services import bailian_multimodal
from app.services.llm_failover import classify_llm_failure, should_fallback
from app.services.llm_service import LLMService
from config.settings import Settings, settings

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_bailian_multimodal_download_timeout_is_not_provider_failure():
    failure = classify_llm_failure(
        RuntimeError("InvalidParameter: Download multimodal file timed out")
    )

    assert failure.reason == "media_fetch"
    assert should_fallback(failure) is False


def test_403_auth_failure_triggers_fallback():
    failure = classify_llm_failure(
        httpx.HTTPStatusError(
            "Client error '403 Forbidden' for url 'https://doubao.best/v1/chat/completions'",
            request=httpx.Request("POST", "https://doubao.best/v1/chat/completions"),
            response=httpx.Response(403),
        )
    )

    assert failure.reason == "auth"
    assert failure.status == 403
    assert should_fallback(failure) is True


def test_401_auth_failure_triggers_fallback():
    failure = classify_llm_failure(RuntimeError("401 unauthorized: invalid api key"))

    assert failure.reason == "auth"
    assert should_fallback(failure) is True


def test_event_loop_mismatch_is_local_runtime_and_does_not_cooldown_provider():
    """进程内多事件循环误用 asyncio 原语是本地故障：切换候选但不惩罚远端 provider。"""
    from app.services import llm_failover

    failure = classify_llm_failure(
        RuntimeError(
            "<asyncio.locks.Condition object at 0x0000028A81A056D0 [unlocked]> "
            "is bound to a different event loop"
        )
    )

    assert failure.reason == "local_runtime"
    assert should_fallback(failure) is True

    llm_failover._cooldowns.pop("scnet", None)
    try:
        llm_failover.mark_provider_cooldown("scnet", failure)
        assert llm_failover.get_cooldown_failure("scnet") is None
    finally:
        llm_failover._cooldowns.pop("scnet", None)


@pytest.mark.asyncio
async def test_planner_retries_bailian_media_fetch_failure_with_base64(tmp_path):
    image_path = tmp_path / "sample.png"
    image_path.write_bytes(b"\x89PNG\r\n\x1a\n")
    attachment = {
        "type": "image",
        "name": "sample.png",
        "local_path": str(image_path),
        "url": "https://gateway.example/signed/sample.png",
        "mime_type": "image/png",
    }

    class FakeLLMService:
        def __init__(self):
            self.calls = []

        async def chat_anthropic_streaming(self, **kwargs):
            self.calls.append(kwargs)
            # 首次按 URL 抓图失败；planner 改用内联 base64 后同协议流式重投成功。
            if len(self.calls) == 1:
                raise RuntimeError("InvalidParameter: Download multimodal file timed out")
            yield {
                "type": "content_block_start",
                "data": {"index": 0, "block": SimpleNamespace(type="text")},
            }
            yield {
                "type": "content_block_delta",
                "data": {
                    "index": 0,
                    "delta": SimpleNamespace(type="text_delta", text="看到了"),
                },
            }
            yield {"type": "content_block_stop", "data": {"index": 0}}
            yield {"type": "message_stop", "data": {}}

    fake_llm = FakeLLMService()
    planner = ReActPlanner(llm_client=fake_llm)
    user_content = build_anthropic_user_content("看图", [attachment])

    events = [
        event
        async for event in planner.think_and_action_streaming(
            query="看图",
            system_prompt="system",
            user_conversation="user",
            tools=[],
            iteration=1,
            mode="assistant",
            user_content=user_content,
            attachments=[attachment],
            llm_provider="bailian",
            llm_model="qwen3.8-max-preview",
        )
    ]

    assert [call["provider"] for call in fake_llm.calls] == ["bailian", "bailian"]
    retry_content = fake_llm.calls[1]["messages"][-1]["content"]
    assert retry_content[1]["source"]["type"] == "base64"
    assert any(event["type"] == "action" for event in events)


def test_mimo_anthropic_client_uses_sdk_api_key_authentication(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "mimo")
    monkeypatch.setattr(settings, "mimo_api_mode", "anthropic_messages")
    monkeypatch.setattr(
        settings,
        "mimo_base_url",
        "https://api.xiaomimimo.com/anthropic",
    )
    monkeypatch.setattr(settings, "mimo_api_key", "mimo-key")
    monkeypatch.setattr(settings, "mimo_model", "mimo-v2.5")

    captured = {}

    class FakeAsyncAnthropic:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(anthropic, "AsyncAnthropic", FakeAsyncAnthropic)

    service = LLMService()

    assert service.anthropic_client is not None
    assert captured["api_key"] == "mimo-key"
    assert captured["auth_token"] is None
    assert captured["base_url"] == "https://api.xiaomimimo.com/anthropic"
    assert "default_headers" not in captured


def test_deepseek_api_mode_setting_exists():
    assert settings.deepseek_api_mode == "chat_completions"


def test_bailian_settings_replace_all_qwen_settings(monkeypatch):
    # Assert against pristine defaults: the deployment .env (also loaded into
    # os.environ by app.db.database) overrides provider endpoints, so neither
    # the settings singleton nor a plain Settings() is a stable oracle.
    monkeypatch.delenv("BAILIAN_BASE_URL", raising=False)
    monkeypatch.delenv("BAILIAN_MODEL", raising=False)
    defaults = Settings(_env_file=None)
    assert not hasattr(defaults, "qwen_api_key")
    assert not hasattr(defaults, "qwen_base_url")
    assert not hasattr(defaults, "qwen_model")
    assert not hasattr(defaults, "qwen_api_mode")
    assert not hasattr(defaults, "qwen_vl_api_key")
    assert not hasattr(defaults, "qwen_vl_base_url")
    assert not hasattr(defaults, "qwen_vl_model")
    assert not hasattr(defaults, "qwen_vision_model")
    assert defaults.bailian_base_url == (
        "https://token-plan.cn-beijing.maas.aliyuncs.com/apps/anthropic"
    )
    assert defaults.bailian_model == "qwen3.8-max"
    assert not hasattr(defaults, "bailian_vision_model")


@pytest.mark.parametrize("provider", ["qwen", "qwen_vl"])
def test_llm_service_rejects_retired_qwen_providers(monkeypatch, provider):
    monkeypatch.setattr(settings, "llm_provider", provider)

    with pytest.raises(ValueError, match=f"Unsupported LLM provider: {provider}"):
        LLMService()


def test_llm_service_loads_bailian_anthropic_config(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "bailian")
    monkeypatch.setattr(settings, "bailian_api_key", "bailian-key")
    monkeypatch.setattr(
        settings,
        "bailian_base_url",
        "https://bailian.example/apps/anthropic",
    )
    monkeypatch.setattr(settings, "bailian_model", "qwen3.8-max-preview")

    service = LLMService()

    assert service.provider == "bailian"
    assert service.api_mode == "anthropic_messages"
    assert service.api_key == "bailian-key"
    assert service.base_url == "https://bailian.example/apps/anthropic"
    assert service.model == "qwen3.8-max-preview"
    assert service.anthropic_client is not None


def test_llm_service_loads_doubao_chat_completions_config(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "doubao")
    monkeypatch.setattr(settings, "doubao_api_key", "doubao-key")
    monkeypatch.setattr(settings, "doubao_base_url", "https://doubao.best/v1")
    monkeypatch.setattr(settings, "doubao_model", "gpt-5.6-luna")
    monkeypatch.setattr(settings, "doubao_api_mode", "chat_completions")

    service = LLMService()

    assert service.provider == "doubao"
    assert service.api_mode == "chat_completions"
    assert service.api_key == "doubao-key"
    assert service.base_url == "https://doubao.best/v1"
    assert service.model == "gpt-5.6-luna"
    assert service._get_request_config()[0] == "https://doubao.best/v1/chat/completions"


def test_llm_service_loads_scnet_anthropic_config(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "scnet")
    monkeypatch.setattr(settings, "scnet_api_key", "scnet-key")
    monkeypatch.setattr(
        settings,
        "scnet_base_url",
        "https://api.scnet.cn/api/llm/anthropic",
    )
    monkeypatch.setattr(settings, "scnet_model", "Qwen3.8-Max")
    monkeypatch.setattr(settings, "scnet_api_mode", "anthropic_messages")

    service = LLMService()

    assert service.provider == "scnet"
    assert service.api_mode == "anthropic_messages"
    assert service.api_key == "scnet-key"
    assert service.base_url == "https://api.scnet.cn/api/llm/anthropic"
    assert service.model == "Qwen3.8-Max"
    assert service.anthropic_client is not None


def test_settings_exposes_scnet_provider_config():
    configured = Settings(
        llm_provider="scnet",
        scnet_api_key="scnet-key",
    ).get_llm_config()

    assert configured == {
        "provider": "scnet",
        "api_key": "scnet-key",
        "base_url": "https://api.scnet.cn/api/llm/anthropic",
        "model": "Qwen3.8-Max",
        "api_mode": "anthropic_messages",
    }


def test_llm_service_loads_scnet2_anthropic_config(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "scnet2")
    monkeypatch.setattr(settings, "scnet2_api_key", "scnet2-key")
    monkeypatch.setattr(
        settings,
        "scnet2_base_url",
        "https://api.scnet.cn/api/llm/anthropic",
    )
    monkeypatch.setattr(settings, "scnet2_model", "DeepSeek-V4.1-Flash")
    monkeypatch.setattr(settings, "scnet2_api_mode", "anthropic_messages")

    service = LLMService()

    assert service.provider == "scnet2"
    assert service.api_mode == "anthropic_messages"
    assert service.api_key == "scnet2-key"
    assert service.base_url == "https://api.scnet.cn/api/llm/anthropic"
    assert service.model == "DeepSeek-V4.1-Flash"
    assert service.anthropic_client is not None


def test_settings_exposes_scnet2_provider_config():
    configured = Settings(
        llm_provider="scnet2",
        scnet2_api_key="scnet2-key",
    ).get_llm_config()

    assert configured == {
        "provider": "scnet2",
        "api_key": "scnet2-key",
        "base_url": "https://api.scnet.cn/api/llm/anthropic",
        "model": "DeepSeek-V4.1-Flash",
        "api_mode": "anthropic_messages",
    }


@pytest.mark.asyncio
async def test_chat_delegates_anthropic_mode_provider_to_anthropic_path(monkeypatch):
    """anthropic_messages 模式的 provider 走 chat() 时必须委托 anthropic 路径。

    修复前 chat() 无条件拼 {base_url}/chat/completions，scnet 网关对该路径返回
    401，导致 scnet/scnet2 在简化聊天接口上永远失败并烧穿整条回退链。
    """
    from app.services import llm_failover

    monkeypatch.setattr(settings, "llm_provider", "scnet")
    monkeypatch.setattr(settings, "scnet_api_key", "scnet-key")
    monkeypatch.setattr(
        settings, "scnet_base_url", "https://api.scnet.cn/api/llm/anthropic"
    )
    monkeypatch.setattr(settings, "scnet_model", "DeepSeek-V4.1-Flash")
    monkeypatch.setattr(settings, "scnet_api_mode", "anthropic_messages")
    monkeypatch.setattr(settings, "llm_fallbacks", "")
    llm_failover._cooldowns.pop("scnet", None)

    service = LLMService()

    captured = {}

    class FakeTextBlock:
        type = "text"
        text = "可用"

    class FakeUsage:
        input_tokens = 3
        output_tokens = 2

    class FakeResponse:
        content = [FakeTextBlock()]
        model = "DeepSeek-V4.1-Flash"
        usage = FakeUsage()
        stop_reason = "end_turn"

    class FakeMessages:
        async def create(self, **kwargs):
            captured.update(kwargs)
            return FakeResponse()

    class FakeAnthropicClient:
        messages = FakeMessages()

    service.anthropic_client = FakeAnthropicClient()

    chat_completions_urls = []

    class BlockedTransport:
        async def handle_async_request(self, request):
            chat_completions_urls.append(str(request.url))
            raise AssertionError(
                "chat() 不应为 anthropic 模式 provider 发起 chat_completions 请求"
            )

    original_async_client = httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        kwargs["transport"] = BlockedTransport()
        return original_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", fake_async_client)

    result = await service.chat([{"role": "user", "content": "hi"}], max_tokens=64)

    assert result == "可用"
    assert captured["model"] == "DeepSeek-V4.1-Flash"
    assert chat_completions_urls == []





@pytest.mark.parametrize(
    "mode",
    [
        "assistant",
        "expert",
        "query",
        "report",
        "ops",
        "graph",
        "custom",
        "memory_consolidator",
        "deliberation_monitoring",
        "future_mode",
        "",
        None,
    ],
)
def test_every_agent_mode_uses_normal_auto_chain(mode):
    assert supports_native_multimodal(mode) is True
    assert ReActAgent._select_auto_profile(mode) is None


@pytest.mark.parametrize("tier", ["flash", "pro"])
def test_removed_multimodal_profile_does_not_override_model_tier(monkeypatch, tier):
    """挡位改制后 flash/pro 共用主配置链，不再解析专用模型链。"""
    service = LLMService()
    monkeypatch.setattr(
        settings,
        f"llm_{tier}_models",
        "deepseek/deepseek-v4-flash",
    )
    expected = (service.provider, service.model)

    with service.use_model_tier(tier):
        assert (service.provider, service.model) == expected
        assert service.request_fallbacks is None


def test_inherited_chain_takes_priority_over_multimodal_profile(monkeypatch):
    service = LLMService()
    monkeypatch.setattr(service, "_load_provider_config", lambda: None)

    with service.use_provider_chain(
        "bailian",
        "qwen3.8-max-preview",
        "agnes/agnes-2.0-flash,mimo/mimo-v2.5",
    ):
        with service.use_auto_profile("multimodal"):
            assert service.resolve_model_chain("multimodal") == (
                "bailian",
                "qwen3.8-max-preview",
                "agnes/agnes-2.0-flash,mimo/mimo-v2.5",
            )


@pytest.mark.asyncio
async def test_call_sub_agent_inherits_chain_and_propagates_failure(monkeypatch):
    from app.tools.agent_tools.call_sub_agent import CallSubAgentTool

    class RecordingService:
        active_chain = None

        @contextmanager
        def use_provider_chain(self, provider, model, fallbacks):
            self.active_chain = (provider, model, fallbacks)
            try:
                yield
            finally:
                self.active_chain = None

    child_service = RecordingService()

    class FakeReActAgent:
        def __init__(self, **kwargs):
            self.planner = SimpleNamespace(llm_service=child_service)

        async def analyze(self, **kwargs):
            assert child_service.active_chain == (
                "bailian",
                "qwen3.8-max-preview",
                "agnes/agnes-2.0-flash,mimo/mimo-v2.5",
            )
            if False:
                yield {}

    monkeypatch.setattr("app.agent.react_agent.ReActAgent", FakeReActAgent)
    tool = CallSubAgentTool()
    monkeypatch.setattr(tool, "_update_session", lambda **kwargs: None)
    tool_executor = SimpleNamespace(
        tool_registry={},
        llm_model_chain=(
            "bailian",
            "qwen3.8-max-preview",
            "agnes/agnes-2.0-flash,mimo/mimo-v2.5",
        ),
    )
    context = SimpleNamespace(
        manual_mode="ops",
        llm_planner=SimpleNamespace(
            llm_service=SimpleNamespace(
                provider="default",
                model="default-model",
                request_fallbacks=None,
            )
        ),
        tool_executor=tool_executor,
    )

    result = await tool.execute(
        context=context,
        target_mode="ops",
        goal="复核工单",
        force_new_session=True,
    )

    assert result["status"] == "failed"
    assert result["success"] is False
    assert result["result"] == "子Agent未返回结果"








@pytest.mark.parametrize("raises", [False, True])
def test_model_tier_closes_temporary_client_on_exit(monkeypatch, raises):
    service = LLMService()
    original_client = service.anthropic_client
    scheduled_to_close = []
    monkeypatch.setattr(
        settings,
        "llm_flash_models",
        "bailian/qwen3.6-flash,mimo/mimo-v2.5",
    )
    monkeypatch.setattr(
        service,
        "_schedule_anthropic_client_close",
        scheduled_to_close.append,
    )

    if raises:
        with pytest.raises(RuntimeError, match="request failed"):
            with service.use_model_tier("flash"):
                temporary_client = service.anthropic_client
                raise RuntimeError("request failed")
    else:
        with service.use_model_tier("flash"):
            temporary_client = service.anthropic_client

    # 挡位改制后 flash 复用主配置链：不新建临时 client，故无需关闭调度
    assert scheduled_to_close == []
    assert service.anthropic_client is original_client


def test_opencode_go_headers_require_session_and_user_agent(monkeypatch):
    service = LLMService()
    monkeypatch.setattr(settings, "go_api_key", "go-key")
    service.provider = "go"
    service._load_provider_config()

    _, default_headers = service._get_request_config()
    assert default_headers["x-opencode-session"].startswith("suyuan-")
    assert default_headers["User-Agent"] == "suyuan-agent/1.0"

    with service.use_opencode_session("sess-123"):
        _, headers = service._get_request_config()
        assert headers["x-opencode-session"] == "sess-123"
        assert headers["User-Agent"] == "suyuan-agent/1.0"

    _, after_headers = service._get_request_config()
    assert after_headers["x-opencode-session"].startswith("suyuan-")


def test_second_opencode_go_plan_uses_go_gateway_headers(monkeypatch):
    service = LLMService()
    monkeypatch.setattr(settings, "go2_api_key", "go2-key")
    monkeypatch.setattr(settings, "go2_base_url", "https://go2.example/v1")
    monkeypatch.setattr(settings, "go2_model", "deepseek-v4.1-flash")
    monkeypatch.setattr(settings, "go2_api_mode", "chat_completions")
    service.provider = "go2"
    service._load_provider_config()

    assert service.api_key == "go2-key"
    assert service.base_url == "https://go2.example/v1"
    assert service.model == "deepseek-v4.1-flash"
    assert service.api_mode == "chat_completions"

    _, default_headers = service._get_request_config()
    assert default_headers["x-opencode-session"].startswith("suyuan-")
    assert default_headers["User-Agent"] == "suyuan-agent/1.0"

    with service.use_opencode_session("sess-go2"):
        _, headers = service._get_request_config()
        assert headers["x-opencode-session"] == "sess-go2"
        assert headers["User-Agent"] == "suyuan-agent/1.0"


def test_non_go_providers_do_not_send_opencode_headers():
    service = LLMService()

    with service.use_opencode_session("sess-123"):
        _, headers = service._get_request_config()

    assert "x-opencode-session" not in headers
    assert "User-Agent" not in headers


def test_ocr_configuration_follows_global_bailian_model(monkeypatch):
    from app.services.ops_audit.semantic import ocr_adapter

    monkeypatch.setenv("BAILIAN_API_KEY", "bailian-key")
    monkeypatch.setattr(settings, "bailian_model", "global-auto-model")

    class _Service:
        provider = "bailian"
        model = "global-auto-model"
        base_url = "https://example.test/anthropic"
        api_key = "bailian-key"

    monkeypatch.setattr(ocr_adapter, "settings", settings)
    monkeypatch.setattr("app.services.llm_service.llm_service", _Service())
    assert ocr_adapter._resolve_target("flow_visual")["api_key"] == "bailian-key"
    assert ocr_adapter._resolve_target("flow_visual")["model"] == "global-auto-model"


def test_visual_runtimes_use_expected_ocr_backend():
    # 知识库扫描件 OCR 走配置化的多模态模型；运维审核图片走 Bailian/Mimo。
    multimodal_runtime_files = [
        "backend/app/knowledge_base/document_processor.py",
        "backend/app/tools/utility/parse_pdf_tool.py",
    ]
    bailian_runtime_files = [
        "backend/app/services/ops_audit/semantic/ocr_adapter.py",
        "backend/app/tools/utility/analyze_image_tool.py",
    ]

    for relative_path in multimodal_runtime_files:
        source = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
        assert "bailian_multimodal" in source or "KNOWLEDGE_BASE_OCR" in source, relative_path
        assert "call_aliyun_ocr" not in source, relative_path
        assert "bailian_vision_model" not in source, relative_path
        assert "BAILIAN_VISION_MODEL" not in source, relative_path

    for relative_path in bailian_runtime_files:
        source = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
        assert "bailian" in source.lower() or "mimo" in source.lower(), relative_path


def test_obsolete_batch_ozone_report_script_is_removed():
    assert not (REPO_ROOT / "backend/scripts/batch_ozone_report_processor.py").exists()


def test_ocr_adapter_hands_the_mimo_target_to_llm_service(tmp_path, monkeypatch):
    from app.services.ops_audit import vision_store
    from app.services.ops_audit.semantic import ocr_adapter

    monkeypatch.setattr(vision_store, "get_data_registry", lambda: tmp_path)
    image_path = tmp_path / "sample.png"
    image_path.write_bytes(b"fake-image-bytes")
    captured = {}

    def fake_chat(messages, *, provider, model, timeout):
        captured.update(provider=provider, model=model, messages=messages)
        return {"content": [{"type": "text", "text": "Mimo结果"}], "model": model, "stop_reason": "end_turn"}

    monkeypatch.setattr(ocr_adapter, "_chat_with_image", fake_chat)

    result = ocr_adapter._call_vision_model(
        str(image_path),
        target={
            "provider": "mimo",
            "model": "mimo-v2.5",
            "base_url": "https://mimo.example/v1",
            "api_key": "mimo-key",
            "api_mode": "chat_completions",
        },
        mode="flow_visual",
        prompt="识别图片",
        task="flow",
    )

    assert result["status"] == "success"
    assert result["text"] == "Mimo结果"
    # OpenAI 协议的通道同样经对话模型服务发出：适配器只交出选定的通道，协议转换在服务内按候选完成。
    assert (captured["provider"], captured["model"]) == ("mimo", "mimo-v2.5")
    assert captured["messages"][0]["content"][0]["type"] == "image"
    assert captured["messages"][0]["content"][1] == {"type": "text", "text": "识别图片"}


@pytest.mark.parametrize("tier", ["flash", "pro"])
def test_model_tiers_share_primary_chain(monkeypatch, tier):
    """挡位改制后不再按挡位切链：主配置原样保留，仅思考开关不同。"""
    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    monkeypatch.setattr(settings, "bailian_api_key", "bailian-key")
    monkeypatch.setattr(settings, f"llm_{tier}_models", "bailian/qwen3.6-flash,mimo/mimo-v2.5")

    service = LLMService()

    with service.use_model_tier(tier):
        assert service.provider == "deepseek"
        assert service.model == settings.deepseek_model
        assert service.request_fallbacks is None


def test_balanced_model_tier_no_longer_rotates_chain(monkeypatch):
    """挡位改制后同一链上无轮换需求：balanced 选择退化为普通挡位绑定。"""
    service = LLMService()
    monkeypatch.setattr(
        settings,
        "llm_flash_models",
        "alpha/model-a,beta/model-b,gamma/model-c",
    )
    expected = (service.provider, service.model, service.request_fallbacks)

    selections = []
    for _ in range(4):
        with service.use_balanced_model_tier("flash"):
            selections.append(
                (service.provider, service.model, service.request_fallbacks)
            )

    assert selections == [expected] * 4


def test_balanced_model_tier_keeps_nested_affinity(monkeypatch):
    service = LLMService()
    monkeypatch.setattr(
        settings,
        "llm_flash_models",
        "affinity-a/model-a,affinity-b/model-b,affinity-c/model-c",
    )
    monkeypatch.setattr(service, "_load_provider_config", lambda: None)
    service.anthropic_client = None

    with service.use_balanced_model_tier("flash"):
        outer = (service.provider, service.model, service.request_fallbacks)
        with service.use_balanced_model_tier("flash"):
            nested = (service.provider, service.model, service.request_fallbacks)

    assert nested == outer


def test_bailian_multimodal_uses_native_anthropic_image_blocks(monkeypatch):
    captured = {}

    class FakeMessages:
        def create(self, **kwargs):
            captured["request"] = kwargs
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text="识别结果")],
                model_dump=lambda: {"content": [{"type": "text", "text": "识别结果"}]},
            )

    class FakeAnthropic:
        def __init__(self, **kwargs):
            captured["client"] = kwargs
            self.messages = FakeMessages()

        def close(self):
            return None

    monkeypatch.setattr(bailian_multimodal, "Anthropic", FakeAnthropic)

    text, _ = bailian_multimodal.call_bailian_vision_sync(
        image_url="data:image/png;base64,YWJj",
        prompt="识别文字",
        api_key="secret",
        base_url="https://bailian.example/apps/anthropic",
        model="qwen3.8-max-preview",
        timeout=30,
    )

    assert text == "识别结果"
    assert captured["request"]["messages"][0]["content"][0] == {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": "YWJj"},
    }
    # SDK 0.39 的 messages.create 没有 thinking 形参：顶层传入会抛 TypeError。
    # 思考开关必须走 extra_body，否则思考型模型把输出预算耗在思考块上。
    assert "thinking" not in captured["request"]
    assert captured["request"]["extra_body"] == {"thinking": {"type": "disabled"}}


def test_bailian_multimodal_normalizes_jpg_and_bmp_media_types():
    jpg = bailian_multimodal.build_anthropic_image_block(
        "data:image/jpg;base64,YWJj"
    )
    assert jpg["source"]["media_type"] == "image/jpeg"

    image = Image.new("RGB", (2, 2), "white")
    buffer = io.BytesIO()
    image.save(buffer, format="BMP")
    bmp_data = base64.b64encode(buffer.getvalue()).decode("ascii")

    bmp = bailian_multimodal.build_anthropic_image_block(
        f"data:image/bmp;base64,{bmp_data}"
    )

    assert bmp["source"]["media_type"] == "image/png"
    assert base64.b64decode(bmp["source"]["data"]).startswith(b"\x89PNG")





@pytest.mark.asyncio
async def test_document_processor_uses_configured_model_tier(monkeypatch):
    from app.knowledge_base import document_processor

    captured = {}

    class FakeLLMService:
        @contextmanager
        def use_balanced_model_tier(self, tier):
            captured["tier"] = tier
            captured["selector"] = "balanced"
            yield

        def use_model_tier(self, tier):
            raise AssertionError("knowledge-base parsing must use balanced tier routing")

        async def chat_anthropic(self, **kwargs):
            captured.update(kwargs)
            return {
                "content": [SimpleNamespace(type="text", text='[{"title":"片段"}]')]
            }

    monkeypatch.setattr(settings, "knowledge_base_llm_model_tier", "flash")
    monkeypatch.setattr(document_processor, "llm_service", FakeLLMService())
    processor = document_processor.DocumentProcessor.__new__(
        document_processor.DocumentProcessor
    )

    result = await processor._call_online_llm("请分块")

    assert result == '[{"title":"片段"}]'
    assert captured["tier"] == "flash"
    assert captured["selector"] == "balanced"
    assert captured["messages"] == [{"role": "user", "content": "请分块"}]
    assert "内容保真与版式校正分块助手" in captured["system"]
    assert "禁止总结" in captured["system"]
    assert "只允许修复确定的错误断行、公式和表格排版" in captured["system"]
    assert captured["max_tokens"] == 128000


def test_all_qwen_visual_runtimes_are_migrated_to_bailian():
    runtime_files = [
        "backend/app/services/tenders/llm.py",
        "backend/app/tools/utility/analyze_image_tool.py",
    ]
    for relative_path in runtime_files:
        source = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
        assert "QWEN_" not in source, relative_path
        assert "qwen_vl" not in source.lower(), relative_path
        assert "qwen-vl" not in source.lower(), relative_path
        assert "dashscope.aliyuncs.com/compatible-mode" not in source, relative_path

    for relative_path in runtime_files:
        source = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
        assert "BAILIAN_" in source or "bailian" in source.lower(), relative_path


def test_env_templates_document_doubao_mode_priorities():
    template_priorities = {
        "backend/.env.example": (
            "BAILIAN_MODEL=qwen3.8-max",
            "LLM_PRO_MODELS=bailian/deepseek-v4-pro",
        ),
        "backend/.env.template": (
            "BAILIAN_MODEL=qwen3.8-max",
            "LLM_PRO_MODELS=bailian/deepseek-v4-pro",
        ),
        "backend/.env.production.template": (
            "BAILIAN_MODEL=qwen3.8-max-preview",
            "LLM_PRO_MODELS=doubao/gpt-5.6-luna",
        ),
    }
    for relative_path, expected in template_priorities.items():
        source = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
        assert "LLM_PROVIDER=doubao" in source
        assert "DOUBAO_BASE_URL=https://doubao.best/v1" in source
        assert "DOUBAO_MODEL=gpt-5.6-luna" in source
        assert "DOUBAO_API_MODE=chat_completions" in source
        assert "LLM_FLASH_MODELS=doubao/gpt-5.6-luna" in source
        for marker in expected:
            assert marker in source, (relative_path, marker)
        assert "LLM_MULTIMODAL_MODELS=" not in source
        assert "QWEN_VL_API_KEY" not in source


def test_legacy_text_qwen_runtime_branches_are_removed():
    backend_root = Path(__file__).resolve().parents[1]
    for relative_path in [
        "app/api/knowledge_qa.py",
        "app/agent/core/planner.py",
    ]:
        source = (backend_root / relative_path).read_text(encoding="utf-8")
        assert 'provider == "qwen"' not in source

    proxy_source = (backend_root / "app/proxy_server.py").read_text(
        encoding="utf-8"
    )
    assert "API_BASE_URL" not in proxy_source
    assert "chat/completions" not in proxy_source


def test_llm_service_loads_deepseek_api_mode(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    monkeypatch.setattr(settings, "deepseek_api_mode", "chat_completions")
    monkeypatch.setattr(
        settings,
        "deepseek_base_url",
        "http://ds.local.ai:30080/compatible-mode/v1",
    )
    monkeypatch.setattr(settings, "deepseek_api_key", "api-key")
    monkeypatch.setattr(settings, "deepseek_model", "DeepSeek-V4-Flash")

    service = LLMService()

    assert service.provider == "deepseek"
    assert service.api_mode == "chat_completions"
    assert service.anthropic_client is None
    assert service.base_url == "http://ds.local.ai:30080/compatible-mode/v1"


@pytest.mark.asyncio
async def test_chat_anthropic_uses_chat_completions_when_api_mode_enabled(monkeypatch):
    # 本用例验证非流式 JSON 响应解析：关闭 stream_collect（默认开启会把
    # stream=false 请求也走流式采集路径）
    monkeypatch.setattr(settings, "llm_chat_completions_stream_collect", False)
    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    monkeypatch.setattr(settings, "deepseek_api_mode", "chat_completions")
    monkeypatch.setattr(
        settings,
        "deepseek_base_url",
        "http://ds.local.ai:30080/compatible-mode/v1",
    )
    monkeypatch.setattr(settings, "deepseek_api_key", "api-key")
    monkeypatch.setattr(settings, "deepseek_model", "DeepSeek-V4-Flash")

    captured = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("Authorization")
        captured["json"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": "DeepSeek-V4-Flash",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "reasoning_content": "fast reasoning",
                            "content": "你好",
                        },
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 4},
            },
        )

    transport = httpx.MockTransport(handler)
    original_async_client = httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        kwargs["transport"] = transport
        return original_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", fake_async_client)

    service = LLMService()
    result = await service.chat_anthropic(
        messages=[{"role": "user", "content": "你好"}],
        tools=None,
        temperature=0.2,
        system="你是助手",
    )

    assert captured["url"] == (
        "http://ds.local.ai:30080/compatible-mode/v1/chat/completions"
    )
    assert captured["authorization"] == "Bearer api-key"
    assert captured["json"]["model"] == "DeepSeek-V4-Flash"
    assert captured["json"]["messages"][0] == {"role": "system", "content": "你是助手"}
    assert captured["json"]["stream"] is False
    assert result["content"] == [
        {"type": "thinking", "thinking": "fast reasoning"},
        {"type": "text", "text": "你好"},
    ]
    assert result["stop_reason"] == "end_turn"


@pytest.mark.asyncio
async def test_chat_anthropic_streaming_uses_chat_completions_events(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    monkeypatch.setattr(settings, "deepseek_api_mode", "chat_completions")
    monkeypatch.setattr(
        settings,
        "deepseek_base_url",
        "http://ds.local.ai:30080/compatible-mode/v1",
    )
    monkeypatch.setattr(settings, "deepseek_api_key", "api-key")
    monkeypatch.setattr(settings, "deepseek_model", "DeepSeek-V4-Flash")

    captured = {}
    stream_body = (
        'data: {"choices":[{"delta":{"reasoning_content":"Need"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"你好"},"finish_reason":"stop"}],'
        '"usage":{"prompt_tokens":3,"completion_tokens":4}}\n\n'
        "data: [DONE]\n\n"
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["json"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, content=stream_body.encode("utf-8"))

    transport = httpx.MockTransport(handler)
    original_async_client = httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        kwargs["transport"] = transport
        return original_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", fake_async_client)

    service = LLMService()
    events = [
        event
        async for event in service.chat_anthropic_streaming(
            messages=[{"role": "user", "content": "你好"}],
            tools=None,
            temperature=0.2,
            system="你是助手",
        )
    ]

    assert captured["url"] == (
        "http://ds.local.ai:30080/compatible-mode/v1/chat/completions"
    )
    assert captured["json"]["stream"] is True
    assert captured["json"]["stream_options"] == {"include_usage": True}
    assert events[0]["type"] == "message_start"
    assert any(event["type"] == "content_block_delta" for event in events)
    assert events[-2] == {
        "type": "message_delta",
        "data": {"stop_reason": "end_turn", "usage": {"input_tokens": 3, "output_tokens": 4}},
    }
    assert events[-1] == {"type": "message_stop", "data": {}}


def test_env_example_documents_deepseek_v4_chat_completions():
    env_example = (REPO_ROOT / "backend/.env.example").read_text(encoding="utf-8")

    assert "DEEPSEEK_API_MODE=chat_completions" in env_example
    assert "DEEPSEEK_BASE_URL=https://api.deepseek.com/v1" in env_example
    assert "DEEPSEEK_MODEL=deepseek-chat" in env_example


def test_chat_completions_payload_uses_tool_choice_without_prompt_guardrails(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "agnes")
    monkeypatch.setattr(settings, "agnes_api_mode", "chat_completions")
    monkeypatch.setattr(settings, "agnes_api_key", "api-key")
    monkeypatch.setattr(settings, "agnes_model", "agnes-2.0-flash")

    service = LLMService()
    payload = service._build_chat_completions_payload(
        messages=[{"role": "user", "content": "生成图表"}],
        tools=[
            {
                "name": "create_business_chart",
                "description": "Create a chart",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "data": {"type": "object"},
                    },
                    "required": ["title", "data"],
                },
            }
        ],
        max_tokens=1024,
        temperature=0.2,
        system="你是助手",
        stream=True,
    )

    assert payload["tool_choice"] == "auto"
    assert payload["tools"][0]["function"]["name"] == "create_business_chart"
    assert payload["messages"][0] == {"role": "system", "content": "你是助手"}


@pytest.mark.asyncio
async def test_chat_completions_retries_malformed_tool_arguments_with_named_tool_choice(monkeypatch):
    monkeypatch.setattr(settings, "llm_chat_completions_stream_collect", False)
    monkeypatch.setattr(settings, "llm_provider", "agnes")
    monkeypatch.setattr(settings, "agnes_api_mode", "chat_completions")
    monkeypatch.setattr(settings, "agnes_base_url", "https://apihub.agnes-ai.com/v1")
    monkeypatch.setattr(settings, "agnes_api_key", "api-key")
    monkeypatch.setattr(settings, "agnes_model", "agnes-2.0-flash")

    captured_payloads = []

    async def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(payload)
        if len(captured_payloads) == 1:
            return httpx.Response(
                200,
                json={
                    "model": "agnes-2.0-flash",
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "tool_calls": [
                                    {
                                        "id": "call_bad",
                                        "type": "function",
                                        "function": {
                                            "name": "create_business_chart",
                                            "arguments": "{",
                                        },
                                    }
                                ]
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 4},
                },
            )
        return httpx.Response(
            200,
            json={
                "model": "agnes-2.0-flash",
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "call_ok",
                                    "type": "function",
                                    "function": {
                                        "name": "create_business_chart",
                                        "arguments": '{"title":"AQI","data":{}}',
                                    },
                                }
                            ]
                        },
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 6},
            },
        )

    transport = httpx.MockTransport(handler)
    original_async_client = httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        kwargs["transport"] = transport
        return original_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", fake_async_client)

    service = LLMService()
    result = await service.chat_anthropic(
        messages=[{"role": "user", "content": "生成图表"}],
        tools=[
            {
                "name": "create_business_chart",
                "description": "Create a chart",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "data": {"type": "object"},
                    },
                    "required": ["title", "data"],
                },
            }
        ],
        temperature=0.2,
        system="你是助手",
    )

    assert len(captured_payloads) == 2
    assert captured_payloads[0]["tool_choice"] == "auto"
    assert captured_payloads[0]["messages"][0] == {"role": "system", "content": "你是助手"}
    assert captured_payloads[1]["tool_choice"] == {
        "type": "function",
        "function": {"name": "create_business_chart"},
    }
    assert captured_payloads[1]["messages"][0] == {"role": "system", "content": "你是助手"}
    assert result["stop_reason"] == "tool_use"
    assert result["content"][0].type == "tool_use"
    assert result["content"][0].input == {"title": "AQI", "data": {}}


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("provider", ["scnet", "deepseek"])
def test_deepseek_thinking_parameter_respects_gateway(provider, streaming):
    service = LLMService.__new__(LLMService)
    service.provider = provider
    service.model = "DeepSeek-V4-Flash-0731"
    messages = [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "previous reasoning"},
            {"type": "text", "text": "Hello"},
        ]},
        {"role": "user", "content": "hello again"},
    ]
    params = service._build_anthropic_api_params(
        messages=messages, tools=None, max_tokens=64,
        temperature=0.3, system=None, streaming=streaming,
    )
    if provider == "scnet":
        assert "thinking" not in params.get("extra_body", {})
    else:
        assert params["extra_body"]["thinking"] == {"type": "disabled"}
    assert "thinking" not in params
    assert all(
        block.get("type") != "thinking"
        for message in params["messages"]
        if isinstance(message["content"], list)
        for block in message["content"]
    )
    assert messages[1]["content"][0]["type"] == "thinking"

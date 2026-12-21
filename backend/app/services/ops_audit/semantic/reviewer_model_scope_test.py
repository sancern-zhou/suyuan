"""语义复核通道固定（OPS_AUDIT_SEMANTIC_PROVIDER/_MODEL）的行为用例。"""

from app.services.llm_service import LLMService, llm_service
from app.services.ops_audit.semantic import reviewer


class _FakeService:
    captured = []

    def __init__(self, *, request_timeout_seconds=None):
        # 请求级状态下，单例的 provider/model 就是本次调用实际使用的通道
        type(self).captured.append((llm_service.provider, llm_service.model))

    async def call_llm_with_json_response(self, *, prompt, max_retries=1):
        return {"value": 7}


def test_semantic_override_pins_the_model(monkeypatch):
    monkeypatch.setenv("OPS_AUDIT_SEMANTIC_PROVIDER", "scnet")
    monkeypatch.setenv("OPS_AUDIT_SEMANTIC_MODEL", "DeepSeek-V4.1-Flash")
    monkeypatch.setattr(reviewer, "LLMService", _FakeService)

    assert reviewer._run_async_llm_json("判断") == {"value": 7}
    # 作用域内新建的服务实例读到的通道是被固定的，而不是任务作用域里的其他模型
    assert _FakeService.captured[-1] == ("scnet", "DeepSeek-V4.1-Flash")
    monkeypatch.delenv("OPS_AUDIT_SEMANTIC_PROVIDER", raising=False)
    monkeypatch.delenv("OPS_AUDIT_SEMANTIC_MODEL", raising=False)


def test_semantic_override_off_keeps_current_chain(monkeypatch):
    monkeypatch.delenv("OPS_AUDIT_SEMANTIC_PROVIDER", raising=False)
    monkeypatch.delenv("OPS_AUDIT_SEMANTIC_MODEL", raising=False)
    monkeypatch.setattr(reviewer, "LLMService", _FakeService)

    before = (LLMService().provider, LLMService().model)
    reviewer._run_async_llm_json("判断")
    assert _FakeService.captured[-1] == before

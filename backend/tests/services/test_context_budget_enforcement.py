"""最终请求预算硬校验的分类接线（本地拦截 → 统一溢出恢复链）。

锁定的行为：
- `ContextBudgetExceeded` 按类型归为 context_overflow，不依赖错误文本；
- 候选回退层因此不会把同一份超限负载再投给下一个候选；
- 规划器不会对确定被本地拦截的请求做流式重投。
"""

from app.agent.core.planner import ReActPlanner
from app.agent.workflow.model_failure_policy import CONTEXT_EXCEEDED, resolve_model_failure_policy
from app.services.llm_failover import classify_llm_failure
from app.utils.token_budget import ContextBudgetExceeded


def _budget_error() -> ContextBudgetExceeded:
    return ContextBudgetExceeded(
        available_input_tokens=100_000,
        provider="deepseek",
        model="deepseek-v4-flash",
        estimated_tokens=120_000,
        input_limit=100_000,
        context_window=128_000,
        output_limit=8192,
        reserved_output_tokens=8192,
    )


def test_budget_exceeded_classified_as_context_overflow():
    assert classify_llm_failure(_budget_error()).reason == "context_overflow"
    assert resolve_model_failure_policy(_budget_error()).action == CONTEXT_EXCEEDED


def test_planner_does_not_retry_local_budget_rejection():
    assert ReActPlanner._is_local_budget_exceeded(_budget_error()) is True
    assert ReActPlanner._is_local_budget_exceeded(RuntimeError("other failure")) is False


def test_estimate_ignores_base64_payload_and_reserves_media_cost():
    """1MB base64 图片不能被当作几十万文本 token 误判超限。"""
    from app.utils.token_budget import estimate_final_request_input_tokens

    base64_payload = "A" * 1_000_000
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "看图"},
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": base64_payload,
                    },
                },
            ],
        }
    ]
    estimated = estimate_final_request_input_tokens(messages, model="deepseek-v4-flash")
    assert estimated < 5000


def test_estimate_tolerates_list_typed_json_schema_type():
    """JSON Schema 可空联合 "type": ["string", "null"] 不能令预算估算崩溃。

    曾因对 set 做成员检查时哈希 list 抛 TypeError: unhashable type: 'list'，
    含此类工具 schema 的会话每次 LLM 调用都失败（2026-12-08 线上对话不可用）。
    """
    from app.utils.token_budget import estimate_final_request_input_tokens

    tools = [
        {
            "name": "manage_scheduled_tasks",
            "description": "定时任务管理",
            "input_schema": {
                "type": "object",
                "properties": {
                    "skill_id": {"type": ["string", "null"], "description": "技能 ID"},
                },
            },
        }
    ]
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "查一下"},
                {"type": "image_url", "image_url": {"url": "https://example.com/a.png", "detail": "high"}},
            ],
        }
    ]
    with_image = estimate_final_request_input_tokens(messages, tools=tools, model="deepseek-v4-flash")
    without_image = estimate_final_request_input_tokens(
        [{"role": "user", "content": [{"type": "text", "text": "查一下"}]}],
        tools=tools, model="deepseek-v4-flash",
    )
    # 图片识别未被破坏："detail":"high" 的图片按 1024 计入媒体成本
    assert with_image - without_image >= 1024


def test_output_limits_never_inflate_implicit_default():
    """预算机制只收敛显式上限；未指定时发送端保持 None、预留默认额度。"""
    from app.services.llm_service import DEFAULT_OUTPUT_RESERVE_TOKENS, LLMService
    from app.utils.token_budget import ModelBudget

    budget = ModelBudget(
        "deepseek", "deepseek-v4", 128_000, 128_000, 8192, 1280, 102_400
    )
    sent, reserve = LLMService._resolve_output_limits(budget, None, None)
    assert sent is None
    assert reserve == min(DEFAULT_OUTPUT_RESERVE_TOKENS, 8192)

    sent, reserve = LLMService._resolve_output_limits(budget, 32000, None)
    assert sent == 8192 and reserve == 8192  # 显式值按模型上限收敛

    sent, reserve = LLMService._resolve_output_limits(budget, None, 4096)
    assert sent == 4096 and reserve == 4096


def test_builtin_profiles_can_be_disabled_for_unknown_models(monkeypatch):
    """关闭内置档案后未知模型一律用全局窗口，不按名字猜测。"""
    from app.utils.token_budget import resolve_model_budget
    from config.settings import settings

    monkeypatch.setattr(settings, "llm_context_window_tokens", 300_000)
    monkeypatch.setattr(settings, "llm_model_budgets", {})
    monkeypatch.setattr(settings, "llm_model_budgets_use_builtin_profiles", False)

    unknown = resolve_model_budget("custom", "custom-model-x")
    assert unknown.context_window == 300_000

    monkeypatch.setattr(settings, "llm_model_budgets_use_builtin_profiles", True)
    known = resolve_model_budget("deepseek", "deepseek-v4-flash")
    assert known.context_window == 1_000_000

    monkeypatch.setattr(settings, "llm_model_budgets", {"deepseek-v4-flash": {"context_window": 64000}})
    explicit = resolve_model_budget("deepseek", "deepseek-v4-flash")
    assert explicit.context_window == 64_000  # 显式配置优先于内置档案

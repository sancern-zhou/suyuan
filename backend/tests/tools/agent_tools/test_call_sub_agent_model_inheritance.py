from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.tools.agent_tools.call_sub_agent import CallSubAgentTool


class _RecordingLLMService:
    def __init__(self) -> None:
        self.provider = "default"
        self.model = "default-model"
        self.request_fallbacks = "default/fallback"
        self.active_chain = None
        self.entered_chains = []

    @contextmanager
    def use_provider_chain(self, provider, model, fallbacks):
        chain = (provider, model, fallbacks)
        self.entered_chains.append(chain)
        self.active_chain = chain
        try:
            yield
        finally:
            self.active_chain = None


def _context(parent_llm_service, model_chain=None):
    tool_executor = SimpleNamespace(tool_registry={})
    if model_chain is not None:
        tool_executor.llm_model_chain = model_chain
    return SimpleNamespace(
        manual_mode="ops",
        llm_planner=SimpleNamespace(llm_service=parent_llm_service),
        tool_executor=tool_executor,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("target_mode", ["ops", "office"])
@pytest.mark.parametrize("client_channel", ["web", "app"])
async def test_sub_agent_explicitly_inherits_parent_model_chain(monkeypatch, target_mode, client_channel):
    # 本用例只验证模型链继承：把助手单次委派白名单固定为包含被测目标，不受部署项目
    # 声明的重任务白名单影响（项目声明 assistant_sub_agent_modes 后 office 不可单次委派）。
    monkeypatch.setattr(
        "app.agent.workflow.delegation.assistant_sub_agent_mode_list",
        lambda: ["ops", "office"],
    )
    parent_service = SimpleNamespace(
        provider="bailian",
        model="deepseek-v4-pro",
        request_fallbacks="agnes/agnes-2.0-flash,minimax/MiniMax-M3",
    )
    child_service = _RecordingLLMService()

    class FakeReActAgent:
        def __init__(self, **kwargs):
            self.planner = SimpleNamespace(llm_service=child_service)
            if target_mode == "office":
                assert set(kwargs["tool_registry"]) == {"execute_python"}

        async def analyze(self, **kwargs):
            assert kwargs["manual_mode"] == target_mode
            assert kwargs["runtime_metadata"]["client_channel"] == client_channel
            assert child_service.active_chain == (
                "bailian",
                "deepseek-v4-pro",
                "agnes/agnes-2.0-flash,minimax/MiniMax-M3",
            )
            yield {"type": "agent_finish", "answer": "复核完成", "data": {}}

    monkeypatch.setattr("app.agent.react_agent.ReActAgent", FakeReActAgent)
    tool = CallSubAgentTool()
    monkeypatch.setattr(tool, "_update_session", lambda **kwargs: None)
    monkeypatch.setattr(tool, "_persist_workflow_snapshot", lambda **kwargs: None)
    monkeypatch.setattr(tool, "_persist_turn_start", lambda **kwargs: None)
    context = _context(
            parent_service,
            model_chain=(
                "bailian",
                "deepseek-v4-pro",
                "agnes/agnes-2.0-flash,minimax/MiniMax-M3",
            ),
        )
    context.runtime_metadata = {"client_channel": client_channel}
    if target_mode == "office":
        context.manual_mode = "assistant"
        context.tool_executor.delegation_tool_registry = {
            "execute_python": object(), "execute_postgres_sql_query": object(),
            "call_sub_agent": object(), "create_report_package": object(),
        }
    result = await tool.execute(
        context=context,
        target_mode=target_mode,
        goal="复核工单",
        force_new_session=True,
    )

    assert result["success"] is True
    assert child_service.entered_chains == [
        (
            "bailian",
            "deepseek-v4-pro",
            "agnes/agnes-2.0-flash,minimax/MiniMax-M3",
        )
    ]


@pytest.mark.asyncio
async def test_sub_agent_internal_failure_is_returned_as_tool_failure(monkeypatch):
    child_service = _RecordingLLMService()

    class FakeReActAgent:
        def __init__(self, **kwargs):
            self.planner = SimpleNamespace(llm_service=child_service)

        async def analyze(self, **kwargs):
            if False:
                yield {}

    monkeypatch.setattr("app.agent.react_agent.ReActAgent", FakeReActAgent)
    tool = CallSubAgentTool()
    monkeypatch.setattr(tool, "_update_session", lambda **kwargs: None)

    result = await tool.execute(
        context=_context(
            SimpleNamespace(
                provider="bailian",
                model="qwen3.8-max-preview",
                request_fallbacks="mimo/mimo-v2.5",
            )
        ),
        target_mode="ops",
        goal="复核工单",
        force_new_session=True,
    )

    assert result["status"] == "failed"
    assert result["success"] is False
    assert result["result"] == "子Agent未返回结果"

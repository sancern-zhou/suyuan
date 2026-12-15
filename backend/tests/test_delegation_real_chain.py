"""Delegation lineage through the REAL execution chain.

Production code under test:
``CallSubAgentTool.execute`` → ``_execute_foreground_as_subagent`` →
``_execute_foreground`` → child ``ReActAgent.analyze`` → ``AgentRuntime.run``
(trajectory scope inheritance) → ``trace_model_call`` capture.

Mocked surfaces are limited to external model and business IO:
- the HTTP send of the model call (``LLMService._chat_completions_stream``),
  with ``api_mode`` pinned to ``chat_completions``; the decorated
  ``chat_anthropic_streaming`` and the trajectory capture stay real;
- session persistence: ``call_sub_agent.session_manager``, child session DB
  (``ReActAgent._get_or_create_session``), ``SessionMemory`` dirs, and the PG
  advisory lock inside ``serialize_agent_session``;
- the session resource service.
"""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.agent.evaluation.context_assessment import assess_context_run
from app.services import model_trajectory as trajectory
from app.services.context_trajectory import ContextTrajectoryStore, capture_context_step
from app.services.model_trajectory import ModelTrajectoryStore

PARENT_SESSION = "parent-real-session"
PARENT_RUN = "parent-real-run"


class FakeSessionManager:
    """In-memory stand-in for the DB-backed session transcript store."""

    def __init__(self):
        self.sessions = {}

    def get_session(self, session_id):
        return self.sessions.get(session_id)

    def save_session(self, session, update_timestamp=False):
        self.sessions[session.session_id] = session
        return True

    def save_session_metadata(self, session, update_timestamp=False):
        self.sessions[session.session_id] = session
        return True

    def append_session_transcript(self, session, update_timestamp=False):
        self.sessions[session.session_id] = session
        return True

    def find_latest_session(self, parent_mode=None, child_mode=None):
        return None


def _patch_llm_stream(monkeypatch):
    from app.services import llm_service as llm_module
    from app.services.chat_completions_adapter import AttrDict
    from app.services.llm_service import LLMService

    async def fake_stream(self, **kwargs):
        # 事件形状对齐 ChatCompletionsStreamAdapter 的真实输出：
        # data.block / data.delta 是 AttrDict（下游按属性访问 .type 等）。
        yield {"type": "message_start", "data": {"usage": {}}}
        yield {"type": "content_block_start",
               "data": {"index": 0, "block": AttrDict({"type": "text", "text": ""})}}
        yield {"type": "content_block_delta",
               "data": {"index": 0, "delta": AttrDict({"type": "text_delta", "text": "子任务已完成"})}}
        yield {"type": "content_block_stop", "data": {"index": 0}}
        yield {"type": "message_delta",
               "data": {"stop_reason": "end_turn",
                        "usage": {"input_tokens": 20, "output_tokens": 4}}}
        yield {"type": "message_stop", "data": {}}

    monkeypatch.setattr(LLMService, "_chat_completions_stream", fake_stream)
    monkeypatch.setattr(
        LLMService, "api_mode",
        property(lambda self: "chat_completions", lambda self, value: setattr(self, "_api_mode", value)),
    )
    monkeypatch.setattr(llm_module, "get_cooldown_failure", lambda provider: None)


@pytest.fixture
def real_chain(tmp_path, monkeypatch):
    import app.services.context_trajectory as context_trajectory
    import app.tools.agent_tools.call_sub_agent as call_sub_agent
    from app.agent import react_agent
    from app.agent.memory import session_memory
    from app.agent.memory.hybrid_manager import HybridMemoryManager
    from app.agent.runtime import session_advisory_lock as lock_module
    from app.agent.runtime.agent_runtime import AgentRuntime

    models = ModelTrajectoryStore(tmp_path / "model_trajectory")
    steps_store = ContextTrajectoryStore(tmp_path / "context_trajectory")
    monkeypatch.setattr(trajectory, "ModelTrajectoryStore", lambda: models)
    monkeypatch.setattr(context_trajectory, "ContextTrajectoryStore", lambda: steps_store)
    monkeypatch.setattr(
        "app.agent.evaluation.context_assessment.get_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(session_memory, "get_sessions_dir", lambda: tmp_path / "sessions")

    fake_sessions = FakeSessionManager()
    monkeypatch.setattr(call_sub_agent, "session_manager", fake_sessions)
    monkeypatch.setattr(call_sub_agent.CallSubAgentTool, "_record_route_decision",
                        lambda self, context, kwargs: None)
    # 上下文用量按轮持久化走会话 DB（业务 IO）；测试环境无 PG，直接跳过。
    from app.agent.session import session_resolver
    monkeypatch.setattr(session_resolver, "save_context_usage_for_mode",
                        AsyncMock(return_value=False))

    async def fake_get_or_create_session(self, session_id, reset_session=False,
                                         manual_mode=None, storage_mode=None):
        actual = session_id or f"{manual_mode}_session_{uuid4().hex[:12]}"
        return actual, HybridMemoryManager(session_id=actual), True
    monkeypatch.setattr(react_agent.ReActAgent, "_get_or_create_session", fake_get_or_create_session)

    fake_resources = SimpleNamespace(
        list_resources=AsyncMock(return_value=SimpleNamespace(resources=[])),
        get_resource=AsyncMock(return_value=None),
    )
    monkeypatch.setattr(react_agent.SessionResourceService, "database", lambda: fake_resources)

    @asynccontextmanager
    async def no_lock(_session_id, **_kwargs):
        yield
    monkeypatch.setattr(lock_module, "session_advisory_lock", no_lock)

    async def _no_delegation_events(*args, **kwargs):
        if False:
            yield
    monkeypatch.setattr(AgentRuntime, "_absorb_background_delegations", _no_delegation_events)

    # 无 Redis 的测试环境：运行时注册表切到内存实现，避免每次操作都等连接拒绝超时
    # （ownership registry 本身就是进程内实现，无需处理）。monkeypatch 负责还原。
    from app.agent.runtime.steering import InMemorySteeringStore, steering_registry
    from app.agent.runtime.view_receipts import InMemoryViewReceiptStore, view_receipt_registry

    monkeypatch.setattr(steering_registry, "store", InMemorySteeringStore())
    monkeypatch.setattr(view_receipt_registry, "store", InMemoryViewReceiptStore())

    _patch_llm_stream(monkeypatch)
    return models, steps_store


def _build_tool():
    from app.agent.core.executor import ToolExecutor
    from app.agent.core.planner import ReActPlanner
    from app.tools.agent_tools.call_sub_agent import CallSubAgentTool

    async def echo(**kwargs):
        return {"success": True}

    planner = ReActPlanner(tool_registry={"echo": echo})
    executor = ToolExecutor(tool_registry={"echo": echo})
    return CallSubAgentTool(
        memory_manager=SimpleNamespace(session_id=PARENT_SESSION),
        llm_planner=planner,
        tool_executor=executor,
    )


async def _run_real_delegation(real_chain, call_id, *, background=False):
    models, steps_store = real_chain
    context = SimpleNamespace(runtime_mode="expert", session_id=PARENT_SESSION)
    async with capture_context_step(PARENT_SESSION, PARENT_RUN, "expert", 1) as step:
        step.record("tool_use", tool="call_sub_agent", tool_call_id=call_id)
        with trajectory.trajectory_scope(PARENT_SESSION, run_id=PARENT_RUN):
            tool = _build_tool()
            with trajectory.trajectory_tool_scope(call_id):
                result = await tool.execute(
                    context=context,
                    target_mode="expert_analysis",
                    goal=f"独立分析任务 {call_id}",
                    run_in_background=background,
                )
    return result


@pytest.mark.asyncio
async def test_real_chain_delegation_records_parent_identity_and_child_refs(real_chain):
    models, steps_store = real_chain
    result = await _run_real_delegation(real_chain, "delegation-real-1")

    assert result["success"] is True, result
    metadata = result["metadata"]
    child_session = metadata["session_id"]
    assert child_session.startswith("expert__to__expert_analysis__")
    assert metadata["workflow_status"] == "succeeded"
    refs = metadata.get("child_run_refs") or []
    assert len(refs) == 1
    assert refs[0]["session_id"] == child_session
    child_run = refs[0]["run_id"]
    assert child_run

    # 子运行模型记录由真实 AgentRuntime.run 下的 trace_model_call 写入，
    # 父标识在 trajectory_scope 继承处产生，而不是测试手工注入。
    stored = models.read(child_session)["records"]
    assert stored, "child session must hold real model trajectory records"
    for record in stored:
        assert record["source"] == "subagent"
        assert record["parent_session_id"] == PARENT_SESSION
        assert record["parent_run_id"] == PARENT_RUN
        assert record["parent_tool_call_id"] == "delegation-real-1"
        assert record["root_session_id"] == PARENT_SESSION
        assert record["root_run_id"] == PARENT_RUN

    summary = assess_context_run(PARENT_SESSION, PARENT_RUN, steps=steps_store, models=models)
    rows = {row["run_id"]: row for row in summary["child_runs"]}
    row = rows[child_run]
    assert row["session_id"] == child_session
    assert row["parent_tool_call_id"] == "delegation-real-1"
    assert row["model_calls"] == len(stored)
    assert row["association"] == {
        "status": "linked", "reason": None, "parent_tool": "call_sub_agent"}


@pytest.mark.asyncio
async def test_real_chain_background_delegation_keeps_parent_through_task_boundary(real_chain):
    from app.agent.workflow.background_tasks import background_task_registry

    models, steps_store = real_chain
    context = SimpleNamespace(runtime_mode="expert", session_id=PARENT_SESSION)
    async with capture_context_step(PARENT_SESSION, PARENT_RUN, "expert", 1) as step:
        step.record("tool_use", tool="call_sub_agent", tool_call_id="delegation-real-bg")
        with trajectory.trajectory_scope(PARENT_SESSION, run_id=PARENT_RUN):
            tool = _build_tool()
            with trajectory.trajectory_tool_scope("delegation-real-bg"):
                launched = await tool.execute(
                    context=context,
                    target_mode="expert_analysis",
                    goal="后台独立分析任务",
                    run_in_background=True,
                )
    task_id = launched["data"]["background_task"]["task_id"]
    task = background_task_registry._tasks[task_id]["task"]
    result = await task

    assert result["success"] is True, result
    metadata = result["metadata"]
    child_session = metadata["session_id"]
    refs = metadata.get("child_run_refs") or []
    assert refs and refs[0]["session_id"] == child_session
    stored = models.read(child_session)["records"]
    assert stored
    assert stored[0]["parent_run_id"] == PARENT_RUN
    assert stored[0]["parent_tool_call_id"] == "delegation-real-bg"
    assert stored[0]["parent_session_id"] == PARENT_SESSION

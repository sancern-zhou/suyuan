"""会话存储与模式链路的契约（会话存储已与运行时模式解耦）。

历史背景：
- social 运行时模式已归一为 assistant（657b2c65），本文件按现行模式名验证；
- 会话存储只按存储通道选择（channel → 文件存储），不再按运行时模式分派；
- append_complete 的采集参数（collected_data_ids/collected_visuals）已移除，
  资源随会话文件统一登记。
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.agent.react_agent import ReActAgent
from app.agent.session.conversation_persistence import ConversationPersistenceService
from app.agent.session.models import Session


@asynccontextmanager
async def _passthrough_lock(session_id, *, wait_timeout=0):
    yield


@pytest.fixture(autouse=True)
def _no_redis_advisory_lock(monkeypatch):
    """analyze 由 @serialize_agent_session 包裹（PG/Redis 咨询锁）；
    单测只验证链路参数，不连真实 Redis。"""
    from app.agent.runtime import session_advisory_lock as lock_module

    monkeypatch.setattr(lock_module, "session_advisory_lock", _passthrough_lock)

    from app.agent import react_agent as react_agent_module

    monkeypatch.setattr(
        react_agent_module,
        "serialize_agent_session",
        lambda function: function,
        raising=False,
    )


@pytest.mark.asyncio
async def test_channel_storage_uses_local_file_session_manager(tmp_path, monkeypatch):
    from app.agent.session import session_manager as file_session_module
    from app.agent.session import session_resolver

    local_manager = file_session_module.SessionManager(storage_base_path=str(tmp_path))
    monkeypatch.setattr(file_session_module, "_global_session_manager", local_manager)

    manager = session_resolver.get_session_manager_for_mode("channel")
    assert manager is local_manager

    # 运行时模式不再影响存储选择：assistant 走默认（DB）存储，与 channel 无关
    assert session_resolver.get_session_manager_for_mode("assistant") is not manager

    session = Session(
        session_id="social_session_test",
        query="第一轮",
        conversation_history=[{"type": "user", "content": "第一轮"}],
    )

    assert await session_resolver.save_session_metadata_for_mode(session, mode="channel")

    loaded = await session_resolver.load_session_for_mode(
        "social_session_test",
        mode="channel",
    )

    assert loaded is not None
    assert loaded.conversation_history == [{"type": "user", "content": "第一轮"}]
    assert (tmp_path / "social_session_test.json").exists()


def test_append_persistence_appends_current_turn_without_duplicate_history():
    session = Session(
        session_id="social_session_existing",
        query="第一轮",
        conversation_history=[
            {"type": "user", "content": "第一轮", "timestamp": "2026-06-04T10:00:00"},
            {"type": "final", "content": "第一轮回复", "timestamp": "2026-06-04T10:00:01"},
        ],
    )

    current_turn = [
        {"type": "final", "content": "第一轮回复", "timestamp": "2026-06-04T10:00:01"},
        {"type": "user", "content": "第二轮", "timestamp": "2026-06-04T10:01:00"},
        {"type": "final", "content": "第二轮回复", "timestamp": "2026-06-04T10:01:01"},
    ]

    ConversationPersistenceService().append_complete(
        session,
        display_history=current_turn,
    )

    assert session.conversation_history == [
        {"type": "user", "content": "第一轮", "timestamp": "2026-06-04T10:00:00"},
        {"type": "final", "content": "第一轮回复", "timestamp": "2026-06-04T10:00:01"},
        {"type": "user", "content": "第二轮", "timestamp": "2026-06-04T10:01:00"},
        {"type": "final", "content": "第二轮回复", "timestamp": "2026-06-04T10:01:01"},
    ]


def test_append_persistence_preserves_existing_artifact_metadata():
    # 会话数据已统一为文件资源：Session 不再持有 data_ids/visual_ids，
    # 采集产物随会话资源目录登记；追加当前轮只动对话历史与元数据
    session = Session(
        session_id="social_session_existing",
        query="第一轮",
        metadata={"visualizations": [{"id": "visual_a"}], "visuals_count": 1},
        conversation_history=[
            {"type": "user", "content": "第一轮", "timestamp": "2026-06-04T10:00:00"},
        ],
    )

    ConversationPersistenceService().append_complete(
        session,
        display_history=[
            {"type": "user", "content": "第二轮", "timestamp": "2026-06-04T10:01:00"},
        ],
    )

    assert session.metadata["visualizations"] == [{"id": "visual_a"}]
    assert session.metadata["visuals_count"] == 1


@pytest.mark.asyncio
async def test_react_agent_restores_history_from_local_session_manager(tmp_path, monkeypatch):
    from app.agent.session import session_manager as file_session_module

    local_manager = file_session_module.SessionManager(storage_base_path=str(tmp_path))
    monkeypatch.setattr(file_session_module, "_global_session_manager", local_manager)

    local_manager.save_session(
        Session(
            session_id="social_session_restore",
            query="第一轮",
            conversation_history=[
                {"type": "user", "content": "第一轮", "timestamp": "2026-06-04T10:00:00"},
                {"type": "final", "content": "第一轮回复", "timestamp": "2026-06-04T10:00:01"},
            ],
        )
    )

    agent = ReActAgent(tool_registry={})

    session_id, memory_manager, created_new = await agent._get_or_create_session(
        "social_session_restore",
        manual_mode="assistant",
        storage_mode="channel",
    )

    assert session_id == "social_session_restore"
    assert created_new is False
    assert len(memory_manager.session.conversation_history) == 2


class _FakeReActLoop:
    captured_kwargs: dict = {}

    def __init__(self, **kwargs):
        type(self).captured_kwargs.update(kwargs)
        self.context_builder = SimpleNamespace()

    async def run(self, **kwargs):
        yield {"type": "complete", "data": {"answer": "ok"}}
        return


@pytest.mark.asyncio
async def test_assistant_mode_uses_normal_auto_chain_and_forwards_runtime_attachments(monkeypatch):
    from app.agent import react_agent as react_agent_module

    _FakeReActLoop.captured_kwargs = {}
    monkeypatch.setattr(react_agent_module, "ReActLoop", _FakeReActLoop)
    # analyze 的会话初始化会走 DB 会话库；本用例只验证链路参数
    async def _fake_get_or_create(self, session_id, reset_session=False, **kwargs):
        from app.agent.memory.hybrid_manager import HybridMemoryManager

        return (
            session_id or "assistant_session_profile",
            HybridMemoryManager("assistant", max_working_iterations=1),
            True,
        )

    monkeypatch.setattr(ReActAgent, "_get_or_create_session", _fake_get_or_create)

    agent = ReActAgent(tool_registry={})

    image_attachment = {
        "type": "image",
        "name": "ref.png",
        "url": "https://example.com/ref.png",
    }

    events = [
        event
        async for event in agent.analyze(
            user_query="普通助手问题",
            session_id="assistant_session_profile",
            manual_mode="assistant",
            # assistant 是用户隔离记忆模式，必须带用户身份
            user_identifier="app:android:user",
            attachments=[image_attachment],
        )
    ]

    assert events[-1]["type"] == "complete"
    assert _FakeReActLoop.captured_kwargs["auto_profile"] is None
    assert _FakeReActLoop.captured_kwargs["attachments"] == [image_attachment]


@pytest.mark.asyncio
async def test_ppt_mode_forwards_attachments_without_profile_override(monkeypatch):
    from app.agent import react_agent as react_agent_module

    _FakeReActLoop.captured_kwargs = {}
    monkeypatch.setattr(react_agent_module, "ReActLoop", _FakeReActLoop)

    async def _fake_get_or_create(self, session_id, reset_session=False, **kwargs):
        from app.agent.memory.hybrid_manager import HybridMemoryManager

        return (
            session_id or "ppt_session_profile",
            HybridMemoryManager("ppt", max_working_iterations=1),
            True,
        )

    monkeypatch.setattr(ReActAgent, "_get_or_create_session", _fake_get_or_create)

    agent = ReActAgent(tool_registry={})
    image_attachment = {
        "type": "image",
        "name": "ref.png",
        "url": "https://example.com/ref.png",
    }

    events = [
        event
        async for event in agent.analyze(
            user_query="按参考图生成图表",
            session_id="ppt_session_profile",
            manual_mode="ppt",
            attachments=[image_attachment],
        )
    ]

    assert events[-1]["type"] == "complete"
    assert _FakeReActLoop.captured_kwargs["auto_profile"] is None
    assert _FakeReActLoop.captured_kwargs["attachments"] == [image_attachment]

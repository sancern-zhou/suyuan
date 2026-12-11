from types import SimpleNamespace

import asyncio

import pytest

from app.agent.core.executor import ToolExecutor
from app.agent.memory.curated_facts import CuratedFactStore
from app.agent.memory.memory_paths import MemoryScope
from app.agent.memory.unified_memory_manager import UnifiedMemoryManager
from app.agent.react_agent import (
    HUMAN_FEEDBACK_DETAILS_MARKER,
    ReActAgent,
    _human_feedback_learning_mode,
)
from app.tools.social.remember_fact.tool import RememberFactTool

EXPERT = MemoryScope("expert")


def _agent(tmp_path, messages, session_id="session_a"):
    """只会用到记忆管理器与会话历史的 Agent：不触发真实 LLM 与会话库。"""
    manager = UnifiedMemoryManager(base_workspace=str(tmp_path))
    agent = ReActAgent.__new__(ReActAgent)
    agent.memory_manager = manager
    agent._session_store = {
        session_id: {
            "memory": SimpleNamespace(session=SimpleNamespace(get_messages_for_llm=lambda: messages))
        }
    }
    return agent, manager


class RecordingConsolidator:
    """整合器桩的公共部分：executor 是运行时绑定整合目标的位置。"""

    def __init__(self):
        self.executor = SimpleNamespace()


@pytest.mark.asyncio
async def test_consolidation_processes_newest_window_and_persists_cursor(tmp_path, monkeypatch):
    """触发后只整合最新一窗：更早的待整合消息跳过，游标随最后一批推到末尾。"""
    messages = [{"role": "user", "content": f"message_{index}"} for index in range(130)]
    agent, manager = _agent(tmp_path, messages)
    prompts = []

    class FakeConsolidator(RecordingConsolidator):
        async def analyze(self, *, user_query, **kwargs):
            prompts.append(user_query)
            yield {"type": "complete"}

    monkeypatch.setattr(
        "app.agent.memory_consolidator_factory.create_memory_consolidator_agent",
        FakeConsolidator,
    )

    await agent._background_memory_consolidation("session_a", EXPERT)

    assert len(prompts) == 3
    assert "message_100" in prompts[0] and "message_109" in prompts[0]
    assert "message_110" in prompts[1]
    assert "message_129" in prompts[-1]
    assert all("message_0" not in prompt for prompt in prompts)
    restarted = UnifiedMemoryManager(base_workspace=str(tmp_path))
    assert (await restarted.get_consolidation_cursor(EXPERT, "session_a"))["offset"] == 130


@pytest.mark.asyncio
async def test_short_session_does_not_trigger_consolidation(tmp_path, monkeypatch):
    """未达触发门槛不整合：短会话没有可沉淀的方法论，整合只是白跑。"""
    messages = [{"role": "user", "content": f"message_{index}"} for index in range(49)]
    agent, manager = _agent(tmp_path, messages)
    prompts = []

    class FakeConsolidator(RecordingConsolidator):
        async def analyze(self, *, user_query, **kwargs):
            prompts.append(user_query)
            yield {"type": "complete"}

    monkeypatch.setattr(
        "app.agent.memory_consolidator_factory.create_memory_consolidator_agent",
        FakeConsolidator,
    )

    await agent._background_memory_consolidation("session_a", EXPERT)

    assert prompts == []
    assert (await manager.get_consolidation_cursor(EXPERT, "session_a"))["offset"] == 0


@pytest.mark.asyncio
async def test_failed_batch_is_retried_not_skipped(tmp_path, monkeypatch):
    """批次失败后游标停在失败处，下次 force 续跑从失败批次重来，不跳消息。"""
    messages = [{"role": "user", "content": f"message_{index}"} for index in range(50)]
    agent, manager = _agent(tmp_path, messages)
    prompts = []
    fail_second = True

    class FakeConsolidator(RecordingConsolidator):
        async def analyze(self, *, user_query, **kwargs):
            prompts.append(user_query)
            if fail_second and len(prompts) == 2:
                yield {"type": "error", "data": {"error": "provider unavailable"}}
            else:
                yield {"type": "complete"}

    monkeypatch.setattr(
        "app.agent.memory_consolidator_factory.create_memory_consolidator_agent",
        FakeConsolidator,
    )

    await agent._background_memory_consolidation("session_a", EXPERT, force=True)
    # 最新一窗 = 20..50：第一批 20-30 成功，第二批 30-40 失败，游标停在 30。
    assert "message_20" in prompts[0]
    assert (await manager.get_consolidation_cursor(EXPERT, "session_a"))["offset"] == 30

    fail_second = False
    await agent._background_memory_consolidation("session_a", EXPERT, force=True)
    assert "message_30" in prompts[2]
    assert (await manager.get_consolidation_cursor(EXPERT, "session_a"))["offset"] == 50


@pytest.mark.asyncio
async def test_consolidation_scheduler_coalesces_same_session(tmp_path):
    agent = ReActAgent.__new__(ReActAgent)
    calls = []

    async def fake_consolidation(session_id, scope, *, force=False):
        calls.append((session_id, scope.key, force))

    agent._background_memory_consolidation = fake_consolidation
    agent._schedule_memory_consolidation("session_a", EXPERT)
    agent._schedule_memory_consolidation("session_a", EXPERT, force=True)
    await agent._memory_consolidation_tasks[EXPERT.key]

    assert calls == [("session_a", "expert:global", True)]


@pytest.mark.asyncio
async def test_consolidation_scheduler_keeps_scopes_apart(tmp_path):
    """队列与串行锁按范围划分：一个用户（或模式）的整合不阻塞、不合并另一个的。"""
    agent = ReActAgent.__new__(ReActAgent)
    calls = []

    async def fake_consolidation(session_id, scope, *, force=False):
        calls.append((session_id, scope.key))

    agent._background_memory_consolidation = fake_consolidation
    for scope in (MemoryScope("assistant", "alice"), MemoryScope("assistant", "bob"), EXPERT):
        agent._schedule_memory_consolidation("session_a", scope)
    # 先取任务再等待：队列排空后任务会从登记表移除。
    tasks = [
        agent._memory_consolidation_tasks[key]
        for key in ("assistant:alice", "assistant:bob", EXPERT.key)
    ]
    await asyncio.gather(*tasks)

    assert sorted(calls) == [("session_a", "assistant:alice"), ("session_a", "assistant:bob"), ("session_a", "expert:global")]


def test_social_memory_context_includes_curated_facts_index(tmp_path):
    """整合器把晋升事实写入 facts/*.md，注入端必须渲染其索引（否则写而不读）。"""
    from app.agent.memory.active_memory_retriever import build_memory_context

    workspace = tmp_path / "wx_user1"
    workspace.mkdir()
    CuratedFactStore(workspace).add(
        fact="用户偏好简洁回复",
        category="用户偏好",
        source_ref="social_session_x [3]",
        applies_when="社交对话",
    )
    fake_store = SimpleNamespace(workspace=workspace, read_long_term=lambda: "")

    context = build_memory_context(fake_store, query="随便聊聊")

    assert "已整理事实索引" in context
    assert "用户偏好简洁回复" in context
    # 来源是核验字段，留在事实文件里；索引只承载选条所需信息。
    assert "social_session_x [3]" not in context


def test_consolidation_prompt_follows_two_layer_contract():
    """整合提示词：只写事实层，MEMORY.md 为只读判重背景；旧容量契约不得残留。"""
    prompt = ReActAgent._build_consolidation_prompt(
        None,
        [{"role": "user", "content": "需要记住的事"}],
        "expert",
        existing_memory="# 长期记忆 (MEMORY.md)\n\n## 用户偏好\n",
    )
    assert "只读背景" in prompt
    assert "remember_fact" in prompt
    assert "3000" not in prompt
    assert "使用率" not in prompt
    # 层名不是可读路径：没有事实层现状时不出现该段，也不得让模型按层名去找文件。
    assert "facts/*.md" not in prompt
    assert ".dreams" not in prompt
    assert "事实层现状" not in prompt


def test_consolidation_prompt_carries_fact_directory_and_existing_facts(tmp_path, monkeypatch):
    """事实层现状给出真实目录与已有事实：模型不必按层名猜路径即可判重。"""
    from app.agent.memory import curated_facts
    from app.utils.path_config import format_agent_path

    monkeypatch.setattr(
        "app.agent.memory.memory_paths.get_memory_dir", lambda: tmp_path / "registry-memory"
    )
    curated_facts.CuratedFactStore(curated_facts.memory_workspace("report")).add(
        fact="区域对比需注明城市口径",
        category="领域知识",
        source_ref="report_session_x [3]",
        applies_when="report 模式区域对比",
    )

    notes = curated_facts.facts_lookup_notes("report")
    prompt = ReActAgent._build_consolidation_prompt(
        None,
        [{"role": "user", "content": "需要记住的事"}],
        "report",
        facts_notes=notes,
    )

    facts_dir = curated_facts.CuratedFactStore(curated_facts.memory_workspace("report")).root
    assert f"`{format_agent_path(facts_dir)}`" in notes
    assert "已有事实 1 条" in notes
    assert "区域对比需注明城市口径" in notes
    assert "## 事实层现状（只读）" in prompt
    assert "不要按层名猜路径" in prompt


def test_consolidation_facts_overview_failure_does_not_block_consolidation(monkeypatch):
    """现状读不到时整合照常进行：返回空串并留痕，而不是抛错或编造清单。"""
    import app.agent.react_agent as react

    def broken(mode, user_id=None):
        raise ValueError("assistant memory requires a user-scoped store")

    monkeypatch.setattr("app.agent.memory.curated_facts.facts_lookup_notes", broken)

    assert react._consolidation_facts_notes(MemoryScope("assistant")) == ""


@pytest.mark.asyncio
async def test_consolidation_passes_facts_overview_to_every_batch(tmp_path, monkeypatch):
    import app.agent.react_agent as react

    messages = [{"role": "user", "content": f"message_{index}"} for index in range(11)]
    agent, _ = _agent(tmp_path, messages)
    prompts = []
    seen = []

    class FakeConsolidator(RecordingConsolidator):
        async def analyze(self, *, user_query, **kwargs):
            prompts.append(user_query)
            yield {"type": "complete"}

    def fake_notes(scope):
        seen.append((scope.mode, scope.user_id))
        return "事实目录（只读）：`backend/registry/memory/expert/facts`\n已有事实 2 条"

    monkeypatch.setattr(react, "_consolidation_facts_notes", fake_notes)
    monkeypatch.setattr(
        "app.agent.memory_consolidator_factory.create_memory_consolidator_agent",
        FakeConsolidator,
    )

    await agent._background_memory_consolidation("session_a", EXPERT, force=True)

    assert seen == [("expert", None)] * len(prompts)
    assert all("## 事实层现状（只读）" in prompt for prompt in prompts)


@pytest.mark.asyncio
async def test_user_scoped_consolidation_writes_into_that_users_workspace(tmp_path, monkeypatch):
    """助手等用户隔离范围同样走后台整合：整合器经运行上下文拿到目标范围，
    事实写进该用户的工作区，别的用户看不到。"""
    import app.agent.memory.memory_paths as paths
    monkeypatch.setattr(paths, "get_social_memory_dir", lambda: tmp_path / "social")

    messages = [{"role": "user", "content": f"message_{index}"} for index in range(60)]
    agent, manager = _agent(tmp_path, messages)
    alice = MemoryScope("assistant", "web:alice")
    seen = []

    class FakeConsolidator:
        def __init__(self):
            # 与真实整合器同一条链路：执行器 → 运行上下文 → 记忆工具
            executor = ToolExecutor.__new__(ToolExecutor)
            executor.memory_manager = SimpleNamespace(session_id="consolidation")
            executor.data_context_manager = SimpleNamespace()
            executor.llm_planner = None
            executor.runtime_mode = "memory_consolidator"
            executor.user_identifier = None
            executor.runtime_metadata = {}
            executor.authorized_input_paths = []
            self.executor = executor

        async def analyze(self, *, user_query, **kwargs):
            context = self.executor._create_execution_context(1)
            seen.append(context.memory_scope)
            result = await RememberFactTool().execute(
                fact="用户偏好简洁回复", category="用户偏好",
                source_ref="session_a [3]", applies_when="助手对话", context=context,
            )
            assert result["success"], result
            yield {"type": "complete"}

    monkeypatch.setattr(
        "app.agent.memory_consolidator_factory.create_memory_consolidator_agent",
        FakeConsolidator,
    )

    await agent._background_memory_consolidation("session_a", alice)

    assert seen == [alice, alice, alice]
    assert "用户偏好简洁回复" in CuratedFactStore(alice.workspace()).index()
    assert (await manager.get_consolidation_cursor(alice, "session_a"))["offset"] == 60
    # 同一会话在别的用户范围里没有游标、没有事实
    bob = MemoryScope("assistant", "web:bob")
    assert (await manager.get_consolidation_cursor(bob, "session_a"))["offset"] == 0
    assert [path.name for path in (tmp_path / "social").iterdir()] == ["web_alice"]


@pytest.mark.parametrize("learning_mode,expected", [
    ("report", "report"),
    ("assistant", "expert"),
    ("enforcement_exam", "expert"),
    ("memory_consolidator", "expert"),
    ("no_such_mode", "expert"),
])
def test_feedback_can_only_name_a_mode_shared_learning_target(learning_mode, expected):
    """反馈载荷指定的学习目标必须是模式共享范围：用户隔离的目标缺可信身份，
    整合器自身也不承载业务记忆，都回落到会话自己的范围。"""
    import json

    query = (
        "【人工反馈续跑】请学习\n" + HUMAN_FEEDBACK_DETAILS_MARKER
        + json.dumps({"learning_mode": learning_mode}, ensure_ascii=False)
    )

    assert _human_feedback_learning_mode(query, "expert") == expected

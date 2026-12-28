"""Storage contract: one MemoryScope per run — shared inside a mode, or isolated per user."""
import asyncio
from types import SimpleNamespace

import pytest

from app.agent.memory.memory_store import MEMORY_TEMPLATE, ImprovedMemoryStore, MemoryStore
from app.agent.memory.unified_memory_manager import UnifiedMemoryManager
from app.agent.memory.curated_facts import CuratedFactStore
from app.agent.memory.memory_paths import MemoryScope, memory_workspace, resolve_memory_scope


@pytest.mark.parametrize("content", [
    "",
    "# 长期记忆 (MEMORY.md)",  # 早期只有标题的模板
    MEMORY_TEMPLATE,
    "# 长期记忆 (MEMORY.md)\n\n## 用户偏好\n",  # 模板的子集
])
def test_template_skeleton_is_not_memory(tmp_path, content):
    """只有模板骨架的 MEMORY.md 等于还没有记忆：不注入，也不作为整合背景。"""
    store = ImprovedMemoryStore(mode="expert", workspace=tmp_path)
    store.memory_file.write_text(content, encoding="utf-8")

    assert store.read_long_term() == ""
    assert store.get_memory_context() == ""


def test_template_skeleton_with_crlf_is_not_memory(tmp_path):
    store = ImprovedMemoryStore(mode="expert", workspace=tmp_path)
    store.memory_file.write_text("# 长期记忆 (MEMORY.md)\r\n\r\n## 用户偏好\r\n", encoding="utf-8", newline="")

    assert store.read_long_term() == ""


@pytest.mark.parametrize("content", [
    MEMORY_TEMPLATE + "- 回复简洁\n",
    "## 规则：报告一律用中文\n",  # 非模板的标题行本身就是记忆
])
def test_any_line_beyond_the_template_counts_as_memory(tmp_path, content):
    store = ImprovedMemoryStore(mode="expert", workspace=tmp_path)
    store.memory_file.write_text(content, encoding="utf-8")

    assert store.read_long_term() == content
    assert store.get_memory_context() == f"## 长期记忆\n{content}"


def test_non_social_memory_is_shared_within_mode(tmp_path):
    first = ImprovedMemoryStore(user_id="user1", mode="expert", workspace=tmp_path)
    second = ImprovedMemoryStore(user_id="user2", mode="expert", workspace=tmp_path)
    other = ImprovedMemoryStore(user_id="user1", mode="query", workspace=tmp_path)
    first.memory_file.write_text("shared preference", encoding="utf-8")
    assert first.workspace == second.workspace == tmp_path / "expert"
    assert "shared preference" in second.get_memory_context()
    assert "shared preference" not in other.get_memory_context()


def test_mode_shared_scope_ignores_user_identity():
    """专家、问数等模式的记忆是模式内共享的：登录身份不得把存储按用户拆开。"""
    scope = resolve_memory_scope("expert", "alice")

    assert scope.user_id is None
    assert scope.key == "expert:global"


@pytest.mark.parametrize("mode", ["assistant", "enforcement_exam"])
def test_user_scoped_memory_isolates_users(tmp_path, mode):
    first = ImprovedMemoryStore(user_id="wx:bot:one", mode=mode, workspace=tmp_path)
    second = ImprovedMemoryStore(user_id="wx:bot:two", mode=mode, workspace=tmp_path)
    first.memory_file.write_text("one only", encoding="utf-8")
    assert first.workspace == tmp_path / "wx_bot_one"
    assert "one only" not in second.get_memory_context()
    assert not (tmp_path / "social").exists()


@pytest.mark.parametrize("mode", ["assistant", "enforcement_exam"])
def test_user_scoped_scope_fails_closed_without_identity(tmp_path, mode):
    """用户隔离模式缺身份时拒绝解析，绝不降级到共享目录。"""
    for missing in (None, "", "global"):
        with pytest.raises(ValueError, match="user-scoped"):
            resolve_memory_scope(mode, missing)
        with pytest.raises(ValueError, match="user-scoped"):
            memory_workspace(mode, missing, tmp_path)

    scoped = resolve_memory_scope(mode, "wx:bot:one")
    assert scoped.user_id == "wx:bot:one"
    assert scoped.workspace(tmp_path) == tmp_path / "wx_bot_one"


@pytest.mark.parametrize("mode,user", [("../outside",None), ("/outside",None),
    ("query/../../outside",None), ("assistant",None), ("assistant","global"),
    ("enforcement_exam",None), ("enforcement_exam","global"),
    ("assistant","wx:../outside"), ("assistant", "wx:foo\\bar"),
    ("memory_consolidator",None)])
def test_invalid_targets_rejected(tmp_path, mode, user):
    with pytest.raises(ValueError):
        memory_workspace(mode, user, tmp_path)
    with pytest.raises(ValueError):
        resolve_memory_scope(mode, user)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("scope", [MemoryScope("expert"), MemoryScope("assistant", "wx:bot:one")])
def test_facts_and_resident_memory_are_separate_in_same_scope(tmp_path, scope):
    store = ImprovedMemoryStore(user_id=scope.user_id or "global", mode=scope.mode, workspace=tmp_path)
    before = store.read_long_term()
    facts = CuratedFactStore(store.workspace)
    result = facts.add(fact="Prefer concise answers", category="用户偏好",
                       source_ref="session:1", applies_when=scope.mode)
    assert result["status"] == "created"
    assert "Prefer concise answers" in facts.index()
    assert store.read_long_term() == before
    assert facts.replace(result["fact_id"], "Use short answers") == "replaced"
    assert facts.remove(result["fact_id"]) == "removed"
    assert facts.index() == ""


def test_fact_suggestions_are_explicit_and_non_mutating(tmp_path):
    store = CuratedFactStore(tmp_path)
    store.add(
        fact="用户偏好简洁回复",
        category="用户偏好",
        source_ref="session:1",
        applies_when="assistant",
    )

    suggestions = store.suggest("用户偏好简洁回覆", "用户偏好")

    assert suggestions and suggestions[0]["fact"] == "用户偏好简洁回复"
    assert store.replace("用户偏好简洁回覆", "错误替换", "用户偏好") == "not_found"
    assert "用户偏好简洁回复" in store.index()


async def test_consolidation_cursor_is_durable_and_scope_scoped(tmp_path):
    manager = UnifiedMemoryManager(base_workspace=str(tmp_path))
    alice = MemoryScope("assistant", "user-a")
    bob = MemoryScope("assistant", "user-b")
    await manager.set_consolidation_cursor(alice, "session_a", 10, "digest")
    restarted = UnifiedMemoryManager(base_workspace=str(tmp_path))
    assert await restarted.get_consolidation_cursor(alice, "session_a") == {
        "offset": 10, "boundary_hash": "digest"}
    assert (await restarted.get_consolidation_cursor(alice, "session_b"))["offset"] == 0
    # 同一会话 ID 落在另一个用户的范围里互不可见。
    assert (await restarted.get_consolidation_cursor(bob, "session_a"))["offset"] == 0
    assert (alice.workspace(tmp_path) / ".consolidation").is_dir()
    assert not (bob.workspace(tmp_path) / ".consolidation").exists()
    # 模式共享范围的游标留在原有位置：已有游标文件继续有效。
    await restarted.set_consolidation_cursor(MemoryScope("expert"), "session_a", 3, "digest")
    assert (tmp_path / "expert" / ".consolidation").is_dir()
    with pytest.raises(ValueError):
        await restarted.get_consolidation_cursor(MemoryScope("../outside"), "session_a")


async def test_unified_manager_selects_root_by_scope(tmp_path, monkeypatch):
    import app.agent.memory.memory_paths as paths
    monkeypatch.setattr(paths, "get_social_memory_dir", lambda: tmp_path / "social")
    monkeypatch.setattr(paths, "get_memory_dir", lambda: tmp_path / "shared")
    manager = UnifiedMemoryManager()

    personal = await manager.get_memory(MemoryScope("assistant", "wx:bot:one"))
    shared = await manager.get_memory(MemoryScope("expert"))

    assert personal.workspace == tmp_path / "social" / "wx_bot_one"
    assert shared.workspace == tmp_path / "shared" / "expert"
    # 同一范围复用缓存；不同用户、不同模式互不串用。
    assert await manager.get_memory(MemoryScope("expert")) is shared
    other = await manager.get_memory(MemoryScope("assistant", "wx:bot:two"))
    assert other is not personal
    assert other.workspace == tmp_path / "social" / "wx_bot_two"


async def test_unified_manager_with_custom_base_keeps_every_scope_under_it(tmp_path):
    manager = UnifiedMemoryManager(base_workspace=str(tmp_path))

    shared = await manager.get_memory(MemoryScope("expert"))
    personal = await manager.get_memory(MemoryScope("assistant", "wx:bot:one"))

    # MemoryStore 会在给定根目录下再拼一层：传给它的必须是根，不能是已解析的工作区。
    assert shared.workspace == tmp_path / "expert"
    assert personal.workspace == tmp_path / "wx_bot_one"


async def test_cached_store_snapshots_are_task_local(tmp_path):
    store = ImprovedMemoryStore(mode="expert", workspace=tmp_path)
    store.memory_file.write_text("first", encoding="utf-8")
    ready = asyncio.Event()
    second_ready = asyncio.Event()

    async def first_run():
        store.create_snapshot()
        ready.set()
        await second_ready.wait()
        assert "first" in store.get_memory_context()
        assert "second" not in store.get_memory_context()
        store.cleanup_snapshot()

    async def second_run():
        await ready.wait()
        store.memory_file.write_text("second", encoding="utf-8")
        store.create_snapshot()
        second_ready.set()
        assert "second" in store.get_memory_context()
        store.cleanup_snapshot()

    await asyncio.gather(first_run(), second_run())
    assert not list(store.workspace.glob("memory_snapshot_*"))


async def test_fact_tool_writes_only_through_the_run_scope(tmp_path, monkeypatch):
    """记忆工具的目标只来自运行上下文：没有范围的调用拒绝写入，不落进任何猜测的目录。"""
    import app.agent.memory.memory_paths as paths
    from app.tools.social.remember_fact.tool import RememberFactTool
    monkeypatch.setattr(paths, "get_memory_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "get_social_memory_dir", lambda: tmp_path / "social")
    tool = RememberFactTool()

    scoped = await tool.execute(
        fact="Scoped fact", category="领域知识",
        source_ref="session:2", applies_when="expert",
        context=SimpleNamespace(memory_scope=MemoryScope("expert")),
    )
    unscoped = await tool.execute(
        fact="Wrong fact", category="领域知识",
        source_ref="session:3", applies_when="expert",
    )

    assert scoped["success"]
    assert not unscoped["success"]
    assert "未绑定记忆范围" in unscoped["error"]
    assert "Scoped fact" in CuratedFactStore(tmp_path / "expert").index()
    assert [path.name for path in tmp_path.iterdir()] == ["expert"]


@pytest.mark.parametrize("mode", ["assistant", "enforcement_exam"])
async def test_social_run_without_user_scoped_store_fails_closed(mode):
    from app.agent.react_agent import ReActAgent
    agent = ReActAgent.__new__(ReActAgent)
    agent.enable_memory = True
    with pytest.raises(ValueError, match="user-scoped"):
        await anext(ReActAgent.analyze.__wrapped__(agent, user_query="hello", manual_mode=mode))


async def test_run_can_skip_long_term_memory(monkeypatch):
    """long_term_memory=False 的运行不解析记忆范围：随之不注入记忆层、不触发后台整合。"""
    from app.agent.react_agent import ReActAgent

    async def reach(self, *args, **kwargs):
        raise RuntimeError("reached session setup")

    monkeypatch.setattr(ReActAgent, "_get_or_create_session", reach)
    agent = ReActAgent.__new__(ReActAgent)
    agent.enable_memory = True

    # 缺省沿用 Agent 的开关：用户隔离模式缺身份在记忆解析处拒绝。
    with pytest.raises(ValueError, match="user-scoped"):
        await anext(ReActAgent.analyze.__wrapped__(agent, user_query="hello", manual_mode="assistant"))
    # 本次运行关闭长期记忆：越过记忆解析继续执行。
    with pytest.raises(RuntimeError, match="reached session setup"):
        await anext(ReActAgent.analyze.__wrapped__(
            agent, user_query="hello", manual_mode="assistant", long_term_memory=False))

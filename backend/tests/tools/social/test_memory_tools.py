"""Exercise real fact tools under both memory scopes, without touching live data."""
from types import SimpleNamespace

import pytest

from app.agent.memory.memory_context import build_memory_context
from app.agent.memory.curated_facts import CuratedFactStore
from app.agent.memory.memory_paths import MemoryScope, resolve_memory_scope
from app.agent.memory.memory_store import ImprovedMemoryStore
from app.tools.social.remember_fact.tool import RememberFactTool
from app.tools.social.replace_memory.tool import ReplaceMemoryTool
from app.tools.social.remove_memory.tool import RemoveMemoryTool

TOOLS = (RememberFactTool, ReplaceMemoryTool, RemoveMemoryTool)


@pytest.fixture
def roots(tmp_path, monkeypatch):
    import app.agent.memory.memory_paths as paths
    monkeypatch.setattr(paths, "get_memory_dir", lambda: tmp_path / "shared")
    monkeypatch.setattr(paths, "get_social_memory_dir", lambda: tmp_path / "social")
    return tmp_path


@pytest.mark.parametrize("mode,user", [("expert", None), ("assistant", "wx:bot:one")])
async def test_fact_tool_lifecycle_uses_same_scope_as_resident_memory(roots, mode, user):
    scope = resolve_memory_scope(mode, user)
    store = ImprovedMemoryStore(user_id=user or "global", mode=mode)
    context = SimpleNamespace(memory_scope=scope)
    resident = store.read_long_term()
    created = await RememberFactTool().execute(
        fact="Concise answers", category="用户偏好", source_ref="session:1",
        applies_when=mode, context=context,
    )
    assert created["success"]
    assert "Concise answers" in build_memory_context(store, "preferences")
    replaced = await ReplaceMemoryTool().execute(
        old_text=created["fact_id"], new_text="Short answers", context=context)
    assert replaced["success"]
    assert "Short answers" in build_memory_context(store, "preferences")
    removed = await RemoveMemoryTool().execute(old_text=created["fact_id"], context=context)
    assert removed["success"]
    assert "Short answers" not in build_memory_context(store, "preferences")
    assert store.read_long_term() == resident


@pytest.mark.parametrize("scope", [
    None, MemoryScope("memory_consolidator", "global"), MemoryScope("assistant"),
    MemoryScope("assistant", "global"), MemoryScope("../escape", "global"),
    MemoryScope("assistant", "wx:../escape"),
])
async def test_all_fact_tools_reject_unknown_or_unsafe_targets(roots, scope):
    context = SimpleNamespace(memory_scope=scope)
    refused = await RememberFactTool().execute(
        fact="Invalid", category="领域知识", source_ref="s:1", applies_when="all", context=context)
    assert not refused["success"]
    assert refused["error"]
    assert not (await ReplaceMemoryTool().execute(old_text="Invalid", new_text="Other", context=context))["success"]
    assert not (await RemoveMemoryTool().execute(old_text="Invalid", context=context))["success"]
    assert list(roots.iterdir()) == []


async def test_memory_consolidator_is_never_a_write_target(roots):
    """整合器目录不承载业务记忆：解析到它说明整合目标未绑定，错误要说清原因。"""
    for tool, kwargs in (
        (RememberFactTool(), {"fact": "x", "category": "领域知识", "source_ref": "s", "applies_when": "a"}),
        (ReplaceMemoryTool(), {"old_text": "x", "new_text": "y"}),
        (RemoveMemoryTool(), {"old_text": "x"}),
    ):
        result = await tool.execute(context=SimpleNamespace(memory_scope=MemoryScope("memory_consolidator")), **kwargs)
        assert "memory_consolidator" in result["error"]
    assert list(roots.iterdir()) == []


async def test_replace_memory_not_found_always_gives_next_step(roots):
    """not_found 必须带可执行的下一步，否则模型只会反复改字重试。

    2026-12-16 实测：常驻层 MEMORY.md 的句子被当成事实层条目去替换，无相近候选时
    只回 "not_found"，同一会话连试 4 次。
    """
    context = SimpleNamespace(memory_scope=resolve_memory_scope("expert", None))
    await RememberFactTool().execute(
        fact="Concise answers", category="用户偏好", source_ref="s:1", applies_when="all",
        context=context,
    )

    result = await ReplaceMemoryTool().execute(
        old_text="完全不存在的条目原文", new_text="替代", context=context
    )

    assert result["success"] is False
    assert result["status"] == "not_found"
    error = result["error"]
    assert "remember_fact" in error  # 新增走 remember_fact
    assert "MEMORY.md" in error  # 常驻层走 edit_file


async def test_fact_tools_fail_closed_without_run_scope():
    """没有运行范围的调用不得落到任何默认目录。"""
    result = await RememberFactTool().execute(
        fact="Orphan", category="领域知识", source_ref="s:1", applies_when="all")

    assert result["success"] is False
    assert "未绑定记忆范围" in result["error"]


async def test_run_scope_reaches_fact_tool_through_executor_and_adapter(roots):
    """真实调用链：执行器把记忆范围盖到运行上下文，适配器把上下文传给工具。"""
    from app.agent.core.executor import ToolExecutor
    from app.agent.memory.hybrid_manager import HybridMemoryManager
    from app.agent.tool_adapter import get_react_agent_tool_registry

    registry = get_react_agent_tool_registry()

    async def run(memory_scope, fact):
        executor = ToolExecutor(
            tool_registry={"remember_fact": registry["remember_fact"]},
            memory_manager=HybridMemoryManager(session_id="scope_run"),
        )
        executor.memory_scope = memory_scope
        return await executor.execute_tool("remember_fact", {
            "fact": fact, "category": "用户偏好", "source_ref": "session:1",
            "applies_when": "assistant",
        })

    assert (await run(MemoryScope("assistant", "wx:bot:one"), "Bound fact"))["success"] is True
    assert "Bound fact" in CuratedFactStore(roots / "social" / "wx_bot_one").index()
    # 没有绑定范围的运行：走同一条适配器路径同样拒绝写入。
    assert (await run(None, "Orphan fact"))["success"] is False
    assert [path.name for path in (roots / "social").iterdir()] == ["wx_bot_one"]

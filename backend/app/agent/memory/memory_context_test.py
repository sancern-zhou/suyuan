"""记忆上下文注入契约：常驻记忆 + 已整理事实索引，缺哪层就省略哪层。"""
from app.agent.memory.curated_facts import CuratedFactStore
from app.agent.memory.memory_context import build_memory_context
from app.agent.memory.memory_store import ImprovedMemoryStore


def _add_fact(store):
    CuratedFactStore(store.workspace).add(
        fact="用户偏好简洁回复",
        category="用户偏好",
        source_ref="session_x [3]",
        applies_when="专家对话",
    )


def test_memory_context_carries_resident_memory_and_curated_facts(tmp_path):
    store = ImprovedMemoryStore(mode="expert", workspace=tmp_path)
    store.memory_file.write_text("- 长期偏好：回复简洁", encoding="utf-8")
    _add_fact(store)

    context = build_memory_context(store, "随便聊聊")

    assert context.startswith("## 长期记忆\n- 长期偏好：回复简洁")
    assert "已整理事实索引" in context
    assert "用户偏好简洁回复" in context
    # 来源是核验字段，留在事实文件里；索引只承载选条所需信息。
    assert "session_x [3]" not in context


def test_memory_context_injects_curated_facts_without_resident_memory(tmp_path):
    """常驻层只有模板骨架时事实索引照常注入：整合器写入的事实不能写而不读。"""
    store = ImprovedMemoryStore(mode="expert", workspace=tmp_path)
    _add_fact(store)

    context = build_memory_context(store, "随便聊聊")

    assert "已整理事实索引" in context
    assert "## 长期记忆" not in context


def test_memory_context_is_empty_for_a_fresh_scope(tmp_path):
    """新建范围只有 MEMORY.md 模板骨架：不往系统提示词里注入空壳。"""
    store = ImprovedMemoryStore(mode="expert", workspace=tmp_path)

    assert build_memory_context(store, "随便聊聊") == ""

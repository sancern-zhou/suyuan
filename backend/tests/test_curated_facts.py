from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from app.agent.memory.curated_facts import CuratedFactStore
from app.agent.memory.memory_paths import MemoryScope


def test_curated_facts_deduplicate_and_render_compact_index(tmp_path):
    store = CuratedFactStore(tmp_path)
    created = store.add(
        fact="报告审核优先核对数据口径",
        category="feedback",
        source_ref="session-a:messages-1-10",
        applies_when="report review",
    )
    assert created["status"] == "created"
    duplicate = store.add(
        fact="报告审核优先核对数据口径",
        category="feedback",
        source_ref="session-b:messages-1-10",
        applies_when="report review",
    )
    assert duplicate["status"] == "duplicate"
    index = store.index()
    assert "报告审核优先核对数据口径" in index
    assert "适用：report review" in index
    # 来源是核验字段，留在文件里；索引只承载选条所需信息。
    assert "session-a:messages-1-10" not in index
    fact_file = next(store.root.glob("fact-*.md")).read_text(encoding="utf-8")
    assert "session-a:messages-1-10" in fact_file


def test_curated_facts_reject_expired_and_ambiguous_mutations(tmp_path):
    store = CuratedFactStore(tmp_path)
    with pytest.raises(ValueError):
        store.add(
            fact="过期事实", category="project",
            source_ref="session:1", applies_when="当前任务",
            valid_until=(date.today() - timedelta(days=1)).isoformat(),
        )
    store.add(fact="同样的规则 A", category="project", source_ref="session:1", applies_when="当前任务")
    store.add(fact="同样的规则 B", category="project", source_ref="session:2", applies_when="当前任务")
    assert store.replace("规则", "新规则") == "ambiguous"


def test_curated_facts_require_provenance(tmp_path):
    with pytest.raises(ValueError):
        CuratedFactStore(tmp_path).add(fact="没有来源", category="project")


def test_curated_facts_index_purges_expired_files(tmp_path):
    """过期事实：索引不再展示，且文件被物理清除（事实层的"遗忘"）。"""
    store = CuratedFactStore(tmp_path)
    store.add(
        fact="长期有效的口径", category="project",
        source_ref="session:1", applies_when="当前任务",
    )
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    expired_path = store.root / "fact-expired0000000000.md"
    expired_path.write_text(
        "---\n"
        "name: fact-expired0000000000\n"
        "description: 临时口径，月底失效\n"
        "metadata:\n"
        "  type: project\n"
        f"  valid_until: '{yesterday}'\n"
        "---\n\n"
        "临时口径，月底失效\n",
        encoding="utf-8",
    )
    assert expired_path.exists()

    index = store.index()

    assert "长期有效的口径" in index
    assert "临时口径" not in index
    assert not expired_path.exists()


async def test_remember_fact_routes_to_mode_facts_dir(tmp_path, monkeypatch):
    """三件套服务记忆维护流程（整合器/会话）：模式共享范围写入该模式 facts/*.md。"""
    import app.tools.social.remember_fact.tool as remember_mod

    monkeypatch.setattr("app.agent.memory.memory_paths.get_memory_dir", lambda: tmp_path)
    result = await remember_mod.RememberFactTool().execute(
        fact="区域对比需注明城市口径",
        category="领域知识",
        source_ref="report_session_x [3]",
        applies_when="report 模式区域对比",
        context=SimpleNamespace(memory_scope=MemoryScope("report")),
    )
    assert result["success"] is True
    facts = list((tmp_path / "report" / "facts").glob("fact-*.md"))
    assert len(facts) == 1
    assert "区域对比" in facts[0].read_text(encoding="utf-8")


async def test_remember_fact_routes_to_social_user_facts_dir(tmp_path, monkeypatch):
    """用户隔离范围（助手）：事实写入该用户目录下的 facts/*.md，而非 MEMORY.md。"""
    import app.tools.social.remember_fact.tool as remember_mod

    monkeypatch.setattr("app.agent.memory.memory_paths.get_social_memory_dir", lambda: tmp_path)
    result = await remember_mod.RememberFactTool().execute(
        fact="用户偏好简洁回复",
        category="用户偏好",
        source_ref="social_session_x [5]",
        applies_when="社交对话",
        context=SimpleNamespace(memory_scope=MemoryScope("assistant", "wx:oUser_1")),
    )
    assert result["success"] is True
    facts = list((tmp_path / "wx_oUser_1" / "facts").glob("fact-*.md"))
    assert len(facts) == 1
    assert not (tmp_path / "wx_oUser_1" / "MEMORY.md").exists()


async def test_memory_tools_refuse_consolidator_target_mode(tmp_path, monkeypatch):
    """解析到 memory_consolidator 时，记忆工具必须拒绝写入而不是落进不可见目录。"""
    import app.tools.social.remember_fact.tool as remember_mod
    import app.tools.social.remove_memory.tool as remove_mod
    import app.tools.social.replace_memory.tool as replace_mod

    monkeypatch.setattr(
        "app.agent.memory.memory_paths.get_memory_dir", lambda: tmp_path
    )
    context = SimpleNamespace(memory_scope=MemoryScope("memory_consolidator", "global"))

    remember_result = await remember_mod.RememberFactTool().execute(
        fact="整合产出事实",
        category="领域知识",
        source_ref="report_session_x [1]",
        applies_when="report 模式",
        context=context,
    )
    assert remember_result["success"] is False
    assert "memory_consolidator" in remember_result["error"]

    replace_result = await replace_mod.ReplaceMemoryTool().execute(
        old_text="旧事实", new_text="新事实", context=context,
    )
    assert replace_result["success"] is False

    remove_result = await remove_mod.RemoveMemoryTool().execute(old_text="旧事实", context=context)
    assert remove_result["success"] is False

    # 拒绝路径不得在任何模式目录产生事实文件
    assert list(tmp_path.rglob("fact-*.md")) == []


def test_curated_facts_index_truncation_note_gives_real_directory(tmp_path):
    """索引装不下时给出真实目录：层名不是路径，否则其余事实对模型不可达。"""
    from app.utils.path_config import format_agent_path

    store = CuratedFactStore(tmp_path)
    for index in range(120):
        store.add(
            fact=f"事实 {index}：" + "口径说明" * 40,
            category="领域知识",
            source_ref=f"session-{index}:" + "x" * 120,
            applies_when="report 模式",
        )

    index = store.index()

    assert "未载入" in index
    assert format_agent_path(store.root) in index
    assert "查看记忆目录" not in index


def test_curated_facts_index_keeps_stable_facts_visible_under_flood(tmp_path):
    """当天写入的流水不能永久挤掉沉淀条目：年龄分层为旧条目保留席位。"""
    store = CuratedFactStore(tmp_path)
    old_date = (date.today() - timedelta(days=45)).isoformat()
    for index in range(40):
        store.add(
            fact=f"沉淀规则 {index}：" + "口径说明" * 30,
            category="模式方法论",
            source_ref=f"old-{index}",
            applies_when="report 模式",
        )
    # add() 固定写当天时间；把这一批标成 45 天前，模拟历史沉淀。
    for path in store.root.glob("fact-*.md"):
        text = path.read_text(encoding="utf-8")
        text = text.replace(
            "metadata:\n", "metadata:\n" + f"  updated_at: '{old_date}T00:00:00+00:00'\n", 1
        )
        path.write_text(text, encoding="utf-8")
    for index in range(120):
        store.add(
            fact=f"当天流水 {index}：" + "临时结论" * 30,
            category="模式方法论",
            source_ref=f"today-{index}",
            applies_when="report 模式",
        )

    index = store.index()

    assert "沉淀规则" in index
    assert "当天流水" in index
    assert len(index) <= store.INDEX_CHAR_LIMIT + 400


def test_curated_facts_index_ranks_relevant_facts_first(tmp_path):
    """带 query 时，与当前问题相关的条目排在前面。"""
    store = CuratedFactStore(tmp_path)
    for index in range(30):
        store.add(
            fact=f"通用规则 {index}：" + "口径说明" * 20,
            category="领域知识",
            source_ref=f"s-{index}",
            applies_when="通用分析",
        )
    store.add(
        fact="臭氧八小时滑动平均的日评价口径与首要污染物判定",
        category="领域知识",
        source_ref="o3",
        applies_when="臭氧日评价",
    )

    index = store.index("臭氧日评价怎么算")

    lines = [line for line in index.splitlines() if line.startswith("- `")]
    assert "臭氧八小时" in lines[0]


def test_curated_facts_index_states_joinable_directory(tmp_path):
    """索引只给文件名时必须同时给出可解析目录，避免回归"按层名猜路径"。"""
    from app.utils.path_config import format_agent_path

    store = CuratedFactStore(tmp_path)
    store.add(fact="可核验的口径", category="领域知识", source_ref="s", applies_when="report")
    store.add(fact="第二条口径", category="用户偏好", source_ref="s2", applies_when="report")

    index = store.index()

    assert format_agent_path(store.root) in index
    assert "fact-" in index
    # 类型分节让模型能按需跳读
    assert "### 领域知识" in index and "### 用户偏好" in index


def test_facts_lookup_notes_give_directory_and_skip_expired(tmp_path, monkeypatch):
    """整合器现状：真实目录 + 未过期事实的描述清单。"""
    from app.agent.memory.curated_facts import facts_lookup_notes
    from app.agent.memory.memory_paths import memory_workspace
    from app.utils.path_config import format_agent_path

    monkeypatch.setattr("app.agent.memory.memory_paths.get_memory_dir", lambda: tmp_path)
    store = CuratedFactStore(memory_workspace("report"))
    store.add(
        fact="长期有效的口径", category="project",
        source_ref="session:1", applies_when="当前任务",
    )
    (store.root / "fact-expired0000000000.md").write_text(
        "---\n"
        "name: fact-expired0000000000\n"
        "description: 临时口径，月底失效\n"
        "metadata:\n"
        "  type: project\n"
        f"  valid_until: '{(date.today() - timedelta(days=1)).isoformat()}'\n"
        "---\n\n"
        "临时口径，月底失效\n",
        encoding="utf-8",
    )

    notes = facts_lookup_notes("report")

    assert f"`{format_agent_path(store.root)}`" in notes
    assert "已有事实 1 条" in notes
    assert "长期有效的口径" in notes
    assert "临时口径" not in notes


def test_facts_lookup_notes_report_how_many_are_not_listed(tmp_path, monkeypatch):
    from app.agent.memory.curated_facts import facts_lookup_notes
    from app.agent.memory.memory_paths import memory_workspace

    monkeypatch.setattr("app.agent.memory.memory_paths.get_memory_dir", lambda: tmp_path)
    store = CuratedFactStore(memory_workspace("report"))
    for index in range(8):
        store.add(
            fact=f"事实 {index} " + "说明" * 60, category="领域知识",
            source_ref="session:1", applies_when="当前任务",
        )

    notes = facts_lookup_notes("report", char_limit=300)

    assert "已有事实 8 条" in notes
    assert "先列出" in notes
    assert "其余" in notes and "条未列出" in notes


def test_facts_lookup_notes_for_empty_store(tmp_path, monkeypatch):
    from app.agent.memory.curated_facts import facts_lookup_notes

    monkeypatch.setattr("app.agent.memory.memory_paths.get_memory_dir", lambda: tmp_path)

    notes = facts_lookup_notes("report")

    assert "当前没有事实" in notes
    assert "/facts`" in notes.replace("\\", "/")

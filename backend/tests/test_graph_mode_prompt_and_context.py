from pathlib import Path
from types import SimpleNamespace

from app.agent.context.context_builder import SimplifiedContextBuilder
from app.agent.react_agent import ReActAgent
from app.agent.prompts.tool_registry import (
    EXPERT_TOOL_ORDER,
    PPT_TOOL_ORDER,
    get_tool_order,
    get_tools_by_mode,
)
from app.agent.prompts.prompt_builder import build_react_system_prompt
from app.agent.memory.memory_paths import resolve_memory_scope
from app.tools.social.remember_fact.tool import RememberFactTool


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_graph_mode_exposes_existing_safe_tools_only():
    tools = get_tools_by_mode("graph")

    assert list(tools.keys()) == [
        "list_session_resources",
        "read_session_resource",
        "publish_session_file",
        "knowledge_graph_query",
        "knowledge_graph_build",
        "read_file",
        "edit_file",
        "grep",
        "list_directory",
        "search_files",
        "create_report_package",
        "ask_user_question",
    ]
    assert "execute_python" not in tools
    assert "write_file" not in tools
    assert "bash" not in tools


def test_graph_mode_tool_order_matches_registry_order():
    assert get_tool_order("graph") == [
        "list_session_resources",
        "read_session_resource",
        "publish_session_file",
        "knowledge_graph_query",
        "knowledge_graph_build",
        "read_file",
        "edit_file",
        "grep",
        "list_directory",
        "search_files",
        "create_report_package",
        "ask_user_question",
    ]


def test_session_file_publication_is_available_in_expert_and_ppt_modes():
    assert "publish_session_file" in get_tools_by_mode("expert")
    assert "publish_session_file" in get_tools_by_mode("ppt")
    assert "publish_session_file" in PPT_TOOL_ORDER


def test_expert_mode_exposes_knowledge_retrieval_tools():
    expert_tools = get_tools_by_mode("expert")

    assert "knowledge_qa_workflow" in expert_tools
    assert "knowledge_document_reader" in expert_tools
    assert "knowledge_qa_workflow" in EXPERT_TOOL_ORDER
    assert "knowledge_document_reader" in EXPERT_TOOL_ORDER


def test_graph_prompt_routes_from_prompt_builder():
    prompt = build_react_system_prompt("graph")

    assert "知识库图谱编辑 Agent" in prompt
    assert "知识库优先" in prompt
    assert "解释/查看/总结类任务" in prompt
    assert "knowledge_graph_query" in prompt
    assert "不读取或编辑独立 JSON 文件" in prompt
    assert "execute_python" not in prompt
    assert "/api/cognitive-maps" not in prompt
    assert "edit_file" in prompt


def test_graph_prompt_rejects_unavailable_write_tools():
    prompt = build_react_system_prompt(
        "graph",
        available_tools=["read_file", "write_file", "edit_file", "execute_python"],
    )

    assert "execute_python" not in prompt
    assert "read_file" in prompt
    assert "write_file" not in prompt
    assert "edit_file" in prompt


def test_graph_mode_preserves_map_context_and_builds_summary():
    builder = SimplifiedContextBuilder(None, None)
    builder.current_mode = "graph"
    builder.map_context = {
        "knowledge_base_id": "kb_123",
        "selected_item": {
            "kind": "relation",
            "id": "relation_abc",
            "name": "零点漂移 -> indicates -> 零漂异常",
        },
        "visible_entity_ids": ["entity_a", "entity_b", "entity_c"],
        "visible_relation_ids": ["relation_abc"],
        "entity_count": 3,
        "relation_count": 1,
    }

    builder._apply_mode_context_policy("graph")
    summary = builder._build_graph_map_context_user_summary()

    assert builder.map_context is not None
    assert "当前知识库图谱上下文" in summary
    assert "kb_123" in summary
    assert "不读取独立 JSON 文件" in summary
    assert "relation_abc" in summary
    assert "visible_entity_ids=3" in summary


def test_runtime_metadata_moves_to_first_turn_user_message():
    builder = SimplifiedContextBuilder(None, None)

    first_iteration = builder._build_user_conversation(
        query="分析招投标数据",
        iteration=1,
        latest_observation="",
        conversation_history=[],
    )
    later_iteration = builder._build_user_conversation(
        query="分析招投标数据",
        iteration=4,
        latest_observation="",
        conversation_history=[{"role": "user", "content": "历史消息"}],
    )
    system_prompt = builder._build_system_prompt()

    assert "系统参考时间" in first_iteration
    assert "<runtime_metadata>" in first_iteration
    assert "</runtime_metadata>" in first_iteration
    assert "系统参考时间" not in later_iteration
    assert "迭代次数" not in first_iteration
    assert "迭代次数" not in later_iteration
    assert "系统参考时间" not in system_prompt
    assert "<runtime_metadata>" not in system_prompt


def test_non_graph_non_query_modes_strip_map_context():
    builder = SimplifiedContextBuilder(None, None)
    builder.current_mode = "assistant"
    builder.map_context = {"active_map_id": "map_123"}

    builder._apply_mode_context_policy("assistant")

    assert builder.map_context is None


def test_router_forwards_map_context_for_graph_mode():
    source = (REPO_ROOT / "backend/app/api/agent.py").read_text(encoding="utf-8")

    assert 'if request.mode in {"query", "graph"} and request.map_context:' in source
    assert 'analyze_kwargs["map_context"] = request.map_context' in source


def test_react_agent_sets_map_context_for_graph_mode():
    source = (REPO_ROOT / "backend/app/agent/react_agent.py").read_text(encoding="utf-8")

    assert 'if manual_mode in {"query", "graph"} and map_context:' in source
    assert "react_loop.context_builder.map_context = map_context" in source


def test_graph_mode_memory_is_shared_inside_the_mode(tmp_path):
    """图谱模式的记忆在模式内共享：登录身份不拆分存储，范围键与整合游标同源。"""
    scope = resolve_memory_scope("graph", "alice")

    assert scope.key == "graph:global"
    assert scope.user_id is None
    assert scope.workspace(tmp_path) == tmp_path / "graph"


async def test_graph_run_binds_its_memory_scope_for_fact_tools(tmp_path, monkeypatch):
    """图谱模式运行时把记忆范围交给执行器：记忆工具经运行上下文写进本模式工作区。"""
    import app.agent.core.executor as executor_module
    import app.agent.memory.memory_paths as paths
    monkeypatch.setattr(paths, "get_memory_dir", lambda: tmp_path)

    executor = executor_module.ToolExecutor.__new__(executor_module.ToolExecutor)
    executor.memory_manager = SimpleNamespace(session_id="graph_run")
    executor.data_context_manager = SimpleNamespace()
    executor.llm_planner = None
    executor.runtime_mode = "graph"
    executor.user_identifier = "alice"
    executor.runtime_metadata = {}
    executor.authorized_input_paths = []
    executor.memory_scope = resolve_memory_scope("graph", "alice")

    result = await RememberFactTool().execute(
        fact="站点与城市的归属关系", category="领域知识",
        source_ref="session:1", applies_when="graph 模式",
        context=executor._create_execution_context(1),
    )

    assert result["success"], result
    assert list((tmp_path / "graph" / "facts").glob("fact-*.md"))
    assert not (tmp_path / "memory_consolidator").exists()


async def test_consolidator_writes_graph_memory_through_its_bound_target(tmp_path, monkeypatch):
    """整合器不把 memory_consolidator 落成写入目标：事实进来源模式的共享工作区。"""
    import app.agent.core.executor as executor_module
    import app.agent.memory.memory_paths as paths
    import app.agent.memory.unified_memory_manager as manager_module
    from app.agent.memory.curated_facts import CuratedFactStore
    monkeypatch.setattr(paths, "get_memory_dir", lambda: tmp_path)

    class FakeConsolidator:
        def __init__(self):
            executor = executor_module.ToolExecutor.__new__(executor_module.ToolExecutor)
            executor.memory_manager = SimpleNamespace(session_id="consolidation")
            executor.data_context_manager = SimpleNamespace()
            executor.llm_planner = None
            executor.runtime_mode = "memory_consolidator"
            executor.user_identifier = None
            executor.runtime_metadata = {}
            executor.authorized_input_paths = []
            self.executor = executor

        async def analyze(self, *, user_query, **kwargs):
            result = await RememberFactTool().execute(
                fact="站点与城市的归属关系", category="领域知识",
                source_ref="session:1", applies_when="graph 模式",
                context=self.executor._create_execution_context(1),
            )
            assert result["success"], result
            yield {"type": "complete"}

    monkeypatch.setattr(
        "app.agent.memory_consolidator_factory.create_memory_consolidator_agent",
        FakeConsolidator,
    )
    agent = ReActAgent.__new__(ReActAgent)
    agent.memory_manager = manager_module.UnifiedMemoryManager(base_workspace=str(tmp_path))
    agent._session_store = {
        "graph_session": {
            "memory": SimpleNamespace(session=SimpleNamespace(
                get_messages_for_llm=lambda: [{"role": "user", "content": f"m{index}"} for index in range(60)]
            ))
        }
    }
    target = resolve_memory_scope("graph")

    await agent._background_memory_consolidation("graph_session", target)

    assert "站点与城市的归属关系" in CuratedFactStore(target.workspace()).index()
    assert not (tmp_path / "memory_consolidator").exists()

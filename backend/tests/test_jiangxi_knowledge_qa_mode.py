from pathlib import Path

import pytest

from app.agent.prompts.project_prompt import (
    load_project_mode_prompt,
    project_web_tools_disabled,
)
from app.agent.prompts.prompt_builder import build_react_system_prompt
from app.agent.prompts.tool_registry import get_tools_by_mode
from app.project_config.loader import load_project_context
from app.utils.path_config import PROJECT_ROOT
from config.settings import settings

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_jiangxi_exposes_sound_environment_knowledge_qa_mode():
    context = load_project_context("jiangxi", repo_root=REPO_ROOT)

    assert context.manifest.frontend.agent_modes == [
        "query",
        "knowledge",
        "expert",
        "report",
    ]
    override = context.manifest.frontend.agent_mode_overrides["knowledge"]
    assert override["name"] == "声环境知识问答智能体"
    assert "声环境" in override["description"]


def test_jiangxi_knowledge_qa_mode_has_only_requested_tools():
    context = load_project_context("jiangxi", repo_root=REPO_ROOT)

    assert context.manifest.backend.agent_mode_tools["knowledge"] == [
        "knowledge_qa_workflow",
        "knowledge_document_reader",
        "knowledge_graph_query",
        "read_session_resource",
        "read_file",
        "publish_session_file",
        "edit_file",
    ]


def test_jiangxi_knowledge_qa_mode_keeps_deep_read_and_memory_paths(monkeypatch):
    """深读链路（workflow → document_reader）与会话资源读取必须同时暴露。"""
    monkeypatch.setattr(settings, "project_id", "jiangxi")

    exposed = set(get_tools_by_mode("knowledge"))

    assert {
        "knowledge_qa_workflow",
        "knowledge_document_reader",
        "knowledge_graph_query",
        "read_session_resource",
        "read_file",
        "publish_session_file",
        "edit_file",
        "ask_user_question",
    } <= exposed
    assert not exposed & {"web_search", "web_fetch", "browser"}


def test_jiangxi_knowledge_qa_mode_gets_mode_level_memory_contract(monkeypatch):
    # 知识问答走独立 knowledge 模式 ID（非 assistant）：提示词自动附加
    # 模式级 MEMORY.md 维护契约，且工具面含 edit_file 可执行维护。
    monkeypatch.setattr(settings, "project_id", "jiangxi")

    relative_path = "backend/backend_data_registry/memory/knowledge/MEMORY.md"
    prompt = build_react_system_prompt(
        "knowledge",
        memory_file_path=str(PROJECT_ROOT / relative_path),
    )

    assert f"常驻长期记忆 `MEMORY.md`：路径 `{relative_path}`" in prompt
    assert "不得读取或修改其他模式的记忆文件" in prompt


def test_jiangxi_knowledge_qa_mode_loads_project_owned_prompt():
    context = load_project_context("jiangxi", repo_root=REPO_ROOT)

    prompt = load_project_mode_prompt("knowledge", context=context)

    assert prompt is not None
    assert "你是声环境知识问答智能体" in prompt
    assert "`knowledge_qa_workflow`" in prompt
    assert "`web_search`" not in prompt
    assert "`web_fetch`" not in prompt
    assert "`publish_session_file`" in prompt


def test_jiangxi_disables_all_web_tools(monkeypatch):
    """无外网部署：联网工具在全部模式下线，且共享白名单仍保留它们。"""
    context = load_project_context("jiangxi", repo_root=REPO_ROOT)

    assert context.manifest.backend.disabled_tools == [
        "web_search",
        "web_fetch",
        "browser",
    ]
    assert project_web_tools_disabled(context) is True

    monkeypatch.setattr(settings, "project_id", "jiangxi")
    for mode in ("knowledge", "office", "ppt"):
        exposed = set(get_tools_by_mode(mode))
        assert not exposed & {"web_search", "web_fetch", "browser"}

    monkeypatch.setattr(settings, "project_id", "xuchang")
    assert {"web_search", "web_fetch"} <= set(get_tools_by_mode("assistant"))


@pytest.mark.asyncio
async def test_jiangxi_first_turn_evidence_skips_web_prefetch(monkeypatch):
    """首轮证据包不得为江西发起网页预取，也不出现网页补充段落。"""
    from app.agent.context import knowledge_evidence

    captured = {}

    async def fake_search(**kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(settings, "project_id", "jiangxi")
    monkeypatch.setattr("app.api.knowledge_qa.search_knowledge_bases", fake_search)

    assert await knowledge_evidence.build_first_turn_evidence("声环境功能区分类") is None
    assert captured["include_web"] is False


def test_jiangxi_knowledge_prompt_and_workflow_description_hide_web(monkeypatch):
    """工具清单不含联网工具时，共享知识问答提示词与工作流描述也不再提网络来源。"""
    from app.agent.prompts.knowledge_prompt import build_knowledge_prompt
    from app.tools.workflow.knowledge_qa_workflow import KnowledgeQAWorkflow

    monkeypatch.setattr(settings, "project_id", "jiangxi")
    local_only = build_knowledge_prompt(list(get_tools_by_mode("knowledge")))
    assert "网络补充检索" not in local_only
    assert "web_search" not in local_only
    assert "网页摘要" not in local_only
    assert "网页摘要" not in KnowledgeQAWorkflow().get_function_schema()["description"]

    monkeypatch.setattr(settings, "project_id", "xuchang")
    with_web = build_knowledge_prompt(list(get_tools_by_mode("knowledge")))
    assert "网络补充检索" in with_web
    assert "网页短摘要" in KnowledgeQAWorkflow().get_function_schema()["description"]


def test_jiangxi_rag_prompt_drops_stale_web_evidence(monkeypatch):
    """历史会话残留的网页证据不得进入江西直连 RAG Prompt。"""
    from app.api.knowledge_qa import build_rag_prompt

    contexts = [
        {
            "content": "本地知识库片段",
            "knowledge_base_name": "声环境标准",
            "retrieval_metadata": {
                "web_evidence": {"status": "ready", "results_text": "网页线索内容"}
            },
        }
    ]

    monkeypatch.setattr(settings, "project_id", "jiangxi")
    local_only = build_rag_prompt("声环境功能区分类", contexts)
    assert "本地知识库片段" in local_only
    assert "网页补充" not in local_only
    assert "网页线索内容" not in local_only

    monkeypatch.setattr(settings, "project_id", "xuchang")
    with_web = build_rag_prompt("声环境功能区分类", contexts)
    assert "网页补充" in with_web
    assert "网页线索内容" in with_web

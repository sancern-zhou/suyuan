"""Web 助手知识库授权：服务端认证身份、可读范围与图谱读取的一致性。"""

from types import SimpleNamespace

import pytest

from app.knowledge_base import permissions as permissions_module
from app.knowledge_base.permissions import KnowledgeBasePermissions
from app.tools.knowledge.knowledge_graph_query.tool import KnowledgeGraphQueryTool
from app.tools.workflow.knowledge_qa_workflow import KnowledgeQAWorkflow


def _context(**metadata):
    return SimpleNamespace(user_identifier="web:hashed-memory-id", runtime_metadata=dict(metadata))


def _kb(kb_id, *, private=False, owner="owner-1", scope="local", local_scope=None):
    return SimpleNamespace(
        id=kb_id, is_private=private, owner_id=owner,
        vector_store_scope=scope, local_scope=local_scope,
    )


def test_reader_identity_prefers_the_server_authenticated_account():
    user_id, web_entry = KnowledgeBasePermissions.reader_identity(
        _context(authenticated_user_id="user-9")
    )
    assert (user_id, web_entry) == ("user-9", True)

    # 平台原模式没有该元数据键，身份与规则都保持原样。
    assert KnowledgeBasePermissions.reader_identity(_context()) == ("web:hashed-memory-id", False)
    assert KnowledgeBasePermissions.reader_identity(None) == (None, False)


def test_can_read_requires_scope_and_ownership_for_private_knowledge():
    assert KnowledgeBasePermissions.can_read(_kb("kb-public"), None) is True
    assert KnowledgeBasePermissions.can_read(_kb("kb-private", private=True), "owner-1") is True
    assert KnowledgeBasePermissions.can_read(_kb("kb-private", private=True), "someone-else") is False
    assert KnowledgeBasePermissions.can_read(_kb("kb-private", private=True), None) is False
    out_of_scope = _kb("kb-other", scope="local", local_scope="definitely-not-this-scope")
    assert KnowledgeBasePermissions.can_read(out_of_scope, "owner-1") is False


class _RecordingService:
    def __init__(self):
        self.calls = []

    async def search(self, **kwargs):
        self.calls.append(kwargs)
        return [{"content": "原文", "business_rules": [], "graph_paths": []}]


@pytest.mark.asyncio
async def test_graph_query_web_entry_never_reads_denied_knowledge(monkeypatch):
    async def readable(ids, user_id):
        assert user_id == "user-9"
        return [], list(ids)

    async def fail_if_called(ids):
        raise AssertionError("Web 入口不能用仅范围过滤")

    monkeypatch.setattr(permissions_module, "readable_knowledge_base_ids", readable)
    monkeypatch.setattr(permissions_module, "visible_knowledge_base_ids", fail_if_called)
    service = _RecordingService()
    tool = KnowledgeGraphQueryTool(service=service)
    result = await tool.execute(
        context=_context(authenticated_user_id="user-9"), query="断数处置", knowledge_base_ids=["kb-private"],
    )
    assert result["success"] is False
    assert result["data"]["inaccessible_knowledge_base_ids"] == ["kb-private"]
    assert service.calls == []


@pytest.mark.asyncio
async def test_graph_query_web_entry_only_searches_readable_knowledge(monkeypatch):
    async def readable(ids, user_id):
        return ["kb-public"], ["kb-private"]

    monkeypatch.setattr(permissions_module, "readable_knowledge_base_ids", readable)
    service = _RecordingService()
    result = await KnowledgeGraphQueryTool(service=service).execute(
        context=_context(authenticated_user_id="user-9"),
        query="断数处置", knowledge_base_ids=["kb-public", "kb-private"],
    )
    assert result["success"] is True
    assert service.calls[0]["kb_ids"] == ["kb-public"]
    assert result["data"]["knowledge_base_ids"] == ["kb-public"]
    assert result["data"]["inaccessible_knowledge_base_ids"] == ["kb-private"]


@pytest.mark.asyncio
async def test_graph_query_other_entries_apply_storage_scope_only(monkeypatch):
    async def visible(ids):
        return [item for item in ids if item != "kb-other-scope"]

    async def fail_if_called(ids, user_id):
        raise AssertionError("非 Web 入口不应改变私有库规则")

    monkeypatch.setattr(permissions_module, "visible_knowledge_base_ids", visible)
    monkeypatch.setattr(permissions_module, "readable_knowledge_base_ids", fail_if_called)
    service = _RecordingService()
    result = await KnowledgeGraphQueryTool(service=service).execute(
        context=_context(), query="设备原理", knowledge_base_ids=["kb-local", "kb-other-scope"],
    )
    assert result["success"] is True
    assert service.calls[0]["kb_ids"] == ["kb-local"]
    assert result["data"]["inaccessible_knowledge_base_ids"] == ["kb-other-scope"]


@pytest.mark.asyncio
async def test_graph_query_without_context_keeps_legacy_behavior(monkeypatch):
    async def fail(*args, **kwargs):
        raise AssertionError("无上下文的直接调用保持原行为")

    monkeypatch.setattr(permissions_module, "visible_knowledge_base_ids", fail)
    monkeypatch.setattr(permissions_module, "readable_knowledge_base_ids", fail)
    service = _RecordingService()
    result = await KnowledgeGraphQueryTool(service=service).execute(
        query="设备原理", knowledge_base_ids=["kb-local"],
    )
    assert result["success"] is True
    assert service.calls[0]["kb_ids"] == ["kb-local"]


@pytest.mark.asyncio
async def test_knowledge_workflow_web_entry_reports_denied_instead_of_searching(monkeypatch):
    async def readable(ids, user_id):
        return [], ["kb-private"]

    monkeypatch.setattr(permissions_module, "readable_knowledge_base_ids", readable)

    async def fail_search(**kwargs):
        raise AssertionError("没有可读库时不能退化为全库检索")

    monkeypatch.setattr("app.api.knowledge_qa.search_knowledge_bases", fail_search)
    result = await KnowledgeQAWorkflow().execute(
        context=_context(authenticated_user_id="user-9"), query="断数处置规程", knowledge_base_ids=["kb-private"],
    )
    # 2026-12-15 规范对齐（query-tool-development §2 边界表）：检索未执行是
    # failed，不是 empty（empty 只表示执行后零行）
    assert result["success"] is False and result["status"] == "failed"
    assert result["data"]["sources"] == []
    assert result["data"]["inaccessible_knowledge_base_ids"] == ["kb-private"]
    assert "不在当前账号可读范围内" in result["summary"]
    assert "检索未执行" in result["summary"]


@pytest.mark.asyncio
async def test_knowledge_workflow_web_entry_searches_with_server_identity(monkeypatch):
    async def readable(ids, user_id):
        return ["kb-public"], []

    monkeypatch.setattr(permissions_module, "readable_knowledge_base_ids", readable)
    seen = {}

    async def search(**kwargs):
        seen.update(kwargs)
        return []

    monkeypatch.setattr("app.api.knowledge_qa.search_knowledge_bases", search)
    result = await KnowledgeQAWorkflow().execute(
        context=_context(authenticated_user_id="user-9"), query="断数处置规程",
    )
    assert result["status"] == "empty"
    assert seen["user_id"] == "user-9"
    assert seen["knowledge_base_ids"] == ["kb-public"]


@pytest.mark.asyncio
async def test_knowledge_workflow_platform_entry_is_unchanged(monkeypatch):
    async def fail_readable(ids, user_id):
        raise AssertionError("平台原模式不做 Web 可读范围收敛")

    monkeypatch.setattr(permissions_module, "readable_knowledge_base_ids", fail_readable)
    seen = {}

    async def search(**kwargs):
        seen.update(kwargs)
        return []

    monkeypatch.setattr("app.api.knowledge_qa.search_knowledge_bases", search)
    result = await KnowledgeQAWorkflow().execute(context=_context(), query="断数处置规程")
    assert result["status"] == "empty"
    assert seen["user_id"] == "web:hashed-memory-id"
    assert seen["knowledge_base_ids"] is None

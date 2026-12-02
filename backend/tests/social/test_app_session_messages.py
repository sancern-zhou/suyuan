from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api import social_app_routes
from app.social.app_identity import AppIdentity
from app.social.app_identity import require_app_identity
from app.conversations import adapters as conversations_adapters
from app.conversations.schemas import ConversationCatalogRecord, ConversationSource


def _identity() -> AppIdentity:
    return AppIdentity(
        account_id="acc-1",
        display_name="Alice",
        social_user_id="u1",
        expires_at=9999999999,
    )


def _web_row() -> ConversationCatalogRecord:
    return ConversationCatalogRecord(
        session_id="scheduled_task_task_demo_20261007_080000_abcd1234",
        owner_user_id="u1", owner_username="alice",
        owner_display_name="Alice", source=ConversationSource.WEB,
        mode="expert", title="日报任务", read_only_on_web=False,
        created_at=datetime(2026, 10, 7), updated_at=datetime(2026, 10, 7),
    )


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(social_app_routes.router)
    app.dependency_overrides[require_app_identity] = _identity
    return TestClient(app)


def test_app_messages_restore_scheduled_task_web_session(monkeypatch):
    row = _web_row()

    class Catalog:
        async def require_read(self, session_id, user):
            assert session_id == row.session_id
            return row

    class WebAdapter:
        async def restore(self, catalog_row, **options):
            assert catalog_row.source == ConversationSource.WEB
            session = SimpleNamespace(model_dump=lambda **kwargs: {
                "session_id": catalog_row.session_id,
                "conversation_history": [
                    {"type": "user", "content": "任务输入"},
                    {"role": "assistant", "type": "tool_use", "content": "调用工具: read_file"},
                    {"role": "user", "type": "tool_result", "content": "读取成功"},
                    {"type": "thought", "content": "分析思路"},
                    {"type": "final", "role": "assistant", "content": "任务结论"},
                ],
            })
            return {"session": session, "pagination": {"has_more": False, "total_count": 2, "oldest_sequence": None}}

    class Adapters:
        def get(self, source):
            assert source == ConversationSource.WEB
            return WebAdapter()

    monkeypatch.setattr(social_app_routes, "get_conversation_catalog", lambda: Catalog())
    monkeypatch.setattr(conversations_adapters, "get_conversation_adapters", lambda: Adapters())

    response = _client().get(f"/api/social/app/sessions/{row.session_id}/messages")
    assert response.status_code == 200
    messages = response.json()["messages"]
    assert [message["content"] for message in messages] == ["任务输入", "分析思路", "任务结论"]


def test_app_messages_still_rejects_non_social_non_web_sources(monkeypatch):
    row = ConversationCatalogRecord(
        session_id="kqa-1", owner_user_id="u1", owner_username="alice",
        owner_display_name="Alice", source=ConversationSource.KNOWLEDGE_QA,
        mode="knowledge_qa", title="知识问答", read_only_on_web=False,
        created_at=datetime(2026, 10, 7), updated_at=datetime(2026, 10, 7),
    )

    class Catalog:
        async def require_read(self, session_id, user):
            return row

    monkeypatch.setattr(social_app_routes, "get_conversation_catalog", lambda: Catalog())

    response = _client().get("/api/social/app/sessions/kqa-1/messages")
    assert response.status_code == 404
    assert response.json()["detail"] == "session_not_found"


def test_app_messages_accepts_plain_web_session_of_same_user(monkeypatch):
    row = ConversationCatalogRecord(
        session_id="assistant_session_1_abc", owner_user_id="u1",
        owner_username="alice", owner_display_name="Alice",
        source=ConversationSource.WEB, mode="assistant", title="网页对话",
        read_only_on_web=False,
        created_at=datetime(2026, 10, 7), updated_at=datetime(2026, 10, 7),
    )

    class Catalog:
        async def require_read(self, session_id, user):
            return row

    monkeypatch.setattr(social_app_routes, "get_conversation_catalog", lambda: Catalog())
    adapter = SimpleNamespace(restore=AsyncMock(return_value={"session": SimpleNamespace(model_dump=lambda **kw: {
        "conversation_history": [{"type": "user", "role": "user", "content": "From Web"}]
    })}))
    monkeypatch.setattr(conversations_adapters, "get_conversation_adapters", lambda: SimpleNamespace(get=lambda source: adapter))
    monkeypatch.setattr(social_app_routes, "_app_resource_descriptors", AsyncMock(return_value=[]))
    response = _client().get("/api/social/app/sessions/assistant_session_1_abc/messages")
    assert response.status_code == 200
    assert response.json()["messages"][0]["content"] == "From Web"


def test_app_messages_allows_system_owned_scheduled_task_session(monkeypatch):
    from app.api import scheduled_task_routes

    row = ConversationCatalogRecord(
        session_id="scheduled_task_task_demo_20261007_080000_abcd1234",
        owner_user_id="system", owner_username="system",
        owner_display_name="系统", source=ConversationSource.WEB,
        mode="custom", title="污染回顾分析", read_only_on_web=False,
        created_at=datetime(2026, 10, 7), updated_at=datetime(2026, 10, 7),
    )
    task = SimpleNamespace(
        task_id="task_demo", owner_user_id="system", created_by="system",
        workspace_entry=SimpleNamespace(enabled=True),
        broadcast_enabled=False, target_user_ids=[],
    )
    service = SimpleNamespace(get_task=lambda task_id: task if task_id == "task_demo" else None)

    class Catalog:
        async def require_read(self, session_id, user):
            raise HTTPException(status_code=404, detail="session_not_found")

        async def find(self, session_id):
            return row if session_id == row.session_id else None

    class WebAdapter:
        async def restore(self, catalog_row, **options):
            session = SimpleNamespace(model_dump=lambda **kwargs: {
                "session_id": catalog_row.session_id,
                "conversation_history": [{"type": "final", "content": "系统任务结论"}],
            })
            return {"session": session, "pagination": {"has_more": False, "total_count": 1, "oldest_sequence": None}}

    class Adapters:
        def get(self, source):
            assert source == ConversationSource.WEB
            return WebAdapter()

    monkeypatch.setattr(social_app_routes, "get_conversation_catalog", lambda: Catalog())
    monkeypatch.setattr(scheduled_task_routes, "get_scheduled_task_service", lambda: service)
    monkeypatch.setattr(conversations_adapters, "get_conversation_adapters", lambda: Adapters())

    response = _client().get(f"/api/social/app/sessions/{row.session_id}/messages")
    assert response.status_code == 200
    assert response.json()["messages"][0]["content"] == "系统任务结论"


def test_app_messages_rejects_unknown_scheduled_session(monkeypatch):
    from app.api import scheduled_task_routes

    service = SimpleNamespace(get_task=lambda task_id: None)

    class Catalog:
        async def require_read(self, session_id, user):
            raise HTTPException(status_code=404, detail="session_not_found")

        async def find(self, session_id):
            return None

    monkeypatch.setattr(social_app_routes, "get_conversation_catalog", lambda: Catalog())
    monkeypatch.setattr(scheduled_task_routes, "get_scheduled_task_service", lambda: service)
    monkeypatch.setattr(
        social_app_routes, "_loaded_session_mapper",
        AsyncMock(return_value=SimpleNamespace(get_session=AsyncMock(return_value=None))),
    )

    response = _client().get("/api/social/app/sessions/scheduled_task_missing_20261007_080000_abcd1234/messages")
    assert response.status_code == 404
    assert response.json()["detail"] == "session_not_found"


def test_chart_descriptor_exposes_layout_identity_without_server_path():
    resource = SimpleNamespace(resource_id="r1", label="趋势图", format="json",
        media_type="application/json", renderer="chart", resource_key="chart-spec",
        metadata={"visual_id": "v1", "interactive": True}, locator={"path": "/private/chart.json"})
    descriptor = social_app_routes._app_resource_descriptor("s1", resource)
    assert descriptor["resource_id"] == "r1"
    assert "visual_id" not in descriptor
    assert descriptor["interactive"] is True
    assert descriptor["resource_key"] == "chart-spec"
    assert "/private" not in str(descriptor)


def test_static_charts_with_same_filename_keep_distinct_resource_ids(monkeypatch):
    import asyncio
    resources = [SimpleNamespace(resource_id=rid, role="output", kind="file", relation="primary",
        parent_resource_id=None, label="趋势.png", format="png", media_type="image/png",
        renderer="image", resource_key="primary:png", metadata={})
        for rid in ("a" * 32, "b" * 32)]
    service = SimpleNamespace(list_resources=AsyncMock(return_value=SimpleNamespace(resources=resources)))
    monkeypatch.setattr(social_app_routes.SessionResourceService, "database", lambda: service)
    result = asyncio.run(social_app_routes._app_resource_descriptors("s1", []))
    assert [item["resource_id"] for item in result] == ["a" * 32, "b" * 32]


def test_app_resource_list_accepts_authorized_web_session(monkeypatch):
    row = _web_row()
    class Catalog:
        async def require_read(self, session_id, user):
            return row
    async def descriptors(session_id, ids):
        return [{"file_id": "file-1", "resource_id": "a" * 32, "interactive": True}]
    monkeypatch.setattr(social_app_routes, "get_conversation_catalog", lambda: Catalog())
    monkeypatch.setattr(social_app_routes, "_app_resource_descriptors", descriptors)
    response = _client().get(f"/api/social/app/sessions/{row.session_id}/resources")
    assert response.status_code == 200
    assert response.json()["resources"][0]["resource_id"] == "a" * 32
    assert response.json()["resources"][0]["file_id"] == "file-1"


def test_cold_history_targets_old_charts_only_after_session_authorization(monkeypatch):
    row = _web_row()
    chart_id, preview_id, foreign_id = "a" * 32, "b" * 32, "c" * 32
    answer = f"旧图 [[chart:{chart_id}]] 其他会话 [[chart:{foreign_id}]]"
    messages = [
        {"type": "final", "content": answer, "attachments": [{"file_id": "upload", "url": "/api/upload/upload"}]},
        {"role": "assistant", "content": f"再次引用 [[chart:{chart_id}]]"},
    ]
    adapter = SimpleNamespace(restore=AsyncMock(return_value={"session": SimpleNamespace(model_dump=lambda **kw: {
        "conversation_history": messages,
    })}))
    monkeypatch.setattr(conversations_adapters, "get_conversation_adapters", lambda: SimpleNamespace(get=lambda source: adapter))
    authorize = AsyncMock(return_value=row)
    monkeypatch.setattr(social_app_routes, "get_conversation_catalog", lambda: SimpleNamespace(require_read=authorize))
    spec = SimpleNamespace(resource_id=chart_id, group_id="old-chart", role="output", kind="visual", relation="primary",
        parent_resource_id=None, label="趋势", format="json", media_type="application/json",
        renderer="chart", resource_key="chart-spec", metadata={"interactive": True})
    preview = SimpleNamespace(resource_id=preview_id, role="output", kind="file", relation="preview",
        parent_resource_id=chart_id, media_type="image/png")
    recent = [SimpleNamespace(resource_id=f"{i:032x}", role="input", kind="file") for i in range(200)]

    async def list_resources(session_id, *, group_id=None, **kwargs):
        assert session_id == row.session_id
        return SimpleNamespace(resources=[spec, preview] if group_id == "old-chart" else recent, next_cursor=None)

    service = SimpleNamespace(list_resources=AsyncMock(side_effect=list_resources), get_resources_by_ids=AsyncMock(return_value=[spec]))
    monkeypatch.setattr(social_app_routes.SessionResourceService, "database", lambda: service)
    path = f"/api/social/app/sessions/{row.session_id}/messages"
    response = _client().get(path)
    assert response.status_code == 200
    lookup = service.get_resources_by_ids
    lookup.assert_awaited_once_with(row.session_id, [chart_id, foreign_id], status="active")
    first, second = response.json()["messages"]
    assert first["content"] == answer
    assert [item["file_id"] for item in first["attachments"]] == ["upload", chart_id]
    assert len(second["attachments"]) == 1
    chart = second["attachments"][0]
    assert chart["url"].endswith(f"/{chart_id}/content")
    assert chart["preview_url"].endswith(f"/{preview_id}/content")

    lookup.reset_mock()
    authorize.side_effect = HTTPException(status_code=403, detail="forbidden")
    response = _client().get(path)
    assert response.status_code == 403
    lookup.assert_not_awaited()

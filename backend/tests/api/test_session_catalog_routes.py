import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.agent.session.models import Session
from app.api import session_routes
from app.auth.dependencies import require_current_user
from app.auth.models import CurrentUser
from app.conversations.dependencies import get_conversation_catalog
from app.conversations.adapters import get_conversation_adapters
from app.conversations.schemas import ConversationCatalogRecord, ConversationSource
from app.conversations.service import ConversationCatalogService
from app.db.session_database import get_session_db
from config.settings import settings


@pytest.fixture(autouse=True)
def isolate_restore_dependencies(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_registry_dir", str(tmp_path))
    monkeypatch.setattr(
        session_routes,
        "_resource_catalog_summary",
        AsyncMock(return_value=(0, {"total": 0, "documents": 0, "visualizations": 0, "files": 0})),
    )


class DenyingCatalog:
    async def require_read(self, session_id, user):
        raise HTTPException(status_code=404, detail="session_not_found")

    async def require_write(self, session_id, user):
        raise HTTPException(status_code=404, detail="session_not_found")

    async def require_manage(self, session_id, user):
        raise HTTPException(status_code=404, detail="session_not_found")


def make_client(user=None, catalog=None, adapters=None, redis=None):
    app = FastAPI()
    if redis is not None:
        app.state.auth_redis = redis
    app.include_router(session_routes.router)
    app.dependency_overrides[get_session_db] = lambda: None
    app.dependency_overrides[require_current_user] = lambda: user or CurrentUser(
        id="u1", username="u1", display_name="U1"
    )
    app.dependency_overrides[get_conversation_catalog] = lambda: catalog or DenyingCatalog()
    if adapters is not None:
        app.dependency_overrides[get_conversation_adapters] = lambda: adapters
    return TestClient(app)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/sessions/other"),
        ("POST", "/api/sessions/other/restore"),
        ("GET", "/api/sessions/other/messages"),
        ("GET", "/api/sessions/other/model-trajectory"),
        ("GET", "/api/sessions/other/context-trajectory"),
        ("GET", "/api/sessions/other/context-trajectory/assessment?run_id=run-1"),
        ("GET", "/api/sessions/other/context-trajectory/summary?run_id=run-1"),
        ("POST", "/api/sessions/other/save"),
        ("POST", "/api/sessions/other/case"),
        ("DELETE", "/api/sessions/other/case"),
        ("DELETE", "/api/sessions/other"),
        ("POST", "/api/sessions/other/export"),
    ],
)
def test_all_session_id_endpoints_hide_unauthorized_sessions(method, path, monkeypatch):
    read_todos = AsyncMock()
    monkeypatch.setattr(session_routes, "read_todos", read_todos)

    response = make_client().request(method, path)

    assert response.status_code == 404
    assert response.json()["detail"] == "session_not_found"
    read_todos.assert_not_awaited()


def test_auto_save_checks_catalog_before_loading_source_session():
    response = make_client().post(
        "/api/sessions/auto-save",
        json={"session_id": "other", "messages": []},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "session_not_found"


def test_model_trajectory_endpoint_reads_only_authorized_session_and_validates_limit(monkeypatch, tmp_path):
    from app.services import model_trajectory
    store = model_trajectory.ModelTrajectoryStore(tmp_path)
    monkeypatch.setattr(model_trajectory, "ModelTrajectoryStore", lambda: store)

    class Catalog:
        async def require_read(self, session_id, user):
            assert session_id == "owned"
            assert user.id == "u1"

    record = {"session_id": "owned", "root_session_id": "owned", "request_id": "001", "request": {"system": "full system prompt"}}
    store.write(record)
    response = make_client(catalog=Catalog()).get("/api/sessions/owned/model-trajectory?limit=1")
    assert response.status_code == 200
    assert response.json()["records"] == [record]
    assert make_client(catalog=Catalog()).get("/api/sessions/owned/model-trajectory?limit=101").status_code == 422


def test_context_trajectory_reads_matching_run_under_session_permission(tmp_path):
    from app.services.context_trajectory import ContextTrajectoryStore

    class Catalog:
        async def require_read(self, session_id, user):
            assert session_id == "owned"
            assert user.id == "u1"

    store = ContextTrajectoryStore()
    record = {
        "session_id": "owned", "run_id": "requested", "phase": "iteration",
        "step_id": "00000000000000000001-" + "0" * 32, "events": [],
    }
    assert store.directory.parent == tmp_path
    store.write(record)
    store.write({**record, "step_id": "00000000000000000002-" + "0" * 32, "run_id": "another"})
    client = make_client(catalog=Catalog())
    path = "/api/sessions/owned/context-trajectory"
    assert client.get(path, params={"limit": 1, "run_id": "requested"}).json()["records"] == [record]
    report = client.get(f"{path}/assessment", params={"run_id": "requested"}).json()
    assert report["status"] == "available"
    assert report["step_count"] == 1
    assert report["checks"] == {"pass": 0, "fail": 0, "unknown": 1}
    assert client.get(f"{path}/assessment").status_code == 422
    summary = client.get(f"{path}/summary", params={"run_id": "requested"})
    assert summary.status_code == 200
    assert summary.json()["coverage"]["session_steps"] == 1
    assert summary.json()["run"]["status"] == "unknown"
    assert client.get(f"{path}/summary").status_code == 422


def test_cleanup_is_admin_only():
    response = make_client().post("/api/sessions/cleanup")

    assert response.status_code == 403
    assert response.json()["detail"] == "admin_required"


def test_session_list_restores_web_case_metadata_without_loading_non_web_sessions(monkeypatch):
    rows = [
        ConversationCatalogRecord(
            session_id="web-case",
            owner_user_id="u1",
            owner_username="u1",
            owner_display_name="U1",
            source=ConversationSource.WEB,
            mode="expert",
            title="Web case",
            created_at=datetime(2026, 7, 20),
            updated_at=datetime(2026, 7, 21),
        ),
        ConversationCatalogRecord(
            session_id="social-case",
            owner_user_id="u1",
            owner_username="u1",
            owner_display_name="U1",
            source=ConversationSource.SOCIAL,
            mode="social",
            title="Social case",
            created_at=datetime(2026, 7, 20),
            updated_at=datetime(2026, 7, 21),
        ),
    ]

    class Catalog:
        async def list_visible(self, user, limit):
            return rows

    class SessionRepository:
        async def get_session_summary_metadata(self, session_ids):
            assert session_ids == ["web-case"]
            return {
                "web-case": {
                    "is_case": True,
                    "case_marked_at": "2026-07-21T09:00:00",
                }
            }

    monkeypatch.setattr(
        "app.db.session_repository.get_session_repository",
        lambda: SessionRepository(),
    )

    response = make_client(catalog=Catalog()).get("/api/sessions?limit=200")

    assert response.status_code == 200
    sessions = {item["session_id"]: item for item in response.json()["sessions"]}
    assert sessions["web-case"]["metadata"] == {
        "mode": "expert",
        "is_case": True,
        "case_marked_at": "2026-07-21T09:00:00",
    }
    assert sessions["social-case"]["metadata"] == {"mode": "social"}


def test_knowledge_catalog_record_dispatches_to_knowledge_adapter():
    row = ConversationCatalogRecord(
        session_id="kqa-1",
        owner_user_id="u1",
        owner_username="u1",
        owner_display_name="U1",
        source=ConversationSource.KNOWLEDGE_QA,
        mode="knowledge_qa",
        title="knowledge",
        created_at=datetime(2026, 7, 14),
        updated_at=datetime(2026, 7, 14),
    )

    class AllowedCatalog:
        async def require_read(self, session_id, user):
            return row

        async def require_write(self, session_id, user):
            return row

        async def require_manage(self, session_id, user):
            return row

        async def delete(self, session_id):
            return True

    class Adapter:
        async def get(self, catalog_row):
            return {"session_id": catalog_row.session_id, "source": "knowledge_qa"}

        async def restore(self, catalog_row, **options):
            return {
                "normalized_session": {
                    "session_id": catalog_row.session_id,
                    "source": "knowledge_qa",
                }
            }

        async def delete(self, catalog_row):
            assert catalog_row.source == ConversationSource.KNOWLEDGE_QA
            return True

    class Adapters:
        def get(self, source):
            assert source == ConversationSource.KNOWLEDGE_QA
            return Adapter()

    client = make_client(catalog=AllowedCatalog(), adapters=Adapters())

    assert client.get("/api/sessions/kqa-1").json()["source"] == "knowledge_qa"
    assert (
        client.post("/api/sessions/kqa-1/restore").json()["session"]["source"]
        == "knowledge_qa"
    )
    assert isinstance(
        client.post("/api/sessions/kqa-1/restore").json()["session"]["resource_version"],
        int,
    )
    assert client.delete("/api/sessions/kqa-1").status_code == 200


def _restorable_knowledge_case(session_id="kqa-1"):
    row = ConversationCatalogRecord(
        session_id=session_id,
        owner_user_id="u1",
        owner_username="u1",
        owner_display_name="U1",
        source=ConversationSource.KNOWLEDGE_QA,
        mode="knowledge_qa",
        title="knowledge",
        created_at=datetime(2026, 7, 14),
        updated_at=datetime(2026, 7, 14),
    )

    class AllowedCatalog:
        async def require_read(self, session_id, user):
            return row

    class Adapter:
        async def restore(self, catalog_row, **options):
            return {
                "normalized_session": {
                    "session_id": catalog_row.session_id,
                    "source": "knowledge_qa",
                }
            }

    class Adapters:
        def get(self, source):
            return Adapter()

    return AllowedCatalog(), Adapters()


@pytest.fixture(params=[ConversationSource.WEB, ConversationSource.SOCIAL])
def todo_restore_client(request, monkeypatch):
    row = ConversationCatalogRecord(
        session_id="assistant__to__expert__child",
        owner_user_id="u1",
        owner_username="u1",
        owner_display_name="U1",
        source=request.param,
    )
    session = Session(
        session_id=row.session_id,
        query="Child conversation",
        conversation_history=[{"type": "tool_result", "todos": ["legacy"]}],
    )
    if row.source == ConversationSource.WEB:
        result = {
            "session": session,
            "pagination": {"total_count": 1, "has_more": False, "oldest_sequence": 0},
        }
        manager = SimpleNamespace(get_context_usage=AsyncMock(return_value=None))
        monkeypatch.setattr(session_routes, "get_session_manager", lambda: manager)
    else:
        result = {"normalized_session": session.model_dump(mode="json")}
    catalog = ConversationCatalogService(SimpleNamespace(get=AsyncMock(return_value=row)))
    adapter = SimpleNamespace(restore=AsyncMock(return_value=result))
    client = make_client(catalog=catalog, adapters=SimpleNamespace(get=lambda source: adapter))
    return client, row.session_id


def _write_restore_snapshot(tmp_path, session_id, raw):
    path = tmp_path / "sessions" / f"agent_session_{session_id}" / "todos.json"
    path.parent.mkdir(parents=True)
    path.write_text(raw, encoding="utf-8")


def test_restore_reads_only_own_persisted_snapshot(todo_restore_client, tmp_path):
    client, session_id = todo_restore_client
    path = f"/api/sessions/{session_id}/restore"
    parent_todos = [{"content": "Parent task", "status": "pending", "priority": "low"}]
    _write_restore_snapshot(tmp_path, "assistant_parent", json.dumps(parent_todos))

    response = client.post(path)
    assert response.status_code == 200
    assert response.json()["session"]["todos"] == []

    todos = [
        {"content": "Finish report", "status": "in_progress", "priority": "high"},
        {"content": "Check data", "status": "completed", "priority": "medium"},
    ]
    _write_restore_snapshot(tmp_path, session_id, json.dumps(todos))
    response = client.post(path)
    assert response.status_code == 200
    assert response.json()["session"]["todos"] == todos


def test_restore_does_not_hide_corrupt_snapshot(todo_restore_client, tmp_path):
    client, session_id = todo_restore_client
    _write_restore_snapshot(tmp_path, session_id, "{corrupted")

    response = client.post(f"/api/sessions/{session_id}/restore")

    assert response.status_code == 500
    assert response.json() == {"detail": "session_todos_unavailable"}


def test_restore_accepts_legacy_session_id():
    session_id = "legacy.session"
    catalog, adapters = _restorable_knowledge_case(session_id)

    response = make_client(catalog=catalog, adapters=adapters).post(
        f"/api/sessions/{session_id}/restore"
    )

    assert response.status_code == 200
    assert response.json()["session"]["todos"] == []


class FakeActiveRunRedis:
    """模拟 RunEventStream 的活跃 run 映射（suyuan:run:active:<session_id>）。"""

    def __init__(self, active=None):
        self._active = active or {}

    async def get(self, key):
        return self._active.get(key)


def test_restore_marks_active_detached_run():
    catalog, adapters = _restorable_knowledge_case()
    redis = FakeActiveRunRedis({"suyuan:run:active:kqa-1": "stream-1"})
    client = make_client(catalog=catalog, adapters=adapters, redis=redis)

    session = client.post("/api/sessions/kqa-1/restore").json()["session"]

    assert session["active_run"] == {"stream_id": "stream-1"}


def test_restore_omits_active_run_marker_without_active_run():
    catalog, adapters = _restorable_knowledge_case()
    client = make_client(catalog=catalog, adapters=adapters, redis=FakeActiveRunRedis())

    session = client.post("/api/sessions/kqa-1/restore").json()["session"]

    assert "active_run" not in session

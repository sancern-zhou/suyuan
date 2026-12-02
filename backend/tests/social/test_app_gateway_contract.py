import json
import sys
from types import ModuleType
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
import httpx
from fastapi import FastAPI

from app.social import app_identity
from app.social import company_oauth
from app.social.session_mapper import SessionMapper
from app.api.social_app_routes import router as app_router
from app.api import social_app_routes
from app.auth.middleware import GatewayAuthenticationMiddleware
from app.conversations.schemas import ConversationCatalogRecord, ConversationSource
from config.settings import Settings


def configure_accounts(monkeypatch):
    monkeypatch.setattr(app_identity.settings, "app_auth_secret", "test-signing-secret")
    monkeypatch.setattr(
        app_identity.settings,
        "app_accounts_json",
        json.dumps(
            {
                "alice": {"secret": "alice-secret", "name": "Alice"},
                "disabled": {"secret": "disabled-secret", "status": "disabled"},
            }
        ),
    )
    monkeypatch.setattr(app_identity.settings, "app_access_token_ttl_seconds", 3600)


@pytest.mark.asyncio
async def test_app_report_formats_preserves_app_identity_and_download_tickets(monkeypatch):
    configure_accounts(monkeypatch)
    token, identity = app_identity.issue_access_token("alice", "alice-secret")
    module = ModuleType("app.api.scheduled_task_routes")
    async def formats(*, execution_id, user):
        assert execution_id == "execution-a"
        assert user == identity.as_current_user()
        return {"formats": [{"format": "docx", "filename": "report.docx",
                             "url": "/api/scheduled-tasks/results/execution-a/report/_t/ticket/report.docx?disposition=attachment"}]}
    module.list_task_result_report_formats = formats
    monkeypatch.setitem(sys.modules, "app.api.scheduled_task_routes", module)
    app = FastAPI()
    app.include_router(app_router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        path = "/api/social/app/scheduled-tasks/results/execution-a/report/formats"
        assert (await client.get(path)).status_code == 401
        response = await client.get(path, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200
        assert response.json()["formats"][0]["url"].endswith("/_t/ticket/report.docx?disposition=attachment")


def test_app_token_derives_server_owned_social_identity(monkeypatch):
    configure_accounts(monkeypatch)
    token, identity = app_identity.issue_access_token("alice", "alice-secret")

    resolved = app_identity.resolve_access_token(token)
    assert resolved.account_id == "alice"
    assert resolved.social_user_id == "app:android:alice"
    assert resolved.as_current_user().auth_source == "app"

    with pytest.raises(Exception):
        app_identity.resolve_access_token(token + "x")


def test_disabled_account_cannot_login(monkeypatch):
    configure_accounts(monkeypatch)
    with pytest.raises(Exception) as exc_info:
        app_identity.issue_access_token("disabled", "disabled-secret")
    assert getattr(exc_info.value, "status_code", None) == 403


@pytest.mark.asyncio
async def test_app_session_mapping_is_not_expired_after_24_hours(social_mapping_db):
    from app.social.models import SocialSessionMapping
    from sqlalchemy import insert
    mapper = SessionMapper(db_manager=social_mapping_db)
    async with social_mapping_db() as db:
        await db.execute(insert(SocialSessionMapping), [
            {"social_user_id": "app:android:alice", "session_id": "social_session_alice", "last_used": datetime.now() - timedelta(days=30)},
            {"social_user_id": "qq:bot:bob", "session_id": "social_session_bob", "last_used": datetime.now() - timedelta(days=30)},
        ])
        await db.commit()

    assert await mapper.get_session("app:android:alice") == "social_session_alice"
    assert await mapper.get_session("qq:bot:bob") is None


@pytest.mark.asyncio
async def test_app_history_session_uses_catalog_not_current_session_mapping(monkeypatch):
    identity = app_identity.AppIdentity("alice", "Alice", "app:android:alice", 9999999999)
    row = ConversationCatalogRecord(
        session_id="social_session_old",
        owner_user_id=identity.social_user_id,
        owner_username="alice",
        owner_display_name="Alice",
        source=ConversationSource.WEB,
        mode="assistant",
    )

    class Mapper:
        async def get_session(self, user_id):
            return "social_session_current"

    class Catalog:
        async def find(self, session_id):
            return row if session_id == row.session_id else None

        async def register_identity(self, **kwargs):
            return row

    async def fake_mapper(_request):
        return Mapper()

    monkeypatch.setattr(social_app_routes, "_loaded_session_mapper", fake_mapper)
    monkeypatch.setattr(social_app_routes, "get_conversation_catalog", lambda: Catalog())

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    assert await social_app_routes._ensure_session(request, identity, row.session_id) == row.session_id


@pytest.mark.asyncio
async def test_app_turn_persists_transcript_to_shared_database(tmp_path, app_transcript_db):
    manager = app_transcript_db

    await social_app_routes._persist_app_turn(
        "social_session_history",
        "第一轮问题",
        [
            {"type": "user", "role": "user", "content": "第一轮问题"},
            {"type": "final", "role": "assistant", "content": "第一轮回复"},
        ],
    )
    await social_app_routes._persist_app_turn(
        "social_session_history",
        "第二轮问题",
        [
            {"type": "user", "role": "user", "content": "第二轮问题"},
            {"type": "final", "role": "assistant", "content": "第二轮回复"},
        ],
    )

    loaded = await manager.load_session("social_session_history")
    assert loaded is not None
    assert [message["content"] for message in loaded.conversation_history] == [
        "第一轮问题", "第一轮回复", "第二轮问题", "第二轮回复"
    ]
    assert not (tmp_path / "social_session_history.json").exists()


@pytest.mark.asyncio
async def test_app_stream_persists_complete_event_transcript(tmp_path, monkeypatch, fake_lock_db, app_transcript_db):
    manager = app_transcript_db

    class FakeAgent:
        async def analyze(self, **kwargs):
            assert kwargs["session_storage_mode"] == "assistant"
            assert kwargs["runtime_metadata"]["authenticated_account"] == {
                "username": "alice", "display_name": "Alice",
            }
            yield {"type": "start", "data": {"session_id": kwargs["session_id"]}}
            yield {"type": "streaming_text", "data": {"chunk": "流式回复", "is_complete": True}}
            yield {"type": "complete", "data": {"answer": "流式回复"}}

    async def fake_agent():
        return FakeAgent()

    async def fake_memory_store(_identity):
        return object()

    monkeypatch.setattr(social_app_routes, "_get_agent", fake_agent)
    monkeypatch.setattr(social_app_routes, "_get_memory_store", fake_memory_store)
    monkeypatch.setattr(social_app_routes, "_social_preferences", lambda _identity: {})

    identity = app_identity.AppIdentity("alice", "Alice", "app:android:alice", 9999999999)
    events = [
        event
        async for event in social_app_routes._stream_events(
            identity,
            "social_session_stream",
            "流式问题",
        )
    ]

    assert len(events) == 3
    loaded = await manager.load_session("social_session_stream")
    assert loaded is not None
    assert [message["content"] for message in loaded.conversation_history] == [
        "流式问题", "流式回复"
    ]


@pytest.mark.asyncio
async def test_app_gateway_bypasses_company_boundary_but_requires_app_token(monkeypatch):
    configure_accounts(monkeypatch)
    app = FastAPI()
    settings = Settings(
        _env_file=None,
        auth_mode="company",
        trusted_gateway_networks="127.0.0.1/32",
    )

    class UnexpectedCompanyAuth:
        async def authenticate(self, *_args):
            raise AssertionError("App route must not call company auth")

    app.add_middleware(
        GatewayAuthenticationMiddleware,
        settings=settings,
        auth_service=UnexpectedCompanyAuth(),
    )
    app.include_router(app_router)

    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        login_response = await client.post(
            "/api/social/app/auth/login",
            json={"account_id": "alice", "account_secret": "alice-secret"},
        )
        assert login_response.status_code == 200
        token = login_response.json()["access_token"]

        missing_token = await client.get("/api/social/app/me")
        assert missing_token.status_code == 401

        profile = await client.get(
            "/api/social/app/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert profile.status_code == 200
        assert profile.json()["social_user_id"] == "app:android:alice"

        refresh_response = await client.post(
            "/api/social/app/auth/refresh",
            json={"refresh_token": login_response.json()["refresh_token"]},
        )
        assert refresh_response.status_code == 200
        assert refresh_response.json()["refresh_token"] != login_response.json()["refresh_token"]
        refreshed_profile = await client.get(
            "/api/social/app/me",
            headers={"Authorization": f"Bearer {refresh_response.json()['access_token']}"},
        )
        assert refreshed_profile.status_code == 200


def test_company_identity_token_pair_round_trip_without_local_account(monkeypatch):
    monkeypatch.setattr(app_identity.settings, "app_auth_secret", "test-signing-secret")
    monkeypatch.setattr(app_identity.settings, "app_accounts_json", "{}")
    identity = app_identity.AppIdentity(
        "company-user-1",
        "公司用户",
        "company:company-user-1",
        0,
        auth_source="company",
        username="company.user",
        sys_code="SUYUAN",
        role_codes=("agent.user", "agent.admin"),
    )
    access, refresh, _, _ = app_identity.issue_token_pair(identity)
    resolved_access = app_identity.resolve_access_token(access)
    assert resolved_access.as_current_user().auth_source == "company"
    assert resolved_access.as_current_user().role_codes == ("agent.user", "agent.admin")
    resolved_refresh = app_identity.resolve_refresh_token(refresh)
    assert resolved_refresh.username == "company.user"
    assert resolved_refresh.role_codes == ("agent.user", "agent.admin")
    # 刷新换发后角色码继续保留（长期 refresh 链不掉权限）
    access2, refresh2, _, _ = app_identity.issue_token_pair(resolved_refresh)
    assert app_identity.resolve_access_token(access2).role_codes == ("agent.user", "agent.admin")
    assert app_identity.resolve_refresh_token(refresh2).role_codes == ("agent.user", "agent.admin")


def test_app_source_tokens_do_not_carry_roles(monkeypatch):
    monkeypatch.setattr(app_identity.settings, "app_auth_secret", "test-signing-secret")
    monkeypatch.setattr(
        app_identity.settings,
        "app_accounts_json",
        '{"android_demo": {"secret": "s", "name": "演示用户", "status": "active"}}',
    )
    identity = app_identity.AppIdentity(
        "android_demo",
        "演示用户",
        "app:android:android_demo",
        0,
        auth_source="app",
        username="android_demo",
        sys_code="SUYUAN_APP",
    )
    access, refresh, _, _ = app_identity.issue_token_pair(identity)
    assert app_identity.resolve_access_token(access).role_codes == ()
    assert app_identity.resolve_refresh_token(refresh).role_codes == ()


@pytest.mark.asyncio
async def test_company_oidc_exchange_calls_authentication_more(monkeypatch):
    monkeypatch.setattr(company_oauth.settings, "company_oidc_client_id", "mobile-client")
    monkeypatch.setattr(company_oauth.settings, "company_oidc_token_endpoint", "https://id.example/connect/token")
    monkeypatch.setattr(company_oauth.settings, "company_oidc_redirect_uri", "com.suyuan.mobile://oauth/callback")
    monkeypatch.setattr(company_oauth.settings, "company_authentication_more_url", "https://app.example/api/jwt/oauth/authenticationMore")
    calls = []

    class FakeResponse:
        def __init__(self, status_code, body):
            self.status_code = status_code
            self._body = body

        def json(self):
            return self._body

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, url, **kwargs):
            calls.append((url, kwargs))
            if url.endswith("/connect/token"):
                return FakeResponse(200, {"id_token": "id-token-from-company"})
            return FakeResponse(200, {"success": True, "result": [{"userId": "u-1", "userName": "zhangsan", "name": "张三", "sysCode": "SUYUAN", "roleCodes": ["agent.user"]}]})

    monkeypatch.setattr(company_oauth.httpx, "AsyncClient", lambda **_kwargs: FakeClient())
    identity = await company_oauth.exchange_code(code="auth-code", code_verifier="a" * 43)
    assert identity.account_id == "u-1"
    assert identity.auth_source == "company"
    assert identity.role_codes == ("agent.user",)
    assert calls[0][1]["data"]["code_verifier"] == "a" * 43
    assert calls[1][1]["headers"]["Authorization"] == "Bearer id-token-from-company"

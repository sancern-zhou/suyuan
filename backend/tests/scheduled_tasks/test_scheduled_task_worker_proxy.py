from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi.responses import JSONResponse

from app.auth.models import CurrentUser
from app.auth.internal_identity import (
    INTERNAL_USER_HEADER,
    decode_internal_user,
    encode_internal_user,
)


def test_scheduled_task_proxy_matches_full_namespace_for_web_only():
    from app.core.scheduled_task_worker_proxy import (
        build_worker_scheduled_tasks_url,
        should_proxy_scheduled_tasks_request,
    )

    assert should_proxy_scheduled_tasks_request("/api/scheduled-tasks", "web")
    assert should_proxy_scheduled_tasks_request(
        "/api/scheduled-tasks/task-1/execute",
        "web",
    )
    assert should_proxy_scheduled_tasks_request(
        "/api/scheduled-tasks/executions/exec-1/retry-delivery",
        "web",
    )
    assert not should_proxy_scheduled_tasks_request(
        "/api/scheduled-tasks",
        "worker",
    )
    assert not should_proxy_scheduled_tasks_request(
        "/api/scheduled-tasks",
        "web",
        scheduled_tasks_enabled=False,
    )
    assert not should_proxy_scheduled_tasks_request("/api/social/users", "web")
    assert (
        build_worker_scheduled_tasks_url(
            "http://127.0.0.1:8011/",
            "/api/scheduled-tasks",
            "enabled_only=true",
        )
        == "http://127.0.0.1:8011/api/scheduled-tasks?enabled_only=true"
    )


def test_worker_internal_api_exposes_scheduled_tasks(monkeypatch):
    from app.api import scheduled_task_routes
    from app.lifecycle.social_worker_api import create_social_worker_api_app
    from app.scheduled_tasks.models import ScheduledTask

    task = ScheduledTask(
        task_id="task-event",
        name="event task",
        description="event task",
        execution_mode="social",
        trigger_type="event",
        event_type="xuchang.station_deviation.alert_created",
        broadcast_enabled=False,
        prompt="run",
    )

    class FakeService:
        def list_tasks(self, enabled_only=False):
            return [task]

        def get_scheduler_status(self):
            return {"scheduled_tasks": []}

    monkeypatch.setattr(
        scheduled_task_routes,
        "get_scheduled_task_service",
        lambda: FakeService(),
    )
    app = create_social_worker_api_app(
        SimpleNamespace(channel_manager=None),
        internal_token="secret",
    )
    client = TestClient(app)

    assert client.get("/api/scheduled-tasks").status_code == 403
    # 仅提供共享令牌但没有内部身份时，路由层鉴权拒绝访问
    response = client.get(
        "/api/scheduled-tasks",
        headers={"x-social-worker-token": "secret"},
    )
    assert response.status_code == 401

    admin_user = CurrentUser(
        id="admin-1",
        username="admin",
        display_name="管理员",
        is_admin=True,
    )
    response = client.get(
        "/api/scheduled-tasks",
        headers={
            "x-social-worker-token": "secret",
            INTERNAL_USER_HEADER: encode_internal_user(admin_user, secret="secret"),
        },
    )

    assert response.status_code == 200
    assert response.json()[0]["task"]["task_id"] == "task-event"


def test_scheduled_task_proxy_returns_503_when_worker_is_unavailable(monkeypatch):
    from app.core.scheduled_task_worker_proxy import (
        ScheduledTaskWorkerProxyMiddleware,
    )

    async def fail_request(*args, **kwargs):
        request = httpx.Request("GET", "http://127.0.0.1:8011/api/scheduled-tasks")
        raise httpx.ConnectError("worker down", request=request)

    monkeypatch.setattr(httpx.AsyncClient, "request", fail_request)
    app = FastAPI()

    @app.get("/api/scheduled-tasks")
    async def local_tasks():
        return JSONResponse({"source": "web"})

    app.add_middleware(
        ScheduledTaskWorkerProxyMiddleware,
        app_role="web",
        worker_base_url="http://127.0.0.1:8011",
        worker_token="secret",
    )
    response = TestClient(app).get("/api/scheduled-tasks")

    assert response.status_code == 503
    assert "Scheduled task worker unavailable" in response.json()["detail"]


def test_scheduled_task_proxy_builds_one_client_and_times_out_per_request(monkeypatch):
    """构建默认校验的 httpx 客户端要加载 CA 证书包（广东主机 6~8 秒），只能建一次。"""
    from app.core.scheduled_task_worker_proxy import (
        ScheduledTaskWorkerProxyMiddleware,
    )

    built = []
    real_client = httpx.AsyncClient

    class CountingClient(real_client):
        def __init__(self, *args, **kwargs):
            built.append(kwargs)
            super().__init__(*args, **kwargs)

    timeouts = []

    async def record_request(self, method, url, **kwargs):
        timeouts.append(kwargs["timeout"])
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(httpx, "AsyncClient", CountingClient)
    monkeypatch.setattr(real_client, "request", record_request)

    app = FastAPI()
    app.add_middleware(
        ScheduledTaskWorkerProxyMiddleware,
        app_role="web",
        worker_base_url="http://127.0.0.1:8011",
        worker_token="secret",
    )
    client = TestClient(app)

    assert client.get("/api/scheduled-tasks").status_code == 200
    assert client.get("/api/scheduled-tasks/statistics/summary").status_code == 200
    assert client.post("/api/scheduled-tasks/task-1/execute").status_code == 200

    assert len(built) == 1
    # worker 走明文 HTTP，不协商 TLS，不应为 CA 证书包加载付出秒级阻塞
    assert built[0]["verify"] is False
    assert [timeout.read for timeout in timeouts] == [20.0, 20.0, 1900.0]


def test_scheduled_task_proxy_closes_shared_client_on_shutdown(monkeypatch):
    from app.core.scheduled_task_worker_proxy import (
        ScheduledTaskWorkerProxyMiddleware,
    )

    closed = []
    real_client = httpx.AsyncClient

    class TrackingClient(real_client):
        async def aclose(self):
            closed.append(True)
            await super().aclose()

    async def fail_request(*args, **kwargs):
        request = httpx.Request("GET", "http://127.0.0.1:8011/api/scheduled-tasks")
        raise httpx.ConnectError("worker down", request=request)

    monkeypatch.setattr(httpx, "AsyncClient", TrackingClient)
    monkeypatch.setattr(real_client, "request", fail_request)

    app = FastAPI()
    app.add_middleware(
        ScheduledTaskWorkerProxyMiddleware,
        app_role="web",
        worker_base_url="http://127.0.0.1:8011",
        worker_token="secret",
    )

    with TestClient(app) as client:
        assert client.get("/api/scheduled-tasks").status_code == 503
    assert closed == [True]


def test_proxy_replaces_spoofed_identity_with_authenticated_request_user(monkeypatch):
    from app.core.scheduled_task_worker_proxy import ScheduledTaskWorkerProxyMiddleware

    captured = {}

    async def capture_request(*args, **kwargs):
        captured.update(kwargs.get("headers") or {})
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(httpx.AsyncClient, "request", capture_request)

    class InjectAuthenticatedUser:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            scope = dict(scope)
            scope["state"] = {
                **dict(scope.get("state") or {}),
                "current_user": CurrentUser(
                    id="creator-1",
                    username="creator",
                    display_name="任务创建人",
                    role_codes=("ADMIN",),
                    is_admin=True,
                    auth_source="mock",
                ),
            }
            await self.app(scope, receive, send)

    app = FastAPI()
    app.add_middleware(
        ScheduledTaskWorkerProxyMiddleware,
        app_role="web",
        worker_base_url="http://127.0.0.1:8011",
        worker_token="secret",
    )
    wrapped = InjectAuthenticatedUser(app)

    response = TestClient(wrapped).post(
        "/api/scheduled-tasks",
        headers={INTERNAL_USER_HEADER: encode_internal_user(CurrentUser(
            id="attacker",
            username="attacker",
            display_name="攻击者",
        ))},
        json={"name": "task"},
    )

    assert response.status_code == 200
    forwarded = decode_internal_user(captured[INTERNAL_USER_HEADER], secret="secret")
    assert forwarded.id == "creator-1"
    assert forwarded.username == "creator"
    assert forwarded.display_name == "任务创建人"
    assert forwarded.is_admin is True


def test_worker_restores_trusted_identity_for_task_creation(monkeypatch):
    from app.api import scheduled_task_routes
    from app.lifecycle.social_worker_api import create_social_worker_api_app

    class FakeService:
        def __init__(self):
            self.created = None

        def create_task(self, task):
            self.created = task
            return task

        def get_scheduler_status(self):
            return {"scheduled_tasks": []}

    service = FakeService()
    monkeypatch.setattr(
        scheduled_task_routes,
        "get_scheduled_task_service",
        lambda: service,
    )
    app = create_social_worker_api_app(
        SimpleNamespace(channel_manager=None),
        internal_token="secret",
    )
    user = CurrentUser(
        id="creator-1",
        username="creator",
        display_name="任务创建人",
        auth_source="mock",
    )

    response = TestClient(app).post(
        "/api/scheduled-tasks",
        headers={
            "x-social-worker-token": "secret",
            INTERNAL_USER_HEADER: encode_internal_user(user, secret="secret"),
        },
        json={
            "name": "测试任务",
            "description": "测试内部身份传递",
            "workspace_entry": {
                "enabled": True,
                "title": "测试业务入口",
            },
            "schedule_type": "once",
            "run_at": "2026-07-18T12:00:00",
            "prompt": "执行",
            "prompt": "执行",
        },
    )

    assert response.status_code == 200
    assert service.created.owner_user_id == "creator-1"
    assert service.created.owner_username == "creator"
    assert service.created.owner_display_name == "任务创建人"
    assert service.created.workspace_entry.enabled is True
    assert service.created.workspace_entry.title == "测试业务入口"
    assert response.json()["task"]["workspace_entry"] == {
        "enabled": True,
        "title": "测试业务入口",
    }


def test_worker_rejects_malformed_internal_identity_after_token_validation():
    from app.lifecycle.social_worker_api import create_social_worker_api_app

    app = create_social_worker_api_app(
        SimpleNamespace(channel_manager=None),
        internal_token="secret",
    )
    response = TestClient(app).post(
        "/api/scheduled-tasks",
        headers={
            "x-social-worker-token": "secret",
            INTERNAL_USER_HEADER: "not-base64!",
        },
        json={},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "invalid_internal_identity"}


@pytest.mark.asyncio
async def test_worker_rejects_unsigned_identity_from_non_loopback_peer():
    from app.lifecycle.social_worker_api import create_social_worker_api_app

    app = create_social_worker_api_app(
        SimpleNamespace(channel_manager=None),
        internal_token="",
    )
    transport = httpx.ASGITransport(
        app=app,
        client=("203.0.113.10", 12345),
    )
    async with httpx.AsyncClient(transport=transport, base_url="http://worker") as client:
        response = await client.post(
            "/api/scheduled-tasks",
            headers={INTERNAL_USER_HEADER: encode_internal_user(CurrentUser(
                id="attacker",
                username="attacker",
                display_name="攻击者",
            ))},
            json={},
        )

    assert response.status_code == 503
    assert response.json() == {"detail": "internal_identity_transport_not_configured"}


@pytest.mark.asyncio
async def test_authenticated_web_request_creates_worker_task_for_resolved_user(
    monkeypatch,
):
    from app.api import scheduled_task_routes
    from app.auth.middleware import GatewayAuthenticationMiddleware
    from app.core.scheduled_task_worker_proxy import ScheduledTaskWorkerProxyMiddleware
    from app.lifecycle.social_worker_api import create_social_worker_api_app

    class FakeService:
        def __init__(self):
            self.created = None

        def create_task(self, task):
            self.created = task
            return task

        def get_scheduler_status(self):
            return {"scheduled_tasks": []}

    class FakeAuthService:
        async def authenticate(self, token, sys_code):
            return CurrentUser(
                id="creator-e2e",
                username="e2e-user",
                display_name="端到端用户",
                auth_source="mock",
            )

    service = FakeService()
    monkeypatch.setattr(
        scheduled_task_routes,
        "get_scheduled_task_service",
        lambda: service,
    )
    worker_app = create_social_worker_api_app(
        SimpleNamespace(channel_manager=None),
        internal_token="secret",
    )
    original_request = httpx.AsyncClient.request

    async def forward_to_worker(self, method, url, **kwargs):
        if not str(url).startswith("http://worker"):
            return await original_request(self, method, url, **kwargs)
        transport = httpx.ASGITransport(
            app=worker_app,
            client=("127.0.0.1", 12345),
        )
        async with httpx.AsyncClient(transport=transport) as worker_client:
            return await original_request(worker_client, method, url, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "request", forward_to_worker)

    web_app = FastAPI()
    web_app.add_middleware(
        ScheduledTaskWorkerProxyMiddleware,
        app_role="web",
        worker_base_url="http://worker",
        worker_token="secret",
    )
    web_app.add_middleware(
        GatewayAuthenticationMiddleware,
        settings=SimpleNamespace(
            auth_mode="mock",
            auth_sys_code="SUYUAN",
            auth_docs_public=False,
            trusted_gateway_networks_list=["127.0.0.1/32"],
        ),
        auth_service=FakeAuthService(),
    )

    transport = httpx.ASGITransport(app=web_app, client=("127.0.0.1", 12345))
    async with httpx.AsyncClient(transport=transport, base_url="http://web") as web_client:
        response = await web_client.post(
            "/api/scheduled-tasks",
            json={
                "name": "端到端任务",
                "description": "验证完整身份链路",
                "schedule_type": "once",
                "run_at": "2026-07-18T12:00:00",
                "prompt": "执行",
                "prompt": "执行",
            },
        )

    assert response.status_code == 200
    assert service.created.owner_user_id == "creator-e2e"
    assert service.created.owner_username == "e2e-user"
    assert service.created.owner_display_name == "端到端用户"

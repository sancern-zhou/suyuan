"""江苏微信群 RPA 推送队列 API：机器令牌鉴权、取发回执全链路、积压状态。"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.jiangsu_wechat_push_routes import router
from app.auth.dependencies import optional_current_user
from app.auth.errors import AuthenticationRejected
from app.auth.middleware import GatewayAuthenticationMiddleware
from app.auth.share_access import ShareAccessService
from app.scenarios.jiangsu_wechat_push import wechat_push_queue as queue
from config.settings import Settings
from config.settings import settings as app_settings

QUEUE_REGISTRY_PATCH = (
    "app.scenarios.jiangsu_wechat_push.wechat_push_queue.get_data_registry"
)


@pytest.fixture
def token_client(tmp_path, monkeypatch):
    """带部署级机器令牌的客户端（模拟本机推送 agent 免登录直连）。"""
    monkeypatch.setattr(QUEUE_REGISTRY_PATCH, lambda: tmp_path)
    monkeypatch.setattr(app_settings, "machine_access_token", "agent-token-1")
    monkeypatch.setattr(app_settings, "machine_api_prefix", "/api/jiangsu-wechat-push")
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), tmp_path


@pytest.fixture
def admin_client(tmp_path, monkeypatch):
    monkeypatch.setattr(QUEUE_REGISTRY_PATCH, lambda: tmp_path)
    monkeypatch.setattr(app_settings, "machine_access_token", "")
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[optional_current_user] = lambda: SimpleNamespace(
        is_admin=True
    )
    return TestClient(app)


def _headers(token="agent-token-1"):
    return {"Authorization": f"Bearer {token}"}


def _enqueue(registry, text="【智能事件派单】站点告警待处置。", **kwargs):
    return queue.enqueue_wechat_message(
        "smart_event_dispatch",
        text,
        target_group="江苏苏力运维群",
        metadata={"event_id": "evt-1", "site_id": "1005A", "site_name": "市一中"},
        root=registry,
        **kwargs,
    )


def test_pending_disabled_without_token(tmp_path, monkeypatch):
    monkeypatch.setattr(QUEUE_REGISTRY_PATCH, lambda: tmp_path)
    monkeypatch.setattr(app_settings, "machine_access_token", "")
    app = FastAPI()
    app.include_router(router)

    response = TestClient(app).get("/api/jiangsu-wechat-push/pending")
    assert response.status_code == 403
    assert response.json()["detail"] == "wechat_push_disabled"


def test_pending_rejects_missing_and_wrong_token(token_client):
    client, _ = token_client
    assert client.get("/api/jiangsu-wechat-push/pending").status_code == 401
    wrong = client.get(
        "/api/jiangsu-wechat-push/pending", headers=_headers("wrong-token")
    )
    assert wrong.status_code == 401


def test_pending_empty_writes_agent_heartbeat(token_client):
    client, registry = token_client

    response = client.get(
        "/api/jiangsu-wechat-push/pending?agent_id=dev-pc", headers=_headers()
    )

    assert response.status_code == 200
    assert response.json() == {"messages": [], "count": 0}
    status = queue.push_status_snapshot(root=registry)
    assert status["agent"]["agent"]["agent_id"] == "dev-pc"
    assert status["agent"]["last_seen_at"]


def test_full_flow_enqueue_fetch_ack_sent(token_client):
    client, registry = token_client
    record = _enqueue(registry)

    fetched = client.get("/api/jiangsu-wechat-push/pending", headers=_headers())
    assert fetched.status_code == 200
    messages = fetched.json()["messages"]
    assert len(messages) == 1
    assert messages[0]["id"] == record["id"]
    assert "智能事件派单" in messages[0]["text"]
    assert messages[0]["target_group"] == "江苏苏力运维群"
    assert messages[0]["metadata"]["event_id"] == "evt-1"
    assert messages[0]["metadata"]["site_name"] == "市一中"
    assert messages[0]["attempts"] == 0

    acked = client.post(
        "/api/jiangsu-wechat-push/ack",
        json={"id": record["id"], "status": "sent", "agent_id": "dev-pc"},
        headers=_headers(),
    )
    assert acked.status_code == 200
    assert acked.json()["result"] == "archived_sent"

    assert client.get(
        "/api/jiangsu-wechat-push/pending", headers=_headers()
    ).json()["count"] == 0
    # 重复 ack 幂等
    repeat = client.post(
        "/api/jiangsu-wechat-push/ack",
        json={"id": record["id"], "status": "sent"},
        headers=_headers(),
    )
    assert repeat.json()["result"] == "unknown"


def test_ack_failed_requeues_then_archives(token_client):
    client, registry = token_client
    record = _enqueue(registry)

    for expected_attempts in (1, 2):
        result = client.post(
            "/api/jiangsu-wechat-push/ack",
            json={"id": record["id"], "status": "failed", "detail": "微信窗口未找到"},
            headers=_headers(),
        ).json()["result"]
        assert result == "requeued"
        pending = queue.list_pending_messages(root=registry)
        assert len(pending) == 1
        assert pending[0]["attempts"] == expected_attempts
        assert "微信窗口" in pending[0]["last_error"]

    third = client.post(
        "/api/jiangsu-wechat-push/ack",
        json={"id": record["id"], "status": "failed"},
        headers=_headers(),
    ).json()["result"]
    assert third == "archived_failed"
    assert queue.list_pending_messages(root=registry) == []
    assert queue.push_status_snapshot(root=registry)["failed_count"] == 1


def test_ack_rejects_bad_status_and_unsafe_id(token_client):
    client, registry = token_client
    record = _enqueue(registry)

    bad_status = client.post(
        "/api/jiangsu-wechat-push/ack",
        json={"id": record["id"], "status": "maybe"},
        headers=_headers(),
    )
    assert bad_status.status_code == 400

    traversal = client.post(
        "/api/jiangsu-wechat-push/ack",
        json={"id": "../escape", "status": "sent"},
        headers=_headers(),
    )
    assert traversal.status_code == 400
    assert queue.list_pending_messages(root=registry)[0]["id"] == record["id"]


def test_admin_reads_status_without_token(admin_client, tmp_path):
    _enqueue(tmp_path)

    response = admin_client.get("/api/jiangsu-wechat-push/status")

    assert response.status_code == 200
    body = response.json()
    assert body["pending_count"] == 1
    assert body["sent_count"] == 0
    assert body["failed_count"] == 0
    assert body["oldest_pending_created_at"]


def test_non_admin_login_is_forbidden(tmp_path, monkeypatch):
    monkeypatch.setattr(QUEUE_REGISTRY_PATCH, lambda: tmp_path)
    monkeypatch.setattr(app_settings, "machine_access_token", "agent-token-1")
    monkeypatch.setattr(app_settings, "machine_api_prefix", "/api/jiangsu-wechat-push")
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[optional_current_user] = lambda: SimpleNamespace(
        is_admin=False
    )

    response = TestClient(app).get("/api/jiangsu-wechat-push/status")
    assert response.status_code == 403
    assert response.json()["detail"] == "wechat_push_admin_only"


def _patch_media_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "app.api.jiangsu_wechat_push_routes.resolve_agent_path",
        lambda p: tmp_path / p,
    )
    monkeypatch.setattr(
        "app.api.jiangsu_wechat_push_routes.get_data_registry",
        lambda: tmp_path,
    )


def test_media_endpoint_serves_registry_image(token_client, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.api.jiangsu_wechat_push_routes.resolve_agent_path",
        lambda p: tmp_path / p,
    )
    monkeypatch.setattr(
        "app.api.jiangsu_wechat_push_routes.get_data_registry",
        lambda: tmp_path,
    )
    client, registry = token_client
    media_rel = "jiangsu_wechat_push_selftest/chart.png"
    image_file = tmp_path / media_rel
    image_file.parent.mkdir(parents=True, exist_ok=True)
    image_file.write_bytes(b"\x89PNG-fake-bytes")
    record = queue.enqueue_wechat_message(
        "smart_event_dispatch",
        "带图派单",
        media=[media_rel, "jiangsu_wechat_push_selftest/missing.png"],
        root=registry,
    )

    ok = client.get(
        f"/api/jiangsu-wechat-push/media/{record['id']}/0", headers=_headers()
    )
    assert ok.status_code == 200
    assert ok.content == b"\x89PNG-fake-bytes"
    assert ok.headers["content-type"] == "image/png"

    # 越界 / 缺文件 / 消息不存在
    out_of_range = client.get(
        f"/api/jiangsu-wechat-push/media/{record['id']}/5", headers=_headers()
    )
    assert out_of_range.status_code == 404
    missing_file = client.get(
        f"/api/jiangsu-wechat-push/media/{record['id']}/1", headers=_headers()
    )
    assert missing_file.status_code == 404
    missing_msg = client.get(
        "/api/jiangsu-wechat-push/media/wx-none/0", headers=_headers()
    )
    assert missing_msg.status_code == 404
    negative = client.get(
        f"/api/jiangsu-wechat-push/media/{record['id']}/-1", headers=_headers()
    )
    assert negative.status_code == 400


def test_media_endpoint_serves_archived_message(token_client, tmp_path, monkeypatch):
    _patch_media_paths(monkeypatch, tmp_path)
    client, registry = token_client
    media_rel = "jiangsu_wechat_push_selftest/chart.png"
    image_file = tmp_path / media_rel
    image_file.parent.mkdir(parents=True, exist_ok=True)
    image_file.write_bytes(b"\x89PNG-archived")
    record = queue.enqueue_wechat_message(
        "smart_event_dispatch", "正文", media=[media_rel], root=registry
    )
    client.post(
        "/api/jiangsu-wechat-push/ack",
        json={"id": record["id"], "status": "sent"},
        headers=_headers(),
    )

    ok = client.get(
        f"/api/jiangsu-wechat-push/media/{record['id']}/0", headers=_headers()
    )
    assert ok.status_code == 200
    assert ok.content == b"\x89PNG-archived"


def test_media_outside_registry_is_404(token_client, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.api.jiangsu_wechat_push_routes.resolve_agent_path",
        lambda p: tmp_path / p,
    )
    client, registry = token_client
    outside = tmp_path / "outside_secret.png"
    outside.write_bytes(b"secret")
    record = queue.enqueue_wechat_message(
        "smart_event_dispatch", "正文", media=["outside_secret.png"], root=registry
    )

    response = client.get(
        f"/api/jiangsu-wechat-push/media/{record['id']}/0", headers=_headers()
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "media_outside_registry"


def test_media_requires_token(token_client, tmp_path):
    client, registry = token_client
    assert client.get(
        "/api/jiangsu-wechat-push/media/wx-1/0"
    ).status_code == 401


def _patch_attachment_paths(monkeypatch, tmp_path, registry_root=None):
    monkeypatch.setattr(
        "app.api.jiangsu_wechat_push_routes.resolve_agent_path",
        lambda p: tmp_path / p,
    )
    monkeypatch.setattr(
        "app.api.jiangsu_wechat_push_routes.get_data_registry",
        lambda: registry_root or tmp_path,
    )


def test_attachment_endpoint_serves_report_docx(token_client, tmp_path, monkeypatch):
    _patch_attachment_paths(monkeypatch, tmp_path)
    client, registry = token_client
    docx_rel = "reports/jiangsu/report.docx"
    docx_file = tmp_path / docx_rel
    docx_file.parent.mkdir(parents=True, exist_ok=True)
    docx_file.write_bytes(b"fake-docx-bytes")
    record = queue.enqueue_wechat_message(
        "smart_event_dispatch",
        "【智能事件派单】正文",
        attachments=[{
            "path": docx_rel,
            "filename": "派单通报_20261220.docx",
            "mime": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        }],
        root=registry,
    )
    assert record is not None

    ok = client.get(
        f"/api/jiangsu-wechat-push/attachment/{record['id']}/0", headers=_headers()
    )
    assert ok.status_code == 200
    assert ok.content == b"fake-docx-bytes"
    assert ok.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert "filename" in ok.headers.get("content-disposition", "")

    out_of_range = client.get(
        f"/api/jiangsu-wechat-push/attachment/{record['id']}/5", headers=_headers()
    )
    assert out_of_range.status_code == 404
    assert out_of_range.json()["detail"] == "attachment_index_out_of_range"
    negative = client.get(
        f"/api/jiangsu-wechat-push/attachment/{record['id']}/-1", headers=_headers()
    )
    assert negative.status_code == 400
    missing_msg = client.get(
        "/api/jiangsu-wechat-push/attachment/wx-none/0", headers=_headers()
    )
    assert missing_msg.status_code == 404


def test_attachment_rejects_unsupported_and_outside_registry(
    token_client, tmp_path, monkeypatch
):
    client, registry = token_client
    exe_rel = "reports/jiangsu/tool.exe"
    exe_file = tmp_path / exe_rel
    exe_file.parent.mkdir(parents=True, exist_ok=True)
    exe_file.write_bytes(b"binary")
    unsupported = queue.enqueue_wechat_message(
        "smart_event_dispatch",
        "【智能事件派单】正文",
        attachments=[{"path": exe_rel, "filename": "tool.exe"}],
        root=registry,
    )
    assert unsupported is not None
    _patch_attachment_paths(monkeypatch, tmp_path)

    rejected = client.get(
        f"/api/jiangsu-wechat-push/attachment/{unsupported['id']}/0",
        headers=_headers(),
    )
    assert rejected.status_code == 404
    assert rejected.json()["detail"] == "unsupported_attachment_type"

    outside_rel = "outside_secret.docx"
    (tmp_path / outside_rel).write_bytes(b"secret")
    outside = queue.enqueue_wechat_message(
        "smart_event_dispatch",
        "【智能事件派单】正文",
        attachments=[{"path": outside_rel, "filename": outside_rel}],
        root=registry,
    )
    assert outside is not None
    _patch_attachment_paths(monkeypatch, tmp_path, registry_root=tmp_path / "registry")

    response = client.get(
        f"/api/jiangsu-wechat-push/attachment/{outside['id']}/0", headers=_headers()
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "attachment_outside_registry"


def test_pending_caps_hold_attachments_for_legacy_agent(token_client):
    client, registry = token_client
    queue.enqueue_wechat_message(
        "smart_event_dispatch",
        "【智能事件派单】带附件",
        attachments=[{"path": "backend/backend_data_registry/reports/r/report.docx"}],
        root=registry,
    )

    legacy = client.get("/api/jiangsu-wechat-push/pending", headers=_headers())
    assert legacy.status_code == 200
    assert legacy.json()["count"] == 0
    assert queue.list_pending_messages(root=registry)

    capable = client.get(
        "/api/jiangsu-wechat-push/pending?caps=attachments", headers=_headers()
    )
    assert capable.status_code == 200
    assert capable.json()["count"] == 1
    assert capable.json()["messages"][0]["attachments"][0]["path"].endswith(".docx")


class _RejectingAuthService:
    """网关认证服务替身：机器令牌放行不应走到这里。"""

    def __init__(self):
        self.calls = []

    async def authenticate(self, token, sys_code):
        self.calls.append((token, sys_code))
        raise AuthenticationRejected("rejected")


def _gateway_app(service, **machine):
    """挂真实鉴权中间件的应用，验证共享层机器令牌到本路由的全链路。"""
    app = FastAPI()
    app.add_middleware(
        GatewayAuthenticationMiddleware,
        settings=Settings(
            _env_file=None,
            auth_mode="company",
            auth_sys_code="SUYUAN",
            trusted_gateway_networks="127.0.0.1/32",
            **machine,
        ),
        auth_service=service,
        share_access=ShareAccessService("test-preview-secret", ttl_seconds=60),
    )
    app.include_router(router)
    return app


async def _gateway_call(app, path, method="GET", token=None, **kwargs):
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, headers=headers, **kwargs)


@pytest.mark.asyncio
async def test_machine_token_passes_gateway_and_route_rechecks_same_token(
    tmp_path, monkeypatch
):
    """共享层部署级机器令牌全链路：中间件按前缀放行，路由层复核同一令牌。"""
    monkeypatch.setattr(QUEUE_REGISTRY_PATCH, lambda: tmp_path)
    monkeypatch.setattr(app_settings, "machine_access_token", "agent-token-1")
    monkeypatch.setattr(app_settings, "machine_api_prefix", "/api/jiangsu-wechat-push")
    service = _RejectingAuthService()
    app = _gateway_app(
        service,
        machine_api_prefix="/api/jiangsu-wechat-push",
        machine_access_token="agent-token-1",
    )

    ok = await _gateway_call(
        app, "/api/jiangsu-wechat-push/pending?agent_id=gw-pc", token="agent-token-1"
    )
    assert ok.status_code == 200
    assert ok.json() == {"messages": [], "count": 0}
    # 免网关登录：不经过认证服务
    assert service.calls == []
    # POST 同样放行并到达路由层（非法回执状态由路由判 400）
    acked = await _gateway_call(
        app,
        "/api/jiangsu-wechat-push/ack",
        method="POST",
        token="agent-token-1",
        json={"id": "wx-1", "status": "maybe"},
    )
    assert acked.status_code == 400
    assert service.calls == []

    # 错误令牌 / 缺令牌在中间件即被拒
    wrong = await _gateway_call(app, "/api/jiangsu-wechat-push/pending", token="wrong")
    assert wrong.status_code == 401
    missing = await _gateway_call(app, "/api/jiangsu-wechat-push/pending")
    assert missing.status_code == 401


@pytest.mark.parametrize("prefix", ["", "/api/other-machine"])
def test_route_disabled_when_prefix_missing_or_not_covering(
    tmp_path, monkeypatch, prefix
):
    """路由层自成一道闸：令牌配了但前缀缺省或不覆盖本路由，按未启用处理。"""
    monkeypatch.setattr(QUEUE_REGISTRY_PATCH, lambda: tmp_path)
    monkeypatch.setattr(app_settings, "machine_access_token", "agent-token-1")
    monkeypatch.setattr(app_settings, "machine_api_prefix", prefix)
    app = FastAPI()
    app.include_router(router)

    response = TestClient(app).get(
        "/api/jiangsu-wechat-push/pending", headers=_headers()
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "wechat_push_disabled"


def test_shared_settings_no_longer_carry_project_named_push_token():
    """推送令牌走共享层机器令牌，共享 settings 不保留江苏命名的放行配置。"""
    assert not hasattr(app_settings, "jiangsu_wechat_push_token")
    assert not hasattr(app_settings, "jiangsu_wechat_push_api_prefix")
    assert hasattr(app_settings, "machine_access_token")
    assert hasattr(app_settings, "machine_api_prefix")

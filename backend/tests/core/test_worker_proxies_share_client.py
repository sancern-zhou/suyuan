"""web -> app.worker 的代理中间件共用一个 httpx 客户端。

构建默认校验的 httpx 客户端要加载 CA 证书包，在广东 Windows 主机上需要 6~8 秒并
同步阻塞事件循环；代理若逐请求新建客户端，每次转发都会卡住 web 进程数秒。
"""

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.fetcher_worker_proxy import FetcherWorkerProxyMiddleware
from app.core.social_account_worker_proxy import SocialAccountWorkerProxyMiddleware

PROXIES = [
    (FetcherWorkerProxyMiddleware, "/api/fetchers/list"),
    (SocialAccountWorkerProxyMiddleware, "/api/social/accounts"),
]


@pytest.mark.parametrize("middleware_cls, path", PROXIES)
def test_worker_proxy_builds_one_client_for_a_plain_http_worker(
    monkeypatch,
    middleware_cls,
    path,
):
    built = []
    real_client = httpx.AsyncClient

    class CountingClient(real_client):
        def __init__(self, *args, **kwargs):
            built.append(kwargs)
            super().__init__(*args, **kwargs)

    async def ok_request(*args, **kwargs):
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(httpx, "AsyncClient", CountingClient)
    monkeypatch.setattr(real_client, "request", ok_request)

    app = FastAPI()
    app.add_middleware(
        middleware_cls,
        app_role="web",
        worker_base_url="http://127.0.0.1:8011",
        worker_token="secret",
    )

    with TestClient(app) as client:
        assert client.get(path).status_code == 200
        assert client.get(path).status_code == 200

    assert len(built) == 1
    # worker 走明文 HTTP，不协商 TLS，不应为 CA 证书包加载付出秒级阻塞
    assert built[0]["verify"] is False

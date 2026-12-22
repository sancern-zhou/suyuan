"""One reusable httpx client shared by the web -> app.worker proxy middlewares."""

from __future__ import annotations

import asyncio
from urllib.parse import urlparse

import httpx

# worker 端 uvicorn 默认 5 秒关闭空闲 keep-alive 连接；客户端提前弃用空闲连接，
# 避免复用一条刚好被对端关闭的连接而报 RemoteProtocolError。
KEEPALIVE_EXPIRY_SECONDS = 3.0


class WorkerHttpClient:
    """Owns a single ``httpx.AsyncClient`` for one worker base URL.

    构建默认校验的 httpx 客户端要加载 CA 证书包；广东 Windows 主机 conda 自带的
    OpenSSL 3.0 上这是平方级耗时（certifi 120 张约 6~8 秒），且同步阻塞事件循环。
    代理中间件因此共用一个客户端，超时按请求传递。
    """

    def __init__(self, base_url: str):
        self._base_url = base_url
        self._client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()

    async def request(
        self,
        *,
        method: str,
        url: str,
        content: bytes,
        headers: dict[str, str],
        timeout: httpx.Timeout,
    ) -> httpx.Response:
        async with self._lock:
            if self._client is None:
                self._client = await asyncio.to_thread(self._build)
            client = self._client
        return await client.request(
            method=method,
            url=url,
            content=content,
            headers=headers,
            timeout=timeout,
        )

    async def aclose(self) -> None:
        async with self._lock:
            client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    def _build(self) -> httpx.AsyncClient:
        # worker 走明文 HTTP 时不协商 TLS，证书校验无从谈起，跳过 CA 证书包加载。
        verify_tls = urlparse(self._base_url).scheme.lower() == "https"
        return httpx.AsyncClient(
            verify=verify_tls,
            limits=httpx.Limits(keepalive_expiry=KEEPALIVE_EXPIRY_SECONDS),
        )

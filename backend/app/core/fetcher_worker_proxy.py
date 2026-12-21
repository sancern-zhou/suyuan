"""Proxy fetcher management requests from web workers to app.worker."""

from __future__ import annotations

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

from app.auth.internal_identity import INTERNAL_USER_HEADER, encode_internal_user
from app.auth.models import CurrentUser
from app.core.worker_http_client import WorkerHttpClient


FETCHERS_PREFIX = "/api/fetchers"
PROXIED_FETCHER_SUBPATHS = {"status", "list", "start", "stop"}
FETCHER_OPERATIONS = {"trigger", "pause", "resume"}


def should_proxy_fetchers_request(
    path: str,
    app_role: str | None,
    *,
    fetchers_enabled: bool = True,
) -> bool:
    """Return True when a web process should forward fetcher management requests."""
    if not fetchers_enabled:
        return False
    role = (app_role or "web").strip().lower()
    if role != "web":
        return False

    if not path.startswith(f"{FETCHERS_PREFIX}/"):
        return False

    subpath = path.removeprefix(f"{FETCHERS_PREFIX}/")
    if subpath in PROXIED_FETCHER_SUBPATHS:
        return True
    parts = subpath.split("/")
    return len(parts) == 2 and parts[0] in FETCHER_OPERATIONS and bool(parts[1])


def build_worker_fetchers_url(base_url: str, path: str, query_string: str = "") -> str:
    """Build the worker URL while preserving the original path and query string."""
    url = f"{base_url.rstrip('/')}{path}"
    if query_string:
        url = f"{url}?{query_string}"
    return url


class FetcherWorkerProxyMiddleware:
    """Forward fetcher lifecycle requests from web workers to app.worker."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        app_role: str,
        worker_base_url: str,
        worker_token: str = "",
        timeout_seconds: float = 30.0,
        fetchers_enabled: bool = True,
    ):
        self.app = app
        self.app_role = app_role
        self.worker_base_url = worker_base_url
        self.worker_token = worker_token
        self.timeout_seconds = timeout_seconds
        self.fetchers_enabled = fetchers_enabled
        self._http = WorkerHttpClient(worker_base_url)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            try:
                await self.app(scope, receive, send)
            finally:
                await self._http.aclose()
            return

        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if not should_proxy_fetchers_request(
            path,
            self.app_role,
            fetchers_enabled=self.fetchers_enabled,
        ):
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        query_string = scope.get("query_string", b"").decode("latin-1")
        url = build_worker_fetchers_url(self.worker_base_url, path, query_string)
        body = await request.body()

        headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower()
            not in {"host", "content-length", INTERNAL_USER_HEADER.lower()}
        }
        if self.worker_token:
            headers["x-social-worker-token"] = self.worker_token
        current_user = (scope.get("state") or {}).get("current_user")
        if isinstance(current_user, CurrentUser):
            headers[INTERNAL_USER_HEADER] = encode_internal_user(
                current_user,
                secret=self.worker_token,
            )

        try:
            worker_response = await self._http.request(
                method=request.method,
                url=url,
                content=body,
                headers=headers,
                timeout=httpx.Timeout(self.timeout_seconds),
            )
        except httpx.RequestError as exc:
            response = JSONResponse(
                {"detail": f"Fetcher worker unavailable: {exc}"},
                status_code=503,
            )
            await response(scope, receive, send)
            return

        response_headers = {
            key: value
            for key, value in worker_response.headers.items()
            if key.lower() not in {"content-encoding", "transfer-encoding", "connection"}
        }
        response = Response(
            content=worker_response.content,
            status_code=worker_response.status_code,
            headers=response_headers,
            media_type=worker_response.headers.get("content-type"),
        )
        await response(scope, receive, send)

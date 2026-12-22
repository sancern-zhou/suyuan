"""Proxy scheduled-task management requests from Web processes to app.worker."""

from __future__ import annotations

import time

import httpx
import structlog
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

from app.auth.internal_identity import INTERNAL_USER_HEADER, encode_internal_user
from app.auth.models import CurrentUser
from app.core.worker_http_client import WorkerHttpClient


logger = structlog.get_logger()

SCHEDULED_TASKS_PREFIX = "/api/scheduled-tasks"
SLOW_PROXY_THRESHOLD_SECONDS = 2.0


def should_proxy_scheduled_tasks_request(
    path: str,
    app_role: str | None,
    *,
    scheduled_tasks_enabled: bool = True,
) -> bool:
    """Return whether a Web process must forward this scheduled-task request."""
    if not scheduled_tasks_enabled:
        return False
    role = (app_role or "web").strip().lower()
    return role == "web" and (
        path == SCHEDULED_TASKS_PREFIX
        or path.startswith(f"{SCHEDULED_TASKS_PREFIX}/")
    )


def build_worker_scheduled_tasks_url(
    base_url: str,
    path: str,
    query_string: str = "",
) -> str:
    url = f"{base_url.rstrip('/')}{path}"
    return f"{url}?{query_string}" if query_string else url


class ScheduledTaskWorkerProxyMiddleware:
    """Forward all scheduled-task CRUD and execution requests to app.worker."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        app_role: str,
        worker_base_url: str,
        worker_token: str = "",
        timeout_seconds: float = 1900.0,
        read_timeout_seconds: float = 20.0,
        scheduled_tasks_enabled: bool = True,
    ):
        self.app = app
        self.app_role = app_role
        self.worker_base_url = worker_base_url
        self.worker_token = worker_token
        self.timeout_seconds = timeout_seconds
        self.read_timeout_seconds = read_timeout_seconds
        self.scheduled_tasks_enabled = scheduled_tasks_enabled
        self._http = WorkerHttpClient(worker_base_url)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            try:
                await self.app(scope, receive, send)
            finally:
                await self._http.aclose()
            return

        if scope["type"] != "http" or not should_proxy_scheduled_tasks_request(
            scope.get("path", ""),
            self.app_role,
            scheduled_tasks_enabled=self.scheduled_tasks_enabled,
        ):
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        path = scope.get("path", "")
        query_string = scope.get("query_string", b"").decode("latin-1")
        url = build_worker_scheduled_tasks_url(
            self.worker_base_url,
            path,
            query_string,
        )
        headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower() not in {"host", "content-length", INTERNAL_USER_HEADER}
        }
        if self.worker_token:
            headers["x-social-worker-token"] = self.worker_token
        current_user = (scope.get("state") or {}).get("current_user")
        if isinstance(current_user, CurrentUser):
            headers[INTERNAL_USER_HEADER] = encode_internal_user(
                current_user,
                secret=self.worker_token,
            )

        read_timeout = (
            self.read_timeout_seconds
            if request.method in {"GET", "HEAD"}
            else self.timeout_seconds
        )
        try:
            proxy_started = time.perf_counter()
            worker_response = await self._http.request(
                method=request.method,
                url=url,
                content=await request.body(),
                headers=headers,
                timeout=httpx.Timeout(
                    connect=5.0, read=read_timeout, write=30.0, pool=5.0
                ),
            )
        except httpx.RequestError as exc:
            elapsed_ms = round((time.perf_counter() - proxy_started) * 1000)
            logger.warning(
                "scheduled_task_proxy_unavailable",
                method=request.method,
                path=path,
                elapsed_ms=elapsed_ms,
                error=str(exc),
            )
            response = JSONResponse(
                {"detail": f"Scheduled task worker unavailable: {exc}"},
                status_code=503,
            )
            await response(scope, receive, send)
            return

        elapsed_ms = round((time.perf_counter() - proxy_started) * 1000)
        if elapsed_ms >= SLOW_PROXY_THRESHOLD_SECONDS * 1000:
            logger.warning(
                "scheduled_task_proxy_slow",
                method=request.method,
                path=path,
                status=worker_response.status_code,
                elapsed_ms=elapsed_ms,
            )

        response_headers = {
            key: value
            for key, value in worker_response.headers.items()
            if key.lower()
            not in {"content-encoding", "transfer-encoding", "connection"}
        }
        response = Response(
            content=worker_response.content,
            status_code=worker_response.status_code,
            headers=response_headers,
            media_type=worker_response.headers.get("content-type"),
        )
        await response(scope, receive, send)

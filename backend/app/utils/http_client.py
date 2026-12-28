"""
HTTP client utilities with retry logic and error handling.
"""
import httpx
import asyncio
from contextlib import asynccontextmanager
from typing import Optional, Dict, Any
from config.settings import settings
import structlog

logger = structlog.get_logger()

# 导入时捕获真实类：单测常把 httpx.AsyncClient 替换成假实现（假类甚至工厂函数），
# isinstance 对照导入时的真实类才稳定——假实例不会被缓存复用，也不会被带上
# per-request timeout。
_HTTP_CLIENT_CLS = httpx.AsyncClient


# —— LLM provider 出站请求的进程级共享 AsyncClient ——
# 每次请求新建 AsyncClient，构造时会在事件循环线程上同步创建 SSL 上下文并加载
# 整个 Windows 证书库：健康机器实测约 156ms；机器加密/网络栈被安全软件钩挂时，
# 同一同步路径可把事件循环冻结分钟级（2026-12-28 事故：LLM 三个候选连续把循环
# 冻住 120s×3，平台整体无响应）。进程级复用后只在首次承担这笔开销，后续请求走
# 既有连接池（TLS 握手复用）。
_shared_http_client: Optional[httpx.AsyncClient] = None
_shared_http_client_loop: Optional[asyncio.AbstractEventLoop] = None


def get_shared_http_client() -> httpx.AsyncClient:
    """按事件循环复用共享 AsyncClient。

    只复用真实的 httpx.AsyncClient：单测里 AsyncClient 常被替换成假实现，那
    种场景直接每次新建，既保持与逐请求建客户端相同的行为，也不会把假实例缓存
    成跨用例污染。测试进程的事件循环逐用例关闭，按循环重建即可。
    """
    global _shared_http_client, _shared_http_client_loop
    loop = asyncio.get_running_loop()
    client = _shared_http_client
    if (
        isinstance(client, _HTTP_CLIENT_CLS)
        and not client.is_closed
        and _shared_http_client_loop is loop
    ):
        return client
    # 切循环时不主动 aclose 旧客户端：旧循环多半已随用例关闭，await 会失败，
    # 遗留连接交给 GC。本函数体内没有 await，同循环内无并发创建竞态。
    _shared_http_client = httpx.AsyncClient()
    _shared_http_client_loop = loop
    return _shared_http_client


@asynccontextmanager
async def shared_http_client_scope():
    """与 `async with httpx.AsyncClient(...) as client` 同形，但退出不关闭共享客户端。"""
    yield get_shared_http_client()


def client_request_kwargs(client: Any, timeout: Optional[httpx.Timeout]) -> Dict[str, Any]:
    """逐请求超时只对真实 httpx 客户端启用：单测假 client 不接受 timeout 关键字。"""
    if isinstance(client, _HTTP_CLIENT_CLS):
        return {"timeout": timeout}
    return {}


class HTTPClient:
    """Async HTTP client with retry and timeout logic."""

    def __init__(
        self,
        timeout: Optional[int] = None,
        max_retries: Optional[int] = None,
        retry_interval_ms: Optional[int] = None,
    ):
        # Use settings values if not provided, evaluated at runtime
        self.timeout = timeout if timeout is not None else settings.request_timeout_seconds
        self.max_retries = max_retries if max_retries is not None else settings.max_retries
        self.retry_interval_ms = retry_interval_ms if retry_interval_ms is not None else settings.retry_interval_ms
        self.client = httpx.AsyncClient(timeout=self.timeout)

    async def close(self):
        """Close the HTTP client."""
        await self.client.aclose()

    async def get(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        retry: bool = True,
    ) -> Dict[str, Any]:
        """
        Perform GET request with retry logic.

        Args:
            url: Request URL
            params: Query parameters
            headers: Request headers
            retry: Whether to enable retry

        Returns:
            Response JSON as dict

        Raises:
            httpx.HTTPError: If request fails after all retries
        """
        retries = 0
        last_error = None

        while retries <= (self.max_retries if retry else 0):
            try:
                # Log detailed request information
                # print(f"\n{'='*80}")
                # print(f"[HTTP GET] {url}")
                # print(f"Params: {params}")
                # print(f"Headers: {headers}")
                # print(f"Retry attempt: {retries}")
                # print(f"{'='*80}")

                logger.info(
                    "http_request_detail",
                    method="GET",
                    url=url,
                    params=params,
                    headers=headers,
                    retry_attempt=retries,
                )

                # print(f"[DEBUG] About to make HTTP GET request...")
                # print(f"[DEBUG] Timeout setting: {self.timeout}s")

                response = await self.client.get(url, params=params, headers=headers)

                # print(f"[DEBUG] Request completed! Got response object")

                # Log response details
                # print(f"\n[RESPONSE RECEIVED]")
                # print(f"Status: {response.status_code}")
                # print(f"Content-Length: {len(response.content)} bytes")
                # print(f"Response preview: {response.text[:200]}")
                # print(f"{'='*80}\n")

                logger.info(
                    "http_response_received",
                    method="GET",
                    url=url,
                    status_code=response.status_code,
                    content_length=len(response.content),
                    response_preview=response.text[:200],
                )

                response.raise_for_status()

                # Try to parse JSON
                try:
                    result = response.json()
                    logger.info(
                        "http_response_parsed",
                        method="GET",
                        url=url,
                        response_type=type(result).__name__,
                        response_keys=list(result.keys()) if isinstance(result, dict) else None,
                    )
                    return result
                except Exception as json_error:
                    logger.error(
                        "json_parse_failed",
                        method="GET",
                        url=url,
                        status_code=response.status_code,
                        response_text=response.text[:500],
                        error=str(json_error),
                    )
                    raise

            except httpx.TimeoutException as e:
                last_error = e
                logger.warning(
                    "http_request_failed",
                    method="GET",
                    url=url,
                    error=f"Timeout after {self.timeout}s",
                    error_type="TimeoutException",
                    retry_attempt=retries,
                )
                if retries < self.max_retries and retry:
                    await asyncio.sleep(self.retry_interval_ms / 1000)
                    retries += 1
                else:
                    break
            except httpx.HTTPError as e:
                last_error = e
                error_msg = f"{type(e).__name__}: {str(e)}" if str(e) else type(e).__name__
                logger.warning(
                    "http_request_failed",
                    method="GET",
                    url=url,
                    error=error_msg,
                    error_type=type(e).__name__,
                    retry_attempt=retries,
                )
                if retries < self.max_retries and retry:
                    await asyncio.sleep(self.retry_interval_ms / 1000)
                    retries += 1
                else:
                    break
            except Exception as e:
                last_error = e
                error_msg = f"{type(e).__name__}: {str(e)}" if str(e) else type(e).__name__
                logger.error(
                    "http_request_unexpected_error",
                    method="GET",
                    url=url,
                    error=error_msg,
                    error_type=type(e).__name__,
                    retry_attempt=retries,
                )
                if retries < self.max_retries and retry:
                    await asyncio.sleep(self.retry_interval_ms / 1000)
                    retries += 1
                else:
                    break

        error_msg = f"{type(last_error).__name__}: {str(last_error)}" if last_error and str(last_error) else (type(last_error).__name__ if last_error else "Unknown error")
        logger.error(
            "http_request_exhausted",
            method="GET",
            url=url,
            error=error_msg,
            error_type=type(last_error).__name__ if last_error else "Unknown",
        )
        raise last_error

    async def post(
        self,
        url: str,
        json_data: Optional[Dict[str, Any]] = None,
        data: Optional[Any] = None,
        headers: Optional[Dict[str, str]] = None,
        retry: bool = True,
        timeout: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Perform POST request with retry logic.

        Args:
            url: Request URL
            json_data: JSON body
            data: Raw body data
            headers: Request headers
            retry: Whether to enable retry
            timeout: Request timeout in seconds (uses default if not specified)

        Returns:
            Response JSON as dict

        Raises:
            httpx.HTTPError: If request fails after all retries
        """
        retries = 0
        last_error = None
        # Use provided timeout or default
        request_timeout = timeout if timeout is not None else self.timeout

        while retries <= (self.max_retries if retry else 0):
            try:
                # Log detailed request information
                import json as json_lib

                # Print full request details for debugging
                # print(f"\n{'='*80}")
                # print(f"[HTTP POST] {url}")
                # print(f"Headers: {headers}")
                # print(f"Retry attempt: {retries}")
                # print(f"Timeout: {request_timeout}s")
                # if json_data:
                #     print(f"JSON Body:")
                #     print(json_lib.dumps(json_data, ensure_ascii=False, indent=2))
                # print(f"{'='*80}")

                logger.info(
                    "http_request_detail",
                    method="POST",
                    url=url,
                    json_data=json_lib.dumps(json_data, ensure_ascii=False)[:500] if json_data else None,
                    headers=headers,
                    retry_attempt=retries,
                    timeout=request_timeout,
                )

                # Create a client with the specified timeout for this request
                async with httpx.AsyncClient(timeout=httpx.Timeout(request_timeout)) as client:
                    response = await client.post(
                        url, json=json_data, data=data, headers=headers
                    )

                # Log response details
                # print(f"\n[RESPONSE RECEIVED]")
                # print(f"Status: {response.status_code}")
                # print(f"Content-Length: {len(response.content)} bytes")
                # print(f"Response text (first 500 chars):")
                # print(response.text[:500])
                # print(f"{'='*80}\n")

                logger.info(
                    "http_response_received",
                    method="POST",
                    url=url,
                    status_code=response.status_code,
                    content_length=len(response.content),
                    response_preview=response.text[:200],
                )

                response.raise_for_status()

                # Try to parse JSON
                try:
                    result = response.json()
                    logger.info(
                        "http_response_parsed",
                        method="POST",
                        url=url,
                        response_type=type(result).__name__,
                        response_keys=list(result.keys()) if isinstance(result, dict) else None,
                    )
                    return result
                except Exception as json_error:
                    logger.error(
                        "json_parse_failed",
                        method="POST",
                        url=url,
                        status_code=response.status_code,
                        response_text=response.text[:500],
                        error=str(json_error),
                    )
                    raise

            except httpx.TimeoutException as e:
                last_error = e
                logger.warning(
                    "http_request_failed",
                    method="POST",
                    url=url,
                    error=f"Timeout after {self.timeout}s",
                    error_type="TimeoutException",
                    retry_attempt=retries,
                )
                if retries < self.max_retries and retry:
                    await asyncio.sleep(self.retry_interval_ms / 1000)
                    retries += 1
                else:
                    break
            except httpx.HTTPError as e:
                last_error = e
                error_msg = f"{type(e).__name__}: {str(e)}" if str(e) else type(e).__name__
                logger.warning(
                    "http_request_failed",
                    method="POST",
                    url=url,
                    error=error_msg,
                    error_type=type(e).__name__,
                    retry_attempt=retries,
                )
                if retries < self.max_retries and retry:
                    await asyncio.sleep(self.retry_interval_ms / 1000)
                    retries += 1
                else:
                    break
            except Exception as e:
                last_error = e
                error_msg = f"{type(e).__name__}: {str(e)}" if str(e) else type(e).__name__
                logger.error(
                    "http_request_unexpected_error",
                    method="POST",
                    url=url,
                    error=error_msg,
                    error_type=type(e).__name__,
                    retry_attempt=retries,
                )
                if retries < self.max_retries and retry:
                    await asyncio.sleep(self.retry_interval_ms / 1000)
                    retries += 1
                else:
                    break

        error_msg = f"{type(last_error).__name__}: {str(last_error)}" if last_error and str(last_error) else (type(last_error).__name__ if last_error else "Unknown error")
        logger.error(
            "http_request_exhausted",
            method="POST",
            url=url,
            error=error_msg,
            error_type=type(last_error).__name__ if last_error else "Unknown",
        )
        raise last_error


# Global HTTP client instance
http_client = HTTPClient()

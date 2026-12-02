"""Android App gateway for shared account-owned conversations.

This is deliberately separate from QQ/WeChat channel adapters and the worker
internal API. Web and App resolve the same platform account for assistant
memory and SQL conversation ownership.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import mimetypes
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import AsyncIterator, Literal, Optional
from urllib.parse import quote

import structlog
from aiohttp import WSMsgType
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity_matching import owner_matches, primary_owner_id
from app.conversations.dependencies import get_conversation_catalog
from app.conversations.schemas import ConversationSource
from app.db.database import get_db
from app.knowledge_base.models import UploadedFile
from app.agent.resources.resource_service import SessionResourceService
from app.utils.json_safety import dumps_safe
from app.utils.path_config import get_data_registry, resolve_agent_path
from app.social.app_identity import (
    AppIdentity,
    issue_access_token,
    issue_token_pair,
    require_app_identity,
    resolve_access_token,
    resolve_refresh_token,
)
from app.social.assistant_identity import assistant_account_context
from app.social.session_mapper import SessionMapper
from app.social.app_runs import get_app_run_store
from app.social.app_client_compat import is_legacy_app
from app.agent.user_questions import QuestionSet
from app.agent.resources.chart_placeholders import collect_placeholder_ids, redact_chart_paths
from app.social.inline_charts import attach_reply_resources, is_chart_attachment, reply_chart_ids
from config.settings import settings

router = APIRouter(prefix="/api/social/app", tags=["android-app"])
logger = structlog.get_logger()

# 模型照抄的工具产物图片链接：/api/image/{image_id}。该通道挂在公司网关
# 鉴权之后，App 凭证过不了校验（401 附件读取失败），统一改写到
# /api/social/app/sessions/{sid}/resources/{rid}/content（App 网关自行鉴权）。
_APP_IMAGE_URL_PATTERN = re.compile(r"/api/image/([A-Za-z0-9_\-]+)")


def _rewrite_app_image_urls(answer: str, descriptors: Optional[list]) -> str:
    """把回复里的 /api/image/{id} 改写为同名会话资源的 App 内容 URL。

    资源与 image_id 按文件名主干匹配（资源 label 多为 image_id + 扩展名）；
    匹配不到的资源保持原样（Web 端仍可直接访问）。
    """
    by_stem: dict[str, str] = {}
    for item in descriptors or []:
        filename = str(item.get("filename") or item.get("name") or "")
        url = str(item.get("url") or "")
        stem = filename.rsplit(".", 1)[0] if filename else ""
        if stem and url:
            by_stem.setdefault(stem, url)

    def _sub(match: re.Match) -> str:
        return by_stem.get(match.group(1), match.group(0))

    return _APP_IMAGE_URL_PATTERN.sub(_sub, answer)

_agent = None
_agent_lock = asyncio.Lock()
_memory_managers: dict[str, object] = {}


class AppLoginRequest(BaseModel):
    account_id: str = Field(..., min_length=1, max_length=128)
    account_secret: str = Field(..., min_length=1, max_length=512)


class AppLoginResponse(BaseModel):
    access_token: str
    refresh_token: str | None = None
    token_type: str = "bearer"
    expires_at: int
    refresh_expires_at: int | None = None
    account_id: str
    display_name: str
    social_user_id: str


class AppChatRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=20000)
    session_id: str | None = Field(default=None, max_length=128)
    attachments: list[dict] = Field(default_factory=list, max_length=8)
    mode: Literal["query", "knowledge", "expert", "assistant"] = "expert"
    request_id: str | None = Field(default=None, min_length=1, max_length=128)


class AppQuestionResolution(BaseModel):
    decision: Literal["answer", "reject"]
    answers: list[dict] | None = Field(default=None, max_length=4)


@router.get("/assistant/tasks")
async def list_assistant_tasks(
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    identity: AppIdentity = Depends(require_app_identity),
):
    from app.social.assistant_tasks import AssistantTaskService
    try:
        tasks = await AssistantTaskService().list(settings.project_id, primary_owner_id(identity.social_user_id), limit=limit, offset=offset)
        return {"tasks": tasks}
    except Exception as exc:
        logger.warning("app_assistant_tasks_unavailable", error=type(exc).__name__)
        raise HTTPException(status_code=503, detail="事项服务暂不可用") from exc


@router.get("/assistant/tasks/{task_id}")
async def get_assistant_task(task_id: str, identity: AppIdentity = Depends(require_app_identity)):
    from app.social.assistant_tasks import AssistantTaskService, TaskNotFound
    try:
        return {"task": await AssistantTaskService().get(settings.project_id, primary_owner_id(identity.social_user_id), task_id)}
    except TaskNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("app_assistant_task_unavailable", error=type(exc).__name__)
        raise HTTPException(status_code=503, detail="事项服务暂不可用") from exc


class AppSteerRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)


class AppRenameSessionRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=256)


class AppVoiceResponse(BaseModel):
    text: str
    language: str = "zh"


class AppOAuthExchangeRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=4096)
    code_verifier: str = Field(..., min_length=43, max_length=128)
    redirect_uri: str | None = Field(default=None, max_length=512)


class AppRefreshRequest(BaseModel):
    refresh_token: str = Field(..., min_length=1, max_length=8192)


# APP 端 SM2 密文：C1(64B) + C3(32B) + C2(与明文等长)，hex 且字节成对。
# 明文按 UTF-8 计最多 1024 字节：账号 ≤128 字符、密码 ≤256 字符的任意语言都留有余量。
_SM2_CIPHERTEXT_HEX_PATTERN = r"^(?:[0-9a-fA-F]{2}){97,1120}$"


class CompanyLoginRequest(BaseModel):
    """公司平台账号密码登录（协议同 web 前端）。账号与密码由 APP 端用平台 SM2 公钥加密后传入，后端只透传密文。"""

    secret_name: str = Field(
        ..., pattern=_SM2_CIPHERTEXT_HEX_PATTERN, description="账号的 SM2 密文 hex：C1(64B 无 04 前缀) + C3(32B) + C2"
    )
    secret_code: str = Field(..., pattern=_SM2_CIPHERTEXT_HEX_PATTERN, description="密码的 SM2 密文 hex，格式同 secret_name")
    verify_code: str = Field(..., min_length=1, max_length=16)
    captcha_key: str = Field(..., min_length=1, max_length=128)


@router.get("/auth/company/captcha")
async def company_captcha(previous_key: str = Query(default="", max_length=128)) -> dict:
    """代理平台图形验证码：返回 {captcha_key, image_base64, content_type}。"""
    if not settings.app_company_password_login_enabled:
        raise HTTPException(status_code=503, detail="company_password_login_disabled")
    import httpx

    from app.social.company_password_auth import fetch_company_captcha
    try:
        async with httpx.AsyncClient(timeout=settings.company_password_auth_timeout_seconds) as client:
            return await fetch_company_captcha(client, previous_key=previous_key.strip())
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("app_company_captcha_unavailable", error=type(exc).__name__)
        raise HTTPException(status_code=503, detail="company_captcha_unavailable") from exc


@router.post("/auth/company/login", response_model=AppLoginResponse)
async def company_login(payload: CompanyLoginRequest, request: Request) -> AppLoginResponse:
    """平台账号密码换取 APP token 对；身份经 PlatformAuthClient 解析（与 web 同链路）。"""
    if not settings.app_company_password_login_enabled:
        raise HTTPException(status_code=503, detail="company_password_login_disabled")
    import httpx

    from app.social.company_password_auth import app_identity_from_current_user, login_company_user
    try:
        async with httpx.AsyncClient(timeout=settings.company_password_auth_timeout_seconds) as client:
            platform_token = await login_company_user(
                client,
                secret_name=payload.secret_name,
                secret_code=payload.secret_code,
                verify_code=payload.verify_code,
                captcha_key=payload.captcha_key,
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("app_company_login_unavailable", error=type(exc).__name__)
        raise HTTPException(status_code=503, detail="company_login_unavailable") from exc
    auth_service = request.app.state.auth_service
    if auth_service is None:
        raise HTTPException(status_code=503, detail="company_auth_not_configured")
    user = await auth_service.authenticate(platform_token, settings.auth_sys_code)
    identity = AppIdentity(**app_identity_from_current_user(user))
    access_token, refresh_token, expires_at, refresh_expires_at = issue_token_pair(identity)
    return AppLoginResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=expires_at,
        refresh_expires_at=refresh_expires_at,
        account_id=identity.account_id,
        display_name=identity.display_name,
        social_user_id=identity.social_user_id,
    )


class AppPushDeviceRequest(BaseModel):
    provider: str = Field(default="getui", min_length=1, max_length=32)
    device_id: str = Field(..., min_length=8, max_length=256)
    platform: str = Field(default="android", min_length=1, max_length=32)
    app_id: str | None = Field(default=None, max_length=128)


def _broadcast_attachment_payload(item: object, *, message_id: str, index: int) -> dict | None:
    """Project internal broadcast attachment metadata to an App-safe shape."""
    if not isinstance(item, dict):
        return None
    name = str(item.get("filename") or item.get("name") or "附件").strip() or "附件"
    mime_type = str(item.get("mime_type") or item.get("mimeType") or "").strip()
    if not mime_type:
        mime_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    raw_url = str(item.get("url") or "").strip()
    payload = {
        "file_id": f"broadcast:{message_id}:{index}",
        "filename": name,
        "name": name,
        "type": "image" if mime_type.lower().startswith("image/") else "file",
        "mime_type": mime_type,
    }
    # Only forward URLs, never server filesystem paths; local files are served
    # through the owner-scoped broadcast attachment content endpoint.  The
    # unique filename tail keeps per-message URLs distinct down to their last
    # path segment: image loaders that key their disk cache on the final
    # segment would otherwise collapse every broadcast image into one newest
    # cache entry.
    if raw_url.startswith("/") or raw_url.startswith("https://") or raw_url.startswith("http://"):
        payload["url"] = raw_url
    elif str(item.get("path") or "").strip():
        base_url = f"/api/social/app/broadcasts/{message_id}/attachments/{index}"
        unique_name = f"{hashlib.sha256(message_id.encode()).hexdigest()[:16]}-{index}-{name}"
        payload["url"] = f"{base_url}/content/{quote(unique_name, safe='')}"
        payload["download_url"] = payload["url"]
        # Office 文件 App 端只能通过 PDF rendition 预览，与聊天附件的
        # office preview 管线保持一致。
        if Path(name).suffix.lower() in {
            ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx",
        }:
            payload["preview_url"] = f"{base_url}/preview/{quote(Path(unique_name).stem, safe='')}.pdf"
            payload["preview_mime_type"] = "application/pdf"
    return payload


def _broadcast_payload(item: dict) -> dict:
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    raw_attachments = data.get("attachments") if isinstance(data.get("attachments"), list) else []
    message_id = str(item.get("id") or "")
    attachments = []
    for index, raw in enumerate(raw_attachments):
        attachment = _broadcast_attachment_payload(raw, message_id=message_id, index=index)
        if attachment is not None:
            attachments.append(attachment)
    return {
        "message_id": str(item.get("id") or ""),
        "content": str(item.get("content") or ""),
        "timestamp": item.get("timestamp"),
        "read": bool(item.get("read") is True or data.get("read") is True),
        "attachments": attachments,
        "metadata": {
            key: value
            for key, value in data.items()
            if key not in {"attachments", "read", "read_at"}
        },
    }


@router.websocket("/voice/realtime")
async def realtime_voice(websocket: WebSocket) -> None:
    """Proxy PCM audio to Alibaba realtime ASR and relay partial/final text."""
    authorization = websocket.headers.get("authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator or not token.strip():
        await websocket.close(code=4401, reason="authentication_required")
        return
    try:
        resolve_access_token(token)
    except HTTPException:
        await websocket.close(code=4401, reason="invalid_token")
        return

    from aiohttp import ClientSession, ClientTimeout
    from app.services.voice_service import (
        VoiceConfigError,
        build_realtime_finish_task,
        build_realtime_run_task,
        realtime_asr_ws_url,
        realtime_result_text,
    )

    api_key = (settings.voice_realtime_api_key or "").strip()
    if not api_key:
        await websocket.accept()
        await websocket.send_json({"type": "error", "message": "未配置阿里云实时语音识别 API Key"})
        await websocket.close(code=1011)
        return

    await websocket.accept()
    task_id = str(uuid.uuid4())
    upstream = None
    relay_task = None
    try:
        timeout = ClientTimeout(total=None, connect=20, sock_read=None)
        async with ClientSession(timeout=timeout) as client:
            upstream = await client.ws_connect(
                realtime_asr_ws_url(),
                headers={"Authorization": f"Bearer {api_key}"},
                heartbeat=20,
            )
            await upstream.send_json(build_realtime_run_task(task_id))
            started = asyncio.Event()

            async def send_client(payload: dict) -> None:
                with contextlib.suppress(Exception):
                    await websocket.send_json(payload)

            async def relay_results() -> None:
                async for message in upstream:
                    if message.type == WSMsgType.TEXT:
                        try:
                            payload = json.loads(message.data)
                        except json.JSONDecodeError:
                            continue
                        event = payload.get("header", {}).get("event")
                        if event == "task-started":
                            started.set()
                            await send_client({"type": "ready"})
                        elif event == "task-failed":
                            started.set()
                            await send_client({
                                "type": "error",
                                "message": payload.get("header", {}).get("error_message", "阿里云语音识别失败"),
                            })
                        else:
                            result = realtime_result_text(payload)
                            if result:
                                text, final = result
                                await send_client({"type": "final" if final else "partial", "text": text})
                        if event == "task-finished":
                            await send_client({"type": "finished"})
                            break
                    elif message.type in {WSMsgType.ERROR, WSMsgType.CLOSED, WSMsgType.CLOSE}:
                        started.set()
                        break

            async def wait_started() -> None:
                try:
                    await asyncio.wait_for(started.wait(), timeout=20)
                except asyncio.TimeoutError as exc:
                    raise VoiceConfigError("阿里云实时语音识别启动超时") from exc

            relay_task = asyncio.create_task(relay_results())
            while True:
                incoming = await websocket.receive()
                if incoming.get("type") == "websocket.disconnect":
                    break
                if incoming.get("bytes") is not None:
                    await wait_started()
                    await upstream.send_bytes(incoming["bytes"])
                elif incoming.get("text"):
                    try:
                        command = json.loads(incoming["text"])
                    except json.JSONDecodeError:
                        command = {"type": incoming["text"]}
                    if command.get("type") in {"stop", "finish"}:
                        await wait_started()
                        await upstream.send_json(build_realtime_finish_task(task_id))
                        break
            if relay_task:
                await relay_task
    except WebSocketDisconnect:
        return
    except (ConnectionError, asyncio.CancelledError):
        raise
    except Exception as exc:
        logger.warning("social_app_realtime_voice_failed", error=str(exc))
        with contextlib.suppress(Exception):
            await websocket.send_json({"type": "error", "message": "实时语音识别服务暂不可用"})
    finally:
        if relay_task:
            relay_task.cancel()
        if upstream is not None:
            await upstream.close()


@router.post("/auth/login", response_model=AppLoginResponse)
async def login(request: AppLoginRequest) -> AppLoginResponse:
    try:
        token, identity = issue_access_token(request.account_id, request.account_secret)
    except HTTPException as exc:
        logger.warning(
            "app_login_failed",
            account_id=request.account_id,
            account_id_bytes=len(request.account_id.encode("utf-8")),
            secret_length=len(request.account_secret),
            status=exc.status_code,
            detail=exc.detail,
        )
        raise
    access_token, refresh_token, expires_at, refresh_expires_at = issue_token_pair(identity)
    return AppLoginResponse(
        access_token=access_token or token,
        refresh_token=refresh_token,
        expires_at=expires_at,
        refresh_expires_at=refresh_expires_at,
        account_id=identity.account_id,
        display_name=identity.display_name,
        social_user_id=identity.social_user_id,
    )


@router.get("/auth/oidc/config")
async def oidc_config() -> dict:
    from app.social.company_oauth import authorization_config

    return authorization_config()


@router.post("/auth/oidc/exchange", response_model=AppLoginResponse)
async def oidc_exchange(payload: AppOAuthExchangeRequest) -> AppLoginResponse:
    from app.social.company_oauth import exchange_code

    identity = await exchange_code(
        code=payload.code,
        code_verifier=payload.code_verifier,
        redirect_uri=payload.redirect_uri,
    )
    access_token, refresh_token, expires_at, refresh_expires_at = issue_token_pair(identity)
    return AppLoginResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=expires_at,
        refresh_expires_at=refresh_expires_at,
        account_id=identity.account_id,
        display_name=identity.display_name,
        social_user_id=identity.social_user_id,
    )


@router.post("/auth/refresh", response_model=AppLoginResponse)
async def refresh_token(payload: AppRefreshRequest) -> AppLoginResponse:
    identity = resolve_refresh_token(payload.refresh_token)
    access_token, refresh_token_value, expires_at, refresh_expires_at = issue_token_pair(identity)
    return AppLoginResponse(
        access_token=access_token,
        refresh_token=refresh_token_value,
        refresh_expires_at=refresh_expires_at,
        expires_at=expires_at,
        account_id=identity.account_id,
        display_name=identity.display_name,
        social_user_id=identity.social_user_id,
    )


@router.get("/me")
async def me(identity: AppIdentity = Depends(require_app_identity)) -> dict:
    return {
        "account_id": identity.account_id,
        "display_name": identity.display_name,
        "social_user_id": identity.social_user_id,
        "expires_at": identity.expires_at,
    }


@router.get("/push/status")
async def app_push_status(identity: AppIdentity = Depends(require_app_identity)) -> dict:
    """Return provider status without exposing provider credentials."""
    del identity
    from app.social.push_service import get_unified_push_service

    return get_unified_push_service().status()


@router.post("/push/devices")
async def register_app_push_device(
    payload: AppPushDeviceRequest,
    identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    """Bind the current App account to a provider-neutral device identifier."""
    provider = payload.provider.strip().lower()
    platform = payload.platform.strip().lower()
    if provider != "getui":
        raise HTTPException(status_code=400, detail="unsupported_push_provider")
    if platform != "android":
        raise HTTPException(status_code=400, detail="unsupported_app_platform")
    from app.social.push_service import PushDeviceStore, get_unified_push_service

    device = await PushDeviceStore().upsert(
        identity.social_user_id,
        provider=provider,
        device_id=payload.device_id.strip(),
        platform=platform,
        app_id=payload.app_id,
    )
    return {"registered": True, "device": device, "push": get_unified_push_service().status()}


@router.delete("/push/devices/{device_id}")
async def unregister_app_push_device(
    device_id: str,
    identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    from app.social.push_service import PushDeviceStore

    removed = await PushDeviceStore().remove(identity.social_user_id, device_id.strip(), provider="getui")
    return {"removed": removed}


@router.post("/voice/transcribe", response_model=AppVoiceResponse)
async def transcribe_voice(
    file: UploadFile = File(...),
    language: str = Form(default="zh"),
    identity: AppIdentity = Depends(require_app_identity),
) -> AppVoiceResponse:
    del identity  # Authentication is enforced by the dependency above.
    from app.services.voice_service import (
        VoiceConfigError,
        ensure_allowed_audio_upload,
        normalize_audio_for_mimo,
        transcribe_with_mimo,
    )

    audio_bytes = await file.read()
    try:
        ensure_allowed_audio_upload(
            filename=file.filename or "voice.m4a",
            content_type=file.content_type or "",
            size=len(audio_bytes),
        )
        normalized_bytes, normalized_mime = await normalize_audio_for_mimo(
            audio_bytes,
            filename=file.filename or "voice.m4a",
            content_type=file.content_type or "",
        )
        text = await transcribe_with_mimo(normalized_bytes, normalized_mime, language=language)
        return AppVoiceResponse(text=text, language=language)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except VoiceConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/upload")
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    session_id: str | None = Form(None),
    mode: Literal["assistant", "query", "expert", "knowledge"] | None = Form(None),
    db: AsyncSession = Depends(get_db),
    identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    """Upload an attachment through the same safe resource pipeline as Web."""
    from app.api.upload_routes import upload_chat_file
    if not session_id and is_legacy_app(request):
        mapper = await _loaded_session_mapper(request)
        session_id = await mapper.get_session(identity.social_user_id)
        row = await get_conversation_catalog().find(session_id) if session_id else None
        if row is None or row.source != ConversationSource.WEB or not owner_matches(row.owner_user_id, identity.social_user_id):
            session_id = (await create_app_session(request, identity, None))["session_id"]
    session_id = await _ensure_session(request, identity, session_id, mode)
    result = await upload_chat_file(
        file=file,
        session_id=session_id,
        mode=mode or "assistant",
        db=db,
        user=identity.as_current_user(),
        catalog=get_conversation_catalog(),
    )
    ref_id = (result.get("resource_ref") or {}).get("resource_id")
    if ref_id:
        content_url = f"/api/social/app/sessions/{session_id}/resources/{ref_id}/content"
        original_url = result.get("url")
        result.update(url=content_url, download_url=content_url)
        if result.get("preview_url") == original_url:
            result["preview_url"] = content_url
    return result


@router.delete("/upload/{file_id}")
async def app_delete_upload(
    file_id: str,
    db: AsyncSession = Depends(get_db),
    identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    """Remove an App-uploaded attachment through the same pipeline as Web."""
    from app.api.upload_routes import delete_uploaded_file

    return await delete_uploaded_file(
        file_id=file_id,
        db=db,
        user=identity.as_current_user(),
    )


@router.get("/broadcasts")
async def app_broadcasts(identity: AppIdentity = Depends(require_app_identity)) -> dict:
    """Return the authenticated App account's persistent broadcast inbox."""
    from app.social.broadcast_context import load_broadcast_messages

    messages = [
        _broadcast_payload(item)
        for item in await load_broadcast_messages(identity.social_user_id)
    ]
    return {
        "messages": messages,
        "unread_count": sum(1 for item in messages if not item["read"]),
    }


def _report_payload(row) -> dict:
    from app.social.report_service import report_payload

    payload = report_payload(row)
    attachments = []
    # Unique tail per report+attachment keeps App client caches (which key on
    # the final URL path segment) from collapsing every report preview into
    # one entry; the value itself is never used for resolution.
    identity = hashlib.sha256(str(row.report_id).encode("utf-8")).hexdigest()[:16]
    for index, item in enumerate(payload.get("attachments") or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("filename") or item.get("name") or "报告附件")
        mime = str(item.get("mime_type") or mimetypes.guess_type(name)[0] or "application/octet-stream")
        encoded = quote(row.report_id, safe="")
        base_url = f"/api/social/app/report-results/{encoded}/attachments/{index}"
        unique_name = f"{identity}-{index}-{name}"
        content_url = f"{base_url}/content/{quote(unique_name, safe='')}"
        preview_url = content_url
        if Path(name).suffix.lower() in {".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx"}:
            preview_url = f"{base_url}/preview/{quote(Path(unique_name).stem, safe='')}.pdf"
        attachment_payload = {"file_id": f"report-{row.report_id}-{index}", "filename": name, "name": name,
                              "type": "image" if mime.startswith("image/") else "document",
                              "file_type": "image" if mime.startswith("image/") else "document",
                              "mime_type": mime, "url": content_url, "preview_url": preview_url,
                              "download_url": f"{content_url}?disposition=attachment"}
        if preview_url != content_url:
            attachment_payload["preview_mime_type"] = "application/pdf"
        attachments.append(attachment_payload)
    payload["attachments"] = attachments
    return payload


@router.delete("/broadcasts/{message_id}")
async def app_delete_broadcast(
    message_id: str,
    identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    """Delete one broadcast from the authenticated App inbox."""
    from app.social.broadcast_context import delete_broadcast_message, load_broadcast_messages

    messages = await load_broadcast_messages(identity.social_user_id)
    if not any(str(item.get("id") or "") == message_id for item in messages):
        raise HTTPException(status_code=404, detail="broadcast_not_found")
    deleted = await delete_broadcast_message(identity.social_user_id, message_id)
    return {"message_id": message_id, "deleted": deleted}


@router.get("/broadcasts/{message_id}/attachments/{attachment_index}")
async def app_broadcast_attachment(
    message_id: str,
    attachment_index: int,
    disposition: Literal["inline", "attachment"] = "inline",
    identity: AppIdentity = Depends(require_app_identity),
) -> FileResponse:
    """Serve one persisted broadcast attachment without exposing its path."""
    from app.social.broadcast_context import load_broadcast_messages

    message = next(
        (
            item
            for item in await load_broadcast_messages(identity.social_user_id)
            if str(item.get("id") or "") == message_id
        ),
        None,
    )
    if message is None:
        raise HTTPException(status_code=404, detail="broadcast_not_found")
    data = message.get("data") if isinstance(message.get("data"), dict) else {}
    attachments = data.get("attachments") if isinstance(data.get("attachments"), list) else []
    if attachment_index < 0 or attachment_index >= len(attachments):
        raise HTTPException(status_code=404, detail="broadcast_attachment_not_found")
    attachment = attachments[attachment_index]
    if not isinstance(attachment, dict):
        raise HTTPException(status_code=404, detail="broadcast_attachment_not_found")
    raw_path = str(attachment.get("path") or "").strip()
    if not raw_path:
        raise HTTPException(status_code=404, detail="broadcast_attachment_unavailable")
    target = Path(raw_path).expanduser().resolve()
    registry_root = get_data_registry().expanduser().resolve()
    try:
        target.relative_to(registry_root)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="broadcast_attachment_forbidden") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="broadcast_attachment_missing")
    filename = str(attachment.get("filename") or attachment.get("name") or target.name)
    media_type = str(attachment.get("mime_type") or mimetypes.guess_type(filename)[0] or "application/octet-stream")
    return FileResponse(
        target,
        media_type=media_type,
        filename=filename,
        content_disposition_type=disposition,
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.get("/report-results")
async def app_report_results(
    limit: int = Query(default=30, ge=1, le=100), before: str | None = Query(default=None, max_length=512),
    report_type: str | None = Query(default=None, max_length=100), start_time: datetime | None = Query(default=None),
    end_time: datetime | None = Query(default=None), identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    from app.social.report_service import list_report_results
    rows = await list_report_results(identity.social_user_id, limit=limit, before=before, report_type=report_type, start_time=start_time, end_time=end_time)
    return {"reports": [_report_payload(row) for row in rows], "unread_count": sum(1 for row in rows if not row.read),
            "next_cursor": rows[-1].report_id if len(rows) == limit else None, "has_more": len(rows) == limit}


@router.post("/report-results/{report_id}/read")
async def app_mark_report_read(report_id: str, identity: AppIdentity = Depends(require_app_identity)) -> dict:
    from app.social.report_service import mark_report_read
    changed = await mark_report_read(identity.social_user_id, report_id)
    if not changed:
        raise HTTPException(status_code=404, detail="report_not_found")
    return {"report_id": report_id, "read": True}


@router.post("/report-results/read-all")
async def app_mark_all_reports_read(identity: AppIdentity = Depends(require_app_identity)) -> dict:
    from app.social.report_service import mark_report_read
    return {"read_all": True, "changed": await mark_report_read(identity.social_user_id)}


@router.delete("/report-results/{report_id}")
async def app_delete_report(report_id: str, identity: AppIdentity = Depends(require_app_identity)) -> dict:
    from app.social.report_service import delete_report
    deleted = await delete_report(identity.social_user_id, report_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="report_not_found")
    return {"report_id": report_id, "deleted": True}


async def _serve_report_attachment(
    report_id: str,
    attachment_index: int,
    identity: AppIdentity,
    *,
    disposition: Literal["inline", "attachment"] = "inline",
) -> FileResponse:
    """Stream one persisted report attachment to its owner.

    Persisted report attachments are immutable (each execution writes its own
    report directory), so responses are marked privately cacheable.
    """
    from app.social.report_service import get_report

    row = await get_report(identity.social_user_id, report_id)
    if row is None:
        raise HTTPException(status_code=404, detail="report_not_found")
    attachments = row.attachments or []
    if attachment_index < 0 or attachment_index >= len(attachments) or not isinstance(attachments[attachment_index], dict):
        raise HTTPException(status_code=404, detail="report_attachment_not_found")
    attachment = attachments[attachment_index]
    target = resolve_agent_path(str(attachment.get("path") or "").strip())
    try:
        target.relative_to(get_data_registry().expanduser().resolve())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="report_attachment_forbidden") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="report_attachment_missing")
    filename = str(attachment.get("filename") or attachment.get("name") or target.name)
    media_type = str(attachment.get("mime_type") or mimetypes.guess_type(filename)[0] or "application/octet-stream")
    return FileResponse(
        target,
        media_type=media_type,
        filename=filename,
        content_disposition_type=disposition,
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.get("/report-results/{report_id}/attachments/{attachment_index}")
async def app_report_attachment(
    report_id: str,
    attachment_index: int,
    disposition: Literal["inline", "attachment"] = "inline",
    identity: AppIdentity = Depends(require_app_identity),
) -> FileResponse:
    return await _serve_report_attachment(
        report_id, attachment_index, identity, disposition=disposition
    )


# The {filename} tail keeps attachment URLs unique per report for clients
# whose caches key on the final path segment; its value is not used for
# resolution (report_id + index identify the stored copy). Mirrors the
# broadcast attachment routes.
@router.get("/report-results/{report_id}/attachments/{attachment_index}/content/{filename}")
async def app_report_attachment_content(
    report_id: str,
    attachment_index: int,
    filename: str,
    disposition: Literal["inline", "attachment"] = "inline",
    identity: AppIdentity = Depends(require_app_identity),
) -> FileResponse:
    return await _serve_report_attachment(
        report_id, attachment_index, identity, disposition=disposition
    )


async def _serve_report_attachment_preview(
    report_id: str,
    attachment_index: int,
    identity: AppIdentity,
) -> FileResponse:
    """Serve a cached PDF preview for an Office report attachment."""
    import asyncio

    from app.api.upload_routes import _office_pdf_preview
    from app.social.report_service import get_report

    row = await get_report(identity.social_user_id, report_id)
    if row is None:
        raise HTTPException(status_code=404, detail="report_not_found")
    attachments = row.attachments or []
    if attachment_index < 0 or attachment_index >= len(attachments) or not isinstance(attachments[attachment_index], dict):
        raise HTTPException(status_code=404, detail="report_attachment_not_found")
    attachment = attachments[attachment_index]
    target = resolve_agent_path(str(attachment.get("path") or "").strip())
    try:
        target.relative_to(get_data_registry().expanduser().resolve())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="report_attachment_forbidden") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="report_attachment_missing")
    if target.suffix.lower() not in {".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx"}:
        raise HTTPException(status_code=404, detail="report_preview_not_supported")
    cached = await asyncio.to_thread(_office_pdf_preview, str(target))
    if cached is None:
        raise HTTPException(status_code=503, detail="report_preview_generation_failed")
    filename = str(attachment.get("filename") or attachment.get("name") or target.name)
    return FileResponse(
        cached,
        media_type="application/pdf",
        filename=f"{Path(filename).stem}.pdf",
        headers={"Cache-Control": "private, max-age=86400"},
    )


@router.get("/report-results/{report_id}/attachments/{attachment_index}/preview")
async def app_report_attachment_preview(
    report_id: str,
    attachment_index: int,
    identity: AppIdentity = Depends(require_app_identity),
) -> FileResponse:
    return await _serve_report_attachment_preview(report_id, attachment_index, identity)


@router.get("/report-results/{report_id}/attachments/{attachment_index}/preview/{filename}")
async def app_report_attachment_preview_tailed(
    report_id: str,
    attachment_index: int,
    filename: str,
    identity: AppIdentity = Depends(require_app_identity),
) -> FileResponse:
    return await _serve_report_attachment_preview(report_id, attachment_index, identity)


@router.post("/broadcasts/{message_id}/read")
async def app_mark_broadcast_read(
    message_id: str,
    identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    """Mark one broadcast as read; repeated calls are idempotent."""
    from app.social.broadcast_context import mark_broadcast_read
    from app.social.broadcast_context import load_broadcast_messages

    messages = await load_broadcast_messages(identity.social_user_id)
    if not any(str(item.get("id")) == message_id for item in messages):
        raise HTTPException(status_code=404, detail="broadcast_not_found")
    changed = await mark_broadcast_read(identity.social_user_id, message_id)
    return {"message_id": message_id, "read": True, "changed": changed}


@router.post("/broadcasts/read-all")
async def app_mark_all_broadcasts_read(
    identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    """Mark all broadcasts in the inbox as read."""
    from app.social.broadcast_context import mark_broadcast_read

    changed = await mark_broadcast_read(identity.social_user_id)
    return {"read_all": True, "changed": changed}


async def _resolve_broadcast_attachment(
    message_id: str,
    index: int,
    identity: AppIdentity,
) -> Path:
    """Resolve one broadcast attachment of the caller's inbox to a local file."""
    from app.social.broadcast_context import load_broadcast_messages

    messages = await load_broadcast_messages(identity.social_user_id)
    message = next(
        (item for item in messages if isinstance(item, dict) and str(item.get("id")) == message_id),
        None,
    )
    if message is None:
        raise HTTPException(status_code=404, detail="broadcast_not_found")
    data = message.get("data") if isinstance(message.get("data"), dict) else {}
    attachments = data.get("attachments") if isinstance(data.get("attachments"), list) else []
    if index < 0 or index >= len(attachments) or not isinstance(attachments[index], dict):
        raise HTTPException(status_code=404, detail="broadcast_attachment_not_found")
    raw_path = str(attachments[index].get("path") or "").strip()
    if not raw_path:
        raise HTTPException(status_code=404, detail="broadcast_attachment_content_unavailable")
    registry_root = get_data_registry().expanduser().resolve()
    target = Path(raw_path).expanduser().resolve()
    try:
        target.relative_to(registry_root)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="broadcast_attachment_path_forbidden") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="broadcast_attachment_content_missing")
    return target


async def _broadcast_attachment_name(
    message_id: str,
    index: int,
    identity: AppIdentity,
) -> str:
    """Return the stored display name of one broadcast attachment."""
    from app.social.broadcast_context import load_broadcast_messages

    messages = await load_broadcast_messages(identity.social_user_id)
    message = next(
        (item for item in messages if isinstance(item, dict) and str(item.get("id")) == message_id),
        None,
    )
    if message is None:
        raise HTTPException(status_code=404, detail="broadcast_not_found")
    data = message.get("data") if isinstance(message.get("data"), dict) else {}
    attachments = data.get("attachments") if isinstance(data.get("attachments"), list) else []
    if index < 0 or index >= len(attachments) or not isinstance(attachments[index], dict):
        raise HTTPException(status_code=404, detail="broadcast_attachment_not_found")
    attachment = attachments[index]
    target_name = Path(str(attachment.get("path") or "attachment")).name
    return str(attachment.get("name") or attachment.get("filename") or target_name)


# The {filename} tail keeps attachment URLs unique per message for clients
# whose image cache keys on the final path segment; its value is not used for
# resolution (message_id + index identify the stored copy).
@router.get("/broadcasts/{message_id}/attachments/{index}/content/{filename}")
async def app_broadcast_attachment_content(
    message_id: str,
    index: int,
    identity: AppIdentity = Depends(require_app_identity),
) -> FileResponse:
    """Stream one broadcast attachment to its owner.

    The persisted attachment keeps the server filesystem path; this endpoint
    resolves it server-side so the path never reaches the client.
    Persisted copies are immutable per message, so the response is marked
    privately cacheable without revalidation.
    """
    target = await _resolve_broadcast_attachment(message_id, index, identity)
    filename = await _broadcast_attachment_name(message_id, index, identity)
    media_type = str(mimetypes.guess_type(filename)[0] or "application/octet-stream")
    return FileResponse(
        target,
        media_type=media_type,
        filename=filename,
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.get("/broadcasts/{message_id}/attachments/{index}/preview/{filename}")
async def app_broadcast_attachment_preview(
    message_id: str,
    index: int,
    identity: AppIdentity = Depends(require_app_identity),
) -> FileResponse:
    """Serve a cached PDF rendition of one broadcast Office attachment.

    Mirrors the chat-upload preview pipeline (LibreOffice -> <file>.preview.pdf)
    because the Android App renders Office documents via PDF previews only.
    """
    import asyncio

    from app.api.upload_routes import _office_pdf_preview

    target = await _resolve_broadcast_attachment(message_id, index, identity)
    if target.suffix.lower() not in {".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx"}:
        raise HTTPException(status_code=404, detail="broadcast_preview_not_supported")
    cached = await asyncio.to_thread(_office_pdf_preview, str(target))
    if cached is None:
        raise HTTPException(status_code=503, detail="broadcast_preview_generation_failed")
    filename = await _broadcast_attachment_name(message_id, index, identity)
    return FileResponse(
        cached,
        media_type="application/pdf",
        filename=f"{Path(filename).stem}.pdf",
        headers={"Cache-Control": "private, max-age=86400"},
    )


def _session_mapper(request: Request) -> SessionMapper:
    mapper = getattr(request.app.state, "session_mapper", None)
    if mapper is None:
        mapper = SessionMapper()
        request.app.state.session_mapper = mapper
    return mapper


async def _loaded_session_mapper(request: Request) -> SessionMapper:
    mapper = _session_mapper(request)
    if not getattr(request.app.state, "social_app_session_mapper_loaded", False):
        await mapper.load()
        request.app.state.social_app_session_mapper_loaded = True
    return mapper


async def _get_agent():
    from app.agent.react_agent import create_react_agent

    global _agent
    if _agent is None:
        async with _agent_lock:
            if _agent is None:
                _agent = create_react_agent()
    return _agent


async def _get_memory_store(identity: AppIdentity):
    from app.agent.memory.memory_store import ImprovedMemoryStore

    store = _memory_managers.get(identity.social_user_id)
    if store is None:
        store = ImprovedMemoryStore(user_id=identity.social_user_id, mode="assistant")
        _memory_managers[identity.social_user_id] = store
    return store


def _social_preferences(identity: AppIdentity) -> dict:
    from app.social.user_preferences import UserPreferences

    manager = UserPreferences(identity.social_user_id)
    preferences = manager.get_preferences() or {}
    return {
        "assistant_user_preferences": preferences,
        "assistant_soul_file_path": str(manager.soul_file.resolve()) if manager.soul_file else None,
        "assistant_user_file_path": str(manager.user_file.resolve()) if manager.user_file else None,
        "assistant_heartbeat_file_path": str(manager.heartbeat_file.resolve()) if manager.heartbeat_file else None,
        "assistant_soul_context": manager.load_soul_md(),
        "assistant_user_context": manager.load_user_md(),
    }


async def _ensure_session(
    request: Request,
    identity: AppIdentity,
    requested_session_id: str | None,
    mode: str | None = None,
) -> str:
    legacy = is_legacy_app(request)
    if not requested_session_id and legacy:
        mapper = await _loaded_session_mapper(request)
        mapped = await mapper.get_session(identity.social_user_id)
        row = await get_conversation_catalog().find(mapped) if mapped else None
        if row and row.source == ConversationSource.WEB and owner_matches(row.owner_user_id, identity.social_user_id):
            requested_session_id = mapped
    if requested_session_id:
        # The mapper intentionally stores only the user's current session.
        # Historical App sessions are authorized by the catalog instead.
        row = await get_conversation_catalog().find(requested_session_id)
        if row is None:
            raise HTTPException(status_code=404, detail="session_not_found")
        if (
            not owner_matches(row.owner_user_id, identity.social_user_id)
            or row.source != ConversationSource.WEB
            or row.read_only_on_web
        ):
            raise HTTPException(status_code=404, detail="session_not_found")
        if mode and row.mode and row.mode != mode:
            raise HTTPException(status_code=409, detail="session_mode_conflict")
        if mode and row.mode is None:
            from app.social.app_client_compat import bind_draft_mode
            await bind_draft_mode(identity, requested_session_id, mode)
        if legacy:
            mapper = await _loaded_session_mapper(request)
            await mapper.save_mapping(identity.social_user_id, requested_session_id)
        # Keep the original catalog identity when continuing through a bound
        # account; re-registering it would attempt to transfer ownership.
        return requested_session_id
    mode = mode or "assistant"
    session_id = SessionMapper.new_session_id(mode=mode)
    await _register_app_session(
        identity=identity,
        session_id=session_id,
        mode=mode,
    )
    if legacy:
        mapper = await _loaded_session_mapper(request)
        await mapper.save_mapping(identity.social_user_id, session_id)
    return session_id


async def _register_app_session(
    *,
    identity: AppIdentity,
    session_id: str,
    mode: str | None = "assistant",
) -> None:
    from app.agent.session import get_session_manager
    from app.agent.session.models import Session

    # App and Web share the DB manager; never create a channel transcript here.
    manager = get_session_manager()
    existing = await manager.load_session(session_id, include_messages=False)
    if existing is None:
        session = Session(session_id=session_id, query="", metadata={"mode": mode,
            **({"app_legacy_mode_pending": True} if mode is None else {})})
        if not await manager.save_session_metadata(session):
            raise HTTPException(503, "session_create_failed")
    await get_conversation_catalog().register_identity(
        session_id=session_id,
        owner_user_id=primary_owner_id(identity.social_user_id),
        owner_username=identity.account_id,
        owner_display_name=identity.display_name,
        source=ConversationSource.WEB,
        mode=mode,
        title=None,
        read_only_on_web=False,
    )


_APP_PLACEHOLDER_TITLES = {"新对话", "新会话"}


def _is_placeholder_session_title(title: str | None, session_id: str) -> bool:
    clean = (title or "").strip()
    return (
        not clean
        or clean in _APP_PLACEHOLDER_TITLES
        or clean == session_id
        or clean.startswith("session_")
    )


async def _autotitle_session_from_query(session_id: str, query: str) -> None:
    """Derive the session-list title from the first user message.

    Web conversations are catalogued with their first query (agent.py), so the
    history list is browsable. App sessions used to keep the “新对话” placeholder
    until manually renamed; mirror the Web behavior here.
    """
    clean_query = " ".join((query or "").split())
    if not clean_query or session_id.startswith("broadcast_session_"):
        return
    try:
        catalog = get_conversation_catalog()
        row = await catalog.find(session_id)
        if row is None or not _is_placeholder_session_title(row.title, session_id):
            return
        await catalog.rename(session_id, clean_query[:256])
    except Exception as exc:
        logger.warning(
            "app_session_autotitle_failed", session_id=session_id, error=str(exc)
        )


async def _persist_app_turn(
    session_id: str,
    query: str,
    display_history: list[dict],
) -> None:
    """Persist the App-visible transcript for a completed streaming turn."""
    from app.agent.session.models import Session
    from app.agent.session.session_resolver import (
        append_session_transcript_for_mode,
        load_session_for_mode,
    )
    from app.agent.session.conversation_persistence import ConversationPersistenceService
    from app.conversations.resource_urls import conversation_resource_urls

    session = await load_session_for_mode(session_id, mode="assistant")
    if session is None:
        session = Session(session_id=session_id, query=query)
    elif not session.query:
        session.query = query

    ConversationPersistenceService().append_complete(
        session,
        display_history=conversation_resource_urls(display_history, session_id),
    )
    saved = await append_session_transcript_for_mode(session, mode="assistant")
    if not saved:
        raise RuntimeError("app_transcript_save_failed")


async def _sanitize_attachments(
    db: AsyncSession,
    session_id: str,
    attachments: list[dict],
    *, legacy_identity: AppIdentity | None = None,
) -> list[dict]:
    if not attachments:
        return []
    file_ids = {
        str(item.get("file_id") or "").strip()
        for item in attachments
        if isinstance(item, dict)
    }
    file_ids.discard("")
    if len(file_ids) != len(attachments):
        raise HTTPException(status_code=400, detail="invalid_attachment")
    statement = select(UploadedFile).where(UploadedFile.id.in_(file_ids))
    if legacy_identity is None:
        statement = statement.where(UploadedFile.session_id == session_id)
    result = await db.execute(statement)
    rows = {row.id: row for row in result.scalars().all()}
    if set(rows) != file_ids:
        raise HTTPException(status_code=404, detail="attachment_not_found")
    if legacy_identity is not None and any(row.session_id != session_id for row in rows.values()):
        from app.social.app_client_compat import copy_upload_resources
        await copy_upload_resources(legacy_identity, session_id, list(rows.values()),
                                    get_conversation_catalog(), SessionResourceService.database())
    return [
        {
            "file_id": row.id,
            "name": row.filename,
            "filename": row.filename,
            "type": row.file_type,
            "mime_type": row.mime_type,
            "url": f"/api/upload/{row.id}",
            # 服务端本地路径仅供运行时兜底（原生图片块），持久化与回传 App
            # 前由 _display_attachments 剥离，不把文件系统布局泄漏到消息里。
            **({"local_path": row.file_path} if row.file_path and Path(row.file_path).exists() else {}),
        }
        for row in (rows[str(item["file_id"]).strip()] for item in attachments)
    ]


def _display_attachments(attachments: list[dict]) -> list[dict]:
    """Strip server-only fields from attachment metadata before persisting."""
    return [
        {key: value for key, value in attachment.items() if key not in {"local_path", "path"}}
        for attachment in attachments
        if isinstance(attachment, dict)
    ]


async def _resolve_attachment_resource_refs(session_id: str, file_ids: list[str]) -> list:
    """Resolve uploaded file_ids to the session resources registered at upload
    time, so App runs consume attachments through the same selected-resource
    pipeline as Web: native image blocks for images, server-readable paths in
    the current-turn context for documents."""
    if not file_ids:
        return []
    from app.agent.resources.contracts import ResourceStatus
    from app.agent.selection_context import select_conversation_resources

    page = await SessionResourceService.database().list_resources(session_id, limit=1000)
    by_file_id: dict[str, object] = {}
    for item in page.resources:
        if item.relation != "primary" or item.status != ResourceStatus.ACTIVE.value:
            continue
        owner_file_id = str((item.metadata or {}).get("file_id") or "")
        if owner_file_id in file_ids:
            by_file_id.setdefault(owner_file_id, item)
    requested_ids = [
        by_file_id[file_id].resource_id
        for file_id in file_ids
        if file_id in by_file_id
    ]
    if not requested_ids:
        return []
    return select_conversation_resources(page.resources, requested_ids)


def _app_resource_descriptor(session_id: str, resource, *, preview_resource=None, variants=None) -> dict:
    """Expose only safe, App-readable metadata for an output resource."""
    media_type = str(resource.media_type or "application/octet-stream")
    label = str(resource.label or resource.metadata.get("filename") or "附件")
    file_type = "image" if media_type.lower().startswith("image/") else "document"
    descriptor = {
        "file_id": resource.resource_id,
        "uploaded_file_id": str(resource.metadata.get("file_id") or ""),
        "resource_id": resource.resource_id,
        "ref_id": resource.resource_id,
        "filename": label,
        "name": label,
        "file_type": file_type,
        "type": file_type,
        "mime_type": media_type,
        "url": f"/api/social/app/sessions/{session_id}/resources/{resource.resource_id}/content",
        "download_url": f"/api/social/app/sessions/{session_id}/resources/{resource.resource_id}/content",
        "format": resource.format,
        "renderer": resource.renderer,
        "resource_key": resource.resource_key,
        "interactive": (
            resource.resource_key == "chart-spec" and resource.renderer == "chart"
            and resource.metadata.get("interactive") is not False
        ),
        "group_id": str(getattr(resource, "group_id", "") or ""),
        "run_id": str(getattr(resource, "run_id", "") or ""),
        "relation": str(getattr(resource, "relation", "") or ""),
        "role": str(getattr(resource, "role", "") or ""),
        "kind": str(getattr(resource, "kind", "") or ""),
    }
    if preview_resource is not None:
        descriptor["preview_url"] = f"/api/social/app/sessions/{session_id}/resources/{preview_resource.resource_id}/content"
        descriptor["preview_mime_type"] = str(preview_resource.media_type or "application/pdf")
    if variants:
        descriptor["variants"] = variants
    return descriptor


def _app_resource_variant(session_id: str, resource) -> dict:
    label = str(resource.label or resource.metadata.get("filename") or "附件")
    return {
        "format": str(resource.format or "file").lower(),
        "filename": label,
        "name": label,
        "mime_type": str(resource.media_type or "application/octet-stream"),
        "url": f"/api/social/app/sessions/{session_id}/resources/{resource.resource_id}/content",
    }


def _app_visible_resource(item) -> bool:
    return (
        item.role in {"output", "report", "attachment"}
        and item.kind in {"data", "file", "artifact", "visual"}
    )


async def _app_resource_descriptors(session_id: str, resource_ids: list[str]) -> list[dict]:
    service = SessionResourceService.database()
    requested = {item for item in resource_ids if item}
    if requested:
        selected = await service.get_resources_by_ids(session_id, sorted(requested), status="active")
        selected = [item for item in selected if _app_visible_resource(item)]
        parent_ids = {item.parent_resource_id for item in selected if item.parent_resource_id}
        related_ids = requested | parent_ids
        # Resolve derivatives (report variants and optional chart previews) only
        # within selected groups. The session's recent resource page is irrelevant.
        by_id = {item.resource_id: item for item in selected}
        for group_id in sorted({item.group_id for item in selected if item.group_id}):
            cursor = None
            while True:
                page = await service.list_resources(session_id, group_id=group_id, status="active", limit=200, cursor=cursor)
                for item in page.resources:
                    if item.resource_id in related_ids or item.parent_resource_id in related_ids:
                        by_id.setdefault(item.resource_id, item)
                cursor = page.next_cursor
                if cursor is None:
                    break
        resources = [item for item in by_id.values() if _app_visible_resource(item)]
    else:
        page = await service.list_resources(session_id, status="active", limit=200)
        resources = [item for item in page.resources if _app_visible_resource(item)]
    by_parent = {item.parent_resource_id: item for item in resources if item.relation == "preview" and item.parent_resource_id}
    children_by_parent: dict[str, list] = {}
    for item in resources:
        if item.parent_resource_id and item.relation in {"preview", "rendition"}:
            children_by_parent.setdefault(item.parent_resource_id, []).append(item)

    descriptors = []
    for item in resources:
        if item.relation == "preview":
            continue
        # QMD remains an internal report source. In social mode expose the
        # rendered HTML as the primary card and keep other deliverables as
        # download variants, without returning the .qmd source itself.
        if str(item.format or "").lower() == "qmd":
            children = children_by_parent.get(item.resource_id, [])
            html_preview = next(
                (
                    child
                    for child in children
                    if child.relation == "preview"
                    and (
                        str(child.format or "").lower() in {"html", "htm"}
                        or str(child.media_type or "").lower() == "text/html"
                    )
                ),
                None,
            )
            if html_preview is None:
                continue
            variants = [
                _app_resource_variant(session_id, child)
                for child in children
                if child is not html_preview
                and str(child.format or "").lower() not in {"qmd", "md", "markdown"}
            ]
            descriptor = _app_resource_descriptor(session_id, html_preview, variants=variants)
            descriptor["report_id"] = str(item.metadata.get("report_id") or item.label or item.resource_id)
            descriptors.append(descriptor)
            continue
        descriptors.append(_app_resource_descriptor(session_id, item, preview_resource=by_parent.get(item.resource_id)))

    # A single Agent run can publish the same named deliverable more than once
    # while retrying generation.  The mobile transcript should expose one card
    # per deliverable; prefer the copy that has a usable preview over an older
    # copy without a derivative preview.
    deduplicated: dict[tuple[str, str], dict] = {}
    for descriptor in descriptors:
        key = (
            str(descriptor.get("group_id") or descriptor.get("run_id") or "") + ":" + str(descriptor.get("filename") or descriptor.get("name") or "").strip().lower(),
            str(descriptor.get("mime_type") or descriptor.get("format") or "").strip().lower(),
        )
        if is_chart_attachment(descriptor):
            key = (descriptor["resource_id"], descriptor["resource_key"])
        if not key[0]:
            continue
        current = deduplicated.get(key)
        if current is None or (descriptor.get("preview_url") and not current.get("preview_url")):
            deduplicated[key] = descriptor
    return list(deduplicated.values())


def _fallback_runtime_attachments(attachments: list[dict] | None, resource_refs: list | None) -> list[dict]:
    """Attachments not covered by resolved resource refs fall back to the
    legacy attachments parameter; refs-covered files must not ride both
    channels or images would be inlined twice as native blocks."""
    covered_file_ids = {
        str((getattr(ref, "metadata", None) or {}).get("file_id") or "")
        for ref in (resource_refs or [])
    }
    if not resource_refs:
        return list(attachments or [])
    return [
        item for item in (attachments or [])
        if str(item.get("file_id") or "") not in covered_file_ids
    ]


async def _stream_events(
    identity: AppIdentity,
    session_id: str,
    query: str,
    attachments: list[dict] | None = None,
    mode: str = "expert",
    request_id: str | None = None,
    resource_refs: list | None = None,
) -> AsyncIterator[str]:
    from app.agent.runtime.session_advisory_lock import SessionRunConflict, session_advisory_lock

    try:
        async with session_advisory_lock(session_id):
            gen = _stream_events_unlocked(identity, session_id, query, attachments, mode, request_id, resource_refs)
            try:
                async for chunk in gen:
                    yield chunk
            finally:
                await gen.aclose()
    except SessionRunConflict:
        error_event = {
            "type": "fatal_error",
            "data": {"code": "session_run_in_progress", "error": "当前会话正在执行，请等待完成或暂停后重试"},
        }
        yield f"data: {dumps_safe(error_event)}\n\n"


def _app_public_event_value(value):
    if isinstance(value, str):
        return redact_chart_paths(value)
    if isinstance(value, (list, tuple)):
        return [_app_public_event_value(item) for item in value]
    if isinstance(value, dict):
        hidden_keys = {"chart_references", "published_charts"}
        metadata = value.get("metadata")
        if isinstance(metadata, dict) and metadata.get("inline_chart") is True:
            hidden_keys.update({"locator", "file_path"})
        return {
            key: _app_public_event_value(item)
            for key, item in value.items()
            if key not in hidden_keys
        }
    return value


async def _stream_events_unlocked(
    identity: AppIdentity,
    session_id: str,
    query: str,
    attachments: list[dict] | None = None,
    mode: str = "expert",
    request_id: str | None = None,
    resource_refs: list | None = None,
) -> AsyncIterator[str]:
    from app.agent.runtime.cancellation import cancellation_registry

    agent = await _get_agent()
    from app.social.web_assistant import web_assistant_context, web_assistant_recipient
    user = identity.as_current_user()
    personal_context = web_assistant_context(user) if mode == "assistant" else {
        "user_identifier": identity.social_user_id,
        "assistant_memory_store": await _get_memory_store(identity),
        **_social_preferences(identity),
    }
    cancel_event = await cancellation_registry.register(session_id)
    fallback_attachments = _fallback_runtime_attachments(attachments, resource_refs)
    display_history: list[dict] = [{
        "type": "user",
        "role": "user",
        "content": query,
        "attachments": _display_attachments(attachments or []),
        "timestamp": datetime.now().isoformat(),
    }]
    for attachment in display_history[0]["attachments"]:
        ref = next((ref for ref in (resource_refs or [])
                    if str((getattr(ref, "metadata", None) or {}).get("file_id") or "")
                    == str(attachment.get("file_id") or "")), None)
        if ref is not None:
            attachment["url"] = f"/api/sessions/{session_id}/resources/{ref.resource_id}/content"
    if request_id:
        display_history[0]['id'] = f"app-user:{request_id}"
    streamed_answer = ""
    streamed_resources: list[dict] = []
    persisted = False
    # 与 agent_bridge 处理微信/QQ 入站消息保持一致：为本次 agent 运行设置
    # social 上下文，使 send_notification 等工具能解析当前发送通道。
    from app.social.message_bus_singleton import reset_current_context, set_current_context

    social_user_parts = identity.social_user_id.rsplit(":", 2)
    if len(social_user_parts) == 3:
        context_channel, context_bot_account, context_chat_id = social_user_parts
    else:
        context_channel, context_bot_account, context_chat_id = "app", "android", identity.account_id
    context_tokens = set_current_context(
        channel=context_channel,
        chat_id=context_chat_id,
        bot_account=context_bot_account,
    )
    from app.social.assistant_request import begin_assistant_request, end_assistant_request
    assistant_request_token = begin_assistant_request(
        session_id, query, request_id,
        delivery_user_id=web_assistant_recipient(primary_owner_id(user.id)),
    )
    try:
        await cancellation_registry.arm_run_task(session_id, cancel_event)
        async for event in agent.analyze(
            user_query=query,
            session_id=session_id,
            manual_mode=mode,
            session_storage_mode="assistant",
            **personal_context,
            attachments=fallback_attachments or None,
            selected_resource_refs=resource_refs or None,
            cancel_event=cancel_event,
            # App 网关入口固定标记客户端来源，随 runtime_metadata 透传到子Agent。
            runtime_metadata={
                "client_channel": "app",
                "authenticated_account": assistant_account_context(identity.as_current_user()),
            },
        ):
            event_type = event.get("type")
            # The runtime buffers streamed markers across chunks. App-specific
            # process fields may still carry model-facing tool results.
            event = _app_public_event_value(event)
            event_data = event.get("data") if isinstance(event.get("data"), dict) else {}
            if event_data.get("run_id"):
                registered = await cancellation_registry.attach_run_id(session_id, cancel_event, str(event_data["run_id"]))
                if not registered:
                    raise RuntimeError("session_run_registration_rejected")
            if event_type == "interaction_required":
                if event_data.get('kind') != 'structured_question':
                    # Unsupported approval actions must remain explicit; never
                    # silently approve operations on behalf of a mobile user.
                    raise RuntimeError('App 暂不支持此确认类型，请在回复中说明需要用户确认的事项')
                validated = QuestionSet.model_validate({'questions': event_data.get('questions')})
                event['data'] = {
                    **event_data, **validated.model_dump(),
                    'interaction_id': f'interaction_{uuid.uuid4().hex}',
                    'title': event_data.get('title') or '需要你的选择',
                    'mode': mode, 'session_id': session_id,
                }
                from app.agent.session import get_session_manager
                manager = get_session_manager()
                session = await manager.load_session(session_id, include_messages=False)
                if session is None:
                    raise RuntimeError("session_not_found")
                session.metadata["pending_interaction"] = event['data']
                if not await manager.save_session_metadata(session):
                    raise RuntimeError("interaction_save_failed")
            elif event_type == "streaming_text":
                streamed_answer += str(event_data.get("chunk") or "")
            elif event_type == "resources_changed":
                changed_ids = [str(item) for item in event_data.get("changed_resource_ids") or [] if item]
                if changed_ids:
                    descriptors = await _app_resource_descriptors(session_id, changed_ids)
                    if descriptors:
                        streamed_resources.extend(descriptors)
                        event_data["attachments"] = descriptors
            elif event_type == "complete":
                answer = redact_chart_paths(str(event_data.get("answer") or streamed_answer)).strip()
                if answer:
                    final_attachments = list(streamed_resources)
                    session_descriptors: Optional[list] = None
                    # Cross-turn charts may be arbitrarily old. Use only the
                    # exact IDs in the final answer and only this session.
                    referenced_ids = collect_placeholder_ids(answer) - {
                        item.get("resource_id") for item in final_attachments if is_chart_attachment(item)
                    }
                    if referenced_ids:
                        try:
                            final_attachments.extend(
                                item for item in await _app_resource_descriptors(session_id, sorted(referenced_ids))
                                if item["resource_id"] in referenced_ids and is_chart_attachment(item)
                            )
                        except Exception as exc:
                            logger.warning(
                                "app_final_cross_run_charts_attach_failed",
                                session_id=session_id,
                                error=str(exc),
                            )
                    # 模型会照抄工具结果里的 /api/image/{id} 裸链接，而该通道
                    # 需要公司网关凭证，App 端拉取必 401（附件读取失败）。
                    # 改写到 App 可访问的会话资源通道（按文件名主干匹配资源）。
                    if "/api/image/" in answer:
                        if session_descriptors is None:
                            try:
                                session_descriptors = await _app_resource_descriptors(session_id, [])
                            except Exception as exc:
                                logger.warning(
                                    "app_image_url_rewrite_descriptors_failed",
                                    session_id=session_id,
                                    error=str(exc),
                                )
                        answer = _rewrite_app_image_urls(answer, session_descriptors)
                    event_data["answer"] = answer
                    if "response" in event_data:
                        event_data["response"] = answer
                    final_attachments = list({item["file_id"]: item for item in final_attachments}.values())
                    if final_attachments:
                        event_data["attachments"] = final_attachments
                    # Do not attribute earlier runs to this turn solely because
                    # their charts were explicitly referenced in its final reply.
                    run_ids = {item["run_id"] for item in streamed_resources if item.get("run_id")}
                    if run_ids:
                        event_data["resource_run_ids"] = sorted(run_ids)
                    display_history.append({
                        "type": "final",
                        "role": "assistant",
                        "content": answer,
                        "attachments": final_attachments,
                        "data": event_data,
                        "timestamp": event_data.get("timestamp") or datetime.now().isoformat(),
                    })
                await _persist_app_turn(session_id, query, display_history)
                persisted = True
            elif event_type in {"incomplete", "interrupted", "fatal_error"}:
                content = (
                    event_data.get("answer")
                    or event_data.get("reason")
                    or event_data.get("error")
                    or event_data.get("message")
                    or "本轮对话未完成"
                )
                display_history.append({
                    "type": event_type,
                    "role": "assistant",
                    "content": str(content),
                    "data": event_data,
                    "timestamp": event_data.get("timestamp") or datetime.now().isoformat(),
                })
                await _persist_app_turn(session_id, query, display_history)
                persisted = True
            yield f"data: {dumps_safe(event, default=str)}\n\n"
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        error = {"type": "fatal_error", "data": {"error": redact_chart_paths(str(exc)), "code": "app_agent_failed"}}
        yield f"data: {dumps_safe(error)}\n\n"
    finally:
        end_assistant_request(assistant_request_token)
        reset_current_context(context_tokens)
        # A disconnected client can cancel the stream before a terminal event.
        # Keep the user message so the session remains auditable and does not
        # appear to have been silently dropped.
        if not persisted:
            try:
                await _persist_app_turn(session_id, query, display_history)
            except Exception as exc:
                logger.warning("app_transcript_save_on_disconnect_failed", session_id=session_id, error=str(exc))
        await cancellation_registry.unregister(session_id, cancel_event)


@router.post("/chat/stream")
async def chat_stream(
    request: Request,
    payload: AppChatRequest,
    db: AsyncSession = Depends(get_db),
    identity: AppIdentity = Depends(require_app_identity),
) -> StreamingResponse:
    run = await start_app_run(request, payload, db, identity)
    response = StreamingResponse(
        get_app_run_store().stream(run["run_id"]),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Session-Id": run["session_id"], "X-Run-Id": run["run_id"], "X-Accel-Buffering": "no"},
    )
    return response


def _public_app_run(run: dict) -> dict:
    return {key: run[key] for key in ("run_id", "session_id", "status", "request_id")}


@router.post("/chat/runs")
async def start_app_run(
    request: Request,
    payload: AppChatRequest,
    db: AsyncSession = Depends(get_db),
    identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    store = get_app_run_store()
    request_id = payload.request_id or uuid.uuid4().hex
    fingerprint = hashlib.sha256(json.dumps(payload.model_dump(exclude={"request_id"}), sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    existing = await store.lookup(identity.social_user_id, request_id)
    if existing:
        if existing['fingerprint'] != fingerprint:
            raise HTTPException(status_code=409, detail="request_id_conflict")
        return _public_app_run(existing)
    session_id = await _ensure_session(request, identity, payload.session_id, payload.mode)
    await _autotitle_session_from_query(session_id, payload.query)
    if await store.pending_interaction(session_id):
        raise HTTPException(status_code=409, detail="answer_pending_question_first")
    attachments = await _sanitize_attachments(db, session_id, payload.attachments,
        **({"legacy_identity": identity} if is_legacy_app(request) else {}))
    try:
        resource_refs = (
            await _resolve_attachment_resource_refs(
                session_id, [str(item["file_id"]) for item in attachments]
            )
            if attachments
            else []
        )
    except Exception as exc:
        logger.error(
            "app_attachment_resource_resolution_failed",
            session_id=session_id,
            error=str(exc),
        )
        raise HTTPException(status_code=503, detail="resource_store_unavailable") from exc
    try:
        run, created = await store.create(identity.social_user_id, request_id, session_id, fingerprint, payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if created:
        store.start(run['run_id'], lambda: _stream_events(identity, session_id, payload.query, attachments, payload.mode, request_id=request_id, resource_refs=resource_refs))
    return _public_app_run(run)


async def _read_app_run(run_id: str, identity: AppIdentity) -> dict:
    run = await get_app_run_store().get(run_id)
    if run is None or not owner_matches(run['owner'], identity.social_user_id):
        raise HTTPException(status_code=404, detail="run_not_found")
    await get_conversation_catalog().require_read(run['session_id'], identity.as_current_user())
    return run


@router.get("/chat/runs/{run_id}")
async def app_run_status(run_id: str, identity: AppIdentity = Depends(require_app_identity)) -> dict:
    return _public_app_run(await _read_app_run(run_id, identity))


@router.get("/chat/runs/{run_id}/events")
async def app_run_events(run_id: str, after: int = Query(default=0, ge=0), identity: AppIdentity = Depends(require_app_identity)) -> StreamingResponse:
    await _read_app_run(run_id, identity)
    return StreamingResponse(get_app_run_store().stream(run_id, after), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def _require_app_question_session(session_id: str, identity: AppIdentity):
    row = await get_conversation_catalog().require_read(session_id, identity.as_current_user())
    if row.source != ConversationSource.WEB or not owner_matches(row.owner_user_id, identity.social_user_id):
        raise HTTPException(status_code=404, detail='session_not_found')


@router.get('/sessions/{session_id}/interaction')
async def app_pending_interaction(session_id: str, identity: AppIdentity = Depends(require_app_identity)):
    await _require_app_question_session(session_id, identity)
    from app.agent.session import get_session_manager
    session = await get_session_manager().load_session(session_id, include_messages=False)
    return {'interaction': session.metadata.get('pending_interaction') if session else None}


@router.post('/sessions/{session_id}/interactions/{interaction_id}')
async def app_resolve_interaction(session_id: str, interaction_id: str, payload: AppQuestionResolution, identity: AppIdentity = Depends(require_app_identity)):
    await _require_app_question_session(session_id, identity)
    from app.api.agent import AgentInteractionResolution, resolve_agent_interaction
    return await resolve_agent_interaction(
        session_id, interaction_id,
        AgentInteractionResolution(decision=payload.decision, answers=payload.answers),
        identity.as_current_user(), get_conversation_catalog(),
    )


@router.get("/sessions")
async def sessions(
    request: Request, identity: AppIdentity = Depends(require_app_identity),
    limit: int = Query(30, ge=1, le=200), offset: int = Query(0, ge=0),
) -> list[dict]:
    from app.conversations.assistant_sync import AssistantConversationSync
    return await AssistantConversationSync().summaries(
        identity.as_current_user(), limit=limit, offset=offset,
        modes=("query", "expert", "knowledge") if is_legacy_app(request)
        else ("assistant", "query", "expert", "knowledge"),
    )


@router.get("/assistant/conversations/{session_id}/sync")
async def app_assistant_sync(
    session_id: str, identity: AppIdentity = Depends(require_app_identity),
    revision: int | None = Query(None, ge=0),
):
    from app.conversations.assistant_sync import AssistantConversationSync
    snapshot = await AssistantConversationSync().snapshot(identity.as_current_user(), session_id, revision=revision)
    if "messages" in snapshot:
        snapshot["messages"] = await _mobile_history(session_id, snapshot["messages"])
    return snapshot


class AppConversationReadRequest(BaseModel):
    through_sequence: int = Field(ge=-1, strict=True)


@router.post("/assistant/conversations/{session_id}/read")
async def app_assistant_read(
    session_id: str, payload: AppConversationReadRequest,
    identity: AppIdentity = Depends(require_app_identity),
):
    from app.conversations.assistant_sync import AssistantConversationSync
    return await AssistantConversationSync().mark_read(identity.as_current_user(), session_id, payload.through_sequence)


@router.post("/sessions")
async def create_app_session(
    request: Request, identity: AppIdentity = Depends(require_app_identity),
    mode: Literal["assistant", "query", "expert", "knowledge"] | None = None,
) -> dict:
    """Create and persist a new Android App conversation session."""
    legacy = mode is None and is_legacy_app(request)
    mode = mode if mode else (None if legacy else "assistant")
    session_id = SessionMapper.new_session_id(mode=mode or "assistant")
    await _register_app_session(identity=identity, session_id=session_id, mode=mode)
    if legacy:
        mapper = await _loaded_session_mapper(request)
        await mapper.save_mapping(identity.social_user_id, session_id)
    return {"session_id": session_id, "mode": mode or "assistant", "title": "新对话"}


@router.patch("/sessions/{session_id}")
async def rename_app_session(
    session_id: str,
    payload: AppRenameSessionRequest,
    identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    catalog = get_conversation_catalog()
    row = await catalog.require_read(session_id, identity.as_current_user())
    if row.source != ConversationSource.WEB or not owner_matches(row.owner_user_id, identity.social_user_id):
        raise HTTPException(status_code=404, detail="session_not_found")
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="title_required")
    if not await catalog.rename(session_id, title):
        raise HTTPException(status_code=404, detail="session_not_found")
    return {"session_id": session_id, "title": title}


@router.delete("/sessions/{session_id}")
async def delete_app_session(
    request: Request,
    session_id: str,
    identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    catalog = get_conversation_catalog()
    row = await catalog.require_read(session_id, identity.as_current_user())
    if row.source != ConversationSource.WEB or not owner_matches(row.owner_user_id, identity.social_user_id):
        raise HTTPException(status_code=404, detail="session_not_found")
    from app.conversations.adapters import get_conversation_adapters

    await get_conversation_adapters().get(row.source).delete(row)
    deleted = await catalog.delete(session_id)
    mapper = await _loaded_session_mapper(request)
    if await mapper.get_session(identity.social_user_id) == session_id:
        await mapper.delete_mapping(identity.social_user_id)
    return {"session_id": session_id, "deleted": bool(deleted)}


_SCHEDULED_SESSION_RE = re.compile(r"^scheduled_task_(?P<task_id>.+)_\d{8}_\d{6}_[0-9a-fA-F]{8}$")

# Android 端会话恢复只展示对话轮次：用户输入、思考与最终结论。
# 执行过程（tool_use/tool_result/process 等）与 Web 端共享存储，但不下发。
_MOBILE_VISIBLE_HISTORY_TYPES = {
    "user",
    "assistant",
    "final",
    "thought",
    "thinking",
    "error",
    "fatal_error",
    "incomplete",
    "interrupted",
}


def _scheduled_session_task_id(session_id: str) -> str | None:
    match = _SCHEDULED_SESSION_RE.match(session_id)
    return match.group("task_id") if match else None


async def _authorize_scheduled_session_row(catalog, session_id: str, user, exc: HTTPException):
    """定时任务会话在目录中的 owner 是 system，改按任务可见性授权。"""
    if exc.status_code != 404 or not session_id.startswith("scheduled_task_"):
        raise exc
    from app.api.scheduled_task_routes import get_scheduled_task_service, _require_task_view

    task_id = _scheduled_session_task_id(session_id)
    task = get_scheduled_task_service().get_task(task_id) if task_id else None
    if task is None:
        raise HTTPException(status_code=404, detail="session_not_found") from exc
    _require_task_view(task, user)
    row = await catalog.find(session_id)
    if row is None:
        raise HTTPException(status_code=404, detail="session_not_found") from exc
    return row


async def _readable_app_session_row(request: Request, session_id: str, identity: AppIdentity):
    catalog = get_conversation_catalog()
    user = identity.as_current_user()
    try:
        row = await catalog.require_read(session_id, user)
    except HTTPException as exc:
        # 定时任务会话在目录中的 owner 是 system，改按任务可见性授权。
        return await _authorize_scheduled_session_row(catalog, session_id, user, exc)
    if (
        not (row.source == ConversationSource.WEB and owner_matches(row.owner_user_id, identity.social_user_id))
        and not _scheduled_session_task_id(session_id)
    ):
        raise HTTPException(status_code=404, detail="session_not_found")
    return row


@router.get("/sessions/{session_id}/messages")
async def app_session_messages(
    request: Request,
    session_id: str,
    identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    """Restore the latest messages for an App-owned conversation."""
    row = await _readable_app_session_row(request, session_id, identity)
    from app.conversations.adapters import get_conversation_adapters

    restored = await get_conversation_adapters().get(row.source).restore(
        row, message_limit=100, lazy_artifacts=True
    )
    if not restored:
        return {"session_id": session_id, "messages": []}
    if row.source == ConversationSource.WEB:
        session = restored.get("session")
        if session is None:
            return {"session_id": session_id, "messages": []}
        payload = session.model_dump(mode="json")
    else:
        payload = restored.get("normalized_session") or {}
    history = await _mobile_history(session_id, list(payload.get("conversation_history") or []))
    return {"session_id": session_id, "messages": history}


async def _mobile_history(session_id: str, messages: list) -> list:
    from app.conversations.resource_urls import conversation_resource_urls
    messages = conversation_resource_urls(messages, session_id, app=True)
    # Resolve charts by ID for the whole authorized transcript window, even
    # if these resources were published long before the recent catalog page.
    chart_ids = reply_chart_ids(messages)
    chart_descriptors = []
    if chart_ids:
        try:
            chart_descriptors = await _app_resource_descriptors(session_id, sorted(chart_ids))
        except Exception as exc:
            logger.warning("app_session_charts_restore_failed", session_id=session_id, error=str(exc))
    descriptors = []
    try:
        descriptors = await _app_resource_descriptors(session_id, [])
    except Exception as exc:
        logger.warning("app_session_resources_restore_failed", session_id=session_id, error=str(exc))
    # Hidden process rows still supply run/resource attribution for regular files.
    attach_reply_resources(messages, descriptors, chart_descriptors=chart_descriptors)
    history = [
        _app_public_event_value(item) if isinstance(item, dict) and (item.get("type") or item.get("role")) != "user" else item
        for item in messages
        if not isinstance(item, dict)
        or str(item.get("type") or item.get("role") or "").lower() in _MOBILE_VISIBLE_HISTORY_TYPES
    ]
    for item in history:
        if isinstance(item, dict) and isinstance(item.get("content"), str):
            item["content"] = _rewrite_app_image_urls(item["content"], descriptors)
        if isinstance(item, dict):
            for attachment in item.get("attachments") or []:
                descriptor = next((resource for resource in descriptors
                    if resource.get("uploaded_file_id")
                    and resource["uploaded_file_id"] == attachment.get("file_id")), None)
                if descriptor:
                    attachment.update({key: descriptor[key] for key in (
                        "url", "download_url", "preview_url", "preview_mime_type", "resource_id"
                    ) if key in descriptor})
    return history


@router.get("/sessions/{session_id}/resources")
async def app_session_resources(
    request: Request,
    session_id: str,
    identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    """List user-visible generated resources for the Android App."""
    await _readable_app_session_row(request, session_id, identity)
    return {
        "session_id": session_id,
        "resources": await _app_resource_descriptors(session_id, []),
    }


@router.get("/sessions/{session_id}/resources/{resource_id}/content")
async def app_session_resource_content(
    request: Request,
    session_id: str,
    resource_id: str,
    identity: AppIdentity = Depends(require_app_identity),
) -> FileResponse:
    """Serve generated resource bytes to the authenticated Android App."""
    await _readable_app_session_row(request, session_id, identity)
    resource = await SessionResourceService.database().get_resource(session_id, resource_id, status="active")
    if resource is None or resource.role not in {"output", "report", "attachment"} or resource.kind not in {"data", "file", "artifact", "visual"}:
        raise HTTPException(status_code=404, detail="resource_not_found")
    raw_path = str((resource.locator or {}).get("path") or "").strip()
    if not raw_path:
        raise HTTPException(status_code=404, detail="resource_content_unavailable")
    registry_root = get_data_registry().expanduser().resolve()
    target = Path(raw_path).expanduser().resolve()
    if resource.kind == "artifact" and resource.metadata.get("entrypoint"):
        target = (target / str(resource.metadata["entrypoint"])).resolve()
    try:
        target.relative_to(registry_root)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="resource_path_forbidden") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="resource_content_missing")
    media_type = str(resource.media_type or mimetypes.guess_type(target.name)[0] or "application/octet-stream")
    return FileResponse(target, media_type=media_type, filename=resource.label or target.name)


@router.post("/sessions/{session_id}/cancel")
async def cancel_session(
    request: Request,
    session_id: str,
    identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    from app.agent.runtime.cancellation import cancellation_registry

    await _ensure_session(request, identity, session_id)
    cancelled = await get_app_run_store().cancel_session(session_id)
    if not cancelled:
        cancelled = await cancellation_registry.cancel(session_id, reason="app_user_cancelled")
    return {"session_id": session_id, "cancelled": bool(cancelled)}


@router.post("/sessions/{session_id}/steer")
async def steer_session(
    request: Request,
    session_id: str,
    payload: AppSteerRequest,
    identity: AppIdentity = Depends(require_app_identity),
) -> dict:
    from app.agent.runtime.steering import steering_registry

    await _ensure_session(request, identity, session_id)
    accepted = await steering_registry.add_input(session_id, payload.message)
    return {"session_id": session_id, "accepted": bool(accepted)}


@router.get("/scheduled-tasks")
async def app_scheduled_tasks(identity: AppIdentity = Depends(require_app_identity)):
    from app.api.scheduled_task_routes import list_tasks
    return await list_tasks(enabled_only=False, user=identity.as_current_user())


@router.get("/scheduled-tasks/results")
async def app_scheduled_results(
    task_id: str, page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100),
    start: datetime | None = None, end: datetime | None = None,
    station_id: str | None = None, pollutant: str | None = None,
    identity: AppIdentity = Depends(require_app_identity),
):
    from app.api.scheduled_task_routes import (
        get_scheduled_task_service, _require_task_view, _result_preview_ticket,
        _result_report_dir, TaskResultItem, TaskResultListResponse,
    )
    import math
    service = get_scheduled_task_service()
    task = service.get_task(task_id)
    if task is None:
        raise HTTPException(404, "Task not found")
    _require_task_view(task, identity.as_current_user())
    records, total = service.list_task_results(
        task_id=task_id, station_id=station_id, pollutant=pollutant,
        started_after=start, started_before=end, page=page, page_size=page_size,
    )
    items = []
    for record in records:
        item = TaskResultItem(**record.model_dump())
        item.preview_ticket = _result_preview_ticket(record.execution_id)
        item.has_report = _result_report_dir(record) is not None
        item.has_broadcast = bool(item.broadcast_message or item.broadcast_image_paths)
        item.broadcast_image_urls = [
            f"/api/scheduled-tasks/results/{record.execution_id}/files/broadcast_images/{i}?preview_ticket={item.preview_ticket}"
            for i in range(len(record.broadcast_image_paths or []))
        ]
        items.append(item)
    return TaskResultListResponse(results=items, total=total, page=page,
                                  page_size=page_size, total_pages=math.ceil(total / page_size))


@router.get("/scheduled-tasks/facets")
async def app_scheduled_facets(task_id: str, identity: AppIdentity = Depends(require_app_identity)):
    from app.api.scheduled_task_routes import get_scheduled_task_service, _require_task_view
    service = get_scheduled_task_service()
    task = service.get_task(task_id)
    if task is None:
        raise HTTPException(404, "Task not found")
    _require_task_view(task, identity.as_current_user())
    return service.list_task_result_facets(task_id=task_id)


@router.get("/scheduled-tasks/results/{execution_id}/report/formats")
async def app_scheduled_report_formats(
    execution_id: str, identity: AppIdentity = Depends(require_app_identity),
):
    from app.api.scheduled_task_routes import list_task_result_report_formats
    return await list_task_result_report_formats(
        execution_id=execution_id, user=identity.as_current_user(),
    )


# --- App 远程更新：版本元数据 + APK 下载 -------------------------------------
# 发布流程（build-release.ps1 也会打印同样指引）：
#   1. 把签名 APK 放到 DATA_REGISTRY_DIR/social/apk/<filename>.apk
#   2. 把发版脚本生成的 app_version.json 覆盖 DATA_REGISTRY_DIR/social/app_version.json
# 两个端点均为公开接口（与 /auth/oidc/config 同级），只暴露版本号与包校验和。


def _app_apk_dir() -> Path:
    return get_data_registry() / "social" / "apk"


def _app_version_payload() -> dict | None:
    path = get_data_registry() / "social" / "app_version.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or "versionCode" not in payload:
        return None
    return payload


@router.get("/version/latest")
async def app_latest_version() -> dict:
    payload = _app_version_payload()
    if payload is None:
        raise HTTPException(status_code=404, detail="app_version.json 未发布")
    return payload


@router.get("/apk/{filename}")
async def app_apk_download(filename: str) -> FileResponse:
    if not re.fullmatch(r"[A-Za-z0-9._\-]+\.apk", filename):
        raise HTTPException(status_code=404, detail="invalid apk filename")
    path = _app_apk_dir() / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="apk not found")
    return FileResponse(
        path,
        media_type="application/vnd.android.package-archive",
        filename=filename,
    )

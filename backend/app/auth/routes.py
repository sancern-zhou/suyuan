"""Authenticated endpoints supporting non-HTTP transports."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from config.settings import Settings, settings

from .dependencies import require_admin_user, require_current_user
from .errors import AuthenticationRejected, AuthenticationUnavailable
from .models import CurrentUser
from .oauth_client import PlatformOAuthClient
from .service import build_mock_user
from .session_tokens import issue_session_token
from .third_party_entry import (
    THIRD_PARTY_DES_KEY,
    ThirdPartyDesError,
    ThirdPartyJwtError,
    decrypt_third_party_des,
    verify_third_party_jwt,
)
from .ws_tickets import WebSocketTicketService


router = APIRouter(tags=["Authentication"])


def get_ws_ticket_service(request: Request) -> WebSocketTicketService:
    return request.app.state.ws_ticket_service


def get_auth_settings() -> Settings:
    return settings


def get_auth_service(request: Request):
    return request.app.state.auth_service


def get_operation_access_policy(request: Request):
    return getattr(request.app.state, "operation_access_policy", None)


def _operation_access_denial(request: Request, user: CurrentUser) -> JSONResponse | None:
    """403 payload when the roster blocks this ops-platform account."""
    policy = get_operation_access_policy(request)
    if policy is None or user.auth_source != "operation":
        return None
    allowed, _reason = policy.decide(user.username)
    if allowed:
        return None
    return JSONResponse(
        {
            "detail": "operation_account_blocked",
            "message": "该账号所属单位无权访问智能体平台，如需使用请联系管理员",
        },
        status_code=403,
        headers={"Cache-Control": "no-store"},
    )


def _operation_user_payload(user: CurrentUser) -> dict:
    return {
        "id": user.id,
        "userName": user.username,
        "name": user.display_name,
        "roleCodes": list(user.role_codes),
        "isAdmin": user.is_admin,
        "sysCode": user.sys_code,
        "authSource": user.auth_source,
    }


def _bearer_token(request: Request) -> str:
    authorization = request.headers.get("authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator:
        return ""
    return token.strip()


def _issued_session_token(user: CurrentUser, auth_settings: Settings) -> dict:
    secret = auth_settings.auth_session_token_secret.strip()
    if not secret or auth_settings.auth_session_token_ttl_seconds <= 0:
        return {}
    token, expires_in = issue_session_token(
        user,
        secret=secret,
        ttl_seconds=auth_settings.auth_session_token_ttl_seconds,
    )
    return {"sessionToken": token, "expiresIn": expires_in}


def get_oauth_client(request: Request) -> PlatformOAuthClient:
    client = getattr(request.app.state, "oauth_client", None)
    if not isinstance(client, PlatformOAuthClient):
        raise HTTPException(status_code=503, detail="oauth_not_configured")
    return client


async def _run_oauth(coro):
    """把 OAuth 客户端异常翻译成 HTTP 语义（拒绝=401，平台不可达=503）。"""
    try:
        return await coro
    except AuthenticationRejected as exc:
        # 平台拒绝（授权码一次性失效/回调地址不匹配等），原样透出便于定位
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except AuthenticationUnavailable as exc:
        raise HTTPException(status_code=503, detail="oauth_unavailable") from exc


@router.get("/auth/runtime-config")
async def runtime_auth_config(
    auth_settings: Settings = Depends(get_auth_settings),
):
    payload = {
        "authMode": "company",
        "sysCode": auth_settings.auth_sys_code,
    }
    if auth_settings.auth_mode == "mock":
        user = build_mock_user(auth_settings)
        payload = {
            "authMode": "mock",
            "sysCode": user.sys_code,
            "mockUser": _operation_user_payload(user),
        }
    elif auth_settings.auth_mode == "operation":
        payload = {
            "authMode": "operation",
            "sysCode": auth_settings.auth_sys_code,
            "loginUrl": "/Home/LogOn",
        }
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


@router.post("/auth/operation-session")
async def operation_session(
    request: Request,
    auth_settings: Settings = Depends(get_auth_settings),
    service=Depends(get_auth_service),
):
    """Exchange the browser's ops-platform cookie for the resolved identity.

    Public by design: the only accepted credential is the ops-platform
    Forms cookie, which is always re-validated by the ops platform itself.
    """
    if auth_settings.auth_mode != "operation":
        return JSONResponse(
            {"detail": "operation_session_not_enabled"},
            status_code=404,
        )
    # A previously issued agent token wins (sliding renewal); otherwise the
    # ops Forms cookie is re-validated by the ops platform itself.
    user = service.resolve_session_token(_bearer_token(request))
    if user is None:
        cookie = request.cookies.get(auth_settings.auth_operation_cookie_name, "")
        if not cookie:
            return JSONResponse(
                {"detail": "authentication_required"}, status_code=401
            )
        try:
            user = await service.authenticate(
                cookie, auth_settings.auth_sys_code
            )
        except AuthenticationRejected:
            return JSONResponse(
                {"detail": "authentication_rejected"}, status_code=401
            )
        except AuthenticationUnavailable:
            return JSONResponse(
                {"detail": "authentication_unavailable"}, status_code=503
            )
    denial = _operation_access_denial(request, user)
    if denial is not None:
        return denial
    return JSONResponse(
        {
            "authenticated": True,
            "user": _operation_user_payload(user),
            **_issued_session_token(user, auth_settings),
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/auth/oauth/exchange")
async def oauth_exchange(
    code: str = Query(..., min_length=1),
    redirectUri: str = Query(..., min_length=1),
    oauth: PlatformOAuthClient = Depends(get_oauth_client),
):
    """授权码换访问令牌：client_secret 只在服务端参与，浏览器侧不可见。"""
    if not oauth.configured:
        raise HTTPException(status_code=503, detail="oauth_not_configured")
    result = await _run_oauth(oauth.exchange_code(code.strip(), redirectUri.strip()))
    return {
        "accessToken": result.get("accessToken"),
        "refreshToken": result.get("refreshToken"),
        "expiresIn": result.get("expiresIn", result.get("expireIn")),
        "tokenType": result.get("tokenType", "bearer"),
    }


@router.get("/auth/oauth/refresh")
async def oauth_refresh(
    refreshToken: str = Query(..., min_length=1),
    oauth: PlatformOAuthClient = Depends(get_oauth_client),
):
    """刷新令牌续期访问令牌，避免用户在页面上遭遇一小时硬过期。"""
    if not oauth.configured:
        raise HTTPException(status_code=503, detail="oauth_not_configured")
    result = await _run_oauth(oauth.refresh(refreshToken.strip()))
    return {
        "accessToken": result.get("accessToken"),
        "refreshToken": result.get("refreshToken"),
        "expiresIn": result.get("expiresIn", result.get("expireIn")),
        "tokenType": result.get("tokenType", "bearer"),
    }


@router.get("/auth/oauth/jwt-login")
async def oauth_jwt_login(
    request: Request,
    token: str = Query(..., min_length=1),
    oauth: PlatformOAuthClient = Depends(get_oauth_client),
):
    """统一鉴权平台 getThirdUrl 入口：校验平台签发的 JWT 并代发正式会话令牌。

    总系统以 <子系统URL>?token=<HS256 JWT> 打开本系统；JWT 由平台 JWT_SECRET_KEY
    签发（120 秒有效期），此处验签换取本系统可用的 accessToken/refreshToken。
    """
    settings_obj = settings
    secret = settings_obj.auth_third_jwt_secret.strip()
    mint_redirect = settings_obj.auth_third_mint_redirect_uri.strip()
    user_mark = settings_obj.auth_third_mint_user_mark.strip() or "SUYUAN"
    if not secret or not mint_redirect or not oauth.configured:
        raise HTTPException(status_code=503, detail="third_party_entry_not_configured")
    try:
        username = verify_third_party_jwt(token.strip(), secret)
    except ThirdPartyJwtError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    try:
        code = await _run_oauth(oauth.authorize_code(
            client_id=settings_obj.auth_oauth_client_id.strip(),
            user_mark=user_mark,
            secret_name=username,
            redirect_uri=mint_redirect,
        ))
        result = await _run_oauth(oauth.exchange_code(code, mint_redirect))
    except HTTPException:
        raise
    return {
        "accessToken": result.get("accessToken"),
        "refreshToken": result.get("refreshToken"),
        "expiresIn": result.get("expiresIn", result.get("expireIn")),
        "tokenType": result.get("tokenType", "bearer"),
    }


@router.get("/auth/oauth/des-login")
async def oauth_des_login(
    des: str = Query(..., min_length=1),
):
    """总系统菜单(需单点登录)入口：解密平台 des 串，取其中的正式会话令牌。

    平台 dockingThirdUrl 生成的 des = Base64(3DES/ECB/PKCS5(JSON))，
    明文含 ACCESS_TOKEN（平台签发的会话令牌，网关直接可用），无需再次签发。
    """
    key_text = settings.auth_third_des_key.strip() or THIRD_PARTY_DES_KEY
    try:
        access_token = decrypt_third_party_des(des.strip(), key_text)
    except ThirdPartyDesError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    return {
        "accessToken": access_token,
        "refreshToken": "",
        "expiresIn": None,
        "tokenType": "bearer",
    }


@router.get("/auth/me")
async def current_user_profile(
    user: CurrentUser = Depends(require_current_user),
):
    """当前登录用户（网关解析后的权威身份），前端会话建立/校验统一走这里。

    OAuth2.0 授权码 token 绑定业务应用，平台 getCurrentUser 需要业务 SysCode；
    该回退逻辑在服务端 PlatformAuthClient 内完成，浏览器侧不感知。
    """
    return {
        "id": user.id,
        "userName": user.username,
        "name": user.display_name,
        "roleCodes": list(user.role_codes),
        "isAdmin": user.is_admin,
        "sysCode": user.sys_code,
        "authSource": user.auth_source,
    }


@router.post("/auth/ws-ticket")
async def issue_ws_ticket(
    user: CurrentUser = Depends(require_current_user),
    service: WebSocketTicketService = Depends(get_ws_ticket_service),
):
    ticket = await service.issue(user, purpose="scheduled-tasks")
    return {"ticket": ticket, "expires_in": service.ttl_seconds}


@router.get("/auth/operation-access")
async def operation_access_summary(
    _admin: CurrentUser = Depends(require_admin_user),
    policy=Depends(get_operation_access_policy),
):
    """Admin view of the ops-platform roster backing the access decision."""
    if policy is None:
        return {"enabled": False, "detail": "operation_access_control_disabled"}
    return policy.summary()

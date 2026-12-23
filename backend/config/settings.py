"""
Application settings and configuration management.
"""
from typing import List, Optional, Dict, Any, Literal
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import AliasChoices, Field, model_validator
import yaml
from pathlib import Path


BACKEND_DIR = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    """Application configuration settings."""

    model_config = SettingsConfigDict(
        env_file=(BACKEND_DIR / ".env", Path.cwd() / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore"
    )

    # Server Configuration
    host: str = Field(default="0.0.0.0", description="Server host")
    port: int = Field(default=8000, description="Server port")
    environment: str = Field(default="development", description="Environment name")
    debug: bool = Field(default=False, description="Debug mode")
    log_level: str = Field(default="DEBUG", description="Logging level")
    project_id: str = Field(
        default="default",
        validation_alias="PROJECT",
        pattern=r"^[a-z][a-z0-9_-]*$",
        description="Deployment manifest selected from projects/<id>/project.yaml",
    )
    app_role: str = Field(
        default="web",
        description="Application role: web, worker, or all. Web workers must not start background schedulers.",
    )
    assistant_followups_enabled: bool = Field(
        default=False,
        description="Enable durable personal followups on the existing worker scheduler after schema preparation",
    )
    assistant_analysis_enabled: bool = Field(
        default=False,
        description="Enable bounded read-only assistant analyses; also requires assistant_followups_enabled",
    )
    assistant_schedule_reply_synthesis: bool = Field(
        default=False,
        description="Route scheduled task results through an assistant follow-up turn before replying",
    )
    agent_deferred_tools_enabled: bool = Field(
        default=True,
        description=(
            "Global kill switch for the tool_search deferred-tools mechanism; "
            "False restores full resident schemas even for opted-in modes"
        ),
    )
    sse_heartbeat_interval_seconds: float = Field(
        default=15.0,
        gt=0,
        description="Interval between transparent SSE comment heartbeats",
    )
    sse_send_timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        description="Maximum duration of one SSE socket send operation",
    )

    # Backend URL Configuration (用于生成图片等资源的完整URL)
    backend_host: str = Field(
        default="http://localhost:8000",
        description="Backend server host URL (for generating image URLs)"
    )
    share_signing_secret: Optional[str] = Field(
        default=None,
        description="Secret used to sign scoped share grants",
    )
    api_base_url: Optional[str] = Field(
        default=None,
        description="Frontend API base URL (for callback URLs, overrides auto-detection)"
    )

    # Frontend URL Configuration (用于生成分享链接)
    frontend_base_url: str = Field(
        default="http://localhost:5174",
        description="Frontend base URL (for generating share links)"
    )

    # CORS Configuration
    cors_origins: str = Field(
        default="http://localhost:5173,http://localhost:5174,http://localhost:5175,http://localhost:5176,http://localhost:5177",
        description="Allowed CORS origins (comma-separated)"
    )

    # Jiangsu provincial air-quality API. Credentials are deployment secrets.
    jiangsu_air_api_base_url: str = Field(default="")
    jiangsu_air_api_username: str = Field(default="")
    jiangsu_air_api_password: str = Field(default="")
    jiangsu_air_api_timeout_seconds: float = Field(default=30.0, gt=0, le=120)

    # Jiangsu operations alarm API. It is separate from the provincial air-data API
    # and may be reachable only through the Jiangsu operations network.
    jiangsu_ops_api_base_url: str = Field(default="")
    jiangsu_ops_token_url: str = Field(default="")
    jiangsu_ops_api_username: str = Field(default="")
    jiangsu_ops_api_password: str = Field(default="")
    jiangsu_ops_api_timeout_seconds: float = Field(default=30.0, gt=0, le=120)

    # Jiangsu QC/device-control service. Keep its signing key server-side; it
    # must never be exposed through an Agent tool schema or prompt.
    jiangsu_qc_api_base_url: str = Field(default="")
    jiangsu_qc_api_key: str = Field(default="")
    jiangsu_qc_api_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    jiangsu_device_control_confirmation_ttl_seconds: int = Field(default=300, ge=30, le=1800)
    jiangsu_work_order_draft_ttl_hours: int = Field(default=48, ge=1, le=720)

    # 中大空气质量联网监测管理平台（许昌市站点 5 分钟/小时数据）。
    # 账号密码通过环境变量注入，禁止写入代码或提交到仓库。
    zhongda_api_base_url: str = Field(default="http://125.45.235.130:81")
    zhongda_username: str = Field(default="")
    zhongda_password: str = Field(default="")
    zhongda_station_codes: str = Field(
        default="1003A,1005A,1008A,1009A,1011A,1012A",
        description="平台内部站点编码，逗号分隔",
    )
    zhongda_data_table_type: str = Field(default="Act", description="Act=实况；Std=标况")
    zhongda_parameter_type: str = Field(default="gp", description="gp=常规污染物；mp=气象；gh=温室气体")
    zhongda_hour_data_source_type: str = Field(
        default="Src", description="站点小时抓取口径：Src=原始；App=审核后"
    )
    zhongda_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    zhongda_login_retries: int = Field(
        default=3,
        ge=1,
        le=30,
        description="单次登录尝试上限；平台连续失败3次即锁10分钟，重试过多会自我续锁",
    )

    # 空气质量信息联网系统（许昌市空气质量管控平台，许昌乡镇站 5 分钟/小时/日数据替代源）。
    # TownStationData 2026-10-21 起停更后启用；账号密码环境变量注入。
    town_cloud_api_base_url: str = Field(default="http://117.159.53.11:60601")
    town_cloud_username: str = Field(default="")
    town_cloud_password: str = Field(default="")
    town_cloud_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    town_cloud_login_retries: int = Field(default=8, ge=1, le=30, description="验证码识别重试次数（GLM 视觉识别）")
    town_five_minute_lookback_minutes: int = Field(
        default=180,
        ge=15,
        le=4320,
        description="5 分钟数据回看窗口（分钟）；平台限制单次查询窗口 ≤ 3 天",
    )
    town_five_minute_retention_days: int = Field(
        default=30,
        ge=7,
        le=365,
        description="5 分钟数据保留天数，超过即删除",
    )
    town_hour_lookback_hours: int = Field(
        default=30,
        ge=6,
        le=720,
        description="乡镇站小时数据回看窗口（小时），覆盖平台迟到发布与事后修正",
    )
    town_day_lookback_days: int = Field(
        default=16,
        ge=2,
        le=180,
        description="乡镇站日数据回看窗口（天），覆盖跨日补审与事后修正",
    )
    office_five_minute_lookback_minutes: int = Field(
        default=180,
        ge=15,
        le=4320,
        description="办事处站 5 分钟数据回看窗口（分钟）；平台限制单次查询窗口 ≤ 3 天",
    )
    shengkong_hour_lookback_hours: int = Field(
        default=30,
        ge=6,
        le=720,
        description="省控站小时数据回看窗口（小时），覆盖平台迟到发布与事后修正",
    )
    oldcloud_extra_retention_days: int = Field(
        default=30,
        ge=7,
        le=365,
        description="办事处 5 分钟/省控小时数据保留天数，超过即删除",
    )

    # 助手模式后台委派（run_in_background）在交付边界的等待上限：
    # 等待本会话委派完成后把结果注入观察继续 loop；超时放行交付。
    assistant_delegation_wait_seconds: int = Field(
        default=1800,
        ge=0,
        le=7200,
        description="助手模式交付边界等待后台委派完成的秒数",
    )
    # 阶段 B 后台委派默认化开关：助手模式不传 run_in_background 时是否转后台。
    assistant_delegation_background_default: bool = Field(
        default=True,
        description="助手模式委派默认后台执行；false 恢复旧行为（默认同步等待结果）",
    )
    # 阶段 B 内联/溢出阈值：交付边界吸收时单条结果超过该字符数降为摘要卡+指针。
    assistant_delegation_inline_result_chars: int = Field(
        default=4000,
        ge=500,
        le=20000,
        description="交付边界吸收时单条委派结果的内联上限字符数",
    )
    # 后台委派终态唤醒：回合结束后的完成结果主动触发源会话整合回复（回灌通路）。
    assistant_delegation_wakeup_enabled: bool = Field(
        default=True,
        description="后台委派终态后主动唤醒源会话整合回复；false 回退为仅交付边界等待",
    )

    @property
    def cors_origins_list(self) -> List[str]:
        """Parse CORS origins string into list."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    # Company Gateway Authentication
    auth_mode: Literal["company", "mock", "operation"] = Field(
        default="company",
        description=(
            "Authentication mode; mock is restricted to non-production development, "
            "operation reuses the local ops-platform Forms-authentication cookie"
        ),
    )
    auth_sys_code: str = Field(default="SUYUAN", description="Company system code")
    auth_extra_sys_codes: str = Field(
        default="",
        description=(
            "Comma-separated additional inbound SysCode values accepted besides "
            "AUTH_SYS_CODE（如 NOISE：复用噪声平台登录态时浏览器携带其 SysCode）"
        ),
    )
    auth_platform_sys_code: str = Field(
        default="JCXT",
        description="Application code sent to the company authentication service",
    )
    auth_platform_sys_codes: str = Field(
        default="",
        description=(
            "Comma-separated SysCode values tried in order against the platform "
            "current-user endpoint; 留空则仅用 AUTH_PLATFORM_SYS_CODE。"
            "复用噪声平台登录态时可配 JCXT,NOISE"
        ),
    )
    auth_service_url: str = Field(
        default="",
        description="Internal or gateway base URL for the company authentication service",
    )
    auth_login_path: str = Field(
        default="/auth/token/authentication",
        description="Company username/password authentication path",
    )
    auth_current_user_path: str = Field(
        default="/auth/account/getCurrentUser",
        description="Company current-user lookup path",
    )
    auth_logout_path: str = Field(
        default="/auth/token/logout",
        description="Company logout path",
    )
    auth_admin_role_codes: str = Field(
        default="",
        description="Comma-separated company role codes treated as Suyuan administrators",
    )
    auth_identity_cache_ttl_seconds: int = Field(
        default=60,
        ge=1,
        le=3600,
        description="Maximum Redis lifetime for resolved company identities",
    )
    auth_identity_cache_key_prefix: str = Field(
        default="suyuan:auth:",
        description="Redis prefix for authentication state",
    )
    slow_request_log_threshold_seconds: float = Field(
        default=2.0,
        ge=0.1,
        description="Warn when a request takes this long to first response bytes",
    )
    auth_ws_ticket_ttl_seconds: int = Field(
        default=30,
        ge=5,
        le=120,
        description="Single-use WebSocket ticket lifetime",
    )
    auth_share_grant_ttl_seconds: int = Field(
        default=600,
        ge=30,
        le=86400,
        description="Signed anonymous share grant lifetime",
    )
    # External single sign-on (noise platform session reuse).
    sso_shared_secret: str = Field(
        default="",
        description=(
            "HMAC secret shared with the external platform (e.g. 噪声平台) for "
            "signed login tickets; 空=禁用 /api/auth/sso/exchange（默认）"
        ),
    )
    sso_ticket_ttl_seconds: int = Field(
        default=60,
        ge=10,
        le=600,
        description="Maximum age of an external SSO ticket",
    )
    sso_session_ttl_seconds: int = Field(
        default=28800,
        ge=60,
        le=604800,
        description="Lifetime of the local session token issued by SSO exchange",
    )
    sso_default_roles: str = Field(
        default="",
        description="Comma-separated role codes assigned to SSO identities without roles",
    )
    dashboard_api_prefix: str = Field(
        default="",
        description=(
            "部署级直连令牌放行的只读 API 前缀（如 /api/dashboard）；"
            "与 dashboard_access_token 成对配置，空=禁用（默认）"
        ),
    )
    dashboard_access_token: str = Field(
        default="",
        description=(
            "静态直连令牌：非空时允许携带 ?access_token= 的 GET 请求免网关登录"
            "访问 dashboard_api_prefix 下的只读接口（大屏设备开机即显）；"
            "空=禁用（默认）。路由层仍需复核同一令牌"
        ),
    )
    machine_api_prefix: str = Field(
        default="",
        description=(
            "部署级机器令牌放行的 API 前缀（如 /api/push-queue）；"
            "与 machine_access_token 成对配置，空=禁用（默认）"
        ),
    )
    machine_access_token: str = Field(
        default="",
        description=(
            "静态机器令牌：非空时允许携带 Authorization: Bearer 的 GET/POST 请求免网关登录"
            "访问 machine_api_prefix 下的接口（无法携带网关凭证的常驻 agent 使用，"
            "如推送/回执队列）；空=禁用（默认）。启用前缀的路由层仍需复核同一令牌"
        ),
    )
    auth_docs_public: bool = Field(
        default=False,
        description="Allow anonymous Swagger/OpenAPI access",
    )
    auth_oauth_client_id: str = Field(
        default="",
        description=(
            "统一鉴权平台 OAuth2.0 客户端ID（与 SysCode 同值，平台侧配发）；"
            "空=授权码换 token 通道整体禁用"
        ),
    )
    auth_oauth_client_secret: str = Field(
        default="",
        description="统一鉴权平台 OAuth2.0 客户端秘钥（平台侧配发，仅后端持有）",
    )
    auth_oauth_base_url: str = Field(
        default="",
        description=(
            "OAuth2.0 端点基址，默认复用 auth_service_url；"
            "接口为 {base}/auth/oauth/token"
        ),
    )
    auth_third_jwt_secret: str = Field(
        default="",
        description=(
            "统一鉴权平台 JWT_SECRET_KEY 字典的 SECRET_KEY 原值；"
            "用于校验平台签发的第三方入口 JWT(token=HS256, 密钥=Base64(该值字节))；"
            "空=JWT 入口通道禁用"
        ),
    )
    auth_third_mint_user_mark: str = Field(
        default="SUYUAN",
        description="JWT 换正式会话时，平台 directAuthorize 使用的回调白名单明细编码",
    )
    auth_third_mint_redirect_uri: str = Field(
        default="",
        description="JWT 换正式会话时 directAuthorize 的 redirectUri，须与白名单数据值完全一致",
    )
    auth_third_des_key: str = Field(
        default="",
        description=(
            "统一鉴权平台 dockingThirdUrl des 串的 3DES 密钥字面量"
            "（平台代码内置）；空=使用代码内置默认"
        ),
    )
    auth_mock_user_id: str = Field(default="local-developer")
    auth_mock_username: str = Field(default="local-developer")
    auth_mock_display_name: str = Field(default="本地开发用户")
    auth_mock_role_codes: str = Field(default="")

    # Operation-platform (运维平台) cookie authentication
    auth_operation_cookie_name: str = Field(
        default="GDOperation",
        description="Forms-authentication cookie issued by the local ops platform",
    )
    auth_operation_validate_url: str = Field(
        default="http://127.0.0.1:8094/AuthWhoAmI.aspx",
        description=(
            "Identity oracle on the ops platform; returns "
            '{"authenticated":true,"userName":"..."} for a valid Forms cookie'
        ),
    )
    auth_operation_admin_usernames: str = Field(
        default="",
        description="Comma-separated ops-platform usernames treated as Suyuan administrators",
    )
    auth_operation_timeout_seconds: float = Field(
        default=3.0,
        ge=0.5,
        le=30,
        description="Timeout for ops-platform identity lookups",
    )
    auth_operation_access_control_enabled: bool = Field(
        default=False,
        description=(
            "Restrict operation-mode sign-ins to bureau-side accounts from the "
            "ops-platform roster (SYS_USER); external unit accounts are denied"
        ),
    )
    auth_operation_allowed_usertypes: str = Field(
        default="1,5",
        description=(
            "Comma-separated SYS_USER.USERTYPE values allowed to sign in "
            "(1=省中心, 5=市级); other types are treated as external units"
        ),
    )
    auth_operation_allowed_usernames: str = Field(
        default="",
        description=(
            "Comma-separated ops-platform usernames always allowed regardless "
            "of their roster decision"
        ),
    )
    auth_operation_blocked_usernames: str = Field(
        default="",
        description=(
            "Comma-separated ops-platform usernames always denied; overrides "
            "the allow lists"
        ),
    )
    auth_operation_access_sync_interval_seconds: int = Field(
        default=300,
        ge=30,
        le=86400,
        description=(
            "Refresh interval for the ops-platform account roster snapshot "
            "backing the access decision"
        ),
    )
    auth_session_token_secret: str = Field(
        default="",
        description=(
            "HMAC secret for agent-issued session tokens (operation mode); "
            "empty disables them"
        ),
    )
    auth_session_token_ttl_seconds: int = Field(
        default=28800,
        ge=0,
        le=2592000,
        description=(
            "Lifetime of agent-issued session tokens; 0 disables issuance and "
            "falls back to validating the ops cookie on every request"
        ),
    )

    # Android App account gateway. Account secrets are provisioned outside the
    # repository as a JSON object: {"account_id": {"secret": "...", "name": "..."}}.
    app_auth_secret: str = Field(
        default="",
        description="HMAC secret used to sign Android App access tokens",
    )
    app_accounts_json: str = Field(
        default="{}",
        description="Provisioned Android App accounts as a JSON object",
    )
    app_access_token_ttl_seconds: int = Field(
        default=86400,
        ge=300,
        le=2592000,
        description="Android App access token lifetime",
    )
    app_refresh_token_ttl_seconds: int = Field(
        default=2592000,
        ge=3600,
        le=31536000,
        description="Android App refresh token lifetime",
    )

    # IDBase OAuth/OIDC integration for the Android App.  The client id and
    # authenticationMore URL are provisioned per deployment, never in source.
    company_oidc_issuer: str = Field(default="https://idaut.cnemc.cn")
    company_oidc_authorization_endpoint: str = Field(
        default="https://idaut.cnemc.cn/connect/authorize"
    )
    company_oidc_token_endpoint: str = Field(
        default="https://idaut.cnemc.cn/connect/token"
    )
    company_oidc_client_id: str = Field(default="")
    company_oidc_redirect_uri: str = Field(default="com.suyuan.mobile://oauth/callback")
    company_oidc_scopes: str = Field(default="openid profile roles offline_access")
    company_oidc_timeout_seconds: float = Field(default=15.0, gt=1, le=120)
    company_authentication_more_url: str = Field(
        default="",
        description="Local business endpoint equivalent to api/jwt/oauth/authenticationMore",
    )
    # 公司平台账号密码登录（APP 端后端代理，协议同 web 前端 frontend/src/auth/）
    app_company_password_login_enabled: bool = Field(
        default=True,
        description="Expose /api/social/app/auth/company/* password login proxy endpoints",
    )
    company_password_auth_timeout_seconds: float = Field(default=15.0, gt=1, le=120)
    company_sm4_secret_key: str = Field(
        default="GJwsXX_BzW=gJWJW",
        description="Company platform SM4-CBC key/iv (16 bytes, as embedded in web frontend)",
    )

    # Gateway routing and trust boundary
    gateway_api_prefix: str = Field(default="/api/suyuan")
    trusted_gateway_networks: str = Field(
        default="127.0.0.1/32,::1/128,10.10.204.0/24",
        description="Immediate socket-peer networks allowed to call company-auth mode",
    )

    # Nacos service registration
    nacos_server_addresses: str = Field(default="http://10.10.204.80:8848")
    nacos_namespace: str = Field(default="normcraft-ai")
    nacos_group: str = Field(default="DEFAULT_GROUP")
    nacos_service_name: str = Field(default="suyuan-agent")
    nacos_cluster_name: str = Field(default="DEFAULT")
    nacos_register_enabled: bool = Field(default=True)
    nacos_instance_enabled: bool = Field(default=True)
    nacos_instance_ip: str = Field(default="127.0.0.1")
    nacos_instance_port: int = Field(default=8000, ge=1, le=65535)
    nacos_username: str = Field(default="nacos")
    nacos_password: str = Field(default="")
    nacos_access_key: str = Field(default="")
    nacos_secret_key: str = Field(default="")

    @staticmethod
    def _split_unique_csv(value: str) -> List[str]:
        return list(dict.fromkeys(item.strip() for item in value.split(",") if item.strip()))

    @property
    def auth_admin_role_codes_set(self) -> set[str]:
        return set(self._split_unique_csv(self.auth_admin_role_codes))

    @property
    def auth_accepted_sys_codes(self) -> tuple[str, ...]:
        """Inbound SysCode values this deployment accepts (primary first)."""
        return tuple(
            dict.fromkeys([self.auth_sys_code.strip(), *self._split_unique_csv(self.auth_extra_sys_codes)])
        )

    @property
    def auth_platform_sys_codes_list(self) -> List[str]:
        """Outbound SysCode values tried in order against the platform auth service."""
        configured = self._split_unique_csv(self.auth_platform_sys_codes)
        if configured:
            return configured
        return [self.auth_platform_sys_code.strip()] if self.auth_platform_sys_code.strip() else []

    @property
    def sso_default_roles_set(self) -> set[str]:
        return set(self._split_unique_csv(self.sso_default_roles))

    @property
    def auth_mock_role_codes_set(self) -> set[str]:
        return set(self._split_unique_csv(self.auth_mock_role_codes))

    @property
    def auth_operation_admin_usernames_set(self) -> set[str]:
        return set(self._split_unique_csv(self.auth_operation_admin_usernames))

    @property
    def auth_operation_allowed_usertypes_set(self) -> set[str]:
        return set(self._split_unique_csv(self.auth_operation_allowed_usertypes))

    @property
    def auth_operation_allowed_usernames_set(self) -> set[str]:
        return set(self._split_unique_csv(self.auth_operation_allowed_usernames))

    @property
    def auth_operation_blocked_usernames_set(self) -> set[str]:
        return set(self._split_unique_csv(self.auth_operation_blocked_usernames))

    @property
    def trusted_gateway_networks_list(self) -> List[str]:
        return self._split_unique_csv(self.trusted_gateway_networks)

    @property
    def runtime_monitor_query_users_set(self) -> set[str]:
        return set(self._split_unique_csv(self.runtime_monitor_query_users))

    @property
    def company_oidc_scopes_list(self) -> List[str]:
        return self._split_unique_csv(self.company_oidc_scopes.replace(" ", ","))

    @property
    def nacos_server_addresses_list(self) -> List[str]:
        return self._split_unique_csv(self.nacos_server_addresses)

    @model_validator(mode="after")
    def validate_authentication_safety(self):
        if "*" in self.cors_origins_list:
            raise ValueError(
                "CORS_ORIGINS must not use '*' because credentialed CORS is enabled"
            )

        internal_host = self.social_worker_internal_host.strip().lower()
        if (
            internal_host not in {"127.0.0.1", "localhost", "::1"}
            and not (self.social_worker_internal_token or "").strip()
        ):
            raise ValueError(
                "SOCIAL_WORKER_INTERNAL_TOKEN is required when the worker "
                "internal API binds beyond loopback"
            )

        if self.environment.strip().lower() != "production":
            return self

        if self.auth_mode == "mock":
            raise ValueError("production cannot enable mock authentication")
        if not self.nacos_register_enabled:
            raise ValueError("production requires Nacos registration")
        if self.auth_mode != "operation" and not self.auth_service_url.strip():
            raise ValueError("production requires AUTH_SERVICE_URL")
        if not (self.share_signing_secret or "").strip():
            raise ValueError("production requires a share-signing secret")

        networks = set(self.trusted_gateway_networks_list)
        if not networks or networks.intersection({"*", "0.0.0.0/0", "::/0"}):
            raise ValueError("production requires a restricted trusted gateway network")
        return self

    # External API Endpoints
    station_api_base_url: str = Field(
        default="http://180.184.91.74:9095",
        description="Station and district query API base URL"
    )
    particulate_data_api_url: str = Field(
        default="http://180.184.91.74:9093",
        description="Particulate component data API URL"
    )

    # API Keys
    meteorological_api_key: Optional[str] = Field(
        default=None,
        description="Meteorological API key"
    )
    amap_public_key: Optional[str] = Field(
        default=None,
        description="AMap (Gaode) public API key"
    )

    # LLM Configuration
    llm_provider: str = Field(
        default="doubao",
        description="LLM provider: doubao, openai, anthropic, deepseek, minimax, mimo, agnes, bailian, scnet, scnet2, go, go2"
    )
    llm_context_window_tokens: int = Field(
        default=200000,
        description="上下文窗口大小（tokens）：token_budget_manager 压缩预算与 context_usage 指示器的单一事实源",
    )
    llm_model_budgets: Dict[str, Dict[str, int]] = Field(
        default={},
        description='Explicit provider/model token budgets, keyed by "provider/model" or model with context_window/input_limit/output_limit',
    )
    llm_model_budgets_use_builtin_profiles: bool = Field(
        default=True,
        description="未显式配置时按内置模型族档案估算窗口/输出上限；关闭后未知模型一律沿用 LLM_CONTEXT_WINDOW_TOKENS",
    )
    llm_agent_context_budget_enforced: bool = Field(
        default=False,
        description="启用 Agent 最终 LLM 候选请求的输入/输出预算硬校验；默认关闭以保持旧调用兼容",
    )
    llm_compact_summary_max_tokens: int = Field(
        default=8192, ge=1, description="上下文压缩摘要首轮最大输出 tokens",
    )
    llm_compact_summary_retry_max_tokens: int = Field(
        default=16384, ge=1, description="上下文压缩摘要重试最大输出 tokens",
    )
    doubao_api_key: Optional[str] = Field(default=None, description="Doubao-compatible gateway API key")
    doubao_base_url: str = Field(
        default="https://doubao.best/v1",
        description="Doubao OpenAI-compatible API base URL",
    )
    doubao_model: str = Field(
        default="gpt-5.6-luna",
        description="Default Doubao model used by Auto mode",
    )
    doubao_api_mode: str = Field(
        default="chat_completions",
        description="Doubao API protocol mode: chat_completions",
    )
    openai_api_key: Optional[str] = Field(default=None, description="OpenAI API key")
    openai_base_url: str = Field(
        default="https://api.openai.com/v1",
        description="OpenAI API base URL"
    )
    openai_model: str = Field(
        default="gpt-4-turbo-preview",
        description="OpenAI model name"
    )
    openai_api_mode: str = Field(
        default="chat_completions",
        description="OpenAI API protocol mode: chat_completions"
    )

    deepseek_api_key: Optional[str] = Field(default=None, description="DeepSeek API key")
    deepseek_base_url: str = Field(
        default="https://api.deepseek.com/v1",
        description="DeepSeek API base URL"
    )
    deepseek_model: str = Field(
        default="deepseek-v4-flash",
        description="DeepSeek model name"
    )
    deepseek_api_mode: str = Field(
        default="chat_completions",
        description="DeepSeek API protocol mode: anthropic_messages or chat_completions"
    )

    bailian_api_key: Optional[str] = Field(default=None, description="Alibaba Cloud Bailian Token Plan API key")
    bailian_base_url: str = Field(
        default="https://token-plan.cn-beijing.maas.aliyuncs.com/apps/anthropic",
        description="Alibaba Cloud Bailian Anthropic-compatible API base URL",
    )
    bailian_model: str = Field(
        default="qwen3.8-max",
        description="Default Bailian model used by Auto mode",
    )
    bailian_api_mode: str = Field(
        default="anthropic_messages",
        description="Bailian API protocol mode: anthropic_messages",
    )

    anthropic_api_key: Optional[str] = Field(default=None, description="Anthropic API key")
    anthropic_auth_token: Optional[str] = Field(default=None, description="Anthropic-compatible auth token")
    anthropic_base_url: Optional[str] = Field(default=None, description="Anthropic-compatible API base URL")
    anthropic_model: str = Field(
        default="claude-3-opus-20240229",
        description="Anthropic model name"
    )

    minimax_api_key: Optional[str] = Field(default=None, description="MiniMax API key")
    minimax_base_url: str = Field(
        default="https://api.minimaxi.com/v1",
        description="MiniMax OpenAI-compatible API base URL"
    )
    minimax_anthropic_base_url: str = Field(
        default="https://api.minimaxi.com/anthropic",
        description="MiniMax Anthropic-compatible API base URL"
    )
    minimax_model: str = Field(
        default="MiniMax-M3",
        description="MiniMax model name"
    )
    minimax_api_mode: str = Field(
        default="anthropic_messages",
        description="MiniMax API protocol mode: anthropic_messages or chat_completions"
    )

    mimo_api_key: Optional[str] = Field(default=None, description="Xiaomi Mimo API key")
    mimo_base_url: str = Field(
        default="https://api.xiaomimimo.com/anthropic",
        description="Xiaomi Mimo Anthropic-compatible API base URL"
    )
    mimo_model: str = Field(
        default="mimo-v2-pro",
        description="Xiaomi Mimo model name"
    )
    mimo_api_mode: str = Field(
        default="anthropic_messages",
        description="Mimo API protocol mode: anthropic_messages or chat_completions"
    )
    agnes_api_key: Optional[str] = Field(default=None, description="Agnes API key")
    agnes_base_url: str = Field(
        default="https://apihub.agnes-ai.com/v1",
        description="Agnes OpenAI-compatible API base URL"
    )
    agnes_model: str = Field(
        default="agnes-2.0-flash",
        description="Agnes model name"
    )
    agnes_api_mode: str = Field(
        default="chat_completions",
        description="Agnes API protocol mode: chat_completions"
    )
    go_api_key: Optional[str] = Field(default=None, description="OpenCode Go subscription API key")
    go_base_url: str = Field(
        default="https://opencode.ai/zen/go/v1",
        description="OpenCode Go OpenAI-compatible API base URL"
    )
    go_model: str = Field(
        default="deepseek-v4.1-flash",
        description="Default OpenCode Go model used by Flash tier"
    )
    go_api_mode: str = Field(
        default="chat_completions",
        description="OpenCode Go API protocol mode: chat_completions"
    )
    go2_api_key: Optional[str] = Field(default=None, description="Secondary OpenCode Go subscription API key (go2)")
    go2_base_url: str = Field(
        default="https://opencode.ai/zen/go/v1",
        description="Secondary OpenCode Go OpenAI-compatible API base URL"
    )
    go2_model: str = Field(
        default="deepseek-v4.1-flash",
        description="Default secondary OpenCode Go model used by Flash tier"
    )
    go2_api_mode: str = Field(
        default="chat_completions",
        description="Secondary OpenCode Go API protocol mode: chat_completions"
    )
    voice_mimo_base_url: str = Field(
        default="https://api.xiaomimimo.com/v1",
        description="Xiaomi Mimo OpenAI-compatible base URL for ASR/TTS"
    )
    voice_asr_model: str = Field(
        default="mimo-v2.5-asr",
        description="Voice ASR model name"
    )
    voice_tts_model: str = Field(
        default="mimo-v2.5-tts",
        description="Voice TTS model name"
    )
    voice_tts_voice: str = Field(
        default="冰糖",
        description="Default TTS voice"
    )
    voice_asr_timeout_seconds: float = Field(
        default=30.0,
        description="Timeout in seconds for voice ASR requests"
    )
    voice_realtime_api_key: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices(
            "SOCIAL_APP_ASR_API_KEY",
            "KNOWLEDGE_RERANK_API_KEY",
            "BAILIAN_API_KEY",
        ),
        description="Alibaba Cloud realtime ASR API key (server-side only)",
    )
    voice_realtime_model: str = Field(
        default="qwen-audio-3.0-asr-flash-streaming",
        validation_alias=AliasChoices("SOCIAL_APP_ASR_MODEL", "BAILIAN_ASR_MODEL"),
        description="Alibaba Cloud realtime ASR model",
    )
    voice_realtime_ws_url: str = Field(
        default="wss://dashscope.aliyuncs.com/api-ws/v1/inference",
        validation_alias="SOCIAL_APP_ASR_WS_URL",
        description="Alibaba Cloud realtime ASR WebSocket endpoint",
    )
    voice_realtime_workspace_id: Optional[str] = Field(
        default=None,
        validation_alias="BAILIAN_WORKSPACE_ID",
        description="Optional Beijing Model Studio workspace ID",
    )
    voice_tts_timeout_seconds: float = Field(
        default=45.0,
        description="Timeout in seconds for voice TTS requests"
    )

    scnet_api_key: Optional[str] = Field(default=None, description="Sugon SCNET token-plan API key")
    scnet_base_url: str = Field(
        default="https://api.scnet.cn/api/llm/anthropic",
        description="Sugon SCNET Anthropic-compatible API base URL"
    )
    scnet_disable_thinking: bool = Field(
        default=True,
        description=(
            "Disable thinking mode for SCNET Qwen models (thinking: disabled via "
            "Anthropic protocol). SCNET enables thinking by default and Qwen3 "
            "occasionally generates 20k+ char reasoning (observed 289s turns), "
            "which blows per-node wall-clock budgets. Verified 200 with tools "
            "and thinking-block history on 2026-10-04."
        )
    )
    go_disable_thinking: bool = Field(
        default=True,
        description=(
            "Enable tiered thinking policy for Go/Go2 gateways: flash models and subagents disable thinking, PRO models keep gateway-default thinking."
        ),
    )
    scnet_model: str = Field(
        default="Qwen3.8-Max",
        description="Sugon SCNET model name"
    )
    scnet_api_mode: str = Field(
        default="anthropic_messages",
        description="SCNET API protocol mode: anthropic_messages or chat_completions"
    )
    scnet2_api_key: Optional[str] = Field(default=None, description="Second Sugon SCNET token-plan API key (scnet2)")
    scnet2_base_url: str = Field(
        default="https://api.scnet.cn/api/llm/anthropic",
        description="Second Sugon SCNET Anthropic-compatible API base URL"
    )
    scnet2_disable_thinking: bool = Field(
        default=True,
        description="Disable thinking mode for the second SCNET token plan; same policy rationale as SCNET_DISABLE_THINKING"
    )
    scnet2_model: str = Field(
        default="DeepSeek-V4.1-Flash",
        description="Second Sugon SCNET model name"
    )
    scnet2_api_mode: str = Field(
        default="anthropic_messages",
        description="Second SCNET API protocol mode: anthropic_messages or chat_completions"
    )

    # 报告模式配置
    report_mode_max_tokens: int = Field(
        default=8000,
        description="Max tokens for report mode (generate DOCX reports)"
    )

    # Anthropic Format Configuration (V3 - Anthropic native only)
    # 所有端点从环境变量读取，不再使用硬编码默认值
    anthropic_compatible_endpoints: Dict[str, str] = Field(
        default={},  # 空字典，强制从环境变量读取
        description="Providers with Anthropic-compatible endpoints (从环境变量读取)"
    )

    # LLM Temperature Configuration
    llm_temperature: float = Field(
        default=0.3,
        description="Default temperature for LLM generation"
    )
    llm_global_max_concurrency: int = Field(
        default=2,
        description="Concurrent LLM request limit per provider/model pool"
    )
    agent_detached_runs_enabled: bool = Field(
        default=True,
        description="Keep agent runs alive after the web client disconnects (requires Redis); set AGENT_DETACHED_RUNS_ENABLED=0 to fall back to legacy inline streaming",
    )
    agent_detached_run_max_seconds: int = Field(
        default=3600,
        ge=60,
        description="Wall-clock guard for detached agent runs; the run is interrupted when exceeded",
    )
    agent_question_timeout_seconds: int = Field(
        default=300,
        ge=1,
        le=1800,
        description="How long an opted-in workbench run waits for a structured answer",
    )
    llm_request_timeout_seconds: float = Field(
        default=180.0,
        description="Timeout in seconds for LLM provider requests"
    )
    llm_connect_timeout_seconds: float = Field(
        default=10.0,
        description="TCP/TLS connect timeout for LLM provider requests"
    )
    llm_first_token_timeout_seconds: float = Field(
        default=45.0,
        description="Max silent wait for the first streaming chunk from an LLM provider; also the per-chunk idle gap for streams"
    )
    llm_chat_completions_stream_collect: bool = Field(
        default=True,
        description=(
            "Run Chat Completions 'non-streaming' calls as streaming requests aggregated "
            "locally. Gateways that time out on the first upstream byte (6s observed) "
            "otherwise fail every long non-streaming generation."
        )
    )
    llm_fresh_tool_result_budget_chars: int = Field(
        default=48_000,
        description="Char budget for projecting the current run's raw tool results into LLM history; lower values cut per-round latency for multi-iteration agents"
    )
    llm_fresh_tool_result_single_max_chars: int = Field(
        default=24_000,
        description="Per-result char cap above which a tool result falls back to its compacted history form instead of verbatim projection"
    )
    llm_extra_headers: str = Field(
        default="",
        description=(
            "JSON object of extra HTTP headers appended to chat_completions "
            "requests, e.g. '{\"jcmp-token\":\"...\"}' for gated intranet "
            "gateways. Ignored in anthropic_messages mode."
        ),
    )
    llm_fallbacks: str = Field(
        default="doubao/gpt-5.6-luna,bailian/qwen3.8-max,deepseek/deepseek-v4-pro",
        description="Comma-separated fallback models, e.g. bailian/qwen3.8-max"
    )
    llm_flash_models: str = Field(
        default="doubao/gpt-5.6-luna,bailian/deepseek-v4-flash-0731,deepseek/deepseek-v4-flash",
        description=(
            "Deprecated (2026-10): tiers share the primary model chain; "
            "flash/pro now only toggle thinking. Kept for env-file compatibility."
        ),
    )
    llm_pro_models: str = Field(
        default="bailian/deepseek-v4-pro,deepseek/deepseek-v4-pro",
        description=(
            "Deprecated (2026-10): tiers share the primary model chain; "
            "flash/pro now only toggle thinking. Kept for env-file compatibility."
        ),
    )
    knowledge_base_llm_model_tier: Literal["auto", "flash", "pro"] = Field(
        default="flash",
        description="Model tier used for knowledge-base LLM document parsing",
    )
    llm_failover_cooldown_seconds: int = Field(
        default=60,
        description="Cooldown seconds for transiently failing LLM providers"
    )
    llm_failover_cooldown_max_seconds: int = Field(
        default=900,
        description=(
            "Exponential backoff cap for LLM provider cooldowns "
            "(60s base doubles per consecutive failure: 60/120/240/480/900)"
        ),
    )
    llm_failover_streak_decay_seconds: int = Field(
        default=1800,
        description=(
            "Consecutive-failure streak resets after this quiet window, "
            "returning the cooldown to the base duration"
        ),
    )
    runtime_monitor_query_users: str = Field(
        default="",
        description=(
            "CSV of user ids/usernames allowed to query runtime anomalies "
            "from interactive (non-scheduled-task) sessions; empty disables "
            "the interactive path entirely"
        ),
    )
    monitor_report_owner: str = Field(
        default="",
        description=(
            "User id whose assistant inbox receives watchdog monitor reports "
            "(hourly inspection + realtime diagnosis); empty disables "
            "assistant routing and submit_monitor_report refuses delivery"
        ),
    )
    monitor_report_session_title: str = Field(
        default="后台运行通报",
        description="Conversation title for the deterministic monitor-report assistant session",
    )
    maintenance_daemon_url: str = Field(
        default="http://host.docker.internal:8013",
        description="Host maintenance daemon base URL (restart/snapshot/rollback)",
    )
    maintenance_daemon_token: str = Field(
        default="",
        description=(
            "Shared token for the maintenance daemon; empty disables all "
            "service-level operations (restart_service reports unavailable)"
        ),
    )
    source_repair_allowed_dirs: str = Field(
        default="",
        description=(
            "CSV of project-relative source dirs the source-repair task tag "
            "may modify (e.g. 'backend/app/fetchers,backend/app/tools'); "
            "empty disables source repair entirely. config/.env/deploy stay "
            "hard-denied regardless"
        ),
    )

    ops_attachment_root: Optional[str] = Field(default=None, description="Local root used to resolve /WebFiles attachments")
    attachment_root: Optional[str] = Field(default=None, description="Fallback local attachment root")
    ops_attachment_base_url: Optional[str] = Field(default=None, description="Base URL used to resolve /WebFiles attachments")
    attachment_base_url: Optional[str] = Field(default=None, description="Fallback attachment base URL")

    # 阿里云OCR配置
    aliyun_ocr_access_key_id: Optional[str] = Field(
        default=None,
        description="Alibaba Cloud OCR AccessKey ID"
    )
    aliyun_ocr_access_key_secret: Optional[str] = Field(
        default=None,
        description="Alibaba Cloud OCR AccessKey Secret"
    )

    # Redis Configuration
    redis_host: str = Field(default="localhost", description="Redis host")
    redis_port: int = Field(default=6379, description="Redis port")
    redis_db: int = Field(default=0, description="Redis database number")
    redis_password: Optional[str] = Field(default=None, description="Redis password")
    redis_ssl: bool = Field(
        default=False,
        description="Use TLS for Redis (rediss://); enable after the server enables tls-port",
    )
    agent_steering_redis_prefix: str = Field(
        default="suyuan:agent:steering",
        description="Redis key prefix for cross-worker active-run steering",
    )
    agent_steering_ttl_seconds: int = Field(
        default=7200,
        ge=60,
        description="TTL for active-run steering metadata and pending inputs",
    )
    workbench_view_receipt_redis_prefix: str = Field(
        default="suyuan:agent:workbench-view",
        description="Redis key prefix for same-turn workbench view receipts",
    )
    workbench_view_receipt_timeout_seconds: float = Field(
        default=5.0,
        ge=0.0,
        le=30.0,
        description="Default wait for a browser workbench view receipt before the next model call",
    )
    agent_escalation_timeout_seconds: float = Field(
        default=600.0,
        ge=5,
        description="Workflow sub-agent escalate: wait for user answer before proceeding on best judgment",
    )
    agent_escalation_max_per_node: int = Field(
        default=3,
        ge=1,
        description="Workflow sub-agent escalate: max clarification questions per node attempt",
    )

    # Cache TTL (seconds)
    cache_ttl_config: int = Field(default=3600, description="Config cache TTL")
    cache_ttl_analysis: int = Field(default=1800, description="Analysis cache TTL")
    cache_ttl_weather: int = Field(default=600, description="Weather cache TTL")

    # Data Registry Configuration
    data_registry_dir: str = Field(
        default="backend_data_registry",
        description="Relative or absolute path for structured data registry storage"
    )

    # Analysis Parameters
    nearby_stations_radius_km: float = Field(
        default=20.0,
        description="Nearby stations search radius in kilometers"
    )
    nearby_stations_max_results: int = Field(
        default=5,
        description="Maximum number of nearby stations to fetch"
    )
    sector_half_angle: float = Field(
        default=11.25,
        description="Wind sector half angle in degrees"
    )

    # Retry Configuration
    max_retries: int = Field(default=2, description="Maximum retry attempts")
    retry_interval_ms: int = Field(default=500, description="Retry interval in milliseconds")
    request_timeout_seconds: int = Field(default=30, description="HTTP request timeout")
    vocs_api_timeout_seconds: int = Field(default=120, description="VOCs API timeout (2 minutes for large data queries)")

    # Tender Information Fetcher Configuration
    tender_fetcher_enabled: bool = Field(
        default=True,
        description="Enable scheduled monthly Zhiliao tender ingestion"
    )
    tender_monthly_schedule: str = Field(
        default="30 3 1 * *",
        description="Previous-month winning notices, Asia/Shanghai, first day at 03:30",
    )
    tender_fetcher_schedule: str = Field(
        default="30 2 * * *",
        description="Cron schedule for tender information fetcher"
    )
    tender_keywords: str = Field(
        default="生态环境局,环境监测中心,生态环境厅,环境监测站,生态环境分局,环境监控中心,污染源在线监控,空气自动站,大气监测,大气污染防控,VOCs走航,噪声自动监测",
        description="Comma-separated tender search keywords"
    )
    tender_notice_types: str = Field(
        default="tender,winning_bid",
        description="Comma-separated tender notice types"
    )
    tender_max_pages: int = Field(
        default=0,
        description="Qianlima pages to crawl; 0 means complete target-date crawl"
    )
    qianlima_base_url: str = Field(
        default="https://www.qianlima.com",
        description="Qianlima base URL"
    )
    qianlima_storage_state: str = Field(
        default="backend_data_registry/tenders/qianlima_storage_state.json",
        description="Qianlima Playwright storage state path"
    )
    qianlima_username: Optional[str] = Field(
        default=None,
        description="Qianlima username for optional login"
    )
    qianlima_password: Optional[str] = Field(
        default=None,
        description="Qianlima password for optional login"
    )
    qianlima_accounts: Optional[str] = Field(
        default=None,
        description="Comma-separated Qianlima account pool: username:password,..."
    )
    qianlima_proxy_server: Optional[str] = Field(
        default=None,
        description="Proxy server for Qianlima detail browser requests"
    )
    qianlima_proxy_username: Optional[str] = Field(
        default=None,
        description="Proxy username for Qianlima detail browser requests"
    )
    qianlima_proxy_password: Optional[str] = Field(
        default=None,
        description="Proxy password for Qianlima detail browser requests"
    )
    qianlima_ssh_proxy_host: Optional[str] = Field(
        default=None,
        description="SSH host used to create a temporary SOCKS5 proxy for Qianlima search"
    )
    qianlima_ssh_proxy_port: int = Field(
        default=22,
        description="SSH port used to create a temporary SOCKS5 proxy for Qianlima search"
    )
    qianlima_ssh_proxy_username: str = Field(
        default="root",
        description="SSH username used for the Qianlima search proxy"
    )
    qianlima_ssh_proxy_password: Optional[str] = Field(
        default=None,
        description="SSH password used for the Qianlima search proxy"
    )
    qianlima_ssh_proxy_key_path: Optional[str] = Field(
        default=None,
        description="Optional SSH private key path used for the Qianlima search proxy"
    )
    qianlima_detail_ssh_proxy_host: Optional[str] = Field(
        default=None,
        description="SSH host used to create a temporary SOCKS5 proxy for Qianlima detail fetching"
    )
    qianlima_detail_ssh_proxy_port: int = Field(
        default=22,
        description="SSH port used to create a temporary SOCKS5 proxy for Qianlima detail fetching"
    )
    qianlima_detail_ssh_proxy_username: str = Field(
        default="root",
        description="SSH username used for the Qianlima detail proxy"
    )
    qianlima_detail_ssh_proxy_password: Optional[str] = Field(
        default=None,
        description="SSH password used for the Qianlima detail proxy"
    )
    qianlima_detail_ssh_proxy_key_path: Optional[str] = Field(
        default=None,
        description="Optional SSH private key path used for the Qianlima detail proxy"
    )
    tender_llm_api_key: Optional[str] = Field(
        default=None,
        description="OpenAI-compatible API key for tender LLM screening and extraction"
    )
    tender_llm_base_url: Optional[str] = Field(
        default=None,
        description="OpenAI-compatible base URL for tender LLM"
    )
    tender_llm_model: Optional[str] = Field(
        default=None,
        description="Model name for tender LLM"
    )
    tender_llm_concurrency: int = Field(
        default=5,
        description="Max concurrent tender LLM detail requests for the primary provider"
    )
    tender_secondary_llm_api_key: Optional[str] = Field(
        default=None,
        description="OpenAI-compatible API key for secondary tender detail LLM"
    )
    tender_secondary_llm_base_url: Optional[str] = Field(
        default=None,
        description="OpenAI-compatible base URL for secondary tender detail LLM"
    )
    tender_secondary_llm_model: str = Field(
        default="qwen3.6-flash",
        description="Model name for secondary tender screening and detail LLM"
    )
    tender_secondary_llm_concurrency: int = Field(
        default=5,
        description="Max concurrent tender LLM detail requests for the secondary provider"
    )
    tender_sources: str = Field(
        default="qianlima",
        description="Comma-separated tender sources, e.g. qianlima,zhiliaobiaoxun,jianyu360"
    )
    ggzy_platforms: str = Field(
        default="浙江,四川,海南",
        description="Enabled provincial public-resource platforms (comma-separated provinces)"
    )
    zhiliao_ai_api_key: Optional[str] = Field(
        default=None,
        description="知了标讯AI开放平台 API Key (ai.zhiliaobiaoxun.com)"
    )
    zhiliao_ai_base_url: str = Field(
        default="https://mcp-server.zhiliaobiaoxun.com/api_v2",
        description="知了标讯AI开放平台 API base URL"
    )
    zhiliao_base_url: str = Field(
        default="https://api-service-zhiliao.bailian-ai.com",
        description="知了标讯 API base URL"
    )
    zhiliao_cookie: Optional[str] = Field(
        default=None,
        description="登录后知了标讯 Cookie，用于历史搜索和详情"
    )
    zhiliao_username: Optional[str] = Field(
        default=None, description="知了标讯账号（手机号）"
    )
    zhiliao_password: Optional[str] = Field(
        default=None, description="知了标讯密码（明文，登录时做 MD5）"
    )
    jianyu_cookie: Optional[str] = Field(
        default=None,
        description="登录后剑鱼标讯 Cookie"
    )
    jianyu_username: Optional[str] = Field(
        default=None, description="剑鱼标讯账号"
    )
    jianyu_password: Optional[str] = Field(
        default=None, description="剑鱼标讯密码"
    )

    # SQL Server Configuration (History Database)
    sqlserver_host: str = Field(
        default="180.184.30.94",
        description="SQL Server host"
    )
    sqlserver_port: int = Field(
        default=1433,
        description="SQL Server port"
    )
    sqlserver_database: str = Field(
        default="XcAiDb",
        description="SQL Server database name"
    )
    sqlserver_user: str = Field(
        default="sa",
        description="SQL Server username"
    )
    sqlserver_password: str = Field(
        default="",
        description="SQL Server password"
    )
    sqlserver_driver: str = Field(
        default="ODBC Driver 17 for SQL Server",
        description="SQL Server ODBC driver name",
    )
    sqlserver_encrypt: str = Field(
        default="no",
        description="ODBC Encrypt flag: yes/no/strict; set yes once the server TLS is verified",
    )
    sqlserver_trust_server_certificate: str = Field(
        default="yes",
        description="Trust server cert without validation; set no after installing a CA-signed cert",
    )

    # 遗留配置（LEGACY，待清理）：以下 crawler_mysql_* / bigdata_sqlserver_* /
    # ops_sqlserver_* 三段原服务于已删除的 execute_crawler_sql_query /
    # execute_bigdata_sql_query 等工具；这些工具已合并进
    # execute_postgres_sql_query（双库 bigdata_system + sound_data），当前仓库内
    # 无任何代码或环境变量引用。暂予保留以免影响既有部署/文档引用，后续统一删除。
    # DataCrawler MySQL Configuration (LEGACY, unused)
    crawler_mysql_host: str = Field(
        default="127.0.0.1",
        description="DataCrawler MySQL host"
    )
    crawler_mysql_port: int = Field(
        default=13307,
        description="DataCrawler MySQL port"
    )
    crawler_mysql_user: str = Field(
        default="root",
        description="DataCrawler MySQL username"
    )
    crawler_mysql_password: str = Field(
        default="",
        description="DataCrawler MySQL password"
    )
    crawler_mysql_database: str = Field(
        default="DataCrawler",
        description="DataCrawler MySQL database name"
    )

    @property
    def crawler_mysql_url(self) -> str:
        """SQLAlchemy URL for the crawler MySQL database (aiomysql async driver)."""
        from urllib.parse import quote

        return (
            "mysql+aiomysql://"
            f"{quote(self.crawler_mysql_user)}:{quote(self.crawler_mysql_password)}"
            f"@{self.crawler_mysql_host}:{self.crawler_mysql_port}"
            f"/{self.crawler_mysql_database}?charset=utf8mb4"
        )

    # Big_Data SQL Server Configuration (LEGACY, unused；企业运输管控平台，大数据局对接库)
    bigdata_sqlserver_host: str = Field(
        default="222.143.158.143",
        description="Big_Data SQL Server host"
    )
    bigdata_sqlserver_port: int = Field(
        default=20125,
        description="Big_Data SQL Server port"
    )
    bigdata_sqlserver_user: str = Field(
        default="dsj",
        description="Big_Data SQL Server username"
    )
    bigdata_sqlserver_password: str = Field(
        default="",
        description="Big_Data SQL Server password"
    )
    bigdata_sqlserver_database: str = Field(
        default="Big_Data",
        description="Big_Data SQL Server database name"
    )
    bigdata_sqlserver_driver: str = Field(
        default="ODBC Driver 17 for SQL Server",
        description="Big_Data SQL Server ODBC driver name",
    )
    bigdata_sqlserver_encrypt: str = Field(
        default="no",
        description="Big_Data ODBC Encrypt flag",
    )
    bigdata_sqlserver_trust_server_certificate: str = Field(
        default="yes",
        description="Big_Data trust server cert flag",
    )

    @property
    def bigdata_sqlserver_connection_string(self) -> str:
        """ODBC connection string for the Big_Data SQL Server instance."""
        return (
            f"DRIVER={{{self.bigdata_sqlserver_driver}}};"
            f"SERVER={self.bigdata_sqlserver_host},{self.bigdata_sqlserver_port};"
            f"DATABASE={self.bigdata_sqlserver_database};"
            f"UID={self.bigdata_sqlserver_user};"
            f"PWD={{{self.bigdata_sqlserver_password}}};"
            f"Encrypt={self.bigdata_sqlserver_encrypt};"
            f"TrustServerCertificate={self.bigdata_sqlserver_trust_server_certificate};"
        )

    @property
    def sqlserver_connection_string(self) -> str:
        """
        Construct SQL Server connection string.

        Note: Password is wrapped in braces to handle special characters
        like #, ?, $, etc. that have special meaning in ODBC connection strings.
        """
        return (
            f"DRIVER={{{self.sqlserver_driver}}};"
            f"SERVER={self.sqlserver_host},{self.sqlserver_port};"
            f"DATABASE={self.sqlserver_database};"
            f"UID={self.sqlserver_user};"
            f"PWD={{{self.sqlserver_password}}};"
            f"Encrypt={self.sqlserver_encrypt};"
            f"TrustServerCertificate={self.sqlserver_trust_server_certificate};"
        )

    # Operations (work order) SQL Server Configuration (LEGACY, unused).
    # 每个字段未配置时逐项回退到通用 sqlserver_* 配置；仅
    # ops_sqlserver_database 固定默认 AirPollutionAnalysis（与历史行为一致），
    # 这样在未配置 OPS_SQLSERVER_* 的部署上连接串与旧行为完全相同。
    ops_sqlserver_host: Optional[str] = Field(
        default=None,
        description="Operations SQL Server host; falls back to sqlserver_host when unset",
    )
    ops_sqlserver_port: Optional[int] = Field(
        default=None,
        description="Operations SQL Server port; falls back to sqlserver_port when unset",
    )
    ops_sqlserver_database: str = Field(
        default="AirPollutionAnalysis",
        description="Operations SQL Server database name"
    )
    ops_sqlserver_user: Optional[str] = Field(
        default=None,
        description="Operations SQL Server username; falls back to sqlserver_user when unset",
    )
    ops_sqlserver_password: Optional[str] = Field(
        default=None,
        description="Operations SQL Server password; falls back to sqlserver_password when unset",
    )
    ops_sqlserver_driver: Optional[str] = Field(
        default=None,
        description="Operations SQL Server ODBC driver; falls back to sqlserver_driver when unset",
    )
    ops_sqlserver_encrypt: Optional[str] = Field(
        default=None,
        description="Operations ODBC Encrypt flag; falls back to sqlserver_encrypt when unset",
    )
    ops_sqlserver_trust_server_certificate: Optional[str] = Field(
        default=None,
        description="Operations trust server cert flag; falls back when unset",
    )

    @property
    def ops_sqlserver_connection_string(self) -> str:
        """ODBC connection string for the operations (work order) SQL Server."""
        return (
            f"DRIVER={{{self.ops_sqlserver_driver or self.sqlserver_driver}}};"
            f"SERVER={self.ops_sqlserver_host or self.sqlserver_host},{self.ops_sqlserver_port or self.sqlserver_port};"
            f"DATABASE={self.ops_sqlserver_database};"
            f"UID={self.ops_sqlserver_user or self.sqlserver_user};"
            f"PWD={{{self.ops_sqlserver_password or self.sqlserver_password}}};"
            f"Encrypt={self.ops_sqlserver_encrypt or self.sqlserver_encrypt};"
            f"TrustServerCertificate={self.ops_sqlserver_trust_server_certificate or self.sqlserver_trust_server_certificate};"
        )

    @property
    def ops_sqlserver_configured(self) -> bool:
        """True when the deployment points operations tools at a dedicated SQL Server."""
        return bool(self.ops_sqlserver_host)

    # Query Template Configuration
    query_template_city_pollutant: str = Field(
        default="{city}市{pollutant}小时平均浓度，时间为{start_time}至{end_time}",
        description="City-level pollutant query template"
    )
    query_template_station_pollutant: str = Field(
        default="{station_name}站点的小时{pollutant}污染物浓度，时间为{start_time}至{end_time}",
        description="Station-level pollutant query template"
    )

    # Social worker internal API (App broadcast web->worker transport).
    # The chat-channel platform (personal WeChat / QQ) is retired.
    social_worker_internal_host: str = Field(
        default="127.0.0.1",
        description="Host for the worker-only social account internal API"
    )
    social_worker_internal_port: int = Field(
        default=8011,
        description="Port for the worker-only social account internal API"
    )
    social_worker_internal_url: str = Field(
        default="http://127.0.0.1:8011",
        description="Base URL used by web processes to reach the social worker internal API"
    )
    social_worker_internal_token: str = Field(
        default="",
        description="Shared token for web-to-worker social account API calls"
    )

    # Unified mobile push service.  The application only deals with provider
    # neutral device identifiers (CID); vendor-specific offline channels stay
    # inside the selected push provider.
    push_provider: str = Field(
        default="none",
        description="Unified push provider: none or getui",
    )
    push_getui_app_id: str = Field(default="")
    push_getui_app_key: str = Field(default="")
    push_getui_master_secret: str = Field(default="")
    push_getui_base_url: str = Field(default="https://restapi.getui.com/v2")
    push_timeout_seconds: float = Field(default=15.0, gt=1, le=120)
    push_offline_ttl_ms: int = Field(default=86400000, ge=0, le=259200000)

    # WeCom (企业微信) external-contact channel.  Delivery targets are app
    # accounts; the account-to-external_userid binding lives in the social
    # directory (wecom_bindings.json).  Group-msg tasks are confirmed by the
    # operator member inside the WeCom app (platform design).  Empty
    # token/AES key keeps the callback path closed at the gateway.
    wecom_enabled: bool = Field(
        default=False,
        description="Enable the WeCom external-contact push channel",
    )
    wecom_corpid: str = Field(default="")
    wecom_contact_secret: str = Field(
        default="",
        description="Secret of the 客户联系 (external contact) app for API calls",
    )
    wecom_default_member: str = Field(
        default="",
        description="Operator member userid used for bind QR codes and group-msg sender fallback",
    )
    wecom_token: str = Field(
        default="",
        description="Callback signature token; empty = callback closed",
    )
    wecom_aes_key: str = Field(
        default="",
        description="43-char EncodingAESKey for callback encryption; empty = callback closed",
    )
    wecom_api_prefix: str = Field(default="/api/wecom")
    wecom_timeout_seconds: float = Field(default=15.0, gt=1, le=120)

    @property
    def redis_url(self) -> str:
        """Construct Redis URL."""
        scheme = "rediss" if self.redis_ssl else "redis"
        auth = f":{self.redis_password}" if self.redis_password else ""
        return f"{scheme}://{auth}@{self.redis_host}:{self.redis_port}/{self.redis_db}" if auth else (
            f"{scheme}://{self.redis_host}:{self.redis_port}/{self.redis_db}"
        )

    def get_llm_config(self) -> dict:
        """Get LLM configuration based on provider."""
        if self.llm_provider == "openai":
            return {
                "provider": "openai",
                "api_key": self.openai_api_key,
                "base_url": self.openai_base_url,
                "model": self.openai_model,
                "api_mode": self.openai_api_mode,
            }
        elif self.llm_provider == "doubao":
            return {
                "provider": "doubao",
                "api_key": self.doubao_api_key,
                "base_url": self.doubao_base_url,
                "model": self.doubao_model,
                "api_mode": self.doubao_api_mode,
            }
        elif self.llm_provider == "deepseek":
            return {
                "provider": "deepseek",
                "api_key": self.deepseek_api_key,
                "base_url": self.deepseek_base_url,
                "model": self.deepseek_model,
                "api_mode": self.deepseek_api_mode,
            }
        elif self.llm_provider == "bailian":
            return {
                "provider": "bailian",
                "api_key": self.bailian_api_key,
                "base_url": self.bailian_base_url,
                "model": self.bailian_model,
                "api_mode": self.bailian_api_mode,
            }
        elif self.llm_provider == "anthropic":
            return {
                "provider": "anthropic",
                "api_key": self.anthropic_api_key,
                "model": self.anthropic_model,
            }
        elif self.llm_provider == "minimax":
            return {
                "provider": "minimax",
                "api_key": self.minimax_api_key,
                "base_url": self.minimax_base_url,
                "model": self.minimax_model,
                "api_mode": self.minimax_api_mode,
            }
        elif self.llm_provider == "mimo":
            return {
                "provider": "mimo",
                "api_key": self.mimo_api_key,
                "base_url": self.mimo_base_url,
                "model": self.mimo_model,
                "api_mode": self.mimo_api_mode,
            }
        elif self.llm_provider == "agnes":
            return {
                "provider": "agnes",
                "api_key": self.agnes_api_key or self.tender_secondary_llm_api_key,
                "base_url": self.agnes_base_url,
                "model": self.agnes_model,
                "api_mode": self.agnes_api_mode,
            }
        elif self.llm_provider == "go":
            return {
                "provider": "go",
                "api_key": self.go_api_key,
                "base_url": self.go_base_url,
                "model": self.go_model,
                "api_mode": self.go_api_mode,
            }
        elif self.llm_provider == "scnet":
            return {
                "provider": "scnet",
                "api_key": self.scnet_api_key,
                "base_url": self.scnet_base_url,
                "model": self.scnet_model,
                "api_mode": self.scnet_api_mode,
            }
        elif self.llm_provider == "scnet2":
            return {
                "provider": "scnet2",
                "api_key": self.scnet2_api_key,
                "base_url": self.scnet2_base_url,
                "model": self.scnet2_model,
                "api_mode": self.scnet2_api_mode,
            }
        else:
            raise ValueError(f"Unsupported LLM provider: {self.llm_provider}")


# Global settings instance
settings = Settings()

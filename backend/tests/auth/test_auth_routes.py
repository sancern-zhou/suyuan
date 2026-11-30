from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.models import CurrentUser
from app.auth.routes import get_auth_settings, router
from config.settings import Settings


def _client(settings: Settings) -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_auth_settings] = lambda: settings
    return TestClient(app)


def _authenticated_client(settings: Settings, user: CurrentUser) -> TestClient:
    app = FastAPI()

    @app.middleware("http")
    async def inject_user(request, call_next):
        request.state.current_user = user
        return await call_next(request)

    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_auth_settings] = lambda: settings
    return TestClient(app)


def test_company_runtime_config_exposes_only_safe_mode_fields():
    settings = Settings(
        _env_file=None,
        auth_mode="company",
        auth_service_url="http://secret-internal-auth/api",
    )

    response = _client(settings).get("/api/auth/runtime-config")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"authMode": "company", "sysCode": "SUYUAN"}
    assert "secret-internal-auth" not in response.text


def test_mock_runtime_config_returns_the_stable_administrator():
    settings = Settings(
        _env_file=None,
        auth_mode="mock",
        auth_mock_user_id="local-developer",
        auth_mock_username="local-developer",
        auth_mock_display_name="本地开发用户",
        auth_mock_role_codes="viewer",
    )

    response = _client(settings).get("/api/auth/runtime-config")

    assert response.status_code == 200
    assert response.json() == {
        "authMode": "mock",
        "sysCode": "SUYUAN",
        "mockUser": {
            "id": "local-developer",
            "userName": "local-developer",
            "name": "本地开发用户",
            "roleCodes": ["SUYUAN_ADMIN", "viewer"],
            "isAdmin": True,
            "sysCode": "SUYUAN",
            "authSource": "mock",
        },
    }


def test_current_user_endpoint_exposes_the_platform_resolved_identity():
    settings = Settings(_env_file=None, auth_mode="company")
    user = CurrentUser(
        id="1",
        username="ScGuanLy",
        display_name="超级管理员",
        role_codes=("cnemc",),
        is_admin=True,
        sys_code="NOISE",
        auth_source="company",
    )

    response = _authenticated_client(settings, user).get("/api/auth/current-user")

    assert response.status_code == 200
    assert response.json() == {
        "id": "1",
        "userName": "ScGuanLy",
        "name": "超级管理员",
        "roleCodes": ["cnemc"],
        "isAdmin": True,
        "sysCode": "NOISE",
        "authSource": "company",
    }

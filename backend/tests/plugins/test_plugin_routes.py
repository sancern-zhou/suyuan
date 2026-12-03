"""插件启用接口：项目默认 + 用户覆盖，冲突返回 409 并说明原因（设计 §10.1）。"""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent.plugins.models import (
    HOST_TOOL_SCHEMA_TOTAL_CAP,
    AvailablePlugin,
    PluginCatalog,
    PluginManifest,
    UnavailablePlugin,
    UnavailableReason,
)
from app.api import plugin_routes
from app.auth.dependencies import require_current_user


def _plugin(plugin_id, *, requires=(), base_enabled=True, risk="read", chars=100):
    manifest = PluginManifest.model_validate(
        {
            "id": plugin_id,
            "name": f"{plugin_id}-名称",
            "description": "测试插件",
            "version": 1,
            "risk": risk,
            "tools": {"resident": [f"{plugin_id}_tool"]},
            "requires": list(requires),
            "default_enabled": base_enabled,
        }
    )
    return AvailablePlugin(
        manifest=manifest,
        source="shared",
        extended=False,
        resident=(f"{plugin_id}_tool",),
        deferred=(),
        resident_schema_chars=chars,
        base_enabled=base_enabled,
    )


def _catalog(*plugins, unavailable=()):
    return PluginCatalog(host_modes=("assistant",), plugins=tuple(plugins), unavailable=tuple(unavailable))


@pytest.fixture
def client(monkeypatch):
    state = SimpleNamespace(
        catalog=PluginCatalog((), (), ()),
        overrides={},
        saved=[],
        preference_loads=0,
        base_chars=1_000,
    )

    class Manager:
        def __init__(self, memory_id):
            state.preference_loads += 1
            state.last_memory_id = memory_id

        def get_plugin_overrides(self):
            return dict(state.overrides)

        def set_plugin_enabled(self, plugin_id, enabled):
            state.overrides[plugin_id] = enabled
            state.saved.append((plugin_id, enabled))

    monkeypatch.setattr(plugin_routes, "load_plugin_catalog", lambda project_id: state.catalog)
    monkeypatch.setattr(plugin_routes, "UserPreferences", Manager)
    monkeypatch.setattr(plugin_routes, "web_assistant_memory_id", lambda user: "memory-1")
    monkeypatch.setattr(plugin_routes, "host_base_schema_chars", lambda mode: state.base_chars)
    app = FastAPI()
    app.include_router(plugin_routes.router)
    app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id="u1")
    state.http = TestClient(app)
    return state


def _item(response, plugin_id):
    return next(item for item in response.json()["data"]["plugins"] if item["id"] == plugin_id)


def test_listing_shows_project_defaults_overrides_and_unavailable(client):
    client.catalog = _catalog(
        _plugin("alpha", base_enabled=False),
        _plugin("beta", requires=["alpha"]),
        unavailable=[UnavailablePlugin("gamma", UnavailableReason.NOT_ENABLED, "项目未开放该插件", "伽马")],
    )
    client.overrides = {"alpha": True}

    response = client.http.get("/api/plugins")

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    data = body["data"]
    assert data["host_modes"] == ["assistant"]
    assert [item["id"] for item in data["plugins"]] == ["alpha", "beta"]
    alpha = _item(response, "alpha")
    assert alpha["enabled"] is True and alpha["user_override"] is True and alpha["default_enabled"] is False
    assert alpha["name"] == "alpha-名称" and alpha["risk"] == "read"
    assert alpha["resident"] == ["alpha_tool"] and alpha["deferred"] == []
    assert alpha["requires"] == [] and alpha["required_by"] == ["beta"]
    assert _item(response, "beta")["requires"] == ["alpha"]
    assert data["unavailable"] == [
        {"id": "gamma", "name": "伽马", "reason": "not_enabled", "detail": "项目未开放该插件"}
    ]
    assert data["budget"] == {
        "assistant": {"base_chars": 1_000, "plugins_chars": 200, "cap": HOST_TOOL_SCHEMA_TOTAL_CAP}
    }
    assert client.last_memory_id == "memory-1"


def test_project_without_plugins_lists_nothing_and_reads_no_preferences(client):
    response = client.http.get("/api/plugins")

    assert response.status_code == 200
    assert response.json()["data"] == {"host_modes": [], "plugins": [], "unavailable": [], "budget": {}}
    assert client.preference_loads == 0

    missing = client.http.put("/api/plugins/alpha/enabled", json={"enabled": True})

    assert missing.status_code == 404
    assert missing.json()["detail"]["error"] == "plugins_not_available"


def test_enable_persists_a_user_override(client):
    client.catalog = _catalog(_plugin("alpha", base_enabled=False))

    response = client.http.put("/api/plugins/alpha/enabled", json={"enabled": True})

    assert response.status_code == 200
    assert _item(response, "alpha")["enabled"] is True
    assert _item(response, "alpha")["user_override"] is True
    assert _item(response, "alpha")["default_enabled"] is False
    assert client.saved == [("alpha", True)] and client.overrides == {"alpha": True}
    assert "启用" in response.json()["summary"]


def test_disable_persists_a_user_override(client):
    client.catalog = _catalog(_plugin("alpha", base_enabled=True))

    response = client.http.put("/api/plugins/alpha/enabled", json={"enabled": False})

    assert response.status_code == 200
    assert _item(response, "alpha")["enabled"] is False
    assert _item(response, "alpha")["default_enabled"] is True
    assert client.saved == [("alpha", False)]


def test_enabling_a_plugin_pulls_in_its_requirements(client):
    client.catalog = _catalog(_plugin("alpha", base_enabled=False), _plugin("beta", requires=["alpha"], base_enabled=False))

    response = client.http.put("/api/plugins/beta/enabled", json={"enabled": True})

    assert response.status_code == 200
    assert _item(response, "beta")["enabled"] is True and _item(response, "beta")["user_override"] is True
    # 依赖被自动一并启用，但不是用户显式改的
    assert _item(response, "alpha")["enabled"] is True and _item(response, "alpha")["user_override"] is None
    assert client.saved == [("beta", True)]


def test_cannot_disable_a_plugin_an_enabled_plugin_depends_on(client):
    client.catalog = _catalog(_plugin("alpha"), _plugin("beta", requires=["alpha"]))

    response = client.http.put("/api/plugins/alpha/enabled", json={"enabled": False})

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "error": "required_by_enabled_plugins",
        "message": "「alpha-名称」被已启用的插件依赖（beta），请先禁用这些插件",
        "plugins": ["beta"],
    }
    assert client.saved == []


def test_can_disable_a_dependency_once_the_dependent_is_off(client):
    client.catalog = _catalog(_plugin("alpha"), _plugin("beta", requires=["alpha"], base_enabled=False))

    response = client.http.put("/api/plugins/alpha/enabled", json={"enabled": False})

    assert response.status_code == 200
    assert _item(response, "alpha")["enabled"] is False
    assert client.saved == [("alpha", False)]


def test_unavailable_plugins_cannot_be_toggled(client):
    client.catalog = _catalog(
        unavailable=[
            UnavailablePlugin(
                "gamma", UnavailableReason.TOOL_MISSING, "resident tools are not registered or are disabled: ['x']",
            )
        ]
    )

    response = client.http.put("/api/plugins/gamma/enabled", json={"enabled": True})

    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "tool_missing"
    assert response.json()["detail"]["plugin"]["id"] == "gamma"
    assert client.saved == []


def test_unknown_plugin_is_not_found(client):
    client.catalog = _catalog(_plugin("alpha"))

    response = client.http.put("/api/plugins/ghost/enabled", json={"enabled": True})

    assert response.status_code == 404
    assert response.json()["detail"]["error"] == "plugin_not_found"


def test_enabling_beyond_the_resident_budget_is_rejected(client):
    client.catalog = _catalog(_plugin("alpha", base_enabled=False, chars=100))
    client.base_chars = HOST_TOOL_SCHEMA_TOTAL_CAP - 50

    response = client.http.put("/api/plugins/alpha/enabled", json={"enabled": True})

    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "budget_exceeded"
    assert response.json()["detail"]["dropped"] == ["alpha"]
    assert client.saved == []


@pytest.mark.parametrize("body", [{"enabled": "yes"}, {"enabled": 1}, {"enabled": True, "force": True}, {}])
def test_request_body_is_exactly_a_boolean(client, body):
    response = client.http.put("/api/plugins/alpha/enabled", json=body)

    assert response.status_code == 422
    assert client.saved == []


@pytest.mark.parametrize("method,path", [("get", "/api/plugins"), ("put", "/api/plugins/alpha/enabled")])
def test_plugin_endpoints_require_authentication(method, path):
    app = FastAPI()
    app.include_router(plugin_routes.router)

    response = TestClient(app).request(method, path, **({"json": {"enabled": True}} if method == "put" else {}))

    assert response.status_code in (401, 403)

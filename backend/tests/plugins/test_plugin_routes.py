"""插件启用接口：项目默认 + 用户覆盖，冲突返回 409 并说明原因（设计 §10.1）。"""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent.plugins.models import (
    HOST_TOOL_SCHEMA_TOTAL_CAP,
    AssistantEntry,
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


def _catalog(*plugins, unavailable=(), host_modes=("assistant",), entries=()):
    return PluginCatalog(
        host_modes=host_modes, plugins=tuple(plugins), unavailable=tuple(unavailable), entries=tuple(entries),
    )


@pytest.fixture
def client(monkeypatch):
    state = SimpleNamespace(
        catalog=PluginCatalog((), (), ()),
        overrides={},
        saved=[],
        preference_loads=0,
        base_chars=1_000,
        search_chars=0,
        entry="general",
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

        def get_preferences(self):
            return {"assistant_entry": state.entry}

        def set_preferences(self, **kwargs):
            if "assistant_entry" in kwargs:
                state.entry = kwargs["assistant_entry"]

    monkeypatch.setattr(plugin_routes, "load_plugin_catalog", lambda project_id: state.catalog)
    monkeypatch.setattr(plugin_routes, "UserPreferences", Manager)
    monkeypatch.setattr(plugin_routes, "web_assistant_memory_id", lambda user: "memory-1")
    monkeypatch.setattr(
        plugin_routes, "host_initial_schema_budget", lambda mode: (state.base_chars, state.search_chars)
    )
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
    assert _item(response, "beta")["disabled_reason"] is None
    assert data["unavailable"] == [
        {"id": "gamma", "name": "伽马", "reason": "not_enabled", "detail": "项目未开放该插件"}
    ]
    assert data["budget"] == {
        "assistant": {"base_chars": 1_000, "plugins_chars": 204, "cap": HOST_TOOL_SCHEMA_TOTAL_CAP}
    }
    assert client.last_memory_id == "memory-1"


def test_project_without_plugins_lists_nothing_and_reads_no_preferences(client):
    response = client.http.get("/api/plugins")

    assert response.status_code == 200
    assert response.json()["data"] == {"host_modes": [], "plugins": [], "unavailable": [], "budget": {}, "entries": [], "current_entry": "general"}
    assert client.preference_loads == 0

    missing = client.http.put("/api/plugins/alpha/enabled", json={"enabled": True})

    assert missing.status_code == 404
    assert missing.json()["detail"]["error"] == "plugins_not_available"


@pytest.mark.parametrize("host_modes", [("expert",), ("expert", "assistant")])
def test_settings_resolve_only_the_assistant_host(client, host_modes):
    client.catalog = _catalog(_plugin("alpha"), host_modes=host_modes)

    response = client.http.get("/api/plugins")
    data = response.json()["data"]

    if "assistant" in host_modes:
        assert data["host_modes"] == list(data["budget"]) == ["assistant"]
        assert _item(response, "alpha")["enabled"] is True
    else:
        assert data == {"host_modes": [], "plugins": [], "unavailable": [], "budget": {}, "entries": [], "current_entry": "general"}
        assert client.http.put("/api/plugins/alpha/enabled", json={"enabled": False}).status_code == 404
        assert client.preference_loads == 0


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


def test_enabling_a_plugin_requires_separately_enabled_dependencies(client):
    client.catalog = _catalog(
        _plugin("alpha", risk="publish"),
        _plugin("beta", requires=["alpha"]),
        _plugin("gamma", requires=["beta"], base_enabled=False),
    )
    client.overrides["alpha"] = False

    listing = client.http.get("/api/plugins")
    assert _item(listing, "beta")["enabled"] is False
    assert _item(listing, "beta")["disabled_reason"] == {
        "reason": "dependency_not_enabled", "detail": "请先启用依赖插件：alpha", "plugins": ["alpha"],
    }
    response = client.http.put("/api/plugins/gamma/enabled", json={"enabled": True})

    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "dependency_not_enabled"
    assert response.json()["detail"]["plugins"] == ["beta"]
    assert client.saved == [] and client.overrides == {"alpha": False}

    assert client.http.put("/api/plugins/alpha/enabled", json={"enabled": True}).status_code == 200
    response = client.http.put("/api/plugins/gamma/enabled", json={"enabled": True})
    assert response.status_code == 200
    assert _item(response, "gamma")["enabled"] is True
    assert client.saved == [("alpha", True), ("gamma", True)]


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


def test_enabling_beyond_the_initial_schema_budget_is_rejected(client):
    alpha = replace(_plugin("alpha", base_enabled=False), deferred=("lazy",), deferred_schema_chars=200)
    client.catalog = _catalog(alpha)
    client.base_chars = HOST_TOOL_SCHEMA_TOTAL_CAP - alpha.initial_schema_chars
    client.search_chars = 50

    response = client.http.put("/api/plugins/alpha/enabled", json={"enabled": True})

    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "budget_exceeded"
    assert response.json()["detail"]["dropped"] == ["alpha"]
    assert client.saved == []


def test_budget_disabled_reason_is_visible_and_user_can_reduce_over_budget_state(client):
    client.catalog = _catalog(_plugin("alpha", chars=50), _plugin("beta"), _plugin("gamma"))
    client.base_chars = HOST_TOOL_SCHEMA_TOTAL_CAP - 60

    listing = client.http.get("/api/plugins")
    assert _item(listing, "alpha")["enabled"] is True
    assert _item(listing, "beta")["enabled"] is False
    assert _item(listing, "beta")["disabled_reason"]["reason"] == "budget_exceeded"

    response = client.http.put("/api/plugins/beta/enabled", json={"enabled": False})

    assert response.status_code == 200
    assert _item(response, "beta")["disabled_reason"] is None
    assert _item(response, "gamma")["disabled_reason"]["reason"] == "budget_exceeded"
    assert client.saved == [("beta", False)]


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


# ---------------------------------------------------------------- 入口预设


def _entries():
    return [
        AssistantEntry(id="monitoring", name="监测分析", plugins=("alpha",), default_enabled=("alpha",)),
        AssistantEntry(id="operations", name="运维管理", plugins=("beta",), default_enabled=("beta",)),
    ]


def test_entry_switch_scopes_the_listing_and_persists(client):
    client.catalog = _catalog(_plugin("alpha"), _plugin("beta"), entries=_entries())

    response = client.http.put("/api/plugins/entry", json={"entry_id": "monitoring"})

    assert response.status_code == 200
    assert client.entry == "monitoring"
    data = response.json()["data"]
    assert data["current_entry"] == "monitoring"
    assert [item["id"] for item in data["plugins"]] == ["alpha"]
    assert [item["id"] for item in data["unavailable"]] == ["beta"]
    assert data["unavailable"][0]["detail"] == "该能力属于其他入口"
    assert [entry["id"] for entry in data["entries"]] == ["monitoring", "operations"]

    # 之后读列表与改开关都落在当前入口上。
    listed = client.http.get("/api/plugins").json()["data"]
    assert listed["current_entry"] == "monitoring"
    assert [item["id"] for item in listed["plugins"]] == ["alpha"]


def test_switching_to_general_restores_the_combined_surface(client):
    client.catalog = _catalog(_plugin("alpha"), _plugin("beta"), entries=_entries())
    client.entry = "monitoring"

    response = client.http.put("/api/plugins/entry", json={"entry_id": "general"})

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["current_entry"] == "general"
    assert [item["id"] for item in data["plugins"]] == ["alpha", "beta"]


def test_unknown_entry_is_rejected_without_changing_preferences(client):
    client.catalog = _catalog(_plugin("alpha"), entries=_entries())

    response = client.http.put("/api/plugins/entry", json={"entry_id": "nope"})

    assert response.status_code == 404
    assert client.entry == "general"


def test_enabling_a_plugin_outside_the_current_entry_is_rejected(client):
    client.catalog = _catalog(_plugin("alpha"), _plugin("beta"), entries=_entries())
    client.entry = "monitoring"

    response = client.http.put("/api/plugins/beta/enabled", json={"enabled": True})

    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "not_enabled"
    assert client.saved == []


def test_entry_switch_requires_a_web_user(client):
    app = FastAPI()
    app.include_router(plugin_routes.router)
    app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id="u1", auth_source="app")

    response = TestClient(app).put("/api/plugins/entry", json={"entry_id": "general"})

    assert response.status_code == 403

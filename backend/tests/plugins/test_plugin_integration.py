"""插件机制与既有模块的接缝：项目配置字段、用户偏好存储、身份键、技能兼容性、对话入口解析。"""

import inspect
import json
import threading
from types import SimpleNamespace

import pytest
import yaml

from app.agent.plugins import runtime as runtime_module
from app.agent.plugins.runtime import PUBLISH_GRANT_METADATA_KEY, take_publish_grant
from app.agent.prompts.tool_registry import get_tools_by_mode
from app.project_config.models import BackendManifest, PluginsManifest, ProjectManifest
from app.social import user_preferences as user_preferences_module
from app.social import web_assistant as web_assistant_module
from app.social.user_preferences import UserPreferences


# ---------------------------------------------------------------- project.yaml 字段


def test_backend_manifest_without_plugins_section_keeps_the_mechanism_off():
    assert BackendManifest().plugins is None


def test_plugins_section_defaults_to_assistant_host_and_manifest_defaults():
    plugins = PluginsManifest.model_validate({"enabled": ["alpha", "beta"]})

    assert plugins.host_modes == ["assistant"]
    assert plugins.default_enabled is None  # 回退到各插件清单的 default_enabled
    assert plugins.disabled == [] and plugins.extensions == {}


def test_project_manifest_accepts_the_plugins_section():
    manifest = ProjectManifest.model_validate(
        yaml.safe_load(
            """
schema_version: 1
project: demo
backend:
  plugins:
    host_modes: [assistant]
    enabled: [alpha, beta]
    disabled: [gamma]
    default_enabled: [alpha]
    extensions:
      alpha:
        resident: [ext_tool]
        deferred: [ext_lazy_tool]
"""
        )
    )

    assert manifest.backend.plugins.enabled == ["alpha", "beta"]
    assert manifest.backend.plugins.default_enabled == ["alpha"]
    assert manifest.backend.plugins.extensions["alpha"].resident == ["ext_tool"]


@pytest.mark.parametrize(
    "declaration, message",
    [
        ({"enabled": ["a"], "disabled": ["a"]}, "both enabled and disabled"),
        ({"enabled": ["a"], "default_enabled": ["b"]}, "declared in plugins.enabled"),
        ({"enabled": ["a", "a"]}, "duplicate"),
        ({"enabled": ["A"]}, "invalid project identifier"),
        ({"extensions": {"a": {"resident": ["t"], "deferred": ["t"]}}}, "disjoint"),
        ({"extensions": {"Bad-Id": {}}}, "invalid project identifier"),
        ({"install": ["a"]}, "Extra inputs are not permitted"),
        ({"host_modes": ["assistant", "assistant"]}, "duplicate"),
    ],
)
def test_inconsistent_plugins_declarations_are_rejected(declaration, message):
    with pytest.raises(ValueError, match=message):
        PluginsManifest.model_validate(declaration)


# ---------------------------------------------------------------- 用户偏好存储


@pytest.fixture
def preferences_file(tmp_path, monkeypatch):
    social_dir = tmp_path / "social"
    monkeypatch.setattr(user_preferences_module, "get_social_dir", lambda: social_dir)
    return social_dir / "preferences" / "web_alice.json"


def _load(preferences_file):
    return UserPreferences("web:alice", data_dir=preferences_file.parent)


def test_plugin_overrides_persist_and_are_independent_of_persona(preferences_file):
    manager = _load(preferences_file)
    assert manager.get_plugin_overrides() == {}
    manager.set_plugin_enabled("alpha", True)
    manager.set_plugin_enabled("beta", False)

    reloaded = _load(preferences_file)
    assert reloaded.get_plugin_overrides() == {"alpha": True, "beta": False}

    # 人设偏好是另一组键：改插件开关不重写人设，落盘保留其他键
    reloaded._preferences["assistant_name"] = "小助手"
    reloaded.set_plugin_enabled("alpha", False)
    saved = _load(preferences_file)
    assert saved.get_plugin_overrides() == {"alpha": False, "beta": False}
    assert saved.get_preferences()["assistant_name"] == "小助手"


def test_malformed_plugin_overrides_are_ignored(preferences_file):
    preferences_file.parent.mkdir(parents=True)
    preferences_file.write_text(
        json.dumps({"plugin_enabled": {"alpha": "yes", "beta": 1, "gamma": True}}), encoding="utf-8"
    )
    assert _load(preferences_file).get_plugin_overrides() == {"gamma": True}

    # 文件损坏：加载失败只记日志，按"没有覆盖"处理
    preferences_file.write_text("{not json", encoding="utf-8")
    assert _load(preferences_file).get_plugin_overrides() == {}
    # 另一个用户不受影响
    assert UserPreferences("web:bob", data_dir=preferences_file.parent).get_plugin_overrides() == {}


def test_failed_plugin_toggle_save_is_not_swallowed(preferences_file):
    manager = _load(preferences_file)
    # 目标路径被同名目录占住：写入必然失败，必须抛给接口层而不是只记日志
    preferences_file.mkdir(parents=True)

    with pytest.raises(OSError):
        manager.set_plugin_enabled("alpha", True)


# ---------------------------------------------------------------- 身份键


def test_web_assistant_memory_id_is_the_identity_used_for_memory_and_preferences(monkeypatch):
    from app.auth.models import CurrentUser

    captured = {}

    def fake_context(memory_id):
        captured["memory_id"] = memory_id
        return {"user_identifier": memory_id}

    monkeypatch.setattr(web_assistant_module, "assistant_personal_context", fake_context)
    user = CurrentUser(id="alice", username="alice", display_name="Alice")

    assert web_assistant_module.web_assistant_context(user)["user_identifier"] == (
        web_assistant_module.web_assistant_memory_id(user)
    )
    assert captured["memory_id"].startswith("web:") and "alice" not in captured["memory_id"]
    other = CurrentUser(id="bob", username="bob", display_name="Bob")
    assert web_assistant_module.web_assistant_memory_id(other) != captured["memory_id"]


# ---------------------------------------------------------------- 技能兼容性


async def test_skill_compatibility_follows_the_effective_tool_set(monkeypatch):
    from app.api import skills_routes

    base = set(get_tools_by_mode("assistant"))

    # 未指定模式：不做兼容性判断（现状）
    assert await skills_routes._effective_tools(None, object()) is None
    # 匿名请求：只看宿主基础集
    assert await skills_routes._effective_tools("assistant", None) == base

    seen = {}

    class Manager:
        def __init__(self, memory_id):
            seen["memory_id"] = memory_id

        def get_plugin_overrides(self):
            return {"alpha": True}

    def fake_resolve(host_mode, overrides):
        seen["resolve_args"] = (host_mode, overrides)
        return SimpleNamespace(
            enabled=SimpleNamespace(resident_tools=("plugin_read",), deferred_tools=("plugin_lazy",))
        )

    monkeypatch.setattr(runtime_module, "resolve_host_plugins", fake_resolve)
    monkeypatch.setattr(user_preferences_module, "UserPreferences", Manager)
    monkeypatch.setattr(web_assistant_module, "web_assistant_memory_id", lambda user: "memory-1")

    tools = await skills_routes._effective_tools("assistant", object())

    # 基础集 ∪ 当前用户已启用插件的工具（延迟工具同样调得到，算可用）
    assert tools == base | {"plugin_read", "plugin_lazy"}
    assert seen == {"memory_id": "memory-1", "resolve_args": ("assistant", {"alpha": True})}

    # 项目未开放插件（解析为 None）：退回基础集
    monkeypatch.setattr(runtime_module, "resolve_host_plugins", lambda mode, overrides: None)
    assert await skills_routes._effective_tools("assistant", object()) == base


# ---------------------------------------------------------------- 对话入口


def _capture_resolve(seen, outcome):
    def fake_resolve(host_mode, overrides, *, project_id=None):
        seen.setdefault("calls", []).append((host_mode, overrides, project_id))
        seen["thread"] = threading.current_thread().name
        return outcome

    return fake_resolve


async def test_agent_entry_resolves_plugins_off_the_event_loop(monkeypatch):
    from app.agent.react_agent import ReActAgent

    seen = {}
    outcome = SimpleNamespace(
        enabled=SimpleNamespace(plugins=(SimpleNamespace(id="alpha"),)),
        auto_enabled=("dep",),
        over_budget=(),
    )
    monkeypatch.setattr(runtime_module, "resolve_host_plugins", _capture_resolve(seen, outcome))

    enabled = await ReActAgent._resolve_host_plugins("assistant", {"plugin_enabled": {"alpha": False}})

    assert enabled is outcome.enabled
    assert seen["calls"] == [("assistant", {"alpha": False}, None)]
    assert seen["thread"] != threading.main_thread().name  # 清单与注册表读取不占事件循环


async def test_agent_entry_ignores_malformed_overrides_and_non_hosts(monkeypatch):
    from app.agent.react_agent import ReActAgent

    seen = {}
    monkeypatch.setattr(runtime_module, "resolve_host_plugins", _capture_resolve(seen, None))

    # 覆盖值不是字典：按"没有覆盖"处理，不让一条坏记录打断对话
    assert await ReActAgent._resolve_host_plugins("assistant", {"plugin_enabled": ["alpha"]}) is None
    assert await ReActAgent._resolve_host_plugins("assistant", None) is None
    # 非插件宿主模式：解析器同样返回 None，机制不介入
    assert await ReActAgent._resolve_host_plugins("query", None) is None
    assert [call[:2] for call in seen["calls"]] == [
        ("assistant", None),
        ("assistant", None),
        ("query", None),
    ]
    # 未指定模式：根本不解析
    seen["calls"].clear()
    assert await ReActAgent._resolve_host_plugins(None, None) is None
    assert seen["calls"] == []


def test_analyze_accepts_a_one_shot_publish_grant():
    from app.agent.react_agent import ReActAgent

    assert inspect.signature(ReActAgent.analyze).parameters["plugin_publish_grant"].default is None


def test_take_publish_grant_removes_the_grant_from_session_metadata():
    grant = {"plugin": "publisher", "tool": "release", "args_digest": "digest-1"}

    # 取出即删除：之后的会话保存不会再把它带回元数据
    metadata = {"pending_interaction": {}, PUBLISH_GRANT_METADATA_KEY: dict(grant)}
    assert take_publish_grant(metadata) == grant
    assert metadata == {"pending_interaction": {}}
    assert take_publish_grant(metadata) is None

    assert take_publish_grant({}) is None
    assert take_publish_grant(None) is None
    # 字段不全的授权无效，同样被移除
    broken = {PUBLISH_GRANT_METADATA_KEY: {"tool": "release"}}
    assert take_publish_grant(broken) is None and broken == {}

"""插件机制与既有模块的接缝：项目配置字段、用户偏好存储、身份键、技能兼容性、对话入口解析。"""

import inspect
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml

from app.agent.plugins import runtime as runtime_module
from app.auth.models import CurrentUser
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


def test_assistant_entry_round_trips_through_real_preferences(preferences_file):
    """入口是用户偏好键：写入后另一实例能读到，且不丢其它偏好。

    路由测试用替身替换了 UserPreferences，真实存储的键白名单与落盘路径只有这里覆盖。
    """
    manager = _load(preferences_file)
    manager.set_preferences(assistant_name="小助手", assistant_entry="monitoring")

    reloaded = _load(preferences_file)
    assert reloaded.get_preferences()["assistant_entry"] == "monitoring"
    assert reloaded.get_preferences()["assistant_name"] == "小助手"

    # 换入口不丢插件开关，也不触发 soul.md 之外的状态文件
    reloaded.set_plugin_enabled("alpha", True)
    reloaded.set_preferences(assistant_entry="operations")
    saved = _load(preferences_file)
    assert saved.get_preferences()["assistant_entry"] == "operations"
    assert saved.get_plugin_overrides() == {"alpha": True}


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
    web_user = CurrentUser(id="web-user", username="web-user", display_name="Web User")
    app_user = web_user.model_copy(update={"auth_source": "app"})

    assert await skills_routes._effective_tools(None, web_user) is None
    assert await skills_routes._effective_tools("assistant", None) == base
    assert await skills_routes._effective_tools("assistant", app_user) == base
    assert await skills_routes._effective_tools("office", web_user) == set(get_tools_by_mode("office"))

    seen = {}

    class Manager:
        def __init__(self, memory_id):
            seen["memory_id"] = memory_id

        def get_plugin_overrides(self):
            return {"alpha": True}

        def get_preferences(self):
            return {}

    def fake_resolve(host_mode, overrides, *, entry_id=None):
        seen["resolve_args"] = (host_mode, overrides)
        return SimpleNamespace(
            enabled=SimpleNamespace(resident_tools=("plugin_read",), deferred_tools=("plugin_lazy",))
        )

    monkeypatch.setattr(runtime_module, "resolve_host_plugins", fake_resolve)
    monkeypatch.setattr(user_preferences_module, "UserPreferences", Manager)
    monkeypatch.setattr(web_assistant_module, "web_assistant_memory_id", lambda user: "memory-1")

    tools = await skills_routes._effective_tools("assistant", web_user)

    # Base tools plus the enabled plugin tools, including deferred tools.
    assert tools == (base - {"spawn"}) | {"plugin_read", "plugin_lazy"}
    assert seen == {"memory_id": "memory-1", "resolve_args": ("assistant", {"alpha": True})}

    monkeypatch.setattr(runtime_module, "resolve_host_plugins", lambda mode, overrides, entry_id=None: None)
    assert await skills_routes._effective_tools("assistant", web_user) == base - {"spawn"}


# ---------------------------------------------------------------- 对话入口


def _capture_resolve(seen, outcome):
    def fake_resolve(host_mode, overrides, *, project_id=None, entry_id=None):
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


@pytest.mark.parametrize(
    ("mode", "metadata", "is_web"),
    [
        ("assistant", {"client_channel": "web", "web_assistant_interactive": True}, True),
        ("assistant", {"client_channel": "web"}, False),
        ("assistant", {"client_channel": "app"}, False),
        ("assistant", {"web_assistant_interactive": "true"}, False),
        ("assistant", {"web_assistant_interactive": True, "scheduled_task": {"id": "schedule"}}, False),
        ("assistant", {"web_assistant_interactive": True, "agent_depth": 1}, False),
        ("assistant", {"web_assistant_interactive": True, "background": True}, False),
        ("office", {"web_assistant_interactive": True}, False),
    ],
)
async def test_web_only_runtime_controls_spawn_and_plugin_resolution(monkeypatch, tmp_path, mode, metadata, is_web):
    from app.agent import react_agent
    from app.agent.memory import session_memory
    from app.agent.memory.hybrid_manager import HybridMemoryManager
    from app.agent.prompts import tool_registry
    from app.agent.runtime.agent_runtime import AgentRuntime
    from app.agent.session import session_resolver
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "default")
    # Include spawn in deferred discovery so the Web guard covers schema lookup as well.
    monkeypatch.setattr(settings, "agent_deferred_tools_enabled", True)
    monkeypatch.setitem(tool_registry.DEFERRED_TOOL_MODES, "assistant", ["wait_task"])
    resolver = AsyncMock(return_value=None)
    monkeypatch.setattr(react_agent.ReActAgent, "_resolve_host_plugins", resolver)
    monkeypatch.setattr(session_resolver, "load_session_for_mode", AsyncMock(return_value=None))
    monkeypatch.setattr(session_memory, "get_sessions_dir", lambda: tmp_path)
    memory = HybridMemoryManager(session_id="web-isolation-test")
    memory.session.metadata = {runtime_module.PUBLISH_GRANT_METADATA_KEY: {"tool": "stale"}}
    mock_service = SimpleNamespace(list_resources=AsyncMock(return_value=SimpleNamespace(resources=[])))
    monkeypatch.setattr(react_agent.SessionResourceService, "database", lambda: mock_service)
    spawn = AsyncMock(return_value={"success": True})
    agent = react_agent.ReActAgent(tool_registry={"spawn": spawn}, enable_memory=False)
    monkeypatch.setattr(agent, "_get_or_create_session", AsyncMock(return_value=(memory.session_id, memory, True)))
    consume = AsyncMock(return_value=True)
    grant = {"consume": consume}
    captured = {}

    class GuardProbeLoop(react_agent.ReActLoop):
        def __init__(self, **kwargs):
            super().__init__(**kwargs, enable_agent_logging=False)

        async def run(self, **kwargs):
            captured["executor"] = self.executor
            captured["rendered_flag"] = self.context_builder.web_assistant_interactive
            async for event in super().run(**kwargs):
                yield event

    async def planner_stream(self, *, tools, system_prompt, **kwargs):
        captured["schemas"] = {tool["name"] for tool in tools}
        captured["system_prompt"] = system_prompt
        yield {"type": "action", "data": {
            "action": {"type": "PLAIN_TEXT_REPLY", "answer": "done"},
        }}

    monkeypatch.setattr(react_agent, "ReActLoop", GuardProbeLoop)
    monkeypatch.setattr(react_agent.ReActPlanner, "think_and_action_streaming", planner_stream)
    monkeypatch.setattr(AgentRuntime, "_absorb_background_delegations", _no_delegation_events)
    grant_metadata = dict(metadata)
    events = [event async for event in react_agent.ReActAgent.analyze.__wrapped__(
        agent, user_query="test", manual_mode=mode, runtime_metadata=grant_metadata,
        plugin_publish_grant=grant, max_iterations=1,
    )]
    assert any(event["type"] == "complete" for event in events), events
    executor = captured["executor"]
    assert executor.web_assistant_interactive is is_web
    assert captured["rendered_flag"] is is_web
    # Tool context is the source of child metadata. The turn flag must never be forwarded.
    assert "web_assistant_interactive" not in executor._create_execution_context(1).runtime_metadata
    assert grant_metadata == metadata
    assert runtime_module.PUBLISH_GRANT_METADATA_KEY not in memory.session.metadata
    if is_web:
        resolver.assert_awaited_once_with("assistant", None, entry_id=None)
        assert executor.plugin_publish_grant is grant
    else:
        resolver.assert_not_awaited()
        assert executor.plugin_publish_grant is None

    legacy_spawn = mode == "assistant" and not is_web
    assert ("spawn" in captured["schemas"]) is legacy_spawn
    assert ("wait_task" in captured["schemas"]) is (mode == "assistant")
    result = await executor.execute_tool("spawn", {"task": "probe"})
    assert result["success"] is legacy_spawn
    assert spawn.await_count == int(legacy_spawn)
    if mode == "assistant":
        assert ("spawn" in executor.tool_registry["tool_search"]._deferred_candidates()) is legacy_spawn


async def _no_delegation_events(*args, **kwargs):
    if False:
        yield

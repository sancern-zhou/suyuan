"""插件运行时：启用解析、工具注入、单工具超时、publish 确认与运行时装配（设计 §4–§8）。"""

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from redis.exceptions import RedisError

from app.agent.plugins import runtime as runtime_module
from app.agent.plugins.models import (
    DEFAULT_TOOL_TIMEOUT_SECONDS,
    AvailablePlugin,
    EnabledPlugins,
    PluginCatalog,
    PluginManifest,
    schema_chars,
)
from app.agent.plugins.publish_approval import PublishApprovalStore
from app.agent.plugins.runtime import (
    PUBLISH_GRANT_METADATA_KEY,
    _args_digest,
    build_publish_confirmation,
    build_publish_grant,
    host_base_schema_chars,
    host_initial_schema_budget,
    inject_plugin_tools,
    normalize_publish_descriptor,
    resolve_enabled_plugins,
    resolve_host_plugins,
    wrap_plugin_tool,
)
from app.agent.prompts import tool_registry
from app.agent.prompts.tool_registry import get_tools_by_mode
from app.agent.runtime.agent_runtime import AgentRuntime
from app.agent.runtime.types import RunState
from app.agent.tool_adapter import apply_deferred_tool_stubs, get_tool_schemas
from app.agent.user_questions import QuestionSet
from app.agent.workflow import route_decisions
from app.tools.agent_tools.tool_search_tool import ToolSearchTool


def _plugin(
    plugin_id,
    *,
    resident=("tool",),
    deferred=(),
    risk="read",
    requires=(),
    timeouts=None,
    base_enabled=True,
    chars=100,
):
    fields = {
        "id": plugin_id,
        "name": plugin_id,
        "description": "测试插件",
        "version": 1,
        "risk": risk,
        "tools": {"resident": list(resident), "deferred": list(deferred)},
        "requires": list(requires),
        "default_enabled": base_enabled,
    }
    if timeouts:
        fields["tools_timeout"] = timeouts
    return AvailablePlugin(
        manifest=PluginManifest.model_validate(fields),
        source="shared",
        extended=False,
        resident=tuple(resident),
        deferred=tuple(deferred),
        resident_schema_chars=chars,
        base_enabled=base_enabled,
    )


def _catalog(*plugins, host_modes=("assistant",)):
    return PluginCatalog(host_modes=host_modes, plugins=tuple(plugins), unavailable=())


def _ids(outcome):
    return [plugin.id for plugin in outcome.enabled.plugins]


def _publish_plugin():
    return _plugin("publisher", resident=("release",), risk="publish")


class _Context:
    def __init__(self, **metadata):
        self.runtime_metadata = metadata
        self.session_id = "session-1"


def _executor(delegation_registry=None, grant=None, *, web=False):
    return SimpleNamespace(
        tool_registry={},
        delegation_tool_registry=dict(delegation_registry or {}),
        plugin_publish_grant=grant,
        web_assistant_interactive=web,
        plugin_tools=None,
        user_identifier=None,
        runtime_metadata={},
    )


# ---------------------------------------------------------------- 启用解析


def test_resolve_uses_project_default_then_user_override():
    keep = _plugin("keep", base_enabled=True)
    off = _plugin("off", base_enabled=False)
    catalog = _catalog(keep, off)

    assert _ids(resolve_enabled_plugins(catalog, None)) == ["keep"]
    assert _ids(resolve_enabled_plugins(catalog, {})) == ["keep"]
    assert _ids(resolve_enabled_plugins(catalog, {"off": True})) == ["keep", "off"]
    assert _ids(resolve_enabled_plugins(catalog, {"keep": False})) == []
    # 非布尔值不是有效覆盖，回到项目默认
    assert _ids(resolve_enabled_plugins(catalog, {"off": "yes"})) == ["keep"]


def test_resolve_tolerates_all_deferred_plugins():
    # resident 为空的合法清单：启用、注入、发布门与预算统计全链路不依赖常驻档。
    lazy = _plugin("lazy", resident=(), deferred=("lazy_a", "lazy_b"))
    catalog = _catalog(lazy)

    outcome = resolve_enabled_plugins(catalog, None)

    assert _ids(outcome) == ["lazy"]
    enabled = outcome.enabled
    assert enabled.resident_tools == ()
    assert enabled.deferred_tools == ("lazy_a", "lazy_b")
    assert enabled.plugin_id_for("lazy_a") == "lazy"
    # 会计不变式：插件侧 = 初始 schema（存根档）+ 首个 tool_search 入口
    search_cost = schema_chars(ToolSearchTool(mode="assistant").get_function_schema()) + 2
    assert outcome.plugins_schema_chars == lazy.initial_schema_chars + search_cost


@pytest.mark.parametrize("base_override", [{}, {"base": False}])
def test_resolve_does_not_enable_dependencies_even_transitively(base_override):
    base = _plugin("base", base_enabled=False, risk="publish")
    mid = _plugin("mid", requires=["base"])
    top = _plugin("top", requires=["mid"])
    catalog = _catalog(base, mid, top)

    outcome = resolve_enabled_plugins(catalog, {**base_override, "top": True})

    assert _ids(outcome) == []
    assert outcome.auto_enabled == ()
    assert outcome.enabled.publish_tools == ()
    assert outcome.blocked_dependencies == {"mid": ("base",), "top": ("mid",)}
    assert _ids(resolve_enabled_plugins(catalog, {"base": True})) == ["base", "mid", "top"]


def test_budget_counts_deferred_schema_and_one_search_entry(monkeypatch):
    alpha = _plugin("alpha", deferred=("alpha_lazy",))
    beta = _plugin("beta", deferred=("beta_lazy",))
    search_cost = 25
    cap = 2 + alpha.initial_schema_chars + beta.initial_schema_chars + search_cost
    monkeypatch.setattr(runtime_module, "HOST_TOOL_SCHEMA_TOTAL_CAP", cap)

    outcome = resolve_enabled_plugins(_catalog(alpha, beta), None, tool_search_extra_chars=search_cost)

    assert _ids(outcome) == ["alpha", "beta"]
    assert outcome.base_schema_chars + outcome.plugins_schema_chars == cap
    smaller = resolve_enabled_plugins(
        _catalog(alpha, beta), None, host_schema_chars=3, tool_search_extra_chars=search_cost
    )
    assert _ids(smaller) == ["alpha"]
    assert smaller.over_budget == ("beta",)


def test_budget_matches_serialized_initial_planner_schemas(plugin_repo, monkeypatch):
    from app.agent.runtime.mode_capabilities import WEB_ASSISTANT_HIDDEN_TOOLS

    plugin_repo.manifest("alpha", tools={"resident": ["alpha_tool"], "deferred": ["alpha_large", "alpha_small"]})
    plugin_repo.manifest("beta", tools={"resident": ["beta_tool"], "deferred": ["beta_large"]})
    plugin_repo.declare({"enabled": ["alpha", "beta"]})
    for name in ("alpha_large", "beta_large"):
        plugin_repo.schemas[name]["parameters"]["properties"]["q"]["description"] = "说明" * 1_000
    catalog = plugin_repo.load()
    monkeypatch.setattr(tool_registry, "resolve_deferred_tool_config", lambda mode: None)
    base, search_extra = host_initial_schema_budget("assistant")
    outcome = resolve_enabled_plugins(catalog, None, host_schema_chars=base, tool_search_extra_chars=search_extra)

    names = [name for name in get_tools_by_mode("assistant") if name not in WEB_ASSISTANT_HIDDEN_TOOLS]
    schemas = get_tool_schemas(mode="assistant", allowed_tool_names=names)
    schemas += [plugin_repo.schemas[name] for name in (*outcome.enabled.resident_tools, *outcome.enabled.deferred_tools)]
    schemas.append(ToolSearchTool("assistant").get_function_schema())
    initial, _, _ = apply_deferred_tool_stubs(schemas, deferred_names=frozenset(outcome.enabled.deferred_tools))

    assert _ids(outcome) == ["alpha", "beta"]
    assert outcome.base_schema_chars + outcome.plugins_schema_chars == len(json.dumps(initial, ensure_ascii=False))


def test_evicting_last_deferred_plugin_releases_search_budget(monkeypatch):
    alpha = _plugin("alpha")
    beta = _plugin("beta", deferred=("beta_lazy",))
    monkeypatch.setattr(runtime_module, "HOST_TOOL_SCHEMA_TOTAL_CAP", 2 + alpha.initial_schema_chars)

    outcome = resolve_enabled_plugins(_catalog(alpha, beta), None, tool_search_extra_chars=25)

    assert _ids(outcome) == ["alpha"]
    assert outcome.over_budget == ("beta",)
    assert outcome.plugins_schema_chars == alpha.initial_schema_chars


def test_resolve_drops_dependents_first_when_over_budget():
    base = _plugin("base", chars=10_000)
    top = _plugin("top", requires=["base"], chars=10_000)
    other = _plugin("other", chars=10_000)

    outcome = resolve_enabled_plugins(
        _catalog(base, top, other), None, host_schema_chars=49_000
    )

    # 基础集 49K + 30K 超限：先挤出无依赖的 other，仍超限再挤出依赖方 top，base 保留
    assert _ids(outcome) == ["base"]
    assert outcome.over_budget == ("other", "top")
    assert outcome.enabled.resident_schema_chars == 10_000


def test_publish_tools_timeouts_and_plugin_lookup():
    reader = _plugin("reader", resident=("publish_report",))
    publisher = _plugin(
        "publisher",
        resident=("release",),
        deferred=("release_lazy",),
        risk="publish",
        timeouts={"release": 180},
    )

    enabled = resolve_enabled_plugins(_catalog(reader, publisher), None).enabled

    # 是否需要确认由插件的风险级决定，而不是工具名
    assert enabled.publish_tools == ("release", "release_lazy")
    assert enabled.plugin_id_for("publish_report") == "reader"
    assert enabled.tool_timeouts["release"] == 180
    assert enabled.tool_timeouts["release_lazy"] == DEFAULT_TOOL_TIMEOUT_SECONDS
    assert enabled.tool_timeouts["publish_report"] == DEFAULT_TOOL_TIMEOUT_SECONDS


def test_enabled_plugins_restriction_keeps_only_injected_tools():
    enabled = EnabledPlugins(
        plugins=(),
        resident_tools=("a", "b"),
        deferred_tools=("c",),
        tool_timeouts={"a": 1, "b": 2, "c": 3},
        plugin_by_tool={"a": "p", "b": "p", "c": "p"},
        publish_tools=("c",),
        resident_schema_chars=20,
    )

    restricted = enabled.restricted_to(["a", "c"])

    assert restricted.resident_tools == ("a",) and restricted.deferred_tools == ("c",)
    assert restricted.tool_timeouts == {"a": 1, "c": 3}
    assert restricted.publish_tools == ("c",)


def test_resolve_host_plugins_only_for_plugin_hosts(monkeypatch):
    monkeypatch.setattr(runtime_module, "host_initial_schema_budget", lambda mode: (2, 0))
    monkeypatch.setattr(
        runtime_module, "load_plugin_catalog",
        lambda project_id: _catalog(_plugin("alpha"), host_modes=("assistant", "query")),
    )

    assert resolve_host_plugins("query", None) is None
    assert _ids(resolve_host_plugins("assistant", None)) == ["alpha"]
    assert resolve_host_plugins("assistant", None, project_id="ignored") is not None

    monkeypatch.setattr(
        runtime_module, "load_plugin_catalog", lambda project_id: PluginCatalog((), (), ())
    )
    assert resolve_host_plugins("assistant", None) is None


# ---------------------------------------------------------------- 工具注入与超时


async def test_injected_tool_passes_context_tags_plugin_and_keeps_concurrency_attributes():
    seen = {}

    async def inner(**kwargs):
        seen.update(kwargs)
        return {"success": True, "data": {"ok": True}}

    inner.is_read_only = lambda args=None: True
    inner.concurrency_policy = "parallel"
    executor = _executor({"alpha_tool": inner})
    enabled = resolve_enabled_plugins(_catalog(_plugin("alpha", resident=("alpha_tool",))), None).enabled

    effective = inject_plugin_tools(executor, enabled)
    wrapped = executor.tool_registry["alpha_tool"]

    assert wrapped is not inner and wrapped.__name__ == "alpha_tool"
    assert wrapped.is_read_only({}) is True and wrapped.concurrency_policy == "parallel"
    context = _Context()
    result = await wrapped(__execution_context=context, q="x")
    assert seen == {"__execution_context": context, "q": "x"}
    assert result == {"success": True, "data": {"ok": True}, "plugin": "alpha"}
    assert executor.plugin_tools is effective
    assert effective.resident_tools == ("alpha_tool",)


async def test_tool_timeout_returns_error_observation():
    calls = []

    async def slow(**kwargs):
        calls.append(kwargs)
        await asyncio.sleep(1.3)

    plugin = _plugin("alpha", resident=("alpha_tool",), timeouts={"alpha_tool": 1})
    wrapped = wrap_plugin_tool(slow, tool_name="alpha_tool", plugin=plugin, executor=_executor())

    result = await wrapped(__execution_context=_Context(), q="x")

    assert result["success"] is False and result["error"] == "tool_timeout"
    assert result["plugin"] == "alpha" and "1 秒" in result["summary"]
    assert len(calls) == 1


async def test_tool_own_timeout_error_is_not_misreported_as_plugin_timeout():
    async def failing(**kwargs):
        raise TimeoutError("upstream read timed out")

    wrapped = wrap_plugin_tool(failing, tool_name="alpha_tool", plugin=_plugin("alpha"), executor=_executor())

    with pytest.raises(TimeoutError, match="upstream read timed out"):
        await wrapped(__execution_context=_Context())


async def test_user_cancellation_propagates_through_the_wrapper():
    async def slow(**kwargs):
        await asyncio.sleep(5)

    wrapped = wrap_plugin_tool(slow, tool_name="alpha_tool", plugin=_plugin("alpha"), executor=_executor())
    task = asyncio.create_task(wrapped(__execution_context=_Context()))
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


def test_inject_drops_tools_missing_from_the_registry():
    async def inner(**kwargs):
        return {"success": True}

    executor = _executor({"kept": inner})
    plugin = _plugin("alpha", resident=("kept", "missing"), deferred=("missing_lazy",))

    effective = inject_plugin_tools(executor, resolve_enabled_plugins(_catalog(plugin), None).enabled)

    # 模型看得见的名字必然调得到：注册表缺项的工具不留在工具集里
    assert list(executor.tool_registry) == ["kept"]
    assert effective.resident_tools == ("kept",) and effective.deferred_tools == ()
    assert executor.plugin_tools is effective


def test_inject_with_nothing_injectable_leaves_no_plugin_tools():
    executor = _executor()

    effective = inject_plugin_tools(executor, resolve_enabled_plugins(_catalog(_plugin("alpha")), None).enabled)

    assert effective.resident_tools == () and executor.tool_registry == {}
    assert executor.plugin_tools is None


# ---------------------------------------------------------------- publish 确认


def _release_wrapper(executor, calls):
    async def release(**kwargs):
        # 执行上下文原样透传给工具本身；这里只记录模型给出的参数
        calls.append({key: value for key, value in kwargs.items() if key != "__execution_context"})
        assert kwargs.get("__execution_context") is not None
        return {"success": True, "data": {"published": kwargs.get("target")}}

    return wrap_plugin_tool(release, tool_name="release", plugin=_publish_plugin(), executor=executor)


class _MemoryRedis:
    """Atomic test double for the Redis commands used by PublishApprovalStore."""

    def __init__(self):
        self.values = {}

    async def set(self, key, value, *, ex, nx):
        assert nx and ex == PublishApprovalStore.TTL_SECONDS
        if key in self.values:
            return False
        self.values[key] = value
        return True

    async def eval(self, script, numkeys, key, expected, replacement):
        assert numkeys == 1 and script == PublishApprovalStore._TRANSITION
        await asyncio.sleep(0)
        if key not in self.values:
            return -1
        if self.values[key] != expected:
            return 0
        self.values[key] = replacement
        return 1


def _approval(redis, **scope):
    return PublishApprovalStore(redis, **{
        "project_id": "project", "user_id": "user", "session_id": "session-1",
        "interaction_id": "interaction-1", **scope,
    })


async def _approve(store, *, digest):
    args = ("publisher", "release", digest)
    assert await store.register(*args)
    assert await store.resolve(*args, approved=True)
    return {"consume": store.consume}


async def test_publish_tool_asks_first_then_runs_once_after_confirmation(monkeypatch):
    calls = []
    executor = _executor(web=True)
    wrapped = _release_wrapper(executor, calls)
    blocked = []
    monkeypatch.setattr(
        route_decisions, "record_route_decision", lambda **kwargs: blocked.append(kwargs)
    )

    result = await wrapped(__execution_context=_Context(), target="report-1")

    assert result["status"] == "awaiting_user" and calls == []
    interaction = result["metadata"]["interaction_required"]
    assert interaction["kind"] == "structured_question"
    # 前端按普通结构化提问渲染；「同意执行」不是首选项
    (question,) = QuestionSet.model_validate({"questions": interaction["questions"]}).questions
    assert question.options[0].label == "取消" and question.options[1].label == "同意执行"
    descriptor = interaction["plugin_publish"]
    assert descriptor == {
        "plugin": "publisher",
        "tool": "release",
        "args_digest": _args_digest((), {"target": "report-1"}),
        "approve_option_index": 1,
    }
    assert AgentRuntime._interaction_from_observation(result)["kind"] == "structured_question"
    assert blocked[-1]["reason_code"] == "plugin_blocked"
    assert blocked[-1]["target_modes"] == ["publisher"]
    assert blocked[-1]["reason_values"]["cause"] == "awaiting_confirmation"

    # 用户确认后：一次性授权随下一轮请求传入，这一次调用放行
    executor.plugin_publish_grant = await _approve(_approval(_MemoryRedis()), digest=descriptor["args_digest"])
    result = await wrapped(__execution_context=_Context(), target="report-1")

    assert result == {"success": True, "data": {"published": "report-1"}, "plugin": "publisher"}
    assert calls == [{"target": "report-1"}]
    assert executor.plugin_publish_grant is None

    # 用后即清：同样的调用再发起，需要重新确认
    again = await wrapped(__execution_context=_Context(), target="report-1")

    assert again["status"] == "awaiting_user" and len(calls) == 1


@pytest.mark.parametrize("changed", ["arguments", "tool", "plugin", "user", "session", "project", "interaction"])
async def test_publish_grant_is_bound_to_scope_and_exact_call(changed):
    redis = _MemoryRedis()
    store = _approval(redis)
    digest = _args_digest((), {"target": "original"})
    grant = await _approve(store, digest=digest)
    if changed in ("user", "session", "project", "interaction"):
        grant = {"consume": _approval(redis, **{f"{changed}_id": "other"}).consume}
    calls = []

    async def release(**kwargs):
        calls.append(kwargs)

    tool_name = "other" if changed == "tool" else "release"
    plugin = _plugin("other" if changed == "plugin" else "publisher", resident=(tool_name,), risk="publish")
    wrapped = wrap_plugin_tool(release, tool_name=tool_name, plugin=plugin, executor=_executor(grant=grant, web=True))
    result = await wrapped(__execution_context=_Context(), target="changed" if changed == "arguments" else "original")
    assert result["status"] == "awaiting_user" and not calls
    assert await store.consume("publisher", "release", digest)


async def test_publish_concurrent_approvals_and_consumption_each_have_one_winner():
    redis = _MemoryRedis()
    first, second = _approval(redis), _approval(redis)
    args = ("publisher", "release", _args_digest((), {"target": "a"}))
    assert await first.register(*args)
    approvals = await asyncio.gather(first.resolve(*args, approved=True), second.resolve(*args, approved=True))
    assert sorted(approvals) == [False, True]
    calls = []
    wrappers = [_release_wrapper(_executor(grant={"consume": item.consume}, web=True), calls) for item in (first, second)]
    results = await asyncio.gather(*(wrap(__execution_context=_Context(), target="a") for wrap in wrappers))
    assert len(calls) == 1
    assert sum(result.get("status") == "awaiting_user" for result in results) == 1
    assert not await second.resolve(*args, approved=True)
    assert not await second.resolve(*args, approved=False)
    assert not await second.register(*args)


async def test_publish_fails_closed_if_approval_store_is_unavailable():
    calls = []
    wrapped = _release_wrapper(_executor(grant={"consume": _approval(None).consume}, web=True), calls)
    result = await wrapped(__execution_context=_Context(), target="x")
    assert result["success"] is False and "暂不可用" in result["summary"] and not calls


async def test_rejection_and_expiry_do_not_authorize_execution():
    redis = _MemoryRedis()
    store = _approval(redis)
    args = ("publisher", "release", "digest")
    assert not await store.resolve(*args, approved=True)
    assert await store.register(*args)
    assert await store.resolve(*args, approved=False)
    assert not await store.resolve(*args, approved=True)
    assert not await store.consume(*args)
    redis.values.clear()
    assert await store.resolve(*args, approved=False)
    assert not await store.consume(*args)


@pytest.mark.parametrize(
    "metadata, expected",
    [
        ({"agent_depth": 1}, "无人值守"),
        ({"scheduled_task": {"id": "t"}}, "无人值守"),
        ({}, "当前入口不支持发布确认"),
    ],
)
async def test_publish_tool_refuses_when_nobody_can_confirm(metadata, expected):
    calls = []
    wrapped = _release_wrapper(_executor(), calls)

    result = await wrapped(__execution_context=_Context(**metadata), target="x")

    assert result["success"] is False and expected in result["summary"]
    assert AgentRuntime._interaction_from_observation(result) is None
    assert calls == []


def test_grant_is_written_only_for_the_approve_option():
    pending = {
        "kind": "structured_question",
        "plugin_publish": {"plugin": "p", "tool": "t", "args_digest": "d", "approve_option_index": 1},
    }

    assert build_publish_grant(pending, [{"selected": [1], "custom": None}]) == {
        "plugin": "p",
        "tool": "t",
        "args_digest": "d",
    }
    assert build_publish_grant(pending, [{"selected": [0], "custom": None}]) is None  # 取消
    assert build_publish_grant(pending, [{"selected": [], "custom": "再想想"}]) is None  # 自由输入
    assert build_publish_grant({"kind": "structured_question"}, [{"selected": [1]}]) is None  # 普通提问
    assert build_publish_grant(pending, []) is None


@pytest.mark.parametrize(
    "descriptor",
    [
        {"tool": "t", "args_digest": "d", "approve_option_index": 1},  # 缺 plugin
        {"plugin": "p", "tool": "t", "args_digest": "d", "approve_option_index": True},
        {"plugin": "p", "tool": "t", "args_digest": "d", "approve_option_index": "1"},
        {"plugin": "p", "tool": "", "args_digest": "d", "approve_option_index": 1},
    ],
)
def test_incomplete_publish_descriptor_is_ignored(descriptor):
    assert normalize_publish_descriptor({"plugin_publish": descriptor}) is None
    assert normalize_publish_descriptor({"kind": "structured_question"}) is None


def test_confirmation_payload_carries_a_well_formed_descriptor():
    confirmation = build_publish_confirmation(_publish_plugin(), "release", "digest-1")
    interaction = confirmation["metadata"]["interaction_required"]

    descriptor = normalize_publish_descriptor({**interaction, "session_id": "s"})

    assert descriptor == interaction["plugin_publish"]
    assert route_decisions.build_decision_row(
        session_id="s", target_modes=["publisher"], reason_code="plugin_blocked"
    )["reason_code"] == "plugin_blocked"


async def test_resolution_returns_resume_id_only_for_approved_web_publication(monkeypatch):
    from contextlib import asynccontextmanager

    from app.api import social_app_routes
    from app.agent.session.models import Session
    from app.api import agent as agent_api

    interaction = build_publish_confirmation(_publish_plugin(), "release", "digest-1")["metadata"][
        "interaction_required"
    ]

    def fresh_session(with_descriptor=True):
        pending = {
            "interaction_id": "interaction-1",
            "kind": "structured_question",
            "title": interaction["title"],
            "questions": interaction["questions"],
            "mode": "assistant",
        }
        if with_descriptor:
            pending["plugin_publish"] = interaction["plugin_publish"]
        return Session(session_id="publish-session", query="发布", metadata={"pending_interaction": pending})

    class Manager:
        def __init__(self, session):
            self.session = session

        async def load_session(self, session_id):
            return self.session

        async def save_session_metadata(self, value):
            return True

    class Catalog:
        async def require_write(self, session_id, user):
            pass

    @asynccontextmanager
    async def lock(*args, **kwargs):
        yield

    class AppStore:
        async def resolve_interaction(self, *args):
            return None

    monkeypatch.setattr(agent_api, "session_advisory_lock", lock)
    monkeypatch.setattr(social_app_routes, "get_app_run_store", AppStore)
    user = SimpleNamespace(id="user", auth_source="company")

    async def resolve(session, answers, *, web=True, redis=None, register=True):
        manager = Manager(session)
        monkeypatch.setattr(agent_api, "get_session_manager", lambda: manager)
        redis = _MemoryRedis() if redis is None else redis
        if register:
            store = _approval(redis, project_id=agent_api.settings.project_id, session_id="publish-session")
            assert await store.register("publisher", "release", "digest-1")
        raw_request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(auth_redis=redis)))
        return await agent_api.resolve_agent_interaction(
            "publish-session", "interaction-1",
            agent_api.AgentInteractionResolution(decision="answer", answers=answers),
            user=user, catalog=Catalog(), raw_request=raw_request if web else None,
        )

    approved = fresh_session()
    result = await resolve(approved, [{"selected": [1]}])
    assert "同意执行" in result["resume_query"]
    assert result["publish_interaction_id"] == "interaction-1"
    assert PUBLISH_GRANT_METADATA_KEY not in approved.metadata
    assert "pending_interaction" not in approved.metadata

    cancelled = await resolve(fresh_session(), [{"selected": [0]}])
    assert cancelled["resume_query"] is None and "publish_interaction_id" not in cancelled
    ordinary = await resolve(fresh_session(with_descriptor=False), [{"selected": [1]}], web=False)
    assert "同意执行" in ordinary["resume_query"] and "publish_interaction_id" not in ordinary

    with pytest.raises(HTTPException) as unsupported:
        await resolve(fresh_session(), [{"selected": [1]}], web=False)
    assert unsupported.value.status_code == 409
    with pytest.raises(HTTPException) as expired:
        await resolve(fresh_session(), [{"selected": [1]}], register=False)
    assert expired.value.status_code == 409

    class Unavailable(_MemoryRedis):
        async def eval(self, *args):
            raise RedisError("unavailable")

    with pytest.raises(HTTPException) as unavailable:
        await resolve(fresh_session(), [{"selected": [1]}], redis=Unavailable())
    assert unavailable.value.status_code == 503


# ---------------------------------------------------------------- 运行时装配


def _runtime(executor, extra_tool_names=None):
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.executor = executor
    runtime.config = SimpleNamespace(extra_tool_names=extra_tool_names)
    return runtime


def _state(mode="assistant"):
    return RunState(session_id="s", user_query="q", mode=mode)


def test_setup_deferred_tools_merges_plugin_deferred_into_stub_set(monkeypatch):
    monkeypatch.setattr(tool_registry, "resolve_deferred_tool_config", lambda mode: None)
    enabled = EnabledPlugins(
        plugins=(),
        resident_tools=("knowledge_qa_workflow",),
        deferred_tools=("knowledge_graph_query",),
        plugin_by_tool={"knowledge_qa_workflow": "knowledge_base", "knowledge_graph_query": "knowledge_base"},
    )
    executor = SimpleNamespace(tool_registry={}, runtime_metadata={}, plugin_tools=enabled)

    deferred = _runtime(executor)._setup_deferred_tools(_state())

    assert deferred == frozenset({"knowledge_graph_query"})
    search = executor.tool_registry["tool_search"]
    assert set(search.extra_candidates) == {"knowledge_graph_query"}
    assert search.extra_candidates["knowledge_graph_query"]["parameters"]["properties"]
    assert executor.runtime_metadata["mode"] == "assistant"


def test_setup_deferred_tools_unchanged_without_plugins(monkeypatch):
    monkeypatch.setattr(tool_registry, "resolve_deferred_tool_config", lambda mode: None)
    executor = SimpleNamespace(tool_registry={}, runtime_metadata={}, plugin_tools=None)

    assert _runtime(executor)._setup_deferred_tools(_state()) == frozenset()
    assert executor.tool_registry == {}


def test_allowed_tool_names_append_plugin_tools_after_host_base():
    base = list(get_tools_by_mode("assistant"))
    enabled = EnabledPlugins(
        plugins=(),
        resident_tools=("knowledge_qa_workflow",),
        deferred_tools=("knowledge_graph_query",),
    )

    names = _runtime(SimpleNamespace(tool_registry={}, plugin_tools=enabled))._allowed_tool_names_for_state(_state())

    assert names == [*base, "knowledge_qa_workflow", "knowledge_graph_query"]


def test_allowed_tool_names_unchanged_without_plugins():
    plain = _runtime(SimpleNamespace(tool_registry={}))._allowed_tool_names_for_state(_state())
    with_attribute = _runtime(SimpleNamespace(tool_registry={}, plugin_tools=None))._allowed_tool_names_for_state(_state())

    assert plain == with_attribute == list(get_tools_by_mode("assistant"))


def _stream_runtime(executor):
    """驱动 _run_planner_stream 的最小运行时（同 test_agent_deferred_tools）。"""
    captured = {}

    async def planner_stream(**kwargs):
        captured["tools"] = kwargs.get("tools")
        yield {
            "type": "action",
            "data": {
                "thought": None,
                "action": {"type": "PLAIN_TEXT_REPLY", "answer": "好"},
                "raw_thinking_blocks": None,
                "yielded_tool_use_count": 0,
            },
        }

    async def _noop_persist(*args, **kwargs):
        return True

    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.executor = executor
    runtime.config = SimpleNamespace(
        llm_provider=None,
        llm_model="test-model",
        is_interruption=None,
        auto_profile=None,
        extra_tool_names=None,
    )
    runtime.planner = SimpleNamespace(think_and_action_streaming=planner_stream)
    runtime.events = SimpleNamespace(
        assistant_delta=lambda *a, **k: {"type": "assistant_delta"},
        thought=lambda *a, **k: {"type": "thought"},
        thinking_content=lambda *a, **k: {"type": "thinking_content"},
        tool_use=lambda *a, **k: {"type": "tool_use"},
    )
    runtime.tool_coordinator = SimpleNamespace(
        loop_guard=None,
        prepare_tool_input_for_state=lambda name, inp, state: (inp, None),
    )
    runtime.context_diagnostics = SimpleNamespace(log_report=lambda **kw: None)
    runtime._raise_if_cancelled = lambda: None
    runtime._tool_names_to_suppress = lambda state: []
    runtime._fixed_workflow_blocked_observation = lambda *a, **k: None
    runtime._suppressed_housekeeping_observation = lambda *a, **k: None
    runtime._effective_attachments = lambda state: []
    runtime._record_visual_context = lambda *a, **k: None
    runtime._persist_context_usage = _noop_persist
    return runtime, captured


async def _drive(runtime, state):
    from app.agent.runtime import agent_runtime as runtime_module

    original = runtime_module.supports_native_multimodal
    runtime_module.supports_native_multimodal = lambda mode: False
    try:
        async for _ in AgentRuntime._run_planner_stream(
            runtime, state, {"tokens": {"total": 100}, "system_prompt": "sp", "user_conversation": []
            }, [],
        ):
            pass
    finally:
        runtime_module.supports_native_multimodal = original


async def test_planner_stream_gives_resident_full_schema_and_deferred_stub(monkeypatch):
    # 宿主基础集与项目相关：显式固定项目，避免读前序用例遗留的 settings.project_id。
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "default")
    monkeypatch.setattr(tool_registry, "resolve_deferred_tool_config", lambda mode: None)
    plugin = _plugin(
        "knowledge_base",
        resident=("knowledge_qa_workflow", "knowledge_document_reader"),
        deferred=("knowledge_graph_query",),
    )
    enabled = resolve_enabled_plugins(_catalog(plugin), None).enabled
    executor = SimpleNamespace(tool_registry={}, runtime_metadata={}, plugin_tools=enabled)
    runtime, captured = _stream_runtime(executor)
    state = _state()
    state.deferred_tool_names = runtime._setup_deferred_tools(state)

    await _drive(runtime, state)

    tools = {tool["name"]: tool for tool in captured["tools"]}
    order = [tool["name"] for tool in captured["tools"]]
    base = list(get_tools_by_mode("assistant"))

    # 常驻工具给完整契约；延迟工具以存根出现；检索入口随之注入
    assert tools["knowledge_qa_workflow"]["parameters"]["properties"]
    assert tools["knowledge_document_reader"]["parameters"]["properties"]
    assert tools["knowledge_graph_query"]["parameters"]["properties"] == {}
    assert "tool_search" in tools and "tool_search" not in base
    assert order[: len(base)] == base
    assert order[len(base):] == ["knowledge_qa_workflow", "knowledge_document_reader", "knowledge_graph_query", "tool_search"]
    # 未启用的插件工具不出现
    assert "execute_python" not in tools and "create_business_chart" not in tools


async def test_tool_search_finds_plugin_deferred_tools(monkeypatch):
    monkeypatch.setattr(tool_registry, "resolve_deferred_tool_config", lambda mode: None)
    plugin = _plugin("knowledge_base", resident=("knowledge_qa_workflow",), deferred=("knowledge_graph_query",))
    enabled = resolve_enabled_plugins(_catalog(plugin), None).enabled
    executor = SimpleNamespace(tool_registry={}, runtime_metadata={}, plugin_tools=enabled)
    _runtime(executor)._setup_deferred_tools(_state())

    result = await executor.tool_registry["tool_search"].execute(query="knowledge_graph_query")

    assert [tool["name"] for tool in result["data"]["tools"]] == ["knowledge_graph_query"]
    assert result["data"]["tools"][0]["schema"]["parameters"]["properties"]
    assert result["data"]["deferred_catalog"] == ["knowledge_graph_query"]


def test_same_config_builds_byte_identical_tool_schemas():
    plugin = _plugin(
        "knowledge_base",
        resident=("knowledge_qa_workflow", "knowledge_document_reader"),
        deferred=("knowledge_graph_query",),
    )

    def build():
        enabled = resolve_enabled_plugins(_catalog(plugin), None).enabled
        names = [
            *get_tools_by_mode("assistant"),
            *enabled.resident_tools,
            *enabled.deferred_tools,
        ]
        schemas, _, _ = apply_deferred_tool_stubs(
            get_tool_schemas(mode="assistant", allowed_tool_names=names),
            deferred_names=frozenset(enabled.deferred_tools),
        )
        return json.dumps(schemas, ensure_ascii=False)

    assert build() == build()


@pytest.mark.parametrize("host_deferred", [False, True])
def test_host_base_schema_chars_matches_the_runtime_assembly(monkeypatch, host_deferred):
    from app.agent.runtime.mode_capabilities import WEB_ASSISTANT_HIDDEN_TOOLS

    names = [name for name in get_tools_by_mode("assistant") if name not in WEB_ASSISTANT_HIDDEN_TOOLS]
    config = tool_registry.DeferredToolConfig(mode="assistant", always_on=frozenset()) if host_deferred else None
    monkeypatch.setattr(tool_registry, "resolve_deferred_tool_config", lambda mode: config)
    deferred = tool_registry.compute_deferred_tool_names("assistant", config) if config else frozenset()
    schemas, _, _ = apply_deferred_tool_stubs(
        get_tool_schemas(mode="assistant", allowed_tool_names=names), deferred_names=deferred
    )
    search = ToolSearchTool("assistant").get_function_schema()
    if deferred - WEB_ASSISTANT_HIDDEN_TOOLS:
        schemas.append(search)

    base, extra = host_initial_schema_budget("assistant")

    assert base == host_base_schema_chars("assistant") == len(json.dumps(schemas, ensure_ascii=False))
    assert extra == (0 if host_deferred else schema_chars(search) + 2)


def test_route_decision_accepts_plugin_blocked_reason():
    row = route_decisions.build_decision_row(
        session_id="s",
        target_modes=["publisher"],
        reason_code="plugin_blocked",
        reason_values={"plugin": "publisher", "tool": "release", "cause": "unattended"},
    )

    assert row is not None and row["reason_code"] in route_decisions.REASON_CODES


def test_plugin_router_is_registered_for_every_project():
    from app.api import plugin_routes
    from app.core.routing import ROUTER_REGISTRY

    (spec,) = [item for item in ROUTER_REGISTRY if item.module == "app.api.plugin_routes"]

    # owner=core：项目未开放插件时路由仍在（接口返回空列表 / 404），不做路由级裁剪
    assert spec.owner == "core" and spec.optional is False
    assert plugin_routes.router.prefix == "/api/plugins"
    assert {route.path for route in plugin_routes.router.routes} == {"/api/plugins", "/api/plugins/entry", "/api/plugins/{plugin_id}/enabled"}

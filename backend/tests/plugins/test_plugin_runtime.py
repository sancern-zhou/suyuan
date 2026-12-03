"""插件运行时：启用解析、工具注入、单工具超时、publish 确认与运行时装配（设计 §4–§8）。"""

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.agent.plugins import runtime as runtime_module
from app.agent.plugins.models import (
    DEFAULT_TOOL_TIMEOUT_SECONDS,
    AvailablePlugin,
    EnabledPlugins,
    PluginCatalog,
    PluginManifest,
    schema_chars,
)
from app.agent.plugins.runtime import (
    PUBLISH_GRANT_METADATA_KEY,
    _args_digest,
    build_publish_confirmation,
    build_publish_grant,
    host_base_schema_chars,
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


def _executor(delegation_registry=None, grant=None):
    return SimpleNamespace(
        tool_registry={},
        delegation_tool_registry=dict(delegation_registry or {}),
        plugin_publish_grant=grant,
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


def test_resolve_enables_requires_automatically():
    base = _plugin("base")
    top = _plugin("top", requires=["base"])

    outcome = resolve_enabled_plugins(_catalog(base, top), {"base": False, "top": True})

    assert _ids(outcome) == ["base", "top"]
    assert outcome.auto_enabled == ("base",)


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
    monkeypatch.setattr(runtime_module, "host_base_schema_chars", lambda mode: 0)
    monkeypatch.setattr(runtime_module, "load_plugin_catalog", lambda project_id: _catalog(_plugin("alpha")))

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


def _grant_for(**kwargs):
    return {"plugin": "publisher", "tool": "release", "args_digest": _args_digest((), kwargs)}


async def test_publish_tool_asks_first_then_runs_once_after_confirmation(monkeypatch):
    calls = []
    executor = _executor(grant=None)
    wrapped = _release_wrapper(executor, calls)
    blocked = []
    monkeypatch.setattr(
        route_decisions, "record_route_decision", lambda **kwargs: blocked.append(kwargs)
    )

    result = await wrapped(__execution_context=_Context(publish_confirmation="grant"), target="report-1")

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
    executor.plugin_publish_grant = build_publish_grant(
        {"plugin_publish": descriptor}, [{"selected": [1], "custom": None}]
    )
    result = await wrapped(__execution_context=_Context(publish_confirmation="grant"), target="report-1")

    assert result == {"success": True, "data": {"published": "report-1"}, "plugin": "publisher"}
    assert calls == [{"target": "report-1"}]
    assert executor.plugin_publish_grant is None

    # 用后即清：同样的调用再发起，需要重新确认
    again = await wrapped(__execution_context=_Context(publish_confirmation="grant"), target="report-1")

    assert again["status"] == "awaiting_user" and len(calls) == 1


async def test_publish_grant_is_bound_to_the_exact_arguments():
    calls = []
    executor = _executor(grant=_grant_for(target="report-a"))
    wrapped = _release_wrapper(executor, calls)

    result = await wrapped(__execution_context=_Context(publish_confirmation="grant"), target="report-b")

    assert result["status"] == "awaiting_user" and calls == []
    assert executor.plugin_publish_grant == _grant_for(target="report-a")


async def test_publish_grant_for_another_tool_is_ignored():
    calls = []
    executor = _executor(grant={"plugin": "publisher", "tool": "other", "args_digest": _args_digest((), {"target": "a"})})
    wrapped = _release_wrapper(executor, calls)

    result = await wrapped(__execution_context=_Context(publish_confirmation="grant"), target="a")

    assert result["status"] == "awaiting_user" and calls == []


@pytest.mark.parametrize(
    "metadata, expected",
    [
        ({"agent_depth": 1, "publish_confirmation": "grant"}, "无人值守"),
        ({"scheduled_task": {"id": "t"}, "publish_confirmation": "grant"}, "无人值守"),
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


async def test_resolution_persists_one_shot_grant_only_when_user_approves(monkeypatch):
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

    async def resolve(session, answers):
        manager = Manager(session)
        monkeypatch.setattr(agent_api, "get_session_manager", lambda: manager)
        return await agent_api.resolve_agent_interaction(
            "publish-session",
            "interaction-1",
            agent_api.AgentInteractionResolution(decision="answer", answers=answers),
            user=object(),
            catalog=Catalog(),
        )

    approved = fresh_session()
    response = await resolve(approved, [{"selected": [1]}])

    assert "同意执行" in response["resume_query"]
    assert approved.metadata[PUBLISH_GRANT_METADATA_KEY] == {
        "plugin": "publisher",
        "tool": "release",
        "args_digest": "digest-1",
    }
    assert "pending_interaction" not in approved.metadata

    cancelled = fresh_session()
    await resolve(cancelled, [{"selected": [0]}])

    assert PUBLISH_GRANT_METADATA_KEY not in cancelled.metadata

    plain_question = fresh_session(with_descriptor=False)
    await resolve(plain_question, [{"selected": [1]}])

    assert PUBLISH_GRANT_METADATA_KEY not in plain_question.metadata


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


def test_host_base_schema_chars_matches_the_runtime_assembly():
    names = list(get_tools_by_mode("assistant"))

    assert host_base_schema_chars("assistant") == sum(
        schema_chars(schema) for schema in get_tool_schemas(mode="assistant", allowed_tool_names=names)
    )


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
    assert {route.path for route in plugin_routes.router.routes} == {"/api/plugins", "/api/plugins/{plugin_id}/enabled"}

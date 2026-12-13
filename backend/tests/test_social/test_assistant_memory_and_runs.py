import asyncio
import json
from types import SimpleNamespace

import pytest

from app.agent.workflow.registry import ActiveWorkflowRegistry
from app.social.assistant_request import begin_assistant_request, end_assistant_request
from app.social.assistant_runs import AssistantRunService
from app.tools.social.assistant_runs.tool import ManageAssistantRunsTool


@pytest.fixture
def context(tmp_path):
    profile = tmp_path / "USER.md"
    profile.write_text("# Profile\n", encoding="utf-8")
    return SimpleNamespace(
        session_id="parent-a",
        runtime_mode="assistant",
        scheduled_task_context=None,
        assistant_profile_path=str(profile),
    )


@pytest.fixture
def request_scope(context):
    token = begin_assistant_request(context.session_id, "Please do the requested work")
    yield
    end_assistant_request(token)


@pytest.fixture
def run_service(tmp_path, monkeypatch):
    async def user(context):
        return SimpleNamespace(id=getattr(context, "test_owner", "user-a"))

    monkeypatch.setattr("app.social.assistant_runs.resolve_task_user", user)
    return AssistantRunService(tmp_path / "runs", ActiveWorkflowRegistry())


@pytest.mark.asyncio
async def test_delegation_result_persists_and_is_personal(context, request_scope, run_service):
    async def execute(context, **kwargs):
        kwargs["_on_session_started"]("owned-child")
        assert kwargs["force_new_session"] is True
        return {
            "success": True,
            "status": "success",
            "result": "real result",
            "data": {"files": ["resource:1"]},
        }

    # 阶段 B 起委派默认后台执行（返回 async_launched 句柄）；本用例测前台持久化，
    # 显式关闭后台默认。
    result = await run_service.launch(
        context, execute,
        {"target_mode": "office", "goal": "clean table", "run_in_background": False},
        kind="child",
    )
    run_id = result["metadata"]["assistant_run_id"]
    restarted = AssistantRunService(run_service.root, ActiveWorkflowRegistry())
    persisted = await restarted.command(context, action="result", run_id=run_id, limit=12000)
    assert persisted["status"] == "succeeded"
    assert json.loads(persisted["content"])["result"] == "real result"
    context.test_owner = "user-b"
    assert (await restarted.command(context, action="list"))["runs"] == []
    with pytest.raises(ValueError):
        await restarted.command(context, action="get", run_id=run_id)


@pytest.mark.asyncio
async def test_background_delegation_cancel_is_confirmed_from_executor(
    context, request_scope, run_service
):
    started = asyncio.Event()

    async def execute(context, **kwargs):
        kwargs["_on_session_started"]("owned-child")
        started.set()
        await asyncio.Event().wait()

    result = await run_service.launch(
        context, execute, {"target_mode": "office", "run_in_background": True}, kind="child"
    )
    run_id = result["data"]["run_id"]
    await started.wait()
    assert (await run_service.command(context, action="get", run_id=run_id))["run"][
        "status"
    ] == "running"
    cancelled = await run_service.command(context, action="cancel", run_id=run_id)
    assert cancelled["accepted"] and cancelled["status"] == "cancel_requested"
    # Allow the real coroutine's finally block to persist cancellation.
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert (await run_service.command(context, action="get", run_id=run_id))["run"][
        "status"
    ] == "cancelled"


@pytest.mark.asyncio
async def test_stale_run_unknown_never_reexecuted(context, request_scope, run_service):
    from config.settings import settings

    run_id = "delegation_" + "a" * 32
    run_service._save(
        settings.project_id, "user-a", {"run_id": run_id, "status": "running", "kind": "child"}
    )
    run = (await run_service.command(context, action="get", run_id=run_id))["run"]
    assert run["status"] == "unknown"
    assert not (await run_service.command(context, action="cancel", run_id=run_id))["accepted"]


@pytest.mark.asyncio
async def test_session_reuse_requires_owned_record(context, request_scope, run_service):
    async def execute(context, **kwargs):
        kwargs["_on_session_started"](kwargs.get("session_id") or "owned-child")
        return {"success": True, "status": "success", "metadata": {}}

    with pytest.raises(PermissionError):
        await run_service.launch(
            context, execute, {"target_mode": "office", "session_id": "someone-else"}, kind="child"
        )
    await run_service.launch(context, execute, {"target_mode": "office"}, kind="child")
    second = await run_service.launch(
        context, execute, {"target_mode": "office", "session_id": "owned-child"}, kind="child"
    )
    assert second["success"]


@pytest.mark.asyncio
async def test_steering_reports_real_acceptance(context, request_scope, run_service, monkeypatch):
    from app.agent.runtime.steering import InMemorySteeringStore, SteeringRegistry

    registry = SteeringRegistry(store=InMemorySteeringStore())
    monkeypatch.setattr("app.agent.runtime.steering.steering_registry", registry)
    started = asyncio.Event()
    release = asyncio.Event()

    async def execute(context, **kwargs):
        kwargs["_on_session_started"]("owned-office")
        started.set()
        await release.wait()
        return {"success": True, "status": "success"}

    launched = await run_service.launch(
        context, execute, {"target_mode": "office", "run_in_background": True}, kind="child"
    )
    await started.wait()
    run_id = launched["data"]["run_id"]
    try:
        assert not (
            await run_service.command(context, action="steer", run_id=run_id, message="add totals")
        )["accepted"]
        await registry.register("owned-office", "child-run", "office")
        assert (
            await run_service.command(context, action="steer", run_id=run_id, message="add totals")
        )["accepted"]
        assert (await registry.drain("owned-office", "child-run"))[0].content == "add totals"
    finally:
        release.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_runs_tool_rejects_identity_and_missing_human_grant(context, run_service):
    tool = ManageAssistantRunsTool(run_service)
    assert not (await tool.execute(context=context, action="list", owner="other"))["success"]
    assert not (await tool.execute(context=context, action="list", offset=-1))["success"]

    async def execute(**kwargs):
        raise AssertionError("unauthorized launch")

    with pytest.raises(PermissionError):
        await run_service.launch(context, execute, {"target_mode": "office"}, kind="child")


@pytest.mark.asyncio
async def test_search_rebuild_unavailable_and_does_not_touch_index():
    from app.tools.social.session_search.tool import SessionSearchTool

    tool = SessionSearchTool()
    assert "rebuild" not in tool.function_schema["parameters"]["properties"]
    assert not (await tool.execute(query="test", rebuild=True))["success"]
    assert tool._fts_index is None


def test_assistant_tool_boundary_and_prompt(monkeypatch):
    from app.agent.prompts.prompt_builder import build_react_system_prompt
    from app.agent.prompts.tool_registry import get_tools_by_mode
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "default")
    tools = get_tools_by_mode("assistant")
    # 委派运行管理保留；旧个人事工具（manage_assistant_memory 等）不回。
    assert "manage_assistant_runs" in tools
    assert "manage_assistant_memory" not in tools
    assert {"read_file", "edit_file"}.issubset(tools)
    # 记忆三件套只供后台整合器使用，不进助手交互面；常驻层 MEMORY.md 走 edit_file。
    assert {"remember_fact", "replace_memory", "remove_memory"}.isdisjoint(tools)
    # wait_task 是保留的后台任务等待工具；bash 不进助手工具集
    assert "bash" not in tools and "wait_task" in tools
    assert "edit_file" in get_tools_by_mode("office")
    # 传入记忆路径时提示词携带个人记忆契约（路径经 format_agent_path 归一化后注入），
    # 但不含档案与旧工具痕迹。
    prompt = build_react_system_prompt("assistant", memory_file_path="/private/MEMORY.md")
    assert "manage_assistant_memory" not in prompt
    assert "## 个人记忆" in prompt
    assert "MEMORY.md" in prompt
    assert "USER.md" not in prompt


@pytest.mark.asyncio
async def test_cross_worker_delegation_cancel_reuses_shared_control(
    context, request_scope, run_service
):
    from app.agent.runtime.cancellation_state import InMemoryCancellationStateStore

    store = InMemoryCancellationStateStore()
    worker_a = ActiveWorkflowRegistry(store=store, poll_interval=0.02)
    worker_b = ActiveWorkflowRegistry(store=store, poll_interval=0.02)
    run_service.registry = worker_a
    other_worker = AssistantRunService(run_service.root, worker_b)
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def execute(context, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    launched = await run_service.launch(
        context, execute, {"target_mode": "office", "run_in_background": True}, kind="child"
    )
    await started.wait()
    run_id = launched["data"]["run_id"]
    assert (await other_worker.command(context, action="get", run_id=run_id))["run"][
        "status"
    ] == "running"
    assert (await other_worker.command(context, action="cancel", run_id=run_id))["accepted"]
    await asyncio.wait_for(stopped.wait(), timeout=2)
    await asyncio.sleep(0)
    assert (await other_worker.command(context, action="get", run_id=run_id))["run"][
        "status"
    ] == "cancelled"


@pytest.mark.asyncio
async def test_nested_children_keep_owned_lineage_after_human_turn_ends(context, run_service):
    from app.social.assistant_runs import managed_delegation

    token = begin_assistant_request(context.session_id, "Run this DAG")
    ready = asyncio.Event()
    proceed = asyncio.Event()
    completed = asyncio.Event()

    async def execute(context, **kwargs):
        ready.set()
        await proceed.wait()
        service, project, owner, record = managed_delegation.get()
        child = service.child_arguments(project, owner, record, {"target_mode": "expert_analysis"})
        assert child["force_new_session"]
        child["_on_session_started"]("analysis-child")
        completed.set()
        return {"success": True, "status": "success"}

    try:
        launched = await run_service.launch(
            context, execute, {"workflow": {}, "run_in_background": True}, kind="workflow"
        )
        await ready.wait()
    finally:
        end_assistant_request(token)
    proceed.set()
    await asyncio.wait_for(completed.wait(), timeout=2)
    await asyncio.sleep(0)
    record = (await run_service.command(context, action="get", run_id=launched["data"]["run_id"]))[
        "run"
    ]
    assert record["child_sessions"] == ["analysis-child"]
    assert record["status"] == "succeeded"


@pytest.mark.asyncio
async def test_public_delegation_tools_return_queryable_run_handles(
    context, request_scope, run_service, monkeypatch
):
    from app.tools.agent_tools.call_sub_agent import CallSubAgentTool
    from app.tools.agent_tools.run_agent_workflow import RunAgentWorkflowTool

    monkeypatch.setattr("app.social.assistant_runs.AssistantRunService", lambda: run_service)

    async def child(**kwargs):
        kwargs["_on_session_started"]("owned-child")
        return {"success": True, "status": "success", "result": "Child result"}

    async def workflow(**kwargs):
        return {"success": True, "status": "success", "result": "DAG result"}

    single = CallSubAgentTool()
    monkeypatch.setattr(single, "_execute_foreground_as_subagent", child)
    # 同上：断言的是前台同步返回的 metadata.assistant_run_id。
    result = await single.execute(
        context=context, target_mode="office", goal="Prepare a table", run_in_background=False
    )
    assert (
        await run_service.command(
            context, action="get", run_id=result["metadata"]["assistant_run_id"]
        )
    )["run"]["child_session_id"] == "owned-child"
    graph = RunAgentWorkflowTool()
    monkeypatch.setattr(graph, "_execute_untracked", workflow)
    result = await graph.execute(context=context, workflow={"nodes": []}, run_in_background=False)
    assert (
        await run_service.command(
            context, action="get", run_id=result["metadata"]["assistant_run_id"]
        )
    )["run"]["kind"] == "workflow"
    assert "run_in_background" in graph.function_schema["parameters"]["properties"]


def test_run_executor_injects_bound_memory_into_tool_context():
    """执行器把运行的记忆范围盖到运行上下文：记忆工具据此确定写入目标。"""
    from app.agent.core.executor import ToolExecutor
    from app.agent.memory.memory_paths import MemoryScope

    executor = ToolExecutor.__new__(ToolExecutor)
    executor.memory_manager = SimpleNamespace(session_id="parent-a")
    executor.data_context_manager = SimpleNamespace()
    executor.llm_planner = None
    executor.runtime_mode = "assistant"
    executor.session_storage_mode = "channel"
    executor.user_identifier = "server-bound-user"
    executor.runtime_metadata = {}
    executor.authorized_input_paths = []
    executor.assistant_profile_path = "/profiles/user-a/USER.md"
    executor.memory_scope = MemoryScope("assistant", "server-bound-user")

    bound = executor._create_execution_context(1)

    assert bound.memory_scope == MemoryScope("assistant", "server-bound-user")
    assert bound.assistant_profile_path == "/profiles/user-a/USER.md"
    assert bound.session_storage_mode == "channel"
    # 没有记忆的运行不伪造范围：工具此时拒绝写入。
    executor.memory_scope = None
    assert executor._create_execution_context(1).memory_scope is None


def test_tools_are_registered_as_real_implementations():
    from app.tools import global_tool_registry

    assert isinstance(
        global_tool_registry.get_tool("manage_assistant_runs"), ManageAssistantRunsTool
    )

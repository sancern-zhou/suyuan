import asyncio
from types import SimpleNamespace

import pytest

from app.agent.context.execution_context import ExecutionContext
from app.agent.tool_adapter import call_llm_tool
from app.agent.task import todo_store
from app.tools.task_management.task_tools import TodoReadTool, TodoWriteTool


@pytest.fixture
def todo_sessions_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(todo_store, "get_sessions_dir", lambda: tmp_path)
    return tmp_path


def make_context(session_id="test-session", runtime_mode="assistant"):
    context = ExecutionContext(session_id=session_id, iteration=1, data_manager=None)
    context.runtime_mode = runtime_mode
    return context


def sample_todos():
    return [
        {"content": "Review report data", "status": "in_progress", "priority": "high"},
        {"content": "Draft a summary", "status": "pending", "priority": "medium"},
    ]


def test_tools_have_exact_schemas():
    read_schema = TodoReadTool().function_schema
    write_schema = TodoWriteTool().function_schema

    assert read_schema["name"] == "todo_read"
    assert read_schema["parameters"]["properties"] == {}
    assert read_schema["parameters"]["required"] == []
    assert write_schema["name"] == "todo_write"
    assert write_schema["parameters"]["required"] == ["todos"]
    assert set(write_schema["parameters"]["properties"]) == {"todos"}
    item = write_schema["parameters"]["properties"]["todos"]["items"]
    assert set(item["properties"]) == {"content", "status", "priority"}
    assert item["required"] == ["content", "status", "priority"]
    assert item["properties"]["status"]["enum"] == ["pending", "in_progress", "completed"]
    assert item["properties"]["priority"]["enum"] == ["high", "medium", "low"]
    assert "建议一次只标记一个" in write_schema["description"]
    assert "不强制" in write_schema["description"]


@pytest.mark.asyncio
async def test_read_and_replace_todos_return_expected_envelopes(todo_sessions_dir):
    context = make_context()
    write = await TodoWriteTool().execute(context=context, todos=sample_todos())
    read = await TodoReadTool().execute(context=context)

    assert write == {
        "status": "success",
        "success": True,
        "data": {
            "todos": sample_todos(),
            "oldTodos": [],
            "summary": {"total": 2, "pending": 1, "inProgress": 1, "completed": 0},
        },
        "summary": "已整体更新当前会话待办：共 2 项，待处理 1 项，进行中 1 项，已完成 0 项。",
    }
    assert read["status"] == "success"
    assert read["success"] is True
    assert read["data"] == {"todos": sample_todos()}
    assert "summary" not in read["data"]


@pytest.mark.asyncio
async def test_write_replaces_list_and_empty_list_clears(todo_sessions_dir):
    context = make_context()
    old = sample_todos()
    await TodoWriteTool().execute(context=context, todos=old)
    replacement = [{"content": "Publish", "status": "completed", "priority": "low"}]

    replaced = await TodoWriteTool().execute(context=context, todos=replacement)
    cleared = await TodoWriteTool().execute(context=context, todos=[])
    read = await TodoReadTool().execute(context=context)

    assert replaced["data"]["oldTodos"] == old
    assert replaced["data"]["todos"] == replacement
    assert replaced["data"]["summary"] == {
        "total": 1, "pending": 0, "inProgress": 0, "completed": 1
    }
    assert cleared["data"]["oldTodos"] == replacement
    assert cleared["data"]["todos"] == []
    assert read["data"]["todos"] == []


@pytest.mark.asyncio
async def test_invalid_write_does_not_change_previous_snapshot(todo_sessions_dir):
    context = make_context()
    original = sample_todos()
    await TodoWriteTool().execute(context=context, todos=original)

    result = await TodoWriteTool().execute(
        context=context,
        todos=[{"content": "Broken", "status": "blocked", "priority": "urgent"}],
    )
    read = await TodoReadTool().execute(context=context)

    assert result["status"] == "failed"
    assert result["success"] is False
    assert result["data"]["todos"] == []
    assert read["data"]["todos"] == original


@pytest.mark.asyncio
async def test_context_is_required_and_disallowed_mode_is_rejected(todo_sessions_dir):
    assert (await TodoReadTool().execute())["success"] is False
    disallowed = make_context(runtime_mode="query")
    assert (await TodoReadTool().execute(context=disallowed))["success"] is False
    assert (await TodoWriteTool().execute(context=disallowed, todos=sample_todos()))["success"] is False


@pytest.mark.asyncio
async def test_todos_are_isolated_by_session(todo_sessions_dir):
    first, second = make_context("session-one"), make_context("session-two")
    await TodoWriteTool().execute(context=first, todos=sample_todos())
    assert (await TodoReadTool().execute(context=second))["data"]["todos"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["todo_write", "TodoWrite"])
async def test_adapter_injects_current_execution_context(todo_sessions_dir, name):
    context = make_context()
    context.data_manager = object()

    result = await call_llm_tool(
        name,
        context,
        todos=sample_todos(),
        data_context_manager=object(),
    )

    assert result["success"] is True
    assert result["data"]["todos"] == sample_todos()
    assert await todo_store.read_todos("test-session") == sample_todos()


@pytest.mark.asyncio
async def test_todo_write_rejects_stale_run(todo_sessions_dir):
    from app.agent.runtime.ownership import run_ownership_registry

    context = make_context("todo-owned-run")
    context.tool_executor = SimpleNamespace(resource_run_id="old-run")
    await run_ownership_registry.register(context.session_id, "old-run")
    try:
        assert (await TodoWriteTool().execute(context=context, todos=sample_todos()))["success"]
        await run_ownership_registry.register(context.session_id, "new-run")
        result = await TodoWriteTool().execute(context=context, todos=[])
        assert result["success"] is False
        assert result["error"] == "stale_run_write_skipped"
        assert await todo_store.read_todos(context.session_id) == sample_todos()
    finally:
        await run_ownership_registry.revoke(context.session_id, "new-run")


@pytest.mark.asyncio
async def test_four_deliberation_modes_are_allowed(todo_sessions_dir):
    tool = TodoReadTool()
    for mode in (
        "deliberation_meteorology",
        "deliberation_monitoring",
        "deliberation_chemistry",
        "deliberation_reviewer",
    ):
        assert (await tool.execute(context=make_context(runtime_mode=mode)))["success"] is True


@pytest.mark.asyncio
async def test_parallel_tool_writes_keep_each_whole_list(todo_sessions_dir):
    context = make_context()
    first = sample_todos()
    second = [{"content": "Publish report", "status": "pending", "priority": "low"}]

    first_result, second_result = await asyncio.gather(
        TodoWriteTool().execute(context=context, todos=first),
        TodoWriteTool().execute(context=context, todos=second),
    )
    final = (await TodoReadTool().execute(context=context))["data"]["todos"]
    if final == first:
        assert first_result["data"]["oldTodos"] == second
        assert second_result["data"]["oldTodos"] == []
    else:
        assert final == second
        assert second_result["data"]["oldTodos"] == first
        assert first_result["data"]["oldTodos"] == []

"""Todo snapshots use the ordinary agent loop and its progress guards."""

import json
from types import SimpleNamespace

import pytest

from app.agent.memory.context_compressor import ContextCompressor
from app.agent.memory.session_memory import SessionMemory
from app.agent.runtime.agent_runtime import (
    TODO_REMINDER_INTERVAL,
    AgentRuntime,
    _round_progress,
    _todo_messages_since_activity,
)
from app.agent.runtime.conversation_writer import ConversationWriter
from app.agent.runtime.event_bus import RuntimeEventBus
from app.agent.runtime.types import RunState


TODOS = [{"content": "核查数据", "status": "in_progress", "priority": "high"}]


def _runtime():
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.events = RuntimeEventBus()
    return runtime


def _state():
    return RunState(session_id="todo-session", user_query="检查数据", mode="assistant")


def _tool_record(name, args=None):
    return {"tool_name": name, "tool_input": args or {}, "result": {"success": True}}


def test_todo_only_updates_are_not_business_progress():
    query = _tool_record("query_data", {"date": "2026-12-01"})
    progress, signature = _round_progress([query], None)
    assert progress
    todo = _tool_record("todo_write", {"todos": TODOS})
    progress, kept = _round_progress([todo, _tool_record("todo_read")], signature)
    assert not progress and kept == signature
    progress, kept = _round_progress([query, todo], kept)
    assert not progress and kept == signature
    progress, _ = _round_progress([_tool_record("query_data", {"date": "2026-12-02"}), todo], kept)
    assert progress


@pytest.mark.asyncio
async def test_todo_reminder_is_optional_and_restarts_after_activity(tmp_path, monkeypatch):
    from app.agent.task import todo_store

    monkeypatch.setattr(todo_store, "get_sessions_dir", lambda: tmp_path)
    state = _state()
    await todo_store.replace_todos(state.session_id, TODOS)
    session = SessionMemory(session_id=state.session_id, base_dir=str(tmp_path), use_llm_compression=False)
    runtime = _runtime()
    runtime.writer = ConversationWriter(SimpleNamespace(session=session))
    history = [{"role": "assistant", "content": "分析中"}] * (TODO_REMINDER_INTERVAL - 1)

    assert await runtime._maybe_todo_reminder(state, history) is None
    runtime._count_todo_response(state, {"type": "TOOL_CALL", "tool": "query_data"})
    # A reduced history after compaction does not reset the live counter.
    reminder = await runtime._maybe_todo_reminder(state, [])
    assert "不适用时直接忽略" in reminder
    assert json.dumps(TODOS, ensure_ascii=False) in reminder
    assert state.todo_messages_since_activity == 0
    assert session.conversation_history[-1].type == "todo_reminder"
    assert await runtime._maybe_todo_reminder(state, history) is None

    state.todo_messages_since_activity = TODO_REMINDER_INTERVAL - 1
    runtime._count_todo_response(state, {"type": "TOOL_CALL", "tool": "todo_write"})
    assert state.todo_messages_since_activity == 0
    assert await runtime._maybe_todo_reminder(state, history) is None


def test_reminder_seed_uses_latest_write_or_reminder():
    answer = {"role": "assistant", "content": "analysis"}
    write = {"role": "assistant", "content": [{"type": "tool_use", "name": "todo_write", "input": {"todos": TODOS}}]}
    reminder = {"role": "user", "content": "【系统提醒】计划清单已有一段时间未更新。"}
    assert _todo_messages_since_activity([answer] * 12 + [write, answer]) == 1
    assert _todo_messages_since_activity([answer] * 12 + [reminder, answer, answer]) == 2
    assert _todo_messages_since_activity([answer] * 12) == TODO_REMINDER_INTERVAL


def test_successful_todo_write_projects_complete_snapshot():
    runtime = _runtime()
    state = _state()
    event = runtime.events.tool_result(
        state, "call-a", {"success": True, "data": {"todos": TODOS}}, False, "todo_write"
    )
    assert runtime._todo_update_from_result(state, runtime._with_run_identity(state, event)) == {
        "type": "todo_update",
        "stream": "lifecycle",
        "data": {"session_id": state.session_id, "run_id": state.run_id, "todos": TODOS},
    }
    event["data"]["result"]["data"]["todos"] = []
    assert runtime._todo_update_from_result(state, event)["data"]["todos"] == []
    event["data"]["result"]["success"] = False
    assert runtime._todo_update_from_result(state, event) is None
    event["data"]["result"]["success"] = True
    event["data"]["session_id"] = "child-session"
    assert runtime._todo_update_from_result(state, event) is None


def test_compressor_keeps_todo_tool_names_and_inputs():
    history = [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "call-a", "name": "todo_write", "input": {"todos": TODOS}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call-a", "content": json.dumps({"success": True, "data": {"todos": TODOS}})}]},
    ]
    assert ContextCompressor(None)._truncate_tool_outputs(history) == history


def test_old_task_history_and_reminders_can_still_be_restored(tmp_path):
    session = SessionMemory(session_id="restored", base_dir=str(tmp_path), use_llm_compression=False)
    session.load_history_messages([
        {"type": "user", "content": "上次任务"},
        {"type": "tool_use", "role": "assistant", "content": [{"type": "tool_use", "id": "old", "name": "TaskList", "input": {}}]},
        {"type": "tool_result", "role": "user", "content": [{"type": "tool_result", "tool_use_id": "old", "content": "{}"}]},
        {"type": "todo_reminder", "role": "user", "content": "【系统提醒】计划清单已有一段时间未更新。"},
    ])
    history = session.get_messages_for_llm()
    assert history[1]["content"][0]["name"] == "TaskList"
    assert session.conversation_history[-1].type == "todo_reminder"
    assert _todo_messages_since_activity(history) == 0

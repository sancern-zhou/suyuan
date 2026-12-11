"""Tests for the durable session todo snapshot contract."""

import asyncio
import json

import pytest

from app.agent.task.todo_store import (
    InvalidTodoSessionId,
    delete_todos_sync,
    read_todos,
    replace_todos,
)


VALID_TODOS = [
    {"content": "Review evidence", "status": "in_progress", "priority": "high"},
    {"content": "Draft findings", "status": "pending", "priority": "medium"},
]


def test_read_todos_returns_empty_for_missing_snapshot(tmp_path, monkeypatch):
    from app.agent.task import todo_store

    monkeypatch.setattr(todo_store, "get_sessions_dir", lambda: tmp_path)
    assert asyncio.run(read_todos("valid-session")) == []


def test_replace_todos_persists_whole_list_and_returns_previous(tmp_path, monkeypatch):
    from app.agent.task import todo_store

    monkeypatch.setattr(todo_store, "get_sessions_dir", lambda: tmp_path)
    assert asyncio.run(replace_todos("valid-session", VALID_TODOS)) == []
    assert asyncio.run(read_todos("valid-session")) == VALID_TODOS

    replacement = [
        {"content": "Publish report", "status": "completed", "priority": "low"}
    ]
    assert asyncio.run(replace_todos("valid-session", replacement)) == VALID_TODOS
    assert asyncio.run(read_todos("valid-session")) == replacement
    snapshot = tmp_path / "agent_session_valid-session" / "todos.json"
    assert json.loads(snapshot.read_text(encoding="utf-8")) == replacement
    assert not list(snapshot.parent.glob(".todos-*.tmp"))


def test_empty_list_clears_snapshot(tmp_path, monkeypatch):
    from app.agent.task import todo_store

    monkeypatch.setattr(todo_store, "get_sessions_dir", lambda: tmp_path)
    asyncio.run(replace_todos("valid-session", VALID_TODOS))
    assert asyncio.run(replace_todos("valid-session", [])) == VALID_TODOS
    assert asyncio.run(read_todos("valid-session")) == []


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        {},
        [{"content": "", "status": "pending", "priority": "low"}],
        [{"content": "  ", "status": "pending", "priority": "low"}],
        [{"content": 42, "status": "pending", "priority": "low"}],
        [{"content": "A", "status": "blocked", "priority": "low"}],
        [{"content": "A", "status": "pending", "priority": "urgent"}],
        [{"content": "A", "status": "pending", "priority": "low", "id": "extra"}],
    ],
)
def test_invalid_replacement_leaves_snapshot_unchanged(tmp_path, monkeypatch, invalid):
    from app.agent.task import todo_store

    monkeypatch.setattr(todo_store, "get_sessions_dir", lambda: tmp_path)
    asyncio.run(replace_todos("valid-session", VALID_TODOS))
    with pytest.raises(ValueError):
        asyncio.run(replace_todos("valid-session", invalid))
    assert asyncio.run(read_todos("valid-session")) == VALID_TODOS


def test_corrupt_snapshot_is_surfaced(tmp_path, monkeypatch):
    from app.agent.task import todo_store

    monkeypatch.setattr(todo_store, "get_sessions_dir", lambda: tmp_path)
    path = tmp_path / "agent_session_valid-session" / "todos.json"
    path.parent.mkdir(parents=True)
    path.write_text("not JSON", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid UTF-8 JSON"):
        asyncio.run(read_todos("valid-session"))


def test_snapshot_and_session_symlinks_are_rejected(tmp_path, monkeypatch):
    from app.agent.task import todo_store

    monkeypatch.setattr(todo_store, "get_sessions_dir", lambda: tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    link = tmp_path / "agent_session_valid-session"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(PermissionError):
        asyncio.run(read_todos("valid-session"))

    link.unlink()
    link.mkdir()
    target = outside / "private.json"
    target.write_text("[]", encoding="utf-8")
    (link / "todos.json").symlink_to(target)
    with pytest.raises(PermissionError):
        asyncio.run(read_todos("valid-session"))


def test_invalid_session_id_is_typed_and_delete_is_missing_ok(tmp_path, monkeypatch):
    from app.agent.task import todo_store

    monkeypatch.setattr(todo_store, "get_sessions_dir", lambda: tmp_path)
    with pytest.raises(InvalidTodoSessionId):
        asyncio.run(read_todos("legacy.session"))
    delete_todos_sync("valid-session")


def test_parallel_replacements_keep_complete_snapshots(tmp_path, monkeypatch):
    from app.agent.task import todo_store

    monkeypatch.setattr(todo_store, "get_sessions_dir", lambda: tmp_path)
    second = [{"content": "Second", "status": "pending", "priority": "low"}]
    async def run_writes():
        await asyncio.gather(
            replace_todos("valid-session", VALID_TODOS),
            replace_todos("valid-session", second),
        )

    asyncio.run(run_writes())
    assert asyncio.run(read_todos("valid-session")) in (VALID_TODOS, second)

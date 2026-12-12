"""Durable, session-scoped TodoWrite snapshot storage."""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any

from app.utils.path_config import get_sessions_dir

_TODO_SESSION_ID = re.compile(r"[A-Za-z0-9_-]+\Z")


class InvalidTodoSessionId(ValueError):
    """Session identifiers outside the generated snapshot path contract."""


_TODO_STATUSES = frozenset({"pending", "in_progress", "completed"})
_TODO_PRIORITIES = frozenset({"high", "medium", "low"})
_TODO_FIELDS = frozenset({"content", "status", "priority"})
# A single bounded lock serializes each read/replace transaction in this process.
# Cross-run session serialization is provided by the existing analyze locks.
_STORE_LOCK = threading.Lock()


def validate_todos(todos: Any) -> list[dict[str, str]]:
    """Validate and copy the complete TodoWrite list without mutating it."""
    if not isinstance(todos, list):
        raise ValueError("todos must be a list")

    validated: list[dict[str, str]] = []
    for index, item in enumerate(todos):
        if not isinstance(item, dict) or set(item) != _TODO_FIELDS:
            raise ValueError(
                f"todos[{index}] must contain only content, status, and priority"
            )
        content = item["content"]
        status = item["status"]
        priority = item["priority"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError(f"todos[{index}].content must be a nonempty string")
        if not isinstance(status, str) or status not in _TODO_STATUSES:
            raise ValueError(f"todos[{index}].status must be pending, in_progress, or completed")
        if not isinstance(priority, str) or priority not in _TODO_PRIORITIES:
            raise ValueError(f"todos[{index}].priority must be high, medium, or low")
        validated.append({"content": content, "status": status, "priority": priority})
    return validated


def _snapshot_path(session_id: str) -> Path:
    if not isinstance(session_id, str) or not _TODO_SESSION_ID.fullmatch(session_id):
        raise InvalidTodoSessionId("session ID is outside the supported path syntax")

    try:
        sessions_root = Path(get_sessions_dir()).resolve()
        snapshot = sessions_root / f"agent_session_{session_id}" / "todos.json"
        resolved = snapshot.resolve()
    except RuntimeError as exc:
        # Path.resolve raises RuntimeError on symlink loops in Python 3.11.
        raise PermissionError("unable to resolve todo snapshot path") from exc
    if not resolved.is_relative_to(sessions_root) or resolved != snapshot or snapshot.is_symlink():
        raise PermissionError("todo snapshot must stay in its own session directory")
    return snapshot


def _read_snapshot(path: Path) -> list[dict[str, str]]:
    try:
        decoded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("todo snapshot is invalid UTF-8 JSON") from exc
    return validate_todos(decoded)


def _atomic_write(path: Path, todos: list[dict[str, str]]) -> None:
    fd, temp_name = tempfile.mkstemp(prefix=".todos-", suffix=".tmp", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(todos, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _read_sync(session_id: str) -> list[dict[str, str]]:
    with _STORE_LOCK:
        return _read_snapshot(_snapshot_path(session_id))


def _replace_sync(session_id: str, todos: list[dict[str, str]]) -> list[dict[str, str]]:
    with _STORE_LOCK:
        path = _snapshot_path(session_id)
        old_todos = _read_snapshot(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if _snapshot_path(session_id) != path:
            raise PermissionError("todo snapshot path changed during write")
        _atomic_write(path, todos)
        return old_todos


async def read_todos(session_id: str) -> list[dict[str, Any]]:
    """Read a session snapshot; a normally missing snapshot is an empty list."""
    return await asyncio.to_thread(_read_sync, session_id)


async def replace_todos(session_id: str, todos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Atomically replace the complete list and return its previous contents."""
    validated = validate_todos(todos)
    return await asyncio.to_thread(_replace_sync, session_id, validated)


def delete_todos_sync(session_id: str) -> None:
    """Delete a session snapshot for lifecycle cleanup; missing files are fine."""
    with _STORE_LOCK:
        _snapshot_path(session_id).unlink(missing_ok=True)


__all__ = ["InvalidTodoSessionId", "delete_todos_sync", "read_todos", "replace_todos", "validate_todos"]

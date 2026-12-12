"""Canonical, bounded paths for mode memory storage."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.utils.path_config import get_memory_dir, get_social_memory_dir, resolve_agent_path

_MAX_SEGMENT_LENGTH = 128
_FORBIDDEN_SEGMENTS = {".", ".."}
_FORBIDDEN_CHARS = ("/", "\\", "\x00")

# 记忆机制里唯一的模式区分：这些模式的记忆按用户隔离，工作区落在每用户目录；
# 其余模式在模式内所有用户间共享。存储、注入、工具写入与后台整合都由
# MemoryScope 驱动，运行时不再按模式分支。
USER_SCOPED_MEMORY_MODES = frozenset({"assistant", "enforcement_exam"})


@dataclass(frozen=True)
class MemoryScope:
    """一次运行的记忆目标：模式共享工作区，或某个用户的隔离工作区。"""

    mode: str
    user_id: str | None = None  # None 表示模式内所有用户共享

    @property
    def key(self) -> str:
        """存储缓存、整合队列与游标共用的键；模式共享沿用电通用的 ``mode:global``。"""
        return f"{self.mode}:{self.user_id or 'global'}"

    def workspace(self, base: Path | None = None) -> Path:
        return memory_workspace(self.mode, self.user_id, base)


def resolve_memory_scope(mode: str, user_id: str | None = None) -> MemoryScope:
    """把一次运行绑定到记忆目标。

    用户隔离模式缺少用户身份、或身份不能成为安全的路径段时直接拒绝：其记忆
    绝不能落到共享目录，也不能带着非法范围继续运行。
    """
    safe_mode = _business_mode(mode)
    if safe_mode not in USER_SCOPED_MEMORY_MODES:
        return MemoryScope(safe_mode)
    _scoped_user_id(safe_mode, user_id)
    return MemoryScope(safe_mode, user_id)


def safe_memory_segment(value: str, *, field: str) -> str:
    """Validate one path segment, allowing CJK/`@`/`.` user IDs (prod data)."""
    raw = str(value or "").strip()
    if not raw or len(raw) > _MAX_SEGMENT_LENGTH:
        raise ValueError(f"invalid memory {field}")
    if raw in _FORBIDDEN_SEGMENTS or any(ch in raw for ch in _FORBIDDEN_CHARS):
        raise ValueError(f"invalid memory {field}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise ValueError(f"invalid memory {field}")
    return raw


def _business_mode(mode: str) -> str:
    safe_mode = safe_memory_segment(mode, field="mode")
    if safe_mode == "memory_consolidator":
        raise ValueError("memory_consolidator is not a business memory mode")
    if safe_mode == "social":
        raise ValueError("social mode has been removed; use assistant")
    return safe_mode


def _scoped_user_id(mode: str, user_id: str | None) -> str:
    """Path segment of a user-scoped workspace; fails closed without a usable identity."""
    if not user_id or user_id == "global":
        raise ValueError(f"{mode} memory requires a user-scoped store (user ID missing)")
    return safe_memory_segment(str(user_id).replace(":", "_"), field="user ID")


def memory_workspace(mode: str, user_id: str | None = None, workspace: Path | None = None) -> Path:
    """Resolve the canonical workspace for one mode (or one user of a user-scoped mode)."""
    safe_mode = _business_mode(mode)
    user_scoped = safe_mode in USER_SCOPED_MEMORY_MODES
    base = (
        resolve_agent_path(workspace) if workspace is not None
        else get_social_memory_dir() if user_scoped
        else get_memory_dir()
    )
    if user_scoped:
        path = base / _scoped_user_id(safe_mode, user_id)
    else:
        path = base / safe_mode
    root = base.resolve()
    resolved = path.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("memory path escapes configured root") from exc
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved

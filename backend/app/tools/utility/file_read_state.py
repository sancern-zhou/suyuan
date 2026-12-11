"""
文件读取状态管理器 - 用于跟踪文件读取时间戳和内容

参考 Claude Code 官方实现：
- 记录文件读取时间戳（用于检测文件是否被修改）
- 记录文件内容（用于验证文件是否变化）
- 记录是否是完整读取（full read vs partial read）
- 支持过期时间（避免内存泄漏）

用途：
1. edit_file 验证文件是否在读取后被修改
2. edit_file 强制要求先读取文件（预读验证）
3. 检测并发编辑冲突
"""
import time
import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Optional, Dict, Any, Iterator
from dataclasses import dataclass, field
from threading import Lock
import structlog

logger = structlog.get_logger()

# 读取状态必须按会话隔离：同一进程内并发/连续会话不能共享“已读”记录，
# 否则新会话会拿到“重复读取已省略”的存根却看不到上一次正文。
_current_session_id: ContextVar[Optional[str]] = ContextVar(
    "file_read_state_session_id", default=None
)


@contextmanager
def session_read_scope(session_id: Optional[str]) -> Iterator[None]:
    """Bind file-read state operations to one conversation session."""
    token = _current_session_id.set(str(session_id) if session_id else None)
    try:
        yield
    finally:
        _current_session_id.reset(token)


def _session_key(file_path: str) -> str:
    session_id = _current_session_id.get()
    if not session_id:
        return file_path
    return f"{session_id}:{file_path}"


@dataclass
class ReadTimestamp:
    """
    文件读取时间戳记录

    Attributes:
        timestamp: 读取时间戳（Unix时间戳）
        content: 文件内容（完整读取时记录）
        offset: 分页读取的起始位置（None表示完整读取）
        limit: 分页读取的行数限制（None表示完整读取）
        is_partial_view: 是否是部分视图（分页读取或大文件截断）
        file_size: 文件大小（字节）
        encoding: 文件编码
    """
    timestamp: float
    content: Optional[str] = None
    offset: Optional[int] = None
    limit: Optional[int] = None
    is_partial_view: bool = False
    file_size: int = 0
    file_mtime_ns: Optional[int] = None
    file_inode: Optional[int] = None
    encoding: str = "utf-8"

    @property
    def is_full_read(self) -> bool:
        """是否是完整读取（无分页）"""
        return self.offset is None and self.limit is None


class FileReadStateManager:
    """
    文件读取状态管理器（线程安全）

    功能：
    1. 记录文件读取时间和内容
    2. 检测文件是否在读取后被修改
    3. 验证文件是否被读取过（用于edit_file预读验证）
    4. 自动清理过期记录（避免内存泄漏）
    """

    # 默认过期时间（1小时）
    DEFAULT_TTL = 3600

    def __init__(self, ttl: int = DEFAULT_TTL):
        """
        初始化状态管理器

        Args:
            ttl: 记录过期时间（秒），默认1小时
        """
        self._state: Dict[str, ReadTimestamp] = {}
        self._lock = Lock()
        self._ttl = ttl

    def set(
        self,
        file_path: str,
        content: Optional[str] = None,
        offset: Optional[int] = None,
        limit: Optional[int] = None,
        is_partial_view: bool = False,
        file_size: int = 0,
        file_mtime_ns: Optional[int] = None,
        file_inode: Optional[int] = None,
        encoding: str = "utf-8"
    ) -> None:
        """
        记录文件读取状态

        Args:
            file_path: 文件路径（绝对路径）
            content: 文件内容（完整读取时记录）
            offset: 分页读取的起始位置
            limit: 分页读取的行数限制
            is_partial_view: 是否是部分视图
            file_size: 文件大小（字节）
            encoding: 文件编码
        """
        with self._lock:
            self._state[_session_key(file_path)] = ReadTimestamp(
                timestamp=time.time(),
                content=content,
                offset=offset,
                limit=limit,
                is_partial_view=is_partial_view,
                file_size=file_size,
                file_mtime_ns=file_mtime_ns,
                file_inode=file_inode,
                encoding=encoding
            )

            # 清理过期记录
            self._cleanup_expired()

    def get(self, file_path: str) -> Optional[ReadTimestamp]:
        """
        获取文件读取状态

        Args:
            file_path: 文件路径（绝对路径）

        Returns:
            ReadTimestamp 对象，如果文件未被读取则返回 None
        """
        with self._lock:
            return self._state.get(_session_key(file_path))

    def exists(self, file_path: str) -> bool:
        """
        检查文件是否被读取过

        Args:
            file_path: 文件路径（绝对路径）

        Returns:
            True 如果文件被读取过，否则 False
        """
        return self.get(file_path) is not None

    def is_full_read(self, file_path: str) -> bool:
        """
        检查文件是否是完整读取（无分页）

        Args:
            file_path: 文件路径（绝对路径）

        Returns:
            True 如果文件是完整读取，否则 False
        """
        record = self.get(file_path)
        return record.is_full_read if record else False

    def remove(self, file_path: str) -> None:
        """
        移除文件读取状态

        Args:
            file_path: 文件路径（绝对路径）
        """
        with self._lock:
            self._state.pop(_session_key(file_path), None)

    def clear(self) -> None:
        """清空所有记录"""
        with self._lock:
            self._state.clear()

    def _cleanup_expired(self) -> None:
        """清理过期记录（内部方法，需在锁内调用）"""
        current_time = time.time()
        expired_keys = [
            path for path, record in self._state.items()
            if current_time - record.timestamp > self._ttl
        ]
        for key in expired_keys:
            del self._state[key]

        if expired_keys:
            logger.debug(
                "file_read_state_cleanup",
                expired_count=len(expired_keys),
                remaining_count=len(self._state)
            )

    def get_stats(self) -> Dict[str, Any]:
        """
        获取状态统计信息（用于调试）

        Returns:
            统计信息字典
        """
        with self._lock:
            current_time = time.time()
            full_reads = sum(
                1 for record in self._state.values() if record.is_full_read
            )
            partial_reads = len(self._state) - full_reads

            return {
                "total_files": len(self._state),
                "full_reads": full_reads,
                "partial_reads": partial_reads,
                "ttl": self._ttl,
                "oldest_record": min(
                    (record.timestamp for record in self._state.values()),
                    default=None
                ),
                "newest_record": max(
                    (record.timestamp for record in self._state.values()),
                    default=None
                )
            }


# 全局单例实例
_global_instance: Optional[FileReadStateManager] = None
_instance_lock = Lock()


def get_file_read_state() -> FileReadStateManager:
    """
    获取全局文件读取状态管理器实例（单例模式）

    Returns:
        FileReadStateManager 实例
    """
    global _global_instance

    if _global_instance is None:
        with _instance_lock:
            if _global_instance is None:
                _global_instance = FileReadStateManager()
                logger.info(
                    "file_read_state_manager_initialized",
                    ttl=_global_instance._ttl
                )

    return _global_instance


def reset_file_read_state() -> None:
    """重置全局文件读取状态管理器（主要用于测试）"""
    global _global_instance

    with _instance_lock:
        if _global_instance is not None:
            _global_instance.clear()
        _global_instance = None

    logger.info("file_read_state_manager_reset")


def restore_read_state_from_history(
    messages: list[dict[str, Any]],
    state: Optional[FileReadStateManager] = None,
    session_id: Optional[str] = None,
) -> int:
    """Restore only verified complete reads from persisted tool history.

    Persisted history may contain paged reads or stale tool results. Those are
    intentionally ignored; an edit must still perform a fresh read in either
    case. The metadata shape is deliberately small and JSON serializable.
    """
    manager = state or get_file_read_state()
    restored = 0

    def visit(value: Any) -> None:
        nonlocal restored
        if isinstance(value, dict):
            metadata = value.get("read_state")
            if isinstance(metadata, dict):
                _restore_entry(metadata, manager)
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    def _restore_entry(metadata: dict[str, Any], manager: FileReadStateManager) -> None:
        nonlocal restored
        if metadata.get("tool") != "read_file":
            return
        if metadata.get("is_partial_view") or metadata.get("offset", 0) != 0 or metadata.get("limit") is not None:
            return
        path = metadata.get("path")
        content = metadata.get("content")
        if not isinstance(path, str) or not isinstance(content, str):
            return
        try:
            stat = os.stat(path)
        except OSError:
            return
        if metadata.get("size") != stat.st_size:
            return
        if metadata.get("mtime_ns") is not None and metadata.get("mtime_ns") != stat.st_mtime_ns:
            return
        if metadata.get("inode") is not None and metadata.get("inode") != getattr(stat, "st_ino", None):
            return
        manager.set(
            path,
            content=content,
            file_size=stat.st_size,
            file_mtime_ns=stat.st_mtime_ns,
            file_inode=getattr(stat, "st_ino", None),
            encoding=str(metadata.get("encoding") or "utf-8"),
        )
        restored += 1

    if session_id:
        with session_read_scope(session_id):
            visit(messages)
    else:
        visit(messages)
    return restored

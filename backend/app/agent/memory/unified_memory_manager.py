"""
统一记忆管理器

按记忆范围（MemoryScope）管理所有对话模式的记忆存储。

核心功能：
- 范围隔离：模式共享范围在模式内所有用户间共用，用户隔离范围每用户一个工作区
- LRU缓存优化：自动清理不活跃的记忆
- 整合游标：按范围 + 会话记录增量整合位置
"""

from pathlib import Path
from typing import Dict, Any
import asyncio
import hashlib
import json
import os
import tempfile
import structlog

from app.agent.memory.memory_store import MemoryStore, ImprovedMemoryStore
from app.agent.memory.memory_paths import MemoryScope
from app.utils.path_config import get_memory_dir, resolve_agent_path

logger = structlog.get_logger(__name__)


class UnifiedMemoryManager:
    """
    统一记忆管理器（支持所有模式）

    管理所有模式的记忆存储，提供统一的记忆操作接口。
    """

    def __init__(
        self,
        base_workspace: str = None,
        max_cache_size: int = 100
    ):
        """
        初始化统一记忆管理器

        Args:
            base_workspace: 基础工作空间目录（相对于 suyuan 项目根目录）
            max_cache_size: 最大缓存范围数
        """
        # 解析相对路径为绝对路径（避免工作目录问题）
        self._custom_workspace = base_workspace is not None
        self.base_workspace = (
            resolve_agent_path(base_workspace) if base_workspace else get_memory_dir()
        )

        self.base_workspace.mkdir(parents=True, exist_ok=True)

        # MemoryStore 缓存（key 见 MemoryScope.key）
        self._memory_cache: Dict[str, MemoryStore] = {}

        self._lock = asyncio.Lock()
        self._cursor_lock = asyncio.Lock()
        self._max_cache_size = max_cache_size

        logger.info(
            "unified_memory_manager_initialized",
            base_workspace=str(self.base_workspace),
            max_cache_size=max_cache_size
        )

    def _store_base(self) -> Path | None:
        # 未指定根目录时由范围自己选默认根（模式共享 / 用户隔离各有其目录）。
        return self.base_workspace if self._custom_workspace else None

    async def get_memory(self, scope: MemoryScope) -> MemoryStore:
        """
        获取或创建某一记忆范围的存储

        Args:
            scope: 记忆范围（模式共享，或某用户的隔离工作区）

        Returns:
            该范围的 MemoryStore
        """
        cache_key = scope.key

        async with self._lock:
            if cache_key not in self._memory_cache:
                # LRU 缓存清理
                if len(self._memory_cache) >= self._max_cache_size:
                    oldest_key = next(iter(self._memory_cache))
                    del self._memory_cache[oldest_key]
                    logger.debug("memory_cache_evicted", cache_key=oldest_key)

                # 创建新的 MemoryStore（使用改进版）
                self._memory_cache[cache_key] = ImprovedMemoryStore(
                    user_id=scope.user_id or "global",
                    mode=scope.mode,
                    workspace=self._store_base()
                )
                logger.info(
                    "user_memory_created",
                    scope=cache_key,
                    mode=scope.mode,
                )

            return self._memory_cache[cache_key]

    def _cursor_path(self, scope: MemoryScope, session_id: str) -> Path:
        if not session_id:
            raise ValueError("session_id is required")
        session_key = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        return scope.workspace(self._store_base()) / ".consolidation" / f"{session_key}.json"

    async def get_consolidation_cursor(self, scope: MemoryScope, session_id: str) -> Dict[str, Any]:
        """Read the durable position for one scope and one conversation."""
        path = self._cursor_path(scope, session_id)
        async with self._cursor_lock:
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {"offset": 0, "boundary_hash": ""}
        if not isinstance(value, dict):
            return {"offset": 0, "boundary_hash": ""}
        offset = value.get("offset")
        boundary_hash = value.get("boundary_hash")
        if not isinstance(offset, int) or offset < 0 or not isinstance(boundary_hash, str):
            return {"offset": 0, "boundary_hash": ""}
        return {"offset": offset, "boundary_hash": boundary_hash}

    async def set_consolidation_cursor(
        self, scope: MemoryScope, session_id: str, offset: int, boundary_hash: str
    ) -> None:
        """Atomically commit a batch only after its extraction run completes."""
        if offset < 0 or not isinstance(boundary_hash, str):
            raise ValueError("invalid consolidation cursor")
        path = self._cursor_path(scope, session_id)
        async with self._cursor_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=path.parent, prefix=".cursor-", delete=False
                ) as handle:
                    temporary_path = Path(handle.name)
                    json.dump({"offset": offset, "boundary_hash": boundary_hash}, handle)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary_path, path)
            finally:
                if temporary_path is not None:
                    temporary_path.unlink(missing_ok=True)

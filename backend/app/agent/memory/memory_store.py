"""
通用分层记忆系统

所有对话模式共用的记忆存储：一个记忆范围（MemoryScope）对应一个工作区——
模式内共享，或按用户隔离（见 memory_paths.memory_workspace）。

核心功能：
- MEMORY.md：常驻长期记忆（会话 Agent 经 edit_file 维护，每次会话全文注入）
- 事实层 facts/*.md 见 curated_facts.CuratedFactStore（后台整合器维护）
- 提供记忆上下文给 LLM

改进版（参考 nanobot）：
- 快照隔离机制（会话内注入快照，后台更新不影响当前对话）
"""

from pathlib import Path
from typing import Optional
import structlog

logger = structlog.get_logger(__name__)

# 新建工作区时写入的 MEMORY.md 模板（管理 API 补建缺失文件时复用同一份）。
MEMORY_TEMPLATE = """# 长期记忆 (MEMORY.md)

此文件存储用户的偏好、领域知识和模式方法论。

## 用户偏好

## 领域知识

## 模式方法论
"""
# 模板自身的行（标题、说明句、章节名）：文件里只剩这些就等于还没有记忆。
_TEMPLATE_LINES = frozenset(line.strip() for line in MEMORY_TEMPLATE.splitlines() if line.strip())


def _has_memory_content(content: str) -> bool:
    """空白文件或只剩模板骨架时没有可注入的记忆；其余任何一行都算内容。"""
    return any(
        stripped and stripped not in _TEMPLATE_LINES
        for stripped in (line.strip() for line in content.splitlines())
    )


class MemoryStore:
    """
    通用分层记忆系统（支持所有模式）

    MEMORY.md：
    - 长期事实（用户偏好、模式方法论、重要数据）
    - 持久化存储
    - 自动整合到上下文
    """

    def __init__(
        self,
        user_id: Optional[str] = None,
        mode: str = "expert",
        workspace: Optional[Path] = None,
    ):
        """
        初始化记忆存储

        Args:
            user_id: 用户隔离记忆的身份；模式共享的记忆忽略此值
            mode: 模式标识
            workspace: 根目录，默认由 memory_paths 按范围解析
        """
        self.user_id = user_id or "global"  # 默认全局记忆（向后兼容）
        self.mode = mode

        # ✅ 模式专属工作空间
        self.workspace = self._init_workspace(workspace, user_id, mode)
        self.memory_file = self.workspace / "MEMORY.md"

        # 初始化文件
        self._init_files()

        logger.debug(
            "memory_store_initialized",
            user_id=self.user_id,
            mode=self.mode,
            workspace=str(self.workspace)
        )

    def _init_workspace(self, workspace: Path, user_id: str, mode: str) -> Path:
        """
        初始化模式专属工作空间

        Args:
            workspace: 基础工作空间
            user_id: 用户隔离记忆的身份；模式共享的记忆忽略此值
            mode: 模式标识

        Returns:
            模式专属工作空间路径
        """
        from .memory_paths import memory_workspace
        return memory_workspace(mode, user_id, workspace)

    def _init_files(self) -> None:
        """初始化 MEMORY.md 和 USER.md"""
        # 创建 MEMORY.md
        if not self.memory_file.exists():
            self.memory_file.write_text(MEMORY_TEMPLATE, encoding="utf-8")
            logger.info("memory_file_created", path=str(self.memory_file))

        # 创建 USER.md（用户档案，由 Agent 通过对话主动维护）
        user_file = self.workspace / "USER.md"
        if not user_file.exists():
            initial_user_profile = """# USER.md - About Your Human

*Learn about the person you're helping. Update this as you go.*

- **Name:**
- **What to call them:** You
- **Pronouns:** *(optional)*
- **Timezone:** UTC+8
- **Notes:**

## Context

*(What do they care about? What projects are they working on? What annoys them? What makes them laugh? Build this over time.)*

---

The more you know, the better you can help. But remember — you're learning about a person, not building a dossier. Respect the difference.
"""
            user_file.write_text(initial_user_profile, encoding="utf-8")
            logger.info("user_file_created", path=str(user_file))

    def get_memory_context(self) -> str:
        """
        获取记忆上下文（用于LLM）

        Returns:
            MEMORY.md的内容（如果为空则返回空字符串）
        """
        try:
            memory_content = self.memory_file.read_text(encoding="utf-8")

            if not _has_memory_content(memory_content):
                return ""

            return f"## 长期记忆\n{memory_content}"

        except Exception as e:
            logger.error(
                "failed_to_read_memory",
                error=str(e),
                exc_info=True
            )
            return ""


# ============================================================================
# 会话级常驻记忆快照
# ============================================================================

class ImprovedMemoryStore(MemoryStore):
    """Unified store with task-local resident-memory snapshots.

    Each run captures its own immutable string; cached stores can be reused by
    concurrent runs without sharing snapshots or creating temporary files.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from contextvars import ContextVar
        self._snapshot = ContextVar("resident_memory_snapshot", default=None)

    def create_snapshot(self) -> None:
        self._snapshot.set(self.read_long_term())

    def get_memory_context(self) -> str:
        snapshot = self._snapshot.get()
        if snapshot is None:
            return super().get_memory_context()
        return f"## 长期记忆\n{snapshot}" if snapshot.strip() else ""

    def cleanup_snapshot(self) -> None:
        self._snapshot.set(None)

    def read_long_term(self) -> str:
        """读取长期记忆内容"""
        try:
            if not self.memory_file.exists():
                return ""

            content = self.memory_file.read_text(encoding="utf-8")

            if not _has_memory_content(content):
                return ""

            return content

        except Exception as e:
            logger.error(
                "failed_to_read_long_term_memory",
                user_id=self.user_id,
                mode=self.mode,
                error=str(e)
            )
            return ""

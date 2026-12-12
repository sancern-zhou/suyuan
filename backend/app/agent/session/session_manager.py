"""
会话管理器

负责会话的保存、恢复、列表、删除等核心功能。
"""

import json
import structlog
from pathlib import Path
from typing import Dict, List, Optional
from datetime import datetime, timedelta

from .models import Session, SessionInfo
from app.agent.task.todo_store import InvalidTodoSessionId, delete_todos_sync
from app.utils.path_config import get_sessions_dir

logger = structlog.get_logger()


class SessionManager:
    """
    会话管理器

    功能：
    1. 会话保存与加载
    2. 会话列表管理
    3. 自动清理过期会话
    4. 会话状态查询
    """

    def __init__(
        self,
        storage_base_path: str = None,
        auto_save: bool = True,
        retention_days: int = 30
    ):
        """
        初始化会话管理器

        Args:
            storage_base_path: 存储基础路径
            auto_save: 是否自动保存
            retention_days: 会话保留天数
        """
        self.storage_path = Path(storage_base_path) if storage_base_path else get_sessions_dir()
        self.storage_path.mkdir(parents=True, exist_ok=True)

        self.auto_save = auto_save
        self.retention_days = retention_days

        # 内存缓存：{session_id: Session}
        self.sessions: Dict[str, Session] = {}
        # 缓存对应的文件签名 {session_id: (mtime_ns, size)}，用于跨进程失效：
        # worker 进程会写入 broadcast inbox 等会话文件，web 进程读取时必须
        # 感知文件变化，否则会一直返回过期缓存。
        self._session_file_sigs: Dict[str, tuple] = {}

        logger.info(
            f"SessionManager initialized with storage path: {self.storage_path}, "
            f"retention_days: {retention_days}"
        )

    def save_session(self, session: Session, update_timestamp: bool = True) -> bool:
        """
        保存会话到磁盘

        Args:
            session: 会话对象
            update_timestamp: 是否更新时间戳（默认True）

        Returns:
            是否保存成功
        """
        try:
            # 更新时间戳（除非明确禁止）
            if update_timestamp:
                session.updated_at = datetime.now()

            # 保存到内存缓存
            self.sessions[session.session_id] = session

            # 保存到磁盘
            session_file = self._get_session_file_path(session.session_id)
            session_data = session.model_dump(mode='json')

            session_file.write_text(
                json.dumps(session_data, indent=2, ensure_ascii=False),
                encoding='utf-8'
            )
            self._record_file_signature(session.session_id, session_file)

            logger.info(
                f"Session saved: {session.session_id} "
                "(resources: unified store)"
            )

            return True

        except Exception as e:
            logger.error(f"Failed to save session {session.session_id}: {e}")
            return False

    def save_session_metadata(self, session: Session, update_timestamp: bool = True) -> bool:
        """保存会话元数据。

        文件存储是单文件快照，无法像数据库一样只写 metadata；这里保持
        API 兼容，保存完整 session 快照。
        """
        return self.save_session(session, update_timestamp=update_timestamp)

    def append_session_transcript(self, session: Session, update_timestamp: bool = True) -> bool:
        """保存 append-only transcript 快照。

        文件存储没有分表增量写入，调用方负责先合并/去重 transcript，
        这里保存完整 session 文件作为本地真源。
        """
        return self.save_session(session, update_timestamp=update_timestamp)

    def replace_session_transcript(self, session: Session, update_timestamp: bool = True) -> bool:
        """替换 transcript 快照。"""
        return self.save_session(session, update_timestamp=update_timestamp)

    def _record_file_signature(self, session_id: str, session_file: Path) -> None:
        """记录会话文件的 (mtime_ns, size) 签名，供缓存失效判断。"""
        try:
            stat = session_file.stat()
            self._session_file_sigs[session_id] = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            self._session_file_sigs.pop(session_id, None)

    def _cached_copy_is_stale(self, session_id: str, session_file: Path) -> bool:
        """磁盘文件是否已被其他进程更新（签名与缓存时不一致）。"""
        cached_sig = self._session_file_sigs.get(session_id)
        if cached_sig is None:
            return True
        try:
            stat = session_file.stat()
        except OSError:
            return False
        return (stat.st_mtime_ns, stat.st_size) != cached_sig

    def load_session(self, session_id: str) -> Optional[Session]:
        """
        从磁盘加载会话

        Args:
            session_id: 会话ID

        Returns:
            会话对象，如果不存在则返回None
        """
        session_file = self._get_session_file_path(session_id)

        # 先检查内存缓存；文件被其他进程更新时（如 worker 写 broadcast inbox）
        # 重新加载，避免返回过期内容
        if session_id in self.sessions:
            if not self._cached_copy_is_stale(session_id, session_file):
                return self.sessions[session_id]
            # 文件有变化，走磁盘重载路径刷新缓存

        if not session_file.exists():
            logger.debug(f"Session not found: {session_id}")
            return None

        try:
            session_data = json.loads(session_file.read_text(encoding='utf-8'))
            session = Session(**session_data)

            # 加载到内存缓存
            self.sessions[session_id] = session
            self._record_file_signature(session_id, session_file)

            logger.info(f"Session loaded: {session_id}")

            return session

        except Exception as e:
            logger.error(f"Failed to load session {session_id}: {e}")
            # 重载失败时回退到缓存副本（若存在），避免把瞬时 IO 问题放大成会话丢失
            return self.sessions.get(session_id)

    def get_session(self, session_id: str) -> Optional[Session]:
        """
        获取会话（优先从缓存）

        Args:
            session_id: 会话ID

        Returns:
            会话对象
        """
        if session_id in self.sessions:
            return self.sessions[session_id]
        return self.load_session(session_id)

    def find_latest_session(
        self,
        parent_mode: str,
        child_mode: str
    ) -> Optional[Session]:
        """
        查找最近的子Agent会话

        Args:
            parent_mode: 父Agent模式（如 "assistant"）
            child_mode: 子Agent模式（如 "query"）

        Returns:
            最近的匹配会话，如果不存在则返回None
        """
        # 构建session ID前缀：parent_mode__to__child_mode
        session_prefix = f"{parent_mode}__to__{child_mode}__"

        # 从内存缓存中查找
        matching_sessions = [
            session for session_id, session in self.sessions.items()
            if session_id.startswith(session_prefix)
        ]

        # 如果内存中没有，从磁盘查找
        if not matching_sessions:
            pattern = f"{session_prefix}*.json"
            for file_path in self.storage_path.glob(pattern):
                try:
                    session_data = json.loads(file_path.read_text(encoding='utf-8'))
                    session = Session(**session_data)
                    matching_sessions.append(session)
                except Exception as e:
                    logger.error(f"Failed to read session file {file_path}: {e}")

        # 按更新时间降序排序，返回最近的
        if matching_sessions:
            matching_sessions.sort(key=lambda s: s.updated_at, reverse=True)
            latest_session = matching_sessions[0]
            logger.info(
                f"Found latest session: {latest_session.session_id} "
                f"(parent={parent_mode}, child={child_mode}, "
                f"updated_at={latest_session.updated_at})"
            )
            return latest_session

        logger.debug(
            f"No session found for parent={parent_mode}, child={child_mode}"
        )
        return None

    def delete_session(self, session_id: str) -> bool:
        """
        删除会话

        Args:
            session_id: 会话ID

        Returns:
            是否删除成功
        """
        try:
            # Todo 快照固定在 sessions 目录，与可自定义的会话存储路径无关。
            # 先清理快照，失败时保留会话文件供过期清理重试。
            try:
                delete_todos_sync(session_id)
            except InvalidTodoSessionId:
                pass  # 旧会话 ID 不支持 Todo 快照，继续清理会话文件。

            # 从内存删除
            if session_id in self.sessions:
                del self.sessions[session_id]
            self._session_file_sigs.pop(session_id, None)

            # 从磁盘删除
            session_file = self._get_session_file_path(session_id)
            if session_file.exists():
                session_file.unlink()

            logger.info(f"Session deleted: {session_id}")

            return True

        except Exception as exc:
            logger.error("file_session_delete_failed", session_id=session_id, error_type=type(exc).__name__)
            return False

    def list_sessions(
        self,
        limit: Optional[int] = None
    ) -> List[SessionInfo]:
        """
        列出所有会话

        Args:
            limit: 限制数量

        Returns:
            会话信息列表
        """
        sessions = []

        # 匹配所有类型的会话文件：session_*, assistant_session_*, query_session_*, report_session_*, tracing_session_*, chart_session_*, code_session_*, 以及子Agent session (*__to__*)
        patterns = [
            "session_*.json", "assistant_session_*.json", "office_session_*.json", "query_session_*.json",
            "report_session_*.json", "tracing_session_*.json", "chart_session_*.json",
            "code_session_*.json",
            "social_session_*.json",
            "*__to__*.json"  # ✅ 新增：子Agent session (parent__to__child__timestamp.json)
        ]
        for pattern in patterns:
            for file_path in self.storage_path.glob(pattern):
                try:
                    session_data = json.loads(file_path.read_text(encoding='utf-8'))
                    session = Session(**session_data)
                    sessions.append(session.to_summary())

                except Exception as e:
                    logger.error(f"Failed to read session file {file_path}: {e}")

        # 按更新时间降序排序
        sessions.sort(key=lambda x: x.updated_at, reverse=True)

        # 限制数量
        if limit:
            sessions = sessions[:limit]

        return sessions

    def archive_session(self, session_id: str) -> bool:
        """
        归档会话

        Args:
            session_id: 会话ID

        Returns:
            是否归档成功
        """
        session = self.get_session(session_id)

        if not session:
            logger.warning(f"Session not found for archiving: {session_id}")
            return False

        # 更新时间戳
        session.updated_at = datetime.now()

        return self.save_session(session)

    def cleanup_expired_sessions(self) -> int:
        """
        清理过期会话

        删除超过保留天数的会话。

        Returns:
            删除的会话数量
        """
        cutoff_date = datetime.now() - timedelta(days=self.retention_days)
        deleted_count = 0

        # 匹配所有类型的会话文件：session_*, assistant_session_*, query_session_*, report_session_*, tracing_session_*, chart_session_*, code_session_*, 以及子Agent session (*__to__*)
        patterns = [
            "session_*.json", "assistant_session_*.json", "office_session_*.json", "query_session_*.json",
            "report_session_*.json", "tracing_session_*.json", "chart_session_*.json",
            "code_session_*.json",
            "social_session_*.json",
            "*__to__*.json"  # ✅ 新增：子Agent session (parent__to__child__timestamp.json)
        ]
        for pattern in patterns:
            for file_path in self.storage_path.glob(pattern):
                try:
                    session_data = json.loads(file_path.read_text(encoding='utf-8'))
                    session = Session(**session_data)

                    # 检查是否过期
                    if session.updated_at < cutoff_date and self.delete_session(session.session_id):
                        deleted_count += 1

                except Exception as e:
                    logger.error(f"Failed to process session file {file_path}: {e}")

        if deleted_count > 0:
            logger.info(f"Cleaned up {deleted_count} expired sessions")

        return deleted_count

    def get_active_sessions(self) -> List[SessionInfo]:
        """获取所有活跃会话"""
        return self.list_sessions()

    def get_session_stats(self) -> Dict:
        """
        获取会话统计信息

        Returns:
            统计信息字典
        """
        all_sessions = self.list_sessions()

        stats = {
            "total": len(all_sessions),
            "total_data_count": 0,
            "total_visual_count": 0,
            "error_count": 0
        }

        for session_info in all_sessions:
            stats["total_data_count"] += session_info.data_count
            stats["total_visual_count"] += session_info.visual_count
            if session_info.has_error:
                stats["error_count"] += 1

        return stats

    def _get_session_file_path(self, session_id: str) -> Path:
        """获取会话文件路径"""
        return self.storage_path / f"{session_id}.json"

    def export_session(self, session_id: str, output_path: str) -> bool:
        """
        导出会话到指定路径

        Args:
            session_id: 会话ID
            output_path: 导出路径

        Returns:
            是否导出成功
        """
        session = self.get_session(session_id)

        if not session:
            logger.warning(f"Session not found for export: {session_id}")
            return False

        try:
            output_file = Path(output_path)
            output_file.parent.mkdir(parents=True, exist_ok=True)

            session_data = session.model_dump(mode='json')
            output_file.write_text(
                json.dumps(session_data, indent=2, ensure_ascii=False),
                encoding='utf-8'
            )

            logger.info(f"Session exported: {session_id} -> {output_path}")

            return True

        except Exception as e:
            logger.error(f"Failed to export session {session_id}: {e}")
            return False

    def import_session(self, input_path: str) -> Optional[Session]:
        """
        从文件导入会话

        Args:
            input_path: 导入路径

        Returns:
            会话对象，如果导入失败则返回None
        """
        try:
            input_file = Path(input_path)

            if not input_file.exists():
                logger.warning(f"Import file not found: {input_path}")
                return None

            session_data = json.loads(input_file.read_text(encoding='utf-8'))
            session = Session(**session_data)

            # 保存到本地
            self.save_session(session)

            logger.info(f"Session imported: {session.session_id}")

            return session

        except Exception as e:
            logger.error(f"Failed to import session from {input_path}: {e}")
            return None


# 全局会话管理器实例（单例模式）
_global_session_manager: Optional[SessionManager] = None


def get_session_manager() -> SessionManager:
    """获取全局会话管理器实例"""
    global _global_session_manager
    if _global_session_manager is None:
        _global_session_manager = SessionManager()
    return _global_session_manager

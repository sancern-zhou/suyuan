"""
会话数据库访问层

提供会话的 CRUD 操作，使用 SQLAlchemy ORM。
完全兼容 Anthropic 原生 content blocks 格式。

数据库 schema 设计：
- role: Anthropic 角色（user/assistant），用于 LLM 对话恢复
- msg_type: 语义类型（user/thought/action/observation/tool_result/final），用于前端展示
- content: JSONB 类型，原生支持 str 和 list（Anthropic content blocks）
"""

import json
import math
import structlog
import time
from enum import Enum
from pathlib import Path
from typing import List, Optional, Dict, Any
from datetime import date, datetime, timezone
from datetime import time as datetime_time
from decimal import Decimal
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker, load_only
from sqlalchemy import select, update, delete, func, cast, Text, case, JSON

from .models_session import SessionDB, SessionMessageDB
from .session_database import session_engine

logger = structlog.get_logger()

# 有效的语义类型集合。新增运行时公告类型必须在此登记：未登记的类型会被
# 兜底成 final，恢复会话时当成 AI 回复渲染，还会以 assistant 身份回灌模型
# （2026-12-14 技能目录公告即因此整份出现在AI回复里）。
VALID_MSG_TYPES = {
    "user",
    "thought",
    "tool_use",
    "tool_result",
    "final",
    "todo_reminder",
    "skill_catalog",
}

# These messages are rendered as conversation turns and must never be reduced
# to a preview during lightweight history restoration.
# skill_catalog 必须全量保留：轻量行截断正文会让回放时按行重算的技能目录
# 指纹失效，下一轮把整份清单重新公告一遍。
FULL_DISPLAY_CONTENT_MSG_TYPES = {"user", "final", "skill_catalog"}

MESSAGE_METADATA_EXCLUDED_KEYS = {
    "type",
    "role",
    "content",
    "data",
    "metadata",
    "timestamp",
    "thought",
    "reasoning",
    "id",
    "message_id",
    "visuals",
    "tool_use_id",
    "tool_name",
    "is_error",
}

# type -> role 映射表（确定每条消息的 Anthropic 角色）
TYPE_TO_ROLE = {
    "user": "user",
    "tool_result": "user",
    "todo_reminder": "user",
    "skill_catalog": "user",
    "thought": "assistant",
    "tool_use": "assistant",
    "final": "assistant",
}


class SessionRepository:
    """
    会话数据库访问层

    提供会话和消息的 CRUD 操作
    """

    def __init__(self):
        self.engine = session_engine

    def _pool_status(self) -> dict:
        pool = self.engine.pool
        return {
            "pool_status": pool.status(),
            "pool_size": pool.size(),
            "checked_out": pool.checkedout(),
            "overflow": pool.overflow(),
        }

    @staticmethod
    def _normalize_json_value(obj: Any) -> Any:
        """Recursively convert runtime values to JSON-compatible primitives."""
        if isinstance(obj, Enum):
            return SessionRepository._normalize_json_value(obj.value)
        if isinstance(obj, Decimal):
            value = float(obj)
            return value if math.isfinite(value) else None
        if isinstance(obj, (datetime, date, datetime_time)):
            return obj.isoformat()
        if isinstance(obj, (UUID, Path)):
            # Path 统一 POSIX 斜杠：会话 JSON 需跨 Windows/Linux 部署可迁移
            return obj.as_posix() if isinstance(obj, Path) else str(obj)
        if isinstance(obj, dict):
            return {
                str(SessionRepository._normalize_json_value(key)): (
                    SessionRepository._normalize_json_value(value)
                )
                for key, value in obj.items()
            }
        if isinstance(obj, (list, tuple)):
            return [SessionRepository._normalize_json_value(item) for item in obj]
        if isinstance(obj, (set, frozenset)):
            return [
                SessionRepository._normalize_json_value(item)
                for item in sorted(obj, key=str)
            ]
        if isinstance(obj, float):
            return obj if math.isfinite(obj) else None
        if obj is None or isinstance(obj, (str, bool, int)):
            return obj
        return str(obj)

    @staticmethod
    def _convert_json_value(obj: Any) -> Any:
        """Backward-compatible alias for JSON normalization."""
        return SessionRepository._normalize_json_value(obj)

    @staticmethod
    def _convert_decimal_to_float(obj: Any) -> Any:
        """Backward-compatible alias retained for older persistence callers."""
        return SessionRepository._normalize_json_value(obj)

    @staticmethod
    def _resolve_role_and_type(msg: Dict[str, Any]) -> tuple:
        """
        从消息中解析 role 和 msg_type

        支持多种输入格式：
        - Anthropic 原生格式：有 role 字段（user/assistant）
        - 前端简化格式：有 type 字段（user/thought/tool_use/tool_result/final）
        - 旧格式：type 字段为 assistant

        Returns:
            (role: str, msg_type: str)
        """
        # 优先使用显式 role
        explicit_role = msg.get("role")
        msg_type = msg.get("type", "")

        # 规范化 msg_type
        if msg_type == "assistant":
            msg_type = "final"

        if msg_type not in VALID_MSG_TYPES:
            msg_type = "final"  # 兜底

        # 确定角色
        if explicit_role in ("user", "assistant"):
            role = explicit_role
        else:
            role = TYPE_TO_ROLE.get(msg_type, "assistant")

        return role, msg_type

    @staticmethod
    def _serialize_content(content: Any) -> Any:
        """
        序列化 content 为 JSONB 兼容格式

        JSONB 列原生支持 str, list, dict, None，
        只需处理 Decimal 等不可序列化的类型
        """
        return SessionRepository._normalize_json_value(content)

    @staticmethod
    def _deserialize_content(content: Any) -> Any:
        """SQLAlchemy JSON columns already decode JSON; preserve literal quotes."""
        return content

    @staticmethod
    def _message_metadata(msg: Dict[str, Any]) -> Dict[str, Any]:
        """Return only small custom metadata fields for message persistence."""
        metadata = {
            k: v
            for k, v in msg.items()
            if k not in MESSAGE_METADATA_EXCLUDED_KEYS
        }
        return SessionRepository._convert_json_value(metadata)

    @staticmethod
    def _message_data(msg: Dict[str, Any]) -> Any:
        """Return message data with tool runtime fields preserved in one place."""
        msg_data = SessionRepository._convert_json_value(msg.get("data"))
        tool_fields = {
            key: msg[key]
            for key in ("tool_use_id", "tool_name", "is_error")
            if key in msg
        }
        if not tool_fields:
            return msg_data
        if msg_data is None:
            msg_data = {}
        if isinstance(msg_data, dict):
            for key, value in tool_fields.items():
                msg_data.setdefault(key, value)
        return SessionRepository._convert_json_value(msg_data)

    @staticmethod
    def _message_attachments(metadata: Any) -> List[Dict[str, Any]]:
        """Read only the lightweight attachment contract from message metadata."""
        if not isinstance(metadata, dict):
            return []
        return [
            dict(attachment)
            for attachment in metadata.get("attachments") or []
            if isinstance(attachment, dict)
        ]

    async def create_session(
        self,
        session_id: str,
        query: str,
        mode: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> SessionDB:
        """创建新会话"""
        async with AsyncSession(self.engine) as session:
            db_session = SessionDB(
                session_id=session_id,
                query=query,
                mode=mode,
                session_metadata=metadata or {},
            )
            session.add(db_session)
            await session.commit()
            await session.refresh(db_session)

            logger.info(
                "session_created_in_db",
                session_id=session_id,
                mode=mode,
                resource_store="unified"
            )
            return db_session

    async def get_session(self, session_id: str) -> Optional[SessionDB]:
        """获取会话（不包含消息）"""
        async with AsyncSession(self.engine) as session:
            stmt = select(SessionDB).where(SessionDB.session_id == session_id)
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def get_session_with_messages(
        self,
        session_id: str,
        include_messages: bool = True,
        include_artifacts: bool = True
    ) -> Optional[Dict[str, Any]]:
        """
        获取会话及其消息

        返回格式兼容 Session 模型（用于平滑迁移）
        """
        started = time.monotonic()
        metadata_ms = None
        messages_query_ms = None
        messages_convert_ms = None
        async with AsyncSession(self.engine) as session:
            # 获取会话
            stmt = select(SessionDB).where(SessionDB.session_id == session_id)
            if not include_artifacts:
                stmt = stmt.options(
                    load_only(
                        SessionDB.session_id,
                        SessionDB.query,
                        SessionDB.created_at,
                        SessionDB.updated_at,
                        SessionDB.mode,
                        SessionDB.current_step,
                        SessionDB.current_expert,
                        SessionDB.error,
                    )
                )
            metadata_started = time.monotonic()
            result = await session.execute(stmt)
            db_session = result.scalar_one_or_none()
            metadata_ms = round((time.monotonic() - metadata_started) * 1000, 2)

            if not db_session:
                logger.info(
                    "session_load_diagnostics",
                    session_id=session_id,
                    include_messages=include_messages,
                    include_artifacts=include_artifacts,
                    found=False,
                    metadata_ms=metadata_ms,
                    total_ms=round((time.monotonic() - started) * 1000, 2),
                    **self._pool_status(),
                )
                return None

            # 转换为字典格式
            session_dict = {
                "session_id": db_session.session_id,
                "query": db_session.query,
                "created_at": db_session.created_at.isoformat() if db_session.created_at else None,
                "updated_at": db_session.updated_at.isoformat() if db_session.updated_at else None,
                "mode": db_session.mode,
                "current_step": db_session.current_step,
                "current_expert": db_session.current_expert,
                "error": db_session.error,
                "metadata": db_session.session_metadata or {} if include_artifacts else {},
                "conversation_history": []
            }

            # 如果需要加载消息
            if include_messages:
                stmt_msgs = (
                    select(SessionMessageDB)
                    .where(SessionMessageDB.session_id == session_id)
                    .order_by(SessionMessageDB.sequence_number)
                )
                messages_query_started = time.monotonic()
                result_msgs = await session.execute(stmt_msgs)
                messages = result_msgs.scalars().all()
                messages_query_ms = round((time.monotonic() - messages_query_started) * 1000, 2)

                # 转换消息为前端格式
                messages_convert_started = time.monotonic()
                for msg in messages:
                    msg_dict = self._msg_to_dict(msg)
                    session_dict["conversation_history"].append(msg_dict)
                messages_convert_ms = round((time.monotonic() - messages_convert_started) * 1000, 2)

                logger.info(
                    "session_loaded_with_messages",
                    session_id=session_id,
                    message_count=len(messages)
                )

            logger.info(
                "session_load_diagnostics",
                session_id=session_id,
                include_messages=include_messages,
                include_artifacts=include_artifacts,
                found=True,
                message_count=len(session_dict["conversation_history"]),
                metadata_ms=metadata_ms,
                messages_query_ms=messages_query_ms,
                messages_convert_ms=messages_convert_ms,
                total_ms=round((time.monotonic() - started) * 1000, 2),
                **self._pool_status(),
            )
            return session_dict

    async def update_session(
        self,
        session_id: str,
        **kwargs
    ) -> bool:
        """更新会话信息"""
        started = time.monotonic()
        # 处理字段映射：metadata -> session_metadata
        if "metadata" in kwargs:
            kwargs["session_metadata"] = kwargs.pop("metadata")

        # 过滤掉无效的字段名（只保留 SessionDB 模型中定义的字段）
        valid_fields = {
            "query", "mode", "current_step", "current_expert",
            "error", "session_metadata"
        }
        filtered_kwargs = {k: v for k, v in kwargs.items() if k in valid_fields}

        async with AsyncSession(self.engine) as session:
            stmt = (
                update(SessionDB)
                .where(SessionDB.session_id == session_id)
                .values(**filtered_kwargs)
            )
            result = await session.execute(stmt)
            await session.commit()

            success = result.rowcount > 0
            if success:
                logger.info(
                    "session_updated_in_db",
                    session_id=session_id,
                    updated_fields=list(filtered_kwargs.keys()),
                    duration_ms=round((time.monotonic() - started) * 1000, 2),
                    **self._pool_status(),
                )

            return success

    async def delete_session(self, session_id: str) -> bool:
        """删除会话（级联删除消息）"""
        async with AsyncSession(self.engine) as session:
            stmt = delete(SessionDB).where(SessionDB.session_id == session_id)
            result = await session.execute(stmt)
            await session.commit()

            success = result.rowcount > 0
            if success:
                logger.info("session_deleted_from_db", session_id=session_id)

            return success

    async def list_sessions(
        self,
        mode: Optional[str] = None,
        limit: int = 100,
        offset: int = 0
    ) -> List[Dict[str, Any]]:
        """列出会话（返回摘要信息）"""
        async with AsyncSession(self.engine) as session:
            stmt = select(
                SessionDB.session_id,
                SessionDB.query,
                SessionDB.created_at,
                SessionDB.updated_at,
                SessionDB.mode,
                SessionDB.error,
                SessionDB.session_metadata,
            )

            # 过滤条件
            if mode:
                stmt = stmt.where(SessionDB.mode == mode)

            # 排序和分页
            stmt = stmt.order_by(SessionDB.created_at.desc())
            stmt = stmt.limit(limit).offset(offset)

            result = await session.execute(stmt)
            sessions = result.all()

            # 转换为摘要格式
            summaries = []
            for s in sessions:
                summaries.append({
                    "session_id": s.session_id,
                    "query": s.query[:100] if s.query else "",
                    "created_at": s.created_at.isoformat() if s.created_at else None,
                    "updated_at": s.updated_at.isoformat() if s.updated_at else None,
                    "mode": s.mode,
                    "data_count": 0,
                    "visual_count": 0,
                    "has_error": s.error is not None,
                    "metadata": self._session_summary_metadata(s.session_metadata)
                })

            return summaries

    async def get_session_summary_metadata(
        self,
        session_ids: List[str],
    ) -> Dict[str, Dict[str, Any]]:
        """Return lightweight list metadata for the requested Web sessions."""
        unique_ids = list(dict.fromkeys(session_ids))
        if not unique_ids:
            return {}

        async with AsyncSession(self.engine) as session:
            stmt = select(
                SessionDB.session_id,
                SessionDB.session_metadata,
            ).where(SessionDB.session_id.in_(unique_ids))
            rows = (await session.execute(stmt)).all()

        return {
            row.session_id: self._session_summary_metadata(row.session_metadata)
            for row in rows
        }

    def _session_summary_metadata(self, metadata: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Keep list metadata lightweight while preserving fields used by list features."""
        if not isinstance(metadata, dict):
            return {}

        summary_keys = {
            "mode",
            "is_case",
            "case_marked_at",
            "source",
            "channel",
        }
        return {key: metadata[key] for key in summary_keys if key in metadata}

    async def get_session_stats_summary(self) -> Dict[str, Any]:
        """Return aggregate session stats without loading session rows into Python."""
        async with AsyncSession(self.engine) as session:
            stmt = select(
                func.count().label("total"),
                func.literal(0).label("total_data_count"),
                func.literal(0).label("total_visual_count"),
                func.count(SessionDB.error).label("error_count"),
            )
            result = await session.execute(stmt)
            row = result.one()

            return {
                "total": int(row.total or 0),
                "total_data_count": int(row.total_data_count or 0),
                "total_visual_count": int(row.total_visual_count or 0),
                "error_count": int(row.error_count or 0),
            }

    async def save_conversation_history(
        self,
        session_id: str,
        conversation_history: List[Dict[str, Any]]
    ) -> bool:
        """
        保存会话的对话历史

        删除旧消息，插入新消息（原子操作）。
        全量重写后所有旧行 id 失效，因此把新行 id 写回传入的消息字典，
        保持"消息字典 ↔ 数据库行"的身份对应关系。
        """
        import traceback

        try:
            # 使用原始连接（避免 ORM 层的问题）
            async with self.engine.connect() as conn:
                try:
                    # 开始事务
                    async with conn.begin():
                        # 先删除旧消息
                        stmt_delete = delete(SessionMessageDB.__table__).where(
                            SessionMessageDB.__table__.c.session_id == session_id
                        )
                        await conn.execute(stmt_delete)

                        # 批量插入新消息
                        for idx, msg in enumerate(conversation_history):
                            # 解析 role 和 msg_type
                            role, msg_type = self._resolve_role_and_type(msg)

                            timestamp = self._normalize_db_timestamp(
                                msg.get("timestamp"),
                                session_id=session_id,
                            )

                            msg_data = self._message_data(msg)
                            msg_metadata_converted = self._message_metadata(msg)
                            content = self._serialize_content(msg.get("content"))

                            # 使用 Core insert（注意：使用数据库列名）
                            stmt_insert = SessionMessageDB.__table__.insert().values(
                                session_id=session_id,
                                role=role,
                                msg_type=msg_type,
                                content=content,
                                data=msg_data,
                                timestamp=timestamp,
                                metadata=msg_metadata_converted,
                                sequence_number=idx
                            ).returning(SessionMessageDB.__table__.c.id)
                            new_id = (await conn.execute(stmt_insert)).scalar_one()
                            msg["id"] = f"msg_{new_id}"

                        logger.info(
                            "conversation_history_saved",
                            session_id=session_id,
                            message_count=len(conversation_history)
                        )

                        return True
                except Exception as e:
                    logger.error(
                        "failed_to_save_conversation_history",
                        session_id=session_id,
                        error=str(e),
                        error_type=type(e).__name__,
                        traceback=traceback.format_exc()
                    )
                    return False

        except Exception as e:
            logger.error(
                "failed_to_save_conversation_history",
                session_id=session_id,
                error=str(e),
                error_type=type(e).__name__,
                traceback=traceback.format_exc()
            )
            return False

    async def sync_conversation_history_incremental(
        self,
        session_id: str,
        conversation_history: List[Dict[str, Any]]
    ) -> bool:
        """
        增量同步会话消息。

        只追加数据库中尚不存在的消息，避免每轮对话都执行
        DELETE FROM session_messages WHERE session_id = ... 导致锁等待和
        statement timeout。

        约定：
        - 以持久化身份（数据库行 id，形如 "msg_<id>"）精确对账，不做任何
          基于内容/时间戳的猜测匹配。所有读取视图（_msg_to_dict、
          _message_row_to_context_dict、_message_row_to_light_dict）都会
          携带行 id；新消息在首次落库后由本方法把 id 写回传入的字典，
          使调用方持有的内存历史与数据库行一一对应。重复插入在结构上
          不可能发生。
        - id 未命中本会话已有行（例如行已被全量重写删除）的消息按新消息
          追加，不删除旧消息。
        - 传入历史短于数据库已有消息时只追加，不做删除。
        """
        if not conversation_history:
            return True

        started = time.monotonic()
        try:
            async with AsyncSession(self.engine) as session:
                rows_started = time.monotonic()
                # Background replies append to the same transcript. Fence both
                # sequence allocation and message identity on the session row.
                await session.execute(
                    update(SessionDB)
                    .where(SessionDB.session_id == session_id)
                    .values(updated_at=SessionDB.updated_at)
                )
                stmt = (
                    select(
                        SessionMessageDB.id,
                        SessionMessageDB.sequence_number,
                    )
                    .where(SessionMessageDB.session_id == session_id)
                    .order_by(SessionMessageDB.sequence_number)
                )
                result = await session.execute(stmt)
                existing_rows = result.all()
                existing_count = len(existing_rows)
                max_seq = max(
                    (row.sequence_number for row in existing_rows),
                    default=-1,
                )
                existing_ids = {row.id for row in existing_rows}
                rows_read_ms = round((time.monotonic() - rows_started) * 1000, 2)

                diff_started = time.monotonic()
                new_messages: List[Dict[str, Any]] = []
                for msg in conversation_history:
                    row_id = self._message_row_id(msg)
                    if row_id is not None and row_id in existing_ids:
                        # 该行已存在（本轮已落库或从数据库加载），跳过。
                        # 同一行不会被两条消息重复命中：id 全局唯一。
                        continue
                    new_messages.append(msg)
                diff_ms = round((time.monotonic() - diff_started) * 1000, 2)

                if not new_messages:
                    if existing_count > len(conversation_history):
                        logger.warning(
                            "conversation_history_incoming_shorter_than_db",
                            session_id=session_id,
                            existing_count=existing_count,
                            incoming_count=len(conversation_history),
                            hint="持久化视图与数据库表示存在差异，已按行 id 确认无新消息",
                        )
                    logger.info(
                        "conversation_history_incremental_noop",
                        session_id=session_id,
                        existing_count=existing_count,
                        incoming_count=len(conversation_history),
                        rows_read_ms=rows_read_ms,
                        diff_ms=diff_ms,
                        total_ms=round((time.monotonic() - started) * 1000, 2),
                        **self._pool_status(),
                    )
                    return True

                if existing_count > len(conversation_history):
                    logger.warning(
                        "conversation_history_incoming_shorter_than_db",
                        session_id=session_id,
                        existing_count=existing_count,
                        incoming_count=len(conversation_history),
                        appending_count=len(new_messages),
                        hint="传入历史短于数据库，仅追加新消息不删除",
                    )

                rows_started = time.monotonic()
                rows = []
                for offset, msg in enumerate(new_messages):
                    sequence_number = max_seq + 1 + offset
                    role, msg_type = self._resolve_role_and_type(msg)
                    timestamp = self._normalize_db_timestamp(
                        msg.get("timestamp"),
                        session_id=session_id,
                    )

                    msg_data = self._message_data(msg)

                    rows.append(
                        {
                            "session_id": session_id,
                            "role": role,
                            "msg_type": msg_type,
                            "content": self._serialize_content(msg.get("content")),
                            "data": msg_data,
                            "timestamp": timestamp,
                            "metadata": self._message_metadata(msg),
                            "sequence_number": sequence_number,
                        }
                    )
                rows_build_ms = round((time.monotonic() - rows_started) * 1000, 2)

                insert_started = time.monotonic()
                inserted = await session.execute(
                    SessionMessageDB.__table__.insert().returning(
                        SessionMessageDB.id, sort_by_parameter_order=True
                    ),
                    rows,
                )
                inserted_ids = inserted.scalars().all()
                insert_ms = round((time.monotonic() - insert_started) * 1000, 2)

                commit_started = time.monotonic()
                await session.commit()
                commit_ms = round((time.monotonic() - commit_started) * 1000, 2)

                # 把新生成行 id 写回传入的消息字典：调用方（SessionManager
                # 内存缓存、agent 进程内 conversation_history）持有的对象与
                # 传入的是同一批引用，写回后后续保存可按 id 精确对账。
                stamp_started = time.monotonic()
                for msg, row_id in zip(new_messages, inserted_ids):
                    # 无条件改写为真实行 id：原 id 要么缺失，要么已失效
                    # （行被删除/属于其他会话），保留都会导致下次重插。
                    msg["id"] = f"msg_{row_id}"
                stamp_ms = round((time.monotonic() - stamp_started) * 1000, 2)

                logger.info(
                    "conversation_history_incremental_saved",
                    session_id=session_id,
                    existing_count=existing_count,
                    appended_count=len(new_messages),
                    incoming_count=len(conversation_history),
                    rows_read_ms=rows_read_ms,
                    diff_ms=diff_ms,
                    rows_build_ms=rows_build_ms,
                    insert_ms=insert_ms,
                    commit_ms=commit_ms,
                    stamp_ms=stamp_ms,
                    total_ms=round((time.monotonic() - started) * 1000, 2),
                    **self._pool_status(),
                )
                return True

        except Exception as e:
            logger.error(
                "failed_to_sync_conversation_history_incremental",
                session_id=session_id,
                error=str(e),
                error_type=type(e).__name__
            )
            return False

    @staticmethod
    def _message_row_id(msg: Dict[str, Any]) -> Optional[int]:
        """Parse the persisted row id ("msg_<id>") carried by a message dict."""
        raw = msg.get("id")
        if not isinstance(raw, str) or not raw.startswith("msg_"):
            return None
        try:
            return int(raw[4:])
        except ValueError:
            return None

    async def add_message(
        self,
        session_id: str,
        message: Dict[str, Any],
        sequence_number: Optional[int] = None
    ) -> bool:
        """添加单条消息"""
        async with AsyncSession(self.engine) as session:
            try:
                # 获取当前最大序号
                if sequence_number is None:
                    stmt = (
                        select(func.max(SessionMessageDB.sequence_number))
                        .where(SessionMessageDB.session_id == session_id)
                    )
                    result = await session.execute(stmt)
                    max_seq = result.scalar() or 0
                    sequence_number = max_seq + 1

                # 解析 role 和 msg_type
                role, msg_type = self._resolve_role_and_type(message)

                msg_data = self._message_data(message)
                msg_metadata = self._message_metadata(message)
                content = self._serialize_content(message.get("content"))

                db_msg = SessionMessageDB(
                    session_id=session_id,
                    role=role,
                    msg_type=msg_type,
                    content=content,
                    data=msg_data,
                    timestamp=self._normalize_db_timestamp(
                        message.get("timestamp"),
                        session_id=session_id,
                    ),
                    msg_metadata=msg_metadata,
                    sequence_number=sequence_number
                )
                session.add(db_msg)
                await session.commit()

                return True

            except Exception as e:
                await session.rollback()
                logger.error(
                    "failed_to_add_message",
                    session_id=session_id,
                    error=str(e)
                )
                return False

    def _normalize_db_timestamp(self, value: Any, session_id: Optional[str] = None) -> datetime:
        """Return a naive UTC datetime for TIMESTAMP WITHOUT TIME ZONE columns."""
        if not value:
            return datetime.utcnow()

        try:
            if isinstance(value, datetime):
                parsed = value
            elif isinstance(value, str):
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            else:
                raise TypeError(f"unsupported timestamp type: {type(value).__name__}")

            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
            return parsed
        except (ValueError, TypeError) as exc:
            logger.warning(
                "invalid_timestamp_format",
                session_id=session_id,
                timestamp=value,
                error=str(exc),
            )
            return datetime.utcnow()

    async def get_message_count(self, session_id: str) -> int:
        """获取会话的消息数量"""
        async with AsyncSession(self.engine) as session:
            stmt = (
                select(func.count())
                .where(SessionMessageDB.session_id == session_id)
            )
            result = await session.execute(stmt)
            return result.scalar() or 0

    async def list_error_messages_in_window(
        self,
        since: datetime,
        until: Optional[datetime] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """按时间窗查询 error 语义消息（运行监控用），新→旧。

        走 ix_session_messages_type_timestamp 索引；内容截断避免大对象。
        """
        conditions = [
            SessionMessageDB.msg_type == "error",
            SessionMessageDB.timestamp >= since,
        ]
        if until is not None:
            conditions.append(SessionMessageDB.timestamp < until)
        async with AsyncSession(self.engine) as session:
            stmt = (
                select(SessionMessageDB)
                .where(*conditions)
                .order_by(SessionMessageDB.timestamp.desc())
                .limit(max(int(limit), 1))
            )
            rows = (await session.execute(stmt)).scalars().all()
            results: List[Dict[str, Any]] = []
            for row in rows:
                content = self._deserialize_content(row.content)
                text = (
                    content
                    if isinstance(content, str)
                    else json.dumps(content, ensure_ascii=False) if content is not None else ""
                )
                results.append({
                    "session_id": row.session_id,
                    "timestamp": row.timestamp.isoformat() if row.timestamp else None,
                    "content": (text or "")[:300],
                })
            return results

    def _msg_to_dict(self, msg: SessionMessageDB, include_data: bool = True) -> Dict[str, Any]:
        """
        将数据库消息转换为前端字典格式

        同时包含 role（LLM 恢复用）和 type（前端展示用）
        content 直接从 JSONB 读取，无需反序列化

        ✅ 修复：始终使用数据库生成的唯一id，防止metadata中的旧id覆盖
        """
        msg_dict: Dict[str, Any] = {
            "role": msg.role,
            "type": msg.msg_type,
            "content": self._deserialize_content(msg.content),
            "timestamp": msg.timestamp.isoformat() if msg.timestamp else None,
            "id": f"msg_{msg.id}",  # ✅ 始终使用DB生成的唯一id
            "sequence_number": msg.sequence_number
        }
        if include_data and msg.data:
            msg_dict["data"] = msg.data
        if include_data and msg.msg_metadata:
            # ✅ 从metadata中排除id字段，避免覆盖DB生成的唯一id
            metadata_without_id = {k: v for k, v in msg.msg_metadata.items() if k != "id"}
            if metadata_without_id:  # 只有在有内容时才update
                msg_dict.update(metadata_without_id)
        return msg_dict

    @staticmethod
    def _legacy_row_semantics_mismatch(role: Any, msg_type: Any, content: Any) -> bool:
        """存量行是否被旧版兜底错归成 final 的运行时公告。

        ``skill_catalog`` 公告早在 2026-12-04 就写进转写，但类型直到
        2026-12-14 才登记进 ``VALID_MSG_TYPES``；此前落库时被判为未知类型并
        兜底成 ``final``，恢复会话时整份技能清单被当成 AI 回复渲染，还会以
        assistant 身份回灌模型。读到这类行时按正文识别并改回公告语义，
        无需改库，历史会话即刻修正。
        """
        if msg_type != "final":
            return False
        text = content if isinstance(content, str) else ""
        if not text:
            return False
        from app.agent.skills.listing import CATALOG_HEADING

        return text.lstrip().startswith(CATALOG_HEADING)

    @classmethod
    def _row_role_and_type(cls, row: Any, content: Any = None) -> tuple:
        """行的 (role, msg_type)，对存量的错误类型做读取侧归一化。

        ``content`` 用于显式传入该行实际正文：轻量投影的行只有
        ``display_content`` 投影列，没有 ``content`` 属性。
        """
        role, msg_type = row.role, row.msg_type
        if content is None:
            content = getattr(row, "content", None)
        if cls._legacy_row_semantics_mismatch(role, msg_type, content):
            return TYPE_TO_ROLE["skill_catalog"], "skill_catalog"
        return role, msg_type

    @classmethod
    def _message_row_to_context_dict(cls, row: Any, include_data: bool = True) -> Dict[str, Any]:
        role, msg_type = cls._row_role_and_type(row)
        message = {
            "role": role,
            "type": msg_type,
            "content": cls._deserialize_content(row.content),
            "timestamp": row.timestamp.isoformat() if row.timestamp else None,
            "id": f"msg_{row.id}",
            "sequence_number": row.sequence_number,
        }
        if include_data and getattr(row, "data", None):
            message["data"] = row.data
        attachments = cls._message_attachments(getattr(row, "msg_metadata", None))
        if attachments:
            message["attachments"] = attachments
        return message

    async def get_llm_history_messages(self, session_id: str) -> List[Dict[str, Any]]:
        """Load transcript fields needed to rebuild LLM continuation context."""
        async with AsyncSession(self.engine) as session:
            stmt = (
                select(
                    SessionMessageDB.id,
                    SessionMessageDB.role,
                    SessionMessageDB.msg_type,
                    SessionMessageDB.content,
                    SessionMessageDB.data,
                    SessionMessageDB.timestamp,
                    SessionMessageDB.sequence_number,
                )
                .where(SessionMessageDB.session_id == session_id)
                .order_by(SessionMessageDB.sequence_number)
            )
            result = await session.execute(stmt)
            return [
                self._message_row_to_context_dict(row)
                for row in result.all()
            ]

    async def get_llm_history_messages_after(
        self,
        session_id: str,
        after_sequence: int,
    ) -> List[Dict[str, Any]]:
        """Load LLM transcript rows appended after a compacted-history boundary."""
        async with AsyncSession(self.engine) as session:
            stmt = (
                select(
                    SessionMessageDB.id,
                    SessionMessageDB.role,
                    SessionMessageDB.msg_type,
                    SessionMessageDB.content,
                    SessionMessageDB.data,
                    SessionMessageDB.timestamp,
                    SessionMessageDB.sequence_number,
                )
                .where(SessionMessageDB.session_id == session_id)
                .where(SessionMessageDB.sequence_number > after_sequence)
                .order_by(SessionMessageDB.sequence_number)
            )
            result = await session.execute(stmt)
            return [
                self._message_row_to_context_dict(row)
                for row in result.all()
            ]

    async def get_active_llm_compact_state(
        self,
        session_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Return persisted compact LLM state stored separately from display transcript."""
        metadata = await self.get_session_metadata(session_id)
        if not isinstance(metadata, dict):
            return None

        compact_state = metadata.get("llm_compact_state")
        if not isinstance(compact_state, dict):
            return None
        if compact_state.get("active") is False:
            return None
        if not isinstance(compact_state.get("messages"), list):
            return None
        if not isinstance(compact_state.get("source_until_sequence"), int):
            return None

        return compact_state

    async def get_session_metadata(
        self,
        session_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Return session metadata without loading messages or artifact columns."""
        async with AsyncSession(self.engine) as session:
            stmt = (
                select(SessionDB.session_metadata)
                .where(SessionDB.session_id == session_id)
            )
            result = await session.execute(stmt)
            metadata = result.scalar_one_or_none()

        if not isinstance(metadata, dict):
            return None
        return metadata

    async def save_llm_compact_state(
        self,
        session_id: str,
        compact_state: Dict[str, Any],
    ) -> bool:
        """Persist compact LLM state in session metadata without touching transcript rows."""
        db_session = await self.get_session(session_id)
        if not db_session:
            return False

        metadata = db_session.session_metadata or {}
        if not isinstance(metadata, dict):
            metadata = {}
        metadata = dict(metadata)
        metadata["llm_compact_state"] = compact_state

        return await self.update_session(
            session_id,
            metadata=metadata,
        )

    async def save_context_usage(
        self,
        session_id: str,
        context_usage: Dict[str, Any],
    ) -> bool:
        """Persist the latest context-usage snapshot in session metadata."""
        db_session = await self.get_session(session_id)
        if not db_session:
            return False

        metadata = db_session.session_metadata or {}
        if not isinstance(metadata, dict):
            metadata = {}
        metadata = dict(metadata)
        metadata["context_usage"] = context_usage

        return await self.update_session(
            session_id,
            metadata=metadata,
        )

    async def get_display_history_messages_light(self, session_id: str) -> List[Dict[str, Any]]:
        """Load display text plus the small attachment contract, without result data."""
        async with AsyncSession(self.engine) as session:
            stmt = (
                select(
                    SessionMessageDB.id,
                    SessionMessageDB.role,
                    SessionMessageDB.msg_type,
                    SessionMessageDB.content,
                    SessionMessageDB.msg_metadata,
                    SessionMessageDB.timestamp,
                    SessionMessageDB.sequence_number,
                )
                .where(SessionMessageDB.session_id == session_id)
                .order_by(SessionMessageDB.sequence_number)
            )
            result = await session.execute(stmt)
            return [
                self._message_row_to_context_dict(row, include_data=False)
                for row in result.all()
            ]

    def _message_row_to_light_dict(self, row: Any) -> Dict[str, Any]:
        """
        将数据库消息行转换为轻量级字典

        ⚠️ 轻量级策略：
        - 不查询 data 字段（避免传输大型 result 数据）
        - content 保持完整，content_preview 只用于工具名称识别
        - 性能优化：首屏恢复速度提升 3-5 倍
        """
        display_content = getattr(row, "display_content", None)
        content_preview = row.content_preview or ""
        has_full_display_content = display_content is not None
        # 归一化判定按完整正文：display_content 覆盖的正是 user/final/
        # skill_catalog，缺它时退回预览（预览也以标题开头，足够识别）。
        role, msg_type = self._row_role_and_type(
            row,
            display_content if has_full_display_content else content_preview,
        )

        msg_dict: Dict[str, Any] = {
            "role": role,
            "type": msg_type,
            "content": display_content if has_full_display_content else content_preview,
            "timestamp": row.timestamp.isoformat() if row.timestamp else None,
            "id": f"msg_{row.id}",
            "sequence_number": row.sequence_number,
            "is_lightweight": True,
        }
        if not has_full_display_content:
            msg_dict["content_preview"] = content_preview
        attachments = self._message_attachments(getattr(row, "msg_metadata", None))
        if attachments:
            msg_dict["attachments"] = attachments

        # ✅ 从 content_preview 中提取工具名称（用于前端显示）
        # tool_use 消息的 content 通常包含："调用工具：check_order" 等信息
        if msg_type == "tool_use" and content_preview:
            content = content_preview
            # 尝试从 content 中提取工具名称（兼容多种格式）
            import re
            # 格式1：调用工具：tool_name
            # 格式2：执行【tool_name】
            # 格式3：Tool Use: tool_name
            tool_match = re.search(r'(?:调用工具|执行【|Tool Use:)\s*([^】:\n]+)', content)
            if tool_match:
                tool_name = tool_match.group(1).strip()
                msg_dict["data"] = {"tool_name": tool_name}

        # ✅ 恢复待确认面板：轻量 tool_result 行只提取 human_feedback 子树，
        # 组装成与完整 data 相同的嵌套结构供前端会话恢复重放识别。
        if msg_type == "tool_result":
            human_feedback = getattr(row, "human_feedback", None)
            if isinstance(human_feedback, str):
                try:
                    human_feedback = json.loads(human_feedback)
                except (TypeError, ValueError):
                    human_feedback = None
            if isinstance(human_feedback, dict) and human_feedback:
                data = msg_dict.get("data") if isinstance(msg_dict.get("data"), dict) else {}
                result_data = data.get("result") if isinstance(data.get("result"), dict) else {}
                inner = (
                    result_data.get("data") if isinstance(result_data.get("data"), dict) else {}
                )
                inner["human_feedback"] = human_feedback
                result_data["data"] = inner
                data["result"] = result_data
                msg_dict["data"] = data

        ui_command = getattr(row, "ui_command", None)
        if isinstance(ui_command, dict) and ui_command:
            data = msg_dict.get("data") if isinstance(msg_dict.get("data"), dict) else {}
            result_data = data.get("result") if isinstance(data.get("result"), dict) else {}
            result_data["ui_command"] = ui_command
            data["result"] = result_data
            msg_dict["data"] = data

        # ✅ 轻量 final 行回填交付所有权（run/资源组关联），供前端把资源组
        # 归属到产生它的回复；缺了则恢复会话不渲染成果卡与内嵌 HTML 报告。
        if msg_type == "final":
            ownership: Dict[str, Any] = {}
            for key in ("run_id", "resource_ids", "resource_group_ids", "resource_run_ids"):
                value = getattr(row, f"ownership_{key}", None)
                # 驱动/JSON 处理器可能已解码（裸值），也可能仍返回 JSON 文本；
                # 仅在文本形似 JSON 时解析，失败保留原值（如裸 run_id 字符串）。
                if isinstance(value, str) and value[:1] in ("{", "[", '"'):
                    try:
                        value = json.loads(value)
                    except (TypeError, ValueError):
                        pass
                if value not in (None, "", []):
                    ownership[key] = value
            if ownership:
                data = msg_dict.get("data") if isinstance(msg_dict.get("data"), dict) else {}
                msg_dict["data"] = {**data, **ownership}

        return msg_dict

    async def get_messages_before(
        self,
        session_id: str,
        before_sequence: Optional[int] = None,
        limit: int = 30,
        include_data: bool = True
    ) -> Dict[str, Any]:
        """
        游标分页获取消息

        Args:
            session_id: 会话ID
            before_sequence: 游标，加载 sequence_number < before 的消息
            limit: 每次加载数量

        Returns:
            {
                "messages": [...],       # 按 sequence_number 升序排列
                "has_more": bool,
                "oldest_sequence": int | None,
                "total_count": int
            }
        """
        async with AsyncSession(self.engine) as session:
            # 先获取总数
            total_count_stmt = (
                select(func.count())
                .where(SessionMessageDB.session_id == session_id)
            )
            total_result = await session.execute(total_count_stmt)
            total_count = total_result.scalar() or 0

            # 查询消息（降序取 limit 条，再升序返回）
            if not include_data:
                content_text = cast(SessionMessageDB.content, Text)
                # Keep user/final text complete. Only process messages use a
                # preview; truncating JSON text can split a \uXXXX escape and
                # also cuts long final answers shown in restored sessions.
                # 轻量行不加载完整 data，但待确认面板依赖 tool_result 中的
                # human_feedback 子树，必须在数据库层单独提取（避免整包 5MB data）。
                stmt = (
                    select(
                        SessionMessageDB.id,
                        SessionMessageDB.role,
                        SessionMessageDB.msg_type,
                        SessionMessageDB.content,
                        SessionMessageDB.msg_metadata,
                        SessionMessageDB.timestamp,
                        SessionMessageDB.sequence_number,
                        case(
                            (
                                SessionMessageDB.msg_type.in_(FULL_DISPLAY_CONTENT_MSG_TYPES),
                                SessionMessageDB.content,
                            ),
                            else_=None,
                        ).label("display_content"),
                        func.substring(content_text, 1, 2000).label("content_preview"),
                        case(
                            (
                                SessionMessageDB.msg_type == "tool_result",
                                SessionMessageDB.data[("result", "data", "human_feedback")],
                            ),
                            else_=None,
                        ).label("human_feedback"),
                        # 工作区命令（如 open_work_order_review）挂在 result 顶层，
                        # 体积很小；恢复会话时前端依赖它重放右侧工作台展开。
                        case(
                            (
                                SessionMessageDB.msg_type == "tool_result",
                                cast(
                                    func.json_extract_path(
                                        SessionMessageDB.data,
                                        "result",
                                        "ui_command",
                                    ),
                                    JSON,
                                ),
                            ),
                            else_=None,
                        ).label("ui_command"),
                        # 终态消息的所有权投影（run_id/资源关联）：轻量行不带完整
                        # data，但前端 replyOutcomes 依赖这些字段把资源组关联到
                        # 产生它的回复（缺了则恢复会话不渲染成果卡/内嵌 HTML）。
                        case(
                            (
                                SessionMessageDB.msg_type == "final",
                                SessionMessageDB.data["run_id"],
                            ),
                            else_=None,
                        ).label("ownership_run_id"),
                        case(
                            (
                                SessionMessageDB.msg_type == "final",
                                SessionMessageDB.data["resource_ids"],
                            ),
                            else_=None,
                        ).label("ownership_resource_ids"),
                        case(
                            (
                                SessionMessageDB.msg_type == "final",
                                SessionMessageDB.data["resource_group_ids"],
                            ),
                            else_=None,
                        ).label("ownership_resource_group_ids"),
                        case(
                            (
                                SessionMessageDB.msg_type == "final",
                                SessionMessageDB.data["resource_run_ids"],
                            ),
                            else_=None,
                        ).label("ownership_resource_run_ids"),
                    )
                    .where(SessionMessageDB.session_id == session_id)
                )
            else:
                stmt = (
                    select(SessionMessageDB)
                    .where(SessionMessageDB.session_id == session_id)
                )
            if before_sequence is not None:
                stmt = stmt.where(SessionMessageDB.sequence_number < before_sequence)

            stmt = stmt.order_by(SessionMessageDB.sequence_number.desc()).limit(limit)
            result = await session.execute(stmt)
            messages = list(reversed(result.scalars().all() if include_data else result.all()))

            oldest_sequence = messages[0].sequence_number if messages else None
            has_more = oldest_sequence is not None and oldest_sequence > 0

            return {
                "messages": [
                    self._msg_to_dict(msg, include_data=include_data) if include_data
                    else self._message_row_to_light_dict(msg)
                    for msg in messages
                ],
                "has_more": has_more,
                "oldest_sequence": oldest_sequence,
                "total_count": total_count
            }


# 全局单例
_session_repository: Optional[SessionRepository] = None


def get_session_repository() -> SessionRepository:
    """获取会话仓库单例"""
    global _session_repository
    if _session_repository is None:
        _session_repository = SessionRepository()
    return _session_repository

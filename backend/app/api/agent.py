"""
ReAct Agent API Routes

ReAct Agent 的 REST API 路由
"""

from fastapi import APIRouter, HTTPException, Body, Depends, Query, Request
from redis.exceptions import RedisError
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime, timezone
from pathlib import Path
import asyncio
from functools import lru_cache
import json
import structlog
import uuid

from app.agent import create_react_agent
from app.utils.async_cleanup import close_async_generator
from app.utils.json_safety import dumps_safe
from app.agent.active_contexts import (
    ACTIVE_CONTEXTS_KEY,
    active_contexts_metadata,
    effective_active_context_items,
    resolve_active_contexts,
)
from app.agent.plugins.runtime import (
    build_publish_grant,
    normalize_publish_descriptor,
)
from app.agent.plugins.publish_approval import PublishApprovalStore
from app.agent.runtime.detached_stream import RunEventStream
from app.agent.session import Session, get_session_manager
from app.agent.session.workspace_routing import (
    bind_workspace_request_to_source_query,
    is_workspace_approval_required,
    is_workspace_promotion,
)
from app.agent.session.conversation_persistence import ConversationPersistenceService
from app.agent.user_questions import format_answers, validate_answers
from app.agent.runtime.cancellation import PauseCheckpointError, cancellation_registry
from app.agent.runtime.steering import steering_registry
from app.agent.runtime.ownership import run_ownership_registry
from app.agent.runtime.question_interactions import (
    QuestionTargetStale,
    SAME_RUN,
    bind_question_target,
    question_interaction_store,
    question_target_matches,
)
from app.agent.runtime.session_advisory_lock import SessionRunConflict, session_advisory_lock
from app.agent.selection_context import (
    InvalidContextReference,
    load_skill_selection,
    resource_refs_to_message_attachments,
    select_conversation_resources,
)
from app.agent.resources.resource_service import SessionResourceService
from app.auth.dependencies import require_admin_user, require_current_user
from app.auth.models import CurrentUser
from app.boards.application import BoardApplicationService
from app.boards.service import BoardNotFound, BoardVersionConflict, BoardVersionNotFound
from app.conversations import ConversationSource
from app.conversations.dependencies import get_conversation_catalog
from app.conversations.service import ConversationCatalogService
from app.core.sse import create_sse_response
from app.db.session_database import session_async_session as async_session
from app.services.llm_service import llm_service
from app.tools import global_tool_registry
from config.settings import settings

from app.api.tool_routes import router as tool_router

logger = structlog.get_logger()

router = APIRouter(prefix="/api/agent", tags=["agent"])


def _publish_approval_store(raw_request: Request, user: CurrentUser, session_id: str, interaction_id: str):
    return PublishApprovalStore(
        getattr(raw_request.app.state, "auth_redis", None),
        project_id=settings.project_id, user_id=user.id,
        session_id=session_id, interaction_id=interaction_id,
    )


def _safe_preview(value: Any, max_chars: int = 100) -> str:
    if value is None:
        return "empty"
    if isinstance(value, str):
        return value[:max_chars] if value else "empty"
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:max_chars]
    except Exception:
        return repr(value)[:max_chars]


async def _await_cancellation_resistant(awaitable):
    """Finish a transcript commit even if the disconnected SSE is cancelled again.

    只用于不携带 ContextVar 作用域的普通协程。新 Task 会复制 Context，
    生成器关闭必须用 close_async_generator 在当前 Context 完成。
    """
    task = asyncio.create_task(awaitable)
    current = asyncio.current_task()
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if current is not None and hasattr(current, "uncancel"):
                while current.cancelling():
                    current.uncancel()
    return task.result()


def _detached_run_stream(raw_request: Request) -> Optional[RunEventStream]:
    """构建脱离型 run 的事件镜像；功能关闭或 Redis 未配置时返回 None。"""
    if not settings.agent_detached_runs_enabled:
        return None
    app = getattr(raw_request, "app", None)
    if app is None:
        return None
    return RunEventStream.from_app(app)


async def _finish_detached_run(
    gen: Any,
    stream: RunEventStream,
    stream_id: str,
) -> None:
    try:
        await close_async_generator(gen)
    except Exception:
        logger.warning(
            "detached_run_generator_close_failed",
            stream_id=stream_id,
            exc_info=True,
        )
    finally:
        await _await_cancellation_resistant(stream.close(stream_id))


async def _publish_detached_timeout_frame(
    stream: RunEventStream,
    stream_id: str,
    *,
    max_seconds: float,
) -> None:
    """detached 运行超时：先补一条带正文的终局帧，再关闭生成器。

    超时时生成器被直接 aclose，运行时的取消检查点不会执行，也不会产出
    complete/interrupted，用户端只看到"停在工具调用"。这里在镜像流上补一帧
    可读说明，保证超时也是用户可见的终态。
    """
    answer = (
        "本次运行已超过单次时长上限（约 "
        f"{int(max_seconds // 60)} 分钟）并自动停止。"
        "已取到的数据、已生成的文件与会话记录均已保留，可继续追问或要求接着做。"
    )
    event = {
        "type": "complete",
        "stream": "final",
        "data": {"answer": answer, "response": answer, "status": "incomplete", "reason": "detached_run_timeout"},
    }
    try:
        await _await_cancellation_resistant(
            stream.publish(stream_id, f"data: {dumps_safe(event)}\n\n")
        )
    except Exception:
        logger.warning("detached_run_timeout_frame_failed", stream_id=stream_id, exc_info=True)


def _build_user_message_for_history(
    query: str,
    attachments: Optional[List[dict]],
    *,
    timestamp: str,
) -> Dict[str, Any]:
    """Build the canonical persisted user-message contract."""
    message: Dict[str, Any] = {
        "type": "user",
        "content": query,
        "timestamp": timestamp,
    }
    normalized_attachments = [
        dict(attachment)
        for attachment in attachments or []
        if isinstance(attachment, dict)
    ]
    if normalized_attachments:
        message["attachments"] = normalized_attachments
    return message


def _append_attachment_text_for_history(
    query: str,
    attachments: Optional[List[dict]],
) -> str:
    """Legacy formatter retained for non-persistence compatibility callers."""
    if not attachments:
        return query

    lines = ["", "", "**用户上传的附件**："]
    for index, attachment in enumerate(attachments, start=1):
        if not isinstance(attachment, dict):
            continue
        attachment_type = attachment.get("type", "file")
        name = attachment.get("name") or attachment.get("filename") or "unknown"
        path = (
            attachment.get("local_path")
            or attachment.get("file_path")
            or attachment.get("path")
            or attachment.get("url")
            or attachment.get("file_id")
            or ""
        )
        lines.append(f"{index}. {'图片' if attachment_type == 'image' else '文件'}: {name}")
        if path:
            lines.append(f"   路径: {path}")

    return query if len(lines) <= 3 else query + "\n".join(lines)


def merge_map_scene_metadata(
    metadata: Optional[Dict[str, Any]],
    map_context: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    next_metadata = dict(metadata or {})
    if not isinstance(map_context, dict):
        return next_metadata

    current_program = map_context.get("current_program")
    if not isinstance(current_program, dict) or not current_program.get("program_id"):
        return next_metadata

    existing_scene = next_metadata.get("map_scene")
    if not isinstance(existing_scene, dict):
        existing_scene = {}
    existing_program = existing_scene.get("current_map_program")
    if not isinstance(existing_program, dict):
        existing_program = existing_scene.get("currentMapProgram")
    if isinstance(existing_program, dict):
        current_program = merge_map_programs(existing_program, current_program)

    next_metadata["map_scene"] = {
        **existing_scene,
        "current_map_program": current_program,
        "updated_at": datetime.now().isoformat(),
    }
    return next_metadata


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _lifecycle_group(item: Dict[str, Any]) -> str:
    lifecycle = item.get("lifecycle") if isinstance(item.get("lifecycle"), dict) else {}
    return lifecycle.get("group") or "current_answer"


def _merge_items_by_id(existing_items: Any, incoming_items: Any) -> list:
    merged: list[Dict[str, Any]] = []
    index_by_id: dict[str, int] = {}
    replace_groups = {
        _lifecycle_group(item)
        for item in _as_list(incoming_items)
        if isinstance(item, dict)
        and isinstance(item.get("lifecycle"), dict)
        and item["lifecycle"].get("replace_policy") == "replace_group"
    }

    for item in _as_list(existing_items):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        lifecycle = item.get("lifecycle") if isinstance(item.get("lifecycle"), dict) else {}
        if _lifecycle_group(item) in replace_groups and not lifecycle.get("pinned"):
            continue
        index_by_id[item["id"]] = len(merged)
        merged.append(item)

    for item in _as_list(incoming_items):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        if item["id"] in index_by_id:
            merged[index_by_id[item["id"]]] = item
            continue
        index_by_id[item["id"]] = len(merged)
        merged.append(item)

    return merged


def merge_map_programs(
    current_program: Optional[Dict[str, Any]],
    incoming_program: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    if not isinstance(current_program, dict):
        return incoming_program if isinstance(incoming_program, dict) else None
    if not isinstance(incoming_program, dict):
        return current_program

    current_state = current_program.get("state") if isinstance(current_program.get("state"), dict) else {}
    incoming_state = incoming_program.get("state") if isinstance(incoming_program.get("state"), dict) else {}
    incoming_view = incoming_state.get("view") if isinstance(incoming_state.get("view"), dict) else {}
    current_lineage = current_program.get("lineage") if isinstance(current_program.get("lineage"), dict) else {}
    incoming_lineage = incoming_program.get("lineage") if isinstance(incoming_program.get("lineage"), dict) else {}

    source_data_ids = list(dict.fromkeys([
        *_as_list(current_lineage.get("source_data_ids")),
        *_as_list(incoming_lineage.get("source_data_ids")),
    ]))
    dashboard_layer_ids = list(dict.fromkeys([
        *_as_list(current_lineage.get("dashboard_layer_ids")),
        *_as_list(incoming_lineage.get("dashboard_layer_ids")),
    ]))

    return {
        **current_program,
        **incoming_program,
        "state": {
            **current_state,
            **incoming_state,
            "view": incoming_view if incoming_view else current_state.get("view", {}),
            "layers": _merge_items_by_id(current_state.get("layers"), incoming_state.get("layers")),
            "dashboard_layers": _merge_items_by_id(
                current_state.get("dashboard_layers"),
                incoming_state.get("dashboard_layers"),
            ),
        },
        "lineage": {
            **current_lineage,
            **incoming_lineage,
            "source_data_ids": source_data_ids,
            "dashboard_layer_ids": dashboard_layer_ids,
        },
    }


def extract_map_program_from_tool_result_event(event_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    result = event_data.get("result")
    if not isinstance(result, dict):
        return None
    for candidate in (
        result.get("map_program"),
        (result.get("data") or {}).get("map_program") if isinstance(result.get("data"), dict) else None,
        (result.get("metadata") or {}).get("map_program") if isinstance(result.get("metadata"), dict) else None,
    ):
        if isinstance(candidate, dict) and candidate.get("program_id"):
            return candidate
    return None


def merge_map_program_into_scene_metadata(
    metadata: Optional[Dict[str, Any]],
    map_program: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    next_metadata = dict(metadata or {})
    if not isinstance(map_program, dict) or not map_program.get("program_id"):
        return next_metadata

    existing_scene = next_metadata.get("map_scene")
    if not isinstance(existing_scene, dict):
        existing_scene = {}
    existing_program = existing_scene.get("current_map_program")
    if not isinstance(existing_program, dict):
        existing_program = existing_scene.get("currentMapProgram")

    next_metadata["map_scene"] = {
        **existing_scene,
        "current_map_program": merge_map_programs(existing_program, map_program),
        "updated_at": datetime.now().isoformat(),
    }
    return next_metadata


def _event_run_id(event: Dict[str, Any]) -> Optional[str]:
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    return data.get("run_id") or event.get("run_id")


def _terminal_display_content(event_type: str, event_data: Dict[str, Any]) -> str:
    """终态事件落到会话历史里的展示文案。

    对可自动重试后仍失败的瞬时故障（网关 504/过载/超时），运行时会给
    `user_message` 友好文案；技术错误留 `error` 只进日志。
    """
    if event_type == "interrupted":
        return event_data.get("reason", "用户已暂停本轮分析")
    if event_type == "incomplete":
        return event_data.get(
            "reason",
            "分析任务较复杂，在限定步骤内未完成，是否继续？",
        )
    return (
        event_data.get("user_message")
        or event_data.get("error")
        or event_data.get("message")
        or "分析失败"
    )


def _build_final_message(event_data: Dict[str, Any]) -> Dict[str, Any]:
    final_message = {
        "type": "final",
        "content": event_data["answer"],
        "data": event_data,
        "timestamp": event_data.get("timestamp", datetime.now().isoformat()),
    }

    if "visuals" in event_data and isinstance(event_data["visuals"], list):
        final_message["visuals"] = event_data["visuals"]
    return final_message


def _drawio_xml_from_result(result: Dict[str, Any]) -> str:
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    for field in ("current_xml", "currentXml", "xml", "drawio_xml", "mxfile"):
        value = data.get(field)
        if isinstance(value, str) and value:
            return value

    candidate_refs: List[Dict[str, Any]] = []
    xml_ref = data.get("xml_ref")
    if isinstance(xml_ref, dict):
        candidate_refs.append(xml_ref)
    refs = result.get("refs") if isinstance(result.get("refs"), dict) else {}
    artifacts = refs.get("artifacts") if isinstance(refs.get("artifacts"), list) else []
    candidate_refs.extend(item for item in artifacts if isinstance(item, dict))

    for ref in candidate_refs:
        path_value = ref.get("local_path") or ref.get("path") or ref.get("file_path")
        if not isinstance(path_value, str) or not path_value:
            continue
        try:
            path = Path(path_value).expanduser().resolve()
            if path.is_file():
                return path.read_text(encoding="utf-8")
        except Exception as exc:
            logger.warning("drawio_board_xml_ref_read_failed", path=path_value, error=str(exc))
    return ""


def is_drawio_board_tool_result(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    metadata = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    return (
        metadata.get("generator") == "create_drawio_board"
        or metadata.get("tool_name") == "create_drawio_board"
        or data.get("artifact_kind") == "drawio_board"
    )


def merge_board_execution_context(
    board_context: Optional[Dict[str, Any]],
    result: Dict[str, Any],
) -> Dict[str, Any]:
    """Persist a compact, structured board execution receipt for the next turn."""
    merged = dict(board_context or {})
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    merged["last_execution"] = {
        "success": result.get("success") is True,
        "changed": bool(data.get("changed", False)),
        "changed_cells": list(data.get("changed_cells") or []),
        "applied_operations": int(data.get("applied_operations") or 0),
        "error_code": data.get("error_code"),
        "operation_index": data.get("operation_index"),
        "field": data.get("field"),
        "retryable": bool(data.get("retryable", False)),
    }
    return merged


# ========================================
# Request/Response Models
# ========================================

# 默认不设步数上限（None，对齐 ZCode：靠上下文压缩续跑 + 熔断护栏停机）；
# 调用方仍可显式传 max_iterations 作兜底上限（1..200）。
DEFAULT_MAX_ITERATIONS = None
MAX_ITERATIONS_CAP = 200


class ConversationFileContextRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(pattern="^conversation_file$")
    resource_id: str = Field(min_length=1, max_length=255)
    display_name: str = Field(min_length=1, max_length=512)


class ActiveContextRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["skill", "fixed_policy"]
    id: str = Field(min_length=1, max_length=255)
    label: Optional[str] = Field(default=None, max_length=512)


class AssistantPageContext(BaseModel):
    """Web 助手浮窗提交的当前页面导航事实。"""
    model_config = ConfigDict(extra="forbid")

    route_name: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=100)
    session_id: Optional[str] = Field(default=None, min_length=1, max_length=160)

    @model_validator(mode="after")
    def strip_fields(self) -> "AssistantPageContext":
        for field in ("route_name", "title", "session_id"):
            value = getattr(self, field)
            if value is None:
                continue
            stripped = value.strip()
            if not stripped:
                raise ValueError(f"{field} cannot be empty")
            setattr(self, field, stripped)
        return self


class WorkbenchView(BaseModel):
    """Untrusted UI selection. Never used to authorize business operations."""

    model_config = ConfigDict(extra="forbid")
    instance: str = Field(pattern=r"^[a-f0-9-]{16,64}$")
    revision: int = Field(ge=0)
    version: str = Field(max_length=100)
    selection: str = Field(max_length=300)
    window: str = Field(max_length=100)
    nodes: list[str] = Field(max_length=24)
    following: bool
    receipt: str = Field(default="", max_length=600)

    @model_validator(mode="after")
    def bounded_nodes(self):
        if any(len(node) > 180 for node in self.nodes):
            raise ValueError("oversized workbench node")
        return self


class WorkbenchViewReceiptRequest(BaseModel):
    """浏览器对一条工作台视图请求的实际执行结果。

    只提交结果本身；用户、会话、运行、业务对象与版本以服务端登记为准。
    """

    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    status: Literal["applied", "not_found", "stale", "rejected", "failed"]
    nodes: list[str] = Field(default_factory=list, max_length=24)
    window: Optional[list[int]] = Field(default=None, max_length=2)
    note_shown: bool = False
    reason: str = Field(default="", max_length=300)
    instance: str = Field(default="", max_length=64)
    revision: int = Field(default=0, ge=0)
    version: str = Field(default="", max_length=100)

    @model_validator(mode="after")
    def bounded_receipt(self):
        if self.window is not None and (
            len(self.window) != 2 or any(type(value) is not int for value in self.window)
        ):
            raise ValueError("window must be two integer timestamps")
        if any(len(node) > 180 for node in self.nodes):
            raise ValueError("oversized workbench node")
        return self


class WorkItemContext(BaseModel):
    """场景工作台对话浮窗随提问提交的当前工作项事实。

    只带定位用的字段：工作台、工作项业务编号、所处阶段与处置进度。研判结论、
    过程和证据不在这里，由智能体按需用工具取。
    """

    model_config = ConfigDict(extra="forbid")

    view: Optional[WorkbenchView] = None
    workbench_id: str = Field(min_length=1, max_length=64)
    workbench_title: Optional[str] = Field(default=None, min_length=1, max_length=100)
    kind: Optional[str] = Field(default=None, min_length=1, max_length=32)
    subject_id: str = Field(min_length=1, max_length=160)
    review_id: Optional[str] = Field(default=None, min_length=1, max_length=80)
    review_version: Optional[int] = Field(default=None, strict=True, ge=1)
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    stage: Optional[str] = Field(default=None, min_length=1, max_length=16)
    decision: Optional[str] = Field(default=None, min_length=1, max_length=32)

    @model_validator(mode="after")
    def strip_fields(self) -> "WorkItemContext":
        for field in type(self).model_fields:
            value = getattr(self, field)
            if not isinstance(value, str):
                continue
            stripped = value.strip()
            if not stripped:
                raise ValueError(f"{field} cannot be empty")
            setattr(self, field, stripped)
        return self


class AgentAnalyzeRequest(BaseModel):
    """Agent 分析请求"""
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        json_schema_extra={
            "example": {
                "query": "分析广州天河站2025-08-09的O3污染",
                "skill_ids": [],
                "context_refs": [],
                "session_id": None,
                "mode": "expert",
                "user_id": "john_doe",
                "enhance_with_history": True,
                "max_iterations": None,
                "knowledge_base_ids": ["kb_123", "kb_456"],
            }
        },
    )

    query: str = Field(..., description="用户自然语言查询")
    skill_ids: List[str] = Field(..., max_length=1, description="本轮显式选择的技能，最多一个")
    context_refs: List[ConversationFileContextRef] = Field(..., description="本轮引用的会话文件")
    active_contexts: Optional[List[ActiveContextRef]] = Field(
        default=None,
        max_length=20,
        description="会话级活动上下文；null 表示沿用，空数组表示清除，非空数组表示替换",
    )
    session_id: Optional[str] = Field(None, description="会话ID（可选，用于会话恢复）")
    enhance_with_history: bool = Field(True, description="是否使用长期记忆增强")
    max_iterations: Optional[int] = Field(DEFAULT_MAX_ITERATIONS, ge=1, le=MAX_ITERATIONS_CAP, description="最大迭代次数（可选兜底上限；默认不限制，靠上下文压缩续跑）")
    mode: Optional[str] = Field(
        "expert",
        description="Agent模式：assistant - 助手模式，office - 办公模式，ppt - 幻灯片，expert - 专家，query - 问数，knowledge - 知识问答，report - 报告，ops - 运维"
    )
    user_id: Optional[str] = Field(None, description="""用户标识；非社交长期记忆始终按模式共享，不随用户或 session 隔离""")
    assistant_mode: Optional[str] = Field(
        None,
        description="""助手模式（旧版，已弃用，建议使用mode参数）：
        'meteorology-expert' - 气象专家单专家模式
        'data-visualization-expert' - 数据可视化专家单专家模式
        'report-generation-expert' - 报告生成专家（预留）
        'template-report-expert' - 模板报告生成专家（方案B，推荐使用 /api/report/generate-from-template-agent）
        'general-agent' 或 None - 通用Agent单专家模式（支持ReAct循环）"""
    )
    knowledge_base_ids: Optional[List[str]] = Field(
        None,
        description="选中的知识库ID列表，用于检索增强生成"
    )
    enable_reasoning: bool = Field(
        False,
        description="是否启用思考模式（默认False，启用后会显示LLM的推理过程，适用于MiniMax等支持思考模式的模型）"
    )
    is_interruption: bool = Field(
        False,
        description="是否为用户中断后的对话（默认False，用户暂停后继续对话时为True）"
    )
    previous_paused_run_id: Optional[str] = Field(
        None,
        validation_alias=AliasChoices("previous_paused_run_id", "previousPausedRunId"),
        description="新一轮开始前必须完成落盘的上一轮暂停 run ID",
    )
    board_context: Optional[Dict[str, Any]] = Field(
        None,
        validation_alias=AliasChoices("board_context", "boardContext"),
        description="画板模式上下文，仅 mode=board 时传入，例如 {current_xml, selected_cells}"
    )
    map_context: Optional[Dict[str, Any]] = Field(
        None,
        validation_alias=AliasChoices("map_context", "mapContext"),
        description="问数模式地图交互上下文，仅 mode=query 时传入，例如 {current_program, events}"
    )
    publish_interaction_id: Optional[str] = Field(
        None, pattern=r"^interaction_[0-9a-f]{32}$", description="Web 助手已批准的发布确认 ID",
    )
    entry_id: Optional[str] = Field(
        None, pattern=r"^[a-z][a-z0-9_]{0,47}$", description="Web 助手入口预设（能力组合），仅 mode=assistant 时消费",
    )
    page_context: Optional[AssistantPageContext] = Field(
        None,
        description="Web 助手浮窗当前页面导航事实，仅 mode=assistant 时消费",
    )
    work_item: Optional[WorkItemContext] = Field(
        None,
        description="场景工作台对话浮窗的当前工作项事实，只进本轮上下文、不进历史；不限模式",
    )
    model_tier: Optional[str] = Field(
        None,
        validation_alias=AliasChoices("model_tier", "modelTier"),
        description="模型档位：flash 使用 LLM_FLASH_MODELS 优先级；pro 使用 LLM_PRO_MODELS 优先级"
    )
    skip_auto_followup: bool = Field(
        False,
        validation_alias=AliasChoices("skip_auto_followup", "skipAutoFollowup"),
        description="是否跳过报告模式自动复核钩子，用于自动复核轮防止递归触发"
    )

    @model_validator(mode="after")
    def validate_turn_content(self) -> "AgentAnalyzeRequest":
        if self.mode == "social":
            raise ValueError("助手模式请使用 assistant，social 模式已移除")
        if self.mode is not None:
            from app.agent.memory.memory_paths import safe_memory_segment
            safe_memory_segment(self.mode, field="mode")
        if not self.query.strip() and not self.skill_ids and not self.context_refs:
            raise ValueError("query, skill_ids and context_refs cannot all be empty")
        return self

class AgentQueryRequest(BaseModel):
    """Agent 简单查询请求（非流式）"""
    query: str = Field(..., description="用户查询")
    max_iterations: Optional[int] = Field(DEFAULT_MAX_ITERATIONS, ge=1, le=MAX_ITERATIONS_CAP, description="最大迭代次数（可选兜底上限；默认不限制）")
    session_id: Optional[str] = Field(None, description="会话ID（可选，用于保持会话连续性和记忆）")
    user_identifier: Optional[str] = Field(None, description="用户标识（可选，用于跨会话记忆共享）")
    assistant_mode: Optional[str] = Field(
        None,
        description="""助手模式：
        'meteorology-expert' - 气象专家单专家模式
        'data-visualization-expert' - 数据可视化专家单专家模式
        'report-generation-expert' - 报告生成专家（预留，暂未实现）
        'general-agent' 或 None - 通用Agent多专家模式"""
    )

    class Config:
        json_schema_extra = {
            "example": {
                "query": "查询广州今天的天气",
                "max_iterations": 5,
                "assistant_mode": "meteorology-expert"
            }
        }


class AgentSteerRequest(BaseModel):
    """执行中用户补充/纠偏输入。"""
    message: str = Field(..., description="追加到当前 active run 的用户输入")
    input_id: Optional[str] = Field(default=None, description="客户端追加输入唯一标识")
    # 当前工作项事实（与 analyze 同一契约）：服务端据此绑定投递目标，
    # 切项或版本变化时拒投，避免 A 的补充注入 B。
    work_item: Optional[WorkItemContext] = Field(
        default=None, description="提交时的工作项快照，仅用于目标一致性校验"
    )


class AgentCancelRequest(BaseModel):
    run_id: Optional[str] = None
    reason: Literal["user_paused", "client_cancelled"] = "user_paused"


class AgentInteractionResolution(BaseModel):
    """Resolution for a user-facing agent interaction request."""

    decision: Literal["approve", "reject", "answer"]
    response: Optional[str] = Field(default=None, max_length=4000)
    answers: Optional[List[Dict[str, Any]]] = None
    run_id: Optional[str] = Field(default=None, min_length=1, max_length=160)
    work_item: Optional[WorkItemContext] = None


def _record_same_run_question_close(session: Session, event_data: dict) -> None:
    pending = session.metadata.get("pending_interaction")
    if (
        not isinstance(pending, dict)
        or pending.get("continuation") != SAME_RUN
        or pending.get("interaction_id") != event_data.get("interaction_id")
        or pending.get("run_id") != event_data.get("run_id")
    ):
        return
    session.metadata.pop("pending_interaction")
    session.metadata["last_interaction"] = {
        **{key: event_data[key] for key in ("status", "decision", "answers", "reason") if key in event_data},
        **{key: pending[key] for key in ("interaction_id", "run_id", "continuation", "work_item")},
        "resolved_at": event_data.get("timestamp") or datetime.now(timezone.utc).isoformat(),
    }


async def persist_new_web_session(
    *,
    manager,
    session: Session,
    catalog: ConversationCatalogService,
    user: CurrentUser,
    mode: str,
) -> None:
    """Persist a new source session and roll it back if cataloging fails."""
    saved = await manager.save_session_metadata(session)
    if not saved:
        raise RuntimeError("session_create_failed")
    try:
        await catalog.register(
            session_id=session.session_id,
            user=user,
            source=ConversationSource.WEB,
            mode=mode,
            title=session.query[:256],
        )
    except Exception:
        await manager.delete_session(session.session_id)
        raise


class AgentQueryResponse(BaseModel):
    """Agent 查询响应"""
    answer: str = Field(..., description="分析答案")
    session_id: str = Field(..., description="会话ID")
    iterations: Optional[int] = Field(None, description="实际迭代次数")
    completed: bool = Field(..., description="是否成功完成")


# ========================================
# Global Agent Instances
# ========================================

# 独立实例保留各自的工作记忆上限和会话状态。
multi_expert_agent_instance = create_react_agent()
meteorology_expert_agent_instance = create_react_agent(max_working_memory=25)
data_viz_agent_instance = create_react_agent(max_working_memory=15)
ppt_agent_instance = create_react_agent(max_working_memory=32)
board_agent_instance = create_react_agent(max_working_memory=20)


def select_agent_instance(request):
    """流式请求的专属模式优先，简单查询只按助手类型选择。"""
    mode = getattr(request, "mode", None)
    if mode == "board":
        return board_agent_instance
    if mode == "ppt":
        return ppt_agent_instance
    assistant_mode = getattr(request, "assistant_mode", None)
    if assistant_mode == "meteorology-expert":
        return meteorology_expert_agent_instance
    if assistant_mode == "data-visualization-expert":
        return data_viz_agent_instance
    return multi_expert_agent_instance


# 定时任务 custom 会话续聊用的固定工具集 Agent，按工具集元组缓存。
_custom_continuation_agents: dict[tuple, Any] = {}


def resolve_custom_session_tool_names(session_metadata: dict) -> Optional[List[str]]:
    """Resolve the fixed custom tool set for continuing a scheduled custom session.

    Newer sessions persist the full set as ``scheduled_task_custom_tools``;
    older ones fall back to the current task definition.
    """
    persisted = session_metadata.get("scheduled_task_custom_tools")
    if (
        isinstance(persisted, list)
        and persisted
        and all(isinstance(name, str) and name for name in persisted)
    ):
        return list(dict.fromkeys(persisted))
    task_id = session_metadata.get("scheduled_task_id")
    if not task_id:
        return None
    from app.scheduled_tasks.storage import TaskStorage

    task = TaskStorage().get(str(task_id))
    if task is None or task.execution_mode != "custom":
        return None
    return list(dict.fromkeys(task.tool_names or []))


def _scheduled_task_case_library_mode(persisted_context: Any) -> str | None:
    """定时任务声明的案例库目标模式（缺省 None，由调用方兜底）。

    工单审核类任务产出的用户判定属于 ops 域的案例；custom 运行本身没有模式
    记忆范围，不显式绑定就会写进 memory/custom/，语义复核读不到。
    """
    if not isinstance(persisted_context, dict):
        return None
    declared = persisted_context.get("case_library_mode")
    return str(declared).strip() or None if declared else None


def get_custom_continuation_agent(tool_names: List[str]):
    """Build (or reuse) a fixed-toolset agent matching the executor's custom runs."""
    key = tuple(tool_names)
    agent = _custom_continuation_agents.get(key)
    if agent is None:
        from app.scheduled_tasks.executor.task_executor import (
            build_runtime_custom_tool_registry,
        )

        agent = create_react_agent(
            tool_registry=build_runtime_custom_tool_registry(tool_names),
            enable_memory=False,
        )
        _custom_continuation_agents[key] = agent
    return agent

logger.info(
    "agent_instances_created",
    multi_expert_tools=len(multi_expert_agent_instance.get_available_tools()),
    meteorology_expert_tools=len(meteorology_expert_agent_instance.get_available_tools()),
    data_viz_tools=len(data_viz_agent_instance.get_available_tools())
)


# ========================================
# API Endpoints
# ========================================

@lru_cache(maxsize=16)
def _workbench_modes(project_id: str):
    from app.project_config.loader import load_project_context

    return load_project_context(project_id).manifest.backend.admin_workbench_modes


def _check_workbench_request(request, user, bindings):
    binding = bindings.get(request.mode)
    if binding is None:
        return
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="workbench_admin_only")
    item = request.work_item
    if not item or item.workbench_id != binding.workbench_id or item.kind != binding.kind:
        raise HTTPException(status_code=400, detail="workbench_item_mismatch")


def _check_workbench_session(mode, metadata, bindings):
    previous = (metadata or {}).get("mode")
    if mode in bindings and (metadata or {}).get("scheduled_task_context") is not None:
        raise HTTPException(status_code=409, detail="workbench_session_mode_mismatch")
    if previous and previous != mode and (previous in bindings or mode in bindings):
        raise HTTPException(status_code=409, detail="workbench_session_mode_mismatch")


@router.post("/analyze")
async def analyze_stream(
    request: AgentAnalyzeRequest,
    raw_request: Request,
    user: CurrentUser = Depends(require_current_user),
    catalog: ConversationCatalogService = Depends(get_conversation_catalog),
):
    """
    流式分析接口（Server-Sent Events）

    实时返回 ReAct Agent 的思考、行动、观察过程。

    **可用工具**:
    - Query Tools:
      - get_weather_data - 气象数据查询
      - get_weather_forecast - 天气预报查询
      - get_current_weather - 实时天气查询
      - get_component_data - 组分数据查询（广东省超级站）

    - Visualization Tools:
      - execute_echarts_python - 交互式 ECharts 图表生成
      - create_business_chart - 特定业务图型和固定模板绘制
      - generate_map - 地图生成

    **助手模式**:
    - 'meteorology-expert': 气象专家单专家模式（专注气象 + 默认可视化）
    - 'general-agent' 或 None: 多专家模式（天气+组分+可视化+报告）

    **事件类型**:
    - `start`: 分析开始
    - `thought`: LLM 思考
    - `action`: 行动决策（工具调用或完成）
    - `observation`: 工具执行结果
    - `complete`: 任务成功完成
    - `incomplete`: 运行停止（连续无进展熔断，或显式传入的 max_iterations 兜底上限触发）
    - `error`: 迭代错误
    - `fatal_error`: 致命错误
    """
    bindings = await asyncio.to_thread(_workbench_modes, settings.project_id)
    _check_workbench_request(request, user, bindings)
    # The frontend assigns an ID before the first analyze request. An absent ID
    # is therefore a creation request, while a cataloged ID is a continuation
    # and must pass the normal ownership check. Never let an uncataloged source
    # session be claimed through the creation path.
    session_manager = get_session_manager()
    preloaded_source_session = None
    source_session_checked = False
    if request.session_id:
        catalog_record = await catalog.find(request.session_id)
        if catalog_record is not None:
            await catalog.require_write(request.session_id, user)
        else:
            load_session = getattr(session_manager, "load_session_light", None)
            if load_session is None:
                load_session = session_manager.load_session
            preloaded_source_session = await load_session(request.session_id)
            source_session_checked = True
            if preloaded_source_session is not None:
                raise HTTPException(status_code=404, detail="session_not_found")

    if request.mode == "board" and request.board_context:
        try:
            request.board_context = await BoardApplicationService(
                async_session
            ).resolve_context_reference(
                request.board_context,
                expected_session_id=request.session_id,
            )
        except BoardVersionConflict as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": exc.code, "current_revision": exc.current_revision},
            ) from exc
        except (BoardNotFound, BoardVersionNotFound) as exc:
            raise HTTPException(status_code=404, detail=exc.code) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=409, detail="board_version_load_failed") from exc

    raw_body = await raw_request.json()
    if request.model_tier is None and isinstance(raw_body, dict):
        raw_model_tier = raw_body.get("model_tier") or raw_body.get("modelTier")
        if raw_model_tier:
            request.model_tier = str(raw_model_tier)
        else:
            logger.warning(
                "agent_analyze_model_tier_missing",
                body_keys=sorted(raw_body.keys()),
                session_id=request.session_id,
            )

    # 针对报告生成专家模式：在进入 ReAct 之前，显式告知 LLM 这是基于已有模板报告的连续对话，
    # 避免其误判为“首次对话、无历史上下文”。
    original_query = request.query
    if request.assistant_mode == "report-generation-expert" and request.session_id:
        request.query = (
            "【报告生成连续对话模式】\n"
            "你正在与用户就之前已经生成的一份基于模板的空气质量报告进行后续对话。\n"
            "该报告的完整 Markdown 内容以及相关数据已经保存在当前会话（session_id="
            f"{request.session_id}）的记忆中，必须把它视为历史上下文的一部分，不要认为这是第一次对话。\n"
            "后续所有用户提问（尤其包含“报告”“表格”“按模板”“修改”“补充”“为什么没按模板输出”等字样）"
            "都应理解为对这份已生成报告的修改、解释或补充，而不是一个全新的独立任务。\n"
            "在思考（Thought）时，请先简要回顾历史报告中与本问题相关的内容（尤其是表格和数据填充情况），"
            "再决定是直接解释/修改，还是需要调用工具获取更多数据。\n"
            f"当前用户的具体问题是：{original_query}"
        )

    logger.info(
        "agent_analyze_request",
        query=request.query[:100],
        session_id=request.session_id,
        max_iterations=request.max_iterations,
        assistant_mode=request.assistant_mode,
        knowledge_base_ids=request.knowledge_base_ids,
        is_interruption=request.is_interruption,
        model_tier=request.model_tier,
        mode=request.mode,
        context_refs_count=len(request.context_refs),
    )

    active_context_request_started_at = datetime.now(timezone.utc)
    try:
        if request.mode not in {"board", "ppt"} and request.assistant_mode == "template-report-expert":
            raise HTTPException(
                status_code=400,
                detail="模板报告生成请调用 /api/report/generate-from-template-agent（需提供模板内容和时间范围）"
            )
        agent = select_agent_instance(request)
        logger.info(
            "agent_selected", mode=request.mode, assistant_mode=request.assistant_mode,
            session_id=request.session_id, agent_id=id(agent),
        )

        # 构建分析参数
        analyze_kwargs = {
            "user_query": request.query,
            "session_id": request.session_id,
            "enhance_with_history": request.enhance_with_history,
            "max_iterations": request.max_iterations,
            "knowledge_base_ids": request.knowledge_base_ids,
            "enable_reasoning": request.enable_reasoning,
            "is_interruption": request.is_interruption,
            "manual_mode": request.mode,
            # Web conversations always use the canonical DB store. Runtime
            # behavior (including social prompts/tools) is an independent axis.
            "session_storage_mode": "assistant",
            "attachments": None,
            "user_identifier": request.user_id,  # Social requests override this with the authenticated identity below.
            "skip_auto_followup": request.skip_auto_followup,
            # 客户端来源随 runtime_metadata 全链路透传（含子Agent），
            # 供提示词按 App/Web 端差异化（图表形态、回复详略）。
            "runtime_metadata": {
                "client_channel": "app" if getattr(user, "auth_source", "") == "app" else "web",
                # 管理员专属能力（项目清单 admin_only_tools / admin_only_skills）的
                # 唯一可信来源：认证中间件解析出的 CurrentUser.is_admin。本端点在此
                # 重建 runtime_metadata，客户端请求体透传的同名字段一律被丢弃。
                "authenticated_is_admin": bool(getattr(user, "is_admin", False)),
                # 同一来源的服务端身份：工作台视图回执、草稿与反馈的归属校验用，
                # 不接受客户端自报身份。
                "authenticated_user_id": str(getattr(user, "id", "") or ""),
            },
        }
        web_assistant = request.mode == "assistant" and getattr(user, "auth_source", "") != "app"
        if request.mode == "assistant":
            from app.social.assistant_identity import assistant_account_context
            from app.social.web_assistant import web_assistant_context

            analyze_kwargs.update(web_assistant_context(user))
            analyze_kwargs["runtime_metadata"]["authenticated_account"] = assistant_account_context(user)
            if web_assistant:
                analyze_kwargs["runtime_metadata"]["web_assistant_interactive"] = True
                # 知识库等资源的归属校验用服务端认证账号 ID，不用客户端 user_id，
                # 也不用助手记忆派生的哈希身份。仅写入运行时元数据，不进模型上下文。
                analyze_kwargs["runtime_metadata"]["authenticated_user_id"] = user.id
                entry_id = request.entry_id or (
                    analyze_kwargs["assistant_user_preferences"] or {}
                ).get("assistant_entry")
                if entry_id and entry_id != "general":
                    from app.agent.plugins.loader import assistant_entries
                    from app.project_config.loader import load_project_context

                    declared = assistant_entries(
                        load_project_context(settings.project_id).manifest.backend.plugins
                    )
                    if entry_id not in {entry.id for entry in declared}:
                        raise HTTPException(
                            status_code=400,
                            detail={"error": "unknown_assistant_entry", "message": f"当前项目未声明入口：{entry_id}"},
                        )
                    analyze_kwargs["runtime_metadata"]["assistant_entry"] = entry_id
            if request.page_context is not None:
                analyze_kwargs["runtime_metadata"]["page_context"] = request.page_context.model_dump(
                    exclude_none=True
                )
        # 工作项事实跟着场景声明的智能体模式走，不属于助手专属分支。
        if request.work_item is not None:
            analyze_kwargs["runtime_metadata"]["work_item"] = request.work_item.model_dump(
                exclude_none=True
            )
            analyze_kwargs["runtime_metadata"]["same_run_questions"] = (
                request.mode in bindings and getattr(user, "auth_source", "") != "app"
            )
        if request.mode == "board" and request.board_context:
            analyze_kwargs["board_context"] = request.board_context
            current_xml = request.board_context.get("current_xml") or request.board_context.get("currentXml") or ""
            previous_xml = request.board_context.get("previous_xml") or request.board_context.get("previousXml") or ""
            selected_cells = request.board_context.get("selected_cells") or request.board_context.get("selectedCells") or []
            logger.info(
                "board_context_received",
                session_id=request.session_id,
                current_xml_length=len(current_xml),
                previous_xml_length=len(previous_xml),
                selected_count=len(selected_cells) if isinstance(selected_cells, list) else 0,
                version=request.board_context.get("version"),
                dirty=request.board_context.get("dirty"),
                updated_at=request.board_context.get("updated_at") or request.board_context.get("updatedAt"),
            )
        if request.mode in {"query", "graph"} and request.map_context:
            analyze_kwargs["map_context"] = request.map_context
            map_events = request.map_context.get("events") or []
            current_program = request.map_context.get("current_program") or {}
            logger.info(
                "agent_map_context_received",
                mode=request.mode,
                session_id=request.session_id,
                program_id=current_program.get("program_id") if isinstance(current_program, dict) else None,
                event_count=len(map_events) if isinstance(map_events, list) else 0,
            )
        drawio_board_context = request.board_context if request.mode == "board" else None

        # 初始化会话管理器（使用全局单例，确保内存缓存一致）
        persistence = ConversationPersistenceService()
        actual_session_id = request.session_id
        conversation_history = []
        latest_drawio_board = None

        if not actual_session_id:
            actual_session_id = f"session_{int(datetime.now().timestamp() * 1000)}_{uuid.uuid4().hex[:8]}"
            analyze_kwargs["session_id"] = actual_session_id

        load_session = getattr(session_manager, "load_session_light", None)
        if load_session is None:
            load_session = session_manager.load_session
        preloaded_session = (
            preloaded_source_session
            if source_session_checked and actual_session_id == request.session_id
            else await load_session(actual_session_id) if actual_session_id else None
        )

        if bindings and preloaded_session is not None:
            _check_workbench_session(request.mode, preloaded_session.metadata, bindings)

        # A scheduled task conversation may continue with the same review
        # execution. Restore only the exact persisted runtime context; do not
        # synthesize task identity or silently downgrade missing fields.
        if preloaded_session and isinstance(preloaded_session.metadata, dict):
            persisted_context = preloaded_session.metadata.get("scheduled_task_context")
            persisted_tools = preloaded_session.metadata.get("scheduled_task_tools")
            if persisted_context is not None or persisted_tools is not None:
                if (
                    not isinstance(persisted_context, dict)
                    or not persisted_context.get("task_id")
                    or not persisted_context.get("execution_id")
                    or not isinstance(persisted_tools, list)
                    or any(not isinstance(name, str) or not name for name in persisted_tools)
                ):
                    raise HTTPException(status_code=409, detail="scheduled_context_incomplete")
                registered_tool_names = set(global_tool_registry.list_tools())
                missing_tools = sorted(set(persisted_tools) - registered_tool_names)
                if missing_tools:
                    raise HTTPException(
                        status_code=409,
                        detail={"code": "scheduled_context_tools_unavailable", "tools": missing_tools},
                    )
                analyze_kwargs["runtime_metadata"] = {
                    **(analyze_kwargs.get("runtime_metadata") or {}),
                    "scheduled_task": persisted_context,
                }
                analyze_kwargs["extra_tool_names"] = list(dict.fromkeys(persisted_tools))

        # A native custom session (scheduled task with a fixed tool registry)
        # keeps its own runtime on every continuation: mode and tools belong to
        # the session, not to whichever chat view the user opened it from.
        # board/ppt keep the override because workspace promotion legitimately
        # moves a session into those runtimes.
        effective_manual_mode = request.mode or "expert"
        custom_realigned = (
            preloaded_session is not None
            and isinstance(preloaded_session.metadata, dict)
            and preloaded_session.metadata.get("mode") == "custom"
            and request.mode not in {"board", "ppt"}
        )
        if custom_realigned:
            persisted_context = preloaded_session.metadata.get("scheduled_task_context")
            if not (
                isinstance(persisted_context, dict)
                and persisted_context.get("task_id")
                and persisted_context.get("execution_id")
            ):
                raise HTTPException(status_code=409, detail="scheduled_context_incomplete")
            custom_tool_names = resolve_custom_session_tool_names(preloaded_session.metadata)
            if not custom_tool_names:
                raise HTTPException(status_code=409, detail="scheduled_custom_tools_unresolved")
            # 人工反馈续跑要求用 agent_case_library 写入本轮判定，但 custom 续跑的
            # 工具集被固定为定时任务持久化的 tool_names（不读模式白名单、也不认
            # extra_tool_names）。续跑提示点名了专用工具却没有它，模型只能绕道脚本
            # 直写案例库文件，绕过入库校验。这里只对反馈续跑补这一个工具。
            feedback_resume = str(request.query or "").lstrip().startswith("【人工反馈续跑】")
            if feedback_resume:
                custom_tool_names = list(
                    dict.fromkeys([*custom_tool_names, "agent_case_library"])
                )
            missing_tools = sorted(set(custom_tool_names) - set(global_tool_registry.list_tools()))
            if missing_tools:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "scheduled_context_tools_unavailable", "tools": missing_tools},
                )
            agent = get_custom_continuation_agent(custom_tool_names)
            effective_manual_mode = "custom"
            analyze_kwargs["manual_mode"] = "custom"
            analyze_kwargs["session_storage_mode"] = "custom"
            runtime_metadata = {
                **(analyze_kwargs.get("runtime_metadata") or {}),
                "scheduled_task": persisted_context,
            }
            if feedback_resume:
                # custom 运行无记忆范围，案例库目标模式会回退到 "custom"，案例写进
                # memory/custom/ 而语义复核读 memory/ops/，等于白写。反馈续跑显式
                # 绑定案例目标为业务侧模式。
                runtime_metadata["case_library_mode"] = (
                    _scheduled_task_case_library_mode(persisted_context) or "ops"
                )
            analyze_kwargs["runtime_metadata"] = runtime_metadata
            # assistant 视图发来的上下文（个人记忆/灵魂档案等）只对 assistant
            # 运行时生效，续聊 custom 会话时不得带入。
            for assistant_key in [key for key in analyze_kwargs if key.startswith("assistant_")]:
                analyze_kwargs.pop(assistant_key)
            analyze_kwargs["extra_tool_names"] = list(dict.fromkeys([
                *(analyze_kwargs.get("extra_tool_names") or []),
                *custom_tool_names,
            ]))
            logger.info(
                "agent_analyze_custom_session_continued",
                session_id=actual_session_id,
                requested_mode=request.mode,
                tools=custom_tool_names,
            )
        elif request.mode == "custom":
            raise HTTPException(status_code=400, detail="custom_mode_requires_custom_session")

        requested_active_contexts = (
            [item.model_dump(exclude_none=True) for item in request.active_contexts]
            if request.active_contexts is not None
            else None
        )
        effective_active_contexts = effective_active_context_items(
            preloaded_session.metadata if preloaded_session else None,
            requested_active_contexts,
            request.skill_ids,
        )

        # Web assistant skills use capabilities already available to the user.
        # Preserve the existing on-demand tool behavior in other modes.
        requested_skill_items = [
            item for item in effective_active_contexts if item["type"] == "skill"
        ]
        on_demand_tool_names: list[str] = []
        available_skill_tools = None

        try:
            if requested_skill_items and web_assistant and not analyze_kwargs["runtime_metadata"].get("scheduled_task"):
                from app.api.skills_routes import _effective_tools

                available_skill_tools = await _effective_tools("assistant", user)
            elif requested_skill_items:
                skill_probe = load_skill_selection(requested_skill_items[0]["id"])
                registered_tool_names = set(global_tool_registry.list_tools())
                on_demand_tool_names = [
                    name for name in skill_probe.required_tools
                    if name in registered_tool_names
                ]
            requested_ids = [ref.resource_id for ref in request.context_refs]
            needs_resources = bool(requested_ids) or any(
                item["type"] == "fixed_policy" for item in effective_active_contexts
            )
            resource_page = (
                await SessionResourceService.database().list_resources(actual_session_id, limit=1000)
                if needs_resources
                else None
            )
            available_resources = resource_page.resources if resource_page else []
            selected_resource_refs = select_conversation_resources(
                available_resources,
                requested_ids,
            )
            resolved_active_contexts = resolve_active_contexts(
                effective_active_contexts,
                # custom 不是共享模式白名单里的键；custom 工具集已通过
                # extra_tool_names 并入，这里用 expert 作为白名单基线。
                mode="expert" if effective_manual_mode == "custom" else (effective_manual_mode or "expert"),
                resources=available_resources,
                extra_tool_names=list(dict.fromkeys([
                    *(analyze_kwargs.get("extra_tool_names") or []),
                    *on_demand_tool_names,
                ])),
                available_tools=available_skill_tools,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=422, detail="selected_skill_not_found") from exc
        except InvalidContextReference as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "invalid_context_reference", "message": str(exc)},
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "active_context_incompatible", "message": str(exc)},
            ) from exc
        except Exception as exc:
            logger.error("active_context_resolution_failed", error=str(exc))
            raise HTTPException(status_code=503, detail="resource_store_unavailable") from exc

        selected_skill = resolved_active_contexts.skill
        # 项目声明为仅管理员的技能：非管理员显式选中也不能注入正文，否则
        # view_skill 的把守会被这条"选中即注入"的通道绕过。
        if selected_skill is not None and not analyze_kwargs["runtime_metadata"].get(
            "authenticated_is_admin"
        ):
            from app.agent.admin_scope import admin_only_skills

            if getattr(selected_skill, "skill_id", "") in admin_only_skills():
                raise HTTPException(status_code=403, detail={"code": "skill_admin_only"})
        active_contexts_payload = active_contexts_metadata(
            resolved_active_contexts.items,
            updated_at=active_context_request_started_at,
        )
        analyze_kwargs["selected_skill_context"] = selected_skill.content if selected_skill else None
        analyze_kwargs["fixed_policy_context"] = resolved_active_contexts.fixed_policy_context
        analyze_kwargs["selected_resource_refs"] = selected_resource_refs or None
        persisted_extra_tools = analyze_kwargs.get("extra_tool_names") or []
        analyze_kwargs["extra_tool_names"] = list(dict.fromkeys([
            *persisted_extra_tools,
            *on_demand_tool_names,
        ]))
        if (
            preloaded_session
            and request.mode == "board"
            and drawio_board_context is None
            and isinstance(preloaded_session.metadata, dict)
        ):
            stored_drawio_board = preloaded_session.metadata.get("drawio_board")
            if isinstance(stored_drawio_board, dict):
                try:
                    drawio_board_context = await BoardApplicationService(
                        async_session
                    ).resolve_context_reference(
                        stored_drawio_board,
                        expected_session_id=actual_session_id,
                    )
                    analyze_kwargs["board_context"] = drawio_board_context
                except BoardVersionConflict as exc:
                    raise HTTPException(
                        status_code=409,
                        detail={"code": exc.code, "current_revision": exc.current_revision},
                    ) from exc
                except (BoardNotFound, BoardVersionNotFound) as exc:
                    raise HTTPException(status_code=404, detail=exc.code) from exc
                except FileNotFoundError as exc:
                    raise HTTPException(status_code=409, detail="board_version_load_failed") from exc

        async def unlocked_event_generator():
            """SSE 事件生成器"""
            nonlocal actual_session_id, conversation_history, latest_drawio_board, drawio_board_context, preloaded_session
            cancel_event = None
            latest_event_run_id = None

            # ✅ 用于统计（不输出日志）
            event_count = 0
            streaming_chunk_count = 0
            partial_answer_chunks: List[str] = []

            # The pause barrier must complete before loading conversation
            # history; otherwise a fast next turn can retain a stale preload.
            try:
                cancel_event = await cancellation_registry.register(actual_session_id)
            except PauseCheckpointError as pause_error:
                error_event = {
                    "type": "fatal_error",
                    "data": {
                        "error": "暂停记录保存失败，请重试当前消息",
                        "code": "pause_checkpoint_failed",
                        "detail": str(pause_error),
                    },
                }
                yield f"data: {dumps_safe(error_event)}\n\n"
                return
            session = None
            analysis_events = None

            async def close_pending_question() -> Optional[dict]:
                pending = session.metadata.get("pending_interaction") if session is not None else None
                if (
                    not isinstance(pending, dict) or pending.get("continuation") != SAME_RUN
                    or pending.get("run_id") != latest_event_run_id
                ):
                    return None
                event = {
                    "type": "interaction_resolved",
                    "stream": "lifecycle",
                    "data": {
                        **{key: pending[key] for key in ("interaction_id", "run_id", "session_id", "continuation", "kind")},
                        "status": "cancelled",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    },
                }
                try:
                    await question_interaction_store.close(pending["interaction_id"], status="cancelled")
                except RedisError:
                    logger.warning("question_interaction_cleanup_failed", exc_info=True)
                _record_same_run_question_close(session, event["data"])
                return event

            try:
                current_task = asyncio.current_task()
                if current_task is not None:
                    await cancellation_registry.attach_run_task(actual_session_id, current_task)
                analyze_kwargs["cancel_event"] = cancel_event
                if actual_session_id:
                    preloaded_session = await load_session(actual_session_id)

                # 创建或加载会话
                if actual_session_id:
                    logger.info(
                        "route_session_load_start",
                        session_id=actual_session_id,
                        include_messages="display_light",
                    )
                    session = preloaded_session
                    if session:
                        session_already_exists = True
                        logger.info(
                            "session_restored",
                            session_id=actual_session_id,
                            has_conversation_history=bool(session.conversation_history),
                            conversation_history_length=len(session.conversation_history) if session.conversation_history else 0,
                            resource_store="unified",
                        )
                        conversation_history = session.conversation_history or []
                        if request.mode == "board" and drawio_board_context is not None:
                            logger.info(
                                "board_context_restored_from_session_metadata",
                                session_id=actual_session_id,
                                current_xml_length=len(
                                    drawio_board_context.get("current_xml")
                                    or drawio_board_context.get("currentXml")
                                    or drawio_board_context.get("xml")
                                    or ""
                                ),
                                selected_count=len(
                                    drawio_board_context.get("selected_cells")
                                    or drawio_board_context.get("selectedCells")
                                    or []
                                ),
                                version=drawio_board_context.get("version"),
                                updated_at=drawio_board_context.get("updated_at")
                                or drawio_board_context.get("updatedAt"),
                            )

                        # ✅ 不再传递 initial_messages，因为 react_agent._get_or_create_session 会自动从 SessionManager 恢复会话
                        # 避免重复加载历史消息
                    else:
                        session_already_exists = False
                        logger.warning(
                            "session_not_found_creating_new",
                            session_id=actual_session_id,
                            hint="SessionManager中未找到该会话，将创建新会话"
                        )
                        session = Session(session_id=actual_session_id, query=request.query)
                        conversation_history = []
                else:
                    session_already_exists = False
                    session = Session(session_id=actual_session_id, query=request.query)
                    conversation_history = []
                    logger.info("session_created", session_id=actual_session_id)
                    # 更新 analyze_kwargs 中的 session_id
                    analyze_kwargs["session_id"] = actual_session_id

                if request.mode == "query" and request.map_context:
                    session.metadata = merge_map_scene_metadata(session.metadata, request.map_context)
                session.metadata = dict(session.metadata or {})
                if web_assistant and request.publish_interaction_id:
                    approval = _publish_approval_store(
                        raw_request, user, actual_session_id, request.publish_interaction_id,
                    )
                    analyze_kwargs["plugin_publish_grant"] = {"consume": approval.consume}
                session.metadata[ACTIVE_CONTEXTS_KEY] = active_contexts_payload

                # 只保存/刷新会话元数据，不在首个 SSE 事件前同步历史消息。
                # 历史消息在本轮完成或异常时走增量保存，避免 DELETE + INSERT
                # 阻塞用户看到首个响应事件。
                if session_already_exists:
                    async def _save_initial_session_metadata() -> None:
                        try:
                            await session_manager.save_session_metadata(session)
                        except Exception as save_err:
                            logger.warning(
                                "initial_session_metadata_save_failed",
                                session_id=actual_session_id,
                                error=str(save_err)
                            )

                    asyncio.create_task(_save_initial_session_metadata())
                else:
                    # 客户端可能在 SSE 早期断开（用户停止/前端 abort），CancelledError
                    # 会在 save_session_metadata 与 catalog.register 之间中断生成器，
                    # 留下无 catalog 行的孤儿会话，使后续 analyze/cancel 全部 404。
                    # shield 保证注册作为整体落库，取消仍正常向外传播。
                    await asyncio.shield(
                        asyncio.create_task(
                            persist_new_web_session(
                                manager=session_manager,
                                session=session,
                                catalog=catalog,
                                user=user,
                                mode=request.mode or "assistant",
                            )
                        )
                    )

                # ✅ 添加用户消息到对话历史
                user_message = _build_user_message_for_history(
                    request.query,
                    resource_refs_to_message_attachments(selected_resource_refs),
                    timestamp=datetime.now().isoformat(),
                )
                user_message["skill_ids"] = (
                    [selected_skill.skill_id] if selected_skill else []
                )
                user_message["context_refs"] = [ref.model_dump(mode="json") for ref in request.context_refs]
                user_message["active_contexts"] = list(resolved_active_contexts.items)
                conversation_history.append(user_message)
                logger.debug("user_message_added", query_preview=request.query[:100])

                await cancellation_registry.arm_run_task(actual_session_id, cancel_event)
                with (
                    llm_service.use_model_tier(request.model_tier),
                    llm_service.use_opencode_session(actual_session_id),
                ):
                    analysis_events = agent.analyze(**analyze_kwargs)
                    async for event in analysis_events:
                        event_count += 1
                        event_type = event.get("type")
                        latest_event_run_id = _event_run_id(event) or latest_event_run_id
                        if latest_event_run_id:
                            registered = await cancellation_registry.attach_run_id(
                                actual_session_id,
                                cancel_event,
                                latest_event_run_id,
                            )
                            if not registered:
                                raise SessionRunConflict("session_run_registration_rejected")

                        # ✅ 关闭流式文本事件的所有日志
                        if event_type != "streaming_text":
                            # ✅ 非流式事件：正常记录
                            logger.debug("received_event", event_type=event_type, has_data="data" in event)
                        else:
                            # ✅ 流式事件：静默处理，只统计不输出
                            streaming_chunk_count += 1

                        if event_type == "interaction_required":
                            interaction_data = event.get("data") or {}
                            if interaction_data.get("continuation") == SAME_RUN:
                                session.metadata["pending_interaction"] = {
                                    **interaction_data, "mode": effective_manual_mode,
                                }
                                if not await session_manager.save_session_metadata(session):
                                    raise RuntimeError("interaction_request_save_failed")
                            elif interaction_data.get("kind") == "structured_question":
                                publish_descriptor = normalize_publish_descriptor(interaction_data)
                                interaction = {
                                    "interaction_id": f"interaction_{uuid.uuid4().hex}",
                                    "kind": "structured_question",
                                    "title": interaction_data.get("title") or "需要你的选择",
                                    "questions": interaction_data["questions"],
                                    "mode": effective_manual_mode,
                                    # 持久化对象必须带 session_id：sync/restore 恢复
                                    # 后前端提交回复依赖该字段（否则被静默拦截）。
                                    "session_id": actual_session_id,
                                }
                                if publish_descriptor is not None:
                                    if not web_assistant:
                                        raise RuntimeError("publish_confirmation_entry_unsupported")
                                    approval = _publish_approval_store(
                                        raw_request, user, actual_session_id, interaction["interaction_id"],
                                    )
                                    if not await approval.register(
                                        publish_descriptor["plugin"], publish_descriptor["tool"],
                                        publish_descriptor["args_digest"],
                                    ):
                                        raise RuntimeError("publish_confirmation_registration_failed")
                                    interaction["plugin_publish"] = publish_descriptor
                                session.metadata["pending_interaction"] = interaction
                                if not await session_manager.save_session_metadata(session):
                                    raise RuntimeError("interaction_request_save_failed")
                                event["data"] = {**interaction, "session_id": actual_session_id, "run_id": latest_event_run_id}
                            elif is_workspace_approval_required(interaction_data):
                                pending_request = bind_workspace_request_to_source_query(
                                    interaction_data["pending_request"],
                                    original_query,
                                )
                                interaction_id = f"interaction_{uuid.uuid4().hex}"
                                interaction = {
                                    "interaction_id": interaction_id,
                                    "kind": interaction_data["kind"],
                                    "title": interaction_data.get("title") or "需要你的确认",
                                    "question": interaction_data.get("question") or "是否继续？",
                                    "actions": interaction_data.get("actions") or ["approve", "reject"],
                                    "promotion": interaction_data["promotion"],
                                    "pending_request": pending_request,
                                    "session_id": actual_session_id,
                                }
                                session.metadata["workspace"] = interaction["promotion"]
                                session.metadata["pending_interaction"] = interaction
                                session.metadata["workspace_session_id"] = actual_session_id
                                session.metadata["workspace_status"] = "pending_approval"
                                if not await session_manager.save_session_metadata(session):
                                    raise RuntimeError("interaction_request_save_failed")
                                event["data"] = {
                                    **interaction,
                                    "session_id": actual_session_id,
                                    "run_id": latest_event_run_id,
                                }

                        if event_type == "interaction_resolved" and event.get("data", {}).get("continuation") == SAME_RUN:
                            question_result = event["data"]
                            _record_same_run_question_close(session, question_result)
                            if content := question_result.get("content"):
                                conversation_history.append({
                                    **_build_user_message_for_history(
                                        content, None, timestamp=question_result["timestamp"],
                                    ),
                                    "source": "structured_question_answer",
                                    "interaction_id": question_result["interaction_id"],
                                })
                            if not await session_manager.save_session_metadata(session):
                                raise RuntimeError("interaction_resolution_save_failed")

                        # 收集对话历史（转换为前端格式，添加 content 字段）
                        if event["type"] in ["thought", "tool_use", "tool_result"]:
                            # 创建前端格式的消息
                            event_data = event.get("data", {})

                            # 【验证】检查 tool_result 事件的 data 字段
                            if event["type"] == "tool_result":
                                result = event_data.get("result") or {}
                                logger.info("[tool_result_debug] 验证 event.data 结构",
                                    has_data="data" in event,
                                    data_keys=list(event_data.keys()) if isinstance(event_data, dict) else "not_dict",
                                    has_result="result" in event_data,
                                    result_keys=list(result.keys()) if isinstance(result, dict) else "not_dict",
                                    has_visuals="visuals" in result,
                                    visuals_count=len(result.get("visuals") or [])
                                )
                                if (
                                    request.mode == "board"
                                    and is_drawio_board_tool_result(result)
                                ):
                                    result_data = result.get("data") or {}
                                    if isinstance(result_data, dict):
                                        drawio_xml = _drawio_xml_from_result(result)
                                        if drawio_xml:
                                            latest_drawio_board = {
                                                **result_data,
                                                "current_xml": drawio_xml,
                                                "xml": drawio_xml,
                                            }
                                            latest_drawio_board = merge_board_execution_context(
                                                latest_drawio_board,
                                                result,
                                            )
                                            drawio_board_context = latest_drawio_board
                                        else:
                                            drawio_board_context = merge_board_execution_context(
                                                latest_drawio_board or drawio_board_context,
                                                result,
                                            )

                                promotion = (
                                    result.get("metadata", {}).get("workspace_promotion")
                                    if isinstance(result, dict)
                                    and isinstance(result.get("metadata"), dict)
                                    else None
                                )
                                if is_workspace_promotion(promotion):
                                    interaction_id = f"interaction_{uuid.uuid4().hex}"
                                    interaction = {
                                        "interaction_id": interaction_id,
                                        "kind": "approval",
                                        "title": "申请进入持续工作空间",
                                        "question": (
                                            f"当前任务需要持续使用{promotion['target_mode']}模式进行多轮编辑，"
                                            "是否进入该工作空间？"
                                        ),
                                        "actions": ["approve", "reject"],
                                        "promotion": promotion,
                                        "session_id": actual_session_id,
                                    }
                                    session.metadata["workspace"] = promotion
                                    session.metadata["pending_interaction"] = interaction
                                    session.metadata["workspace_session_id"] = actual_session_id
                                    session.metadata["workspace_status"] = "pending_approval"
                                    interaction_payload = {
                                        "type": "interaction_required",
                                        "data": {
                                            **interaction,
                                            "session_id": actual_session_id,
                                        },
                                    }
                                    yield (
                                        f"data: {json.dumps(interaction_payload, ensure_ascii=False)}\n\n"
                                    )

                            frontend_message = {
                                "type": event["type"],
                                "data": event_data,
                                "timestamp": event_data.get("timestamp") if "timestamp" in event_data else None
                            }

                            # 提取 content 字段（前端显示用）
                            if event["type"] == "thought":
                                frontend_message["content"] = event_data.get("thought", "思考中...")
                            elif event["type"] == "tool_use":
                                tool_name = event_data.get("tool_name", "")
                                frontend_message["content"] = f"调用工具: {tool_name}" if tool_name else "执行行动"
                            elif event["type"] == "tool_result":
                                result_data = event_data.get("result", {})
                                if isinstance(result_data, dict):
                                    frontend_message["content"] = (
                                        result_data.get("summary_text")
                                        or _safe_preview(result_data.get("summary"), 500)
                                        or "获得结果"
                                    )
                                else:
                                    frontend_message["content"] = str(result_data)

                            conversation_history.append(frontend_message)
                            # 防御性代码：确保 content 不为 None
                            content = frontend_message.get("content", "")
                            content_preview = _safe_preview(content, 50)
                            logger.debug("conversation_history_appended",
                                        event_type=event["type"],
                                        history_length=len(conversation_history),
                                        content_preview=content_preview)

                        # ✅ streaming_text 事件：流式输出但不保存到历史（由 complete 事件统一保存）
                        elif event["type"] == "streaming_text":
                            # 流式文本直接转发，不保存到对话历史
                            # 等待 complete 事件时再保存完整的最终答案
                            event_data = event.get("data") or {}
                            chunk = event_data.get("chunk")
                            if isinstance(chunk, str) and chunk:
                                partial_answer_chunks.append(chunk)

                        elif event["type"] == "skill_catalog":
                            # 运行时技能目录公告：落成独立转写行（跨回合、跨 worker 可见，
                            # 回放时保留指纹），不转发给前端——聊天界面只渲染已知类型。
                            event_data = event.get("data") or {}
                            conversation_history.append(
                                {
                                    "type": "skill_catalog",
                                    "content": event_data.get("content", ""),
                                    "data": {"fingerprints": list(event_data.get("fingerprints") or [])},
                                    "timestamp": event_data.get("timestamp")
                                    or datetime.now().isoformat(),
                                }
                            )

                        elif event["type"] == "todo_reminder":
                            event_data = event.get("data") or {}
                            conversation_history.append({
                                "type": "todo_reminder",
                                "role": "user",
                                "content": event_data.get("content", ""),
                                "timestamp": event_data.get("timestamp") or datetime.now().isoformat(),
                            })
                            continue

                        elif event["type"] == "synthetic_user_message":
                            event_data = event.get("data") or {}
                            synthetic_message = {
                                "type": "user",
                                "content": event_data.get("content", ""),
                                "timestamp": event_data.get("timestamp", datetime.now().isoformat()),
                                "source": event_data.get("source", "auto_hook"),
                                "hook_name": event_data.get("hook_name")
                            }
                            conversation_history.append(synthetic_message)
                            logger.info(
                                "synthetic_user_message_added",
                                session_id=actual_session_id,
                                hook_name=event_data.get("hook_name"),
                                content_preview=synthetic_message["content"][:100]
                            )

                        # 地图程序仍由传输层负责即时展示；资源引用由 ReActAgent 统一持久化。
                        if event["type"] == "tool_result" and "data" in event:
                            data = event.get("data", {})
                            map_program = extract_map_program_from_tool_result_event(data)
                            if map_program:
                                session.metadata = merge_map_program_into_scene_metadata(
                                    session.metadata,
                                    map_program,
                                )

                        # ✅ 如果是完成或致命错误，先保存会话（在 yield 之前）
                        if event["type"] == "complete":
                            event_run_id = _event_run_id(event)
                            if not await run_ownership_registry.can_write(actual_session_id, event_run_id):
                                logger.info(
                                    "stale_run_complete_discarded",
                                    session_id=actual_session_id,
                                    run_id=event_run_id,
                                )
                                event_data = dumps_safe(event, default=str)
                                yield f"data: {event_data}\n\n"
                                break
                            # ✅ 添加最终答案消息
                            event_data = event.get("data") or {}
                            if event_data.get("answer"):
                                final_message = _build_final_message(event_data)
                                conversation_history.append(final_message)
                                logger.debug("response_message_added", answer_preview=event["data"]["answer"][:100])

                            # ✅ 关闭流式统计日志
                            # if streaming_chunk_count > 0:
                            #     logger.info(
                            #         "streaming_statistics",
                            #         session_id=actual_session_id,
                            #         total_events=event_count,
                            #         streaming_chunks=streaming_chunk_count
                            #     )

                            logger.info("saving_session_on_complete",
                                       session_id=actual_session_id,
                                       conversation_history_length=len(conversation_history))

                            persistence.append_complete(
                                session,
                                display_history=conversation_history,
                                drawio_board=latest_drawio_board or drawio_board_context,
                            )
                            saved = await session_manager.append_session_transcript(session)
                            if not saved:
                                raise RuntimeError("complete_transcript_save_failed")
                            if actual_session_id not in agent._session_store:
                                agent._session_store[actual_session_id] = {"last_used": datetime.utcnow()}
                            agent._session_store[actual_session_id]["display_history_persisted"] = True
                            await run_ownership_registry.complete(actual_session_id, event_run_id)
                        elif event["type"] in ["incomplete", "fatal_error", "interrupted"]:
                            if question_closed := await close_pending_question():
                                yield f"data: {dumps_safe(question_closed)}\n\n"
                            event_run_id = _event_run_id(event)
                            if not await run_ownership_registry.can_write(actual_session_id, event_run_id):
                                logger.info(
                                    "stale_run_terminal_discarded",
                                    session_id=actual_session_id,
                                    run_id=event_run_id,
                                    event_type=event["type"],
                                )
                                event_data = dumps_safe(event, default=str)
                                yield f"data: {event_data}\n\n"
                                break
                            # ✅ 将收集的数据存入 _session_store，供 react_agent.py 的 finally 块统一保存
                            if actual_session_id not in agent._session_store:
                                agent._session_store[actual_session_id] = {"last_used": datetime.utcnow()}

                            agent._session_store[actual_session_id]["has_error"] = event["type"] != "interrupted"
                            agent._session_store[actual_session_id]["error_type"] = event["type"]
                            event_data = event.get("data") or {}
                            if "error" in event_data:
                                agent._session_store[actual_session_id]["error_message"] = event_data.get("error", "Unknown error")
                            terminal_content = _terminal_display_content(event["type"], event_data)
                            persistence.append_terminal(
                                session,
                                display_history=conversation_history,
                                terminal_message={
                                    "type": event["type"],
                                    "content": terminal_content,
                                    "data": event_data,
                                    "timestamp": event_data.get("timestamp") or datetime.now().isoformat(),
                                },
                                drawio_board=latest_drawio_board or drawio_board_context,
                            )
                            saved = await session_manager.append_session_transcript(session)
                            if not saved:
                                raise RuntimeError("terminal_transcript_save_failed")
                            agent._session_store[actual_session_id]["display_history_persisted"] = True
                            await run_ownership_registry.complete(actual_session_id, event_run_id)

                            logger.info("collected_data_stored_on_error", session_id=actual_session_id, error_type=event["type"])

                        # 将事件序列化为 SSE 格式
                        event_data = dumps_safe(event, default=str)
                        yield f"data: {event_data}\n\n"

                        # 如果是完成或致命错误，结束循环
                        if event["type"] in ["complete", "incomplete", "fatal_error", "interrupted"]:
                            break

            except asyncio.CancelledError:
                question_closed = None
                if actual_session_id and session is not None and cancel_event is not None:
                    async def persist_interrupted_transcript() -> None:
                        nonlocal question_closed
                        # can_finalize 是清理链的第一环，必须放进不可中断区内：
                        # 取消风暴中它自身的 await 被打断会连带跳过暂停转录落盘。
                        if not await cancellation_registry.can_finalize(actual_session_id, cancel_event):
                            return
                        question_closed = await close_pending_question()
                        pause_reason = await cancellation_registry.pause_reason(
                            actual_session_id,
                            cancel_event,
                        )
                        if pause_reason == "user_paused":
                            persistence.append_paused(
                                session,
                                display_history=conversation_history,
                                run_id=latest_event_run_id or f"pending:{actual_session_id}",
                                partial_answer="".join(partial_answer_chunks),
                                drawio_board=latest_drawio_board or drawio_board_context,
                            )
                        else:
                            persistence.append_terminal(
                                session,
                                display_history=conversation_history,
                                terminal_message={
                                    "type": "interrupted",
                                    "content": "客户端已断开，本轮分析已取消",
                                    "timestamp": datetime.now().isoformat(),
                                },
                                drawio_board=latest_drawio_board or drawio_board_context,
                            )
                        saved = False
                        for attempt in range(3):
                            saved = await session_manager.append_session_transcript(session)
                            if saved:
                                break
                            if attempt < 2:
                                await asyncio.sleep(0.05)
                        if not saved:
                            raise RuntimeError("pause_checkpoint_failed")
                        if actual_session_id not in agent._session_store:
                            agent._session_store[actual_session_id] = {"last_used": datetime.utcnow()}
                        agent._session_store[actual_session_id]["display_history_persisted"] = True

                    try:
                        await _await_cancellation_resistant(persist_interrupted_transcript())
                    except Exception as pause_error:
                        await cancellation_registry.record_finalization_error(
                            actual_session_id,
                            cancel_event,
                            pause_error,
                        )
                        raise
                if question_closed is not None:
                    yield f"data: {dumps_safe(question_closed)}\n\n"
                raise
            except Exception as e:
                question_closed = None
                logger.error(
                    "stream_generation_error",
                    error=str(e),
                    exc_info=True
                )
                if session is not None and await run_ownership_registry.can_write(actual_session_id, latest_event_run_id):
                    question_closed = await close_pending_question()
                    # 保存失败会话
                    persistence.append_terminal(
                        session,
                        display_history=conversation_history,
                        terminal_message={
                            "type": "fatal_error",
                            "content": str(e),
                            "timestamp": datetime.now().isoformat(),
                        },
                        drawio_board=latest_drawio_board or drawio_board_context,
                    )
                    session.error = {
                        "type": "stream_error",
                        "message": str(e),
                        "timestamp": datetime.now().isoformat()
                    }
                    saved = await session_manager.append_session_transcript(session)
                    if saved and actual_session_id:
                        if actual_session_id not in agent._session_store:
                            agent._session_store[actual_session_id] = {"last_used": datetime.utcnow()}
                        agent._session_store[actual_session_id]["display_history_persisted"] = True
                    if saved:
                        logger.info("session_saved_on_exception", session_id=actual_session_id)
                    else:
                        logger.error(
                            "failed_to_save_session_on_exception",
                            session_id=actual_session_id,
                        )

                if question_closed is not None:
                    yield f"data: {dumps_safe(question_closed)}\n\n"
                error_event = {
                    "type": "fatal_error",
                    "data": {
                        "error": str(e),
                        "timestamp": None
                    }
                }
                yield f"data: {dumps_safe(error_event, default=str)}\n\n"
            finally:
                try:
                    if analysis_events is not None:
                        await close_async_generator(analysis_events)
                    if await close_pending_question():
                        if not await _await_cancellation_resistant(session_manager.save_session_metadata(session)):
                            raise RuntimeError("interaction_cleanup_save_failed")
                finally:
                    if actual_session_id and cancel_event is not None:
                        await cancellation_registry.unregister(actual_session_id, cancel_event)

        async def event_generator():
            # Serialize the complete read-run-write lifecycle, including route
            # transcript persistence. Waiting for an explicit pause happens
            # before acquiring the lock held by that still-finishing run.
            try:
                if request.previous_paused_run_id:
                    await cancellation_registry.cancel(
                        actual_session_id,
                        expected_run_id=request.previous_paused_run_id,
                        reason="user_paused",
                    )
                    await cancellation_registry.ensure_pause_succeeded(
                        actual_session_id, request.previous_paused_run_id
                    )
                async with session_advisory_lock(
                    actual_session_id,
                    wait_timeout=30 if request.previous_paused_run_id else 0,
                ):
                    from contextlib import nullcontext
                    from app.social.web_assistant import web_assistant_request

                    authority = (
                        web_assistant_request(actual_session_id, user, original_query, uuid.uuid4().hex)
                        if request.mode == "assistant" else nullcontext()
                    )
                    with authority:
                        gen = unlocked_event_generator()
                        try:
                            async for chunk in gen:
                                yield chunk
                        finally:
                            await gen.aclose()
            except (SessionRunConflict, PauseCheckpointError) as error:
                conflict = isinstance(error, SessionRunConflict)
                error_event = {
                    "type": "fatal_error",
                    "data": {
                        "code": "session_run_in_progress" if conflict else "pause_checkpoint_failed",
                        "error": "当前会话正在执行，请等待完成或暂停后重试" if conflict else "暂停记录保存失败，请重试当前消息",
                    },
                }
                yield f"data: {dumps_safe(error_event)}\n\n"

        detached_stream = _detached_run_stream(raw_request)
        if detached_stream is not None and analyze_kwargs["runtime_metadata"].get("same_run_questions"):
            # Question handoff works on Redis 3. The optional detached stream
            # additionally needs Redis Streams, introduced in Redis 5.
            try:
                redis_client = raw_request.app.state.auth_redis
                server = await redis_client.info(section="server")
                if int(server["redis_version"].split(".", 1)[0]) < 5:
                    detached_stream = None
            except (RedisError, KeyError, ValueError):
                logger.warning("workbench_detached_stream_capability_unavailable", exc_info=True)
                detached_stream = None
        if detached_stream is None or not actual_session_id:
            # Redis 不可用 / 功能关闭：回退旧内联模式（断开即取消）
            return create_sse_response(event_generator())

        stream_id = uuid.uuid4().hex
        await detached_stream.open(actual_session_id, stream_id)

        async def _execute_run() -> None:
            gen = event_generator()
            try:
                async with asyncio.timeout(settings.agent_detached_run_max_seconds):
                    async for chunk in gen:
                        await detached_stream.publish(stream_id, chunk)
            except TimeoutError:
                logger.warning(
                    "detached_run_timeout",
                    session_id=actual_session_id,
                    stream_id=stream_id,
                    max_seconds=settings.agent_detached_run_max_seconds,
                )
                # 超时直接 aclose 会让运行时收不到取消检查点，也就不产出任何
                # complete/interrupted 帧——用户在页面上只看到"停在工具调用"。
                # 先向镜像流补一条终局说明，再关闭生成器。
                await _publish_detached_timeout_frame(
                    detached_stream,
                    stream_id,
                    max_seconds=settings.agent_detached_run_max_seconds,
                )
            except asyncio.CancelledError:
                # 显式取消（/cancel）：生成器内部已保存中断转录，原样传播
                raise
            except Exception:
                logger.error(
                    "detached_run_failed",
                    session_id=actual_session_id,
                    stream_id=stream_id,
                    exc_info=True,
                )
            finally:
                # 生成器必须留在本任务的 Context 里关闭；stream.close 仍需抗取消。
                await _finish_detached_run(gen, detached_stream, stream_id)

        asyncio.create_task(_execute_run())
        logger.info(
            "detached_run_started",
            session_id=actual_session_id,
            stream_id=stream_id,
        )
        return create_sse_response(
            detached_stream.follow(stream_id, session_id=actual_session_id)
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "agent_analyze_failed",
            error=str(e),
            exc_info=True
        )
        raise HTTPException(
            status_code=500,
            detail=f"分析失败: {str(e)}"
        )


@router.get("/stream")
async def reconnect_detached_stream(
    raw_request: Request,
    session_id: str = Query(..., description="会话ID"),
    stream_id: Optional[str] = Query(None, description="断开前持有的 run stream id；缺省时解析会话活跃 run"),
    last_id: Optional[str] = Query(None, description="上次收到的 SSE 事件 id（等价 Last-Event-ID），缺省从起始回放"),
    user: CurrentUser = Depends(require_current_user),
    catalog: ConversationCatalogService = Depends(get_conversation_catalog),
):
    """重连脱离型 run 的事件流：先回放镜像，再实时跟随直到终止。

    - 页面刷新/弱网断开后调用本接口即可接回后端仍在运行（或已结束）的任务；
    - 流已过期或不存在时返回 404，前端应回退到会话恢复接口（/messages / restore）。
    """
    await catalog.require_read(session_id, user)
    stream = _detached_run_stream(raw_request)
    if stream is None:
        raise HTTPException(status_code=404, detail="detached_stream_unavailable")
    resolved_stream_id = stream_id or await stream.resolve_active(session_id)
    if not resolved_stream_id:
        raise HTTPException(status_code=404, detail="no_active_detached_run")
    if await stream.owner_of(resolved_stream_id) not in (None, session_id):
        # stream 归属另一会话：拒绝跨会话读取
        raise HTTPException(status_code=404, detail="no_active_detached_run")
    return create_sse_response(
        stream.follow(resolved_stream_id, session_id=session_id, last_id=last_id or "0")
    )


@router.post("/{session_id}/cancel")
async def cancel_analysis(
    session_id: str,
    request: Optional[AgentCancelRequest] = Body(default=None),
    user: CurrentUser = Depends(require_current_user),
    catalog: ConversationCatalogService = Depends(get_conversation_catalog),
):
    """Cancel an in-flight streaming analysis for a session."""
    await catalog.require_write(session_id, user)
    active_run_id = await run_ownership_registry.current_run_id(session_id)
    cancelled = await cancellation_registry.cancel(
        session_id,
        expected_run_id=request.run_id if request else None,
        reason=request.reason if request else "user_paused",
    )
    return {
        "success": True,
        "cancelled": cancelled,
        "session_id": session_id,
        "revoked_run_id": active_run_id,
        "message": "已发送取消信号" if cancelled else "没有找到运行中的分析任务",
    }


@router.post("/{session_id}/steer")
async def steer_analysis(
    session_id: str,
    request: AgentSteerRequest,
    user: CurrentUser = Depends(require_current_user),
    catalog: ConversationCatalogService = Depends(get_conversation_catalog),
):
    """Append user steering input to an active steerable run."""
    await catalog.require_write(session_id, user)
    accepted = await steering_registry.add_input(
        session_id,
        request.message,
        input_id=request.input_id,
        work_item=(
            request.work_item.model_dump(exclude_none=True)
            if request.work_item is not None
            else None
        ),
    )
    return {
        "success": True,
        "accepted": accepted,
        "session_id": session_id,
        "reason": None if accepted else "no_active_steerable_run_or_store_unavailable",
        "message": "已追加到当前执行任务" if accepted else "没有找到可追加的运行中任务",
    }


@router.post("/{session_id}/workbench/view-receipts")
async def submit_workbench_view_receipt(
    session_id: str,
    request: WorkbenchViewReceiptRequest,
    user: CurrentUser = Depends(require_current_user),
    catalog: ConversationCatalogService = Depends(get_conversation_catalog),
):
    """Resolve one same-turn workbench view request with the browser result.

    The request was registered by the workbench view tool with the trusted
    session, run, user and business object.  The client only contributes the
    result; a mismatched user, session or an already resolved request is
    rejected.  A view receipt never proves any business submission.
    """
    await catalog.require_write(session_id, user)
    from app.agent.runtime.view_receipts import view_receipt_registry

    pending = await view_receipt_registry.get(request.request_id)
    if pending is None or pending.session_id != session_id or pending.user_id != str(user.id):
        raise HTTPException(status_code=403, detail="view_receipt_belongs_to_another_owner")
    if request.status == "applied":
        # applied 必须与登记时的视图绑定一致；缺失或不匹配一律拒绝且不消费，
        # 既不让错误响应抢占合法回执，也不影响 stale/rejected 这类状态报告。
        def _matches(sent, registered):
            return bool(sent) and str(sent) == str(registered)

        # revision 有默认值 0，必须确认客户端确实提交了该字段，
        # 否则“省略 revision”会被默认值冒充成合法绑定。
        revision_submitted = "revision" in request.model_fields_set
        binding_ok = (
            _matches(request.instance, pending.instance)
            and revision_submitted
            and isinstance(request.revision, int) and request.revision == pending.revision
            and _matches(request.version, pending.version)
        )
        if not binding_ok:
            raise HTTPException(status_code=409, detail="view_receipt_binding_mismatch")
    receipt = request.model_dump(exclude_none=True)
    receipt.pop("request_id", None)
    resolved = await view_receipt_registry.resolve(
        request.request_id, outcome=request.status, receipt=receipt
    )
    if resolved is None:
        raise HTTPException(status_code=409, detail="view_receipt_not_found_or_resolved")
    return {
        "success": True,
        "request_id": request.request_id,
        "session_id": session_id,
        "status": request.status,
        "business_object": resolved.subject_id,
        "run_id": resolved.run_id,
    }


async def _resolve_same_run_question(
    session_id: str, interaction_id: str, request: AgentInteractionResolution, user: CurrentUser,
) -> dict:
    if request.run_id is None or request.work_item is None:
        raise HTTPException(422, "interaction_binding_required")
    if request.decision not in {"answer", "reject"}:
        raise HTTPException(422, "invalid_question_decision")

    user_id = str(user.id)
    try:
        stored = await question_interaction_store.get(interaction_id)
        if stored.get("user_id") != user_id or stored.get("session_id") != session_id:
            raise HTTPException(404, "interaction_not_found")
        if stored.get("run_id") != request.run_id:
            raise HTTPException(409, "interaction_run_changed")
        if stored["status"] != "pending":
            raise HTTPException(409, f"interaction_{stored['status']}")

        raw_question = stored["question"]
        question = json.loads(raw_question)
        current = await bind_question_target(request.work_item.model_dump(exclude_none=True))
        if not question_target_matches(question["work_item"], current):
            raise HTTPException(409, "interaction_work_item_changed")

        answers = None
        if request.decision == "answer":
            try:
                answers = validate_answers(question["questions"], request.answers or [])
            except (ValueError, TypeError) as exc:
                raise HTTPException(422, str(exc)) from exc
        result = {
            "status": "resolved" if answers is not None else "cancelled",
            "decision": request.decision,
            **({"answers": answers} if answers is not None else {}),
        }
        outcome = await question_interaction_store.resolve(
            interaction_id, user_id=user_id, session_id=session_id, run_id=request.run_id,
            registered_question=raw_question, resolution=result,
        )
    except QuestionTargetStale as exc:
        raise HTTPException(409, str(exc)) from exc
    except RedisError as exc:
        raise HTTPException(503, "question_interaction_store_unavailable") from exc

    if outcome == "missing":
        raise HTTPException(404, "interaction_not_found")
    if outcome != "accepted":
        raise HTTPException(409, f"interaction_{outcome}")
    return {
        "status": "resolved",
        "decision": request.decision,
        "interaction_id": interaction_id,
        "run_id": request.run_id,
        "continuation": SAME_RUN,
    }


@router.post("/{session_id}/interactions/{interaction_id}")
async def resolve_agent_interaction(
    session_id: str,
    interaction_id: str,
    request: AgentInteractionResolution,
    user: CurrentUser = Depends(require_current_user),
    catalog: ConversationCatalogService = Depends(get_conversation_catalog),
    raw_request: Request = None,
):
    """Resolve a pending user interaction such as workspace approval."""
    await catalog.require_write(session_id, user)
    session_manager = get_session_manager()
    session = await session_manager.load_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="session_not_found")

    pending = session.metadata.get("pending_interaction") if isinstance(session.metadata, dict) else None
    if isinstance(pending, dict) and pending.get("interaction_id") == interaction_id and "plugin_publish" in pending:
        if raw_request is None or user.auth_source == "app":
            raise HTTPException(409, "publish_confirmation_unavailable")
        try:
            async with session_advisory_lock(session_id, wait_timeout=2):
                return await _resolve_web_publish_interaction(
                    raw_request, user, session_manager, session_id, interaction_id, request,
                )
        except SessionRunConflict as exc:
            raise HTTPException(409, "session_run_in_progress") from exc

    # The live run holds the session lock. Redis owns the answer handoff;
    # only the run updates its transcript and session metadata.
    if request.run_id is not None or (
        isinstance(pending, dict)
        and pending.get("interaction_id") == interaction_id
        and pending.get("continuation") == SAME_RUN
    ):
        return await _resolve_same_run_question(session_id, interaction_id, request, user)

    # App transport acknowledgements remain idempotent even when answered on Web.
    if request.decision in {"answer", "reject"}:
        from app.api.social_app_routes import get_app_run_store
        try:
            resolution = await get_app_run_store().resolve_interaction(
                session_id, interaction_id, request.decision, request.answers
            )
        except LookupError:
            resolution = None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        if resolution is not None:
            if isinstance(pending, dict) and pending.get("interaction_id") == interaction_id:
                session.metadata.pop("pending_interaction", None)
                if not await session_manager.save_session_metadata(session):
                    raise HTTPException(500, "interaction_resolution_save_failed")
            return resolution
    if not isinstance(pending, dict) or pending.get("interaction_id") != interaction_id:
        raise HTTPException(status_code=404, detail="interaction_not_found")

    resume_query = None
    validated_answers = None
    if pending.get("kind") == "structured_question":
        if request.decision == "answer":
            try:
                validated_answers = validate_answers(pending["questions"], request.answers or [])
            except (ValueError, TypeError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            resume_query = format_answers(pending["questions"], validated_answers)
        elif request.decision != "reject":
            raise HTTPException(status_code=422, detail="invalid_question_decision")

    promotion = pending.get("promotion") if isinstance(pending.get("promotion"), dict) else None
    session.metadata.pop("pending_interaction", None)
    session.metadata["last_interaction"] = {
        "interaction_id": interaction_id,
        "decision": request.decision,
        "response": request.response,
        "answers": validated_answers,
        "resolved_at": datetime.now(timezone.utc).isoformat(),
    }
    if request.decision == "approve" and is_workspace_promotion(promotion):
        session.metadata["workspace_mode"] = promotion["target_mode"]
        session.metadata["workspace_status"] = "active"
    elif request.decision == "reject":
        session.metadata.pop("workspace", None)
        session.metadata.pop("workspace_session_id", None)
        session.metadata.pop("workspace_mode", None)
        session.metadata["workspace_status"] = "rejected"

    if not await session_manager.save_session_metadata(session):
        raise HTTPException(status_code=500, detail="interaction_resolution_save_failed")
    return {
        "status": "resolved",
        "request_id": f"answer:{interaction_id}",
        "interaction_id": interaction_id,
        "decision": request.decision,
        "workspace_mode": session.metadata.get("workspace_mode"),
        "resume_query": resume_query,
        "mode": pending.get("mode"),
        "pending_request": (
            pending.get("pending_request")
            if request.decision == "approve" and isinstance(pending, dict)
            else None
        ),
    }


async def _resolve_web_publish_interaction(
    raw_request: Request, user: CurrentUser, session_manager, session_id: str,
    interaction_id: str, request: AgentInteractionResolution,
) -> dict:
    session = await session_manager.load_session(session_id)
    pending = (session.metadata or {}).get("pending_interaction") if session else None
    if (
        not isinstance(pending, dict) or pending.get("interaction_id") != interaction_id
        or pending.get("kind") != "structured_question" or pending.get("mode") != "assistant"
    ):
        raise HTTPException(409, "publish_confirmation_already_resolved_or_expired")
    descriptor = normalize_publish_descriptor(pending)
    if descriptor is None:
        raise HTTPException(409, "publish_confirmation_unavailable")
    answers = None
    if request.decision == "answer":
        try:
            answers = validate_answers(pending["questions"], request.answers or [])
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc
    elif request.decision != "reject":
        raise HTTPException(422, "invalid_question_decision")

    approved = build_publish_grant(pending, answers or []) is not None
    approval = _publish_approval_store(raw_request, user, session_id, interaction_id)
    try:
        resolved = await approval.resolve(
            descriptor["plugin"], descriptor["tool"], descriptor["args_digest"], approved=approved,
        )
    except RedisError as exc:
        raise HTTPException(503, "publish_confirmation_store_unavailable") from exc
    if not resolved:
        raise HTTPException(409, "publish_confirmation_already_resolved_or_expired")

    session.metadata.pop("pending_interaction", None)
    session.metadata["last_interaction"] = {
        "interaction_id": interaction_id, "decision": request.decision,
        "response": request.response, "answers": answers,
        "resolved_at": datetime.now(timezone.utc).isoformat(),
    }
    if not await session_manager.save_session_metadata(session):
        raise HTTPException(500, "interaction_resolution_save_failed")
    return {
        "status": "resolved", "request_id": f"answer:{interaction_id}",
        "interaction_id": interaction_id, "decision": request.decision,
        "workspace_mode": session.metadata.get("workspace_mode"),
        "resume_query": format_answers(pending["questions"], answers) if approved else None,
        "mode": "assistant", "pending_request": None,
        **({"publish_interaction_id": interaction_id} if approved else {}),
    }


@router.post("/query", response_model=AgentQueryResponse)
async def simple_query(request: AgentQueryRequest):
    """
    简单查询接口（非流式）

    适用于不需要实时进度的简单查询。
    """
    logger.info(
        "agent_query_request",
        query=request.query[:100],
        max_iterations=request.max_iterations
    )

    try:
        if request.assistant_mode == "report-generation-expert":
            raise HTTPException(status_code=501, detail="报告生成专家尚未实现，敬请期待")
        agent = select_agent_instance(request)
        logger.info(
            "agent_query_with_assistant_mode",
            assistant_mode=request.assistant_mode or "general-agent",
            agent_id=id(agent),
        )

        # 收集结果
        answer = ""
        session_id = ""
        iterations = 0
        completed = False

        async for event in agent.analyze(
            request.query,
            session_id=request.session_id,
            user_identifier=request.user_identifier,
            max_iterations=request.max_iterations
        ):
            if event["type"] == "start":
                session_id = event["data"].get("session_id", "")

            elif event["type"] == "complete":
                answer = event["data"].get("answer", "")
                iterations = event["data"].get("iterations", 0)
                completed = True
                break

            elif event["type"] == "incomplete":
                answer = event["data"].get("answer", "")
                iterations = event["data"].get("iterations", 0)
                completed = False
                break

            elif event["type"] == "fatal_error":
                raise HTTPException(
                    status_code=500,
                    detail=event["data"].get("error", "未知错误")
                )

        return AgentQueryResponse(
            answer=answer,
            session_id=session_id,
            iterations=iterations,
            completed=completed
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "agent_query_failed",
            error=str(e),
            exc_info=True
        )
        raise HTTPException(
            status_code=500,
            detail=f"查询失败: {str(e)}"
        )



# Keep the old Agent URL as an alias of the canonical /api/tools API.
router.include_router(tool_router, include_in_schema=False)



@router.get("/health")
async def agent_health():
    """
    Agent 健康检查
    """
    return {
        "status": "healthy",
        "agent_type": "ReAct Agent",
        "instances": {
            "multi_expert": {
                "tools_count": len(multi_expert_agent_instance.get_available_tools()),
                "max_iterations": multi_expert_agent_instance.max_iterations,
                "description": "通用Agent模式"
            },
            "meteorology_expert": {
                "tools_count": len(meteorology_expert_agent_instance.get_available_tools()),
                "max_iterations": meteorology_expert_agent_instance.max_iterations,
                "description": "气象专家模式"
            },
            "data_visualization_expert": {
                "tools_count": len(data_viz_agent_instance.get_available_tools()),
                "max_iterations": data_viz_agent_instance.max_iterations,
                "description": "数据可视化专家模式"
            },
            "report_generation_expert": {
                "tools_count": 0,
                "max_iterations": 0,
                "description": "报告生成专家（预留，暂未实现）"
            }
        }
    }

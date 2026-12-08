"""Authenticated Web views of assistant conversations, notifications and running delegations.

助手定位为环境监测分析与运维管理智能体：个人记忆、提醒与后台计划、事项跟进、
使用建议都不再属于助手能力，对应的 /tasks 与 /suggestions 接口已随工具一并移除。
"""

from typing import Annotated, Literal
from uuid import uuid4

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.auth.dependencies import require_current_user
from app.auth.models import CurrentUser
from app.conversations import ConversationSource
from app.conversations.dependencies import get_conversation_catalog
from app.social.assistant_request import require_assistant_request
from app.social.assistant_tasks import AssistantTaskService, TaskConflict, TaskNotFound
from app.social.web_assistant import web_assistant_request
from config.settings import settings

router = APIRouter(prefix="/api/assistant", tags=["assistant"])


def task_service():
    return AssistantTaskService()


AuthenticatedUser = Annotated[CurrentUser, Depends(require_current_user)]
Tasks = Annotated[AssistantTaskService, Depends(task_service)]
Catalog = Annotated[object, Depends(get_conversation_catalog)]


class ConversationReadRequest(BaseModel):
    through_sequence: int = Field(ge=-1, strict=True)


@router.get("/conversations")
async def assistant_conversations(
    user: AuthenticatedUser,
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    from app.conversations.assistant_sync import AssistantConversationSync
    return {"sessions": await AssistantConversationSync().summaries(user, limit=limit, offset=offset)}


@router.get("/conversations/{session_id}/sync")
async def assistant_conversation_sync(
    session_id: str, user: AuthenticatedUser, revision: int | None = Query(None, ge=0),
):
    from app.agent.task.todo_store import InvalidTodoSessionId, read_todos
    from app.conversations.assistant_sync import AssistantConversationSync

    snapshot = await AssistantConversationSync().snapshot(user, session_id, revision=revision)
    try:
        snapshot["todos"] = await read_todos(snapshot["session_id"])
    except InvalidTodoSessionId:
        snapshot["todos"] = []
    except (OSError, ValueError) as exc:
        structlog.get_logger(__name__).warning(
            "session_todos_sync_failed", session_id=session_id, error_type=type(exc).__name__,
        )
        raise HTTPException(500, "session_todos_unavailable") from None
    return snapshot


@router.post("/conversations/{session_id}/read")
async def assistant_conversation_read(
    session_id: str, payload: ConversationReadRequest, user: AuthenticatedUser,
):
    from app.conversations.assistant_sync import AssistantConversationSync
    return await AssistantConversationSync().mark_read(user, session_id, payload.through_sequence)


async def result(awaitable):
    try:
        return await awaitable
    except HTTPException:
        raise
    except TaskNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except TaskConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        structlog.get_logger(__name__).exception("web_assistant_operation_failed")
        raise HTTPException(503, "助理服务暂不可用，请稍后重试") from exc


async def _source(catalog, user, session_id):
    """确认会话属于当前用户且来自 Web；管理员读权限不等于可操作他人会话。"""
    row = await catalog.require_write(session_id, user)
    if row.owner_user_id != user.id or row.source != ConversationSource.WEB:
        raise HTTPException(404, "session_not_found")
    return row


def _available(name):
    """操作对应的工具必须仍在当前项目的助手工具集里，且已启用。"""
    from app.agent.prompts.tool_registry import get_tools_by_mode
    from app.tools import global_tool_registry

    if (
        name not in get_tools_by_mode("assistant")
        or global_tool_registry.get_tool_status(name) != "enabled"
    ):
        raise HTTPException(403, "当前项目未开放此助理操作")


@router.get("/notifications")
async def notifications(
    user: AuthenticatedUser,
    service: Tasks,
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0),
    unread_only: bool = False,
):
    from app.social.assistant_notifications import AssistantNotificationService

    return await result(AssistantNotificationService(service.session_factory).list(
        settings.project_id, user.id, limit=limit, offset=offset, unread_only=unread_only,
    ))


@router.post("/notifications/{message_id}/read")
async def read_notification(message_id: str, user: AuthenticatedUser, service: Tasks):
    from app.social.assistant_notifications import AssistantNotificationService

    await result(AssistantNotificationService(service.session_factory).mark_read(settings.project_id, user.id, message_id))
    return {"success": True}


class AssistantRunSteerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=20000)


@router.post("/runs/{run_id}/steer")
async def assistant_run_steer(
    run_id: str,
    payload: AssistantRunSteerRequest,
    user: AuthenticatedUser,
    catalog: Catalog,
    session_id: str = Query(min_length=1, max_length=255),
):
    """追问直通（阶段 B）：把用户追问转交给该会话运行中的后台委派。

    前端在会话快照的 background_runs 显示唯一活跃 run 时调用本端点，
    消息直达子会话 steering；多活跃 run 或新任务仍走常规对话由 assistant 裁决。
    """
    from app.social.assistant_runs import AssistantRunService

    _available("manage_assistant_runs")
    row = await _source(catalog, user, session_id)
    message = payload.message.strip()
    with web_assistant_request(session_id, user, message, uuid4().hex):
        accepted = await AssistantRunService().steer_run(
            settings.project_id,
            row.owner_user_id,
            session_id=session_id,
            run_id=run_id,
            message=message,
        )
    return {
        "run_id": run_id,
        "session_id": session_id,
        "accepted": bool(accepted),
        "status": "steer_requested" if accepted else "not_accepted",
        "message": "已转交给运行中的任务" if accepted else "该任务当前不接受补充要求",
    }

"""Staged API contract for the Jiangsu smart-event center."""

from __future__ import annotations

import asyncio
import json
import mimetypes
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from structlog import get_logger

from app.auth.dependencies import require_admin_user, require_current_user
from app.auth.models import CurrentUser
from app.services.jiangsu_smart_event import JiangsuSmartEventService, SmartEventUpstreamError
from app.services.jiangsu_smart_event_workbench import WORKBENCH_REVIEW_COLUMNS, workbench_event_fields
from app.services.jiangsu_station_assignee import suggested_assignee_for
from app.services.task_review import load_reviews
from app.tools.jiangsu.alarm_order_types import (
    build_clue_json,
    dispatch_order_type_for_event,
    platform_order_type_catalog,
    platform_order_type_label,
)
from app.tools.jiangsu.demo_freeze import (
    demo_freeze_active,
    demo_freeze_date,
    demo_freeze_window,
)
from app.tools.jiangsu.security_alarm_source import JiangsuSecurityAlarmSource
from app.utils.path_config import get_data_registry, is_path_within, resolve_agent_path

router = APIRouter(prefix="/api/jiangsu/smart-events", tags=["jiangsu-smart-events"])
logger = get_logger(__name__)


def _json(payload: Any) -> Response:
    """事件详情带完整证据包（几百 KB），在线程里直接序列化。

    返回 dict 时 FastAPI 会在事件循环上做 jsonable_encoder（几百 KB 约 60ms），
    这段时间同进程其他请求都在排队。证据数据读自 JSON 文件、都是 JSON 原生类型，
    序列化口径与默认 JSONResponse 一致。
    """
    return Response(
        json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
        media_type="application/json",
    )


async def _attach_alarm_pushes(service: JiangsuSmartEventService, event: dict[str, Any]) -> None:
    """给事件详情挂上告警推送记录与送达状态（时间线的「推送告警」节点用），只读。"""
    from app.scenarios.jiangsu_wechat_push import wechat_push_queue
    from app.services.jiangsu_smart_event_notifications import push_view

    state = await service.alarm_push_state()
    event.update(await asyncio.to_thread(push_view, event, state, wechat_push_queue.message_status))


def _video_image_rows(event: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Collect video/security-alarm rows from the evidence package (legacy fallback included)."""
    event = event if isinstance(event, dict) else {}
    package = event.get("evidence_package")
    if isinstance(package, dict):
        sources = package.get("sources")
        source = sources.get("video") if isinstance(sources, dict) else None
        rows = source.get("data") if isinstance(source, dict) else None
        if isinstance(rows, list):
            selected = [row for row in rows if isinstance(row, dict)]
            if selected:
                return selected
    evidence = event.get("evidence")
    video = evidence.get("video") if isinstance(evidence, dict) else None
    if isinstance(video, dict):
        metadata = video.get("metadata") if isinstance(video.get("metadata"), dict) else {}
        if metadata.get("image_path"):
            return [{"image_path": metadata["image_path"]}]
        rows = video.get("data")
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
    elif isinstance(video, list):
        return [row for row in video if isinstance(row, dict)]
    return []


def _pick_video_image_row(
    rows: list[dict[str, Any]], *, index: int, alarm_id: str | None
) -> dict[str, Any] | None:
    if alarm_id not in (None, ""):
        key = str(alarm_id).strip()
        for row in rows:
            value = row.get("alarm_id")
            if value in (None, ""):
                value = row.get("id")
            if str(value if value is not None else "") == key:
                return row
        return None
    return rows[index] if 0 <= index < len(rows) else None


def _image_response(path: Any) -> FileResponse:
    media_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    return FileResponse(
        path,
        media_type=media_type,
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"},
    )


@router.get("/{event_id}/video-image")
async def video_image(
    event_id: str,
    index: int = Query(default=0, ge=0),
    alarm_id: str | None = Query(default=None, max_length=80),
    user: CurrentUser = Depends(require_current_user),
):
    event = await JiangsuSmartEventService().get_event(event_id)
    rows = _video_image_rows(event)
    row = _pick_video_image_row(rows, index=index, alarm_id=alarm_id)
    if row is None:
        raise HTTPException(status_code=404, detail="video_image_not_found")
    path_value = row.get("image_path")
    if path_value:
        path = resolve_agent_path(path_value)
        if is_path_within(path, [get_data_registry()]) and path.is_file():
            return _image_response(path)
    alarm_key = row.get("alarm_id") if row.get("alarm_id") is not None else row.get("id")
    if alarm_key in (None, "") or row.get("image_available") is not True:
        raise HTTPException(status_code=404, detail="video_image_not_found")
    try:
        path = await JiangsuSecurityAlarmSource().ensure_image(int(alarm_key))
    except Exception as exc:  # noqa: BLE001 - image absence is a normal 404
        logger.warning(
            "smart_event_video_image_unavailable",
            event_id=event_id,
            alarm_id=str(alarm_key),
            error=str(exc)[:200],
        )
        raise HTTPException(status_code=404, detail="video_image_not_found") from exc
    if not is_path_within(path, [get_data_registry()]) or not path.is_file():
        raise HTTPException(status_code=404, detail="video_image_not_found")
    return _image_response(path)


class SmartEventConfigRequest(BaseModel):
    values: dict = Field(default_factory=dict)


class SmartEventTaskRequest(BaseModel):
    conversation_id: str | None = Field(default=None, max_length=120)


class SmartEventOperationRequest(BaseModel):
    action: str = Field(min_length=1, max_length=80)
    summary: str = Field(min_length=1, max_length=2000)
    details: dict[str, Any] = Field(default_factory=dict)


class SmartEventDispatchOrderRequest(BaseModel):
    order_type: str | None = Field(default=None, max_length=120)
    urgency_type: str | None = Field(default=None, max_length=20)
    issued_types: list[str] = Field(default_factory=list)
    assignee: str | None = Field(default=None, max_length=120)
    title: str = Field(min_length=1, max_length=240)
    description: str | None = Field(default=None, max_length=4000)


def _default_times() -> tuple[str, str]:
    if demo_freeze_active():
        frozen_start, frozen_end = demo_freeze_window()
        return frozen_start.isoformat(), frozen_end.isoformat()
    end = datetime.now().astimezone()
    return (end - timedelta(hours=24)).isoformat(), end.isoformat()


@router.get("/demo-window")
async def get_smart_event_demo_window(
    user: CurrentUser = Depends(require_current_user),
) -> dict:
    """Expose the demo freeze window so the frontend can default to it."""
    if not demo_freeze_active():
        return {"frozen": False, "freeze_date": None, "window": None}
    frozen_start, frozen_end = demo_freeze_window()
    return {
        "frozen": True,
        "freeze_date": demo_freeze_date().isoformat(),
        "window": {"start": frozen_start.isoformat(), "end": frozen_end.isoformat()},
    }


@router.get("")
async def list_smart_events(
    start_time: str | None = Query(default=None),
    end_time: str | None = Query(default=None),
    station_code: list[str] | None = Query(default=None),
    status: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    limit: int = Query(default=10, ge=1, le=100),
    page: int = Query(default=1, ge=1),
    event_type: str | None = Query(default=None),
    event_types: list[str] | None = Query(default=None),
    level: str | None = Query(default=None),
    refresh: bool = Query(default=True),
    user: CurrentUser = Depends(require_current_user),
) -> dict:
    default_start, default_end = _default_times()
    try:
        return await JiangsuSmartEventService().list_events(
            start_time=start_time or default_start,
            end_time=end_time or default_end,
            station_codes=station_code,
            status=status,
            keyword=keyword,
            limit=limit,
            refresh=refresh and not demo_freeze_active(),
            page=page,
            summary=True,
            event_type=event_type,
            event_types=event_types,
            level=level,
        )
    except SmartEventUpstreamError as exc:
        raise HTTPException(status_code=502, detail={"code": "smart_event_upstream_unavailable", "message": str(exc)}) from exc


@router.post("/sync")
async def sync_smart_events(
    start_time: str | None = Query(default=None),
    end_time: str | None = Query(default=None),
    station_code: list[str] | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=100),
    wait_for_ai: bool = Query(default=False, description="是否等待事件 Agent 完成并回写详情"),
    dispatch_ai: bool = Query(default=False, description="是否将待执行事件发布到事件驱动 Agent；事件中心展示阶段默认关闭"),
    user: CurrentUser = Depends(require_current_user),
) -> dict:
    if demo_freeze_active():
        raise HTTPException(
            status_code=409,
            detail={"code": "demo_freeze_active", "message": "演示冻结模式已开启，实时同步已禁用"},
        )
    default_start, default_end = _default_times()
    try:
        result = await JiangsuSmartEventService().sync_alarm_events(
            start_time=start_time or default_start,
            end_time=end_time or default_end,
            station_codes=station_code,
            actor={"user_id": user.id, "username": user.username},
            limit=limit,
            wait_for_ai=wait_for_ai,
            dispatch_ai=dispatch_ai,
        )
    except SmartEventUpstreamError as exc:
        raise HTTPException(status_code=502, detail={"code": "smart_event_upstream_unavailable", "message": str(exc)}) from exc
    return {"status": "synced", **result}


@router.get("/config/current")
async def get_smart_event_config(
    user: CurrentUser = Depends(require_current_user),
) -> dict:
    service = JiangsuSmartEventService()
    return {"config": await asyncio.to_thread(service.load_config), "source": "local_fallback", "platform_config_api": False}


@router.put("/config/current")
async def save_smart_event_config(
    request: SmartEventConfigRequest,
    user: CurrentUser = Depends(require_admin_user),
) -> dict:
    service = JiangsuSmartEventService()
    try:
        config = await asyncio.to_thread(service.save_config, request.values)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"config": config, "source": "local_fallback", "platform_config_api": False}


@router.get("/tasks")
async def list_smart_event_tasks(
    event_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
    user: CurrentUser = Depends(require_current_user),
) -> dict:
    tasks = JiangsuSmartEventService().list_tasks(event_id=event_id, status=status, limit=limit)
    return {"tasks": tasks, "total": len(tasks), "source": "alarm_adapter_store"}


@router.get("/tasks/{task_id}")
async def get_smart_event_task(
    task_id: str,
    user: CurrentUser = Depends(require_current_user),
) -> dict:
    task = JiangsuSmartEventService().get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="smart_event_task_not_found")
    return {"task": task}


@router.get("/workbench")
async def list_smart_event_workbench(
    keyword: str | None = Query(default=None, max_length=120),
    site: str | None = Query(default=None, max_length=255),
    status: str | None = Query(default=None, max_length=32),
    event_type: str | None = Query(default=None, max_length=120),
    event_types: list[str] | None = Query(default=None),
    level: str | None = Query(default=None, max_length=32),
    decision: str | None = Query(default=None, max_length=64),
    data_impact: str | None = Query(default=None, max_length=32, description="AI 数据影响结论"),
    date_from: str | None = Query(default=None, description="完成日期起（YYYY-MM-DD）"),
    date_to: str | None = Query(default=None, description="完成日期止（YYYY-MM-DD，含当日）"),
    stage: str | None = Query(default=None, max_length=16, description="队列阶段：空=未结束，all=全部"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: CurrentUser = Depends(require_current_user),
) -> Response:
    """智能事件工作台队列：已出 AI 研判的事件联当前审核记录，按阶段计数与分页。

    行上带审核状态、AI 建议、增量研判状态与行内操作可用性（派单 / 归档）。
    事件反馈不再由人工提交：平台工单完结时由回流抓取器自动写入并触发增量研判。

    队列每页可达上百 KB，在线程里直接序列化（见 ``_json``）：返回 dict 时 FastAPI 会在
    事件循环上做 jsonable_encoder，这段时间同进程其他请求都在排队。
    """
    try:
        result = await JiangsuSmartEventService().list_workbench_events(
            keyword=keyword, site=site, status=status, event_type=event_type, event_types=event_types,
            level=level, decision=decision, data_impact=data_impact, date_from=date_from, date_to=date_to, stage=stage,
            limit=limit, offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    for row in result.get("events", []):
        if row.get("dispatch_draft"):
            row["dispatch_draft"].update(assignee=user.username, issued_types=["App"])
    return await asyncio.to_thread(_json, result)


@router.get("/{event_id}")
async def get_smart_event(
    event_id: str,
    start_time: str | None = Query(default=None),
    end_time: str | None = Query(default=None),
    user: CurrentUser = Depends(require_current_user),
) -> dict:
    default_start, default_end = _default_times()
    service = JiangsuSmartEventService()
    try:
        event = await service.get_event(
            event_id,
            start_time=start_time or default_start,
            end_time=end_time or default_end,
            limit=100,
        )
    except SmartEventUpstreamError as exc:
        raise HTTPException(status_code=502, detail={"code": "smart_event_upstream_unavailable", "message": str(exc)}) from exc
    if event is None:
        raise HTTPException(status_code=404, detail="smart_event_not_found")
    await _attach_alarm_pushes(service, event)
    # 派单弹窗按平台定义的类型枚举展示；已派单事件保留当时写入的类型。
    # 无默认分类时由本人手动选择平台告警类型。
    order_type = (
        str(event.get("platform_order_type") or "").strip()
        or dispatch_order_type_for_event(event)
        or ""
    )
    event["platform_order_type"] = order_type or None
    event["platform_order_type_label"] = platform_order_type_label(order_type) if order_type else ""
    event["dispatch_allowed"] = event.get("event_status") in {"待复核", "待归档", "已反馈"}
    return await asyncio.to_thread(
        _json, {"event": event, "platform_order_types": platform_order_type_catalog()}
    )


@router.get("/{event_id}/workbench")
async def get_smart_event_workbench(
    event_id: str,
    user: CurrentUser = Depends(require_current_user),
) -> Response:
    """智能事件工作台详情：事件、当前审核记录与派单预填一次给齐。

    审核记录只带当前版本（``history`` 逐版带全量提交，不进工作台详情）。
    """
    service = JiangsuSmartEventService()
    event = await service.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="smart_event_not_found")
    await _attach_alarm_pushes(service, event)
    review = None
    if event.get("review_id"):
        reviews = await asyncio.to_thread(
            load_reviews, [event["review_id"]], columns=WORKBENCH_REVIEW_COLUMNS
        )
        review = reviews.get(event["review_id"])
    event.update(
        workbench_event_fields(
            event,
            review,
            suggested_assignee=user.username,
        )
    )
    if event.get("dispatch_draft"):
        event["dispatch_draft"].update(assignee=user.username, issued_types=["App"])
    return await asyncio.to_thread(
        _json, {"event": event, "review": review, "platform_order_types": platform_order_type_catalog()}
    )


@router.post("/{event_id}/evidence")
async def collect_smart_event_evidence(
    event_id: str,
    user: CurrentUser = Depends(require_current_user),
) -> dict:
    """Collect the event-specific evidence package without dispatching AI."""
    try:
        result = await JiangsuSmartEventService().collect_event_evidence(event_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="smart_event_not_found") from exc
    return {"status": "collected", **result}


@router.post("/evidence/collect")
async def collect_all_smart_event_evidence(
    limit: int = Query(default=100, ge=1, le=1000),
    user: CurrentUser = Depends(require_current_user),
) -> dict:
    """Collect packages for all currently uncollected events; AI is untouched."""
    if demo_freeze_active():
        raise HTTPException(
            status_code=409,
            detail={"code": "demo_freeze_active", "message": "演示冻结模式已开启，批量证据采集已禁用"},
        )
    return {"status": "collected", **await JiangsuSmartEventService().collect_all_event_evidence(limit=limit)}


@router.post("/{event_id}/operations")
async def record_smart_event_operation(
    event_id: str,
    request: SmartEventOperationRequest,
    user: CurrentUser = Depends(require_current_user),
) -> dict:
    service = JiangsuSmartEventService()
    try:
        record = service.record_operation(
            event_id,
            action=request.action,
            summary=request.summary,
            details=request.details,
            actor={"user_id": user.id, "username": user.username},
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="smart_event_not_found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"operation": record}


async def _enqueue_dispatch_wechat_push(
    *,
    event_id: str,
    event: dict[str, Any],
    request: SmartEventDispatchOrderRequest,
    platform_result: dict[str, Any] | None,
) -> dict[str, Any]:
    """派单后按站点解析运维单位微信群并入队推送；任何失败只记录，不影响派单。

    入队逻辑在 ``dispatch_routing.enqueue_dispatch_push``（自动派单复用同一实现）：
    站点→运维单位→群名解析不到（未启用/未配置/歧义）明确跳过并给原因，不兜底
    乱发；文案为确定性渲染（不经 LLM），场景前缀写在首行。
    """
    from app.scenarios.jiangsu_wechat_push import dispatch_routing

    try:
        return await dispatch_routing.enqueue_dispatch_push(
            event=event,
            order_type=request.order_type,
            urgency_type=request.urgency_type,
            assignee=request.assignee,
            title=request.title,
            description=request.description,
            platform_result=platform_result,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "jiangsu_wechat_push_enqueue_failed", event_id=event_id, error=str(exc)
        )
        return {"status": "failed", "reason": "enqueue_failed"}


async def _ops_identity(http: Request, user: CurrentUser) -> str:
    scheme, _, token = http.headers.get("authorization", "").partition(" ")
    if user.auth_source != "company" or scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(403, "请使用本人运维平台账号登录后接单")
    try:
        client = http.app.state.auth_service._platform_client
        identity = await client._get_current_user(token.strip(), "SunOps", platform_sys_code="SunOps")
    except Exception:
        raise HTTPException(403, "未能验证本人运维平台登录态，未派单") from None
    if identity.id != user.id or identity.username != user.username or not user.username.strip():
        raise HTTPException(403, "运维平台身份不一致，未派单")
    return token.strip()


@router.post("/{event_id}/dispatch-order")
async def dispatch_smart_event_order(
    event_id: str,
    request: SmartEventDispatchOrderRequest,
    http: Request,
    user: CurrentUser = Depends(require_current_user),
) -> dict:
    """运维用户确认本人接单，建单、领取与回查分别记录。"""
    from app.tools.jiangsu.platform_workflow import (
        claim_alarm_order, create_smart_event_dispatch_order, platform_writeback_enabled,
    )
    if not platform_writeback_enabled():
        raise HTTPException(409, "平台写回未开启，无法接单")
    token = await _ops_identity(http, user)
    actor = {"user_id": user.id, "username": user.username}
    service = JiangsuSmartEventService()
    if request.order_type not in {option["value"] for option in platform_order_type_catalog()}:
        raise HTTPException(422, "请选择有效的平台告警工单类型")
    issued = ["App"]
    try:
        event = await asyncio.to_thread(
            service.dispatch_order, event_id, title=request.title, order_type=request.order_type,
            urgency_type=request.urgency_type, issued_types=issued, assignee=user.username,
            description=request.description, actor=actor,
        )
    except KeyError as exc:
        raise HTTPException(404, "smart_event_not_found") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    result = await create_smart_event_dispatch_order(
        event_id=event_id, site_id=str(event.get("site_id") or ""),
        site_name=str(event.get("site_name") or ""), title=request.title,
        description=request.description or "", urgency_type=request.urgency_type or "Middle",
        issued_types=issued, order_type=str(event.get("platform_order_type") or ""),
        event_start_time=str(event.get("event_start_time") or event.get("latest_occurrence_time") or ""),
        clue_json=build_clue_json(event),
    )
    result["claim"] = await claim_alarm_order(result, user, token)
    event = await asyncio.to_thread(service.record_platform_dispatch, event_id, result, actor=actor)
    return {"event": event, "claim": result["claim"]}


@router.post("/{event_id}/tasks")
async def create_smart_event_task(
    event_id: str,
    request: SmartEventTaskRequest | None = None,
    user: CurrentUser = Depends(require_current_user),
) -> dict:
    service = JiangsuSmartEventService()
    try:
        result = await service.run_ai_judgment(
            event_id,
            actor={"user_id": user.id, "username": user.username},
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="smart_event_not_found") from exc
    task = result["task"]
    if request and request.conversation_id:
        task["conversation_id"] = request.conversation_id
        store = service._load_store()
        for item in store.get("tasks", []):
            if item.get("task_id") == task["task_id"]:
                item["conversation_id"] = request.conversation_id
        service._save_store(store)
    result["task"] = service.get_task(task["task_id"]) or task
    return result


@router.post("/{event_id}/ai-dispatch")
async def dispatch_smart_event_ai_judgment(
    event_id: str,
    user: CurrentUser = Depends(require_current_user),
) -> dict:
    """Manually start one event's AI task from the event center."""
    service = JiangsuSmartEventService()
    try:
        return {
            "status": "dispatched",
            **await service.run_ai_judgment(
                event_id,
                actor={"user_id": user.id, "username": user.username},
            ),
        }
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="smart_event_not_found") from exc

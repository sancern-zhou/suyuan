"""Staged API contract for the Jiangsu smart-event center."""

from __future__ import annotations

import asyncio
import json
import mimetypes
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from structlog import get_logger

from app.auth.dependencies import require_admin_user, require_current_user
from app.auth.models import CurrentUser
from app.services.jiangsu_smart_event import JiangsuSmartEventService, SmartEventUpstreamError
from app.services.jiangsu_smart_event_closure import closure_blocker, dispatch_available, changes
from app.services.jiangsu_smart_event_app_orders import (
    active_fault_orders,
    attachment_file,
    load_view,
    public_view,
)
from app.services.jiangsu_smart_event_workbench import DEFAULT_ASSIGNEE, WORKBENCH_REVIEW_COLUMNS, workbench_event_fields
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
    """给事件详情挂上告警推送记录、送达状态与推送正文（时间线的「推送告警」节点用），只读。"""
    from app.scenarios.jiangsu_wechat_push import wechat_push_queue
    from app.services.jiangsu_smart_event_notifications import push_view

    state = await service.alarm_push_state()

    def text_of(message_id: str) -> str | None:
        record = wechat_push_queue.find_message(message_id)
        return record.get("text") if isinstance(record, dict) else None

    event.update(await asyncio.to_thread(
        push_view, event, state, wechat_push_queue.message_status, text_of))


async def _attach_app_fault_order_views(event: dict[str, Any]) -> None:
    """给每张关联故障单挂上回查落盘的完整视图（左栏完整展示用），只读。

    视图按单落文件、不进事件行；附件只带元数据，文件经附件接口取。没有视图的单
    ``view`` 为 None，前端退回摘要。
    """
    def view_of(code: str) -> dict[str, Any] | None:
        return public_view(load_view(code))

    for code, link in (event.get("app_fault_orders") or {}).items():
        if isinstance(link, dict):
            link["view"] = await asyncio.to_thread(view_of, code)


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


# 质控详情读本地 ODS 三张同步表（状态/日志/曲线），一次点击的总时限
QC_DETAIL_TIMEOUT = 20.0


def _qc_history_rows(event: dict[str, Any] | None) -> list[dict[str, Any]]:
    """证据包里的质控记录行（``sources.qc_history.data``，建包时只留了严重告警类型的摘要）。"""
    event = event if isinstance(event, dict) else {}
    package = event.get("evidence_package")
    sources = package.get("sources") if isinstance(package, dict) else None
    source = sources.get("qc_history") if isinstance(sources, dict) else None
    rows = source.get("data") if isinstance(source, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _qc_history_row(event: dict[str, Any] | None, r_id: str) -> dict[str, Any] | None:
    """按 rId 在本事件证据包的质控记录里找任务：只认证据里出现过的任务，别处的任务一律视为没有。"""
    key = str(r_id or "").strip()
    if not key or len(key) > 64:
        return None
    return next(
        (row for row in _qc_history_rows(event) if str(row.get("rId") or "").strip() == key), None
    )


def _qc_number(value: Any) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _qc_summary_detail(row: dict[str, Any], r_id: str, r_start: str) -> dict[str, Any]:
    """本地详情还没同步到时的任务概要：面板头部用证据行里已有的字段，步骤、结果项、日志、曲线留空。

    字段口径同对话侧 ``qc_task_detail``（证据行的 inac 即状态载荷的 Inaccuracy，都是小数）。
    """
    def text(value: Any) -> str:
        return str(value or "").strip()

    return {
        "task": {
            "r_id": r_id,
            "r_start": r_start,
            "station_code": text(row.get("stationCode")),
            "unique_code": text(row.get("uniqueCode")),
            "station_name": text(row.get("stationName")),
            "poll": text(row.get("poll")),
            "qc_type": text(row.get("qcType")),
            "task_status": _qc_number(row.get("tStatus")),
            "task_status_label": text(row.get("tStatusStr")),
            "qc_result": text(row.get("qcResult")),
            "relevant_value": _qc_number(row.get("rValue")),
            "inaccuracy": _qc_number(row.get("inac")),
            "start_time": text(row.get("rStartStr") or row.get("rStart")),
            "end_time": text(row.get("endTimeStr") or row.get("endTime")),
            "zero_air_flow": None,
            "std_air_flow": None,
            "task_type_name": text(row.get("qcType")),
        },
        "steps": [],
        "result_values": [],
        "data_values": [],
        "run_logs": [],
        "curve": [],
        "updated_at": None,
    }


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
        service = JiangsuSmartEventService()
        result = await service.list_events(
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
        if result.get("events"):
            notes = (await service.alarm_push_state()).get("alarm_notifications") or {}
            for event in result["events"]:
                ids = {str(tag["tag_id"]) for tag in event.get("clue_tags") or [] if tag.get("tag_id")}
                event["maintenance_count"] = sum(
                    (entry.get("status") or entry.get("reason")) == "maintenance"
                    for key in ids if isinstance(entry := notes.get(key), dict)
                )
        return result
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
    # 仅三类可派单事件给出平台类型和派单入口，其余事件类型不生成待派发工单。
    order_type = (
        str(event.get("platform_order_type") or "").strip()
        or dispatch_order_type_for_event(event)
        or ""
    )
    event["platform_order_type"] = order_type or None
    event["platform_order_type_label"] = platform_order_type_label(order_type) if order_type else ""
    event["closure_blocker"] = closure_blocker(event)
    event["round_changes"] = changes(event)
    event["dispatch_allowed"] = (
        dispatch_order_type_for_event(event) is not None and dispatch_available(event) and not active_fault_orders(event))
    return await asyncio.to_thread(
        _json, {"event": event, "platform_order_types": platform_order_type_catalog()}
    )


@router.get("/{event_id}/workbench")
async def get_smart_event_workbench(
    event_id: str,
    user: CurrentUser = Depends(require_current_user),
) -> Response:
    """智能事件工作台详情：事件、当前审核记录与派单预填一次给齐。

    审核记录只带当前版本（``history`` 逐版带全量提交，不进工作台详情）。关联故障单带
    回查落盘的完整视图（``app_fault_orders[*].view``）。
    """
    service = JiangsuSmartEventService()
    event = await service.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="smart_event_not_found")
    await _attach_alarm_pushes(service, event)
    await _attach_app_fault_order_views(event)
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
            suggested_assignee=await suggested_assignee_for(event.get("site_id")),
        )
    )
    return await asyncio.to_thread(
        _json, {"event": event, "review": review, "platform_order_types": platform_order_type_catalog()}
    )


@router.get("/{event_id}/app-fault-orders/{code}/attachments/{index}")
async def get_smart_event_app_fault_order_attachment(
    event_id: str,
    code: str,
    index: int,
    user: CurrentUser = Depends(require_current_user),
) -> FileResponse:
    """关联故障单的附件文件（源平台原图），与工单审核附件同一落盘目录；只读。

    只认本事件关联的单，文件必须在该单的附件目录内；前端以 blob 方式渲染图片。
    """
    service = JiangsuSmartEventService()
    store = await service.aload_store(event_ids={event_id})
    event = service._stored_event(store, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="smart_event_not_found")
    if not isinstance((event.get("app_fault_orders") or {}).get(code), dict):
        raise HTTPException(status_code=404, detail="app_fault_order_not_found")
    if index < 0:
        raise HTTPException(status_code=404, detail="attachment_not_found")
    path, item = await asyncio.to_thread(attachment_file, code, index)
    if path is None:
        raise HTTPException(
            status_code=404, detail="attachment_not_available" if item else "attachment_not_found")
    return FileResponse(
        path,
        media_type=str(item.get("content_type") or "application/octet-stream"),
        filename=str(item.get("fileName") or path.name),
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/{event_id}/qc-tasks/{r_id}")
async def get_smart_event_qc_task_detail(
    event_id: str,
    r_id: str,
    user: CurrentUser = Depends(require_current_user),
) -> Response:
    """时间线质控节点的「查看质控详情」：按需读该任务的执行步骤、结果项、日志与曲线；只读。

    只认本事件证据包里出现过的质控任务（智能事件建包时只存质控摘要，详情不进包）。
    详情读本地 ODS 同步表、不打平台；状态/日志/曲线三张表按日同步，当天的新任务可能
    还没同步到，这时回 ``pending_sync`` 加证据行里已有的任务概要，由前端照常渲染并说明原因。
    """
    from app.tools.jiangsu import fault_diagnosis as qc_tools

    service = JiangsuSmartEventService()
    event = await service.get_event(event_id)
    if event is None:
        raise HTTPException(
            status_code=404, detail={"code": "smart_event_not_found", "message": "智能事件不存在"}
        )
    row = _qc_history_row(event, r_id)
    if row is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "qc_task_not_in_event", "message": "该质控任务不在本事件的证据里"},
        )
    task_id = str(row.get("rId")).strip()
    r_start = str(row.get("rStart") or "").strip()
    try:
        status, detail, log_rows, curve_rows = await asyncio.wait_for(
            qc_tools._load_qc_task_bundle(task_id, r_start), timeout=QC_DETAIL_TIMEOUT
        )
    except ValueError as exc:
        if "DATABASE_URL" in str(exc):
            raise _qc_detail_unavailable(event_id, task_id, exc) from exc
        return await asyncio.to_thread(
            _json,
            {
                "status": "pending_sync",
                "detail": _qc_summary_detail(row, task_id, r_start),
                "message": "质控执行详情（步骤、日志、曲线）本地每天同步一次，这条任务还没同步到，稍后再查。",
            },
        )
    except Exception as exc:  # noqa: BLE001 — 库连不上、超时等都按「暂时不可用」回，不让一次点击变成 500
        raise _qc_detail_unavailable(event_id, task_id, exc) from exc
    visual = qc_tools._qc_task_detail_visual(
        r_id=task_id,
        r_start=r_start,
        status=status,
        detail=detail,
        run_logs=qc_tools._compact_qc_run_logs(log_rows),
        curve=qc_tools._compact_qc_curve(curve_rows),
    )
    return await asyncio.to_thread(
        _json, {"status": "success", "detail": visual["data"]["qc_task_detail"], "message": None}
    )


def _qc_detail_unavailable(event_id: str, r_id: str, exc: BaseException) -> HTTPException:
    logger.warning(
        "smart_event_qc_detail_unavailable", event_id=event_id, r_id=r_id, error=type(exc).__name__
    )
    return HTTPException(
        status_code=503,
        detail={"code": "qc_detail_unavailable", "message": "质控详情暂时无法读取，请稍后重试。"},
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


@router.post("/{event_id}/dispatch-order")
async def dispatch_smart_event_order(
    event_id: str,
    request: SmartEventDispatchOrderRequest,
    user: CurrentUser = Depends(require_current_user),
) -> dict:
    """提交派单处置：事件状态更新为“待反馈”，并同步在运维平台创建真实工单。

    本地派单先行落盘；平台创建失败不回滚本地派单，结果（含重试线索）写入
    operation_records。``platform_order_code`` 供状态回流抓取器轮询闭环。
    """
    service = JiangsuSmartEventService()
    # 处置人员未填或仍是占位词时，按站点历史工单节点处理人补一个「建议责任人」。
    if not str(request.assignee or "").strip() or str(request.assignee).strip() == DEFAULT_ASSIGNEE:
        preview = None
        try:
            preview = await service.get_event(event_id)
        except Exception:  # 事件读取失败按原路径继续（dispatch_order 给出 404）
            preview = None
        suggested = await suggested_assignee_for((preview or {}).get("site_id"))
        if suggested:
            request = request.model_copy(update={"assignee": suggested})
    try:
        event = await asyncio.to_thread(
            service.dispatch_order, event_id,
            title=request.title,
            order_type=request.order_type,
            urgency_type=request.urgency_type,
            issued_types=request.issued_types,
            assignee=request.assignee,
            description=request.description,
            actor={"user_id": user.id, "username": user.username},
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="smart_event_not_found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    actor = {"user_id": user.id, "username": user.username}
    platform_result: dict[str, Any] | None = None
    try:
        from app.tools.jiangsu.platform_workflow import create_smart_event_dispatch_order

        platform_result = await create_smart_event_dispatch_order(
            event_id=event_id,
            site_id=str(event.get("site_id") or ""),
            site_name=str(event.get("site_name") or ""),
            title=request.title,
            description=request.description or "",
            urgency_type=request.urgency_type or "Middle",
            issued_types=request.issued_types,
            order_type=str(event.get("platform_order_type") or ""),
            event_start_time=str(
                event.get("event_start_time") or event.get("latest_occurrence_time") or ""
            ),
            clue_json=build_clue_json(event),
        )
    except Exception as exc:
        logger.warning("smart_event_platform_dispatch_failed", event_id=event_id, error=str(exc))
        platform_result = {"status": "failed", "detail": "平台返回异常，待核对是否建单"}
    event = await asyncio.to_thread(service.record_platform_dispatch, event_id, platform_result, actor=actor)
    if event.get("dispatch_state") in {"failed", "unknown"}:
        return {"event": event, "dispatch_state": event["dispatch_state"],
                "wechat_push": {"status": "skipped", "reason": "platform_unconfirmed"}}
    # 派单落盘后推送运维单位微信群：入队失败/解析不到不影响派单结果，
    # 推送状态以 wechat_push 字段增量返回（业务回执证据）。
    wechat_push = await _enqueue_dispatch_wechat_push(
        event_id=event_id,
        event=event,
        request=request,
        platform_result=platform_result,
    )
    return {"event": event, "wechat_push": wechat_push}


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

"""故障工单审核工作台 API：证据包读取与按版本提交人工反馈。

证据数据按来源拆分存储（见 services/jiangsu_work_order_review），
前端工单审核 tab 从这里读取索引与分文件，避免一次性拉取大 JSON。
"""
from __future__ import annotations

import asyncio
import json
import mimetypes
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from structlog import get_logger

from app.auth.dependencies import require_admin_user, require_current_user
from app.auth.models import CurrentUser
from app.services.jiangsu_work_order_review import get_order_source
from app.services.jiangsu_work_order_review_workbench import (
    ReviewConflict,
    list_workbench_orders,
    submit_feedback,
    workbench_order,
)
from app.tools.jiangsu.security_alarm_source import JiangsuSecurityAlarmSource
from app.utils.path_config import get_data_registry, is_path_within, resolve_agent_path

router = APIRouter(prefix="/api/jiangsu/work-order-reviews", tags=["jiangsu-work-order-reviews"])
logger = get_logger(__name__)


def _json(payload: Any) -> Response:
    """证据接口的响应体可达 MB 级（质控分文件单个 1~2MB），在接口线程里直接序列化。

    返回 dict 时 FastAPI 会在事件循环上做 jsonable_encoder（1MB 约 100ms），打开一张
    工单的并发证据源请求依次占住循环，同进程其他请求跟着排队。证据数据读自 JSON
    文件、都是 JSON 原生类型，序列化口径与默认 JSONResponse 一致。
    """
    return Response(
        json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
        media_type="application/json",
    )


def _order_or_404(code: str) -> dict:
    try:
        return workbench_order(code)
    except KeyError:
        raise HTTPException(404, "work_order_review_not_found") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("")
def index(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
          status: str | None = None, keyword: str | None = None,
          start_date: str | None = None, end_date: str | None = None,
          user: CurrentUser = Depends(require_current_user)):
    return _json(list_workbench_orders(limit=limit, offset=offset, status=status, keyword=keyword,
                                      start_date=start_date, end_date=end_date))


@router.get("/{code}")
def detail(code: str, user: CurrentUser = Depends(require_current_user)):
    return _json(_order_or_404(code))


@router.get("/{code}/sources/{name}")
def source(code: str, name: str, user: CurrentUser = Depends(require_current_user)):
    try:
        return _json(get_order_source(code, name))
    except KeyError:
        raise HTTPException(404, "source_not_found") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/{code}/attachments/{index}")
def attachment(code: str, index: int, user: CurrentUser = Depends(require_current_user)):
    """按序号返回工单附件文件（源平台原图），前端以 blob 方式渲染图片。"""
    try:
        payload = get_order_source(code, "work_order")
    except KeyError:
        raise HTTPException(404, "work_order_review_not_found") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    attachments = (payload.get("data") or {}).get("attachments") or []
    if index < 0 or index >= len(attachments):
        raise HTTPException(404, "attachment_not_found")
    item = attachments[index]
    if not isinstance(item, dict) or item.get("download_status") != "success":
        raise HTTPException(404, "attachment_not_available")
    path = resolve_agent_path(item.get("local_path"))
    if not is_path_within(path, [get_data_registry()]) or not path.is_file():
        raise HTTPException(404, "attachment_not_found")
    return FileResponse(
        path,
        media_type=str(item.get("content_type") or "application/octet-stream"),
        filename=str(item.get("fileName") or path.name),
        headers={"X-Content-Type-Options": "nosniff"},
    )


def _video_rows_from_source(payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    data = (payload or {}).get("data")
    return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []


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


def _registry_image_file(value: Any) -> Path | None:
    path = resolve_agent_path(str(value))
    if is_path_within(path, [get_data_registry()]) and path.is_file():
        return path
    return None


@router.get("/{code}/video-image")
async def video_image(
    code: str,
    index: int = Query(default=0, ge=0),
    alarm_id: str | None = Query(default=None, max_length=80),
    user: CurrentUser = Depends(require_current_user),
):
    """安防告警抓拍图片：优先读预缓存文件，否则按 alarm_id 从 VDO_Alarm 现取。"""
    try:
        payload = await asyncio.to_thread(get_order_source, code, "video")
    except (KeyError, ValueError):
        raise HTTPException(404, "video_image_not_found") from None
    rows = _video_rows_from_source(payload)
    row = _pick_video_image_row(rows, index=index, alarm_id=alarm_id)
    if row is None:
        raise HTTPException(404, "video_image_not_found")
    path_value = row.get("image_path")
    if path_value:
        path = await asyncio.to_thread(_registry_image_file, path_value)
        if path is not None:
            return _image_response(path)
    alarm_key = row.get("alarm_id") if row.get("alarm_id") is not None else row.get("id")
    if alarm_key in (None, "") or row.get("image_available") is not True:
        raise HTTPException(404, "video_image_not_found")
    try:
        path = await JiangsuSecurityAlarmSource().ensure_image(int(alarm_key))
    except Exception as exc:  # noqa: BLE001 - image absence is a normal 404
        logger.warning(
            "work_order_video_image_unavailable",
            work_order_code=code,
            alarm_id=str(alarm_key),
            error=str(exc)[:200],
        )
        raise HTTPException(404, "video_image_not_found") from exc
    if await asyncio.to_thread(_registry_image_file, path) is None:
        raise HTTPException(404, "video_image_not_found")
    return _image_response(path)


class WorkOrderReviewFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    review_id: str = Field(pattern=r"^review_[0-9a-f]{32}$")
    version: int = Field(ge=1)
    verdict: Literal["pass", "fail"]
    reason: str = Field(default="", max_length=4000)

    @model_validator(mode="after")
    def require_failure_reason(self):
        if self.verdict == "fail" and not self.reason:
            raise ValueError("不通过时必须填写原因")
        return self


@router.post("/{code}/feedback")
def feedback(code: str, payload: WorkOrderReviewFeedbackRequest,
             user: CurrentUser = Depends(require_admin_user)):
    try:
        entry = submit_feedback(
            code, **payload.model_dump(), actor={"user_id": user.id, "username": user.username},
        )
    except KeyError:
        raise HTTPException(404, "work_order_review_not_found") from None
    except ReviewConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"entry": entry}

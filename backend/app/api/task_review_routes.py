"""Authenticated, task-independent human-review endpoints."""
import json

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse, Response
from starlette.concurrency import run_in_threadpool

from app.auth.dependencies import require_current_user
from app.auth.models import CurrentUser
from app.services.task_review import (
    HumanDecision,
    decide_review,
    list_reviews_payload,
    load_review,
    resolve_review_conversation_session_id,
)
from app.utils.path_config import get_data_registry, is_path_within, resolve_agent_path

router = APIRouter(prefix="/api/task-reviews", tags=["task-reviews"])

# 任务调度中心列表列绑定 subject_id/decision/review_basis/data_impact，
# 缺了会显示成"—"或误报"无数据影响"；checks/sections/evidence 等大字段仍留详情接口。
LIST_FIELDS = ("review_id", "task_id", "task_name", "execution_id", "category", "title", "summary",
               "status", "updated_at", "version", "subject_id", "decision", "review_basis", "data_impact")


def _json(payload) -> Response:
    """列表一次返回上千条、响应体过 MB：在接口线程里直接序列化。

    返回 dict 时 FastAPI 会在事件循环上做 jsonable_encoder，这百余毫秒里同进程的
    其他请求都在排队。记录字段都是 JSON 原生类型，口径与默认 JSONResponse 一致。
    """
    return Response(
        json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
        media_type="application/json",
    )


def get_record(review_id):
    try:
        record = load_review(review_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if record is None:
        raise HTTPException(404, "review_not_found")
    return record


@router.get("")
def index(pending_only: bool = True, category: str | None = None,
          limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
          user: CurrentUser = Depends(require_current_user)):
    # 查询只投影列表用到的列：history/submission 等大 JSON 列不拉回来（全量约几十 MB）。
    payload = list_reviews_payload(pending_only=pending_only, category=category, limit=limit, offset=offset,
                                   columns=LIST_FIELDS)
    return _json({"reviews": payload["records"],
                  "total": payload["total"], "categories": payload["categories"]})


@router.get("/{review_id}")
async def detail(review_id: str, user: CurrentUser = Depends(require_current_user)):
    record = await run_in_threadpool(get_record, review_id)
    from app.conversations.dependencies import get_conversation_catalog

    session_id = await resolve_review_conversation_session_id(record)
    if session_id:
        try:
            await get_conversation_catalog().require_read(session_id, user)
        except HTTPException as exc:
            if exc.status_code != status.HTTP_404_NOT_FOUND:
                raise
            session_id = None
    return {"review": {**record, "conversation_session_id": session_id}}


@router.post("/{review_id}/decision")
def decide(review_id: str, request: HumanDecision, user: CurrentUser = Depends(require_current_user)):
    record = get_record(review_id)
    from config.settings import settings

    if settings.project_id == "jiangsu-ops":
        from app.services.jiangsu_work_order_review_workbench import is_fault_work_order_record

        if is_fault_work_order_record(record):
            raise HTTPException(409, "请在故障工单审核工作台反馈研判结果")
    try:
        return {"review": decide_review(review_id, request.model_dump(mode="json"),
                                        {"user_id": user.id, "username": user.username})}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/{review_id}/evidence/{index}")
def evidence(review_id: str, index: int, user: CurrentUser = Depends(require_current_user)):
    record = get_record(review_id)
    if index < 0 or index >= len(record["evidence"]):
        raise HTTPException(404, "evidence_not_found")
    path = resolve_agent_path(record["evidence"][index]["path"])
    if not is_path_within(path, [get_data_registry()]) or not path.is_file():
        raise HTTPException(404, "evidence_not_found")
    return FileResponse(path, filename=path.name, headers={"X-Content-Type-Options": "nosniff"})

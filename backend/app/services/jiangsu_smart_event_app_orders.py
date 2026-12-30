"""只读关联同站当日及次日的运维故障单，和智能事件主动派发的工单分开。

关联本身不写业务状态。故障处理节点提交了现场处理表单，才把它记成事件的现场反馈
（案例的现场结论，并排一轮增量研判）；工单作废则让已记的结论失效。

回查时按故障审核页同一路径再取一份完整详单（处置过程、故障设备、附件），按单落成
视图文件供工作台左栏完整展示；视图不进事件行。
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import structlog

from app.services.jiangsu_smart_event_automation import parse_time
from app.services.jiangsu_smart_event_closure import (
    APPROVED, MATCHED, REJECTED, approval, associated, device_fields, device_match, parse_flag,
)
from app.utils.path_config import get_data_registry, is_path_within, resolve_agent_path

logger = structlog.get_logger(__name__)

# 与工单审核面板 STEP_PROCESS_TYPE_LABELS 同源：故障处理节点的处理方式。
PROCESS_TYPE_LABELS = {1: "现场维修", 2: "返厂维修", 3: "换回原机", 4: "其他"}
# 现场处理表单回流后，事件操作记录 event_feedback 的 details.source 与展示名。
FORM_SOURCE = "app_fault_order"
FORM_LABEL = "故障工单处理反馈"
# 在办单的回查间隔：填报后最多这么久进入左栏完整视图并触发增量研判。
# 已完成/已作废的单仍按天复查（见 refresh）。
APP_ORDER_REFRESH_INTERVAL = timedelta(minutes=10)
# 单轮远端请求预算（秒），为下一分钟的告警扫描留出时间。
DETAIL_BUDGET = 20
VIEW_BUDGET = 20
# 完整视图的落盘目录（DATA_REGISTRY_DIR 下），一单一个文件。
VIEW_DIR_NAME = "jiangsu_smart_event_app_orders"
# 只留在服务端的附件字段：本机路径与平台文件路径不出接口，文件只经附件接口取。
_ATTACHMENT_SERVER_KEYS = ("local_path", "filePath")
_ATTACHMENT_DOWNLOADED_KEYS = ("download_status", "local_path", "content_type", "size_bytes", "sha256")
# 关联字段里不属于「工单本身」的内部状态，不进视图的 order。
_LINK_INTERNAL_KEYS = frozenset({"forms", "error", "view_error", "view_at", "checked_at", "closed_at", "match"})
_FINISHED_STATES = ("Finish", "Invalid")


def _process_type_label(value):
    try:
        return PROCESS_TYPE_LABELS.get(int(value))
    except (TypeError, ValueError):
        return None


def is_fault_order(row) -> bool:
    """APP 故障单只做同站当日或次日关联，不挂合规线索标签。线索挂靠与评测投影共用这一条。"""
    return isinstance(row, dict) and row.get("orderType") == "Fault"


def active_fault_orders(event) -> dict[str, dict]:
    """未作废的关联故障单。

    有关联单时运维已经在处置，不再需要本系统派单：左栏收起待派发工单、队列不给派单
    入口、派单接口拒绝。工单作废后恢复；已派单的事件照旧展示派单信息。
    """
    return {
        code: order for code, order in (event.get("app_fault_orders") or {}).items()
        if isinstance(order, dict) and associated(order) and order.get("orderStatus") != "Invalid"
    }


def order_link(row, day):
    code = str(row.get("workingOrderCode") or "").strip()
    station = str(row.get("stationCodeStr") or row.get("stationCode") or "").strip()
    created = parse_time(row.get("createTime"))
    if (not is_fault_order(row) or not code or not station or not created
            or created.astimezone().date().isoformat() != day):
        return None
    return {key: row[key] for key in (
        "workingOrderCode", "uniqueCode", "orderTitle", "orderContent", "orderCreateType",
        "orderCreateTypeStr", "deviceId", "deviceInfo", "createTime", "orderStatus", "orderStatusStr"
    ) if key in row} | device_fields(row) | {"workingOrderCode": code, "stationCode": station, "match": "station_day"}


def workflow_rounds(detail):
    """流程定义可能只有当前一轮，历史以实际提交记录为准。"""
    rows = list(detail.get("details") or [])
    for step in (detail.get("workFlowInfo") or {}).get("stepList") or []:
        dto = step.get("orderDetailDto")
        if dto:
            rows.append({**dto, "processStep": step.get("formCode")})
    rounds = {}
    for row in rows:
        stage = {"FaultProcess": "process", "FaultReview": "review",
                 "FaultApprove": "approve"}.get(row.get("processStep"))
        at = row.get("processTimeStr") or row.get("processEdtTime")
        if not stage or not at or parse_flag(row.get("isSubmit")) is not True:
            continue
        key = (stage, parse_time(at) or str(at), row.get("processUserName"),
               row.get("submitRemark"), parse_flag(row.get("processStatus")))
        rounds.setdefault(key, dict(stage=stage, at=at, actor=row.get("processUserName"),
                                    note=row.get("submitRemark"), passed=parse_flag(row.get("processStatus"))))
    return list(rounds.values())


def closure_key(event):
    orders = active_fault_orders(event)
    if not orders or any(o.get("error") or o.get("orderStatus") != "Finish"
                         or o.get("approval") != APPROVED for o in orders.values()):
        return None
    return [[code, orders[code].get("form_version")] for code in sorted(orders)]


def submitted_forms(detail):
    """只读故障处理节点的正式提交，保留多轮处理，不把审核意见当现场反馈。"""
    result = []
    for step in (detail.get("workFlowInfo") or {}).get("stepList") or []:
        if step.get("formCode") != "FaultProcess":
            continue
        dto = step.get("orderDetailDto") or {}
        if parse_flag(dto.get("isSubmit")) is not True:
            continue
        fault = dto.get("faultDto") or {}
        process_type = dto.get("faultProcessType")
        result.append({
            "step": step.get("guid"), "remark": dto.get("submitRemark"),
            "operator": dto.get("processUserName"), "processed_at": dto.get("processTimeStr"),
            "process_type": process_type, "process_type_label": _process_type_label(process_type),
            "remote": fault.get("isRemote"),
            "change_time": fault.get("changeTime"), "change_device": fault.get("changeDeviceId"),
        })
    return result


def _text(value) -> str:
    return str(value or "").strip()


def _rounds(forms, *, with_time: bool = False) -> list[list[str]]:
    """各次已提交处理的结构化内容。

    有处理方式或处理说明才算现场结论，只有流程状态、远程或换机时间的不算。操作人与
    附件不进案例，也不进反馈正文。
    """
    rounds = []
    for form in forms or []:
        if not isinstance(form, dict) or not (form.get("process_type_label") or _text(form.get("remark"))):
            continue
        parts = []
        if with_time and _text(form.get("processed_at")):
            parts.append(f"处理时间：{_text(form.get('processed_at'))}")
        if form.get("process_type_label"):
            parts.append(f"处理方式：{form['process_type_label']}")
        if form.get("remote") in (1, True, "1", "true"):
            parts.append("远程处理：是")
        if _text(form.get("change_time")):
            parts.append(f"换机时间：{_text(form.get('change_time'))}")
        if _text(form.get("remark")):
            parts.append(f"处理说明：{_text(form.get('remark'))}")
        rounds.append(parts)
    return rounds


def _render(rounds: list[list[str]]) -> str:
    if len(rounds) == 1:
        return "；".join(rounds[0])
    return "。".join(f"第{index}次处理：{'；'.join(parts)}" for index, parts in enumerate(rounds, 1))


def form_conclusion(forms) -> str:
    """已提交的处理表单 → 案例的现场结论；没有处理方式也没有处理说明时为空串。"""
    rounds = _rounds(forms)
    return _render(rounds) if rounds else ""


def form_feedback(code: str, forms) -> str:
    """增量研判与处置记录看的反馈正文：比现场结论多带每次处理的时间。"""
    return "\n".join([f"故障工单 {code}（同站同设备的 APP 故障单，需判断是否同一故障）已提交现场处理表单。",
                      _render(_rounds(forms, with_time=True))])


async def read_detail(code):
    from app.tools.jiangsu.fault_diagnosis import _JiangsuAuthenticatedApi

    client = _JiangsuAuthenticatedApi(source="ops")
    response = await client.get("operation/FaultOrder/GetWorkingOrderInfo", [("workingOrderCode", code)])
    detail = response.get("result") or {}
    wo = detail.get("wo") or {}
    if wo.get("workingOrderCode") != code or wo.get("orderType") not in (None, "Fault"):
        raise ValueError("故障单编号或类型不匹配")
    if not isinstance((detail.get("workFlowInfo") or {}).get("stepList"), list):
        raise ValueError("缺少故障单流程")
    return detail


# ---- 完整视图：与故障审核页左栏同一份数据形态，按单落盘 ----

def _safe_view_name(code: str) -> str:
    return re.sub(r"[^0-9A-Za-z_-]+", "_", str(code or "")).strip("_") or "fault-order"


def view_path(code: str) -> Path:
    return (get_data_registry() / VIEW_DIR_NAME).resolve() / f"{_safe_view_name(code)}.json"


def load_view(code: str) -> dict | None:
    """上一次回查落盘的完整视图；没有或读不出返回 None（前端退回摘要）。"""
    try:
        value = json.loads(view_path(code).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict) or not isinstance(value.get("data"), dict):
        return None
    return value


def public_view(view: dict | None) -> dict | None:
    """接口用的视图：附件去掉本机路径与平台文件路径，文件只经附件接口取。"""
    if not view:
        return None
    data = dict(view["data"])
    data["attachments"] = [
        {key: item[key] for key in item if key not in _ATTACHMENT_SERVER_KEYS}
        for item in view["data"].get("attachments") or [] if isinstance(item, dict)
    ]
    return {"built_at": view.get("built_at"), "data": data}


def _write_view(code: str, view: dict) -> None:
    path = view_path(code)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(view, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _attachment_identity(attachment: dict) -> tuple[str, str, str]:
    return (str(attachment.get("id") or ""), str(attachment.get("filePath") or ""),
            str(attachment.get("fileName") or ""))


def _reuse_attachments(attachments: list[dict], previous: list[dict], output_dir: Path) -> int:
    """上一轮已下载且文件还在的附件直接沿用，其余留给本轮下载。返回沿用的个数。"""
    before = {
        _attachment_identity(item): item for item in previous
        if isinstance(item, dict) and item.get("download_status") == "success" and item.get("local_path")
    }
    reused = 0
    for attachment in attachments:
        old = before.get(_attachment_identity(attachment))
        if old is None:
            continue
        path = resolve_agent_path(old["local_path"])
        try:
            intact = path.is_file() and path.stat().st_size == old.get("size_bytes")
        except OSError:
            intact = False
        if not intact or not is_path_within(path, [output_dir]):
            continue
        attachment.update({key: old[key] for key in _ATTACHMENT_DOWNLOADED_KEYS if key in old})
        attachment.pop("download_error", None)
        reused += 1
    return reused


async def build_view(code: str, link: dict, *, now) -> tuple[dict, bool, str]:
    """按故障审核页同一路径取详单（清单定位 → 详单 → 附件）并落盘。

    返回 ``(视图, 内容是否较上一版变化, uniqueCode)``。取不到详单时抛异常，由调用方记
    ``view_error``，不影响处理表单的对账。数据形态与工单审核页 ``work_order`` 来源一致：
    ``order``（清单字段）+ ``wo/details/workFlowInfo/faultDevice/changeDevice/attachments``。
    附件落在与工单审核同一个目录，已下载且未变的不再下载。
    """
    from app.tools.jiangsu import fault_diagnosis

    unique_code = str(link.get("uniqueCode") or "").strip()
    if not unique_code:
        # 关联时没留下 uniqueCode 的老单：按单号回查一次清单，之后沿用。
        listed = await fault_diagnosis.JiangsuReviewEvidenceTool()._resolve_review_order(code)
        unique_code = str((listed or {}).get("uniqueCode") or "").strip()
        if not unique_code:
            raise ValueError("故障单缺少 uniqueCode")
    api = fault_diagnosis._JiangsuAuthenticatedApi(source="ops")
    payload = await api.get(fault_diagnosis.JiangsuFaultWorkOrdersTool._PATH, [
        ("uniqueCode", unique_code), ("take", "20"),
    ])
    items = payload.get("result") or []
    matches = [
        entry for entry in items if isinstance(entry, dict)
        and fault_diagnosis._detail_working_order_code(entry).casefold() == code.casefold()
    ] if isinstance(items, list) else []
    if not matches:
        raise ValueError("未取到故障单详单")
    detail, _projection = fault_diagnosis._compact_fault_order_detail(matches[0])
    previous = await asyncio.to_thread(load_view, code)
    attachments = detail.get("attachments") or []
    if attachments:
        output_dir = await asyncio.to_thread(fault_diagnosis._fault_attachment_output_dir, None, code)
        await asyncio.to_thread(_reuse_attachments, attachments,
                                (previous or {}).get("data", {}).get("attachments") or [], output_dir)
        pending = [item for item in attachments if item.get("download_status") != "success"]
        if pending:
            await fault_diagnosis._download_fault_order_attachments(
                api=api, attachments=pending, raw_resource_path=None, order_code=code,
                tool_name="jiangsu_smart_event_app_orders")
    order = {key: value for key, value in link.items() if key not in _LINK_INTERNAL_KEYS}
    order["uniqueCode"] = unique_code
    view = {"built_at": now.isoformat(), "data": {"order": order, **detail}}
    changed = not previous or previous["data"] != view["data"]
    if changed:
        await asyncio.to_thread(_write_view, code, view)
    return view, changed, unique_code


def attachment_file(code: str, index: int) -> tuple[Path | None, dict | None]:
    """视图里第 index 个附件的本机文件，供附件接口读取；不在本单附件目录内的不返回。"""
    view = load_view(code)
    attachments = ((view or {}).get("data") or {}).get("attachments") or []
    if not 0 <= index < len(attachments):
        return None, None
    item = attachments[index]
    if not isinstance(item, dict) or item.get("download_status") != "success" or not item.get("local_path"):
        return None, item
    path = resolve_agent_path(item["local_path"])
    from app.tools.jiangsu.fault_diagnosis import _fault_attachment_output_dir

    if not is_path_within(path, [_fault_attachment_output_dir(None, code)]) or not path.is_file():
        return None, item
    return path, item


def reconcile(service, event: dict, code: str) -> str | None:
    """把一张关联故障单的最新状态对到事件上，返回本次动作。

    ``form``：已提交的处理表单记成了现场反馈并排队增量研判；``voided``：工单作废，
    已记的现场结论失效；``None``：无需处理（已归档、尚无研判、有研判在执行、
    没有实质处置内容或结论未变）。这一轮由填报触发，不对应任何待推送告警，不发群消息。
    """
    from app.services.jiangsu_smart_event import _is_archived
    from app.services.jiangsu_smart_event_cases import platform_order_states

    if _is_archived(event):
        return None  # 已归档的事件不再接受回流，以归档时的有效结论为准
    link = (event.get("app_fault_orders") or {}).get(code) or {}
    invalid = link.get("orderStatus") == "Invalid"
    if invalid or link.get("match") != MATCHED or link.get("approval") == REJECTED or not form_conclusion(link.get("forms")):
        state = platform_order_states(event).get(code.casefold())
        if state and state["state"] == "finished":
            service.record_platform_order_sync(
                event["event_id"], work_order_code=code, order_status="Invalid" if invalid else "Doing",
                actor={"user_id": "system", "username": "app-orders"})
            return "voided"
        return None
    forms = link.get("forms") or []
    conclusion = form_conclusion(forms)
    if conclusion and service.record_fault_order_form(
            event["event_id"], work_order_code=code,
            feedback=form_feedback(code, forms), field_conclusion=conclusion)[1]:
        return "form"
    return None


async def bounded_fetch(keys, fetch, *, concurrency, budget):
    """限制同一批远端请求的总耗时，超时仅返回已完成的结果。"""
    pending = iter(keys)
    results = {}

    async def worker():
        for key in pending:
            try:
                results[key] = await fetch(key)
            except Exception as exc:
                results[key] = exc

    try:
        async with asyncio.timeout(budget):
            async with asyncio.TaskGroup() as group:
                for _ in range(min(concurrency, len(keys))):
                    group.create_task(worker())
    except TimeoutError:
        pass
    return results


async def refresh(service, now, *, limit=30):
    """每轮 tick 按工单号更新，跨日跟进。在办单按 APP_ORDER_REFRESH_INTERVAL、已完成或
    作废的单按天复查；未完成或查询失败的单据优先于定期复查。

    回填后逐个事件对账现场处理表单：每次都对，不只在表单变化时对——表单可能先于
    首次研判、或在上一轮研判执行期间到达，那时不记，等事件具备条件后的下一次回查补上。
    同一轮顺带刷新左栏用的完整视图：视图取不到只记 ``view_error``，不影响表单对账。
    """
    from app.services.jiangsu_smart_event_cases import effective_field_conclusion

    snapshot = await service.aload_store()
    links: dict[str, dict] = {}
    due = {}
    for event in snapshot.get("events", []):
        tracking = parse_time(event.get("tracking_since"))
        if event.get("tracking_result") or (tracking and now >= tracking + timedelta(days=7)):
            continue
        for code, order in (event.get("app_fault_orders") or {}).items():
            links.setdefault(code, order)
            last = parse_time(order.get("checked_at"))
            finished = order.get("orderStatus") in _FINISHED_STATES
            interval = timedelta(hours=1) if finished else APP_ORDER_REFRESH_INTERVAL
            # 完整视图上线前关联的单还没尝试过取视图：不等到下一个间隔，下一轮就补上，
            # 否则已完结的单要等到下一次按天复查才有完整内容。取过（成功或失败）之后按常规间隔。
            unviewed = (not order.get("view_at") and not order.get("view_error")) or order.get("view_error") == "Deferred"
            closed = parse_time(order.get("closed_at"))
            settled = finished and last and not order.get("error") and (
                order.get("orderStatus") == "Invalid" or order.get("approval") == APPROVED)
            if settled and closed and now - closed > timedelta(days=7):
                continue
            if last and not unviewed and now - last < interval:
                continue
            if settled and closed and not unviewed and now - last < timedelta(days=1):
                continue
            due.setdefault(code, []).append((event["event_id"], last))

    async def update(code):
        detail = await asyncio.wait_for(read_detail(code), timeout=12)
        wo = detail["wo"]
        patch = {"rounds": workflow_rounds(detail), "forms": submitted_forms(detail), "error": None, "approval": approval(detail),
                 **device_fields(wo)}
        for key in ("orderStatus", "orderStatusStr"):
            if wo.get(key):
                patch[key] = wo[key]
        if str(wo.get("createUserName") or "").strip():
            patch["creator"] = str(wo["createUserName"]).strip()
        if wo.get("orderStatus") and not wo.get("orderStatusStr"):
            patch["orderStatusStr"] = {"Finish": "已完成", "Invalid": "已作废", "Doing": "处理中",
                                      "Wait": "待处理"}.get(wo["orderStatus"], wo["orderStatus"])
        return patch

    codes = sorted(due, key=lambda c: min(t.timestamp() if t else 0 for _, t in due[c]))[:limit]
    # 表单优先。仅并发取数，事件写入仍串行，避免同一事件的多张单覆盖彼此。
    patches = await bounded_fetch(codes, update, concurrency=4, budget=DETAIL_BUDGET)
    ready = [code for code in codes if code in patches and not isinstance(patches[code], Exception)]

    # 优先补上轮排队未取的视图，避免队首慢单长期占用所有名额。
    ready.sort(key=lambda code: links[code].get("view_error") != "Deferred")
    started = set()

    async def fetch_view(code):
        started.add(code)
        return await build_view(code, {**links[code], **patches[code]}, now=now)

    views = await bounded_fetch(ready, fetch_view, concurrency=2, budget=VIEW_BUDGET)
    failed = view_failed = 0
    recorded = voided = 0
    for code in codes:
        if code not in patches:
            continue  # 未完成的查询不推进 checked_at，下轮优先回查。
        patch = patches[code]
        view_changed = False
        if isinstance(patch, Exception):
            patch = {"error": type(patch).__name__}
        elif code not in views:
            patch["view_error"] = "TimeoutError" if code in started else "Deferred"
        elif isinstance(views[code], Exception):
            patch["view_error"] = type(views[code]).__name__
        else:
            view, view_changed, unique_code = views[code]
            patch.update(view_at=view["built_at"], view_error=None)
            if not links[code].get("uniqueCode"):
                patch["uniqueCode"] = unique_code
        failed += int(bool(patch["error"]))
        view_failed += int(bool(patch.get("view_error")))
        store = await service.aload_store(event_ids={eid for eid, _ in due[code]})
        # 视图每次回查都会重新打时间戳，不算内容变化：只有表单、状态或视图内容变了才更新事件时间。
        compared = {key: value for key, value in patch.items() if key != "view_at"}
        linked = []
        for event in store.get("events", []):
            link = (event.get("app_fault_orders") or {}).get(code)
            if link is None:
                continue
            previous_key = closure_key(event)
            previous = {key: link.get(key) for key in compared}
            match = device_match(event, {**link, **patch})
            relation_changed = match != link.get("match") or (
                "forms" in patch and form_conclusion(patch["forms"]) != form_conclusion(link.get("forms")))
            if patch.get("approval") == REJECTED or patch.get("orderStatus") == "Invalid":
                link.pop("fault_relation", None)
            if relation_changed:
                link.pop("fault_relation", None)
                link["form_version"] = uuid4().hex
            link["match"] = match
            link.update(patch, checked_at=now.isoformat())
            # 全部通过后补取一次最新监测数据，复用现有证据就绪检查。
            new_key = closure_key(event)
            if event.get("tracking_since") and new_key and previous_key != new_key:
                event.pop("evidence_fingerprint", None)
                event.pop("evidence_checked_at", None)
            if link.get("orderStatus") in _FINISHED_STATES:
                link.setdefault("closed_at", now.isoformat())
            else:
                link.pop("closed_at", None)
            if previous != compared or view_changed or relation_changed:
                event["updated_at"] = now.isoformat()
            event["has_field_result"] = bool(effective_field_conclusion(event)[0])
            linked.append(event)
        if store.get("events"):
            await service.asave_store(store)
        if patch["error"]:
            continue
        for event in linked:
            # 服务层的记录要读写事件库，放到线程里，不占 worker 事件循环。
            action = await asyncio.to_thread(reconcile, service, event, code)
            recorded += action == "form"
            voided += action == "voided"
    if recorded or voided:
        logger.info("smart_event_app_order_feedback", form_feedback=recorded, voided=voided)
    return {"checked": len(patches), "failed": failed, "remaining": len(due) - len(patches),
            "form_feedback": recorded, "voided": voided, "view_failed": view_failed}

"""只读关联同站同建单日的运维故障单，和智能事件主动派发的工单分开。"""
from __future__ import annotations

import asyncio
from datetime import timedelta

from app.services.jiangsu_smart_event_automation import parse_time

# 与工单审核面板 STEP_PROCESS_TYPE_LABELS 同源：故障处理节点的处理方式。
PROCESS_TYPE_LABELS = {1: "现场维修", 2: "返厂维修", 3: "换回原机", 4: "其他"}


def _process_type_label(value):
    try:
        return PROCESS_TYPE_LABELS.get(int(value))
    except (TypeError, ValueError):
        return None


def is_fault_order(row) -> bool:
    """APP 故障单只做同站同日关联，不挂合规线索标签。线索挂靠与评测投影共用这一条。"""
    return isinstance(row, dict) and row.get("orderType") == "Fault"


def order_link(row, day):
    code = str(row.get("workingOrderCode") or "").strip()
    station = str(row.get("stationCodeStr") or row.get("stationCode") or "").strip()
    created = parse_time(row.get("createTime"))
    if (not is_fault_order(row) or not code or not station or not created
            or created.astimezone().date().isoformat() != day):
        return None
    return {key: row[key] for key in (
        "workingOrderCode", "orderTitle", "orderContent", "orderCreateType", "orderCreateTypeStr",
        "deviceId", "deviceInfo", "createTime", "orderStatus", "orderStatusStr"
    ) if key in row} | {"workingOrderCode": code, "stationCode": station, "match": "station_day"}


def submitted_forms(detail):
    """只读故障处理节点的正式提交，保留多轮处理，不把审核意见当现场反馈。"""
    result = []
    for step in (detail.get("workFlowInfo") or {}).get("stepList") or []:
        if step.get("formCode") != "FaultProcess":
            continue
        dto = step.get("orderDetailDto") or {}
        if dto.get("isSubmit") not in (True, 1, "1", "true"):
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


async def refresh(service, now, *, limit=30):
    """每轮扫描后按工单号更新，跨日跟进。未完成或查询失败的单据优先于定期复查。"""
    snapshot = await service.aload_store()
    due = {}
    for event in snapshot.get("events", []):
        for code, order in (event.get("app_fault_orders") or {}).items():
            last = parse_time(order.get("checked_at"))
            if last and now - last < timedelta(hours=1):
                continue
            if order.get("orderStatus") in ("Finish", "Invalid") and last and not order.get("error"):
                finished = parse_time(order.get("closed_at"))
                if finished and (now - finished > timedelta(days=7) or now - last < timedelta(days=1)):
                    continue
            due.setdefault(code, []).append((event["event_id"], last))

    async def update(code):
        try:
            detail = await asyncio.wait_for(read_detail(code), timeout=30)
            wo = detail["wo"]
            patch = {"forms": submitted_forms(detail), "error": None}
            for key in ("orderStatus", "orderStatusStr"):
                if wo.get(key):
                    patch[key] = wo[key]
            if str(wo.get("createUserName") or "").strip():
                patch["creator"] = str(wo["createUserName"]).strip()
            if wo.get("orderStatus") and not wo.get("orderStatusStr"):
                patch["orderStatusStr"] = {"Finish": "已完成", "Invalid": "已作废", "Doing": "处理中",
                                          "Wait": "待处理"}.get(wo["orderStatus"], wo["orderStatus"])
            return patch
        except Exception as exc:
            return {"error": type(exc).__name__}

    codes = sorted(due, key=lambda c: min(t.timestamp() if t else 0 for _, t in due[c]))[:limit]
    failed = 0
    for code in codes:
        patch = await update(code)
        failed += int(bool(patch["error"]))
        store = await service.aload_store(event_ids={eid for eid, _ in due[code]})
        for event in store.get("events", []):
            link = (event.get("app_fault_orders") or {}).get(code)
            if link is None:
                continue
            previous = {k: link.get(k) for k in patch}
            link.update(patch, checked_at=now.isoformat())
            if link.get("orderStatus") in ("Finish", "Invalid"):
                link.setdefault("closed_at", now.isoformat())
            else:
                link.pop("closed_at", None)
            if previous != patch:
                event["updated_at"] = now.isoformat()
        if store.get("events"):
            await service.asave_store(store)
    return {"checked": len(codes), "failed": failed, "remaining": len(due) - len(codes)}

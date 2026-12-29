"""智能事件的设备关联、平台回执与结案条件。全程只读，无平台调用。"""
from __future__ import annotations

DEVICE_KEYS = ("deviceId", "deviceCode", "deviceName")
MATCHED = "station_day_device"
APPROVED = "省中心审核通过"
PENDING = "待省中心审核"
UNKNOWN = "审核结果待核实"
REJECTED = "省中心已退回"


def device_fields(row):
    result = {}
    for key in DEVICE_KEYS:
        value = row.get(key) or row.get(key[0].upper() + key[1:])
        if isinstance(value, (int, str)) and str(value).strip().lower() not in {"", "0", "-", "null", "未知"}:
            result[key] = str(value).strip()
    return result


def device_match(event, order):
    """只比较同类字段；同一对设备的 ID 冲突不能被同名覆盖。"""
    target = device_fields(order)
    unknown = False
    known = False
    devices = [event, *(event.get("clue_tags") or [])]
    for item in devices:
        if not isinstance(item, dict):
            continue
        source = device_fields(item)
        if not source:
            continue
        known = True
        key = next((k for k in DEVICE_KEYS if k in source and k in target), None)
        if not key:
            unknown = True
        elif source[key].casefold() == target[key].casefold():
            return MATCHED
    return "device_unknown" if unknown or not known else "device_mismatch"


def associated(order):
    return order.get("match") == MATCHED and order.get("fault_relation") != "不同故障"


def parse_flag(x):
    if isinstance(x, bool):
        return x
    if type(x) is int and x in (0, 1):
        return bool(x)
    if isinstance(x, str):
        s = x.strip().lower()
        if s in ("true", "1", "false", "0"):
            return s in ("true", "1")
    return None


def approval(detail):
    """到达审核节点、流程已结束、运维单位复核均不能单独证明省中心通过。"""
    if not isinstance(detail, dict) or not isinstance(detail.get("wo"), dict):
        return UNKNOWN
    workflow = detail.get("workFlowInfo", {})
    if not isinstance(workflow, dict):
        return UNKNOWN
    steps, rows = workflow.get("stepList", []), detail.get("details", [])
    if not isinstance(steps, list) or not isinstance(rows, list):
        return UNKNOWN
    if not all(isinstance(item, dict) for item in (*steps, *rows)):
        return UNKNOWN
    step = next((s for s in reversed(steps) if s.get("formCode") == "FaultApprove"), {})
    row = next((r for r in reversed(rows) if r.get("processStep") == "FaultApprove"), None)
    records = [r for r in (step.get("orderDetailDto"), row) if r is not None]
    if not records or not all(isinstance(r, dict) for r in records):
        return UNKNOWN
    flags = [(parse_flag(r.get("isSubmit")), parse_flag(r.get("processStatus"))) for r in records]
    if any(submitted is True and passed is False for submitted, passed in flags):
        return REJECTED
    if any(submitted is None or passed is None for submitted, passed in flags):
        return UNKNOWN
    if all(submitted and passed for submitted, passed in flags):
        return APPROVED if detail["wo"].get("orderStatus") == "Finish" else PENDING
    return PENDING


def dispatch_available(event):
    return event.get("dispatch_state") not in {"submitting", "unknown", "confirmed"}


def closure_blocker(event):
    """非空时禁止确认归档。没有关联工单的事件保留人工直接归档。"""
    if event.get("dispatch_state") in {"submitting", "unknown"}:
        return "平台派单待回查"
    if event.get("dispatch_state") == "failed":
        return "平台派单失败，请重试"
    if event.get("platform_order_code") and event.get("platform_order_status") not in ("Finish", "Invalid"):
        return "待平台工单完结"
    for link in (event.get("app_fault_orders") or {}).values():
        if not associated(link) or link.get("orderStatus") == "Invalid":
            continue
        if link.get("error"):
            return "故障工单回查失败"
        if link.get("orderStatus") != "Finish" or link.get("approval") != APPROVED:
            if link.get("approval") == REJECTED:
                return REJECTED
            if link.get("orderStatus") == "Finish":
                return UNKNOWN
            return PENDING if link.get("forms") else "待故障工单处理"
    if (event.get("tracking_since") and not event.get("tracking_result")
            and any(associated(o) and o.get("orderStatus") != "Invalid"
                    for o in (event.get("app_fault_orders") or {}).values())):
        return "待最终闭环研判"
    return ""


def changes(event):
    """只比较已经落库的两轮结构化结论，首判和缺项不推断。"""
    history = event.get("judgment_history") or []
    if not history:
        return []
    previous = history[-1]
    result = []
    for key, label in (("event_type", "类型"), ("data_impact", "数据影响"), ("suggested_level", "等级")):
        old, new = previous.get(key), event.get("ai_" + key)
        if old and new and old != new:
            result.append(f"{label} {old} → {new}")
    return result

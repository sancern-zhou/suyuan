"""江苏平台告警通知。只改变通知记录，不改变事件、研判或工单。"""
from __future__ import annotations

import asyncio
import hashlib
import re
from datetime import timedelta

from app.scenarios.jiangsu_wechat_push import dispatch_routing, wechat_push_queue
from app.services.jiangsu_smart_event_automation import parse_time
from app.services.jiangsu_smart_event_marks import factor, silent_marks

INSTRUMENT = "仪器状态超上下限报警"
COOLDOWN = timedelta(hours=6)


def classify(event, tag, when, entry):
    from app.fetchers.jiangsu_smart_event_evidence import _target_pollutants

    rule = tag["tag_name"]
    text = tag.get("tag_display_text") or rule
    factors = sorted(factor(x) for x in _target_pollutants({"clue_tags": [tag]}, default_all=False))
    parameter = ""
    match = silent_marks(event.get("operation_marks") or {}, when, factors)
    if match:
        entry["evidence"] = match
        return None
    if rule == INSTRUMENT:
        parameter = re.split(r"的值为|与前一组", text.split("（", 1)[-1])[0].strip()
        # 从非零贴边变为零流量时，即使处在冷却期也要提醒。
        if re.search(r"流量[AB]?的值为\s*0(?:\.0+)?(?![\d.])", text):
            parameter += "/零流量"
    return "|".join([str(event.get("site_id")), rule, ",".join(factors), parameter])


async def _enqueue(event, tags):
    route = await dispatch_routing.resolve_station_group(str(event.get("site_id") or ""))
    if not route.get("ok"):
        return {"status": "skipped", "reason": route.get("reason")}
    event_id = event["event_id"]
    ids = sorted(t["tag_id"] for t in tags)
    digest = hashlib.sha256(repr((event_id, ids)).encode()).hexdigest()[:32]
    lines = [f"【智能事件告警】{event.get('site_name') or event.get('site_id')}",
             f"{tags[-1]['tag_start_time']} · 本次合并 {len(tags)} 条"]
    lines.append(tags[-1].get("tag_display_text") or tags[-1]["tag_name"])
    if event.get("ai_diagnosis_note") and not event.get("pending_delta") and event.get("ai_judgment"):
        lines.append("研判参考：" + str(event["ai_diagnosis_note"])[:180])
    else:
        lines.append("原因待核实，请查看事件详情")
    lines.append(f"请核实告警，如需处理请在运维 APP 新建故障单（{event_id}）")
    record = await asyncio.to_thread(
        wechat_push_queue.enqueue_wechat_message, "smart_event_alarm", "\n".join(lines),
        target_group=route["group_name"], message_id="wx-alarm-" + digest,
        metadata={"event_id": event_id, "tag_ids": ids},
    )
    return {"status": "queued", "message_id": record["id"]}


async def notify(service, now, config):
    """由已有单写 tick 锁串行执行。跨日按站点、规则、因子和参数合并。"""
    from app.services.jiangsu_smart_event import _is_archived

    enabled = config.get("alarm_push_enabled") is True
    if not enabled:
        return {"status": "disabled"}
    store = await service.aload_store()
    state = store.setdefault("alarm_push_state", {})

    async def persist():
        # 通知 IO 期间，其他用户可能已派单。只写通知状态，避免覆盖并发更新。
        if getattr(service, "_db_mode", lambda: False)():
            await service.asave_store({"alarm_push_state": state})
        else:
            await service.asave_store(store)

    since = parse_time(config.get("alarm_push_start")) or parse_time(state.get("alarm_push_since"))
    if not since:
        state["alarm_push_since"] = now.isoformat()
        await persist()
        return {"status": "initialized"}
    cutoff = max(since, now - timedelta(hours=config["rescan_lookback_hours"]))
    history = state.setdefault("alarm_notifications", {})
    for key, value in list(history.items()):
        if parse_time(value["at"]) < cutoff - COOLDOWN:
            del history[key]
    last = {}
    for value in history.values():
        if value.get("key"):
            last[value["key"]] = max(parse_time(value["at"]), last.get(value["key"], since))
    candidates = []
    for event in store.get("events", []):
        if _is_archived(event):
            continue
        for tag in event.get("clue_tags") or []:
            if (tag.get("tag_source") != "子站报警" or not tag.get("tag_id")
                    or not tag.get("tag_name") or tag["tag_name"] == "偏差报警"):
                continue
            at = parse_time(tag.get("tag_start_time"))
            if at and cutoff <= at <= now and tag["tag_id"] not in history:
                candidates.append((at, event, tag))
    outcomes = []
    pending = {}
    latest_batch = {}
    changed = False
    for at, event, tag in sorted(candidates, key=lambda item: item[0]):
        if not event.get("evidence_checked_at") or service._needs_event_evidence(event):
            if at > now - timedelta(minutes=10):
                continue
        entry = {"at": at.isoformat()}
        key = classify(event, tag, at, entry)
        entry["key"] = key
        if key is None:
            entry["reason"] = "maintenance"
        elif key in latest_batch and at - last[key] < COOLDOWN:
            batch = latest_batch[key]
            pending[batch][1].append(tag)
            pending[batch][2][tag["tag_id"]] = entry
            last[key] = at
            continue
        elif key in last and at - last[key] < COOLDOWN:
            entry["reason"] = "repeat"
            last[key] = max(at, last[key])
        else:
            batch = (key, event["event_id"], tag["tag_id"])
            pending[batch] = (event, [tag], {tag["tag_id"]: entry})
            latest_batch[key] = batch
            last[key] = at
            continue
        history[tag["tag_id"]] = entry
        changed = True
    for event, tags, entries in pending.values():
        try:
            result = await _enqueue(event, tags)
        except Exception as exc:
            result = {"status": "failed", "reason": type(exc).__name__}
        outcomes.append({"event_id": event["event_id"], **result})
        if result["status"] == "queued":
            for entry in entries.values():
                entry.update(result)
            history.update(entries)
            changed = True
    if changed:
        await persist()
    return {"status": "partial" if any(x["status"] != "queued" for x in outcomes) else "success",
            "outcomes": outcomes}

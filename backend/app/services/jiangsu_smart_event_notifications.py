"""江苏平台告警通知：告警判定与研判同一口径。

证据刷新后先判定每条平台告警（``classify_alarms``）：命中维护质控标识（静默）或处在 6 小时
冷却期（重复）的告警既不发群消息，也不触发研判（``AlarmGate``，由
automation.dispatch_queue 执行）；其余告警记为待推送，等覆盖它的那一轮研判出结果
后再发（``notify``）。
"""
from __future__ import annotations

import asyncio
import hashlib
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from app.scenarios.jiangsu_wechat_push import dispatch_routing, wechat_push_queue
from app.services.jiangsu_smart_event_automation import parse_time
from app.services.jiangsu_smart_event_marks import SILENT, factor, silent_marks
from app.services.jiangsu_smart_event_rule_clues import QC_RULE_LABEL

INSTRUMENT = "仪器状态超上下限报警"
COOLDOWN = timedelta(hours=6)
PENDING = "pending"
SUPPRESSED = ("maintenance", "repeat")
# 研判迟迟不出结果（证据一直没到位、执行卡住）时的等待上限：超过后先发告警原文，不让告警在群里缺席。
JUDGMENT_WAIT = timedelta(hours=2)
FALLBACK_FLAGS = {
    "failed": "AI 研判未成功，以下为告警原文",
    "unavailable": "尚未研判，以下为告警原文",
    "timeout": "研判超时未出结果，以下为告警原文",
}


def display_time(value):
    """群消息里的时间：月-日 时:分（本地时区），解析不了时保留原文。"""
    parsed = parse_time(value)
    return parsed.astimezone().strftime("%m-%d %H:%M") if parsed else str(value or "")


def alarm_tags(event):
    """参与推送判定的告警线索：平台告警（偏差报警只做旁证，不推送）。"""
    return [tag for tag in event.get("clue_tags") or []
            if isinstance(tag, dict) and tag.get("tag_id") and tag.get("tag_source") == "子站报警"
            and tag.get("tag_name") and tag["tag_name"] != "偏差报警"]


def classify(event, tag, when, entry):
    from app.fetchers.jiangsu_smart_event_evidence import _target_pollutants

    rule = tag["tag_name"]
    text = tag.get("tag_display_text") or rule
    factors = sorted(factor(x) for x in _target_pollutants({"clue_tags": [tag]}, default_all=False))
    parameter = ""
    # 质控不合格本身发生在质控检查窗口，证据中的 PS/PZ 质控标识是它自己的来源，
    # 不能按“维护质控标识”静默掉，否则质控线索永远不会触发研判与推送。
    if rule != QC_RULE_LABEL:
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


def message_body(event, fallback):
    """推送正文：一段话（类似待派发工单的工单内容，含事件、数据影响与可能原因）。

    只在覆盖这批告警的研判完成后调用，优先 AI 生成的 work_order_content，
    没有则退回结论文本。
    """
    structured = event.get("ai_structured_judgment")
    content = str(structured.get("work_order_content") or "").strip() if isinstance(structured, dict) else ""
    if content:
        return content
    note = str(event.get("ai_diagnosis_note") or "").strip()
    if note and event.get("ai_judgment"):
        return note[:180]
    return fallback


def alarm_digest(tags):
    """没有研判结论时的正文：一条告警给原文；多条按规则归并计数，再附最新一条原文。"""
    def text(tag):
        return str(tag.get("tag_display_text") or tag["tag_name"]).strip()

    if len(tags) == 1:
        return text(tags[0])
    counts = Counter(str(tag.get("tag_name") or "告警") for tag in tags)
    rules = "、".join(f"{name}×{count}" if count > 1 else name for name, count in counts.items())
    return f"{rules}，最新一条：{text(tags[-1])}"


class AlarmGate:
    """研判与推送的同口径闸门：已判定不发群消息的告警（标识静默、冷却期重复）不触发研判。"""

    def __init__(self, store: dict):
        state = store.get("alarm_push_state")
        notes = state.get("alarm_notifications") if isinstance(state, dict) else None
        self.suppressed = {str(tag_id) for tag_id, entry in (notes or {}).items()
                           if isinstance(entry, dict) and entry.get("status") in SUPPRESSED}

    def normalize(self, event: dict) -> bool:
        """待消化线索只留需要研判的部分：已抑制的告警不算新线索。返回是否有改动。"""
        delta = event.get("pending_delta")
        if not isinstance(delta, dict):
            return False
        ids = [str(x) for x in delta.get("clue_ids") or []]
        kept = [x for x in ids if x not in self.suppressed]
        if kept == ids:
            return False
        if kept or delta.get("evidence_changed"):
            delta["clue_ids"] = kept
        else:
            event.pop("pending_delta", None)
        return True

    def wants(self, event: dict) -> bool:
        """事件是否还需要一轮研判（须先 ``normalize``）。

        未研判事件里还有未抑制的告警；已研判事件的待消化线索或证据变化仍需研判。
        尚未判定的告警（通知开启前的存量）按需要研判处理。
        """
        from app.services.jiangsu_smart_event import JiangsuSmartEventService

        if not JiangsuSmartEventService._bucket_judged(event):
            tags = alarm_tags(event)
            return not tags or any(str(tag["tag_id"]) not in self.suppressed for tag in tags)
        delta = event.get("pending_delta")
        if not isinstance(delta, dict):
            return False
        return bool(delta.get("clue_ids")) or bool(delta.get("evidence_changed"))


async def _persist(service, store, state):
    # 通知 IO 期间，其他用户可能已派单。只写通知状态，避免覆盖并发更新。
    if getattr(service, "_db_mode", lambda: False)():
        await service.asave_store({"alarm_push_state": state})
    else:
        await service.asave_store(store)


def _candidates(store, service, now, cutoff, history):
    """窗口内尚未判定的告警。标识静默靠证据里的质控标识，证据未就绪的新告警先等（最多 10 分钟）。"""
    from app.services.jiangsu_smart_event import _is_archived

    for event in store.get("events", []):
        if _is_archived(event):
            continue
        for tag in alarm_tags(event):
            at = parse_time(tag.get("tag_start_time"))
            if not at or not cutoff <= at <= now or str(tag["tag_id"]) in history:
                continue
            if ((not event.get("evidence_checked_at") or service._needs_event_evidence(event))
                    and at > now - timedelta(minutes=10)):
                continue
            yield at, event, tag


async def classify_alarms(service, now, config):
    """证据刷新后、派发研判前判定每条新告警：待推送 / 标识静默 / 冷却期重复。

    由已有单写 tick 锁串行执行。冷却按站点、规则、因子和参数跨日合并：同一轮里同
    事件的同类告警一并待推送，从首条放行告警起冷却 6 小时，重复及合并项不续期。
    """
    if config.get("alarm_push_enabled") is not True:
        return {"status": "disabled"}
    store = await service.aload_store()
    state = store.setdefault("alarm_push_state", {})

    since = parse_time(config.get("alarm_push_start")) or parse_time(state.get("alarm_push_since"))
    if not since:
        state["alarm_push_since"] = now.isoformat()
        await _persist(service, store, state)
        return {"status": "initialized"}
    cutoff = max(since, now - timedelta(hours=config["rescan_lookback_hours"]))
    history = state.setdefault("alarm_notifications", {})
    # 有证据的维护判定随线索保留，归档后仍可追溯。
    tag_ids = {str(tag["tag_id"]) for event in store.get("events", []) for tag in alarm_tags(event)}
    for key, value in list(history.items()):
        if (value.get("status") or value.get("reason")) == "maintenance" and value.get("evidence") and str(key) in tag_ids:
            continue
        if parse_time(value["at"]) < cutoff - COOLDOWN:
            del history[key]
    last = {}
    for value in history.values():
        if (value.get("status") or value.get("reason")) in SUPPRESSED or value.get("cooldown_merged"):
            continue
        if value.get("key"):
            last[value["key"]] = max(parse_time(value["at"]), last.get(value["key"], since))
    counts = dict.fromkeys((*SUPPRESSED, PENDING), 0)
    fresh = set()
    for at, event, tag in sorted(_candidates(store, service, now, cutoff, history), key=lambda item: item[0]):
        entry = {"at": at.isoformat()}
        key = classify(event, tag, at, entry)
        entry["key"] = key
        if key is None:
            entry["reason"] = entry["status"] = "maintenance"
        elif (key, event["event_id"]) not in fresh and key in last and at - last[key] < COOLDOWN:
            entry["reason"] = entry["status"] = "repeat"
        else:
            entry["status"] = PENDING
            # 等研判的起点：判定之后才开始计时，告警扫描晚了不占用等待额度。
            entry["wait_from"] = now.isoformat()
            if (key, event["event_id"]) in fresh:
                # 同批合并项仍需推送和研判，重建冷却时只认首条。
                entry["cooldown_merged"] = True
            else:
                fresh.add((key, event["event_id"]))
                last[key] = at
        history[str(tag["tag_id"])] = entry
        counts[entry["status"]] += 1
    if sum(counts.values()):
        await _persist(service, store, state)
    return {"status": "success", "classified": counts}


def readiness(event, cards, entries, now):
    """待推送告警能不能发、用哪种正文。

    success：覆盖这些告警的那一轮研判已完成；failed / unavailable / timeout：研判不会再
    出结果（重试用尽 / 没有研判在排队 / 等待超过上限），先发告警原文并在消息里注明；
    None：继续等。
    """
    judged = {str(x) for x in event.get("judged_clue_ids") or []}
    delta = event.get("pending_delta") if isinstance(event.get("pending_delta"), dict) else {}
    undigested = {str(x) for x in delta.get("clue_ids") or []}
    if all(tag_id in judged and tag_id not in undigested for tag_id in entries):
        return "success"
    queued = any(card.get("status") in {"待执行", "待调度", "执行中"} for card in cards)
    retrying = any(card.get("status") == "执行失败" and not card.get("retry_exhausted")
                   and parse_time(card.get("next_retry_at")) for card in cards)
    if queued or retrying:
        if any(now - (parse_time(entry.get("wait_from") or entry["at"]) or now) > JUDGMENT_WAIT
               for entry in entries.values()):
            return "timeout"
        return None
    return "failed" if any(card.get("status") == "执行失败" for card in cards) else "unavailable"


def _follow_up_entries(history, tags_by_id, event) -> dict:
    """已按兜底口径处理过、如今已被研判覆盖的告警：补发一次结论。

    兜底口径指发过告警原文（``judgment`` 为 failed / unavailable / timeout），或质控线
    因当时无研判被过滤。``notify`` 只看待推送条目，这些终态条目在研判晚到
    （人工重判、重试成功）后原本不会再触发推送。
    """
    judged = {str(x) for x in event.get("judged_clue_ids") or []}
    delta = event.get("pending_delta") if isinstance(event.get("pending_delta"), dict) else {}
    undigested = {str(x) for x in delta.get("clue_ids") or []}
    entries = {}
    for tag_id in tags_by_id:
        entry = history.get(tag_id) or {}
        fallback = ((entry.get("status") == "queued" and entry.get("judgment") in FALLBACK_FLAGS)
                    or (entry.get("status") == "filtered" and entry.get("reason") == "qc_judgment_unavailable"))
        if fallback and "follow_up" not in entry and tag_id in judged and tag_id not in undigested:
            entries[tag_id] = entry
    return entries


async def _enqueue(event, tags, service=None, mode="success", follow_up=False):
    route = await dispatch_routing.resolve_station_group(str(event.get("site_id") or ""))
    if not route.get("ok"):
        return {"status": "skipped", "reason": route.get("reason")}
    event_id = event["event_id"]
    ids = sorted(t["tag_id"] for t in tags)
    digest = hashlib.sha256(repr((event_id, ids)).encode()).hexdigest()[:32]
    message_id = "wx-alarm-" + digest
    tags = sorted(tags, key=lambda tag: parse_time(tag.get("tag_start_time")) or datetime.min.replace(tzinfo=timezone.utc))
    fallback = alarm_digest(tags)
    lines = [f"【智能事件告警】{event.get('site_name') or event.get('site_id')}",
             f"{display_time(tags[-1].get('tag_start_time'))} · 本次合并 {len(tags)} 条"
             # 补发结论时前一条已是告警原文，注明一下免得群里以为是重复消息
             + (" · 研判结论（补充前条告警原文）" if follow_up else "")]
    if mode == "success":
        lines.append(message_body(event, fallback))
    else:
        lines.append(FALLBACK_FLAGS[mode])
        lines.append(fallback[:300])
    media: list[str] = []
    if service is not None:
        from app.services.jiangsu_smart_event_push_shots import render_push_shots
        media = await render_push_shots(service, event, message_id)
    record = await asyncio.to_thread(
        wechat_push_queue.enqueue_wechat_message, "smart_event_alarm", "\n".join(lines),
        target_group=route["group_name"], message_id=message_id,
        metadata={"event_id": event_id, "tag_ids": ids, "judgment": mode}, media=media,
    )
    # 记下目标群、合并条数与入队时间：工作台时间线的「推送告警」节点与送达状态都靠这几项。
    return {"status": "queued", "message_id": record["id"], "group": route["group_name"],
            "count": len(tags), "queued_at": datetime.now().astimezone().isoformat(),
            "media": len(media), "judgment": mode}


def _qc_push_allowed(event: dict) -> bool:
    """质控不合格仅在研判为 P1 或确认有数据影响时推送，其余记为 filtered。"""
    impact = str(event.get("ai_data_impact") or "").strip()
    level = str(event.get("manual_final_level") or event.get("ai_suggested_level") or "").strip()
    return impact == "有数据影响" or level == "P1"


async def notify(service, now, config):
    """研判出结果后发群消息：待推送告警等到覆盖它的那一轮研判完成。

    由已有单写 tick 锁串行执行；一个事件一轮研判发一条，合并该轮覆盖的待推送告警。
    质控不合格类线索另设推送门槛：仅研判为 P1 或确认有数据影响才推送。
    研判晚到时（人工重判、重试成功），已按兜底口径处理过的告警补发一次结论
    （见 :func:`_follow_up_entries`），只认回扫窗口内完成的研判，上线时不回填存量。
    """
    from app.services.jiangsu_smart_event import _is_archived

    if config.get("alarm_push_enabled") is not True:
        return {"status": "disabled"}
    store = await service.aload_store()
    state = store.setdefault("alarm_push_state", {})
    history = state.setdefault("alarm_notifications", {})
    cards_by_event: dict[str, list[dict]] = {}
    for card in store.get("tasks", []):
        if card.get("task_type") == "ai_judgment":
            cards_by_event.setdefault(card.get("event_id"), []).append(card)
    outcomes = []
    filtered = 0
    changed = False
    for event in store.get("events", []):
        if _is_archived(event):
            continue
        tags_by_id = {
            str(tag["tag_id"]): tag for tag in alarm_tags(event)
        }
        entries = {
            str(tag_id): history[str(tag_id)] for tag_id in tags_by_id
            if (history.get(str(tag_id)) or {}).get("status") == PENDING
        }
        # 晚到的研判覆盖了已按兜底口径处理过的告警：补发一次结论
        completed = parse_time((event.get("ai_judgment") or {}).get("completed_at"))
        late = (_follow_up_entries(history, tags_by_id, event)
                if completed and now - completed <= timedelta(hours=config.get("rescan_lookback_hours", 24)) else {})
        if not entries and not late:
            continue
        if entries:
            mode = readiness(event, cards_by_event.get(event.get("event_id"), []), entries, now)
            if mode is None:
                continue
            qc_allowed = mode == "success" and _qc_push_allowed(event)
            for tag_id in list(entries):
                tag = tags_by_id.get(tag_id) or {}
                if tag.get("tag_name") != QC_RULE_LABEL or qc_allowed:
                    continue
                entry = entries.pop(tag_id)
                entry.update({
                    "status": "filtered",
                    "reason": "qc_not_p1_or_impact" if mode == "success" else "qc_judgment_unavailable",
                    "filtered_at": now.isoformat(),
                })
                filtered += 1
                changed = True
            if entries:
                tags = [tag for tag in alarm_tags(event) if str(tag["tag_id"]) in entries]
                try:
                    result = await _enqueue(event, tags, service=service, mode=mode)
                except Exception as exc:
                    result = {"status": "failed", "reason": type(exc).__name__}
                outcomes.append({"event_id": event["event_id"], **result})
                if result["status"] == "queued":
                    for entry in entries.values():
                        entry.update(result)
                    changed = True
        if late:
            qc_allowed = _qc_push_allowed(event)
            for tag_id in list(late):
                tag = tags_by_id.get(tag_id) or {}
                if tag.get("tag_name") != QC_RULE_LABEL or qc_allowed:
                    continue
                entry = late.pop(tag_id)
                # 原文已发过的只记一笔、保留那条消息的记账；当时被过滤的改记到现有口径
                if entry.get("status") == "queued":
                    entry["follow_up"] = "qc_not_p1_or_impact"
                else:
                    entry["reason"] = "qc_not_p1_or_impact"
                entry["filtered_at"] = now.isoformat()
                filtered += 1
                changed = True
            if late:
                tags = [tag for tag in alarm_tags(event) if str(tag["tag_id"]) in late]
                try:
                    result = await _enqueue(event, tags, service=service, mode="success", follow_up=True)
                except Exception as exc:
                    result = {"status": "failed", "reason": type(exc).__name__}
                outcomes.append({"event_id": event["event_id"], **result})
                if result["status"] == "queued":
                    for entry in late.values():
                        # 记账指向新消息，同时标明这条原文此前已按兜底口径发过
                        entry.update(result, reason=None, follow_up="sent")
                    changed = True
    if changed:
        await _persist(service, store, state)
    payload = {"status": "partial" if any(x["status"] != "queued" for x in outcomes) else "success",
               "outcomes": outcomes}
    if filtered:
        payload["filtered"] = filtered
    return payload


def push_view(event, state, status_of=None, text_of=None):
    """事件详情用的推送记录（只读）：每条已入队消息一条，另带告警线索上的判定结果。

    ``state`` 是事件库的 ``alarm_push_state``；``status_of(message_id)`` 返回
    ``pending`` / ``sent`` / ``failed``（查不到返回 None，按 unknown 展示）；
    ``text_of(message_id)`` 返回该条消息的群推送正文（查不到不写 content 字段）。
    """
    state = state if isinstance(state, dict) else {}
    notes = state.get("alarm_notifications")
    notes = notes if isinstance(notes, dict) else {}
    tag_ids = [str(tag.get("tag_id")) for tag in (event.get("clue_tags") or [])
               if isinstance(tag, dict) and tag.get("tag_id")]
    notices = {}
    pushes = {}
    for tag_id in tag_ids:
        entry = notes.get(tag_id)
        if not isinstance(entry, dict):
            continue
        notice = {"status": entry.get("status") or entry.get("reason") or "recorded"}
        for key in ("at", "reason", "message_id", "evidence"):
            if entry.get(key) not in (None, "", {}):
                notice[key] = entry[key]
        if notice["status"] == "maintenance":
            marks = (notice.get("evidence") or {}).get("marks") or {}
            notice["mark_labels"] = [
                f"{name} {code}（{SILENT.get(code, '未知标识')}）"
                for name, codes in marks.items() for code in codes
            ]
        notices[tag_id] = notice
        message_id = entry.get("message_id")
        if not message_id:
            continue
        push = pushes.setdefault(message_id, {
            "message_id": message_id, "tag_ids": [],
            "queued_at": entry.get("queued_at") or entry.get("at"),
            "group": entry.get("group") or "", "count": 0,
            "judgment": entry.get("judgment") or "success",
        })
        push["tag_ids"].append(tag_id)
    for message_id, push in pushes.items():
        push["tag_ids"].sort()
        push["count"] = push["count"] or len(push["tag_ids"])
        push["delivery"] = (status_of(message_id) if status_of else None) or "unknown"
        text = text_of(message_id) if text_of else None
        if text:
            push["content"] = str(text)
    return {"alarm_pushes": sorted(pushes.values(), key=lambda item: str(item.get("queued_at") or "")),
            "alarm_notices": notices}

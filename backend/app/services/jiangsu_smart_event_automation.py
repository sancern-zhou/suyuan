"""Durable Jiangsu event assessment, priority dispatch and delayed-clue polling."""
from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import structlog

# 进程启动标识：Worker 每次重启都会变化，用于感知"任务（重新）启动"并重置
# 自动研判水位线（见 _refresh_auto_watermark）。
_PROCESS_BOOT_ID = uuid4().hex

logger = structlog.get_logger()

AUTOMATION_DEFAULTS = {
    "auto_ai_enabled": True,
    "schedule_interval_minutes": 60,
    "rescan_lookback_hours": 24,
    "evidence_refresh_minutes": 60,
    "evidence_batch_size": 30,
    "ai_max_concurrency": 2,
    "ai_max_retries": 3,
    "ai_retry_delay_minutes": 5,
    "incremental_debounce_minutes": 20,
    "incremental_max_wait_minutes": 60,
    "evidence_rejudge_minutes": 360,
    "alarm_push_enabled": False,
    "rule_clue_scan_enabled": True,
}

def parse_time(value):
    if not value:
        return None
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return result if result.tzinfo else result.astimezone()
    except ValueError:
        return None


def is_human_review_continuation(card: dict) -> bool:
    """人工反馈/审核退回产生的增量卡：即使自动派发关闭也必须执行。

    ``_record_feedback`` 会把反馈写入 ``continuity.feedback``，这类卡代表
    明确的人工动作，不应被 ``auto_ai_enabled`` 阻塞。
    """
    continuity = card.get("continuity") if isinstance(card.get("continuity"), dict) else {}
    return bool(continuity.get("feedback"))


def is_automatic_card(card: dict) -> bool:
    """自动建的研判卡。人工动作（反馈/审核退回、手动重判）建的卡不经过告警闸门。"""
    return not is_human_review_continuation(card) and str(
        (card.get("created_by") or {}).get("user_id") or "system") == "system"


def is_retry_resume(card: dict, *, now=None, lookback_hours: float = 24) -> bool:
    """最近尝试过且尚有重试次数的卡：Worker 重启后继续按原重试策略执行。

    Worker 重启会把自动研判水位线拨到重启时刻；水位线只用于拦截重启前的历史存量事件，
    不应把已经派发、执行失败且尚可重试的近期研判卡永久搁置（2026-12-21 六合增量卡案例）。
    同时限定最近一次尝试在回扫窗口内，避免重启时把数周前的历史失败卡全部复活。
    """
    if not (
        card.get("task_type") == "ai_judgment"
        and int(card.get("automatic_attempts") or 0) > 0
        and not card.get("retry_exhausted")
        and card.get("status") in {"待执行", "待调度", "执行失败"}
    ):
        return False
    last_attempt = parse_time(card.get("last_attempt_at"))
    if last_attempt is None:
        return False
    if now is not None and lookback_hours is not None:
        try:
            if now - last_attempt > timedelta(hours=float(lookback_hours)):
                return False
        except TypeError:
            return False
    return True


def incremental_ready_at(event: dict, card: dict, config: dict):
    """自动增量的静默窗口与最长等待。人工反馈、手动重判和失败重试直接走原有队列。"""
    continuity = card.get("continuity") or {}
    if (is_human_review_continuation(card) or card.get("automatic_attempts")
            or continuity.get("mode") != "incremental"
            or continuity.get("reason") not in {"merged_new_clues", "delayed_evidence"}):
        return None
    delta = event.get("pending_delta") or {}
    first = parse_time(delta.get("marked_at")) or parse_time(card.get("created_at"))
    latest = parse_time(delta.get("updated_at")) or first
    if first is None or latest is None:
        return None
    quiet = int(config.get("incremental_debounce_minutes", 20))
    maximum = int(config.get("incremental_max_wait_minutes", 60))
    if quiet == 0:
        return None
    ready = min(latest + timedelta(minutes=quiet), first + timedelta(minutes=maximum))
    # 只有证据更新、没有新线索时按较长周期合并，保留 pending_delta，不虚记为已研判。
    if delta.get("evidence_changed") and not delta.get("clue_ids"):
        previous = parse_time((event.get("ai_judgment") or {}).get("completed_at"))
        structured = event.get("ai_structured_judgment") if isinstance(event.get("ai_structured_judgment"), dict) else {}
        if "has_unresolved_evidence" in structured:
            unresolved = bool(structured.get("has_unresolved_evidence"))
        else:
            # 旧事件只记录了核验清单，没有汇总布尔值。
            checks = structured.get("checks") or []
            unresolved = any(check.get("missing_evidence") for check in checks if isinstance(check, dict))
        if (previous and not unresolved and event.get("ai_data_impact") in {"有数据影响", "无数据影响"}
                and event.get("ai_suggested_level") in {"P0", "P1", "P2", "P3"}):
            ready = max(ready, previous + timedelta(minutes=int(config.get("evidence_rejudge_minutes", 360))))
    # 当日线索在自然日结束时尽快汇总，后续到达的新证据仍按其自己的等待窗口执行。
    start = parse_time(event.get("event_start_time"))
    if start and first.date() == start.date():
        ready = min(ready, start.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1))
    return ready


def auto_dispatch_eligible(event: dict, watermark, *, lookback_hours: float = 24) -> bool:
    """历史首判只走人工。同一业务日已研判事件在启动后收到的新线索可继续增量。

    以事件发生时间（``event_start_time``，缺失回退 ``created_at``）对比水位
    线；两者都无法判定时按历史处理（宁缺勿滥）。这样任务（重）启动后的
    回扫即使把更早的告警补录成新事件桶，也不会被自动研判。人工增量卡由
    调用方用 :func:`is_human_review_continuation` 豁免。

    例外是启动之后才建出的新桶：告警每小时回扫一次，重启前发生的告警要到
    下一个整点才建桶，启动时它还不存在，不算历史存量，否则每次重启都会把
    这一小时的新告警永久搁置（2026-12-27 江宁九龙湖 alarm:193491）。只放宽
    从未研判的桶，且告警须落在建桶时的回扫窗口内，更早的补录仍按历史处理。
    同理，重启前就在、尚未研判的桶在重启后收到新的平台告警，也仍是在办事件
    （2026-12-27 溧水党校 alarm:193484：13:00 告警在 13:38 重启后并入，原文推送了却永不建卡）。
    这里的告警时刻与水位线各留一个扫描周期的余量：告警每小时回扫一次，重启前
    一小时内发生的告警要到重启后的那次扫描才并入，对系统而言它就是重启后才知道的新告警。
    """
    if watermark is None:
        return True
    occurred = parse_time(event.get("event_start_time")) or parse_time(event.get("created_at"))
    if not occurred or occurred >= watermark:
        return bool(occurred)
    from app.services.jiangsu_smart_event import JiangsuSmartEventService

    if not JiangsuSmartEventService._bucket_judged(event):
        created = parse_time(event.get("created_at"))
        # 回扫窗口加一个扫描周期的余量：窗口按整点对齐，建桶又发生在扫描开始之后。
        if (created and created >= watermark
                and created - occurred <= timedelta(hours=float(lookback_hours or 24) + 1)):
            return True
        from app.services.jiangsu_smart_event_notifications import alarm_tags

        times = (parse_time(tag.get("tag_start_time")) for tag in alarm_tags(event))
        latest = max((timestamp for timestamp in times if timestamp is not None), default=None)
        if latest and latest >= watermark - timedelta(hours=1):
            return True
    delta = event.get("pending_delta") or {}
    updated = parse_time(delta.get("updated_at"))
    if not delta.get("clue_ids") or not updated or updated < watermark:
        return False
    local = timezone(timedelta(hours=8))
    if not event.get("cross_day") and occurred.astimezone(local).date() != updated.astimezone(local).date():
        return False
    judgment = event.get("ai_judgment") or {}
    return bool(judgment.get("execution_id") and judgment.get("final_response"))


def tracking_start(event):
    # 证据窗口可能向前扩展，期限锚定首次告警。
    times = [parse_time(t.get("tag_start_time")) for t in event.get("clue_tags") or []
             if t.get("tag_source") == "子站报警"]
    return min(filter(None, times), default=parse_time(event.get("event_start_time")))


def update_tracking(store, now, scans):
    from app.services.jiangsu_smart_event_app_orders import active_fault_orders

    checked = {r["date"] for r in scans if r.get("orders_complete") and r.get("date")}
    running = {c["event_id"] for c in store.get("tasks", []) if c.get("status") == "执行中"}
    for event in store.get("events", []):
        if event.get("archived") or event.get("event_status") == "已归档" or event.get("tracking_result"):
            continue
        start = tracking_start(event)
        if not start or start > now:
            continue
        day = start.astimezone().date()
        tomorrow = day + timedelta(days=1)
        linked = active_fault_orders(event) or event.get("platform_order_code")
        if now.astimezone().date() <= tomorrow or (linked and now < start + timedelta(days=7)):
            if not event.get("tracking_since"):
                event.update(tracking_since=start.isoformat(), updated_at=now.isoformat())
        elif not linked and event.get("tracking_since"):
            if (not {day.isoformat(), tomorrow.isoformat()} <= checked
                    or event.get("event_id") in running or event.get("dispatch_state") in {"submitting", "unknown", "confirmed"}
                    or any(o.get("error") or o.get("match") == "device_unknown"
                           for o in (event.get("app_fault_orders") or {}).values() if o.get("orderStatus") != "Invalid")):
                continue
            event.update(archived=True, archived_at=now.isoformat(), event_status="已归档",
                         tracking_result="自动归档·未建单", updated_at=now.isoformat())
        if linked and event.get("tracking_since") and now >= start + timedelta(days=7):
            event.update(tracking_result="未闭环·跟踪超期", updated_at=now.isoformat())


def queue_closure(service, event, cards):
    from app.services.jiangsu_smart_event_app_orders import closure_key

    key = closure_key(event)
    if (event.get("tracking_result") or not event.get("tracking_since") or not event.get("app_fault_orders")
            or not (event.get("ai_judgment") or {}).get("final_response")):
        return False
    related = [c for c in cards if c.get("event_id") == event["event_id"] and c.get("task_type") == "ai_judgment"]
    for card in related:
        if card.get("closure_key") and card["closure_key"] != key and card.get("status") in {"待执行", "待调度", "执行失败"}:
            card["status"] = "已取消"
    if not key:
        return False
    if any(c.get("status") != "已取消" and (c.get("closure_key") == key
           or c.get("status") in {"执行中", "待执行", "待调度"}) for c in related):
        return True
    base = next((c for c in reversed(related) if c.get("status") == "已完成"), event["ai_judgment"])
    card = service._create_ai_task(event, base_task=base, reason="case_closure")
    card["closure_key"] = key
    card["title"] = "最终闭环研判：" + str(event.get("event_name") or event["event_id"])
    cards.append(card)
    return True


def evidence_signature(package):
    """Ignore collection timestamps; only changed evidence should start a new round."""
    def substantive(value):
        if isinstance(value, dict):
            return {key: substantive(item) for key, item in value.items()
                    if key not in {"metadata", "summary", "collected_at", "queried_at", "persisted_path"}}
        if isinstance(value, list):
            return [substantive(item) for item in value]
        return value
    sources = package.get("sources") or {}
    material = {key: {"status": value.get("status"), "data": substantive(value.get("data")),
                      "regional_deltas": value.get("regional_deltas")}
                for key, value in sources.items() if isinstance(value, dict)}
    # 工单回流单独触发研判，不能因复核、退回等流转改变通用证据签名。
    compliance = material.get("compliance") or {}
    if isinstance(compliance.get("data"), list):
        compliance["data"] = [row for row in compliance["data"]
                              if not isinstance(row, dict) or row.get("orderType") != "Fault"]
        if not compliance["data"] and compliance.get("status") in {"success", "empty"}:
            compliance["status"] = "empty"
    return hashlib.sha256(json.dumps(material, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def update_task_priority(event, package, detected_tags=None):
    """按线索类别与监测负值决定队列优先级；不产出数据影响结论。"""
    from app.fetchers.jiangsu_smart_event_evidence import POLLUTANT_FIELDS, _numeric

    # DB 队列只装载证据索引，保留已落库的调度优先级。
    if "sources" not in package and package.get("persisted_path"):
        event.setdefault("ai_task_priority", "normal")
        return
    tags = [tag for tag in event.get("clue_tags", []) if not tag.get("detected")]
    tags.extend(detected_tags or [])
    impact_tags = [tag for tag in tags if tag.get("tag_category") in {"数据", "断数"}
                   or tag.get("tag_source") in {"异常数据识别", "断数报警", "数据有效性异常"}
                   or any(word in str(tag.get("tag_name") or "")
                          for word in ("断数", "恒值", "负值", "无效值", "突升", "突降", "逻辑异常", "倒挂", "离群"))]
    monitoring = (package.get("sources") or {}).get("monitoring") or {}
    hour = (monitoring.get("data") or {}).get("station_hour") or {}
    query_ok = (hour.get("success") is True or hour.get("status") == "success") and bool(hour.get("data"))
    negative = query_ok and any(
        value is not None and value < 0
        for row in hour["data"] if isinstance(row, dict)
        for _, aliases in POLLUTANT_FIELDS
        for value in [_numeric(next((row[key] for key in aliases if key in row), None))]
    )
    event["ai_task_priority"] = "urgent" if impact_tags or negative else "normal"


def schedule_retry(card, config, *, error=None, now=None):
    now = now or datetime.now().astimezone()
    attempts = int(card.get("automatic_attempts") or 0)
    card["status"] = "执行失败"
    card["last_error"] = error or "AI 未成功提交有效研判结果"
    card["retry_exhausted"] = attempts >= 1 + int(config["ai_max_retries"])
    card["next_retry_at"] = None if card["retry_exhausted"] else (
        now + timedelta(minutes=int(config["ai_retry_delay_minutes"]) * 2 ** max(0, attempts - 1))
    ).isoformat()


class JiangsuSmartEventAutomation:
    def __init__(self, service, *, task_service=None):
        self.service = service
        self.task_service = task_service

    async def tick(self, *, now=None):
        now = now or datetime.now().astimezone()
        root = self.service.store_path.parent
        root.mkdir(parents=True, exist_ok=True)
        # Do not block the event loop if another worker owns the tick.
        with (root / ".automation.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, PermissionError):
                # Windows 的非阻塞文件锁在竞争时报告 EACCES。
                return {"status": "already_running"}
            return await self._tick(now)

    async def _tick(self, now):
        service = self.service
        config = service.load_config()
        store = await service.aload_store()
        state = store.get("automation") or {}
        last_scan = parse_time(state.get("last_scan_at"))
        retry_scan = parse_time(state.get("scan_retry_at"))
        scan_due = (not last_scan or now >= last_scan + timedelta(minutes=config["schedule_interval_minutes"]))
        results: dict[str, Any] = {"status": "success"}
        if scan_due and (not retry_scan or now >= retry_scan):
            start = min(now - timedelta(hours=config["rescan_lookback_hours"]),
                        now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1))
            actor = {"user_id": "system", "username": "smart-event-sync"}
            errors = []
            try:
                results["alarm_sync"] = await service.sync_alarm_events(
                    start_time=start.isoformat(), end_time=now.isoformat(), actor=actor,
                    dispatch_ai=False, fetch_evidence=False)
            except Exception as exc:
                errors.append(f"告警扫描：{exc}")
            if config.get("rule_clue_scan_enabled", True):
                try:
                    rule_sync = await service.sync_rule_clue_events(
                        now=now, lookback_hours=config["rescan_lookback_hours"], actor=actor)
                    results["rule_sync"] = rule_sync
                    if rule_sync.get("errors"):
                        errors.extend(f"规则线索：{item}" for item in rule_sync["errors"])
                except Exception as exc:
                    results["rule_sync"] = {"status": "failed", "error": str(exc)}
                    errors.append(f"规则线索：{exc}")
            else:
                results["rule_sync"] = {"status": "disabled"}
            days = sorted({(start + timedelta(days=i)).date().isoformat()
                           for i in range((now.date() - start.date()).days + 1)})
            # 次日结束后补查两个完整自然日，失败时保留待核实状态。
            from app.services.jiangsu_smart_event_app_orders import active_fault_orders
            for event in store.get("events", []):
                if event.get("tracking_since") and not event.get("tracking_result") and not event.get("archived"):
                    day = parse_time(event["tracking_since"]).astimezone().date()
                    if now.date() > day + timedelta(days=1) and not active_fault_orders(event) and not event.get("platform_order_code"):
                        days.extend([day.isoformat(), (day + timedelta(days=1)).isoformat()])
            days = sorted(set(days))
            results["compliance_sync"] = []
            for day in days:
                try:
                    results["compliance_sync"].append(await service.sync_compliance_clues(
                        date=day, actor=actor, fetch_evidence=False))
                except Exception as exc:
                    errors.append(f"合规扫描 {day}：{exc}")
            store = await service.aload_store()
            update_tracking(store, now, results["compliance_sync"])
            state = store.setdefault("automation", {})
            state["scan_window"] = [start.isoformat(), now.isoformat()]
            state["scan_errors"] = errors
            if errors:
                state["scan_retry_at"] = (now + timedelta(minutes=config["ai_retry_delay_minutes"])).isoformat()
                results["status"] = "partial"
            else:
                state["last_scan_at"] = now.isoformat()
                state.pop("scan_retry_at", None)
            await service.asave_store(store)

        # Refresh unchanged, open events too: delayed monitoring is not a new alarm ID.
        store = await service.aload_store()
        cutoff = now - timedelta(hours=config["rescan_lookback_hours"])
        candidates = []
        for event in store.get("events", []):
            if event.get("archived") or event.get("event_status") == "已归档":
                continue
            occurrence = parse_time(event.get("event_end_time")) or parse_time(event.get("event_start_time"))
            refreshed = parse_time(event.get("evidence_checked_at"))
            if event.get("tracking_result"):
                continue
            tracking = parse_time(event.get("tracking_since"))
            if tracking and now >= tracking + timedelta(days=7):
                continue
            if occurrence and occurrence < cutoff and not event.get("tracking_since") and not service._needs_event_evidence(event):
                continue
            delay = config["ai_retry_delay_minutes"] if service._needs_event_evidence(event) else config["evidence_refresh_minutes"]
            if refreshed and now < refreshed + timedelta(minutes=delay):
                continue
            candidates.append(event)
        candidates.sort(key=lambda event: event.get("evidence_checked_at") or "")
        try:
            results["evidence"] = await service._collect_event_evidence(store, candidates[:config["evidence_batch_size"]])
        except Exception as exc:  # noqa: BLE001 - 证据刷新落库冲突不阻塞本轮派发；下轮 tick 会按需重试
            results["evidence"] = {"status": "failed", "error": str(exc)}
            results["status"] = "partial"
        # 告警判定夹在证据刷新与派发研判之间：标识静默靠证据里的质控标识，研判与推送按同一份判定取舍。
        try:
            from app.services.jiangsu_smart_event_notifications import classify_alarms
            results["alarm_notice"] = await classify_alarms(service, now, config)
        except Exception as exc:
            results["alarm_notice"] = {"status": "failed", "error": str(exc)}
            results["status"] = "partial"
        try:
            results["ai_queue"] = await self.dispatch_queue(now=now)
        except Exception as exc:
            results["ai_queue"] = {"status": "failed", "error": str(exc)}
            results["status"] = "partial"
        if isinstance(results["ai_queue"], dict) and results["ai_queue"].get("status") == "failed":
            # 这一轮不确定建没建卡：先不发，免得把"暂时没结果"当成"不会研判"发了告警原文。
            results["alarm_push"] = {"status": "deferred", "reason": "ai_queue_failed"}
        else:
            try:
                from app.services.jiangsu_smart_event_notifications import notify
                results["alarm_push"] = await notify(service, now, config)
                if results["alarm_push"]["status"] == "partial":
                    results["status"] = "partial"
            except Exception as exc:
                results["alarm_push"] = {"status": "failed", "error": str(exc)}
                results["status"] = "partial"
        # 先处理本轮告警，避免慢速表单读取延迟群通知。
        # 关联故障单每轮都看：在办单按自己的间隔跟进（见 APP_ORDER_REFRESH_INTERVAL），不随告警回扫节拍。
        try:
            from app.services.jiangsu_smart_event_app_orders import refresh
            results["app_orders"] = await refresh(service, now)
            if any(results["app_orders"].get(key) for key in ("failed", "view_failed", "remaining")):
                results["status"] = "partial"
        except Exception as exc:
            results["app_orders"] = {"status": "failed", "error": type(exc).__name__}
            results["status"] = "partial"
        return results

    async def dispatch_queue(self, *, now, human_only: bool = False):
        """派发待执行 AI 卡。

        ``human_only=True`` 时只派发人工反馈/审核退回产生的增量卡，用于演示
        冻结等暂停自动抓取的场景：人工动作仍应执行，但不派生自动卡。
        告警通知开启时，哪些告警触发研判与是否推送同一份判定：静默/重复告警
        不建自动卡、不派发（见 notifications.AlarmGate）；人工建的卡不受影响。
        任务（重）启动时把自动研判水位线拨到当前时刻（见
        :meth:`_refresh_auto_watermark`）：水位线之前发生的事件一律视为历史，
        不自动建卡/派卡（人工增量卡除外），返回值以 ``stock_blocked`` 上报拦截量；
        启动之后才建出的新桶不在此列（见 :func:`auto_dispatch_eligible`）。
        """
        from app.services.jiangsu_smart_event import SMART_EVENT_TASK_ID, _is_archived
        from app.services.jiangsu_smart_event_notifications import AlarmGate
        from app.scheduled_tasks import get_scheduled_task_service
        service = self.service
        config = service.load_config()
        lookback = config.get("rescan_lookback_hours", 24)
        auto_enabled = bool(config["auto_ai_enabled"]) and not human_only
        task_service = self.task_service or get_scheduled_task_service()
        task = task_service.get_task(SMART_EVENT_TASK_ID)
        if task is None or not task.enabled:
            return {"status": "task_disabled", "dispatched": 0}
        if human_only:
            # 轻量路径：只按需加载相关事件，避免在冻结/演示场景整表加载拖垮每分钟任务。
            refs, active = await self._human_card_refs()
            if not refs:
                return {"status": "disabled", "dispatched": 0}
            slots = max(0, config["ai_max_concurrency"] - active)
            return await self._dispatch_card_refs(refs, config, now, slots)
        await asyncio.to_thread(self._recover_running, task_service, task, now)
        store = await service.aload_store()
        events = {event["event_id"]: event for event in store.get("events", [])}
        cards = store.setdefault("tasks", [])
        auto_watermark = self._refresh_auto_watermark(store, task.enabled, auto_enabled, now)
        # 告警通知开启时研判与推送同口径：静默/重复告警不建卡、不派发（建卡已推迟到判定之后）。
        gate = AlarmGate(store) if config.get("alarm_push_enabled") is True else None
        if auto_enabled:
            for event in events.values():
                if _is_archived(event):
                    continue
                if event.get("tracking_result") or queue_closure(service, event, cards):
                    continue
                if not auto_dispatch_eligible(event, auto_watermark, lookback_hours=lookback):
                    continue
                if gate is not None:
                    gate.normalize(event)
                package = event.get("evidence_package") or {}
                update_task_priority(event, package)
                if "sources" in package:
                    event["evidence_signature"] = evidence_signature(package)
                related = [card for card in cards if card.get("event_id") == event["event_id"] and card.get("task_type") == "ai_judgment"]
                if not related or (event.get("pending_delta") and all(card.get("status") in {"已完成", "已取消"} for card in related)):
                    base = next((card for card in reversed(related) if card.get("status") == "已完成"), None)
                    if (not service._bucket_judged(event) or event.get("pending_delta")) and (gate is None or gate.wants(event)):
                        delta = event.get("pending_delta") if isinstance(event.get("pending_delta"), dict) else {}
                        cards.append(service._create_ai_task(
                            event, base_task=base,
                            reason="merged_new_clues" if gate is not None and delta.get("clue_ids") else "delayed_evidence"))
            await service.asave_store(store)
            # 保存会把 store["tasks"] 换成新列表；后面还要改卡状态，必须拿保存后的那一份。
            cards = store["tasks"]
        active = sum(card.get("status") == "执行中" and not _is_archived(events.get(card.get("event_id"), {})) for card in cards)
        slots = max(0, config["ai_max_concurrency"] - active)
        def _auto_pending(card):
            return (card.get("task_type") == "ai_judgment"
                    and card.get("status") in {"待执行", "待调度", "执行失败"}
                    and not card.get("retry_exhausted")
                    and (not parse_time(card.get("next_retry_at")) or parse_time(card["next_retry_at"]) <= now)
                    and (auto_enabled or is_human_review_continuation(card))
                    and card.get("event_id") in events and not _is_archived(events[card["event_id"]]))

        stock_blocked = sum(1 for card in cards if _auto_pending(card)
                            and not is_human_review_continuation(card)
                            and not card.get("closure_key")
                            and not is_retry_resume(card, now=now,
                                                    lookback_hours=config.get("rescan_lookback_hours", 24))
                            and not auto_dispatch_eligible(events[card["event_id"]], auto_watermark,
                                                           lookback_hours=lookback))
        pending = [card for card in cards if _auto_pending(card)
                   and (auto_watermark is None or card.get("closure_key") or is_human_review_continuation(card)
                        or is_retry_resume(card, now=now,
                                           lookback_hours=config.get("rescan_lookback_hours", 24))
                        or auto_dispatch_eligible(events[card["event_id"]], auto_watermark,
                                                  lookback_hours=lookback))]
        if gate is not None:
            # 建卡时还没判定的告警（通知开启前的存量卡）若已全部抑制，这张自动卡不再执行。
            dropped = [card for card in pending
                       if not card.get("closure_key") and is_automatic_card(card) and not gate.wants(events[card["event_id"]])]
            for card in dropped:
                card["status"] = "已取消"
                card["cancel_reason"] = "alarm_suppressed"
                card["updated_at"] = now.isoformat()
            if dropped:
                await service.asave_store(store)
            pending = [card for card in pending if card.get("status") != "已取消"]
        if not auto_enabled and not pending:
            return {"status": "disabled", "dispatched": 0}
        ready = []
        for card in pending:
            deadline = incremental_ready_at(events[card["event_id"]], card, config)
            if deadline is None or deadline <= now:
                ready.append(card)
        deferred = len(pending) - len(ready)
        pending = ready
        pending.sort(key=lambda card: (
            events[card["event_id"]].get("ai_task_priority") != "urgent", card.get("created_at") or "", card["task_id"]))
        outcomes, dispatched_events = [], set()
        for queued in pending:
            if slots <= 0:
                break
            event_id = queued["event_id"]
            if event_id in dispatched_events:
                continue
            latest = await service.aload_store(event_ids={event_id})
            event = service._stored_event(latest, event_id)
            if event is None or _is_archived(event) or service._needs_event_evidence(event):
                continue
            if queued.get("closure_key"):
                from app.services.jiangsu_smart_event_app_orders import closure_key
                if queued["closure_key"] != closure_key(event):
                    continue
            if event.get("tracking_result") and is_automatic_card(queued):
                continue
            related = [card for card in latest["tasks"] if card.get("event_id") == event_id]
            if any(card.get("status") == "执行中" for card in related):
                continue
            card = next(card for card in related if card["task_id"] == queued["task_id"])
            deadline = incremental_ready_at(event, card, config)
            if deadline is not None and deadline > now:
                continue
            if int(card.get("automatic_attempts") or 0) >= 1 + config["ai_max_retries"]:
                card["retry_exhausted"] = True
                await service.asave_store(latest)
                continue
            card["automatic_attempts"] = int(card.get("automatic_attempts") or 0) + 1
            card["last_attempt_at"] = now.isoformat()
            card["status"] = "待调度"
            card["next_retry_at"] = None
            card["priority"] = event.get("ai_task_priority", "normal")
            await service.asave_store(latest)
            try:
                result = await service._dispatch_pending_tasks(
                    await service.aload_store(event_ids={event_id}), event_ids={event_id},
                    task_ids={card["task_id"]}, force_retry=True)
            except Exception as exc:
                result = [{"event_id": event_id, "status": "failed", "error": str(exc)}]
            latest = await service.aload_store(event_ids={event_id})
            latest_card = next(item for item in latest["tasks"] if item["task_id"] == card["task_id"])
            if latest_card.get("status") in {"待执行", "待调度"}:
                schedule_retry(latest_card, config, error=str(result), now=now)
                await service.asave_store(latest)
            outcomes.extend(result)
            dispatched_events.add(event_id)
            slots -= 1
        return {"status": "success", "attempted": len(dispatched_events),
                "dispatched": sum(bool(item.get("accepted_task_ids")) for item in outcomes),
                "stock_blocked": stock_blocked, "deferred": deferred, "outcomes": outcomes}

    def _refresh_auto_watermark(self, store, task_enabled: bool, auto_enabled: bool, now):
        """任务（重）启动时把自动研判水位线拨到当前时刻，返回水位线。

        水位线限制历史事件首判。同日已研判事件的新线索按 auto_dispatch_eligible
        判定，人工增量卡不受限。
        两种情况视为一次"启动"并重置水位线：Worker 进程重启（boot_id 变化）、
        任务由停用转为启用。水位线持久在 ``store["automation"]``。
        """
        if not (task_enabled and auto_enabled):
            return None
        state = store.setdefault("automation", {})
        if state.get("ai_auto_boot_id") == _PROCESS_BOOT_ID and state.get("ai_auto_task_enabled") is True:
            watermark = parse_time(state.get("ai_auto_start_at"))
            if watermark is not None:
                return watermark
        state["ai_auto_start_at"] = now.isoformat()
        state["ai_auto_boot_id"] = _PROCESS_BOOT_ID
        state["ai_auto_task_enabled"] = True
        return now

    async def _human_card_refs(self):
        """返回 (待派发的人工增量卡引用, 执行中的 AI 卡数)，不加载事件正文。"""
        service = self.service
        from app.services.jiangsu_smart_event_db import smart_event_db_enabled

        if smart_event_db_enabled():
            from app.db.sync_bridge import run_db_async
            from app.services.jiangsu_smart_event_db import list_ai_judgment_card_refs_async

            rows = await run_db_async(list_ai_judgment_card_refs_async())
        else:
            store = await service.aload_store()
            rows = [
                {"event_id": card.get("event_id"), "task_id": card.get("task_id"),
                 "status": card.get("status"), "human": is_human_review_continuation(card)}
                for card in store.get("tasks", []) if card.get("task_type") == "ai_judgment"
            ]
        active = sum(1 for row in rows if row.get("status") == "执行中")
        refs = [
            {"event_id": row["event_id"], "task_id": row["task_id"]}
            for row in rows
            if row.get("human") and row.get("status") in {"待执行", "待调度", "执行失败"}
            and row.get("event_id") and row.get("task_id")
        ]
        return refs, active

    async def _dispatch_card_refs(self, refs, config, now, slots):
        from app.services.jiangsu_smart_event import _is_archived

        service = self.service
        outcomes, dispatched_events = [], set()
        for ref in refs:
            if slots <= 0:
                break
            event_id, task_id = ref["event_id"], ref["task_id"]
            if event_id in dispatched_events:
                continue
            latest = await service.aload_store(event_ids={event_id})
            event = service._stored_event(latest, event_id)
            if event is None or _is_archived(event) or service._needs_event_evidence(event):
                continue
            related = [card for card in latest["tasks"] if card.get("event_id") == event_id]
            if any(card.get("status") == "执行中" for card in related):
                continue
            card = next((card for card in related if card["task_id"] == task_id), None)
            if card is None:
                continue
            if int(card.get("automatic_attempts") or 0) >= 1 + config["ai_max_retries"]:
                card["retry_exhausted"] = True
                await service.asave_store(latest)
                continue
            card["automatic_attempts"] = int(card.get("automatic_attempts") or 0) + 1
            card["last_attempt_at"] = now.isoformat()
            card["status"] = "待调度"
            card["next_retry_at"] = None
            card["priority"] = event.get("ai_task_priority", "normal")
            await service.asave_store(latest)
            try:
                result = await service._dispatch_pending_tasks(
                    await service.aload_store(event_ids={event_id}), event_ids={event_id},
                    task_ids={task_id}, force_retry=True)
            except Exception as exc:
                result = [{"event_id": event_id, "status": "failed", "error": str(exc)}]
            latest = await service.aload_store(event_ids={event_id})
            latest_card = next(item for item in latest["tasks"] if item["task_id"] == task_id)
            if latest_card.get("status") in {"待执行", "待调度"}:
                schedule_retry(latest_card, config, error=str(result), now=now)
                await service.asave_store(latest)
            outcomes.extend(result)
            dispatched_events.add(event_id)
            slots -= 1
        return {"status": "success", "attempted": len(dispatched_events),
                "dispatched": sum(bool(item.get("accepted_task_ids")) for item in outcomes), "outcomes": outcomes}

    def _recover_running(self, task_service, task, now):
        from app.services.jiangsu_smart_event import _card_accepts_execution
        service = self.service
        snapshot = service._load_store()
        for queued in snapshot.get("tasks", []):
            if queued.get("status") != "执行中" or queued.get("task_type") != "ai_judgment":
                continue
            store = service._load_store(event_ids={queued["event_id"]})
            card = next(item for item in store["tasks"] if item["task_id"] == queued["task_id"])
            event = service._stored_event(store, card["event_id"])
            if event is None or event.get("archived") or card.get("status") != "执行中":
                continue
            claim = task_service.claim_storage.get(task.task_id, card["event_id"])
            started = parse_time(card.get("last_attempt_at") or card.get("updated_at"))
            if claim and claim.status in {"failed", "succeeded"} and claim.execution_id:
                execution = task_service.get_execution(claim.execution_id)
                attributes = (getattr(execution, "event_attributes", None) or {}) if execution else {}
                if execution and attributes.get("smart_event_task_id") == card["task_id"] and _card_accepts_execution(
                        card, attributes, getattr(execution, "started_at", None)):
                    service.apply_task_execution(card["event_id"], task, execution)
                    continue
            if started and (now - started).total_seconds() > task.timeout_seconds + 120:
                if claim and claim.status == "claimed":
                    # A live engine may still be waiting for its execution semaphore.
                    if getattr(task_service, "_event_tasks", None):
                        continue
                    task_service.claim_storage.mark_status(claim.claim_id, "failed")
                if claim and claim.status == "running":
                    if not task_service.claim_storage.fail_stale_running(task.task_id, card["event_id"], timeout_seconds=task.timeout_seconds + 120, now=now):
                        continue
                schedule_retry(card, service.load_config(), error="执行中断或结果回写缺失", now=now)
                service._save_store(store)

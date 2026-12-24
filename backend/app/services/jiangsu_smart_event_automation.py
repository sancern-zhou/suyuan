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
    "auto_dispatch_enabled": False,
}

# 自动派单准入：AI 研判「有数据影响」且建议等级 P1 的事件，无需人工派单。
AUTO_DISPATCH_LEVEL = "P1"
AUTO_DISPATCH_IMPACT = "有数据影响"
AUTO_DISPATCH_MAX_PER_TICK = 2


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


def auto_dispatch_eligible(event: dict, watermark) -> bool:
    """历史首判只走人工。同一业务日已研判事件在启动后收到的新线索可继续增量。

    以事件发生时间（``event_start_time``，缺失回退 ``created_at``）对比水位
    线；两者都无法判定时按历史处理（宁缺勿滥）。这样任务（重）启动后的
    回扫即使把更早的告警补录成新事件桶，也不会被自动研判。人工增量卡由
    调用方用 :func:`is_human_review_continuation` 豁免。
    """
    if watermark is None:
        return True
    occurred = parse_time(event.get("event_start_time")) or parse_time(event.get("created_at"))
    if not occurred or occurred >= watermark:
        return bool(occurred)
    delta = event.get("pending_delta") or {}
    updated = parse_time(delta.get("updated_at"))
    if not delta.get("clue_ids") or not updated or updated < watermark:
        return False
    local = timezone(timedelta(hours=8))
    if occurred.astimezone(local).date() != updated.astimezone(local).date():
        return False
    judgment = event.get("ai_judgment") or {}
    return bool(judgment.get("execution_id") and judgment.get("final_response"))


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
            days = sorted({(start + timedelta(days=i)).date().isoformat()
                           for i in range((now.date() - start.date()).days + 1)})
            results["compliance_sync"] = []
            for day in days:
                try:
                    results["compliance_sync"].append(await service.sync_compliance_clues(
                        date=day, actor=actor, fetch_evidence=False))
                except Exception as exc:
                    errors.append(f"合规扫描 {day}：{exc}")
            store = await service.aload_store()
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
            if occurrence and occurrence < cutoff and not service._needs_event_evidence(event):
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
        try:
            results["ai_queue"] = await self.dispatch_queue(now=now)
        except Exception as exc:
            results["ai_queue"] = {"status": "failed", "error": str(exc)}
            results["status"] = "partial"
        if config.get("auto_dispatch_enabled"):
            try:
                results["auto_dispatch"] = await self.auto_dispatch_orders(now=now)
            except Exception as exc:
                results["auto_dispatch"] = {"status": "failed", "error": str(exc)}
                results["status"] = "partial"
        return results

    async def dispatch_queue(self, *, now, human_only: bool = False):
        """派发待执行 AI 卡。

        ``human_only=True`` 时只派发人工反馈/审核退回产生的增量卡，用于演示
        冻结等暂停自动抓取的场景：人工动作仍应执行，但不派生自动卡。
        任务（重）启动时把自动研判水位线拨到当前时刻（见
        :meth:`_refresh_auto_watermark`）：水位线之前发生的事件一律视为历史，
        不自动建卡/派卡（人工增量卡除外），返回值以 ``stock_blocked`` 上报拦截量。
        """
        from app.services.jiangsu_smart_event import SMART_EVENT_TASK_ID, _is_archived
        from app.scheduled_tasks import get_scheduled_task_service
        service = self.service
        config = service.load_config()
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
        if auto_enabled:
            for event in events.values():
                if _is_archived(event):
                    continue
                if not auto_dispatch_eligible(event, auto_watermark):
                    continue
                package = event.get("evidence_package") or {}
                update_task_priority(event, package)
                if "sources" in package:
                    event["evidence_signature"] = evidence_signature(package)
                related = [card for card in cards if card.get("event_id") == event["event_id"] and card.get("task_type") == "ai_judgment"]
                if not related or (event.get("pending_delta") and all(card.get("status") in {"已完成", "已取消"} for card in related)):
                    base = next((card for card in reversed(related) if card.get("status") == "已完成"), None)
                    if not service._bucket_judged(event) or event.get("pending_delta"):
                        cards.append(service._create_ai_task(event, base_task=base, reason="delayed_evidence"))
            await service.asave_store(store)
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
                            and not is_retry_resume(card, now=now,
                                                    lookback_hours=config.get("rescan_lookback_hours", 24))
                            and not auto_dispatch_eligible(events[card["event_id"]], auto_watermark))
        pending = [card for card in cards if _auto_pending(card)
                   and (auto_watermark is None or is_human_review_continuation(card)
                        or is_retry_resume(card, now=now,
                                           lookback_hours=config.get("rescan_lookback_hours", 24))
                        or auto_dispatch_eligible(events[card["event_id"]], auto_watermark))]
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

    async def auto_dispatch_orders(self, *, now, max_events: int = AUTO_DISPATCH_MAX_PER_TICK):
        """对满足条件的已研判事件自动派单（本地派单 + 平台建单 + 微信群推送）。

        准入（全部满足）：最终事件类型属于三类可派告警、事件状态「待复核」、
        ``ai_data_impact == 有数据影响``、``ai_suggested_level == P1``、有已提交
        的审核记录、研判完成时间晚于启用水位线、此前从未派过单（无
        dispatch_order 操作记录且无平台工单号）、没有进行中的增量研判卡
        （退回重判的结论还在生成中，等它结束再定）。

        启用水位线 ``automation.auto_dispatch_since`` 在首次运行时拨到当前时刻：
        只对启用之后完成研判的事件自动派单，启用前的存量（可能积压数日）留给
        人工处理，避免开开关瞬间批量建单/刷群。
        派单动作与人工派单完全同口径：本地落盘 → 平台建单 → 微信入队，任一
        失败不回滚本地派单；操作人记为 auto-dispatch。单事件失败不影响其余。
        """
        from app.services.jiangsu_smart_event import _is_archived
        from app.services.jiangsu_smart_event_workbench import WORKBENCH_REVIEW_COLUMNS, dispatch_draft
        from app.services.task_review import load_reviews
        from app.scenarios.jiangsu_wechat_push import dispatch_routing
        from app.services.jiangsu_station_assignee import suggested_assignee_for
        from app.tools.jiangsu.alarm_order_types import build_clue_json, dispatch_order_type_for_event

        service = self.service
        actor = {"user_id": "system", "username": "auto-dispatch"}
        store = await service.aload_store()
        state = store.setdefault("automation", {})
        since = parse_time(state.get("auto_dispatch_since"))
        if since is None:
            since = now
            state["auto_dispatch_since"] = since.isoformat()
            await service.asave_store(store)
        busy_statuses = {"待执行", "待调度", "执行失败", "执行中"}
        targets = []
        stock_blocked = 0
        for event in store.get("events", []):
            if _is_archived(event) or event.get("event_status") != "待复核":
                continue
            if not event.get("review_id"):
                continue
            if event.get("ai_data_impact") != AUTO_DISPATCH_IMPACT:
                continue
            if event.get("ai_suggested_level") != AUTO_DISPATCH_LEVEL:
                continue
            if not dispatch_order_type_for_event(event):
                continue
            records = [item for item in event.get("operation_records") or [] if isinstance(item, dict)]
            if any(item.get("action") == "dispatch_order" for item in records) or event.get("platform_order_code"):
                continue
            cards = [card for card in store.get("tasks", [])
                     if card.get("event_id") == event["event_id"] and card.get("task_type") == "ai_judgment"]
            if any(card.get("status") in busy_statuses for card in cards):
                continue
            judged_at = parse_time((event.get("ai_judgment") or {}).get("completed_at"))
            if judged_at is None or judged_at < since:
                stock_blocked += 1
                continue
            targets.append(event)
        # 新发生的优先，避免积压时旧事件先占满本轮额度
        targets.sort(key=lambda item: item.get("event_start_time") or "", reverse=True)
        outcomes = []
        for event in targets[:max(0, int(max_events))]:
            event_id = str(event.get("event_id"))
            site_id = str(event.get("site_id") or "")
            try:
                latest = await service.aload_store(event_ids={event_id})
                latest_event = service._stored_event(latest, event_id)
                if (latest_event is None or _is_archived(latest_event)
                        or latest_event.get("event_status") != "待复核"):
                    outcomes.append({"event_id": event_id, "status": "skipped", "reason": "state_changed"})
                    continue
                review = None
                if latest_event.get("review_id"):
                    reviews = await asyncio.to_thread(
                        load_reviews, [latest_event["review_id"]], columns=WORKBENCH_REVIEW_COLUMNS)
                    review = reviews.get(latest_event["review_id"])
                suggested = await suggested_assignee_for(site_id)
                draft = dispatch_draft(latest_event, review, suggested_assignee=suggested)
                if draft is None:  # 事件类型在最新状态已不可派
                    outcomes.append({"event_id": event_id, "status": "skipped", "reason": "not_dispatchable"})
                    continue
                event_after = service.dispatch_order(
                    event_id, title=draft["title"], order_type=draft["order_type"],
                    urgency_type=draft["urgency_type"], issued_types=draft["issued_types"],
                    assignee=draft["assignee"], description=draft["description"], actor=actor)
                platform_result = None
                try:
                    from app.tools.jiangsu.platform_workflow import create_smart_event_dispatch_order

                    platform_result = await create_smart_event_dispatch_order(
                        event_id=event_id,
                        site_id=site_id,
                        site_name=str(event_after.get("site_name") or ""),
                        title=draft["title"],
                        description=draft["description"] or "",
                        urgency_type=draft["urgency_type"] or "Middle",
                        issued_types=draft["issued_types"],
                        order_type=str(event_after.get("platform_order_type") or ""),
                        event_start_time=str(event_after.get("event_start_time")
                                             or event_after.get("latest_occurrence_time") or ""),
                        clue_json=build_clue_json(event_after),
                    )
                    event_after = service.record_platform_dispatch(event_id, platform_result, actor=actor)
                except Exception as exc:  # 平台编排异常不阻断本地派单，与人工派单同口径
                    logger.warning("jiangsu_smart_event_auto_dispatch_platform_failed",
                                   event_id=event_id, error=str(exc))
                push = await dispatch_routing.enqueue_dispatch_push(
                    event=event_after, order_type=draft["order_type"], urgency_type=draft["urgency_type"],
                    assignee=draft["assignee"], title=draft["title"], description=draft["description"],
                    platform_result=platform_result)
                logger.info("jiangsu_smart_event_auto_dispatched", event_id=event_id,
                            platform_order_code=event_after.get("platform_order_code"), push=push)
                outcomes.append({"event_id": event_id, "status": "dispatched",
                                 "platform_result": platform_result, "wechat_push": push})
            except ValueError as exc:
                outcomes.append({"event_id": event_id, "status": "skipped", "reason": str(exc)})
            except Exception as exc:  # noqa: BLE001 - 单事件失败不影响其余
                logger.warning("jiangsu_smart_event_auto_dispatch_failed", event_id=event_id, error=str(exc))
                outcomes.append({"event_id": event_id, "status": "failed", "error": str(exc)})
        return {"status": "success", "candidates": len(targets), "stock_blocked": stock_blocked,
                "dispatched": sum(item.get("status") == "dispatched" for item in outcomes),
                "outcomes": outcomes}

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

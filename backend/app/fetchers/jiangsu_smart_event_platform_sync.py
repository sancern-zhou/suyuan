"""Poll platform work-order progress for dispatched smart events (closed loop).

智能事件人工派单后在平台创建真实工单（platform_order_code）；本抓取器周期性
回查这些工单的节点状态，把处置进展回写到事件审计，工单完成后事件转“已反馈”
并自动排队一次增量 AI 研判，形成 派单 → 平台处置 → 反馈复盘 的闭环；
工单作废时事件回到“待复核”，由人工重新派单或归档。

完结回流不是终点：平台仍可能作废已完结的工单，或更正、撤回现场填报的结论。
所以已完结的工单在限期窗口内继续复查（每天至多一次），把作废、更正、撤回和
退回重做如实追加到操作记录；超出窗口或归档后仅低频复核记忆引用。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import structlog

from app.fetchers.base.fetcher_interface import DataFetcher
from app.tools.jiangsu.alarm_order_feedback import field_result, summarize_alarm_order_feedback
from app.tools.jiangsu.alarm_order_types import platform_order_type_params
from app.tools.jiangsu.fault_diagnosis import (
    _JiangsuAuthenticatedApi,
    JiangsuFaultWorkOrdersTool,
)
from app.tools.jiangsu.platform_workflow import (
    fetch_alarm_order_detail,
    fetch_platform_order,
)

logger = structlog.get_logger(__name__)

_MAX_TRACKED_EVENTS = 50
_API_TIMEOUT_SECONDS = 45
# 已完结工单的复查窗口与最小间隔：窗口内平台作废、更正或撤回都能被追上，之后不再查询。
_POST_FINISH_WATCH_DAYS = 7
_POST_FINISH_RECHECK_HOURS = 24


def _parse_local(value: Any, reference: datetime) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=reference.tzinfo)


def _memory_references() -> set[str]:
    """只复查本任务最新候选和已发布版本的依据。"""
    from app.scheduled_tasks.storage import TaskStorage
    from app.scheduled_tasks.business_memory.storage import BusinessMemoryStorage
    from app.services.jiangsu_smart_event_cases import (
        JIANGSU_SMART_EVENT_TASK_ID, JIANGSU_SMART_EVENT_CASE_SOURCE,
    )

    task = TaskStorage().get(JIANGSU_SMART_EVENT_TASK_ID)
    if (not task or not task.enabled or task.business_memory.mode.value == "off"
            or task.business_memory.source != JIANGSU_SMART_EVENT_CASE_SOURCE):
        return set()
    storage = BusinessMemoryStorage(task)
    latest = max(storage.candidate_versions(), default=0)
    snapshots = [storage.read_published(), storage.read_candidate(latest) if latest else None]
    return {ref["case_id"] for snapshot in snapshots if snapshot
            for entry in snapshot.get("entries", [])
            for kind in ("support", "counter", "different_outcome")
            for ref in entry.get(kind, [])}


class JiangsuSmartEventPlatformSyncFetcher(DataFetcher):
    def __init__(self):
        super().__init__(
            "jiangsu_smart_event_platform_sync",
            "智能事件平台工单状态回流",
            "*/5 * * * *",
        )

    @property
    def _state_path(self) -> Path:
        from app.utils.path_config import get_data_registry

        directory = get_data_registry() / "jiangsu_smart_event_platform_sync"
        directory.mkdir(parents=True, exist_ok=True)
        return directory / "state.json"

    def _read_state(self) -> dict[str, Any]:
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _write_state(self, state: dict[str, Any]) -> None:
        temporary = self._state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        temporary.replace(self._state_path)

    async def _recover_dispatch(self, service, event, started):
        """只读回查。结果不明时绝不重复发起建单。"""
        from app.tools.jiangsu.platform_workflow import resolve_created_alarm_order_code

        code = await asyncio.wait_for(resolve_created_alarm_order_code(
            station_code=str(event["dispatch_station"]), order_type=event["platform_order_type"],
            order_title=event["dispatch_title"][:50], created_after=started.astimezone().replace(tzinfo=None),
            strict=True), timeout=10)
        if not code:
            return None
        return await asyncio.to_thread(
            service.record_platform_dispatch, event["event_id"],
            {"status": "linked", "work_order_code": code, "recovered": True})

    async def fetch_and_store(self) -> dict[str, Any]:
        from app.tools.jiangsu.platform_workflow import platform_writeback_enabled

        if not platform_writeback_enabled():
            return {"success": True, "status": "skipped", "summary": "平台写回开关未开启"}

        from app.services.jiangsu_smart_event import JiangsuSmartEventService
        from app.services.jiangsu_smart_event_cases import platform_order_states

        service = JiangsuSmartEventService()
        store = await service.aload_store()
        now = self._now()
        state = await asyncio.to_thread(self._read_state)
        failures = 0
        try:
            refs = await asyncio.to_thread(_memory_references)
        except Exception:
            logger.exception("jiangsu_case_reference_lookup_failed")
            refs, failures = set(), 1
        pending, watching, protected = [], [], []
        recovered = attempts = 0
        for event in store.get("events", []):
            if not isinstance(event, dict):
                continue
            archived = event.get("archived") or event.get("event_status") == "已归档"
            event_id = str(event.get("event_id") or "")
            if not archived and event.get("dispatch_state") in {"unknown", "submitting"}:
                started = _parse_local(event.get("dispatch_started_at"), now)
                if not started or now - started < timedelta(minutes=2) or attempts >= 5:
                    continue
                attempts += 1
                try:
                    resolved = await self._recover_dispatch(service, event, started)
                except Exception as exc:
                    logger.warning("smart_event_dispatch_recheck_failed", event_id=event_id, error=type(exc).__name__)
                    resolved = None
                if not resolved:
                    failures += 1
                    continue
                event = resolved
                recovered += 1
            code = str(event.get("platform_order_code") or "").strip()
            kind = str(event.get("platform_order_type") or "").strip() or "Fault"
            orders = platform_order_states(event)
            current = orders.get(code.casefold())
            item = (event_id, code, kind, event)
            if not archived and code and not self._has_voided_order(event, code):
                if current is None or current["state"] != "finished":
                    pending.append(item)
                elif self._recheck_due(state.get(code), current["at"], now):
                    watching.append(item)
            if event_id not in refs:
                continue
            for order in orders.values():
                if order["state"] != "finished" or not order["conclusion"]:
                    continue
                number = order["code"]
                if number in (event.get("app_fault_orders") or {}):
                    continue  # APP 故障单走 FaultApprove 详单回查，不能按告警单类型审核。
                if not archived and number.casefold() == code.casefold():
                    at = _parse_local(order["at"], now)
                    if at and now - at <= timedelta(days=_POST_FINISH_WATCH_DAYS):
                        continue
                audit = state.get(number) or {}
                attempted = _parse_local(audit.get("audit_attempt_at"), now)
                if attempted and now - attempted < timedelta(hours=24):
                    continue
                last = _parse_local(audit.get("rechecked_at"), now)
                if last is None or now - last >= timedelta(days=7):
                    protected.append((event_id, number, kind, event))
        protected.sort(key=lambda row: (state.get(row[1]) or {}).get("rechecked_at") or "")
        # 每轮为长期引用预留至多 5 个名额，避免待回流队列持续占满。
        reserved = protected[:5]
        audit_only = {(row[0], row[1]) for row in reserved}
        tracked = (reserved + pending + watching)[:_MAX_TRACKED_EVENTS]
        if not tracked:
            if failures:
                return {"success": False, "status": "failed", "summary": "案例引用或平台派单回查未完成"}
            return {"success": True, "status": "empty", "summary": "无待回流的平台派单事件"}

        api = _JiangsuAuthenticatedApi(source="ops")
        node_names_by_type: dict[str, dict[str, str]] = {}
        synced = 0
        finished = 0
        failed = failures
        rechecked = 0
        for event_id, code, order_type, event in tracked:
            if (event_id, code) in audit_only:
                # 失败仅记录尝试时间，次日重试，不冒充已完成复查。
                state[code] = {**(state.get(code) or {}), "audit_attempt_at": now.isoformat()}
            elif order_type not in node_names_by_type:
                node_names_by_type[order_type] = await self._load_node_names(api, order_type)
            try:
                row = await self._fetch_order_row(api, code, order_type)
            except Exception as exc:
                failed += 1
                logger.warning("jiangsu_smart_event_platform_sync_query_failed",
                               event_id=event_id, work_order_code=code,
                               order_type=order_type, error=str(exc))
                continue
            if row is None:
                failed += 1
                continue
            order_status = str(row.get("orderStatus") or "").strip()
            node_name = node_names_by_type.get(order_type, {}).get(
                str(row.get("currentPoint") or "").strip(), "")
            signature = f"{order_status}|{node_name}"
            previous = (state.get(code) or {}).get("signature")
            if not order_status:
                failed += 1
                continue
            if order_status != "Finish" and signature == previous and (event_id, code) not in audit_only:
                continue
            feedback = None
            attachments = None
            conclusion = ""
            # 已完结过的工单这一次是复查：结论未变不追加记录，详单失败按间隔重试。
            recheck = platform_order_states(event).get(code.casefold(), {}).get("state") == "finished"
            if order_status == "Finish":
                # 完结时读取平台告警工单详单，把现场填报与审核结果写回反馈；
                # 详单失败不落通用完成文案，留待下一轮重试以免丢失真实反馈。
                try:
                    detail = await self._fetch_order_detail(api, code, order_type)
                    self._validate_completed_detail(detail, code, order_type, order_status)
                    conclusion = field_result(detail)
                except Exception as exc:
                    failed += 1
                    logger.warning("jiangsu_smart_event_platform_sync_detail_failed",
                                   event_id=event_id, work_order_code=code, error=str(exc))
                    if recheck and (event_id, code) not in audit_only:
                        state[code] = {**(state.get(code) or {}), "rechecked_at": now.isoformat()}
                    continue
                # 是否追加记录由服务层按内容判定：同一工单、同一结论的完结回流是幂等写入，
                # 结论变了（更正、由有变无的撤回）才追加一条新反馈。
                if self._same_conclusion(event, code, conclusion):
                    state[code] = self._state_entry(signature, row, now)
                    rechecked += 1
                    continue
                parsed = summarize_alarm_order_feedback(detail)
                feedback = parsed.get("feedback") or None
                attachments = parsed.get("attachments") or None
            try:
                if (event_id, code) in audit_only:
                    await asyncio.to_thread(
                        service.record_case_recheck, event_id, code=code, status=order_status,
                        conclusion=conclusion, expected=platform_order_states(event)[code.casefold()],
                    )
                else:
                    await asyncio.to_thread(
                        service.record_platform_order_sync,
                        event_id,
                        work_order_code=code,
                        order_status=order_status,
                        node_name=node_name,
                        feedback=feedback,
                        field_conclusion=conclusion,
                        attachments=attachments,
                    )
            except Exception as exc:
                failed += 1
                logger.warning("jiangsu_smart_event_platform_sync_write_failed",
                               event_id=event_id, work_order_code=code, error=str(exc))
                continue
            state[code] = self._state_entry(signature, row, now)
            synced += 1
            if order_status == "Finish":
                finished += 1
        await asyncio.to_thread(self._write_state, state)
        result = {
            "tracked_events": len(tracked), "recovered_dispatches": recovered,
            "watched_events": len(reserved) + min(len(watching), max(0, _MAX_TRACKED_EVENTS - len(reserved) - len(pending))),
            "rechecked_events": rechecked,
            "synced_events": synced,
            "finished_events": finished,
            "failed_queries": failed,
        }
        logger.info("jiangsu_smart_event_platform_sync_completed", **result)
        return {"success": failed == 0, "status": "success" if synced or not failed else "failed",
                "summary": f"平台工单回流完成：同步 {synced}，完成 {finished}，失败 {failed}",
                **result}

    @staticmethod
    def _now() -> datetime:
        return datetime.now().astimezone()

    @staticmethod
    def _state_entry(signature: str, row: dict[str, Any], now: datetime) -> dict[str, Any]:
        # 完结回流本身就算一次详单核对，所以首条状态即带复查时间，下一轮不会立刻重复查。
        return {"signature": signature, "checked_at": row.get("updateTime") or "",
                "rechecked_at": now.isoformat()}

    @staticmethod
    def _recheck_due(entry: dict[str, Any] | None, finished_at: Any, now: datetime) -> bool:
        """已完结工单只在限期窗口内复查，且间隔不小于 _POST_FINISH_RECHECK_HOURS。"""
        finished = _parse_local(finished_at, now)
        if finished is None or now - finished > timedelta(days=_POST_FINISH_WATCH_DAYS):
            return False
        last = _parse_local((entry or {}).get("rechecked_at"), now)
        return last is None or now - last >= timedelta(hours=_POST_FINISH_RECHECK_HOURS)

    @staticmethod
    def _same_conclusion(event: dict[str, Any], work_order_code: str, conclusion: str) -> bool:
        """平台详单里的现场结论与事件上该工单当前有效结论一致。"""
        from app.services.jiangsu_smart_event_cases import platform_order_states

        current = platform_order_states(event).get(str(work_order_code or "").strip().casefold())
        text = str(conclusion or "").strip() or None
        return bool(current) and current["state"] == "finished" and current["conclusion"] == text

    @staticmethod
    def _validate_completed_detail(detail: dict[str, Any], work_order_code: str,
                                   order_type: str, list_status: str = "") -> None:
        workflow = detail.get("workFlowInfo")
        if not isinstance(workflow, dict):
            raise ValueError("平台工单详单缺少流程信息")
        steps = workflow.get("stepList")
        if not isinstance(steps, list) or not steps:
            raise ValueError("平台完结工单详单缺少流程节点")
        if not any(isinstance(step, dict) and step.get("formCode") != "CreateOrder"
                   and (step.get("orderDetailDto") or {}).get("isSubmit") is not False
                   for step in steps):
            raise ValueError("平台完结工单详单没有已提交的处置节点")
        wo = detail.get("wo") if isinstance(detail.get("wo"), dict) else {}
        actual_code = str(wo.get("workingOrderCode") or "").strip().casefold()
        requested_code = str(work_order_code or "").strip().casefold()
        if actual_code and actual_code != requested_code:
            raise ValueError("平台完结详单工单编号不匹配")
        status = str(wo.get("orderStatus") or wo.get("workFlowStatus") or list_status or "").strip()
        if status and status not in {"Finish", "Completed", "已完成", "已归档"}:
            raise ValueError("平台告警工单详单尚未显示完结")

    @staticmethod
    def _has_voided_order(event: dict[str, Any], work_order_code: str) -> bool:
        """该平台工单已回流过「作废」：不会再有完结反馈（事件已回到待复核），不再跟踪。"""
        code = str(work_order_code or "").strip().casefold()
        if not code:
            return False
        for record in reversed(event.get("operation_records") or []):
            if not isinstance(record, dict) or record.get("action") != "platform_order_sync":
                continue
            details = record.get("details") if isinstance(record.get("details"), dict) else {}
            recorded_code = str(details.get("work_order_code") or "").strip().casefold()
            if details.get("order_status") == "Invalid" and recorded_code == code:
                return True
        return False

    @staticmethod
    async def _fetch_order_detail(
        api: _JiangsuAuthenticatedApi, code: str, order_type: str = "Fault",
    ) -> dict[str, Any]:
        if order_type == "Fault":
            request = fetch_platform_order(code, api=api)
        else:
            request = fetch_alarm_order_detail(code, api=api)
        return await asyncio.wait_for(request, timeout=_API_TIMEOUT_SECONDS)

    @staticmethod
    async def _load_node_names(
        api: _JiangsuAuthenticatedApi, order_type: str = "Fault",
    ) -> dict[str, str]:
        try:
            payload = await asyncio.wait_for(
                api.get(JiangsuFaultWorkOrdersTool._WORKFLOW_PATH, [("Type", order_type)]),
                timeout=_API_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            logger.warning("jiangsu_smart_event_platform_sync_workflow_failed", error=str(exc))
            return {}
        names: dict[str, str] = {}
        for step in (payload.get("result") or {}).get("stepList") or []:
            if isinstance(step, dict) and step.get("guid") and step.get("taskName"):
                names[str(step["guid"]).strip()] = str(step["taskName"]).strip()
        return names

    @staticmethod
    async def _fetch_order_row(
        api: _JiangsuAuthenticatedApi, code: str, order_type: str = "Fault",
    ) -> dict[str, Any] | None:
        payload = await asyncio.wait_for(
            api.get(JiangsuFaultWorkOrdersTool._LIST_PATH, [
                *platform_order_type_params(order_type),
                ("MaxResultCount", "10"),
                ("SkipCount", "0"),
                ("WorkingOrderCode", code),
            ]),
            timeout=_API_TIMEOUT_SECONDS,
        )
        items = (payload.get("result") or {}).get("items") or []
        for row in items:
            if isinstance(row, dict) and \
                    str(row.get("workingOrderCode") or "").strip() == code:
                return row
        return None

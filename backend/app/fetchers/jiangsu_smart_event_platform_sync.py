"""Poll platform work-order progress for dispatched smart events (closed loop).

智能事件人工派单后在平台创建真实工单（platform_order_code）；本抓取器周期性
回查这些工单的节点状态，把处置进展回写到事件审计，工单完成后事件转“已反馈”
并自动排队一次增量 AI 研判，形成 派单 → 平台处置 → 反馈复盘 的闭环；
工单作废时事件回到“待复核”，由人工重新派单或归档。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import structlog

from app.fetchers.base.fetcher_interface import DataFetcher
from app.tools.jiangsu.alarm_order_feedback import summarize_alarm_order_feedback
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

    async def fetch_and_store(self) -> dict[str, Any]:
        from app.tools.jiangsu.platform_workflow import platform_writeback_enabled

        if not platform_writeback_enabled():
            return {"success": True, "status": "skipped", "summary": "平台写回开关未开启"}

        from app.services.jiangsu_smart_event import JiangsuSmartEventService

        service = JiangsuSmartEventService()
        store = await service.aload_store()
        # 按平台工单号跟踪直到写入一次平台完结反馈或工单作废；归档、已回流、已作废的事件不再查询。
        tracked = []
        for event in store.get("events", []):
            if not isinstance(event, dict) or event.get("archived") or event.get("event_status") == "已归档":
                continue
            code = str(event.get("platform_order_code") or "").strip()
            if not code or self._has_platform_feedback(event, code) or self._has_voided_order(event, code):
                continue
            tracked.append((str(event.get("event_id") or ""), code,
                            str(event.get("platform_order_type") or "").strip() or "Fault"))
            if len(tracked) >= _MAX_TRACKED_EVENTS:
                break
        if not tracked:
            return {"success": True, "status": "empty", "summary": "无待回流的平台派单事件"}

        api = _JiangsuAuthenticatedApi(source="ops")
        node_names_by_type: dict[str, dict[str, str]] = {}
        state = self._read_state()
        synced = 0
        finished = 0
        failed = 0
        for event_id, code, order_type in tracked:
            if order_type not in node_names_by_type:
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
            node_name = node_names_by_type[order_type].get(
                str(row.get("currentPoint") or "").strip(), "")
            signature = f"{order_status}|{node_name}"
            previous = (state.get(code) or {}).get("signature")
            if order_status != "Finish" and signature == previous:
                continue
            feedback = None
            attachments = None
            if order_status == "Finish":
                # 完结时读取平台告警工单详单，把现场填报与审核结果写回反馈；
                # 详单失败不落通用完成文案，留待下一轮重试以免丢失真实反馈。
                try:
                    detail = await self._fetch_order_detail(api, code, order_type)
                    self._validate_completed_detail(detail, code, order_type, order_status)
                    parsed = summarize_alarm_order_feedback(detail)
                    feedback = parsed.get("feedback") or None
                    attachments = parsed.get("attachments") or None
                except Exception as exc:
                    failed += 1
                    logger.warning("jiangsu_smart_event_platform_sync_detail_failed",
                                   event_id=event_id, work_order_code=code, error=str(exc))
                    continue
            try:
                await asyncio.to_thread(
                    service.record_platform_order_sync,
                    event_id,
                    work_order_code=code,
                    order_status=order_status,
                    node_name=node_name,
                    feedback=feedback,
                    attachments=attachments,
                )
            except Exception as exc:
                failed += 1
                logger.warning("jiangsu_smart_event_platform_sync_write_failed",
                               event_id=event_id, work_order_code=code, error=str(exc))
                continue
            state[code] = {"signature": signature, "checked_at": row.get("updateTime") or ""}
            synced += 1
            if order_status == "Finish":
                finished += 1
        self._write_state(state)
        result = {
            "tracked_events": len(tracked),
            "synced_events": synced,
            "finished_events": finished,
            "failed_queries": failed,
        }
        logger.info("jiangsu_smart_event_platform_sync_completed", **result)
        return {"success": failed == 0, "status": "success" if synced or not failed else "failed",
                "summary": f"平台工单回流完成：同步 {synced}，完成 {finished}，失败 {failed}",
                **result}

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
    def _has_platform_feedback(event: dict[str, Any], work_order_code: str) -> bool:
        code = str(work_order_code or "").strip().casefold()
        if not code:
            return False
        for record in event.get("operation_records") or []:
            if not isinstance(record, dict) or record.get("action") != "event_feedback":
                continue
            details = record.get("details") if isinstance(record.get("details"), dict) else {}
            recorded_code = str(details.get("work_order_code") or "").strip().casefold()
            if details.get("source") == "platform_sync" and recorded_code == code:
                return True
        return False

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

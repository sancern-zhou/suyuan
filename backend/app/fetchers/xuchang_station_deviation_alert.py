"""Fast station-deviation trigger for the Xuchang Scenario 1 workflow."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

import structlog

from app.fetchers.base.fetcher_interface import DataFetcher
from app.scenarios.xuchang_station_deviation.dispatch import UpwindRoadDispatchBuilder
from app.scenarios.xuchang_station_deviation.episodes import (
    XuchangStationDeviationEpisodeService,
)
from app.scenarios.xuchang_station_deviation.evidence import (
    XuchangStationDeviationEvidenceCollector,
)
from app.scenarios.xuchang_station_deviation.service import (
    EVENT_TYPE,
    XuchangStationDeviationAlertService,
)
from app.scheduled_tasks.models import TaskEvent
from app.utils.path_config import format_agent_path

logger = structlog.get_logger()
EPISODE_CLOSED_EVENT_TYPE = "xuchang.station_deviation.episode_closed"


class XuchangStationDeviationAlertFetcher(DataFetcher):
    def __init__(
        self,
        service: XuchangStationDeviationAlertService | None = None,
        analysis_tool: Any | None = None,
        episode_service: XuchangStationDeviationEpisodeService | None = None,
        evidence_collector: XuchangStationDeviationEvidenceCollector | None = None,
        dispatch_builder: UpwindRoadDispatchBuilder | None = None,
    ) -> None:
        super().__init__(
            name="xuchang_station_deviation_alert_fetcher",
            description="许昌场景一站点空间偏差阈值告警",
            # 中大分钟抓取在每个 5 分钟槽的第 1 分钟启动；本任务在入口
            # 延迟 30 秒，给抓取和入库留出时间（01:30、06:30...）。
            schedule="1-59/5 * * * *",
            version="1.3.0",
        )
        self.service = service or XuchangStationDeviationAlertService()
        # Kept as a compatibility argument for callers; source attribution is
        # intentionally no longer run in the event-driven alert path.
        self.episode_service = episode_service or XuchangStationDeviationEpisodeService()
        self.evidence_collector = evidence_collector or XuchangStationDeviationEvidenceCollector()
        self.dispatch_builder = dispatch_builder or UpwindRoadDispatchBuilder(output_root=self.service.output_root)

    async def _attach_dispatch(self, alert: dict, evidence: dict, scopes: dict) -> None:
        # Share roads/image between factors of the same station and event slot.
        key = (str(alert.get("station_id")), alert.get("occurred_at"))
        try:
            if key not in scopes:
                scopes[key] = await asyncio.to_thread(self.dispatch_builder.build, alert, evidence)
            scope = scopes[key]
        except Exception as exc:
            logger.warning("xuchang_road_dispatch_failed", error_type=type(exc).__name__)
            scope = {"status": "unavailable", "roads": [], "map_status": "unavailable",
                     "reason": "道路范围生成失败，请先核实风向和站点位置", "errors": [type(exc).__name__]}
        guidance = self.dispatch_builder.guidance(alert, scope)
        alert["dispatch_guidance"] = guidance
        evidence["dispatch_guidance"] = guidance
        evidence["upwind_road_scope"] = scope
        for field in ("upwind_road_scope_path", "upwind_road_scope_image_path"):
            if scope.get(field):
                alert[field] = evidence[field] = scope[field]
        evidence["event"] = dict(alert)
        evidence["dispatch_media"] = list(dict.fromkeys(alert[field] for field in (
            "upwind_road_scope_image_path", "multifactor_table_path", "timeseries_chart_path") if alert.get(field)))
        alert["dispatch_media"] = evidence["dispatch_media"]

    @staticmethod
    def _attach_evidence_media(alert: dict, evidence: dict) -> None:
        """Finalize evidence metadata without creating a road-scope map."""
        evidence["event"] = dict(alert)
        media = [
            alert.get("multifactor_table_path"),
            alert.get("timeseries_chart_path"),
        ]
        evidence["dispatch_media"] = list(dict.fromkeys(path for path in media if path))
        alert["dispatch_media"] = evidence["dispatch_media"]

    async def fetch_and_store(self) -> dict[str, Any]:
        await asyncio.sleep(30)
        # service.run() is fully synchronous (no awaits) but slow; keep the
        # event loop responsive while it works in a worker thread.
        result = await asyncio.to_thread(asyncio.run, self.service.run())
        target_hour = datetime.fromisoformat(result["target_hour"])
        closed_episodes = self.episode_service.close_stale(target_hour)
        if result["alerts"] or closed_episodes:
            from app.scheduled_tasks import get_scheduled_task_service

            task_service = get_scheduled_task_service()
            for episode in closed_episodes:
                await task_service.publish_event(TaskEvent(
                    event_id=f"{episode['episode_id']}-closed",
                    event_type=EPISODE_CLOSED_EVENT_TYPE,
                    occurred_at=episode["closed_at"],
                    attributes={
                        "city": episode["city"],
                        "target_pollutant": episode["target_pollutant"],
                        "station_id": episode["station_id"],
                    },
                    payload=episode,
                ))
            analyzable_by_station: dict[str, list[dict[str, Any]]] = {}
            for alert in result["alerts"]:
                # 推送管控（算法文档 §9：冷却升级/防抖恢复/限额/免打扰/合并）
                # 已在 service 推送链完成，能到达这里的告警都是本周期应当
                # 通报的。episode 服务只保留两件事：同一 event_id 重放去重、
                # episode 生命周期记录（含关闭事件）；其自带的 30/60 分钟
                # 通知冷却不再参与通报决策（升级穿透由推送闸门保证）。
                episode_result = self.episode_service.record(alert)
                should_analyze = episode_result["status"] != "duplicate"
                alert["scenario_1_episode"] = {
                    "episode_id": episode_result["episode"]["episode_id"],
                    "status": episode_result["status"],
                    "reason": episode_result.get("reason"),
                    "should_analyze": should_analyze,
                }
                if not should_analyze:
                    continue
                analyzable_by_station.setdefault(str(alert["station_id"]), []).append(alert)

            # 一个站点 episode 内的多个污染物共用一次 Agent 分析，避免同一
            # 站点在同一批次产生多条几乎相同的处置消息。
            for station_id, alerts in analyzable_by_station.items():
                evidences = []
                for alert in alerts:
                    try:
                        evidence = await self.evidence_collector.collect(
                            alert=alert,
                            source_screening={
                                "status": "not_run",
                                "reason": "event alert path reports monitoring facts; upwind enterprise analysis is disabled",
                            },
                        )
                        # Road and static-map dispatch generation was removed
                        # from this event-driven fetcher. Monitoring evidence
                        # remains available for downstream analysis.
                        self._attach_evidence_media(alert, evidence)
                        evidences.append({"alert": alert, "evidence": evidence})
                    except Exception as exc:
                        logger.exception("xuchang_scenario_1_evidence_collection_failed", event_id=alert["event_id"])
                        alert["evidence_collection"] = {"status": "failed", "errors": [{"asset": "evidence_package", "error": str(exc)}]}
                if not evidences:
                    continue
                primary = alerts[0]
                episode_path = self.service.write_episode_evidence_package(
                    station_id=station_id,
                    occurred_at=primary["occurred_at"],
                    alerts=evidences,
                )
                payload = {
                    **primary,
                    "station_episode_alerts": alerts,
                    "evidence_package_path": format_agent_path(episode_path),
                    "station_episode": True,
                }
                event_id = f"xuchang-station-episode-{primary['occurred_at'].replace(':', '').replace('+', '')}-{station_id}"
                await task_service.publish_event(TaskEvent(
                    event_id=event_id,
                    event_type=EVENT_TYPE,
                    occurred_at=primary["occurred_at"],
                    attributes={
                        "city": primary["city"],
                        "target_pollutant": primary["target_pollutant"],
                        "station_id": station_id,
                        "station_name": primary.get("station_name") or station_id,
                        # 本批通报覆盖的全部 episode（同站多因子共用一条通报）。
                        # 事件属性随任务结果 extra 原样落库，快照按它把通报正文回挂到告警行。
                        "episode_ids": [
                            item["scenario_1_episode"]["episode_id"] for item in alerts
                        ],
                    },
                    payload=payload,
                ))
        result["closed_episodes"] = closed_episodes
        logger.info("xuchang_station_deviation_alert_completed", alert_count=len(result["alerts"]), target_hour=result["target_hour"])
        return result

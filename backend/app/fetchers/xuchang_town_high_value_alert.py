"""乡镇/办事处小时高值分两轮推送，避免省控站拖慢首轮提醒。

- 早报（每小时 :07）：只用乡镇+办事处小时值判定，截图只开这两层，约 :08 到群；
- 省控补报（每小时 :19 触发、约 :20 到群）：省控站 :17 入库后等 :19 快照
  切到当前小时再截图，只推早报没发过的站（省控或早报因站数不足跳过的站），
  没有新增就静默。

两轮截图都只允许展示目标小时的数据：快照里时间不匹配的图层直接不画，省控
补报还要求省控图层必须已更新到目标小时，绝不把上一小时点位混进当前小时地图。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any, Callable

import structlog

from app.db.repositories.weather_repo import WeatherRepository
from app.fetchers.base.fetcher_interface import DataFetcher
from app.scenarios.xuchang_station_deviation.wechat_push_queue import enqueue_wechat_message

from app.scenarios.xuchang_town_high_value import screenshot
from app.scenarios.xuchang_town_high_value.config import HighValueConfig
from app.scenarios.xuchang_town_high_value.detector import detect_high_value_groups
from app.scenarios.xuchang_town_high_value.message import render_message
from app.scenarios.xuchang_town_high_value.repository import TownHourRepository
from app.scenarios.xuchang_town_high_value.state import AlertStateStore
from app.scenarios.xuchang_town_high_value.weather import load_weather_evidence

logger = structlog.get_logger()

EARLY = "early"
SHENGKONG = "shengkong"

_PHASE_DEFAULTS: dict[str, dict[str, Any]] = {
    EARLY: {
        "name": "xuchang_town_high_value_alert_fetcher",
        # 乡镇小时 :05:01 入库、办事处 :03 入库；:06 大屏快照出当前小时乡镇/办事处图层。
        # :07 触发，截图约 75 秒，约 :08 写入推送队列。
        "schedule": "7 * * * *",
        "description": "乡镇/办事处站PM2.5/PM10轻度门槛连续高值、相对区县离群时早报（不等省控）",
        "layers": ["townships", "office"],
        "include_shengkong": False,
        "dedupe_sent_stations": False,
        "group_suffix": "-early",
        "capture_wait_seconds": 0,
        "required_layers": ["townships"],
    },
    SHENGKONG: {
        "name": "xuchang_town_high_value_shengkong_fetcher",
        # 省控 :17:02 入库；:19 触发并等待 :19 快照写入当前小时省控后再截图，
        # 约 :20 到群；:19 与 ssfb :20 城市波、:18 区县波错开。
        "schedule": "19 * * * *",
        "description": "接入省控后的高值补报：只推早报未发过的站（含省控及早报未覆盖站），无新增则静默",
        "layers": ["townships", "office", "shengkong"],
        "include_shengkong": True,
        # 早报已发过的站不重复；禹州等早报因站数不足跳过的办事处站会在这一轮补上。
        "dedupe_sent_stations": True,
        "group_suffix": "-late",
        "capture_wait_seconds": 150,
        "required_layers": ["townships", "shengkong"],
    },
}


def _drop_sent_stations(
    groups: list[dict[str, Any]], hour: datetime, state: AlertStateStore
) -> list[dict[str, Any]]:
    """补报只保留早报还没发过的站；区县参照基线仍用完整 rows 计算。"""
    hour_key = f"{hour:%Y%m%d%H}"
    cache: dict[str, set[str]] = {}
    filtered: list[dict[str, Any]] = []
    for group in groups:
        sent = cache.get(group["pollutant"])
        if sent is None:
            sent = state.sent_station_ids(hour_key, group["pollutant"])
            cache[group["pollutant"]] = sent
        alerts = [item for item in group["alerts"] if item["station_id"] not in sent]
        if not alerts:
            continue
        stations = [item for item in group["stations"] if item["station_id"] not in sent]
        filtered.append({**group, "alerts": alerts, "stations": stations})
    return filtered


def _alert_scope(group: dict[str, Any], phase: str) -> str:
    if phase != SHENGKONG:
        return phase
    if all(item.get("station_type") == "shengkong" for item in group["alerts"]):
        return SHENGKONG
    return "supplement"


class XuchangTownHighValueAlertFetcher(DataFetcher):
    def __init__(
        self,
        *,
        phase: str = EARLY,
        repository: Any | None = None,
        weather_repository: Any | None = None,
        state: AlertStateStore | None = None,
        capture: Callable[..., str] | None = None,
        message_renderer: Callable[..., Any] = render_message,
        enqueue: Callable[..., Any] = enqueue_wechat_message,
        config: HighValueConfig | None = None,
        now_factory: Callable[[], datetime] = datetime.now,
    ) -> None:
        if phase not in _PHASE_DEFAULTS:
            raise ValueError(f"unknown town high value phase: {phase}")
        defaults = _PHASE_DEFAULTS[phase]
        super().__init__(
            name=defaults["name"],
            description=defaults["description"],
            schedule=defaults["schedule"],
            version="1.1.0",
        )
        self.phase = phase
        self.include_shengkong = bool(defaults["include_shengkong"])
        self.dedupe_sent_stations = bool(defaults["dedupe_sent_stations"])
        self.capture_layers = list(defaults["layers"])
        self.capture_wait_seconds = float(defaults["capture_wait_seconds"])
        self.capture_required_layers = list(defaults["required_layers"])
        self.group_suffix = str(defaults["group_suffix"])
        self.repository = repository or TownHourRepository()
        self.weather_repository = weather_repository or WeatherRepository()
        self.state = state or AlertStateStore()
        self.capture = capture or screenshot.capture_township_hour_map
        self.message_renderer = message_renderer
        self.enqueue = enqueue
        self.config = config or HighValueConfig.from_env()
        self.now_factory = now_factory

    async def fetch_and_store(self) -> dict[str, Any]:
        now = self.now_factory()
        try:
            rows = await self.repository.latest_rows(
                now=now, include_shengkong=self.include_shengkong
            )
        except Exception as exc:
            logger.warning("town_high_value_query_failed", error=str(exc))
            return {"status": "no_data", "error": str(exc), "sent": 0}
        hour, groups = detect_high_value_groups(rows, config=self.config)
        if self.dedupe_sent_stations and hour is not None:
            groups = _drop_sent_stations(groups, hour, self.state)
        # 两轮使用不同 group_id，早报与补报互不覆盖；补报无新增站时为空、保持静默。
        groups = [
            {
                **group,
                "group_id": f"{group['group_id']}{self.group_suffix}",
                "alert_scope": _alert_scope(group, self.phase),
            }
            for group in groups
        ]
        if hour is None:
            return {"status": "no_data", "sent": 0}
        # 只处理刚入库的完整小时；补跑旧数据/迟到任务不重复翻旧账。
        if now - timedelta(hours=self.config.latest_hour_max_age_hours) > hour:
            return {"status": "stale", "hour": hour.isoformat(), "sent": 0}
        day = now.strftime("%Y-%m-%d")
        hour_key = f"{hour:%Y%m%d%H}"
        # 同小时重跑保持幂等；设备异常单独放行。高值冷却改为逐站判断，
        # 避免告警站组合变化时整组重新计时导致同一站反复外发。
        groups = [
            group for group in groups
            if not self.state.already_sent(group["group_id"])
            or any(item["equipment_suspected"] for item in group["alerts"])
        ]
        # 同小时同站等级始终参与跨因子去重；补报额外按区县级去重。
        sent_station_levels = self.state.sent_station_levels(hour_key)
        sent_county_levels = (
            self.state.sent_county_levels(hour_key) if self.phase == SHENGKONG else {}
        )
        weather_loaded = False
        weather: dict[str, Any] = {}
        sent = 0
        equipment_sent = 0
        failed_groups = 0
        cooled_down = 0
        processed = False
        for group in groups:
            processed = True
            equipment_items = []
            equipment_cooled = False
            for item in group["alerts"]:
                if not item["equipment_suspected"]:
                    continue
                cooldown_key = f"equipment::{item['station_id']}::{group['pollutant']}"
                if self.state.in_cooldown(
                    cooldown_key, now, hours=self.config.equipment_cooldown_hours
                ):
                    equipment_cooled = True
                    continue
                equipment_items.append((item, cooldown_key))
            cooled_down += int(equipment_cooled)
            stations = group["stations"]
            # 区域性大范围污染沿用既有口径：不推送单站高值（设备异常仍单独发）。
            if not equipment_items and group["out_of_scope"] and stations:
                self.state.record(group["group_id"], "regional_pollution_skipped", {
                    "station_count": len(stations),
                    "station_ids": [item["station_id"] for item in stations],
                })
                continue
            pollutant = group["pollutant"]
            eligible: list[dict[str, Any]] = []
            skipped_cooldown = skipped_same_hour = skipped_quota = 0
            same_hour_ids: list[str] = []
            quota_ids: list[str] = []
            for item in stations:
                station_id = str(item["station_id"])
                county = str(item.get("county_name") or "").strip()
                level = int(item.get("level") or 0)
                if self.state.in_cooldown(
                    f"high_value::{station_id}::{pollutant}", now,
                    hours=self.config.high_value_cooldown_hours,
                ):
                    skipped_cooldown += 1
                    continue
                if level <= sent_station_levels.get(station_id, -1):
                    skipped_same_hour += 1
                    same_hour_ids.append(station_id)
                    continue
                if county and self.phase == SHENGKONG and level <= sent_county_levels.get(county, -1):
                    skipped_same_hour += 1
                    same_hour_ids.append(station_id)
                    continue
                if self.state.push_count(day, "stations", station_id) >= self.config.site_daily_quota:
                    skipped_quota += 1
                    quota_ids.append(station_id)
                    continue
                if county and self.state.push_count(day, "counties", county) >= self.config.county_daily_quota:
                    skipped_quota += 1
                    quota_ids.append(station_id)
                    continue
                eligible.append(item)
            cooled_down += skipped_cooldown
            if not equipment_items and not eligible:
                if skipped_cooldown:
                    self.state.record(group["group_id"], "cooldown_skipped", {
                        "equipment": equipment_cooled, "station_count": skipped_cooldown,
                    })
                elif skipped_same_hour:
                    self.state.record(group["group_id"], "same_hour_skipped", {
                        "station_ids": same_hour_ids,
                    })
                elif skipped_quota:
                    self.state.record(group["group_id"], "quota_skipped", {
                        "station_ids": quota_ids,
                    })
                continue
            try:
                # 同因子设备异常与普通高值共用对应小时地图；截图失败不推送。
                media = await asyncio.to_thread(
                    self.capture, hour, [group], rows, self.capture_layers,
                    self.phase, self.capture_wait_seconds, self.capture_required_layers,
                )
                if not media:
                    raise RuntimeError("empty screenshot path")
            except Exception as exc:
                failed_groups += 1
                self.state.record(group["group_id"], "screenshot_failed", {"error": str(exc)})
                logger.warning("town_high_value_screenshot_failed", pollutant=group["pollutant"], error=str(exc))
                continue
            for item, cooldown_key in equipment_items:
                equipment_id = f"{group['group_id']}-equipment-{item['station_id']}"
                if self.state.already_sent(equipment_id):
                    continue
                county = item.get("county_name")
                if not county:
                    self.state.record(equipment_id, "missing_county", {
                        "station_id": item["station_id"], "station_name": item["station_name"],
                    })
                    logger.warning("town_high_value_equipment_county_missing", station=item["station_name"])
                    continue
                message = (
                    f"【乡镇高值提醒】{item['station_name']}站点{group['pollutant']}实时小时浓度为"
                    f"{item['value']:g}微克/立方米，浓度显示异常，"
                    f"请{county}核实数据异常原因，并及时反馈。"
                )
                record = self.enqueue(
                    "town_high_value", message, media=[media],
                    metadata={"group_id": equipment_id, "hour": hour.isoformat(),
                              "pollutant": group["pollutant"], "station_ids": item["station_id"],
                              "alert_kind": "equipment_anomaly"},
                )
                self.state.record(equipment_id, "sent", {
                    "station_ids": [item["station_id"]], "reason": item["equipment_reason"],
                    "message_id": (record or {}).get("id"),
                })
                self.state.mark_cooldown(cooldown_key, now, {
                    "station_id": item["station_id"], "pollutant": group["pollutant"],
                })
                equipment_sent += 1
            if not eligible:
                continue
            if self.state.already_sent(group["group_id"]):
                continue
            if not weather_loaded:
                weather = await load_weather_evidence(
                    self.weather_repository, hour,
                    lookback_hours=self.config.weather_lookback_hours,
                )
                weather_loaded = True
            render_group = {
                **group,
                "stations": eligible,
                "alert_scope": _alert_scope({**group, "alerts": eligible}, self.phase),
            }
            message = await self.message_renderer(render_group, weather)
            record = self.enqueue(
                "town_high_value",
                message,
                media=[media],
                metadata={
                    "group_id": group["group_id"],
                    "hour": hour.isoformat(),
                    "pollutant": pollutant,
                    "station_ids": ",".join(item["station_id"] for item in eligible),
                },
            )
            station_levels = {
                str(item["station_id"]): int(item.get("level") or 0) for item in eligible
            }
            county_levels: dict[str, int] = {}
            for item in eligible:
                county = str(item.get("county_name") or "").strip()
                if county:
                    county_levels[county] = max(
                        county_levels.get(county, -1), int(item.get("level") or 0)
                    )
            self.state.record(group["group_id"], "sent", {
                "station_ids": [item["station_id"] for item in eligible],
                "station_levels": station_levels,
                "county_levels": county_levels,
                "message_id": (record or {}).get("id"),
            })
            for item in eligible:
                station_id = str(item["station_id"])
                level = int(item.get("level") or 0)
                self.state.mark_cooldown(f"high_value::{station_id}::{pollutant}", now, {
                    "station_id": station_id, "pollutant": pollutant,
                })
                self.state.increment_push(day, "stations", station_id)
                sent_station_levels[station_id] = max(
                    sent_station_levels.get(station_id, -1), level
                )
            for county, level in county_levels.items():
                self.state.increment_push(day, "counties", county)
                sent_county_levels[county] = max(sent_county_levels.get(county, -1), level)
            sent += 1
        if not processed:
            return {"status": "no_alert_or_duplicate", "phase": self.phase, "hour": hour.isoformat(), "sent": 0, "equipment_sent": 0, "cooled_down": 0}
        return {
            "status": "completed", "phase": self.phase, "hour": hour.isoformat(),
            "sent": sent, "equipment_sent": equipment_sent,
            "failed_groups": failed_groups, "cooled_down": cooled_down,
            "layers": list(self.capture_layers),
        }

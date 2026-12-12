"""同小时同组幂等与检测/过滤/入队状态流水（原子 JSON 文件）。"""

from __future__ import annotations

import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.utils.path_config import get_data_registry


class AlertStateStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or get_data_registry() / "xuchang_town_high_value"
        self.path = self.root / "state.json"

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def already_sent(self, group_id: str) -> bool:
        return (self._load().get("sent") or {}).get(group_id) is not None

    def sent_station_ids(self, hour_key: str, pollutant: str) -> set[str]:
        """返回同一小时同因子已入队过提醒的站点，供补报去重。"""
        prefix = f"{hour_key}-{pollutant}"
        ids: set[str] = set()
        for group_id, entry in (self._load().get("sent") or {}).items():
            if not str(group_id).startswith(prefix):
                continue
            raw = (entry or {}).get("station_ids") or []
            if isinstance(raw, str):
                raw = [raw]
            ids.update(str(item) for item in raw if item)
        return ids

    def sent_station_levels(self, hour_key: str) -> dict[str, int]:
        """同一小时已推送站点的最高污染等级，供同站跨因子去重。"""
        levels: dict[str, int] = {}
        for group_id, entry in (self._load().get("sent") or {}).items():
            if not str(group_id).startswith(hour_key):
                continue
            for station_id, level in ((entry or {}).get("station_levels") or {}).items():
                try:
                    levels[station_id] = max(levels.get(station_id, -1), int(level))
                except (TypeError, ValueError):
                    continue
        return levels

    def sent_county_levels(self, hour_key: str) -> dict[str, int]:
        """同一小时已推送区县的最高污染等级，供补报同区县去重。"""
        levels: dict[str, int] = {}
        for group_id, entry in (self._load().get("sent") or {}).items():
            if not str(group_id).startswith(hour_key):
                continue
            for county, level in ((entry or {}).get("county_levels") or {}).items():
                try:
                    levels[county] = max(levels.get(county, -1), int(level))
                except (TypeError, ValueError):
                    continue
        return levels

    def push_count(self, day: str, scope: str, key: str) -> int:
        bucket = (self._load().get("quota") or {}).get(day) or {}
        return int((bucket.get(scope) or {}).get(key, 0))

    def increment_push(self, day: str, scope: str, key: str) -> None:
        data = self._load()
        bucket = data.setdefault("quota", {}).setdefault(day, {})
        counters = bucket.setdefault(scope, {})
        counters[key] = int(counters.get(key, 0)) + 1
        self._save(data)

    def in_cooldown(self, cooldown_key: str, now: datetime, *, hours: int) -> bool:
        """按站点、因子和提醒类型判断冷却；只在实际入队后记录冷却水位。"""
        entry = (self._load().get("cooldowns") or {}).get(cooldown_key)
        if not entry:
            return False
        try:
            sent_at = datetime.fromisoformat(str(entry["sent_at"]))
            # 定时器使用本地无时区时间，水位统一显式标记为 UTC；两类输入均可比较。
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)
            if sent_at.tzinfo is None:
                sent_at = sent_at.replace(tzinfo=timezone.utc)
            return now.astimezone(timezone.utc) - sent_at < timedelta(hours=hours)
        except (KeyError, TypeError, ValueError):
            return False

    def mark_cooldown(self, cooldown_key: str, now: datetime, detail: dict[str, Any] | None = None) -> None:
        data = self._load()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        data.setdefault("cooldowns", {})[cooldown_key] = {
            "sent_at": now.astimezone(timezone.utc).isoformat(),
            **(detail or {}),
        }
        self._save(data)

    def record(self, group_id: str, status: str, detail: dict[str, Any] | None = None) -> None:
        data = self._load()
        history = data.setdefault("history", [])
        entry = {
            "group_id": group_id,
            "status": status,
            "at": datetime.now(timezone.utc).isoformat(),
            **(detail or {}),
        }
        history.append(entry)
        data["history"] = history[-1000:]
        if status == "sent":
            data.setdefault("sent", {})[group_id] = entry
        self._save(data)

    def _save(self, data: dict[str, Any]) -> None:
        quota = data.get("quota")
        if isinstance(quota, dict) and len(quota) > 10:
            for old_day in sorted(quota)[:-10]:
                quota.pop(old_day, None)
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.root, delete=False) as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            temporary = Path(handle.name)
        temporary.replace(self.path)

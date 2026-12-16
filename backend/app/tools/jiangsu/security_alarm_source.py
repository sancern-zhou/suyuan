"""Read-only access to the Jiangsu ops source video-security alarm table.

``opa_product_data.dbo.VDO_Alarm`` keeps one row per video-security alarm
(FaceStrange / BehavioralAnalysis) with a signed snapshot URL.  The source
table has no city/district/operation-unit/device-name columns; device names
come from ``dbo.VDO_Equipment`` joined by ``CameraIndexCode = indexCode``
(only safe columns are selected, never the credential columns there).

Queries are fixed-parameter T-SQL executed in a worker thread; downloads use
``httpx.AsyncClient`` after the database lookup has already moved off the
event loop.  Images are cached under the data registry so the web process can
serve them on demand without depending on the signed URL lifetime.
"""

from __future__ import annotations

import asyncio
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from app.utils.path_config import get_data_registry

SOURCE_DATABASE = "opa_product_data"
SOURCE_TABLE = "dbo.VDO_Alarm"
MAX_ALARM_RECORDS = 500
MAX_PREFETCH_IMAGES = 20
IMAGE_MAX_BYTES = 8 * 1024 * 1024
IMAGE_TIMEOUT_SECONDS = 8.0
CONNECT_TIMEOUT_SECONDS = 15
DEFAULT_STATEMENT_TIMEOUT_SECONDS = 30
DEFAULT_MAX_CONCURRENCY = 4
DEFAULT_ACQUIRE_TIMEOUT_SECONDS = 5.0

EVENT_TYPE_LABELS = {
    "FaceStrange": "人脸抓拍告警",
    "BehavioralAnalysis": "行为分析告警",
}

_SEMAPHORE_LOCK = threading.Lock()
_SOURCE_SEMAPHORES: dict[tuple[str, int], threading.BoundedSemaphore] = {}

_ALARM_SQL = """
SELECT TOP (?)
    a.Id, a.UniqueCode, a.EventType, a.EventTypeReal, a.AlarmTime, a.AlarmEndTime,
    a.StationCode, a.EventId, a.CameraIndexCode, a.ImageUrl, a.IsFilter,
    a.ProcessResult, a.ProcessUserId, a.ProcessUserName, a.DealTime,
    e.Name AS CameraName, e.Type AS CameraType
FROM dbo.VDO_Alarm a
LEFT JOIN dbo.VDO_Equipment e ON e.indexCode = a.CameraIndexCode
WHERE a.StationCode = ? AND a.AlarmTime >= ? AND a.AlarmTime <= ?
ORDER BY a.AlarmTime ASC, a.Id ASC
"""

_IMAGE_URL_SQL = "SELECT TOP 1 ImageUrl FROM dbo.VDO_Alarm WHERE Id = ?"


class SecurityAlarmSourceUnavailable(RuntimeError):
    """Source server is not configured for the dedicated ops database."""


class SecurityAlarmSourceError(RuntimeError):
    """Source query failed or returned an unexpected result."""


class SecurityAlarmImageError(RuntimeError):
    """Snapshot image is missing, invalid, or could not be downloaded."""


def security_alarm_media_dir() -> Path:
    """Shared cache directory for downloaded video-security snapshots."""
    return get_data_registry() / "jiangsu_smart_events" / "video_media"


def _positive_setting(settings: Any, name: str, default: float) -> float:
    try:
        value = float(getattr(settings, name, default))
    except (TypeError, ValueError) as exc:
        raise SecurityAlarmSourceError(f"{name.upper()} 必须是正数") from exc
    if value <= 0:
        raise SecurityAlarmSourceError(f"{name.upper()} 必须是正数")
    return value


def _source_slot(settings: Any):
    max_concurrency = int(
        _positive_setting(settings, "sqlserver_query_max_concurrency", DEFAULT_MAX_CONCURRENCY)
    )
    acquire_timeout = _positive_setting(
        settings, "sqlserver_query_acquire_timeout_seconds", DEFAULT_ACQUIRE_TIMEOUT_SECONDS
    )
    database = str(getattr(settings, "ops_sqlserver_database", "") or SOURCE_DATABASE).strip()
    with _SEMAPHORE_LOCK:
        semaphore = _SOURCE_SEMAPHORES.setdefault(
            (database.casefold(), max_concurrency),
            threading.BoundedSemaphore(max_concurrency),
        )
    if not semaphore.acquire(timeout=acquire_timeout):
        raise SecurityAlarmSourceError(
            f"等待安防告警源库并发槽超过 {acquire_timeout:g} 秒"
        )
    return semaphore


def _format_time(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    text = str(value).strip()
    return text or None


def _db_time(value: str, label: str) -> datetime:
    text = str(value or "").strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError as exc:
        raise SecurityAlarmSourceError(f"{label} 时间格式无效：{text or '<空>'}") from exc


def _http_url(value: Any) -> str | None:
    text = str(value or "").strip()
    return text if text.startswith(("http://", "https://")) else None


def _image_extension(data: bytes, content_type: str = "") -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _public_row(raw: dict[str, Any], *, station_code: str, image_url: str | None) -> dict[str, Any]:
    event_type = str(raw.get("EventType") or "").strip()
    return {
        "id": raw.get("Id"),
        "alarm_id": raw.get("Id"),
        "event_id": str(raw.get("EventId") or "").strip(),
        "event_type": event_type,
        "event_type_real": str(raw.get("EventTypeReal") or "").strip(),
        "event_type_label": EVENT_TYPE_LABELS.get(event_type, event_type or "安防告警"),
        "captured_at": _format_time(raw.get("AlarmTime")),
        "end_time": _format_time(raw.get("AlarmEndTime")),
        "station_code": str(raw.get("StationCode") or station_code).strip(),
        "unique_code": str(raw.get("UniqueCode") or "").strip(),
        "camera_index_code": str(raw.get("CameraIndexCode") or "").strip(),
        "camera_name": str(raw.get("CameraName") or "").strip(),
        "camera_type": str(raw.get("CameraType") or "").strip(),
        "process_result": str(raw.get("ProcessResult") or "").strip(),
        "process_user_name": str(raw.get("ProcessUserName") or "").strip(),
        "is_filter": bool(raw.get("IsFilter")) if raw.get("IsFilter") is not None else None,
        "image_available": bool(image_url),
        "_image_url": image_url,
    }


class JiangsuSecurityAlarmSource:
    """Fixed-query source reader + on-demand snapshot image cache."""

    def __init__(
        self,
        *,
        media_dir: Path | None = None,
        http_timeout: float = IMAGE_TIMEOUT_SECONDS,
        max_image_bytes: int = IMAGE_MAX_BYTES,
    ) -> None:
        self._media_dir = Path(media_dir) if media_dir is not None else None
        self.http_timeout = http_timeout
        self.max_image_bytes = max_image_bytes

    @property
    def media_dir(self) -> Path:
        return self._media_dir if self._media_dir is not None else security_alarm_media_dir()

    @staticmethod
    def _settings() -> Any:
        try:
            from config.settings import Settings
        except Exception as exc:  # noqa: BLE001
            raise SecurityAlarmSourceUnavailable(f"无法加载服务配置：{exc}") from exc
        try:
            settings = Settings()
        except Exception as exc:  # noqa: BLE001
            raise SecurityAlarmSourceUnavailable(f"无法加载服务配置：{exc}") from exc
        if not bool(getattr(settings, "ops_sqlserver_configured", False)):
            raise SecurityAlarmSourceUnavailable(
                "未配置 OPS_SQLSERVER_* 专用源库，无法查询安防告警"
            )
        database = str(getattr(settings, "ops_sqlserver_database", "") or "").strip()
        if database.casefold() != SOURCE_DATABASE.casefold():
            raise SecurityAlarmSourceUnavailable(
                f"OPS_SQLSERVER_DATABASE 必须为 {SOURCE_DATABASE}，当前为 {database or '<空>'}"
            )
        return settings

    @staticmethod
    def _connect(settings: Any):
        try:
            import pyodbc
        except Exception as exc:  # noqa: BLE001
            raise SecurityAlarmSourceError(f"pyodbc 不可用：{exc}") from exc
        connection_string = str(settings.ops_sqlserver_connection_string or "").strip()
        if not connection_string:
            raise SecurityAlarmSourceError("ops_sqlserver_connection_string 未配置")
        try:
            connection = pyodbc.connect(connection_string, timeout=CONNECT_TIMEOUT_SECONDS)
        except Exception as exc:  # noqa: BLE001
            raise SecurityAlarmSourceError(f"连接源库失败：{exc}") from exc
        try:
            connection.timeout = int(
                _positive_setting(settings, "sqlserver_query_timeout_seconds", DEFAULT_STATEMENT_TIMEOUT_SECONDS)
            )
        except Exception:
            try:
                connection.close()
            finally:
                raise
        return connection

    async def fetch_window(
        self,
        station_code: str,
        start_time: str,
        end_time: str,
        *,
        limit: int = MAX_ALARM_RECORDS,
    ) -> dict[str, Any]:
        """Return security alarm rows for one station and time window."""
        return await asyncio.to_thread(
            self._fetch_window_sync, str(station_code or "").strip(),
            str(start_time or "").strip(), str(end_time or "").strip(), int(limit),
        )

    def _fetch_window_sync(
        self, station_code: str, start_time: str, end_time: str, limit: int
    ) -> dict[str, Any]:
        if not station_code:
            raise SecurityAlarmSourceError("缺少站点编码")
        if limit < 1:
            raise SecurityAlarmSourceError("limit 必须为正整数")
        settings = self._settings()
        start = _db_time(start_time, "start_time")
        end = _db_time(end_time, "end_time")
        connection = None
        cursor = None
        semaphore = _source_slot(settings)
        try:
            connection = self._connect(settings)
            cursor = connection.cursor()
            cursor.execute(_ALARM_SQL, [limit + 1, station_code, start, end])
            columns = [description[0] for description in cursor.description]
            raw_rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
        except (SecurityAlarmSourceUnavailable, SecurityAlarmSourceError):
            raise
        except Exception as exc:  # noqa: BLE001
            raise SecurityAlarmSourceError(f"安防告警查询失败：{exc}") from exc
        finally:
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                try:
                    if connection is not None:
                        connection.close()
                finally:
                    semaphore.release()
        truncated = len(raw_rows) > limit
        raw_rows = raw_rows[:limit]
        rows = []
        for raw in raw_rows:
            url = _http_url(raw.get("ImageUrl"))
            rows.append(_public_row(raw, station_code=station_code, image_url=url))
        return {
            "available": True,
            "rows": rows,
            "truncated": truncated,
            "limit": limit,
            "station_code": station_code,
            "time_range": [start_time, end_time],
        }

    async def fetch_image_url(self, alarm_id: int) -> str | None:
        return await asyncio.to_thread(self._fetch_image_url_sync, int(alarm_id))

    def _fetch_image_url_sync(self, alarm_id: int) -> str | None:
        settings = self._settings()
        connection = None
        cursor = None
        semaphore = _source_slot(settings)
        try:
            connection = self._connect(settings)
            cursor = connection.cursor()
            cursor.execute(_IMAGE_URL_SQL, [alarm_id])
            row = cursor.fetchone()
            return _http_url(row[0]) if row is not None else None
        except (SecurityAlarmSourceUnavailable, SecurityAlarmSourceError):
            raise
        except Exception as exc:  # noqa: BLE001
            raise SecurityAlarmSourceError(f"查询安防告警图片地址失败：{exc}") from exc
        finally:
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                try:
                    if connection is not None:
                        connection.close()
                finally:
                    semaphore.release()

    def _cached_image_path(self, alarm_id: int) -> Path | None:
        directory = self.media_dir
        if not directory.is_dir():
            return None
        for suffix in ("jpg", "png", "gif", "webp"):
            path = directory / f"{alarm_id}.{suffix}"
            if path.is_file() and path.stat().st_size > 0:
                return path
        return None

    async def ensure_image(self, alarm_id: int, *, image_url: str | None = None) -> Path:
        """Return a local cached snapshot for ``alarm_id``, downloading if needed."""
        alarm_id = int(alarm_id)
        cached = await asyncio.to_thread(self._cached_image_path, alarm_id)
        if cached is not None:
            return cached
        url = _http_url(image_url)
        if not url:
            url = await self.fetch_image_url(alarm_id)
        if not url:
            raise SecurityAlarmImageError("该安防告警没有可用的抓拍图片地址")
        return await self._download_image(alarm_id, url)

    async def _download_image(self, alarm_id: int, url: str) -> Path:
        try:
            import httpx
        except Exception as exc:  # noqa: BLE001
            raise SecurityAlarmImageError(f"httpx 不可用：{exc}") from exc
        try:
            timeout = httpx.Timeout(self.http_timeout)
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                async with client.stream(
                    "GET", url, headers={"User-Agent": "Mozilla/5.0 (compatible; SuyuanEvidence/1.0)"}
                ) as response:
                    if response.status_code != 200:
                        raise SecurityAlarmImageError(
                            f"图片下载失败：HTTP {response.status_code}"
                        )
                    content_type = str(response.headers.get("content-type") or "").lower()
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in response.aiter_bytes(65536):
                        size += len(chunk)
                        if size > self.max_image_bytes:
                            raise SecurityAlarmImageError(
                                f"图片超过大小上限 {self.max_image_bytes} 字节"
                            )
                        chunks.append(chunk)
        except SecurityAlarmImageError:
            raise
        except Exception as exc:  # noqa: BLE001 - do not leak signed image URLs in logs
            name = type(exc).__name__
            message = "图片下载超时" if "timeout" in name.lower() else f"图片下载失败（{name}）"
            raise SecurityAlarmImageError(message) from exc
        data = b"".join(chunks)
        if not data:
            raise SecurityAlarmImageError("图片下载结果为空")
        extension = _image_extension(data, content_type)
        if extension is None:
            raise SecurityAlarmImageError("图片下载结果不是有效图片")
        path = self.media_dir / f"{alarm_id}.{extension}"

        def _write() -> None:
            directory = self.media_dir
            directory.mkdir(parents=True, exist_ok=True)
            temporary = directory / f".{alarm_id}.{uuid.uuid4().hex}.tmp"
            try:
                temporary.write_bytes(data)
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)

        await asyncio.to_thread(_write)
        return path

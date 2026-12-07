"""Audit window calculation for operations work order review."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


DEFAULT_TIMEZONE = "Asia/Shanghai"
DEFAULT_ANCHOR_WEEKDAY = 0  # Monday=0：自然周锚点，周一运行审核上上周完整周
DEFAULT_FINISH_START_OFFSET_DAYS = 14
DEFAULT_FINISH_END_OFFSET_DAYS = 7
DEFAULT_MERGE_MONTH_END = True


@dataclass(frozen=True)
class AuditWindow:
    preset: str
    anchor_time: str
    create_time_start: str
    create_time_end: str
    order_statuses: list[str]
    timezone: str
    finish_time_start: str = ""
    finish_time_end: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def calculate_weekly_created_window(
    *,
    now: datetime | None = None,
    timezone: str = DEFAULT_TIMEZONE,
    anchor_weekday: int = DEFAULT_ANCHOR_WEEKDAY,
    created_start_offset_days: int = 14,
    created_end_offset_days: int = 7,
    order_statuses: list[str] | None = None,
    finish_start_offset_days: int | None = None,
    finish_end_offset_days: int | None = None,
    merge_month_end: bool = DEFAULT_MERGE_MONTH_END,
) -> AuditWindow:
    """Return the default weekly review window based on work order creation time.

    anchor_weekday=Monday（默认）且 offsets=14/7 时，窗口为"上上周完整自然周"：
    周一 2026-10-26 运行 → 创建与完成窗口均为 [2026-10-12 00:00, 2026-10-19 00:00)。

    merge_month_end=True 时按月末残缺周口径修正窗口：

    - 若窗口后的下一周跨月（被审完整周是当月最后一个完整周，当月剩余日期
      不足一个完整周），窗口终点扩展到下月 1 日 00:00，即"该完整周 + 当月
      剩余日期"一次审完。例：2026-11-02 运行 → [10-19 00:00, 11-01 00:00)，
      覆盖 10-19~10-31；2026-12-07 运行 → [11-23 00:00, 12-01 00:00)。
    - 若窗口自身跨月（上一轮已并入该月剩余日期），起点收敛到本月 1 日
      00:00，只承接跨月周中属于新月份的日期，不重复审核。例：2026-11-09
      运行 → [11-01 00:00, 11-02 00:00)；2026-12-14 运行 →
      [12-01 00:00, 12-07 00:00)。

    finish offsets 传入时同时给出完成时间窗口（"创建并完成"口径）；
    传 None 保持旧行为（仅创建时间窗口，不约束完成时间）。
    """

    tz = ZoneInfo(timezone)
    if now is None:
        local_now = datetime.now(tz)
    elif now.tzinfo:
        local_now = now.astimezone(tz)
    else:
        local_now = now.replace(tzinfo=tz)

    days_since_anchor = (local_now.weekday() - anchor_weekday) % 7
    anchor_date = (local_now - timedelta(days=days_since_anchor)).date()
    anchor_time = datetime.combine(anchor_date, datetime.min.time(), tzinfo=tz)
    start = anchor_time - timedelta(days=created_start_offset_days)
    end = anchor_time - timedelta(days=created_end_offset_days)
    if merge_month_end:
        # 窗口自身跨月：月初之前的部分已由上一轮并入审核，起点收到本月 1 日，
        # 只承接跨月周中属于新月份的日期，避免重复审核。
        window_last_day = end - timedelta(days=1)
        if start.month != window_last_day.month:
            start = window_last_day.replace(day=1)
        else:
            # 窗口后的下一周跨月：被审完整周是当月最后一个完整周，当月剩余
            # 日期不足一个完整周，窗口终点扩展到下月 1 日，一次性审完剩余日期。
            following_last_day = end + timedelta(days=6)
            if end.month != following_last_day.month:
                end = following_last_day.replace(day=1)
    finish_start = (
        anchor_time - timedelta(days=finish_start_offset_days)
        if finish_start_offset_days is not None
        else None
    )
    finish_end = (
        anchor_time - timedelta(days=finish_end_offset_days)
        if finish_end_offset_days is not None
        else None
    )
    return AuditWindow(
        preset="weekly_created",
        anchor_time=anchor_time.strftime("%Y-%m-%d %H:%M:%S"),
        create_time_start=start.strftime("%Y-%m-%d %H:%M:%S"),
        create_time_end=end.strftime("%Y-%m-%d %H:%M:%S"),
        order_statuses=order_statuses or ["Finish"],
        timezone=timezone,
        finish_time_start=finish_start.strftime("%Y-%m-%d %H:%M:%S") if finish_start else "",
        finish_time_end=finish_end.strftime("%Y-%m-%d %H:%M:%S") if finish_end else "",
    )

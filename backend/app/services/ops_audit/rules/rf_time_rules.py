"""RF form time range rules for operations work order audits."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any

from app.services.ops_audit.config import load_rf_field_profiles
from app.services.ops_audit.models import Issue
from app.services.ops_audit.rules.base import add_issue, is_sup_form_table

RF_FIELD_PROFILES = load_rf_field_profiles()
TIME_ONLY_WINDOW_TABLES = {"RF_TW_PmFlowCalibrate", "RF_TW_PmFlowCheck"}
WEEKLY_STATION_MINUTES = 10
TWO_WEEK_FLOW_CHECK_MINUTES = 2
MULTIPOINT_MINUTES = 7
MULTIPOINT_TABLES = {
    "RF_Q_GASEOUSMULTIPOINT_CO",
    "RF_Q_GASEOUSMULTIPOINT_NO2",
    "RF_Q_GASEOUSMULTIPOINT_O3",
    "RF_Q_GASEOUSMULTIPOINT_SO2",
}
MULTIPOINT_TIME_FIELDS = [
    ("零点", "LINGDIANSDTDATE", "LINGDIANEDTDATE"),
    *((f"{point}%", f"MCLSDTDATE{point}", f"MCLEDTDATE{point}") for point in (10, 20, 40, 60, 80)),
]

def check_rf_time_ranges(
    order: dict[str, Any],
    forms: list[tuple[str, dict[str, Any]]],
    issues: list[Issue],
) -> None:
    """Check RF form time ranges for validity.

    This rule identifies:
    - RF_CHECK_TIME_OUTSIDE_RANGE: Check time is outside the start/end time range

    The rule is configurable via rf_field_profiles.yaml.

    组分站表单（SUP_ 前缀表）不在此判定：其 starttime/endtime 只存日期选值
    （时刻恒 00:00:00、多数行 start==end），checkdate 是保存时自动戳，主网
    "检查时间落在起止时间内"的判据不成立，命中即结构性误报。组分站的时间
    一致性问题由 sup_form_rules 的日期一致性口径处理。
    """

    for table, form in forms:
        if form.get("_query_error"):
            continue
        if is_sup_form_table(table):
            continue

        _check_time_outside_range(order, table, form, issues)
        _check_weekly_station_duration(order, table, form, issues)
        _check_two_week_flow_duration(order, table, form, issues)
        _check_multipoint_duration(order, table, form, issues)


def _check_weekly_station_duration(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    issues: list[Issue],
) -> None:
    if (
        table != "RF_W_INSPECTIONSUMMARY"
        or order.get("DDWORKINGORDERTYPE") != "Check"
        or order.get("MAINTENANCETYPE") != "Week"
    ):
        return

    station_in = _parse_time(form.get("STATIONINTIME"))
    station_out = _parse_time(form.get("STATIONOUTTIME"))
    if not station_in or not station_out:
        return

    duration_minutes = (station_out - station_in).total_seconds() / 60
    if duration_minutes > WEEKLY_STATION_MINUTES:
        return

    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": table,
        "station_in_time": _format_time(station_in),
        "station_out_time": _format_time(station_out),
        "duration_minutes": round(duration_minutes, 2),
        "required_minutes_exclusive": WEEKLY_STATION_MINUTES,
    }
    add_issue(
        issues,
        "RF_WEEKLY_STATION_DURATION_TOO_SHORT",
        "时间合理性",
        "高",
        f"rf.{table}.STATIONINTIME/STATIONOUTTIME",
        f"每周巡检进出站房间隔{duration_minutes:.2f}分钟，未超过{WEEKLY_STATION_MINUTES}分钟",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _check_two_week_flow_duration(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    issues: list[Issue],
) -> None:
    if (
        table != "RF_TW_PmFlowCheck"
        or order.get("DDWORKINGORDERTYPE") != "Check"
        or order.get("MAINTENANCETYPE") != "TwoWeek"
    ):
        return

    start_time = _parse_time(form.get("CheckSdt"))
    end_time = _parse_time(form.get("CheckEdt"))
    if not start_time or not end_time:
        return

    duration_minutes = (end_time - start_time).total_seconds() / 60
    if duration_minutes > TWO_WEEK_FLOW_CHECK_MINUTES:
        return

    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": table,
        "check_time": _format_time(_parse_time(form.get("CHECKDATE"))),
        "start_time": _format_time(start_time),
        "end_time": _format_time(end_time),
        "duration_minutes": round(duration_minutes, 2),
        "required_minutes_exclusive": TWO_WEEK_FLOW_CHECK_MINUTES,
    }
    add_issue(
        issues,
        "RF_TWO_WEEK_FLOW_DURATION_TOO_SHORT",
        "时间合理性",
        "高",
        f"rf.{table}.CheckSdt/CheckEdt",
        f"两周流量检查起止间隔{duration_minutes:.2f}分钟，未超过{TWO_WEEK_FLOW_CHECK_MINUTES}分钟",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _check_multipoint_duration(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    issues: list[Issue],
) -> None:
    if table not in MULTIPOINT_TABLES:
        return

    for point, start_field, end_field in MULTIPOINT_TIME_FIELDS:
        start_time = _parse_time(form.get(start_field))
        end_time = _parse_time(form.get(end_field))
        if not start_time or not end_time:
            continue
        duration_minutes = (end_time - start_time).total_seconds() / 60
        if duration_minutes >= MULTIPOINT_MINUTES:
            continue

        evidence = {
            "working_order_code": order.get("WORKINGORDERCODE"),
            "rf_table": table,
            "point": point,
            "start_field": start_field,
            "end_field": end_field,
            "start_time": _format_time(start_time),
            "end_time": _format_time(end_time),
            "duration_minutes": round(duration_minutes, 2),
            "minimum_minutes_inclusive": MULTIPOINT_MINUTES,
        }
        add_issue(
            issues,
            "RF_MULTIPOINT_DURATION_TOO_SHORT",
            "时间合理性",
            "高",
            f"rf.{table}.{start_field}/{end_field}",
            f"多点校准{point}起止间隔{duration_minutes:.2f}分钟，少于{MULTIPOINT_MINUTES}分钟",
            json.dumps(evidence, ensure_ascii=False, default=str),
        )


def _check_time_outside_range(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    issues: list[Issue],
) -> None:
    """Check if check time is within start and end time range."""

    check_time_fields = RF_FIELD_PROFILES.get("check_time_fields", [])
    start_time_fields = RF_FIELD_PROFILES.get("start_time_fields", [])
    end_time_fields = RF_FIELD_PROFILES.get("end_time_fields", [])

    if not check_time_fields or not start_time_fields or not end_time_fields:
        return

    if table in TIME_ONLY_WINDOW_TABLES:
        _check_time_only_window(order, table, form, issues)
        return

    check_time = _first_time_value(form, check_time_fields)
    start_time = _first_time_value(form, start_time_fields)
    end_time = _first_time_value(form, end_time_fields)

    if not check_time:
        return

    # 起止时间字段只填了日期（00:00:00）时窗口退化为"单日"，而检查时间往往带时分。
    # 直接做 datetime 比较会让同日任何时分（如 17:24:48）都"晚于 00:00:00 结束时间"，
    # 2026-12-07 组分站审核因此产生 2 条同形误报。窗口为纯日期时改按日期比较；
    # 检查时间跨日（如 11-29 vs 11-27）仍照常判出。
    compare_check, compare_start, compare_end, window_date_only = _comparison_values(
        check_time, start_time, end_time
    )

    if compare_start is not None and compare_end is not None:
        if compare_start <= compare_check <= compare_end:
            return

        evidence = {
            "working_order_code": order.get("WORKINGORDERCODE"),
            "rf_table": table,
            "ruleitemtag": _form_item_tag(form),
            "check_time": _format_time(check_time),
            "start_time": _format_time(start_time),
            "end_time": _format_time(end_time),
            "time_range_hours": _hours_between(start_time, end_time),
            "window_date_only": window_date_only,
            "comparison_basis": "date" if window_date_only else "datetime",
        }

        direction = "早于" if compare_check < compare_start else "晚于"
        add_issue(
            issues,
            "RF_CHECK_TIME_OUTSIDE_RANGE",
            "时间合理性",
            "高",
            f"rf.{table}.check_time",
            f"RF表单检查时间{_format_time(check_time)}{direction}开始结束时间范围({_format_time(start_time)} 至 {_format_time(end_time)})",
            json.dumps(evidence, ensure_ascii=False, default=str),
        )
    elif compare_start is not None and compare_check < compare_start:
            evidence = {
                "working_order_code": order.get("WORKINGORDERCODE"),
                "rf_table": table,
                "check_time": _format_time(check_time),
                "start_time": _format_time(start_time),
                "end_time": None,
                "window_date_only": window_date_only,
                "comparison_basis": "date" if window_date_only else "datetime",
            }
            add_issue(
                issues,
                "RF_CHECK_TIME_OUTSIDE_RANGE",
                "时间合理性",
                "高",
                f"rf.{table}.check_time",
                f"RF表单检查时间{_format_time(check_time)}早于开始时间{_format_time(start_time)}",
                json.dumps(evidence, ensure_ascii=False, default=str),
            )
    elif compare_end is not None and compare_check > compare_end:
            evidence = {
                "working_order_code": order.get("WORKINGORDERCODE"),
                "rf_table": table,
                "check_time": _format_time(check_time),
                "start_time": None,
                "end_time": _format_time(end_time),
                "window_date_only": window_date_only,
                "comparison_basis": "date" if window_date_only else "datetime",
            }
            add_issue(
                issues,
                "RF_CHECK_TIME_OUTSIDE_RANGE",
                "时间合理性",
                "高",
                f"rf.{table}.check_time",
                f"RF表单检查时间{_format_time(check_time)}晚于结束时间{_format_time(end_time)}",
                json.dumps(evidence, ensure_ascii=False, default=str),
            )


def _form_item_tag(form: dict[str, Any]) -> str | None:
    """Return the RULEITEMTAG of a form row (component-station forms key on it)."""

    for key in ("RULEITEMTAG", "ruleitemtag", "RuleItemTag"):
        value = form.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def _comparison_values(
    check_time: datetime,
    start_time: datetime | None,
    end_time: datetime | None,
) -> tuple[date | datetime, date | None, date | None, bool]:
    """Return values used for the window comparison, plus a date-only flag.

    A start/end pair that carries no clock component (both at 00:00:00) means the
    form only records a date, not a time window. Comparing a timestamped check
    time against it would flag every same-day entry after midnight. In that case
    the comparison collapses to the calendar date.
    """

    window_date_only = bool(
        start_time
        and end_time
        and start_time.time() == end_time.time() == datetime.min.time()
        and start_time.date() == end_time.date()
    )
    if window_date_only:
        return check_time.date(), start_time.date(), end_time.date(), True
    return check_time, start_time, end_time, False


def _check_time_only_window(
    order: dict[str, Any],
    table: str,
    form: dict[str, Any],
    issues: list[Issue],
) -> None:
    check_time = _parse_time(form.get("CHECKDATE"))
    start_time = _parse_time(form.get("CheckSdt"))
    end_time = _parse_time(form.get("CheckEdt"))
    if not check_time or not start_time or not end_time:
        return

    check_clock = check_time.time()
    start_clock = start_time.time()
    end_clock = end_time.time()
    if _clock_in_window(check_clock, start_clock, end_clock):
        return

    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "rf_table": table,
        "check_time": _format_time(check_time),
        "start_time": _format_time(start_time),
        "end_time": _format_time(end_time),
        "check_clock": check_clock.strftime("%H:%M:%S"),
        "start_clock": start_clock.strftime("%H:%M:%S"),
        "end_clock": end_clock.strftime("%H:%M:%S"),
        "date_ignored": True,
    }
    add_issue(
        issues,
        "RF_CHECK_TIME_OUTSIDE_RANGE",
        "时间合理性",
        "高",
        f"rf.{table}.check_time",
        (
            f"RF表单检查时刻{check_clock.strftime('%H:%M:%S')}不在开始结束时段"
            f"({start_clock.strftime('%H:%M:%S')} 至 {end_clock.strftime('%H:%M:%S')})内"
        ),
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _clock_in_window(check_clock: Any, start_clock: Any, end_clock: Any) -> bool:
    if start_clock <= end_clock:
        return start_clock <= check_clock <= end_clock
    return check_clock >= start_clock or check_clock <= end_clock


def _first_time_value(record: dict[str, Any], fields: list[str]) -> datetime | None:
    """Get the first valid datetime value from the record."""
    for field in fields:
        value = record.get(field)
        if value:
            parsed = _parse_time(value)
            if parsed:
                return parsed
    return None


def _parse_time(value: Any) -> datetime | None:
    """Parse time value to datetime."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S.%f%z",
        "%m %d %Y %I:%M%p",
        "%m %d %Y  %I:%M%p",
    ):
        try:
            return datetime.strptime(str(value), fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _format_time(value: datetime | None) -> str:
    """Format datetime for display."""
    if not value:
        return ""
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _hours_between(start: datetime | None, end: datetime | None) -> float | None:
    """Calculate hours between two datetimes."""
    if not start or not end:
        return None
    return (end - start).total_seconds() / 3600

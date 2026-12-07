"""审核窗口口径单测：周一运行审核上上周完整自然周创建的工单（不限完成状态），
月末残缺周并入上一轮一次审完。"""

from datetime import datetime
from unittest.mock import patch

from app.services.ops_audit.audit_window import calculate_weekly_created_window
from app.services.ops_audit.dataset_fetcher import DatasetFetchRequest, _apply_window_defaults


def test_monday_run_covers_previous_previous_full_week():
    """2026-10-26（周一）运行 → 创建窗口 10-12 00:00 ~ 10-19 00:00。"""

    window = calculate_weekly_created_window(
        now=datetime(2026, 10, 26, 10, 0, 0),
        anchor_weekday=0,
        finish_start_offset_days=14,
        finish_end_offset_days=7,
    )
    assert window.create_time_start == "2026-10-12 00:00:00"
    assert window.create_time_end == "2026-10-19 00:00:00"
    assert window.finish_time_start == "2026-10-12 00:00:00"
    assert window.finish_time_end == "2026-10-19 00:00:00"
    assert window.order_statuses == ["Finish"]


def test_month_end_partial_week_merged_into_last_full_week():
    """2026-11-02 运行：10-19~10-25 是 10 月最后一个完整周，10-26~10-31
    不足一个完整周 → 窗口扩展到 11-01 00:00。"""

    window = calculate_weekly_created_window(now=datetime(2026, 11, 2, 10, 0, 0), anchor_weekday=0)
    assert window.create_time_start == "2026-10-19 00:00:00"
    assert window.create_time_end == "2026-11-01 00:00:00"


def test_cross_month_week_only_takes_days_of_new_month():
    """2026-11-09 运行：跨月周 10-26~11-01 中 10-26~10-31 已并入上一轮，
    本轮只承接 11-01。"""

    window = calculate_weekly_created_window(now=datetime(2026, 11, 9, 10, 0, 0), anchor_weekday=0)
    assert window.create_time_start == "2026-11-01 00:00:00"
    assert window.create_time_end == "2026-11-02 00:00:00"


def test_window_returns_to_normal_after_cross_month_week():
    """2026-11-16 运行恢复常规上上周窗口 11-02~11-08。"""

    window = calculate_weekly_created_window(now=datetime(2026, 11, 16, 10, 0, 0), anchor_weekday=0)
    assert window.create_time_start == "2026-11-02 00:00:00"
    assert window.create_time_end == "2026-11-09 00:00:00"


def test_month_end_on_monday_merges_single_day():
    """2026-11-30（周一）为 11 月最后一天 → 12-07 运行窗口扩展到 12-01。"""

    window = calculate_weekly_created_window(now=datetime(2026, 12, 7, 10, 0, 0), anchor_weekday=0)
    assert window.create_time_start == "2026-11-23 00:00:00"
    assert window.create_time_end == "2026-12-01 00:00:00"

    next_window = calculate_weekly_created_window(
        now=datetime(2026, 12, 14, 10, 0, 0), anchor_weekday=0
    )
    assert next_window.create_time_start == "2026-12-01 00:00:00"
    assert next_window.create_time_end == "2026-12-07 00:00:00"


def test_year_boundary_merges_december_remainder():
    """2026-12-31（周四）为年末 → 2027-01-04 运行窗口扩展到 01-01，
    01-11 运行只承接 01-01~01-03。"""

    window = calculate_weekly_created_window(now=datetime(2027, 1, 4, 10, 0, 0), anchor_weekday=0)
    assert window.create_time_start == "2026-12-21 00:00:00"
    assert window.create_time_end == "2027-01-01 00:00:00"

    next_window = calculate_weekly_created_window(
        now=datetime(2027, 1, 11, 10, 0, 0), anchor_weekday=0
    )
    assert next_window.create_time_start == "2027-01-01 00:00:00"
    assert next_window.create_time_end == "2027-01-04 00:00:00"


def test_month_ending_on_sunday_keeps_regular_window():
    """2026-05-31 为周日：2026-06-08 运行的窗口 05-25~06-01 已完整，无需扩展。"""

    window = calculate_weekly_created_window(now=datetime(2026, 6, 8, 10, 0, 0), anchor_weekday=0)
    assert window.create_time_start == "2026-05-25 00:00:00"
    assert window.create_time_end == "2026-06-01 00:00:00"


def test_merge_month_end_disabled_keeps_legacy_window():
    """关闭 merge_month_end 时保持旧口径（窗口固定为 [anchor-14, anchor-7)）。"""

    window = calculate_weekly_created_window(
        now=datetime(2026, 11, 2, 10, 0, 0), anchor_weekday=0, merge_month_end=False
    )
    assert window.create_time_start == "2026-10-19 00:00:00"
    assert window.create_time_end == "2026-10-26 00:00:00"


def test_window_without_finish_offsets_keeps_create_only():
    """未传完成窗口偏移时保持旧行为（仅创建时间，不约束完成时间）。"""

    window = calculate_weekly_created_window(now=datetime(2026, 10, 26, 10, 0, 0), anchor_weekday=0)
    assert window.create_time_start == "2026-10-12 00:00:00"
    assert window.finish_time_start == ""
    assert window.finish_time_end == ""


def test_fetcher_applies_configured_create_window_without_finish():
    """取数管线读配置：周一运行时仅按创建窗口取上上周，不限完成状态。"""

    request = DatasetFetchRequest(order_types=["Check"], audit_window_preset="weekly_created")
    real_calc = _apply_window_defaults.__module__
    with patch(f"{real_calc}.calculate_weekly_created_window") as mocked:
        mocked.side_effect = lambda **kw: calculate_weekly_created_window(
            now=datetime(2026, 10, 26, 10, 0, 0),
            **{k: v for k, v in kw.items() if k != "now"},
        )
        applied = _apply_window_defaults(request)

    assert applied.create_time_start == "2026-10-12 00:00:00"
    assert applied.create_time_end == "2026-10-19 00:00:00"
    assert not applied.finish_time_start
    assert not applied.finish_time_end
    assert applied.order_statuses == ["Finish", "Doing", "Wait"]


def test_fetcher_forwards_merge_month_end_config():
    """配置中的 merge_month_end 透传到窗口计算，关闭时恢复旧口径。"""

    request = DatasetFetchRequest(order_types=["Check"], audit_window_preset="weekly_created")
    captured = {}

    def fake_calc(**kwargs):
        captured.update(kwargs)
        return calculate_weekly_created_window(
            now=datetime(2026, 11, 2, 10, 0, 0),
            **{k: v for k, v in kwargs.items() if k != "now"},
        )

    real_calc = _apply_window_defaults.__module__
    with patch(f"{real_calc}.load_audit_window_config") as config_mocked:
        config_mocked.return_value = {"audit_window": {"merge_month_end": False}}
        with patch(f"{real_calc}.calculate_weekly_created_window", side_effect=fake_calc):
            applied = _apply_window_defaults(request)

    assert captured["merge_month_end"] is False
    assert applied.create_time_start == "2026-10-19 00:00:00"
    assert applied.create_time_end == "2026-10-26 00:00:00"


def test_explicit_time_overrides_preset():
    """显式时间参数优先于预设（既有口径保护）。"""

    request = DatasetFetchRequest(
        order_types=["Check"],
        create_time_start="2026-05-22 00:00:00",
        create_time_end="2026-06-01 00:00:00",
        audit_window_preset="weekly_created",
    )
    applied = _apply_window_defaults(request)
    assert applied.create_time_start == "2026-05-22 00:00:00"
    assert not applied.finish_time_start

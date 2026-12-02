from datetime import datetime, timedelta

import numpy as np
import pytest

from app.scenarios.xuchang_station_deviation.service import (
    XuchangStationDeviationAlertService,
    StationDeviationConfig,
    air_quality_level_from_aqi,
    detect_station_deviations,
    evaluate_adverse_meteorology,
)


def _capture_chart_figure(monkeypatch) -> dict:
    """捕获 write_*_chart 最终 savefig 前的 Figure，供断言图形内容。"""
    from matplotlib.figure import Figure

    captured: dict = {}
    original = Figure.savefig

    def _capture(self, *args, **kwargs):
        captured["fig"] = self
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Figure, "savefig", _capture)
    return captured


def test_aqi_is_mapped_to_dynamic_threshold_level():
    assert air_quality_level_from_aqi(50) == "优"
    assert air_quality_level_from_aqi(100) == "良"
    assert air_quality_level_from_aqi(150) == "轻度污染"
    assert air_quality_level_from_aqi(999) == "严重污染"
    assert air_quality_level_from_aqi(None) is None


def test_adverse_meteorology_lowers_sensitivity_without_humidity_only_trigger():
    decision = evaluate_adverse_meteorology({"wind_speed": 1.2, "stability": "stable", "humidity": 70})
    assert decision["adverse"] is True
    assert decision["sensitivity"] == 0.75
    humid_only = evaluate_adverse_meteorology({"wind_speed": 3, "stability": "neutral", "humidity": 85})
    assert humid_only["adverse"] is False
    assert "高湿辅助" in humid_only["reasons"]


def _row(station_id: str, value: float) -> dict:
    return {
        "station_id": station_id,
        "name": station_id,
        "lat": 34.0,
        "lon": 113.0,
        "pm25": value,
        "pm10": value,
        "o3": value,
        "no2": value,
        "so2": value,
        "co": value,
        "data_time": datetime(2026, 8, 4, 8),
    }


def test_detects_leave_one_out_station_deviation():
    result = detect_station_deviations(
        [_row("a", 100), _row("b", 40), _row("c", 40)],
        expected_station_count=3,
        config=StationDeviationConfig(pollutants=("PM2.5",)),
    )

    assert len(result["alerts"]) == 1
    alert = result["alerts"][0]
    assert alert["station_id"] == "a"
    assert alert["peer_mean"] == 40.0
    assert alert["peer_baseline_method"] == "leave_one_out_mean"
    assert alert["absolute_delta"] == 60.0
    assert alert["deviation_ratio"] == 1.5


def test_does_not_check_when_coverage_is_below_required_rate():
    result = detect_station_deviations(
        [_row("a", 100), _row("b", 40), _row("c", 40)],
        expected_station_count=4,
        config=StationDeviationConfig(pollutants=("PM2.5",)),
    )

    assert result["alerts"] == []
    assert result["checks"][0]["status"] == "insufficient_data_rate"


def test_relative_spike_below_absolute_delta_does_not_alert():
    result = detect_station_deviations(
        [_row("a", 5), _row("b", 2), _row("c", 2)],
        expected_station_count=3,
        config=StationDeviationConfig(pollutants=("PM2.5",)),
    )

    assert result["alerts"] == []


def test_coverage_is_checked_per_pollutant():
    rows = [_row("a", 100), _row("b", 40), _row("c", 40), _row("d", 40)]
    rows[-1]["pm25"] = -99

    result = detect_station_deviations(
        rows,
        expected_station_count=4,
        config=StationDeviationConfig(pollutants=("PM2.5",)),
    )

    assert result["alerts"] == []
    assert result["checks"][0]["available_station_count"] == 3
    assert result["checks"][0]["status"] == "insufficient_data_rate"


def test_one_pollutant_event_keeps_primary_and_secondary_stations():
    result = detect_station_deviations(
        [_row("a", 100), _row("b", 90), _row("c", 10), _row("d", 10)],
        expected_station_count=4,
        config=StationDeviationConfig(pollutants=("PM2.5",)),
    )

    assert len(result["alerts"]) == 1
    assert result["alerts"][0]["station_id"] == "a"
    assert [item["station_id"] for item in result["alerts"][0]["secondary_stations"]] == ["b"]


def test_nox_is_not_screened_as_a_separate_pollutant():
    # NOX 与 NO2 共用同一监测列，不再作为独立告警通道；
    # 同一份数据只由 NO2 通道产出告警，避免重复通报和绕过冷却。
    assert "NOX" not in StationDeviationConfig().pollutants

    rows = [_row("a", 100), _row("b", 40), _row("c", 40)]
    for row in rows:
        row["data_source"] = "minute"
    result = detect_station_deviations(
        rows,
        expected_station_count=3,
        expected_station_counts={"minute": 3},
        config=StationDeviationConfig(),
    )

    pollutants = {alert["target_pollutant"] for alert in result["alerts"]}
    assert "NOX" not in pollutants
    assert "NO2" in pollutants
    assert all("nox_proxy_note" not in alert for alert in result["alerts"])


def test_minute_rows_are_grouped_in_five_minute_slots():
    rows = [_row("a", 100), _row("b", 40), _row("c", 40)]
    for row in rows:
        row["data_source"] = "minute"
        row["data_time"] = datetime(2026, 8, 4, 8, 7)
    result = detect_station_deviations(
        rows,
        expected_station_count=3,
        expected_station_counts={"minute": 3},
        config=StationDeviationConfig(pollutants=("O3",)),
    )

    assert result["alerts"][0]["occurred_at"].endswith("08:05:00+08:00")


def test_marked_minute_value_is_exempt_from_alert_calculation():
    rows = [_row("a", 100), _row("b", 40), _row("c", 40)]
    for row in rows:
        row["data_source"] = "minute"
        row["data_time"] = datetime(2026, 8, 4, 8, 5)
    rows[0]["o3_mark"] = "质控"
    result = detect_station_deviations(
        rows,
        expected_station_count=3,
        expected_station_counts={"minute": 3},
        config=StationDeviationConfig(pollutants=("O3",)),
    )

    assert result["alerts"] == []
    assert result["checks"][0]["available_station_count"] == 2


@pytest.mark.asyncio
async def test_run_sudden_rise_alert_carries_source_features(tmp_path):
    # service 层按国控站点白名单过滤，须使用规范站点编码。
    stations = ("1003A", "1005A", "1008A", "1009A", "1011A", "1012A")
    rows = []
    # 上一完整小时行：提供站点 × 污染物选档（PM10=80 → 良档）。
    for sid in stations:
        rows.append({**_row(sid, 80), "data_source": "hour", "data_time": datetime(2026, 8, 4, 7), "aqi": 80})
    # 历史 3 个连续 5 分钟槽：全部 40（DS 基线）。
    for minute in (50, 55, 0):
        for sid in stations:
            rows.append({**_row(sid, 40), "data_source": "minute", "data_time": datetime(2026, 8, 4, 7, minute) if minute else datetime(2026, 8, 4, 8, 0)})
    # 当前 5 分钟槽：1003A 站 PM10 = 200（Δ160 ≥ max(40×0.3, 15)=15 → DS）。
    # CO 本底 0.5 mg/m³，避免 CO 同窗口抢主告警。
    for sid in stations:
        value = 200 if sid == "1003A" else 40
        row = {**_row(sid, value), "data_source": "minute", "data_time": datetime(2026, 8, 4, 8, 5)}
        row["co"] = 0.5
        rows.append(row)
    service = XuchangStationDeviationAlertService(output_root=tmp_path)
    service.load_station_rows = lambda timestamp: (rows, {"hour": 6, "minute": 6})

    result = await service.run(datetime(2026, 8, 4, 8, 6))

    pushed = result["alerts"]
    assert pushed, "单点突升应产生推送"
    alert = next(item for item in pushed if item["station_id"] == "1003A" and item["rule_type"] == "sudden_rise")
    assert alert["air_quality_level"] == "良"
    assert alert["detail"]["threshold"] == 15.0
    features = alert["pollutant_source_features"]
    assert features["status"] == "calculated"
    assert "classification" in features
    assert "minute pollutants" in features["granularity"]
    # 同窗口同站的 OL 需 2 个窗口确认，本槽只记 streak，不产生并发规则。
    assert result["suppressed_alerts"] == []


def _alert(station_id: str, pollutant: str) -> dict:
    return {
        "event_id": f"test-{station_id}-{pollutant.lower().replace('.', '')}",
        "station_id": station_id,
        "station_name": station_id,
        "target_pollutant": pollutant,
        "occurred_at": "2026-09-12T21:35:00+08:00",
    }


def test_no2_nox_pair_does_not_trigger_multifactor_table(tmp_path):
    service = XuchangStationDeviationAlertService(output_root=tmp_path)
    rows = [_row("a", 100), _row("b", 40), _row("c", 40)]

    assert service.write_multifactor_table(
        [_alert("a", "NO2"), _alert("a", "NOX")], rows) is None


def test_distinct_pollutants_still_trigger_multifactor_table(tmp_path):
    service = XuchangStationDeviationAlertService(output_root=tmp_path)
    rows = [
        {**_row("a", 41), "data_source": "hour", "data_time": datetime(2026, 9, 12, 20)},
        {**_row("a", 40), "data_source": "minute", "data_time": datetime(2026, 9, 12, 21, 35)},
        {**_row("b", 40), "data_source": "minute", "data_time": datetime(2026, 9, 12, 21, 35)},
        {**_row("c", 40), "data_source": "minute", "data_time": datetime(2026, 9, 12, 21, 35)},
    ]

    path = service.write_multifactor_table(
        [_alert("a", "NO2"), _alert("a", "SO2")], rows)

    assert path is not None and path.exists()


def test_multifactor_snapshot_pins_values_to_alert_slot():
    rows = [
        # 21:30 旧槽的 SO2 不应回退到告警槽 21:35 的表格里。
        {**_row("a", 40), "data_source": "minute", "data_time": datetime(2026, 9, 12, 21, 30),
         "so2": 5, "no2": 80},
        # 告警槽内 SO2 与 PM2.5 无效（负值），NO2 正常。
        {**_row("a", 40), "data_source": "minute", "data_time": datetime(2026, 9, 12, 21, 35),
         "so2": -99, "pm25": -99, "no2": 100},
        # PM2.5 只有小时源，取上一完整小时。
        {**_row("a", 41), "data_source": "hour", "data_time": datetime(2026, 9, 12, 20)},
    ]

    snapshot = XuchangStationDeviationAlertService._multifactor_snapshot(
        [_alert("a", "NO2"), _alert("a", "SO2")], rows)

    slot_key, station_ids, names, latest, marked = snapshot
    assert slot_key == datetime(2026, 9, 12, 21, 35)
    assert "SO2" not in latest["a"]
    assert latest["a"]["NO2"] == (datetime(2026, 9, 12, 21, 35), 100.0)
    assert latest["a"]["PM2.5"] == (datetime(2026, 9, 12, 20), 41.0)


def test_multifactor_snapshot_prefers_slot_pm25_over_previous_hour():
    rows = [
        {**_row("a", 41), "data_source": "hour", "data_time": datetime(2026, 9, 12, 20)},
        {**_row("a", 52), "data_source": "minute", "data_time": datetime(2026, 9, 12, 21, 35)},
    ]

    _, _, _, latest, _ = XuchangStationDeviationAlertService._multifactor_snapshot(
        [_alert("a", "NO2"), _alert("a", "SO2")], rows)

    assert latest["a"]["PM2.5"] == (datetime(2026, 9, 12, 21, 35), 52.0)


def test_timeseries_chart_breaks_line_at_marked_slot(tmp_path, monkeypatch):
    # 带质控标识的 5 分钟数据视为无效：该槽不画值，折线在标识处断开不连线。
    captured = _capture_chart_figure(monkeypatch)
    service = XuchangStationDeviationAlertService(output_root=tmp_path)
    base = datetime(2026, 9, 12, 21, 25)
    rows = [
        {**_row("a", 40), "data_source": "minute", "data_time": base},
        {**_row("a", 45), "data_source": "minute", "data_time": base + timedelta(minutes=5), "pm10_mark": "质控"},
        {**_row("a", 50), "data_source": "minute", "data_time": base + timedelta(minutes=10)},
    ]
    alert = {**_alert("a", "PM10"), "measurement_granularity": "5min", "rule_type": "sudden_rise"}

    path = service.write_timeseries_chart(alert, rows)

    assert path is not None and path.exists()
    line = next(item for item in captured["fig"].axes[0].lines if item.get_label() == "a")
    ydata = np.asarray(line.get_ydata(), dtype=float)
    assert not np.isnan(ydata[0]) and np.isnan(ydata[1]) and not np.isnan(ydata[2])


def test_timeseries_chart_returns_none_when_all_points_marked(tmp_path):
    # 全部数据点带标识 → 图上无有效数据，不产出图表。
    service = XuchangStationDeviationAlertService(output_root=tmp_path)
    base = datetime(2026, 9, 12, 21, 25)
    rows = [
        {**_row("a", 40), "data_source": "minute", "data_time": base, "pm10_mark": "质控"},
        {**_row("a", 45), "data_source": "minute", "data_time": base + timedelta(minutes=5), "pm10_mark": "质控"},
    ]
    alert = {**_alert("a", "PM10"), "measurement_granularity": "5min", "rule_type": "sudden_rise"}

    assert service.write_timeseries_chart(alert, rows) is None


def test_timeseries_chart_breaks_line_at_marked_hour_value(tmp_path, monkeypatch):
    # PM2.5 小时告警：小时表的质控标记（零值校准）同样留空断线，
    # 不再画 0 值并把前后有效点连线。
    captured = _capture_chart_figure(monkeypatch)
    service = XuchangStationDeviationAlertService(output_root=tmp_path)
    rows = [
        {**_row("a", 40), "data_source": "hour", "data_time": datetime(2026, 9, 12, 10)},
        {**_row("a", 0), "data_source": "hour", "data_time": datetime(2026, 9, 12, 11), "pm25_mark": "BB"},
        {**_row("a", 45), "data_source": "hour", "data_time": datetime(2026, 9, 12, 12)},
    ]
    alert = {**_alert("a", "PM2.5"), "measurement_granularity": "hour", "rule_type": "sudden_rise"}

    path = service.write_timeseries_chart(alert, rows)

    assert path is not None and path.exists()
    line = next(item for item in captured["fig"].axes[0].lines if item.get_label() == "a")
    ydata = np.asarray(line.get_ydata(), dtype=float)
    assert ydata[0] == 40.0 and np.isnan(ydata[1]) and ydata[2] == 45.0


def test_multifactor_table_renders_marked_value_blank(tmp_path, monkeypatch):
    # 带标识数据直接空着（—，与缺测同口径），不再显示灰斜体数值。
    captured = _capture_chart_figure(monkeypatch)
    service = XuchangStationDeviationAlertService(output_root=tmp_path)
    rows = [
        {**_row("a", 40), "data_source": "minute", "data_time": datetime(2026, 9, 12, 21, 35),
         "so2": 30, "so2_mark": "校准", "no2": 80},
        {**_row("b", 40), "data_source": "minute", "data_time": datetime(2026, 9, 12, 21, 35),
         "so2": 30, "no2": 80},
    ]

    path = service.write_multifactor_table([_alert("a", "NO2"), _alert("b", "SO2")], rows)

    assert path is not None and path.exists()
    table = captured["fig"].axes[0].tables[0]
    # 列序 = 站点 + (PM2.5, PM10, SO2, NO2, CO, O3)；行序 = sorted(station_ids)。
    assert table[(1, 3)].get_text().get_text() == "—"  # a 的 SO2 带标识 → 空着
    assert table[(1, 4)].get_text().get_text() == "80.00"  # a 的 NO2 正常
    assert table[(2, 3)].get_text().get_text() == "30.00"  # b 的 SO2 正常


@pytest.mark.asyncio
async def test_run_screen_minute_pollutants_through_dedicated_lanes(tmp_path):
    # 分钟表只有 4 因子通道（PM10/SO2/NO2/CO）；O3 暂不纳入，NOX 无独立
    # 通道，PM2.5 只在整点槽走小时版。1003A 站 NO2=100（优档：40→优）：
    # Δ60 ≥ max(40×0.5, 10)=20 → 单点突升。
    stations = ("1003A", "1005A", "1008A", "1009A", "1011A", "1012A")
    rows = []
    for sid in stations:
        rows.append({**_row(sid, 40), "data_source": "hour", "data_time": datetime(2026, 9, 12, 20), "aqi": 40})
    for minute in (20, 25, 30):
        for sid in stations:
            rows.append({**_row(sid, 40), "data_source": "minute", "data_time": datetime(2026, 9, 12, 21, minute)})
    for sid in stations:
        row = {**_row(sid, 40), "data_source": "minute", "data_time": datetime(2026, 9, 12, 21, 35)}
        row["no2"] = 100 if sid == "1003A" else 40
        row["co"] = 0.5
        rows.append(row)
    service = XuchangStationDeviationAlertService(output_root=tmp_path)
    service.load_station_rows = lambda timestamp: (rows, {"hour": 6, "minute": 6})

    result = await service.run(datetime(2026, 9, 12, 21, 36))

    alerts_for_a = [a for a in result["alerts"] if a["station_id"] == "1003A"]
    pollutants = {a["target_pollutant"] for a in alerts_for_a}
    assert pollutants == {"NO2"}
    assert all(a["rule_type"] == "sudden_rise" for a in alerts_for_a)
    assert all("alert_level" not in a for a in alerts_for_a)
    assert all("multifactor_table_path" not in a for a in result["alerts"])


@pytest.mark.asyncio
async def test_run_pm25_hour_chart_limits_to_six_hour_window(tmp_path, monkeypatch):
    # PM2.5 小时告警图表只画过去 6 小时（告警槽为最后一个点）：
    # 00/01 点的旧行留在规则判定里，但不进图表。
    captured = _capture_chart_figure(monkeypatch)

    stations = ("1003A", "1005A", "1008A", "1009A", "1011A", "1012A")
    rows = []
    for hour_value in (0, 1):
        for sid in stations:
            rows.append({**_row(sid, 40), "data_source": "hour", "data_time": datetime(2026, 9, 12, hour_value)})
    for hour_value in (3, 4, 5, 6, 7):
        for sid in stations:
            value = 50.0 if (hour_value == 7 and sid == "1003A") else 40.0
            rows.append({**_row(sid, value), "data_source": "hour", "data_time": datetime(2026, 9, 12, hour_value)})
    # 告警槽 08 点：1003A 50→65（轻度档阈值 12.5，Δ15 → DS）。
    for sid in stations:
        value = 65.0 if sid == "1003A" else 40.0
        rows.append({**_row(sid, value), "data_source": "hour", "data_time": datetime(2026, 9, 12, 8)})
    service = XuchangStationDeviationAlertService(output_root=tmp_path)
    service.load_station_rows = lambda timestamp: (rows, {"hour": 6, "minute": 6})

    result = await service.run(datetime(2026, 9, 12, 9, 10), granularity="hour")

    pushed = result["alerts"]
    assert pushed and all(a["measurement_granularity"] == "hour" for a in pushed)
    assert all(a["timeseries_chart_path"] for a in pushed)
    line = next(item for item in captured["fig"].axes[0].lines if item.get_label() == "1003A")
    assert [ts.replace(tzinfo=None) for ts in line.get_xdata()] == [
        datetime(2026, 9, 12, hour_value) for hour_value in (3, 4, 5, 6, 7, 8)
    ]

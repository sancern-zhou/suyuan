"""乡镇小时高值检测与直推测试；所有数据库、截图、推送均为 fake。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.fetchers.xuchang_town_high_value_alert import XuchangTownHighValueAlertFetcher
from app.scenarios.xuchang_town_high_value.config import HighValueConfig
from app.scenarios.xuchang_town_high_value.detector import detect_high_value_groups
from app.scenarios.xuchang_town_high_value.message import message_evidence, render_message
from app.scenarios.xuchang_town_high_value.state import AlertStateStore

HOUR = datetime(2026, 11, 24, 14)
NOW = HOUR + timedelta(minutes=21)


class Rows:
    def __init__(self, rows):
        self.rows = rows

    async def latest_rows(self, **kwargs):
        if kwargs.get("include_shengkong") is False:
            return [row for row in self.rows if row.get("StationType") != "shengkong"]
        return self.rows


class Weather:
    def __init__(self, available=True):
        self.available = available

    async def get_observed_data(self, station_id, start, end):
        assert station_id == "ZzMTA"
        if not self.available:
            return []
        return [type("Observation", (), {
            "time": HOUR, "station_id": "ZzMTA", "data_quality": "good",
            "temperature_2m": 8.2, "relative_humidity_2m": 61,
            "wind_direction_10m": 315, "wind_speed_10m": 2.3,
        })()]


@pytest.mark.asyncio
async def test_five_minute_catalog_fills_missing_station_names(monkeypatch):
    from app.scenarios.xuchang_town_high_value import repository

    class Cursor:
        def __init__(self):
            self.station_query = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, query, *_args):
            self.station_query = "SELECT Tsno, StationName FROM TownStationFiveMinute" in query
            self.office_query = "FROM OfficeStationFiveMinute" in query
            self.shengkong_query = "FROM ShengkongStationHour" in query

        async def fetchall(self):
            if self.station_query:
                return [("411025103", "襄城县山头店镇")]
            if self.office_query:
                return [{"Tsno": "411002001", "StationName": "魏都区丁庄街道办事处"}]
            if self.shengkong_query:
                return [{"Tsno": "41102403", "StationName": "鄢陵县梅园"}]
            return [{"Tsno": "411025103", "StationName": None}]

    class Connection:
        def cursor(self, *_args):
            return Cursor()

        def close(self):
            pass

    async def connect(**_kwargs):
        return Connection()

    monkeypatch.setattr(repository.aiomysql, "connect", connect)

    rows = await repository.TownHourRepository("mysql://user:pass@localhost/DataCrawler").latest_rows(
        now=NOW
    )
    assert rows[0]["StationName"] == "襄城县山头店镇"
    assert rows[-1]["StationName"] == "鄢陵县梅园"
    assert all(row.get("CountyName") and row.get("StationType") for row in rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("station_type", ["office", "shengkong"])
async def test_station_series_sql_is_valid_for_extra_station_types(monkeypatch, station_type):
    from app.scenarios.xuchang_town_high_value import repository

    captured = []

    class Cursor:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, query, params):
            captured.append((query, params))

        async def fetchall(self):
            return [(HOUR, 26.3)]

    class Connection:
        def cursor(self):
            return Cursor()

        def close(self):
            pass

    async def connect(**_kwargs):
        return Connection()

    monkeypatch.setattr(repository.aiomysql, "connect", connect)
    points = await repository.TownHourRepository("mysql://user:pass@localhost/DataCrawler").station_series(
        station_name="测试站", metric="pm25", now=NOW, station_type=station_type,
    )
    assert points == [{"time": HOUR.isoformat(), "value": 26.3}]
    sql = captured[0][0].replace("\n", " ")
    assert "AND AND" not in sql
    assert ("IsHour=1" in sql) == (station_type == "office")


def rows_for(high_pm25=(), high_pm10=()):
    rows = []
    for index in range(10):
        rows.append({
            "Tsno": f"normal-{index}", "StationName": f"普通镇{index}",
            "CollectionTime": HOUR, "PM25": 20 + index * 3, "PM10": 40 + index * 5,
            "CountyName": "鄢陵县",
        })
    for index, value in enumerate(high_pm25):
        rows.append({
            "Tsno": f"pm25-{index}", "StationName": f"高值镇{index}",
            "CollectionTime": HOUR, "PM25": value, "PM10": 35,
            "CountyName": "鄢陵县",
        })
    for index, value in enumerate(high_pm10):
        rows.append({
            "Tsno": f"pm10-{index}", "StationName": f"颗粒物镇{index}",
            "CollectionTime": HOUR, "PM25": 25, "PM10": value,
            "CountyName": "鄢陵县",
        })
    return rows


def persistent_rows(high_pm25=(), high_pm10=()):
    return rows_for(high_pm25, high_pm10) + hourly_rows(high_pm25, high_pm10, hour=HOUR - timedelta(hours=1))


def build(monkeypatch, tmp_path, rows, weather=None, capture=None, phase="early"):
    sent = []
    fetcher = XuchangTownHighValueAlertFetcher(
        phase=phase, repository=Rows(rows), weather_repository=weather or Weather(),
        state=AlertStateStore(tmp_path), capture=capture or (lambda *args: "registry/map.png"),
        enqueue=lambda *args, **kwargs: sent.append((args, kwargs)) or {"id": str(len(sent))},
        now_factory=lambda: NOW,
    )
    async def fake_renderer(group, weather):
        stations = group["stations"]
        names = "、".join(item["station_name"] for item in stations)
        message = (
            f"【乡镇高值提醒】14时00分乡镇及办事处站数据显示{names}"
            f"{group['pollutant']}浓度实时小时数据为{stations[0]['value']:.1f}微克/立方米，"
            f"共{len(stations)}个乡镇及办事处站。"
            "请属地加强上风向及站点周边污染源排查，当前气象情况："
        )
        message += "暂无可用气象观测。" if not weather["observed_meteorology"]["station_hour_records"] else "温度8.2℃，相对湿度61%，西北风，风速2.3米/秒。"
        return message

    fetcher.message_renderer = fake_renderer
    return fetcher, sent


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 2, 3, 4])
async def test_one_to_four_stations_share_one_message(monkeypatch, tmp_path, count):
    rows = persistent_rows(high_pm25=[90] * count)
    for row in rows:
        row["PM10"] = 40
    fetcher, sent = build(monkeypatch, tmp_path, rows)
    result = await fetcher.fetch_and_store()
    assert result["sent"] == 1
    assert len(sent) == 1
    assert f"共{count}个乡镇及办事处站" in sent[0][0][1]
    assert all(f"高值镇{index}" in sent[0][0][1] for index in range(count))


@pytest.mark.asyncio
async def test_five_stations_are_regional_pollution_and_not_sent(monkeypatch, tmp_path):
    fetcher, sent = build(monkeypatch, tmp_path, persistent_rows(high_pm25=[90] * 5, high_pm10=[170]))
    result = await fetcher.fetch_and_store()
    assert result["sent"] == 1 and len(sent) == 1
    assert "PM10" in sent[0][0][1] and "PM2.5" not in sent[0][0][1]
    history = fetcher.state._load()["history"]
    assert any(entry["status"] == "regional_pollution_skipped" and entry["station_count"] == 5 for entry in history)


@pytest.mark.asyncio
async def test_pollutants_are_counted_and_grouped_independently(monkeypatch, tmp_path):
    fetcher, sent = build(monkeypatch, tmp_path, persistent_rows(high_pm25=[90], high_pm10=[170, 180, 190]))
    result = await fetcher.fetch_and_store()
    assert result["sent"] == 2
    messages = [call[0][1] for call in sent]
    assert sum("PM2.5" in message for message in messages) == 1
    pm10 = [message for message in messages if "PM10" in message]
    assert len(pm10) == 1 and "3个乡镇及办事处站" in pm10[0]


@pytest.mark.asyncio
async def test_equipment_extremes_send_fixed_message_with_map(monkeypatch, tmp_path):
    # 使用真实站名验证属地提取；异常与污染提醒分别幂等。
    rows = rows_for(high_pm10=[965.84])
    rows[-1]["StationName"] = "鄢陵县彭店镇"
    rows[-1]["CountyName"] = "鄢陵县"
    rows[-1]["StationType"] = "township"
    fetcher, sent = build(monkeypatch, tmp_path, rows)
    result = await fetcher.fetch_and_store()
    assert result["sent"] == 0 and result["equipment_sent"] == 1
    assert sent[0][0][1] == "【乡镇高值提醒】鄢陵县彭店镇站点PM10实时小时浓度为965.84微克/立方米，浓度显示异常，请鄢陵县核实数据异常原因，并及时反馈。"
    assert sent[0][1]["media"] == ["registry/map.png"]
    assert sent[0][1]["metadata"]["alert_kind"] == "equipment_anomaly"
    second = await fetcher.fetch_and_store()
    assert second["status"] == "completed" and second["equipment_sent"] == 0
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_equipment_screenshot_failure_sends_neither_equipment_nor_high_value(
    monkeypatch, tmp_path,
):
    def fail(*_args):
        raise RuntimeError("browser unavailable")

    rows = rows_for(high_pm10=[965.84])
    rows[-1]["CountyName"] = "鄢陵县"
    fetcher, sent = build(monkeypatch, tmp_path, rows, capture=fail)
    result = await fetcher.fetch_and_store()
    assert result["failed_groups"] == 1 and not sent
    assert fetcher.state._load()["history"][0]["status"] == "screenshot_failed"


def hourly_rows(high_pm25=(), high_pm10=(), *, hour=HOUR):
    return [{**row, "CollectionTime": hour} for row in rows_for(high_pm25, high_pm10)]


@pytest.mark.asyncio
async def test_high_value_same_station_and_pollutant_cools_down_for_two_hours(monkeypatch, tmp_path):
    rows = persistent_rows([90])
    fetcher, sent = build(monkeypatch, tmp_path, rows)
    first = await fetcher.fetch_and_store()
    rows.extend(hourly_rows([105], hour=HOUR + timedelta(hours=1)))
    fetcher.now_factory = lambda: NOW + timedelta(hours=1)
    second = await fetcher.fetch_and_store()
    fetcher.now_factory = lambda: NOW + timedelta(hours=2)
    rows.extend(hourly_rows([100], hour=HOUR + timedelta(hours=2)))
    third = await fetcher.fetch_and_store()
    assert first["sent"] == 1
    assert second["sent"] == 0 and second["cooled_down"] == 1
    assert third["sent"] == 1 and len(sent) == 2


@pytest.mark.asyncio
async def test_high_value_cooldown_is_independent_for_other_station_and_pollutant(monkeypatch, tmp_path):
    rows = persistent_rows([90], [170])
    fetcher, sent = build(monkeypatch, tmp_path, rows)
    await fetcher.fetch_and_store()
    assert len(sent) == 2
    rows.extend(hourly_rows([105], [180], hour=HOUR + timedelta(hours=1)))
    fetcher.now_factory = lambda: NOW + timedelta(hours=1)
    result = await fetcher.fetch_and_store()
    assert result["sent"] == 0 and result["cooled_down"] == 2
    assert len(sent) == 2


@pytest.mark.asyncio
async def test_equipment_same_station_and_pollutant_cools_down_for_twenty_four_hours(monkeypatch, tmp_path):
    rows = hourly_rows([137]) + hourly_rows([145], hour=HOUR + timedelta(hours=1))
    for row in rows:
        if row["Tsno"].startswith("normal-"):
            index = int(row["Tsno"].split("-")[-1])
            row["PM25"] = 38 + index % 2
    fetcher, sent = build(monkeypatch, tmp_path, rows)
    first = await fetcher.fetch_and_store()
    fetcher.now_factory = lambda: NOW + timedelta(hours=1)
    second = await fetcher.fetch_and_store()
    fetcher.now_factory = lambda: NOW + timedelta(hours=24)
    later = hourly_rows([200], hour=HOUR + timedelta(hours=24))
    for row in later:
        if row["Tsno"].startswith("normal-"):
            row["PM25"] = 38 + int(row["Tsno"].split("-")[-1]) % 2
    rows.extend(later)
    third = await fetcher.fetch_and_store()
    assert first["equipment_sent"] == 1
    assert second["equipment_sent"] == 0 and second["cooled_down"] == 1
    assert third["equipment_sent"] == 1 and len(sent) == 2


def regional_rows(extra=()):
    rows = []
    for index in range(10):
        rows.append({"Tsno": f"normal-{index}", "StationName": f"普通镇{index}",
                     "CollectionTime": HOUR, "PM25": 17 + index * 0.2, "PM10": 35,
                     "CountyName": "鄢陵县"})
    for index, value in enumerate(extra):
        rows.append({"Tsno": f"high-{index}", "StationName": f"高值镇{index}",
                     "CollectionTime": HOUR, "PM25": value, "PM10": 35,
                     "CountyName": "鄢陵县"})
    return rows


def persistent_regional_rows(rows):
    previous_hour = HOUR - timedelta(hours=1)
    return rows + [{**row, "CollectionTime": previous_hour} for row in rows]


def test_unique_polluted_station_survives_regional_candidate_group():
    rows = regional_rows([90.7, 59.7, 49.05, 48.96, 48.2, 44.8, 42.8])
    _, groups = detect_high_value_groups(persistent_regional_rows(rows))
    group = groups[0]
    assert len(group["alerts"]) == 1
    assert not group["out_of_scope"]
    assert [item["value"] for item in group["stations"]] == [90.7]
    assert group["stations"][0]["level_name"] == "轻度污染"


def test_reported_good_level_relative_outlier_is_not_an_alert():
    # 2026-11-26 山头店实例：57.37 在新标准下仍为良，不能仅因县内相对突出告警。
    rows = regional_rows([57.37])
    assert detect_high_value_groups(persistent_regional_rows(rows))[1] == []


@pytest.mark.parametrize("pollutant,value", [("PM2.5", 60.0), ("PM10", 120.0)])
def test_new_standard_light_pollution_threshold_requires_iaqi_above_100(pollutant, value):
    # 新折点浓度恰好等于二级限值时 IAQI=100，仍为良，不触发。
    kwargs = {"high_pm25": [value]} if pollutant == "PM2.5" else {"high_pm10": [value]}
    _, groups = detect_high_value_groups(persistent_rows(**kwargs))
    assert groups == []


def test_single_hour_spike_does_not_alert_but_persistent_high_value_does():
    _, groups = detect_high_value_groups(rows_for(high_pm25=[90]))
    assert groups == []
    _, groups = detect_high_value_groups(persistent_rows(high_pm25=[90]))
    assert len(groups) == 1
    item = groups[0]["stations"][0]
    assert item["minimum_concentration"] == 60 and item["consecutive_hours"] == 2


def test_sparse_county_uses_stricter_relative_threshold():
    rows = []
    for index, value in enumerate([35, 37, 39, 41, 43, 45, 70]):
        rows.append({"Tsno": f"sparse-{index}", "StationName": f"少站镇{index}",
                     "CollectionTime": HOUR, "PM25": value, "PM10": 40,
                     "CountyName": "鄢陵县"})
    _, groups = detect_high_value_groups(persistent_regional_rows(rows))
    assert groups == []
    for row in rows:
        if row["Tsno"] == "sparse-6":
            row["PM25"] = 75
    _, groups = detect_high_value_groups(persistent_regional_rows(rows))
    assert len(groups) == 1
    assert groups[0]["stations"][0]["relative_threshold"] == 0.8


def test_county_wide_elevation_is_not_reported_as_single_station():
    # 同一区县整体偏高（对全市是离群、对区县中位数不是）不再触发单站告警。
    rows = [
        {"Tsno": f"clean-{index}", "StationName": f"干净镇{index}",
         "CollectionTime": HOUR, "PM25": 20 + index * 2, "PM10": 40,
         "CountyName": "鄢陵县"}
        for index in range(10)
    ]
    for index, value in enumerate([45.0, 48.2, 50.1, 53.2, 54.4, 59.9]):
        rows.append({"Tsno": f"west-{index}", "StationName": f"西部镇{index}",
                     "CollectionTime": HOUR, "PM25": value, "PM10": 60,
                     "CountyName": "襄城县"})
    _, groups = detect_high_value_groups(rows)
    assert groups == []


def test_county_with_too_few_stations_is_skipped():
    rows = [
        {"Tsno": f"normal-{index}", "StationName": f"普通镇{index}",
         "CollectionTime": HOUR, "PM25": 20 + index * 2, "PM10": 40,
         "CountyName": "鄢陵县"}
        for index in range(8)
    ]
    for index, value in enumerate([120.0, 30.0, 30.0]):
        rows.append({"Tsno": f"few-{index}", "StationName": f"少站镇{index}",
                     "CollectionTime": HOUR, "PM25": value, "PM10": 40,
                     "CountyName": "魏都区"})
    _, groups = detect_high_value_groups(rows)
    assert groups == []


def test_central_urban_districts_share_one_baseline_and_keep_own_county():
    rows = [
        {"Tsno": f"xd-{index}", "StationName": f"东城办事处{index}",
         "CollectionTime": HOUR, "PM25": 30.0, "PM10": 45, "CountyName": "东城区"}
        for index in range(5)
    ]
    for index in range(8):
        rows.append({"Tsno": f"wd-{index}", "StationName": f"魏都办事处{index}",
                     "CollectionTime": HOUR, "PM25": 30.0, "PM10": 45,
                     "CountyName": "魏都区"})
    rows.append({"Tsno": "xd-spike", "StationName": "东城区半截河街道办事处",
                 "CollectionTime": HOUR, "PM25": 90.0, "PM10": 45,
                 "CountyName": "东城区"})
    _, groups = detect_high_value_groups(persistent_regional_rows(rows))
    assert len(groups) == 1 and groups[0]["pollutant"] == "PM2.5"
    assert [item["station_name"] for item in groups[0]["stations"]] == ["东城区半截河街道办事处"]
    assert groups[0]["stations"][0]["county_name"] == "东城区"
    assert groups[0]["stations"][0]["peer_count"] == 13


def test_structured_county_and_station_type_reach_detector_and_llm():
    rows = regional_rows([90.7])
    rows[-1]["StationType"] = "township"
    _, groups = detect_high_value_groups(persistent_regional_rows(rows))
    item = groups[0]["stations"][0]
    assert item["county_name"] == "鄢陵县" and item["station_type"] == "township"
    evidence = __import__("app.scenarios.xuchang_town_high_value.message", fromlist=["message_evidence"]).message_evidence(groups[0], {})
    assert evidence["stations"][0]["county_name"] == "鄢陵县"


def test_regional_background_records_higher_neighbour_county():
    rows = persistent_rows(high_pm25=[90])
    for row in rows:
        row["PM10"] = 40
    for index in range(8):
        rows.append({
            "Tsno": f"xc-{index}", "StationName": f"襄城站{index}",
            "CollectionTime": HOUR, "PM25": 115, "PM10": 40,
            "CountyName": "襄城县",
        })
    _, groups = detect_high_value_groups(rows)
    group = groups[0]
    assert group["pollutant"] == "PM2.5"
    regional = group["regional"]
    assert regional["station_count"] == 19
    assert regional["max_value"] == 115.0
    assert regional["max_county_name"] == "襄城县"
    item = group["stations"][0]
    assert item["is_regional_max"] is False
    assert item["regional_max_value"] == 115.0
    assert item["regional_median"] is not None
    assert message_evidence(group, {})["regional"]["max_value"] == 115.0


def test_regional_background_ignores_equipment_extreme_station():
    rows = persistent_rows(high_pm25=[90])
    for row in rows:
        row["PM10"] = 40
    for index, value in enumerate([20, 22, 24, 26, 28, 30, 32, 34]):
        rows.append({
            "Tsno": f"xc-{index}", "StationName": f"襄城站{index}",
            "CollectionTime": HOUR, "PM25": value, "PM10": 40,
            "CountyName": "襄城县",
        })
    rows.append({
        "Tsno": "xc-bad", "StationName": "襄城异常站",
        "CollectionTime": HOUR, "PM25": 960, "PM10": 40,
        "CountyName": "襄城县",
    })
    _, groups = detect_high_value_groups(rows)
    alerts = [item for group in groups for item in group["alerts"]]
    assert any(
        item["equipment_reason"] == "moderate_or_worse_extreme_outlier"
        for item in alerts
    )
    assert groups[0]["regional"]["max_value"] == 90.0
    assert groups[0]["regional"]["max_county_name"] == "鄢陵县"


def test_light_pollution_extreme_level_gap_is_not_equipment_anomaly():
    rows = regional_rows([111])
    _, groups = detect_high_value_groups(persistent_regional_rows(rows))
    item = groups[0]["stations"][0]
    assert item["level_name"] == "轻度污染"
    assert item["level_difference"] >= 2
    assert not item["equipment_suspected"]


def test_moderate_extreme_is_filtered_but_does_not_hide_other_isolated_station():
    rows = persistent_regional_rows(regional_rows([125.3, 90.7, 59.7, 49.05, 48.96, 48.2, 44.8, 42.8]))
    for row in rows:
        if row["Tsno"] == "high-0" and row["CollectionTime"] < HOUR:
            row["PM25"] = 20
    _, groups = detect_high_value_groups(rows)
    group = groups[0]
    assert any(item["equipment_reason"] == "moderate_or_worse_extreme_outlier" for item in group["alerts"])
    assert [item["value"] for item in group["stations"]] == [90.7]


def test_equipment_anomaly_requires_two_level_gap_even_at_extreme_z():
    rows = persistent_rows(high_pm25=[130])
    for row in rows:
        if row["Tsno"].startswith("normal-"):
            index = int(row["Tsno"].split("-")[-1])
            row["PM25"] = 80 + (index % 3) * 2
    _, groups = detect_high_value_groups(rows)
    item = groups[0]["alerts"][0]
    assert item["level_name"] == "中度污染"
    assert item["level_difference"] == 1
    assert item["modified_z"] >= 8
    assert not item["equipment_suspected"]


def test_equipment_anomaly_allows_two_level_gap_at_moderate_pollution():
    rows = rows_for(high_pm25=[137])
    for index, row in enumerate(rows[:10]):
        row["PM25"] = 38 + index % 2
    _, groups = detect_high_value_groups(rows)
    item = groups[0]["alerts"][0]
    assert item["peer_level_name"] == "良"
    assert item["level_name"] == "中度污染"
    assert item["level_difference"] == 2
    assert item["modified_z"] >= 8
    assert item["equipment_suspected"]


def test_modified_z_is_evidence_not_equipment_anomaly():
    rows = persistent_rows(high_pm25=[95])
    for row in rows:
        if row["Tsno"].startswith("normal-"):
            index = int(row["Tsno"].split("-")[-1])
            row["PM25"] = 20 + (index % 3) * 3
    _, groups = detect_high_value_groups(rows)
    item = groups[0]["alerts"][0]
    assert item["modified_z"] >= 8
    assert not item["equipment_suspected"] and groups[0]["stations"] == [item]


@pytest.mark.asyncio
async def test_llm_receives_structured_evidence_and_organizes_text():
    class LLM:
        def __init__(self):
            self.request = None

        async def chat_anthropic(self, messages, **_kwargs):
            self.request = messages[0]["content"]
            return {"content": [{"type": "text", "text": "【乡镇高值提醒】丁庄站PM10小时浓度偏高，请加强排查。"}]}

        def clean_thinking_tags(self, text):
            return text

    rows = persistent_rows(high_pm25=[90])
    _, groups = detect_high_value_groups(rows)
    llm = LLM()
    message = await render_message(groups[0], {}, llm=llm)
    assert message.startswith("【乡镇高值提醒】")
    assert '"stations"' in llm.request and '"weather"' in llm.request
    assert '"regional"' in llm.request
    assert '"value": 90.0' in llm.request and '"baseline"' in llm.request


@pytest.mark.asyncio
async def test_render_message_prepends_title_when_llm_omits():
    class LLM:
        async def chat_anthropic(self, messages, **_kwargs):
            return {"content": [{"type": "text", "text": "当前北风约3米/秒，高值镇0 PM2.5偏高。"}]}

        def clean_thinking_tags(self, text):
            return text

    rows = persistent_rows(high_pm25=[90])
    _, groups = detect_high_value_groups(rows)
    message = await render_message(groups[0], {}, llm=LLM())
    assert message.startswith("【乡镇高值提醒】")
    assert message.count("【乡镇高值提醒】") == 1


@pytest.mark.asyncio
async def test_message_format_and_weather(monkeypatch, tmp_path):
    rows = persistent_rows(high_pm25=[90])
    for row in rows:
        if row["Tsno"] == "pm25-0":
            row["StationName"] = "魏都区颍昌街道办事处"
            row["PM25"] = 75.5
    fetcher, sent = build(monkeypatch, tmp_path, rows)
    await fetcher.fetch_and_store()
    message = sent[0][0][1]
    assert message.startswith("【乡镇高值提醒】14时00分乡镇及办事处站数据显示魏都区颍昌街道办事处PM2.5浓度实时小时数据为75.5微克/立方米")
    assert "请属地加强上风向及站点周边污染源排查，当前气象情况：" in message
    assert "温度8.2℃" in message and "西北风" in message and "风速2.3米/秒" in message
    assert sent[0][1]["media"] == ["registry/map.png"]


@pytest.mark.asyncio
async def test_missing_weather_still_sends_with_explicit_clause(monkeypatch, tmp_path):
    fetcher, sent = build(monkeypatch, tmp_path, persistent_rows(high_pm25=[90]), weather=Weather(False))
    await fetcher.fetch_and_store()
    assert "当前气象情况：暂无可用气象观测。" in sent[0][0][1]


@pytest.mark.asyncio
async def test_same_hour_group_is_idempotent(monkeypatch, tmp_path):
    fetcher, sent = build(monkeypatch, tmp_path, persistent_rows(high_pm25=[90], high_pm10=[170]))
    first = await fetcher.fetch_and_store()
    second = await fetcher.fetch_and_store()
    assert first["sent"] == 2 and second["sent"] == 0
    assert second["status"] == "no_alert_or_duplicate" and len(sent) == 2


@pytest.mark.asyncio
async def test_screenshot_failure_never_sends(monkeypatch, tmp_path):
    def fail(*_args):
        raise RuntimeError("browser unavailable")
    fetcher, sent = build(monkeypatch, tmp_path, persistent_rows(high_pm25=[90]), capture=fail)
    result = await fetcher.fetch_and_store()
    assert result["status"] == "completed" and result["failed_groups"] == 1 and not sent
    assert fetcher.state._load()["history"][0]["status"] == "screenshot_failed"


@pytest.mark.asyncio
async def test_no_data_and_stale_are_safe(monkeypatch, tmp_path):
    empty, sent = build(monkeypatch, tmp_path, [])
    assert (await empty.fetch_and_store())["status"] == "no_data"
    stale, _ = build(monkeypatch, tmp_path, persistent_rows(high_pm25=[90]))
    stale.now_factory = lambda: NOW + timedelta(hours=4)
    assert (await stale.fetch_and_store())["status"] == "stale"
    assert not sent


def _phase_rows(pm25_values, station_types):
    rows = persistent_rows(high_pm25=pm25_values)
    high_rows = [row for row in rows if row["Tsno"].startswith("pm25-")]
    for row, station_type in zip(high_rows, station_types):
        row["StationType"] = station_type
    return rows


@pytest.mark.asyncio
async def test_early_phase_uses_township_and_office_only(monkeypatch, tmp_path):
    calls = []
    fetcher, sent = build(
        monkeypatch, tmp_path, persistent_rows(high_pm25=[90]),
        capture=lambda *args: calls.append(args) or "registry/map-early.png",
    )
    result = await fetcher.fetch_and_store()
    assert result["sent"] == 1 and result["phase"] == "early"
    assert fetcher.schedule == "7 * * * *"
    assert fetcher.name == "xuchang_town_high_value_alert_fetcher"
    assert calls[0][3] == ["townships", "office"]
    assert calls[0][4] == "early"


def build_phase(phase, rows, state, sent, capture):
    fetcher = XuchangTownHighValueAlertFetcher(
        phase=phase, repository=Rows(rows), weather_repository=Weather(),
        state=state, capture=capture,
        enqueue=lambda *args, **kwargs: sent.append((args, kwargs)) or {"id": str(len(sent))},
        now_factory=lambda: NOW,
    )

    async def fake_renderer(group, weather):
        return "、".join(item["station_name"] for item in group["stations"])

    fetcher.message_renderer = fake_renderer
    return fetcher


@pytest.mark.asyncio
async def test_late_phase_sends_only_stations_not_sent_by_early(monkeypatch, tmp_path):
    state = AlertStateStore(tmp_path)
    # 早报乡镇 90（轻度）；补报省控 120（中度）为升级，允许同区县再报。
    rows = _phase_rows([90, 120], ["township", "shengkong"])
    sent, early_calls, late_calls = [], [], []

    early = build_phase(
        "early", rows, state, sent,
        lambda *args: early_calls.append(args) or "registry/map-early.png",
    )
    assert (await early.fetch_and_store())["sent"] == 1

    late = build_phase(
        "shengkong", rows, state, sent,
        lambda *args: late_calls.append(args) or "registry/map-late.png",
    )
    result = await late.fetch_and_store()
    assert result["sent"] == 1 and result["phase"] == "shengkong"
    assert late.schedule == "19 * * * *"
    assert late_calls[0][3] == ["townships", "office", "shengkong"]
    assert late_calls[0][4] == "shengkong"
    message = sent[1][0][1]
    assert "高值镇1" in message and "高值镇0" not in message
    assert sent[1][1]["metadata"]["group_id"].endswith("-late")


@pytest.mark.asyncio
async def test_late_phase_catches_county_skipped_by_early(monkeypatch, tmp_path):
    """禹州早报只有 4 个办事处站（<6）跳过；补报加省控后能补推办事处高值。"""
    rows = []
    for hour in (HOUR, HOUR - timedelta(hours=1)):
        for code, value in (
            ("禹州办事处高值", 90), ("禹州办事处1", 30),
            ("禹州办事处2", 32), ("禹州办事处3", 34),
        ):
            rows.append({
                "Tsno": code, "StationName": code, "CollectionTime": hour,
                "PM25": value, "PM10": 40, "CountyName": "禹州市", "StationType": "office",
            })
        for index, value in enumerate((30, 32)):
            rows.append({
                "Tsno": f"禹州省控{index}", "StationName": f"禹州省控{index}",
                "CollectionTime": hour, "PM25": value, "PM10": 40,
                "CountyName": "禹州市", "StationType": "shengkong",
            })
    state = AlertStateStore(tmp_path)
    sent, late_calls = [], []

    early = build_phase("early", rows, state, sent, lambda *args: "registry/map-early.png")
    assert (await early.fetch_and_store())["sent"] == 0

    late = build_phase(
        "shengkong", rows, state, sent,
        lambda *args: late_calls.append(args) or "registry/map-late.png",
    )
    result = await late.fetch_and_store()
    assert result["sent"] == 1 and result["phase"] == "shengkong"
    assert "禹州办事处高值" in sent[0][0][1]
    assert sent[0][1]["metadata"]["group_id"].endswith("-late")


@pytest.mark.asyncio
async def test_late_phase_is_silent_when_nothing_new(monkeypatch, tmp_path):
    state = AlertStateStore(tmp_path)
    rows = _phase_rows([90], ["township"])
    sent, late_calls = [], []

    early = build_phase("early", rows, state, sent, lambda *args: "registry/map-early.png")
    assert (await early.fetch_and_store())["sent"] == 1

    late = build_phase(
        "shengkong", rows, state, sent,
        lambda *args: late_calls.append(args) or "registry/map-late.png",
    )
    result = await late.fetch_and_store()
    assert result["status"] == "no_alert_or_duplicate" and result["sent"] == 0
    assert not late_calls


@pytest.mark.asyncio
async def test_late_phase_suppresses_same_county_without_escalation(monkeypatch, tmp_path):
    state = AlertStateStore(tmp_path)
    # 早报乡镇 120（中度）；补报省控 120（同为中度）不再重复提示。
    rows = _phase_rows([120, 120], ["township", "shengkong"])
    sent = []

    early = build_phase("early", rows, state, sent, lambda *args: "registry/map-early.png")
    assert (await early.fetch_and_store())["sent"] == 1

    late = build_phase("shengkong", rows, state, sent, lambda *args: "registry/map-late.png")
    result = await late.fetch_and_store()
    assert result["sent"] == 0
    assert len(sent) == 1
    assert any(
        entry["status"] == "same_hour_skipped" for entry in state._load()["history"]
    )


def test_shengkong_requires_moderate_level_but_township_does_not():
    rows = regional_rows([90.7])
    rows[-1]["StationType"] = "shengkong"
    _, shengkong_groups = detect_high_value_groups(persistent_regional_rows(rows))
    assert shengkong_groups == []

    rows[-1]["StationType"] = "township"
    _, township_groups = detect_high_value_groups(persistent_regional_rows(rows))
    assert township_groups and township_groups[0]["stations"]


def test_state_daily_quota_counters(tmp_path):
    state = AlertStateStore(tmp_path)
    day = "2026-11-24"
    assert state.push_count(day, "stations", "1003A") == 0
    state.increment_push(day, "stations", "1003A")
    state.increment_push(day, "stations", "1003A")
    state.increment_push(day, "counties", "鄢陵县")
    assert state.push_count(day, "stations", "1003A") == 2
    assert state.push_count(day, "counties", "鄢陵县") == 1
    assert state.push_count("2026-11-25", "stations", "1003A") == 0


def test_current_layers_drops_stale_layers():
    from app.scenarios.xuchang_town_high_value.screenshot import current_layers

    current, stale = current_layers(
        HOUR,
        ["townships", "office", "shengkong"],
        {
            "townships": HOUR.isoformat(),
            "office": HOUR.isoformat(),
            "shengkong": (HOUR - timedelta(hours=1)).isoformat(),
        },
    )
    assert current == ["townships", "office"]
    assert stale == ["shengkong"]

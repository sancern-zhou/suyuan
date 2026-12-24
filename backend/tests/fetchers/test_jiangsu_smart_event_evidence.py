import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.fetchers.jiangsu_smart_event_evidence import (
    JiangsuSmartEventEvidenceFetcher,
    _compact_result,
    _instrument_pollutant_codes,
    _merge_alarm_sources,
    _package_station_alarm_result,
    _profile,
    _project_instrument_status,
    _project_monitoring_result,
    _qc_severe_only,
    _target_pollutants,
)
from app.tools.jiangsu.legacy_evidence import JiangsuLegacyEvidenceAdapter, filter_diagnostic_alarm_rows


@pytest.mark.parametrize("entrypoint", ["app.main", "app.worker"])
def test_collector_first_imports_with_jiangsu_project(entrypoint, tmp_path):
    # A fresh interpreter ensures earlier test imports cannot mask the cycle.
    script = f"""
from app.fetchers.jiangsu_smart_event_evidence import JiangsuSmartEventEvidenceFetcher
import {entrypoint}
from app.services.jiangsu_smart_event import JiangsuSmartEventService
from app.tools import global_tool_registry
from config.settings import settings

assert settings.project_id == 'jiangsu-ops'
assert global_tool_registry.get_tool('jiangsu_smart_event_workspace') is not None
assert global_tool_registry.get_tool('jiangsu_submit_smart_event_judgment') is not None
service = JiangsuSmartEventService()
assert isinstance(service.evidence_fetcher, JiangsuSmartEventEvidenceFetcher)
assert service.evidence_fetcher is service.evidence_fetcher
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "PROJECT": "jiangsu-ops", "DATA_REGISTRY_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert result.returncode == 0, f"{result.stderr}\n{result.stdout}"


def test_event_profile_routes_alarm_types_to_required_sources():
    assert "qc_history" in _profile({"event_trigger_type": "jiangsu.smart_event.alarm.instrument"})["fetch"]
    assert "station_alarm" in _profile({"event_trigger_type": "jiangsu.smart_event.alarm.power"})["fetch"]
    assert {"acquisition_alarm", "door"}.issubset(
        set(_profile({"event_trigger_type": "jiangsu.smart_event.alarm.network"})["fetch"])
    )
    assert "instrument_status" in _profile({"event_trigger_type": "jiangsu.smart_event.alarm.instrument"})["fetch"]


def test_profiles_fetch_weather_and_comparison_for_all_triggers():
    for trigger in ("power", "network", "environment", "instrument"):
        profile = _profile({"event_trigger_type": f"jiangsu.smart_event.alarm.{trigger}"})
        assert "comparison" in profile["fetch"], trigger
        assert "weather" in profile["fetch"], trigger


def test_profiles_no_longer_fetch_platform_alarm():
    for trigger in ("power", "network", "environment", "instrument"):
        profile = _profile({"event_trigger_type": f"jiangsu.smart_event.alarm.{trigger}"})
        assert "platform_alarm" not in profile["fetch"]


def test_windows_define_event_hour_and_day_scopes():
    windows = JiangsuSmartEventEvidenceFetcher._windows({
        "event_start_time": "2026-09-09T10:15:00+08:00",
        "event_end_time": "2026-09-09T11:20:00+08:00",
    })
    assert windows["event"] == {"start": "2026-09-09 10:15:00", "end": "2026-09-09 11:20:00"}
    # 整点小时区间覆盖起止时间所在小时之间的完整周期（合并桶首末线索）。
    assert windows["hour"] == {"start": "2026-09-09 10:00:00", "end": "2026-09-09 11:59:59"}
    # 当天窗口覆盖事件自然日。
    assert windows["day"] == {"start": "2026-09-09 00:00:00", "end": "2026-09-09 23:59:59"}
    assert windows["station_alarm"]["end"] >= windows["event"]["end"]
    from datetime import datetime, timedelta
    station_start = datetime.fromisoformat(windows["station_alarm"]["start"])
    station_end = datetime.fromisoformat(windows["station_alarm"]["end"])
    assert station_end - station_start == timedelta(hours=24)
    assert windows["station_alarm"] != windows["day"]
    # 起止在同一小时内时区间退化为单个整点小时。
    single = JiangsuSmartEventEvidenceFetcher._windows({
        "event_start_time": "2026-09-09T10:15:00+08:00",
        "event_end_time": "2026-09-09T10:40:00+08:00",
    })
    assert single["hour"] == {"start": "2026-09-09 10:00:00", "end": "2026-09-09 10:59:59"}

    early = JiangsuSmartEventEvidenceFetcher._windows({
        "event_start_time": "2026-09-09T01:15:00+08:00",
    })
    assert early["day"]["start"] == "2026-09-08 19:15:00"
    early_start = datetime.fromisoformat(early["station_alarm"]["start"])
    early_end = datetime.fromisoformat(early["station_alarm"]["end"])
    assert early_end - early_start == timedelta(hours=24)
    assert early["station_alarm"] != early["day"]



def test_compact_result_preserves_declared_nested_record_count():
    result = _compact_result({"success": True, "status": "success", "metadata": {"record_count": 34}, "data": [{"result": {}}]})
    assert result["record_count"] == 34
    assert result["returned_records"] == 1


def test_compact_result_uses_message_as_summary_fallback():
    result = _compact_result({"success": False, "status": "unavailable", "message": "缺少站点归属城市或气象接口尚未配置", "data": []})
    assert result["summary"] == "缺少站点归属城市或气象接口尚未配置"


def test_compact_result_infers_success_from_positive_status():
    weather_like = {"status": "partial", "message": "气象站 响水：22/24 小时", "data": [{}]}
    assert _compact_result(weather_like)["success"] is True
    assert _compact_result({"status": "success", "data": [{}]})["success"] is True
    assert _compact_result({"status": "unavailable", "data": []})["success"] is False
    assert _compact_result({"success": False, "status": "partial", "data": []})["success"] is False


def test_profile_exposes_collection_policy_sources():
    profile = _profile({"event_trigger_type": "jiangsu.smart_event.alarm.power"})
    assert profile["fetch"][:2] == ["monitoring", "station_alarm"]


def test_target_pollutants_extracted_from_clue_tags():
    event = {
        "primary_clue_tag": "浓度超限",
        "alarm_content": "PM2.5 小时浓度超过阈值",
        "clue_tags": [{"tag_category": "报警", "tag_name": "单仪器断数", "tag_object": "SO2"}],
    }
    assert _target_pollutants(event) == ["PM2.5", "SO2"]
    assert _target_pollutants({"primary_clue_tag": "供电报警"}) == ["PM10", "PM2.5", "SO2", "NO2", "CO", "O3"]
    # NO2 优先于 NO，避免子串误命中。
    assert _target_pollutants({"alarm_content": "NO2 分析仪故障"}) == ["NO2"]
    assert _instrument_pollutant_codes(["PM2.5", "SO2"]) == ["PM2_5", "PM2.5", "SO2"]


def test_qc_severe_only_keeps_non_qualified_records():
    result = {
        "success": True,
        "status": "success",
        "summary": "质控任务查询完成。",
        "metadata": {},
        "record_count": 3,
        "returned_records": 3,
        "data": [
            {"qcResult": "合格"},
            {"qcResult": "不合格，超过跨度偏差"},
            {"qcResult": ""},
        ],
    }
    filtered = _qc_severe_only(result)
    assert [row["qcResult"] for row in filtered["data"]] == ["不合格，超过跨度偏差"]
    assert filtered["record_count"] == 1
    assert filtered["metadata"]["qc_severe_only"] is True
    assert filtered["metadata"]["total_record_count"] == 3
    assert "1/3" in filtered["summary"]


def test_diagnostic_alarm_filter_removes_software_resource_noise():
    rows = [
        {"subCatalog": 202, "descriptionDE": "【系统空闲物理内存比率低】数值：9.75 %"},
        {"subCatalog": 622, "descriptionDE": "数据库被其他软件打开"},
        {"subCatalog": 231, "descriptionDE": "【数据库有高CPU占用】数值：2750"},
        {"subCatalog": 212, "descriptionDE": "【软件物理内存占用高（加权均值）】数值：253.68 MB"},
        {"subCatalog": 304, "descriptionDE": "执行数据库语句时遇到错误"},
        {"subCatalog": 312, "descriptionDE": "【软件最近错误日志较多】数值：102 项"},
        {"subCatalog": 333, "descriptionDE": "自动更新访问失败"},
        {"subCatalog": 321, "descriptionDE": "【数据重发表堆积】数值：56485 项"},
        {"subCatalog": 331, "descriptionDE": "数据上报到平台接收端失败"},
        {"subCatalog": 335, "descriptionDE": "网络异常：数据传输通讯失败"},
        {"subCatalog": 1251, "descriptionDE": "总管静压突变"},
    ]
    kept, stats = filter_diagnostic_alarm_rows(rows)
    assert [row["subCatalog"] for row in kept] == [321, 331, 335, 1251]
    assert stats == {"source_record_count": 11, "diagnostic_record_count": 4, "suppressed_record_count": 7}


@pytest.mark.asyncio
async def test_acquisition_alarm_source_returns_only_diagnostic_rows(monkeypatch):
    adapter = JiangsuLegacyEvidenceAdapter()

    async def fake_get(path, params):
        return {"result": [
            {"subCatalog": 622, "descriptionDE": "数据库被其他软件打开"},
            {"subCatalog": 706, "descriptionDE": "PM2.5监测设备离线"},
        ]}

    monkeypatch.setattr(adapter, "_get_retry", fake_get)
    result = await adapter.acquisition_alarms(
        station_code="3011A", start_time="2026-09-14 00:00:00", end_time="2026-09-14 23:59:59"
    )
    assert result["record_count"] == 1
    assert result["data"][0]["subCatalog"] == 706
    assert result["metadata"]["alarm_filter"]["suppressed_record_count"] == 1


def _station_alarm_result_with_noise():
    return {
        "success": True,
        "status": "success",
        "summary": "站房告警查询完成：并发查询 1 个站点，返回 6 条告警记录。",
        "metadata": {"record_count": 6, "time_range": ["2026-09-13 17:00:00", "2026-09-14 22:00:00"]},
        "data": [{
            "station": {"station_code": "3011A"},
            "result": {"alarmLogs": [
                {"AlarmType": 231, "Description": "【数据库有高CPU占用】数值：2641"},
                {"AlarmType": 212, "Description": "【软件物理内存占用高（加权均值）】数值：567.23 MB"},
                {"AlarmType": 622, "Description": "从数据库执行批量插入时遇到错误"},
                # catalog 缺失时按文案兜底过滤。
                {"AlarmType": 0, "Description": "【数据库有高IO占用】数值：36381"},
                {"AlarmType": 750, "Description": "SO2 分析仪状态异常"},
                {"AlarmType": 1216, "Description": "【站房温度】数值：30.1"},
            ],
                "alarmStatistics": [{"name": "仪器状态", "count": 1}, {"name": "动力环境", "count": 1}],
                "alarmState": {"staTemp": 1},
            },
            "success": True,
        }],
    }


def test_station_alarm_packaging_keeps_all_filtered_diagnostic_detail():
    packaged = _package_station_alarm_result(_station_alarm_result_with_noise())
    rows = packaged["data"][0]["result"]["alarmLogs"]
    assert [row["AlarmType"] for row in rows] == [750, 1216]
    # 数采报警接口没有的统计与状态位原样保留。
    inner = packaged["data"][0]["result"]
    assert inner["alarmStatistics"] == [{"name": "仪器状态", "count": 1}, {"name": "动力环境", "count": 1}]
    assert inner["alarmState"] == {"staTemp": 1}
    assert packaged["metadata"]["record_count"] == 2
    assert packaged["metadata"]["alarm_filter"] == {
        "source_record_count": 6,
        "diagnostic_record_count": 2,
        "suppressed_record_count": 4,
    }
    assert packaged["metadata"]["station_alarm_trim"]["power_environment_record_count"] == 1
    assert "同窗" not in packaged["summary"]
    assert "动环类 1 条" in packaged["summary"]


def test_station_alarm_packaging_does_not_mutate_shared_gate_result():
    source = _station_alarm_result_with_noise()
    packaged = _package_station_alarm_result(source)
    # 动环门控消费的是同一 task 的完整结果：入包裁剪不得改写共享对象。
    gate_rows = source["data"][0]["result"]["alarmLogs"]
    assert [row["AlarmType"] for row in gate_rows] == [231, 212, 622, 0, 750, 1216]
    assert packaged is not source


def test_merge_alarm_sources_preserves_source_ranges_and_overlapping_rows():
    station = {
        "metadata": {"time_range": ["2026-12-20 02:00:00", "2026-12-21 02:00:00"]},
        "data": [{"result": {"alarmLogs": [
            {"alarmId": "s1", "alarmTime": "2026-12-20 19:00:00", "resumeTime": "2026-12-21 03:00:00"}
        ]}}],
    }
    acquisition = {"metadata": {"query": {
        "start_time": "2026-12-20 00:00:00", "end_time": "2026-12-20 23:59:59"
    }}, "data": [{"id": "a1", "lauchTime": "2026-12-20 19:00:00"}]}

    merged = _merge_alarm_sources(station, acquisition, {
        "start": "2026-12-21 01:00:00", "end": "2026-12-21 02:00:00"
    })

    assert [row["source"] for row in merged["records"]] == ["station_alarm", "acquisition_alarm"]
    assert merged["event_overlap_count"] == 1
    assert merged["same_window"] is False
    assert merged["station_time_range"] != merged["acquisition_time_range"]


def test_station_alarm_packaging_passthrough_failed_result():
    failed = {"success": False, "status": "failed", "summary": "站房告警查询失败", "data": []}
    assert _package_station_alarm_result(failed) is failed
    assert _package_station_alarm_result(None) is None


@pytest.mark.asyncio
async def test_fetch_wires_station_alarm_packaging(monkeypatch):
    class StubStationAlarmTool:
        async def execute(self, **kwargs):
            return _station_alarm_result_with_noise()

    class StubLegacyAdapter:
        async def acquisition_alarms(self, **kwargs):
            return {"success": True, "status": "empty", "summary": "数采报警查询完成。", "data": []}

        async def door_records(self, **kwargs):
            return {"success": True, "status": "empty", "summary": "门禁记录查询完成。", "data": []}

    class StubQcTool:
        async def execute(self, **kwargs):
            return {"success": True, "status": "empty", "summary": "质控任务查询完成。", "data": []}

    async def stub_source(*args, **kwargs):
        return {"success": True, "status": "empty", "summary": "ok", "data": []}

    fetcher = JiangsuSmartEventEvidenceFetcher(
        station_alarm_tool=StubStationAlarmTool(),
        legacy_adapter=StubLegacyAdapter(),
        qc_history_tool=StubQcTool(),
        weather_fetcher=stub_source,
    )
    monkeypatch.setattr(fetcher, "_monitoring", stub_source)
    monkeypatch.setattr(fetcher, "_instrument_status", stub_source)
    monkeypatch.setattr(fetcher, "_environment", stub_source)
    monkeypatch.setattr(fetcher, "_comparison", stub_source)
    monkeypatch.setattr(fetcher, "_compliance", stub_source)

    package = await fetcher.fetch({
        "event_id": "alarm:1",
        "site_id": "3011A",
        "site_name": "测试站",
        "event_trigger_type": "jiangsu.smart_event.alarm.power",
        "event_start_time": "2026-09-14T17:00:00+08:00",
        "event_end_time": "2026-09-14T22:00:00+08:00",
    })

    source = package["sources"]["station_alarm"]
    rows = source["data"][0]["result"]["alarmLogs"]
    # 站房保留过滤后的全部诊断明细，不假设与数采源同窗或可逐条匹配。
    assert [row["AlarmType"] for row in rows] == [750, 1216]
    assert source["metadata"]["alarm_filter"]["suppressed_record_count"] == 4
    assert source["metadata"]["station_alarm_trim"]["power_environment_record_count"] == 1
    assert source["metadata"]["time_range"] == ["2026-09-13 17:00:00", "2026-09-14 22:00:00"]


def test_power_environment_alarm_classification():
    from app.fetchers.jiangsu_smart_event_evidence import (
        _is_power_environment_alarm,
        _power_environment_alarms,
    )
    assert _is_power_environment_alarm({"AlarmType": 1216})  # 站房温度
    assert _is_power_environment_alarm({"AlarmType": 1213})  # IB 电流
    assert not _is_power_environment_alarm({"AlarmType": 1205})  # 水浸
    assert not _is_power_environment_alarm({"AlarmType": 1207})  # 火警
    assert not _is_power_environment_alarm({"AlarmType": 1218})  # 采样总管温度
    assert not _is_power_environment_alarm({"AlarmType": 750})  # 仪器状态
    station_alarm_result = {
        "success": True,
        "data": [{
            "station": {"station_code": "3011A"},
            "result": {
                "alarmLogs": [
                    {"AlarmType": 750, "Description": "SO2 状态异常"},
                    {"AlarmType": 1216, "Description": "站房温度超限"},
                ],
            },
            "success": True,
        }],
    }
    env_alarms = _power_environment_alarms(station_alarm_result)
    assert [row["AlarmType"] for row in env_alarms] == [1216]


@pytest.mark.asyncio
async def test_legacy_adapter_normalizes_instrument_and_door_payloads(monkeypatch):
    adapter = JiangsuLegacyEvidenceAdapter()

    async def fake_post(path, payload):
        return {"result": [{"path": path, "value": 1, "pollutantCode": "SO2"}, {"pollutantCode": "O3", "value": 2}]}

    async def fake_get(path, params):
        return {"result": {"list": [{"path": path, "params": params}]}}

    monkeypatch.setattr(adapter, "_post_retry", fake_post)
    monkeypatch.setattr(adapter, "_get_retry", fake_get)
    instrument = await adapter.instrument_status(
        station_code="3011A", start_time="2026-09-09 00:00:00", end_time="2026-09-09 01:00:00",
        pollutant_codes=["SO2"],
    )
    door = await adapter.door_records(
        station_code="3011A", start_time="2026-09-09 00:00:00", end_time="2026-09-09 01:00:00"
    )
    assert instrument["status"] == "success"
    assert instrument["record_count"] == 2
    assert instrument["metadata"]["query"]["pollutant_codes"] == ["SO2"]
    assert door["status"] == "success"
    assert door["record_count"] == 1


@pytest.mark.asyncio
async def test_video_gap_is_explicit_when_station_is_missing():
    package = await JiangsuSmartEventEvidenceFetcher().fetch({"event_id": "e1", "event_start_time": "2026-09-09T10:00:00+08:00"})
    assert package["status"] == "failed"
    assert any(gap["source"] == "video" for gap in package["gaps"])
    assert any(gap["source"] == "station" for gap in package["gaps"])


class StubStationDataTool:
    def __init__(self, directory, records_by_code):
        self.directory = directory
        self.records_by_code = records_by_code
        self.calls = []

    async def fetch_station_directory(self):
        return self.directory

    async def fetch_raw_records(self, *, data_kind, station_codes, start_time, end_time, data_type, station_type):
        self.calls.append({
            "data_kind": data_kind,
            "station_codes": list(station_codes),
            "start_time": start_time,
            "end_time": end_time,
        })
        records = [dict(row) for code in station_codes for row in self.records_by_code.get(code, [])]
        return records, {"codes": list(station_codes)}


@pytest.mark.asyncio
async def test_monitoring_fetches_hourly_and_five_minute_marks_for_day():
    tool = StubStationDataTool([], {})
    fetcher = JiangsuSmartEventEvidenceFetcher(station_data_tool=tool)
    windows = JiangsuSmartEventEvidenceFetcher._windows({
        "event_start_time": "2026-09-09T10:15:00+08:00",
    })
    result = await fetcher._monitoring("3011A", windows)
    calls = {call["data_kind"]: call for call in tool.calls}
    assert calls["station_hour"]["start_time"] == "2026-09-09 00:00:00"
    assert calls["station_hour"]["end_time"] == "2026-09-09 23:59:59"
    assert len(tool.calls) == 2
    assert set(calls) == {"station_hour", "station_5minute"}
    assert set(result["data"]) == set(calls)
    assert result["status"] == "empty"
    assert result["success"] is True


def _alarm_gate_result(alarm_type, *, success=True):
    return {
        "success": success,
        "status": "success" if success else "failed",
        "summary": "站房告警查询完成。" if success else "站房告警查询失败",
        "data": [{
            "station": {"station_code": "3011A"},
            "result": {"alarmLogs": [{"AlarmType": alarm_type, "Description": "测试告警"}]},
            "success": success,
        }],
    }


class StubEnvironmentTool:
    def __init__(self):
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        return {"status": "success", "success": True, "data": {"tableData": [{}]}}


@pytest.mark.asyncio
async def test_compliance_queries_all_work_order_types():
    class WorkOrderTool:
        def __init__(self):
            self.calls = []

        async def execute(self, **kwargs):
            self.calls.append(kwargs)
            return {"status": "empty", "success": True, "data": []}

    tool = WorkOrderTool()
    fetcher = JiangsuSmartEventEvidenceFetcher(work_order_tool=tool)
    result = await fetcher._compliance(
        "3011A", {"start": "2026-09-14 00:00:00", "end": "2026-09-14 23:59:59"}
    )

    assert result["status"] == "empty"
    assert tool.calls[0]["order_types"] == []
    assert tool.calls[0]["station_codes"] == ["3011A"]
    assert tool.calls[0]["workflow_statuses"] == ["ToAssign", "ToAccept", "Doing", "Finish"]


@pytest.mark.asyncio
async def test_resolve_city_falls_back_to_station_directory():
    directory = [{"stationCode": "3011A", "cityName": "南通市"}]
    fetcher = JiangsuSmartEventEvidenceFetcher(station_data_tool=StubStationDataTool(directory, {}))
    assert await fetcher._resolve_city("3011A") == "南通市"
    assert await fetcher._resolve_city("XXXX") == ""


@pytest.mark.asyncio
async def test_resolve_city_swallows_directory_failure():
    class BrokenDirectoryTool:
        async def fetch_station_directory(self):
            raise RuntimeError("目录接口不可用")

    fetcher = JiangsuSmartEventEvidenceFetcher(station_data_tool=BrokenDirectoryTool())
    assert await fetcher._resolve_city("3011A") == ""


@pytest.mark.asyncio
async def test_environment_skipped_without_power_environment_alarms():
    environment_tool = StubEnvironmentTool()
    fetcher = JiangsuSmartEventEvidenceFetcher(environment_tool=environment_tool)
    windows = JiangsuSmartEventEvidenceFetcher._windows({"event_start_time": "2026-09-09T10:15:00+08:00"})

    async def gate():
        return _alarm_gate_result(750)  # 仪器状态类告警，非动环。

    result = await fetcher._environment({"site_id": "3011A"}, "3011A", windows, gate())
    assert result["status"] == "skipped"
    assert result["success"] is True
    assert result["gate"]["environment_alarm_count"] == 0
    assert environment_tool.calls == []


@pytest.mark.asyncio
async def test_environment_fetches_hour_window_when_power_environment_alarm_exists():
    environment_tool = StubEnvironmentTool()
    fetcher = JiangsuSmartEventEvidenceFetcher(environment_tool=environment_tool)
    windows = JiangsuSmartEventEvidenceFetcher._windows({"event_start_time": "2026-09-09T10:15:00+08:00"})

    async def gate():
        return _alarm_gate_result(1216)  # 站房温度告警，动环类。

    result = await fetcher._environment({"site_id": "3011A"}, "3011A", windows, gate())
    assert result["success"] is True
    assert result["gate"]["environment_alarm_count"] == 1
    assert environment_tool.calls[0]["start_time"] == "2026-09-09 10:00:00"
    assert environment_tool.calls[0]["end_time"] == "2026-09-09 10:59:59"


@pytest.mark.asyncio
async def test_environment_marks_gap_when_alarm_logs_unavailable():
    environment_tool = StubEnvironmentTool()
    fetcher = JiangsuSmartEventEvidenceFetcher(environment_tool=environment_tool)
    windows = JiangsuSmartEventEvidenceFetcher._windows({"event_start_time": "2026-09-09T10:15:00+08:00"})

    async def gate():
        return _alarm_gate_result(1216, success=False)

    result = await fetcher._environment({"site_id": "3011A"}, "3011A", windows, gate())
    assert result["success"] is False
    assert result["status"] == "failed"
    assert result["gate"]["available"] is False
    assert environment_tool.calls == []


@pytest.mark.asyncio
async def test_comparison_computes_regional_deltas_for_nearby_and_city_rest():
    directory = [
        {"stationCode": "A", "positionName": "本站", "cityName": "南通", "districtCode": "D1", "districtName": "如皋", "stationTypeName": "省控"},
        {"stationCode": "B", "positionName": "邻站", "cityName": "南通", "districtCode": "D1", "districtName": "如皋", "stationTypeName": "省控"},
        {"stationCode": "C", "positionName": "外区站", "cityName": "南通", "districtCode": "D2", "districtName": "海安", "stationTypeName": "省控"},
    ]
    records_by_code = {
        # 12:00 的记录落在事件窗口外，必须被均值过滤。
        "A": [
            {"stationCode": "A", "timePoint": "2026-09-09 10:00:00", "pM10": 90, "sO2": 10},
            {"stationCode": "A", "timePoint": "2026-09-09 11:00:00", "pM10": 110, "sO2": 12},
            {"stationCode": "A", "timePoint": "2026-09-09 12:00:00", "pM10": 999, "sO2": 99},
        ],
        "B": [
            {"stationCode": "B", "timePoint": "2026-09-09 10:00:00", "pM10": 100, "sO2": 11},
            {"stationCode": "B", "timePoint": "2026-09-09 11:00:00", "pM10": 140, "sO2": 11},
        ],
        "C": [
            {"stationCode": "C", "timePoint": "2026-09-09 10:00:00", "pM10": 140, "sO2": 9},
            {"stationCode": "C", "timePoint": "2026-09-09 11:00:00", "pM10": 140, "sO2": 9},
        ],
    }
    fetcher = JiangsuSmartEventEvidenceFetcher(
        station_data_tool=StubStationDataTool(directory, records_by_code)
    )
    windows = {
        "event": {"start": "2026-09-09 10:00:00", "end": "2026-09-09 11:00:00"},
        "hour": {"start": "2026-09-09 10:00:00", "end": "2026-09-09 10:59:59"},
        "day": {"start": "2026-09-09 00:00:00", "end": "2026-09-09 23:59:59"},
        "station_alarm": {"start": "2026-09-08 10:00:00", "end": "2026-09-09 11:00:00"},
    }

    result = await fetcher._comparison(
        {"site_name": "本站", "city_name": "南通", "district_name": "如皋"}, "A", windows
    )

    assert result["success"] is True
    deltas = result["regional_deltas"]
    assert deltas["pollutant_order"][0] == "PM10"
    assert deltas["target_station"]["means"] == {"PM10": 100.0, "SO2": 11.0}
    # 周边 = 同区县省控站（B）；全市其余 = 同城全部省控站去本站（B、C）。
    assert deltas["nearby_stations"]["station_count"] == 1
    assert deltas["nearby_stations"]["means"] == {"PM10": 120.0, "SO2": 11.0}
    assert deltas["city_rest_stations"]["station_count"] == 2
    assert deltas["city_rest_stations"]["means"] == {"PM10": 130.0, "SO2": 10.0}
    assert deltas["nearby_station_delta"]["PM10"] == -20.0
    assert deltas["nearby_station_delta_pct"]["PM10"] == -16.7
    assert deltas["same_city_delta"]["PM10"] == -30.0
    assert deltas["same_city_delta_pct"]["PM10"] == -23.1
    assert deltas["trend_comparison"]["PM10"]["target_direction"] == "上升"
    assert deltas["trend_comparison"]["PM10"]["nearby_direction"] == "上升"
    assert deltas["trend_comparison"]["PM10"]["direction_consistent"] is True
    assert deltas["trend_comparison"]["PM10"]["consistency"] == "一致"
    assert deltas["trend_comparison"]["PM10"]["pearson_correlation"] is None
    # 事件窗口趋势对比只统计窗口内小时（12:00 记录不参与）。
    assert deltas["event_trend_comparison"]["PM10"]["target_direction"] == "上升"
    assert deltas["event_trend_comparison"]["PM10"]["nearby_direction"] == "上升"
    assert deltas["event_trend_comparison"]["PM10"]["aligned_hours"] == 2
    # 逐小时对齐序列覆盖事件窗口前后各 3 小时，窗口外小时保留占位行。
    alignment = {row["time"]: row for row in deltas["event_hourly_alignment"]}
    assert "2026-09-09T07:00:00" in alignment
    assert alignment["2026-09-09T07:00:00"]["target"] == {}
    assert alignment["2026-09-09T10:00:00"]["target"]["PM10"] == 90
    assert alignment["2026-09-09T10:00:00"]["nearby"]["PM10"] == 100
    assert alignment["2026-09-09T11:00:00"]["target"]["PM10"] == 110
    assert alignment["2026-09-09T11:00:00"]["nearby"]["PM10"] == 140
    # 展示数据保留同区站 + 本站的原始记录。
    assert result["record_count"] == 5
    assert {row["stationCode"] for row in result["data"]} == {"A", "B"}
    assert {row["stationName"] for row in result["data"]} == {"本站", "邻站"}


@pytest.mark.asyncio
async def test_comparison_alignment_stops_at_collection_time():
    directory = [
        {"stationCode": "A", "positionName": "本站", "cityName": "南通", "districtCode": "D1", "districtName": "如皋", "stationTypeName": "省控"},
        {"stationCode": "B", "positionName": "邻站", "cityName": "南通", "districtCode": "D1", "districtName": "如皋", "stationTypeName": "省控"},
    ]
    records_by_code = {
        "A": [{"stationCode": "A", "timePoint": "2026-09-09 10:00:00", "pM10": 90}],
        "B": [{"stationCode": "B", "timePoint": "2026-09-09 10:00:00", "pM10": 100}],
    }
    fetcher = JiangsuSmartEventEvidenceFetcher(
        station_data_tool=StubStationDataTool(directory, records_by_code)
    )
    windows = {
        "event": {"start": "2026-09-09 10:00:00", "end": "2026-09-09 10:00:00"},
        "hour": {"start": "2026-09-09 10:00:00", "end": "2026-09-09 10:59:59"},
        "day": {"start": "2026-09-09 00:00:00", "end": "2026-09-09 23:59:59"},
    }
    result = await fetcher._comparison(
        {"site_name": "本站", "city_name": "南通", "district_name": "如皋"}, "A", windows,
        as_of="2026-09-09 10:26:00",
    )
    times = [row["time"] for row in result["regional_deltas"]["event_hourly_alignment"]]
    assert times[0] == "2026-09-09T07:00:00"
    assert times[-1] == "2026-09-09T10:00:00"
    assert "2026-09-09T11:00:00" not in times


def test_target_pollutants_reads_all_merged_alarm_contents():
    assert _target_pollutants({"evidence": {"alarms": [
        {"content": "PM₂.₅浓度异常"}, {"alarmContent": "SO₂-API-M100流量异常"},
        {"description": "二氧化氮分析仪故障"},
    ], "alarm": {"content": "PM10采样异常"}}}) == ["PM10", "PM2.5", "SO2", "NO2"]


@pytest.mark.asyncio
async def test_instrument_status_defaults_to_six_pollutants(monkeypatch):
    adapter = JiangsuLegacyEvidenceAdapter()
    calls = []
    async def fake_post(path, payload):
        calls.append(payload)
        return {"result": [{"pollutantCode": "SO2"}]}
    monkeypatch.setattr(adapter, "_post_retry", fake_post)
    result = await adapter.instrument_status(station_code="3011A", start_time="start", end_time="end", pollutant_codes=[])
    assert result["status"] == "success"
    assert len(calls) == 2
    assert calls[0]["PollutantCodes"] == ["PM10", "PM2_5", "PM2.5", "SO2", "NO2", "CO", "O3"]


def test_instrument_row_filter_matches_pm25_aliases_and_rejects_other_instruments():
    from app.tools.jiangsu.legacy_evidence import filter_instrument_rows
    rows = [{"pollutantCode": "PM2_5"}, {"pollutantName": "PM2.5"}, {"pollutantCode": "PM10"}, {"statusName": "流量"}]
    assert filter_instrument_rows({"items": rows}, ["PM2.5"]) == rows[:2]


def test_target_pollutants_does_not_expand_from_automatic_monitoring_tags():
    event = {"alarm_content": "PM2.5浓度偏差报警", "clue_tags": [
        {"detected": True, "tag_category": "数据", "tag_object": "SO2"},
        {"detected": True, "tag_category": "数据", "tag_object": "NO2"},
    ]}
    assert _target_pollutants(event) == ["PM2.5"]


def test_merged_alarm_pollutants_accumulate_and_deduplicate():
    event = {"evidence": {"alarms": [{"content": "PM2.5偏差报警"}]}}
    assert _target_pollutants(event) == ["PM2.5"]
    event["evidence"]["alarms"].append({"content": "SO2采样流量异常"})
    assert _target_pollutants(event) == ["PM2.5", "SO2"]
    event["evidence"]["alarms"].append({"content": "PM2_5浓度超限"})
    assert _target_pollutants(event) == ["PM2.5", "SO2"]


@pytest.mark.asyncio
@pytest.mark.parametrize('rows,success,status,expected', [
    ([], True, 'skipped', []),
    ([{'subCatalog': 1205, 'lauchTime': '2026-09-10T10:01:00'}], True, 'skipped', []),
    ([{'subCatalog': 735, 'lauchTime': '2026-09-10T10:01:00', 'descriptionDE': 'PM2.5浓度突变'}], True, 'success', ['PM2_5', 'PM2.5']),
    ([{'subCatalog': 735, 'lauchTime': '2026-09-09T10:00:00', 'resumeTime': '2026-09-10T10:10:00', 'descriptionDE': 'PM2.5异常'}], True, 'success', ['PM2_5', 'PM2.5']),
    ([{'subCatalog': 735, 'lauchTime': '2026-09-09T10:00:00', 'resumeTime': '2026-09-10T09:59:59'}], True, 'skipped', []),
    ([{'subCatalog': 735, 'lauchTime': '2026-09-10T10:01:00', 'descriptionDE': 'O3异常'}], True, 'skipped', []),
    ([], False, 'failed', []),
    ([{'subCatalog': 735, 'lauchTime': 'invalid'}], True, 'failed', []),
])
async def test_instrument_alarm_gate(rows, success, status, expected):
    calls = []
    class Adapter:
        async def instrument_alarm_logs(self, **kwargs):
            assert kwargs['start_time'] == '2026-09-03 10:00:00'
            return {'success': success, 'data': rows}
        async def instrument_status(self, **kwargs):
            calls.append(kwargs)
            return {'success': True, 'status': 'success', 'data': {}, 'record_count': 1}
    fetcher = JiangsuSmartEventEvidenceFetcher(legacy_adapter=Adapter())
    event = {'alarm_content': 'PM2.5和SO2异常', 'event_start_time': '2026-09-10T10:00:00+08:00'}
    result = await fetcher._instrument_status(event, '3013A', fetcher._windows(event))
    assert result['status'] == status
    assert [call['pollutant_codes'] for call in calls] == ([expected] if expected else [])


@pytest.mark.asyncio
async def test_suspected_instrument_fault_fetches_known_target_without_alarm():
    calls = []

    class Adapter:
        async def instrument_alarm_logs(self, **kwargs):
            return {"success": True, "data": []}

        async def instrument_status(self, **kwargs):
            calls.append(kwargs)
            return {"success": True, "status": "success", "record_count": 0, "data": {"five_minute": [], "hour": []}}

    fetcher = JiangsuSmartEventEvidenceFetcher(legacy_adapter=Adapter())
    event = {"event_type": "疑似仪器故障", "alarm_content": "SO2采样流量异常",
             "event_start_time": "2026-09-10T10:00:00+08:00"}
    result = await fetcher._instrument_status(event, "3013A", fetcher._windows(event))
    assert result["success"] is True
    assert result["gate"]["alarm_count"] == 0
    assert result["gate"]["fallback_reason"]
    assert calls[0]["pollutant_codes"] == ["SO2"]


@pytest.mark.asyncio
async def test_suspected_instrument_fault_without_target_does_not_fetch_all():
    calls = []

    class Adapter:
        async def instrument_alarm_logs(self, **kwargs):
            return {"success": True, "data": []}

        async def instrument_status(self, **kwargs):
            calls.append(kwargs)
            return {"success": True, "status": "success", "data": {}}

    fetcher = JiangsuSmartEventEvidenceFetcher(legacy_adapter=Adapter())
    event = {"event_type": "疑似仪器故障", "alarm_content": "仪器状态异常", "event_start_time": "2026-09-10T10:00:00+08:00"}
    result = await fetcher._instrument_status(event, "3013A", fetcher._windows(event))
    assert result["status"] == "skipped"
    assert "无法" in result["summary"] or "未确定" in result["summary"]
    assert calls == []


@pytest.mark.asyncio
async def test_non_instrument_event_without_matching_alarm_stays_skipped():
    calls = []

    class Adapter:
        async def instrument_alarm_logs(self, **kwargs):
            return {"success": True, "data": []}

        async def instrument_status(self, **kwargs):
            calls.append(kwargs)
            return {"success": True, "status": "success", "data": {}}

    fetcher = JiangsuSmartEventEvidenceFetcher(legacy_adapter=Adapter())
    event = {"event_type": "疑似外界环境影响", "alarm_content": "PM2.5浓度异常", "event_start_time": "2026-09-10T10:00:00+08:00"}
    result = await fetcher._instrument_status(event, "3013A", fetcher._windows(event))
    assert result["status"] == "skipped"
    assert calls == []


@pytest.mark.asyncio
async def test_instrument_alarm_api_validates_response(monkeypatch):
    adapter = JiangsuLegacyEvidenceAdapter()
    async def get(path, params):
        assert path == 'stationintegrate/StationIntegrate/GetAlarmLogListAsync'
        assert params == [('StationCode', '3013A'), ('TimePoint', 'start'), ('TimePoint', 'end')]
        return {'result': {'unexpected': []}}
    monkeypatch.setattr(adapter, '_get_retry', get)
    result = await adapter.instrument_alarm_logs(station_code='3013A', start_time='start', end_time='end')
    assert result['status'] == 'failed'


def _instrument_status_rows():
    base = {
        "pollutantName": "PM10", "stationCode": "3013A", "stationName": "测试站",
        "areaCode": "01", "areaName": "A区", "cityCode": "02", "cityName": "B市",
        "uniqueCode": "U1", "brand": "METONE", "series": "1020",
        "lowLimit": 0.0, "topLimit": 0.0, "targetUnit": "l/min",
    }
    return [
        {**base, "id": 1, "pollutantCode": "PM10", "statusName": "采样流量",
         "moniterValue": "1.000", "mark": "N", "timePoint": "2026-09-10T10:00:00"},
        {**base, "id": 2, "pollutantCode": "PM10", "statusName": "采样流量",
         "moniterValue": "1.200", "mark": "R", "timePoint": "2026-09-10T10:05:00"},
        {**base, "id": 3, "pollutantCode": "SO2", "pollutantName": "SO2", "statusName": "斜率",
         "moniterValue": "1.05", "mark": "N", "targetUnit": "", "timePoint": "2026-09-10T10:00:00"},
    ]


def test_project_instrument_status_replaces_raw_long_table():
    projection = _project_instrument_status({"five_minute": _instrument_status_rows(), "hour": []})
    assert projection["schema_version"] == "instrument_status_series/v1"
    assert projection["raw_points"] == 3
    assert projection["five_minute"]["station_code"] == "3013A"
    assert projection["five_minute"]["pollutants"]["PM10"]["brand"] == "METONE"
    series = projection["five_minute"]["series"]
    assert [item["param"] for item in series] == ["采样流量"]
    flow = series[0]
    assert flow["abnormal"] == [{"t": "2026-09-10T10:05:00", "v": "1.200", "m": "R"}]
    assert "min" not in flow and "mean" not in flow and "first" not in flow
    assert "id" not in flow and "stationCode" not in flow
    assert projection["five_minute"]["parameter_count"] == 2
    assert projection["five_minute"]["normal_parameter_count"] == 1
    assert projection["five_minute"]["abnormal_count"] == 1


def test_project_instrument_status_passthrough_without_rows():
    assert _project_instrument_status({}) == {}
    assert _project_instrument_status([]) == []
    assert _project_instrument_status({"five_minute": []}) == {"five_minute": []}


def test_project_instrument_status_keeps_summary_but_drops_normal_series():
    rows = _instrument_status_rows()
    for row in rows:
        row["mark"] = "N"
    projection = _project_instrument_status({"five_minute": rows, "hour": []})
    assert projection["status"] == "success_no_abnormal"
    assert projection["abnormal_count"] == 0
    assert projection["parameter_count"] == 2
    assert projection["five_minute"]["series"] == []
    assert projection["five_minute"]["normal_parameter_count"] == 2
    assert "不代表整台仪器正常" in projection["note"]


def test_project_environment_result_keeps_only_marked_anomalies():
    from app.fetchers.jiangsu_smart_event_evidence import _project_environment_result

    result = _project_environment_result({
        "success": True, "status": "success", "record_count": 3,
        "data": {"tableData": [
            {"timepoint": "2026-09-10T10:00:00", "pollutantCode": "VA", "monValue": 220, "mark": "N"},
            {"timepoint": "2026-09-10T11:00:00", "pollutantCode": "VA", "monValue": 245, "mark": "H"},
            {"timepoint": "2026-09-10T12:00:00", "pollutantCode": "VA", "monValue": 221, "mark": "N"},
        ], "chartData": []},
    })
    assert result["evidence_state"] == "abnormal"
    assert result["record_count"] == 1
    assert result["data"]["tableData"] == [{"timepoint": "2026-09-10T11:00:00", "pollutantCode": "VA", "monValue": 245, "mark": "H"}]
    assert result["metadata"]["raw_record_count"] == 3


def test_project_environment_result_never_infers_normal_without_mark_field():
    from app.fetchers.jiangsu_smart_event_evidence import _project_environment_result

    result = _project_environment_result({"success": True, "status": "success", "record_count": 2,
        "data": {"tableData": [{"timepoint": "t1", "value": 20}, {"timepoint": "t2", "value": 21}]}})
    assert result["evidence_state"] == "success_unclassified"
    assert result["data"]["tableData"] == []
    assert "不据此判定正常" in result["summary"]


@pytest.mark.asyncio
async def test_instrument_status_projects_adapter_payload():
    class Adapter:
        async def instrument_alarm_logs(self, **kwargs):
            assert kwargs["start_time"] == "2026-09-03 10:00:00"
            return {"success": True, "data": [
                {"subCatalog": 735, "lauchTime": "2026-09-10T10:01:00", "descriptionDE": "PM10异常"}
            ]}

        async def instrument_status(self, **kwargs):
            return {
                "success": True, "status": "success", "record_count": 3, "metadata": {},
                "data": {"five_minute": _instrument_status_rows(), "hour": []},
            }

    fetcher = JiangsuSmartEventEvidenceFetcher(legacy_adapter=Adapter())
    event = {"alarm_content": "PM10异常", "event_start_time": "2026-09-10T10:00:00+08:00"}
    result = await fetcher._instrument_status(event, "3013A", fetcher._windows(event))
    assert result["data"]["schema_version"] == "instrument_status_series/v1"
    assert result["metadata"]["projection"] == "instrument_status_series/v1"
    assert result["metadata"]["raw_record_count"] == 3
    assert result["metadata"]["abnormal_count"] == 1
    assert result["data"]["status"] == "abnormal"
    assert len(result["data"]["five_minute"]["series"]) == 1
    assert "未发现" in result["summary"] or "发现 1 个" in result["summary"]


def test_project_monitoring_result_drops_internal_columns():
    result = {
        "success": True, "status": "success", "record_count": 1,
        "data": {"station_hour": {"success": True, "status": "success", "data": [
            {"id": 1, "createTime": "t", "modifyTime": "t", "pM10": "10",
             "pM10_IAQI": "5", "timePoint": "2026-09-10T10:00:00"},
        ]}},
    }
    projected = _project_monitoring_result(result)
    inner = projected["data"]["station_hour"]
    row = inner["data"][0]
    assert "id" not in row and "createTime" not in row and "pM10_IAQI" not in row
    assert row["pM10"] == "10" and row["timePoint"] == "2026-09-10T10:00:00"
    assert inner["dropped_fields"] == ["createTime", "id", "modifyTime", "pM10_IAQI"]


@pytest.mark.asyncio
async def test_video_source_fetches_day_window_and_prefetches_images(tmp_path):
    from app.tools.jiangsu.security_alarm_source import SecurityAlarmSourceUnavailable

    class Source:
        def __init__(self):
            self.calls = []
            self.images = []

        async def fetch_window(self, *, station_code, start_time, end_time, limit):
            self.calls.append({
                "station_code": station_code, "start_time": start_time,
                "end_time": end_time, "limit": limit,
            })
            return {"available": True, "truncated": False, "rows": [
                {"id": 101, "alarm_id": 101, "event_id": "evt-101",
                 "event_type": "FaceStrange", "event_type_real": "FaceStrange",
                 "event_type_label": "人脸抓拍告警", "captured_at": "2026-09-09 10:20:00",
                 "station_code": "3011A", "unique_code": "320000001",
                 "camera_index_code": "cam1", "camera_name": "站房内摄像机",
                 "image_available": True, "_image_url": "http://img/101.jpg",
                 "process_result": "", "process_user_name": ""},
                {"id": 102, "alarm_id": 102, "event_type": "BehavioralAnalysis",
                 "event_type_label": "行为分析告警", "captured_at": "2026-09-09 08:00:00",
                 "camera_index_code": "cam1", "camera_name": "站房内摄像机",
                 "image_available": True, "_image_url": "http://img/102.jpg"},
                {"id": 103, "alarm_id": 103, "event_type": "FaceStrange",
                 "captured_at": "2026-09-09 09:00:00", "image_available": False,
                 "_image_url": None},
                {"id": 104, "alarm_id": 104, "event_type": "FaceStrange",
                 "captured_at": "2026-09-09 10:25:00", "image_available": True,
                 "_image_url": "http://img/104.jpg"},
            ]}

        async def ensure_image(self, alarm_id, *, image_url=None):
            self.images.append((alarm_id, image_url))
            if alarm_id == 104:
                raise RuntimeError("image broken")
            path = tmp_path / f"{alarm_id}.jpg"
            path.write_bytes(b"\xff\xd8\xff\xe0")
            return path

    source = Source()
    fetcher = JiangsuSmartEventEvidenceFetcher(security_alarm_source=source)
    windows = JiangsuSmartEventEvidenceFetcher._windows({
        "event_start_time": "2026-09-09T10:15:00+08:00",
        "event_end_time": "2026-09-09T11:20:00+08:00",
    })
    result = await fetcher._video("3011A", windows, event_window=windows["event"])
    assert source.calls[0]["start_time"] == "2026-09-09 00:00:00"
    assert source.calls[0]["end_time"] == "2026-09-09 23:59:59"
    assert source.calls[0]["station_code"] == "3011A"
    assert result["success"] is True and result["status"] == "success"
    assert result["record_count"] == 4
    assert all("_image_url" not in row for row in result["data"])
    by_id = {row["id"]: row for row in result["data"]}
    assert by_id[101]["image_path"]
    assert by_id[102]["image_path"]
    assert by_id[103]["image_path"] is None and by_id[103]["image_available"] is False
    assert by_id[104]["image_path"] is None and by_id[104]["image_available"] is True
    assert result["metadata"]["image_count"] == 3
    assert result["metadata"]["prefetched_image_count"] == 2
    assert source.images[0][0] == 101
    assert source.images[0][1] == "http://img/101.jpg"

    class Unavailable:
        async def fetch_window(self, **kwargs):
            raise SecurityAlarmSourceUnavailable("未配置 OPS_SQLSERVER_*")

    unavailable = await JiangsuSmartEventEvidenceFetcher(
        security_alarm_source=Unavailable()
    )._video("3011A", windows)
    assert unavailable["success"] is False
    assert unavailable["status"] == "unavailable"
    assert "未配置" in unavailable["summary"]


def test_video_profile_is_fetched_for_all_triggers():
    for trigger in ("power", "network", "environment", "instrument"):
        profile = _profile({"event_trigger_type": f"jiangsu.smart_event.alarm.{trigger}"})
        assert "video" in profile["fetch"], trigger


@pytest.mark.asyncio
async def test_station_subcatalog_after_preview_limit_reaches_environment_gate():
    from app.fetchers.jiangsu_smart_event_evidence import _power_environment_alarms

    async def read_station():
        noise = {"alarmType": "5", "subCatalog": "304"}
        env = {"alarmType": "5", "subCatalog": "1216", "alarmId": "last"}
        return {"success": True, "status": "success", "data": [
            {"result": {"alarmLogs": [noise] * 500 + [env]}}]}

    result = await JiangsuSmartEventEvidenceFetcher._safe("站房告警", read_station())
    assert [row["alarmId"] for row in _power_environment_alarms(result)] == ["last"]
    packaged = _package_station_alarm_result(result)
    assert packaged["metadata"]["alarm_filter"] == {
        "source_record_count": 501, "diagnostic_record_count": 1, "suppressed_record_count": 500}
    assert packaged["metadata"]["station_alarm_trim"]["power_environment_record_count"] == 1


def test_parse_time_handles_1900_resume_sentinel_without_windows_oserror():
    from datetime import timedelta

    from app.fetchers.jiangsu_smart_event_evidence import _parse_time

    sentinel = _parse_time("1900-01-01T00:00:00")
    assert sentinel is not None and sentinel.year == 1900
    local = _parse_time("2026-12-21T01:00:00")
    assert local is not None and local.utcoffset() == timedelta(hours=8)
    assert local == _parse_time("2026-12-21T01:00:00+08:00")
    merged = _merge_alarm_sources(
        {"data": [{"result": {"alarmLogs": [
            {"alarmTime": "2026-12-21T01:00:00", "resumeTime": "1900-01-01T00:00:00", "description": "设备离线"}]}}]},
        {"data": []},
        {"start": "2026-12-21 01:00:00", "end": "2026-12-21 09:00:00"},
    )
    assert merged["event_overlap_count"] == 1
    assert merged["records"][0]["resumeTime"] == "1900-01-01T00:00:00"

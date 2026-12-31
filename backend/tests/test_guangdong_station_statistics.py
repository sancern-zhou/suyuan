"""广东平台 StationDataStatisticQueryService 与站房告警接口离线回归。"""
from types import SimpleNamespace

import pytest

from app.services.gd_suncere_api_client import (
    GDSuncereAPIClient,
    station_alarm_endpoint,
    station_statistic_endpoint,
)
from app.tools.guangdong import station_statistics as station_tools
from app.tools.guangdong.station_statistics import service
from app.tools.guangdong.station_statistics.tool import (
    QueryStationAlarmLogsTool,
    QueryStationDataStatisticsTool,
    QueryStationRankingStatisticsTool,
)


class FakeContext:
    def __init__(self):
        self.saved = []

    def save_data(self, data, schema, metadata=None):
        self.saved.append({"data": data, "schema": schema, "metadata": metadata or {}})
        return "sessions/test/station_statistics.json"


def _client(monkeypatch, handler):
    calls = []

    def make_request(endpoint, payload, method="GET", **kwargs):
        calls.append((endpoint, payload, method, kwargs))
        return handler(endpoint, payload, method)

    client = object.__new__(GDSuncereAPIClient)
    monkeypatch.setattr(client, "_make_request", make_request)
    monkeypatch.setattr(service, "get_gd_suncere_api_client", lambda: client)
    return calls


def _rate_row(code="1001A", name="广雅中学", **extra):
    row = {
        "cityCode": "440000", "cityName": "广东省",
        "districtCode": "440100", "districtName": "广州",
        "uniqueCode": "440100051", "stationCode": code, "stationName": name,
        "timePoint": None,
        "sO2": "95.83", "nO2": "91.67", "pM2_5": 100.0,
        "pM10": "—", "co": 0.0, "o3": "NaN", "rank": 99999,
    }
    row.update(extra)
    return row


def test_endpoints_are_fixed_whitelist():
    assert station_statistic_endpoint("transfer_rate").endswith(
        "/StationDataStatisticQuery/GetStationTransferRateQueryDataPage"
    )
    assert station_statistic_endpoint("city_rank").endswith(
        "/StationDataStatisticQuery/GetCityRankStatisticsAsync"
    )
    assert station_alarm_endpoint("logs").endswith(
        "/StationIntegrate/GetAlarmLogListAsync"
    )
    assert station_alarm_endpoint("summary").endswith(
        "/StationIntegrate/GetSummaryAlarmInfo"
    )
    with pytest.raises(ValueError):
        station_statistic_endpoint("unknown")
    with pytest.raises(ValueError):
        station_alarm_endpoint("unknown")


def test_rate_pages_separate_average_and_preserve_missing(monkeypatch):
    def handler(endpoint, payload, method):
        skip = payload["SkipCount"]
        rows = [_rate_row(), _rate_row("1002A", "市五中", pM2_5="NaN", uniqueCode="440100064")]
        if skip == 2:
            rows = [_rate_row("1116A", "鹤山花果山", uniqueCode="440784051")]
        average = _rate_row("", "", uniqueCode="站点平均值", stationCode=None, sO2=100, pM2_5=100)
        average["rank"] = 99999
        return {"success": True, "result": {"totalCount": 3, "items": rows + [average]}}

    calls = _client(monkeypatch, handler)
    monkeypatch.setattr(service, "INTERNAL_PAGE_SIZE", 2)
    result = service.execute_query_station_data_statistics(
        FakeContext(), "transfer_rate", ["1001A", "1002A", "1116A"],
        start_time="2026-12-25", end_time="2026-12-25",
    )
    assert result["status"] == "success", result.get("summary")
    assert [call[1]["SkipCount"] for call in calls] == [0, 2]
    assert calls[0][2] == "POST"
    assert calls[0][1]["TimePoint"] == ["2026-12-25 00:00:00", "2026-12-25 23:00:00"]
    assert calls[0][1]["DataType"] == 1 and calls[0][1]["NsType"] == 2
    assert result["metadata"]["row_count"] == 3
    by_code = {row["station_code"]: row for row in result["data"]}
    assert by_code["1001A"]["metrics"]["PM2_5"] == 100
    assert by_code["1001A"]["metrics"]["PM10"] is None       # 缺测不补 0
    assert by_code["1001A"]["metrics"]["O3"] is None         # NaN 不补 0
    assert by_code["1001A"]["metrics"]["CO"] == 0            # 真实 0 保留
    assert by_code["1002A"]["metrics"]["PM2_5"] is None
    assert all(row["rank"] is None for row in result["data"])
    assert "站点平均值" not in {row["station_name"] for row in result["data"]}
    assert result["metadata"]["platform_average"]["metrics"]["PM2_5"] == 100
    assert result["metadata"]["quality"]["by_field"]["O3"]["invalid"] == 3
    assert result["metadata"]["quality"]["by_field"]["O3"]["valid"] == 0
    assert result["metadata"]["quality"]["by_field"]["PM10"]["missing"] >= 1


def test_receive_rate_uses_day_window_and_client_payload(monkeypatch):
    def handler(endpoint, payload, method):
        assert endpoint.endswith("GetStationReceiveRateQueryDataPage")
        assert payload["TimePoint"] == ["2026-12-24", "2026-12-25"]
        assert payload["SandType"] == 0 and payload["SubstitutionType"] == 0
        row = _rate_row(
            sO2="100", nO2="100", pM2_5="100", pM10="100", co=None,
            o3_8H="95.83", aqi="100", totalReceiveRate="99.17",
        )
        return {"success": True, "result": {"totalCount": 1, "items": [row]}}

    _client(monkeypatch, handler)
    result = service.execute_query_station_data_statistics(
        FakeContext(), "receive_rate", ["1001A"],
        start_time="2026-12-24", end_time="2026-12-25",
    )
    assert result["status"] == "success", result.get("summary")
    row = result["data"][0]
    assert row["metrics"]["CO"] is None
    assert row["metrics"]["O3_8H"] == 95.83
    assert row["metrics"]["TotalReceiveRate"] == 99.17


def test_rate_placeholder_rows_are_not_zero_or_silently_complete(monkeypatch):
    blank = {
        "cityCode": None, "cityName": None, "districtCode": None, "districtName": None,
        "uniqueCode": None, "stationCode": None, "stationName": None, "timePoint": None,
        "sO2": 0, "nO2": 0, "pM2_5": 0, "pM10": 0, "co": 0, "o3": 0, "rank": 99999,
    }

    def handler(endpoint, payload, method):
        return {"success": True, "result": {"totalCount": 2, "items": [_rate_row(), blank]}}

    _client(monkeypatch, handler)
    partial = service.execute_query_station_data_statistics(
        FakeContext(), "transfer_rate", ["1001A", "1002A"],
        start_time="2026-12-25", end_time="2026-12-25",
    )
    assert partial["status"] == "partial"
    assert [row["station_code"] for row in partial["data"]] == ["1001A"]
    assert partial["metadata"]["invalid_rows"] == 1
    assert "不能按 0" in partial["summary"] or "未按 0" in partial["summary"]

    def all_blank(endpoint, payload, method):
        return {"success": True, "result": {"totalCount": 1, "items": [blank]}}

    _client(monkeypatch, all_blank)
    failed = service.execute_query_station_data_statistics(
        FakeContext(), "transfer_rate", ["1001A"],
        start_time="2026-12-25", end_time="2026-12-25",
    )
    assert failed["status"] == "failed"
    assert failed["data"] is None


def test_realtime_preserves_placeholder_and_drops_city_row_bug(monkeypatch):
    def handler(endpoint, payload, method):
        assert endpoint.endswith("GetStationRealTimeDataStatisticsAsync")
        return {"success": True, "result": [
            {
                "dateTimeString": "2026-12-25 10:00", "stationCode": "1001A", "stationName": "广雅中学",
                "pM2_5": "4", "pM2_5_State": True, "pM2_5_Avg": "6", "pM2_5_Avg_State": True,
                "pM10": "—", "pM10_State": False, "pM10_Avg": "—", "pM10_Avg_State": False,
                "nO2": "22", "nO2_State": True, "nO2_Avg": "20", "nO2_Avg_State": True,
                "sO2": "5", "sO2_State": True, "sO2_Avg": "5", "sO2_Avg_State": True,
                "o3": "12", "o3_State": True, "o3_8h": "10", "o3_8h_State": True,
                "co": "1.1", "cO_State": True, "cO_Avg": "1.1", "cO_Avg_State": True,
            },
            {
                "dateTimeString": "2026-12-25 10:00", "stationCode": "1002A", "stationName": "市五中",
                "pM2_5": "—", "pM2_5_State": False, "pM2_5_Avg": "—", "pM2_5_Avg_State": False,
                "pM10": "—", "pM10_State": False, "pM10_Avg": "—", "pM10_Avg_State": False,
                "nO2": "—", "nO2_State": False, "nO2_Avg": "—", "nO2_Avg_State": False,
                "sO2": "—", "sO2_State": False, "sO2_Avg": "—", "sO2_Avg_State": False,
                "o3": "—", "o3_State": False, "o3_8h": "—", "o3_8h_State": False,
                "co": "—", "cO_State": False, "cO_Avg": "—", "cO_Avg_State": False,
            },
            {
                "dateTimeString": "2026-12-25", "stationCode": "440100", "stationName": "全市",
                "pM2_5": "4", "pM2_5_State": True, "pM2_5_Avg": "6", "pM2_5_Avg_State": True,
            },
        ]}

    _client(monkeypatch, handler)
    result = service.execute_query_station_data_statistics(
        FakeContext(), "realtime_status", ["1001A", "1002A"], time_point="2026-12-25 10:00",
    )
    assert result["status"] == "success", result.get("summary")
    assert len(result["data"]) == 2
    first, second = result["data"]
    assert first["measurements"]["PM2_5"] == 4
    assert first["measurements"]["CO"] == 1.1
    assert first["states"]["CO"] is True and first["states"]["CO_Avg"] is True
    assert first["states"]["PM2_5_Avg"] is True
    assert second["measurements"]["PM2_5"] is None
    assert second["states"]["PM2_5"] is False
    assert result["metadata"]["ignored_city_aggregate_rows"] == 1
    assert result["metadata"]["quality"]["no_valid_measurements"] is False


def test_ranking_outputs_keep_independent_rank_groups_separate(monkeypatch):
    def handler(endpoint, payload, method):
        assert endpoint.endswith("GetStationRankStatisticsAsync")
        assert payload == [
            ("StationCode[0]", "1001A"), ("StationCode[1]", "1002A"),
            ("TimePoint[0]", "2026-12-24"), ("TimePoint[1]", "2026-12-25"),
            ("TimeType", 100), ("DataType", 1), ("IsAsc", True),
        ]
        return {"success": True, "result": [
            {
                "dateTimeString": "2026-12-24～2026-12-25",
                "pM2_5_CityName": "广东省", "pM2_5_DistrictName": "广州", "pM2_5_StationName": "广雅中学",
                "pM2_5": "18", "pM2_5_Rank": "1",
                "pM2_5_SameCompare_CityName": "广东省", "pM2_5_SameCompare_DistrictName": "广州",
                "pM2_5_SameCompare_StationName": "广雅中学", "pM2_5_SameCompare": "69.2",
                "pM2_5_SameCompare_Rank": "1",
                "pM10_CityName": "广东省", "pM10_DistrictName": "广州", "pM10_StationName": "市五中",
                "pM10": "33", "pM10_Rank": "1",
                "pM10_SameCompare_CityName": "广东省", "pM10_SameCompare_DistrictName": "广州",
                "pM10_SameCompare_StationName": "广雅中学", "pM10_SameCompare": "72.9",
                "pM10_SameCompare_Rank": "1",
            },
            {
                "dateTimeString": "2026-12-24～2026-12-25",
                "pM2_5_CityName": "广东省", "pM2_5_DistrictName": "广州", "pM2_5_StationName": "市五中",
                "pM2_5": "22", "pM2_5_Rank": "2",
                "pM2_5_SameCompare_CityName": "广东省", "pM2_5_SameCompare_DistrictName": "广州",
                "pM2_5_SameCompare_StationName": "市五中", "pM2_5_SameCompare": "—",
                "pM2_5_SameCompare_Rank": "—",
                "pM10_CityName": "广东省", "pM10_DistrictName": "广州", "pM10_StationName": "广雅中学",
                "pM10": "35", "pM10_Rank": "2",
                "pM10_SameCompare_CityName": "广东省", "pM10_SameCompare_DistrictName": "广州",
                "pM10_SameCompare_StationName": "市五中", "pM10_SameCompare": "—",
                "pM10_SameCompare_Rank": "—",
            },
        ]}

    _client(monkeypatch, handler)
    result = service.execute_query_station_ranking_statistics(
        FakeContext(), "station_rank", "2026-12-24", "2026-12-25",
        stations=["1001A", "1002A"],
    )
    assert result["status"] == "success", result.get("summary")
    assert result["metadata"]["ranking_scope"] == "requested_objects_only"
    assert "不是全省/全市官方排名" in result["summary"]
    records = result["data"]
    assert len(records) == 8
    assert all("object_identity_missing" not in row for row in records)
    current_pm25 = sorted(
        (r for r in records if r["metric"] == "PM2_5" and r["comparison"] == "current"),
        key=lambda r: r["rank"],
    )
    assert [(r["station_name"], r["rank"], r["value"]) for r in current_pm25] == [
        ("广雅中学", 1, 18), ("市五中", 2, 22),
    ]
    current_pm10 = sorted(
        (r for r in records if r["metric"] == "PM10" and r["comparison"] == "current"),
        key=lambda r: r["rank"],
    )
    assert [r["station_name"] for r in current_pm10] == ["市五中", "广雅中学"]
    same_pm25 = [r for r in records if r["metric"] == "PM2_5" and r["comparison"] == "same_compare"]
    assert any(r["value"] is None and r["rank"] is None for r in same_pm25)


def test_ranking_district_identity_missing_fails_for_multi_and_maps_single(monkeypatch):
    rows = [
        {
            "dateTimeString": "2026-12-24～2026-12-25",
            "pM2_5_CityName": None, "pM2_5_DistrictName": None,
            "pM2_5": "10", "pM2_5_Rank": "1",
        },
        {
            "dateTimeString": "2026-12-24～2026-12-25",
            "pM2_5_CityName": None, "pM2_5_DistrictName": None,
            "pM2_5": "12", "pM2_5_Rank": "2",
        },
    ]

    def handler(endpoint, payload, method):
        assert endpoint.endswith("GetDistrictRankStatisticsAsync")
        count = len([k for k, _ in payload if str(k).startswith("DistrictCode[")])
        return {"success": True, "result": rows[:count]}

    _client(monkeypatch, handler)
    failed = service.execute_query_station_ranking_statistics(
        FakeContext(), "district_rank", "2026-12-24", "2026-12-25",
        districts=["440100001", "440100002"],
    )
    assert failed["status"] == "failed"
    assert "区县" in failed["summary"] and "无法归属" in failed["summary"]

    single = service.execute_query_station_ranking_statistics(
        FakeContext(), "district_rank", "2026-12-24", "2026-12-25",
        districts=["440100001"],
    )
    assert single["status"] == "success", single.get("summary")
    assert len(single["data"]) == 1
    assert single["data"][0]["object_code"] == "440100001"
    assert single["data"][0]["identity_source"] == "request_only"
    assert single["data"][0]["value"] == 10


def test_o3_rank_and_overday_keep_null_and_rank_notes(monkeypatch):
    def handler(endpoint, payload, method):
        if endpoint.endswith("GetStationO3RankStatisticsAsync"):
            return {"success": True, "result": [
                {
                    "dateTimeString": "2026-12-24～2026-12-25",
                    "cityName": "广东省", "stationName": "广雅中学", "value": "29.8",
                    "sameCompareValue": "23.5", "overDayCityName": "广东省",
                    "overDayStationName": "市五中", "overDay": "1", "sameCompareOverDay": "—",
                },
                {
                    "dateTimeString": "2026-12-24～2026-12-25",
                    "cityName": "广东省", "stationName": "市五中", "value": "33.1",
                    "sameCompareValue": "—", "overDayCityName": "广东省",
                    "overDayStationName": "广雅中学", "overDay": "0", "sameCompareOverDay": "—",
                },
            ]}
        if endpoint.endswith("GetStationOverDayStatisticsAsync"):
            assert payload[-1] == ("PollutantCode", "PM2_5")
            return {"success": True, "result": [
                {
                    "cityName": "广东省", "stationCode": "1001A", "stationName": "广雅中学",
                    "dateTimeString": "2026-12-24～2026-12-25",
                    "overDay": "0", "sameCompareOverDay": "—", "rank": "1",
                },
            ]}
        raise AssertionError(endpoint)

    _client(monkeypatch, handler)
    o3 = service.execute_query_station_ranking_statistics(
        FakeContext(), "station_o3_rank", "2026-12-24", "2026-12-25",
        stations=["1001A", "1002A"],
    )
    assert o3["status"] == "success", o3.get("summary")
    value_rows = [r for r in o3["data"] if r["ranking_type"] == "o3_value"]
    over_rows = [r for r in o3["data"] if r["ranking_type"] == "o3_over_day"]
    assert [r["station_name"] for r in value_rows] == ["广雅中学", "市五中"]
    assert [r["rank_position"] for r in value_rows] == [1, 2]
    assert [r["station_name"] for r in over_rows] == ["市五中", "广雅中学"]
    assert over_rows[0]["over_day"] == 1 and over_rows[0]["same_compare_over_day"] is None
    assert "未返回显式名次字段" in o3["metadata"]["quality"]["rank_position_note"]

    overday = service.execute_query_station_ranking_statistics(
        FakeContext(), "station_over_day", "2026-12-24", "2026-12-25",
        stations=["1001A", "1002A"], pollutant_code="PM2_5",
    )
    assert overday["status"] == "partial"  # mocked one row for two requested codes
    assert overday["data"][0]["same_compare_over_day"] is None
    assert overday["metadata"]["ranking_scope"] == "requested_objects_only"

    bad = service.execute_query_station_ranking_statistics(
        FakeContext(), "station_over_day", "2026-12-24", "2026-12-25",
        stations=["1001A"], pollutant_code="NO2",
    )
    assert bad["status"] == "failed"


def test_alarm_logs_normalization_and_scope(monkeypatch):
    sample = {
        "uId": "abc", "id": 136125, "type": 5, "subCatalog": 216, "criticalLevel": 60,
        "source": "资源监视", "descriptionDE": "【软件句柄数高】数值：2021",
        "warningStatus": "1", "processStatus": "0", "processStatusStr": "未处理",
        "lauchTime": "2026-12-31T00:07:48", "lastDetectTime": "2026-12-31T00:07:48",
        "resumeTime": "2026-12-31T00:08:14", "stationCode": "9175A",
        "stationName": "鹤山花果山(组分网)", "uniqueCode": "440784001RB",
        "typeStr": "警报", "criticalLevelStr": "中等的", "bsdIntellectAlarmHandle": None,
    }

    def handler(endpoint, payload, method):
        assert endpoint.endswith("GetAlarmLogListAsync")
        assert ("StationCode[0]", "9175A") in payload
        assert ("ProcessStatus", "0") in payload
        return {"success": True, "result": [sample]}

    calls = _client(monkeypatch, handler)
    result = service.execute_query_station_alarm_logs(
        FakeContext(), mode="logs", stations=["9175A"],
        start_time="2026-12-30", end_time="2026-12-31", process_status="unprocessed",
    )
    assert result["status"] == "success", result.get("summary")
    row = result["data"][0]
    assert row["station_code"] == "9175A"
    assert row["launch_time"] == "2026-12-31 00:07:48"
    assert row["process_status"] == 0 and row["process_status_text"] == "未处理"
    assert row["description"] == "【软件句柄数高】数值：2021"
    assert result["metadata"]["process_status_counts"]["unprocessed"] == 1
    assert calls[0][0].endswith("StationIntegrate/GetAlarmLogListAsync")

    def empty_handler(endpoint, payload, method):
        assert not any(str(k).startswith("StationCode") for k, _ in payload)
        return {"success": True, "result": []}

    _client(monkeypatch, empty_handler)
    empty = service.execute_query_station_alarm_logs(
        FakeContext(), mode="logs", start_time="2026-12-31", end_time="2026-12-31",
    )
    assert empty["status"] == "empty"
    assert "智能站点" in empty["summary"]
    assert empty["metadata"]["station_scope"] == "platform_intellect_stations"

    too_long = service.execute_query_station_alarm_logs(
        FakeContext(), mode="logs", start_time="2026-11-01", end_time="2026-12-31",
    )
    assert too_long["status"] == "failed"
    assert "31 天" in too_long["summary"]

    _client(
        monkeypatch,
        lambda endpoint, payload, method: {"success": True, "result": [sample]},
    )
    out_of_range = service.execute_query_station_alarm_logs(
        FakeContext(), mode="logs", start_time="2026-12-01", end_time="2026-12-15",
        stations=["9175A"],
    )
    assert out_of_range["status"] == "failed"  # sample timestamp is outside mocked window
    assert "超出请求时间区间" in out_of_range["summary"]


def test_alarm_summary_rejects_filters_and_externalizes_many_notices(monkeypatch):
    def handler(endpoint, payload, method):
        assert endpoint.endswith("GetSummaryAlarmInfo")
        notices = [
            {
                "stationCode": "1116A", "stationName": "鹤山花果山",
                "description": f"告警 {i}", "alarmType": 216, "alarmStatus": "0" if i % 2 else "1",
                "alarmTime": "2026-12-31 14:38:57", "alarmGrade": "一般告警",
            }
            for i in range(30)
        ]
        return {"success": True, "result": {
            "AlarmNotice": notices,
            "AlarmStatistics": [{"name": "仪器状态", "value": 12}],
            "StationStatistics": {
                "OnlineCount": 1, "OfflineCount": 2, "GeneralCount": 3, "SeriousCount": 4,
            },
        }}

    _client(monkeypatch, handler)
    ctx = FakeContext()
    result = service.execute_query_station_alarm_logs(ctx, mode="summary")
    assert result["status"] == "success"
    assert len(result["data"]) == 30
    assert result["data"][0]["alarm_status_text"] == "已恢复"
    assert result["metadata"]["station_statistics"]["online_count"] == 1
    assert result["metadata"]["alarm_statistics"][0]["value"] == 12

    # wrapper 负责 >24 条外部化
    import asyncio
    ctx2 = FakeContext()
    wrapped = asyncio.run(QueryStationAlarmLogsTool().execute(context=ctx2, mode="summary"))
    assert wrapped["externalized"] is True and len(wrapped["data"]) == 24
    assert wrapped["original_count"] == 30
    assert wrapped["file_path"] == "sessions/test/station_statistics.json"
    assert len(ctx2.saved) == 1 and len(ctx2.saved[0]["data"]) == 30
    assert wrapped["metadata"]["station_statistics"]["serious_count"] == 4
    assert "共 30 条已全部保存" in wrapped["summary"]

    bad = service.execute_query_station_alarm_logs(
        FakeContext(), mode="summary", start_time="2026-12-31", end_time="2026-12-31",
    )
    assert bad["status"] == "failed"


def test_station_scope_resolves_city_district_and_type_without_station_names(monkeypatch):
    def handler(endpoint, payload, method):
        codes = payload["Codes"]
        rows = [
            _rate_row(code, f"站点{code}", uniqueCode=f"U{code}")
            for code in codes
        ]
        average = _rate_row("", "", uniqueCode="站点平均值", stationCode=None)
        average["rank"] = 99999
        return {"success": True, "result": {"totalCount": len(rows), "items": rows + [average]}}

    _client(monkeypatch, handler)
    result = service.execute_query_station_data_statistics(
        FakeContext(), "transfer_rate",
        start_time="2026-12-25", end_time="2026-12-25",
        cities=["广州"], station_type="国控",
    )
    assert result["status"] == "success", result.get("summary")
    codes = {row["station_code"] for row in result["data"]}
    assert len(codes) == 20
    assert {"1001A", "1002A"} <= codes
    assert "8001A" not in codes  # 目录城市字段错配，按行政区划代码排除
    scope = result["metadata"]["station_scope_resolution"]
    assert scope["scope_mode"] == "geo_filtered"
    assert scope["expanded_station_count"] == 20
    assert "范围解析" in result["summary"]
    assert "城市 广州" in result["summary"] and "站点类型 国控" in result["summary"]

    district_scope = service._resolve_station_scope(None, None, ["白云区"], None)
    assert len(district_scope["codes"]) == 9
    assert district_scope["scope_meta"]["resolved_district_codes"] == ["440100001"]
    assert set(service._resolve_districts_by_cities(["广州"])[0]) >= {"440100001"}

    too_broad = pytest.raises(ValueError, match="超过单次上限")
    with too_broad:
        service._resolve_station_scope(None, ["广东"], None, None)


def test_geo_scope_partial_and_ranking_alarm_expansion(monkeypatch):
    captured_payloads = []

    def rate_handler(endpoint, payload, method):
        codes = payload["Codes"]
        rows = [_rate_row(code, f"站点{code}", uniqueCode=f"U{code}") for code in codes]
        return {"success": True, "result": {"totalCount": len(rows), "items": rows}}

    _client(monkeypatch, rate_handler)
    partial = service.execute_query_station_data_statistics(
        FakeContext(), "transfer_rate",
        start_time="2026-12-25", end_time="2026-12-25",
        cities=["广州", "火星市"],
    )
    assert partial["status"] == "partial"
    assert "城市未在目录中匹配：火星市" in partial["summary"]
    assert partial["metadata"]["station_scope_resolution"]["unmatched_cities"] == ["火星市"]

    def ranking_handler(endpoint, payload, method):
        captured_payloads.append(payload)
        codes = [value for key, value in payload if str(key).startswith("StationCode[")]
        return {"success": True, "result": [
            {
                "cityName": "广东省", "stationCode": code, "stationName": f"站点{code}",
                "dateTimeString": "2026-12-24～2026-12-25",
                "overDay": "0", "sameCompareOverDay": "—", "rank": "1",
            }
            for code in codes
        ]}

    _client(monkeypatch, ranking_handler)
    ranking = service.execute_query_station_ranking_statistics(
        FakeContext(), "station_over_day", "2026-12-24", "2026-12-25",
        cities=["广州"], districts=["白云区"], station_type="国控", pollutant_code="PM2_5",
    )
    assert ranking["status"] == "success", ranking.get("summary")
    assert len(ranking["data"]) == ranking["metadata"]["station_scope_resolution"]["expanded_station_count"]
    assert len(ranking["data"]) > 0
    assert "区县 白云区" in ranking["summary"] and "站点类型 国控" in ranking["summary"]

    def alarm_handler(endpoint, payload, method):
        captured_payloads.append(payload)
        return {"success": True, "result": []}

    _client(monkeypatch, alarm_handler)
    alarm = service.execute_query_station_alarm_logs(
        FakeContext(), mode="logs", start_time="2026-12-31", end_time="2026-12-31",
        cities=["广州"], station_type="国控",
    )
    assert alarm["status"] == "empty"
    assert alarm["metadata"]["station_scope"] == "specified_stations"
    assert "范围解析" in alarm["summary"]
    station_params = [key for key, _ in captured_payloads[-1] if str(key).startswith("StationCode[")]
    assert len(station_params) == 20

    missing_scope = service.execute_query_station_data_statistics(
        FakeContext(), "transfer_rate",
        start_time="2026-12-25", end_time="2026-12-25",
    )
    assert missing_scope["status"] == "failed"
    assert "需提供 stations" in missing_scope["summary"]


def test_new_tool_schemas_have_no_page_or_display_params():
    schemas = [
        QueryStationDataStatisticsTool().function_schema,
        QueryStationRankingStatisticsTool().function_schema,
        QueryStationAlarmLogsTool().function_schema,
    ]
    forbidden = {
        "skip_count", "max_result_count", "page", "page_size", "response_format",
        "sorting", "keywords",
    }
    for schema in schemas:
        props = set(schema["parameters"]["properties"])
        assert not props & forbidden, (schema["name"], props & forbidden)
    rank_schema = QueryStationRankingStatisticsTool().function_schema
    assert set(rank_schema["parameters"]["properties"]["statistic_type"]["enum"]) == {
        "station_over_day", "station_rank", "station_o3_rank", "district_rank", "city_rank",
    }
    assert "不是全省/全市官方排名" in rank_schema["description"]
    assert "不接受筛选" in QueryStationAlarmLogsTool().function_schema["description"]
    data_schema = QueryStationDataStatisticsTool().function_schema
    assert "stations" not in data_schema["parameters"]["required"]
    for schema in schemas:
        props = set(schema["parameters"]["properties"])
        assert {"cities", "districts", "station_type"} <= props
    assert {"cities", "districts", "station_type"} <= set(rank_schema["parameters"]["properties"])
    assert {"cities", "districts", "station_type"} <= set(
        QueryStationAlarmLogsTool().function_schema["parameters"]["properties"]
    )

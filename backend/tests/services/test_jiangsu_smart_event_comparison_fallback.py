# -*- coding: utf-8 -*-
"""同区对比选站的同城回退：同区没有其他省控站时，取同市最近的省控站（≤2）作对比曲线源。"""
import asyncio

import pytest

from app.fetchers.jiangsu_smart_event_evidence import JiangsuSmartEventEvidenceFetcher

WINDOW = {
    "event": {"start": "2026-12-26 09:00:00", "end": "2026-12-26 11:00:00"},
    "day": {"start": "2026-12-26 00:00:00", "end": "2026-12-26 23:59:59"},
}


def station(code, district, city, lon, name):
    return {"stationCode": code, "districtCode": district, "districtName": district,
            "cityCode": city, "cityName": city, "longitude": lon, "latitude": 32,
            "positionName": name, "stationTypeName": "省控"}


class StubStationDataTool:
    def __init__(self, directory):
        self.directory = directory

    async def fetch_station_directory(self):
        return self.directory

    async def fetch_raw_records(self, *, data_kind, station_codes, start_time, end_time,
                                data_type=0, station_type=None, **_):
        assert data_kind == "station_hour" and station_type == "省控"
        rows = []
        for code in station_codes:
            rows.append({"timePoint": "2026-12-26 10:00:00", "pM10": 10, "pM2_5": 5})
        return rows, {"total": len(rows)}


def fetcher(directory):
    return JiangsuSmartEventEvidenceFetcher(station_data_tool=StubStationDataTool(directory))


def test_same_district_without_peers_falls_back_to_nearest_same_city_stations():
    directory = [
        station("3001A", "江宁区", "南京市", 120.0, "江宁九龙湖"),
        # 同市不同区：距离由近到远；再放一个国控站与一个外市站，都要排除
        station("3002A", "鼓楼区", "南京市", 120.01, "鼓楼站"),
        station("3003A", "玄武区", "南京市", 120.05, "玄武站"),
        station("9001A", "钟楼区", "常州市", 119.9, "常州站"),
        station("9002A", "玄武区", "南京市", 120.03, "国控站") | {"stationTypeName": "国控"},
    ]
    result = asyncio.run(fetcher(directory)._comparison(
        {"site_name": "江宁九龙湖", "site_id": "3001A"}, "3001A", WINDOW))
    assert result["success"] is True
    assert result["comparison_scope"] == "same_city_nearest"
    assert result["metadata"]["peer_station_count"] == 2
    assert result["station_codes"] == ["3002A", "3003A", "3001A"]
    assert result["nearest_station_code"] == "3002A"
    assert result["selection_note"].startswith("同区无其他省控站")
    # 对比数据带本站与回退 peer 站，且都补了 stationName（前端挂接曲线依赖它）
    codes = {row["stationCode"] for row in result["data"]}
    assert codes == {"3001A", "3002A", "3003A"}
    assert all(row.get("stationName") for row in result["data"])


def test_same_district_with_peers_keeps_district_scope_without_fallback():
    directory = [
        station("3078A", "宝应县", "扬州市", 120.0, "宝应环保局"),
        station("3079A", "宝应县", "扬州市", 120.01, "宝应国际学校"),
        station("3090A", "邗江区", "扬州市", 120.2, "邗江站"),
    ]
    result = asyncio.run(fetcher(directory)._comparison(
        {"site_name": "宝应环保局", "site_id": "3078A"}, "3078A", WINDOW))
    assert result["comparison_scope"] == "same_district"
    assert result["metadata"]["peer_station_count"] == 1
    assert result["station_codes"] == ["3079A", "3078A"]
    assert result["selection_note"] == "同区省控站点按直线距离由近到远排列。"

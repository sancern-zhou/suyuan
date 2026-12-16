"""故障工单审核工作台：安防告警抓拍图片接口与门禁/安防证据来源测试。"""
from __future__ import annotations

import pytest

from app.api import jiangsu_work_order_review_routes as routes
from app.services.jiangsu_work_order_review_ingest import build_workbench_package
from app.utils.path_config import format_agent_path


def test_video_image_row_selection_by_alarm_id_and_index():
    payload = {"data": [
        {"alarm_id": 101, "image_available": True, "image_path": "a.jpg"},
        {"id": 102, "image_available": False},
    ]}
    rows = routes._video_rows_from_source(payload)
    assert routes._pick_video_image_row(rows, index=0, alarm_id=None) is rows[0]
    assert routes._pick_video_image_row(rows, index=0, alarm_id="102") is rows[1]
    assert routes._pick_video_image_row(rows, index=0, alarm_id="999") is None
    assert routes._pick_video_image_row(rows, index=5, alarm_id=None) is None


@pytest.mark.asyncio
async def test_video_image_serves_cached_file_and_falls_back_to_on_demand(tmp_path, monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "data_registry_dir", str(tmp_path))
    media = tmp_path / "jiangsu_smart_events" / "video_media"
    media.mkdir(parents=True)
    image = media / "101.jpg"
    image.write_bytes(b"\xff\xd8\xff\xe0")

    package = build_workbench_package({
        "work_order_code": "FA-VIDEO",
        "station": {"station_name": "试点站", "station_code": "3011A"},
        "video": {
            "success": True, "status": "success", "record_count": 2,
            "summary": "安防告警查询完成",
            "data": [
                {"alarm_id": 101, "image_available": True, "image_path": format_agent_path(image)},
                {"alarm_id": 102, "image_available": True, "image_path": None},
            ],
        },
        "door": {
            "success": True, "status": "success", "record_count": 1,
            "summary": "门禁记录查询完成",
            "data": {"list": [{"eventTime": "2026-12-04 09:05:00", "personName": "王五"}]},
        },
    })
    video_source = package["sources"]["video"]
    assert video_source["status"] == "success"
    assert video_source["record_count"] == 2
    door_source = package["sources"]["door"]
    assert door_source["data"]["list"][0]["personName"] == "王五"

    source_payload = {"source": "video", "data": video_source["data"]}
    monkeypatch.setattr(routes, "get_order_source", lambda code, name: source_payload)
    cached = await routes.video_image("FA-VIDEO", index=0, alarm_id="101", user=object())
    assert str(cached.path).endswith("101.jpg")
    assert cached.media_type == "image/jpeg"

    class FakeSecurityAlarmSource:
        async def ensure_image(self, alarm_id):
            assert alarm_id == 102
            return image

    monkeypatch.setattr(routes, "JiangsuSecurityAlarmSource", FakeSecurityAlarmSource)
    on_demand = await routes.video_image("FA-VIDEO", index=0, alarm_id="102", user=object())
    assert str(on_demand.path).endswith("101.jpg")


def test_workbench_package_marks_missing_door_and_video_as_skipped():
    package = build_workbench_package({
        "work_order_code": "FA-OLD",
        "station": {"station_name": "试点站", "station_code": "3011A"},
    })
    assert package["sources"]["door"]["status"] == "skipped"
    assert package["sources"]["video"]["status"] == "skipped"


@pytest.mark.asyncio
async def test_legacy_door_records_uses_indexed_params_and_config_type():
    from app.tools.jiangsu.legacy_evidence import JiangsuLegacyEvidenceAdapter

    adapter = JiangsuLegacyEvidenceAdapter()
    calls = []

    async def fake_get(path, params):
        calls.append((path, params))
        return {"result": {"list": [
            {"eventId": "door-1", "eventTime": "2026-09-02 00:20:00", "personName": "王五",
             "doorName": "站房门", "eventName": "合法卡比对通过",
             "certNo": "320102199001012345", "cardNo": "CARD-1", "personId": "P-1"},
        ], "total": 1}}

    adapter._get_retry = fake_get
    result = await adapter.door_records(
        station_code="3001A", start_time="2026-08-31 00:00:00", end_time="2026-09-02 23:59:59",
        max_result_count=500,
    )
    path, params = calls[0]
    assert path == "stationintegrate/HK/GetACSDoorRecordsAsync"
    assert params == [
        ("skipCount", "0"),
        ("sorting", "id"),
        ("maxResultCount", "500"),
        ("StationCode[0]", "3001A"),
        ("EventTime[0]", "2026-08-31 00:00:00"),
        ("EventTime[1]", "2026-09-02 23:59:59"),
        ("ConfigType", "2"),
    ]
    assert result["success"] is True
    assert result["record_count"] == 1
    row = result["data"]["list"][0]
    assert row["personName"] == "王五"
    # 证件号/卡号/人员ID等敏感原文按项目口径不进证据
    assert "certNo" not in row and "cardNo" not in row and "personId" not in row

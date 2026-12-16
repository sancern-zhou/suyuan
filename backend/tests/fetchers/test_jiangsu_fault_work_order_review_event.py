import json
from datetime import datetime
from pathlib import Path

import pytest

from app.fetchers import jiangsu_fault_work_order_review_event as module
from app.fetchers.jiangsu_fault_work_order_review_event import (
    EVENT_TYPE,
    JiangsuFaultWorkOrderReviewEventFetcher,
    _evidence_window,
    _qc_task_refs,
)

NOW = datetime.fromisoformat("2026-09-02T08:30:00+08:00")


@pytest.fixture(autouse=True)
def isolate_workbench_registry(tmp_path, monkeypatch):
    from config.settings import settings

    # The fetcher also ingests a split evidence package through the workbench store.
    monkeypatch.setattr(settings, "data_registry_dir", str(tmp_path))
    monkeypatch.setenv("TASK_REVIEW_STORAGE", "file")
    monkeypatch.delenv("JIANGSU_DEMO_FREEZE_DATE", raising=False)


def test_qc_task_refs_keeps_all_unique_target_pollutant_tasks_in_evidence_window():
    rows = [
        {
            "rId": f"RID-{index}",
            "rStart": f"2026-09-{4 if index < 4 else 5:02d} {index % 4:02d}:45:00",
            "endTime": f"2026-09-{4 if index < 4 else 5:02d} {index % 4:02d}:58:00",
            "poll": "SO2" if index != 4 else "CO",
        }
        for index in range(8)
    ]

    refs = _qc_task_refs({"data": [*rows, rows[-1]]}, target_pollutants=["SO2"])

    assert [ref["r_id"] for ref in refs] == [f"RID-{index}" for index in (0, 1, 2, 3, 5, 6, 7)]
    assert refs[-1]["r_start"] == "2026-09-05 03:45:00"


def test_qc_task_refs_prefers_platform_rid_over_numeric_id():
    # 平台历史行同时含数字 id 与 rId（UUID），且 id 在行内键序更靠前；
    # 质控状态接口要求 rId，数字 id 会导致状态查询全部失败。
    rows = [{
        "cityCode": "321200",
        "id": 225468,
        "rId": "edd7db8e-2d7d-48be-8d32-c947eb34bc0e",
        "rStart": "2026-09-20T01:45:01",
        "poll": "CO",
        "qcType": "零点检查",
        "qcResult": "不合格，相对误差超警告限",
    }]

    refs = _qc_task_refs({"data": rows}, target_pollutants=["CO"])

    assert refs[0]["r_id"] == "edd7db8e-2d7d-48be-8d32-c947eb34bc0e"


class FakeWorkOrderTool:
    def __init__(self):
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "success": True,
            "data": [
                {
                    "workingOrderCode": "FA260902001",
                    "stationCodeStr": "3001A",
                    "stationName": "江宁九龙湖",
                    "uniqueCode": "UNIQUE-3001",
                    "city": "南京市",
                    "orderTitle": "NO 跨度质控不合格",
                    "currentPointName": "省中心审核",
                    "workFlowStatus": "ToAssign",
                    "orderStatus": "Doing",
                    "createTime": "2026-09-01 23:50:00",
                    "updateTime": "2026-09-02 07:50:00",
                },
                {
                    "workingOrderCode": "FA260902002",
                    "stationCodeStr": "3002A",
                    "stationName": "江宁大学城",
                    "orderTitle": "门禁异常",
                    "currentPointName": "省中心审核",
                },
            ],
        }


class FakeEnvWorkOrderTool:
    def __init__(self):
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "success": True,
            "data": [{
                "workingOrderCode": "FA260903ENV",
                "stationCodeStr": "3003A",
                "stationName": "江阴虹桥邮政",
                "uniqueCode": "UNIQUE-3003",
                "city": "无锡市",
                "deviceId": "1762",
                "deviceTypeName": "PM10 分析仪",
                "orderTitle": "PM10 偏低，平台抬放异常",
                "currentPointName": "省中心审核",
                "workFlowStatus": "ToAssign",
                "orderStatus": "Doing",
                "createTime": "2026-09-03 08:40:00",
                "updateTime": "2026-09-03 10:30:00",
            }],
        }


class FakeTransmissionWorkOrderTool:
    def __init__(self):
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "success": True,
            "data": [{
                "workingOrderCode": "FA260903TRAN",
                "stationCodeStr": "3008A",
                "stationName": "盱眙泵站路",
                "uniqueCode": "UNIQUE-3008",
                "city": "淮安市",
                "deviceId": "2395",
                "deviceTypeName": "SO2 分析仪",
                "orderTitle": "SO2 无数据上传，平台未更新",
                "currentPointName": "省中心审核",
                "workFlowStatus": "ToAssign",
                "orderStatus": "Doing",
                "createTime": "2026-09-03 08:40:00",
                "updateTime": "2026-09-03 10:30:00",
            }],
        }


class FakeDetailTool:
    async def execute(self, **kwargs):
        code = kwargs["working_order_code"]
        if code == "FA260902002":
            return {
                "success": True,
                "data": [{
                    "wo": {
                        "workingOrderCode": code,
                        "stationCodeStr": "3002A",
                        "stationName": "江宁大学城",
                        "orderContent": "门禁异常，现场检查门禁控制器。",
                    },
                    "details": [{
                        "processStep": "FaultProcess",
                        "processStepName": "故障处理",
                        "processTimeStr": "2026-09-02 01:00:00",
                    }],
                }],
                "metadata": {"record_count": 1},
                "summary": "详单查询完成",
            }
        if code == "FA260903ENV":
            return {
                "success": True,
                "data": [{
                    "wo": {
                        "workingOrderCode": code,
                        "stationCodeStr": "3003A",
                        "stationName": "江阴虹桥邮政",
                        "cityName": "无锡市",
                        "uniqueCode": "UNIQUE-3003",
                        "deviceId": "1762",
                        "deviceTypeName": "PM10 分析仪",
                        "orderContent": "PM10 偏低，现场核查平台抬放动作异常，重新调整后重启进入稳定期。",
                    },
                    "details": [{
                        "processStep": "CreateOrder",
                        "processStepName": "创建工单",
                        "processTimeStr": "2026-09-03 08:40:00",
                    }, {
                        "processStep": "FaultProcess",
                        "processStepName": "故障处理",
                        "processTimeStr": "2026-09-03 10:20:00",
                    }],
                    "attachments": [{"fileName": "现场照片.jpg"}],
                }],
                "metadata": {"record_count": 1},
                "summary": "详单查询完成",
            }
        if code == "FA260903TRAN":
            return {
                "success": True,
                "data": [{
                    "wo": {
                        "workingOrderCode": code,
                        "stationCodeStr": "3008A",
                        "stationName": "盱眙泵站路",
                        "cityName": "淮安市",
                        "uniqueCode": "UNIQUE-3008",
                        "deviceId": "2395",
                        "deviceTypeName": "SO2 分析仪",
                        "orderContent": "SO2 无数据上传，平台未更新，现场检查网络通信后恢复。",
                    },
                    "details": [{
                        "processStep": "CreateOrder",
                        "processStepName": "创建工单",
                        "processTimeStr": "2026-09-03 08:40:00",
                    }, {
                        "processStep": "FaultProcess",
                        "processStepName": "故障处理",
                        "processTimeStr": "2026-09-03 10:20:00",
                    }],
                    "attachments": [{"fileName": "通信检查截图.jpg"}],
                }],
                "metadata": {"record_count": 1},
                "summary": "详单查询完成",
            }
        return {
            "success": True,
            "data": [{
                "wo": {
                    "workingOrderCode": code,
                    "stationCodeStr": "3001A",
                    "stationName": "江宁九龙湖",
                    "orderContent": "NO 跨度质控不合格，现场校准后复测。",
                },
                "details": [{
                    "processStep": "CreateOrder",
                    "processStepName": "创建工单",
                    "processTimeStr": "2026-09-02 00:10:00",
                }, {
                    "processStep": "FaultProcess",
                    "processStepName": "故障处理",
                    "processTimeStr": "2026-09-02 01:00:00",
                    "processEdtTime": "2026-09-02 01:05:00",
                }, {
                    "processStep": "FaultReview",
                    "processStepName": "运维单位复核",
                    "processTimeStr": "2026-09-02 07:00:00",
                }],
            }],
            "metadata": {"record_count": 1},
            "summary": "详单查询完成",
        }


class FakeStationDataTool:
    def __init__(self):
        self.calls = []

    async def fetch_station_directory(self):
        return [
            {"stationCode": "3003A", "positionName": "江阴虹桥邮政", "cityName": "无锡市", "districtName": "江阴市", "districtCode": "320281", "longitude": 120, "latitude": 32, "stationTypeName": "省控"},
            {"stationCode": "3004A", "positionName": "同区对比站", "cityName": "无锡市", "districtName": "江阴市", "districtCode": "320281", "longitude": 120.1, "latitude": 32, "stationTypeName": "省控"},
            {"stationCode": "OTHER", "cityName": "无锡市", "districtName": "其他区", "districtCode": "320282", "longitude": 120.01, "latitude": 32, "stationTypeName": "省控"},
        ]

    async def fetch_raw_records(self, **kwargs):
        self.calls.append(kwargs)
        query_time = kwargs.get("start_time")
        data_type = kwargs.get("data_type")
        if len(kwargs.get("station_codes", [])) == 1:
            code = kwargs["station_codes"][0]
            return [{
                "code": code,
                "timePoint": query_time,
                "nO2": 12 if data_type == 0 else 14,
                "no": 5 if data_type == 0 else 6,
                "PM10": 38 if data_type == 0 else 36,
            }], {"codes": kwargs["station_codes"]}
        city_name = kwargs.get("city_names", ["city"])[0]
        return [
            {
                "code": "3003A",
                "name": "江阴虹桥邮政",
                "timePoint": query_time,
                "nO2": 12 if data_type == 0 else 13,
                "no": 5 if data_type == 0 else 6,
                "PM10": 38 if data_type == 0 else 37,
            },
            {
                "code": "3004A",
                "name": f"{city_name}对比站",
                "timePoint": query_time,
                "nO2": 18 if data_type == 0 else 19,
                "no": 7 if data_type == 0 else 8,
                "PM10": 44 if data_type == 0 else 43,
            },
        ], {"codes": ["3003A", "3004A"]}


class FakeSimpleTool:
    def __init__(self, data=None):
        self.data = data if data is not None else []
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        return {"success": True, "status": "success", "data": self.data, "summary": "ok"}


@pytest.mark.asyncio
async def test_same_city_monitoring_uses_full_client_when_station_tool_is_proxied(monkeypatch):
    class RestrictedStationDataTool(FakeStationDataTool):
        # Mirrors the worker proxy: raw records are available, but internal
        # directory lookup is not exposed.
        fetch_station_directory = None

    class DirectoryFallback:
        async def fetch_station_directory(self):
            return await FakeStationDataTool().fetch_station_directory()

    monkeypatch.setattr(module, "JiangsuStationDataTool", DirectoryFallback)
    fetcher = JiangsuFaultWorkOrderReviewEventFetcher(
        station_data_tool=RestrictedStationDataTool(),
    )

    result = await fetcher._fetch_same_city_monitoring(
        station={
            "station_code": "3003A",
            "station_name": "江阴虹桥邮政",
            "city_name": "无锡市",
            "district_name": "江阴市",
        },
        start_time="2026-09-02 00:00:00",
        end_time="2026-09-02 00:00:00",
    )

    assert result["success"] is True
    assert [item["station_code"] for item in result["comparison_stations"]] == ["3004A"]
    assert result["station_type"] == "省控"
    assert result["station_hour_raw"]["record_count"] == 2
    assert all(call["station_type"] == "省控" for call in fetcher.station_data_tool.calls)


class FakeLegacyAdapter:
    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.calls = []

    async def door_records(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "success": True,
            "status": "success" if self.rows else "empty",
            "summary": f"门禁记录查询完成：返回 {len(self.rows)} 条记录。",
            "metadata": {"endpoint": "stationintegrate/HK/GetACSDoorRecordsAsync"},
            "record_count": len(self.rows),
            "data": {"list": self.rows},
        }


class FakeSecurityAlarmSource:
    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.calls = []
        self.image_calls = []

    async def fetch_window(self, **kwargs):
        self.calls.append(kwargs)
        return {"available": True, "rows": self.rows, "truncated": False}

    async def ensure_image(self, alarm_id, *, image_url=None):
        self.image_calls.append((alarm_id, image_url))
        raise AssertionError("unexpected image prefetch")


class FakeCurveTool:
    def __init__(self):
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "success": True,
            "status": "success",
            "data": [
                {"timePoint": kwargs["start_time"], "value": 90},
                {"timePoint": kwargs["end_time"], "value": 86},
            ],
            "summary": "质控监测曲线查询完成",
        }


@pytest.mark.asyncio
async def test_fetcher_publishes_qc_review_event_and_evidence_pack(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(module, "has_active_review", lambda task_id, code: False)
    monkeypatch.setattr(
        JiangsuFaultWorkOrderReviewEventFetcher,
        "_ensure_feedback_case",
        staticmethod(lambda event: None),
    )

    async def publish(event):
        events.append(event)

    work_order_tool = FakeWorkOrderTool()
    status_payload = {
        "Steps": [
            {"stepName": "读取参数", "recordTime": "2026-09-02 00:45:02", "message": "参数检查完成"},
            {"stepName": "开始质控任务", "recordTime": "2026-09-02 00:46:00", "message": "开始零点检查"},
            {"stepName": "质控进行中检查", "recordTime": "2026-09-02 00:50:00", "message": "进行中检查通过"},
            {"stepName": "稳定后读数", "recordTime": "2026-09-02 00:55:00", "message": "稳定后读取"},
            {"stepName": "结束质控任务", "recordTime": "2026-09-02 01:05:30", "message": "结束零点检查"},
        ],
        "HistoryDetail": {
            "TargetValue": 0.0,
            "RelevantValue": -0.75,
            "Inaccuracy": -0.002,
            "QCResult": "合格",
        },
        "DataValues": [1.2, 1.1, 1.0],
        "ResultValues": [0.9, 1.0],
    }
    curve_tool = FakeCurveTool()
    qc_history_tool = FakeSimpleTool([{
        "rId": "RID-1",
        "rStart": "2026-09-02 00:00:00",
        "endTime": "2026-09-02 01:05:30",
        "qcType": "span",
        "poll": "NO",
        "qcResult": "合格",
        "HistoryDetail": {
            "TargetValue": 0.0,
            "RelevantValue": -0.75,
            "Inaccuracy": -0.002,
            "QCResult": "合格",
        },
        "DataValues": [1.2, 1.1, 1.0],
        "ResultValues": [0.9, 1.0],
    }])
    fetcher = JiangsuFaultWorkOrderReviewEventFetcher(
        registry_root=tmp_path,
        event_publisher=publish,
        clock=lambda: NOW,
        work_order_tool=work_order_tool,
        detail_tool=FakeDetailTool(),
        station_data_tool=FakeStationDataTool(),
        station_alarm_tool=FakeSimpleTool([{
            "station": {"station_code": "3003A"},
            "result": {"alarmLogs": [
                {"alarmType": 231, "description": "【数据库有高CPU占用】数值：2750"},
                {"alarmType": 0, "description": "软件句柄数高"},
                {"alarmType": 1216, "description": "【采样总管温度】数值：19.8"},
            ]},
            "success": True,
        }]),
        environment_tool=FakeSimpleTool({"tableData": []}),
        qc_history_tool=qc_history_tool,
        qc_status_tool=FakeSimpleTool({"jsonStr": json.dumps(status_payload, ensure_ascii=False)}),
        qc_run_log_tool=FakeSimpleTool([{"step": "span", "result": "failed"}]),
        qc_curve_tool=curve_tool,
        legacy_adapter=FakeLegacyAdapter(),
        security_alarm_source=FakeSecurityAlarmSource(),
    )

    result = await fetcher.fetch_and_store()

    assert result["queried_orders"] == 2
    assert "start_time" not in work_order_tool.calls[0]
    assert work_order_tool.calls[0]["current_points"] == ["省中心审核"]
    assert result["sop01_candidates"] == 1
    assert result["published_events"] == 1
    assert events[0].event_type == EVENT_TYPE
    assert events[0].attributes["work_order_code"] == "FA260902001"
    assert events[0].payload["review_submit_tool"] == "jiangsu_submit_fault_work_order_review"
    evidence_path = Path(events[0].payload["evidence_pack_path"])
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["sop_id"] == "SOP-01"
    assert evidence["work_order_code"] == "FA260902001"
    assert evidence["evidence_time_window"]["start"] == "2026-08-31 00:00:00"
    assert evidence["evidence_time_window"]["end"] == "2026-09-02 23:59:59"
    assert evidence["evidence_time_window"]["fault_start_anchor"]["time"] == "2026-09-01 23:50:00"
    assert evidence["evidence_time_window"]["fault_start_anchor"]["boundary_time"] == "2026-08-31 00:00:00"
    assert evidence["evidence_time_window"]["processing_end_anchor"]["step_name"] == "故障处理"
    assert evidence["evidence_time_window"]["processing_end_anchor"]["boundary_time"] == "2026-09-02 23:59:59"
    assert evidence["evidence_time_window"]["boundary_warning"]
    assert evidence["monitoring"]["station_hour_raw"]["metadata"]["chunk_count"] == 1
    assert fetcher.station_data_tool.calls[0]["start_time"] == "2026-08-31 00:00:00"
    assert fetcher.station_data_tool.calls[0]["end_time"] == "2026-09-02 23:59:59"
    assert evidence["quality_control"]["task_statuses"]
    assert qc_history_tool.calls[0]["pollutant"] == "NO"
    assert evidence["quality_control"]["task_details"][0]["curve_window"]["start"] == "2026-09-02 00:00:00"
    assert evidence["quality_control"]["task_details"][0]["curve_window"]["end"] == "2026-09-02 01:05:30"
    assert evidence["quality_control"]["task_details"][0]["status_detail"]["step_count"] == 5
    assert evidence["quality_control"]["task_details"][0]["status_detail"]["steps"][0]["phase"] == "参数检查"
    assert evidence["quality_control"]["task_details"][0]["status_detail"]["history_detail"]["QCResult"] == "合格"
    assert curve_tool.calls[0]["start_time"] == "2026-09-02 00:00:00"
    assert curve_tool.calls[0]["end_time"] == "2026-09-02 01:05:30"
    alarm_rows = evidence["station_alarm_logs"]["data"][0]["result"]["alarmLogs"]
    assert [row["description"] for row in alarm_rows] == ["【采样总管温度】数值：19.8"]
    assert evidence["station_alarm_logs"]["metadata"]["alarm_filter"] == {
        "source_record_count": 3,
        "diagnostic_record_count": 1,
        "suppressed_record_count": 2,
    }


@pytest.mark.asyncio
async def test_fetcher_routes_sop02_data_anomaly_event_and_slims_same_city_series(tmp_path, monkeypatch):
    events = []
    weather_calls = []

    async def weather(**kwargs):
        weather_calls.append(kwargs)
        return {"status": "success", "data": [{"timePoint": "2026-09-02T00:00:00", "temperature": 25}]}

    monkeypatch.setattr(module, "fetch_city_weather", weather)
    station_data_tool = FakeStationDataTool()
    monkeypatch.setattr(module, "has_active_review", lambda task_id, code: False)
    monkeypatch.setattr(
        JiangsuFaultWorkOrderReviewEventFetcher,
        "_ensure_feedback_case",
        staticmethod(lambda event: None),
    )

    async def publish(event):
        events.append(event)

    qc_history_tool = FakeSimpleTool([{
        "rId": "RID-PM10",
        "rStart": "2026-09-03 00:00:00",
        "endTime": "2026-09-03 01:00:00",
        "qcType": "span",
        "poll": "PM10",
    }, {
        "rId": "RID-SO2",
        "rStart": "2026-09-03 02:00:00",
        "endTime": "2026-09-03 03:00:00",
        "qcType": "span",
        "poll": "SO2",
    }])
    fetcher = JiangsuFaultWorkOrderReviewEventFetcher(
        registry_root=tmp_path,
        event_publisher=publish,
        clock=lambda: NOW,
        work_order_tool=FakeEnvWorkOrderTool(),
        detail_tool=FakeDetailTool(),
        station_data_tool=station_data_tool,
        station_alarm_tool=FakeSimpleTool([{"alarm": "platform lift"}]),
        environment_tool=FakeSimpleTool({"tableData": [{"StationTemp": 25, "time": "2026-09-03 09:00:00"}]}),
        qc_history_tool=qc_history_tool,
        qc_status_tool=FakeSimpleTool(),
        qc_run_log_tool=FakeSimpleTool(),
        qc_curve_tool=FakeSimpleTool(),
        legacy_adapter=FakeLegacyAdapter(),
        security_alarm_source=FakeSecurityAlarmSource(),
    )

    result = await fetcher.fetch_and_store()

    assert result["queried_orders"] == 1
    assert result["sop01_candidates"] == 0
    assert result["sop02_candidates"] == 1
    assert result["published_events"] == 1
    assert events[0].event_type == EVENT_TYPE
    assert events[0].attributes["sop_id"] == "SOP-02"
    assert "env_category" not in events[0].attributes
    assert events[0].payload["review_submit_tool"] == "jiangsu_submit_fault_work_order_review"
    evidence_path = Path(events[0].payload["evidence_pack_path"])
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["sop_id"] == "SOP-02"
    assert evidence["review_type"] == "fault_work_order_env_sop02"
    assert weather_calls == [{"city_name": "无锡市", "start_time": evidence["evidence_time_window"]["start"], "end_time": evidence["evidence_time_window"]["end"]}]
    assert evidence["city_weather"]["data"][0]["temperature"] == 25
    assert evidence["input_profile"] == "agent_slim_v1"
    assert evidence["pollutants_detected_from_text"] == ["PM10"]
    assert qc_history_tool.calls[0]["pollutant"] == "PM10"
    assert [row["poll"] for row in evidence["quality_control"]["history"]["data"]] == ["PM10"]
    assert "env_category" not in evidence["environmental_fault"]
    assert evidence["environmental_fault"]["event_type"] == "low"
    assert evidence["same_city_monitoring"]["comparison_scope"] == "same_district"
    assert evidence["same_city_monitoring"]["nearest_station_code"] == "3004A"
    assert evidence["same_city_monitoring"]["district_name"] == "江阴市"
    assert evidence["same_city_monitoring"]["summary_mode"] == "deterministic_summary_with_raw_resource"
    assert evidence["same_city_monitoring"]["station_hour_raw"]["metadata"]["time_point_count"] == 48
    assert evidence["same_city_monitoring"]["station_hour_raw"]["record_count"] == 96
    assert "data" not in evidence["same_city_monitoring"]["station_hour_raw"]
    same_city_pm10 = evidence["same_city_monitoring"]["station_hour_raw"]["pollutant_summaries"][0]
    assert same_city_pm10["pollutant"] == "PM10"
    assert same_city_pm10["target_hour_count"] == 48
    assert same_city_pm10["classification_counts"]["target_below_same_city_min"] == 48
    assert same_city_pm10["timeline"][0]["target"]["value"] == 38
    assert same_city_pm10["timeline"][0]["same_city"]["median"] == 44
    raw_resource = evidence["same_city_monitoring"]["raw_resource"]
    assert raw_resource["name"] == "same_city_monitoring_raw"
    assert raw_resource["record_counts"]["station_hour_raw"] == 96
    assert evidence["raw_resources"][0]["path"] == raw_resource["path"]
    raw_same_city = json.loads(Path(raw_resource["path"]).read_text(encoding="utf-8"))
    assert raw_same_city["station_hour_raw"]["data"][0]["timePoint"] == "2026-09-02 00:00:00"
    assert raw_same_city["station_hour_raw"]["data"][-1]["timePoint"] == "2026-09-03 23:00:00"
    assert "auto_inspection" not in evidence
    assert any(gap["item"] == "流量/泵/制冷等专用历史参数" for gap in evidence["evidence_gaps"])
    five_minute_calls = [
        call for call in station_data_tool.calls
        if call["data_kind"] == "station_5minute" and call.get("station_codes") == ["3003A"]
    ]
    assert five_minute_calls
    assert all("pollutant_codes" not in call for call in five_minute_calls)
    assert all(call["data_type"] == 0 and "city_names" not in call for call in station_data_tool.calls)
    same_city_calls = [call for call in station_data_tool.calls if call.get("station_codes") == ["3004A", "3003A"]]
    assert same_city_calls
    assert len({call["start_time"] for call in same_city_calls}) == 48
    assert same_city_calls[0]["start_time"] == "2026-09-02 00:00:00"
    assert same_city_calls[-1]["start_time"] == "2026-09-03 23:00:00"
    assert all(call["data_kind"] == "station_hour" for call in same_city_calls)


@pytest.mark.asyncio
async def test_fetcher_routes_sop03_transmission_event_and_exposes_missing_evidence(tmp_path, monkeypatch):
    events = []
    station_data_tool = FakeStationDataTool()
    monkeypatch.setattr(module, "has_active_review", lambda task_id, code: False)
    monkeypatch.setattr(
        JiangsuFaultWorkOrderReviewEventFetcher,
        "_ensure_feedback_case",
        staticmethod(lambda event: None),
    )

    async def publish(event):
        events.append(event)

    qc_history_tool = FakeSimpleTool([{
        "rId": "SHOULD-NOT-BE-QUERIED",
        "rStart": "2026-09-03 00:00:00",
        "endTime": "2026-09-03 01:00:00",
        "qcType": "span",
        "poll": "SO2",
    }])
    fetcher = JiangsuFaultWorkOrderReviewEventFetcher(
        registry_root=tmp_path,
        event_publisher=publish,
        clock=lambda: NOW,
        work_order_tool=FakeTransmissionWorkOrderTool(),
        detail_tool=FakeDetailTool(),
        station_data_tool=station_data_tool,
        station_alarm_tool=FakeSimpleTool([{"alarm": "通信中断"}]),
        environment_tool=FakeSimpleTool({"tableData": []}),
        qc_history_tool=qc_history_tool,
        qc_status_tool=FakeSimpleTool(),
        qc_run_log_tool=FakeSimpleTool(),
        qc_curve_tool=FakeSimpleTool(),
        legacy_adapter=FakeLegacyAdapter(),
        security_alarm_source=FakeSecurityAlarmSource(),
    )

    result = await fetcher.fetch_and_store()

    assert result["queried_orders"] == 1
    assert result["sop03_candidates"] == 1
    assert result["published_events"] == 1
    assert events[0].attributes["sop_id"] == "SOP-03"
    assert events[0].payload["review_submit_tool"] == "jiangsu_submit_fault_work_order_review"
    assert "transmission_category" not in events[0].attributes
    assert "transmission_category" not in events[0].payload
    evidence_path = Path(events[0].payload["evidence_pack_path"])
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["sop_id"] == "SOP-03"
    assert evidence["review_type"] == "fault_work_order_transmission_sop03"
    assert "transmission_category" not in evidence["transmission_fault"]
    assert evidence["transmission_fault"]["event_type"] == "not_uploaded"
    assert evidence["transmission_evidence"]["platform_monitoring"]["station_hour_raw"]["record_count"] >= 1
    assert evidence["transmission_evidence"]["local_data"]["status"] == "unavailable"
    assert any(gap["item"] == "设备本地数据和缓存状态" for gap in evidence["evidence_gaps"])
    assert any(gap["item"] == "补传起止、成功/失败数量和回执" for gap in evidence["evidence_gaps"])
    assert evidence["same_city_monitoring"] is None
    assert evidence["quality_control"]["history"]["status"] == "skipped"
    assert evidence["quality_control"]["task_details"] == []
    assert qc_history_tool.calls == []
    same_city_calls = [call for call in station_data_tool.calls if call.get("city_names") == ["淮安市"]]
    assert same_city_calls == []


@pytest.mark.asyncio
async def test_fetcher_includes_door_and_security_alarm_evidence(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(module, "has_active_review", lambda task_id, code: False)
    monkeypatch.setattr(
        JiangsuFaultWorkOrderReviewEventFetcher,
        "_ensure_feedback_case",
        staticmethod(lambda event: None),
    )

    async def publish(event):
        events.append(event)

    class ImageSource(FakeSecurityAlarmSource):
        async def ensure_image(self, alarm_id, *, image_url=None):
            self.image_calls.append((alarm_id, image_url))
            path = tmp_path / f"{alarm_id}.jpg"
            path.write_bytes(b"\xff\xd8\xff\xe0")
            return path

    legacy = FakeLegacyAdapter([{
        "eventId": "door-1", "eventTime": "2026-09-02 00:20:00",
        "personName": "王五", "doorName": "站房门", "eventName": "合法卡比对通过",
        "inAndOutType": 1,
    }])
    security = ImageSource([
        {"id": 101, "alarm_id": 101, "event_id": "evt-101", "event_type": "FaceStrange",
         "event_type_label": "人脸抓拍告警", "captured_at": "2026-09-02 00:21:00",
         "camera_index_code": "cam1", "camera_name": "站房门人脸抓拍摄像机",
         "image_available": True, "_image_url": "http://img/101.jpg",
         "process_result": "", "process_user_name": ""},
        {"id": 102, "alarm_id": 102, "event_type": "BehavioralAnalysis",
         "event_type_label": "行为分析告警", "captured_at": "2026-09-02 02:00:00",
         "camera_index_code": "cam1", "camera_name": "站房内摄像机",
         "image_available": False, "_image_url": None},
    ])
    fetcher = JiangsuFaultWorkOrderReviewEventFetcher(
        registry_root=tmp_path,
        event_publisher=publish,
        clock=lambda: NOW,
        work_order_tool=FakeWorkOrderTool(),
        detail_tool=FakeDetailTool(),
        station_data_tool=FakeStationDataTool(),
        station_alarm_tool=FakeSimpleTool([{"alarm": "platform lift"}]),
        environment_tool=FakeSimpleTool({"tableData": []}),
        qc_history_tool=FakeSimpleTool([{
            "rId": "RID-1", "rStart": "2026-09-02 00:00:00",
            "endTime": "2026-09-02 01:05:30", "qcType": "span", "poll": "NO",
            "qcResult": "合格",
        }]),
        qc_status_tool=FakeSimpleTool(),
        qc_run_log_tool=FakeSimpleTool(),
        qc_curve_tool=FakeSimpleTool(),
        legacy_adapter=legacy,
        security_alarm_source=security,
    )

    result = await fetcher.fetch_and_store()

    assert result["published_events"] == 1
    evidence = json.loads(Path(events[0].payload["evidence_pack_path"]).read_text(encoding="utf-8"))
    # 门禁按取证窗口查询，保留进站人员姓名等原始行
    assert legacy.calls[0]["station_code"] == "3001A"
    assert legacy.calls[0]["start_time"] == "2026-08-31 00:00:00"
    assert legacy.calls[0]["end_time"] == "2026-09-02 23:59:59"
    assert evidence["door"]["success"] is True
    assert evidence["door"]["record_count"] == 1
    assert evidence["door"]["data"]["list"][0]["personName"] == "王五"
    # 安防告警按同一窗口查询，最相关抓拍预缓存，签名 URL 不进入证据包
    assert security.calls[0]["station_code"] == "3001A"
    assert security.calls[0]["limit"] == 500
    assert evidence["video"]["success"] is True, evidence["video"]
    assert evidence["video"]["status"] == "success"
    assert evidence["video"]["record_count"] == 2
    by_id = {row["id"]: row for row in evidence["video"]["data"]}
    assert by_id[101]["image_path"].endswith("101.jpg")
    assert security.image_calls == [(101, "http://img/101.jpg")]
    assert by_id[102]["image_path"] is None
    assert all("_image_url" not in row for row in evidence["video"]["data"])
    assert evidence["collection_notes"] and any("门禁" in note for note in evidence["collection_notes"])
    assert any("VDO_Alarm" in note for note in evidence["collection_notes"])
    # 工作台拆分存储同步带上门禁 / 安防告警来源
    from app.services.jiangsu_work_order_review import get_order, get_order_source

    doc = get_order("FA260902001")
    assert {"door", "video"}.issubset(doc["index"]["sources"])
    assert doc["index"]["sources"]["door"]["record_count"] == 1
    assert doc["index"]["sources"]["video"]["record_count"] == 2
    assert get_order_source("FA260902001", "door")["data"]["list"][0]["personName"] == "王五"
    assert get_order_source("FA260902001", "video")["data"][0]["alarm_id"] == 101


@pytest.mark.asyncio
async def test_security_alarm_unavailable_is_explicit():
    from app.tools.jiangsu.security_alarm_source import SecurityAlarmSourceUnavailable

    class Unavailable:
        async def fetch_window(self, **kwargs):
            raise SecurityAlarmSourceUnavailable("未配置 OPS_SQLSERVER_*")

    result = await JiangsuFaultWorkOrderReviewEventFetcher(
        legacy_adapter=FakeLegacyAdapter(),
        security_alarm_source=Unavailable(),
    )._fetch_security_alarms(
        station_code="3001A", start_time="2026-08-31 00:00:00", end_time="2026-09-02 23:59:59",
    )
    assert result["success"] is False
    assert result["status"] == "unavailable"
    assert "未配置" in result["summary"]


def test_fetcher_runs_once_each_morning_by_default():
    fetcher = JiangsuFaultWorkOrderReviewEventFetcher(
        work_order_tool=FakeWorkOrderTool(),
        detail_tool=FakeDetailTool(),
        station_data_tool=FakeStationDataTool(),
        station_alarm_tool=FakeSimpleTool(),
        environment_tool=FakeSimpleTool(),
        qc_history_tool=FakeSimpleTool(),
        qc_status_tool=FakeSimpleTool(),
        qc_run_log_tool=FakeSimpleTool(),
        qc_curve_tool=FakeSimpleTool(),
    )

    assert fetcher.schedule == "30 8 * * *"


def test_sop02_evidence_gaps_expose_failed_five_minute_when_hour_data_exists():
    gaps = module._sop02_evidence_gaps(
        route={"sop_id": "SOP-02"},
        station={"station_code": "3003A", "city_name": "无锡市"},
        pollutants=["PM10"],
        work_order_detail={"success": True, "record_count": 1, "data": [{}]},
        monitoring={
            "station_5minute_raw": {
                "success": False,
                "status": "failed",
                "summary": "江苏站点station_5minute分片查询全部失败：1 个分片失败。",
                "record_count": 0,
                "data": [],
            },
            "station_5minute_audited": {
                "success": False,
                "status": "failed",
                "summary": "江苏站点station_5minute分片查询全部失败：1 个分片失败。",
                "record_count": 0,
                "data": [],
            },
            "station_hour_raw": {"success": True, "record_count": 2, "data": [{}, {}]},
            "station_hour_audited": {"success": True, "record_count": 2, "data": [{}, {}]},
        },
        station_alarm={"success": True, "record_count": 1, "data": [{}]},
        environment={"success": True, "record_count": 1, "data": {"tableData": [{}]}},
        same_city_monitoring={
            "station_hour_raw": {"success": True, "record_count": 2, "data": [{}, {}]},
            "station_hour_audited": {"success": True, "record_count": 2, "data": [{}, {}]},
        },
    )

    assert any(gap["item"] == "本站 5 分钟原始数据" for gap in gaps)
    assert not any("审核数据" in gap["item"] for gap in gaps)
    assert not any(gap["item"] == "本站 5 分钟/小时数据" for gap in gaps)


@pytest.mark.asyncio
async def test_fetch_monitoring_does_not_filter_five_minute_pm25():
    station_data_tool = FakeStationDataTool()
    fetcher = JiangsuFaultWorkOrderReviewEventFetcher(
        station_data_tool=station_data_tool,
    )

    result = await fetcher._fetch_monitoring(
        station_code="3101A",
        start_time="2026-09-01 00:00:00",
        end_time="2026-09-01 01:00:00",
        pollutants=["PM2.5"],
    )

    assert result["station_5minute_raw"]["success"] is True
    assert set(result) == {"station_5minute_raw", "station_hour_raw"}
    assert all(call["data_type"] == 0 for call in station_data_tool.calls)
    five_minute_calls = [
        call for call in station_data_tool.calls
        if call["data_kind"] == "station_5minute"
    ]
    assert five_minute_calls
    assert all("pollutant_codes" not in call for call in five_minute_calls)


def test_evidence_window_ignores_workflow_template_times():
    order = {
        "createTime": "2026-09-03 08:46:42",
        "updateTime": "2026-09-03T13:37:21.507",
    }
    detail = {
        "wo": {"createTime": "2026-09-03 08:46:42"},
        "details": [
            {"processStep": "CreateOrder", "processStepName": "创建工单", "processTimeStr": "2026-09-03 08:46:42"},
            {"processStep": "FaultProcess", "processStepName": "故障处理", "processTimeStr": "2026-09-03 10:30:00"},
            {"processStep": "FaultReview", "processStepName": "运维单位复核", "processTimeStr": "2022-11-03T17:39:10.607"},
        ],
        "workFlowInfo": {
            "stepList": [
                {"taskName": "省中心审核", "createTime": "2022-11-03T17:39:10.607"},
            ],
        },
    }

    now = datetime.fromisoformat("2026-09-03T13:47:53+08:00")
    window = _evidence_window(order, detail, now)

    assert window["start"].year == 2026
    assert window["start"].strftime("%Y-%m-%d %H:%M:%S") == "2026-09-02 00:00:00"
    assert window["end"].strftime("%Y-%m-%d %H:%M:%S") == "2026-09-03 23:59:59"
    assert window["processing_end_anchor"]["step_name"] == "故障处理"
    assert window["query_window_truncated"] is False


def test_evidence_window_requires_fault_process_anchor():
    order = {"createTime": "2026-09-03 08:46:42"}
    detail = {
        "details": [
            {"processStep": "FaultReview", "processStepName": "运维单位复核", "processTimeStr": "2026-09-03 13:37:21"},
        ],
    }

    now = datetime.fromisoformat("2026-09-03T13:47:53+08:00")

    with pytest.raises(ValueError, match="未找到故障处理流转记录"):
        _evidence_window(order, detail, now)


def test_evidence_window_requires_create_time():
    order = {}
    detail = {
        "details": [
            {"processStep": "FaultProcess", "processStepName": "故障处理", "processTimeStr": "2026-09-03 13:37:21"},
        ],
    }

    now = datetime.fromisoformat("2026-09-03T13:47:53+08:00")

    with pytest.raises(ValueError, match="工单创建时间缺失"):
        _evidence_window(order, detail, now)

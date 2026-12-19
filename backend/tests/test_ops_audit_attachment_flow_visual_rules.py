import json

from app.services.ops_audit.models import Issue
from app.services.ops_audit.rules import attachment_ocr_rules


def _order(code="CH2605081778206675949"):
    return {"WORKINGORDERCODE": code}


def test_gas_flow_single_character_measured_filename_is_selected():
    forms = [
        (
            "RF_M_GASEOUSFLOWCHECK",
            {
                "WORKINGORDERCODE": "CH2605081778206675949",
                "DEVICEBRAND": "API",
                "MEASUREDVALUECO": "630",
            },
        )
    ]
    attachments = [
        {
            "filename": "CO测.jpg",
            "file_url": "http://example.test/CO-measured.jpg",
        }
    ]

    tasks = attachment_ocr_rules.build_flow_visual_tasks(_order(), forms, attachments, [])

    assert len(tasks) == 1
    assert tasks[0]["item"]["filename"] == "CO测.jpg"


def test_gas_flow_tasks_skip_meter_id_photo_and_deduplicate_sources():
    forms = [
        (
            "RF_M_GASEOUSFLOWCHECK",
            {
                "WORKINGORDERCODE": "CH2605081778206675949",
                "DEVICEBRAND": "API",
                "DISPLAYVALUECO": "683",
                "MEASUREDVALUECO": "630",
            },
        )
    ]
    attachments = [
        {"filename": "大流量计编号.jpg", "file_url": "http://example.test/meter-id.jpg"},
        {"filename": "CO.jpg", "file_url": "http://example.test/co-display.jpg"},
        {"filename": "CO测.jpg", "file_url": "http://example.test/co-measured.jpg"},
    ]
    wo_commonfile = [
        {"FILENAME": "CO测.jpg", "FILEPATH": "http://example.test/co-measured.jpg"},
    ]

    tasks = attachment_ocr_rules.build_flow_visual_tasks(_order(), forms, attachments, wo_commonfile)
    filenames = [task["item"]["filename"] for task in tasks]

    assert "大流量计编号.jpg" not in filenames
    assert filenames.count("CO测.jpg") == 1
    assert {"CO.jpg", "CO测.jpg"} <= set(filenames)


def test_gas_flow_measured_photo_compares_raw_value_for_api_brand(monkeypatch):
    def fake_extract_attachment_json(source, provider, task, prompt):
        assert "measured_values" in prompt
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"CO": None},
                "measured_values": {"CO": 0.63},
                "display_units": {"CO": None},
                "measured_units": {"CO": "LPM"},
                "confidence": 0.95,
                "reason": "外接流量计测量值照片",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)
    issues: list[Issue] = []
    forms = [
        (
            "RF_M_GASEOUSFLOWCHECK",
            {
                "WORKINGORDERCODE": "CH2605081778206675949",
                "DEVICEBRAND": "API",
                "MEASUREDVALUECO": "0.63",
            },
        )
    ]
    task = {
        "order": _order(),
        "forms": forms,
        "item": {"filename": "CO测.jpg", "source_path": "http://example.test/CO-measured.jpg", "types": ["photo"]},
    }

    attachment_ocr_rules.run_flow_visual_task(task, issues)

    assert not issues


def test_gas_flow_measured_photo_flags_measured_value_mismatch(monkeypatch):
    def fake_extract_attachment_json(source, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"CO": None},
                "measured_values": {"CO": 0.63},
                "measured_units": {"CO": "LPM"},
                "confidence": 0.95,
                "reason": "外接流量计测量值照片",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)
    issues: list[Issue] = []
    forms = [
        (
            "RF_M_GASEOUSFLOWCHECK",
            {
                "WORKINGORDERCODE": "CH2605081778206675949",
                "DEVICEBRAND": "API",
                "MEASUREDVALUECO": "683",
            },
        )
    ]
    task = {
        "order": _order(),
        "forms": forms,
        "item": {"filename": "CO测.jpg", "source_path": "http://example.test/CO-measured.jpg", "types": ["photo"]},
    }

    attachment_ocr_rules.run_flow_visual_task(task, issues)

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH"]
    evidence = json.loads(issues[0].evidence)
    assert evidence["comparisons"][0]["field"] == "MEASUREDVALUECO"
    assert evidence["comparisons"][0]["visual_value"] == 0.63


def test_pm_temp_pressure_photo_task_is_selected():
    forms = [
        (
            "RF_Q_PMPRESSURE",
            {
                "WORKINGORDERCODE": "CH2605131778663451989",
                "PM10CHECKTEMP1VALUE": "32.11",
                "PM10CHECKTEMP2VALUE": "33.2",
            },
        )
    ]
    attachments = [{"filename": "PM10温度压力读数.jpg", "file_url": "http://example.test/pm10-temp-pressure.jpg"}]

    tasks = attachment_ocr_rules.build_flow_visual_tasks(_order("CH2605131778663451989"), forms, attachments, [])

    assert len(tasks) == 1
    assert tasks[0]["item"]["filename"] == "PM10温度压力读数.jpg"


def test_pm_temp_pressure_hpa_reading_is_converted_and_both_slots_checked(monkeypatch):
    """空盒气压表按 hPa 读数（实测 1014.8 对表单 101.48）：换算后与标准槽一致即不再误报。"""

    def fake_extract_attachment_json(source, provider, task, prompt):
        assert "temperature_display" in prompt
        assert "pressure_standard" in prompt
        return {
            "status": "success",
            "data": {
                "is_pm_temp_pressure_photo": True,
                "values": {
                    "PM10": {
                        "temperature_display": 27.0,
                        "temperature_standard": None,
                        "pressure_display": 1014.8,
                        "pressure_standard": None,
                    }
                },
                "confidence": 0.95,
                "reason": "空盒气压表与温度显示",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)
    issues: list[Issue] = []
    forms = [
        (
            "RF_Q_PMPRESSURE",
            {
                "WORKINGORDERCODE": "CH2605131778663451989",
                "PM10CHECKTEMP1VALUE": "27",
                "PM10CHECKTEMP2VALUE": "26.1",
                "PM10CHECKPRES1VALUE": "101.48",
                "PM10CHECKPRES2VALUE": "101.53",
            },
        )
    ]
    task = {
        "order": _order("CH2605131778663451989"),
        "forms": forms,
        "item": {"filename": "PM10温度气压.jpg", "source_path": "http://example.test/pm10.jpg", "types": ["photo"]},
    }

    attachment_ocr_rules.run_flow_visual_task(task, issues)

    assert not issues


def test_pm_temp_pressure_photo_compares_display_and_standard_values(monkeypatch):
    def fake_extract_attachment_json(source, provider, task, prompt):
        assert "temperature_display" in prompt
        assert "pressure_standard" in prompt
        return {
            "status": "success",
            "data": {
                "is_pm_temp_pressure_photo": True,
                "values": {
                    "PM10": {
                        "temperature_display": 32.11,
                        "temperature_standard": 33.2,
                        "pressure_display": 993,
                        "pressure_standard": 996,
                    }
                },
                "confidence": 0.95,
                "reason": "温度压力校准照片",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)
    issues: list[Issue] = []
    forms = [
        (
            "RF_Q_PMPRESSURE",
            {
                "WORKINGORDERCODE": "CH2605131778663451989",
                "PM10CHECKTEMP1VALUE": "32.11",
                "PM10CHECKTEMP2VALUE": "33.2",
                "PM10CHECKPRES1VALUE": "993",
                "PM10CHECKPRES2VALUE": "996",
            },
        )
    ]
    task = {
        "order": _order("CH2605131778663451989"),
        "forms": forms,
        "item": {"filename": "PM10温度压力读数.jpg", "source_path": "http://example.test/pm10.jpg", "types": ["photo"]},
    }

    attachment_ocr_rules.run_flow_visual_task(task, issues)

    assert not issues


def test_pm25_temp_pressure_filename_only_compares_pm25_display_fields(monkeypatch):
    def fake_extract_attachment_json(source, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_pm_temp_pressure_photo": True,
                "values": {
                    "PM10": {
                        "temperature_display": 25.9,
                        "temperature_standard": None,
                        "pressure_display": 100.2,
                        "pressure_standard": None,
                    },
                    "PM25": {
                        "temperature_display": 25.9,
                        "temperature_standard": None,
                        "pressure_display": 100.2,
                        "pressure_standard": None,
                    },
                },
                "confidence": 0.95,
                "reason": "PM2.5温度大气压照片",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)
    issues: list[Issue] = []
    forms = [
        (
            "RF_Q_PMPRESSURE",
            {
                "WORKINGORDERCODE": "CH2605151778840800461",
                "PM10CHECKTEMP1VALUE": "27.89",
                "PM10CHECKPRES1VALUE": "99.984",
                "PM25CHECKTEMP1VALUE": "25.9",
                "PM25CHECKPRES1VALUE": "100.2",
            },
        )
    ]
    task = {
        "order": _order("CH2605151778840800461"),
        "forms": forms,
        "item": {"filename": "PM2.5温度大气压.jpg", "source_path": "http://example.test/pm25.jpg", "types": ["photo"]},
    }

    attachment_ocr_rules.run_flow_visual_task(task, issues)

    assert not issues


def test_pm_temp_pressure_filename_without_pm_compares_standard_fields(monkeypatch):
    def fake_extract_attachment_json(source, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_pm_temp_pressure_photo": True,
                "values": {
                    "PM10": {
                        "temperature_display": None,
                        "temperature_standard": None,
                        "pressure_display": 100.3,
                        "pressure_standard": None,
                    },
                    "PM25": {
                        "temperature_display": None,
                        "temperature_standard": None,
                        "pressure_display": 100.3,
                        "pressure_standard": None,
                    },
                },
                "confidence": 0.95,
                "reason": "通用大气压照片",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)
    issues: list[Issue] = []
    forms = [
        (
            "RF_Q_PMPRESSURE",
            {
                "WORKINGORDERCODE": "CH2605151778840800461",
                "PM10CHECKPRES1VALUE": "99.984",
                "PM10CHECKPRES2VALUE": "100.3",
                "PM25CHECKPRES1VALUE": "100.2",
                "PM25CHECKPRES2VALUE": "100.3",
            },
        )
    ]
    tasks = attachment_ocr_rules.build_flow_visual_tasks(
        _order("CH2605151778840800461"),
        forms,
        [{"filename": "大气压.jpg", "file_url": "http://example.test/pressure.jpg"}],
        [],
    )

    assert [task["item"]["filename"] for task in tasks] == ["大气压.jpg"]
    attachment_ocr_rules.run_flow_visual_task(tasks[0], issues)

    assert not issues


def _watermark_task(watermark_fields):
    return {
        "task_type": "flow_visual",
        "order": {"WORKINGORDERCODE": "WO-WATERMARK"},
        "forms": [
            (
                "RF_TW_PmFlowCalibrate",
                {
                    "CHECKDATE": "2026-06-23 10:14:00",
                    "CheckSdt": "06 23 2026 10:00AM",
                    "CheckEdt": "06 23 2026 10:30AM",
                },
            )
        ],
        "item": {
            "filename": "PM10流量校准前.jpg",
            "source_path": "/WebFiles/pm10.jpg",
            "typecode": "RF_TW_PmFlowCalibrate",
            "types": ["photo"],
        },
    } | {"_data": watermark_fields}


def test_flow_watermark_with_date_only_same_day_is_not_flagged(monkeypatch):
    """只读出日期的水印只按日期比：同天即合规，不把缺时刻当成 0 点去比时刻窗（实测误报 1/25）。"""

    def fake_extract(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_flow_calibration_photo": True,
                "before_flow": 16.7,
                "unit": "L/min",
                "watermark_datetime": None,
                "watermark_time": None,
                "watermark_date": "2026-06-23",
                "watermark_text": "2026-06-23 星期二",
                "watermark_confidence": 0.95,
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract)
    issues = []
    attachment_ocr_rules.run_flow_visual_task(_watermark_task({}), issues)
    assert not [issue for issue in issues if issue.rule_id == "ATTACHMENT_FLOW_PHOTO_WATERMARK_TIME_MISMATCH"]


def test_flow_watermark_date_only_on_a_different_date_still_flags(monkeypatch):
    def fake_extract(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_flow_calibration_photo": True,
                "before_flow": 16.7,
                "unit": "L/min",
                "watermark_datetime": None,
                "watermark_time": None,
                "watermark_date": "2026-06-25",
                "watermark_text": "2026-06-25 星期四",
                "watermark_confidence": 0.95,
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract)
    issues = []
    attachment_ocr_rules.run_flow_visual_task(_watermark_task({}), issues)

    watermark_issues = [
        issue for issue in issues if issue.rule_id == "ATTACHMENT_FLOW_PHOTO_WATERMARK_TIME_MISMATCH"
    ]
    assert len(watermark_issues) == 1
    evidence = json.loads(watermark_issues[0].evidence)
    assert evidence["date_only_watermark"] is True
    # date-only 解析成当日 0 点后时刻窗也不匹配，级别取两者皆不一致；有效信号是日期不同。
    assert evidence["mismatch_level"] == "date_and_time_window"


def _quarterly_watermark_task(form):
    task = _watermark_task({})
    task["forms"] = [("RF_Q_GaseousFlowCheck", form)]
    task["item"] = {
        "filename": "标气测量流量-50.jpg",
        "source_path": "/WebFiles/NewFiles/Check/RF_Q_GaseousFlowCheck/50.jpg",
        "typecode": "RF_Q_GaseousFlowCheck",
        "types": ["photo"],
    }
    return task


def _gas_flow_result_with_watermark(watermark_datetime):
    def fake_extract(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {},
                "measured_values": {},
                "watermark_datetime": watermark_datetime,
                "watermark_confidence": 1.0,
                "confidence": 0.95,
            },
        }

    return fake_extract


def _watermark_issues(issues):
    return [issue for issue in issues if issue.rule_id == attachment_ocr_rules.FLOW_PHOTO_WATERMARK_TIME_RULE_ID]


def test_flow_watermark_uses_quarterly_form_operation_window(monkeypatch):
    """季度气表的运维时分窗口记在 SdtTime/EdtTime、检查日期记在 CREATEDATE：窗口内不报，窗口外要报。
    此前这些列不在规则的参照表里，季度照片一次都不评估。"""
    form = {"CREATEDATE": "2026-12-10 00:00:00", "SdtTime": "2026-12-10 17:20:00", "EdtTime": "2026-12-10 17:50:00"}
    monkeypatch.setattr(
        attachment_ocr_rules, "extract_attachment_json", _gas_flow_result_with_watermark("2026-12-10 17:24:00")
    )
    issues = []
    attachment_ocr_rules.run_flow_visual_task(_quarterly_watermark_task(form), issues)

    assert not _watermark_issues(issues)

    monkeypatch.setattr(
        attachment_ocr_rules, "extract_attachment_json", _gas_flow_result_with_watermark("2026-12-10 15:10:00")
    )
    issues = []
    attachment_ocr_rules.run_flow_visual_task(_quarterly_watermark_task(form), issues)

    watermark_issues = _watermark_issues(issues)
    assert len(watermark_issues) == 1
    evidence = json.loads(watermark_issues[0].evidence)
    assert evidence["mismatch_level"] == "time_window"
    assert evidence["check_date"] == "2026-12-10"
    assert {row["field"] for row in evidence["reference_time_fields"]} == {"SdtTime", "EdtTime"}


def test_flow_watermark_monthly_form_without_operation_window_is_not_evaluated(monkeypatch):
    """月度气表只有建单时间 CREATEDATE、没有运维时分窗口：不拿建单时间去比照片时间。"""
    task = _quarterly_watermark_task(
        {"CREATEDATE": "2026-12-10 18:15:22", "DEVICEMODELSO2": "43i"}
    )
    task["forms"] = [("RF_M_GASEOUSFLOWCHECK", task["forms"][0][1])]
    task["item"]["typecode"] = "RF_M_GASEOUSFLOWCHECK"
    monkeypatch.setattr(
        attachment_ocr_rules, "extract_attachment_json", _gas_flow_result_with_watermark("2026-12-10 15:19:00")
    )
    issues = []
    attachment_ocr_rules.run_flow_visual_task(task, issues)

    assert not _watermark_issues(issues)


def test_flow_watermark_created_timestamp_is_not_taken_as_check_date(monkeypatch):
    """有运维窗口、没有检查日期列时：带时刻的 CREATEDATE 是建单时间（可以晚于现场日期），不当检查日用。"""
    form = {"CheckSdt": "2026-06-23 10:00:00", "CheckEdt": "2026-06-23 10:30:00", "CREATEDATE": "2026-06-25 09:12:00"}
    monkeypatch.setattr(
        attachment_ocr_rules, "extract_attachment_json", _gas_flow_result_with_watermark("2026-06-23 10:14:00")
    )
    issues = []
    attachment_ocr_rules.run_flow_visual_task(_quarterly_watermark_task(form), issues)

    assert not _watermark_issues(issues)

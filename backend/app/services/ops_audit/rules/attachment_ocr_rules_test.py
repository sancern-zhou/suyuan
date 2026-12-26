import json

from app.services.ops_audit.rules import attachment_ocr_rules
from app.services.ops_audit.visual_config import load_visual_profile


def _enable_flow_visual_rules(monkeypatch, *rule_ids):
    monkeypatch.setattr(
        attachment_ocr_rules,
        "load_semantic_review_profiles",
        lambda: {"flow_visual_enabled_rule_ids": list(rule_ids)},
    )


def test_pm_flow_photo_matches_pollutant_and_before_standard_value(monkeypatch):
    def fake_ocr(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_flow_calibration_photo": True,
                "before_flow": None,
                "after_flow": 16.42,
                "unit": "LPM",
                "visible_flow_values": [{"label": "Volu Flow", "value": 16.42, "unit": "LPM"}],
                "confidence": 0.95,
                "reason": "读取流量计屏幕Volu Flow 16.420 LPM",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []

    attachment_ocr_rules.run_flow_visual_task(
        {
            "order": {"WORKINGORDERCODE": "CH2606011780295505974"},
            "forms": [
                (
                    "RF_TW_PmFlowCalibrate",
                    {
                        "WORKINGORDERCODE": "CH2606011780295505974",
                        "PollutantType": "PM2.5",
                        "Prev_S": "15.936",
                        "Prev_A": "15.91",
                        "Prev_B": "16.66",
                        "Next_S": "16.661",
                        "Next_A": "16.63",
                        "Next_B": "16.66",
                    },
                ),
                (
                    "RF_TW_PmFlowCalibrate",
                    {
                        "WORKINGORDERCODE": "CH2606011780295505974",
                        "PollutantType": "PM10",
                        "Prev_S": "16.420",
                        "Prev_A": "16.39",
                        "Prev_B": "16.66",
                    },
                ),
            ],
            "item": {
                "filename": "PM10流量检查.jpg",
                "source_path": "/WebFiles/NewFiles/2026/6/1/Check/RF_TW_PmFlowCalibratePM10/1780315645488110935.jpg",
                "typecode": "RF_TW_PmFlowCalibratePM10",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_o3_transfer_visual_flags_stale_six_point_results(monkeypatch):
    _enable_flow_visual_rules(monkeypatch, attachment_ocr_rules.O3_TRANSFER_SIX_POINT_RULE_ID)

    def fake_ocr(source, *, provider, task, prompt):
        assert task == "o3_transfer_six_point_review"
        assert "六次传递结果" in prompt
        return {
            "status": "success",
            "data": {
                "is_o3_transfer_record": True,
                "initial_concentration": 22.1,
                "initial_concentration_updated": True,
                "six_results_count": 6,
                "six_results_refreshed": False,
                "stale_result_rows": [{"row": 4, "date": "2026-05-07", "reason": "旧批次日期"}],
                "confidence": 0.96,
                "reason": "初始浓度为本次新值，但第4行仍保留旧日期。",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "order": {"WORKINGORDERCODE": "WO-O3-STALE"},
            "forms": [("RF_HY_O3VALUEPASS", {"WORKINGORDERCODE": "WO-O3-STALE"})],
            "item": {
                "filename": "臭氧量值传递截图.jpg",
                "source_path": "/WebFiles/o3-transfer.jpg",
                "typecode": "RF_HY_O3VALUEPASS",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert len(issues) == 1
    assert issues[0].rule_id == attachment_ocr_rules.O3_TRANSFER_SIX_POINT_RULE_ID
    evidence = json.loads(issues[0].evidence)
    assert evidence["six_results_count"] == 6
    assert evidence["needs_manual_review"] is True


def test_o3_transfer_candidate_accepts_dynamic_calibrator_screenshot():
    assert attachment_ocr_rules._is_flow_visual_candidate(
        {"filename": "O3传递动态校准仪百分比对应浓度.jpg"}
    ) is True
    assert attachment_ocr_rules._is_flow_visual_candidate(
        {"filename": "O3传递浓度数采更改.jpg"}
    ) is True


def test_o3_transfer_six_point_rule_skips_single_point_photos(monkeypatch):
    _enable_flow_visual_rules(monkeypatch, attachment_ocr_rules.O3_TRANSFER_SIX_POINT_RULE_ID)
    calls = []

    def fake_ocr(*args, **kwargs):
        calls.append(kwargs.get("task"))
        return {"status": "success", "data": {}}

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "order": {"WORKINGORDERCODE": "WO-O3-POINT"},
            "forms": [("RF_HY_O3VALUEPASS", {})],
            "item": {
                "filename": "49ips 163ppb实测.jpg",
                "source_path": "/WebFiles/o3-point.jpg",
                "typecode": "RF_HY_O3VALUEPASS",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert calls == []
    assert issues == []


def test_pm_flow_before_photo_matches_pm25_before_standard_value(monkeypatch):
    def fake_ocr(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_flow_calibration_photo": True,
                "before_flow": None,
                "after_flow": 15.936,
                "unit": "L/min",
                "visible_flow_values": [{"label": "Valu Flow", "value": 15.936, "unit": "LFM Air"}],
                "confidence": 0.95,
                "reason": "读取流量计屏幕Valu Flow 15.936 LFM",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []

    attachment_ocr_rules.run_flow_visual_task(
        {
            "order": {"WORKINGORDERCODE": "CH2606011780295505974"},
            "forms": [
                (
                    "RF_TW_PmFlowCalibrate",
                    {
                        "WORKINGORDERCODE": "CH2606011780295505974",
                        "PollutantType": "PM2.5",
                        "Prev_S": "15.936",
                        "Prev_A": "15.91",
                        "Prev_B": "16.66",
                        "Next_S": "16.661",
                        "Next_A": "16.63",
                        "Next_B": "16.66",
                    },
                ),
                (
                    "RF_TW_PmFlowCalibrate",
                    {
                        "WORKINGORDERCODE": "CH2606011780295505974",
                        "PollutantType": "PM10",
                        "Prev_S": "16.420",
                        "Prev_A": "16.39",
                        "Prev_B": "16.66",
                    },
                ),
            ],
            "item": {
                "filename": "PM2.5流量校准前.jpg",
                "source_path": "/WebFiles/NewFiles/2026/6/1/Check/RF_TW_PmFlowCalibratePM25/1780315509418127258.jpg",
                "typecode": "RF_TW_PmFlowCalibratePM25",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_monthly_gas_flow_measured_photo_normalizes_unit_before_compare(monkeypatch):
    def fake_ocr(source, *, provider, task, prompt):
        assert "SLPM" in prompt
        assert "SCCM" in prompt
        assert "L/h" in prompt
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"CO": 0.713},
                "measured_values": {"CO": 0.713},
                "display_units": {"CO": "LPM"},
                "measured_units": {"CO": "LPM"},
                "confidence": 0.98,
                "reason": "外接流量计照片，读取0.713 LPM",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []

    attachment_ocr_rules.run_flow_visual_task(
        {
            "order": {"WORKINGORDERCODE": "WO-GAS-FLOW"},
            "forms": [
                (
                    "RF_M_GASEOUSFLOWCHECK",
                    {
                        "WORKINGORDERCODE": "WO-GAS-FLOW",
                        "DEVICEBRAND": "API",
                        "FLOWRANGCO": "50±5l/h",
                        "DISPLAYVALUECO": "0.713",
                        "MEASUREDVALUECO": "0.713",
                    },
                )
            ],
            "item": {
                "filename": "CO流量检查(流量计测值).jpg",
                "source_path": "http://example.test/co-meter.jpg",
                "types": ["photo"],
            },
        },
        issues,
    )

    # 0.713 LPM = 42.78 L/h；表单 0.713 按量程单位 l/h 读，两者不是同一流量。
    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH"]
    comparison = json.loads(issues[0].evidence)["comparisons"][0]
    assert (comparison["visual_value"], comparison["converted_visual_value"]) == (0.713, 42.78)


def test_monthly_gas_flow_display_photo_matches_lh_or_lmin_form_value(monkeypatch):
    def fake_ocr(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"NO2": 44.87},
                "measured_values": {"NO2": None},
                "display_units": {"NO2": "NL/h"},
                "measured_units": {"NO2": ""},
                "confidence": 0.95,
                "reason": "NO2显示流量44.87 NL/h",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []

    attachment_ocr_rules.run_flow_visual_task(
        {
            "order": {"WORKINGORDERCODE": "CH2606021780374083109"},
            "forms": [
                (
                    "RF_M_GASEOUSFLOWCHECK",
                    {
                        "WORKINGORDERCODE": "CH2606021780374083109",
                        "FLOWRANGNO2": "0.3-0.8",
                        "DISPLAYVALUENO2": "0.747",
                    },
                )
            ],
            "item": {
                "filename": "NO2显示流量.jpg",
                "source_path": "/WebFiles/NewFiles/2026/6/2/Check/RF_M_GaseousFlowCheck/no2-display.jpg",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_monthly_gas_flow_display_ccm_matches_ml_min_form_range(monkeypatch):
    def fake_ocr(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"CO": 780},
                "measured_values": {"CO": None},
                "display_units": {"CO": "CC/M"},
                "measured_units": {"CO": ""},
                "unit": "CC/M",
                "confidence": 0.95,
                "reason": "CO SAMP FL=780 CC/M",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []

    attachment_ocr_rules.run_flow_visual_task(
        {
            "order": {"WORKINGORDERCODE": "CH2606041780548288923"},
            "forms": [
                (
                    "RF_M_GASEOUSFLOWCHECK",
                    {
                        "WORKINGORDERCODE": "CH2606041780548288923",
                        "FLOWRANGCO": "800±10%ml/min",
                        "DISPLAYVALUECO": "780",
                    },
                )
            ],
            "item": {
                "filename": "CO.jpg",
                "source_path": "/WebFiles/NewFiles/2026/6/4/Check/RF_M_GaseousFlowCheck/co.jpg",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def _run_monthly_unit_photo(monkeypatch, form, data, filename):
    _enable_flow_visual_rules(
        monkeypatch,
        "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH",
        "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH",
    )

    def fake_ocr(source, *, provider, task, prompt):
        return {"status": "success", "data": {"is_gas_flow_panel_photo": True, **data}}

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "order": {"WORKINGORDERCODE": "WO-M-UNIT"},
            "forms": [("RF_M_GASEOUSFLOWCHECK", {"DEVICEBRAND": "TE", "DEVICEMODELCO": "T300", **form})],
            "item": {
                "filename": filename,
                "source_path": "/WebFiles/NewFiles/Check/RF_M_GASEOUSFLOWCHECK/co.jpg",
                "typecode": "RF_M_GASEOUSFLOWCHECK",
                "types": ["photo"],
            },
        },
        issues,
    )
    return issues


def test_monthly_gas_flow_display_ccm_matches_form_value_written_in_l_min(monkeypatch):
    # 面板按 CC/M 显示（801），表单按量程声明的 L/min 填写（0.801）：单位写法不同，不是记录不一致。
    issues = _run_monthly_unit_photo(
        monkeypatch,
        {"FLOWRANGCO": "0.35-1.5 L/min", "DISPLAYVALUECO": "0.801"},
        {"display_values": {"CO": 801}, "display_units": {"CO": "CC/M"}, "measured_values": {}, "measured_units": {}},
        "CO显示流量.jpg",
    )

    assert issues == []


def test_monthly_gas_flow_display_ccm_still_compared_as_is_when_range_declares_ml_min(monkeypatch):
    issues = _run_monthly_unit_photo(
        monkeypatch,
        {"DEVICEMODELSO2": "API-T100", "FLOWRANGSO2": "650±10% ml/min", "DISPLAYVALUESO2": "685"},
        {"display_values": {"SO2": 685}, "display_units": {"SO2": "CC/M"}, "measured_values": {}, "measured_units": {}},
        "SO仪器流量.jpg",
    )
    mismatched = _run_monthly_unit_photo(
        monkeypatch,
        {"DEVICEMODELSO2": "API-T100", "FLOWRANGSO2": "650±10% ml/min", "DISPLAYVALUESO2": "600"},
        {"display_values": {"SO2": 685}, "display_units": {"SO2": "CC/M"}, "measured_values": {}, "measured_units": {}},
        "SO仪器流量.jpg",
    )

    assert issues == []
    assert [issue.rule_id for issue in mismatched] == ["ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH"]


def test_monthly_gas_flow_display_value_still_reported_when_not_unit_equivalent(monkeypatch):
    issues = _run_monthly_unit_photo(
        monkeypatch,
        {"FLOWRANGCO": "0.35-1.5 L/min", "DISPLAYVALUECO": "0.900"},
        {"display_values": {"CO": 801}, "display_units": {"CO": "CC/M"}, "measured_values": {}, "measured_units": {}},
        "CO显示流量.jpg",
    )

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH"]


def test_monthly_gas_flow_reading_without_unit_is_compared_as_is(monkeypatch):
    # 识别没给单位、或量程没声明单位（0.63 L/min 对 630）：不做换算，照常比对。
    no_vision_unit = _run_monthly_unit_photo(
        monkeypatch,
        {"FLOWRANGCO": "0.35-1.5 L/min", "DISPLAYVALUECO": "0.801"},
        {"display_values": {"CO": 801}, "display_units": {}, "measured_values": {}, "measured_units": {}},
        "CO显示流量.jpg",
    )
    no_form_unit = _run_monthly_unit_photo(
        monkeypatch,
        {"FLOWRANGCO": "0.35-1.5", "DISPLAYVALUECO": "0.801"},
        {"display_values": {"CO": 801}, "display_units": {"CO": "CC/M"}, "measured_values": {}, "measured_units": {}},
        "CO显示流量.jpg",
    )

    assert [issue.rule_id for issue in no_vision_unit] == ["ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH"]
    assert [issue.rule_id for issue in no_form_unit] == ["ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH"]


def test_monthly_gas_flow_measured_lh_matches_form_value_written_in_l_min(monkeypatch):
    issues = _run_monthly_unit_photo(
        monkeypatch,
        {"FLOWRANGCO": "0.5-1.0 L/min", "MEASUREDVALUECO": "0.713"},
        {"display_values": {}, "display_units": {}, "measured_values": {"CO": 42.8}, "measured_units": {"CO": "L/h"}},
        "CO流量检查(流量计测值).jpg",
    )

    assert issues == []


def test_monthly_gas_flow_measured_photo_does_not_create_display_mismatch(monkeypatch):
    def fake_ocr(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"CO": 0.713},
                "measured_values": {"CO": 0.713},
                "display_units": {"CO": "LPM"},
                "measured_units": {"CO": "LPM"},
                "confidence": 0.98,
                "reason": "外接流量计照片，读取0.713 LPM",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []

    attachment_ocr_rules.run_flow_visual_task(
        {
            "order": {"WORKINGORDERCODE": "WO-GAS-FLOW"},
            "forms": [
                (
                    "RF_M_GASEOUSFLOWCHECK",
                    {
                        "WORKINGORDERCODE": "WO-GAS-FLOW",
                        "DEVICEBRAND": "API",
                        "FLOWRANGCO": "50±5l/h",
                        "DISPLAYVALUECO": "42.74",
                        "MEASUREDVALUECO": "99.99",
                    },
                )
            ],
            "item": {
                "filename": "CO流量检查(流量计测值).jpg",
                "source_path": "http://example.test/co-meter.jpg",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH"]
    evidence = json.loads(issues[0].evidence)
    comparison = evidence["comparisons"][0]
    assert comparison["field"] == "MEASUREDVALUECO"
    assert comparison["visual_value"] == 0.713


def test_monthly_gas_flow_short_measured_filename_skips_display_comparison(monkeypatch):
    def fake_ocr(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"CO": 0.788},
                "measured_values": {"CO": 0.788},
                "display_units": {"CO": "LPM"},
                "measured_units": {"CO": "LPM"},
                "unit": "LPM",
                "confidence": 0.95,
                "reason": "Volu Flow 0.788 LPM",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []

    attachment_ocr_rules.run_flow_visual_task(
        {
            "order": {"WORKINGORDERCODE": "CH2606041780548288923"},
            "forms": [
                (
                    "RF_M_GASEOUSFLOWCHECK",
                    {
                        "WORKINGORDERCODE": "CH2606041780548288923",
                        "FLOWRANGCO": "800±10%ml/min",
                        "DISPLAYVALUECO": "780",
                        "MEASUREDVALUECO": "788",
                    },
                )
            ],
            "item": {
                "filename": "CO测.jpg",
                "source_path": "/WebFiles/NewFiles/2026/6/4/Check/RF_M_GaseousFlowCheck/co-measured.jpg",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_monthly_gas_flow_ce_liang_filename_does_not_create_display_mismatch(monkeypatch):
    def fake_ocr(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"CO": 833.32},
                "measured_values": {"CO": None},
                "display_units": {"CO": "L/h"},
                "measured_units": {"CO": ""},
                "confidence": 0.98,
                "reason": "外接流量计测量照片，读数833.32 L/h",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []

    attachment_ocr_rules.run_flow_visual_task(
        {
            "order": {"WORKINGORDERCODE": "CH2606051780659814832"},
            "forms": [
                (
                    "RF_M_GASEOUSFLOWCHECK",
                    {
                        "WORKINGORDERCODE": "CH2606051780659814832",
                        "FLOWRANGCO": "L/h",
                        "DISPLAYVALUECO": "759.27",
                        "MEASUREDVALUECO": "833.32",
                    },
                )
            ],
            "item": {
                "filename": "新华CO测量流量.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_M_GaseousFlowCheck/新华CO测量流量.jpg",
                "typecode": "RF_M_GASEOUSFLOWCHECK",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_monthly_gas_flow_measured_role_does_not_use_display_value_when_measured_missing(monkeypatch):
    def fake_ocr(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"CO": 0.84},
                "measured_values": {"CO": None},
                "display_units": {"CO": "LPM"},
                "measured_units": {"CO": ""},
                "unit": "LPM",
                "confidence": 0.95,
                "reason": "面板显示0.84 LPM，但未识别到外接流量计测量值。",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []

    attachment_ocr_rules.run_flow_visual_task(
        {
            "order": {"WORKINGORDERCODE": "CH2606041780561581081"},
            "forms": [
                (
                    "RF_M_GASEOUSFLOWCHECK",
                    {
                        "WORKINGORDERCODE": "CH2606041780561581081",
                        "FLOWRANGCO": "400～1200 SCCM",
                        "DISPLAYVALUECO": "727",
                        "MEASUREDVALUECO": "727",
                    },
                )
            ],
            "item": {
                "filename": "CO测量流量.jpg",
                "source_path": "/WebFiles/NewFiles/2026/6/4/Check/RF_M_GaseousFlowCheck/co.jpg",
                "typecode": "RF_M_GASEOUSFLOWCHECK",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_monthly_gas_flow_measured_photo_can_match_alternate_lpm_value(monkeypatch):
    def fake_ocr(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"CO": 0.713},
                "measured_values": {"CO": 0.692},
                "display_units": {"CO": "LPM"},
                "measured_units": {"CO": "SLPM"},
                "confidence": 0.98,
                "reason": "同一流量计照片中包含Volu Flow 0.713 LPM和SLPM 0.692",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []

    attachment_ocr_rules.run_flow_visual_task(
        {
            "order": {"WORKINGORDERCODE": "WO-GAS-FLOW"},
            "forms": [
                (
                    "RF_M_GASEOUSFLOWCHECK",
                    {
                        "WORKINGORDERCODE": "WO-GAS-FLOW",
                        "FLOWRANGCO": "50±5l/h",
                        "DISPLAYVALUECO": "42.74",
                        "MEASUREDVALUECO": "42.78",
                    },
                )
            ],
            "item": {
                "filename": "CO流量检查(流量计测值).jpg",
                "source_path": "http://example.test/co-meter.jpg",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_reference_flowmeter_certificate_always_uses_ocr(monkeypatch):
    def fake_ocr(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_flowmeter_certificate": True,
                "factory_code": "A741905036",
                "calibration_date": "2025-05-07",
                "valid_until": "2026-05-06",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)

    result = attachment_ocr_rules._extract_reference_flowmeter_certificate(
        {"filename": "流量计-THM-703-A741905036.pdf", "source_path": "http://example.test/cert.pdf"}
    )

    assert result["ocr_status"] == "success"
    assert result["factory_code"] == "A741905036"
    assert result["calibration_date"] == "2025-05-07"
    assert result["valid_until"] == "2026-05-06"


def test_reference_flowmeter_certificate_fills_factory_code_from_filename_after_ocr(monkeypatch):
    def fake_ocr(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_flowmeter_certificate": True,
                "factory_code": "A741905036",
                "calibration_date": "2025-05-07",
                "valid_until": "2026-05-06",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)

    result = attachment_ocr_rules._extract_reference_flowmeter_certificate(
        {
            "filename": "流量计-THM-703-A741905036.pdf",
            "source_path": "http://example.test/cert.pdf",
        }
    )

    assert result["ocr_status"] == "success"
    assert result["factory_code"] == "A741905036"
    assert result["calibration_date"] == "2025-05-07"
    assert result["valid_until"] == "2026-05-06"


def test_reference_flowmeter_certificate_date_mismatch_adds_issue(monkeypatch):
    monkeypatch.setattr(
        attachment_ocr_rules,
        "_extract_reference_flowmeter_material",
        lambda item: {
            "is_reference_flowmeter_material": True,
            "factory_code": "A741905036",
            "last_calibration_date": "2025-05-06",
            "next_calibration_date": "2026-05-06",
            "source_filename": item["filename"],
        },
    )
    monkeypatch.setattr(
        attachment_ocr_rules,
        "_extract_reference_flowmeter_certificate",
        lambda item: {
            "is_flowmeter_certificate": True,
            "factory_code": "A741905036",
            "calibration_date": "2025-05-07",
            "valid_until": "2026-05-06",
            "source_filename": item["filename"],
        },
    )

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "reference_flowmeter_certificate",
            "order": {"WORKINGORDERCODE": "WO-001"},
            "forms": [("RF_M_GASEOUSFLOWCHECK", {"CHECKDATE": "2026-05-07"})],
            "material_items": [{"filename": "THM-703.jpg", "source_path": "http://example.test/material.jpg"}],
            "certificate_items": [
                {"filename": "流量计-THM-703-A741905036.pdf", "source_path": "http://example.test/cert.pdf"}
            ],
        },
        issues,
    )

    assert len(issues) == 1
    assert issues[0].rule_id == "RF_REFERENCE_FLOWMETER_CERT_DATE_MISMATCH"
    evidence = json.loads(issues[0].evidence)
    mismatch = next(item for item in evidence["comparisons"] if item["status"] == "mismatch")
    assert mismatch["field"] == "last_calibration_date"
    assert mismatch["material_date"] == "2025-05-06"
    assert mismatch["certificate_date"] == "2025-05-07"


def test_reference_flowmeter_certificate_missing_dates_adds_issue(monkeypatch):
    monkeypatch.setattr(
        attachment_ocr_rules,
        "_extract_reference_flowmeter_material",
        lambda item: {
            "is_reference_flowmeter_material": True,
            "factory_code": "A741905036",
            "last_calibration_date": "2025-05-07",
            "next_calibration_date": "2026-05-06",
            "source_filename": item["filename"],
        },
    )
    monkeypatch.setattr(
        attachment_ocr_rules,
        "_extract_reference_flowmeter_certificate",
        lambda item: {
            "is_flowmeter_certificate": True,
            "factory_code": "A741905036",
            "calibration_date": "",
            "valid_until": "",
            "next_calibration_date": "",
            "source_filename": item["filename"],
            "ocr_status": "success",
        },
    )

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "reference_flowmeter_certificate",
            "order": {"WORKINGORDERCODE": "WO-002"},
            "forms": [("RF_M_GASEOUSFLOWCHECK", {"CHECKDATE": "2026-05-07"})],
            "material_items": [{"filename": "THM-703.jpg", "source_path": "http://example.test/material.jpg"}],
            "certificate_items": [
                {"filename": "流量计-THM-703-A741905036.pdf", "source_path": "http://example.test/cert.pdf"}
            ],
        },
        issues,
    )

    assert len(issues) == 1
    assert issues[0].rule_id == "RF_REFERENCE_FLOWMETER_CERT_DATE_MISMATCH"
    evidence = json.loads(issues[0].evidence)
    missing = [item for item in evidence["comparisons"] if item["status"] == "missing_certificate_date"]
    assert {item["field"] for item in missing} == {"last_calibration_date", "next_calibration_date"}


def test_reference_flowmeter_material_missing_dates_adds_issue(monkeypatch):
    monkeypatch.setattr(
        attachment_ocr_rules,
        "_extract_reference_flowmeter_material",
        lambda item: {
            "is_reference_flowmeter_material": True,
            "factory_code": "A741905036",
            "last_calibration_date": "",
            "next_calibration_date": "",
            "source_filename": item["filename"],
            "ocr_status": "success",
        },
    )
    monkeypatch.setattr(
        attachment_ocr_rules,
        "_extract_reference_flowmeter_certificate",
        lambda item: {
            "is_flowmeter_certificate": True,
            "factory_code": "A741905036",
            "calibration_date": "2025-05-07",
            "valid_until": "2026-05-06",
            "source_filename": item["filename"],
            "ocr_status": "success",
        },
    )

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "reference_flowmeter_certificate",
            "order": {"WORKINGORDERCODE": "WO-004"},
            "forms": [("RF_M_GASEOUSFLOWCHECK", {"CHECKDATE": "2026-05-07"})],
            "material_items": [{"filename": "THM-703.jpg", "source_path": "http://example.test/material.jpg"}],
            "certificate_items": [
                {"filename": "流量计-THM-703-A741905036.pdf", "source_path": "http://example.test/cert.pdf"}
            ],
        },
        issues,
    )

    assert len(issues) == 1
    evidence = json.loads(issues[0].evidence)
    missing = [item for item in evidence["comparisons"] if item["status"] == "missing_material_date"]
    assert {item["field"] for item in missing} == {"last_calibration_date", "next_calibration_date"}


def test_reference_flowmeter_certificate_task_uses_monthly_attachments_only():
    forms = [("RF_M_GASEOUSFLOWCHECK", {"WORKINGORDERCODE": "WO-003"})]
    attachments = [
        {
            "filename": "THM-703.jpg",
            "file_url": "http://example.test/Check/RF_Q_GaseousFlowCheck/q-material.jpg",
        },
        {
            "filename": "流量计-THM-703-A741905036.pdf",
            "file_url": "http://example.test/Check/RF_Q_GaseousFlowCheck/q-cert.pdf",
        },
        {
            "filename": "气压计-青萍CGP23W-582D3486080A.pdf",
            "file_url": "http://example.test/Check/RF_M_GaseousFlowCheck/pressure.pdf",
        },
        {
            "filename": "THM-703.jpg",
            "file_url": "http://example.test/Check/RF_M_GaseousFlowCheck/m-material.jpg",
        },
        {
            "filename": "流量计-THM-703-A741905036.pdf",
            "file_url": "http://example.test/Check/RF_M_GaseousFlowCheck/m-cert.pdf",
        },
    ]

    tasks = attachment_ocr_rules.build_flow_visual_tasks(
        {"WORKINGORDERCODE": "WO-003"},
        forms,
        attachments,
        [],
    )

    task = next(task for task in tasks if task.get("task_type") == "reference_flowmeter_certificate")
    assert [item["source_path"] for item in task["material_items"]] == [
        "http://example.test/Check/RF_M_GaseousFlowCheck/m-material.jpg"
    ]
    assert [item["source_path"] for item in task["certificate_items"]] == [
        "http://example.test/Check/RF_M_GaseousFlowCheck/m-cert.pdf"
    ]


def test_flow_visual_task_reports_vision_error_instead_of_silent_success(monkeypatch):
    def fake_extract_attachment_json(source, *, provider, task, prompt):
        return {
            "provider": "qwen3.8-max-preview",
            "status": "error",
            "source": source,
            "error": "文件不存在且未配置附件根路径/基础URL：/WebFiles/NewFiles/flow.jpg",
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "WO-005"},
            "forms": [("RF_TW_PmFlowCalibrate", {"Prev_A": "16.7", "Next_A": "16.8"})],
            "item": {
                "filename": "流量校准前.jpg",
                "source_path": "/WebFiles/NewFiles/flow.jpg",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert len(issues) == 1
    assert issues[0].rule_id == "ATTACHMENT_FLOW_VISUAL_DIAGNOSTIC"
    assert issues[0].severity == "低"
    evidence = json.loads(issues[0].evidence)
    assert evidence["working_order_code"] == "WO-005"
    assert evidence["vision_status"] == "error"
    assert "附件根路径/基础URL" in evidence["vision_error"]


def test_default_visual_allowlist_skips_pm_temp_pressure_without_calling_model(monkeypatch):
    def fail_extract_attachment_json(*args, **kwargs):
        raise AssertionError("disabled PM temp/pressure visual rule should not call the vision model")

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fail_extract_attachment_json)

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "WO-PMPRESSURE"},
            "forms": [
                (
                    "RF_Q_PMPRESSURE",
                    {
                        "PM25CHECKTEMP1VALUE": "20.1",
                        "PM25CHECKPRES1VALUE": "99.8",
                    },
                )
            ],
            "item": {
                "filename": "PM2.5温湿度气压仪器示值.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_Q_PMPRESSURE/pm25.jpg",
                "typecode": "RF_Q_PMPRESSURE",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_default_visual_allowlist_suppresses_gas_display_mismatch(monkeypatch):
    def fake_extract_attachment_json(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"SO2": 0.9, "NO2": None, "CO": None, "O3": None},
                "measured_values": {"SO2": None, "NO2": None, "CO": None, "O3": None},
                "display_units": {"SO2": "L/min"},
                "measured_units": {},
                "unit": "L/min",
                "confidence": 0.95,
                "reason": "读取到SO2仪器显示流量",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "WO-GAS"},
            "forms": [("RF_M_GASEOUSFLOWCHECK", {"DISPLAYVALUESO2": "0.6"})],
            "item": {
                "filename": "SO2显示值.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_M_GASEOUSFLOWCHECK/so2.jpg",
                "typecode": "RF_M_GASEOUSFLOWCHECK",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_monthly_te_o3_display_compares_raw_display_value(monkeypatch):
    def fake_extract_attachment_json(source, *, provider, task, prompt):
        assert "流量A" in prompt
        assert "流量B" in prompt
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"O3": 0.572},
                "display_components": {
                    "O3": [
                        {"label": "流量A", "value": 0.572, "unit": "L/min"},
                        {"label": "流量B", "value": 0.566, "unit": "L/min"},
                    ]
                },
                "measured_values": {},
                "display_units": {"O3": "L/min"},
                "measured_units": {},
                "unit": "L/min",
                "confidence": 0.95,
                "reason": "热电臭氧照片包含流量A和流量B",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "WO-M-THERMO"},
            "forms": [
                (
                    "RF_M_GASEOUSFLOWCHECK",
                    {"DEVICEBRAND": "TE", "DISPLAYVALUEO3": "0.572"},
                )
            ],
            "item": {
                "filename": "O3流量检查照片.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_M_GASEOUSFLOWCHECK/o3.jpg",
                "typecode": "RF_M_GASEOUSFLOWCHECK",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_monthly_te_o3_display_uses_raw_value_when_components_are_incomplete(monkeypatch):
    seen_prompt = {}

    def fake_extract_attachment_json(source, *, provider, task, prompt):
        seen_prompt["text"] = prompt
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"O3": 0.698},
                "display_components": {},
                "measured_values": {},
                "display_units": {"O3": "L/min"},
                "measured_units": {},
                "unit": "L/min",
                "confidence": 0.82,
                "reason": "只识别到热电臭氧照片的单个流量分量",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "WO-M-THERMO-INCOMPLETE"},
            "forms": [
                (
                    "RF_M_GASEOUSFLOWCHECK",
                    {"DEVICEBRAND": "TE", "DISPLAYVALUEO3": "0.698"},
                )
            ],
            "item": {
                "filename": "O3示值.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_M_GASEOUSFLOWCHECK/o3.jpg",
                "typecode": "RF_M_GASEOUSFLOWCHECK",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []
    assert "不能同时识别流量A和流量B" in seen_prompt["text"]


def test_monthly_non_api_te_brand_skips_flow_identification(monkeypatch):
    _enable_flow_visual_rules(monkeypatch, "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH")

    def fake_extract_attachment_json(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"O3": 0.572},
                "display_components": {
                    "O3": [
                        {"label": "流量A", "value": 0.572, "unit": "L/min"},
                        {"label": "流量B", "value": 0.566, "unit": "L/min"},
                    ]
                },
                "measured_values": {},
                "display_units": {"O3": "L/min"},
                "measured_units": {},
                "unit": "L/min",
                "confidence": 0.95,
                "reason": "非热电品牌不应把A和B相加",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "WO-M-FPI"},
            "forms": [
                (
                    "RF_M_GASEOUSFLOWCHECK",
                    {"DEVICEBRAND": "FPI", "DISPLAYVALUEO3": "1.138"},
                )
            ],
            "item": {
                "filename": "O3流量检查照片.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_M_GASEOUSFLOWCHECK/o3.jpg",
                "typecode": "RF_M_GASEOUSFLOWCHECK",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_quarter_gas_flow_attachment_does_not_compare_monthly_form(monkeypatch):
    def fake_extract_attachment_json(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {},
                "measured_values": {"SO2": 6.105},
                "display_units": {},
                "measured_units": {"SO2": "LPM"},
                "unit": "L/min",
                "confidence": 0.95,
                "reason": "季度6L实测流量照片",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "WO-Q"},
            "forms": [
                ("RF_M_GASEOUSFLOWCHECK", {"MEASUREDVALUESO2": "0.442"}),
                ("RF_Q_GaseousFlowCheck", {"RF_Valuve_60": "6105"}),
            ],
            "item": {
                "filename": "6L实测流量.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_Q_GaseousFlowCheck/6l.jpg",
                "typecode": "RF_Q_GaseousFlowCheck",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_quarter_gas_flow_measured_photo_compares_rf_value(monkeypatch):
    def fake_extract_attachment_json(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {},
                "measured_values": {"60": 6200},
                "display_units": {},
                "measured_units": {"60": "ml/min"},
                "unit": "ml/min",
                "confidence": 0.95,
                "reason": "季度6L实测流量照片",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "WO-Q"},
            # 表单值取明显超出季度容差（2%）的量级：6200 对 6400 差 3.2%；
            # 实测分布里 1% 上下的誊写噪声属正常（80.84 对 79.71 ≈ 1.4%），不应报。
            "forms": [("RF_Q_GaseousFlowCheck", {"RF_Valuve_60": "6400"})],
            "item": {
                "filename": "6L实测流量.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_Q_GaseousFlowCheck/6l.jpg",
                "typecode": "RF_Q_GaseousFlowCheck",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert len(issues) == 1
    assert issues[0].rule_id == "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH"
    assert "RF_Valuve_60=6400.0" in issues[0].message


def test_quarter_gas_flow_photo_within_tolerance_is_consistent(monkeypatch):
    """照片读数与表单誊写差 ~1.4% 属实测正常范围：季度容差（2%）内不报不一致。"""

    def fake_extract_attachment_json(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {},
                "measured_values": {},
                "unit": "",
                "visible_flow_values": [{"label": "CCM", "value": 80.84, "unit": "CCM"}],
                "confidence": 0.95,
                "reason": "80测值照片",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "WO-Q"},
            "forms": [("RF_Q_GaseousFlowCheck", {"RF_Valuve_80": "79.71"})],
            "item": {
                "filename": "80测值.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_Q_GaseousFlowCheck/80.jpg",
                "typecode": "RF_Q_GaseousFlowCheck",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_quarterly_flow_filename_point_roles():
    parse = attachment_ocr_rules._quarterly_flow_point_role
    assert parse({"filename": "8500示值.jpg"}) == ("85", "display")
    assert parse({"filename": "6000测值.jpg"}) == ("60", "measured")
    assert parse({"filename": "零气35%测值.jpg"}) == ("35", "measured")
    assert parse({"filename": "80测值.jpg"}) == ("80", "measured")
    assert parse({"filename": "50示值.JPG"}) == ("50", "display")
    assert parse({"filename": "20小流量显示.jpg"}) == ("20", "display")
    assert parse({"filename": "6.0大流量显示.jpg"}) == ("60", "display")
    assert parse({"filename": "3500实测流量.jpg"}) == ("35", "measured")
    assert parse({"filename": "6L实测流量.jpg"}) == ("60", "measured")
    # 点了污染物或 PM 的命名（月度、校准照片）不属季度点位，不得误配
    assert parse({"filename": "PM10流量测值.jpg"}) is None
    assert parse({"filename": "SO2流量示值.jpg"}) is None
    assert parse({"filename": "室内温湿度.jpg"}) is None
    # 只写了点位、没写示值/测值：角色留空，由读数对示值、测值两个槽位比对确认
    assert parse({"filename": "8500流量.jpg"}) == ("85", None)
    assert parse({"filename": "20流量.jpg"}) == ("20", None)
    assert parse({"filename": "8500.jpg"}) == ("85", None)
    # 流量计读数与测值同义；60、85 只在带百分号时辨得出（M3 首批 6 张季度照片因此未比对）
    assert parse({"filename": "标气50%流量计读数.jpg"}) == ("50", "measured")
    assert parse({"filename": "零气60%流量计读数.jpg"}) == ("60", "measured")
    assert parse({"filename": "零气85%流量计读数.JPG"}) == ("85", "measured")
    assert parse({"filename": "85%示值.jpg"}) == ("85", "display")
    # 流量检查拍的是流量计读数：按测值
    assert parse({"filename": "20%标气流量检查.jpg"}) == ("20", "measured")
    assert parse({"filename": "35%零气流量检查.jpg"}) == ("35", "measured")
    assert parse({"filename": "连中小流量检查输出值80.jpg"}) == ("80", "measured")
    # 角色明确、点位辨不出（带单位的数字不是点位）：点位留空，按该角色的全部点位比对
    assert parse({"filename": "实测8.5L.jpg"}) == (None, "measured")
    assert parse({"filename": "实测80ML.jpg"}) == (None, "measured")
    assert parse({"filename": "50ml流量示值.JPG"}) == (None, "display")
    assert parse({"filename": "50ml流量测值.JPG"}) == (None, "measured")
    assert parse({"filename": "2.5测值.jpg"}) is None  # 没点明是流量照片，不比
    # 温湿度计、大气压计的显示照片画面里可能带分析仪采样流量，不是季度点位（12-14 预跑 …478379 被语义复核撤销）
    assert parse({"filename": "温湿度计显示.jpg"}) is None
    assert parse({"filename": "现场温湿度、大气压测值.jpg"}) is None
    assert parse({"filename": "大气压计示值.jpg"}) is None
    assert parse({"filename": "仪器读数.jpg"}) is None  # 读数未点明流量计，不比
    assert parse({"filename": "压力.jpg"}) is None
    # 点位 + 大/小流量（第三种命名，12-14 …478379）：没有角色词，对两个槽位确认
    assert parse({"filename": "6000大流量.jpg"}) == ("60", None)
    assert parse({"filename": "20小流量.jpg"}) == ("20", None)


def test_quarterly_point_flow_filename_is_flow_visual_candidate():
    candidate = attachment_ocr_rules._is_flow_visual_candidate
    # ``8500流量`` 没有角色关键词，此前不进识别范围，读数无从比对
    assert candidate({"filename": "8500流量.jpg", "types": ["photo"]})
    assert candidate({"filename": "20流量.jpg", "types": ["photo"]})
    assert candidate({"filename": "6000大流量.jpg", "types": ["photo"]})
    assert candidate({"filename": "20小流量.jpg", "types": ["photo"]})
    assert candidate({"filename": "35%零气流量检查.jpg", "types": ["photo"]})
    assert not candidate({"filename": "SO2流量.jpg", "types": ["photo"]})
    assert not candidate({"filename": "大流量计.jpg", "types": ["photo"]})
    assert not candidate({"filename": "工控机时间.jpg", "types": ["photo"]})


def _run_quarter_photo(monkeypatch, filename, form, readings, slots=None):
    """季度气表照片：读数 ``[(值, 单位)]`` 在可见读数里，``slots`` 另给角色槽位（校准器面板照片会填）。"""

    _enable_flow_visual_rules(
        monkeypatch,
        "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH",
        "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH",
    )
    slots = slots or {}
    task = {
        "task_type": "flow_visual",
        "order": {"WORKINGORDERCODE": "WO-Q"},
        "forms": [("RF_Q_GaseousFlowCheck", form)],
        "item": {
            "filename": filename,
            "source_path": f"/WebFiles/NewFiles/Check/RF_Q_GaseousFlowCheck/{filename}",
            "typecode": "RF_Q_GaseousFlowCheck",
            "types": ["photo"],
        },
    }
    result = {
        "status": "success",
        "data": {
            "is_gas_flow_panel_photo": True,
            "display_values": slots.get("display_values", {}),
            "measured_values": slots.get("measured_values", {}),
            "visible_flow_values": [{"label": unit, "value": value, "unit": unit} for value, unit in readings],
            "confidence": 0.95,
            "reason": "外接流量计读数",
        },
    }
    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", lambda *args, **kwargs: result)
    issues = []
    attachment_ocr_rules.run_flow_visual_task(task, issues)
    return issues


def test_quarter_gas_flow_filename_without_role_is_confirmed_by_either_slot(monkeypatch):
    """``8500流量`` 这类没写示值/测值的照片：读数与示值、测值任一槽位一致即确认，都对不上才报。"""

    # 实拍：读数 8.68/8.53 LPM，表单示值 8500、测值 8663
    assert _run_quarter_photo(
        monkeypatch, "8500流量.jpg", {"DF_Valuve_85": "8500", "RF_Valuve_85": "8663"}, [(8.68, "LPM"), (8.53, "SLPM")]
    ) == []
    # 读数只与示值槽一致同样确认
    assert _run_quarter_photo(monkeypatch, "20流量.jpg", {"DF_Valuve_20": "20.0", "RF_Valuve_20": "21.15"}, [(20.0, "CCM")]) == []
    # 两个槽位都对不上：只报一条，归测值规则（这类照片与示值照片成对拍摄，拍的是流量计），证据带两个槽位
    issues = _run_quarter_photo(monkeypatch, "20流量.jpg", {"DF_Valuve_20": "20.0", "RF_Valuve_20": "20.09"}, [(19.2, "CCM")])

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH"]
    assert [row["field"] for row in json.loads(issues[0].evidence)["comparisons"]] == ["RF_Valuve_20", "DF_Valuve_20"]
    assert "RF_Valuve_20=20.09" in issues[0].message


def test_quarter_gas_flow_flow_check_filename_compares_measured_slot(monkeypatch):
    """``流量检查`` 拍的是流量计读数（测值）：按测值槽比对，读数等于示值槽也不算一致。"""

    # 实拍：20%标气流量检查 读数 20.09，表单测值 20.09、示值 20.0 → 一致
    assert _run_quarter_photo(
        monkeypatch, "20%标气流量检查.jpg", {"DF_Valuve_20": "20.0", "RF_Valuve_20": "20.09"}, [(20.09, "CCM")]
    ) == []
    issues = _run_quarter_photo(monkeypatch, "35%零气流量检查.jpg", {"DF_Valuve_35": "3400", "RF_Valuve_35": "3570"}, [(3.40, "LPM")])

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH"]
    assert "RF_Valuve_35=3570.0" in issues[0].message


def test_quarter_gas_flow_role_without_point_compares_every_point_of_that_role(monkeypatch):
    """``实测8.5L`` 这类角色明确、点位辨不出的照片：读数与该角色任一点位一致即确认。"""

    # 实拍：读数 8.4233 L/min，表单测值 8423.3、示值 8500 → 与测值槽一致
    assert _run_quarter_photo(
        monkeypatch, "实测8.5L.jpg", {"DF_Valuve_85": "8500", "RF_Valuve_85": "8423.3"}, [(8.4233, "L/min")]
    ) == []
    issues = _run_quarter_photo(
        monkeypatch, "实测80ML.jpg", {"DF_Valuve_80": "80.0", "RF_Valuve_80": "78.71", "RF_Valuve_20": "19.8"}, [(70.0, "CCM")]
    )

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH"]
    assert "RF_Valuve_80=78.71" in issues[0].message


def test_quarter_gas_flow_display_role_without_flow_in_name_is_not_compared(monkeypatch):
    """``温湿度计显示`` 只带角色词、没点明流量：画面里的分析仪采样流量不是季度点位读数，不比对。

    12-14 预跑 …478379：4.75 L/min 对全部示值点位都不一致，成了候选，靠语义复核才撤销。
    """

    assert _run_quarter_photo(
        monkeypatch, "温湿度计显示.jpg", {"DF_Valuve_85": "8500", "DF_Valuve_60": "6000"}, [(4.75, "L/min")]
    ) == []


def test_quarter_gas_flow_reading_filed_under_channel_key_is_a_candidate(monkeypatch):
    """校准器面板照片的读数可能按通道名入槽（MGC101 的 ``SO2=49.957 CCM``），可见读数里只剩未用通道的 0。

    12-17 预跑 …761518：点位槽位取不到读数，0.0 对 49.957 成了候选，靠语义复核才撤销。
    """

    # 实拍：同角色的其他槽位读数也是候选，与示值槽一致即确认
    assert _run_quarter_photo(
        monkeypatch,
        "标准气流量显示50%.jpg",
        {"DF_Valuve_50": "49.957", "RF_Valuve_50": "49.38"},
        [(0.0, "CCM")],
        slots={"display_values": {"SO2": 49.957}},
    ) == []
    # 槽位读数对不上照常报，报的是槽位读数而不是 0.0
    issues = _run_quarter_photo(
        monkeypatch,
        "标准气流量显示50%.jpg",
        {"DF_Valuve_50": "49.957", "RF_Valuve_50": "49.38"},
        [(0.0, "CCM")],
        slots={"display_values": {"SO2": 45.0}},
    )

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH"]
    assert {row["visual_value"] for row in json.loads(issues[0].evidence)["comparisons"]} == {45.0, 0.0}


def test_quarter_gas_flow_big_small_flow_filename_is_confirmed_by_either_slot(monkeypatch):
    """``6000大流量``/``20小流量``：没有角色词的第三种命名，读数对两个槽位任一一致即确认。"""

    # 实拍 …478379：表单示值 6000、测值 5850
    assert _run_quarter_photo(monkeypatch, "6000大流量.jpg", {"DF_Valuve_60": "6000", "RF_Valuve_60": "5850"}, [(5.85, "L/min")]) == []
    issues = _run_quarter_photo(monkeypatch, "20小流量.jpg", {"DF_Valuve_20": "20.0", "RF_Valuve_20": "19.40"}, [(30.0, "CCM")])

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH"]


def test_flow_visual_slots_go_to_photos_a_visual_rule_can_use(monkeypatch):
    """每单识别名额有限：没有视觉规则消费的照片（站点维护表的 PM 流量检查照片）不占名额。

    2026-12-11 实测工单 …421803：4 张 PM 流量检查照片占了名额，排在其后的 SO2 月度流量照片
    被截掉、从未识别。
    """
    monkeypatch.setattr(
        attachment_ocr_rules,
        "visual_profile",
        lambda: {**load_visual_profile(), "max_attachments_per_order": 3},
    )
    forms = [
        ("RF_M_StationDeviceMaintain", {"WORKINGORDERCODE": "WO-SLOT"}),
        ("RF_Q_GaseousFlowCheck", {"WORKINGORDERCODE": "WO-SLOT", "DF_Valuve_85": "8500"}),
    ]
    attachments = [
        {
            "FILENAME": f"PM10流量检查{index}.jpg",
            "FILEPATH": f"http://example.test/Check/RF_M_StationDeviceMaintain/pm{index}.jpg",
            "TYPECODE": "RF_M_StationDeviceMaintain",
        }
        for index in (1, 2, 3)
    ]
    attachments.append(
        {
            "FILENAME": "零气85%流量计读数.jpg",
            "FILEPATH": "http://example.test/Check/RF_Q_GaseousFlowCheck/q85.jpg",
            "TYPECODE": "RF_Q_GaseousFlowCheck",
        }
    )

    tasks = attachment_ocr_rules.build_flow_visual_tasks({"WORKINGORDERCODE": "WO-SLOT"}, forms, attachments, [])

    names = [task["item"]["filename"] for task in tasks if task.get("task_type") == "flow_visual"]
    assert names == ["零气85%流量计读数.jpg"]


def _quarter_meter_reading_task(filename, value, unit, form_value):
    return {
        "task_type": "flow_visual",
        "order": {"WORKINGORDERCODE": "WO-Q"},
        "forms": [("RF_Q_GaseousFlowCheck", {"RF_Valuve_85" if "85%" in filename else "RF_Valuve_50": form_value})],
        "item": {
            "filename": filename,
            "source_path": f"/WebFiles/NewFiles/Check/RF_Q_GaseousFlowCheck/{filename}",
            "typecode": "RF_Q_GaseousFlowCheck",
            "types": ["photo"],
        },
    }, {
        "status": "success",
        "data": {
            "is_gas_flow_panel_photo": True,
            "display_values": {},
            "measured_values": {},
            "visible_flow_values": [{"label": "CCM", "value": value, "unit": unit}],
            "confidence": 0.95,
            "reason": "外接流量计读数",
        },
    }


def test_quarter_gas_flow_meter_reading_filename_compares_rf_value(monkeypatch):
    """``标气50%流量计读数`` 是流量计测值：此前文件名解析不出角色，读数与表单对不上也不报。"""
    _enable_flow_visual_rules(monkeypatch, "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH")
    task, result = _quarter_meter_reading_task("标气50%流量计读数.jpg", 51.2, "CCM", "49.11")

    monkeypatch.setattr(
        attachment_ocr_rules, "extract_attachment_json", lambda *args, **kwargs: result
    )
    issues = []
    attachment_ocr_rules.run_flow_visual_task(task, issues)

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH"]
    assert "RF_Valuve_50=49.11" in issues[0].message


def test_quarter_gas_flow_slpm_only_reading_matches_sccm_form_value(monkeypatch):
    """只有 SLPM 读数的照片按同量纲归一为 SCCM 再比：8.492 SLPM 对表单 8455 一致，不报。"""
    _enable_flow_visual_rules(monkeypatch, "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH")
    task, result = _quarter_meter_reading_task("零气85%流量计读数.jpg", 8.492, "SLPM", "8455")

    monkeypatch.setattr(
        attachment_ocr_rules, "extract_attachment_json", lambda *args, **kwargs: result
    )
    issues = []
    attachment_ocr_rules.run_flow_visual_task(task, issues)

    assert issues == []
    # 归一后仍对不上的要报，且证据里是归一后的值
    task, result = _quarter_meter_reading_task("零气85%流量计读数.jpg", 9.9, "SLPM", "8455")
    issues = []
    attachment_ocr_rules.run_flow_visual_task(task, issues)

    assert len(issues) == 1
    assert "图片值 9900.0 / 表单 RF_Valuve_85=8455.0" in issues[0].message


def test_pm_membrane_attachment_matches_pm10_form_by_typecode(monkeypatch):
    def fake_extract_attachment_json(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_pm_membrane_photo": True,
                "original_value": None,
                "check_value": 0.812,
                "visible_values": [{"label": "CAL MASS m", "value": 0.812}],
                "confidence": 0.95,
                "reason": "pm10膜片实测",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "WO-PM"},
            "forms": [
                ("RF_Q_PM25RUNSTATUSCHECK", {"PM25CHECKTEMP2VALUE": "0.807"}),
                ("RF_Q_PM10RUNSTATUSCHECK", {"PM10CHECKTEMP2VALUE": "0.812"}),
            ],
            "item": {
                "filename": "pm10膜片实测.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_Q_Pm10RunStatusCheck/pm10.jpg",
                "typecode": "RF_Q_Pm10RunStatusCheck",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_pm_membrane_attachment_matches_pm25_form_by_typecode(monkeypatch):
    def fake_extract_attachment_json(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_pm_membrane_photo": True,
                "original_value": None,
                "check_value": 0.807,
                "visible_values": [{"label": "CAL MASS m", "value": 0.807}],
                "confidence": 0.95,
                "reason": "pm2.5膜片实测",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "WO-PM"},
            "forms": [
                ("RF_Q_PM25RUNSTATUSCHECK", {"PM25CHECKTEMP2VALUE": "0.807"}),
                ("RF_Q_PM10RUNSTATUSCHECK", {"PM10CHECKTEMP2VALUE": "0.812"}),
            ],
            "item": {
                "filename": "pm2.5膜片实测.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_Q_Pm25RunStatusCheck/pm25.jpg",
                "typecode": "RF_Q_Pm25RunStatusCheck",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_pm_membrane_numbered_photos_use_filename_slot_for_original_and_check(monkeypatch):
    responses = {
        "pm10-1.jpg": {
            "status": "success",
            "data": {
                "is_pm_membrane_photo": True,
                "original_value": None,
                "check_value": 0.875,
                "visible_values": [{"label": "ABS", "value": 0.875}],
                "confidence": 0.9,
                "reason": "模型把ABS识别为本次检查值",
            },
        },
        "pm10-2.jpg": {
            "status": "success",
            "data": {
                "is_pm_membrane_photo": True,
                "original_value": 0.885,
                "check_value": None,
                "visible_values": [{"label": "CAL MASS m", "value": 0.885}],
                "confidence": 0.95,
                "reason": "模型把CAL MASS识别为原始值",
            },
        },
    }

    def fake_extract_attachment_json(source, *, provider, task, prompt):
        return responses[source]

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)

    issues = []
    forms = [
        (
            "RF_Q_PM10RUNSTATUSCHECK",
            {
                "PM10CHECKTEMP1VALUE": "0.875",
                "PM10CHECKTEMP2VALUE": "0.885",
            },
        )
    ]
    for filename, source_path in (("PM10膜片检查1.jpg", "pm10-1.jpg"), ("PM10膜片检查2.jpg", "pm10-2.jpg")):
        attachment_ocr_rules.run_flow_visual_task(
            {
                "task_type": "flow_visual",
                "order": {"WORKINGORDERCODE": "CH2606021780378435516"},
                "forms": forms,
                "item": {
                    "filename": filename,
                    "source_path": source_path,
                    "typecode": "RF_Q_Pm10RunStatusCheck",
                    "types": ["photo"],
                },
            },
            issues,
        )

    assert issues == []


def test_pm_membrane_prompt_targets_mass_factor_not_membrane_label_value(monkeypatch):
    _enable_flow_visual_rules(monkeypatch, "ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH")

    seen_prompt = {}

    def fake_extract_attachment_json(source, *, provider, task, prompt):
        seen_prompt["text"] = prompt
        return {
            "status": "success",
            "data": {
                "is_pm_membrane_photo": True,
                "original_value": None,
                "check_value": None,
                "visible_values": [
                    {"label": "校准膜读数", "value": 1404},
                    {"label": "MASS系数", "value": 7281.3},
                ],
                "confidence": 0.95,
                "reason": "prompt inspection",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "CH2606041780581111441"},
            "forms": [
                (
                    "RF_Q_PM10RUNSTATUSCHECK",
                    {
                        "PM10CHECKTEMP1VALUE": "7281.3",
                        "PM10CHECKTEMP2VALUE": "7294.9",
                    },
                )
            ],
            "item": {
                "filename": "PM10原始值.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_Q_Pm10RunStatusCheck/pm10.jpg",
                "typecode": "RF_Q_Pm10RunStatusCheck",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []
    assert "MASS系数" in seen_prompt["text"]
    assert "PM10CHECKTEMP1VALUE" in seen_prompt["text"]
    assert "校准膜读数" in seen_prompt["text"]
    assert "1400/1404" in seen_prompt["text"]
    assert "只可作为 visible_values 记录" in seen_prompt["text"]


def test_pm_membrane_result_filename_forces_check_slot_when_model_returns_both(monkeypatch):
    def fake_extract_attachment_json(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_pm_membrane_photo": True,
                "original_value": 7294.9,
                "check_value": 7294.9,
                "visible_values": [
                    {"label": "MASS系数", "value": 7294.9},
                    {"label": "校准膜读数", "value": 1404},
                ],
                "confidence": 0.95,
                "reason": "模型同时填了两个槽位",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract_attachment_json)

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "CH2606041780581111441"},
            "forms": [
                (
                    "RF_Q_PM10RUNSTATUSCHECK",
                    {
                        "PM10CHECKTEMP1VALUE": "7281.3",
                        "PM10CHECKTEMP2VALUE": "7294.9",
                    },
                )
            ],
            "item": {
                "filename": "PM10膜片结果.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_Q_Pm10RunStatusCheck/pm10-result.jpg",
                "typecode": "RF_Q_Pm10RunStatusCheck",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_pm_temp_pressure_visual_rule_marks_mismatch_as_visual_review_candidate(monkeypatch):
    _enable_flow_visual_rules(monkeypatch, "ATTACHMENT_PM_TEMP_PRESSURE_VALUE_MISMATCH")

    def fake_extract_attachment_json(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_pm_temp_pressure_photo": True,
                "values": {
                    "PM25": {
                        "temperature_display": 21.1,
                        "temperature_standard": None,
                        "pressure_display": 99.8,
                        "pressure_standard": None,
                    }
                },
                "confidence": 0.93,
                "reason": "PM2.5温湿度气压仪器示值照片",
            },
        }

    monkeypatch.setattr(
        attachment_ocr_rules,
        "extract_attachment_json",
        fake_extract_attachment_json,
    )

    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "WO-PMPRESSURE"},
            "forms": [
                (
                    "RF_Q_PMPRESSURE",
                    {
                        "PM25CHECKTEMP1VALUE": "20.1",
                        "PM25CHECKTEMP2VALUE": "20.0",
                        "PM25CHECKPRES1VALUE": "99.8",
                        "PM25CHECKPRES2VALUE": "100.0",
                    },
                )
            ],
            "item": {
                "filename": "PM2.5温湿度气压仪器示值.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_Q_PMPRESSURE/pm25.jpg",
                "typecode": "RF_Q_PMPRESSURE",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_PM_TEMP_PRESSURE_VALUE_MISMATCH"]
    evidence = json.loads(issues[0].evidence)
    assert evidence["needs_visual_review"] is True
    assert "高置信度" in evidence["promotion_policy"]


def test_pm_flow_calibration_reading_matches_any_of_the_six_fields(monkeypatch):
    """照片分不清校准前还是后（实测 11/11 读数=某表单字段但角色收窄后只有 3 次比对）：
    读数对 Prev/Next × S/A/B 六个字段任一比对，命中即视为记录一致。"""

    def fake_ocr(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_flow_calibration_photo": True,
                "before_flow": 16.63,
                "after_flow": None,
                "unit": "L/min",
                "confidence": 0.95,
                "reason": "校准前读数 16.63",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []

    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "CH2606011780295505974"},
            "forms": [
                (
                    "RF_TW_PmFlowCalibrate",
                    {
                        "WORKINGORDERCODE": "CH2606011780295505974",
                        "PollutantType": "PM10",
                        "Prev_S": "15.00",
                        "Prev_A": "14.80",
                        "Prev_B": "15.20",
                        "Next_S": "16.661",
                        "Next_A": "16.63",
                        "Next_B": "16.66",
                    },
                )
            ],
            "item": {
                "filename": "PM10流量校准前.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_TW_PmFlowCalibrate/before.jpg",
                "typecode": "RF_TW_PmFlowCalibrate",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_pm_flow_calibration_reading_matching_no_field_flags_mismatch(monkeypatch):
    def fake_ocr(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_flow_calibration_photo": True,
                "before_flow": 18.0,
                "after_flow": None,
                "unit": "L/min",
                "confidence": 0.95,
                "reason": "读数与表单完全对不上",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []
    attachment_ocr_rules.run_flow_visual_task(
        {
            "task_type": "flow_visual",
            "order": {"WORKINGORDERCODE": "CH2606011780295505974"},
            "forms": [
                (
                    "RF_TW_PmFlowCalibrate",
                    {
                        "WORKINGORDERCODE": "CH2606011780295505974",
                        "PollutantType": "PM10",
                        "Prev_S": "15.00",
                        "Prev_A": "14.80",
                        "Prev_B": "15.20",
                        "Next_S": "16.661",
                        "Next_A": "16.63",
                        "Next_B": "16.66",
                    },
                )
            ],
            "item": {
                "filename": "PM10流量校准前.jpg",
                "source_path": "/WebFiles/NewFiles/Check/RF_TW_PmFlowCalibrate/before.jpg",
                "typecode": "RF_TW_PmFlowCalibrate",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH"]
    evidence = json.loads(issues[0].evidence)
    fields = {comparison["field"] for comparison in evidence["comparisons"]}
    assert fields == {"Prev_S", "Prev_A", "Prev_B", "Next_S", "Next_A", "Next_B"}


def _pm_flow_calibration_task(data):
    return {
        "task_type": "flow_visual",
        "order": {"WORKINGORDERCODE": "CH2612101796900080048"},
        "forms": [
            (
                "RF_TW_PmFlowCalibrate",
                {
                    "WORKINGORDERCODE": "CH2612101796900080048",
                    "PollutantType": "PM10",
                    "Prev_S": "16.675",
                    "Prev_A": "16.87",
                    "Prev_B": "16.67",
                },
            )
        ],
        "item": {
            "filename": "PM10测量流量.jpg",
            "source_path": "/WebFiles/NewFiles/Check/RF_TW_PmFlowCalibratePM10/meter.jpg",
            "typecode": "RF_TW_PmFlowCalibratePM10",
            "types": ["photo"],
        },
    }, {"status": "success", "data": {"is_flow_calibration_photo": True, "unit": "L/min", **data}}


def test_pm_flow_calibration_visible_readings_match_form_when_photo_has_no_before_after_label(monkeypatch):
    """照片没有校准前/后标识时模型只把读数放进 visible_flow_values（M3 首批 13 张里 9 张）：
    可见读数对同一组校准字段比对，与记录一致就不报。此前这些照片一次比对都不发生。"""
    _enable_flow_visual_rules(monkeypatch, "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH")
    task, result = _pm_flow_calibration_task(
        {"before_flow": None, "after_flow": None,
         "visible_flow_values": [{"label": "Volu Flow", "value": 16.675, "unit": "L/min"}], "confidence": 0.95}
    )

    monkeypatch.setattr(
        attachment_ocr_rules, "extract_attachment_json", lambda *args, **kwargs: result
    )
    issues = []
    attachment_ocr_rules.run_flow_visual_task(task, issues)

    assert issues == []


def test_pm_flow_calibration_visible_readings_matching_no_field_flags_mismatch(monkeypatch):
    _enable_flow_visual_rules(monkeypatch, "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH")
    task, result = _pm_flow_calibration_task(
        {"before_flow": None, "after_flow": None,
         "visible_flow_values": [{"label": "Volu Flow", "value": 18.0, "unit": "L/min"}], "confidence": 0.95}
    )

    monkeypatch.setattr(
        attachment_ocr_rules, "extract_attachment_json", lambda *args, **kwargs: result
    )
    issues = []
    attachment_ocr_rules.run_flow_visual_task(task, issues)

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH"]
    assert "visible_flow 图片值 18.0 / 表单 Prev_S=16.675" in issues[0].message
    evidence = json.loads(issues[0].evidence)
    # 表单只填了校准前三个字段：证据里就是参与比对的这三列。
    assert {comparison["field"] for comparison in evidence["comparisons"]} == {"Prev_S", "Prev_A", "Prev_B"}


def test_pm_flow_calibration_slot_reading_takes_precedence_over_visible_readings(monkeypatch):
    """模型给出了前/后读数时仍以它为准：可见读数里恰有一个能对上别的字段，不能据此放行。"""
    _enable_flow_visual_rules(monkeypatch, "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH")
    task, result = _pm_flow_calibration_task(
        {"before_flow": 18.0, "after_flow": None,
         "visible_flow_values": [{"label": "Volu Flow", "value": 16.675, "unit": "L/min"}], "confidence": 0.95}
    )

    monkeypatch.setattr(
        attachment_ocr_rules, "extract_attachment_json", lambda *args, **kwargs: result
    )
    issues = []
    attachment_ocr_rules.run_flow_visual_task(task, issues)

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH"]
    assert "before_flow 图片值 18.0" in issues[0].message

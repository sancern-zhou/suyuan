import json

from app.services.ops_audit.rules.rf_calibration_date_rules import check_rf_calibration_dates
from app.services.ops_audit.rules.rf_formula_rules import check_rf_formula_values


def test_quarter_gaseous_flow_target_point_mismatch_detects_wrong_standard_point():
    issues = []
    order = {"WORKINGORDERCODE": "CH2605271779848396378"}
    form = {
        "WORKINGORDERCODE": "CH2605271779848396378",
        "DF_Valuve_35": "2000",
        "RF_Valuve_35": "2021",
        "DF_Valuve_20": "20",
        "RF_Valuve_20": "19.98",
    }

    check_rf_formula_values(order, [("RF_Q_GaseousFlowCheck", form)], issues)

    matching = [issue for issue in issues if issue.rule_id == "RF_Q_GASEOUS_FLOW_TARGET_POINT_MISMATCH"]
    assert len(matching) == 1
    assert "35" in matching[0].message
    evidence = json.loads(matching[0].evidence)
    assert evidence["violations"][0]["field"] == "DF_Valuve_35"
    assert evidence["violations"][0]["expected_target"] == 3500


def test_quarter_gaseous_flow_target_point_mismatch_detects_wrong_zero_point():
    issues = []
    order = {"WORKINGORDERCODE": "CH2605261779792743082"}
    form = {
        "WORKINGORDERCODE": "CH2605261779792743082",
        "DF_Valuve_35": "3500",
        "RF_Valuve_35": "3892",
        "DF_Valuve_20": "10",
        "RF_Valuve_20": "10.84",
    }

    check_rf_formula_values(order, [("RF_Q_GaseousFlowCheck", form)], issues)

    matching = [issue for issue in issues if issue.rule_id == "RF_Q_GASEOUS_FLOW_TARGET_POINT_MISMATCH"]
    assert len(matching) == 1
    evidence = json.loads(matching[0].evidence)
    df20 = next(item for item in evidence["violations"] if item["field"] == "DF_Valuve_20")
    assert df20["expected_target"] == 20


def test_quarter_gaseous_flow_target_point_allows_correct_selected_points():
    issues = []
    order = {"WORKINGORDERCODE": "WO-CORRECT-POINTS"}
    form = {
        "WORKINGORDERCODE": "WO-CORRECT-POINTS",
        "DF_Valuve_60": "6000",
        "RF_Valuve_60": "6048",
        "DF_Valuve_50": "50",
        "RF_Valuve_50": "51.35",
    }

    check_rf_formula_values(order, [("RF_Q_GaseousFlowCheck", form)], issues)

    assert [issue for issue in issues if issue.rule_id == "RF_Q_GASEOUS_FLOW_TARGET_POINT_MISMATCH"] == []


def test_calibration_expiry_date_is_valid_for_the_entire_same_day():
    order = {
        "WORKINGORDERCODE": "CH2607091783605182246",
        "STATIONID": "1724",
        "CREATETIME": "2026-07-09 21:53:02",
    }
    form = {
        "WORKINGORDERCODE": "CH2607091783605182246",
        "STATIONID": "1724",
        "CHECKDATE": "2026-07-09 15:15:00",
        "F_PrevDate": "2026-06-25 00:00:00",
        "F_NextDate": "2026-07-09 00:00:00",
    }
    issues = []

    check_rf_calibration_dates(order, [("RF_TW_PmFlowCalibrate", form)], issues)

    assert issues == []


def test_expired_calibration_evidence_and_message_include_human_readable_dates():
    order = {
        "WORKINGORDERCODE": "CH2607091783605182246",
        "STATIONID": "1724",
        "CREATETIME": "2026-07-09 21:53:02",
    }
    form = {
        "WORKINGORDERCODE": "CH2607091783605182246",
        "STATIONID": "1724",
        "CHECKDATE": "2026-07-09 15:15:00",
        "F_PrevDate": "2026-06-25 00:00:00",
        "F_NextDate": "2026-07-08 00:00:00",
    }
    issues = []

    check_rf_calibration_dates(order, [("RF_TW_PmFlowCalibrate", form)], issues)

    assert len(issues) == 1
    assert issues[0].message == (
        "RF表单校准有效期异常: 流量计校准有效期至2026-07-08 00:00:00，"
        "本次检查时间为2026-07-09 15:15:00"
    )
    violation = json.loads(issues[0].evidence)["violations"][0]
    assert violation["reason"] == "not_after_reference"
    assert violation["description"] == (
        "流量计校准有效期至2026-07-08 00:00:00，"
        "本次检查时间为2026-07-09 15:15:00"
    )


def test_quarter_flow_point_judged_on_corrected_flow_not_valve_setpoint():
    """罗定罗光 CH2611181794979723142：设定值 21.1，修正后 19.856 属正常 20 点。"""

    issues = []
    order = {"WORKINGORDERCODE": "CH2611181794979723142"}
    form = {
        "WORKINGORDERCODE": "CH2611181794979723142",
        "DF_Valuve_20": "21.1",
        "DF_Qm_20": "19.856",
        "RF_Valuve_20": "22.82",
        "RF_Qs_20": "19.817",
    }

    check_rf_formula_values(order, [("RF_Q_GaseousFlowCheck", form)], issues)

    assert [issue for issue in issues if issue.rule_id == "RF_Q_GASEOUS_FLOW_TARGET_POINT_MISMATCH"] == []


def test_quarter_flow_point_flags_corrected_drift_even_when_setpoint_is_exact():
    """梅华西路 CH2611061793948989149：设定值精准，修正后 8% 漂移是真问题。"""

    issues = []
    order = {"WORKINGORDERCODE": "CH2611061793948989149"}
    form = {
        "WORKINGORDERCODE": "CH2611061793948989149",
        "DF_Valuve_85": "8503",
        "DF_Qm_85": "9192.056",
        "DF_Valuve_60": "6000",
        "DF_Qm_60": "6486.313",
    }

    check_rf_formula_values(order, [("RF_Q_GaseousFlowCheck", form)], issues)

    matching = [issue for issue in issues if issue.rule_id == "RF_Q_GASEOUS_FLOW_TARGET_POINT_MISMATCH"]
    assert len(matching) == 1
    violation = json.loads(matching[0].evidence)["violations"][0]
    assert violation["field"] == "DF_Qm_85"
    assert violation["setpoint_field"] == "DF_Valuve_85"
    assert violation["setpoint_value"] == 8503


def test_quarter_flow_point_falls_back_to_setpoint_when_corrected_flow_missing():
    issues = []
    order = {"WORKINGORDERCODE": "WO-NO-CORRECTED"}
    form = {
        "WORKINGORDERCODE": "WO-NO-CORRECTED",
        "DF_Valuve_35": "2000",
    }

    check_rf_formula_values(order, [("RF_Q_GaseousFlowCheck", form)], issues)

    matching = [issue for issue in issues if issue.rule_id == "RF_Q_GASEOUS_FLOW_TARGET_POINT_MISMATCH"]
    assert len(matching) == 1
    violation = json.loads(matching[0].evidence)["violations"][0]
    assert violation["field"] == "DF_Valuve_35"


def test_quarter_flow_point_skips_unexecuted_points():
    issues = []
    order = {"WORKINGORDERCODE": "WO-ZERO-POINTS"}
    form = {
        "WORKINGORDERCODE": "WO-ZERO-POINTS",
        "DF_Valuve_60": "0",
        "DF_Qm_60": "0",
        "DF_Valuve_35": "/",
        "DF_Qm_35": "NaN",
    }

    check_rf_formula_values(order, [("RF_Q_GaseousFlowCheck", form)], issues)

    assert [issue for issue in issues if issue.rule_id == "RF_Q_GASEOUS_FLOW_TARGET_POINT_MISMATCH"] == []

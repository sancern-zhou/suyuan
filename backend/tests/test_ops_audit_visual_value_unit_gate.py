"""读数规则的命中要带着照片上读到的单位过证据门槛。

此前规则把比对明细的 ``visual_unit`` 写死为空串，颗粒物流量校准和月度气表的命中过不了
最终清单的证据门槛（历史 13 条命中里 12 条被判 ``weak_mismatch_evidence``）。旧测试的
比对明细是手写的，没有走真实规则生成明细的路径，所以一直没暴露。这里的命中全部由真实
规则函数产出，只把模型识别结果换成固定应答。
"""

import json
from dataclasses import asdict

from app.services.ops_audit import final_issue_list as fil
from app.services.ops_audit.rules import attachment_ocr_rules as rules
from app.services.ops_audit.review_artifacts import build_report_input

ORDER = {"WORKINGORDERCODE": "WO-1"}
READ_RULE_IDS = {
    "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH",
    "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH",
    "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH",
}


def _recognized(data):
    return {"status": "success", "data": {"confidence": 0.95, **data}, "image_sha256": "abc"}


def _photo(filename, table):
    return {"filename": filename, "source_path": f"/WebFiles/{filename}", "typecode": table, "types": ["photo"]}


def _run(monkeypatch, table, form, item, data):
    monkeypatch.setattr(rules, "extract_attachment_json", lambda *args, **kwargs: _recognized(data))
    issues = []
    if table == "RF_TW_PmFlowCalibrate":
        rules._check_pm_flow_calibration_visual(ORDER, table, form, item, issues)
    else:
        rules._check_gas_flow_display_visual(ORDER, table, form, item, issues)
    # 没有水印读数时不产水印命中；除读数比对外只允许"单位不可比"的技术诊断。
    assert all(
        issue.rule_id in READ_RULE_IDS or issue.rule_id == "ATTACHMENT_FLOW_VISUAL_DIAGNOSTIC"
        for issue in issues
    )
    return issues


def _confirmed_review(issue):
    """与语义复核"确认"的生产结果同形。"""

    record = asdict(issue)
    return {
        "results": [
            {
                "working_order_code": "WO-1",
                "judgment": "confirmed_issue",
                "supported_rule_ids": [issue.rule_id],
                "can_promote_to_final_issue": True,
                "confidence": 0.92,
                "conclusion": "语义复核确认附件图片识别问题成立。",
                "source_issue": record,
                "evidence_summary": {"sample_issues": [record]},
            }
        ]
    }


def _audit(issues):
    return {
        "records": [
            {
                "working_order_code": "WO-1",
                "station_name": "测试站",
                "operation_unit": "测试单位",
                "order_type": "Check",
                "maintenance_type": "TwoWeek",
                "scoring_issues": [asdict(issue) for issue in issues],
            }
        ]
    }


def _mismatch_rows(issue):
    return [row for row in json.loads(issue.evidence)["comparisons"] if row["status"] == "mismatch"]


def test_pm_flow_calibration_mismatch_with_unit_passes_the_evidence_gate(monkeypatch):
    form = {field: 16.7 for field in ("Prev_S", "Prev_A", "Prev_B", "Next_S", "Next_A", "Next_B")}
    issues = _run(
        monkeypatch,
        "RF_TW_PmFlowCalibrate",
        form,
        _photo("PM10流量校准后.jpg", "RF_TW_PmFlowCalibrate"),
        {"is_flow_calibration_photo": True, "after_flow": 15.8, "unit": "L/min"},
    )

    issue = issues[0]
    assert {row["visual_unit"] for row in _mismatch_rows(issue)} == {"L/min"}
    assert fil._flow_visual_evidence_gap(asdict(issue)) is None

    final = fil.build_final_issue_list(_audit(issues), _confirmed_review(issue))
    report = build_report_input(final)

    assert [item["rule_id"] for item in report["items"]] == ["ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH"]
    assert report["report_ready"] is True
    assert final["visual_gated_items"] == []


def test_pm_flow_calibration_mismatch_without_unit_stays_gated(monkeypatch):
    """模型没读出单位：证据不足，语义复核确认了也不放行。"""

    form = {field: 16.7 for field in ("Prev_S", "Prev_A", "Prev_B", "Next_S", "Next_A", "Next_B")}
    issues = _run(
        monkeypatch,
        "RF_TW_PmFlowCalibrate",
        form,
        _photo("PM10流量校准后.jpg", "RF_TW_PmFlowCalibrate"),
        {"is_flow_calibration_photo": True, "after_flow": 15.8, "unit": ""},
    )

    issue = issues[0]
    assert {row["visual_unit"] for row in _mismatch_rows(issue)} == {""}
    assert fil._flow_visual_evidence_gap(asdict(issue)) == "weak_mismatch_evidence"

    final = fil.build_final_issue_list(_audit(issues), _confirmed_review(issue))

    assert final["items"] == []
    assert final["visual_gated_count"] == 1
    assert final["visual_gated_items"][0]["visual_gate"]["reason"] == "weak_mismatch_evidence"
    assert final["visual_gated_items"][0]["semantic_judgment"] == "confirmed_issue"


def test_pm_flow_visible_reading_uses_its_own_unit(monkeypatch):
    form = {field: 16.7 for field in ("Prev_S", "Prev_A", "Prev_B", "Next_S", "Next_A", "Next_B")}
    issues = _run(
        monkeypatch,
        "RF_TW_PmFlowCalibrate",
        form,
        _photo("PM10流量校准.jpg", "RF_TW_PmFlowCalibrate"),
        {
            "is_flow_calibration_photo": True,
            "unit": "ml/min",
            "visible_flow_values": [{"label": "FLOW", "value": 15.8, "unit": "L/min"}],
        },
    )

    assert {row["visual_unit"] for row in _mismatch_rows(issues[0])} == {"L/min"}
    assert fil._flow_visual_evidence_gap(asdict(issues[0])) is None


def test_monthly_gas_flow_mismatch_keeps_the_panel_unit(monkeypatch):
    form = {"DEVICEMODELSO2": "43i", "DISPLAYVALUESO2": 0.801, "FLOWRANGSO2": "0.35-1.5 L/min"}
    issues = _run(
        monkeypatch,
        "RF_M_GASEOUSFLOWCHECK",
        form,
        _photo("SO2显示.jpg", "RF_M_GASEOUSFLOWCHECK"),
        {
            "is_gas_flow_panel_photo": True,
            "display_values": {"SO2": 0.65},
            "display_units": {"SO2": "L/min"},
            "measured_values": {},
        },
    )

    issue = issues[0]
    assert issue.rule_id == "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH"
    assert {row["visual_unit"] for row in _mismatch_rows(issue)} == {"L/min"}
    assert fil._flow_visual_evidence_gap(asdict(issue)) is None

    final = fil.build_final_issue_list(_audit(issues), _confirmed_review(issue))

    assert [item["rule_id"] for item in final["items"]] == ["ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH"]


def test_monthly_gas_flow_unit_conversion_still_clears_the_mismatch(monkeypatch):
    """面板 801 CC/M 与表单 0.801 L/min 是同一个流量：换算后一致，不产命中。"""

    form = {"DEVICEMODELSO2": "43i", "DISPLAYVALUESO2": 0.801, "FLOWRANGSO2": "0.35-1.5 L/min"}
    issues = _run(
        monkeypatch,
        "RF_M_GASEOUSFLOWCHECK",
        form,
        _photo("SO2显示.jpg", "RF_M_GASEOUSFLOWCHECK"),
        {
            "is_gas_flow_panel_photo": True,
            "display_values": {"SO2": 801},
            "display_units": {"SO2": "CC/M"},
            "measured_values": {},
        },
    )

    assert issues == []


def test_quarterly_gas_flow_slot_reading_carries_its_unit(monkeypatch):
    form = {"DF_Valuve_85": 8500}
    issues = _run(
        monkeypatch,
        "RF_Q_GaseousFlowCheck",
        form,
        _photo("8500示值.jpg", "RF_Q_GaseousFlowCheck"),
        {
            "is_gas_flow_panel_photo": True,
            "display_values": {"85": 8.2},
            "display_units": {"85": "LPM"},
            "measured_values": {},
        },
    )

    issue = issues[0]
    rows = _mismatch_rows(issue)
    assert [(row["visual_value"], row["visual_unit"]) for row in rows] == [(8200.0, "SCCM")]
    assert fil._flow_visual_evidence_gap(asdict(issue)) is None


def test_quarterly_gas_flow_slot_reading_without_unit_stays_gated(monkeypatch):
    form = {"DF_Valuve_85": 8500}
    issues = _run(
        monkeypatch,
        "RF_Q_GaseousFlowCheck",
        form,
        _photo("8500示值.jpg", "RF_Q_GaseousFlowCheck"),
        {"is_gas_flow_panel_photo": True, "display_values": {"85": 8200}, "display_units": {}, "measured_values": {}},
    )

    assert {row["visual_unit"] for row in _mismatch_rows(issues[0])} == {""}
    assert fil._flow_visual_evidence_gap(asdict(issues[0])) == "weak_mismatch_evidence"


def _pm_flow_form(value=16.7):
    return {field: value for field in ("Prev_S", "Prev_A", "Prev_B", "Next_S", "Next_A", "Next_B")}


def test_pm_flow_hourly_flow_unit_is_converted_before_comparison(monkeypatch):
    """1006 l/h 就是 16.77 L/min：单位写法不同不是记录不一致（历史回放 …7301001）。"""

    issues = _run(
        monkeypatch,
        "RF_TW_PmFlowCalibrate",
        {"Prev_S": 16.748, "Prev_A": 16.91, "Prev_B": 16.76, "Next_S": 16.748, "Next_A": 16.91, "Next_B": 16.76},
        _photo("PM10仪器流量.jpg", "RF_TW_PmFlowCalibrate"),
        {"is_flow_calibration_photo": True, "before_flow": 1006, "unit": "l/h"},
    )

    assert issues == []


def test_pm_flow_visible_reading_in_millilitres_is_converted(monkeypatch):
    issues = _run(
        monkeypatch,
        "RF_TW_PmFlowCalibrate",
        _pm_flow_form(16.9),
        _photo("PM10流量.jpg", "RF_TW_PmFlowCalibrate"),
        {"is_flow_calibration_photo": True, "unit": "", "visible_flow_values": [{"label": "FLOW", "value": 16900, "unit": "ml/min"}]},
    )

    assert issues == []


def test_pm_flow_converted_mismatch_keeps_raw_reading_unit_and_converted_value(monkeypatch):
    issues = _run(
        monkeypatch,
        "RF_TW_PmFlowCalibrate",
        _pm_flow_form(),
        _photo("PM10流量.jpg", "RF_TW_PmFlowCalibrate"),
        {"is_flow_calibration_photo": True, "after_flow": 1200, "unit": "l/h"},
    )

    issue = issues[0]
    assert [(row["visual_value"], row["visual_unit"], row["converted_visual_value"]) for row in _mismatch_rows(issue)] == [
        (1200.0, "l/h", 20.0)
    ] * 6  # 文件名没写校准前/后：对 Prev/Next 六个字段逐个比
    assert "after_flow 图片值 1200.0 l/h（折合 20.0 L/min） / 表单 Prev_S=16.7" in issue.message
    assert fil._flow_visual_evidence_gap(asdict(issue)) is None


def test_pm_flow_unconvertible_unit_is_not_comparable_and_recorded(monkeypatch):
    """换算不了的单位（识别错的 ``N1/h``）不猜：不产生一致/不一致，只留技术诊断。

    口径来自 projects/guangdong/docs/audit-p0-field-confirmation.md：单位缺失、未知或
    不兼容时记录不可比原因，既不自动认定一致，也不作为强证据。
    """

    issues = _run(
        monkeypatch,
        "RF_TW_PmFlowCalibrate",
        _pm_flow_form(),
        _photo("PM10流量.jpg", "RF_TW_PmFlowCalibrate"),
        {"is_flow_calibration_photo": True, "after_flow": 1.006, "unit": "N1/h"},
    )

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_FLOW_VISUAL_DIAGNOSTIC"]
    evidence = json.loads(issues[0].evidence)
    assert evidence["vision_failure_type"] == "unit_incomparable"
    assert evidence["report_classification"] == "technical_diagnostic"
    assert evidence["readings"][0]["unit"] == "N1/h"


# ---- 单位维度回归：口径来自 projects/guangdong/docs/audit-p0-field-confirmation.md ----

def test_incompatible_unit_is_not_evidence():
    """识别把浓度单位读进流量读数：不可比，既不算一致，也不能当强证据。"""

    rows = rules._compare_pm_flow_reading("x", 16, "ppm", {"v": 12}, ["v"])

    assert rows == []
    assert not any(fil._flow_visual_mismatch_has_strong_evidence(row) for row in rows)


def test_monthly_flow_normalize_first():
    """650 mL/min 等于 0.650 L/min，与表单 650 L/min 差千倍；先归一单位才能发现。"""

    rows = rules._compare_monthly_flow_reading("CO", 650, "ml/min", "l/min", {"v": 650}, ["v"])

    assert rows and all(row["status"] == "mismatch" for row in rows)
    assert abs(rows[0]["difference"] - 649.35) < 1e-6
    assert rows[0]["visual_value"] == 650.0 and rows[0]["converted_visual_value"] == 0.65


def test_monthly_flow_unknown_unit_is_not_comparable():
    rows = rules._compare_monthly_flow_reading("CO", 16, "ppm", "l/min", {"v": 12}, ["v"])

    assert rows == []


def test_panel_ccm_is_normalized_as_millilitres_per_minute():
    """面板 CCM/CCM*/CCM Air 都是 cc/min；不归一会把 801 CCM 与 0.801 L/min 判成不一致。"""

    assert {rules._vision_flow_unit(unit) for unit in ("CCM", "CCM*", "CCM Air", "CC/M")} == {"ml/min"}
    rows = rules._compare_monthly_flow_reading("CO", 801, "CCM", "l/min", {"v": 0.801}, ["v"])

    assert [row["status"] for row in rows] == ["matched"]

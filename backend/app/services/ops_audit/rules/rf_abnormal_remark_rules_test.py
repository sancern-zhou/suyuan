import json
from dataclasses import asdict

import pytest

from app.services.ops_audit.issue_linking import issue_link_metadata
from app.services.ops_audit.models import Issue
from app.services.ops_audit.rules.rf_abnormal_remark_rules import check_rf_abnormal_remarks


def _base_issue(rule_id: str, table: str, field: str, message: str, evidence: dict) -> Issue:
    return Issue(
        rule_id=rule_id,
        category="结果合理性",
        severity="高",
        field=f"rf.{table}.{field}",
        message=message,
        evidence=json.dumps({"working_order_code": "WO-SPLIT", "rf_table": table, **evidence}, ensure_ascii=False),
    )


@pytest.mark.parametrize(
    ("rule_id", "table", "field", "message", "evidence", "form"),
    [
        (
            "RF_RANGE_VALUE_MISSING",
            "RF_W_GASEOUSCHECK_NOX",
            "PMTCHECKVALUE",
            "参考PMT信号检查值未填",
            {},
            {"REMARK": ""},
        ),
        (
            "RF_PM_TEMP_ERROR_OUT_OF_RANGE",
            "RF_Q_PMPRESSURE",
            "PM25CHECKTEMP3VALUE",
            "颗粒物温度误差超出±2℃",
            {
                "violations": [
                    {
                        "field": "PM25CHECKTEMP3VALUE",
                        "calibration_situation_field": "PM25CHECKTEMP4VALUE",
                        "calibration_situation": "仅作参考",
                    }
                ]
            },
            {"PM25CHECKTEMP4VALUE": "仅作参考"},
        ),
        (
            "RF_HY_ENV_HUMIDITY_BEFORE_AFTER_UNCHANGED_SUSPECT",
            "RF_HY_EnvironmentHumidity",
            "CailbPrevReadNum/CailbNextReadNum",
            "环境湿度校准前后读数完全一致",
            {"remark_candidates": {"REMARK": "已核对"}},
            {"REMARK": "已核对"},
        ),
    ],
)
def test_existing_abnormal_fact_rules_get_linked_explanation_review(
    rule_id, table, field, message, evidence, form
):
    base = _base_issue(rule_id, table, field, message, evidence)
    issues = [base]

    check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "WO-SPLIT"},
        [(table, {"WORKINGORDERCODE": "WO-SPLIT", **form})],
        issues,
    )

    companions = [issue for issue in issues if issue.rule_id == "RF_ABNORMAL_VALUE_NO_REMARK"]
    assert len(companions) == 1
    base_link = issue_link_metadata(asdict(base), working_order_code="WO-SPLIT")
    companion_link = issue_link_metadata(asdict(companions[0]), working_order_code="WO-SPLIT")
    assert base_link["issue_group_id"] == companion_link["issue_group_id"]
    assert companion_link["linked_rule_id"] == rule_id


def test_process_type_metadata_does_not_count_as_an_abnormal_remark():
    base = _base_issue(
        "RF_RANGE_OUT_OF_SPEC",
        "RF_W_GASEOUSCHECK_NOX",
        "GYCHECKVALUE",
        "高压电源超出范围",
        {"handling_record_candidates": {"GYCHECKROW": "", "PROCESSTYPE": 1.0}},
    )
    issues = [base]

    check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "WO-SPLIT"},
        [
            (
                "RF_W_GASEOUSCHECK_NOX",
                {"WORKINGORDERCODE": "WO-SPLIT", "REMARK": "", "GYCHECKROW": "", "PROCESSTYPE": 1.0},
            )
        ],
        issues,
    )

    companion = next(issue for issue in issues if issue.rule_id == "RF_ABNORMAL_VALUE_NO_REMARK")
    evidence = json.loads(companion.evidence)
    assert evidence["remark_candidates"] == {"REMARK": "", "GYCHECKROW": ""}
    assert evidence["needs_semantic_review"] is False
    assert "未填写有效备注" in companion.message


def test_pm_sample_tube_temperature_emits_fact_and_explanation_review():
    # 设备用非排除型号：BAM-1020/Met One 1020 家族无采样管温度显示，按设备
    # 排除清单跳过（见 tests/test_ops_audit_zero_yield_fixes.py）。
    issues = []
    check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "WO-PM-TEMP"},
        [
            (
                "RF_W_PMCHECK",
                {
                    "WORKINGORDERCODE": "WO-PM-TEMP",
                    "DEVICEMODEL": "TH-2000",
                    "AIRTEMPVALUE": "/",
                    "AIRTEMPISNORMAL": "否",
                    "AIRTEMPEXCEPTION": "等待配件",
                },
            )
        ],
        issues,
    )

    assert [issue.rule_id for issue in issues] == [
        "RF_PM_SAMPLE_TUBE_TEMP_ABNORMAL",
        "RF_ABNORMAL_VALUE_NO_REMARK",
    ]
    fact_evidence = json.loads(issues[0].evidence)
    assert fact_evidence["device_model"] == "TH-2000"
    companion_evidence = json.loads(issues[1].evidence)
    assert companion_evidence["reason_rule_id"] == "RF_PM_SAMPLE_TUBE_TEMP_ABNORMAL"
    assert companion_evidence["remark_candidates"]["AIRTEMPEXCEPTION"] == "等待配件"
    assert companion_evidence["abnormal_evidence"]["device_model"] == "TH-2000"


def test_sharp5030_sample_tube_temperature_above_fifty_emits_no_abnormal():
    """SHARP5030 加热上限 60℃：58/60/51℃ 不判采样管温度异常，也不连带产生备注问题。

    2026-12-21 东莞塘厦 58 / 荔湾芳村 60 / 增城派潭 51 三条在面板被人工排除，
    台账中该规则越界分支仅 SHARP5030 命中且全部被拒，属阈值失准而非业务问题。
    """
    for value in ("58", "60", "51"):
        issues = []
        check_rf_abnormal_remarks(
            {"WORKINGORDERCODE": "WO-SHARP5030-TUBE"},
            [
                (
                    "RF_W_PMCHECK",
                    {
                        "WORKINGORDERCODE": "WO-SHARP5030-TUBE",
                        "DEVICEMODEL": "SHARP5030",
                        "AIRTEMPVALUE": value,
                        "AIRTEMPISNORMAL": "正常",
                        "REMARK": "SHARP5030最高加热温度为60℃",
                    },
                )
            ],
            issues,
        )

        assert [issue.rule_id for issue in issues] == [], value


def test_sharp5030_sample_tube_temperature_above_model_ceiling_is_reported():
    """超过型号上限 60℃ 仍属真实异常，不能被型号口径放开。"""
    issues = []
    check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "WO-SHARP5030-OVER"},
        [
            (
                "RF_W_PMCHECK",
                {
                    "WORKINGORDERCODE": "WO-SHARP5030-OVER",
                    "DEVICEMODEL": "SHARP5030",
                    "AIRTEMPVALUE": "65",
                    "AIRTEMPISNORMAL": "正常",
                },
            )
        ],
        issues,
    )

    assert [issue.rule_id for issue in issues] == [
        "RF_PM_SAMPLE_TUBE_TEMP_ABNORMAL",
        "RF_ABNORMAL_VALUE_NO_REMARK",
    ]


def test_generic_model_sample_tube_temperature_above_fifty_is_still_reported():
    """通用型号口径不变：51℃ 仍判采样管温度异常。"""
    issues = []
    check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "WO-GENERIC-TUBE"},
        [
            (
                "RF_W_PMCHECK",
                {
                    "WORKINGORDERCODE": "WO-GENERIC-TUBE",
                    "DEVICEMODEL": "TH-2000",
                    "AIRTEMPVALUE": "51",
                    "AIRTEMPISNORMAL": "正常",
                },
            )
        ],
        issues,
    )

    assert [issue.rule_id for issue in issues] == [
        "RF_PM_SAMPLE_TUBE_TEMP_ABNORMAL",
        "RF_ABNORMAL_VALUE_NO_REMARK",
    ]


def test_abnormal_result_field_emits_fact_even_when_field_contains_context():
    issues = []
    check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "WO-RESULT"},
        [
            (
                "RF_W_OTHERDEVICECHECK",
                {
                    "WORKINGORDERCODE": "WO-RESULT",
                    "WEATHERDEVICEMODEL": "WS-1",
                    "WEATHERSITUATION": "气象仪故障通讯失败，已处理并返厂维修",
                },
            )
        ],
        issues,
    )

    assert [issue.rule_id for issue in issues] == [
        "RF_ABNORMAL_RESULT_FIELD",
        "RF_ABNORMAL_VALUE_NO_REMARK",
    ]
    companion_evidence = json.loads(issues[1].evidence)
    assert companion_evidence["remark_candidates"]["WEATHERSITUATION"] == "气象仪故障通讯失败，已处理并返厂维修"


def test_in_progress_repair_text_counts_as_remark_context():
    issues = []
    check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "WO-REPAIRING"},
        [
            (
                "RF_W_OTHERDEVICECHECK",
                {
                    "WORKINGORDERCODE": "WO-REPAIRING",
                    "WEATHERDEVICEMODEL": "WS-1",
                    "WEATHERSITUATION": "气象仪故障通讯失败，气象仪返厂维修中；",
                },
            )
        ],
        issues,
    )

    assert [issue.rule_id for issue in issues] == [
        "RF_ABNORMAL_RESULT_FIELD",
        "RF_ABNORMAL_VALUE_NO_REMARK",
    ]
    companion_evidence = json.loads(issues[1].evidence)
    assert (
        companion_evidence["remark_candidates"]["WEATHERSITUATION"]
        == "气象仪故障通讯失败，气象仪返厂维修中；"
    )
    assert companion_evidence["needs_semantic_review"] is True
    assert "需语义判断" in issues[1].message
    assert "未填写有效备注" not in issues[1].message

from __future__ import annotations

from app.services.ops_audit.rules.o3_value_pass_xls_rules import check_o3_value_pass_xls_values


def test_o3_value_pass_xls_unavailable_local_path_is_not_reported() -> None:
    issues = []

    check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "CH_TEST"},
        [
            (
                "RF_HY_O3VALUEPASS",
                {
                    "WORKINGORDERCODE": "CH_TEST",
                    "DEVICEDELIVERMODEL": "1.001",
                    "DELIVERFC": "-0.079",
                    "DENSITY1VALUE": "0.1",
                },
            )
        ],
        [{"FILENAME": "o3.xls", "FILEPATH": "/WebFiles/NewFiles/o3/missing.xls"}],
        [],
        issues,
    )

    assert issues == []


def test_o3_intercept_scientific_notation_is_parsed_at_face_value() -> None:
    """田心山 CH2611231795440713129：附件 F26=4.28949333422995e-05，表单 0.0（1 位小数）。

    旧解析正则不认指数，把 4.29e-05 截成 4.29，凭空放大 10 万倍判为不一致。
    数值单元格直读后按表单精度舍入应为一致。
    """

    from app.services.ops_audit.rules.o3_value_pass_xls_rules import _compare_values

    comparisons = _compare_values(
        {"DEVICEDELIVERMODEL": "0.99589", "DELIVERFC": "0.0", "DENSITY1VALUE": "-0.11"},
        {
            "DEVICEDELIVERMODEL": [{"cell": "F25", "value": 0.995888080043998}],
            "DELIVERFC": [{"cell": "F26", "value": 4.28949333422995e-05}],
            "DENSITY1VALUE": [{"cell": "F28", "value": -0.114191995600188}],
        },
    )

    intercept = next(item for item in comparisons if item["field"] == "DELIVERFC")
    assert intercept["status"] == "match", intercept
    assert intercept["xls_number"] == 4.28949333422995e-05


def test_o3_intercept_text_scientific_notation_is_parsed() -> None:
    """附件单元格以文本保存指数时也要解析出真实量级。"""

    from app.services.ops_audit.rules.o3_value_pass_xls_rules import _compare_values

    comparisons = _compare_values(
        {"DELIVERFC": "0.000", "DEVICEDELIVERMODEL": "1.000", "DENSITY1VALUE": "NA"},
        {
            "DELIVERFC": [{"cell": "F27", "value": "-1.158e-04"}],
            "DEVICEDELIVERMODEL": [{"cell": "F26", "value": "1.0005"}],
        },
    )

    intercept = next(item for item in comparisons if item["field"] == "DELIVERFC")
    assert intercept["status"] == "match", intercept
    assert abs(intercept["xls_number"] - (-1.158e-04)) < 1e-12


def test_o3_intercept_real_difference_still_reported() -> None:
    """真实差一个数量级时仍应判不一致，修复不得放得过宽。"""

    from app.services.ops_audit.rules.o3_value_pass_xls_rules import _compare_values

    comparisons = _compare_values(
        {"DELIVERFC": "-0.630", "DEVICEDELIVERMODEL": "1.038", "DENSITY1VALUE": "NA"},
        {
            "DELIVERFC": [{"cell": "F26", "value": 0.27}],
            "DEVICEDELIVERMODEL": [{"cell": "F25", "value": 1.038}],
        },
    )

    intercept = next(item for item in comparisons if item["field"] == "DELIVERFC")
    assert intercept["status"] == "mismatch", intercept

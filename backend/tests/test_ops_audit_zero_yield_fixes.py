"""2026-12-13 零产出规则优化回合的针对性测试。

对应 20261207 批次（460 单）评测复盘的三处修复：
1. PM 采样管温度按设备型号排除（BAM-1020 / Met One 1020 无采样管温度显示）。
2. 语义复核阶段 cleared 结论登记进 semantic_excluded_items（消灭"静默消失"）。
3. tape / no_device 规则的候选收敛见各自语义测试文件。
"""

import json

from app.services.ops_audit.final_issue_list import build_final_issue_list
from app.services.ops_audit.rules import rf_abnormal_remark_rules
from app.services.ops_audit.semantic import reviewer


def _pm_form(device_model: str, code: str) -> tuple[str, dict]:
    return (
        "RF_W_PMCHECK",
        {
            "WORKINGORDERCODE": code,
            "POLLUTANTTYPE": "PM10",
            "DEVICEMODEL": device_model,
            "AIRTEMPVALUE": "/",
            "AIRTEMPISNORMAL": "",
            "REMARK": "",
        },
    )


def test_tube_temp_bam1020_family_excluded():
    # BAM-1020 / Met One 1020 系列无采样管温度显示（表单字段说明实证），
    # 20261207 批次 6 条候选全部为 1020 家族、复核/人工全部排除。
    issues = []
    rf_abnormal_remark_rules.check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "WO-TUBE-1"},
        [_pm_form("BAM1020", "WO-TUBE-1")],
        issues,
    )
    assert not any(issue.rule_id == "RF_PM_SAMPLE_TUBE_TEMP_ABNORMAL" for issue in issues)

    issues = []
    rf_abnormal_remark_rules.check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "WO-TUBE-1B"},
        [_pm_form("Met one 1020", "WO-TUBE-1B")],
        issues,
    )
    assert not any(issue.rule_id == "RF_PM_SAMPLE_TUBE_TEMP_ABNORMAL" for issue in issues)


def test_tube_temp_other_devices_still_checked():
    issues = []
    rf_abnormal_remark_rules.check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "WO-TUBE-2"},
        [_pm_form("TH-2000", "WO-TUBE-2")],
        issues,
    )
    assert any(issue.rule_id == "RF_PM_SAMPLE_TUBE_TEMP_ABNORMAL" for issue in issues)


def test_cleared_semantic_remark_result_recorded_in_excluded_items():
    """semantic_remark 阶段的 cleared 结论必须落盘，不得静默消失。

    20261207 批次实证：候选 305、清单 0、排除记录 0——复核清除没有任何痕迹，
    诊断漏斗无法回答"候选去哪了"。
    """
    issue = {
        "rule_id": "RF_NO_DEVICE_WITHOUT_REMARK",
        "severity": "中",
        "assessment": "candidate_issue",
        "field": "rf.RF_W_OTHERDEVICECHECK.VISIBILITYDEVICEMODEL",
        "message": "其他设备周检存在无对应设备但说明不清",
        "evidence": json.dumps(
            {
                "working_order_code": "WO-CLEARED-1",
                "rf_table": "RF_W_OTHERDEVICECHECK",
                "violations": [
                    {
                        "label": "能见度设备",
                        "model_field": "VISIBILITYDEVICEMODEL",
                        "model_value": "/",
                        "situation_field": "VISIBILITYSITUATION",
                        "situation_value": "无能见度仪器",
                    }
                ],
            },
            ensure_ascii=False,
        ),
    }
    audit = {
        "records": [
            {
                "working_order_code": "WO-CLEARED-1",
                "station_id": "1",
                "order_type": "Check",
                "maintenance_type": "Week",
                "finish_time": "2026-12-07 10:00:00",
                "audit_level": "需语义复核",
                "attachment_count": 0,
                "workflow_steps": [],
                "rf_tables": ["RF_W_OTHERDEVICECHECK"],
                "scoring_issues": [issue],
            }
        ]
    }
    semantic_results = {
        "results": [
            {
                "review_item_id": "WO-CLEARED-1::0",
                "working_order_code": "WO-CLEARED-1",
                "judgment": "cleared",
                "can_promote_to_final_issue": False,
                "conclusion": "运行情况已能合理解释型号字段缺失或占位原因。",
                "confidence": 0.95,
                "supported_rule_ids": ["RF_NO_DEVICE_WITHOUT_REMARK"],
                "source_issue": issue,
            }
        ]
    }

    final = build_final_issue_list(audit, semantic_results)

    assert final["issue_count"] == 0
    assert final["semantic_excluded_count"] == 1
    excluded = final["semantic_excluded_items"][0]
    assert excluded["rule_id"] == "RF_NO_DEVICE_WITHOUT_REMARK"
    assert excluded["semantic_exclusion"]["assessment"] == "cleared"
    assert "合理" in excluded["semantic_exclusion"]["reason"]
    assert excluded["semantic_exclusion"]["review_item_id"] == "WO-CLEARED-1::0"


def test_promoted_results_do_not_double_record_as_excluded():
    """can_promote 的结果只进清单，不再重复登记排除项。"""
    issue = {
        "rule_id": "RF_ENV_TEMP_HUMIDITY_EMPTY",
        "severity": "中",
        "assessment": "candidate_issue",
        "field": "rf.RF_HY_ENV.C",
        "message": "RF表单温度字段未填",
        "evidence": json.dumps(
            {
                "working_order_code": "WO-PROMOTE-1",
                "rf_table": "RF_HY_ENV",
                "missing_fields": ["C"],
                "needs_semantic_review": True,
            },
            ensure_ascii=False,
        ),
    }
    audit = {
        "records": [
            {
                "working_order_code": "WO-PROMOTE-1",
                "station_id": "1",
                "order_type": "Check",
                "maintenance_type": "Week",
                "finish_time": "2026-12-07 10:00:00",
                "audit_level": "需语义复核",
                "attachment_count": 0,
                "workflow_steps": [],
                "rf_tables": ["RF_HY_ENV"],
                "scoring_issues": [issue],
            }
        ]
    }
    semantic_results = {
        "results": [
            {
                "review_item_id": "WO-PROMOTE-1::0",
                "working_order_code": "WO-PROMOTE-1",
                "judgment": "confirmed_issue",
                "can_promote_to_final_issue": True,
                "conclusion": "温度湿度均未填写，无法核实机房环境。",
                "confidence": 0.9,
                "supported_rule_ids": ["RF_ENV_TEMP_HUMIDITY_EMPTY"],
                "source_issue": issue,
            }
        ]
    }

    final = build_final_issue_list(audit, semantic_results)

    assert final["issue_count"] == 1
    assert final["semantic_excluded_count"] == 0
    assert final["items"][0]["rule_id"] == "RF_ENV_TEMP_HUMIDITY_EMPTY"

import json

from app.services.ops_audit.rules import rf_abnormal_remark_rules
from app.services.ops_audit.semantic import reviewer


def test_other_device_clear_absence_situation_does_not_emit():
    # 20261207 批次实证：98 条候选的说明全部为"无设备"类清晰表述、复核全清。
    # 说明已写明无此设备时不再产生候选（原实现从不检查说明字段）。
    issues = []
    rf_abnormal_remark_rules.check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "CH2605191779151736054"},
        [
            (
                "RF_W_OTHERDEVICECHECK",
                {
                    "VISIBILITYDEVICEMODEL": "/",
                    "VISIBILITYSITUATION": "现场无能见度仪器",
                },
            )
        ],
        issues,
    )

    assert not any(issue.rule_id == "RF_NO_DEVICE_WITHOUT_REMARK" for issue in issues)


def test_other_device_placeholder_model_with_unclear_situation_still_emits():
    # 型号是占位符"/"时，"暂无"解释不了缺型号（与语义复核器口径一致），
    # 仍产生候选交复核。
    issues = []
    rf_abnormal_remark_rules.check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "WO-NO-DEVICE-1"},
        [
            (
                "RF_W_OTHERDEVICECHECK",
                {
                    "VISIBILITYDEVICEMODEL": "/",
                    "VISIBILITYSITUATION": "暂无",
                },
            )
        ],
        issues,
    )

    matched = [issue for issue in issues if issue.rule_id == "RF_NO_DEVICE_WITHOUT_REMARK"]
    assert len(matched) == 1
    assert "VISIBILITYDEVICEMODEL" in matched[0].field


def test_other_device_fault_situation_still_emits():
    # 含故障/遗留字样的说明不是"无设备"——20261207 批次真实案例
    # "城市摄影系统故障，历史交接遗留"是真问题，必须保留候选。
    issues = []
    rf_abnormal_remark_rules.check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "WO-NO-DEVICE-2"},
        [
            (
                "RF_W_OTHERDEVICECHECK",
                {
                    "CITYCAMERADEVICEMODEL": "/",
                    "CITYCAMERASITUATION": "城市摄影系统故障，历史交接遗留",
                },
            )
        ],
        issues,
    )

    matched = [issue for issue in issues if issue.rule_id == "RF_NO_DEVICE_WITHOUT_REMARK"]
    assert len(matched) == 1


def test_other_device_rule_skips_absent_device_fields():
    issues = []
    rf_abnormal_remark_rules.check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "WO-1"},
        [
            (
                "RF_W_OTHERDEVICECHECK",
                {
                    "VISIBILITYDEVICEMODEL": "/",
                    "VISIBILITYSITUATION": "无此设备",
                },
            )
        ],
        issues,
    )

    assert not any("WEATHERDEVICEMODEL" in issue.field for issue in issues)


def test_other_device_abnormal_situation_keeps_fact_and_routes_context_to_semantic_review():
    issues = []
    rf_abnormal_remark_rules.check_rf_abnormal_remarks(
        {"WORKINGORDERCODE": "WO-WEATHER-HANDOVER"},
        [
            (
                "RF_W_OTHERDEVICECHECK",
                {
                    "WEATHERSITUATION": "风速风向通讯失败，交接遗留问题",
                },
            )
        ],
        issues,
    )

    assert any(issue.rule_id == "RF_ABNORMAL_RESULT_FIELD" for issue in issues)
    companion = next(issue for issue in issues if issue.rule_id == "RF_ABNORMAL_VALUE_NO_REMARK")
    evidence = json.loads(companion.evidence)
    assert evidence["reason_rule_id"] == "RF_ABNORMAL_RESULT_FIELD"
    assert evidence["remark_candidates"]["WEATHERSITUATION"] == "风速风向通讯失败，交接遗留问题"


def test_no_device_semantic_batch_clears_equivalent_explanation(monkeypatch):
    monkeypatch.setattr(
        reviewer,
        "_call_semantic_llm_json",
        lambda *args, **kwargs: {
            "results": [
                {
                    "item_id": "WO-2::0",
                    "is_explained": True,
                    "reason": "运行情况已说明现场无能见度仪器，等价于无对应设备。",
                    "confidence": 0.92,
                }
            ]
        },
    )

    audit = _audit_with_no_device_issue("WO-2", "现场无能见度仪器")
    results = reviewer.build_semantic_review_results(audit, {"orders": [], "details": [], "rf_forms": {}})

    assert results["results"][0]["judgment"] == "cleared"
    assert results["results"][0]["can_promote_to_final_issue"] is False


def test_no_device_semantic_batch_clears_abbreviated_visibility_absence(monkeypatch):
    # 2026-11-20 鹤山双桥：能见度设备型号 "/"，运行情况 "无能见度"。在"能见度设备
    # 运行情况"字段语境下即"无能见度设备"，与只写"无"等价；不因模型单次判断改判。
    monkeypatch.setattr(
        reviewer,
        "_call_semantic_llm_json",
        lambda *args, **kwargs: {
            "results": [
                {
                    "item_id": "WO-4::0",
                    "is_explained": False,
                    "reason": "模拟模型误判：只描述状态。",
                    "problem_description": "能见度设备型号为/，运行情况为无能见度，未说明原因。",
                    "confidence": 0.95,
                }
            ]
        },
    )

    audit = _audit_with_no_device_issue("WO-4", "无能见度")
    results = reviewer.build_semantic_review_results(audit, {"orders": [], "details": [], "rf_forms": {}})

    assert results["results"][0]["judgment"] == "cleared"
    assert results["results"][0]["can_promote_to_final_issue"] is False


def test_no_device_semantic_batch_clears_wu_with_zanwu(monkeypatch):
    # 2026-11-30 海大/东山子站/东南子站：型号"无"、运行情况"暂无"；源库 base_device
    # 确认站点无气象/能见度/城市摄像设备，按无对应设备处理，不因模型单次判断改判。
    monkeypatch.setattr(
        reviewer,
        "_call_semantic_llm_json",
        lambda *args, **kwargs: {
            "results": [
                {
                    "item_id": "WO-5::0",
                    "is_explained": False,
                    "reason": "模拟模型误判：暂无语义模糊。",
                    "problem_description": "能见度设备型号为无，运行情况为暂无，未说明原因。",
                    "confidence": 0.86,
                }
            ]
        },
    )

    audit = _audit_with_no_device_issue("WO-5", "暂无", model="无")
    results = reviewer.build_semantic_review_results(audit, {"orders": [], "details": [], "rf_forms": {}})

    assert results["results"][0]["judgment"] == "cleared"
    assert results["results"][0]["can_promote_to_final_issue"] is False


def test_no_device_semantic_batch_keeps_placeholder_model_with_zanwu(monkeypatch):
    # 型号仍为占位值 "/" 时，"暂无"本身不足以解释占位原因，仍按模型判断确认。
    monkeypatch.setattr(
        reviewer,
        "_call_semantic_llm_json",
        lambda *args, **kwargs: {
            "results": [
                {
                    "item_id": "WO-6::0",
                    "is_explained": False,
                    "reason": "运行情况只有低信息占位内容。",
                    "confidence": 0.9,
                }
            ]
        },
    )

    audit = _audit_with_no_device_issue("WO-6", "暂无", model="/")
    results = reviewer.build_semantic_review_results(audit, {"orders": [], "details": [], "rf_forms": {}})

    assert results["results"][0]["judgment"] == "confirmed_issue"
    assert results["results"][0]["can_promote_to_final_issue"] is True


def test_no_device_semantic_batch_confirms_low_information_text(monkeypatch):
    monkeypatch.setattr(
        reviewer,
        "_call_semantic_llm_json",
        lambda *args, **kwargs: {
            "results": [
                {
                    "item_id": "WO-3::0",
                    "is_explained": False,
                    "reason": "运行情况只有低信息占位内容。",
                    "confidence": 0.9,
                }
            ]
        },
    )

    audit = _audit_with_no_device_issue("WO-3", "/")
    results = reviewer.build_semantic_review_results(audit, {"orders": [], "details": [], "rf_forms": {}})

    assert results["results"][0]["judgment"] == "confirmed_issue"
    assert results["results"][0]["can_promote_to_final_issue"] is True
    assert results["results"][0]["supported_rule_ids"] == ["RF_NO_DEVICE_WITHOUT_REMARK"]


def _audit_with_no_device_issue(code: str, situation: str, model: str = "/") -> dict:
    evidence = {
        "working_order_code": code,
        "rf_table": "RF_W_OTHERDEVICECHECK",
        "violations": [
            {
                "label": "能见度设备",
                "model_field": "VISIBILITYDEVICEMODEL",
                "model_value": model,
                "situation_field": "VISIBILITYSITUATION",
                "situation_value": situation,
            }
        ],
    }
    issue = {
        "rule_id": "RF_NO_DEVICE_WITHOUT_REMARK",
        "severity": "中",
        "assessment": "candidate_issue",
        "field": "rf.RF_W_OTHERDEVICECHECK.VISIBILITYDEVICEMODEL",
        "message": "其他设备周检存在无对应设备但说明不清",
        "evidence": __import__("json").dumps(evidence, ensure_ascii=False),
    }
    return {
        "records": [
            {
                "working_order_code": code,
                "station_id": "1",
                "order_type": "Check",
                "maintenance_type": "Week",
                "finish_time": "2026-05-27 10:00:00",
                "audit_level": "需语义复核",
                "score": 80,
                "attachment_count": 0,
                "workflow_steps": [],
                "rf_tables": ["RF_W_OTHERDEVICECHECK"],
                "scoring_issues": [issue],
            }
        ]
    }

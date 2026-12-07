"""Attachment image-recognition findings must pass LLM semantic review."""

import json

from app.services.ops_audit.final_issue_list import build_final_issue_list
from app.services.ops_audit.semantic import reviewer


RULE_ID = "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH"


def _issue() -> dict:
    return {
        "rule_id": RULE_ID,
        "category": "附件读数一致性",
        "severity": "高",
        "field": (
            "attachment.vision.ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH."
            "RF_Q_GaseousFlowCheck"
        ),
        "message": (
            "气体流量检查照片仪器显示值与表单填写值不一致: "
            "SO2显示流量 图片值 654.2 / 表单 DISPLAYVALUESO2=650"
        ),
        "evidence": json.dumps(
            {
                "working_order_code": "WO-ATTACHMENT",
                "rf_table": "RF_Q_GaseousFlowCheck",
                "filename": "SO2流量.jpg",
                "source": "/WebFiles/NewFiles/2026/11/27/Check/RF_Q_GaseousFlowCheck/x.jpg",
                "types": ["photo"],
                "vision_status": "success",
                "vision_confidence": 0.92,
                "vision_reason": "识别到仪器面板 SO2 流量读数",
                "comparisons": [
                    {
                        "status": "mismatch",
                        "field": "DISPLAYVALUESO2",
                        "label": "SO2显示流量",
                        "visual_value": "654.2",
                        "visual_unit": "ml/min",
                        "form_value": "650",
                        "form_unit": "ml/min",
                    }
                ],
                "needs_visual_review": True,
            },
            ensure_ascii=False,
        ),
    }


def _audit() -> dict:
    return {
        "records": [
            {
                "working_order_code": "WO-ATTACHMENT",
                "station_id": "ST-1",
                "station_name": "测试站",
                "order_type": "Check",
                "maintenance_type": "Month",
                "finish_time": "2026-11-27 18:00:00",
                "audit_level": "有问题",
                "workflow_steps": ["CheckOrder"],
                "rf_tables": ["RF_Q_GaseousFlowCheck"],
                "attachment_count": 1,
                "scoring_issues": [_issue()],
            }
        ]
    }


def _review_task(audit: dict) -> dict:
    tasks = reviewer.build_semantic_review_tasks(audit)["tasks"]
    assert len(tasks) == 1
    return tasks[0]


def _fake_llm(verdict: str, confidence: float):
    def fake_call(_prompt, text, *, context=None):
        payload = json.loads(text)
        item = payload["items"][0]
        assert item["review_item_id"]
        assert item["rule_id"] == RULE_ID
        assert item["attachment"]["filename"] == "SO2流量.jpg"
        return {
            "results": [
                {
                    "review_item_id": item["review_item_id"],
                    "working_order_code": item["working_order_code"],
                    "rule_id": item["rule_id"],
                    "verdict": verdict,
                    "reason": "照片读数与表单值差异明确" if verdict == "confirmed" else "读数值一致",
                    "confidence": confidence,
                }
            ]
        }

    return fake_call


def _review(audit: dict, monkeypatch, verdict: str, confidence: float) -> tuple[dict, dict]:
    task = _review_task(audit)
    monkeypatch.setattr(reviewer, "_call_semantic_llm_json", _fake_llm(verdict, confidence))
    results = reviewer._review_attachment_issue_tasks_batch(
        [task],
        {"WO-ATTACHMENT": audit["records"][0]},
        {"WO-ATTACHMENT": {"ORDERTITLE": "任务检查单"}},
        {},
        {},
    )
    return task, results[task["review_item_id"]]


def test_attachment_issue_review_task_is_per_rule_and_keeps_source_evidence():
    audit = _audit()

    task = _review_task(audit)

    assert task["review_kind"] == "attachment_issue_semantic"
    assert task["semantic_focus"] == [RULE_ID]
    assert task["source_issue"]["rule_id"] == RULE_ID
    assert task["review_item_id"].startswith("WO-ATTACHMENT::")


def test_confirmed_attachment_issue_is_promoted_with_semantic_stage(monkeypatch):
    audit = _audit()

    task, result = _review(audit, monkeypatch, "confirmed", 0.9)

    assert result["judgment"] == "confirmed_issue"
    assert result["supported_rule_ids"] == [RULE_ID]
    assert result["can_promote_to_final_issue"] is True
    final = build_final_issue_list(audit, {"results": [result]})
    assert final["issue_count"] == 1
    item = final["items"][0]
    assert item["rule_id"] == RULE_ID
    assert item["review_stage"] == "attachment_semantic_review"
    assert item["semantic_conclusion"]
    assert item["confidence"] == 0.9


def test_cleared_attachment_issue_is_removed_from_final_list(monkeypatch):
    audit = _audit()

    _task, result = _review(audit, monkeypatch, "cleared", 0.9)

    assert result["judgment"] == "cleared"
    assert result["supported_rule_ids"] == []
    assert result["can_promote_to_final_issue"] is False
    final = build_final_issue_list(audit, {"results": [result]})
    assert final["issue_count"] == 0


def test_uncertain_attachment_issue_goes_to_pending_semantic_reviews(monkeypatch):
    audit = _audit()

    task, result = _review(audit, monkeypatch, "uncertain", 0.6)

    assert result["judgment"] == "needs_followup"
    assert result["supported_rule_ids"] == []
    final = build_final_issue_list(audit, {"results": [result]})
    assert final["issue_count"] == 0
    assert final["pending_semantic_reviews"][0]["review_item_id"] == task["review_item_id"]


def test_attachment_rule_without_review_is_not_in_final_list():
    audit = _audit()

    final = build_final_issue_list(audit)

    assert final["issue_count"] == 0


def test_multiple_attachment_rules_per_order_are_reviewed_independently(monkeypatch):
    second_rule = "ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH"
    second_issue = {
        "rule_id": second_rule,
        "category": "附件读数一致性",
        "severity": "高",
        "field": f"attachment.vision.{second_rule}.RF_Q_PM10RUNSTATUSCHECK",
        "message": "颗粒物校准膜照片读数与表单值不一致: PM10 图片值 39.9 / 表单 40.0",
        "evidence": json.dumps(
            {
                "working_order_code": "WO-ATTACHMENT",
                "rf_table": "RF_Q_PM10RUNSTATUSCHECK",
                "filename": "PM10校准膜.jpg",
                "source": "/WebFiles/NewFiles/x-pm10.jpg",
                "types": ["photo"],
                "vision_status": "success",
                "vision_confidence": 0.93,
                "comparisons": [
                    {
                        "status": "mismatch",
                        "field": "PM10CHECKTEMP1VALUE",
                        "label": "PM10校准膜原始值",
                        "visual_value": "39.9",
                        "visual_unit": "ug/m3",
                        "form_value": "40.0",
                        "form_unit": "ug/m3",
                    }
                ],
                "needs_visual_review": True,
            },
            ensure_ascii=False,
        ),
    }
    audit = _audit()
    audit["records"][0]["scoring_issues"].append(second_issue)
    tasks = reviewer.build_semantic_review_tasks(audit)["tasks"]
    assert len(tasks) == 2
    assert {task["semantic_focus"][0] for task in tasks} == {RULE_ID, second_rule}

    def fake_call(_prompt, text, *, context=None):
        payload = json.loads(text)
        return {
            "results": [
                {
                    "review_item_id": item["review_item_id"],
                    "working_order_code": item["working_order_code"],
                    "rule_id": item["rule_id"],
                    "verdict": "confirmed" if item["rule_id"] == second_rule else "cleared",
                    "reason": "证据明确" if item["rule_id"] == second_rule else "读数一致",
                    "confidence": 0.9,
                }
                for item in payload["items"]
            ]
        }

    monkeypatch.setattr(reviewer, "_call_semantic_llm_json", fake_call)
    semantic = reviewer.build_semantic_review_results(
        audit, {"orders": [], "details": [], "rf_forms": {}}
    )

    assert semantic["result_count"] == 2
    assert sorted(result["judgment"] for result in semantic["results"]) == [
        "cleared",
        "confirmed_issue",
    ]
    final = build_final_issue_list(audit, semantic)
    assert final["issue_count"] == 1
    assert final["items"][0]["rule_id"] == second_rule
    assert final["items"][0]["review_stage"] == "attachment_semantic_review"


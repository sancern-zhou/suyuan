import json

from app.services.ops_audit.final_issue_list import build_final_issue_list


def test_final_issue_list_exposes_multipoint_watermark_evidence_fields():
    evidence = {
        "rf_table": "RF_Q_GASEOUSMULTIPOINT_O3",
        "pollutant_type": "O3",
        "report_classification": "视觉证据待人工复核",
        "needs_manual_review": True,
        "attachment_filename": "O3多点曲线.jpg",
        "attachment_local_path": "/abs/evidence/CH1/O3/O3多点曲线.jpg",
        "attachment_original_path": "/WebFiles/NewFiles/2026/5/14/curve.jpg",
        "attachment_url": "http://example.test/curve.jpg",
        "watermark_date": "2026-12-08",
        "reference_dates": ["2026-12-10"],
        "form_concentrations": [90, 160, 240, 320, 410],
        "concentration_unit": "ppb",
    }
    issue = {
        "rule_id": "ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW",
        "category": "附件时间一致性",
        "severity": "中",
        "field": "attachment.multipoint.o3.watermark_date",
        "message": "多点校准曲线照片水印日期2026-12-08与RF表单检查日期2026-12-10不一致，需人工核验",
        "evidence": json.dumps(evidence, ensure_ascii=False),
    }
    audit = {
        "records": [
            {
                "working_order_code": "CH1",
                "station_id": "1001",
                "station_name": "测试站",
                "operation_unit": "测试单位",
                "order_type": "Check",
                "maintenance_type": "Quarter",
                "scoring_issues": [issue],
            }
        ]
    }

    result = build_final_issue_list(audit, {})

    item = result["items"][0]
    assert item["needs_manual_review"] is True
    assert item["attachment_filename"] == "O3多点曲线.jpg"
    assert item["attachment_local_path"] == "/abs/evidence/CH1/O3/O3多点曲线.jpg"
    assert item["attachment_original_path"] == "/WebFiles/NewFiles/2026/5/14/curve.jpg"
    assert item["attachment_url"] == "http://example.test/curve.jpg"
    assert item["form_concentrations"] == [90, 160, 240, 320, 410]


def test_final_issue_list_passes_multipoint_curve_attachments_through():
    """曲线原图不依赖识别命中：清单原样透传审计层归档的图片，供报告章节消费。"""

    curve_attachments = [
        {
            "working_order_code": "CH1",
            "station_name": "测试站",
            "operation_unit": "测试单位",
            "rf_form_name": "多点校准记录（O3）",
            "pollutant_type": "O3",
            "filename": "O3多点曲线.jpg",
            "status": "success",
            "local_path": "/abs/evidence/CH1/O3/O3多点曲线.jpg",
        }
    ]
    audit = {"records": [], "curve_attachments": curve_attachments}

    result = build_final_issue_list(audit, {})

    assert result["issue_count"] == 0
    assert result["curve_attachments"] == curve_attachments

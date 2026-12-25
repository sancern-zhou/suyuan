from __future__ import annotations

import json
from pathlib import Path

from app.services.ops_audit import rule_engine
from app.services.ops_audit.final_issue_list import build_final_issue_list
from app.services.ops_audit.report_writer import write_report
from app.services.ops_audit.review_artifacts import _display_evidence
from app.services.ops_audit.rule_engine import run_rule_engine
from app.services.ops_audit.visual_evidence import archive_visual_evidence


def _visual_issue(rule_id: str, evidence: dict) -> dict:
    return {
        "rule_id": rule_id,
        "category": "附件质量问题",
        "field": f"attachment.vision.{rule_id}",
        "message": "视觉证据待复核",
        "evidence": json.dumps(evidence, ensure_ascii=False),
    }


def test_archive_visual_evidence_keeps_all_images_and_reuses_duplicate_source(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    photos = []
    for index in range(4):
        photo = source_dir / f"curve-{index}.jpg"
        photo.write_bytes(f"image-{index}".encode())
        photos.append(photo)

    audit = {
        "records": [
            {
                "working_order_code": "WO-1",
                "scoring_issues": [
                    _visual_issue(
                        "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH",
                        {"source": str(photos[0]), "needs_visual_review": True},
                    ),
                    _visual_issue(
                        "ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW",
                        {
                            "needs_manual_review": True,
                            "reviewed_images": [
                                {
                                    "attachment_filename": photo.name,
                                    "attachment_local_path": str(photo),
                                }
                                for photo in photos
                            ],
                        },
                    ),
                ],
            }
        ]
    }

    result = archive_visual_evidence(audit, tmp_path / "output")

    assert result["success_count"] == 5
    assert result["unique_file_count"] == 4
    assert Path(result["manifest_path"]).is_file()
    issues = audit["records"][0]["scoring_issues"]
    assert len(json.loads(issues[0]["evidence"])["evidence_images"]) == 1
    assert len(json.loads(issues[1]["evidence"])["evidence_images"]) == 4
    assert all(
        Path(item["local_path"]).is_file()
        for item in result["items"]
        if item["status"] == "success"
    )


def test_archive_visual_evidence_resolves_webfiles_from_attachment_root(
    tmp_path: Path, monkeypatch
) -> None:
    attachment = tmp_path / "attachments" / "WebFiles" / "photo.jpg"
    attachment.parent.mkdir(parents=True)
    attachment.write_bytes(b"root-image")
    monkeypatch.setenv("OPS_ATTACHMENT_ROOT", str(tmp_path / "attachments"))
    audit = {
        "records": [
            {
                "working_order_code": "WO-ROOT",
                "scoring_issues": [
                    _visual_issue(
                        "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH",
                        {"source": "/WebFiles/photo.jpg", "needs_visual_review": True},
                    )
                ],
            }
        ]
    }

    result = archive_visual_evidence(audit, tmp_path / "output")

    assert result["success_count"] == 1
    assert Path(result["items"][0]["local_path"]).read_bytes() == b"root-image"


def test_archive_visual_evidence_downloads_remote_source(tmp_path: Path, monkeypatch) -> None:
    class Response:
        content = b"remote-image"

        def raise_for_status(self) -> None:
            return None

    monkeypatch.setenv("OPS_ATTACHMENT_BASE_URL", "https://attachments.example")
    monkeypatch.setattr(
        "app.services.ops_audit.visual_evidence.guarded_get",
        lambda url, timeout: Response(),
    )
    audit = {
        "records": [
            {
                "working_order_code": "WO-REMOTE",
                "scoring_issues": [
                    _visual_issue(
                        "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH",
                        {"source": "/WebFiles/remote.jpg", "needs_visual_review": True},
                    )
                ],
            }
        ]
    }

    result = archive_visual_evidence(audit, tmp_path / "output")

    assert result["success_count"] == 1
    assert Path(result["items"][0]["local_path"]).read_bytes() == b"remote-image"


def test_archive_visual_evidence_records_failure_without_aborting(tmp_path: Path) -> None:
    audit = {
        "records": [
            {
                "working_order_code": "WO-MISSING",
                "scoring_issues": [
                    _visual_issue(
                        "ATTACHMENT_FLOW_VISUAL_ERROR",
                        {"source": "/missing/photo.jpg"},
                    )
                ],
            }
        ]
    }

    result = archive_visual_evidence(audit, tmp_path / "output")

    assert result["failed_count"] == 1
    evidence = json.loads(audit["records"][0]["scoring_issues"][0]["evidence"])
    assert evidence["evidence_images"][0]["status"] == "failed"
    assert evidence["evidence_images"][0]["error"]


def test_archive_visual_evidence_deduplicates_same_source_within_one_issue(
    tmp_path: Path,
) -> None:
    photo = tmp_path / "curve.jpg"
    photo.write_bytes(b"curve")
    issue = _visual_issue(
        "ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW",
        {
            "attachment_local_path": str(photo),
            "needs_manual_review": True,
            "reviewed_images": [
                {
                    "attachment_filename": photo.name,
                    "attachment_local_path": str(photo),
                }
            ],
        },
    )
    audit = {
        "records": [
            {"working_order_code": "WO-DUP", "scoring_issues": [issue]}
        ]
    }

    archive_visual_evidence(audit, tmp_path / "output")

    evidence = json.loads(issue["evidence"])
    assert len(evidence["evidence_images"]) == 1


def _confirmed_attachment_semantic(issue: dict, code: str = "WO-1") -> dict:
    """Build the minimal LLM-review result required to promote an image finding."""

    return {
        "results": [
            {
                "working_order_code": code,
                "judgment": "confirmed_issue",
                "supported_rule_ids": [issue["rule_id"]],
                "can_promote_to_final_issue": True,
                "confidence": 0.92,
                "conclusion": "语义复核确认附件图片识别问题成立。",
                "source_issue": issue,
                "evidence_summary": {"sample_issues": [issue]},
            }
        ]
    }


def test_final_issue_list_exposes_archived_visual_evidence() -> None:
    evidence_images = [
        {
            "source": "/WebFiles/photo.jpg",
            "filename": "photo.jpg",
            "status": "success",
            "local_path": "/audit/visual_evidence/WO-1/RULE/photo.jpg",
            "relative_path": "visual_evidence/WO-1/RULE/photo.jpg",
        }
    ]
    evidence = {
        "working_order_code": "WO-1",
        "rf_table": "RF_TW_PmFlowCalibrate",
        "vision_confidence": 0.95,
        "comparisons": [
            {
                "field": "Prev_S",
                "visual_value": 15.8,
                "visual_unit": "L/min",
                "form_value": 16.7,
                "status": "mismatch",
            }
        ],
        "evidence_images": evidence_images,
    }
    audit = {
        "records": [
            {
                "working_order_code": "WO-1",
                "scoring_issues": [
                    _visual_issue(
                        "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH",
                        evidence,
                    )
                ],
            }
        ]
    }

    result = build_final_issue_list(
        audit, _confirmed_attachment_semantic(audit["records"][0]["scoring_issues"][0])
    )

    assert result["items"][0]["evidence_images"] == evidence_images


def test_rule_engine_persists_and_returns_visual_evidence_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    photo = tmp_path / "source.jpg"
    photo.write_bytes(b"visual")
    issue = _visual_issue(
        "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH",
        {
            "source": str(photo),
            "needs_visual_review": True,
            "vision_confidence": 0.95,
            "comparisons": [
                {
                    "field": "Prev_S",
                    "visual_value": 15.8,
                    "visual_unit": "L/min",
                    "form_value": 16.7,
                    "status": "mismatch",
                }
            ],
        },
    )
    audit = {
        "audit_info": {"generated_at": "2026-07-14", "order_count": 1},
        "summary": {},
        "records": [
            {
                "working_order_code": "WO-ENGINE",
                "scoring_issues": [issue],
                "deterministic_issues": [issue],
            }
        ],
    }
    monkeypatch.setattr(rule_engine, "audit_dataset", lambda *args, **kwargs: audit)
    monkeypatch.setattr(rule_engine, "build_semantic_candidates", lambda value: {"candidate_count": 0})
    monkeypatch.setattr(rule_engine, "build_semantic_review_tasks", lambda value: {"task_count": 0})
    monkeypatch.setattr(
        rule_engine,
        "build_semantic_review_results",
        lambda current_audit, dataset: {"result_count": 0, "results": []},
    )

    result = run_rule_engine({}, output_dir=tmp_path / "output", persist_outputs=True)

    assert Path(result["visual_evidence_manifest_path"]).is_file()
    assert result["visual_evidence_success_count"] == 1
    persisted = json.loads(Path(result["audit_result_path"]).read_text(encoding="utf-8"))
    persisted_evidence = json.loads(
        persisted["records"][0]["scoring_issues"][0]["evidence"]
    )
    assert Path(persisted_evidence["evidence_images"][0]["local_path"]).is_file()


def _report_audit(scoring_issues: list[dict] | None = None) -> dict:
    return {
        "audit_info": {
            "generated_at": "2026-07-14 12:00:00",
            "rule_stage": "deterministic_and_candidate_classification",
            "order_count": 1,
        },
        "summary": {},
        "records": [
            {
                "working_order_code": "WO-REPORT",
                "operation_unit": "测试运维单位",
                "station_name": "测试站点",
                "create_time": "2026-07-14 08:00:00",
                "scoring_issues": scoring_issues or [],
            }
        ],
    }


def test_report_embeds_all_confirmed_visual_images(tmp_path: Path) -> None:
    evidence_dir = tmp_path / "visual_evidence" / "WO-REPORT" / "RULE"
    evidence_dir.mkdir(parents=True)
    images = []
    for index in range(4):
        image = evidence_dir / f"photo-{index}.jpg"
        image.write_bytes(f"photo-{index}".encode())
        images.append(
            {
                "source": f"/WebFiles/photo-{index}.jpg",
                "filename": image.name,
                "status": "success",
                "local_path": str(image),
                "relative_path": str(image.relative_to(tmp_path)),
            }
        )
    final_issue_list = {
        "items": [
            {
                "working_order_code": "WO-REPORT",
                "operation_unit": "测试运维单位",
                "station_name": "测试站点",
                "rf_form_name": "颗粒物流量校准记录表（两周）",
                "rule_id": "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH",
                "field": "attachment.vision.flow",
                "message": "照片读数与表单不一致",
                "evidence_images": images,
            }
        ]
    }
    report_path = tmp_path / "report.md"

    write_report(
        _report_audit(),
        report_path,
        final_issue_list=final_issue_list,
    )

    text = report_path.read_text(encoding="utf-8")
    assert text.count("![视觉证据：") == 4
    assert "visual_evidence/WO-REPORT/RULE/photo-0.jpg" in text
    assert "visual_evidence/WO-REPORT/RULE/photo-3.jpg" in text


def test_report_display_evidence_exposes_relative_image_markdown() -> None:
    display = _display_evidence({
        "message": "曲线待人工复核",
        "evidence_images": [
            {
                "status": "success",
                "filename": "curve.jpg",
                "relative_path": "visual_evidence/WO-1/RULE/curve.jpg",
                "local_path": "/srv/private/curve.jpg",
            }
        ],
    })

    image = next(item for item in display if item.get("type") == "image")
    assert image["path"] == "visual_evidence/WO-1/RULE/curve.jpg"
    assert image["markdown"] == "![视觉证据：curve.jpg](visual_evidence/WO-1/RULE/curve.jpg)"
    assert "/srv/private" not in image["markdown"]


def test_report_separates_pending_visual_reviews_and_reports_image_failure(
    tmp_path: Path,
) -> None:
    image = tmp_path / "visual_evidence" / "WO-REPORT" / "CURVE" / "curve.jpg"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"curve")
    pending_issue = _visual_issue(
        "ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW",
        {
            "report_classification": "疑似问题待人工复核",
            "needs_manual_review": True,
            "evidence_images": [
                {
                    "source": "/WebFiles/curve.jpg",
                    "filename": "curve.jpg",
                    "status": "success",
                    "local_path": str(image),
                    "relative_path": str(image.relative_to(tmp_path)),
                }
            ],
        },
    )
    insufficient_issue = _visual_issue(
        "ATTACHMENT_FLOW_VISUAL_ERROR",
        {
            "report_classification": "资料不足待人工复核",
            "evidence_images": [
                {
                    "source": "/WebFiles/missing.jpg",
                    "filename": "missing.jpg",
                    "status": "failed",
                    "error": "附件服务不可用",
                }
            ],
        },
    )
    report_path = tmp_path / "report.md"

    write_report(
        _report_audit([pending_issue, insufficient_issue]),
        report_path,
        final_issue_list={"items": []},
    )

    text = report_path.read_text(encoding="utf-8")
    assert "## 视觉待人工复核" in text
    assert "疑似问题待人工复核" in text
    assert "资料不足待人工复核" in text
    assert "visual_evidence/WO-REPORT/CURVE/curve.jpg" in text
    assert "证据图片获取失败：附件服务不可用" in text


def test_visual_evidence_pipeline_archives_all_and_reports_all(
    tmp_path: Path, monkeypatch
) -> None:
    sources = []
    for index in range(4):
        source = tmp_path / f"curve-{index}.jpg"
        source.write_bytes(f"curve-{index}".encode())
        sources.append(source)
    issue = _visual_issue(
        "ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW",
        {
            "report_classification": "疑似问题待人工复核",
            "needs_manual_review": True,
            "reviewed_images": [
                {
                    "attachment_filename": source.name,
                    "attachment_local_path": str(source),
                }
                for source in sources
            ],
        },
    )
    audit = {
        "audit_info": {
            "generated_at": "2026-07-14 12:00:00",
            "rule_stage": "deterministic_and_candidate_classification",
            "order_count": 1,
        },
        "summary": {},
        "records": [
            {
                "working_order_code": "WO-E2E",
                "operation_unit": "测试运维单位",
                "station_name": "测试站点",
                "create_time": "2026-07-14 08:00:00",
                "scoring_issues": [issue],
                "deterministic_issues": [issue],
            }
        ],
    }
    monkeypatch.setattr(rule_engine, "audit_dataset", lambda *args, **kwargs: audit)
    monkeypatch.setattr(rule_engine, "build_semantic_candidates", lambda value: {"candidate_count": 0})
    monkeypatch.setattr(rule_engine, "build_semantic_review_tasks", lambda value: {"task_count": 0})
    monkeypatch.setattr(
        rule_engine,
        "build_semantic_review_results",
        lambda current_audit, dataset: {"result_count": 0, "results": []},
    )
    output_dir = tmp_path / "audit-output"

    result = run_rule_engine({}, output_dir=output_dir, persist_outputs=True)
    persisted_audit = json.loads(
        Path(result["audit_result_path"]).read_text(encoding="utf-8")
    )
    final_issue_list = json.loads(
        Path(result["final_issue_list_path"]).read_text(encoding="utf-8")
    )
    report_path = output_dir / "report.md"
    write_report(persisted_audit, report_path, final_issue_list=final_issue_list)

    manifest = json.loads(
        Path(result["visual_evidence_manifest_path"]).read_text(encoding="utf-8")
    )
    text = report_path.read_text(encoding="utf-8")
    assert manifest["unique_file_count"] == 4
    assert all(Path(item["local_path"]).is_file() for item in manifest["items"])
    assert len(final_issue_list["items"][0]["evidence_images"]) == 4
    assert text.count("![视觉证据：") == 4


def test_report_renders_multipoint_curve_images_for_manual_review(tmp_path: Path) -> None:
    """会议口径：曲线不做识别，原图直接进报告供人工确认，且不给任何自动结论。"""

    image = tmp_path / "visual_evidence" / "CH1" / "O3" / "O3多点曲线.jpg"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"curve")
    final = {
        "items": [],
        "curve_attachments": [
            {
                "working_order_code": "CH1",
                "station_name": "英德城南",
                "operation_unit": "测试运维单位",
                "rf_form_name": "多点校准记录（O3）",
                "pollutant_type": "O3",
                "filename": "O3多点曲线.jpg",
                "status": "success",
                "local_path": str(image),
            }
        ],
    }
    report_path = tmp_path / "report.md"

    write_report(_report_audit([]), report_path, final_issue_list=final)

    text = report_path.read_text(encoding="utf-8")
    assert "## 多点校准曲线原图（供人工确认）" in text
    assert "### 测试运维单位" in text
    assert "英德城南、CH1、多点校准记录（O3）、O3曲线" in text
    assert "校准参考日期为未提供" in text
    assert "五个梯度、站点名称及水印日期" in text
    assert "![视觉证据：O3多点曲线.jpg](visual_evidence/CH1/O3/O3多点曲线.jpg)" in text
    assert "未做曲线梯度识别" in text
    assert "疑似" not in text


def test_report_skips_curve_section_without_curve_images(tmp_path: Path) -> None:
    report_path = tmp_path / "report.md"

    write_report(_report_audit([]), report_path, final_issue_list={"items": [], "curve_attachments": []})

    assert "多点校准曲线原图" not in report_path.read_text(encoding="utf-8")


def test_report_input_passes_curve_attachments_with_count() -> None:
    from app.services.ops_audit.review_artifacts import build_report_input

    curve_attachments = [
        {"working_order_code": "CH1", "filename": "O3多点曲线.jpg", "status": "success", "local_path": "/abs/a.jpg"},
        {"working_order_code": "CH2", "filename": "CO多点曲线.jpg", "status": "failed", "error": "附件服务不可用"},
    ]
    report = build_report_input({"items": [], "curve_attachments": curve_attachments})

    assert report["curve_attachments"] == curve_attachments
    assert report["summary"]["curve_attachment_count"] == 1


def test_all_failed_curves_are_disclosed_without_empty_section(tmp_path):
    path = tmp_path / "report.md"
    final = {"items": [], "curve_attachments": [{"status": "failed"}]}
    write_report(_report_audit([]), path, final_issue_list=final)
    text = path.read_text(encoding="utf-8")
    assert "归档失败 1 张" in text
    assert "## 多点校准曲线原图" not in text

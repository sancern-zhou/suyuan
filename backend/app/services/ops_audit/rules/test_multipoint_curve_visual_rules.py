import json

from app.services.ops_audit.rules import multipoint_curve_visual_rules as rules
from app.services import ops_work_order_audit_engine as audit_engine
from app.services.ops_audit.semantic import ocr_adapter
from app.services.ops_audit.config import (
    load_rule_catalog,
    load_scoring_config,
    load_semantic_review_profiles,
    review_stage_for_rule,
)
from app.services.ops_audit.rules.multipoint_curve_visual_rules import (
    build_multipoint_curve_visual_tasks,
    run_multipoint_curve_visual_task,
)


def _form(**overrides):
    form = {
        "WORKINGORDERCODE": "CH1",
        "POLLUTANTTYPE": "O3",
        "CHECKDATE": "2026-12-10",
        "MCLBZ10": "90",
        "MCLBZ20": "160",
        "MCLBZ40": "240",
        "MCLBZ60": "320",
        "MCLBZ80": "410",
    }
    form.update(overrides)
    return form


def _attachment(filename, *, typecode="RF_Q_GaseousMultipoint_O3"):
    return {
        "refid": "CH1",
        "typecode": typecode,
        "filename": filename,
        "filepath": f"/WebFiles/{filename}",
        "file_url": f"http://example.test/{filename}",
    }


class _Response:
    content = b"image-bytes"

    def raise_for_status(self):
        return None


def _task(tmp_path, candidates, form=None):
    return build_multipoint_curve_visual_tasks(
        {"WORKINGORDERCODE": "CH1", "STATIONID": "1001", "STATIONNAME": "英德城南"},
        [("RF_Q_GASEOUSMULTIPOINT_O3", form or _form())],
        candidates,
        [],
        evidence_dir=tmp_path,
    )[0]


def test_build_tasks_uses_valid_form_concentrations(tmp_path):
    tasks = build_multipoint_curve_visual_tasks(
        {"WORKINGORDERCODE": "CH1", "STATIONID": "1001", "STATIONNAME": "英德城南"},
        [
            (
                "RF_Q_GASEOUSMULTIPOINT_O3",
                _form(MCLBZ20="/", MCLBZ40="无", MCLBZ60="invalid"),
            )
        ],
        [],
        [],
        evidence_dir=tmp_path,
    )

    assert len(tasks) == 1
    assert tasks[0]["form_concentrations"] == [90.0, 410.0]
    assert tasks[0]["pollutant"] == "O3"
    assert tasks[0]["unit"] == "ppb"
    assert tasks[0]["evidence_dir"] == str(tmp_path.resolve())


def test_build_tasks_ignores_non_multipoint_forms(tmp_path):
    tasks = build_multipoint_curve_visual_tasks(
        {"WORKINGORDERCODE": "CH1"},
        [("RF_W_GASEOUSCHECK_O3", _form())],
        [],
        [],
        evidence_dir=tmp_path,
    )

    assert tasks == []


def test_build_tasks_deduplicates_repeated_join_rows(tmp_path):
    repeated = _form(RFQGASEOUSCHECKID=3346)
    tasks = build_multipoint_curve_visual_tasks(
        {"WORKINGORDERCODE": "CH1"},
        [
            ("RF_Q_GASEOUSMULTIPOINT_O3", dict(repeated)),
            ("RF_Q_GASEOUSMULTIPOINT_O3", dict(repeated)),
        ],
        [_attachment("O3多点曲线.jpg")],
        [],
        evidence_dir=tmp_path,
    )

    assert len(tasks) == 1


def test_build_tasks_selects_curves_and_excludes_point_and_record_photos(tmp_path):
    attachments = [
        _attachment("梯度图.jpg"),
        _attachment("O3多点曲线.png"),
        _attachment("SO2多点记录表.jpg"),
        _attachment("O3多点90.jpg"),
        _attachment("现场照片.jpg"),
    ]

    tasks = build_multipoint_curve_visual_tasks(
        {"WORKINGORDERCODE": "CH1"},
        [("RF_Q_GASEOUSMULTIPOINT_O3", _form())],
        attachments,
        [],
        evidence_dir=tmp_path,
    )

    assert [item["filename"] for item in tasks[0]["candidate_items"]] == [
        "梯度图.jpg",
        "O3多点曲线.png",
    ]
    assert tasks[0]["candidate_items"][0]["original_path"] == "/WebFiles/梯度图.jpg"


def test_build_tasks_accepts_production_short_multipoint_filename(tmp_path):
    tasks = build_multipoint_curve_visual_tasks(
        {"WORKINGORDERCODE": "CH1"},
        [("RF_Q_GASEOUSMULTIPOINT_O3", _form())],
        [_attachment("O3多点.png"), _attachment("O3多点90.jpg")],
        [],
        evidence_dir=tmp_path,
    )

    assert [item["filename"] for item in tasks[0]["candidate_items"]] == ["O3多点.png"]


def test_curve_images_are_archived_without_calling_any_model(monkeypatch, tmp_path):
    """会议口径：曲线不做多模态识别。没有 OCR 时只落盘原图，不调模型。"""

    monkeypatch.setattr(rules, "guarded_get", lambda *args, **kwargs: _Response())
    monkeypatch.setattr(rules, "ocr_enabled_for", lambda task: False)

    def fail_extract(*args, **kwargs):
        raise AssertionError("不应调用识别模型")

    monkeypatch.setattr(rules, "extract_attachment_json", fail_extract)

    task = _task(tmp_path, [_attachment("O3多点曲线.jpg")])
    issues = []
    run_multipoint_curve_visual_task(task, issues)

    assert issues == []
    assert task["watermark_status"] == "skipped_no_ocr"
    assert len(task["curve_evidence"]) == 1
    archived = task["curve_evidence"][0]
    assert archived["status"] == "success"
    assert archived["filename"] == "O3多点曲线.jpg"
    assert rules.Path(archived["local_path"]).read_bytes() == b"image-bytes"


def test_archive_happens_even_when_watermark_rule_is_disabled(monkeypatch, tmp_path):
    monkeypatch.setattr(rules, "guarded_get", lambda *args, **kwargs: _Response())
    monkeypatch.setattr(rules, "flow_visual_enabled_rule_ids", lambda: set())
    monkeypatch.setattr(rules, "ocr_enabled_for", lambda task: True)

    task = _task(tmp_path, [_attachment("O3多点曲线.jpg")])
    issues = []
    run_multipoint_curve_visual_task(task, issues)

    assert issues == []
    assert task["watermark_status"] == "skipped_rule_disabled"
    assert task["curve_evidence"][0]["status"] == "success"


def test_each_curve_is_checked_even_after_match_or_mismatch(monkeypatch, tmp_path):
    monkeypatch.setattr(rules, "guarded_get", lambda *a, **kw: _Response())
    monkeypatch.setattr(rules, "ocr_enabled_for", lambda task: True)
    dates = iter(["2026-12-10", "2026-12-08", None, "2026-12-09"])
    monkeypatch.setattr(rules, "extract_attachment_json", lambda *a, **kw: {
        "status": "success", "data": {"watermark_date": next(dates)},
    })
    task = _task(tmp_path, [_attachment(f"O3多点曲线{i}.jpg") for i in range(4)])
    issues = []
    run_multipoint_curve_visual_task(task, issues)
    assert [row["watermark_status"] for row in task["curve_evidence"]] == [
        "matched", "mismatch", "unreadable", "mismatch",
    ]
    assert [json.loads(i.evidence)["watermark_date"] for i in issues] == ["2026-12-08", "2026-12-09"]


def test_watermark_date_matching_check_date_passes(monkeypatch, tmp_path):
    monkeypatch.setattr(rules, "guarded_get", lambda *args, **kwargs: _Response())
    monkeypatch.setattr(rules, "ocr_enabled_for", lambda task: True)

    def fake_extract(source, *, provider, task, prompt):
        assert task == rules.DATE_TASK
        assert source.startswith(str(tmp_path.resolve()))
        return {
            "status": "success",
            "data": {"watermark_date": "2026-12-10", "watermark_text": "2026.12.10", "watermark_confidence": 0.95},
        }

    monkeypatch.setattr(rules, "extract_attachment_json", fake_extract)
    task = _task(tmp_path, [_attachment("O3多点曲线.jpg")])
    issues = []
    run_multipoint_curve_visual_task(task, issues)

    assert issues == []
    assert task["watermark_status"] == "executed"


def test_watermark_date_outside_check_date_goes_to_manual_review(monkeypatch, tmp_path):
    monkeypatch.setattr(rules, "guarded_get", lambda *args, **kwargs: _Response())
    monkeypatch.setattr(rules, "ocr_enabled_for", lambda task: True)
    monkeypatch.setattr(
        rules,
        "extract_attachment_json",
        lambda *args, **kwargs: {
            "status": "success",
            "data": {"watermark_date": "2026-12-08", "watermark_text": "2026.12.08 09:12", "watermark_confidence": 0.95},
            "image_sha256": "abc",
        },
    )

    task = _task(tmp_path, [_attachment("O3多点曲线.jpg")])
    issues = []
    run_multipoint_curve_visual_task(task, issues)

    assert len(issues) == 1
    assert issues[0].rule_id == rules.WATERMARK_RULE_ID
    evidence = json.loads(issues[0].evidence)
    assert evidence["watermark_date"] == "2026-12-08"
    assert evidence["reference_dates"] == ["2026-12-10"]
    assert evidence["needs_manual_review"] is True
    assert evidence["attachment_local_path"].startswith(str(tmp_path.resolve()))
    assert "不在" not in issues[0].message and "不一致" in issues[0].message


def test_unreadable_watermark_is_diagnostic_not_issue(monkeypatch, tmp_path):
    monkeypatch.setattr(rules, "guarded_get", lambda *args, **kwargs: _Response())
    monkeypatch.setattr(rules, "ocr_enabled_for", lambda task: True)
    monkeypatch.setattr(
        rules,
        "extract_attachment_json",
        lambda *args, **kwargs: {"status": "error", "error": "OCR 失败"},
    )

    task = _task(tmp_path, [_attachment("O3多点曲线.jpg")])
    issues = []
    run_multipoint_curve_visual_task(task, issues)

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_FLOW_VISUAL_DIAGNOSTIC"]


def test_missing_reference_date_skips_watermark_check(monkeypatch, tmp_path):
    monkeypatch.setattr(rules, "guarded_get", lambda *args, **kwargs: _Response())
    monkeypatch.setattr(rules, "ocr_enabled_for", lambda task: True)

    def fail_extract(*args, **kwargs):
        raise AssertionError("没有参照日期时不应调用识别")

    monkeypatch.setattr(rules, "extract_attachment_json", fail_extract)
    form = _form()
    form.pop("CHECKDATE")
    task = _task(tmp_path, [_attachment("O3多点曲线.jpg")], form=form)
    issues = []
    run_multipoint_curve_visual_task(task, issues)

    assert issues == []
    assert task["watermark_status"] == "skipped_no_reference_date"


def _dataset_with_curve():
    return {
        "orders": [
            {
                "WORKINGORDERCODE": "CH1",
                "STATIONID": "1001",
                "DDWORKINGORDERTYPE": "Check",
                "MAINTENANCETYPE": "Quarter",
                "ORDERSTATUS": "Finish",
            }
        ],
        "details": [],
        "attachments": [_attachment("O3多点曲线.jpg")],
        "wo_commonfile": [],
        "stations": [{"STATIONID": "1001", "NAME": "英德城南"}],
        "devices": [],
        "device_history": {},
        "rf_forms": {"RF_Q_GASEOUSMULTIPOINT_O3": [_form()]},
    }


def test_audit_dataset_archives_curve_images_only_when_visual_enabled(monkeypatch, tmp_path):
    monkeypatch.setattr(rules, "guarded_get", lambda *args, **kwargs: _Response())
    monkeypatch.setattr(rules, "ocr_enabled_for", lambda task: False)
    # 引擎的链路预检针对真实模型，这里替换为通过。
    monkeypatch.setattr(audit_engine, "preflight_vision_target", lambda **kwargs: {"status": "ok"})

    enabled = audit_engine.audit_dataset(
        _dataset_with_curve(),
        enable_visual=True,
        visual_evidence_dir=tmp_path,
    )
    disabled = audit_engine.audit_dataset(
        _dataset_with_curve(),
        enable_visual=False,
        visual_evidence_dir=tmp_path,
    )

    assert enabled["records"][0]["issues"] == []
    assert enabled["records"][0]["visual_review_status"] == "executed"
    attachments = enabled["curve_attachments"]
    assert len(attachments) == 1
    assert attachments[0]["working_order_code"] == "CH1"
    assert attachments[0]["pollutant_type"] == "O3"
    assert attachments[0]["status"] == "success"
    assert attachments[0]["local_path"].startswith(str(tmp_path.resolve()))
    assert enabled["audit_info"]["visual_stats"]["curve_attachment_count"] == 1
    assert enabled["audit_info"]["visual_stats"]["multipoint_watermark_status"] == {"skipped_no_ocr": 1}
    assert disabled["curve_attachments"] == []
    assert disabled["audit_info"]["visual_stats"] == {}
    assert disabled["audit_info"]["vision_target"] == {}


def test_multipoint_watermark_rule_is_enabled_cataloged_and_not_hard_error():
    semantic = load_semantic_review_profiles()
    catalog = {item["rule_id"]: item for item in load_rule_catalog()}
    scoring = load_scoring_config()

    assert rules.WATERMARK_RULE_ID in semantic["flow_visual_enabled_rule_ids"]
    assert catalog[rules.WATERMARK_RULE_ID]["display_status"] == "active"
    assert catalog[rules.WATERMARK_RULE_ID]["name"] == "多点校准曲线照片水印日期与检查日期不一致"
    assert review_stage_for_rule(rules.WATERMARK_RULE_ID) == "manual_visual_review"
    assert rules.WATERMARK_RULE_ID not in scoring["hard_error_rules"]
    assert rules.WATERMARK_RULE_ID not in scoring["critical_hard_error_rules"]


def test_multipoint_gradient_rule_is_retired():
    """会议口径：曲线不做多模态识别，梯度规则不再启用、不再出现在规则目录。"""

    semantic = load_semantic_review_profiles()
    catalog = {item["rule_id"]: item for item in load_rule_catalog()}

    assert "ATTACHMENT_MULTIPOINT_GRADIENT_REVIEW" not in semantic["flow_visual_enabled_rule_ids"]
    assert "ATTACHMENT_MULTIPOINT_GRADIENT_REVIEW" not in catalog
    assert "multipoint_curve_gradient_review" not in ocr_adapter.WATERMARK_ONLY_TASKS


def test_flow_visual_follows_global_bailian_model(monkeypatch):
    class _Service:
        provider = "bailian"
        model = "qwen3.8-max-preview"
        base_url = "https://example.test/anthropic"
        api_key = "key"

    monkeypatch.setattr("app.services.llm_service.llm_service", _Service())

    assert ocr_adapter.flow_visual_provider_summary()[0]["model"] == "qwen3.8-max-preview"


def test_flow_visual_uses_longer_configurable_timeout(monkeypatch):
    monkeypatch.delenv("OPS_AUDIT_FLOW_VISUAL_TIMEOUT_SECONDS", raising=False)
    assert ocr_adapter._request_timeout_seconds("flow_visual") == 90
    assert ocr_adapter._request_timeout_seconds("document") == 30

    monkeypatch.setenv("OPS_AUDIT_FLOW_VISUAL_TIMEOUT_SECONDS", "120")
    assert ocr_adapter._request_timeout_seconds("flow_visual") == 120


def test_reference_dates_come_from_calibration_and_point_windows(monkeypatch, tmp_path):
    """历史多点表单 CHECKDATE 恒为空：参照日期取校准日期与各浓度点作业时段。"""

    monkeypatch.setattr(rules, "guarded_get", lambda *args, **kwargs: _Response())
    monkeypatch.setattr(rules, "ocr_enabled_for", lambda task: True)
    monkeypatch.setattr(
        rules,
        "extract_attachment_json",
        lambda *args, **kwargs: {
            "status": "success",
            "data": {"watermark_date": "2026-11-24", "watermark_confidence": 0.95},
        },
    )
    form = _form()
    form.pop("CHECKDATE")
    form.update(
        {
            "CALIBRATIONDATE": "2026-11-24 00:00:00",
            "MCLSDTDATE10": "2026-11-24 14:51:00",
            "MCLEDTDATE10": "2026-11-24 15:01:00",
        }
    )
    task = _task(tmp_path, [_attachment("O3多点曲线.jpg")], form=form)
    issues = []
    run_multipoint_curve_visual_task(task, issues)

    assert issues == []
    assert task["watermark_status"] == "executed"
    assert rules._reference_dates(task) == {"2026-11-24"}


def test_archive_failure_is_technical_diagnostic(monkeypatch, tmp_path):
    """取图失败时报告会缺原图：记技术诊断，不进业务问题清单。"""

    class _Boom:
        def raise_for_status(self):
            raise RuntimeError("附件服务不可用")

    monkeypatch.setattr(rules, "guarded_get", lambda *args, **kwargs: _Boom())
    monkeypatch.setattr(rules, "ocr_enabled_for", lambda task: False)

    task = _task(tmp_path, [_attachment("O3多点曲线.jpg")])
    issues = []
    run_multipoint_curve_visual_task(task, issues)

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_FLOW_VISUAL_DIAGNOSTIC"]
    evidence = json.loads(issues[0].evidence)
    assert evidence["report_classification"] == "technical_diagnostic"
    assert evidence["failed_count"] == 1
    assert task["curve_evidence"][0]["status"] == "failed"

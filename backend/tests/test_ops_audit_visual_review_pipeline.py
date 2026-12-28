"""图片识别规则从命中、语义复核到问题清单与报告输入的回归测试。

20261218 实测缺陷：水印/日期类规则留在 flow_visual 阶段，晋升门槛又要求读数比对
明细，命中后在清单、排除记录、待人工复核三处都查无此项。以下用例固定三条规则的
完整去向：确认进清单、撤销落排除项、不确定转人工、证据不足留痕。
"""

import asyncio
import io
import json
from pathlib import Path

import pytest

from app.services import ops_work_order_audit_engine as audit_engine
from app.services.ops_audit import visual_config
from app.services.ops_audit.final_issue_list import (
    _flow_visual_evidence_gap,
    build_final_issue_list,
)
from app.services.ops_audit.result_metrics import build_audit_metrics, visual_metrics
from app.services.ops_audit.review_artifacts import (
    VISUAL_PENDING_BLOCK,
    VISUAL_PENDING_SEPARATE,
    build_human_feedback_request,
    build_report_input,
)
from app.services.ops_audit.rule_engine import run_rule_engine
from app.services.ops_audit.semantic import ocr_adapter, reviewer
from app.services.ops_audit.visual_config import use_visual_overrides

FLOW_WATERMARK_RULE = "ATTACHMENT_FLOW_PHOTO_WATERMARK_TIME_MISMATCH"
CLEANING_RULE = "ATTACHMENT_TW_CLEANING_PHOTO_TIME_OUTSIDE_MAINTENANCE"
HALFYEAR_RULE = "ATTACHMENT_HY_STATION_PHOTO_DATE_OUTSIDE_MAINTENANCE"
GAS_DISPLAY_RULE = "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH"
WATERMARK_DATE_RULES = (FLOW_WATERMARK_RULE, CLEANING_RULE, HALFYEAR_RULE)
CODE = "WO-WM"
FILENAME = "流量计照片.jpg"


def _watermark_issue(rule_id, *, watermark_confidence=0.95, filename=FILENAME):
    evidence = {
        "working_order_code": CODE,
        "rf_table": "RF_M_GASEOUSFLOWCHECK",
        "filename": filename,
        "source": f"/WebFiles/2026/11/{filename}",
        "watermark_date": "2026-11-03",
        "parsed_watermark_datetime": "2026-11-03 09:12:00",
        "watermark_datetime": "2026-11-03 09:12:00",
        "watermark_time": "09:12:00",
        "watermark_text": "2026-11-03 09:12 测试站",
        "watermark_confidence": watermark_confidence,
        "check_date": "2026-11-02",
        "date_matched": False,
        "time_window_matched": True,
        "mismatch_level": "date",
        "nearest_delta_minutes": 0,
        "vision_confidence": 0.9,
        "vision_reason": "水印日期清晰",
    }
    return {
        "rule_id": rule_id,
        "category": "附件时间一致性",
        "severity": "中",
        "field": f"attachment.vision.{rule_id}.RF_M_GASEOUSFLOWCHECK",
        "message": "流量/校准照片水印日期 2026-11-03 与RF表单检查日期 2026-11-02 不一致",
        "evidence": json.dumps(evidence, ensure_ascii=False),
        "assessment": "candidate_issue",
    }


def _value_issue(*, vision_confidence=0.95, comparisons=None):
    evidence = {
        "working_order_code": CODE,
        "rf_table": "RF_M_GASEOUSFLOWCHECK",
        "filename": FILENAME,
        "source": f"/WebFiles/2026/11/{FILENAME}",
        "vision_status": "success",
        "vision_image_sha256": "a" * 64,
        "vision_confidence": vision_confidence,
        "vision_reason": "面板读数清晰",
        "comparisons": comparisons
        if comparisons is not None
        else [
            {
                "field": "SO2",
                "status": "mismatch",
                "visual_value": 0.6,
                "visual_unit": "L/min",
                "form_value": 0.5,
                "form_unit": "L/min",
            }
        ],
    }
    return {
        "rule_id": GAS_DISPLAY_RULE,
        "category": "附件读数一致性",
        "severity": "中",
        "field": "attachment.vision.ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH.RF_M_GASEOUSFLOWCHECK",
        "message": "分析仪显示流量与表单不一致",
        "evidence": json.dumps(evidence, ensure_ascii=False),
        "assessment": "candidate_issue",
    }


def _record(*issues):
    return {
        "working_order_code": CODE,
        "station_id": "1001",
        "station_name": "测试站",
        "order_type": "Check",
        "maintenance_type": "Month",
        "finish_time": "2026-11-02 10:00:00",
        "audit_level": "需语义复核",
        "attachment_count": 1,
        "workflow_steps": [],
        "rf_tables": ["RF_M_GASEOUSFLOWCHECK"],
        "scoring_issues": list(issues),
    }


def _audit(*issues):
    return {"records": [_record(*issues)]}


def _review_stub(verdict, *, confidence=0.92, reason="水印日期与检查日期确实不一致。"):
    """按复核载荷里的 review_item_id 逐项返回裁决，模拟一次批量语义复核。"""

    seen = []

    def stub(prompt, payload, context=None, **_):
        items = json.loads(payload).get("items", []) if isinstance(payload, str) else []
        seen.extend(items)
        return {
            "results": [
                {
                    "review_item_id": item.get("review_item_id"),
                    "verdict": verdict,
                    "confidence": confidence,
                    "reason": reason,
                }
                for item in items
            ]
        }

    stub.seen = seen
    return stub


def _expected_review_item_id(issue):
    return "::".join([CODE, issue["rule_id"], issue["field"], FILENAME, "0"])


def _by_rule(items, rule_id):
    return [item for item in items if item.get("rule_id") == rule_id]


def _by_focus(pending, rule_id):
    return [item for item in pending if rule_id in (item.get("semantic_focus") or [])]


@pytest.mark.parametrize("rule_id", WATERMARK_DATE_RULES)
def test_confirmed_watermark_or_date_hit_reaches_final_issue_list(monkeypatch, rule_id):
    issue = _watermark_issue(rule_id)
    audit = _audit(issue)
    stub = _review_stub("confirmed")
    monkeypatch.setattr(reviewer, "_call_semantic_llm_json", stub)
    results = reviewer.build_semantic_review_results(audit, {})

    # 复核只依据既有识别证据，不重新识别图片。
    assert [item["rule_id"] for item in stub.seen] == [rule_id]
    assert stub.seen[0]["evidence"]["watermark_confidence"] == 0.95
    final = build_final_issue_list(audit, results)

    items = _by_rule(final["items"], rule_id)
    assert len(items) == 1
    assert items[0]["review_stage"] == "attachment_semantic_review"
    assert items[0]["source"] == "semantic_review"
    assert items[0]["attachment_filename"] == FILENAME
    assert "语义复核确认" in items[0]["semantic_conclusion"]
    assert not _by_focus(final["pending_semantic_reviews"], rule_id)
    assert not _by_rule(final["semantic_excluded_items"], rule_id)
    assert not _by_rule(final["visual_gated_items"], rule_id)


@pytest.mark.parametrize("rule_id", WATERMARK_DATE_RULES)
def test_cleared_watermark_or_date_hit_is_recorded_as_excluded(monkeypatch, rule_id):
    issue = _watermark_issue(rule_id)
    audit = _audit(issue)
    monkeypatch.setattr(
        reviewer, "_call_semantic_llm_json", _review_stub("cleared", reason="水印日期为补拍，与检查日期一致。")
    )
    results = reviewer.build_semantic_review_results(audit, {})

    final = build_final_issue_list(audit, results)

    assert not _by_rule(final["items"], rule_id)
    excluded = _by_rule(final["semantic_excluded_items"], rule_id)
    assert len(excluded) == 1
    assert excluded[0]["semantic_exclusion"]["assessment"] == "cleared"
    assert excluded[0]["semantic_exclusion"]["review_item_id"] == _expected_review_item_id(issue)
    assert not _by_focus(final["pending_semantic_reviews"], rule_id)
    assert not _by_rule(final["visual_gated_items"], rule_id)


@pytest.mark.parametrize("rule_id", WATERMARK_DATE_RULES)
def test_uncertain_watermark_or_date_hit_goes_to_manual_review(monkeypatch, rule_id):
    issue = _watermark_issue(rule_id)
    audit = _audit(issue)
    monkeypatch.setattr(reviewer, "_call_semantic_llm_json", _review_stub("uncertain"))
    results = reviewer.build_semantic_review_results(audit, {})

    final = build_final_issue_list(audit, results)

    pending = _by_focus(final["pending_semantic_reviews"], rule_id)
    assert [item["review_item_id"] for item in pending] == [_expected_review_item_id(issue)]
    assert not _by_rule(final["items"], rule_id)
    assert not _by_rule(final["semantic_excluded_items"], rule_id)
    assert not _by_rule(final["visual_gated_items"], rule_id)
    # 默认策略下图片待核验与其他待核验项一样阻断报告。
    assert build_report_input(final)["report_ready"] is False


def test_missing_review_verdict_goes_to_manual_review_not_to_the_list(monkeypatch):
    issue = _watermark_issue(FLOW_WATERMARK_RULE)
    audit = _audit(issue)
    monkeypatch.setattr(reviewer, "_call_semantic_llm_json", lambda *args, **kwargs: None)

    final = build_final_issue_list(audit, reviewer.build_semantic_review_results(audit, {}))

    assert not _by_rule(final["items"], FLOW_WATERMARK_RULE)
    assert len(_by_focus(final["pending_semantic_reviews"], FLOW_WATERMARK_RULE)) == 1


def test_review_confidence_floor_comes_from_visual_profile(monkeypatch):
    issue = _watermark_issue(FLOW_WATERMARK_RULE)
    audit = _audit(issue)
    stub = _review_stub("cleared", confidence=0.6)
    monkeypatch.setattr(reviewer, "_call_semantic_llm_json", stub)
    minimum = visual_config.DEFAULT_VISUAL_PROFILE["review_confidence_min"]

    default = build_final_issue_list(audit, reviewer.build_semantic_review_results(audit, {}))
    assert not _by_rule(default["semantic_excluded_items"], FLOW_WATERMARK_RULE)
    assert len(_by_focus(default["pending_semantic_reviews"], FLOW_WATERMARK_RULE)) == 1

    lowered = {**visual_config.DEFAULT_VISUAL_PROFILE, "review_confidence_min": 0.5}
    with use_visual_overrides(profile=lowered):
        candidate = build_final_issue_list(audit, reviewer.build_semantic_review_results(audit, {}))

    assert minimum > 0.6
    assert len(_by_rule(candidate["semantic_excluded_items"], FLOW_WATERMARK_RULE)) == 1
    assert not _by_focus(candidate["pending_semantic_reviews"], FLOW_WATERMARK_RULE)


def test_hit_without_review_and_without_review_pipeline_is_still_never_reported_directly():
    issue = _watermark_issue(FLOW_WATERMARK_RULE)
    audit = _audit(issue)

    final = build_final_issue_list(audit, None)

    assert not _by_rule(final["items"], FLOW_WATERMARK_RULE)


@pytest.mark.parametrize("rule_id", WATERMARK_DATE_RULES)
def test_low_watermark_confidence_hit_is_recorded_as_gated_not_dropped(rule_id):
    issue = _watermark_issue(rule_id, watermark_confidence=0.5)
    audit = _audit(issue)

    final = build_final_issue_list(audit, None)

    assert not _by_rule(final["items"], rule_id)
    assert final["visual_gated_count"] == 1
    gated = final["visual_gated_items"][0]
    assert gated["rule_id"] == rule_id
    assert gated["review_stage"] == "flow_visual"
    assert gated["visual_gate"] == {
        "promoted": False,
        "reason": "watermark_confidence_below_min",
        "watermark_confidence_min": 0.85,
        "promotion_confidence_min": 0.85,
    }
    assert gated["attachment_filename"] == FILENAME


def test_confirmed_hit_with_weak_recognition_evidence_is_gated_not_promoted(monkeypatch):
    issue = _value_issue(vision_confidence=0.6)
    audit = _audit(issue)
    monkeypatch.setattr(reviewer, "_call_semantic_llm_json", _review_stub("confirmed"))
    results = reviewer.build_semantic_review_results(audit, {})

    final = build_final_issue_list(audit, results)

    # 复核只看得到文字证据：识别置信度不够时不能凭复核结论放行，但也不能无痕消失。
    assert not _by_rule(final["items"], GAS_DISPLAY_RULE)
    gated = _by_rule(final["visual_gated_items"], GAS_DISPLAY_RULE)
    assert len(gated) == 1
    assert gated[0]["visual_gate"]["reason"] == "vision_confidence_below_min"
    assert gated[0]["semantic_judgment"] == "confirmed_issue"
    assert gated[0]["vision_image_sha256"] == "a" * 64


def test_strong_value_hit_confirmed_by_review_reaches_the_list(monkeypatch):
    issue = _value_issue(vision_confidence=0.95)
    audit = _audit(issue)
    monkeypatch.setattr(reviewer, "_call_semantic_llm_json", _review_stub("confirmed"))
    results = reviewer.build_semantic_review_results(audit, {})

    final = build_final_issue_list(audit, results)

    items = _by_rule(final["items"], GAS_DISPLAY_RULE)
    assert len(items) == 1
    assert items[0]["vision_image_sha256"] == "a" * 64
    assert not _by_rule(final["visual_gated_items"], GAS_DISPLAY_RULE)


def test_mismatch_without_unit_is_not_strong_evidence(monkeypatch):
    weak = [
        {"field": "SO2", "status": "mismatch", "visual_value": 0.6, "form_value": 0.5, "visual_unit": ""}
    ]
    issue = _value_issue(comparisons=weak)
    audit = _audit(issue)
    monkeypatch.setattr(reviewer, "_call_semantic_llm_json", _review_stub("confirmed"))
    results = reviewer.build_semantic_review_results(audit, {})

    final = build_final_issue_list(audit, results)

    assert not _by_rule(final["items"], GAS_DISPLAY_RULE)
    assert _by_rule(final["visual_gated_items"], GAS_DISPLAY_RULE)[0]["visual_gate"]["reason"] == (
        "weak_mismatch_evidence"
    )


def test_evidence_gap_reasons_and_profile_override():
    assert _flow_visual_evidence_gap(_watermark_issue(FLOW_WATERMARK_RULE)) is None
    assert (
        _flow_visual_evidence_gap(_watermark_issue(FLOW_WATERMARK_RULE, watermark_confidence=0.3))
        == "watermark_confidence_below_min"
    )
    assert _flow_visual_evidence_gap(_value_issue()) is None
    assert _flow_visual_evidence_gap(_value_issue(vision_confidence=0.3)) == "vision_confidence_below_min"
    assert _flow_visual_evidence_gap(_value_issue(comparisons=[])) == "mismatch_detail_missing"
    assert _flow_visual_evidence_gap(_value_issue(comparisons="not-a-list")) == "comparisons_missing"

    relaxed = {**visual_config.DEFAULT_VISUAL_PROFILE, "watermark_confidence_min": 0.2, "promotion_confidence_min": 0.2}
    with use_visual_overrides(profile=relaxed):
        assert (
            _flow_visual_evidence_gap(_watermark_issue(FLOW_WATERMARK_RULE, watermark_confidence=0.3))
            is None
        )
        assert _flow_visual_evidence_gap(_value_issue(vision_confidence=0.3)) is None


def _final_list_with_visual_and_regular_pending():
    def _item(rule_id, stage, *, needs_manual_review, code):
        return {
            "working_order_code": code,
            "station_name": "测试站",
            "rule_id": rule_id,
            "review_stage": stage,
            "source": "rule_engine",
            "field": f"f.{rule_id}",
            "message": f"{rule_id} 待核验",
            "evidence": "{}",
            "needs_manual_review": needs_manual_review,
        }

    def _build(with_regular_pending):
        items = [
            _item("ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW", "manual_visual_review", needs_manual_review=True, code="WO-V"),
            _item("RF_RANGE_OUT_OF_SPEC", "deterministic", needs_manual_review=False, code="WO-R"),
        ]
        pending_semantic = [
            {"review_item_id": "WO-V::flow", "working_order_code": "WO-V", "semantic_focus": [GAS_DISPLAY_RULE], "conclusion": "识别结果无法确认"},
        ]
        if with_regular_pending:
            items.append(
                _item("RF_ABNORMAL_VALUE_NO_REMARK", "manual_evidence_review", needs_manual_review=True, code="WO-N")
            )
            pending_semantic.append(
                {"review_item_id": "WO-N::remark", "working_order_code": "WO-N", "semantic_focus": ["RF_TW_REMARK_LOW_VALUE"], "conclusion": "备注是否充分无法确认"}
            )
        return {"items": items, "pending_semantic_reviews": pending_semantic}

    return _build


def test_block_policy_keeps_visual_pending_in_the_regular_pending_sets():
    final = _final_list_with_visual_and_regular_pending()(with_regular_pending=False)

    report = build_report_input(final, visual_pending_policy=VISUAL_PENDING_BLOCK)

    assert report["visual_pending_policy"] == "block"
    assert report["report_ready"] is False
    assert [item["rule_id"] for item in report["pending_review_items"]] == ["ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW"]
    assert [item["review_item_id"] for item in report["pending_semantic_reviews"]] == ["WO-V::flow"]
    assert report["visual_pending_items"] == []
    assert report["visual_pending_reviews"] == []
    assert report["summary"]["visual_pending_count"] == 2
    assert report["summary"]["visual_pending_separated"] is False
    # 阻断模式下仍进人工反馈面板，由面板核验后出报告。
    feedback = build_human_feedback_request(report)
    assert sorted(item["item_id"] for item in feedback["items"]) == ["WO-V::flow", report["pending_review_items"][0]["issue_id"]]


def test_separate_policy_lists_visual_pending_apart_without_blocking_the_report():
    build = _final_list_with_visual_and_regular_pending()

    only_visual = build_report_input(build(False), visual_pending_policy=VISUAL_PENDING_SEPARATE)
    assert only_visual["report_ready"] is True
    assert only_visual["pending_review_items"] == []
    assert only_visual["pending_semantic_reviews"] == []
    assert [item["rule_id"] for item in only_visual["visual_pending_items"]] == ["ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW"]
    assert [item["review_item_id"] for item in only_visual["visual_pending_reviews"]] == ["WO-V::flow"]
    assert only_visual["summary"]["pending_review_count"] == 0
    assert only_visual["summary"]["visual_pending_count"] == 2
    assert only_visual["summary"]["visual_pending_separated"] is True
    assert only_visual["report_contract"]["visual_pending_items_are_not_reportable"] is True
    # 单列的图片待核验项不要求人工逐条裁决，所以不进反馈面板。
    assert build_human_feedback_request(only_visual)["required"] is False

    with_regular = build_report_input(build(True), visual_pending_policy=VISUAL_PENDING_SEPARATE)
    # 非图片的待核验项照旧阻断。
    assert with_regular["report_ready"] is False
    assert [item["rule_id"] for item in with_regular["pending_review_items"]] == ["RF_ABNORMAL_VALUE_NO_REMARK"]
    assert [item["review_item_id"] for item in with_regular["pending_semantic_reviews"]] == ["WO-N::remark"]
    assert len(with_regular["visual_pending_items"]) + len(with_regular["visual_pending_reviews"]) == 2


def test_report_input_rejects_unknown_visual_pending_policy():
    with pytest.raises(ValueError, match="visual_pending_policy"):
        build_report_input({"items": []}, visual_pending_policy="ignore")


def test_run_rule_engine_rejects_unknown_visual_pending_policy():
    with pytest.raises(ValueError, match="visual_pending_policy"):
        run_rule_engine({}, output_dir=Path(".") / "unused", persist_outputs=False, visual_pending_policy="ignore")


# ---- 引擎：预检门控与调用统计 ----


def _curve_dataset():
    form = {
        "WORKINGORDERCODE": "CH1",
        "POLLUTANTTYPE": "O3",
        # 历史多点表单没有 CHECKDATE，校准日期与点位作业时段记在这些列上。
        "CALIBRATIONDATE": "2026-12-10 00:00:00",
        "MCLSDTDATE10": "2026-12-10 14:51:00",
        "MCLEDTDATE10": "2026-12-10 15:01:00",
        "MCLBZ10": "90",
        "MCLBZ20": "160",
        "MCLBZ40": "240",
        "MCLBZ60": "320",
        "MCLBZ80": "410",
    }
    return {
        "orders": [
            {
                "WORKINGORDERCODE": "CH1",
                "STATIONID": "1001",
                "STATIONNAME": "英德城南",
                "DDWORKINGORDERTYPE": "Check",
                "MAINTENANCETYPE": "Quarter",
                "ORDERSTATUS": "Finish",
            }
        ],
        "details": [],
        "attachments": [
            {
                "refid": "CH1",
                "typecode": "RF_Q_GaseousMultipoint_O3",
                "filename": "O3多点曲线.jpg",
                "filepath": "/WebFiles/O3多点曲线.jpg",
                "file_url": "http://example.test/O3多点曲线.jpg",
            }
        ],
        "wo_commonfile": [],
        "stations": [],
        "devices": [],
        "device_history": {},
        "rf_forms": {"RF_Q_GASEOUSMULTIPOINT_O3": [form]},
    }


class _Response:
    def __init__(self, content=b""):
        self.content = content

    def raise_for_status(self):
        return None


def _png_bytes():
    from PIL import Image

    image = Image.new("RGB", (8, 8), "white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _fake_extract(source, *, prompt, task, provider=None):
    return {
        "status": "success",
        "data": {
            "result": "ISSUE_REVIEW",
            "reason_code": "NO_CLEAR_GRADIENT",
            "reason": "没有明显多点梯度。",
            "observed_summary": "曲线接近单一水平。",
        },
    }


_MULTIPPOINT_RULES = ["ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW"]


def _enable_engine_visual_rules(monkeypatch):
    from app.services.ops_audit.rules import attachment_ocr_rules, multipoint_curve_visual_rules

    for module in (attachment_ocr_rules, multipoint_curve_visual_rules):
        monkeypatch.setattr(
            module, "load_semantic_review_profiles", lambda: {"flow_visual_enabled_rule_ids": _MULTIPPOINT_RULES}
        )


def test_engine_skips_recognition_but_still_archives_curves_when_preflight_fails(monkeypatch, tmp_path):
    """预检失败只停识别：曲线归档是取图落盘，不读图，原图仍要进报告。"""

    dataset = _curve_dataset()
    ran = []
    monkeypatch.setattr(
        audit_engine,
        "preflight_vision_target",
        lambda **kwargs: {"status": "failed", "failure_type": "image_not_read", "error": "模型未读出预检图中的数字"},
    )
    monkeypatch.setattr(audit_engine, "_execute_flow_visual_task", lambda task: ran.append(task) or [])

    audit = audit_engine.audit_dataset(dataset, enable_visual=True, visual_evidence_dir=tmp_path)

    # 本数据集只有多点曲线任务：它仍执行（归档），没有识别调用。
    assert [task.get("task_type") for task in ran] == ["multipoint_curve_visual"]
    stats = audit["audit_info"]["visual_stats"]
    assert stats["status"] == "skipped"
    assert stats["skip_reason"] == "image_not_read"
    assert "模型未读出预检图中的数字" in stats["skip_error"]
    assert stats["task_count"] == 1
    assert stats["executed_task_count"] == 1
    assert stats["skipped_order_count"] == 0
    assert stats["skipped_order_codes"] == []
    assert stats["calls"] == 0
    assert audit["records"][0]["visual_review_status"] == "executed"
    assert audit["records"][0]["visual_task_count"] == 1
    assert set(audit["audit_info"]["vision_target"]) == {"provider", "model", "api_mode"}


def test_engine_collects_call_stats_from_worker_threads(monkeypatch, tmp_path):
    from app.services.ops_audit.rules import multipoint_curve_visual_rules as rules

    dataset = _curve_dataset()
    _enable_engine_visual_rules(monkeypatch)
    monkeypatch.setattr(rules, "guarded_get", lambda *args, **kwargs: _Response(_png_bytes()))
    # 多点曲线不做多模态识别：这里显式打开 OCR 通道，验证统计仍来自工作线程。
    monkeypatch.setattr(rules, "ocr_enabled_for", lambda task: True)
    prompts = []

    def client(source, *, prompt, task, mode):
        prompts.append((task, prompt))
        return {
            "status": "success",
            "text": "{}",
            "usage": {"input_tokens": 120, "output_tokens": 30},
            "latency_ms": 5.0,
        }

    # 注入点替换的是模型调用本身：下载、缓存、统计走的都是生产路径。
    # 注入客户端时引擎不对真实链路做预检。
    with ocr_adapter.use_vision_client(client):
        audit = audit_engine.audit_dataset(dataset, enable_visual=True, visual_evidence_dir=tmp_path)

    assert [task for task, _ in prompts] == ["multipoint_curve_photo_date"]
    stats = audit["audit_info"]["visual_stats"]
    assert stats["status"] == "completed"
    assert stats["task_count"] == 1
    assert stats["calls"] == 1
    assert stats["success"] == 1
    assert stats["by_task"] == {"multipoint_curve_photo_date": 1}
    assert stats["preflight"] == {"status": "skipped", "reason": "injected_client"}
    assert audit["records"][0]["visual_review_status"] == "executed"
    # 读不出日期就不下结论：既不算问题，也不当作通过。
    assert audit["records"][0]["issues"] == []
    assert len(audit["curve_attachments"]) == 1
    assert audit["curve_attachments"][0]["status"] == "success"
    # 曲线清单随报告输入进入会话上下文，只保留报告章节实际消费的字段
    assert set(audit["curve_attachments"][0]) == {
        "working_order_code", "station_name", "operation_unit", "rf_form_name",
        "pollutant_type", "reference_dates", "watermark_date", "watermark_status",
        "filename", "source", "status", "local_path", "error",
    }


def test_engine_without_visual_tasks_reports_no_tasks(monkeypatch, tmp_path):
    # 多点曲线规则在没有曲线图片时仍会构建任务（转人工"未找到曲线图片"），
    # 所以"无任务"只可能出现在没有任何视觉候选表单的数据集上。
    dataset = _curve_dataset()
    dataset["rf_forms"] = {}

    audit = audit_engine.audit_dataset(dataset, enable_visual=True, visual_evidence_dir=tmp_path)

    assert audit["audit_info"]["visual_stats"] == {
        "status": "no_tasks",
        "task_count": 0,
        "curve_attachment_count": 0,
        "curve_attachment_failed_count": 0,
        "multipoint_watermark_status": {},
    }
    assert audit["records"][0]["visual_review_status"] == "no_tasks"
    assert audit["records"][0]["visual_task_count"] == 0


def test_candidate_profile_and_prompts_reach_worker_threads(monkeypatch, tmp_path):
    from app.services.ops_audit.rules import multipoint_curve_visual_rules as rules

    dataset = _curve_dataset()
    _enable_engine_visual_rules(monkeypatch)
    monkeypatch.setattr(rules, "guarded_get", lambda *args, **kwargs: _Response(_png_bytes()))
    monkeypatch.setattr(rules, "ocr_enabled_for", lambda task: True)
    prompts = []

    def client(source, *, prompt, task, mode):
        prompts.append(prompt)
        return {"status": "success", "text": "{}"}

    candidate_prompts = {**visual_config.load_visual_prompts(), "multipoint_curve_photo_date": "候选提示词"}
    with ocr_adapter.use_vision_client(client), use_visual_overrides(
        profile={**visual_config.DEFAULT_VISUAL_PROFILE, "timeout_seconds": 7}, prompts=candidate_prompts
    ):
        audit_engine.audit_dataset(dataset, enable_visual=True, visual_evidence_dir=tmp_path)

    # 规则跑在线程池的工作线程里：候选提示词必须原样到达模型调用。
    assert prompts == ["候选提示词"]
    assert ocr_adapter.current_vision_client() is None
    assert visual_config.current_visual_overrides() is None


def test_visual_metrics_are_zero_when_visual_is_off_or_unknown():
    assert visual_metrics(None) == {
        "visual_status": "unknown",
        "visual_task_count": 0,
        "visual_call_count": 0,
        "visual_call_failed_count": 0,
        "visual_cache_hit_count": 0,
    }
    assert visual_metrics({"enable_visual": False}) == {
        "visual_status": "disabled",
        "visual_task_count": 0,
        "visual_call_count": 0,
        "visual_call_failed_count": 0,
        "visual_cache_hit_count": 0,
    }
    assert visual_metrics({})["visual_status"] == "unknown"


def test_visual_metrics_count_calls_failures_and_cache_hits():
    stats = {
        "status": "completed",
        "task_count": 12,
        "calls": 10,
        "success": 9,
        "cache_hits": {"process": 2, "persistent": 3},
    }

    metrics = visual_metrics({"enable_visual": True, "visual_stats": stats})

    assert metrics == {
        "visual_status": "completed",
        "visual_task_count": 12,
        "visual_call_count": 10,
        "visual_call_failed_count": 1,
        "visual_cache_hit_count": 5,
    }
    # 实际调用量 = 请求数 - 缓存命中。
    assert metrics["visual_call_count"] - metrics["visual_cache_hit_count"] == 5


def test_build_audit_metrics_carries_visual_scalars():
    report_input = {
        "report_ready": True,
        "summary": {
            "report_issue_count": 1,
            "reportable_issue_count": 1,
            "affected_order_count": 1,
            "pending_review_count": 0,
            "visual_pending_count": 3,
            "coverage_status": "complete",
        },
    }
    audit_info = {
        "enable_visual": True,
        "visual_stats": {"status": "skipped", "task_count": 4, "calls": 0, "success": 0, "cache_hits": {}},
    }

    metrics = build_audit_metrics(report_input, {"issue_count": 1}, {"orders": []}, audit_info)

    # 可聚合指标全是标量（缺失的窗口起止与既有口径一致，记 None）。
    assert all(
        value is None or isinstance(value, (bool, int, float, str)) for value in metrics.values()
    )
    assert metrics["visual_pending_count"] == 3
    assert metrics["visual_status"] == "skipped"
    assert metrics["visual_task_count"] == 4
    assert metrics["visual_call_count"] == 0
    # 不传审核信息（旧调用方、历史回填）时视觉指标同样存在且为 0。
    legacy = build_audit_metrics(report_input, {"issue_count": 1}, {"orders": []})
    assert legacy["visual_call_count"] == 0
    assert legacy["visual_status"] == "unknown"


# ---- 工具层：预检失败必须 partial ----


def _run_rules_tool(monkeypatch, tmp_path, *, visual_stats, enable_visual=True):
    from app.tools.analysis.ops_work_order_audit import tool as tool_module

    dataset_path = tmp_path / "dataset.json"
    dataset_path.write_text(json.dumps({"orders": []}), encoding="utf-8")

    def fake_run(dataset, **kwargs):
        return {
            "dataset_path": str(dataset),
            "report_input_path": None,
            "report_ready": True,
            "enable_visual": enable_visual,
            "enable_non_visual": True,
            "visual_pending_policy": kwargs.get("visual_pending_policy", "block"),
            "visual_pending_count": 0,
            "audit_info": {"enable_visual": enable_visual, "visual_stats": visual_stats},
            "metrics": {},
            "summary": {},
            "business_review": {},
            "pending_review_count": 0,
            "report_issue_count": 0,
        }

    captured = {}

    def locked(dataset_path_arg, **kwargs):
        captured.update(kwargs)
        return fake_run(dataset_path_arg, **kwargs)

    monkeypatch.setattr(tool_module, "_run_ops_audit_rules_with_lock", locked)
    envelope = asyncio.run(
        tool_module.OpsAuditRunRulesTool().execute(
            dataset_path=str(dataset_path),
            enable_visual=enable_visual,
            **({"visual_pending_policy": "separate"} if visual_stats.get("status") == "completed" else {}),
        )
    )
    return envelope, captured


def test_run_rules_tool_reports_partial_when_visual_review_was_skipped(monkeypatch, tmp_path):
    envelope, captured = _run_rules_tool(
        monkeypatch,
        tmp_path,
        visual_stats={
            "status": "skipped",
            "skip_reason": "bad_request",
            "skip_error": "HTTP 400",
            "task_count": 6,
            "skipped_order_count": 3,
            "calls": 0,
            "success": 0,
            "cache_hits": {},
        },
    )

    assert envelope["status"] == "partial"
    assert captured["visual_pending_policy"] == "block"
    assert "图片视觉审核未执行（bad_request：HTTP 400），涉及 3 单" in envelope["summary"]
    assert "这些工单的图片问题不在本次结论内" in envelope["summary"]
    assert envelope["metadata"]["visual_review_status"] == "skipped"


def test_run_rules_tool_reports_visual_call_counts_and_separate_pending(monkeypatch, tmp_path):
    envelope, captured = _run_rules_tool(
        monkeypatch,
        tmp_path,
        visual_stats={
            "status": "completed",
            "task_count": 10,
            "calls": 10,
            "success": 9,
            "cache_hits": {"persistent": 4},
        },
    )

    assert envelope["status"] == "success"
    assert captured["visual_pending_policy"] == "separate"
    assert "图片视觉审核已执行：识别任务 10 个，实际调用模型 6 次，失败 1 次" in envelope["summary"]
    assert "图片待核验 0 条（单列，不阻断报告）" in envelope["summary"]


def test_run_rules_tool_rejects_unknown_pending_policy_before_running(monkeypatch, tmp_path):
    from app.tools.analysis.ops_work_order_audit import tool as tool_module

    def unexpected(*args, **kwargs):
        raise AssertionError("policy must be validated before the rules run")

    monkeypatch.setattr(tool_module, "_run_ops_audit_rules_with_lock", unexpected)
    dataset_path = tmp_path / "dataset.json"
    dataset_path.write_text("{}", encoding="utf-8")

    envelope = asyncio.run(
        tool_module.OpsAuditRunRulesTool().execute(
            dataset_path=str(dataset_path), enable_visual=True, visual_pending_policy="ignore"
        )
    )

    assert envelope["status"] == "failed"
    assert envelope["data"]["error"] == "invalid_visual_pending_policy"


def test_run_rules_tool_schema_exposes_the_pending_policy():
    from app.tools.analysis.ops_work_order_audit.tool import OpsAuditRunRulesTool

    parameters = OpsAuditRunRulesTool().function_schema["parameters"]["properties"]

    assert parameters["visual_pending_policy"]["enum"] == ["block", "separate"]
    assert parameters["visual_pending_policy"]["default"] == "block"
    assert parameters["enable_visual"]["default"] is False


def test_multipoint_curve_evidence_dir_stays_on_the_short_engine_root(monkeypatch, tmp_path):
    """多点校准的曲线证据目录固定用引擎短路径，不随 output_dir 进执行目录。

    2026-12-19 首轮每日视觉审核实测：执行目录本身已接近 MAX_PATH，曲线证据再拼
    工单/污染物/文件名后必超（WinError 206），4 条多点任务全部"资料不足"。
    """

    from app.services.ops_audit import rule_engine
    from app.services.ops_work_order_audit_engine import OUTPUT_DIR

    class _Stop(Exception):
        pass

    captured: dict = {}

    def fake_audit_dataset(dataset, **kwargs):
        captured.update(kwargs)
        raise _Stop()

    monkeypatch.setattr(rule_engine, "audit_dataset", fake_audit_dataset)
    deep_output_dir = tmp_path / "executions" / ("gd_routine_visual_audit" + "-x" * 12) / "ops_audit"
    with pytest.raises(_Stop):
        rule_engine.run_rule_engine({"orders": []}, output_dir=deep_output_dir, persist_outputs=False)

    expected = (OUTPUT_DIR / "visual_evidence" / "multipoint_curves").resolve()
    assert Path(captured["visual_evidence_dir"]).resolve() == expected
    assert expected != deep_output_dir.resolve()


def test_report_context_exposes_curve_attachment_paths(tmp_path):
    """精简报告上下文必须带曲线原图路径，否则 Agent 写不出“供人工确认”章节。"""

    from app.tools.analysis.ops_work_order_audit.tool import _report_context_payload

    report = {
        "summary": {"curve_attachment_count": 2},
        "report_ready": True,
        "items": [],
        "curve_attachments": [
            {
                "working_order_code": "CH1",
                "station_name": "英德城南",
                "operation_unit": "测试运维单位",
                "rf_form_name": "多点校准记录（O3）",
                "pollutant_type": "O3",
                "filename": "O3多点曲线.jpg",
                "local_path": "/abs/curves/O3多点曲线.jpg",
                "status": "success",
            },
            {"working_order_code": "CH2", "filename": "CO多点曲线.jpg", "local_path": "/abs/b.jpg", "status": "failed"},
        ],
    }
    path = tmp_path / "report_input.json"
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")

    context = _report_context_payload({"report_input_path": str(path)})

    assert context["curve_attachment_total"] == 2
    assert [item["filename"] for item in context["curve_attachments"]] == ["O3多点曲线.jpg"]
    assert context["curve_attachments"][0]["local_path"] == "/abs/curves/O3多点曲线.jpg"


def test_curve_context_includes_every_success_after_first_sixty(tmp_path):
    import json
    from app.tools.analysis.ops_work_order_audit.tool import _report_context_payload
    from app.services.ops_audit.review_artifacts import build_report_input

    rows = [{"status": "failed"}] + [
        {"status": "success", "local_path": f"/sample/{i}.jpg", "reference_dates": ["2026-12-10"]}
        for i in range(65)
    ]
    report = build_report_input({"items": [], "curve_attachments": rows})
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    context = _report_context_payload({"report_input_path": str(path)})
    assert context["summary"]["curve_attachment_failed_count"] == 1
    assert context["curve_attachment_total"] == 65
    assert context["curve_attachments"] == [
        {k: v for k, v in row.items() if k != "status"} for row in rows[1:]
    ]

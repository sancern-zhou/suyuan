"""规则层无标注诊断与待标注清单。合成快照复现真实批次里出现过的四种形态：
量程报了又清、零产出规则、派生候选、品牌量程未覆盖。"""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from app.agent.evaluation import EvaluationStore
from app.services.ops_audit.rules.rf_range_rules import RANGE_PROFILES
from app.tools.guangdong import ops_audit_eval_diagnostics as diag
from app.tools.guangdong.ops_audit_eval_cases import (
    FINAL_STAGE, RANGE_RULE, RANGE_STAGE, build_cases, make_case, order_evidence, paired_comparison,
)
from app.tools.guangdong.ops_audit_evaluation import GuangdongOpsAuditEvaluationTool

TABLE = "RF_W_GASEOUSCHECK_CO"
REMARK_RULE = "RF_ABNORMAL_VALUE_NO_REMARK"
NO_DEVICE_RULE = "RF_NO_DEVICE_WITHOUT_REMARK"
CAL_DATE_RULE = "RF_CALIBRATION_DATE_EXPIRED"
PM_TEMP_RULE = "RF_PM_SAMPLE_TUBE_TEMP_ABNORMAL"


@pytest.fixture
def world():
    profiles = deepcopy(RANGE_PROFILES)
    field = profiles["co_weekly_check_profiles"][TABLE]["fields"][0]
    spec = field["ranges"]["API"]
    unit = spec["unit"]
    top = spec["max"]
    values = {"WO-1": top + 100, "WO-2": top + 50, "WO-3": top + 80, "WO-4": top + 120, "WO-5": spec["min"], "WO-6": 500}
    rows = [{"WORKINGORDERCODE": code, "DEVICEBRAND": "ZZZ" if code == "WO-6" else "API", "POLLUTANTTYPE": "CO",
             "DEVICEMODEL": "T400", field["field"]: f"{values[code]} {unit}",
             **({"GYCHECKROW": "厂家备案参数0-9999 mV"} if code in {"WO-2", "WO-3"} else {})}
            for code in values]
    dataset = {"orders": [{"WORKINGORDERCODE": code} for code in (*values, "WO-7")],
               "rf_forms": {TABLE: rows}, "coverage": {"status": "complete"}}
    range_text = f'{spec["min"]}-{spec["max"]} {unit}'

    def range_issue(code):
        return {"rule_id": RANGE_RULE, "assessment": "candidate_issue", "severity": "高", "category": "数值逻辑问题",
                "field": f"rf.{TABLE}.{field['field']}", "message": f"CO周检查值({values[code]})超出API品牌正常范围",
                "evidence": json.dumps({
                    "working_order_code": code, "rf_table": TABLE, "brand": "API", "field": field["field"],
                    "observed_value": {"raw_value": f"{values[code]} {unit}"},
                    "expected_range": {"min": spec["min"], "max": spec["max"], "text": range_text}}, ensure_ascii=False)}

    def remark_issue(code, reason_rule, remark):
        return {"rule_id": REMARK_RULE, "assessment": "candidate_issue", "severity": "高", "category": "异常说明问题",
                "field": f"rf.{TABLE}.remark", "message": "备注说明不充分",
                "evidence": json.dumps({"reason_rule_id": reason_rule, "remark_candidates": {"REMARK": remark}})}

    def final_item(code, rule_id, **extra):
        return {"working_order_code": code, "issue_id": f"issue-{code}-{rule_id}", "rule_id": rule_id,
                "rf_table": TABLE, "rf_field": field["field"], "field": f"rf.{TABLE}.{field['field']}",
                "field_label": "参比信号", "message": f"{rule_id}: {code}", "review_stage": "semantic_remark",
                "decision_evidence": {"brand": "API", "raw_value": f"{values[code]} {unit}", "expected_range": range_text},
                **extra}

    filed_note = [{"field": "GYCHECKROW", "field_label": "检查项说明", "value": "厂家备案参数0-9999 mV"}]
    cleared = [final_item("WO-2", RANGE_RULE, original_remarks=filed_note,
                          semantic_exclusion={"reason": "实测值位于字段说明给出的厂家备案范围内"}),
               final_item("WO-3", RANGE_RULE, original_remarks=filed_note,
                          semantic_exclusion={"reason": "实测值位于字段说明给出的厂家备案范围内"})]
    cleared.append({"working_order_code": "WO-4", "issue_id": "issue-WO-4-temp", "rule_id": PM_TEMP_RULE,
                    "message": "采样管温度未填", "review_stage": "semantic_remark",
                    "semantic_exclusion": {"reason": "该设备无采样管温度"}})
    final = {
        "items": [final_item("WO-1", RANGE_RULE),
                  {"working_order_code": "WO-4", "issue_id": f"issue-WO-4-{CAL_DATE_RULE}", "rule_id": CAL_DATE_RULE,
                   "message": "标气有效期已过", "review_stage": "deterministic"}],
        "semantic_excluded_items": cleared,
        "rule_counts": {RANGE_RULE: 2, CAL_DATE_RULE: 1},
        "last_human_feedback": {"decisions": [{"item_id": f"issue-WO-4-{RANGE_RULE}", "decision": "exclude"}]},
        "affected_order_count": 2,
    }
    issues = {
        "WO-1": [range_issue("WO-1"), remark_issue("WO-1", RANGE_RULE, "原机故障，已上备机")],
        "WO-2": [range_issue("WO-2"), remark_issue("WO-2", RANGE_RULE, "")],
        "WO-3": [range_issue("WO-3"), remark_issue("WO-3", RANGE_RULE, "")],
        "WO-4": [range_issue("WO-4"), remark_issue("WO-4", PM_TEMP_RULE, ""),
                 {"rule_id": PM_TEMP_RULE, "assessment": "candidate_issue", "severity": "高",
                  "field": "rf.RF_W_PMCHECK.AIRTEMPVALUE/AIRTEMPISNORMAL", "message": "采样管温度未填",
                  "evidence": json.dumps({"rf_table": "RF_W_PMCHECK", "temperature_value": None})},
                 {"rule_id": NO_DEVICE_RULE, "assessment": "candidate_issue", "severity": "中", "field": "rf.RF_W_OTHERDEVICECHECK.VISIBILITYDEVICEMODEL",
                  "message": "能见度设备=/", "evidence": json.dumps({"violations": [{"label": "能见度设备", "model_value": "/", "situation_value": "无此设备"}]})},
                 {"rule_id": CAL_DATE_RULE, "assessment": "deterministic_issue", "severity": "高", "field": "rf.REMARK", "message": "标气有效期已过"}],
        "WO-7": [{"rule_id": NO_DEVICE_RULE, "assessment": "candidate_issue", "severity": "中", "field": "rf.RF_W_OTHERDEVICECHECK.VISIBILITYDEVICEMODEL",
                  "message": "能见度设备=/", "evidence": json.dumps({"violations": [{"label": "能见度设备", "model_value": "/", "situation_value": "暂无"}]})}],
    }
    records = []
    for index, code in enumerate((*values, "WO-7")):
        diagnostics = []
        if code == "WO-6":
            diagnostics.append({"rule_id": diag.UNCOVERED_RULE, "severity": "低", "field": f"rf.{TABLE}.brand_profile",
                                "message": "CO周检品牌正常范围未配置(ZZZ)", "evidence": json.dumps({
                                    "working_order_code": code, "rf_table": TABLE, "brand": "ZZZ",
                                    "reason": "brand_range_not_configured",
                                    "uncovered_fields": [{"field": field["field"], "label": "参比信号", "raw_value": "500 mV"}]})})
        records.append({"working_order_code": code, "station_name": f"站点{index}", "operation_unit": "甲单位" if index % 2 else "乙单位",
                        "audit_level": "有问题" if issues.get(code) else "", "scoring_issues": issues.get(code, []),
                        "technical_diagnostics": diagnostics})
    snapshot = {"original_audit": {"records": records}, "final": final, "dataset": dataset,
                "orders": order_evidence(dataset), "range_profiles": profiles, "audit_digest": "digest-fixture"}
    return SimpleNamespace(snapshot=snapshot, field=field["field"], spec=spec, values=values, range_text=range_text)


def _row(diagnostics, rule_id):
    return next(entry for entry in diagnostics["rule_funnel"]["rules"] if entry["rule_id"] == rule_id)


def test_rule_funnel_reproduces_zero_yield_and_human_exclusion(world):
    diagnostics = diag.compute_diagnostics(world.snapshot)
    range_row = _row(diagnostics, RANGE_RULE)
    assert (range_row["candidate"], range_row["semantic_excluded"], range_row["reported"]) == (4, 2, 2)
    assert (range_row["remaining"], range_row["human_excluded"], range_row["zero_yield"]) == (1, 1, False)
    assert _row(diagnostics, NO_DEVICE_RULE)["zero_yield"] is True
    assert _row(diagnostics, REMARK_RULE)["zero_yield"] is True
    assert _row(diagnostics, CAL_DATE_RULE)["deterministic"] == 1
    assert _row(diagnostics, diag.UNCOVERED_RULE)["technical"] == 1
    totals = diagnostics["rule_funnel"]["totals"]
    assert (totals["candidate"], totals["deterministic"], totals["semantic_excluded"]) == (11, 1, 3)
    assert (totals["reported"], totals["human_excluded"], totals["remaining"]) == (3, 1, 2)
    assert totals["zero_yield_rule_count"] == 3 and totals["zero_yield_candidate_count"] == 7
    assert totals["zero_yield_candidate_share"] == pytest.approx(7 / 12)
    assert diagnostics["order_funnel"] == {
        "batch_orders": 7, "flagged_orders": 5, "flagged_only_by_zero_yield_rules": 1,
        "reported_orders": 2, "remaining_orders": 2,
    }
    assert diagnostics["availability"]["non_json_evidence_count"] == 0


def test_reported_stays_unknown_when_feedback_cannot_be_reconstructed(world):
    final = world.snapshot["final"]
    del final["rule_counts"]
    # 发生过人工反馈却没有 rule_counts：进入最终清单的数量无法还原，留空而不是报偏小的数。
    assert _row(diag.compute_diagnostics(world.snapshot), RANGE_RULE)["reported"] is None
    del final["last_human_feedback"]
    assert _row(diag.compute_diagnostics(world.snapshot), RANGE_RULE)["reported"] == 1


def test_reviewer_cleared_groups_by_parameter_family(world):
    groups = diag.compute_diagnostics(world.snapshot)["reviewer_cleared"]["groups"]
    family = next(entry for entry in groups if entry["rule_id"] == RANGE_RULE)
    assert (family["rf_table"], family["field"], family["brand"], family["expected_range"]) == (
        TABLE, world.field, "API", world.range_text)
    assert (family["count"], family["order_count"]) == (2, 2)
    assert family["field_notes"][0]["value"].startswith("检查项说明：厂家备案参数")
    assert next(entry for entry in groups if entry["rule_id"] == PM_TEMP_RULE)["count"] == 1


def test_uncovered_and_derived_sections(world):
    diagnostics = diag.compute_diagnostics(world.snapshot)
    uncovered = diagnostics["uncovered_profiles"]
    assert (uncovered["diagnostics"], uncovered["order_count"]) == (1, 1)
    group = uncovered["groups"][0]
    assert (group["rf_table"], group["brand"], group["reason"]) == (TABLE, "ZZZ", "brand_range_not_configured")
    assert group["fields"] == [{"field": world.field, "label": "参比信号"}]
    # WO-6 的序号是奇数，落在甲单位；该单位共 3 单。
    assert uncovered["by_unit"][0]["uncovered_orders"] == 1 and uncovered["by_unit"][0]["batch_orders"] == 3
    derived = diagnostics["derived_issues"]
    assert derived["count"] == 4 and derived["share"] == pytest.approx(4 / 12)
    by_source = {entry["reason_rule_id"]: entry for entry in derived["groups"]}
    assert (by_source[RANGE_RULE]["count"], by_source[RANGE_RULE]["remark_present"]) == (3, 1)
    assert by_source[PM_TEMP_RULE]["count"] == 1


def test_missing_audit_detail_is_reported_not_guessed():
    snapshot = {"original_audit": {}, "final": {"items": []}, "orders": {}, "dataset": {}}
    diagnostics = diag.compute_diagnostics(snapshot)
    assert "rule_funnel" not in diagnostics
    assert "无法做规则层诊断" in diagnostics["unavailable_reason"]
    assert not any(value for key, value in diagnostics["availability"].items() if key != "non_json_evidence_count")
    partial = diag.compute_diagnostics({"original_audit": {}, "final": {"items": [], "semantic_excluded_items": []}})
    assert partial["reviewer_cleared"]["groups"] == [] and "rule_funnel" not in partial


def test_non_json_evidence_is_counted_and_shown(world):
    broken = deepcopy(world.snapshot)
    broken["original_audit"]["records"][0]["scoring_issues"][0]["evidence"] = "not-json"
    diagnostics = diag.compute_diagnostics(broken)
    assert diagnostics["availability"]["non_json_evidence_count"] == 1
    case = make_case(RANGE_STAGE, "WO-1", "rf_field", rule_id=RANGE_RULE, table=TABLE, row_index=0, field=world.field)
    hit = diag.case_evidence(broken, case)["rule_hits"][0]
    assert hit["evidence"] == {"raw_evidence_text": "not-json"}


def _kinds(items):
    return [item["kind"] for item in items]


def test_worklist_is_deterministic_and_resolves_field_cases(world):
    first = diag.build_worklist(world.snapshot)
    assert first == diag.build_worklist(world.snapshot)
    items = first["items"]
    assert _kinds(items) == ["range_kept", "range_cleared", "other_cleared", "deterministic_final",
                             "zero_yield_sample", "zero_yield_sample", "zero_yield_sample", "negative_control"]
    def field_case(code):
        return make_case(RANGE_STAGE, code, "rf_field", rule_id=RANGE_RULE, table=TABLE, row_index=0, field=world.field)["id"]

    kept = items[0]
    assert kept["case_ids"] == [field_case("WO-1")] and kept["priority"] == 1
    evidence = first["evidence"][kept["case_ids"][0]]
    assert evidence["field"]["check_status"] == "issue"
    assert evidence["field"]["raw_value"] == f"{world.values['WO-1']} {world.spec['unit']}"
    assert evidence["field"]["expected_range"]["max"] == world.spec["max"]
    assert evidence["final_items"][0]["status"] == "reported"
    cleared = items[1]
    assert sorted(cleared["case_ids"]) == sorted([field_case("WO-2"), field_case("WO-3")])
    assert first["evidence"][cleared["case_ids"][0]]["final_items"][0]["status"] == "cleared"
    assert first["evidence"][cleared["case_ids"][0]]["remarks"] == [
        {"field": "GYCHECKROW", "label": "检查项说明", "value": "厂家备案参数0-9999 mV"}]
    assert items[2]["rule_id"] == PM_TEMP_RULE and items[2]["case_ids"] == [make_case(FINAL_STAGE, "WO-4", "rule", rule_id=PM_TEMP_RULE)["id"]]
    assert items[3]["case_ids"] == [make_case(FINAL_STAGE, "WO-4", "final_item", issue_id=f"issue-WO-4-{CAL_DATE_RULE}",
                                                           rule_id=CAL_DATE_RULE, severity=None)["id"]]
    samples = {item["rule_id"]: sorted(item["case_ids"]) for item in items if item["kind"] == "zero_yield_sample"}
    assert samples == {REMARK_RULE: sorted([make_case(FINAL_STAGE, code, "rule", rule_id=REMARK_RULE)["id"] for code in ("WO-1", "WO-2", "WO-3", "WO-4")]),
                       NO_DEVICE_RULE: sorted([make_case(FINAL_STAGE, code, "rule", rule_id=NO_DEVICE_RULE)["id"] for code in ("WO-4", "WO-7")]),
                       PM_TEMP_RULE: [make_case(FINAL_STAGE, "WO-4", "rule", rule_id=PM_TEMP_RULE)["id"]]}
    negative = items[-1]
    # 对照样本只收量程比对判为正常的字段：整单案例在证据页上只有工单号、无从判定，不进清单。
    assert negative["kind"] == "negative_control" and negative["case_ids"] == [field_case("WO-5")]
    assert negative["title"] == "量程比对判为正常的字段：与已报超量程同字段、同品牌，抽 1 条"
    assert negative["members"][0]["summary"] == f"{world.values['WO-5']} {world.spec['unit']}（判为正常）"
    assert first["totals"] == {"items": len(items), "cases": len(first["evidence"])}


def _add_normal_field(snapshot, code, field):
    """给工单的表单行补一个落在量程内的字段，使它成为另一条"判为正常"的比对。"""
    spec = field["ranges"]["API"]
    for row in (*snapshot["dataset"]["rf_forms"][TABLE], *snapshot["orders"][code]["rf_forms"][TABLE]):
        if row["WORKINGORDERCODE"] == code:
            row[field["field"]] = f"{spec['min']} {spec['unit']}"
    return field["field"]


def test_field_control_prefers_the_matched_family(world):
    """同族优先：只收与已报超量程同字段的正常值，别的字段判为正常也不混进来。"""
    snapshot = deepcopy(world.snapshot)
    _add_normal_field(snapshot, "WO-5", deepcopy(RANGE_PROFILES)["co_weekly_check_profiles"][TABLE]["fields"][1])
    negative = diag.build_worklist(snapshot)["items"][-1]
    assert negative["kind"] == "negative_control"
    assert negative["case_ids"] == [make_case(RANGE_STAGE, "WO-5", "rf_field", rule_id=RANGE_RULE,
                                              table=TABLE, row_index=0, field=world.field)["id"]]


def test_field_control_falls_back_to_all_normal_fields_without_a_matched_family(world):
    """没有已报或被清除的超量程时没有同族字段：退回全部判为正常的字段，标题如实说明抽样范围。"""
    snapshot = deepcopy(world.snapshot)
    other = _add_normal_field(snapshot, "WO-5", deepcopy(RANGE_PROFILES)["co_weekly_check_profiles"][TABLE]["fields"][1])
    final = snapshot["final"]
    final["items"] = [item for item in final["items"] if item["rule_id"] != RANGE_RULE]
    final["semantic_excluded_items"] = [item for item in final["semantic_excluded_items"] if item["rule_id"] != RANGE_RULE]
    worklist = diag.build_worklist(snapshot)
    negative = worklist["items"][-1]
    assert negative["kind"] == "negative_control"
    assert negative["case_ids"] == [make_case(RANGE_STAGE, "WO-5", "rf_field", rule_id=RANGE_RULE,
                                              table=TABLE, row_index=0, field=field)["id"]
                                    for field in sorted((world.field, other))]
    assert negative["title"] == "量程比对判为正常的字段：全部表单随机，抽 2 条"
    assert all(worklist["evidence"][case_id]["field"]["check_status"] == "no_issue" for case_id in negative["case_ids"])


def test_field_without_configured_range_shows_no_check_and_its_diagnostic(world):
    case = make_case(RANGE_STAGE, "WO-6", "rf_field", rule_id=RANGE_RULE, table=TABLE, row_index=0, field=world.field)
    evidence = diag.case_evidence(world.snapshot, case)
    assert evidence["field"]["check_status"] is None and evidence["field"]["brand"] == "ZZZ"
    assert evidence["rule_hits"] == []
    assert [hit["rule_id"] for hit in evidence["diagnostics"]] == [diag.UNCOVERED_RULE]
    assert evidence["diagnostics"][0]["evidence"]["reason"] == "brand_range_not_configured"


def test_worklist_without_frozen_profiles_has_no_field_control(world):
    """没有冻结量程配置就没有可核对的"判为正常"字段：对照样本整项不出现，不退回只有工单号的整单案例。"""
    snapshot = deepcopy(world.snapshot)
    snapshot["range_profiles"] = None
    items = diag.build_worklist(snapshot)["items"]
    assert "negative_control" not in _kinds(items) and "range_kept" not in _kinds(items)


def test_progress_merges_labels_from_the_current_dataset_version(world):
    worklist = diag.build_worklist(world.snapshot)
    cases = build_cases(world.snapshot)
    pending = diag.progress_summary(diag.with_progress(worklist["items"], {"cases": cases}))
    assert pending["labeled"] == 0 and pending["cases"] == len(worklist["evidence"])
    # 清单项数与案例条数分开：一项可含多条案例，页面不能拿案例数当项数。
    assert pending["items"] == len(worklist["items"]) and pending["pending_items"] == pending["items"]
    assert pending["by_kind"]["range_kept"] == {"items": 1, "cases": 1, "labeled": 0}
    target = worklist["items"][0]["case_ids"][0]
    for case in cases:
        if case["id"] == target:
            case["label"] = {"label": "issue", "source": "human_feedback"}
    merged = diag.with_progress(worklist["items"], {"cases": cases})
    progress = diag.progress_summary(merged)
    assert progress["labeled"] == 1 and progress["pending"] == progress["cases"] - 1
    assert progress["by_kind"]["range_kept"]["labeled"] == 1
    assert (merged[0]["labeled"], merged[0]["case_states"][target]) == (1, "issue")
    # 该项已判定完 → 待办项数减一；其余未动。
    assert progress["pending_items"] == progress["items"] - 1


def test_summarize_breaks_down_by_rule_and_cause():
    from app.tools.guangdong.ops_audit_eval_cases import score_case, summarize

    def scored(rule_id, truth, prediction, cause="rule_scope"):
        case = {"label": {"label": truth, "cause": cause}, "rule_id": rule_id, "order_code": "WO-1"}
        return {"status": "scored", "metrics": {"correct": float(truth == prediction)},
                "details": {"truth": truth, "prediction": prediction, "source": "human_feedback", "rule_id": rule_id, "cause": cause}}

    scores = [scored(RANGE_RULE, "issue", "issue"), scored(RANGE_RULE, "no_issue", "issue"),
              scored(REMARK_RULE, "issue", "no_issue", cause="semantic_decision")]
    summary = summarize(scores)
    assert (summary["by_rule"][RANGE_RULE]["tp"], summary["by_rule"][RANGE_RULE]["fp"]) == (1, 1)
    assert summary["by_rule"][REMARK_RULE]["fn"] == 1
    assert (summary["by_cause"]["rule_scope"]["evaluable"], summary["by_cause"]["semantic_decision"]["fn"]) == (2, 1)


def test_comparison_attributes_changes_to_rules():
    def case(case_id, rule_id):
        return {"id": case_id, "order_code": "WO-1", "rule_id": rule_id, "label": {"label": "no_issue"}, "severity": "高"}

    def score(case_id, rule_id, prediction):
        # 真值都是 no_issue：报出即误报，未报即正确。
        return {"status": "scored", "metrics": {"correct": float(prediction == "no_issue")},
                "details": {"truth": "no_issue", "prediction": prediction, "rule_id": rule_id}}

    cases = [case("a", RANGE_RULE), case("b", REMARK_RULE), case("c", REMARK_RULE)]
    baseline_outputs = {"a": {"prediction": "issue"}, "b": {"prediction": "issue"}, "c": {"prediction": "no_issue"}}
    candidate_outputs = {"a": {"prediction": "no_issue"}, "b": {"prediction": "no_issue"}, "c": {"prediction": "issue"}}
    rules = {item["id"]: item["rule_id"] for item in cases}
    comparison = paired_comparison(
        cases, {key: score(key, rules[key], value["prediction"]) for key, value in baseline_outputs.items()},
        {key: score(key, rules[key], value["prediction"]) for key, value in candidate_outputs.items()},
        baseline_outputs, candidate_outputs)
    assert comparison["changes_by_rule"] == {
        RANGE_RULE: {"removed_hits": 1, "fixed": 1},
        REMARK_RULE: {"removed_hits": 1, "added_hits": 1, "fixed": 1, "regressed": 1},
    }
    assert comparison["rule_deltas"][RANGE_RULE] == {"tp": 0, "fp": -1, "fn": 0, "tn": 1}
    assert comparison["rule_deltas"][REMARK_RULE] == {"tp": 0, "fp": 0, "fn": 0, "tn": 0}


@pytest.mark.asyncio
async def test_tool_exposes_cached_diagnostics_and_worklist(world, tmp_path, monkeypatch):
    from app.tools.guangdong import ops_audit_evaluation as module

    monkeypatch.setattr(module, "get_data_registry", lambda: tmp_path)
    store = EvaluationStore(tmp_path / "evaluations", module.PROJECT_ID, "u-1")
    snapshot = {**world.snapshot, "owner_id": "u-1", "project_id": module.PROJECT_ID}
    snapshot_id = store.put("snapshot", snapshot)
    dataset_id = module._save_dataset(store, snapshot_id, snapshot, build_cases(snapshot))
    context = SimpleNamespace(user_identifier="u-1", session_id="s-1")
    tool = GuangdongOpsAuditEvaluationTool()

    first = await tool.execute(context=context, action="diagnose", dataset_id=dataset_id)
    assert first["success"], first
    again = await tool.execute(context=context, action="diagnose", dataset_id=dataset_id)
    assert again["data"]["diagnostics_id"] == first["data"]["diagnostics_id"]
    assert first["data"]["rule_funnel"]["totals"]["zero_yield_rule_count"] == 3
    listed = await tool.execute(context=context, action="worklist", dataset_id=dataset_id)
    assert listed["success"], listed
    assert listed["data"]["progress"]["pending"] == listed["data"]["totals"]["cases"]
    assert listed["data"]["items"][0]["kind"] == "range_kept"
    filtered = await tool.execute(context=context, action="worklist", dataset_id=dataset_id, kind="negative_control")
    assert [item["kind"] for item in filtered["data"]["items"]] == ["negative_control"]
    foreign = await tool.execute(context=SimpleNamespace(user_identifier="other", session_id="s-2"), action="worklist", dataset_id=dataset_id)
    assert foreign["success"] is False

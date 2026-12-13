from copy import deepcopy
import json

from app.services.ops_audit.evaluation_replay import freeze_original_audit, replay_range_rules
from app.services.ops_audit.rules.rf_range_rules import RANGE_PROFILES


def test_snapshot_preserves_original_result(tmp_path):
    final = {"items": [{"rule_id": "R1"}]}
    args = dict(dataset={"orders": []}, audit={}, final=final, semantic={}, report_input={})
    first = freeze_original_audit(tmp_path, **args)
    assert freeze_original_audit(tmp_path, **args) == first
    final["items"].clear()
    second = freeze_original_audit(tmp_path, **args)
    assert second != first
    assert json.loads(first.read_text(encoding="utf-8"))["final"]["items"] == [{"rule_id": "R1"}]


def test_range_replay_candidate_changes_production_checker():
    profiles = deepcopy(RANGE_PROFILES)
    field = profiles["co_weekly_check_profiles"]["RF_W_GASEOUSCHECK_CO"]["fields"][0]
    brand, spec = next(iter(field["ranges"].items()))
    value = spec["max"] + 100
    dataset = {"orders": [{"WORKINGORDERCODE": "A"}, {"WORKINGORDERCODE": "B"}],
               "rf_forms": {"RF_W_GASEOUSCHECK_CO": [{"WORKINGORDERCODE": "A", "DEVICEBRAND": brand,
                   "POLLUTANTTYPE": "CO", field["field"]: f'{value} {spec["unit"]}'}]}}
    before = deepcopy(dataset)
    baseline = replay_range_rules(dataset, profiles)
    spec["max"] = value + 1
    candidate = replay_range_rules(dataset, profiles)
    assert any(i["rule_id"] == "RF_RANGE_OUT_OF_SPEC" for i in baseline["issues"])
    assert not any(i["rule_id"] == "RF_RANGE_OUT_OF_SPEC" for i in candidate["issues"])
    assert baseline["covered_order_codes"] == candidate["covered_order_codes"] == ["A"]
    assert candidate["unsupported"] == ["B"]
    assert dataset == before


def test_semantic_replay_injects_model_and_prompt(monkeypatch):
    from app.services.ops_audit.evaluation_replay import replay_remark_review
    from app.services.ops_audit.semantic import reviewer

    task = {"review_item_id": "A::rule", "working_order_code": "A",
            "semantic_focus": ["RF_ABNORMAL_VALUE_NO_REMARK"],
            "source_issue": {"rule_id": "RF_ABNORMAL_VALUE_NO_REMARK", "field": "rf.RF_TEST.remark", "evidence": "{}"}}
    monkeypatch.setattr(reviewer, "build_semantic_review_tasks", lambda audit: {"tasks": [task]})
    monkeypatch.setattr(reviewer, "_expand_generic_remark_tasks", lambda tasks: tasks)
    seen = []
    def batch(tasks, *args, prompt_override, llm_json):
        seen.append(llm_json(prompt_override, "fixture"))
        return {"A::rule": {"working_order_code": "A", "judgment": "needs_followup"}}
    monkeypatch.setattr(reviewer, "_review_remark_tasks_batch", batch)
    result = replay_remark_review({}, {}, llm_json=lambda prompt, text: (prompt, text), prompt_override="candidate")
    assert seen == [("candidate", "fixture")]
    assert result["result_count"] == 1

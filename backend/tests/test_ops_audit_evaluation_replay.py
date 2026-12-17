from copy import deepcopy
import json
from pathlib import Path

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


def test_snapshot_survives_paths_beyond_windows_max_path(tmp_path):
    """执行目录 + 64 位内容哈希常超 MAX_PATH(260)：超长时 os.link 报 WinError 3。

    2026-12-14 定时任务实测连续 3 次"系统找不到指定的路径"——目录其实存在，
    只是路径过长。写入必须加扩展长度前缀，且文件名与内容寻址保持一致。
    """
    import os

    from app.services.ops_audit.evaluation_replay import _long_path

    deep = tmp_path
    # 构造总长 > 260 的目标目录（各段保持合法；创建时也要加前缀才能建出来）
    for name in ("exec_gd_routine_work_order_audit_20261214_100000_9b49c9f9", "ops_audit",
                 "pad_" + "x" * 60, "pad_" + "y" * 60):
        deep = deep / name
        os.makedirs(_long_path(deep), exist_ok=True)

    args = dict(dataset={"orders": []}, audit={}, final={"items": []}, semantic={}, report_input={})
    target = freeze_original_audit(deep, **args)

    # Path.exists()/read_text 在超长路径上本身会失败，校验走扩展长度前缀
    assert os.path.exists(_long_path(target))
    assert len(str(target)) > 260, "用例应覆盖超长路径场景"
    assert target.name.startswith("original_audit_")
    if os.name == "nt":
        # 前缀只在 Windows 生效；非 Windows 不应改变返回值语义。
        assert _long_path(target).startswith("\\\\?\\")
    with open(_long_path(target), encoding="utf-8") as stream:
        assert json.load(stream)["final"] == {"items": []}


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

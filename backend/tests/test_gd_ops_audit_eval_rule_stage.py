"""确定性规则阶段的候选实验：固定案例集合、配置替换真正生效、代码工作树被记录。

这些测试要跑真实规则引擎，用合成数据集（两条工单 + 一份周检表单），不依赖生产数据。
"""
from copy import deepcopy
import re

import pytest

from app.services.ops_audit.rules.rf_range_rules import RANGE_PROFILES
from app.tools.guangdong import ops_audit_eval_replay_runner as runner
from app.tools.guangdong.ops_audit_eval_cases import (
    RULE_STAGE, additional_rule_issues, build_rule_cases, make_case, rule_case_key, rule_outputs,
)

TABLE = "RF_W_GASEOUSCHECK_CO"


@pytest.fixture
def dataset():
    profile = deepcopy(RANGE_PROFILES)["co_weekly_check_profiles"][TABLE]
    field = profile["fields"][0]
    spec = field["ranges"]["API"]
    unit = spec["unit"]
    rows = [
        {"WORKINGORDERCODE": "WO-1", "DEVICEBRAND": "API", "POLLUTANTTYPE": "CO", "DEVICEMODEL": "T400",
         field["field"]: f'{spec["max"] + 500} {unit}'},
        {"WORKINGORDERCODE": "WO-2", "DEVICEBRAND": "API", "POLLUTANTTYPE": "CO", "DEVICEMODEL": "T400",
         field["field"]: f'{spec["min"]} {unit}'},
    ]
    return {"orders": [{"WORKINGORDERCODE": "WO-1", "DDWORKINGORDERSTATUS": "Finish"},
                       {"WORKINGORDERCODE": "WO-2", "DDWORKINGORDERSTATUS": "Finish"}],
            "rf_forms": {TABLE: rows}, "coverage": {"status": "complete"}}


def _widen(text: str) -> str:
    """把所有 min/max 放宽到不可能越界，用来验证配置替换确实被规则读到。"""
    wide = re.sub(r"\{min: [-0-9.]+,\s*max: [-0-9.]+", "{min: -100000, max: 100000", text)
    return re.sub(r'\{"min": [-0-9.]+,\s*"max": [-0-9.]+', '{"min": -100000, "max": 100000', wide)


def _range_text() -> str:
    from app.utils.path_config import PROJECT_ROOT

    return (PROJECT_ROOT / "backend/app/services/ops_audit/configs/rf_range_profiles.yaml").read_text(encoding="utf-8")


def test_runner_reports_range_issue_for_out_of_spec_value(dataset):
    result = runner.run_subprocess(runner.ReplayRequest(dataset=dataset, order_codes=["WO-1"]))
    assert result.ok and result.order_count == 1
    hits = [row for row in result.issues if row["rule_id"] == "RF_RANGE_OUT_OF_SPEC"]
    assert hits and hits[0]["working_order_code"] == "WO-1" and hits[0]["rf_table"] == TABLE
    assert result.config_sha256.get("rf_range_profiles.yaml")


def test_widening_the_range_config_removes_the_hit(dataset):
    baseline = runner.run_subprocess(runner.ReplayRequest(dataset=dataset, order_codes=["WO-1", "WO-2"]))
    assert any(row["rule_id"] == "RF_RANGE_OUT_OF_SPEC" for row in baseline.issues)
    candidate = runner.run_subprocess(runner.ReplayRequest(
        dataset=dataset, order_codes=["WO-1", "WO-2"], config_files={"rf_range_profiles.yaml": _widen(_range_text())}))
    assert candidate.ok
    assert not [row for row in candidate.issues if row["rule_id"] == "RF_RANGE_OUT_OF_SPEC"]
    assert candidate.config_sha256["rf_range_profiles.yaml"] != baseline.config_sha256["rf_range_profiles.yaml"]
    assert candidate.config_applied == ["rf_range_profiles.yaml"]


def test_runner_rejects_config_files_outside_the_allowlist(dataset):
    result = runner.run_subprocess(runner.ReplayRequest(dataset=dataset, order_codes=["WO-1"],
                                                        config_files={"../../etc/passwd": "x"}))
    assert result.status == "failed" and result.issues == []


def test_runner_uses_candidate_worktree_when_given(dataset):
    from app.utils.path_config import PROJECT_ROOT

    default = runner.run_subprocess(runner.ReplayRequest(dataset=dataset, order_codes=["WO-1"]))
    same_repo = runner.run_subprocess(runner.ReplayRequest(dataset=dataset, order_codes=["WO-1"]),
                                      worktree=PROJECT_ROOT)
    assert same_repo.ok
    assert {row["rule_id"] for row in same_repo.issues} == {row["rule_id"] for row in default.issues}


def test_rule_cases_union_of_history_and_baseline():
    snapshot = {"final": {"items": [{"working_order_code": "WO-1", "rule_id": "RF_CALIBRATION_DATE_EXPIRED",
                                     "field": "rf.REMARK", "severity": "高", "issue_id": "x"}]},
                "orders": {"WO-1": {}, "WO-2": {}}}
    baseline_issues = [
        {"working_order_code": code, "rule_id": "RF_RANGE_OUT_OF_SPEC", "rf_table": TABLE,
         "rf_field": "GYCHECKVALUE", "field": "rf.RF_W_GASEOUSCHECK_CO.GYCHECKVALUE", "severity": "高"}
        for code in ("WO-1", "WO-2")
    ]
    cases = build_rule_cases(snapshot, baseline_issues)
    assert all(case["stage"] == RULE_STAGE and case["scope"] == "rule_field" for case in cases)
    keys = {rule_case_key(case) for case in cases}
    assert ("WO-1", "RF_RANGE_OUT_OF_SPEC", TABLE, "GYCHECKVALUE") in keys
    assert ("WO-2", "RF_RANGE_OUT_OF_SPEC", TABLE, "GYCHECKVALUE") in keys
    assert ("WO-1", "RF_CALIBRATION_DATE_EXPIRED", "", "REMARK") in keys
    assert len(cases) == len(keys)


def test_rule_cases_keep_history_of_frozen_orders_only():
    """回归（2026-12-21 部署机）：按 order_codes 冻结子集后，历史问题键仍取自整份最终清单。
    未纳入冻结的工单不会被重跑，其历史问题却进了固定集合并一律记成「规则未报」，
    7 单的实验因此出现 36 例假移除。"""
    snapshot = {"final": {"items": [
        {"working_order_code": "WO-1", "rule_id": "RF_CALIBRATION_DATE_EXPIRED", "field": "rf.REMARK",
         "severity": "高", "issue_id": "x"},
        {"working_order_code": "WO-9", "rule_id": "RF_CALIBRATION_DATE_EXPIRED", "field": "rf.REMARK",
         "severity": "高", "issue_id": "not-frozen"}]},
        "orders": {"WO-1": {}, "WO-2": {}}}
    baseline_issues = [{"working_order_code": "WO-2", "rule_id": "RF_RANGE_OUT_OF_SPEC", "rf_table": TABLE,
                        "rf_field": "GYCHECKVALUE", "field": "rf.RF_W_GASEOUSCHECK_CO.GYCHECKVALUE", "severity": "高"}]
    cases = build_rule_cases(snapshot, baseline_issues)
    keys = {rule_case_key(case) for case in cases}
    assert {key[0] for key in keys} == {"WO-1", "WO-2"}
    assert ("WO-1", "RF_CALIBRATION_DATE_EXPIRED", "", "REMARK") in keys
    assert ("WO-9", "RF_CALIBRATION_DATE_EXPIRED", "", "REMARK") not in keys


def test_rule_case_key_keeps_table_when_only_field_path_is_given():
    # 历史清单条目只有 field 路径：表名与字段都要从路径里取，且与基准输出的键一致。
    from_history = rule_case_key({"working_order_code": "WO-1", "rule_id": "R",
                                  "field": "rf.RF_W_GASEOUSCHECK_CO.GYCHECKVALUE"})
    from_replay = rule_case_key({"working_order_code": "WO-1", "rule_id": "R", "rf_table": TABLE,
                                 "rf_field": "GYCHECKVALUE"})
    assert from_history == from_replay == ("WO-1", "R", TABLE, "GYCHECKVALUE")


def test_rule_outputs_mark_hit_miss_and_failure():
    cases = [make_case(RULE_STAGE, code, "rule_field", rule_id="RF_RANGE_OUT_OF_SPEC", table=TABLE, field="GYCHECKVALUE")
             for code in ("WO-1", "WO-2", "WO-3")]
    issues = [{"working_order_code": "WO-1", "rule_id": "RF_RANGE_OUT_OF_SPEC", "rf_table": TABLE,
               "rf_field": "GYCHECKVALUE", "message": "越界"}]
    outputs = rule_outputs(cases, issues, {"WO-3": "boom"})
    assert outputs[cases[0]["id"]]["prediction"] == "issue"
    assert outputs[cases[1]["id"]]["prediction"] == "no_issue"
    assert outputs[cases[2]["id"]]["prediction"] == "failed"
    # 固定集合之外的新问题单列，不能算作集合内某条案例的命中。
    extra = [{"working_order_code": "WO-9", "rule_id": "RF_NO_DEVICE_WITHOUT_REMARK", "rf_table": "X", "rf_field": "Y"}]
    assert additional_rule_issues(cases, extra) == extra
    assert additional_rule_issues(cases, issues) == []


def test_rule_stage_schema_and_stage_constant():
    from app.tools.guangdong.ops_audit_evaluation import GuangdongOpsAuditEvaluationTool

    props = GuangdongOpsAuditEvaluationTool().get_function_schema()["parameters"]["properties"]
    assert RULE_STAGE in props["stage"]["enum"]
    assert {"config_files", "config_changes", "code_worktree"} <= set(props)


def test_candidate_config_patch_touches_only_named_file(tmp_path, monkeypatch):
    from app.services.ops_audit import config as config_module
    from app.tools.guangdong import ops_audit_evaluation as evaluation

    config_dir = tmp_path / "configs"
    config_dir.mkdir()
    (config_dir / "rf_range_profiles.yaml").write_text(
        "co_weekly_check_profiles:\n  RF_W_GASEOUSCHECK_CO:\n    fields: []\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_DIR", config_dir)
    candidate = evaluation._rule_candidate_config({}, {
        "config_changes": [{"path": ["rf_range_profiles.yaml", "co_weekly_check_profiles",
                                     "RF_W_GASEOUSCHECK_CO", "fields"], "value": [{"field": "X"}]}]}, "candidate")
    assert "- field: X" in candidate["files"]["rf_range_profiles.yaml"]
    assert candidate["baseline_origin"] == "deployment_current"
    with pytest.raises(ValueError, match="不允许替换"):
        evaluation._rule_candidate_config({}, {"config_files": {"../secret.yaml": "x"}}, "candidate")
    with pytest.raises(ValueError, match="基准实验"):
        evaluation._rule_candidate_config({}, {"config_files": {"rf_range_profiles.yaml": "x"}}, "baseline")


def test_registered_worktree_guard(monkeypatch):
    from app.tools.guangdong import ops_audit_evaluation as evaluation
    from app.utils.path_config import PROJECT_ROOT

    assert evaluation._registered_worktree(None) is None
    assert evaluation._registered_worktree(str(PROJECT_ROOT)) == PROJECT_ROOT.resolve()
    monkeypatch.setattr(evaluation, "_registered_worktrees", lambda: {PROJECT_ROOT.resolve()})
    with pytest.raises(ValueError, match="已登记"):
        evaluation._registered_worktree("M:\\some\\other\\place")
    # 已登记但目录结构不对：优先报结构问题，给出可执行的修复建议。
    nested = PROJECT_ROOT / "backend" / "app" / "tools"
    monkeypatch.setattr(evaluation, "_registered_worktrees", lambda: {nested.resolve()})
    with pytest.raises(ValueError, match="backend/app"):
        evaluation._registered_worktree(str(nested))


def test_runner_keeps_inherited_pythonpath(monkeypatch):
    """回归（2026-12-22 部署机）：worker 用基础解释器加 PYTHONPATH 指向环境 site-packages 启动。
    子进程若把 PYTHONPATH 整个覆盖成 backend，就找不到只装在环境里的 pyodbc 等依赖，
    规则阶段作业一律以「重跑失败：failed」收场，且看不出原因。"""
    import json
    import os
    import subprocess

    seen = {}

    def fake_run(args, *, cwd, env, capture_output, text, timeout):
        seen["pythonpath"] = env["PYTHONPATH"]
        with open(args[-1], encoding="utf-8") as stream:
            result_path = json.load(stream)["result_path"]
        with open(result_path, "w", encoding="utf-8") as stream:
            stream.write(json.dumps({"status": "ok", "issues": []}))
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setenv("PYTHONPATH", "site-packages-A;;site-packages-B")
    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    assert runner.run_subprocess(runner.ReplayRequest(dataset={"orders": []})).ok
    assert seen["pythonpath"].split(os.pathsep) == [
        str(runner._default_backend_root()), "site-packages-A", "site-packages-B"]


def test_runner_failure_keeps_cause_out_of_code_versions(monkeypatch):
    """子进程没写出结果时，失败原因放进 error 供调用方写进错误信息，不冒充代码版本。"""
    import subprocess

    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 1, stdout="", stderr="Traceback (most recent call last):\nModuleNotFoundError: No module named 'pyodbc'"))
    result = runner.run_subprocess(runner.ReplayRequest(dataset={"orders": []}))
    assert result.status == "failed" and not result.ok
    assert result.code_versions == {}
    assert result.error == {"error": "ModuleNotFoundError: No module named 'pyodbc'"}
    assert "pyodbc" in result.describe()


def test_runner_removes_its_runtime_dir(monkeypatch, tmp_path):
    """回归（部署机）：回放目录只有创建没有删除，9 天在系统临时目录累计 248 个、163 MB。
    成功、失败两条路径读完结果后都要删。"""
    import json
    import subprocess
    import tempfile
    from pathlib import Path

    runtime_root = tmp_path / "runtime"

    def runtime_dir():
        runtime_root.mkdir(exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="ops-audit-replay-", dir=runtime_root))

    def fake_run(args, *, cwd, env, capture_output, text, timeout):
        with open(args[-1], encoding="utf-8") as stream:
            result_path = json.load(stream)["result_path"]
        with open(result_path, "w", encoding="utf-8") as stream:
            stream.write(json.dumps({"status": "ok", "issues": []}))
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(runner, "_runtime_dir", runtime_dir)
    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    assert runner.run_subprocess(runner.ReplayRequest(dataset={"orders": []})).ok
    assert list(runtime_root.iterdir()) == []

    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 1, stdout="", stderr="boom"))
    result = runner.run_subprocess(runner.ReplayRequest(dataset={"orders": []}))
    assert result.status == "failed" and list(runtime_root.iterdir()) == []
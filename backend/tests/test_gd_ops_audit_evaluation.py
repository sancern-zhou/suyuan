from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.tools.guangdong.ops_audit_evaluation import GuangdongOpsAuditEvaluationTool, _metric, _orders


def test_orders_accepts_source_working_order_code():
    assert _orders({"orders": [{"WORKINGORDERCODE": "WO-1"}]}) == {
        "WO-1": {"WORKINGORDERCODE": "WO-1"}
    }


def test_metric_does_not_treat_unknown_as_negative():
    values = _metric({"a": {"label": "issue"}, "b": {"label": "no_issue"}, "c": {"label": "unknown"}},
                     {"a": "issue", "b": "issue", "c": "no_issue"})
    assert (values["tp"], values["fp"], values["unknown"], values["accuracy"]) == (1, 1, 1, 0.5)


def test_store_rejects_global_owner():
    from app.tools.guangdong.ops_audit_evaluation import _store

    with pytest.raises(ValueError, match="登录用户"):
        _store(SimpleNamespace(user_identifier="global"))


def test_tool_schema_exposes_evaluation_actions():
    schema = GuangdongOpsAuditEvaluationTool().get_function_schema()
    assert schema["name"] == "gd_ops_audit_evaluation"
    assert set(schema["parameters"]["properties"]["action"]["enum"]) >= {
        "freeze", "read", "cases", "verify", "label", "score", "run", "job", "cancel", "result", "trace", "compare", "list"
    }


@pytest.fixture
def frozen_audit(tmp_path, monkeypatch):
    from app.agent.evaluation.jobs import EvaluationJobs
    from app.services.ops_audit.evaluation_replay import freeze_original_audit
    from app.services.ops_audit.rules.rf_range_rules import RANGE_PROFILES
    from app.tools.guangdong import ops_audit_evaluation as module

    monkeypatch.setattr(module, "get_data_registry", lambda: tmp_path)
    queue = EvaluationJobs(tmp_path / "evaluations")
    monkeypatch.setattr(module, "get_evaluation_jobs", lambda: queue)
    context = SimpleNamespace(user_identifier="u-1", session_id="s-1")
    folder = tmp_path / "sessions" / "agent_session_s-1" / "data"
    folder.mkdir(parents=True)
    profiles = deepcopy(RANGE_PROFILES)
    field = profiles["co_weekly_check_profiles"]["RF_W_GASEOUSCHECK_CO"]["fields"][0]
    spec = field["ranges"]["API"]
    value = spec["max"] + 100
    dataset = {"orders": [{"WORKINGORDERCODE": code} for code in ("A", "B", "C")],
               "rf_forms": {"RF_W_GASEOUSCHECK_CO": [
                   {"WORKINGORDERCODE": code, "DEVICEBRAND": "API", "POLLUTANTTYPE": "CO", "RFWGASEOUSCHECKID": f"{code}-1",
                    field["field"]: f'{amount} {spec["unit"]}'}
                   for code, amount in (("A", value), ("B", value), ("C", spec["min"]))]},
               "coverage": {"status": "complete"}}
    path = freeze_original_audit(folder, dataset=dataset,
        audit={"records": [{"working_order_code": code} for code in ("A", "B", "C")]},
        final={"items": []}, semantic={}, report_input={},
        source_execution={"session_id": "s-1", "run_id": "audit-run"})
    return module, queue, context, path, dataset, profiles, field, value


async def _call(context, action, **kwargs):
    result = await GuangdongOpsAuditEvaluationTool().execute(context=context, action=action, **kwargs)
    assert result["success"], result
    return result["data"]


async def _complete(module, queue, context, job):
    assert job["status"] == "queued"
    finished = await queue.poll_once(module.PROJECT_ID, {module.JOB_KIND: module.run_audit_evaluation_job})
    assert finished.status == "completed", finished
    response = await _call(context, "job", job_id=job["job_id"])
    assert response["progress"] == 100
    return response["result"]["run_id"]


@pytest.mark.asyncio
async def test_frozen_audit_range_comparison(frozen_audit):
    module, queue, context, path, dataset, profiles, field, value = frozen_audit
    frozen = await _call(context, "freeze", audit_path=str(path), name="RF 回归")
    assert frozen["source_trace"]["run_id"] == "audit-run"
    dataset_id = frozen["dataset_id"]
    for code, truth in (("A", "no_issue"), ("B", "issue")):
        page = await _call(context, "cases", dataset_id=dataset_id, order_code=code,
                           stage="rf_weekly_range", limit=100)
        case = next(case for case in page["items"] if case["field"] == field["field"])
        labeled = await _call(context, "label", dataset_id=dataset_id, case_id=case["id"], label=truth,
                              evidence=[f'{code}.rf_forms.RF_W_GASEOUSCHECK_CO.0.{field["field"]}'],
                              note="synthetic independent verdict", standard_ref="fixture specification", cause="rule_scope")
        dataset_id = labeled["dataset_id"]
    baseline_job = await _call(context, "run", dataset_id=dataset_id, variant="baseline")
    baseline = await _complete(module, queue, context, baseline_job)
    candidate_job = await _call(
        context, "run", dataset_id=baseline_job["dataset_id"], variant="candidate",
        profile_changes=[{"path": ["co_weekly_check_profiles", "RF_W_GASEOUSCHECK_CO",
                                   "fields", 0, "ranges", "API", "max"], "value": value + 1}],
    )
    assert candidate_job["dataset_id"] == baseline_job["dataset_id"]
    assert field["ranges"]["API"]["max"] == value - 100
    candidate = await _complete(module, queue, context, candidate_job)
    comparison = (await _call(context, "compare", baseline_run_id=baseline, candidate_run_id=candidate))["comparison"]
    assert comparison["paired_count"] == 2
    assert comparison["baseline"]["fp"] == 1 and comparison["baseline"]["tp"] == 1
    assert comparison["candidate"]["tn"] == 1 and comparison["candidate"]["fn"] == 1
    assert comparison["candidate"]["precision"] is None
    assert comparison["baseline_full"]["unknown"] > 0
    assert len(comparison["changes"]["new_false_negatives"]) == 1
    no_profile = deepcopy(profiles)
    no_profile["co_weekly_check_profiles"]["RF_W_GASEOUSCHECK_CO"]["fields"] = []
    job = await _call(context, "run", dataset_id=dataset_id, variant="candidate", profiles=no_profile)
    candidate_without_coverage = await _complete(module, queue, context, job)
    result = (await _call(context, "compare", baseline_run_id=baseline, candidate_run_id=candidate_without_coverage))["comparison"]
    assert result["paired_count"] == 0
    assert result["coverage_changed"] and len(result["changes"]["lost_coverage"]) >= 2
    assert result["candidate_full"]["unsupported"] == 2
    assert result["candidate"]["accuracy"] is None
    details = await _call(context, "result", run_id=baseline, order_code="A")
    assert details["manifest"]["evaluator"]["version"] == "2"
    assert details["manifest"]["source_trace"]["run_id"] == "audit-run"
    assert details["manifest"]["output_stage"] == "rf_weekly_range"
    assert details["manifest"]["versions"]["code"]["range_checker"]
    assert "new_false_negatives" in comparison["review_blockers"]
    assert "coverage_decreased" in result["review_blockers"]
    assert len(comparison["changes"]["high_risk_new_false_negatives"]) == 1
    jobs = await _call(context, "jobs")
    assert jobs["total"] == 3
    assert all(item["status"] == "completed" for item in jobs["items"])


@pytest.mark.asyncio
async def test_source_verification_and_historical_scoring(frozen_audit, monkeypatch):
    from app.services import ops_work_order_audit_engine as engine, model_trajectory

    module, queue, context, path, dataset, profiles, field, value = frozen_audit
    frozen = await _call(context, "freeze", audit_path=str(path), order_codes=["B"])
    captured = {}

    def fetch(filters, **kwargs):
        captured["codes"] = filters.working_order_codes
        captured.update(kwargs)
        current = deepcopy(dataset)
        current["orders"] = [row for row in current["orders"] if row["WORKINGORDERCODE"] == "B"]
        current["rf_forms"]["RF_W_GASEOUSCHECK_CO"][1][field["field"]] = "1 mV"
        return current

    monkeypatch.setattr(engine, "fetch_dataset", fetch)
    checked = await _call(context, "verify", dataset_id=frozen["dataset_id"], order_code="B")
    assert captured["codes"] == ["B"] and captured["dims_source"] == "source"
    assert checked["status"] == "changed" and "rf_forms" in checked["changed_sections"]
    current = await _call(context, "read", dataset_id=frozen["dataset_id"], order_code="B",
                         field=f'rf_forms.RF_W_GASEOUSCHECK_CO.0.{field["field"]}', verification_id=checked["verification_id"])
    assert current["value"] == "1 mV"
    labeled = await _call(context, "label", dataset_id=frozen["dataset_id"], order_code="B", label="issue",
                          scope="rule", category="RF_RANGE_OUT_OF_SPEC",
                          evidence=[f'B.rf_forms.RF_W_GASEOUSCHECK_CO.0.{field["field"]}'],
                          note="fixture historical abnormal value", standard_ref="fixture specification",
                          cause="data_drift", verification_id=checked["verification_id"],
                          current_evidence=[f'B.rf_forms.RF_W_GASEOUSCHECK_CO.0.{field["field"]}'])
    job = await _call(context, "score", dataset_id=labeled["dataset_id"])
    run = await _complete(module, queue, context, job)
    result = await _call(context, "result", run_id=run)
    assert result["manifest"]["target"]["kind"] == "task_result"
    assert result["metrics_by_scope"]["rule"]["fn"] == 1
    assert result["metrics_by_scope"]["order"]["unknown"] == 1
    trace_store = model_trajectory.ModelTrajectoryStore(path.parent / "test-trajectories")
    trace_store.write({"session_id": "s-1", "root_session_id": "s-1", "request_id": "request-a",
                       "run_id": "audit-run", "status": "completed", "model": "fixture", "response": {"usage": {"input_tokens": 3}}})
    trace_store.write({"session_id": "s-1", "root_session_id": "s-1", "request_id": "request-b",
                       "run_id": "other-run", "status": "completed"})
    monkeypatch.setattr(model_trajectory, "ModelTrajectoryStore", lambda: trace_store)
    linked = await _call(context, "trace", dataset_id=labeled["dataset_id"])
    assert [record["request_id"] for record in linked["records"]] == ["request-a"]
    foreign = SimpleNamespace(user_identifier="other", session_id="s-2")
    denied = await GuangdongOpsAuditEvaluationTool().execute(context=foreign, action="job", job_id=job["job_id"])
    assert denied["success"] is False


def test_evidence_identity_matches_reordered_rows_by_primary_key():
    from app.tools.guangdong.ops_audit_eval_cases import evidence_identity
    from app.tools.guangdong.ops_audit_evaluation import _section_digest

    table = "RF_W_GASEOUSCHECK_CO"
    original = {"rf_forms": {table: [
        {"RFWGASEOUSCHECKID": 1, "GYCHECKVALUE": "3000 mV"},
        {"RFWGASEOUSCHECKID": 2, "GYCHECKVALUE": "3200 mV"},
    ]}}
    current = {"rf_forms": {table: list(reversed(deepcopy(original["rf_forms"][table])))}}
    assert _section_digest(original["rf_forms"], unordered_rows=True) == _section_digest(current["rf_forms"], unordered_rows=True)
    first = f"A.rf_forms.{table}.0.GYCHECKVALUE"
    second = f"A.rf_forms.{table}.1.GYCHECKVALUE"
    assert evidence_identity(original, "A", first) == evidence_identity(current, "A", second)
    assert evidence_identity(original, "A", first) != evidence_identity(current, "A", first)
    current["rf_forms"][table][0]["RFWGASEOUSCHECKID"] = 1
    assert evidence_identity(current, "A", second) is None


@pytest.mark.asyncio
async def test_candidate_profile_validation_and_worker_registration(frozen_audit):
    from app.agent.evaluation.jobs import _handlers
    from app.project_config.loader import load_project_context
    from app.tools import create_global_tool_registry

    module, queue, context, path, _, _, _, _ = frozen_audit
    registry = create_global_tool_registry(load_project_context("guangdong"))
    assert registry.get_tool("gd_ops_audit_evaluation") is not None
    assert _handlers[module.PROJECT_ID][module.JOB_KIND] is module.run_audit_evaluation_job
    frozen = await _call(context, "freeze", audit_path=str(path))
    invalid = await registry.get_tool("gd_ops_audit_evaluation").execute(
        context=context, action="run", dataset_id=frozen["dataset_id"], variant="candidate",
        profile_changes=[{"path": ["co_weekly_check_profiles", "RF_W_GASEOUSCHECK_CO", "fields", 0, "ranges", "API", "max"], "value": -1}],
    )
    assert not invalid["success"]
    assert (await _call(context, "jobs"))["total"] == 0
    queued = await _call(context, "score", dataset_id=frozen["dataset_id"])
    cancelled = await _call(context, "cancel", job_id=queued["job_id"])
    assert cancelled["status"] == "cancelled"
    assert await queue.poll_once(module.PROJECT_ID, _handlers[module.PROJECT_ID]) is None


def test_legacy_snapshot_scores_negative_samples_when_coverage_is_complete():
    """2026-12-09 真实验收回归：legacy 导入但数据完整时，未报工单必须判为 no_issue。

    真实环境的历史审核工件全部走 legacy 导入路径，没有 original_audit_* 快照。
    修复前 `complete` 硬绑 `not legacy`，导致负样本一律 unsupported、召回率无法
    计算。完整性应由数据本身（coverage + 非视觉规则开关 + 逐单覆盖）判定。
    """
    from app.tools.guangdong.ops_audit_eval_cases import build_cases, historical_outputs

    snapshot = {
        "legacy": True,
        "dataset": {"coverage": {"status": "complete", "failed_tables": [], "empty_tables": ["RF_X"]}},
        "audit_options": {"enable_non_visual": True},
        "original_audit": {"records": [{"working_order_code": "WO-A"}, {"working_order_code": "WO-B"}]},
        "final": {"items": []},
        "orders": {"WO-A": {"rf_forms": {}}, "WO-B": {"rf_forms": {}}},
    }
    cases = build_cases(snapshot)
    outputs = historical_outputs(cases, snapshot)

    by_order = {}
    for case in cases:
        if case["scope"] == "order":
            by_order[case["order_code"]] = outputs[case["id"]]
    assert by_order["WO-A"]["prediction"] == "no_issue"
    assert by_order["WO-A"]["reason"] == "not_reported_in_complete_output"
    assert by_order["WO-B"]["prediction"] == "no_issue"


def test_legacy_snapshot_without_coverage_still_unsupported():
    """coverage 不完整的 legacy 工件不得放宽：仍判 unsupported。"""
    from app.tools.guangdong.ops_audit_eval_cases import build_cases, historical_outputs

    snapshot = {
        "legacy": True,
        "dataset": {"coverage": {"status": "incomplete", "failed_tables": ["RF_Y"]}},
        "audit_options": {"enable_non_visual": True},
        "original_audit": {"records": [{"working_order_code": "WO-A"}]},
        "final": {"items": []},
        "orders": {"WO-A": {"rf_forms": {}}},
    }
    cases = build_cases(snapshot)
    outputs = historical_outputs(cases, snapshot)
    order_cases = [c for c in cases if c["scope"] == "order"]
    assert order_cases
    for case in order_cases:
        assert outputs[case["id"]]["prediction"] == "unsupported"


def test_uncovered_order_is_not_scored_as_no_issue():
    """逐单未覆盖时即便整体 coverage 完整也不能判 no_issue（逐单把关）。"""
    from app.tools.guangdong.ops_audit_eval_cases import build_cases, historical_outputs

    snapshot = {
        "legacy": True,
        "dataset": {"coverage": {"status": "complete", "failed_tables": []}},
        "audit_options": {"enable_non_visual": True},
        # 只覆盖 WO-A，WO-B 无审核记录
        "original_audit": {"records": [{"working_order_code": "WO-A"}]},
        "final": {"items": []},
        "orders": {"WO-A": {"rf_forms": {}}, "WO-B": {"rf_forms": {}}},
    }
    cases = build_cases(snapshot)
    outputs = historical_outputs(cases, snapshot)
    by_order = {c["order_code"]: outputs[c["id"]] for c in cases if c["scope"] == "order"}
    assert by_order.get("WO-A", {}).get("prediction") == "no_issue"
    # WO-B 若出现在案例里，必须是 unsupported
    if "WO-B" in by_order:
        assert by_order["WO-B"]["prediction"] == "unsupported"

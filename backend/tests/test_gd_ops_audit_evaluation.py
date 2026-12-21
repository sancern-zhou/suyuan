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


class _FakeProfileStore:
    """量程计划变化核对的存储替身：只提供 profile 读取。"""

    def __init__(self, rows):
        self._rows = rows

    def get(self, kind, artifact_id):
        return self._rows[(kind, artifact_id)]


def _profile_row(profiles, declared):
    return {"profiles": profiles, "declared_changes": declared}


def test_range_planned_change_verification_matrix():
    """计划变化逐项核对：同配置复现、单/多阈值声明一致可归因；缺配置、跨分节、
    声明与实际不符、整体覆盖未声明路径 → 不可归因并列明 ID。"""
    from app.tools.guangdong.ops_audit_evaluation import _range_planned_changes

    section = "co_weekly_check_profiles"
    table = "RF_W_GASEOUSCHECK_CO"
    base_profiles = {section: {table: {"fields": [
        {"field": "SO2_CONC", "ranges": {"API": {"min": 0, "max": 100}}},
        {"field": "NOX_CONC", "ranges": {"API": {"min": 0, "max": 120}}},
    ]}}}
    path_max = [section, table, "fields", 0, "ranges", "API", "max"]
    path_min = [section, table, "fields", 0, "ranges", "API", "min"]
    left = {"profile_id": "p1", "profiles_sha256": "sha-base"}

    # 同配置：无实际差异 → 复现检查，不标未验证。
    store = _FakeProfileStore({("profile", "p1"): _profile_row(base_profiles, None),
                               ("profile", "p2"): _profile_row(deepcopy(base_profiles), [])})
    planned, unverified = _range_planned_changes(
        store, left, {"profile_id": "p2", "profiles_sha256": "sha-base"})
    assert planned == [] and unverified == []

    def candidate(declared, edits):
        profiles = deepcopy(base_profiles)
        for path, value in edits:
            node = profiles
            for key in path[:-1]:
                node = node[int(key)] if isinstance(key, str) and key.isdigit() else node[key]
            node[path[-1]] = value
        store = _FakeProfileStore({("profile", "p1"): _profile_row(base_profiles, None),
                                   ("profile", "p2"): _profile_row(profiles, declared)})
        return store

    # 单阈值：声明与实际一致 → 可归因（记录旧值/新值与生效摘要）。
    store = candidate([path_max], [(path_max, 110)])
    planned, unverified = _range_planned_changes(
        store, left, {"profile_id": "p2", "profiles_sha256": "sha-cand"})
    assert unverified == [] and planned[0]["item"] == "range_threshold"
    assert planned[0]["applied"] is True and planned[0]["change_count"] == 1
    change = planned[0]["changes"][0]
    assert change["path"] == [str(part) for part in path_max]
    assert (change["baseline"], change["candidate"]) == (100, 110)

    # 多阈值：声明两条与实际一致 → 可归因（逐条列出）。
    store = candidate([path_max, path_min], [(path_max, 110), (path_min, -10)])
    planned, unverified = _range_planned_changes(
        store, left, {"profile_id": "p2", "profiles_sha256": "sha-cand"})
    assert unverified == [] and planned[0]["change_count"] == 2

    # 多阈值但只声明一条 → 不可归因，列明未声明的差异路径。
    store = candidate([path_max], [(path_max, 110), (path_min, -10)])
    planned, unverified = _range_planned_changes(
        store, left, {"profile_id": "p2", "profiles_sha256": "sha-cand"})
    assert planned is None and "ranges/API/min" in unverified[0]

    # 整体覆盖（未声明路径）但有实际差异 → 不可归因。
    store = candidate([], [(path_max, 110)])
    planned, unverified = _range_planned_changes(
        store, left, {"profile_id": "p2", "profiles_sha256": "sha-cand"})
    assert planned is None and "ranges/API/max" in unverified[0]

    # 缺 profile 产物 → 不可归因（profile_missing），不得当作空计划复现。
    store = _FakeProfileStore({("profile", "p1"): _profile_row(base_profiles, None)})
    planned, unverified = _range_planned_changes(
        store, left, {"profile_id": None, "profiles_sha256": "sha-cand"})
    assert planned is None and unverified == ["profile_missing"]

    # 跨分节（非周检量程分节出现差异）→ 不可归因。
    tampered = deepcopy(base_profiles)
    tampered["brand_aliases"] = {"LD": ["LD-X"]}
    store = _FakeProfileStore({("profile", "p1"): _profile_row(base_profiles, None),
                               ("profile", "p2"): _profile_row(tampered, [path_max])})
    planned, unverified = _range_planned_changes(
        store, left, {"profile_id": "p2", "profiles_sha256": "sha-cand"})
    assert planned is None and any("brand_aliases" in item for item in unverified)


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
    # 共享差异报告（main 合入后出现；未合入时必须显式阻断而非静默缺席）。
    shared = comparison.get("shared_report")
    if shared is None:
        assert any("shared_report" in blocker for blocker in comparison["review_blockers"])
    else:
        assert shared["experiment"]["scenario"] == "gd_ops_audit_rf_weekly_range"
        planned = shared["experiment"]["planned_changes"][0]
        assert planned["item"] == "range_threshold"
        assert planned["applied"] is True
        # 计划变化记录实际变动字段与旧值/新值（夹具：冻结基线 max=value-100，候选改到 value+1）。
        change = planned["changes"][0]
        assert change["path"][-1] == "max"
        assert change["baseline"] == value - 100 and change["candidate"] == value + 1
        assert shared["business_changes"]["metric"] == "correct"
        # comparison 直接使用 A 的 compare_runs 结果：配对均值、四态与逐例差值可回查。
        # FP 修复（+1）与新增 FN（−1）配对均值相互抵消，但逐例关系与差值保留。
        assert shared["comparison"]["baseline"]["correct"] == 0.5
        assert shared["comparison"]["candidate"]["correct"] == 0.5
        assert shared["comparison"]["deltas"]["correct"] == 0.0
        assert shared["comparison"]["mean_comparison"] == "paired_means"
        paired_rows = [row for row in shared["comparison"]["cases"]
                       if row["relation"] == "paired"]
        assert {row["metric_deltas"]["correct"] for row in paired_rows} == {-1.0, 1.0}
        # 新增漏报（高风险）在待复核列明 ID；正常 paired 不进 review。
        review_kinds = {item["kind"]: item["case_ids"] for item in shared["review"]}
        assert review_kinds.get("new_false_negatives"), "新增漏报必须列明案例 ID"
        assert review_kinds.get("high_risk_new_false_negatives") == \
            review_kinds["new_false_negatives"]
        assert "paired" not in review_kinds
        # 逐例证据映射：表行定位 + 标签来源可回查。
        row_with_evidence = next(row for row in shared["cases"] if row["evidence"])
        assert row_with_evidence["evidence"]["order_code"]
        assert row_with_evidence["evidence"]["field"]
        assert row_with_evidence["evidence"]["label_source"]
        # 阈值放宽：原误报（FP）修复，同时该字段按新阈值不再是阳性命中。
        assert shared["cases"][0]["baseline_output"].get("prediction") is not None
        changed = {row["case_id"]: row["business_change"] for row in shared["cases"]}
        assert any(value is not None for value in changed.values())
    shared_without = result.get("shared_report")
    if shared_without is not None:
        # 整体覆盖候选未声明具体路径：计划变化无法归因 → 报告显式不可比（不给正式修复结论）。
        assert shared_without["experiment"]["comparable"] is False
        assert "shared_report_planned_change_unverified" in \
            shared_without["experiment"]["not_comparable_reasons"]
        review_kinds = {item["kind"]: item["case_ids"] for item in shared_without["review"]}
        assert review_kinds.get("shared_report_planned_change_unverified"), \
            "未声明的差异路径必须列明 ID"
        assert review_kinds.get("lost_coverage"), "范围外失去覆盖必须进入待复核"
        assert all(row["relation"] == "unscored_both" or row["relation"] == "lost_scoring"
                   for row in shared_without["cases"])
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


def test_whole_order_evidence_is_recorded_as_digest():
    """整单引用：解析为整张工单，标签里只记内容指纹，且不作为漂移归因的字段身份。"""
    from app.tools.guangdong import ops_audit_evaluation as evaluation
    from app.tools.guangdong.ops_audit_eval_cases import (
        FINAL_STAGE, evidence_identity, evidence_value, make_case, order_root_path,
    )

    order = {"WORKINGORDERCODE": "A", "rf_forms": {"RF_W_GASEOUSCHECK_CO": [{"GYCHECKVALUE": "3000 mV"}]}}
    assert evidence_value(order, "A", order_root_path("A")) is order
    assert evidence_identity(order, "A", order_root_path("A")) is None
    case = make_case(FINAL_STAGE, "A", "rule", rule_id="RF_PM_TAPE_USAGE_INVALID")
    evaluation._apply_label(SimpleNamespace(owner_id="u-1"), None, {"snapshot_id": "s"}, {"orders": {"A": order}}, case, {
        "label": "issue", "cause": "new_rule", "evidence": [order_root_path("A")],
        "note": "整单判定", "standard_ref": "规范"})
    assert case["label"]["evidence"] == [
        {"path": "A", "value": {"sha256": evaluation._digest(order)}, "source": "original_snapshot"}]


def test_materialize_case_rebuilds_on_demand_case():
    """规则级抽样案例标注前不在数据集里：详情与判定都靠清单里的标识原样重建出同一个案例 ID。"""
    from app.tools.guangdong.ops_audit_eval_cases import FINAL_STAGE, make_case
    from app.tools.guangdong.ops_audit_eval_labeling import materialize_case

    case = make_case(FINAL_STAGE, "A", "rule", rule_id="RF_PM_TAPE_USAGE_INVALID")
    view = {key: case[key] for key in ("id", "stage", "scope", "rule_id", "order_code")}
    assert materialize_case(view)["id"] == case["id"]
    assert materialize_case({**view, "rule_id": "RF_OTHER"}) is None
    assert materialize_case({"id": "x", "stage": FINAL_STAGE}) is None


def test_only_agent_verdicts_must_cite_standard_and_note():
    """规范依据与判定说明只约束 Agent 提交的判定；人的判定本身即依据。证据路径对两边都是硬要求。"""
    from app.tools.guangdong import ops_audit_evaluation as evaluation
    from app.tools.guangdong.ops_audit_eval_cases import FINAL_STAGE, make_case

    store, dataset, snapshot = SimpleNamespace(owner_id="u-1"), {"snapshot_id": "s"}, {"orders": {"A": {"WORKINGORDERCODE": "A"}}}
    args = {"label": "issue", "cause": "none", "evidence": ["A"], "note": "", "standard_ref": ""}
    with pytest.raises(ValueError, match="业务规范依据"):
        evaluation._apply_label(store, None, dataset, snapshot, make_case(FINAL_STAGE, "A", "order"), args)
    case = make_case(FINAL_STAGE, "A", "order")
    evaluation._apply_label(store, None, dataset, snapshot, case, args, reviewer={"user_id": "u-1"})
    assert case["label"]["label"] == "issue" and case["label"]["source"] == "human_feedback"
    with pytest.raises(ValueError, match="证据路径"):
        evaluation._apply_label(store, None, dataset, snapshot, make_case(FINAL_STAGE, "A", "order"),
                                {**args, "evidence": []}, reviewer={"user_id": "u-1"})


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


def test_scheduled_snapshot_beyond_windows_max_path_is_listed_and_frozen(tmp_path, monkeypatch):
    """回归（2026-12-21 部署机）：执行目录加 64 位内容哈希后快照路径 267 字符，超过 Windows
    MAX_PATH(260)。此前存在性判断和读取直接用普通路径，原生快照被当成不存在：executions 只
    给出 legacy 导入参数，freeze 报「任务审核工件不存在」，冻结因此丢掉审核时的代码指纹。"""
    import json
    import os
    from datetime import datetime, timezone
    from hashlib import sha256
    from pathlib import Path

    from app.agent.evaluation import EvaluationStore
    from app.auth.models import CurrentUser
    from app.services.ops_audit.evaluation_replay import _long_path
    from app.tools.guangdong import ops_audit_evaluation as module

    task_id = "gd_routine_work_order_audit"
    base = tmp_path / "scheduled_tasks" / "executions" / task_id
    # 目录保持在上限内、只让文件名越界，与部署机一致；按临时目录长度补齐执行 ID。
    execution_id = "exec_" + "x" * max(12, 300 - len(str(base)) - 1 - len("ops_audit") - 1 - 84 - len("exec_"))
    directory = base / execution_id / "ops_audit"
    dataset = {"orders": [{"WORKINGORDERCODE": "WO-1"}], "rf_forms": {}, "coverage": {"status": "complete"}}
    package = {"dataset": dataset, "audit": {"records": [{"working_order_code": "WO-1"}]}, "final": {"items": []},
               "semantic": {}, "report_input": {}, "range_profiles": None, "code_versions": {"audit_engine": "v1"},
               "source_execution": {"session_id": "s-1", "task_id": task_id, "execution_id": execution_id}}
    raw = json.dumps(package, ensure_ascii=False).encode("utf-8")
    path = directory / f"original_audit_{sha256(raw).hexdigest()}.json"
    os.makedirs(_long_path(directory), exist_ok=True)
    Path(_long_path(path)).write_bytes(raw)
    assert len(str(path)) > 260

    task = SimpleNamespace(task_id=task_id, owner_user_id="system", created_by="user",
                           workspace_entry=SimpleNamespace(enabled=True), broadcast_enabled=False, target_user_ids=[])
    execution = SimpleNamespace(execution_id=execution_id, task_id=task_id, session_id="s-1",
                                completed_at=datetime.now(timezone.utc), status="success")
    service = SimpleNamespace(get_task=lambda value: task if value == task_id else None,
                              get_execution=lambda value: execution if value == execution_id else None,
                              list_executions=lambda task_id, limit=10: [execution])
    monkeypatch.setattr("app.scheduled_tasks.service.get_scheduled_task_service", lambda: service)
    monkeypatch.setattr(module, "get_data_registry", lambda: tmp_path)
    store = EvaluationStore(tmp_path / "evaluations", module.PROJECT_ID, "u-1")
    context = SimpleNamespace(user_identifier="u-1", session_id=None,
                              current_user=CurrentUser(id="u-1", username="u-1", display_name="u-1", is_admin=True))

    listed = module._discover_executions(store, {"task_id": task_id}, context)
    assert [Path(value) for value in listed["executions"][0]["original_snapshot_paths"]] == [path]
    assert listed["executions"][0]["legacy"] is None

    frozen = module._freeze(store, context, {"audit_path": str(path), "task_id": task_id, "name": "long-path"})
    assert frozen["legacy"] is False
    snapshot = store.get("snapshot", frozen["snapshot_id"])
    assert snapshot["code_versions"] == {"audit_engine": "v1"}
    assert snapshot["source_execution"]["execution_id"] == execution_id

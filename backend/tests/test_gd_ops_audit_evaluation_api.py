"""标注页接口：管理员守卫、冻结、诊断/清单读取、人工判定写入与评分提交。"""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent.evaluation import EvaluationStore
from app.auth.dependencies import require_current_user
from app.auth.models import CurrentUser
from app.services.ops_audit.rules.rf_range_rules import RANGE_PROFILES
from app.tools.guangdong import ops_audit_eval_diagnostics as diag
from app.tools.guangdong import ops_audit_evaluation as evaluation
from app.tools.guangdong.ops_audit_eval_cases import (
    FINAL_STAGE, RANGE_RULE, RANGE_STAGE, build_cases, make_case, order_evidence,
)

ADMIN = CurrentUser(id="ops-suncereltd", username="suncereltd", display_name="管理员", is_admin=True)
VIEWER = CurrentUser(id="viewer", username="viewer", display_name="普通用户", is_admin=False)
TABLE = "RF_W_GASEOUSCHECK_CO"
CALIBRATION_RULE = "RF_CALIBRATION_DATE_EXPIRED"
TAPE_RULE = "RF_PM_TAPE_USAGE_INVALID"


@pytest.fixture
def page(tmp_path, monkeypatch):
    from app.api import gd_ops_audit_evaluation_routes as routes
    from app.agent.evaluation.jobs import EvaluationJobs

    monkeypatch.setattr(evaluation, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(routes, "get_data_registry", lambda: tmp_path)
    queue = EvaluationJobs(tmp_path / "evaluations")
    monkeypatch.setattr(evaluation, "get_evaluation_jobs", lambda: queue)

    profiles = deepcopy(RANGE_PROFILES)
    field = profiles["co_weekly_check_profiles"][TABLE]["fields"][0]
    spec = field["ranges"]["API"]
    unit, top = spec["unit"], spec["max"]
    values = {"WO-1": top + 100, "WO-2": top + 50, "WO-3": spec["min"]}
    rows = [{"WORKINGORDERCODE": code, "DEVICEBRAND": "API", "POLLUTANTTYPE": "CO", "DEVICEMODEL": "T400",
             field["field"]: f"{values[code]} {unit}"} for code in values]
    dataset = {"orders": [{"WORKINGORDERCODE": code} for code in values], "rf_forms": {TABLE: rows},
               "coverage": {"status": "complete"}}
    range_text = f'{spec["min"]}-{spec["max"]} {unit}'
    issue = lambda code: {"rule_id": RANGE_RULE, "assessment": "candidate_issue", "severity": "高",
                          "category": "数值逻辑问题", "field": f"rf.{TABLE}.{field['field']}",
                          "message": f"CO周检查值({values[code]})超出API品牌正常范围",
                          "evidence": '{"rf_table": "%s", "brand": "API", "field": "%s", "observed_value": {"raw_value": "%s %s"}, '
                                      '"expected_range": {"text": "%s"}}' % (TABLE, field["field"], values[code], unit, range_text)}
    kept = {"working_order_code": "WO-1", "issue_id": "issue-wo-1", "rule_id": RANGE_RULE, "rf_table": TABLE,
            "rf_field": field["field"], "field_label": "参比信号", "message": "参比信号越界",
            "review_stage": "semantic_remark",
            "decision_evidence": {"brand": "API", "raw_value": f"{values['WO-1']} {unit}", "expected_range": range_text}}
    cleared = [{"working_order_code": "WO-2", "issue_id": "issue-wo-2", "rule_id": RANGE_RULE, "rf_table": TABLE,
                "rf_field": field["field"], "field_label": "参比信号", "message": "参比信号越界",
                "review_stage": "semantic_remark",
                "decision_evidence": {"brand": "API", "raw_value": f"{values['WO-2']} {unit}", "expected_range": range_text},
                "semantic_exclusion": {"reason": "厂家备案范围覆盖该读数"}}]
    # 非字段级案例的夹具：一条确定性阶段的最终清单条目、一条零产出规则的候选。
    deterministic = {"working_order_code": "WO-1", "issue_id": "issue-wo-1-calibration", "rule_id": CALIBRATION_RULE,
                     "review_stage": "deterministic", "severity": "高", "message": "校准已过期"}
    zero_yield = {"rule_id": TAPE_RULE, "assessment": "candidate_issue", "severity": "中", "category": "规范性问题",
                  "message": "纸带使用量需语义复核", "evidence": "{}"}
    snapshot = {
        "original_audit": {"records": [
            {"working_order_code": "WO-1", "operation_unit": "甲单位", "audit_level": "有问题", "scoring_issues": [issue("WO-1")]},
            {"working_order_code": "WO-2", "operation_unit": "甲单位", "audit_level": "有问题", "scoring_issues": [issue("WO-2"), zero_yield]},
            {"working_order_code": "WO-3", "operation_unit": "乙单位", "audit_level": "", "scoring_issues": []},
        ]},
        "final": {"items": [kept, deterministic], "semantic_excluded_items": cleared,
                  "rule_counts": {RANGE_RULE: 1, CALIBRATION_RULE: 1},
                  "last_human_feedback": {"decisions": []}, "affected_order_count": 1},
        "dataset": dataset, "orders": order_evidence(dataset), "range_profiles": profiles,
        "audit_digest": "page-fixture",
    }
    store = EvaluationStore(tmp_path / "evaluations", evaluation.PROJECT_ID, ADMIN.id)
    snapshot = {**snapshot, "owner_id": ADMIN.id, "project_id": evaluation.PROJECT_ID}
    snapshot_id = store.put("snapshot", snapshot)
    dataset_id = evaluation._save_dataset(store, snapshot_id, snapshot, build_cases(snapshot), dataset_name="标注页夹具")
    return SimpleNamespace(routes=routes, store=store, queue=queue, dataset_id=dataset_id, snapshot=snapshot,
                           field=field["field"], values=values, tmp_path=tmp_path)


def make_client(user=ADMIN):
    from app.api import gd_ops_audit_evaluation_routes as routes

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[require_current_user] = lambda: user
    return TestClient(app)


def test_every_route_rejects_non_admin(page):
    client = make_client(VIEWER)
    for method, path in (("get", "/api/gd/ops-audit-evaluation/datasets"),
                         ("get", f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/diagnostics"),
                         ("get", f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/worklist"),
                         ("post", f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/labels")):
        kwargs = {"json": {"case_ids": ["x"], "label": "issue"}} if method == "post" else {}
        response = getattr(client, method)(path, **kwargs)
        assert response.status_code == 403 and response.json()["detail"] == "admin_required"


def test_diagnostics_and_worklist_carry_progress(page):
    client = make_client()
    diagnostics = client.get(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/diagnostics")
    assert diagnostics.status_code == 200
    assert diagnostics.json()["rule_funnel"]["totals"]["semantic_excluded"] == 1
    listed = client.get(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/worklist")
    assert listed.status_code == 200
    kinds = [item["kind"] for item in listed.json()["items"]]
    assert kinds[0] == "range_kept" and "range_cleared" in kinds
    assert listed.json()["progress"]["labeled"] == 0
    progress = client.get(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/progress")
    assert progress.json()["progress"]["cases"] == listed.json()["totals"]["cases"]


def test_case_evidence_renders_field_and_final_item(page):
    client = make_client()
    kept = client.get(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/worklist").json()["items"][0]
    case_id = kept["case_ids"][0]
    evidence = client.get(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/cases/{case_id}")
    assert evidence.status_code == 200
    body = evidence.json()
    assert body["field"]["check_status"] == "issue"
    assert body["field"]["raw_value"] == f"{page.values['WO-1']} mV"
    assert body["field"]["expected_range"]["max"] == RANGE_PROFILES["co_weekly_check_profiles"][TABLE]["fields"][0]["ranges"]["API"]["max"]
    assert body["final_items"][0]["status"] == "reported"
    assert body["label"]["label"] == "unknown"
    missing = client.get(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/cases/not-a-case")
    assert missing.status_code == 404


def test_labels_create_new_version_and_can_be_revised(page):
    client = make_client()
    worklist = client.get(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/worklist").json()
    kept_case = worklist["items"][0]["case_ids"][0]
    payload = {"case_ids": [kept_case], "label": "issue", "cause": "rule_scope",
               "standard_ref": "RF 周检量程规范 §3", "note": "参比信号 1.0 V 超出厂家备案下限，判真问题"}
    first = client.post(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/labels", json=payload)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["parent_id"] == page.dataset_id and body["dataset_id"] != page.dataset_id
    dataset = page.store.get("dataset", body["dataset_id"])
    labeled = next(case for case in dataset["cases"] if case["id"] == kept_case)
    assert labeled["label"]["label"] == "issue"
    assert labeled["label"]["source"] == "human_feedback"
    assert labeled["label"]["reviewer"]["user_id"] == ADMIN.id
    assert labeled["label"]["evidence"] == [{"path": f"WO-1.rf_forms.{TABLE}.0.{page.field}",
                                             "source": "original_snapshot", "value": f"{page.values['WO-1']} mV"}]
    index = evaluation.dataset_index_entry(page.store, body["dataset_id"])
    assert index["name"] == "标注页夹具" and index["parent_id"] == page.dataset_id
    revised = client.post(f"/api/gd/ops-audit-evaluation/datasets/{body['dataset_id']}/labels",
                          json={**payload, "label": "no_issue", "note": "复核后确认厂家备案范围覆盖该读数"})
    assert revised.status_code == 200, revised.text
    again = next(case for case in page.store.get("dataset", revised.json()["dataset_id"])["cases"] if case["id"] == kept_case)
    assert again["label"]["label"] == "no_issue"
    assert again["label"]["supersedes"]["label"] == "issue"
    listing = client.get("/api/gd/ops-audit-evaluation/datasets").json()["datasets"]
    head = next(row for row in listing if row["task_id"] is None and row["name"] == "标注页夹具")
    assert head["dataset_id"] == revised.json()["dataset_id"]
    assert head["versions"][0] == revised.json()["dataset_id"] and len(head["versions"]) == 3


def test_group_label_writes_many_cases_in_one_version(page):
    client = make_client()
    worklist = client.get(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/worklist").json()
    cleared = next(item for item in worklist["items"] if item["kind"] == "range_cleared")
    response = client.post(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/labels",
                           json={"case_ids": cleared["case_ids"], "label": "no_issue", "cause": "rule_scope",
                                 "standard_ref": "厂家备案量程 0-4.096V", "note": "整组按厂家备案口径判为非问题"})
    assert response.status_code == 200, response.text
    dataset = page.store.get("dataset", response.json()["dataset_id"])
    assert all(case["label"]["label"] == "no_issue" for case in dataset["cases"] if case["id"] in cleared["case_ids"])
    progress = client.get(f"/api/gd/ops-audit-evaluation/datasets/{response.json()['dataset_id']}/progress").json()
    assert progress["progress"]["labeled"] == len(cleared["case_ids"])


def test_human_verdict_needs_only_the_verdict(page):
    """标注页只问判定：说明选填，不要求规范依据，归因缺省为未定。"""
    client = make_client()
    worklist = client.get(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/worklist").json()
    case_id = worklist["items"][0]["case_ids"][0]
    bare = client.post(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/labels",
                       json={"case_ids": [case_id], "label": "no_issue"})
    assert bare.status_code == 200, bare.text
    labeled = next(case for case in page.store.get("dataset", bare.json()["dataset_id"])["cases"]
                   if case["id"] == case_id)
    assert labeled["label"]["label"] == "no_issue"
    assert labeled["label"]["note"] == "" and labeled["label"]["standard_ref"] == ""
    assert labeled["label"]["cause"] == "undetermined"


def test_clear_verdicts_on_non_field_cases(page):
    """工单、规则、清单条目级案例没有字段路径可引用：页面不传证据时自动引用整单，
    明确判定不再被"须提供证据路径"拒掉，并进入页面提交的历史清单评分。"""
    from app.tools.guangdong.ops_audit_eval_cases import FINAL_STAGE, historical_outputs, score_case

    client = make_client()
    worklist = client.get(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/worklist").json()
    by_kind = {item["kind"]: item for item in worklist["items"]}

    def scope_of(case_id):
        detail = client.get(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/cases/{case_id}")
        assert detail.status_code == 200, detail.text
        return detail.json()["case"]["scope"]

    targets = [
        (by_kind["deterministic_final"]["case_ids"][0], "issue"),
        (by_kind["zero_yield_sample"]["case_ids"][0], "issue"),
        # 整单案例不在待标注清单里（证据页上无从判定），但接口仍须能按数据集里的案例写入判定。
        (make_case(FINAL_STAGE, "WO-3", "order")["id"], "no_issue"),
    ]
    assert scope_of(targets[2][0]) == "order"
    assert all(scope_of(case_id) == "rf_field" for case_id in by_kind["negative_control"]["case_ids"])
    # 规则级抽样在标注前不在数据集里，详情须能按清单标识重建，否则这类条目点开就报错。
    assert scope_of(targets[1][0]) == "rule"
    dataset_id = page.dataset_id
    for case_id, label in targets:
        response = client.post(f"/api/gd/ops-audit-evaluation/datasets/{dataset_id}/labels",
                               json={"case_ids": [case_id], "label": label, "cause": "new_rule",
                                     "standard_ref": "周检规范 §1", "note": "实测值与判据"})
        assert response.status_code == 200, response.text
        dataset_id = response.json()["dataset_id"]
    dataset = page.store.get("dataset", dataset_id)
    orders = page.store.get("snapshot", dataset["snapshot_id"])["orders"]
    labeled = {case["id"]: case for case in dataset["cases"] if case["id"] in {case_id for case_id, _ in targets}}
    for case_id, label in targets:
        code = labeled[case_id]["order_code"]
        assert labeled[case_id]["label"]["label"] == label
        assert labeled[case_id]["label"]["source"] == "human_feedback"
        assert labeled[case_id]["label"]["evidence"] == [
            {"path": code, "value": {"sha256": evaluation._digest(orders[code])}, "source": "original_snapshot"}]
    # 三类都属于最终清单阶段：标注后即进入页面提交的历史清单评分。
    _, cases = evaluation._stage_dataset(page.store, dataset_id, dataset, page.snapshot, FINAL_STAGE)
    outputs = historical_outputs(cases, page.snapshot)
    scored = [score_case(case, outputs[case["id"]]) for case in cases if case["id"] in labeled]
    assert all(score.status == "scored" for score in scored)
    assert {score.details["truth"] for score in scored} == {"issue", "no_issue"}


def test_score_submits_job_for_the_worker(page):
    client = make_client()
    response = client.post(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/score", json={})
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    status = client.get(f"/api/gd/ops-audit-evaluation/jobs/{job_id}")
    assert status.status_code == 200 and status.json()["status"] == "queued"
    runs = client.get(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/runs").json()["runs"]
    assert runs and runs[0]["job_id"] == job_id and runs[0]["status"] == "queued"
    rejected = client.post(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/score", json={"stage": "rf_weekly_range"})
    assert rejected.status_code == 400


def test_other_admin_cannot_read_someone_elses_dataset(page):
    client = make_client(CurrentUser(id="ops-other", username="other", display_name="另一管理员", is_admin=True))
    response = client.get(f"/api/gd/ops-audit-evaluation/datasets/{page.dataset_id}/diagnostics")
    # 存储按人隔离：别人的工件在这个 owner 作用域里不存在，与不存在的工件表现一致。
    assert response.status_code == 404 and response.json()["detail"] == "artifact_not_found"

def test_audit_tasks_lists_only_freezable_audit_tasks(page, monkeypatch):
    """回归：故障单任务名里含 work_order_audit，曾被模糊匹配列进下拉，
    选中后 executions 按白名单拒绝，报"不存在或无权查看"（2026-12-10 线上）。"""
    from types import SimpleNamespace as NS
    from app.scheduled_tasks.service import get_scheduled_task_service

    tasks = [NS(task_id="gd_routine_work_order_audit", name="例行工单审核（常规站）", enabled=True,
                execution_mode="custom", last_run_at=None),
             NS(task_id="gd_sup_station_work_order_audit", name="特气站工单审核", enabled=True,
                execution_mode="custom", last_run_at=None),
             NS(task_id="gd_fault_work_order_audit", name="故障工单审核", enabled=True,
                execution_mode="custom", last_run_at=None)]
    # list_audit_tasks 在路由模块里是模块级导入，必须 patch 路由模块的属性。
    monkeypatch.setattr(page.routes, "get_scheduled_task_service",
                        lambda: NS(list_tasks=lambda: tasks))

    body = make_client().get("/api/gd/ops-audit-evaluation/audit-tasks").json()

    assert [row["task_id"] for row in body["tasks"]] == [
        "gd_routine_work_order_audit", "gd_sup_station_work_order_audit"]


def test_executions_explains_unknown_user_and_non_freezable_task(page, monkeypatch):
    """三种失败原因要分开说，否则"不存在/无权"会把排查引向权限。"""
    from types import SimpleNamespace as NS
    from app.scheduled_tasks.service import get_scheduled_task_service

    # 与线上一致：系统任务，workspace_entry 存在（故障单的 entry 是 enabled=False）。
    routine = NS(task_id="gd_routine_work_order_audit", name="例行", owner_user_id="system",
                 created_by="user", workspace_entry=NS(enabled=True, title="例行工单审核"),
                 broadcast_enabled=False, target_user_ids=[])
    fault = NS(task_id="gd_fault_work_order_audit", name="故障", owner_user_id="system",
               created_by="user", workspace_entry=NS(enabled=False, title="故障工单审核"),
               broadcast_enabled=False, target_user_ids=[])
    service = NS(list_tasks=lambda: [routine, fault])
    service.get_task = lambda task_id: {"gd_routine_work_order_audit": routine,
                                        "gd_fault_work_order_audit": fault}.get(task_id)
    service.list_executions = lambda task_id, limit=10: []
    # 工具模块内部自己 import 了该函数，patch 必须落在工具模块上。
    monkeypatch.setattr("app.scheduled_tasks.service.get_scheduled_task_service", lambda: service)

    # 白名单先行：任何不在白名单的 id（含根本不存在的）都给出可自愈的提示，
    # 而不是含糊的"不存在或无权"。
    missing = make_client().get("/api/gd/ops-audit-evaluation/executions?task_id=gd_nope")
    assert missing.status_code == 400
    assert "不是可评测的工单审核任务" in missing.json()["detail"]
    assert "gd_routine_work_order_audit" in missing.json()["detail"]

    blocked = make_client().get("/api/gd/ops-audit-evaluation/executions?task_id=gd_fault_work_order_audit")
    assert blocked.status_code == 400
    detail = blocked.json()["detail"]
    assert "不是可评测的工单审核任务" in detail
    assert "gd_routine_work_order_audit" in detail
    assert "无权" not in detail  # 故障单对管理员不是权限问题

    # 白名单内的任务不再报"不是可评测任务"，也不再报"无权查看"：它会被放行到
    # 执行枚举阶段（本夹具的执行根在 tmp_path 下，枚举为空即可）。
    ok = make_client().get("/api/gd/ops-audit-evaluation/executions?task_id=gd_routine_work_order_audit")
    assert ok.status_code != 403
    if ok.status_code == 400:
        assert "不是可评测的工单审核任务" not in ok.json()["detail"]
        assert "无权查看" not in ok.json()["detail"]

def test_evaluation_routes_only_for_enabled_guangdong_project():
    from app.core.routing import project_router_specs, select_router_specs
    from app.project_config import load_project_context

    module = "app.api.gd_ops_audit_evaluation_routes"
    ctx = load_project_context("guangdong")
    specs = project_router_specs(ctx.manifest.project)
    enabled = select_router_specs(specs, ctx.enabled_modules, enabled_features=ctx.manifest.frontend.features)
    assert [spec.module for spec in enabled].count(module) == 1
    assert module not in {spec.module for spec in select_router_specs(specs, ctx.enabled_modules)}
    assert module not in {spec.module for spec in project_router_specs("default")}

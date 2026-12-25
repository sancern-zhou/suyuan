"""图片识别评测的标注页接口：抽检证据只给照片与规则问题、取图只认封存的哈希、预标先判定后揭晓。"""
from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app.agent.evaluation import EvaluationStore, EvaluationTarget, RunManifest, run_evaluation
from app.auth.dependencies import require_current_user
from app.auth.models import CurrentUser
from app.tools.guangdong import ops_audit_eval_visual as visual
from app.tools.guangdong import ops_audit_evaluation as evaluation
from app.tools.guangdong.ops_audit_eval_cases import (
    FINAL_STAGE, VISUAL_STAGE, build_cases, order_evidence, score_case,
)

ADMIN = CurrentUser(id="ops-suncereltd", username="suncereltd", display_name="管理员", is_admin=True)
VIEWER = CurrentUser(id="viewer", username="viewer", display_name="普通用户", is_admin=False)
BASE = "/api/gd/ops-audit-evaluation"


def _photo(folder, name, color):
    path = folder / name
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buffer, format="JPEG")
    path.write_bytes(buffer.getvalue())
    return str(path)


@pytest.fixture
def page(tmp_path, monkeypatch):
    from app.agent.evaluation.jobs import EvaluationJobs
    from app.api import gd_ops_audit_evaluation_routes as routes
    from app.services.ops_audit import config as config_module, vision_store

    monkeypatch.setattr(evaluation, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(routes, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(vision_store, "get_data_registry", lambda: tmp_path)
    queue = EvaluationJobs(tmp_path / "evaluations")
    monkeypatch.setattr(evaluation, "get_evaluation_jobs", lambda: queue)
    deployment_profiles = config_module.load_semantic_review_profiles
    monkeypatch.setattr(config_module, "load_semantic_review_profiles",
                        lambda: {**deployment_profiles(),
                                 "flow_visual_enabled_rule_ids": [visual.CLEANING_RULE]})
    deployment = visual.deployment_visual_config
    monkeypatch.setattr(visual, "deployment_visual_config", lambda: {**deployment(), "vision_target": {}})

    folder = tmp_path / "photos"
    folder.mkdir()
    dataset = {
        "orders": [{"WORKINGORDERCODE": code, "STATIONID": "1", "STATIONNAME": "测试站点",
                    "DDWORKINGORDERTYPE": "Check", "MAINTENANCETYPE": "TwoWeek", "ORDERSTATUS": "Finish"}
                   for code in ("W1", "W2")],
        "details": [{"WORKINGORDERCODE": code, "PROCESSSTEP": "CheckOrder",
                     "PROCESSSTARTDATETIME": "2026-12-01 09:00:00",
                     "PROCESSENDDATETIME": "2026-12-01 12:00:00"} for code in ("W1", "W2")],
        "attachments": [{"refid": code, "typecode": "RF_TW_CLEANCUTTINGHEAD", "filename": f"{code}.jpg",
                         "file_url": _photo(folder, f"{code}.jpg", (index * 60, 0, 0))}
                        for index, code in enumerate(("W1", "W2"), start=1)],
        "wo_commonfile": [], "stations": [], "devices": [], "device_history": {},
        "rf_forms": {"RF_TW_CleanCuttingHead": [
            {"WORKINGORDERCODE": code, "PollutantType": "PM10", "CHECKDATE": "2026-12-01 10:00:00"}
            for code in ("W1", "W2")
        ]},
    }
    snapshot = {
        "original_audit": {"records": [{"working_order_code": code} for code in ("W1", "W2")]},
        "final": {"items": [], "semantic_excluded_items": [], "last_human_feedback": {"decisions": []}},
        "dataset": dataset, "orders": order_evidence(dataset), "range_profiles": None,
        "audit_digest": "visual-api-fixture",
        "owner_id": ADMIN.id, "project_id": evaluation.PROJECT_ID,
    }
    store = EvaluationStore(tmp_path / "evaluations", evaluation.PROJECT_ID, ADMIN.id)
    snapshot_id = store.put("snapshot", snapshot)
    tasks = visual.plan_visual_tasks(dataset, ["W1", "W2"])
    cases = [*build_cases(snapshot), *visual.build_visual_cases(tasks)]
    dataset_id = evaluation._save_dataset(store, snapshot_id, snapshot, cases, dataset_name="图片抽检夹具")
    snapshot_dataset = store.get("dataset", dataset_id)
    sources = {source: f"{source}" for task in tasks for target in visual.task_targets(task) for source in target.sources}
    images, failed = visual.seal_images(sources)
    seal_id, seal = visual.save_seal(store, snapshot_id, ["W1", "W2"], images, failed)
    outputs = {case["id"]: {"prediction": "issue", "reason": "confirmed_by_review"}
               for case in cases if case["stage"] == VISUAL_STAGE}
    for case in cases:
        outputs.setdefault(case["id"], {"prediction": "unsupported", "reason": "rule_disabled"})
    details = {case["id"]: {"task_type": "two_week_cleaning_photo_time", "rule_id": case.get("rule_id"),
                            "attachment": {"filename": "W1.jpg", "image_sha256": [], "sources": []},
                            "recognition": {"status": "success"}, "hit": None,
                            "prediction": outputs[case["id"]]["prediction"],
                            "reason": outputs[case["id"]]["reason"]}
               for case in cases if case["stage"] == VISUAL_STAGE}
    usage = {"calls": 2, "success": 2, "failed": 0, "cache_hit_count": 0, "model_calls": 2, "outcomes": {"success": 2},
             "by_task": {"two_week_cleaning_photo_time": 2}, "tokens": {}, "judge": {"calls": 2, "failed": 0}}
    diagnostics_id = store.put("replay_details", {
        "schema": "visual_replay/1", "details": details, "usage": usage,
        "funnel": visual.rule_funnel([case for case in cases if case["stage"] == VISUAL_STAGE], outputs, details),
        "stability": {"passes": 1, "requests": 2, "identical": 2, "identical_rate": 1.0, "unstable_count": 0},
        "preflight": {"status": "skipped", "reason": "injected_client"}, "seal_id": seal_id,
        "config_sha256": "c"})
    # 一次已完成的回放：清单、证据与结论页都按它生成（识别由离线假客户端跑过，这里只摆已发布的结果）。
    manifest = RunManifest(
        EvaluationTarget("rule_model", snapshot["audit_digest"]), evaluation.EVALUATOR, VISUAL_STAGE,
        {"variant": "baseline", "model": {"vision": {"provider": "deepseek", "model": "m", "api_mode": "x"}},
         "visual_config_id": None, "code": {}},
        execution_details={"diagnostics_id": diagnostics_id, "visual_config_sha256": "c",
                           "visual_config_applied": True, "sealed_image_count": len(images),
                           "unsealed_image_count": len(failed), "visual_usage": usage,
                           "visual_funnel": visual.rule_funnel([case for case in cases if case["stage"] == VISUAL_STAGE],
                                                               outputs, details),
                           "visual_preflight": "skipped"})
    run = asyncio.run(run_evaluation(store, dataset_id, snapshot_id, lambda case, _: outputs[case["id"]],
                                    score_case, manifest=manifest, continue_on_case_error=True))
    prelabel = visual.save_prelabel(store, dataset_id, snapshot_dataset["dataset_key"], {
        "cases": {case["id"]: {"label": "issue", "confidence": 0.9, "reason": "水印在维护时段之外"}
                  for case in cases if case["stage"] == VISUAL_STAGE},
        "model": {"provider": "deepseek", "model": "m", "api_mode": "chat_completions"},
        "prompt_sha256": "p"}, {"calls": 2})
    return SimpleNamespace(routes=routes, store=store, queue=queue, dataset_id=dataset_id, snapshot=snapshot,
                           snapshot_id=snapshot_id, cases=cases, seal_id=seal_id, seal=seal, run_id=run,
                           outputs=outputs, prelabel_id=prelabel, tmp_path=tmp_path)


def make_client(user=ADMIN):
    from app.api import gd_ops_audit_evaluation_routes as routes

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[require_current_user] = lambda: user
    return TestClient(app)


def _visual_cases(page):
    return [case for case in page.cases if case["stage"] == VISUAL_STAGE]


def test_visual_routes_reject_non_admin(page):
    client = make_client(VIEWER)
    sha = next(iter(page.seal["images"].values()))["sha256"]
    case_id = _visual_cases(page)[0]["id"]
    for method, path, body in (
        ("get", f"{BASE}/datasets/{page.dataset_id}/visual-plan", None),
        ("post", f"{BASE}/datasets/{page.dataset_id}/sample", {"sample_size": 1}),
        ("post", f"{BASE}/datasets/{page.dataset_id}/seal", {}),
        ("post", f"{BASE}/datasets/{page.dataset_id}/prelabel", {}),
        ("post", f"{BASE}/datasets/{page.dataset_id}/visual-runs", {"variant": "baseline"}),
        ("get", f"{BASE}/datasets/{page.dataset_id}/visual-cases/{case_id}", None),
        ("get", f"{BASE}/datasets/{page.dataset_id}/visual-cases/{case_id}/prelabel", None),
        ("get", f"{BASE}/images/{sha}", None),
        ("get", f"{BASE}/runs/{page.run_id}/visual", None),
    ):
        kwargs = {"json": body} if body is not None else {}
        response = getattr(client, method)(path, **kwargs)
        assert response.status_code == 403, (path, response.status_code, response.text)


def test_worklist_and_evidence_show_the_photo_without_any_conclusion(page):
    client = make_client()
    worklist = client.get(f"{BASE}/datasets/{page.dataset_id}/worklist", params={"limit": 50}).json()
    visual_items = [item for item in worklist["items"] if item["kind"].startswith("visual_")]
    assert [item["kind"] for item in visual_items] == ["visual_hit_pending"]
    assert worklist["visual"]["run_id"] == page.run_id and worklist["visual"]["progress"]["pending"] == 2
    member = visual_items[0]["members"][0]
    # 清单只给案例 ID、工单与附件名：不带识别值、命中详情、复核结论和预标。
    assert set(visual_items[0]) >= {"kind", "priority", "title", "reason", "case_ids", "members"}
    assert set(member) == {"case_id", "order_code", "station_name", "summary"}
    evidence = client.get(f"{BASE}/datasets/{page.dataset_id}/visual-cases/{member['case_id']}")
    assert evidence.status_code == 200, evidence.text
    body = evidence.json()
    assert body["rule_question"].startswith("两周清洗照片的水印打卡日期")
    assert body["form_values"]["check_dates"] == ["2026-12-01"]
    assert body["images"] and body["images"][0]["sha256"] and body["label"]["label"] == "unknown"
    for leaked in ("prediction", "recognition", "hit", "review", "prelabel", "reason_code"):
        assert leaked not in body


def test_dataset_list_reports_visual_cases_and_sampling(page):
    client = make_client()
    rows = client.get(f"{BASE}/datasets").json()["datasets"]
    assert len(rows) == 1, "同一版本族只列最新一版"
    first = rows[0]
    assert first["dataset_id"] == page.dataset_id
    assert first["visual_case_count"] == len(_visual_cases(page)) and first["sampled"] is False
    # 抽样生成的是子数据集（新的版本族）：原数据集保持未抽样，子数据集标记为已抽样。
    sampled = client.post(f"{BASE}/datasets/{page.dataset_id}/sample", json={"sample_size": 1}).json()
    heads = {row["dataset_id"]: row for row in client.get(f"{BASE}/datasets").json()["datasets"]}
    assert heads[page.dataset_id]["sampled"] is False
    child = heads[sampled["dataset_id"]]
    assert child["parent_id"] == page.dataset_id and child["sampled"] is True
    assert child["visual_case_count"] == sampled["visual_case_count"] > 0


def test_dataset_list_backfills_indexes_written_before_visual_counts(page, monkeypatch):
    # 改版前建的索引没有图片案例数：列数据集时整份读一次补建，之后直接读索引。
    client = make_client()
    original = page.routes._family_latest
    monkeypatch.setattr(page.routes, "_family_latest",
                        lambda rows: [{key: value for key, value in head.items() if key != "visual_case_count"}
                                      for head in original(rows)])
    row = client.get(f"{BASE}/datasets").json()["datasets"][0]
    assert row["visual_case_count"] == len(_visual_cases(page)) and row["sampled"] is False
    entry = evaluation.dataset_index_entry(page.store, page.dataset_id)
    assert entry["visual_case_count"] == len(_visual_cases(page))


def test_sealed_image_route_serves_only_hashes_in_the_callers_seals(page):
    client = make_client()
    sha = next(iter(page.seal["images"].values()))["sha256"]
    served = client.get(f"{BASE}/images/{sha}")
    assert served.status_code == 200, served.text
    assert served.json()["data_url"].startswith("data:image/jpeg;base64,")
    assert client.get(f"{BASE}/images/{'0' * 64}").status_code == 404
    # 换一个管理员也看不到：取图只认当前用户名下的封存记录。
    other = CurrentUser(id="ops-other", username="other", display_name="另一位管理员", is_admin=True)
    assert make_client(other).get(f"{BASE}/images/{sha}").status_code == 404


def test_prelabel_is_revealed_only_after_a_verdict(page):
    client = make_client()
    case_id = _visual_cases(page)[0]["id"]
    hidden = client.get(f"{BASE}/datasets/{page.dataset_id}/visual-cases/{case_id}/prelabel")
    assert hidden.status_code == 400 and "请先提交" in hidden.json()["detail"]
    labeled = client.post(f"{BASE}/datasets/{page.dataset_id}/labels",
                          json={"case_ids": [case_id], "label": "issue", "cause": "semantic_decision",
                                "standard_ref": "夹具", "note": "照片水印时间在维护时段之外"})
    assert labeled.status_code == 200, labeled.text
    revealed = client.get(f"{BASE}/datasets/{labeled.json()['dataset_id']}/visual-cases/{case_id}/prelabel")
    assert revealed.status_code == 200, revealed.text
    assert revealed.json()["prelabel"]["label"] == "issue" and revealed.json()["agree"] is True
    # 图片判定计入顶部进度（与 worklist 同一口径），否则页面判完看不到变化。
    combined = client.get(f"{BASE}/datasets/{labeled.json()['dataset_id']}/worklist").json()
    assert combined["progress"]["labeled"] == 1
    assert combined["visual"]["progress"]["labeled"] == 1
    # 清单项带 done 标记：判完一部分是待办，全部判完则归档（前端据此收起）。
    hit_item = next(item for item in combined["items"] if item["kind"] == "visual_hit_pending")
    assert (hit_item["labeled"], hit_item["pending"], hit_item["done"]) == (1, 1, False)
    other = next(case for case in _visual_cases(page) if case["id"] != case_id)
    labeled_twice = client.post(f"{BASE}/datasets/{labeled.json()['dataset_id']}/labels",
                                json={"case_ids": [other["id"]], "label": "no_issue", "cause": "semantic_decision"})
    assert labeled_twice.status_code == 200, labeled_twice.text
    final = client.get(f"{BASE}/datasets/{labeled_twice.json()['dataset_id']}/worklist").json()
    hit_item = next(item for item in final["items"] if item["kind"] == "visual_hit_pending")
    assert (hit_item["labeled"], hit_item["pending"], hit_item["done"]) == (2, 0, True)


def test_sample_seal_and_visual_run_submit_jobs(page):
    client = make_client()
    plan = client.get(f"{BASE}/datasets/{page.dataset_id}/visual-plan").json()
    assert plan["task_count"] == 2 and plan["candidate_orders"] == 2
    sampled = client.post(f"{BASE}/datasets/{page.dataset_id}/sample", json={"sample_size": 1})
    assert sampled.status_code == 200, sampled.text
    assert sampled.json()["parent_id"] == page.dataset_id and len(sampled.json()["order_codes"]) == 1
    seal = client.post(f"{BASE}/datasets/{page.dataset_id}/seal", json={"reseal": True})
    assert seal.status_code == 200 and seal.json()["status"] == "queued"
    prelabel = client.post(f"{BASE}/datasets/{page.dataset_id}/prelabel", json={"max_vision_calls": 50})
    assert prelabel.status_code == 200 and prelabel.json()["max_vision_calls"] == 50
    rejected = client.post(f"{BASE}/datasets/{page.dataset_id}/prelabel", json={"rule_ids": ["NOT_A_RULE"]})
    assert rejected.status_code == 400 and "未知的图片识别规则" in rejected.json()["detail"]
    run = client.post(f"{BASE}/datasets/{page.dataset_id}/visual-runs",
                      json={"variant": "candidate", "repeat": 2, "max_vision_calls": 80,
                            "visual_changes": [{"path": ["profile", "watermark_confidence_min"], "value": 0.95}]})
    assert run.status_code == 200, run.text
    assert run.json()["stage"] == VISUAL_STAGE and run.json()["repeat"] == 2
    baseline = client.post(f"{BASE}/datasets/{page.dataset_id}/visual-runs",
                           json={"variant": "baseline",
                                 "visual_changes": [{"path": ["enabled_rule_ids"], "value": []}]})
    assert baseline.status_code == 400 and "不能同时提供 visual_changes" in baseline.json()["detail"]
    result = client.get(f"{BASE}/runs/{page.run_id}/visual").json()
    assert result["run_id"] == page.run_id and result["funnel"][visual.CLEANING_RULE]["cases"] == 2
    assert result["gates"]["gates"]["min_human_checks"] == 30
    scored = client.post(f"{BASE}/datasets/{page.dataset_id}/score", json={"stage": "attachment_visual"})
    assert scored.status_code == 400 and "run_id" in scored.json()["detail"]
    rescore = client.post(f"{BASE}/datasets/{page.dataset_id}/score",
                          json={"stage": "attachment_visual", "run_id": page.run_id})
    assert rescore.status_code == 200, rescore.text
    assert rescore.json()["rescored_from"] == page.run_id


def test_grade_and_manifest_stay_consistent_for_visual_stage(page):
    """接口只做转发：阶段名、回放引用与作业模式都由工具决定，页面不拼装业务参数。"""
    assert FINAL_STAGE != VISUAL_STAGE
    dataset = page.store.get("dataset", page.dataset_id)
    assert sum(case["stage"] == VISUAL_STAGE for case in dataset["cases"]) == 2

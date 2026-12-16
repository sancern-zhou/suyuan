"""Dataset catalog and strict query-dataset import tests (shared evaluation layer)."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.agent.evaluation.dataset_catalog import (
    DatasetCatalogNotFound,
    DatasetImportError,
    DatasetPreviewConflict,
    build_query_dataset_preview,
    get_dataset_catalog_detail,
    list_dataset_catalog,
    save_query_dataset,
)
from app.agent.evaluation.jobs import EvaluationJobs
from app.agent.evaluation.query_eval import (
    ANSWER_EVALUATOR,
    FEEDBACK_EVALUATOR,
    KIND_FEEDBACK,
    build_query_answer_dataset,
    build_query_feedback_dataset,
)
from app.agent.evaluation.query_experiments import (
    enqueue_query_experiment,
    make_query_experiment_handler,
)
from app.agent.evaluation.store import EvaluationStore, _filesystem_path
from app.agent.evaluation.trace_dataset import build_frozen_dataset
from tests.agent.evaluation.query_case_fixtures import (
    ANSWER_CASES as DEMO_ANSWER_CASES,
    EMPTY_CITY,
    FEEDBACK_CASES as DEMO_FEEDBACK_CASES,
)

PROJECT, OWNER = "catalog-project", "catalog-owner"


@pytest.fixture
def store(tmp_path):
    return EvaluationStore(tmp_path / "evaluations", PROJECT, OWNER)


def _diagnostic_dataset() -> dict:
    scored = {"steps_recorded": True, "reason": None, "summary": {
        "evaluator": {"name": "x", "version": "1", "method": "code"},
        "status": "available",
        "checks": {"pass": 1, "fail": 0, "unknown": 0},
        "process": {"tool_calls": 1, "failed_tool_calls": 0, "repeated_tool_calls": 0},
        "coverage": {"session_steps": 1},
        "run": {"status": "completed"},
    }}
    return build_frozen_dataset("冻结诊断集", [
        ("trace-session-secret", "trace-run-secret", scored),
    ])


def _seed_catalog(store: EvaluationStore) -> dict:
    ids = {}
    ids["diag"] = store.put("dataset", _diagnostic_dataset())
    ids["feedback"] = store.put("dataset", build_query_feedback_dataset("问数反馈", DEMO_FEEDBACK_CASES))
    ids["answer"] = store.put("dataset", build_query_answer_dataset("问数回答", DEMO_ANSWER_CASES))
    # Excluded kinds: legacy singleton and a project workorder payload.
    ids["legacy"] = store.put("dataset", {"schema_version": 1, "target": "agent_trace",
                                          "cases": [{"id": "trace"}]})
    ids["project"] = store.put("dataset", {"schema_version": 1, "purpose": "gd_ops_audit_labeled",
                                           "name": "工单集", "cases": []})
    # A corrupt artifact with a valid digest-shaped filename is counted, not hidden.
    corrupt_path = _filesystem_path(store._path("dataset", "a" * 64))
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_text("{not json", encoding="utf-8")
    return ids


def test_catalog_filters_paginates_and_reports_corrupt_entries(store):
    ids = _seed_catalog(store)
    result = list_dataset_catalog(store, offset=0, limit=2)
    assert result["total"] == 3
    assert result["scanned"] == 6
    assert result["corrupt_count"] == 1
    assert result["scan_seconds"] >= 0
    # Stable order by stage/name/content id, independent of pagination.
    assert [item["stage"] for item in result["items"]] == ["context_diagnostics", "query_answer"]
    for item in result["items"]:
        assert set(item) == {
            "dataset_id", "name", "purpose", "stage", "case_count",
            "available_versions", "source_type",
        }
    second = list_dataset_catalog(store, offset=2, limit=2)
    assert [item["stage"] for item in second["items"]] == ["query_feedback"]
    assert {item["dataset_id"] for item in result["items"] + second["items"]} == {
        ids["diag"], ids["feedback"], ids["answer"],
    }

    only_feedback = list_dataset_catalog(store, type_filter="query_feedback")
    assert [item["dataset_id"] for item in only_feedback["items"]] == [ids["feedback"]]
    only_diag = list_dataset_catalog(store, type_filter="diagnostic")
    assert [item["dataset_id"] for item in only_diag["items"]] == [ids["diag"]]
    by_prefix = list_dataset_catalog(store, query=ids["answer"][:10])
    assert [item["dataset_id"] for item in by_prefix["items"]] == [ids["answer"]]
    by_name = list_dataset_catalog(store, query="问数回答")
    assert [item["dataset_id"] for item in by_name["items"]] == [ids["answer"]]
    with pytest.raises(ValueError):
        list_dataset_catalog(store, type_filter="workflow")


def test_catalog_detail_hides_raw_evidence_and_intersects_answer_versions(store):
    ids = _seed_catalog(store)
    diag = get_dataset_catalog_detail(store, ids["diag"])
    assert diag["stage"] == "context_diagnostics"
    assert diag["source_type"] == "frozen_diagnostic"
    case = diag["cases"][0]
    assert set(case) == {"case_id", "verification_status", "evidence_refs"}
    assert case["verification_status"] == "frozen_diagnostic"
    assert all("trace-session-secret" not in ref and "trace-run-secret" not in ref
               for ref in case["evidence_refs"])

    feedback = get_dataset_catalog_detail(store, ids["feedback"])
    assert feedback["available_versions"] == ["legacy", "gap_communicated"]
    assert feedback["source_type"] == "query_feedback_offline"

    answer = get_dataset_catalog_detail(store, ids["answer"])
    assert answer["source_type"] == "query_answer_synthetic"
    assert answer["manual_review_count"] == 1  # open-text answer needs manual review
    assert answer["available_versions"] == ["gap_communicated", "legacy"]

    # Available answer versions are the intersection across all cases.
    partial_cases = [
        {**DEMO_ANSWER_CASES[0], "answer_variants": {"legacy": DEMO_ANSWER_CASES[0]["answer_variants"]["legacy"]}},
        DEMO_ANSWER_CASES[1],
    ]
    dataset = build_query_answer_dataset("交集回答", partial_cases)
    dataset_id = store.put("dataset", dataset)
    detail = get_dataset_catalog_detail(store, dataset_id)
    assert detail["available_versions"] == ["legacy"]

    with pytest.raises(DatasetCatalogNotFound):
        get_dataset_catalog_detail(store, ids["legacy"])
    with pytest.raises(DatasetCatalogNotFound):
        get_dataset_catalog_detail(store, "b" * 64)
    other = EvaluationStore(store.root, PROJECT, "other-owner")
    with pytest.raises(DatasetCatalogNotFound):
        get_dataset_catalog_detail(other, ids["feedback"])


def _errors(exc: DatasetImportError) -> dict[str, str]:
    return {item["field"]: item["message"] for item in exc.errors}


def test_query_dataset_preview_and_save_are_content_addressed(store):
    before = store.list_ids("dataset")
    preview = build_query_dataset_preview("query_feedback", "脱敏反馈", DEMO_FEEDBACK_CASES)
    assert preview["preview_hash"] and len(preview["preview_hash"]) == 64
    assert preview["stage"] == "query_feedback"
    assert preview["total"] == 6
    assert preview["source_type"] == "query_feedback_offline"
    assert preview["available_versions"] == ["legacy", "gap_communicated"]
    assert preview["pending_manual_count"] == 0
    assert preview["errors"] == []
    assert store.list_ids("dataset") == before  # preview never writes

    with pytest.raises(DatasetPreviewConflict):
        save_query_dataset(store, "query_feedback", "脱敏反馈", DEMO_FEEDBACK_CASES, "0" * 64)
    saved = save_query_dataset(store, "query_feedback", "脱敏反馈", DEMO_FEEDBACK_CASES,
                               preview["preview_hash"])
    assert saved["dataset_id"] == preview["preview_hash"]
    stored = store.get("dataset", saved["dataset_id"])
    assert stored["stage"] == "query_feedback" and len(stored["cases"]) == 6

    answer_preview = build_query_dataset_preview("query_answer", "脱敏回答", DEMO_ANSWER_CASES)
    assert answer_preview["source_type"] == "query_answer_synthetic"
    assert answer_preview["pending_manual_count"] == 1
    assert answer_preview["available_versions"] == ["gap_communicated", "legacy"]


def test_query_dataset_import_rejects_unsafe_or_mismatched_inputs():
    base = dict(DEMO_FEEDBACK_CASES[0])
    bad_cases = [
        ("unknown field", {**base, "external_source": {"url": "x"}}),
        ("url text", {**base, "question": "请访问 https://evil.example/data 查询"}),
        ("script text", {**base, "expected_basis": "<script>alert(1)</script>"}),
        ("path ref", {**base, "source_refs": ["C:\\Users\\secret\\trace.json"]}),
        ("credential text", {**base, "expected_basis": "Bearer abc password=123"}),
        ("non-era5 param", {**base, "params": {**base["params"], "data_type": "observed"}}),
        ("unknown param", {**base, "params": {**base["params"], "station_id": "54511"}}),
        ("missing source", {**base, "frozen_sources": []}),
        ("mismatched source", {**base, "frozen_sources": [
            {**base["frozen_sources"][0], "city": EMPTY_CITY.city,
             "lat": EMPTY_CITY.era5_point["lat"],
             "lon": EMPTY_CITY.era5_point["lon"]}]}),
        ("italic source", {**base, "frozen_sources": [
            {**base["frozen_sources"][0], "data_type": "gfs"}]}),
        ("external data source", {**base, "frozen_sources": [
            {**base["frozen_sources"][0], "data_source": "custom_api"}]}),
        ("row unknown field", {**base, "frozen_sources": [
            {**base["frozen_sources"][0], "rows": [
                {**base["frozen_sources"][0]["rows"][0], "script": "evil"}]}]}),
        ("time span", {**base, "params": {
            **base["params"],
            "start_time": "2025-01-01T00:00:00+08:00",
            "end_time": "2025-03-01T00:00:00+08:00",
        }}),
        ("bad answer shape", {**base, "expected": {**base["expected"], "kind": "weird"}}),
        ("feedback with answers", {**base, "answer_variants": {"legacy": "hi"}}),
    ]
    for label, case in bad_cases:
        with pytest.raises(DatasetImportError) as caught:
            build_query_dataset_preview("query_feedback", "校验", [case])
        assert caught.value.errors, label

    with pytest.raises(DatasetImportError) as caught:
        build_query_dataset_preview("query_feedback", "超过上限", [DEMO_FEEDBACK_CASES[0]] * 21)
    assert "cases" in _errors(caught.value)

    answer_case = dict(DEMO_ANSWER_CASES[0])
    missing_source = {key: value for key, value in answer_case.items() if key != "answer_source"}
    with pytest.raises(DatasetImportError) as caught:
        build_query_dataset_preview("query_answer", "缺来源", [missing_source])
    assert "cases[0].answer_source" in _errors(caught.value)

    with pytest.raises(DatasetImportError) as caught:
        build_query_dataset_preview("query_feedback", "错误阶段", [DEMO_FEEDBACK_CASES[0]])
        build_query_dataset_preview("query_answer", "错误阶段", [DEMO_FEEDBACK_CASES[0]])
    assert caught.value.errors

    with pytest.raises(DatasetImportError) as caught:
        build_query_dataset_preview("query_feedback", "过大", [{
            **base,
            "frozen_sources": [{**base["frozen_sources"][0], "rows": [
                {"time": "2025-11-01T08:00:00+08:00", "temperature_2m": 18.5}
                for _ in range(2001)
            ]}],
        }])
    assert caught.value.errors


def test_empty_answer_variant_intersection_is_reported(store):
    case_a = dict(DEMO_ANSWER_CASES[0])
    case_b = {**DEMO_ANSWER_CASES[0], "question": "另一个问题",
              "answer_variants": {"other": case_a["answer_variants"]["legacy"]}}
    preview = build_query_dataset_preview("query_answer", "无交集", [case_a, case_b])
    assert preview["available_versions"] == []


@pytest.mark.asyncio
async def test_imported_dataset_runs_offline_without_network(tmp_path, monkeypatch):
    class _NetworkBlocked(RuntimeError):
        pass

    def _blocked(*args, **kwargs):
        raise _NetworkBlocked("网络访问被禁止")

    import http.client
    import httpx
    import requests
    import socket
    import urllib.request

    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(httpx.AsyncClient, "send", _blocked)
    monkeypatch.setattr(requests.Session, "request", _blocked)
    monkeypatch.setattr(http.client.HTTPConnection, "connect", _blocked)
    monkeypatch.setattr(urllib.request, "urlopen", _blocked)

    store = EvaluationStore(tmp_path / "evaluations", PROJECT, OWNER)
    jobs = EvaluationJobs(tmp_path / "evaluations")
    preview = build_query_dataset_preview("query_feedback", "离线问数", [DEMO_FEEDBACK_CASES[0]])
    saved = save_query_dataset(store, "query_feedback", "离线问数",
                               [DEMO_FEEDBACK_CASES[0]], preview["preview_hash"])
    job = enqueue_query_experiment(
        jobs, store, PROJECT, OWNER, dataset_id=saved["dataset_id"],
        kind=KIND_FEEDBACK, evaluator_name=FEEDBACK_EVALUATOR["name"],
        evaluator_version=FEEDBACK_EVALUATOR["version"], variant="legacy",
    )
    handler = make_query_experiment_handler(store)
    finished = None
    while finished is None or finished.job_id != job.job_id:
        finished = await jobs.poll_once(PROJECT, {KIND_FEEDBACK: handler})
    assert finished.status == "completed", finished.error
    assert finished.result["evaluation_run_id"]
    # Unknown source / missing frozen data never falls back to online fetching.
    broken = dict(DEMO_FEEDBACK_CASES[0])
    broken["frozen_sources"] = [{
        **broken["frozen_sources"][0], "city": EMPTY_CITY.city,
        "lat": EMPTY_CITY.era5_point["lat"],
        "lon": EMPTY_CITY.era5_point["lon"]}]
    with pytest.raises(DatasetImportError):
        build_query_dataset_preview("query_feedback", "缺冻结源", [broken])

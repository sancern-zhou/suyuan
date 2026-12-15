import asyncio
import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

import pytest

from app.agent.evaluation import (
    CaseScore,
    EvaluationStore,
    EvaluationTarget,
    EvaluatorVersion,
    RunManifest,
    compare_runs,
    run_evaluation,
)
from app.agent.evaluation.store import _canonical_json, _digest, _filesystem_path


@pytest.fixture
def store(tmp_path):
    return EvaluationStore(tmp_path, "guangdong", "owner-1")


def _manifest(version="2"):
    return RunManifest(
        EvaluationTarget("rule_model", "batch"), EvaluatorVersion("test", version),
        "checker", {"code": "v1"},
    )


def test_content_addressing_and_scope(store):
    payload = {"meta": {"z": 2, "a": 1}, "cases": []}
    expected = hashlib.sha256(b'{"cases":[],"meta":{"a":1,"z":2}}').hexdigest()
    artifact_id = store.put("dataset", payload)
    assert artifact_id == expected
    assert store.put("dataset", {"cases": [], "meta": {"a": 1, "z": 2}}) == artifact_id
    assert store.put("dataset", {"cases": [{"id": "new"}]}) != artifact_id
    payload["meta"]["z"] = 3
    fetched = store.get("dataset", artifact_id)
    assert fetched == {"cases": [], "meta": {"a": 1, "z": 2}}
    fetched["meta"].clear()
    assert store.get("dataset", artifact_id)["meta"] == {"a": 1, "z": 2}
    with pytest.raises(FileNotFoundError):
        store.get("snapshot", artifact_id)
    for project, owner in [("guangdong", "owner-2"), ("xuchang", "owner-1")]:
        with pytest.raises(FileNotFoundError):
            EvaluationStore(store.root, project, owner).get("dataset", artifact_id)


def test_untrusted_scope_values_are_hashed(tmp_path):
    store = EvaluationStore(tmp_path, r"\\?\C:\CON", "../NUL:stream")
    artifact_id = store.put("con", {"标记": True})
    assert store.get("con", artifact_id) == {"标记": True}
    root = _filesystem_path(tmp_path)
    (path,) = root.rglob("*.json")
    project, owner, kind, name = path.relative_to(root).parts
    assert project.startswith("p-") and len(project) == 66
    assert owner.startswith("o-") and len(owner) == 66
    assert (kind, name) == ("kind-con", f"{artifact_id}.json")


@pytest.mark.parametrize("component", ["../run", "..", r"a\b", "C:foo", "a.", "a ", "RUN"])
def test_invalid_artifact_path_components(store, component):
    with pytest.raises(ValueError, match="kind"):
        store.put(component, {})
    with pytest.raises(ValueError, match="ID"):
        store.get("run", component)


@pytest.mark.parametrize("payload", [{"x": float("nan")}, {"x": (1, 2)}, {"x": {1: "value"}}])
def test_non_json_payload_rejected(store, payload):
    with pytest.raises(ValueError):
        store.put("dataset", payload)


def test_redirected_scope_is_rejected(store):
    artifact_id = store.put("run", {"x": 1})
    (artifact,) = _filesystem_path(store.root).rglob("*.json")
    kind_dir = artifact.parent
    renamed = kind_dir.with_name("redirect-target")
    kind_dir.rename(renamed)
    try:
        kind_dir.symlink_to(renamed, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Directory symlinks unavailable: {exc}")
    with pytest.raises(ValueError, match="symlinks or junctions"):
        store.get("run", artifact_id)
    with pytest.raises(ValueError, match="symlinks or junctions"):
        store.put("run", {"x": 2})


def test_concurrent_writers_never_replace_artifact(store):
    payload = {"value": "雨" * 1000}
    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(lambda _: store.put("snapshot", payload), range(20)))
    (artifact_id,) = set(ids)
    assert store.get("snapshot", artifact_id) == payload
    (artifact,) = _filesystem_path(store.root).rglob("*.json")
    assert list(artifact.parent.iterdir()) == [artifact]
    artifact.write_bytes(b"{}")
    with pytest.raises(ValueError, match="content ID"):
        store.get("snapshot", artifact_id)
    with pytest.raises(ValueError, match="content ID"):
        store.put("snapshot", payload)
    assert artifact.read_bytes() == b"{}"


@pytest.mark.asyncio
async def test_runner_and_comparison(store):
    dataset = {"cases": [{"id": "a", "target": 1}, {"id": "b", "target": 2}]}
    dataset_id = store.put("dataset", dataset)
    baseline_snapshot = store.put("snapshot", {"version": "v1", "prediction": 1})
    candidate_snapshot = store.put("snapshot", {"version": "v2"})
    loop_thread = threading.get_ident()

    def baseline_executor(case, snapshot):
        assert threading.get_ident() != loop_thread
        case["target"] = -1
        return {"prediction": snapshot.pop("prediction")}

    async def candidate_executor(case, snapshot):
        await asyncio.sleep(0)
        assert snapshot["version"] == "v2"
        return {"prediction": case["target"]}

    async def evaluator(case, output):
        accuracy = int(output.pop("prediction") == case["target"])
        return {"accuracy": accuracy, "quality": accuracy * 0.5}

    baseline_id = await run_evaluation(store, dataset_id, baseline_snapshot, baseline_executor, evaluator)
    candidate_id = await run_evaluation(store, dataset_id, candidate_snapshot, candidate_executor, evaluator)
    assert baseline_id != candidate_id
    assert candidate_id == await run_evaluation(
        store, dataset_id, candidate_snapshot, candidate_executor, evaluator
    )
    run = store.get("run", baseline_id)
    assert run["dataset_id"] == dataset_id
    assert run["snapshot_id"] == baseline_snapshot
    assert run["outputs"] == {"a": {"prediction": 1}, "b": {"prediction": 1}}
    score = store.get("score", run["score_ids"]["b"])
    assert score["case_id"] == "b"
    assert score["metrics"] == {"accuracy": 0.0, "quality": 0.0}
    assert score["output_hash"] == hashlib.sha256(b'{"prediction":1}').hexdigest()
    assert store.get("dataset", dataset_id) == dataset

    comparison = compare_runs(store, baseline_id, candidate_id)
    assert comparison.baseline_run_id == baseline_id
    assert comparison.candidate_run_id == candidate_id
    assert comparison.baseline == {"accuracy": 0.5, "quality": 0.25}
    assert comparison.candidate == {"accuracy": 1.0, "quality": 0.5}
    assert comparison.deltas == {"accuracy": 0.5, "quality": 0.25}
    # 旧调用（无 manifest 的评分记录）在新返回结构里同样得到完整统计。
    assert comparison.total_cases == 2
    assert comparison.baseline_counts == {"scored": 2, "unknown": 0, "unsupported": 0, "failed": 0}
    assert comparison.candidate_counts == comparison.baseline_counts
    assert comparison.baseline_coverage == comparison.candidate_coverage == 1.0
    assert comparison.paired_coverage == 1.0
    assert comparison.mean_comparison == "paired_means"
    assert [row["case_id"] for row in comparison.cases] == ["a", "b"]
    assert all(row["relation"] == "paired" for row in comparison.cases)
    assert comparison.cases[0]["metric_deltas"] == {"accuracy": 0.0, "quality": 0.0}
    assert comparison.cases[1]["metric_deltas"] == {"accuracy": 1.0, "quality": 0.5}

    run["outputs"]["b"]["prediction"] = 42
    tampered_run_id = store.put("run", run)
    with pytest.raises(ValueError, match="score does not match"):
        compare_runs(store, baseline_id, tampered_run_id)

    other_dataset = store.put("dataset", {**dataset, "version": "other"})
    other_run_id = await run_evaluation(
        store, other_dataset, candidate_snapshot, candidate_executor, evaluator
    )
    with pytest.raises(ValueError, match="same dataset"):
        compare_runs(store, baseline_id, other_run_id)

    other_run_id = await run_evaluation(
        store, dataset_id, candidate_snapshot, candidate_executor, lambda *_: {"other": 1}
    )
    with pytest.raises(ValueError, match="same metric names"):
        compare_runs(store, baseline_id, other_run_id)


@pytest.mark.asyncio
async def test_runner_validates_dataset_before_execution(store):
    dataset_id = store.put("dataset", {"cases": [{"id": "a"}, {"id": "a"}]})
    snapshot_id = store.put("snapshot", {})

    def executor(*_):
        pytest.fail("Invalid dataset reached the executor")

    with pytest.raises(ValueError, match="unique"):
        await run_evaluation(store, dataset_id, snapshot_id, executor, executor)


@pytest.mark.asyncio
async def test_invalid_metric_does_not_publish_partial_run(store):
    dataset_id = store.put("dataset", {"cases": [{"id": "a"}, {"id": "b"}]})
    snapshot_id = store.put("snapshot", {})

    def evaluator(case, output):
        return {"accuracy": 1 if case["id"] == "a" else float("inf")}

    with pytest.raises(ValueError, match="finite"):
        await run_evaluation(store, dataset_id, snapshot_id, lambda *_: None, evaluator)
    assert len(list(_filesystem_path(store.root).rglob("*.json"))) == 2


@pytest.mark.asyncio
async def test_compare_reports_status_counts_coverage_and_lost_cases(store):
    """十例中八例双方评分、两例候选评测失败：配对均值相同，覆盖率降到 0.8。"""
    dataset_id = store.put("dataset", {"cases": [{"id": f"case-{index}"} for index in range(10)]})
    snapshot_id = store.put("snapshot", {"value": 1})
    manifest = _manifest()

    def baseline_evaluator(case, _):
        return CaseScore({"accuracy": 0.0 if case["id"] in ("case-8", "case-9") else 1.0})

    def candidate_evaluator(case, _):
        if case["id"] in ("case-8", "case-9"):
            raise RuntimeError("candidate evaluation failed")
        return CaseScore({"accuracy": 1.0})

    baseline_id = await run_evaluation(store, dataset_id, snapshot_id, lambda *_: None,
                                       baseline_evaluator, manifest=manifest,
                                       continue_on_case_error=True)
    candidate_id = await run_evaluation(store, dataset_id, snapshot_id, lambda *_: None,
                                        candidate_evaluator, manifest=manifest,
                                        continue_on_case_error=True)

    comparison = compare_runs(store, baseline_id, candidate_id)
    assert comparison.total_cases == 10
    assert comparison.baseline_counts == {"scored": 10, "unknown": 0, "unsupported": 0, "failed": 0}
    assert comparison.candidate_counts == {"scored": 8, "unknown": 0, "unsupported": 0, "failed": 2}
    assert comparison.baseline_coverage == 1.0
    assert comparison.candidate_coverage == 0.8
    assert comparison.paired_coverage == 0.8
    assert comparison.paired_count == 8
    # 只有双方均评分的八例进入均值：两侧都是 1.0，均值差为零。
    assert comparison.baseline == {"accuracy": 1.0}
    assert comparison.candidate == {"accuracy": 1.0}
    assert comparison.deltas == {"accuracy": 0.0}
    assert comparison.mean_comparison == "paired_means"
    lost = [row for row in comparison.cases if row["relation"] == "lost_scoring"]
    assert {row["case_id"] for row in lost} == {"case-8", "case-9"}
    for row in lost:
        assert row["baseline_status"] == "scored"
        assert row["candidate_status"] == "failed"
        assert "metric_deltas" not in row
    paired_rows = [row for row in comparison.cases if row["relation"] == "paired"]
    assert len(paired_rows) == 8
    assert all(row["metric_deltas"] == {"accuracy": 0.0} for row in paired_rows)
    assert [row["case_id"] for row in comparison.cases] == sorted(row["case_id"] for row in comparison.cases)


@pytest.mark.asyncio
async def test_compare_paired_deltas_cancel_out_one_up_one_down(store):
    dataset_id = store.put("dataset", {"cases": [{"id": "a"}, {"id": "b"}]})
    manifest = _manifest()

    def evaluator(case, output):
        return CaseScore({"accuracy": float(output["correct"])})

    baseline_id = await run_evaluation(
        store, dataset_id, store.put("snapshot", {"flip": False}),
        lambda case, snapshot: {"correct": case["id"] != "a"}, evaluator, manifest=manifest)
    candidate_id = await run_evaluation(
        store, dataset_id, store.put("snapshot", {"flip": True}),
        lambda case, snapshot: {"correct": case["id"] == "a"}, evaluator, manifest=manifest)

    comparison = compare_runs(store, baseline_id, candidate_id)
    assert comparison.baseline == {"accuracy": 0.5}
    assert comparison.candidate == {"accuracy": 0.5}
    assert comparison.deltas == {"accuracy": 0.0}
    assert comparison.paired_coverage == 1.0
    assert comparison.mean_comparison == "paired_means"
    deltas = {row["case_id"]: row["metric_deltas"]["accuracy"] for row in comparison.cases}
    assert deltas == {"a": 1.0, "b": -1.0}


@pytest.mark.asyncio
async def test_compare_without_paired_cases_reports_no_comparison(store):
    dataset_id = store.put("dataset", {"cases": [{"id": "a"}, {"id": "b"}, {"id": "c"}]})
    snapshot_id = store.put("snapshot", {"value": 1})
    manifest = _manifest()

    def candidate_evaluator(case, _):
        return CaseScore(status="unknown", details={"reason": "no label"})

    baseline_id = await run_evaluation(store, dataset_id, snapshot_id, lambda *_: None,
                                       lambda *_: CaseScore({"accuracy": 1.0}), manifest=manifest)
    candidate_id = await run_evaluation(store, dataset_id, snapshot_id, lambda *_: None,
                                        candidate_evaluator, manifest=manifest)

    comparison = compare_runs(store, baseline_id, candidate_id)
    assert comparison.paired_count == 0
    assert comparison.baseline == {} and comparison.candidate == {} and comparison.deltas == {}
    assert comparison.mean_comparison == "no_paired_cases"
    assert comparison.candidate_counts == {"scored": 0, "unknown": 3, "unsupported": 0, "failed": 0}
    assert comparison.candidate_coverage == 0.0 and comparison.paired_coverage == 0.0
    assert {row["relation"] for row in comparison.cases} == {"lost_scoring"}
    assert all("metric_deltas" not in row for row in comparison.cases)


@pytest.mark.asyncio
async def test_compare_counts_mixed_unscored_statuses(store):
    dataset_id = store.put("dataset", {"cases": [{"id": code} for code in ("a", "b", "c", "d")]})
    snapshot_id = store.put("snapshot", {"value": 1})
    manifest = _manifest()
    statuses = {"a": "scored", "b": "unknown", "c": "unsupported", "d": "failed"}

    def candidate_evaluator(case, _):
        status = statuses[case["id"]]
        return CaseScore({"accuracy": 1.0}) if status == "scored" else CaseScore(status=status)

    baseline_id = await run_evaluation(store, dataset_id, snapshot_id, lambda *_: None,
                                       lambda *_: CaseScore({"accuracy": 1.0}), manifest=manifest)
    candidate_id = await run_evaluation(store, dataset_id, snapshot_id, lambda *_: None,
                                        candidate_evaluator, manifest=manifest)

    comparison = compare_runs(store, baseline_id, candidate_id)
    assert comparison.candidate_counts == {"scored": 1, "unknown": 1, "unsupported": 1, "failed": 1}
    assert comparison.candidate_coverage == 0.25 and comparison.paired_coverage == 0.25
    relations = {row["case_id"]: row["relation"] for row in comparison.cases}
    assert relations == {"a": "paired", "b": "lost_scoring", "c": "lost_scoring", "d": "lost_scoring"}
    assert comparison.cases[0]["metric_deltas"] == {"accuracy": 0.0}


@pytest.mark.asyncio
async def test_compare_rejects_incomparable_evaluator_version(store):
    dataset_id = store.put("dataset", {"cases": [{"id": "a"}]})
    snapshot_id = store.put("snapshot", {"value": 1})
    baseline_id = store.put("run", {
        "dataset_id": dataset_id, "snapshot_id": snapshot_id,
        "manifest": asdict(_manifest(version="2")), "score_ids": {}, "outputs": {},
    })
    candidate_id = store.put("run", {
        "dataset_id": dataset_id, "snapshot_id": snapshot_id,
        "manifest": asdict(_manifest(version="3")), "score_ids": {}, "outputs": {},
    })
    with pytest.raises(ValueError, match="same target"):
        compare_runs(store, baseline_id, candidate_id)


@pytest.mark.asyncio
async def test_compare_rejects_unsupported_score_status(store):
    dataset_id = store.put("dataset", {"cases": [{"id": "a"}]})
    snapshot_id = store.put("snapshot", {"value": 1})
    output = {"prediction": 1}
    score = {
        "case_id": "a", "dataset_id": dataset_id, "snapshot_id": snapshot_id,
        "output_hash": _digest(_canonical_json(output)),
        "metrics": {"accuracy": 1.0}, "status": "bogus",
    }
    run = {
        "dataset_id": dataset_id, "snapshot_id": snapshot_id,
        "score_ids": {"a": store.put("score", score)}, "outputs": {"a": output},
    }
    run_id = store.put("run", run)
    with pytest.raises(ValueError, match="unsupported evaluation status"):
        compare_runs(store, run_id, run_id)


def _craft_run(store, dataset_id, snapshot_id, scores):
    """按显式评分载荷构造 run（不执行），用于伪造损坏的评分记录。"""
    outputs = {case_id: {"prediction": case_id} for case_id in scores}
    score_ids = {
        case_id: store.put("score", {
            "case_id": case_id, "dataset_id": dataset_id, "snapshot_id": snapshot_id,
            "output_hash": _digest(_canonical_json(outputs[case_id])),
            **score,
        })
        for case_id, score in scores.items()
    }
    return store.put("run", {
        "dataset_id": dataset_id, "snapshot_id": snapshot_id,
        "score_ids": score_ids, "outputs": outputs,
    })


def test_compare_rejects_scored_metrics_missing_on_the_only_scored_side(store):
    """基线 scored 但 metrics 为空、候选 failed：不能凭“已评分”虚增覆盖率。"""
    dataset_id = store.put("dataset", {"cases": [{"id": "a"}]})
    snapshot_id = store.put("snapshot", {"value": 1})
    baseline_id = _craft_run(store, dataset_id, snapshot_id,
                             {"a": {"status": "scored", "metrics": {}}})
    candidate_id = _craft_run(store, dataset_id, snapshot_id,
                              {"a": {"status": "failed", "metrics": {}}})
    with pytest.raises(ValueError, match="nonempty"):
        compare_runs(store, baseline_id, candidate_id)


def test_compare_rejects_scored_metrics_missing_on_the_candidate_side(store):
    """基线 unknown、候选 scored 但 metrics 为空：同样必须报错。"""
    dataset_id = store.put("dataset", {"cases": [{"id": "a"}]})
    snapshot_id = store.put("snapshot", {"value": 1})
    baseline_id = _craft_run(store, dataset_id, snapshot_id,
                             {"a": {"status": "unknown", "metrics": {}}})
    candidate_id = _craft_run(store, dataset_id, snapshot_id,
                              {"a": {"status": "scored", "metrics": {}}})
    with pytest.raises(ValueError, match="nonempty"):
        compare_runs(store, baseline_id, candidate_id)


def test_compare_rejects_illegal_metric_value_on_a_single_scored_side(store):
    """单侧 scored 携带非数值指标（另一侧 unknown）也要通过 _metrics 校验。"""
    dataset_id = store.put("dataset", {"cases": [{"id": "a"}]})
    snapshot_id = store.put("snapshot", {"value": 1})
    baseline_id = _craft_run(store, dataset_id, snapshot_id,
                             {"a": {"status": "scored", "metrics": {"accuracy": "high"}}})
    candidate_id = _craft_run(store, dataset_id, snapshot_id,
                              {"a": {"status": "unknown", "metrics": {}}})
    with pytest.raises(ValueError, match="numeric"):
        compare_runs(store, baseline_id, candidate_id)

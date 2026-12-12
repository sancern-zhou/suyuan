import asyncio
import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.agent.evaluation import EvaluationStore, compare_runs, run_evaluation
from app.agent.evaluation.store import _filesystem_path


@pytest.fixture
def store(tmp_path):
    return EvaluationStore(tmp_path, "guangdong", "owner-1")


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

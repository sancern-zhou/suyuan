import json
from pathlib import Path

import pytest

from app.services.jiangsu_fault_reason_graph import build_index, graph_from_dict
from app.services.jiangsu_fault_reason_graph.knowledge_review import review_relations, validate_local_package
from app.services.jiangsu_fault_reason_graph.retrieve import ClueGroup, IndexReleaseError, Purpose

ROOT = Path(__file__).resolve().parents[3] / "projects/jiangsu-ops/fault_reason_graph"
GROUP = ClueGroup(("phenomenon.pm.flow_alarm",), factor="PM10", device_model="TE-SHARP5030i")


def _read(folder):
    return json.loads((ROOT / folder / "sharp5030i_pm10.json").read_text(encoding="utf-8"))


GRAPH = graph_from_dict(_read("models"))


def _sources(local, project="jiangsu-ops", device=None):
    return [s for row in review_relations(GRAPH, GROUP, project=project, local=local, device_id=device)
            for s in row["sources"]]


def test_draft_and_source_labels():
    with pytest.raises(IndexReleaseError, match="厂家手册仅供离线审核"):
        build_index(GRAPH, purpose=Purpose.PRODUCTION)
    local = _read("local")
    local["records"].append(dict(local["records"][0], kind="work_order_batch", ref="synthetic",
                                 text="合成工单样本"))
    sources = _sources(local)
    assert {s["origin"] for s in sources} == {"厂家手册", "本地运行记录", "本地工单"}
    assert all(s["level"] == "型号" and s["status"] == "draft" for s in sources)
    assert sum(s["origin"] == "厂家手册" for s in sources) == len(GRAPH.edges) == 9


def test_project_and_device_scope_and_withdrawal():
    local = _read("local")
    item = dict(local["records"][0], level="device", device_id="demo-a", ref="fixture")
    local["records"].append(item)
    assert _sources(local, "guangdong", "demo-a") == _sources(None, "guangdong")
    assert len(_sources(local, device="demo-a")) == 12
    assert len(_sources(local)) == len(_sources(local, device="demo-b")) == 11
    item["status"] = "revoked"
    assert len(_sources(local, device="demo-a")) == 11
    item.update(status="draft", level="model")
    with pytest.raises(ValueError):
        _sources(local)


@pytest.mark.parametrize("model,factor", [(None, "PM10"), ("TH-2000PM", "PM10"),
                                         ("TE-SHARP5030i", "PM2.5")])
def test_model_and_factor_limits(model, factor):
    group = ClueGroup(GROUP.phenomena, factor=factor, device_model=model)
    assert not review_relations(GRAPH, group, project="jiangsu-ops", local=_read("local"))


def test_reject_stale_or_invalid_local_source():
    for key, value in [("edge_id", "missing"), ("level", "industry"), ("kind", "manufacturer_manual")]:
        local = _read("local")
        local["records"][0][key] = value
        with pytest.raises(ValueError):
            _sources(local)
    with pytest.raises(ValueError):
        _sources(dict(_read("local"), model_digest="different"))


def test_repository_local_packages():
    for path in (ROOT / "local").rglob("*.json"):
        graph = graph_from_dict(json.loads((ROOT / "models" / path.name).read_text(encoding="utf-8")))
        validate_local_package(graph, json.loads(path.read_text(encoding="utf-8")),
                               project="jiangsu-ops", repository=True)


@pytest.mark.parametrize("change", [
    {"level": "device"}, {"level": "device", "device_id": " "}, {"device_id": "demo"},
    {"status": "published"}, {"status": "approved"}, {"ref": ""}, {"text": 42},
    {"raw_order": "synthetic"},
])
def test_invalid_record_rejected_before_filtering(change):
    local = _read("local")
    local["records"][0].update(change)
    with pytest.raises(ValueError):
        _sources(local)


def test_repository_rejects_even_revoked_device():
    local = _read("local")
    local["records"][0].update(level="device", device_id="demo", status="revoked")
    with pytest.raises(ValueError, match="只留在现场"):
        validate_local_package(GRAPH, local, project="jiangsu-ops", repository=True)


def test_package_scope_and_conflicting_evidence():
    local = _read("local")
    for change in ({"project": "other"}, {"model": "other"}, {"extra": []}, {"records": None}):
        with pytest.raises(ValueError):
            validate_local_package(GRAPH, dict(local, **change), project="jiangsu-ops")
    local["records"].append(dict(local["records"][0], status="revoked"))
    with pytest.raises(ValueError, match="重复"):
        _sources(local)

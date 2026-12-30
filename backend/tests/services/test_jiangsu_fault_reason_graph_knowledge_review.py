import runpy
import json
from pathlib import Path

import pytest

from app.services.jiangsu_fault_reason_graph import build_index, graph_from_dict
from app.services.jiangsu_fault_reason_graph.knowledge_review import (
    review_overview, review_relations, validate_local_package,
)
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
    assert sum(s["origin"] == "厂家手册" for s in sources) == 14


def test_project_and_device_scope_and_withdrawal():
    local = _read("local")
    item = dict(local["records"][0], level="device", device_id="demo-a", ref="fixture")
    local["records"].append(item)
    assert _sources(local, "guangdong", "demo-a") == _sources(None, "guangdong")
    assert len(_sources(local, device="demo-a")) == len(_sources(None)) + 3
    assert len(_sources(local)) == len(_sources(local, device="demo-b")) == len(_sources(None)) + 2
    item["status"] = "revoked"
    assert len(_sources(local, device="demo-a")) == len(_sources(None)) + 2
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


def test_measurement_checks_have_distinct_manual_sources():
    rows = review_relations(GRAPH, GROUP, project="guangdong")
    checks = {r["id"]: r for r in rows if r["source"] == "cause.flow.measurement"}
    pages = {"pressure_alarm": 199, "orifice": 280, "feedback": 276, "reference_flow": 47}
    assert set(checks) == {"e.sharp." + key for key in pages}
    for key, page in pages.items():
        source, = checks["e.sharp." + key]["sources"]
        assert source["origin"] == "厂家手册"
        assert source["ref"].endswith(f"#page={page}")
    assert "Pressure/Vacuum Alarms" in checks["e.sharp.pressure_alarm"]["sources"][0]["text"]


@pytest.mark.parametrize("alarm,page,checks", [
    ("beta", 197, {"beta_trend": 197, "beta_limits": 197}),
    ("neph_cal", 198, {"neph_flow": 198}),
    ("led_current", 198, {"led_link": 198}),
    ("neph_rh", 198, {"rh_cal": 198}),
    ("ambient_rh", 198, {"ambient_link": 198}),
    ("sample_rh", 198, {"heater_mode": 37, "heater_link": 198}),
    ("flow_temp", 198, {"temp_link": 198, "temp_comp": 36}),
    ("tape_counter", 197, {"count_limit": 129, "reel": 197, "photo": 197}),
    ("tape_change", 197, {"reel": 197, "drive": 197}),
    ("bench", 197, {"cam": 197}),
    ("vacuum", 199, {"vac_limits": 139, "vac_sensor": 199}),
    ("pm_negative", 199, {"heater_beta": 199, "pm_limits": 199}),
    ("avg_sharp_negative", 199, {"avg_zero": 199, "avg_limits": 143}),
])
def test_manual_alarm_paths_are_isolated(alarm, page, checks):
    group = ClueGroup(("phenomenon.pm." + alarm,), factor="PM10", device_model="TE-SHARP5030i")
    rows = review_relations(GRAPH, group, project="jiangsu-ops", local=_read("local"))
    expected = {"e.sharp." + alarm: page}
    expected.update({f"e.sharp.{alarm}.{key}": value for key, value in checks.items()})
    assert {row["id"] for row in rows} == set(expected)
    for row in rows:
        source, = row["sources"]
        assert source["origin"] == "厂家手册" and source["status"] == "draft"
        assert source["ref"].endswith(f"#page={expected[row['id']]}")


def test_generic_high_pm_does_not_imply_negative_concentration():
    group = ClueGroup(("phenomenon.pm.high",), factor="PM10", device_model="TE-SHARP5030i")
    assert not review_relations(GRAPH, group, project="jiangsu-ops", local=_read("local"))


def test_overview_preserves_drilldown_and_project_boundary():
    rows = review_relations(GRAPH, GROUP, project="jiangsu-ops", local=_read("local"))
    cards = review_overview(rows)
    assert len(cards) == 3
    assert {key for c in cards for key in [c["id"], *c["checks"]]} == {r["id"] for r in rows}
    assert {s["id"] for c in cards for s in c["local"]} == {
        "e.spot_change.check_log", "e.sharp.check_zero",
    }
    assert all(c["manual"]["origin"] == "厂家手册" for c in cards)
    other = review_relations(GRAPH, GROUP, project="guangdong", local=_read("local"))
    assert not any(c["local"] for c in review_overview(other))
    assert review_overview([]) == []


def test_jiangsu_evidence_uses_complete_windows_and_auditable_refs():
    local = _read("local")
    rows = review_relations(GRAPH, GROUP, project="jiangsu-ops", local=local)
    evidence = {s["id"]: s for c in review_overview(rows) for s in c["local"]}
    k1 = evidence["e.spot_change.check_log"]
    k2 = evidence["e.sharp.check_zero"]
    assert "34/52" in k1["text"] and "16 例缺测" in k1["text"]
    assert "11 个连续 12 点" in k2["text"]
    for item, key in [(k1, "K1"), (k2, "K2")]:
        path, version, section = item["ref"].split()
        document = (ROOT / path).read_text(encoding="utf-8")
        assert version in document.splitlines()[0] and section == key and f"| {key} |" in document
        assert item["status"] == "draft" and item["origin"] == "本地运行记录"


def test_offline_flow_experiment_arm_isolation():
    module = runpy.run_path(str(ROOT / "experiment/flow_guidance.py"))
    render = module["render_arms"]
    matches = module["arm_matches"]
    texts = render(project="jiangsu-ops", group=GROUP)
    assert texts["A"] == "" and "江苏" not in texts["B"]
    assert texts["C"].startswith(texts["B"]) and len(texts["C"]) <= 350
    assert "固定时段" in texts["C"] and "压差和真空" in texts["C"]
    for arm in texts:
        for actual, content in texts.items():
            assert matches("任务说明\n" + content, arm, texts) == (actual == arm)
    assert not matches(texts["C"][:-1], "C", texts)
    assert not matches(texts["B"] * 2, "B", texts)
    assert not matches(texts["C"][:-1], "B", texts)
    with pytest.raises(ValueError):
        render(project="guangdong", group=GROUP)
    with pytest.raises(ValueError):
        render(project="jiangsu-ops", group=ClueGroup(GROUP.phenomena, factor="PM10"))

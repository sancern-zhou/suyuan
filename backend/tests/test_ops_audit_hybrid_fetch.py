# -*- coding: utf-8 -*-
"""审核 hybrid 数据源与覆盖门控测试（直查改造 6.3 / 6.4 / 8.1）。

覆盖：
  - 数据源模式分发：默认 hybrid；hybrid/source 不回退本地；local（测试/回滚）保留回退；
  - operation_units 经本地维度解析：零命中显式失败、部分命中合并站点集合并返回缺口；
  - 组分站源库表单发现：访问契约驱动，sup_rf_common 排最前，不做系统表发现；
  - 覆盖状态强区分：查询失败表 → coverage incomplete → report_ready 强制 False；
    rows=0 与 query_error 互不混淆；运维单位解析缺口随报告透出；
  - 不可变证据包：按执行隔离、manifest 指纹与哈希、同执行幂等、历史不覆盖。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.ops_audit import dataset_fetcher
from app.services.ops_audit.dataset_fetcher import (
    DatasetFetchRequest,
    _audit_data_source_mode,
    _fetch_dataset_with_source,
    _write_evidence_package,
    fetch_dataset_hybrid,
)
from app.services.ops_audit.hybrid_dims import discover_sup_source_form_tables
from app.services.ops_audit.review_artifacts import build_report_input
from app.services.ops_work_order_audit_engine import WorkOrderDatasetFilter


POLICY_PATH = (
    Path(__file__).resolve().parents[2]
    / "projects/guangdong/data-ops/sync/generated/access_policy.json"
)


@pytest.fixture(autouse=True)
def _hybrid_env(monkeypatch):
    monkeypatch.setenv("OPS_AUDIT_DATA_SOURCE", "hybrid")


# ---------- 数据源模式分发 ----------


def test_default_mode_is_hybrid(monkeypatch):
    monkeypatch.delenv("OPS_AUDIT_DATA_SOURCE", raising=False)
    assert _audit_data_source_mode() == "hybrid"


def test_invalid_mode_rejected(monkeypatch):
    monkeypatch.setenv("OPS_AUDIT_DATA_SOURCE", "mart")
    with pytest.raises(ValueError, match="OPS_AUDIT_DATA_SOURCE"):
        _audit_data_source_mode()


def test_hybrid_never_falls_back_to_local(monkeypatch):
    """hybrid 下源库失败必须显式报错，不得静默改查本地副本（6.3.8）。"""
    sentinels: dict[str, object] = {}

    def _boom(filter_config, **kwargs):
        sentinels["called"] = True
        raise RuntimeError("source down")

    def _local(filter_config):
        sentinels["local"] = True
        return {"orders": []}

    monkeypatch.setattr(dataset_fetcher, "fetch_dataset_hybrid", _boom)
    import app.services.ops_work_order_audit_local as local_mod

    monkeypatch.setattr(local_mod, "fetch_dataset_local", _local)
    monkeypatch.setenv("OPS_MART_DATABASE_URL", "postgresql://fake")
    with pytest.raises(RuntimeError, match="source down"):
        _fetch_dataset_with_source(WorkOrderDatasetFilter(limit=10))
    assert sentinels.get("called") and "local" not in sentinels


def test_local_mode_keeps_source_fallback(monkeypatch):
    """local（测试/回滚入口）保留本地失败回退源库的历史行为。"""
    monkeypatch.setenv("OPS_AUDIT_DATA_SOURCE", "local")
    monkeypatch.delenv("OPS_MART_DATABASE_URL", raising=False)
    sentinel = {"orders": [1], "query_info": {}}

    def _source(filter_config, **kwargs):
        return sentinel

    monkeypatch.setattr(dataset_fetcher, "fetch_dataset", _source)
    assert _fetch_dataset_with_source(WorkOrderDatasetFilter(limit=10)) is sentinel


# ---------- operation_units 解析 ----------


def test_hybrid_units_zero_hit_raises(monkeypatch):
    """单位解析零命中显式失败：空跑审核比报错更危险。"""
    from app.services.ops_audit import hybrid_dims

    monkeypatch.setattr(
        hybrid_dims, "resolve_operation_units_to_stations",
        lambda units, conn=None: {
            "station_ids": [], "unit_matches": {}, "unmatched_units": list(units),
            "coverage_status": "partial",
        },
    )
    filt = WorkOrderDatasetFilter(limit=10, operation_units=["不存在的单位"])
    with pytest.raises(ValueError, match="零命中"):
        fetch_dataset_hybrid(filt)


def test_hybrid_units_partial_merges_stations_and_reports_gap(monkeypatch):
    from app.services.ops_audit import hybrid_dims

    captured: dict[str, object] = {}

    def _fake_fetch(filter_config, *, sup_mode=None, dims_source="source"):
        captured["station_ids"] = list(filter_config.station_ids)
        captured["dims_source"] = dims_source
        captured["sup_mode"] = sup_mode
        return {
            "query_info": {"order_filter": {}},
            "orders": [],
            "coverage": {"status": "complete", "failed_tables": [], "empty_tables": []},
        }

    monkeypatch.setattr(
        hybrid_dims, "resolve_operation_units_to_stations",
        lambda units, conn=None: {
            "station_ids": ["ST-A", "ST-B"], "unit_matches": {"单位一": 2},
            "unmatched_units": ["单位二"], "coverage_status": "partial",
        },
    )
    monkeypatch.setattr(dataset_fetcher, "fetch_dataset", _fake_fetch)
    filt = WorkOrderDatasetFilter(limit=10, station_ids=["ST-C"],
                                  operation_units=["单位一", "单位二"],
                                  order_types=["Check"])
    dataset = fetch_dataset_hybrid(filt)
    assert captured["station_ids"] == ["ST-A", "ST-B", "ST-C"]
    assert captured["dims_source"] == "local"
    assert dataset["query_info"]["data_source_mode"] == "hybrid"
    resolution = dataset["coverage"]["operation_units_resolution"]
    assert resolution["unmatched_units"] == ["单位二"]
    assert "单位二" in dataset["coverage"]["unit_resolution_gap"]


# ---------- 组分站源库表单发现（契约驱动） ----------


def test_sup_discovery_contract_driven():
    tables = discover_sup_source_form_tables()
    assert tables, "契约无 sup_rf_* 条目"
    assert tables[0].lower() == "sup_rf_common", "sup_rf_common 必须排最前（主载体）"
    assert all(name.lower().startswith("sup_rf_") for name in tables)
    # 与访问契约逐条对账
    policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    expected = {
        (entry.get("source_table") or "").split(".", 1)[-1].strip()
        for name, entry in policy["tables"].items()
        if name.startswith("sup_rf_") and entry.get("policy") == "source_only"
    }
    assert set(tables) == expected


# ---------- 覆盖状态与报告门控 ----------


def _final_issue_list() -> dict:
    return {
        "items": [
            {"issue_id": "I1", "issue_group_id": "G1", "needs_manual_review": False,
             "working_order_code": "WO-1", "rule_id": "r1"},
        ],
        "pending_semantic_reviews": [],
    }


def test_failed_table_blocks_report_ready():
    report = build_report_input(
        _final_issue_list(),
        coverage={
            "status": "incomplete",
            "failed_tables": ["RF_W_INSPECTION"],
            "empty_tables": [],
        },
    )
    assert report["report_ready"] is False
    assert "RF_W_INSPECTION" in report["coverage"]["blocked_reason"]
    assert report["coverage"]["status"] == "incomplete"


def test_embedded_coverage_also_gates():
    final = _final_issue_list()
    final["coverage"] = {"status": "incomplete", "failed_tables": ["QA_OZONECALIBRATION"]}
    report = build_report_input(final)
    assert report["report_ready"] is False


def test_zero_rows_is_not_incomplete():
    """rows=0（显式空结果）不阻断报告；与查询失败互不混淆。"""
    report = build_report_input(
        _final_issue_list(),
        coverage={"status": "complete", "failed_tables": [],
                  "empty_tables": ["RF_W_PM2CHECK"]},
    )
    assert report["report_ready"] is True
    assert report["coverage"]["status"] == "complete"


def test_unit_gap_surfaced_without_blocking():
    """运维单位解析缺口随报告透出（由综述如实表达），不与表失败混同。"""
    report = build_report_input(
        _final_issue_list(),
        coverage={"status": "complete", "failed_tables": [],
                  "unit_resolution_gap": "单位二零命中"},
    )
    assert report["report_ready"] is True
    assert "单位二零命中" in report["summary"]["unit_resolution_gap"]


# ---------- 不可变证据包 ----------


def test_evidence_package_layout_and_fingerprint(monkeypatch, tmp_path):
    registry = tmp_path / "registry"
    registry.mkdir()
    monkeypatch.setenv("DATA_REGISTRY_DIR", str(registry))

    dataset = {
        "query_info": {"data_source_mode": "hybrid", "order_filter": {"status": ["Finish"]}},
        "orders": [{"WORKINGORDERCODE": "WO-1"}],
        "coverage": {"status": "complete", "failed_tables": [], "empty_tables": []},
    }
    request = DatasetFetchRequest(execution_id="exec-001")
    info = _write_evidence_package(dataset, request)
    assert info and info["execution_id"] == "exec-001" and not info["reused"]

    evidence_dir = Path(info["dir"])
    manifest = json.loads((evidence_dir / "manifest.json").read_text(encoding="utf-8"))
    source_payload = (evidence_dir / "source_dataset.json").read_text(encoding="utf-8")
    assert manifest["schema_version"] == "ops_audit_evidence.v1"
    assert manifest["source_label"].startswith("Operation_SC_GD")
    assert manifest["order_count"] == 1
    import hashlib

    assert manifest["source_dataset_sha256"] == hashlib.sha256(
        source_payload.encode("utf-8")
    ).hexdigest()
    assert json.loads(source_payload)["orders"][0]["WORKINGORDERCODE"] == "WO-1"
    coverage = json.loads((evidence_dir / "coverage.json").read_text(encoding="utf-8"))
    assert coverage["status"] == "complete"
    # 最新指针
    pointer = json.loads(
        (registry / "ops_audit" / "evidence" / "latest_evidence.json").read_text(
            encoding="utf-8")
    )
    assert pointer["execution_id"] == "exec-001"
    # 内存 dataset 回写 evidence 引用（供 run_rule_engine 写 audit_result.json）
    assert dataset["evidence"]["dir"] == str(evidence_dir)


def test_evidence_package_idempotent_per_execution(monkeypatch, tmp_path):
    """同执行 ID 重复取数复用既有证据包，不覆盖（历史执行不可变）。"""
    registry = tmp_path / "registry"
    registry.mkdir()
    monkeypatch.setenv("DATA_REGISTRY_DIR", str(registry))
    request = DatasetFetchRequest(execution_id="exec-002")
    first = _write_evidence_package({"orders": [], "coverage": {}}, request)
    second = _write_evidence_package({"orders": [{"X": 1}], "coverage": {}}, request)
    assert second["reused"] is True
    source_now = (Path(first["dir"]) / "source_dataset.json").read_text(encoding="utf-8")
    assert "X" not in source_now, "既有证据包被覆盖"

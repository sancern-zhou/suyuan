# -*- coding: utf-8 -*-
"""审核 hybrid 数据源与覆盖门控测试（直查改造 6.3 / 6.4 / 8.1）。

覆盖：
  - 数据源模式分发：默认 hybrid；hybrid/source 不回退本地；local（测试/回滚）保留回退；
  - operation_units 经本地维度解析：零命中显式失败、部分命中合并站点集合并返回缺口、
    解析后放行到源库查询；
  - 组分站源库表单发现：访问契约驱动，sup_rf_common 排最前，不做系统表发现；
  - 组分站源库表单逐表容错：缺表 / 缺工单列记 skip 不中断循环，其余列缺失仍计 error；
  - 覆盖状态强区分：查询失败表 → coverage incomplete → report_ready 强制 False；
    rows=0 与 query_error 互不混淆；运维单位解析缺口随报告透出；
  - 不可变证据包：按执行隔离、manifest 指纹与哈希、同执行幂等、历史不覆盖。
"""
from __future__ import annotations

import json
import logging
import re
from contextlib import contextmanager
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

    monkeypatch.setattr(dataset_fetcher, "fetch_dataset_hybrid", _boom)
    with pytest.raises(RuntimeError, match="source down"):
        _fetch_dataset_with_source(WorkOrderDatasetFilter(limit=10))
    assert sentinels.get("called")


def test_local_mode_rejected_after_physical_cleanup(monkeypatch):
    """local 模式已随本地副本物理清理移除（2026-12-01）：配置即显式报错。"""
    monkeypatch.setenv("OPS_AUDIT_DATA_SOURCE", "local")
    with pytest.raises(ValueError, match="local 模式已随本地副本物理清理移除"):
        _audit_data_source_mode()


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


class _FakeCursor:
    def execute(self, sql, params=None):
        return None


class _FakeConnection:
    """源库连接替身：rows 已被打桩，这里只提供连接上下文与 rollback。"""

    def cursor(self) -> _FakeCursor:
        return _FakeCursor()

    def rollback(self) -> None:
        return None

    def __enter__(self) -> "_FakeConnection":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None


@contextmanager
def _fake_source_connection():
    yield _FakeConnection()


def test_hybrid_units_resolved_passes_unresolved_units_guard(monkeypatch):
    """单位解析成功后必须放行到源库查询（2026-12-07 组分站周审核回归）。

    上面的用例把 fetch_dataset 整体打桩，真实守卫从未被执行：解析结果只回填
    station_ids、未清空 operation_units，任务提示词规定的调用（固定传运维单位）
    被"未解析"守卫整批拦下。
    """
    from app.services import ops_work_order_audit_engine as engine
    from app.services.ops_audit import hybrid_dims

    captured: list[tuple[str, list]] = []

    def fake_rows(cursor, sql, params=None):
        captured.append((sql, list(params or [])))
        return []

    monkeypatch.setattr(
        hybrid_dims, "resolve_operation_units_to_stations",
        lambda units, conn=None: {
            "station_ids": ["ST-A"], "unit_matches": {"单位一": 1},
            "unmatched_units": [], "coverage_status": "full",
        },
    )
    monkeypatch.setattr(engine, "connect", _fake_source_connection)
    monkeypatch.setattr(engine, "rows", fake_rows)

    filt = WorkOrderDatasetFilter(limit=10, operation_units=["单位一"],
                                  order_types=["SupCheck"])
    dataset = fetch_dataset_hybrid(filt)

    order_sql, order_params = captured[0]
    assert "STATIONID IN (?)" in order_sql
    assert "ST-A" in order_params
    assert dataset["query_info"]["data_source_mode"] == "hybrid"
    assert dataset["query_info"]["operation_units"] == ["单位一"]
    # 守卫本身不被削弱：未经解析的单位过滤仍显式失败
    with pytest.raises(ValueError, match="operation_units"):
        engine.fetch_dataset(WorkOrderDatasetFilter(limit=10, operation_units=["单位一"]))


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


# ---------- 组分站源库表单逐表容错 ----------


class _PyodbcError(Exception):
    """形如 pyodbc.Error：str() 为 (SqlState, 驱动消息) 元组。"""

    def __init__(self, sqlstate: str, message: str):
        super().__init__(sqlstate, message)


_ODBC = "[Microsoft][ODBC Driver 17 for SQL Server][SQL Server]"
_SUP_FORM_TABLES = [
    "Sup_RF_Common",
    "Sup_RF_ConversionRate_NOy",
    "Sup_RF_QcSummary",
    "Sup_RF_ZzOther",
]


def _fetch_sup_dataset(monkeypatch, qc_summary_error: Exception | None):
    """单工单组分站取数替身：按表名注入驱动错误，返回 (dataset, 已查询表序)。"""
    from app.services import ops_work_order_audit_engine as engine

    failures = {
        "Sup_RF_ConversionRate_NOy": _PyodbcError(
            "42S02",
            f"[42S02] {_ODBC}对象名 'dbo.Sup_RF_ConversionRate_NOy' 无效。 (208) "
            f"(SQLExecDirectW); [42S02] {_ODBC}无法预定义语句。 (8180)",
        ),
    }
    if qc_summary_error is not None:
        failures["Sup_RF_QcSummary"] = qc_summary_error
    queried: list[str] = []

    def fake_rows(cursor, sql, params=None):
        if "FROM dbo.working_orders" in sql:
            return [{"WORKINGORDERCODE": "WO-1", "STATIONID": "ST-1"}]
        match = re.search(r"FROM dbo\.(\w+)", sql)
        table = match.group(1) if match else ""
        queried.append(table)
        if table in failures:
            raise failures[table]
        if table == "Sup_RF_Common":
            return [{"WORKINGORDERCODE": "WO-1", "DEVICENAME": "设备甲"}]
        return []

    monkeypatch.setattr(engine, "discover_sup_source_form_tables",
                        lambda: list(_SUP_FORM_TABLES))
    monkeypatch.setattr(engine, "fetch_station_dims", lambda station_ids: [])
    monkeypatch.setattr(engine, "connect", _fake_source_connection)
    monkeypatch.setattr(engine, "rows", fake_rows)
    dataset = engine.fetch_dataset(
        WorkOrderDatasetFilter(limit=10), sup_mode=True, dims_source="local")
    return dataset, queried


@pytest.mark.parametrize(
    ("qc_summary_error", "qc_summary_status"),
    [
        pytest.param(
            _PyodbcError("42S22",
                         f"[42S22] {_ODBC}列名 'WORKINGORDERCODE' 无效。 (207) (SQLExecDirectW)"),
            "skip",
            id="missing-workordercode-column",
        ),
        pytest.param(
            _PyodbcError("42S22",
                         f"[42S22] {_ODBC}列名 'DEVICENAME' 无效。 (207) (SQLExecDirectW)"),
            "error",
            id="other-column-missing-is-not-skipped",
        ),
        pytest.param(None, "empty", id="healthy-table"),
    ],
)
def test_sup_form_table_skip_does_not_abort_fetch(
    monkeypatch, caplog, qc_summary_error, qc_summary_status,
):
    """契约外表（缺表 / 缺工单列）记 skip 不算失败，循环继续（6.3.7）。

    2026-12-07 组分站周审核回归：skip 分支的告警按 structlog 风格给标准库
    logger 传了 table=/error=，触发 TypeError 顶掉原始驱动报错，83 张表的循环
    在第 17 张整批中止。本用例走真实 logger。
    """
    from app.services import ops_work_order_audit_engine as engine

    with caplog.at_level(logging.WARNING, logger=engine.logger.name):
        dataset, queried = _fetch_sup_dataset(monkeypatch, qc_summary_error)

    outcomes = dataset["coverage"]["form_tables"]
    assert outcomes["SUP_RF_CONVERSIONRATE_NOY"]["status"] == "skip"
    assert outcomes["SUP_RF_QCSUMMARY"]["status"] == qc_summary_status
    assert "SUP_RF_CONVERSIONRATE_NOY" not in dataset["rf_forms"]
    assert outcomes["SUP_RF_COMMON"]["rows"] == 1
    assert "Sup_RF_ZzOther" in queried, "失败表之后的表未被查询，循环已中断"
    assert dataset["coverage"]["status"] == (
        "incomplete" if qc_summary_status == "error" else "complete")

    skipped = [record for record in caplog.records
               if record.getMessage() == "ops_audit_sup_table_not_order_addressable"]
    by_table = {record.table: record for record in skipped}
    assert set(by_table) == (
        {"Sup_RF_ConversionRate_NOy", "Sup_RF_QcSummary"}
        if qc_summary_status == "skip" else {"Sup_RF_ConversionRate_NOy"})
    assert "42S02" in by_table["Sup_RF_ConversionRate_NOy"].error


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

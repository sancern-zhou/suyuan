"""Offline contract tests for Jiangsu routine work-order audit review."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import threading
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.tools.jiangsu import ops_audit_review as review
from app.tools.jiangsu.ops_audit_source import source_contract_fingerprint


def _source_coverage():
    tables = {}
    for name in (
        "mtc_working_order", "mtc_taskitem", "rf_common",
        "mtc_working_order_detail", "wo_commonfile", "wfl_workflowtask",
    ):
        tables[name] = {
            "status": "complete", "row_count": 1, "empty": False,
            "failed": False, "truncated": False,
        }
    return {
        "status": "complete", "truncated": False, "empty_tables": [],
        "failed_tables": [], "truncated_tables": [], "tables": tables,
    }


def _snapshot():
    return {
        "source": {"data_source": "jiangsu_ops_sqlserver_direct", "database": "opa_product_data"},
        "queried_at": "2026-12-01T10:00:00+08:00",
        "coverage": _source_coverage(),
        "orders": [{
            "workingordercode": "CH-1", "ordertype": "Check", "orderstatus": "Finish",
            "workflowstatus": "Finish", "workflowid": "WF-1", "stationid": "STATION-1",
            "stationcode": "3104A", "ordertitle": "例行巡检", "ordercontent": "巡检内容",
            "currentpoint": "POINT-GUID", "createtime": datetime(2025, 1, 2, 3, 4, 5),
            "finishtime": datetime(2025, 1, 2, 4, 5, 6),
            "planfinishtime": datetime(2025, 1, 3), "deviceid": "DEVICE-1",
            "operationunitid": "UNIT-1", "ismakeup": False,
        }],
        "tasks": [{
            "workingordercode": "CH-1", "task_item_id": 1,
            "ruleitemtag": "RF_HY_GasTightnessCheck", "rule_item_name": "气密性检查",
            "pollutanttype": "ALL", "status": 1,
            "prosesssdttime": datetime(2025, 1, 2, 3, 10),
            "prosessedttime": datetime(2025, 1, 2, 3, 20),
            "planfinishtime": datetime(2025, 1, 3), "detailid": "DETAIL-1",
        }],
        "processes": [{
            "workingordercode": "CH-1", "processstep": "Review",
            "processsdttime": datetime(2025, 1, 2, 3, 30),
            "processedttime": datetime(2025, 1, 2, 3, 40),
            "issubmit": True, "submitremark": "完成",
        }],
        "files": [{
            "workingordercode": "CH-1", "id": 9, "filename": "evidence.jpg",
            "filepath": "/offline/evidence.jpg", "functioncode": "Check",
            "typecode": "RF_HY_GasTightnessCheck", "createtime": datetime(2025, 1, 2, 3, 25),
        }],
        "rf_common": [{
            "workingordercode": "CH-1", "detailid": "DETAIL-1", "id": 10,
            "string1": Decimal("1.20"), "devicebrand": "Thermo",
            "devicemodel": "Model-1", "devicecode": "DEV-CODE-1",
            "checkdate": datetime(2025, 1, 2, 3, 15),
        }],
        "workflow_steps": [{
            "workflowid": "WF-1", "guid": "POINT-GUID", "taskname": "审核中",
            "formcode": "Review",
        }],
    }


class _FakeLocalConnection:
    def __init__(self):
        self.queries = []
        self.closed = False

    async def fetch(self, sql, *params, timeout=None):
        self.queries.append((sql, params, timeout))
        if "jiangsu_mart.dim_station" in sql:
            return [{
                "station_code": "3104A", "station_id": "STATION-1",
                "station_name": "南京示范站", "city_name": "南京市",
            }]
        if "jiangsu_mart.dim_device" in sql:
            return [{
                "device_id": "DEVICE-1", "device_code": "DEV-CODE-1",
                "station_code": "3104A", "device_brand": "Thermo", "device_model": "Model-1",
            }]
        if "jiangsu_mart.dim_person" in sql:
            return [{"code": " unit-1 ", "name": "江苏运维单位"}]
        raise AssertionError(f"unexpected local SQL: {sql}")

    async def close(self):
        self.closed = True


def _install_offline(monkeypatch, snapshot=None):
    state = {"snapshot": deepcopy(snapshot or _snapshot()), "source_calls": []}
    local = _FakeLocalConnection()

    def fetch_source(request):
        state["source_calls"].append((request, threading.get_ident()))
        return deepcopy(state["snapshot"])

    async def connect(*args, **kwargs):
        state["local_connect"] = (args, kwargs)
        return local

    monkeypatch.setattr(review, "fetch_source_snapshot", fetch_source)
    monkeypatch.setattr(review.asyncpg, "connect", connect)
    monkeypatch.setattr(review, "_db_dsn", lambda: "postgresql://offline")
    monkeypatch.setattr(
        review, "load_form",
        lambda *args, **kwargs: {
            "component": "offline_form",
            "fields": [{"column": "string1", "label": "实测值", "type": "string"}],
            "rows": [],
        },
    )
    return state, local


async def _fetch(limit=10, **overrides):
    kwargs = {
        "order_types": ["Check"],
        "create_time_start": "2024-01-01 00:00:00",
        "create_time_end": "2025-12-31 23:59:59",
        "workflow_statuses": ["已完成"],
        "order_statuses": ["已完成"],
        "working_order_codes": ["CH-"],
        "station_codes": ["3104A"],
        "limit": limit,
    }
    kwargs.update(overrides)
    return await review._fetch_dataset_from_db(None, **kwargs)


@pytest.mark.asyncio
async def test_source_batch_is_off_loop_and_dimensions_are_assembled_in_python(monkeypatch):
    state, local = _install_offline(monkeypatch)
    loop_thread = threading.get_ident()

    dataset = await _fetch()

    assert len(state["source_calls"]) == 1
    request, source_thread = state["source_calls"][0]
    assert source_thread != loop_thread
    assert request.create_start == datetime(2024, 1, 1)
    assert request.limit == 10
    assert request.workflow_statuses == ["Finish"]
    assert request.order_statuses == ["Finish"]
    assert inspect.getsource(review._fetch_dataset_from_db).count(
        "asyncio.to_thread(fetch_source_snapshot, request)"
    ) == 1

    order = dataset["orders"][0]
    assert order["station_name"] == "南京示范站"
    assert order["city"] == "南京市"
    assert order["operation_unit_name"] == "江苏运维单位"
    assert order["device_code"] == "DEV-CODE-1"
    assert order["current_point_name"] == "审核中"
    assert order["create_time"] == "2025-01-02T03:04:05.000"
    assert len(order["tasks"]) == 1
    assert order["tasks"][0]["fields"][0]["value"] == 1.2
    assert order["tasks"][0]["device"] == {
        "device_brand": "Thermo", "device_model": "Model-1", "device_code": "DEV-CODE-1",
    }
    assert len(order["tasks"][0]["attachments"]) == 1
    assert dataset["coverage"]["status"] == "complete"
    assert dataset["query_info"]["source"]["data_source"] == "jiangsu_ops_sqlserver_direct"
    assert dataset["query_info"]["source"]["database"] == "opa_product_data"
    assert dataset["query_info"]["source"]["queried_at"] == "2026-12-01T10:00:00+08:00"
    assert dataset["query_info"]["source"]["coverage"] is dataset["coverage"]
    assert "rf_common_watermark" not in dataset["query_info"]

    local_sql = "\n".join(entry[0] for entry in local.queries)
    assert "jiangsu_mart.dim_station" in local_sql
    assert "jiangsu_mart.dim_device" in local_sql
    assert "jiangsu_mart.dim_person" in local_sql
    assert "lower(btrim(department_code))" in local_sql
    assert "mtc_working_order" not in local_sql
    assert "rf_common" not in local_sql
    assert all(entry[2] == review.LOCAL_QUERY_TIMEOUT_SECONDS for entry in local.queries)
    assert local.closed is True
    json.dumps(dataset, ensure_ascii=False)

    outcome = review.run_rules(dataset)
    report = review.build_report_input(dataset, outcome["issues"], outcome["coverage"])
    assert report["summary"]["report_ready"] is True
    assert report["summary"]["pending_data_gaps"] == 0


@pytest.mark.asyncio
async def test_limit_truncation_marks_coverage_and_blocks_report_ready(monkeypatch):
    snapshot = _snapshot()
    snapshot["coverage"]["status"] = "incomplete"
    snapshot["coverage"]["truncated"] = True
    snapshot["coverage"]["truncated_tables"] = ["mtc_working_order"]
    snapshot["coverage"]["tables"]["mtc_working_order"]["truncated"] = True
    snapshot["coverage"]["tables"]["mtc_working_order"]["status"] = "incomplete"
    _install_offline(monkeypatch, snapshot)

    dataset = await _fetch(limit=1)
    outcome = review.run_rules(dataset)
    report = review.build_report_input(dataset, outcome["issues"], outcome["coverage"])

    assert dataset["coverage"]["status"] == "incomplete"
    assert dataset["coverage"]["truncated"] is True
    assert dataset["coverage"]["limit"] == 1
    assert report["summary"]["report_ready"] is False
    assert report["summary"]["pending_data_gaps"] == 1
    assert report["summary"]["data_coverage_status"] == "incomplete"


@pytest.mark.asyncio
async def test_missing_local_dimension_is_an_explicit_coverage_gap(monkeypatch):
    _, local = _install_offline(monkeypatch)
    original_fetch = local.fetch

    async def missing_station(sql, *params, timeout=None):
        if "jiangsu_mart.dim_station" in sql:
            return []
        return await original_fetch(sql, *params, timeout=timeout)

    monkeypatch.setattr(local, "fetch", missing_station)
    dataset = await _fetch()
    outcome = review.run_rules(dataset)
    report = review.build_report_input(dataset, outcome["issues"], outcome["coverage"])

    assert dataset["orders"][0]["station_name"] == ""
    assert dataset["coverage"]["status"] == "incomplete"
    assert dataset["coverage"]["dimension_gaps"] == [{
        "kind": "station", "key": "3104A", "working_order_code": "CH-1",
    }]
    assert "dim_station" in dataset["coverage"]["empty_tables"]
    assert report["summary"]["report_ready"] is False


@pytest.mark.asyncio
async def test_zero_rows_return_an_explicit_empty_dataset_without_local_connection(monkeypatch):
    snapshot = _snapshot()
    snapshot["orders"] = []
    for key in ("tasks", "processes", "files", "rf_common", "workflow_steps"):
        snapshot[key] = []
    snapshot["coverage"] = _source_coverage()
    snapshot["coverage"]["status"] = "empty"
    snapshot["coverage"]["empty_tables"] = ["mtc_working_order"]
    snapshot["coverage"]["tables"]["mtc_working_order"].update(
        {"status": "empty", "row_count": 0, "empty": True}
    )
    state, _ = _install_offline(monkeypatch, snapshot)

    async def no_local_connect(*args, **kwargs):
        raise AssertionError("empty source result must not need local dimensions")

    monkeypatch.setattr(review.asyncpg, "connect", no_local_connect)
    dataset = await _fetch()
    outcome = review.run_rules(dataset)
    report = review.build_report_input(dataset, outcome["issues"], outcome["coverage"])

    assert state["source_calls"]
    assert dataset["orders"] == []
    assert dataset["summary"]["order_count"] == 0
    assert dataset["coverage"]["status"] == "empty"
    assert dataset["coverage"]["failed_tables"] == []
    assert "不等于平台无工单" in dataset["coverage"]["note"]
    assert report["summary"]["report_ready"] is False
    assert report["summary"]["data_coverage_status"] == "empty"


@pytest.mark.asyncio
async def test_source_failure_propagates_without_local_ods_fallback(monkeypatch):
    local_called = False

    def failed_source(request):
        raise TimeoutError("offline source timeout")

    async def local_dimensions(**kwargs):
        nonlocal local_called
        local_called = True
        raise AssertionError("must not fall back to local facts/dimensions")

    monkeypatch.setattr(review, "fetch_source_snapshot", failed_source)
    monkeypatch.setattr(review, "_fetch_local_dimensions", local_dimensions)

    with pytest.raises(TimeoutError, match="offline source timeout"):
        await _fetch()
    assert local_called is False


def test_no_legacy_local_fact_sql_or_sync_window_remains():
    review_text = Path(review.__file__).read_text(encoding="utf-8")
    source_path = Path(review.__file__).with_name("ops_audit_source.py")
    source_text = source_path.read_text(encoding="utf-8")
    for legacy in (
        "DB_SYNC_WINDOW_START", "2026-07-01", "rf_common_watermark", "_src_incremental",
        "jiangsu_ods.mtc_working_order", "jiangsu_ods.mtc_taskitem",
        "jiangsu_ods.rf_common", "jiangsu_ods.rf_ruleitem",
        "jiangsu_ods.wo_commonfile", "jiangsu_ods.wfl_workflowtask",
        "jiangsu_ods.bsd_station", "jiangsu_ods.bsd_city", "jiangsu_ods.bsd_device",
    ):
        assert legacy not in review_text
    assert "jiangsu_ods" not in source_text
    assert "guangdong" not in source_text.lower()
    assert "[opa_product_data].[dbo].[MTC_WorkingOrder]" in source_text
    assert "FROM jiangsu_mart.dim_person" in review_text


def _evidence_dataset():
    return {
        "schema_version": "jiangsu_ops_audit_dataset.v1",
        "generated_at": "2026-12-01 10:00:00",
        "query_info": {
            "order_types": ["Check"], "create_time_start": "2024-01-01",
            "create_time_end": None, "workflow_statuses": [], "order_statuses": [],
            "working_order_codes": ["CH-1"], "station_codes": ["3104A"], "limit": 10,
            "source": {
                "data_source": "jiangsu_ops_sqlserver_direct",
                "database": "opa_product_data", "queried_at": "2026-12-01T10:00:00+08:00",
            },
        },
        "coverage": {
            "status": "complete", "truncated": False, "empty_tables": [],
            "failed_tables": [], "truncated_tables": [], "tables": {},
        },
        "summary": {"order_count": 1},
        "orders": [{"working_order_code": "CH-1"}],
    }


def test_execution_evidence_is_hashed_and_immutable_for_same_execution(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "get_data_registry", lambda: tmp_path)
    context = SimpleNamespace(
        scheduled_task_context={"task_id": "routine-audit", "execution_id": "execution-001"}
    )
    first_dataset = _evidence_dataset()
    first_path = review._save_dataset(first_dataset, context, None)
    first_evidence = deepcopy(first_dataset["evidence"])
    manifest_path = review.resolve_agent_path(first_evidence["manifest_path"])
    source_path = review.resolve_agent_path(first_evidence["source_dataset_path"])
    coverage_path = review.resolve_agent_path(first_evidence["coverage_path"])
    original_manifest = manifest_path.read_bytes()
    original_source = source_path.read_bytes()
    original_coverage = coverage_path.read_bytes()

    second_dataset = _evidence_dataset()
    second_dataset["orders"][0]["working_order_code"] = "MUST-NOT-OVERWRITE"
    second_path = review._save_dataset(second_dataset, context, None)

    assert second_path == first_path
    assert second_dataset["evidence"]["reused"] is True
    assert second_dataset["evidence"]["execution_id"] == "execution-001"
    assert second_dataset["orders"][0]["working_order_code"] == "CH-1"
    assert manifest_path.read_bytes() == original_manifest
    assert source_path.read_bytes() == original_source
    assert coverage_path.read_bytes() == original_coverage
    persisted = json.loads(source_path.read_text(encoding="utf-8"))
    assert persisted["orders"][0]["working_order_code"] == "CH-1"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["execution_id"] == "execution-001"
    assert manifest["source"]["database"] == "opa_product_data"
    assert manifest["query_filter"]["working_order_codes"] == ["CH-1"]
    assert manifest["contract_fingerprint_sha256"] == source_contract_fingerprint()
    assert manifest["source_dataset_sha256"] == hashlib.sha256(original_source).hexdigest()
    assert manifest["coverage_sha256"] == hashlib.sha256(original_coverage).hexdigest()
    assert manifest["coverage"]["status"] == "complete"
    json.dumps(first_dataset, ensure_ascii=False)

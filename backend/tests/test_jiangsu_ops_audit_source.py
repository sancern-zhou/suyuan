"""Offline tests for the Jiangsu SQL Server audit source client."""

from __future__ import annotations

import json
import sys
import types
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from app.tools.jiangsu import ops_audit_source as source


class _FakeCursor:
    __slots__ = ("_responder", "_rows", "description", "executed", "closed")

    def __init__(self, responder):
        self._responder = responder
        self._rows = []
        self.description = []
        self.executed = []
        self.closed = False

    def execute(self, sql, *params):
        self.executed.append((sql, params))
        self.description, self._rows = self._responder(sql, list(params))
        return self

    def fetchall(self):
        return list(self._rows)

    def close(self):
        self.closed = True


class _FakeConnection:
    def __init__(self, responder):
        self._cursor = _FakeCursor(responder)
        self.timeout = None
        self.closed = False

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True


def _install_fake_source(monkeypatch, responder, settings_values=None):
    connection = _FakeConnection(responder)
    connections = []

    def connect(connection_string, timeout):
        assert connection_string == "DRIVER={offline};DATABASE=not_used;"
        assert timeout == source.SOURCE_CONNECT_TIMEOUT_SECONDS
        connections.append(connection)
        return connection

    settings_module = types.ModuleType("config.settings")

    class _Settings:
        ops_sqlserver_configured = True
        ops_sqlserver_database = "opa_product_data"

        @property
        def ops_sqlserver_connection_string(self):
            return "DRIVER={offline};DATABASE=not_used;"

    for name, value in (settings_values or {}).items():
        setattr(_Settings, name, value)
    settings_module.Settings = _Settings
    monkeypatch.setitem(sys.modules, "config.settings", settings_module)
    monkeypatch.setattr(source.pyodbc, "connect", connect)
    return connection, connections


def _request(**overrides):
    values = {
        "order_types": ["Check"],
        "create_start": datetime(2025, 1, 1, 0, 0, 0),
        "create_end": datetime(2025, 1, 31, 23, 59, 59),
        "workflow_statuses": ["Doing"],
        "order_statuses": ["Finish"],
        "working_order_codes": ["Ab%_1"],
        "station_codes": ["3104A"],
        "limit": 2,
    }
    values.update(overrides)
    return source.SourceFetchRequest(**values)


def test_fixed_tables_match_compiled_access_policy():
    policy_path = (
        Path(__file__).resolve().parents[2]
        / "projects/jiangsu-ops/data-ops/sync/generated/access_policy.json"
    )
    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    for logical, physical in source._SOURCE_TABLES.items():
        registered = policy["tables"][logical]["source_table"].split(".")[-1]
        assert registered.casefold() == physical.casefold(), logical


def _empty_query(sql, params):
    return [], []


def test_source_sql_is_parameterized_and_limit_plus_one_is_trimmed(monkeypatch):
    def responder(sql, params):
        if "MTC_WorkingOrder" in sql and "SELECT TOP" in sql:
            return [
                ("workingordercode",), ("createtime",), ("planfinishtime",), ("stationid",),
            ], [
                ("CH-1", datetime(2025, 1, 2), Decimal("12.5"), uuid4()),
                ("CH-2", datetime(2025, 1, 1), Decimal("13.5"), uuid4()),
                ("CH-EXTRA", datetime(2024, 12, 31), Decimal("14.5"), uuid4()),
            ]
        return _empty_query(sql, params)

    connection, connections = _install_fake_source(monkeypatch, responder)
    result = source.fetch_source_snapshot(_request())

    assert len(connections) == 1
    assert [row["workingordercode"] for row in result["orders"]] == ["CH-1", "CH-2"]
    assert result["coverage"]["truncated"] is True
    assert result["coverage"]["status"] == "incomplete"
    assert result["coverage"]["truncated_tables"] == ["mtc_working_order"]
    assert result["coverage"]["tables"]["mtc_working_order"]["row_count"] == 2

    order_sql, order_params = connection._cursor.executed[0]
    assert "SELECT TOP (?)" in order_sql
    assert "[opa_product_data].[dbo].[MTC_WorkingOrder]" in order_sql
    assert "w.[CreateTime] >= ?" in order_sql
    assert "w.[CreateTime] <= ?" in order_sql
    assert "CHARINDEX(?, LOWER(w.[WorkingOrderCode])) > 0" in order_sql
    assert "2026-07-01" not in order_sql
    assert "Ab%_1" not in order_sql
    assert "3104A" not in order_sql
    assert order_params == (
        3, "Fault", "Check", datetime(2025, 1, 1), datetime(2025, 1, 31, 23, 59, 59),
        "Doing", "Finish", "ab%_1", "3104A",
    )
    assert connection.timeout == source.SOURCE_STATEMENT_TIMEOUT_SECONDS
    assert connection._cursor.closed is True
    assert connection.closed is True

    # Source values are normalized before entering the dataset/evidence chain.
    serialized = json.dumps(result, ensure_ascii=False)
    assert "2025-01-02T00:00:00.000" in serialized
    assert "12.5" in serialized


def test_empty_orders_are_not_a_failure_and_children_are_not_queried(monkeypatch):
    connection, _ = _install_fake_source(monkeypatch, _empty_query)
    result = source.fetch_source_snapshot(_request())

    assert result["orders"] == []
    assert result["coverage"]["status"] == "empty"
    assert result["coverage"]["failed_tables"] == []
    assert result["coverage"]["empty_tables"] == ["mtc_working_order"]
    assert len(connection._cursor.executed) == 1
    assert all(
        result["coverage"]["tables"][table]["status"] == "skipped"
        for table in (
            "mtc_taskitem", "rf_common", "mtc_working_order_detail",
            "wo_commonfile", "wfl_workflowtask",
        )
    )
    assert connection.closed is True


def test_source_timeout_marks_failed_table_and_closes_resources(monkeypatch):
    def responder(sql, params):
        if "SELECT TOP" in sql:
            return [("workingordercode", "workflowid")], [("CH-1", "WF-1")]
        if "RF_Common" in sql:
            raise TimeoutError("offline statement timeout")
        return _empty_query(sql, params)

    connection, _ = _install_fake_source(monkeypatch, responder)
    with pytest.raises(source.SourceFetchError) as caught:
        source.fetch_source_snapshot(_request(working_order_codes=[], station_codes=[]))

    assert caught.value.table == "rf_common"
    assert caught.value.coverage["status"] == "failed"
    assert caught.value.coverage["failed_tables"] == ["rf_common"]
    assert caught.value.coverage["tables"]["rf_common"]["failed"] is True
    assert "不回退本地原始 ODS" in str(caught.value)
    assert connection._cursor.closed is True
    assert connection.closed is True


def test_connection_failure_is_explicit_and_never_an_empty_result(monkeypatch):
    settings_module = types.ModuleType("config.settings")

    class _Settings:
        ops_sqlserver_configured = True
        ops_sqlserver_database = "opa_product_data"
        ops_sqlserver_connection_string = "DRIVER={offline};"

    settings_module.Settings = _Settings
    monkeypatch.setitem(sys.modules, "config.settings", settings_module)
    monkeypatch.setattr(
        source.pyodbc, "connect",
        lambda *args, **kwargs: (_ for _ in ()).throw(PermissionError("offline denied")),
    )

    with pytest.raises(source.SourceFetchError) as caught:
        source.fetch_source_snapshot(_request())

    assert caught.value.table == "connection"
    assert caught.value.coverage["status"] == "failed"
    assert "offline denied" in str(caught.value)
    assert caught.value.coverage["tables"]["mtc_working_order"]["row_count"] == 0


@pytest.mark.parametrize(
    "settings_values, message",
    [
        ({"ops_sqlserver_configured": False}, "禁止回退通用 SQLSERVER"),
        ({"ops_sqlserver_database": "AirPollutionAnalysis"}, "必须为 opa_product_data"),
    ],
)
def test_dedicated_opa_configuration_is_mandatory_before_connect(
    monkeypatch, settings_values, message
):
    connection, connections = _install_fake_source(
        monkeypatch, _empty_query, settings_values=settings_values
    )

    with pytest.raises(source.SourceFetchError) as caught:
        source.fetch_source_snapshot(_request())

    assert caught.value.table == "configuration"
    assert caught.value.coverage["status"] == "failed"
    assert message in str(caught.value)
    assert connections == []
    assert connection._cursor.executed == []


def test_shared_query_timeout_and_concurrency_settings_are_read(monkeypatch):
    connection, _ = _install_fake_source(
        monkeypatch,
        _empty_query,
        settings_values={
            "sqlserver_query_timeout_seconds": 7,
            "sqlserver_query_max_concurrency": 1,
            "sqlserver_query_acquire_timeout_seconds": 3,
        },
    )

    result = source.fetch_source_snapshot(_request())

    assert result["coverage"]["status"] == "empty"
    assert connection.timeout == 7
    assert connection.closed is True


def test_fixed_contract_fingerprint_is_stable_and_contains_no_credentials():
    first = source.source_contract_fingerprint()
    second = source.source_contract_fingerprint()
    assert first == second
    assert len(first) == 64
    assert "opa_product_data" not in first

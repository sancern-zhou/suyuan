"""Jiangsu routine-audit source facts from SQL Server ``opa_product_data``.

This module is deliberately synchronous: :func:`fetch_source_snapshot` opens one
short-lived pyodbc connection and executes the whole source batch.  The async
Jiangsu tool must invoke it once through ``asyncio.to_thread``.  It contains no
local-ODS fallback and no sync-watermark/window semantics.
"""

from __future__ import annotations

import copy
import hashlib
import json
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pyodbc
import structlog

logger = structlog.get_logger()

SOURCE_DATABASE = "opa_product_data"
SOURCE_DATA_SOURCE = "jiangsu_ops_sqlserver_direct"
SOURCE_LOGICAL_NAME = "opa_product_data（江苏运维平台 SQL Server 源库）"
SOURCE_CONNECT_TIMEOUT_SECONDS = 30
SOURCE_STATEMENT_TIMEOUT_SECONDS = 60
SOURCE_MAX_CONCURRENCY = 2
SOURCE_QUERY_ACQUIRE_TIMEOUT_SECONDS = 30
SOURCE_CONTRACT_VERSION = "jiangsu_ops_audit_source.v1"

# Thread semaphores bound concurrent source batches without blocking the Agent
# event loop while callers wait for a slot. Deployment values are read from the
# shared SQLSERVER_QUERY_* settings with safe defaults for older settings.py.
_SEMAPHORE_LOCK = threading.Lock()
_SOURCE_SEMAPHORES: dict[int, threading.BoundedSemaphore] = {
    SOURCE_MAX_CONCURRENCY: threading.BoundedSemaphore(SOURCE_MAX_CONCURRENCY)
}

_SOURCE_TABLES = {
    "mtc_working_order": "MTC_WorkingOrder",
    "mtc_taskitem": "MTC_TaskItem",
    "rf_common": "RF_Common",
    "mtc_working_order_detail": "mtc_WorkingOrderDetail",
    "wo_commonfile": "WO_CommonFile",
    "wfl_workflowtask": "WFL_WorkflowTask",
}

_ORDER_SELECT = """
SELECT TOP (?)
       w.[WorkingOrderCode] AS [workingordercode],
       w.[OrderType] AS [ordertype],
       w.[OrderStatus] AS [orderstatus],
       w.[WorkflowStatus] AS [workflowstatus],
       w.[WorkflowID] AS [workflowid],
       w.[StationID] AS [stationid],
       w.[StationCode] AS [stationcode],
       w.[OrderTitle] AS [ordertitle],
       w.[OrderContent] AS [ordercontent],
       w.[CurrentPoint] AS [currentpoint],
       w.[CreateTime] AS [createtime],
       w.[FinishTime] AS [finishtime],
       w.[PlanFinishTime] AS [planfinishtime],
       w.[DeviceID] AS [deviceid],
       w.[OperationUnitID] AS [operationunitid],
       w.[IsMakeup] AS [ismakeup]
FROM [opa_product_data].[dbo].[MTC_WorkingOrder] AS w
"""

_TASK_SQL = """
SELECT t.[WorkingOrderCode] AS [workingordercode],
       t.[Id] AS [task_item_id],
       t.[RuleItemTag] AS [ruleitemtag],
       t.[PollutantType] AS [pollutanttype],
       t.[Status] AS [status],
       t.[ProsessSdtTime] AS [prosesssdttime],
       t.[ProsessEdtTime] AS [prosessedttime],
       t.[PlanFinishTime] AS [planfinishtime],
       t.[DetailId] AS [detailid],
       ri.[RuleItemName] AS [rule_item_name]
FROM [opa_product_data].[dbo].[MTC_TaskItem] AS t
LEFT JOIN [opa_product_data].[dbo].[RF_RuleItem] AS ri
       ON ri.[RuleItemTag] = t.[RuleItemTag]
      AND ri.[PollutantType] = t.[PollutantType]
WHERE t.[WorkingOrderCode] IN ({codes})
ORDER BY t.[Id]
"""

_PROCESS_SQL = """
SELECT d.[WorkingOrderCode] AS [workingordercode],
       d.[ProcessStep] AS [processstep],
       d.[ProcessSdtTime] AS [processsdttime],
       d.[ProcessEdtTime] AS [processedttime],
       d.[IsSubmit] AS [issubmit],
       d.[SubmitRemark] AS [submitremark]
FROM [opa_product_data].[dbo].[mtc_WorkingOrderDetail] AS d
WHERE d.[WorkingOrderCode] IN ({codes})
ORDER BY d.[Id]
"""

_FILE_SQL = """
SELECT f.[WorkingOrderCode] AS [workingordercode],
       f.[Id] AS [id],
       f.[FileName] AS [filename],
       f.[FilePath] AS [filepath],
       f.[FunctionCode] AS [functioncode],
       f.[TypeCode] AS [typecode],
       f.[CreateTime] AS [createtime]
FROM [opa_product_data].[dbo].[WO_CommonFile] AS f
WHERE f.[WorkingOrderCode] IN ({codes})
ORDER BY f.[Id]
"""

_RF_COMMON_SQL = """
SELECT *
FROM [opa_product_data].[dbo].[RF_Common]
WHERE [WorkingOrderCode] IN ({codes})
ORDER BY [Id]
"""

_WORKFLOW_SQL = """
SELECT wt.[WorkflowID] AS [workflowid],
       wt.[Guid] AS [guid],
       wt.[TaskName] AS [taskname],
       wt.[FormCode] AS [formcode]
FROM [opa_product_data].[dbo].[WFL_WorkflowTask] AS wt
WHERE wt.[WorkflowID] IN ({workflow_ids})
ORDER BY wt.[WorkflowID], wt.[Rank]
"""


@dataclass(frozen=True)
class SourceFetchRequest:
    order_types: list[str]
    create_start: datetime | None
    create_end: datetime | None
    workflow_statuses: list[str]
    order_statuses: list[str]
    working_order_codes: list[str]
    station_codes: list[str]
    limit: int


class SourceFetchError(RuntimeError):
    """A source table failed; ``coverage`` keeps the failure machine-readable."""

    def __init__(self, table: str, cause: Exception, coverage: dict[str, Any]):
        self.table = table
        self.coverage = copy.deepcopy(coverage)
        super().__init__(
            f"SQL Server 源库 {SOURCE_DATABASE} 查询 {table} 失败：{cause}；"
            "本次取数中止，不回退本地原始 ODS"
        )


def _new_coverage() -> dict[str, Any]:
    return {
        "status": "pending",
        "truncated": False,
        "empty_tables": [],
        "failed_tables": [],
        "truncated_tables": [],
        "tables": {
            name: {
                "status": "pending",
                "database": SOURCE_DATABASE,
                "source_table": table,
                "row_count": 0,
                "empty": False,
                "failed": False,
                "truncated": False,
            }
            for name, table in _SOURCE_TABLES.items()
        },
    }


def _record_failure(
    coverage: dict[str, Any], table: str, cause: Exception
) -> SourceFetchError:
    coverage["status"] = "failed"
    if table not in coverage["failed_tables"]:
        coverage["failed_tables"].append(table)
        coverage["failed_tables"].sort()
    entry = coverage["tables"].get(table)
    if entry is None:
        entry = {
            "database": SOURCE_DATABASE,
            "row_count": 0,
            "empty": False,
            "truncated": False,
        }
        coverage["tables"][table] = entry
    entry.update({"status": "failed", "failed": True, "error": str(cause)[:500]})
    return SourceFetchError(table, cause, coverage)


def _json_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat(timespec="milliseconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, UUID):
        return str(value)
    return value


def _rows(cursor: pyodbc.Cursor, sql: str, params: list[Any]) -> list[dict[str, Any]]:
    cursor.execute(sql, *(params or []))
    columns = [str(column[0]).lower() for column in cursor.description]
    return [
        {key: _json_value(value) for key, value in zip(columns, row)}
        for row in cursor.fetchall()
    ]


def _in_clause(column: str, values: list[Any], params: list[Any]) -> str:
    placeholders = ", ".join("?" for _ in values)
    params.extend(values)
    return f"{column} IN ({placeholders})"


def _order_query(request: SourceFetchRequest) -> tuple[str, list[Any]]:
    # TOP (?) is also bound: neither limits nor user values are interpolated.
    params: list[Any] = [request.limit + 1]
    clauses = ["w.[OrderType] <> ?"]
    params.append("Fault")
    clauses.append(_in_clause("w.[OrderType]", request.order_types, params))
    if request.create_start is not None:
        clauses.append("w.[CreateTime] >= ?")
        params.append(request.create_start)
    if request.create_end is not None:
        clauses.append("w.[CreateTime] <= ?")
        params.append(request.create_end)
    if request.workflow_statuses:
        clauses.append(_in_clause("w.[WorkflowStatus]", request.workflow_statuses, params))
    if request.order_statuses:
        clauses.append(_in_clause("w.[OrderStatus]", request.order_statuses, params))
    for code in request.working_order_codes:
        # CHARINDEX gives literal, case-insensitive substring matching without
        # embedding LIKE wildcards or values in the fixed T-SQL text.
        clauses.append("CHARINDEX(?, LOWER(w.[WorkingOrderCode])) > 0")
        params.append(code.lower())
    if request.station_codes:
        clauses.append(_in_clause("w.[StationCode]", request.station_codes, params))
    sql = (
        _ORDER_SELECT
        + "WHERE " + " AND ".join(clauses)
        + " ORDER BY w.[CreateTime] DESC, w.[WorkingOrderCode] ASC"
    )
    return sql, params


def _record_rows(
    coverage: dict[str, Any],
    table: str,
    rows: list[dict[str, Any]],
    *,
    truncated: bool = False,
) -> None:
    entry = coverage["tables"][table]
    entry.update(
        {
            "status": "incomplete" if truncated else ("empty" if not rows else "complete"),
            "row_count": len(rows),
            "empty": not rows,
            "failed": False,
            "truncated": truncated,
        }
    )
    if not rows:
        coverage["empty_tables"].append(table)
    if truncated:
        coverage["truncated_tables"].append(table)
        coverage["truncated"] = True


def _skip_table(coverage: dict[str, Any], table: str, reason: str) -> None:
    coverage["tables"][table].update(
        {"status": "skipped", "row_count": 0, "empty": False, "failed": False,
         "truncated": False, "reason": reason}
    )


def _positive_setting(settings: Any, name: str, default: int) -> int:
    try:
        value = int(getattr(settings, name, default))
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"{name.upper()} 必须是正整数") from exc
    if value < 1:
        raise RuntimeError(f"{name.upper()} 必须是正整数")
    return value


def _validate_source_settings(settings: Any) -> None:
    if not bool(getattr(settings, "ops_sqlserver_configured", False)):
        raise RuntimeError(
            "江苏例行审核必须显式配置 OPS_SQLSERVER_* 专用源库；"
            "禁止回退通用 SQLSERVER_* 或本地原始 ODS"
        )
    database = str(getattr(settings, "ops_sqlserver_database", "") or "").strip()
    if database.casefold() != SOURCE_DATABASE.casefold():
        raise RuntimeError(
            f"OPS_SQLSERVER_DATABASE 必须为 {SOURCE_DATABASE}，当前为 {database or '<空>'}；"
            "本次取数中止，不回退其他数据库"
        )


@contextmanager
def _source_slot(settings: Any):
    max_concurrency = _positive_setting(
        settings, "sqlserver_query_max_concurrency", SOURCE_MAX_CONCURRENCY
    )
    acquire_timeout = _positive_setting(
        settings, "sqlserver_query_acquire_timeout_seconds",
        SOURCE_QUERY_ACQUIRE_TIMEOUT_SECONDS,
    )
    with _SEMAPHORE_LOCK:
        semaphore = _SOURCE_SEMAPHORES.setdefault(
            max_concurrency, threading.BoundedSemaphore(max_concurrency)
        )
    acquired = semaphore.acquire(timeout=acquire_timeout)
    if not acquired:
        raise TimeoutError(
            f"等待江苏审核源库并发槽超过 {acquire_timeout} 秒；本次取数中止"
        )
    try:
        yield
    finally:
        semaphore.release()


def fetch_source_snapshot(request: SourceFetchRequest) -> dict[str, Any]:
    """Fetch one complete source batch; all connections/cursors close in finally.

    Any connection, permission, timeout, or schema error raises
    :class:`SourceFetchError`.  Empty orders are a normal, explicit empty result.
    """

    coverage = _new_coverage()
    connection: pyodbc.Connection | None = None
    cursor: pyodbc.Cursor | None = None
    try:
        try:
            from config.settings import Settings

            settings = Settings()
            _validate_source_settings(settings)
            statement_timeout = _positive_setting(
                settings, "sqlserver_query_timeout_seconds",
                SOURCE_STATEMENT_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001
            raise _record_failure(coverage, "configuration", exc) from exc

        try:
            with _source_slot(settings):
                try:
                    connection_string = settings.ops_sqlserver_connection_string
                    if not str(connection_string or "").strip():
                        raise RuntimeError("ops_sqlserver_connection_string 未配置")
                    connection = pyodbc.connect(
                        connection_string, timeout=SOURCE_CONNECT_TIMEOUT_SECONDS
                    )
                    # pyodbc 5.2 exposes statement timeout on Connection; Cursor has
                    # no timeout attribute on the production driver.
                    connection.timeout = statement_timeout
                    cursor = connection.cursor()
                except Exception as exc:  # noqa: BLE001
                    raise _record_failure(coverage, "connection", exc) from exc

                def query(table: str, sql: str, params: list[Any]) -> list[dict[str, Any]]:
                    try:
                        assert cursor is not None
                        return _rows(cursor, sql, params)
                    except Exception as exc:  # noqa: BLE001
                        raise _record_failure(coverage, table, exc) from exc

                order_sql, order_params = _order_query(request)
                order_rows_with_extra = query("mtc_working_order", order_sql, order_params)
                truncated = len(order_rows_with_extra) > request.limit
                orders = order_rows_with_extra[: request.limit]
                _record_rows(coverage, "mtc_working_order", orders, truncated=truncated)

                result: dict[str, Any] = {
                    "orders": orders,
                    "tasks": [],
                    "processes": [],
                    "files": [],
                    "rf_common": [],
                    "workflow_steps": [],
                }
                codes = list(dict.fromkeys(
                    str(row.get("workingordercode") or "").strip()
                    for row in orders
                    if str(row.get("workingordercode") or "").strip()
                ))
                if not codes:
                    for table in (
                        "mtc_taskitem", "rf_common", "mtc_working_order_detail",
                        "wo_commonfile", "wfl_workflowtask",
                    ):
                        _skip_table(coverage, table, "no_orders")
                    coverage["status"] = "empty"
                else:
                    code_sql = ", ".join("?" for _ in codes)
                    child_queries = (
                        ("mtc_taskitem", "tasks", _TASK_SQL.format(codes=code_sql), codes),
                        ("rf_common", "rf_common", _RF_COMMON_SQL.format(codes=code_sql), codes),
                        ("mtc_working_order_detail", "processes", _PROCESS_SQL.format(codes=code_sql), codes),
                        ("wo_commonfile", "files", _FILE_SQL.format(codes=code_sql), codes),
                    )
                    for table, key, sql, params in child_queries:
                        rows = query(table, sql, list(params))
                        result[key] = rows
                        _record_rows(coverage, table, rows)

                    workflow_ids = list(dict.fromkeys(
                        str(row.get("workflowid") or "").strip()
                        for row in orders
                        if str(row.get("workflowid") or "").strip()
                    ))
                    if workflow_ids:
                        workflow_sql = _WORKFLOW_SQL.format(
                            workflow_ids=", ".join("?" for _ in workflow_ids)
                        )
                        result["workflow_steps"] = query(
                            "wfl_workflowtask", workflow_sql, workflow_ids
                        )
                        _record_rows(
                            coverage, "wfl_workflowtask", result["workflow_steps"]
                        )
                    else:
                        _skip_table(coverage, "wfl_workflowtask", "no_workflow_ids")
                    coverage["status"] = "incomplete" if truncated else "complete"

                coverage["empty_tables"] = sorted(set(coverage["empty_tables"]))
                coverage["truncated_tables"] = sorted(set(coverage["truncated_tables"]))
                result["coverage"] = coverage
                result["queried_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
                result["source"] = {
                    "data_source": SOURCE_DATA_SOURCE,
                    "database": SOURCE_DATABASE,
                    "logical_name": SOURCE_LOGICAL_NAME,
                }
                return result
        except SourceFetchError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _record_failure(coverage, "concurrency", exc) from exc
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("jiangsu_ops_audit_source_cursor_close_failed", error=str(exc))
        if connection is not None:
            try:
                connection.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("jiangsu_ops_audit_source_connection_close_failed", error=str(exc))


def source_contract_fingerprint() -> str:
    """Fingerprint the fixed source contract, never credentials or row data."""

    payload = {
        "version": SOURCE_CONTRACT_VERSION,
        "database": SOURCE_DATABASE,
        "tables": _SOURCE_TABLES,
        "queries": {
            "orders": _ORDER_SELECT,
            "tasks": _TASK_SQL,
            "processes": _PROCESS_SQL,
            "files": _FILE_SQL,
            "rf_common": _RF_COMMON_SQL,
            "workflow": _WORKFLOW_SQL,
        },
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


__all__ = [
    "SOURCE_CONNECT_TIMEOUT_SECONDS",
    "SOURCE_CONTRACT_VERSION",
    "SOURCE_DATABASE",
    "SOURCE_DATA_SOURCE",
    "SOURCE_LOGICAL_NAME",
    "SOURCE_MAX_CONCURRENCY",
    "SOURCE_QUERY_ACQUIRE_TIMEOUT_SECONDS",
    "SOURCE_STATEMENT_TIMEOUT_SECONDS",
    "SourceFetchError",
    "SourceFetchRequest",
    "fetch_source_snapshot",
    "source_contract_fingerprint",
]

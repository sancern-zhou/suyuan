"""共享 SQL Server 工具的只读、行数、超时与并发安全回归。"""

import asyncio
import threading
import time
from pathlib import Path

import pytest

import app.tools.query.execute_sql_query.tool as sql_tool_module
from app.agent.context.data_shape import build_data_shape, infer_column_types
from app.tools.query.execute_sql_query.tool import (
    BaseSQLQueryTool,
    OpsSQLContract,
    SQLQueryOverloadError,
    SQLQueryTimeoutError,
)
from app.utils.sql_validator import SQLValidator
from config.settings import Settings


TABLES = ["working_orders", "working_order_details"]


def make_tool(allowed_tables=None):
    tool = BaseSQLQueryTool.__new__(BaseSQLQueryTool)
    tool.tool_name = "execute_ops_sql_query"
    tool.default_database = "SourceDb"
    tool.allow_information_schema_sql = False
    tool.alternate_table_hints = {}
    tool.sql_validator = SQLValidator(
        max_limit=1000, allowed_tables=allowed_tables or TABLES
    )
    tool._contract = OpsSQLContract(
        allowed_tables=allowed_tables or TABLES,
        schema_description="test",
        data_source_label="unit_source",
    )
    tool._query_timeout_seconds = 2
    tool._query_max_concurrency = 4
    tool._query_acquire_timeout_seconds = 0.1
    tool._query_state_local = threading.local()
    tool._table_types_cache = {}

    async def fake_build_data_shape(results, sql, database):
        return build_data_shape(
            infer_column_types(results), len(results), "inferred"
        )

    tool._build_data_shape = fake_build_data_shape
    return tool


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id INTO working_orders FROM working_order_details",
        "SELECT id\n\tInTo\r\nworking_orders FROM working_order_details",
        "WITH src AS (SELECT id FROM working_order_details) "
        "SELECT id iNtO working_orders FROM src",
        "SELECT * FROM (SELECT id INTO working_orders "
        "FROM working_order_details) AS copied",
    ],
)
def test_validator_rejects_select_into_obfuscation(sql):
    valid, error = SQLValidator(allowed_tables=TABLES).validate(sql)

    assert not valid
    assert "SELECT INTO" in error


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT N'SELECT id INTO somewhere' AS note, into_value, "
        "point_into_value FROM working_orders",
        "SELECT N'it''s safe to mention INTO' AS note FROM working_orders",
        "SELECT [into], \"into\" FROM working_orders",
        "SELECT create_time, update_time FROM working_orders",
    ],
)
def test_validator_does_not_reject_literals_or_into_word_segments(sql):
    valid, error = SQLValidator(allowed_tables=TABLES).validate(sql)

    assert valid, error


def test_validator_dangerous_keyword_regression_still_rejects_write():
    valid, error = SQLValidator(allowed_tables=TABLES).validate(
        "SELECT id FROM working_orders; DROP TABLE working_orders"
    )

    assert not valid
    assert "DROP" in error


@pytest.mark.parametrize(
    ("sql", "limit", "expected_outer_top"),
    [
        ("SELECT TOP 5000 id FROM working_orders", 50, 51),
        (
            "WITH small AS (SELECT TOP 1 id FROM working_orders) "
            "SELECT d.id FROM working_order_details d JOIN small s ON s.id = d.id",
            3,
            4,
        ),
        (
            "SELECT * FROM (SELECT TOP 1 id FROM working_orders) s "
            "JOIN working_order_details d ON s.id = d.id",
            8,
            9,
        ),
        (
            "SELECT id FROM working_orders UNION ALL "
            "SELECT id FROM working_order_details ORDER BY id",
            5,
            6,
        ),
    ],
)
def test_sqlserver_limit_is_always_applied_outside_original_query(
    sql, limit, expected_outer_top
):
    tool = make_tool()

    safe_sql = tool._sanitize_limit_for_sqlserver(sql, limit)

    assert f"SELECT TOP {expected_outer_top} * FROM (" in safe_sql
    original_without_order = sql.rstrip().split("ORDER BY")[0]
    cte_prefix, final_select = tool._split_leading_cte(original_without_order)
    assert cte_prefix in safe_sql
    assert final_select in safe_sql
    assert safe_sql.rstrip().endswith("AS _suyuan_row_limit")


def test_sqlserver_limit_keeps_cte_prefix_outside_derived_table():
    tool = make_tool()
    sql = (
        "WITH src AS (SELECT id FROM working_orders), "
        "src2 AS (SELECT id FROM src) SELECT id FROM src2"
    )

    safe_sql = tool._sanitize_limit_for_sqlserver(sql, 10)

    assert safe_sql.startswith("WITH src AS")
    assert "src2 AS (SELECT id FROM src) SELECT TOP 11 * FROM (" in safe_sql
    assert safe_sql.count("WITH src AS") == 1


def test_sqlserver_limit_adds_offset_for_top_level_order_only():
    tool = make_tool()
    sql = (
        "SELECT id, N'ORDER BY fake' AS note FROM working_orders "
        "WHERE id IN (SELECT id FROM working_order_details ORDER BY id) "
        "ORDER BY id"
    )

    safe_sql = tool._sanitize_limit_for_sqlserver(sql, 20)

    # 子查询和字符串中的ORDER BY不参与判断；顶层排序补OFFSET使派生表合法。
    assert "ORDER BY id\nOFFSET 0 ROWS" in safe_sql
    assert safe_sql.count("OFFSET 0 ROWS") == 1


def test_sqlserver_limit_never_exceeds_1000_rows():
    tool = make_tool()

    safe_sql = tool._sanitize_limit_for_sqlserver(
        "SELECT TOP 999999 id FROM working_orders", 5000
    )

    assert safe_sql.startswith("SELECT TOP 1001 * FROM (")
    assert "TOP 999999" in safe_sql


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("available_rows", "limit", "expected_count", "expected_truncated"),
    [(5, 5, 5, False), (6, 5, 5, True), (2, 5, 2, False)],
)
async def test_query_uses_limit_plus_one_for_truthful_truncation(
    available_rows, limit, expected_count, expected_truncated
):
    tool = make_tool()
    captured = []
    rows = [{"id": value} for value in range(available_rows)]

    def fake_execute_query(sql, database, parameters=None):
        captured.append((sql, database))
        return rows

    tool._execute_query = fake_execute_query

    result = await tool._execute_sql_query(
        "WITH src AS (SELECT TOP 1 id FROM working_orders) "
        "SELECT id FROM working_order_details",
        "SourceDb",
        limit,
        None,
    )

    assert result["success"] is True
    assert result["count"] == expected_count
    assert len(result["data"]) == expected_count
    assert captured[0][0].startswith("WITH src AS")
    # CTE保留在最前面，最终SELECT的TOP才是limit+1。
    assert f"SELECT TOP {limit + 1} * FROM (" in captured[0][0]
    metadata = result["metadata"]
    assert metadata["data_source"] == "unit_source"
    assert metadata["database"] == "SourceDb"
    assert metadata["queried_at"]
    assert metadata["row_count"] == expected_count
    assert metadata["row_limit"] == limit
    assert metadata["truncated"] is expected_truncated
    assert metadata["coverage_status"] == (
        "row_limit_hit" if expected_truncated else "complete"
    )


@pytest.mark.asyncio
async def test_query_clamps_input_limit_to_1000_and_reports_truncation():
    tool = make_tool()

    def fake_execute_query(sql, database, parameters=None):
        assert "SELECT TOP 1001 * FROM (" in sql
        return [{"id": value} for value in range(1001)]

    tool._execute_query = fake_execute_query

    result = await tool._execute_sql_query(
        "SELECT id FROM working_orders", "SourceDb", 2000, None
    )

    assert result["success"] is True
    assert result["count"] == 1000
    assert result["metadata"]["row_limit"] == 1000
    assert result["metadata"]["truncated"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, -1, True, 1.5, "10"])
async def test_query_rejects_invalid_limit_before_database_call(limit):
    tool = make_tool()
    called = False

    def fake_execute_query(sql, database, parameters=None):
        nonlocal called
        called = True
        return []

    tool._execute_query = fake_execute_query

    result = await tool._execute_sql_query(
        "SELECT id FROM working_orders", "SourceDb", limit, None
    )

    assert result["success"] is False
    assert "limit" in result["summary"]
    assert not called


class FakeCursor:
    # pyodbc 5.2 Cursor 没有 timeout 属性；禁止测试替身误接受错误实现。
    __slots__ = ("description", "executed", "parameters", "cancel_calls", "closed")

    def __init__(self):
        self.description = [("id",)]
        self.executed = None
        self.parameters = None
        self.cancel_calls = 0
        self.closed = False

    def execute(self, sql, *parameters):
        self.executed = sql
        self.parameters = parameters

    def fetchall(self):
        return [(7,)]

    def cancel(self):
        self.cancel_calls += 1

    def close(self):
        self.closed = True


class FakeConnection:
    __slots__ = ("_cursor", "closed", "timeout")

    def __init__(self, cursor):
        self._cursor = cursor
        self.closed = False
        self.timeout = None

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True


def test_pyodbc_sets_statement_timeout_parameters_and_closes(monkeypatch):
    tool = make_tool()
    tool._query_timeout_seconds = 17
    tool._get_connection_string = lambda database: "test-connection"
    cursor = FakeCursor()
    connection = FakeConnection(cursor)
    connect_calls = []

    def fake_connect(connection_string, timeout):
        connect_calls.append((connection_string, timeout))
        return connection

    monkeypatch.setattr(sql_tool_module.pyodbc, "connect", fake_connect)

    rows = tool._execute_query(
        "SELECT id FROM working_orders WHERE id = ?", "SourceDb", [7]
    )

    assert rows == [{"id": 7}]
    assert connect_calls == [("test-connection", 30)]
    assert connection.timeout == 17
    assert cursor.parameters == (7,)
    assert cursor.closed
    assert connection.closed


class BlockingCursor(FakeCursor):
    __slots__ = ("cancel_delay", "started", "cancelled", "cancel_thread")

    def __init__(self, cancel_delay=0):
        super().__init__()
        self.cancel_delay = cancel_delay
        self.started = threading.Event()
        self.cancelled = threading.Event()
        self.cancel_thread = None

    def execute(self, sql, *parameters):
        self.executed = sql
        self.started.set()
        if not self.cancelled.wait(2):
            raise AssertionError("database call was not cancelled")
        raise sql_tool_module.pyodbc.OperationalError("HY008", "cancelled")

    def cancel(self):
        self.cancel_calls += 1
        self.cancel_thread = threading.current_thread()
        if self.cancel_delay:
            time.sleep(self.cancel_delay)
        self.cancelled.set()


def install_blocking_connection(monkeypatch, tool, cancel_delay=0):
    tool._get_connection_string = lambda database: "test-connection"
    cursor = BlockingCursor(cancel_delay=cancel_delay)
    connection = FakeConnection(cursor)
    monkeypatch.setattr(
        sql_tool_module.pyodbc, "connect", lambda *args, **kwargs: connection
    )
    return cursor, connection


@pytest.mark.asyncio
async def test_timeout_cancels_off_event_loop_closes_and_releases_slot(monkeypatch):
    tool = make_tool()
    tool._query_timeout_seconds = 0.05
    tool._query_max_concurrency = 1
    cursor, connection = install_blocking_connection(
        monkeypatch, tool, cancel_delay=0.04
    )
    ticks = 0

    async def heartbeat():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.005)

    heartbeat_task = asyncio.create_task(heartbeat())
    try:
        with pytest.raises(SQLQueryTimeoutError):
            await tool._run_database_call(tool._execute_query, "SourceDb", "SELECT 1")
    finally:
        heartbeat_task.cancel()
        await asyncio.gather(heartbeat_task, return_exceptions=True)

    for _ in range(50):
        if cursor.closed:
            break
        await asyncio.sleep(0.005)

    assert ticks > 2
    assert cursor.cancel_calls == 1
    assert cursor.cancel_thread is not threading.current_thread()
    assert cursor.closed
    assert connection.closed

    # worker真正结束后名额可复用，没有遗留自建的永久后台线程。
    assert await tool._run_database_call(lambda database: [], "SourceDb") == []


@pytest.mark.asyncio
async def test_caller_cancellation_requests_driver_cancel_and_close(monkeypatch):
    tool = make_tool()
    tool._query_timeout_seconds = 5
    cursor, connection = install_blocking_connection(monkeypatch, tool)

    task = asyncio.create_task(
        tool._run_database_call(tool._execute_query, "SourceDb", "SELECT 1")
    )
    for _ in range(100):
        if cursor.started.is_set():
            break
        await asyncio.sleep(0.005)
    assert cursor.started.is_set()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)

    assert cursor.cancel_calls == 1
    assert connection.closed


@pytest.mark.asyncio
async def test_per_source_limit_is_shared_and_overload_is_explicit():
    first = make_tool()
    second = make_tool()
    first._query_max_concurrency = 1
    # 即使另一实例带有不一致的较大值，也不能为同一源库另建并发池。
    second._query_max_concurrency = 4
    first._query_acquire_timeout_seconds = 0.1
    second._query_acquire_timeout_seconds = 0.03
    started = threading.Event()
    release = threading.Event()
    lock = threading.Lock()
    active = 0
    max_active = 0

    def blocking(database):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        started.set()
        try:
            assert release.wait(1)
            return []
        finally:
            with lock:
                active -= 1

    first_task = asyncio.create_task(
        first._run_database_call(blocking, "ConcurrencyDb")
    )
    assert await asyncio.to_thread(started.wait, 1)
    try:
        with pytest.raises(SQLQueryOverloadError, match="并发名额"):
            # 源库键大小写不敏感，且不同工具实例共享进程内上限。
            await second._run_database_call(blocking, "concurrencydb")
        assert max_active == 1
    finally:
        release.set()
        await first_task

    assert await second._run_database_call(lambda database: [], "ConcurrencyDb") == []


def test_permits_work_across_sequential_event_loops():
    tool = make_tool()
    tool._query_max_concurrency = 1

    def blocking(database):
        time.sleep(0.01)
        return [database]

    async def run_two_queries():
        return await asyncio.gather(
            tool._run_database_call(blocking, "SourceDb"),
            tool._run_database_call(blocking, "SourceDb"),
        )

    assert asyncio.run(run_two_queries()) == [["SourceDb"], ["SourceDb"]]
    # 线程安全名额不绑定loop，新一轮事件循环可继续等待和释放。
    assert asyncio.run(run_two_queries()) == [["SourceDb"], ["SourceDb"]]


def test_per_source_limit_is_shared_across_concurrent_event_loops():
    first = make_tool()
    second = make_tool()
    first._query_max_concurrency = 1
    second._query_max_concurrency = 1
    second._query_acquire_timeout_seconds = 0.05
    started = threading.Event()
    release = threading.Event()
    lock = threading.Lock()
    active = 0
    max_active = 0
    outcomes = []

    def blocking(database):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        started.set()
        try:
            assert release.wait(1)
            return []
        finally:
            with lock:
                active -= 1

    def run(tool, label):
        try:
            asyncio.run(tool._run_database_call(blocking, "ConcurrentLoopDb"))
            outcomes.append(("success", label))
        except Exception as exc:
            outcomes.append(("error", type(exc)))

    first_thread = threading.Thread(target=run, args=(first, "first"))
    second_thread = threading.Thread(target=run, args=(second, "second"))
    first_thread.start()
    try:
        assert started.wait(1)
        second_thread.start()
        second_thread.join(1)
        assert not second_thread.is_alive()
    finally:
        release.set()
        first_thread.join(1)
        if second_thread.is_alive():
            second_thread.join(1)

    assert max_active == 1
    assert ("success", "first") in outcomes
    assert ("error", SQLQueryOverloadError) in outcomes
    assert len(outcomes) == 2


def describe_columns(schema="dbo"):
    return [{
        "COLUMN_NAME": "id",
        "DATA_TYPE": "int",
        "CHARACTER_MAXIMUM_LENGTH": None,
        "IS_NULLABLE": "NO",
        "COLUMN_DEFAULT": None,
        "TABLE_SCHEMA": schema,
    }]


def test_describe_table_is_case_insensitive_and_never_reads_sample_rows():
    tool = make_tool(["Working_Orders", "information_schema.columns"])
    calls = []

    def fake_execute_query(sql, database, parameters=None):
        calls.append((sql, parameters))
        if "INFORMATION_SCHEMA.TABLES" in sql:
            return [{"TABLE_SCHEMA": "dbo"}]
        return describe_columns()

    tool._execute_query = fake_execute_query

    result = tool._describe_table("working_orders", "SourceDb")

    assert result["success"] is True
    assert result["data"]["full_table_name"] == "dbo.Working_Orders"
    assert result["data"]["sample_data"] is None
    assert len(calls) == 2
    assert calls[0][1] == ["Working_Orders"]
    assert calls[1][1] == ["dbo", "Working_Orders"]
    assert all("SELECT TOP" not in sql.upper() for sql, _ in calls)
    assert "样例" not in result["summary"]


def test_describe_table_enforces_qualified_schema_consistently():
    tool = make_tool(["dbo.Working_Orders"])
    calls = []

    def fake_execute_query(sql, database, parameters=None):
        calls.append(parameters)
        if "INFORMATION_SCHEMA.TABLES" in sql:
            return [{"TABLE_SCHEMA": "dbo"}]
        return describe_columns()

    tool._execute_query = fake_execute_query

    result = tool._describe_table("DBO.working_orders", "SourceDb")
    rejected = tool._describe_table("guest.working_orders", "SourceDb")

    assert result["success"] is True
    assert calls[0] == ["Working_Orders", "dbo"]
    assert rejected["success"] is False
    assert len(calls) == 2


def test_describe_table_missing_metadata_does_not_enumerate_other_tables():
    tool = make_tool()
    calls = []

    def fake_execute_query(sql, database, parameters=None):
        calls.append(sql)
        if "INFORMATION_SCHEMA.TABLES" in sql:
            return []
        raise AssertionError("missing schema must not trigger column or table discovery")

    tool._execute_query = fake_execute_query

    result = tool._describe_table("working_orders", "SourceDb")

    assert result["success"] is False
    assert len(calls) == 1
    assert "相似" not in result["summary"]
    assert "前10" not in result["summary"]
    assert "working_order_details" not in result["summary"]


def test_describe_table_rejects_unknown_and_system_tables_before_query():
    tool = make_tool(["working_orders", "information_schema.columns"])
    called = False

    def fake_execute_query(sql, database, parameters=None):
        nonlocal called
        called = True
        return []

    tool._execute_query = fake_execute_query

    unknown = tool._describe_table("secret_table", "SourceDb")
    system = tool._describe_table("INFORMATION_SCHEMA.COLUMNS", "SourceDb")

    assert unknown["success"] is False
    assert system["success"] is False
    assert not called

    # 即使裸表名被误加入白名单，也不能借显式系统schema描述系统视图。
    bare_name_tool = make_tool(["columns"])
    bare_name_tool._execute_query = fake_execute_query
    bypass = bare_name_tool._describe_table("information_schema.columns", "SourceDb")
    assert bypass["success"] is False
    assert not called


def test_sql_runtime_settings_defaults_and_overrides_without_env_file():
    defaults = Settings(_env_file=None)
    configured = Settings(
        _env_file=None,
        sqlserver_query_timeout_seconds=45,
        sqlserver_query_max_concurrency=2,
        sqlserver_query_acquire_timeout_seconds=1.5,
    )

    assert defaults.sqlserver_query_timeout_seconds == 30
    assert defaults.sqlserver_query_max_concurrency == 4
    assert defaults.sqlserver_query_acquire_timeout_seconds == 5
    assert configured.sqlserver_query_timeout_seconds == 45
    assert configured.sqlserver_query_max_concurrency == 2
    assert configured.sqlserver_query_acquire_timeout_seconds == 1.5


def test_env_example_documents_direct_query_settings_without_credentials():
    env_path = Path(__file__).resolve().parents[3] / ".env.example"
    values = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key] = value

    expected = {
        "OPS_SQLSERVER_HOST": "",
        "OPS_SQLSERVER_PORT": "1433",
        "OPS_SQLSERVER_DATABASE": "AirPollutionAnalysis",
        "OPS_SQLSERVER_USER": "",
        "OPS_SQLSERVER_PASSWORD": "",
        "OPS_SQLSERVER_DRIVER": "ODBC Driver 17 for SQL Server",
        "OPS_SQLSERVER_ENCRYPT": "yes",
        "OPS_SQLSERVER_TRUST_SERVER_CERTIFICATE": "no",
        "SQLSERVER_QUERY_TIMEOUT_SECONDS": "30",
        "SQLSERVER_QUERY_MAX_CONCURRENCY": "4",
        "SQLSERVER_QUERY_ACQUIRE_TIMEOUT_SECONDS": "5",
    }
    for key, value in expected.items():
        assert values.get(key) == value

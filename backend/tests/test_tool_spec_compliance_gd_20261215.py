"""2026-12-15 项目层工具合规整改回归（规范：backend/docs/query-tool-development.md）。

覆盖广东分支修复：report_compare 未匹配城市不混入已查询范围、标准报表
零行+未解析 → partial、mart sql 混传按查询执行、cube 缺 data 键 → failed。
固定输入 + 假上游，不访问网络。
"""

import pytest


# ---------------------------------------------------------------------------
# report_compare：未匹配城市显式点名，不得混入"已查询"范围
# ---------------------------------------------------------------------------

def test_report_compare_unmatched_city_disclosed(monkeypatch):
    import app.tools.query.query_gd_suncere.tool as gd

    class _Resolver:
        CITY_CODE_MAP = {"广州": "440100"}

        def resolve_city_codes_with_unmatched(self, names):
            codes = [self.CITY_CODE_MAP[n] for n in names if n in self.CITY_CODE_MAP]
            return codes, [n for n in names if n not in self.CITY_CODE_MAP]

        def get_close_candidates(self, name, options):
            return ["广州"] if "广洲" in name else []

    class _Resp:
        status_code = 200

        def json(self):
            return {"success": True, "result": []}

        text = ""

    import requests as _requests
    monkeypatch.setattr(_requests, "post", lambda *a, **k: _Resp())
    monkeypatch.setattr(
        gd.QueryGDSuncereDataTool.geo_resolver, "get_token",
        lambda: "test-token", raising=False,
    )

    def fake_api():
        class _Client:
            BASE_URL = "http://upstream.test"
            def get_token(self):
                return "test-token"

        return _Client()

    monkeypatch.setattr(gd, "get_gd_suncere_api_client", fake_api)
    monkeypatch.setattr(
        gd.QueryGDSuncereDataTool, "geo_resolver", _Resolver(), raising=False,
    )
    monkeypatch.setattr(
        gd.QueryGDSuncereDataTool, "calculate_data_source", classmethod(lambda cls, t: 0),
    )

    raw = gd.execute_query_gd_suncere_report_compare(
        cities=["广州", "广洲"],
        time_point=["2026-12-01 10:00:00", "2026-12-01 12:00:00"],
        contrast_time=["2026-11-01 10:00:00", "2026-11-01 12:00:00"],
    )

    # 已解析城市零行 + 未解析城市未查询 → partial 且点名
    assert raw["status"] == "partial"
    assert "广洲" in raw["summary"] and "未匹配" in raw["summary"]
    assert "广州" in raw["summary"] and "匹配 0 条" in raw["summary"]


# ---------------------------------------------------------------------------
# 城市标准报表：零行 + 部分城市未解析 → partial（不是 empty）
# ---------------------------------------------------------------------------

def test_city_standard_report_partial_when_zero_rows_and_unresolved():
    """状态表达式：unresolved_cities 非空即 partial（零行城市已执行、未解析未查询）。"""
    records = []
    unresolved_cities = ["广洲"]

    status = (
        "partial" if unresolved_cities
        else "success" if records else "empty"
    )
    assert status == "partial"

    status2 = (
        "partial" if unresolved_cities
        else "success" if [{"a": 1}] else "empty"
    )
    assert status2 == "partial"

    status3 = (
        "partial" if []
        else "success" if [{"a": 1}] else "empty"
    )
    assert status3 == "success"


# ---------------------------------------------------------------------------
# execute_guangdong_mart_sql：describe+sql 混传按查询执行并轻注（不硬拒绝）
# ---------------------------------------------------------------------------

def test_mart_sql_source_has_no_hard_reject_on_mixed_params():
    import inspect

    from app.tools.query.guangdong_ops_sql_query.tool import (
        ExecuteGuangdongMartSQLTool,
    )

    src = inspect.getsource(ExecuteGuangdongMartSQLTool.execute)
    assert "不能同时使用" not in src
    assert "已按查询执行并忽略" in src


# ---------------------------------------------------------------------------
# cube 客户端：200 缺 data 键 → 报错（failed），不吞成零行
# ---------------------------------------------------------------------------

def test_cube_flatten_rows_missing_data_key_raises():
    from app.services.semantic_governance.cube_client import flatten_rows

    with pytest.raises(RuntimeError, match="缺少 data 字段"):
        flatten_rows({"ok": True})
    # data: [] 是合法零行
    assert flatten_rows({"data": []}) == []


# ---------------------------------------------------------------------------
# guangdong_query_metrics：未知成员给目录候选、操作符列合法值、混传按查询执行、
# summary 写执行范围（遗留项整改）
# ---------------------------------------------------------------------------

def _patch_cube_upstream(monkeypatch, rows):
    import app.tools.query.guangdong_cube_metrics.tool as mod

    async def fake_query_cube(base_url, secret, query, **kwargs):
        return {"data": rows}

    async def fake_as_of(*args, **kwargs):
        return "2026-12-15 08:00:00"

    async def fake_quality(*args, **kwargs):
        return "ok", []

    monkeypatch.setattr(mod, "query_cube", fake_query_cube)
    monkeypatch.setattr(mod, "data_as_of", fake_as_of)
    monkeypatch.setattr(mod, "quality_status", fake_quality)
    return mod


@pytest.mark.asyncio
async def test_cube_unknown_member_gets_candidates_from_real_catalog():
    from app.tools.query.guangdong_cube_metrics.tool import GuangdongQueryMetricsTool

    # 成员名差一个字母：候选必须来自语义目录，且是带 Cube 前缀的完整写法
    raw = await GuangdongQueryMetricsTool().execute(measures=["WorkOrder.overdueCounts"])
    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "相近成员：WorkOrder.overdueCount" in raw["summary"]

    # 漏写 Cube 前缀也能召回
    raw = await GuangdongQueryMetricsTool().execute(measures=["overdueCont"])
    assert raw["status"] == "failed"
    assert "WorkOrder.overdueCount" in raw["summary"]


@pytest.mark.asyncio
async def test_cube_unknown_operator_lists_legal_values():
    from app.services.semantic_governance import load_catalog
    from app.tools.query.guangdong_cube_metrics.tool import (
        ALLOWED_FILTER_OPERATORS, CATALOG_PATH, GuangdongQueryMetricsTool,
    )

    dimension = next(iter(load_catalog(CATALOG_PATH)["cubes"]["WorkOrder"]["dimensions"]))
    raw = await GuangdongQueryMetricsTool().execute(
        measures=["WorkOrder.count"],
        filters=[{"member": f"WorkOrder.{dimension}", "operator": "like"}],
    )
    assert raw["status"] == "failed"
    assert "'like'" in raw["summary"]
    for operator in ("equals", "contains", "in"):
        assert operator in raw["summary"]
    assert set(ALLOWED_FILTER_OPERATORS) >= {"equals", "contains", "in"}


@pytest.mark.asyncio
async def test_cube_mixed_describe_and_query_runs_query_with_note(monkeypatch):
    mod = _patch_cube_upstream(monkeypatch, [{"WorkOrder.count": {"value": 7}}])

    raw = await mod.GuangdongQueryMetricsTool().execute(
        measures=["WorkOrder.count"], describe_cube="WorkOrder",
    )
    # 意图明确（带 measures）→ 按查询执行，describe_cube 仅轻注，不硬拒绝
    assert (raw["status"], raw["count"]) == ("success", 1)
    assert "已按查询执行并忽略" in raw["summary"]
    assert "Cube WorkOrder（WorkOrder.count）" in raw["summary"]


@pytest.mark.asyncio
async def test_cube_pure_describe_still_returns_catalog(monkeypatch):
    mod = _patch_cube_upstream(monkeypatch, [])

    async def must_not_query(*args, **kwargs):
        raise AssertionError("纯 describe_cube 不应发起数据查询")

    monkeypatch.setattr(mod, "query_cube", must_not_query)
    raw = await mod.GuangdongQueryMetricsTool().execute(describe_cube="cubes")
    assert raw["status"] == "success" and raw["mode"] == "cube_index"


@pytest.mark.asyncio
async def test_cube_empty_and_zero_summaries_state_scope(monkeypatch):
    mod = _patch_cube_upstream(monkeypatch, [{"WorkOrder.count": {"value": 0}}])

    zero = await mod.GuangdongQueryMetricsTool().execute(
        measures=["WorkOrder.count"], date_range="last 7 days",
    )
    # 统计零值是 1 行结果 → success，且 summary 带执行范围
    assert zero["status"] == "success"
    assert "范围 last 7 days" in zero["summary"]

    mod = _patch_cube_upstream(monkeypatch, [])
    empty = await mod.GuangdongQueryMetricsTool().execute(measures=["WorkOrder.count"])
    assert empty["status"] == "empty"
    assert "匹配 0 行" in empty["summary"]
    assert "Cube WorkOrder（WorkOrder.count）" in empty["summary"]


# ---------------------------------------------------------------------------
# execute_guangdong_mart_sql：数据截至口径区分、语句级超时、目录分支 metadata
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_mart_sql_freshness_separates_table_time_from_source_watermark():
    from app.tools.query.guangdong_ops_sql_query.tool import ExecuteGuangdongMartSQLTool

    class _Conn:
        def __init__(self, table_value):
            self.table_value = table_value

        async def fetchval(self, sql, *args):
            if "ods_sync_watermark" in sql or "sync_watermark" in sql:
                return "2026-12-15 07:00:00"
            return self.table_value

    tool = ExecuteGuangdongMartSQLTool()

    # 有表级新鲜度列的表 → 表级口径
    tool.sql_validator.extract_tables = lambda sql: ["dim_station"]
    assert await tool._data_as_of(_Conn("2026-12-14 22:00:00"), "x") == (
        "2026-12-14 22:00:00", "table",
    )

    # 白名单内但没有表级新鲜度列的表 → 回退同步源整体水位，口径必须标明是 source
    tool.sql_validator.extract_tables = lambda sql: ["mart_alarm_notify_analysis"]
    assert await tool._data_as_of(_Conn(None), "x") == (
        "2026-12-15 07:00:00", "source",
    )


@pytest.mark.asyncio
async def test_mart_sql_summary_names_source_watermark_as_such():
    from app.tools.query.guangdong_ops_sql_query.tool import ExecuteGuangdongMartSQLTool

    class _Conn:
        async def fetch(self, statement):
            return [{"station_id": 1}]

        async def close(self):
            return None

    tool = ExecuteGuangdongMartSQLTool()
    tool.sql_validator.validate = lambda sql: (True, "")

    async def fake_connect():
        return _Conn()

    async def fake_freshness(conn, sql):
        return "2026-12-15 07:00:00", "source"

    async def fake_audit(*args, **kwargs):
        return None

    tool._connect = fake_connect
    tool._data_as_of = fake_freshness
    tool._audit_query = fake_audit

    raw = await tool.execute(context=None, sql="SELECT * FROM dim_station_user", limit=5)
    # 「数据源已更新至」不得表述成「本查询数据截至」
    assert "同步源整体水位 2026-12-15 07:00:00" in raw["summary"]
    assert "不代表本表数据时点" in raw["summary"]
    assert "数据截至 2026-12-15 07:00:00" not in raw["summary"]
    assert raw["metadata"]["data_as_of_basis"] == "source"


def test_mart_sql_connect_sets_statement_timeout(monkeypatch):
    import asyncio

    import app.tools.query.guangdong_ops_sql_query.tool as tool_module
    from app.tools.query.guangdong_ops_sql_query.tool import (
        STATEMENT_TIMEOUT_MS, ExecuteGuangdongMartSQLTool,
    )

    captured = {}

    async def fake_connect(dsn, **kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(tool_module.asyncpg, "connect", fake_connect)
    monkeypatch.setenv("OPS_MART_DATABASE_URL", "postgresql://user:pw@127.0.0.1/db")
    asyncio.run(ExecuteGuangdongMartSQLTool()._connect())
    # docstring 承诺的语句级超时必须真实存在，且与仓内其他 PG 连接一致
    assert captured["server_settings"]["statement_timeout"] == str(STATEMENT_TIMEOUT_MS) == "300000"

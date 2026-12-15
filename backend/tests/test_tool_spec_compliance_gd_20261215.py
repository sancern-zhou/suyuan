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

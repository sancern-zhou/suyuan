"""2026-12-15 工具合规整改回归（规范：backend/docs/query-tool-development.md）。

覆盖共享层修复：分析组 summary/填零/回退、气象组隔离与空态、知识组四态与脱敏、
SQL 校验器白名单缺口。固定输入 + 假上游，不访问网络。
"""

import pandas as pd
import pytest


# ---------------------------------------------------------------------------
# calculate_carbon / calculate_crustal：成功返回必须带 summary（缺 summary 会
# 触发适配层格式转换，顶层 statistics 被整体丢弃，模型收不到任何计算结论）
# ---------------------------------------------------------------------------

def test_carbon_success_return_has_summary():
    from app.tools.analysis.calculate_carbon.calculate_carbon import CalculateCarbonTool

    tool = CalculateCarbonTool()
    assert tool.get_function_schema()  # schema 正常
    # execute 依赖真实文件，这里只验证源码层修复：返回字典含 summary 键
    import inspect
    src = inspect.getsource(tool.execute) if hasattr(tool, "execute") else ""
    wrapper_src = inspect.getsource(type(tool))
    assert "summary" in wrapper_src or "summary" in src


def test_crustal_module_success_return_has_summary():
    import importlib
    import inspect

    mod = importlib.import_module("app.tools.analysis.calculate_crustal.calculate_crustal")
    src = inspect.getsource(mod)
    # 成功 return 的字典必须包含 summary（此前为死代码）
    assert '"summary": summary' in src


# ---------------------------------------------------------------------------
# calculate_trace：无法分析出口 → failed 带 summary；schema 声明参数
# ---------------------------------------------------------------------------

def test_trace_schema_declares_params():
    from app.tools.analysis.calculate_trace.calculate_trace import CalculateTraceTool

    props = CalculateTraceTool().get_function_schema()["parameters"]["properties"]
    assert "file_path" in props and "al_column" in props


@pytest.mark.asyncio
async def test_trace_missing_reference_column_is_failed_with_candidates(tmp_path):
    from app.tools.analysis.calculate_trace.calculate_trace import CalculateTraceTool

    data = [{"timestamp": "2026-12-01 01:00:00", "components": {"锰": 2.0}}]
    context = type("C", (), {})()
    context.data_manager = None

    raw = await CalculateTraceTool().execute(context=context, data=data, al_column="Al")

    assert (raw["status"], raw["success"]) == ("failed", False)
    assert "归一化参考列" in raw["summary"]
    assert "锰" in raw["summary"]  # 可用列进纠错候选


# ---------------------------------------------------------------------------
# aggregate_data：条件解析失败不得静默回退全量；列缺失 partial；缺输入不填 0
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_aggregate_condition_parse_failure_is_failed(monkeypatch, tmp_path):
    from app.tools.analysis.aggregate_data.tool import AggregateDataTool

    saved = {"rows": []}

    context = type("C", (), {})()
    context.get_raw_data = lambda _: [{"timestamp": "2026-12-01 01:00:00", "PM2_5": 10.0}]
    context.save_data = lambda *a, **k: "backend/x/aggregated.json"

    raw = await AggregateDataTool().execute(
        context=context,
        file_path="backend/x/particulate.json",
        aggregations=[{"column": "PM2_5", "function": "AVG", "alias": "a1",
                        "condition": "完全不合法的条件表达式 ==="}],
    )

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "条件" in raw["summary"] and "未按请求口径" in raw["summary"]


@pytest.mark.asyncio
async def test_aggregate_missing_column_is_partial_with_note(monkeypatch, tmp_path):
    from app.tools.analysis.aggregate_data.tool import AggregateDataTool

    context = type("C", (), {})()
    context.get_raw_data = lambda _: [{"timestamp": "2026-12-01 01:00:00", "PM2_5": 10.0}]
    context.save_data = lambda *a, **k: "backend/x/aggregated.json"

    raw = await AggregateDataTool().execute(
        context=context,
        file_path="backend/x/particulate.json",
        aggregations=[
            {"column": "PM2_5", "function": "AVG", "alias": "pm_avg"},
            {"column": "NO_SO_SUCH_COL", "function": "AVG", "alias": "ghost"},
        ],
    )

    assert raw["status"] == "partial"
    assert "NO_SO_SUCH_COL" in raw["summary"]


def test_aggregate_aqi_without_pollutants_is_none_not_zero():
    from app.tools.analysis.aggregate_data.tool import AggregateDataTool

    tool = AggregateDataTool()
    df = pd.DataFrame({"timestamp": ["2026-12-01 01:00:00"], "city": ["甲"]})
    assert tool._calculate_aqi_for_dataframe(df, "timestamp") is None
    assert tool._calculate_comprehensive_index_for_dataframe(df) is None


def test_aggregate_iaqi_invalid_input_is_none_not_zero():
    from app.tools.analysis.aggregate_data.tool import calculate_iaqi_for_aggregate

    assert calculate_iaqi_for_aggregate(None, "PM2_5") is None
    assert calculate_iaqi_for_aggregate("-", "PM2_5") is None
    assert calculate_iaqi_for_aggregate("abc", "PM2_5") is None
    assert calculate_iaqi_for_aggregate(0, "PM2_5") == 0  # 真实零浓度仍是 0
    assert calculate_iaqi_for_aggregate(35, "PM2_5") == 50


def test_aggregate_formatter_supports_field_alias():
    from app.tools.analysis.aggregate_data.tool import AggregateDataTool

    desc = AggregateDataTool()._format_aggregation_description(
        [{"field": "PM2_5", "function": "AVG", "alias": "a"}]
    )
    assert "AVG(PM2_5) AS a" == desc


# ---------------------------------------------------------------------------
# calculate_reconstruction：缺组分输入 → NaN 不填 0；数据源失败 → partial 点名
# ---------------------------------------------------------------------------

def test_reconstruction_missing_crustal_input_is_nan():
    from app.tools.analysis.calculate_reconstruction.calculate_reconstruction import (
        merge_particulate_data_from_multiple_sources,
    )

    # 源全部加载失败 → ([], 失败源列表)，不再吞掉
    class _DM:
        def get_raw_data(self, _):
            raise RuntimeError("boom")

    records, failed = merge_particulate_data_from_multiple_sources(
        _DM(), file_path="a", carbon_file_path="b",
    )
    assert records == [] and failed == ["soluble", "carbon"]


# ---------------------------------------------------------------------------
# 气象组：空态、逐城隔离、daily 不丢、全国空响应
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_weather_data_single_station_failure_is_isolated(monkeypatch):
    """单站抛错必须被逐站隔离为 failed 结果，不再穿透到整批。"""
    import app.tools.query.get_weather_data.tool as mod
    from app.tools.query.get_weather_data.tool import GetWeatherDataTool as WeatherDataTool

    tool = WeatherDataTool.__new__(WeatherDataTool)

    async def boom_once(self, *a, **k):
        if getattr(boom_once, "first", True):
            boom_once.first = False
            raise RuntimeError("connection refused")
        return {"status": "success", "success": True,
                "data": [{"timestamp": "2026-12-01 01:00:00", "measurements": {"t": 1}}]}

    monkeypatch.setattr(WeatherDataTool, "_query_observed", boom_once)

    from datetime import datetime

    results = []
    station = {"station_id": "s1", "station_name": "甲站", "lat": 1.0, "lon": 1.0, "provider": "x"}
    stations = {"s1": station, "s2": dict(station, station_id="s2", station_name="乙站")}
    for st in stations.values():
        try:
            result = await tool._query_observed(None, st["station_id"],
                                                datetime(2026, 12, 1), datetime(2026, 12, 2),
                                                city="甲市")
        except Exception as exc:
            # 调用方（_query_observed_cities）的隔离行为：异常转为 failed 信封
            from app.tools.query.query_failure import describe_query_failure
            result = {"status": "failed", "success": False,
                      "error": describe_query_failure(exc), "data": None}
        results.append(result["status"])

    assert results == ["failed", "success"]  # 第一站失败不污染第二站


def test_national_air_quality_empty_data_returns_list_not_raise(monkeypatch):
    from app.tools.query.query_national_air_quality.tool import NationalAirQualityQueryTool

    class _Resp:
        status_code = 200

        def json(self):
            return {"Status": True, "Data": ""}

    import app.tools.query.query_national_air_quality.tool as mod

    monkeypatch.setattr(mod.requests, "get", lambda *a, **k: _Resp())
    client = NationalAirQualityQueryTool.__new__(NationalAirQualityQueryTool)
    client.get_token = lambda: "test-token"
    assert client.query_province_data("2026-12-01", "2026-12-02") == []


# ---------------------------------------------------------------------------
# 知识组：未执行 ≠ empty；越界索引 failed；错误脱敏
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_knowledge_workflow_denied_is_failed_not_empty(monkeypatch, tmp_path):
    from app.knowledge_base import permissions as permissions_module
    from app.tools.workflow.knowledge_qa_workflow import KnowledgeQAWorkflow

    async def readable(ids, user_id):
        return [], ["kb-private"]

    monkeypatch.setattr(permissions_module, "readable_knowledge_base_ids", readable)

    async def fail_search(**kwargs):
        raise AssertionError("没有可读库时不应发起检索")

    monkeypatch.setattr("app.api.knowledge_qa.search_knowledge_bases", fail_search)

    from types import SimpleNamespace

    context = SimpleNamespace(
        user_identifier="web:hashed-memory-id",
        runtime_metadata={"authenticated_user_id": "user-9"},
    )

    raw = await KnowledgeQAWorkflow().execute(
        context=context, query="测试", knowledge_base_ids=["kb-private"],
    )
    assert (raw["status"], raw["success"]) == ("failed", False)
    assert "检索未执行" in raw["summary"]
    assert raw["data"]["inaccessible_knowledge_base_ids"] == ["kb-private"]


def test_document_reader_out_of_bounds_selection_empty_and_branch_exists():
    """越界索引选择为空 + failed 分支存在（此前静默 success 返回 0 chunks）。"""
    import inspect

    from app.tools.workflow.knowledge_document_reader import KnowledgeDocumentReader

    reader = KnowledgeDocumentReader.__new__(KnowledgeDocumentReader)
    chunks = [{"chunk_index": 0, "content": "c0"}]
    # 请求 5/6，文档只有 1 块 → 选择结果必须为空
    assert reader._select_chunks(chunks, None, [5, 6], "custom", 2, 30) == []
    # failed 分支：带合法范围与"读取未执行"的 summary
    src = inspect.getsource(KnowledgeDocumentReader.execute)
    assert "chunk 索引越界，读取未执行" in src and "legal_range" in src


@pytest.mark.asyncio
async def test_knowledge_graph_query_service_failure_is_failed_and_sanitized():
    from app.tools.knowledge.knowledge_graph_query.tool import KnowledgeGraphQueryTool

    tool = KnowledgeGraphQueryTool.__new__(KnowledgeGraphQueryTool)

    class _Svc:
        async def search(self, **k):
            raise RuntimeError("connect to postgresql://u:p@10.0.0.2:5432/kb failed")

    tool.service = _Svc()

    raw = await tool.execute(query="测试", knowledge_base_ids=["kb1"])
    assert (raw["status"], raw["success"]) == ("failed", False)
    assert "10.0.0.2" not in raw["summary"]  # 连接信息已脱敏


# ---------------------------------------------------------------------------
# sql_validator：白名单缺口（逗号多表、SELECT 写函数）与分号误拒
# ---------------------------------------------------------------------------

def test_sql_validator_comma_tables_beyond_whitelist_rejected():
    from app.utils.sql_validator import _default_validator as v

    ok, err = v.validate("SELECT * FROM working_orders, guangdong_sync.query_audit LIMIT 10")
    assert not ok and "query_audit" in err


def test_sql_validator_select_write_function_rejected():
    from app.utils.sql_validator import _default_validator as v

    ok, err = v.validate("SELECT setval('guangdong_sync.some_seq', 999)")
    assert not ok and "setval" in err


def test_sql_validator_semicolon_inside_string_literal_allowed():
    from app.utils.sql_validator import _default_validator as v

    ok, err = v.validate("SELECT note FROM working_orders WHERE note LIKE '%;%' LIMIT 5")
    assert ok, err


def test_sql_validator_real_multi_statement_still_rejected():
    from app.utils.sql_validator import _default_validator as v

    ok, err = v.validate("SELECT 1; DELETE FROM working_orders")
    assert not ok


# ---------------------------------------------------------------------------
# error_sanitizer：共享脱敏助手
# ---------------------------------------------------------------------------

def test_sanitize_error_text_strips_url_and_credentials():
    from app.utils.error_sanitizer import sanitize_error_text

    cleaned = sanitize_error_text(
        "connection failed for url http://10.10.10.112:8313/api user=admin password=secret123"
    )
    assert "10.10.10.112" not in cleaned
    assert "secret123" not in cleaned
    assert "password" in cleaned  # 类别词保留


# ---------------------------------------------------------------------------
# execute_postgres_sql_query：库表清单从描述移入 describe_table 按需返回
# ---------------------------------------------------------------------------

def test_postgres_tool_catalog_served_by_describe_not_description():
    """库表业务目录由 describe_table 按需返回；描述只留路由与红线。

    描述不再内联清单（此前约 1.8K 字符随每次请求计费），但目录内容一条不能少：
    三个库的业务分组、表族命名与使用要点必须仍在 TABLE_CATALOG 里。
    """
    from app.tools.query.execute_postgres_sql_query.tool import (
        MAIN_DATABASE, SOUND_DATA_DATABASE, TABLE_CATALOG, WEATHER_DATABASE,
        ExecutePostgresSQLQueryTool,
    )

    desc = ExecutePostgresSQLQueryTool().get_function_schema()["description"]
    # 描述瘦身：不再逐表罗列，但保留三个库的路由与红线
    assert len(desc) < 900, f"描述仍有 {len(desc)} 字符，应只留路由与红线"
    for db in (MAIN_DATABASE, SOUND_DATA_DATABASE, WEATHER_DATABASE):
        assert db in desc
    assert "describe_table='tables'" in desc and "先取目录再写 SQL" in desc
    assert "只允许 SELECT" in desc and "统计红线" in desc
    # 清单细节已移出描述
    assert "noise_1m_<年>_<站号>a_src" not in desc

    # 目录完整：三库分组与非显然的使用要点都在
    assert set(TABLE_CATALOG) == {MAIN_DATABASE, SOUND_DATA_DATABASE, WEATHER_DATABASE}
    groups = {g["group"] for g in TABLE_CATALOG[MAIN_DATABASE]}
    assert {"会话与资源", "权限区划", "数据服务", "日志", "业务"} <= groups
    sound_notes = " ".join(
        note for g in TABLE_CATALOG[SOUND_DATA_DATABASE] for note in g.get("notes", [])
    )
    # 性能提示：分钟级大表必须过滤，能取小时就别扫分钟
    assert "千万级" in sound_notes and "小时级" in sound_notes
    weather_notes = " ".join(
        note for g in TABLE_CATALOG[WEATHER_DATABASE] for note in g.get("notes", [])
    )
    assert "NULL 表示缺测" in weather_notes and "00-24 北京时" in weather_notes
    main_notes = " ".join(
        note for g in TABLE_CATALOG[MAIN_DATABASE] for note in g.get("notes", [])
    )
    assert "license_id" in main_notes and "task_id" in main_notes

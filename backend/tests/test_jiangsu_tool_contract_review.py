"""江苏工具面规范审查回归（2026-12-15 全量审查后修复）。

- 大结果外置依赖 ExecutionContext：相关工具必须声明 requires_context，否则适配器不注入
  context，超过 24 行的结果会全量内联而不是落盘取样本（描述却承诺会外置）；
- execute_jiangsu_mart_sql 全分支 UDF 形态：未执行/失败 data=None、零行 empty、失败原因脱敏；
- jiangsu_query_metrics 目录分支带 status/metadata；
- 项目工具的参数都有说明；条件默认不发布成固定 default。
"""

import inspect
import json
from pathlib import Path

import asyncpg.exceptions as pgexc
import pytest

from app.tools.jiangsu.query_tools import (
    JiangsuCityDataTool,
    JiangsuDistrictDataTool,
    JiangsuStatisticsTool,
)
from app.tools.jiangsu.work_order_dispatch import JiangsuFaultWorkOrderDraftTool
from app.tools.query.jiangsu_cube_metrics.tool import JiangsuQueryMetricsTool
from app.tools.query.jiangsu_ops_metrics.tool import JiangsuOpsMetricsTool
from app.tools.query.jiangsu_ops_sql_query.tool import ExecuteJiangsuOpsSQLQueryTool

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------- 外置依赖 context
@pytest.mark.parametrize("tool_cls", [
    JiangsuStatisticsTool, JiangsuCityDataTool, JiangsuDistrictDataTool, JiangsuFaultWorkOrderDraftTool,
])
def test_tools_that_need_the_session_declare_requires_context(tool_cls):
    tool = tool_cls()
    assert tool.requires_context is True
    # 适配器按位置参数传入 ExecutionContext：execute 的首参必须是 context。
    assert list(inspect.signature(tool.execute).parameters)[0] == "context"


@pytest.mark.asyncio
async def test_city_data_externalizes_large_results_when_context_is_injected(monkeypatch):
    """外置生效：完整结果落盘，data 只剩首尾样本，摘要说明总量与样本量。"""
    tool = JiangsuCityDataTool()

    async def request(path, params):
        return {"result": {"items": [
            {"code": "320100", "timePoint": f"2026-12-01T{hour:02d}:00:00", "aqi": str(50 + hour)}
            for hour in range(40)
        ], "totalCount": 40}}

    monkeypatch.setattr(tool, "_get", request)
    saved = {}

    class _Context:
        def save_data(self, data, schema, metadata=None, **kwargs):
            saved.update(data=data, schema=schema)
            return "backend/backend_data_registry/sessions/demo/data/city.json"

    result = await tool.execute(
        _Context(), data_kind="city_hour", codes=["320100"],
        start_time="2026-12-01 00:00:00", end_time="2026-12-02 00:00:00",
    )

    assert result["status"] == "success" and result["success"] is True
    assert len(saved["data"]) == 40 and saved["schema"].endswith("city_hour_filtered")
    assert result["file_path"].endswith("city.json")
    assert len(result["data"]) == 24            # 首尾各 12 条
    assert result["data_complete"] is False and result["record_count"] == 40
    assert result["metadata"]["context_data"]["externalized"] is True
    assert "共 40 条已完整保存" in result["summary"] and "首尾 24 条样本" in result["summary"]


@pytest.mark.asyncio
async def test_city_data_keeps_small_results_inline_without_sample_note(monkeypatch):
    tool = JiangsuCityDataTool()

    async def request(path, params):
        return {"result": {"items": [
            {"code": "320100", "timePoint": f"2026-12-01T{hour:02d}:00:00", "aqi": str(50 + hour)}
            for hour in range(3)
        ], "totalCount": 3}}

    monkeypatch.setattr(tool, "_get", request)
    result = await tool.execute(None, data_kind="city_hour", codes=["320100"],
                                start_time="2026-12-01 00:00:00", end_time="2026-12-02 00:00:00")
    assert result["status"] == "success" and len(result["data"]) == 3
    assert "样本" not in result["summary"] and "file_path" not in result


# ---------------------------------------------------------------- execute_jiangsu_mart_sql
class _FakeConn:
    def __init__(self, rows):
        self._rows = rows

    async def fetch(self, *args, **kwargs):
        return self._rows

    async def fetchval(self, *args, **kwargs):
        return None      # 数据时点未知

    async def close(self):
        return None


def _mart_tool(monkeypatch, rows=None, connect_error=None):
    tool = ExecuteJiangsuOpsSQLQueryTool()
    tool._mart_dsn = lambda: "postgresql://fake"

    async def fake_connect(*args, **kwargs):
        if connect_error is not None:
            raise connect_error
        return _FakeConn(rows or [])

    async def no_audit(*args, **kwargs):
        return None

    async def no_quality_checks(conn, datasets):
        return []

    monkeypatch.setattr("app.tools.query.jiangsu_ops_sql_query.tool.asyncpg.connect", fake_connect)
    monkeypatch.setattr(tool, "_audit", no_audit)
    monkeypatch.setattr(tool, "_quality_checks", no_quality_checks)
    return tool


@pytest.mark.asyncio
async def test_mart_sql_failures_return_null_data_not_empty_list(monkeypatch):
    """未执行或执行失败：failed/false/null。空列表只留给“执行了且匹配 0 行”。"""
    tool = _mart_tool(monkeypatch)

    # 混合传入：意图明确时按查询执行，describe_table 被忽略并在 summary 轻注。
    mixed = await tool.execute(describe_table="tables", sql="SELECT x FROM mart_work_order_analysis")
    assert mixed["status"] == "empty" and mixed["success"] is True and mixed["data"] == []
    assert "已按查询执行并忽略" in mixed["summary"]

    neither = await tool.execute()
    assert neither["status"] == "failed" and neither["data"] is None

    rejected = await tool.execute(sql="DROP TABLE mart_work_order_analysis")
    assert rejected["status"] == "failed" and rejected["data"] is None
    assert "SQL验证失败" in rejected["summary"] and "查询未执行" in rejected["summary"]

    unknown = await tool.execute(describe_table="no_such_table")
    assert unknown["status"] == "failed" and unknown["data"] is None
    assert unknown["metadata"]["failed_stage"] == "参数校验"


@pytest.mark.asyncio
async def test_mart_sql_zero_rows_is_empty_with_data_kept_as_empty_list(monkeypatch):
    tool = _mart_tool(monkeypatch, [])
    result = await tool._execute_sql("SELECT x FROM mart_work_order_analysis", limit=5, context=None)
    assert result["status"] == "empty" and result["success"] is True
    assert result["data"] == [] and result["metadata"]["row_count"] == 0
    assert "匹配 0 行" in result["summary"]
    # 数据时点未知时不能显示成 “数据截至 None”。
    assert "None" not in result["summary"] and "未知" in result["summary"]


@pytest.mark.asyncio
async def test_mart_sql_connection_failure_hides_connection_details(monkeypatch):
    leaked = "could not connect to server: 10.0.0.5:5433 (agent_reader)"
    tool = _mart_tool(monkeypatch, connect_error=pgexc.ConnectionDoesNotExistError(leaked))
    result = await tool._execute_sql("SELECT x FROM mart_work_order_analysis", limit=5, context=None)
    assert result["status"] == "failed" and result["data"] is None
    assert "10.0.0.5" not in result["summary"] and "agent_reader" not in result["summary"]
    assert result["metadata"]["failed_stage"] == "sql_execution"


def test_mart_sql_visible_error_keeps_only_statement_rejections():
    visible = ExecuteJiangsuOpsSQLQueryTool._visible_error
    column = pgexc.UndefinedColumnError('column "city" does not exist')
    # 语句被拒绝：消息只含 SQL 标识符，是模型自愈所需。
    assert "column" in visible(column) and "does not exist" in visible(column)
    # 认证失败、连接、超时、配置缺失：只给类别或脱敏说明。
    auth = pgexc.InvalidPasswordError('password authentication failed for user "agent_reader"')
    assert "agent_reader" not in visible(auth)
    assert visible(TimeoutError()) == "查询超时"
    assert "未配置" in visible(RuntimeError("OPS_MART_DATABASE_URL 未配置（agent_reader 只读连接）"))
    assert visible(RuntimeError("boom at 10.0.0.5")) == "处理查询时发生内部错误"


@pytest.mark.asyncio
async def test_mart_sql_catalog_and_describe_carry_status(monkeypatch):
    tool = _mart_tool(monkeypatch, [{"column_name": "city_name", "data_type": "text"}])
    catalog = await tool.execute(describe_table="tables")
    assert catalog["status"] == "success" and catalog["metadata"]["operation"] == "catalog"

    described = await tool.execute(describe_table="mart_work_order_analysis")
    assert described["status"] == "success"
    assert described["metadata"]["operation"] == "describe_table"
    assert described["columns"] == ["city_name:text"]
    # 结构查询按结果契约不带行数据。
    assert "data" not in described


# ---------------------------------------------------------------- jiangsu_query_metrics 目录分支
@pytest.mark.asyncio
async def test_metrics_describe_branches_carry_status_and_metadata(monkeypatch):
    async def no_audit(*args, **kwargs):
        return None

    tool = JiangsuQueryMetricsTool()
    monkeypatch.setattr(tool, "_audit", no_audit)
    unknown = await tool.execute(describe_cube="NoSuchCube")
    assert unknown["status"] == "failed" and unknown["success"] is False and unknown["data"] is None
    assert "WorkOrder" in unknown["summary"]            # 错误即目录：给出可用 Cube

    described = await tool.execute(describe_cube="WorkOrder")
    assert described["status"] == "success" and described["metadata"]["cube"] == "WorkOrder"

    restricted = JiangsuOpsMetricsTool()
    monkeypatch.setattr(restricted, "_audit", no_audit)
    index = await restricted.execute(describe_cube="cubes")
    assert index["status"] == "success" and index["metadata"]["operation"] == "cube_index"


# ---------------------------------------------------------------- 参数契约
def test_statistics_station_type_is_not_published_as_a_fixed_default():
    """不传 station_type 等同“全部”，但站点级统计在未给站点参数时会进一步缺省为省控子集。"""
    props = JiangsuStatisticsTool().function_schema["parameters"]["properties"]
    assert "default" not in props["station_type"]
    assert "省控" in props["station_type"]["description"]
    assert "默认全网站点" not in props["codes"]["description"]
    assert "省控" in props["codes"]["description"]
    assert "24" in props["max_results"]["description"]


def test_project_tool_parameters_all_carry_descriptions(monkeypatch):
    """项目工具的每个参数都要有说明（单位、格式、枚举含义是模型选对参数的依据）。"""
    from app.project_config.loader import load_project_context
    from app.tools import create_global_tool_registry
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    registry = create_global_tool_registry(context=load_project_context("jiangsu-ops", repo_root=REPO_ROOT))
    missing = {}
    for name in registry.list_tools():
        tool = registry.get_tool(name)
        if "jiangsu" not in type(tool).__module__:
            continue
        schema = tool.get_function_schema() if hasattr(tool, "get_function_schema") else tool.function_schema
        properties = (schema.get("parameters") or {}).get("properties") or {}
        gaps = [key for key, spec in properties.items()
                if not str((spec or {}).get("description", "")).strip()]
        if gaps:
            missing[name] = gaps
    assert missing == {}


# ---------------------------------------------------------------- 目录/契约按需读取（描述收敛）
def test_core_query_tools_keep_compact_descriptions():
    """语义目录/逐表契约不再内联进描述：路由直接写在描述里，具体用法指引调用前读目录或文档。"""
    cube = JiangsuQueryMetricsTool().get_function_schema()
    mart = ExecuteJiangsuOpsSQLQueryTool().get_function_schema()
    cube_size = len(json.dumps(cube, ensure_ascii=False))
    mart_size = len(json.dumps(mart, ensure_ascii=False))
    assert cube_size <= 2500, cube_size
    assert mart_size <= 2500, mart_size

    # 路由说明直接写在工具描述里（不挪进文档）
    assert "execute_ops_sql_query" in cube["description"]
    assert "execute_jiangsu_mart_sql" in cube["description"]
    assert "jiangsu_query_statistics" in cube["description"]
    assert "WorkOrder.overdueRate" in cube["description"]
    assert "execute_ops_sql_query" in mart["description"]
    assert "jiangsu_query_metrics" in mart["description"]

    # 具体用法：调用前先读目录/文档
    assert "describe_cube" in cube["description"]
    assert "describe_table" in mart["description"] and "contract.txt" in mart["description"]

    # 旧内联内容已移出描述
    assert "■ WorkOrder" not in cube["description"] and "度量(measures):" not in cube["description"]
    assert "mart_work_order_analysis（一行" not in mart["description"]


@pytest.mark.asyncio
async def test_metrics_describe_returns_member_catalog(monkeypatch):
    tool = JiangsuQueryMetricsTool()

    async def no_audit(*args, **kwargs):
        return None

    monkeypatch.setattr(tool, "_audit", no_audit)
    result = await tool.execute(describe_cube="WorkOrder")
    measures = {item["name"] for item in result["members"]["measures"]}
    dimensions = {item["name"] for item in result["members"]["dimensions"]}
    assert "count" in measures and "responseWithin2hRate" in measures
    assert "cityName" in dimensions and "createTime" in dimensions
    assert all(item["title"] for item in result["members"]["measures"] + result["members"]["dimensions"])


@pytest.mark.asyncio
async def test_metrics_unknown_member_errors_self_heal(monkeypatch):
    tool = JiangsuQueryMetricsTool()

    async def no_audit(*args, **kwargs):
        return None

    monkeypatch.setattr(tool, "_audit", no_audit)
    typo = await tool.execute(measures=["WorkOrder.responseWithin2hRat"])
    assert typo["status"] == "failed"
    assert "相近的可查成员" in typo["summary"] and "WorkOrder.responseWithin2hRate" in typo["summary"]
    assert "describe_cube" in typo["summary"]

    wrong_cube = await tool.execute(measures=["Nope.count"])
    assert "未知 Cube" in wrong_cube["summary"] and "WorkOrder" in wrong_cube["summary"]

    wrong_kind = await tool.execute(measures=["WorkOrder.count"], dimensions=["WorkOrder.count"])
    assert "是度量不是维度" in wrong_kind["summary"] and "describe_cube" in wrong_kind["summary"]
    assert "放回 measures" in wrong_kind["summary"]

    # 漏写 Cube 前缀：先跨 Cube 召回该成员，再提示正确写法。
    no_prefix = await tool.execute(measures=["responseWithin2hRate"])
    assert "缺少 Cube 前缀" in no_prefix["summary"]
    assert "WorkOrder.responseWithin2hRate" in no_prefix["summary"]


@pytest.mark.asyncio
async def test_mart_describe_table_returns_full_table_contract(monkeypatch):
    tool = _mart_tool(monkeypatch, [{"column_name": "city_name", "data_type": "text"}])
    described = await tool.execute(describe_table="mart_work_order_analysis")
    assert described["status"] == "success" and described["columns"] == ["city_name:text"]
    contract = described["contract"]
    assert "mart_work_order_analysis（一行" in contract
    assert "4小时恢复率" in contract and "故障单" in contract
    # 契约全局规则（方言/通用总则）随契约返回，不必 read_file 全文。
    assert "PostgreSQL" in described["contract_rules"]

    ods = await tool.execute(describe_table="alm_rule")
    assert ods["status"] == "success" and "alm_rule" in ods["contract"]


@pytest.mark.asyncio
async def test_mart_describe_table_supports_batch_and_limits(monkeypatch):
    tool = _mart_tool(monkeypatch, [{"column_name": "city_name", "data_type": "text"}])
    batch = await tool.execute(describe_table="mart_work_order_analysis, dim_station")
    assert batch["status"] == "success" and batch["success"] is True
    assert [item["table"] for item in batch["tables"]] == ["mart_work_order_analysis", "dim_station"]
    assert all(item["columns"] == ["city_name:text"] and item["contract"] for item in batch["tables"])
    assert "PostgreSQL" in batch["contract_rules"]

    too_many = await tool.execute(describe_table=",".join(["dim_station"] * 6))
    assert too_many["status"] == "failed" and "最多" in too_many["summary"]

    unknown = await tool.execute(describe_table="mart_work_order_analysis,nope_x")
    assert unknown["status"] == "failed" and unknown["data"] is None
    assert "nope_x" in unknown["summary"]

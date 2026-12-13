"""广东站点目录工具的结果状态（规范：backend/docs/query-tool-development.md）。

monitoring / component 两个目录工具使用仓库内真实数据源（零网络）；
station_catalog（运维台账）需要 DSN，用假 provider 覆盖结果语义。

覆盖：命中（success）、筛选零行（empty：回显请求条件 + 可用城市/候选，无泛化重试话术）、
数据源为空（failed，data=None）、数据源空与筛选零行分开、部分未命中可见、
limit 截断声明、非法类型词/大小写编码的处理。
"""

import json

import pytest

from app.agent.memory.session_memory import SessionMemory, _minimal_tool_result
from app.agent.runtime.agent_runtime import _round_progress
from app.agent.tool_adapter import _standardize_tool_result
from app.tools.guangdong.component_station_catalog.tool import ComponentStationCatalogTool
from app.tools.guangdong.monitoring_station_catalog.tool import MonitoringStationCatalogTool


def _model_view(tool_name, raw, tmp_path):
    std = _standardize_tool_result(tool_name, raw, 0.1)
    record = {
        "tool_name": tool_name, "tool_use_id": "toolu_status",
        "tool_input": {"case": tool_name}, "result": std,
    }
    session = SessionMemory("catalog-result-status", base_dir=tmp_path)
    session.add_user_message("查站点目录")
    session.add_streaming_tool_results([record])
    view = json.loads(session.get_messages_for_llm()[-1]["content"][0]["content"])
    progress, _ = _round_progress([record], None)
    return std, view, _minimal_tool_result(std), progress


def _assert_chain(tool_name, raw, tmp_path, status):
    assert raw["status"] == status and raw["success"] is (status != "failed")
    std, view, minimal, progress = _model_view(tool_name, raw, tmp_path)
    assert (std["status"], std["success"]) == (status, status != "failed")
    assert view["summary"] == raw["summary"]
    assert minimal["summary"] == raw["summary"]
    assert progress is (status in ("success", "partial"))


# ---------------------------------------------------------------- monitoring_station_catalog

@pytest.mark.asyncio
async def test_monitoring_catalog_success_and_truncation(tmp_path):
    tool = MonitoringStationCatalogTool()
    raw = await tool.execute(cities=["深圳市"], limit=5)

    assert raw["status"] == "success" and 0 < len(raw["data"]) <= 5
    assert raw["metadata"]["directory_total"] >= 400
    if len(raw["data"]) < raw["metadata"]["station_count"]:
        assert "按 limit 返回前" in raw["summary"]
    _assert_chain("monitoring_station_catalog", raw, tmp_path, "success")


@pytest.mark.asyncio
async def test_monitoring_catalog_zero_rows_echoes_request(tmp_path):
    tool = MonitoringStationCatalogTool()
    raw = await tool.execute(stations=["不存在站xyz"], station_types=["国控站"])

    _assert_chain("monitoring_station_catalog", raw, tmp_path, "empty")
    assert raw["data"] == []
    assert "匹配 0 条" in raw["summary"] and "不存在站xyz" in raw["summary"]
    assert "国控站" in raw["summary"] and "国控" in raw["summary"]  # 非法类型词给出合法值
    assert "重试" not in raw["summary"]  # 不怂恿等价改写
    assert raw["metadata"]["available_cities"]


@pytest.mark.asyncio
async def test_monitoring_catalog_empty_source_is_failed_not_zero_rows(tmp_path):
    """审计 P-A2-1：快照文件缺失/为空被吞成空映射时，筛选未执行 → failed。"""
    from app.tools.guangdong.monitoring_station_catalog.provider import MonitoringStationCatalogProvider

    provider = MonitoringStationCatalogProvider()
    provider._records = []
    provider._source_empty = True
    tool = MonitoringStationCatalogTool(provider=provider)
    raw = await tool.execute(cities=["深圳市"])

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "筛选未执行" in raw["summary"]
    _assert_chain("monitoring_station_catalog", raw, tmp_path, "failed")


# ---------------------------------------------------------------- component_station_catalog

@pytest.mark.asyncio
async def test_component_catalog_success_and_unresolved(tmp_path):
    tool = ComponentStationCatalogTool()
    raw = await tool.execute(cities=["深圳市"])

    assert raw["status"] == "success" and raw["data"]
    assert raw["metadata"]["directory_total"] == 38
    # 部分未命中随结果说明
    raw = await tool.execute(stations=["鹤山花果山", "不存在站xyz"])
    assert raw["status"] == "success"
    assert raw["metadata"].get("unresolved") == ["不存在站xyz"]
    assert "不存在站xyz" in raw["summary"]
    _assert_chain("component_station_catalog", raw, tmp_path, "success")


@pytest.mark.asyncio
async def test_component_catalog_zero_rows_echoes_request_and_ignores_bad_types(tmp_path):
    tool = ComponentStationCatalogTool()
    raw = await tool.execute(stations=["不存在站xyz"], component_types=["胡话"])

    _assert_chain("component_station_catalog", raw, tmp_path, "empty")
    assert "匹配 0 条" in raw["summary"] and "不存在站xyz" in raw["summary"]
    assert "胡话" in raw["summary"] and "无法识别" in raw["summary"]
    assert "清单外站点没有组分数据" in raw["summary"]


@pytest.mark.asyncio
async def test_component_catalog_uppercase_code_matches(tmp_path):
    """审计 P-A3-3：清单编码均为小写 b 结尾，大写输入归一后应命中。"""
    tool = ComponentStationCatalogTool()
    lowered = await tool.execute(station_codes=["1011b"])
    assert lowered["status"] == "success" and lowered["data"]

    upper = await tool.execute(station_codes=["1011B"])
    assert upper["status"] == "success" and upper["data"]

# guangdong_station_catalog（运维台账，需 DSN）：零行 empty + 可用城市与相近候选
# 的行为由 tests/test_guangdong_station_catalog.py 的 lookup 用例覆盖
# （test_catalog_tool_lookup_empty_gives_city_hint 等），不再重复 fake。

"""结构化数据图表工具守卫：固定模板、授权数据输入与会话资源登记。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.tools import resource_declarations
from app.tools.visualization.create_data_chart.tool import CreateDataChartTool
from app.tools.visualization.echarts_visual import build_echarts_visuals


@pytest.fixture
def chart_registry(monkeypatch, tmp_path):
    monkeypatch.setattr(resource_declarations, "get_data_registry", lambda: tmp_path)
    return tmp_path


@pytest.mark.asyncio
async def test_line_chart_from_inline_data_registers_a_session_resource(chart_registry):
    tool = CreateDataChartTool()
    result = await tool.execute(
        chart_type="line",
        title="广州市 2026 年 PM2.5 月均浓度",
        categories=["2026-01", "2026-02", "2026-03"],
        series=[{"name": "PM2.5", "values": [35, None, "28.5"]}],
        unit="μg/m³",
    )
    assert result["success"] is True, result["summary"]
    (visual,) = result["visuals"]
    assert visual["type"] == "line"
    assert visual["meta"] == {"generator": "create_data_chart", "schema_version": "echarts_standard"}
    option = visual["data"]
    assert option["xAxis"]["data"] == ["2026-01", "2026-02", "2026-03"]
    # 缺数保留为 null，不补 0；数值字符串被规范化。
    assert option["series"][0]["data"] == [35.0, None, 28.5]
    assert option["yAxis"]["name"] == "μg/m³"
    assert result["data"]["series"][0]["missing"] == 1
    assert result["llm_resume"]["tool_hint"]

    (resource,) = result["resources"]
    assert resource["kind"] == "visual"
    assert resource["renderer"] == "chart"
    assert resource["metadata"]["interactive"] is True
    spec_path = Path(resource["locator"]["path"])
    assert spec_path.is_file() and spec_path.parent == (chart_registry / "charts").resolve()
    saved = json.loads(spec_path.read_text(encoding="utf-8"))
    assert saved["data"]["series"][0]["data"] == [35.0, None, 28.5]


@pytest.mark.asyncio
async def test_stacked_bar_and_pie_templates(chart_registry):
    tool = CreateDataChartTool()
    stacked = await tool.execute(
        chart_type="stacked_bar", title="工单构成", categories=["广州市"],
        series=[{"name": "故障单", "values": [3]}, {"name": "例行单", "values": [7]}],
    )
    assert all(item["stack"] == "total" for item in stacked["visuals"][0]["data"]["series"])

    pie = await tool.execute(
        chart_type="pie", title="告警类型占比", categories=["断数", "超标"],
        series=[{"name": "告警", "values": [6, None]}], unit="条",
    )
    assert pie["success"] is True
    # 缺数分类不进入占比计算。
    assert pie["visuals"][0]["data"]["series"][0]["data"] == [{"name": "断数", "value": 6.0}]


@pytest.mark.asyncio
async def test_chart_from_authorized_session_file(chart_registry):
    records = [
        {"WorkOrder.cityName": "广州市", "WorkOrder.finishRate": 91.5},
        {"WorkOrder.cityName": "深圳市", "WorkOrder.finishRate": 88.0},
    ]
    context = SimpleNamespace(get_data_payload=lambda path: records)
    tool = CreateDataChartTool()
    result = await tool.execute(
        context=context, chart_type="bar", title="故障工单完成率",
        file_path="backend/backend_data_registry/sessions/demo/data/metrics.json",
        category_field="WorkOrder.cityName", value_fields=["WorkOrder.finishRate"],
        series_names={"WorkOrder.finishRate": "完成率"}, unit="%",
    )
    assert result["success"] is True, result["summary"]
    option = result["visuals"][0]["data"]
    assert option["xAxis"]["data"] == ["广州市", "深圳市"]
    assert option["series"] == [{"name": "完成率", "type": "bar", "data": [91.5, 88.0]}]
    assert result["metadata"]["source_file_path"].endswith("metrics.json")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"chart_type": "line", "title": "x"}, "须提供数据"),
        ({"chart_type": "line", "title": "x", "categories": ["a"]}, "categories 与 series"),
        ({"chart_type": "line", "title": "x", "categories": ["a", "b"], "series": [{"name": "s", "values": [1]}]}, "不一致"),
        ({"chart_type": "map", "title": "x", "categories": ["a"], "series": [{"name": "s", "values": [1]}]}, "create_business_chart"),
        ({"chart_type": "pie", "title": "x", "categories": ["a"], "series": [{"name": "s", "values": [1]}, {"name": "t", "values": [2]}]}, "一组数值"),
        ({"chart_type": "line", "title": "x", "categories": ["a"], "series": [{"name": "s", "values": ["abc"]}]}, "非数值"),
        ({"chart_type": "line", "title": "x", "file_path": "backend/x.json"}, "category_field"),
    ],
)
async def test_invalid_chart_requests_fail_with_actionable_errors(chart_registry, kwargs, expected):
    result = await CreateDataChartTool().execute(**kwargs)
    assert result["success"] is False
    assert result["visuals"] == []
    assert expected in result["summary"], result["summary"]


@pytest.mark.asyncio
async def test_unknown_session_file_is_not_reported_as_missing_business_data(chart_registry):
    def denied(path):
        raise KeyError(path)

    context = SimpleNamespace(get_data_payload=denied)
    result = await CreateDataChartTool().execute(
        context=context, chart_type="bar", title="x",
        file_path="backend/backend_data_registry/sessions/other/data/metrics.json",
        category_field="city", value_fields=["value"],
    )
    assert result["success"] is False
    assert "不在当前会话已授权的数据文件中" in result["summary"]


def test_shared_echarts_visual_builder_keeps_the_existing_contract():
    visuals = build_echarts_visuals(
        [{"title": {"text": "demo"}, "series": [{"type": "line", "data": [1, 2]}], "xAxis": {}, "yAxis": {}}],
        generator="execute_python",
    )
    (visual,) = visuals
    assert visual["meta"] == {"generator": "execute_python", "schema_version": "echarts_standard"}
    assert visual["type"] == "line" and visual["title"] == "demo"
    assert visual["id"].startswith("echarts_")

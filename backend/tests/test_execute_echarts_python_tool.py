import json
import os
from types import SimpleNamespace

import pytest

from app.agent.resources.contracts import ResourceDeclaration
from app.agent.prompts.tool_registry import get_tools_by_mode
from app.tools import create_global_tool_registry
from app.tools.utility.execute_python_tool import ExecuteEChartsPythonTool, ExecutePythonTool
from app.tools.visualization.echarts_visual import build_echarts_visuals


def test_execute_python_discovers_session_path_used_by_open():
    tool = ExecutePythonTool()
    path = "/data/registry/sessions/agent_session_demo/data/result.json"

    assert tool._find_data_file_accesses(
        f'fp = "{path}"\nwith open(fp, "r", encoding="utf-8") as stream:\n    stream.read()'
    ) == [path]


@pytest.mark.skipif(os.name == "nt", reason="bubblewrap 是 Linux 沙箱，Windows 无此引擎")
@pytest.mark.asyncio
async def test_execute_python_can_open_authorized_session_path_in_bubblewrap(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    source = data_dir / "result.json"
    source.write_text('{"value": 42}', encoding="utf-8")
    context = SimpleNamespace(
        available_file_paths=[],
        data_manager=SimpleNamespace(
            memory=SimpleNamespace(
                session=SimpleNamespace(data_dir=data_dir),
            ),
        ),
    )

    result = await ExecutePythonTool().execute(
        context=context,
        code=(
            f'fp = "{source}"\n'
            'with open(fp, "r", encoding="utf-8") as stream:\n'
            '    print(stream.read())'
        ),
        timeout=10,
    )

    assert result["success"] is True
    assert '"value": 42' in result["data"]["output"]


@pytest.mark.asyncio
async def test_execute_echarts_python_converts_multiple_json_lines_to_visuals():
    tool = ExecuteEChartsPythonTool()
    code = f"""
import json

options = [
    {{
        "title": {{"text": "Chart A"}},
        "xAxis": {{"type": "category", "data": ["a", "b"]}},
        "yAxis": {{"type": "value"}},
        "series": [{{"type": "bar", "data": [1, 2]}}],
    }},
    {{
        "title": {{"text": "Chart B"}},
        "xAxis": {{"type": "category", "data": ["a", "b"]}},
        "yAxis": {{"type": "value"}},
        "series": [{{"type": "line", "data": [2, 3]}}],
    }},
]

for option in options:
    print(json.dumps(option, ensure_ascii=False))
"""

    result = await tool.execute(code=code, timeout=10)

    assert result["success"] is True
    assert [visual["title"] for visual in result["visuals"]] == ["Chart A", "Chart B"]
    assert [visual["type"] for visual in result["visuals"]] == ["bar", "line"]
    assert all(visual["meta"]["generator"] == "execute_echarts_python" for visual in result["visuals"])
    resources = [ResourceDeclaration.model_validate(item) for item in result["resources"]]
    assert [resource.resource_key for resource in resources] == ["chart-spec", "chart-spec"]
    assert all(resource.renderer.value == "chart" for resource in resources)


@pytest.mark.asyncio
async def test_execute_echarts_python_uses_catalog_spec_without_legacy_image_url():
    tool = ExecuteEChartsPythonTool()
    code = """
import json
option = {
    "title": {"text": "关系图"},
    "series": [{"type": "graph", "data": [{"name": "A"}], "links": []}],
}
print(json.dumps(option, ensure_ascii=False))
"""

    result = await tool.execute(code=code, timeout=10)

    assert result["success"] is True
    visual = result["visuals"][0]
    assert visual["type"] == "graph"
    assert visual["data"]["series"][0]["type"] == "graph"
    assert "image_url" not in visual
    assert "/api/image/" not in result["summary"]
    resource = ResourceDeclaration.model_validate(result["resources"][0])
    assert resource.resource_key == "chart-spec"
    assert resource.kind.value == "visual"
    assert resource.renderer.value == "chart"


@pytest.mark.asyncio
async def test_execute_echarts_python_fails_when_no_echarts_option_is_printed():
    tool = ExecuteEChartsPythonTool()

    result = await tool.execute(code='print("not a chart")', timeout=10)

    assert result["success"] is False
    assert result["status"] == "failed"
    assert result["visuals"] == []
    assert "未解析到有效的 ECharts option" in result["summary"]


@pytest.mark.asyncio
async def test_execute_echarts_python_hoists_timeline_base_option():
    tool = ExecuteEChartsPythonTool()
    code = """
import json
frames = [
    {"series": [{"type": "scatter", "coordinateSystem": "geo", "data": [[113.8, 34.0, 80]]}]},
    {"series": [{"type": "scatter", "coordinateSystem": "geo", "data": [[114.0, 33.8, 20]]}]},
]
option = {
    "baseOption": {
        "title": {"text": "许昌市乡镇站 PM2.5 5分钟动态分布"},
        "timeline": {"autoPlay": True, "data": ["17:15", "17:20"]},
        "geo": {"map": "demo_map"},
        "series": frames[0]["series"],
    },
    "options": frames,
    "title": {"text": "FROM_ROOT"},
    "backgroundColor": "black",
}
print(json.dumps(option, ensure_ascii=False))
"""

    result = await tool.execute(code=code, timeout=10)

    assert result["success"] is True
    assert len(result["visuals"]) == 1
    visual = result["visuals"][0]
    assert visual["title"] == "许昌市乡镇站 PM2.5 5分钟动态分布"
    assert visual["type"] == "scatter"
    data = visual["data"]
    assert "baseOption" not in data
    assert data["timeline"]["autoPlay"] is True
    assert data["geo"] == {"map": "demo_map"}
    assert data["backgroundColor"] == "black"
    assert data["series"][0]["data"] == [[113.8, 34.0, 80]]
    assert [frame["series"][0]["data"] for frame in data["options"]] == [[[113.8, 34.0, 80]], [[114.0, 33.8, 20]]]
    assert ResourceDeclaration.model_validate(result["resources"][0]).resource_key == "chart-spec"


@pytest.mark.asyncio
async def test_execute_echarts_python_timeline_without_base_series_uses_first_frame():
    tool = ExecuteEChartsPythonTool()
    code = """
import json
option = {
    "baseOption": {
        "timeline": {"data": ["a", "b"]},
        "xAxis": {"type": "category", "data": ["x", "y"]},
        "yAxis": {},
    },
    "options": [
        {"series": [{"type": "bar", "data": [1, 2]}]},
        {"series": [{"type": "bar", "data": [3, 4]}]},
    ],
}
print(json.dumps(option, ensure_ascii=False))
"""

    result = await tool.execute(code=code, timeout=10)

    assert result["success"] is True
    visual = result["visuals"][0]
    assert visual["type"] == "bar"
    assert visual["data"]["series"] == [{"type": "bar", "data": [1, 2]}]
    assert [frame["series"][0]["data"] for frame in visual["data"]["options"]] == [[1, 2], [3, 4]]


def test_analysis_mode_exposes_general_and_echarts_python_tools():
    """独立 chart 模式已下线（87f7e45c）；图表能力留在 analysis/expert 等模式。"""
    analysis_tools = get_tools_by_mode("expert")

    assert "execute_python" in analysis_tools
    assert "execute_echarts_python" in analysis_tools


def test_global_registry_registers_execute_echarts_python_with_dedicated_schema():
    registry = create_global_tool_registry()
    tool = registry.get_tool("execute_echarts_python")

    assert tool is not None
    schema = tool.get_function_schema()
    assert schema["name"] == "execute_echarts_python"
    assert "ECharts" in schema["description"]
    assert set(schema["parameters"]["required"]) == {"code"}


@pytest.mark.asyncio
async def test_execute_python_does_not_convert_echarts_stdout_to_visuals():
    tool = ExecutePythonTool()
    code = """
import json
option = {
    "title": {"text": "Should Not Render"},
    "xAxis": {"type": "category", "data": ["a", "b"]},
    "yAxis": {"type": "value"},
    "series": [{"type": "bar", "data": [1, 2]}],
}
print(json.dumps(option, ensure_ascii=False))
"""

    result = await tool.execute(code=code, timeout=10)

    assert result["success"] is True
    assert result.get("visuals", []) == []


def test_execute_python_schema_does_not_advertise_echarts_visuals():
    schema = ExecutePythonTool().get_function_schema()
    description = schema["description"]

    # 通用 execute_python 不再返回 visuals 通道（图表走发布文件 + [[chart:...]] 标记）；
    # 描述中提及 ECharts 仅用于“禁止重绘”的红线说明，属预期文案。
    assert "返回visuals" not in description
    assert "visuals" not in str(schema.get("parameters", {}))
    assert "[[chart:" in description


def test_shared_echarts_visual_builder_keeps_the_existing_contract():
    visuals = build_echarts_visuals(
        [{"title": {"text": "demo"}, "series": [{"type": "line", "data": [1, 2]}], "xAxis": {}, "yAxis": {}}],
        generator="execute_python",
    )
    (visual,) = visuals
    assert visual["meta"] == {"generator": "execute_python", "schema_version": "echarts_standard"}
    assert visual["type"] == "line" and visual["title"] == "demo"
    assert visual["id"].startswith("echarts_")

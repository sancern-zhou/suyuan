from app.tools.utility.execute_python_tool import ExecuteEChartsPythonTool


def test_execute_echarts_python_schema_owns_data_access_contract():
    schema = ExecuteEChartsPythonTool().get_function_schema()
    contract = " ".join(
        [
            schema["description"],
            schema["parameters"]["properties"]["code"]["description"],
        ]
    )

    assert "backend/app/tools/utility/execute_echarts_python_manual.md" in contract
    assert "read_file" in contract
    assert "load_data(file_path)" in contract
    assert "read_data_registry" not in contract
    assert "data_id" not in contract
    assert "stdout" in contract
    assert "series" in contract
    assert "legend" in contract
    assert "横坐标刻度下方" in contract
    assert "yAxis.name" in contract
    assert "图表左侧" in contract
    assert "xAxis.name" in contract
    assert "横轴右侧" in contract
    assert "chart-spec" in contract
    assert "Web 与 App 共用交互图表" in contract
    assert "不在正文输出配置 JSON、HTML 或拼接图片 URL" in contract
    assert "需要正文或 Word/QMD 报告静态图时，通用图通过 execute_python 绘制" in contract
    assert "chart-image" not in contract
    assert "PNG" not in contract
    assert "file_path" in contract


def test_execute_echarts_python_schema_requires_standard_environment_palette():
    schema = ExecuteEChartsPythonTool().get_function_schema()
    contract = " ".join(
        [
            schema["description"],
            schema["parameters"]["properties"]["code"]["description"],
        ]
    )

    assert "get_six_level_scale" in contract
    assert "level_color" in contract
    assert "HJ 633-2026" in contract
    assert "禁止自拟" in contract


def test_echarts_sandbox_injects_standard_environment_palette_helpers():
    from app.tools.utility.execute_python_tool import ExecutePythonTool

    tool = ExecuteEChartsPythonTool()
    injected = tool._inject_environment_palette_support("print('option')")

    assert "from app.utils.environment_charts import" in injected
    for name in ("AQI_COLORS", "AQI_LABELS", "MISSING_COLOR", "aqi_color",
                 "level_index", "level_color", "get_six_level_scale"):
        assert name in injected
    # 已注入过（含 matplotlib 分支先注入同名 helper）时不重复注入
    assert tool._inject_environment_palette_support(injected) == injected
    # 基础 execute_python 无 matplotlib import 时不注入（配色走 matplotlib 分支）
    assert ExecutePythonTool()._inject_environment_palette_support("print(1)") == "print(1)"


def test_echarts_visuals_receive_the_preferred_browser_font_stack():
    from app.tools.utility.execute_python_tool import ExecuteEChartsPythonTool
    from app.utils.font_utils import BROWSER_CHART_FONT_FAMILY

    visuals = ExecuteEChartsPythonTool()._build_echarts_visuals(
        [{"textStyle": {"fontFamily": "Arial", "color": "#333"}, "series": [{"type": "bar", "data": [1]}]}],
        generator="execute_echarts_python",
    )

    assert visuals[0]["data"]["textStyle"] == {
        "fontFamily": BROWSER_CHART_FONT_FAMILY,
        "color": "#333",
    }

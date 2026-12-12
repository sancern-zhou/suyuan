from pathlib import Path

import pytest

from app.agent.tool_adapter import _query_mode_execute_python_schema
from app.tools.utility.execute_python_tool import ExecutePythonTool

BACKEND_ROOT = Path(__file__).resolve().parents[2]
CHART_MANUAL = BACKEND_ROOT / "app" / "tools" / "utility" / "execute_python_chart_manual.md"

# 绘图细则去重后手册是唯一文档来源：execute_python 沙箱为绘图注入的 helper
# 必须都在手册里有名字（注入处见 execute_python_tool.py 的 save_support_code）。
# 新增 helper 先写手册；这条测试红说明有人删了手册条目或漏了文档。
INJECTED_CHART_HELPERS = (
    "save_chart",
    "REPORT_THEME",
    "SERIES_COLORS",
    "theme_color",
    "apply_report_style",
    "aqi_color",
    "pollutant_color",
    "get_pollutant_scale",
    "get_six_level_scale",
    "level_color",
    "text_color_for",
    "MISSING_COLOR",
    "get_environment_limit",
    "add_standard_limit",
    "legend_below",
)


def _code_description(schema=None) -> str:
    schema = schema or ExecutePythonTool().get_function_schema()
    return schema["parameters"]["properties"]["code"]["description"]


def test_schema_requires_registered_paths_for_cross_tool_data():
    schema = ExecutePythonTool().get_function_schema()
    description = schema["description"]
    code_description = schema["parameters"]["properties"]["code"]["description"]

    assert "跨调用或交给其他工具" in description
    # 3cb2514d 描述去重后措辞变化，断言跟到当前文案（意图不变：跨工具只传注册路径）
    assert "只能传递 save_data/artifact_path 返回的路径" in description
    assert "每次调用是独立环境" in description
    assert "自行写入、拼接或猜测" in description
    assert "必须使用 path = save_data" in code_description
    assert "不能传递其他文件写入方式产生的中间路径" in code_description
    assert "artifact_path(filename)" in description
    assert "artifact_path(filename)" in code_description
    assert "error_code" in description
    assert "data.data_file_paths" in description
    assert "success=false" in description


def test_code_description_keeps_only_reading_pointer_and_redlines():
    """绘图细则不内联在 code 参数里：手册是唯一来源。

    2026-12-09 审计：全库 1151 次 execute_python 调用中绘图类仅 10%，而绘图
    调用前 86% 已读 chart 手册——内联细则对九成调用是无关注入。参数里只留
    阅读指针、落盘方式与硬红线，防止细则回流。
    """
    code_description = _code_description()

    assert len(code_description) <= 600
    assert "execute_python_chart_manual.md" in code_description
    assert "save_chart(fig, filename)" in code_description
    assert "禁止凭记忆硬编码数值" in code_description
    for manual_only_rule in ("SimHei", "figsize", "seaborn", "风向箭头", "dpi=240"):
        assert manual_only_rule not in code_description, manual_only_rule


def test_query_mode_strips_only_the_manual_sentence():
    """手册句必须独占一句：问数模式剥掉它之后，落盘方式、红线与 IO 契约仍在。"""
    adapted = _query_mode_execute_python_schema(ExecutePythonTool().get_function_schema())
    code_description = _code_description(adapted)

    assert ".md" not in code_description
    assert "read_file" not in code_description
    assert "手册" not in code_description
    assert "save_chart(fig, filename)" in code_description
    assert "禁止凭记忆硬编码数值" in code_description
    assert "必须使用 path = save_data" in code_description
    assert "artifact_path(filename)" in code_description


def test_chart_manual_documents_every_injected_helper():
    manual = CHART_MANUAL.read_text(encoding="utf-8")

    missing = [name for name in INJECTED_CHART_HELPERS if name not in manual]

    assert not missing, f"chart 手册缺少这些注入 helper 的说明：{missing}"


def test_artifact_path_helper_rejects_absolute_paths():
    tool = ExecutePythonTool()
    code = tool._inject_artifact_path_helper("print(artifact_path('/tmp/report.xlsx'))")

    assert "def artifact_path" in code
    assert "raw.is_absolute()" in code


def test_document_literal_is_detected_as_unpublished_artifact_intent():
    tool = ExecutePythonTool()

    assert tool._code_intends_deliverable_file(
        "output = '/tmp/report.xlsx'\nwb.save(output)"
    ) is True
    assert tool._code_intends_deliverable_file(
        "data = pandas.read_excel('/tmp/input.xlsx')"
    ) is False
    assert tool._code_intends_deliverable_file("print('calculation complete')") is False


@pytest.mark.asyncio
async def test_artifact_path_file_is_collected_and_persisted(tmp_path):
    tool = ExecutePythonTool()
    tool.PERMANENT_DIR = str(tmp_path / "published")
    Path(tool.PERMANENT_DIR).mkdir()

    result = await tool.execute(
        code=(
            "output_path = artifact_path('daily-report.xlsx')\n"
            "with open(output_path, 'wb') as stream:\n"
            "    stream.write(b'xlsx')\n"
        )
    )

    assert result["success"] is True
    assert result["data"]["file_name"] == "daily-report.xlsx"
    assert Path(result["file_path"]).is_file()
    assert result["resources"]


def test_schema_routes_air_quality_index_to_manual_and_fixed_helper():
    schema = ExecutePythonTool().get_function_schema()
    description = schema["description"]
    code_description = schema["parameters"]["properties"]["code"]["description"]

    assert "execute_python_air_quality_index_manual.md" in description
    assert "calculate_air_quality_index" in description
    assert "禁止手写修约、权重或综合指数逻辑" in description
    assert "calculate_air_quality_index" in code_description
    assert "小数位少于修约要求会直接报错" in code_description
    assert "execute_python_air_quality_index_manual.md" in code_description

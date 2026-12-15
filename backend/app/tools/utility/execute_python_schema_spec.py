import pytest

from pathlib import Path

from app.agent.prompts.expert_prompt import (
    build_expert_analysis_prompt,
    build_expert_meteorology_prompt,
)
from app.agent.prompts.query_prompt import build_query_prompt
from app.agent.prompts.report_prompt import build_report_prompt
from app.tools.utility.execute_python_tool import ExecutePythonTool, ExecuteEChartsPythonTool
from app.tools.visualization.create_business_chart.tool import CreateBusinessChartTool

_CHART_MANUAL = Path(__file__).with_name("execute_python_chart_manual.md")


def test_execute_python_schema_describes_general_capability_and_bash_boundary():
    schema = ExecutePythonTool().get_function_schema()
    description = schema["description"]

    assert "通用 Python 代码执行工具" in description
    assert "复杂逻辑、结构化数据处理、数值计算、调用 Python 库、文件读写或文件生成" in description
    assert "无网络 Bubblewrap 沙箱" in description
    assert "查看文件、搜索文本、检查进程或调用现成 CLI" in description
    assert "优先使用 bash" in description
    assert "不限制于数据分析、Excel或可视化" in description
    assert "backend/app/tools/utility/ 下的 execute_python_data_manual.md" in description
    assert "execute_python_chart_manual.md" in description
    assert "execute_python_report_manual.md" in description
    assert "配备 read_file 的模式" in description
    assert "未配备 read_file 的模式依据下文要点直接编写脚本" in description
    assert "首次执行某类任务前必须先用 read_file 阅读对应手册" in description
    assert "不得凭记忆套用规范或限值" in description


def test_query_mode_execute_python_schema_strips_manual_references():
    from app.agent.tool_adapter import _query_mode_execute_python_schema

    base = ExecutePythonTool().get_function_schema()
    adapted = _query_mode_execute_python_schema(base)

    assert ".md" not in adapted["description"]
    assert "read_file" not in adapted["description"]
    assert "手册" not in adapted["description"]
    assert "load_data(file_path)" in adapted["description"]
    code_description = adapted["parameters"]["properties"]["code"]["description"]
    assert ".md" not in code_description
    # 强制读手册的要求只针对配备 read_file 的模式；无 read_file 的问数工作流被整体剥离，
    # 但"禁止硬编码限值"这条不依赖手册的禁令必须保留。
    assert "首次执行某类任务前必须先用 read_file 阅读对应手册" in base["description"]
    assert "标准限值线禁止凭记忆硬编码数值" in adapted["parameters"]["properties"]["code"]["description"]
    # 原始 schema 不被就地修改，其他模式不受影响
    assert "execute_python_data_manual.md" in base["description"]
    assert "配备 read_file 的模式" in base["description"]


def test_station_mode_tool_schemas_apply_query_adaptation():
    from app.agent.tool_adapter import get_tool_schemas

    schemas = get_tool_schemas(
        mode="query_monitoring_station",
        allowed_tool_names=["execute_python"],
    )
    assert len(schemas) == 1 and schemas[0]["name"] == "execute_python"
    assert ".md" not in schemas[0]["description"]
    assert "read_file" not in schemas[0]["description"]


def test_query_mode_sql_schemas_hide_describe_table():
    from app.agent.tool_adapter import _query_mode_sql_query_schema, get_tool_schemas
    from app.tools.query.execute_postgres_sql_query.tool import ExecutePostgresSQLQueryTool

    base = ExecutePostgresSQLQueryTool().get_function_schema()
    adapted = _query_mode_sql_query_schema(base)
    assert "describe_table" not in adapted["parameters"]["properties"]
    assert "describe_table" not in adapted["description"]
    assert "sql" in adapted["parameters"]["properties"]
    # 原始 schema 不被就地修改
    assert "describe_table" in base["parameters"]["properties"]

    schemas = get_tool_schemas(
        mode="query_monitoring_station",
        allowed_tool_names=["execute_postgres_sql_query"],
    )
    assert len(schemas) == 1
    assert "describe_table" not in schemas[0]["parameters"]["properties"]
    assert "describe_table" not in schemas[0]["description"]


def test_python_is_primary_report_plotting_tool_with_shared_style():
    schema = ExecutePythonTool().get_function_schema()
    description = schema["description"]
    # 绘图风格细节已收敛到 chart 手册（描述声明"绘图规范细节以手册为准"），
    # 描述只保留模式路由契约
    assert "其他通用图：专家/报告模式优先使用 execute_python" in description
    assert "首次绘图前必须先读 execute_python_chart_manual.md" in description
    assert "绘图规范细节以手册为准" in description
    assert "问数模式绘图优先使用 execute_echarts_python" in description
    assert "已支持的专用业务图型在所有模式必须使用 create_business_chart" in description
    # 共享样式契约仍由手册承载
    manual = _CHART_MANUAL.read_text(encoding="utf-8")
    assert "apply_report_style" in manual
    assert "dpi=240" in manual
    assert "5.8 英寸" in manual


def test_environment_constraints_use_existing_tool_description():
    description = ExecutePythonTool().get_function_schema()["parameters"]["properties"]["code"]["description"]
    # 不依赖手册的禁令与存取契约保留在描述里
    assert "标准限值线禁止凭记忆硬编码数值" in description
    assert "get_environment_limit/add_standard_limit" in description
    assert "标注标准版本、适用阶段、区类、平均时间和单位" in description
    assert "首次绘图前必须先用 read_file 阅读 backend/app/tools/utility/execute_python_chart_manual.md" in description
    # 配色/图例等规范细节由手册承载
    manual = _CHART_MANUAL.read_text(encoding="utf-8")
    for helper in ("aqi_color", "pollutant_color", "get_pollutant_scale",
                   "get_environment_limit", "add_standard_limit", "legend_below"):
        assert helper in manual


@pytest.mark.parametrize("tool_class", [ExecutePythonTool, ExecuteEChartsPythonTool, CreateBusinessChartTool])
def test_business_chart_requirement_precedes_mode_defaults_in_tool_descriptions(tool_class):
    tool = tool_class()
    for description in (tool.description, tool.get_function_schema()["description"]):
        normalized = description.replace("`", "")
        assert "必须使用 create_business_chart" in normalized
        assert "禁止用 Python/ECharts 重绘替代" in normalized
        assert "优先于模式默认工具" in normalized


@pytest.mark.parametrize(
    "builder",
    [build_query_prompt, build_report_prompt, build_expert_meteorology_prompt, build_expert_analysis_prompt],
)
def test_business_chart_requirement_is_in_existing_mode_prompts(builder):
    prompt = builder(["execute_python", "execute_echarts_python", "create_business_chart"])
    # 通用 expert 提示词已不含图表工具指引；携带该契约的是 query/report 与
    # expert 变体（气象/常规分析）。query/report 用"必须使用…禁止重绘"，
    # expert 变体用"统一使用…其他静态分析图"。
    assert "使用 `create_business_chart`" in prompt
    assert (
        "禁止用 Python/ECharts 重绘替代" in prompt
        or "其他静态分析图使用 `execute_python`" in prompt
    )

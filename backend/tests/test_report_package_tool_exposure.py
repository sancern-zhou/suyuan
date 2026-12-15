from app.agent.prompts.tool_registry import get_tool_order, get_tools_by_mode
from app.tools import create_global_tool_registry
from app.tools.report.report_package.tool import CreateReportPackageTool


def test_report_maintenance_tools_are_registered_globally():
    registry = create_global_tool_registry()

    assert "render_report_package" in registry.list_tools()
    assert "validate_report_package" in registry.list_tools()


def test_report_maintenance_tools_stay_out_of_assistant_mode():
    """报告产物由 expert/report 模式生成；assistant 只做协调委派，
    create/render/validate_report_package 都不进助手白名单。"""
    assistant_tools = get_tools_by_mode("assistant")
    assistant_order = get_tool_order("assistant")

    assert "create_report_package" not in assistant_tools
    assert "render_report_package" not in assistant_tools
    assert "validate_report_package" not in assistant_tools
    assert "render_report_package" not in assistant_order
    assert "validate_report_package" not in assistant_order


def test_report_mode_exposes_create_report_package_only():
    report_tools = get_tools_by_mode("report")

    assert "create_report_package" in report_tools
    assert "render_report_package" not in report_tools
    assert "validate_report_package" not in report_tools


def test_project_mode_cannot_expose_report_maintenance_tools(monkeypatch):
    monkeypatch.setattr(
        "app.agent.prompts.tool_registry._get_project_tool_names_by_mode",
        lambda mode: [
            "create_report_package",
            "render_report_package",
            "validate_report_package",
        ],
    )

    tools = get_tools_by_mode("project_report")

    assert list(tools) == ["create_report_package"]


def test_create_report_package_schema_points_to_real_reference_path():
    schema = CreateReportPackageTool().get_function_schema()
    description = schema["description"]

    assert "backend/app/tools/report/report_package/references/index.md" in description
    assets = schema["parameters"]["properties"]["assets"]["description"]
    assert "chart-image" in assets
    assert "file_path" in assets

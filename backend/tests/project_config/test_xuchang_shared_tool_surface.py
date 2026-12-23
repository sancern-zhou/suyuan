"""共享工具面同步后的许昌验收（tool-review-20261215）。

main `be1add44` 把共享工具参数与待办更名（todo_read/todo_write、grep context_lines、
委派 context_str）。项目分支合并后核对：授权模式各出现一次、专业模式不可见、
参数契约用新名、旧白名单别名仍归一、项目级禁用配置仍生效、插件关闭后工具不可调用。
"""

from pathlib import Path

from app.agent.plugins.runtime import resolve_host_plugins
from app.agent.prompts.tool_registry import get_tool_order
from app.project_config.loader import load_project_context
from app.tools.agent_tools.call_sub_agent import CallSubAgentTool
from app.tools.task_management.task_tools import _TODO_ALLOWED_MODES
from app.tools.utility.grep_tool import GrepTool

REPO_ROOT = Path(__file__).resolve().parents[3]

TODO_AUTHORIZED_MODES = (
    "assistant",
    "deliberation_meteorology",
    "deliberation_monitoring",
    "deliberation_chemistry",
    "deliberation_reviewer",
)


def test_todo_authorized_modes_expose_each_todo_tool_exactly_once(monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "xuchang")
    assert set(TODO_AUTHORIZED_MODES) == set(_TODO_ALLOWED_MODES)
    for mode in TODO_AUTHORIZED_MODES:
        order = get_tool_order(mode)
        assert order.count("todo_read") == 1, (mode, order)
        assert order.count("todo_write") == 1, (mode, order)
        assert "TodoRead" not in order and "TodoWrite" not in order


def test_professional_xuchang_modes_do_not_expose_todo_tools(monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "xuchang")
    modes = set(
        load_project_context("xuchang", repo_root=REPO_ROOT).manifest.backend.agent_mode_tools
    )
    modes -= set(TODO_AUTHORIZED_MODES)
    assert modes, "项目清单必须声明专业模式工具面"
    for mode in modes:
        order = get_tool_order(mode)
        assert "todo_read" not in order and "todo_write" not in order, (mode, order)


def test_grep_and_delegation_contracts_use_renamed_parameters():
    grep_properties = GrepTool().get_function_schema()["parameters"]["properties"]
    assert "context_lines" in grep_properties
    assert "context_lines_before" in grep_properties and "context_lines_after" in grep_properties
    for legacy in ("context", "context_before", "context_after"):
        assert legacy not in grep_properties

    delegation_properties = CallSubAgentTool().get_function_schema()["parameters"]["properties"]
    assert "context_str" in delegation_properties
    assert "context" not in delegation_properties


def test_disabled_tool_config_still_filters_the_surface(monkeypatch):
    """项目级禁用配置仍生效：加入禁用名单的工具从模型工具面移除，旧名同样生效。"""
    from app.agent.prompts import tool_registry
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "xuchang")
    assert "browser" not in get_tool_order("assistant")
    monkeypatch.setattr(
        tool_registry,
        "_get_project_disabled_tool_names",
        lambda: ["web_fetch", "TodoWrite"],
    )
    order = get_tool_order("assistant")
    assert "web_fetch" not in order
    assert "todo_write" not in order


def test_turning_off_a_default_xuchang_pack_removes_its_tools(monkeypatch):
    """关闭能力包后其 resident/deferred 工具从可调用面移除。"""
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "xuchang")
    enabled = resolve_host_plugins("assistant", None, project_id="xuchang")
    assert enabled is not None
    assert "xuchang_cube_metrics" in enabled.enabled.resident_tools
    assert "query_airdata_platform" in enabled.enabled.deferred_tools

    disabled = resolve_host_plugins(
        "assistant", {"air_monitoring": False}, project_id="xuchang"
    )
    assert disabled is not None
    visible = {*disabled.enabled.resident_tools, *disabled.enabled.deferred_tools}
    assert {"xuchang_cube_metrics", "xuchang_station_catalog"} & visible == set()
    assert {
        "query_airdata_platform",
        "airdata_calc_report_summary",
        "execute_crawler_sql_query",
        "execute_bigdata_sql_query",
    } & visible == set()
    # 其他默认能力包不受影响
    assert {"get_weather_data", "create_business_chart", "execute_python"} & visible

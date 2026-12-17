"""共享工具面同步后的江苏验收（tool-review-20261215）。

main `be1add44` 把共享工具参数与待办更名（todo_read/todo_write、grep context_lines、
委派 context_str）。项目分支合并后核对：授权模式各出现一次、专业模式不可见、
参数契约用新名、旧白名单别名仍归一、项目级禁用配置仍生效。
插件启停（关闭后工具移出可调用面）由 test_jiangsu_plugins 的
``test_turning_off_a_default_pack_removes_only_its_tools`` 覆盖，此处不重复。
"""

from pathlib import Path

from app.agent.prompts.tool_registry import get_tool_order
from app.project_config.loader import load_project_context
from app.tools.agent_tools.call_sub_agent import CallSubAgentTool
from app.tools.task_management.task_tools import _TODO_ALLOWED_MODES
from app.tools.utility.grep_tool import GrepTool

REPO_ROOT = Path(__file__).resolve().parents[3]

# 会商角色是共享模式（各项目通用），assistant 是项目主入口；两者都是待办授权模式。
TODO_AUTHORIZED_MODES = ("assistant", "deliberation_meteorology",
                         "deliberation_monitoring", "deliberation_chemistry",
                         "deliberation_reviewer")


def test_todo_authorized_modes_expose_each_todo_tool_exactly_once(monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    assert set(TODO_AUTHORIZED_MODES) == set(_TODO_ALLOWED_MODES)
    for mode in TODO_AUTHORIZED_MODES:
        order = get_tool_order(mode)
        assert order.count("todo_read") == 1, (mode, order)
        assert order.count("todo_write") == 1, (mode, order)
        # 旧名不得再出现在模型工具面（共享别名映射只兼容项目声明，不进 order）。
        assert "TodoRead" not in order and "TodoWrite" not in order


def test_professional_jiangsu_modes_do_not_expose_todo_tools(monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    modes = set(load_project_context("jiangsu-ops", repo_root=REPO_ROOT).manifest.backend.agent_mode_tools)
    # social 模式不走共享 get_tool_order（自己的工具面契约，见 test_jiangsu_social_tool_surface）。
    modes -= set(TODO_AUTHORIZED_MODES) | {"social"}
    assert modes, "项目清单必须声明专业模式工具面"
    for mode in modes:
        order = get_tool_order(mode)
        assert "todo_read" not in order and "todo_write" not in order, (mode, order)


def test_no_mode_has_duplicate_tool_entries(monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    modes = set(load_project_context("jiangsu-ops", repo_root=REPO_ROOT).manifest.backend.agent_mode_tools)
    modes |= set(TODO_AUTHORIZED_MODES)
    modes.discard("social")
    for mode in modes:
        order = get_tool_order(mode)
        duplicates = sorted({name for name in order if order.count(name) > 1})
        assert not duplicates, (mode, duplicates)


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
    """项目级禁用配置仍生效：加入禁用名单的工具从模型工具面移除。"""
    from app.agent.prompts import tool_registry
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    monkeypatch.setattr(
        tool_registry, "_get_project_disabled_tool_names",
        lambda: ["web_fetch"],
    )
    assert "web_fetch" not in get_tool_order("assistant")
    # 别名归一后旧名禁用同样生效（旧声明不失效）。
    monkeypatch.setattr(
        tool_registry, "_get_project_disabled_tool_names",
        lambda: ["TodoWrite"],
    )
    assert "todo_write" not in get_tool_order("assistant")


def test_every_mode_exposing_execute_python_also_exposes_read_data(monkeypatch):
    """read_data 与 execute_python 成对补配（2026-12-17）。

    共享 execute_python 描述已把「查看字段、筛选、抽样」路由给 read_data，
    缺配模式会指向不存在的工具。social 不走 get_tool_order（自身工具面契约，
    见 test_jiangsu_social_tool_surface）；assistant 的 execute_python 由
    compute 插件携带，白名单层面无成对约束。
    """
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    modes = set(load_project_context("jiangsu-ops", repo_root=REPO_ROOT).manifest.backend.agent_mode_tools)
    modes -= {"social"}
    for mode in modes:
        order = get_tool_order(mode)
        if "execute_python" in order:
            assert "read_data" in order, (mode, order)

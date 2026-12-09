"""上下文注入分层守门（2026-12-08）。

规范见 backend/docs/context-layering-standard.md。本文件守护两条最易回退的边界：

1. 模式系统提示词不承载工具使用说明——工具选择判据、参数要点、参数名
   （如 output_formats / wait_seconds）应写在工具描述里，否则同一策略两处对齐。
2. 关键路由判据确实存在于工具描述——提示词删掉后，不能两边都没有。

存量豁免：规范「已知待收敛」表中列出的模式/工具（report、expert、query 系列的
工具指引），登记在 KNOWN_PROMPT_TOOL_GUIDANCE 里；收敛一个就删一条。
"""
import json
import re

import pytest

from app.agent.prompts.prompt_builder import build_react_system_prompt
from app.agent.prompts.tool_registry import get_tools_by_mode
from app.agent.tool_adapter import get_tool_schemas

# 参数名：出现即说明在教模型怎么调工具（属工具描述职责）。
# 只收「工具专属且不会作为通用名词出现」的参数名——file_path / session_id 这类
# 同时是路径与交付规范用语（「复用工具返回的 file_path」），归输出规范，不在此列。
_TOOL_PARAM_MARKERS = (
    "output_formats",
    "wait_seconds",
    "run_in_background",
    "result_schema",
    "chart_type",
    "input_files",
    "report_id",
    "max_iterations",
    "design_profile",
    "dependency_policy",
)

# 存量豁免（按规范「已知待收敛」表；收敛后必须从本表删除）
KNOWN_PROMPT_TOOL_GUIDANCE = {
    # 报告模式：排名工具/图表工具/报告包的用法尚未迁到工具描述（存量债）
    "report",
    # 专家与问数系列：工具箱式提示词，含 execute_python / 专用工具指引
    "expert",
    "expert_meteorology",
    "expert_analysis",
    "query",
    "query_monitoring",
    "query_monitoring_city",
    "query_forecast",
    # 演示与画板：技能路线提示词含 create_business_chart / execute_python 指引
    "ppt",
    "board",
    # 运维模式：工具名与取数工具指引
    "ops",
}


def _tool_param_hits(prompt: str) -> list[str]:
    return [m for m in _TOOL_PARAM_MARKERS if m in prompt]


def _available_modes() -> list[str]:
    modes = [
        "assistant", "ppt", "expert", "expert_meteorology", "expert_analysis",
        "query", "query_monitoring", "query_monitoring_city", "query_forecast",
        "report", "office", "board", "ops", "gd_query", "knowledge",
    ]
    available = []
    for mode in modes:
        try:
            build_react_system_prompt(mode)
        except Exception:  # noqa: BLE001 — 部署未注册的项目模式跳过
            continue
        available.append(mode)
    return available


@pytest.mark.parametrize("mode", ["assistant"])
def test_assistant_prompt_carries_no_tool_parameter_guidance(mode):
    """助手模式已完成收敛：提示词不得出现工具参数名与工具使用指导。"""
    prompt = build_react_system_prompt(mode, web_assistant_interactive=True)
    assert _tool_param_hits(prompt) == []
    for leaked in (
        "create_report_package", "python-docx", "validate_office",
        "ask_user_question", "format_list",
    ):
        assert leaked not in prompt, leaked


def test_no_new_mode_leaks_tool_parameters():
    """通用防线：未登记豁免的模式，提示词不得出现工具参数名。"""
    offenders = {
        mode: _tool_param_hits(build_react_system_prompt(mode))
        for mode in _available_modes()
        if mode not in KNOWN_PROMPT_TOOL_GUIDANCE
    }
    offenders = {mode: hits for mode, hits in offenders.items() if hits}
    assert offenders == {}, f"提示词出现工具参数名，应迁到工具描述：{offenders}"


def test_delegation_and_document_routing_live_in_tool_descriptions():
    """提示词删掉路由后，路由判据必须真实存在于工具描述（不允许两边都没有）。"""
    schemas = {
        name: schema
        for name, schema in (
            (s.get("name"), s)
            for s in get_tool_schemas("assistant", list(get_tools_by_mode("assistant")))
        )
    }

    workflow = schemas["run_agent_workflow"]["description"]
    assert "【何时才用】" in workflow
    assert "都不构成 DAG 理由" in workflow

    sub_agent = schemas["call_sub_agent"]["description"]
    assert "只用于重任务" in sub_agent
    assert "不要为此委派" in sub_agent


def test_report_package_and_office_routing_live_in_tool_descriptions():
    """报告交付格式与 Word 收敛纪律由工具描述承载（助手入口经插件装载）。"""
    from app.tools.office.validate_office_tool import ValidateOfficeTool
    from app.tools.report.report_package.tool import CreateReportPackageTool

    report_desc = CreateReportPackageTool().function_schema["description"]
    assert "优先用本工具" in report_desc
    assert "output_formats" in report_desc
    assert "HTML 预览" in report_desc

    office_desc = ValidateOfficeTool().get_function_schema()["description"]
    assert "gate 通过即交付" in office_desc
    assert "create_report_package" in office_desc


def test_known_exemptions_are_still_real():
    """豁免表不能无限膨胀：每条必须对应真实存在的模式，模式删了要同步清理。"""
    available = set(_available_modes())
    stale = {mode for mode in KNOWN_PROMPT_TOOL_GUIDANCE if mode not in available}
    assert stale == set(), f"豁免表含已不存在的模式，请清理：{stale}"


def test_report_prompt_keeps_business_caliber_but_not_tool_call_details(monkeypatch):
    """报告提示词里工具调用细节收敛；广东专属字段口径保留（default 项目无内置字段名）。"""
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "guangdong")
    prompt = build_react_system_prompt("report")

    # 广东专属业务口径：必须保留（工具描述是跨项目共享的，装不下区域字段名）
    assert "pM2_5_Decimal" in prompt
    # 排名工具的调用细节应交由工具描述承载
    assert "view='cities'" not in prompt
    assert "并列时 PM2.5、O3、NO2 从低到高" not in prompt
    # 工具不可用时不得点名（避免指向不存在的能力）
    from app.agent.prompts.tool_registry import get_tools_by_mode

    if "analyze_city_pollutant_rankings" not in get_tools_by_mode("report"):
        assert "analyze_city_pollutant_rankings" not in prompt

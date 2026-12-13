"""Xuchang assistant plugin catalog must expose direct monitoring capability."""

from config.settings import settings
from app.agent.plugins.loader import load_plugin_catalog
from app.agent.plugins.runtime import host_initial_schema_budget, resolve_host_plugins
from app.agent.plugins.models import HOST_TOOL_SCHEMA_TOTAL_CAP


def test_xuchang_catalog_declares_direct_monitoring_packages():
    catalog = load_plugin_catalog("xuchang")
    available = {plugin.id: plugin for plugin in catalog.plugins}

    assert catalog.host_modes == ("assistant",)
    assert {
        "air_monitoring",
        "meteorology",
        "knowledge_base",
        "charts",
        "compute",
        "report_package",
        "word_document",
        "spreadsheet",
        "presentation",
        "xuchang_sources",
        "xuchang_analysis",
        "xuchang_visual",
        "xuchang_documents",
        "xuchang_task_coordination",
        "xuchang_ops",
    }.issubset(available)
    assert "report_publish" not in available

    ops = available["xuchang_ops"]
    assert "station_operation_daily" not in (*ops.resident, *ops.deferred)
    assert "submit_monitor_report" in ops.deferred

    monitoring = available["air_monitoring"]
    assert {"xuchang_cube_metrics", "xuchang_station_catalog"}.issubset(monitoring.resident)
    assert {"query_airdata_platform", "airdata_calc_report_summary",
            "execute_crawler_sql_query", "execute_bigdata_sql_query"}.issubset(
        monitoring.deferred
    )
    assert available["xuchang_sources"].resident == ()
    assert {"query_xuchang_emission_inventory", "analyze_xuchang_upwind_permit_sources",
            "query_xuchang_traffic_status"} == set(available["xuchang_sources"].deferred)
    assert "aggregate_data" in available["xuchang_analysis"].deferred


def test_xuchang_default_plugins_fit_budget_and_keep_core_capabilities(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "xuchang")
    base_chars, search_chars = host_initial_schema_budget("assistant")
    resolution = resolve_host_plugins("assistant", None, project_id="xuchang")

    assert resolution is not None
    assert not resolution.over_budget
    assert resolution.base_schema_chars + resolution.plugins_schema_chars <= HOST_TOOL_SCHEMA_TOTAL_CAP
    enabled = {plugin.id for plugin in resolution.enabled.plugins}
    assert {"air_monitoring", "meteorology", "knowledge_base", "charts",
            "compute", "xuchang_sources", "report_package", "word_document",
            "spreadsheet", "presentation",
            "xuchang_analysis"}.issubset(enabled)
    assert {"xuchang_cube_metrics", "create_business_chart", "execute_python",
            "knowledge_qa_workflow"}.issubset(resolution.enabled.resident_tools)
    assert {"query_airdata_platform", "execute_echarts_python",
            "query_xuchang_emission_inventory", "aggregate_data"}.issubset(
        resolution.enabled.deferred_tools
    )


def test_agent_visible_mode_tools_are_covered_by_base_or_plugins(monkeypatch):
    """除明确不可用/未开放的工具外，各模式对 Agent 可见的工具都必须有插件归属。"""
    from app.agent.prompts.tool_registry import (
        AGENT_HIDDEN_TOOL_NAMES,
        AGENT_INTERNAL_TOOL_NAMES,
        get_tools_by_mode,
    )

    monkeypatch.setattr(settings, "project_id", "xuchang")
    catalog = load_plugin_catalog("xuchang")
    covered = set(get_tools_by_mode("assistant"))
    for plugin in catalog.plugins:
        covered.update(plugin.resident)
        covered.update(plugin.deferred)
    excluded = set(AGENT_HIDDEN_TOOL_NAMES) | set(AGENT_INTERNAL_TOOL_NAMES)
    # 部署环境不可用或产品明确不开放的工具：grep 依赖本机 ripgrep；resolve_station_geo
    # 属已关闭的 GIS；publish_report 需要 Web 发布确认流程，暂不开放。
    excluded |= {"grep", "resolve_station_geo", "publish_report"}

    missing = {}
    for mode in ("query", "expert", "report", "knowledge", "query_monitoring",
                 "query_monitoring_station", "query_monitoring_city",
                 "query_forecast", "expert_meteorology", "expert_analysis",
                 "board", "graph"):
        try:
            names = set(get_tools_by_mode(mode))
        except ValueError:
            continue
        gap = sorted(names - covered - excluded)
        if gap:
            missing[mode] = gap
    assert not missing, f"mode tools without plugin ownership: {missing}"


def test_xuchang_report_package_depends_on_enabled_core(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "xuchang")
    catalog = load_plugin_catalog("xuchang")
    report = catalog.get("report_package")

    assert report is not None
    assert set(report.requires) == {"compute", "charts"}

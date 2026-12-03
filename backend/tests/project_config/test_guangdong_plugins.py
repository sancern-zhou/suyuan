"""广东 Web 助手能力包：真实清单、默认启用、初始 schema 预算与平台隔离。"""

import pytest

from app.agent.plugins.loader import load_plugin_catalog
from app.agent.plugins.models import HOST_TOOL_SCHEMA_TOTAL_CAP, UnavailableReason
from app.agent.plugins.runtime import host_initial_schema_budget, resolve_host_plugins
from app.agent.prompts.tool_registry import get_tools_by_mode
from config.settings import settings

DEFAULT_PACKS = (
    "guangdong_monitoring_stations",
    "air_monitoring",
    "meteorology",
    "guangdong_ops_metrics",
    "knowledge_base",
    "charts",
    "office_reader",
)
# 对受控账号开放、默认不装载的能力。
OPT_IN_PACKS = ("compute", "report_package", "report_publish")


@pytest.fixture(autouse=True)
def _guangdong_project(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "guangdong")


def _resolve(overrides=None):
    return resolve_host_plugins("assistant", overrides, project_id="guangdong")


def test_default_capability_packs_are_available_and_default_enabled():
    catalog = load_plugin_catalog("guangdong")
    assert catalog.host_modes == ("assistant",)
    available = {plugin.id: plugin for plugin in catalog.plugins}
    assert set(DEFAULT_PACKS) | set(OPT_IN_PACKS) == set(available)
    assert {plugin_id for plugin_id, plugin in available.items() if plugin.base_enabled} == set(DEFAULT_PACKS)
    for plugin_id in OPT_IN_PACKS:
        assert available[plugin_id].base_enabled is False

    gis = catalog.unavailable_reason("gis_spatial")
    assert gis is not None and gis.reason is UnavailableReason.NOT_ENABLED


def test_every_default_tool_is_registered_and_skills_are_published():
    catalog = load_plugin_catalog("guangdong")
    from app.agent.plugins.loader import _published_skill_ids, _registered_tool_schemas

    published = _published_skill_ids()
    for plugin in catalog.plugins:
        if plugin.id not in DEFAULT_PACKS:
            continue
        assert plugin.manifest.skills, f"{plugin.id} 缺方法技能"
        assert set(plugin.manifest.skills) <= published
        schemas = _registered_tool_schemas(list(plugin.resident + plugin.deferred))
        assert set(schemas) == set(plugin.resident + plugin.deferred)


def test_default_initial_schema_budget_keeps_headroom():
    base, _ = host_initial_schema_budget("assistant")
    resolution = _resolve()
    assert resolution is not None
    total = base + resolution.plugins_schema_chars
    assert resolution.over_budget == ()
    assert dict(resolution.blocked_dependencies) == {}
    assert total <= HOST_TOOL_SCHEMA_TOTAL_CAP
    # 余量不足会让基础工具描述的日常调整静默挤掉靠后的能力包。
    assert HOST_TOOL_SCHEMA_TOTAL_CAP - total >= 2000, total


def test_sensitive_or_unsandboxed_tools_stay_out_of_the_default_surface():
    enabled = _resolve().enabled
    tools = set(enabled.resident_tools) | set(enabled.deferred_tools)
    assert not tools & {
        "guangdong_query_metrics",  # 全量 Cube 成员，含人员维度
        "execute_guangdong_mart_sql",
        "execute_ops_sql_query",
        "guangdong_station_catalog",  # 运维台账，含人员反查
        "execute_python",
        "execute_echarts_python",
        "create_report_package",
        "publish_report",
        "knowledge_graph_build",
        "spawn",
    }
    assert enabled.publish_tools == ()
    assert "query_guangdong_ops_metrics" in enabled.resident_tools
    assert "create_data_chart" in enabled.resident_tools
    assert "knowledge_graph_query" in enabled.deferred_tools


def test_platform_modes_do_not_gain_assistant_only_tools():
    for mode in ("query", "gd_query", "ops", "report", "expert", "station_fault_diagnosis", "operations_analysis"):
        tools = set(get_tools_by_mode(mode))
        assert "query_guangdong_ops_metrics" not in tools, mode
        assert "create_data_chart" not in tools, mode
        assert "spawn" not in tools or mode == "assistant"


def test_turning_off_a_default_pack_removes_only_its_tools():
    default = _resolve().enabled
    without_air = _resolve({"air_monitoring": False}).enabled
    removed = set(default.resident_tools) - set(without_air.resident_tools)
    assert "query_city_standard_report" in removed
    assert "query_guangdong_ops_metrics" in without_air.resident_tools
    assert "knowledge_qa_workflow" in without_air.resident_tools
    assert not set(without_air.deferred_tools) & {"query_gd_suncere_city_hour", "analyze_city_pollutant_rankings"}


def test_report_publish_requires_its_dependencies_to_be_enabled_separately():
    resolution = _resolve({"report_publish": True})
    assert resolution.enabled.publish_tools == ()
    assert resolution.blocked_dependencies["report_publish"] == ("report_package",)

    resolution = _resolve({"report_package": True, "report_publish": True})
    assert "report_package" in resolution.blocked_dependencies
    assert resolution.blocked_dependencies["report_package"] == ("compute",)

    resolution = _resolve({"compute": True, "report_package": True, "report_publish": True})
    # 全开可能受 65K 初始预算限制；只要没被预算丢弃，发布工具必须带确认标记。
    if "report_publish" not in resolution.over_budget:
        assert "publish_report" in resolution.enabled.publish_tools


def test_project_deferred_tools_are_worth_stubbing():
    """与共享守门同规则：小于存根豁免线的工具应常驻，存根本身不超 3K。"""
    from app.agent.plugins.models import schema_chars
    from app.agent.tool_adapter import (
        DEFERRED_STUB_SCHEMA_CHAR_FLOOR,
        get_tool_schemas,
        make_stub_schema,
    )

    for plugin in load_plugin_catalog("guangdong").plugins:
        if not plugin.deferred:
            continue
        schemas = {
            schema["name"]: schema
            for schema in get_tool_schemas(mode="assistant", allowed_tool_names=list(plugin.deferred))
        }
        for name in plugin.deferred:
            schema = schemas[name]
            assert schema_chars(schema) > DEFERRED_STUB_SCHEMA_CHAR_FLOOR, f"{plugin.id}.{name} 太小，应常驻"
            assert schema_chars(make_stub_schema(schema)) <= 3000, f"{plugin.id}.{name} 存根过大"


def test_entries_are_declared_and_scope_the_default_surface():
    catalog = load_plugin_catalog("guangdong")
    assert {entry.id for entry in catalog.entries} == {"monitoring", "operations"}

    monitoring = catalog.for_entry("monitoring")
    assert {plugin.id for plugin in monitoring.plugins} == {
        "guangdong_monitoring_stations", "air_monitoring", "meteorology", "knowledge_base", "charts",
        "office_reader",
    }
    assert all(plugin.base_enabled for plugin in monitoring.plugins)
    reason = monitoring.unavailable_reason("guangdong_ops_metrics")
    assert reason is not None and "其他入口" in reason.detail

    operations = catalog.for_entry("operations")
    assert "query_guangdong_ops_metrics" in {
        tool for plugin in operations.plugins for tool in plugin.resident
    }
    assert operations.get("air_monitoring") is None
    # 受控包在运维入口内可用，但不默认装载。
    assert operations.get("report_publish").base_enabled is False


def test_entry_budgets_match_the_measured_headroom():
    base, _ = host_initial_schema_budget("assistant")
    combined = _resolve()
    monitoring = _entry_resolution("monitoring")
    operations = _entry_resolution("operations")
    for resolution in (combined, monitoring, operations):
        assert resolution.over_budget == ()
        assert base + resolution.plugins_schema_chars <= HOST_TOOL_SCHEMA_TOTAL_CAP
    # 监测入口省得少（运维指标包很小），运维入口才是主要收益。
    assert monitoring.plugins_schema_chars < combined.plugins_schema_chars
    assert operations.plugins_schema_chars < combined.plugins_schema_chars - 20000


def _entry_resolution(entry_id, overrides=None):
    resolution = resolve_host_plugins("assistant", overrides, project_id="guangdong", entry_id=entry_id)
    assert resolution is not None
    return resolution


def test_operations_entry_can_host_report_publish_within_budget():
    resolution = _entry_resolution(
        "operations", {"compute": True, "report_package": True, "report_publish": True}
    )
    assert resolution.over_budget == ()
    assert dict(resolution.blocked_dependencies) == {}
    assert "publish_report" in resolution.enabled.publish_tools
    assert "execute_python" in resolution.enabled.resident_tools
    base, _ = host_initial_schema_budget("assistant")
    assert base + resolution.plugins_schema_chars <= HOST_TOOL_SCHEMA_TOTAL_CAP


def test_general_and_unknown_entries_keep_the_combined_defaults():
    combined = _resolve().enabled
    assert _entry_resolution("general").enabled.resident_tools == combined.resident_tools
    assert _entry_resolution(None).enabled.resident_tools == combined.resident_tools
    # 未知入口不静默改变默认集：回退综合（API 层会对未知入口返回 400）。
    assert _entry_resolution("not_declared").enabled.resident_tools == combined.resident_tools


def test_entry_prompt_is_an_optional_web_assistant_section():
    from app.agent.prompts.assistant_prompt import build_assistant_prompt

    plain = build_assistant_prompt([], web_assistant_interactive=True)
    assert "## 当前入口" not in plain
    focused = build_assistant_prompt(
        [], web_assistant_interactive=True, entry_prompt="本入口面向监测分析。"
    )
    assert "## 当前入口" in focused
    assert "本入口面向监测分析。" in focused
    assert "不是权限边界" in focused


def test_single_delegation_is_reserved_for_heavy_tasks():
    """轻任务直做或 DAG；只有审核/诊断开放 call_sub_agent，运维风险分析由助手直接编排 DAG。"""
    from app.agent.workflow.delegation import delegation_error

    for mode in ("ops", "station_fault_diagnosis"):
        assert delegation_error("assistant", [mode], channel="sub_agent") is None
    # operations_analysis 是纯编排父模式：助手不整体委派，盲调被拒并指向 DAG。
    for mode in ("office", "knowledge", "query_monitoring_city", "expert_analysis", "ppt", "operations_analysis"):
        error = delegation_error("assistant", [mode], channel="sub_agent")
        assert error and "重任务" in error, mode
    assert "run_agent_workflow" in delegation_error("assistant", ["operations_analysis"], channel="sub_agent")

    # DAG 叶节点集合不受单次委派白名单影响。
    assert delegation_error("assistant", ["query_monitoring_city"], channel="workflow") is None
    assert delegation_error("assistant", ["gd_ops_data_workorder"], channel="workflow") is None
    # 平台主模式仍然不能作为子 Agent。
    assert delegation_error("assistant", ["report"], channel="sub_agent") is not None


def test_sub_agent_schema_only_offers_the_declared_heavy_modes():
    from app.agent.tool_adapter import get_tool_schemas

    schemas = {
        schema["name"]: schema
        for schema in get_tool_schemas(mode="assistant", allowed_tool_names=["call_sub_agent", "run_agent_workflow"])
    }
    direct = schemas["call_sub_agent"]["parameters"]["properties"]["target_mode"]["enum"]
    assert direct == ["ops", "station_fault_diagnosis"]
    description = schemas["call_sub_agent"]["parameters"]["properties"]["target_mode"]["description"]
    assert "站点故障诊断" in description and "运维操作风险分析" not in description

    dag_schema = schemas["run_agent_workflow"]
    dag = dag_schema["parameters"]["properties"]["workflow"]["properties"]["nodes"]["items"]["properties"]["target_mode"]["enum"]
    assert "query_monitoring_city" in dag and "gd_ops_data_workorder" in dag
    assert "operations_analysis" not in dag
    # 运维风险分析由助手直接编排：gd_ops 节点目录随 DAG 工具描述下发，
    # 风险核验的路由规则与技能指引写进风险分析节点的一行制定位。
    catalog = dag_schema["description"]
    assert "operations_analysis" not in catalog
    for node in ("gd_ops_data_workorder", "gd_ops_regular_analysis", "gd_ops_risk_analysis"):
        assert f"- {node}：" in catalog
    assert "风险核验类问题必须用本节点" in catalog and "operations-risk-prevention-report" in catalog


def test_entry_prompt_reaches_the_web_assistant_system_prompt():
    from app.agent.prompts.prompt_builder import build_react_system_prompt

    prompt = build_react_system_prompt(
        "assistant", ["read_file"], web_assistant_interactive=True,
        assistant_entry_prompt="本入口面向监测分析。",
    )
    assert "## 当前入口" in prompt and "本入口面向监测分析。" in prompt

    # 平台专业模式没有入口层，提示词不含该段。
    other = build_react_system_prompt("query", ["read_file"])
    assert "## 当前入口" not in other


def test_user_override_cannot_enable_a_plugin_the_project_does_not_offer():
    resolution = _resolve({"gis_spatial": True, "unknown_plugin": True})
    assert "spatial_analysis" not in resolution.enabled.resident_tools
    assert dict(resolution.blocked_dependencies) == {}

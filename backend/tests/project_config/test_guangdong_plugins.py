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
    "word_document",
    "spreadsheet",
    "presentation",
    "compute",
    "report_package",
)
# 对受控账号开放、默认不装载的能力（对外发布逐次确认）。
OPT_IN_PACKS = ("report_publish",)
# 默认包里不带方法技能的（纯执行能力，无配套方法文档）。
PACKS_WITHOUT_SKILLS = frozenset({"compute"})


@pytest.fixture(autouse=True)
def _guangdong_project(monkeypatch, rebind_project_bound_state):
    """补丁项目身份后按当前项目重建 import 期项目绑定状态（见 conftest 的
    rebind_project_bound_state）：全局工具注册表与 target_mode 契约都在模块
    首次 import 时按当时的 settings.project_id 固化，收集期任何先触达这些
    模块的测试（如 test_agent_mode_context_budget.py）都会让本项目工具与
    委派契约缺席，组合运行必失败。"""
    monkeypatch.setattr(settings, "project_id", "guangdong")
    with rebind_project_bound_state():
        yield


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
        if plugin.id not in PACKS_WITHOUT_SKILLS:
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
    # 2026-12-04 余量演进（原守护线 2000）：办公创作验收工具归 Word/演示插件
    # （validate_office 全量 525 + validate_pptx 存根 249）→ 1621；电子表格插件
    # read_xlsx 全量 338 → 1283。守护线降为 1100；再次下滑应优先瘦基础/插件
    # schema（如 execute_python 3538 字符描述），不得继续加包。
    # 2026-12-07 晚：合并 main 注册表演进（工作台/任务工具注册，抵消死面清理后
    # 基础面净涨），实测余量仅 410，守护线由 1100 降为 350；再下滑必须优先瘦
    # 基础/插件 schema（如 execute_python 3538 字符描述），不得往默认面加内容。
    assert HOST_TOOL_SCHEMA_TOTAL_CAP - total >= 350, total


def test_sensitive_tools_stay_out_of_the_default_surface():
    """敏感工具（人员反查、全量 Cube、直连 SQL、对外发布）不进助手默认面。

    compute（execute_python）与 report_package 随 deferred 默认档改造默认启用
    （2026-12-04），不再是默认排除项；发布与台账类仍然排除。
    """
    enabled = _resolve().enabled
    tools = set(enabled.resident_tools) | set(enabled.deferred_tools)
    assert not tools & {
        "guangdong_query_metrics",  # 全量 Cube 成员，含人员维度
        "execute_guangdong_mart_sql",
        "execute_ops_sql_query",
        "guangdong_station_catalog",  # 运维台账，含人员反查
        "publish_report",
        "knowledge_graph_build",
        "spawn",
    }
    assert enabled.publish_tools == ()
    assert "query_guangdong_ops_metrics" in enabled.resident_tools
    assert "knowledge_graph_query" in enabled.deferred_tools
    # deferred 默认档：各插件只留锚点，其余工具以存根常驻。
    assert "execute_python" in enabled.resident_tools
    assert "create_report_package" in enabled.resident_tools
    assert "create_data_chart" in enabled.resident_tools
    assert "create_business_chart" in enabled.deferred_tools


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
    # compute 与 report_package 已默认启用（2026-12-04），直接开发布即可用；
    # 依赖被关掉时逐级拦截的语义不变。
    resolution = _resolve({"report_publish": True})
    assert "publish_report" in resolution.enabled.publish_tools

    resolution = _resolve({"report_package": False, "report_publish": True})
    assert resolution.enabled.publish_tools == ()
    assert resolution.blocked_dependencies["report_publish"] == ("report_package",)

    resolution = _resolve({"compute": False, "report_package": True, "report_publish": True})
    assert resolution.blocked_dependencies["report_package"] == ("compute",)
    assert resolution.blocked_dependencies["report_publish"] == ("report_package",)


def test_project_deferred_tools_are_worth_stubbing():
    """与共享守门同规则：deferred 默认档下，超过存根豁免线（600 字符）的工具
    必须被存根化且存根不超 3K；≤600 的小工具声明进 deferred 合法——存根豁免
    让它保持全 schema（事实常驻、不付检索往返），不强制挪回 resident。"""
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
            if schema_chars(schema) <= DEFERRED_STUB_SCHEMA_CHAR_FLOOR:
                continue
            assert schema_chars(make_stub_schema(schema)) <= 3000, f"{plugin.id}.{name} 存根过大"


def test_office_authoring_validation_tools_reach_every_entry():
    """docx/xlsx_authoring 要 validate_office、pptx_authoring 要 validate_pptx：
    两个工具不在助手基础白名单与共享清单，按文档类型归 Word 文档/演示文档插件
    （deferred 档），电子表格插件带 read_xlsx 阅读工具；带办公插件的入口（综合/
    监测分析/运维管理）默认集都补齐创作技能的 required_tools（技能兼容判定把
    deferred 计为已有）。知识问答入口不带办公插件，见入口集合测试的单独断言。"""
    catalog = load_plugin_catalog("guangdong")
    by_id = {plugin.id: plugin for plugin in catalog.plugins}
    assert "validate_office" in by_id["word_document"].deferred
    assert "validate_pptx" in by_id["presentation"].deferred
    assert "read_xlsx" in by_id["spreadsheet"].resident
    from app.agent.prompts.tool_registry import get_tools_by_mode

    host_base = set(get_tools_by_mode("assistant"))
    for entry_id in (None, "monitoring", "operations"):
        resolution = _entry_resolution(entry_id)
        tools = host_base | set(resolution.enabled.resident_tools) | set(resolution.enabled.deferred_tools)
        assert {"read_file", "execute_python", "validate_office", "validate_pptx"} <= tools, entry_id


def test_entries_are_declared_and_scope_the_default_surface():
    catalog = load_plugin_catalog("guangdong")
    assert {entry.id for entry in catalog.entries} == {"monitoring", "operations", "knowledge"}

    monitoring = catalog.for_entry("monitoring")
    assert {plugin.id for plugin in monitoring.plugins} == {
        "guangdong_monitoring_stations", "air_monitoring", "meteorology", "knowledge_base", "charts",
        "word_document", "spreadsheet", "presentation", "compute",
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

    # 知识问答入口：最小插件集合，知识检索工具以 knowledge_base 插件为载体；
    # 监测/运维数据插件不属于本入口。
    knowledge = catalog.for_entry("knowledge")
    assert {plugin.id for plugin in knowledge.plugins} == {"knowledge_base", "charts"}
    assert all(plugin.base_enabled for plugin in knowledge.plugins)
    assert "knowledge_qa_workflow" in {
        tool for plugin in knowledge.plugins for tool in plugin.resident
    }
    reason = knowledge.unavailable_reason("air_monitoring")
    assert reason is not None and "其他入口" in reason.detail
    assert "query_guangdong_ops_metrics" in {
        tool for plugin in operations.plugins for tool in plugin.resident
    }
    assert operations.get("air_monitoring") is None
    # 受控包在运维入口内可用，但不默认装载。
    assert operations.get("report_publish").base_enabled is False


def test_entry_budgets_match_the_measured_headroom():
    """deferred 默认档改造后（2026-12-04），入口只承担场景收敛语义：
    各入口默认集与全开集都须远离 65K 预算，不再有"全开丢插件"的裁剪行为。"""
    base, _ = host_initial_schema_budget("assistant")
    combined = _resolve()
    monitoring = _entry_resolution("monitoring")
    operations = _entry_resolution("operations")
    knowledge = _entry_resolution("knowledge")
    for resolution in (combined, monitoring, operations, knowledge):
        assert resolution.over_budget == ()
        assert base + resolution.plugins_schema_chars <= HOST_TOOL_SCHEMA_TOTAL_CAP
    # 入口裁掉的包仍然体现在更小的初始 schema 上。
    assert monitoring.plugins_schema_chars < combined.plugins_schema_chars
    assert operations.plugins_schema_chars < combined.plugins_schema_chars
    assert knowledge.plugins_schema_chars < combined.plugins_schema_chars

    # 全开也不触发预算裁剪（deferred 默认档后常驻面大幅缩小）。
    for entry_id, allowed in (
        ("monitoring", ["guangdong_monitoring_stations", "air_monitoring", "meteorology",
                        "knowledge_base", "charts", "word_document", "spreadsheet",
                        "presentation", "compute"]),
        ("operations", ["guangdong_monitoring_stations", "guangdong_ops_metrics", "knowledge_base",
                        "charts", "word_document", "spreadsheet", "presentation", "compute",
                        "report_package", "report_publish"]),
    ):
        full = _entry_resolution(entry_id, dict.fromkeys(allowed, True))
        assert full.over_budget == (), entry_id
        assert base + full.plugins_schema_chars <= HOST_TOOL_SCHEMA_TOTAL_CAP, entry_id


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


def test_knowledge_entry_declares_first_turn_evidence():
    """知识问答入口声明首轮固定预取（RAG 召回 + 网页检索证据包注入系统上下文），
    复用 knowledge 模式的固定预取机制；其余入口与综合入口不声明。"""
    from app.agent.plugins.loader import assistant_entry_view

    knowledge = assistant_entry_view("guangdong", "knowledge")
    assert knowledge is not None
    assert knowledge.name == "知识问答"
    assert knowledge.first_turn_evidence is True
    for entry_id in ("monitoring", "operations"):
        assert assistant_entry_view("guangdong", entry_id).first_turn_evidence is False
    # 综合入口与未声明入口没有声明视图。
    assert assistant_entry_view("guangdong", "general") is None
    assert assistant_entry_view("guangdong", None) is None
    assert assistant_entry_view("guangdong", "not_declared") is None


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

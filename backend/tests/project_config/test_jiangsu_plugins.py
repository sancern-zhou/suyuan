"""江苏 Web 助手能力包：真实清单、默认启用、入口预设、初始 schema 预算与平台隔离。"""

from pathlib import Path

import pytest

from app.agent.plugins.loader import load_plugin_catalog
from app.agent.plugins.models import HOST_TOOL_SCHEMA_TOTAL_CAP, UnavailableReason
from app.agent.plugins.runtime import host_initial_schema_budget, resolve_host_plugins
from app.agent.prompts.tool_registry import get_tools_by_mode
from app.agent.workflow.project_policy import parent_policy
from app.project_config.loader import load_project_context
from config.settings import settings

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PACKS = (
    "jiangsu_ops_metrics",
    "jiangsu_monitoring_data",
    "word_document",
    "spreadsheet",
    "presentation",
    "knowledge_base",
    "charts",
    "compute",
    "report_package",
)
# 对受控账号开放、默认不装载的能力：对外发布逐次确认；气象依赖外部天气服务。
OPT_IN_PACKS = ("report_publish", "meteorology")
# 项目未开放：江苏监测取数走 jiangsu_monitoring_data；地图交互依赖问数工作区。
NOT_OFFERED = ("air_monitoring", "gis_spatial")
PROJECT_PACKS = ("jiangsu_ops_metrics", "jiangsu_monitoring_data")
# 办公阅读拆为共享层三插件（main 9322660f）：阅读工具常驻，创作技能与验收工具随包。
OFFICE_PACKS = ("word_document", "spreadsheet", "presentation")
PACKS_WITHOUT_SKILLS = frozenset({"compute", "report_package", "report_publish", "meteorology"})
# 入口预设（对齐广东 2026-12-04）：只换默认能力集合与一小段场景说明，不是新 Agent 模式。
ENTRY_IDS = ("monitoring", "operations", "knowledge")

PROJECT_MODES = (
    "ops",
    "jiangsu_query",
    "knowledge",
    "smart_inspection",
    "operations_analysis",
    "device_control",
    "station_fault_diagnosis",
    "smart_event_external",
    "smart_event_instrument",
)


@pytest.fixture(autouse=True)
def _jiangsu_project(monkeypatch, rebind_project_bound_state):
    """补丁项目身份后按当前项目重建 import 期项目绑定状态（见 conftest 的
    rebind_project_bound_state）：全局工具注册表与项目声明合并在模块首次 import 时按当时的
    settings.project_id 固化，不重建则组合运行时项目工具可能缺席。"""
    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    with rebind_project_bound_state():
        yield


def _resolve(overrides=None):
    return resolve_host_plugins("assistant", overrides, project_id="jiangsu-ops")


def test_default_capability_packs_are_available_and_default_enabled():
    catalog = load_plugin_catalog("jiangsu-ops")
    assert catalog.host_modes == ("assistant",)
    available = {plugin.id: plugin for plugin in catalog.plugins}
    assert set(DEFAULT_PACKS) | set(OPT_IN_PACKS) == set(available)
    assert {plugin_id for plugin_id, plugin in available.items() if plugin.base_enabled} == set(DEFAULT_PACKS)
    for plugin_id in OPT_IN_PACKS:
        assert available[plugin_id].base_enabled is False

    for plugin_id in NOT_OFFERED:
        reason = catalog.unavailable_reason(plugin_id)
        assert reason is not None and reason.reason is UnavailableReason.NOT_ENABLED, plugin_id


def test_every_default_tool_is_registered_and_skills_are_published():
    catalog = load_plugin_catalog("jiangsu-ops")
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
    assert HOST_TOOL_SCHEMA_TOTAL_CAP - total >= 5000, total


def test_default_surface_keeps_unrestricted_data_and_platform_writes_out():
    """默认面的写能力只有会话沙箱内的计算、报告包与办公验收（2026-12-04 对齐广东）；
    平台数据写操作、人员明细、不受限的全量取数入口与对外发布都不在默认面。"""
    enabled = _resolve().enabled
    tools = set(enabled.resident_tools) | set(enabled.deferred_tools)
    assert not tools & {
        "jiangsu_query_metrics",  # 全量语义目录成员
        "execute_jiangsu_mart_sql",
        "execute_ops_sql_query",
        "jiangsu_fetch_station_directory",  # 平台台账原始全字段，是否含人员信息未核实
        "jiangsu_fetch_attendance_records",  # 运维人员签到
        "jiangsu_fetch_fault_work_orders",
        "jiangsu_fetch_fault_work_order_detail",
        "jiangsu_fetch_review_evidence",
        "jiangsu_prepare_device_control",
        "jiangsu_execute_device_control",
        "jiangsu_prepare_fault_work_order",
        "publish_report",  # 对外发布：受控选项，逐次确认
        "knowledge_graph_build",
        "spawn",
    }
    assert enabled.publish_tools == ()
    assert {"execute_python", "create_report_package", "read_xlsx"} <= set(enabled.resident_tools)
    assert {"validate_office", "validate_pptx"} <= set(enabled.deferred_tools)
    assert "query_jiangsu_ops_metrics" in enabled.resident_tools
    assert "jiangsu_query_statistics" in enabled.resident_tools
    assert "create_data_chart" in enabled.resident_tools
    assert "knowledge_qa_workflow" in enabled.resident_tools
    assert "knowledge_graph_query" in enabled.deferred_tools


def test_platform_modes_do_not_gain_assistant_only_tools():
    for mode in PROJECT_MODES:
        tools = set(get_tools_by_mode(mode))
        assert "query_jiangsu_ops_metrics" not in tools, mode
        assert "create_data_chart" not in tools, mode
        assert "spawn" not in tools, mode


def test_turning_off_a_default_pack_removes_only_its_tools():
    default = _resolve().enabled
    without_monitoring = _resolve({"jiangsu_monitoring_data": False}).enabled
    removed = set(default.resident_tools) - set(without_monitoring.resident_tools)
    assert removed == {"jiangsu_query_statistics", "jiangsu_resolve_geography"}
    assert set(default.deferred_tools) - set(without_monitoring.deferred_tools) == {
        "jiangsu_fetch_station_data", "jiangsu_fetch_city_data", "jiangsu_fetch_district_data",
    }
    assert "query_jiangsu_ops_metrics" in without_monitoring.resident_tools
    assert "knowledge_qa_workflow" in without_monitoring.resident_tools
    assert {plugin.id for plugin in without_monitoring.plugins} == set(DEFAULT_PACKS) - {"jiangsu_monitoring_data"}


def test_opt_in_packs_can_be_enabled_together_within_budget():
    overrides = {plugin_id: True for plugin_id in OPT_IN_PACKS}
    resolution = _resolve(overrides)
    assert dict(resolution.blocked_dependencies) == {}
    assert resolution.over_budget == ()
    enabled = resolution.enabled
    assert "publish_report" in enabled.publish_tools
    assert "execute_python" in enabled.resident_tools
    base, _ = host_initial_schema_budget("assistant")
    assert base + resolution.plugins_schema_chars <= HOST_TOOL_SCHEMA_TOTAL_CAP


def test_publish_and_report_package_still_respect_their_dependencies():
    """依赖包默认启用，但 requires 不自动启用：用户关掉依赖后，受依赖的包被拦截并给出原因。"""
    resolution = _resolve({"report_publish": True, "report_package": False})
    assert resolution.enabled.publish_tools == ()
    assert resolution.blocked_dependencies["report_publish"] == ("report_package",)

    resolution = _resolve({"compute": False})
    assert "report_package" in resolution.blocked_dependencies
    assert resolution.blocked_dependencies["report_package"] == ("compute",)
    assert "create_report_package" not in resolution.enabled.resident_tools


def test_project_deferred_tools_are_worth_stubbing():
    """江苏项目包的按需工具与共享守门同规则：小于存根豁免线的工具应常驻，存根本身不超 3K。
    共享清单（如 word_document 的 validate_office 低于豁免线）由 main 的共享守门负责。"""
    from app.agent.plugins.models import schema_chars
    from app.agent.tool_adapter import (
        DEFERRED_STUB_SCHEMA_CHAR_FLOOR,
        get_tool_schemas,
        make_stub_schema,
    )

    for plugin in load_plugin_catalog("jiangsu-ops").plugins:
        if plugin.id not in PROJECT_PACKS or not plugin.deferred:
            continue
        schemas = {
            schema["name"]: schema
            for schema in get_tool_schemas(mode="assistant", allowed_tool_names=list(plugin.deferred))
        }
        for name in plugin.deferred:
            schema = schemas[name]
            assert schema_chars(schema) > DEFERRED_STUB_SCHEMA_CHAR_FLOOR, f"{plugin.id}.{name} 太小，应常驻"
            assert schema_chars(make_stub_schema(schema)) <= 3000, f"{plugin.id}.{name} 存根过大"


def test_project_resident_tools_follow_the_anchor_principle():
    """与共享守门同规则（设计 §13）：按需是默认档，项目包常驻只放至多 3 个高频锚点，
    单个常驻工具不超过 4K 字符。主入口常驻是为了轻任务直做不多付一轮检索往返。"""
    from app.agent.plugins.models import schema_chars
    from app.agent.tool_adapter import get_tool_schemas

    for plugin in load_plugin_catalog("jiangsu-ops").plugins:
        if plugin.id not in PROJECT_PACKS:
            continue
        assert len(plugin.resident) <= 3, plugin.id
        schemas = {
            schema["name"]: schema
            for schema in get_tool_schemas(mode="assistant", allowed_tool_names=list(plugin.resident))
        }
        for name in plugin.resident:
            assert schema_chars(schemas[name]) <= 4_000, f"{plugin.id}.{name} 作为常驻工具过大"


def test_declared_method_skills_are_discoverable_and_readable():
    """会话技能目录只公告已启用插件 skills 声明的技能，按 id 读 frontmatter（不经索引）；
    公告的每一条都必须有可路由的描述，且能经 view_skill 读到正文。"""
    import asyncio

    from app.agent.skills.listing import discover_skills
    from app.tools.utility.skill_management.view_skill_tool import ViewSkillTool

    skill_ids = list(dict.fromkeys(
        skill_id
        for plugin in load_plugin_catalog("jiangsu-ops").plugins
        for skill_id in plugin.manifest.skills
    ))
    assert set(skill_ids) == {
        "data-chart-delivery",
        "knowledge-evidence-answering",
        "jiangsu-ops-metrics-answers",
        "jiangsu-monitoring-data-answers",
        "office-document-reading",
        "docx_authoring",
        "xlsx_authoring",
        "pptx_authoring",
    }
    entries = discover_skills(skill_ids)
    assert [entry.skill_id for entry in entries] == sorted(skill_ids)
    for entry in entries:
        assert len(entry.description) >= 20 and entry.description != "暂无描述", entry.skill_id
        result = asyncio.run(ViewSkillTool().execute(name=entry.skill_id))
        assert result["success"] is True, entry.skill_id


def _entry_overrides(entry, all_on):
    return {plugin_id: True for plugin_id in entry.plugins} if all_on else None


def test_office_packs_use_the_shared_manifests_and_drop_the_project_copy():
    """办公阅读拆为共享层三插件；项目目录不再保留重复的 office_reader 清单与同名技能。"""
    assert not (REPO_ROOT / "projects/jiangsu-ops/plugins/office_reader").exists()
    assert not (REPO_ROOT / "projects/jiangsu-ops/skills/office-document-reading").exists()
    assert (REPO_ROOT / "backend/docs/skills/office-document-reading/SKILL.md").is_file()
    assert set(OFFICE_PACKS) <= {plugin.id for plugin in load_plugin_catalog("jiangsu-ops").plugins}
    enabled = _resolve().enabled
    assert {"read_docx", "read_pptx", "read_xlsx"} <= set(enabled.resident_tools)
    assert {"validate_office", "validate_pptx"} <= set(enabled.deferred_tools)


def test_entry_presets_converge_monitoring_operations_and_knowledge():
    """三个入口各管一个场景；只有知识问答入口首轮预取证据包；综合与未知入口不附加说明。"""
    from app.agent.plugins.loader import assistant_entries, assistant_entry_view

    declared = load_project_context("jiangsu-ops").manifest.backend.plugins
    entries = {entry.id: entry for entry in assistant_entries(declared)}
    assert list(entries) == list(ENTRY_IDS)
    assert assistant_entry_view("jiangsu-ops", None) is None
    assert assistant_entry_view("jiangsu-ops", "general") is None
    assert assistant_entry_view("jiangsu-ops", "no-such-entry") is None

    knowledge = entries["knowledge"]
    assert knowledge.first_turn_evidence is True
    assert set(knowledge.plugins) == {"knowledge_base", "charts"}
    assert entries["monitoring"].first_turn_evidence is False
    assert entries["operations"].first_turn_evidence is False

    # 场景边界：监测入口默认不带运维指标，运维入口默认不带监测取数，知识入口只留检索与图表。
    assert "jiangsu_ops_metrics" not in entries["monitoring"].plugins
    assert "jiangsu_monitoring_data" in entries["monitoring"].default_enabled
    # 气象在监测入口可用但默认关（依赖外部天气服务）。
    assert "meteorology" in entries["monitoring"].plugins
    assert "meteorology" not in entries["monitoring"].default_enabled
    assert "jiangsu_ops_metrics" not in entries["knowledge"].plugins
    assert "jiangsu_monitoring_data" in entries["operations"].plugins
    assert "jiangsu_monitoring_data" not in entries["operations"].default_enabled
    assert "jiangsu_ops_metrics" in entries["operations"].default_enabled
    # 对外发布在运维入口可用但默认关；监测入口不开放运维指标与报告包。
    assert "report_publish" in entries["operations"].plugins
    assert "report_publish" not in entries["operations"].default_enabled
    assert not {"jiangsu_ops_metrics", "report_package", "report_publish"} & set(entries["monitoring"].plugins)

    for entry in entries.values():
        assert set(entry.default_enabled) <= set(entry.plugins) <= set(declared.enabled), entry.id
        assert 0 < len(entry.prompt) <= 1000, entry.id


def test_every_entry_fits_the_budget_with_headroom():
    """入口只承担场景收敛，不承担预算裁剪：默认集与全开集都要留出余量。"""
    base, _ = host_initial_schema_budget("assistant")
    declared = load_project_context("jiangsu-ops").manifest.backend.plugins
    for entry in declared.entries:
        for all_on in (False, True):
            resolution = resolve_host_plugins(
                "assistant", _entry_overrides(entry, all_on), project_id="jiangsu-ops", entry_id=entry.id
            )
            assert resolution.over_budget == (), (entry.id, all_on)
            assert dict(resolution.blocked_dependencies) == {}, (entry.id, all_on)
            total = base + resolution.plugins_schema_chars
            assert total <= HOST_TOOL_SCHEMA_TOTAL_CAP, (entry.id, all_on, total)
            assert HOST_TOOL_SCHEMA_TOTAL_CAP - total >= 5000, (entry.id, all_on, total)


def _skill_required_tools():
    from app.agent.selection_context import active_skill_dirs
    from app.tools.utility.skill_management.skill_paths import iter_skill_documents, parse_skill_metadata

    required = {}
    for directory in active_skill_dirs():
        for path in iter_skill_documents(Path(directory)):
            skill_id = path.parent.name if path.name == "SKILL.md" else path.stem
            if skill_id not in required:
                required[skill_id] = set(parse_skill_metadata(path.read_text(encoding="utf-8"), path.name).get("required_tools") or [])
    return required


def test_announced_skills_have_their_required_tools_in_every_entry():
    """公告给模型的方法技能，其必需工具必须在该入口的默认工具面内（基础集 ∪ 默认启用插件），
    否则模型读到技能却无工具可用。"""
    from app.agent.plugins.loader import assistant_entries
    from app.agent.runtime.mode_capabilities import WEB_ASSISTANT_HIDDEN_TOOLS

    base_tools = {name for name in get_tools_by_mode("assistant") if name not in WEB_ASSISTANT_HIDDEN_TOOLS}
    required = _skill_required_tools()
    surfaces = [("general", None)] + [(entry.id, entry.id) for entry in assistant_entries(
        load_project_context("jiangsu-ops").manifest.backend.plugins
    )]
    for label, entry_id in surfaces:
        resolution = resolve_host_plugins("assistant", None, project_id="jiangsu-ops", entry_id=entry_id)
        tools = base_tools | set(resolution.enabled.resident_tools) | set(resolution.enabled.deferred_tools)
        announced = [skill_id for plugin in resolution.enabled.plugins for skill_id in plugin.manifest.skills]
        assert announced, label
        for skill_id in announced:
            assert skill_id in required, (label, skill_id)
            assert required[skill_id] <= tools, (label, skill_id, sorted(required[skill_id] - tools))


def test_single_delegation_is_reserved_for_heavy_tasks():
    """轻任务直做或 DAG；只有工单审核与故障诊断开放 call_sub_agent。"""
    from app.agent.workflow.delegation import delegation_error

    for mode in ("ops", "station_fault_diagnosis"):
        assert delegation_error("assistant", [mode], channel="sub_agent") is None
    for mode in (
        "operations_analysis",  # 纯编排父模式：由助手直接编排 DAG
        "office",
        "knowledge",
        "query_monitoring_city",
        "expert_analysis",
        "ppt",
    ):
        error = delegation_error("assistant", [mode], channel="sub_agent")
        assert error and "重任务" in error, mode

    # DAG 叶节点集合不受单次委派白名单影响：项目运维子模式与共享轻量子模式都可用。
    for mode in ("jiangsu_ops_data_workorder", "jiangsu_ops_risk_analysis", "query_monitoring_city", "office"):
        assert delegation_error("assistant", [mode], channel="workflow") is None, mode
    assert delegation_error("assistant", ["operations_analysis"], channel="workflow") is not None


def test_sub_agent_schema_only_offers_the_declared_heavy_modes():
    from app.agent.tool_adapter import get_tool_schemas

    schemas = {
        schema["name"]: schema
        for schema in get_tool_schemas(mode="assistant", allowed_tool_names=["call_sub_agent", "run_agent_workflow"])
    }
    target = schemas["call_sub_agent"]["parameters"]["properties"]["target_mode"]
    assert target["enum"] == ["ops", "station_fault_diagnosis"]
    assert "智能工单审核" in target["description"]
    assert "站点故障诊断" in target["description"]
    assert "delegation_contract_missing" not in target["description"]

    dag = schemas["run_agent_workflow"]["parameters"]["properties"]["workflow"]["properties"]["nodes"]["items"]
    dag_modes = dag["properties"]["target_mode"]["enum"]
    assert "jiangsu_ops_data_workorder" in dag_modes
    assert "jiangsu_ops_risk_analysis" in dag_modes
    assert "query_monitoring_city" in dag_modes
    assert "operations_analysis" not in dag_modes


def test_assistant_orchestrates_the_project_ops_dag_with_the_platform_budget():
    """助手与 operations_analysis 使用同一组江苏运维子模式与同一份预算。"""
    backend = load_project_context("jiangsu-ops").manifest.backend
    assistant_policy = parent_policy("assistant")
    platform_policy = backend.agent_workflow_parents["operations_analysis"]
    assert assistant_policy.child_modes == platform_policy.child_modes
    assert set(assistant_policy.child_modes) == set(backend.agent_workflow_modes)
    for field in ("max_concurrency", "max_nodes", "max_retries", "max_extensions", "timeout_seconds"):
        assert getattr(assistant_policy, field) == getattr(platform_policy, field), field


def test_user_override_cannot_enable_a_plugin_the_project_does_not_offer():
    resolution = _resolve({**{plugin_id: True for plugin_id in NOT_OFFERED}, "unknown_plugin": True})
    assert "spatial_analysis" not in resolution.enabled.resident_tools
    assert "query_xcai_city_history" not in resolution.enabled.resident_tools
    assert dict(resolution.blocked_dependencies) == {}


def test_project_prompt_override_keeps_the_shared_positioning_rules():
    """江苏用项目提示词覆盖助手默认提示词：定位与执行方式规则仍必须成立。

    共享的 test_assistant_positioning 只在 default 项目下运行；项目覆盖会整体
    替换默认助手提示词，缺了规则原文不会有人发现（2026-12-04 合并后暴露）。
    """
    from app.agent.prompts.prompt_builder import build_react_system_prompt

    prompt = build_react_system_prompt("assistant")
    assert "面向环境监测分析和运维管理的智能体" in prompt
    order = [
        "基础工具能直接完成的，直接做",
        "已启用插件能完成的，直接做",
        "委派子 Agent 或发起工作流",
        "申请工作空间升级",
        "如实说明缺什么能力",
    ]
    positions = [prompt.index(rule) for rule in order]
    assert positions == sorted(positions)
    assert "不编造数据或结论" in prompt
    assert "江苏省运维审核管理服务平台" in prompt
    assert "苏小环" not in prompt

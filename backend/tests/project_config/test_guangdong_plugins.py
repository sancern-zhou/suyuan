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
# 项目开放、默认不装载的能力包。2026-12-07 全量工具目录：插件成为助手能力的
# 唯一来源，除宿主基础集外每个已注册工具都归属一个插件；新增包默认不装载，
# 由入口预设与用户开关决定。report_publish 对外发布逐次确认。
# analysis_computation 是项目清单而非共享清单（calculate_* 仅广东放出，见其
# plugin.yaml 注释）。
OPT_IN_PACKS = (
    "report_publish",
    "guangdong_ops_records",
    "guangdong_ops_audit",
    "guangdong_component_data",
    "analysis_computation",
    "knowledge_ingest",
    "document_parsing",
    "visual_artifacts",
    "task_coordination",
    "guangdong_monitoring_extras",
)
# 清单存在但本部署不开放的插件（声明可见、项目未开放）：开发调试、个人事
# （2026-12 已移出助手）、运行监控自愈、社交渠道外发、其他区域业务数据、
# 执法备考与地图交互界面。它们同样覆盖各自工具，只是不进本项目的 enabled。
NOT_OFFERED_PACKS = (
    "developer_tools",
    "personal_memory",
    "platform_ops",
    "social_messaging",
    "regional_business_data",
    "enforcement_exam",
    "gis_spatial",
)
# 各入口默认装载哪些包由 project.yaml 的 entries 决定；新增包里只有运维记录
# 明细进默认面（见 test_sensitive_packs_stay_out_of_the_operations_entry_default）。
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
    # 清单存在但项目未开放的包：可见、不可用，用户开关也开不出来。
    for plugin_id in NOT_OFFERED_PACKS:
        reason = catalog.unavailable_reason(plugin_id)
        assert reason is not None and reason.reason is UnavailableReason.NOT_ENABLED, plugin_id


def test_every_registered_tool_belongs_to_a_plugin_or_host():
    """全量工具目录的核心守卫（2026-12-07）：除宿主保留集外，注册表里每个工具
    都必须归属一个插件——归属是声明事实，与插件是否启用无关。

    此前 79 个工具无插件归属，助手看不见这些能力（设备维护记录明细、超站组分、
    遥感、专业计算等），只能委派取证。新增工具若忘记归包，这里立即失败。
    """
    from app.agent.plugins import loader as loader_module
    from app.agent.plugins.loader import FORBIDDEN_PLUGIN_TOOL_NAMES
    from app.agent.prompts.tool_registry import (
        AGENT_HIDDEN_TOOL_NAMES,
        AGENT_INTERNAL_TOOL_NAMES,
        ASSISTANT_TOOL_NAMES,
    )
    from app.agent.runtime.mode_capabilities import WEB_ASSISTANT_HIDDEN_TOOLS
    from app.agent.tool_adapter import NATIVE_MULTIMODAL_HIDDEN_TOOLS
    from app.project_config.loader import load_project_context, repository_root
    from app.tools import create_global_tool_registry

    reserved = (
        set(ASSISTANT_TOOL_NAMES)
        | {"ask_user_question"}
        # workbench_view 是宿主框架工具（共享工作台视图控制，明确"不属于业务
        # 场景"），宿主无条件注册、不进插件目录；模式可见性由工作台绑定轮次
        # 控制，工具内部按可信运行上下文拒绝非工作台调用。
        | {"workbench_view"}
        | WEB_ASSISTANT_HIDDEN_TOOLS
        | NATIVE_MULTIMODAL_HIDDEN_TOOLS
        | AGENT_HIDDEN_TOOL_NAMES
        | AGENT_INTERNAL_TOOL_NAMES
        | FORBIDDEN_PLUGIN_TOOL_NAMES
    )
    context = load_project_context("guangdong")
    registry = create_global_tool_registry(context)
    registered = {item["tool"].name for item in registry.get_all_tools()}

    # 取广东生效清单：项目版按 id 整体替换共享版（被替换的共享工具靠 extensions
    # 并回），含 not_enabled 的包——它们同样承接自己的工具。无效清单的工具不计入
    # 归属，所以先断言没有无效清单，否则孤儿判定会漏掉整包。
    assert context.manifest.backend.plugins is not None
    entries = loader_module._load_entries(repository_root(), "guangdong")
    loader_module._apply_extensions(entries, context.manifest.backend.plugins.extensions)
    invalid = sorted(entry.id for entry in entries.values() if entry.manifest is None)
    assert invalid == [], f"清单无效，其工具不参与归属判定：{invalid}"
    declared: set[str] = set()
    for entry in entries.values():
        assert entry.manifest is not None
        declared |= set(entry.manifest.all_tools)

    orphans = sorted(registered - reserved - declared)
    assert orphans == [], f"以下工具既不属于宿主保留集，也未归属任何插件：{orphans}"
    # 反向：清单不得声明宿主保留工具（加载器 I2/I4 也会拒，这里提前给出可读失败）。
    assert not (declared & reserved), sorted(declared & reserved)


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
    # 2026-12-07 全量工具目录：默认 11 包不变。新工具一律归入默认不装载的包
    # （见 OPT_IN_PACKS），不得往默认启用的包里追加——曾把 4 个扩展取数工具并入
    # air_monitoring/meteorology，直接挤掉办公三包。
    # 2026-12-07 晚：合并 main 注册表演进（工作台/任务工具注册，抵消死面清理后
    # 基础面净涨），实测余量仅 410，守护线由 1100 降为 350。余量已接近底线：
    # 再下滑必须优先瘦基础/插件 schema（如 execute_python 3538 字符描述，
    # 归属共享层应回合 main 处理），不得往默认面加任何内容。
    # 2026-12-07 宿主 deferred 化：assistant 声明（agent_mode_deferred_tools）把
    # 工作台/编排低频 7 工具存根化（全量 19,852 → 存根 7,888，净省约 11,964），
    # 共享层 execute_python 描述与手册/参数说明去重（3,538→3,077）。余量 353 →
    # 约 12.8K，守护线提回 8000；再下滑仍应优先瘦 schema，不得往默认面加内容。
    assert HOST_TOOL_SCHEMA_TOTAL_CAP - total >= 8_000, total


def test_assistant_host_deferred_declaration_stubs_the_task_family():
    """assistant 宿主基础集 deferred 化（2026-12-07）：工作台/编排低频工具存根
    常驻，高频读写与交付/技能发现锚点保持全 schema。

    守门点：always_on 必须覆盖高频锚点（漏掉会让日常工具反付检索往返）；
    有效存根面（扣除宿主隐藏工具后）精确等于工作台/编排 7 件 + 个人记忆三件套
    （2026-12-08，低频显式维护）——多一件即误伤高频面，少一件即预算回落。
    spawn 在白名单内但被 WEB_ASSISTANT_HIDDEN_TOOLS 隐藏，不进助手基础面。
    """
    from app.agent.prompts.tool_registry import (
        DEFERRED_NEVER_STUB_TOOL_NAMES,
        compute_deferred_tool_names,
        resolve_deferred_tool_config,
    )

    config = resolve_deferred_tool_config("assistant")
    assert config is not None, "assistant 未在 agent_mode_deferred_tools 声明"
    assert {
        "read_file",
        "edit_file",
        "list_session_resources",
        "read_session_resource",
        "publish_session_file",
        "view_skill",
        "list_skills",
        "session_search",
        "web_search",
        "web_fetch",
    } <= config.always_on
    deferred = compute_deferred_tool_names("assistant", config)
    assert not deferred & DEFERRED_NEVER_STUB_TOOL_NAMES
    # compute 是模式通用语义，不含宿主隐藏扣除；与 host_initial_schema_budget /
    # _setup_deferred_tools 同口径，扣除 WEB_ASSISTANT_HIDDEN_TOOLS 后断言有效面。
    from app.agent.runtime.mode_capabilities import WEB_ASSISTANT_HIDDEN_TOOLS

    assert deferred - WEB_ASSISTANT_HIDDEN_TOOLS == {
        "run_agent_workflow",
        "call_sub_agent",
        "create_scheduled_task",
        "manage_scheduled_tasks",
        "query_scheduled_task_results",
        "wait_task",
        "manage_assistant_runs",
        # 记忆三件套已退出助手白名单（只供后台整合器），不在此集合内。
    }


def test_sensitive_tools_stay_out_of_the_default_surface():
    """敏感工具（人员反查、全量 Cube、直连 SQL、对外发布）不进助手默认面。

    compute（execute_python）与 report_package 随 deferred 默认档改造默认启用
    （2026-12-04），不再是默认排除项；发布与台账类仍然排除。
    2026-12-07：这些工具已归属 guangdong_ops_records（运维入口默认装载、综合
    入口默认关），"不进默认面"由插件开关而非"没有插件"来保证。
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
    # 综合入口默认不装任何新增包（含 report_publish）；它们全部由开关控制。
    assert not {plugin.id for plugin in enabled.plugins} & set(OPT_IN_PACKS)


def test_new_packs_are_reachable_by_user_switch():
    """新增包"只看是否启用"：项目已开放，用户显式打开即可用，无需改代码。

    逐包在有余量的入口里打开。综合入口默认面已逼近预算上限，一次打开全部
    新增包必然按拓扑序裁剪（见 test_entry_budgets_match_the_measured_headroom），
    那是预算行为而不是可达性问题，不在这里混为一谈。
    """
    cases = (
        # 设备维护记录明细链路（莲花山管路清洗类问题的唯一数据通路）。
        ("operations", "guangdong_ops_records",
         {"guangdong_station_catalog", "execute_guangdong_mart_sql", "guangdong_query_metrics",
          "station_operation_daily"}),
        ("operations", "guangdong_ops_audit",
         {"ops_audit_fetch_dataset", "ops_audit_run_rules", "ops_audit_inspect"}),
        ("monitoring", "guangdong_component_data",
         {"get_vocs_data", "get_vocs_species", "get_ofp_top10", "get_pm25_recovery"}),
        ("operations", "analysis_computation",
         {"calculate_vocs_pmf", "calculate_reconstruction", "meteorological_trajectory_analysis"}),
        # get_observed_meteorology 已项目级禁用（接口不可达），包内只剩 5 分钟数据。
        ("monitoring", "guangdong_monitoring_extras", {"get_5min_data"}),
        ("monitoring", "visual_artifacts",
         {"create_html_artifact", "create_drawio_board"}),
        ("operations", "document_parsing", {"parse_pdf"}),
    )
    for entry_id, plugin_id, expected in cases:
        resolution = _entry_resolution(entry_id, {plugin_id: True})
        assert plugin_id in {plugin.id for plugin in resolution.enabled.plugins}, (entry_id, plugin_id)
        tools = set(resolution.enabled.resident_tools) | set(resolution.enabled.deferred_tools)
        assert expected <= tools, (entry_id, plugin_id, sorted(expected - tools))


def test_ops_records_declares_the_source_db_query_tool():
    """源库表单直查是"某台仪器最近一次维护"的落点（半年维护记录存于
    dbo.Sup_RF_Common）。它只在配置了 OPS_SQLSERVER_* 的部署注册，必须声明为
    deferred：resident 缺项会让整个插件判 tool_missing，deferred 缺项只剔除该工具。"""
    from app.agent.plugins.loader import load_plugin_catalog

    plugin = load_plugin_catalog("guangdong").get("guangdong_ops_records")
    assert plugin is not None
    assert "execute_ops_sql_query" in plugin.manifest.tools.deferred
    assert "execute_ops_sql_query" not in plugin.manifest.tools.resident


def test_trajectory_analysis_is_owned_by_analysis_computation_with_timeout():
    """轨迹分析在广东归专业计算包并带 600s 超时；超时不能依赖 extensions 补回。

    extensions 合并在清单校验之后，tools_timeout 引用 extension 工具会被
    "引用了插件外工具"校验拒绝，所以工具必须在项目清单里直接声明。
    2026-12-16 实测：成功调用最长 323s，6/12 次被默认 120s 精确掐断。
    """
    from app.agent.plugins.loader import load_plugin_catalog

    plugin = load_plugin_catalog("guangdong").get("analysis_computation")
    assert plugin is not None
    assert "meteorological_trajectory_analysis" in plugin.manifest.tools.deferred
    assert plugin.manifest.tools_timeout.get("meteorological_trajectory_analysis") == 600


def test_sensitive_packs_stay_out_of_the_operations_entry_default():
    """运维入口默认装运维记录明细，但工单审核链路与对外发布仍默认关。"""
    operations = _entry_resolution("operations").enabled
    tools = set(operations.resident_tools) | set(operations.deferred_tools)
    assert "guangdong_station_catalog" in operations.resident_tools
    assert {"execute_guangdong_mart_sql", "guangdong_query_metrics"} <= set(operations.deferred_tools)
    assert not tools & {"ops_audit_fetch_dataset", "ops_audit_run_rules", "publish_report"}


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
        # 2026-12-07 全量工具目录：入口内可用、默认不装载的扩展能力。
        "guangdong_component_data", "guangdong_monitoring_extras",
        "analysis_computation", "document_parsing", "visual_artifacts",
    }
    assert {plugin.id for plugin in monitoring.plugins if plugin.base_enabled} == {
        "guangdong_monitoring_stations", "air_monitoring", "meteorology", "knowledge_base", "charts",
        "word_document", "spreadsheet", "presentation", "compute",
    }
    reason = monitoring.unavailable_reason("guangdong_ops_metrics")
    assert reason is not None and "其他入口" in reason.detail

    operations = catalog.for_entry("operations")
    assert "query_guangdong_ops_metrics" in {
        tool for plugin in operations.plugins for tool in plugin.resident
    }
    assert operations.get("air_monitoring") is None
    # 受控包在运维入口内可用，但不默认装载。
    assert operations.get("report_publish").base_enabled is False
    # 运维记录明细默认装载（单点设备/维护记录问题的数据通路）；审核链路默认关。
    assert operations.get("guangdong_ops_records").base_enabled is True
    assert operations.get("guangdong_ops_audit").base_enabled is False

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
    """默认集在预算内且不被裁剪；全开允许裁剪，但裁剪必须有序、无依赖断裂。

    2026-12-04 的旧断言是"全开也不触发裁剪"——那是插件只有十来个时的产物。
    2026-12-07 全量工具目录后，全开意味着一百多个工具的 schema，必然超过 65K；
    预算行为是按依赖拓扑序从后向前丢弃、保留的插件不失去依赖（设计 §12）。
    这里守住的是：默认集零裁剪、裁剪后仍在预算内、不制造依赖断裂。
    """
    base, _ = host_initial_schema_budget("assistant")
    combined = _resolve()
    monitoring = _entry_resolution("monitoring")
    operations = _entry_resolution("operations")
    knowledge = _entry_resolution("knowledge")
    for resolution in (combined, monitoring, operations, knowledge):
        assert resolution.over_budget == ()
        assert dict(resolution.blocked_dependencies) == {}
        assert base + resolution.plugins_schema_chars <= HOST_TOOL_SCHEMA_TOTAL_CAP
    # 入口裁掉的包仍然体现在更小的初始 schema 上。
    assert monitoring.plugins_schema_chars < combined.plugins_schema_chars
    assert operations.plugins_schema_chars < combined.plugins_schema_chars
    assert knowledge.plugins_schema_chars < combined.plugins_schema_chars

    # 全开：允许超预算裁剪，但结果必须回到预算内，且只裁用户这次打开的包。
    catalog = load_plugin_catalog("guangdong")
    for entry_id in (None, "monitoring", "operations"):
        allowed = [plugin.id for plugin in catalog.for_entry(entry_id).plugins]
        full = _entry_resolution(entry_id, dict.fromkeys(allowed, True))
        assert set(full.over_budget) <= set(allowed), entry_id
        assert dict(full.blocked_dependencies) == {}, entry_id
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
    # 描述瘦身（main e10d0ee6d）后模式契约不内联：描述保留叶节点清单（模型读描述，
    # enum 收窄不可见，2026-12-07 莲花山教训）并强制首次编排前 view_skill；
    # gd_ops 节点目录与风险核验路由（原契约尾部内容）迁入编排技能。
    catalog = dag_schema["description"]
    assert "operations_analysis" not in catalog
    assert "本部署 assistant 可编排的 DAG 叶节点 target_mode" in catalog
    assert "view_skill('agent-workflow-orchestration')" in catalog

    # gd_ops 目录漂移守护：project.yaml 声明的每个子模式与风险核验路由必须出现在技能中。
    from pathlib import Path

    from app.project_config.loader import load_project_context

    children = list(load_project_context("guangdong").manifest.backend.agent_workflow_parents["assistant"].child_modes)
    skill_path = Path(__file__).resolve().parents[3] / "projects" / "guangdong" / "skills" / "agent-workflow-orchestration" / "SKILL.md"
    skill = skill_path.read_text(encoding="utf-8")
    for node in children:
        assert node in skill, f"gd_ops 目录漂移：编排技能未列出 {node}"
    assert "风险核验类问题必须用本节点" in skill and "operations-risk-prevention-report" in skill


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

"""Guangdong agent-modes rollout: manifest, whitelists, prompts, workflow contract."""

import pytest

from app.agent.prompts.prompt_builder import build_react_system_prompt
from app.agent.prompts.project_prompt import load_project_mode_prompt
from app.agent.prompts.tool_registry import get_tools_by_mode
from app.agent.tool_adapter import get_tool_schemas
from app.agent.workflow.delegation import delegation_error
from app.project_config.loader import load_project_context
from config.settings import settings


@pytest.fixture(autouse=True)
def _guangdong_project(monkeypatch, rebind_project_bound_state):
    """补丁项目身份后按当前项目重建 import 期项目绑定状态（见 conftest 的
    rebind_project_bound_state）：本文件模块级 import tool_adapter，收集期即
    以默认项目构建全局工具注册表与 target_mode 契约，不重建则项目工具与
    委派契约缺席（组合运行与单文件运行都会失败）。"""
    monkeypatch.setattr(settings, "project_id", "guangdong")
    with rebind_project_bound_state():
        yield


def _guangdong_context():
    return load_project_context("guangdong")


def test_guangdong_manifest_declares_rollout_modes():
    manifest = _guangdong_context().manifest
    frontend_modes = set(manifest.frontend.agent_modes)
    assert {"gd_query", "knowledge", "station_fault_diagnosis", "operations_analysis"} <= frontend_modes
    children = set(manifest.backend.agent_workflow_modes)
    assert len(children) == 9
    # workflow 子模式不得出现在前台模式
    assert children.isdisjoint(frontend_modes)
    parent = manifest.backend.agent_workflow_parents["operations_analysis"]
    assert set(parent.child_modes) == children
    assert parent.max_concurrency == 3
    assert parent.max_nodes == 12
    # 节点预算放宽后（数据 20 轮/风险 24 轮），父级 DAG 截止时间同步放宽。
    assert parent.timeout_seconds == 1800


def test_guangdong_mode_prompt_files_exist():
    manifest = _guangdong_context().manifest
    for mode in manifest.backend.mode_prompt_files:
        prompt = load_project_mode_prompt(mode, context=_guangdong_context())
        assert prompt, f"empty prompt for {mode}"


def test_guangdong_frontend_modes_have_overrides():
    overrides = _guangdong_context().manifest.frontend.agent_mode_overrides
    for mode in ("gd_query", "ops", "knowledge", "station_fault_diagnosis", "operations_analysis"):
        override = overrides[mode]
        assert override.get("name"), mode
        assert override.get("welcome", {}).get("features"), mode


def test_guangdong_assistant_landing_enabled():
    """2026-12-04 新对话页改版：登录后默认直接进入助手模式聊天页。"""
    assert _guangdong_context().manifest.frontend.assistant_landing is True


def test_guangdong_sidebar_declares_new_task_entry():
    """2026-12-04 左侧功能入口新增「新建任务」：assistant 快捷入口直达助手模式新对话。"""
    assert _guangdong_context().manifest.frontend.sidebar_agent_modes == ["assistant"]


def test_guangdong_platform_scene_order_and_names():
    """2026-12-01 业务要求：运维管理列在监测分析之前，办公场景更名"日常办公"。"""
    manifest = _guangdong_context().manifest
    assert manifest.frontend.agent_scenes == ["office", "operations", "monitoring"]
    office_scene = manifest.frontend.agent_scene_overrides["office"]
    assert office_scene.get("name") == "日常办公"
    assert office_scene.get("description")


def test_guangdong_query_mode_is_monitoring_query_chart_agent():
    """2026-12-01 业务要求：AI 问数更名"监测问数生图智能体"并清晰定义场景。"""
    override = _guangdong_context().manifest.frontend.agent_mode_overrides["query"]
    assert override.get("name") == "监测问数生图智能体"
    assert override.get("short_name") == "监测问数"
    assert "环境监测数据" in override.get("description", "")
    assert override.get("welcome", {}).get("features")


def test_guangdong_ops_modes_renamed_for_user_clarity():
    """2026-12-02 业务要求：运维侧两模式更名，突出问数生图与风险分析定位。"""
    overrides = _guangdong_context().manifest.frontend.agent_mode_overrides
    gd_query = overrides["gd_query"]
    assert gd_query.get("name") == "运维问数生图智能体"
    assert gd_query.get("short_name") == "运维问数"
    assert "运维数据查询" in gd_query.get("description", "")
    operations_analysis = overrides["operations_analysis"]
    assert operations_analysis.get("name") == "运维操作风险分析智能体"
    assert "风险" in operations_analysis.get("description", "")


def test_guangdong_office_mode_is_first_class():
    """office 开放为前台一级模式：前台声明、展示、场景入口与项目提示词齐全。"""
    manifest = _guangdong_context().manifest
    assert "office" in manifest.frontend.agent_modes
    override = manifest.frontend.agent_mode_overrides["office"]
    assert override.get("name")
    assert override.get("welcome", {}).get("features")
    # 办公场景卡片含办公模式入口，且场景内模式均已在前台声明
    office_scene = manifest.frontend.agent_scene_overrides["office"]
    scene_mode_ids = office_scene.get("mode_ids", []) if isinstance(office_scene, dict) else office_scene.mode_ids
    assert "office" in scene_mode_ids
    assert set(scene_mode_ids) <= set(manifest.frontend.agent_modes)
    # 项目提示词整体替换共享 office_prompt（面向直接用户，非"接受助手交办"）
    assert "office" in manifest.backend.mode_prompt_files
    prompt = load_project_mode_prompt("office", context=_guangdong_context())
    assert prompt
    assert "接受助手交办的明确任务" not in prompt
    # 工具面走共享 office 白名单：无业务取数与委派工具
    tools = get_tools_by_mode("office")
    tool_names = set(tools)
    assert {"read_file", "write_file", "execute_python"} <= tool_names
    assert not tool_names & {"run_agent_workflow", "call_sub_agent", "execute_guangdong_mart_sql"}


def test_gd_query_whitelist_is_semantic_layer_first():
    tools = get_tools_by_mode("gd_query")
    # 语义层与受控 SQL
    assert "guangdong_query_metrics" in tools
    assert "execute_guangdong_mart_sql" in tools
    # 站点目录解析
    assert "guangdong_station_catalog" in tools
    # 站点监测数据接口
    assert "query_gd_suncere_city_hour" in tools
    assert "query_station_standard_report" in tools
    # 图表与会话文件
    assert "create_business_chart" in tools
    assert "publish_session_file" in tools
    assert "ask_user_question" in tools
    # 问数模式不暴露知识图谱与委派
    assert "knowledge_graph_query" not in tools
    assert "run_agent_workflow" not in tools
    assert "call_sub_agent" not in tools
    # 江苏专属工具不得泄漏进广东模式
    assert "publish_report" not in tools
    assert "execute_jiangsu_mart_sql" not in tools


def test_station_fault_diagnosis_whitelist_is_graph_and_evidence_focused():
    tools = get_tools_by_mode("station_fault_diagnosis")
    assert "knowledge_graph_query" in tools
    assert "knowledge_graph_build" in tools
    assert "execute_guangdong_mart_sql" in tools
    assert "guangdong_station_catalog" in tools
    assert "ask_user_question" in tools
    assert "run_agent_workflow" not in tools


def test_operations_analysis_parent_delegates_and_children_cannot():
    manifest = _guangdong_context().manifest
    parent_tools = get_tools_by_mode("operations_analysis")
    assert "run_agent_workflow" in parent_tools
    assert "call_sub_agent" in parent_tools
    # 父模式是编排角色，不持有取数工具
    assert "execute_guangdong_mart_sql" not in parent_tools
    assert "guangdong_query_metrics" not in parent_tools

    delegation = {"run_agent_workflow", "call_sub_agent"}
    for child in manifest.backend.agent_workflow_modes:
        child_tools = get_tools_by_mode(child)
        assert child_tools, child
        assert delegation.isdisjoint(child_tools), child


def test_workflow_child_tool_surfaces_are_domain_scoped():
    tools_by_child = {
        child: set(get_tools_by_mode(child))
        for child in _guangdong_context().manifest.backend.agent_workflow_modes
    }
    data_children = [name for name in tools_by_child if name.startswith("gd_ops_data_")]
    for child in data_children:
        assert "execute_guangdong_mart_sql" in tools_by_child[child], child
        assert "create_business_chart" not in tools_by_child[child], child
    # 站点数据节点持站点目录解析工具，其他数据节点不持有
    assert "guangdong_station_catalog" in tools_by_child["gd_ops_data_station"]
    for child in data_children:
        if child != "gd_ops_data_station":
            assert "guangdong_station_catalog" not in tools_by_child[child], child
    for analysis_child in ("gd_ops_regular_analysis", "gd_ops_risk_analysis"):
        # 分析节点只消费共享数据，不持有取数工具
        assert "execute_guangdong_mart_sql" not in tools_by_child[analysis_child]
        assert "create_business_chart" in tools_by_child[analysis_child]


def test_gd_query_prompt_inherits_registry_caveats():
    prompt = build_react_system_prompt("gd_query")
    # 语言规范与关键口径红线进入系统提示词
    assert "不得出现" in prompt
    assert "未处理率" in prompt
    assert "推送范围" in prompt
    assert "不重算" in prompt


def test_operations_analysis_prompt_declares_budget_and_children():
    prompt = build_react_system_prompt("operations_analysis")
    for child in _guangdong_context().manifest.backend.agent_workflow_parents[
        "operations_analysis"
    ].child_modes:
        assert child in prompt
    assert "并发最多 3" in prompt
    assert "累计节点 12" in prompt


def test_guangdong_report_mode_is_integrator_focused():
    manifest = _guangdong_context().manifest
    # 2026-10-30 对标许昌：report 走全量接管白名单，不再用 extras 追加直查工具
    assert "report" in manifest.backend.agent_mode_tools
    assert "report" not in manifest.backend.agent_mode_extra_tools
    tools = get_tools_by_mode("report")
    # 整合者工具面：资源、文件、图表、排名核算、收口与 DAG 委托
    assert {
        "list_session_resources",
        "read_session_resource",
        "publish_session_file",
        "read_file",
        "write_file",
        "edit_file",
        "create_business_chart",
        "execute_python",
        "analyze_city_pollutant_rankings",
        "create_report_package",
        "run_agent_workflow",
        "list_skills",
        "view_skill",
        "ask_user_question",
    }.issubset(tools)
    # 主 Agent 不直接执行业务数据查询
    assert {
        "get_5min_data",
        "query_gd_suncere_city_hour",
        "query_gd_suncere_city_day",
        "query_gd_suncere_district_day",
        "query_city_standard_report",
        "query_city_standard_yoy_report",
        "query_gd_suncere_district_report",
        "query_station_standard_report",
        "query_station_standard_yoy_report",
        "station_operation_daily",
        "execute_sql_query",
        "query_xcai_city_history",
    }.isdisjoint(tools)
    # 编排者不持有源码检索与重型执行工具（对标许昌守卫）
    assert {"bash", "grep", "list_directory", "search_files", "execute_echarts_python"}.isdisjoint(tools)
    assert "call_sub_agent" not in tools
    assert "render_report_package" not in tools
    assert "validate_report_package" not in tools


def test_guangdong_report_prompt_is_project_override():
    manifest = _guangdong_context().manifest
    assert manifest.backend.mode_prompt_files.get("report") == (
        "projects/guangdong/prompts/report.md"
    )
    prompt = build_react_system_prompt("report")
    # 整合者定位与 DAG 委托
    assert "报告整合者" in prompt
    assert "不直接执行业务数据查询" in prompt
    assert "run_agent_workflow" in prompt
    # 七类叶子模式全部声明，综合兜底禁止
    for mode in (
        "query_monitoring_station",
        "query_monitoring_city",
        "query_forecast",
        "query_component",
        "expert_meteorology",
        "expert_analysis",
        "expert_component",
    ):
        assert mode in prompt
    assert "query_monitoring）兜底" in prompt
    # 广东口径：区域展开、报表包字段、排名工具、完成标记
    assert "珠三角" in prompt
    assert "pM2_5_Decimal" in prompt
    assert "analyze_city_pollutant_rankings" in prompt
    assert "<!-- report_final_complete -->" in prompt
    # 直查时代的计划模板流程随白名单一并下线
    assert "backend_data_registry" not in prompt
    assert "计划模板" not in prompt


def test_report_pipeline_data_tools_reach_query_leaf_nodes():
    # 原报告主模式直查的报表包/5分钟工具必须能在问数叶子节点使用：
    # 模式白名单（extras）与固定流程阶段表（mode_workflows）成对配置
    city_tools = set(get_tools_by_mode("query_monitoring_city"))
    station_tools = set(get_tools_by_mode("query_monitoring_station"))
    for name in (
        "query_gd_suncere_city_hour",
        "query_gd_suncere_city_day",
        "query_gd_suncere_district_day",
        "query_city_standard_report",
        "query_city_standard_yoy_report",
        "query_gd_suncere_district_report",
    ):
        assert name in city_tools, name
    for name in (
        "query_station_standard_report",
        "query_station_standard_yoy_report",
        "get_5min_data",
    ):
        assert name in station_tools, name

    from app.agent.workflow.mode_workflows import get_mode_workflow

    city_phase = get_mode_workflow("query_monitoring_city").phases[0]
    station_phase = get_mode_workflow("query_monitoring_station").phases[0]
    assert set(city_phase.allowed_tools).issuperset({
        "query_city_standard_report",
        "query_city_standard_yoy_report",
        "query_gd_suncere_district_report",
    })
    assert set(station_phase.allowed_tools).issuperset({
        "query_station_standard_report",
        "query_station_standard_yoy_report",
        "get_5min_data",
    })


def test_ops_mode_is_audit_focused_with_lean_whitelist():
    manifest = _guangdong_context().manifest
    # ops 对标江苏改为审核专用全量白名单，不走共享基线叠加
    assert "ops" in manifest.backend.agent_mode_tools
    assert "ops" not in manifest.backend.agent_mode_extra_tools
    tools = get_tools_by_mode("ops")
    # 审核链路与语义层口径核对
    assert "ops_audit_fetch_dataset" in tools
    assert "ops_audit_run_rules" in tools
    assert "execute_guangdong_mart_sql" in tools
    assert "guangdong_query_metrics" in tools
    assert "guangdong_station_catalog" in tools
    assert "execute_ops_sql_query" in tools
    # 工具面收敛：共享运维基线中的分析/画板/PPT 类工具不再进入
    assert "create_drawio_board" not in tools
    assert "generate_map" not in tools
    assert "create_pptx_with_ppt_master" not in tools
    assert "web_search" not in tools
    prompt = build_react_system_prompt("ops")
    # 审核定位与保留的绩效/巡检对照口径
    assert "运维工单审核" in prompt
    assert "例行工单审核" in prompt
    assert "故障工单人工复核" in prompt
    assert "平台考核口径原值" in prompt
    assert "转工单率分母" in prompt


def test_assistant_parent_scopes_project_children_with_shared_set():
    """助手混合父模式：DAG 只保留叶子节点（gd_ops 项目子模式+共享问数/专家），单次委派收敛到声明场景。"""
    manifest = _guangdong_context().manifest
    children = set(manifest.backend.agent_workflow_modes)
    assert set(manifest.backend.agent_workflow_parents["assistant"].child_modes) == children

    # DAG（默认 channel=workflow）：只编排叶子 Agent——项目子模式与共享问数/专家
    # 精简子模式放行；office/knowledge/ppt/board/ops 非叶子共享模式一律拒绝。
    assert delegation_error("assistant", ["gd_ops_data_workorder"]) is None
    assert delegation_error("assistant", ["gd_ops_risk_analysis"]) is None
    assert delegation_error("assistant", ["office"])
    assert delegation_error("assistant", ["ops"])
    assert delegation_error("assistant", ["query_monitoring_city"]) is None
    assert delegation_error("assistant", ["gd_query"])
    assert delegation_error("assistant", ["operations_analysis"])
    assert delegation_error("gd_query", ["gd_ops_data_workorder"])

    schemas = {s["name"]: s for s in get_tool_schemas(mode="assistant")}
    direct = schemas["call_sub_agent"]["parameters"]["properties"]["target_mode"]
    dag = schemas["run_agent_workflow"]["parameters"]["properties"]["workflow"][
        "properties"]["nodes"]["items"]["properties"]["target_mode"]
    # 白名单同时是授权（含项目主模式）；枚举外不存在单次委派路径。
    # operations_analysis 是纯编排父模式，不由助手单次委派（运维风险分析走 DAG）。
    assert direct["enum"] == ["ops", "station_fault_diagnosis"]
    assert children <= set(dag["enum"])
    # 2026-12-18 DAG 只编排叶子：共享叶子入枚举，office/knowledge/ppt/board/ops 移出。
    assert {"query_monitoring_station", "query_monitoring_city", "expert_analysis"} <= set(dag["enum"])
    assert not {"office", "knowledge", "ppt", "board", "ops"} & set(dag["enum"])
    assert set(dag["enum"]) - children <= {"query_monitoring", "query_monitoring_station", "query_monitoring_city",
                                           "query_forecast", "query_component",
                                           "expert_meteorology", "expert_analysis", "expert_component"}
    # 声明场景的定位与边界进入 call_sub_agent；DAG 工具描述不被覆盖
    assert "站点故障诊断：" in direct["description"]
    assert "运维操作风险分析：" not in direct["description"]
    assert "gd_ops_data_workorder：" not in direct["description"]
    assert "项目子模式的 goal" in schemas["call_sub_agent"]["description"]
    assert "项目子模式的 goal" not in schemas["run_agent_workflow"]["description"]
    # DAG 叶节点集合写入描述正文：模型读描述，enum 收窄不可见（2026-12-07 莲花山
    # 案例中模型照描述尾部全量契约目录提交清单外语义的节点）
    assert (
        f"本部署 assistant 可编排的 DAG 叶节点 target_mode：{', '.join(dag['enum'])}"
        in schemas["run_agent_workflow"]["description"]
    )


def test_workflow_node_execution_not_constrained_by_single_delegation_whitelist():
    """回归守护（2026-12-07）：单次委派白名单不得约束 DAG 叶节点执行。

    白名单收敛的只是 call_sub_agent 直调（channel=sub_agent）；DAG 节点执行
    走 workflow 通道，与顶层提交校验同一集合。若通道误用，gd_ops 叶节点会
    在提交层放行、执行层被拒，助手 DAG 白跑后秒失败。
    2026-12-18 起 workflow 通道额外要求叶子模式：office 不再是合法 DAG 节点。
    """
    assert (
        delegation_error("assistant", ["gd_ops_data_workorder"], channel="sub_agent")
        is not None
    )
    assert (
        delegation_error("assistant", ["gd_ops_data_workorder"], channel="workflow")
        is None
    )
    assert delegation_error("assistant", ["office"], channel="workflow")


def test_assistant_whitelist_excludes_send_notification():
    """个人事项工具移除后，广东助手的白名单和 schema 均不展示发送通知。"""
    tools = get_tools_by_mode("assistant")
    assert "send_notification" not in tools
    schemas = {s["name"]: s for s in get_tool_schemas(mode="assistant")}
    assert "send_notification" not in schemas


def test_crawler_sql_query_disabled_for_guangdong():
    """2026-11-05：采集库 MySQL 非本部署数据源，禁用 crawler 工具（项目级）。"""
    for mode in ("query_monitoring", "query_monitoring_station", "query_monitoring_city"):
        tools = get_tools_by_mode(mode)
        assert "execute_crawler_sql_query" not in tools, mode
        schemas = {s["name"] for s in get_tool_schemas(mode=mode)}
        assert "execute_crawler_sql_query" not in schemas, mode
    # 站点取数仍保留报表包视图与目录解析，取数能力不因禁用而缺失
    station_tools = get_tools_by_mode("query_monitoring_station")
    assert {"query_station_standard_report", "monitoring_station_catalog"} <= set(station_tools)


def test_assistant_scoped_contract_converges_routing_to_tool_descriptions(monkeypatch):
    """场景收敛版助手提示词：提示词不写工具路由，只指向工具描述。"""
    from app.agent.prompts import prompt_builder

    monkeypatch.setattr(prompt_builder, "load_project_mode_prompt", lambda mode: "项目自定义助手提示词")
    web_prompt = build_react_system_prompt("assistant", web_assistant_interactive=True)

    # 分工原则保留在提示词
    assert "办公文档阅读与整理、监测与运维取数、知识问答、专家分析、报告正文与文档制作都由你直接完成" in web_prompt
    assert "单次委派仅限 target_mode 枚举内的场景" in web_prompt
    assert "任务量大、耗时长也不构成委派理由" in web_prompt
    # 具体路由指向工具描述，提示词不再复述判据与文档做法
    assert "run_agent_workflow 描述里的判据" in web_prompt
    for leaked in ("create_report_package", "python-docx", "validate_office", "output_formats"):
        assert leaked not in web_prompt, leaked


def test_report_prompt_keeps_business_caliber_but_not_tool_call_details():
    """报告提示词里工具调用细节收敛；广东专属字段口径保留。"""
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


def test_unreachable_observed_meteorology_tool_stays_out_of_guangdong():
    """小时气象观测接口（10.10.10.137:18405）本机不可达：调用轨迹 17 次全部连接超时。

    与许昌一致做项目级禁用（同时挡住注册与各模式 schema）；原来靠它的模式改由
    气象库 get_weather_data 承接，项目自己的清单与插件包不得再点名。
    """
    from app.agent.plugins.loader import load_plugin_catalog

    backend = _guangdong_context().manifest.backend
    assert "get_observed_meteorology" in backend.disabled_tools
    for mode, names in {**backend.agent_mode_tools, **backend.agent_mode_extra_tools}.items():
        assert "get_observed_meteorology" not in names, mode
    for plugin in load_plugin_catalog("guangdong").plugins:
        tools = set(plugin.manifest.tools.resident) | set(plugin.manifest.tools.deferred)
        assert "get_observed_meteorology" not in tools, plugin.id

    # 共享白名单仍点名该工具的三个模式：禁用后不可见，历史/实况气象有替代入口。
    for mode in ("query", "expert", "expert_meteorology"):
        tools = set(get_tools_by_mode(mode))
        assert "get_observed_meteorology" not in tools, mode
        assert "get_weather_data" in tools, mode


def test_ops_mode_exposes_case_library_for_feedback_resume():
    """人工反馈续跑提示要求用 agent_case_library 写案例，工具集必须真有它。

    历史事故：项目全量接管 ops 白名单时漏了这个工具，续跑运行工具集里没有它，
    模型读源码定位到案例库文件后用脚本直写，绕过了入库校验与条数上限。
    """
    tools = get_tools_by_mode("ops")
    assert "agent_case_library" in tools


def _assert_workflow_access(mode, required, forbidden):
    from app.agent.workflow.mode_workflows import get_mode_workflow

    tools = set(get_tools_by_mode(mode))
    allowed = set(get_mode_workflow(mode).phases[0].allowed_tools)
    assert set(required) <= {s["name"] for s in get_tool_schemas(mode=mode)}
    effective = tools & allowed
    for layer, names in (("get_tools_by_mode", tools), ("phases[0].allowed_tools", allowed)):
        missing = set(required) - names
        assert not missing, f"{mode}: {layer} is missing required {sorted(missing)}; has {sorted(names)}"
    leaked = set(forbidden) & effective
    assert not leaked, f"{mode}: forbidden {sorted(leaked)} are in effective intersection {sorted(effective)}"

def test_monitoring_query_access_across_modes_and_plugin_switches():
    from app.agent.plugins.runtime import resolve_host_plugins

    city = {
        "query_city_standard_report", "query_city_standard_yoy_report",
        "query_gd_suncere_city_hour", "query_gd_suncere_city_day",
        "query_gd_suncere_district_day", "query_gd_suncere_district_report",
        "query_gd_suncere_regional_comparison", "query_national_province_air_quality",
        "query_xcai_city_history",
    }
    station = {
        "query_station_standard_report", "query_station_standard_yoy_report",
        "query_gd_suncere_station_hour_new", "query_gd_suncere_station_day_new",
    }
    core = city | station | {"analyze_city_pollutant_rankings"}
    extras = {"get_5min_data"}
    components = {"get_vocs_data", "get_vocs_species", "get_vocs_ofp", "get_ofp_top10",
                  "get_pm25_ionic", "get_pm25_carbon", "get_pm25_crustal", "get_pm25_recovery", "get_pm25_trace"}
    required = core | extras | components
    assert required <= set(get_tools_by_mode("query"))
    assert required <= {s["name"] for s in get_tool_schemas(mode="query")}
    _assert_workflow_access("query_monitoring", city | station | extras, components)
    _assert_workflow_access("query_monitoring_city", city, station | extras)
    _assert_workflow_access("query_monitoring_station", station | extras, city)
    _assert_workflow_access("query_component", components, core)

    def visible(entry, overrides=None):
        result = resolve_host_plugins("assistant", overrides, project_id="guangdong", entry_id=entry)
        assert not result.over_budget
        return set(result.enabled.resident_tools) | set(result.enabled.deferred_tools)

    assert core <= visible(None)
    active_tools = visible("monitoring")
    assert required <= active_tools
    schemas = get_tool_schemas(mode="assistant", allowed_tool_names=sorted(active_tools))
    assert required <= {s["name"] for s in schemas}
    for pack, removed in (("air_monitoring", core), ("guangdong_monitoring_extras", extras),
                          ("guangdong_component_data", components)):
        active = visible("monitoring", {pack: False})
        assert not removed & active
        assert required - removed <= active


def test_publish_rank_extensions_are_wired_in_modes_and_extras_pack():
    from app.agent.plugins.runtime import resolve_host_plugins

    new_tools = {
        "query_gd_suncere_district_hour", "query_gd_suncere_city_publish",
        "query_gd_suncere_city_rank", "query_gd_suncere_data_center_publish",
    }
    assert new_tools <= set(get_tools_by_mode("query"))
    assert new_tools <= set(get_tools_by_mode("gd_query"))
    assert new_tools <= {schema["name"] for schema in get_tool_schemas(mode="query")}
    _assert_workflow_access("query_monitoring", new_tools, set())
    _assert_workflow_access("query_monitoring_city", new_tools, {"query_gd_suncere_station_hour_new"})

    monitoring = resolve_host_plugins("assistant", None, project_id="guangdong", entry_id="monitoring")
    assert not monitoring.over_budget
    visible = set(monitoring.enabled.resident_tools) | set(monitoring.enabled.deferred_tools)
    assert new_tools <= visible
    disabled = resolve_host_plugins(
        "assistant", {"guangdong_monitoring_extras": False}, project_id="guangdong", entry_id="monitoring")
    assert not new_tools & (set(disabled.enabled.resident_tools) | set(disabled.enabled.deferred_tools))
    combined = resolve_host_plugins("assistant", {}, project_id="guangdong")
    combined_visible = set(combined.enabled.resident_tools) | set(combined.enabled.deferred_tools)
    assert not new_tools & combined_visible


def test_station_statistics_tools_are_wired_in_ops_query_and_assistant_extras():
    from app.agent.plugins.runtime import resolve_host_plugins

    new_tools = {
        "query_station_data_statistics",
        "query_station_ranking_statistics",
        "query_station_alarm_logs",
    }
    assert new_tools <= set(get_tools_by_mode("query"))
    assert new_tools <= set(get_tools_by_mode("gd_query"))
    assert new_tools <= {schema["name"] for schema in get_tool_schemas(mode="query")}
    assert new_tools <= {schema["name"] for schema in get_tool_schemas(mode="gd_query")}
    for workflow_mode in ("query_monitoring", "query_monitoring_station", "query_monitoring_city"):
        _assert_workflow_access(workflow_mode, new_tools, set())
    assert new_tools <= set(get_tools_by_mode("expert"))

    monitoring = resolve_host_plugins("assistant", None, project_id="guangdong", entry_id="monitoring")
    assert not monitoring.over_budget
    visible = set(monitoring.enabled.resident_tools) | set(monitoring.enabled.deferred_tools)
    assert new_tools <= visible
    assistant_schemas = get_tool_schemas(mode="assistant", allowed_tool_names=sorted(visible))
    assert new_tools <= {schema["name"] for schema in assistant_schemas}
    from app.agent.plugins.loader import load_plugin_catalog
    plugin = load_plugin_catalog("guangdong").get("guangdong_monitoring_extras")
    assert plugin is not None
    assert new_tools <= set(plugin.manifest.tools.deferred)
    disabled = resolve_host_plugins(
        "assistant", {"guangdong_monitoring_extras": False}, project_id="guangdong", entry_id="monitoring")
    assert not new_tools & (set(disabled.enabled.resident_tools) | set(disabled.enabled.deferred_tools))
    combined = resolve_host_plugins("assistant", {}, project_id="guangdong")
    combined_visible = set(combined.enabled.resident_tools) | set(combined.enabled.deferred_tools)
    assert not new_tools & combined_visible
    combined_optional = resolve_host_plugins(
        "assistant", {"guangdong_monitoring_extras": True}, project_id="guangdong")
    optional_visible = (
        set(combined_optional.enabled.resident_tools) | set(combined_optional.enabled.deferred_tools)
    )
    assert new_tools <= optional_visible

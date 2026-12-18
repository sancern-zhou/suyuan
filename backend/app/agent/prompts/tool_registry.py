"""
工具注册表

定义多种 Agent 模式的有序工具白名单。

⚠️ 重要说明：
- 工具参数和描述由原生 tool schema 提供（function_schema）
- 系统提示词不再重复注入工具目录
- 此文件仅定义各模式可用工具；列表顺序即展示/提示顺序
"""

from dataclasses import dataclass
from typing import Dict, FrozenSet, Iterable, List, Optional

# 工具实现可由显式后端工作流继续使用，但不得向任何 Agent 暴露。
AGENT_HIDDEN_TOOL_NAMES = frozenset({
    "aggregate_data",
    "calculate_pmf", "calculate_pm_pmf", "calculate_vocs_pmf",
    "analyze_trajectory_sources",
    "calculate_reconstruction", "calculate_carbon", "calculate_soluble",
    "calculate_crustal", "calculate_trace", "predict_air_quality",
    "generate_map",
    "get_vocs_data", "get_pm25_ionic", "get_pm25_carbon", "get_pm25_crustal",
})

# ========================================
# 工具有序白名单（仅包含工具名称）
# ========================================

# Project manifests may append tools to a mode without changing the shared
# baseline.  The shared registry itself contains no project data-source names.
PROJECT_SCOPED_TOOL_NAMES = frozenset()

# Registered for internal orchestration and maintenance only. These tools must
# never be published in an Agent mode, including project-defined modes.
AGENT_INTERNAL_TOOL_NAMES = frozenset({
    "render_report_package",
    "validate_report_package",
})

# ===== 助手模式工具 =====
OFFICE_TOOL_NAMES = [
    "list_session_resources",
    "read_session_resource",
    "publish_session_file",
    # 轻量办公：搜索、阅读、编辑文档和生成 HTML 结果。
    "list_directory",
    "search_files",
    "read_file",
    "read_data",
    "write_file",
    "edit_file",
    "grep",
    "create_html_artifact",
    # 轻量数据计算与网页检索抓取。
    "execute_python",
    "web_search",
    "web_fetch",
    # PPTX/文档交付的渲染级验收（QA 闭环，见技能 pptx_authoring/docx_authoring/xlsx_authoring）。
    "validate_pptx",
    "validate_office",
    # 任务调度、技能目录和重型工作空间委托。
    "list_skills",
    "view_skill",
]

# ===== 幻灯片模式工具（技能路线：pptx_authoring + execute_python + validate_pptx 闭环） =====
PPT_TOOL_NAMES = [
    "list_session_resources",
    "read_session_resource",
    "publish_session_file",
    # 自由创作技能与渲染验收闭环
    "list_skills",
    "view_skill",
    "validate_pptx",
    # 文件读取与代码迭代
    "read_file",
    "read_data",
    "write_file",
    "edit_file",
    "grep",
    "list_directory",
    "search_files",
    # 图表、图片检查和必要计算
    "create_business_chart",
    "execute_python",
    # 用户材料、知识库与外部资料
    "knowledge_qa_workflow",
    "knowledge_document_reader",
    "web_search",
    "web_fetch",
    "browser",
    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",
]

# ===== 专家模式工具 =====
EXPERT_TOOL_NAMES = [
    "run_agent_workflow",
    "call_sub_agent",
    "list_session_resources",
    "publish_session_file",
    # 知识库检索与命中文档上下文阅读
    "knowledge_qa_workflow",
    "knowledge_document_reader",
    # 数据查询工具
    "get_vocs_data",
    "get_pm25_ionic",
    "get_pm25_carbon",
    "get_pm25_crustal",
    "get_weather_forecast",
    "get_observed_meteorology",
    "get_platform_weather_image",
    "query_xcai_city_history",
    "execute_sql_query",
    # 分析工具
    "meteorological_trajectory_analysis",
    # 可视化
    "create_business_chart",
    "execute_echarts_python",
    # 代码执行
    "execute_python",
    # 文件操作
    "read_file",
    "read_data",
    "write_file",
    "edit_file",
    "grep",
    "list_directory",
    "search_files",
    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",
]

# ===== 气象专家模式工具（报告 DAG 子专家，精简配置） =====
# 只保留气象研判必需工具；污染物/组分工具不进入本白名单。
EXPERT_METEOROLOGY_TOOL_NAMES = [
    "list_session_resources",
    "publish_session_file",
    # 上游产物复用与中间产物落地
    "read_file",
    "read_data",
    "write_file",
    # 长期记忆维护（MEMORY.md）
    "edit_file",
    # 气象数据
    "get_observed_meteorology",
    "get_weather_forecast",
    "get_current_weather",
    "get_platform_weather_image",
    # 输送分析
    "meteorological_trajectory_analysis",
    "resolve_station_geo",
    "execute_sql_query",
    # 计算与绘图
    "execute_python",
    "create_business_chart",
]

# ===== 常规分析专家模式工具（报告 DAG 子专家，精简配置） =====
# 只保留监测数据研判必需工具；气象/轨迹工具不进入本白名单。
# 注意：组分数据工具（get_vocs_data 等）在 AGENT_HIDDEN_TOOL_NAMES 中，不对 Agent 暴露。
EXPERT_ANALYSIS_TOOL_NAMES = [
    "list_session_resources",
    "publish_session_file",
    # 上游产物复用与中间产物落地
    "read_file",
    "read_data",
    "write_file",
    # 长期记忆维护（MEMORY.md）
    "edit_file",
    # 监测数据
    "query_xcai_city_history",
    # 【暂时下线 2026-10-27】query_national_city_air_quality 不对 Agent 暴露
    "execute_sql_query",
    # 计算与可视化
    "execute_python",
    "create_business_chart",
]

# ===== 问数模式工具 =====
QUERY_TOOL_NAMES = [
    "run_agent_workflow",
    "call_sub_agent",
    "list_session_resources",
    "publish_session_file",
    # === 源码查看工具 ===
    "grep",
    "read_file",
    "read_data",
    "write_file",
    "edit_file",
    "list_directory",
    "search_files",
    # === 参数化查询工具 ===
    "get_vocs_data",
    "get_pm25_ionic",
    "get_pm25_carbon",
    "get_pm25_crustal",
    "get_weather_data",
    "get_observed_meteorology",
    "get_weather_forecast",
    "get_current_weather",
    "query_xcai_city_history",
    "execute_sql_query",
    "knowledge_graph_query",
    "resolve_station_geo",
    # === 全国省份空气质量查询 ===
    "query_national_province_air_quality",
    # 【暂时下线 2026-10-27】query_national_city_air_quality 不对 Agent 暴露
    # === Agentic GIS 视觉交互工具 ===
    "resolve_map_data_asset",
    "create_map_point_asset",
    "spatial_analysis",
    "spatial_interpolation",
    "visual_interaction",
    "get_map_program_receipt",
    "wait_map_program_receipt",
    # === 数值计算工具 ===
    "execute_python",
    # === 图表生成工具 ===
    "create_business_chart",
    "execute_echarts_python",
    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",
]

# ===== 报告 DAG 问数子模式工具（精简配置，核心取数集） =====
# 常规空气质量监测问数：只保留监测历史取数与核算必需工具；
# 气象/预报/轨迹工具不进入本白名单。
QUERY_MONITORING_TOOL_NAMES = [
    "list_session_resources",
    "read_session_resource",
    "publish_session_file",
    # 上游产物复用与中间产物落地（read_file 不进问数流程：
    # 质检/合并用 execute_python，读上游结果用 read_session_resource）
    "write_file",
    # 监测数据取数（目录解析工具与中台工具成对配置，服务乡镇站编码链路；
    # 综合兜底模式同样保留）
    "query_xcai_city_history",
    "execute_sql_query",
    "execute_crawler_sql_query",
    "execute_postgres_sql_query",
    "query_airdata_platform",
    "airdata_calc_report_summary",
    # 【暂时下线 2026-10-27】query_national_city_air_quality 不对 Agent 暴露
    # 可选归一化计算
    "execute_python",
]

# 气象与空气质量预报问数：只保留气象实况/预报与预报产品取数必需工具；
# 监测历史统计工具不进入本白名单。
QUERY_FORECAST_TOOL_NAMES = [
    "list_session_resources",
    "read_session_resource",
    "publish_session_file",
    # 上游产物复用与中间产物落地（read_file 不进问数流程，同上）
    "write_file",
    # 气象实况与预报取数
    "get_weather_data",
    "get_current_weather",
    "get_weather_forecast",
    # 空气质量预报产品与站点定位
    "query_airdata_platform",
    "resolve_station_geo",
    "execute_postgres_sql_query",
    # 可选归一化计算
    "execute_python",
]

# 站点层级监测问数：国控站走采集库 SQL（Station 表即站点目录）；乡镇站/中台口径
# 走"目录解析编码 → 中台查询"（编码不可猜，必要串行），目录工具与中台工具成对配置。
QUERY_MONITORING_STATION_TOOL_NAMES = [
    # 站点层级取数（采集库 StationHour/StationDay/Station）
    "execute_crawler_sql_query",
    # 乡镇站/中台口径链路（若项目提供站点目录工具，先解析编码，再查询）
    "query_airdata_platform",
    # 可选归一化计算
    "execute_python",
]

# 城市层级监测问数：城市小时/日/年均值 + SQL Server 城市发布历史 + 中台接口；
# 站点层级表不进入本白名单（工具内仍可查，由阶段提示约束表层级）。
QUERY_MONITORING_CITY_TOOL_NAMES = [
    "query_xcai_city_history",
    "execute_sql_query",
    "execute_crawler_sql_query",
    "execute_postgres_sql_query",
    "query_airdata_platform",
    "airdata_calc_report_summary",
    # 【暂时下线 2026-10-27】query_national_city_air_quality 不对 Agent 暴露
    # 可选归一化计算
    "execute_python",
]
# ===== 知识问答模式工具 =====
# 知识库检索为主；按需读取已注册的会话资源，并用网页搜索/抓取补充知识库不足。
# 本地文件（代码、文档等）也是知识来源：只读四件套负责定位与阅读，
# 不给写能力（写入仍只保留 MEMORY.md 维护所需的 edit_file）。
KNOWLEDGE_TOOL_NAMES = [
    "knowledge_qa_workflow",
    "knowledge_document_reader",
    "knowledge_graph_query",
    "read_session_resource",
    "read_file",
    "read_data",
    "list_directory",
    "search_files",
    "grep",
    # 长期记忆维护（MEMORY.md）
    "edit_file",
    "web_search",
    "web_fetch",
    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",
]

# ===== 报告模式工具 =====
REPORT_TOOL_NAMES = [
    "list_session_resources",
    "read_session_resource",
    "publish_session_file",
    # 读取参考资料、报告草稿与记忆；编辑交付物与记忆，数据查询由 DAG 子节点完成
    "read_file",
    "read_data",
    "write_file",
    "edit_file",
    "grep",
    "list_directory",
    "search_files",
    "bash",
    "create_business_chart",
    "execute_python",
    "execute_echarts_python",
    # 报告产物收口
    "create_report_package",
    # 报告主 Agent 统一通过 DAG 委托子 Agent
    "run_agent_workflow",
]

# ===== 画板模式工具 =====
BOARD_TOOL_NAMES = [
    "list_session_resources",
    "publish_session_file",
    "read_file",
    "read_data",
    "edit_file",
    "create_drawio_board",
    "render_drawio_board_candidate",
    "accept_drawio_board_candidate",
    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",
]

# ===== 运维管理模式工具 =====
OPS_TOOL_NAMES = [
    "list_session_resources",
    "publish_session_file",
    # 技能发现与按需读取
    "list_skills",
    "view_skill",
    "read_file",
    "read_data",
    # 工单查询
    "ops_audit_fetch_dataset",
    "ops_audit_run_rules",
    "ops_audit_inspect",
    # 审核复盘（ops_audit_retrospective 技能 required_tools 声明）
    "ops_audit_reconcile_checklist",
    "ops_audit_retrospective_stats",
    "agent_case_library",
    "knowledge_graph_query",
    "execute_ops_sql_query",
    # 审核正式报告生成与验收
    "create_report_package",
    "publish_report",
    # 子 Agent 复核
    "call_sub_agent",
    # 代码执行
    "execute_python",
    # 文件操作
    "grep",
    "write_file",
    "edit_file",
    "list_directory",
    "search_files",
]

# ===== 知识库图谱编辑模式工具 =====
GRAPH_TOOL_NAMES = [
    "list_session_resources",
    "publish_session_file",
    "knowledge_graph_query",
    "knowledge_graph_build",
    "read_file",
    "read_data",
    "edit_file",
    "grep",
    "list_directory",
    "search_files",
    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",
]

# ===== 助手模式工具（Web / App / 社交渠道） =====
# 助手定位为面向环境监测分析和运维管理的智能体：没有人格，也不承载个人事管理
# （个人档案、提醒与后台计划、事项跟进、使用指导建议、主动通知）。
# 这些能力所属的工具不进本白名单，项目覆盖也无法恢复（见 get_tools_by_mode）。
# 个人记忆与其他模式同一套机制（只是按用户隔离）：常驻层 MEMORY.md 用 edit_file
# 维护；事实层只由后台整合器维护，记忆三件套不进任何交互面。
ASSISTANT_TOOL_NAMES = [
    "todo_read",
    "todo_write",
    "list_session_resources",
    "publish_session_file",
    "read_session_resource",
    "read_file",
    "read_data",
    "edit_file",
    "list_skills",
    "view_skill",
    # Delegation and durable task coordination.
    "call_sub_agent",
    "run_agent_workflow",
    "web_search",
    "web_fetch",
    # 委派运行管理与会话历史检索
    "manage_assistant_runs",
    "session_search",
    "ask_user_question",
    # 定时任务：创建、列表/详情/改/启停/删/立即执行/历史、结构化执行结论。
    # 归属由服务端会话目录解析（session_identity），不接受模型传入的用户身份。
    "create_scheduled_task",
    "manage_scheduled_tasks",
    "query_scheduled_task_results",
    # 长任务后台派发（不阻塞对话）与进度查询；spawn 的 Web 路径按服务端
    # 认证身份归属任务，wait_task 同键校验。
    "spawn",
    "wait_task",
    # 运行异常查询 query_runtime_anomalies 属定时任务工具配置（custom 任务按
    # tool_names 从全局注册表取工具），不进助手白名单。
]

# ===== 生态环境执法备考模式（微信专业场景） =====
ENFORCEMENT_EXAM_TOOL_NAMES = [
    "exam_practice",
    "generate_exam_bank",
    "knowledge_qa_workflow",
    "knowledge_document_reader",
    "web_search",
    "web_fetch",
    "schedule_task",
    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",
    # 长期记忆维护（MEMORY.md）：整合器只写事实层，常驻记忆契约要求会话 Agent
    # 自己用 edit_file 维护，缺它则 MEMORY.md 无任何写入方
    "edit_file",
]

# ===== 记忆整合器工具（后台专用） =====
MEMORY_CONSOLIDATOR_TOOL_NAMES = [
    "list_session_resources",
    # 文件操作（只保留读取和搜索）
    "read_file",
    "grep",
    # 记忆管理（核心工具）
    "remember_fact",
    "replace_memory",
    "remove_memory",
    "agent_case_library",
    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",
]

# ===== 会商专用模式工具 =====
DELIBERATION_METEOROLOGY_TOOL_NAMES = [
    "list_session_resources",
    "publish_session_file",
    "get_weather_forecast",
    "get_observed_meteorology",
    "meteorological_trajectory_analysis",
    "analyze_trajectory_sources",
    "todo_read",
    "todo_write",
    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",
]

DELIBERATION_MONITORING_TOOL_NAMES = [
    "list_session_resources",
    "publish_session_file",
    "execute_python",
    "todo_read",
    "todo_write",
    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",
]

DELIBERATION_CHEMISTRY_TOOL_NAMES = [
    "list_session_resources",
    "publish_session_file",
    "get_vocs_data",
    "get_pm25_ionic",
    "get_pm25_carbon",
    "get_pm25_crustal",
    "calculate_vocs_pmf",
    "calculate_reconstruction",
    "calculate_carbon",
    "calculate_soluble",
    "calculate_crustal",
    "calculate_trace",
    "execute_python",
    "todo_read",
    "todo_write",
    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",
]

DELIBERATION_REVIEWER_TOOL_NAMES = [
    "list_session_resources",
    "publish_session_file",
    "read_file",
    "read_data",
    "write_file",
    "edit_file",
    "grep",
    "list_directory",
    "search_files",
    "execute_python",
    "todo_read",
    "todo_write",
    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",
]

# ========================================
# 工具字典生成（向后兼容）
# ========================================


def _build_tool_dict(tool_names: Iterable[str]) -> Dict[str, str]:
    """
    将工具名称列表转换为字典格式（向后兼容）。
    字典保留插入顺序，因此列表顺序就是模式工具顺序。
    """
    names = [
        name
        for name in tool_names
        if name not in AGENT_HIDDEN_TOOL_NAMES and name not in AGENT_INTERNAL_TOOL_NAMES
    ]
    if "list_session_resources" in names and "read_session_resource" not in names:
        names.insert(names.index("list_session_resources") + 1, "read_session_resource")
    return {name: "" for name in names}


OFFICE_TOOLS = _build_tool_dict(OFFICE_TOOL_NAMES)
PPT_TOOLS = _build_tool_dict(PPT_TOOL_NAMES)
EXPERT_TOOLS = _build_tool_dict(EXPERT_TOOL_NAMES)
EXPERT_METEOROLOGY_TOOLS = _build_tool_dict(EXPERT_METEOROLOGY_TOOL_NAMES)
EXPERT_ANALYSIS_TOOLS = _build_tool_dict(EXPERT_ANALYSIS_TOOL_NAMES)
QUERY_MONITORING_TOOLS = _build_tool_dict(QUERY_MONITORING_TOOL_NAMES)
QUERY_MONITORING_STATION_TOOLS = _build_tool_dict(QUERY_MONITORING_STATION_TOOL_NAMES)
QUERY_MONITORING_CITY_TOOLS = _build_tool_dict(QUERY_MONITORING_CITY_TOOL_NAMES)
QUERY_FORECAST_TOOLS = _build_tool_dict(QUERY_FORECAST_TOOL_NAMES)
QUERY_TOOLS = _build_tool_dict(QUERY_TOOL_NAMES)
KNOWLEDGE_TOOLS = _build_tool_dict(KNOWLEDGE_TOOL_NAMES)
JIANGSU_QUERY_TOOLS = _build_tool_dict([
    "list_session_resources",
    "publish_session_file",
    "jiangsu_fetch_city_data",
    "jiangsu_fetch_district_data",
    "jiangsu_fetch_station_data",
    "jiangsu_fetch_station_directory",
    "jiangsu_query_statistics",
    "jiangsu_fetch_alarm_records",
    "get_weather_data",
    "get_weather_forecast",
    "get_current_weather",
    "get_observed_meteorology",
    "execute_sql_query",
    "create_business_chart",
    "execute_echarts_python",
    "execute_python",

    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",])
SMART_INSPECTION_TOOLS = _build_tool_dict([
    "jiangsu_smart_event_workspace",
    "jiangsu_query_operations_graph",
    "jiangsu_fetch_network_inspection_summary",
    "jiangsu_fetch_alarm_records",
    "jiangsu_fetch_auto_inspection",
    "jiangsu_fetch_station_alarm_logs",
    "jiangsu_fetch_station_environment_history",
    "jiangsu_fetch_station_directory",
    "jiangsu_fetch_qc_task_history",
    "jiangsu_fetch_qc_task_status",
    "jiangsu_fetch_qc_run_logs",
    "jiangsu_fetch_qc_monitoring_curve",
    "knowledge_graph_query",

    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",])
OPERATIONS_ANALYSIS_TOOLS = _build_tool_dict([
    "jiangsu_query_operations_graph",
    "jiangsu_fetch_attendance_records",
    "jiangsu_fetch_station_directory",
    "knowledge_graph_query",

    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",])
DEVICE_CONTROL_TOOLS = _build_tool_dict([
    "jiangsu_get_device_control_state",
    "jiangsu_prepare_device_control",
    "jiangsu_execute_device_control",
    "jiangsu_fetch_station_directory",
    "jiangsu_fetch_qc_task_history",
    "jiangsu_fetch_qc_task_status",
    "jiangsu_fetch_qc_run_logs",
    "jiangsu_fetch_qc_monitoring_curve",
    "jiangsu_query_operations_graph",
    "knowledge_graph_query",

    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",])
STATION_FAULT_DIAGNOSIS_TOOLS = _build_tool_dict([
    "jiangsu_smart_event_workspace",
    "knowledge_qa_workflow",
    "knowledge_document_reader",
    "jiangsu_fetch_station_data",
    "jiangsu_fetch_station_directory",
    "jiangsu_fetch_alarm_records",
    "jiangsu_fetch_station_alarm_logs",
    "jiangsu_fetch_fault_work_orders",
    "jiangsu_fetch_auto_inspection",
    "jiangsu_fetch_qc_task_history",
    "jiangsu_fetch_qc_task_status",
    "jiangsu_fetch_qc_run_logs",
    "jiangsu_fetch_qc_monitoring_curve",
    "jiangsu_query_operations_graph",
    "knowledge_graph_query",

    # 正式报告包（HTML/DOCX/QMD）生成
    "create_report_package",])
REPORT_TOOLS = _build_tool_dict(REPORT_TOOL_NAMES)
BOARD_TOOLS = _build_tool_dict(BOARD_TOOL_NAMES)
OPS_TOOLS = _build_tool_dict(OPS_TOOL_NAMES)
GRAPH_TOOLS = _build_tool_dict(GRAPH_TOOL_NAMES)
ASSISTANT_TOOLS = _build_tool_dict(ASSISTANT_TOOL_NAMES)
ENFORCEMENT_EXAM_TOOLS = _build_tool_dict(ENFORCEMENT_EXAM_TOOL_NAMES)
MEMORY_CONSOLIDATOR_TOOLS = _build_tool_dict(MEMORY_CONSOLIDATOR_TOOL_NAMES)
DELIBERATION_METEOROLOGY_TOOLS = _build_tool_dict(DELIBERATION_METEOROLOGY_TOOL_NAMES)
DELIBERATION_MONITORING_TOOLS = _build_tool_dict(DELIBERATION_MONITORING_TOOL_NAMES)
DELIBERATION_CHEMISTRY_TOOLS = _build_tool_dict(DELIBERATION_CHEMISTRY_TOOL_NAMES)
DELIBERATION_REVIEWER_TOOLS = _build_tool_dict(DELIBERATION_REVIEWER_TOOL_NAMES)

# Backward-compatible order aliases used by tests and older callers.
PPT_TOOL_ORDER = PPT_TOOL_NAMES
EXPERT_TOOL_ORDER = EXPERT_TOOL_NAMES
QUERY_TOOL_ORDER = QUERY_TOOL_NAMES
KNOWLEDGE_TOOL_ORDER = KNOWLEDGE_TOOL_NAMES
REPORT_TOOL_ORDER = REPORT_TOOL_NAMES
BOARD_TOOL_ORDER = BOARD_TOOL_NAMES
OPS_TOOL_ORDER = OPS_TOOL_NAMES
GRAPH_TOOL_ORDER = GRAPH_TOOL_NAMES
ASSISTANT_TOOL_ORDER = ASSISTANT_TOOL_NAMES
ENFORCEMENT_EXAM_TOOL_ORDER = ENFORCEMENT_EXAM_TOOL_NAMES
MEMORY_CONSOLIDATOR_TOOL_ORDER = MEMORY_CONSOLIDATOR_TOOL_NAMES


# 用户可直接交互的一级模式允许向用户提出结构化问题；无人值守场景
# （定时任务、子代理）由 ask_user_question 工具自身护栏拒绝，无需在此区分。
INTERACTIVE_QUESTION_MODES = frozenset({
    "assistant", "office", "ppt", "expert", "query", "knowledge", "report", "board", "ops", "graph",
})


def get_tools_by_mode(mode: str) -> Dict[str, str]:
    """
    根据模式获取工具有序白名单。

    Args:
        mode: "assistant" | "ppt" | "expert" | "expert_meteorology" | "expert_analysis" | "query" | "query_monitoring" | "query_monitoring_station" | "query_monitoring_city" | "query_forecast" | "report" | "office" | "enforcement_exam" | "board" | "ops" | "memory_consolidator" | "deliberation_*"

    Returns:
        工具字典 {tool_name: ""}，key 顺序即工具顺序。
    """
    mode_mapping = {
        "office": OFFICE_TOOLS,
        "ppt": PPT_TOOLS,
        "expert": EXPERT_TOOLS,
        "expert_meteorology": EXPERT_METEOROLOGY_TOOLS,
        "expert_analysis": EXPERT_ANALYSIS_TOOLS,
        "query_monitoring": QUERY_MONITORING_TOOLS,
        "query_monitoring_station": QUERY_MONITORING_STATION_TOOLS,
        "query_monitoring_city": QUERY_MONITORING_CITY_TOOLS,
        "query_forecast": QUERY_FORECAST_TOOLS,
        "query": QUERY_TOOLS,
        "knowledge": KNOWLEDGE_TOOLS,
        "report": REPORT_TOOLS,
        "assistant": ASSISTANT_TOOLS,
        "enforcement_exam": ENFORCEMENT_EXAM_TOOLS,
        "board": BOARD_TOOLS,
        "ops": OPS_TOOLS,
        "graph": GRAPH_TOOLS,
        "memory_consolidator": MEMORY_CONSOLIDATOR_TOOLS,
        "deliberation_meteorology": DELIBERATION_METEOROLOGY_TOOLS,
        "deliberation_monitoring": DELIBERATION_MONITORING_TOOLS,
        "deliberation_chemistry": DELIBERATION_CHEMISTRY_TOOLS,
        "deliberation_reviewer": DELIBERATION_REVIEWER_TOOLS,
    }

    if mode == "social":
        raise ValueError("Unknown mode: social; use assistant")
    project_tool_names = _get_project_tool_names_by_mode(mode)
    if mode not in mode_mapping and project_tool_names is None:
        raise ValueError(f"Unknown mode: {mode}")

    question_modes = _interactive_question_modes()
    if project_tool_names is not None:
        # 项目全量接管模式同样获得交互提问工具（此前接管会让它静默丢失）。
        tool_names = list(project_tool_names)
        if mode in question_modes and "ask_user_question" not in tool_names:
            tool_names.append("ask_user_question")
    else:
        tool_names = list(mode_mapping[mode].keys())
        if mode in question_modes:
            tool_names.append("ask_user_question")
        extra_tool_names = _get_project_extra_tool_names_by_mode(mode)
        tool_names += [name for name in (extra_tool_names or []) if name not in tool_names]
    aliases = {"TodoRead": "todo_read", "TodoWrite": "todo_write"}
    tool_names = [aliases.get(name, name) for name in tool_names]
    if mode in {"assistant", "office"}:
        # Project overrides cannot restore professional executors to either role.
        role_tools = ASSISTANT_TOOL_NAMES if mode == "assistant" else OFFICE_TOOL_NAMES
        tool_names = list(dict.fromkeys([*tool_names, *role_tools]))
        tool_names = [name for name in tool_names if name in role_tools or name == "ask_user_question"]
    tools = _build_tool_dict(tool_names)

    disabled_tools = {aliases.get(name, name) for name in _get_project_disabled_tool_names()}
    if not disabled_tools:
        return tools
    return {name: description for name, description in tools.items() if name not in disabled_tools}


def _load_project_context():
    """Load the active project context; missing/broken manifests fail loudly."""
    from app.project_config.loader import load_project_context
    from config.settings import settings

    return load_project_context(settings.project_id)


def _project_tool_settings():
    """项目清单配置错误必须向上传递，避免意外放开共享白名单。"""
    from app.project_config.loader import ProjectConfigError

    try:
        context = _load_project_context()
    except ProjectConfigError:
        raise
    except Exception:
        return None
    return context.manifest.backend


def _get_project_tool_names_by_mode(mode: str) -> list[str] | None:
    backend = _project_tool_settings()
    return backend.agent_mode_tools.get(mode) if backend is not None else None


def _get_project_extra_tool_names_by_mode(mode: str) -> list[str]:
    backend = _project_tool_settings()
    return backend.agent_mode_extra_tools.get(mode, []) if backend is not None else []


def _get_project_disabled_tool_names() -> frozenset[str]:
    backend = _project_tool_settings()
    return frozenset(backend.disabled_tools) if backend is not None else frozenset()


def _interactive_question_modes() -> frozenset[str]:
    """Shared interactive modes plus project-declared scenario modes."""
    backend = _project_tool_settings()
    declared = getattr(backend, "interactive_question_modes", None) if backend is not None else None
    return INTERACTIVE_QUESTION_MODES | frozenset(
        str(mode).strip() for mode in declared or [] if str(mode).strip()
    )


def get_tool_order(mode: str) -> List[str]:
    """
    获取模式工具顺序。

    顺序直接由 get_tools_by_mode(mode) 的有序白名单派生，不再维护独立排序常量。
    """
    return list(get_tools_by_mode(mode).keys())


# ========================================
# Deferred Tools（tool_search 按需注入 schema）
# ========================================
# 参考 ZCode tool_search/deferred_tools 与江西 api_catalog 三件套
# （project/jiangxi-noise）：工具多的模式 opt-in 后，非核心工具以薄存根
# （name + description，参数契约不注入）常驻，模型经运行时注入的
# tool_search 工具按需取回完整 schema，调用后自动升级为全 schema 常驻。
# 与 describe_table/skill 正交：那两通道解决"单工具内容大"，本机制解决
# "模式工具数量多"（选型策略见 AGENTS.md「上下文注入选型策略」）。

# 永不存根：交付边界与交互工具必须全 schema 常驻（存根收益小、代价高）。
DEFERRED_NEVER_STUB_TOOL_NAMES = frozenset({
    "todo_read",
    "todo_write",
    "tool_search",
    "ask_user_question",
    "submit_result",
    "escalate",
    "report_finding",
})

# 共享模式 opt-in 表：mode -> always_on 工具名（全 schema 常驻）。
# 默认空 dict：任何模式未显式 opt-in 时本机制完全不介入（零行为变化）。
# 项目模式（含项目接管共享模式）经 project.yaml 的
# backend.agent_mode_deferred_tools 声明，项目声明优先于本表。
DEFERRED_TOOL_MODES: Dict[str, List[str]] = {}


@dataclass(frozen=True)
class DeferredToolConfig:
    """一个已 opt-in 模式的 deferred tools 配置。"""

    mode: str
    always_on: FrozenSet[str]


def resolve_deferred_tool_config(mode: str) -> Optional[DeferredToolConfig]:
    """解析模式的 deferred tools 配置；未 opt-in（或被全局开关关闭）返回 None。

    优先级：settings.agent_deferred_tools_enabled 全局缰绳 > 项目清单声明
    > 共享 DEFERRED_TOOL_MODES 表。清单加载失败按"未启用"处理——本机制
    是上下文优化而非安全边界，退化即回到全 schema 常驻的现状行为。
    """
    from config.settings import settings

    if not settings.agent_deferred_tools_enabled:
        return None
    always_on: Optional[List[str]] = None
    try:
        context = _load_project_context()
    except Exception:
        context = None
    if context is not None:
        declared = context.manifest.backend.agent_mode_deferred_tools.get(mode)
        if declared is not None:
            always_on = list(declared)
    if always_on is None:
        always_on = DEFERRED_TOOL_MODES.get(mode)
    if always_on is None:
        return None
    return DeferredToolConfig(mode=mode, always_on=frozenset(always_on))


def compute_deferred_tool_names(mode: str, config: DeferredToolConfig) -> FrozenSet[str]:
    """计算模式的存根化候选集：模式有效白名单 - always_on - 永不存根集合。

    白名单与运行时同源（get_tools_by_mode，含项目接管/追加/禁用），
    保证存根集合与 schema 组装看到的工具集合零漂移。
    """
    try:
        mode_names = set(get_tools_by_mode(mode).keys())
    except ValueError:
        return frozenset()
    return frozenset(
        name
        for name in mode_names
        if name not in config.always_on and name not in DEFERRED_NEVER_STUB_TOOL_NAMES
    )

"""
ReAct系统提示词构建器（多模式架构）

支持 assistant 助手主模式、office 办公子模式和 query、expert、report、ops 等专业模式。
"""

from typing import Literal, List, Optional
from .office_prompt import build_office_prompt
from .assistant_role_contract import ASSISTANT_MEDIA_CONTRACT, ASSISTANT_ROLE_CONTRACT
from .ppt_prompt import build_ppt_prompt
from .expert_prompt import build_expert_analysis_prompt, build_expert_meteorology_prompt, build_expert_prompt
from .query_prompt import build_query_prompt
from .query_data_prompt import (
    build_query_forecast_prompt,
    build_query_monitoring_city_prompt,
    build_query_monitoring_prompt,
    build_query_monitoring_station_prompt,
)
from app.agent.workflow.delegation import build_delegation_contract
from .knowledge_prompt import build_knowledge_prompt
from .report_prompt import build_report_prompt
from .assistant_prompt import build_assistant_prompt
from .assistant_task_contract import ASSISTANT_TASK_CONTRACT
from .assistant_coaching_contract import ASSISTANT_COACHING_CONTRACT
from .board_prompt import build_board_prompt
from .ops_prompt import build_ops_prompt
from .graph_prompt import build_graph_prompt
from .enforcement_exam_prompt import build_enforcement_exam_prompt
from .custom_prompt import build_custom_prompt
from .project_prompt import (
    load_project_audience_contract,
    load_project_mode_prompt,
    load_project_prompt_switches,
)
from app.utils.path_config import format_agent_path, resolve_agent_path
from .deliberation_prompt import (
    build_deliberation_chemistry_prompt,
    build_deliberation_meteorology_prompt,
    build_deliberation_monitoring_prompt,
    build_deliberation_reviewer_prompt,
)
from .tool_registry import get_tools_by_mode
from .data_source_map import render_data_source_map
import structlog

logger = structlog.get_logger()

FILESYSTEM_PATH_CONTRACT = (
    "## 文件系统路径约定\n"
    "所有工具的相对文件系统路径统一以 suyuan 项目根目录为基准；"
    "backend 内的相对路径必须包含 `backend/` 前缀。工具返回的项目内相对路径也遵循同一格式。"
    "报告包内 `assets/...` 等内部逻辑路径不属于文件系统路径。"
    "生成工具返回的 `file_path` 是真实归档路径，产物会自动登记到会话资源目录；"
    "必须原样复用该路径或使用会话资源 ID，禁止自行拼接 `sessions/...` 路径，"
    "也禁止对已自动发布的产物重复发布。"
)

MANUAL_FEEDBACK_CONTRACT = (
    "## 人工意见反馈与经验沉淀\n"
    "用户在任务进行中或结束后提出的人工意见（纠正、补充、偏好、审核判定等）优先按其指向调整并继续当前任务，"
    "不重复要求用户确认已提交的条目。任务完成后主动总结本次可复用的经验；"
    "把稳定、长期有用的内容主动维护进对应模式的长期记忆，一次性任务细节不进入长期记忆。\n"
)

# 共享中性默认：不点名任何项目地名。项目受众在 projects/<id> 的
# audience_contract_file 中声明（如广东=广东省、许昌=许昌市）——共享层
# 曾写死"许昌市"，导致广东部署的子 Agent 在交付摘要里把广东数据标成
# "许昌市气象实况"且通过结构化校验。
AUDIENCE_CONTRACT = (
    "## 用户面向与表达约定\n"
    "本系统面向的用户是生态环境管理部门的用户（如局领导、科室与二级机构管理人员、执法人员、监测和业务人员）。"
    "回复前先根据对话上下文判断用户角色，按角色组织输出的详略与侧重点：面向领导侧重结论、态势判断与决策建议；"
    "面向业务人员侧重数据明细、过程分析与办理建议。\n"
    "日常业务与办公输出使用用户能理解的业务语言，不直接输出内部接口名称、工具名、字段名、表结构或技术参数；"
    "用户明确询问代码、接口、部署、系统机制等技术问题时，允许使用函数名、接口、字段、代码片段及项目相对路径和行号作为依据，仍不得披露密钥或凭据；"
    "确需引用相关数据时，必须转换为业务术语和指标中文名称并说明其业务含义。"
)


AIR_QUALITY_STANDARD_TRANSITION_CONTRACT = (
    "## 环境空气质量标准过渡实施阶段（2026年3月1日—2030年12月31日）\n"
    "全国统一执行过渡阶段污染物浓度限值。二类区（人群活动区域）PM10年平均浓度由原标准70μg/m³收严为60μg/m³、"
    "日平均浓度由原标准150μg/m³收严为120μg/m³；PM2.5年平均浓度由原标准35μg/m³收严为30μg/m³、"
    "日平均浓度由原标准75μg/m³收严为60μg/m³。"
    "达标评价与超标判断按过渡阶段限值执行，涉及逐年比较时注意限值变更时点（2026年3月1日起）。"
)


AIR_QUALITY_COMPOSITE_INDEX_CONTRACT = (
    "## 空气质量综合指数计算口径\n"
    "综合指数按 HJ 663-2026 新标准加权计算：先算各污染物单项指数 Ii = Ci / Si（Ci 为评价时段浓度，"
    "Si 取年均标准限值，CO 单位 mg/m³），再按权重加权求和："
    "综合指数 = 3×I(PM2.5) + 2×I(O3-8h) + 2×I(NO2) + 1×I(PM10) + 1×I(SO2) + 1×I(CO)。"
    "年均标准限值：PM2.5 30、PM10 60、SO2 60、NO2 40、O3-8h 160（μg/m³），CO 4 mg/m³。"
    "按 HJ 663-2013 旧标准计算时，各污染物权重均为 1，即综合指数 = ΣIi。"
    "综合指数越低表示空气质量越好；引用综合指数时必须注明采用新标准加权还是旧标准等权口径，不得混用。"
    "\n### 数值修约规范\n"
    "统一按 GB/T 8170-2008 四舍六入五成双（银行家舍入）处理，不得改用普通四舍五入。"
    "污染物浓度：原始/日数据 PM2.5、PM10、SO2、NO2、O3 取整，CO 保留1位；"
    "统计值（月/季/年及百分位）六项均保留1位、CO 保留2位，旧标准统计值除 CO 保留1位外均取整；"
    "对外最终输出 PM2.5、CO 保留1位，其余取整。"
    "空气质量分指数 IAQI 按 HJ 633 向上取整，AQI = max(IAQI) 同样向上取整；"
    "单项质量指数 Ii = Ci/Si 保留3位；综合指数按单项指数3位加权求和后保留3位。"
    "上述修约全部由固定计算流程完成，调用方不得自行提前修约；浓度输入小数位少于修约要求时直接报错，"
    "应改用未修约的原始/统计值，不得补零或先自行修约。"
)

# 综合指数加权口径只在取数/研判/成稿模式生效，避免污染办公、助手等无关模式。
AIR_QUALITY_COMPOSITE_INDEX_MODES = {"query", "expert", "report"}


def _with_platform_contracts(mode: str, prompt: str) -> str:
    # 受众契约按项目解析；项目未声明时回退共享中性默认。解析失败按配置
    # 错误抛出（与 mode_prompt_files 同策略）：配了文件但缺失属于部署错误。
    audience = load_project_audience_contract() or AUDIENCE_CONTRACT
    _, air_quality_transition = load_project_prompt_switches()
    sections = [prompt.rstrip(), audience]
    if air_quality_transition:
        sections.append(AIR_QUALITY_STANDARD_TRANSITION_CONTRACT)
        if mode in AIR_QUALITY_COMPOSITE_INDEX_MODES:
            sections.append(AIR_QUALITY_COMPOSITE_INDEX_CONTRACT)
    sections.extend([FILESYSTEM_PATH_CONTRACT, MANUAL_FEEDBACK_CONTRACT])
    return "\n\n".join(sections).rstrip()


def _with_memory_file_contract(prompt: str, memory_file_path: Optional[str]) -> str:
    if not memory_file_path:
        return prompt
    return (
        f"{prompt.rstrip()}\n\n"
        "## 长期记忆（两层定位，不得混淆）\n"
        f"- 常驻长期记忆 `MEMORY.md`：路径 `{memory_file_path}`，每次会话全量注入。"
        "由你主动维护：用户明确要求记住、纠正长期偏好，或形成可跨会话复用的稳定口径/规则/方法时，"
        "直接在该文件中增、改、删条目；保持精炼，只留长期有效的信息，过时内容及时删除。\n"
        "- 事实层记忆 `facts/*.md`：由后台整合器自动维护，带来源、适用条件和有效期，过期自动遗忘。"
        "上下文中的\"已整理事实索引\"是其只读清单：需要核实时沿索引链接读取原文；"
        "不要直接编辑 facts 文件，也不要把事实批量回写到 MEMORY.md。\n"
        "- 两层分工：MEMORY.md 放你确认长期有效的规则与偏好；一次性的、时间敏感的、待观察的信息交给事实层，"
        "不要写入 MEMORY.md。\n"
        "- 仅可操作本模式的 MEMORY.md 路径，不得读取或修改其他模式的记忆文件。"
    )

AgentMode = Literal[
    "assistant",
    "office",
    "ppt",
    "expert",
    "expert_meteorology",
    "expert_analysis",
    "query",
    "query_monitoring",
    "query_monitoring_station",
    "query_monitoring_city",
    "query_forecast",
    "knowledge",
    "report",
    "enforcement_exam",
    "board",
    "ops",
    "graph",
    "custom",
    "memory_consolidator",
    "deliberation_meteorology",
    "deliberation_monitoring",
    "deliberation_chemistry",
    "deliberation_reviewer",
]


# 数据源地图对取数/研判/编排模式生效；纯产出型模式（ppt/board 等）不需要。
DATA_SOURCE_MAP_MODES = {"query", "query_monitoring", "query_monitoring_station", "query_monitoring_city", "query_forecast", "expert", "expert_meteorology", "expert_analysis", "report"}


def _with_data_source_map(prompt: str, mode: str) -> str:
    if mode not in DATA_SOURCE_MAP_MODES:
        return prompt
    data_source_map_enabled, _ = load_project_prompt_switches()
    if not data_source_map_enabled:
        return prompt
    source_map = render_data_source_map()
    if not source_map:
        return prompt
    return f"{prompt.rstrip()}\n\n{source_map}".rstrip() + "\n"


def build_react_system_prompt(
    mode: AgentMode,
    *args,
    **kwargs,
) -> str:
    """构建模式系统提示词，并按模式追加数据源地图（若 registry 已配置）。"""
    prompt = _build_react_system_prompt(mode, *args, **kwargs)
    return _with_data_source_map(prompt, str(mode))


def _build_react_system_prompt(
    mode: AgentMode,
    available_tools: Optional[List[str]] = None,
    user_preferences: Optional[dict] = None,
    memory_file_path: Optional[str] = None,
    soul_file_path: Optional[str] = None,  # ✅ 新增：soul.md 文件路径
    user_file_path: Optional[str] = None,  # ✅ 新增：USER.md 文件路径
    heartbeat_file_path: Optional[str] = None,  # ✅ 新增：HEARTBEAT.md 文件路径
    memory_context: Optional[str] = None,  # ✅ 记忆上下文内容（MEMORY.md）
    soul_context: Optional[str] = None,  # ✅ 新增：soul.md 内容（助理灵魂档案）
    user_context: Optional[str] = None,  # ✅ 新增：用户上下文内容（USER.md）
    heartbeat_context: Optional[str] = None,  # ✅ 新增：HEARTBEAT.md 当前内容
    backend_host: Optional[str] = None,  # ✅ 新增：网关地址（仅助手模式使用）
    board_context: Optional[dict] = None,  # 画板模式 draw.io 上下文
) -> str:
    """
    构建ReAct系统提示词（多模式架构）

    Args:
        mode: Agent模式 ("assistant" | "ppt" | "expert" | "query" | "report" | "office" | "ops")
        available_tools: 可用工具列表（如果为None，自动加载该模式的所有工具）
        user_preferences: 用户偏好配置（仅助手模式使用）
        memory_file_path: 用户记忆文件路径（仅助手模式使用）
        soul_file_path: soul.md 文件路径（仅助手模式使用）
        user_file_path: USER.md 文件路径（仅助手模式使用）
        heartbeat_file_path: HEARTBEAT.md 文件路径（仅助手模式使用）
        memory_context: 记忆上下文内容（从快照获取，直接注入到系统提示词）
        soul_context: soul.md 内容（助理灵魂档案，仅助手模式使用）
        user_context: 用户上下文内容（从USER.md获取，仅助手模式使用）
        heartbeat_context: HEARTBEAT.md 当前内容（仅助手模式使用）
        backend_host: 网关地址（仅助手模式使用，优先使用API_BASE_URL配置，用于生成公网分享链接）

    Returns:
        系统提示词字符串
    """
    if memory_file_path:
        memory_file_path = format_agent_path(resolve_agent_path(memory_file_path))

    # 如果未指定工具，加载该模式的默认工具
    if available_tools is None and mode != "custom":
        tools_dict = get_tools_by_mode(mode)
        available_tools = list(tools_dict.keys())

    # 过滤：只保留该模式支持的工具
    if mode == "custom":
        filtered_tools = list(available_tools or [])
    else:
        mode_tools = get_tools_by_mode(mode)
        filtered_tools = [t for t in available_tools if t in mode_tools]

    logger.info(
        "building_prompt",
        mode=mode,
        tool_count=len(filtered_tools),
        has_user_preferences=user_preferences is not None,
        memory_file_path=memory_file_path,
        soul_file_path=soul_file_path,  # ✅ 新增日志
        user_file_path=user_file_path,  # ✅ 新增日志
        has_memory_context=memory_context is not None,
        has_soul_context=soul_context is not None,  # ✅ 新增日志
        has_user_context=user_context is not None,  # ✅ 新增日志
        has_heartbeat_context=heartbeat_context is not None,
        has_board_context=board_context is not None,
    )

    task_contract = ASSISTANT_TASK_CONTRACT if mode == "assistant" and "manage_assistant_tasks" in filtered_tools else ""
    if mode == "assistant" and "manage_assistant_coaching" in filtered_tools:
        task_contract += ASSISTANT_COACHING_CONTRACT
    if mode == "assistant":
        task_contract += ASSISTANT_ROLE_CONTRACT + ASSISTANT_MEDIA_CONTRACT
    project_prompt = load_project_mode_prompt(mode)
    if project_prompt is not None:
        return _with_platform_contracts(mode,
            (project_prompt if mode == "assistant" else _with_memory_file_contract(project_prompt, memory_file_path)) + task_contract
            + build_delegation_contract(mode, filtered_tools)
        )

    # 根据模式构建Prompt（✅ 统一传递所有路径和上下文）
    if mode == "custom":
        return _with_platform_contracts(mode, build_custom_prompt(filtered_tools))
    if mode == "office":
        return _with_platform_contracts(mode, build_office_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "ppt":
        return _with_platform_contracts(mode, build_ppt_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "expert":
        return _with_platform_contracts(mode, build_expert_prompt(filtered_tools, memory_context, memory_file_path)
                                        + build_delegation_contract(mode, filtered_tools))
    elif mode == "expert_meteorology":
        return _with_platform_contracts(mode, build_expert_meteorology_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "expert_analysis":
        return _with_platform_contracts(mode, build_expert_analysis_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "query":
        return _with_platform_contracts(mode, build_query_prompt(filtered_tools, memory_context, memory_file_path)
                                        + build_delegation_contract(mode, filtered_tools))
    elif mode == "query_monitoring":
        return _with_platform_contracts(mode, build_query_monitoring_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "query_monitoring_station":
        return _with_platform_contracts(mode, build_query_monitoring_station_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "query_monitoring_city":
        return _with_platform_contracts(mode, build_query_monitoring_city_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "query_forecast":
        return _with_platform_contracts(mode, build_query_forecast_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "knowledge":
        return _with_platform_contracts(mode, build_knowledge_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "report":
        return _with_platform_contracts(mode, build_report_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "assistant":
        return _with_platform_contracts(mode, build_assistant_prompt(
            filtered_tools,
            user_preferences,
            memory_file_path,
            soul_file_path,
            user_file_path,
            heartbeat_file_path,
            memory_context,
            soul_context,
            user_context,
            heartbeat_context,
            backend_host,
        ) + task_contract)
    elif mode == "enforcement_exam":
        return _with_platform_contracts(mode, build_enforcement_exam_prompt(
            filtered_tools,
            user_preferences=user_preferences,
            user_context=user_context,
        ))
    elif mode == "board":
        return _with_platform_contracts(mode, build_board_prompt(
            filtered_tools,
            memory_context,
            memory_file_path,
            board_context,
        ))
    elif mode == "ops":
        return _with_platform_contracts(mode, build_ops_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "graph":
        return _with_platform_contracts(mode, build_graph_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "deliberation_meteorology":
        return _with_platform_contracts(mode, build_deliberation_meteorology_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "deliberation_monitoring":
        return _with_platform_contracts(mode, build_deliberation_monitoring_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "deliberation_chemistry":
        return _with_platform_contracts(mode, build_deliberation_chemistry_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "deliberation_reviewer":
        return _with_platform_contracts(mode, build_deliberation_reviewer_prompt(filtered_tools, memory_context, memory_file_path))
    elif mode == "memory_consolidator":
        from .memory_consolidator_prompt import build_memory_consolidator_prompt
        return _with_platform_contracts(mode, build_memory_consolidator_prompt(filtered_tools))
    else:
        raise ValueError(f"Unknown mode: {mode}")


def estimate_token_count(prompt: str) -> int:
    """估算 Token 数量（CJK 感知）。

    公式 ceil((中文字符×2 + 其他字符) / 3)：中文字符按 2 个当量计、其余按 1 个，
    3 个当量 ≈ 1 token。此前 len/1.5 对纯中文偏差约 ±40%、对 JSON 工具 schema
    偏差更大，导致预算数字失真；新公式与主流分词器的中英混合表现对齐。
    """
    if not prompt:
        return 0
    cjk = sum(1 for ch in prompt if "\u4e00" <= ch <= "\u9fff")
    other = len(prompt) - cjk
    return -(-(cjk * 2 + other) // 3)

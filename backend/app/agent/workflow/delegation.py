"""Shared delegation boundaries for DAG and direct child calls."""

from __future__ import annotations

QUERY_CHILD_MODES = frozenset({
    "query_monitoring_station", "query_monitoring_city", "query_forecast",
    "query_component",
})
EXPERT_CHILD_MODES = QUERY_CHILD_MODES | frozenset({
    "expert_meteorology", "expert_analysis", "expert_component",
})
LEAF_MODES = EXPERT_CHILD_MODES | frozenset({"query_monitoring", "office"})
# DAG 只编排叶子 Agent：共享层=问数/专家精简子模式，项目层=child_modes()。
# office/knowledge/ppt/board（面向用户交付交互）与 ops（可再委派复核）不入 DAG：
# 办公由助手直接完成，其余按既有规则 call_sub_agent 单次委派。
DAG_LEAF_MODES = EXPERT_CHILD_MODES | frozenset({"query_monitoring"})
PARENT_CHILD_MODES = {
    "query": QUERY_CHILD_MODES,
    "expert": EXPERT_CHILD_MODES,
    "assistant": EXPERT_CHILD_MODES | frozenset({"office", "knowledge", "ppt", "board", "ops"}),
}
DELEGATION_TOOLS = frozenset({"call_sub_agent", "run_agent_workflow"})
PRIMARY_ONLY_MODES = frozenset({"query", "expert", "report"})


def dag_node_modes() -> list[str]:
    """DAG 叶节点取值：共享问数/专家精简子模式 + 项目工作流子模式（均为叶子）。"""
    from app.agent.workflow.project_policy import child_modes
    from app.agent.workflow.target_mode_contract import target_mode_values

    project = set(child_modes())
    return [mode for mode in target_mode_values() if mode in DAG_LEAF_MODES or mode in project]


def is_leaf_mode(mode: str) -> bool:
    from app.agent.workflow.project_policy import child_modes

    return mode in LEAF_MODES or mode in child_modes()


def assistant_sub_agent_mode_list() -> list[str] | None:
    """项目声明的助手单次委派白名单（保留声明顺序）；未声明返回 None。"""
    from app.agent.workflow.project_policy import active_backend

    declared = active_backend().assistant_sub_agent_modes
    return list(declared) if declared is not None else None


def assistant_sub_agent_modes() -> frozenset[str] | None:
    declared = assistant_sub_agent_mode_list()
    return frozenset(declared) if declared is not None else None


def delegation_error(parent_mode: str, target_modes: list[str], *, channel: str = "workflow") -> str | None:
    from app.agent.workflow.project_policy import child_modes, parent_policy

    if parent_mode == "social" or "social" in target_modes:
        return "social 模式已移除；助手主模式为 assistant，办公子模式为 office。"
    if "assistant" in target_modes:
        return "助手模式负责用户交互与协调，不作为子 Agent 调用。"
    primary_targets = sorted(set(target_modes) & PRIMARY_ONLY_MODES)
    if primary_targets:
        return (
            f"主模式 {', '.join(primary_targets)} 不允许作为子 Agent 调用；"
            "请按职责使用 query_monitoring_station、query_monitoring_city、query_forecast、query_component、"
            "expert_meteorology、expert_analysis、expert_component，当前父 Agent 负责整合与报告交付。"
        )
    if parent_mode == "assistant" and channel == "sub_agent":
        declared = assistant_sub_agent_modes()
        if declared is not None:
            # 项目把单次委派收敛到声明场景（白名单同时是授权而非仅过滤，可含
            # 项目主模式）。日常任务由助手直接完成、并行取证走 DAG，避免简单
            # 问题背上子 Agent 冷启动与父 Agent 两轮整合的固定开销。
            invalid = sorted(set(target_modes) - declared)
            if invalid:
                scope_text = (
                    f"单次委派仅限声明场景：{', '.join(sorted(declared))}"
                    if declared else "不开放单次委派"
                )
                return (
                    f"本部署助手{scope_text}；"
                    f"越界模式：{', '.join(invalid)}。"
                    "办公、取数、知识问答、专家分析与报告正文由助手直接完成，任务量大不是委派理由；"
                    "存在独立证据分支或先后依赖时使用 run_agent_workflow 编排叶子子 Agent。"
                )
            return None
    if channel == "workflow":
        # DAG 只编排叶子 Agent（call_sub_agent 的 _workflow_node 分支复用本通道
        # 校验，节点执行层同样被拦）。非叶子共享模式对一切父模式拒绝，避免
        # 文档/知识/幻灯片/画板/工单审核类任务绕道单节点 DAG。
        non_leaf = sorted(set(target_modes) - DAG_LEAF_MODES - set(child_modes()))
        if non_leaf:
            return (
                "DAG 只编排叶子 Agent（问数/专家精简子模式与项目工作流子模式）；"
                f"非叶子模式：{', '.join(non_leaf)}。"
                "办公文档任务由父 Agent 直接完成；知识问答、幻灯片、画板、工单审核"
                "按各自开放范围用 call_sub_agent 单次委派，不进 DAG。"
            )
    if "office" in target_modes and parent_mode != "assistant":
        return "office 是助手模式的办公子 Agent，仅允许由 assistant 助手委派。"
    if is_leaf_mode(parent_mode):
        return f"精简子 Agent {parent_mode} 只执行本节点任务，不支持再次委派或 DAG 编排。"
    project_policy = parent_policy(parent_mode)
    allowed = PARENT_CHILD_MODES.get(parent_mode)
    if project_policy:
        # 项目父策略叠加在共享父边界之上，不是替换：混合父（如 assistant，既有
        # 共享子模式又有项目工作流子模式）保留共享可委派集合；纯项目父
        # （PARENT_CHILD_MODES 无记录，如 operations_analysis）行为不变。
        allowed = set(project_policy.child_modes) | (allowed or set())
    project_targets = set(target_modes) & set(child_modes())
    if project_targets and project_policy is None:
        return "项目内部子 Agent 只允许由已配置的父模式委派。"
    if allowed is None:
        return None
    invalid = sorted(set(target_modes) - allowed)
    if invalid:
        return (
            f"{parent_mode} 父模式仅允许精简子 Agent：{', '.join(sorted(allowed))}；"
            f"越界模式：{', '.join(invalid)}。委派须保留父任务的地域、时间、指标与职责边界。"
        )
    return None


def build_delegation_contract(mode: str, available_tools: list[str]) -> str:
    """Include guidance only for an enabled parent, including project overrides."""
    from app.agent.workflow.project_policy import parent_policy

    if mode == "assistant":
        return ""  # Its coordinator contract is appended independently of project overrides.
    policy = parent_policy(mode)
    if policy and DELEGATION_TOOLS.intersection(available_tools):
        from app.agent.workflow.target_mode_contract import build_target_mode_contract

        # 纯项目父模式（共享父边界无记录）：清单外共享子模式不可委派（delegation_error
        # 拒绝），契约只列项目 child_modes 且不携带共享大气路由规则，避免无关子模式与
        # 领域语义进入项目父上下文；混合父（如 assistant）保留共享+项目全量契约。
        contract_modes = None if mode in PARENT_CHILD_MODES else list(policy.child_modes)
        return (
            "\n\n## 项目内部工作流\n"
            "简单问题直接完成；只有独立问题、上下文隔离或明确依赖值得委派时才使用 DAG。"
            "同源同口径批量取数，已有资源优先复用；按独立问题拆分，不按城市或日期机械拆分。"
            "一个分析节点回答一个问题，goal 写明问题、范围和预期交付；"
            "需要结构化字段时按节点传 result_schema，结论、证据、缺口和所需图表一起交付。"
            "依赖使用 dependencies；已知分支使用 when；结束后仅对影响结论的缺口追加 extension，"
            "附 expected_revision、reason、nodes，复用已有成果，不固定增加全面复核节点。"
            "关键证据失败限制结论范围，缺失不等于零；父模式负责用户交互、整合及正式报告。"
            f"允许子模式：{', '.join(policy.child_modes)}。"
            f"并发最多 {policy.max_concurrency}，累计节点 {policy.max_nodes}、重试 {policy.max_retries}、"
            f"补图 {policy.max_extensions} 次，总时长 {policy.timeout_seconds} 秒。\n"
            + build_target_mode_contract(modes=contract_modes)
        )
    if mode not in PARENT_CHILD_MODES or not DELEGATION_TOOLS.intersection(available_tools):
        return ""
    # 2026-10-30：run_agent_workflow 在白名单时保留 DAG 契约（如许昌全量接管模式）；
    # 仅 call_sub_agent 的问数/专家父模式走精简委派契约，不引导 DAG 概念。
    dag_enabled = "run_agent_workflow" in available_tools
    sub_mode_map = (
        "站点数据使用 query_monitoring_station，城市数据与城市对比使用 query_monitoring_city，"
        "气象实况与预报数据使用 query_forecast，超站组分数据与组分站名录/组分类型"
        "（某城市有无组分站、哪些站有 VOCs/颗粒物组分监测能力）使用 query_component；"
    )
    if dag_enabled:
        common = (
            "\n\n## 精简子 Agent 与依赖工作流\n"
            "简单任务直接使用本模式工具完成。同源、同口径的多城市或多时段查询，"
            "能一次批量取数时优先批量查询，不按城市或日期机械拆成多个 Agent。"
            "需要独立专业处理、隔离较大上下文或存在明确依赖的子任务，且工作量值得委派时，"
            "使用 run_agent_workflow 按任务依赖并行执行；DAG 会增加模型调用与结果整合成本。"
            "一次性委托可使用 call_sub_agent；已有数据优先交给子 Agent 分析，不重复取数。"
            "每个节点保留用户的地域、时间范围、指标口径和交付要求，不通过委派扩大本模式职责。"
            + sub_mode_map +
            "跨层级拆成独立节点。"
            "有上游输入时填写 dependencies，复用 file_path 和资源引用；父 Agent 完成跨源合并、"
            "核算、最终回答及用户交互，同源数据由一个节点获取。"
            "精简子 Agent 工具集固定，不再次编排。\n"
            "检查节点结果中的 data_gaps，只有缺口影响结论且现有查询不能直接补齐时，"
            "才由父 Agent 决定补图：再次调用 run_agent_workflow，workflow 只传原 workflow_id，"
            "extension 传 expected_revision（使用上次返回的 revision）、reason 和新 nodes。"
            "新节点可依赖已完成节点；不得修改旧节点、重复已有任务或突破累计预算。\n"
            "已知条件用 when 控制分支，条件未满足的任务不启动；条件引用直接上游的结构化结果。"
            "辅助节点可设 required=false；下游显式 dependency_policy=allow_partial 才能消费部分成功结果。"
            "收到 partial 时按 delivery.gaps 交付已有成果并说明限制；关键证据失败不能形成完整结论。"
            "上游文件按真实内容读取，格式不用于推断证据完整性；口径、粒度、时间范围写进 goal 与 result_schema 字段描述，"
            "产物文件由子 Agent 在交付信封 deliverables 里回填真实路径。证据不足由子 Agent 声明，父 Agent 决定是否补图。\n"
        )
    else:
        common = (
            "\n\n## 精简子 Agent 委派\n"
            "简单任务直接使用本模式工具完成。同源、同口径的多城市或多时段查询，"
            "能一次批量取数时优先批量查询，不按城市或日期机械拆成多个 Agent。"
            "需要独立专业处理或隔离较大上下文的子任务，且工作量值得委派时，"
            "使用 call_sub_agent 委派子 Agent；相互独立的委派在同一条消息里并行发起，"
            "同时委派 2~4 个为宜，避免触发大模型并发限流，后一个委派的输入依赖前一个结果时才分轮发起。"
            "一次性委托即可，不构建 DAG；已有数据优先交给子 Agent 分析，不重复取数。"
            "每个委派保留用户的地域、时间范围、指标口径和交付要求，不通过委派扩大本模式职责。"
            + sub_mode_map +
            "跨层级拆成独立委派。"
            "goal 写明任务目标与具体参数，task_contract 固定范围与交付要求，"
            "已有上游产物在 context_str 提供 file_path 与资源引用；"
            "父 Agent 完成跨源合并、核算、最终回答及用户交互，同源数据由一个子 Agent 获取。"
            "精简子 Agent 工具集固定，不再次编排。\n"
            "检查子 Agent 返回中的 data_gaps，只有缺口影响结论且现有查询不能直接补齐时，"
            "才再发起一次定向 call_sub_agent 补齐，复用已有成果，不重复全面取数。\n"
        )
    if mode == "expert":
        return common + (
            "气象与输送研判使用 expert_meteorology，常规监测数据分析使用 expert_analysis，"
            "组分化学与源解析使用 expert_component；"
            "一个专家节点回答一个问题，goal 写明问题与范围，按节点需要填写 result_schema，交付结论、证据与缺口。"
            + ("取数节点与分析节点用 dependencies 连接；" if dag_enabled else "")
            + "跨领域归因和专业结论由专家父 Agent 整合。"
            "已有数据直接复用，当前精简专家不覆盖的组分或源解析任务由父 Agent 的专业工具完成。"
        )
    return common + "问数子节点仅负责数据事实与核算；问数父 Agent 保持统计、导出与展示职责。"

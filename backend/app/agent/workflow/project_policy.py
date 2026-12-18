"""Project-owned leaf capabilities and bounded workflow contracts."""

from copy import deepcopy


def active_backend():
    from app.project_config.loader import load_project_context
    from config.settings import settings

    return load_project_context(settings.project_id).manifest.backend


def child_modes():
    return active_backend().agent_workflow_modes


def parent_policy(mode):
    return active_backend().agent_workflow_parents.get(mode)


def scope_delegation_schema(schema, parent_mode):
    """Expose only the configured child roles to a project orchestrator."""
    policy = parent_policy(parent_mode)
    if policy is None:
        # 无项目父策略时枚举仍须与运行时 delegation_error 同集合：
        # - call_sub_agent：assistant 有声明白名单时只列声明场景；有共享父边界的
        #   父模式（query/expert）只列其精简子集合；其余父模式（ops 等复核用法）
        #   排除 assistant 专属 office 与项目工作流子模式（运行时同样拒绝）。
        # - DAG（run_agent_workflow）：只列当前父模式运行时可编排的叶子。有共享
        #   父边界时取该边界与叶子集合的交集；其余父模式排除项目工作流子模式
        #   （无父策略时运行时会拒绝项目子模式）。
        # 否则照全量枚举提交清单外目标会白跑一轮校验才知道边界。
        from app.agent.workflow.delegation import (
            DAG_LEAF_MODES,
            PARENT_CHILD_MODES,
            assistant_sub_agent_mode_list,
            is_leaf_mode,
        )
        from app.agent.workflow.target_mode_contract import target_mode_values

        schema = deepcopy(schema)
        registered = target_mode_values()
        allowed = PARENT_CHILD_MODES.get(parent_mode)
        if schema["name"] == "call_sub_agent":
            declared = assistant_sub_agent_mode_list() if parent_mode == "assistant" else None
            if is_leaf_mode(parent_mode):
                enum = []
            elif declared is not None:
                enum = list(declared)
            elif allowed is not None:
                enum = [mode for mode in registered if mode in allowed]
            else:
                excluded = {"office", *child_modes()}
                enum = [mode for mode in registered if mode not in excluded]
            schema["parameters"]["properties"]["target_mode"]["enum"] = enum
        else:
            if is_leaf_mode(parent_mode):
                enum = []
            elif allowed is not None:
                enum = [
                    mode for mode in registered
                    if mode in DAG_LEAF_MODES and mode in allowed
                ]
            else:
                excluded = set(child_modes())
                enum = [
                    mode for mode in registered
                    if mode in DAG_LEAF_MODES and mode not in excluded
                ]
            target = schema["parameters"]["properties"]["workflow"]["properties"]["nodes"]["items"]["properties"]["target_mode"]
            target["enum"] = enum
        return schema
    schema = deepcopy(schema)
    properties = schema["parameters"]["properties"]
    if schema["name"] == "call_sub_agent":
        target = properties["target_mode"]
    else:
        target = properties["workflow"]["properties"]["nodes"]["items"]["properties"]["target_mode"]
    from app.agent.workflow.delegation import DAG_LEAF_MODES, PARENT_CHILD_MODES, PRIMARY_ONLY_MODES

    is_direct_call = schema["name"] == "call_sub_agent"
    enabled_modes = [mode for mode in policy.child_modes if mode not in PRIMARY_ONLY_MODES]
    shared_children = PARENT_CHILD_MODES.get(parent_mode) or set()
    # 混合父模式（既有共享子模式又有项目子模式，如 assistant）：项目子模式在前，
    # 共享可委派子模式追加在后；纯项目父模式（共享父边界无记录）行为不变。
    # DAG 工具只追加共享叶子子模式：office/knowledge/ppt/board/ops 等非叶子共享
    # 模式不入编排（delegation_error workflow 通道同样拒绝）；call_sub_agent 保持
    # 共享全量，按既有规则单次委派。
    shared_for_schema = shared_children if is_direct_call else (shared_children & DAG_LEAF_MODES)
    for mode in sorted(shared_for_schema):
        if mode not in PRIMARY_ONLY_MODES and mode not in enabled_modes:
            enabled_modes.append(mode)
    if schema["name"] == "call_sub_agent" and parent_mode == "assistant":
        from app.agent.workflow.delegation import assistant_sub_agent_mode_list

        declared = assistant_sub_agent_mode_list()
        if declared is not None:
            # 单次委派收敛到项目声明的场景集合（可含项目主模式）；DAG 只编排叶子。
            enabled_modes = list(declared)
    target["enum"] = enabled_modes
    from app.agent.workflow.target_mode_contract import TARGET_MODE_CONTRACTS

    # 项目子模式契约优先，共享子模式回退共享契约表；两类条目分别是
    # pydantic 模型与 dict，字段读取统一在此收口。
    contracts = {**TARGET_MODE_CONTRACTS, **child_modes()}

    def _contract_field(mode: str, name: str) -> str:
        spec = contracts.get(mode)
        if spec is None:
            # 白名单可引入尚未写委派契约的项目主模式：不阻断助手 schema 装配，
            # 但必须留痕，由项目补 target_mode_contracts。
            import structlog

            structlog.get_logger().warning("delegation_contract_missing", mode=mode)
            return "项目声明的委派目标，职责与边界见该模式提示词"
        value = spec.get(name) if isinstance(spec, dict) else getattr(spec, name)
        return str(value).strip().rstrip("。")

    if shared_children and not is_direct_call:
        # 混合父模式（如 assistant）的 DAG 工具只收窄 enum：子模式定位与边界
        # 已在同父模式的 call_sub_agent 承载，双份注入属重复计费。
        # 但允许集合本身必须写进描述正文：模型编排读的是描述，enum 收窄不可见，
        # 否则照描述尾部全量契约目录提交清单外节点会白跑一轮校验（2026-12-07 莲花山
        # 案例中 DAG 连续按不可执行节点发起）。
        schema["description"] = (
            str(schema.get("description") or "").rstrip()
            + f"\n本部署 {parent_mode} 可编排的 DAG 叶节点 target_mode：{', '.join(enabled_modes)}；"
            "不在该集合内的节点提交即被拒绝。"
        )
        return schema

    # 一行制定位+边界：完整 scope/outputs 由子模式自身提示词承载，
    # 不再重复注入（此前同一段全文同时进 target 描述与工具描述，双份计费）。
    description = "\n".join(
        f"- {mode}：{_contract_field(mode, 'positioning')}"
        f"；边界：{_contract_field(mode, 'boundary')}"
        for mode in enabled_modes
    )
    target["description"] = description
    if shared_children:
        # 混合父模式保留原工具描述：后台委派、describe_mode 等委派语义仍是
        # 该父模式的主路径；goal 与按需 result_schema 承载具体任务要求。
        schema["description"] = (
            str(schema.get("description") or "").rstrip()
            + "\n项目子模式的 goal 只写目标与分工（问题、时间范围、区域、粒度），不定义字段、统计口径与交付形态；父侧整合并成稿，简单问题直接执行。"
        )
    else:
        schema["description"] = (
            "项目内部子 Agent 工作流：按独立问题分配任务，dependencies 复用共享资源，"
            "无依赖节点并行，已知条件用 when，首轮结束后仅对具体缺口使用 extension 补图。"
            "节点 goal 只写目标与分工（问题、时间范围、区域、粒度），不定义字段、统计口径与交付形态；"
            "仅在下游节点需机器可读消费或 when 路由要引用上游字段时传 result_schema。"
            "父 Agent 整合并成稿，简单问题直接执行。"
            f"允许子模式：{', '.join(enabled_modes)}。"
        )
    return schema


def prepare_node(node):
    """Apply project-owned execution limits and optional evidence requirements."""
    policy = child_modes().get(str(node.get("target_mode") or ""))
    if policy is None:
        return
    for field in ("max_iterations", "timeout_seconds"):
        limit = getattr(policy, field)
        if limit is None:
            # None 声明 = 不设步数上限（靠上下文压缩续跑），不注入也不钳制
            node.pop(field, None)
            continue
        node[field] = min(node.get(field) or limit, limit)
    node["iteration_cap"] = policy.max_iterations
    node["timeout_cap"] = policy.timeout_seconds
    if node.get("result_schema") or not policy.require_counter_evidence:
        return
    node["result_schema"] = {
        "type": "object",
        "required": ["findings", "evidence"],
        "properties": {
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["statement", "evidence_ids", "counter_evidence", "alternative_explanations"],
                    "properties": {
                        "statement": {"type": "string"},
                        "evidence_ids": {"type": "array", "items": {"type": "string"}},
                        "counter_evidence": {"type": "array", "items": {"type": "string"}},
                        "alternative_explanations": {"type": "array", "items": {"type": "string"}},
                    },
                },
            },
            "evidence": {"type": "array", "items": {"type": "object"}},
        },
        "x-evidence-references": True,
        "additionalProperties": True,
    }


def apply_workflow_limits(parent_mode, definition, max_concurrency):
    policy = parent_policy(parent_mode)
    if policy is None:
        return max_concurrency
    budget = dict(definition.get("budget") or {})
    for field in ("max_nodes", "max_retries", "max_extensions", "timeout_seconds"):
        limit = getattr(policy, field)
        budget[field] = min(budget.get(field, limit), limit)
    definition["budget"] = budget
    return min(max_concurrency, policy.max_concurrency)

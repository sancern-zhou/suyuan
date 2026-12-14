"""
调用子Agent的工具（双向通用）

功能：
- 助手Agent可以调用其他Agent处理任务
- Social Agent可以调用其他Agent进行数据查询和报告生成

Session支持：
- 支持session_id参数实现连续对话
- 不传session_id则创建新session并返回
- 传入session_id则继续已有对话
"""

from contextlib import nullcontext
import asyncio
import json
from typing import Dict, Any, Callable, Literal, Optional, List
import structlog
from datetime import datetime
import uuid

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.agent.session.session_manager import get_session_manager
from app.agent.session.models import Session
from app.utils.argument_coercion import coerce_bool_flag
from app.agent.session.workspace_routing import (
    build_workspace_approval_request,
    build_workspace_promotion,
)
from app.agent.selection_context import load_skill_selection
from app.agent.prompts.tool_registry import get_tools_by_mode
from app.agent.workflow.capabilities import MEMORY_EDIT_TOOL_NAMES, build_child_capability_policy
from app.agent.runtime.time_budget import NON_RETRYABLE_TERMINATIONS
from app.agent.workflow.delegation import is_leaf_mode, delegation_error
from app.agent.workflow import route_decisions

from app.agent.workflow.resource_handoff import (
    import_workflow_handles,
    result_resource_declarations,
    stored_resource_ref,
)
from app.agent.workflow.deliverable_validation import validate_deliverable_entries
from app.agent.workflow.target_mode_contract import (
    build_target_mode_contract,
    target_mode_values,
)
from app.agent.workflow.protocol import (
    build_result_envelope,
    extract_structured_result,
    strip_embedded_json_blocks,
    validate_result_schema,
)
from app.agent.workflow.runtime import WorkflowRuntime
from app.agent.workflow.actors import child_actor_registry
from app.agent.workflow.profiles import get_agent_profile, merge_denied_tools
from app.agent.workflow.background_tasks import background_task_registry
from app.utils.path_config import (
    format_agent_path,
    get_data_registry,
    is_path_within,
    resolve_agent_path,
)

logger = structlog.get_logger()

# 修复轮证据里 execute_python stdout 的保留长度。子 Agent 的计算结论在 stdout，
# 只回 summary（"执行成功"）等于没给证据，核验类节点会因此交出 verified_facts=0。
_REPAIR_STDOUT_CHARS = 800

# 获取全局session管理器
session_manager = get_session_manager()

# Child execution uses office and the registered professional leaf modes.
AgentMode = Literal[
    "office", "query", "query_monitoring", "query_monitoring_station", "query_monitoring_city", "query_forecast", "query_component", "report", "assistant", "expert",

    "expert_meteorology", "expert_analysis", "expert_component", "ops", "board", "ppt", "knowledge",
]

def _resolve_child_max_iterations(target_mode: str, requested: Optional[int]) -> Optional[int]:
    """子 Agent 迭代预算：默认不设上限（None，对齐 ZCode——靠上下文压缩续跑 +
    无进展熔断停机）；显式传值按原样生效（≥1，不再钳到 120）。"""
    if requested is None:
        return None
    return max(1, int(requested))


def ensure_structured_delivery_schema(target_mode: str, result_schema):
    """固定工作流叶子模式默认获得一个最小结构化交付通道。

    这些模式的 deliver 阶段会把工具清空到只剩 submit_result；具体业务字段由
    调用方的 result_schema 决定，不再强制统一专家任务书或证据字段。
    """
    if isinstance(result_schema, dict) and result_schema:
        return result_schema
    from app.agent.workflow.mode_workflows import get_mode_workflow

    if get_mode_workflow(str(target_mode)) is None:
        return result_schema
    return {"type": "object", "additionalProperties": True}


def build_escalation_tool(workflow_run, effective_task_id, tool_executor, observer):
    """工作流节点的升级提问工具构造；非工作流上下文返回 None。

    提问记录挂在父会话（用户所在会话）上，resolve API 按它校验归属。
    预算与超时取 settings（agent_escalation_max_per_node / timeout_seconds）。
    """
    if workflow_run is None or observer is None:
        return None
    from app.tools.agent_tools.escalate_tool import EscalateTool
    from config.settings import settings

    parent_session_id = (
        getattr(getattr(tool_executor, "memory_manager", None), "session_id", None)
        or getattr(tool_executor, "session_id", None)
    )
    return EscalateTool(
        session_id=parent_session_id,
        workflow_id=str(workflow_run.task_id),
        task_id=str(effective_task_id),
        on_escalation=observer,
        max_escalations=settings.agent_escalation_max_per_node,
        timeout_seconds=settings.agent_escalation_timeout_seconds,
    )


def build_finding_tool(effective_task_id, observer):
    """工作流节点的渐进发现上报工具构造；无观察者返回 None。"""
    if observer is None:
        return None
    from app.tools.agent_tools.report_finding_tool import ReportFindingTool

    return ReportFindingTool(task_id=str(effective_task_id), on_finding=observer)


class CallSubAgentTool(LLMTool):
    """
    调用子Agent的工具（双向通用）

    用法：
    - Social Agent调用站点取数子 Agent：call_sub_agent(target_mode="query_monitoring_station", ...)
    - 助手Agent调用其他Agent：call_sub_agent(target_mode="...", ...)
    """

    def get_function_schema(self):
        from copy import deepcopy

        schema = deepcopy(super().get_function_schema())
        target = schema["parameters"]["properties"]["target_mode"]
        target["enum"] = target_mode_values()
        target["description"] = build_target_mode_contract()
        return schema

    def __init__(
        self,
        memory_manager=None,  # ⚠️ 已弃用：不再传递 memory_manager 给子Agent
        llm_planner=None,
        tool_executor=None
    ):
        # 定义 function_schema（参考Hermes设计：分离goal和context）
        function_schema = {
            "name": "call_sub_agent",
            "description": (
                "把任务委派给一个专业子 Agent 模式执行，返回其结果与证据；继续旧会话需传 session_id。"
                "只用于重任务：目标模式具备当前会话没有的专业数据或执行能力（如工单审核、站点故障诊断），"
                "或需要独立上下文隔离大输出、长时后台执行。可委派目标以 target_mode 枚举为准，不在枚举里的任务不要委派。"
                "取数、图表、知识问答、文档阅读与制作、报告正文能直接做就直接做，不要为此委派。"
                "顺序多步骤或单件交付不需要 DAG；确需并行拆多个独立分支时用 run_agent_workflow。"
                "office 办公任务默认不自动复用无关旧子会话。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "target_mode": {
                        "type": "string",
                        "enum": target_mode_values(),
                        "description": "目标 Agent 模式。能力与工具边界：" + build_target_mode_contract(),
                    },
                    "describe_mode": {
                        "type": "string",
                        "description": (
                            "只读查询，不执行委派：传 'modes' 返回全部可委派子模式一行速查；"
                            "传具体模式名返回该模式完整契约（定位/能做/边界/产出/注意）。"
                        ),
                    },
                    "profile": {
                        "type": "string",
                        "enum": ["general-purpose", "orchestrator", "explore"],
                        "description": "子Agent能力 profile；默认按 target_mode 选择。",
                    },
                    # ✅ 新设计：goal（必需）- 原始任务描述
                    "goal": {
                        "type": "string",
                        "description": "任务目标，保留具体参数。"
                    },
                    # ✅ 新设计：context_str（可选）- 补充上下文
                    "context_str": {
                        "type": "string",
                        "description": "补充上下文。"
                    },
                    "context": {
                        "type": "string",
                        "description": "补充上下文（兼容旧调用，等同于 context_str）。"
                    },
                    # ✅ 新设计：workspace_path（可选）- 工作目录
                    "workspace_path": {
                        "type": "string",
                        "description": "工作目录路径，可选"
                    },
                    # ⚠️ 向后兼容：保留旧参数名
                    "task_description": {
                        "type": "string",
                        "description": "向后兼容，等同于goal"
                    },
                    "context_supplement": {
                        "type": "string",
                        "description": "向后兼容，等同于context_str"
                    },
                    "skill_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 1,
                        "description": "传递给子 Agent 的显式技能 ID，最多一个。"
                    },
                    "session_id": {
                        "type": "string",
                        "description": "子Agent会话ID；只有显式传入 session_id 才会复用旧会话。"
                    },
                    "force_new_session": {
                        "type": "boolean",
                        "description": "是否强制创建新会话；office 子会话未传 session_id 时默认创建新会话。"
                    },
                    "promote_to_workspace": {
                        "type": "boolean",
                        "description": "任务需要持续多轮编辑时，将子Agent会话升级为当前工作空间。适用于 board、ppt、report。"
                    },
                    "_force_isolated_session": {
                        "type": "boolean",
                        "description": "[内部使用] 并发调用时强制session隔离，避免多个子Agent共享同一个session"
                    },
                    "task_id": {
                        "type": "string",
                        "description": "本次工作流任务ID，用于结果追踪和恢复。"
                    },
                    "parent_task_id": {
                        "type": "string",
                        "description": "父任务ID，用于建立任务血缘。"
                    },
                    "task_contract": {
                        "type": "object",
                        "description": "结构化任务协议；子Agent必须按其中的范围、问题和交付要求执行。"
                    },
                    "mandate": {
                        "type": "object",
                        "description": "本次委派授权边界（阶段C）；子Agent超出边界的产出视为无效，范围不足时在结果的 scope/data_gaps 中声明限制，不得越界。",
                        "properties": {
                            "region": {"type": "string", "description": "地域范围"},
                            "time_range": {"type": "string", "description": "时间范围与统计口径"},
                            "metrics": {"type": "string", "description": "指标口径"},
                            "responsibility": {"type": "string", "description": "职责边界：做什么、不做什么"}
                        }
                    },
                    "result_schema": {
                        "type": "object",
                        "description": "子Agent最终结果的JSON Schema子集。提供后会解析并校验结构化结果。"
                    },
                    "repair_attempts": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 2,
                        "description": "结构化结果校验失败时的自动修复轮数，默认1，最多2轮。"
                    },
                    "max_iterations": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 120,
                        "description": "本次子 Agent 最大推理轮次；未指定时不设步数上限，靠上下文压缩续跑。",
                    },
                    "workflow_run_id": {
                        "type": "string",
                        "description": "可选的运行实例ID；用于恢复同一个工作流运行。"
                    },
                    "allowed_tool_names": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "子Agent允许使用的工具白名单。"
                    },
                    "denied_tool_names": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "子Agent禁止使用的工具黑名单。"
                    },
                    "allow_child_delegation": {
                        "type": "boolean",
                        "description": "是否允许子Agent继续调用子Agent；未指定时按 profile 决定，普通 profile 默认禁止。"
                    },
                    "deadline_at": {
                        "type": "string",
                        "description": "可选的工作流截止时间，ISO-8601 格式；超时后任务进入 cancelled。"
                    },
                    "run_in_background": {
                        "type": "boolean",
                        "description": (
                            "助手模式默认后台执行并返回 run_id。不要反复查询进度："
                            "需要等待时用 manage_assistant_runs action=get 传 wait_seconds（如 120）一次阻塞等待；"
                            "也可先做其他工作或给出阶段答复，委派完成后系统会自动注入结果。"
                            "显式传 false 同步等待结果。其他模式传 true 转入进程内后台。"
                        )
                    },
                    "background_task_id": {
                        "type": "string",
                        "description": "其他模式的进程内后台句柄；assistant 助手不要使用，改用 manage_assistant_runs。"
                    },
                    "cancel_background_task": {
                        "type": "boolean",
                        "description": "其他模式的进程内取消操作；assistant 助手通过 manage_assistant_runs 请求停止。"
                    }
                },
                "required": ["target_mode"]
            }
        }

        # 初始化基类
        super().__init__(
            name="call_sub_agent",
            description="调用另一个Agent模式作为子Agent执行任务",
            category=ToolCategory.QUERY,  # 归类为查询工具
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True  # ✅ 需要context来获取依赖
        )

        self.memory_manager = memory_manager
        self.llm_planner = llm_planner
        self.tool_executor = tool_executor

    async def execute(self, context: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        """Run a child Agent, optionally returning a background task handle."""
        describe_arg = kwargs.get("describe_mode")
        if isinstance(describe_arg, str) and describe_arg.strip():
            from app.agent.workflow.target_mode_contract import describe_target_mode

            contract_text = describe_target_mode(describe_arg)
            return {
                "status": "success",
                "success": True,
                "result": contract_text,
                "data": {"describe_mode": describe_arg.strip()},
                "metadata": {"schema_version": "workflow.v1", "generator": "call_sub_agent"},
                "summary": "子模式契约查询已返回",
            }
        self._record_route_decision(context, kwargs)
        if getattr(context, "runtime_mode", None) == "assistant":
            from app.social.assistant_runs import AssistantRunService, managed_delegation

            try:
                scope = managed_delegation.get()
                if scope is not None:
                    service, project, owner, record = scope
                    return await self._execute_foreground_as_subagent(
                        context=context, **service.child_arguments(project, owner, record, kwargs)
                    )
                return await AssistantRunService().launch(
                    context, self._execute_foreground_as_subagent, kwargs, kind="child"
                )
            except (ValueError, PermissionError) as exc:
                return {"success": False, "status": "failed", "error": str(exc)}
        background_task_id = kwargs.get("background_task_id")
        if background_task_id:
            record = (
                background_task_registry.cancel(background_task_id)
                if kwargs.get("cancel_background_task")
                else background_task_registry.get(background_task_id)
            )
            return {
                "status": "success" if record else "failed",
                "success": bool(record),
                "result": record or f"后台任务不存在: {background_task_id}",
                "data": {
                    "background_task": record,
                    "events": background_task_registry.events(task_id=background_task_id),
                } if record else {},
                "metadata": {"schema_version": "workflow.v1", "generator": "call_sub_agent"},
                "summary": "后台任务状态已返回" if record else "后台任务不存在",
            }
        if not kwargs.get("target_mode"):
            return {
                "status": "failed",
                "success": False,
                "result": "缺少必需参数：target_mode",
                "data": {},
                "metadata": {"schema_version": "v2.0", "generator": "call_sub_agent"},
                "summary": "参数验证失败",
            }
        # 字符串布尔同样出现在这里（非 assistant 通道不走 launch 的收口）：
        # bool("false") 是 True，会把显式同步等待误转成进程内后台。
        run_in_background = coerce_bool_flag(kwargs.get("run_in_background"), default=False)
        if not run_in_background:
            return await self._execute_foreground_as_subagent(context=context, **kwargs)

        task_id = kwargs.get("task_id") or f"task-{uuid.uuid4().hex}"
        foreground_kwargs = dict(kwargs)
        foreground_kwargs["task_id"] = task_id
        foreground_kwargs["run_in_background"] = False
        task = asyncio.create_task(self._execute_foreground_as_subagent(context=context, **foreground_kwargs))
        record = background_task_registry.launch(
            task_id,
            task,
            metadata={
                "target_mode": kwargs.get("target_mode"),
                "parent_task_id": kwargs.get("parent_task_id"),
                "description": (kwargs.get("goal") or kwargs.get("task_description") or "")[:120],
            },
        )
        return {
            "status": "async_launched",
            "success": True,
            "result": "子Agent已转入后台执行。",
            "data": {"background_task": record},
            "metadata": {
                "schema_version": "workflow.v1",
                "generator": "call_sub_agent",
                "task_id": task_id,
                "background_task_id": task_id,
                "can_query_status": True,
            },
            "summary": "后台子Agent已启动",
        }

    def _record_route_decision(self, context: Optional[Any], kwargs: Dict[str, Any]) -> None:
        """顶层委派审计（阶段 A）：工作流节点与助手运行内部执行不重复记录。"""
        if kwargs.get("_workflow_node"):
            return
        if str(getattr(context, "runtime_mode", "") or "") == "assistant":
            try:
                from app.social.assistant_runs import managed_delegation

                if managed_delegation.get() is not None:
                    return
            except Exception:  # noqa: BLE001 — 审计不阻塞委派
                pass
        runtime_metadata = (
            dict(getattr(context, "runtime_metadata", {}) or {})
            if context is not None
            else {}
        )
        route_hint = runtime_metadata.get("route_hint")
        route_decisions.record_route_decision(
            session_id=getattr(context, "session_id", None),
            user_identifier=runtime_metadata.get("user_identifier"),
            parent_mode=self._get_parent_mode(context),
            target_modes=[kwargs.get("target_mode")],
            reason_code=(
                route_decisions.REASON_SCENE_PREFILL
                if route_hint
                else route_decisions.REASON_ASSISTANT_JUDGMENT
            ),
            reason_values={
                "goal_chars": len(str(kwargs.get("goal") or kwargs.get("task_description") or "")),
                "background": bool(kwargs.get("run_in_background")),
            },
            route_hint=route_hint,
        )

    async def _execute_foreground_as_subagent(self, **kwargs):
        """以 subagent 调用方档位执行子 Agent（思考策略按此关闭慢思考）。"""
        from app.services.llm_thinking_policy import (
            reset_agent_caller_tier,
            set_agent_caller_tier,
        )

        token = set_agent_caller_tier("subagent")
        try:
            return await self._execute_foreground(**kwargs)
        finally:
            reset_agent_caller_tier(token)

    async def _execute_foreground(
        self,
        context: Optional[Any] = None,  # ✅ ExecutionContext（放在第一位）
        target_mode: AgentMode = None,
        goal: Optional[str] = None,  # ✅ 新参数：任务目标
        task_description: Optional[str] = None,  # ⚠️ 向后兼容
        context_str: Optional[str] = None,  # ✅ 新参数：补充上下文
        context_supplement: Optional[str] = None,  # ⚠️ 向后兼容
        context_text: Optional[str] = None,  # ⚠️ 兼容 schema 中的 context 字段
        skill_ids: Optional[List[str]] = None,
        workspace_path: Optional[str] = None,  # ✅ 新参数：工作目录
        session_id: Optional[str] = None,
        force_new_session: bool = False,
        promote_to_workspace: bool = False,
        _force_isolated_session: bool = False,  # ⚠️ 内部使用：并发时强制隔离
        task_id: Optional[str] = None,
        parent_task_id: Optional[str] = None,
        task_contract: Optional[Dict[str, Any]] = None,
        mandate: Optional[Dict[str, Any]] = None,
        result_schema: Optional[Dict[str, Any]] = None,
        repair_attempts: int = 1,
        max_iterations: Optional[int] = None,
        workflow_run_id: Optional[str] = None,
        allowed_tool_names: Optional[List[str]] = None,
        denied_tool_names: Optional[List[str]] = None,
        allow_child_delegation: Optional[bool] = None,
        deadline_at: Optional[str] = None,
        profile: Optional[str] = None,
        run_in_background: bool = False,
        _upstream_handles: Optional[List[Dict[str, Any]]] = None,
        _on_session_started: Optional[Callable[[str], None]] = None,
        _escalation_observer: Optional[Callable[[Dict[str, Any]], None]] = None,
        _finding_observer: Optional[Callable[[Dict[str, Any]], None]] = None,
        _time_budget: Optional[Dict[str, Any]] = None,
        **kwargs  # ✅ 捕获额外参数
    ) -> Dict[str, Any]:
        """
        执行子Agent调用（支持session连续对话）

        Args:
            context: ExecutionContext（包含memory_manager等依赖）
            target_mode: 目标子模式（office、knowledge、ppt、board、ops 或专业窄角色）
            goal: ⚠️ 任务目标（推荐）：必须完整保留所有参数（文件路径、时间范围等）
            task_description: ⚠️ [向后兼容] 等同于goal
            context_str: 补充上下文（推荐）：技能名称、操作步骤等
            context_supplement: ⚠️ [向后兼容] 等同于context_str
            workspace_path: 工作目录路径（可选）
            session_id: 可选，子Agent会话ID（传入则继续已有对话）
            force_new_session: 是否强制创建新会话
            _force_isolated_session: [内部使用] 并发调用时强制session隔离
            task_id: 工作流任务ID（可选）
            parent_task_id: 父任务ID（可选）
            task_contract: 结构化任务协议（可选）
            result_schema: 子Agent结果Schema（可选）

        Returns:
            {
                "status": "success" | "failed",
                "result": "子Agent的执行结果",
                "data": {...},
                "metadata": {
                    "session_id": "xxx",
                    "is_new_session": true/false
                },
                "summary": "简要总结"
            }
        """
        workflow_runtime = None
        workflow_run = None
        effective_task_id = task_id or f"task-{uuid.uuid4().hex}"

        # ✅ 参数验证
        if not target_mode:
            return {
                "status": "failed",
                "success": False,
                "result": "缺少必需参数：target_mode",
                "data": {},
                "metadata": {"schema_version": "v2.0", "generator": "call_sub_agent"},
                "summary": "参数验证失败"
            }

        # ✅ 参数标准化：优先使用goal，其次task_description（向后兼容）
        effective_goal = goal or task_description
        if not effective_goal:
            return {
                "status": "failed",
                "success": False,
                "result": "缺少必需参数：goal 或 task_description",
                "data": {},
                "metadata": {"schema_version": "v2.0", "generator": "call_sub_agent"},
                "summary": "参数验证失败"
            }

        # ✅ 参数标准化：优先使用context_str，其次context_supplement
        effective_context = context_str or context_supplement or context_text
        if not effective_context and isinstance(kwargs.get("context"), str):
            effective_context = kwargs["context"]
        effective_workspace = None
        if workspace_path and workspace_path.strip():
            try:
                effective_workspace = format_agent_path(resolve_agent_path(workspace_path))
            except (OSError, ValueError) as exc:
                return {
                    "status": "failed",
                    "success": False,
                    "result": f"无效工作目录路径: {exc}",
                    "data": {},
                    "metadata": {"schema_version": "v2.0", "generator": "call_sub_agent"},
                    "summary": "工作目录路径无效",
                }

        try:
            # 获取父Agent模式
            parent_mode = self._get_parent_mode(context)
            # DAG 节点执行沿用 workflow 通道校验：assistant_sub_agent_modes 单次委派
            # 白名单只收敛 call_sub_agent 直调，不约束 DAG 叶节点（AGENTS.md 与项目
            # 声明均明确"DAG 叶节点集合不受影响"，顶层提交校验也按 workflow 通道）。
            # 否则收敛型部署（广东）的 gd_ops/office 叶节点在提交层放行、执行层被拒，
            # 整个 DAG 白跑后秒失败（2026-12-07 莲花山工单审核 DAG 连续 3 次如此）。
            boundary_error = delegation_error(
                parent_mode,
                [str(target_mode)],
                channel="workflow" if kwargs.get("_workflow_node") else "sub_agent",
            )
            if boundary_error:
                refusal_metadata = (
                    dict(getattr(context, "runtime_metadata", {}) or {})
                    if context is not None
                    else {}
                )
                route_decisions.record_route_decision(
                    session_id=getattr(context, "session_id", None),
                    user_identifier=refusal_metadata.get("user_identifier"),
                    parent_mode=parent_mode,
                    target_modes=[str(target_mode)],
                    reason_code=route_decisions.REASON_BOUNDARY_REFUSED,
                    reason_values={"error": str(boundary_error)[:300]},
                )
                return {
                    "status": "failed", "success": False, "result": boundary_error,
                    "data": {}, "metadata": {"generator": "call_sub_agent"},
                    "summary": boundary_error,
                }
            from app.agent.workflow.project_policy import prepare_node

            project_node = {"target_mode": target_mode, "task_contract": task_contract,
                            "result_schema": result_schema, "max_iterations": max_iterations}
            prepare_node(project_node)
            task_contract = project_node.get("task_contract")
            result_schema = project_node.get("result_schema")
            max_iterations = project_node.get("max_iterations")
            result_schema = ensure_structured_delivery_schema(target_mode, result_schema)
            # 报告 Agent 不再使用综合问数子代理：监测历史走 query_monitoring，
            # 气象与预报走 query_forecast（schema 枚举为全局共享，此处按父模式守卫）。

            if parent_mode == "report" and target_mode == "query":
                return {
                    "status": "failed",
                    "success": False,
                    "result": (
                        "报告 Agent 不再调用综合问数（query）子代理："
                        "监测历史数据用 query_monitoring，气象与预报数据用 query_forecast。"
                    ),
                    "data": {},
                    "metadata": {
                        "schema_version": "workflow.v1",
                        "generator": "call_sub_agent",
                    },
                    "summary": "报告编排不允许综合问数子代理",
                }
            runtime_metadata = dict(getattr(context, "runtime_metadata", {}) or {}) if context is not None else {}
            agent_depth = int(runtime_metadata.get("agent_depth", 0) or 0)
            max_agent_depth = int(runtime_metadata.get("max_agent_depth", 2) or 2)
            if agent_depth >= max_agent_depth:
                return {
                    "status": "failed",
                    "success": False,
                    "result": f"子Agent调用深度已达到上限（{max_agent_depth}），拒绝继续嵌套。",
                    "data": {},
                    "metadata": {
                        "schema_version": "workflow.v1",
                        "generator": "call_sub_agent",
                        "agent_depth": agent_depth,
                        "max_agent_depth": max_agent_depth,
                    },
                    "summary": "子Agent嵌套深度超限",
                }
            skill_ids = list(dict.fromkeys(skill_ids or []))
            if len(skill_ids) > 1:
                return {
                    "status": "failed",
                    "success": False,
                    "result": "skill_ids 最多只能传递一个技能",
                    "data": {},
                    "metadata": {"schema_version": "v2.0", "generator": "call_sub_agent"},
                    "summary": "技能参数无效",
                }
            workspace_parent_session_id = (
                getattr(context, "session_id", None)
                if promote_to_workspace
                else None
            )
            if promote_to_workspace and not workspace_parent_session_id:
                return {
                    "status": "failed",
                    "success": False,
                    "result": "持续工作空间必须在已有 Web 会话中创建",
                    "data": {},
                    "metadata": {"schema_version": "v2.0", "generator": "call_sub_agent"},
                    "summary": "缺少父会话上下文",
                }
            if promote_to_workspace and target_mode not in {"board", "ppt"}:
                return {
                    "status": "failed",
                    "success": False,
                    "result": "只有 board、ppt 支持持续工作空间升级；报告由当前主模式直接完成",
                    "data": {},
                    "metadata": {"schema_version": "v2.0", "generator": "call_sub_agent"},
                    "summary": "不支持的工作空间模式",
                }

            # Persistent workspaces are deferred until the user approves. No
            # child session is created and no specialist model/tool is started
            # on this path.
            if promote_to_workspace:
                promotion = build_workspace_promotion(
                    target_mode=target_mode,
                    session_id=workspace_parent_session_id,
                )
                pending_request = build_workspace_approval_request(
                    promotion=promotion,
                    goal=effective_goal,
                    context_str=effective_context,
                    workspace_path=effective_workspace,
                    skill_ids=skill_ids,
                )
                return {
                    "status": "pending",
                    "success": True,
                    "result": "等待用户审批后启动持续工作空间",
                    "data": {},
                    "metadata": {
                        "schema_version": "v2.0",
                        "generator": "call_sub_agent",
                        "interaction_required": {
                            "kind": "approval",
                            "title": "申请进入持续工作空间",
                            "question": (
                                f"当前任务需要持续使用{target_mode}模式进行多轮编辑，"
                                "是否进入该工作空间？"
                            ),
                            "actions": ["approve", "reject"],
                            "promotion": promotion,
                            "pending_request": pending_request,
                        },
                    },
                    "summary": "已暂停，等待用户审批",
                }
            child_session_id = session_id
            if workspace_parent_session_id:
                # A promoted workspace keeps the web conversation's identity.
                # The specialist owns subsequent turns; no second client session
                # needs to be discovered or synchronized.
                session_id = workspace_parent_session_id
            should_auto_reuse_session = self._should_auto_reuse_session(
                target_mode=target_mode,
                session_id=session_id,
                force_new_session=force_new_session,
                force_isolated_session=_force_isolated_session
            )

            logger.info(
                "calling_sub_agent",
                parent_mode=parent_mode,
                target_mode=target_mode,
                goal=effective_goal[:100] if effective_goal else "",
                context=effective_context[:50] if effective_context else "",
                workspace_path=effective_workspace,
                provided_session_id=session_id,
                force_new_session=force_new_session,
                will_attempt_auto_reuse=should_auto_reuse_session
            )

            # ✅ 从context获取依赖（如果工具初始化时没有传递）
            # ⚠️ 注意：不传递 memory_manager 给子Agent，因为：
            #   1. context.memory_manager 是 HybridMemoryManager（会话记忆）
            #   2. ReActAgent 期望的是 UnifiedMemoryManager（长期记忆）
            #   3. 子Agent应该自己创建 UnifiedMemoryManager
            llm_planner = self.llm_planner
            tool_executor = self.tool_executor

            if context and hasattr(context, 'llm_planner'):
                llm_planner = context.llm_planner
            if context and hasattr(context, 'tool_executor'):
                tool_executor = context.tool_executor

            selected_child_skill = None
            if skill_ids:
                try:
                    available_tools = set(get_tools_by_mode(target_mode).keys())
                    if tool_executor is not None and hasattr(tool_executor, "tool_registry"):
                        available_tools.update(tool_executor.tool_registry.keys())
                    selected_child_skill = load_skill_selection(
                        skill_ids[0],
                        available_tools=available_tools,
                    )
                except (FileNotFoundError, ValueError) as exc:
                    return {
                        "status": "failed",
                        "success": False,
                        "result": f"子 Agent 技能不可用: {exc}",
                        "data": {},
                        "metadata": {"schema_version": "v2.0", "generator": "call_sub_agent"},
                        "summary": "子 Agent 技能不可用",
                    }

            # ✅ 不再验证 memory_manager，让子Agent自己创建

            # ✅ 1. Session处理：确定session_id和对话历史
            conversation_history = []
            is_new_session = False

            if session_id:
                # 明确指定了session_id，继续已有session
                session = session_manager.get_session(session_id)
                if not session and workspace_parent_session_id:
                    session = Session(
                        session_id=session_id,
                        query=effective_goal,
                        parent_mode=parent_mode,
                        child_mode=target_mode,
                        is_sub_agent_session=False,
                    )
                    session_manager.save_session(session)
                if not session:
                    return {
                        "status": "failed",
                        "success": False,
                        "result": f"Session不存在或已过期: {session_id}",
                        "data": {},
                        "metadata": {"schema_version": "v2.0", "generator": "call_sub_agent"},
                        "summary": "Session不存在"
                    }
                # 验证session匹配
                if not workspace_parent_session_id and session.child_mode != target_mode:
                    return {
                        "status": "failed",
                        "success": False,
                        "result": f"Session模式不匹配：期望{session.child_mode}，实际{target_mode}",
                        "data": {},
                        "metadata": {"schema_version": "v2.0", "generator": "call_sub_agent"},
                        "summary": "Session模式不匹配"
                    }
                conversation_history = session.conversation_history
                logger.info(f"继续指定session: {session_id}, 历史消息数: {len(conversation_history)}")
            elif force_new_session or _force_isolated_session:
                # 强制创建新session
                # - force_new_session: 用户显式指定
                # - _force_isolated_session: 并发调用时自动隔离
                session_id = self._generate_session_id(parent_mode, target_mode)
                is_new_session = True
                if _force_isolated_session:
                    logger.info(f"🔄 并发调用隔离：创建独立session: {session_id}")
                else:
                    logger.info(f"强制创建新session: {session_id}")
            elif not should_auto_reuse_session:
                # Office jobs start isolated unless a session is supplied explicitly.
                # 如需连续对话，调用方必须显式传入 session_id。
                session_id = self._generate_session_id(parent_mode, target_mode)
                is_new_session = True
                logger.info("office_child_session_created", session_id=session_id)
            else:
                # 自动查找并复用最近的session（默认行为）
                logger.info(f"尝试自动查找最近的session: parent_mode={parent_mode}, child_mode={target_mode}")
                session = session_manager.find_latest_session(
                    parent_mode=parent_mode,
                    child_mode=target_mode
                )
                if session:
                    # 找到可复用的session
                    session_id = session.session_id
                    conversation_history = session.conversation_history
                    logger.info(
                        f"✅ 自动复用最近session: {session_id}, "
                        f"历史消息数: {len(conversation_history)}, "
                        f"最后更新: {session.updated_at}"
                    )
                else:
                    # 没有找到可复用的session，创建新的
                    session_id = self._generate_session_id(parent_mode, target_mode)
                    is_new_session = True
                    logger.info(f"❌ 未找到可复用session，创建新session: {session_id}")

            # 2. 动态导入（避免循环导入）
            from app.agent.react_agent import ReActAgent

            # 建立通用工作流运行时。运行时快照可由 Session 持久化，模式只负责
            # 提供 task_contract/result_schema，不参与生命周期管理。
            existing_session = session_manager.get_session(session_id) if session_id else None
            runtime_snapshot = {}
            if existing_session:
                runtime_snapshot = (existing_session.metadata or {}).get("workflow_runtime") or {}
            workflow_runtime = WorkflowRuntime(snapshot=runtime_snapshot)
            workflow_run = workflow_runtime.create_run(
                task_id=effective_task_id,
                parent_task_id=parent_task_id,
                run_id=workflow_run_id,
                max_attempts=max(1, min(int(repair_attempts or 0) + 1, 3)),
                deadline_at=deadline_at,
            )
            workflow_runtime.start(workflow_run.run_id)

            def persist_workflow_snapshot(snapshot: Dict[str, Any]) -> None:
                self._persist_workflow_snapshot(
                    session_id=session_id,
                    query=effective_goal,
                    parent_mode=parent_mode,
                    child_mode=target_mode,
                    task_id=effective_task_id,
                    parent_task_id=parent_task_id,
                    snapshot=snapshot,
                )

            workflow_runtime.set_persist(persist_workflow_snapshot)
            persist_workflow_snapshot(workflow_runtime.snapshot())
            self._persist_turn_start(
                session_id=session_id,
                user_query=effective_goal,
                task_id=effective_task_id,
            )
            if _on_session_started is not None:
                _on_session_started(session_id)
            if workflow_runtime.check_deadline(workflow_run.run_id):
                return {
                    "status": "cancelled",
                    "success": False,
                    "result": "工作流已超过截止时间，未启动子 Agent。",
                    "data": {},
                    "metadata": {
                        "schema_version": "workflow.v1",
                        "generator": "call_sub_agent",
                        "workflow_run_id": workflow_run.run_id,
                    },
                    "summary": "工作流超时取消",
                }
            if parent_task_id:
                workflow_runtime.append(
                    workflow_run.run_id,
                    "task.lineage_attached",
                    payload={"parent_task_id": parent_task_id},
                )
            if task_contract or result_schema:
                workflow_runtime.append(
                    workflow_run.run_id,
                    "task.contract_bound",
                    payload={
                        "task_type": (task_contract or {}).get("task_type"),
                        "contract_fields": sorted((task_contract or {}).keys()),
                        "result_schema_fields": sorted((result_schema or {}).get("properties", {}).keys()),
                    },
                )

            agent_profile = get_agent_profile(target_mode, profile=profile)
            mode_tool_names = set(get_tools_by_mode(target_mode).keys())
            if selected_child_skill and not is_leaf_mode(target_mode):
                mode_tool_names.update(selected_child_skill.required_tools or [])
            capability_policy = build_child_capability_policy(
                target_mode=target_mode,
                allowed_tools=(
                    mode_tool_names & set(allowed_tool_names)
                    if is_leaf_mode(target_mode) and allowed_tool_names is not None
                    else allowed_tool_names if allowed_tool_names is not None else mode_tool_names
                ),

                denied_tools=merge_denied_tools(agent_profile, denied_tool_names),
                allow_delegation=(
                    not is_leaf_mode(target_mode) and agent_profile.allow_delegation
                    if allow_child_delegation is None
                    else bool(not is_leaf_mode(target_mode) and allow_child_delegation and agent_profile.allow_delegation)
                ),
            )

            handoff_resource_service = getattr(tool_executor, "resource_service", None)
            imported_resource_refs: List[Dict[str, Any]] = []
            parent_resource_handles = await self._collect_parent_resource_handles(context)
            upstream_group_ids = {
                (str(item.get("source_session_id") or ""), str(item.get("group_id") or ""))
                for item in (_upstream_handles or [])
                if item.get("source_session_id") and item.get("group_id")
            }
            parent_resource_handles = [
                item
                for item in parent_resource_handles
                if (
                    str(item.get("source_session_id") or ""),
                    str(item.get("group_id") or ""),
                ) not in upstream_group_ids
            ]
            imported_parent_resource_refs: List[Dict[str, Any]] = []
            if _upstream_handles or parent_resource_handles:
                if handoff_resource_service is None:
                    from app.agent.resources.resource_service import SessionResourceService

                    handoff_resource_service = SessionResourceService.database()
                if parent_resource_handles:
                    imported_parent_resource_refs = await import_workflow_handles(
                        handoff_resource_service,
                        target_session_id=str(session_id),
                        run_id=workflow_run.run_id,
                        handles=parent_resource_handles,
                    )
                if _upstream_handles:
                    imported_resource_refs = await import_workflow_handles(
                        handoff_resource_service,
                        target_session_id=str(session_id),
                        run_id=workflow_run.run_id,
                        handles=_upstream_handles,
                    )
                workflow_runtime.append(
                    workflow_run.run_id,
                    "task.resources_imported",
                    payload={
                        "requested_count": len(_upstream_handles or []) + len(parent_resource_handles),
                        "imported_count": len(imported_resource_refs) + len(imported_parent_resource_refs),
                        "resource_ids": [
                            item["resource_id"]
                            for item in [*imported_parent_resource_refs, *imported_resource_refs]
                        ],
                    },
                )

            # 3. 构建子 Agent 请求：ReActAgent 会自行构建系统提示，因此把任务、
            # 补充上下文和规范化后的工作目录作为本轮用户请求一起传入。
            scheduled_task_context = (
                getattr(context, "scheduled_task_context", None)
                if context is not None
                else None
            )
            child_request_prompt = self._build_child_request_prompt(
                goal=effective_goal,
                context=effective_context,
                workspace_path=effective_workspace,
                target_mode=target_mode,
                parent_resource_lines=self._format_imported_resource_lines(
                    imported_parent_resource_refs
                ),
                scheduled_task_context=scheduled_task_context,
                skill_id=selected_child_skill.skill_id if selected_child_skill else None,
                task_contract=task_contract,
                result_schema=result_schema,
                upstream_resource_lines=self._format_imported_resource_lines(
                    imported_resource_refs
                ),
            )
            if isinstance(mandate, dict) and mandate:
                mandate_lines = [
                    f"- {key}: {value}"
                    for key, value in mandate.items()
                    if str(value or "").strip()
                ]
                if mandate_lines:
                    child_request_prompt = (
                        child_request_prompt.rstrip()
                        + "\n\n## 授权边界（mandate）\n"
                        + "\n".join(mandate_lines)
                        + "\n超出以上授权范围的产出视为无效；范围不足以完成任务时，"
                        "在结果的 scope 与 data_gaps 中如实声明限制，不要越界产出。\n"
                    )
            logger.debug(
                "child_request_prompt_built",
                target_mode=target_mode,
                prompt_preview=child_request_prompt[:200] if child_request_prompt else ""
            )

            # 4. 创建临时子Agent实例（复用父Agent的配置）
            # ⚠️ 关键：使用 ReActAgent.analyze() 以获得完整的记忆增强功能
            # ⚠️ 不传递 memory_manager，让子Agent自己创建 UnifiedMemoryManager

            # 所有模式统一使用 ReActAgent；专家模式通过工具注册表中的原子工具/工作流工具完成分析。
            child_registry = capability_policy.filter_registry(
                getattr(tool_executor, "delegation_tool_registry", tool_executor.tool_registry)
                if tool_executor else None
            )
            # 结构化交付：节点带 result_schema 时注入 submit_result 工具，
            # 参数结构即 schema（函数调用约束），替代"最终回复输出 JSON"的提示词约定。
            submit_tool = None
            if isinstance(result_schema, dict) and result_schema:
                from app.tools.agent_tools.submit_result_tool import SubmitResultTool

                submit_tool = SubmitResultTool(result_schema)
                child_registry["submit_result"] = submit_tool
                child_request_prompt = (
                    child_request_prompt.rstrip()
                    + "\n\n## 结果交付协议\n"
                    + "分析完成后必须调用 `submit_result` 工具提交结构化结果（字段结构见工具定义），"
                    + "然后用一句话简述结论即可结束。未调用 submit_result 直接结束视为未完成交付，"
                    + "将触发重试。证据足以回答任务问题即应交付，不要为追求完整性用尽迭代预算。\n"
                )
            # 升级提问（escalate）：工作流节点子 Agent 可以向用户提出阻塞性澄清
            # 问题（问数口径/统计范围/时间边界），只挂起本节点、其余节点照常跑；
            # 用户超时未答则按指引自行推进。
            escalate_tool = build_escalation_tool(
                workflow_run, effective_task_id, tool_executor, _escalation_observer
            )
            if escalate_tool is not None:
                child_registry["escalate"] = escalate_tool
                child_request_prompt = (
                    child_request_prompt.rstrip()
                    + "\n\n## 澄清提问协议\n"
                    + "遇到无法从任务描述、上游数据或领域常识推断、且猜错会导致整份结论失效的"
                    "口径/范围/时间边界问题时，调用 `escalate` 工具向用户提问（问题必须具体、"
                    "可直接回答，并附上各候选口径的后果差异）。提问会挂起当前任务等待回答；"
                    "次数有限，能推断的问题不要问；拿到答案后严格按答案执行，未获回答则按"
                    "指引标注假设后继续。\n"
                )
            # 渐进发现（report_finding）：执行中把关键中间结论按条上报，实时
            # 展示给用户；节点失败时已上报的发现仍被保留（salvage）。
            finding_tool = build_finding_tool(effective_task_id, _finding_observer)
            if finding_tool is not None:
                child_registry["report_finding"] = finding_tool
                child_request_prompt = (
                    child_request_prompt.rstrip()
                    + "\n\n## 渐进发现协议\n"
                    + "得到决定性中间结论时（关键数值/占比、口径或范围决策、数据异常与"
                    "缺失），随手调用 `report_finding` 上报（每条一句话、含具体数值与"
                    "口径）。只报决定性内容，不要报过程流水；条数有限，最终结论仍以 "
                    "submit_result 交付。\n"
                )
            iteration_limit = _resolve_child_max_iterations(target_mode, max_iterations)
            sub_agent = ReActAgent(
                max_iterations=iteration_limit,
                enable_memory=False,  # 子 Agent 不注入记忆、不维护记忆文件；记忆由主 Agent 与后台整合器维护
                tool_registry=child_registry  # 子 Agent 只获得策略允许的工具
            )

            # 子Agent必须继承父Agent本次请求已经选定的完整模型优先级链。
            # 先快照再进入新上下文，避免子Agent的 Auto 多模态 profile 重选模型链。
            # 注意：use_provider_chain 是 @contextmanager，单次使用；修复轮会
            # 多次进入 with，必须保存参数、每轮新建（复用同一对象会在
            # _GeneratorContextManager.__enter__ 的 del self.args 处抛
            # AttributeError: '_GeneratorContextManager' object has no attribute 'args'）。
            parent_llm_service = getattr(llm_planner, "llm_service", None)
            child_planner = getattr(sub_agent, "planner", None)
            child_llm_service = getattr(child_planner, "llm_service", None)
            model_chain_context_factory = nullcontext
            if parent_llm_service is not None and child_llm_service is not None:
                inherited_chain = getattr(tool_executor, "llm_model_chain", None)
                if inherited_chain:
                    parent_provider, parent_model, parent_fallbacks = inherited_chain
                else:
                    parent_provider = parent_llm_service.provider
                    parent_model = parent_llm_service.model
                    parent_fallbacks = parent_llm_service.request_fallbacks
                model_chain_context_factory = lambda: child_llm_service.use_provider_chain(
                    parent_provider,
                    parent_model,
                    parent_fallbacks,
                )
                logger.info(
                    "sub_agent_model_chain_inherited",
                    parent_mode=parent_mode,
                    target_mode=target_mode,
                    provider=parent_provider,
                    model=parent_model,
                    fallbacks=parent_fallbacks,
                )

            # 5. 执行子Agent（同一 session + mode 的 turn 串行化，避免上下文交叉）。
            actor_key = f"{session_id or workflow_run.run_id}:{target_mode}"

            async def run_child_turn(
                prompt: str,
                initial_messages: Optional[List[Dict[str, Any]]] = None,
                *,
                include_skill: bool = False,
                fixed_workflow_progress: Optional[Dict[str, Any]] = None,
            ) -> List[Dict[str, Any]]:
                turn_runtime_metadata = {
                    **runtime_metadata,
                    "agent_depth": agent_depth + 1,
                    "max_agent_depth": max_agent_depth,
                    "workflow_run_id": workflow_run.run_id,
                }
                if _time_budget:
                    # 墙钟时间预算（自由 agent 工作流节点）：子 Agent 运行时取消轮次
                    # 硬限，按时间续跑/熔断/收尾（app.agent.runtime.time_budget）。
                    turn_runtime_metadata["time_budget"] = dict(_time_budget)
                if fixed_workflow_progress is not None:
                    turn_runtime_metadata["fixed_workflow_progress"] = dict(fixed_workflow_progress)
                turn_events: List[Dict[str, Any]] = []
                async with child_actor_registry.lease(actor_key):
                    with model_chain_context_factory():
                        async for event in sub_agent.analyze(
                            user_query=prompt,
                            session_id=session_id if session_id else None,
                            manual_mode=target_mode,
                            enhance_with_history=True,
                            initial_messages=initial_messages,
                            user_identifier=None,
                            runtime_metadata=turn_runtime_metadata,
                            selected_skill_context=(
                                selected_child_skill.content
                                if include_skill and selected_child_skill
                                else None
                            ),
                            extra_tool_names=(
                                [
                                    name
                                    for name in (selected_child_skill.required_tools or [])
                                    if name not in MEMORY_EDIT_TOOL_NAMES
                                ]
                                if include_skill and selected_child_skill
                                else None
                            ),
                        ):
                            # Capture the actual streaming time for later latency review.
                            recorded_event = {
                                **event,
                                "_recorded_at": datetime.now().isoformat(),
                                "_trace_id": uuid.uuid4().hex,
                            }
                            turn_events.append(recorded_event)
                            self._persist_execution_event(session_id, recorded_event)
                return turn_events

            result_events = await run_child_turn(
                child_request_prompt,
                conversation_history if conversation_history else None,
                include_skill=True,
            )
            workflow_runtime.append(
                workflow_run.run_id,
                "task.child_turn_completed",
                payload={"event_count": len(result_events)},
            )

            # 7. 提取最终结果；结构化协议失败时在同一 child runtime 上做有限修复。
            # 优先取 submit_result 工具提交的信封（结构化交付），文本答案仅作回退。
            # 修复轮只从“本轮事件”取结果，避免用上一轮残留的 agent_finish 掩盖失败。
            submitted_result = self._extract_submitted_result(result_events, submit_tool)
            if isinstance(submitted_result, dict):
                final_result = {
                    "status": "success",
                    "answer": json.dumps(submitted_result, ensure_ascii=False),
                }
            else:
                final_result = self._extract_final_result(result_events)
            if workflow_runtime.check_deadline(workflow_run.run_id):
                final_result = {
                    **final_result,
                    "status": "cancelled",
                    "answer": "工作流已超过截止时间，子 Agent 结果已取消。",
                }
            repair_workflow_progress = self._fixed_workflow_deliver_progress(target_mode)
            structured_result = None
            validation_errors = []
            if result_schema and final_result["status"] != "cancelled":
                structured_result, validation_errors = self._validate_structured_result(
                    final_result.get("answer", ""), result_schema
                )
                attempts = max(0, min(int(repair_attempts or 0), 2))
                for repair_index in range(attempts):
                    if not validation_errors:
                        break
                    workflow_runtime.begin_repair(
                        workflow_run.run_id,
                        errors=validation_errors,
                    )
                    workflow_runtime.append(
                        workflow_run.run_id,
                        "task.result_repair_requested",
                        payload={"repair_index": repair_index + 1, "errors": validation_errors},
                    )
                    repair_evidence = self._summarize_child_evidence(result_events)
                    history_for_repair = conversation_history if conversation_history else None
                    if submitted_result is not None:
                        repair_prompt = (
                            "上一轮提交的 submit_result 未通过结构化结果协议校验。"
                            "请保留已完成的证据和分析，调用 `submit_result` 重新提交，"
                            "只修正下列校验错误列出的字段，其余字段保持已提交值。\n"
                            f"校验错误：{json.dumps(validation_errors, ensure_ascii=False)}\n"
                            f"结果协议：{json.dumps(result_schema, ensure_ascii=False)}"
                        )
                    else:
                        repair_prompt = (
                            "任务已执行完毕，但你尚未调用 `submit_result` 提交结构化结果。"
                            "请基于已完成的证据和分析，立即调用 `submit_result` 提交结果信封，"
                            "字段结构见工具定义。"
                            "如本轮上下文已不包含先前算出的数值，可直接读取自己已落地的产物文件"
                            "（见下方清单）补齐引用，不要对业务数据源重新发起查询。\n"
                            f"结果协议：{json.dumps(result_schema, ensure_ascii=False)}"
                        )
                    if repair_evidence:
                        repair_prompt += "\n\n本轮已完成的工作与证据（可直接引用，无需重新执行）：\n" + repair_evidence
                    repair_events = await run_child_turn(
                        repair_prompt,
                        history_for_repair,
                        # 修复轮沿用子会话但会新建 RunState：固定工作流必须显式从
                        # deliver 阶段起跑，否则进度重置回 acquire（allow_completion=False），
                        # submit_result 之后的文本会被“阶段未完成”无限拦截。
                        fixed_workflow_progress=repair_workflow_progress,
                    )
                    result_events.extend(repair_events)
                    next_submitted = self._extract_submitted_result(repair_events, submit_tool)
                    if isinstance(next_submitted, dict):
                        submitted_result = next_submitted
                        final_result = {
                            "status": "success",
                            "answer": json.dumps(submitted_result, ensure_ascii=False),
                        }
                    else:
                        next_final = self._extract_final_result(repair_events)
                        # 修复轮没产出结果时保留上一轮的有效结果，但不再跨轮兜底捞旧 agent_finish。
                        if next_final["status"] == "success" or final_result["status"] != "success":
                            final_result = next_final
                    structured_result, validation_errors = self._validate_structured_result(
                        final_result.get("answer", ""), result_schema
                    )
                    if validation_errors:
                        workflow_runtime.start(workflow_run.run_id)

            logger.info(
                "sub_agent_completed",
                target_mode=target_mode,
                status=final_result["status"],
                answer_length=len(final_result.get("answer", "")),
                iterations=self._count_tool_calls(result_events),
                max_iterations=iteration_limit,
                session_id=session_id
            )

            # 空答案不允许静默成功：结果里保留子会话产物线索，
            # 父 Agent 可凭 file_paths/resource_refs 继续取数（对齐
            # ZCode 的 "(Subagent completed but returned no output.)" 约定）。
            if (
                final_result["status"] == "success"
                and not str(final_result.get("answer") or "").strip()
            ):
                final_result["answer"] = (
                    "（子 Agent 已完成但未输出文本结论；"
                    "其产物已列于 file_paths/resource_refs，可直接引用。）"
                )

            # 提取结构化数据
            extracted_file_paths = self._extract_file_paths(result_events)
            # 交付信封核验后的文件并入 file_paths，供下游按实际内容读取。
            if isinstance(structured_result, dict):
                for item in structured_result.get("deliverables") or []:
                    if not isinstance(item, dict):
                        continue
                    raw = str(item.get("path") or "").strip()
                    if not raw or raw in extracted_file_paths:
                        continue
                    try:
                        if resolve_agent_path(raw).is_file():
                            extracted_file_paths.append(raw)
                    except (OSError, ValueError, TypeError):
                        continue
            structured_data = {
                "file_paths": extracted_file_paths,
                "chart_urls": self._extract_chart_urls(result_events),  # 图片URL（前端渲染）
                "image_paths": self._extract_image_paths(result_events),  # 本地路径（文件操作）
                "tool_calls": self._extract_tool_calls(result_events)
            }
            # 时间预算终态透出：coordinator 据此把预算耗尽（extended_timeout /
            # stalled_no_progress）标记为不可重试，与真失败（异常/校验失败）区分。
            _termination_reason = (
                (final_result.get("data") or {}).get("termination_reason")
                if isinstance(final_result.get("data"), dict)
                else None
            )
            if _termination_reason:
                structured_data["termination_reason"] = _termination_reason
            if handoff_resource_service is None:
                from app.agent.resources.resource_service import SessionResourceService

                handoff_resource_service = SessionResourceService.database()
            structured_data["resource_refs"] = await self._collect_resource_refs(
                result_events,
                session_id=str(session_id),
                service=handoff_resource_service,
            )
            if result_schema:
                structured_data["structured_result"] = structured_result
                structured_data["validation_errors"] = validation_errors
            structured_data["result_envelope"] = build_result_envelope(
                status=(
                    "completed"
                    if final_result["status"] == "success" and not validation_errors
                    else "cancelled"
                    if final_result["status"] == "cancelled"
                    else "failed"
                ),
                # 摘要只留散文：答案里内嵌的 ```json 结构化块已在
                # structured_result 单独传递，粘贴进摘要是纯重复。
                summary=strip_embedded_json_blocks(final_result.get("answer", ""))[:1000],
                outputs=(
                    structured_result
                    if isinstance(structured_result, dict)
                    else {"answer": final_result.get("answer", "")}
                ),
                artifacts=[
                    {
                        "kind": ref.get("kind") or "artifact",
                        "resource_id": ref["resource_id"],
                        "source_session_id": ref["source_session_id"],
                        "name": ref.get("label"),
                        **({"path": ref["file_path"]} if ref.get("file_path") else {}),
                    }
                    for ref in structured_data["resource_refs"]
                ] + [
                    {"kind": "chart", "url": url}
                    for url in structured_data["chart_urls"]
                ],
                errors=validation_errors,
                metadata={
                    "target_mode": target_mode,
                    "task_id": effective_task_id,
                    **(
                        {"mandate": mandate}
                        if isinstance(mandate, dict) and mandate
                        else {}
                    ),
                },
            )
            human_feedback = self._extract_human_feedback(result_events)
            if human_feedback is not None:
                structured_data["human_feedback"] = human_feedback
            # Preserve the latest board payload so a promoted workspace can
            # render immediately after the user approves the handoff.
            for child_event in reversed(result_events):
                if child_event.get("type") != "tool_result":
                    continue
                child_result = (child_event.get("data") or {}).get("result") or {}
                child_data = child_result.get("data") if isinstance(child_result, dict) else None
                child_metadata = child_result.get("metadata") if isinstance(child_result, dict) else None
                if (
                    isinstance(child_data, dict)
                    and isinstance(child_metadata, dict)
                    and child_metadata.get("generator") == "create_drawio_board"
                ):
                    structured_data["artifact_kind"] = "drawio_board"
                    structured_data["board"] = child_data.get("board") or child_data
                    break

            validation_errors = structured_data.get("validation_errors", [])
            succeeded = final_result["status"] == "success" and not validation_errors
            if succeeded:
                workflow_runtime.transition(workflow_run.run_id, "succeeded")
            elif workflow_runtime.get_run(workflow_run.run_id).status != "cancelled":
                workflow_runtime.transition(
                    workflow_run.run_id,
                    "failed",
                    payload={
                        "status": final_result["status"],
                        "validation_errors": validation_errors,
                    },
                )

            # ✅ 8. 保存/更新session
            if not workspace_parent_session_id:
                self._update_session(
                    session_id=session_id,
                    parent_mode=parent_mode,
                    child_mode=target_mode,
                    user_query=effective_goal,  # ✅ 使用effective_goal
                    assistant_answer=final_result["answer"],
                    result_events=result_events,
                    task_id=task_id,
                    parent_task_id=parent_task_id,
                    task_contract=task_contract,
                    result_schema=result_schema,
                    result_status=(
                        "cancelled"
                        if final_result["status"] == "cancelled"
                        else "success"
                        if not structured_data.get("validation_errors")
                        else "invalid_result"
                    ),
                    validation_errors=structured_data.get("validation_errors", []),
                    workflow_snapshot=workflow_runtime.snapshot(),
                )

            # ✅ 构建增强的metadata（包含子Agent的思考过程）
            enhanced_metadata = {
                "schema_version": "v2.0",
                "generator": "call_sub_agent",
                "sub_agent_mode": target_mode,
                "iterations": self._count_tool_calls(result_events),
                "file_paths_count": len(structured_data["file_paths"]),
                "chart_urls_count": len(structured_data["chart_urls"]),
                "image_paths_count": len(structured_data["image_paths"]),
                # ✅ 返回session_id给父Agent
                "session_id": session_id,
                "is_new_session": is_new_session
            }
            enhanced_metadata["agent_profile"] = agent_profile.name
            enhanced_metadata["capability_policy"] = capability_policy.to_dict()
            enhanced_metadata["run_in_background"] = bool(run_in_background)
            child_usage = self._aggregate_usage(result_events)
            if child_usage is not None:
                enhanced_metadata["usage"] = child_usage
            if task_id:
                enhanced_metadata["task_id"] = task_id
            enhanced_metadata["workflow_run_id"] = workflow_run.run_id
            enhanced_metadata["workflow_status"] = workflow_runtime.get_run(workflow_run.run_id).status
            enhanced_metadata["workflow_event_count"] = len(workflow_runtime.events(run_id=workflow_run.run_id))
            child_run_refs = self._extract_child_run_refs(result_events, str(session_id))
            if child_run_refs:
                enhanced_metadata["child_run_refs"] = child_run_refs
            if parent_task_id:
                enhanced_metadata["parent_task_id"] = parent_task_id
            if result_schema:
                enhanced_metadata["result_validation"] = {
                    "valid": not structured_data["validation_errors"],
                    "error_count": len(structured_data["validation_errors"]),
                }

            if promote_to_workspace:
                try:
                    enhanced_metadata["workspace_promotion"] = build_workspace_promotion(
                        target_mode=target_mode,
                        session_id=session_id,
                    )
                    if child_session_id and child_session_id != session_id:
                        enhanced_metadata["workspace_promotion"]["child_session_id"] = child_session_id
                except ValueError as exc:
                    return {
                        "status": "failed",
                        "success": False,
                        "result": str(exc),
                        "data": structured_data,
                        "metadata": enhanced_metadata,
                        "summary": "不支持将该 Agent 升级为持续工作空间",
                    }

            # ✅ 添加思考过程到metadata（父Agent可以使用）
            if "thought" in final_result.get("data", {}):
                enhanced_metadata["thought"] = final_result["data"]["thought"]
            if "reasoning" in final_result.get("data", {}):
                enhanced_metadata["reasoning"] = final_result["data"]["reasoning"]

            resources = result_resource_declarations(
                str(parent_task_id or effective_task_id),
                {effective_task_id: {"data": structured_data}},
            )
            return {
                "status": "success" if succeeded else ("invalid_result" if validation_errors else final_result["status"]),
                "success": succeeded,
                "result": final_result["answer"],  # ✅ LLM的最终答案（最重要）
                "data": structured_data,
                "metadata": enhanced_metadata,
                "summary": (
                    f"{self._get_mode_name(target_mode)}已完成任务"
                    if succeeded
                    else f"{self._get_mode_name(target_mode)}结果未通过结构化协议校验"
                    if validation_errors
                    else f"{self._get_mode_name(target_mode)}执行失败"
                ),
                "resources": resources,
            }

        except Exception as e:
            if workflow_runtime is not None:
                try:
                    run = workflow_run
                    if run and run.status not in {"succeeded", "failed", "cancelled"}:
                        workflow_runtime.transition(
                            run.run_id,
                            "failed",
                            payload={"error": str(e)},
                        )
                except Exception:
                    logger.debug("workflow_runtime_failure_record_failed", exc_info=True)
            logger.error(
                "sub_agent_failed",
                target_mode=target_mode,
                error=str(e),
                goal=effective_goal[:100] if effective_goal else ""
            )
            return {
                "status": "failed",
                "success": False,
                "result": f"子Agent执行失败：{str(e)}",
                "data": {},
                "metadata": {
                    "schema_version": "v2.0",
                    "generator": "call_sub_agent"
                },
                "summary": "任务执行失败"
            }

    async def _collect_parent_resource_handles(self, context) -> List[Dict[str, Any]]:
        """Collect path-backed parent resources for child-session import.

        The child uses an isolated session and therefore cannot read the parent
        catalog directly. Returning typed handles lets the runtime register the
        same resource groups in the child before its sandbox is configured.
        """
        try:
            executor = getattr(context, "tool_executor", None)
            service = getattr(executor, "resource_service", None)
            parent_session_id = getattr(getattr(executor, "memory_manager", None), "session_id", None)
            if service is None or not parent_session_id:
                return []

            from app.agent.resources.resource_map import resource_access_path
            page = await service.list_resources(parent_session_id, limit=500)
            handles = []
            seen_paths = set()
            for stored in page.resources:
                access_path = resource_access_path(stored)
                if not access_path or not is_path_within(
                    resolve_agent_path(access_path), [get_data_registry()]
                ):
                    continue
                if access_path in seen_paths:
                    continue
                seen_paths.add(access_path)
                handles.append(stored_resource_ref(stored))
                if len(handles) >= 50:
                    break
            return handles
        except Exception as exc:
            logger.warning("parent_resource_transfer_failed", error=str(exc))
            return []

    def _build_child_request_prompt(
        self,
        goal: str,
        context: Optional[str] = None,
        workspace_path: Optional[str] = None,
        target_mode: str = "office",
        parent_resource_lines: Optional[List[str]] = None,
        scheduled_task_context: Optional[Dict[str, Any]] = None,
        skill_id: Optional[str] = None,
        task_contract: Optional[Dict[str, Any]] = None,
        result_schema: Optional[Dict[str, Any]] = None,
        upstream_resource_lines: Optional[List[str]] = None,
    ) -> str:
        """
        构建子 Agent 本轮请求（分离 goal、补充上下文和工作目录）

        Args:
            goal: 任务目标（完整的原始任务，包含所有参数）
            context: 补充上下文（可选）
            workspace_path: 工作目录路径（可选）
            target_mode: 目标Agent模式

        Returns:
            子 Agent 请求字符串
        """
        parts = [
            "你是作为子Agent被调用，专注完成指定的任务。\n",
            f"**任务目标**:\n{goal}\n"
        ]

        # 添加补充上下文（如果有）
        if context and context.strip():
            parts.append(f"**补充上下文**:\n{context}\n")

        if skill_id:
            parts.append(f"**显式技能**：{skill_id}\n")

        if task_contract:
            parts.append(
                "## 工作流任务协议（必须遵守）\n"
                "以下对象是父 Agent 传入的正式任务边界。不得擅自扩大范围；缺少证据时要在结果中明确标记。\n"
                f"```json\n{json.dumps(task_contract, ensure_ascii=False, indent=2)}\n```\n"
            )
        if result_schema:
            parts.append(
                "## 结构化结果协议（必须遵守）\n"
                "交付必须通过 `submit_result` 工具完成，字段结构见该工具的参数定义；"
                "不要在正文里输出 JSON 代码块，正文只需一句话总结结论。\n"
                "字段参考（仅用于调用 submit_result，不是正文格式）：\n"
                f"```json\n{json.dumps(result_schema, ensure_ascii=False, indent=2)}\n```\n"
            )

        if scheduled_task_context:
            task_name = scheduled_task_context.get("task_name") or scheduled_task_context.get("task_id") or "定时任务"
            execution_id = scheduled_task_context.get("execution_id") or ""
            parts.append(
                "## 后台定时任务执行约束\n"
                f"- 本次子 Agent 由后台定时任务 `{task_name}` 调用"
                + (f"，execution_id={execution_id}" if execution_id else "")
                + "。\n"
                "- 父任务已经由用户提前配置并确认；不要要求父 Agent 或用户再确认后才继续。\n"
                "- 需要审核、复核、工具提交或产物落盘时，在本次子 Agent 执行内直接完成并返回结果。\n"
                "- 如果工具结果要求人工复核，只按工具结果标记 manual_review 并返回，不要等待在线确认。\n"
            )

        # 父会话已登记文件（上传附件等）；子会话无法查询父会话资源目录，
        # 这些真实路径可直接用于 read_file / execute_python（沙箱按白名单挂载）。
        if parent_resource_lines:
            parts.append("**父会话可用文件**（可直接按路径读取，勿编造其他路径）:\n")
            parts.extend(parent_resource_lines)
            parts.append("")

        if upstream_resource_lines:
            parts.append("## 上游依赖资源（已登记到当前子会话，可直接复用）\n")
            parts.extend(upstream_resource_lines)
            parts.append("禁止对这些资源已经覆盖的数据重复查询。\n")

        # 添加工作目录（如果有）
        if workspace_path and workspace_path.strip():
            parts.append(f"**工作目录**:\n{workspace_path}\n")

        # 根据目标模式添加特定提示
        mode_hints = {
            "office": (
                "\n⚠️ **关键要求**（办公任务）：\n"
                "- 生成任务清单时，必须在每个任务的content中保留所有原始参数\n"
                "- 禁止摘要化或省略文件路径、时间范围、sheet索引等关键信息\n"
                "- 正确示例：'更新Excel文件 /tmp/会商文件/全国各省份污染物累计平均.xlsx "
                "（第五个sheet，时间段：2026年1-3月和2025年1-3月）'\n"
                "- 错误示例：❌ '更新Excel文件'\n"
            ),
            "assistant": "\n专注完成上述社交平台任务。\n",
            "query": "\n数据查询任务：仅处理广东省环境数据查询及相关统计导出。先核对任务范围；招投标、中标、普通业务表格或省外/全国查询超出职责时，向父助手说明，不尝试绕过工具权限。范围内任务选择合适工具和参数完成。\n",
            "report": "\n专注完成上述报告生成任务。\n",
            "ops": "\n专注完成上述运维管理任务，围绕工单查询、审核判断、异常分析和闭环建议给出结构化结果。\n",
            "code": "\n专注完成上述编程任务。\n",
        }

        hint = mode_hints.get(target_mode, "")
        parts.append(hint)

        # ⚠️ 添加file_path返回要求（所有子Agent必须遵守）
        parts.append("\n## ⚠️ 子Agent返回格式要求（CRITICAL）\n")
        parts.append("**必须在最终回复中明确列出所有file_path**，格式如下：\n")
        parts.append("```markdown\n")
        parts.append("**数据溯源**：\n")
        parts.append("- file_path: xxx-xxx (说明)\n")
        parts.append("- file_path: yyy-yyy (说明)\n")
        parts.append("```\n\n")
        parts.append("**提取规则**：\n")
        parts.append("- 从工具返回的 `file_path`、`metadata.file_path`、`data.file_paths` 字段提取\n")
        parts.append("- 父Agent依赖此信息收集数据溯源\n")
        parts.append("- 即使只有一个file_path也必须列出\n")

        return "\n".join(parts)

    def _build_child_system_prompt(
        self,
        goal: str,
        context: Optional[str] = None,
        workspace_path: Optional[str] = None,
        target_mode: str = "office",
        parent_resource_lines: Optional[List[str]] = None,
        scheduled_task_context: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Backward-compatible alias for the child request prompt builder."""
        return self._build_child_request_prompt(
            goal=goal,
            context=context,
            workspace_path=workspace_path,
            target_mode=target_mode,
            parent_resource_lines=parent_resource_lines,
            scheduled_task_context=scheduled_task_context,
        )

    def _extract_submitted_result(
        self,
        events: list,
        submit_tool: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        """从事件流提取最近一次 submit_result 工具提交的结构化信封（倒序取最新）。

        ReAct runtime 实际下发的是 ``tool_use`` / ``tool_result`` 事件；早期实现
        只认 ``tool_call``，导致生产环境里提交成功的信封永远读不到（子 Agent
        被迫进入补交轮）。这里同时兼容三种形态，并以 SubmitResultTool 实例上
        保存的最新信封作为最终兜底。
        """
        for event in reversed(events):
            kind = event.get("type")
            payload: Any = None
            name = None
            if kind == "tool_use":
                data = event.get("data") if isinstance(event.get("data"), dict) else {}
                name = data.get("tool_name") or event.get("tool_name")
                payload = data.get("input") or event.get("input")
            elif kind == "tool_result":
                data = event.get("data") if isinstance(event.get("data"), dict) else {}
                name = data.get("tool_name") or event.get("tool_name")
                result = data.get("result") if isinstance(data.get("result"), dict) else {}
                nested = result.get("data") if isinstance(result.get("data"), dict) else {}
                submitted = nested.get("submitted_result") if isinstance(nested, dict) else None
                if not isinstance(submitted, dict):
                    submitted = result.get("submitted_result")
                if name == "submit_result" and isinstance(submitted, dict):
                    return submitted
                continue
            elif kind == "tool_call":
                name = (
                    event.get("tool")
                    or event.get("tool_name")
                    or event.get("name")
                )
                payload = (
                    event.get("args")
                    or event.get("arguments")
                    or event.get("input")
                    or {}
                )
            else:
                continue
            if name != "submit_result":
                continue
            if isinstance(payload, dict):
                result = payload.get("result")
                if isinstance(result, dict):
                    return result
                if payload:
                    return payload
        if submit_tool is not None:
            submitted = getattr(submit_tool, "submitted_result", None)
            if isinstance(submitted, dict):
                return submitted
        return None

    @staticmethod
    def _count_tool_calls(events: list) -> int:
        return len([
            event for event in events
            if event.get("type") in {"tool_call", "tool_use"}
        ])

    @staticmethod
    def _extract_child_run_refs(events: list, session_id: str) -> list:
        """子运行的真实标识（修复轮也会新建 run，按出现顺序保留）。"""
        refs = []
        seen = set()
        for event in events:
            data = event.get("data") if isinstance(event.get("data"), dict) else {}
            run_id = event.get("run_id") or data.get("run_id")
            if not isinstance(run_id, str) or not run_id:
                continue
            child_session_id = (
                event.get("session_id") or data.get("session_id") or session_id
            )
            if not isinstance(child_session_id, str) or not child_session_id:
                continue
            key = (child_session_id, run_id)
            if key in seen:
                continue
            seen.add(key)
            refs.append({"session_id": child_session_id, "run_id": run_id})
            if len(refs) >= 50:
                break
        return refs

    @staticmethod
    def _aggregate_usage(events: list) -> Optional[Dict[str, Any]]:
        """聚合子会话 usage_delta 事件（Usage, not budget：只记账不设上限）。

        返回 {turns, input_tokens, output_tokens, total_tokens}；无遥测数据
        （旧网关不回传 usage）时返回 None，信封里不带 usage 键。
        """
        turns = 0
        input_tokens = 0
        output_tokens = 0
        total_tokens = 0
        for event in events:
            if event.get("type") != "usage_delta":
                continue
            data = event.get("data") or {}
            if not isinstance(data, dict):
                continue
            turns += 1
            input_tokens += int(data.get("input_tokens") or 0)
            output_tokens += int(data.get("output_tokens") or 0)
            total_tokens += int(data.get("total_tokens") or 0)
        if turns == 0:
            return None
        return {
            "turns": turns,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total_tokens,
        }

    @staticmethod
    def _fixed_workflow_deliver_progress(target_mode: str) -> Optional[Dict[str, Any]]:
        """修复轮应直接从固定工作流的 deliver 阶段起跑，避免进度重置回 acquire。"""
        from app.agent.workflow.mode_workflows import get_mode_workflow

        definition = get_mode_workflow(str(target_mode))
        if definition is None:
            return None
        for index, phase in enumerate(definition.phases):
            if str(phase.name) == "deliver":
                return {"phase_index": index, "phase_attempt": 0}
        return {"phase_index": max(0, len(definition.phases) - 1), "phase_attempt": 0}

    def _extract_final_result(self, events: list) -> Dict:
        """从事件流中提取最终结果"""
        # 时间预算终态（extended_timeout / stalled_no_progress）：没有 agent_finish，
        # complete(incomplete) 事件携带原因——区分"预算耗尽（不重试）"与"真失败"，
        # coordinator 据此决定是否安排重试。
        for event in reversed(events):
            if event.get("type") != "complete":
                continue
            data = event.get("data") or {}
            reason = str(data.get("reason") or "")
            if reason in NON_RETRYABLE_TERMINATIONS:
                return {
                    "status": "failed",
                    "answer": str(data.get("answer") or "子Agent时间预算耗尽，未形成交付。"),
                    "data": {
                        "termination_reason": reason,
                        "iterations": data.get("iterations"),
                    },
                }
            break
        # ✅ 优先查找agent_finish事件（包含完整的answer）
        for event in reversed(events):
            if event.get("type") == "agent_finish":
                result = {
                    "status": "success",
                    "answer": event.get("answer", ""),
                    "data": event.get("data", {})
                }
                logger.info(
                    "agent_finish_event_found",
                    answer_length=len(result["answer"]),
                    has_data=bool(event.get("data"))
                )
                return result

        # 回退：查找最后一个observation事件
        for event in reversed(events):
            if event.get("type") == "observation":
                result = {
                    "status": "success",
                    "answer": event.get("content", ""),
                    "data": event.get("data", {})
                }
                logger.warning(
                    "agent_finish_event_not_found_using_observation",
                    answer_length=len(result["answer"]),
                    observation_keys=list(event.get("data", {}).keys()) if isinstance(event.get("data"), dict) else []
                )
                return result

        logger.error("no_result_event_found_in_sub_agent_events")
        return {
            "status": "failed",
            "answer": "子Agent未返回结果",
            "data": {}
        }

    def _get_mode_name(self, mode: str) -> str:
        """获取模式的友好名称"""
        mode_names = {
            "office": "办公Agent",
            "assistant": "助手Agent",
            "query": "问数Agent",
            "report": "报告Agent",
            "ops": "运维管理Agent",
            "code": "编程Agent",
        }
        return mode_names.get(mode, mode)


    @staticmethod
    def _validate_structured_result(answer: str, schema: Dict[str, Any]):
        structured_result = extract_structured_result(answer)
        if structured_result is None:
            return None, [{
                "path": "$",
                "expected": "JSON result matching result_schema",
                "got": "no structured JSON result",
            }]
        violations = validate_result_schema(structured_result, schema)
        # 交付文件只核验真实存在；格式与业务完整性不属于 DAG 交接层。
        # 违规并入同一校验错误通道，由既有修复轮喂回原子会话修正。
        if isinstance(structured_result, dict):
            violations = violations + validate_deliverable_entries(structured_result.get("deliverables"))
        return structured_result, violations

    def _extract_file_paths(self, events: list) -> list:
        """Extract file handles from current tool_result and legacy events."""
        file_paths: List[str] = []

        def add(value: Any) -> None:
            values = value if isinstance(value, list) else [value]
            for item in values:
                if isinstance(item, str) and item.strip() and item not in file_paths:
                    file_paths.append(item)

        def collect(mapping: Any) -> None:
            if not isinstance(mapping, dict):
                return
            for key in (
                "file_path",
                "report_file_path",
                "file_paths",
                "report_file_paths",
                "data_file_paths",
            ):
                add(mapping.get(key))
            metadata = mapping.get("metadata")
            if isinstance(metadata, dict):
                for key in ("file_path", "report_file_path", "file_paths", "report_file_paths"):
                    add(metadata.get(key))
            resources = mapping.get("resources")
            if isinstance(resources, list):
                for resource in resources:
                    if isinstance(resource, dict):
                        locator = resource.get("locator")
                        if isinstance(locator, dict):
                            add(locator.get("path"))

        for event in events:
            if event.get("type") == "observation":
                collect(event)
                collect(event.get("data"))
            elif event.get("type") == "tool_result":
                data = event.get("data")
                collect(data)
                result = data.get("result") if isinstance(data, dict) else None
                collect(result)
                collect(result.get("data") if isinstance(result, dict) else None)
        return file_paths

    def _summarize_child_evidence(
        self,
        events: list,
        *,
        max_items: int = 12,
        max_summary_chars: int = 200,
    ) -> str:
        """汇总子 Agent 已完成的工具调用与产物，供修复轮在缺失上下文时引用。

        修复轮若从空白上下文启动，模型看不到本轮已取到的数据（历史上曾因此
        交出空壳信封被协议校验拒绝）；这里把已执行的工具、成败、产物路径和
        摘要压成短文本，拼进修复提示。
        """
        lines: List[str] = []
        for event in events:
            kind = event.get("type")
            if kind in {"tool_call", "tool_use"}:
                tool = str(
                    (event.get("data") or {}).get("tool_name")
                    or event.get("tool_name")
                    or event.get("tool")
                    or "unknown"
                )
                lines.append(f"- 发起调用 {tool}")
            elif kind in ("observation", "tool_result"):
                data = event.get("data")
                result = None
                if isinstance(data, dict):
                    result = (
                        data["result"]
                        if isinstance(data.get("result"), dict)
                        else data
                    )
                if not isinstance(result, dict):
                    continue
                tool = str(
                    (data.get("tool_name") if isinstance(data, dict) else None)
                    or (data.get("name") if isinstance(data, dict) else None)
                    or result.get("tool_name")
                    or "tool"
                )
                success = result.get("success")
                status = "成功" if success is not False else "失败"
                metadata = result.get("metadata")
                file_path = result.get("file_path") or (
                    metadata.get("file_path") if isinstance(metadata, dict) else None
                )
                summary = str(result.get("summary") or "")[:max_summary_chars]
                piece = f"- {tool}: {status}"
                if file_path:
                    piece += f"，产物 {file_path}"
                if summary:
                    piece += f"；摘要：{summary}"
                # execute_python 的数值结论在 stdout 里，summary 只有"执行成功"一句。
                # 不带回 stdout 尾部，修复轮看到的证据就是一堆空壳调用记录，
                # 模型只能报"无可引用数值"——历史事故的直接来源。
                if tool == "execute_python":
                    stdout = str(result.get("stdout") or "").strip()
                    if stdout:
                        tail = stdout[-_REPAIR_STDOUT_CHARS:]
                        piece += f"\n  stdout 尾部：{tail}"
                lines.append(piece)
            if len(lines) >= max_items:
                break
        file_paths = self._extract_file_paths(events)
        if file_paths:
            shown = ", ".join(file_paths[:8])
            extra = f"（共 {len(file_paths)} 个）" if len(file_paths) > 8 else ""
            lines.append(f"- 已保存产物：{shown}{extra}")
        return "\n".join(lines)

    @staticmethod
    def _format_imported_resource_lines(refs: List[Dict[str, Any]]) -> List[str]:
        lines = []
        for ref in refs:
            details = [
                f"resource_id={ref['resource_id']}",
                f"kind={ref.get('kind') or 'unknown'}",
            ]
            if ref.get("file_path"):
                details.append(f"file_path={ref['file_path']}")
            lines.append(f"- {ref.get('label') or ref['resource_id']} | " + " | ".join(details))
        return lines

    @staticmethod
    def _extract_resource_ids(events: list) -> List[str]:
        resource_ids: List[str] = []

        def add(values: Any) -> None:
            if not isinstance(values, list):
                return
            for value in values:
                text = str(value or "").strip()
                if text and text not in resource_ids:
                    resource_ids.append(text)

        for event in events:
            data = event.get("data") if isinstance(event, dict) else None
            if not isinstance(data, dict):
                continue
            add(data.get("changed_resource_ids"))
            result = data.get("result")
            if not isinstance(result, dict):
                continue
            tracking = result.get("resource_tracking")
            if isinstance(tracking, dict) and tracking.get("durable") is True:
                add(tracking.get("resource_ids"))
        return resource_ids

    async def _collect_resource_refs(
        self,
        events: list,
        *,
        session_id: str,
        service: Any,
    ) -> List[Dict[str, Any]]:
        refs: List[Dict[str, Any]] = []
        for resource_id in self._extract_resource_ids(events):
            stored = await service.get_resource(session_id, resource_id, status="active")
            if stored is not None:
                refs.append(stored_resource_ref(stored))
        return refs

    def _extract_chart_urls(self, events: list) -> list:
        """从事件流中提取所有图表URL（用于前端渲染）"""
        import re
        chart_urls = []
        for event in events:
            if event.get("type") == "observation":
                # 从markdown_image中提取
                content = event.get("content", "")
                if "![" in content:
                    urls = re.findall(r'\(/api/image/[^\)]+\)', content)
                    chart_urls.extend([url[1:-1] for url in urls])

                # 从visuals字段中提取（支持多种嵌套结构）
                # 1. 直接在event的visuals字段
                if "visuals" in event and isinstance(event["visuals"], list):
                    for visual in event["visuals"]:
                        if isinstance(visual, dict):
                            if "payload" in visual and isinstance(visual["payload"], dict):
                                if "image_url" in visual["payload"]:
                                    chart_urls.append(visual["payload"]["image_url"])

                # 2. 在observation.visuals字段
                obs_data = event.get("data", {})
                observation = obs_data.get("observation", {})
                if "visuals" in observation and isinstance(observation["visuals"], list):
                    for visual in observation["visuals"]:
                        if isinstance(visual, dict):
                            if "payload" in visual and isinstance(visual["payload"], dict):
                                if "image_url" in visual["payload"]:
                                    chart_urls.append(visual["payload"]["image_url"])

                # 从data字段中的chart_urls数组提取
                if "data" in event and isinstance(event["data"], dict):
                    if "chart_urls" in event["data"] and isinstance(event["data"]["chart_urls"], list):
                        chart_urls.extend(event["data"]["chart_urls"])
        return list(set(chart_urls))  # 去重

    def _extract_image_paths(self, events: list) -> list:
        """从事件流中提取所有图片本地路径（用于文件操作）"""
        image_paths = []
        for event in events:
            if event.get("type") == "observation":
                obs_data = event.get("data", {})
                observation = obs_data.get("observation", {})

                # 1. 从observation的image_path字段提取
                if isinstance(observation, dict):
                    if "image_path" in observation:
                        image_paths.append(observation["image_path"])
                    # 从visuals字段中提取本地路径
                    if "visuals" in observation and isinstance(observation["visuals"], list):
                        for visual in observation["visuals"]:
                            if isinstance(visual, dict):
                                # 从payload中提取image_path
                                if "payload" in visual and isinstance(visual["payload"], dict):
                                    payload = visual["payload"]
                                    if "image_path" in payload:
                                        image_paths.append(payload["image_path"])
                                    # 同时提取file_path（有些工具用这个字段）
                                    if "file_path" in payload:
                                        image_paths.append(payload["file_path"])

                # 2. 从data字段的根级别提取
                if isinstance(obs_data, dict):
                    if "image_path" in obs_data:
                        image_paths.append(obs_data["image_path"])
                    if "file_path" in obs_data:
                        # 判断是否为图片文件（.png/.jpg/.jpeg等）
                        file_path = obs_data["file_path"]
                        if file_path and any(ext in file_path.lower() for ext in ['.png', '.jpg', '.jpeg', '.gif', '.svg']):
                            image_paths.append(file_path)

        return list(set(image_paths))  # 去重

    def _extract_tool_calls(self, events: list) -> list:
        """从事件流中提取工具调用记录（兼容 tool_use / tool_call 两种形态）"""
        tool_calls = []
        for event in events:
            kind = event.get("type")
            if kind == "tool_use":
                data = event.get("data") if isinstance(event.get("data"), dict) else {}
                tool_calls.append({
                    "tool": data.get("tool_name", ""),
                    "args": data.get("input") or {},
                })
            elif kind == "tool_call":
                tool_calls.append({
                    "tool": event.get("generator", event.get("tool", "")),
                    "args": event.get("args", {})
                })
        return tool_calls

    def _extract_human_feedback(self, events: list) -> Optional[Dict[str, Any]]:
        """Preserve a child Agent's pending UI handoff for the parent session."""

        for event in reversed(events):
            if event.get("type") != "tool_result":
                continue
            result = (event.get("data") or {}).get("result")
            data = result.get("data") if isinstance(result, dict) else None
            feedback = data.get("human_feedback") if isinstance(data, dict) else None
            if isinstance(feedback, dict) and feedback.get("required"):
                return feedback
        return None

    def _get_parent_mode(self, context: Optional[Any]) -> str:
        """从context获取父Agent模式"""
        if getattr(context, "runtime_mode", None):
            return context.runtime_mode
        if context and hasattr(context, 'manual_mode'):
            return context.manual_mode
        # 尝试从memory_manager获取
        if context and hasattr(context, 'memory_manager'):
            mm = context.memory_manager
            if hasattr(mm, 'mode'):
                return mm.mode
        return "assistant"  # 默认社交模式

    def _should_auto_reuse_session(
        self,
        target_mode: Optional[str],
        session_id: Optional[str],
        force_new_session: bool,
        force_isolated_session: bool
    ) -> bool:
        """
        判断是否允许自动复用最近的子Agent session。

        office 子Agent默认创建新session，避免复用旧办公任务上下文。
        需要连续对话时，调用方应显式传入 session_id。
        """
        if session_id or force_new_session or force_isolated_session:
            return False
        return target_mode not in {"office", "assistant"}

    def _generate_session_id(self, parent_mode: str, child_mode: str) -> str:
        """生成子Agent session_id"""
        return f"{parent_mode}__to__{child_mode}__{uuid.uuid4().hex}"

    @staticmethod
    def _compact_execution_event(event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        kind = event.get("type")
        if kind == "tool_use":
            kind = "tool_call"
        if kind not in {"tool_call", "tool_result", "agent_finish"}:
            return None
        data = event.get("data") or {}
        if not isinstance(data, dict):
            data = {}
        entry: Dict[str, Any] = {"type": kind}
        trace_id = event.get("_trace_id")
        if trace_id:
            entry["id"] = str(trace_id)
        timestamp = event.get("_recorded_at") or event.get("timestamp")
        if timestamp:
            entry["timestamp"] = str(timestamp)
        if kind in {"tool_call", "tool_result"}:
            entry["tool_name"] = str(
                data.get("tool_name") or data.get("name") or event.get("generator")
                or event.get("tool") or "unknown"
            )[:120]
        if kind == "tool_result":
            result = data.get("result")
            entry["success"] = not bool(data.get("is_error")) and not (
                isinstance(result, dict) and result.get("success") is False
            )
        return entry

    @staticmethod
    def _persist_turn_start(*, session_id: str, user_query: str, task_id: str) -> None:
        """Make the current task visible while the child is still running."""
        session = session_manager.get_session(session_id)
        if session is None:
            return
        last = session.conversation_history[-1] if session.conversation_history else {}
        if last.get("role") != "user" or last.get("content") != user_query:
            session.conversation_history.append({
                "id": f"{task_id}:user:{uuid.uuid4().hex}",
                "role": "user",
                "content": user_query,
                "timestamp": datetime.now().isoformat(),
            })
            session_manager.append_session_transcript(session, update_timestamp=True)

    @classmethod
    def _persist_execution_event(cls, session_id: str, event: Dict[str, Any]) -> None:
        """Append one sanitized tool event so inspectors can follow live progress."""
        entry = cls._compact_execution_event(event)
        if entry is None:
            return
        session = session_manager.get_session(session_id)
        if session is None:
            return
        history = list(session.metadata.get("execution_history") or [])
        entry["sequence"] = int(history[-1].get("sequence") or 0) + 1 if history else 1
        history.append(entry)
        session.metadata["execution_history"] = history[-500:]
        session_manager.save_session_metadata(session, update_timestamp=True)

    def _update_session(
        self,
        session_id: str,
        parent_mode: str,
        child_mode: str,
        user_query: str,
        assistant_answer: str,
        result_events: List[Dict],
        task_id: Optional[str] = None,
        parent_task_id: Optional[str] = None,
        task_contract: Optional[Dict[str, Any]] = None,
        result_schema: Optional[Dict[str, Any]] = None,
        result_status: Optional[str] = None,
        validation_errors: Optional[List[Dict[str, str]]] = None,
        workflow_snapshot: Optional[Dict[str, Any]] = None,
    ):
        """更新子Agent session"""
        # 加载或创建session
        session = session_manager.get_session(session_id)

        if not session:
            # 创建新session
            session = Session(
                session_id=session_id,
                query=user_query,
                parent_mode=parent_mode,
                child_mode=child_mode,
                is_sub_agent_session=True
            )

        # 添加对话历史
        last_message = session.conversation_history[-1] if session.conversation_history else {}
        if last_message.get("role") != "user" or last_message.get("content") != user_query:
            session.conversation_history.append({
                "role": "user",
                "content": user_query,
                "timestamp": datetime.now().isoformat()
            })

        if task_id or parent_task_id or task_contract or result_schema:
            workflow = dict(session.metadata.get("workflow") or {})
            workflow.update({
                "protocol_version": "workflow.v1",
                "task_id": task_id,
                "parent_task_id": parent_task_id,
                "task_type": (task_contract or {}).get("task_type"),
                "task_contract": task_contract,
                "result_schema": result_schema,
                "status": result_status or "completed",
                "validation_errors": validation_errors or [],
                "workflow_runtime": workflow_snapshot or workflow.get("workflow_runtime") or {},
                "updated_at": datetime.now().isoformat(),
            })
            session.metadata["workflow"] = workflow
            # Keep a compact, durable trace beside the child transcript. Raw tool
            # inputs and outputs can be large or sensitive and are deliberately omitted.
            history = list(session.metadata.get("execution_history") or [])
            persisted_ids = {str(item.get("id")) for item in history if item.get("id")}
            for event in result_events:
                entry = self._compact_execution_event(event)
                if entry is None or entry.get("id") in persisted_ids:
                    continue
                entry["sequence"] = int(history[-1].get("sequence") or 0) + 1 if history else 1
                history.append(entry)
            session.metadata["execution_history"] = history
        session.conversation_history.append({
            "role": "assistant",
            "content": assistant_answer,
            "timestamp": datetime.now().isoformat()
        })

        # 提取并添加file_paths（visual_ids不再提取，社交模式用chart_urls渲染图片）
        file_paths = self._extract_file_paths(result_events)

        # 去重后添加
        # Data resources are persisted by the unified resource service.

        # 保存session（更新时间戳）
        session_manager.save_session(session, update_timestamp=True)

        logger.info(
            "session_updated",
            session_id=session_id,
            conversation_length=len(session.conversation_history),
            data_count=0
        )

    @staticmethod
    def _persist_workflow_snapshot(
        *,
        session_id: str,
        query: str,
        parent_mode: str,
        child_mode: str,
        task_id: str,
        parent_task_id: Optional[str],
        snapshot: Dict[str, Any],
    ) -> None:
        """Persist runtime state independently from the final transcript."""
        if not session_id:
            return
        session = session_manager.get_session(session_id)
        if session is None:
            session = Session(
                session_id=session_id,
                query=query,
                parent_mode=parent_mode,
                child_mode=child_mode,
                is_sub_agent_session=True,
            )
        session.metadata["workflow_runtime"] = snapshot
        workflow = dict(session.metadata.get("workflow") or {})
        workflow.update({
            "protocol_version": "workflow.v1",
            "task_id": task_id,
            "parent_task_id": parent_task_id,
            "status": "running",
            "workflow_runtime": snapshot,
            "updated_at": datetime.now().isoformat(),
        })
        session.metadata["workflow"] = workflow
        session_manager.save_session_metadata(session, update_timestamp=True)

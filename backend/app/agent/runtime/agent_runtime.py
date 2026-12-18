"""Decomposed ReAct runtime."""

from __future__ import annotations

import json
from contextlib import aclosing
from dataclasses import dataclass
import asyncio
from pathlib import Path
from datetime import datetime
from typing import Any, AsyncGenerator, Dict, List, Optional
from uuid import uuid4

import structlog

from app.services.context_trajectory import capture_context_step, current_context_step

from .assistant_stream_buffer import AssistantStreamBuffer
from .conversation_writer import ConversationWriter
from .event_bus import RuntimeEventBus
from .finalizer import Finalizer
from .observation_processor import ObservationProcessor
from .tool_coordinator import ToolCoordinator
from .tool_loop_guard import build_no_progress_reminder
from .transcript_repairer import TranscriptRepairer
from .types import PlannerResult, RunState, ToolCall
from .cancellation import AgentRunCancelled, await_unkillable, cancellation_registry
from .question_interactions import (
    QuestionInteractionUnavailable,
    QuestionTargetStale,
    SAME_RUN,
    bind_question_target,
    new_question_interaction,
    question_interaction_store,
)
from ..user_questions import format_answers
from .mode_capabilities import WEB_ASSISTANT_HIDDEN_TOOLS, supports_native_multimodal
from .ownership import run_ownership_registry
from .steering import steering_registry
from .time_budget import TimeBudget
from ..context.context_diagnostics import ContextDiagnostics
from ..resources.chart_placeholders import ChartDraftFilter
from ..workflow.mode_workflows import (
    allowed_tools as fixed_workflow_allowed_tools,
    can_complete as fixed_workflow_can_complete,
    current_phase as fixed_workflow_current_phase,
    get_mode_workflow,
    observe_tool_results as observe_fixed_workflow_tool_results,
    render_phase_prompt,
)

logger = structlog.get_logger()


def _same_user_content(left: Any, right: Any) -> bool:
    """比较两条用户消息内容是否等价（仅纯文本或块列表两种形态）。"""
    if isinstance(left, str) and isinstance(right, str):
        return left.strip() == right.strip()
    if isinstance(left, list) and isinstance(right, list):
        return left == right
    return False

# 无进展熔断阈值（硬编码，与 ToolLoopGuard 同风格）：连续 N 轮既无成功工具结果
# 也无正文输出即进入倒数。无步数上限模式下，它接管原迭代上限的失控保护职能
# （仅交互路径启用；time_budget 节点有自己的空转检测）。达到阈值时先注入
# 一条调整提醒并放行一轮，仍无进展才真正熔断。
NO_PROGRESS_ITERATION_LIMIT = 8
# 上下文预算超限后的强制压缩上限：每次失败都会重跑压缩，但必须封顶，
# 防止固定上下文（system+工具 schema）本身超限时无界空转。
MAX_CONTEXT_BUDGET_COMPACTIONS = 3
TODO_REMINDER_INTERVAL = 10
_TODO_REMINDER_PREFIX = "【系统提醒】计划清单"


def _todo_messages_since_activity(messages: List[Dict[str, Any]]) -> int:
    """Seed the counter once from the available restored history."""
    count = 0
    for message in reversed(messages):
        content = message.get("content")
        if message.get("role") == "user" and isinstance(content, str) and content.startswith(_TODO_REMINDER_PREFIX):
            break
        if message.get("role") != "assistant":
            continue
        if isinstance(content, list) and any(
            isinstance(block, dict)
            and block.get("type") == "tool_use"
            and block.get("name") in {"todo_write", "TodoWrite"}
            for block in content
        ):
            break
        count += 1
        if count >= TODO_REMINDER_INTERVAL:
            break
    return count


def _records_have_progress(records) -> bool:
    """普通空查不重置无进展计数，统计零值和部分结果仍可算作进展。"""
    for record in records or []:
        result = record.get("result") if isinstance(record, dict) else None
        if not isinstance(result, dict):
            return True
        if result.get("status") != "empty" and result.get("success") is not False:
            return True
    return False


def _round_tool_signatures(records) -> frozenset:
    """本轮工具调用签名集合（tool + 规范化 args），用于纯重复轮判定。"""
    signatures = set()
    for record in records or []:
        if not isinstance(record, dict):
            continue
        signatures.add(json.dumps(
            {"tool": record.get("tool_name"), "args": record.get("tool_input", {})},
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        ))
    return frozenset(signatures)


def _round_progress(records, previous_signatures: frozenset | None) -> tuple[bool, frozenset | None]:
    """判定本轮工具记录是否算进展，并返回更新后的签名基准。

    纯重复轮（本轮全部调用与上一轮签名集合完全相同）即使全部成功也不算
    进展——重复执行确定性调用不会产生新信息（循环守卫已对齐 ZCode 不拦截，
    此规则让无进展熔断能兜住「重复成功调用」型空转）。空记录轮（压缩/纯文本）
    不改变基准。
    """
    # A plan update is bookkeeping, not a new business result. Keep the
    # previous business signature through Todo-only rounds as well.
    business_records = [
        record for record in (records or [])
        if not isinstance(record, dict) or record.get("tool_name") not in {"todo_read", "todo_write", "TodoRead", "TodoWrite"}
    ]
    signatures = _round_tool_signatures(business_records)
    pure_repeat = bool(signatures) and signatures == previous_signatures
    progress = _records_have_progress(business_records) and not pure_repeat
    return progress, (signatures or previous_signatures)


class CustomAgentTerminalError(RuntimeError):
    """A custom scheduled Agent reached a non-retryable terminal failure."""


@dataclass
class AgentRuntimeConfig:
    memory_manager: Any
    planner: Any
    tool_executor: Any
    context_builder: Any
    # None = 无步数上限（对齐 ZCode）：终止只由任务完成/用户取消/熔断护栏决定，
    # 上下文增长由 context_builder 的阈值压缩接管。显式传值仍作兜底上限。
    max_iterations: Optional[int] = None
    enhance_with_history: bool = True
    enable_reasoning: bool = False
    is_interruption: bool = False
    knowledge_base_ids: Optional[list] = None
    agent_logger: Any = None
    schema_injector: Any = None
    cancel_event: Optional[asyncio.Event] = None
    attachments: Optional[List[Dict[str, Any]]] = None
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None
    auto_profile: Optional[str] = None
    runtime_mode: Optional[str] = None
    user_identifier: Optional[str] = None
    board_context: Optional[Dict[str, Any]] = None
    extra_tool_names: Optional[List[str]] = None
    runtime_metadata: Optional[Dict[str, Any]] = None


class AgentRuntime:
    """Runtime implementation with explicit finalization and transcript writes."""

    # 每次运行最多自愈几次截断工具参数；超过即视为上游持续故障，按致命错误结束。
    MAX_TRUNCATED_TOOL_CALL_RECOVERIES = 3

    def __init__(self, config: AgentRuntimeConfig) -> None:
        self.config = config
        self.memory = config.memory_manager
        self.planner = config.planner
        self.executor = config.tool_executor
        self.context_builder = config.context_builder
        self.events = RuntimeEventBus()
        self.writer = ConversationWriter(self.memory)
        self.finalizer = Finalizer(self.writer, self.events, agent_logger=config.agent_logger)
        self.tool_coordinator = ToolCoordinator(
            self.executor,
            knowledge_base_ids=config.knowledge_base_ids,
            schema_injector=config.schema_injector,
        )
        self.observation_processor = ObservationProcessor(self.finalizer, self.events, memory_manager=self.memory)
        self.transcript_repairer = TranscriptRepairer()
        self.context_diagnostics = ContextDiagnostics()

    async def run(
        self,
        user_query: str,
        initial_messages: Optional[List[Dict[str, Any]]] = None,
        mode: str = "expert",
    ) -> AsyncGenerator[Dict[str, Any], None]:
        state = RunState(
            session_id=self.memory.session_id,
            user_query=user_query,
            mode=mode,
            enhance_with_history=self.config.enhance_with_history,
            board_context=self.config.board_context,
        )
        # 子 Agent 的修复轮复用了会话但会新建 RunState：允许调用方显式传入
        # 固定工作流进度，避免 acquire/normalize 重跑或 allow_completion=False 卡死。
        runtime_metadata = getattr(self.config, "runtime_metadata", None)
        initial_fixed_progress = (
            runtime_metadata.get("fixed_workflow_progress")
            if isinstance(runtime_metadata, dict)
            else None
        )
        if isinstance(initial_fixed_progress, dict) and initial_fixed_progress:
            state.fixed_workflow_progress = dict(initial_fixed_progress)
        state.deferred_tool_names = self._setup_deferred_tools(state)
        self.executor.resource_run_id = state.run_id
        # 视图回执按 run 归属；工具执行时从可信运行元数据取 run_id 登记待回执。
        runtime_metadata_map = getattr(self.executor, "runtime_metadata", None)
        if isinstance(runtime_metadata_map, dict):
            runtime_metadata_map["run_id"] = state.run_id

        if self.config.cancel_event is not None:
            if not await cancellation_registry.attach_run_id(
                state.session_id, self.config.cancel_event, state.run_id
            ):
                raise AgentRunCancelled("session_run_registration_rejected")
        await run_ownership_registry.register(state.session_id, state.run_id)
        await steering_registry.register(state.session_id, state.run_id, state.mode)
        try:
            from app.services.model_trajectory import trajectory_scope
            with trajectory_scope(state.session_id, run_id=state.run_id):
                async with capture_context_step(
                    state.session_id, state.run_id, state.mode, 0,
                    phase="run", cancellation_error=AgentRunCancelled,
                ) as run_step:
                    async with aclosing(self._run(state, initial_messages)) as events:
                        async for event in events:
                            event = self._with_run_identity(state, event)
                            if event.get("type") in {"complete", "fatal_error", "interrupted"}:
                                await run_step.record_runtime_event(event)
                            todo_update = self._todo_update_from_result(state, event)
                            yield event
                            if todo_update is not None:
                                yield self._with_run_identity(state, todo_update)
        finally:
            await steering_registry.unregister(state.session_id, state.run_id)
            from .view_receipts import view_receipt_registry

            await view_receipt_registry.unregister_run(state.run_id)

    def _with_run_identity(self, state: RunState, event: Dict[str, Any]) -> Dict[str, Any]:
        event.setdefault("session_id", state.session_id)
        event.setdefault("run_id", state.run_id)
        data = event.setdefault("data", {})
        if isinstance(data, dict):
            data.setdefault("session_id", state.session_id)
            data.setdefault("run_id", state.run_id)
        return event

    def _setup_deferred_tools(self, state: RunState) -> frozenset:
        """deferred tools 启用装配：注入 tool_search 动态工具并返回存根化集合。

        未 opt-in 的模式返回空集（零行为变化）。tool_search 按运行模式构造
        （mode 烘焙进实例），走 submit_result 同款 executor 注册表动态注入 +
        _allowed_tool_names_for_state 补名 + _run_planner_stream 回填路径，
        不进全局注册表，非 opt-in 模式不产生任何泄漏。
        插件宿主模式下，已启用插件的延迟工具同样进存根集与检索候选。
        """
        from app.agent.prompts.tool_registry import (
            compute_deferred_tool_names,
            resolve_deferred_tool_config,
        )

        try:
            config = resolve_deferred_tool_config(state.mode)
        except Exception:  # noqa: BLE001 — 配置解析异常退回现状行为
            logger.warning("deferred_tools_resolve_failed", mode=state.mode)
            config = None
        deferred_names = (
            compute_deferred_tool_names(state.mode, config) if config is not None else frozenset()
        )
        # 已启用插件的延迟工具并入存根集（插件机制 §5.1）：完整 schema 作为
        # tool_search 的额外候选。项目未开放插件时 plugin_tools 为 None，行为不变。
        plugin_tools = getattr(self.executor, "plugin_tools", None)
        plugin_candidates: Dict[str, Dict[str, Any]] = {}
        if plugin_tools is not None and plugin_tools.deferred_tools:
            from app.agent.tool_adapter import get_tool_schemas

            plugin_candidates = {
                schema["name"]: schema
                for schema in get_tool_schemas(
                    mode=state.mode, allowed_tool_names=list(plugin_tools.deferred_tools)
                )
            }
            deferred_names = frozenset(deferred_names) | frozenset(plugin_candidates)
        hidden_tools = self._web_assistant_hidden_tools(state) | self._admin_hidden_tools()
        deferred_names = deferred_names - hidden_tools
        registry = getattr(self.executor, "tool_registry", None)
        if not deferred_names or not isinstance(registry, dict):
            return frozenset()
        from app.tools.agent_tools.tool_search_tool import ToolSearchTool

        registry["tool_search"] = ToolSearchTool(
            mode=state.mode, extra_candidates=plugin_candidates, excluded_names=hidden_tools,
        )
        # 失败兜底（tool_coordinator）经 executor.runtime_metadata 读取运行模式。
        metadata = getattr(self.executor, "runtime_metadata", None)
        if isinstance(metadata, dict):
            metadata["mode"] = state.mode
        logger.info(
            "deferred_tools_enabled",
            mode=state.mode,
            deferred_count=len(deferred_names),
            always_on=sorted(config.always_on) if config is not None else [],
            plugin_deferred_count=len(plugin_candidates),
        )
        return deferred_names

    async def _run(
        self,
        state: RunState,
        initial_messages: Optional[List[Dict[str, Any]]],
    ) -> AsyncGenerator[Dict[str, Any], None]:
        deterministic_error_count = 0
        # 最近一次瞬时可重试故障（限流/过载/超时）；迭代预算耗尽时用它决定
        # 终局文案——反复 504 不属于“任务太复杂”，不该问用户“是否继续”。
        last_transient_error: Optional[Exception] = None
        try:
            if self.config.agent_logger:
                run_id = self.config.agent_logger.start_new_run(
                    session_id=state.session_id,
                    query=state.user_query,
                    metadata={
                        "enhance_with_history": state.enhance_with_history,
                        "runtime": "decomposed",
                        "runtime_mode": self.config.runtime_mode or state.mode,
                        "user_identifier": self.config.user_identifier,
                    },
                )
                logger.info("agent_runtime_run_started", run_id=run_id)

            self.planner.is_interruption = self.config.is_interruption
            self.writer.load_initial_history_if_needed(initial_messages)

            # 知识问答模式，或声明 first_turn_evidence 的助手入口：首轮固定预取证据包。
            if (state.mode or "").lower() == "knowledge" or self.context_builder.first_turn_evidence:
                async with capture_context_step(
                    state.session_id, state.run_id, state.mode, state.iteration, phase="knowledge_prefetch"
                ):
                    await self._prefetch_knowledge_evidence(state)

            yield self.events.start(state)

            workflow_definition = get_mode_workflow(state.mode)
            # 时间预算模式（自由 agent 工作流节点，runtime_metadata.time_budget 下发）：
            # 轮次不是工作量单位，取消轮次硬限，墙钟时间 + 空转熔断接管预算；
            # 预算耗尽原地续跑（同实例、上下文不动），不打断进行中的工具调用。
            time_budget = TimeBudget.from_runtime_metadata(self.config.runtime_metadata)
            if time_budget is not None:
                logger.info(
                    "time_budget_enabled",
                    session_id=state.session_id,
                    soft_seconds=time_budget.spec.soft_seconds,
                    hard_seconds=time_budget.spec.hard_seconds,
                )
            # 无步数上限（None）时循环只由任务完成/取消/熔断护栏终止；固定工作流
            # 不再用阶段预算之和封顶主循环（阶段推进仍由 observe_tool_results 的
            # max_attempts 约束）。time_budget 模式天然无步数限制。
            iteration_limit = (
                None
                if time_budget is not None
                else self.config.max_iterations
            )
            no_progress_count = 0
            while (iteration_limit is None or state.iteration < iteration_limit) and not state.task_completed:
                self._raise_if_cancelled()
                if time_budget is not None:
                    decision = time_budget.check()
                    if decision.prompt:
                        # 预算提示以用户消息注入下一轮上下文（续跑/收尾/推进指令）
                        self.writer.add_user_message(decision.prompt)
                    if decision.action == "stop":
                        state.budget_termination = decision.reason
                        logger.info(
                            "time_budget_terminated",
                            session_id=state.session_id,
                            reason=decision.reason,
                            iterations=state.iteration,
                        )
                        break
                state.iteration += 1
                progress_seq_before = state.progress_seq
                try:
                    async with capture_context_step(
                        state.session_id, state.run_id, state.mode, state.iteration,
                        cancellation_error=AgentRunCancelled,
                    ) as step:
                        async for event in self._apply_steering_inputs(state):
                            await step.record_runtime_event(event)
                            yield event
                        async for event in self._apply_view_receipts(state):
                            await step.record_runtime_event(event)
                            yield event
                        async for event in self._run_iteration(state):
                            if event.get("type") != "interaction_resolved":
                                self._raise_if_cancelled()
                            await step.record_runtime_event(event)
                            yield event
                    if time_budget is not None:
                        time_budget.on_turn_end(had_tool_call=state.last_turn_tool_calls > 0)
                    elif not state.task_completed and state.progress_seq == progress_seq_before:
                        # 交互路径的无进展熔断（time_budget 路径有自己的空转检测）
                        no_progress_count += 1
                        if no_progress_count >= NO_PROGRESS_ITERATION_LIMIT:
                            if not state.no_progress_reminder_sent:
                                # 熔断前最后一次调整机会：与 ToolLoopGuard 共用提醒
                                # 注入通道，放行一轮；仍无进展才真正熔断。
                                state.no_progress_reminder_sent = True
                                self._queue_no_progress_reminder(state, no_progress_count)
                                logger.warning(
                                    "agent_runtime_no_progress_reminder",
                                    iteration=state.iteration,
                                    consecutive_no_progress=no_progress_count,
                                )
                                continue
                            logger.warning(
                                "agent_runtime_no_progress_breaker",
                                iteration=state.iteration,
                                consecutive_no_progress=no_progress_count,
                            )
                            self._ensure_user_message_written(state)
                            deferred_event = await self._close_steering_event(state)
                            if deferred_event:
                                yield deferred_event
                            # 统一收尾：先停用工具让模型基于已有结果总结，
                            # 总结失败/为空才退回 finalizer 的最后兜底文案。
                            async for event in self._finalize_with_tool_less_summary(
                                state,
                                reason="连续多轮没有产生新的进展（重复调用、空结果或无有效输出）",
                            ):
                                yield event
                            if not state.task_completed:
                                async for event in self.finalizer.no_progress(state):
                                    yield event
                            return
                    else:
                        no_progress_count = 0
                        state.no_progress_reminder_sent = False
                    deterministic_error_count = 0
                    last_transient_error = None
                except AgentRunCancelled:
                    self._ensure_user_message_written(state)
                    deferred_event = await self._close_steering_event(state)
                    if deferred_event:
                        yield deferred_event
                    yield self.events.interrupted(state)
                    return
                except QuestionInteractionUnavailable:
                    # No valid handoff is possible. Surface a terminal error and
                    # let the transport clear this run's pending metadata.
                    raise
                except Exception as exc:
                    logger.error(
                        "agent_runtime_iteration_failed",
                        iteration=state.iteration,
                        error=str(exc),
                        error_type=type(exc).__name__,
                        exc_info=True,
                    )
                    # 上游掐断工具参数流（实测 6.4s 无 finish_reason）时，同负载
                    # 重投必然复现：把失败往返写进上下文，让模型缩短参数后重来。
                    # 不先 yield error，避免用户看到一次可自愈的中间态报错。
                    recovery_event = self._recover_truncated_tool_call(state, exc)
                    if recovery_event is not None:
                        yield recovery_event
                        continue
                    # 首轮规划失败时立刻落一条本轮用户消息再重试：查询原本只随
                    # 第 1 轮 user_conversation 注入、不写历史（成功路径在首个
                    # 工具交换前由 _ensure_user_message_written 补写）。不补写
                    # 的话重试轮请求只剩历史，尾部是上一轮 assistant 消息——
                    # go 网关按 assistant prefill 拒绝（400 code 10013，
                    # 2026-12-18 广东助手委派汇报连续熔断实测），且模型完全
                    # 看不到本轮任务。
                    if state.iteration == 1:
                        self._ensure_user_message_written(state)
                    if self._iteration_error_is_transient(exc):
                        last_transient_error = exc
                    yield self._iteration_error_event(state, exc)
                    if self._is_terminal_quota_error(exc):
                        terminal_error = RuntimeError(f"模型额度已耗尽，运行已停止，避免无效重试：{exc}")
                        self._ensure_user_message_written(state)
                        deferred_event = await self._close_steering_event(state)
                        if deferred_event:
                            yield deferred_event
                        async for event in self.finalizer.fatal_error(state, terminal_error):
                            yield event
                        return
                    if state.mode == "custom" and isinstance(exc, CustomAgentTerminalError):
                        self._ensure_user_message_written(state)
                        deferred_event = await self._close_steering_event(state)
                        if deferred_event:
                            yield deferred_event
                        async for event in self.finalizer.fatal_error(state, exc):
                            yield event
                        return
                    if self._is_context_overflow_error(exc):
                        # 上下文溢出（含本地预算硬校验拦截）→强制压缩后继续下一轮，
                        # 不计入熔断计数；压缩无法再缩（如 system prompt 自身超限）
                        # 或恢复次数封顶才终止，避免"压缩仍不够→每轮重跑"空转。
                        state.context_budget_compactions += 1
                        async with capture_context_step(
                            state.session_id, state.run_id, state.mode, state.iteration, phase="overflow_recovery"
                        ) as recovery:
                            compacted = await self._force_compact_for_overflow(state)
                            recovery.record("overflow_recovery", reduced=compacted)
                        if compacted and state.context_budget_compactions <= MAX_CONTEXT_BUDGET_COMPACTIONS:
                            continue
                        terminal_error = RuntimeError(
                            "上下文超限且压缩后无法继续缩减，运行已停止："
                            f"{exc}（第 {state.context_budget_compactions} 次压缩）"
                        )
                        self._ensure_user_message_written(state)
                        deferred_event = await self._close_steering_event(state)
                        if deferred_event:
                            yield deferred_event
                        async for event in self.finalizer.fatal_error(state, terminal_error):
                            yield event
                        return
                    if self._is_deterministic_model_error(exc):
                        deterministic_error_count += 1
                        if deterministic_error_count >= 2:
                            prefix = "custom Agent" if state.mode == "custom" else f"{state.mode} Agent"
                            error_type = CustomAgentTerminalError if state.mode == "custom" else RuntimeError
                            terminal_error = error_type(f"{prefix} 模型请求连续失败，已熔断: {exc}")
                            self._ensure_user_message_written(state)
                            deferred_event = await self._close_steering_event(state)
                            if deferred_event:
                                yield deferred_event
                            async for event in self.finalizer.fatal_error(state, terminal_error):
                                yield event
                            return
                    else:
                        deterministic_error_count = 0
                    if "fatal" in str(exc).lower():
                        break

            if not state.task_completed:
                self._ensure_user_message_written(state)
                deferred_event = await self._close_steering_event(state)
                if deferred_event:
                    yield deferred_event
                if last_transient_error is not None and state.mode != "custom":
                    # 迭代预算耗尽的主因是持续网关故障：直接给友好终局提示，
                    # 而不是“任务较复杂，是否继续？”（继续只会再撞 504）。
                    async for event in self.finalizer.fatal_error(state, last_transient_error):
                        yield event
                elif state.mode == "custom":
                    error = CustomAgentTerminalError(
                        f"custom Agent 在 {state.iteration} 次迭代内未形成成功或失败终态"
                    )
                    async for event in self.finalizer.fatal_error(state, error):
                        yield event
                else:
                    # 步数/时间预算耗尽同样先停用工具 + 强制模型文本收尾，
                    # 只有收尾回合失败或为空才退回 finalizer 的最后兜底文案。
                    if state.budget_termination == "stalled_no_progress":
                        summary_reason = "时间预算已用尽且连续空转"
                    elif state.budget_termination:
                        summary_reason = "时间预算已用尽"
                    else:
                        summary_reason = "已达到本轮允许的最大步骤数"
                    async for event in self._finalize_with_tool_less_summary(
                        state, reason=summary_reason
                    ):
                        yield event
                    if not state.task_completed:
                        async for event in self.finalizer.timeout(
                            state, reason=state.budget_termination
                        ):
                            yield event

        except Exception as exc:
            if isinstance(exc, AgentRunCancelled):
                self._ensure_user_message_written(state)
                deferred_event = await self._close_steering_event(state)
                if deferred_event:
                    yield deferred_event
                yield self.events.interrupted(state)
                return
            logger.error("agent_runtime_fatal_error", error=str(exc), exc_info=True)
            self._ensure_user_message_written(state)
            deferred_event = await self._close_steering_event(state)
            if deferred_event:
                yield deferred_event
            async for event in self.finalizer.fatal_error(state, exc):
                yield event

    async def _prefetch_knowledge_evidence(self, state: RunState) -> None:
        """知识问答模式/知识问答助手入口首轮固定预取：检索证据包注入系统上下文。

        仅首轮（会话无历史）执行；追问轮由 agent 按需自行调 workflow 补检索。
        失败静默降级——agent 退回原有的自主调 knowledge_qa_workflow 路径。
        """
        step = current_context_step()
        try:
            history = self.memory.session.get_messages_for_llm()
            if history:
                if step is not None:
                    step.record("knowledge_prefetch", outcome="skipped_existing_history")
                return
            from app.agent.context.knowledge_evidence import build_first_turn_evidence

            evidence = await build_first_turn_evidence(
                state.user_query,
                user_id=self.config.user_identifier,
                knowledge_base_ids=self.config.knowledge_base_ids,
            )
            if evidence:
                self.context_builder.knowledge_evidence_context = evidence
            if step is not None:
                step.record("knowledge_prefetch", outcome="evidence_ready" if evidence else "empty")
        except Exception as exc:
            if step is not None:
                step.record("knowledge_prefetch", outcome="failed", error_type=type(exc).__name__)
            logger.warning(
                "knowledge_evidence_prefetch_failed",
                session_id=state.session_id,
                query=state.user_query[:60],
                error=str(exc),
            )

    async def _run_iteration(self, state: RunState) -> AsyncGenerator[Dict[str, Any], None]:
        # 时间预算空转检测输入：本轮工具调用数（各分支覆写）
        state.last_turn_tool_calls = 0
        # 用户回合首次迭代前公告可用技能目录（只追加，不占系统提示词与工具 schema）。
        async for event in self._announce_skill_catalog(state):
            yield event
        prepared_tool_schemas, stubbed_names = self._prepare_planner_tool_schemas(
            state,
            self.memory.session.get_messages_for_llm(),
        )
        context_result, conversation_history = await self._build_context(
            state,
            tool_schemas=prepared_tool_schemas,
        )
        attachments = self._effective_attachments(state)
        self._record_visual_context(state, attachments)
        if supports_native_multimodal(state.mode) and attachments:
            from .multimodal import build_anthropic_user_content, build_persisted_user_content

            state.user_message_content = build_anthropic_user_content(
                state.user_query,
                attachments,
            )
            state.persisted_user_message_content = build_persisted_user_content(
                state.user_query,
                attachments,
            )
        elif supports_native_multimodal(state.mode):
            state.user_message_content = None
        self._raise_if_cancelled()
        planner_result = None
        streaming_tool_executor = None
        async for event in self._run_planner_stream(
            state,
            context_result,
            conversation_history,
            tool_schemas=prepared_tool_schemas,
            stubbed_names=stubbed_names,
        ):
            self._raise_if_cancelled()
            if event.get("type") == "_planner_done":
                planner_result = event["planner_result"]
                streaming_tool_executor = event["streaming_tool_executor"]
            else:
                yield event

        if planner_result is None or streaming_tool_executor is None:
            raise RuntimeError("Planner stream ended without a result")

        action = planner_result.action or {"type": "ERROR", "error": "no action"}
        action_type = action.get("type", "ERROR")
        self._count_todo_response(state, action)

        if streaming_tool_executor.total_count > 0 and action_type in ("TOOL_CALL", "TOOL_CALLS"):
            state.last_turn_tool_calls = streaming_tool_executor.total_count
            async for event in self._handle_streamed_tools(state, planner_result, streaming_tool_executor):
                if event.get("type") != "interaction_resolved":
                    self._raise_if_cancelled()
                yield event
            return

        if action_type == "PLAIN_TEXT_REPLY" and planner_result.streamed_assistant_text:
            state.response_streamed = True

        for event in planner_result.pop_events:
            yield event

        if action_type == "PLAIN_TEXT_REPLY":
            workflow_definition = get_mode_workflow(state.mode)
            if workflow_definition and not fixed_workflow_can_complete(
                workflow_definition, state.fixed_workflow_progress
            ):
                observation = {
                    "success": False,
                    "error": "fixed_workflow_phase_incomplete",
                    "summary": "当前固定工作流仍处于批量取数阶段，请调用本阶段查询工具后再交付。",
                }
                self._ensure_user_message_written(state)
                self.writer.add_iteration(planner_result.thought, action, observation)
                state.last_observation = observation
                return
            delegation_absorbed = False
            async for delegation_event in self._absorb_background_delegations(
                state, planner_result, action
            ):
                if delegation_event.get("type") == "_delegation_absorbed":
                    delegation_absorbed = bool(delegation_event.get("absorbed"))
                    continue
                yield delegation_event
            if delegation_absorbed:
                return
            async for event in self._complete_response(state, planner_result, action.get("answer", "")):
                yield event
            return

        if action_type == "INTERNAL_COMPACTION":
            logger.warning(
                "internal_compaction_response_suppressed",
                iteration=state.iteration,
                reason=action.get("reason"),
            )
            # 上下文管理本身是有效进展，不计入无进展熔断
            state.progress_seq += 1
            # The compact result is runtime state, not a user response. Returning
            # lets the outer loop issue the next planning request without emitting
            # a completion or persisting the leaked summary.
            return

        if action_type in ("TOOL_CALL", "TOOL_CALLS"):
            self._raise_if_cancelled()
            state.last_turn_tool_calls = 1
            suppressed_observation = self._fixed_workflow_blocked_observation(state, action)
            if suppressed_observation is not None:
                tool_call_id = action.get("tool_call_id", f"fallback_{action.get('tool', '')}")
                tool_name = action.get("tool", "")
                observation = suppressed_observation
                records = [{
                    "tool_name": tool_name,
                    "tool_use_id": tool_call_id,
                    "tool_input": action.get("args", {}),
                    "result": observation,
                    "is_error": False,
                }]
                tool_events = [self.events.tool_result(state, tool_call_id, observation, False, tool_name)]
            else:
                observation, records, tool_events = await self.tool_coordinator.execute_legacy_action(state, action)
            progress, state.last_round_tool_signatures = _round_progress(
                records, state.last_round_tool_signatures
            )
            if progress:
                state.progress_seq += 1
            self._capture_multimodal_attachments(state, observation)
            self._capture_drawio_board_context(state, observation)
            self._ensure_user_message_written(state)
            self.writer.add_tool_exchange(records, planner_result)
            self.writer.add_iteration(planner_result.thought, action, observation)
            self._observe_fixed_workflow(state, records)
            self._enforce_custom_tool_terminal_rules(state, action, records)
            self._drain_loop_guard_reminders(state)
            for event in tool_events:
                yield event
            submitted = self._submitted_result_from_records(records)
            if submitted is not None:
                async for event in self._complete_after_submit_result(
                    state, planner_result, submitted
                ):
                    yield event
                return
            interaction = self._interaction_from_observation(observation)
            if interaction is not None:
                async for event in self._finish_for_interaction(
                    state, planner_result, interaction
                ):
                    yield event
                return
            async for event in self.observation_processor.process(state, planner_result, action, observation):
                yield event
            async for event in self._inject_completed_delegation_results(state, planner_result):
                yield event
            return

        observation = {
            "success": False,
            "error": f"Unknown action type: {action_type}",
            "summary": "任务失败：未知的 action type",
        }
        self._ensure_user_message_written(state)
        self.writer.add_iteration(planner_result.thought, action, observation)

    def _effective_attachments(self, state: RunState) -> List[Dict[str, Any]]:
        """Current-run image attachments available to native multimodal calls."""
        attachments: List[Dict[str, Any]] = []
        if (
            self.config.attachments
            and not state.initial_attachments_consumed
            and not self._should_suppress_initial_attachments(state)
        ):
            attachments.extend(self.config.attachments)
        if state.pending_attachments:
            attachments.extend(state.pending_attachments)
        return attachments

    def _record_visual_context(
        self,
        state: RunState,
        attachments: List[Dict[str, Any]],
    ) -> None:
        """Persist lightweight visual references without persisting image bytes.

        Native image blocks are current planner inputs. The session metadata is
        only an index for later turns and recovery; it is never appended to
        every prompt automatically.
        """
        memory = getattr(self, "memory", None)
        if not attachments or not hasattr(memory, "session"):
            return
        metadata = getattr(memory.session, "metadata", None)
        if not isinstance(metadata, dict):
            return
        existing = metadata.setdefault("visual_context", [])
        if not isinstance(existing, list):
            existing = []
            metadata["visual_context"] = existing

        now = datetime.now().isoformat()
        for attachment in attachments:
            if not isinstance(attachment, dict) or attachment.get("type") != "image":
                continue
            path_value = attachment.get("local_path") or attachment.get("path")
            resource_id = attachment.get("resource_id") or attachment.get("ref_id")
            key = (
                f"resource:{resource_id}" if resource_id else
                f"path:{path_value}" if path_value else
                f"name:{attachment.get('name') or 'image'}"
            )
            fingerprint: Dict[str, Any] = {}
            if path_value:
                try:
                    stat = Path(str(path_value)).stat()
                    fingerprint = {
                        "size": stat.st_size,
                        "mtime_ns": stat.st_mtime_ns,
                        "inode": getattr(stat, "st_ino", None),
                    }
                except OSError:
                    pass
            entry = next((item for item in existing if isinstance(item, dict) and item.get("key") == key), None)
            if entry is None:
                entry = {
                    "key": key,
                    "type": "image",
                    "name": attachment.get("name") or "image",
                    "mime_type": attachment.get("mime_type") or attachment.get("content_type"),
                    **({"resource_id": resource_id} if resource_id else {}),
                    **({"path": path_value} if path_value else {}),
                    "seen_count": 0,
                }
                existing.append(entry)
            entry.update({
                "last_attached_at": now,
                "last_attached_run_id": state.run_id,
                "last_attached_iteration": state.iteration,
                "seen_count": int(entry.get("seen_count") or 0) + 1,
                **({"fingerprint": fingerprint} if fingerprint else {}),
            })

        # Keep session metadata bounded while retaining the most recently used
        # visual references for recovery and explicit re-attachment.
        existing.sort(key=lambda item: str(item.get("last_attached_at") or ""))
        del existing[:-32]

    def _consume_effective_attachments(self, state: RunState) -> None:
        for attachment in self._effective_attachments(state):
            key = self._attachment_key(attachment)
            if key:
                state.consumed_attachment_keys.add(key)
        if (
            self.config.attachments
            and not state.initial_attachments_consumed
            and not self._should_suppress_initial_attachments(state)
        ):
            state.initial_attachments_consumed = True
        if state.pending_attachments:
            state.multimodal_images_consumed += sum(
                1
                for item in state.pending_attachments
                if isinstance(item, dict) and item.get("type") == "image"
            )
            state.pending_attachments.clear()

    def _consume_pending_attachments(self, state: RunState) -> None:
        for attachment in state.pending_attachments:
            key = self._attachment_key(attachment)
            if key:
                state.consumed_attachment_keys.add(key)
        state.multimodal_images_consumed += sum(
            1
            for item in state.pending_attachments
            if isinstance(item, dict) and item.get("type") == "image"
        )
        state.pending_attachments.clear()

    def _should_consume_initial_attachments_after_planner(self, state: RunState) -> bool:
        if state.mode == "board":
            return False
        return True

    @staticmethod
    def _planner_action_tool_calls(action: Optional[Dict[str, Any]]) -> List[tuple[str, Dict[str, Any]]]:
        """Return normalized tool calls from either planner action shape."""
        if not isinstance(action, dict):
            return []
        if action.get("type") == "TOOL_CALL":
            return [(str(action.get("tool") or ""), action.get("args") or {})]
        if action.get("type") == "TOOL_CALLS":
            return [
                (str(item.get("tool") or ""), item.get("args") or {})
                for item in action.get("tools") or []
                if isinstance(item, dict)
            ]
        return []

    @classmethod
    def _action_materializes_visual_output(cls, action: Optional[Dict[str, Any]]) -> bool:
        """Whether the planner has reached a visual generation/edit checkpoint.

        Reference images remain attached while the Agent is only reading
        instructions or inspecting files.  Consuming them at those calls caused
        later PPT/chart generation to run from memory instead of pixels.
        """
        visual_tools = {
            "execute_python",
            "validate_pptx",
            "create_business_chart",
            "create_drawio_board",
            "render_drawio_board_candidate",
            "edit_file",
            "write_file",
        }
        for tool_name, _args in cls._planner_action_tool_calls(action):
            if tool_name in visual_tools:
                return True
        return False

    def _consume_initial_attachments_after_drawio_board_created(self, state: RunState) -> None:
        attachments = getattr(getattr(self, "config", None), "attachments", None)
        if not attachments or state.initial_attachments_consumed:
            return
        for attachment in attachments:
            key = self._attachment_key(attachment)
            if key:
                state.consumed_attachment_keys.add(key)
        state.initial_attachments_consumed = True

    def _consume_sent_attachments_after_planner(
        self,
        state: RunState,
        action: Optional[Dict[str, Any]] = None,
    ) -> None:
        if state.mode in {"ppt"} and not self._action_materializes_visual_output(action):
            logger.info(
                "multimodal_attachments_retained_for_visual_materialization",
                session_id=state.session_id,
                run_id=state.run_id,
                iteration=state.iteration,
                mode=state.mode,
                attachment_count=len(self._effective_attachments(state)),
                planner_tools=[name for name, _ in self._planner_action_tool_calls(action)],
            )
            return
        logger.info(
            "multimodal_attachments_consumed_at_planner_checkpoint",
            session_id=state.session_id,
            run_id=state.run_id,
            iteration=state.iteration,
            mode=state.mode,
            attachment_count=len(self._effective_attachments(state)),
            planner_tools=[name for name, _ in self._planner_action_tool_calls(action)],
        )
        if state.pending_attachments:
            self._consume_pending_attachments(state)
        if self._should_consume_initial_attachments_after_planner(state):
            self._consume_effective_attachments(state)

    def _should_suppress_initial_attachments(self, state: RunState) -> bool:
        # Explicit current-turn uploads are never filtered because of restored
        # state. Images are consumed only after they have actually been sent.
        return False

    def _capture_multimodal_attachments(self, state: RunState, observation: Dict[str, Any]) -> None:
        if not supports_native_multimodal(state.mode) or not isinstance(observation, dict):
            return

        from .multimodal import MAX_IMAGES_PER_RUN, extract_multimodal_attachments

        attachments = extract_multimodal_attachments(observation)
        if not attachments:
            return

        known_keys = {
            key
            for key in (self._attachment_key(item) for item in state.pending_attachments)
            if key
        }
        filtered_attachments: List[Dict[str, Any]] = []
        for attachment in attachments:
            key = self._attachment_key(attachment)
            # A new explicit read_file(..., as_multimodal_attachment=true)
            # request is allowed to re-open a previously consumed image.  Only
            # suppress duplicates already waiting for the next planner call.
            if key and key in known_keys:
                continue
            filtered_attachments.append(attachment)
            if key:
                known_keys.add(key)

        if not filtered_attachments:
            return

        # 单次运行图片总量预算：拦截失控循环的图片累积；正常图表/画板/参考
        # 远低于上限。超限只丢弃新增图片并留痕，不中断工具结果投递。
        in_flight = sum(
            1
            for item in state.pending_attachments
            if isinstance(item, dict) and item.get("type") == "image"
        )
        remaining = MAX_IMAGES_PER_RUN - state.multimodal_images_consumed - in_flight
        if remaining <= 0:
            logger.warning(
                "multimodal_image_budget_exhausted",
                session_id=state.session_id,
                run_id=state.run_id,
                iteration=state.iteration,
                already_used=state.multimodal_images_consumed + in_flight,
                dropped=len(filtered_attachments),
                names=[item.get("name") for item in filtered_attachments],
            )
            return
        if len(filtered_attachments) > remaining:
            logger.warning(
                "multimodal_image_budget_truncated",
                session_id=state.session_id,
                run_id=state.run_id,
                iteration=state.iteration,
                kept=remaining,
                dropped=len(filtered_attachments) - remaining,
            )
            filtered_attachments = filtered_attachments[:remaining]

        state.pending_attachments.extend(filtered_attachments)
        self._record_visual_context(state, filtered_attachments)
        logger.info(
            "multimodal_attachments_captured_from_tool",
            session_id=state.session_id,
            run_id=state.run_id,
            iteration=state.iteration,
            count=len(filtered_attachments),
            names=[item.get("name") for item in filtered_attachments if isinstance(item, dict)],
        )

    @staticmethod
    def _attachment_key(attachment: Dict[str, Any]) -> Optional[str]:
        if not isinstance(attachment, dict):
            return None
        for field in ("local_path", "path", "url"):
            value = attachment.get(field)
            if isinstance(value, str) and value:
                return f"{field}:{value}"
        name = attachment.get("name")
        if isinstance(name, str) and name:
            return f"name:{name}"
        return None

    def _capture_drawio_board_context(self, state: RunState, observation: Dict[str, Any]) -> None:
        if state.mode != "board" or not isinstance(observation, dict):
            return

        for result in self._iter_drawio_observation_results(observation):
            data = result.get("data")
            if not isinstance(data, dict):
                continue
            xml = self._drawio_xml_from_result(result)
            if not xml:
                continue
            if data.get("artifact_kind") != "drawio_board":
                metadata = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
                if metadata.get("tool_name") != "create_drawio_board":
                    continue

            previous = state.board_context if isinstance(state.board_context, dict) else {}
            candidate_version_id = data.get("candidate_version_id")
            candidate_accepted = bool(data.get("candidate_accepted"))
            previous_candidate_id = previous.get("candidate_version_id")
            if candidate_version_id and previous_candidate_id and candidate_version_id != previous_candidate_id:
                state.board_quality_repair_count += 1
            if data.get("requires_visual_review") and candidate_version_id:
                state.pending_board_candidate_id = str(candidate_version_id)
            elif candidate_accepted or data.get("lifecycle_status") == "rejected":
                state.pending_board_candidate_id = None
            working_version_id = (
                data.get("working_version_id")
                or data.get("current_version_id")
                or data.get("version_id")
                or candidate_version_id
                or previous.get("working_version_id")
                or previous.get("current_version_id")
            )
            accepted_version_id = (
                data.get("accepted_version_id")
                or previous.get("accepted_version_id")
                or (
                    previous.get("current_version_id")
                    if previous.get("lifecycle_status") != "candidate"
                    else None
                )
            )
            state.board_context = {
                **previous,
                "current_xml": xml,
                "xml": xml,
                "artifact_id": data.get("artifact_id") or previous.get("artifact_id"),
                "board_id": data.get("board_id") or previous.get("board_id"),
                "title": data.get("title") or previous.get("title"),
                "revision": data.get("revision", previous.get("revision", 0)),
                "candidate_version_id": candidate_version_id or previous.get("candidate_version_id"),
                "current_version_id": working_version_id,
                "working_version_id": working_version_id,
                "accepted_version_id": accepted_version_id,
                "version_id": data.get("version_id") or previous.get("version_id"),
                "quality_status": data.get("quality_status") or previous.get("quality_status"),
                "quality_report": data.get("quality_report") or previous.get("quality_report"),
                "design_spec": data.get("design_spec") or previous.get("design_spec"),
                "theme_tokens": data.get("theme_tokens") or previous.get("theme_tokens"),
                "structural_digest": data.get("structural_digest") or previous.get("structural_digest"),
                "render_status": data.get("render_status") or previous.get("render_status"),
                "lifecycle_status": data.get("lifecycle_status") or previous.get("lifecycle_status"),
                "screenshot_ref": data.get("screenshot_ref") or previous.get("screenshot_ref"),
                "requires_visual_review": bool(data.get("requires_visual_review", False)),
            }
            state.board_context_updated_in_run = True
            self._consume_initial_attachments_after_drawio_board_created(state)
            context_builder = getattr(getattr(self, "config", None), "context_builder", None)
            if context_builder is not None:
                context_builder.board_context = state.board_context
            logger.info(
                "drawio_board_context_captured_from_tool_result",
                session_id=state.session_id,
                run_id=state.run_id,
                iteration=state.iteration,
                artifact_id=state.board_context.get("artifact_id"),
                title=state.board_context.get("title"),
                xml_chars=len(str(xml)),
            )

    @staticmethod
    def _drawio_xml_from_result(result: Dict[str, Any]) -> str:
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        for field in ("current_xml", "currentXml", "xml", "drawio_xml", "mxfile"):
            value = data.get(field)
            if isinstance(value, str) and value:
                return value

        candidate_refs: List[Dict[str, Any]] = []
        xml_ref = data.get("xml_ref")
        if isinstance(xml_ref, dict):
            candidate_refs.append(xml_ref)
        refs = result.get("refs") if isinstance(result.get("refs"), dict) else {}
        artifacts = refs.get("artifacts") if isinstance(refs.get("artifacts"), list) else []
        candidate_refs.extend(item for item in artifacts if isinstance(item, dict))

        for ref in candidate_refs:
            path_value = ref.get("local_path") or ref.get("path") or ref.get("file_path")
            if not isinstance(path_value, str) or not path_value:
                continue
            try:
                path = Path(path_value).expanduser().resolve()
                if path.is_file():
                    return path.read_text(encoding="utf-8")
            except Exception as exc:
                logger.warning(
                    "drawio_board_xml_ref_read_failed",
                    path=path_value,
                    error=str(exc),
                )
        return ""

    def _iter_drawio_observation_results(self, observation: Dict[str, Any]):
        yield observation
        tool_results = observation.get("tool_results")
        if not isinstance(tool_results, list):
            return
        for item in tool_results:
            if not isinstance(item, dict):
                continue
            result = item.get("result", item)
            if isinstance(result, dict):
                yield result

    @staticmethod
    def _steering_target_reason(item: Any, current_item: Dict[str, Any]) -> str:
        """Return a rejection reason when a queued input no longer matches the run target."""
        sent = getattr(item, "work_item", None) or {}
        if not isinstance(sent, dict) or not sent.get("subject_id"):
            return ""
        if not isinstance(current_item, dict) or not current_item.get("subject_id"):
            return ""
        if str(sent.get("subject_id")) != str(current_item.get("subject_id")):
            return "subject_changed"
        if sent.get("workbench_id") and current_item.get("workbench_id") and (
            str(sent.get("workbench_id")) != str(current_item.get("workbench_id"))
        ):
            return "workbench_changed"
        if sent.get("review_id") and current_item.get("review_id") and (
            str(sent.get("review_id")) != str(current_item.get("review_id"))
        ):
            return "review_changed"
        sent_view = sent.get("view") if isinstance(sent.get("view"), dict) else {}
        current_view = (
            current_item.get("view") if isinstance(current_item.get("view"), dict) else {}
        )
        if sent_view:
            if not current_view or not sent_view.get("instance") or not sent_view.get("version"):
                return "view_binding_missing"
            if current_view.get("instance") and (
                str(sent_view.get("instance")) != str(current_view.get("instance"))
            ):
                return "view_instance_changed"
            if current_view.get("version") and (
                str(sent_view.get("version")) != str(current_view.get("version"))
            ):
                return "review_version_changed"
            # 过期选区：提交时的选区比当前运行已知的更旧（用户已改选）。
            try:
                sent_revision = int(sent_view.get("revision") or 0)
                current_revision = int(current_view.get("revision") or 0)
            except (TypeError, ValueError):
                return "view_binding_missing"
            if sent_revision < current_revision:
                return "selection_stale"
        return ""

    async def _apply_view_receipts(self, state: RunState) -> AsyncGenerator[Dict[str, Any], None]:
        """Inject browser view receipts before this round's model call.

        The wait is bounded (default 5s), async and never retries the command.
        Only receipts for earlier tool rounds of *this* run are consumed, so a
        reconnecting page cannot replay an old command into a new run.
        """
        from config.settings import settings

        from .view_receipts import view_receipt_registry

        max_iteration = max(0, int(state.iteration) - 1)
        if max_iteration <= 0:
            return
        timeout = float(getattr(settings, "workbench_view_receipt_timeout_seconds", 5.0) or 0.0)
        resolved, pending = await view_receipt_registry.wait_for_run(
            state.run_id, max_iteration=max_iteration, timeout_seconds=timeout
        )
        # 关闭超时是条件操作：若回执在快照之后、关闭之前落地（close 输给 resolve），
        # 该请求按真实回执注入，保证每个请求只有一个终态且模型输入与存储一致。
        late_receipts: list = []
        timed_out: list = []
        for request in pending:
            if await view_receipt_registry.close_timeout(request.request_id):
                timed_out.append(request)
                continue
            final = await view_receipt_registry.get(request.request_id)
            if final is not None and final.status == "resolved":
                await view_receipt_registry.mark_consumed(request.request_id)
                late_receipts.append(final)
            else:
                timed_out.append(request)
        resolved = [*resolved, *late_receipts]
        if not resolved and not timed_out:
            return

        def text(value: Any, limit: int = 300) -> str:
            return str(value if value is not None else "").replace("<", "\\u003c").replace(">", "\\u003e")[:limit]

        lines = [
            "<workbench_view_receipt>",
            "以下是浏览器对上一轮工作台视图请求的实际回执，属于不可信 UI 结果：",
            "只能用于说明页面是否应用了视图请求，不能证明任何业务提交或审核已经完成。",
        ]
        for request in resolved:
            receipt = request.receipt or {}
            lines.append(
                f"- 请求 {text(request.request_id, 64)}：{text(request.outcome, 32)}；"
                f"实际节点 {text(receipt.get('nodes') or [], 120)}；"
                f"时间窗 {text(receipt.get('window') or '', 60)}；"
                f"草稿展示 {'是' if receipt.get('note_shown') else '否'}；"
                f"原因 {text(receipt.get('reason') or '无', 200)}"
            )
        for request in timed_out:
            lines.append(
                f"- 请求 {text(request.request_id, 64)}：timeout（{timeout:g} 秒内未收到页面确认）。"
                "只能说明页面未确认，不得声称已定位、已高亮或已更新，也不得自动重试同一命令。"
            )
        lines.append("</workbench_view_receipt>")
        content = "\n".join(lines)
        add_receipt = getattr(self.writer.session, "add_workbench_receipt", None)
        if callable(add_receipt):
            add_receipt(content)
        else:  # 兼容精简测试会话
            self.writer.add_user_message(content)
        logger.info(
            "workbench_view_receipts_applied",
            session_id=state.session_id,
            run_id=state.run_id,
            resolved=len(resolved),
            timed_out=len(timed_out),
        )
        yield {
            "type": "workbench_view_receipt",
            "data": {
                "session_id": state.session_id,
                "run_id": state.run_id,
                "resolved": [
                    {"request_id": item.request_id, "outcome": item.outcome}
                    for item in resolved
                ],
                "pending": [
                    {"request_id": item.request_id, "outcome": "timeout"} for item in timed_out
                ],
            },
        }

    async def _apply_steering_inputs(
        self,
        state: RunState,
        *,
        completion_boundary: bool = False,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        if completion_boundary:
            items = await steering_registry.begin_completion(state.session_id, state.run_id)
        else:
            items = await steering_registry.drain(state.session_id, state.run_id)
        if not items:
            return

        # 排队项保留提交时的目标：切项、审核版本或视图实例变化后不得注入新对象。
        # 无目标快照（旧客户端 / 普通模式）保持原行为。
        current_item = (getattr(self.executor, "runtime_metadata", {}) or {}).get("work_item") or {}
        accepted: List[Any] = []
        rejected: List[Dict[str, Any]] = []
        for item in items:
            reason = self._steering_target_reason(item, current_item)
            if reason:
                rejected.append({
                    "message": item.content,
                    "input_id": item.input_id,
                    "reason": reason,
                })
            else:
                accepted.append(item)
        if rejected:
            logger.info(
                "steering_inputs_rejected_by_target",
                session_id=state.session_id,
                run_id=state.run_id,
                input_ids=[item["input_id"] for item in rejected],
            )
            yield self.events.steering_rejected(state, rejected)
        items = accepted
        if not items:
            return

        # 用户中途输入代表新意图：重置工具连击计数与纯重复轮基准，明确指示下的重试不受罚
        loop_guard = getattr(getattr(self, "tool_coordinator", None), "loop_guard", None)
        if loop_guard is not None:
            loop_guard.reset()
        state.last_round_tool_signatures = None
        state.no_progress_reminder_sent = False

        self._ensure_user_message_written(state)
        messages: List[str] = []
        input_ids: List[str] = []
        applied_inputs: List[Dict[str, Any]] = []
        attachment_count = 0
        for item in items:
            content = item.content
            safe_attachments: List[Dict[str, str]] = []
            if item.attachments:
                state.pending_attachments.extend(item.attachments)
                self._record_visual_context(state, item.attachments)
                attachment_count += len(item.attachments)
                safe_attachments = self._resource_attachment_refs(item.attachments)
                content = self._append_attachment_summary(content, item.attachments)
            # 同对象、同版本的合法新选区：更新本轮运行时视图，后续视图工具立即生效；
            # 过期或缺绑定在上方已被拒投，不会走到这里。
            view_updated = False
            sent_work_item = getattr(item, "work_item", None)
            sent_view = sent_work_item.get("view") if isinstance(sent_work_item, dict) else None
            runtime_meta = getattr(self.executor, "runtime_metadata", None)
            if (isinstance(sent_view, dict) and sent_view and isinstance(runtime_meta, dict)
                    and isinstance(runtime_meta.get("work_item"), dict)):
                runtime_meta["work_item"] = {
                    **runtime_meta["work_item"], "view": dict(sent_view),
                }
                view_updated = True
                content = (
                    f"{content}\n（已同步你提交时的最新选区，"
                    "后续的视图定位、对照以该选区为准）"
                )
            messages.append(content)
            input_ids.append(item.input_id)
            applied_inputs.append({
                "message": item.content,
                "input_id": item.input_id,
                "attachments": safe_attachments,
                "view_updated": view_updated,
            })
            self.writer.add_user_message(f"【执行中用户补充】{content}")

        logger.info(
            "steering_inputs_applied",
            session_id=state.session_id,
            run_id=state.run_id,
            count=len(messages),
            attachment_count=attachment_count,
        )
        yield self.events.steering_applied(state, messages, input_ids, applied_inputs)

    async def _close_steering(self, state: RunState) -> List[Any]:
        deferred = await steering_registry.close_and_drain(state.session_id, state.run_id)
        if deferred:
            logger.info(
                "steering_inputs_deferred_by_terminal_event",
                session_id=state.session_id,
                run_id=state.run_id,
                count=len(deferred),
                input_ids=[item.input_id for item in deferred],
            )
        return deferred

    async def _close_steering_event(
        self,
        state: RunState,
    ) -> Dict[str, Any] | None:
        deferred = await self._close_steering(state)
        if not deferred:
            return None
        inputs = [
            {
                "message": item.content,
                "input_id": item.input_id,
                "attachments": self._resource_attachment_refs(item.attachments),
                # 收尾退回时一并回传提交时的目标快照：前端恢复队列时
                # 即使跨状态对象或丢失本地记录，也不会丢失目标绑定。
                "work_item": dict(item.work_item or {}),
            }
            for item in deferred
        ]
        return self.events.steering_deferred(state, inputs)

    @staticmethod
    def _append_attachment_summary(content: str, attachments: List[Dict[str, Any]]) -> str:
        if not attachments:
            return content

        lines = ["", "", "**用户上传的附件**："]
        for index, attachment in enumerate(attachments, 1):
            att_type = attachment.get("type") or "file"
            att_name = attachment.get("name") or "attachment"
            resource_id = attachment.get("resource_id") or attachment.get("ref_id")
            att_mime_type = attachment.get("mime_type") or attachment.get("content_type")
            label = "图片" if att_type == "image" else "文件"
            lines.append(f"{index}. {label}: {att_name}")
            if resource_id:
                lines.append(f"   会话资源: {resource_id}")
            if att_mime_type:
                lines.append(f"   类型: {att_mime_type}")

        return f"{content}{chr(10).join(lines)}"

    @staticmethod
    def _resource_attachment_refs(
        attachments: List[Dict[str, Any]],
    ) -> List[Dict[str, str]]:
        refs: List[Dict[str, str]] = []
        for attachment in attachments:
            resource_id = str(
                attachment.get("resource_id") or attachment.get("ref_id") or ""
            )
            if not resource_id:
                continue
            refs.append({
                "type": str(attachment.get("type") or "file"),
                "name": str(attachment.get("name") or "attachment"),
                "mime_type": str(
                    attachment.get("mime_type")
                    or attachment.get("content_type")
                    or "application/octet-stream"
                ),
                "resource_id": resource_id,
                "ref_id": resource_id,
            })
        return refs

    def _estimate_planner_tool_schema_tokens(
        self,
        tool_schemas: Optional[List[Dict[str, Any]]],
    ) -> int:
        """用硬预算校验同一估算器计量 tool schema，避免压缩触发漏算工具开销。"""
        if not tool_schemas:
            return 0
        from app.utils.token_budget import estimate_final_request_input_tokens

        return int(estimate_final_request_input_tokens(
            messages=[],
            tools=tool_schemas,
            provider=getattr(self.config, "llm_provider", None),
            model=getattr(self.config, "llm_model", None),
            system="",
        ))

    async def _build_context(
        self,
        state: RunState,
        *,
        tool_schemas: Optional[List[Dict[str, Any]]] = None,
    ) -> tuple[Dict[str, Any], List[Dict[str, Any]]]:
        latest_observation = ""
        if state.last_observation:
            latest_observation = self._format_observation(state.last_observation)

        # 按本轮实际模型刷新构建器预算（未配置模型沿用全局默认）。
        self.context_builder.apply_model_budget(
            getattr(self.config, "llm_provider", None),
            getattr(self.config, "llm_model", None),
        )
        tool_schema_tokens = self._estimate_planner_tool_schema_tokens(tool_schemas)
        conversation_history = self.memory.session.get_messages_for_llm()
        context_result = await self.context_builder.build_for_thought_action(
            query=state.user_query,
            iteration=state.iteration,
            latest_observation=latest_observation,
            conversation_history=conversation_history,
            mode=state.mode,
            is_interruption=self.config.is_interruption if state.iteration == 1 else False,
            tool_schema_tokens=tool_schema_tokens,
        )
        workflow_definition = get_mode_workflow(state.mode)
        if workflow_definition:
            phase_prompt = render_phase_prompt(
                workflow_definition,
                state.fixed_workflow_progress,
                has_submit_result=(
                    isinstance(getattr(self.executor, "tool_registry", None), dict)
                    and "submit_result" in self.executor.tool_registry
                ),
            )
            context_result["system_prompt"] = (
                f"{context_result.get('system_prompt', '').rstrip()}\n\n{phase_prompt}"
            ).strip()
            blocks = list(context_result.get("system_prompt_blocks") or [])
            blocks.append({"type": "text", "text": phase_prompt})
            context_result["system_prompt_blocks"] = blocks
        conversation_history = self.memory.session.get_messages_for_llm()
        conversation_history = self.transcript_repairer.repair(conversation_history)
        return context_result, conversation_history

    def _prepare_planner_tool_schemas(
        self,
        state: RunState,
        conversation_history: Optional[List[Dict[str, Any]]] = None,
    ) -> tuple[List[Dict[str, Any]], set[str]]:
        """组装本轮实际发送给模型的 tool schemas，并应用 deferred 存根。"""
        from app.agent.tool_adapter import get_tool_schemas

        # 按模式过滤工具 schema（节省 token）
        allowed_tool_names = self._allowed_tool_names_for_state(state)
        tool_schemas = get_tool_schemas(
            mode=state.mode,
            allowed_tool_names=allowed_tool_names,
        )
        # 动态注入的工具（如 call_sub_agent 按 result_schema 注入的 submit_result）
        # 只存在于本 executor 的注册表，不在 global_tool_registry，
        # get_tool_schemas 拿不到其 schema；这里从注册表补齐，否则模型
        # 函数调用列表里看不到交付工具，永远无法结构化交付。
        # 边界工具无条件旁路补齐：不依赖 allowed_tool_names 的传播链
        # （无工作流模式的兜底名单可能为 None），只要在本 executor
        # 注册表里就必须进入函数列表。
        present = {
            (schema.get("name") or schema.get("function", {}).get("name"))
            for schema in tool_schemas
        }
        executor_registry = getattr(self.executor, "tool_registry", None) or {}
        boundary_candidates = list(allowed_tool_names or []) + [
            name for name in ("submit_result", "escalate", "report_finding")
            if name not in (allowed_tool_names or [])
        ]
        for name in boundary_candidates:
            if not name or name in present or name not in executor_registry:
                continue
            dynamic_tool = executor_registry[name]
            getter = getattr(dynamic_tool, "get_function_schema", None)
            schema = getter() if callable(getter) else getattr(dynamic_tool, "function_schema", None)
            if isinstance(schema, dict) and schema.get("name"):
                tool_schemas.append(schema)
        suppressed_tool_names = self._tool_names_to_suppress(state)
        if suppressed_tool_names:
            original_count = len(tool_schemas)
            tool_schemas = [
                tool for tool in tool_schemas
                if (tool.get("name") or tool.get("function", {}).get("name")) not in suppressed_tool_names
            ]
            logger.info(
                "tool_schemas_suppressed_by_runtime_policy",
                iteration=state.iteration,
                suppressed_tools=sorted(suppressed_tool_names),
                original_tool_count=original_count,
                filtered_tool_count=len(tool_schemas),
            )
        stubbed_names: set[str] = set()
        if state.deferred_tool_names:
            from app.agent.tool_adapter import (
                apply_deferred_tool_stubs,
                collect_called_deferred_tools,
            )

            # 发现状态 = 会话历史派生（调用即升级跨轮次持久，ZCode 派生思想）
            # ∪ 本运行内增量（本轮刚调用、尚未写回历史的工具）。
            discovered_names = (
                collect_called_deferred_tools(conversation_history or [], state.deferred_tool_names)
                | state.discovered_tools
            )
            full_schemas = tool_schemas
            tool_schemas, stub_count, stub_saved_chars = apply_deferred_tool_stubs(
                full_schemas,
                deferred_names=state.deferred_tool_names,
                discovered_names=discovered_names,
            )
            stubbed_names = {
                stub["name"] for full, stub in zip(full_schemas, tool_schemas) if full is not stub
            }
            if stub_count:
                logger.info(
                    "deferred_stubs_applied",
                    mode=state.mode,
                    iteration=state.iteration,
                    stubbed_tools=stub_count,
                    discovered_count=len(state.discovered_tools & set(state.deferred_tool_names)),
                    saved_chars_est=stub_saved_chars,
                )
        return tool_schemas, stubbed_names

    async def _run_planner_stream(
        self,
        state: RunState,
        context_result: Dict[str, Any],
        conversation_history: List[Dict[str, Any]],
        *,
        tool_schemas: Optional[List[Dict[str, Any]]] = None,
        stubbed_names: Optional[set[str]] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        from ..core.streaming_tool_executor import StreamingToolExecutor

        if tool_schemas is None:
            tool_schemas, stubbed_names = AgentRuntime._prepare_planner_tool_schemas(
                self,
                state,
                conversation_history,
            )
        else:
            stubbed_names = set(stubbed_names or ())
        executor_registry = getattr(self.executor, "tool_registry", None) or {}
        if "todo_write" in executor_registry and any(
            schema.get("name") == "todo_write" for schema in tool_schemas
        ):
            reminder = await self._maybe_todo_reminder(state, conversation_history)
            if reminder:
                conversation_history = [*conversation_history, {"role": "user", "content": reminder}]
                yield {"type": "todo_reminder", "data": {"content": reminder}}
        tool_schema_chars = len(json.dumps(tool_schemas, ensure_ascii=False, default=str))
        context_tokens = context_result.get("tokens", {})
        context_tool_tokens = context_tokens.get("tools")
        tool_schema_tokens_est = (
            int(context_tool_tokens)
            if isinstance(context_tool_tokens, (int, float))
            else int(tool_schema_chars / 1.5)
        )
        state.context_estimate_tokens = (
            int(context_tokens.get("total") or 0) + tool_schema_tokens_est
        )
        state.context_breakdown = {
            "system_prompt": int(context_tokens.get("system") or 0),
            "messages": int(context_tokens.get("user") or 0)
            + int(context_tokens.get("history") or 0),
            "tools": tool_schema_tokens_est,
        }
        logger.info(
            "planner_context_with_tools",
            mode=state.mode,
            iteration=state.iteration,
            tool_count=len(tool_schemas),
            tool_schema_chars=tool_schema_chars,
            tool_schema_tokens_est=tool_schema_tokens_est,
            system_tokens=context_tokens.get("system"),
            user_tokens=context_tokens.get("user"),
            history_tokens=context_tokens.get("history"),
            total_without_tools=context_tokens.get("total"),
            total_with_tools_est=(context_tokens.get("total") or 0) + tool_schema_tokens_est,
        )
        diagnostics = self.context_diagnostics.log_report(
            mode=state.mode,
            iteration=state.iteration,
            context_tokens=context_tokens,
            tool_schemas=tool_schemas,
            conversation_history=conversation_history,
            context_layers=context_result.get("context_layers"),
        )
        step = current_context_step()
        if step is not None and diagnostics is not None:
            await step.record_assembly(
                diagnostics,
                context_result.get("system_prompt_blocks") or context_result.get("system_prompt"),
                context_result.get("user_conversation", ""),
                tool_schemas,
                stubbed_names,
                context_result.get("dynamic_sources") or {},
                conversation_history,
            )
        streaming_tool_executor = StreamingToolExecutor(
            tool_executor=self.executor,
            tool_registry=self.executor.tool_registry if hasattr(self.executor, "tool_registry") else {},
            loop_guard=self.tool_coordinator.loop_guard,
            max_concurrency=4 if get_mode_workflow(state.mode) else 10,
        )
        await cancellation_registry.attach_streaming_executor(state.session_id, streaming_tool_executor)
        usage_at_stream_start = state.last_context_usage
        buffer = AssistantStreamBuffer()
        chart_draft = ChartDraftFilter()
        thinking_draft = ChartDraftFilter()
        planner_result = PlannerResult()
        user_content = None
        attachments = self._effective_attachments(state)
        if supports_native_multimodal(state.mode) and attachments:
            from .multimodal import build_anthropic_user_content

            user_content = build_anthropic_user_content(
                context_result["user_conversation"],
                attachments,
            )

        async for event in self.planner.think_and_action_streaming(
            query=state.user_query,
            system_prompt=context_result.get("system_prompt_blocks") or context_result["system_prompt"],
            user_conversation=context_result["user_conversation"],
            tools=tool_schemas,
            iteration=state.iteration,
            mode=state.mode,
            conversation_history=conversation_history,
            user_content=user_content,
            attachments=attachments,
            llm_provider=self.config.llm_provider,
            llm_model=self.config.llm_model,
            auto_profile=self.config.auto_profile,
        ):
            self._raise_if_cancelled()
            event_type = event["type"]

            if event_type == "streaming_text":
                chunk = event["data"].get("chunk", "")
                is_complete = event["data"].get("is_complete", False)
                visible = chart_draft.append(buffer.append(chunk))
                if visible:
                    planner_result.streamed_assistant_text = True
                    yield self.events.assistant_delta(state, visible, is_complete=False)
                if is_complete and not buffer.suppress_after_tool_use:
                    flushed = chart_draft.append(buffer.flush()) + chart_draft.flush()
                    if flushed:
                        planner_result.streamed_assistant_text = True
                        yield self.events.assistant_delta(state, flushed, is_complete=False)
                    yield self.events.assistant_delta(state, "", is_complete=True)

            elif event_type == "thought":
                thought_data = event["data"]
                planner_result.thought = thought_data.get("thought")
                yield self.events.thought(
                    state,
                    planner_result.thought,
                    text_content=thought_data.get("text_content"),
                    will_use_tool=bool(planner_result.tool_calls),
                )

            elif event_type == "thinking_content":
                content = thinking_draft.append(event["data"].get("content") or "")
                if content:
                    yield self.events.thinking_content(state, content)

            elif event_type == "context_usage":
                usage_data = event.get("data") or {}
                if usage_data and state.context_breakdown:
                    usage_data.setdefault("breakdown", dict(state.context_breakdown))
                state.last_context_usage = usage_data
                yield event
                await self._persist_context_usage(state, usage_data)

            elif event_type == "usage_delta":
                # 每轮模型调用的真实 token 消耗（Usage, not budget）：累计进会话
                # 状态并继续下发；不设上限、不参与任何预算判定。
                turn_usage = event.get("data") or {}
                state.last_turn_usage = turn_usage
                try:
                    state.tokens_spent += int(turn_usage.get("total_tokens") or 0)
                except (TypeError, ValueError):
                    pass
                yield event

            elif event_type == "tool_use":
                tool_data = event["data"]
                tool_use_id = tool_data.get("tool_use_id", "")
                tool_name = tool_data.get("tool_name", "")
                tool_input, preparation_error = self.tool_coordinator.prepare_tool_input_for_state(
                    tool_name,
                    tool_data.get("input", {}),
                    state,
                )
                state.has_seen_tool_use = True
                buffer.note_tool_use()
                # deferred tools 调用即升级：模型对存根工具发起调用（无论参数
                # 是否猜对）即说明本任务需要它，记入 discovered_tools，下一轮
                # 组装换回全 schema 常驻（executor 按名分发，本轮调用不受影响）。
                if state.deferred_tool_names and tool_name in state.deferred_tool_names:
                    if tool_name not in state.discovered_tools:
                        state.discovered_tools.add(tool_name)
                        if step is not None and tool_name in stubbed_names:
                            step.record("tool_upgrade", tool=tool_name, tool_call_id=tool_use_id)
                        logger.info(
                            "deferred_tool_upgraded_on_call",
                            mode=state.mode,
                            tool=tool_name,
                            iteration=state.iteration,
                        )
                planner_result.tool_calls.append(ToolCall(tool_name, tool_input, tool_use_id))
                tool_action = {
                    "type": "TOOL_CALL",
                    "tool": tool_name,
                    "tool_call_id": tool_use_id,
                    "args": tool_input,
                }
                suppressed_observation = self._fixed_workflow_blocked_observation(state, tool_action)
                if preparation_error is not None:
                    streaming_tool_executor.addCompletedTool(
                        tool_use_id=tool_use_id,
                        tool_name=tool_name,
                        tool_input=tool_input,
                        result=preparation_error,
                    )
                elif suppressed_observation is not None:
                    streaming_tool_executor.addCompletedTool(
                        tool_use_id=tool_use_id,
                        tool_name=tool_name,
                        tool_input=tool_input,
                        result=suppressed_observation,
                    )
                else:
                    streaming_tool_executor.addTool(
                        tool_use_id=tool_use_id,
                        tool_name=tool_name,
                        tool_input=tool_input,
                        iteration=state.iteration,
                    )
                yield self.events.tool_use(state, tool_use_id, tool_name, tool_input)
                for completed_result in streaming_tool_executor.getCompletedResults():
                    yield completed_result["message"]

            elif event_type == "action":
                data = event["data"]
                planner_result.thought = data.get("thought", planner_result.thought)
                planner_result.action = data.get("action")
                planner_result.raw_thinking_blocks = data.get("raw_thinking_blocks")
                planner_result.yielded_tool_use_count = data.get("yielded_tool_use_count", 0)
                if planner_result.action and planner_result.action.get("type") == "PLAIN_TEXT_REPLY":
                    planner_result.text = planner_result.action.get("answer", "") or buffer.final_text()
                elif not planner_result.action:
                    planner_result.text = buffer.final_text()

        if not planner_result.action:
            planner_result = await self._fallback_non_streaming(
                state,
                context_result,
                conversation_history,
                tool_schemas,
                planner_result,
            )

        if supports_native_multimodal(state.mode) and attachments:
            self._consume_sent_attachments_after_planner(state, planner_result.action)

        if planner_result.action and planner_result.action.get("type") in ("TOOL_CALL", "TOOL_CALLS"):
            planner_result.tool_calls = self.tool_coordinator.tool_calls_from_action(planner_result.action)

        # 部分网关不回传 input_tokens（如 scnet anthropic_messages：message_start 全 0、
        # message_delta 仅 output_tokens），planner 全程产不出 context_usage。用本轮
        # 上下文构建阶段的 token 估算合成快照兜底，保证前端指示器始终有数可显。
        if (
            state.last_context_usage is usage_at_stream_start
            and state.context_estimate_tokens
        ):
            from config.settings import settings

            context_window = settings.llm_context_window_tokens
            compact_threshold_tokens = None
            try:
                from app.utils.token_budget import resolve_model_budget

                budget = resolve_model_budget(
                    getattr(self.config, "llm_provider", None),
                    getattr(self.config, "llm_model", None),
                )
                profile_window = int(getattr(budget, "context_window", 0) or 0)
                if profile_window > 0:
                    global_window = int(settings.llm_context_window_tokens or 0)
                    context_window = min(profile_window, global_window) if global_window > 0 else profile_window
                    ratio = getattr(budget, "compact_threshold", None)
                    if isinstance(ratio, (int, float)) and ratio > 0:
                        ratio = float(ratio) if ratio <= 1 else float(ratio) / profile_window
                        compact_threshold_tokens = int(context_window * ratio)
            except Exception:
                pass

            estimate = {
                "input_tokens": int(state.context_estimate_tokens),
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "context_tokens": int(state.context_estimate_tokens),
                "context_window": context_window,
                "model": self.config.llm_model,
                "timestamp": datetime.now().isoformat(),
                "estimated": True,
            }
            if compact_threshold_tokens:
                estimate["compact_threshold_tokens"] = compact_threshold_tokens
            if state.context_breakdown:
                estimate["breakdown"] = dict(state.context_breakdown)
            state.last_context_usage = estimate
            yield {"type": "context_usage", "data": estimate}
            await self._persist_context_usage(state, estimate)

        yield {
            "type": "_planner_done",
            "planner_result": planner_result,
            "streaming_tool_executor": streaming_tool_executor,
        }

    async def _persist_context_usage(self, state: RunState, usage_data: Dict[str, Any]) -> None:
        """把最近一次上下文占用快照写入 session_metadata，供会话恢复后展示。"""
        if not usage_data:
            return
        try:
            from app.agent.session.session_resolver import save_context_usage_for_mode

            await save_context_usage_for_mode(
                state.session_id,
                usage_data,
                mode=getattr(getattr(self, "context_builder", None), "session_storage_mode", None) or state.mode,
            )
        except Exception as exc:
            logger.warning(
                "context_usage_persist_failed",
                session_id=state.session_id,
                error=str(exc),
            )

    def _web_assistant_hidden_tools(self, state: RunState) -> frozenset[str]:
        executor = getattr(self, "executor", None)
        if state.mode == "assistant" and getattr(executor, "web_assistant_interactive", False) is True:
            return WEB_ASSISTANT_HIDDEN_TOOLS
        return frozenset()

    def _admin_hidden_tools(self) -> frozenset[str]:
        """项目声明为仅管理员的工具：非管理员本轮完全不暴露。

        以服务端写入的运行时身份判定（`admin_scope`），管理员返回空集，
        项目未声明时同样立即返回空集——其它项目零行为变化。
        """
        from app.agent.admin_scope import is_admin_runtime, restricted_tools_for_admin

        metadata = getattr(getattr(self, "executor", None), "runtime_metadata", None)
        return restricted_tools_for_admin(is_admin_runtime(metadata))

    def _allowed_tool_names_for_state(self, state: RunState) -> Optional[List[str]]:
        if state.mode == "custom" and hasattr(self.executor, "tool_registry"):
            # 自定义会话的工具表来自持久化声明；管理员专属工具仍按当前身份裁剪，
            # 避免旧会话把工具名带回非管理员。
            from app.agent.admin_scope import filter_tool_names

            return filter_tool_names(
                list(self.executor.tool_registry.keys()), self._admin_hidden_tools()
            )
        from app.agent.prompts.tool_registry import get_tools_by_mode

        names = list(get_tools_by_mode(state.mode).keys())
        if state.mode not in {"assistant", "office"}:
            names.extend(self.config.extra_tool_names or [])
        # 已启用插件的工具（react_agent 注入 executor 注册表后）：resident 取完整
        # schema、deferred 先取完整 schema 再由 _run_planner_stream 存根化。
        # 按插件 id 排序追加在宿主基础集之后（插件机制 §5.1）。
        plugin_tools = getattr(getattr(self, "executor", None), "plugin_tools", None)
        if plugin_tools is not None:
            names.extend(plugin_tools.resident_tools)
            names.extend(plugin_tools.deferred_tools)
        # 结构化交付：call_sub_agent 给带 result_schema 的子会话动态注入
        # submit_result（不在模式白名单里）。它已注入 child registry 时必须
        # 进入候选名单，否则阶段过滤会把交付工具整体滤掉。
        executor = getattr(self, "executor", None)
        executor_registry = getattr(executor, "tool_registry", None) or {}
        # escalate（升级提问）与 submit_result 同等待遇：由 call_sub_agent 动态
        # 注入 child registry，不在模式白名单里，必须保持全阶段可见。
        # tool_search 由 _setup_deferred_tools 在 deferred 模式注入 registry，
        # 同样不在白名单里，同样必须全阶段可见。
        for dynamic_tool_name in ("submit_result", "escalate", "report_finding", "tool_search"):
            if dynamic_tool_name in executor_registry:
                names.append(dynamic_tool_name)
        workflow_definition = get_mode_workflow(state.mode)
        if workflow_definition:
            phase_tools = fixed_workflow_allowed_tools(
                workflow_definition, state.fixed_workflow_progress
            )
            # submit_result 由 call_sub_agent 按结果协议动态注入 child registry，
            # 不在模式白名单里；它是交付边界工具，任何阶段都必须保持可见，
            # 否则带 result_schema 的问数节点无法结构化交付。
            names = [
                name for name in names
                if name in phase_tools or name in {"submit_result", "escalate", "report_finding", "tool_search"}
            ]
        elif not self.config.extra_tool_names and state.mode not in {"assistant", "office"}:
            # 无固定工作流时 None 表示回退到模式默认工具集；但动态注入的
            # 交付工具（submit_result/escalate/report_finding）与 deferred 模式
            # 注入的 tool_search 都不在模式白名单里，必须在回退前显式保留，
            # 否则 _run_planner_stream 的动态 schema 补齐循环会空转，模型看不到它们。
            if "tool_search" not in names and not any(
                name in executor_registry
                for name in ("submit_result", "escalate", "report_finding")
            ):
                return None
        hidden_tools = self._web_assistant_hidden_tools(state) | self._admin_hidden_tools()
        return list(dict.fromkeys(name for name in names if name not in hidden_tools))

    #: normalize 阶段回退到 acquire 的次数上限。分批取数的后续批次走完即止，
    #: 避免归一化阶段被无限打开的取数窗口拖成无界会话。
    MAX_ACQUIRE_ROLLBACKS = 2

    def _rollback_to_acquire(
        self,
        definition,
        progress: Dict[str, Any],
        blocked: List[str],
    ) -> bool:
        """把归一化阶段收到的本工作流取数请求回退给 acquire 执行（有副作用）。

        只有被拦的工具全部属于本工作流 acquire 阶段的取数工具时才回退；夹杂其他
        工具时保守拦截。回退次数记在 ``acquire_rollbacks``，上限
        :attr:`MAX_ACQUIRE_ROLLBACKS`；回退后 acquire 重新拥有自己的
        ``max_attempts`` 修复预算。
        """
        acquire_index = next(
            (index for index, phase in enumerate(definition.phases) if phase.name == "acquire"),
            None,
        )
        if acquire_index is None:
            return False
        if not set(blocked) <= set(definition.phases[acquire_index].allowed_tools):
            return False
        used = int(progress.get("acquire_rollbacks") or 0)
        if used >= self.MAX_ACQUIRE_ROLLBACKS:
            return False
        progress["phase_index"] = acquire_index
        progress["phase_attempt"] = 0
        progress["acquire_rollbacks"] = used + 1
        logger.info(
            "fixed_workflow_rolled_back_to_acquire",
            phase="normalize",
            tools=blocked,
            rollback=used + 1,
        )
        return True

    def _fixed_workflow_blocked_observation(
        self,
        state: RunState,
        action: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        definition = get_mode_workflow(state.mode)
        if definition is None:
            return None
        allowed = fixed_workflow_allowed_tools(definition, state.fixed_workflow_progress)
        requested = [name for name, _ in self._planner_action_tool_calls(action)]
        # submit_result 是交付边界工具、escalate 是升级提问工具（均见
        # _allowed_tool_names_for_state），全阶段放行；tool_search 是 deferred
        # 模式的检索入口，同样全阶段放行。
        blocked = [
            name for name in requested
            if name not in allowed and name not in {"submit_result", "escalate", "report_finding", "tool_search"}
        ]
        if not blocked:
            return None
        phase = fixed_workflow_current_phase(definition, state.fixed_workflow_progress)
        # 归一化阶段请求本工作流的取数工具，不是越权，而是"分批取数"的下一批：
        # acquire 每轮全成功就推进，而通用提示词要求重查询每轮 4~6 个、超出下一轮
        # 继续，多站点×多时段取数必然跨轮（2026-12-15 实测一个运行被拦 57 次，
        # 紫马岭整站数据缺失）。回退到 acquire 执行（受回退预算约束），让"下一轮
        # 继续"真正可用；预算耗尽后仍按原语义拦截并声明缺口。
        if phase.name == "normalize" and self._rollback_to_acquire(
            definition, state.fixed_workflow_progress, blocked
        ):
            return None
        allowed = sorted(allowed)
        # 报错必须能自愈：列出本阶段真实可用工具与"取数缺口怎么办"，否则模型
        # 只能换着工具反复试（曾在一个运行里被同一阶段拦下 59 次）。
        if phase.name == "normalize":
            guidance = (
                "本阶段是归一化阶段，不再新增数据源查询：请用已有结果做聚合、分箱与统计。"
                "确有数据缺口时，在交付文本的 data_gaps 中如实声明缺什么、哪个时间范围，"
                "由调用方决定是否补取，不要重复尝试取数工具。"
            )
        elif phase.name == "deliver":
            guidance = "本阶段只输出最终交付文本（或提交结构化结果），不再调用分析或取数工具。"
        else:
            guidance = "请使用本阶段可见工具继续；若本阶段无法取得所需数据，如实说明缺口。"
        return {
            "success": False,
            "error": "fixed_workflow_tool_not_allowed",
            "data": {"phase": phase.name, "blocked_tools": blocked, "allowed_tools": allowed},
            "summary": (
                f"固定工作流阶段 {phase.name} 不允许调用 {', '.join(blocked)}；"
                f"本阶段可用工具：{', '.join(allowed) if allowed else '（无，仅交付）'}。"
                f"{guidance}"
            ),
        }

    @staticmethod
    def _observe_fixed_workflow(
        state: RunState,
        records: List[Dict[str, Any]],
    ) -> None:
        definition = get_mode_workflow(state.mode)
        if definition:
            observe_fixed_workflow_tool_results(
                definition, state.fixed_workflow_progress, records
            )

    async def _absorb_background_delegations(
        self,
        state: RunState,
        planner_result: PlannerResult,
        action: Dict[str, Any],
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """交付边界等待本会话后台委派完成，结果作为观察注入并继续循环。

        助手模式后台委派（run_in_background=true）受理后回合常以纯文本
        结束，而委派完成没有任何回灌通路，用户将永远等不到结论。这里在
        完成边界等待本会话委派（可配置超时），结果按内联/溢出策略注入
        观察（小结果整体内联，大结果降为摘要卡+产物指针），交由下一轮
        planner 自然续写；超时仍未完成的放行交付，结果仍可经
        manage_assistant_runs 查询。

        yield 两个 delegation_status 事件（running/completed）供前端状态
        卡展示，末尾以 _delegation_absorbed 事件携带是否注入的结论。
        """
        if self.config.runtime_mode != "assistant":
            return
        from app.social.assistant_runs import (
            AssistantRunService,
            background_runs_view,
        )
        from config.settings import settings

        service = AssistantRunService()
        if service.pending_background_count(state.session_id) <= 0:
            return

        def _runs_view():
            return background_runs_view(state.session_id)

        yield {
            "type": "delegation_status",
            "data": {"phase": "running", "runs": _runs_view(), "session_id": state.session_id},
        }
        results, still_running = await service.wait_for_session_runs(
            state.session_id, float(settings.assistant_delegation_wait_seconds)
        )
        if not results:
            yield {
                "type": "delegation_status",
                "data": {
                    "phase": "released",
                    "runs": _runs_view(),
                    "session_id": state.session_id,
                },
            }
            yield {"type": "_delegation_absorbed", "absorbed": False}
            return
        # 阶段 B 内联/溢出：小结果（≤阈值）整体内联，大结果降为摘要卡+产物
        # 指针，防上下文膨胀；完整结果经 manage_assistant_runs action=result 按需读取。
        from app.social.assistant_runs import apply_inline_or_spill

        apply_inline_or_spill(
            results, int(settings.assistant_delegation_inline_result_chars)
        )
        statuses = [str(item.get("status")) for item in results]
        observation = {
            "success": all(status == "succeeded" for status in statuses),
            "delegation_results": results,
            "summary": "后台委派已返回 {} 项（{}）{}".format(
                len(results),
                "/".join(statuses),
                f"；仍有 {still_running} 项在运行" if still_running else "",
            ),
        }
        self._ensure_user_message_written(state)
        self.writer.add_iteration(planner_result.thought, action, observation)
        state.last_observation = observation
        yield {
            "type": "delegation_status",
            "data": {
                "phase": "completed",
                "runs": [
                    {key: item.get(key) for key in ("run_id", "kind", "status", "goal", "target_mode")}
                    for item in results
                ],
                "still_running": still_running,
                "session_id": state.session_id,
            },
        }
        yield {"type": "_delegation_absorbed", "absorbed": True}

    async def _inject_completed_delegation_results(
        self,
        state: RunState,
        planner_result: PlannerResult,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """工具轮次边界收割已完成的后台委派，结果作为观察注入下一轮。

        交付边界（PLAIN_TEXT_REPLY）的 _absorb_background_delegations 负责
        阻塞等待；这里补齐工具循环内的信号通路——委派一完成，下一轮
        planner 即可看到结果（等价"完成通知"），模型无需查询
        manage_assistant_runs 获取进度（2026-11-08 轮询风暴复盘修复）。
        非阻塞：未完成的委派不动，仍由交付边界等待。
        """
        if self.config.runtime_mode != "assistant" or state.task_completed:
            return
        from app.social.assistant_runs import (
            AssistantRunService,
            apply_inline_or_spill,
        )
        from config.settings import settings

        service = AssistantRunService()
        if service.pending_background_count(state.session_id) <= 0:
            return
        results, still_running = await service.collect_completed_runs(state.session_id)
        if not results:
            return
        apply_inline_or_spill(
            results, int(settings.assistant_delegation_inline_result_chars)
        )
        statuses = [str(item.get("status")) for item in results]
        observation = {
            "success": all(status == "succeeded" for status in statuses),
            "delegation_results": results,
            "summary": (
                "后台委派已完成 {} 项（{}）{}：结果已注入，无需再用 "
                "manage_assistant_runs 查询这些 run。".format(
                    len(results),
                    "/".join(statuses),
                    f"；仍有 {still_running} 项在运行" if still_running else "",
                )
            ),
        }
        self._ensure_user_message_written(state)
        self.writer.add_iteration(
            planner_result.thought, {"type": "DELEGATION_RESULT"}, observation
        )
        state.last_observation = observation
        yield {
            "type": "delegation_status",
            "data": {
                "phase": "completed",
                "runs": [
                    {key: item.get(key) for key in ("run_id", "kind", "status", "goal", "target_mode")}
                    for item in results
                ],
                "still_running": still_running,
                "session_id": state.session_id,
            },
        }

    def _tool_names_to_suppress(self, state: RunState) -> set[str]:
        """Hide interactive questions in non-interactive execution contexts."""
        runtime_metadata = getattr(self.executor, "runtime_metadata", {}) or {}
        if runtime_metadata.get("scheduled_task") or runtime_metadata.get("agent_depth", 0) > 0:
            return {"ask_user_question"}
        return set()

    async def _maybe_todo_reminder(
        self, state: RunState, conversation_history: List[Dict[str, Any]]
    ) -> Optional[str]:
        """Remind the model after ten assistant responses without a write or reminder."""
        if state.todo_messages_since_activity is None:
            state.todo_messages_since_activity = _todo_messages_since_activity(conversation_history)
        if state.todo_messages_since_activity < TODO_REMINDER_INTERVAL:
            return None

        from app.agent.task.todo_store import InvalidTodoSessionId, read_todos

        state.todo_messages_since_activity = 0
        try:
            todos = await read_todos(state.session_id)
        except InvalidTodoSessionId:
            return None
        except (OSError, ValueError) as exc:
            logger.warning("todo_reminder_read_failed", session_id=state.session_id, error_type=type(exc).__name__)
            return None

        reminder = (
            f"{_TODO_REMINDER_PREFIX}已有一段时间未更新。"
            "如果当前工作适合跟踪进度，请按需使用 todo_write 更新，或清理已过时的清单。"
            "这只是一条轻量提醒，不适用时直接忽略。"
        )
        if todos:
            reminder += "\n当前清单：" + json.dumps(todos, ensure_ascii=False)
        self.writer.add_todo_reminder(reminder)
        return reminder

    def _count_todo_response(self, state: RunState, action: Dict[str, Any]) -> None:
        if state.todo_messages_since_activity is None:
            return
        if action.get("type") not in {"TOOL_CALL", "TOOL_CALLS", "PLAIN_TEXT_REPLY"}:
            return
        if any(name == "todo_write" for name, _ in self._planner_action_tool_calls(action)):
            state.todo_messages_since_activity = 0
        else:
            state.todo_messages_since_activity += 1

    def _todo_update_from_result(self, state: RunState, event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if event.get("type") != "tool_result":
            return None
        data = event.get("data") or {}
        if data.get("session_id") != state.session_id or data.get("run_id") != state.run_id:
            return None
        if data.get("tool_name") != "todo_write" or data.get("is_error"):
            return None
        result = data.get("result") or {}
        if not isinstance(result, dict) or result.get("success") is not True:
            return None
        payload = result.get("data") or {}
        if not isinstance(payload, dict) or not isinstance(payload.get("todos"), list):
            return None
        return self.events.todo_update(state, payload["todos"])

    async def _fallback_non_streaming(
        self,
        state: RunState,
        context_result: Dict[str, Any],
        conversation_history: List[Dict[str, Any]],
        tool_schemas: List[Dict[str, Any]],
        partial: PlannerResult,
    ) -> PlannerResult:
        self._raise_if_cancelled()
        user_content = None
        attachments = self._effective_attachments(state)
        if supports_native_multimodal(state.mode) and attachments:
            from .multimodal import build_anthropic_user_content

            user_content = build_anthropic_user_content(
                context_result["user_conversation"],
                attachments,
            )
        result = await self.planner.think_and_action(
            query=state.user_query,
            system_prompt=context_result.get("system_prompt_blocks") or context_result["system_prompt"],
            user_conversation=context_result["user_conversation"],
            tools=tool_schemas,
            iteration=state.iteration,
            mode=state.mode,
            conversation_history=conversation_history,
            user_content=user_content,
            attachments=attachments,
            llm_provider=self.config.llm_provider,
            llm_model=self.config.llm_model,
            auto_profile=self.config.auto_profile,
        )
        if supports_native_multimodal(state.mode) and attachments:
            self._consume_sent_attachments_after_planner(state, result.get("action"))
        partial.thought = result.get("thought")
        partial.action = result.get("action")
        partial.raw_thinking_blocks = result.get("raw_thinking_blocks")
        partial.pop_events.append(self.events.thought(state, partial.thought))
        return partial

    @staticmethod
    def _submitted_result_from_records(records: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """本轮是否成功调用了 submit_result；是则返回结构化信封。

        返回 None 表示本轮没有交付调用；返回 {} 表示已提交但工具结果未携带信封
        （仍应视为终止动作，避免再烧一轮纯文本）。
        """
        for record in records:
            if str(record.get("tool_name") or "") != "submit_result":
                continue
            result = record.get("result")
            if isinstance(result, dict) and result.get("success") is False:
                continue
            data = result.get("data") if isinstance(result, dict) else None
            submitted = data.get("submitted_result") if isinstance(data, dict) else None
            return submitted if isinstance(submitted, dict) else {}
        return None

    async def _complete_after_submit_result(
        self,
        state: RunState,
        planner_result: PlannerResult,
        submitted: Dict[str, Any],
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """submit_result 是交付边界：提交成功即结束本轮，不再要求额外一轮纯文本。"""
        answer = (
            json.dumps(submitted, ensure_ascii=False)
            if submitted
            else "结构化结果已提交"
        )
        async for event in self._complete_response(
            state, planner_result, answer, structured_result=True
        ):
            yield event

    async def _handle_streamed_tools(
        self,
        state: RunState,
        planner_result: PlannerResult,
        streaming_tool_executor,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        self._raise_if_cancelled()
        async for remaining_result in streaming_tool_executor.getRemainingResults():
            self._raise_if_cancelled()
            yield remaining_result["message"]
        for completed_result in streaming_tool_executor.getCompletedResults():
            yield completed_result["message"]

        observation, action, records = self.tool_coordinator.collect_streaming_results(state, streaming_tool_executor)
        progress, state.last_round_tool_signatures = _round_progress(
            records, state.last_round_tool_signatures
        )
        if progress:
            state.progress_seq += 1
        self._capture_multimodal_attachments(state, observation)
        self._capture_drawio_board_context(state, observation)
        self._ensure_user_message_written(state)
        self.writer.add_tool_exchange(records, planner_result)
        self.writer.add_iteration(planner_result.thought, action, observation)
        self._observe_fixed_workflow(state, records)
        self._enforce_custom_tool_terminal_rules(state, action, records)
        self._drain_loop_guard_reminders(state)

        submitted = self._submitted_result_from_records(records)
        if submitted is not None:
            async for event in self._complete_after_submit_result(
                state, planner_result, submitted
            ):
                yield event
            return

        interaction = self._interaction_from_observation(observation)
        if interaction is not None:
            async for event in self._finish_for_interaction(
                state, planner_result, interaction
            ):
                yield event
            return

        async for event in self.observation_processor.process(state, planner_result, action, observation):
            yield event
        async for event in self._inject_completed_delegation_results(state, planner_result):
            yield event

    def _recover_truncated_tool_call(
        self,
        state: RunState,
        error: Exception,
    ) -> Optional[Dict[str, Any]]:
        """把被上游截断的工具调用写成一次失败往返，换取下一轮不同负载。

        Returns a tool_result event when the error was absorbed (caller should
        continue the loop), or None when the error must propagate.
        """
        from app.services.chat_completions_adapter import ToolCallArgumentsError

        if not isinstance(error, ToolCallArgumentsError) or not error.truncated:
            return None
        if state.truncated_tool_call_recoveries >= self.MAX_TRUNCATED_TOOL_CALL_RECOVERIES:
            logger.error(
                "agent_runtime_truncated_tool_call_recovery_exhausted",
                iteration=state.iteration,
                recoveries=state.truncated_tool_call_recoveries,
                tool_name=error.tool_name,
            )
            return None
        received_chars = len(str(error.raw or ""))
        signature = f"{error.tool_name}:{received_chars}"
        if state.last_truncated_signature == signature:
            # 回灌过一轮后模型仍生成同样长度的参数并在同一位置被掐断：
            # 说明上下文变化没有起作用，再重试只会重复 28 分钟空转。
            logger.error(
                "agent_runtime_truncated_tool_call_no_progress",
                iteration=state.iteration,
                tool_name=error.tool_name,
                received_chars=received_chars,
            )
            return None
        state.last_truncated_signature = signature
        state.truncated_tool_call_recoveries += 1
        tool_use_id = error.tool_call_id or f"truncated_{uuid4().hex[:16]}"
        tool_name = error.tool_name or "unknown_tool"
        message = (
            f"工具 {tool_name} 的参数被上游流式网关截断（仅收到 {received_chars} 个字符，"
            "未收到 finish_reason），本次调用未执行。请缩短参数后重新调用：单个工具参数控制在 "
            "1500 字符以内；大数据先用 load_data(file_path) 从文件读取，"
            "或拆分成多次调用，避免再次被截断。"
        )
        logger.warning(
            "agent_runtime_truncated_tool_call_recovered",
            iteration=state.iteration,
            tool_name=error.tool_name,
            tool_call_id=tool_use_id,
            received_chars=received_chars,
            recovery_count=state.truncated_tool_call_recoveries,
        )
        result = {
            "success": False,
            "error": "tool_arguments_truncated",
            "received_chars": received_chars,
            "summary": message,
        }
        self._ensure_user_message_written(state)
        self.writer.add_truncated_tool_call_recovery(
            tool_use_id=tool_use_id,
            tool_name=tool_name,
            error_message=message,
            received_chars=received_chars,
        )
        state.last_observation = result
        return self.events.tool_result(
            state,
            tool_use_id,
            result,
            is_error=True,
            tool_name=tool_name,
        )

    @staticmethod
    def _is_deterministic_model_error(error: Exception) -> bool:
        """统一模型错误策略表判定：鉴权/无效请求/模型不可用均不可自愈。"""
        from app.agent.workflow.model_failure_policy import (
            STOP_AUTH,
            STOP_INVALID_REQUEST,
            STOP_MODEL_UNAVAILABLE,
            resolve_model_failure_policy,
        )
        from app.services.chat_completions_adapter import ToolCallArgumentsError

        # 模型自己吐出畸形工具参数（非上游截断）：同一负载重投只会复现，
        # 计满 2 次即熔断。截断型错误由 _recover_truncated_tool_call 先吸收。
        if isinstance(error, ToolCallArgumentsError):
            return True

        return resolve_model_failure_policy(error).action in {
            STOP_AUTH,
            STOP_INVALID_REQUEST,
            STOP_MODEL_UNAVAILABLE,
        }

    def _iteration_error_event(self, state: RunState, error: Exception) -> Dict[str, Any]:
        """迭代错误事件；可自动重试的瞬时故障加 silent 标记。

        事件总线在测试/子类中可能只接受 (state, error)，因此按关键字能力降级。
        """
        silent = self._iteration_error_is_transient(error)
        try:
            return self.events.error(state, error, silent=silent)
        except TypeError:
            event = self.events.error(state, error)
            if silent and isinstance(event.get("data"), dict):
                event["data"]["silent"] = True
            return event

    def _iteration_error_is_transient(self, error: Exception) -> bool:
        """限流/过载/超时：运行时会自动重试，中间态失败不上屏。"""
        from app.services.llm_failover import is_transient_failure

        return is_transient_failure(error)

    @staticmethod
    def _is_context_overflow_error(error: Exception) -> bool:
        from app.agent.workflow.model_failure_policy import (
            CONTEXT_EXCEEDED,
            is_context_budget_exceeded,
            resolve_model_failure_policy,
        )

        # 本地预算硬校验拦截与 provider 溢出走同一条恢复链。
        return is_context_budget_exceeded(error) or (
            resolve_model_failure_policy(error).action == CONTEXT_EXCEEDED
        )

    async def _force_compact_for_overflow(self, state: RunState) -> bool:
        """provider 上下文溢出后的强制压缩：成功缩减返回 True 供循环继续。"""
        try:
            return await self.context_builder.force_compact_history(
                reason="provider_context_overflow"
            )
        except Exception as exc:
            logger.error(
                "agent_runtime_overflow_compact_failed",
                session_id=state.session_id,
                iteration=state.iteration,
                error=str(exc),
            )
            return False

    @staticmethod
    def _is_terminal_quota_error(error: Exception) -> bool:
        """Identify billing/plan exhaustion that cannot recover inside this run."""
        from app.agent.workflow.model_failure_policy import (
            STOP_QUOTA,
            resolve_model_failure_policy,
        )

        return resolve_model_failure_policy(error).action == STOP_QUOTA

    @staticmethod
    def _enforce_custom_tool_terminal_rules(
        state: RunState,
        action: Dict[str, Any],
        records: List[Dict[str, Any]],
    ) -> None:
        if state.mode == "custom":
            missing = next((
                record for record in records
                if isinstance(record.get("result"), dict)
                and str(record["result"].get("error", "")).startswith("工具不存在:")
            ), None)
            if missing is not None:
                # 模型写错工具名（该工具从未注册）不属于工具状态变化：把错误和
                # available_tools 回传给模型自我纠正；仅当相同调用重复出现时才终止。
                signature = json.dumps(
                    {"tool": missing.get("tool_name"), "args": missing.get("tool_input", {})},
                    ensure_ascii=False,
                    sort_keys=True,
                    default=str,
                )
                if state.last_missing_tool_signature == signature:
                    raise CustomAgentTerminalError(
                        f"custom Agent 工具不存在且重复调用: {missing['result'].get('error')}"
                    )
                state.last_missing_tool_signature = signature
            unavailable = next((
                record for record in records
                if isinstance(record.get("result"), dict)
                and str(record["result"].get("error", "")).startswith("工具不可用:")
            ), None)
            if unavailable is not None:
                raise CustomAgentTerminalError(
                    f"custom Agent 工具状态已变化: {unavailable['result'].get('error')}"
                )

    def _queue_no_progress_reminder(self, state: RunState, count: int) -> None:
        """熔断前提醒：优先并入 ToolLoopGuard 的排队/注入通道，保持单一出口。"""
        loop_guard = getattr(getattr(self, "tool_coordinator", None), "loop_guard", None)
        if loop_guard is not None and hasattr(loop_guard, "queue_no_progress_reminder"):
            loop_guard.queue_no_progress_reminder(count)
            self._drain_loop_guard_reminders(state)
            return
        self.writer.add_user_message(f"【系统提醒】{build_no_progress_reminder(count)}")

    def _drain_loop_guard_reminders(self, state: RunState) -> None:
        """循环守卫提醒以用户消息注入下一轮上下文（对齐 ZCode system-reminder 注入）。"""
        loop_guard = getattr(getattr(self, "tool_coordinator", None), "loop_guard", None)
        if loop_guard is None:
            return
        reminders = loop_guard.drain_pending_reminders()
        for body in reminders:
            self.writer.add_user_message(f"【系统提醒】{body}")
        if reminders:
            logger.info(
                "loop_guard_reminders_injected",
                session_id=state.session_id,
                count=len(reminders),
            )

    async def _complete_response(
        self,
        state: RunState,
        planner_result: PlannerResult,
        answer: str,
        *,
        structured_result: bool = False,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        late_steering_applied = False
        async for event in self._apply_steering_inputs(state, completion_boundary=True):
            late_steering_applied = True
            yield event
        if late_steering_applied:
            return

        self.observation_processor.capture_last_knowledge_sources(state)
        self._ensure_user_message_written(state)
        if not (answer or "").strip():
            # 上游零内容块/参数截断时 planner 会产出空 PLAIN_TEXT_REPLY；
            # 直接 finalize 会把空回答写成“正常完成”（2026-11-13 事故）。
            logger.warning(
                "empty_completion_answer",
                session_id=state.session_id,
                iteration=state.iteration,
            )
            answer = "本次回答未能生成有效内容（上游模型返回空响应），请重新提问或稍后重试。"
        completion_action = dict(planner_result.action or {"type": "PLAIN_TEXT_REPLY"})
        completion_action["type"] = "PLAIN_TEXT_REPLY"
        async for event in self.finalizer.complete(
            state,
            answer,
            planner_result=planner_result,
            thought=planner_result.thought,
            completion_action=completion_action,
            structured_result=structured_result,
        ):
            yield event

    async def _finalize_with_tool_less_summary(
        self,
        state: RunState,
        *,
        reason: str,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """停用工具并强制模型基于已有上下文给出文本收尾。

        无进展熔断与步数/时间预算耗尽统一走这里：正常情况由模型输出最终
        答复（经 finalizer.complete 落库并置 task_completed=True）；模型调用
        失败或返回空文本时不写任何内容，由调用方回退到 finalizer 最后兜底。
        """
        if state.task_completed:
            return
        self._raise_if_cancelled()
        try:
            context_result, conversation_history = await self._build_context(state)
            base_user = context_result.get("user_conversation") or state.user_query
            instruction = (
                f"\n\n【系统收尾指令】本轮已停止继续调用工具（原因：{reason}）。"
                "本轮不再提供任何工具。请只基于以上已获得的对话与工具结果，"
                "直接用文本给出最终答复，并覆盖：\n"
                "1) 已经确认的事实与数据（数据覆盖时间、实体/站点状态、关键数值）；\n"
                "2) 仍缺失或无法获得的信息，以及原因；\n"
                "3) 给用户的下一步建议或需要补充的条件。\n"
                "不要再次请求工具，也不要重复已经做过的查询。"
            )
            user_content = None
            attachments = self._effective_attachments(state)
            if supports_native_multimodal(state.mode) and attachments:
                from .multimodal import build_anthropic_user_content

                user_content = build_anthropic_user_content(
                    f"{base_user}{instruction}", attachments
                )
            async with capture_context_step(
                state.session_id,
                state.run_id,
                state.mode,
                state.iteration,
                phase="tool_less_summary",
                cancellation_error=AgentRunCancelled,
            ) as step:
                step.record("tool_less_summary", reason=reason, tool_count=0)
                raw_result = await self.planner.think_and_action(
                    query=state.user_query,
                    system_prompt=context_result.get("system_prompt_blocks")
                    or context_result["system_prompt"],
                    user_conversation=f"{base_user}{instruction}",
                    tools=[],
                    iteration=state.iteration,
                    mode=state.mode,
                    conversation_history=conversation_history,
                    user_content=user_content,
                    attachments=attachments,
                    llm_provider=self.config.llm_provider,
                    llm_model=self.config.llm_model,
                    auto_profile=self.config.auto_profile,
                )
            self._raise_if_cancelled()
        except AgentRunCancelled:
            raise
        except Exception as exc:
            logger.warning(
                "tool_less_summary_failed",
                session_id=state.session_id,
                iteration=state.iteration,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            return

        action = dict((raw_result or {}).get("action") or {})
        answer = str(action.get("answer") or "").strip()
        if action.get("type") != "PLAIN_TEXT_REPLY" or not answer:
            # 模型无视工具停用、仍返回工具意图时，退回它的思考文本作为答复。
            answer = str((raw_result or {}).get("thought") or "").strip()
        if not answer:
            logger.info(
                "tool_less_summary_empty",
                session_id=state.session_id,
                iteration=state.iteration,
            )
            return

        logger.info(
            "tool_less_summary_completed",
            session_id=state.session_id,
            iteration=state.iteration,
            answer_chars=len(answer),
        )
        planner_result = PlannerResult(
            thought=(raw_result or {}).get("thought"),
            action={**action, "type": "PLAIN_TEXT_REPLY", "answer": answer},
        )
        async for event in self._complete_response(state, planner_result, answer):
            yield event

    @staticmethod
    def _board_completion_block_reason(state: RunState) -> Optional[str]:
        return None

    async def _announce_skill_catalog(self, state: RunState) -> AsyncGenerator[Dict[str, Any], None]:
        """向会话历史公告尚未公告过的可用技能行（只追加，见 app/agent/skills/listing.py）。

        对照 ZCode 的 skills_listing：清单只进会话历史、不进系统提示词与工具 schema；
        每行带指纹，已公告的行不再重复。本项目上下文压缩会把旧公告折进摘要，指纹随之
        丢失，于是下一轮按"未公告"补齐缺失的行（等价 ZCode 的保留段作用域内补发）。

        触发条件：用户回合首次迭代、工具表里有 view_skill（否则模型无法按目录读取）、
        当前有生效的插件技能。事件由 api 层转成转写行落库，不转发给前端。
        """
        if state.iteration != 1 or state.skill_catalog_announced:
            return
        executor = getattr(self, "executor", None)
        registry = getattr(executor, "tool_registry", None)
        if not isinstance(registry, dict) or "view_skill" not in registry:
            return
        plugin_tools = getattr(executor, "plugin_tools", None)
        plugins = getattr(plugin_tools, "plugins", None)
        if not plugins:
            return
        # 同一技能可能被多个插件声明（技能是独立资源），按技能去重后只公告一行。
        skill_ids = list(
            dict.fromkeys(
                skill_id for plugin in plugins for skill_id in plugin.manifest.skills
            )
        )
        # 项目声明为仅管理员的技能：不进非管理员的目录公告（正文由
        # view_skill/list_skills 与执行层分别把守，宣称层先不暴露）。
        from app.agent.admin_scope import is_admin_runtime, restricted_skills_for_admin

        hidden_skills = restricted_skills_for_admin(
            is_admin_runtime(getattr(executor, "runtime_metadata", None))
        )
        if hidden_skills:
            skill_ids = [skill_id for skill_id in skill_ids if skill_id not in hidden_skills]
        state.skill_catalog_announced = True
        if not skill_ids:
            return
        from app.agent.skills.listing import collect_catalog_delta, discover_skills

        entries = await asyncio.to_thread(discover_skills, skill_ids)
        announced = self.memory.session.announced_skill_catalog_fingerprints()
        delta = collect_catalog_delta(entries, announced)
        if delta is None:
            return
        content, fingerprints, skill_ids_announced = delta
        # 同时写进会话内存（本回合模型可见、跨回合随历史回放）与转写（落库）。
        self.memory.session.add_skill_catalog(content, list(fingerprints))
        logger.info(
            "skill_catalog_announced",
            session_id=state.session_id,
            skills=list(skill_ids_announced),
            lines=len(fingerprints),
        )
        yield {
            "type": "skill_catalog",
            "data": {"content": content, "fingerprints": list(fingerprints)},
        }

    def _ensure_user_message_written(self, state: RunState) -> None:
        """Persist the current user turn exactly once, after planning context is built."""
        if state.user_message_written:
            return
        content = (
            state.persisted_user_message_content
            if state.persisted_user_message_content is not None
            else state.user_query
        )
        if self._history_tail_is_preseeded_user_turn(state, content):
            # 定时任务执行前已用 prompt 预建会话（目录与实时可见性），历史尾部就是
            # 本轮的同一用户消息；再写一份会让整场运行每次模型调用都带两份 query
            # （2026-11-28 江苏工单审核实测 13.5K 字符 ×2 × 38 次调用）。
            logger.info(
                "user_message_preseed_deduplicated",
                session_id=state.session_id,
                run_id=state.run_id,
                chars=len(content) if isinstance(content, str) else None,
            )
            state.user_message_written = True
            return
        self.writer.add_user_message(content)
        state.user_message_written = True

    def _history_tail_is_preseeded_user_turn(self, state: RunState, content: Any) -> bool:
        """历史只有预建的用户消息、且内容与本轮相同时视为已写入。

        要求历史里没有任何 assistant 消息：正常多轮会话的历史必然含 assistant，
        上一轮失败后重发相同 query 的边界情况不会被误判成预建。
        """
        history = self.memory.session.get_messages_for_llm() or []
        if not history:
            return False
        if any(
            isinstance(message, dict) and message.get("role") == "assistant"
            for message in history
        ):
            return False
        tail = history[-1]
        if not isinstance(tail, dict) or tail.get("role") != "user":
            return False
        return _same_user_content(tail.get("content"), content)

    def _raise_if_cancelled(self) -> None:
        if self.config.cancel_event and self.config.cancel_event.is_set():
            raise AgentRunCancelled("用户已暂停本轮分析")

    @staticmethod
    def _interaction_from_observation(
        observation: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        if not isinstance(observation, dict):
            return None
        results = [observation]
        results.extend(
            item.get("result") for item in (observation.get("tool_results") or [])
            if isinstance(item, dict)
        )
        for result in results:
            metadata = result.get("metadata") if isinstance(result, dict) else None
            interaction = metadata.get("interaction_required") if isinstance(metadata, dict) else None
            if isinstance(interaction, dict) and interaction.get("kind") in {"approval", "structured_question"}:
                return interaction
        return None

    async def _finish_for_interaction(
        self,
        state: RunState,
        planner_result: PlannerResult,
        interaction: Dict[str, Any],
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Dispatch either to a same-run question wait or legacy turn completion."""
        runtime_metadata = getattr(self.executor, "runtime_metadata", None) or {}
        work_item = runtime_metadata.get("work_item")
        user_id = runtime_metadata.get("authenticated_user_id")
        if (
            interaction.get("kind") == "structured_question"
            and "plugin_publish" not in interaction
            and runtime_metadata.get("same_run_questions") is True
            and not runtime_metadata.get("agent_depth")
            and not runtime_metadata.get("scheduled_task")
            and user_id and work_item and self.config.cancel_event is not None
        ):
            async with aclosing(self._wait_for_question(state, interaction, work_item, user_id)) as events:
                async for event in events:
                    yield event
            return

        self._ensure_user_message_written(state)
        state.response_text = (
            "已暂停，等待用户回答后继续。"
            if interaction.get("kind") == "structured_question"
            else "已暂停，等待用户审批后继续。"
        )
        state.task_completed = True
        yield self.events.interaction_required(state, interaction)
        async for event in self.finalizer.complete(
            state,
            state.response_text,
            planner_result=planner_result,
            thought=planner_result.thought,
        ):
            yield event

    async def _wait_for_question(
        self, state: RunState, interaction: Dict[str, Any], work_item: Dict[str, Any], user_id: str,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        from redis.exceptions import RedisError
        from config.settings import settings

        try:
            target = await bind_question_target(work_item)
        except QuestionTargetStale:
            self.writer.add_user_message(
                "【结构化提问未发出】工作项的审核版本已变更。请说明当前版本已变更，"
                "请用户刷新工作台后重试，不要将旧版本的判断应用到新版本。"
            )
            return

        timeout = settings.agent_question_timeout_seconds
        question = new_question_interaction(interaction, target, timeout_seconds=timeout)
        interaction_id = question["interaction_id"]
        try:
            if not await question_interaction_store.register(
                question, user_id=user_id, session_id=state.session_id, run_id=state.run_id,
                timeout_seconds=timeout,
            ):
                self._raise_if_cancelled()
                raise QuestionInteractionUnavailable("question_interaction_registration_failed")
            yield self.events.interaction_required(state, question)
            result = await question_interaction_store.wait(
                interaction_id, cancel_event=self.config.cancel_event,
            )
        except RedisError as exc:
            raise QuestionInteractionUnavailable("question_interaction_store_unavailable") from exc
        finally:
            # Never keep an answerable Redis record after the generator closes.
            try:
                await await_unkillable(question_interaction_store.close(interaction_id, status="cancelled"))
            except RedisError:
                logger.warning("question_interaction_cleanup_failed", interaction_id=interaction_id, exc_info=True)

        self._ensure_user_message_written(state)
        feedback = None
        if result["status"] == "resolved":
            try:
                # Review storage and Redis are independent. Recheck after the
                # handoff before projecting the answer into the planner history.
                await bind_question_target(target)
            except QuestionTargetStale:
                result = {"status": "cancelled", "reason": "interaction_review_changed"}
                feedback = (
                    "【结构化提问已失效】收到答复时审核版本已变更。请说明当前版本已变更，"
                    "请用户刷新工作台后重试，不要将旧版本的判断应用到新版本。"
                )
            else:
                feedback = format_answers(question["questions"], result["answers"])
        elif result.get("decision") == "reject":
            feedback = "【结构化提问回复】用户选择不回答。请根据现有信息继续，并明确仍未知的事项。"
        elif result["status"] == "expired":
            feedback = "【结构化提问超时】未收到用户答复。请根据现有信息继续，并明确仍未知的事项。"
        if feedback:
            self.writer.add_user_message(feedback)
            state.progress_seq += 1

        yield {
            "type": "interaction_resolved",
            "stream": "lifecycle",
            "data": self.events.interaction_required(state, {
                **result,
                "kind": question["kind"],
                "interaction_id": interaction_id,
                "continuation": SAME_RUN,
                **({"content": feedback} if feedback else {}),
            })["data"],
        }
        self._raise_if_cancelled()

    def _format_observation(self, observation: Dict[str, Any]) -> str:
        import json

        if not observation:
            return ""
        return json.dumps(observation, ensure_ascii=False, indent=2, default=str)

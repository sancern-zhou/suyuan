"""Unified run finalization."""

from __future__ import annotations

from typing import Any, AsyncGenerator, Optional

import structlog

from app.agent.markup_sanitizer import (
    DSML_TOOL_CALL_BLOCKED_NOTICE,
    strip_dsml_tool_call_markup,
)
from app.agent.resources.chart_placeholders import normalize_chart_placeholders, redact_chart_paths

from .conversation_writer import ConversationWriter
from .event_bus import RuntimeEventBus
from .types import PlannerResult, RunState

logger = structlog.get_logger()

# 最后一层兜底：正常情况下 runtime 会先停用工具、强制模型基于已有结果文本收尾
# （AgentRuntime._finalize_with_tool_less_summary），只有收尾回合本身失败或为空时
# 才会使用这两段文案。
_TIMEOUT_FALLBACK = (
    "已停止本轮分析，未能生成收尾总结。"
    "当前会话上下文与已生成文件均已保留，可补充说明或调整任务后重试。"
)
_NO_PROGRESS_FALLBACK = (
    "已停止继续调用工具以避免无效消耗。"
    "已保留当前会话上下文；你可以补充时间范围、站点或口径后继续。"
)


class Finalizer:
    def __init__(self, writer: ConversationWriter, event_bus: RuntimeEventBus, agent_logger=None) -> None:
        self.writer = writer
        self.events = event_bus
        self.agent_logger = agent_logger

    async def complete(
        self,
        state: RunState,
        answer: str,
        planner_result: Optional[PlannerResult] = None,
        thought: Any = None,
        stream_answer: bool = True,
        *,
        completion_action: dict | None = None,
        structured_result: bool = False,
    ) -> AsyncGenerator[dict, None]:
        if not structured_result:
            sanitized, had_dsml = strip_dsml_tool_call_markup(answer or "")
            if had_dsml:
                sanitized = sanitized or DSML_TOOL_CALL_BLOCKED_NOTICE
            answer = await normalize_chart_placeholders(sanitized, state.session_id)
            if not (answer or "").strip():
                # 正常收尾却没有任何正文时，用户看到的是"运行结束但什么都没说"。
                # 结构化交付（工作流节点）允许空正文，普通对话不允许——这里补一句
                # 可读的收尾说明并留日志，让"模型空收尾"这件事可见，而不是静默。
                logger.warning(
                    "empty_completion_without_user_text",
                    session_id=state.session_id,
                    iteration=state.iteration,
                    mode=state.mode,
                )
                answer = (
                    "本轮运行已结束，但没有生成面向用户的结论。"
                    "可能是任务在收尾前被中断，或模型未输出正文；"
                    "会话记录与已生成的文件均已保留，可继续追问或要求补完。"
                )
        state.response_text = answer or ""
        if isinstance(thought, str):
            thought = redact_chart_paths(thought)
        if completion_action is not None:
            self.writer.add_iteration(
                thought,
                {**completion_action, "answer": state.response_text},
                {"success": True, "summary": "任务完成"},
            )
        state.task_completed = True
        self.writer.add_final_assistant_message(state, planner_result, thought=thought)
        if self.agent_logger:
            self.agent_logger.end_run(
                status="completed",
                response=state.response_text,
                metadata={"iterations": state.iteration},
            )
        if stream_answer and not state.response_streamed:
            async for event in self._stream_response(state):
                yield event
        yield self.events.agent_finish(state, thought=thought)
        yield self.events.complete(state)

    async def _stream_response(self, state: RunState) -> AsyncGenerator[dict, None]:
        """Emit the assistant response body through the streaming_text channel."""
        answer = state.response_text or ""
        if answer:
            for chunk in self._chunk_text(answer):
                yield self.events.assistant_delta(state, chunk, is_complete=False)
        yield self.events.assistant_delta(state, "", is_complete=True)
        state.response_streamed = True

    def _chunk_text(self, text: str, size: int = 80):
        for index in range(0, len(text), size):
            yield text[index:index + size]

    async def timeout(self, state: RunState, reason: Optional[str] = None) -> AsyncGenerator[dict, None]:
        """步数/时间预算耗尽终态：仅在强制文本收尾失败或为空时的最后兜底。"""
        # reason 取自时间预算终态（extended_timeout / stalled_no_progress）；
        # 缺省维持历史语义 max_iterations_reached（轮次预算模式）。
        reason = reason or "max_iterations_reached"
        state.response_text = _TIMEOUT_FALLBACK
        state.task_completed = False
        if not state.assistant_message_written:
            self.writer.session.add_assistant_response(state.response_text)
            state.assistant_message_written = True
        if self.agent_logger:
            self.agent_logger.end_run(
                status="timeout",
                metadata={"iterations": state.iteration, "reason": reason},
            )
        async for event in self._stream_response(state):
            yield event
        yield self.events.complete(state, status="incomplete", reason=reason)

    async def no_progress(self, state: RunState) -> AsyncGenerator[dict, None]:
        """无进展熔断：连续多轮无成功工具结果与正文输出，判定任务停摆。

        正常路径由 runtime 停用工具、让模型自己输出收尾总结；这里的文案只是
        收尾回合失败或为空时的最后兜底。会话上下文保留，用户可补充指示后继续。
        """
        state.response_text = _NO_PROGRESS_FALLBACK
        state.task_completed = False
        if not state.assistant_message_written:
            self.writer.session.add_assistant_response(state.response_text)
            state.assistant_message_written = True
        if self.agent_logger:
            self.agent_logger.end_run(
                status="timeout",
                metadata={"iterations": state.iteration, "reason": "no_progress_detected"},
            )
        async for event in self._stream_response(state):
            yield event
        yield self.events.complete(state, status="incomplete", reason="no_progress_detected")

    async def fatal_error(self, state: RunState, error: Exception) -> AsyncGenerator[dict, None]:
        if self.agent_logger:
            self.agent_logger.log_error(error=str(error), error_type="fatal")
            self.agent_logger.end_run(status="failed", metadata={"error": str(error)})
        yield self.events.fatal_error(state, error, user_message=self._user_message(error))

    @staticmethod
    def _user_message(error: Exception) -> str | None:
        """重试链耗尽时给用户友好文案，而不是把网关堆栈直接糊到对话区。"""
        from app.services.llm_failover import (
            TRANSIENT_FAILURE_USER_MESSAGE,
            is_transient_failure,
        )

        return TRANSIENT_FAILURE_USER_MESSAGE if is_transient_failure(error) else None

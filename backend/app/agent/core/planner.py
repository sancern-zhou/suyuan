"""
ReAct Agent 规划器 (Planner) - V4 按模式过滤

使用 Anthropic 原生工具调用，但按模式过滤 tools schema。

核心特性:
- 按模式过滤工具定义（Expert 只传 44 个工具，不是 94 个）
- 系统提示词不包含工具列表（避免与 tools schema 重复）
- 节省 token：Expert 模式节省 53%（163 KB），Query 模式节省 62%（190 KB）
- LLM 从 tools 参数获取工具定义，生成原生 tool_use 调用
"""

import json
from datetime import datetime
from typing import Any, AsyncGenerator, Dict, List, Optional

import structlog

from app.agent.context.execution_context import ExecutionContext
from app.agent.memory.context_compressor import is_compact_memory_message
from app.agent.markup_sanitizer import (
    DSML_TOOL_CALL_BLOCKED_NOTICE,
    strip_dsml_tool_call_markup,
)
from app.services.llm_failover import (
    classify_llm_failure,
    is_media_fetch_failure_message,
)
from app.services.llm_service import ToolCallArgumentsError, llm_service
from app.tools.base.registry import ToolRegistry
from app.utils.llm_context_logger import get_llm_context_logger
from app.utils.token_budget import COMPRESSION_THRESHOLD_RATIO, token_budget_manager

logger = structlog.get_logger()

_INTERNAL_COMPACTION_MARKERS = (
    "# 工作记忆压缩",
    "Runtime memory summary from earlier turns.",
    "<compact_memory_context>",
    "This session is being continued from a previous conversation that ran out of context.",
)


def _is_internal_compaction_text(text: str) -> bool:
    """Recognize a leaked compaction result before it reaches the user stream."""
    normalized = (text or "").lstrip()
    return any(normalized.startswith(marker) for marker in _INTERNAL_COMPACTION_MARKERS)


def _could_be_internal_compaction_prefix(text: str) -> bool:
    normalized = (text or "").lstrip()
    return any(marker.startswith(normalized) for marker in _INTERNAL_COMPACTION_MARKERS)


def _promote_compact_memory_to_system(
    system_prompt: Any,
    conversation_history: List[Dict[str, Any]],
) -> tuple[Any, List[Dict[str, Any]]]:
    """Move internal compaction summaries out of user messages into system context."""
    summaries: List[str] = []
    kept_messages: List[Dict[str, Any]] = []
    for message in conversation_history:
        if not is_compact_memory_message(message):
            kept_messages.append(message)
            continue
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            summaries.append(content.strip())
    if not summaries:
        return system_prompt, conversation_history

    summary_body = "\n\n".join(summaries)
    summary_layer = (
        '<context_layer name="history_summary" priority="9">\n'
        f"{summary_body}\n"
        "</context_layer>"
    )
    if isinstance(system_prompt, list):
        system_prompt = [*system_prompt, {"type": "text", "text": summary_layer}]
    else:
        system_prompt = f"{system_prompt}\n\n{summary_layer}"
    return system_prompt, kept_messages


def _repair_unescaped_json_quotes(raw: str) -> Optional[dict]:
    """修复模型流式工具入参中字符串值内未转义的英文双引号。

    实测案例：ask_user_question 的选项描述含 ``判断"高出来一层"是输送还是本地``，
    内层引号未转义导致严格解析失败。逐字符扫描：处于字符串内遇到 `"` 时，
    其后第一个非空白字符不是结构字符（,:}]）则视为内容引号补转义，否则视为闭合。
    仅在严格解析失败后调用；修复后必须能通过 json.loads 才返回，否则返回 None。
    """
    if '"' not in raw:
        return None
    out: List[str] = []
    in_string = False
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if in_string and ch == "\\":
            out.append(ch)
            if i + 1 < n:
                out.append(raw[i + 1])
                i += 1
            i += 1
            continue
        if ch == '"':
            if not in_string:
                in_string = True
                out.append(ch)
            else:
                j = i + 1
                while j < n and raw[j] in " \t\r\n":
                    j += 1
                nxt = raw[j] if j < n else ""
                if nxt in (",", "}", "]", ":"):
                    in_string = False
                    out.append(ch)
                else:
                    out.append('\\"')
            i += 1
            continue
        out.append(ch)
        i += 1
    repaired = "".join(out)
    try:
        recovered = json.loads(repaired)
    except json.JSONDecodeError:
        return None
    return recovered if isinstance(recovered, dict) else None

class ReActPlanner:
    """
    ReAct规划器: 按模式过滤工具定义（V4 架构）

    核心优化:
    - 按模式过滤 tools schema（不同模式传递不同的工具集）
    - 系统提示词不包含工具列表（避免与 tools schema 重复）
    - 节省 token：Expert 模式节省 53%，Query 模式节省 62%

    工作原理:
    - 传递按模式过滤的 tools schema（让 Anthropic 生成原生 tool_use）
    - LLM 从 tools 参数获取工具定义
    - 解析 tool_use blocks（不需要原始 schema）
    """

    def __init__(
        self,
        tool_registry: ToolRegistry = None,
        context: Optional[ExecutionContext] = None,
        llm_client=None,
        max_context_turns: int = 3
    ):
        self._tool_registry = tool_registry
        self.context = context
        self.llm_service = llm_client or llm_service
        self.max_context_turns = max_context_turns
        self.is_interruption = False

    @property
    def tool_registry(self):
        """延迟加载 tool_registry，支持从外部注入"""
        if self._tool_registry is not None:
            return self._tool_registry
        try:
            from app.agent.tool_adapter import get_react_agent_tool_registry
            return get_react_agent_tool_registry()
        except Exception as e:
            logger.warning("tool_registry_load_failed_returning_empty", error=str(e))
            return {}

    def _fix_missing_tool_results(self, conversation_history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """检测并修复缺失的 tool_result 消息

        Anthropic API 要求每个 tool_use 都有对应的 tool_result，
        缺失会导致 API 报错。此方法自动补全缺失的 error tool_result。

        Args:
            conversation_history: 对话历史

        Returns:
            修复后的对话历史
        """
        from app.agent.utils.anthropic_messages import (
            detect_missing_tool_results,
            generate_missing_tool_result_messages,
        )

        missing_tool_use_ids = detect_missing_tool_results(conversation_history)
        if missing_tool_use_ids:
            logger.warning(
                "missing_tool_results_detected",
                missing_count=len(missing_tool_use_ids),
                missing_ids=list(missing_tool_use_ids)
            )
            assistant_messages = [
                msg for msg in conversation_history
                if msg.get("role") == "assistant"
            ]
            missing_messages = generate_missing_tool_result_messages(
                assistant_messages[-5:],
                error_message="工具执行被中断或失败"
            )
            conversation_history.extend(missing_messages)
            logger.info(
                "missing_tool_results_fixed",
                added_count=len(missing_messages)
            )
        return conversation_history

    @staticmethod
    def _build_messages(
        conversation_history: List[Dict[str, Any]],
        user_content: Any,
    ) -> List[Dict[str, Any]]:
        """Append real input while keeping tool continuations at tool_result."""
        messages = list(conversation_history)
        if isinstance(user_content, str):
            if not user_content.strip():
                return messages
        elif isinstance(user_content, list):
            # Image/document-only input is meaningful even without any text.
            user_content = [
                block for block in user_content
                if not (
                    isinstance(block, dict)
                    and block.get("type") == "text"
                    and not str(block.get("text") or "").strip()
                )
            ]
        if user_content:
            messages.append({"role": "user", "content": user_content})
        return messages

    @staticmethod
    def _is_fetch_url_failure(exc: Exception) -> bool:
        return is_media_fetch_failure_message(str(exc))

    @staticmethod
    def _base64_retry_content(user_content: Any, attachments: Optional[List[Dict[str, Any]]]) -> Any:
        if not attachments:
            return user_content
        text = ""
        if isinstance(user_content, list) and user_content:
            first = user_content[0]
            if isinstance(first, dict) and first.get("type") == "text":
                text = str(first.get("text") or "")
        elif isinstance(user_content, str):
            text = user_content

        from app.agent.runtime.multimodal import build_base64_user_content

        retry_content = build_base64_user_content(text, attachments)
        return retry_content if retry_content != text else user_content

    async def think_and_action(
        self,
        query: str,
        system_prompt: Any,
        user_conversation: str,
        tools: List[Dict],
        iteration: int = 0,
        mode: str = "expert",
        conversation_history: Optional[List[Dict[str, Any]]] = None,
        user_content: Optional[Any] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
        llm_provider: Optional[str] = None,
        llm_model: Optional[str] = None,
        auto_profile: Optional[str] = None,
        enforce_context_budget: bool = True,
    ) -> Dict[str, Any]:
        """原生工具调用规划器（非流式）

        使用 Anthropic 原生 tool_use blocks，按模式过滤工具定义。

        Args:
            tools: 按模式过滤的工具 schema（Expert 模式约 44 个工具，节省 53% token）

        Returns:
            {
                "thought": str,
                "action": {
                    "type": "TOOL_CALL" | "PLAIN_TEXT_REPLY",
                    "tool": str,
                    "tool_call_id": str,
                    "args": Dict,
                    "answer": str
                }
            }
        """
        from app.agent.tool_adapter import convert_openai_to_anthropic_schema

        if conversation_history is None:
            conversation_history = []

        conversation_history = self._fix_missing_tool_results(conversation_history)
        system_prompt, conversation_history = _promote_compact_memory_to_system(
            system_prompt,
            conversation_history,
        )

        # 构建 messages（Anthropic API 不接受 system 在 messages 中）
        messages = self._build_messages(
            conversation_history,
            user_content if user_content is not None else user_conversation,
        )

        # 转换工具为 Anthropic 格式
        anthropic_tools = [
            convert_openai_to_anthropic_schema(tool)
            for tool in tools
        ]

        logger.info("anthropic_planner_call", iteration=iteration, mode=mode, tool_count=len(tools))

        try:
            llm_response = await self.llm_service.chat_anthropic(
                messages=messages,
                tools=anthropic_tools,
                temperature=0.3,
                system=system_prompt,
                provider=llm_provider,
                model=llm_model,
                auto_profile=auto_profile,
                enforce_context_budget=enforce_context_budget,
            )
        except Exception as exc:
            retry_content = self._base64_retry_content(user_content, attachments)
            if not self._is_fetch_url_failure(exc) or retry_content is user_content:
                raise
            logger.warning(
                "anthropic_planner_retrying_with_base64_image",
                provider=llm_provider,
                model=llm_model,
                error=str(exc)[:300],
            )
            retry_messages = self._build_messages(conversation_history, retry_content)
            llm_response = await self.llm_service.chat_anthropic(
                messages=retry_messages,
                tools=anthropic_tools,
                temperature=0.3,
                system=system_prompt,
                provider=llm_provider,
                model=llm_model,
                auto_profile=auto_profile,
            )

        return self._parse_anthropic_response(
            llm_response,
        )

    @staticmethod
    def _build_context_usage(usage: Dict[str, Any], model: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """把 LLM 流事件的 usage 换算为上下文占用快照（message_start / 结束帧 message_delta 均可）。

        口径按协议分支归一：
        - Anthropic 原生 usage（model_dump）带 cache_creation_input_tokens 键，
          input_tokens 不含缓存命中，真实 prompt 占用 = input + cache_read + cache_creation；
        - OpenAI 兼容适配器（含 DeepSeek prompt_cache_hit_tokens）把总 prompt（缓存命中为其
          子集）映射为 input_tokens，不得再叠加，否则把缓存命中部分算了两次。
        窗口与压缩阈值取自 token_budget_manager（压缩预算的单一事实源），展示线与压缩线一致。
        """
        input_tokens = usage.get("input_tokens")
        # None=无 usage；0=OpenAI 兼容协议 message_start 的占位帧（真实值在结束帧 message_delta）
        if not input_tokens:
            return None
        cache_read = usage.get("cache_read_input_tokens") or 0
        cache_creation = usage.get("cache_creation_input_tokens") or 0
        if "cache_creation_input_tokens" in usage:
            context_tokens = int(input_tokens) + int(cache_read) + int(cache_creation)
        else:
            # OpenAI 兼容语义：input_tokens 已含缓存命中
            context_tokens = int(input_tokens)
        # 优先用实际模型的窗口与压缩线（fallback/小窗口候选时不再沿用全局 200K）。
        # 全局配置是部署上限：取 min(模型窗口, 全局窗口)，避免把更小的模型窗口
        # 撑回全局值。
        global_window = int(token_budget_manager.max_context_tokens or 0)
        context_window = global_window
        compact_ratio = COMPRESSION_THRESHOLD_RATIO
        try:
            from ...utils.token_budget import resolve_model_budget

            budget = resolve_model_budget(None, model) if model else None
            profile_window = int(getattr(budget, "context_window", 0) or 0)
            if profile_window > 0:
                context_window = min(profile_window, global_window) if global_window > 0 else profile_window
                ratio = getattr(budget, "compact_threshold", None)
                if isinstance(ratio, (int, float)) and ratio > 0:
                    compact_ratio = float(ratio) if ratio <= 1 else float(ratio) / profile_window
        except Exception:
            pass
        cache_hit_rate = int(cache_read) / context_tokens if context_tokens > 0 else None
        return {
            "input_tokens": int(input_tokens),
            "cache_read_input_tokens": int(cache_read),
            "cache_creation_input_tokens": int(cache_creation),
            "context_tokens": context_tokens,
            "context_window": context_window,
            "compact_threshold_tokens": int(context_window * compact_ratio),
            "cache_hit_rate": round(cache_hit_rate, 4) if cache_hit_rate is not None else None,
            "model": model,
            "timestamp": datetime.utcnow().isoformat(),
        }

    async def think_and_action_streaming(
        self,
        query: str,
        system_prompt: Any,
        user_conversation: str,
        tools: List[Dict],
        iteration: int = 0,
        mode: str = "expert",
        conversation_history: Optional[List[Dict[str, Any]]] = None,
        user_content: Optional[Any] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
        llm_provider: Optional[str] = None,
        llm_model: Optional[str] = None,
        auto_profile: Optional[str] = None,
        enforce_context_budget: bool = True,
        _stream_retry_allowed: bool = True,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """流式规划器（按模式过滤 tools schema）

        使用 Anthropic streaming API，按模式传递工具定义。
        按 content_block 事件逐步 yield：
        - text blocks: 流式输出文本内容
        - tool_use blocks: 完成后 yield 工具调用

        失败处置：中断后保持流式重试一次（_stream_retry_allowed），不再回退非流式。
        非流式请求需要一次性生成完整长 JSON 载荷，遇到超长工具参数时更容易被上游
        网关判超时（2026-11-14 江西噪声会话 12:10-12:14 连续 504 即由此放大）；
        且流的可见内容一旦下发就无法撤回，重试会重复输出。

        Args:
            tools: 按模式过滤的工具 schema（Expert 模式约 44 个工具，节省 53% token）

        Yields:
            流式事件:
            - {"type": "streaming_text", "data": {"chunk": str, "is_complete": bool}}
            - {"type": "thought", "data": {"thought": str}}
            - {"type": "tool_use", "data": {"tool_use_id": str, "tool_name": str, "input": Dict}}
            - {"type": "action", "data": {"thought": str, "action": Dict}}
        """
        from app.agent.tool_adapter import convert_openai_to_anthropic_schema

        if conversation_history is None:
            conversation_history = []

        conversation_history = self._fix_missing_tool_results(conversation_history)
        system_prompt, conversation_history = _promote_compact_memory_to_system(
            system_prompt,
            conversation_history,
        )

        messages = self._build_messages(
            conversation_history,
            user_content if user_content is not None else user_conversation,
        )

        # 转换工具为 Anthropic 格式
        anthropic_tools = [
            convert_openai_to_anthropic_schema(tool)
            for tool in tools
        ]

        logger.info("planner_streaming_call", iteration=iteration, mode=mode, tool_count=len(tools))

        # 累积 content blocks
        current_blocks: List[Dict[str, Any]] = []
        current_thinking_block: Optional[Dict[str, Any]] = None  # ✅ 新增：thinking block
        current_text_block: Optional[Dict[str, Any]] = None  # {"index": int, "text": str}
        text_stream_buffer = ""
        text_stream_suppressed = False
        text_stream_guard_decided = False
        current_tool_block: Optional[Dict[str, Any]] = None  # {"index": int, "id": str, "name": str, "input_json": str}
        # V4: 追踪已 yield 的 tool_use 数量（避免重复处理）
        yielded_tool_use_count = 0
        # 本轮 token 用量累计（usage_delta 遥测的事件源）：message_start 给输入侧、
        # message_delta 给输出侧（OpenAI 兼容协议两者都在 delta 帧），message_stop
        # 合并产出一次 usage_delta，供运行时累计 spent_tokens。
        turn_usage_acc: Dict[str, int] = {}
        # 是否已有用户可见内容下发（文本/tool_use）。一旦下发就不能重放整轮，
        # 否则前端会看到重复输出与重复工具调用。thinking_delta 只进日志侧展示、
        # 运行时不转发用户，重放安全，因此不计入。
        emitted_visible = False
        # 上游结束帧给出的 stop_reason；None 表示流被网关掐断（无 finish_reason）。
        # 只用于判定“仅 thinking 无正文”是否为截断残留，不参与其他路由。
        final_stop_reason: Optional[str] = None

        def _acc_turn_usage(usage: Dict[str, Any]) -> None:
            for field in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"):
                value = usage.get(field)
                if isinstance(value, (int, float)) and value > 0:
                    turn_usage_acc[field] = max(int(turn_usage_acc.get(field) or 0), int(value))

        try:
            async for event in self.llm_service.chat_anthropic_streaming(
                messages=messages,
                tools=anthropic_tools,
                temperature=0.3,
                system=system_prompt,
                provider=llm_provider,
                model=llm_model,
                auto_profile=auto_profile,
                enforce_context_budget=enforce_context_budget,
            ):
                event_type = event["type"]
                event_data = event["data"]

                if event_type == "content_block_start":
                    block = event_data["block"]
                    index = event_data["index"]

                    if block.type == "thinking":
                        # ✅ 处理 thinking block
                        current_thinking_block = {"index": index, "thinking": ""}
                    elif block.type == "text":
                        current_text_block = {"index": index, "text": ""}
                        text_stream_buffer = ""
                        text_stream_suppressed = False
                        text_stream_guard_decided = False
                    elif block.type == "tool_use":
                        initial_input = getattr(block, "input", None)
                        if not isinstance(initial_input, dict):
                            initial_input = {}
                        current_tool_block = {
                            "index": index,
                            "id": block.id,
                            "name": block.name,
                            "input_json": "",
                            "input": initial_input,
                        }

                elif event_type == "content_block_delta":
                    index = event_data["index"]
                    delta = event_data["delta"]

                    if delta.type == "text_delta":
                        text_chunk = delta.text
                        if current_text_block and current_text_block["index"] == index:
                            current_text_block["text"] += text_chunk
                        # Hold the short prefix until we know this is not a leaked
                        # compact summary. Normal answers still stream after the guard.
                        if not text_stream_suppressed:
                            text_stream_buffer += text_chunk
                            if _is_internal_compaction_text(text_stream_buffer):
                                text_stream_suppressed = True
                                text_stream_buffer = ""
                            elif (
                                not text_stream_guard_decided
                                and len(text_stream_buffer) < 256
                                and _could_be_internal_compaction_prefix(text_stream_buffer)
                            ):
                                pass
                            else:
                                text_stream_guard_decided = True
                                visible_chunk = text_stream_buffer
                                text_stream_buffer = ""
                                if visible_chunk:
                                    emitted_visible = True
                                    yield {
                                        "type": "streaming_text",
                                        "data": {"chunk": visible_chunk, "is_complete": False}
                                    }

                    elif delta.type == "thinking_delta":
                        # ✅ 处理 thinking 增量
                        thinking_chunk = delta.thinking
                        if current_thinking_block and current_thinking_block["index"] == index:
                            current_thinking_block["thinking"] += thinking_chunk

                            # ✅ 实时发送 thinking_delta 事件（流式显示思考过程）
                            yield {
                                "type": "thinking_delta",
                                "data": {
                                    "chunk": thinking_chunk,
                                    "is_complete": False
                                }
                            }

                    elif delta.type == "signature_delta":
                        # ✅ 处理 redacted_thinking 签名增量
                        # 当收到 signature_delta 时，该 block 是 redacted_thinking
                        if current_thinking_block and current_thinking_block["index"] == index:
                            current_thinking_block["is_redacted"] = True
                            current_thinking_block["signature"] = getattr(delta, "signature", "")

                    elif delta.type == "input_json_delta":
                        json_chunk = delta.partial_json
                        if current_tool_block and current_tool_block["index"] == index:
                            current_tool_block["input_json"] += json_chunk

                elif event_type == "content_block_stop":
                    index = event_data["index"]

                    if current_thinking_block and current_thinking_block["index"] == index:
                        # ✅ 保存完整的 thinking block
                        # ⚠️ DeepSeek 不支持 redacted_thinking，只支持 thinking
                        # 对于 DeepSeek，即使有 signature_delta，也保存为 thinking 类型
                        is_deepseek = (
                            self.llm_service.provider == "deepseek" or
                            "deepseek" in self.llm_service.model.lower()
                        )

                        if is_deepseek:
                            # DeepSeek: 始终使用 thinking 类型，忽略 signature_delta
                            current_blocks.append({
                                "type": "thinking",
                                "thinking": current_thinking_block["thinking"]
                            })
                        elif current_thinking_block.get("is_redacted"):
                            # 真正的 Anthropic API: 支持 redacted_thinking
                            current_blocks.append({
                                "type": "redacted_thinking",
                                "data": current_thinking_block.get("signature", "")
                            })
                        else:
                            current_blocks.append({
                                "type": "thinking",
                                "thinking": current_thinking_block["thinking"]
                            })

                        # ✅ 发送 thinking 完成事件
                        yield {
                            "type": "thinking_delta",
                            "data": {
                                "chunk": "",
                                "is_complete": True
                            }
                        }

                        current_thinking_block = None

                    if current_text_block and current_text_block["index"] == index:
                        if not text_stream_suppressed and text_stream_buffer:
                            emitted_visible = True
                            yield {
                                "type": "streaming_text",
                                "data": {"chunk": text_stream_buffer, "is_complete": False}
                            }
                        text_stream_buffer = ""
                        current_blocks.append({
                            "type": "text",
                            "text": current_text_block["text"]
                        })
                        current_text_block = None

                    elif current_tool_block and current_tool_block["index"] == index:
                        # 解析完整的 tool_use input JSON
                        tool_input = current_tool_block.get("input", {})
                        if current_tool_block["input_json"]:
                            raw_input_json = current_tool_block["input_json"]
                            try:
                                tool_input = json.loads(raw_input_json)
                            except json.JSONDecodeError as exc:
                                # 无思考模型流式长载荷的常见伪影：合法 JSON 后多吐
                                # 冗余字符（实测为单个多余 `}`）。Extra data 时用
                                # raw_decode 取第一个完整 JSON 值恢复调用，尾部丢弃。
                                recovered = None
                                if isinstance(exc, json.JSONDecodeError) and str(exc).startswith("Extra data"):
                                    try:
                                        recovered, _ = json.JSONDecoder().raw_decode(raw_input_json)
                                    except json.JSONDecodeError:
                                        recovered = None
                                if isinstance(recovered, dict):
                                    tool_input = recovered
                                    logger.warning(
                                        "tool_use_input_json_recovered_extra_data",
                                        tool_name=current_tool_block["name"],
                                        raw_json_length=len(raw_input_json),
                                        raw_json_tail=raw_input_json[-200:],
                                        error=str(exc),
                                    )
                                else:
                                    # 字符串值内未转义引号（模型输出常见毛病）：
                                    # 尝试补转义修复，成功即恢复调用，不向用户泄漏内部错误。
                                    repaired = _repair_unescaped_json_quotes(raw_input_json)
                                    if repaired is not None:
                                        tool_input = repaired
                                        logger.warning(
                                            "tool_use_input_json_repaired_unescaped_quotes",
                                            tool_name=current_tool_block["name"],
                                            raw_json_length=len(raw_input_json),
                                            error=str(exc),
                                        )
                                    else:
                                        logger.warning(
                                            "tool_use_input_json_parse_failed",
                                            tool_name=current_tool_block["name"],
                                            raw_json_length=len(raw_input_json),
                                            raw_json_head=raw_input_json[:500],
                                            raw_json_tail=raw_input_json[-2000:],
                                            error=str(exc),
                                        )
                                        current_blocks.append({
                                            "type": "text",
                                            "text": (
                                                f"Tool call for {current_tool_block['name']} was not executed because "
                                                "the streamed tool input JSON was malformed. Retry with a smaller tool "
                                                "input or write large payloads to a file and pass the file path."
                                            ),
                                        })
                                        current_tool_block = None
                                        continue

                        tool_block = {
                            "type": "tool_use",
                            "id": current_tool_block["id"],
                            "name": current_tool_block["name"],
                            "input": tool_input
                        }
                        current_blocks.append(tool_block)
                        current_tool_block = None

                        # V4 核心：content_block_stop 时立即 yield tool_use 事件
                        # 让 StreamingToolExecutor 可以在流中立即启动工具执行
                        yielded_tool_use_count += 1
                        emitted_visible = True
                        yield {
                            "type": "tool_use",
                            "data": {
                                "tool_use_id": tool_block["id"],
                                "tool_name": tool_block["name"],
                                "input": tool_input
                            }
                        }

                        logger.info(
                            "streaming_tool_use_yielded_early",
                            tool_name=tool_block["name"],
                            tool_use_id=tool_block["id"][:12],
                            yielded_count=yielded_tool_use_count,
                        )

                elif event_type == "message_start":
                    _acc_turn_usage(event_data.get("usage") or {})
                    context_usage = self._build_context_usage(
                        event_data.get("usage") or {},
                        model=event_data.get("model"),
                    )
                    if context_usage:
                        yield {"type": "context_usage", "data": context_usage}

                elif event_type == "message_delta":
                    stop_reason = event_data.get("stop_reason")
                    final_stop_reason = stop_reason
                    logger.info(
                        "anthropic_stream_message_delta",
                        stop_reason=stop_reason
                    )
                    # OpenAI 兼容协议的真实 usage 在结束帧 message_delta（message_start 为占位 0）；
                    # Anthropic 原生路径此处无 input_tokens，_build_context_usage 返回 None 自然跳过。
                    _acc_turn_usage(event_data.get("usage") or {})
                    context_usage = self._build_context_usage(
                        event_data.get("usage") or {},
                        model=event_data.get("model"),
                    )
                    if context_usage:
                        yield {"type": "context_usage", "data": context_usage}

                elif event_type == "message_stop":
                    # 流结束，处理累积的 content blocks
                    # ✅ 调试日志：打印原始 blocks
                    logger.info(
                        "message_stop_blocks_received",
                        iteration=iteration,
                        total_blocks=len(current_blocks),
                        blocks_types=[b.get("type") for b in current_blocks],
                        blocks_preview=[{"type": b.get("type"), "preview": str(b)[:100]} for b in current_blocks[:3]]
                    )
                    result = self._parse_accumulated_blocks(
                        current_blocks,
                        stop_reason=final_stop_reason,
                    )

                    # 本轮用量遥测（Usage, not budget）：每轮模型调用结束产出一次
                    # usage_delta，运行时累计 spent_tokens；只记账不设上限。
                    if turn_usage_acc:
                        input_tokens = int(turn_usage_acc.get("input_tokens") or 0)
                        output_tokens = int(turn_usage_acc.get("output_tokens") or 0)
                        turn_tokens = input_tokens + output_tokens
                        if turn_tokens > 0:
                            yield {
                                "type": "usage_delta",
                                "data": {
                                    "input_tokens": input_tokens,
                                    "cache_read_input_tokens": int(turn_usage_acc.get("cache_read_input_tokens") or 0),
                                    "cache_creation_input_tokens": int(turn_usage_acc.get("cache_creation_input_tokens") or 0),
                                    "output_tokens": output_tokens,
                                    "total_tokens": turn_tokens,
                                },
                            }
                        turn_usage_acc.clear()

                    # 提取 thought
                    text_content = ""
                    for b in current_blocks:
                        if b["type"] == "text":
                            text_content = b["text"]
                            break

                    # ✅ 先 yield thought 事件（在 streaming_text complete 之前）
                    # 这样前端可以在最终答案消息创建前收到思考内容
                    yield {
                        "type": "thought",
                        "data": {
                            "thought": result.get("thought", ""),
                            "text_content": text_content
                        }
                    }

                    # ✅ 新增：如果有真实的 thinking 内容，单独发送
                    raw_thinking_blocks = result.get("raw_thinking_blocks", [])
                    if raw_thinking_blocks:
                        # 提取真实的 thinking 内容（过滤 redacted_thinking）
                        real_thinking = ""
                        for block in raw_thinking_blocks:
                            if block.get("type") == "thinking":
                                thinking_content = block.get("thinking", "")
                                if thinking_content:
                                    real_thinking += thinking_content + "\n"

                        if real_thinking.strip():
                            yield {
                                "type": "thinking_content",
                                "data": {
                                    "content": real_thinking.strip()
                                }
                            }

                    # 发送 streaming_text 完成标记（如果有文本块）
                    has_text = any(b["type"] == "text" for b in current_blocks)
                    has_visible_text = has_text and result.get("action", {}).get("type") != "INTERNAL_COMPACTION"
                    if has_visible_text:
                        yield {
                            "type": "streaming_text",
                            "data": {"chunk": "", "is_complete": True}
                        }

                    # yield 最终 action 事件（包含所有 tool_use blocks 信息）
                    # V4: 将已 yield 的 tool_use 数量传给 loop，让它知道哪些已在流中启动
                    result["yielded_tool_use_count"] = yielded_tool_use_count
                    yield {
                        "type": "action",
                        "data": result
                    }

        except Exception as e:
            logger.error(
                "anthropic_planner_streaming_failed",
                error=str(e),
                error_type=type(e).__name__,
                emitted_visible=emitted_visible,
            )
            # 流式失败后只做同协议流式重投一次，绝不回退非流式：
            # 非流式要一次性生成完整长 JSON 载荷，超长工具参数（本次事故的
            # execute_echarts_python）更易被上游网关判超时，形成
            # "参数截断 → 非流式 → 504 → 单候选冷却" 的自我放大循环。
            # 触发面与旧逻辑一致（任何流式失败）；递归时 _stream_retry_allowed
            # 关闭，保证最多多试一次。已下发用户可见内容（文本/tool_use）时不重试，
            # 避免前端重复输出。抓图失败可改用内联 base64 重投。
            retry_content = self._base64_retry_content(user_content, attachments)
            retry_with_base64 = (
                self._is_fetch_url_failure(e) and retry_content is not user_content
            )
            failure = classify_llm_failure(e)
            if self._is_local_budget_exceeded(e):
                # 本地预算硬校验拦截：同负载重投必然再被拦，直接交运行时要压缩后重跑。
                logger.warning(
                    "anthropic_planner_streaming_budget_exceeded_no_retry",
                    error_type=type(e).__name__,
                )
                raise
            if isinstance(e, ToolCallArgumentsError) and e.truncated:
                # 上游截断（无 finish_reason 即收流）是确定性失败：同负载重投
                # 必然再被截断（实测 132 次请求逐字节相同）。直接交给运行时
                # 回灌错误并让模型缩短参数，不在生成器内浪费一次 6 秒重试。
                logger.warning(
                    "anthropic_planner_streaming_truncated_no_retry",
                    tool_name=e.tool_name,
                    received_chars=len(str(e.raw or "")),
                )
                raise
            if not _stream_retry_allowed or emitted_visible:
                raise
            logger.info(
                "anthropic_planner_streaming_retry",
                retry_with_base64=retry_with_base64,
                failure_reason=failure.reason,
                error_type=type(e).__name__,
            )
            async for event in self.think_and_action_streaming(
                query=query,
                system_prompt=system_prompt,
                user_conversation=user_conversation,
                tools=tools,
                iteration=iteration,
                mode=mode,
                conversation_history=conversation_history,
                user_content=retry_content if retry_with_base64 else user_content,
                attachments=attachments,
                llm_provider=llm_provider,
                llm_model=llm_model,
                auto_profile=auto_profile,
                enforce_context_budget=enforce_context_budget,
                _stream_retry_allowed=False,
            ):
                yield event

    @staticmethod
    def _is_local_budget_exceeded(error: Exception) -> bool:
        """本地上下文硬预算拦截（与 provider 溢出走同一条压缩恢复链）。"""
        try:
            from ...utils.token_budget import ContextBudgetExceeded

            return isinstance(error, ContextBudgetExceeded)
        except Exception:
            return type(error).__name__ == "ContextBudgetExceeded"

    def _parse_anthropic_response(
        self,
        llm_response: Dict[str, Any],
    ) -> Dict[str, Any]:
        """解析 Anthropic 非流式响应

        通过遍历 content blocks 检测工具调用（不依赖 stop_reason）

        Args:
            llm_response: Anthropic API 响应

        Returns:
            标准化的规划结果
        """
        content_blocks = llm_response["content"]

        # 分离不同类型的 blocks
        thinking_blocks = [
            block for block in content_blocks
            if block.type == "thinking"
        ]
        tool_use_blocks = [
            block for block in content_blocks
            if block.type == "tool_use"
        ]
        text_blocks = [
            block for block in content_blocks
            if block.type == "text"
        ]

        # ✅ 提取 thinking 内容（如果有）
        thinking_text = ""
        if thinking_blocks:
            # 合并所有 thinking blocks
            thinking_text = " ".join([
                (block.thinking if hasattr(block, 'thinking') else "")
                for block in thinking_blocks
            ])

        # ✅ 提取对话文本（用于answer字段）
        full_text = " ".join([
            (block.text if hasattr(block, 'text') else "")
            for block in text_blocks
        ])

        if not tool_use_blocks:
            if _is_internal_compaction_text(full_text):
                logger.warning(
                    "internal_compaction_text_block_suppressed",
                    full_text_length=len(full_text),
                    full_text_preview=full_text[:200],
                )
                return {
                    "thought": "内部上下文压缩结果已拦截",
                    "action": {
                        "type": "INTERNAL_COMPACTION",
                        "answer": "",
                        "reason": "compact_summary_leaked_into_planner_output",
                    },
                    "raw_thinking_blocks": thinking_blocks,
                }
            sanitized, had_dsml = strip_dsml_tool_call_markup(full_text)
            if had_dsml:
                logger.warning(
                    "dsml_tool_call_markup_sanitized",
                    full_text_length=len(full_text),
                    remaining_length=len(sanitized),
                    full_text_preview=full_text[:200],
                )
            if had_dsml and not sanitized:
                sanitized = DSML_TOOL_CALL_BLOCKED_NOTICE
            action = {
                "type": "PLAIN_TEXT_REPLY",
                "answer": sanitized,
            }
            # 无工具调用 - 纯文本回复
            return {
                "thought": thinking_text or "思考回复策略",
                "action": action,
            }

        # 有工具调用
        tool_call = tool_use_blocks[0]
        return {
            "thought": thinking_text or f"准备调用工具: {tool_call.name}",
            "action": {
                "type": "TOOL_CALL",
                "tool": tool_call.name,
                "tool_call_id": tool_call.id,
                "args": tool_call.input
            }
        }

    def _parse_accumulated_blocks(
        self,
        blocks: List[Dict[str, Any]],
        stop_reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """解析流式累积的 content blocks

        Args:
            blocks: 累积的 content block 列表
            stop_reason: 上游结束帧给出的 stop_reason。None 表示上游没给
                finish_reason（流被掐断），用于区分“完整回复”与“思考残留”。

        Returns:
            标准化的规划结果

        Raises:
            EmptyCompletionError: 只有 thinking、没有正文/工具调用，且上游未给出
                结束原因——这是思考生成到一半被掐流的形态，必须交给上层换候选
                重放，绝不能把内心独白当答案上屏。
        """
        # 分离不同类型的 blocks
        # ✅ 同时检测 thinking 和 redacted_thinking（DeepSeek 返回 redacted_thinking）
        thinking_blocks = [b for b in blocks if b.get("type") in ("thinking", "redacted_thinking")]
        tool_use_blocks = [b for b in blocks if b.get("type") == "tool_use"]
        text_blocks = [b for b in blocks if b.get("type") == "text"]

        # ✅ 调试日志：打印所有 blocks 的类型和内容摘要
        logger.debug(
            "parse_accumulated_blocks_debug",
            total_blocks=len(blocks),
            thinking_count=len(thinking_blocks),
            tool_use_count=len(tool_use_blocks),
            text_count=len(text_blocks),
            blocks_types=[b.get("type") for b in blocks],
            text_blocks_preview=[{"type": b.get("type"), "text_length": len(b.get("text", "")), "text_preview": b.get("text", "")[:100]} for b in text_blocks[:3]]
        )

        # ✅ 提取 thinking 内容
        thinking_text = ""
        if thinking_blocks:
            # ⚠️ DeepSeek 返回的是 redacted_thinking，需要特殊处理
            # 提取 thinking 内容（redacted_thinking 的 data 字段是签名）
            thinking_text_parts = []
            for b in thinking_blocks:
                if b.get("type") == "thinking":
                    thinking_text_parts.append(b.get("thinking", ""))
                elif b.get("type") == "redacted_thinking":
                    # redacted_thinking 的 data 字段是签名（不包含实际内容）
                    # DeepSeek 官方文档：redacted_thinking Not Supported（只返回不接受）
                    # 我们记录日志，但不提取内容
                    logger.debug(
                        "redacted_thinking_found",
                        signature=b.get("data", "")[:50]  # 只记录前50个字符
                    )
            thinking_text = " ".join(thinking_text_parts)

        # ✅ 提取对话文本
        full_text = " ".join([
            b.get("text", "") for b in text_blocks
        ])

        # ⚠️ 特殊处理：如果没有 text blocks，使用 thinking blocks 的内容
        # DeepSeek 在 thinking mode 下可能只返回 thinking blocks
        if not full_text and thinking_blocks:
            if not tool_use_blocks and stop_reason is None:
                # 只有 thinking、没有正文和工具调用，且上游没给结束原因：
                # 思考写完后正文一个字都没出就被掐流（2026-12-10 广东运维月报
                # iter2 实测 stop_reason=None / usage 为空）。此处的 thinking
                # 是半成品内心独白，当正文回复会把英文思考过程直接上屏。
                # 抛空完成交给上层换候选重放，不在这里造兜底答案。
                logger.warning(
                    "thinking_only_stream_truncated",
                    thinking_count=len(thinking_blocks),
                    thinking_preview=[b.get("thinking", "")[:200] for b in thinking_blocks[:2]],
                )
                from app.services.chat_completions_adapter import EmptyCompletionError

                raise EmptyCompletionError(
                    "planner stream ended with thinking-only content and no stop_reason"
                )
            logger.warning(
                "no_text_blocks_using_thinking",
                thinking_count=len(thinking_blocks),
                thinking_preview=[b.get("thinking", "")[:200] for b in thinking_blocks[:2]]
            )
            # 使用最后一个 thinking block 的内容（通常是最终答案）
            full_text = thinking_blocks[-1].get("thinking", "")

        if not tool_use_blocks:
            sanitized, had_dsml = strip_dsml_tool_call_markup(full_text)
            if had_dsml:
                logger.warning(
                    "dsml_tool_call_markup_sanitized",
                    full_text_length=len(full_text),
                    remaining_length=len(sanitized),
                    full_text_preview=full_text[:200],
                )
            if had_dsml and not sanitized:
                sanitized = DSML_TOOL_CALL_BLOCKED_NOTICE
            action = {
                "type": "PLAIN_TEXT_REPLY",
                "answer": sanitized,
            }
            # 纯文本回复
            logger.info(
                "parse_accumulated_blocks_plain_text",
                full_text_length=len(full_text),
                full_text_preview=full_text[:200],
                thinking_text_length=len(thinking_text),
                thinking_text_preview=thinking_text[:200] if thinking_text else ""
            )
            return {
                "thought": thinking_text or "思考回复策略",
                "action": action,
                # ✅ 保留原始 thinking blocks
                "raw_thinking_blocks": thinking_blocks,
            }

        # 有工具调用
        logger.info(
            "parse_accumulated_blocks_tool_call",
            tool_count=len(tool_use_blocks),
            tool_names=[b.get("name") for b in tool_use_blocks],
            has_text=bool(text_blocks),
            text_length=len(full_text),
            text_preview=full_text[:200] if full_text else "",
            thinking_length=len(thinking_text)
        )
        # V4: 包含所有 tool_use blocks 信息（支持流式多工具执行）
        tool_call = tool_use_blocks[0]
        result = {
            "thought": thinking_text or f"准备调用工具: {tool_call['name']}",
            "action": {
                "type": "TOOL_CALL",
                "tool": tool_call["name"],
                "tool_call_id": tool_call["id"],
                "args": tool_call["input"]
            },
            "all_tool_calls": [
                {
                    "type": "TOOL_CALL",
                    "tool": block["name"],
                    "tool_call_id": block["id"],
                    "args": block["input"]
                }
                for block in tool_use_blocks
            ],
            # ✅ 保留原始 thinking blocks（DeepSeek 等兼容 API 要求回传 thinking blocks）
            "raw_thinking_blocks": thinking_blocks,
        }

        # 当有多个工具调用时，action 使用 TOOL_CALLS 类型
        if len(tool_use_blocks) > 1:
            result["action"] = {
                "type": "TOOL_CALLS",
                "tools": result["all_tool_calls"]
            }

        return result

    async def stream_user_answer(self, prompt: str) -> AsyncGenerator[str, None]:
        """流式生成用户答案

        用于根据已有上下文流式生成面向用户的回答。
        优先使用 Anthropic 流式 API，如果不可用则降级到 SSE。

        Args:
            prompt: 生成答案的提示词

        Yields:
            str: 生成的文本片段
        """
        messages = [{"role": "user", "content": prompt}]

        logger.info("stream_user_answer_start", prompt_length=len(prompt))
        chunk_count = 0
        total_length = 0

        # 优先使用 Anthropic 流式 API
        if self.llm_service.anthropic_client:
            try:
                async for event in self.llm_service.chat_anthropic_streaming(
                    messages=messages,
                    temperature=0.7,
                    system="你是一个专业的数据分析助手，请用清晰、准确的语言回答用户的问题。"
                ):
                    if event["type"] == "content_block_delta":
                        delta = event["data"].get("delta")
                        if delta and delta.type == "text_delta":
                            piece = delta.text
                            if piece:
                                chunk_count += 1
                                total_length += len(piece)
                                yield piece

                logger.info("stream_user_answer_complete_anthropic", chunks=chunk_count, length=total_length)
                return

            except Exception as e:
                logger.error("stream_user_answer_anthropic_failed", error=str(e))
                # 降级到 SSE 方式

        # 降级: 使用 SSE 流式 API
        import httpx

        url, headers = self.llm_service._get_request_config()
        payload = {
            "model": self.llm_service.model,
            "messages": messages,
            "temperature": 0.7,
            "stream": True,
        }
        try:
            async with httpx.AsyncClient(timeout=600.0) as client:
                async with client.stream("POST", url, headers=headers, json=payload) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line:
                            continue
                        if line.startswith("data: "):
                            data_str = line[len("data: "):].strip()
                            if data_str == "[DONE]":
                                break
                            try:
                                chunk = json.loads(data_str)
                            except Exception:
                                continue
                            choices = chunk.get("choices")
                            if not isinstance(choices, list) or not choices:
                                continue
                            first_choice = choices[0]
                            if not isinstance(first_choice, dict):
                                continue
                            delta = first_choice.get("delta") or first_choice.get("message") or {}
                            piece = delta.get("content") or ""
                            if piece:
                                chunk_count += 1
                                total_length += len(piece)
                                yield piece

            logger.info("stream_user_answer_complete_sse", chunks=chunk_count, length=total_length)

        except Exception as e:
            logger.error("stream_user_answer_sse_failed", error=str(e))
            yield f"\n\n[生成失败: {str(e)}]"

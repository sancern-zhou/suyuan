"""
上下文压缩器 - 使用 LLM 智能压缩对话历史

保留消息类型结构，让前端可以像处理实时对话一样处理历史对话。
"""

from typing import List, Dict, Any
import json
import re
import structlog
from app.services.model_trajectory import trajectory_source
from app.utils.token_budget import token_budget_manager
from config.settings import settings

logger = structlog.get_logger()

COMPACT_MEMORY_MARKER = "<compact_memory_context>"


def is_compact_memory_message(message: Any) -> bool:
    """True when a message is internal compaction state, not a user turn."""
    if not isinstance(message, dict):
        return False
    if message.get("type") == "compact_memory":
        return True
    metadata = message.get("metadata")
    if isinstance(metadata, dict) and metadata.get("compact_memory"):
        return True
    content = message.get("content", "")
    return isinstance(content, str) and content.lstrip().startswith(COMPACT_MEMORY_MARKER)


_MEMORY_BLOCK_PATTERN = re.compile(r"<memory>\s*(.*?)\s*</memory>", re.IGNORECASE | re.DOTALL)


def extract_memory_block(text: str) -> str:
    """Return the model's memory body from the required <memory> envelope."""
    match = _MEMORY_BLOCK_PATTERN.search(str(text or ""))
    return match.group(1).strip() if match else ""


class ContextCompressor:
    """上下文压缩器（使用 LLM）"""

    COMPACT_MEMORY_PREFIX = (
        "<compact_memory_context>\n"
        "This is an internal runtime summary from earlier turns, not a user message or a new task.\n"
        "Use it only as context for continuing the original task. Do not quote, repeat, or present this summary to the user.\n"
        "The session history and persisted files remain authoritative; re-read data or files when exact details matter.\n"
        "</compact_memory_context>\n"
        "Runtime memory summary from earlier turns.\n\n"
    )
    ANCHOR_LABEL = "[压缩保留的原始任务锚点]"
    ANCHOR_PREFIX = ANCHOR_LABEL + "\n"

    COMPACT_MEMORY_PROMPT = """Compress the older history into compact working memory for continuing the original task.
Do not call tools or invent facts. The result must be clearly shorter than the source history.

Original task:
{original_task}

Keep only non-empty sections:
- Goal
- Constraints
- Files and artifacts (prefer exact file_path / report_file_path values)
- Evidence and results (numeric results, URLs, grounded facts)
- Open issues
- Next useful actions

Rules:
- Merge any prior memory with the newer history below into one refreshed memory.
- Keep concrete paths, numbers and grounded facts; mark details that must be re-read.
- Omit empty sections; no analysis, planning or meta commentary.

{prior_memory_block}
Older history to compress:
{history_text}

Return exactly one <memory>...</memory> block, with no text before or after it.
The full session history and persisted files remain authoritative.
"""

    # 工具输出截断配置
    MAX_OBSERVATION_CHARS = 3000  # observation 最大字符数
    MAX_TOOL_RESULT_CHARS = 5000  # tool_result 最大字符数
    WORKFLOW_RESULT_DIGEST_CHARS = 8000  # 工作流结果保真摘要上限

    # 保护段配置
    PROTECTED_TURNS = 2  # 保留最近 N 轮对话不压缩

    # 渐进式压缩配置
    LIGHT_COMPRESS_THRESHOLD = 10  # 轻量压缩阈值（消息数）
    FULL_COMPRESS_THRESHOLD = 30   # 全量压缩阈值（消息数）

    # ✅ 阶段七：Snip Compact 配置（轻量裁剪，零 token 消耗）
    SNIP_HEAD_COUNT = 2  # 头部保留消息数（系统提示 + 初始上下文）
    SNIP_TAIL_TURNS = 4  # 尾部保留轮数（最近 N 轮对话）
    COMPACT_RECENT_GROUPS = 4
    MAX_RENDERED_HISTORY_CHARS = 64_000
    COMPACT_SUMMARY_MAX_TOKENS = 8192
    COMPACT_SUMMARY_RETRY_MAX_TOKENS = 16384

    def __init__(self, llm_client):
        """
        初始化压缩器

        Args:
            llm_client: LLM 客户端（用于压缩调用）
        """
        self.llm_client = llm_client

    def _message_kind(self, msg: Dict[str, Any]) -> str:
        """Return a stable message kind for both app turns and raw LLM messages."""
        msg_type = msg.get("type")
        if msg_type:
            return msg_type

        content = msg.get("content")
        if isinstance(content, list):
            block_types = {
                block.get("type")
                for block in content
                if isinstance(block, dict)
            }
            if "tool_result" in block_types:
                return "tool_result"
            if "tool_use" in block_types:
                return "tool_use"

        role = msg.get("role")
        if role == "user":
            return "user"
        if role == "assistant":
            return "assistant"
        return ""

    def _content_to_text(self, content: Any, max_chars: int = 4000) -> str:
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            parts = []
            for block in content:
                if not isinstance(block, dict):
                    parts.append(str(block))
                    continue
                block_type = block.get("type")
                if block_type == "text":
                    parts.append(str(block.get("text", "")))
                elif block_type == "tool_use":
                    parts.append(
                        f"[tool_use name={block.get('name', '')} id={block.get('id', '')} input={block.get('input', {})}]"
                    )
                elif block_type == "tool_result":
                    parts.append(
                        f"[tool_result id={block.get('tool_use_id', '')} content={block.get('content', '')}]"
                    )
                elif block_type == "image_url":
                    parts.append("[image_url]")
                elif block_type == "thinking":
                    parts.append("[thinking]")
                else:
                    parts.append(str(block))
            text = " ".join(part for part in parts if part)
        else:
            try:
                text = json.dumps(content, ensure_ascii=False, default=str)
            except Exception:
                text = str(content)

        text = " ".join(text.split())
        if self._is_workflow_result_text(text):
            return self._workflow_result_digest(text)
        if len(text) <= max_chars:
            return text
        return text[: max_chars - 16].rstrip() + "...[truncated]"

    @staticmethod
    def _is_workflow_result_text(text: str) -> bool:
        return '"full_results"' in text or '"result_envelope"' in text

    def _workflow_result_digest(self, text: str) -> str:
        """工作流工具结果的保真摘要：保留 findings 数值与 full_results 指针。

        上下文压缩把工具结果泛化成摘要时，报告取数所需的数值会丢失，
        迫使父 Agent 分页重读同一批文件。工作流结果改为按节点渲染
        envelope 关键字段（findings/data_gaps/文件句柄/落盘指针），
        数值原文进压缩记忆，"数字在哪个文件"永不丢。
        """
        try:
            payload = json.loads(text)
        except (json.JSONDecodeError, TypeError, ValueError):
            return text[: self.MAX_TOOL_RESULT_CHARS] + "...[truncated]"
        if not isinstance(payload, dict):
            return text[: self.MAX_TOOL_RESULT_CHARS] + "...[truncated]"
        result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        nodes = data.get("node_results") if isinstance(data.get("node_results"), dict) else {}
        lines = [
            f"workflow_result workflow_id={data.get('workflow_id')} status={data.get('status')}"
        ]
        full_results = data.get("full_results")
        if isinstance(full_results, dict) and full_results.get("path"):
            lines.append(f"full_results_path={full_results['path']}")
        for task_id, view in nodes.items():
            if not isinstance(view, dict):
                continue
            envelope = (
                view.get("result_envelope")
                if isinstance(view.get("result_envelope"), dict)
                else {}
            )
            structured = (
                view.get("data", {}).get("structured_result")
                if isinstance(view.get("data"), dict)
                and isinstance(view.get("data", {}).get("structured_result"), dict)
                else {}
            )
            findings = envelope.get("findings") or structured.get("findings") or []
            outputs = envelope.get("outputs") if isinstance(envelope.get("outputs"), dict) else {}
            data_gaps = outputs.get("data_gaps") or envelope.get("data_gaps") or structured.get("data_gaps") or []
            file_paths = (
                view.get("file_paths")
                or (view.get("data", {}) or {}).get("file_paths")
                or []
            )
            lines.append(
                f"[{task_id}] mode={view.get('target_mode')} status={view.get('status')}"
                f" summary={str(envelope.get('summary') or view.get('result') or '')[:400]}"
            )
            if findings:
                lines.append(
                    f"[{task_id}] findings="
                    + json.dumps(findings, ensure_ascii=False, default=str)[:2000]
                )
            if data_gaps:
                lines.append(
                    f"[{task_id}] data_gaps="
                    + json.dumps(data_gaps, ensure_ascii=False, default=str)[:500]
                )
            if file_paths:
                lines.append(
                    f"[{task_id}] file_paths="
                    + json.dumps(file_paths[:10], ensure_ascii=False, default=str)
                )
        digest = "\n".join(lines)
        if len(digest) > self.WORKFLOW_RESULT_DIGEST_CHARS:
            digest = digest[: self.WORKFLOW_RESULT_DIGEST_CHARS - 20] + "\n...[digest truncated]"
        return digest

    def _normalize_anchor_text(self, text: str) -> str:
        normalized = str(text or "").strip()
        while normalized.startswith(self.ANCHOR_LABEL):
            normalized = normalized[len(self.ANCHOR_LABEL):].lstrip()
        return normalized.strip()

    def _anchor_text_from_message(self, msg: Dict[str, Any]) -> str:
        if self._message_kind(msg) != "user":
            return ""
        if self._is_compact_memory_message(msg):
            return ""

        text = self._content_to_text(msg.get("content", ""), max_chars=4000).strip()
        if not text or text.startswith("[系统提示]"):
            return ""

        anchor_text = self._normalize_anchor_text(text)
        if not anchor_text or anchor_text.startswith("[系统提示]"):
            return ""

        return anchor_text[:4000]

    def _anchor_message(self, anchor_text: str) -> Dict[str, Any]:
        return {
            "type": "user",
            "role": "user",
            "content": f"{self.ANCHOR_PREFIX}{anchor_text[:4000]}",
        }

    def _is_existing_anchor_message(self, msg: Dict[str, Any]) -> bool:
        if self._message_kind(msg) != "user":
            return False
        text = self._content_to_text(msg.get("content", ""), max_chars=4000).strip()
        return text.startswith(self.ANCHOR_LABEL)

    def _normalize_existing_anchor_messages(
        self,
        messages: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        normalized_messages = []
        for msg in messages:
            if self._is_existing_anchor_message(msg):
                anchor_text = self._anchor_text_from_message(msg)
                if anchor_text:
                    msg_copy = dict(msg)
                    msg_copy.update(self._anchor_message(anchor_text))
                    normalized_messages.append(msg_copy)
                    continue
            normalized_messages.append(msg)
        return normalized_messages

    def _drop_existing_anchor_messages(
        self,
        messages: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        return [
            msg
            for msg in messages
            if not self._is_existing_anchor_message(msg)
        ]

    def _extract_user_anchor(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Preserve the original user request across repeated compactions."""
        for msg in messages:
            if not self._is_existing_anchor_message(msg):
                continue
            anchor_text = self._anchor_text_from_message(msg)
            if anchor_text:
                return [self._anchor_message(anchor_text)]

        for msg in messages:
            anchor_text = self._anchor_text_from_message(msg)
            if anchor_text:
                return [self._anchor_message(anchor_text)]

        return []

    def _is_compact_memory_message(self, msg: Dict[str, Any]) -> bool:
        return is_compact_memory_message(msg)

    def _split_existing_compact_memory(
        self,
        messages: List[Dict[str, Any]],
    ) -> tuple[str, List[Dict[str, Any]]]:
        summaries = []
        remaining = []
        for msg in messages:
            if self._is_compact_memory_message(msg):
                content = str(msg.get("content", ""))
                summaries.append(content.replace(self.COMPACT_MEMORY_PREFIX, "", 1).strip())
                continue
            remaining.append(msg)
        return "\n\n".join(summary for summary in summaries if summary).strip(), remaining

    def _turn_groups(self, messages: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
        groups: List[List[Dict[str, Any]]] = []
        current: List[Dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "")
            if role == "assistant" and current:
                groups.append(current)
                current = [msg]
                continue
            current.append(msg)
        if current:
            groups.append(current)
        return groups

    def _split_recent_groups(
        self,
        messages: List[Dict[str, Any]],
        history_target_tokens: int | None = None,
    ) -> tuple[List[List[Dict[str, Any]]], List[List[Dict[str, Any]]]]:
        groups = self._turn_groups(messages)
        if not groups:
            return [], []

        if history_target_tokens is None:
            recent_groups = groups[-self.COMPACT_RECENT_GROUPS:]
        else:
            # Count the same serialized representation used by context budgeting;
            # rendered character length is not a reliable token proxy (especially CJK).
            recent_groups = []
            used_tokens = 0
            target_tokens = max(0, int(history_target_tokens))
            for group in reversed(groups):
                group_text = json.dumps(group, ensure_ascii=False, default=str)
                group_tokens = max(1, token_budget_manager.count_tokens(group_text))
                if recent_groups and used_tokens + group_tokens > target_tokens:
                    break
                recent_groups.insert(0, group)
                used_tokens += group_tokens
        # 至少保留一组给摘要（否则没有可压缩内容，压缩空转）。
        if len(recent_groups) >= len(groups):
            recent_groups = recent_groups[1:]
        compacted_count = max(0, len(groups) - len(recent_groups))
        return groups[:compacted_count], recent_groups

    def _render_history_text(self, groups: List[List[Dict[str, Any]]]) -> str:
        parts = []
        used = 0
        max_chars_per_message = 3000
        for index, group in enumerate(groups, start=1):
            lines = [f"[Turn group {index}]"]
            for msg in group:
                role = msg.get("role", "unknown")
                kind = self._message_kind(msg)
                content = self._content_to_text(msg.get("content", ""), max_chars=max_chars_per_message)
                lines.append(f"{role}/{kind}: {content}")
            rendered = "\n".join(lines)
            if parts and used + len(rendered) > self.MAX_RENDERED_HISTORY_CHARS:
                remaining = self.MAX_RENDERED_HISTORY_CHARS - used
                if remaining > 80:
                    parts.append(rendered[: remaining - 40].rstrip() + "\n...[history truncated]")
                break
            parts.append(rendered)
            used += len(rendered)
        return "\n\n".join(parts).strip()

    def _create_compact_memory_message(
        self,
        summary_text: str,
        original_count: int,
        compacted_group_count: int,
        kept_group_count: int,
        existing_memory_text: str = "",
    ) -> Dict[str, Any]:
        from datetime import datetime

        return {
            "type": "compact_memory",
            "role": "user",
            "content": self.COMPACT_MEMORY_PREFIX + summary_text.strip(),
            "metadata": {
                "compact_memory": True,
                "compression_type": "harness_summary",
                "source": "agent_runtime",
                "ui_visibility": "hidden",
                "transcript_visibility": "hidden",
                "provider_visibility": "visible",
                "original_count": original_count,
                "compacted_group_count": compacted_group_count,
                "kept_group_count": kept_group_count,
                "had_existing_memory": bool(existing_memory_text),
                "compressed_at": datetime.now().isoformat(),
            },
        }

    def _flatten_groups(self, groups: List[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        flattened = []
        for group in groups:
            flattened.extend(dict(msg) for msg in group)
        return flattened

    def _fallback_compact(
        self,
        messages: List[Dict[str, Any]],
        anchor_messages: List[Dict[str, Any]],
        original_count: int,
        error: Exception,
    ) -> List[Dict[str, Any]]:
        prior_memory = [dict(msg) for msg in messages if self._is_compact_memory_message(msg)]
        new_messages = [msg for msg in messages if not self._is_compact_memory_message(msg)]
        compacted_groups, recent_groups = self._split_recent_groups(new_messages)
        recent_messages = self._drop_existing_anchor_messages(
            self._flatten_groups(recent_groups)
        )
        boundary_msg = self._create_compaction_boundary(
            original_count=original_count,
            compressed_count=len(prior_memory) + len(anchor_messages) + 1 + len(recent_messages),
            compression_type="fallback",
        )
        boundary_msg["content"] = (
            f"[系统提示] 上下文压缩失败，已保留原始任务锚点和最近消息。错误: {str(error)[:200]}"
        )
        return [boundary_msg] + prior_memory + anchor_messages + recent_messages

    @trajectory_source('compact')
    async def _harness_compact(
        self,
        messages_to_compress: List[Dict[str, Any]],
        protected_messages: List[Dict[str, Any]],
        anchor_messages: List[Dict[str, Any]],
        original_count: int,
        history_target_tokens: int | None = None,
    ) -> List[Dict[str, Any]]:
        existing_memory_text, eligible_messages = self._split_existing_compact_memory(messages_to_compress)
        eligible_messages = self._drop_existing_anchor_messages(eligible_messages)
        compacted_groups, recent_groups = self._split_recent_groups(eligible_messages, history_target_tokens)

        if not compacted_groups:
            logger.info("[ContextCompressor] 没有可摘要的旧轮次，使用确定性裁剪")
            return self._fallback_compact(
                messages_to_compress + protected_messages,
                anchor_messages,
                original_count,
                RuntimeError("no older turn groups to summarize"),
            )

        history_text = self._render_history_text(compacted_groups)
        original_task = self._content_to_text(anchor_messages[0].get("content", ""), max_chars=4000) if anchor_messages else ""
        prior_memory_block = ""
        if existing_memory_text:
            prior_memory_block = (
                "Previously compressed memory to preserve and refine:\n"
                f"{self._content_to_text(existing_memory_text, max_chars=12000)}\n\n"
            )

        prompt = self.COMPACT_MEMORY_PROMPT.format(
            original_task=original_task,
            prior_memory_block=prior_memory_block,
            history_text=history_text,
        )
        max_tokens = int(getattr(settings, "llm_compact_summary_max_tokens", self.COMPACT_SUMMARY_MAX_TOKENS) or self.COMPACT_SUMMARY_MAX_TOKENS)
        retry_max_tokens = int(getattr(settings, "llm_compact_summary_retry_max_tokens", self.COMPACT_SUMMARY_RETRY_MAX_TOKENS) or self.COMPACT_SUMMARY_RETRY_MAX_TOKENS)
        # chat_anthropic normalizes both native Messages and Chat Completions
        # providers to the same structured response contract.
        api_mode = getattr(self.llm_client, "api_mode", "chat_completions")
        protocol = "anthropic" if api_mode != "chat_completions" else "chat_completions_adapter"
        summary_text = ""
        response_metadata = {}
        retry_instruction = ""
        from app.services.context_trajectory import current_context_step

        step = current_context_step()
        attempts = (max_tokens, retry_max_tokens)
        for attempt, token_limit in enumerate(attempts, start=1):
            chat_params = {
                "messages": [{"role": "user", "content": prompt + retry_instruction}],
                "max_tokens": token_limit,
                "temperature": 0.3,
                "thinking": False,
                # The service clamps output to the selected model's output limit.
                "enforce_context_budget": True,
            }
            try:
                raw = await self.llm_client.chat_anthropic(**chat_params)
            except Exception as exc:
                response_metadata = {
                    "failure_kind": "transport_or_provider_error",
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:200],
                }
                outcome = "interrupted"
                raw_text = ""
            else:
                blocks = raw.get("content") or [] if isinstance(raw, dict) else getattr(raw, "content", []) or []
                text_parts = []
                for block in blocks:
                    if hasattr(block, "text"):
                        text_parts.append(block.text)
                    elif isinstance(block, dict) and block.get("type") == "text":
                        text_parts.append(block.get("text", ""))
                raw_text = "".join(text_parts).strip()
                stop_reason = raw.get("stop_reason") if isinstance(raw, dict) else getattr(raw, "stop_reason", None)
                response_metadata = {
                    "model": raw.get("model") if isinstance(raw, dict) else getattr(raw, "model", None),
                    "usage": raw.get("usage") if isinstance(raw, dict) else getattr(raw, "usage", None),
                    "stop_reason": stop_reason,
                }
                normalized_stop = str(stop_reason or "").lower()
                summary_text = extract_memory_block(raw_text)
                if summary_text:
                    # 已拿到完整 <memory> 信封即视为有效，即便 stop_reason 是
                    # max_tokens（模型在信封之后又写了多余内容被截断）。
                    outcome = "complete"
                elif normalized_stop in {"max_tokens", "max_output_tokens", "length", "token_limit"}:
                    outcome = "truncated"
                elif not normalized_stop:
                    outcome = "interrupted"
                else:
                    outcome = "invalid_format"
            if step is not None:
                step.record("compaction_summary_attempt", attempt=attempt, outcome=outcome, max_tokens=token_limit)
            logger.info(
                "context_compaction_summary_attempt",
                attempt=attempt,
                max_tokens=token_limit,
                protocol=protocol,
                outcome=outcome,
                valid_memory_block=bool(summary_text),
                response_metadata=response_metadata,
            )
            if outcome == "complete":
                break
            summary_text = ""
            if attempt < len(attempts):
                # Retry once, with a larger bounded output allowance and an explicit
                # compact instruction. Even format/stream failures are not mistaken
                # for a successful but complete answer.
                retry_instruction = (
                    "\n\nRetry: produce a short valid <memory>...</memory> block only."
                    if outcome != "truncated"
                    else "\n\nContinue with a concise valid <memory>...</memory> block only; "
                    "prioritize task, facts, paths, and open issues."
                )
        if not summary_text:
            failure_kind = response_metadata.get("failure_kind", outcome)
            raise ValueError(
                "context compaction summary call missing <memory> block "
                f"after bounded retry ({failure_kind})"
            )
        source_tokens = token_budget_manager.count_tokens(history_text)
        summary_tokens = token_budget_manager.count_tokens(summary_text)
        if summary_tokens >= source_tokens:
            logger.warning(
                "context_compaction_summary_not_smaller",
                source_tokens=source_tokens,
                summary_tokens=summary_tokens,
                compacted_group_count=len(compacted_groups),
            )
            raise ValueError(
                "context compaction summary did not reduce source token count "
                f"({summary_tokens} >= {source_tokens})"
            )

        compact_memory = self._create_compact_memory_message(
            summary_text=summary_text,
            original_count=original_count,
            compacted_group_count=len(compacted_groups),
            kept_group_count=len(recent_groups) + (1 if protected_messages else 0),
            existing_memory_text=existing_memory_text,
        )

        recent_messages = self._drop_existing_anchor_messages(
            self._flatten_groups(recent_groups)
        )
        protected_messages = self._drop_existing_anchor_messages(protected_messages)
        final_messages = [compact_memory] + anchor_messages + recent_messages + protected_messages

        logger.info(
            "[ContextCompressor] Harness Compact 完成",
            original_count=original_count,
            compressed_count=len(final_messages),
            compacted_group_count=len(compacted_groups),
            recent_group_count=len(recent_groups),
            protected_count=len(protected_messages),
            summary_length=len(summary_text),
        )
        return final_messages

    async def compress(
        self,
        messages: List[Dict[str, Any]],
        force: bool = False,
        force_reason: str = "",
        history_target_tokens: int | None = None,
    ) -> List[Dict[str, Any]]:
        """
        使用渐进式策略压缩对话历史

        压缩流程（阶段四：渐进式压缩）：
        1. 工具输出预截断（阶段一）
        2. 保护段分离（阶段二）
        3. 根据消息数量选择压缩策略：
           - < LIGHT_COMPRESS_THRESHOLD: 不压缩
           - < FULL_COMPRESS_THRESHOLD: 轻量压缩（仅工具输出截断）
           - >= FULL_COMPRESS_THRESHOLD: 全量 LLM 压缩
        4. 添加压缩边界标记（阶段三）

        Args:
            messages: 需要压缩的消息列表
            force: 外层已判定上下文超阈值时强制压缩，避免被消息数阈值短路
            force_reason: 强制压缩原因，用于日志排查

        Returns:
            压缩后的消息列表
        """
        if not messages:
            return []

        # 记录压缩前的状态
        original_count = len(messages)
        original_chars = sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)
        logger.info(
            f"[ContextCompressor] 开始压缩，原始消息数: {original_count}，原始字符数: {original_chars}，"
            f"force={force}，force_reason={force_reason or 'none'}"
        )

        # 阶段一：工具输出预截断（在 LLM 压缩前，先截断过长的工具输出）
        messages = self._truncate_tool_outputs(messages)
        messages = self._normalize_existing_anchor_messages(messages)

        anchor_messages = self._extract_user_anchor(messages)

        # 阶段二：保护段机制（保留最近 N 轮对话不压缩）
        protected_messages, messages_to_compress = self._split_protected_and_compressible(messages)

        if protected_messages:
            logger.info(f"[ContextCompressor] 保护段: 保留最近 {len(protected_messages)} 条消息不压缩")

        # 阶段四：渐进式压缩策略
        compressible_count = len(messages_to_compress)

        if compressible_count == 0:
            logger.info("[ContextCompressor] 所有消息均在保护段内，跳过 LLM 压缩")
            return protected_messages

        # 策略1：消息太少，不压缩。外层已判定超限时不能被该条件短路。
        if compressible_count <= self.LIGHT_COMPRESS_THRESHOLD and not force:
            logger.info(f"[ContextCompressor] 消息数 {compressible_count} <= {self.LIGHT_COMPRESS_THRESHOLD}，跳过压缩")
            return messages_to_compress + protected_messages

        # 策略2：中等数量，使用 Snip Compact 轻量裁剪（阶段七）
        if compressible_count <= self.FULL_COMPRESS_THRESHOLD and not force:
            logger.info(f"[ContextCompressor] 消息数 {compressible_count} <= {self.FULL_COMPRESS_THRESHOLD}，使用 Snip Compact 轻量裁剪")
            # 使用 Snip Compact 裁剪可压缩部分
            snipped_messages = self._snip_compact(messages_to_compress)
            return snipped_messages + protected_messages

        # 策略3：大量消息，使用 LLM 全量压缩
        if force:
            logger.info(
                f"[ContextCompressor] 强制压缩：消息数 {compressible_count}，原因={force_reason or 'context_over_threshold'}，"
                "进入全量 LLM 压缩"
            )
        else:
            logger.info(f"[ContextCompressor] 消息数 {compressible_count} > {self.FULL_COMPRESS_THRESHOLD}，全量 LLM 压缩")

        # 预截断：LLM 无法处理超大输入，限制发送的消息量
        MAX_COMPRESS_CHARS = 300_000
        messages_to_compress = self._pre_truncate_for_compression(messages_to_compress, MAX_COMPRESS_CHARS)
        if len(messages_to_compress) < compressible_count:
            logger.warning(
                f"[ContextCompressor] 预截断: {compressible_count} → {len(messages_to_compress)} 条消息 "
                f"(原始内容过大，仅压缩最近部分)"
            )

        # 如果可压缩的消息太少，直接返回
        if len(messages_to_compress) <= 2 and not force:
            logger.info("[ContextCompressor] 可压缩消息太少，跳过 LLM 压缩")
            return messages_to_compress + protected_messages

        try:
            return await self._harness_compact(
                messages_to_compress=messages_to_compress,
                protected_messages=protected_messages,
                anchor_messages=anchor_messages,
                original_count=original_count,
                history_target_tokens=history_target_tokens,
            )

        except Exception as e:
            import traceback
            logger.error(
                f"[ContextCompressor] 压缩失败: {e}",
                exc_info=True
            )
            logger.error(
                f"[ContextCompressor] 压缩失败详情: error_type={type(e).__name__}, "
                f"llm_client_type={type(self.llm_client).__name__ if self.llm_client else None}"
            )
            logger.debug(f"[ContextCompressor] 压缩失败堆栈:\n{traceback.format_exc()}")
            logger.warning("[ContextCompressor] 使用 Harness 降级策略，保留任务锚点和最近消息")
            return self._fallback_compact(messages, anchor_messages, original_count, e)

    async def compress_messages(
        self,
        messages: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Compatibility wrapper used by reactive context-overflow recovery."""
        return await self.compress(
            messages,
            force=True,
            force_reason="provider_context_overflow",
        )

    def _create_compaction_boundary(
        self,
        original_count: int,
        compressed_count: int,
        compression_type: str
    ) -> Dict[str, Any]:
        """
        阶段三：创建压缩边界标记消息

        Args:
            original_count: 原始消息数
            compressed_count: 压缩后消息数
            compression_type: 压缩类型（light/full）

        Returns:
            边界标记消息
        """
        from datetime import datetime

        return {
            "type": "system",
            "role": "user",
            "subtype": "compact_boundary",
            "content": f"[系统提示] 上下文已压缩：原始 {original_count} 条消息 → 压缩后 {compressed_count} 条消息。",
            "metadata": {
                "compact_boundary": True,
                "compression_type": compression_type,
                "original_count": original_count,
                "compressed_count": compressed_count,
                "compression_ratio": round((1 - compressed_count / original_count) * 100, 1) if original_count > 0 else 0,
                "compressed_at": datetime.now().isoformat()
            }
        }

    def _snip_compact(
        self,
        messages: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        阶段七：Snip Compact - 轻量级裁剪（零 token 消耗）

        参考 Claude Code 的 snipCompact 策略：
        - 保留头部 N 条消息（系统提示 + 初始上下文）
        - 保留尾部最近 N 轮对话（user + assistant/final + 关联的 thought/action/observation）
        - 中间部分直接删除，不走 LLM 压缩
        - 速度快，零 token 消耗

        适用场景：
        - 消息数量中等（10-30条），不需要 LLM 全量压缩
        - 需要快速裁剪，避免 LLM 调用延迟和成本

        Args:
            messages: 完整消息列表

        Returns:
            裁剪后的消息列表（头部 + 边界标记 + 尾部）
        """
        if len(messages) <= self.SNIP_HEAD_COUNT + 4:
            # 消息太少，不需要裁剪
            return messages

        # 1. 提取头部保留消息
        head_messages = messages[:self.SNIP_HEAD_COUNT]

        # 2. 从尾部提取最近 N 轮对话
        tail_messages = []
        turns_found = 0

        for msg in reversed(messages[self.SNIP_HEAD_COUNT:]):
            msg_type = self._message_kind(msg)

            # 保留 user、final、assistant 类型的消息
            if msg_type in ('user', 'final', 'assistant'):
                tail_messages.insert(0, msg)
                if msg_type == 'user':
                    turns_found += 1
            elif msg_type in ('thought', 'action', 'tool_use', 'observation', 'tool_result'):
                # 如果已经在保护范围内，也保留这些关联消息
                if turns_found > 0:
                    tail_messages.insert(0, msg)
                else:
                    # 尾部第一个非 user/assistant 消息，且还没有轮次计数，跳过
                    continue
            else:
                # 其他类型消息，如果已有轮次计数则保留
                if turns_found > 0:
                    tail_messages.insert(0, msg)
                else:
                    continue

            if turns_found >= self.SNIP_TAIL_TURNS:
                break

        # 3. 计算被裁剪的消息数
        snipped_count = len(messages) - len(head_messages) - len(tail_messages)

        if snipped_count <= 0:
            # 没有需要裁剪的消息
            return messages

        # 4. 创建边界标记
        boundary_msg = self._create_compaction_boundary(
            original_count=len(messages),
            compressed_count=len(head_messages) + len(tail_messages),
            compression_type="snip"
        )

        # 5. 组合结果：头部 + 边界标记 + 尾部
        result = head_messages + [boundary_msg] + tail_messages

        logger.info(
            f"[ContextCompressor] Snip Compact 裁剪完成: "
            f"{len(messages)} → {len(result)} 条消息 "
            f"(头部保留: {len(head_messages)}, 尾部保留: {len(tail_messages)}, "
            f"裁剪: {snipped_count} 条)"
        )

        return result

    def _split_protected_and_compressible(
        self,
        messages: List[Dict[str, Any]]
    ) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        阶段二：保护段机制 - 分离保护段和可压缩段

        策略：
        - 保留最近 N 轮对话（user + assistant/final）不压缩
        - 这些消息的前缀不变，prompt cache 命中率得以保持
        - 只有更早的消息被压缩

        Args:
            messages: 完整消息列表

        Returns:
            (protected_messages, compressible_messages)
        """
        if len(messages) <= 4:
            # 消息太少，全部保护
            return messages, []

        # 从尾部往前找 N 轮对话
        # 一轮 = user 消息 + assistant/final 消息
        protected = []
        turns_found = 0

        for msg in reversed(messages):
            msg_type = self._message_kind(msg)

            # 保护 user、final、assistant 类型的消息
            if msg_type in ('user', 'final', 'assistant'):
                protected.insert(0, msg)
                if msg_type == 'user':
                    turns_found += 1
            elif msg_type in ('thought', 'action', 'tool_use', 'observation', 'tool_result'):
                # 如果已经在保护范围内，也保护这些关联消息
                if turns_found > 0:
                    protected.insert(0, msg)
                else:
                    break
            else:
                break

            if turns_found >= self.PROTECTED_TURNS:
                break

        # 如果保护的消息太少（少于2条），不启用保护
        if len(protected) < 2:
            return [], messages

        # 可压缩的消息 = 总消息 - 保护消息
        compressible = messages[:len(messages) - len(protected)]

        return protected, compressible

    def _pre_truncate_for_compression(
        self,
        messages: List[Dict[str, Any]],
        max_chars: int
    ) -> List[Dict[str, Any]]:
        """
        压缩前预截断：确保发给 LLM 的内容不超过其输入上限。
        策略：保留头部 2 条（初始上下文）+ 尽可能多的尾部最近消息。
        """
        total_chars = sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)
        if total_chars <= max_chars:
            return messages

        # 头部保留前 2 条
        head = messages[:2]
        tail_candidates = messages[2:]

        # 从尾部往前累积，直到接近上限
        head_chars = sum(len(json.dumps(m, ensure_ascii=False)) for m in head)
        budget = max_chars - head_chars
        tail = []
        accumulated = 0
        for msg in reversed(tail_candidates):
            msg_chars = len(json.dumps(msg, ensure_ascii=False))
            if accumulated + msg_chars > budget:
                break
            tail.insert(0, msg)
            accumulated += msg_chars

        return head + tail

    def _truncate_tool_outputs(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        阶段一：在 LLM 压缩前，预截断过长的工具输出

        策略：
        - observation/tool_result 类型：截断到 MAX_OBSERVATION_CHARS，保留 file_path
        - action/tool_use 类型：保留工具名和关键参数
        - user/final 类型：不处理
        """
        import re

        def content_char_len(value: Any) -> int:
            if isinstance(value, str):
                return len(value)
            return len(json.dumps(value, ensure_ascii=False, default=str))

        def extract_data_ref(value: Any) -> str:
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
            match = re.search(r'(?:report_file_path|file_path)["\s:]+([^\s,}"]+)', text)
            return f"，file_path: {match.group(1)}" if match else ""

        def truncate_text(text: str, max_chars: int) -> str:
            if len(text) <= max_chars:
                return text
            truncated = text[:max_chars]
            last_period = max(truncated.rfind('。'), truncated.rfind('\n'), truncated.rfind('.'))
            if last_period > max_chars // 2:
                truncated = truncated[:last_period + 1]
            return f"{truncated}... [已截断，原始长度: {len(text)} 字符]"

        def truncate_tool_result_blocks(value: Any, max_chars: int) -> tuple[Any, bool]:
            if isinstance(value, str):
                if len(value) <= max_chars:
                    return value, False
                return truncate_text(value, max_chars), True

            if isinstance(value, list):
                changed = False
                blocks = []
                for block in value:
                    if not isinstance(block, dict):
                        blocks.append(block)
                        continue

                    block_copy = dict(block)
                    block_content = block_copy.get("content")
                    if content_char_len(block_content) > max_chars:
                        content_text = (
                            block_content
                            if isinstance(block_content, str)
                            else json.dumps(block_content, ensure_ascii=False, default=str)
                        )
                        block_copy["content"] = truncate_text(content_text, max_chars)
                        changed = True
                    blocks.append(block_copy)
                return blocks, changed

            value_text = json.dumps(value, ensure_ascii=False, default=str)
            if len(value_text) <= max_chars:
                return value, False
            return truncate_text(value_text, max_chars), True

        truncated_count = 0
        result = []

        for msg in messages:
            msg_copy = dict(msg)
            msg_type = self._message_kind(msg_copy)
            content = msg_copy.get('content', '')

            # 处理 observation/tool_result 类型
            if msg_type in ('observation', 'tool_result'):
                max_chars = self.MAX_TOOL_RESULT_CHARS if msg_type == 'tool_result' else self.MAX_OBSERVATION_CHARS
                truncated_content, changed = truncate_tool_result_blocks(content, max_chars)
                if changed:
                    if isinstance(truncated_content, str) and content_char_len(content) > max_chars:
                        truncated_content = f"{truncated_content}{extract_data_ref(content)}"
                    msg_copy['content'] = truncated_content
                    truncated_count += 1

            # 处理 action/tool_use 类型（可选：精简参数）
            elif msg_type in ('action', 'tool_use'):
                if content_char_len(content) > 1000 and isinstance(content, str):
                    # 保留工具名和前500字符参数
                    msg_copy['content'] = content[:1000] + "... [参数已精简]"
                    truncated_count += 1

            result.append(msg_copy)

        if truncated_count > 0:
            logger.info(f"[ContextCompressor] 工具输出预截断: {truncated_count} 条消息被截断")

        return result

    def estimate_compression_benefit(self, messages: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        估算压缩的潜在收益（用于决策是否值得压缩）

        Args:
            messages: 消息列表

        Returns:
            包含估算信息的字典
        """
        total_chars = sum(len(str(msg.get("content", ""))) for msg in messages)

        # 简单估算：假设可以压缩 40-60%
        estimated_compressed_chars = total_chars * 0.5

        return {
            "original_messages": len(messages),
            "original_chars": total_chars,
            "estimated_compressed_chars": int(estimated_compressed_chars),
            "estimated_compression_ratio": 50.0
        }

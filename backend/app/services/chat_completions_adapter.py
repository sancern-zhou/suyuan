"""Adapters between internal Anthropic blocks and OpenAI Chat Completions."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

import structlog

logger = structlog.get_logger(__name__)


class AttrDict(dict):
    """Dict-compatible content object with Anthropic SDK-style attributes."""

    def __getattr__(self, key: str) -> Any:
        try:
            return self[key]
        except KeyError as exc:
            raise AttributeError(key) from exc


class EmptyCompletionError(ValueError):
    """Raised when a stream completes without any usable content block.

    Upstream gateways can close an SSE stream after emitting only role/empty
    deltas (observed 2026-11-13: DeepSeek-V4.1-Flash with 23 tools truncated
    mid tool_call arguments). Treating that as success produced an empty
    answer; callers must fail over instead.
    """


class ToolCallArgumentsError(ValueError):
    """Raised when Chat Completions returns malformed tool call arguments."""

    def __init__(
        self,
        raw: Any,
        *,
        tool_name: str = "",
        tool_call_id: str = "",
        truncated: bool = False,
    ) -> None:
        self.raw = raw
        self.tool_name = tool_name
        self.tool_call_id = tool_call_id
        # 上游未发 finish_reason 就断流（网关截断）与模型自己吐出畸形 JSON
        # 需要区分：前者同负载重试必然复现，只能靠回灌错误让模型缩短参数。
        self.truncated = truncated
        # raw 可能是上万字的 DAG 参数全文；报错信息只留前段供定位，
        # 避免畸形 JSON 全文进日志与修复反馈上下文。
        super().__init__(
            "Invalid tool call arguments JSON"
            f" for tool '{tool_name or 'unknown'}': {str(raw)[:2000]}"
        )


def _compact_json(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False, separators=(",", ":"))


def _block_get(block: Any, key: str, default: Any = None) -> Any:
    if isinstance(block, dict):
        return block.get(key, default)
    return getattr(block, key, default)


def _message_text_from_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return "" if content is None else str(content)
    parts: List[str] = []
    for block in content:
        if _block_get(block, "type") == "text":
            parts.append(str(_block_get(block, "text", "")))
    return "\n".join(part for part in parts if part)


def _message_thinking_from_content(content: Any) -> str:
    if not isinstance(content, list):
        return ""
    parts: List[str] = []
    for block in content:
        if _block_get(block, "type") == "thinking":
            parts.append(str(_block_get(block, "thinking", "")))
    return "\n".join(part for part in parts if part)


def _image_url_block(block: Any) -> Optional[Dict[str, Any]]:
    if _block_get(block, "type") != "image":
        return None
    source = _block_get(block, "source", {}) or {}
    if not isinstance(source, dict):
        return None

    if source.get("type") == "url" and source.get("url"):
        return {
            "type": "image_url",
            "image_url": {"url": str(source["url"])},
        }
    if source.get("type") == "base64" and source.get("data"):
        media_type = str(source.get("media_type") or "image/png")
        return {
            "type": "image_url",
            "image_url": {
                "url": f"data:{media_type};base64,{source['data']}",
            },
        }
    logger.warning(
        "chat_image_block_dropped",
        source_type=source.get("type"),
        media_type=source.get("media_type"),
        data_length=len(str(source.get("data") or "")),
    )
    return None


def _chat_user_content_from_blocks(content: List[Any]) -> str | List[Dict[str, Any]]:
    parts: List[Dict[str, Any]] = []
    for block in content:
        block_type = _block_get(block, "type")
        if block_type == "text":
            text = str(_block_get(block, "text", ""))
            if text:
                parts.append({"type": "text", "text": text})
            continue
        image_url = _image_url_block(block)
        if image_url:
            parts.append(image_url)

    if any(part.get("type") == "image_url" for part in parts):
        return parts
    return "\n".join(
        part["text"]
        for part in parts
        if part.get("type") == "text" and part.get("text")
    )


def _tool_result_content(block: Any) -> str:
    content = _block_get(block, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(_block_get(item, "text", item)) for item in content)
    return json.dumps(content, ensure_ascii=False)


def convert_anthropic_tools_to_chat(
    tools: Optional[List[Dict[str, Any]]],
) -> Optional[List[Dict[str, Any]]]:
    if not tools:
        return None
    converted: List[Dict[str, Any]] = []
    for tool in tools:
        if tool.get("type") == "function" and isinstance(tool.get("function"), dict):
            converted.append(tool)
            continue
        converted.append(
            {
                "type": "function",
                "function": {
                    "name": tool.get("name", "unknown_tool"),
                    "description": tool.get("description", ""),
                    "parameters": tool.get(
                        "input_schema",
                        {"type": "object", "properties": {}},
                    ),
                },
            }
        )
    return converted


def _system_text_from_blocks(system: Any) -> Any:
    """Flatten Anthropic-style system blocks into plain chat-completions text.

    内部缓存标记（_suyuan_cache_checkpoint）与 cache_control 属于请求层
    实现细节，不能泄漏到 OpenAI 兼容协议的请求体里。
    """
    if not isinstance(system, list):
        return system
    parts = []
    for block in system:
        if isinstance(block, str):
            parts.append(block)
            continue
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text", "")))
    return "\n\n".join(parts)


def convert_anthropic_messages_to_chat(
    messages: List[Dict[str, Any]],
    *,
    system: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    converted: List[Dict[str, Any]] = []
    if system:
        converted.append({"role": "system", "content": _system_text_from_blocks(system)})

    for message in messages:
        role = message.get("role")
        content = message.get("content")

        if role == "user" and isinstance(content, list):
            tool_result_blocks = [
                block
                for block in content
                if _block_get(block, "type") == "tool_result"
            ]
            user_content = _chat_user_content_from_blocks(content)
            if user_content:
                converted.append({"role": "user", "content": user_content})
            for block in tool_result_blocks:
                converted.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(_block_get(block, "tool_use_id", "")),
                        "content": _tool_result_content(block),
                    }
                )
            if not user_content and not tool_result_blocks:
                converted.append({"role": "user", "content": ""})
            continue

        if role == "assistant" and isinstance(content, list):
            text = _message_text_from_content(content)
            tool_calls = []
            for block in content:
                if _block_get(block, "type") != "tool_use":
                    continue
                tool_calls.append(
                    {
                        "id": str(_block_get(block, "id", "")),
                        "type": "function",
                        "function": {
                            "name": str(_block_get(block, "name", "")),
                            "arguments": _compact_json(_block_get(block, "input", {})),
                        },
                    }
                )
            payload: Dict[str, Any] = {"role": "assistant", "content": text or ""}
            if tool_calls:
                payload["tool_calls"] = tool_calls
            # DeepSeek/OpenCode Go thinking models require the previous assistant
            # reasoning to be replayed, even when tools are enabled but the
            # assistant turn has no tool call. Omitting it (including after a
            # session restore that did not persist thinking blocks) yields HTTP
            # 400 "reasoning_content in the thinking mode must be passed back".
            # An empty string is accepted when no thinking text was stored.
            payload["reasoning_content"] = _message_thinking_from_content(content)
            converted.append(payload)
            continue

        if role in {"user", "assistant", "system"}:
            chat_message: Dict[str, Any] = {
                "role": role,
                "content": _message_text_from_content(content),
            }
            if role == "assistant":
                chat_message["reasoning_content"] = _message_thinking_from_content(content)
            converted.append(chat_message)

    return converted


def map_finish_reason(finish_reason: Optional[str]) -> Optional[str]:
    if finish_reason is None:
        return None
    return {
        "tool_calls": "tool_use",
        "stop": "end_turn",
        "length": "max_tokens",
    }.get(finish_reason, "stop_sequence")


def _salvage_control_chars(raw: str) -> str | None:
    """JSON 源文本中的裸控制字符抢救。

    模型流式输出超长工具参数时，偶尔会在字符串字面量里漏转义换行等裸
    控制字符（2026-11-01 广东 r3 版 DAG 编排即因此整次调用报废）。裸控制
    字符在 JSON 中任何位置都非法：出现在 token 之间本就是空白（替换为
    空格语义不变），出现在字符串内部替换为空格仅轻微改写内容——两者都
    优于让整轮流式响应报废。无法抢救时返回 None 走原报错路径。
    """
    if not any(chr(code) in raw for code in range(0x00, 0x20)):
        return None
    salvaged = re.sub(r"[\x00-\x1f]+", " ", raw)
    try:
        json.loads(salvaged)
    except json.JSONDecodeError:
        return None
    return salvaged


def _closes_string(text: str, start: int) -> bool:
    """引号后面（跳过空白）紧跟结构字符或文本结束，才是字符串的收尾引号。"""
    index = start
    while index < len(text) and text[index] in " \t\r\n":
        index += 1
    return index >= len(text) or text[index] in ":,}]"


def _salvage_inner_quotes(raw: str) -> str | None:
    """字符串字面量内未转义的双引号抢救（顺带把串内裸控制字符换成空格）。

    模型在中文自由文本里直接写英文引号（如 ``记"—"一致``）时整段参数不再是
    合法 JSON（2026-12-26 江苏智能事件研判因此丢过一份已写完的结论）。串内引号
    只有在后面紧跟结构字符或文本结束时才是收尾引号，其余按内容转义；抢救后仍
    不是合法 JSON 就返回 None，走原报错路径。
    """
    out: list[str] = []
    in_string = escaped = False
    for index, char in enumerate(raw):
        if not in_string:
            in_string = char == '"'
            out.append(char)
            continue
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            if _closes_string(raw, index + 1):
                in_string = False
            else:
                out.append('\\"')
                continue
        elif char < " ":
            char = " "
        out.append(char)
    salvaged = "".join(out)
    try:
        json.loads(salvaged)
    except json.JSONDecodeError:
        return None
    return salvaged


def _parse_arguments(
    raw: Any,
    *,
    tool_name: str = "",
    tool_call_id: str = "",
    truncated: bool = False,
) -> Dict[str, Any]:
    if raw in (None, ""):
        return {}
    if isinstance(raw, dict):
        return raw
    text = str(raw)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        salvaged = _salvage_control_chars(text) or _salvage_inner_quotes(text)
        if salvaged is None:
            raise ToolCallArgumentsError(
                raw,
                tool_name=tool_name,
                tool_call_id=tool_call_id,
                truncated=truncated,
            ) from exc
        parsed = json.loads(salvaged)
    if not isinstance(parsed, dict):
        raise ToolCallArgumentsError(
            raw,
            tool_name=tool_name,
            tool_call_id=tool_call_id,
            truncated=truncated,
        )
    return parsed


def _normalize_reported_usage(usage: Any) -> Dict[str, int]:
    """Preserve omission and explicit zero as distinct provider responses."""
    if not isinstance(usage, dict):
        return {}
    details = usage.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    if cached is None:
        cached = usage.get("prompt_cache_hit_tokens")
    values = {
        "input_tokens": usage.get("prompt_tokens"),
        "output_tokens": usage.get("completion_tokens"),
        "cache_read_input_tokens": cached,
    }
    return {key: count for key, count in values.items() if type(count) is int and count >= 0}


def convert_chat_response_to_anthropic(response: Dict[str, Any]) -> Dict[str, Any]:
    choices = response.get("choices") or []
    choice = choices[0] if choices else {}
    message = choice.get("message") or {}
    content_blocks: List[Dict[str, Any]] = []

    reasoning = message.get("reasoning_content")
    if reasoning:
        content_blocks.append(AttrDict({"type": "thinking", "thinking": reasoning}))

    text = message.get("content")
    if text:
        content_blocks.append(AttrDict({"type": "text", "text": text}))

    for tool_call in message.get("tool_calls") or []:
        function = tool_call.get("function") or {}
        tool_name = str(function.get("name") or "")
        tool_call_id = str(tool_call.get("id") or "")
        content_blocks.append(
            AttrDict({
                "type": "tool_use",
                "id": tool_call_id,
                "name": tool_name,
                "input": _parse_arguments(
                    function.get("arguments"),
                    tool_name=tool_name,
                    tool_call_id=tool_call_id,
                ),
            })
        )

    usage = _normalize_reported_usage(response.get("usage"))
    if not content_blocks:
        # 非流式同样可能拿到空正文（思考吃满预算）：不能当成功返回。
        raise EmptyCompletionError(
            "Chat Completions response contained no content block "
            f"(finish_reason={choice.get('finish_reason')!r})"
        )
    usable = any(
        block.get("type") in ("text", "tool_use") and (block.get("text") or block.get("name"))
        for block in content_blocks
    )
    if not usable and choice.get("finish_reason") is None:
        # 只有 reasoning_content、没有正文/工具调用，且上游没给 finish_reason：
        # 与流式同源的截断形态，不能让 planner 把思考当答案。
        raise EmptyCompletionError(
            "Chat Completions response contained thinking-only content "
            f"with no finish_reason (blocks={[b.get('type') for b in content_blocks]})"
        )
    return {
        "content": content_blocks,
        "model": response.get("model", ""),
        "usage": usage,
        "stop_reason": map_finish_reason(choice.get("finish_reason")),
    }


@dataclass
class _ToolCallAccumulator:
    id: str = ""
    name: str = ""
    arguments: str = ""
    emitted: bool = False


@dataclass
class ChatCompletionsStreamAdapter:
    model: str
    message_started: bool = False
    next_index: int = 0
    open_block_index: Optional[int] = None
    open_block_type: Optional[str] = None
    finish_reason: Optional[str] = None
    usage: Dict[str, Any] = field(default_factory=dict)
    tool_calls: Dict[int, _ToolCallAccumulator] = field(default_factory=dict)
    # 是否产出过用户可用内容（text 或完整 tool_use）。thinking 不算：思考
    # 中途被上游掐流时只有 thinking 块，把它当正文会泄漏模型内心独白。
    emitted_usable_block: bool = False

    def _ensure_message_started(self) -> List[Dict[str, Any]]:
        if self.message_started:
            return []
        self.message_started = True
        return [
            {
                "type": "message_start",
                "data": {"usage": {}},
            }
        ]

    def _open_block(
        self,
        block_type: str,
        block: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        events = self._ensure_message_started()
        if self.open_block_index is not None and self.open_block_type != block_type:
            events.append(
                {"type": "content_block_stop", "data": {"index": self.open_block_index}}
            )
            self.open_block_index = None
            self.open_block_type = None
        if self.open_block_index is None:
            index = self.next_index
            self.next_index += 1
            self.open_block_index = index
            self.open_block_type = block_type
            events.append(
                {
                    "type": "content_block_start",
                    "data": {"index": index, "block": AttrDict(block)},
                }
            )
        return events

    def _emit_text_delta(self, text: str) -> List[Dict[str, Any]]:
        events = self._open_block("text", {"type": "text", "text": ""})
        self.emitted_usable_block = True
        events.append(
            {
                "type": "content_block_delta",
                "data": {
                    "index": self.open_block_index,
                    "delta": AttrDict({"type": "text_delta", "text": text}),
                },
            }
        )
        return events

    def _emit_thinking_delta(self, text: str) -> List[Dict[str, Any]]:
        events = self._open_block("thinking", {"type": "thinking", "thinking": ""})
        events.append(
            {
                "type": "content_block_delta",
                "data": {
                    "index": self.open_block_index,
                    "delta": AttrDict({"type": "thinking_delta", "thinking": text}),
                },
            }
        )
        return events

    def _accumulate_tool_calls(self, deltas: Iterable[Dict[str, Any]]) -> None:
        for delta in deltas:
            index = int(delta.get("index", 0))
            accumulator = self.tool_calls.setdefault(index, _ToolCallAccumulator())
            if delta.get("id"):
                accumulator.id = str(delta["id"])
            function = delta.get("function") or {}
            if function.get("name"):
                accumulator.name = str(function["name"])
            if function.get("arguments"):
                accumulator.arguments += str(function["arguments"])

    def _emit_completed_tool_calls(self) -> List[Dict[str, Any]]:
        events: List[Dict[str, Any]] = []
        for index in sorted(self.tool_calls):
            accumulator = self.tool_calls[index]
            if accumulator.emitted:
                continue
            # 参数残缺（上游流被截断）必须抛错：静默丢弃会让本次调用变成一个
            # 零内容块的空响应，上层误判为正常结束并给出空回答（2026-11-13）。
            # 无 finish_reason 即收流 = 网关截断（实测 6.4s 掐流），与模型自
            # 身畸形 JSON 不同：同负载重试必然复现，必须让上层回灌错误。
            parsed = _parse_arguments(
                accumulator.arguments,
                tool_name=accumulator.name,
                tool_call_id=accumulator.id,
                truncated=self.finish_reason is None,
            )
            events.extend(
                self._open_block(
                    "tool_use",
                    {
                        "type": "tool_use",
                        "id": accumulator.id,
                        "name": accumulator.name,
                        "input": parsed,
                    },
                )
            )
            events.append(
                {"type": "content_block_stop", "data": {"index": self.open_block_index}}
            )
            self.open_block_index = None
            self.open_block_type = None
            accumulator.emitted = True
            self.emitted_usable_block = True
        return events

    def feed_chunk(self, chunk: Dict[str, Any]) -> List[Dict[str, Any]]:
        events = self._ensure_message_started()
        choices = chunk.get("choices") or []
        if not choices:
            if chunk.get("usage"):
                self.usage = chunk["usage"]
            return events

        choice = choices[0]
        delta = choice.get("delta") or {}
        if chunk.get("usage"):
            self.usage = chunk["usage"]
        if choice.get("finish_reason") is not None:
            self.finish_reason = choice.get("finish_reason")

        if delta.get("reasoning_content"):
            events.extend(self._emit_thinking_delta(str(delta["reasoning_content"])))
        if delta.get("content"):
            events.extend(self._emit_text_delta(str(delta["content"])))
        if delta.get("tool_calls"):
            self._accumulate_tool_calls(delta["tool_calls"])

        return events

    def finish(self) -> List[Dict[str, Any]]:
        events = self._ensure_message_started()
        events.extend(self._emit_completed_tool_calls())
        if self.open_block_index is not None:
            events.append(
                {"type": "content_block_stop", "data": {"index": self.open_block_index}}
            )
            self.open_block_index = None
            self.open_block_type = None
        if self.next_index == 0:
            # 零内容块：上游只发了 role/空 delta 就收流（或参数残缺被丢弃）。
            # 不能让上层按“正常结束”处理，否则会话以空回答静默收尾。
            raise EmptyCompletionError(
                "Chat Completions stream finished without any content block "
                f"(finish_reason={self.finish_reason!r})"
            )
        if not self.emitted_usable_block and self.finish_reason is None:
            # 只有 thinking 块、没有 text/tool_use，且上游没给 finish_reason：
            # 这是“思考生成完、正文还没开始写就被掐流”的形态（2026-12-10 广东
            # 运维月报 iter2 实测：stop_reason=None、usage 为空）。此时 thinking
            # 是半成品内心独白，planner 若把它当正文回复会把英文思考过程直接
            # 上屏。按零内容处理，交由上层换候选重放。
            raise EmptyCompletionError(
                "Chat Completions stream finished with thinking-only content "
                f"and no finish_reason (thinking_blocks={self.next_index})"
            )
        events.append(
            {
                "type": "message_delta",
                "data": {
                    "stop_reason": map_finish_reason(self.finish_reason),
                    "usage": _normalize_reported_usage(self.usage),
                },
            }
        )
        events.append({"type": "message_stop", "data": {}})
        return events

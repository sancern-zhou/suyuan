"""
Token budget management for LLM context windows.

简化版：只保留token计数和简单截断功能
"""
import json
import re
import structlog
from dataclasses import dataclass
from typing import Any, Optional

from config.settings import settings
from .tiktoken_offline import bootstrap_tiktoken_cache, encoding_is_cached

logger = structlog.get_logger()

# Try to import tiktoken for accurate token counting
try:
    import tiktoken
    TIKTOKEN_AVAILABLE = True
    # 必须在任何 encoding 初始化前固定缓存目录，否则内网会卡在词表下载。
    bootstrap_tiktoken_cache()
except ImportError:
    TIKTOKEN_AVAILABLE = False
    logger.warning("tiktoken_not_available",
                   message="Using character-based estimation. Install tiktoken for accurate token counting: pip install tiktoken")


class TokenBudgetManager:
    """
    简化的Token预算管理器

    功能：
    1. 精确的token计数（使用tiktoken）
    2. 简单的文本截断（按token数截断）
    """

    def __init__(
        self,
        model: str = "gpt-4",
        max_context_tokens: int = 120000,
        safety_buffer: int = 5000,
        use_tiktoken: bool = True
    ):
        """
        Initialize token budget manager.

        Args:
            model: Model name (gpt-4, deepseek-chat, etc.)
            max_context_tokens: Maximum context window size (default: 120K for GPT-4 Turbo)
            safety_buffer: Reserved tokens for response generation (default: 5K)
            use_tiktoken: Whether to use tiktoken for accurate counting
        """
        self.model = model
        self.max_context_tokens = max_context_tokens
        self.safety_buffer = safety_buffer
        self.use_tiktoken = use_tiktoken and TIKTOKEN_AVAILABLE

        # Initialize tokenizer
        self.tokenizer = None
        if self.use_tiktoken:
            if not encoding_is_cached("cl100k_base"):
                # 词表缺失时 tiktoken 会同步下载且无超时，内网会阻塞数十秒。
                logger.warning(
                    "tiktoken_encoding_not_cached",
                    model=model,
                    encoding="cl100k_base",
                    message="Falling back to character-based token estimation",
                )
                self.use_tiktoken = False
                return
            try:
                # Map model names to tiktoken encodings
                if "gpt-4" in model.lower() or "gpt-3.5" in model.lower():
                    self.tokenizer = tiktoken.encoding_for_model("gpt-4")
                elif "deepseek" in model.lower():
                    # DeepSeek uses GPT-4 compatible tokenizer
                    self.tokenizer = tiktoken.encoding_for_model("gpt-4")
                else:
                    # Fallback to cl100k_base (GPT-4 encoding)
                    self.tokenizer = tiktoken.get_encoding("cl100k_base")
                logger.info("tiktoken_initialized", model=model, encoding=self.tokenizer.name)
            except Exception as e:
                logger.warning("tiktoken_init_failed", error=str(e))
                self.use_tiktoken = False

    def count_tokens(self, text: Any) -> int:
        """
        Count tokens in a text string or Anthropic content blocks.

        Args:
            text: Input text (str) or content blocks (list)

        Returns:
            Number of tokens
        """
        if not text:
            return 0

        # Handle Anthropic content blocks (list of dicts)
        if isinstance(text, list):
            # Convert content blocks to string representation
            text = self._content_blocks_to_text(text)
        elif not isinstance(text, str):
            # Handle other non-string types
            logger.warning("count_tokens_non_string", type=type(text).__name__)
            text = str(text)

        if not text:
            return 0

        if self.use_tiktoken and self.tokenizer:
            try:
                return len(self.tokenizer.encode(text))
            except Exception as e:
                logger.warning("tiktoken_count_failed", error=str(e))
                # Fallback to estimation
                return self._estimate_tokens(text)
        else:
            return self._estimate_tokens(text)

    def _estimate_tokens(self, text: str) -> int:
        """
        Estimate tokens using character count (fallback method).

        Rough estimate: 1 token ≈ 4 characters for English, 1.5 characters for Chinese
        """
        # Count Chinese characters
        chinese_chars = sum(1 for c in text if '\u4e00' <= c <= '\u9fff')
        # Count other characters
        other_chars = len(text) - chinese_chars

        # Estimated tokens: Chinese chars / 1.5 + Other chars / 4
        estimated = (chinese_chars / 1.5) + (other_chars / 4)
        return int(estimated)

    def _content_blocks_to_text(self, content_blocks: list) -> str:
        """
        Convert Anthropic content blocks to text for token estimation.

        Args:
            content_blocks: List of content blocks (dict with type field)

        Returns:
            String representation of content blocks
        """
        if not isinstance(content_blocks, list):
            return ""

        text_parts = []
        for block in content_blocks:
            if not isinstance(block, dict):
                continue

            block_type = block.get("type", "")

            if block_type == "text":
                # Text block
                text_parts.append(block.get("text", ""))
            elif block_type == "tool_use":
                # Tool use block
                name = block.get("name", "")
                input_data = block.get("input", {})
                text_parts.append(f"[工具调用: {name}]")
                # Add input as JSON for better estimation
                if input_data:
                    import json
                    text_parts.append(json.dumps(input_data, ensure_ascii=False))
            elif block_type == "tool_result":
                # Tool result block
                content = block.get("content", "")
                if isinstance(content, str):
                    text_parts.append(f"[工具结果: {content[:100]}]")
                elif isinstance(content, list):
                    # Handle nested content blocks
                    text_parts.append(self._content_blocks_to_text(content))
                else:
                    text_parts.append(str(content))
            elif block_type == "thinking":
                # Thinking block
                text_parts.append(f"[思考: {block.get('thinking', '')[:100]}]")
            else:
                # Unknown block type, include as string
                text_parts.append(str(block))

        return " ".join(text_parts)

    def _truncate_to_tokens(self, text: str, target_tokens: int) -> str:
        """
        Truncate text to approximately target_tokens.

        Strategy: Binary search to find character count that fits token budget

        Args:
            text: Input text
            target_tokens: Target token count

        Returns:
            Truncated text
        """
        if not text:
            return text

        current_tokens = self.count_tokens(text)

        if current_tokens <= target_tokens:
            return text

        # Estimate character ratio
        char_ratio = len(text) / current_tokens
        estimated_chars = int(target_tokens * char_ratio)

        # Binary search for optimal truncation point
        low, high = 0, len(text)
        best_truncation = estimated_chars

        for _ in range(10):  # Max 10 iterations
            mid = (low + high) // 2
            truncated = text[:mid]
            tokens = self.count_tokens(truncated)

            if tokens <= target_tokens:
                best_truncation = mid
                low = mid + 1
            else:
                high = mid - 1

        truncated_text = text[:best_truncation]

        # Add ellipsis if truncated
        if best_truncation < len(text):
            truncated_text += "\n\n...(内容已截断)"

        return truncated_text


# 压缩触发阈值比例：context_builder 的预测式压缩线与 context_usage 事件下发的
# compact_threshold_tokens 都以此为准，避免展示色阶与真实压缩线漂移。
COMPRESSION_THRESHOLD_RATIO = 0.8

# Provider/model input limits are kept distinct from total context and output limits.
@dataclass(frozen=True)
class ModelBudget:
    provider: str
    model: str
    context_window: int
    input_limit: int
    output_limit: int
    safety_margin: int
    compact_threshold: int


class ContextBudgetExceeded(Exception):
    """Final request exceeds the provider/model input budget."""

    def __init__(self, *, available_input_tokens: int, provider: str, model: str,
                 estimated_tokens: int, input_limit: int, context_window: int,
                 output_limit: int, reserved_output_tokens: int, severity: str = "hard"):
        self.available_input_tokens = available_input_tokens
        self.provider = provider
        self.model = model
        self.estimated_tokens = estimated_tokens
        self.input_limit = input_limit
        self.context_window = context_window
        self.output_limit = output_limit
        self.reserved_output_tokens = reserved_output_tokens
        self.severity = severity
        super().__init__(
            f"{severity} context budget exceeded for {provider}/{model}: "
            f"estimated input {estimated_tokens}, available {available_input_tokens}"
        )


# Explicit profiles: (combined context, provider input, max output). Unknown models
# use configured context and a conservative output reservation rather than guessing.
def resolve_model_budget(provider: str | None, model: str) -> ModelBudget:
    provider = (provider or "unknown").strip().lower()
    model = (model or "").strip()
    normalized = model.lower()
    configured = getattr(settings, "llm_model_budgets", {}) or {}
    # 未配置模型沿用部署全局窗口（LLM_CONTEXT_WINDOW_TOKENS，默认 200K），
    # 而不是硬编码常量——部署调大/调小窗口时未知模型也应跟随。
    base_context = int(getattr(settings, "llm_context_window_tokens", 0) or 200000)
    explicit = configured.get(f"{provider}/{model}") or configured.get(model) or configured.get(f"{provider}/{normalized}") or configured.get(normalized)
    if isinstance(explicit, dict) and explicit:
        # 显式条目优先；允许只覆盖部分字段，其余回落到全局窗口默认值。
        context = int(explicit.get("context_window", base_context))
        input_limit = int(explicit.get("input_limit", context))
        output = int(explicit.get("output_limit", 16384))
        safety = int(explicit.get("safety_margin", min(5000, max(512, input_limit // 100))))
        context = max(1, context)
        input_limit = max(1, min(input_limit, context))
        output = max(1, output)
        return ModelBudget(provider, model, context, input_limit, output, safety,
                           int(context * COMPRESSION_THRESHOLD_RATIO))
    context, input_limit, output = base_context, base_context, 16384
    profiles = (
        (("gpt-5", "gpt-4.1"), 400000, 272000, 128000),
        (("gpt-4o", "gpt-4-turbo"), 128000, 120000, 16384),
        (("claude-",), 200000, 180000, 32768),
        (("deepseek-v4",), 1000000, 1000000, 65536),
        (("deepseek",), 128000, 128000, 8192),
        (("qwen",), 1000000, 1000000, 32768),
        (("glm-",), 128000, 128000, 16384),
        (("mimo",), 128000, 128000, 16384),
        (("minimax",), 200000, 200000, 8192),
    )
    if getattr(settings, "llm_model_budgets_use_builtin_profiles", True):
        for prefixes, profile_context, profile_input, profile_output in profiles:
            if any(normalized.startswith(prefix) for prefix in prefixes):
                context, input_limit, output = profile_context, profile_input, profile_output
                break
    input_limit = min(input_limit, context)
    safety = min(5000, max(512, input_limit // 100))
    return ModelBudget(provider, model, context, input_limit, output, safety,
                       int(context * COMPRESSION_THRESHOLD_RATIO))


# base64/data-URI 载荷不是按文本 token 计费的：图片走视觉 token 估算，
# 文件/附件走引用。估算前按"二进制载荷"识别并折叠，避免 1MB 图片被当成
# 几十万 token 误判超限；普通长文本（代码、ID、日志）必须保持原样计数。
_BASE64_CHARS = re.compile(r"^[A-Za-z0-9+/=\s]+$")


def _is_binary_blob(value: Any) -> bool:
    """判断字符串是否是 base64/data-URI 二进制载荷（保守识别，避免误伤长文本）。"""
    if not isinstance(value, str) or len(value) < 1024:
        return False
    if value.lstrip().startswith("data:") and ";base64," in value:
        return True
    if not _BASE64_CHARS.match(value):
        return False
    head = value[:400]
    has_mixed_case = any(ch.islower() for ch in head) and any(ch.isupper() for ch in head)
    return has_mixed_case or any(ch in value for ch in ("+", "/", "="))


def _redact_binary_payloads(value: Any) -> Any:
    """深拷贝并把二进制载荷替换为占位符，供预算估算序列化使用。"""
    if isinstance(value, dict):
        # Anthropic 媒体块 {"type": "base64", "data": ...} 按 schema 直接判定，
        # 不依赖 base64 字符内容（纯 "AAAA..." 的同质串同样要折叠）。
        is_base64_source = str(value.get("type") or "").lower() == "base64"
        return {
            key: (
                "[binary omitted]"
                if is_base64_source and key == "data" and isinstance(child, str)
                else _redact_binary_payloads(child)
            )
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [_redact_binary_payloads(child) for child in value]
    if _is_binary_blob(value):
        return "[binary omitted]"
    return value


# tiktoken 在超长同质串（如百万个 "A"）上会退化为接近二次复杂度：实测
# 5K≈0.08s、20K≈1s、50K≈3.5s。预算估算跑在事件循环内，必须封顶：
# 短文本精确计数，超长文本按头部 token/字符比例线性外推。
MAX_EXACT_TOKENIZE_CHARS = 20_000


def _count_tokens_bounded(manager: "TokenBudgetManager", text: str) -> int:
    if len(text) <= MAX_EXACT_TOKENIZE_CHARS:
        return manager.count_tokens(text)
    head = text[:MAX_EXACT_TOKENIZE_CHARS]
    head_tokens = manager.count_tokens(head)
    return max(head_tokens, int(head_tokens * len(text) / MAX_EXACT_TOKENIZE_CHARS))


def estimate_final_request_input_tokens(messages, tools=None, provider=None, model=None,
                                        media=None, system=None) -> int:
    """Estimate final serialized candidate request, including schemas and media markers."""
    manager = token_budget_manager
    payload = {"messages": messages or [], "tools": tools or [], "system": system or ""}
    # Media payload bytes are not tokenized; reserve a conservative per-image cost,
    # while counting textual URL/metadata and honoring explicit detail hints.
    media_cost = 0
    def visit(value):
        nonlocal media_cost
        if isinstance(value, dict):
            # JSON Schema 可空联合类型的 "type" 是 list（如 ["string", "null"]），
            # 必须用 tuple 成员检查（==比较）：set 成员检查会对 list 哈希并抛
            # TypeError: unhashable type: 'list'，令含此类工具 schema 的会话
            # 每次 LLM 调用都失败。
            if value.get("type") in ("image", "image_url"):
                media_cost += 1024 if str(value).lower().find("high") >= 0 else 768
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(payload)
    visit(media)
    redacted = _redact_binary_payloads(payload)
    try:
        serialized = json.dumps(redacted, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        serialized = str(redacted)
    return _count_tokens_bounded(manager, serialized) + media_cost


@dataclass(frozen=True)
class BudgetCheckResult:
    provider: str
    model: str
    estimated_tokens: int
    available_input_tokens: int
    within_budget: bool
    severity: str
    budget: ModelBudget
    reserved_output_tokens: int


def check_request_budget(messages, tools=None, provider=None, model=None,
                         max_output_tokens=None, media=None, *, severity="hard", system=None):
    budget = resolve_model_budget(provider, model or "")
    reserve = min(max_output_tokens or 8192, budget.output_limit)
    available = min(budget.input_limit, budget.context_window - reserve - budget.safety_margin)
    available = max(0, available)
    estimated = estimate_final_request_input_tokens(messages, tools, provider, model, media, system)
    result = BudgetCheckResult(budget.provider, budget.model, estimated, available,
                               estimated <= available, severity, budget, reserve)
    if not result.within_budget:
        raise ContextBudgetExceeded(
            available_input_tokens=available, provider=budget.provider, model=budget.model,
            estimated_tokens=estimated, input_limit=budget.input_limit,
            context_window=budget.context_window, output_limit=budget.output_limit,
            reserved_output_tokens=reserve, severity=severity,
        )
    return result


ModelTokenProfile = ModelBudget
get_model_token_profile = resolve_model_budget


# Global token budget manager instance
# 窗口来自 settings.llm_context_window_tokens（LLM_CONTEXT_WINDOW_TOKENS，默认 200K），
# 是压缩预算与上下文占用指示器的单一事实源。
token_budget_manager = TokenBudgetManager(
    model="gpt-4",
    max_context_tokens=settings.llm_context_window_tokens,
    safety_buffer=5000
)

"""Resolve published file references to session-scoped chart resource IDs."""
from __future__ import annotations

import re

import structlog

from app.agent.resources.resource_service import (
    SessionResourceService,
    inline_chart_path,
    normalize_chart_path,
)

logger = structlog.get_logger(__name__)

CHART_PREFIX = "[[chart:"
CHART_UNAVAILABLE = "【图表不可用】"
RESOURCE_ID_PATTERN = re.compile(r"[0-9a-f]{32}")
_MAX_MARKER_LENGTH = 2048
_QUOTE_PREFIX = r"(?: {0,3}>[ \t]?)*"
_FENCE = re.compile(rf"(?m)^(?P<quote>{_QUOTE_PREFIX}) {{0,3}}(?P<delimiter>`{{3,}}|~{{3,}})[^\n]*(?:\n|$)")
_QUOTE_LINE = re.compile(rf"^{_QUOTE_PREFIX}")
_TOKEN = re.compile(r"`+|\\\\|\\\[|\[\[chart:([^\r\n]*?)(?:\]\]|(?=\r?$))", re.M)


def _fence_end(text: str, fence: re.Match) -> int:
    delimiter = fence["delimiter"]
    quote_depth = fence["quote"].count(">")
    close = re.compile(r" {0,3}" + delimiter[0] + r"{%d,}[ \t]*\r?$" % len(delimiter))
    position = fence.end()
    while position < len(text):
        end = text.find("\n", position)
        if end < 0:
            end = len(text)
        line = text[position:end]
        prefix = _QUOTE_LINE.match(line)[0]
        if prefix.count(">") < quote_depth:
            return position
        position = end + 1
        if prefix.count(">") == quote_depth and close.fullmatch(line[len(prefix):]):
            break
    return position


def _chart_markers(text: str):
    """Yield markers outside escaped text, fenced code and matched code spans."""
    if CHART_PREFIX not in text:
        return
    position = 0
    fence = _FENCE.search(text)
    while position < len(text):
        token = _TOKEN.search(text, position)
        if fence and (not token or fence.start() <= token.start()):
            position = _fence_end(text, fence)
            fence = _FENCE.search(text, position) if position < len(text) else None
            continue
        if not token:
            break
        position = token.end()
        if token[0].startswith("`"):
            close = re.compile(r"(?<!`)" + token[0] + r"(?!`)").search(
                text, position, fence.start() if fence else len(text)
            )
            if close:
                position = close.end()
        elif token[1] is not None:
            line_start = text.rfind("\n", 0, token.start()) + 1
            prefix = text[line_start:token.start()]
            quote = _QUOTE_LINE.match(prefix)[0]
            indent = prefix[len(quote):]
            if not indent.strip() and (len(indent) >= 4 or "\t" in indent):
                continue
            value = token[1] if token[0].endswith("]]") and len(token[0]) <= _MAX_MARKER_LENGTH else ""
            yield token.start(), token.end(), value


def collect_placeholder_ids(text: str) -> set[str]:
    return {value for _, _, value in _chart_markers(text or "") if RESOURCE_ID_PATTERN.fullmatch(value)}


def _rewrite(text: str, markers, replacements: dict[str, str]) -> str:
    parts = []
    position = 0
    for start, end, value in markers:
        parts.append(text[position:start])
        resource_id = replacements.get(value)
        parts.append(f"{CHART_PREFIX}{resource_id}]]" if resource_id else CHART_UNAVAILABLE)
        position = end
    parts.append(text[position:])
    return "".join(parts)


def redact_chart_paths(text: str) -> str:
    """Keep settled resource markers, redact unpublished path markers in display text."""
    markers = list(_chart_markers(text or ""))
    if not markers:
        return text
    return _rewrite(text, markers, {
        value: value for _, _, value in markers if RESOURCE_ID_PATTERN.fullmatch(value)
    })


def project_chart_ids_to_paths(text: str, path_by_id: dict[str, str] | None) -> str:
    """把历史里的 ``[[chart:<资源ID>]]`` 投影回路径标记（喂模型专用）。

    历史以资源 ID 落库（客户端按 ID 取图），但模型只应看到路径标记。若历史
    直接以 ID 喂模型，模型会把"写 ID"当成成功先例并开始拼接哈希（2026-12-04
    事故：两次 32 位哈希拼接）。映射来自本会话已发布图表的 ID→项目相对路径。
    """
    if not text or not path_by_id or CHART_PREFIX not in text:
        return text
    markers = list(_chart_markers(text))
    if not markers:
        return text
    replacements = {}
    for _, _, value in markers:
        path = path_by_id.get(value)
        if path:
            replacements[value] = path
    if not replacements:
        return text
    # _rewrite 在无替换项时会写入【图表不可用】，这里必须只重写已命中的标记。
    parts, position = [], 0
    for start, end, value in markers:
        path = replacements.get(value)
        if not path:
            continue
        parts.append(text[position:start])
        parts.append(f"{CHART_PREFIX}{path}]]")
        position = end
    parts.append(text[position:])
    return "".join(parts)


async def normalize_chart_placeholders(
    text: str,
    session_id: str | None,
    service: SessionResourceService | None = None,
    *,
    path_by_resource_id: dict[str, str] | None = None,
) -> str:
    """Rewrite path markers to resource IDs; keep already-settled IDs.

    ``path_by_resource_id``（可选输出）收集本次解析得到的 ID→项目相对路径映射，
    供会话记忆在喂 LLM 前把历史里的 ID 投影回路径（见 docs/chart-aliases.md）。
    """
    if not text or CHART_PREFIX not in text:
        return text
    markers = list(_chart_markers(text))
    if not markers:
        return text
    values = {value for _, _, value in markers if value}
    resource_ids = {value for value in values if RESOURCE_ID_PATTERN.fullmatch(value)}
    path_keys = {
        value: key for value in values - resource_ids
        if (key := normalize_chart_path(value))
    }
    replacements = {}
    try:
        if session_id and (path_keys or resource_ids):
            catalog = service or SessionResourceService.database()
            if path_keys:
                matches = await catalog.find_inline_charts_by_paths(session_id, path_keys)
                for value, key in path_keys.items():
                    records = matches.get(key, [])
                    if len(records) == 1:
                        record = records[0]
                        replacements[value] = record.resource_id
                        if path_by_resource_id is not None:
                            path_by_resource_id[record.resource_id] = value
            if resource_ids:
                # 已是本会话有效资源 ID 的标记（历史数据、跨轮引用）校验归属与
                # inline_chart 能力后保留，避免二次规范化误判为不可用。
                for resource in await catalog.get_resources_by_ids(session_id, resource_ids):
                    if resource.resource_id not in resource_ids:
                        continue
                    if inline_chart_path(resource) is None:
                        continue
                    replacements[resource.resource_id] = resource.resource_id
                    if path_by_resource_id is not None:
                        path = inline_chart_path(resource)
                        if path:
                            path_by_resource_id[resource.resource_id] = path
    except Exception:
        logger.exception("chart_reference_lookup_failed", session_id=session_id)
    if values - replacements.keys() or any(not value for _, _, value in markers):
        logger.info("chart_reference_unresolved", session_id=session_id,
                    missing=len(values - replacements.keys()), malformed=sum(not value for _, _, value in markers))
    return _rewrite(text, markers, replacements)


class ChartDraftFilter:
    """Hide in-flight chart markers until the accepted terminal answer replaces the draft.

    The original planner text is retained for final parsing, including literal code.
    A chart reference may span arbitrary chunks. Once its prefix is recognized, only
    its closing delimiter or newline is tracked, so long invalid input stays bounded.
    """

    def __init__(self) -> None:
        self._prefix = ""
        self._inside = False
        self._close_pending = False

    def append(self, chunk: str) -> str:
        output = []
        for char in chunk:
            if self._inside:
                if char in "\r\n" or (char == "]" and self._close_pending):
                    self._inside = False
                    self._close_pending = False
                    if char in "\r\n":
                        output.append(char)
                else:
                    self._close_pending = char == "]"
                continue
            self._prefix += char
            while self._prefix and not CHART_PREFIX.startswith(self._prefix):
                output.append(self._prefix[0])
                self._prefix = self._prefix[1:]
            if self._prefix == CHART_PREFIX:
                output.append(CHART_UNAVAILABLE)
                self._prefix = ""
                self._inside = True
        return "".join(output)

    def flush(self) -> str:
        prefix, self._prefix = self._prefix, ""
        self._inside = self._close_pending = False
        return prefix

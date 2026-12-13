"""广东项目取数工具共用的结果状态小工具。

对应《查询类工具开发规范》（backend/docs/query-tool-development.md）：
- 第 2 节：五个核心字段与四种状态由各工具在能确定结果含义的位置填写，本模块不代填；
- 第 3 节：错误信息保留字段、原因与合法选项，去除密钥、连接信息和无关堆栈，
  纠正信息里的候选来自实际目录。

只服务项目专属工具（路径带 guangdong），不进共享层。
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Iterable, List

# 键值对的值：带引号的整体，或到空白/分号/右括号为止的一段（不越过语句边界，避免把后面的原因一起吃掉）
_VALUE = r"(['\"][^'\"]*['\"]|[^\s;)]+)"

# URL 带主机、端口，可能还带凭据，整段去除
_URL_RE = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://\S+")
# 凭据类键值：保留键名，值打码（模型仍能知道是哪一类配置出了问题）
_SECRET_KV_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|authorization)"
    r"(\s*[=:]\s*)" + _VALUE
)
# 空格分隔的令牌形态（"token abc123..."、"Bearer xxx"）：值打码，保留类别词
_BARE_TOKEN_RE = re.compile(
    r"(?i)\b(bearer|token|apikey|api key)\s+([A-Za-z0-9][A-Za-z0-9._~-]{3,})"
)
# 连接串键值（ODBC / JDBC 风格）：键与值一并去除
_CONN_KV_RE = re.compile(
    r"(?i)\b(server|data source|datasource|host|addr|address|uid|user id|username|dsn)"
    r"(\s*=\s*)" + _VALUE
)
# 登录名：libpq 的 `for user "x"` 与 `user=x` / `user: x` 两种写法
_LIBPQ_USER_RE = re.compile(r"(?i)\bfor user\s+['\"]?[\w.-]+['\"]?")
_USER_KV_RE = re.compile(r"(?i)\buser(\s*[=:]\s*)" + _VALUE)
# 域名/主机名 + 端口、裸端口、IPv4（可带端口）
_HOST_PORT_RE = re.compile(r"\b[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+:\d{1,5}\b")
_PORT_RE = re.compile(r"(?i)\bport\s*[:=]?\s*\d{1,5}\b")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b")
# requests 的 HTTPError 固定带 `for url: <url>`，URL 去掉后只剩这个尾巴
_DANGLING_URL_RE = re.compile(r"(?i)\bfor url\s*:?\s*")

_CONNECTION_ONLY_PLACEHOLDER = "（错误详情仅含连接信息，已略去）"


def sanitize_error_text(text: object, *, limit: int = 200) -> str:
    """去掉连接信息与凭据后的单行错误摘要，超长截断；不改动其余措辞。

    尽力而为：URL、IPv4、主机名+端口、连接串与凭据键值、登录名会被去掉或打码；
    夹在普通句子里的裸主机名无法与异常类名可靠区分，保留。
    """
    if text is None or not str(text).strip():
        return ""
    cleaned = " ".join(str(text).split())
    cleaned = _URL_RE.sub(" ", cleaned)
    cleaned = _SECRET_KV_RE.sub(r"\1\2***", cleaned)
    cleaned = _BARE_TOKEN_RE.sub(r"\1 ***", cleaned)
    cleaned = _CONN_KV_RE.sub(" ", cleaned)
    cleaned = _LIBPQ_USER_RE.sub(" ", cleaned)
    cleaned = _USER_KV_RE.sub(" ", cleaned)
    cleaned = _HOST_PORT_RE.sub(" ", cleaned)
    cleaned = _PORT_RE.sub(" ", cleaned)
    cleaned = _IPV4_RE.sub(" ", cleaned)
    cleaned = _DANGLING_URL_RE.sub(" ", cleaned)
    cleaned = " ".join(cleaned.split()).strip(" ;,:")
    if not cleaned:
        return _CONNECTION_ONLY_PLACEHOLDER
    if len(cleaned) > limit:
        cleaned = cleaned[: limit - 1].rstrip() + "…"
    return cleaned


def close_candidates(
    name: str, options: Iterable[object], *, limit: int = 3, cutoff: float = 0.5
) -> List[str]:
    """从实际目录里找与 name 相近的候选，最多 limit 个；没有就返回空列表。

    两三个字的中文地名错一个字时相似度只有 0.5 上下，区分度很低，所以首字相同的排在前面。
    """
    name = str(name or "").strip()
    if not name:
        return []
    pool = list(dict.fromkeys(str(option).strip() for option in options if option and str(option).strip()))
    scored: List[tuple[float, int, str]] = []
    for option in pool:
        ratio = SequenceMatcher(None, name, option).ratio()
        if ratio < cutoff:
            continue
        first_char_bonus = 0.1 if option[0] == name[0] else 0.0
        scored.append((-(ratio + first_char_bonus), len(option), option))
    return [option for _, _, option in sorted(scored)[:limit]]

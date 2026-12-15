"""广东项目取数工具共用的结果状态小工具。

对应《查询类工具开发规范》（backend/docs/query-tool-development.md）：
- 第 2 节：五个核心字段与四种状态由各工具在能确定结果含义的位置填写，本模块不代填；
- 第 3 节：错误信息保留字段、原因与合法选项，去除密钥、连接信息和无关堆栈，
  纠正信息里的候选来自实际目录。

sanitize_error_text 的实现已于 2026-12-15 提炼为共享模块
app/utils/error_sanitizer.py（知识/气象等共享工具同样需要脱敏），此处转出以保持
项目工具的既有导入路径；本模块自身只保留项目专属的 close_candidates。
"""
from __future__ import annotations

from difflib import SequenceMatcher
from typing import Iterable, List

from app.utils.error_sanitizer import sanitize_error_text  # noqa: F401（转出，保持既有导入路径）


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

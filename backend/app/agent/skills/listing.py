"""可用技能目录：把已启用插件声明的方法技能渲染成模型可见的清单。

对应 ZCode 的 skills_listing（docs/skills-live-catalog.md）：只公告技能名与一行
描述，正文仍由 view_skill 按需读取；清单只追加，已公告的行不再重复；整份超出
预算时降级为只列名字。

与 ZCode 的差别（机制现实不同）：
- 技能来源是本项目插件清单的 ``skills`` 字段（ZCode 是插件目录约定自动发现）。
- 公告走会话转写行，由 api 层落库、会话内存回放（ZCode 有独立 attachment 通道）。
- 压缩会把旧行折进摘要，指纹随之丢失，于是下一轮按"未公告"整份重发；等价于
  ZCode 的"保留段为空就补完整列表"。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from app.tools.utility.skill_management.skill_paths import (
    iter_skill_documents,
    parse_skill_metadata,
)

# 整份清单的字符上限；超出时所有行降级为「技能名 + 一句定位」。
SKILL_CATALOG_BUDGET = 8_000
# 单条描述上限，超出截断（与 ZCode 一致）。
MAX_DESCRIPTION_CHARS = 250
CATALOG_HEADING = "当前可用的方法技能（任务匹配某个技能时，先调用 view_skill 读取正文再动手）："
FINGERPRINT_LENGTH = 16


@dataclass(frozen=True)
class SkillEntry:
    """一条可公告的技能：id 用于 view_skill 查找，描述用于路由匹配。"""

    skill_id: str
    name: str
    description: str


def skill_id_from_path(path: Path) -> str:
    """与插件加载期一致的技能 id 规则：目录包取目录名，平铺文件取文件名。"""
    return path.parent.name if path.name == "SKILL.md" else path.stem


def discover_skills(skill_ids: Iterable[str]) -> list[SkillEntry]:
    """按 id 从当前生效的技能目录读取技能；读不到或不启用的 id 直接跳过。"""
    wanted = {str(item).strip() for item in skill_ids if str(item).strip()}
    if not wanted:
        return []
    from app.agent.selection_context import active_skill_dirs

    found: dict[str, SkillEntry] = {}
    for directory in active_skill_dirs():
        if not Path(directory).is_dir():
            continue
        for path in iter_skill_documents(Path(directory)):
            skill_id = skill_id_from_path(path)
            if skill_id not in wanted or skill_id in found:
                continue
            try:
                metadata = parse_skill_metadata(
                    path.read_text(encoding="utf-8"), path.name
                )
            except OSError:
                continue
            if metadata.get("enabled") is False:
                continue
            found[skill_id] = SkillEntry(
                skill_id=skill_id,
                name=str(metadata.get("title") or skill_id),
                description=str(metadata.get("description") or "").strip() or "暂无描述",
            )
    return [found[skill_id] for skill_id in sorted(found)]


def format_skill_line(entry: SkillEntry, max_description_chars: int = MAX_DESCRIPTION_CHARS) -> str:
    """一行格式；增量指纹按这一行计算，不受预算降级影响。"""
    description = entry.description
    if len(description) > max_description_chars:
        description = f"{description[: max_description_chars - 3]}..."
    return f"- {entry.skill_id}：{description}"


def fingerprint_of(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()[:FINGERPRINT_LENGTH]


def catalog_fingerprints_from_content(content: str) -> set[str]:
    """从一条已公告的目录正文反推指纹。

    上下文压缩会把会话内存里的目录行重建成普通消息、丢掉 ``type``/``data``，
    但正文本身保留；按同样的一行格式重算指纹，已公告集合就不会因压缩而失效，
    避免同一批行被重复公告。
    """
    text = str(content or "")
    if not text.lstrip().startswith(CATALOG_HEADING):
        return set()
    return {
        fingerprint_of(line.strip())
        for line in text.splitlines()
        if line.strip().startswith("- ")
    }


def build_catalog_content(entries: Sequence[SkillEntry], budget: int = SKILL_CATALOG_BUDGET) -> str:
    """完整格式超预算时，本次所有行降级为「技能名」一行。"""
    full_lines = [format_skill_line(entry) for entry in entries]
    full = "\n".join([CATALOG_HEADING, "", *full_lines])
    if len(full) <= budget:
        return full
    names_only = [f"- {entry.skill_id}" for entry in entries]
    return "\n".join([CATALOG_HEADING, "", *names_only])


def collect_catalog_delta(
    entries: Sequence[SkillEntry],
    announced: Iterable[str],
    *,
    budget: int = SKILL_CATALOG_BUDGET,
) -> tuple[str, tuple[str, ...], tuple[str, ...]] | None:
    """只公告尚未公告过的行；没有新行返回 None。

    返回 ``(正文, 本次指纹, 本次技能 id)``。指纹按完整格式行计算：技能停用不通知，
    描述变化产生新指纹并在同一标题下重发该行。
    """
    seen = {str(item) for item in announced if item}
    pending: list[tuple[SkillEntry, str]] = []
    for entry in entries:
        fingerprint = fingerprint_of(format_skill_line(entry))
        if fingerprint in seen:
            continue
        pending.append((entry, fingerprint))
    if not pending:
        return None
    # 指纹重复只公告一次，否则回放时同一条记录会被判为非法内容。
    unique: dict[str, tuple[SkillEntry, str]] = {}
    for entry, fingerprint in pending:
        unique.setdefault(fingerprint, (entry, fingerprint))
    batch = list(unique.values())
    content = build_catalog_content([entry for entry, _ in batch], budget)
    return (
        content,
        tuple(fingerprint for _, fingerprint in batch),
        tuple(entry.skill_id for entry, _ in batch),
    )

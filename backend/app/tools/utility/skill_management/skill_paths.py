from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re
from typing import Any, Iterable

import yaml


BACKEND_DIR = Path(__file__).resolve().parents[4]
SKILLS_DIR = BACKEND_DIR / "docs" / "skills"


def active_skill_paths() -> Path:
    """Return the active project's published skills directory."""
    from app.agent.selection_context import active_skills_dir

    return active_skills_dir()


_UNSAFE_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')

_LOOKUP_STRIP_CHARS = "「」『』《》【】<>\"'`"


def normalize_skill_lookup(value: Any) -> str:
    """Normalise a skill name/title for tolerant matching."""
    text = str(value or "").strip()
    for char in _LOOKUP_STRIP_CHARS:
        text = text.replace(char, "")
    return "".join(text.split()).casefold()


def iter_skill_documents(directory: Path) -> Iterable[Path]:
    """Yield flat ``<skill>.md`` files and packaged ``<skill>/SKILL.md`` files."""
    directory = Path(directory)
    if not directory.is_dir():
        return
    for path in sorted(directory.glob("*.md")):
        if path.is_file() and path.name != "SKILLS_INDEX.md":
            yield path
    for child in sorted(directory.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        skill_md = child / "SKILL.md"
        if skill_md.is_file():
            yield skill_md


def normalize_skill_dirs(value: Path | Sequence[Path] | None) -> list[Path]:
    """Coerce a skills-directory argument into an ordered search list."""
    if value is None:
        return []
    if isinstance(value, (str, Path)):
        return [Path(value)]
    return [Path(item) for item in value]


def sanitize_skill_filename(name: str) -> str:
    raw = (name or "").strip().replace("\\", "/")
    raw = raw.split("/")[-1]
    raw = raw.replace("..", "")
    raw = _UNSAFE_CHARS.sub("_", raw).strip(" .")
    if not raw:
        raise ValueError("技能名称不能为空")
    if not raw.endswith(".md"):
        raw = f"{raw}.md"
    return raw


def ensure_within_directory(path: Path, directory: Path) -> Path:
    resolved_path = path.resolve()
    resolved_dir = directory.resolve()
    if resolved_path != resolved_dir and resolved_dir not in resolved_path.parents:
        raise ValueError(f"路径越界: {path}")
    return resolved_path


def resolve_skill_file(
    name: str,
    *,
    skills_dir: Path | Sequence[Path] = SKILLS_DIR,
) -> Path:
    if any(part in (name or "") for part in ("../", "..\\", "/", "\\")):
        raise ValueError("技能名称不能包含路径分隔符")

    filename = sanitize_skill_filename(name)
    skill_id = Path(filename).stem
    for directory in normalize_skill_dirs(skills_dir):
        official_path = ensure_within_directory(directory / filename, directory)
        if official_path.exists() and official_path.is_file():
            return official_path
        package_path = ensure_within_directory(directory / skill_id / "SKILL.md", directory)
        if package_path.exists() and package_path.is_file():
            return package_path

    matched = find_skill_by_title(name, skills_dir=skills_dir)
    if matched is not None:
        return matched

    raise FileNotFoundError(filename)


def _skill_title(path: Path) -> str:
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    return parse_skill_metadata(content, path.name)["title"]


def _skill_lookup_names(path: Path) -> list[str]:
    """Normalized display title plus declared aliases for tolerant lookup."""
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return []
    metadata = parse_skill_metadata(content, path.name)
    names = [metadata["title"], *(metadata.get("aliases") or [])]
    return [
        normalize_skill_lookup(name)
        for name in names
        if name
    ]


def find_skill_by_title(
    name: str,
    *,
    skills_dir: Path | Sequence[Path] = SKILLS_DIR,
) -> Path | None:
    """Resolve a skill document by its display title or a declared alias."""
    target = normalize_skill_lookup(name)
    if not target:
        return None
    for directory in normalize_skill_dirs(skills_dir):
        for path in iter_skill_documents(directory):
            if target in _skill_lookup_names(path):
                return ensure_within_directory(path, directory)
    return None


def list_skill_titles(
    *,
    skills_dir: Path | Sequence[Path] = SKILLS_DIR,
) -> list[str]:
    """Return the display titles of the available skill documents."""
    directories = normalize_skill_dirs(skills_dir)
    titles: list[str] = []
    for directory in directories:
        for path in iter_skill_documents(directory):
            title = _skill_title(path)
            if title and title not in titles:
                titles.append(title)
    return titles


def _frontmatter_string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = re.split(r"[,，;；、\s]+", value)
        return [part.strip() for part in parts if part.strip()]
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def parse_skill_metadata(content: str, fallback_name: str) -> dict[str, Any]:
    """Parse display metadata and self-declarations from one skill document.

    Frontmatter follows the open SKILL.md convention (``name``/``description``)
    plus project extensions (``aliases``/``required_tools``/``enabled``); the
    ``# `` heading and ``## 概述`` paragraph stay as fallbacks for legacy files.
    """
    title = Path(fallback_name).stem
    description = "暂无描述"
    aliases: list[str] = []
    required_tools: list[str] = []
    enabled = True
    lines = content.splitlines()

    if lines and lines[0].strip() == "---":
        try:
            end = lines[1:].index("---") + 1
            frontmatter = yaml.safe_load("\n".join(lines[1:end])) or {}
            if not isinstance(frontmatter, dict):
                raise TypeError("skill frontmatter must be a mapping")
            title = str(frontmatter.get("name") or title).strip()
            description = str(frontmatter.get("description") or description).strip()
            aliases = _frontmatter_string_list(frontmatter.get("aliases"))
            required_tools = _frontmatter_string_list(frontmatter.get("required_tools"))
            if frontmatter.get("enabled") is not None:
                enabled = bool(frontmatter.get("enabled"))
        except (ValueError, TypeError, yaml.YAMLError):
            pass

    has_frontmatter_title = bool(
        lines
        and lines[0].strip() == "---"
        and title != Path(fallback_name).stem
    )
    has_frontmatter_description = bool(
        lines
        and lines[0].strip() == "---"
        and description != "暂无描述"
    )
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("# ") and not has_frontmatter_title:
            title = stripped[2:].strip() or title
        if (
            stripped.startswith("## 概述")
            and not has_frontmatter_description
            and index + 1 < len(lines)
        ):
            candidate = lines[index + 1].strip()
            if candidate and not candidate.startswith("#"):
                description = candidate
                break

    return {
        "title": title,
        "description": description,
        "aliases": aliases,
        "required_tools": required_tools,
        "enabled": enabled,
    }

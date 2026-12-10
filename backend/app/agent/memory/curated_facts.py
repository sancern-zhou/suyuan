"""Provenance-aware, mode-shared facts with a compact model-facing index."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone
import difflib
import fcntl
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Iterator
from uuid import uuid4

import structlog
import yaml

from app.utils.path_config import format_agent_path
from app.agent.memory.memory_paths import memory_workspace

logger = structlog.get_logger(__name__)

_LOOKUP_LINE_LIMIT = 160


class CuratedFactStore:
    INDEX_LIMIT = 200
    INDEX_CHAR_LIMIT = 25_000
    SUGGESTION_LIMIT = 3
    SUGGESTION_CUTOFF = 0.72
    LOCK_TIMEOUT_SECONDS = 5.0
    LOCK_RETRY_INTERVAL_SECONDS = 0.05

    def __init__(self, workspace: Path) -> None:
        self.root = Path(workspace).resolve() / "facts"

    @contextmanager
    def _locked(self, timeout: float | None = None) -> Iterator[None]:
        """Take the writer lock without waiting on it indefinitely.

        The Windows fcntl shim maps a blocking flock onto msvcrt.LK_LOCK, which
        spins for ten seconds before failing. Writers contend across processes
        (every web worker can consolidate the same mode), so poll LOCK_NB and
        fail early instead of parking a caller for the full msvcrt window.
        """
        limit = self.LOCK_TIMEOUT_SECONDS if timeout is None else timeout
        deadline = time.monotonic() + limit
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / ".lock").open("a+") as lock:
            while True:
                try:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"curated facts lock unavailable after {limit}s: {self.root}"
                        ) from None
                    time.sleep(self.LOCK_RETRY_INTERVAL_SECONDS)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    @staticmethod
    def _one_line(value: str, limit: int) -> str:
        return " ".join(str(value or "").split())[:limit]

    @staticmethod
    def _normalize(value: str) -> str:
        return " ".join(value.casefold().split())

    @staticmethod
    def _parse_date(value: str) -> str:
        if not value:
            return ""
        return date.fromisoformat(value).isoformat()

    @staticmethod
    def _is_expired(record: dict[str, Any], today: str) -> bool:
        expiry = (record.get("metadata") or {}).get("valid_until")
        return bool(expiry) and str(expiry) < today

    def _purge_expired_unlocked(self, records: list[dict[str, Any]], today: str) -> int:
        """物理删除已过期的事实文件（事实层的"遗忘"；调用方须持有文件锁）。"""
        purged = 0
        for record in records:
            if self._is_expired(record, today):
                try:
                    record["path"].unlink()
                    purged += 1
                except OSError:
                    continue
        if purged:
            logger.info("curated_facts_purged_expired", workspace=str(self.root), purged=purged)
        return purged

    def _read(self, path: Path) -> dict[str, Any] | None:
        try:
            content = path.read_text(encoding="utf-8")
            if not content.startswith("---\n"):
                return None
            frontmatter, fact = content[4:].split("\n---\n", 1)
            metadata = yaml.safe_load(frontmatter)
            if not isinstance(metadata, dict) or not fact.strip():
                return None
            return {**metadata, "fact": fact.strip(), "path": path}
        except (OSError, ValueError, yaml.YAMLError):
            return None

    def _records(self) -> list[dict[str, Any]]:
        return [
            record for path in self.root.glob("*.md")
            if (record := self._read(path)) is not None
        ]

    def _write(self, path: Path, record: dict[str, Any]) -> None:
        metadata = {key: value for key, value in record.items() if key not in {"fact", "path"}}
        content = "---\n" + yaml.safe_dump(
            metadata, allow_unicode=True, sort_keys=False
        ) + "---\n\n" + record["fact"].strip() + "\n"
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.root, prefix=".fact-", delete=False
            ) as handle:
                temporary = Path(handle.name)
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def add(
        self, *, fact: str, category: str, source_ref: str = "",
        applies_when: str = "", valid_until: str = "",
    ) -> dict[str, Any]:
        fact = self._one_line(fact, 1000)
        if not fact:
            raise ValueError("fact is required")
        source_ref = self._one_line(source_ref, 200)
        applies_when = self._one_line(applies_when, 200)
        if not source_ref or not applies_when:
            raise ValueError("source_ref and applies_when are required")
        valid_until = self._parse_date(valid_until)
        if valid_until and valid_until < date.today().isoformat():
            raise ValueError("已过期的事实不能写入长期记忆")
        with self._locked():
            for existing in self._records():
                if self._normalize(existing["fact"]) == self._normalize(fact):
                    return {"status": "duplicate", "fact_id": existing["name"]}
            fact_id = f"fact-{uuid4().hex[:16]}"
            record = {
                "name": fact_id,
                "description": fact[:150],
                "metadata": {
                    "type": category,
                    "source_ref": source_ref,
                    "applies_when": applies_when,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "valid_until": valid_until or None,
                },
                "fact": fact,
            }
            self._write(self.root / f"{fact_id}.md", record)
            return {"status": "created", "fact_id": fact_id}

    def _find(self, old_text: str, category: str | None = None) -> list[dict[str, Any]]:
        needle = self._normalize(old_text)
        if not needle:
            return []
        return [
            record for record in self._records()
            if (needle in self._normalize(record["fact"]) or needle == record["name"])
            and (not category or record.get("metadata", {}).get("type") == category)
        ]

    def suggest(self, old_text: str, category: str | None = None) -> list[dict[str, Any]]:
        """Return likely records for an explicit follow-up, without selecting one."""
        needle = self._normalize(old_text)
        if not needle:
            return []
        records = [
            record for record in self._records()
            if not category or record.get("metadata", {}).get("type") == category
        ]
        scored = []
        for record in records:
            fact = self._normalize(record.get("fact", ""))
            name = self._normalize(record.get("name", ""))
            score = max(
                difflib.SequenceMatcher(None, needle, fact).ratio(),
                difflib.SequenceMatcher(None, needle, name).ratio(),
            )
            if score >= self.SUGGESTION_CUTOFF:
                scored.append((score, record))
        scored.sort(key=lambda item: (-item[0], item[1].get("name", "")))
        return [
            {"name": record["name"], "fact": record["fact"], "score": round(score, 3)}
            for score, record in scored[:self.SUGGESTION_LIMIT]
        ]

    def replace(self, old_text: str, new_text: str, category: str | None = None) -> str:
        with self._locked():
            matches = self._find(old_text, category)
            if not matches:
                return "not_found"
            if len(matches) > 1:
                return "ambiguous"
            record = matches[0]
            replacement = self._one_line(new_text, 1000)
            if not replacement:
                raise ValueError("new_text is required")
            record["fact"] = replacement
            record["description"] = replacement[:150]
            record["metadata"]["updated_at"] = datetime.now(timezone.utc).isoformat()
            self._write(record["path"], record)
            return "replaced"

    def remove(self, old_text: str, category: str | None = None) -> str:
        with self._locked():
            matches = self._find(old_text, category)
            if not matches:
                return "not_found"
            if len(matches) > 1:
                return "ambiguous"
            matches[0]["path"].unlink()
            return "removed"

    def index(self) -> str:
        if not self.root.is_dir():
            return ""
        today = date.today().isoformat()
        with self._locked():
            records = self._records()
            self._purge_expired_unlocked(records, today)
            records = [
                record for record in records
                if not self._is_expired(record, today)
            ]
            records = sorted(
                records,
                key=lambda record: record.get("metadata", {}).get("updated_at")
                or record.get("metadata", {}).get("created_at", ""),
                reverse=True,
            )
        lines = []
        used = 0
        for record in records:
            metadata = record.get("metadata") or {}
            expiry = metadata.get("valid_until")
            if expiry and str(expiry) < today:
                continue
            line = (
                f"- [{record['description']}]({format_agent_path(record['path'])}) "
                f"[{metadata.get('type', '事实')}] "
                f"适用：{metadata.get('applies_when', '需核验')}；"
                f"来源：{metadata.get('source_ref', '未记录，待核验')}"
            )
            if len(lines) >= self.INDEX_LIMIT or used + len(line) > self.INDEX_CHAR_LIMIT:
                # 事实目录不在仓库根下的同名位置：必须给出可解析路径，否则模型会按层名
                # 猜 `facts` / `memory/facts` 而读不到（历史轨迹中为工具失败首因）。
                lines.append(
                    f"- 其余事实未载入；需要时用 list_directory 查看 `{format_agent_path(self.root)}`，"
                    "再用 grep 或 read_file 按需读取，不要凭层名猜测目录。"
                )
                break
            lines.append(line)
            used += len(line)
        if not lines:
            return ""
        return "## 已整理事实索引\n" + "\n".join(lines)


def facts_lookup_notes(
    mode: str, user_id: str | None = None, *, char_limit: int = 12_000
) -> str:
    """Where a mode's fact layer really lives and what it already holds.

    Layer names such as ``facts`` or ``memory`` are not readable paths: a prompt that
    only names the layer sends the model looking for files that do not exist. The
    injected index also stops at its char budget, so most facts of a large store are
    invisible unless the model is told the directory to search.
    """
    store = CuratedFactStore(memory_workspace(mode, user_id))
    today = date.today().isoformat()
    records = sorted(
        (record for record in store._records() if not store._is_expired(record, today)),
        key=lambda record: record.get("metadata", {}).get("created_at", ""),
        reverse=True,
    )
    lines = [f"事实目录（只读；写入只能用记忆管理工具）：`{format_agent_path(store.root)}`"]
    if not records:
        return "\n".join([*lines, "当前没有事实。"])
    listed, used = [], 0
    for record in records:
        line = store._one_line(f"- {record.get('description', '')}", _LOOKUP_LINE_LIMIT)
        if used + len(line) > char_limit:
            break
        listed.append(line)
        used += len(line)
    lines.append(f"已有事实 {len(records)} 条（按写入时间倒序，先列出 {len(listed)} 条）：")
    lines.extend(listed)
    if len(listed) < len(records):
        lines.append(f"- 其余 {len(records) - len(listed)} 条未列出：在该目录内 grep 关键词确认，不要按层名猜路径。")
    return "\n".join(lines)

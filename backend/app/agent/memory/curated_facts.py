"""Provenance-aware, mode-shared facts with a compact model-facing index."""

from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timezone
import difflib
import fcntl
import math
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
    # 索引是选条器，不是事实正文：预算按字符算，单行压到 ~200 字符。
    # 2026-12-11 实测 report 模式 781 条事实：旧格式 326 字符/行、25K 预算只装 72 条
    # 且全是当天写入（10—11 月沉淀永久不可见）；压缩行格式后同预算装 129 条，
    # 再按类型配额 + 年龄分层选取，历史条目重新进入视野而总开销下降。
    INDEX_CHAR_LIMIT = 12_000
    # 类型配额：偏好条目少但每条都要遵守，给最高占比；方法论与领域知识是主体。
    INDEX_TYPE_QUOTA = {
        "用户偏好": 0.30,
        "模式方法论": 0.35,
        "领域知识": 0.25,
        "环境信息": 0.10,
    }
    # 未登记类别（历史数据、测试用的自定义 category）的兜底份额，随后整体归一化。
    INDEX_UNKNOWN_TYPE_QUOTA = 0.05
    # 年龄分层：只按 recency 选会让当天写入的流水永久挤掉沉淀条目。
    INDEX_AGE_BANDS = (
        (0, 7, 0.40),
        (8, 30, 0.30),
        (31, None, 0.30),
    )
    # 时效衰减半衰期（天）：只作同分层内的次要排序，不压过相关度。
    INDEX_RELEVANCE_DECAY_DAYS = 60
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

    def _age_days(self, record: dict[str, Any], today: date) -> int:
        metadata = record.get("metadata") or {}
        stamp = str(metadata.get("updated_at") or metadata.get("created_at") or "")[:10]
        try:
            return max(0, (today - date.fromisoformat(stamp)).days)
        except ValueError:
            return 10_000

    @staticmethod
    def _terms(text: str) -> set[str]:
        """CJK 感知的 2-gram 词项：中文无空界，1-gram 噪声大、整词匹配又过严。"""
        compact = "".join(
            character.casefold() for character in str(text)
            if character.isalnum() or "\u4e00" <= character <= "\u9fff"
        )
        if len(compact) < 2:
            return {compact} if compact else set()
        return {compact[position:position + 2] for position in range(len(compact) - 1)}

    def _index_score(self, record: dict[str, Any], query_terms: set[str], today: date) -> float:
        recency = math.exp(-self._age_days(record, today) / self.INDEX_RELEVANCE_DECAY_DAYS)
        if not query_terms:
            return recency
        metadata = record.get("metadata") or {}
        haystack = self._terms(
            f"{metadata.get('applies_when', '')} {record.get('fact', '')} {record.get('description', '')}"
        )
        return 2.0 * len(query_terms & haystack) / len(query_terms) + recency

    def _index_line(self, record: dict[str, Any]) -> str:
        """单行只保留选条所需信息；来源与全文在文件里，读到再看。"""
        metadata = record.get("metadata") or {}
        applies_when = self._one_line(metadata.get("applies_when") or "需核验", 40)
        return (
            f"- `{record['path'].stem}` [{metadata.get('type', '事实')}] "
            f"{record['description']}（适用：{applies_when}）"
        )

    def _index_type_shares(self, by_type: dict[str, list]) -> dict[str, float]:
        raw = {
            name: self.INDEX_TYPE_QUOTA.get(name, self.INDEX_UNKNOWN_TYPE_QUOTA)
            for name in by_type
        }
        total = sum(raw.values()) or 1.0
        return {name: share / total for name, share in raw.items()}

    def index(self, query: str = "") -> str:
        """选条索引：类型配额 + 年龄分层 + 与当前问题的相关度。

        只按写入时间倒序会把预算全部让给当天流水（整合器单日可写百条），
        历史沉淀从此不可见；相关度让当前任务用得上的条目排在前面，分层
        保证旧条目始终占有一席。``query`` 为空时退化为纯时效排序。
        """
        if not self.root.is_dir():
            return ""
        today = date.today()
        with self._locked():
            records = self._records()
            self._purge_expired_unlocked(records, today.isoformat())
            records = [record for record in records if not self._is_expired(record, today.isoformat())]
        if not records:
            return ""

        query_terms = self._terms(query)
        by_type: dict[str, list] = defaultdict(list)
        for record in records:
            by_type[(record.get("metadata") or {}).get("type", "事实")].append(record)
        for rows in by_type.values():
            rows.sort(key=lambda record: self._index_score(record, query_terms, today), reverse=True)
        shares = self._index_type_shares(by_type)

        header = (
            "## 已整理事实索引\n"
            f"事实文件目录：`{format_agent_path(self.root)}`；"
            "下列条目只给文件名，读取时把目录与文件名拼成完整路径。\n"
        )
        used = 0
        selected: list[dict[str, Any]] = []
        seen: set[str] = set()
        body_budget = self.INDEX_CHAR_LIMIT - len(header)

        def take(record: dict[str, Any], budget: int, spent: int) -> int:
            key = record["path"].stem
            if key in seen:
                return spent
            line = f"{self._index_line(record)}\n"
            if spent + len(line) > budget or len(selected) >= self.INDEX_LIMIT:
                return spent
            selected.append(record)
            seen.add(key)
            return spent + len(line)

        for type_name in sorted(by_type, key=lambda name: -shares[name]):
            cap = int(body_budget * shares[type_name])
            for low, high, share in self.INDEX_AGE_BANDS:
                band_budget = cap * share
                spent = 0
                for record in by_type[type_name]:
                    age = self._age_days(record, today)
                    if age < low or (high is not None and age > high):
                        continue
                    spent = take(record, band_budget, spent)
                used += spent

        # 某一类型事实不足配额时，剩余预算按分数补给全局，不浪费。
        overflow = body_budget - used
        for record in sorted(
            (record for record in records if record["path"].stem not in seen),
            key=lambda record: self._index_score(record, query_terms, today),
            reverse=True,
        ):
            if overflow <= 0:
                break
            spent = take(record, overflow, 0)
            if not spent:
                break
            overflow -= spent

        if not selected:
            return ""
        sections: list[str] = []
        current = None
        for record in selected:
            type_name = (record.get("metadata") or {}).get("type", "事实")
            if type_name != current:
                sections.append(f"### {type_name}")
                current = type_name
            sections.append(self._index_line(record))
        hidden = len(records) - len(selected)
        if hidden > 0:
            # 事实目录不在仓库根下的同名位置：必须给出可解析路径，否则模型会按层名
            # 猜 `facts` / `memory/facts` 而读不到（历史轨迹中为工具失败首因）。
            sections.append(
                f"- 其余 {hidden} 条未载入：在 `{format_agent_path(self.root)}` 内用 grep 按关键词查找，"
                "或按文件名 read_file 读取，不要凭层名猜测目录。"
            )
        return header + "\n".join(sections)


def fact_store_for(context: Any) -> CuratedFactStore:
    """Fact store of the run behind ``context``.

    The run's executor stamps its ``MemoryScope`` onto the ExecutionContext. A run
    without one — no memory, or a consolidator whose target was never bound — must
    fail closed rather than write into a guessed directory.
    """
    scope = getattr(context, "memory_scope", None)
    if scope is None:
        raise ValueError(
            "当前运行未绑定记忆范围：记忆工具只在带记忆的会话或整合任务中可用，已拒绝写入"
        )
    return CuratedFactStore(scope.workspace())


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

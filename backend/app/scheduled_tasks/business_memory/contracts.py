"""定时任务业务记忆的契约：业务案例、来源快照与来源适配器接口。

案例来自权威业务记录，而不是执行摘要。来源适配器只负责如实投影业务状态，
是否形成案例、能支持哪类经验由这里的代码按资格矩阵判定。
"""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, ClassVar, Iterable

from .eligibility import KNOWN_EXPERIENCE_TYPES, is_case, supported_experience_types

if TYPE_CHECKING:
    from ..models.event import TaskEvent
    from ..models.task import ScheduledTask

SOURCE_OK = "ok"
SOURCE_INCOMPLETE = "incomplete"

# 引用核验结果：版本一致 / 记录已变更 / 记录已不存在或失去资格
REFERENCE_VALID = "valid"
REFERENCE_CHANGED = "changed"
REFERENCE_MISSING = "missing"

_VERIFIED_FLAGS = ("root_cause_verified", "handling_effect_verified")


class IneligibleCase(ValueError):
    """来源记录不满足案例资格：归档与现场结论均无。"""


class DuplicateCase(ValueError):
    """同一业务 ID 出现多个不同版本：来源没有给出唯一的当前版本。"""


class SourceUnavailable(RuntimeError):
    """引用核验时来源不可读或不完整；调用方必须按核验失败处理，不得放行。"""


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def digest_of(*parts: Any) -> str:
    return hashlib.sha256("\u0000".join(canonical_json(part) for part in parts).encode("utf-8")).hexdigest()[:24]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text(value: Any, field_name: str) -> str | None:
    if value in (None, ""):
        return None
    return str(value)


def _string_dict(value: Any, field_name: str) -> dict[str, Any]:
    if value in (None, {}):
        return {}
    if not isinstance(value, dict):
        raise TypeError(f"{field_name} must be a dict")
    return dict(value)


def _evidence_refs(value: Any) -> tuple[dict[str, str], ...]:
    if not value:
        return ()
    if not isinstance(value, (list, tuple)):
        raise TypeError("evidence_refs must be a list")
    refs = []
    for item in value:
        if not isinstance(item, dict) or not item:
            raise TypeError("each evidence ref must be a non-empty dict")
        refs.append({str(key): str(item[key]) for key in sorted(item)})
    return tuple(refs)


@dataclass(frozen=True)
class BusinessCase:
    """一个业务事件的当前版本。

    ``version`` 由内容摘要与来源版本共同决定：来源只给时间戳时，迟到更正也会
    改变版本。提交、重试、归档次数不进入案例，一个业务事件只有一个当前版本。
    """

    case_id: str
    version: str
    content_digest: str
    occurred_at: str | None
    archived: bool
    field_conclusion: bool
    disputed: bool
    archive_effective_at: str | None
    field_effective_at: str | None
    context: dict[str, Any]
    verified_facts: dict[str, Any]
    handling: dict[str, Any]
    evidence_refs: tuple[dict[str, str], ...]
    supports: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def reference(self) -> dict[str, str]:
        return {"case_id": self.case_id, "version": self.version}

    def projection(self) -> dict[str, Any]:
        """给归纳模型的脱敏投影：不含证据引用，只保留资格、情境、已核实事实与处置。"""
        return {
            "case_id": self.case_id,
            "eligibility": {"archived": self.archived, "field_conclusion": self.field_conclusion, "disputed": self.disputed},
            "occurred_at": self.occurred_at,
            "context": self.context,
            "verified_facts": self.verified_facts,
            "handling": self.handling,
            "supports": list(self.supports),
        }


def build_case(
    *,
    case_id: Any,
    archived: bool,
    field_conclusion: bool,
    context: dict[str, Any] | None,
    verified_facts: dict[str, Any] | None,
    handling: dict[str, Any] | None,
    evidence_refs: Iterable[dict[str, Any]] | None = None,
    occurred_at: Any = None,
    disputed: bool = False,
    archive_effective_at: Any = None,
    field_effective_at: Any = None,
    source_version: Any = None,
    allowed_types: Iterable[str] | None = None,
) -> BusinessCase:
    """由来源投影构造一例；资格与可支持的经验类型在此判定，来源不能自行声明。"""
    stable_id = str(case_id or "").strip()
    if not stable_id:
        raise IneligibleCase("case_id is required")
    archived, field_conclusion, disputed = bool(archived), bool(field_conclusion), bool(disputed)
    if not is_case(archived=archived, field_conclusion=field_conclusion):
        raise IneligibleCase("neither archived nor field conclusion")
    facts = _string_dict(verified_facts, "verified_facts")
    for flag in _VERIFIED_FLAGS:
        if flag in facts and not isinstance(facts[flag], bool):
            raise TypeError(f"verified_facts.{flag} must be a boolean")
    refs = _evidence_refs(evidence_refs)
    # 版本只跟业务内容走：相同版本的重复投递、证据引用指向的变化不改变版本，
    # 这样"相同版本重复投递不变更"，迟到更正又一定改变版本。
    content_digest = digest_of(
        stable_id, archived, field_conclusion, disputed,
        _text(archive_effective_at, "archive_effective_at"), _text(field_effective_at, "field_effective_at"),
        _string_dict(context, "context"), facts, _string_dict(handling, "handling"),
    )
    version = digest_of(content_digest, _text(source_version, "source_version"))
    return BusinessCase(
        case_id=stable_id,
        version=version,
        content_digest=content_digest,
        occurred_at=_text(occurred_at, "occurred_at"),
        archived=archived,
        field_conclusion=field_conclusion,
        disputed=disputed,
        archive_effective_at=_text(archive_effective_at, "archive_effective_at"),
        field_effective_at=_text(field_effective_at, "field_effective_at"),
        context=_string_dict(context, "context"),
        verified_facts=facts,
        handling=_string_dict(handling, "handling"),
        evidence_refs=refs,
        supports=supported_experience_types(
            archived=archived, field_conclusion=field_conclusion, disputed=disputed,
            verified_facts=facts, allowed_types=allowed_types,
        ),
    )


def sort_cases(cases: Iterable[BusinessCase]) -> list[BusinessCase]:
    """按业务时间、稳定 ID 排序；无可靠时间的记录排在最前，不用于按时点回放。"""
    return sorted(cases, key=lambda case: (case.occurred_at or "", case.case_id))


def dedupe_cases(cases: Iterable[BusinessCase]) -> list[BusinessCase]:
    """每个业务事件只保留一个当前版本；同一 ID 出现不同版本说明来源不唯一。"""
    unique: dict[str, BusinessCase] = {}
    for case in cases:
        current = unique.get(case.case_id)
        if current is not None and current.version != case.version:
            raise DuplicateCase(case.case_id)
        unique[case.case_id] = current or case
    return sort_cases(unique.values())


@dataclass(frozen=True)
class SourceSnapshot:
    """一次完整的来源读取。

    ``status`` 为 ``incomplete`` 时案例清单不可信，调用方不得据此归纳或发布。
    ``excluded`` 是排除原因计数，不含具体记录内容。
    """

    status: str
    cases: tuple[BusinessCase, ...]
    excluded: dict[str, int]
    read_at: str
    error: str | None = None

    @classmethod
    def ok(cls, cases: Iterable[BusinessCase], excluded: dict[str, int] | None = None) -> "SourceSnapshot":
        return cls(SOURCE_OK, tuple(dedupe_cases(cases)), dict(excluded or {}), utc_now_iso())

    @classmethod
    def incomplete(cls, error: str, *, cases: Iterable[BusinessCase] = (), excluded: dict[str, int] | None = None) -> "SourceSnapshot":
        return cls(SOURCE_INCOMPLETE, tuple(cases), dict(excluded or {}), utc_now_iso(), error=str(error)[:300])

    @property
    def is_ok(self) -> bool:
        return self.status == SOURCE_OK


class BusinessCaseSource(ABC):
    """项目注册的案例来源。

    ``key`` 是任务配置引用的来源标识；``task_ids`` 是本来源能服务的定时任务，
    构成任务归属的硬边界——同一来源也不能让未声明的任务读取案例。``experience_types``
    是来源有能力支持的经验类型，与每例自身的资格再取交集。
    """

    key: ClassVar[str]
    task_ids: ClassVar[frozenset[str]] = frozenset()
    experience_types: ClassVar[frozenset[str]] = frozenset({KNOWN_EXPERIENCE_TYPES[0]})

    def serves(self, task_id: str) -> bool:
        return str(task_id) in self.task_ids

    @abstractmethod
    def list_cases(self, task: "ScheduledTask") -> SourceSnapshot:
        """读取本任务全部合格案例的当前版本清单，覆盖更正、删除与失去资格的记录。"""

    def verify_references(self, task: "ScheduledTask", references: Iterable[dict[str, str]]) -> dict[str, str]:
        """按任务批量核对引用的有效版本；来源不可读时抛错，由调用方整段不注入。"""
        wanted = {str(ref["case_id"]): str(ref["version"]) for ref in references}
        if not wanted:
            return {}
        snapshot = self.list_cases(task)
        if not snapshot.is_ok:
            raise SourceUnavailable(snapshot.error or "source incomplete")
        current = {case.case_id: case for case in snapshot.cases}
        outcome: dict[str, str] = {}
        for case_id, version in wanted.items():
            latest = current.get(case_id)
            if latest is None:
                outcome[case_id] = REFERENCE_MISSING
            elif latest.version == version:
                outcome[case_id] = REFERENCE_VALID
            else:
                outcome[case_id] = REFERENCE_CHANGED
        return outcome

    def current_case_ids(self, task: "ScheduledTask", event: "TaskEvent | None") -> frozenset[str]:
        """当前执行对应的案例（含被并入本案例的旧 ID）；这些案例的经验不得回灌本次执行。"""
        return frozenset()


def case_fields() -> tuple[str, ...]:
    return tuple(item.name for item in fields(BusinessCase))

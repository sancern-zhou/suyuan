"""线索分组（方案第 3 节第 1 步）：把一个事件的已登记线索整理成检索输入。

只用登记字段：线索标签的 ``tag_source`` / ``tag_name``（平台规则类型）、``tag_id``、
``tag_start_time`` / ``tag_end_time``，以及规则线索自带的结构化因子（证据记录的 ``pollutant``
字段；没有证据记录时取 ``tag_object`` 的首词，且必须是封闭因子集里的代码）。告警正文不参与
分组。从正文提取的因子只能作为诊断提示由调用方传入（``factor_hint``），按每条线索的因子组合
记进未定线索的备注，供影子报告衡量「如果放开正文提取会多出多少命中」，不参与匹配。

同日不同异常不强行合因：一种规则的一个因子是一个组；其他组的现象只在其时间窗与本组重叠时
作为「伴随现象」带入。合规线索（工单、质控记录、门禁、偏差告警）只计数，不进检索组。
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.services.jiangsu_fault_reason_graph.mapping import PhenomenonMap, normalize_factor
from app.services.jiangsu_fault_reason_graph.retrieve import ClueGroup

SINGLE_FACTOR = "single_factor"   # 事件的全部线索都是同一规则同一因子时才能认定单因子


@dataclass(frozen=True, slots=True)
class ClueNote:
    """一批没进入任何检索组的线索，以及原因。"""

    rule: str
    status: str                 # 映射结果：unresolved / out_of_scope / excluded / unmapped
    count: int                  # 线索条数
    factor: str | None = None
    reason: str = ""
    hint_patterns: dict[str, int] = field(default_factory=dict)   # 仅诊断：正文提示的因子组合 → 线索条数

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule, "status": self.status, "count": self.count, "factor": self.factor,
            "reason": self.reason, "hint_patterns": dict(self.hint_patterns),
        }


@dataclass(frozen=True, slots=True)
class Grouping:
    groups: tuple[ClueGroup, ...]
    notes: tuple[ClueNote, ...]
    clue_tags: int              # 平台与规则线索条数
    compliance_tags: int        # 合规线索条数（只计数）

    def to_dict(self) -> dict[str, Any]:
        return {
            "clue_tags": self.clue_tags, "compliance_tags": self.compliance_tags,
            "group_count": len(self.groups),
            "groups": [group.to_dict() for group in self.groups],
            "notes": [note.to_dict() for note in self.notes],
        }


def _is_compliance(tag: dict[str, Any]) -> bool:
    return tag.get("tag_category") == "合规" or tag.get("tag_source") == "合规记录"


def _parse_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError, AttributeError):
        return None
    return parsed if parsed.tzinfo else parsed.astimezone()


def _window(tags: list[dict[str, Any]]) -> tuple[datetime | None, datetime | None]:
    starts = [t for t in (_parse_time(tag.get("tag_start_time")) for tag in tags) if t is not None]
    ends = [t for t in (_parse_time(tag.get("tag_end_time") or tag.get("tag_start_time")) for tag in tags)
            if t is not None]
    return (min(starts) if starts else None), (max(ends) if ends else None)


def _overlaps(a: tuple[datetime | None, datetime | None], b: tuple[datetime | None, datetime | None]) -> bool:
    """时间窗重叠才算同时出现；任一端时间未知时不认定伴随（宁缺勿滥）。"""
    if a[0] is None or a[1] is None or b[0] is None or b[1] is None:
        return False
    return a[0] <= b[1] and b[0] <= a[1]


def _tag_factor(tag: dict[str, Any], pollutant_by_id: dict[str, str | None]) -> str | None:
    """线索的结构化因子：证据记录的 pollutant 字段优先，其次 tag_object 的首词。"""
    clue_id = str(tag.get("clue_id") or "")
    if clue_id in pollutant_by_id:
        return pollutant_by_id[clue_id]
    first = str(tag.get("tag_object") or "").split()[:1]
    return normalize_factor(first[0]) if first else None


def build_groups(
    event: dict[str, Any], mapping: PhenomenonMap, *,
    factor_hint: Callable[[dict[str, Any]], Iterable[str]] | None = None,
) -> Grouping:
    """事件 → 检索组。结果是确定的：同一事件内容返回相同的组与备注，与标签书写顺序无关。"""
    tags = [tag for tag in (event.get("clue_tags") or []) if isinstance(tag, dict)]
    clue_tags = [tag for tag in tags if not _is_compliance(tag)]
    evidence = event.get("evidence") if isinstance(event.get("evidence"), dict) else {}
    records = [*(evidence.get("alarms") or []), evidence.get("alarm")]
    pollutant_by_id: dict[str, str | None] = {}
    call_type_by_id: dict[str, str] = {}
    for record in records:
        if not isinstance(record, dict) or record.get("id") in (None, ""):
            continue
        key = str(record["id"])
        if record.get("pollutant") not in (None, ""):
            pollutant_by_id[key] = normalize_factor(record.get("pollutant"))
        if record.get("callType"):
            call_type_by_id[key] = str(record["callType"])

    buckets: dict[tuple[str, str | None], list[dict[str, Any]]] = {}
    for tag in clue_tags:
        rule = str(tag.get("tag_name") or "").strip()
        buckets.setdefault((rule, _tag_factor(tag, pollutant_by_id)), []).append(tag)

    prepared: list[tuple[ClueGroup, tuple[datetime | None, datetime | None]]] = []
    notes: dict[tuple[str, str, str | None], dict[str, Any]] = {}
    for (rule, factor), bucket in buckets.items():
        call_type = next((call_type_by_id[str(tag.get("clue_id"))] for tag in bucket
                          if str(tag.get("clue_id")) in call_type_by_id), None)
        resolution = mapping.resolve(rule, call_type=call_type, factor=factor)
        if not resolution.mapped:
            patterns: Counter = Counter()
            if resolution.status == "unresolved" and factor_hint is not None:
                for tag in bucket:
                    found = sorted({item for item in (normalize_factor(value) for value in factor_hint(tag)) if item})
                    patterns["+".join(found) or "none"] += 1
            key = (rule, resolution.status, factor)
            note = notes.setdefault(key, {"count": 0, "reason": resolution.reason, "patterns": Counter()})
            note["count"] += len(bucket)
            note["patterns"].update(patterns)
            continue
        refs = tuple(sorted({str(tag.get("tag_id")) for tag in bucket if tag.get("tag_id")}))
        scope = SINGLE_FACTOR if factor is not None and len(bucket) == len(clue_tags) else None
        prepared.append((
            ClueGroup(phenomena=(resolution.phenomenon,), refs=refs, factor=factor, device_model=None,
                      scope=scope, accompanies=(), conflicts=()),
            _window(bucket),
        ))
    prepared.sort(key=lambda item: (item[0].phenomena, item[0].factor or "", item[0].refs))
    groups: list[ClueGroup] = []
    for index, (group, window) in enumerate(prepared):
        accompanies = tuple(sorted({
            other.phenomena[0] for pos, (other, other_window) in enumerate(prepared)
            if pos != index and other.phenomena[0] != group.phenomena[0] and _overlaps(window, other_window)}))
        groups.append(ClueGroup(phenomena=group.phenomena, refs=group.refs, factor=group.factor,
                                device_model=None, scope=group.scope, accompanies=accompanies, conflicts=()))
    ordered_notes = tuple(
        ClueNote(rule=rule, status=status, count=note["count"], factor=factor, reason=note["reason"],
                 hint_patterns=dict(sorted(note["patterns"].items())))
        for (rule, status, factor), note in sorted(notes.items(), key=lambda item: (item[0][0], item[0][1], item[0][2] or "")))
    return Grouping(groups=tuple(groups), notes=ordered_notes,
                    clue_tags=len(clue_tags), compliance_tags=len(tags) - len(clue_tags))

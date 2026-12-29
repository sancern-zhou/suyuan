"""线索分组（方案第 3 节第 1 步）：把一个事件的已登记线索整理成检索输入。

只用登记字段与受控模板：线索标签的 ``tag_source`` / ``tag_name``（平台规则类型）、``tag_id``、
``tag_start_time`` / ``tag_end_time``，规则线索自带的结构化因子（证据记录的 ``pollutant``
字段；没有证据记录时取 ``tag_object`` 的首词，且必须是封闭因子集里的代码）。仪器参数类规则
（映射表登记了 ``param_template`` 的，如 ``仪器状态超上下限报警``）按受控模板
``instrument_parameter_v1`` 解析 ``tag_object`` 的因子、厂商、型号、参数与单位（见 mapping）。
告警正文不参与分组。从正文提取的因子只能作为诊断提示由调用方传入（``factor_hint``），按每条
线索的因子组合记进未定线索的备注，供影子报告衡量「如果放开正文提取会多出多少命中」，不参与
匹配。模板不匹配记「信息不足」，单位不在参数允许值内记「条件冲突」，都不退化成任何现象。

同日不同异常不强行合因：一种规则的一个因子（模板规则另加参数与型号）是一个组；其他组的现象
只在其时间窗与本组重叠时作为「伴随现象」带入。合规线索（工单、质控记录、门禁、偏差告警）只
计数，不进检索组。
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.services.jiangsu_alarm_identity import alarm_record_id
from app.services.jiangsu_fault_reason_graph.mapping import (
    PhenomenonMap,
    instrument_template_issue,
    normalize_factor,
    parse_instrument_parameter_alarm,
)
from app.services.jiangsu_fault_reason_graph.retrieve import ClueGroup

SINGLE_FACTOR = "single_factor"   # 事件的全部线索都是同一规则同一因子时才能认定单因子


@dataclass(frozen=True, slots=True)
class ClueNote:
    """一批没进入任何检索组的线索，以及原因。"""

    rule: str
    status: str                 # 映射结果：unresolved / out_of_scope / excluded / unmapped / info_missing / conflict
    count: int                  # 线索条数
    factor: str | None = None
    reason: str = ""
    hint_patterns: dict[str, int] = field(default_factory=dict)   # 仅诊断：正文提示的因子组合 → 线索条数
    refs: tuple[str, ...] = ()      # 这批线索的 tag_id（线索编号，保留以便回查原始告警）

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule, "status": self.status, "count": self.count, "factor": self.factor,
            "reason": self.reason, "hint_patterns": dict(self.hint_patterns), "refs": list(self.refs),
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
    clue_id = str(tag.get("clue_id", ""))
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
    pollutant_raw_by_id: dict[str, Any] = {}
    call_type_by_id: dict[str, str] = {}
    for record in records:
        key = alarm_record_id(record)
        if key is None:
            continue
        if record.get("pollutant") not in (None, ""):
            pollutant_raw_by_id[key] = record.get("pollutant")
            pollutant_by_id[key] = normalize_factor(record.get("pollutant"))
        if record.get("callType"):
            call_type_by_id[key] = str(record["callType"])

    def call_type_of(tag: dict[str, Any]) -> str | None:
        return call_type_by_id.get(str(tag.get("clue_id", "")))

    def reading(tag: dict[str, Any]):
        """一条线索的 (rule, factor, parameter, device_model, issue)；受控模板规则逐线索核对。

        因子来源优先级：结构化字段（证据记录 pollutant，先归一化别名）→ 登记模板 tag_object。
        结构化因子未知编码、模板因子未知编码、结构化与模板因子互相矛盾分别记不同原因；
        模板不匹配、单位不在允许值、数值与方向明确矛盾也各记原因。问题只落在出问题的线索上。
        """
        rule = str(tag.get("tag_name") or "").strip()
        call_type = call_type_of(tag)
        template = mapping.template_for(rule, call_type=call_type)
        if not template:
            return rule, _tag_factor(tag, pollutant_by_id), None, None, None
        parsed = parse_instrument_parameter_alarm(tag.get("tag_object"))
        if parsed is None:
            return rule, None, None, None, ("info_missing", f"仪器告警模板不匹配（{template}）")
        raw_pollutant = pollutant_raw_by_id.get(str(tag.get("clue_id", "")))
        template_factor = normalize_factor(parsed.factor)
        factor: str | None = None
        issue: tuple[str, str] | None = None
        if raw_pollutant not in (None, ""):
            structured = normalize_factor(raw_pollutant)
            if structured is None:
                issue = ("info_missing", f"结构化因子编码未知：{str(raw_pollutant)!r}（证据记录 pollutant）")
            elif template_factor is None:
                issue = ("info_missing", f"模板因子编码未知：{parsed.factor!r}（tag_object 模板）")
                factor = structured
            elif template_factor != structured:
                issue = ("conflict", f"结构化因子 {structured} 与模板因子 {template_factor} 冲突"
                                     f"（证据记录 pollutant / tag_object 模板）")
                factor = structured
            else:
                factor = structured
        else:
            factor = template_factor
        if issue is None:
            allowed = mapping.units_for(rule, call_type=call_type, parameter=parsed.parameter)
            if allowed and parsed.unit.strip().lower() not in allowed:
                issue = ("conflict", f"参数 {parsed.parameter} 的单位 {parsed.unit!r} 不在允许范围（tag_object 模板）")
        if issue is None:
            issue = instrument_template_issue(parsed)
        return rule, factor, parsed.parameter, parsed.device_model, issue

    # 分组键：普通规则（规则，因子）；受控模板规则（规则，因子，参数，型号，模板问题）。
    buckets: dict[tuple, list[dict[str, Any]]] = {}
    for tag in clue_tags:
        rule, factor, parameter, model, issue = reading(tag)
        buckets.setdefault((rule, factor, parameter, model, issue), []).append(tag)

    prepared: list[tuple[ClueGroup, tuple[datetime | None, datetime | None]]] = []
    notes: dict[tuple[str, str, str | None, str | None, str], dict[str, Any]] = {}
    for (rule, factor, parameter, model, issue), bucket in buckets.items():
        call_type = next((call_type_of(tag) for tag in bucket if call_type_of(tag)), None)
        resolution = mapping.resolve(rule, call_type=call_type, factor=factor,
                                     parameter=parameter, template_issue=issue)
        if not resolution.mapped:
            patterns: Counter = Counter()
            if resolution.status == "unresolved" and factor_hint is not None:
                for tag in bucket:
                    found = sorted({item for item in (normalize_factor(value) for value in factor_hint(tag)) if item})
                    patterns["+".join(found) or "none"] += 1
            reason = resolution.reason
            if parameter and resolution.reason in {"该参数未登记现象", "该因子的此参数未登记现象"}:
                reason = f"{resolution.reason}（{parameter}）"
            key = (rule, resolution.status, factor, parameter, reason)
            note = notes.setdefault(key, {"count": 0, "patterns": Counter(), "refs": set()})
            note["count"] += len(bucket)
            note["patterns"].update(patterns)
            note["refs"].update(str(tag.get("tag_id")) for tag in bucket if tag.get("tag_id"))
            continue
        refs = tuple(sorted({str(tag.get("tag_id")) for tag in bucket if tag.get("tag_id")}))
        scope = SINGLE_FACTOR if factor is not None and len(bucket) == len(clue_tags) else None
        prepared.append((
            ClueGroup(phenomena=(resolution.phenomenon,), refs=refs, factor=factor, device_model=model,
                      scope=scope, accompanies=(), conflicts=()),
            _window(bucket),
        ))
    prepared.sort(key=lambda item: (item[0].phenomena, item[0].factor or "", item[0].device_model or "",
                                    item[0].refs))
    groups: list[ClueGroup] = []
    for index, (group, window) in enumerate(prepared):
        accompanies = tuple(sorted({
            other.phenomena[0] for pos, (other, other_window) in enumerate(prepared)
            if pos != index and other.phenomena[0] != group.phenomena[0] and _overlaps(window, other_window)}))
        groups.append(ClueGroup(phenomena=group.phenomena, refs=group.refs, factor=group.factor,
                                device_model=group.device_model, scope=group.scope,
                                accompanies=accompanies, conflicts=()))
    ordered_notes = tuple(
        ClueNote(rule=rule, status=status, count=note["count"], factor=factor, reason=reason,
                 hint_patterns=dict(sorted(note["patterns"].items())), refs=tuple(sorted(note["refs"])))
        for (rule, status, factor, _parameter, reason), note in sorted(
            notes.items(), key=lambda item: (item[0][0], item[0][1], item[0][2] or "", item[0][3] or "", item[0][4]))
    )
    return Grouping(groups=tuple(groups), notes=ordered_notes,
                    clue_tags=len(clue_tags), compliance_tags=len(tags) - len(clue_tags))

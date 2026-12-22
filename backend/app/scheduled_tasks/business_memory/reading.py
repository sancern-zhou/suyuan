"""受控读取：active 模式只读已批准的快照，注入前按任务批量核对引用版本。

off 停止生成和注入；shadow 只生成候选。来源更正或撤回不等下一次整合：任一引用的
版本变化即跳过该条，核验本身失败则本轮整段不注入并记录原因，继续本案研判。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import structlog

from ..models.task import BusinessMemoryMode
from .contracts import REFERENCE_VALID
from .induction import EXPERIENCE_LABELS, looks_like_instruction
from .registry import resolve_task_source
from .storage import BusinessMemoryStorage

logger = structlog.get_logger()

SECTION_TITLE = "## 历史业务经验（仅供查漏，不是当前事件事实）"
_USAGE_NOTE = (
    "使用要求：以上经验来自本任务已发布的业务记忆，只用于发现可能遗漏的核查项，"
    "不作为当前事件的事实或证据，不得覆盖 Skill、人工纠正与本案证据，不得据此直接给出结论。"
    "来源 ID 仅供追溯。"
)


@dataclass
class BusinessMemoryRead:
    section: str | None
    audit: dict[str, Any]


def render_entry(entry: dict[str, Any]) -> str:
    applies = "；".join(f"{key}：{value}" for key, value in (entry.get("applies_to") or {}).items())
    lines = [f"### {entry.get('label') or EXPERIENCE_LABELS.get(entry.get('type'), '经验')}｜{entry.get('check_hint', '')}"]
    if applies:
        lines.append(f"- 适用条件：{applies}")
    if entry.get("limitations"):
        lines.append(f"- 限制：{entry['limitations']}")
    support = ", ".join(ref.get("case_id", "") for ref in entry.get("support") or [])
    counter = entry.get("counter") or []
    lines.append(f"- 依据：{entry.get('support_count', len(entry.get('support') or []))} 个独立来源支持（{support}）")
    if counter:
        lines.append(f"- 反例：{entry.get('counter_count', len(counter))} 个（"
                     + ", ".join(ref.get("case_id", "") for ref in counter) + "）")
    return "\n".join(lines)


def _entry_refs(entry: dict[str, Any]) -> list[dict[str, str]]:
    refs: list[dict[str, str]] = []
    for key in ("support", "counter", "different_outcome"):
        for ref in entry.get(key) or []:
            if isinstance(ref, dict) and ref.get("case_id") and ref.get("version"):
                refs.append({"case_id": str(ref["case_id"]), "version": str(ref["version"])})
    return refs


def read_business_memory(
    task: Any,
    event: Any = None,
    *,
    storage: BusinessMemoryStorage | None = None,
    source: Any = None,
) -> BusinessMemoryRead:
    """同步读取，调用方放在线程里执行。返回注入段与审计字段，永不抛给执行流程。"""
    mode = task.business_memory.mode
    audit: dict[str, Any] = {
        "task_id": task.task_id, "mode": str(mode.value), "version": None,
        "injected_entries": 0, "chars": 0, "skipped": {}, "reason": None,
    }

    def done(section: str | None, reason: str) -> BusinessMemoryRead:
        audit["reason"] = reason
        return BusinessMemoryRead(section, audit)

    if mode != BusinessMemoryMode.ACTIVE:
        return done(None, "mode_off" if mode == BusinessMemoryMode.OFF else "shadow_not_injected")
    try:
        store = storage or BusinessMemoryStorage(task)
        source = source or resolve_task_source(task)
        if source is None:
            return done(None, "source_unregistered")
        snapshot = store.read_published()
        if snapshot is None:
            return done(None, "nothing_published")
        if snapshot.get("source") != source.key:
            return done(None, "source_changed")
        audit["version"] = snapshot.get("version")
        entries = [item for item in snapshot.get("entries") or [] if isinstance(item, dict)]
        if not entries:
            return done(None, "no_entries")
        references: dict[str, str] = {}
        for entry in entries:
            for ref in _entry_refs(entry):
                references[ref["case_id"]] = ref["version"]
        try:
            validity = source.verify_references(
                task, [{"case_id": key, "version": value} for key, value in references.items()]
            )
            current = source.current_case_ids(task, event)
        except Exception as error:  # noqa: BLE001 - 核验失败整段不注入
            logger.warning(
                "scheduled_task_business_memory_verification_failed",
                task_id=task.task_id, version=audit["version"], error=f"{type(error).__name__}: {str(error)[:160]}",
            )
            return done(None, "verification_failed")

        header = f"{SECTION_TITLE}\n版本：v{audit['version']}（{str(snapshot.get('generated_at') or '')[:10]} 生成，已经人工批准发布）"
        budget = int(task.business_memory.memory_char_budget)
        base = len(header) + len(_USAGE_NOTE) + 4
        blocks: list[str] = []
        used = base
        for entry in entries:
            refs = _entry_refs(entry)
            if entry.get("type") not in source.experience_types:
                reason = "type_not_allowed"
            elif not refs or any(validity.get(ref["case_id"]) != REFERENCE_VALID for ref in refs):
                reason = "reference_invalid"
            elif any(ref["case_id"] in current for ref in refs):
                reason = "references_current_case"
            elif looks_like_instruction(str(entry.get("check_hint") or "")):
                reason = "instruction_like_text"
            else:
                reason = None
            if reason is None:
                text = render_entry(entry)
                # 按完整条目装入：装不下的整条跳过，不截半条，也不丢适用条件与限制。
                if used + len(text) + 2 > budget:
                    reason = "over_budget"
                else:
                    blocks.append(text)
                    used += len(text) + 2
            if reason:
                audit["skipped"][reason] = audit["skipped"].get(reason, 0) + 1
        if not blocks:
            return done(None, "no_injectable_entries")
        section = "\n\n".join([header, *blocks, _USAGE_NOTE])
        audit["injected_entries"] = len(blocks)
        audit["chars"] = len(section)
        return BusinessMemoryRead(section, audit)
    except Exception as error:  # noqa: BLE001 - 读取故障不得中断任务执行
        logger.warning(
            "scheduled_task_business_memory_read_failed",
            task_id=task.task_id, error=f"{type(error).__name__}: {str(error)[:160]}",
        )
        return done(None, "read_failed")

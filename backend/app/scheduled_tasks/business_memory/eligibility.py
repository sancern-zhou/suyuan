"""案例资格与归纳资格。

业务事实以权威业务记录为准。形成案例和允许归纳是两次独立判断，都由代码按下表
校验，不交给模型猜测：

| 来源状态                       | 形成案例 | 可用于归纳                       |
| ------------------------------ | -------- | -------------------------------- |
| 仅归档，未核实原因             | 是       | 不支持任何经验（只作情境与反例） |
| 有现场工单结论                 | 是       | 仅核查提示；不推断处置有效       |
| 明确核实了根因 / 修复效果      | 是       | 另支持对应已核实字段的经验类型   |
| 归档与现场结论均无             | 否       | 否                               |
| 冲突未解（撤回、改判未落定）   | 是       | 保留争议，停止支持任何经验       |

AI 完成、重试、审核退回、派单和空完结通知不进入本模块：来源适配器不得为它们
产生案例记录。
"""

from __future__ import annotations

from typing import Any, Iterable

EXPERIENCE_CHECK_HINT = "check_hint"
EXPERIENCE_ROOT_CAUSE = "root_cause"
EXPERIENCE_HANDLING_EFFECT = "handling_effect"

KNOWN_EXPERIENCE_TYPES = (EXPERIENCE_CHECK_HINT, EXPERIENCE_ROOT_CAUSE, EXPERIENCE_HANDLING_EFFECT)

# 已核实事实里对应经验类型的开关字段：只有来源明确核实为真的字段才能放开对应类型。
_VERIFIED_FIELD_BY_TYPE = {
    EXPERIENCE_ROOT_CAUSE: "root_cause_verified",
    EXPERIENCE_HANDLING_EFFECT: "handling_effect_verified",
}

# 排除原因：来源适配器按这些键计数，整合日志原样输出，不写具体记录内容。
REASON_NOT_QUALIFIED = "not_qualified"
REASON_NO_OWNERSHIP = "no_task_ownership"
REASON_DISPUTED = "disputed"


def is_case(*, archived: bool, field_conclusion: bool) -> bool:
    """归档与有效现场结论任一成立即形成一例；两项均失效即不再是案例。"""
    return bool(archived) or bool(field_conclusion)


def supported_experience_types(
    *,
    archived: bool,
    field_conclusion: bool,
    disputed: bool,
    verified_facts: dict[str, Any] | None,
    allowed_types: Iterable[str] | None = None,
) -> tuple[str, ...]:
    """本案例可以直接支持的经验类型，已与来源声明的能力取交集。

    仅归档不支持任何经验；有现场结论只支持核查提示；根因规律与处置效果分别
    要求来源明确核实了对应字段。冲突未解时不支持任何经验。
    """
    allowed = tuple(KNOWN_EXPERIENCE_TYPES) if allowed_types is None else tuple(allowed_types)
    if disputed:
        return ()
    earned: set[str] = set()
    if field_conclusion:
        earned.add(EXPERIENCE_CHECK_HINT)
        facts = verified_facts or {}
        for experience_type, flag in _VERIFIED_FIELD_BY_TYPE.items():
            if facts.get(flag) is True:
                earned.add(experience_type)
    return tuple(item for item in allowed if item in earned)

"""审核决策写入前的通用校验接口，异常阻断决策。"""
from typing import Callable, List

_decision_validators: List[Callable[..., None]] = []


def register_decision_validator(fn: Callable[..., None]) -> None:
    if fn not in _decision_validators:
        _decision_validators.append(fn)


def validate_review_decision(record: dict, decision: dict) -> None:
    for fn in list(_decision_validators):
        fn(record, decision)

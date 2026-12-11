"""Coercion for model-supplied tool arguments.

LLM tool calls are JSON, but adapters and streaming assemblements can deliver
flag values as strings (``"false"``) and object parameters as JSON text. Naive
``bool("false")`` is True and ``{}.get`` on a string raises, so both need
explicit coercion at the boundary where intent is read.
"""
from __future__ import annotations

import json
from typing import Any, Mapping

_TRUTHY_STRINGS = {"1", "true", "yes", "on"}


def coerce_bool_flag(value: Any, *, default: bool) -> bool:
    """Interpret a run-in-background style flag without string-truthiness traps.

    ``bool("false")`` is True, yet historical traces show models sending the
    JSON string form; the string must be read as its own meaning, not as
    "some non-empty string is on".
    """
    if value is None:
        return bool(default)
    if isinstance(value, str):
        return value.strip().lower() in _TRUTHY_STRINGS
    return bool(value)


def coerce_json_object(value: Any) -> Mapping[str, Any] | None:
    """Parse an object parameter that arrived as JSON text.

    Returns the parsed mapping, the original mapping untouched, or None when
    the value is neither (including JSON text that does not decode to an
    object — the caller keeps its own "invalid argument" path).
    """
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def coerce_number(value: Any) -> Any:
    """Interpret a numeric parameter that arrived as numeric text.

    Historical traces show models sending ``"180"`` for ``wait_seconds`` and
    ``"20000"`` for ``limit``; a strict type check then rejects the call as
    "须为数字". Values that do not read as a number come back untouched so the
    caller keeps its own validation message.
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return value
        return int(number) if number.is_integer() else number
    return value


def coerce_json_value(value: Any) -> Any:
    """Parse a container (object or array) parameter that arrived as JSON text.

    Only text that visibly opens a JSON container is parsed, so a plain string
    such as ``"2026"`` stays a string instead of turning into a number. Text
    that does not decode comes back untouched for the caller's own validation.
    """
    if isinstance(value, str) and value.lstrip()[:1] in ("{", "["):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value

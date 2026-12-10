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

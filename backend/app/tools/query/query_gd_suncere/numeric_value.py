import math
import re

_NUMBER = r"([+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+))\s*(?:\(([^()]*)\))?"
_MISSING_TEXT = frozenset(("", "-", "\u2014"))


def parse_value(value: object) -> tuple[float | None, str | None, str]:
    """Return (number, annotation, status) for a measurement.

    status is "valid", "missing" (None, blank, "-", em dash or the -99
    sentinel) or "invalid" (bool, nonfinite number, other object, bad text).
    """
    if value is None:
        return None, None, "missing"
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None, None, "invalid"
    annotation = None
    if isinstance(value, str):
        text = value.strip()
        match = re.fullmatch(_NUMBER, text)
        if match is None:
            return None, None, "missing" if text in _MISSING_TEXT else "invalid"
        number, annotation = float(match[1]), match[2]
        if annotation is not None:
            annotation = annotation.strip()
            if not annotation:
                return None, None, "invalid"
    else:
        try:
            number = float(value)
        except OverflowError:
            return None, None, "invalid"
    if not math.isfinite(number):
        return None, None, "invalid"
    if number == -99:
        return None, None, "missing"
    return number, annotation, "valid"

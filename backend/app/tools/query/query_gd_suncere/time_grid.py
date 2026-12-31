"""Grid completeness check: which (code, timestamp) slots of an inclusive local range are missing."""
from datetime import datetime


def _parse(value: object) -> datetime | None:
    """Parse a naive local ISO stamp (YYYY-MM-DD, optionally 'T'/' ' + time); None if invalid."""
    if not isinstance(value, str) or len(value) < 10 or value[4] != "-" or value[7] != "-":
        return None
    if len(value) > 10 and value[10] not in "T ":
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return None if stamp.tzinfo is not None else stamp


def _slot(value: object, hourly: bool) -> int | None:
    """Grid index of a valid stamp lying on the grid (exact hour when hourly); None otherwise."""
    stamp = _parse(value)
    if stamp is None or (hourly and (stamp.minute or stamp.second or stamp.microsecond)):
        return None
    return stamp.toordinal() * 24 + stamp.hour if hourly else stamp.toordinal()


def _bound(value: object, hourly: bool, name: str) -> int:
    slot = _slot(value, hourly)
    if slot is None:
        raise ValueError(f"{name} 时间无效，请使用本地日期时间，小时查询须整点")
    return slot


def check_grid(
    expected: list[str],
    pairs: list[tuple[str, str]],
    start: str,
    end: str,
    hourly: bool,
) -> dict:
    """Count unique observed, missing, duplicate, unexpected and invalid rows against the grid.

    The grid is the inclusive slot range [start, end]: one slot per calendar day, or per
    exact hour when ``hourly``.  It is never materialised; completeness is derived from
    slot counts.
    """
    lo, hi = _bound(start, hourly, "start"), _bound(end, hourly, "end")
    if hi < lo:
        raise ValueError("开始时间晚于结束时间")

    seen: dict[str, set[int]] = {code: set() for code in expected}  # requested codes -> unique in-range slots
    duplicates = unexpected = invalid = 0
    for code, stamp in pairs:
        slot = _slot(stamp, hourly)
        if slot is None:
            invalid += 1
        elif code not in seen or not lo <= slot <= hi:
            unexpected += 1
        elif slot in seen[code]:
            duplicates += 1
        else:
            seen[code].add(slot)

    total = hi - lo + 1
    missing = {code: total - len(slots) for code, slots in seen.items() if len(slots) < total}
    return {
        "expected_slots": total * len(seen),
        "observed_slots": sum(map(len, seen.values())),
        "missing_by_code": missing,
        "duplicate_count": duplicates,
        "unexpected_count": unexpected,
        "invalid_count": invalid,
    }

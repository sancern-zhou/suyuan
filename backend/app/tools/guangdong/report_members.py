from collections import Counter


def audit_members(expected: list[str], actual: list[str | None]) -> dict:
    """Pure membership audit of canonical ids: expected set vs observed rows."""
    wanted: set[str] = set()
    for entry in expected:
        if not isinstance(entry, str) or not entry.strip():
            raise ValueError(f"expected entry must be a non-blank string: {entry!r}")
        if entry in wanted:
            raise ValueError(f"repeated expected entry: {entry!r}")
        wanted.add(entry)

    counts: Counter[str] = Counter()
    unidentified_count = 0
    for row in actual:
        if isinstance(row, str) and row.strip():
            counts[row] += 1
        else:
            unidentified_count += 1

    present = set(counts)
    matched = wanted & present
    missing = sorted(wanted - present)
    unexpected = sorted(present - wanted)
    duplicates = sorted(key for key, n in counts.items() if n > 1)
    complete = (
        bool(wanted)
        and not missing
        and not unexpected
        and not duplicates
        and unidentified_count == 0
    )

    return {
        "expected_count": len(wanted),
        "matched_count": len(matched),
        "missing": missing,
        "unexpected": unexpected,
        "duplicates": duplicates,
        "unidentified_count": unidentified_count,
        "complete": complete,
    }

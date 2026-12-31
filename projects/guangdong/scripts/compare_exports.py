#!/usr/bin/env python3
"""Offline reconciliation of two JSON exports (arrays of flat rows)."""
import argparse
import json
import sys
from decimal import Decimal, InvalidOperation

MISSING = ("", "-", "—", "--")

class InputError(ValueError):
    """Raised when an export or the requested columns are invalid."""

def _missing(value):
    return value is None or isinstance(value, str) and value.strip() in MISSING

def _number(value):
    """Return value as a finite Decimal, or None when it is missing."""
    if _missing(value):
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise InputError("non-numeric value") from None
    if not number.is_finite():
        raise InputError("non-finite value")
    return number

def _index(rows, keys, fields):
    """Validate one export and map each row's key tuple to its metric values."""
    if not isinstance(rows, (list, tuple)) or not rows:
        raise InputError("empty or malformed export")
    index = {}
    for row in rows:
        if not isinstance(row, dict) or any(name not in row for name in keys + fields):
            raise InputError("missing field")
        key = tuple(row[name] for name in keys)
        if any(_missing(p) or not isinstance(p, str) for p in key) or key in index:
            raise InputError("empty or duplicate key")
        index[key] = tuple(_number(row[name]) for name in fields)
    return index

def reconcile(left, right, keys, fields):
    """Pure comparison of two arrays of flat rows; returns aggregate counts only."""
    keys, fields = list(keys), list(fields)
    if not keys or not fields or set(keys).intersection(fields) or any(not isinstance(n, str) or not n.strip() for n in keys + fields):
        raise InputError("invalid columns")
    keys, fields = list(dict.fromkeys(keys)), list(dict.fromkeys(fields))
    ref, cand = _index(left, keys, fields), _index(right, keys, fields)
    mismatch, unverified = dict.fromkeys(fields, 0), dict.fromkeys(fields, 0)
    shared = ref.keys() & cand.keys()
    for key in shared:
        for name, a, b in zip(fields, ref[key], cand[key]):
            if a is None and b is None:
                unverified[name] += 1
            elif a != b:
                mismatch[name] += 1
    return {"missing_rows": len(ref.keys() - cand.keys()), "extra_rows": len(cand.keys() - ref.keys()),
            "matched_rows": len(shared), "per_field_mismatch": mismatch, "per_field_unverified": unverified}

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "error: invalid arguments\n")

def _load(path):
    with open(path, encoding="utf-8-sig") as handle:
        return json.load(handle, parse_float=Decimal)

def main(argv=None):
    parser = _Parser(prog="compare_exports.py", description="Reconcile two JSON exports into aggregate counts.")
    parser.add_argument("reference")
    parser.add_argument("candidate")
    parser.add_argument("--keys", nargs="+", required=True)
    parser.add_argument("--fields", nargs="+", required=True)
    args = parser.parse_args(argv)
    try:
        result = reconcile(_load(args.reference), _load(args.candidate), args.keys, args.fields)
    except (OSError, ValueError, TypeError):
        print("error: invalid input", file=sys.stderr)
        return 2
    print(json.dumps(result))
    counts = [result["missing_rows"], result["extra_rows"], *result["per_field_mismatch"].values(), *result["per_field_unverified"].values()]
    return 1 if any(counts) else 0

if __name__ == "__main__":
    sys.exit(main())

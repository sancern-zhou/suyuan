# -*- coding: utf-8 -*-
"""Shared, fail-closed loader for generated/access_policy.json.

The registry is maintained by people; the JSON is its deterministic compiled
artifact.  Sync, fallback-contract and DQ code must use this module instead of
inferring retention from table names, row counts or the runtime sync config.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import NoReturn

SYNC_DIR = Path(__file__).resolve().parent
POLICY_PATH = SYNC_DIR / "generated" / "access_policy.json"
VALID_POLICIES = {
    "source_only",
    "hybrid",
    "local_derived",
    "local_dimension",
    "observation_history",
}
KEEP_SYNC_POLICIES = VALID_POLICIES - {"source_only"}
SOURCE_QUERY_POLICIES = {"source_only", "hybrid"}


def fail(message: str) -> NoReturn:
    print("ERROR:", message, file=sys.stderr)
    raise SystemExit(2)


def load_access_policy() -> dict:
    """Load the compiled policy, refusing missing or malformed artifacts."""
    if not POLICY_PATH.is_file():
        fail(
            "generated/access_policy.json is missing; run gen_access_policy.py "
            "before any sync. Missing policy never means 'skip' or 'allow'."
        )
    try:
        policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(f"cannot read generated/access_policy.json: {exc}")
    tables = policy.get("tables")
    if not isinstance(tables, dict) or not tables:
        fail("generated/access_policy.json has no tables mapping")
    for name, entry in tables.items():
        if not isinstance(entry, dict) or entry.get("policy") not in VALID_POLICIES:
            fail(f"invalid access policy entry: {name}")
    return policy


def table_entry(policy: dict, ods_table: str) -> dict:
    """Return one entry or fail closed; an unknown table is never skippable."""
    name = ods_table.strip().lower()
    entry = policy.get("tables", {}).get(name)
    if entry is None:
        fail(
            f"{ods_table} is not registered in the access policy; add an explicit "
            "entry to datasets/_source_table_registry.yaml and regenerate"
        )
    return entry


def policy_of(policy: dict, ods_table: str) -> str | None:
    entry = policy.get("tables", {}).get(ods_table.strip().lower())
    return entry.get("policy") if entry else None


def source_table_of(policy: dict, ods_table: str) -> str | None:
    entry = policy.get("tables", {}).get(ods_table.strip().lower())
    return entry.get("source_table") if entry else None


def require_sync_allowed(table: str, policy: dict | None = None) -> dict:
    """Fail before opening a DB/API connection when a table may not sync."""
    entry = table_entry(policy or load_access_policy(), table)
    if not entry.get("sync_required"):
        fail(f"{table} is not a synchronized ODS table (driver={entry.get('sync_driver')})")
    if entry["policy"] == "source_only":
        fail(
            f"{table} is source_only: raw facts are queried through "
            "execute_ops_sql_query; local writes are disabled"
        )
    return entry


def kept_sync_tables(policy: dict) -> list[str]:
    return list(policy.get("kept_sync", []))


def source_only_tables(policy: dict) -> list[str]:
    return list(policy.get("source_only", []))


def source_query_whitelist(policy: dict) -> list[str]:
    """ODS logical names whose original facts belong to source-direct query."""
    return list(policy.get("source_query_whitelist", []))

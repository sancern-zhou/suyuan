# -*- coding: utf-8 -*-
"""Maintenance-window physical cleanup and bounded, atomic source_only rollback.

DEFAULT IS DRY-RUN.  No credential is loaded and no connection is opened unless
--apply AND an explicit JSON confirmation file are both supplied.  This task's
validation invokes only the default dry-run.

Cleanup safeguards:
  * exact policy_revision + exact reviewed source_only table set + expiry;
  * no shards, marts, Cube objects, hybrid/local_* or observation_history;
  * save a bounded business-key manifest for later source-delete reconciliation;
  * DROP without CASCADE in one transaction; never touch jiangsu_sync audit/DQ.

Rollback safeguards (not a vague full reload):
  * every table has an explicit time_field, window_start and window_end;
  * rebuild into jiangsu_ods_rollback.<table>__<window>, never in-place;
  * compare old/local or cleanup-manifest keys against current source keys and
    require an exact approved_source_deletions list;
  * atomically rename the old table to a preserved backup and switch staging;
  * preserve audit/DQ and write maintenance + watermark evidence.

After rollback, deliberately review and change the registry entries to hybrid,
regenerate all artifacts, and re-add the named tables to sync_daily_full and
sync_daily_check before resuming those schedules.  The script never silently
changes policy or restarts/deploys anything.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import re
import sys
import uuid
from pathlib import Path

SYNC_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SYNC_DIR))

from access_policy_loader import load_access_policy  # noqa: E402

IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]*$")
WINDOW_RE = re.compile(r"^[a-z0-9][a-z0-9_]{3,15}$")
ALLOWED_DQ_TABLES = {
    "jiangsu_sync.sync_log",
    "jiangsu_sync.query_audit",
    "jiangsu_sync.dq_results",
    "jiangsu_sync.maintenance_audit",
}


def _q(name: str) -> str:
    if not IDENTIFIER_RE.fullmatch(name):
        raise ValueError(f"unsafe identifier: {name!r}")
    return '"' + name + '"'


def _parse_time(value: str, label: str) -> dt.datetime:
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise SystemExit(f"invalid {label}: {value!r}") from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return parsed


def _load_json(path: str) -> dict:
    try:
        data = Path(path).read_text(encoding="utf-8-sig")
        parsed = json.loads(data)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"confirmation file is unreadable/invalid: {exc}") from exc
    if not isinstance(parsed, dict):
        raise SystemExit("confirmation file must contain a JSON object")
    return parsed


def _selected_policy(operation: str, confirmation: dict) -> tuple[dict, list[dict]]:
    policy = load_access_policy()
    required = {
        "operation": operation,
        "policy_revision": policy["policy_revision"],
        "target_policy": "hybrid" if operation == "source_only_rollback" else None,
    }
    for key, expected in required.items():
        if expected is not None and confirmation.get(key) != expected:
            raise SystemExit(f"confirmation {key} must be {expected!r}")
    if confirmation.get("preserve_audit_dq") is not True:
        raise SystemExit("confirmation preserve_audit_dq=true is required")
    if operation == "source_only_rollback" and confirmation.get("atomic_switch") is not True:
        raise SystemExit("rollback confirmation atomic_switch=true is required")
    if operation == "source_only_cleanup" and confirmation.get("source_query_verified") is not True:
        raise SystemExit("cleanup requires explicit source_query_verified=true evidence")
    if not str(confirmation.get("window_id") or "") or not WINDOW_RE.fullmatch(confirmation["window_id"]):
        raise SystemExit("window_id must be 4-16 lowercase alphanumeric/underscore characters")
    if not str(confirmation.get("approved_by") or "").strip():
        raise SystemExit("approved_by is required")
    expires = _parse_time(confirmation.get("expires_at", ""), "expires_at")
    if expires <= dt.datetime.now(dt.timezone.utc).replace(tzinfo=None):
        raise SystemExit("confirmation window has expired")

    entries = confirmation.get("tables")
    if not isinstance(entries, list) or not entries:
        raise SystemExit("confirmation tables must be a non-empty list of objects")
    expected_names = set(policy["source_only"])
    names = {str(item.get("name")) for item in entries if isinstance(item, dict)}
    if names != expected_names or len(entries) != len(expected_names):
        raise SystemExit(
            "confirmation must explicitly review exactly the current source_only set: "
            + ", ".join(sorted(expected_names))
        )
    normalized = []
    for item in entries:
        name = item["name"].lower()
        entry = policy["tables"][name]
        time_field = str(item.get("time_field") or "").lower()
        if time_field not in set(entry.get("time_fields") or []):
            raise SystemExit(f"{name}: time_field is not in policy time_fields")
        start = _parse_time(item.get("window_start", ""), f"{name}.window_start")
        end = _parse_time(item.get("window_end", ""), f"{name}.window_end")
        if start >= end:
            raise SystemExit(f"{name}: window_start must be before window_end")
        approved = item.get("approved_source_deletions") or []
        if not isinstance(approved, list):
            raise SystemExit(f"{name}: approved_source_deletions must be a list")
        normalized.append({
            "name": name,
            "time_field": time_field,
            "window_start": start,
            "window_end": end,
            "approved_source_deletions": {_key_token(key) for key in approved},
        })
    return policy, sorted(normalized, key=lambda item: item["name"])


def _key_token(value) -> tuple[str, ...]:
    values = value if isinstance(value, list) else [value]
    return tuple("<null>" if item is None else str(item) for item in values)


def _runtime_spec(name: str) -> tuple[dict, dict]:
    import sync_table

    cfg = sync_table.load_config()
    return cfg, cfg["tables"][name]


def _resolve_column(spec: dict, name: str) -> str:
    matches = [str(col) for col in spec["columns"] if str(col).lower() == name.lower()]
    if len(matches) != 1:
        raise SystemExit(f"configured time field is absent/ambiguous: {name}")
    return matches[0]


def _dsn(cfg: dict) -> str:
    # Existing runtime target config is read only.  No DSN is printed or logged.
    return os.getenv("DATABASE_URL", "").replace("+asyncpg", "") or cfg["target"]["dsn"]


async def _ensure_audit(pg) -> None:
    await pg.execute(
        """CREATE TABLE IF NOT EXISTS jiangsu_sync.maintenance_audit (
               audited_at timestamp DEFAULT now(),
               operation text,
               window_id text,
               table_name text,
               policy_revision text,
               detail jsonb
           )"""
    )


async def _audit(pg, operation: str, window_id: str, table: str, revision: str, detail: dict) -> None:
    await pg.execute(
        """INSERT INTO jiangsu_sync.maintenance_audit
           (operation, window_id, table_name, policy_revision, detail)
           VALUES ($1,$2,$3,$4,$5)""",
        operation, window_id, table, revision, json.dumps(detail, ensure_ascii=False, default=str),
    )


async def _view_dependencies(pg, table: str) -> list[str]:
    rows = await pg.fetch(
        """SELECT dependent_ns.nspname AS schema_name, dependent.relname AS object_name
           FROM pg_depend d
           JOIN pg_rewrite rewrite ON rewrite.oid = d.objid
           JOIN pg_class dependent ON dependent.oid = rewrite.ev_class
           JOIN pg_namespace dependent_ns ON dependent_ns.oid = dependent.relnamespace
           JOIN pg_class source ON source.oid = d.refobjid
           JOIN pg_namespace source_ns ON source_ns.oid = source.relnamespace
           WHERE source_ns.nspname='jiangsu_ods' AND source.relname=$1
             AND dependent.oid <> source.oid""",
        table,
    )
    return sorted(f"{row['schema_name']}.{row['object_name']}" for row in rows)


async def _local_manifest(pg, table: dict, keys: list[str]) -> list[dict]:
    columns = [_q(key) for key in keys]
    select_keys = ", ".join(columns)
    rows = await pg.fetch(
        f"""SELECT {select_keys}, {_q(table['time_field'])} AS time_value
            FROM jiangsu_ods.{_q(table['name'])}
            WHERE {_q(table['time_field'])} >= $1 AND {_q(table['time_field'])} < $2""",
        table["window_start"], table["window_end"],
    )
    return [
        {"key": [_json_value(row[key]) for key in keys], "time": _json_value(row["time_value"])}
        for row in rows
    ]


def _json_value(value):
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return value


def _manifest_keys(manifest: list[dict], table: dict) -> set[tuple[str, ...]]:
    result = set()
    for row in manifest:
        timestamp = _parse_time(row["time"], "manifest.time") if row.get("time") else None
        if timestamp is None or not (table["window_start"] <= timestamp < table["window_end"]):
            continue
        result.add(_key_token(row["key"]))
    return result


async def _cleanup(policy: dict, tables: list[dict], confirmation: dict) -> int:
    import asyncpg

    cfg = _runtime_spec(tables[0]["name"])[0]
    pg = await asyncpg.connect(_dsn(cfg))
    try:
        await _ensure_audit(pg)
        async with pg.transaction():
            for table in tables:
                name = table["name"]
                dependencies = await _view_dependencies(pg, name)
                if dependencies:
                    raise RuntimeError(f"{name}: local view dependencies block DROP: {dependencies}")
                exists = await pg.fetchval("SELECT to_regclass($1)", f"jiangsu_ods.{name}")
                if not exists:
                    raise RuntimeError(f"{name}: expected local table is missing; use bounded rollback first")
                keys = policy["tables"][name]["business_keys"]
                manifest = await _local_manifest(pg, table, keys)
                await _audit(
                    pg, "source_only_cleanup", confirmation["window_id"], name,
                    policy["policy_revision"],
                    {
                        "approved_by": confirmation["approved_by"],
                        "window_start": table["window_start"].isoformat(),
                        "window_end": table["window_end"].isoformat(),
                        "time_field": table["time_field"],
                        "business_keys": keys,
                        "key_manifest": manifest,
                        "audit_dq_preserved": sorted(ALLOWED_DQ_TABLES),
                    },
                )
                # Deliberately no CASCADE.  jiangsu_sync audit/log/DQ are untouched.
                await pg.execute(f"DROP TABLE jiangsu_ods.{_q(name)}")
                print(f"APPLIED cleanup {name}; manifest keys={len(manifest)}")
    finally:
        await pg.close()
    return 0


def _source_rows(spec: dict, cfg: dict, table: dict):
    """Read one explicit half-open source window, using the existing read-only driver."""
    import sync_table

    columns = list(spec["columns"])
    actual_time = _resolve_column(spec, table["time_field"])
    column_sql = ", ".join(f"[{column}]" for column in columns)
    predicates = [
        f"[{actual_time}] >= '{table['window_start'].isoformat(sep=' ')}'",
        f"[{actual_time}] < '{table['window_end'].isoformat(sep=' ')}'",
    ]
    if spec.get("where"):
        predicates.append(f"({spec['where']})")
    sql = (
        f"SELECT {column_sql} FROM {spec['source_table']} WHERE "
        + " AND ".join(predicates)
        + f" ORDER BY [{actual_time}]"
    )
    conn = sync_table.source_conn(cfg, spec["source_db"])
    try:
        cursor = conn.cursor()
        cursor.execute(sql)
        while True:
            rows = cursor.fetchmany(cfg["sync"]["batch_rows"])
            if not rows:
                break
            yield rows
    finally:
        conn.close()


async def _create_staging(pg, schema: str, staging: str, spec: dict) -> None:
    await pg.execute(f"CREATE SCHEMA IF NOT EXISTS {_q(schema)}")
    exists = await pg.fetchval("SELECT to_regclass($1)", f"{schema}.{staging}")
    if exists:
        raise RuntimeError(f"staging table already exists; use a new reviewed window_id: {schema}.{staging}")
    types = spec.get("column_types", {})
    columns = ", ".join(
        f"{_q(column.lower())} {types.get(column, types.get(column.lower(), 'text'))}"
        for column in spec["columns"]
    )
    primary = ", ".join(_q(key.lower()) for key in spec["pk"])
    await pg.execute(
        f"""CREATE TABLE {_q(schema)}.{_q(staging)} (
            {columns}, _src_incremental text, _sync_batch uuid,
            _synced_at timestamp DEFAULT now(), PRIMARY KEY ({primary})
        )"""
    )


async def _insert_staging(pg, schema: str, staging: str, spec: dict, rows, batch_id, time_index: int) -> int:
    columns = [str(column).lower() for column in spec["columns"]]
    all_columns = columns + ["_src_incremental", "_sync_batch"]
    placeholders = ", ".join(f"${index}" for index in range(1, len(all_columns) + 1))
    updates = ", ".join(
        f"{_q(column)}=EXCLUDED.{_q(column)}" for column in all_columns
        if column not in {str(key).lower() for key in spec["pk"]}
    )
    sql = (
        f"INSERT INTO {_q(schema)}.{_q(staging)} "
        f"({', '.join(_q(column) for column in all_columns)}) VALUES ({placeholders}) "
        f"ON CONFLICT ({', '.join(_q(key.lower()) for key in spec['pk'])}) DO UPDATE SET {updates}"
    )
    data = []
    for row in rows:
        values = list(row)
        values = [value.replace("\x00", "") if isinstance(value, str) else value for value in values]
        values += [str(values[time_index]) if values[time_index] is not None else None, batch_id]
        data.append(values)
    await pg.executemany(sql, data)
    return len(data)


async def _cleanup_manifest(pg, name: str) -> list[dict] | None:
    row = await pg.fetchrow(
        """SELECT detail FROM jiangsu_sync.maintenance_audit
           WHERE operation='source_only_cleanup' AND table_name=$1
           ORDER BY audited_at DESC LIMIT 1""",
        name,
    )
    if not row:
        return None
    detail = row["detail"]
    if isinstance(detail, str):
        detail = json.loads(detail)
    return detail.get("key_manifest")


async def _rollback(policy: dict, tables: list[dict], confirmation: dict) -> int:
    import asyncpg
    import sync_table

    cfg = sync_table.load_config()
    pg = await asyncpg.connect(_dsn(cfg))
    staged = []
    try:
        await _ensure_audit(pg)
        for table in tables:
            name = table["name"]
            spec = cfg["tables"][name]
            schema = "jiangsu_ods_rollback"
            staging = f"{name}__{confirmation['window_id']}"
            await _create_staging(pg, schema, staging, spec)
            batch_id = uuid.uuid4()
            count = 0
            source_keys = set()
            normalized_columns = [str(col).lower() for col in spec["columns"]]
            key_indexes = [normalized_columns.index(str(key).lower()) for key in spec["pk"]]
            time_index = normalized_columns.index(table["time_field"])
            for rows in _source_rows(spec, cfg, table):
                count += await _insert_staging(pg, schema, staging, spec, rows, batch_id, time_index)
                for row in rows:
                    source_keys.add(_key_token([row[index] for index in key_indexes]))

            old_exists = await pg.fetchval("SELECT to_regclass($1)", f"jiangsu_ods.{name}")
            if old_exists:
                manifest = await _local_manifest(pg, table, policy["tables"][name]["business_keys"])
                old_keys = _manifest_keys(manifest, table)
                baseline = "bounded_existing_ods"
            else:
                manifest = await _cleanup_manifest(pg, name)
                if manifest is None:
                    raise RuntimeError(f"{name}: no old ODS or cleanup key manifest for source-delete reconciliation")
                old_keys = _manifest_keys(manifest, table)
                baseline = "preserved_cleanup_manifest"
            deleted = old_keys - source_keys
            approved = table["approved_source_deletions"]
            if deleted != approved:
                raise RuntimeError(
                    f"{name}: source-delete mismatch; actual={sorted(deleted)!r}, approved={sorted(approved)!r}"
                )
            staged.append((table, staging, count, len(source_keys), baseline, sorted(deleted), batch_id))
            print(f"STAGED {name}: rows={count}, source keys={len(source_keys)}, approved deletes={len(deleted)}")

        # One short transaction for all renames and audit/watermark evidence.
        async with pg.transaction():
            for table, staging, count, key_count, baseline, deleted, batch_id in staged:
                name = table["name"]
                old_exists = await pg.fetchval("SELECT to_regclass($1)", f"jiangsu_ods.{name}")
                if old_exists:
                    backup = f"{name}__pre_{confirmation['window_id']}"
                    await pg.execute(f"ALTER TABLE jiangsu_ods.{_q(name)} RENAME TO {_q(backup)}")
                await pg.execute(
                    f"ALTER TABLE jiangsu_ods_rollback.{_q(staging)} SET SCHEMA jiangsu_ods"
                )
                await pg.execute(f"ALTER TABLE jiangsu_ods.{_q(staging)} RENAME TO {_q(name)}")
                await pg.execute(
                    """INSERT INTO jiangsu_sync.sync_watermark
                       (table_name, watermark, rows_total, last_batch, last_mode, last_status, updated_at)
                       VALUES ($1,$2,$3,$4,'rollback_bounded_window','ok',now())
                       ON CONFLICT (table_name) DO UPDATE SET watermark=EXCLUDED.watermark,
                         rows_total=EXCLUDED.rows_total, last_batch=EXCLUDED.last_batch,
                         last_mode=EXCLUDED.last_mode, last_status='ok', updated_at=now()""",
                    name, table["window_end"].isoformat(), count, batch_id,
                )
                await _audit(
                    pg, "source_only_rollback", confirmation["window_id"], name,
                    policy["policy_revision"],
                    {
                        "approved_by": confirmation["approved_by"],
                        "window_start": table["window_start"].isoformat(),
                        "window_end": table["window_end"].isoformat(),
                        "time_field": table["time_field"],
                        "rows": count,
                        "source_keys": key_count,
                        "delete_baseline": baseline,
                        "approved_source_deletions": deleted,
                        "atomic_switch": True,
                        "old_backup_preserved": bool(old_exists),
                        "audit_dq_preserved": sorted(ALLOWED_DQ_TABLES),
                        "next_policy": "hybrid; restore sync_daily_full/sync_daily_check explicitly",
                    },
                )
                print(f"APPLIED bounded atomic rollback {name}")
    finally:
        await pg.close()
    return 0


def dry_run(operation: str) -> int:
    policy = load_access_policy()
    tables = policy["source_only"]
    print(f"DRY-RUN {operation}; no config/credentials loaded and no database/API connection made")
    print("policy_revision:", policy["policy_revision"])
    print("reviewed source_only tables:", ", ".join(tables))
    print("required per-table confirmation: time_field, window_start, window_end, approved_source_deletions")
    if operation == "source_only_cleanup":
        for name in tables:
            print(f"  -- after confirmation only: DROP TABLE jiangsu_ods.{_q(name)}; -- no CASCADE")
        print("cleanup stores bounded business-key manifests; jiangsu_sync audit/log/DQ are preserved")
    else:
        for name in tables:
            entry = policy["tables"][name]
            print(
                f"  {name}: read source {entry['source_db']}.{entry['source_table']} "
                "with explicit >= window_start AND < window_end into jiangsu_ods_rollback; "
                "reconcile source deletes, then atomic rename; no in-place/full reload"
            )
        print("rollback then requires reviewed hybrid registry + generated artifacts + named batch restoration")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("cleanup", "rollback"))
    parser.add_argument("--apply", action="store_true", help="requires --confirmation; default is dry-run")
    parser.add_argument("--confirmation", help="explicit reviewed JSON confirmation file")
    args = parser.parse_args()
    operation = f"source_only_{args.operation}"
    if not args.apply:
        return dry_run(operation)
    if not args.confirmation:
        raise SystemExit("--apply requires --confirmation <reviewed JSON file>")
    confirmation = _load_json(args.confirmation)
    policy, tables = _selected_policy(operation, confirmation)
    if args.operation == "cleanup":
        return asyncio.run(_cleanup(policy, tables, confirmation))
    return asyncio.run(_rollback(policy, tables, confirmation))


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""Render a dry-run SQLCMD template for the dedicated Agent source reader.

Only source_only/hybrid, non-shard SQL Server objects in access_policy.json are
included.  The historical synchronization account is intentionally not used.
No connection is made by this generator.  The SQL itself also defaults to
DryRun=true and requires a policy-revision-specific ApplyConfirmation to apply.

Usage:
    python gen_source_readonly_grant.py
    python gen_source_readonly_grant.py --check
    python gen_source_readonly_grant.py --print
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from access_policy_loader import SOURCE_QUERY_POLICIES, load_access_policy

SYNC_DIR = Path(__file__).resolve().parent
TARGET = SYNC_DIR / "generated" / "source_readonly_grant.sql"
DATABASES = ("opa_product_data", "air_province_data", "air_province_bsd")
SHARD_RE = re.compile(r"^(alarmlog|integrated_h)_\d{4}_\d{4}[a-z]$")
OBJECT_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)$")


def selected_objects() -> tuple[dict, dict[str, list[tuple[str, str, str, str]]]]:
    policy = load_access_policy()
    groups: dict[str, list[tuple[str, str, str, str]]] = {db: [] for db in DATABASES}
    expected = set(policy.get("source_query_whitelist") or [])
    for logical in sorted(expected):
        entry = policy["tables"][logical]
        if entry["policy"] not in SOURCE_QUERY_POLICIES or entry.get("origin") != "sql_server":
            raise SystemExit(f"non-source object in source whitelist: {logical}")
        if entry.get("is_shard") or SHARD_RE.fullmatch(logical):
            raise SystemExit(f"shard must not receive free-SQL source grant: {logical}")
        database = entry.get("source_db")
        if database not in groups:
            raise SystemExit(f"unsupported source database for {logical}: {database}")
        match = OBJECT_RE.fullmatch(entry.get("source_table") or "")
        if not match:
            raise SystemExit(f"invalid source object identifier for {logical}")
        groups[database].append((logical, match.group(1), match.group(2), entry["policy"]))
    if not any(groups.values()):
        raise SystemExit("source whitelist produced no grant objects")
    return policy, groups


def render() -> str:
    policy, groups = selected_objects()
    revision = policy["policy_revision"]
    total = sum(len(items) for items in groups.values())
    lines = [
        ":setvar DryRun \"true\"",
        ":setvar ApplyConfirmation \"NOT_APPROVED\"",
        ":setvar AgentLogin \"jiangsu_ops_agent_ro\"",
        "",
        "-- Jiangsu execute_ops_sql_query least-privilege source-reader template.",
        f"-- Policy revision: {revision}; objects: {total}; no shards and no door API data.",
        "-- Default is DRY-RUN. This file is never executed by the generator or CI.",
        "-- A security officer provisions the dedicated login separately over a secure channel;",
        "-- do not reuse the historical sync account and do not save its password here.",
        "-- Login/password placeholders for that separate provisioning step:",
        "--   login: jiangsu_ops_agent_ro",
        "--   password: <PROVISION_OUTSIDE_SOURCE_CONTROL>",
        "-- To apply in an approved window, invoke SQLCMD with DryRun=false and",
        f"-- ApplyConfirmation=APPLY_JS_SOURCE_RO_{revision}.",
        "-- Do not print SQLCMD variables or persist a real password in this file/logs.",
        "",
        "IF N'$(DryRun)' <> N'false'",
        "BEGIN",
        "    PRINT N'DRY-RUN ONLY: no login, user or grant changed.';",
        "    RETURN;",
        "END;",
        "",
        f"IF N'$(ApplyConfirmation)' <> N'APPLY_JS_SOURCE_RO_{revision}'",
        "    THROW 51001, 'ApplyConfirmation does not match the reviewed access policy', 1;",
        "IF N'$(AgentLogin)' NOT LIKE N'jiangsu_ops_agent_ro%'",
        "    THROW 51002, 'Use a dedicated Agent reader, not the historical sync login', 1;",
        "IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'$(AgentLogin)')",
        "    THROW 51003, 'Dedicated login must be provisioned separately by security', 1;",
        "",
    ]
    for database in DATABASES:
        objects = groups[database]
        lines.extend([
            f"USE [{database}];",
            "IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'$(AgentLogin)')",
            "    CREATE USER [$(AgentLogin)] FOR LOGIN [$(AgentLogin)];",
            f"-- {len(objects)} policy-approved objects; no db_datareader/schema-wide grant.",
        ])
        for logical, schema, bare, table_policy in objects:
            lines.append(
                f"GRANT SELECT ON OBJECT::[{schema}].[{bare}] TO [$(AgentLogin)]; "
                f"-- {logical} ({table_policy})"
            )
        lines.append("")
    lines.extend([
        "-- Deliberately no REVOKE/DROP, no write roles, no metadata-discovery grant,",
        "-- and no grants on alarmlog_*, integrated_h_* or other unregistered objects.",
        "PRINT N'Applied policy-approved SELECT grants to the dedicated Agent reader.';",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--print", action="store_true")
    args = parser.parse_args()
    content = render()
    if args.print:
        print(content, end="")
        return 0
    if args.check:
        if not TARGET.is_file() or TARGET.read_text(encoding="utf-8") != content:
            print("SOURCE GRANT DRIFT: regenerate source_readonly_grant.sql", file=sys.stderr)
            return 1
        print("source readonly grant template OK; dry-run default; no database connection")
        return 0
    TARGET.parent.mkdir(exist_ok=True)
    TARGET.write_text(content, encoding="utf-8", newline="\n")
    print(f"written {TARGET}; dry-run template only, not executed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

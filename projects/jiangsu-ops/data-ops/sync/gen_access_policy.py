# -*- coding: utf-8 -*-
"""Compile Jiangsu's table-level access and synchronization policy.

Human-owned source of truth:
    sync/datasets/_source_table_registry.yaml

Read-only evidence:
    E:\\Tools\\suyuan-jiangsu\\sync\\sync_config.json (or --config)
    sync/datasets/*.yaml, dbt models/snapshots/project, Cube schemas and CMD jobs

Deterministic output:
    sync/generated/access_policy.json

Every runtime logical table, every shard, the door-API table and every local
mart/dimension must have an explicit registry entry.  Credentials, DSNs,
servers, users, SQL predicates and column payloads are never copied to output.

Usage:
    python gen_access_policy.py             # validate and write the JSON
    python gen_access_policy.py --check     # no writes; detect any drift
    python gen_access_policy.py --scaffold  # print missing registry skeletons
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

import yaml

SYNC_DIR = Path(__file__).resolve().parent
DATASETS_DIR = SYNC_DIR / "datasets"
DBT_DIR = SYNC_DIR.parent / "dbt"
DBT_MODELS_DIR = DBT_DIR / "models"
DBT_PROJECT = DBT_DIR / "dbt_project.yml"
CUBE_SCHEMA_DIR = SYNC_DIR.parent / "cube" / "schema"
REGISTRY_PATH = DATASETS_DIR / "_source_table_registry.yaml"
GENERATED_DIR = SYNC_DIR / "generated"
TARGET_JSON = GENERATED_DIR / "access_policy.json"
DEFAULT_RUNTIME_CONFIG = Path(r"E:\Tools\suyuan-jiangsu\sync\sync_config.json")

VALID_POLICIES = (
    "source_only",
    "hybrid",
    "local_derived",
    "local_dimension",
    "observation_history",
)
SOURCE_QUERY_POLICIES = {"source_only", "hybrid"}
SHARD_RE = re.compile(r"^(alarmlog|integrated_h)_\d{4}_\d{4}[a-z]$")
QC_FREQUENT_RE = re.compile(r"^qc_his_(task_status|run_log|air_data)_result_\d{4}$")
TIME_RE = re.compile(r"(?:time|date|year|month)", re.I)
SOURCE_CALL_RE = re.compile(
    r"source\(\s*['\"]jiangsu_ods['\"]\s*,\s*['\"]([A-Za-z0-9_]+)['\"]\s*\)"
)
TABLE_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])([a-z][a-z0-9_]+)(?![A-Za-z0-9_])")

# Non-SQL-Server ODS input.  The endpoint is not a credential and is already
# documented in the sync driver; keeping it here makes the API origin explicit.
EXTRA_INPUTS = {
    "acs_door_records": {
        "origin": "platform_api",
        "source_db": None,
        "source_table": None,
        "source_endpoint": "stationintegrate/HK/GetACSDoorRecordsAsync",
        "business_keys": ["event_id"],
        "time_fields": ["event_time", "receive_time"],
        "sync_mode": "incremental_overlap_3d",
        "incremental_column": "event_time",
        "incremental_type": "datetime",
        "apply_window": True,
        "full_window_days": 400,
        "sync_driver": "sync_door_access.py",
    }
}


def _load_yaml(path: Path):
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise SystemExit(f"cannot parse {path}: {exc}") from exc
    return data if isinstance(data, dict) else {}


def _read_cmd(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise SystemExit(f"cannot decode CMD file without changing its encoding: {path}")


def resolve_config(explicit: str | None = None) -> Path:
    candidates = [Path(explicit)] if explicit else [SYNC_DIR / "sync_config.json", DEFAULT_RUNTIME_CONFIG]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise SystemExit("read-only runtime sync_config.json was not found")


def load_runtime_config(path: Path) -> dict:
    """Read only; no runtime file is ever rewritten by this generator."""
    try:
        cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot parse runtime sync config: {exc}") from exc
    if not isinstance(cfg.get("tables"), dict) or not cfg["tables"]:
        raise SystemExit("runtime sync config has no tables mapping")
    return cfg


def load_registry() -> dict[str, dict]:
    data = _load_yaml(REGISTRY_PATH)
    entries = data.get("tables")
    if not isinstance(entries, dict):
        raise SystemExit(f"{REGISTRY_PATH.name} must contain a tables mapping")
    out: dict[str, dict] = {}
    for raw_name, item in entries.items():
        name = str(raw_name).strip().lower()
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            raise SystemExit(f"invalid logical table name in registry: {raw_name!r}")
        if name in out:
            raise SystemExit(f"duplicate registry entry: {name}")
        if not isinstance(item, dict) or item.get("policy") not in VALID_POLICIES:
            raise SystemExit(f"{name}: policy must be one of {', '.join(VALID_POLICIES)}")
        out[name] = {
            "policy": item["policy"],
            "category": item.get("category") or "uncategorized",
            "note": item.get("note") or "",
            "local_consumers": sorted(item.get("local_consumers") or []),
            "business_keys": list(item.get("business_keys") or []),
            "time_fields": list(item.get("time_fields") or []),
        }
    return out


def load_datasets() -> dict[str, dict]:
    docs = {}
    for path in sorted(DATASETS_DIR.glob("*.yaml")):
        if path.name.startswith("_"):
            continue
        data = _load_yaml(path)
        name = str(data.get("dataset") or path.stem).strip().lower()
        if name != path.stem.lower():
            raise SystemExit(f"dataset/file name mismatch: {path.name} vs {name}")
        docs[name] = data
    if not docs:
        raise SystemExit("no dataset contracts found")
    return docs


def load_model_dependencies() -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, list[str]]]:
    model_refs: dict[str, set[str]] = {}
    snapshot_refs: dict[str, set[str]] = {}
    model_tags: dict[str, list[str]] = {}
    project = _load_yaml(DBT_PROJECT)
    project_models = ((project.get("models") or {}).get("jiangsu_marts") or {})
    for path in sorted(DBT_MODELS_DIR.glob("*.sql")):
        text = path.read_text(encoding="utf-8")
        model_refs[path.stem] = {m.lower() for m in SOURCE_CALL_RE.findall(text)}
        tags = set((project_models.get(path.stem) or {}).get("+tags") or [])
        for match in re.finditer(r"tags\s*=\s*\[([^]]*)\]", text):
            tags.update(re.findall(r"['\"](frequent|daily)['\"]", match.group(1)))
        model_tags[path.stem] = sorted(tags & {"frequent", "daily"})
    for path in sorted((DBT_DIR / "snapshots").glob("*.sql")):
        text = path.read_text(encoding="utf-8")
        snapshot_refs[path.stem] = {m.lower() for m in SOURCE_CALL_RE.findall(text)}
    return model_refs, snapshot_refs, model_tags


def load_cube_dependencies() -> dict[str, set[str]]:
    refs: dict[str, set[str]] = {}
    if not CUBE_SCHEMA_DIR.is_dir():
        return refs
    for path in sorted(CUBE_SCHEMA_DIR.glob("*.js")):
        text = path.read_text(encoding="utf-8")
        tables = {
            match.lower()
            for match in re.findall(r"jiangsu_(?:mart|ods)\.([A-Za-z0-9_]+)", text)
        }
        for table in tables:
            refs.setdefault(table, set()).add(path.stem)
    return refs


def _cmd_table_tokens(filename: str, known_tables: set[str]) -> set[str]:
    """Extract only executable list/command tokens, never comments."""
    text = _read_cmd(SYNC_DIR / filename)
    found: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.lower().startswith(("rem ", "::")):
            continue
        for match in re.finditer(r"for\s+%%t\s+in\s+\(([^)]*)\)", line, re.I):
            found.update(t.lower() for t in match.group(1).split() if t.lower() in known_tables)
        list_match = re.match(r"set\s+(?:FULLLIST|CHECKLIST)=([^\r\n]+)", line, re.I)
        if list_match:
            found.update(t.lower() for t in list_match.group(1).split() if t.lower() in known_tables)
        direct = re.search(r"sync_table\.py\s+([a-z][a-z0-9_]*)", line, re.I)
        if direct and direct.group(1).lower() in known_tables:
            found.add(direct.group(1).lower())
    return found


def parse_sync_batches(runtime_tables: set[str]) -> dict[str, list[str]]:
    known = set(runtime_tables) | set(EXTRA_INPUTS)
    all_regular = _cmd_table_tokens("sync-all.cmd", known)
    daily = _cmd_table_tokens("sync-daily.cmd", known)
    daily_text = _read_cmd(SYNC_DIR / "sync-daily.cmd")
    full_match = re.search(r"(?im)^set\s+FULLLIST=([^\r\n]+)", daily_text)
    check_match = re.search(r"(?im)^set\s+CHECKLIST=([^\r\n]+)", daily_text)
    full = {t.lower() for t in (full_match.group(1).split() if full_match else [])}
    check = {t.lower() for t in (check_match.group(1).split() if check_match else [])}
    hourly = {t for t in runtime_tables if t.startswith("integrated_h_")}
    alarm_qc = {
        t for t in runtime_tables if t.startswith("alarmlog_") or QC_FREQUENT_RE.fullmatch(t)
    }
    adhoc = _cmd_table_tokens("sync-mtc_working_order.cmd", known)
    return {
        "sync_all": sorted(all_regular),
        "sync_all_alarm_qc": sorted(alarm_qc),
        "sync_daily_full": sorted(full),
        "sync_daily_check": sorted(check),
        "sync_daily_env": sorted(hourly),
        "sync_daily_door": ["acs_door_records"],
        "sync_hourly_env": sorted(hourly),
        "sync_adhoc": sorted(adhoc - all_regular - daily),
    }


def _time_fields(spec: dict) -> list[str]:
    """Use only real configured columns/expression fields as time evidence."""
    fields = {
        str(col).lower()
        for col in spec.get("columns") or []
        if TIME_RE.search(str(col))
    }
    incremental = str(spec.get("incremental_column") or "")
    if incremental and (spec.get("incremental_type") == "datetime" or TIME_RE.search(incremental)):
        fields.add(incremental.lower())
    for field in re.findall(r"\[([A-Za-z0-9_]+)\]", spec.get("incremental_expr") or ""):
        fields.add(field.lower())
    return sorted(fields)


def _runtime_entry(name: str, spec: dict) -> dict:
    return {
        "origin": "sql_server",
        "source_db": spec.get("source_db"),
        "source_table": spec.get("source_table"),
        "source_endpoint": None,
        "business_keys": [str(k).lower() for k in spec.get("pk") or []],
        "time_fields": _time_fields(spec),
        "sync_mode": spec.get("mode") or "incremental",
        "incremental_column": (spec.get("incremental_column") or "").lower() or None,
        "incremental_type": spec.get("incremental_type"),
        "apply_window": bool(spec.get("apply_window")),
        "full_window_days": spec.get("full_window_days"),
        "sync_driver": "sync_table.py",
    }


def _local_entry(name: str, registry: dict, tags: list[str]) -> dict:
    return {
        "origin": "local_dbt",
        "source_db": None,
        "source_table": None,
        "source_endpoint": None,
        "business_keys": registry["business_keys"],
        "time_fields": registry["time_fields"],
        "sync_mode": "dbt_table",
        "incremental_column": None,
        "incremental_type": None,
        "apply_window": False,
        "full_window_days": None,
        "sync_driver": "dbt",
        "dbt_tags": tags,
    }


def compile_policy(config_path: Path) -> dict:
    cfg = load_runtime_config(config_path)
    runtime_specs = {str(k).strip().lower(): v for k, v in cfg["tables"].items()}
    registry = load_registry()
    datasets = load_datasets()
    model_refs, snapshot_refs, model_tags = load_model_dependencies()
    cube_refs = load_cube_dependencies()
    batches = parse_sync_batches(set(runtime_specs))

    universe = set(runtime_specs) | set(EXTRA_INPUTS) | set(datasets)
    missing = sorted(universe - set(registry))
    extra = sorted(set(registry) - universe)
    errors = []
    if missing:
        errors.append("unregistered logical tables (run --scaffold): " + ", ".join(missing))
    if extra:
        errors.append("registry entries with no runtime/dataset/API counterpart: " + ", ".join(extra))
    if errors:
        raise SystemExit("\n".join("ERROR: " + e for e in errors))

    tables: dict[str, dict] = {}
    for name in sorted(universe):
        declared = registry[name]
        if name in runtime_specs:
            evidence = _runtime_entry(name, runtime_specs[name])
            sync_required = True
        elif name in EXTRA_INPUTS:
            evidence = dict(EXTRA_INPUTS[name])
            sync_required = True
        else:
            evidence = _local_entry(name, declared, model_tags.get(name, []))
            sync_required = False
        entry = {
            "policy": declared["policy"],
            "category": declared["category"],
            "note": declared["note"],
            "declared_in": "datasets/_source_table_registry.yaml",
            **evidence,
            "relation": f"jiangsu_mart.{name}" if name in datasets else f"jiangsu_ods.{name}",
            "is_shard": bool(SHARD_RE.fullmatch(name)),
            "local_dataset": name in datasets,
            "local_consumers": declared["local_consumers"],
            "sync_required": sync_required,
            "sync_batches": [],
            "in_sync_batch": False,
            "referenced_by_models": sorted(
                model for model, refs in model_refs.items() if name in refs
            ),
            "referenced_by_snapshots": sorted(
                snap for snap, refs in snapshot_refs.items() if name in refs
            ),
            "referenced_by_cube": sorted(cube_refs.get(name, set())),
        }
        if name in datasets:
            entry["sync_batches"] = [f"dbt_{tag}" for tag in evidence.get("dbt_tags", [])]
        else:
            entry["sync_batches"] = sorted(
                batch for batch, members in batches.items() if name in members
            )
        entry["in_sync_batch"] = bool(entry["sync_batches"])
        if entry["policy"] in SOURCE_QUERY_POLICIES:
            entry["access_routes"] = ["source_query"]
            if any(model in datasets for model in entry["referenced_by_models"]):
                entry["access_routes"].append("local_derived_contract")
        elif name in datasets or any(model in datasets for model in entry["referenced_by_models"]):
            entry["access_routes"] = ["local_derived_contract"]
        else:
            entry["access_routes"] = ["local_ods_fallback"]
        tables[name] = entry

    # Semantic retention invariants.  These fail even during generation.
    for name, entry in tables.items():
        if entry["policy"] in SOURCE_QUERY_POLICIES:
            if entry["origin"] != "sql_server" or not entry["source_db"] or not entry["source_table"]:
                errors.append(f"{name}: {entry['policy']} requires real source_db/source_table")
            if not entry["business_keys"]:
                errors.append(f"{name}: source-direct table has no business key")
        if entry["policy"] == "source_only":
            consumers = (
                entry["referenced_by_models"] + entry["referenced_by_snapshots"]
                + entry["referenced_by_cube"] + entry["local_consumers"]
            )
            if entry["local_dataset"] or consumers:
                errors.append(f"{name}: source_only still has local derived/SCD2/Cube/tool consumers")
        if entry["policy"] == "local_derived" and entry["origin"] != "local_dbt":
            errors.append(f"{name}: local_derived is reserved for locally materialized dbt datasets")
        if entry["origin"] == "local_dbt":
            if entry["policy"] not in {"local_derived", "local_dimension"}:
                errors.append(f"{name}: local dbt dataset has incompatible policy {entry['policy']}")
            if not entry["sync_batches"]:
                errors.append(f"{name}: retained dbt model has neither frequent nor daily schedule")
        elif entry["sync_required"] and entry["policy"] != "source_only" and not entry["sync_batches"]:
            errors.append(f"{name}: retained synchronization has no scheduled batch")

    # A source reference may never be silently dropped just because it is new.
    all_refs = set().union(*model_refs.values(), *snapshot_refs.values()) if model_refs else set()
    for ref in sorted(all_refs):
        if ref not in tables:
            errors.append(f"dbt references unregistered ODS table: {ref}")
        elif tables[ref]["policy"] == "source_only":
            errors.append(f"dbt retained dependency is source_only: {ref}")
    if errors:
        raise SystemExit("\n".join("ERROR: " + e for e in sorted(set(errors))))

    counts = {policy: 0 for policy in VALID_POLICIES}
    counts.update(Counter(entry["policy"] for entry in tables.values()))
    source_only = sorted(name for name, entry in tables.items() if entry["policy"] == "source_only")
    kept_sync = sorted(
        name for name, entry in tables.items()
        if entry["sync_required"] and entry["policy"] != "source_only"
    )
    source_query = sorted(
        name for name, entry in tables.items() if entry["policy"] in SOURCE_QUERY_POLICIES
    )
    for tag in ("frequent", "daily"):
        batches[f"dbt_{tag}"] = sorted(
            name for name, tags in model_tags.items() if tag in tags and name in datasets
        )
    revision_payload = {
        "tables": tables,
        "kept_sync": kept_sync,
        "source_only": source_only,
        "source_query_whitelist": source_query,
    }
    revision = hashlib.sha256(
        json.dumps(revision_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "schema_version": 1,
        "project": "jiangsu-ops",
        "source_of_truth": "sync/datasets/_source_table_registry.yaml",
        "policy_revision": revision,
        "source_query_default_database": "opa_product_data",
        "source_query_allowed_databases": [
            "opa_product_data", "air_province_data", "air_province_bsd",
        ],
        "runtime_evidence": {
            "kind": "read-only sync_config.json; credentials and SQL predicates excluded",
            "logical_table_count": len(runtime_specs),
            "full_load_since": cfg.get("full_load_since"),
        },
        "counts": counts,
        "tables": tables,
        "kept_sync": kept_sync,
        "source_only": source_only,
        "source_query_whitelist": source_query,
        "local_datasets": sorted(datasets),
        "kept_models": sorted(model_refs),
        "kept_snapshots": sorted(snapshot_refs),
        # No mart/Cube is retired by this change.  All current marts have dataset
        # contracts; unconsumed pure-pass-through marts may be listed here later
        # only after backend usage review, never deleted by the policy generator.
        "cleanup_candidates": [],
        "sync_batch_now": batches,
    }


def validate_sync_artifacts(policy: dict) -> list[str]:
    """Published-state invariants: source_only is absent from every local path."""
    errors = []
    tables = policy["tables"]
    source_only = set(policy["source_only"])
    for batch, members in policy["sync_batch_now"].items():
        bad = sorted(source_only & {name.lower() for name in members})
        if bad:
            errors.append(f"{batch} still contains source_only tables: {', '.join(bad)}")
    for name in policy["kept_sync"]:
        if not tables[name]["sync_batches"]:
            errors.append(f"retained sync dependency has no batch: {name}")

    sources_doc = _load_yaml(DBT_MODELS_DIR / "sources.yml")
    declared_sources = {
        str(table.get("name")).lower()
        for source in sources_doc.get("sources") or []
        for table in source.get("tables") or []
        if table.get("name")
    }
    bad = sorted(source_only & declared_sources)
    if bad:
        errors.append("dbt sources/tests still contain source_only: " + ", ".join(bad))
    expected_sources = set(policy["kept_sync"])
    missing = sorted(expected_sources - declared_sources)
    unknown = sorted(declared_sources - set(tables))
    if missing:
        errors.append("retained ODS dependencies missing from dbt sources: " + ", ".join(missing))
    if unknown:
        errors.append("dbt sources contain unregistered tables: " + ", ".join(unknown))
    return errors


def rendered(policy: dict) -> str:
    return json.dumps(policy, ensure_ascii=False, indent=2) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", help="read-only sync config override (useful for tests)")
    parser.add_argument("--check", action="store_true", help="compare output and all artifacts; no writes")
    parser.add_argument("--scaffold", action="store_true", help="print missing registry entries")
    args = parser.parse_args()
    config_path = resolve_config(args.config)

    if args.scaffold:
        cfg = load_runtime_config(config_path)
        known = set(load_registry())
        universe = set(cfg["tables"]) | set(EXTRA_INPUTS) | set(load_datasets())
        for name in sorted(universe - known):
            print(f"  {name}:\n    policy: hybrid  # TODO: explicit evidence-based decision\n    category: TODO")
        return 0

    try:
        policy = compile_policy(config_path)
    except SystemExit as exc:
        if isinstance(exc.code, str):
            print(exc.code, file=sys.stderr)
            return 1
        raise
    artifact_errors = validate_sync_artifacts(policy)
    content = rendered(policy)
    if args.check:
        if not TARGET_JSON.is_file() or TARGET_JSON.read_text(encoding="utf-8") != content:
            artifact_errors.insert(0, "generated/access_policy.json is missing or stale")
        if artifact_errors:
            for error in artifact_errors:
                print("ERROR:", error, file=sys.stderr)
            return 1
        summary = ", ".join(f"{k}={v}" for k, v in policy["counts"].items())
        print(f"access policy OK: {summary}; tables={len(policy['tables'])}; revision={policy['policy_revision']}")
        return 0
    if artifact_errors:
        for error in artifact_errors:
            print("ERROR:", error, file=sys.stderr)
        return 1
    GENERATED_DIR.mkdir(exist_ok=True)
    TARGET_JSON.write_text(content, encoding="utf-8", newline="\n")
    summary = ", ".join(f"{k}={v}" for k, v in policy["counts"].items())
    print(f"written {TARGET_JSON}: {summary}; tables={len(policy['tables'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

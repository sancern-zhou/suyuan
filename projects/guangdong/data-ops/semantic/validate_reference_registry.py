# -*- coding: utf-8 -*-
"""Validate the Guangdong reference-data contract, SQL schema and semantic registry.

Checks (offline, fail-closed):
  1. sync/reference_datasets.yaml and semantic/reference_registry.yaml load;
  2. every contract dataset exists in the DDL and in the reference registry;
  3. contract columns exactly match DDL columns;
  4. registry table matches contract table and every key/column semantic refers
     to a contract column;
  5. semantic entries declare grain, source, applicability and limitations.

Usage:
  python projects/guangdong/data-ops/semantic/validate_reference_registry.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
DATA_OPS = HERE.parent
CONTRACT_PATH = DATA_OPS / "sync" / "reference_datasets.yaml"
SCHEMA_PATH = DATA_OPS / "sync" / "reference_schema.sql"
REGISTRY_PATH = HERE / "reference_registry.yaml"

_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+([\w.]+)\s*\((.*?)\)\s*;",
    re.IGNORECASE | re.DOTALL,
)
_CONSTRAINT_PREFIXES = ("primary", "constraint", "unique", "foreign", "check")


def parse_schema_columns(sql_text: str) -> dict[str, set[str]]:
    tables: dict[str, set[str]] = {}
    for table, body in _TABLE_RE.findall(sql_text):
        columns: set[str] = set()
        for raw_line in body.splitlines():
            line = raw_line.split("--", 1)[0].strip().rstrip(",")
            if not line:
                continue
            first = line.split()[0].strip('"').lower()
            if first in _CONSTRAINT_PREFIXES:
                continue
            columns.add(first)
        tables[table.lower()] = columns
    return tables


def validate(contract_path: Path = CONTRACT_PATH,
             schema_path: Path = SCHEMA_PATH,
             registry_path: Path = REGISTRY_PATH) -> tuple[list[str], dict]:
    errors: list[str] = []
    try:
        contract = yaml.safe_load(contract_path.read_text(encoding="utf-8")) or {}
        registry = yaml.safe_load(registry_path.read_text(encoding="utf-8")) or {}
        schema_columns = parse_schema_columns(schema_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return [f"load failed: {exc}"], {}

    datasets = contract.get("datasets") or {}
    reference = registry.get("reference_datasets") or {}
    if not datasets:
        errors.append("reference_datasets.yaml: datasets is empty")
    if not reference:
        errors.append("reference_registry.yaml: reference_datasets is empty")
    if set(datasets) != set(reference):
        missing_registry = sorted(set(datasets) - set(reference))
        missing_contract = sorted(set(reference) - set(datasets))
        if missing_registry:
            errors.append(f"registry missing datasets: {', '.join(missing_registry)}")
        if missing_contract:
            errors.append(f"contract missing datasets: {', '.join(missing_contract)}")

    expected_tables: set[str] = set()
    for name, spec in datasets.items():
        table = str(spec.get("table") or "").strip().lower()
        if not table:
            errors.append(f"{name}: missing table")
            continue
        expected_tables.add(table)
        declared = {str(col).strip().lower() for col in (spec.get("columns") or {})}
        if not declared:
            errors.append(f"{name}: columns is empty")
        actual = schema_columns.get(table)
        if actual is None:
            errors.append(f"{name}: table {table} missing from reference_schema.sql")
        elif declared != actual:
            missing = sorted(declared - actual)
            extra = sorted(actual - declared)
            if missing:
                errors.append(f"{name}: DDL missing columns {missing}")
            if extra:
                errors.append(f"{name}: DDL has undeclared columns {extra}")
        pk = spec.get("primary_key")
        if not isinstance(pk, list) or not pk or any(str(key).lower() not in declared for key in pk):
            errors.append(f"{name}: primary_key invalid: {pk}")
        source = spec.get("source") or {}
        if not str(source.get("endpoint") or "").startswith("/api/airprovinceproduct/"):
            errors.append(f"{name}: source.endpoint invalid")

        sem = reference.get(name) or {}
        if not sem:
            continue
        if str(sem.get("table") or "").strip().lower() != table:
            errors.append(f"{name}: registry table mismatch")
        for field in ("semantic_name", "grain", "source", "refresh_slo", "applicability"):
            if not str(sem.get(field) or "").strip():
                errors.append(f"{name}: registry missing {field}")
        limitations = sem.get("limitations")
        if not isinstance(limitations, list) or not limitations:
            errors.append(f"{name}: registry limitations must be non-empty list")
        for key_field in sem.get("key_fields") or []:
            if str(key_field).lower() not in declared:
                errors.append(f"{name}: registry key_field {key_field} not in columns")
        for column in (sem.get("column_semantics") or {}):
            if str(column).lower() not in declared:
                errors.append(f"{name}: registry column_semantics {column} not in columns")
        if not sem.get("join_keys"):
            errors.append(f"{name}: registry missing join_keys")

    for table in sorted(set(schema_columns) - expected_tables):
        if table.startswith("guangdong_ods.ref_"):
            errors.append(f"DDL table {table} is not declared in reference_datasets.yaml")
    return errors, {
        "datasets": len(datasets),
        "tables": len(expected_tables),
        "registry_datasets": len(reference),
    }


def main() -> int:
    errors, stats = validate()
    if errors:
        print("REFERENCE_REGISTRY_INVALID")
        for error in errors:
            print(f"- {error}")
        return 1
    print(
        f"REFERENCE_REGISTRY_OK datasets={stats.get('datasets', 0)} "
        f"tables={stats.get('tables', 0)} registry={stats.get('registry_datasets', 0)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

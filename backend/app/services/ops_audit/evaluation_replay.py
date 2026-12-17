"""Offline evaluation of the production RF range rule family."""
from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from app.services.ops_audit.rules.rf_range_rules import RANGE_PROFILES, check_rf_range_values


def _json_profile(value):
    # YAML 1.1 treats unquoted NO as a boolean key in legacy profiles.
    if isinstance(value, dict):
        return {str(key) if not isinstance(key, str) else key: _json_profile(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_json_profile(item) for item in value]
    return value


def _read_code_versions() -> dict[str, str]:
    """Fingerprint the source files when the evaluation module is loaded."""
    directory = Path(__file__).resolve().parent
    files = {
        "range_checker": directory / "rules" / "rf_range_rules.py",
        "audit_engine": directory.parent / "ops_work_order_audit_engine.py",
        "rule_base": directory / "rules" / "base.py",
        "rule_taxonomy": directory / "rule_taxonomy.py",
        "semantic_reviewer": directory / "semantic" / "reviewer.py",
        "semantic_prompts": directory / "semantic" / "prompts.py",
        "final_issue_list": directory / "final_issue_list.py",
        "replay_adapter": Path(__file__).resolve(),
        "report_projection": directory / "review_artifacts.py",
        "llm_service": directory.parent / "llm_service.py",
        "model_trajectory": directory.parent / "model_trajectory.py",
        "runner": directory.parents[1] / "agent" / "evaluation" / "runner.py",
        "contracts": directory.parents[1] / "agent" / "evaluation" / "contracts.py",
    }
    return {name: sha256(path.read_bytes()).hexdigest() for name, path in files.items()}


_CODE_VERSIONS = _read_code_versions()


def audit_code_versions() -> dict[str, str]:
    return dict(_CODE_VERSIONS)


def _long_path(path: Path) -> str:
    """Windows 扩展长度路径前缀：执行目录 + 64 位内容哈希常超 MAX_PATH(260)。

    超长时 ``os.link`` 抛的是 WinError 3「系统找不到指定的路径」，与"目录不存在"
    难以区分（2026-12-14 定时任务实测连续 3 次失败）。非 Windows 原样返回。
    """
    if os.name != "nt":
        return str(path)
    resolved = str(Path(path).resolve())
    if resolved.startswith("\\\\?\\"):
        return resolved
    if resolved.startswith("\\\\"):
        return "\\\\?\\UNC\\" + resolved[2:]
    return "\\\\?\\" + resolved


def freeze_original_audit(output_dir: Path, *, dataset: dict, audit: dict, final: dict,
                          semantic: dict, report_input: dict, source_execution: dict | None = None) -> Path:
    """Publish a content-addressed, pre-feedback snapshot alongside task artifacts."""
    frozen_profiles = _json_profile(RANGE_PROFILES)
    profile = json.dumps(frozen_profiles, ensure_ascii=False, sort_keys=True)
    payload = {"schema_version": 2, "dataset": dataset, "audit": audit,
               "final": final, "semantic": semantic, "report_input": report_input,
               "range_profiles": frozen_profiles, "range_profiles_sha256": sha256(profile.encode()).hexdigest(),
               "code_versions": audit_code_versions(), "source_execution": source_execution or {}}
    content = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")
    target = output_dir / f"original_audit_{sha256(content).hexdigest()}.json"
    # 临时文件也走扩展长度路径：执行目录本身就可能已接近 MAX_PATH，再拼一个
    # 随机文件名同样会失败，且报错与"目录不存在"无法区分。
    # mkstemp 返回的 fd 必须显式关闭，否则 Windows 上后续 link/unlink 会报
    # WinError 32（文件被占用）。
    descriptor, temporary_name = tempfile.mkstemp(
        dir=_long_path(output_dir), prefix="tmp", suffix=".json"
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        # 写入与链接必须串行：Windows 上文件仍打开时 link/unlink 会报 WinError 32。
        with open(_long_path(temporary), "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(_long_path(temporary), _long_path(target))
        except FileExistsError:
            if target.read_bytes() != content:
                raise ValueError("Original audit snapshot checksum mismatch")
    finally:
        temporary.unlink(missing_ok=True)
    return target


def replay_range_rules(dataset: dict[str, Any], profiles: dict[str, Any] | None = None, *,
                       order_codes: set[str] | None = None, continue_on_order_error: bool = False,
                       weekly_only: bool = False) -> dict[str, Any]:
    """Re-run only the RF range checker using frozen form rows, without external IO."""
    from app.services.ops_work_order_audit_engine import _is_void_order

    profile = RANGE_PROFILES if profiles is None else profiles
    if not isinstance(profile, dict) or not profile:
        raise ValueError("RF range profiles must be a non-empty configuration object")
    if set(profile) != set(RANGE_PROFILES):
        raise ValueError("Candidate RF range configuration must contain the complete production profile keys")
    tables = set() if weekly_only else set(profile.get("check_value_fields", {})) | {"RF_M_GASEOUSFLOWCHECK"}
    for key, value in profile.items():
        if key.endswith("_weekly_check_profiles"):
            if not isinstance(value, dict):
                raise ValueError(f"Invalid profile section: {key}")
            tables.update(value)
    coverage = dataset.get("coverage") or {}
    failed_tables = {str(table).upper() for table in coverage.get("failed_tables") or []}
    failed_tables.update(str(table).upper() for table, rows in dataset.get("rf_forms", {}).items()
                         if any(row.get("_query_error") for row in rows))
    forms_by_code: dict[str, list[tuple[str, dict]]] = {}
    for table, rows in dataset.get("rf_forms", {}).items():
        for row in rows:
            code = row.get("WORKINGORDERCODE")
            if code:
                forms_by_code.setdefault(str(code), []).append((table, row))
    history = dataset.get("device_history") or {}
    history_forms_by_code: dict[str, list[tuple[str, dict]]] = {}
    for table, rows in history.get("rf_forms", {}).items():
        for row in rows:
            code = row.get("WORKINGORDERCODE")
            if code:
                history_forms_by_code.setdefault(str(code), []).append((table, row))
    void_history_codes = {
        str(order["WORKINGORDERCODE"])
        for order in history.get("orders", [])
        if order.get("WORKINGORDERCODE")
        and _is_void_order(order, history_forms_by_code.get(str(order["WORKINGORDERCODE"]), []))
    }
    issues = []
    range_checks = []
    covered = []
    unsupported = []
    failed_orders = {}
    for order in dataset.get("orders", []):
        code = str(order.get("WORKINGORDERCODE") or order.get("working_order_code") or "")
        if order_codes is not None and code not in order_codes:
            continue
        forms = forms_by_code.get(code, [])
        if not code or not forms:
            unsupported.append(code)
            continue
        if code in void_history_codes or _is_void_order(order, forms):
            unsupported.append(code)
            continue
        eligible = [(table, row) for table, row in forms
                    if table in tables and table.upper() not in failed_tables]
        if not eligible:
            unsupported.append(code)
            continue
        found = []
        checks = []
        try:
            check_rf_range_values(order, eligible, found, range_profiles=profile, range_checks=checks,
                                  weekly_only=weekly_only)
        except (ValueError, TypeError, ArithmeticError, KeyError, AttributeError) as exc:
            if not continue_on_order_error:
                raise
            failed_orders[code] = type(exc).__name__
            continue
        range_checks.extend(checks)
        issues.extend({"working_order_code": code, **asdict(issue)} for issue in found)
        covered.append(code)
    return {"issues": issues, "covered_order_codes": covered, "unsupported": unsupported,
            "scope": "rf_weekly_range" if weekly_only else "rf_range_only", "range_checks": range_checks, "failed_orders": failed_orders, "supported_rule_ids": ["RF_RANGE_OUT_OF_SPEC"] if weekly_only else ["RF_RANGE_OUT_OF_SPEC", "RF_RANGE_VALUE_MISSING", "RF_RANGE_BY_GAS_TYPE_MISMATCH", "RF_RANGE_UNIT_MISMATCH", "RF_M_GASEOUS_FLOW_RANGE_MISSING"], "coverage": dataset.get("coverage", {})}


def replay_remark_review(audit: dict, dataset: dict, *, llm_json, prompt_override: str | None = None) -> dict:
    """Run the production remark-only batch reviewer with an explicit model dependency.

    Other semantic families may require attachment originals and are excluded.
    The injected model caller owns configuration, timeout and any frozen context.
    """
    from app.services.ops_audit.semantic import reviewer

    if not callable(llm_json):
        raise ValueError("An explicit evaluation model caller is required")
    tasks = reviewer.build_semantic_review_tasks(audit).get("tasks", [])
    selected = reviewer._expand_generic_remark_tasks(tasks)
    records = {row.get("working_order_code"): row for row in audit.get("records", [])}
    orders = {row.get("WORKINGORDERCODE"): row for row in dataset.get("orders", [])}
    details = reviewer._group_details_by_order_code(dataset.get("details", []))
    forms = reviewer._group_rf_forms_by_order_code(dataset.get("rf_forms", {}))
    results = {}
    for offset in range(0, len(selected), reviewer.SEMANTIC_BATCH_MAX_ITEMS):
        results.update(reviewer._review_remark_tasks_batch(
            selected[offset:offset + reviewer.SEMANTIC_BATCH_MAX_ITEMS],
            records, orders, details, forms, prompt_override=prompt_override, llm_json=llm_json,
        ))
    return {"scope": "remark_semantics_only", "result_count": len(results),
            "results": list(results.values()), "selected_count": len(selected),
            "coverage": dataset.get("coverage", {}),
            "unsupported_families": ["attachment", "order_description", "no_device", "pm_tape"]}

"""广东工单审核评测入口。证据核验与冻结数据上的规则实验相互独立。"""
from __future__ import annotations

import asyncio
import json
import math
import time
from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any

from app.agent.context.data_files import safe_file_stem
from app.agent.evaluation import EvaluationStore, EvaluationTarget, EvaluatorVersion, RunManifest, run_evaluation
from app.agent.evaluation.jobs import EvaluationJob, EvaluationRequestError, get_evaluation_jobs
from app.agent.evaluation.runner import read_case_scores, require_comparable_runs
from app.agent.evaluation.store import _canonical_json
from app.tools.base.tool_interface import LLMTool, ToolCategory

from app.tools.guangdong.query_result_status import sanitize_error_text
from app.utils.path_config import format_agent_path, get_data_registry, resolve_agent_path
from .ops_audit_eval_cases import (
    FINAL_STAGE, RANGE_STAGE, RULE_STAGE, RANGE_RULE, LABEL_STATES, VALID_CAUSES,
    additional_range_checks, build_cases, build_rule_cases, additional_rule_issues, rule_outputs,
    case_evidence, evidence_identity, evidence_value, field_path, historical_outputs,
    issues_from_audit, make_case, order_code, order_evidence, order_root_path, orders, paired_comparison,
    range_outputs, score_case, summarize,
)
from .ops_audit_eval_diagnostics import (
    WORKLIST_KINDS, diagnose as _diagnose, load_worklist, progress_summary, with_progress,
)

PROJECT_ID = "guangdong"
JOB_KIND = "ops_audit_evaluation"
# 常规站与组分站的例行工单审核；标注页只列这两类任务。
AUDIT_TASK_IDS = frozenset({"gd_routine_work_order_audit", "gd_sup_station_work_order_audit"})
EVALUATOR = EvaluatorVersion("guangdong.ops_audit", "2", "code")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _digest(value: Any) -> str:
    return sha256(_canonical_json(value)).hexdigest()


def _store(context: Any) -> EvaluationStore:
    owner = str(getattr(context, "user_identifier", "") or "").strip()
    if not owner or owner == "global":
        scheduled = getattr(context, "scheduled_task_context", None) or {}
        if not scheduled.get("task_id") or not scheduled.get("execution_id"):
            raise ValueError("评测需登录用户上下文，拒绝使用共享 owner")
        from app.scheduled_tasks.service import get_scheduled_task_service

        service = get_scheduled_task_service()
        task = service.get_task(scheduled["task_id"])
        execution = service.get_execution(scheduled["execution_id"])
        if task is None or execution is None or execution.task_id != task.task_id:
            raise ValueError("定时任务执行身份无法核实")
        owner = task.owner_user_id
    return EvaluationStore(get_data_registry() / "evaluations", PROJECT_ID, owner)


def _authorized_source(context: Any, path: str, owner: str, task_id: str = "") -> tuple[Path, dict]:
    """Resolve provenance from the authenticated session or persisted task execution."""
    resolved = resolve_agent_path(path)
    registry = get_data_registry().resolve()
    if resolved.suffix.lower() != ".json" or not resolved.is_relative_to(registry):
        raise ValueError("评测仅接受注册表内授权的 JSON 工件")
    session_id = getattr(context, "session_id", None)
    if session_id:
        session_root = registry / "sessions" / f"agent_session_{safe_file_stem(session_id)}" / "data"
        if resolved.is_relative_to(session_root):
            if task_id:
                raise ValueError("当前会话工件没有可验证的定时任务归属")
            if not resolved.is_file():
                raise FileNotFoundError("会话审核工件不存在")
            return resolved, {"session_id": session_id, "task_id": None, "execution_id": None}
    scheduled_root = registry / "scheduled_tasks" / "executions"
    if not resolved.is_relative_to(scheduled_root):
        raise ValueError("冻结输入必须来自当前会话或已授权的定时任务执行目录")
    parts = resolved.relative_to(scheduled_root).parts
    if len(parts) < 4 or parts[2] != "ops_audit" or (task_id and task_id != parts[0]):
        raise ValueError("请指定该次执行的 ops_audit 工件")
    from app.scheduled_tasks.service import get_scheduled_task_service
    from app.auth.models import CurrentUser
    from app.api.scheduled_task_routes import _can_view_task

    service = get_scheduled_task_service()
    task = service.get_task(parts[0])
    execution = service.get_execution(parts[1])
    if task is None or execution is None or execution.task_id != task.task_id:
        raise ValueError("无法核实工件所属的定时任务及执行记录")
    scheduled = getattr(context, "scheduled_task_context", None) or {}
    own_execution = (parts[0], parts[1]) == (scheduled.get("task_id"), scheduled.get("execution_id"))
    if not own_execution and not _can_view_task(task, getattr(context, "current_user", None)
                                               or CurrentUser(id=owner, username=owner, display_name=owner)):
        raise ValueError("当前用户无权读取该任务的执行工件")
    if not resolved.is_file():
        raise FileNotFoundError("任务审核工件不存在")
    return resolved, {"session_id": execution.session_id, "task_id": task.task_id,
                      "execution_id": execution.execution_id}


def _discover_executions(store: EvaluationStore, args: dict, context: Any = None) -> dict:
    from app.api.scheduled_task_routes import _can_view_task
    from app.auth.models import CurrentUser
    from app.scheduled_tasks.service import get_scheduled_task_service

    task_id = str(args.get("task_id") or "")
    if not task_id:
        raise ValueError("请指定工单审核任务 task_id")
    # 先判白名单再判权限：名字相近的任务（如 gd_fault_work_order_audit）不是审核
    # 评测对象，它不产出 ops_audit 工件，冻结的前提就不存在。如果先走权限判定，
    # 这类任务会被报成"无权查看"，把排查引向权限，而真实原因与权限无关。
    if task_id not in AUDIT_TASK_IDS:
        raise ValueError(
            f"{task_id} 不是可评测的工单审核任务；可评测的任务为 "
            + "、".join(sorted(AUDIT_TASK_IDS))
        )
    service = get_scheduled_task_service()
    task = service.get_task(task_id)
    user = getattr(context, "current_user", None) or CurrentUser(id=store.owner_id, username=store.owner_id, display_name=store.owner_id)
    if task is None:
        raise ValueError(f"定时任务不存在: {task_id}")
    if not _can_view_task(task, user):
        raise ValueError(f"当前用户无权查看该定时任务: {task_id}")
    limit = min(50, max(1, int(args.get("limit", 10))))
    registry = get_data_registry().resolve()
    rows = []
    for execution in service.list_executions(task_id=task_id, limit=limit):
        if execution.task_id != task_id or not execution.completed_at:
            continue
        directory = (registry / "scheduled_tasks" / "executions" / safe_file_stem(task_id)
                     / safe_file_stem(execution.execution_id) / "ops_audit")
        if directory.resolve() != directory:
            continue
        snapshots = sorted(directory.glob("original_audit_*.json"))
        paths = [format_agent_path(path) for path in snapshots
                 if path.is_file() and path.resolve().parent == directory]
        data_path = directory / "latest_finished_work_orders_dataset.json"
        audit_path = directory / "latest_finished_work_orders_final_issue_list.json"
        legacy = None
        if not paths and all(path.is_file() and path.resolve().parent == directory for path in (data_path, audit_path)):
            legacy = {"dataset_path": format_agent_path(data_path), "audit_path": format_agent_path(audit_path), "legacy": True}
        rows.append({"execution_id": execution.execution_id, "status": execution.status,
                     "completed_at": execution.completed_at.isoformat(), "original_snapshot_paths": paths,
                     "legacy": legacy})
    return {"task_id": task_id, "executions": rows}


def _source_trace(provenance: dict, declared: dict) -> dict:
    # 子 Agent 的调用记录也保存到已授权的根会话。始终在该会话范围内检索。
    session_id = provenance.get("session_id")
    declared_sessions = {declared.get("session_id"), declared.get("root_session_id")}
    same_execution = all(not declared.get(key) or declared[key] == provenance.get(key)
                         for key in ("task_id", "execution_id"))
    if not session_id or session_id not in declared_sessions or not declared.get("run_id") or not same_execution:
        return {"session_id": session_id, "run_id": None, "status": "unavailable"}
    return {"session_id": session_id, "run_id": str(declared["run_id"]), "status": "linked"}


def _load_pair(store: EvaluationStore, dataset_id: str) -> tuple[dict, dict]:
    dataset = store.get("dataset", dataset_id)
    snapshot = store.get("snapshot", dataset["snapshot_id"])
    if any(obj.get("project_id") != store.project_id or obj.get("owner_id") != store.owner_id
           for obj in (dataset, snapshot)):
        raise ValueError("评测数据集所有者不匹配")
    return dataset, snapshot


def _save_dataset(store: EvaluationStore, snapshot_id: str, snapshot: dict, cases: list[dict],
                  *, parent_id: str | None = None, dataset_name: str | None = None) -> str:
    if not cases:
        raise ValueError("评测数据集不能为空")
    if len({case["id"] for case in cases}) != len(cases):
        raise ValueError("评测案例 ID 重复")
    name = dataset_name or "工单审核评测"
    payload = {
        "schema_version": 2, "owner_id": store.owner_id, "project_id": store.project_id,
        "snapshot_id": snapshot_id, "task_id": snapshot.get("task_id"),
        "source_execution": snapshot.get("source_execution", {}),
        "name": name, "dataset_key": _digest({"snapshot_id": snapshot_id, "name": name}),
        "parent_id": parent_id, "created_at": _now(), "cases": cases,
    }
    did = store.put("dataset", payload)
    _index_dataset(store, did, payload)
    return did


def _index_dataset(store: EvaluationStore, dataset_id: str, dataset: dict) -> dict:
    """轻量索引：列数据集版本族、关联作业时不必整份加载案例数组。

    索引工件按内容寻址，id 与数据集 id 不同，因此用 dataset_id 键查找（见 dataset_index_entry）。
    """
    entry = {
        "dataset_id": dataset_id, "case_count": len(dataset.get("cases") or []),
        **{key: dataset.get(key) for key in ("parent_id", "dataset_key", "name", "snapshot_id", "task_id", "created_at", "stage")},
    }
    store.put("dataset_index", entry)
    return entry


def dataset_index_entry(store: EvaluationStore, dataset_id: str) -> dict:
    """按数据集 id 取轻量索引；旧数据集没有索引时回退到整份读取并补建索引。"""
    for artifact_id in store.list_ids("dataset_index"):
        entry = store.get("dataset_index", artifact_id)
        if isinstance(entry, dict) and entry.get("dataset_id") == dataset_id:
            return entry
    dataset = store.get("dataset", dataset_id)
    return _index_dataset(store, dataset_id, dataset)


def _panel_labels(snapshot: dict, path: Path, cases: list[dict]) -> None:
    from app.services.ops_audit.feedback_ledger import read_records
    from app.services.ops_audit.review_artifacts import issue_list_sha256

    final_hash = issue_list_sha256(snapshot["final"])
    final_path = path.parent / "latest_finished_work_orders_final_issue_list.json"
    decisions = defaultdict(list)
    for record in read_records():
        reviewer = record.get("reviewer") or {}
        if (record.get("channel") != "panel" or not record.get("explicit") or not reviewer.get("user_id")
                or record.get("snapshot_ref") != final_hash or not record.get("source_ref")
                or record.get("outcome") not in {"confirmed", "rejected"}):
            continue
        try:
            if resolve_agent_path(record["source_ref"]) != final_path:
                continue
        except ValueError:
            continue
        item_id = record.get("issue_id") or record.get("item_id")
        if item_id:
            decisions[(record.get("order_code"), item_id)].append(record)
    for case in cases:
        records = decisions.get((case["order_code"], case.get("issue_id")), [])
        verdicts = {record["outcome"] for record in records}
        if len(verdicts) == 1 and case["scope"] == "final_item":
            case["label"] = {"label": "issue" if verdicts == {"confirmed"} else "no_issue",
                             "source": "human_feedback", "evidence": records}


def _legacy_cases(dataset: dict, snapshot: dict) -> list[dict]:
    """Retain old annotations; only explicitly identified final-stage verdicts are reusable."""
    cases = build_cases(snapshot)
    for case in cases:
        old = snapshot.get("labels", {}).get(case["order_code"], {})
        if case["stage"] == FINAL_STAGE and case["scope"] == "order" and old:
            case["legacy_label"] = old
        elif case["stage"] == RANGE_STAGE and old.get("items"):
            case["legacy_labels"] = [item for item in old["items"] if item.get("category") == RANGE_RULE]
    return cases


def _freeze(store: EvaluationStore, context: Any, args: dict) -> dict:
    path, provenance = _authorized_source(context, args.get("audit_path", ""), store.owner_id, args.get("task_id", ""))
    raw = path.read_bytes()
    package = json.loads(raw)
    if not isinstance(package, dict):
        raise ValueError("审核工件必须为 JSON 对象")
    frozen = path.name.startswith("original_audit_") and isinstance(package.get("dataset"), dict)
    profile_origin = None
    if frozen:
        if path.stem != "original_audit_" + sha256(raw).hexdigest():
            raise ValueError("原始审核快照内容校验失败")
        dataset = package["dataset"]
        audit, final = package.get("audit", {}), package.get("final", {})
        profiles = package.get("range_profiles")
        semantic, report_input = package.get("semantic", {}), package.get("report_input", {})
        data_path = path
    elif args.get("legacy"):
        data_path, data_provenance = _authorized_source(context, args.get("dataset_path", ""), store.owner_id, args.get("task_id", ""))
        if provenance != data_provenance or path.parent != data_path.parent:
            raise ValueError("历史审核结果和数据集必须来自同次执行目录")
        dataset = json.loads(data_path.read_text(encoding="utf-8"))
        audit, final, profiles, semantic, report_input = {}, package, None, {}, {}
        # Existing deterministic results may be present in the same authorized directory.
        original = path.parent / "latest_finished_work_orders_deterministic_audit.json"
        if original.is_file():
            original, original_provenance = _authorized_source(
                context, str(original), store.owner_id, args.get("task_id", "")
            )
            if original_provenance != provenance or original.parent != path.parent:
                raise ValueError("历史确定性审核明细与清单归属不一致")
            audit = json.loads(original.read_text(encoding="utf-8"))
            # 历史工件没有冻结量程配置（审核当期未落盘），但确定性审核里确实执行过
            # 量程规则。要让候选实验可复现，必须冻结一份配置；这里读取部署环境当前
            # 生效的 rf_range_profiles.yaml，并显式记录 origin=deployment_current，
            # 不谎称"审核当期配置"——真实漂移风险由该标注暴露给比较结果。
            # 2026-12-09 真实验收发现：此前 legacy 冻结恒为 None，候选实验整体不可用。
            if audit:
                from app.services.ops_audit.evaluation_replay import (
                    RANGE_PROFILES as _DEPLOY_RANGE_PROFILES,
                    _json_profile,
                )

                profiles = _json_profile(_DEPLOY_RANGE_PROFILES)
                profile_origin = "deployment_current"
    else:
        raise ValueError("请提供 original_snapshot_path；缺少原始快照的历史工件须显式 legacy=true")
    selected = args.get("order_codes")
    evidence = order_evidence(dataset)
    if selected is not None:
        if not isinstance(selected, list) or not selected or any(code not in evidence for code in selected):
            raise ValueError("order_codes 必须为冻结批次中存在的工单号")
        evidence = {code: row for code, row in evidence.items() if code in selected}
    snapshot = {
        "schema_version": 2, "owner_id": store.owner_id, "project_id": store.project_id,
        "task_id": provenance.get("task_id"), "source_execution": provenance,
        "source_trace": _source_trace(provenance, package.get("source_execution") or {}),
        "dataset_digest": _digest(dataset), "audit_digest": sha256(raw).hexdigest(),
        "dataset_source": format_agent_path(data_path), "audit_source": format_agent_path(path),
        "original_snapshot_path": format_agent_path(path), "dataset": dataset, "original_audit": audit,
        "final": final, "semantic": semantic, "report_input": report_input, "orders": evidence,
        "range_profiles": profiles, "code_versions": package.get("code_versions", {}) if frozen else {},
        # 量程配置来源：原生快照为冻结于审核当期（None）；legacy 导入读部署当前
        # 配置，标 deployment_current，不冒充当期冻结。
        "range_profiles_origin": (
            None if profiles is None else (profile_origin or "frozen_at_audit")
        ),
        "audit_options": {key: (package.get("source_execution") or {}).get(key, (audit.get("audit_info") or {}).get(key))
                          for key in ("enable_non_visual", "enable_visual")},
        "legacy": not frozen,
    }
    cases = build_cases(snapshot)
    if frozen:
        _panel_labels(snapshot, path, cases)
    sid = store.put("snapshot", snapshot)
    did = _save_dataset(store, sid, snapshot, cases, dataset_name=args.get("name"))
    return {"dataset_id": did, "snapshot_id": sid, "orders": len(evidence), "cases": len(cases),
            "legacy": not frozen, "source_execution": provenance, "source_trace": snapshot["source_trace"],
            "unknown_labels": sum(case["label"]["label"] == "unknown" for case in cases)}


def _section_digest(value: Any, *, unordered_rows: bool = False) -> str:
    """Compare record collections independently of database retrieval order."""
    if unordered_rows and isinstance(value, list):
        return _digest(sorted(_digest(row) for row in value))
    if unordered_rows and isinstance(value, dict):
        return _digest({key: _section_digest(item, unordered_rows=True) for key, item in value.items()})
    return _digest(value)


def _verification(store: EvaluationStore, snapshot_id: str, snapshot: dict, code: str) -> dict:
    """Independently re-fetch exactly one authorized frozen work order from source."""
    from app.services.ops_work_order_audit_engine import WorkOrderDatasetFilter, fetch_dataset, SUP_AUDIT_ORDER_TYPES
    import structlog

    original = snapshot["orders"].get(code)
    if original is None:
        raise ValueError("工单不在本评测样本范围内")
    order_type = original.get("DDWORKINGORDERTYPE")
    dimension_fields = {"devices", "stations"}
    collection_fields = dimension_fields | {"details", "rf_forms", "attachments", "wo_commonfile", "sup_taskitems"}
    current, current_order, coverage = {}, None, {}
    changed, dimension_changes = [], []
    error_type = None
    try:
        current = fetch_dataset(WorkOrderDatasetFilter(limit=1, working_order_codes=[code]),
                                sup_mode=order_type in SUP_AUDIT_ORDER_TYPES, dims_source="source")
        if current.get("orders"):
            current_order = order_evidence(current).get(code)
        coverage = current.get("coverage") or {}
        if current_order is not None:
            differences = {
                key for key in set(original) | set(current_order)
                if _section_digest(original.get(key), unordered_rows=key in collection_fields)
                != _section_digest(current_order.get(key), unordered_rows=key in collection_fields)
            }
            dimension_changes = sorted(differences & dimension_fields)
            changed = sorted(differences - dimension_fields)
        if coverage.get("status") != "complete" or coverage.get("failed_tables"):
            state = "incomplete"
        elif current_order is None:
            state = "not_returned"
        else:
            state = "changed" if changed else "same"
    except Exception as exc:
        structlog.get_logger(__name__).warning("ops_audit_verification_failed", error_type=type(exc).__name__)
        current, coverage, current_order, state = {}, {}, None, "failed"
        error_type = type(exc).__name__
    payload = {"snapshot_id": snapshot_id, "order_code": code, "fetched_at": _now(),
               "source": "ops_source", "status": state, "coverage": coverage,
               "query_info": current.get("query_info", {}), "changed_sections": changed,
               "dimension_changes": dimension_changes, "error_type": error_type,
               "original_digest": _digest(original), "current": current_order}
    vid = store.put("verification", payload)
    return {"verification_id": vid, **{key: value for key, value in payload.items() if key != "current"}}


def _select_case(cases: list[dict], snapshot: dict, args: dict) -> dict:
    by_id = {case["id"]: case for case in cases}
    if args.get("case_id"):
        if args["case_id"] not in by_id:
            raise ValueError("case_id 不在该数据集版本中")
        case = by_id[args["case_id"]]
        if args.get("order_code") and args["order_code"] != case["order_code"]:
            raise ValueError("case_id 与工单号不匹配")
        return case
    code = args.get("order_code", "")
    if code not in snapshot["orders"]:
        raise ValueError("工单不在本评测样本范围内")
    scope = args.get("scope", "order")
    if scope == "rule" and args.get("category"):
        case = make_case(FINAL_STAGE, code, scope, rule_id=args["category"])
    elif scope == "category" and args.get("category"):
        case = make_case(FINAL_STAGE, code, scope, category=args["category"])
    elif scope == "order" and not args.get("category"):
        case = make_case(FINAL_STAGE, code, scope)
    else:
        raise ValueError("按 RF 字段或最终问题评分时先用 cases 查询 case_id；新增漏报使用 scope=rule/category 并填写 category")
    if case["id"] not in by_id:
        cases.append(case)
    return by_id.get(case["id"], case)


def _label(store: EvaluationStore, context: Any, dataset_id: str, dataset: dict, snapshot: dict, args: dict) -> dict:
    if dataset.get("schema_version") != 2:
        raise ValueError("旧数据集请先执行 upgrade 保留历史标签并生成新版本")
    cases = deepcopy(dataset["cases"])
    case = _select_case(cases, snapshot, args)
    if case["label"].get("source") == "human_feedback":
        raise ValueError("已核实的人工标签应通过人工反馈修订")
    source_status = _apply_label(store, context, dataset, snapshot, case, args)
    did = _save_dataset(store, dataset["snapshot_id"], snapshot, cases,
                        parent_id=dataset_id, dataset_name=dataset.get("name"))
    return {"dataset_id": did, "snapshot_id": dataset["snapshot_id"], "case_id": case["id"],
            "label": args.get("label"), "source_status": source_status}


def _evidence_value(order: dict, code: str, path: str) -> Any:
    """标签证据记录的值：字段路径记冻结值，整单引用只记内容指纹。

    整单数据已在冻结快照里；逐标签重复落盘会让数据集版本随标注数膨胀，而数据集
    每次读取都要整份反序列化并校验规范形式。
    """
    if path == order_root_path(code):
        return {"sha256": _digest(order)}
    return evidence_value(order, code, path)


def _apply_label(store: EvaluationStore, context: Any, dataset: dict, snapshot: dict, case: dict, args: dict,
                 *, reviewer: dict | None = None) -> str:
    """校验一条判定并写到 case["label"]，不落盘。传入 reviewer 时记为标注页的人工判定。

    人工判定不要求规范依据与说明；Agent 提交的明确判定必须写明依据，防止凭感觉打标签。
    """
    label = args.get("label")
    if label not in LABEL_STATES:
        raise ValueError("标签须为 issue / no_issue / unknown")
    cause = args.get("cause", "undetermined")
    if cause not in VALID_CAUSES:
        raise ValueError("cause 不属于评测归因类别")
    note, standard = str(args.get("note") or "").strip(), str(args.get("standard_ref") or "").strip()
    paths = args.get("evidence") or []
    if label != "unknown" and not paths:
        raise ValueError("明确判定须提供证据路径")
    if label != "unknown" and reviewer is None and (not note or not standard):
        raise ValueError("明确判定须提供业务规范依据 standard_ref 及判定说明 note")
    code = case["order_code"]
    order = snapshot["orders"][code]
    evidence = [{"path": path, "value": _evidence_value(order, code, path),
                 "source": "original_snapshot"} for path in paths]
    if label != "unknown" and case["scope"] == "rf_field" and field_path(case) not in paths:
        raise ValueError(f"该字段判定需直接引用 {field_path(case)}")
    verification_id = args.get("verification_id")
    source_status = "not_refetched"
    current_paths = args.get("current_evidence") or []
    if current_paths and not verification_id:
        raise ValueError("现查证据须指定 verification_id")
    if verification_id:
        verified = store.get("verification", verification_id)
        if verified["snapshot_id"] != dataset["snapshot_id"] or verified["order_code"] != code:
            raise ValueError("核验工件与当前历史快照、工单不匹配")
        source_status = verified["status"]
        if current_paths and verified.get("current") is None:
            raise ValueError("该核验记录没有现查工单证据")
        evidence.extend({"path": path, "value": _evidence_value(verified["current"], code, path),
                         "source": "current_source", "verification_id": verification_id}
                        for path in current_paths)
    if cause == "data_drift":
        if source_status != "changed" or not current_paths or not paths:
            raise ValueError("数据漂移归因须引用核验发生变化的原始证据与 current_evidence")
        def matched_values(source, selected_paths):
            values = {}
            for path in selected_paths:
                identity = evidence_identity(source, code, path)
                if identity is not None:
                    value = evidence_value(source, code, path)
                    values[identity] = _section_digest(value, unordered_rows=identity[0] == "section")
            return values

        before_values = matched_values(order, paths)
        after_values = matched_values(verified["current"], current_paths)
        if not any(before_values[key] != after_values[key] for key in before_values.keys() & after_values.keys()):
            raise ValueError("漂移证据须对应同一业务字段或同一已核实主键的表单行，且值确实不同")
    previous = case.get("label") or {}
    record = {"label": label, "evidence": evidence, "standard_ref": standard, "note": note, "cause": cause,
              "recorded_at": _now(), "author": store.owner_id,
              "session_id": getattr(context, "session_id", None),
              "verification_id": verification_id, "source_status": source_status}
    if reviewer is None:
        record["source"] = "agent_submitted_feedback"
    else:
        # 人工判定可以修订此前的人工判定；被取代的判定留在版本链上可追溯。
        record.update(source="human_feedback", channel="labeling_page", reviewer=reviewer)
        if previous.get("source") == "human_feedback":
            record["supersedes"] = {key: previous.get(key) for key in ("label", "cause", "author", "recorded_at")}
    case["label"] = record
    return source_status


def _stage_dataset(store: EvaluationStore, dataset_id: str, dataset: dict, snapshot: dict, stage: str) -> tuple[str, list[dict]]:
    if dataset.get("schema_version") != 2:
        raise ValueError("旧数据集请先执行 upgrade")
    if dataset.get("stage"):
        if dataset["stage"] != stage:
            raise ValueError("请选择包含目标评测阶段的原始数据集版本")
        return dataset_id, dataset["cases"]
    cases = [case for case in dataset["cases"] if case["stage"] == stage]
    if not cases:
        raise ValueError("数据集没有适用于该输出阶段的评测案例")
    if len(cases) > 10000:
        raise ValueError("单次实验最多评测 10000 项，请按 order_codes 冻结抽样批次")
    selected = {**dataset, "cases": cases, "parent_id": dataset_id, "stage": stage}
    selected_id = store.put("dataset", selected)
    _index_dataset(store, selected_id, selected)
    return selected_id, cases


def _load_versions() -> dict:
    from app.services.ops_audit.evaluation_replay import audit_code_versions
    from app.utils.path_config import PROJECT_ROOT
    from . import ops_audit_eval_cases

    versions = audit_code_versions()
    versions["scorer"] = sha256(Path(ops_audit_eval_cases.__file__).read_bytes()).hexdigest()
    versions["adapter"] = sha256(Path(__file__).read_bytes()).hexdigest()
    contract = PROJECT_ROOT / "projects/guangdong/data-ops/sync/sync_config.example.json"
    versions["source_row_identity_contract"] = sha256(contract.read_bytes()).hexdigest()
    return versions


_LOADED_VERSIONS = _load_versions()


def _versions() -> dict:
    return dict(_LOADED_VERSIONS)


def _validate_range_spec(spec: dict, context: str) -> None:
    if not isinstance(spec, dict):
        raise ValueError(f"量程配置必须为对象：{context}")
    lower, upper = spec.get("min"), spec.get("max")
    operator = spec.get("operator")
    if operator not in (None, "", ">", ">=", "<", "<="):
        raise ValueError(f"量程比较符无效：{context}")
    if lower is None and upper is None:
        raise ValueError(f"量程缺少边界：{context}")
    if operator in (">", ">=") and lower is None or operator in ("<", "<=") and upper is None:
        raise ValueError(f"量程比较符缺少对应边界：{context}")
    for value in (lower, upper):
        if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
            raise ValueError(f"量程边界必须为有限数值：{context}")
    if lower is not None and upper is not None and lower > upper:
        raise ValueError(f"量程下限大于上限：{context}")


def _candidate_profiles(baseline: dict, args: dict) -> dict:
    """Apply explicit candidate edits to a copy of the frozen profiles."""
    supplied, changes = args.get("profiles"), args.get("profile_changes")
    if (supplied is None) == (changes is None):
        raise ValueError("候选实验须提供 profiles 或 profile_changes，两者选其一")
    candidate = deepcopy(baseline if supplied is None else supplied)
    if changes is not None:
        if not isinstance(changes, list) or not changes:
            raise ValueError("profile_changes 必须为非空数组")
        for change in changes:
            path = change.get("path") if isinstance(change, dict) else None
            if not isinstance(path, list) or not path or "value" not in change:
                raise ValueError("配置修改需要 path 数组和 value")
            if not isinstance(path[0], str) or path[0] not in baseline:
                raise ValueError("配置修改必须从冻结配置的已有分节开始")
            node = candidate
            try:
                for key in path[:-1]:
                    if isinstance(node, list) and type(key) is int and 0 <= key < len(node):
                        node = node[key]
                    elif isinstance(node, dict) and isinstance(key, str) and key in node:
                        node = node[key]
                    else:
                        raise ValueError("不存在的配置路径")
                key = path[-1]
                if isinstance(node, list) and type(key) is int and 0 <= key < len(node):
                    node[key] = change["value"]
                elif isinstance(node, dict) and isinstance(key, str):
                    node[key] = change["value"]
                else:
                    raise ValueError("无效的配置目标")
            except (KeyError, TypeError, IndexError) as exc:
                raise ValueError("候选配置路径无效") from exc
    if not isinstance(candidate, dict) or candidate.keys() != baseline.keys():
        raise ValueError("候选配置必须保留冻结配置的全部顶层分节")
    tables = set()
    for key, value in candidate.items():
        if key.endswith("_weekly_check_profiles"):
            if not isinstance(value, dict):
                raise ValueError(f"周检配置分节无效：{key}")
            for table, profile in value.items():
                if table in tables or not isinstance(profile, dict) or not isinstance(profile.get("fields"), list):
                    raise ValueError(f"周检表单重复或配置无效：{table}")
                tables.add(table)
                fields = [entry.get("field") if isinstance(entry, dict) else None for entry in profile["fields"]]
                if any(not isinstance(field, str) or not field for field in fields) or len(set(fields)) != len(fields):
                    raise ValueError(f"周检字段缺失或重复：{table}")
                for field in profile["fields"]:
                    ranges = field.get("ranges") or {}
                    model_ranges = field.get("model_ranges") or {}
                    if not isinstance(ranges, dict) or not isinstance(model_ranges, dict):
                        raise ValueError(f"量程映射无效：{table}/{field['field']}")
                    for brand, spec in ranges.items():
                        _validate_range_spec(spec, f"{table}/{field['field']}/{brand}")
                    for brand, models in model_ranges.items():
                        if not isinstance(models, dict):
                            raise ValueError(f"型号量程配置无效：{table}/{field['field']}/{brand}")
                        for model, spec in models.items():
                            _validate_range_spec(spec, f"{table}/{field['field']}/{brand}/{model}")
        elif key != "brand_aliases" and value != baseline[key]:
            raise ValueError(f"本次实验仅评价周检量程，不能修改其他规则分节：{key}")
    _canonical_json(candidate)
    return candidate


def _rule_candidate_config(snapshot: dict, args: dict, variant: str) -> dict:
    """规则阶段候选：整份文件覆盖（config_files）或在部署现状上按路径打补丁（config_changes）。

    冻结快照没有存当期全部规则的 YAML（只有量程一份），所以基线取部署当前配置并显式记录，
    候选的 diff 只在两者之间发生——这一点写进 manifest，避免谎称"审核当期配置"。
    """
    from app.services.ops_audit import config as config_module
    from app.services.ops_audit.eval_replay_config import deployment_config_files
    from .ops_audit_eval_replay_runner import ALLOWED_CONFIG_FILES

    supplied, changes = args.get("config_files"), args.get("config_changes")
    if variant == "baseline" and (supplied is not None or changes is not None):
        raise ValueError("基准实验使用部署当前规则配置，不能同时提供候选修改")
    if variant == "candidate" and supplied is None and not changes:
        raise ValueError("候选实验须提供 config_files 或 config_changes")
    if supplied is not None:
        if not isinstance(supplied, dict) or not supplied:
            raise ValueError("config_files 须为非空对象")
        unknown = sorted(set(supplied) - set(ALLOWED_CONFIG_FILES))
        if unknown:
            raise ValueError(f"不允许替换的配置文件：{'、'.join(unknown)}")
        files = {name: str(text) for name, text in supplied.items()}
    else:
        files = deployment_config_files()
    if changes:
        import yaml

        for change in changes:
            path = change.get("path") if isinstance(change, dict) else None
            if not isinstance(path, list) or len(path) < 2 or "value" not in change:
                raise ValueError("配置修改需要至少两段 path 与 value")
            name = path[0]
            if name not in files:
                raise ValueError(f"配置文件不在可修改范围：{name}")
            document = yaml.safe_load(files[name]) or {}
            node = document
            for key in path[1:-1]:
                if isinstance(node, list) and type(key) is int and 0 <= key < len(node):
                    node = node[key]
                elif isinstance(node, dict) and key in node:
                    node = node[key]
                else:
                    raise ValueError(f"不存在的配置路径：{'/'.join(map(str, path))}")
            last = path[-1]
            if isinstance(node, list) and type(last) is int and 0 <= last < len(node):
                node[last] = change["value"]
            elif isinstance(node, dict) and isinstance(last, str):
                node[last] = change["value"]
            else:
                raise ValueError(f"无效的配置目标：{'/'.join(map(str, path))}")
            files[name] = yaml.safe_dump(document, allow_unicode=True, sort_keys=False)
    _canonical_json(files)
    # 计划变化声明：候选改了哪些配置文件（整体覆盖=所给文件；按路径补丁=涉及的文件）。
    if supplied is not None:
        declared_files = sorted(files)
    elif changes:
        declared_files = sorted({change["path"][0] for change in changes})
    else:
        declared_files = None  # 基准使用部署当前配置，无候选声明
    return {"files": files, "baseline_origin": "deployment_current" if changes else "candidate_supplied",
            "declared_files": declared_files}


def _prepare_rule_stage(store: EvaluationStore, dataset: dict, snapshot: dict, stage: str) -> tuple[dict, dict]:
    """规则阶段的固定案例集合要在提交时算好并随数据集版本一起冻结。"""
    if stage != RULE_STAGE:
        return dataset, snapshot
    if dataset.get("cases") and all(case.get("stage") == RULE_STAGE for case in dataset["cases"]):
        return dataset, snapshot
    from .ops_audit_eval_replay_runner import ReplayRequest, run_subprocess

    baseline = run_subprocess(ReplayRequest(dataset=snapshot["dataset"], order_codes=list(snapshot["orders"])))
    if not baseline.ok:
        raise ValueError(f"基准重跑失败，无法确定固定案例集合：{baseline.status}")
    cases = build_rule_cases(snapshot, baseline.issues)
    if not cases:
        raise ValueError("规则阶段没有可评测的案例")
    # 基准重跑结果同时留档：候选比较要拿它当基线，不能每次重跑。
    baseline_id = store.put("rule_baseline", {
        "snapshot_id": dataset["snapshot_id"], "issues": baseline.issues,
        "order_count": baseline.order_count, "failed_orders": baseline.failed_orders,
        "config_sha256": baseline.config_sha256, "code_versions": baseline.code_versions,
        "case_count": len(cases),
    })
    return {**dataset, "cases": cases, "rule_baseline_id": baseline_id}, snapshot


def _registered_worktree(path: Any) -> Path | None:
    """候选代码工作树：只接受本仓库已登记的 worktree，避免执行任意路径下的代码。"""
    if not path:
        return None
    candidate = Path(str(path)).resolve()
    registry = _registered_worktrees()
    if registry and candidate not in registry:
        raise ValueError("候选代码工作树不在本仓库已登记的工作树列表中")
    if not (candidate / "backend" / "app").is_dir():
        raise ValueError("候选代码工作树须是含 backend/app 的仓库工作树")
    return candidate


def _registered_worktrees() -> set[Path]:
    """从 .git/worktrees 读取已登记工作树；读取不到时退化为只允许当前仓库根。"""
    from app.utils.path_config import PROJECT_ROOT

    roots = {PROJECT_ROOT.resolve()}
    try:
        listing = subprocess_worktree_list(PROJECT_ROOT)
    except Exception:
        listing = []
    roots.update(path.resolve() for path in listing if (path / "backend" / "app").is_dir())
    return roots


def subprocess_worktree_list(root: Path) -> list[Path]:
    """读取 git worktree 列表；用参数数组调用，没有 shell 拼接。"""
    import subprocess

    completed = subprocess.run(["git", "-C", str(root), "worktree", "list", "--porcelain"],
                               capture_output=True, text=True, timeout=15)
    if completed.returncode != 0:
        return []
    return [Path(line.split(" ", 1)[1]) for line in completed.stdout.splitlines() if line.startswith("worktree ")]


def _submit(store: EvaluationStore, args: dict, action: str) -> dict:
    dataset_id = args.get("dataset_id", "")
    dataset, snapshot = _load_pair(store, dataset_id)
    requested_stage = args.get("stage")
    stage = FINAL_STAGE if action == "score" else (requested_stage or RANGE_STAGE)
    variant = "historical" if action == "score" else args.get("variant", "baseline")
    profiles, rule_config = None, None
    declared_changes: list | None = None
    if stage == RANGE_STAGE:
        if variant not in {"baseline", "candidate"} or not snapshot.get("range_profiles"):
            raise ValueError("候选重放需要冻结的规则配置及 baseline/candidate 版本")
        profiles = snapshot["range_profiles"]
        if snapshot.get("audit_options", {}).get("enable_non_visual") is False:
            raise ValueError("原审核关闭了非视觉规则，请选择包含规则审核的执行")
        if variant == "baseline" and (args.get("profiles") is not None or args.get("profile_changes") is not None):
            raise ValueError("基准实验使用原始冻结配置")
        if variant == "candidate":
            profiles = _candidate_profiles(profiles, args)
            # 计划变化声明随配置留档：比较时核对实际差异是否恰为声明的路径集合
            # （整体覆盖 profiles 时声明为空列表，视为未声明具体路径）。
            if args.get("profile_changes") is not None:
                declared_changes = [list(change["path"]) for change in args["profile_changes"]]
            elif args.get("profiles") is not None:
                declared_changes = []
    elif stage == RULE_STAGE:
        # 确定性规则阶段：配置按整份文件替换，或按路径在冻结快照上打补丁。
        if variant not in {"baseline", "candidate"}:
            raise ValueError("规则阶段实验需要 baseline 或 candidate 版本")
        rule_config = _rule_candidate_config(snapshot, args, variant)
    elif stage != FINAL_STAGE:
        raise ValueError(f"不支持的评测阶段：{stage}")
    dataset, snapshot = _prepare_rule_stage(store, dataset, snapshot, stage)
    selected_id, _ = _stage_dataset(store, dataset_id, dataset, snapshot, stage)
    profile_id = store.put("profile", {"profiles": profiles,
                                       "declared_changes": declared_changes}) if profiles is not None else None
    config_id = store.put("rule_config", rule_config) if rule_config is not None else None
    execution_snapshot = {"source_snapshot_id": dataset["snapshot_id"], "variant": variant,
                          "stage": stage, "profile_id": profile_id, "config_id": config_id,
                          "code_worktree": args.get("code_worktree"), "versions": _versions()}
    execution_id = store.put("snapshot", execution_snapshot)
    job = get_evaluation_jobs().submit(store.project_id, store.owner_id, JOB_KIND,
                                       {"dataset_id": selected_id, "snapshot_id": execution_id})
    return {"job_id": job.job_id, "status": job.status, "dataset_id": selected_id,
            "profile_id": profile_id, "config_id": config_id, "variant": variant, "stage": stage}


def _prepare_run(store: EvaluationStore, job: EvaluationJob) -> tuple[dict, dict, dict, RunManifest]:
    dataset = store.get("dataset", job.request["dataset_id"])
    execution = store.get("snapshot", job.request["snapshot_id"])
    snapshot = store.get("snapshot", dataset["snapshot_id"])
    if (execution["source_snapshot_id"] != dataset["snapshot_id"] or
            any(obj.get("owner_id") != store.owner_id or obj.get("project_id") != store.project_id
                for obj in (dataset, snapshot))):
        raise ValueError("评测作业输入与冻结数据集不匹配")
    if execution["versions"] != _versions():
        raise EvaluationRequestError("提交后执行代码已变更，请使用当前版本重新提交评测")
    stage, variant = execution["stage"], execution["variant"]
    profiles = store.get("profile", execution["profile_id"])["profiles"] if execution["profile_id"] else None
    diagnostics = {}
    if stage == RANGE_STAGE:
        from app.services.ops_audit.evaluation_replay import replay_range_rules

        replay = replay_range_rules(snapshot["dataset"], profiles=profiles,
                                    order_codes=set(snapshot["orders"]), continue_on_order_error=True,
                                    weekly_only=True)
        output = range_outputs(dataset["cases"], replay)
        additional = additional_range_checks(dataset["cases"], replay)
        diagnostics = {"additional_range_checks": additional, "failed_orders": replay["failed_orders"]}
        kind = "rule_model"
    elif stage == RULE_STAGE:
        # 确定性规则阶段在独立子进程里重跑，配置与代码都不污染本进程。
        from .ops_audit_eval_replay_runner import ReplayRequest, run_subprocess

        config = store.get("rule_config", execution["config_id"]) if execution.get("config_id") else None
        worktree = _registered_worktree(execution.get("code_worktree"))
        replay = run_subprocess(
            ReplayRequest(dataset=snapshot["dataset"], order_codes=list(snapshot["orders"]),
                          config_files=(config or {}).get("files") or {}),
            worktree=worktree,
        )
        if not replay.ok:
            raise EvaluationRequestError(f"规则阶段重跑失败：{replay.status}")
        output = rule_outputs(dataset["cases"], replay.issues, replay.failed_orders)
        additional = additional_rule_issues(dataset["cases"], replay.issues)
        diagnostics = {"additional_rule_issues": additional, "failed_orders": replay.failed_orders,
                       "config_sha256": replay.config_sha256, "config_applied": replay.config_applied,
                       "replayed_code_versions": replay.code_versions, "order_count": replay.order_count}
        kind = "rule_model"
    elif stage == FINAL_STAGE and variant == "historical":
        output = historical_outputs(dataset["cases"], snapshot)
        kind = "task_result"
    else:
        raise ValueError("评测输出阶段与执行版本不匹配")
    versions = {"code": execution["versions"], "source_code": snapshot.get("code_versions"),
                "profiles_sha256": _digest(profiles) if profiles is not None else None,
                "profile_id": execution["profile_id"], "model": None, "variant": variant,
                "config_id": execution.get("config_id"), "code_worktree": execution.get("code_worktree"),
                "source_snapshot_id": dataset["snapshot_id"], "dataset_digest": snapshot.get("dataset_digest"),
                "source_execution": snapshot.get("source_execution"), "execution_attempt": job.attempt,
                "source_range_checker_matches": (
                    snapshot["code_versions"].get("range_checker") == execution["versions"].get("range_checker")
                    if snapshot.get("code_versions", {}).get("range_checker") else None
                )}
    details = {}
    if diagnostics:
        if stage == RULE_STAGE:
            additional = diagnostics["additional_rule_issues"]
            details = {"diagnostics_id": store.put("replay_details", diagnostics),
                       "additional_check_count": len(additional), "additional_hit_count": len(additional),
                       "failed_order_count": len(diagnostics["failed_orders"]),
                       "config_applied": diagnostics["config_applied"],
                       "config_sha256": diagnostics["config_sha256"],
                       "replayed_code_versions": diagnostics["replayed_code_versions"]}
        else:
            additional = diagnostics["additional_range_checks"]
            details = {"diagnostics_id": store.put("replay_details", diagnostics),
                       "additional_check_count": len(additional),
                       "additional_hit_count": sum(row["status"] == "issue" for row in additional),
                       "failed_order_count": len(diagnostics["failed_orders"])}
    manifest = RunManifest(EvaluationTarget(kind, snapshot["audit_digest"]), EVALUATOR, stage, versions,
                           source_trace=snapshot.get("source_trace"), job_id=job.job_id,
                           execution_details=details)
    return dataset, execution, output, manifest


async def run_audit_evaluation_job(job: EvaluationJob, progress) -> dict:
    store = await asyncio.to_thread(
        lambda: EvaluationStore(get_data_registry() / "evaluations", job.project_id, job.owner_id)
    )
    await progress(0)
    started = time.monotonic()
    dataset, execution, outputs, manifest = await asyncio.to_thread(_prepare_run, store, job)
    manifest = replace(manifest, execution_details={**manifest.execution_details,
        "prepare_duration_ms": round((time.monotonic() - started) * 1000, 2)})

    async def on_progress(done: int, total: int) -> None:
        # Persist progress in percent increments to avoid one SQLite transaction per case.
        percent = min(99, int(done * 100 / total))
        if done == total or percent != int((done - 1) * 100 / total):
            await progress(percent)

    run_id = await run_evaluation(store, job.request["dataset_id"], job.request["snapshot_id"],
                                  lambda case, _: outputs[case["id"]], score_case,
                                  manifest=manifest, on_progress=on_progress, continue_on_case_error=True)
    return {"run_id": run_id, "variant": execution["variant"], "stage": execution["stage"],
            "case_count": len(dataset["cases"])}


def _run_details(store: EvaluationStore, run_id: str) -> tuple[dict, dict, dict]:
    run = store.get("run", run_id)
    manifest = run.get("manifest")
    if not manifest:
        raise ValueError("旧实验缺少逐项评分与版本清单，请使用新数据集重新评测")
    job_id = manifest.get("job_id")
    if job_id:
        job = get_evaluation_jobs().get(job_id, store.project_id, store.owner_id)
        if job is None or job.status != "completed" or (job.result or {}).get("run_id") != run_id:
            raise ValueError("该评测结果没有已完成且匹配的作业记录")
    dataset = store.get("dataset", run["dataset_id"])
    scores = read_case_scores(store, run, {case["id"] for case in dataset["cases"]})
    return run, dataset, scores


def _flat_profile_changes(baseline: Any, candidate: Any, prefix: tuple = ()) -> list[dict]:
    """冻结基线与候选配置的扁平差异（路径、旧值、新值），作为计划变化的实际生效证据。"""
    if isinstance(baseline, dict) and isinstance(candidate, dict):
        changes = []
        for key in sorted(set(baseline) | set(candidate), key=str):
            changes.extend(_flat_profile_changes(baseline.get(key), candidate.get(key),
                                                 (*prefix, str(key))))
        return changes
    if isinstance(baseline, list) and isinstance(candidate, list):
        changes = []
        for index in range(max(len(baseline), len(candidate))):
            changes.extend(_flat_profile_changes(
                baseline[index] if index < len(baseline) else None,
                candidate[index] if index < len(candidate) else None,
                (*prefix, index)))
        return changes
    if baseline != candidate:
        return [{"path": [str(part) for part in prefix],
                 "baseline": baseline, "candidate": candidate}]
    return []


def _range_planned_changes(store: EvaluationStore, left: dict, right: dict
                           ) -> tuple[list[dict] | None, list[str]]:
    """量程阶段计划变化：实际差异必须与候选声明完全一致（路径集合相等）才可归因。

    返回 ``(planned_changes, unverified_ids)``：planned 为 None 或 unverified 非空
    表示不可归因（缺失配置、计划外分节、声明与实际不符、整体覆盖未声明路径）。
    同配置（无实际差异）视为复现检查，不算未验证。
    """
    left_row = store.get("profile", left["profile_id"]) if left.get("profile_id") else None
    right_row = store.get("profile", right["profile_id"]) if right.get("profile_id") else None
    left_profiles = (left_row or {}).get("profiles")
    right_profiles = (right_row or {}).get("profiles")
    if left_profiles is None or right_profiles is None:
        return None, ["profile_missing"]
    changes = _flat_profile_changes(left_profiles, right_profiles)
    if not changes:
        return [], []  # 同配置：无实际差异，报告按复现检查处理
    outside = [item for item in changes
               if not str(item["path"][0]).endswith("_weekly_check_profiles")]
    declared = (right_row or {}).get("declared_changes")
    declared_paths = {tuple(str(part) for part in path) for path in declared} \
        if isinstance(declared, list) and all(isinstance(path, list) for path in declared) else None
    actual_paths = {tuple(item["path"]) for item in changes}
    if outside or declared_paths is None or actual_paths != declared_paths:
        unverified = ["/".join(item["path"]) for item in changes]
        if declared_paths is not None and not outside:
            unverified = sorted({"/".join(path) for path in actual_paths ^ declared_paths})
        return None, unverified or ["range_threshold"]
    return [{"item": "range_threshold",
             "baseline": left.get("profiles_sha256"), "candidate": right.get("profiles_sha256"),
             "applied": left.get("profiles_sha256") != right.get("profiles_sha256"),
             "changes": changes[:50], "change_count": len(changes)}], []


def _rule_planned_changes(store: EvaluationStore, left: dict, right: dict,
                          left_details: dict, right_details: dict
                          ) -> tuple[list[dict] | None, list[str]]:
    """规则阶段计划变化：实际变动的配置文件必须都在候选声明范围内。"""
    baseline_sha = left_details.get("config_sha256")
    candidate_sha = right_details.get("config_sha256")
    if not baseline_sha or not candidate_sha:
        return None, ["config_sha256_missing"]
    left_row = store.get("rule_config", left["config_id"]) if left.get("config_id") else None
    right_row = store.get("rule_config", right["config_id"]) if right.get("config_id") else None
    changed_files = None
    if isinstance(left_row, dict) and isinstance(right_row, dict):
        left_files = left_row.get("files") or {}
        right_files = right_row.get("files") or {}
        changed_files = sorted(name for name in set(left_files) | set(right_files)
                               if left_files.get(name) != right_files.get(name))
    declared_files = (right_row or {}).get("declared_files")
    if changed_files is None or declared_files is None:
        return None, [f"rule_config:{name}" for name in (changed_files or [])] or ["rule_config_unverifiable"]
    if not set(changed_files) <= set(declared_files):
        outside = sorted(set(changed_files) - set(declared_files))
        return None, [f"rule_config:{name}" for name in outside]
    return [{"item": "rule_config",
             "baseline": baseline_sha, "candidate": candidate_sha,
             "applied": bool(right_details.get("config_applied")),
             "baseline_origin": (right_row or {}).get("baseline_origin"),
             "changed_files": changed_files}], []


def _outside_hit_ids(rows: list[dict]) -> list[str]:
    ids = []
    for row in rows:
        code = str(row.get("working_order_code") or row.get("order_code") or "")
        tail = [str(row[key]) for key in ("table", "row_index", "field", "rule_id", "issue_id")
                if row.get(key) is not None]
        ids.append(".".join([code, *tail]))
    return ids


def _outside_hits(store: EvaluationStore, details: dict) -> list[str]:
    """范围外新增命中：候选在冻结案例集合之外给出的判断（列明定位 ID）。"""
    diagnostics_id = (details or {}).get("diagnostics_id")
    if not diagnostics_id:
        return []
    try:
        diagnostics = store.get("replay_details", diagnostics_id)
    except (FileNotFoundError, ValueError):
        return []
    if "additional_range_checks" in diagnostics:
        rows = [row for row in diagnostics.get("additional_range_checks") or []
                if row.get("status") == "issue"]
    else:
        rows = diagnostics.get("additional_rule_issues") or []
    return _outside_hit_ids(rows)


def _shared_report_review(result: dict, store: EvaluationStore, right_details: dict) -> list[dict]:
    """待复核条目：丢失覆盖、新增漏报（含高风险）与范围外新增命中，列明 ID。"""
    changes = result["changes"]
    review = []
    for kind in ("lost_coverage", "new_false_negatives", "high_risk_new_false_negatives"):
        case_ids = changes.get(kind) or []
        if case_ids:
            review.append({"kind": kind, "case_ids": case_ids, "count": len(case_ids)})
    outside = _outside_hits(store, right_details)
    if outside:
        review.append({"kind": "added_hits_outside_cohort",
                       "case_ids": outside, "count": len(outside)})
    return review


def _compare(store: EvaluationStore, args: dict) -> dict:
    baseline_id, candidate_id = args.get("baseline_run_id", ""), args.get("candidate_run_id", "")
    baseline, dataset, before = _run_details(store, baseline_id)
    candidate, _, after = _run_details(store, candidate_id)
    require_comparable_runs(baseline, candidate)
    left, right = baseline["manifest"]["versions"], candidate["manifest"]["versions"]
    if (left["variant"], right["variant"]) != ("baseline", "candidate"):
        raise ValueError("请比较同一冻结数据集的基准、候选实验")
    # 代码版本必须一致，除非候选显式声明了另一份工作树——那种情况下的差异就是被评测对象本身。
    if left["code"] != right["code"] and not right.get("code_worktree"):
        raise ValueError("请比较同一代码版本和冻结数据集的基准、候选配置实验")
    result = paired_comparison(dataset["cases"], before, after, baseline["outputs"], candidate["outputs"])
    left_details = baseline["manifest"].get("execution_details", {})
    right_details = candidate["manifest"].get("execution_details", {})
    result["additional_checks"] = {"baseline": left_details.get("additional_check_count", 0),
                                   "candidate": right_details.get("additional_check_count", 0),
                                   "candidate_hits": right_details.get("additional_hit_count", 0)}
    if any(details.get("additional_check_count") for details in (left_details, right_details)):
        result["review_blockers"].append("checks_outside_frozen_cohort")
    if any(details.get("failed_order_count") for details in (left_details, right_details)):
        result["review_blockers"].append("replay_failed_orders")
    # 代码工作树实验：代码与配置指纹必须随比较一起落档，人工审阅时要能对上具体版本。
    if right.get("code_worktree"):
        result["review_blockers"].append("candidate_code_worktree")
    result["code_versions"] = {"baseline": left.get("code"), "candidate": right.get("code"),
                               "candidate_worktree": right.get("code_worktree")}
    result["config"] = {"baseline_sha256": left_details.get("config_sha256"),
                        "candidate_sha256": right_details.get("config_sha256"),
                        "candidate_applied": right_details.get("config_applied")}
    comparison = {"baseline_run_id": baseline_id, "candidate_run_id": candidate_id,
                  "dataset_id": baseline["dataset_id"], "dataset_name": dataset.get("name"),
                  "task_id": dataset.get("task_id"), "source_execution": dataset.get("source_execution"),
                  "created_at": _now(), "output_stage": baseline["manifest"]["output_stage"], **result}
    # 共享差异报告（main 的通用投影）：comparison 直接使用 A 的 compare_runs 结果
    # （配对均值、四态、零配对、逐例关系与差值）；业务判据 correct；证据用表行定位。
    # lost_coverage（规则不再给判断）单列，不与 A 的 lost_scoring（失去评分）混用；
    # 计划变化按输出阶段与声明逐项核实：无法归因时报告仍产出（旧记录可查），
    # 但显式标记不可比（comparable=false + 计划外变化列明），不给正式修复结论。
    stage = baseline["manifest"]["output_stage"]
    if stage == RANGE_STAGE:
        planned_changes, unverified = _range_planned_changes(store, left, right)
    elif stage == RULE_STAGE:
        planned_changes, unverified = _rule_planned_changes(store, left, right,
                                                           left_details, right_details)
    else:
        planned_changes, unverified = [], []  # 最终历史阶段：同源复现，无计划变化
    if unverified:
        result["review_blockers"].append("shared_report_planned_change_unverified")
        planned_changes = []
    extra_review = _shared_report_review(result, store, right_details)
    if unverified:
        extra_review = [{"kind": "shared_report_planned_change_unverified",
                         "case_ids": unverified, "count": len(unverified)}] + extra_review
    try:
        from app.agent.evaluation.diff_report import build_comparison_report
        from app.agent.evaluation.runner import compare_runs

        def _expected_of(case):
            return (case.get("label") or {}).get("label")

        a_comparison = asdict(compare_runs(store, baseline_id, candidate_id))
        comparison["shared_report"] = build_comparison_report(
            scenario=f"gd_ops_audit_{stage}",
            stage=stage,
            dataset_id=baseline["dataset_id"],
            dataset_name=dataset.get("name"),
            dataset_digest=left.get("dataset_digest"),
            baseline={"job_id": (baseline["manifest"] or {}).get("job_id"),
                      "run_id": baseline_id, "snapshot_id": baseline.get("snapshot_id"),
                      "evaluator": baseline["manifest"].get("evaluator"),
                      "versions": left, "scores": before, "outputs": baseline["outputs"],
                      "dataset_digest": left.get("dataset_digest")},
            candidate={"job_id": (candidate["manifest"] or {}).get("job_id"),
                       "run_id": candidate_id, "snapshot_id": candidate.get("snapshot_id"),
                       "evaluator": candidate["manifest"].get("evaluator"),
                       "versions": right, "scores": after, "outputs": candidate["outputs"],
                       "dataset_digest": right.get("dataset_digest")},
            comparison=a_comparison,
            dataset_cases=dataset["cases"],
            planned_changes=planned_changes,
            binary_metric="correct",
            expected_of=_expected_of,
            evidence_of=case_evidence,
            extra_review=extra_review,
            extra_fatal_reasons=(
                ["shared_report_planned_change_unverified"] if unverified else None),
        )
    except ImportError:
        # main 共享模块尚未合入广东分支（见 C2 交接的跨树流程）：增量报告缺席时
        # 单列显式阻断，不推翻已完成的重放比较；合入后本分支自动出现报告。
        result["review_blockers"].append("shared_report_module_not_merged")
    except ValueError as exc:
        # 二元判据值非法等投影问题不能推翻已完成的重放比较；单列待复核。
        result["review_blockers"].append(f"shared_report_projection_failed:{exc}")
    cid = store.put("audit_comparison", comparison)
    return {"comparison_id": cid, "comparison": comparison}


def _page(rows: list, args: dict) -> dict:
    offset = max(0, int(args.get("offset", 0)))
    limit = min(100, max(1, int(args.get("limit", 30))))
    return {"items": rows[offset:offset + limit], "total": len(rows),
            "next_offset": offset + limit if offset + limit < len(rows) else None}


def _trace_page(snapshot: dict, args: dict) -> dict:
    from app.services.model_trajectory import ModelTrajectoryStore

    trace = snapshot.get("source_trace") or {}
    if trace.get("status") != "linked":
        return {"source_trace": trace, "records": [], "status": "unavailable"}
    page = ModelTrajectoryStore().read(trace["session_id"], before=args.get("before"), limit=min(100, max(1, int(args.get("limit", 50)))))
    records = []
    for row in page["records"]:
        if row.get("run_id") == trace["run_id"]:
            records.append({key: row.get(key) for key in ("request_id", "session_id", "run_id", "source", "provider", "model", "status", "duration_ms", "started_at")})
            records[-1]["usage"] = (row.get("response") or {}).get("usage")
    return {"source_trace": trace, "records": records, "has_more": page["has_more"],
            "before": page["oldest_request_id"], "status": "available" if records else "no_matching_records_on_page"}


def _orders(dataset: dict) -> dict[str, dict]:
    return orders(dataset)


def _metric(labels: dict, predictions: dict) -> dict:
    # Kept for callers of the original offline score helper.
    results = [asdict(score_case({"label": label, "order_code": key},
                                 {"prediction": predictions.get(key, "unsupported")})) for key, label in labels.items()]
    return summarize(results)


class GuangdongOpsAuditEvaluationTool(LLMTool):
    def __init__(self) -> None:
        super().__init__(
            name="gd_ops_audit_evaluation", category=ToolCategory.ANALYSIS, version="0.2.0", requires_context=True,
            description="广东工单审核评测：独立核验源数据、逐项标注、历史评分和冻结规则候选实验。",
            function_schema={"name": "gd_ops_audit_evaluation", "description": "工单评测与规则实验，先 view_skill: gd-ops-audit-evaluation。重放使用冻结数据；verify 只读回查指定工单。",
                             "parameters": {"type": "object", "properties": {
                                 "action": {"type": "string", "enum": ["executions", "freeze", "datasets", "upgrade", "read", "cases", "verify", "label", "score", "run", "jobs", "job", "cancel", "result", "trace", "compare", "list", "diagnose", "worklist"]},
                                 "audit_path": {"type": "string"}, "dataset_path": {"type": "string"}, "legacy": {"type": "boolean"},
                                 "name": {"type": "string"}, "order_codes": {"type": "array", "items": {"type": "string"}},
                                 "dataset_id": {"type": "string"}, "order_code": {"type": "string"}, "case_id": {"type": "string"}, "field": {"type": "string"},
                                 "stage": {"type": "string", "enum": [FINAL_STAGE, RANGE_STAGE, RULE_STAGE]},
                                 "kind": {"type": "string", "enum": list(WORKLIST_KINDS)},
                                 "rule_id": {"type": "string"}, "case_scope": {"type": "string"},
                                 "scope": {"type": "string", "enum": ["order", "rule", "category"]}, "category": {"type": "string"},
                                 "label": {"type": "string", "enum": sorted(LABEL_STATES)}, "evidence": {"type": "array", "items": {"type": "string"}},
                                 "standard_ref": {"type": "string"}, "note": {"type": "string"}, "cause": {"type": "string", "enum": sorted(VALID_CAUSES)},
                                 "verification_id": {"type": "string"}, "current_evidence": {"type": "array", "items": {"type": "string"}},
                                 "variant": {"type": "string", "enum": ["baseline", "candidate"]}, "profiles": {"type": "object"},
                                 "profile_changes": {"type": "array", "items": {"type": "object", "properties": {
                                     "path": {"type": "array", "items": {"oneOf": [{"type": "string"}, {"type": "integer"}]}},
                                     "value": {},
                                 }, "required": ["path", "value"]}},
                                 "config_files": {"type": "object", "description": "候选实验：整份替换规则配置（文件名 → 文本）"},
                                 "config_changes": {"type": "array", "description": "候选实验：按路径修改规则配置",
                                                    "items": {"type": "object", "properties": {
                                                        "path": {"type": "array", "items": {"oneOf": [{"type": "string"}, {"type": "integer"}]}},
                                                        "value": {},
                                                    }, "required": ["path", "value"]}},
                                 "code_worktree": {"type": "string", "description": "候选代码工作树（须为本仓库已登记工作树）"},
                                 "job_id": {"type": "string"}, "run_id": {"type": "string"}, "baseline_run_id": {"type": "string"}, "candidate_run_id": {"type": "string"},
                                 "task_id": {"type": "string"}, "month": {"type": "string"}, "offset": {"type": "integer"}, "limit": {"type": "integer"}, "before": {"type": "string"},
                             }, "required": ["action"]}},
        )

    async def execute(self, context=None, action: str = "", **args: Any) -> dict:
        try:
            data = await asyncio.to_thread(self._execute_sync, context, action, args)
            status, ok = "success", True
            summary = f"工单评测操作 {action} 完成"
            # 规范（query-tool-development §2/§3）：summary 给出足以决定下一步的事实。
            # 核验未完成或覆盖不完整时不得只说"完成"——决定性限制不能只放在 data 里。
            state = data.get("status") if isinstance(data, dict) else None
            if action == "verify" and state:
                order_code = data.get("order_code")
                if state == "failed":
                    status, ok = "failed", False
                    summary = (
                        f"工单核验未完成：源库回查失败（{data.get('error_type') or '原因未知'}），"
                        f"工单 {order_code} 的当前状态无法确认"
                    )
                elif state == "incomplete":
                    status = "partial"
                    summary = (
                        f"工单核验已完成但覆盖不完整：工单 {order_code} 部分表回查失败"
                        "（失败表见 data.coverage.failed_tables）"
                    )
                elif state == "changed":
                    summary = f"工单核验完成：工单 {order_code} 当前内容较快照已变化（变化章节见 data.changed_sections）"
                elif state == "same":
                    summary = f"工单核验完成：工单 {order_code} 当前内容与快照一致"
                else:
                    summary = f"工单核验完成：工单 {order_code} 状态 {state}"
            elif isinstance(data, dict) and data.get("value") is None and state and "verification_id" in data:
                summary = f"评测字段未取回：核验状态 {state}，value 为 null（不代表取值为空）"
            return {"status": status, "success": ok, "summary": summary, "data": data,
                    "metadata": {"tool_name": self.name, "generator": self.name}}
        except Exception as exc:
            # 规范 §2/§3：失败且未获得结果时 data 为 null；错误去连接信息后保留纠正指引
            reason = sanitize_error_text(exc)
            return {"status": "failed", "success": False, "summary": f"工单评测操作失败：{reason}",
                    "data": None, "metadata": {"tool_name": self.name, "error": reason, "error_type": type(exc).__name__}}

    def _execute_sync(self, context: Any, action: str, args: dict) -> dict:
        store = _store(context)
        if action == "freeze":
            return _freeze(store, context, args)
        if action == "executions":
            return _discover_executions(store, args)
        if action == "datasets":
            rows = []
            for artifact_id in store.list_ids("dataset"):
                dataset = store.get("dataset", artifact_id)
                if dataset.get("stage") or (args.get("task_id") and dataset.get("task_id") != args["task_id"]):
                    continue
                rows.append({"dataset_id": artifact_id, "name": dataset.get("name"),
                             "parent_id": dataset.get("parent_id"), "dataset_key": dataset.get("dataset_key"),
                             "snapshot_id": dataset.get("snapshot_id"), "task_id": dataset.get("task_id"),
                             "created_at": dataset.get("created_at"), "case_count": len(dataset.get("cases", [])),
                             "schema_version": dataset.get("schema_version", 1)})
            return _page(sorted(rows, key=lambda row: row.get("created_at") or "", reverse=True), args)
        if action in {"run", "score"}:
            return _submit(store, args, action)
        if action == "jobs":
            offset = max(0, int(args.get("offset", 0)))
            limit = min(100, max(1, int(args.get("limit", 30))))
            jobs, total = get_evaluation_jobs().list_jobs(store.project_id, store.owner_id, kind=JOB_KIND,
                                                         offset=offset, limit=limit)
            items = []
            for job in jobs:
                data = asdict(job)
                data.pop("request")
                items.append(data)
            return {"items": items, "total": total, "next_offset": offset + limit if offset + limit < total else None}
        if action in {"job", "cancel"}:
            jobs = get_evaluation_jobs()
            lookup = jobs.cancel if action == "cancel" else jobs.get
            job = lookup(args.get("job_id", ""), store.project_id, store.owner_id)
            if job is None:
                raise ValueError("评测作业不存在或无读取权限")
            data = asdict(job)
            data.pop("request")
            data["attempts"] = jobs.attempts(job.job_id, store.project_id, store.owner_id)
            return data
        if action == "compare":
            return _compare(store, args)
        if action == "list":
            records = []
            for artifact_id in store.list_ids("audit_comparison"):
                record = store.get("audit_comparison", artifact_id)
                if args.get("month") and not record["created_at"].startswith(args["month"] + "-"):
                    continue
                if args.get("task_id") and args["task_id"] != record.get("task_id"):
                    continue
                records.append({"comparison_id": artifact_id, **record})
            page = _page(sorted(records, key=lambda item: item["created_at"], reverse=True), args)
            return {"comparisons": page.pop("items"), **page}
        if action == "result":
            run, dataset, scores = _run_details(store, args.get("run_id", ""))
            if args.get("field") == "additional_range_checks":
                ref = run["manifest"].get("execution_details", {}).get("diagnostics_id")
                details = store.get("replay_details", ref) if ref else {}
                return {"run_id": args["run_id"], **_page(details.get("additional_range_checks", []), args)}
            selected = [case for case in dataset["cases"] if (not args.get("order_code") or case["order_code"] == args["order_code"])
                        and (not args.get("rule_id") or case.get("rule_id") == args["rule_id"])
                        and (not args.get("case_scope") or case.get("scope") == args["case_scope"])]
            groups = defaultdict(list)
            for case in dataset["cases"]:
                groups[case["scope"]].append(scores[case["id"]])
            return {"run_id": args["run_id"], "manifest": run["manifest"], "started_at": run["started_at"],
                    "finished_at": run["finished_at"], "metrics_by_scope": {key: summarize(value) for key, value in groups.items()},
                    **_page([{**case, "score": scores[case["id"]], "output": run["outputs"][case["id"]]} for case in selected], args)}
        dataset_id = args.get("dataset_id", "")
        dataset, snapshot = _load_pair(store, dataset_id)
        if action == "diagnose":
            return {"dataset_id": dataset_id, **_diagnose(store, dataset, lambda: snapshot)}
        if action == "worklist":
            worklist_id, record = load_worklist(store, dataset, lambda: snapshot)
            items = with_progress(record["items"], dataset)
            selected = [item for item in items if not args.get("kind") or item["kind"] == args["kind"]]
            return {"worklist_id": worklist_id, "dataset_id": dataset_id, "totals": record["totals"],
                    "progress": progress_summary(items), **_page(selected, args)}
        if action == "upgrade":
            if dataset.get("schema_version") == 2:
                return {"dataset_id": dataset_id, "snapshot_id": dataset["snapshot_id"]}
            cases = _legacy_cases(dataset, snapshot)
            did = _save_dataset(store, dataset["snapshot_id"], snapshot, cases, parent_id=dataset_id)
            return {"dataset_id": did, "snapshot_id": dataset["snapshot_id"], "cases": len(cases), "legacy_labels_retained": True}
        if action == "cases":
            if dataset.get("schema_version") != 2:
                raise ValueError("请先 upgrade 旧数据集")
            selected = [case for case in dataset["cases"] if
                        (not args.get("stage") or case["stage"] == args["stage"]) and
                        (not args.get("order_code") or case["order_code"] == args["order_code"])]
            return {"dataset_id": dataset_id, **_page(selected, args)}
        if action == "label":
            # A run's stage view is derived from the complete dataset version.
            # Relabel the parent to retain cases belonging to the other stage.
            if dataset.get("stage"):
                dataset_id = dataset["parent_id"]
                dataset, snapshot = _load_pair(store, dataset_id)
            return _label(store, context, dataset_id, dataset, snapshot, args)
        if action == "verify":
            return _verification(store, dataset["snapshot_id"], snapshot, args.get("order_code", ""))
        if action == "trace":
            return _trace_page(snapshot, args)
        if action == "read":
            code, field = args.get("order_code"), args.get("field")
            if field == "range_profiles" and not code:
                return {"profiles": snapshot.get("range_profiles")}
            if not code:
                reported = {order_code(item) for item in issues_from_audit(snapshot["final"])}
                return _page([{"order_code": key, "reported": key in reported} for key in sorted(snapshot["orders"])], args)
            if code not in snapshot["orders"]:
                raise ValueError("工单不在冻结评测样本中")
            if field == "original_audit":
                records = [row for row in snapshot["original_audit"].get("records", []) if order_code(row) == code]
                return {"order_code": code, "issues": [row for row in issues_from_audit(snapshot["final"]) if order_code(row) == code],
                        "original_range_checks": [check for row in records for check in row.get("range_checks", [])],
                        "range_check_capture_available": any("range_checks" in row for row in records)}
            order = snapshot["orders"][code]
            verification_id = args.get("verification_id")
            if verification_id:
                verified = store.get("verification", verification_id)
                if verified["snapshot_id"] != dataset["snapshot_id"] or verified["order_code"] != code:
                    raise ValueError("核验记录与当前工单快照不匹配")
                order = verified["current"]
                if order is None:
                    return {"status": verified["status"], "value": None, "verification_id": verification_id}
            value = evidence_value(order, code, f"{code}.{field}") if field else order
            return {"order_code": code, "value": value, "field": field or "*",
                    "source": "current_source" if verification_id else "original_snapshot",
                    "verification_id": verification_id}
        raise ValueError("未知评测操作")


__all__ = ["GuangdongOpsAuditEvaluationTool", "run_audit_evaluation_job", "JOB_KIND",
           "PROJECT_ID", "AUDIT_TASK_IDS"]

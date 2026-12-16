"""标注页的人工判定写入：来源记为人工反馈，可修订，一次提交只生成一个数据集版本。"""
from __future__ import annotations

from copy import deepcopy

from .ops_audit_eval_cases import LABEL_STATES, VALID_CAUSES, field_path, make_case, order_root_path


def materialize_case(case_view: dict) -> dict | None:
    """按清单里保存的案例标识重建案例；标识缺失或与冻结快照不一致时返回 None。"""
    if not all(key in case_view for key in ("id", "stage", "order_code", "scope")):
        return None
    identity = {"stage": case_view["stage"], "code": case_view["order_code"], "scope": case_view["scope"]}
    identity.update({key: value for key, value in case_view.items()
                     if key not in {"id", "stage", "order_code", "scope"}})
    case = make_case(**identity)
    # 案例 ID 由标识内容决定：对不上说明清单与快照不是同一份，不能写入。
    return case if case["id"] == case_view["id"] else None


def apply_human_labels(store, dataset_id: str, verdict: dict, reviewer: dict) -> dict:
    """把一条判定（单条或整组）写到数据集的新版本上。与对话标注共用同一套校验。"""
    from . import ops_audit_evaluation as evaluation  # 延迟导入：评测工具本身不依赖本模块
    from .ops_audit_eval_diagnostics import load_worklist

    dataset, snapshot = evaluation._load_pair(store, dataset_id)
    if dataset.get("schema_version") != 2:
        raise ValueError("旧数据集请先执行 upgrade 保留历史标签并生成新版本")
    if dataset.get("stage"):
        raise ValueError("请选择包含全部评测阶段的原始数据集版本")
    case_ids = list(dict.fromkeys(verdict.get("case_ids") or []))
    label, cause = verdict.get("label"), verdict.get("cause") or "undetermined"
    if not case_ids:
        raise ValueError("请选择至少一个案例")
    if label not in LABEL_STATES:
        raise ValueError("标签须为 issue / no_issue / unknown")
    if cause not in VALID_CAUSES:
        raise ValueError("cause 不属于评测归因类别")
    note = str(verdict.get("note") or "").strip()
    standard = str(verdict.get("standard_ref") or "").strip()
    if label != "unknown" and (not note or not standard):
        raise ValueError("明确判定须填写业务规范依据与判定说明")
    cases = deepcopy(dataset["cases"])
    by_id = {case["id"]: case for case in cases}
    for case_id in case_ids:
        if case_id in by_id:
            continue
        # 清单里按需创建的案例（规则级抽样、被清除的候选）尚未入集，按标识重建后入集。
        _, worklist = load_worklist(store, dataset, lambda: snapshot)
        case = materialize_case((worklist.get("evidence", {}).get(case_id) or {}).get("case") or {})
        if case is None:
            raise ValueError(f"案例 {case_id} 不在该数据集版本中，也不在待标注清单里")
        by_id[case_id] = case
        cases.append(case)
    for case_id in case_ids:
        case = by_id[case_id]
        evidence = list(verdict.get("evidence") or [])
        # 字段级判定的依据就是该字段本身，页面上已直接展示，这里自动引用。
        if case["scope"] == "rf_field" and field_path(case) not in evidence:
            evidence.insert(0, field_path(case))
        elif not evidence and label != "unknown":
            # 工单、规则、清单条目级判定同样按工单展示依据，而页面没有证据输入：
            # 不自动引用整单的话，明确判定会被"须提供证据路径"拒掉，只能选待定。
            evidence = [order_root_path(case["order_code"])]
        evaluation._apply_label(store, None, dataset, snapshot, case, {
            "label": label, "cause": cause, "note": note, "standard_ref": standard, "evidence": evidence,
        }, reviewer=reviewer)
    did = evaluation._save_dataset(store, dataset["snapshot_id"], snapshot, cases,
                                   parent_id=dataset_id, dataset_name=dataset.get("name"))
    return {"dataset_id": did, "parent_id": dataset_id, "snapshot_id": dataset["snapshot_id"],
            "case_ids": case_ids, "label": label, "case_count": len(cases)}

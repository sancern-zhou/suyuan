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


def display_labels(case: dict, evidence: dict) -> dict:
    """标注页的显示名：表单与字段的中文名（``table_labels``、``field_labels``，键是原始名称）。

    随证据实时计算，不写进按快照缓存的证据工件：字典补充后已缓存的案例立即用上。
    没有登记中文名的表与字段不在返回里，页面保持显示原名。
    规则要比对的列若带有规则自己说法（如"示值流量 · 85% 点"），优先于字典名。
    """
    from app.services.ops_audit.rf_field_labels import field_label, form_field_labels
    from app.services.ops_audit.rf_form_names import rf_form_display_name

    table = case.get("table") or ""
    form_values = evidence.get("form_values") or {}
    tables = {table} | {str(key).partition(".")[0] for key in form_values if "." in str(key)}
    field_labels = {}
    for note in evidence.get("remarks") or []:
        name = str(note.get("field") or "")
        # 备注字段先查字典；字典没有时沿用证据里既有的推断名。
        label = field_label(table, name) or (note.get("label") if note.get("label") != name else "")
        if name and label:
            field_labels[name] = label
    field_labels.update(form_field_labels(form_values, table))
    field_labels.update({str(entry["key"]): str(entry["label"]) for entry in evidence.get("form_focus") or []
                         if entry.get("key") and entry.get("label")})
    return {"table_labels": {name: rf_form_display_name(name) for name in sorted(tables)
                              if name and rf_form_display_name(name)},
            "field_labels": field_labels}


def apply_human_labels(store, dataset_id: str, verdict: dict, reviewer: dict) -> dict:
    """把一条判定（单条或整组）写到数据集的新版本上。

    标签与证据的校验和对话标注共用；规范依据、判定说明与归因只有 Agent 提交时才必须填，
    人是判定者，标注页只要求给出判定。
    """
    from . import ops_audit_evaluation as evaluation  # 延迟导入：评测工具本身不依赖本模块
    from .ops_audit_eval_diagnostics import load_worklist

    dataset = store.get("dataset", dataset_id)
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
    cases = deepcopy(dataset["cases"])
    by_id = {case["id"]: case for case in cases}
    # 冻结快照可能有几十 MB：整单指纹判定（页面人工判定的常态）不加载它，
    # 字段级证据值（rf 字段判定）与旧数据集（无 order_digests）才惰性读取。
    snapshot = None

    def _snapshot():
        nonlocal snapshot
        if snapshot is None:
            snapshot = store.get("snapshot", dataset["snapshot_id"])
        return snapshot

    for case_id in case_ids:
        if case_id in by_id:
            continue
        # 清单里按需创建的案例（规则级抽样、被清除的候选）尚未入集，按标识重建后入集。
        _, worklist = load_worklist(store, dataset, _snapshot)
        case = materialize_case((worklist.get("evidence", {}).get(case_id) or {}).get("case") or {})
        if case is None:
            raise ValueError(f"案例 {case_id} 不在该数据集版本中，也不在待标注清单里")
        by_id[case_id] = case
        cases.append(case)
    digests = dataset.get("order_digests") or {}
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
        if any(path != order_root_path(case["order_code"]) for path in evidence) \
                or case["order_code"] not in digests:
            _snapshot()
        evaluation._apply_label(store, None, dataset, snapshot, case, {
            "label": label, "cause": cause, "note": note, "standard_ref": standard, "evidence": evidence,
        }, reviewer=reviewer)
    # 快照没加载（整单指纹判定）时从当前版本沿用任务与来源执行信息，避免写空。
    extra = {"task_id": dataset.get("task_id"), "source_execution": dataset.get("source_execution")}
    did = evaluation._save_dataset(store, dataset["snapshot_id"], snapshot, cases,
                                   parent_id=dataset_id, dataset_name=dataset.get("name"),
                                   order_digests=digests or evaluation._order_digests(_snapshot(), cases),
                                   extra=extra)
    return {"dataset_id": did, "parent_id": dataset_id, "snapshot_id": dataset["snapshot_id"],
            "case_ids": case_ids, "label": label, "case_count": len(cases)}

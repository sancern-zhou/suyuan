"""工单评测的决策单位、证据定位和确定性评分。"""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
from typing import Any
import json

from app.utils.path_config import PROJECT_ROOT
from app.agent.evaluation import CaseScore
from app.agent.evaluation.store import _canonical_json

RANGE_STAGE = "rf_weekly_range"
FINAL_STAGE = "final_issue_list"
# 确定性规则阶段：工单 × 规则 × 表单 × 字段，覆盖周检量程之外的全部确定性规则。
RULE_STAGE = "rule_deterministic"
# 图片识别阶段：工单 × 规则 × 附件。识别结果经读数比对与附件语义复核后给出判定。
VISUAL_STAGE = "attachment_visual"
VISUAL_SCOPE = "attachment"
RANGE_RULE = "RF_RANGE_OUT_OF_SPEC"
LABEL_STATES = {"issue", "no_issue", "unknown"}
VALID_CAUSES = {
    "none", "data_drift", "data_missing", "rule_scope", "rule_implementation",
    "semantic_decision", "output_delivery", "new_rule", "evidence_missing", "undetermined",
}


def order_code(row: dict) -> str:
    return str(row.get("WORKINGORDERCODE") or row.get("working_order_code")
               or row.get("order_code") or row.get("WorkingOrderCode") or row.get("code") or "").strip()


def orders(dataset: dict) -> dict[str, dict]:
    rows = dataset.get("orders")
    if not isinstance(rows, list):
        raise ValueError("数据集缺少 orders 数组")
    result = {}
    for row in rows:
        code = order_code(row)
        if not code or code in result:
            raise ValueError("数据集包含空工单号或重复工单号")
        result[code] = row
    if not result:
        raise ValueError("数据集中没有工单")
    return result


def order_evidence(dataset: dict) -> dict[str, dict]:
    """按冻结批次中的原始顺序保留行索引，附件只取关联元数据。"""
    result = {code: {**row, "details": [], "rf_forms": {}, "attachments": [],
                     "wo_commonfile": [], "sup_taskitems": [], "devices": [], "stations": []}
              for code, row in orders(dataset).items()}
    for table, rows in dataset.get("rf_forms", {}).items():
        for row in rows:
            code = order_code(row)
            if code in result:
                result[code]["rf_forms"].setdefault(table, []).append(row)
    for kind, keys in (
        ("details", ("WORKINGORDERCODE", "working_order_code")),
        ("attachments", ("refid", "REFID", "remark", "REMARK")),
        ("wo_commonfile", ("REFID", "refid")),
        ("sup_taskitems", ("WORKINGORDERCODE", "workingordercode")),
    ):
        for row in dataset.get(kind, []):
            for code in {str(row.get(key) or "") for key in keys} & result.keys():
                result[code][kind].append(row)
    for row in result.values():
        device_ids = {str(row.get("DEVICEID") or "")}
        device_codes = {str(row.get("DEVICECODE") or "")}
        for forms in row["rf_forms"].values():
            for form in forms:
                device_ids.add(str(form.get("DEVICEID") or ""))
                device_codes.add(str(form.get("DEVICECODE") or form.get("DEVICECODEN") or ""))
        device_ids.discard("")
        device_codes.discard("")
        row["devices"] = [device for device in dataset.get("devices", []) if
                          str(device.get("DEVICEID") or "") in device_ids or
                          str(device.get("DEVICECODE") or "") in device_codes]
        station_id = str(row.get("STATIONID") or "")
        if station_id:
            row["stations"] = [station for station in dataset.get("stations", []) if
                               str(station.get("STATIONID") or station.get("station_id") or "") == station_id]
    return result


def issues_from_audit(audit: dict) -> list[dict]:
    if isinstance(audit.get("items"), list):
        return audit["items"]
    if isinstance(audit.get("issues"), list):
        return audit["issues"]
    return [{**item, "working_order_code": order_code(row)}
            for row in audit.get("records", []) for item in row.get("issues", [])]


def make_case(stage: str, code: str, scope: str, **identity: Any) -> dict:
    key = {"stage": stage, "order_code": code, "scope": scope, **identity}
    return {"id": sha256(_canonical_json(key)).hexdigest(), **key,
            "label": {"label": "unknown", "source": "unlabeled"}}


_EVIDENCE_KEYS = ("order_code", "scope", "stage", "table", "row_index", "field", "issue_id", "rule_id", "attachment")


def case_evidence(case: dict) -> dict:
    """脱敏证据定位：表行/字段/问题定位与标签来源，逐例可回查独立依据。"""
    evidence = {key: case[key] for key in _EVIDENCE_KEYS if case.get(key) is not None}
    label_source = (case.get("label") or {}).get("source")
    if label_source:
        evidence["label_source"] = label_source
    return evidence


def build_cases(snapshot: dict) -> list[dict]:
    evidence = snapshot["orders"]
    profiles = snapshot.get("range_profiles") or {}
    weekly = {}
    for key, section in profiles.items():
        if key.endswith("_weekly_check_profiles"):
            weekly.update(section)
    cases = []
    for code, row in evidence.items():
        cases.append(make_case(FINAL_STAGE, code, "order"))
        for table, forms in row["rf_forms"].items():
            fields = {field["field"] for field in weekly.get(table, {}).get("fields", []) if field.get("field")}
            for index, form in enumerate(forms):
                for field in sorted(fields):
                    # A missing or blank recorded field may be unsupported by the checker.
                    case = make_case(RANGE_STAGE, code, "rf_field", rule_id=RANGE_RULE,
                                     table=table, row_index=index, field=field)
                    case["severity"] = "高"
                    cases.append(case)
    for issue in issues_from_audit(snapshot["final"]):
        code = order_code(issue)
        issue_id = issue.get("issue_id")
        if code in evidence and issue_id:
            cases.append(make_case(FINAL_STAGE, code, "final_item", issue_id=issue_id,
                                   rule_id=issue.get("rule_id"), severity=issue.get("severity")))
    unique = {case["id"]: case for case in cases}
    return list(unique.values())


def order_root_path(code: str) -> str:
    """整单引用的证据路径：工单号本身（不带字段），指向该工单的全部冻结内容。"""
    return code


def evidence_value(order: dict, code: str, path: str) -> Any:
    if path == order_root_path(code):
        return order
    prefix = f"{code}."
    if not isinstance(path, str) or not path.startswith(prefix) or not path[len(prefix):]:
        raise ValueError("证据引用必须以当前工单号开头")
    value: Any = order
    for part in path[len(prefix):].split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            raise ValueError(f"证据路径不存在：{path}")
    return value


@lru_cache(maxsize=1)
def _source_primary_keys() -> dict[str, tuple[str, ...]]:
    path = PROJECT_ROOT / "projects/guangdong/data-ops/sync/sync_config.example.json"
    tables = json.loads(path.read_text(encoding="utf-8"))["tables"]
    return {
        name.casefold(): tuple(str(column).upper() for column in config.get("pk", []))
        for name, config in tables.items()
    }


def evidence_identity(order: dict, code: str, path: str) -> tuple | None:
    """Resolve a database row identity across historical and current evidence.

    整单引用不对应任何业务字段，返回 None：漂移归因必须落到具体字段或表单行。
    """
    evidence_value(order, code, path)
    if path == order_root_path(code):
        return None
    parts = path[len(code) + 1:].split(".")
    sections = {
        "details": "working_order_details", "attachments": "wo_commonfile_links",
        "wo_commonfile": "WO_COMMONFILE", "sup_taskitems": "Sup_Mtc_TaskItem",
        "devices": "base_device", "stations": "base_station",
    }
    if parts[0] == "rf_forms" and len(parts) >= 3 and parts[2].isdigit():
        table, index, remainder = parts[1], int(parts[2]), parts[3:]
        rows = order["rf_forms"][table]
    elif parts[0] in sections and len(parts) >= 2 and parts[1].isdigit():
        table, index, remainder = sections[parts[0]], int(parts[1]), parts[2:]
        rows = order[parts[0]]
    else:
        return ("section", *parts)
    keys = _source_primary_keys().get(table.casefold(), ())
    if not keys:
        return None

    def identity(row: dict) -> tuple | None:
        columns = {str(key).upper(): value for key, value in row.items()}
        values = tuple(columns.get(key) for key in keys)
        if any(value is None or value == "" for value in values):
            return None
        return tuple(str(value) for value in values)

    selected = identity(rows[index])
    if selected is None or sum(identity(row) == selected for row in rows) != 1:
        return None
    return ("row", parts[0], table.casefold(), selected, tuple(remainder))


def field_path(case: dict) -> str:
    return f'{case["order_code"]}.rf_forms.{case["table"]}.{case["row_index"]}.{case["field"]}'


def range_key(row: dict) -> tuple:
    return (str(row.get("working_order_code") or row.get("order_code") or ""),
            row.get("table"), row.get("row_index"), row.get("field"), row.get("rule_id"))


def additional_range_checks(cases: list[dict], replay: dict) -> list[dict]:
    scope = {range_key(case) for case in cases}
    return [row for row in replay.get("range_checks", []) if range_key(row) not in scope]


def range_outputs(cases: list[dict], replay: dict) -> dict[str, dict]:
    checks = defaultdict(list)
    for row in replay.get("range_checks", []):
        checks[range_key(row)].append(row)
    results = {}
    for case in cases:
        matches = checks[range_key(case)]
        if case["order_code"] in replay.get("failed_orders", {}):
            results[case["id"]] = {"prediction": "failed", "reason": replay["failed_orders"][case["order_code"]]}
        elif len(matches) == 1 and matches[0].get("status") in {"issue", "no_issue"}:
            results[case["id"]] = {"prediction": matches[0]["status"], "check": matches[0]}
        else:
            results[case["id"]] = {"prediction": "unsupported", "reason": "duplicate_check" if matches else "check_not_executed"}
    return results


def _business_issue(issue: dict) -> bool:
    if issue.get("report_classification") == "technical_diagnostic" or issue.get("counts_as_work_order_issue") is False:
        return False
    return True


def historical_outputs(cases: list[dict], snapshot: dict) -> dict[str, dict]:
    final = snapshot["final"]
    from app.services.ops_audit.review_artifacts import _partition_report_items

    grouped = defaultdict(list)
    reportable, pending = _partition_report_items(issues_from_audit(final))
    for issue in reportable:
        if _business_issue(issue):
            grouped[order_code(issue)].append(issue)
    pending_orders = {order_code(row) for row in pending}
    pending_orders.update(order_code(row) for row in final.get("pending_semantic_reviews", []))
    covered_orders = {order_code(row) for row in snapshot["original_audit"].get("records", [])}
    coverage = snapshot["dataset"].get("coverage") or {}
    # 「未报即无问题」只有在能证明审核确实覆盖过该工单时才成立。判定依据是
    # 数据本身的完整性，而不是导入方式：历史遗留工件同样会从同目录加载确定性
    # 审核明细（见 _freeze 的 legacy 分支），此时 covered_orders 非空、coverage
    # 完整，结论与原生冻结等价。曾以 `not legacy` 一刀切，导致真实环境（全部走
    # legacy 导入）的负样本一律 unsupported、召回率无法计算——2026-12-09 验收发现。
    # 逐单是否被覆盖由下方 `code in covered_orders` 继续把关，未覆盖的工件不会
    # 被误判为 no_issue。
    complete = (coverage.get("status") == "complete"
                and not coverage.get("failed_tables") and not coverage.get("unit_resolution_gap")
                and snapshot.get("audit_options", {}).get("enable_non_visual") is not False)
    outputs = {}
    for case in cases:
        code = case["order_code"]
        candidates = grouped[code]
        if case["scope"] == "final_item":
            candidates = [item for item in candidates if item.get("issue_id") == case["issue_id"]]
        elif case["scope"] == "rule":
            candidates = [item for item in candidates if item.get("rule_id") == case["rule_id"]]
        elif case["scope"] == "category":
            candidates = [item for item in candidates if item.get("category") == case["category"]]
        confirmed = [item for item in candidates if not item.get("needs_manual_review")]
        if confirmed:
            prediction = "issue"
            reason = "reported"
        elif candidates or code in pending_orders:
            prediction, reason = "unsupported", "pending_review"
        elif complete and code in covered_orders and case["scope"] != "final_item":
            prediction, reason = "no_issue", "not_reported_in_complete_output"
        else:
            prediction, reason = "unsupported", "incomplete_or_missing_original"
        outputs[case["id"]] = {"prediction": prediction, "reason": reason,
                               "issue_ids": [item.get("issue_id") for item in confirmed]}
    return outputs


def score_case(case: dict, output: dict) -> CaseScore:
    label = case["label"]
    truth, prediction = label["label"], output["prediction"]
    details = {"truth": truth, "prediction": prediction, "source": label.get("source"),
               "reason": output.get("reason"), "order_code": case["order_code"],
               "rule_id": case.get("rule_id"), "cause": label.get("cause")}
    if prediction == "failed":
        return CaseScore(status="failed", details=details)
    if truth == "unknown":
        return CaseScore(status="unknown", details=details)
    if prediction not in {"issue", "no_issue"}:
        return CaseScore(status="unsupported", details=details)
    return CaseScore(metrics={"correct": float(truth == prediction)}, details=details)


def metric_summary(scores: list[dict]) -> dict:
    counts = {key: 0 for key in ("tp", "fp", "fn", "tn", "unknown", "unsupported", "failed")}
    unlabeled_hits = 0
    for score in scores:
        status = score.get("status", "failed")
        if status != "scored":
            counts[status] += 1
            if status == "unknown" and score.get("details", {}).get("prediction") == "issue":
                unlabeled_hits += 1
            continue
        details = score["details"]
        truth, prediction = details["truth"], details["prediction"]
        key = {("issue", "issue"): "tp", ("no_issue", "issue"): "fp",
               ("issue", "no_issue"): "fn", ("no_issue", "no_issue"): "tn"}[(truth, prediction)]
        counts[key] += 1
    tp, fp, fn, tn = (counts[key] for key in ("tp", "fp", "fn", "tn"))
    evaluable = tp + fp + fn + tn
    covered = sum(score.get("details", {}).get("prediction") in {"issue", "no_issue"} for score in scores)
    labeled = sum(score.get("details", {}).get("truth") in {"issue", "no_issue"} for score in scores)
    return {**counts, "total": len(scores), "evaluable": evaluable, "labeled": labeled,
            "unlabeled": len(scores) - labeled, "covered": covered, "uncovered": len(scores) - covered,
            "coverage_rate": covered / len(scores) if scores else None,
            "unscored": counts["unsupported"] + counts["failed"], "unlabeled_hits": unlabeled_hits,
            "precision_denominator": tp + fp, "recall_denominator": tp + fn,
            "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None,
            "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
            "accuracy": (tp + tn) / evaluable if evaluable else None}


def summarize(scores: list[dict]) -> dict:
    result = metric_summary(scores)
    groups = defaultdict(list)
    by_rule, by_cause = defaultdict(list), defaultdict(list)
    for score in scores:
        details = score.get("details", {})
        groups[details.get("source") or "unavailable"].append(score)
        # 按规则、按归因拆解，回答"哪条规则在误报、原因记在哪"。工单级案例没有规则号，不进 by_rule。
        if details.get("rule_id"):
            by_rule[details["rule_id"]].append(score)
        by_cause[details.get("cause") or "unrecorded"].append(score)
    result["by_source"] = {source: metric_summary(group) for source, group in sorted(groups.items())}
    result["by_rule"] = {rule_id: metric_summary(group) for rule_id, group in sorted(by_rule.items())}
    result["by_cause"] = {cause: metric_summary(group) for cause, group in sorted(by_cause.items())}
    return result


def paired_comparison(cases: list[dict], baseline: dict[str, dict], candidate: dict[str, dict],
                      baseline_outputs: dict, candidate_outputs: dict) -> dict:
    paired = []
    changes = defaultdict(list)
    for case in cases:
        case_id = case["id"]
        left, right = baseline[case_id], candidate[case_id]
        left_scored, right_scored = left["status"] == "scored", right["status"] == "scored"
        left_prediction = (baseline_outputs[case_id] or {}).get("prediction", "failed")
        right_prediction = (candidate_outputs[case_id] or {}).get("prediction", "failed")
        if left_prediction in {"issue", "no_issue"} and right_prediction not in {"issue", "no_issue"}:
            changes["lost_coverage"].append(case_id)
        if right_prediction in {"issue", "no_issue"} and left_prediction not in {"issue", "no_issue"}:
            changes["gained_coverage"].append(case_id)
        if left_prediction == "issue" and right_prediction == "no_issue":
            changes["removed_hits"].append(case_id)
        if right_prediction == "issue" and left_prediction == "no_issue":
            changes["added_hits"].append(case_id)
        if left_scored and right_scored:
            paired.append(case_id)
            before = bool(left["metrics"]["correct"])
            after = bool(right["metrics"]["correct"])
            key = {(False, True): "fixed", (True, False): "regressed",
                   (True, True): "same_correct", (False, False): "same_error"}[(before, after)]
            changes[key].append(case_id)
            if before and not after and case["label"]["label"] == "issue":
                changes["new_false_negatives"].append(case_id)
                if case.get("severity") in {"高", "high"}:
                    changes["high_risk_new_false_negatives"].append(case_id)
    before = summarize([baseline[key] for key in paired])
    after = summarize([candidate[key] for key in paired])
    keys = ("tp", "fp", "fn", "tn", "precision", "recall", "f1", "accuracy")
    deltas = {key: after[key] - before[key] if after[key] is not None and before[key] is not None else None
              for key in keys}
    blockers = []
    if not paired:
        blockers.append("no_paired_labels")
    if changes["lost_coverage"]:
        blockers.append("coverage_decreased")
    if changes["new_false_negatives"]:
        blockers.append("new_false_negatives")
    if changes["regressed"]:
        blockers.append("regressed_cases")
    if any(score["status"] == "failed" for score in baseline.values()):
        blockers.append("baseline_execution_failed")
    if any(score["status"] == "failed" for score in candidate.values()):
        blockers.append("candidate_execution_failed")
    if not any(score.get("details", {}).get("source") == "human_feedback" for score in candidate.values()
               if score["status"] == "scored"):
        blockers.append("human_review_required")
    # 把增减清单按规则归并：候选改动的影响落在哪条规则上一目了然。未变化的类别不进归并。
    rule_of = {case["id"]: case.get("rule_id") for case in cases}
    changes_by_rule: dict[str, dict[str, int]] = {}
    for name, case_ids in changes.items():
        if name.startswith("same_"):
            continue
        for case_id in case_ids:
            rule_id = rule_of.get(case_id)
            if rule_id:
                counts = changes_by_rule.setdefault(rule_id, {})
                counts[name] = counts.get(name, 0) + 1
    rule_deltas = {}
    for rule_id in sorted(set(before["by_rule"]) | set(after["by_rule"])):
        left = before["by_rule"].get(rule_id) or metric_summary([])
        right = after["by_rule"].get(rule_id) or metric_summary([])
        rule_deltas[rule_id] = {key: right[key] - left[key] for key in ("tp", "fp", "fn", "tn")}
    return {"baseline": before, "candidate": after, "deltas": deltas, "paired_count": len(paired),
            "unpaired_count": len(cases) - len(paired), "changes": dict(changes),
            "changes_by_rule": changes_by_rule, "rule_deltas": rule_deltas,
            "coverage_changed": bool(changes["lost_coverage"] or changes["gained_coverage"]),
            "review_blockers": blockers,
            "baseline_full": summarize(list(baseline.values())), "candidate_full": summarize(list(candidate.values()))}


def rule_case_key(row: dict) -> tuple:
    """确定性规则阶段的判定单位：工单 + 规则 + 表单 + 字段。

    案例里存去前缀的字段名与表名；规则输出里是 rf.<表>.<字段> 路径。两者必须落在
    同一口径上比较，否则命中永远对不上案例。
    """
    path = str(row.get("field") or "")
    parts = path.split(".") if path.startswith("rf.") else []
    field = str(row.get("rf_field") or "") or (parts[-1] if parts else path)
    if field.startswith("rf."):
        field = field.rsplit(".", 1)[-1]
    table = str(row.get("rf_table") or row.get("table") or "") or (parts[1] if len(parts) >= 3 else "")
    # 案例用 order_code，规则输出用 working_order_code：同一判定单位必须两种都认。
    code = str(row.get("working_order_code") or row.get("order_code") or "")
    return (code, str(row.get("rule_id") or ""), table, field)


def build_rule_cases(snapshot: dict, baseline_issues: list[dict]) -> list[dict]:
    """固定案例集合 = 历史审核已报问题键 ∪ 基准重跑问题键。

    取并集而不是交集：候选移除的历史问题要能算作"漏报"，候选新增的问题要能被发现
    并单列为超出固定范围。
    """
    # 按 order_codes 冻结子集时，未纳入的工单不会被重跑，其历史问题不能进固定集合，
    # 否则一律记成"规则未报"（2026-12-21 部署机 7 单实验因此出现 36 例假移除）。
    frozen = snapshot.get("orders") or {}
    recorded = [row for row in issues_from_audit(snapshot.get("final") or {})
                if not frozen or rule_case_key(row)[0] in frozen]
    keys: dict[tuple, dict] = {}
    for source in ([{**row, "rf_field": row.get("rf_field")} for row in recorded], baseline_issues):
        for row in source:
            key = rule_case_key(row)
            # 工单与规则是判定单位的最小必需项；表单/字段可以缺（规则级问题没有具体表单）。
            if not key[0] or not key[1]:
                continue
            keys.setdefault(key, row)
    cases = []
    for (code, rule_id, table, field), row in sorted(keys.items()):
        case = make_case(RULE_STAGE, code, "rule_field", rule_id=rule_id, table=table or None, field=field or None)
        case["severity"] = row.get("severity")
        cases.append(case)
    return cases


def rule_outputs(cases: list[dict], issues: list[dict], failed_orders: dict) -> dict[str, dict]:
    """规则阶段的预测：固定集合内命中即 issue，未命中即 no_issue；候选新增键单列。"""
    hits = defaultdict(list)
    for row in issues:
        hits[rule_case_key(row)].append(row)
    scope = {rule_case_key(case) for case in cases}
    outputs = {}
    for case in cases:
        key = rule_case_key(case)
        if key[0] in failed_orders:
            outputs[case["id"]] = {"prediction": "failed", "reason": failed_orders[key[0]]}
        elif hits.get(key):
            outputs[case["id"]] = {"prediction": "issue", "reason": "reported",
                                   "messages": [row.get("message") for row in hits[key][:3]]}
        else:
            outputs[case["id"]] = {"prediction": "no_issue", "reason": "not_reported_by_rules"}
    return outputs


def additional_rule_issues(cases: list[dict], issues: list[dict]) -> list[dict]:
    """候选在固定案例集合之外新增的问题。这些必须在比较时单列，不能静默计入。"""
    scope = {rule_case_key(case) for case in cases}
    return [row for row in issues if rule_case_key(row) not in scope]

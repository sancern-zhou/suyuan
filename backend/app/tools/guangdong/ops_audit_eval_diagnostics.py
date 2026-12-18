"""工单审核评测的无标注诊断：从冻结快照定位规则层的空转、盲区与待标注对象。

只做描述统计，不替代业务判断：这里给出的每个数字都能在冻结工件里逐条回溯。
输出必须是确定性的（排序稳定、无时间戳），才能按内容寻址缓存。
"""
from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from typing import Any

from app.services.ops_audit.field_labels import remark_field_display_name
from app.services.ops_audit.rf_form_names import rf_form_display_name
from .ops_audit_eval_cases import (
    FINAL_STAGE, RANGE_RULE, RANGE_STAGE, build_cases, make_case, order_code,
)

UNCOVERED_RULE = "RF_RANGE_BRAND_PROFILE_UNCOVERED"
DIAGNOSTICS_SCHEMA_VERSION = 1
# 清单按（快照, 结构版本）缓存：对照样本改为只收字段级案例后升到 2，旧清单不再命中、按新结构重建。
WORKLIST_SCHEMA_VERSION = 2
WORKLIST_KINDS = (
    "range_kept", "range_cleared", "other_cleared", "deterministic_final", "zero_yield_sample", "negative_control",
)
DEFAULT_SAMPLE_LIMITS = {"zero_yield_sample": 10, "negative_control": 20}
DECIDED_LABELS = {"issue", "no_issue"}
_RANGE_EVIDENCE_KEYS = ("out_of_spec_values", "observed_value", "expected_range", "remark_candidates", "handling_record_candidates")


def _parse_evidence(raw: Any) -> tuple[bool, dict]:
    """规则证据通常是 JSON 对象，个别规则（如表单在位性检查）按文本拼接。

    返回（是否为对象, 对象）；空值算可用的空对象。
    """
    if isinstance(raw, dict):
        return True, raw
    if not isinstance(raw, str) or not raw.strip():
        return True, {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return False, {}
    return (True, parsed) if isinstance(parsed, dict) else (False, {})


def _json(value: Any) -> dict:
    return _parse_evidence(value)[1]


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _clip(value: Any, limit: int = 300) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + "…"
    return value


def _ranked(values: list[str], limit: int = 5) -> list[dict]:
    return [{"value": value, "count": count} for value, count in Counter(values).most_common(limit)]


def _as_list(value: Any) -> list[dict]:
    return [row for row in value or [] if isinstance(row, dict)]


def _unparsed(evidence: Any) -> bool:
    """证据不是 JSON 对象；空值不算。"""
    return not _parse_evidence(evidence)[0]


class _Index:
    """诊断与清单共用的快照索引。"""

    def __init__(self, snapshot: dict) -> None:
        audit = snapshot.get("original_audit") or {}
        final = snapshot.get("final") or {}
        self.snapshot = snapshot
        self.final = final
        self.records = _as_list(audit.get("records"))
        self.has_records = isinstance(audit.get("records"), list)
        self.items = _as_list(final.get("items"))
        self.excluded = _as_list(final.get("semantic_excluded_items"))
        self.has_excluded = isinstance(final.get("semantic_excluded_items"), list)
        counts = final.get("rule_counts")
        self.rule_counts = counts if isinstance(counts, dict) else None
        feedback = final.get("last_human_feedback") if isinstance(final.get("last_human_feedback"), dict) else {}
        self.feedback = _as_list((feedback or {}).get("decisions"))
        self.non_json_evidence = 0
        self.records_by_code: dict[str, dict] = {}
        self.scoring_by_code: dict[str, list[dict]] = defaultdict(list)
        self.technical_by_code: dict[str, list[dict]] = defaultdict(list)
        for record in self.records:
            code = order_code(record)
            self.records_by_code.setdefault(code, record)
            for bucket, target in (("scoring_issues", self.scoring_by_code), ("technical_diagnostics", self.technical_by_code)):
                for issue in _as_list(record.get(bucket)):
                    target[code].append(issue)
                    self.non_json_evidence += _unparsed(issue.get("evidence"))

    @property
    def has_feedback(self) -> bool:
        return bool(self.feedback)


def _rule_outcomes(index: _Index) -> dict[str, dict]:
    outcomes: dict[str, dict] = defaultdict(lambda: {"semantic_excluded": 0, "remaining": 0})
    for item in index.excluded:
        outcomes[_text(item.get("rule_id"))]["semantic_excluded"] += 1
    for item in index.items:
        outcomes[_text(item.get("rule_id"))]["remaining"] += 1
    return outcomes


def _rule_funnel(index: _Index) -> dict:
    rows: dict[str, dict] = {}
    orders: dict[str, set[str]] = defaultdict(set)

    def row(rule_id: str) -> dict:
        return rows.setdefault(rule_id, {
            "rule_id": rule_id, "candidate": 0, "deterministic": 0, "other": 0, "technical": 0,
            "order_count": 0, "semantic_excluded": 0, "reported": None, "human_excluded": None,
            "human_confirmed": 0, "remaining": 0, "zero_yield": False,
        })

    for code, issues in index.scoring_by_code.items():
        for issue in issues:
            rule_id = _text(issue.get("rule_id"))
            assessment = issue.get("assessment")
            bucket = ("candidate" if assessment == "candidate_issue"
                      else "deterministic" if assessment == "deterministic_issue" else "other")
            row(rule_id)[bucket] += 1
            orders[rule_id].add(code)
    for issues in index.technical_by_code.values():
        for issue in issues:
            row(_text(issue.get("rule_id")))["technical"] += 1
    for rule_id, outcome in _rule_outcomes(index).items():
        entry = row(rule_id)
        entry["semantic_excluded"] = outcome["semantic_excluded"]
        entry["remaining"] = outcome["remaining"]
    for item in index.items:
        if (item.get("human_feedback") or {}).get("decision") == "include":
            row(_text(item.get("rule_id")))["human_confirmed"] += 1
    for rule_id, entry in rows.items():
        entry["order_count"] = len(orders[rule_id])
        # 「进入最终清单」取人工反馈之前的口径。没有 rule_counts 的旧清单只在
        # 确实发生过人工反馈时才无法还原，此时留空而不是给一个偏小的数。
        if index.rule_counts is not None:
            entry["reported"] = index.rule_counts.get(rule_id, 0)
        elif not index.has_feedback:
            entry["reported"] = entry["remaining"]
        if entry["reported"] is not None and entry["reported"] >= entry["remaining"]:
            entry["human_excluded"] = entry["reported"] - entry["remaining"]
        entry["zero_yield"] = entry["candidate"] + entry["deterministic"] > 0 and entry["reported"] == 0

    ordered = sorted(rows.values(), key=lambda entry: (-(entry["candidate"] + entry["deterministic"]), entry["rule_id"]))
    totals = {key: sum(entry[key] for entry in ordered)
              for key in ("candidate", "deterministic", "technical", "semantic_excluded", "remaining")}
    reported = [entry["reported"] for entry in ordered]
    totals["reported"] = sum(reported) if all(value is not None for value in reported) else None
    totals["human_excluded"] = totals["reported"] - totals["remaining"] if totals["reported"] is not None else None
    candidates = totals["candidate"] + totals["deterministic"]
    zero_yield_candidates = sum(entry["candidate"] + entry["deterministic"] for entry in ordered if entry["zero_yield"])
    totals["zero_yield_rule_count"] = sum(entry["zero_yield"] for entry in ordered)
    totals["zero_yield_candidate_count"] = zero_yield_candidates
    totals["zero_yield_candidate_share"] = zero_yield_candidates / candidates if candidates else None
    return {"totals": totals, "rules": ordered}


def _order_funnel(index: _Index, funnel: dict) -> dict:
    zero_yield_rules = {entry["rule_id"] for entry in funnel["rules"] if entry["zero_yield"]}
    flagged = [record for record in index.records if _text(record.get("audit_level"))]

    def only_zero_yield(record: dict) -> bool:
        issues = index.scoring_by_code.get(order_code(record), [])
        return bool(issues) and all(_text(issue.get("rule_id")) in zero_yield_rules for issue in issues)

    remaining_orders = {order_code(item) for item in index.items}
    declared = index.final.get("affected_order_count")
    reported_orders = declared if isinstance(declared, int) and declared >= len(remaining_orders) else len(remaining_orders)
    return {
        "batch_orders": len({order_code(record) for record in index.records}),
        "flagged_orders": len(flagged),
        "flagged_only_by_zero_yield_rules": sum(only_zero_yield(record) for record in flagged),
        "reported_orders": reported_orders,
        "remaining_orders": len(remaining_orders),
    }


def _cleared_key(item: dict) -> tuple:
    decision = item.get("decision_evidence") or {}
    return (_text(item.get("rule_id")), _text(item.get("rf_table")),
            _text(item.get("rf_field") or item.get("field")),
            _text(decision.get("brand")), _text(decision.get("expected_range")))


def _group_cleared(index: _Index) -> dict[tuple, list[dict]]:
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for item in index.excluded:
        groups[_cleared_key(item)].append(item)
    return groups


def _reviewer_cleared(index: _Index) -> dict:
    rows = []
    for (rule_id, table, field, brand, expected_range), members in _group_cleared(index).items():
        notes = [
            f"{remark_field_display_name(remark.get('field'))}：{_text(remark.get('value'))}"
            for member in members for remark in _as_list(member.get("original_remarks")) if _text(remark.get("value"))
        ]
        decisions = [member.get("decision_evidence") or {} for member in members]
        rows.append({
            "rule_id": rule_id, "rf_table": table, "rf_form_name": rf_form_display_name(table) if table else None,
            "field": field, "field_label": members[0].get("field_label"), "brand": brand or None,
            "expected_range": expected_range or None,
            "count": len(members), "order_count": len({order_code(member) for member in members}),
            "observed_values": _ranked([_text(decision.get("raw_value")) for decision in decisions]),
            "reasons": _ranked([_text((member.get("semantic_exclusion") or {}).get("reason")) for member in members]),
            "field_notes": _ranked(notes, limit=6),
            "order_codes": sorted({order_code(member) for member in members})[:50],
        })
    rows.sort(key=lambda entry: (-entry["count"], entry["rule_id"], entry["rf_table"], entry["field"], entry["brand"] or ""))
    return {"count": len(index.excluded), "groups": rows}


def _uncovered_profiles(index: _Index) -> dict:
    groups: dict[tuple, dict] = {}
    for code, issues in index.technical_by_code.items():
        for issue in issues:
            if issue.get("rule_id") != UNCOVERED_RULE:
                continue
            evidence = _json(issue.get("evidence"))
            key = (_text(evidence.get("rf_table")), _text(evidence.get("brand")), _text(evidence.get("reason")))
            entry = groups.setdefault(key, {"diagnostics": 0, "orders": set(), "fields": {}})
            entry["diagnostics"] += 1
            entry["orders"].add(code)
            for field in _as_list(evidence.get("uncovered_fields")):
                entry["fields"][_text(field.get("field"))] = _text(field.get("label")) or _text(field.get("field"))
    unit_of = {code: _text(record.get("operation_unit")) or "未知单位" for code, record in index.records_by_code.items()}
    batch_units = Counter(unit_of.values())
    rows, brand_orders, unit_orders = [], defaultdict(set), defaultdict(set)
    for (table, brand, reason), entry in groups.items():
        orders = entry["orders"]
        brand_orders[brand].update(orders)
        for code in orders:
            unit_orders[unit_of.get(code, "未知单位")].add(code)
        rows.append({
            "rf_table": table, "rf_form_name": rf_form_display_name(table) if table else None,
            "brand": brand or None, "reason": reason or None,
            "diagnostics": entry["diagnostics"], "order_count": len(orders),
            "fields": [{"field": field, "label": label} for field, label in sorted(entry["fields"].items())],
            "units": _ranked([unit_of.get(code, "未知单位") for code in orders], limit=8),
            "sample_order_codes": sorted(orders)[:5],
        })
    rows.sort(key=lambda entry: (-entry["order_count"], entry["rf_table"], entry["brand"] or "", entry["reason"] or ""))
    all_orders: set[str] = set()
    for entry in groups.values():
        all_orders.update(entry["orders"])
    return {
        "diagnostics": sum(entry["diagnostics"] for entry in groups.values()),
        "order_count": len(all_orders),
        "groups": rows,
        "by_brand": sorted(({"brand": brand or None, "order_count": len(orders)} for brand, orders in brand_orders.items()),
                           key=lambda entry: (-entry["order_count"], entry["brand"] or "")),
        "by_unit": sorted((
            {"operation_unit": unit, "uncovered_orders": len(orders), "batch_orders": batch_units[unit],
             "ratio": round(len(orders) / batch_units[unit], 4) if batch_units[unit] else None}
            for unit, orders in unit_orders.items()
        ), key=lambda entry: (-entry["uncovered_orders"], entry["operation_unit"])),
    }


def _derived_issues(index: _Index, funnel: dict) -> dict:
    groups: dict[tuple, dict] = {}
    for code, issues in index.scoring_by_code.items():
        for issue in issues:
            evidence = _json(issue.get("evidence"))
            reason_rule = _text(evidence.get("reason_rule_id"))
            if not reason_rule:
                continue
            remarks = evidence.get("remark_candidates") or evidence.get("handling_record_candidates")
            present = isinstance(remarks, dict) and any(_text(value) for value in remarks.values())
            entry = groups.setdefault((_text(issue.get("rule_id")), reason_rule), {"count": 0, "remark_present": 0, "orders": set()})
            entry["count"] += 1
            entry["remark_present"] += present
            entry["orders"].add(code)
    rows = []
    for (rule_id, reason_rule), entry in groups.items():
        source = next((item for item in funnel["rules"] if item["rule_id"] == reason_rule), {})
        rows.append({
            "rule_id": rule_id, "reason_rule_id": reason_rule, "count": entry["count"],
            "remark_present": entry["remark_present"], "order_count": len(entry["orders"]),
            "source_candidates": source.get("candidate", 0) + source.get("deterministic", 0),
            "source_reported": source.get("reported"),
        })
    rows.sort(key=lambda entry: (-entry["count"], entry["rule_id"], entry["reason_rule_id"]))
    candidates = funnel["totals"]["candidate"] + funnel["totals"]["deterministic"]
    total = sum(entry["count"] for entry in rows)
    return {"count": total, "share": total / candidates if candidates else None, "groups": rows}


def compute_diagnostics(snapshot: dict) -> dict:
    """五段无标注诊断。只返回数据支持的段落：缺确定性审核明细时不算出全零冒充"没有问题"。"""
    index = _Index(snapshot)
    available = {
        "rule_funnel": index.has_records, "order_funnel": index.has_records,
        "reviewer_cleared": index.has_excluded, "uncovered_profiles": index.has_records, "derived_issues": index.has_records,
    }
    result: dict[str, Any] = {
        "schema_version": DIAGNOSTICS_SCHEMA_VERSION,
        "availability": {**available, "non_json_evidence_count": index.non_json_evidence},
    }
    if not any(available.values()):
        result["unavailable_reason"] = "冻结快照没有确定性审核明细和语义排除记录，无法做规则层诊断"
        return result
    if index.has_records:
        funnel = _rule_funnel(index)
        result["rule_funnel"] = funnel
        result["order_funnel"] = _order_funnel(index, funnel)
        result["uncovered_profiles"] = _uncovered_profiles(index)
        result["derived_issues"] = _derived_issues(index, funnel)
    if index.has_excluded:
        result["reviewer_cleared"] = _reviewer_cleared(index)
    return result


def _range_checks(snapshot: dict) -> dict[tuple, dict]:
    """冻结配置下的量程判定，按（工单、表、行、字段）索引；没有冻结配置时为空。"""
    profiles = snapshot.get("range_profiles")
    if not profiles or not snapshot.get("dataset"):
        return {}
    from app.services.ops_audit.evaluation_replay import replay_range_rules

    replay = replay_range_rules(snapshot["dataset"], profiles=profiles, order_codes=set(snapshot["orders"]),
                                continue_on_order_error=True, weekly_only=True)
    return {(row["working_order_code"], row["table"], row["row_index"], row["field"]): row
            for row in replay.get("range_checks", [])}


def _form_row(snapshot: dict, case: dict) -> dict | None:
    rows = (snapshot.get("orders") or {}).get(case["order_code"], {}).get("rf_forms", {}).get(case.get("table")) or []
    index = case.get("row_index")
    return rows[index] if isinstance(index, int) and 0 <= index < len(rows) else None


def _field_label(snapshot: dict, table: str | None, field: str | None) -> str | None:
    for key, section in (snapshot.get("range_profiles") or {}).items():
        if not key.endswith("_weekly_check_profiles") or not isinstance(section, dict):
            continue
        for entry in (section.get(table) or {}).get("fields") or []:
            if isinstance(entry, dict) and entry.get("field") == field:
                return _text(entry.get("label")) or None
    return None


def _evidence_brief(raw: Any) -> dict:
    """把规则证据压成可读摘要；解析不出的原样保留，不静默丢弃。"""
    if _unparsed(raw):
        return {"raw_evidence_text": _clip(raw)}
    evidence = _json(raw)
    brief: dict[str, Any] = {}
    for key, value in evidence.items():
        if key == "working_order_code" or key in _RANGE_EVIDENCE_KEYS or value is None or value == "" or value == [] or value == {}:
            continue
        if isinstance(value, (str, int, float, bool)):
            brief[key] = _clip(value)
        elif isinstance(value, list) and len(value) <= 8 and all(isinstance(row, dict) for row in value):
            brief[key] = [{name: _clip(row.get(name)) for name in list(row)[:6]} for row in value]
        elif isinstance(value, dict) and len(value) <= 8 and all(
                isinstance(row, (str, int, float, bool)) or row is None for row in value.values()):
            brief[key] = {name: _clip(row) for name, row in value.items()}
    expected = evidence.get("expected_range")
    if isinstance(expected, dict):
        from app.services.ops_audit.rules.rf_range_rules import _range_spec_text

        brief["expected_range"] = expected.get("text") or _range_spec_text(expected)
    observed = evidence.get("observed_value")
    if isinstance(observed, dict):
        brief["observed_value"] = observed.get("raw_value")
    remarks = evidence.get("remark_candidates") or evidence.get("handling_record_candidates")
    if isinstance(remarks, dict):
        brief["remarks"] = [{"field": name, "label": remark_field_display_name(name), "value": _clip(_text(value))}
                            for name, value in remarks.items() if _text(value)][:6]
    return brief


def _hit(issue: dict) -> dict:
    return {
        "rule_id": issue.get("rule_id"), "assessment": issue.get("assessment"),
        "severity": issue.get("severity"), "category": issue.get("category"),
        "message": _clip(issue.get("message")), "evidence": _evidence_brief(issue.get("evidence")),
    }


def _range_cases_for(snapshot: dict, range_cases: dict, item: dict) -> list[dict]:
    """把最终清单里的量程条目对应回字段级案例；同一字段多行时按实测值区分。"""
    code = order_code(item)
    field = _text(item.get("rf_field") or item.get("field"))
    candidates = range_cases.get((code, _text(item.get("rf_table")), field), [])
    raw = _text((item.get("decision_evidence") or {}).get("raw_value"))
    matched = [case for case in candidates
               if _text((_form_row(snapshot, case) or {}).get(field)) == raw and raw]
    return matched or candidates


def case_evidence(snapshot: dict, case: dict, index: _Index | None = None, checks: dict | None = None) -> dict:
    """单条案例的判定依据：工单信息、规则命中、表单字段与量程、备注、最终清单结论。"""
    index = index or _Index(snapshot)
    code, rule_id, scope = case["order_code"], case.get("rule_id"), case.get("scope")
    record = index.records_by_code.get(code, {})
    hits = []
    for issue in index.scoring_by_code.get(code, []):
        if rule_id and issue.get("rule_id") != rule_id:
            continue
        evidence = _json(issue.get("evidence"))
        if scope == "rf_field" and (evidence.get("field") not in (None, case.get("field"))
                                    or evidence.get("rf_table") not in (None, case.get("table"))):
            continue
        hits.append(_hit(issue))
    finals = []
    for status, rows in (("reported", index.items), ("cleared", index.excluded)):
        for item in rows:
            if order_code(item) != code or (rule_id and item.get("rule_id") != rule_id):
                continue
            if scope == "final_item" and item.get("issue_id") != case.get("issue_id"):
                continue
            decision = item.get("decision_evidence") or {}
            finals.append({
                "status": status, "issue_id": item.get("issue_id"), "rule_id": item.get("rule_id"),
                "message": _clip(item.get("message")), "review_stage": item.get("review_stage"),
                "review_status": item.get("review_status"),
                "semantic_reason": _clip((item.get("semantic_exclusion") or {}).get("reason")),
                "human_decision": (item.get("human_feedback") or {}).get("decision"),
                "raw_value": decision.get("raw_value"), "brand": decision.get("brand"),
                "expected_range": decision.get("expected_range"),
            })

    def order_field(key: str, *aliases: str) -> Any:
        sources = [record, snapshot.get("orders", {}).get(code, {}), *(((snapshot.get("orders", {}).get(code, {}) or {}).get("stations") or [{}])[:1])]
        for source in sources:
            for name in (key, *aliases):
                if source.get(name) not in (None, ""):
                    return source.get(name)
        return None

    # 只保留案例自带的标识键：清单里的案例尚未入集时，要靠它原样重建出同一个案例 ID
    # （图片识别案例的标识还包含附件）。
    result: dict[str, Any] = {
        "case": {key: case[key] for key in (
            "id", "stage", "scope", "rule_id", "order_code", "table", "row_index", "field", "issue_id", "severity",
            "category", "attachment")
            if key in case},
        "order": {
            "working_order_code": code, "station_name": order_field("station_name", "STATIONNAME", "station_name"),
            "operation_unit": order_field("operation_unit", "OPERATIONUNIT", "operation_unit"),
            "order_type": order_field("order_type", "DDWORKINGORDERTYPE"),
            "maintenance_type": order_field("maintenance_type", "MAINTENANCETYPE"),
            "finish_time": order_field("finish_time", "FINISHTIME"),
        },
        "rule_hits": hits,
        "final_items": finals,
    }
    if scope != "rf_field":
        return result
    table, name, row = case.get("table"), case.get("field"), _form_row(snapshot, case)
    check = (checks or {}).get((code, table, case.get("row_index"), name))
    result["field"] = {
        "table": table, "form_name": rf_form_display_name(table) if table else None,
        "row_index": case.get("row_index"), "field": name, "field_label": _field_label(snapshot, table, name),
        "raw_value": row.get(name) if row is not None else None,
        "check_status": check["status"] if check else None,
        "normalized_value": check.get("normalized_value") if check else None,
        "expected_range": dict(check["expected_range"]) if check else None,
        "device_model": row.get("DEVICEMODEL") if row is not None else None,
        "brand": row.get("DEVICEBRAND") if row is not None else None,
        "pollutant_type": row.get("POLLUTANTTYPE") if row is not None else None,
    }
    result["remarks"] = [
        {"field": key, "label": remark_field_display_name(key), "value": _clip(_text(value))}
        for key, value in (row or {}).items() if _text(value) and remark_field_display_name(key) != key
    ]
    result["diagnostics"] = [
        _hit(issue) for issue in index.technical_by_code.get(code, [])
        if _json(issue.get("evidence")).get("rf_table") in (None, table)
    ]
    return result


def _member_summary(entry: dict) -> str:
    field = entry.get("field")
    if field:
        status = {"issue": "判为越界", "no_issue": "判为正常"}.get(field.get("check_status"), "未比对")
        return f"{field.get('raw_value')}（{status}）"
    return "、".join(sorted({str(hit.get("rule_id")) for hit in entry.get("rule_hits", [])})) or "无规则命中"


def _item(kind: str, priority: int, rule_id: str | None, title: str, reason: str,
          case_ids: list[str], evidence: dict[str, dict]) -> dict:
    return {
        "kind": kind, "priority": priority, "rule_id": rule_id, "title": title, "reason": reason,
        "case_ids": case_ids,
        "members": [{"case_id": case_id, "order_code": entry["order"]["working_order_code"],
                     "station_name": entry["order"].get("station_name"), "summary": _member_summary(entry)}
                    for case_id, entry in ((case_id, evidence[case_id]) for case_id in case_ids)],
    }


class _Worklist:
    def __init__(self, snapshot: dict, sample_limits: dict) -> None:
        self.snapshot = snapshot
        self.index = _Index(snapshot)
        self.cases = build_cases(snapshot)
        self.by_id = {case["id"]: case for case in self.cases}
        self.range_cases: dict[tuple, list[dict]] = defaultdict(list)
        for case in self.cases:
            if case["scope"] == "rf_field":
                self.range_cases[(case["order_code"], case["table"], case["field"])].append(case)
        self.checks = _range_checks(snapshot)
        self.rng = random.Random(_text(snapshot.get("audit_digest")) or _text(snapshot.get("dataset_digest")) or "ops-audit")
        self.limits = {**DEFAULT_SAMPLE_LIMITS, **(sample_limits or {})}
        self.evidence: dict[str, dict] = {}
        self.items: list[dict] = []

    def remember(self, cases: list[dict | None]) -> list[str]:
        ids = []
        for case in cases:
            if case is None:
                continue
            if case["id"] not in self.evidence:
                self.evidence[case["id"]] = case_evidence(self.snapshot, case, self.index, self.checks)
            ids.append(case["id"])
        return ids

    def add(self, kind: str, priority: int, rule_id: str | None, title: str, reason: str, case_ids: list[str]) -> None:
        if case_ids:
            self.items.append(_item(kind, priority, rule_id, title, reason, case_ids, self.evidence))


def _in_snapshot(snapshot: dict, code: str) -> bool:
    return code in (snapshot.get("orders") or {})


def build_worklist(snapshot: dict, diagnostics: dict | None = None, *, sample_limits: dict | None = None) -> dict:
    """由诊断生成的待标注清单。纯快照函数，标注状态由调用方按当前数据集版本合并。"""
    diagnostics = diagnostics or compute_diagnostics(snapshot)
    builder = _Worklist(snapshot, sample_limits)
    index = builder.index
    kept = [item for item in index.items if item.get("rule_id") == RANGE_RULE]
    families: set[tuple] = set()
    for item in kept:
        decision = item.get("decision_evidence") or {}
        families.add((_text(item.get("rf_table")), _text(item.get("rf_field") or item.get("field")), _text(decision.get("brand"))))
        builder.add("range_kept", 1, RANGE_RULE,
                    f"留到最终清单的超量程：{rf_form_display_name(item.get('rf_table'))} {item.get('field_label') or item.get('rf_field')}"
                    f"（{decision.get('brand')}）实测 {decision.get('raw_value')}，量程 {decision.get('expected_range')}",
                    "规则判为越界并通过了语义复核，需确认是否确为问题",
                    builder.remember(_range_cases_for(snapshot, builder.range_cases, item)))

    cleared = _group_cleared(index)
    for key, members in sorted(cleared.items(), key=lambda pair: (-len(pair[1]), pair[0])):
        rule_id, table, field, brand, expected_range = key
        if rule_id != RANGE_RULE:
            continue
        families.add((table, field, brand))
        selected, seen = [], set()
        for member in members:
            for case in _range_cases_for(snapshot, builder.range_cases, member):
                if case["id"] not in seen:
                    seen.add(case["id"])
                    selected.append(case)
        if selected:
            note = next((_text(remark.get("value")) for member in members
                         for remark in _as_list(member.get("original_remarks")) if _text(remark.get("value"))), "")
            builder.add("range_cleared", 2, RANGE_RULE,
                        f"被复核清除的超量程：{rf_form_display_name(table)} {members[0].get('field_label') or field}"
                        f"（{brand}）配置量程 {expected_range}，共 {len(selected)} 条",
                        "规则判为越界，复核器依据表单说明清除；需确认以哪个量程口径为准" + (f"。表单填写：{note}" if note else ""),
                        builder.remember(selected))

    cleared_rules: dict[str, set[str]] = defaultdict(set)
    for (rule_id, _, _, _, _), members in cleared.items():
        if rule_id != RANGE_RULE:
            cleared_rules[rule_id].update(order_code(member) for member in members if _in_snapshot(snapshot, order_code(member)))
    for rule_id, codes in sorted(cleared_rules.items()):
        builder.add("other_cleared", 3, rule_id, f"被复核清除的候选：{rule_id}，共 {len(codes)} 单",
                    "候选问题被语义复核清除，需确认清除是否正确",
                    builder.remember([make_case(FINAL_STAGE, code, "rule", rule_id=rule_id) for code in sorted(codes)]))

    final_by_rule: dict[str, list[dict]] = defaultdict(list)
    for item in index.items:
        if item.get("review_stage") == "deterministic" and item.get("rule_id") != RANGE_RULE and item.get("issue_id"):
            case = make_case(FINAL_STAGE, order_code(item), "final_item", issue_id=item["issue_id"],
                             rule_id=item.get("rule_id"), severity=item.get("severity"))
            if case["id"] in builder.by_id:
                final_by_rule[_text(item.get("rule_id"))].append(case)
    for rule_id, selected in sorted(final_by_rule.items()):
        builder.add("deterministic_final", 4, rule_id, f"最终清单中的确定性问题：{rule_id}，共 {len(selected)} 条",
                    "规则判为确定性问题并进入最终清单，需确认是否确为问题", builder.remember(selected))

    zero_yield = [entry for entry in (diagnostics.get("rule_funnel") or {}).get("rules", []) if entry["zero_yield"]]
    for entry in sorted(zero_yield, key=lambda row: (-row["candidate"], row["rule_id"])):
        pool = sorted(code for code, issues in index.scoring_by_code.items()
                      if _in_snapshot(snapshot, code) and any(issue.get("rule_id") == entry["rule_id"] for issue in issues))
        chosen = sorted(builder.rng.sample(pool, min(builder.limits["zero_yield_sample"], len(pool))))
        builder.add("zero_yield_sample", 5, entry["rule_id"],
                    f"零产出规则抽样：{entry['rule_id']}，候选 {entry['candidate']} 条、最终 0 条，抽 {len(chosen)} 单",
                    "规则产生候选但无一进入最终清单；若抽样中有真问题，说明复核环节把问题清掉了",
                    builder.remember([make_case(FINAL_STAGE, code, "rule", rule_id=entry["rule_id"]) for code in chosen]))

    # 对照样本只收量程比对判为正常、自动审核因而没有报出的字段：证据页上有实测值与配置量程可核对。
    # 优先取与已报或被清除的超量程同表单、同字段、同品牌的（同一量程口径下的对照组），没有这样的
    # 字段时从全部判为正常的字段里抽。整单级的"未报问题工单"不进清单：证据页上只有工单号，
    # 没有可核对的依据，标注人无从判定。
    if builder.checks:
        from app.services.ops_audit.rules.rf_range_rules import _normalize_profile_brand, _profile_model_text

        aliases = (snapshot.get("range_profiles") or {}).get("brand_aliases", {})
        fields = {(table, field) for table, field, _ in families}
        brands = {brand for _, _, brand in families if brand}
        matched, normal = [], []
        for (code, table, row_index, field), check in builder.checks.items():
            if check.get("status") != "no_issue":
                continue
            case = builder.by_id.get(make_case(RANGE_STAGE, code, "rf_field", rule_id=RANGE_RULE,
                                               table=table, row_index=row_index, field=field)["id"])
            if case is None:
                continue
            normal.append(case)
            row = _form_row(snapshot, {"order_code": code, "table": table, "row_index": row_index}) or {}
            same_brand = _normalize_profile_brand(row.get("DEVICEBRAND") or row.get("BRAND"), aliases, _profile_model_text(row))
            if (table, field) in fields and same_brand in brands:
                matched.append(case)
        same_family = bool(matched)
        pool = matched if same_family else normal
        chosen = sorted(builder.rng.sample(pool, min(builder.limits["negative_control"], len(pool))),
                        key=lambda case: (case["order_code"], case["table"], case["row_index"], case["field"]))
        builder.add("negative_control", 6, None,
                    "量程比对判为正常的字段：" + ("与已报超量程同字段、同品牌" if same_family else "全部表单随机")
                    + f"，抽 {len(chosen)} 条",
                    "自动审核未报这些字段，实测值在配置量程内；需核对实测值、量程与表单填写说明，确认确实没有问题",
                    builder.remember(chosen))
    return {"schema_version": WORKLIST_SCHEMA_VERSION, "items": builder.items, "evidence": builder.evidence,
            "totals": {"items": len(builder.items), "cases": len(builder.evidence)}}


def with_progress(items: list[dict], dataset: dict) -> list[dict]:
    """把当前数据集版本的标签状态合并到清单项上；全部判定的项标记 done 供页面归档。"""
    labels = {case["id"]: (case.get("label") or {}) for case in dataset.get("cases") or []}
    merged = []
    for item in items:
        states = {case_id: labels.get(case_id, {}).get("label", "unknown") for case_id in item["case_ids"]}
        pending = sum(state not in DECIDED_LABELS for state in states.values())
        merged.append({
            **item, "case_states": states,
            "labeled": len(states) - pending,
            "pending": pending,
            "done": pending == 0,
        })
    return merged


def progress_summary(items: list[dict]) -> dict:
    """清单进度：清单项数与案例条数分开给。

    一项是一组同口径案例（可整组判定），案例数才是实际要逐条判定的条数；页面上
    "还有多少要处理"看 ``pending_items``，"还剩多少条案例"看 ``pending``——两者
    相差一个数量级，混用会让管理员以为清单条数对不上。
    """
    states: dict[str, str] = {}
    for item in items:
        for case_id, state in item.get("case_states", {}).items():
            states.setdefault(case_id, state)
    by_kind: dict[str, dict] = {}
    seen: dict[str, set[str]] = defaultdict(set)
    pending_items = 0
    for item in items:
        entry = by_kind.setdefault(item["kind"], {"items": 0, "cases": 0, "labeled": 0})
        entry["items"] += 1
        for case_id in item["case_ids"]:
            if case_id not in seen[item["kind"]]:
                seen[item["kind"]].add(case_id)
                entry["cases"] += 1
                entry["labeled"] += item.get("case_states", {}).get(case_id) in DECIDED_LABELS
        # 尚有未判定案例的项才算待办；整组判定后该项即清零。
        if any(item.get("case_states", {}).get(case_id) not in DECIDED_LABELS
               for case_id in item["case_ids"]):
            pending_items += 1
    return {
        "items": len(items), "cases": len(states),
        "labeled": sum(state in DECIDED_LABELS for state in states.values()),
        "pending": sum(state not in DECIDED_LABELS for state in states.values()),
        "pending_items": pending_items,
        "by_kind": by_kind,
    }


def find_artifact(store, kind: str, snapshot_id: str, version: int) -> tuple[str, dict] | None:
    """按（快照, 结构版本）找已缓存的诊断或清单，不触发重建。"""
    for artifact_id in store.list_ids(kind):
        record = store.get(kind, artifact_id)
        if isinstance(record, dict) and record.get("snapshot_id") == snapshot_id and record.get("schema_version") == version:
            return artifact_id, record
    return None


def _cached(store, kind: str, snapshot_id: str, version: int, build) -> tuple[str, dict]:
    found = find_artifact(store, kind, snapshot_id, version)
    if found is not None:
        return found
    record = build()
    return store.put(kind, record), record


def resolve_case_evidence(snapshot: dict, case: dict, cached: dict | None = None) -> dict:
    """清单里已有的证据直接复用；清单外的案例现算，并带上当前标签。"""
    if cached is not None:
        return {**cached, "label": case.get("label")}
    checks = _range_checks(snapshot) if case.get("scope") == "rf_field" else {}
    return {**case_evidence(snapshot, case, None, checks), "label": case.get("label")}


def diagnose(store, dataset: dict, load_snapshot) -> dict:
    """诊断按快照缓存：同一冻结快照不重复计算，结果也不随数据集版本变化。

    load_snapshot 是延迟加载器：命中缓存时不加载体积很大的冻结快照。
    """
    snapshot_id = dataset["snapshot_id"]

    def build() -> dict:
        return {"schema_version": DIAGNOSTICS_SCHEMA_VERSION, "snapshot_id": snapshot_id, **compute_diagnostics(load_snapshot())}

    artifact_id, record = _cached(store, "diagnostics", snapshot_id, DIAGNOSTICS_SCHEMA_VERSION, build)
    return {"diagnostics_id": artifact_id, **record}


def load_worklist(store, dataset: dict, load_snapshot) -> tuple[str, dict]:
    snapshot_id = dataset["snapshot_id"]

    def build() -> dict:
        return {"schema_version": WORKLIST_SCHEMA_VERSION, "snapshot_id": snapshot_id, **build_worklist(load_snapshot())}

    return _cached(store, "worklist", snapshot_id, WORKLIST_SCHEMA_VERSION, build)

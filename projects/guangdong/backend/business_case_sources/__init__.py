"""广东例行审核只提供按周聚合的明示反馈，不建立逐单案例或提供案例检索。"""
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from app.scheduled_tasks.business_memory.contracts import BusinessCaseSource, PeriodSummary, SourceSnapshot
from app.scheduled_tasks.business_memory.registry import register_business_case_source
from app.services.ops_audit import feedback_ledger as ledger
from app.services.ops_audit.rule_taxonomy import is_excluded_rule

TASKS = frozenset({"gd_routine_work_order_audit", "gd_sup_station_work_order_audit"})
LOCAL = timezone(timedelta(hours=8))
OUTCOMES = {"confirmed": "明确纳入", "rejected": "明确排除", "missed": "清单补充"}


def _week(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo:
        stamp = stamp.astimezone(LOCAL)
    day = stamp.date()
    return (day - timedelta(days=day.weekday())).isoformat()


class AuditFeedbackSource(BusinessCaseSource):
    key = "gd_audit_weekly_feedback"
    task_ids = TASKS
    period_summary = True

    def list_cases(self, task):
        # 兼容共享快照接口。只向整合器交付周统计，工单号仅用于内存去重。
        if not self.serves(task.task_id) or task.owner_user_id != "system":
            return SourceSnapshot.incomplete("audit task ownership mismatch")
        try:
            with ledger.default_ledger_path().open(encoding="utf-8") as stream:
                return self._aggregate(task.task_id, stream)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            # 不允许坏行静默消失，避免覆盖上次完整快照。
            return SourceSnapshot.incomplete("audit feedback ledger unavailable or invalid")

    @staticmethod
    def _aggregate(task_id, stream):
        first_week = {}
        votes = {}
        excluded = Counter()
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            ref = row.get("execution_ref") or ""
            if ref.partition("/")[0] != task_id:
                continue
            if (not re.fullmatch(r"[\w.-]+/[\w.-]+", ref)
                    or ledger.derive_execution_ref(row.get("source_ref") or "") != ref
                    or not row.get("snapshot_ref")):
                excluded["unverified_execution"] += 1
                continue
            if row.get("schema_version") != ledger.LEDGER_SCHEMA_VERSION:
                raise ValueError("unsupported ledger schema")
            outcome = row.get("outcome")
            if (row.get("channel") not in {"panel", "checklist"} or row.get("explicit") is not True
                    or outcome not in OUTCOMES or (outcome == "missed" and row["channel"] != "checklist")):
                excluded["not_explicit_feedback"] += 1
                continue
            code = row["order_code"].strip()
            rule = row.get("rule_id") or "UNMAPPED"
            if not code or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", rule) or is_excluded_rule(rule):
                excluded["invalid_dimension"] += 1
                continue
            week = _week(row["recorded_at"])
            # 同一反馈对象的新判断替换旧判断。不同对象的相反判断在工单规则层面排除。
            item = row.get("issue_id") or row.get("item_id")
            if not item:
                excluded["missing_item"] += 1
                continue
            first_week[code] = min(first_week.get(code, week), week)
            votes[code, rule, item] = outcome

        decisions = defaultdict(set)
        for (code, rule, _), outcome in votes.items():
            decisions[code, rule].add(outcome)
        weeks = defaultdict(lambda: defaultdict(Counter))
        for (code, rule), values in decisions.items():
            if len(values) != 1:
                excluded["conflicting_feedback"] += 1
                continue
            weeks[first_week[code]][rule][OUTCOMES[next(iter(values))]] += 1
        return SourceSnapshot.ok([
            PeriodSummary(f"{task_id}/{week}", week, {
                "口径": "按首次反馈周、规则统计有明确反馈的去重工单数。排除不等于误报，补充不等于核实漏审。",
                "规则反馈": {rule: dict(counts) for rule, counts in sorted(rules.items())},
            }) for week, rules in weeks.items()
        ], excluded)


def register():
    register_business_case_source(AuditFeedbackSource())

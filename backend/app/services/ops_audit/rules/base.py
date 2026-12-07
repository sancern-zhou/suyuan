"""Base helpers shared by deterministic ops audit rules."""

from __future__ import annotations

from typing import Any

from app.services.ops_audit.models import Issue
from app.services.ops_audit.rule_taxonomy import issue_category

# 组分站表单（sup_rf_common 及 sup_rf_* 专用分表）的列语义按 ruleitemtag 在
# sup_form_profiles.yaml 里单独建档，不走主网字段档案。主网规则若按字段名
# 命中同名的组分站列，判据（尤其时间/区间类）往往在源库里根本不成立：
# 例如 sup_rf_* 分表的 starttime/endtime 只存日期选值（时刻恒 00:00:00、
# 多数行 start==end），而 checkdate 是保存时自动戳，主网"检查时间应落在
# 起止时间内"的比较必然产生结构性误报（2026-12-07 组分站周报复盘：3 条
# RF_CHECK_TIME_OUTSIDE_RANGE 全部属此类）。按主网口径判定前先跳过 SUP 表。
SUP_FORM_TABLE_PREFIX = "SUP_"


def is_sup_form_table(table: str | None) -> bool:
    """Return whether the rf_forms key belongs to a component-station form table."""

    return str(table or "").upper().startswith(SUP_FORM_TABLE_PREFIX)


def add_issue(
    issues: list[Issue],
    rule_id: str,
    category: str,
    severity: str,
    field: str,
    message: str,
    evidence: str,
) -> None:
    issues.append(Issue(rule_id, issue_category(rule_id, category), severity, field, message, evidence))

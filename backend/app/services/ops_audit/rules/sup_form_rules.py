"""组分站表单档案驱动规则（sup_rf_common 按 ruleitemtag 建档，审核二期）。

判定逻辑全部来自 configs/sup_form_profiles.yaml 档案：
- SUP_FORMULA_RECALC：档案标注公式列复算（如 PANs 设定误差）；
- SUP_RANGE_OUT_OF_SPEC：档案标注阈值列或计算表达式（min/max 区间），
  超范围有备注降级人工复核，无备注判失败；
- SUP_REQUIRED_VALUE_EMPTY：档案标注必填数值列，"/"+说明备注豁免；
- SUP_DATE_REASONABLENESS：日期对区间/覆盖检查与单日期越界检查（not_future/not_past）；
- SUP_ABNORMAL_NO_REMARK：档案声明异常取值（如"异常/不合格"），命中且无备注即问题；
- SUP_CYCLE_TIMELINESS：周期任务表单侧口径（填写滞后、质控数据文件过期）。

规则仅处理带 RULEITEMTAG 的组分站表单（含 sup_rf_common 与专用分表），主网 RF 分表不受影响。
"""

from __future__ import annotations

import ast
import json
import math
import re
from datetime import date, datetime
from typing import Any

from app.services.ops_audit.config import load_sup_form_profiles
from app.services.ops_audit.models import Issue
from app.services.ops_audit.rules.base import add_issue

FORMULA_RULE_ID = "SUP_FORMULA_RECALC"
RANGE_RULE_ID = "SUP_RANGE_OUT_OF_SPEC"
REQUIRED_RULE_ID = "SUP_REQUIRED_VALUE_EMPTY"
DATE_RULE_ID = "SUP_DATE_REASONABLENESS"
TIMELINESS_RULE_ID = "SUP_CYCLE_TIMELINESS"
ABNORMAL_RULE_ID = "SUP_ABNORMAL_NO_REMARK"
CHECKDATE_OVERWRITE_RULE_ID = "SUP_CHECKDATE_OVERWRITTEN_BY_SAVE"

# 检查日期被保存动作覆盖的判定列：作业日期事实（校准日期与起止日期）。
# 2026-12-07 业务确认：组分站表单的 checkdate 由保存动作写入，后续编辑会把
# 作业日期冲成保存日期（新峰 CH2611271795750220444：校准/起止/稳定/回降全为
# 11-27，checkdate 被冲成 11-29 00:00:00，而 11-29 正是 UpdateTime 的日期）。
JOB_DATE_COLUMNS = ("calibrationdate", "starttime", "endtime")

# 与 attachment_rules.ATTACHMENT_PROFILE 相同的模块级加载模式；测试可通过
# reload_sup_form_profiles() 刷新。
SUP_FORM_PROFILES = load_sup_form_profiles()


def reload_sup_form_profiles() -> dict[str, Any]:
    global SUP_FORM_PROFILES
    SUP_FORM_PROFILES = load_sup_form_profiles()
    return SUP_FORM_PROFILES

SKIP_TOKENS = {"", "/", "-", "—", "nan", "none", "null", "无", "不适用", "无此项", "未填写"}

_DATE_PATTERNS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%Y年%m月%d日",
)

_FILENAME_DATE_PATTERNS = (
    # 日期区间（如 2026-10-12至2026-10-18）：数据文件覆盖周期以区间末为准。
    re.compile(
        r"(?P<y>20\d{2})\s*[年./-]\s*(?P<m>\d{1,2})\s*[月./-]\s*(?P<d>\d{1,2})\s*日?"
        r"\s*[至~～\-—]{1,2}\s*"
        r"(?:(?P<y2>20\d{2})\s*[年./-]?)?\s*(?P<m2>\d{1,2})\s*[月./-]\s*(?P<d2>\d{1,2})\s*日?"
    ),
    re.compile(r"(?P<y>20\d{2})\s*[年./-]\s*(?P<m>\d{1,2})\s*[月./-]\s*(?P<d>\d{1,2})\s*日?"),
    re.compile(r"(?P<y>20\d{2})(?P<m>\d{2})(?P<d>\d{2})"),
    re.compile(r"(?P<m>\d{1,2})\s*月\s*(?P<d>\d{1,2})\s*日?"),
)

_DATA_FILE_EXTENSIONS = (".xls", ".xlsx", ".csv", ".doc", ".docx", ".pdf")

_FORM_REMARK_FIELDS = ("REMARK", "REMARKS", "remark", "SUBMITREMARK")


def form_item_tag(form: dict[str, Any]) -> str | None:
    """Return the ruleitemtag (form type code) of a sup_rf_common form row."""

    for key in ("RULEITEMTAG", "ruleitemtag", "RuleItemTag"):
        value = form.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def check_sup_form_rules(
    order: dict[str, Any],
    forms: list[tuple[str, dict[str, Any]]],
    issues: list[Issue],
    wo_commonfiles: list[dict[str, Any]] | None = None,
    sup_taskitems: list[dict[str, Any]] | None = None,
) -> None:
    """Run profile-driven checks over sup forms of one work order."""

    catalog = SUP_FORM_PROFILES.get("form_profiles") or {}
    if not catalog:
        return
    common_files = wo_commonfiles or []
    task_items = sup_taskitems or []
    for table, form in forms:
        if form.get("_query_error"):
            continue
        tag = form_item_tag(form)
        if not tag:
            continue
        profile = catalog.get(tag)
        if not profile or profile.get("enabled") is False:
            continue
        check_formula_columns(order, table, tag, form, profile, issues)
        check_range_columns(order, table, tag, form, profile, issues)
        check_required_value_columns(order, table, tag, form, profile, issues)
        check_date_columns(order, table, tag, form, profile, issues)
        check_checkdate_overwrite(order, table, tag, form, profile, issues)
        check_abnormal_columns(order, table, tag, form, profile, issues)
        check_cycle_timeliness(order, table, tag, form, profile, common_files, task_items, issues)


# ---------------------------------------------------------------------------
# 公式复算（SUP_FORMULA_RECALC）
# ---------------------------------------------------------------------------


def check_formula_columns(
    order: dict[str, Any],
    table: str,
    tag: str,
    form: dict[str, Any],
    profile: dict[str, Any],
    issues: list[Issue],
) -> None:
    violations = []
    for spec in profile.get("formula_columns") or []:
        target = str(spec.get("target") or "")
        actual = parse_form_number(form.get(target))
        if actual is None:
            continue
        expected = evaluate_formula(
            form,
            str(spec.get("expression") or ""),
            spec.get("inputs") or [],
            skip_if_inputs_zero=bool(spec.get("skip_if_inputs_zero")),
        )
        if expected is None:
            continue
        tolerance = float(spec.get("tolerance") or 0.5)
        if tolerance_mode_is_relative(spec):
            allowed = max(tolerance * abs(expected), 1e-9)
        else:
            allowed = tolerance
        if compare_mode_is_abs(spec):
            delta = abs(actual) - abs(expected)
        else:
            delta = actual - expected
        if abs(delta) <= allowed:
            continue
        violations.append(
            {
                "column": target,
                "label": spec.get("label") or target,
                "filled": round(actual, 6),
                "recalculated": round(expected, 6),
                "delta": round(delta, 6),
                "tolerance": tolerance,
                "compare_mode": "abs" if compare_mode_is_abs(spec) else "signed",
                "expression": spec.get("expression"),
                "inputs": {name: form.get(name) for name in spec.get("inputs") or [] if name in form},
            }
        )
    if not violations:
        return
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "ruleitemtag": tag,
        "violation_count": len(violations),
        "violations": violations[:20],
    }
    first = violations[0]
    add_issue(
        issues,
        FORMULA_RULE_ID,
        "数值逻辑",
        "高",
        f"sup_rf_common.{tag}.{first['column']}",
        (
            f"{profile.get('display_name') or tag}：{first['label']}填写值 "
            f"{first['filled']} 与复算值 {first['recalculated']} 不一致"
        ),
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def evaluate_formula(
    form: dict[str, Any],
    expression: str,
    input_columns: list[str],
    skip_if_inputs_zero: bool = False,
) -> float | None:
    """Safely evaluate a profile formula over numeric form columns."""

    if not expression:
        return None
    values: dict[str, float] = {}
    for column in input_columns:
        raw = form.get(column)
        if looks_like_numeric_range(raw):
            # 区间型取值（如流量目标值 "0.35-0.9"）不是单一数值：首数解析会得到错误操作数
            # （0.35），据此复算必然误报，故不复算。
            return None
        value = parse_form_number(raw)
        if value is None:
            return None
        values[column] = value
    if skip_if_inputs_zero and values and all(item == 0 for item in values.values()):
        # 0 填充占位行（如未执行校准的"校准后"列），不做复算。
        return None
    try:
        template = expression.format(**values)
    except (KeyError, IndexError, ValueError):
        return None
    try:
        tree = ast.parse(template, mode="eval")
    except (SyntaxError, ValueError):
        return None
    if not _ast_nodes_allowed(tree):
        return None
    try:
        result = compile(tree, "<sup_formula>", "eval")
        return float(eval(result, {"__builtins__": {}}, {}))  # noqa: S307 (AST 白名单校验后)
    except (ArithmeticError, ValueError, TypeError):
        return None


def _ast_nodes_allowed(node: ast.AST) -> bool:
    allowed = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant, ast.Add, ast.Sub,
               ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow, ast.USub, ast.UAdd)
    for child in ast.walk(node):
        if not isinstance(child, allowed):
            return False
        if isinstance(child, ast.Constant) and not isinstance(child.value, (int, float)):
            return False
    return True


def tolerance_mode_is_relative(spec: dict[str, Any]) -> bool:
    return str(spec.get("tolerance_mode") or "absolute").strip().lower() == "relative"


def compare_mode_is_abs(spec: dict[str, Any]) -> bool:
    """compare_mode=abs：填写值与复算值按绝对值比较（正负号仅属填报习惯的档案用）。"""

    return str(spec.get("compare_mode") or "signed").strip().lower() == "abs"


# "数值 区间分隔符 数值"：两数以连字符/波浪号/至/到相连且前无其他字符（排除负号、科学计数法）。
_NUMERIC_RANGE_PATTERN = re.compile(
    r"^\s*[-+]?\d+(?:\.\d+)?\s*(?:-|~|～|—|–|－|至|到)\s*[-+]?\d+(?:\.\d+)?"
)


def looks_like_numeric_range(value: Any) -> bool:
    """判断取值是否为区间文本（如 "0.35-0.9"、"16.7~18.4"），而非单一数值。"""

    if not isinstance(value, str):
        return False
    return bool(_NUMERIC_RANGE_PATTERN.match(value))


# ---------------------------------------------------------------------------
# 阈值/范围（SUP_RANGE_OUT_OF_SPEC）
# ---------------------------------------------------------------------------


def check_range_columns(
    order: dict[str, Any],
    table: str,
    tag: str,
    form: dict[str, Any],
    profile: dict[str, Any],
    issues: list[Issue],
) -> None:
    violations = []
    brand = _form_device_brand(form)
    for spec in profile.get("range_columns") or []:
        # 品牌分档：同一题号在不同仪器品牌下量程不同（如水溶性离子柱流量：
        # 4mm 柱 0.5~0.75 ml/min，2mm 柱 0.2~0.3 ml/min）。spec 给 brand_ranges
        # 时按品牌取区间；品牌未命中分档直接跳过——用错档位判定会产生系统性误报，
        # 宁可不判也不误报（该缺口由档案注释记录）。
        min_value = spec.get("min")
        max_value = spec.get("max")
        brand_ranges = spec.get("brand_ranges")
        if brand_ranges:
            spec_range = brand_ranges.get(brand) or brand_ranges.get("*")
            if not spec_range:
                continue
            min_value = spec_range.get("min")
            max_value = spec_range.get("max")
        # any_of 多分支区间：文档红字常写"≤±1%FS 或 10ppm"这类二选一判据，
        # 值落在任一分支内即合规，全部分支均越界才判违规。
        any_of_raw = spec.get("any_of")
        any_of_branches: list[tuple[Any, Any]] = []
        if isinstance(any_of_raw, list):
            for branch in any_of_raw:
                if not isinstance(branch, dict):
                    continue
                b_min = branch.get("min")
                b_max = branch.get("max")
                if b_min is None and b_max is None:
                    continue
                any_of_branches.append((b_min, b_max))
        expression = str(spec.get("expression") or "")
        if expression:
            # 计算型范围：对表达式结果判区间（如 示值误差=校准前读数-标准读数）；
            # 结果按 6 位小数取整，消除浮点噪声导致的贴边误判。
            column = str(spec.get("label") or "expression")
            value = evaluate_formula(form, expression, spec.get("inputs") or [])
            if value is not None:
                value = round(value, 6)
            raw = value
        else:
            column = str(spec.get("column") or "")
            raw = form.get(column)
            if str(spec.get("value_type") or "").strip().lower() == "duration_seconds":
                # 时长列（如 NH3 响应时间 T90："5min12s"/"3分钟"/"45min"/裸数秒），
                # 统一换算为秒后再判区间；裸数按秒（HJ 1393 口径以秒计）。
                value = parse_duration_seconds(raw)
            else:
                value = parse_form_number(raw)
        if value is None:
            continue
        if any_of_branches:
            if any(
                (b_min is None or value >= float(b_min)) and (b_max is None or value <= float(b_max))
                for b_min, b_max in any_of_branches
            ):
                continue
            min_value = any_of_branches[0][0]
            max_value = any_of_branches[0][1]
        elif min_value is not None and value < float(min_value):
            pass
        elif max_value is not None and value > float(max_value):
            pass
        else:
            continue
        remark = column_remark_text(form, spec.get("remark_column"))
        violations.append(
            {
                "column": column,
                "label": spec.get("label") or column,
                "value": round(value, 6),
                "raw_value": str(raw),
                "min": min_value,
                "max": max_value,
                "unit": spec.get("unit") or "",
                "brand": brand,
                "remark": remark,
                "with_remark": bool(remark),
            }
        )
    if not violations:
        return
    with_remark = [item for item in violations if item["with_remark"]]
    without_remark = [item for item in violations if not item["with_remark"]]
    display_name = profile.get("display_name") or tag
    if without_remark:
        evidence = {
            "working_order_code": order.get("WORKINGORDERCODE"),
            "ruleitemtag": tag,
            "with_remark": False,
            # 备注列在表单里真实存在且为空，与"备注信息未取得"是两种状态：
            # 前者应显示"未填写"，后者才是数据缺失。候选集为空（表单根本没有
            # 备注列）时不传该键，让下游保持 unavailable。
            **_range_remark_evidence(form, profile),
            "violations": without_remark[:20],
        }
        first = without_remark[0]
        add_issue(
            issues,
            RANGE_RULE_ID,
            "数值逻辑",
            "高",
            f"sup_rf_common.{tag}.{first['column']}",
            (
                f"{display_name}：{first['label']}填写值 {first['raw_value']} 超出标准范围 "
                f"{_range_text(first)}，且无异常情况备注"
            ),
            json.dumps(evidence, ensure_ascii=False, default=str),
        )
    if with_remark:
        evidence = {
            "working_order_code": order.get("WORKINGORDERCODE"),
            "ruleitemtag": tag,
            "with_remark": True,
            "needs_semantic_review": True,
            "review_basis": "超范围但已填写备注，需人工复核备注是否说明合理原因及处置结果。",
            **_range_remark_evidence(form, profile),
            "violations": with_remark[:20],
        }
        first = with_remark[0]
        add_issue(
            issues,
            RANGE_RULE_ID,
            "数值逻辑",
            "中",
            f"sup_rf_common.{tag}.{first['column']}",
            (
                f"{display_name}：{first['label']}填写值 {first['raw_value']} 超出标准范围 "
                f"{_range_text(first)}，已备注“{first['remark'][:30]}”，需人工复核"
            ),
            json.dumps(evidence, ensure_ascii=False, default=str),
        )


def _range_text(item: dict[str, Any]) -> str:
    min_value = item.get("min")
    max_value = item.get("max")
    unit = str(item.get("unit") or "").strip()
    return f"{min_value}~{max_value}{unit}".strip()


# ---------------------------------------------------------------------------
# 必填数值（SUP_REQUIRED_VALUE_EMPTY）
# ---------------------------------------------------------------------------


def check_required_value_columns(
    order: dict[str, Any],
    table: str,
    tag: str,
    form: dict[str, Any],
    profile: dict[str, Any],
    issues: list[Issue],
) -> None:
    blank_items = []
    placeholder_items = []
    for spec in profile.get("required_value_columns") or []:
        column = str(spec.get("column") or "")
        if column not in form:
            continue
        raw = form.get(column)
        text = "" if raw is None else str(raw).strip()
        remark = column_remark_text(form, spec.get("remark_column"))
        if text == "":
            blank_items.append({"column": column, "label": spec.get("label") or column, "raw": raw})
            continue
        if text in {"/", "-", "—"}:
            item = {
                "column": column,
                "label": spec.get("label") or column,
                "raw": text,
                "remark": remark,
            }
            if remark:
                continue
            placeholder_items.append(item)
    display_name = profile.get("display_name") or tag
    if blank_items:
        evidence = {
            "working_order_code": order.get("WORKINGORDERCODE"),
            "ruleitemtag": tag,
            "kind": "blank",
            "items": blank_items[:20],
        }
        first = blank_items[0]
        add_issue(
            issues,
            REQUIRED_RULE_ID,
            "完整性",
            "高",
            f"sup_rf_common.{tag}.{first['column']}",
            f"{display_name}：必填数值列 {first['label']} 为空",
            json.dumps(evidence, ensure_ascii=False, default=str),
        )
    if placeholder_items:
        evidence = {
            "working_order_code": order.get("WORKINGORDERCODE"),
            "ruleitemtag": tag,
            "kind": "placeholder_without_remark",
            "items": placeholder_items[:20],
        }
        first = placeholder_items[0]
        add_issue(
            issues,
            REQUIRED_RULE_ID,
            "完整性",
            "中",
            f"sup_rf_common.{tag}.{first['column']}",
            (
                f"{display_name}：必填数值列 {first['label']} 填“{first['raw']}”但无说明备注，"
                "如属合理免填请补充说明"
            ),
            json.dumps(evidence, ensure_ascii=False, default=str),
        )


# ---------------------------------------------------------------------------
# 日期合理性（SUP_DATE_REASONABLENESS）
# ---------------------------------------------------------------------------


def check_date_columns(
    order: dict[str, Any],
    table: str,
    tag: str,
    form: dict[str, Any],
    profile: dict[str, Any],
    issues: list[Issue],
) -> None:
    violations = []
    check_date = parse_form_date(form.get("CHECKDATE") or form.get("checkdate"))
    for spec in profile.get("date_columns") or []:
        label = spec.get("label") or "日期"
        start = parse_form_date(form.get(str(spec.get("start"))))
        end = parse_form_date(form.get(str(spec.get("end"))))
        if start is None and end is None:
            continue
        if start is not None and end is not None:
            if start == end:
                # 同日占位（常见于未真实维护日期对的表单），不判区间。
                continue
            if end < start:
                violations.append(_end_before_start_violation(label, start, end))
                continue
            valid_intervals = [int(item) for item in spec.get("valid_intervals_days") or []]
            if valid_intervals:
                tolerance = int(spec.get("interval_tolerance_days") or 0)
                actual_days = (_as_date(end) - _as_date(start)).days
                if not any(abs(actual_days - expected) <= tolerance for expected in valid_intervals):
                    violations.append(
                        {
                            "kind": "interval_not_standard",
                            "label": label,
                            "start": str(start),
                            "end": str(end),
                            "actual_days": actual_days,
                            "valid_intervals_days": valid_intervals,
                            "tolerance_days": tolerance,
                        }
                    )
                    continue
            # 有效期字段按自然日记录、截止日当天仍有效：end 被解析为 00:00:00，
            # 检查时间可能落在同一天更晚的时刻，逐时刻比较会把当天做的检查误判过期
            # （吴川振文 CH2611161794819739828：有效期 2026-11-16、检查 17:03:53）。
            # 与 rf_calibration_date_rules 同期口径统一，按日期粒度比较。
            if (
                spec.get("must_cover_checkdate")
                and check_date is not None
                and _as_date(end) < _as_date(check_date)
            ):
                violations.append(
                    {
                        "kind": "expired_before_checkdate",
                        "label": label,
                        "start": str(start),
                        "end": str(end),
                        "checkdate": str(check_date),
                    }
                )
            continue
        single_rule = str(spec.get("single_date_rule") or "").strip()
        single_value = end if end is not None else start
        # 单日期同样按自然日比较（同日不判越界），与有效期覆盖口径一致。
        if (
            single_rule == "not_future"
            and check_date is not None
            and _as_date(single_value) > _as_date(check_date)
        ):
            violations.append(
                {
                    "kind": "date_after_checkdate",
                    "label": label,
                    "date": str(single_value),
                    "checkdate": str(check_date),
                }
            )
        if (
            single_rule == "not_past"
            and check_date is not None
            and _as_date(single_value) < _as_date(check_date)
        ):
            violations.append(
                {
                    "kind": "date_before_checkdate",
                    "label": label,
                    "date": str(single_value),
                    "checkdate": str(check_date),
                }
            )
        if single_rule == "max_age_days" and check_date is not None and single_value is not None:
            # 单参考日期时效（如"检定日期+有效期1年"的每年检定项）：表单存的是
            # 检定/校准日期本身，按 距检查日期年龄 超过 max_age_days 判过期。
            max_age = spec.get("max_age_days")
            if max_age is not None:
                age_days = (_as_date(check_date) - _as_date(single_value)).days
                if age_days > int(max_age):
                    violations.append(
                        {
                            "kind": "stale_reference_date",
                            "label": label,
                            "date": str(_as_date(single_value)),
                            "checkdate": str(check_date),
                            "age_days": age_days,
                            "max_age_days": int(max_age),
                        }
                    )
    if not violations:
        return
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "ruleitemtag": tag,
        "violation_count": len(violations),
        "violations": violations[:20],
    }
    first = violations[0]
    add_issue(
        issues,
        DATE_RULE_ID,
        "时间合理性",
        "高",
        f"sup_rf_common.{tag}.{first.get('label', 'date')}",
        f"{profile.get('display_name') or tag}：{first['label']}日期异常（{_date_violation_text(first)}）",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


# ---------------------------------------------------------------------------
# 检查日期被保存动作覆盖（SUP_CHECKDATE_OVERWRITTEN_BY_SAVE）
# ---------------------------------------------------------------------------


def check_checkdate_overwrite(
    order: dict[str, Any],
    table: str,
    tag: str,
    form: dict[str, Any],
    profile: dict[str, Any],
    issues: list[Issue],
) -> None:
    """Detect checkdate that a later save overwrote with the save date.

    组分站表单的 checkdate 由保存动作写入（源库实证：checkdate 带时刻的行与
    CreateTime 精确到毫秒相等）。作业日期（calibrationdate/starttime/endtime）
    是表单里手工填的事实，后续编辑再保存时 checkdate 会被冲成当天日期，于是
    报表呈现"检查日期晚于作业日期"。2026-12-07 业务确认新峰 CH2611271795750220444
    即此形态：作业 11-27 完成，checkdate 被存成 11-29。

    判据要求三个条件同时成立，避免把"作业确实晚于校准日期"和"按日期粒度
    记录的常规填报"判成覆盖：
    1. checkdate 为日期粒度（00:00:00）——带时刻的值本身就是保存时间戳；
    2. checkdate 等于 UpdateTime 的日期且 UpdateTime 晚于 CreateTime 的日期
       ——证明确有一次跨日的重新保存；
    3. 作业日期列全部早于 checkdate（哨兵 1900-01-01 视为缺失）。

    连带影响：check_cycle_timeliness 用 checkdate 算填写滞后，被覆盖后滞后
    恒为 0，晚填会被洗白。evidence 里给出按作业日期重算的真实滞后。
    """

    check_date = parse_form_date(_form_value(form, "checkdate"))
    create_time = parse_form_date(_form_value(form, "createtime"))
    update_time = parse_form_date(_form_value(form, "updatetime"))
    if check_date is None or create_time is None or update_time is None:
        return
    if check_date.time() != datetime.min.time():
        return
    if _as_date(update_time) <= _as_date(create_time):
        return
    if _as_date(check_date) != _as_date(update_time):
        return

    form_dates = {
        column: parse_form_date(_form_value(form, column))
        for column in JOB_DATE_COLUMNS
    }
    job_dates = {
        column: value
        for column, value in form_dates.items()
        if value is not None and value.year >= 2000
    }
    if not job_dates:
        return
    if not all(_as_date(check_date) > _as_date(value) for value in job_dates.values()):
        return

    earliest_job = min(_as_date(value) for value in job_dates.values())
    actual_lag_days = (_as_date(update_time) - earliest_job).days
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "ruleitemtag": tag,
        "checkdate": str(check_date),
        "create_time": str(create_time),
        "update_time": str(update_time),
        "job_dates": {column: str(value) for column, value in job_dates.items()},
        "actual_lag_days": actual_lag_days,
        "timeliness_understated": True,
    }
    date_text = "、".join(f"{column}={_as_date(value)}" for column, value in job_dates.items())
    add_issue(
        issues,
        CHECKDATE_OVERWRITE_RULE_ID,
        "时间合理性",
        "中",
        f"sup_rf_common.{tag}.checkdate",
        (
            f"{profile.get('display_name') or tag}：检查日期 {_as_date(check_date)} 等于最后保存日期"
            f"（{update_time}），但作业日期为 {date_text}，检查日期疑似被保存动作覆盖；"
            f"按作业日期实际滞后 {actual_lag_days} 天，请核对并更正检查日期"
        ),
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _end_before_start_violation(label: str, start: datetime, end: datetime) -> dict[str, Any]:
    """Build an end_before_start violation, flagging likely missing-year typos.

    Most real rows where the next date precedes the previous one are one-year
    typos (source DB: 35/35 such rows are within two weeks of the previous date
    and satisfy ``end + 1 year > start``), e.g. 黄埔港 CH2611201795174295473
    stores 2026-06-15 → 2026-06-14 while the co-located thermometer row on the
    same form holds 2027-06-14. Reporting it as a plain reversed range reads
    like the audit miscounted the year, so the suspected correction is carried
    in evidence for a self-serve fix. Only near-adjacent pairs get a suggested
    value; larger reversals keep the plain wording.
    """
    violation: dict[str, Any] = {
        "kind": "end_before_start",
        "label": label,
        "start": str(start),
        "end": str(end),
    }
    gap_days = (_as_date(start) - _as_date(end)).days
    try:
        shifted = end.replace(year=end.year + 1)
    except ValueError:
        shifted = end.replace(year=end.year + 1, day=28)
    if 0 < gap_days <= 60 and shifted > start:
        violation["suspected_year_typo"] = True
        violation["candidate_end"] = _as_date(shifted).isoformat()
    return violation


def check_abnormal_columns(
    order: dict[str, Any],
    table: str,
    tag: str,
    form: dict[str, Any],
    profile: dict[str, Any],
    issues: list[Issue],
) -> None:
    """异常勾选未备注（SUP_ABNORMAL_NO_REMARK）：档案声明异常取值，命中且无备注即问题。"""

    items = []
    for spec in profile.get("abnormal_columns") or []:
        column = str(spec.get("column") or "")
        if column not in form:
            continue
        value = "" if form.get(column) is None else str(form.get(column)).strip()
        abnormal_values = {str(item).strip() for item in spec.get("values") or []}
        if value not in abnormal_values:
            continue
        if column_remark_text(form, spec.get("remark_column")):
            continue
        items.append({"column": column, "label": spec.get("label") or column, "value": value})
    if not items:
        return
    display_name = profile.get("display_name") or tag
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "ruleitemtag": tag,
        "items": items[:20],
    }
    first = items[0]
    add_issue(
        issues,
        ABNORMAL_RULE_ID,
        "异常说明问题",
        "中",
        f"sup_rf_common.{tag}.{first['column']}",
        (
            f"{display_name}：{first['label']} 填“{first['value']}”，未填写异常情况说明，"
            "需补充备注并上传相关照片"
        ),
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _date_violation_text(item: dict[str, Any]) -> str:
    kind = item.get("kind")
    if kind == "end_before_start":
        if item.get("suspected_year_typo"):
            return (
                f"{item['label']}下次日期 {item['end']} 早于上次日期 {item['start']}，"
                f"疑为年份录入笔误（按 1 年周期应为 {item['candidate_end']}），请核对证书原件"
            )
        return f"有效期 {item['end']} 早于起始日期 {item['start']}"
    if kind == "interval_not_standard":
        return (
            f"{item['start']}→{item['end']} 间隔 {item['actual_days']} 天，"
            f"非标准周期 {item['valid_intervals_days']} 天（容差 {item['tolerance_days']} 天）"
        )
    if kind == "expired_before_checkdate":
        return f"有效期 {item['end']} 已早于检查日期 {item['checkdate']}"
    if kind == "date_after_checkdate":
        return f"日期 {item['date']} 晚于检查日期 {item['checkdate']}"
    if kind == "date_before_checkdate":
        return f"日期 {item['date']} 早于检查日期 {item['checkdate']}"
    if kind == "stale_reference_date":
        return (
            f"{item['label']} {item['date']} 距检查日期 {item['checkdate']} 已 {item['age_days']} 天，"
            f"超出 {item['max_age_days']} 天有效期要求"
        )
    return str(item)


# ---------------------------------------------------------------------------
# 周期及时性（SUP_CYCLE_TIMELINESS，表单侧口径）
# ---------------------------------------------------------------------------


def check_cycle_timeliness(
    order: dict[str, Any],
    table: str,
    tag: str,
    form: dict[str, Any],
    profile: dict[str, Any],
    wo_commonfiles: list[dict[str, Any]],
    sup_taskitems: list[dict[str, Any]],
    issues: list[Issue],
) -> None:
    violations = []
    check_date = parse_form_date(form.get("CHECKDATE") or form.get("checkdate"))
    create_time = parse_form_date(order.get("CREATETIME") or order.get("createtime"))
    task_item = _matching_task_item(sup_taskitems, tag, form)
    # 档案级宽限覆盖：周节奏 tag（如 VOCs 流量/BC 周巡检）建单常态晚于计划
    # 6~10 天，全局 5 天试点宽限会产生近 100% 命中（口径性噪音），允许按
    # tag 覆盖 plan_late_grace_days，未配置时回落全局值。
    grace_override = profile.get("plan_late_grace_days")
    if grace_override is None:
        grace_days = _plan_late_grace_days()
    else:
        grace_days = max(0, int(grace_override))
    if task_item is not None:
        # 计划口径（阶段 2.4）：质控计划任务项给出周期计划完成日，表单创建
        # 晚于计划完成日超过宽限天数即填写不及时。
        plan_finish = parse_form_date(task_item.get("PLANFINISHTIME"))
        if plan_finish is not None and create_time is not None:
            late_days = (_as_date(create_time) - _as_date(plan_finish)).days
            if late_days > grace_days:
                violations.append(
                    {
                        "kind": "plan_overdue",
                        "label": "填写不及时（计划口径）",
                        "planfinishtime": str(_as_date(plan_finish)),
                        "create_time": str(create_time),
                        "late_days": late_days,
                        "grace_days": grace_days,
                    }
                )
    else:
        # 回退口径：无质控计划任务项时按检查日期滞后判定。
        max_fill_lag = profile.get("max_fill_lag_days")
        if max_fill_lag is not None and check_date is not None and create_time is not None:
            lag_days = (_as_date(create_time) - _as_date(check_date)).days
            if lag_days > int(max_fill_lag):
                violations.append(
                    {
                        "kind": "fill_lag",
                        "label": "填写滞后",
                        "checkdate": str(check_date),
                        "create_time": str(create_time),
                        "lag_days": lag_days,
                        "max_fill_lag_days": int(max_fill_lag),
                    }
                )
    stale_lag = profile.get("stale_data_max_lag_days")
    if stale_lag is not None and check_date is not None:
        for record in wo_commonfiles:
            if not attachment_matches_tag(record, tag):
                continue
            filename = attachment_filename(record)
            if not filename.lower().endswith(_DATA_FILE_EXTENSIONS):
                continue
            data_date = extract_date_from_filename(filename, default_year=check_date.year)
            if data_date is None:
                continue
            stale_days = (_as_date(check_date) - data_date).days
            if stale_days > int(stale_lag):
                violations.append(
                    {
                        "kind": "stale_data_file",
                        "label": "质控数据文件过期",
                        "filename": filename,
                        "data_date": str(data_date),
                        "checkdate": str(check_date),
                        "stale_days": stale_days,
                        "stale_data_max_lag_days": int(stale_lag),
                    }
                )
    if not violations:
        return
    evidence = {
        "working_order_code": order.get("WORKINGORDERCODE"),
        "ruleitemtag": tag,
        "cycle": profile.get("cycle"),
        "口径": (
            "质控计划口径（sup_mtc_taskitem.planfinishtime）"
            if task_item is not None
            else "质控计划数据源未接入前采用表单侧口径（填写滞后/数据文件过期）"
        ),
        "violations": violations[:20],
    }
    first = violations[0]
    add_issue(
        issues,
        TIMELINESS_RULE_ID,
        "时间合理性",
        "高",
        f"sup_rf_common.{tag}.timeliness",
        f"{profile.get('display_name') or tag}：{_timeliness_violation_text(first)}",
        json.dumps(evidence, ensure_ascii=False, default=str),
    )


def _matching_task_item(
    sup_taskitems: list[dict[str, Any]], tag: str, form: dict[str, Any]
) -> dict[str, Any] | None:
    """匹配同工单+表单类型（+监测项目）的质控计划任务项。"""

    pollutant = str(form.get("POLLUTANTTYPE") or form.get("pollutanttype") or "").strip().lower()
    tag_lower = tag.lower()
    fallback = None
    for item in sup_taskitems:
        if str(item.get("RULEITEMTAG") or item.get("ruleitemtag") or "").strip().lower() != tag_lower:
            continue
        item_pollutant = str(item.get("POLLUTANTTYPE") or item.get("pollutanttype") or "").strip().lower()
        if pollutant and item_pollutant and item_pollutant != pollutant:
            continue
        if item_pollutant == pollutant:
            return item
        fallback = fallback or item
    return fallback


def _plan_late_grace_days() -> int:
    defaults = SUP_FORM_PROFILES.get("defaults") or {}
    timeliness = defaults.get("timeliness") or {}
    try:
        return max(0, int(timeliness.get("plan_late_grace_days", 5)))
    except (TypeError, ValueError):
        return 5


def _timeliness_violation_text(item: dict[str, Any]) -> str:
    if item.get("kind") == "plan_overdue":
        return (
            f"表单创建 {item['create_time']} 晚于质控计划完成日 {item['planfinishtime']} "
            f"{item['late_days']} 天，超出宽限 {item['grace_days']} 天"
        )
    if item.get("kind") == "fill_lag":
        return (
            f"检查日期 {item['checkdate']} 距工单创建 {item['create_time']} 滞后 "
            f"{item['lag_days']} 天，超出周期允许 {item['max_fill_lag_days']} 天"
        )
    return (
        f"质控数据文件“{item['filename']}”日期为 {item['data_date']}，"
        f"距检查日期 {item['checkdate']} 已 {item['stale_days']} 天，疑似未按时上传本周数据"
    )


# ---------------------------------------------------------------------------
# 共用解析与工具
# ---------------------------------------------------------------------------


def attachment_matches_tag(record: dict[str, Any], tag: str) -> bool:
    typecode = str(
        record.get("TYPECODE") or record.get("typecode") or record.get("TypeCode") or ""
    ).strip()
    if typecode:
        return typecode.lower() == tag.lower() or typecode.lower().startswith(f"{tag.lower()}_")
    filename = attachment_filename(record)
    return bool(filename) and tag.lower().replace("sup_rf_", "") in filename.lower()


def attachment_filename(record: dict[str, Any]) -> str:
    for key in ("FILENAME", "filename", "FileName", "file_name"):
        value = record.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def extract_date_from_filename(filename: str, default_year: int | None = None) -> date | None:
    text = str(filename or "")
    for pattern in _FILENAME_DATE_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        parts = match.groupdict()
        year = int(parts["y"]) if parts.get("y") else (default_year or 0)
        if not year:
            continue
        try:
            first = date(year, int(parts["m"]), int(parts["d"]))
        except ValueError:
            continue
        if parts.get("m2") and parts.get("d2"):
            # 区间日期：取覆盖周期的区间末（区间年缺省沿用首日期年份）。
            end_year = int(parts["y2"]) if parts.get("y2") else year
            try:
                second = date(end_year, int(parts["m2"]), int(parts["d2"]))
            except ValueError:
                return first
            return max(first, second)
        return first
    return None


def column_remark_text(form: dict[str, Any], remark_column: Any) -> str:
    """合并指定备注列（可传列名或列名列表）与通用备注字段的非空文本。"""

    parts = []
    columns = remark_column if isinstance(remark_column, (list, tuple)) else [remark_column]
    for column in columns:
        if not column:
            continue
        for key in (str(column), str(column).lower(), str(column).upper()):
            if key in form:
                value = form.get(key)
                if value is not None and str(value).strip():
                    parts.append(str(value).strip())
                break
    for field in _FORM_REMARK_FIELDS:
        value = form.get(field)
        if value is not None and str(value).strip():
            parts.append(str(value).strip())
    return " ".join(dict.fromkeys(parts))


def _range_remark_evidence(form: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    """Return ``remark_candidates`` only when the form actually carries remark columns."""

    candidates = _range_remark_candidates(form, profile)
    return {"remark_candidates": candidates} if candidates else {}


def _range_remark_candidates(form: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    """Collect the remark columns that exist on the form, keeping empty values.

    Empty values are kept on purpose: an existing-but-empty remark column means the
    operator left it blank ("未填写"), which is different from the column not being
    collected at all ("备注信息未取得").
    """

    fields: list[str] = []
    for spec in profile.get("range_columns") or []:
        remark_column = spec.get("remark_column")
        columns = remark_column if isinstance(remark_column, (list, tuple)) else [remark_column]
        fields.extend(str(column) for column in columns if column)
    fields.extend(_FORM_REMARK_FIELDS)
    # 候选集必须与 column_remark_text 的豁免口径一致（spec.remark_column + 通用备注列），
    # 否则会出现"规则判无备注、报告显示已填写"的矛盾。分表里未与该题号绑定的
    # remarkN 不在此列。
    candidates: dict[str, Any] = {}
    for field in dict.fromkeys(fields):
        for key in (field, field.lower(), field.upper()):
            if key in form:
                candidates[key] = form.get(key)
                break
    return candidates


def _form_device_brand(form: dict[str, Any]) -> str:
    """Return the device brand of a sup form row (form value first, uppercase key second)."""

    for key in ("DEVICEBRAND", "devicebrand", "DeviceBrand", "BRAND", "brand"):
        value = form.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def parse_form_number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and math.isnan(value):
            return None
        return float(value)
    text = str(value).strip()
    if text.lower() in SKIP_TOKENS:
        return None
    text = text.replace("％", "%").replace("，", ",").replace(",", "")
    text = text.replace("＋", "+").replace("－", "-")
    match = re.search(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", text)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def parse_duration_seconds(value: Any) -> float | None:
    """把时长文本统一解析为秒（NH3 响应时间 T90 判定用）。

    支持 "5min12s"/"3min35"/"45MIN"/"3分钟"/"89.99s"/"290s" 与裸数（按秒，
    HJ 1393 口径）；带其他物理量单位（ppb/ppm/℃ 等）视为单位误填返回 None，
    避免首数字解析把 45min（2700s）误判成 45。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and math.isnan(value):
            return None
        return float(value)
    text = str(value).strip()
    if text.lower() in SKIP_TOKENS:
        return None
    if re.search(r"ppb|ppm|℃|°c|ug|mg|Mm", text, re.IGNORECASE):
        return None
    match = re.fullmatch(
        r"\s*(?:(-?\d+(?:\.\d+)?)\s*(?:min|mins|minutes|分钟|分种))?"
        r"\s*(-?\d+(?:\.\d+)?)?\s*(?:s|sec|secs|seconds|秒)?\s*",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    minutes, seconds = match.group(1), match.group(2)
    if minutes is None and seconds is None:
        return None
    total = 0.0
    if minutes:
        total += float(minutes) * 60
    if seconds:
        total += float(seconds)
    return total


def parse_form_date(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    text = str(value).strip()
    if not text or text.lower() in SKIP_TOKENS:
        return None
    for pattern in _DATE_PATTERNS:
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    return None


def _as_date(value: datetime | date) -> date:
    return value.date() if isinstance(value, datetime) else value


def _form_value(form: dict[str, Any], column: str) -> Any:
    """Read a form column case-insensitively.

    Component-station rows keep the source casing, which is neither all-upper nor
    all-lower for some columns (``CalibrationDATE``, ``StartTime``). A three-case
    lookup misses those, so compare on casefold.
    """

    if column in form and form[column] not in (None, ""):
        return form[column]
    target = column.casefold()
    for key, value in form.items():
        if str(key).casefold() == target and value not in (None, ""):
            return value
    return None

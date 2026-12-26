"""广东例行工单审核成效指标（一期）确定性口径。

主数据源：``scheduled_task_results.metrics.ops_audit_run_rules``（工具实时声明、
结果层确定性入库，见 ``app/services/ops_audit/result_metrics.py``）。本模块只做
选择与汇总，不重算审核结论、不改写结果记录：

- 仅纳入广东例行工单审核两条线：常规站 ``gd_routine_work_order_audit`` 与
  组分站 ``gd_sup_station_work_order_audit``（工单范围分别对应主网六类与组分网
  两类例行工单）。故障工单审核、视觉专项审核与其他项目/用户任务不纳入。
- 排除失败执行；仅接受 ``metrics.report_ready`` 明确为 true 的执行，在按窗口
  排名前剔除未就绪或缺少该字段的记录，避免未完成的新轮次覆盖旧的就绪整批。
  同窗口其余未就绪/缺字段记录以缺口和排除计数明示，不作为零值或完整结果。
  审核工单数因此是**已出正式报告批次的工单数**（2026-12-27 确认）。
- 同一审核窗口存在整批重跑与局部复查时，只在有效整批中取
  ``completed_at`` 最后的一轮；审核窗口被更晚完成的有效整批完全包含的批次
  （如同一周先按整周、后按月末扩展窗口重跑）已被覆盖，不再入选。
- 审核工单数、疑似异常工单数在累计/按月汇总时按业务键（工单号）去重；
  问题线索数使用归并后的 ``report_issue_count`` 求和，互不包含的重叠窗口
  无法按工单去重问题线索，记缺口明示。
- 重叠窗口或缺少明细导致无法准确去重时，不伪造精确值：在 gaps 中明确标注，
  必要时置为 ``None``。
- 覆盖率 = 已审工单数 / 同范围独立应审工单数（来自 guangdong_mart 工单宽表）。
  分母缺失或为零时不可计算，保留原因，不返回 0%。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime
from typing import Any, Callable, Iterable, Mapping, Sequence

PROJECT_ID = "guangdong"
AUDIT_RULE_TOOL_NAME = "ops_audit_run_rules"
# scheduled_task_results 没有 project_id / owner_user_id 列。助手读取时通过
# conversation_catalog.owner_user_id 核实执行会话归属（真实任务结果会话由
# scheduled_task executor 按 task.owner_user_id 登记），这里只认系统归属。
SYSTEM_OWNER_ID = "system"
STATUS_EMPTY = "empty"
STATUS_SUCCESS = "success"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"

REGULAR_LINE = "regular"
SUP_LINE = "sup"
LINE_NAMES = {REGULAR_LINE: "常规站", SUP_LINE: "组分站"}

# 两条例行审核线的任务身份与完整审核范围（与项目定时任务定义一致）。
ROUTINE_AUDIT_TASKS: dict[str, dict[str, Any]] = {
    "gd_routine_work_order_audit": {
        "line": REGULAR_LINE,
        "line_name": LINE_NAMES[REGULAR_LINE],
        "order_types": (
            "Check", "SECCheck", "SECCheckCnemc", "SECFlightCheck",
            "Inspection", "WorkRectify",
        ),
        "expected_order_type_count": 6,
    },
    "gd_sup_station_work_order_audit": {
        "line": SUP_LINE,
        "line_name": LINE_NAMES[SUP_LINE],
        "order_types": ("SupCheck", "SupSECCheck"),
        "expected_order_type_count": 2,
        "operation_units": (
            "202805贝瑟", "202805博之越", "202805科迪隆", "202805蓝盾",
            "202805力合科技", "202805鹏宇", "202805武汉天虹", "202805祥得",
            "202805壹点", "202805中科光电",
        ),
    },
}
ROUTINE_TASK_IDS = tuple(ROUTINE_AUDIT_TASKS)
ORDER_STATUSES = ("Finish", "Doing", "Wait")


def _task_field(task: Any, name: str) -> Any:
    if isinstance(task, Mapping):
        return task.get(name)
    return getattr(task, name, None)


def _workspace_entry_enabled(task: Any) -> bool:
    entry = _task_field(task, "workspace_entry")
    if isinstance(entry, Mapping):
        return bool(entry.get("enabled"))
    return bool(getattr(entry, "enabled", False))


def validate_task_scope(
    *,
    project_id: str,
    declared_task_ids: Iterable[str],
    tasks: Mapping[str, Any],
) -> list[str]:
    """核实当前部署为广东项目，且两条例行审核任务确为项目公共系统任务。

    真实数据模型里 scheduled_task_results 没有项目/用户归属列；任务身份来自
    projects/guangdong/project.yaml 声明与运行时任务存储（scheduled_tasks/tasks.json）。
    项目种子把这两条任务登记为 owner_user_id=system 且启用 workspace_entry，
    与 scheduled_task_routes._can_view_task 的系统公共任务可见规则一致。
    缺少任务定义、被改成用户任务或未启用公开入口时返回错误，调用方应拒绝取数。
    """
    errors: list[str] = []
    actual_project = str(project_id or "").strip()
    if actual_project != PROJECT_ID:
        errors.append(
            f"当前部署项目为 {actual_project or '未知'}，不是广东项目（{PROJECT_ID}），"
            "拒绝查询广东例行工单审核成效"
        )
    declared = {str(task_id).strip() for task_id in declared_task_ids or ()}
    for task_id, spec in ROUTINE_AUDIT_TASKS.items():
        if task_id not in declared:
            errors.append(
                f"任务 {task_id} 未在 projects/{PROJECT_ID}/project.yaml 的 scheduled_tasks 声明"
            )
        task = tasks.get(task_id) if isinstance(tasks, Mapping) else None
        if task is None:
            errors.append(
                f"未找到任务 {task_id} 的运行时定义，无法核实为广东系统公共任务"
            )
            continue
        defined_task_id = str(_task_field(task, "task_id") or "").strip()
        if defined_task_id and defined_task_id != task_id:
            errors.append(
                f"任务定义 task_id={defined_task_id} 与预期 {task_id} 不一致"
            )
        owner = str(_task_field(task, "owner_user_id") or "").strip()
        created_by = str(_task_field(task, "created_by") or "").strip()
        if owner != SYSTEM_OWNER_ID and created_by != SYSTEM_OWNER_ID:
            errors.append(
                f"{spec['line_name']}审核任务 {task_id} 不是系统任务"
                f"（owner_user_id={owner or '空'}，created_by={created_by or '空'}），拒绝纳入"
            )
        if not _workspace_entry_enabled(task):
            errors.append(
                f"{spec['line_name']}审核任务 {task_id} 未启用工作台公开入口，"
                "按项目公共任务权限不对助手开放"
            )
    return errors


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            try:
                dt = datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
    else:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def _parse_date(value: Any) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def _iso_seconds(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _as_int(value: Any, *, minimum: int = 0) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not value.is_integer():
            return None
        number = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = int(text)
        except ValueError:
            try:
                parsed = float(text)
            except ValueError:
                return None
            if not parsed.is_integer():
                return None
            number = int(parsed)
    else:
        return None
    if number < minimum:
        return None
    return number


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"true", "1", "yes", "y"}:
            return True
        if text in {"false", "0", "no", "n"}:
            return False
    return None


def _extract_rule_metrics(record: Mapping[str, Any]) -> dict[str, Any] | None:
    metrics = record.get("metrics")
    if isinstance(metrics, str):
        import json

        try:
            metrics = json.loads(metrics)
        except (TypeError, ValueError):
            return None
    if not isinstance(metrics, dict):
        return None
    rule_metrics = metrics.get(AUDIT_RULE_TOOL_NAME)
    if isinstance(rule_metrics, str):
        import json

        try:
            rule_metrics = json.loads(rule_metrics)
        except (TypeError, ValueError):
            return None
    return rule_metrics if isinstance(rule_metrics, dict) else None


def _gap(code: str, message: str, **details: Any) -> dict[str, Any]:
    entry = {"code": code, "message": message}
    entry.update({key: value for key, value in details.items() if value not in (None, "")})
    return entry


def select_valid_batches(
    records: Iterable[Mapping[str, Any]],
    *,
    project_id: str = PROJECT_ID,
) -> dict[str, Any]:
    """从结果记录中选择每个审核窗口最后一轮有效整批。

    返回 ``batches``、``superseded``、``candidate_windows``、``gaps``、``excluded``：
    - ``excluded`` 记录按原因排除的条数（非例行任务、执行失败、局部复查、
      未就绪/缺 report_ready、无效指标、非系统会话归属等），供摘要如实交代；
      ``excluded_records`` 逐条记录排除原因与审核窗口，供按日期范围/任务线过滤；
    - ``superseded`` 记录被更晚完成、窗口完全包含它的有效整批覆盖的批次；
    - ``gaps`` 记录影响计算准确性的缺口（缺指标、无效窗口、未就绪/缺字段、
      无有效整批窗口）。

    真实 scheduled_task_results 记录没有 project_id/owner_user_id 列；任务范围由
    task_id 白名单与调用方（tool 层）的项目/系统公共任务核实保证。助手读取路径
    会附带从 conversation_catalog 核实到的 ``session_owner_user_id``，只接受系统归属，缺少归属依据时按缺口排除。
    """
    if str(project_id or "").strip() != PROJECT_ID:
        raise ValueError(f"仅支持广东项目（{PROJECT_ID}）例行工单审核成效")
    excluded: Counter[str] = Counter()
    # 逐条排除记录（原因 + 任务线 + 审核窗口）：汇总层按日期范围/任务线过滤时需要，
    # 只有计数无法判断某条排除是否落在查询范围内。
    excluded_records: list[dict[str, Any]] = []

    def _exclude(reason: str, task_id: str = "", window_start: str | None = None) -> None:
        excluded[reason] += 1
        excluded_records.append({
            "reason": reason, "task_id": task_id, "audit_window_start": window_start,
        })

    gaps: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    candidate_windows: set[tuple[str, str, str]] = set()

    for raw in records:
        if not isinstance(raw, Mapping):
            _exclude("invalid_record")
            continue
        task_id = str(raw.get("task_id") or "").strip()
        spec = ROUTINE_AUDIT_TASKS.get(task_id)
        if spec is None:
            _exclude("non_routine_task", task_id)
            continue
        execution_id = str(raw.get("execution_id") or "").strip()
        if not execution_id:
            _exclude("missing_execution_id", task_id)
            continue
        # 执行失败先于归属判断：失败执行没有会话登记时原因是执行失败，不是归属无法核实。
        status = str(raw.get("status") or "").strip().lower()
        if status != "success":
            _exclude("failed_execution", task_id)
            continue
        session_owner = str(raw.get("session_owner_user_id") or "").strip()
        if not session_owner:
            _exclude("missing_session_owner", task_id)
            gaps.append(_gap(
                "missing_session_owner",
                f"执行 {execution_id} 在 conversation_catalog 中无会话归属记录，"
                "无法核实为广东系统公共任务结果，未计入。",
                execution_id=execution_id, task_id=task_id,
            ))
            continue
        if session_owner != SYSTEM_OWNER_ID:
            _exclude("user_owned_task", task_id)
            continue

        metrics = _extract_rule_metrics(raw)
        if metrics is None:
            _exclude("missing_metrics", task_id)
            gaps.append(_gap(
                "missing_metrics",
                f"执行 {execution_id} 无 metrics.{AUDIT_RULE_TOOL_NAME}，无法计入审核成效。",
                execution_id=execution_id, task_id=task_id,
            ))
            continue

        window_start = _parse_datetime(metrics.get("audit_window_start"))
        window_end = _parse_datetime(metrics.get("audit_window_end"))
        if window_start is None or window_end is None or window_end <= window_start:
            _exclude("invalid_audit_window", task_id)
            gaps.append(_gap(
                "invalid_audit_window",
                f"执行 {execution_id} 的审核窗口缺失或非法，无法确定批次。",
                execution_id=execution_id, task_id=task_id,
            ))
            continue
        start_iso, end_iso = _iso_seconds(window_start), _iso_seconds(window_end)
        window_key = (task_id, start_iso, end_iso)
        candidate_windows.add(window_key)

        # report_ready 必须以明确布尔 true 判定，且必须在按窗口排名前排除：
        # 未就绪/缺字段/非布尔值的新轮次不能覆盖同窗口旧的就绪整批。
        report_ready_value = metrics.get("report_ready")
        if not isinstance(report_ready_value, bool):
            _exclude("missing_report_ready", task_id, start_iso)
            gaps.append(_gap(
                "missing_report_ready",
                f"执行 {execution_id} 的 metrics.report_ready 缺失、为空或不是布尔值，"
                "无法确认报告就绪状态，不计入有效整批。",
                execution_id=execution_id, task_id=task_id,
                audit_window_start=start_iso, audit_window_end=end_iso,
            ))
            continue
        if report_ready_value is not True:
            _exclude("report_not_ready", task_id, start_iso)
            gaps.append(_gap(
                "report_not_ready",
                f"执行 {execution_id} 的 report_ready=false（报告未就绪），"
                "不计入有效整批，也不覆盖同窗口已就绪整批。",
                execution_id=execution_id, task_id=task_id,
                audit_window_start=start_iso, audit_window_end=end_iso,
                report_ready=False,
            ))
            continue

        order_count = _as_int(metrics.get("order_count"))
        affected_order_count = _as_int(metrics.get("affected_order_count"))
        report_issue_count = _as_int(metrics.get("report_issue_count"))
        order_type_count = _as_int(metrics.get("order_type_count"))
        has_code_filter = _as_bool(metrics.get("has_order_code_filter"))
        if (
            order_count is None or affected_order_count is None
            or report_issue_count is None or order_type_count is None
            or affected_order_count > order_count
        ):
            _exclude("invalid_metrics", task_id, start_iso)
            gaps.append(_gap(
                "invalid_metrics",
                f"执行 {execution_id} 的审核指标缺失、非法或自相矛盾"
                f"（审核工单数 {order_count}，问题工单数 {affected_order_count}），无法计入审核成效。",
                execution_id=execution_id, task_id=task_id,
                audit_window_start=start_iso, audit_window_end=end_iso,
            ))
            continue
        if has_code_filter is None:
            has_code_filter = False

        if has_code_filter:
            _exclude("partial_order_code_filter", task_id, start_iso)
            continue
        expected_types = int(spec["expected_order_type_count"])
        if order_type_count < expected_types:
            _exclude("partial_order_type_subset", task_id, start_iso)
            continue

        completed_at = _parse_datetime(raw.get("completed_at"))
        started_at = _parse_datetime(raw.get("started_at"))
        coverage_status = str(metrics.get("coverage_status") or "").strip() or None
        candidates.append({
            "execution_id": execution_id,
            "task_id": task_id,
            "line": spec["line"],
            "line_name": spec["line_name"],
            "audit_window_start": start_iso,
            "audit_window_end": end_iso,
            "order_type_count": order_type_count,
            "has_order_code_filter": has_code_filter,
            "order_count": order_count,
            "affected_order_count": affected_order_count,
            "report_issue_count": report_issue_count,
            "report_ready": True,
            "coverage_status": coverage_status,
            "completed_at": _iso_seconds(completed_at) if completed_at else None,
            "completed_at_dt": completed_at,
            "started_at_dt": started_at,
        })

    def _rank(batch: Mapping[str, Any]) -> tuple[datetime, str]:
        return (batch["completed_at_dt"] or datetime.min, batch["execution_id"])

    # 同一审核窗口（同任务线 + 起止）只保留 completed_at 最后的一轮（并列取 execution_id 最大）
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for batch in candidates:
        grouped[
            (batch["task_id"], batch["audit_window_start"], batch["audit_window_end"])
        ].append(batch)
    selected: list[dict[str, Any]] = []
    for (task_id, start_iso, _), group in grouped.items():
        group.sort(key=_rank)
        selected.append(group[-1])
        for _ in group[:-1]:
            _exclude("superseded_rounds", task_id, start_iso)
    selected.sort(
        key=lambda b: (
            b["line"], b["audit_window_start"], b["audit_window_end"], b["task_id"],
        )
    )
    # 有过有效整批的窗口（含下面被覆盖的批次），用于区分"只有局部复查/失败"的窗口。
    valid_windows = {
        (b["task_id"], b["audit_window_start"], b["audit_window_end"])
        for b in selected
    }

    # 同任务线内，审核窗口被更晚完成的有效整批完全包含的批次已被其覆盖
    # （如同一周先按整周、后按月末扩展窗口重跑），不再计入，避免问题线索重复累计。
    superseded_by: dict[str, str] = {}
    for earlier in selected:
        for later in selected:
            if later is earlier or later["task_id"] != earlier["task_id"]:
                continue
            if (
                later["audit_window_start"] <= earlier["audit_window_start"]
                and earlier["audit_window_end"] <= later["audit_window_end"]
                and _rank(later) > _rank(earlier)
            ):
                superseded_by[earlier["execution_id"]] = later["execution_id"]
                break
    superseded: list[dict[str, Any]] = []
    for batch in selected:
        later_id = superseded_by.get(batch["execution_id"])
        if later_id is None:
            continue
        _exclude("superseded_by_later_overlap", batch["task_id"], batch["audit_window_start"])
        superseded.append({
            "execution_id": batch["execution_id"],
            "task_id": batch["task_id"],
            "line_name": batch["line_name"],
            "audit_window_start": batch["audit_window_start"],
            "audit_window_end": batch["audit_window_end"],
            "order_count": batch["order_count"],
            "report_issue_count": batch["report_issue_count"],
            "superseded_by_execution_id": later_id,
        })
    if superseded_by:
        selected = [b for b in selected if b["execution_id"] not in superseded_by]
    for batch in selected:
        batch.pop("completed_at_dt", None)
        batch.pop("started_at_dt", None)

    for task_id, start_iso, end_iso in sorted(candidate_windows - valid_windows):
        spec = ROUTINE_AUDIT_TASKS[task_id]
        gaps.append(_gap(
            "no_valid_full_batch",
            f"{spec['line_name']}审核窗口 {start_iso}~{end_iso} 只有局部复查、"
            "失败或无效执行，缺少可计入的完整整批。",
            task_id=task_id, audit_window_start=start_iso, audit_window_end=end_iso,
        ))

    return {
        "batches": selected,
        "superseded": superseded,
        "candidate_windows": sorted(candidate_windows),
        "gaps": gaps,
        "excluded": dict(excluded),
        "excluded_records": excluded_records,
    }


def filter_batches(
    batches: Sequence[Mapping[str, Any]],
    *,
    start_date: str | date | None = None,
    end_date: str | date | None = None,
    audit_line: str | None = None,
) -> list[dict[str, Any]]:
    """按审核窗口起始日期范围与任务线过滤；日期边界含首尾。"""
    start = _parse_date(start_date) if start_date else None
    end = _parse_date(end_date) if end_date else None
    if start_date and start is None:
        raise ValueError("start_date 须为 YYYY-MM-DD")
    if end_date and end is None:
        raise ValueError("end_date 须为 YYYY-MM-DD")
    if start and end and start > end:
        raise ValueError("start_date 不能晚于 end_date")
    line_filter = (audit_line or "").strip().lower()
    if line_filter in {"", "all", "全部"}:
        line_filter = ""
    elif line_filter not in {REGULAR_LINE, SUP_LINE, "常规站", "组分站"}:
        raise ValueError("audit_line 只支持 all/regular/sup（或 常规站/组分站）")
    if line_filter in {"常规站"}:
        line_filter = REGULAR_LINE
    elif line_filter in {"组分站"}:
        line_filter = SUP_LINE

    result: list[dict[str, Any]] = []
    for batch in batches:
        if line_filter and batch.get("line") != line_filter:
            continue
        batch_date = _parse_date(batch.get("audit_window_start"))
        if start and (batch_date is None or batch_date < start):
            continue
        if end and (batch_date is None or batch_date > end):
            continue
        result.append(dict(batch))
    return result


def merged_due_intervals(
    batches: Sequence[Mapping[str, Any]],
) -> list[tuple[str, str, str]]:
    """按任务线合并重叠审核窗口，得到独立应审分母的查询区间（去重）。"""
    by_line: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    for batch in batches:
        start = _parse_datetime(batch.get("audit_window_start"))
        end = _parse_datetime(batch.get("audit_window_end"))
        if start is not None and end is not None and end > start:
            by_line[str(batch.get("line"))].append((start, end))
    intervals: list[tuple[str, str, str]] = []
    for line in sorted(by_line):
        spans = sorted(by_line[line])
        merged: list[list[datetime]] = []
        for start, end in spans:
            if merged and start < merged[-1][1]:
                if end > merged[-1][1]:
                    merged[-1][1] = end
            else:
                merged.append([start, end])
        for start, end in merged:
            intervals.append((line, _iso_seconds(start), _iso_seconds(end)))
    return intervals


def required_due_intervals(
    batches: Sequence[Mapping[str, Any]],
    granularity: str = "cumulative",
) -> list[tuple[str, str, str]]:
    """汇总所需全部独立应审查询区间：累计合并区间 + 按月分组合并区间。"""
    intervals: set[tuple[str, str, str]] = set(merged_due_intervals(batches))
    if (granularity or "").strip().lower() == "monthly":
        by_month: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for batch in batches:
            month = str(batch.get("audit_window_start") or "")[:7] or "unknown"
            by_month[month].append(batch)
        for group in by_month.values():
            intervals.update(merged_due_intervals(group))
    return sorted(intervals)


def detect_overlap_pairs(
    batches: Sequence[Mapping[str, Any]],
) -> list[tuple[str, str, str]]:
    """返回同任务线内重叠的窗口对（execution_id_a, execution_id_b, 说明）。"""
    by_line: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for batch in batches:
        by_line[str(batch.get("line"))].append(batch)
    pairs: list[tuple[str, str, str]] = []
    for line, rows in sorted(by_line.items()):
        ordered = sorted(
            rows,
            key=lambda b: (b.get("audit_window_start") or "", b.get("execution_id") or ""),
        )
        for i, left in enumerate(ordered):
            left_start = _parse_datetime(left.get("audit_window_start"))
            left_end = _parse_datetime(left.get("audit_window_end"))
            if left_start is None or left_end is None:
                continue
            for right in ordered[i + 1:]:
                right_start = _parse_datetime(right.get("audit_window_start"))
                right_end = _parse_datetime(right.get("audit_window_end"))
                if right_start is None or right_end is None:
                    continue
                if right_start >= left_end:
                    break
                if right_end > left_start:
                    pairs.append((
                        str(left.get("execution_id")),
                        str(right.get("execution_id")),
                        f"{LINE_NAMES.get(line, line)}审核窗口重叠："
                        f"{left.get('execution_id')} "
                        f"({left.get('audit_window_start')}~{left.get('audit_window_end')}) 与 "
                        f"{right.get('execution_id')} "
                        f"({right.get('audit_window_start')}~{right.get('audit_window_end')})",
                    ))
    return pairs


def normalize_detail(detail: Any) -> dict[str, Any] | None:
    """校验并归一化单次执行明细产物：工单业务键 + 问题工单业务键。"""
    if not isinstance(detail, Mapping):
        return None
    orders = detail.get("order_codes")
    affected = detail.get("affected_order_codes")
    if not isinstance(orders, (list, tuple, set)) or not isinstance(
        affected, (list, tuple, set)
    ):
        return None
    order_codes = {str(code).strip() for code in orders if str(code).strip()}
    affected_codes = {
        str(code).strip() for code in affected if str(code).strip()
    }
    return {
        "order_codes": order_codes,
        "affected_order_codes": affected_codes,
    }


def _detail_gaps(
    batch: Mapping[str, Any],
    detail: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    if detail is None:
        return [_gap(
            "detail_missing",
            f"执行 {batch.get('execution_id')} 缺少工单/问题工单业务键明细，"
            "无法按业务键核对去重。",
            execution_id=batch.get("execution_id"), task_id=batch.get("task_id"),
            audit_window_start=batch.get("audit_window_start"),
            audit_window_end=batch.get("audit_window_end"),
        )]
    gaps: list[dict[str, Any]] = []
    if len(detail["order_codes"]) != batch.get("order_count"):
        gaps.append(_gap(
            "detail_count_mismatch",
            f"执行 {batch.get('execution_id')} 明细工单数 "
            f"{len(detail['order_codes'])} 与 metrics.order_count {batch.get('order_count')} 不一致。",
            execution_id=batch.get("execution_id"), field="order_codes",
        ))
    if len(detail["affected_order_codes"]) != batch.get("affected_order_count"):
        gaps.append(_gap(
            "detail_count_mismatch",
            f"执行 {batch.get('execution_id')} 明细问题工单数 "
            f"{len(detail['affected_order_codes'])} 与 metrics.affected_order_count "
            f"{batch.get('affected_order_count')} 不一致。",
            execution_id=batch.get("execution_id"), field="affected_order_codes",
        ))
    return gaps


def _group_metrics(
    batches: Sequence[Mapping[str, Any]],
    details: Mapping[str, Mapping[str, Any] | None],
) -> dict[str, Any]:
    """计算一组批次的去重/汇总指标，并返回该组的缺口。"""
    gaps: list[dict[str, Any]] = []
    detail_map: dict[str, Mapping[str, Any] | None] = {}
    missing_detail_execs: list[str] = []
    # 明细缺失、或明细数量与指标不一致时，该批次的业务键集合不能用于去重。
    unreliable: set[str] = set()
    for batch in batches:
        execution_id = str(batch["execution_id"])
        detail = normalize_detail(details.get(execution_id))
        detail_map[execution_id] = detail
        batch_gaps = _detail_gaps(batch, detail)
        gaps.extend(batch_gaps)
        if detail is None:
            missing_detail_execs.append(execution_id)
            unreliable.add(execution_id)
        elif any(gap["code"] == "detail_count_mismatch" for gap in batch_gaps):
            unreliable.add(execution_id)

    overlap_pairs = detect_overlap_pairs(batches)
    overlap_ids = {pair[0] for pair in overlap_pairs} | {pair[1] for pair in overlap_pairs}
    all_details_ok = not unreliable

    if all_details_ok:
        audited_codes: set[str] = set()
        abnormal_codes: set[str] = set()
        for detail in detail_map.values():
            audited_codes.update(detail["order_codes"])
            abnormal_codes.update(detail["affected_order_codes"])
        audited_count: int | None = len(audited_codes)
        abnormal_count: int | None = len(abnormal_codes)
        dedup_basis = "business_key"
    elif not overlap_pairs:
        # 窗口互不重叠：同一任务线按创建时间分区、两条线按工单类型分区，
        # 指标计数本身已等价于按业务键去重；明细缺失仍作为缺口披露。
        audited_count = sum(int(b["order_count"]) for b in batches)
        abnormal_count = sum(int(b["affected_order_count"]) for b in batches)
        dedup_basis = "metrics_disjoint_windows"
    else:
        overlapping_unreliable = any(
            left in unreliable or right in unreliable
            for left, right, _ in overlap_pairs
        )
        if overlapping_unreliable:
            audited_count = None
            abnormal_count = None
            dedup_basis = "unavailable_overlap_without_detail"
            for left, right, message in overlap_pairs:
                if left in unreliable or right in unreliable:
                    gaps.append(_gap(
                        "overlap_without_detail", message,
                        execution_ids=[left, right],
                    ))
        else:
            # 明细不可用的批次不在任何重叠对中：可用批次按业务键并集，其余批次计数直接相加。
            audited_codes = set()
            abnormal_codes = set()
            audited_count = 0
            abnormal_count = 0
            for batch in batches:
                execution_id = str(batch["execution_id"])
                if execution_id in unreliable:
                    audited_count += int(batch["order_count"])
                    abnormal_count += int(batch["affected_order_count"])
                else:
                    detail = detail_map[execution_id]
                    audited_codes.update(detail["order_codes"])
                    abnormal_codes.update(detail["affected_order_codes"])
            audited_count += len(audited_codes)
            abnormal_count += len(abnormal_codes)
            dedup_basis = "business_key"

    report_issue_count = sum(int(b["report_issue_count"]) for b in batches)
    # 被更晚整批完全包含的批次已在选批时剔除；这里的重叠只剩互不包含的窗口。
    # 明细可靠的重叠对工单数已按业务键去重，问题线索却只能按批次相加，必须明示；
    # 明细不可靠的重叠对已由 overlap_without_detail 说明。
    issues_by_exec = {
        str(b["execution_id"]): int(b["report_issue_count"]) for b in batches
    }
    for left, right, message in overlap_pairs:
        if left in unreliable or right in unreliable:
            continue
        if issues_by_exec.get(left) and issues_by_exec.get(right):
            gaps.append(_gap(
                "overlap_issue_sum",
                f"{message}；两批的问题线索数按批次相加，重叠区间内工单的问题可能被重复计入"
                "（工单数已按业务键去重）。",
                execution_ids=[left, right],
            ))
    for batch in batches:
        coverage_status = str(batch.get("coverage_status") or "").strip().lower()
        if coverage_status and coverage_status != "complete":
            gaps.append(_gap(
                "coverage_incomplete",
                f"执行 {batch['execution_id']} 取数覆盖状态为 "
                f"{batch.get('coverage_status')!r}，相关批次数字可能偏低。",
                execution_id=batch["execution_id"],
                coverage_status=batch.get("coverage_status"),
            ))

    return {
        "batch_count": len(batches),
        "audited_order_count": audited_count,
        "suspected_abnormal_order_count": abnormal_count,
        "identified_issue_count": report_issue_count,
        "dedup_basis": dedup_basis,
        "missing_detail_execution_ids": sorted(missing_detail_execs),
        "overlap_pairs": [
            {"left": left, "right": right, "message": message}
            for left, right, message in overlap_pairs
        ],
        "gaps": gaps,
        "_detail_map": detail_map,
        "_overlap_pair_tuple": overlap_pairs,
        "_overlap_ids": overlap_ids,
    }


def _coverage_for_group(
    batches: Sequence[Mapping[str, Any]],
    *,
    audited_order_count: int | None,
    due_totals: Mapping[tuple[str, str, str], Mapping[str, Any]] | None,
) -> dict[str, Any]:
    intervals = merged_due_intervals(batches)
    denominator: int | None = 0
    missing_reasons: list[str] = []
    if not intervals:
        denominator = None
        missing_reasons.append("无可查询的独立应审窗口")
    else:
        for interval in intervals:
            entry = (due_totals or {}).get(interval)
            if not isinstance(entry, Mapping):
                denominator = None
                missing_reasons.append(f"未获取 {interval[0]} {interval[1]}~{interval[2]} 应审总量")
                continue
            count = entry.get("count")
            reason = str(entry.get("reason") or "").strip()
            if count is None:
                denominator = None
                missing_reasons.append(
                    reason or f"{interval[0]} {interval[1]}~{interval[2]} 应审总量缺失"
                )
                continue
            count_int = _as_int(count)
            if count_int is None:
                denominator = None
                missing_reasons.append("应审总量返回值非法")
                continue
            if denominator is not None:
                denominator += count_int

    if denominator is None:
        return {
            "numerator": audited_order_count,
            "denominator": None,
            "rate_percent": None,
            "evaluable": False,
            "reason": "；".join(dict.fromkeys(missing_reasons)) or "独立应审总量缺失",
        }
    if denominator == 0:
        return {
            "numerator": audited_order_count,
            "denominator": 0,
            "rate_percent": None,
            "evaluable": False,
            "reason": "同范围独立应审总量为 0，覆盖率不可计算",
        }
    if audited_order_count is None:
        return {
            "numerator": None,
            "denominator": denominator,
            "rate_percent": None,
            "evaluable": False,
            "reason": "已审工单数无法准确计算，覆盖率不可计算",
        }
    return {
        "numerator": audited_order_count,
        "denominator": denominator,
        "rate_percent": round(audited_order_count / denominator * 100.0, 2),
        "evaluable": True,
        "reason": None,
    }


def _row_for_group(
    batches: Sequence[Mapping[str, Any]],
    details: Mapping[str, Mapping[str, Any] | None],
    due_totals: Mapping[tuple[str, str, str], Mapping[str, Any]] | None,
    *,
    period: str,
    month: str | None = None,
) -> dict[str, Any]:
    metrics = _group_metrics(batches, details)
    coverage = _coverage_for_group(
        batches,
        audited_order_count=metrics["audited_order_count"],
        due_totals=due_totals,
    )
    gaps = list(metrics["gaps"])
    if coverage["denominator"] is None:
        gaps.append(_gap(
            "coverage_denominator_missing",
            f"同范围独立应审总量缺失，覆盖率不可计算：{coverage['reason']}",
        ))
    elif coverage["denominator"] == 0:
        if metrics["audited_order_count"] not in (None, 0):
            gaps.append(_gap(
                "coverage_denominator_zero",
                "独立应审总量为 0 而已审工单数大于 0，覆盖率不可计算且分母可疑。",
            ))
    elif metrics["audited_order_count"] is None:
        gaps.append(_gap(
            "coverage_numerator_unavailable",
            "已审工单数无法准确计算，覆盖率不可计算。",
        ))
    elif coverage["rate_percent"] is not None and coverage["rate_percent"] > 100:
        # 分母按当前工单宽表与站点运维单位重新解析；站点改隶或台账变动会让分母窄于审核时的范围。
        gaps.append(_gap(
            "coverage_over_100",
            f"覆盖率 {coverage['rate_percent']}% 超过 100%（已审 {coverage['numerator']} 多于"
            f"同范围独立应审 {coverage['denominator']}），分母范围与审核时不一致，覆盖率不可直接引用。",
        ))
    row = {
        "period": period,
        "month": month,
        "audit_line": "all",
        "batch_count": metrics["batch_count"],
        "audited_order_count": metrics["audited_order_count"],
        "suspected_abnormal_order_count": metrics["suspected_abnormal_order_count"],
        "identified_issue_count": metrics["identified_issue_count"],
        "coverage": coverage,
        "dedup_basis": metrics["dedup_basis"],
        "missing_detail_execution_ids": metrics["missing_detail_execution_ids"],
        "overlap_pairs": metrics["overlap_pairs"],
        "gaps": gaps,
    }
    return row


def _record_in_scope(
    record: Mapping[str, Any],
    *,
    start: date | None,
    end: date | None,
    line_filter: str,
) -> bool:
    """缺口、排除记录、被覆盖批次是否落在查询的任务线与审核窗口日期范围内。"""
    task_id = str(record.get("task_id") or "")
    if line_filter and task_id in ROUTINE_AUDIT_TASKS:
        if ROUTINE_AUDIT_TASKS[task_id]["line"] != line_filter:
            return False
    window_start = _parse_date(record.get("audit_window_start"))
    if window_start is None:
        # 执行失败、缺指标等记录没有审核窗口，给了日期范围时无法确认是否落在范围内。
        return not (start or end)
    if start and window_start < start:
        return False
    if end and window_start > end:
        return False
    return True


def summarize_effectiveness(
    selection: Mapping[str, Any],
    *,
    details: Mapping[str, Mapping[str, Any] | None] | None = None,
    due_totals: Mapping[tuple[str, str, str], Mapping[str, Any]] | None = None,
    start_date: str | date | None = None,
    end_date: str | date | None = None,
    granularity: str = "cumulative",
    audit_line: str | None = None,
) -> dict[str, Any]:
    """生成累计或按月汇总（纯函数，输入记录选择结果与明细/分母）。"""
    gran = (granularity or "cumulative").strip().lower()
    if gran not in {"cumulative", "monthly"}:
        raise ValueError("granularity 只支持 cumulative 或 monthly")
    selected = filter_batches(
        selection.get("batches") or [],
        start_date=start_date,
        end_date=end_date,
        audit_line=audit_line,
    )
    start_bound = _parse_date(start_date) if start_date else None
    end_bound = _parse_date(end_date) if end_date else None
    line_filter = str(audit_line or "").strip().lower()
    if line_filter in {"", "all", "全部"}:
        line_filter = ""
    elif line_filter == "常规站":
        line_filter = REGULAR_LINE
    elif line_filter == "组分站":
        line_filter = SUP_LINE
    details = details or {}

    def _in_scope(record: Mapping[str, Any]) -> bool:
        return _record_in_scope(
            record, start=start_bound, end=end_bound, line_filter=line_filter,
        )

    gaps: list[dict[str, Any]] = [
        dict(gap) for gap in (selection.get("gaps") or []) if _in_scope(gap)
    ]
    superseded = [
        dict(item) for item in (selection.get("superseded") or []) if _in_scope(item)
    ]
    # 排除计数同样只统计查询范围内的记录，避免其他日期/任务线的排除条数混进本次说明。
    excluded_records = selection.get("excluded_records")
    if excluded_records:
        excluded = dict(Counter(
            str(record.get("reason") or "") for record in excluded_records if _in_scope(record)
        ))
    else:
        excluded = dict(selection.get("excluded") or {})
    scope = {
        "project_id": PROJECT_ID,
        "routine_tasks": list(ROUTINE_TASK_IDS),
        "start_date": str(start_date) if start_date else None,
        "end_date": str(end_date) if end_date else None,
        "granularity": gran,
        "audit_line": (audit_line or "all"),
        "date_basis": "audit_window_start",
    }
    batches_public = [
        {
            key: batch.get(key)
            for key in (
                "execution_id", "task_id", "line", "line_name",
                "audit_window_start", "audit_window_end", "order_count",
                "affected_order_count", "report_issue_count", "report_ready",
                "coverage_status", "completed_at", "order_type_count",
            )
        }
        for batch in selected
    ]
    if not selected:
        return {
            "rows": [],
            "totals": None,
            "gaps": gaps,
            "excluded": excluded,
            "superseded": superseded,
            "batches": batches_public,
            "scope": scope,
            "selected_batch_count": 0,
        }

    if gran == "cumulative":
        total_row = _row_for_group(
            selected, details, due_totals, period="累计", month=None,
        )
        gaps.extend(total_row["gaps"])
        return {
            "rows": [total_row],
            "totals": total_row,
            "gaps": gaps,
            "excluded": excluded,
            "superseded": superseded,
            "batches": batches_public,
            "scope": scope,
            "selected_batch_count": len(selected),
        }

    by_month: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for batch in selected:
        month = str(batch.get("audit_window_start") or "")[:7] or "unknown"
        by_month[month].append(batch)
    rows: list[dict[str, Any]] = []
    for month in sorted(by_month):
        row = _row_for_group(
            by_month[month], details, due_totals, period=month, month=month,
        )
        rows.append(row)
    totals = _row_for_group(
        selected, details, due_totals, period="累计", month=None,
    )
    # 总缺口取总行 + 分月行并集（按 原因/执行/说明 去重），任一侧的缺口都不能被另一侧掩盖
    seen_gap_keys: set[tuple[Any, Any, Any]] = set()
    for gap in [*totals["gaps"], *(g for row in rows for g in row["gaps"])]:
        key = (gap.get("code"), gap.get("execution_id"), gap.get("message"))
        if key not in seen_gap_keys:
            seen_gap_keys.add(key)
            gaps.append(dict(gap))
    return {
        "rows": rows,
        "totals": totals,
        "gaps": gaps,
        "excluded": excluded,
        "superseded": superseded,
        "batches": batches_public,
        "scope": scope,
        "selected_batch_count": len(selected),
    }


def _count_text(value: Any) -> str:
    return str(value) if value is not None else "无法准确计算"


def build_summary_payload(
    summary: Mapping[str, Any],
    *,
    tool_name: str,
) -> dict[str, Any]:
    """把汇总结果映射为查询类工具五核心字段（含零行/零值/部分/失败区分）。"""
    rows = list(summary.get("rows") or [])
    gaps = list(summary.get("gaps") or [])
    excluded = dict(summary.get("excluded") or {})
    superseded = list(summary.get("superseded") or [])
    scope = dict(summary.get("scope") or {})
    selected_count = int(summary.get("selected_batch_count") or 0)
    totals = summary.get("totals")
    if not rows or selected_count == 0 or totals is None:
        excluded_parts = []
        labels = {
            "failed_execution": "失败执行",
            "partial_order_code_filter": "指定单号局部复查",
            "partial_order_type_subset": "工单类型子集局部复查",
            "non_routine_task": "非例行任务",
            "user_owned_task": "非系统归属任务记录",
            "missing_session_owner": "会话归属无法核实",
            "superseded_rounds": "同窗口被后轮覆盖",
            "superseded_by_later_overlap": "被更晚的覆盖整批取代",
            "missing_metrics": "缺 metrics",
            "invalid_metrics": "指标非法",
            "invalid_audit_window": "审核窗口非法",
            "report_not_ready": "report_ready=false 未就绪",
            "missing_report_ready": "缺 report_ready",
        }
        for key, label in labels.items():
            if excluded.get(key):
                excluded_parts.append(f"{label} {excluded[key]} 条")
        detail = f"（已排除：{'，'.join(excluded_parts)}）" if excluded_parts else ""
        incomplete_note = ""
        if excluded.get("report_not_ready") or excluded.get("missing_report_ready"):
            incomplete_note = (
                "报告未就绪或缺少 report_ready 的执行未计入有效整批，"
                "不能视为审核 0 单或已完整覆盖。"
            )
        return {
            "status": STATUS_EMPTY,
            "success": True,
            "data": [],
            "metadata": {
                "tool_name": tool_name,
                "row_count": 0,
                "selected_batch_count": 0,
                "scope": scope,
                "excluded": excluded,
                "superseded": superseded,
                "gaps": gaps,
            },
            "summary": (
                f"已按{scope.get('granularity')}口径查询广东例行工单审核成效"
                f"（日期范围：{scope.get('start_date') or '不限'}~{scope.get('end_date') or '不限'}，"
                f"任务线：{scope.get('audit_line') or 'all'}），"
                f"匹配 0 个有效审核整批{detail}。"
                + incomplete_note
                + (f"存在 {len(gaps)} 项缺口。" if gaps else "")
            ),
        }
    status = STATUS_PARTIAL if gaps else STATUS_SUCCESS
    totals_row = dict(totals)
    audited_total = totals_row.get("audited_order_count")
    abnormal_total = totals_row.get("suspected_abnormal_order_count")
    issue_total = totals_row.get("identified_issue_count")
    coverage = totals_row.get("coverage") or {}
    coverage_text = (
        f"覆盖率 {coverage.get('rate_percent')}%"
        f"（已审 {coverage.get('numerator')}/应审 {coverage.get('denominator')}）"
        if coverage.get("evaluable")
        else f"覆盖率不可计算（{coverage.get('reason') or '原因未知'}）"
    )
    gap_text = (
        f"；存在 {len(gaps)} 项缺口：" + "；".join(
            dict.fromkeys(
                str(g.get("message") or g.get("code")).rstrip("。") for g in gaps[:5]
            )
        )
        + ("等" if len(gaps) > 5 else "")
        if gaps else ""
    )
    superseded_text = (
        f"；{len(superseded)} 个整批已被更晚完成、审核窗口完全包含它的整批覆盖，未重复计入"
        if superseded else ""
    )
    summary_text = (
        f"已按{scope.get('granularity')}口径汇总广东例行工单审核成效"
        f"（审核窗口起始日期 {scope.get('start_date') or '不限'}~{scope.get('end_date') or '不限'}，"
        f"任务线：{scope.get('audit_line') or 'all'}）："
        f"{selected_count} 个有效整批（已出正式报告的批次），审核工单 {_count_text(audited_total)} 条，"
        f"疑似异常工单 {_count_text(abnormal_total)} 条，识别问题线索 {issue_total} 条；"
        f"{coverage_text}{gap_text}{superseded_text}"
    ) + "。"
    if status == STATUS_SUCCESS and not any(
        value for value in (audited_total, abnormal_total, issue_total)
    ):
        summary_text = "已匹配有效审核整批且统计值均为 0；" + summary_text
    return {
        "status": status,
        "success": True,
        "data": [dict(row) for row in rows],
        "metadata": {
            "tool_name": tool_name,
            "row_count": len(rows),
            "selected_batch_count": selected_count,
            "scope": scope,
            "excluded": excluded,
            "superseded": superseded,
            "gaps": gaps,
            "totals": totals_row,
            "batches": list(summary.get("batches") or []),
        },
        "summary": summary_text,
    }


def build_due_sql(task_id: str) -> tuple[str, list[Any]]:
    """返回独立应审分母查询 SQL 与时间之后的参数（供工具/测试核对同范围口径）。

    SQL 占位符顺序：窗口起、窗口止、工单状态、工单类型（组分站再加运维单位）。
    """
    spec = ROUTINE_AUDIT_TASKS.get(task_id)
    if spec is None:
        raise ValueError(f"unknown routine audit task: {task_id}")
    order_types = list(spec["order_types"])
    placeholders = ", ".join(["%s"] * len(order_types))
    status_placeholders = ", ".join(["%s"] * len(ORDER_STATUSES))
    params: list[Any] = [*ORDER_STATUSES, *order_types]
    if spec["line"] == SUP_LINE:
        units = list(spec["operation_units"])
        unit_placeholders = ", ".join(["%s"] * len(units))
        params.extend(units)
        sql = (
            "SELECT count(DISTINCT w.working_order_code) AS due_count "
            "FROM guangdong_mart.mart_work_order_analysis w "
            "JOIN guangdong_mart.dim_station d "
            "  ON d.station_id = w.station_id::text "
            "WHERE w.create_time >= %s AND w.create_time < %s "
            f"AND w.order_status IN ({status_placeholders}) "
            f"AND w.order_type IN ({placeholders}) "
            f"AND d.operation_unit_name IN ({unit_placeholders})"
        )
        return sql, params
    sql = (
        "SELECT count(DISTINCT w.working_order_code) AS due_count "
        "FROM guangdong_mart.mart_work_order_analysis w "
        "WHERE w.create_time >= %s AND w.create_time < %s "
        f"AND w.order_status IN ({status_placeholders}) "
        f"AND w.order_type IN ({placeholders})"
    )
    return sql, params


def due_count_for_interval(
    conn: Any,
    line: str,
    window_start: str,
    window_end: str,
) -> int:
    """在给定连接上按任务线与窗口统计独立应审工单数。"""
    task_id = next(
        (tid for tid, spec in ROUTINE_AUDIT_TASKS.items() if spec["line"] == line),
        None,
    )
    if task_id is None:
        raise ValueError(f"unknown routine audit line: {line}")
    sql, params = build_due_sql(task_id)
    ordered_params: list[Any] = [window_start, window_end, *params]
    with conn.cursor() as cursor:
        cursor.execute(sql, ordered_params)
        row = cursor.fetchone()
    if row is None:
        return 0
    value = row[0] if isinstance(row, (tuple, list)) else row
    return int(value or 0)

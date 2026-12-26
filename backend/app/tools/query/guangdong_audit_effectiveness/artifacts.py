"""读取审核执行产物的业务键明细（工单号 + 问题工单号）。

明细只用于按业务键去重与核对，不用于重算审核口径：
- 工单集合来自数据集产物 ``orders``（审核覆盖的工单业务键）；
- 问题工单集合来自报告输入产物 ``items``（归并后报告问题涉及的工单业务键，
  与 metrics.affected_order_count 同口径）。

执行产物缺失/损坏/形态非法一律返回 None，由汇总层标记缺口，不猜数。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

_ORDER_CODE_KEYS = ("working_order_code", "WORKINGORDERCODE", "order_code", "ORDERCODE")
_DATASET_FILES = ("latest_finished_work_orders_dataset.json",)
_REPORT_INPUT_FILES = ("latest_finished_work_orders_report_input.json",)


def _first_code(row: Any) -> str | None:
    if not isinstance(row, Mapping):
        return None
    lowered = {str(key).lower(): value for key, value in row.items()}
    for key in _ORDER_CODE_KEYS:
        value = lowered.get(key.lower())
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return None


def _order_codes_from_dataset(dataset: Any) -> list[str] | None:
    if not isinstance(dataset, Mapping):
        return None
    orders = dataset.get("orders")
    if not isinstance(orders, list):
        return None
    codes: list[str] = []
    seen: set[str] = set()
    for row in orders:
        code = _first_code(row)
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def _affected_codes_from_report(report: Any) -> list[str] | None:
    if not isinstance(report, Mapping):
        return None
    items = report.get("items")
    if not isinstance(items, list):
        return None
    codes: list[str] = []
    seen: set[str] = set()
    for row in items:
        code = _first_code(row)
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def _read_json(path: Path) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None


def _find_first(base_dirs: list[Path], names: tuple[str, ...]) -> Path | None:
    for directory in base_dirs:
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    return None


def load_batch_detail(
    registry_root: str | Path,
    task_id: str,
    execution_id: str,
) -> dict[str, Any] | None:
    """从单个执行的产物目录提取业务键明细；缺任一必要产物返回 None。"""
    if not task_id or not execution_id:
        return None
    root = Path(registry_root)
    execution_dir = root / "scheduled_tasks" / "executions" / task_id / execution_id
    ops_dir = execution_dir / "ops_audit"
    evidence_dir = root / "ops_audit" / "evidence" / execution_id
    dataset_path = _find_first([ops_dir, evidence_dir], _DATASET_FILES + ("source_dataset.json",))
    report_path = _find_first([ops_dir, evidence_dir], _REPORT_INPUT_FILES)
    if dataset_path is None or report_path is None:
        return None
    order_codes = _order_codes_from_dataset(_read_json(dataset_path))
    affected_codes = _affected_codes_from_report(_read_json(report_path))
    if order_codes is None or affected_codes is None:
        return None
    return {
        "order_codes": order_codes,
        "affected_order_codes": affected_codes,
        "dataset_path": str(dataset_path),
        "report_input_path": str(report_path),
    }

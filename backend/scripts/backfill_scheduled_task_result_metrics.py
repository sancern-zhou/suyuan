"""Backfill ``scheduled_task_results.metrics`` from per-execution audit artifacts.

背景：2026-12-16 起 ``ops_audit_run_rules`` 在返回体顶层声明 ``metrics``，由
定时任务结果层确定性收集入库；此前的历史执行只有产物文件，``metrics`` 为空。
本脚本按每个执行自己的产物目录还原同一口径的指标，不读
``memory/ops/audit/latest_*`` 指针——那只是最近一次的数，会张冠李戴。

用法（宿主机，conda backend_py311）：

    cd backend
    python scripts/backfill_scheduled_task_result_metrics.py --env-file .env.guangdong --dry-run
    python scripts/backfill_scheduled_task_result_metrics.py --env-file .env.guangdong

幂等：只回填 ``metrics`` 为空的行；已有指标的行不覆盖。缺产物（如未出报告
输入的失败执行）的行跳过并列出，不猜数。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

# 与 app/services/ops_audit/{dataset_fetcher,rule_engine,review_artifacts}.py 的落盘名一致。
ARTIFACT_FILES = {
    "report_input": "latest_finished_work_orders_report_input.json",
    "final_issue_list": "latest_finished_work_orders_final_issue_list.json",
    "dataset": "latest_finished_work_orders_dataset.json",
}


def _load_env_file(path: Path) -> None:
    """读取后端环境文件；已存在的环境变量优先，不覆盖。"""
    if not path.is_file():
        raise SystemExit(f"环境文件不存在：{path}")
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")
    print(f"env_file_loaded path={path}")


def _load_artifacts(directory: Path) -> dict[str, dict] | None:
    """读取一个执行的产物；三个文件缺一则无法还原同一口径，返回 None。"""
    loaded: dict[str, dict] = {}
    for name, filename in ARTIFACT_FILES.items():
        path = directory / filename
        if not path.is_file():
            print(f"  artifact_missing execution_dir={directory} file={filename}")
            return None
        loaded[name] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--env-file",
        default=str(BACKEND_DIR / ".env"),
        help="后端环境文件（默认 backend/.env）；DATABASE_URL 等已在环境中时可不传",
    )
    parser.add_argument("--dry-run", action="store_true", help="只打印将回填的内容，不写库")
    parser.add_argument(
        "--task-id",
        action="append",
        default=[],
        help="只处理指定任务（可重复传）；默认扫描全部结果行",
    )
    args = parser.parse_args()

    _load_env_file(Path(args.env_file))

    from sqlalchemy import cast, text
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.db.session_database import SESSION_DATABASE_URL
    from app.services.ops_audit.result_metrics import (
        AUDIT_RULE_TOOL_NAME,
        REPORT_ISSUE_COUNT_METRIC,
        build_audit_metrics,
    )
    from app.utils.path_config import get_data_registry

    registry = get_data_registry()
    engine = create_async_engine(SESSION_DATABASE_URL)
    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(
                text("SELECT execution_id, task_id, metrics FROM scheduled_task_results")
            )).all()

        skipped: Counter[str] = Counter()
        # 每项是 (execution_id, task_id, {工具名: {指标名: 标量}})，与实时落库同形。
        plan: list[tuple[str, str, dict]] = []
        for execution_id, task_id, raw_metrics in rows:
            if args.task_id and task_id not in args.task_id:
                continue
            # json 列经异步驱动取回可能是文本（'{}' 是非空字符串），先还原成对象再判空。
            metrics = json.loads(raw_metrics) if isinstance(raw_metrics, str) else (raw_metrics or {})
            if metrics:
                skipped["已有 metrics"] += 1
                continue
            directory = registry / "scheduled_tasks" / "executions" / task_id / execution_id / "ops_audit"
            if not directory.is_dir():
                skipped["无执行产物目录"] += 1
                continue
            artifacts = _load_artifacts(directory)
            if artifacts is None:
                skipped["产物不全"] += 1
                continue
            plan.append((
                execution_id,
                task_id,
                {AUDIT_RULE_TOOL_NAME: build_audit_metrics(
                    artifacts["report_input"], artifacts["final_issue_list"], artifacts["dataset"]
                )},
            ))

        by_task: dict[str, list[dict]] = {}
        for _, task_id, metrics in plan:
            by_task.setdefault(task_id, []).append(metrics[AUDIT_RULE_TOOL_NAME])
        print(f"\n扫描结果行 {len(rows)} 条；可回填 {len(plan)} 条；跳过 {sum(skipped.values())} 条")
        for reason, count in skipped.items():
            print(f"  跳过 {reason}: {count}")
        for task_id, items in sorted(by_task.items()):
            print(
                f"  {task_id}: 回填 {len(items)} 条，"
                f"{REPORT_ISSUE_COUNT_METRIC} 合计 {sum(int(m[REPORT_ISSUE_COUNT_METRIC]) for m in items)}"
            )
        for execution_id, task_id, metrics in plan:
            print(f"  plan {execution_id} {json.dumps(metrics, ensure_ascii=False)}")

        if args.dry_run:
            print("\n--dry-run：未写库")
            return
        if not plan:
            print("\n无可回填记录")
            return

        updated = 0
        async with engine.begin() as conn:
            for execution_id, _, metrics in plan:
                result = await conn.execute(
                    text(
                        "UPDATE scheduled_task_results "
                        "SET metrics = cast(:metrics AS json), updated_at = now() "
                        "WHERE execution_id = :execution_id "
                        "AND (metrics IS NULL OR metrics::text = '{}')"
                    ),
                    {"metrics": json.dumps(metrics, ensure_ascii=False), "execution_id": execution_id},
                )
                updated += result.rowcount or 0
        print(f"\n已回填 {updated} 条（计划 {len(plan)} 条）")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())

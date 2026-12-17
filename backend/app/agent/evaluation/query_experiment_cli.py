"""开发者离线命令：按两个已完成作业重开共享差异报告（不触发重放）。

问数样例的来源是本地导入的脱敏数据集（评测中心「问数样例导入」），CLI 不再内置
演示样例：样例内容随项目与批次变化，写死在共享代码里只会与各项目的城市目录脱节。

    python -m app.agent.evaluation.query_experiment_cli report \
        --root D:/tmp/qeval --baseline-job <id> --candidate-job <id>
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import types
from pathlib import Path

# 独立 CLI 子进程的开发机替身（fixes-2 §2）：仅本进程生效，不影响共享 worker 与
# 回放模块（生产缺依赖显式报不可用；tests 由 conftest 打桩）。必须在任何会拉起
# app.tools 注册链的导入之前安装。
try:
    import fcntl  # noqa: F401
except ModuleNotFoundError:
    _stub = types.ModuleType("fcntl")
    _stub.LOCK_EX, _stub.LOCK_SH, _stub.LOCK_UN, _stub.LOCK_NB = 2, 1, 8, 4
    _stub.flock = lambda *args, **kwargs: None
    sys.modules.setdefault("fcntl", _stub)

from .jobs import EvaluationJobs
from .query_experiments import compare_query_experiments
from .store import EvaluationStore

PROJECT = "cli-demo"
OWNER = "cli-owner"


def _paths(root: str) -> tuple[EvaluationStore, EvaluationJobs]:
    base = Path(root)
    return (EvaluationStore(base / "evaluations", PROJECT, OWNER),
            EvaluationJobs(base / "evaluations"))


async def _run_report(args) -> dict:
    store, jobs = _paths(args.root)
    return await asyncio.to_thread(
        compare_query_experiments, jobs, store, PROJECT, OWNER,
        args.baseline_job, args.candidate_job,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="问数评测离线开发者命令（临时目录隔离）")
    subparsers = parser.add_subparsers(dest="command", required=True)

    report = subparsers.add_parser("report", help="按两个已完成作业重开共享差异报告（不触发重放）")
    report.add_argument("--root", required=True)
    report.add_argument("--baseline-job", required=True)
    report.add_argument("--candidate-job", required=True)

    args = parser.parse_args(argv)
    payload = asyncio.run(_run_report(args))
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# -*- coding: utf-8 -*-
"""诊断图谱阶段 B 影子报告：汇总一个记录目录（线上影子目录或离线重放目录），只输出计数与枚举名。

用法：

    python shadow_report.py                         # 线上影子目录（按项目环境文件解析 data registry）
    python shadow_report.py --dir <目录>            # 任意记录目录（如离线重放输出）
    python shadow_report.py --since 2026-12-27 --until 2026-12-28 --json 报告.json

读的是 ``jiangsu_smart_events/shadow_guidance`` 下的一次一文件，逐条用 ``shadow.summarize`` 汇总：
覆盖（有映射组 / 有命中路径的比例）、缺口（按规则与映射状态）、命中（按现象、因子、原因）、
省略与预算超限、耗时与长度分位数、错误清单。不含事件业务内容，可用于回传。
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
BACKEND = HERE.parents[3] / "backend"
sys.path.insert(0, str(BACKEND))
sys.stdout.reconfigure(encoding="utf-8")


def _load_env(path: pathlib.Path) -> None:
    from dotenv import load_dotenv

    load_dotenv(str(path), override=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="诊断图谱阶段 B 影子报告（只输出计数）")
    parser.add_argument("--dir", default="", help="记录目录；缺省为线上影子目录")
    parser.add_argument("--since", default="", help="派发时间下界（ISO，本地时间）")
    parser.add_argument("--until", default="", help="派发时间上界（ISO，本地时间）")
    parser.add_argument("--json", default="", help="报告另存为 JSON")
    parser.add_argument("--env-file", default=str(BACKEND / ".env.jiangsu-ops"))
    args = parser.parse_args(argv)

    if args.dir:
        root = pathlib.Path(args.dir)
    else:
        _load_env(pathlib.Path(args.env_file))
        with contextlib.redirect_stdout(sys.stderr):    # 应用模块导入时的日志走 stderr，stdout 只留报告 JSON
            from app.utils.path_config import get_data_registry
        root = get_data_registry()
    with contextlib.redirect_stdout(sys.stderr):
        from app.services.jiangsu_fault_reason_graph import shadow as sh

    records = sh.read_records(root, since=args.since or None, until=args.until or None)
    report = sh.summarize(records)
    report["generated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    report["records_dir"] = str(root)
    summary_path = root / "_summary.json"
    if summary_path.is_file():
        report["replay"] = json.loads(summary_path.read_text(encoding="utf-8")).get("replay")
    text = json.dumps(report, ensure_ascii=False, indent=1)
    if args.json:
        pathlib.Path(args.json).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

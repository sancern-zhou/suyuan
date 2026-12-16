# -*- coding: utf-8 -*-
"""检查时间列增量配置的 NULL 安全。

背景：2026-12-14 工单同步因 `[UpdateTime] > watermark` 漏掉 UpdateTime 为 NULL 的新单。
规则：`incremental_type=datetime` 的表必须满足其一：
  - `mode=daily_full`（无水位，每次全量窗口拉取）；
  - 配置了 `incremental_expr`（如 COALESCE(UpdateTime, CreateTime) / MAX(...)）；
  - 增量列本身在源库确认非空（本脚本无法证明，仅对 update 类列告警）。

用法：
    python check_incremental_null_safety.py
    python check_incremental_null_safety.py --config E:\\Tools\\suyuan-jiangsu\\sync\\sync_config.json

退出码：存在 WARN 时为 1，便于接调度/维护脚本。
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

DEFAULT_CONFIG = Path(
    os.environ.get("JIANGSU_SYNC_CONFIG", r"E:\Tools\suyuan-jiangsu\sync\sync_config.json")
)
# 这些列名在江苏源库已实测可为 NULL；没有 expression 时直接告警。
KNOWN_NULLABLE_HINTS = ("updatetime", "update_time", "modifytime", "modify_time", "lastupdatetime")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text(encoding="utf-8"))
    tables = cfg.get("tables") or {}

    warnings: list[str] = []
    checked = 0
    for name, spec in sorted(tables.items()):
        if spec.get("incremental_type") != "datetime":
            continue
        checked += 1
        mode = str(spec.get("mode") or "incremental")
        expr = str(spec.get("incremental_expr") or "").strip()
        col = str(spec.get("incremental_column") or "").strip()
        if mode == "daily_full" or expr:
            continue
        if not col:
            warnings.append(f"{name}: datetime 增量但无 incremental_column/incremental_expr")
            continue
        if col.lower() in KNOWN_NULLABLE_HINTS:
            warnings.append(
                f"{name}: 增量列 {col} 已知可为 NULL，且未配置 incremental_expr；"
                "建议 COALESCE([UpdateTime], [CreateTime]) 或 daily_full/full_window_days"
            )
        else:
            print(f"[INFO] {name}: 增量列 {col} 无 expression；请确认源库该列非空（脚本无法证明）")

    print(f"checked datetime incremental tables: {checked}")
    for item in warnings:
        print("[WARN] " + item)
    if warnings:
        print(f"FAIL: {len(warnings)} warning(s)")
        return 1
    print("OK: no known-nullable datetime incremental column without fallback")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

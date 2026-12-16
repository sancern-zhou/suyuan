"""Jiangsu source/ODS synchronization consistency check tool.

Runs the maintenance scripts under projects/jiangsu-ops/data-ops/sync in a
subprocess and returns a structured weekly-check result.  Read-only: it never
deletes stale rows or modifies source/local data.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.utils.path_config import PROJECT_ROOT

_CONSISTENCY_RE = re.compile(
    r"^\[(?P<status>OK|FAIL)\]\s+(?P<table>\w+):\s+"
    r"source_window=(?P<source_window>\d+)\s+"
    r"source_full=(?P<source_full>\d+)\s+"
    r"ods=(?P<ods>\d+)\s+"
    r"missing=(?P<missing>\d+)\s+"
    r"stale=(?P<stale>\d+)\s+"
    r"lag=(?P<lag>\d+)\s+"
    r"outside_window=(?P<outside_window>\d+)"
)
_CHECKED_RE = re.compile(r"checked datetime incremental tables:\s*(\d+)")
_WARN_RE = re.compile(r"^\[WARN\]\s*(.+)$")
_INFO_RE = re.compile(r"^\[INFO\]\s*(.+)$")


class JiangsuSyncConsistencyTool(LLMTool):
    """Run the read-only source/ODS consistency and NULL-safety checks."""

    def __init__(self) -> None:
        super().__init__(
            name="jiangsu_check_sync_consistency",
            description=(
                "执行江苏源库与本地 ODS/mart 的同步一致性周检（只读）：检查关键表源库窗口内是否缺失、"
                "ODS 是否有源库已删除的残留、时间列增量配置是否有 NULL 安全风险。"
                "返回 PASS/WARN/FAIL、表级 missing/stale 计数和 NULL 安全检查结果；不删除数据、不修改源库。"
            ),
            category=ToolCategory.QUERY,
            version="1.0.0",
            requires_context=False,
            function_schema={
                "name": "jiangsu_check_sync_consistency",
                "description": (
                    "只读执行江苏同步一致性周检。检查关键表（工单、任务项、流转明细、站点、log_device）"
                    "源库窗口内是否有缺失、ODS 是否有源库已删除的残留，以及 9 张时间列增量表的 NULL 安全。"
                    "missing>0 返回 failed；stale>0 或 NULL 告警返回 warning；daily_full 表的日更滞后（lag）只作提示，"
                    "不计失败；全部通过返回 success。"
                    "本工具不会自动清理残留，也不会修改任何数据。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "since": {
                            "type": "string",
                            "description": "对账窗口起点，YYYY-MM-DD，默认 2026-06-01。",
                        },
                        "include_null_safety": {
                            "type": "boolean",
                            "default": True,
                            "description": "是否同时检查时间列增量配置的 NULL 安全。",
                        },
                    },
                },
            },
        )
        self.sync_dir = PROJECT_ROOT / "projects/jiangsu-ops/data-ops/sync"
        self.env_file = PROJECT_ROOT / "backend/.env.jiangsu-ops"

    def _run_script(self, script_name: str, args: list[str]) -> tuple[int, str, str]:
        script = self.sync_dir / script_name
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, str(script), *args],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=240,
            env=env,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    async def execute(
        self,
        context=None,
        since: str | None = None,
        include_null_safety: bool = True,
        **_: Any,
    ) -> dict[str, Any]:
        since = (since or "2026-06-01").strip()
        try:
            datetime.fromisoformat(since)
        except ValueError:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "summary": f"对账窗口起点无效：{since}，应为 YYYY-MM-DD。",
            }

        tables: list[dict[str, Any]] = []
        null_warnings: list[str] = []
        null_infos: list[str] = []
        null_checked = 0
        errors: list[str] = []

        try:
            rc, stdout, stderr = await asyncio.to_thread(
                self._run_script,
                "check_source_consistency.py",
                ["--since", since, "--env", str(self.env_file)],
            )
            for line in stdout.splitlines():
                m = _CONSISTENCY_RE.match(line.strip())
                if m:
                    tables.append(
                        {
                            "table": m.group("table"),
                            "status": m.group("status"),
                            "source_window": int(m.group("source_window")),
                            "source_full": int(m.group("source_full")),
                            "ods": int(m.group("ods")),
                            "missing": int(m.group("missing")),
                            "stale": int(m.group("stale")),
                            "lag": int(m.group("lag")),
                            "outside_window": int(m.group("outside_window")),
                        }
                    )
            if not tables:
                errors.append(
                    "一致性脚本未返回可解析结果"
                    + (f"：{stderr.strip()[:500]}" if stderr.strip() else "")
                )
            elif rc not in (0, 1):
                errors.append(f"一致性脚本异常退出 rc={rc}：{stderr.strip()[:500]}")
        except Exception as exc:  # noqa: BLE001 - tool returns structured failure
            errors.append(f"一致性脚本执行失败：{exc}")

        if include_null_safety:
            try:
                rc, stdout, stderr = await asyncio.to_thread(
                    self._run_script,
                    "check_incremental_null_safety.py",
                    [],
                )
                for line in stdout.splitlines():
                    text = line.strip()
                    m = _CHECKED_RE.search(text)
                    if m:
                        null_checked = int(m.group(1))
                    m = _WARN_RE.match(text)
                    if m:
                        null_warnings.append(m.group(1).strip())
                    m = _INFO_RE.match(text)
                    if m:
                        null_infos.append(m.group(1).strip())
                if rc not in (0, 1):
                    errors.append(f"NULL 安全检查异常退出 rc={rc}：{stderr.strip()[:500]}")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"NULL 安全检查执行失败：{exc}")

        missing_total = sum(t["missing"] for t in tables)
        stale_total = sum(t["stale"] for t in tables)
        lag_total = sum(t["lag"] for t in tables)
        null_ok = not null_warnings

        if errors or missing_total > 0:
            status = "failed"
            success = False
            if errors:
                summary = "同步一致性周检失败：" + "；".join(errors)
            else:
                bad = [t for t in tables if t["missing"] > 0]
                summary = (
                    "同步一致性周检失败："
                    + "；".join(f"{t['table']} 缺失 {t['missing']} 条" for t in bad)
                    + "。请先核对源库/同步配置，不要直接清理。"
                )
        elif stale_total > 0 or not null_ok:
            status = "warning"
            success = True
            parts = []
            if stale_total:
                bad = [t for t in tables if t["stale"] > 0]
                parts.append(
                    "ODS 残留：" + "；".join(f"{t['table']} {t['stale']} 条" for t in bad)
                )
            if not null_ok:
                parts.append(f"NULL 安全告警 {len(null_warnings)} 条")
            summary = (
                "同步一致性周检通过但需关注："
                + "；".join(parts)
                + "。无源库窗口缺失；残留清理先运行 cleanup_stale_rows.py dry-run 确认，不要自动删除。"
            )
        else:
            status = "success"
            success = True
            lag_note = ""
            if lag_total:
                bad = [t for t in tables if t["lag"] > 0]
                lag_note = "；daily_full 日更滞后（预期，等待日更）：" + "；".join(
                    f"{t['table']} {t['lag']} 条" for t in bad
                )
            summary = (
                f"同步一致性周检通过：{len(tables)} 张关键表 missing=0、stale=0；"
                f"时间列 NULL 安全检查通过（{null_checked} 张）{lag_note}。"
            )

        return {
            "status": status,
            "success": success,
            "data": {
                "since": since,
                "tables": tables,
                "missing_total": missing_total,
                "stale_total": stale_total,
                "lag_total": lag_total,
                "null_safety": {
                    "checked": null_checked,
                    "ok": null_ok,
                    "warnings": null_warnings,
                    "infos": null_infos,
                },
            },
            "metadata": {
                "source": "jiangsu_sync_consistency",
                "scripts": ["check_source_consistency.py", "check_incremental_null_safety.py"],
                "env_file": str(self.env_file),
                "queried_at": datetime.now().astimezone().isoformat(),
            },
            "summary": summary,
        }

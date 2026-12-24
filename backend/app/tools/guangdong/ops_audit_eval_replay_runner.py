"""候选规则实验的隔离执行器：在独立子进程中重跑确定性规则阶段。

为什么必须子进程：量程、多点、校准日期、单位、枚举等 9 个规则模块在导入期就把
YAML 读成模块常量（见各 rules/*.py 顶部的 RANGE_PROFILES 等）。在 web/worker 进程里
替换配置目录只会污染同进程的生产审核；独立子进程里替换则天然隔离，且可以顺带用
另一份工作树的代码做候选实现。

子进程协议：读入一个 JSON 请求文件，写出一个 JSON 结果文件；不接触数据库，不写生产
工件，错误以结构化结果返回而不是抛出。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REQUEST_VERSION = 1
RESULT_VERSION = 1
DEFAULT_TIMEOUT_SECONDS = 900
# 允许整体替换的规则配置文件名；其余文件一律拒绝，避免候选实验变成任意代码执行。
ALLOWED_CONFIG_FILES = (
    "rf_range_profiles.yaml", "rf_multipoint_profiles.yaml", "rf_calibration_date_profiles.yaml",
    "rf_position_profiles.yaml", "rf_unit_profiles.yaml", "rf_enum_profiles.yaml",
    "rf_field_profiles.yaml", "rf_numeric_profiles.yaml", "business_calibration.yaml",
    "audit_history_profiles.yaml", "rule_catalog.yaml", "rule_review_stages.yaml",
    "semantic_review.yaml", "attachment_requirements.yaml", "sup_form_profiles.yaml",
)
# 触发复核阶段的规则不在此重跑：它需要模型调用，属于语义阶段而非确定性规则阶段。
SEMANTIC_STAGES = ("semantic_remark",)


@dataclass(frozen=True)
class ReplayRequest:
    dataset: dict[str, Any]
    config_files: dict[str, str] = field(default_factory=dict)
    order_codes: list[str] | None = None


@dataclass(frozen=True)
class ReplayResult:
    status: str
    issues: list[dict]
    order_count: int
    failed_orders: dict[str, str]
    config_sha256: dict[str, str]
    config_applied: list[str]
    code_versions: dict[str, str]
    # 失败原因，仅供调用方写进错误信息；不是代码版本，不进运行清单。
    error: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def describe(self) -> str:
        """状态加失败原因。子进程的报错只在这里能被看到。"""
        reason = (self.error or {}).get("error")
        return f"{self.status}（{reason}）" if reason else self.status


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _digest(value: Any) -> str:
    from hashlib import sha256

    return sha256(_canonical(value)).hexdigest()


def _flatten(dataset: dict, order_codes: list[str] | None) -> dict:
    """按工单裁剪冻结数据集；历史记录（device_history）保持完整，多点与日期规则依赖它。"""
    if not order_codes:
        return dataset
    wanted = set(order_codes)
    trimmed = dict(dataset)
    trimmed["orders"] = [row for row in dataset.get("orders", []) if str(row.get("WORKINGORDERCODE") or "") in wanted]
    for key in ("details", "attachments", "wo_commonfile", "sup_taskitems"):
        trimmed[key] = [row for row in dataset.get(key, [])
                        if str(row.get("WORKINGORDERCODE") or row.get("REFID") or row.get("refid") or "") in wanted]
    trimmed["rf_forms"] = {
        table: [row for row in rows if str(row.get("WORKINGORDERCODE") or "") in wanted]
        for table, rows in (dataset.get("rf_forms") or {}).items()
    }
    return trimmed


def _issue_rows(audit: dict) -> list[dict]:
    rows = []
    for record in audit.get("records", []):
        code = str(record.get("working_order_code") or "")
        for issue in record.get("scoring_issues") or []:
            evidence = issue.get("evidence")
            if isinstance(evidence, str):
                try:
                    evidence = json.loads(evidence)
                except (TypeError, ValueError):
                    evidence = {}
            evidence = evidence if isinstance(evidence, dict) else {}
            rows.append({
                "working_order_code": code, "rule_id": issue.get("rule_id"),
                "assessment": issue.get("assessment"), "severity": issue.get("severity"),
                "category": issue.get("category"), "field": issue.get("field"),
                "message": issue.get("message"),
                # 判定单位是（工单, 规则, 表单, 字段），这也是配对比较用的键。
                "rf_table": evidence.get("rf_table"), "rf_field": evidence.get("field") or evidence.get("abnormal_field"),
            })
    return rows


def _run(payload: dict) -> dict:
    """在已导入规则模块的进程内执行一次；配置目录必须在此函数被调用前替换好。

    失败隔离到工单级：逐单执行，单工单抛错只记该单，不让一条坏数据毁掉整批。
    """
    from app.services.ops_work_order_audit_engine import audit_dataset

    dataset = _flatten(payload["dataset"], payload.get("order_codes"))
    issues: list[dict] = []
    failed: dict[str, str] = {}
    audited: set[str] = set()
    for order in dataset.get("orders", []):
        code = str(order.get("WORKINGORDERCODE") or order.get("working_order_code") or "")
        if not code:
            continue
        single = _flatten(dataset, [code])
        try:
            audit = audit_dataset(single, enable_visual=False, enable_non_visual=True)
        except Exception as exc:  # 单工单失败要留下类型，页面据此提示"该单不可用"
            failed[code] = f"{type(exc).__name__}: {exc}"[:200]
            continue
        audited.add(code)
        issues.extend(_issue_rows(audit))
        if not audit.get("records"):
            failed[code] = "order_not_audited"
    return {"status": "ok", "issues": issues, "order_count": len(audited), "failed_orders": failed}


def _apply_config(config_dir: Path, config_files: dict[str, str]) -> list[str]:
    unknown = sorted(set(config_files) - set(ALLOWED_CONFIG_FILES))
    if unknown:
        raise ValueError(f"不允许替换的配置文件：{'、'.join(unknown)}")
    applied = []
    for name, text in config_files.items():
        if not isinstance(text, str):
            raise ValueError(f"配置文件内容必须是文本：{name}")
        (config_dir / name).write_text(text, encoding="utf-8")
        applied.append(name)
    return sorted(applied)


def run_subprocess(request: ReplayRequest, *, worktree: Path | None = None,
                   timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS) -> ReplayResult:
    """在子进程里跑候选实验。worktree 给定时用该工作树的代码（候选实现）。

    以脚本方式启动而不走 `-m app.tools...`：工具包的 __init__ 会加载全部工具并拉起
    统计存储（含 fcntl），与只跑规则引擎的需求无关，也会让候选实验变慢、变脆。
    """
    root = Path(worktree or _default_backend_root()).resolve()
    # 候选工作树给的是仓库根：脚本在 backend/app/... 下，PYTHONPATH 也要指向 backend。
    script = (Path(__file__).resolve() if worktree is None
              else root / "backend/app/tools/guangdong/ops_audit_eval_replay_runner.py")
    if not script.is_file():
        return ReplayResult("failed", [], 0, {}, {}, [], {}, error={"error": f"候选工作树缺少评测执行器：{script}"})
    runtime = _runtime_dir()
    try:
        request_path = runtime / "request.json"
        result_path = runtime / "result.json"
        config_dir = runtime / "configs"
        payload = {
            "version": REQUEST_VERSION, "dataset": request.dataset, "order_codes": request.order_codes,
            "config_files": request.config_files, "config_dir": str(config_dir), "result_path": str(result_path),
        }
        request_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        import_root = root if worktree is None else root / "backend"
        # 调用方已有的 PYTHONPATH 要保留：部署机的 web/worker 用基础解释器加 PYTHONPATH 指向
        # 环境 site-packages 启动，整个覆盖会让子进程找不到只装在环境里的 pyodbc 等依赖
        # （2026-12-22 规则阶段作业因此一律失败）。backend 前置，保证 app 包取自本工作树或候选工作树。
        inherited = [item for item in os.environ.get("PYTHONPATH", "").split(os.pathsep) if item]
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(import_root), *inherited]),
               "PROJECT": os.environ.get("PROJECT", "guangdong"), "PYTHONDONTWRITEBYTECODE": "1"}
        try:
            completed = subprocess.run(
                [sys.executable, str(script), str(request_path)],
                cwd=str(root), env=env, capture_output=True, text=True, timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return ReplayResult("timeout", [], 0, {}, {}, [], {})
        if not result_path.is_file():
            detail = (completed.stderr or completed.stdout or "").strip().splitlines()[-1:] or ["无输出"]
            return ReplayResult("failed", [], 0, {}, {}, [], {}, error={"error": str(detail[0])[:300]})
        raw = json.loads(result_path.read_text(encoding="utf-8"))
        return ReplayResult(
            status=raw.get("status", "failed"), issues=raw.get("issues") or [], order_count=raw.get("order_count", 0),
            failed_orders=raw.get("failed_orders") or {}, config_sha256=raw.get("config_sha256") or {},
            config_applied=raw.get("config_applied") or [], code_versions=raw.get("code_versions") or {},
        )
    finally:
        # 回放目录只是请求、规则配置副本与结果的临时存放处，结果读走后即无用途，不留在系统临时目录
        # （此前只有创建没有删除，部署机 9 天累计 248 个、163 MB）。
        shutil.rmtree(runtime, ignore_errors=True)


def _default_backend_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _runtime_dir() -> Path:
    import tempfile

    directory = Path(tempfile.mkdtemp(prefix="ops-audit-replay-"))
    return directory


def main(argv: list[str]) -> int:
    """子进程入口：替换配置目录 → 导入规则模块 → 重跑 → 写结果。"""
    from shutil import copytree

    request_path = Path(argv[1])
    payload = json.loads(request_path.read_text(encoding="utf-8"))
    if payload.get("version") != REQUEST_VERSION:
        raise SystemExit(f"unsupported request version: {payload.get('version')}")

    import app.services.ops_audit.config as config_module

    config_dir = Path(payload["config_dir"])
    copytree(config_module.CONFIG_DIR, config_dir, dirs_exist_ok=True)
    applied = _apply_config(config_dir, payload.get("config_files") or {})
    # 必须在任何 rules.* 模块被导入之前替换；config.load_yaml_config 通过该常量解析路径。
    config_module.CONFIG_DIR = config_dir

    outcome = _run(payload)
    config_sha256 = {}
    for name in ALLOWED_CONFIG_FILES:
        path = config_dir / name
        if path.is_file():
            from hashlib import sha256

            config_sha256[name] = sha256(path.read_bytes()).hexdigest()
    from app.services.ops_audit.evaluation_replay import audit_code_versions

    payload_out = {
        "version": RESULT_VERSION, **outcome, "config_sha256": config_sha256, "config_applied": applied,
        "code_versions": audit_code_versions(),
    }
    Path(payload["result_path"]).write_text(json.dumps(payload_out, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
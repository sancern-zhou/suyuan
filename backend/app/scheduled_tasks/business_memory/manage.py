"""业务记忆内部管理命令：查看候选、按任务与候选版本批准发布、回退、强制重建、切换模式。

首版不新增页面。在 Linux 容器或宿主机的 ``backend/`` 目录下执行::

    python -m app.scheduled_tasks.business_memory.manage list
    python -m app.scheduled_tasks.business_memory.manage show --task <task_id> [--version N]
    python -m app.scheduled_tasks.business_memory.manage approve --task <task_id> --version N --approver <审批人>
    python -m app.scheduled_tasks.business_memory.manage revoke --task <task_id> --approver <审批人>
    python -m app.scheduled_tasks.business_memory.manage rebuild --task <task_id>
    python -m app.scheduled_tasks.business_memory.manage mode --task <task_id> --mode shadow --approver <操作人>

Windows 开发机没有 fcntl，用 ``python scripts/business_memory.py --env-file .env.<项目> <子命令> …``：
它先装载项目环境文件，再转发给这里的 ``main``。

候选与发布指针隔离：批准只移动指针并记录审批人；切换模式不自动批准旧候选。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

from ..models.task import BusinessMemoryConfig, BusinessMemoryMode
from ..storage import TaskStorage
from .consolidation import consolidate_task
from .contracts import REFERENCE_VALID
from .reading import render_entry
from .registry import resolve_task_source
from .storage import BusinessMemoryStorage


def _load_task(task_id: str):
    task = TaskStorage().get(task_id)
    if task is None:
        raise SystemExit(f"task not found: {task_id}")
    return task


def _storage(task) -> BusinessMemoryStorage:
    try:
        return BusinessMemoryStorage(task)
    except ValueError as error:
        raise SystemExit(f"business memory storage unavailable: {error}")


def _task_summary(task) -> dict[str, Any]:
    store = _storage(task)
    pointer = store.published() or {}
    return {
        "task_id": task.task_id,
        "name": task.name,
        "enabled": task.enabled,
        "mode": str(task.business_memory.mode.value),
        "source": task.business_memory.source,
        "source_registered": resolve_task_source(task) is not None,
        "candidate_versions": store.candidate_versions(),
        "published_version": pointer.get("version"),
        "approved_by": pointer.get("approved_by"),
        "approved_at": pointer.get("approved_at"),
        "last_attempt": store.read_state().get("last_attempt"),
        "consecutive_failures": store.read_state().get("consecutive_failures", 0),
    }


def _candidate_view(document: dict[str, Any]) -> dict[str, Any]:
    return {
        key: document.get(key)
        for key in ("version", "digest", "source", "source_version", "generated_at", "prompt_version", "case_count",
                    "excluded", "input_fingerprint", "entries", "review_only", "rejected")
    }


def _reference_report(task, document: dict[str, Any]) -> dict[str, Any]:
    """批准前核对候选引用的有效版本；来源不可读时拒绝，不带病发布。"""
    source = resolve_task_source(task)
    if source is None:
        return {"ok": False, "reason": "source_unregistered"}
    references: dict[str, str] = {}
    for entry in document.get("entries") or []:
        for key in ("support", "counter", "different_outcome"):
            for ref in entry.get(key) or []:
                references[str(ref["case_id"])] = str(ref["version"])
    validity = source.verify_references(
        task, [{"case_id": key, "version": value} for key, value in references.items()]
    )
    invalid = sorted(key for key, status in validity.items() if status != REFERENCE_VALID)
    return {"ok": not invalid, "invalid_case_ids": invalid, "checked": len(references)}


def _render_review(document: dict[str, Any]) -> str:
    lines = [f"候选 v{document.get('version')}  来源版本 {document.get('source_version')}  "
             f"案例 {document.get('case_count')}  可发布 {len(document.get('entries') or [])}  "
             f"待复核 {len(document.get('review_only') or [])}  拒绝 {document.get('rejected') or {}}"]
    for entry in document.get("entries") or []:
        lines.append("")
        lines.append(render_entry(entry))
    for entry in document.get("review_only") or []:
        lines.append("")
        lines.append("[仅复核·未解释同症状不同结果] " + render_entry(entry).replace("\n", "\n  "))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="business-memory", description="定时任务业务记忆内部管理命令")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("list", help="列出各任务的业务记忆状态")
    show = commands.add_parser("show", help="查看任务状态与候选内容")
    show.add_argument("--task", required=True)
    show.add_argument("--version", type=int)
    show.add_argument("--json", action="store_true", help="输出候选 JSON 而不是审阅文本")
    approve = commands.add_parser("approve", help="批准发布一个候选版本并记录审批人")
    approve.add_argument("--task", required=True)
    approve.add_argument("--version", type=int, required=True)
    approve.add_argument("--approver", required=True)
    approve.add_argument("--note", default="")
    revoke = commands.add_parser("revoke", help="回退：撤销发布指针")
    revoke.add_argument("--task", required=True)
    revoke.add_argument("--approver", required=True)
    revoke.add_argument("--reason", default="")
    rebuild = commands.add_parser("rebuild", help="按任务强制重建（忽略指纹，重新归纳）")
    rebuild.add_argument("--task", required=True)
    mode = commands.add_parser("mode", help="切换任务的业务记忆模式（off/shadow/active）并记录操作人")
    mode.add_argument("--task", required=True)
    mode.add_argument("--mode", required=True, choices=[item.value for item in BusinessMemoryMode])
    mode.add_argument("--approver", required=True)

    args = parser.parse_args(argv)

    if args.command == "list":
        rows = []
        for task in TaskStorage().list():
            if task.business_memory.mode == BusinessMemoryMode.OFF:
                continue
            rows.append(_task_summary(task))
        print(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
        return 0

    task = _load_task(args.task)
    if args.command == "show":
        summary = _task_summary(task)
        if args.version is None:
            print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
            return 0
        document = _storage(task).read_candidate(args.version)
        if document is None:
            raise SystemExit(f"candidate v{args.version} not found or corrupted")
        if args.json:
            print(json.dumps(_candidate_view(document), ensure_ascii=False, indent=2, default=str))
        else:
            print(_render_review(document))
        return 0

    store = _storage(task)
    if args.command == "mode":
        # 非 off 模式必须已有来源声明；校验由配置模型完成。切换模式不批准任何候选。
        config = BusinessMemoryConfig(**{**task.business_memory.model_dump(), "mode": args.mode})
        task.business_memory = config
        TaskStorage().update(task)
        record = store.record_operator_action("mode", actor=args.approver, mode=config.mode.value)
        print(json.dumps({"task_id": task.task_id, "mode": config.mode.value, "record": record},
                         ensure_ascii=False, indent=2, default=str))
        return 0
    if args.command == "approve":
        document = store.read_candidate(args.version)
        if document is None:
            raise SystemExit(f"candidate v{args.version} not found or corrupted")
        report = _reference_report(task, document)
        if not report["ok"]:
            raise SystemExit(f"候选引用已失效或无法核验，请先重建：{json.dumps(report, ensure_ascii=False)}")
        record = store.approve(args.version, approver=args.approver, note=args.note)
        print(json.dumps({"approved": record, "mode": str(task.business_memory.mode.value)},
                         ensure_ascii=False, indent=2, default=str))
        return 0
    if args.command == "revoke":
        changed = store.revoke(approver=args.approver, reason=args.reason)
        print(json.dumps({"revoked": changed}, ensure_ascii=False))
        return 0

    result = asyncio.run(consolidate_task(task, force=True, task_loader=lambda: TaskStorage().get(task.task_id)))
    print(json.dumps(result.to_log(), ensure_ascii=False, indent=2, default=str))
    return 0 if result.status in {"candidate_published", "unchanged", "insufficient_samples"} else 1


if __name__ == "__main__":
    sys.exit(main())

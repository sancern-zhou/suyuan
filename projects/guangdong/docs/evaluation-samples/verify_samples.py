"""校验评测现场样本：结构完整、可解析、无敏感标识残留。

离线运行，不读 registry。任一检查失败以非零码退出。

用法（在 backend 目录）：
  python -I ../projects/guangdong/docs/evaluation-samples/verify_samples.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

REQUIRED = {
    "sample-01-assistant-trajectory.json": [
        "sample_id", "sample_kind", "title", "source", "question", "model_calls",
        "tool_exchange", "steps", "final_answer", "acceptance",
    ],
    "sample-02-audit-field-judgment.json": [
        "sample_id", "sample_kind", "title", "source", "order", "rf_forms",
        "rule_hits", "semantic_excluded", "standard", "expected_judgment", "acceptance",
    ],
    "sample-03-dag-run-lineage.json": [
        "sample_id", "sample_kind", "title", "source", "workflow_definition",
        "child_runs", "node_results", "node_lineage", "known_ambiguities", "acceptance",
    ],
    "sample-04-query-result-states.json": [
        "sample_id", "sample_kind", "title", "source", "question", "state_examples",
        "tool_observations", "model_calls", "acceptance",
    ],
    "sample-05-memory-layer-name-failure.json": [
        "sample_id", "sample_kind", "title", "source", "findings", "sessions", "acceptance",
    ],
    "sample-06-context-compaction.json": [
        "sample_id", "sample_kind", "title", "source", "compact_record", "token_trend", "acceptance",
    ],
    "sample-07-subagent-delegation.json": [
        "sample_id", "sample_kind", "title", "source", "delegations", "child_sessions",
        "known_ambiguities", "acceptance",
    ],
    "sample-08-audit-negative-control.json": [
        "sample_id", "sample_kind", "title", "source", "case", "acceptance",
    ],
}

# 泄漏守门：本机路径、真实工单号/站名/机构/用户 UUID
FORBIDDEN = [
    re.compile(r"[A-Za-z]:[\\/]+suyuan"),
    re.compile(r"backend_data_registry_guangdong"),
    re.compile(r"CH2\d{17,}"),
    re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"),
    re.compile(r"(下埔|惠景城|贝瑟|华粤)"),
    re.compile(r"\b1026b\b"),
    re.compile(r"Administrator"),
]

ACCEPTANCE_KEYS = ("verified", "missing_evidence", "not_applicable")


def check(path: Path, keys: list[str]) -> list[str]:
    problems = []
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [f"{path.name}: 文件不存在"]
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return [f"{path.name}: 不是合法 JSON（{exc}）"]

    for key in keys:
        if key not in data:
            problems.append(f"{path.name}: 缺少字段 {key}")

    source = data.get("source") or {}
    if source.get("desensitized") is not True:
        problems.append(f"{path.name}: source.desensitized 必须为 true")
    if source.get("original_hash_invalidated") is not True:
        problems.append(f"{path.name}: source.original_hash_invalidated 必须为 true")

    acceptance = data.get("acceptance") or {}
    for key in ACCEPTANCE_KEYS:
        if not isinstance(acceptance.get(key), list):
            problems.append(f"{path.name}: acceptance.{key} 必须是数组")

    for pattern in FORBIDDEN:
        for match in pattern.finditer(raw):
            problems.append(f"{path.name}: 疑似敏感残留 {match.group(0)!r}")
    return problems


def main() -> int:
    problems: list[str] = []
    for name, keys in REQUIRED.items():
        problems.extend(check(HERE / name, list(keys)))

    if problems:
        print("样本校验失败：")
        for item in problems:
            print("  -", item)
        return 1

    print(f"样本校验通过：{len(REQUIRED)} 份文件，结构完整、脱敏守门无残留。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

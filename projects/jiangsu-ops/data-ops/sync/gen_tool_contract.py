# -*- coding: utf-8 -*-
"""Generate the execute_jiangsu_mart_sql tool contract from sync/datasets/*.yaml.

单一来源约定：datasets/*.yaml 是契约的唯一人工维护源；工具描述中的契约文本块
（backend/app/tools/query/jiangsu_ops_sql_query/contract.txt）是本脚本的生成物。

用法:
  PYTHONPATH=backend python projects/jiangsu-ops/data-ops/sync/gen_tool_contract.py            # 生成并写入 contract.txt
  PYTHONPATH=backend python projects/jiangsu-ops/data-ops/sync/gen_tool_contract.py --check    # 校验 contract.txt 是否与 yaml 一致（漂移检测）
  PYTHONPATH=backend python projects/jiangsu-ops/data-ops/sync/gen_tool_contract.py --print    # 仅打印生成结果，不写文件

退出码: --check 不一致时返回 1（供 dq_check / 调度日志判别）。
"""
from __future__ import annotations

import io
import os
import sys

try:
    import yaml  # PyYAML, backend venv 自带
except ImportError:  # pragma: no cover
    yaml = None

from app.utils.path_config import resolve_agent_path, format_agent_path

YAML_DIR = resolve_agent_path("projects/jiangsu-ops/data-ops/sync/datasets")
TARGET_PATH = resolve_agent_path("backend/app/tools/query/jiangsu_ops_sql_query/contract.txt")

# 表在契约文本与白名单中的显示顺序（新表按语义插入到合适位置）
TABLE_ORDER = [
    "mart_work_order_analysis",
    "mart_routine_order_analysis",
    "mart_alarm_event_analysis",
    "mart_station_device_health",
    "mart_station_daily_profile",
    "mart_qc_execution_analysis",
    "mart_qc_arrangement_analysis",
    "mart_inspection_analysis",
    "mart_performance_analysis",
    "mart_blackout_analysis",
    "mart_qc_backorder_analysis",
    "dim_station",
    "dim_device",
    "dim_device_parameter",
    "dim_person",
    "mart_device_lifecycle_analysis",
    "mart_station_env_power",
    "mart_station_alarm_log",
    "mart_station_door_access",
    "mart_qc_task_status_result",
    "mart_qc_air_data_result",
    "mart_qc_run_log_result",
]

HEADER = (
    "\n\n【江苏运维主题数据集契约（PostgreSQL，仅下列{n}张本地派生表）】\n"
    "本地派生指标与统一维度使用本契约；源库原始事实、当前值点查及本地副本未覆盖字段"
    "使用 execute_ops_sql_query 的源库白名单。各表时间窗口、数据截至与刷新SLA以表级"
    "说明和返回元数据为准，不设全局统一起点；专用告警/动环/门禁/质控工具仍按各自契约使用。\n"
    "【原始事实 vs 本地宽表（2026-12-14 统一）】\n"
    "- execute_ops_sql_query（源库透传）：工单/任务项/人员/设备等原始事实的存在性、类型、状态、"
    "原始建单量/清单、字段级核对、本地窗口外历史；源库是权威。\n"
    "- 本地 mart（本契约）：派生指标（响应/恢复/重复故障、任务项填报、形式闭环、节点数、"
    "质控合格率等）、统一维度/中文枚举、跨表聚合；mart 是同步派生层，存在同步窗口/刷新滞后，"
    "不能用于“工单是否存在/原始总单量”结论。\n"
    "- jiangsu_query_metrics：治理指标优先；原始事实/明细走源库直查。\n"
    "- 两者不一致时：原始量以源库为准；派生指标以 mart 为准并标注数据截至/刷新时间。\n"
    "生成SQL前先读契约，直接生成SQL，不要先describe_table；仅当契约未列字段时才describe_table。\n"
    "带 * 的是低频表，只给用途不给字段，用之前先 describe_table 取列结构。"
)

FOOTER = (
    "\n【SQL方言】PostgreSQL：用 LIMIT 不用 TOP；日期截断用 date_trunc('day', col)；"
    "布尔列直接用 IS TRUE / = TRUE；时间比较用 '2026-09-01' 字面量。"
    "查询务必带 LIMIT（上限1000）；聚合统计优先 GROUP BY 城市或站点返回小结果集。"
)

FILE_HEADER = (
    "# generated from sync/datasets/*.yaml by gen_tool_contract.py — DO NOT EDIT BY HAND\n"
    "# 单一来源: projects/jiangsu-ops/data-ops/sync/datasets/*.yaml；漂移检测见 dq_check.py\n"
)


def load_yaml(path):
    text = io.open(path, encoding="utf-8").read()
    if yaml is not None:
        data = yaml.safe_load(text)
        if isinstance(data, dict):
            return data
    # 兜底：无 PyYAML 时提取顶层标量字段（dataset/guide）
    data = {}
    key = None
    buf = []
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        if line.startswith(" ") or line.startswith("\t"):
            if key:
                buf.append(line.strip())
            continue
        if ":" in line:
            if key:
                data[key] = " ".join(buf)
            k, _, v = line.partition(":")
            key, buf = k.strip(), ([v.strip()] if v.strip() else [])
    if key:
        data[key] = " ".join(buf)
    return data


def build_contract():
    docs = {}
    for fn in os.listdir(YAML_DIR):
        if fn.endswith(".yaml") and not fn.startswith("_"):
            docs[fn[:-5]] = load_yaml(os.path.join(YAML_DIR, fn))
    order = [t for t in TABLE_ORDER if t in docs]
    extra = sorted(set(docs) - set(order))
    order += extra
    missing_guide = [
        t for t in order
        if docs[t].get("detail") != "brief" and not docs[t].get("guide")
    ]
    if missing_guide:
        raise SystemExit("datasets missing guide field: " + ", ".join(missing_guide))
    missing_summary = [
        t for t in order
        if docs[t].get("detail") == "brief" and not docs[t].get("summary")
    ]
    if missing_summary:
        raise SystemExit(
            "datasets marked detail:brief need a one-line summary: " + ", ".join(missing_summary)
        )
    tables_line = ",".join(order)
    segments = []
    for t in order:
        doc = docs[t]
        grain = (doc.get("grain") or "").strip()
        if doc.get("detail") == "brief":
            # 低频表: 只给用途, 字段结构按需 describe_table —— 控制工具描述体积
            segments.append("\n- *{d}（{g}）：{s}".format(
                d=t, g=grain, s=doc["summary"].strip(),
            ))
        else:
            segments.append("\n- {d}（{g}）：{guide}".format(
                d=t, g=grain, guide=doc["guide"].strip(),
            ))
    body = HEADER.format(n=len(order)) + "".join(segments) + FOOTER
    content = FILE_HEADER + "TABLES: " + tables_line + "\nGUIDE_START" + body + "\nGUIDE_END\n"
    return content


def main() -> int:
    content = build_contract()
    if "--print" in sys.argv:
        print(content)
        return 0
    if "--check" in sys.argv:
        try:
            deployed = io.open(TARGET_PATH, encoding="utf-8").read()
        except OSError:
            print("CONTRACT DRIFT: contract.txt missing at", TARGET_PATH)
            return 1
        if deployed == content:
            print("CONTRACT OK: contract.txt matches datasets/*.yaml")
            return 0
        print("CONTRACT DRIFT: contract.txt differs from datasets/*.yaml — run gen_tool_contract.py")
        return 1
    io.open(TARGET_PATH, "w", encoding="utf-8", newline="\n").write(content)
    print("written:", format_agent_path(TARGET_PATH), "bytes:", len(content.encode("utf-8")))
    return 0


if __name__ == "__main__":
    sys.exit(main())

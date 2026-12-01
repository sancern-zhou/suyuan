# -*- coding: utf-8 -*-
"""Generate the execute_guangdong_mart_sql tool contract from sync/datasets/*.yaml.

单一来源约定：datasets/*.yaml 是契约的唯一人工维护源；工具描述中的契约文本块
（backend/app/tools/query/guangdong_ops_sql_query/contract.txt）是本脚本的生成物。

契约分层（控制工具描述体积，长尾表靠 describe_table 取列）：
  - 高频维度/指标表与高频表单（周检 rf_w_*）：yaml 带 guide 字段，契约保留完整字段说明；
  - 其余表（detail: brief）：契约只留「表名（grain）：summary」一句话，字段结构用 describe_table。
    brief 表必须有 summary 字段，生成器强校验，缺失直接失败。

用法:
  PYTHONPATH=backend python projects/guangdong/data-ops/sync/gen_tool_contract.py            # 生成并写入 contract.txt
  PYTHONPATH=backend python projects/guangdong/data-ops/sync/gen_tool_contract.py --check    # 校验 contract.txt 是否与 yaml 一致（漂移检测）
  PYTHONPATH=backend python projects/guangdong/data-ops/sync/gen_tool_contract.py --print    # 仅打印生成结果，不写文件

退出码: --check 不一致时返回 1（供 dq_check / 调度日志判别）。
"""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

try:
    import yaml  # PyYAML, backend venv 自带
except ImportError:  # pragma: no cover
    yaml = None

from app.utils.path_config import resolve_agent_path, format_agent_path

YAML_DIR = resolve_agent_path("projects/guangdong/data-ops/sync/datasets")
TARGET_PATH = resolve_agent_path("backend/app/tools/query/guangdong_ops_sql_query/contract.txt")

# 表在契约文本与白名单中的显示顺序
TABLE_ORDER = [
    "mart_work_order_analysis",
    "mart_inspection_task_analysis",
    "mart_alarm_notify_analysis",
    "mart_device_lifecycle_analysis",
    "mart_station_alarm_status",
    "working_orders",
    "working_order_details",
    "wo_commonfile_links",
    "wo_commonfile",
    "dim_station",
    "dim_device",
    "dim_user",
    "dim_station_user",
    "mart_performance_analysis",
    "opa_performance",
    "opa_stationperformancescore",
    "log_device",
    "sup_rf_common",
    "pw_task",
    "pw_taskitem",
    "mtc_ordertaskitem",
    "sup_mtc_taskitem",
    "rf_w_inspection",
    "rf_w_inspectionsummary",
    "rf_w_gaseouscheck_so2",
    "rf_w_gaseouscheck_nox",
    "rf_w_gaseouscheck_co",
    "rf_w_gaseouscheck_o3",
    "rf_w_otherdevicecheck",
    "rf_w_pmcheck",
    "sec_blackoutreportdetail",
    "sec_blackoutreporttimespan",
    "sec_qcblackout",
    "qul_qualitydate",
    "sup_devicedaycheck",
    "opa_datareceiverate",
    "alm_alarm",
    "alm_home",
]

HEADER = (
    "\n\n【广东运维工单数据集契约（PostgreSQL，仅下列{n}张表）】\n"
    "数据由 data-ops 链路（sync_table.py -> dbt）从运维源库（Operation_SC_GD）按水位同步，非实时；"
    "实时状态类问题建议同时用 execute_ops_sql_query 直查源库核对。\n"
    "写SQL前先 describe_table('表名') 取该表字段契约（含业务含义与统计口径，支持逗号分隔批量）；"
    "契约未覆盖的字段以 describe_table 返回的列名为准。\n"
    "中低频表单不在本契约：月检(rf_m_*)/质控(rf_q_*)/半年(rf_hy_*)/年维保(rf_y_*)等由 ODS 兜底契约"
    "（同一工具第二套白名单，引用写全限定名 guangdong_ods.<表名>）托底，describe_table 取列与说明。"
)

FOOTER = (
    "\n【SQL方言】PostgreSQL：用 LIMIT 不用 TOP；日期截断用 date_trunc('day', col)；"
    "布尔列直接用 IS TRUE / = TRUE；时间比较用 '2026-10-01' 字面量。"
    "查询务必带 LIMIT（上限1000）；聚合统计优先 GROUP BY 站点/类型/区域返回小结果集。"
)

FILE_HEADER = (
    "# generated from sync/datasets/*.yaml by gen_tool_contract.py — DO NOT EDIT BY HAND\n"
    "# 单一来源: projects/guangdong/data-ops/sync/datasets/*.yaml；漂移检测见 dq_check.py\n"
    "# 分层: yaml 带 guide=完整字段说明（高频）；detail: brief + summary=一句话（长尾，describe_table 取列）\n"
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
        # 下划线前缀 = 契约登记文件（如 _source_table_registry.yaml），非 dataset
        if fn.endswith(".yaml") and not fn.startswith("_"):
            docs[fn[:-5]] = load_yaml(os.path.join(YAML_DIR, fn))
    # 访问策略守门（直查改造 6.1）：source_only 表退出 mart 主契约——本地副本
    # 停更后继续暴露只会让 Agent 查到滞后数据；原始事实改经 execute_ops_sql_query
    # 直查源库（白名单见 gen_ops_source_contract.py）。
    source_only = set()
    policy_path = Path(__file__).with_name("generated") / "access_policy.json"
    if policy_path.is_file():
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        source_only = {
            name for name, item in policy.get("tables", {}).items()
            if item.get("policy") == "source_only"
        }
    else:
        raise SystemExit(
            "generated/access_policy.json 不存在：先运行 gen_access_policy.py"
        )
    removed = sorted(t for t in docs if t.lower() in source_only)
    order = [t for t in TABLE_ORDER if t in docs and t.lower() not in source_only]
    extra = sorted(
        t for t in set(docs) - set(order)
        if t.lower() not in source_only
    )
    order += extra
    missing_guide = [
        t for t in order
        if not docs[t].get("detail") == "brief" and not docs[t].get("guide")
    ]
    if missing_guide:
        raise SystemExit("datasets missing guide field: " + ", ".join(missing_guide))
    missing_summary = [
        t for t in order
        if docs[t].get("detail") == "brief" and not docs[t].get("summary")
    ]
    if missing_summary:
        raise SystemExit(
            "brief datasets missing summary field: " + ", ".join(missing_summary))
    tables_line = ",".join(order)
    segments = []
    for t in order:
        doc = docs[t]
        if doc.get("detail") == "brief":
            segments.append("\n- {d}（{g}）：{s}".format(
                d=t, g=doc.get("grain", "").strip(), s=doc["summary"].strip(),
            ))
        else:
            segments.append("\n- {d}（{g}）：{guide}".format(
                d=t, g=doc.get("grain", "").strip(), guide=doc["guide"].strip(),
            ))
    body = HEADER.format(n=len(order)) + "".join(segments) + FOOTER
    content = FILE_HEADER + "TABLES: " + tables_line + "\nGUIDE_START" + body + "\nGUIDE_END\n"
    if removed:
        content += (
            "\n已按访问策略退出本契约的 source_only 表（原始事实源库直查）："
            + ",".join(removed) + "\n"
        )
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

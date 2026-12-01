# -*- coding: utf-8 -*-
"""广东 execute_ops_sql_query 项目契约：由 data-ops 访问策略派生（直查改造 6.2）。

单一来源：projects/guangdong/data-ops/sync/generated/access_policy.json
（gen_access_policy.py 编译产物，已提交 git；dq_check 做编译漂移检测）。
本模块只做适配，不维护第二份表清单：

  - 白名单 = policy 的 source_query_whitelist（source_only + hybrid 表的源库原名）
    ∪ 源库原生长尾表（共享默认白名单中未纳入同步契约的 sys/wfl/qa/base* 表，
    它们从未有本地同步副本，天然只在源库）；
  - describe_table 表级业务说明 = 策略类别模板 + 业务键 + 时间字段 + 登记注记；
  - schema_description 只写路由与红线，183 张表的清单靠 describe_table 渐进获取，
    不整体注入工具描述。

广东表清单与业务说明只放本项目路径；共享 ExecuteOpsSQLQueryTool 仅提供
通用加载/校验机制（OpsSQLContract 注入）。
"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

import structlog

from app.tools.query.execute_sql_query.tool import ExecuteOpsSQLQueryTool, OPS_SQL_TABLES, OpsSQLContract
from app.utils.path_config import resolve_agent_path

logger = structlog.get_logger()

POLICY_PATH = resolve_agent_path(
    "projects/guangdong/data-ops/sync/generated/access_policy.json"
)

# 源库原生表的静态业务说明（未纳入 data-ops 同步契约、无策略条目的表；
# 文案承接共享默认工具描述中的既有表说明，广东部署沿用）。
EXTRA_TABLE_NOTES: Dict[str, str] = {
    "wfl_workflow": "工作流程定义（WORKFLOWID）；工单流程节点归属解析。",
    "wfl_task": "任务节点定义（STARTTASKID）；流程步骤名称解析。",
    "base_station_sup": "超站（组分站）站点基础信息。",
    "base_user_station": "用户-站点关联。",
    "base_department_station": "部门-站点关联。",
    "base_contract_station": "合同-站点关联。",
    "BSD_STATION": "站点基础信息（源系统另一站点档案视图）。",
    "qa_appraisalcalibrationlog": "质控-评价校准操作日志。",
    "qa_appraisalcalibrationmanagem": "质控-评价校准管理。",
    "qa_calibrationpass": "质控-校准通过记录。",
    "qa_ozonecalibration": "质控-臭氧校准记录。",
    "qa_ozonetransfer": "质控-臭氧传递记录。",
    "qa_standardmateriallog": "质控-标准物质日志。",
    "qa_standardmaterialstorage": "质控-标准物质库存/存储。",
}

# 共享默认白名单中需保留的源库原生表（未纳入任何同步契约、从未有本地副本）；
# 显式集合求交集，共享默认清单更新时按需在此同步。
_EXTRA_KEEP = {
    "wfl_workflow",
    "wfl_task",
    "base_station_sup",
    "base_user_station",
    "base_department_station",
    "base_contract_station",
    "BSD_STATION",
    "qa_appraisalcalibrationlog",
    "qa_appraisalcalibrationmanagem",
    "qa_calibrationpass",
    "qa_ozonecalibration",
    "qa_ozonetransfer",
    "qa_standardmateriallog",
    "qa_standardmaterialstorage",
}


def _load_policy() -> Dict[str, Any]:
    with open(POLICY_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def _source_name(source_table: str) -> str:
    """dbo.<原名> -> <原名>（保留登记大小写）。"""
    return source_table.split(".", 1)[-1].strip()


def _policy_note(entry: Dict[str, Any]) -> str:
    """策略条目 -> describe_table 注入的表级业务说明。"""
    policy = entry.get("policy")
    category = entry.get("category") or ""
    parts: List[str] = []
    if policy == "hybrid":
        parts.append(
            "本地副本仅为派生分析宽表的同步依赖；字段级证据与实时状态核对以本源库为准，"
            "历史查询不受本地今年窗口限制"
        )
    elif policy == "source_only":
        parts.append("原始事实唯一事实源（本地副本已按访问策略停更）")
        if category == "form_sup":
            parts.append("组分网专用表单，一行 = 一次表单提交")
        elif category in ("form", "form_mainnet"):
            parts.append("主网运维表单，一行 = 一次表单提交")
        elif category in ("qc_mainnet", "qc_sup"):
            parts.append("质控记录")
    keys = entry.get("business_keys") or []
    times = entry.get("time_fields") or []
    if keys:
        parts.append("业务键：" + "、".join(keys) + "（查询必须带业务键或时间范围过滤）")
    if times:
        parts.append("时间字段：" + "、".join(times))
    note = entry.get("note")
    if note:
        parts.append(note)
    return "；".join(p.rstrip("。") for p in parts if p) + "。"


def build_guangdong_ops_contract():
    """构建广东源库直查契约（供 ExecuteOpsSQLQueryTool(contract=...) 注入）。

    共享工具类与契约结构在模块顶部导入（共享模块不回导本模块，无循环依赖）。
    """

    policy = _load_policy()
    tables = policy.get("tables", {})
    policy_names = set(tables)

    allowed: List[str] = []
    table_notes: Dict[str, str] = {}
    seen: set[str] = set()
    for ods_name in policy.get("source_query_whitelist", []):
        entry = tables.get(ods_name)
        if not entry:
            continue
        name = _source_name(entry.get("source_table") or ods_name)
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        allowed.append(name)
        note = _policy_note(entry)
        if note:
            table_notes[name.lower()] = note

    # 源库原生长尾表：从未进入同步契约（不在策略清单），显式集合保留
    extras: List[str] = []
    for name in OPS_SQL_TABLES:
        if name.lower() in seen:
            continue
        if name not in _EXTRA_KEEP:
            continue
        seen.add(name.lower())
        extras.append(name)
        note = EXTRA_TABLE_NOTES.get(name.lower())
        if note:
            table_notes[name.lower()] = note
    allowed.extend(extras)

    schema_description = (
        "广东运维源库（Operation_SC_GD）受控直查工具：原始表单/质控/工单流程与附件的"
        "字段级证据、实时状态核对、以及本地窗口之前的原始历史，均以本源库为唯一事实源。"
        "二选一：describe_table='表名' 先取字段结构与业务说明（含业务键、时间字段与查询红线），"
        "或 sql 执行 SELECT。只能查询白名单表；禁止通过 information_schema.tables/columns "
        "等元数据表做表名发现式查询；不知道中文表单对应哪个表名时不要猜，应说明映射不明确。"
        "硬约束：只允许 SELECT；禁止 DROP/DELETE/INSERT/UPDATE；最大返回 1000 行，"
        "命中上限时结果标记 truncated 并必须分页/分批或加业务键、时间范围缩小范围，"
        "不得当作完整结果使用。查询失败是显式错误：网络/权限/超时/表结构错误必须如实报告，"
        "禁止改查本地副本兜底，禁止把查询失败解释成'无表单'或'无异常'。"
        "工单类查询优先按 workingordercode 等业务键过滤，避免大范围无过滤 SELECT。"
        "SQL Server 语法：中文字符串必须加 N 前缀（如 N'完成'）；分页用 TOP，不支持 LIMIT。"
        "标准指标统计优先走本地语义层（execute_guangdong_mart_sql / guangdong_query_metrics），"
        "本工具用于原始事实与字段级取证，不做口径加工。"
        f"database 默认为源运维库名，白名单覆盖工单链路、主网 RF/SEC 表单、组分网 Sup 表单、"
        "质控 QA 表与系统管理表。"
    )

    return OpsSQLContract(
        allowed_tables=allowed,
        schema_description=schema_description,
        table_notes=table_notes,
        data_source_label="source_sqlserver_operation_sc_gd",
    )


class GuangdongOpsSQLQueryTool(ExecuteOpsSQLQueryTool):
    """广东源库直查工具：在通用执行外补充 ops_source_query_* 结构化事件。

    事件字段（直查改造 6.8）：表名、耗时、行数、是否命中上限；查询失败显式
    记 failed（不区分场景改写语义，超时/网络/权限统一带原始错误文本）。
    日志不含凭据与完整表单正文。
    """

    async def execute(
        self,
        context: Optional[Any] = None,
        describe_table: Optional[str] = None,
        sql: Optional[str] = None,
        database: Optional[str] = None,
        limit: Optional[int] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        sql_tables = []
        if sql:
            try:
                sql_tables = [
                    str(t).split(".")[-1].upper()
                    for t in self.sql_validator.extract_tables(sql)
                ]
            except Exception:  # noqa: BLE001
                sql_tables = []
        logger.info(
            "ops_source_query_started",
            tool=self.tool_name,
            tables=sql_tables,
            describe_table=describe_table,
        )
        try:
            result = await super().execute(
                context=context, describe_table=describe_table, sql=sql,
                database=database, limit=limit, **kwargs,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "ops_source_query_failed",
                tool=self.tool_name,
                tables=sql_tables,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                error=str(exc)[:300],
            )
            raise
        metadata = result.get("metadata") or {}
        payload = {
            "tool": self.tool_name,
            "tables": sql_tables,
            "describe_table": describe_table,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "row_count": metadata.get("row_count", result.get("count")),
            "truncated": metadata.get("truncated"),
            "coverage_status": metadata.get("coverage_status"),
            "success": result.get("success"),
        }
        if result.get("success"):
            logger.info("ops_source_query_finished", **payload)
        else:
            logger.warning(
                "ops_source_query_failed",
                **payload,
                error=str(result.get("summary", ""))[:300],
            )
        return result

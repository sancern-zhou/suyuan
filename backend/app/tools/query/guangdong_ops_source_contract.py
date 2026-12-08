# -*- coding: utf-8 -*-
"""广东 execute_ops_sql_query 项目契约：由 data-ops 访问策略派生（直查改造 6.2）。

单一来源：projects/guangdong/data-ops/sync/generated/access_policy.json
（gen_access_policy.py 编译产物，已提交 git；dq_check 做编译漂移检测）。
本模块只做适配，不维护第二份表清单：

  - 白名单 = policy 的 source_query_whitelist（source_only + hybrid 表的源库原名）
    ∪ 源库原生长尾表与业务字典表（未纳入同步契约、无策略条目）；
  - 表目录（table_guides / table_groups）：每张表的中文名与分组，供
    describe_table='tables' 一次取全（表名 + 中文名），模型不再按命名惯例猜表名；
  - describe_table 表级业务说明 = 策略类别模板 + 粒度 + 业务键 + 时间字段 + 登记注记；
  - schema_description 只写路由与红线，表清单不内联工具描述。

广东表清单与业务说明只放本项目路径；共享 ExecuteOpsSQLQueryTool 仅提供
通用加载/校验机制（OpsSQLContract 注入）。
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List, Optional, Tuple

import structlog

from app.tools.query.execute_sql_query.tool import ExecuteOpsSQLQueryTool, OpsSQLContract
from app.tools.query.guangdong_ops_source_catalog import OpsSourceCatalog
from app.utils.path_config import resolve_agent_path

logger = structlog.get_logger()

POLICY_PATH = resolve_agent_path(
    "projects/guangdong/data-ops/sync/generated/access_policy.json"
)

# 源库原生长尾表（未纳入 data-ops 同步契约、无策略条目）：表名 -> (中文名, 表级业务说明)。
# 中文名必填：describe_table='tables' 的表目录与未知表名提示都以它为准。
EXTRA_TABLES: Dict[str, Tuple[str, str]] = {
    "wfl_workflow": ("工单流程定义", "工作流程定义（WORKFLOWID）；工单流程节点归属解析。"),
    "wfl_task": ("流程任务节点定义", "任务节点定义（STARTTASKID）；流程步骤名称解析。"),
    "base_department_station": ("部门-站点关联", "部门-站点关联。"),
    "BSD_STATION": ("站点基础信息（BSD 档案视图）", "站点基础信息（源系统另一站点档案视图）。"),
    "qa_appraisalcalibrationlog": ("评价校准操作日志", "质控-评价校准操作日志。"),
    "qa_appraisalcalibrationmanagem": ("评价校准管理", "质控-评价校准管理。"),
    "qa_calibrationpass": ("校准通过记录", "质控-校准通过记录。"),
    "qa_ozonecalibration": ("臭氧校准记录", "质控-臭氧校准记录。"),
    "qa_ozonetransfer": ("臭氧传递记录", "质控-臭氧传递记录。"),
    "qa_standardmateriallog": ("标准物质日志", "质控-标准物质日志。"),
    "qa_standardmaterialstorage": ("标准物质库存/存储", "质控-标准物质库存/存储。"),
}

# 业务字典表：平台自维护的纯参考数据。开放给模型自助检索——表单类型的中文名在
# RF_RULEITEM / Sup_RF_RULEITEM，工单类型/状态、设备类型、整改结果等代码值在
# SYS_DATADICTIONARY(+ITEMS)；"先查字典再查数据"让业务词 → 表单类型/代码的映射
# 不再依赖模型逐表试探（2026-12-08 运维语义治理）。
SOURCE_DICTIONARY_TABLES: Dict[str, Tuple[str, str]] = {
    "RF_RULEITEM": (
        "主网表单类型字典",
        "一行 = 一种主网表单类型：RULEITEMTAG（表单类型标签，即工单/任务表 RuleItemTag 的取值）"
        "↔ RULEITEMNAME（中文表单名）↔ POLLUTANTTYPE（监测项目）。"
        "按中文表单名检索：WHERE RULEITEMNAME LIKE N'%关键词%'。",
    ),
    "Sup_RF_RULEITEM": (
        "组分网表单类型字典",
        "一行 = 一种组分网表单类型：RULEITEMTAG ↔ RULEITEMNAME ↔ POLLUTANTTYPE。"
        "多数表单类型没有同名物理表，数据在 Sup_RF_Common 按 RuleItemTag 区分；"
        "查到标签后用 describe_table='<标签>' 取承载表与过滤条件。"
        "按中文表单名检索：WHERE RULEITEMNAME LIKE N'%关键词%'。",
    ),
    "SYS_DATADICTIONARY": (
        "系统代码字典目录",
        "一行 = 一个代码字典：DICTIONARYCODE（如 WorkingOrderType 工单类型、WorkingOrderStatus 工单状态、"
        "DeviceType 设备类型、ConfigDataStatus 整改结果、TaskCycle 任务周期）↔ DICTIONARYNAME；"
        "字典项在 SYS_DATADICTIONARYITEMS，按 DICTIONARYID 关联。",
    ),
    "SYS_DATADICTIONARYITEMS": (
        "系统代码字典项",
        "一行 = 一个代码值：DICTIONARYITEMCODE（业务表里代码列的取值）↔ DICTIONARYITEMTEXT（中文）；"
        "DICTIONARYID 关联 SYS_DATADICTIONARY。写代码值的中文名时用它查询，不要凭记忆翻译。"
        "示例：SELECT i.DICTIONARYITEMCODE, i.DICTIONARYITEMTEXT FROM dbo.[SYS_DATADICTIONARYITEMS] i "
        "JOIN dbo.[SYS_DATADICTIONARY] d ON d.DICTIONARYID = i.DICTIONARYID WHERE d.DICTIONARYCODE = 'WorkingOrderStatus'。",
    ),
}

# 源库已不存在的白名单名（2026-12-08 实测：INFORMATION_SCHEMA.TABLES 查无此对象，
# 203 张白名单里恰好只缺这 5 个）。留在白名单里只会让模型撞上"表名无效"，构建契约时
# 剔除并打启动告警；源库恢复或确认下线后在此增删。
SOURCE_ABSENT_TABLES: Dict[str, str] = {
    "Sup_RF_ConversionRate_NOy": "NOy 转化率记录",
    "Sup_RF_MonthDeviceMaintain_NOy": "NOy 分析仪月维护记录",
    "base_station_sup": "组分站站点基础信息；站点档案用 BSD_STATION",
    "base_user_station": "用户-站点关联",
    "base_contract_station": "合同-站点关联",
}

# 表目录的分组与顺序：显式成员集合优先，其余按类别/表名前缀归组。
_INDEX_GROUPS: List[Tuple[str, frozenset]] = [
    ("工单·流程·任务项·附件", frozenset({
        "working_orders", "working_order_details", "wo_commonfile_links", "wo_commonfile",
        "mtc_ordertaskitem", "sup_mtc_taskitem", "wfl_workflow", "wfl_task",
    })),    ("告警·设备日志", frozenset({"alm_alarm", "log_device", "sup_devicelog"})),
    ("站点·设备·组织台账", frozenset({
        "base_station", "bsd_station", "base_department_station", "sys_departmentstation",
        "base_device", "sup_device", "sup_devicemodel", "sup_contractsetting", "sup_referencematerial",
    })),
    ("巡检计划·任务·表单周期计划", frozenset({
        "pw_task", "pw_taskitem", "pw_unitplan", "sup_pw_task", "sup_pw_taskitem",
        "sup_devicedaycheck", "rf_ruleitemtask", "sup_rf_ruleitemtask",
    })),
    ("组分网通用表单宽表", frozenset({"sup_rf_common"})),
    ("组分网质控数据", frozenset({
        "sup_nmhc_curveverificationpoint", "sup_nmhc_systemblank",
        "sup_vocs_curveverificationpoint", "sup_vocs_internalstandard", "sup_vocs_systemblank",
        "sup_rf_nmhc_qualitycontroldatadetail", "sup_rf_vocqualitycontroldatadetail",
        "sup_rf_watersolubleionsblankcheck", "sup_rf_watersolubleionscalibration",
        "sup_rf_watersolubleionssinglecheck",
    })),
    ("现场检查·评分·整改", frozenset({
        "rf_sec_inspection", "rf_sec_instrumentrecord", "rf_sec_monitoringcheck",
        "sec_checkscore", "sec_checkscore_sx", "sec_checkscore_sxnew", "sec_flightcheck",
        "sec_scoresheet", "sec_configdata", "sup_scoresheet", "sup_sec_configdata",
    })),
    ("停运·停电报告", frozenset({
        "sec_blackoutreport", "sec_blackoutreportdetail", "sec_blackoutreporttimespan",
        "sec_qcblackout", "sup_powerfailurereport", "sup_powerfailurereportdetail", "qul_qualitydate",
    })),
    ("校准·标准物质管理", frozenset({
        "qa_appraisalcalibrationlog", "qa_appraisalcalibrationmanagem", "qa_calibrationpass",
        "qa_ozonecalibration", "qa_ozonetransfer", "qa_standardmateriallog", "qa_standardmaterialstorage",
    })),
    ("报告·有效率·比对", frozenset({
        "sup_monthreport", "sup_quarterlyreportupload", "sup_effectrate",
        "drt_beta", "drt_gasanalyzer", "drt_gasanalyzer_fiveparameters", "drt_gasanalyzer_nox", "drt_teom",
    })),
    ("业务字典", frozenset({
        "rf_ruleitem", "sup_rf_ruleitem", "sys_datadictionary", "sys_datadictionaryitems",
    })),
]
_INDEX_PREFIX_GROUPS: List[Tuple[str, Tuple[str, ...]]] = [
    ("主网表单·周检/双周/巡查", ("rf_w_", "rf_tw_", "rf_bcmonitorinspection", "rf_pm1monitorinspection")),
    ("主网表单·月检", ("rf_m_",)),
    ("主网表单·季检/半年/年度/海盐", ("rf_q_", "rf_hy_", "rf_y_")),
]
_SUP_FORM_GROUP = "组分网表单（专用分表）"
_FALLBACK_GROUP = "其他"


def _index_group(name: str, category: Optional[str]) -> str:
    low = name.lower()
    for label, members in _INDEX_GROUPS:
        if low in members:
            return label
    for label, prefixes in _INDEX_PREFIX_GROUPS:
        if low.startswith(prefixes):
            return label
    if low.startswith("sup_") and category in ("form_sup", "form"):
        return _SUP_FORM_GROUP
    return _FALLBACK_GROUP


def build_table_groups(allowed: List[str], categories: Dict[str, Optional[str]]) -> Dict[str, List[str]]:
    """表目录分组：按 _INDEX_GROUPS / 前缀规则的声明顺序输出，未归组的进"其他"。"""
    buckets: Dict[str, List[str]] = {}
    for name in allowed:
        buckets.setdefault(_index_group(name, categories.get(name.lower())), []).append(name)
    ordered = [label for label, _ in _INDEX_GROUPS] + [label for label, _ in _INDEX_PREFIX_GROUPS]
    ordered.append(_SUP_FORM_GROUP)
    return {label: buckets[label] for label in ordered + [_FALLBACK_GROUP] if label in buckets}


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
    network = "组分网" if _source_name(str(entry.get("source_table") or "")).lower().startswith("sup_") else "主网"
    grain = str(entry.get("grain") or "").rstrip("。")
    parts: List[str] = []
    if policy == "hybrid":
        parts.append(
            "本地副本仅为派生分析宽表的同步依赖；字段级证据与实时状态核对以本源库为准，"
            "历史查询不受本地今年窗口限制"
        )
    elif policy == "source_only":
        parts.append("原始事实唯一事实源（本地副本已按访问策略停更）")
    if category in ("form_sup", "form", "form_mainnet"):
        # 表单类不写"表名 = 含义"：以粒度说明一行是什么
        parts.append(f"{network}表单，{grain or '一行 = 一次表单提交'}")
    else:
        if policy == "source_only" and category in ("qc_mainnet", "qc_sup"):
            parts.append("质控记录")
        if grain:
            parts.append(f"粒度：{grain}")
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


def build_guangdong_ops_contract() -> OpsSQLContract:
    """构建广东源库直查契约（供 ExecuteOpsSQLQueryTool(contract=...) 注入）。

    共享工具类与契约结构在模块顶部导入（共享模块不回导本模块，无循环依赖）。
    """

    policy = _load_policy()
    tables = policy.get("tables", {})

    allowed: List[str] = []
    table_notes: Dict[str, str] = {}
    table_guides: Dict[str, str] = {}
    categories: Dict[str, Optional[str]] = {}
    seen: set[str] = set()

    def register(name: str, name_cn: str, note: str, category: Optional[str] = None) -> None:
        allowed.append(name)
        table_guides[name.lower()] = name_cn
        categories[name.lower()] = category
        if note:
            table_notes[name.lower()] = note
        seen.add(name.lower())

    absent_lower = {name.lower() for name in SOURCE_ABSENT_TABLES}
    dropped: List[str] = []
    for ods_name in policy.get("source_query_whitelist", []):
        entry = tables.get(ods_name)
        if not entry:
            continue
        name = _source_name(entry.get("source_table") or ods_name)
        if name.lower() in seen:
            continue
        if name.lower() in absent_lower:
            dropped.append(name)
            continue
        name_cn = str(entry.get("name_cn") or "").strip()
        if not name_cn:
            # gen_access_policy.py 的 R6 已守门；这里兜住策略文件被手改的情况，不在启动后静默留空
            raise ValueError(f"源库白名单表 {name} 缺中文名 name_cn（access_policy.json）")
        register(name, name_cn, _policy_note(entry), entry.get("category"))
    if dropped:
        logger.warning(
            "ops_source_absent_tables_dropped",
            tables=dropped,
            reason="源库已无此对象，白名单剔除以免模型撞上表名无效",
        )

    for name, (name_cn, note) in {**EXTRA_TABLES, **SOURCE_DICTIONARY_TABLES}.items():
        if name.lower() not in seen:
            register(name, name_cn, note)

    ops_database = "Operation_SC_GD"
    schema_description = (
        f"广东运维源库（{ops_database}）受控直查工具：原始表单/质控/工单流程与附件的"
        "字段级证据、实时状态核对、以及本地窗口之前的原始历史，均以本源库为唯一事实源。"
        "二选一：describe_table 或 sql；只能查询白名单表。"
        "【取数前固定两步】① describe_table='tables' 一次取全部白名单表目录（表名+中文名，按类别分组），"
        "按业务含义在目录里定位表，不要按命名惯例猜表名；"
        "② describe_table='表名' 取字段结构与业务说明（含业务键、时间字段、查询红线）后再写 SQL。"
        "【表单类型≠表名】运维记录多是“工单里的表单”，表单类型标签 RuleItemTag 通常不是物理表："
        "多数表单的数据集中存在通用宽表里按 RuleItemTag 区分。"
        "不确定某类表单存在哪张表时，直接 describe_table='<RuleItemTag 或中文表单名>'，"
        "返回中文名、承载表、过滤条件与可直接执行的 SQL；"
        "describe_table='forms' 列出没有同名物理表的全部表单类型。"
        "源库取证方法不熟时，先 view_skill('源库表单取证') 再动手。"
        "【先查字典再查数据】表单类型的中文名在 RF_RULEITEM / Sup_RF_RULEITEM"
        "（RULEITEMNAME LIKE N'%关键词%'），工单类型/状态、设备类型、整改结果等代码值的中文在 "
        "SYS_DATADICTIONARY + SYS_DATADICTIONARYITEMS（按 DICTIONARYID 关联）；"
        "业务词找不到对应的表、或看不懂代码值时先查字典，不要逐表试探，也不要凭记忆翻译代码值。"
        "禁止通过 information_schema.tables/columns 等元数据表做表名发现式查询。"
        "硬约束：只允许 SELECT；禁止 DROP/DELETE/INSERT/UPDATE；最大返回 1000 行，"
        "命中上限时结果标记 truncated 并必须分页/分批或加业务键、时间范围缩小范围，"
        "不得当作完整结果使用。查询失败是显式错误：网络/权限/超时/表结构错误必须如实报告，"
        "禁止改查本地副本兜底，禁止把查询失败解释成'无表单'或'无异常'。"
        "工单类查询优先按 workingordercode 等业务键过滤，表单类按 RuleItemTag + 工单号/站点/设备过滤，"
        "避免大范围无过滤 SELECT。"
        "SQL Server 语法：中文字符串必须加 N 前缀（如 N'完成'）；分页用 TOP，不支持 LIMIT；不允许 SQL 注释。"
        "标准指标统计优先走本地语义层（execute_guangdong_mart_sql / guangdong_query_metrics），"
        "本工具用于原始事实与字段级取证，不做口径加工。"
        f"database 默认为源运维库名（{ops_database}）。"
    )

    return OpsSQLContract(
        allowed_tables=allowed,
        schema_description=schema_description,
        table_notes=table_notes,
        table_guides=table_guides,
        table_groups=build_table_groups(allowed, categories),
        data_source_label="source_sqlserver_operation_sc_gd",
    )


class GuangdongOpsSQLQueryTool(ExecuteOpsSQLQueryTool):
    """广东源库直查工具：表单类型目录解析 + ops_source_query_* 结构化事件。

    describe_table 入参先经 OpsSourceCatalog 解析（物理表名大小写归一、RuleItemTag/中文
    表单名 → 承载表与过滤条件、'forms' 表单类型目录），物理表仍走共享 describe 并增补
    表单语义；sql 里把表单类型标签当表名时直接给出承载表改写提示。

    事件字段（直查改造 6.8）：表名、耗时、行数、是否命中上限；查询失败显式
    记 failed（不区分场景改写语义，超时/网络/权限统一带原始错误文本）。
    日志不含凭据与完整表单正文。
    """

    def __init__(self, contract: Optional[OpsSQLContract] = None):
        super().__init__(contract=contract)
        self._catalog = OpsSourceCatalog(self._contract, self._run_catalog_query)
        describe = self.function_schema["parameters"]["properties"]["describe_table"]
        describe["description"] += self._catalog.describe_param_hint()

    def _run_catalog_query(self, sql: str) -> list:
        """目录的源库取数（同步方法；只经 OpsSourceCatalog 在线程内调用）。"""
        return self._execute_query(sql, self.default_database)

    # -- describe_table 入参解析 -------------------------------------------------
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
        sql_tables = self._sql_tables(sql)
        logger.info(
            "ops_source_query_started",
            tool=self.tool_name,
            tables=sql_tables,
            describe_table=describe_table,
        )
        resolved_table: Optional[str] = None
        if describe_table and not sql and (database is None or database in self.allowed_databases):
            kind, payload = await asyncio.to_thread(self._catalog.resolve, describe_table)
            if kind == "form":
                matched_text = describe_table if payload[1] == "name" else None
                result = await asyncio.to_thread(self._catalog.form_route, payload[0], matched_text)
                return self._emit("form_route", describe_table, sql_tables, started, result)
            if kind == "forms":
                result = await asyncio.to_thread(self._catalog.forms_index)
                return self._emit("form_index", describe_table, sql_tables, started, result)
            if kind == "candidates":
                result = self._catalog.candidate_result(describe_table, payload)
                return self._emit("name_candidates", describe_table, sql_tables, started, result)
            if kind == "table":
                describe_table = payload
                resolved_table = payload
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
                describe_table=describe_table,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                error=str(exc)[:300],
            )
            raise
        if resolved_table is not None and result.get("success"):
            result = await asyncio.to_thread(self._catalog.augment_table_describe, resolved_table, result)
        return self._emit(None, describe_table, sql_tables, started, result)

    def _sql_tables(self, sql: Optional[str]) -> List[str]:
        if not sql:
            return []
        try:
            return [str(t).split(".")[-1].upper() for t in self.sql_validator.extract_tables(sql)]
        except Exception:  # noqa: BLE001
            return []

    def _emit(
        self,
        mode: Optional[str],
        describe_table: Optional[str],
        sql_tables: List[str],
        started: float,
        result: Dict[str, Any],
    ) -> Dict[str, Any]:
        metadata = result.get("metadata") or {}
        payload = {
            "tool": self.tool_name,
            "tables": sql_tables,
            "describe_table": describe_table,
            "describe_mode": mode or result.get("mode") or ("table" if describe_table and result.get("success") else None),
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

    # -- 非白名单表名的自愈提示 ---------------------------------------------------
    def _disallowed_table_hint(self, sql: str) -> str:
        """SQL 引用非白名单表：表单类型标签直接给承载表改写，其余给相近表/表单类型并指向目录。"""
        parts = []
        for table in self.sql_validator.disallowed_tables(sql):
            kind, payload = self._catalog.resolve(table)
            if kind == "form":
                parts.append(self._catalog.sql_form_hint(payload[0]))
            elif kind == "candidates":
                parts.append(self._catalog.candidate_result(table, payload)["summary"])
            else:
                parts.append(self._unknown_table_summary(table))
        return " ".join(parts)

    def _unknown_table_summary(self, table_name: str) -> str:
        """未知表名：源库已剔除的表说明原因；其余补相近表单类型与字典检索指引。"""
        bare = str(table_name or "").split(".")[-1].strip().strip("[]").lower()
        for name, description in SOURCE_ABSENT_TABLES.items():
            if name.lower() == bare:
                return f"表 '{table_name}' 已不在白名单中：源库已无此对象（{description}），不要重试这个表名。"
        close_forms = self._catalog.close_forms(table_name)
        return (
            super()._unknown_table_summary(table_name)
            + (
                " 相近的表单类型（RuleItemTag=中文名）：" + "、".join(close_forms)
                + "——表单类型不是物理表，用 describe_table='等号左侧的标签' 取承载表与过滤条件。"
                if close_forms else ""
            )
            + self._catalog.keyword_search_hint()
        )

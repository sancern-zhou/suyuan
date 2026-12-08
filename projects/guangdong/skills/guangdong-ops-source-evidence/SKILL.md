---
name: 源库表单取证
description: 广东运维源库（Operation_SC_GD）取原始表单证据的方法：表目录 → 表单类型（RuleItemTag）→ 承载表与过滤条件 → 列语义 → 周期计划表定位"最近一次"。原始表单/质控/字段级取证问题在语义层找不到答案时查看本技能。
aliases:
  - 源库取证
  - 原始表单取证
  - 表单类型取证
required_tools:
  - execute_ops_sql_query
---

# 源库表单取证

语义层（Cube / mart）只覆盖统计口径；"某站某设备某次记录"的字段级证据在源库。
工具描述给路由，本技能给方法与业务词映射。

## 固定三步

1. **取目录，不猜表名**：`describe_table='tables'` 一次取全部白名单表（表名=中文名，按类别分组）；
   `describe_table='forms'` 列出没有同名物理表的全部表单类型（按承载表分组）。
2. **业务词 → 表单类型 → 承载表**：运维记录多是"工单里的表单"，表单类型标签 RuleItemTag 通常不是物理表。
   `describe_table='<RuleItemTag 或中文表单名>'` 直接返回中文名、承载表、过滤条件、SQL 模板与已知列语义。
   承载只有四种形态：同名专用分表；按监测项目分表（`<标签>_<CO/NOX/…>`）；通用宽表 `Sup_RF_Common`
   （必须带 `RuleItemTag='…'` 过滤，题目项列 StringN/Bool_N/TimeN/RemarkN 含义随表单类型变化，
   已确认列语义见结果里的 column_labels_confirmed）；共用分表（多个表单类型共用，按 RuleItemTag 或
   FormType 区分——以工具返回为准，不要按命名惯例猜）。
3. **"最近一次/下一次"用周期计划表**：`Sup_RF_RuleItemTask`（组分网，设备级，按 DeviceId）
   与 `RF_RuleItemTask`（主网，站点级，按 StationId）一行给出本周期与上一周期的工单号、日期与
   下次计划日期（CurrentOrderCode / PrevOrderCode / NextDate）；表单内容按该工单号回查承载表。

## 字典表（业务词查不到就先查字典）

- 表单类型中文名：`RF_RULEITEM`（主网）/ `Sup_RF_RULEITEM`（组分网），
  `WHERE RULEITEMNAME LIKE N'%关键词%'`；同一标签按监测项目有多个中文名
  （如 PDLI 年度检定一个标签对应几十种仪器的名称）。
- 代码值中文（工单类型/状态、设备类型、整改结果、任务周期等）：
  `SYS_DATADICTIONARY`（DICTIONARYCODE → DICTIONARYNAME）+ `SYS_DATADICTIONARYITEMS`
  （按 DICTIONARYID 关联），不要凭记忆翻译代码值。

## 常见业务词映射（12-07 莲花山案例沉淀，待业务确认）

- "管路清洗 / 采样管路保养" → 季度《站点设备清洁记录表》`rf_q_stationdeviceclean`
  （表单类型 RF_Q_StationDeviceClean，周期计划在 RF_RuleItemTask 按 StationId 查）；
- 仪器"半年维护 / 年度检定" → 通用宽表 `Sup_RF_Common` 里的对应表单类型
  （如 `Sup_RF_HY_NMHCMaintenanceRecord`=甲烷/非甲烷总烃分析仪半年维护记录），
  用 `describe_table='forms'` 按仪器名（NMHC / CO2 / O3 / PANs…）浏览；
- "验收 / 比对" → `RF_M_ManualComparison(Detail)`、`rf_q_*` 多点/精密度系列表。

## 红线

- 只允许 SELECT；最大 1000 行，命中上限必须分批或加业务键；查询失败如实报告，
  禁止改查本地副本兜底；结论必须落到 RuleItemTag、工单号与查询时间点。

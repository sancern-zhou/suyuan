---
name: guangdong-ops-metrics-answers
description: 用语义层受限聚合回答广东工单、告警、巡检、设备与绩效指标问题，包括口径声明、成员选择、分组过滤和结果交付；例行工单审核成效（审核工单/疑似异常工单/问题线索/覆盖率，累计与按月）用确定性汇总工具与 RoutineAuditEffectiveness 语义 Cube 查询。
plugin: guangdong_ops_metrics
required_tools:
  - query_guangdong_ops_metrics
  - query_guangdong_routine_audit_effectiveness
aliases:
  - 工单完成率
  - 运维指标统计
  - 工单审核问题数
  - 审核成效
---

# 广东运维指标问答

先用目录确定成员，再查询：口径和成员都集中在语义层，自己拼 SQL 或按字面猜字段会绕开口径约束。

1. `describe_cube='cubes'` 看可查 Cube；`describe_cube='<Cube名>'` 取该 Cube 的可查度量、维度、时间维度、口径限制与取值字典路径。工单类型和状态的代码与中文对照，按返回的 `value_dictionary` 路径用 `read_file` 读取，不要凭记忆写代码值。
2. 查询时 `measures`、`dimensions`、`time_dimension`、`filters`、`order` 只能用目录里列出的成员，且同属一个 Cube。排序方向只有 asc/desc。成员被拒时按提示改选可查成员；需要人员、金额或单据明细时委派 `gd_ops_data_*` 专业节点，不要换工具绕过限制。
3. 工单结论必须声明类型与状态口径：全类型工单量含作废单；完成率分母含作废；超期率只评估有计划完成时间的单，例行单超期以源系统超时标记 `orderOvertime` 为准；响应类指标只对故障单（Fault/SupFault）可评估；30 天重复故障率也只在故障单口径下有意义。
4. 告警通知是流水，没有处理闭环状态，不能输出未处理率或处理时长；当前告警态势只是推送范围内的快照，“未推送”不等于“无告警”。巡检最近一两天的未完成可能是尚未到完成时点。绩效得分是平台口径原值，不重算。
5. 数据窗口是今年窗口加持续增量，窗口前的历史不可查；实时在办状态不属于本工具。每次答复带上返回的 `data_as_of`、质量状态和适用范围；质量状态为降级或阻断时，先说明再引用数字。
6. 结果超过 24 行会给出完整数据的 `file_path`，可据此交付或用 `execute_echarts_python`（对话交互图）/`execute_python`（静态报告图）画图，以本轮可用工具为准；图里写清指标口径与时段。例行或故障工单审核、跨域风险核验属于专业任务：单域审核委派 `ops`，需要独立证据分支或先后依赖时才组织 DAG。

## 审核成效指标：例行工单用确定性汇总，语义 Cube 提供批次口径

“例行工单审核审了多少单、疑似异常多少单、识别多少条问题线索、覆盖率多少、按月多少”直接调用确定性汇总工具 `query_guangdong_routine_audit_effectiveness`（参数：`start_date`/`end_date` 按审核窗口起始日期过滤，`granularity=cumulative|monthly`，`audit_line=all|regular|sup`）。它读取 `scheduled_task_results.metrics.ops_audit_run_rules` 并确定性执行下列口径，结果直接可引用，**不要自己再取原始 metrics 手算或读问题清单重算**。

- **统计什么**：审核工单数按有效整批的 `order_count`、疑似异常工单数按 `affected_order_count`，累计/按月按业务键（工单号）去重；识别问题线索数用归并后 `report_issue_count` 求和。`final_issue_count` 是规则全部命中数，`reportable_issue_count` 是归并前条数，都不能当“识别问题线索数”报。**审核工单数是已出正式报告批次的工单数**（2026-12-27 确认）：未出正式报告或执行失败/超时的批次整体不计入，也不代表这些工单没有审核。
- **仅例行两线**：常规站 `gd_routine_work_order_audit`（主网六类例行工单）与组分站 `gd_sup_station_work_order_audit`（组分网两类且限 10 家运维单位），可分开或合计；故障工单审核、视觉专项审核、其他项目/用户任务不纳入。工具只在广东部署项目且核实两任务为项目系统公共任务时取数；按真实模型经 `conversation_catalog` 核实执行会话归属为 `system`，无法核实时明确失败或记缺口，不得绕过。
- **怎么取批次**：排除执行失败；`report_ready` 非明确 true（false/缺失/非法）的记录在排名前排除并记缺口，未就绪的新轮不能覆盖同窗口旧的就绪整批，仅存在未就绪/缺字段记录时返回零行 + 缺口（不是 0 单或完整）。同一任务线×同一审核窗口只在有效整批（`report_ready=true`、完整工单类型数、无单号过滤且指标不自相矛盾）中按 `completed_at` 取最后一轮，局部复查（类型子集/指定单号）不覆盖整批。审核窗口被更晚完成的有效整批完全包含的批次（如同一周先按整周、后按月末扩展窗口重跑）已被覆盖，不重复计入，`metadata.superseded` 列出被覆盖的批次。
- **缺口怎么读**：返回 `status=partial` 时必须把 `metadata.gaps` 和 summary 中的缺口说明写进答复。常见缺口：窗口重叠且重叠批次的工单明细缺失或与指标数量不一致，无法按业务键去重（相关数值返回 `null`）；`overlap_issue_sum`（互不包含的重叠窗口，问题线索按批次相加，重叠区间可能重复计入）；明细缺失或数量不一致（无重叠时保留 metrics 合计并标注未能按业务键核验）；覆盖状态非 complete（`coverage_status` 非空且非 complete 时数字可能偏低；为空不代表有缺口）；`report_not_ready` / `missing_report_ready`（未就绪或缺字段执行不计入，不能报 0 或完整）；`invalid_metrics`（指标缺失或自相矛盾，如问题工单数大于审核工单数）；`missing_session_owner`（会话归属无法核实）。`metadata.excluded` 的排除计数和缺口只统计查询日期范围与任务线内的记录；给了日期范围时，没有审核窗口的记录（执行失败、缺指标）不计入。
- **覆盖率**：`coverage = 已审工单数 / 同范围独立应审工单数 × 100`，分母来自工单宽表同范围独立统计（状态 Finish/Doing/Wait、不含作废；组分站限 10 家运维单位）；分母缺失或为 0 时覆盖率返回 `null` 且不可计算，必须说明原因，不能报 0%。分母按当前台账解析站点归属，站点改隶后可能窄于审核时范围；超过 100% 时记 `coverage_over_100` 缺口，说明原因，不要当成真实覆盖率引用。
- **状态区分**：`empty` 是当前条件匹配 0 个有效整批（零行）；`success` 可以包含统计值为 0 的有效行（零值）；`partial` 表示已返回可用结果但存在上述缺口；`failed` 表示参数无效或数据源失败、未得到结果。`start_date`/`end_date` 过滤的是审核窗口起始日期（工单创建时间下界），不是执行时间。
- **语义 Cube（批次口径）**：需要按审核线/月份/窗口/覆盖状态等维度直接聚合时，可用 `query_guangdong_ops_metrics` 查 `RoutineAuditEffectiveness`（先 `describe_cube='RoutineAuditEffectiveness'`）。它由 `scheduled_task_results.metrics.ops_audit_run_rules` 按同一整批规则物化（仅 `report_ready=true`，会话归属经 `conversation_catalog.owner_user_id='system'` 核实；源表无 project_id/owner_user_id 列，项目隔离依赖广东专属 mart schema 与项目任务 ID），一行=一个有效整批；`identifiedIssueCount`=归并后报告问题数，`coverageRate` 分母为 0/NULL 时不可计算，`overlapGap=true` 的批次需要按业务键去重，严格累计/缺口解释优先用上面的确定性汇总工具。
- 需要查看逐次执行的原始 `metrics`（例如排障、核对被排除的局部复查或失败明细）才用 `query_scheduled_task_results(task_id=..., compact=true)`；不要用它替代上述汇总口径重算。

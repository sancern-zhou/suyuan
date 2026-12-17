---
name: guangdong-ops-metrics-answers
description: 用语义层受限聚合回答广东工单、告警、巡检、设备与绩效指标问题，包括口径声明、成员选择、分组过滤和结果交付；工单审核历次识别了多少问题等审核产出指标也在这里（查定时任务结果层）。
plugin: guangdong_ops_metrics
required_tools:
  - query_guangdong_ops_metrics
aliases:
  - 工单完成率
  - 运维指标统计
  - 工单审核问题数
---

# 广东运维指标问答

先用目录确定成员，再查询：口径和成员都集中在语义层，自己拼 SQL 或按字面猜字段会绕开口径约束。

1. `describe_cube='cubes'` 看可查 Cube；`describe_cube='<Cube名>'` 取该 Cube 的可查度量、维度、时间维度、口径限制与取值字典路径。工单类型和状态的代码与中文对照，按返回的 `value_dictionary` 路径用 `read_file` 读取，不要凭记忆写代码值。
2. 查询时 `measures`、`dimensions`、`time_dimension`、`filters`、`order` 只能用目录里列出的成员，且同属一个 Cube。排序方向只有 asc/desc。成员被拒时按提示改选可查成员；需要人员、金额或单据明细时委派 `gd_ops_data_*` 专业节点，不要换工具绕过限制。
3. 工单结论必须声明类型与状态口径：全类型工单量含作废单；完成率分母含作废；超期率只评估有计划完成时间的单，例行单超期以源系统超时标记 `orderOvertime` 为准；响应类指标只对故障单（Fault/SupFault）可评估；30 天重复故障率也只在故障单口径下有意义。
4. 告警通知是流水，没有处理闭环状态，不能输出未处理率或处理时长；当前告警态势只是推送范围内的快照，“未推送”不等于“无告警”。巡检最近一两天的未完成可能是尚未到完成时点。绩效得分是平台口径原值，不重算。
5. 数据窗口是今年窗口加持续增量，窗口前的历史不可查；实时在办状态不属于本工具。每次答复带上返回的 `data_as_of`、质量状态和适用范围；质量状态为降级或阻断时，先说明再引用数字。
6. 结果超过 24 行会给出完整数据的 `file_path`，可据此交付或用 `execute_echarts_python`（对话交互图）/`execute_python`（静态报告图）画图，以本轮可用工具为准；图里写清指标口径与时段。例行或故障工单审核、跨域风险核验属于专业任务：单域审核委派 `ops`，需要独立证据分支或先后依赖时才组织 DAG。

## 审核产出指标：查定时任务结果层，不在语义层

“审核共识别多少条问题”“各月/各批次问题数”问的是**审核任务跑出来的结果**，不是工单源系统指标，`query_guangdong_ops_metrics` 查不到。上面第 6 条说的是去执行一次审核；这里是读取已有审核的产出。

用 `query_scheduled_task_results(task_id=..., compact=true)` 取每条执行记录的 `metrics.ops_audit_run_rules`，直接对这些数计算。不要取回结论正文逐条数，也不要去读问题清单或报告文件重算——结论首行写的“线索数”和报告口径不是同一个数。

**`metrics` 就是权威口径，取到即算完。** 这些数由审核工具在产出报告的同一步写入，与当时那份报告一一对应；`memory/ops/audit/ledger/metrics_history.jsonl`、`MEMORY.md`、`*_rule_summary.json`、问题清单文件都只是过程留痕或明细，口径各不相同，拿来和 `metrics` 对账只会得出互相矛盾的数。不要为“再确认一下”去 grep 源码、翻历史台账、搜文档里的季度口径或逐目录点开执行产物——那既不会更准，也要花掉几十轮。

- **统计什么**：达报告标准、最终列入报告的问题，即 `report_issue_count`。`final_issue_count` 是规则全部命中数，`reportable_issue_count` 是归并前条数，都不能当“识别问题数”报。
- **统计哪条线**：常规站（主网）`gd_routine_work_order_audit`、组分站 `gd_sup_station_work_order_audit`，分别统计再相加；故障工单审核是另一条线，不并入。
- **批次怎么分**：按 `audit_window_start` 分组（周一审上上周创建的工单，月末周自动扩展到月末）。
- **同一批次有多轮怎么去重**：既有整批重跑，也有只审部分单号/运维单位/工单类型的局部复核，后者不代表该批次总数。同一任务内 `order_type_count` 达到该任务最大值的轮次才是整批轮次（常规站 6 类、组分站 2 类）；每个批次只在整批轮次里按 `completed_at` 取最后一轮，再累加 `report_issue_count`。`has_order_code_filter=true` 是指定单号的复核，不计。
- **时间范围**：`start`/`end` 过滤的是**执行时间**，不是工单创建时间。批次在窗口结束后约两周才执行，用户说“第 4 季度”指工单创建季度时，要把 `start` 提前到季度起点之前，再按 `audit_window_start` 落在季度内挑批次。
- **答复要交代**：覆盖的窗口区间、各批次明细、`report_ready=false` 的批次（达标准但未出正式报告，仍计入并说明）、`coverage_status` 非 complete 的批次（取数有缺口，数字偏低；为空表示该轮未记录覆盖状态，不代表有缺口）。

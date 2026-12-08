---
name: gd-ops-audit-evaluation
description: 广东工单审核评测。冻结历史执行及证据，独立回查源库，按工单或 RF 字段核实误报漏报及原因，提交后台评分和候选规则实验。
aliases:
  - 工单审核评测
  - 审核规则评测
  - 审核基线对比
required_tools:
  - ops_audit_fetch_dataset
  - ops_audit_run_rules
  - ops_audit_inspect
  - gd_ops_audit_evaluation
---

# 广东工单审核评测

## 1. 选择审核执行并独立取证

- 用户给出历史任务时调用 `executions(task_id=...)` 查找已有原始快照。`gd_routine_work_order_audit` 为常规站周审，`gd_sup_station_work_order_audit` 为组分站周审。新审核从 `ops_audit_run_rules` 的 `original_snapshot_path` 取得输入。
- 调用 `freeze(audit_path=..., name=..., order_codes=...)` 冻结样本。没有原始快照的执行可按工具返回的 legacy 参数导入，历史配置缺失时只评历史清单。首次可省略 `order_codes`，查看 `read(dataset_id=...)` 返回的已报/未报工单分页目录，再选择有代表性的正负样本和未报样本。`datasets` 可查询已保存的版本，旧数据集用 `upgrade` 生成新结构，保留原版及旧标签待核实。
- `read(dataset_id=..., order_code=..., field=...)` 查看冻结工单、RF/SUP 表单、流程、设备及附件索引。字段支持如 `rf_forms.RF_W_GASEOUSCHECK_CO.0.GYCHECKVALUE` 的行级路径。
- 对需要独立回查的工单，调用 `verify(dataset_id=..., order_code=...)`，它按指定工单号读取当前源库并保存取证工件。使用 `read(..., verification_id=...)` 看对应现查字段。需要更多原始表单或业务口径时，读取 `guangdong-ops-source-evidence`，复用授权的源库 SQL 工具。原始快照为历史实验输入，现查记录为核验与漂移分析证据。
- `incomplete`、`failed`、`not_returned` 表示当前取证不足，应保留结论限制。记录集合按内容比较，设备和站点维度差异单列。附件索引支持核对文件存在性，附件内容判定需要真实原件及页码证据。
- 先根据原始事实与权威规范形成判断，再用 `read(..., field="original_audit")` 比较生产审核的最终问题清单和已保存的量程判定，分析差异。源执行轨迹用 `trace(dataset_id=...)` 按关联运行查看模型、状态、耗时、用量和调用 ID。

## 2. 选择评测对象和保存标签

`cases(dataset_id=..., order_code=..., stage=...)` 返回逐项案例 ID。

| stage | 判定对象 | 用法 |
| --- | --- | --- |
| `final_issue_list` | 最终审核清单中的工单、单条问题、规则或类别 | 查看任务已经交付的结果和漏项。使用对应 case_id。新增漏报时传 `scope="rule"`、`category=规则ID`，或 `scope="category"`、`category=问题类别`。 |
| `rf_weekly_range` | 工单 × 周检 RF 表 × 表单行 × 字段的量程超限 | 根据权威量程口径独立判断字段数值是否应判异常，然后做候选配置实验。 |

- `label(dataset_id=..., case_id=..., label="issue"/"no_issue"/"unknown", evidence=[...], standard_ref=..., note=..., cause=...)` 保存判定。证据路径带工单号前缀，如 `WO-1.rf_forms.RF_W_GASEOUSCHECK_CO.0.GYCHECKVALUE`。RF 字段标签须引用对应字段。
- `standard_ref` 填业务规则、文档及具体条款或仪器说明资料。`note` 写实际值、判据、事实与依据，不省略关键推导。`cause` 选择 `none`、`data_drift`、`data_missing`、`rule_scope`、`rule_implementation`、`semantic_decision`、`output_delivery`、`new_rule`、`evidence_missing` 或 `undetermined`。数据漂移归因须带 `verification_id` 与 `current_evidence`，并引用实际发生变化的同一业务事实。
- 缺证据或业务适用性仍有争议时标 `unknown`。现查值变更不能直接当作历史执行错误。每次标签修改使用返回的新 `dataset_id`，保持原版本可追溯。人工面板裁决与 Agent 核验标签分源统计，类别/工单级裁决保留原粒度。

## 3. 提交作业和候选实验

1. `score(dataset_id=...)` 提交历史最终清单评分作业。`run(dataset_id=..., variant="baseline")` 提交使用冻结配置的周检 RF 量程实验。基准和候选使用同一冻结数据集版本与执行代码。
2. 候选通过 `read(dataset_id=..., field="range_profiles")` 查看冻结配置。可用 `run(dataset_id=..., variant="candidate", profile_changes=[{"path":["co_weekly_check_profiles","RF_W_GASEOUSCHECK_CO","fields",0,"ranges","API","max"],"value":候选上限}])` 提交针对性修改。路径中的整数为数组下标，从冻结配置中核实其对应字段和品牌后填写。也可以提供完整 `profiles`。重放严格读取冻结数据，避免实时 SQL 及生产数据写入。
3. `jobs` 查询当前用户的评测作业，`job(job_id=...)` 查看排队、运行、完成、失败或取消及其尝试记录。提交成功返回 job_id，后台 worker 完成后才能读取 run_id。未完成时向用户如实反馈当前状态及 job_id，避免在对话中连续密集轮询。需要停止时使用 `cancel(job_id=...)`。
4. `result(run_id=..., order_code=...)` 查看版本清单、逐项评分与证据，支持分页。`compare(baseline_run_id=..., candidate_run_id=...)` 生成配对评测、覆盖变动及问题增减清单。`list` 查询当前 owner 可见的已完成比较。

## 4. 结果与优化建议

- 以事先固定案例集合为实验范围，配对指标只计算双方实际执行且有明确标签的案例。完整样本的未标注、未覆盖、失败单列，使用工具给出的 Precision、Recall、F1、分母及分源指标。`null` 表示分母为零。
- 历史最终清单分数评价任务交付，RF 字段实验评价确定性检查阶段。两阶段各自解释。组分站、附件及其他 RF 规则可开展取证和历史清单评价，目前候选实验覆盖主网周检量程超限。
- 重点检查 `lost_coverage`、`new_false_negatives`、`high_risk_new_false_negatives`、`review_blockers`。按案例 ID 下钻证据并明确变更影响。样本级修复需要人工复核并使用独立验证样本检验泛化效果。
- 优化建议写明业务证据、拟修改规则/字段、当前及候选配置、比较 ID 与待核验问题。通过现有规则维护和审批流程应用确认后的改动。

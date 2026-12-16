---
name: gd-ops-audit-evaluation
description: 广东工单审核评测。先用无标注诊断定位零产出规则、报了又清的量程口径与未覆盖品牌，再由待标注清单驱动标注；在冻结数据上做周检量程与确定性规则阶段的候选实验，对比配置与代码版本的影响。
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

## 1. 先用诊断定位，再决定标什么

- `diagnose(dataset_id=...)` 不需要任何标签，直接从冻结快照给出五段结论，先读它再决定重点：
  - `rule_funnel`：每条规则的候选 → 语义排除 → 进入最终清单 → 人工排除 → 留存。`zero_yield=true` 表示该规则产生了候选但一条都没进最终清单。
  - `order_funnel`：`flagged_orders` 为被标"有问题"的工单数，`flagged_only_by_zero_yield_rules` 是其中仅因零产出规则被标记的数量。这两个数差得远，说明中间口径在虚高。
  - `reviewer_cleared`：被语义复核清除的命中，按规则/表单/字段/品牌/配置量程分组，附实测值、清除理由、表单里填写的说明。同一参数族反复出现，通常是量程口径分歧。
  - `uncovered_profiles`：没有量程档案的表与品牌，附工单数、字段和运维单位分布。这里是召回盲区。
  - `derived_issues`：由其他规则派生出来的候选（如备注规则跟随量程命中），`remark_present` 是派生时备注其实非空的条数。
  - `availability` 说明哪些段落可用；`non_json_evidence_count` 是证据不是 JSON 对象的条数（个别规则按文本拼接证据，不是数据损坏）。
- `worklist(dataset_id=..., kind=...)` 返回按优先级排序的待标注项，六类：`range_kept`（留到最终清单的超量程）、`range_cleared`（被复核清除的超量程）、`other_cleared`（其他被清除的候选）、`deterministic_final`（最终清单里的确定性问题）、`zero_yield_sample`（零产出规则抽样）、`negative_control`（对照样本：无问题工单与同族正常字段）。每项带 `case_ids`、`members`（含实测值与判定状态）和 `progress`。**按清单标注，不要逐条翻案例。**
- 对照样本里的真问题就是漏报，优先标这一类——它比复核已报问题更有价值。

## 2. 选择审核执行并独立取证

- 用户给出历史任务时调用 `executions(task_id=...)` 查找已有原始快照。`gd_routine_work_order_audit` 为常规站周审，`gd_sup_station_work_order_audit` 为组分站周审。新审核从 `ops_audit_run_rules` 的 `original_snapshot_path` 取得输入。
- 调用 `freeze(audit_path=..., name=..., order_codes=...)` 冻结样本。没有原始快照的执行可按工具返回的 legacy 参数导入，历史配置缺失时只评历史清单。首次可省略 `order_codes`，查看 `read(dataset_id=...)` 返回的已报/未报工单分页目录，再选择有代表性的正负样本和未报样本。`datasets` 可查询已保存的版本，旧数据集用 `upgrade` 生成新结构，保留原版及旧标签待核实。
- `read(dataset_id=..., order_code=..., field=...)` 查看冻结工单、RF/SUP 表单、流程、设备及附件索引。字段支持如 `rf_forms.RF_W_GASEOUSCHECK_CO.0.GYCHECKVALUE` 的行级路径。
- 对需要独立回查的工单，调用 `verify(dataset_id=..., order_code=...)`，它按指定工单号读取当前源库并保存取证工件。使用 `read(..., verification_id=...)` 看对应现查字段。需要更多原始表单或业务口径时，读取 `guangdong-ops-source-evidence`，复用授权的源库 SQL 工具。原始快照为历史实验输入，现查记录为核验与漂移分析证据。
- `incomplete`、`failed`、`not_returned` 表示当前取证不足，应保留结论限制。记录集合按内容比较，设备和站点维度差异单列。附件索引支持核对文件存在性，附件内容判定需要真实原件及页码证据。
- 先根据原始事实与权威规范形成判断，再用 `read(..., field="original_audit")` 比较生产审核的最终问题清单和已保存的量程判定，分析差异。源执行轨迹用 `trace(dataset_id=...)` 按关联运行查看模型、状态、耗时、用量和调用 ID。

## 3. 选择评测对象和保存标签

`cases(dataset_id=..., order_code=..., stage=...)` 返回逐项案例 ID。

| stage | 判定对象 | 用法 |
| --- | --- | --- |
| `final_issue_list` | 最终审核清单中的工单、单条问题、规则或类别 | 查看任务已经交付的结果和漏项。使用对应 case_id。新增漏报时传 `scope="rule"`、`category=规则ID`，或 `scope="category"`、`category=问题类别`。 |
| `rf_weekly_range` | 工单 × 周检 RF 表 × 表单行 × 字段的量程超限 | 根据权威量程口径独立判断字段数值是否应判异常，然后做候选配置实验。 |
| `rule_deterministic` | 工单 × 规则 × 表单 × 字段的确定性规则判定 | 周检量程之外的确定性规则（校准日期、多点量程、气压单位、必填项等）。案例集合在首次提交该阶段实验时由「历史已报 ∪ 基准重跑」固定下来的。 |

- `label(dataset_id=..., case_id=..., label="issue"/"no_issue"/"unknown", evidence=[...], standard_ref=..., note=..., cause=...)` 保存判定。证据路径带工单号前缀，如 `WO-1.rf_forms.RF_W_GASEOUSCHECK_CO.0.GYCHECKVALUE`。RF 字段标签须引用对应字段。工单、规则或类别级判定没有单一字段可引用时，可只写工单号（如 `WO-1`）引用整张冻结工单；数据漂移归因仍须引用具体字段。
- `standard_ref` 填业务规则、文档及具体条款或仪器说明资料。`note` 写实际值、判据、事实与依据，不省略关键推导。`cause` 选择 `none`、`data_drift`、`data_missing`、`rule_scope`、`rule_implementation`、`semantic_decision`、`output_delivery`、`new_rule`、`evidence_missing` 或 `undetermined`。数据漂移归因须带 `verification_id` 与 `current_evidence`，并引用实际发生变化的同一业务事实。
- 缺证据或业务适用性仍有争议时标 `unknown`。现查值变更不能直接当作历史执行错误。每次标签修改使用返回的新 `dataset_id`，保持原版本可追溯。人工面板裁决与 Agent 核验标签分源统计，类别/工单级裁决保留原粒度。

## 4. 提交作业和候选实验

1. `score(dataset_id=...)` 提交历史最终清单评分作业。`run(dataset_id=..., variant="baseline")` 提交使用冻结配置的周检 RF 量程实验。基准和候选使用同一冻结数据集版本与执行代码。
2. 候选通过 `read(dataset_id=..., field="range_profiles")` 查看冻结配置。可用 `run(dataset_id=..., variant="candidate", profile_changes=[{"path":["co_weekly_check_profiles","RF_W_GASEOUSCHECK_CO","fields",0,"ranges","API","max"],"value":候选上限}])` 提交针对性修改。路径中的整数为数组下标，从冻结配置中核实其对应字段和品牌后填写。也可以提供完整 `profiles`。重放严格读取冻结数据，避免实时 SQL 及生产数据写入。
3. **确定性规则阶段**用 `stage="rule_deterministic"`。这一阶段在独立子进程里重跑全部确定性规则，覆盖周检量程之外的规则：
   - 候选改配置：`config_files` 整份替换（文件名 → 全文，只接受规则配置文件），或 `config_changes=[{"path":["rf_range_profiles.yaml","co_weekly_check_profiles",...],"value":...}]` 按路径打补丁。基线是部署当前配置，比较结果里会记录两侧配置指纹与 `baseline_origin`。
   - 候选改代码：`code_worktree="<本仓库已登记的工作树>"`。只接受含 `backend/app` 且已在 git 里登记的工作树；比较时会记录两侧代码指纹并带 `candidate_code_worktree` 阻断项，需人工审阅。
   - 固定案例集合在首次提交时由「历史已报问题键 ∪ 基准重跑问题键」生成，之后固定；候选新增而集合外的问题单列在 `additional_rule_issues`，触发 `checks_outside_frozen_cohort` 阻断。
4. `jobs` 查询当前用户的评测作业，`job(job_id=...)` 查看排队、运行、完成、失败或取消及其尝试记录。提交成功返回 job_id，后台 worker 完成后才能读取 run_id。未完成时向用户如实反馈当前状态及 job_id，避免在对话中连续密集轮询。需要停止时使用 `cancel(job_id=...)`。
5. `result(run_id=..., order_code=...)` 查看版本清单、逐项评分与证据，支持分页。`compare(baseline_run_id=..., candidate_run_id=...)` 生成配对评测、覆盖变动及问题增减清单，含 `changes_by_rule`、`rule_deltas`、两侧配置与代码指纹。`list` 查询当前 owner 可见的已完成比较。

## 5. 结果与优化建议

- 以事先固定案例集合为实验范围，配对指标只计算双方实际执行且有明确标签的案例。完整样本的未标注、未覆盖、失败单列，使用工具给出的 Precision、Recall、F1、分母及分源指标。`null` 表示分母为零。`by_rule` 与 `by_cause` 直接给出按规则、按归因的拆解，先看这两张表定位是哪条规则、哪类原因。
- 历史最终清单分数评价任务交付，RF 字段与规则阶段实验评价确定性检查阶段。三个阶段各自解释：交付层看漏报，量程层看量程口径，规则层看其余规则口径。
- 重点检查 `lost_coverage`、`new_false_negatives`、`high_risk_new_false_negatives`、`review_blockers`。`changes_by_rule` 告诉你改动落在哪条规则上，`rule_deltas` 是该规则的 TP/FP/FN/TN 变化。按案例 ID 下钻证据并明确变更影响。样本级修复需要人工复核并使用独立验证样本检验泛化效果。
- **诊断已给出的结论不要重复推导**：零产出规则占候选比例、报了又清的参数族、未覆盖的品牌，都是 `diagnose` 直接算好的。优化建议把它们写成"改哪条规则、当前口径、候选口径、比较 ID、待业务确认的问题"即可。
- 优化建议写明业务证据、拟修改规则/字段、当前及候选配置、比较 ID 与待核验问题。通过现有规则维护和审批流程应用确认后的改动。人工标注在标注页（侧边栏"评测标注"）完成，与这里的实验共用同一份评测空间，页面标完后可直接跑评分。

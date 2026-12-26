# 广东例行工单审核成效指标（一期）口径说明

更新日期：2026-12-26　范围：广东 `project/guangdong` 分支

## 1. 目标与数据源

面向上层提供**广东例行工单审核成效**的确定性指标，回答：审核了多少工单、其中疑似异常工单多少、识别了多少问题线索、覆盖率多少，支持日期范围、累计与按月。

数据源与复用关系：

- **批次指标主源**：`scheduled_task_results.metrics.ops_audit_run_rules`（`backend/app/services/ops_audit/result_metrics.py` 在审核执行时声明，结果层确定性入库；历史行可用 `backend/scripts/backfill_scheduled_task_result_metrics.py` 回填）。不重算规则结果、不使用结论正文或报告文本里的数字。
- **业务键明细**（仅累计/按月去重与核对）：执行产物目录
  `DATA_REGISTRY_DIR/scheduled_tasks/executions/<task_id>/<execution_id>/ops_audit/` 下的
  `latest_finished_work_orders_dataset.json`（`orders` → 工单号集合）与
  `latest_finished_work_orders_report_input.json`（`items` → 问题工单号集合）；兼容
  `ops_audit/evidence/<execution_id>/source_dataset.json` 兜底数据集。
- **独立应审分母**（覆盖率）：`guangdong_mart.mart_work_order_analysis` + `guangdong_mart.dim_station`
  的当前快照，按审核窗口与任务线范围独立统计去重工单数，不复用审核取数结果。
- **语义治理**：`projects/guangdong/data-ops/cube/schema/RoutineAuditEffectiveness.js`、
  `projects/guangdong/data-ops/semantic/registry.yaml`、
  `backend/app/tools/query/guangdong_cube_metrics/catalog.generated.json`；
  dbt 模型 `projects/guangdong/data-ops/dbt/models/mart_routine_audit_effectiveness.sql`
  与数据集契约 `projects/guangdong/data-ops/sync/datasets/mart_routine_audit_effectiveness.yaml`。

## 2. 范围（仅例行工单）

只纳入广东两条例行审核任务线：

| 任务 ID | 任务线 | 完整审核工单类型 | 完整类型数 |
| --- | --- | --- | --- |
| `gd_routine_work_order_audit` | `regular` 常规站（主网） | Check、SECCheck、SECCheckCnemc、SECFlightCheck、Inspection、WorkRectify | 6 |
| `gd_sup_station_work_order_audit` | `sup` 组分站 | SupCheck、SupSECCheck（限 10 家第三方运维单位） | 2 |

明确排除：

- 故障工单审核（如 `gd_fault_work_order_audit`）；
- 图片视觉专项审核（`gd_routine_visual_audit`、`gd_sup_visual_audit`）；
- 其他项目任务、用户自建任务与其他任务线记录（不进入任何汇总分子/分母，仅在排除计数中体现）。

项目与用户隔离（按真实数据模型核实）：

- `scheduled_task_results` 实际只有 `execution_id / task_id / session_id / status / started_at / completed_at / metrics` 等列，**没有** `project_id` 或 `owner_user_id` 列；代码、dbt 与测试不得用模拟字段冒充隔离。
- 任务身份来自 `projects/guangdong/project.yaml` 的 `scheduled_tasks` 声明和 `projects/guangdong/scheduled_tasks/*.json` 种子：两条例行审核任务均登记为 `owner_user_id=system`、`created_by=project-default`、`workspace_entry.enabled=true`，按 `scheduled_task_routes._can_view_task` 的系统公共任务可见规则对项目用户开放。
- 确定性汇总工具只按上述两个项目任务 ID 读取，**不接收**外部 `task_id` / `execution_id` / `user_id` 参数；取数前先核实当前部署项目为 `guangdong`、两条任务均已在项目清单声明且运行时任务定义仍是启用公开入口的系统公共任务。缺少项目/任务依据、任务定义缺失或被改成用户任务时返回 `failed` 并说明未读取结果，不猜数。
- 工具读取 `scheduled_task_results` 时外连接 `conversation_catalog`（scheduled task executor 在发布已执行任务会话时按 `task.owner_user_id` 登记会话），只接受 `owner_user_id=system` 的记录；无法核实会话归属（无登记或非系统归属）的记录按缺口/排除计数处理，不纳入统计。
- Cube / `mart_routine_audit_effectiveness` 同样不伪造项目或用户列：dbt 仅接受两条广东项目公共系统任务 ID，并通过 `public.conversation_catalog.owner_user_id='system'` 核实执行会话归属；项目隔离依赖广东专属 `guangdong_mart` schema 与广东专属任务 ID。若部署共享会话库或任务归属被改动，Cube 层无法额外核实项目列，应回到确定性汇总工具核实或视为不可用。
- 指标口径只在本仓库广东分支维护；非上述任务的记录无论指标字段如何都不读取参与计算。

## 3. 批次选择规则（按审核窗口取最后有效整批）

1. 仅保留执行状态 `success` 的记录；失败执行排除并计入 `excluded.failed_execution`。
2. 从 `metrics.ops_audit_run_rules` 解析：`audit_window_start`、`audit_window_end`、`order_type_count`、`has_order_code_filter`、`order_count`、`affected_order_count`、`report_issue_count`、`report_ready`、`coverage_status`。指标缺失/非法/窗口非法记录不猜数，记入 `gaps` 并排除。
3. **`report_ready` 必须在排名前排除非明确 true**：`report_ready=false` 计入 `excluded.report_not_ready` 并记 `report_not_ready` 缺口；缺失/空值/非法值计入 `excluded.missing_report_ready` 并记 `missing_report_ready` 缺口。未就绪或缺字段的新轮次**不能覆盖**同窗口旧的就绪整批（例如旧轮已审 100 单、新轮未就绪，仍选旧的就绪整批）；若某窗口仅存在未就绪或缺字段记录，不产生有效批次（`empty` + 缺口说明），不报审核 0 单或完整。
4. **有效整批**判定：`report_ready` 明确为 true、`has_order_code_filter=false` 且 `order_type_count` 达到该任务线完整类型数（常规站 6、组分站 2）。只审工单类型子集、指定单号等**局部复查**排除并计入 `excluded`；不覆盖同一窗口的整批。
5. 同一任务线 × 同一审核窗口（`task_id + audit_window_start + audit_window_end`）只在有效整批中取 `completed_at` 最后一轮，`completed_at` 并列时取 `execution_id` 最大者；其余计入 `excluded.superseded_rounds`。
6. 某审核窗口存在成功记录但没有有效整批（只有局部复查/失败/未就绪/缺字段/指标非法）时，记 `no_valid_full_batch` 缺口。
7. `coverage_status` 非空且非 `complete` 的批次计入但记 `coverage_incomplete` 缺口（数字可能偏低）；`coverage_status` 为空表示该轮未记录覆盖状态，不单独判为缺口。

## 4. 指标口径

| 指标（工具返回字段 / Cube 度量） | 口径 |
| --- | --- |
| 有效审核整批数 `batchCount` | 通过第 3 节选择的有效整批数 |
| 审核工单数 `auditedOrderCount` | 有效整批 `order_count` 合计；累计/按月按工单业务键（工单号）去重 |
| 疑似异常工单数 `suspectedAbnormalOrderCount` | 有效整批 `affected_order_count`（归并后报告问题涉及工单）合计；按工单号去重 |
| 识别问题线索数 `identifiedIssueCount` | 有效整批归并后 `report_issue_count` 求和；**不是** `final_issue_count`、`reportable_issue_count` 或规则命中数 |
| 独立应审工单数 `dueOrderCount` | 审核窗口内同任务线范围的独立去重工单数（当前工单宽表：状态 Finish/Doing/Wait，不含作废；常规站六类，组分站两类且限 10 家运维单位） |
| 覆盖率 `coverageRate` | `auditedOrderCount / dueOrderCount × 100`；分母缺失或为 0 时返回 NULL 且 `evaluable=false`，不填 0% |

时间与日期边界：

- 审核窗口按工单创建时间（Asia/Shanghai）。
- 日期范围 `start_date` / `end_date` 过滤的是**审核窗口起始日期** `audit_window_start`（含首尾，`YYYY-MM-DD`），不是执行时间。
- 按月按 `audit_window_start` 的月份（`YYYY-MM`）分组；月末扩展窗口（如 10-19~11-01）归入起始月份（2026-10），并在批次中保留完整起止时间。
- 累计 = 所选日期范围内所有有效整批的合并结果；`monthly` 同时返回区间累计 `totals`。

## 5. 去重与缺口规则

去重依赖业务键（工单号）：

1. **明细齐全**（所有批次都能读到工单号集合与问题工单号集合）：累计/按月对审核工单与疑似异常工单分别取业务键并集计数，`dedup_basis="business_key"`；即使窗口重叠也可准确去重。明细集合计数与 `metrics.order_count` / `affected_order_count` 不一致时记 `detail_count_mismatch` 缺口（仍给出并集结果并标 partial）。
2. **无重叠窗口但缺明细**：同一任务线窗口互不重叠（按创建时间分区），两条任务线工单类型互斥，`metrics` 的批次计数相加等价于按业务键去重，保留合计并标记 `dedup_basis="metrics_disjoint_windows"`；缺明细的每个批次记 `detail_missing` 缺口，结果状态为 `partial`。
3. **存在重叠窗口且重叠批次缺明细**：无法准确去重，审核工单数与疑似异常工单数返回 `null`（不伪造精确值），`dedup_basis="unavailable_overlap_without_detail"`，记 `overlap_without_detail` / `detail_missing` 缺口，状态 `partial`；问题线索数仍按各整批 `report_issue_count` 求和并提示重叠风险。
4. **覆盖率分母**：按任务线合并重叠窗口后查询独立应审总量（避免分母重复计数）。分母未获取（未配置 `OPS_MART_DATABASE_URL` / 查询失败）记 `coverage_denominator_missing`；分母为 0 且已审 >0 记 `coverage_denominator_zero`；均返回 NULL 与原因。分母为 0 且已审也为 0 的有效整批仍可返回 0 值统计，覆盖率不可计算并说明。
5. 其他缺口：`missing_metrics`、`invalid_metrics`、`invalid_audit_window`、`report_not_ready`、`missing_report_ready`、`missing_session_owner`、`no_valid_full_batch`、`coverage_incomplete`、`coverage_denominator_missing`、`coverage_denominator_zero`、`coverage_numerator_unavailable`、`detail_count_mismatch`、`detail_missing`、`overlap_without_detail`、`overlap_detail_incomplete`。所有缺口均出现在 `metadata.gaps` 与 `data[].gaps` 中；非系统会话归属计入 `excluded.user_owned_task`。

## 6. 状态语义（查询类工具五核心字段）

确定性汇总工具 `query_guangdong_routine_audit_effectiveness` 返回 `status / success / data / metadata / summary`：

| status | success | 含义 |
| --- | --- | --- |
| `success` | `true` | 有有效整批且无缺口；允许统计值为 0（零值），`data` 至少一行 |
| `empty` | `true` | 当前日期范围/任务线匹配零个有效整批：零行，`data: []`；被排除的失败/局部复查/未就绪次数在 `metadata.excluded` 与 summary 说明；若仅存在未就绪或缺 `report_ready` 记录，summary 明示不能视为 0 单或完整覆盖 |
| `partial` | `true` | 返回了可用结果，但存在上述任一缺口；`metadata.gaps` 与 `data[].gaps` 给出具体原因 |
| `failed` | `false` | 参数非法（日期/粒度/任务线）、项目/系统公共任务范围无法核实或数据源/执行失败，未得到结果：`data: null` |

`data` 每行包含 `period`、`month`、`audit_line`、`batch_count`、`audited_order_count`、`suspected_abnormal_order_count`、`identified_issue_count`、`coverage`（`numerator/denominator/rate_percent/evaluable/reason`）、`dedup_basis`、`missing_detail_execution_ids`、`overlap_pairs`、`gaps`。`metadata` 另含 `scope`、`excluded`、`totals`、`batches`（逐批来源与状态）。

## 7. Cube 指标定义与助手可用性

- Cube：`RoutineAuditEffectiveness`（`projects/guangdong/data-ops/cube/schema/RoutineAuditEffectiveness.js`），数据源 `mart_routine_audit_effectiveness`（dbt `tag:frequent` 每小时重建，`GRANT SELECT TO agent_reader`）。
- 度量：`batchCount`、`auditedOrderCount`、`suspectedAbnormalOrderCount`、`identifiedIssueCount`、`dueOrderCount`、`coverageRate`、`coverageEvaluableBatchCount`、`overlapGapBatchCount`。
- 维度：`auditLine`、`lineName`、`auditMonth`、`auditWindowStart`（time）、`auditWindowEnd`（time）、`coverageStatus`、`reportReady`、`overlapGap`、`taskId`；`executionId` 仅保留在语义目录、不开放给助手受限入口（高基数标识，规则同 `guangdong_ops_metrics` 允许名单）。
- 已接入 `projects/guangdong/data-ops/semantic/registry.yaml`，`catalog.generated.json` 由 `gen_semantic_artifacts.py` 生成；`validate_registry.py` 校验通过。
- 助手入口：
  - 确定性汇总：工具 `query_guangdong_routine_audit_effectiveness` 注册于 `projects/guangdong/backend/tools/__init__.py`，在 `guangdong_ops_metrics` 插件中声明为 `deferred`（方法技能 `guangdong-ops-metrics-answers` 引用，助手可按需检索/调用）；
  - 语义层受限聚合：`query_guangdong_ops_metrics` 的允许名单新增 `RoutineAuditEffectiveness`，支持日期范围（`auditWindowStart` / `auditWindowEnd` 时间维度与 `auditMonth` 维度）及按月分组；`coverageRate` 在分母为 0/NULL 时返回 NULL，不可解释为 0%。
- 口径文档面向用户与智能体：见本文件与 `projects/guangdong/skills/guangdong-ops-metrics-answers/SKILL.md`。

## 8. 已知限制与验证状态

- 一期 `mart_routine_audit_effectiveness` 在批次粒度物化，业务键去重与重叠缺口判定由确定性汇总工具读取执行产物完成；若生产执行产物被清理或未落盘，工具会返回 `partial` + `detail_missing`，不会用批次合计冒充精确去重累计。
- `scheduled_task_results` 无 `project_id` / `owner_user_id` 列，任务归属只能在读取时通过 `conversation_catalog.owner_user_id` 与运行时任务定义核实；未登记会话归属或非系统归属的执行会被排除并以缺口/排除计数说明，历史数据若未登记会话目录将不出现在统计中。dbt 模型读取同库 `public.scheduled_task_results` 与 `public.conversation_catalog`（广东本机 suyuan_app）；若部署库表不在同库/同 schema 或会话目录表缺失，dbt 构建需按部署调整并暴露错误，不得绕过归属核实。
- Cube 层无法额外核实项目列（源表无该列）；项目隔离依赖广东专属 `guangdong_mart` schema、广东项目任务 ID 白名单与 mart 构建时的系统会话归属过滤。若共享会话库或任务归属被改动，Cube 结果不可当作已核实项目/用户隔离，应回到确定性汇总工具或标记不可用。
- dbt 模型直接读取同库 `public.scheduled_task_results`（广东本机 suyuan_app 与 mart 同库）；若部署库表不在同库/同 schema，需要按部署调整 dbt 源。
- 独立应审分母使用当前工单宽表快照，不是审核时点快照；工单事后状态/台账变动可能使分母与当时审核范围略有差异，已在 `registry.yaml` 与 summary 中声明。
- 部署前置：需执行 dbt `tag:frequent` 重建新 mart；运行时需配置 `OPS_MART_DATABASE_URL` 读取独立应审分母；Cube 服务需重启加载新 schema；助手插件缓存/进程需重启使新工具可用。以上部署动作未在本次改动中执行。
- 若局部复查仅按站点或运维单位缩小范围、但 `order_type_count` 仍与完整类型数一致且未带单号过滤，现有 `metrics.ops_audit_run_rules` 未携带站点/单位筛选标志，单条指标无法区分该轮是否整批；此时只能通过同窗口后续整批覆盖、覆盖率/明细差异暴露，已在 registry limitations 中声明。
- 未验证项：未在真实生产库/Cube 服务上运行 dbt、Cube 查询或真实助手会话（本机无运行中的 5433/4611 服务与生产凭据）；已通过离线单元测试、语义注册表校验、生成物一致性测试验证代码与口径。

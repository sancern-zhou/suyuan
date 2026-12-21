# 例行工单审核业务记忆：来源字段映射与接入缺口

依据《定时任务业务记忆实施与评审方案》（共享层 `backend/docs/scheduled-task-business-memory-plan.md`）3.1 节。核对范围为 `project/guangdong` 分支 2026-12-21 的代码，结论均来自读代码；未在部署机核实持久化配置与执行轨迹。

## 结论

常规站 `gd_routine_work_order_audit` 与组分站 `gd_sup_station_work_order_audit` 的现有审核产物里，**没有**方案要求的两类业务信号：带生效时间与撤销方式的源工单有效归档状态、可追溯的现场工单结论。按方案"尚未核实的来源保持关闭并报告缺口……不以反馈台账替代"：

- 两个任务保持关闭。任务 JSON 未改动，`history_learning.enabled=false` 保持；没有为接入业务案例打开旧摘要链路。
- 广东分支未注册案例来源。共享层的来源接口已具备，信号补齐后只需在广东分支增加适配器。
- 生产环境若曾启用旧摘要链路，需要先在部署机核实 `tasks.json` 的持久化配置，本次未触碰。

## 现有字段映射（已脱敏，均为代码核实）

| 信号 | 现有字段与位置 | 是否满足 | 说明 |
| --- | --- | --- | --- |
| 任务归属 | `scheduled_task_executions.task_id`（表列）；执行目录 `<registry>/scheduled_tasks/executions/{task_id}/{execution_id}/ops_audit`；反馈台账 `execution_ref="<task_id>/<execution_id>"`（`feedback_ledger.py` `derive_execution_ref`） | 部分满足 | 审核产物自身不存 `task_id`，只能由路径或任务表反推。适配器必须按 `task_id` 显式核对，不从共用 Skill `ops_work_order_audit` 或同名规则推断 |
| 稳定工单键 | `working_order_code` / `WORKINGORDERCODE`（`evidence_builder.py`） | 满足 | 源系统工单编号 |
| 问题键 | `issue_id = ops_issue_v1_<sha256 前 24 位>`，取值域为工单号、`rf_table`、`rf_record_key`、污染物、`rule_id`、`issue_group_id`、`issue_component`、`field`、`message`（`final_issue_list.py` `issue_id_for_item`） | 批次内稳定 | `message` 文案变化会改变 `issue_id`，跨批次对应关系须另行核验 |
| 批次 | `execution_id`；证据包 `manifest.json` 的 `execution_id`、`generated_at`、`source_dataset_sha256` | 满足 | 周报、执行批次、单个问题均不独立计例 |
| 表单类型 | `order_type`（`Check`、`SECCheck`、`SECCheckCnemc`、`SECFlightCheck`、`Inspection`、`WorkRectify`；组分站 `SupCheck`、`SupSECCheck`） | 满足 | 只出现在提示词与证据记录中；任务定义没有结构化的站点类型字段 |
| 证据版本 | 结构串 `ops_audit_evidence.v1`、`ops_audit_report_input.v3`，加 `source_dataset_sha256` | 满足 | 证据包按执行不可变 |
| 源工单状态 | `DDWORKINGORDERSTATUS` / `STATUS`（`evidence_builder.py` 第 52 行） | **不满足** | 取证时的一次快照；窗口口径为 `Finish`、`Doing`、`Wait`。此后不再复查，没有状态变更表、生效时间与撤销方式 |
| 工单时间 | 创建、完成、计划完成时间 | 仅作参考 | 不是归档生效时间 |
| 现场工单结论 | 无 | **不满足** | 反馈台账的 `outcome` 为 `confirmed`、`rejected`、`missed`、`tacit_confirmed`、`verified`、`data_drifted`、`evidence_mismatch`，是操作员对 AI 判断的评价；`reason` 是不超过 2000 字的自由文本。都不是现场处置的结构化结论 |
| 撤销与更正 | 无 | **不满足** | 台账为只追加的 JSONL，没有更正或撤回记录 |
| 逐项反馈关联 | `order_code`（必填）、`issue_id`、`execution_ref`、`rule_id`、`station_id`、`rf_table`、`rf_field` | 满足 | 可定位到工单、问题与批次，但语义是"对 AI 判断的评价"，不能证明 AI 指出的问题成立 |

## 接入缺口

1. 源工单的有效归档状态、生效时间与撤销方式。
2. 可追溯的现场工单结论（结构化）。
3. 更正与撤回通道。
4. 审核产物内不落 `task_id`、`execution_id` 与站点类型，归属只能从路径反推。

## 最小补采方案（待业务确认）

1. **工单生命周期补采。** 复用例行审核的工单查询接口，对已审核工单做周度状态复查，只取工单号、状态、完成或归档时间、作废标记及时间。写入一张只增不改的状态变更表：工单号、状态、生效时间、观察时间、来源、更正人或更正时间。撤销与更正一律追加新记录，不更新历史行。
2. **现场结论结构化。** 从源工单的现场处理表单抽取处理方式、处理说明与研判字段，口径与江苏 `field_result` 一致：只取现场处理节点，只取明确填报的字段。操作人、附件与审核意见不入库。
3. **归属落字段。** 证据包 `manifest.json` 与 `final_issue_list` 顶层写入 `task_id`、`execution_id` 与站点类型（`order_types`）。适配器以产物内字段为准，并与任务表双重核对。
4. **来源适配器。** 信号到位后在广东分支新增来源，声明服务两个任务但分别存储、统计与归纳；同一工单号在两个任务出现时各自核验来源，不复制案例与经验。业务键为"工单号 + 有依据的审核轮次"，一单多问题保留逐项证据与结论。源工单在审核前已归档的，先关联本次实际审核记录才形成案例。

## 不采用的替代方案

- 不用反馈台账充当现场结论：`confirmed` 与 `tacit_confirmed` 不代表现场核实，无回应不等于认可。
- 不用取证时的 `Finish` 快照充当有效归档：归档只证明流程结束，且当前数据无法表达之后的作废与更正。
- 不自动修改审核规则或豁免清单。

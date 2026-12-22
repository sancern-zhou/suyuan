# 广东例行审核经验来源（当前实施）

常规站与组分站均不建案例库。审核依据为现有确定性规则、Skill 与本单证据。只从反馈台账形成按周汇总的核查提示，不检索旧工单，不改规则、豁免、评分或审核结果。下方旧调研仅解释原方案为何停用。

两项任务的来源为 gd_audit_weekly_feedback，默认 off。任务同步保留同源任务的运行模式，关闭旧执行摘要。先按任务切换 shadow，核对至少三个独立反馈周后再批准并启用 active。每次最多取最近 26 个有反馈的周。未对生产配置做切换。

按系统任务、执行引用及来源路径校验归属。按首次明确反馈所在周（北京时间周一开始）归并，后续改判更新原周。每单每规则只计一次。面板与清单的明确纳入、明确排除和清单补充独立计数，争议项、默认确认、自动复查和无来源记录排除。无规则的补充归入 UNMAPPED。反馈不代表全部审核结果，不据此计算准确率或认定误报。台账是辅助信号，缺失、损坏时停止本轮整合或注入。数据更正后受影响的旧经验重新核验。

模型只接收周期编号、规则编号与计数。快照中的 case_id 是兼容引用字段，对应任务和周，不对应任何工单。未启用跨任务共享。

---

# 例行工单审核业务记忆：来源字段映射与接入缺口

依据《定时任务业务记忆实施与评审方案》（共享层 `backend/docs/scheduled-task-business-memory-plan.md`）3.1 节。核对范围为 `project/guangdong` 分支 2026-12-21 的代码，以及上游运维平台 trunk（本地检出 `D:\广东运维平台\trunk`，下文上游路径均相对该根目录）。结论均来自读代码；**未在部署机核实持久化配置，也未从生产库导出真实记录**。

第一轮结论见"现有字段映射"与"接入缺口"；第二轮（2026-12-21，架构评审第 7 项）补查三类信号在上游与溯源的实际数据来源，见"三类信号的实际数据来源""脱敏样本与字段映射"和"放宽准入前须由业务确认的问题"。

## 结论

常规站 `gd_routine_work_order_audit` 与组分站 `gd_sup_station_work_order_audit` 的现有审核产物里，**没有**方案要求的两类业务信号：带生效时间与撤销方式的源工单有效归档状态、可追溯的现场工单结论。按方案"尚未核实的来源保持关闭并报告缺口……不以反馈台账替代"：

- 两个任务保持关闭。任务 JSON 未改动，`history_learning.enabled=false` 保持；没有为接入业务案例打开旧摘要链路。
- 广东分支未注册案例来源。共享层的来源接口已具备，信号补齐后只需在广东分支增加适配器。
- 生产环境若曾启用旧摘要链路，需要先在部署机核实 `tasks.json` 的持久化配置，本次未触碰。

第二轮补查没有改变这个结论，并且多出两条必须先由业务定性的反例：上游把"作废"的单子直接改成 `Finish`（见"有效归档"），以及审核超时会自动提交（见"人工审核最终核定"）。**业务定义确认之前不放宽准入条件。**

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

## 三类信号的实际数据来源

标注"已读代码"的是在上游或溯源源码里读到的；"推断"的是由结构推出的，未取得数据佐证。

### 1. 有效归档

**上游（已读代码）**

- 工单主表 `MTC_WORKINGORDER`，主键 `WORKINGORDERID`，业务号 `WORKINGORDERCODE`（实体 `SummerFresh.Maintenance/Entity/MTCFaultContent.cs:25-208`）。溯源侧经兼容视图 `dbo.working_orders` 读取。
- 状态列 `DDWorkingOrderStatus`，枚举 `OrderStatus`：`Wait` 待处理、`Doing` 处理中、`Finish` 已完成、`Invalid` 已作废（`SummerFresh.Maintenance/Enum/WorkingOrder/Maintence.cs:338-361`）。另有节点级状态 `CurrentWorkFlowStatus`（`TaskStatus`：ToAssign、ToAccept、Doing、Finish、Reject，同文件 368-395 行）。
- **没有独立的"归档"状态**，工单闭环即 `Finish`。上游代码里的"归档"（`SummerFresh.MVC/Controllers/OperationController.cs:954-1060`）是绩效记录归档（`opa_stationperformancescore`），与工单无关。
- 置为 `Finish` 的入口：`WorkingOrderService1.SaveOrderDetail`（`SummerFresh.Maintenance/Services/Other/WorkingOrderService1.cs:524`）提交明细后由 `WoLastStep`（:848）判定最后一步，置 `DDWorkingOrderStatus=Finish`、`CurrentWorkFlowStatus=Finish`、`FinishTime=now`（:869-876）。审核不通过走 `WoPrevStep`/`WoWriteStep`（:600-622）退回填写节点。
- **作废有两条互相矛盾的路径：**
  - `MtcWorkingOrderService.InvalidOrder`（`SummerFresh.Maintenance/Services/MtcWorkingOrderService.cs:91-127`）：置 `DDWorkingOrderStatus='Invalid'`，并写日志表 `Mtc_OrderInvalidLog`（工单号、作废说明、创建人与时间；实体 `Entity/WorkingOrder/MtcWorkingOrderView.cs:22-31`）。
  - `WorkingOrderController.VoidWorkRrderStatus`（`SummerFresh.MVC/Controllers/WorkingOrderController.cs:3647-3681`）：先写 `BSD_VoidForm`（作废前状态快照、说明、操作人、`DateObsolete`、`toVoid`；实体 `Entity/Sup/QcForm/Week/BSD_VoidForm.cs`），然后**把主表状态改成 `Finish`**（:3671）。走这条路径作废的单子在主表上与正常完结无法区分。
- 未发现撤销作废或重开的写点（`grep OrderStatus.Invalid` 在 Services 中只有上面的赋值）。
- 没有统一的状态变更历史表：`MTC_WORKINGORDERLOG`（`Entity/WorkingOrder/MTC_WORKINGORDERLOG.cs`）只记处理人变更。生效时间只能取 `FinishTime`，撤销时间只能取两张作废日志表。

**溯源侧（已读代码）**

- ODS 同步 `working_orders.yaml`（`projects/guangdong/data-ops/sync/datasets/working_orders.yaml:31-34`）：`order_status`、`finish_time`、`update_time`，按水位同步。
- 审核快照取 `DDWORKINGORDERSTATUS`（`backend/app/services/ops_audit/evidence_builder.py:52`）；审核窗口默认 `Finish,Doing,Wait`，不含 `Invalid`（`ops_audit/config.py:143`）；直查取数 SQL 见 `ops_audit/ops_work_order_audit_engine.py:499-513`。
- 源库直查入口 `execute_ops_sql_query` 的表白名单含 `working_orders`、`working_order_details`、`wfl_workflow`、`wfl_task`、`SYS_DATADICTIONARY` 等（契约由 `projects/guangdong/data-ops/sync/generated/access_policy.json` 派生，加载于 `backend/app/tools/query/guangdong_ops_source_contract.py:31-33,100`）；本地仓 `execute_guangdong_mart_sql` 为 23 表契约（`backend/app/tools/query/guangdong_ops_sql_query/contract.txt:4`）。**`Mtc_OrderInvalidLog`、`BSD_VoidForm`、`SEC_CHECKSCORECNEMC` 都不在白名单内。**

**缺口**：无状态变更历史、生效时间与撤销通道；审核后不复查；`Void→Finish` 的单子按现行口径会被当成有效归档。

### 2. 现场反馈

**上游（已读代码）**

- 流程明细表 `MTC_WorkingOrderDetail`，一行是一步（`Entity/MTCFaultContent.cs:220-268`）。操作员填写的列：`FaultRepairCB`（故障原因或维修项目，即处理方式）、`DescriptionTA`（处理说明）、`ProcessStatus`（布尔，是否现场处理）、`IsScene`、`IsChanageStandbyDevice` 与 `StandbyDeviceCode`（换备用设备）、`SetOutDateTime`（出发时间）、`Expense`、`ParticipateUserIds`。系统与审核侧的列：`ProcessStep`（步骤名）、`ProcessUserId`、`ProcessStartDateTime`/`ProcessEndDateTime`、`IsSubmit`、`SubmitRemark`、`ProcessHistory`。以上是实体属性名，未对照数据库物理列名。
- 江苏那些字段名（`alarmJudgments`、`isUnplannedEntry` 等）在广东代码中不存在。广东的对应物是上表的通用列加各类型专用表单。
- 类型专用表单：现场检查评分表 `SEC_CHECKSCORECNEMC`（`Entity/SEC/SEC_CHECKSCORECNEMC.cs:14`，逐项 `ZLxxx` 分值加 `ISINVALID`/`INVALIDREMARK`）；评分头 `SEC_ScoreSheet`（`Entity/SEC/SEC_ScoreSheet.cs:37-51`）；各类 `RF_*` 报表单继承 `BaseOrder` 的 `PREPARERUSERID`、`REVIEWUSERID`、`AUDITORUSERID` 与三个时间（`Entity/Other/BaseOrder.cs:40-66`）。

**溯源侧（已读代码）**

- ODS 同步 `working_order_details.yaml:14-31`：`process_step`、`process_user_id`、起止时间、`process_status`、`submit_remark`、`description_ta`、`alarm_reason`、`expense`、`dispatch_status`、`standby_device_code`、`image_path`。
- 直查明细 SQL 只取 10 列（`ops_work_order_audit_engine.py:561-571`）；`RF_*` 表单按 `RF_TABLES`（:134 起）整行取。
- **未同步**：`FaultRepairCB`、`IsScene`、`SetOutDateTime`（yaml 与 SQL 均无）。

**缺口**：没有结构化的"现场结论"字段；最接近的是 `description_ta` 加 `submit_remark` 两段自由文本；处理方式列没有同步。

### 3. 人工审核最终核定

这里有两种性质不同的"人工核定"，都不能单独充当业务案例的最终核定：

| 种类 | 上游来源（已读代码） | 溯源侧（已读代码） | 缺口 |
| --- | --- | --- | --- |
| 平台对工单本身的审核 | 明细表 `ProcessStep='Review'`/`'Approve'` 行的 `ProcessUserId`、`ProcessEndDateTime`、`ProcessStatus`、`SubmitRemark`；批量审批 `WorkingOrderService1.cs:2359,2409-2443`。主表抽查复核列 `SpotCheck`、`SpotCheckRemark`、`SpotCheckTime`、`SpotCheckUserId`、`SpotCheckUserName`（`MtcWorkingOrderService.SpotCheckSubmit`，:129-159） | 审核人与时间经 `working_order_details.process_user_id` 加 `process_step` 可查 | `SpotCheck` 五列未进契约与取数 SQL；`Finish` 只说明流程走完，不区分各级审核结论的质量 |
| 溯源对 AI 审核意见的人工复核 | 无 | 最终裁决三件套（`backend/app/services/ops_audit/review_artifacts.py:23-26`）：`latest_finished_work_orders_review_decisions.json`（`ops_audit_review_decisions.v1`，含 `reviewer`、逐项 `decision∈{retain,exclude,manual_review}`、`reason`、`evidence_refs`，写入 :561-632）、`..._reviewed_issue_list.json`、`..._report_input.json`。反馈面板 `apply_human_feedback`（:209-338）：`decision∈{include,exclude,pending}` 加 `comment`，通过项标 `review_status=human_confirmed`，清单顶层写 `last_human_feedback{feedback_id, reviewer, decisions, recorded_at}`；乐观锁 `expected_source_sha256`（:225-230） | 追加式台账 `feedback_ledger.py`（`<memory_dir>/ops/audit/ledger/feedback_ledger.jsonl`，:62-65）只追加，**没有更正或撤回记录**；上游也没有跨单的统一终审结论表 |

另有一条会影响"审核通过"含义的路径（已读代码）：`SummerFresh.Maintenance/Services/MTC/CheckOrderService.cs:415-470` 的超时自动提交，把超期未审的单子自动提交，主表 `Extend9="1"`（:434），明细 `SubmitRemark="审核超时，触发自动提交"`（:464）。这样的单子同样是 `Finish`。

## 脱敏样本与字段映射

样本按上游表结构、ODS 同步配置与溯源代码里的取值推导，**值全部是占位符，不是生产记录**。真实脱敏样本需要在部署机用只读直查工具按下表"核实查询"导出，本轮未执行。

### 样例 A：工单主表（`dbo.working_orders`，推导自 `backend/tests/test_ops_audit_rules.py:29-46` 与 `docs/evaluation-samples/sample-02-audit-field-judgment.json` 的 order 块）

```json
{"WORKINGORDERID": "<主键>", "WORKINGORDERCODE": "CH-<工单A>", "STATIONID": "<站点A>",
 "DDWORKINGORDERTYPE": "Check", "DDWORKINGORDERSTATUS": "Finish", "CURRENTWORKFLOWSTATUS": "Finish",
 "MAINTENANCETYPE": "Week", "CREATETIME": "YYYY-MM-DD HH:mm:ss", "FINISHTIME": "YYYY-MM-DD HH:mm:ss",
 "UPDATE_TIME": "YYYY-MM-DD HH:mm:ss", "SPOTCHECK": "<null|值>", "EXTEND9": "<null|1>"}
```

`EXTEND9="1"` 表示这单是审核超时自动提交的（该列未同步，仅在直查源库时可得）。

### 样例 B：流程明细（ODS `working_order_details`，推导自 `datasets/working_order_details.yaml:14-31`）

```json
{"working_order_code": "CH-<工单A>", "process_step": "FaultProcess|Review|Approve",
 "process_user_id": "<人员A>", "process_start_time": "YYYY-MM-DD HH:mm:ss", "process_end_time": "YYYY-MM-DD HH:mm:ss",
 "process_status": "<布尔原文>", "submit_remark": "<文本|null>", "description_ta": "<处理说明|null>",
 "alarm_reason": "<故障原因|null>", "expense": 0.0, "dispatch_status": 1,
 "standby_device_code": "<设备编号|null>", "image_path": "<路径|null>"}
```

### 样例 C：AI 审核人工反馈台账行（推导自 `backend/app/services/ops_audit/feedback_ledger.py:124-153`）

```json
{"schema_version": "ops_audit_feedback_ledger.v1", "recorded_at": "YYYY-MM-DDTHH:mm:ss",
 "channel": "panel", "outcome": "confirmed", "explicit": true, "order_code": "CH-<工单A>",
 "rule_id": "<RULE_ID>", "issue_id": "ops_issue_v1_<24位十六进制>", "execution_ref": "<task_id>/<execution_id>",
 "reviewer": {"id": "<人员B>"}, "reason": "<不超过 2000 字|null>", "feedback_id": "<fb-id>"}
```

### 字段映射：业务信号到上游列、溯源现状与核实查询

| 业务信号 | 上游权威列 | 溯源现在拿到什么 | 准入还缺什么 | 核实查询（只读直查） |
| --- | --- | --- | --- | --- |
| 工单是否有效完结 | `MTC_WORKINGORDER.DDWORKINGORDERSTATUS`、`FINISHTIME`、`CURRENTWORKFLOWSTATUS` | ODS `working_orders.order_status`、`finish_time`、`update_time`（取证时快照） | 审核后的状态复查；`Void→Finish` 与超时自动提交的识别 | `select WORKINGORDERCODE, DDWORKINGORDERSTATUS, CURRENTWORKFLOWSTATUS, FINISHTIME, EXTEND9 from working_orders where WORKINGORDERCODE in (...)` |
| 是否被作废 | `Mtc_OrderInvalidLog`（状态置 `Invalid` 的路径）；`BSD_VoidForm.toVoid`、`DateObsolete`（状态置 `Finish` 的路径） | 无 | 两张表都不在白名单；需要先加入契约才能读 | 待白名单放开后按工单号查两表 |
| 现场结论 | `MTC_WorkingOrderDetail` 现场处理节点的 `FaultRepairCB`、`DescriptionTA`、`ProcessStatus`、`IsScene` | `description_ta`、`submit_remark`、`process_status`（原文） | 处理方式列未同步；没有结构化结论；节点名与表单类型的对应关系要逐类确认 | `select WorkingOrderCode, ProcessStep, FaultRepairCB, DescriptionTA, ProcessStatus, IsScene, IsSubmit from working_order_details where WorkingOrderCode in (...)`（列名按实体属性名，执行前对照物理列名） |
| 现场检查评分与无效项 | `SEC_CHECKSCORECNEMC` 逐项分值、`ISINVALID`、`INVALIDREMARK` | 无（不在白名单） | 整表未接入 | 待白名单放开 |
| 平台审核人、时间与意见 | 明细表 `Review`/`Approve` 行的 `ProcessUserId`、`ProcessEndDateTime`、`SubmitRemark`；主表 `SpotCheck*` 五列 | `process_user_id`、起止时间、`submit_remark` | `SpotCheck*` 未同步；审核不通过后退回重报的轮次无法区分 | 明细直查按 `PROCESSSTEP in ('Review','Approve')` |
| 溯源侧对 AI 意见的最终核定 | 不适用（上游无此概念） | `..._review_decisions.json` 的逐项 `decision`；`last_human_feedback`；`feedback_ledger.jsonl` | 更正与撤回通道；`issue_id` 跨批次对应 | 读执行目录下的裁决文件与台账，不查库 |
| 更正、撤回 | 上游无记录；`BSD_VoidForm` 只留作废前快照 | 无 | 只追加的更正记录与生效时间 | 无处可查，需要新建 |

## 放宽准入前须由业务确认的问题

1. 哪个状态算"有效归档"？`Finish` 是否等价；经 `VoidWorkRrderStatus` 作废（主表显示 `Finish`）的单子是否视为已作废。
2. `Finish` 是否隐含审核通过：审核不通过退回后重报的单子、`Extend9="1"` 的超时自动提交单子，算不算有效闭环。
3. "现场反馈"以哪些字段为准：`FaultRepairCB`、`DescriptionTA`、`ProcessStatus` 是否足够；是否需要 `SEC_CHECKSCORECNEMC` 的逐项评分与 `ISINVALID`。
4. 上游是否接受补建工单状态的变更与更正记录（只追加），或者接受溯源侧的周度复查快照作为权威替代。
5. 组分站（`Sup` 前缀分表）与常规站的口径是否一致：组分站分表缺列，取数已有分支（`ops_work_order_audit_engine.py:655-665`）。
6. 溯源侧人工裁决的更正与撤回由谁行使、以什么格式记录（现台账只追加）。

以上任一条没有确认之前，`Mtc_OrderInvalidLog`、`BSD_VoidForm`、`SEC_CHECKSCORECNEMC` 也不申请加入直查白名单。

## 接入缺口

1. 源工单的有效归档状态、生效时间与撤销方式。
2. 可追溯的现场工单结论（结构化）。
3. 更正与撤回通道。
4. 审核产物内不落 `task_id`、`execution_id` 与站点类型，归属只能从路径反推。

## 最小补采方案（待业务确认）

1. **工单生命周期补采。** 复用例行审核的工单查询接口，对已审核工单做周度状态复查，只取工单号、状态、完成或归档时间、作废标记及时间。写入一张只增不改的状态变更表：工单号、状态、生效时间、观察时间、来源、更正人或更正时间。撤销与更正一律追加新记录，不更新历史行。江苏侧已按同一思路落地（完结后限期复查，复查结果追加到操作记录，案例按记录重放求有效结论），可作参照。
2. **现场结论结构化。** 从源工单的现场处理表单抽取处理方式、处理说明与研判字段，口径与江苏 `field_result` 一致：只取现场处理节点，只取明确填报的字段。操作人、附件与审核意见不入库。
3. **归属落字段。** 证据包 `manifest.json` 与 `final_issue_list` 顶层写入 `task_id`、`execution_id` 与站点类型（`order_types`）。适配器以产物内字段为准，并与任务表双重核对。
4. **来源适配器。** 信号到位后在广东分支新增来源，声明服务两个任务但分别存储、统计与归纳；同一工单号在两个任务出现时各自核验来源，不复制案例与经验。业务键为"工单号 + 有依据的审核轮次"，一单多问题保留逐项证据与结论。源工单在审核前已归档的，先关联本次实际审核记录才形成案例。

## 不采用的替代方案

- 不用反馈台账充当现场结论：`confirmed` 与 `tacit_confirmed` 不代表现场核实，无回应不等于认可。
- 不用取证时的 `Finish` 快照充当有效归档：归档只证明流程结束，主表 `Finish` 还包含作废单与超时自动提交单，且当前数据无法表达之后的作废与更正。
- 不自动修改审核规则或豁免清单。

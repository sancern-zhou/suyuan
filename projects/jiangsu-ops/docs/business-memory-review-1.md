# 定时任务业务记忆：第一轮架构评审整改说明

2026-12-22。对应第一轮评审十项整改意见；整改后**未启用生产业务记忆**（默认 off，江苏任务仅声明来源），等待第二轮设计评审。

## 提交清单

均为本地提交，未推送。

| 分支 | 提交 | 内容 |
| --- | --- | --- |
| `feat/scheduled-task-business-memory` | `4be788c0f` | 共享层整改：隔离键无损编码、版本按完整内容、worker 读取移出事件循环 |
| `project/jiangsu-ops` | `b8fb568d7` | 合入上述共享层整改 |
| `project/jiangsu-ops` | `616f9ef9c` | 智能事件案例视图、现场结论有效性、派发时案例检索、归属佐证 |
| `project/jiangsu-ops` | `1e5328435` | 智能事件任务接入业务记忆来源、三种模式对照脚本 |
| `project/guangdong` | `2a8c49919` | 合入共享层整改 |
| `project/guangdong` | `9b19e6203` | 例行工单审核三类信号的实际数据来源补查 |

共享层仍不在本地 main：本地 main 与 `origin/main` 分叉且带他人未提交改动，沿用独立工作树 `D:/Temp/suyuan-business-memory`。合入 main 前需要先把本地 main 与远端整合。

## P0-1 业务记忆 owner 目录编码碰撞

**问题**：目录名直接用原值并把 `:` 换成 `_`。`a:b` 与 `a_b` 同目录；大小写不敏感的文件系统上 `Alice` 与 `alice` 同目录；Windows 会去掉目录名尾点与尾空格；Unicode 规范化差异也会合并身份。

**改法**（`backend/app/scheduled_tasks/business_memory/storage.py`）：隔离键三段统一经 `isolation_segment()` 编码成"可读前缀-原值摘要"，摘要取原值 UTF-8 字节的 SHA-256 前 16 位，不做任何折叠；原值仍先过 `safe_memory_segment` 校验（非空、长度、禁用字符、控制符）。身份缺失或全空白直接拒绝，不回退到共享范围。

**测试**（`backend/tests/scheduled_tasks/test_business_memory.py`）：

- `test_isolation_segments_never_collide`：8 组碰撞对（`a:b`/`a_b`、`Alice`/`alice`、`u1`/`u1.`、`u1`/`u1 `、`张三`/`张三 `、NFC/NFD、`CON`/`con`、`grp:1`/`grp:1 `），含大小写折叠后的比较，并验证编码稳定可复现。
- `test_different_owners_cannot_read_each_others_memory`：同一任务、同一来源，四个只在身份上不同的 owner 目录互不相同；其中一个整合并批准发布后，其余三个读不到候选也读不到已发布经验（`nothing_published`），身份缺失时构造存储直接报错。

## P0-2 江苏现场结论作废、更正、撤回后的案例资格与记忆引用失效

**问题**：案例取"最近一条带结论的完结反馈"。同一工单重复完结按工单号幂等，更正后的结论被丢弃；完结后平台作废或撤回，抓取器不再查询，旧结论永久有效。

**改法**

1. 有效结论由操作记录重放得出（`backend/app/services/jiangsu_smart_event_cases.py` 的 `platform_order_states`、`effective_field_conclusion`）。记录只追加不改写，每次读取时重放每张平台工单的当前状态：

   | 平台后续动作 | 追加的记录 | 对案例的影响 |
   | --- | --- | --- |
   | 同一工单以同一结论再次完结 | 不追加 | 版本不变 |
   | 同一工单以不同结论再次完结（更正） | 新的 `event_feedback`，旧记录保留 | 结论替换，版本变化 |
   | 同一工单再次完结时结论被清空（撤回） | 新的 `event_feedback`，不带 `field_conclusion` | 结论失效；未归档的事件不再是案例 |
   | 工单作废 | `platform_order_sync`，`order_status=Invalid` | 该工单结论失效 |
   | 已完结的工单又回到流转中（退回重做） | `platform_order_sync`，其他状态 | 再次完结前不作数 |

   多张工单都有有效完结时取最近完结的一张。已归档的事件不再接受平台回流，以归档时的有效结论为准。
2. 服务层按内容幂等（`record_platform_order_sync`）：同工单同结论才视为重复；结论变化追加新反馈取代旧结论，并照常排队增量研判。`has_field_result` 改为按当前有效结论回写，作废、撤回、退回重做后会清掉。
3. 抓取器完结后限期复查（`backend/app/fetchers/jiangsu_smart_event_platform_sync.py`）：已完结工单在 7 天内继续复查，每天至多一次；作废、更正、撤回、退回重做如实追加；结论未变不追加记录；详单不可用按间隔重试。超过 7 天或已作废的工单不再查询；未完结的工单优先占用每轮 50 个查询名额。
4. 记忆引用失效沿用共享层机制：读取前逐条核对引用案例的版本。案例不再是案例（`missing`）或版本已变（`changed`）时，对应经验整条不注入。

**测试**（全部经真实的服务层追加与抓取器路径，不用手写记录）：

- `test_conclusion_validity_follows_appended_platform_records`：更正、撤回、作废、退回重做、两张工单、归档后不再回流。
- `test_published_memory_stops_referencing_voided_corrected_or_withdrawn_cases`：归纳并批准后，引用的案例被作废、更正、撤回，引用核验分别变为 `missing`/`changed`/`missing`，经验不再注入。
- 抓取器 6 条：完结后追上作废、结论未变不追加并更正后追加、撤回、退回重做后按未完结跟踪直到再次完结、超出复查窗口停止、详单失败按间隔重试。

**遗留、需要业务确认**：工单在完结回流之后被作废时，事件状态保持"已反馈"，只清除 `has_field_result`。是否同时退回"待复核"并取消尚未执行的增量研判卡，没有擅自改动。

## P1-3 案例版本使用完整业务内容计算

**改法**：`BusinessCase.projection()` 才做展示截断（长文本 500 字、列表与字典 8 项、嵌套 3 层，均标明省略与原长度），`version` 与 `content_digest` 在构造时按完整内容计算。江苏适配器不再在构造前截断现场结论；去掉了 `source_version=event.updated_at`（事件上任何同步都会改它，却与结论无关），生效时间改为按全文取该结论最早一条反馈。

**测试**

- 共享层 `test_display_truncation_never_decides_the_version`：两个结论只在第 500 字之后不同，模型看到的投影完全相同，版本与输入指纹不同。
- 共享层 `test_projection_clips_structure_and_keeps_verified_flags_exact`：结构截断且布尔核实标记原样到达模型。
- 江苏 `test_version_uses_the_full_conclusion_not_the_display_projection`、`test_repeated_feedback_rounds_count_once_and_version_tracks_business_content`：全文定版本；叙事、附件、轮次、同步时间、回填工单号不改变版本。

同一结论作废后重新有效时版本回到最初（生效时间取该结论最早一条反馈），已发布经验不需要因此重新归纳、重新批准。

## P1-4 历史工作卡 scheduled_task_id 自动补写

**问题**：加载旧库时把所有 `ai_judgment` 工作卡的 `scheduled_task_id` 统一补写成智能事件任务，等于一次未经验证的归属迁移；此前按卡片字段判归属，补写过的卡片全部被当成本任务的案例。

**改法**

1. 删除该补写（`jiangsu_smart_event.py` 旧库迁移）。
2. 归属只认事件上持久化的研判结果：`ai_judgment` 或任一轮 `judgment_history` 写明出自本任务（`apply_task_execution` 写入的是定时任务 ID）。工作卡上的 `scheduled_task_id` 只用来区分两种排除原因：`no_task_ownership`（从未进入本任务）与 `ownership_unverified`（卡片写着本任务但没有研判结果佐证），都不计入案例，引用一律按失效处理。
3. 派发时的案例检索：列表索引里没有研判结果，先用卡片声称初筛，加载完整记录后逐个复核，未证实的剔除。数据库模式的初筛查询改名 `claimed_event_ids_async`，语义与文件模式一致。

**测试**：`test_ownership_and_eligibility_are_decided_from_authoritative_records`（含补写无佐证、实为别的任务研判、早期一轮由本任务研判三种情形）、`test_loading_legacy_store_does_not_assign_cards_to_the_task`（旧库加载后卡片没有被补写）、`test_independent_case_lookup_shares_ownership_check`（旧入口会带出未证实归属，来源入口剔除）。

## P1-5 后台 worker 的同步文件读取

**改法**（`worker.py`、`service.py`）：任务清单、任务定义、强制重建入口的任务读取全部经 `asyncio.to_thread`；同步读取函数只保留给整合流程在线程里调用。

**测试**：`test_worker_file_access_never_runs_on_the_event_loop` 走真实整合流程，逐次记录任务存储与业务记忆存储文件访问的调用线程，任何一次落在事件循环线程上即失败。

## P1-6 整理江苏未跟踪文件

江苏专属改动已全部提交，见提交清单。工作区只剩与本次无关的 `ZCODE_WORKBENCH_P0_REVIEW_6.patch` 与 `demo/`，未动。

案例视图的说明文档 `projects/jiangsu-ops/docs/智能事件案例的形成与复用.md` 已同步本次语义。

## 广东-7 三类信号的实际数据来源

两个例行审核任务**继续保持来源关闭**，没有放宽准入条件。补查结果写在 `projects/guangdong/docs/business-memory-source-mapping.md`：

- 有效归档、现场反馈、人工审核最终核定在上游运维平台（读源码）与溯源侧（已同步、未同步）的真实来源，附上游文件位置。
- 两条必须先由业务定性的反例：`VoidWorkRrderStatus` 作废路径把主表状态直接改成 `Finish`；审核超时会自动提交（`Extend9="1"`），这样的单子同样是 `Finish`。
- 字段映射表与样本。样本按表结构和代码取值推导，值是占位符，**不是生产记录**；真实脱敏样本需要在部署机用只读直查导出，本轮没有执行。
- 放宽准入前须由业务确认的 6 个问题。任一条确认之前，不申请把 `Mtc_OrderInvalidLog`、`BSD_VoidForm`、`SEC_CHECKSCORECNEMC` 加入直查白名单。

## 验收-8 回归与新增边界测试

| 范围 | 命令（均在 `backend/` 下） | 结果 |
| --- | --- | --- |
| 共享层业务记忆 | `pytest tests/scheduled_tasks/test_business_memory.py` | 55 通过 |
| 共享层定时任务全套 | `pytest tests/scheduled_tasks --deselect ...claim...` | 354 通过，1 条剔除 |
| 江苏专项 | `pytest tests/services/test_jiangsu_smart_event_platform_feedback.py tests/services/test_jiangsu_smart_event_business_memory.py` | 33 通过 |
| 江苏智能事件与定时任务回归 | 智能事件服务、抓取器、API、工具相关测试文件，`tests/scheduled_tasks` 全目录，3 个项目配置测试文件 | 1001 通过，1 条失败 |
| 广东合入后 | `pytest tests/scheduled_tasks/test_business_memory.py` | 55 通过 |

与本功能无关的既有失败，均已核对在整改前就存在于 HEAD：

- 剔除的 `test_event_claim_storage.py::test_only_one_claim_wins_for_same_task_and_event`：Windows 上 8 线程 `os.replace` 竞态，`origin/main` 1829e7477 基线即失败。
- `tests/project_config/test_jiangsu_plugins.py::test_single_delegation_is_reserved_for_heavy_tasks`：`delegation.py` 在 c9b7ed1e7 删除了"重任务"文案，测试没有同步；两个文件在本次改动中均未修改。

## 验收-9 三种模式的模型上下文与调用轨迹对照

脚本 `backend/scripts/business_memory_mode_evidence.py`（已提交），在 `agent.analyze` 边界用记录桩代替模型：任务定义、事件上下文渲染、案例来源、整合、读取、执行器全部是真实代码，数据落在隔离注册表，不派单、不归档、不发布、不调用模型。

产物：`projects/jiangsu-ops/docs/review-evidence/business-memory-mode-evidence.md`（及同名 `.json`）。复现：`python scripts/business_memory_mode_evidence.py --out <空目录>`。

| 模式 | 提示词字数 | 含经验段 | 注入 | 读取审计 | 整合检查 |
| --- | --- | --- | --- | --- | --- |
| off | 3886 | 否 | 0 | `mode_off` | 未执行 |
| shadow | 3886 | 否 | 0 | `shadow_not_injected` | `candidate_published` |
| active | 4161 | 是 | 1 条 273 字 | 引用全部有效 | `unchanged`（沿用 v1 后批准） |

- shadow 与 off 的提示词逐字相同（忽略执行标识）；active 只多出"历史业务经验"一段，插在"结果字段要求"之后、"可信事件上下文"之前。
- 调用轨迹：三次执行各有一条 `scheduled_task_business_memory_read`；shadow 另有归纳与整合两条，active 另有一条整合检查（`unchanged`）。读取审计同时写进 `runtime_metadata['scheduled_task']['business_memory']`。
- **未采集**：真实模型输出、系统提示词正文（由智能体按模式定义构建，不读取业务记忆元数据，三种模式相同）、前端右侧轨迹面板。

## 评审需要知道的行为变化

1. 平台查询量：每张已完结工单在 7 天内最多多出 7 次列表查询与详单查询。
2. `has_field_result` 现在会被回写为否；此前只置位不清除。
3. 更正与撤回会照常排队一次增量研判（与首次完结回流一致）；作废不排队。
4. 此前被补写过 `scheduled_task_id`、但没有研判结果佐证的历史卡片，现在按未证实处理，不再进入案例与派发比较。确属本任务的旧事件只要研判结果还在，归属不受影响。
5. 智能事件默认任务关闭了执行摘要入库与近期摘要注入；启动同步会把"由项目默认任务创建"的已部署任务的这项配置一并刷新。

## 未验证项

- 真实模型的归纳质量、真实执行下的最终交付与右侧轨迹面板。
- 部署机的持久化任务配置、平台真实的状态跃迁（退回重做在江苏平台上是否会出现、以什么状态值出现，未取得数据佐证）。
- 数据库模式下归属初筛 SQL（`claimed_event_ids_async`）未在真实数据库上执行；本机只有文件模式的测试覆盖。
- 广东真实脱敏样本未导出。

另有一处与本次无关的既有问题，供owner判断：`_apply_task_execution_locked` 用 `event["ai_judgment"]["task_id"]`（定时任务 ID）去匹配工作卡的 `task_id`（`task:<hex>`），永远匹配不上，`judgment_history` 里的 `reason` 因此总回落为 `first_round`。本次没有改。

## 后续调整（2026-12-22）

以下两点在本文之后有改动，现行口径以《智能事件案例的形成与复用》为准，上文保持第一轮整改时的原样。

1. P0-2 第 3 条与"平台查询量"：超过 7 天复查窗口或事件归档后，被本任务最新候选经验或已发布经验引用的工单仍会低频复核，每 7 天至多一次，每轮预留至多 5 个名额；复核经 `record_case_recheck` 追加"案例来源复核"记录，只更新案例依据。
2. P1-3 末段：结论作废、撤回或退回重做之后重新生效时，版本不再回到最初，而是作为新的生效阶段变化；已发布经验对旧版本的引用随之失效，按新结论重新归纳。

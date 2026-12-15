# 江苏工具整改与验收

适用分支 `project/jiangsu-ops`。2026-12-15 交接。项目真实环境尚未执行。先按 backend/docs/project-ownership.md 同步 main，核对当前分支、解释器、项目清单和本项目数据目录。遵循 backend/docs/tool-development.md、query-tool-development.md 和 deployment-rules.md。

## P2 核对查询失败和空查

c793ea480 的 backend/app/tools/query/jiangsu_cube_metrics/tool.py 异常分支约第 669 行返回 success=false、data=[]，缺少显式 status 和 metadata。按失败无数据约定改为 failed、false、null，保留脱敏阶段与原因。检查成功分支和适配结果，不能靠空列表推断失败或成功。

固定运维站点与日期，比较正常明细、零行、count=0、均值 NULL、恰好达到 limit 和超一行。验证额外行仅用于判断截断，源端计数与展示数分开。对照 jiangsu_ops_sql_query、jiangsu_ops_metrics 的相同业务口径。

## 写工具待验

检查 backend/app/tools/jiangsu/work_order_dispatch.py、device_control.py 和 submit_smart_event_judgment.py。用隔离目标或模拟客户端验证审批缺失、重复提交和提交后超时。记录真实调用次数、受理标识和回执核对路径。状态未知时先查回执，不重复派单或控制设备。

## 验收记录

同步共享层后核对 todo_read、todo_write 在授权模式各出现一次，旧白名单及禁用配置仍生效。grep 使用 context_lines，委派使用 context_str。项目工具核查注册、插件启停和实际入口，关闭时不可调用。

每个案例记录分支提交、脱敏对象、固定时间窗、原始问题、源端证据、调用次数。沿同一调用对照原始结果、适配、会话投影、下一轮模型请求、右侧轨迹与最终回答。已执行零行为 empty，统计零值为 success，部分范围失败为 partial，未执行或全部失败为 failed。用隔离测试模拟异常。仅修复证据支持的偏差，补回归测试，未验证项单列。

## 2026-12-15 整改执行记录

执行分支：`project/jiangsu-ops`。先同步 main：合并 `be1add44`（修正共享工具参数与待办命名、grep 隔离并区分空查和失败）为 `7973f586b`，随后取回本文档（`93816ecbf`）。规范引用勘误：文首所列 `backend/docs/project-ownership.md`、`tool-development.md`、`deployment-rules.md` 三个文档在仓库中不存在（四个项目的评审交接文档为同一模板引用），实际依据为 `backend/docs/query-tool-development.md` 与既有项目取舍（`unavailable` 状态保留、操作类工具不套行数规则、通用异常只给类别）。

### P2 查询失败与空查（已整改）

改动（`backend/app/tools/query/jiangsu_cube_metrics/tool.py`，子类 `jiangsu_ops_metrics` 继承同路径）：

- 异常分支：`success=false, data=[]` → `status="failed", success=false, data=null`，metadata 带 `tool_name/cube/failed_stage/reason`；摘要只给脱敏原因（httpx 超时/网络 → 语义层超时/连接失败；自抛 RuntimeError 保留可自愈细节：HTTP 状态码、语义层业务错误截 200 字；其余经 `describe_query_failure` 只按类别），完整异常只进日志。审计列沿用既有 `ok/error` 取值不变。
- 参数校验分支（父类与子类 order 校验）：补 `status="failed"` + metadata，`data` 保持 null。
- 成功分支：显式 `status`（零行 `empty`、有行 `success`）+ metadata（row_count/truncated/limit/quality_status/data_as_of）；零行摘要改为「查询完成，当前条件匹配 0 行」。
- 适配层核对：无 status 的结果走转换路径（success=false → failed），不再依赖；多取一行仅用于截断判定（`results[:limit]` + `truncated` 标志），展示 `count` 与截断提示分开。

回归：`tests/test_jiangsu_ops_metrics_tool.py` 新增 8 条（失败分类脱敏、零行 empty、统计零 success、连接失败 data=null、HTTP 502 只留状态码、缺密钥未执行、参数校验 failed、子类 order 校验形态），文件 27 条全过。

### 真实环境边界用例（只读，2026-11-01..2026-11-30 故障单按城市）

| 案例 | 实测 |
|---|---|
| 正常明细 | 13 城市 171 单，`status=success` |
| 零行（不存在城市过滤） | `status=empty`、`success=true`、`data=[]`、摘要「当前条件匹配 0 行」 |
| 统计零值 | 13 城市 `overdueCount=0`（故障单无计划完成时间恒 0）且 `count>0`，`status=success` |
| 均值 NULL | 本窗口无 NULL（各城市均有可评估响应单）；NULL 语义由单测覆盖（保留 NULL 不填 0） |
| 超一行（limit=2） | `count=2`、`truncated=true`、摘要声明已达上限且匹配行数更多 |
| 恰好达到（limit=200） | `count=13`、`truncated=false` |
| 子类同口径对照 | `query_jiangsu_ops_metrics` 与父类逐城市一致 |
| mart 同口径对照 | `execute_jiangsu_mart_sql` 同窗口逐城市一致（13 城 171=171；与源库 174 的 3 单差异为 `OrderStatus='Invalid'` 业务口径排除，见 source-direct-query-20261201.md §8.2） |

审计调用：语义层/mart 只读验证共约 13 次（含两次脚本参数修正重跑），均入 `jiangsu_sync.query_audit`（user_id 为空的独立进程审计行）。

### 写工具行为验证（隔离目标，未触真实业务写入）

| 工具 | 审批缺失 | 重复提交 | 提交后超时/状态未知 | 受理标识与回执路径 |
|---|---|---|---|---|
| `jiangsu_prepare_fault_work_order` + 确认路由 | 工具只出草案（`pending_confirmation`），平台创建仅在 `POST /api/jiangsu/work-order-drafts/{id}/confirm` 且需登录态；开关类无工具侧创建通道 | 确认后状态翻转为 `confirmed`，二次确认 409（新增测试）；**新增创建前回执核对**：平台已有同标题同窗工单时 409 拦截并留审计（回执读取失败不拦截写入） | 平台创建超时 → 502、草案保持 `pending`、审计记 `draft_confirm_failed`，不翻转状态（新增测试） | 工单号经 `resolve_created_order_code` 按 uniqueCode 复查取得；审计 `work_order_dispatch_audit.jsonl` 记 draft_prepared/confirmed/failed/blocked_duplicate |
| `jiangsu_prepare/execute_device_control` | 开关类（质控阀/电源与一切 on/off）整体禁用，仅空调温设可执行且需 `confirmed=true` + 会话绑定令牌 | 令牌单次消费：复用/跨会话/过期均拒绝（新增测试）；超时后同令牌不可重放，须重新生成待确认指令 | **新增**：请求未完成时摘要明确「平台是否已执行未知」，指引先 `jiangsu_get_device_control_state` 查状态回执，勿重发原指令（原仅报执行失败） | 受理后自动 `GetQCStateInfo` 复读（新增测试断言调用序）；`device_control_audit.jsonl` 记 accepted/service_response/recheck_response |
| `jiangsu_submit_smart_event_judgment` | 仅受信定时任务上下文可提交（task/execution/claim/派发令牌六项一致性校验，`test_rejects_stale_or_mismatched_execution` 六参数化用例） | 幂等：同轮重复提交返回同一版本，变更内容被拒（「本轮已提交」，既有测试） | 无外部提交（内部落库），无超时回执问题；N/A | 落库记录 review_id/version 即受理标识 |

### 共享工具面核对（合并 be1add44 后）

- `todo_read`/`todo_write` 在授权五模式（assistant + 四会商角色）各出现一次，专业模式不可见，各模式工具面无重复项；旧名 `TodoRead/TodoWrite` 经共享别名归一仍可声明（禁用配置旧名同样生效）。回归：新增 `tests/project_config/test_jiangsu_shared_tool_surface.py` 5 条；`test_jiangsu_assistant_mode` 角色白名单断言更新为新名。
- grep 参数契约 `context_lines/context_lines_before/context_lines_after`（旧名不进模型面）；委派 `call_sub_agent` 仅 `context_str`。回归：同文件断言。
- 插件启停：`test_jiangsu_plugins::test_turning_off_a_default_pack_removes_only_its_tools` 证明关闭能力包后其工具移出 resident/deferred 面（关闭即不可调用）。
- 合并带入的存量红清零：`test_jiangsu_plugins::test_declared_method_skills_are_discoverable_and_readable` 因 main `389bb4a84` 给 compute 包新增 `skill-authoring` 技能，项目期望集已补（干净临时 worktree 对照定责后修改）。

### 本轮未动项与遗留

1. 模型侧轨迹层前后对比（同一调用的原始结果→适配→会话投影→下一轮模型请求→右侧轨迹→最终回答）未做：需真实对话轨迹，验收依据为评测规划 P1（`agent-evaluation-plan.md`），单列待办。
2. 正式业务写入（派单/反控/结论提交到真实对象）按方案保留未执行，仅隔离验证。
3. 现场树另有 6 条与本次整改无关的红，定责如下（临时 worktree 对照 7973f586b 与 5f3ee5db）：
   - `test_loader`（station fault automation surfaces）、`test_scheduled_task_isolation`、`test_agent_mode_context_budget`（`execute_jiangsu_mart_sql` schema 10037>10000）：均为工作树未提交改动所致（未跟踪的 `scheduled_tasks/jiangsu_sync_consistency_weekly.json` 与 mart 工具描述 dirty 改动 +37 字符），随该在途工作提交时收敛，本轮不动他人文件。
   - `task_tool_registry_test` ops 两例与 `test_call_sub_agent_improvements` 一例：合并前即红、仅 `PROJECT=jiangsu-ops` 环境红（默认项目通过），属项目上下文敏感的共享测试，修法应回合 main，已单列。
4. `execute_jiangsu_mart_sql` 失败分支仍是 `success=false, data=[]` 形态（无 status/metadata）：与 P2 同类偏差，但该文件当前有他人未提交改动，避免同文件并行施工，留待其提交后按同模式整改。

| 案例 | 源端事实 | 修复前后状态及摘要 | 模型与交付核对 | 调用次数 | 结论 |
|---|---|---|---|---|---|
| 查询失败语义（jiangsu_query_metrics/query_jiangsu_ops_metrics） | 异常分支 `success=false,data=[]` 无 status/metadata（c793ea48，669 行） | 前：适配层推断 failed、原始异常文本进摘要；后：`failed/false/null`+metadata+脱敏原因，审计不变 | 隔离测试 8 条（含 502 只留状态码、缺密钥未执行、零行 empty/统计零 success 区分）；适配与契约 `validate_result` 通过 | 单测隔离模拟；真实调用计入下两行 | 已整改 |
| 边界用例（2026-11 故障单按城市） | 语义层 13 城 171 单；mart 同窗口 171；源库 174（3 张 Invalid 口径排除） | empty/success/truncated/恰好达到全部按新语义返回，零行摘要改「当前条件匹配 0 行」 | cube(父类)=子类=mart 逐城市一致；额外行仅判截断，count 与截断提示分开 | 语义层 6+mart 1+对照 2+脚本修正重跑 4 ≈ 13 次（均已审计） | 通过 |
| 工单派发链 | 草案-确认-创建三段；创建接口仅返回布尔 | 二次确认 409（新增）；创建前回执核对拦截疑似重复（新增）；超时 502 且草案保持 pending | 路由级隔离测试 4 条；平台调用次数断言恰好一次 | 隔离（mock 平台客户端），真实写入 0 次 | 通过（防重复加固） |
| 设备反控 | 开关类禁用；令牌会话绑定 | 令牌单次/过期/跨会话拒绝（新增）；超时摘要改「是否已执行未知」+先查状态指引（新增） | 受理后自动回读断言；超时后旧令牌不可重放断言 | 隔离（mock QC 客户端），真实控制 0 次 | 通过（状态未知语义修正） |
| 智能事件结论提交 | 受信定时任务上下文+派发令牌 | 既有幂等与六项上下文校验测试继续通过 | 重复提交同版本、变更被拒、非受信通道拒绝 | 隔离（文件存储夹具），真实提交 0 次 | 通过（无新偏差） |
| 共享工具面 | main be1add44 更名/隔离 | todo_read/todo_write 授权模式各一次；grep context_lines；委派 context_str；禁用与别名归一仍生效 | 项目面回归 5 条新增 + assistant/plugins 测试全过；skill-authoring 存量红清零 | 静态注册面核对 | 通过 |

## 2026-12-15 晚补充整改（全量工具审查后）

在首轮整改基础上对 147 个注册工具做全量合规审查（运行时 schema + 静态 AST + 逐项人工核实），随后完成三轮修复，均已推送并成对重启上线（21:17:37、22:13:00 两次，单代/健康均通过）：

- `19e1f50c5`（项目分支）：外置失效修复（`jiangsu_query_statistics`/`jiangsu_fetch_city_data`/`jiangsu_fetch_district_data`/工单草案补 `requires_context=True`，外置生效时摘要说明样本量与 file_path）；`execute_jiangsu_mart_sql` 全分支 `failed/false/null`+显式 status（零行 empty）+按 SQLSTATE 脱敏；`jiangsu_query_metrics` 目录分支补 status/metadata；11 个工具参数补 description；`station_type` 条件默认不再发布固定 default；回归 `test_jiangsu_tool_contract_review.py` 14 条。
- `721a07a98`（项目分支）：两核心查询工具描述收敛——`execute_jiangsu_mart_sql` 删除内联 MART/ODS 契约全文（schema ~9.6K→879 字符），`jiangsu_query_metrics` 删除内联语义目录（6771→2095 字符）；路由三件套与红线留在描述；用法指引“调用前先 `describe_cube`/`describe_table`”；`describe_cube` 返回 `members`（成员名+中文速查）、`describe_table='<表名>'` 返回 `contract`（该表完整契约行，按需按表读）；未知成员错误改为相近成员召回+类型不符提示+describe 指引。预算守门 `test_agent_mode_context_budget` 转绿。
- 共享层（main `e7e0a0d12`、`069565b84` 协作者；本会话 `5a5f6662e`）：恢复 `tests/core/test_async_no_blocking_calls.py` 守门测试（修 2 处解包 bug）并修复 9 处 async 内同步阻塞调用（upload SVG 转码、remote_embedding 同步 encode、ops_work_order_audit pyodbc、bash_tool bash -n、query_city_standard_report requests×2+同步链）；`list_session_resources` 补 UDF 五字段/失败 `data=null`/零匹配 empty/存储异常日志；`get_observed_meteorology` 失败 data=null；`write_file`/`create_scheduled_task` 写操作 `concurrency_policy=serial`。
- 合并：`869866361`（origin/main → project/jiangsu-ops），冲突 `get_weather_data/tool.py`（保留江苏 district 查询 + main 逐城失败隔离/缺测 null）与 `sql_validator.py`（保留项目 SELECT INTO 拦截 + main 多语句字面量剔除/危险函数黑名单/逗号多表校验）均合并双方。
- 回归：合并后江苏+项目配置+共享合规套件 1039 过/4 跳过，27 红均为已知存量（23 条 `test_jiangsu_smart_event*` 跨文件状态污染——单跑 102 全过；2 条未跟踪 `jiangsu_sync_consistency_weekly.json` 引发的 loader/定时任务断言；1 条环境敏感 `test_jiangsu_operations_analysis_tools`；1 条 `test_jiangsu_smart_event_automation`）；共享 `main` 树同批相关测试 605 过，另 23 红在干净 `069565b84` 基线同样红（存量，与本轮无关）。并发会话的 `jiangsu_cube_metrics` 两处目录标题文案仍留工作区未提交。
- 仍未动（低优先级）：通用文件/网络工具（read_file/edit_file/list_directory/search_files/list_skills/view_skill/web_search/web_fetch 等）无显式 UDF status（靠适配层推断，不属查询类规范强制）；共享树 23 条存量红；模型侧轨迹对比 F 流程评测（评测规划 P1）。

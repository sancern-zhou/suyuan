# 江苏运维源库直查改造实施记录（2026-12-01）

## 1. 最终架构

参考广东最终形态，江苏一次性采用以下数据分工：

- **source_only**：原始事实只通过 `execute_ops_sql_query` 查询源库，本地同步、dbt source 和 ODS fallback 退役。
- **hybrid**：原始事实、字段级核对和本地窗口外历史可直查；本地副本继续供派生 mart、统一维度或自动证据链使用。
- **local_derived**：保留派生指标和统一业务口径，不因源库可直查而删除。
- **local_dimension**：保留站点、设备、人员、字典及 SCD2 历史。
- **observation_history**：仅 201 个告警/动环站级分片和门禁 API 历史；不进入自由 SQL 白名单。

访问策略唯一人工来源是 `data-ops/sync/datasets/_source_table_registry.yaml`，编译产物是 `generated/access_policy.json`。策略同时驱动同步守门、dbt 依赖、ODS fallback、源库白名单、最小授权模板、DQ 和维护工具。

最终登记 271 个对象：248 个运行时 SQL Server 配置表、1 个门禁 API 输入、22 个本地 dbt 数据集。

| 策略 | 数量 |
|---|---:|
| source_only | 6 |
| hybrid | 25 |
| local_derived | 18 |
| local_dimension | 20 |
| observation_history | 202 |

31 张 source_only/hybrid 非分片表进入源库直查。6 张 source_only 为：

- `bsd_supply`
- `mtc_dataentry`
- `mtc_dataentry_data`
- `mtc_fault`
- `opa_qcqa_deduction`
- `qc_historymonthresultoverview`

这些表无保留模型、Cube、SCD2 或本地自动消费者，已从夜间全量和对账清单、dbt sources、本地 ODS fallback 中移除。运行时 `sync_config.json` 可以继续保存其源表登记，但 `sync_table.py` 会在读取配置或连接数据库之前拒绝同步它们。

没有删除任何仍有消费的 mart 或 Cube。

## 2. 查询与审核实现

### 2.1 江苏源库工具

`backend/app/tools/query/jiangsu_ops_source_contract.py` 提供：

- 三库 `opa_product_data / air_province_data / air_province_bsd` 按表自动路由；
- 跨库 JOIN/UNION、三段式引用、错误数据库和非白名单表显式拒绝；
- `describe_table='tables'` 离线白名单索引；真实 describe 只取字段，不读取样例行；
- 大表按策略强制业务键或时间字段过滤；
- `limit+1` 真实截断检测，空、错、截断分别返回；
- `data_source/database/queried_at/row_count/truncated/coverage_status/source_tables` 元数据；
- 复用 `jiangsu_sync.query_audit` 的持久审计，参数 JSON 记录 session 与源表；
- 缺 OPS 配置、策略损坏或源库失败时不回退共享默认白名单、通用 SQL Server 或旧 ODS。

工具已接入问数、工单审核、智能巡检、故障诊断及相关数据子模式。常规指标仍优先走本地 mart/Cube。

### 2.2 例行工单审核

`ops_audit_source.py` 使用固定参数化 T-SQL 读取工单、任务、规则项、RF 表单、流程、附件和工作流，整批经一次 `asyncio.to_thread` 隔离。

`ops_audit_review.py` 保留原表单翻译、规则引擎、报告输入和两个工具契约，改为：

- 原始事实来自源库，不再使用本地原始 ODS 或固定同步窗口下限；
- 站点/设备/城市使用 `dim_station/dim_device`；
- `OperationUnitID` 通过 `dim_person.department_code` 解析部门名称；近期 200 张样本与该统一维度 200/200 匹配，而旧 `bsd_maintenanceunit.code/id` 均为 0；
- 维度键去首尾空格并做大小写归一化，覆盖证据仍保留原始标识；
- 空、错、截断、关键事实缺口和维度缺口显式记录，不完整批次不能 `report_ready`；
- 每次执行在现有数据 registry 写不可变 `source_dataset.json`、`coverage.json`、`manifest.json`，同执行 ID 不覆盖历史。

## 3. 共享安全底座

共享 `execute_sql_query` 已补：

- `SELECT ... INTO` 及其空白/换行/大小写变体拒绝，避免误伤字符串与标识符；
- 最外层 `TOP(limit+1)`，CTE、子查询、UNION、顶层 ORDER BY 不绕过行数限制；
- 真实截断状态，最多返回 1000 行；
- `Connection.timeout` 语句超时。生产本机 pyodbc 5.2.0 的 Cursor 没有 `timeout` 属性，回归测试桩已按真实 API 建模；
- 超时和取消时 best-effort `Cursor.cancel()`/连接关闭；
- 每源库、每进程的线程信号量，同进程不同事件循环共享上限，等待超时显式过载；
- describe 参数化、大小写/schema 一致，不返回白名单外表名或样例行。

并发限制不是 web/worker 多进程之间的全局硬限制；原生 ODBC 调用能否立即取消取决于驱动和 SQL Server。

## 4. 已执行验证

- 共享与江苏直查/审核/契约组合回归：**120 passed**。
- 访问策略：**13 passed**。
- 静态 DQ：**6/6 通过，failed=0**，不连接或写入数据库。
- 江苏全模式上下文预算：通过。
- dbt `parse --no-partial-parse`：通过；未运行模型。
- 真实源库低影响元数据核验：三库 31 张表、所有登记业务键/时间字段及审核必需列均存在；`TOP (?)` 参数化可用；未读取业务行。
- 真实只读审核取数：最多 1 张工单的首批被正确识别为截断；随后按完整工单号精确复查，源库 `complete、truncated=false`，任务、表单、流程、附件、工作流查询均成功。
- 源库事实 + 本地维度完整组装：`complete`，维度缺口 0、关键事实缺口 0、失败表 0；未输出或持久化该业务工单内容。
- 项目配置全量相关套件：28 passed；另有 3 项在精确基线 `d2b3efe0` 上同样失败的存量问题（两项 fetcher 清单、一项助手工具顺序），不是本次新增回归。

仓库说明提到的 `tests/core/test_async_no_blocking_calls.py` 在当前分支不存在，未将其计为已执行；实际审核源库取数已通过 `asyncio.to_thread` 路径验证。

## 5. 部署顺序（维护窗口）

1. 按分支规范先将共享安全改动回合 main，再合并/发布江苏项目改动；不得只在项目分支长期持有共享实现。
2. 由安全或平台管理员单独 provision 专用登录。使用 `generated/source_readonly_grant.sql` 审核三库最小 SELECT 授权；模板默认 `DryRun=true`，不得复用历史同步账号。
3. 按 `sync/source_query.env.example` 在受保护的 `.env.jiangsu-ops` 配置独立 OPS 凭据、TLS 和超时/并发。`OPS_SQLSERVER_DATABASE=opa_product_data`，其他两库由表级策略自动路由。
4. 执行现有 `data-ops/deploy-to-runtime.cmd` 发布同步代码与 CMD。该脚本只增改不删；本批没有运行时模型文件删除需求。
5. 部署后端并成对重启 web/worker 后，检查工具注册仅一次、访问策略 `--check`、静态 DQ、源库白名单索引、单笔审核及 `query_audit`。
6. 重启后的智能事件水位继续按江苏既有运行手册检查和回拨；本改造不改变该既有要求。
7. 观察 5 分钟、夜间和小时任务日志。6 张 source_only 不应再出现新的同步/水位写入，其余保留链路和 DQ 必须继续正常。

## 6. 物理清理与回滚

本次没有执行 DROP、授权或运行时调度修改，6 张本地物理表仍保留。

`maintenance/source_only_maintenance.py` 默认 dry-run：

```cmd
python maintenance/source_only_maintenance.py cleanup
python maintenance/source_only_maintenance.py rollback
```

物理 cleanup 必须同时提供 `--apply` 和审核后的 confirmation JSON，校验策略版本、完整表集合、窗口、审批人、有效期和源库验证证据；逐表保存有界业务键清单，DROP 不带 CASCADE，保留同步日志、查询审计和 DQ。

Rollback 不使用含糊的 `--full`：按每张表明确的半开时间窗读源库，重建到独立 staging schema，核对源端删除键，再用一个短事务原子换名并保留旧表备份。完成后必须人工把注册项改为 hybrid、重新生成全部产物并恢复对应夜间批次；脚本不会自行修改策略或重启服务。

## 7. 过渡运行记录（2026-12-02）

专用只读登录暂未 provision，按用户决策采用广东形态过渡：OPS_SQLSERVER_* 复用同步凭据直连源库（driver18 + Encrypt=yes + TrustServerCertificate=yes，服务器证书链自签故需 trust）。

**重要事实修正：同步账号 develop2 实测为 sysadmin**（三库 db_owner/db_datawriter/db_ddladmin 齐全，fn_my_permissions 实证），并非 sync_config 示例注释所称的只读账号。当前防写唯一屏障 = 应用层 SELECT 强制链（词法门禁非对抗边界，已知盲区：逗号 FROM 列表与 CROSS APPLY）；sysadmin 凭据在同一台机器上 sync_config.json 本就持有，env 未扩大机器级暴露。

端到端实测（00:28，真实源库）：白名单索引 31 张（opa 20/bsd 3/data 8）；rf_RuleItem 真查 success + 自动路由 opa_product_data；白名单门（sys_user 拒绝）、错库门（database 与路由不一致拒绝）通过；query_audit 审计落库正常。**预算门空转**：registry 未给任何表标记 requires_filter（0 张），『大表强制业务键/时间过滤』尚未实际生效，仅靠 TOP 1000 行上限与 30s 语句超时兜底——待给 mtc_working_order/mtc_taskitem/mtc_dataentry/rf_common 等真大表补标记并重新生成策略。

待办：①平台侧或经授权后用现有管理凭据创建 jiangsu_ops_agent_ro 并执行 source_readonly_grant.sql，然后替换 env 凭据（备份 .env.jiangsu-ops.bak-20261202-pre-ops-direct-query）；②补 requires_filter 标记。

## 8. 2026-12-14 补充：原始工单量与 mart 的边界

- 现象：平台 11 月省乡镇站巡检工单 281 张，`mart_routine_order_analysis` 只有 273 张。差集 8 张在源库 `mtc_WorkingOrder.UpdateTime` 为 NULL，按 `UpdateTime` 增量永远取不到；这是同步缺口，不是平台口径不同。
- 已修复：`mtc_working_order` 增量改为 `COALESCE([UpdateTime], [CreateTime])`，全量模板的 NULL 行按 `CreateTime` 限定窗口；回填 2026-06-01 以来数据后，宽表 273→281。
- 路由边界（此后按此执行）：工单**存在性/类型/状态、原始建单量/清单**优先 `execute_ops_sql_query` 直查源库 `mtc_working_order`（站点类型 join `bsd_station` 或 `dim_station`）；`mart_work_order_analysis` / `mart_routine_order_analysis` 只用于需要任务项填报、形式闭环、节点数、响应/恢复/重复故障等派生指标的分析，不能代表源库工单全集。
- `mtc_working_order` 仍保留 hybrid：本地副本继续服务两个派生 mart 与 `ops_audit_review`，不降级为 source_only；但“同步层价值”只在派生指标与审核链路，原始量不依赖它。
- 同类风险：`pw_taskitem` 等仍按 `UpdateTime` 增量的表没有 NULL 兜底，后续发现巡检任务项计数不一致时先查源库 `UpdateTime IS NULL`。

### 8.1 全量时间列增量表审计（2026-12-14）

运行时 `sync_config.json` 共 9 张按时间列增量的表，逐表核查结果：

| 表 | 增量列 | 源库 NULL 情况 | 处理 |
|---|---|---|---|
| `mtc_working_order` | `UpdateTime` | 11 月省乡镇 8 张单 NULL | 已改 `COALESCE(UpdateTime, CreateTime)` + 回填 |
| `pw_taskitem` | `UpdateTime` | 当前 0 行 NULL（窗口内 50,864 行） | 预防性改 `COALESCE(UpdateTime, CreateTime)` + 回填 |
| `bsd_station` | `updatetime` | **964/1509 行 NULL** | 改 `COALESCE(updatetime, createtime)` + 全量重载 |
| `alm_summary` | expr | `COALESCE(removetime, handletime, alarmtime)` | 已安全 |
| `mot_alarm` | expr | `COALESCE(cleartime, alarmtime, createtime)` | 已安全 |
| `rf_common` | expr | 五个时间戳取 MAX | 已安全 |
| `log_device` | `timepoint` | 0 NULL；`daily_full` | 不改 |
| `opa_kq_attendance` | `createtime` | 0 NULL | 不改 |
| `qc_backorderarrangelog` | `create_time` | 0 NULL；`daily_full` | 不改 |

规则：新增按时间列增量的表，若该列可空，必须配置 `incremental_expr` 的非空兜底（优先 `COALESCE(UpdateTime, CreateTime)`）或 `full_window_days`/`daily_full`；`initial_where_tpl` 的 NULL 行也要按窗口内的创建时间限定，避免全量回填把历史 NULL 行全部拉入。

守门：`python projects/jiangsu-ops/data-ops/sync/check_incremental_null_safety.py` 会静态扫描运行时 `sync_config.json`，对裸 `UpdateTime`/`updatetime` 增量且无 expression 的表告警。2026-12-14 实测 9 张时间列增量表全部通过（`opa_kq_attendance.createtime` 仅提示确认非空，源库实测 0 NULL）。

### 8.2 源库 / ODS 三方对账（2026-12-14）

新增 `python projects/jiangsu-ops/data-ops/sync/check_source_consistency.py`，按“源库窗口缺失 / ODS 残留 / 窗口外历史”三类核对关键表。残留清理用 `python projects/jiangsu-ops/data-ops/sync/cleanup_stale_rows.py`（默认 dry-run，`--apply` 执行；自动备份到 `jiangsu_sync.stale_backup_<table>_<timestamp>`）。2026-12-14 清理后实测：

| 表 | 源库窗口 | ODS | 缺失 | ODS 残留 | 窗口外历史 |
|---|---:|---:|---:|---:|---:|
| `mtc_working_order` | 10,601 | 32,136 | **0** | 0 | 21,535 |
| `pw_taskitem` | 50,871 | 50,871 | **0** | 0 | 0 |
| `mtc_taskitem` | 52,663 | 181,133 | **0** | 0 | 128,470 |
| `mtc_working_order_detail` | 32,245 | 119,509 | **0** | 0 | 87,264 |
| `bsd_station` | 1,509 | 1,509 | **0** | 0 | 0 |
| `log_device` | 1,411 | 1,411 | **0** | 0 | 0 |

结论：关键表源库窗口内**无缺失**，ODS 残留已清理完毕。清理前 `pw_taskitem` stale=414、`mtc_working_order_detail` stale=6、`log_device` stale=20；`cleanup_stale_rows.py --apply` 已按源库全量主键重新计算、备份到 `jiangsu_sync.stale_backup_<table>_20261214_165103` 后删除，复跑对账 stale=0。原始量/清单仍以源库直查为准；mart 派生指标重建后与源库窗口一致。

`log_device` 是 `daily_full` 表：02:30 日更之后源库新增的行会显示为 `lag`（预期滞后），不计入 `missing`、不判失败；等待下一次日更或手工 `sync_table.py log_device --full` 即可。其余 5 张表为 strict，`missing>0` 才判失败。

口径差异说明：
- 11 月故障单源库/ODS 均为 174，`mart_work_order_analysis` 为 171：3 张 `OrderStatus='Invalid'` 且无完成时间，mart 按业务口径排除，不是漏同步。
- 11 月巡检任务项清理后源库/ODS/mart 均为 7,862；按省乡镇站正确关联键 `uniquecode` 核对，三方均为 2,449。`pw_TaskItem.StationCode` 不能直接关联 `bsd_station.stationcode`，正确键是 `uniquecode`。
- `log_device` 清理后 ODS 1,411 与源库窗口一致；该表为 `daily_full`，源库当天 10:31 的新行需等下一次 02:30 日更，或手工 `--full` 立即补齐（本次已手工补齐）。

# 定时任务案例库现状审计（2026-12-21）

审计范围：广东生产环境（`backend/backend_data_registry_guangdong/scheduled_tasks/`）的定时任务案例库与长期记忆，含生成链路（`history_learning.py`）、存储（`task_case_storage.py`）、注入（`task_executor.py`）与检索工具（`search_scheduled_task_history`）。目的：回答案例库是否产生真实价值、实际质量如何、下一步优化方向。

## 一、机制现状

数据流（`backend/app/scheduled_tasks/history_learning.py`）：

1. **执行前注入**：`build_history_section()` 渲染「## 历史执行记忆」段 = 长期记忆 MEMORY.md（截断到 `memory_char_budget`=4000 字符）+ 最近 3 条案例（旧→新）+ 使用要求，拼进任务 prompt。
2. **执行后案例入库**：每次执行先确定性提取（状态/产出/错误），再走一次 LLM 蒸馏（`call_llm_with_json_response`，JSON 通道）生成 `case_brief`/`findings`/维度标签，写入任务专属 `cases.jsonl`（上限 1000 条）。蒸馏失败降级写 summary。
3. **长期记忆按日巩固**：`maybe_consolidate_daily_memory()` 用水位（`last_memory_consolidation_date`）把上次巩固以来的全部案例交给 LLM 重写 MEMORY.md（普通 `chat()` 调用，原文落盘）。
4. **主动检索**：执行中 Agent 可调 `search_scheduled_task_history` 工具按关键词/状态/日期检索本任务案例库。

存储位置：`scheduled_tasks/memory/{task_id}/`（cases.jsonl + MEMORY.md + memory_meta.json），任务间互不共享。

## 二、数据盘点（生产库，2026-12-21）

14 个定时任务中 5 个启用了 `history_learning`，其余（小时采集、4 个视觉审核、停用的预警/月报/根因诊断等）未启用。

| 任务 | 频率 | 案例数 | 案例跨度 | 蒸馏成功 | MEMORY.md 现状 |
|---|---|---|---|---|---|
| 常规站例行工单审核（gd_routine_work_order_audit） | 每周一 | 12 | 11-09 → 12-21 | 12/12 | 4000 字符，思考原文开头，0/6 骨架小节 |
| 组分站例行工单审核（gd_sup_station_work_order_audit） | 每周一 | 8 | 11-09 → 12-14 | 8/8 | 4000 字符，思考原文开头，骨架小节埋在思考文本后 |
| 常规站审核月度复盘（gd_ops_audit_monthly_retrospective） | 每月 1 日 | 2 | 11-16 → 12-01 | 2/2 | 4000 字符，中文思考原文开头，3/6 小节 |
| 组分站审核月度复盘（gd_sup_station_ops_audit_monthly_retrospective） | 每月 1 日 | 2 | 11-16 → 12-01 | 2/2 | 4000 字符，英文思考原文开头，0/6 小节 |
| 常规工单审核盯办（plan_34929e…，已停用） | 每日 | 6 | 10-30 → 11-04 | 6/6 | 4000 字符，英文思考原文开头，0/6 小节 |

关键计数：

- 案例合计 **30 条，蒸馏成功率 30/30 = 100%**（JSON 通道稳定，`case_brief` 全部为业务判定 + 关键数字，无流程性废话）。
- MEMORY.md **5/5 恰好被截断在 4000 字符**（`memory[:4000]`），**5/5 以模型思考原文开头**（4 份英文 "We need…/Let me…"，1 份中文「我们需要回答：…」）。
- 检索工具 `search_scheduled_task_history` 生产累计调用 **4 次**，最后一次 2026-11-30（tool_statistics）。
- 12-21 常规站审核的按日记忆巩固失败：`daily memory response is empty`（meta：`last_consolidation_status=failed`，占位保留待次日补）。

## 三、分层质量评估

### 3.1 案例层（cases.jsonl）：质量合格，已有可验证价值

**质量**：

- `case_brief` 信息密度高，直接给业务判定与数字。例：「391单中32条线索涉24单，仅8条达报告口径；24条待人工核验，未出具正式报告」。
- 失败案例如实记录（11-16 取数前中断；11-09 组分站报告包 2256s 超时），错误字段进了案例。
- 维度标签质量参差（见问题 P4），但 cities/pollutants 大体可用。

**价值证据**：

1. 12-14 组分站案例结论含「未闭环 117 单占 43.0%，**连续三轮偏高**」——跨轮对比只能来自历史注入，说明最近 3 条案例的被动注入确实被模型使用并影响输出。
2. 记忆中沉淀出单次执行得不出的跨周模式：未闭环率序列 32.0% → 40.3% → 43.0%；博罗石下未闭环 10 → 14 → 18 连续三轮居首；质控计划逾期填报成为近两轮主因。
3. 失败教训有复用记录：ops_audit_run_rules 路径缺失（WinError 3）、fetch_dataset 参数错误、报告包超时，均被巩固沉淀（目前埋在思考文本里，数据本身有效）。
4. 盯办任务 6 条日案例构成到期量趋势（超期单 11-04 首次出现并被标记）。

### 3.2 长期记忆层（MEMORY.md）：当前是负资产

实测下次周审核执行将注入的历史记忆段（用生产数据按 `build_history_section` 逻辑模拟）：

- 常规站审核：注入段共 5359 字符，其中 4000 字符（**75%**）是英文思考原文（"We need need answer final only markdown skeleton…"），正文骨架在「当前关注」一节被截断在半句（"…encrypted a"）。
- 组分站审核：注入段共 5317 字符，开头是模型对自己上一轮思考文本的困惑（"Wait — the material includes… that's part of the old memory dump (a prior consolidation's thinking)"）——**污染是自复制的**：带毒旧记忆作为【旧记忆】进入下轮巩固 prompt，模型边解析噪声边输出新噪声，且把上一轮的思考文本当案例材料复读。

后果：每周两次审核任务各吸收约 4000 字符（≈2-3K token）噪声上下文；有效模式规律即使存在也被截断；还可能诱导执行模型模仿思考腔输出。

### 3.3 检索层（search_scheduled_task_history）：形同虚设

两个月生产使用 4 次。原因组合：任务提示词没有引导主动检索；案例库仅 8-12 条，被动注入 3 条已覆盖约 1/4 库容，检索边际价值低。按「避免过度工程化」原则，该层暂不值得投入，保持近零成本现状即可。

## 四、问题清单（按严重度）

- **P0 长期记忆生成链路缺陷（根因）**：`_daily_memory_consolidation_call()` 用普通 `chat()` 把响应原文落盘——不关思考、不校验骨架、失败时才判空。巩固调用走 `model_tier=auto`（思考开启，`task_model_scope` 明确「思考开关不受影响」）。同一根因的两个表现：思考文本入库（5/5）；12-21 巩固空响应失败（思考耗尽 `max_tokens=3000` 或只返回思考）。对照：案例蒸馏走 `call_llm_with_json_response` JSON 通道，30/30 干净——通道差异直接决定质量差异。
- **P1 截断策略放大损失**：记忆按字符预算硬截断，骨架尾部（当前关注/经验教训）最先被砍；即使内容有效也是残篇。
- **P2 产出引用缺失**：`_extract_outputs` 只认 `create_report_package` 工具调用，常规站审核 12 条案例 outputs 全部为空（其产出走 ops_audit 证据包路径），「引用历史报告 ID 做对比」的注入提示实际不可用。
- **P3 同日重跑产生重复案例**：常规站审核 4 对同日双案例（11-09、11-16、12-07、12-21），组分站 12-07/12-08 补跑。同周两案例结论数字不一致（12-21：32 条 vs 38 条线索）注入后形成矛盾上下文，模型需自行消化；`update_case` API 已存在但收尾流程未做同日替换。
- **P4 维度标签噪声**：stations 列表（最多 10 个）选择标准不明，混入截断/泛化站名（新峰、乐昌、江北）；event_type 退化为触发类型字面量（"schedule"），无业务语义。
- **P5 数据卫生**：默认 registry（`backend/backend_data_registry/scheduled_tasks/memory/`）残留 12 个 pytest 任务目录（约 500 行测试案例）。非生产库，不影响线上，但易误导后续分析。

## 五、总体判断

**机制方向正确，案例层已产生可验证的真实价值；长期记忆层因实现缺陷目前是负收益；检索层未发挥作用但成本近零。**

价值链断点非常集中：案例 JSON 通道 100% 干净，`chat()` 通道 100% 污染。修复面小（一个函数 + 写入校验），不需要动案例层与注入层。

## 六、优化建议

1. **止血优先于修复**：当前每轮周审核都在吸收噪声并让污染自我复制。先清洗/重建 5 份 MEMORY.md（可从案例库重放生成，或按案例数据人工重写）；清洗完成前，宁可让记忆为空（`build_history_section` 对空记忆 + 有案例的场景仍会注入案例段，不影响案例价值）。
2. **修复巩固链路（P0）**：
   - 巩固调用关闭思考（同 f8bdc84b9 对 OCR 的处理模式），或改走结构化 JSON 通道返回 `{"memory": "..."}`；
   - 写入前校验：以 `# 任务记忆` 开头、含 5 个骨架小节、无思考痕迹（We need / Let me / Wait 等），不达标判失败不落盘——宁可空记忆不写噪声；
   - `max_tokens` 与 4000 字符预算匹配（当前 3000 偏紧），显式要求中文输出。
3. **产出引用补全（P2）**：让 `_extract_outputs` 覆盖 ops_audit 证据包/报告路径（从 collected 材料提取），使「历史成品对比」可用。
4. **同日重跑合并（P3）**：`finalize_execution` 落库前检查同自然日已有案例，存在则 `update_case` 替换，避免占 `max_recent_cases` 名额与矛盾结论。
5. **维度标签（P4）**：给提取器明确选择标准（仅问题相关站点、注明口径），或干脆去掉 stations 标签保留 cities/pollutants；低优先级。
6. **观测口径**：把三项指标纳入周任务自检或评测集：案例蒸馏成功率（当前 100%）、记忆骨架合格率（当前 0/5）、注入段噪声占比（当前 75%）。修复后应有明确对照。

## 七、未验证项

- 执行记录在 PostgreSQL（`DatabaseExecutionStorage`），本次未能直连核对 executions↔cases 覆盖差异（14 个执行产物目录 vs 12 条案例），差异推断部分来自功能启用时间线（首条案例 11-09）。
- context_trajectory 未检索到定时任务完整 prompt 快照，注入内容依据代码路径 + 生产数据模拟确认，非线上轨迹截图。
- 检索工具 4 次调用的具体 query 与命中情况未核对（tool_statistics 仅存计数）。

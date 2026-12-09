---
name: Agent工作流编排细则
description: 使用 run_agent_workflow 编排 DAG 的必读细则：goal 写法、领域拆分、并行/合并判据、硬约束红线、result_schema/when 字段用法、图表随节点产出、结果消费、预算调优与 DAG 示例。编排多节点取数/研判/分阶段报告任务前必须查看；单一取数或一次性委派不需要本技能。
aliases:
  - 工作流编排细则
  - DAG编排细则
  - 编排领域拆分
required_tools:
  - run_agent_workflow
---

# Agent 工作流编排细则

工具描述只保留路由、必填字段与业务红线；本技能承载编排方法、字段用法与示例。首次编排 DAG 前通读一次。

## 工具调用顺序

1. `describe_mode='modes'` 一行速查全部可委派子模式的定位与边界；确定候选后 `describe_mode='<模式名>'` 读取该模式完整契约（定位/能做/边界/产出/注意）。子模式契约不在工具描述中内联。
2. 按下方领域拆分与并行判据规划节点、依赖与阶段（phase 可选，同阶段节点共用用户可读名字，面板按阶段分组展示故事线）。
3. 提交 `workflow{nodes[...]}`；每个节点必填唯一 task_id、target_mode、goal，依赖用 dependencies 表达。

## 硬约束（红线）

- **统计值由数据源完成计算**：均值/分位数/达标率等优先走统计接口，库内有现成统计字段/聚合表时直接读取；禁止让子代理取原始明细后自行汇总计算（自算必有口径与精度偏差），数据缺口如实上报，不得自行估算补齐。
- **固定问数节点失败项最多补查一次**；任务书写清口径即可，不要在 goal 里教写 SQL。
- **一个专家节点只回答一个独立问题**，多个问题拆成多个并行节点。
- **节点超时与迭代预算由系统按模式默认管理**，编排不配置（不传 max_iterations/timeout_seconds）。
- **DAG 禁止综合主模式子节点**（query/expert/report；可用子模式以委派边界校验与叶节点清单为准）；当前父 Agent 是唯一整合与成稿者，领域路由由项目编排提示词承载。
- **图表属分工不属于交付形态**：需要图表的分析节点在 goal 的分工部分点名图表产出；禁止 DAG 完成后由父 Agent 重新绘制分析图表。

## 领域拆分规则

- **监测历史取数按层级拆分**：站点小时/日数据与站点目录拆 `query_monitoring_station`；城市口径与全国对比拆 `query_monitoring_city`。层级混合拆成站点+城市两个节点；层级不明确先向用户确认口径，禁止用 `query_monitoring` 兜底（报告 DAG 已禁用该节点）。
- **气象与预报**：气象实况/预报与空气质量预报数据拆 `query_forecast`，与监测节点可并行。
- **组分数据**：广东省超级站组分数据（离子/碳组分/地壳元素/VOCs）取数拆 `query_component`。
- **专家研判三分**：气象条件、输送通道、静稳/边界层形势拆 `expert_meteorology`；浓度特征、超标统计、成因研判拆 `expert_analysis`；组分化学、SOC/OFP 与来源指向拆 `expert_component`。三者可并行，交叉归因（如气象导致组分累积）由父 Agent 在整合阶段完成，整合阶段禁止重新取数。
- **报告编排硬禁令**：报告 DAG 禁止综合问数（query / query_monitoring）与综合 expert 子节点；监测历史按层级拆 `query_monitoring_station`（站点）或 `query_monitoring_city`（城市）。
- **DAG 通用禁令**：query、expert、report 主模式不作子节点；当前父 Agent 是唯一整合与成稿者。

## 项目专属运维子模式（gd_ops，助手直接编排）

运维类问题由助手直接编排 gd_ops 节点，不再绕行 operations_analysis 主模式；目录与边界以 project.yaml `agent_workflow_modes` 为准，本处为编排速查（漂移由 backend/tests/project_config/test_guangdong_plugins.py 守护）。

- **取数准备（7 个 data 节点，可并行；边界统一为只取数与确定性整理，不作风险认定、不生成正式报告，跨域取数列入 data_gaps 交父 Agent 委派）**：
  - `gd_ops_data_workorder` 工单数据准备：全类型工单（含作废）的批量指标、受控明细与对齐；响应类仅故障单可评估。
  - `gd_ops_data_alarm` 告警数据准备：告警通知流水四类分布、站点与城市覆盖、当前态势快照；通知无处理闭环，禁止输出未处理率与处理时长。
  - `gd_ops_data_inspection` 巡检数据准备：任务项完成率、超期率、转工单率（按周期/监测项/站点/城市）；完成态滞后口径必须随交付声明。
  - `gd_ops_data_performance` 绩效数据准备：站点×月考核得分排名、低分清单、质控合格率与金额四件套（合同/核减/扣款/实发）。
  - `gd_ops_data_device` 设备台账与生命周期事件数据准备：状态、启停、更换等台账类事件；维护/校准等原始表单记录归 gd_ops_data_workorder。
  - `gd_ops_data_station` 站点数据准备：站点名录、城市/区域归属、运维单位与处理人中文解析、设备台账关联。
  - `gd_ops_data_rates` 平台率值数据准备：到报率统计及按站点/日期分布；率值以平台统计原值为准，禁止自算。
- **整合分析（复用上游共享数据，禁止重新查询业务来源、不作责任认定、不成稿）**：
  - `gd_ops_regular_analysis` 常态监管专题分析：回答一个运维监管问题（确定性核算、异常清单、管理解释与图表）；风险假设核验归 gd_ops_risk_analysis，不混合处理。
  - `gd_ops_risk_analysis` 风险线索专题分析：核验一个风险假设，列支持证据、反证与替代解释；**风险核验类问题必须用本节点**，方法见技能 operations-risk-prevention-report；证据不足只报线索和缺口，不自行补查。

## 并行与合并判据

- **同域多节点并行是默认模式**：同一领域的多个独立子分析拆成多个同 mode 节点（如 3 个 expert_analysis 分别做相关性/超标统计/时空对比，task_id 不同即可）。并行节点总耗时 ≈ 最慢节点；合并则全部串行相加。
- **合并判据**：共享同一份输入文件不是合并理由（各分支可各自 load_data，重复读取是秒级成本）；只有必须共享同一份中间计算状态（同一样本集/同一对齐表）才能保持可比时才合并。样本一致性用任务书统一过滤口径解决；有依赖的子分析用 dependencies 表达（如归因节点依赖分段节点）。
- **同源数据只取一次**：同一数据源由一个节点获取，后续节点通过 dependencies 复用其 file_path；专家节点已有 query 系上游产出时禁止重复取数。

## 图表随节点并行产出

报告需要的分析图表（分箱图、相关性热力图、时序对比等）必须在对应子节点的 goal/task_contract 中指明"哪个节点产哪张图"，由子 Agent 在分析的同时一并生成。子节点交付的图表文件会在上游产物清单中回传，父 Agent 只做复用与排版，禁止在 DAG 完成后再由父 Agent 重新绘制分析图表——那是串行追加的整段时间。跨节点统一的成图规范（尺寸、dpi、字号等）只在首个相关节点或 result_schema 字段描述里声明一次，不逐节点复写。

## goal 内容契约

goal 只写本任务的特定事实：时段、区域、指标口径、交付物、与通用规范的差异项。三类内容不进 goal：

- **跨节点统一的技术规范**（成图尺寸/dpi/字号、统一清洗阈值等）：只声明一次——子 Agent 的作图技术标准其工具手册已内置，口径标准写进 result_schema 字段描述或首个相关节点的 task_contract。
- **历史轮次的失败教训**（"不读取历史工作流结果""禁止单站图"这类复盘禁令）：上一轮失败原因与字段级校验错误由重试上下文自动携带并写入节点上下文，靠 goal 复读教训既冗余，还会随编排轮次不断膨胀。
- **过程性指令**（教写 SQL、描述工具内部步骤）：任务书写清口径即可，怎么取是子 Agent 按自身工具白名单决定的事。

goal 冗余会直接推高整张 DAG 参数的体积与失真率；压缩信息密度是编排质量的一部分。

## 预算调优

- 固定问数工作流由运行时控制为最多 20 轮（acquire 4 + normalize 15 + deliver 1），失败项最多补查一次；DAG 可为问数节点收紧 max_iterations，但运行时会把低于 8 的值抬到 8。任务书写清时间范围、区域与指标口径即可，不要在任务书里教写 SQL。
- 交付物粒度：每个节点承载 2~3 项强耦合必交物（最多 5 项）；一个专家节点只回答一个分析问题；计算结果、对应图表和证据摘要可算同一问题的交付物。专家节点 task_contract.deliverables 最多 3 项，超过必须拆成多个并行节点。
- 首试给紧凑预算，把余量留给重试：重试自动续用子会话、迭代与超时各放大 50%（迭代封顶 120、超时封顶 1 小时），预算不足不会直接失败。
- 聚合、分箱、相关性等含图表的计算密集专家节点请放宽首试预算：max_iterations≥25、timeout_seconds≥1200。

## 结果消费

- 工具返回每个节点的紧凑 result_envelope（status/summary/findings/evidence/data_gaps）与血缘清单；findings 是报告取数来源，其中的数值可直接引用。子代理可在结果中用可选 data_gaps 声明真实证据缺口。
- 节点视图 `published_charts` 列出已发布到本会话的图表：聊天答复原样复制其 marker；静态图片路径可作为报告的 image assets。
- 各节点完整结果已落盘并在 full_results.path：assistant 助手通过 read_session_resource 读取已登记资源，或用 manage_assistant_runs 读取委派结果；其他有文件权限的模式用 read_file 一次整读，禁止分页反复读同一文件。
- 据此判断覆盖范围与缺口并整合结论，不对子节点过程做重复全量复核。

## 字段用法（result_schema / data_gaps / 跨节点）

- result_schema 仅在下游节点需要机器可读消费或 when 条件要引用上游字段时提供，纯取数节点不传。
- 需要落盘文件的节点在 result_schema 声明 deliverables 数组（{path, format, fields}）：子 Agent 提交时回填真实路径，运行时按实际文件核对，不符会在原子会话内被退回重交（修复轮）；核验通过的路径自动并入节点 file_paths 供下游消费。
- 跨节点只传结论与真实文件路径，不内联大数据；文件格式由实际产物决定，不用于推断证据完整性。

## 条件、辅助节点与资源契约（简要）

- 条件节点用 when 声明 source_task_id（必须是直接依赖）、path（上游结果点分路径）、op、value；支持 all/any/not 组合；条件为假跳过该分支，缺少比较证据会报告失败，不猜测真假。上游 result_schema 必须要求该字段。
- 辅助节点显式 required=false；下游只有 dependency_policy=allow_partial 才能消费部分上游，且至少一个成功上游。收到 partial 时参考 delivery.gaps，交付已有成果并说明缺口；不能把缺失数据当零、编造结论或默认重新取数。
- input_contracts 按 source_task_id 校验上游资源，output_contract 校验本节点产物；只声明 kind/format/fields（可从文件机械核对：后缀、CSV 表头、小型 JSON 键）。format 必须是具体文件格式（csv/json/qmd），禁填 "file"；粒度、时间范围、单位、口径没有元数据写入通道，声明会被解析期拒绝——写进节点 goal 与 result_schema 字段描述。

## DAG 示例

```json
{"workflow": {"workflow_id": "air-quality-report", "nodes": [
  {"task_id": "station-data", "target_mode": "query_monitoring_station", "goal": "查询指定站点和时间范围的站点小时监测数据"},
  {"task_id": "weather-data", "target_mode": "query_forecast", "goal": "获取同期地面气象观测与预报数据"},
  {"task_id": "cause-analysis", "target_mode": "expert_analysis", "goal": "基于上游数据完成污染成因研判，输出结论、证据和缺口", "dependencies": ["station-data", "weather-data"]}], "max_concurrency": 4}}
```

# 上下文与记忆

## 请求组装

- **上下文管理是 Agent 项目的核心**：涵盖系统提示词、工具描述（Tools Schema）、对话历史、会话状态、工作记忆（最近 N 轮详细记录 + 压缩摘要）、长期记忆、会话资源目录；Skill 经 `list_skills`/`view_skill` 按需发现（技能公告仅含名称和描述，用户显式选中的技能按轮注入正文）；RAG 召回 + web search 的首轮预取证据包为知识问答模式专属（两个工具本身在 expert/ppt 等多模式可用）；知识图谱检索已在问数与运维故障诊断模式落地（`knowledge_graph_query`），问数入口的确定性图谱注入层按项目配置 `graph_entry_modes` 启用（当前各项目默认未开启）。大部分开发调试工作围绕这些内容展开（实现在 `backend/app/agent/context/context_builder.py`）。
- **工具（Tool/MCP）是业务场景的核心区分**，也是本项目区别于通用智能体的主要能力：每个工具仅开放必要资源、解决具体问题（取某一类数据、绘图、专项分析、报告生成）；工具与 Agent 不耦合、可插拔（全局 tool registry + 各模式工具白名单 + 管理端运行时启停）；工具 Schema 默认全量注入上下文，复杂工具说明走渐进式文档读取，工具数量多的模式可 opt-in deferred tools（tool_search 按需注入参数契约，默认关闭）（选型细则见下文"上下文注入选型策略"）。
- **Web 助手能力插件**：项目声明可开放的工具包与默认状态，用户从插件设置调整开关，下一轮对话生效。依赖插件须分别启用。技能是独立资源（插件 `skills` 只声明"启用时进入目录"，同一技能可被多个插件声明）：每个用户回合首次模型调用前把未公告过的技能以"技能名：描述"一行一条追加进会话历史（不进系统提示词、不占工具 schema，压缩后自动补发），模型按描述匹配后 `view_skill` 读正文。助手按任务结构选择直做、单次委派或 DAG，正式报告沿平台报告入口与复核流程。插件初始工具 schema 预算包含按需工具存根及检索入口。详见 `backend/docs/plugin-capability-design.md`。
- **助手入口预设**：`backend.plugins.entries` 把插件组合成命名入口（如综合/监测分析/运维管理），同一助手运行时只换默认能力集合与一小段场景说明，不是新 Agent 模式、不是权限边界；缺省为综合入口。入口存于用户偏好，经 `PUT /api/plugins/entry` 切换、请求体 `entry_id` 传递，下一轮生效。新增业务域（如噪声监测）= 新插件 + 新入口预设，不改框架。

## 知识放在哪里

- **业务知识注入五层分工**：系统提示词只写场景定位、工作流程和输出规范，禁止包含具体工具使用说明（存量模式提示词中的工具指引属待收敛项，新写/改写提示词时不得再添加）；工具描述只放路由（是什么/何时用/如何用/红线）；Skill 放灵活、偏业务流程、可跨 Agent 复用的知识（人编常调、改文件即生效）；知识库放非结构化业务知识，由 Agent 主动检索；知识图谱放关系型业务知识（如站点-城市-运维单位-运维人员图谱），自动检索注入与主动检索并用。

单工具 schema 和单模式总量受 `backend/tests/test_agent_mode_context_budget.py` 约束。先精简单个工具的说明，再按工具数量决定是否延迟加载。

- **工具描述**：只放路由（是什么/何时用/红线）与高频速查，保持缓存稳定前缀精炼。少变的基础规范（SQL 方言、白名单红线、路径约定等）通过引用固定文档路径渐进读取（read_file 按需整读）；引用路径优先由工具结果或错误信息给出（确定性触发），描述内只留一行指引。硬约束优先做成运行时校验，错误信息即召回钩子，不依赖模型自觉读文档。
- **skill（list_skills/view_skill）**：灵活、偏业务流程的知识（编排方法、领域拆分、成稿风格等），人编常调、改文件即生效。技能目录（`backend/docs/skills`、项目 `skills_dir`）在支持技能写入的版本中是**用户可维护资产**：Agent 的 `write_file`/`edit_file` 对该目录放行（`path_config.agent_skill_write_roots()`），写入后自动重建 `SKILLS_INDEX.md`，因此"生成/修改技能"可在会话内闭环；写法契约见技能 `skill-authoring`。工具描述在入口点名技能（如"编排前先 view_skill: xxx"），并配失败可见的确定性校验兜底。
- **describe_table（工具参数按需取数）**：具体表/字段信息等由数据管道生成的契约，单一来源零漂移、按表粒度取用；支持批量与表名索引（如 `describe_table='tables'`），错误信息带模糊纠错提示。
- **deferred tools（tool_search 按需注入 schema）**：解决"模式工具**数量**多"（与前三通道解决"单工具**内容**大"正交、可叠加）。模式 opt-in 后非 always_on 工具以薄存根常驻（name+路由描述，参数契约不注入；≤600 字符小工具豁免），运行时注入 `tool_search` 检索入口（算法移植自 ZCode：切词/`+`必含/`select:` 批量/打分，结果体积守门）；模型调用存根工具即升级回全 schema，发现状态经会话历史派生跨轮次持久（ZCode 派生思想：历史是唯一状态源），盲调失败时 observation 附完整契约兜底。配置三层：共享表 `DEFERRED_TOOL_MODES`（`app/agent/prompts/tool_registry.py`，默认空=零行为变化）、项目声明 `backend.agent_mode_deferred_tools`（project.yaml，优先于共享表）、全局缰绳 `AGENT_DEFERRED_TOOLS_ENABLED`。高频工具必须进 always_on（发现多一轮 LLM 往返）；机制实现 `app/tools/agent_tools/tool_search_tool.py` + `app/agent/tool_adapter.py:apply_deferred_tool_stubs`。

## 校验与反馈

- **运行时校验与错误反馈设计**（2026-11-27 示范区案例定版）：工具是服务意图的，不是审查参数形态的。校验分两层——**业务红线必须硬校验**（standard/periodType/caliber 等口径红线，错误信息写明合法值与理由）；**参数形态不做死板拒绝**（如"describe_cube 不能与查询参数同时传入"这类形态校验），意图明确时直接服务意图（混合调用按查询执行、summary 轻注被忽略项），参数问题交给成员校验器给具体纠错。校验错误必须可自愈：带相近成员召回（difflib）、带正确用法指引，一条错误要让模型下一步就能修对；否则模型原地重试形成乒乓（曾因 describe+查询硬拒绝致真实对话 3 轮弹回，改为按查询执行后一轮出数）。误导性建议比没有建议更糟：沙箱/契约类错误要区分"路径写错"与"路径正确但未挂载/未声明"（会话数据文件裸 FileNotFoundError 应指引 input_files/read_session_resource，勿说"检查路径"）。重复无效行为的收口提醒放工具结果 summary 轻注（进程内计数、fail-open，第 3 次起提示），不改熔断、不加查询模板——工具描述与提示词给业务口径和纪律，具体参数由模型自主决策。目录/能力类信息在两个确定性时机送达（2026-11-27 同比案例补充）：校验失败附该 Cube 紧凑成员速查（错误即目录，`_member_digest`）；成功结果发现 Cube 含本次完全未查的同类能力成员（如 *YoY 官方同比）时 summary 附一行提示（`_related_member_hint`）——已在查询过同类成员时不重复提示，避免噪音。

## 长期记忆

- **跨会话长期记忆两层**：常驻层为确认长期有效的规则与偏好，每次全量注入（一般手动维护，`MEMORY.md`）；事实层为一次性、时间敏感、待观察的事实，注入只读已整理事实索引（≤12K 字符，按类型配额 + 年龄分层 + 当前问题相关度选条，避免当天写入的流水挤掉历史沉淀），核实事实按索引给出的目录与文件名读原文（`backend/app/agent/memory/curated_facts.py`）。注入内容由 `backend/app/agent/memory/memory_context.py` 的 `build_memory_context` 组装（常驻记忆 + 事实索引）；MEMORY.md 只有模板骨架时视为空、不注入。日志型 daily notes / `.dreams` 候选层全仓无写入方，已于 2026-12-12 清除。
- **记忆机制全模式统一（2026-12-11）**：存储、注入、记忆工具写入与后台整合都由一个记忆范围 `MemoryScope(mode, user_id)` 驱动（`backend/app/agent/memory/memory_paths.py`），运行时 `analyze` 不按模式分支；模式区分只剩一张声明表 `USER_SCOPED_MEMORY_MODES`（assistant、enforcement_exam 按用户隔离，其余模式内共享）。记忆三件套（`remember_fact`/`replace_memory`/`remove_memory`）与 `agent_case_library` 经 `ExecutionContext.memory_scope`（后者在不带记忆的运行里回退 `runtime_mode`）取目标，走适配器的 `wants_context` 约定，不用 ContextVar 绑定/清除；缺用户身份的用户隔离运行在解析范围时即拒绝，绝不降级到共享目录。后台整合对用户隔离范围同样生效（队列、锁、游标按范围隔离），不得为某个模式另开记忆代码路径。记忆三件套只供后台整合器使用，不进任何交互面（助手也不给），loader I4 保留名阻止插件把它们声明回来；会话内维护常驻层 MEMORY.md 走 `edit_file`。

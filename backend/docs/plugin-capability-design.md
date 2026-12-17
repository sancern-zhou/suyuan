# 能力插件（Capability Plugin）设计

> 状态：**已实施（第 1、2 步）**。清单与加载、运行时（有效工具集、单工具超时、`publish` 确认）、API 与前端设置页已合入实现；第 3 步（方法技能、场景预设、广东试点）待做。文中行号仍以 `main@f9ab1c1fc` 为准，代码落点见附录 B。
> 基线：`main@f9ab1c1fc`（文中行号以此为准）。
> 关联：[assistant-single-door-plan.md](./assistant-single-door-plan.md)。本文是其增补：在"委派子 Agent"与"引导去工作空间"之外补第三条执行通道——**插件直载**。
> 方法论：以 ZCode 插件机制的实际实现为基准，只迁成熟的、已经在其生产环境跑过的机制，不自创层。§0.3 列出逐条取舍。

## 助手定位调整（2026-12-03）

助手重新定位为**面向环境监测分析和运维管理的智能体**，不再保留人格与个人事管理：

| 移除 | 位置 |
| --- | --- |
| 人格：`soul.md` 灵魂定义、`assistant_name` / `assistant_personality`、USER.md 档案、"像朋友一样"表述、浮窗人设名 | `assistant_prompt.py`、`assistant_role_contract.py`、`context_builder.py`、`web_assistant.py`、`social_app_routes.py`、前端浮窗 |
| 个人事工具：`manage_assistant_memory`、`manage_assistant_schedule`、`send_notification`、`manage_assistant_tasks`、`manage_assistant_coaching` | `ASSISTANT_TOOL_NAMES`（项目覆盖也恢复不了） |
| 个人事提示词：`ASSISTANT_TASK_CONTRACT`、`ASSISTANT_COACHING_CONTRACT` 两个契约模块 | 已删除；`build_assistant_prompt` 不再接收记忆/档案/人设参数 |
| 个人事接口：`/api/assistant/tasks`、`/suggestions` 及其动作 | `assistant_routes.py`（会话同步、通知、追问直通保留） |
| 平台定时任务（创建/管理/查结果）**不在移除范围** | 属于业务能力而非个人事管理：`create_scheduled_task`、`manage_scheduled_tasks`、`query_scheduled_task_results` 进助手工具集 |
| 个人事实召回：助手不再注入 MEMORY.md / 个人事实索引 | `react_agent.py`（用户隔离会话存储保留）——**2026-12-08 起恢复**，见下 |
| 前端：事项与建议面板、入口、`AssistantPanel.vue` | `ChatArea`、`MainLayout`、`AssistantFloatingPanel` |

提示词改为"定位 + 回复方式 + 执行方式判断"（§19 的规则原文进入 `ASSISTANT_ROLE_CONTRACT`），逐场景的 `target_mode` 路由文案删除，改由委派工具描述承载（与本文 §9.1 一致）。执法备考模式（`enforcement_exam`）仍保留个人记忆与 USER.md 档案，不受影响。

### 个人记忆（2026-12-08 恢复，2026-12-11 并入统一机制）

助手每轮注入该用户隔离工作区的两层记忆（MEMORY.md 全文 + facts 只读索引）。常驻层由会话 Agent 用 `edit_file` 维护；facts 层只由后台整合提炼写入。2026-12-11 起助手不再走独立的记忆路径：与其他模式同一条机制，区别只在范围按用户隔离（`MemoryScope`，`app/agent/memory/memory_paths.py`），后台整合同样作用于该用户工作区，记忆工具经 `ExecutionContext.memory_scope` 取写入目标。记忆三件套（`remember_fact` / `replace_memory` / `remove_memory`）随之退出助手白名单，只归后台整合器，并由 loader I4 保留名阻止插件把它们声明回交互面。与旧"个人助理"形态的边界保持不变：无 soul.md / USER.md 档案 / 提醒 / 事项跟进 / 主动通知，记忆只放该用户的业务上下文，全局规则走技能或知识库。契约文本见 `build_assistant_prompt` 的"个人记忆"段。插件清单与宿主保留集互斥（loader I2/I4）：`personal_memory` 清单因此裁剪为仅声明遗留的 `schedule_task`，三件套的归属收编进宿主白名单；该插件本就在各项目 NOT_OFFERED，行为面不变。

## 实施与设计的差异记录（2026-12-03）

实施时按代码事实修正了三处设计，均已回写本文：

1. **共享清单只声明 main 上跨项目可注册的工具**（§13 修订）。设计初稿给 `air_monitoring` 列的 13 个工具里，8 个（`query_city_standard_report`、`query_station_standard_report`、`analyze_city_pollutant_rankings`、`airdata_calc_report_summary`、`execute_crawler_sql_query`、`query_airdata_platform`、`resolve_station_geo` 等）依赖广东分支的服务（`gd_suncere_api_client`）或项目 `backend.tools` 声明，main 上不注册——写进共享 `resident` 会让插件在所有项目判 `tool_missing`。共享清单收敛为 3 resident + 2 deferred，其余由广东 `extensions` 补入（§3.2 的既有语义）。
2. **`report_package` 拆为两个插件**（§13 修订）。设计把 `create_report_package`（写会话沙箱）与 `publish_report`（对外发布）放在同一个 `publish` 插件里，违反 §2 判据 1（读数据与对外发布不能同插件），且会让每次生成报告包都要用户确认。实现为 `report_package`（write，requires compute/charts）与 `report_publish`（publish，仅 `publish_report`，requires report_package）。
3. **`project.yaml` 不设 `default_enabled` 列表时的回退语义**（§4.2 修订）。声明为 `None` 时逐插件回退到清单的 `default_enabled`，而不是"等于 `enabled`"——广东开放 `ops_data` 但希望默认关闭时，不必复制整个 enabled 列表。
4. **存根收益实测定档**（§13 修订）。按 `make_stub_schema` 实测：低于存根豁免线（600 字符）的工具放 deferred 永远不会被存根（`write_file` 480、`search_files` 590、`get_map_program_receipt` 411），移入 resident；`list_directory`（609，仅省 357 字符）同为高频文件操作，入 resident。档位由预算测试约束，实施时按实测调整是 §13 的既定原则。
5. **deferred 默认档**（§3.1、§13 修订，2026-12 第二批）。对标 ZCode `shouldDefer`/`alwaysLoad`：deferred 是默认档，启用插件只进 `tool_search` 检索目录（存根常驻），`resident` 放宽为可空的 alwaysLoad 逃生舱（0–12，锚点原则 ≤3 个）。全空清单拒绝；剪裁后零工具的插件判 `tool_missing` 空壳规则（§4.1）。never-stub 边界工具（`tool_search`/`ask_user_question`/`submit_result`/`escalate`/`report_finding`）由既有 I2/I4 禁止项拒绝承载。

另有一处待第 3 步验证的差异：`reason_code=plugin_blocked` 已加入 `route_decisions.REASON_CODES`，复用 `agent_route_decisions` 表（无迁移）。

## 实施校准（2026-12-03 第二批：Web 助手与广东能力包）

第二批把机制收敛到 **Web 助手单一宿主**，并一次交付广东默认能力包。以下为实际行为，与上文冲突处以本节为准：

1. **宿主与端**。插件只对 Web 助手生效（`runtime_metadata.web_assistant_interactive`，由 `/api/agent/analyze` 在 `mode=assistant` 且非 App 用户时写入）。App 端 `GET /api/plugins` 返回空目录、`PUT` 拒绝；平台专业模式、定时任务、后台与子 Agent 一律不装载插件。Web 助手里 `spawn` 属于隐藏工具，插件清单也不得声明。
2. **工具与插件并存**。工具在全局注册表只实现和注册一次；平台专业模式继续用自己的白名单引用；Web 助手一轮的工具集 = 基础集 ∪ 已启用插件工具，同一工具只出现一次。`backend.plugins.extensions` 只能向同名插件并集追加工具，项目清单按 id 整体替换共享清单。
3. **依赖不自动启用**（§4.1 修订）。`requires` 只表达可用性约束：依赖未被项目默认或用户开关独立启用时，该插件本轮不装载，API 返回 `dependency_not_enabled` / `required_by_enabled_plugins`，运行结果带 `blocked_dependencies`。可用性沿依赖链传递。
4. **预算按初始 schema 列表计算**（§12 修订）。`HOST_TOOL_SCHEMA_TOTAL_CAP=65000` 覆盖「基础集（去掉隐藏工具、含存根）+ 已启用插件的常驻与存根 + 首次引入的 `tool_search`」。超限时按依赖拓扑序从后向前丢弃，保留的插件不会失去依赖，并记录 `over_budget`。广东默认七包（含办公阅读）实测 61,125 字符，余量 3,875（`tests/project_config/test_guangdong_plugins.py` 守门）。
5. **发布授权跨 worker**（§8.3 修订）。确认卡在 Redis 登记 `pending`（项目+用户+会话+交互四维键，TTL 900 秒）；用户同意后经 Lua CAS 转为 `approved`，工具执行前原子消费为 `consumed`。参数摘要变化、授权过期、重复消费、非 Web 交互入口与无人值守都拒绝执行；Redis 不可用视为未发布。授权不再经会话元数据回传。
6. **数据授权仍在能力接口**。插件开关控制助手直载，不构成新的行级/列级权限体系；委派不扩大同一用户可达的专业路径。广东运维指标另设受限聚合入口 `query_guangdong_ops_metrics`：同一份允许名单约束目录、度量、分组、时间维度、过滤、排序与结果投影，人员、金额与高基数标识成员不开放直载。
7. **知识库 Web 入口校验**。`/api/agent/analyze` 把服务端认证账号 ID 写入 `runtime_metadata.authenticated_user_id`（不进模型上下文），知识检索、原文读取与图谱查询据此按「存储范围可见 + 公开或本人所有」校验；图谱在所有带上下文的入口至少应用存储范围过滤。助手记忆哈希身份不参与知识库归属判断。
8. **能力包划分修正**：`create_data_chart`（结构化数据 → 趋势/对比/堆积/占比图，不执行代码）与 `create_business_chart` 组成 `charts`；通用脚本 `execute_echarts_python` 从 `charts` 移到 `compute`。广东默认启用站点名录、空气质量监测、气象与预报、运维指标、知识库、业务图表、办公文档阅读七包，`compute`/`report_package`/`report_publish` 仅受控账号显式开启，`gis_spatial` 不开放。能力清单与验收步骤见 `projects/guangdong/docs/web-assistant-plugins.md`。2026-12-17：`create_data_chart` 已删除，`charts` 现只声明 `create_business_chart`。
9. **入口预设已实施，场景预设页未做**（§14 修订）。`backend.plugins.entries` 声明入口：`plugins`（该入口可用的插件子集）+ `default_enabled`（入口默认装载）+ 可选 `prompt`（≤1000 字场景说明，附加在助手契约之后）。未带 `entry_id` 或 `general` = 内置综合入口，行为与未声明 entries 完全一致。入口存于用户偏好 `assistant_entry`，`PUT /api/plugins/entry` 切换、`GET /api/plugins` 按当前入口返回可用集合；`/api/agent/analyze` 接受 `entry_id` 并校验已声明。入口不是权限边界，不新增 Agent 模式。前端为输入区分段切换器（`AssistantEntrySwitch.vue`），选择经 `entry_id` 随请求传递。`@插件` 面板分组与 `assistant_capabilities.py` 的 `plugin` 一类仍未做，能力发现沿用 `list_skills`/`view_skill` 与生效插件目录。
10. **单次委派可按项目收敛到重任务**（§19 修订）。`backend.assistant_sub_agent_modes` 声明后，`call_sub_agent` 的目标枚举只剩白名单（可含项目主模式，白名单同时是授权），`delegation_error(channel="sub_agent")` 对盲调同样拒绝并指引直做或 DAG；DAG 的叶节点集合不变。缺省 None = 共享默认，其它项目零变化。广东声明 `[ops, station_fault_diagnosis, operations_analysis]`，办公、取数、问答、专家分析与报告正文直做，办公重加工与组分批量取数走 DAG 叶节点。角色契约随声明切换（`web_assistant_role_contract()`），未声明项目文本不变。

## 0. 定义、目标与终态

### 0.1 定义

**插件是一个可独立启用、可独立禁用的最小能力包**：一组共享同一授权边界、总在一起使用的工具，加上用好它们的方法（以技能文档承载）。

粒度标尺：

```text
场景（问数 / 专家 / 运维）        太大：互相重叠、带人格与互斥禁令
        │ 由若干插件组合而成
插件（监测数据 / 计算 / 图表 / 知识库）   恰好：同一授权边界 + 共同启用 + 附着方法
        │ 声明
工具（query_xcai_city_history）   太小：单独不构成授权边界，目录膨胀
```

为什么场景不能当插件（`tool_registry.py` 实测）：8 个顶层模式合计只有 60 个对 Agent 可见的工具，其中 21 个出现在 3 个以上模式的白名单里；expert 白名单 25 个工具名中 21 个与 query 重名，自身独有仅 4 个。场景是插件的组合，不是原子单元。

### 0.2 目标与终态

**目标**

1. 助手是唯一对话入口，模式选择降级为实现细节。
2. 专业场景在助手循环内直接执行，不再经过子 Agent 的冷启动与摘要回传。
3. 工具授权仍是显式、可审计的白名单；授权单元从"模式"变成"插件清单"。
4. 新项目、新数据源以声明方式接入，不改编排代码。

**终态**

- 助手、插件直载、子 Agent 委派、动态 DAG 四者配合，覆盖全部交互场景，效率不低于直连专业模式（§20、§5）。
- 用户通过**启用**插件与**引用**插件，得到等同场景模式的效果（§20）。

### 0.3 与 ZCode 的取舍

ZCode 的实际机制（源码核对，见附录 A）：

| ZCode 有 | ZCode 没有 |
| --- | --- |
| 插件清单：agents、commands、skills、hooks、mcpServers、ui | — |
| **启用**（工作区级 `enabledPlugins` 映射，默认值来自 `defaultEnabled`） | **没有"会话内激活"这个动作** |
| 启用的插件，其工具就在会话工具集里 | 没有"按会话激活/失活"的状态 |
| 大工具延迟加载（`shouldDefer` + ToolSearch 按需取 schema） | 没有插件级的熔断、失败计数 |
| 技能一行目录，正文经 Skill 工具按需读 | 没有"插件知识注入系统提示词"这一层 |
| `@插件` 引用 → 当轮一条 capability hint reminder | 没有插件市场之外的自动启用 |
| 坏插件跳过、单工具超时、钩子独立进程且失败放行 | 没有进程外执行之外的强隔离 |

据此确定本方案的取舍：

| 不做（上一版有、ZCode 没有） | 理由 |
| --- | --- |
| 会话内激活态（`active_contexts` v2、`plugins_changed`、`manage_plugins` 工具） | ZCode 没有这一层；启用即生效，减少状态与前后端同步 |
| 插件目录 / 插件知识两个系统提示词层 | ZCode 的插件知识就是技能，经既有一行目录 + `view_skill` 承载 |
| 用户级"安装"与"默认激活"两套状态 | ZCode 只有启用开关；两个状态语义会分叉 |
| 三条激活路径、隐式激活、级联失活 | 没有激活，就不需要这些规则 |

| 照搬 | 理由 |
| --- | --- |
| 启用开关（项目默认 + 用户覆盖） | 与 ZCode `enabledPlugins` 同构，是"用户选装"的准确对应 |
| 工具分常驻与延迟两档 | 与 ZCode `alwaysLoad` / `shouldDefer` 同构；本仓库已有 `tool_search` 与存根机制 |
| 技能承载方法 | 与 ZCode 一致；本仓库已有 `list_skills` / `view_skill` |
| `@插件` 引用 | 用户"指定"的准确对应；二期做 |
| 坏插件跳过、单工具超时、钩子失败放行 | ZCode 已验证的隔离边界 |

**非目标**：见 §23。

## 1. 术语

| 术语 | 定义 |
| --- | --- |
| 宿主模式 | 运行 Agent 循环的模式（`manual_mode`），决定人格、基础工具集、记忆、模型档位。插件只叠加在开放了插件的宿主模式上。 |
| 基础集 | 宿主模式无需任何插件即常驻的工具。助手的基础集即 `ASSISTANT_TOOL_NAMES` 加运行时动态工具。 |
| 插件 | 见 §0.1。是授权单元。 |
| 清单 | 插件的声明式定义（`plugin.yaml`），字段见 §3。 |
| 常驻工具 | 插件里始终以完整 schema 出现在工具集中的工具（ZCode 的 `alwaysLoad`）。 |
| 延迟工具 | 插件里以薄存根出现、经 `tool_search` 取参数契约的工具（ZCode 的 `shouldDefer`）。 |
| 启用 | 插件对当前部署与当前用户可见并生效。用户级开关，跨会话。 |
| 引用 | 用户在输入框 `@` 选择某插件，当轮注入一条提示，说明该插件相关的能力可用。不改变启用状态。二期。 |
| 方法 | 插件配套的技能文档（`SKILL.md`），回答"这些工具怎么配合用"。 |
| 场景预设 | 产品入口：启用一组插件 + 预选技能 + 预填提示。 |
| 轮 / 迭代 | 一条用户消息触发的运行（run）为一轮；一轮内每次模型请求为一次迭代。 |

本文不使用"激活""安装"两个词。ZCode 用"启用"，本文与之一致。

## 2. 粒度判据

一个插件必须**同时**满足四条：

1. **同一授权边界**：内部工具共享同一数据源或同一副作用等级，可整体启用、整体禁用。读数据与对外发布不能在同一个插件里。
2. **共同使用**：一次任务里用到其中一个，大概率用到其余。
3. **有附着方法**：存在一段"不写就会用错"的**跨工具**知识（口径选择、调用顺序、结果解读、产物登记）。单工具的使用说明留在工具描述与 `describe_table`，不构成插件。
4. **规模适中**：常驻 1–12 个，合计不超过 25 个。

新增能力时的判定：

- 只有一个工具、没有跨工具方法：并入基础集或相邻插件。
- 两个插件的工具重叠超过 30%，或去掉人格与"我不做 X"后没有差别：合并。
- 常驻超过 12 个或合计超过 25 个，或授权边界不一致（既有读又有发布）：拆分。

## 3. 清单模型

### 3.1 字段

```yaml
# backend/app/agent/plugins/manifests/knowledge_base.yaml
id: knowledge_base
name: 知识库
description: 检索授权知识库并给出带出处的回答，覆盖制度、标准与业务资料；不查监测数据，不做成因研判。
version: 1
risk: read                       # read | write | publish
default_enabled: true            # 项目默认是否对该用户启用（ZCode defaultEnabled）
tools:
  resident: [knowledge_qa_workflow]    # 锚点（可空）：高频主入口 + ≤600 字符小工具
  deferred: [knowledge_document_reader, knowledge_graph_query]   # 默认档
tools_timeout:                   # 可选，缺省 120 秒（ZCode 单工具超时）
  knowledge_qa_workflow: 180
requires: []
skills: [knowledge_qa]           # 插件自带的方法（目录见 §3.3）
```

| 字段 | 类型与约束 | 语义 |
| --- | --- | --- |
| `id` | `^[a-z][a-z0-9_]{1,47}$`，跨项目全局唯一 | 稳定标识，不可改名。 |
| `name` | 1–20 字 | 展示名。 |
| `description` | 不超过 160 字 | 路由描述：定位加边界。用于前端与 `@` 面板，不进工具 schema。 |
| `version` | 整数，不小于 1 | 工具集或方法变更时递增。 |
| `risk` | `read` / `write` / `publish` | 授权边界。`publish` 的工具在执行时需用户确认（§8.3）。 |
| `default_enabled` | 布尔 | 项目默认值。用户覆盖优先（§4）。 |
| `tools.resident` | 0–12 个，不重复，可为空 | **alwaysLoad 逃生舱**（对标 ZCode）：始终以完整 schema 出现。只放高频锚点与 ≤600 字符存根豁免线以下的小工具（豁免线以下声明进 deferred 也不会被存根化）。 |
| `tools.deferred` | 0–40 个，不重复，与 resident 不相交且合计不超过 25 个 | **默认档**：启用插件即进 `tool_search` 检索目录，以存根常驻（≤600 字符豁免），经 `tool_search` 取契约；模型实际调用后自动升级回全 schema。 |
| `tools_timeout` | 可选，工具名到秒数，1–600 | 单工具超时覆盖。 |
| `requires` | 插件 id 列表，无环 | 不自动启用：依赖须分别启用，未启用则该插件本轮不装载；禁用时若有依赖则拒绝。 |
| `skills` | 技能 id 列表 | 插件自带的方法，随插件进入技能目录。 |

刻意不设：人格（`prompt`/`persona`）、记忆、模型档位、专属界面、激活策略。理由与 ZCode 一致：插件是能力包，不是角色。

### 3.2 不变式

加载期校验，I1–I5 违规属部署错误：该插件不可用（`invalid_manifest`）并告警。

| 编号 | 不变式 |
| --- | --- |
| I1 | **划分**：任一工具名最多出现在一个插件的 `tools` 中（共享清单、项目清单、项目扩展合计）。 |
| I2 | **基础集互斥**：对任一开放插件的宿主模式，插件工具两两不相交，且与该宿主基础集不相交。 |
| I3 | **依赖**：无环；`requires` 指向的插件必须存在。 |
| I4 | **禁止项**：`tools` 不得包含 `AGENT_HIDDEN_TOOL_NAMES`、`AGENT_INTERNAL_TOOL_NAMES`、委派工具（`call_sub_agent`、`run_agent_workflow`）、交付边界工具（`submit_result`、`escalate`、`report_finding`）、`tool_search`。 |
| I5 | **技能**：`skills` 必须是已发布技能 id，且该技能不在其他插件中声明。 |
| I6 | **预算**：见 §12。 |

清单来源与优先级：项目定义的同名清单整体替换共享清单；项目可对共享插件做工具扩展（§15）。与 `agent_mode_tools`、`fixed_query_workflow_tools` 的既有语义一致。

### 3.3 方法在技能里

插件不携带独立的知识文件。方法写成技能文档，放进插件的技能目录：

```text
backend/app/agent/plugins/skills/<plugin-id>/<skill-id>/SKILL.md
```

技能 frontmatter 增加 `plugin: <plugin-id>`。发现规则与现有技能一致（`list_skills` 列一行、`view_skill` 读正文），只是归属带插件标记。这样"插件知识"不需要新的注入层——ZCode 就是这么做的。

技能的 `required_tools` 保持现有语义（`skill_paths.py:217`）；插件的 `skills` 与技能的 `required_tools` 互为补充：前者声明"这个插件自带哪些方法"，后者声明"这个方法需要哪些工具"。

## 4. 启用

### 4.1 三个事实

| 事实 | 含义 | 判定方 |
| --- | --- | --- |
| 声明 | 清单存在且通过 schema 校验 | 部署 |
| 可用 | 声明成立，且 `tools.resident` 全部已注册、未被项目 `disabled_tools` 禁用、依赖可用；deferred 缺项只剔除该工具告警；剪裁后 resident+deferred 全空则判 `tool_missing`（不允许"启用但零可调用面"的空壳） | 部署 |
| 启用 | 可用插件对当前用户生效 | 用户（默认值来自 `default_enabled`） |

不可用原因枚举：`not_enabled`、`invalid_manifest`、`tool_missing`、`dependency_unavailable`、`budget_exceeded`。不可用的插件不进工具集，但 `GET /api/plugins` 列出原因，不静默吞掉。

`tools.deferred` 中缺失的工具只剔除该工具并告警，不影响插件可用。

### 4.2 启用状态

与 ZCode 同构：项目声明默认值，用户覆盖。

```yaml
# project.yaml
backend:
  plugins:
    host_modes: [assistant]
    enabled: [air_monitoring, meteorology, knowledge_base, compute, charts, report_package, ops_data, ops_audit]
    disabled: []                       # 项目硬禁用（优先于用户）
    default_enabled: [...]             # 省略时等于 enabled
    extensions:
      air_monitoring:
        resident: [...]
        deferred: [...]
```

用户覆盖存于 `UserPreferences`（`user_preferences.py`）的一个键 `plugin_enabled`：插件 id 到布尔。未登记时取项目默认：项目声明了 `default_enabled` 列表则查表，否则回退到插件清单的 `default_enabled`。已有 `web_assistant_context` 按助手身份解析该存储；2026-12-03 起插件只对 Web 助手开放，App 端不参与（见「实施校准」第 1 条）。项目 `disabled` 与不可用状态优先级高于用户开关。

### 4.3 生效时点

- 新会话：按当前配置组装工具集。
- 已存在的会话：下一轮按当前配置组装（本设计工具集每轮组装，见 §5.2）。
- 启用或禁用不追溯改写历史，不产生对话事件。

## 5. 会话内可见性

### 5.1 工具集

```text
有效工具 = 宿主基础集（现有顺序）
         ∪ 已启用插件的 resident 工具（完整 schema，按插件 id 排序）
         ∪ 已启用插件的 deferred 工具（存根）
         ∪ tool_search（存在存根时）
         ∪ 运行时动态工具（现状不变）
过滤链：AGENT_HIDDEN → AGENT_INTERNAL → 项目 disabled_tools → 运行时禁用
```

这是 ZCode 的核心形态：**启用即可见，没有第二层状态**。

- **schema 取法**：插件工具以宿主模式调用 `get_tool_schemas`，给完整契约。不套用固定问数工作流的精简 schema，因为助手里没有预注入数据形状，`describe_table` 仍是字段契约的召回通道。
- **存根**：沿用 `make_stub_schema` 与 `apply_deferred_tool_stubs`（`tool_adapter.py:818`、`:864`）。不超过 600 字符的小工具不存根。调用即升级沿用现状。
- **`tool_search` 候选集**：已启用插件的 `deferred` 工具。宿主模式自身也启用了 deferred tools 时取并集。`ToolSearchTool` 需支持传入候选集，不再只按模式计算。
- **执行注册表**：组装时把插件工具实例从 `delegation_tool_registry` 复制进本轮 executor 的 `tool_registry`。`react_agent.py:596-599` 已为助手保留全量注册表，`clone_for_run`（`executor.py:273`）是字典浅拷贝、实例共享，执行上下文逐次调用注入（`executor.py:537`）。约束：插件工具实例不得持有跨运行的可变状态。

### 5.2 每轮组装与缓存

工具集与系统提示词每轮都重新组装（现状）。同一配置下，相邻迭代的 tools 与 system blocks 逐字节一致，由守门测试保证。

启用开关变化会让工具集变一次，缓存失效一次；这是用户主动操作，频率低。没有会话内状态，逐轮重判不存在。

### 5.3 模型如何找到工具

三层，全部是现有机制：

1. **常驻工具的 schema**：高频工具直接可见。
2. **延迟工具的存根**：名称与路由描述常在，参数契约经 `tool_search` 取。
3. **技能一行目录**：方法按需 `view_skill` 读正文。

不需要额外的"插件目录"层。ZCode 也没有。

## 6. 引用（二期）

ZCode 的 `@插件` 是 capability hint：用户消息里持久化 `[@Name](plugin://plugin-id)`，当轮注入一条 model-only reminder，说明该插件相关能力可用，不改变权限。移植到本设计：

- 输入框 `@` 面板增加"插件"分组，只列已启用插件。
- 选择后消息文本带 `[@名称](plugin://id)`，当轮在用户消息尾部注入一条 `<plugin_reference>`，列出该插件的工具名与技能。
- 身份只认链接目标，展示名不参与解析（ZCode 契约）。
- 不改变工具可见性、权限、执行策略。
- 未启用或不可用的 id 跳过，只记 debug。

一期不做。它解决的是"用户想让模型注意某个插件"，而启用后的工具本来就在工具集里，收益主要是提示强度。

## 7. 与管理类能力的关系

### 7.1 与技能

- 插件自带技能：`skills` 字段，见 §3.3。
- 独立技能（不含插件）保持现状：`/` 面板选择、`required_tools` 校验。
- 技能兼容性 = `required_tools` 是"基础集 ∪ 已启用插件的工具"的子集（`skills_routes.py:54-57` 已在按模式算，改为按有效工具集算）。

### 7.2 与委派

`call_sub_agent` 与 `run_agent_workflow` 留在基础集。何时委派见 §19。

### 7.3 与工作空间模式

幻灯片、画板带专属编辑界面，经"委派 + 工作空间升级"从助手到达，走现有 `promote_to_workspace` 审批流。它们不是插件。在单入口方案 F 阶段之前保留独立入口。

### 7.4 与报告

经 `report_package` 插件到达：数据插件加 DAG 取数，`report_writing` 技能给出成稿规范，`create_report_package` 收口。报告资源的 `report` 角色由工具标记（`artifact_utils.py:55`），与模式无关。

报告模式的自动复核（`react_agent.py:1084` 按 `manual_mode == "report"` 判断）一期不改：报告仍在报告模式下完成，或经委派到达。插件直载的报告任务不触发该复核。

### 7.5 其他宿主

`backend.plugins.host_modes` 可配置，默认只有 `assistant`。定时任务与子 Agent 不开放：定时任务已有稳定的模式绑定（`execution_mode`），改造收益低；子 Agent 的能力面已在委派契约里定义。

## 7.6 技能目录公告（2026-12-04）

插件与技能是多对多：技能是独立资源，插件清单的 `skills` 只表示"启用该插件时，这些方法技能进入会话目录"，
不表示"这些工具只能配这个技能"；同一技能可被多个插件声明，目录按技能去重。

- 公告形式：每个用户回合首次模型调用前，把尚未公告过的技能渲染成一行一条"技能名：描述"，作为一条运行时消息追加进会话历史。不进系统提示词，不占工具 schema 预算（上限 65K）。
- 只追加：每行带指纹，已公告的行不再重复；描述变化产生新指纹时重发该行；技能停用不通知。
- 压缩补发：上下文压缩会把目录行折进摘要或重建为普通消息，指纹随之丢失；下一轮按"未公告"补齐，实现无需额外的存活探测。
- 可见性：目录行只在模型上下文里，聊天界面不渲染（前端只处理已知消息类型）。
- 规模：单条描述最多 250 字符；整份超 8,000 字符时降级为只列技能名。
- 与 ZCode 的差异：ZCode 用独立 attachment 通道并按保留段精确补齐；本项目复用会话转写行，压缩后退化为整份补发，功能等价。

## 8. 执行与安全

### 8.1 授权

- 授权来源只有清单。模型只能在已启用的插件之间使用工具，不能扩权。
- 授权边界等于插件边界：`read` 只读外部数据；`write` 写会话沙箱内的文件与产物；`publish` 改变外部系统或对外发送。
- 工具自身护栏不变：SQL 只读与表白名单在 `sql_validator`，文件沙箱在 `path_config`。

### 8.2 有意的边界变更

现状是"协调者自身不能执行专业工具"（`react_agent.py:597`，助手注册表只留 `ASSISTANT_TOOL_NAMES`）。本设计把授权依据从模式换成"基础集 ∪ 已启用插件"。`compute` 插件会让助手获得 `execute_python`，硬约束是沙箱（Windows 上的形态见 §21.5）。

### 8.3 `publish` 类工具的确认

`risk: publish` 插件的工具在每次调用前需要用户确认，复用现有 `interaction_required` 审批。ZCode 的做法是工具元数据 `needsApproval` + 审批策略，语义相同：工具执行前拦截，用户拒绝则该次调用返回拒绝结果。

### 8.4 用户级权限

插件是项目级配置；能否启用是用户级。白名单用户限制（如 `query_runtime_anomalies`）仍由工具校验，不因插件而放宽。

## 9. 提示词

### 9.1 助手基础提示词的改动

1. **角色契约**（`assistant_role_contract.py`）改为条件式：能用基础集和已启用插件的工具直接完成的，直接做；专业取数、研判、知识问答不再以"必须委派"的方式表述。
2. **"委托子 Agent"一节收敛**：只保留何时委派的判断，逐场景的路由规则删除。这些规则已由工具描述与技能目录承载。
3. **新增"执行方式"一节**：§19 的选择规则。

### 9.2 方法文档的写作规范

技能正文必须写：工具之间的口径选择（哪类问题用哪个工具）、调用顺序、参数陷阱、结果解读、产物登记。

不得写：人格与身份、对其他插件的禁令、平台已有的安全红线、凭据与内部地址、单工具的参数说明（留在工具描述）。由守门测试扫描禁用句式。

## 10. 状态与接口

### 10.1 接口

- `GET /api/plugins`：返回当前用户可见的插件（`id`、`name`、`description`、`risk`、`requires`、`skills`、`resident`、`deferred`、`enabled`）与 `unavailable: [{id, reason}]`。前端插件设置页与 `@` 面板共用。
- `PUT /api/plugins/{id}/enabled`：请求体 `{"enabled": true|false}`。项目 `disabled` 或不可用时返回 409 并说明原因。
- `GET /api/skills`：已有。按有效工具集计算兼容性。

没有会话级插件接口，没有插件 SSE 事件。

### 10.2 前端

- 插件设置页：一行一个插件，名称、描述、风险、依赖、启用开关、不可用原因。
- 输入框 `@` 面板：二期增加"插件"分组，只列已启用插件。
- 调用轨迹：工具属于某插件时显示插件名。

## 11. 审计与可观测

- `agent_route_decisions` 复用：插件工具调用在 `reason_values` 记 `plugin`。新增原因码 `plugin_blocked`（`publish` 被拒、项目禁用）。
- 结构化日志：`plugin_catalog_loaded`（可用与不可用清单）、`plugin_enabled`、`plugin_disabled`、`plugin_unavailable`、`plugin_tool_timeout`。
- 调用轨迹：插件工具调用带插件标记。

## 12. 预算

| 项 | 上限 | 超出时 |
| --- | --- | --- |
| `description` | 160 字 | 拒绝加载 |
| 插件常驻工具 schema 合计 | 30K 字符每插件 | 拒绝加载 |
| 宿主初始 schema 总量（基础集 + 已启用插件常驻与存根 + `tool_search`） | 65K 字符 `HOST_TOOL_SCHEMA_TOTAL_CAP` | 组装时校验，超限按依赖序从后向前丢弃并记录 `over_budget` |
| 存根 | 3K 字符每存根，沿用现有上限 | 守门测试 |
| 技能正文 | 60K 字符每篇，同 ZCode 的 100K 量级 | 读取时截断 |
| 技能目录每行 | 不超过 200 字符 | 守门测试 |
| `tool_search` schema | 1K 字符 | 守门测试 |
| 助手基础提示词 | 12K 字符，沿用 `MODE_SYSTEM_PROMPT_CAP` | 守门测试 |

## 13. 初始划分

助手基础集（2026-12-03 定位调整后）：`list_session_resources`、`publish_session_file`、`read_session_resource`、`read_file`、`edit_file`、`list_skills`、`view_skill`、`call_sub_agent`、`run_agent_workflow`、`web_search`、`web_fetch`、`manage_assistant_runs`、`session_search`、`ask_user_question`、`create_scheduled_task`、`manage_scheduled_tasks`、`query_scheduled_task_results`、`spawn`、`wait_task`、`query_runtime_anomalies`。助手定位为面向环境监测分析和运维管理的智能体：`manage_assistant_memory`、`manage_assistant_schedule`、`send_notification`、`manage_assistant_tasks`、`manage_assistant_coaching` 五个个人事工具已移出（提示词、上下文层、事项/建议接口、前端入口同步移除）。

| 插件 | risk | resident | deferred | requires | 开放给助手 |
| --- | --- | --- | --- | --- | --- |
| `air_monitoring` 空气质量监测数据 | read | `query_xcai_city_history`、`execute_sql_query`、`query_national_province_air_quality` | `execute_postgres_sql_query`、`analyze_city_pollutant_rankings` | 无 | 是 |
| `meteorology` 气象与预报 | read | `get_weather_data`、`get_current_weather`、`get_weather_forecast`、`get_observed_meteorology` | `get_platform_weather_image`、`meteorological_trajectory_analysis` | 无 | 是 |
| `knowledge_base` 知识库 | read | `knowledge_qa_workflow`、`knowledge_document_reader` | `knowledge_graph_query` | 无 | 是 |
| `compute` 计算 | write | `execute_python`、`write_file`、`list_directory`、`search_files` | `execute_echarts_python`、`grep` | 无 | 是 |
| `charts` 业务图表 | write | — | `create_business_chart` | 无 | 是 |
| `report_package` 报告包 | write | `create_report_package` | 无 | compute、charts | 是 |
| `report_publish` 报告发布 | publish | `publish_report` | 无 | report_package | 是 |
| `ops_data` 运维业务数据 | read | 见附录 C | 见附录 C | 无 | 广东 |
| `ops_audit` 运维工单审核 | write | 见附录 C | 见附录 C | ops_data | 广东 |

2026-12-03 广东实际落地与上表附录 C 的设想不同：`air_monitoring`、`meteorology` 用项目清单整体替换共享清单（广东自有报表与气象工具），运维数据为项目插件 `guangdong_ops_metrics`（受限聚合），工单审核与故障诊断经委派 `ops`、`station_fault_diagnosis` 承接，不新增 `ops_data`/`ops_audit`/`fault_diagnosis` 插件。逐包清单见 `projects/guangdong/docs/web-assistant-plugins.md`。
| `fault_diagnosis` 站点故障诊断 | write | 见附录 C | 见附录 C | ops_data、knowledge_base | 广东 |
| `gis_spatial` GIS 空间分析 | read | `spatial_analysis`、`spatial_interpolation`、`get_map_program_receipt` | `resolve_map_data_asset`、`create_map_point_asset`、`visual_interaction`、`wait_map_program_receipt` | 无 | 否，见 §17 |

实施修订（见文首"实施与设计的差异记录"）：`air_monitoring` 只保留 main 上跨项目可注册的工具，其余由广东 extensions 补入；`report_package` 拆为 write 的报告包与 publish 的报告发布；低收益存根的工具移入 resident。共享清单已落盘于 `backend/app/agent/plugins/manifests/`。

resident 与 deferred 的拆分在实施时按实测 schema 大小调整，由 §12 的预算测试约束。拆分原则（deferred 默认档，2026-12 修订，对标 ZCode shouldDefer/alwaysLoad）：**deferred 是默认档，resident 是例外**——resident 只放每插件 1~3 个高频锚点与 ≤600 字符存根豁免线以下的小工具（豁免线以下声明进 deferred 也不会被存根化，放 resident 更诚实）；其余工具一律 deferred，以存根常驻、经 `tool_search` 取契约、调用即升级。启用插件 ≠ 常驻其工具 schema。

共享清单不含任何项目专属工具。项目专属工具由项目 `extensions` 补入（§15）。

不插件化：幻灯片与画板工具（工作空间模式）、office 工具（子 Agent）、`Task*` 工具（会商子模式的节点）、组分工具（已隐藏）。执法备考、知识图谱编辑、排期等角色专属能力，由需要它们的项目声明为项目插件。

## 14. 现有模式到组合的映射

| 现有模式 | 对应组合 | 顶层入口 |
| --- | --- | --- |
| query | `air_monitoring` + `meteorology` + `compute` + `charts`；另含 `gis_spatial`，助手侧暂不开放 | 转为场景预设 |
| expert | 上述组合 + `expert_analysis` 技能 + DAG | 转为场景预设 |
| knowledge | `knowledge_base` | 转为场景预设 |
| ops | `ops_data` + `ops_audit` + `report_package` + `knowledge_base` + 方法技能 | 转为场景预设（广东拆法见附录 C） |
| report | 数据插件 + `compute` + `charts` + `report_package` + `report_writing` 技能 + DAG | 保留为工作空间模式 |
| ppt、board | 无对应插件，经委派 + 工作空间升级到达 | 保留为可选入口 |

场景预设定义在 `project.yaml`：

```yaml
frontend:
  agent_presets:
    - id: data_query
      name: AI问数
      plugins: [air_monitoring, meteorology, compute, charts]
      skills: [monitoring_data_analysis]
      prompt: "例如：查询广州本月 PM2.5 日均浓度，并与去年同期对比"
```

点击预设等于新建助手会话、临时启用该组插件、预选技能、预填提示。这是单入口方案 F2 的落地形式。**（2026-12-03：预设未实施，暂不作为试点路径；能力经默认启用与用户开关到达。）**

## 15. 文件布局与分支归属

```text
backend/app/agent/plugins/
  models.py              PluginManifest、PluginCatalog、ResolvedPlugin
  loader.py              加载共享与项目清单、校验不变式、构建目录（按文件签名缓存）
  runtime.py             有效工具集计算、存根集、执行注册表注入
  manifests/<id>.yaml
  skills/<id>/<skill-id>/SKILL.md
projects/<project>/plugins/<id>/plugin.yaml
```

`project.yaml` 新增 `backend.plugins`，字段见 §4.2。

归属：共享插件、运行时、前端组件属于 main；项目插件、项目扩展、方法文档、预设文案属于 `project/*` 分支。

## 16. 实施顺序与验收

按依赖顺序分三步，每步可独立合并。第 1、2 步在 main 完成，第 3 步起进入项目分支（广东试点见附录 C.6）。

1. **清单与加载**：`models.py`、`loader.py`、`project.yaml` 字段、不变式与预算测试、`GET /api/plugins`、`EnabledPlugin` 解析。
2. **运行时**：有效工具集计算、存根集注入 `tool_search` 候选、执行注册表注入、单工具超时、`publish` 确认、审计。前端插件设置页。
3. **内容与试点**：助手提示词改写、7 个共享插件的方法文档、场景预设、广东运维插件与项目扩展。

验收标准：

- §20 的效率达标线。
- 同一配置下，相邻迭代的 tools 与 system blocks 逐字节一致。
- 越权零发生：任何路径下模型都调不到基础集与已启用插件之外的工具；未启用插件的工具在任何路径下都调不到。
- 单入口方案 E 关卡的指标沿用，按 `agent_route_decisions` 对比启用配置与首轮时长。

## 17. 终态：统一入口的能力覆盖

终态下助手是唯一对话入口，三种执行方式配合覆盖全部交互场景：

| 执行方式 | 解决什么 | 开销特征 |
| --- | --- | --- |
| 插件直载 | 专业能力在主循环内直接用 | 常驻工具 0 额外往返；首次用延迟工具 +1 次 `tool_search` |
| 子 Agent 委派 | 隔离大上下文、长时后台、专属界面多轮编辑 | 父 2 次 + 子 N 次；主会话只吸收摘要卡 |
| 动态 DAG | 多个独立子任务并行、有依赖的编排 | 父 2 次 + 节点并行执行 |

每个现有场景从助手到达的路径：

| 场景 | 到达路径 | 现状 | 需要补的 |
| --- | --- | --- | --- |
| 问数 | 直载：`air_monitoring` + `meteorology` + `compute` + `charts`；多城市批量走 DAG | 本设计覆盖 | 无 |
| 知识问答 | 直载：`knowledge_base` | 本设计覆盖 | 无 |
| 运维 | 直载：`ops_data` + `ops_audit` + `report_package` + 方法技能 | 本设计覆盖 | 无 |
| 专家研判 | 直载：数据插件 + `expert_analysis` 技能 + DAG | 本设计覆盖 | 无 |
| 报告 | 直载：`report_package` + `report_writing` 技能 + DAG | 自动复核只按模式触发 | 报告仍在报告模式或委派内完成 |
| 办公文档 | 委派 `office` | 已有 | 无 |
| 幻灯片、画板 | 委派 + 工作空间升级 | 已有 | 无 |
| 项目场景（执法备考、图谱编辑等） | 项目插件 | 机制支持 | 由项目分支声明清单 |
| 会商等内部子模式 | DAG 节点 | 已有 | 无 |
| 定时任务 | 不经助手，以模式运行 | 不变 | 不在终态范围 |

两个实施时要确认的点：

1. **报告成稿是否依赖 `bash`**。报告模式白名单里有 `bash`，它是无命令白名单的真实 shell（Linux 下 Bubblewrap 隔离）。初始划分未纳入，风险级别需单独评估。若成稿依赖它，决定由哪个插件承载。
2. **GIS 的地图交互面**。目前只在 `mode=query` 存在，`gis_spatial` 因此暂不开放给助手。开放的前提是把地图交互上下文从"绑定模式"改为"绑定会话"。

终态下所有顶层入口都是可选捷径。对话类场景转为场景预设；幻灯片与画板保留入口。是否隐藏入口，由单入口方案 F 阶段按试点数据决定。

## 18. 用户如何得到"场景模式"的效果

| 场景模式 | 本设计 |
| --- | --- |
| 进入会话前选定一个模式 | 插件在设置里启用；工具就绪，无需会话内选择 |
| 工具与提示词随模式固定 | 工具随启用的插件进入；方法由技能按需读取 |
| 换场景要换会话，上下文丢失 | 启用另一组插件即可，同一会话上下文保留 |
| 带模式专属的人格与记忆 | 助手人格与记忆不变，这是优点 |
| 角色裁剪 | 禁用不需要的插件，减少工具噪声与常驻预算 |

与 ZCode 的对应：启用 = `enabledPlugins`；项目默认 = `defaultEnabled`；设置页开关 = 插件商店的启用按钮。没有"安装"与"启用"两层，因为插件全部随代码发布，不存在下载。

## 19. 执行方式的选择规则

写进助手基础提示词，按顺序判断，取第一个满足的：

1. 基础集能直接完成的，直接做。
2. 已启用插件能完成的，直接做。参数不熟时先 `tool_search` 取契约；方法不熟时先 `view_skill`。
3. 满足以下任一条，委派或走 DAG：需要隔离大上下文（工具输出大、分支多）；多个相互独立的子任务可并行；预计运行时间长，用户不必等待。
4. 需要专属界面多轮编辑（幻灯片、画板），委派并申请工作空间升级。
5. 没有任何路径能完成，如实说明缺什么能力。

`assistant_capabilities.py` 的能力目录相应增加 `plugin` 一类，指令为"已启用插件，直接使用"；`workspace` 一类的指令从"向用户给出专业模式与可用提问文本"改为"委派并申请工作空间升级"。**（2026-12-03：未采用该改造，能力发现沿用生效插件目录与 `list_skills`/`view_skill`，见「实施校准」第 9 条。）**

## 20. 效率保障

"不影响效率"是前提。拆成可度量的条件。

各路径相对直连专业模式的成本：

| 路径 | 额外模型往返 | 上下文差异 |
| --- | --- | --- |
| 常驻工具直载 | 0 | 助手基础提示词比专业模式提示词重（人格、记忆、契约）；工具 schema 相同 |
| 延迟工具直载 | 首次 +1（`tool_search`），之后 0 | 存根替代完整 schema，常驻更省 |
| 委派 | 父 2 + 子 N | 主会话只吸收摘要卡；子 Agent 冷启动 |
| 动态 DAG | 父 2 + 节点并行 | 同上 |

直连问数模式做一个简单查询，本身也是"父循环决定、子节点取数、父循环汇总"。所以直载不慢于直连；延迟工具的首次多 1 次与直连模式的"决定"那次相当。

需要正视的四个成本：

1. **基础提示词更重**。守门：助手基础提示词不超过 12K 字符；常驻 schema 不超过 65K（§12）。前缀缓存把这部分摊薄。
2. **思考档位**。主循环按用户档位运行，`auto` 档保持思考；子 Agent 与 DAG 节点一律关闭思考（`llm_thinking_policy.py`）。直载的机械取数因此是"带思考的主循环调用"：往返少，单次可能更慢，与今天顶层问数模式的父循环一致。本期不引入插件级思考策略，由试点数据决定。
3. **主会话上下文增长**。直载的工具输出留在主会话，比隔离执行更早触发压缩。规则：输出大、分支多的任务走委派或 DAG（§19 第 3 条）。
4. **启用变更导致缓存失效**。频率低。

度量按路径分组，对照直连模式基线：

- 每任务模型往返数；
- 首轮时长与任务总时长；
- 输入 token 的缓存读与未缓存写；
- 压缩触发次数；
- `tool_search` 调用次数与命中率。

达标线：

- 常驻工具直载：每任务往返数与首轮时长不劣于直连对照。
- 延迟工具直载：往返数不高于直连对照加 1。
- 委派与 DAG：与现状持平。

## 21. 故障隔离

以 ZCode 的实际做法为准，不多做。插件是**逻辑上独立、物理上不独立**的单元：与助手同进程、同事件循环、同对话上下文，不是微服务。

### 21.1 隔离成立的故障

| 故障形态 | 影响其他能力吗 | 靠什么 |
| --- | --- | --- |
| 清单写错（schema、划分、依赖、预算） | 否 | 加载期拒绝该插件（§3.2） |
| 插件不可用、被禁用 | 否 | 不进工具集，任何路径都调不到（§4） |
| 外部数据源宕机或变慢 | 否，只影响该插件的工具 | 划分判据保证一个插件对应一个数据源（§2）；工具报错后本轮继续 |
| 工具抛异常 | 否 | 执行器捕获，返回错误观察 |
| 工具调用超时 | 否 | 单工具超时（§3.1、§5.1） |
| `execute_python` 崩溃或卡死 | 否 | 子进程执行，超时终止进程 |

### 21.2 不隔离的四种情况

| 情况 | 本设计 | ZCode |
| --- | --- | --- |
| 工具阻塞事件循环 | 会冻结整个 worker 上的所有会话。靠守门测试 `test_async_no_blocking_calls.py` 约束 | 没有这个问题：工具跨进程调用，等待有超时 |
| 启动期导入错误 | 全局注册表启动时导入全部工具模块，一个模块有语法错误，整个服务起不来。保持 fail-fast，靠合并前测试挡住 | 插件加载失败只跳过该插件，启动继续 |
| 进程级崩溃 | 原生库段错误会带走整个 worker，由 uvicorn 重启 | MCP 服务、钩子、扩展宿主都是独立进程 |
| 共享上下文 | 已启用插件共用一个上下文窗口。靠预算上限与数量约束（§12） | 同样不隔离 |

前三项的差异都来自同一件事：ZCode 把执行代码的组件放在独立进程，本设计的工具是进程内 Python。

### 21.3 与 ZCode 对齐的做法

| ZCode 的做法 | 本设计的对应 |
| --- | --- |
| 坏插件只跳过自己，启动继续；全部解析成功才合入，失败的不留部分组件 | 加载期拒绝该插件并告警，插件整体不生效（§3.2） |
| 每个工具调用都有超时：MCP 默认 30 秒、通用默认 300 秒，可按工具覆盖 | 清单 `tools_timeout`，缺省 120 秒；超时返回错误观察，本轮继续 |
| 技能是纯文本，加载时校验，坏一个只丢一个 | 方法文档是技能，校验与丢弃规则沿用现有技能机制 |
| 钩子是独立进程，默认 60 秒超时，失败放行 | 一期不引入插件钩子 |
| 没有熔断，没有失败计数；工具无论失败多少次照常可见 | 不做降级提醒，不做熔断 |

执行器层目前没有统一的工具超时（`executor.py`、`tool_coordinator.py` 里没有 `wait_for`），超时靠各工具自己实现。插件运行时在注入工具实例时用 `asyncio.wait_for` 包裹。被取消的 `to_thread` 线程仍会跑到它自己的超时，只是结果被丢弃。

### 21.4 进程外执行

要做到微服务级隔离，需要把插件工具搬到独立进程，宿主经进程间调用，即 ZCode 中 MCP 的角色。它能解决 21.2 的第 1、3 项，解决不了第 4 项。

本期不做。理由：现实中的主要故障是外部数据源问题，已被异步模型与工具级错误处理隔离；搬迁要为约 40 个工具重建执行上下文传递，仓库目前没有可用的 MCP 客户端。清单模型与此兼容：将来只改工具的执行方式，清单与启用不变。

### 21.5 `compute` 的沙箱形态

`execute_python` 在 Linux 上是 fail-closed 的 Bubblewrap 沙箱：不可见项目根目录与宿主 home，无网络。在 Windows 上没有命名空间沙箱，只有临时工作目录、净化环境变量和超时终止进程（`execute_python_tool.py:1134`）。广东部署机是 Windows。

这是该工具的既有性质，今天专家、问数、报告模式已在如此使用。若认为助手不该在 Windows 上拿到该能力，把 `compute` 在广东项目里设为不默认启用。

## 22. 决策记录

| # | 决策 | 理由 | 重新考虑的条件 |
| --- | --- | --- | --- |
| D1 | 插件介于场景与工具之间，粒度按 §2 四条判据 | 场景重叠严重且带人格；单工具不构成授权边界 | 目录超过 12 个，或单插件常驻超过 12 个 |
| D2 | 授权来源是清单，不是模式 | 模型只能在已批准的组件间选择；可审计 | 无 |
| D3 | **没有会话内激活**，启用即可见 | 与 ZCode 一致；少一层状态、少一次前后端同步、少一次缓存失效 | 试点显示工具过多导致选择困难 |
| D4 | 方法写成技能，不做插件知识系统层 | 与 ZCode 一致；复用既有 `list_skills` / `view_skill` | 某个插件的方法必须每轮常驻才正确 |
| D5 | 启用是单层开关，没有"安装" | 插件全部第一方，无下载；两层状态会分叉 | 需要跨用户统计启用率时再议 |
| D6 | 工具分常驻与延迟两档 | 与 ZCode `alwaysLoad` / `shouldDefer` 同构；复用现有存根机制 | 无 |
| D7 | `risk` 决定是否需要执行确认 | 减少无效组合；与 ZCode `needsApproval` 同义 | 出现需要独立于风险级的策略 |
| D8 | 不做熔断、失败计数与降级提醒 | 与 ZCode 一致 | 试点数据显示模型在故障插件上反复空转 |
| D9 | 单工具超时由插件运行时加 | 与 ZCode 一致；执行器层目前没有 | 执行器提供统一超时后并入 |
| D10 | 本期不做进程外执行 | 仓库没有现成的进程外通道 | 某个插件引入不稳定的原生依赖，或需要独立发布 |
| D11 | 幻灯片、画板不是插件 | 带专属编辑界面 | 界面完成会话绑定改造 |
| D12 | 默认只对助手开放 | 与最终形态一致；定时任务有稳定的模式绑定 | 其他模式提出明确需求 |
| D13 | 运维拆成 ops_data、ops_audit、fault_diagnosis，报告复用 report_package | 广东 4 个运维模式重叠 23%–48%，共享数据访问必须独立成插件才不违反 I1 | 运维数据域继续分化时，按域再拆 ops_data |
| D14 | 试点从广东开始，按插件逐个灰度 | 广东运维场景最完整（4 模式 50 工具 11 个定时任务） | 无 |
| D15 | `@` 引用二期做 | 启用后工具已在工具集，引用只是加强提示 | 试点显示模型找不到插件工具 |
| D16 | 报告自动复核一期不改 | 报告仍在报告模式或委派内完成 | 报告改为插件直载时一并改造 |

## 23. 明确不做

- 插件市场、下载、第三方插件分发。插件全部随代码与项目配置发布。
- 会话内激活态、插件 SSE 事件、`manage_plugins` 工具。
- 插件目录与插件知识两个系统提示词层。
- 用户级"安装"与"默认激活"两套状态。
- 插件人格、记忆、模型档位、专属界面。
- 插件钩子（一期）。
- 嵌入或分类器预分流。
- 运行中热改清单：清单按文件签名缓存，下一轮生效。
- 场景式复合插件。
- 定时任务与子 Agent 宿主的插件开放。
- 插件级思考策略（本期）。
- 插件工具的进程外执行。

## 附录 A：与 ZCode 插件机制的逐条对照

| 维度 | ZCode 实际实现 | 本设计 |
| --- | --- | --- |
| 打包 | manifest：agents、commands、skills、hooks、mcpServers、ui | manifest：tools、skills（方法）、risk、requires |
| 划分轴 | 工具族与产物类型，没有场景插件 | 相同，能力域 |
| 启用 | 工作区级 `enabledPlugins` 映射，缺省取 `defaultEnabled` | 项目默认 + 用户覆盖，缺省取 `default_enabled` |
| 会话内激活 | **不存在** | 不做 |
| 会话冻结 | 会话创建时冻结插件身份目录，不热加载 | 每轮按当前配置组装，启用变更下一轮生效 |
| 工具可见性 | 启用的插件其工具在会话工具集内 | 相同 |
| 上下文控制 | 一行技能目录 + 大工具 `shouldDefer` 存根 + ToolSearch 按需取 schema | 相同，复用现有 `list_skills` / `tool_search` / 存根 |
| 插件知识 | 就是插件自带的 skills | 相同 |
| `@插件` | capability hint reminder，不改变权限 | 二期移植 |
| 失败隔离 | 坏插件跳过；单工具超时；钩子独立进程且失败放行；无熔断 | 坏插件拒绝加载；单工具超时；无钩子；无熔断 |
| 进程隔离 | MCP 服务、钩子、扩展宿主独立进程 | 不做 |
| 模型代安装 | 不允许，必须用户确认 | 无"安装"，只有用户可改的启用开关 |

## 附录 B：代码落点

| 位置 | 改动 |
| --- | --- |
| `react_agent.py:596-605` | 助手注册表过滤后，按已启用插件注入插件工具实例 |
| `agent_runtime.py:1499` `_allowed_tool_names_for_state` | 并入已启用插件的工具名 |
| `agent_runtime.py:1164` `_run_planner_stream` | 按插件取 schema 并合并；存根集合并入 `state.deferred_tool_names` |
| `agent_runtime.py:195` `_setup_deferred_tools` | `ToolSearchTool` 支持插件候选集 |
| `agent_runtime.py:454` `_prefetch_knowledge_evidence` | 不改；知识证据仍按知识模式触发 |
| `context_builder.py:22-40` | 不改；不新增系统层 |
| `executor.py:489`、`executor.py:499` | 不改；未启用的工具保持"工具不存在" |
| `tool_adapter.py:818` `make_stub_schema`、`:864` `apply_deferred_tool_stubs` | 复用，不改动语义 |
| `selection_context.py` `SkillSelection` | 增加 `plugin` 字段 |
| `api/skills_routes.py:54-57` | 兼容性改按有效工具集计算（已实施：`_effective_tools`） |
| `user_preferences.py` | 增加 `plugin_enabled` 键（已实施：`get_plugin_overrides` / `set_plugin_enabled`） |
| `api/agent.py` analyze_stream | publish 确认的会话持久化与一次性授权取出（已实施） |
| `app/api/plugin_routes.py` | 新增：`GET /api/plugins`、`PUT /api/plugins/{id}/enabled`（已实施，owner=core 注册） |
| `app/agent/plugins/{models,loader,runtime}.py` | 新增：清单模型、目录加载与不变式校验、启用解析/工具注入/超时/publish 确认（已实施） |
| `app/agent/plugins/manifests/*.yaml` | 新增：8 个共享插件清单（已实施） |
| `frontend/src/components/management/PluginManagementPanel.vue` | 新增：插件设置页（已实施，侧栏「插件」入口） |
| `assistant_capabilities.py` | ~~增加 `plugin` 一类，改写 `workspace` 指令~~（2026-12-03 未做，见「实施校准」第 9 条） |
| `assistant_role_contract.py`、`assistant_prompt.py` | 按 §9.1 改写 |
| 前端新增 | 插件设置页；二期 `@` 面板分组 |
| `test_agent_mode_context_budget.py` | 增加插件预算用例 |

## 附录 C：运维场景在广东分支的拆法

### C.1 事实

广东分支上运维不是一个模式，而是一个由 4 个模式组成的场景组（`projects/guangdong/project.yaml`，分支 `origin/project/guangdong`）：

| 模式 | 前台名 | 工具数 | 定位 |
| --- | --- | --- | --- |
| `ops` | 运维工单审核 | 25 | 例行工单规则筛查、故障工单人工复核，出正式审核报告 |
| `gd_query` | 运维问数生图 | 37 | 工单、告警、巡检、绩效、设备、站点、到报率七域指标查询与图表 |
| `station_fault_diagnosis` | 站点故障诊断 | 15 | 按站点、工单或异常现象即席诊断，图谱候选加证据核验 |
| `operations_analysis` | 运维操作风险分析 | 11 | DAG 父模式，编排 9 个子模式（7 个数据域 + 常态分析 + 风险分析）出具正式报告 |

四个模式的工具两两重叠 23%–48%（ops 与 station_fault_diagnosis 最高，48%），合计 50 个不同工具；只有 7 个基础工具（会话资源、读写文件、提问）四个模式都有。这正是"用户选错模式"的成因而非偶然：故障诊断的 15 个工具里 13 个与工单审核重合。

### C.2 拆成 3 个插件加复用 1 个

| 插件 | risk | resident | deferred | requires |
| --- | --- | --- | --- | --- |
| `ops_data` 运维业务数据 | read | `guangdong_query_metrics`、`execute_guangdong_mart_sql`、`guangdong_station_catalog`、`execute_ops_sql_query` | `station_operation_daily`、`query_gd_suncere_station_hour_new`、`query_gd_suncere_station_day_new` | 无 |
| `ops_audit` 运维工单审核 | write | `ops_audit_fetch_dataset`、`ops_audit_run_rules`、`ops_audit_inspect` | `ops_audit_reconcile_checklist`、`ops_audit_retrospective_stats` | ops_data |
| `fault_diagnosis` 站点故障诊断 | write | `knowledge_graph_build` | 无 | ops_data、knowledge_base |
| 复用 `report_package` 与 `report_publish` | write/publish | 同共享清单 | 同共享清单 | ops_data、compute、charts（报告发布经 extensions 加进 report_publish.requires 或由依赖链到达） |

- `ops_data` 是四个模式共用的数据底座，抽出来之后其余插件才有各自的边界。
- 七个数据域在 `operations_analysis` 的子模式里按域再切工具，属于同一插件的阶段可见性，不另立插件（`mode_workflows` 已有该机制）。
- `fault_diagnosis` 只声明 `knowledge_graph_build`（写图谱）。读图谱的 `knowledge_graph_query` 已在 `knowledge_base` 里，诊断经 `requires` 拿到，不重复声明，否则违反 I1。
- 报告不另立插件：复用 `report_package`。运维报告与监测报告的区别在方法技能（`ops_audit_workflow`、`operations-risk-prevention-report`），这正是"插件正交、技能承载方法"的落点。

### C.3 共享层与项目层的分工

| 内容 | 归属 | 位置 |
| --- | --- | --- |
| 三个插件的清单 | 共享 | `backend/app/agent/plugins/manifests/` |
| 通用方法（工单审核通用流程） | 共享 | `backend/app/agent/plugins/skills/` |
| 广东工单类型字典、27 类流程、口径红线（如"例行单超期以源系统标记为准"） | 项目 | `projects/guangdong/skills/`（分支已有 `fault-work-order-review`、`station-alarm-diagnosis`、`data-audit-review` 等） |
| `guangdong_*`、`query_gd_suncere_*`、`station_operation_daily` 等工具 | 项目扩展 | `extensions.ops_data` 追加到 resident 或 deferred |
| 场景预设（运维工单审核、运维问数生图、站点故障诊断、运维操作风险分析） | 项目 | `frontend.agent_presets` |

共享插件只声明共享工具与被 `disabled_tools` 放行的工具；广东工具由项目扩展补入。许昌、江西可复用同一套运维插件，各自只写扩展与方法。

### C.4 四个预设

```yaml
frontend:
  agent_presets:
    - id: ops_audit
      name: 运维工单审核
      plugins: [ops_data, ops_audit, report_package]
      skills: [ops_audit_workflow]
      prompt: "审核上周例行工单，按规则列出问题清单"
    - id: ops_query
      name: 运维问数生图
      plugins: [ops_data, charts]
      skills: [monitoring_data_analysis]
      prompt: "统计本月全省故障工单量，并按城市对比完成率"
    - id: fault_diagnosis
      name: 站点故障诊断
      plugins: [ops_data, fault_diagnosis, knowledge_base]
      skills: [fault_diagnosis_workflow]
      prompt: "××站 PM10 昨天数据异常，帮忙诊断原因"
    - id: ops_analysis
      name: 运维操作风险分析
      plugins: [ops_data, report_package, charts]
      skills: [operations_risk_prevention_report]
      prompt: "生成本月运维分析报告"
```

预设只是"临时启用这一组插件 + 预选技能 + 预填提示"，不改变用户的启用配置。**（2026-12-03：未实施。）**

### C.5 需要泛化的模式键

`operations_analysis` 是 DAG 父模式，`gd_ops_*` 是 DAG 节点，二者不经插件到达，保持现有机制。以下按模式写死、需要处理的地方：

| 位置 | 现状 | 处理 |
| --- | --- | --- |
| `create_scheduled_task.py:22`、`spawn/tool.py:157` | 运维任务的 `execution_mode` 固定为 `ops` | 定时任务与 spawn 不进插件范围（§7.5），保留 `ops` 模式。若下线 `ops` 前台入口，`ops` 仍保留为可执行模式，仅隐藏界面 |
| `profiles.py:60` | `ops` 的 profile 为 `orchestrator` | 委派到 `ops` 时沿用 |
| `ops_audit/review_artifacts.py:124`、`semantic/reviewer.py:1757` | 硬编码 `learning_mode="ops"`、`AgentCaseLibrary("ops")` | "学习域"与"会话模式"显式分离，保留 `ops` 作为业务域标识。这是唯一需要改语义的地方 |
| `human_feedback_routes.py:227` | `learning_mode = request.learning_mode or session_mode` | 保持：显式 `learning_mode` 优先 |
| `react_agent.py:1084` | 报告自动复核按 `manual_mode == "report"` | 一期不改（§7.4） |

### C.6 广东试点的接入顺序

1. main 完成实施第 1、2 步（清单与加载、运行时、前端设置页）。
2. 分支 `origin/project/guangdong` 合入 main，声明 `ops_data` 的项目工具扩展、`ops_audit` 与 `fault_diagnosis` 的广东方法技能，配置四个场景预设。
3. 先只启用 `ops_data`（read，无副作用），对比"运维问数"预设与直连 `gd_query` 的答对率与往返数。
4. 加 `ops_audit` 与 `report_package`，对比工单审核预设与直连 `ops`。
5. 加 `fault_diagnosis`，对比故障诊断预设与直连 `station_fault_diagnosis`。
6. `operations_analysis` 保持 DAG 父模式不变，作为"重型并行"通道。

灰度按插件逐个打开：任一插件效果不达标，禁用该插件、预设回退到直连原模式，其余插件不受影响。

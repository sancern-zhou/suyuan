# 江苏运维项目结构与需求定位指南

更新日期：2026-11-04  
阅读对象：产品、需求人员及新加入成员（借助 AI 编程参与开发）  
使用方式：先读第 1～4 节建立结构认识；接到具体需求时查第 5 节定位表。

> 目标：接到需求时能回答三个问题——**涉及哪个模块？入口文件在哪？顺着哪条链路查证？**

## 1. 项目结构一张图

江苏项目 = 公共前后端平台 + 江苏项目配置 + 江苏专属业务模块。

```text
projects/jiangsu-ops/project.yaml                 江苏项目总配置
       │
       ├─ frontend：展示哪些场景、首页文案、卡片文案覆盖
       ├─ backend.tools / fetchers：启用哪些江苏工具和数据抓取器
       ├─ backend.agent_mode_tools：每个场景开放哪些工具
       ├─ backend.mode_prompt_files：每个场景加载哪份提示词
       ├─ backend.agent_workflow_modes：报告编排的内部子智能体
       └─ scheduled_tasks：启用哪些定时任务（JSON 种子见同目录）
       │
浏览器 → Vue 页面 → HTTP / SSE 请求 → FastAPI 后端（web 进程）
                                     │
                                     ├─ Agent：理解任务、按白名单调用工具
                                     ├─ Tool：查数据、取证据、跑审核规则
                                     ├─ Service：业务规则、数据处理与存储
                                     └─ 外部平台 / 数据库 / 知识库
                                     
worker 进程独立运行：抓取数据、执行定时任务、生成审核与报告结果
```

四个定位锚点概念（只讲结构，不展开各场景业务）：

- **模式（mode）**：一个业务场景的技术标识（如 `ops`、`jiangsu_query`），决定该场景开放哪些工具、加载哪份提示词。场景与模式的对应关系以 `project.yaml → frontend.agent_modes` 和 `mode_prompt_files` 为准。
- **工具（tool）**：AI 可调用的受控函数，如 `jiangsu_fetch_fault_work_orders`。**工具名是后端实现的最佳搜索锚点。**
- **提示词 / Skill**：提示词规定场景的行为与边界（`projects/jiangsu-ops/prompts/`），Skill 规定多步骤业务流程（`projects/jiangsu-ops/skills/`）。改文字不能替代改数据与规则代码。
- **定时任务**：任务定义在 `projects/jiangsu-ops/scheduled_tasks/*.json`，由 worker 加载执行。

## 2. 目录速查：什么东西放在哪里

以下路径均相对仓库根目录，不是相对 `backend/`。

| 目录 | 放的是什么 | 什么时候来看 |
| --- | --- | --- |
| `projects/jiangsu-ops/project.yaml` | 江苏总配置：场景、首页、工具白名单、提示词映射、任务清单 | **接到需求先查这里** |
| `projects/jiangsu-ops/prompts/` | 各场景行为、口径和输出约束 | AI 答法、流程或业务边界不对 |
| `projects/jiangsu-ops/prompts/internal/` | 报告内部数据域与分析子智能体提示词 | 报告取数分工、分析边界有问题 |
| `projects/jiangsu-ops/skills/` | 工单审核、监管报告等操作流程手册 | 多步骤业务流程需要调整 |
| `projects/jiangsu-ops/scheduled_tasks/` | 项目定时任务 JSON：周期、参数、提示词 | 定时报告、巡检任务的执行方式 |
| `frontend/src/views/` | 页面级入口 | 页面路由和整体工作区 |
| `frontend/src/components/` | 首页、对话、审核台、事件中心等业务组件 | 页面布局、按钮、展示和交互 |
| `frontend/src/config/agentModes.js` | 智能体卡片通用定义、图标和默认文案 | 卡片名称、简介、标签、图标 |
| `frontend/src/services/`、`frontend/src/api/` | 浏览器调用后端接口的代码 | 请求参数、接口地址、返回数据使用 |
| `backend/app/api/` | HTTP API 路由：接收前端请求 | 页面直接调用的后端接口 |
| `backend/app/api/agent.py` | 对话分析 `/api/agent/analyze` 等入口 | AI 对话请求和流式返回问题 |
| `backend/app/agent/` | Agent 运行、提示词组装、工作流编排 | 模式路由、工具调用、子智能体编排 |
| `backend/app/tools/jiangsu/` | 江苏专属业务工具 | 工单、告警、巡检、设备控制等取数与动作 |
| `backend/app/tools/query/` | 通用查询及江苏语义层、受控 SQL 工具 | 指标查询、数据明细、统计口径 |
| `backend/app/services/` | 业务实现、规则引擎、证据和报告处理 | 真正改业务逻辑，而不只是改提示词 |
| `backend/app/fetchers/` | 数据抓取、同步和反馈任务（含江苏专属文件） | 数据没进库、同步周期或字段映射问题 |
| `backend/app/scheduled_tasks/` | 定时任务执行框架与任务构造 | 调度、重试、执行状态问题 |
| `backend/tests/` | 后端测试 | 修改后验证规则与接口 |
| `AGENTS.md` | 构建、部署、分支归属等硬规则 | **任何代码修改前先读** |

## 3. project.yaml：江苏的总目录应该怎样读

### 3.1 `frontend`：用户能看到什么

```yaml
frontend:
  agent_modes:                  # 江苏开放哪些场景（模式 ID 清单）
  default_agent_mode: ops
  agent_platform_layout: coordinator
  coordinator:                  # 苏环智管首页：名称、简介、快捷问题、演示组件
  agent_mode_overrides:         # 江苏覆盖通用卡片的名称、介绍、欢迎语
```

改卡片文案先查 `agent_mode_overrides`，改首页文案和快捷问题先查 `coordinator`；通用默认值在 `frontend/src/config/agentModes.js`，不要反过来改。

### 3.2 `backend.agent_mode_tools`：每个场景能用哪些工具

```yaml
agent_mode_tools:
  ops:
    - jiangsu_fetch_fault_work_orders
    - jiangsu_fetch_fault_work_order_detail
    - jiangsu_fetch_review_evidence
```

工具名是追踪后端实现的锚点：全仓搜索工具名即可找到定义、注册和调用它的提示词/技能。注意工具必须同时出现在 `backend.tools`（项目启用清单）里才会被加载。

### 3.3 `backend.mode_prompt_files`：AI 按什么规则工作

```yaml
mode_prompt_files:
  ops: projects/jiangsu-ops/prompts/ops.md
  jiangsu_query: projects/jiangsu-ops/prompts/jiangsu_query.md
```

“AI 回答不谨慎”先读对应提示词和 Skill；若确定性规则本身错误，要继续找规则实现，不能只润色提示词。

### 3.4 `backend.agent_workflow_modes`：报告的内部分工

`operations_analysis` 是报告编排父模式，不持有取数工具；`agent_workflow_modes` 定义按数据域拆分的内部子模式（工单、告警、巡检、质控、设备、站点人员、平台率值等）及分析、补证子模式。每个子模式有自己的工具面、提示词、迭代次数和超时。**报告某部分数据不对，先定位对应数据域子模式，而不是改整个报告程序。**

### 3.5 `backend.fetchers` 与 `scheduled_tasks`

`fetchers` 是项目启用的数据抓取器清单（实现在 `backend/app/fetchers/`，含 `fetchers/weather/` 下的江苏天气抓取）；`scheduled_tasks` 是启用的定时任务 ID。任务 JSON 种子在 `projects/jiangsu-ops/scheduled_tasks/`，启动时由 worker 同步加载，JSON 种子优先生效。

## 4. 三条请求链路（系统怎样运转）

### 4.1 对话链路

```text
frontend/src/views/ReactAnalysisView.vue
  → frontend/src/components/reactAnalysis/MainLayout.vue
  → frontend/src/services/reactApi.js
  → POST /api/agent/analyze（开发代理把 /api/suyuan/agent/analyze 改写为后端 /api/agent/analyze）
  → backend/app/api/agent.py
  → backend/app/agent/：按请求中的 mode 加载提示词 + 工具白名单 + 技能
  → 工具或子智能体执行
  → SSE 流式返回，消息列表和右侧面板展示
```

前端不直接查数据库；它提交 `agent_mode`，后端按 `project.yaml` 限制该模式能用的工具和提示词。

### 4.2 工作台链路（以故障工单审核台为例）

```text
frontend/src/components/management/WorkOrderReviewCenterPanel.vue
  → frontend/src/services/jiangsuWorkOrderReviewApi.js
  → /api/jiangsu/work-order-reviews
  → backend/app/api/jiangsu_work_order_review_routes.py
  → backend/app/services/jiangsu_work_order_review.py
  → 已采集的证据包与任务审核记录
```

**审核台展示已有证据**与**后台抓取并生成证据**是两条链路。页面缺字段可能只是前端没展示；系统里根本没有数据，才需要查抓取器和服务。

### 4.3 后台链路（worker）

web 进程只处理 HTTP 请求；抓取器、定时任务、报告生成由独立 worker 进程执行。worker 未运行时，抓取器和定时任务相关接口返回 503。数据链路：

```text
fetchers 定时抓取外部平台 → 落库 / 生成证据包
scheduled_tasks 到点执行 → 工作流 / 报告 → 产出文件与待审核结果
```

页面或对话里“没有数据”时，先分清是取数工具问题，还是抓取/定时任务没产出。

## 5. 按需求类型找模块：定位速查表

| 你要改的需求 | 第一入口 | 顺着检查 | 通常不应先改 |
| --- | --- | --- | --- |
| 江苏显示/隐藏某个场景 | `project.yaml → frontend.agent_modes` | 该模式工具配置、提示词映射和测试 | 直接删除整套通用组件 |
| 改场景卡片名称、欢迎语、标签 | `project.yaml → agent_mode_overrides` | `frontend/src/config/agentModes.js` 通用默认定义 | Agent 后端 |
| 改首页文案、快捷问题、演示组件 | `project.yaml → coordinator` | `CoordinatorHome.vue`；快捷问题另有运行时管理接口（见下） | 业务工具 |
| 改首页布局、地图、任务卡片 | `frontend/src/components/coordinator/` | `AgentPlatform.vue`、`MainLayout.vue` | 后端提示词 |
| 改对话后的业务规则 | `project.yaml → mode_prompt_files` + `agent_mode_tools` | 对应 prompt、Skill、工具实现 | 聊天页面组件 |
| 改工单审核台字段或交互 | `WorkOrderReviewCenterPanel.vue` | `jiangsuWorkOrderReviewApi.js` → API → service | Agent 运行时 |
| 改工单取数或证据内容 | `project.yaml → ops` 工具清单 | `backend/app/tools/jiangsu/fault_diagnosis.py`、`review_evidence.py` 及抓取器 | 仅改页面提示 |
| 改例行工单审核规则 | `skills/ops-work-order-audit/SKILL.md` | `backend/app/tools/jiangsu/ops_audit_review.py` → `services/ops_audit/` 规则与配置 | 只改 AI 最终措辞 |
| 改监测数据查询 | `project.yaml → jiangsu_query` 工具清单 | `prompts/jiangsu_query.md` → `backend/app/tools/jiangsu/query_tools.py`、`station_data.py` | 首页组件 |
| 改统计指标定义/计算 | 工具名 `jiangsu_query_metrics`、`execute_jiangsu_mart_sql` | `tools/query/` 语义层与受控 SQL；口径变化先经业务确认 | 让 AI 在提示词里现场算数 |
| 改报告某数据域 | `project.yaml → agent_workflow_modes` 对应子模式 | `prompts/internal/`、对应 Skill、该域工具与超时 | 整个 Agent 框架 |
| 改报告章节、写作和证据边界 | `prompts/operations_analysis.md` | 对应报告 Skill | 取数工具（除非数据本身错） |
| 改定时任务周期或说明 | `projects/jiangsu-ops/scheduled_tasks/*.json` | `project.yaml → scheduled_tasks`、任务构造与 worker | 前端任务页面 |
| 改数据同步周期/字段 | `project.yaml → backend.fetchers` | `backend/app/fetchers/` 对应文件与 service | 只改页面 |
| 改智能事件中心 | `smart_event_*` 模式与提示词 | `SmartEventCenterPanel.vue`、`jiangsuSmartEventsApi.js`、对应 API 与 service | 故障工单工具 |
| 改设备反控确认流程 | `device_control` 模式与提示词 | `DeviceControlProcessPanel.vue`、`backend/app/tools/jiangsu/device_control.py` | 绕过人工确认；必须专项评审 |

注意：快捷问题（首页“今日运维态势”等）除 YAML 种子外还有运行时管理接口（`backend/app/api/coordinator_config_routes.py`，管理台可增删改）。线上已维护过的快捷问题以数据库为准，改 YAML 不一定覆盖。

---

**定位口诀：先查 `project.yaml`；用模式 ID 找提示词；用工具名找后端实现；用 API URL 串起前后端；用页面文案找组件。**

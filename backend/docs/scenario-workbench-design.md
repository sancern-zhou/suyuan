# 场景工作台设计：智能事件研判与故障工单审核

> 状态：方向已确认。P0a 骨架已提交（2026-12-05，main `dcda5772`）；P0b 首批场景包已在 `project/jiangsu-ops` 实现（2026-12-05）。本文定义概念、原则、骨架、信息架构与分期，
> 实施情况见第十二节。
>
> 来源：对 DeepSeek Harness（`deepseek-ai/deepseek-harness`，master `841f76d`，dsh 0.2.3-alpha.3）外壳及其原型
> `dsh-superagent-prototype`（`8c32a9d`）的源码研读；对 DSH 插件生态里各类"工作台"插件，以及同类成熟产品公开设计文档的
> 检索（第二节，链接见文末"参考来源"）。
>
> 与既有文档的关系：第六节的统一阶段是[助手单入口方案](assistant-single-door-plan.md)阶段 D1 在审核/研判对象上的落地载体，
> 也是 [superagent 借鉴笔记](superagent-design-borrowing.md) P1-9 的前端对应项。

## 一、定义与问题

### 1.1 定义

**工作台是围绕一类工作对象，把"找到要做的 → 看清这一件 → 做出处置 → 进入下一条"收在一屏内的操作环境。**

一组页面要成为工作台，需同时满足三条：

| # | 条件 | 含义 | 出处 |
| --- | --- | --- | --- |
| 1 | 队列是统一入口 | 这类对象的全部待办在一个队列里，带状态，"需要我的"一眼可见 | SAP My Inbox、Defender Action center、Vibe Kanban |
| 2 | 工作面绑定当前对象 | 选中一条后队列保持可见；看清这件事所需的材料（证据、AI 结论）与处置动作同屏；下钻不离开 | Salesforce Split View、Sentinel 事件详情页、dsh-worktable |
| 3 | 能连续处理 | 处置完成后就地进入下一条 | Salesforce Split View |

AI 先做、人来审的场景再加三条：

| # | 条件 | 含义 | 出处 |
| --- | --- | --- | --- |
| 4 | AI 产出即待办 | agent 完成后对象自动进入"待我处理"，并标明来源 | Vibe Kanban、Defender 的 Action source 列 |
| 5 | 结论旁是证据 | AI 结论把事实、推断、未知、建议动作分开写，每个重要判断能定位到具体证据与时间窗 | Rootly、百度云内容审核 |
| 6 | 事实源唯一 | 工作台不另存一套状态，阶段从既有事实推导 | hanai、DSH 的推导式状态 |

### 1.2 现状

智能事件研判与故障工单审核两件事，页面已经齐了，但没有形成工作台。代码里有三个断点：

| # | 断点 | 证据 |
| --- | --- | --- |
| 1 | 看证据与做决定在两个页面 | 工单证据页写明"人工操作……统一在任务调度中心的审核卡片中进行，本页仅作证据查看"（`JiangsuWorkOrderReviewCenterPanel.vue:127`）；审核卡片又提示"完整审核依据、原始监测数据，请到工单审核工作台或对话工作区查看"（`TaskReviewPanel.vue`）。每单一个来回。 |
| 2 | 三个列表各管一段 | 任务调度中心只收 AI 提交之后的结果（`task_reviews`）；研判前的事件只在智能事件中心列表；没有 AI 研判的工单只在工单审核工作台自己的列表。 |
| 3 | 没有连续处理 | 任务调度中心、两个中心面板、审核卡片四个组件里都没有"下一条"入口；"进入对话区"会离开当前页去恢复执行会话（`ReactAnalysisView.vue:759`）。 |

根因不是缺功能，而是缺**绑定**：每个页面有自己的列表态与详情态；同两个组件在整页面板和右侧页签各挂一份，靠 `show-list-actions` 区分（`MainLayout.vue:141-152`、`RightPanelContainer.vue:265-283`）。

用 1.1 的条件对照：前三条都不满足。队列不是统一入口（断点 2），证据与处置不同屏（断点 1），不能连续处理（断点 3）。第 4 条只做了一半：AI 提交后会进任务调度中心，但队列行只显示任务名，不区分自动研判、手动派发和人工退回后的重跑。

本节引用的是 `project/jiangsu-ops` 分支上的文件：前端位于 `frontend/src/components/` 下，后端位于 `backend/app/` 下。

## 二、参考设计

### 2.1 DSH 本体

DSH 源码里没有叫"工作台"的模块，它是整个应用外壳：左栏找对象、中间做这件事、右侧页签是这件事的附属内容。它围绕自己唯一的场景（一个人在一个工作区里与 agent 协作）做对了一件事：

**一个选中的工作对象绑定所有区域。** 换对象时整个框架联动，没有页面跳转；需要人做的动作出现在注意力所在的位置。

| DSH 机制 | 位置（deepseek-harness 仓库内） | 本文怎么用 |
| --- | --- | --- |
| 三栏框架与类型化 slot：区域固定，内容由插件注册 | `packages/client/ui-layout/src/client/index.ts:54-122` | 第四节的框架与第五节的场景定义契约 |
| 状态从事实推导、不另存：`SessionStatus { running, pendingInteraction, completionUnread, completionFailed }` | `packages/client/ui-session-status/src/client/status.ts:16-28` | 第六节的统一阶段 |
| 页签类型声明可打开的资源地址，`openResource` 自动匹配 | `packages/client/ui-sidebar-right/src/client/tab-registry.ts:94-139` | P3 的页签注册表 |
| 非人发起的轮次带来源标记，在对话内折叠显示 | `packages/client/ui-chat/src/client/chat/turn-trigger.ts:35-88` | P1 对话记录页签的呈现 |

DSH 自己唯一的跨对象队列是实验性的代码评审页（`packages/experimental/client-ui-forge/src/client/review-page/review-mount.ts:209-244`，带侧栏计数），形状与任务调度中心相同。

明确不照搬：DSH 以会话为中心、没有跨对象的待办队列、同一时间只挂起一个交互、已读状态存内存。本场景以工作项为第一等公民，队列必须有，状态必须落库。

### 2.2 DSH 插件生态里的"工作台"

DSH 第三方插件市场里名称或描述带 workbench 的插件有三百多个，"工作台"一词有四种用法。与本文定义一致的是"领域工作台"。

| 用法 | 代表 | 它对工作台的定义与结构 | 可借鉴 |
| --- | --- | --- | --- |
| IDE 式工具台 | [deepseek-harness-workbench-plugin](https://github.com/loadingvx/deepseek-harness-workbench-plugin) | 对话页内的三栏环境："Conversation \| editor + terminal \| files / Git / Usage"；列宽与折叠状态跨会话记忆；控制面只对左侧打开的会话生效 | 面板绑定当前会话；布局记忆 |
| 项目工作台 | [dsh-worktable](https://github.com/Aisland-SJL/dsh-worktable) | "An agent-project workbench"：侧栏抽屉 + 可停靠分屏工作区 + 实时监控所有项目的 control room；项目与会话绑定，"opening a project switches the chat pane to its bound conversation" | 三态标记 working / needs you / run ended；点选标注（见 P3） |
| 领域工作台 | [hanai-investment-dsh](https://github.com/hancao97/hanai-investment-dsh) | "以 DeepSeek Harness 为 Agent 内核的本地优先 A 股研究工作台"：DSH 负责模型、Agent、工具、Session、事件与持久化，工作台负责数据、快照和整个界面；每次研判有独立工作区和持久会话；报告是带哈希的不可变版本快照 | 内核与工作台的分工；"不建立第二套 messages 或 turns 表"；产出即版本化快照 |
| 个人工作台 | [dsh-workbench](https://github.com/ityyq777/dsh-workbench) | "个人工作台是 DeepSeek Harness 的本地优先工作台：一个共享宿主加若干可独立安装的业务插件" | 共享宿主 + 业务插件的组织方式（骨架 + 场景包） |

两点提示：

- dsh-worktable 明确写"Run ended does not indicate task success"，且 control room 是"event-driven mirror, no model involvement"。队列状态是事实的镜像，不靠模型判断。
- 领域工作台的共同分工是：agent 内核做唯一事实源，场景工作台只管数据、呈现和操作路径。本方案照此划分，见原则 5。

### 2.3 同类成熟产品

| 产品 | 定义或做法（引文为原文） | 可借鉴 |
| --- | --- | --- |
| [Salesforce Split View](https://www.salesforceben.com/your-complete-guide-to-salesforce-split-view)（服务控制台） | "a type of list view used to display Salesforce information with the list on the left, and record detail on the right"；列表保持可见，"removes the need for navigating back-and-forth between the list and records"；适合 "going through records in sequence" | 条件 2、3 的直接依据 |
| [SAP Fiori Flexible Column Layout](https://www.sap.com/design-system/fiori-design-web/v1-145/page-types/page-layouts/flexible-column-layout) 与 [My Inbox](https://help.sap.com/docs/workflow-capability/workflow-cloud-foundry/working-with-tasks-in-my-inbox) | "Enables seamless navigation across multiple floorplans on a single page with resizable columns"；My Inbox 任务列表在左、任务详情在右 | 列可折叠；详情可全屏 |
| [Microsoft Sentinel 事件详情页](https://learn.microsoft.com/en-us/azure/sentinel/investigate-incidents) | "collecting all the relevant information and all the applicable tools and tasks in one screen"；左侧信息栏常驻，折叠后仍可改负责人、状态、严重度；洞察带链接，在页内打开底层查询；明确指出图状的代价是 "you end up having to switch contexts a great deal more" | P1 右区页签；每条结论可下钻到证据 |
| [Microsoft Defender XDR Action center](https://learn.microsoft.com/en-us/defender-xdr/m365d-action-center) | "single pane of glass"：Pending 与 History 两个页签；可逐条批准或拒绝，"or select multiple actions if they have the same type of action"；Action source 列 "tells you where each action came from"；History 即审计日志 | 队列"来源"列；同类批量处置（待定） |
| [Vibe Kanban](https://vibekanban.com/docs/core-features/reviewing-code-changes) | "When a coding agent completes a task, it automatically moves to the In Review column."；评审意见汇总提交，"combined into a single message for the coding agent to address"，任务回到 In Progress | AI 产出即待办；退回意见一次提交、整体作为 agent 的修正基准（现状已如此） |
| [Rootly AI SRE 设计原则](https://rootly.com/ai-sre-guide/concepts) | "An AI system earns trust when a responder can inspect the path from source material to conclusion."；输出分开写事实、推断、未知、下一步与建议动作；"Every important claim should point to a specific source and time window."；自治阶梯 observe → recommend → prepare → execute with approval → execute within policy；"Probabilistic AI investigates and recommends. Deterministic automation executes a pre-approved action." | 结论旁是证据；AI 只建议、确定性同步执行（现状已如此） |
| [百度云：多模态内容智能审核](https://cloud.baidu.com/article/11111934) | 融合层应"输出可解释的证据链，例如命中的文本片段、图像区域坐标、视频时间戳，供人工复核快速定位"；"灰区样本转人工复核" | AI 结论的证据引用带定位信息（见 P3） |

## 三、设计原则

1. **一个当前工作项绑定所有区域。** 框架只持有一份"当前工作项"，任何区域都不自带导航态；换工作项即整个框架联动。
2. **决策与证据同屏。** 决策栏常驻主工作面，不再"到另一个页面去点确认"；下钻在页内完成。
3. **支持连续处理。** 上一条 / 下一条；处理完自动进入下一条待办。
4. **骨架共用，场景只写自己的那部分。** 一个骨架承载所有工作台；场景以"定义 + 组件"接入，声明队列的列与筛选、证据分区、决策动作和页签，不复制框架。
5. **事实源唯一。** 工作台不另存一套状态。智能体平台（模式、技能、工具、证据包、审核生命周期）是唯一事实源，工作台只负责队列、呈现和操作路径；阶段一律从既有事实推导。
6. **AI 产出即待办，结论旁是证据。** agent 提交后工作项自动进入"待我处理"并标明来源；AI 结论与证据、审核依据同屏，退回意见一次提交并整体作为下一轮研判的修正基准。

## 四、信息架构

### 4.1 框架

| 区域 | 职责 | 内容 |
| --- | --- | --- |
| 顶栏 | 标识与切换 | 工作台标题、待我处理计数、切换到其他已注册的工作台 |
| 左：队列 | 找到下一件要做的事 | 按统一阶段分组，"待我处理"置顶；列与筛选由场景声明 |
| 中：主工作面 | 完成这一件 | 工作项标题与状态、上一条 / 下一条；审核目录 + 证据分区 + AI 结论；决策栏常驻底部 |
| 右：页签 | 这件事的附属材料，按需打开 | 对话记录（只读）、任务执行详情、事件对比、操作历史 |
| 浮窗（可选） | 边看边问 | 工作台自己的浮球，点开是与指定智能体的对话窗；跨工作项延续，不属于上面任何一区 |

主工作面以证据而非对话为中心：审核员的首要对象是证据与 AI 结论，对话记录是追溯材料。对结论有疑问时的追问走浮窗对话，不占用四个区。

### 4.2 当前工作项

骨架与队列、主工作面、页签之间只传递一个统一形状，各场景负责把自己的业务对象映射进来：

```ts
{
  kind: 'fault_work_order' | 'smart_event', // 场景
  subjectId: string,                         // 工单号 / 事件 ID；同一工作台内唯一
  reviewId?: string,                         // task_reviews.review_id；AI 未提交时为空
  sessionId?: string,                        // 执行会话，由 review 解析（task_review.resolve_review_conversation_session_id）
  title: string,
  site: string,
  occurredAt: string,                        // ISO 时间，用于同阶段内倒序
  stage: string,                             // 第六节，五个阶段之一
  source?: 'auto' | 'manual' | 'rerun',      // 来源：自动研判 / 手动派发 / 人工退回后重跑
  decision?: string,                         // AI 结论：approve / reject / needs_evidence / needs_action
}
```

骨架在入口处归一化并校验：缺 `subjectId`、阶段或来源取值不合法、`subjectId` 重复，都直接报错并显示在界面上，不静默丢行。

### 4.3 场景贡献面

每个场景声明四样东西，字段见 5.3 的契约：

| 贡献面 | 故障工单审核 | 智能事件 |
| --- | --- | --- |
| 队列列与筛选 | 审核建议、数据处置、审核结论；完成日期 | 事件状态、事件类型、等级；站点、时间、关键词 |
| 证据分区 | AI 研判结果、事件脉络、工单事实与流程节点、处置过程、附件、小时曲线、5 分钟数据等 | 事件事实与告警内容、线索标签、AI 研判、仪器状态、视频、同区对比等 |
| 决策动作 | 确认归档 / 退回工单 | 审核与归档、派单处理、事件反馈、增量研判 |
| 页签 | 对话记录、任务执行详情 | 对话记录、任务执行详情、事件对比、操作历史 |

## 五、骨架定义

骨架是共享层：所有工作台共用一套，场景只写自己的那部分。骨架落在 main，场景包落在项目分支。

### 5.1 骨架管什么，场景管什么

| 骨架负责 | 场景负责 |
| --- | --- |
| 布局：顶栏、队列、主工作面、右侧页签四区；折叠与宽度记忆 | 四个区里放什么 |
| 绑定：唯一的"当前工作项"，换项时四区联动 | 业务对象到工作项的映射 |
| 队列机制：调用取数、渲染筛选控件、按阶段排序、计数、选中、上一条 / 下一条 | 取数函数，筛选与列的声明 |
| 阶段词表与呈现：五态的名称、顺序、颜色 | 从业务事实推导阶段 |
| 处置后流程：刷新当前项、按策略进入下一条 | 调决策接口，以及处置后的业务动作 |
| 页签机制：注册、开关、随当前项联动、打开时随带上下文 | 页签里的内容 |
| 对话浮窗（场景声明后）：浮球与浮窗、取用该智能体模式的当前会话、随消息注入当前工作项事实、浮球位置记忆 | 用哪个智能体模式、浮窗的名字；让智能体能按业务编号取到结论与过程的工具 |

### 5.2 组成

落点 `frontend/src/components/workbench/`，文件名不带项目名：

| 文件 | 职责 |
| --- | --- |
| `WorkbenchFrame.vue` | 外壳：四区布局、折叠与宽度记忆；只持有一份当前工作项，并把状态提供给各区域 |
| `WorkbenchQueue.vue` | 默认队列：按声明的列与筛选渲染。场景可用自己的队列组件替换 |
| `workbenchCore.js` | 纯逻辑，不依赖 Vue：工作项归一化与校验、阶段词表与排序、上一条 / 下一条、处置后的去向、可见页签、布局读写 |
| `useWorkbench.js` | 状态与交互：取数、选中、处置后流程、页签、布局；`useWorkbenchContext()` 供区域组件取用 |
| `workbenchRegistry.js` | 注册表：`registerWorkbench(定义)`、`getWorkbench(id)`、`listWorkbenches()`；定义不合法时一次报全所有问题 |
| `workbenchConversation.js` | 对话浮窗的纯逻辑：当前工作项 → 工作项事实、该模式的会话状态取用、只读消息视图、发送键判定 |
| `WorkbenchConversationHost.vue` | 对话浮窗的宿主：浮球、浮窗外壳、Esc 收起、浮球位置记忆；`definition.conversation` 存在且有当前工作项时才渲染 |
| `WorkbenchConversationPanel.vue` | 浮窗内容：消息列表、进度、输入框、停止、新建对话、展开到对话区、待答交互 |
| 五个 `*.test.js` | 用 `node --test` 运行，入口 `npm run test:workbench` |

浮球与浮窗外壳本身是另一处共享件，落在 `frontend/src/components/floating/`：`FloatingBall.vue`（可拖动浮球）、`FloatingWindow.vue`（右侧固定浮窗）、`floatingBall.js`（夹取与拖动换算的纯逻辑）。它们是从助手浮窗宿主 `assistantFloating/AssistantFloatingHost.vue` 里抽出来的，助手浮窗改为组合这两个组件，行为不变。

另有一个共享的注册入口 `frontend/src/workbenchEntries.js`：main 上只有说明注释，项目分支合并后在此按包名 import 自己的场景包。

### 5.3 场景定义契约

```js
registerWorkbench({
  id: 'jiangsu-fault-work-order-review',
  title: '故障工单审核',
  order: 1,                                  // 可选：侧栏与切换器里的顺序，小的在前；不写则按注册先后排在后面
  queue: {
    // 返回 { items, total?, counts? }。total 缺省取 items.length；
    // 服务端分页时用 counts 给出各阶段总数，否则只能统计本页
    fetch: async ({ filters, stage, offset, limit }) => ({ items, total }),
    filters: [{ key: 'decision', label: '审核建议', type: 'select', options: DECISION_LABELS }],
    columns: [{ key: 'title', label: '审核标题' }, { key: 'stage', label: '阶段', width: 76 }],
    // 场景对统一阶段的唯一映射入口（第六节）
    stageOf: item => 'review',
    sourceOf: item => 'auto',                 // 可选：来源标记
    component: null,                          // 可选：用自己的队列组件替换默认队列
  },
  work: {
    component: FaultWorkOrderWorkSurface,    // props: { item }
    decision: {                              // 常驻主工作面底部；省略则没有决策栏
      component: ReviewDecisionBar,          // props: { item }；emit: decided
      when: item => item.reviewId && item.stage === 'review',
    },
  },
  tabs: [{ id: 'conversation', label: '对话记录', component: ConversationTab, when: item => !!item.sessionId }],
  // 可选：工作台自己的对话浮窗。agentMode 是场景声明的智能体模式，必须在该项目的模式表里；
  // title 是浮窗与浮球上的名字，不写则为"对话"
  conversation: { agentMode: 'station_fault_diagnosis', title: '研判智能体' },
  // 可选：处置后的流程。默认刷新队列并进入下一条"待我处理"；返回 { advance: false } 则留在原项
  afterDecide: async (item, result) => ({ advance: true }),
})
```

约定：

- 场景组件只接收 `item`，不得自带列表态或导航态；需要场景数据时按 `item.subjectId` 或 `item.reviewId` 自取。
- 筛选类型四种：`select`、`text`、`date`、`dateRange`。`select` 的 `options` 可以是数组，也可以是 `{ 取值: 显示名 }` 映射。
- 列是 `{ key, label, width?, format? }`。`stage` 与 `source` 两列由骨架渲染成标记；`occurredAt` 默认按浏览器时区显示到分钟，需要别的口径时给 `format`。声明了 `width` 的列在空间不够时按比例收缩，没声明的列平分剩余宽度且至少保留 96px，标题列不会被挤没。
- 替换默认队列的组件用 `useWorkbenchContext()` 取状态，可聚焦的列表容器加 `data-workbench-queue`，处置后焦点会归还给它。
- 页签组件接收 `{ item, payload? }`。主工作面用 `useWorkbenchContext().openTab(tabId, payload)` 打开页签时可以随带一份上下文（例如从"关联任务"的某一张卡片进入时的那一张任务），页签按需声明 `payload`。上下文属于打开时的那个工作项：换了工作项或关闭页签后为空。
- 阶段筛选是骨架自带的控件，场景没有声明任何筛选时也始终可用。
- 队列默认视图不含 `done`。
- 骨架里不出现任何项目判断，也不内置任何取数接口。
- `conversation.agentMode` 不在项目的模式表里时浮窗不出现：发到别的模式上，回话的就不是场景声明的那个智能体。
- 场景给工作台开对话浮窗时，要保证该模式的智能体能按工作项的业务编号取到结论与过程（项目侧提供工具、在模式提示词里写明路由）；骨架只负责把"当前工作项是哪一条"带到当轮上下文。

### 5.4 骨架状态与交互

- 状态每个工作台一份：`filters`、`stageFilter`、`items`、`currentId`、`activeTabId`、`tabPayload`、`layout`。由 `WorkbenchFrame` 创建并提供给各区域，区域不另存。
- 排序：`review` → `blocked` → `working` → `queued` → `done`，组内按 `occurredAt` 倒序，时间无法解析的排在同阶段最后。
- 键盘：队列获得焦点后，上 / 下方向键移动选中，Home / End 跳到两端；决策提交后焦点回到队列。
- 处置后的去向：从刚处置的那一条的位置往后找下一条仍等人的项，走到队尾再从队首接着找，但不回到刚处置的那一条。去向在刷新前算好，所以刚处置的项退出默认视图后不会错位。
- 翻页：队列到页尾且还有下一页时，下一条自动翻页；页首的上一条自动翻回。重新取数后当前页已不存在时回到末页。
- 取数失败时保留上一次的列表并在顶栏下显式报错，不清空；先发后到的取数结果被丢弃。
- 布局记忆：队列宽度（默认 360）与折叠状态、附属材料宽度（默认 420）、对话浮球位置（默认距右 24、距下 180，在助手浮球上方），按工作台 id 存 `localStorage`（`workbench.layout.v1.<id>`）。附属材料默认收起，从工作项标题栏的页签按钮打开。当前工作项不持久化，刷新回到队列首位；深链接见第九节。
- 对话浮窗：
  - 会话取用与助手浮窗同一口径：先用该智能体模式的当前会话，没有会话时用该模式的草稿状态，首次打开时从本地存储恢复。不切换全局当前模式，页面上正在用的模式不受影响。
  - 对话跨工作项延续。切换工作项时浮窗不关、对话不断，变的只是"当前工作项"。
  - 每条消息随带一块工作项事实（请求体 `work_item`：工作台 id 与名称、工作项类型、业务编号、审核编号、标题、阶段、处置结论，各有长度上限，空字段不带）。后端把它渲染进本轮第一条用户消息（`<work_item>`，按不可信事实处理并转义尖括号），不写入历史。所以换项后不会留下上一个工作项的信息，也不会越聊越占上下文。
  - 浮窗只显示用户提问与助手回答，过程消息不展开；运行中给一行进度和停止按钮。消息渲染与只读页签共用 `ConversationMessageList`。
  - "新建对话"清掉该模式的当前对话；"展开到对话区"跳到该会话的完整页面。

### 5.5 接入

- 应用壳新增一档工作区 `workbench`，与 `platform`、`task-center` 并列。`MainLayout` 按 `workbenchId` 从注册表取定义并渲染 `WorkbenchFrame`，以定义 id 作 key，切换工作台时外壳整体重建。
- 侧栏列出注册表里的工作台，点击时发出 `{ type: 'workbench', workbenchId }`。没有注册场景包的项目不出现这一组入口，界面与接入前一致。
- 工作台顶栏可以切换到其他已注册的工作台，经 `switch-workbench` 事件回到视图层。
- 场景包在 `frontend/src/workbenchEntries.js` 里注册，应用挂载前同步完成；侧栏只读取启动时的注册表。
- 与对话右侧页签容器（`RightPanelContainer`）互不依赖：后者绑定会话，骨架的页签绑定工作项。两者的统一留到 P3。

### 5.6 测试与验收

- 纯逻辑与注册表、状态模块用 `node --test` 覆盖，入口 `npm run test:workbench`：归一化与校验、阶段排序、上一条 / 下一条、处置后的去向、页签、翻页、先发后到的结果丢弃、布局读写（含浮球位置）、定义校验、工作项事实与会话状态取用、浮窗的接入方式。浮球的夹取与拖动换算在 `test:agent-platform` 里覆盖。另有守门测试：骨架目录里不得出现项目标识，侧栏入口只来自注册表。
- 骨架在 main 上没有真实场景，界面验收用一个不入库的演示场景包做过一遍，见第十二节。真实场景包的验收用例随场景包落在项目分支（`frontend/e2e/jiangsu-workbench.spec.mjs`）。

## 六、统一阶段

阶段不落库，从已存事实推导，与 DSH 及原型的做法一致。

现状是两处零散实现，且只覆盖智能事件：后端 SQL CASE（`services/jiangsu_smart_event_db.py:230-239`，注释写明 `smart_events.event_status` 列可能滞后）和前端 `jiangsuReviewStatus`（`management/jiangsuJudgmentPresentation.js:19-24`）。

现有取值：

- `task_reviews.status`：`pending_review` / `in_disposal`（已下线，仅兼容）/ `archived` / `rejected`。
- 智能事件有效状态：已归档 > 待反馈 > 待复核 > `smart_events.event_status`（待研判等）。
- 工单审核包状态：AI 提交后为 待归档 / 待补证 / 已退回；人工操作后为 已归档 / 已退回（`services/jiangsu_work_order_review.py` 的 `_DECISION_STATUS`、`_HUMAN_ACTION_STATUS`）。

提议的阶段词表（五态）：

| 阶段 | 含义 | 现有取值如何归入 |
| --- | --- | --- |
| `queued` | 已具备处理条件，AI 未开始 | 事件的待研判；工单的待审核且无 AI 研判 |
| `working` | AI 处理中，含退回后的增量研判与重试 | 事件研判中、任务卡非终态 |
| `review` | 等人处理（队列置顶） | review `pending_review`；事件的 待复核 / 待归档（P3）/ 待反馈；工单的 待归档 / 待补证 |
| `blocked` | 卡住，需要人介入才能继续 | 重试耗尽（`retry_exhausted`）、证据包缺失、执行失败 |
| `done` | 本轮已结束 | review `archived`；工单 `rejected`（退回运维重新填报）；事件 已归档 |

三点说明：

- 与单入口方案 D1 的六态对照：`person/answer`（执行中 agent 向人提问）在这两个场景里目前没有事实来源，暂不引入；`done` 是新增的，因为业务对象有终态。
- 事件被人工退回后会自动增量研判（`services/jiangsu_task_review_hooks.py:77`），这段期间应归 `working`。现有两处实现把 `rejected` 一律显示为"待复核"，P2 收敛时需把"重跑中"与"待复核"分开。
- "已结束"不等于成功。`done` 只表示业务上已确认结束（归档或退回）；执行失败归 `blocked`，在队列上不能与 `done` 混同。

场景通过契约里的 `stageOf` 把自己的事实映射到这五个值；场景的细粒度业务状态（如待复核、待归档）作为列或标记显示，不进入排序。

## 七、现有页面与组件落位

本节与第八节的场景包落点在 `project/jiangsu-ops` 分支。

| 现有 | 位置 | 去向 |
| --- | --- | --- |
| 任务调度中心 | `coordinator/TaskSchedulerCenter.vue` | 它的筛选与行操作是首批场景包队列的参照；整页入口在 P0b 验收后决定去留 |
| 工单审核工作台（列表 + 证据详情） | `management/JiangsuWorkOrderReviewCenterPanel.vue` | 详情视图作为工单场景包的主工作面（经 `workspaceCommand` 定位到工单），去掉"仅作证据查看"；列表并入队列 |
| 智能事件中心（列表 + 配置 + 详情工作台） | `management/JiangsuSmartEventCenterPanel.vue` | 详情视图作为事件场景包的主工作面（经 `initialEventId` 定位）；配置页保留为独立入口；列表并入队列 |
| 人工处理表单（确认归档 / 退回） | `reviews/TaskReviewPanel.vue` | P0b：复用紧凑卡片，决策栏里只保留人工处理表单（其余分区与主工作面重复，用样式隐去）；P1：把人工处理表单拆成独立的决策栏组件，`TaskReviewPanel` 改为复用它。现有三处使用不变 |
| "进入对话区" | `views/ReactAnalysisView.vue:759` | P1-2 已完成：右区"对话记录"页签只读展示这次执行的会话。P1-3 已完成：追问改走工作台的对话浮窗；要去完整页面时用浮窗头部的"展开到对话区"，原入口保留 |
| 关联任务 → 任务执行工作区 | `management/TaskExecutionWorkspace.vue` | P1-1 已完成：右区"任务执行详情"页签按当前工作项取数，不复用宽表格；`TaskExecutionWorkspace` 本身不动 |
| 对话右侧页签里的两份详情 | `reactAnalysis/RightPanelContainer.vue:265-283` | 保持不变；与工作台共用同一详情组件 |

后端在 P0、P1 不新增审核逻辑：决策仍走 `task_reviews` 决策流与项目钩子（证据包同步、平台工单流转、会话反馈、退回重跑）。P2 需要新增一个按阶段筛选分页的队列查询接口。

## 八、分期实施

| 期 | 内容 | 落点 | 验收 |
| --- | --- | --- | --- |
| P0a 骨架（已实施） | 5.2 的文件与测试；注册入口；应用壳的工作区与侧栏接入点 | main：`frontend/src/components/workbench/`、`workbenchEntries.js`、`reactAnalysis/MainLayout.vue`、`AssistantSidebar.vue`、`views/ReactAnalysisView.vue`、`main.js` | 单元测试与构建通过；未注册场景时界面无变化 |
| P0b 首批场景包（已实施） | 故障工单审核、智能事件两个场景包：队列映射、嵌入现有详情视图、决策栏、上一条 / 下一条 | `project/jiangsu-ops`：`management/jiangsuFaultWorkOrderReviewWorkbench.js`、`jiangsuSmartEventWorkbench.js`，并在 `workbenchEntries.js` 注册 | 选一条 → 看证据 → 决策 → 自动进入下一条，全程不离开工作台；现有三个入口行为不变，可整体回退 |
| P1 右区页签与决策栏（进行中：任务执行详情、对话记录、对话浮窗已完成） | 事件对比、操作历史；拆出独立决策栏组件 | 复用详情组件内的对比、历史视图 | 从队列进页签再返回，当前工作项不变 |
| P1-3 对话浮窗（已实施） | 工作台自己的浮球与浮窗：与场景声明的智能体对话，跨工作项延续；骨架是通用能力，场景包声明一行即接入。首批只接智能事件研判 | main：`components/floating/`、`components/workbench/` 的对话浮窗三件、`work_item` 全链路；`project/jiangsu-ops`：取数工具、提示词路由、场景包声明 | 边看事件边追问研判过程与原因；切换事件后对话不断，智能体知道"当前事件"换成了哪一条；助手浮窗行为不变 |
| P2 队列补全与统一阶段 | 队列纳入研判中 / 未研判的事件与无 AI 研判的工单；阶段推导收敛为一处；按阶段在服务端筛选分页；队列行增加"来源"列 | 后端新增队列查询接口；替代 SQL CASE 与 `jiangsuReviewStatus` 两处实现 | 推导测试：各种事实组合 → 阶段断言，重启后一致；队列默认视图为待我处理 |
| P3 页签注册表（按需） | 骨架页签与对话右侧页签统一为注册式；三套 `ui_command` 处理器收敛为资源地址 + 页签类型注册；`RightPanelContainer.vue:461-471` 的项目判断去除 | 共享层先提交 main，项目分支保留场景包 | 第二个项目接入一个新场景时不改骨架代码 |

P0b 的两个场景包怎么落：

| 场景包 | 队列取数 | 阶段映射（P0b） | 主工作面 | 决策栏 |
| --- | --- | --- | --- | --- |
| 故障工单审核 | `listTaskReviews()` 过滤 工单审核，沿用任务调度中心的筛选口径 | `pending_review` → `review`；`archived`、`rejected` → `done` | `JiangsuWorkOrderReviewCenterPanel`，`workspaceCommand` 定位，`show-list-actions=false` | `TaskReviewPanel` 紧凑卡片，只保留人工处理表单 |
| 智能事件 | 同上，过滤 智能事件 | 现有 `jiangsuReviewStatus` 的 待复核 / 待归档 / 待反馈 → `review`；已归档 → `done` | `JiangsuSmartEventCenterPanel`，`initialEventId` 停在详情视图，`workspaceCommand` 定位，`show-list-actions=false` | 同上；派单、反馈、增量研判仍在主工作面内 |

P0b 的队列沿用现有取数方式（一次拉 1000 条、前端过滤，`coordinator/TaskSchedulerCenter.vue:182`），规模问题留给 P2。

P3 另有两个候选，是否做取决于第九节的待定结论：

- **证据定位**：AI 结论里的证据引用带定位信息（分区键 + 时间窗），点击直接滚到对应证据。工单详情的"事件脉络"节点已有同类跳转。
- **点选标注**：在证据分区上点选后写意见，意见自动带上分区与时间点，随退回一起提交。做法来自 dsh-worktable 的 point-to-annotate（点击位置连同元素信息打包进输入框，不自动发送）。

指标（P0b 开工前采基线）：单均页面切换次数（现在至少 3 次：任务调度中心 → 详情 → 返回 → 快速审核）、单均处理时长、待办滞留时长。

## 九、决策与待定

已定：

- **一个骨架，每个场景一个工作台。** 所有工作台共用骨架，不为每个场景重复开发框架（2026-12-05）。
- **第一步做骨架。** 骨架先于场景包定义并落地在 main，场景包在项目分支接入（2026-12-05）。
- **追问走工作台自己的对话浮窗。** 复用助手浮窗的浮球与浮窗机制，是工作台的一路对话，不是接着某一条的执行会话续聊：对话跨工作项延续，只随消息注入有限的当前工作项事实，结论、过程与证据由智能体按需用工具取（2026-12-05，P1-3）。

待定：

1. **入口位置。** 骨架已让侧栏自动列出已注册的工作台；是否替换任务调度中心入口，P0b 验收后定。
2. **队列范围。** `task_reviews` 现有四类结果：工单审核、智能事件、故障诊断、数据审核（`scheduled_tasks/jiangsu_default_tasks.py`）。骨架就位后，后两类接入只是新增场景包，做不做是业务判断。
3. ~~**对话记录的只读渲染。**~~ 已定（P1-2）：抽出共享的 `ConversationMessageList`，共享对话面板与工作台页签共用同一份消息渲染。
4. **权限。** 两类操作的可见范围沿用既有鉴权，骨架不新增权限模型。
5. **批量处置。** Defender 的 Action center 允许多选同类动作一次批准。智能事件的"待归档"（P3 等级）是否适合批量确认，需要业务判断；若要做，是骨架队列的能力。
6. **第三种人工处置。** `task_reviews` 的人工动作已收敛为确认归档、退回两个。是否需要"标注 / 暂缓"这类不改变流转的处置。
7. **深链接。** 是否支持用地址直接打开某个工作台的某一条，P1 之后评估。

## 十、分支归属

- 骨架属共享层，归 `main`：`frontend/src/components/workbench/` 下全部文件、`frontend/src/components/floating/`（浮球与浮窗外壳）、`frontend/src/workbenchEntries.js`，以及 `MainLayout.vue`、`AssistantSidebar.vue`、`ReactAnalysisView.vue`、`main.js`、`package.json` 的接入点。工作项事实的全链路（请求体 `work_item`、`AgentAnalyzeRequest.work_item`、`<work_item>` 当前轮渲染）同属共享层。
- 让智能体按业务编号取到结论与过程的工具、模式提示词里的路由说明，是项目资产，落在项目分支带项目名的路径下。
- P0b–P2 是江苏单项目需求，落在 `project/jiangsu-ops`：场景包与 `Jiangsu*CenterPanel.vue` 同目录，按现有做法以文件名前缀标识项目；`workbenchEntries.js` 是混合文件，main 保持为空，项目分支合并后只叠加自己的 import。
- 现有共享路径里的项目组件（`coordinator/TaskSchedulerCenter.vue`、`reactAnalysis/RightPanelContainer.vue` 的项目页签）本方案不扩大其耦合，P3 时一并归位。
- 本文属 `backend/docs`，归 main。

## 十一、明确不做

- 不改 AI 研判与审核的提示词、技能、证据包格式；工作台只重组呈现与操作路径。
- 不把决策做成 DSH 式的工具级审批（允许一次 / 拒绝 / 始终允许）：现有业务审核（版本校验、退回必填意见、剔除区间核验、平台工单同步）更完整，保持不变。
- 不引入 DSH 的 Cordis 与 slot 运行时；骨架是普通 Vue 组件加纯逻辑模块。
- 不提高 AI 的自治等级。现状是 AI 只给建议，人工决策后由确定性同步执行平台动作，与 Rootly 的 "Probabilistic AI investigates and recommends. Deterministic automation executes a pre-approved action." 一致，保持不变。

## 十二、实施记录

### P0a 骨架（2026-12-05，main，`dcda5772`）

新增 `frontend/src/components/workbench/` 下八个文件（五个实现、四个测试）和 `frontend/src/workbenchEntries.js`；接入点改了 `reactAnalysis/MainLayout.vue`、`AssistantSidebar.vue`、`views/ReactAnalysisView.vue`、`main.js`，`package.json` 增 `test:workbench`。

验证：

- `npm run test:workbench` 32 项通过；原有的 `test:project-config` 13 项不受影响。
- `npm run build:standalone` 通过；构建后检查符合规范（统一资源接口在产物里，两个旧接口都不在）。
- 用一个不入库的演示场景包在 Chrome 里走了一遍：初始排序与选中、方向键、页签开关、处置后进入下一条并归还焦点、阶段筛选与场景筛选、收起队列、切换工作台。全程控制台无报错无警告。

冒烟暴露并已修的两处：

- 场景没有声明任何筛选时，骨架自带的阶段筛选被一起隐藏，只有已结束项的工作台无从切到"已结束"。已改为始终可用，并加守门测试。
- 固定宽度的列把标题列挤没。改为固定列在空间不够时按比例收缩、自适应列至少保留 96px；默认队列宽度从 320 调到 360，默认列改为 标题 / 阶段 / 时间。

实现中定下来、文档已同步的契约细节：`order` 字段；`fetch` 可返回 `counts`，`total` 可省略；筛选类型与列的字段；替换队列组件用 `useWorkbenchContext()` 取状态。

未做：真实场景包（P0b）；骨架页签与对话右侧页签的统一（P3）。

### P0b 首批场景包（2026-12-05，`project/jiangsu-ops`）

新增 `frontend/src/components/management/` 下：

| 文件 | 职责 |
| --- | --- |
| `jiangsuReviewWorkbenchQueue.js` | 两个场景共用的队列逻辑，不依赖 Vue 与接口模块：审核结果行到工作项的映射、阶段推导、筛选口径、取数与分页 |
| `jiangsuFaultWorkOrderReviewWorkbench.js`、`jiangsuSmartEventWorkbench.js` | 两个场景包，被引入时注册 |
| `JiangsuWorkbenchFaultWorkOrderSurface.vue`、`JiangsuWorkbenchSmartEventSurface.vue` | 主工作面：把工作项翻译成现有详情面板的定位命令 |
| `JiangsuWorkbenchReviewDecision.vue` | 决策栏 |
| `jiangsuWorkbenchSurface.js` | 两个主工作面包装组件共用的"处置后留在原项时重新取数" |

`frontend/src/workbenchEntries.js` 加两行 import。两个详情面板各加一个工作台宿主态（`inject(WORKBENCH_CONTEXT, null)`），只在工作台内生效。

实现中定下来的几处：

- **队列取数**沿用任务调度中心的方式（一次 1000 条、前端过滤），但排序在切片之前做，翻页时各页接的是同一个全局顺序；各阶段数量按场景筛选后的全量统计，所以无论当前看哪个阶段，顶栏的"待我处理"都准确。
- **默认不带完成日期条件。** 任务调度中心默认近三日，是因为它的列表混着已归档记录；工作台默认视图本来就不含已结束，待办再按日期截断会把滞留的项藏起来。
- 列表接口不返回 `sections`，"待归档（P3）"在队列行上区分不出来，与任务调度中心一致；事件状态筛选只列 待复核 / 待反馈 / 已归档。
- **决策栏没有照搬整张紧凑卡片。** 卡片里的标题、AI 结论、依据、附件在主工作面都有，整张放进底部栏每次都要滚动才够得到按钮。现在只保留人工处理表单，其余分区用样式隐去；类名属于 `TaskReviewPanel` 的内部结构，P1 拆出独立决策栏组件时移除这段样式。
- **两个详情面板在工作台内的变化**：工单面板不显示自带标题栏，"到任务调度中心去操作"的指引改为指向底部决策栏；智能事件面板不显示自带标题栏和"审核与归档"弹窗入口。派单、反馈、增量研判仍在详情内进行。（"关联任务"在 P0b 时因无去处暂时隐藏，P1-1 接入右区页签后恢复。）
- 处置后进入下一条时骨架按工作项重建主工作面；处置后仍留在原项时（例如正在看"全部"阶段，或智能事件退回后仍是待复核），由场景包重建详情，让它按最新状态重新取数。
- 骨架顺带修了一处：停在末页时处置完这一页的项，重新取数后页码越界，队列停在空页上且刷新回不去。现在回到末页重新取。

验证：

- `npm run test:event-tasks` 里新增 12 项：阶段推导、取数排序与分页、筛选口径、文案与任务调度中心及审核卡片一致（比对源码防漂移）、队列定义通过骨架校验、接入与宿主态的源码断言。
- `frontend/e2e/jiangsu-workbench.spec.mjs`（Playwright + Chrome，接口按后端契约模拟）4 项通过：工单流程（退回必填意见、涉及剔除先核验、自动进入下一条、焦点回到队列、切到已结束）、智能事件流程（退回后留在原项并重新取数）、两个面板在工作台之外保持原有呈现。并做了反向验证：去掉防重复取数的保护后，前两项以"详情被取了两次"失败。
- 用模拟登录态启动完整应用走了一遍：侧栏出现两个入口，顶栏可互切，1366×768 下决策栏不需要滚动。
- `PROJECT=jiangsu-ops npm run build:standalone` 通过，构建后检查符合规范。

遗留：

- 主工作面内的派单、反馈、增量研判之后队列不会自动刷新，要点顶栏的"刷新"。
- 江苏分支 `.gitignore` 的 `*.png` 吞掉了 `DeviceControlStatePanel.vue` 引用的 9 个图标，干净检出无法启动开发服务也无法构建；本次验证用的是临时占位图，验证后已删除。
- 分支上原有的 3 项失败测试与本次无关（管理目录 2 项、画板渲染器守门 1 项）；4 个江苏面板的旧端到端用例引用的是改名前的组件路径，早已失效。

### P1-1 右区"任务执行详情"页签（2026-12-05，`project/jiangsu-ops`）

骨架侧（main `591e0dde`）：`openTab(tabId, payload)` 可以随带一份上下文，页签组件按需声明 `payload`；上下文属于打开时的那个工作项，换了工作项、页签对新项不可用或关闭页签后为空。

场景侧：

| 文件 | 职责 |
| --- | --- |
| `jiangsuWorkbenchTaskRounds.js` | 把当前工作项对应的执行记录整理成"轮次"：以执行时间为中心取日期段按 ID 认领记录；智能事件按任务卡片列出全部研判轮次并标出产出本次审核的那一轮；工单审核只有一次来源执行 |
| `JiangsuWorkbenchTaskTab.vue` | 页签：轮次卡片（状态、时间、自动尝试与重试上限、结论摘要）、查看报告（新标签页）、广播内容、下载列表 |
| 两个场景包 | 注册 `tabs: [{ id: 'tasks', label: '任务执行详情' }]` |
| `JiangsuWorkbenchSmartEventSurface.vue` | 智能事件的"关联任务"卡片改为 `openTab('tasks', 卡片)`，不再跳到整页任务工作区 |

几处定下来的做法：

- **没有照搬 `TaskExecutionWorkspace`**。它是按调度任务列全部执行记录的 8 列宽表格（默认只看近三日），放进 420px 的侧栏既挤，又会混入其他站点、其他事件的记录。页签按当前工作项取数，用窄栏里的轮次列表呈现；报告在新标签页里打开，下载与广播图片带上预览票据（`<a>`/`<img>` 带不上登录头）。
- **执行记录接口没有"按执行 ID 取单条"**，只能按任务和日期段查。页签以审核的完成时间为中心取日期段（向前两天、向后一天，覆盖排队与执行早于提交审核的情况），再按执行 ID 认领；段内多于一页时翻页找，找不到与查询失败在页面上分开说。
- 智能事件面板里"关联任务"重新列出（P0b 时因无去处而隐藏），点击后的去向是右区页签。

验证：`test:event-tasks` 新增 5 项（日期段、翻页认领、轮次整理、查不到与查询失败分开、页签注册与卡片接入），累计 107 项；端到端 4 项通过（工单：页签里的来源执行、报告链接、按任务与日期段取数的参数、关闭后回到同一条；智能事件：点卡片在页签里定位到那一轮、不带上下文时列出全部轮次并标出来源、页签开着时再从另一张卡片进入会重新定位）；`PROJECT=jiangsu-ops npm run build:standalone` 通过，构建后检查符合规范；完整应用截图核对过 420px 侧栏下的轮次卡片。

遗留：页签里的轮次卡片只有一句摘要；完整的执行轨迹（消息级）仍在对话区，留给 P1-2 的"对话记录"页签。

### P1-2 右区"对话记录"只读页签（2026-12-05，`project/jiangsu-ops`）

共享层（main `8a568a32`）：从 `SharedConversationsPanel` 抽出 `components/ConversationMessageList.vue`——消息呈现（头像、Markdown、内联图表、鉴权图片、附件下载、图片灯箱）集中一处，面板与新页签共用同一份实现，避免两套渲染漂移。面板只保留自己的消息整理逻辑与模板。

场景侧：

| 文件 | 职责 |
| --- | --- |
| `jiangsuWorkbenchConversation.js` | 按工作项解析执行会话（列表接口不带会话，只有审核详情按权限给出 `conversation_session_id`）；按 sequence 倒序分页往前翻、按序拼成一段；只留用户提问与助手回答，过程消息不展开；内联图表被正文引用时不再重复列图 |
| `JiangsuWorkbenchConversationTab.vue` | 页签：只读呈现，无输入框；复用 `ConversationMessageList` |
| 两个场景包 | `tabs` 增加 `{ id: 'conversation', label: '对话记录' }` |

几处定下来的做法：

- **不做成"进入对话区"的替身**：页签只读，不给输入框，也不恢复会话到对话区。要在对话里继续追问，仍走原来的"进入对话区"入口。
- **页签自己解析会话**：队列行不带 `conversation_session_id`，若在为每行取详情会拖慢队列；改为进入页签时按 `reviewId` 取一次审核详情。
- **回溯有上限**：最多往前翻 5 页（每页 100 条），超出时在页签顶部注明"只显示最近的对话记录"，避免长会话把侧栏拖慢。

验证：`test:event-tasks` 新增 7 项（消息筛选、图片与附件分离与内联图表去重、倒序分页拼接、页数上限截断、会话解析、资源索引、页签注册与只读断言），累计 114 项；`inline-charts.spec.mjs` 3 项通过（抽取前后共享对话面板的渲染未回退）；`jiangsu-workbench.spec.mjs` 4 项通过（工单流程新增页签：只读、过程消息不展开、会话与资源按审核解析、关闭后仍在同一条）；`PROJECT=jiangsu-ops npm run build:standalone` 通过，构建后检查符合规范；完整应用截图核对过 420px 侧栏下的对话页签。

## 参考来源

检索日期 2026-12-05。引文取自各页面原文；插件 README 会更新，以仓库当时内容为准。

- DSH 插件市场检索"workbench"：[dsh.deepseek404.com](https://dsh.deepseek404.com/index.php?q=workbench)
- [Aisland-SJL/dsh-worktable](https://github.com/Aisland-SJL/dsh-worktable)
- [hancao97/hanai-investment-dsh](https://github.com/hancao97/hanai-investment-dsh)
- [loadingvx/deepseek-harness-workbench-plugin](https://github.com/loadingvx/deepseek-harness-workbench-plugin)
- [ityyq777/dsh-workbench](https://github.com/ityyq777/dsh-workbench)
- [Salesforce Split View 指南](https://www.salesforceben.com/your-complete-guide-to-salesforce-split-view)；[Lightning Console 开发文档](https://developer.salesforce.com/docs/service/api-console/guide/sforce-api-js-lex-intro.html)
- [SAP Fiori Flexible Column Layout](https://www.sap.com/design-system/fiori-design-web/v1-145/page-types/page-layouts/flexible-column-layout)；[SAP My Inbox](https://help.sap.com/docs/workflow-capability/workflow-cloud-foundry/working-with-tasks-in-my-inbox)
- [Microsoft Sentinel：深入调查事件](https://learn.microsoft.com/en-us/azure/sentinel/investigate-incidents)
- [Microsoft Defender XDR：Action center](https://learn.microsoft.com/en-us/defender-xdr/m365d-action-center)
- [Vibe Kanban：Reviewing Code Changes](https://vibekanban.com/docs/core-features/reviewing-code-changes)
- [Rootly：AI SRE Concepts](https://rootly.com/ai-sre-guide/concepts)
- [百度云：多模态内容智能审核的技术原理与工程实践](https://cloud.baidu.com/article/11111934)

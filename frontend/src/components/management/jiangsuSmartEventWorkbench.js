// 智能事件研判工作台：与故障工单审核工作台同一套交互——进入先显示全宽队列页，点「详情」进详情页。
// 派单 / 归档 / 详情在队列操作列（事件反馈没有人工入口，由平台工单完结自动回流）；详情页是只读的事件档案与「事件脉络」时序图，
// 不再有决策栏（处置都在队列里完成）。
// 被引入时完成注册，见 src/workbenchEntries.js。
import { registerWorkbench } from '@/components/workbench/workbenchRegistry.js'
import { listJiangsuSmartEventWorkbench } from '@/services/jiangsuSmartEventsApi.js'
import JiangsuWorkbenchSmartEventSurface from './JiangsuWorkbenchSmartEventSurface.vue'
import { createSmartEventReviewQueue } from './jiangsuReviewWorkbenchQueue.js'

registerWorkbench({
  id: 'jiangsu-smart-event-review',
  title: '智能事件研判',
  order: 2,
  // 紧凑外壳：骨架不渲染标题行与工作项工具行，首屏整段留给事件时间线
  chrome: 'compact',
  // 审核工作台仅管理员可见（侧栏按 isAdminUser 过滤 adminOnly 入口）
  adminOnly: true,
  queue: {
    ...createSmartEventReviewQueue(listJiangsuSmartEventWorkbench),
    // 队列优先：先显示全宽队列页；详情页的队列收进顶部图标下拉。队列每 15 秒自动刷新。
    first: true,
    refreshInterval: 15_000
  },
  work: {
    component: JiangsuWorkbenchSmartEventSurface
  },
  // 附属材料页签（任务执行详情 / 对话记录）已下线：轮次、报告与会话回放统一去任务调度中心。
  // 工作台自己的对话浮窗保留：边看事件边追问研判结论与过程，对话跨事件延续。
  // 细节由指定智能体按 event_id 用 jiangsu_fetch_event_judgment 自取，这里只声明用哪个模式。
  // 工作台只用自己的事件研判协作模式：不绑定后台正式研判任务，也不与工单工作台
  // 共用模式。模式会话按事件工作台独立保存，换事件时延续对话。
  conversation: { agentMode: 'jiangsu_smart_event_chat', title: '研判智能体' }
})

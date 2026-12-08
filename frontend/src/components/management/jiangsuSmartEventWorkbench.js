// 智能事件工作台（场景包）：队列取 task_reviews 里的智能事件研判结果，主工作面嵌入事件详情
// （派单、反馈、增量研判仍在详情内进行），决策栏复用审核卡片的人工处理表单。
// 被引入时完成注册，见 src/workbenchEntries.js。
import { registerWorkbench } from '@/components/workbench/workbenchRegistry.js'
import { listTaskReviews } from '@/services/taskReviewsApi.js'
import JiangsuWorkbenchSmartEventSurface from './JiangsuWorkbenchSmartEventSurface.vue'
import JiangsuWorkbenchReviewDecision from './JiangsuWorkbenchReviewDecision.vue'
import { createSmartEventReviewQueue } from './jiangsuReviewWorkbenchQueue.js'

registerWorkbench({
  id: 'jiangsu-smart-event-review',
  title: '智能事件研判',
  order: 2,
  // 紧凑外壳：骨架不渲染标题行与工作项工具行，首屏整段留给事件时间线（换条在左侧队列）
  chrome: 'compact',
  // 审核工作台仅管理员可见（侧栏按 isAdminUser 过滤 adminOnly 入口）
  adminOnly: true,
  queue: createSmartEventReviewQueue(listTaskReviews),
  work: {
    component: JiangsuWorkbenchSmartEventSurface,
    decision: { component: JiangsuWorkbenchReviewDecision, when: item => item.stage === 'review' }
  },
  // 附属材料页签（任务执行详情 / 对话记录）已下线：轮次、报告与会话回放统一去任务调度中心。
  // 工作台自己的对话浮窗保留：边看事件边追问研判结论与过程，对话跨事件延续。
  // 细节由指定智能体按 event_id 用 jiangsu_fetch_event_judgment 自取，这里只声明用哪个模式。
  conversation: { agentMode: 'station_fault_diagnosis', title: '研判智能体' }
})

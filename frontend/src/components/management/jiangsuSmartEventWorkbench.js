// 智能事件工作台（场景包）：队列取 task_reviews 里的智能事件研判结果，主工作面嵌入事件详情
// （派单、反馈、增量研判仍在详情内进行），决策栏复用审核卡片的人工处理表单；
// 右区页签放各轮研判的执行详情。被引入时完成注册，见 src/workbenchEntries.js。
import { registerWorkbench } from '@/components/workbench/workbenchRegistry.js'
import { listTaskReviews } from '@/services/taskReviewsApi.js'
import JiangsuWorkbenchSmartEventSurface from './JiangsuWorkbenchSmartEventSurface.vue'
import JiangsuWorkbenchReviewDecision from './JiangsuWorkbenchReviewDecision.vue'
import JiangsuWorkbenchTaskTab from './JiangsuWorkbenchTaskTab.vue'
import JiangsuWorkbenchConversationTab from './JiangsuWorkbenchConversationTab.vue'
import { createSmartEventReviewQueue } from './jiangsuReviewWorkbenchQueue.js'

registerWorkbench({
  id: 'jiangsu-smart-event-review',
  title: '智能事件研判',
  order: 2,
  // 紧凑外壳：骨架不渲染标题行与工作项工具行，首屏整段留给事件时间线（换条在左侧队列）
  chrome: 'compact',
  queue: createSmartEventReviewQueue(listTaskReviews),
  work: {
    component: JiangsuWorkbenchSmartEventSurface,
    decision: { component: JiangsuWorkbenchReviewDecision, when: item => item.stage === 'review' }
  },
  tabs: [
    // 主工作面的"关联任务"卡片用 openTab('tasks', 卡片) 打开，随带的卡片决定定位到哪一轮
    { id: 'tasks', label: '任务执行详情', component: JiangsuWorkbenchTaskTab },
    { id: 'conversation', label: '对话记录', component: JiangsuWorkbenchConversationTab }
  ],
  // 工作台自己的对话浮窗：边看事件边追问研判结论与过程，对话跨事件延续。
  // 细节由指定智能体按 event_id 用 jiangsu_fetch_event_judgment 自取，这里只声明用哪个模式。
  conversation: { agentMode: 'station_fault_diagnosis', title: '研判智能体' }
})

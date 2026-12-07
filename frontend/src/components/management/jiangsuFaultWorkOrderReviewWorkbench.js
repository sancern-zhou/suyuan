// 故障工单审核工作台（场景包）：队列取 task_reviews 里的工单审核结果，主工作面嵌入证据包详情，
// 决策栏复用审核卡片的人工处理表单。被引入时完成注册，见 src/workbenchEntries.js。
import { registerWorkbench } from '@/components/workbench/workbenchRegistry.js'
import { listTaskReviews } from '@/services/taskReviewsApi.js'
import JiangsuWorkbenchFaultWorkOrderSurface from './JiangsuWorkbenchFaultWorkOrderSurface.vue'
import JiangsuWorkbenchReviewDecision from './JiangsuWorkbenchReviewDecision.vue'
import JiangsuWorkbenchTaskTab from './JiangsuWorkbenchTaskTab.vue'
import JiangsuWorkbenchConversationTab from './JiangsuWorkbenchConversationTab.vue'
import { createWorkOrderReviewQueue } from './jiangsuReviewWorkbenchQueue.js'

registerWorkbench({
  id: 'jiangsu-fault-work-order-review',
  title: '故障工单审核',
  order: 1,
  // 紧凑外壳：骨架不渲染标题行与工作项工具行，首屏整段留给证据时间线（换条在左侧队列）
  chrome: 'compact',
  queue: createWorkOrderReviewQueue(listTaskReviews),
  work: {
    component: JiangsuWorkbenchFaultWorkOrderSurface,
    decision: { component: JiangsuWorkbenchReviewDecision, when: item => item.stage === 'review' }
  },
  tabs: [
    // 产出本次审核的那一次 AI 研判执行
    { id: 'tasks', label: '任务执行详情', component: JiangsuWorkbenchTaskTab },
    // 那次执行的会话记录（只读）
    { id: 'conversation', label: '对话记录', component: JiangsuWorkbenchConversationTab }
  ]
})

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
  queue: createSmartEventReviewQueue(listTaskReviews),
  work: {
    component: JiangsuWorkbenchSmartEventSurface,
    decision: { component: JiangsuWorkbenchReviewDecision, when: item => item.stage === 'review' }
  }
})

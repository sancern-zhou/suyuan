// 故障工单审核工作台（场景包）：队列取 task_reviews 里的工单审核结果，主工作面嵌入证据包详情，
// 决策栏复用审核卡片的人工处理表单。被引入时完成注册，见 src/workbenchEntries.js。
// 附属材料页签（任务执行详情 / 对话记录）已下线：轮次、报告与会话回放统一去任务调度中心。
import { registerWorkbench } from '@/components/workbench/workbenchRegistry.js'
import { listTaskReviews } from '@/services/taskReviewsApi.js'
import JiangsuWorkbenchFaultWorkOrderSurface from './JiangsuWorkbenchFaultWorkOrderSurface.vue'
import JiangsuWorkbenchReviewDecision from './JiangsuWorkbenchReviewDecision.vue'
import { createWorkOrderReviewQueue } from './jiangsuReviewWorkbenchQueue.js'

registerWorkbench({
  id: 'jiangsu-fault-work-order-review',
  title: '故障工单审核',
  order: 1,
  // 紧凑外壳：骨架不渲染标题行与工作项工具行，首屏整段留给证据时间线（换条在左侧队列）
  chrome: 'compact',
  // 审核工作台仅管理员可见（侧栏按 isAdminUser 过滤 adminOnly 入口）
  adminOnly: true,
  queue: createWorkOrderReviewQueue(listTaskReviews),
  work: {
    component: JiangsuWorkbenchFaultWorkOrderSurface,
    decision: { component: JiangsuWorkbenchReviewDecision, when: item => item.stage === 'review' }
  }
})

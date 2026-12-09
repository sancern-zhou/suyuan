// 故障工单审核工作台（场景包）：队列取 task_reviews 里的工单审核结果，主工作面嵌入证据包详情。
// 被引入时完成注册，见 src/workbenchEntries.js。
// 布局（2026-12-09 用户定）：队列不固定占左栏——悬停/点击浮层展开、选单后收起，左栏给原始工单；
// 审核决策区（数据影响与时间区间、审核意见、确认归档/退回）不在工作台显示，决策在任务调度中心做。
// 附属材料页签（任务执行详情 / 对话记录）已下线：轮次、报告与会话回放统一去任务调度中心。
import { registerWorkbench } from '@/components/workbench/workbenchRegistry.js'
import { listTaskReviews } from '@/services/taskReviewsApi.js'
import JiangsuWorkbenchFaultWorkOrderSurface from './JiangsuWorkbenchFaultWorkOrderSurface.vue'
import { createWorkOrderReviewQueue } from './jiangsuReviewWorkbenchQueue.js'

registerWorkbench({
  id: 'jiangsu-fault-work-order-review',
  title: '故障工单审核',
  order: 1,
  // 紧凑外壳：骨架不渲染标题行与工作项工具行，首屏整段留给证据时间线（换条在队列浮层）
  chrome: 'compact',
  // 审核工作台仅管理员可见（侧栏按 isAdminUser 过滤 adminOnly 入口）
  adminOnly: true,
  queue: { ...createWorkOrderReviewQueue(listTaskReviews), overlay: true },
  work: {
    component: JiangsuWorkbenchFaultWorkOrderSurface,
  }
})

// 故障工单审核工作台：每个工单一条，当前研判及反馈位于证据包详情。
import { registerWorkbench } from '@/components/workbench/workbenchRegistry.js'
import { listWorkOrderReviews } from '@/services/jiangsuWorkOrderReviewApi.js'
import { FAULT_WORK_ORDER_WORKBENCH_ID } from '@/services/jiangsuWorkOrderReviewWorkspace.js'
import JiangsuWorkbenchFaultWorkOrderSurface from './JiangsuWorkbenchFaultWorkOrderSurface.vue'
import { createWorkOrderReviewQueue } from './jiangsuReviewWorkbenchQueue.js'

registerWorkbench({
  id: FAULT_WORK_ORDER_WORKBENCH_ID,
  title: '故障工单审核',
  order: 1,
  // 紧凑外壳：骨架不渲染标题行与工作项工具行，首屏整段留给证据时间线（换条在队列浮层）
  chrome: 'compact',
  // 审核工作台仅管理员可见（侧栏按 isAdminUser 过滤 adminOnly 入口）
  adminOnly: true,
  queue: { ...createWorkOrderReviewQueue(listWorkOrderReviews), overlay: true, refreshInterval: 15_000 },
  work: {
    component: JiangsuWorkbenchFaultWorkOrderSurface,
  }
})

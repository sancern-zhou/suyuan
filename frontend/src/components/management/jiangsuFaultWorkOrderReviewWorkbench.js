// 故障工单审核工作台：进入先显示全宽队列页，点「详情」进详情页；详情页顶部用图标下拉切换工单。
// 通过/不通过/详情在队列操作列，证据包详情展示研判与反馈记录。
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
  // 队列优先：进入工作台先显示全宽队列页；详情页的队列收进顶部图标下拉。
  queue: {
    ...createWorkOrderReviewQueue(listWorkOrderReviews),
    first: true,
    refreshInterval: 15_000
  },
  // 工作台只用自己的工单审核协作模式：不绑定正式任务会话，也不与事件工作台共用模式。
  // 模式会话按工单工作台独立保存，换条时延续同一条对话。
  conversation: { agentMode: 'jiangsu_work_order_review_chat', title: '工单协作' },
  work: {
    component: JiangsuWorkbenchFaultWorkOrderSurface,
  }
})

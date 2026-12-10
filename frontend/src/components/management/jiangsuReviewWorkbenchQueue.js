// 不依赖 Vue 与接口模块（取数函数由场景包注入），可以直接用 node --test 覆盖。
import { jiangsuReviewStatus } from './jiangsuJudgmentPresentation.js'
import { workOrderReviewStatus } from '../../services/jiangsuWorkOrderReviewWorkspace.js'
import { countByStage, sortItems, stageMatches } from '../workbench/workbenchCore.js'

export const SMART_EVENT_CATEGORY = '智能事件'

// 文案与任务调度中心、审核卡片保持一致。那两处的同名常量在共享组件内部取不到，
// 由测试比对源码防止漂移。
export const REVIEW_DECISION_LABELS = {
  approve: '建议通过', reject: '建议退回', needs_evidence: '需要补证', needs_action: '需要处置'
}
export const IMPACT_DECISION_LABELS = {
  keep: '保留', partial_exclude: '部分剔除', exclude: '剔除', missing_no_delete: '缺失无需剔除',
  not_applicable: '不适用', needs_evidence: '需要补证'
}

const WORK_ORDER_STAGE_BY_STATE = {
  awaiting_judgment: 'queued', awaiting_review: 'review', passed: 'done',
  rerun_queued: 'queued', rerun_running: 'working', rerun_failed: 'blocked', legacy_rejected: 'done'
}
export const workOrderStageOf = order => WORK_ORDER_STAGE_BY_STATE[order?.review_state]

// 智能事件先取现有业务状态（待复核 / 待归档 / 待反馈 / 已归档），再归并到阶段。
export const smartEventStatusOf = review => jiangsuReviewStatus(review)
const SMART_EVENT_STAGE_BY_STATUS = { 待复核: 'review', 待归档: 'review', 待反馈: 'review', 已归档: 'done' }
export const smartEventStageOf = review => SMART_EVENT_STAGE_BY_STATUS[smartEventStatusOf(review)]

// 列表接口不返回 sections，待归档（P3）在列表行上区分不出来，与任务调度中心的列表一致。
export const SMART_EVENT_STATUS_OPTIONS = [...new Set(
  ['pending_review', 'in_disposal', 'archived', 'rejected'].map(status => smartEventStatusOf({ category: SMART_EVENT_CATEGORY, status }))
)]

const KEYWORD_FILTER = { key: 'keyword', label: '搜索', type: 'text', placeholder: '搜索站点、标题或编号' }
const DECISION_FILTER = { key: 'decision', label: '审核建议', type: 'select', options: REVIEW_DECISION_LABELS }
const DATE_FILTER = { key: 'dateRange', label: '完成日期', type: 'dateRange' }

export const WORK_ORDER_QUEUE_FILTERS = [
  KEYWORD_FILTER,
  DECISION_FILTER,
  { key: 'impact', label: '数据处置', type: 'select', options: IMPACT_DECISION_LABELS },
  { ...DATE_FILTER, label: '更新时间' }
]
export const SMART_EVENT_QUEUE_FILTERS = [
  KEYWORD_FILTER,
  DECISION_FILTER,
  { key: 'status', label: '事件状态', type: 'select', options: SMART_EVENT_STATUS_OPTIONS },
  DATE_FILTER
]

// 审核标题普遍较长，两列固定列只留刚好放下四字文案与阶段标记的宽度，其余都给标题。
const decisionLabel = item => REVIEW_DECISION_LABELS[item.decision] || item.decision || '—'
const reviewColumns = title => [
  { key: 'title', label: title },
  { key: 'decision', label: 'AI 建议', width: 64, format: decisionLabel },
  { key: 'stage', label: '阶段', width: 66 }
]

// 与任务调度中心一致：按浏览器本地时区取"完成时间"所在日期，再与起止日期比较。
const pad = value => String(value).padStart(2, '0')
export function localDay(value) {
  const date = value ? new Date(value) : null
  if (!date || Number.isNaN(date.getTime())) return ''
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
}

export function matchesReviewFilters(review, filters = {}, statusOf) {
  if (filters.keyword) {
    const haystack = [review.subject_id, review.title, review.site_name, review.site_id, review.summary]
      .filter(Boolean).join(' ').toLowerCase()
    if (!haystack.includes(String(filters.keyword).trim().toLowerCase())) return false
  }
  if (filters.decision && review.decision !== filters.decision) return false
  if (filters.impact && !(review.data_impact || []).some(impact => impact?.decision === filters.impact)) return false
  if (filters.status && statusOf && statusOf(review) !== filters.status) return false
  const { start, end } = filters.dateRange || {}
  if (start || end) {
    const day = localDay(review.updated_at)
    if (!day) return false
    if (start && day < start) return false
    if (end && day > end) return false
  }
  return true
}

// 审核结果行 → 工作项（设计文档 4.2）。原始行留在 review 上：阶段映射与场景筛选都从它取事实。
export function toWorkItem(review, kind, stageOf) {
  const subjectId = String(review.subject_id ?? '').trim()
  if (!review.review_id) throw new Error(`「${review.title || subjectId}」的审核结果缺少 review_id，无法进入人工处理`)
  return {
    kind,
    subjectId,
    reviewId: review.review_id,
    title: String(review.title ?? ''),
    site: String(review.site_name ?? review.site_id ?? ''),
    occurredAt: String(review.updated_at ?? ''),
    decision: review.decision || '',
    review,
    stage: stageOf(review)
  }
}

// 队列取数：沿用任务调度中心的方式，一次拉全量（接口上限 1000 条）后在前端过滤与分页，
// 规模问题留给服务端分页（P2）。类别例外——队列只收本类别，直接让接口按类别过滤
// （loadReviews(offset, category)），故障诊断、运维值守等其他类别的记录不拉回前端再丢。
// 排序在切片之前做，翻页时各页衔接的是同一个全局顺序；
// 各阶段数量按场景筛选后的全量统计，所以无论当前看哪个阶段，顶栏的"待我处理"都准确。
export function createReviewQueue({ category, kind, stageOf, statusOf, filters, columns, loadReviews }) {
  async function fetch({ filters: active = {}, stage = '', offset, limit }) {
    const payload = await loadReviews(0, category)
    if (!Array.isArray(payload?.reviews)) throw new Error('审核结果列表格式不正确')
    // 同一 review_id 只留一条，与任务调度中心一致。
    const reviews = [...new Map(payload.reviews.map(review => [review.review_id, review])).values()]
    const matched = reviews
      .filter(review => review.category === category && matchesReviewFilters(review, active, statusOf))
      .map(review => toWorkItem(review, kind, stageOf))
    const items = sortItems(matched.filter(item => stageMatches(item.stage, stage)))
    return { items: items.slice(offset, offset + limit), total: items.length, counts: countByStage(matched) }
  }
  return { fetch, filters, columns, stageOf: item => stageOf(item.review) }
}

const ORDER_PAGE_SIZE = 200

function matchesWorkOrderFilters(order, filters) {
  // 从历史记录导流时精确定位工单，用户修改搜索后恢复普通关键词匹配。
  if (filters.subjectId && filters.keyword === filters.subjectId && order.working_order_code !== filters.subjectId) return false
  const keyword = filters.keyword?.trim().toLowerCase()
  if (keyword && ![order.working_order_code, order.title, order.site_name, order.site_id, order.pollutant]
    .some(value => String(value ?? '').toLowerCase().includes(keyword))) return false
  if (filters.decision && order.decision !== filters.decision) return false
  if (filters.impact && !order.data_impact_decisions?.includes(filters.impact)) return false
  const { start, end } = filters.dateRange || {}
  if (!start && !end) return true
  const day = localDay(order.updated_at)
  return Boolean(day && (!start || day >= start) && (!end || day <= end))
}

export function createWorkOrderReviewQueue(loadOrders) {
  async function fetch({ filters = {}, stage = '', offset, limit }) {
    const orders = new Map()
    for (let serverOffset = 0; ; serverOffset += ORDER_PAGE_SIZE) {
      const payload = await loadOrders({ limit: ORDER_PAGE_SIZE, offset: serverOffset })
      if (!Array.isArray(payload?.orders) || !Number.isInteger(payload.total) || payload.total < 0) {
        throw new Error('工单列表格式不正确')
      }
      for (const order of payload.orders) {
        const code = String(order.working_order_code ?? '').trim()
        if (!code) throw new Error('工单列表记录缺少工单号')
        if (!workOrderStageOf(order)) throw new Error(`工单 ${code} 的审核状态无效`)
        if (!orders.has(code)) orders.set(code, order)
      }
      if (!payload.orders.length || serverOffset + ORDER_PAGE_SIZE >= payload.total) break
    }
    const matched = [...orders].filter(([, order]) => matchesWorkOrderFilters(order, filters)).map(([code, order]) => ({
      kind: 'fault_work_order', subjectId: code, reviewId: order.review_id || '', review: order,
      title: order.title || code, site: order.site_name || order.site_id || '', occurredAt: order.updated_at || '',
      decision: order.decision || '', stage: workOrderStageOf(order)
    }))
    const items = sortItems(matched.filter(item => stageMatches(item.stage, stage)))
    return { items: items.slice(offset, offset + limit), total: items.length, counts: countByStage(matched) }
  }
  return {
    fetch, filters: WORK_ORDER_QUEUE_FILTERS, stageOf: item => workOrderStageOf(item.review),
    columns: reviewColumns('工单').map(column => column.key === 'stage'
      ? { ...column, label: '状态', format: item => workOrderReviewStatus(item.review) }
      : column)
  }
}

export const createSmartEventReviewQueue = loadReviews => createReviewQueue({
  category: SMART_EVENT_CATEGORY,
  kind: 'smart_event',
  stageOf: smartEventStageOf,
  statusOf: smartEventStatusOf,
  filters: SMART_EVENT_QUEUE_FILTERS,
  columns: reviewColumns('事件'),
  loadReviews
})

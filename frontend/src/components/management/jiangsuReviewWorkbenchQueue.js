// 不依赖 Vue 与接口模块（取数函数由场景包注入），可以直接用 node --test 覆盖。
import { jiangsuReviewStatus } from './jiangsuJudgmentPresentation.js'
import { submitWorkOrderReviewFeedback } from '../../services/jiangsuWorkOrderReviewApi.js'
import {
  WORK_ORDER_REVIEW_STATUS,
  workOrderFeedbackBody,
  workOrderFeedbackTarget,
  workOrderReviewStatus
} from '../../services/jiangsuWorkOrderReviewWorkspace.js'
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

// 站点与审核状态沿用平台工单列表的筛选项口径，选项来自每次取数时的全量工单
// （不是筛选后的当页结果），否则选中一个值后其他选项就会消失。
const optionsFromValues = values => [...new Set(values.map(value => String(value ?? '').trim()).filter(Boolean))]
  .sort((left, right) => left.localeCompare(right, 'zh-Hans'))
  .map(value => ({ value, label: value }))
const workOrderSiteOf = order => order.site_name || order.site_id || ''
const siteOptionsOf = orders => optionsFromValues(orders.map(workOrderSiteOf))
const statusOptionsOf = orders => {
  const seen = new Set(orders.map(order => workOrderReviewStatus(order)).filter(Boolean))
  const known = Object.values(WORK_ORDER_REVIEW_STATUS).filter(status => seen.has(status))
  const extra = [...seen].filter(status => !known.includes(status))
    .sort((left, right) => left.localeCompare(right, 'zh-Hans'))
  return [...known, ...extra].map(status => ({ value: status, label: status }))
}

const workOrderQueueFilters = ({ siteOptions, statusOptions }) => [
  { ...KEYWORD_FILTER, placeholder: '搜索工单号、站点或标题' },
  { key: 'site', label: '站点', type: 'select', options: siteOptions },
  { key: 'status', label: '审核状态', type: 'select', options: statusOptions },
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

const shortStamp = value => {
  const date = value ? new Date(value) : null
  if (!date || Number.isNaN(date.getTime())) return ''
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

// 故障工单队列表格：按运维平台故障工单列表取可用字段（站点/工单号/标题/状态/时间），
// 再补本工作台需要的 AI 建议；平台独有的工单节点、运维单位等队列接口不返回。
const WORK_ORDER_QUEUE_COLUMNS = [
  { key: 'site', label: '站点', width: 88, format: item => item.site || '—' },
  { key: 'workingOrderCode', label: '工单号', width: 118, format: item => item.subjectId },
  { key: 'title', label: '工单标题' },
  { key: 'decision', label: 'AI 建议', width: 72, format: decisionLabel },
  { key: 'stage', label: '审核状态', width: 88, format: item => workOrderReviewStatus(item.review) },
  { key: 'occurredAt', label: '更新时间', width: 100, format: item => shortStamp(item.occurredAt) }
]

// 待人工反馈且版本完整时可以反馈；与详情页共用同一套 target/body 校验。
const feedbackTargetOf = item => {
  const order = item.review || {}
  return workOrderFeedbackTarget(order, { review_id: order.review_id, version: order.review_version })
}
const runWorkOrderFeedback = async (item, verdict, reason = '') => {
  const target = feedbackTargetOf(item)
  if (!target) throw new Error('该工单当前不可反馈，请刷新后重试。')
  await submitWorkOrderReviewFeedback(target.code, workOrderFeedbackBody(target, verdict, reason))
}

// 队列操作列（参考平台工单列表）：通过需二次确认，不通过就地填写原因，详情交给行点击展开。
const WORK_ORDER_ROW_ACTIONS = [
  {
    key: 'pass', label: '通过', tone: 'pass',
    when: item => Boolean(feedbackTargetOf(item)),
    confirm: '确认通过该工单的 AI 研判？通过后工单将归档。',
    submitLabel: '确认通过',
    success: '已提交通过',
    run: item => runWorkOrderFeedback(item, 'pass')
  },
  {
    key: 'fail', label: '不通过', tone: 'fail',
    when: item => Boolean(feedbackTargetOf(item)),
    reason: { label: '不通过原因', placeholder: '说明需要补充的证据或修正的结论', required: true },
    submitLabel: '提交并增量研判',
    success: '已提交不通过，等待增量研判',
    run: (item, { reason }) => runWorkOrderFeedback(item, 'fail', reason)
  },
  { key: 'detail', label: '详情', open: true }
]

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
  if (filters.site && (order.site_name || order.site_id || '') !== filters.site) return false
  if (filters.status && workOrderReviewStatus(order) !== filters.status) return false
  if (filters.decision && order.decision !== filters.decision) return false
  if (filters.impact && !order.data_impact_decisions?.includes(filters.impact)) return false
  const { start, end } = filters.dateRange || {}
  if (!start && !end) return true
  const day = localDay(order.updated_at)
  return Boolean(day && (!start || day >= start) && (!end || day <= end))
}

export function createWorkOrderReviewQueue(loadOrders) {
  let optionUniverse = { sites: [], statuses: [] }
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
    const allOrders = [...orders.values()]
    optionUniverse = {
      sites: siteOptionsOf(allOrders),
      statuses: statusOptionsOf(allOrders)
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
    fetch,
    filters: workOrderQueueFilters({
      siteOptions: () => optionUniverse.sites,
      statusOptions: () => optionUniverse.statuses
    }),
    stageOf: item => workOrderStageOf(item.review),
    columns: WORK_ORDER_QUEUE_COLUMNS,
    rowActions: WORK_ORDER_ROW_ACTIONS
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

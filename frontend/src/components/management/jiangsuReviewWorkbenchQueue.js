import { reviewDraft, reportReview, staleVersionFor } from './jiangsuTimelineCollaboration.js'
// 不依赖 Vue（取数函数由场景包注入），可以直接用 node --test 覆盖。
import { submitWorkOrderReviewFeedback } from '../../services/jiangsuWorkOrderReviewApi.js'
import { decideTaskReview } from '../../services/taskReviewsApi.js'
import {
  dispatchJiangsuSmartEventOrder
} from '../../services/jiangsuSmartEventsApi.js'
import {
  WORK_ORDER_REVIEW_STATUS,
  workOrderFeedbackBody,
  workOrderFeedbackTarget,
  workOrderReviewStatus
} from '../../services/jiangsuWorkOrderReviewWorkspace.js'
import { countByStage, sortItems, stageMatches } from '../workbench/workbenchCore.js'

// 文案与任务调度中心、审核卡片保持一致。那两处的同名常量在共享组件内部取不到，
// 由测试比对源码防止漂移。
export const REVIEW_DECISION_LABELS = {
  approve: '建议通过', reject: '建议退回', needs_evidence: '需要补证', needs_action: '需要处置'
}
export const IMPACT_DECISION_LABELS = {
  keep: '保留', partial_exclude: '部分剔除', exclude: '剔除', missing_no_delete: '缺失无需剔除',
  not_applicable: '不适用', needs_evidence: '需要补证'
}

// 用户口径三个阶段：待我处理（AI 已出结论，等人工反馈/归档）、待研判（AI 还没出结论，含排队、
// 研判中、失败重跑）、已完成。研判排队/研判中/失败是内部状态，不作为阶段暴露给用户，
// 行上的"审核状态"列仍显示具体状态
const WORK_ORDER_STAGE_BY_STATE = {
  awaiting_judgment: 'working', awaiting_review: 'review', passed: 'done',
  rerun_queued: 'working', rerun_running: 'working', rerun_failed: 'working', legacy_rejected: 'done'
}
export const workOrderStageOf = order => WORK_ORDER_STAGE_BY_STATE[order?.review_state]

// 用户口径与故障工单一致（待我处理 = 需要派单/归档的事件）：已退回会自动增量研判、
// 研判失败要重跑，都归入"待研判"，不单独暴露"受阻"
export const SMART_EVENT_STAGE_BY_STATE = Object.freeze({
  awaiting_review: 'review',
  rerunning: 'working',
  rejected: 'working',
  rerun_failed: 'working',
  archived: 'done'
})

// 阶段筛选的用户口径：骨架默认词表（待开始/处理中/受阻）是任务调度场景的通用词，审核队列不用
export const REVIEW_STAGE_LABELS = Object.freeze({ review: '待我处理', working: '待研判', done: '已完成' })

// 核心条件留在第一行：搜索、站点、状态、时间与阶段；审核建议、数据影响/数据处置、事件类型收进「展开筛选」的第二行。
const KEYWORD_FILTER = { key: 'keyword', label: '搜索', type: 'text', placeholder: '搜索站点、标题或编号' }
const DECISION_FILTER = { key: 'decision', label: '审核建议', type: 'select', options: REVIEW_DECISION_LABELS, advanced: true }
// 工单有还没出结论的行（待研判）：加"无建议"把它们筛出来；智能事件的结论必填，不需要
const WORK_ORDER_DECISION_FILTER = { ...DECISION_FILTER, options: { ...REVIEW_DECISION_LABELS, none: '无建议' } }
// 智能事件按 AI 的数据影响结论筛（查询参数 data_impact）
const DATA_IMPACT_OPTIONS = Object.freeze({ 有数据影响: '有数据影响', 无数据影响: '无数据影响', 待确认: '待确认' })
const DATA_IMPACT_FILTER = { key: 'data_impact', label: '数据影响', type: 'select', options: DATA_IMPACT_OPTIONS, advanced: true }
const DATE_FILTER = { key: 'dateRange', label: '完成日期', type: 'dateRange', initial: recentWeekRange }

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

const attentionFilter = {
  key: 'attention', label: '关注', type: 'select', resetStage: true, placeholder: '关注事项',
  options: wb => [{ value: 'blocked', label: '需介入' + (Number.isInteger(wb?.counts?.attention) ? ' (' + wb.counts.attention + ')' : '') }]
}

const workOrderQueueFilters = ({ siteOptions, statusOptions }) => [
  { ...KEYWORD_FILTER, placeholder: '搜索工单号、站点或标题' },
  { key: 'site', label: '站点', type: 'select', options: siteOptions },
  { key: 'status', label: '审核状态', type: 'select', options: statusOptions },
  attentionFilter,
  WORK_ORDER_DECISION_FILTER,
  { key: 'impact', label: '数据处置', type: 'select', options: IMPACT_DECISION_LABELS, advanced: true },
  { ...DATE_FILTER, label: '更新时间' }
]

// 队列固定列的 width 是该列要放得下的内容宽度，按真实数据量取：23 位工单号约 161px、10 字站点名 130px、
// 8 字事件类型 104px、"需要补证"四字 48px、六字状态 72px、时间 "12-11 07:21" 68px。平台皮肤在行宽充裕时
// 按这些宽度成比例分摊整行（宽屏各列一起变宽），行宽不够时固定列保持这个宽度，由不声明宽度的标题列吸收收缩。
const decisionLabel = item => REVIEW_DECISION_LABELS[item.decision] || item.decision || '—'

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

// 时间筛选默认最近一周（含今天共 7 天），按浏览器本地时区取日期；用户可以改，也可以清空看更早的。
function recentWeekRange() {
  const end = new Date()
  const start = new Date()
  start.setDate(end.getDate() - 6)
  return { start: localDay(start), end: localDay(end) }
}

// 故障工单队列表格：按运维平台故障工单列表取可用字段（站点/工单号/标题/状态/时间），
// 再补本工作台需要的 AI 建议；平台独有的工单节点、运维单位等队列接口不返回。
const WORK_ORDER_QUEUE_COLUMNS = [
  { key: 'site', label: '站点', width: 92, format: item => item.site || '—' },
  { key: 'workingOrderCode', label: '工单号', width: 168, format: item => item.subjectId },
  { key: 'title', label: '工单标题' },
  { key: 'decision', label: 'AI 建议', width: 52, format: decisionLabel },
  { key: 'stage', label: '审核状态', width: 72, format: item => workOrderReviewStatus(item.review) },
  { key: 'occurredAt', label: '更新时间', width: 70, format: item => shortStamp(item.occurredAt) }
]

// AI 预填草稿的版本绑定：打开表单时按当时的审核版本记录 token，
// 提交前复核当前版本；纯人工表单（无预填）不绑定、不误拦。
export const reviewVersionOf = item => item?.review?.review_version ?? item?.row?.review_version ?? null

export function reviewDraftToken(item, draftText = reviewDraft(item)) {
  const text = String(draftText || '').trim()
  if (!text) return null
  const version = reviewVersionOf(item)
  return version == null ? null : String(version)
}

const AI_DRAFT_BLOCKED_TEXT = '审核版本已更新或目标已变化：该表单中的旧 AI 预填内容不能提交。'
  + '你的输入已保留，请刷新工作台后重新打开表单核对并提交。'

const reviewIdOf = item => item?.reviewId ?? item?.row?.review_id
  ?? item?.review?.review_id ?? null

const isActionable = item => {
  if (!item) return false
  // 事件行由后端给出可办理动作（AI 草稿带入的是归档意见，看归档是否可办）；
  // 工单行沿用反馈目标校验（版本完整且待反馈）。
  return item?.row?.actions?.archive === true || Boolean(feedbackTargetOf(item))
}

export function reviewDraftBlocked(
  item, token, currentItem = undefined, current = reviewVersionOf(currentItem ?? item),
) {
  if (token == null) return ''
  // 队列自动刷新会替换对象实例：以当前队列中的同一业务对象为准重新解析；
  // 无法解析（已移出/尚未加载）时按不可核实阻断，绝不让旧表单恢复有效。
  const resolve = currentItem === undefined ? item : currentItem
  if (!resolve || String(resolve.subjectId) !== String(item?.subjectId)) {
    return AI_DRAFT_BLOCKED_TEXT
  }
  const openedReview = reviewIdOf(item)
  const currentReview = reviewIdOf(resolve)
  if (openedReview && currentReview && String(openedReview) !== String(currentReview)) {
    return AI_DRAFT_BLOCKED_TEXT
  }
  if (!isActionable(resolve)) return AI_DRAFT_BLOCKED_TEXT
  // 已打开的旧表单：即使队列行本地版本尚未刷新，也按过期通知/页面换版登记的
  // 服务端版本阻断旧 AI 预填内容。
  const staleVersion = staleVersionFor(item?.subjectId)
  if (staleVersion != null && Number(token) < staleVersion) return AI_DRAFT_BLOCKED_TEXT
  if (current != null && String(current) === String(token)) return ''
  return AI_DRAFT_BLOCKED_TEXT
}

// 待人工反馈且版本完整时可以反馈；与详情页共用同一套 target/body 校验。
const feedbackTargetOf = item => {
  const order = item.review || {}
  return workOrderFeedbackTarget(order, { review_id: order.review_id, version: order.review_version })
}
const runWorkOrderFeedback = async (item, verdict, reason = '') => {
  const target = feedbackTargetOf(item)
  if (!target) throw new Error('该工单当前不可反馈，请刷新后重试。')
  await submitWorkOrderReviewFeedback(target.code, workOrderFeedbackBody(target, verdict, reason))
  reportReview(item, verdict === 'pass' ? '已提交通过' : '已提交不通过，等待增量研判')
}

// 队列操作列（参考平台工单列表）：通过需二次确认，不通过就地填写原因，详情交给行点击展开。
export const WORK_ORDER_ROW_ACTIONS = [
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
    fields: [{ key: 'reason', type: 'textarea', value: reviewDraft, label: '不通过原因', required: true, placeholder: '说明需要补充的证据或修正的结论' }],
    draftToken: reviewDraftToken,
    draftBlocked: reviewDraftBlocked,
    submitLabel: '提交并增量研判',
    success: '已提交不通过，等待增量研判',
    run: (item, { reason }) => runWorkOrderFeedback(item, 'fail', reason)
  },
  { key: 'detail', label: '详情', open: true }
]

const ORDER_PAGE_SIZE = 200

function matchesWorkOrderFilters(order, filters) {
  // 从历史记录导流时精确定位工单，用户修改搜索后恢复普通关键词匹配。
  if (filters.subjectId && filters.keyword === filters.subjectId && order.working_order_code !== filters.subjectId) return false
  const keyword = filters.keyword?.trim().toLowerCase()
  if (keyword && ![order.working_order_code, order.title, order.site_name, order.site_id, order.pollutant]
    .some(value => String(value ?? '').toLowerCase().includes(keyword))) return false
  if (filters.site && (order.site_name || order.site_id || '') !== filters.site) return false
  if (filters.status && workOrderReviewStatus(order) !== filters.status) return false
  if (filters.decision) {
    // "无建议"筛出还没出结论的行（待研判）
    const matched = filters.decision === 'none' ? !order.decision : order.decision === filters.decision
    if (!matched) return false
  }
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
      reviewVersion: order.review_version,
      title: order.title || code, site: order.site_name || order.site_id || '', occurredAt: order.updated_at || '',
      decision: order.decision || '', stage: workOrderStageOf(order)
    }))
    const blocked = matched.filter(item => item.review.review_state === 'rerun_failed')
    const items = sortItems((filters.attention ? blocked : matched).filter(item => stageMatches(item.stage, stage)))
    const counts = { ...countByStage(matched), attention: blocked.length }
    return { items: items.slice(offset, offset + limit), total: items.length, counts }
  }
  return {
    fetch,
    filters: workOrderQueueFilters({
      siteOptions: () => optionUniverse.sites,
      statusOptions: () => optionUniverse.statuses
    }),
    stageOf: item => workOrderStageOf(item.review),
    stageLabels: REVIEW_STAGE_LABELS,
    columns: WORK_ORDER_QUEUE_COLUMNS,
    rowActions: WORK_ORDER_ROW_ACTIONS
  }
}

// ---- 智能事件队列 ----
// 队列行 → 工作项。原始行留在 row 上：行内操作的可用性、派单预填与详情入口都从它取事实。
export function toSmartEventItem(row, orderTypes = []) {
  const eventId = String(row?.event_id ?? '').trim()
  if (!eventId) throw new Error('智能事件队列记录缺少 event_id')
  const stage = SMART_EVENT_STAGE_BY_STATE[row.review_state]
  if (!stage) throw new Error(`事件 ${eventId} 的审核状态无效：${row.review_state}`)
  return {
    kind: 'smart_event',
    subjectId: eventId,
    reviewId: row.review_id || '',
    reviewVersion: row.review_version,
    title: row.event_name || eventId,
    site: row.site_name || row.site_id || '',
    // 队列按更新时间排序（与故障工单队列同一口径），发生时间在详情页看
    occurredAt: row.updated_at || '',
    decision: row.decision || '',
    stage,
    row: { ...row, actions: row.actions || {} },
    orderTypes: orderTypes.map(option => ({ value: option.value, label: option.label }))
  }
}

// 智能事件队列表格：与故障工单队列同一版式（站点 / 事件 / 状态 / 更新时间），再补事件类型、
// 数据影响与建议等级。事件列放 AI 摘要（无摘要退回事件名），单元格按 CSS 省略成一行，
// 原生 title 悬停看全文（骨架把 format 结果同时用作单元格文本与 title）。
const SMART_EVENT_QUEUE_COLUMNS = [
  { key: 'site', label: '站点', width: 130, format: item => item.site || '—' },
  { key: 'title', label: '事件', format: item => String(item.row.ai_summary || '').trim() || item.row.event_name || '—' },
  { key: 'type', label: '事件类型', width: 104, format: item => item.row.event_type || '—' },
  { key: 'impact', label: '数据影响', width: 78, format: item => item.row.ai_data_impact || '—' },
  { key: 'level', label: '建议等级', width: 50, format: item => item.row.ai_suggested_level || '—' },
  { key: 'stage', label: '事件状态', width: 112, format: item => item.row.status || '待复核' },
  { key: 'occurredAt', label: '更新时间', width: 70, format: item => shortStamp(item.occurredAt) }
]

const optionList = values => optionsFromValues(Array.isArray(values) ? values : [])

// 派单表单的系统预填在行上（dispatch_draft），报警类型的选项随列表接口返回。
async function runSmartEventDispatch(item, values) {
  const draft = item.row.dispatch_draft || {}
  const receipt = await dispatchJiangsuSmartEventOrder(item.subjectId, {
    order_type: values.order_type,
    urgency_type: values.urgency_type,
    // 下发方式与指派人员沿用系统预填（可由智能体修改待派发草稿）；队列表单不单独让填
    issued_types: draft.issued_types?.length ? draft.issued_types : ['App'],
    assignee: draft.assignee || '运维处置人员',
    title: values.title,
    description: values.description
  })
  if (receipt?.dispatch_state === 'failed') throw new Error('平台未建单，请核对后重试')
  if (receipt?.dispatch_state === 'unknown') throw new Error('派单结果待回查，请勿重复提交')
}

// 派单表单打开时记下当前待派发草稿；提交前若智能体或队列刷新改过草稿/可派单状态，
// 阻断旧预填提交，保留用户输入并要求重新打开核对。
function dispatchDraftSignature(row) {
  return JSON.stringify({
    draft: row?.dispatch_draft || null,
    updated_at: row?.dispatch_draft_updated_at || null,
  })
}
function dispatchDraftToken(item) {
  return dispatchDraftSignature(item?.row)
}
function dispatchDraftBlocked(item, token, currentItem) {
  if (!currentItem || currentItem.subjectId !== item?.subjectId) {
    return '当前事件已不在队列或状态无法核实，请刷新队列后重试。'
  }
  if (currentItem.row?.actions?.dispatch !== true) {
    return '当前事件已不可派单，请刷新队列后查看。'
  }
  if (dispatchDraftSignature(currentItem.row) !== token) {
    return '待派发工单草稿已更新，请关闭后重新打开派单表单确认。'
  }
  return ''
}

// 归档即审核记录的「确认归档」：确认对象是队列行上展示的审核版本，版本已被更新时后端拒绝。
// 审核意见可空；写了就随决策进入人工反馈（供案例库与长期记忆学习）。
function archiveSmartEvent(item, comment = '') {
  if (!item.reviewId) throw new Error('该事件没有可归档的审核记录，请刷新后重试。')
  return decideTaskReview(item.reviewId, {
    action: 'confirm',
    version: item.row.review_version,
    comment,
    // 智能事件研判不输出数据剔除区间，确认归档不需要核验区间
    data_impact: [],
    intervals_confirmed: true
  })
}

const ARCHIVE_CONFIRM_TEXT = '确认归档并结束本次处置？研判评价可选。'
const hasOrder = item => Boolean(item.row.platform_order_code || item.row.app_fault_order_count || ['待反馈', '已反馈'].includes(item.row.event_status))
export const SMART_EVENT_URGENCY_OPTIONS = Object.freeze([
  { value: 'Normal', label: '一般' },
  { value: 'Middle', label: '中等' },
  { value: 'Urgent', label: '紧急' }
])
export const SMART_EVENT_ROW_ACTIONS = Object.freeze([
  {
    key: 'dispatch',
    label: '派单',
    when: item => item.row.actions?.dispatch === true,
    submitLabel: '提交派单',
    success: '派单已提交，平台工单已确认',
    draftToken: dispatchDraftToken,
    draftBlocked: dispatchDraftBlocked,
    fields: [
      { key: 'order_type', type: 'select', label: '报警类型', options: item => item.orderTypes, value: item => item.row.dispatch_draft?.order_type },
      { key: 'urgency_type', type: 'select', label: '紧急程度', options: SMART_EVENT_URGENCY_OPTIONS, value: item => item.row.dispatch_draft?.urgency_type },
      { key: 'title', type: 'text', label: '工单标题', maxlength: 240, value: item => item.row.dispatch_draft?.title },
      { key: 'description', type: 'textarea', label: '工单内容', maxlength: 4000, value: item => item.row.dispatch_draft?.description }
    ],
    run: runSmartEventDispatch
  },
  {
    key: 'archive',
    label: '归档',
    when: item => item.row.actions?.archive === true,
    // 确认文案带该事件的 AI 复核建议（可空），归档前最后看一眼；骨架支持按工作项生成
    confirm: item => {
      const advice = String(item.row.ai_advice || '').trim()
      return advice ? `${ARCHIVE_CONFIRM_TEXT}\nAI 复核建议：${advice}` : ARCHIVE_CONFIRM_TEXT
    },
    submitLabel: '确认归档',
    success: '已归档',
    // 归档时顺带写意见（可空）：一处完成「确认归档 + 人工意见」，不必另找反馈入口。
    // 工作台对话的 AI 草稿由人带入这条意见（不自动提交），与审核版本绑定，版本变化后不能提交。
    fields: [
      { key: 'reason', type: 'select', label: '归档原因', options: item => hasOrder(item) ? [
        { value: '', label: '请选择原因' }, { value: '工单已处理', label: '工单已处理' }, { value: '已有工单跟进', label: '已有工单跟进' },
        { value: '其他', label: '其他' }
      ] : [
        { value: '', label: '请选择原因' },
        ...['已自行恢复', '维护或质控中', '已有工单', '重复告警', '无需现场处理', '误报', '其他'].map(value => ({ value, label: value }))
      ] },
      { key: 'rating', type: 'select', label: '研判评价（选填）', required: false, options: [
        { value: '', label: '未评价' },
        ...['基本正确', '原因有误', '影响判断有误', '线索关联有误', '无法判断'].map(value => ({ value, label: value }))
      ] },
      { key: 'comment', type: 'textarea', value: reviewDraft, label: '审核意见（可空）', placeholder: '补充核验意见或说明；写了会随归档进入人工反馈', required: false }
    ],
    draftToken: reviewDraftToken,
    draftBlocked: reviewDraftBlocked,
    run: async (item, { reason, rating, comment }) => {
      if (!reason) throw new Error('请选择归档原因')
      await archiveSmartEvent(item, [`${hasOrder(item) ? '工单归档原因' : '不派单原因'}：${reason}`, `研判评价：${rating || '未评价'}`, comment].filter(Boolean).join('\n'))
      reportReview(item, '已归档')
    }
  },
  { key: 'detail', label: '详情', open: true }
])

// 队列取数：服务端按阶段计数与分页（已出研判的事件量会持续累积，不在前端拉全量）。
// 各阶段数量与筛选项可选值取自已出研判的全部事件（受其他筛选条件影响，不受阶段筛选影响），
// 所以无论当前看哪个阶段，顶栏的"待我处理"都准确。
export function createSmartEventReviewQueue(loadEvents) {
  let optionUniverse = { sites: [], types: [], statuses: [] }
  async function fetch({ filters = {}, stage = '', offset, limit }) {
    const { start, end } = filters.dateRange || {}
    const payload = await loadEvents({
      keyword: filters.keyword,
      site: filters.site,
      status: filters.status,
      event_type: filters.type,
      data_impact: filters.data_impact,
      date_from: start,
      date_to: end,
      stage: filters.attention ? 'attention' : stage,
      offset,
      limit
    })
    if (!Array.isArray(payload?.events) || !Number.isInteger(payload.total) || payload.total < 0 || !payload.counts) {
      throw new Error('智能事件队列数据格式不正确')
    }
    optionUniverse = {
      sites: optionList(payload.filters?.sites),
      types: optionList(payload.filters?.types),
      statuses: optionList(payload.filters?.statuses)
    }
    return {
      items: payload.events.map(row => toSmartEventItem(row, payload.platform_order_types || [])),
      total: payload.total,
      counts: { ...countByStage([]), ...payload.counts,
        ...(Number.isInteger(payload.attention_count) ? { attention: payload.attention_count } : {}) }
    }
  }
  return {
    fetch,
    filters: [
      KEYWORD_FILTER,
      { key: 'site', label: '站点', type: 'select', options: () => optionUniverse.sites },
      { key: 'type', label: '事件类型', type: 'select', options: () => optionUniverse.types, advanced: true },
      { key: 'status', label: '事件状态', type: 'select', options: () => optionUniverse.statuses },
      attentionFilter,
      DATA_IMPACT_FILTER,
      DATE_FILTER
    ],
    stageOf: item => item.stage,
    stageLabels: REVIEW_STAGE_LABELS,
    columns: SMART_EVENT_QUEUE_COLUMNS,
    rowActions: SMART_EVENT_ROW_ACTIONS
  }
}

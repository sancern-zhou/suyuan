import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { test } from 'node:test'

import { validateWorkbenchDefinition } from '../workbench/workbenchRegistry.js'
import {
  IMPACT_DECISION_LABELS,
  REVIEW_DECISION_LABELS,
  SMART_EVENT_STATUS_OPTIONS,
  createSmartEventReviewQueue,
  createWorkOrderReviewQueue,
  localDay,
  matchesReviewFilters,
  smartEventStageOf,
  workOrderStageOf
} from './jiangsuReviewWorkbenchQueue.js'
import {
  FAULT_WORK_ORDER_WORKBENCH_ID,
  isJiangsuFaultWorkOrderReview,
  WORK_ORDER_REVIEW_STATUS,
  workOrderFeedbackBody,
  workOrderFeedbackTarget,
  workOrderJudgmentReason,
} from '../../services/jiangsuWorkOrderReviewWorkspace.js'

const read = (...parts) => fs.readFileSync(path.join(import.meta.dirname, ...parts), 'utf8')

const review = overrides => ({
  review_id: 'review_1', category: '工单审核', subject_id: 'FA1', title: '故障工单一', status: 'pending_review',
  decision: 'approve', data_impact: [], updated_at: '2026-12-01T02:00:00+08:00', ...overrides
})
const event = overrides => review({ category: '智能事件', subject_id: 'EVT1', title: '疑似仪器故障', ...overrides })

const order = overrides => ({
  working_order_code: 'FA1', review_id: 'r1', review_version: 1, title: '故障工单',
  review_state: 'awaiting_review', decision: 'approve', data_impact_decisions: [], updated_at: '2026-12-01T02:00:00+08:00',
  ...overrides
})

test('工单阶段由 review_state 推导，中文状态仅用于展示', () => {
  const stages = ['queued', 'review', 'done', 'queued', 'working', 'blocked', 'done']
  assert.deepEqual(Object.keys(WORK_ORDER_REVIEW_STATUS).map(review_state => workOrderStageOf(order({ review_state }))), stages)
  assert.equal(workOrderStageOf(order({ review_state: 'mystery' })), undefined)
})

test('历史卡片识别故障工单，保留例行工单与智能事件', () => {
  assert.equal(isJiangsuFaultWorkOrderReview({ task_id: 'jiangsu_fault_work_order_review' }), true)
  assert.equal(isJiangsuFaultWorkOrderReview(review({ subject_id: 'FA-3' })), true)
  assert.equal(isJiangsuFaultWorkOrderReview(review({ task_id: 'ops_conversational_review', subject_id: 'RA-3' })), false)
  assert.equal(isJiangsuFaultWorkOrderReview(event({})), false)
})

test('反馈绑定已展示的可审核版本，不通过使用非空 trim 原因', () => {
  const entry = order({ review_version: 3 })
  const judgment = { review_id: 'r1', version: 3 }
  const target = workOrderFeedbackTarget(entry, judgment)
  assert.deepEqual(target, { code: 'FA1', review_id: 'r1', version: 3 })
  assert.deepEqual(workOrderFeedbackBody(target, 'pass'), { review_id: 'r1', version: 3, verdict: 'pass' })
  assert.deepEqual(workOrderFeedbackBody(target, 'fail', '  请核查恢复时段  '), { review_id: 'r1', version: 3, verdict: 'fail', reason: '请核查恢复时段' })
  assert.throws(() => workOrderFeedbackBody(target, 'fail', '  \n'), /请填写不通过的原因/)
  assert.equal(workOrderFeedbackTarget(entry, { ...judgment, version: 2 }), null)
  assert.equal(workOrderFeedbackTarget(entry, { ...judgment, review_id: 'r2' }), null)
  assert.equal(workOrderFeedbackTarget(entry, null), null)
  for (const review_state of Object.keys(WORK_ORDER_REVIEW_STATUS).filter(state => state !== 'awaiting_review')) {
    assert.equal(workOrderFeedbackTarget({ ...entry, review_state }, judgment), null)
  }
})

test('AI 关键理由优先取新字段，历史包回退到审核意见或摘要', () => {
  assert.equal(workOrderJudgmentReason({ key_reason: '  新版理由 ', comment: '旧意见' }), '新版理由')
  assert.equal(workOrderJudgmentReason({ key_reason: ' ', comment: '旧意见', summary: '摘要' }), '旧意见')
  assert.equal(workOrderJudgmentReason({ summary: '旧摘要' }), '旧摘要')
  assert.equal(workOrderJudgmentReason(null), '')
})

test('智能事件的阶段沿用现有业务状态再归并', () => {
  assert.equal(smartEventStageOf(event({ status: 'pending_review' })), 'review')
  assert.equal(smartEventStageOf(event({ status: 'in_disposal' })), 'review')
  assert.equal(smartEventStageOf(event({ status: 'rejected' })), 'review')
  assert.equal(smartEventStageOf(event({ status: 'archived' })), 'done')
  // 待归档（P3）同样等人处理
  const p3 = event({ status: 'pending_review', sections: [{ title: '等级', fields: [{ key: 'suggested_level', value: 'P3' }] }] })
  assert.equal(smartEventStageOf(p3), 'review')
  // 不是智能事件的行不归入
  assert.equal(smartEventStageOf(review({ status: 'pending_review' })), undefined)
  // 列表行没有 sections，待归档在队列的筛选里不单独列出
  assert.deepEqual(SMART_EVENT_STATUS_OPTIONS, ['待复核', '待反馈', '已归档'])
})

test('工单队列读完后端 200 条一页的列表，以工单号去重、全局排序再切分前端页', async () => {
  const passed = Array.from({ length: 199 }, (_, i) => order({ working_order_code: `FA-P${i}`, review_state: 'passed' }))
  const unjudged = order({ working_order_code: 'FA-2', review_id: null, review_version: null, decision: null, review_state: 'awaiting_judgment' })
  const judged = order({ working_order_code: 'FA-3', review_id: 'r3', site_name: '泰兴站', data_impact_decisions: ['partial_exclude'] })
  const rows = [...passed, unjudged, judged, { ...judged, review_id: 'duplicate' }]
  const requests = []
  const queue = createWorkOrderReviewQueue(async query => {
    requests.push(query)
    return { orders: rows.slice(query.offset, query.offset + query.limit), total: rows.length }
  })

  const pending = await queue.fetch({ filters: {}, stage: '', offset: 0, limit: 2 })
  assert.deepEqual(requests, [{ limit: 200, offset: 0 }, { limit: 200, offset: 200 }])
  assert.deepEqual(pending.items.map(item => item.subjectId), ['FA-3', 'FA-2'])
  assert.equal(pending.total, 2)
  assert.deepEqual(pending.counts, { review: 1, blocked: 0, working: 0, queued: 1, done: 199 })
  assert.equal(pending.items[0].reviewId, 'r3')
  assert.equal(pending.items[0].site, '泰兴站')
  assert.equal(queue.stageOf(pending.items[0]), 'review')
  assert.equal(pending.items[1].reviewId, '')
  assert.deepEqual(queue.columns.map(column => column.label),
    ['站点', '工单号', '工单标题', 'AI 建议', '审核状态', '更新时间'])
  assert.equal(queue.columns.find(column => column.key === 'stage').format(pending.items[1]), '待研判')

  const matching = await queue.fetch({ filters: { keyword: 'fa-3', impact: 'partial_exclude' }, stage: 'all', offset: 0, limit: 2 })
  assert.deepEqual(matching.items.map(item => item.subjectId), ['FA-3'])
  const bySite = await queue.fetch({ filters: { site: '泰兴站' }, stage: 'all', offset: 0, limit: 10 })
  assert.deepEqual(bySite.items.map(item => item.subjectId), ['FA-3'])
  const byStatus = await queue.fetch({ filters: { status: '待人工反馈' }, stage: 'all', offset: 0, limit: 10 })
  assert.deepEqual(byStatus.items.map(item => item.subjectId), ['FA-3'])
  const page = await queue.fetch({ stage: 'all', offset: 1, limit: 2 })
  assert.deepEqual(page.items.map(item => item.subjectId), ['FA-2', 'FA-P0'])
  assert.equal(page.total, 201)
})

test('工单队列的站点与审核状态选项取全量工单去重，状态按审核流程排序', async () => {
  const rows = [
    order({ working_order_code: 'A', site_name: '兴化站', review_state: 'awaiting_review' }),
    order({ working_order_code: 'B', site_name: '靖江站', review_state: 'awaiting_judgment' }),
    order({ working_order_code: 'C', site_name: '兴化站', review_state: 'passed' }),
    order({ working_order_code: 'D', site_name: '', review_state: 'awaiting_review' })
  ]
  const queue = createWorkOrderReviewQueue(async () => ({ orders: rows, total: rows.length }))
  // 选项在取数时生成：筛选前后都保留全量选项，不会只剩当前筛选命中的值
  await queue.fetch({ filters: { status: '待人工反馈' }, stage: 'all', offset: 0, limit: 10 })
  const siteFilter = queue.filters.find(filter => filter.key === 'site')
  assert.deepEqual(siteFilter.options().map(option => option.value), ['靖江站', '兴化站'])
  const statusFilter = queue.filters.find(filter => filter.key === 'status')
  assert.deepEqual(statusFilter.options().map(option => option.value), ['待研判', '待人工反馈', '已通过'])
})

test('工单队列行操作：待人工反馈可反馈，其他状态只提供详情', () => {
  const queue = createWorkOrderReviewQueue(async () => ({ orders: [], total: 0 }))
  assert.deepEqual(queue.rowActions.map(action => action.key), ['pass', 'fail', 'detail'])
  const [pass, fail, detail] = queue.rowActions
  const actionable = {
    subjectId: 'FA1',
    review: order({ review_state: 'awaiting_review', review_id: 'r1', review_version: 2 })
  }
  assert.equal(pass.when(actionable), true)
  assert.equal(fail.when(actionable), true)
  assert.equal(detail.open, true)
  assert.deepEqual(fail.reason,
    { label: '不通过原因', placeholder: '说明需要补充的证据或修正的结论', required: true })
  for (const review of [
    order({ review_state: 'awaiting_judgment', review_id: null, review_version: null }),
    order({ review_state: 'passed' }),
    order({ review_state: 'awaiting_review', review_id: 'r1', review_version: null })
  ]) {
    const item = { subjectId: 'FA1', review }
    assert.equal(pass.when(item), false)
    assert.equal(fail.when(item), false)
  }
})

test('筛选口径与任务调度中心一致：审核建议、数据处置、按本地日期的完成日期', () => {
  const row = review({
    decision: 'reject',
    data_impact: [{ pollutant: 'NO', decision: 'partial_exclude' }],
    updated_at: new Date(2026, 11, 3, 10, 0).toISOString()
  })
  assert.equal(matchesReviewFilters(row, {}), true)
  assert.equal(matchesReviewFilters(row, { decision: 'reject' }), true)
  assert.equal(matchesReviewFilters(row, { decision: 'approve' }), false)
  assert.equal(matchesReviewFilters(row, { impact: 'partial_exclude' }), true)
  assert.equal(matchesReviewFilters(row, { impact: 'keep' }), false)
  const searchable = review({ site_name: '兴化站', title: '自动质控跨度不合格', summary: '建议修正剔除申报' })
  assert.equal(matchesReviewFilters(searchable, { keyword: '兴化' }), true)
  assert.equal(matchesReviewFilters(searchable, { keyword: 'fa1' }), true)
  assert.equal(matchesReviewFilters(searchable, { keyword: '剔除申报' }), true)
  assert.equal(matchesReviewFilters(searchable, { keyword: '不存在的站点' }), false)
  assert.equal(localDay(row.updated_at), '2026-12-03')
  assert.equal(matchesReviewFilters(row, { dateRange: { start: '2026-12-03', end: '2026-12-03' } }), true)
  assert.equal(matchesReviewFilters(row, { dateRange: { start: '2026-12-04' } }), false)
  assert.equal(matchesReviewFilters(row, { dateRange: { end: '2026-12-02' } }), false)
  // 完成时间无法解析的行在有日期条件时不出现
  assert.equal(matchesReviewFilters(review({ updated_at: 'not-a-time' }), { dateRange: { start: '2026-12-01' } }), false)
})

test('智能事件队列按现有业务状态筛选', async () => {
  const queue = createSmartEventReviewQueue(async () => ({
    reviews: [event({ subject_id: 'EVT1' }), event({ review_id: 'r2', subject_id: 'EVT2', status: 'in_disposal' })]
  }))
  const { items } = await queue.fetch({ filters: { status: '待反馈' }, stage: 'all', offset: 0, limit: 50 })
  assert.deepEqual(items.map(item => item.subjectId), ['EVT2'])
  assert.equal(items[0].kind, 'smart_event')
})

test('工单队列对缺少工单号的接口数据显式报错', async () => {
  const queue = createWorkOrderReviewQueue(async () => ({ orders: [order({ working_order_code: '' })], total: 1 }))
  await assert.rejects(queue.fetch({ filters: {}, stage: '', offset: 0, limit: 50 }), /缺少工单号/)
})

test('两个场景的队列定义通过骨架校验', () => {
  for (const queue of [createWorkOrderReviewQueue(async () => ({ orders: [], total: 0 })), createSmartEventReviewQueue(async () => ({ reviews: [] }))]) {
    assert.deepEqual(validateWorkbenchDefinition({ id: 'demo', title: '演示', queue, work: { component: {} } }), [])
  }
})

test('审核建议与数据处置的文案和任务调度中心、审核卡片保持一致', () => {
  const literal = (source, name) => new Function(`return ${source.match(new RegExp(`\\b${name} = (\\{[^\\n]*\\})`))[1]}`)()
  const scheduler = read('..', 'coordinator', 'TaskSchedulerCenter.vue')
  assert.deepEqual(REVIEW_DECISION_LABELS, literal(scheduler, 'DECISION_LABELS'))
  assert.deepEqual(IMPACT_DECISION_LABELS, literal(scheduler, 'IMPACT_DECISION_LABELS'))
  const card = read('..', 'reviews', 'TaskReviewPanel.vue')
  assert.deepEqual(REVIEW_DECISION_LABELS, literal(card, 'decisions'))
  assert.deepEqual(IMPACT_DECISION_LABELS, literal(card, 'impactDecisions'))
})

test('两个场景包在共享注册入口里各占一行', () => {
  const entries = read('..', '..', 'workbenchEntries.js')
  assert.match(entries, /import '\.\/components\/management\/jiangsuFaultWorkOrderReviewWorkbench\.js'/)
  assert.match(entries, /import '\.\/components\/management\/jiangsuSmartEventWorkbench\.js'/)

  const workOrder = read('jiangsuFaultWorkOrderReviewWorkbench.js')
  assert.equal(FAULT_WORK_ORDER_WORKBENCH_ID, 'jiangsu-fault-work-order-review')
  assert.match(workOrder, /id: FAULT_WORK_ORDER_WORKBENCH_ID/)
  assert.match(workOrder, /createWorkOrderReviewQueue\(listWorkOrderReviews\)/)
  assert.doesNotMatch(workOrder, /listTaskReviews/)
  assert.match(workOrder, /component: JiangsuWorkbenchFaultWorkOrderSurface/)
  const smartEvent = read('jiangsuSmartEventWorkbench.js')
  assert.match(smartEvent, /id: 'jiangsu-smart-event-review'/)
  assert.match(smartEvent, /createSmartEventReviewQueue\(listTaskReviews\)/)
  assert.match(smartEvent, /component: JiangsuWorkbenchSmartEventSurface/)
})

test('主工作面用定位命令嵌入现有详情视图，不带列表操作', () => {
  const workOrder = read('JiangsuWorkbenchFaultWorkOrderSurface.vue')
  assert.match(workOrder, /:workspace-command="command"/)
  assert.match(workOrder, /working_order_code: props\.item\.subjectId/)
  const smartEvent = read('JiangsuWorkbenchSmartEventSurface.vue')
  assert.match(smartEvent, /:initial-event-id="item\.subjectId"/)
  assert.match(smartEvent, /:workspace-command="command"/)
  assert.match(smartEvent, /type: 'open_event_detail', event_id: props\.item\.subjectId/)
  for (const surface of [workOrder, smartEvent]) assert.match(surface, /:show-list-actions="false"/)
  assert.match(workOrder, /feedback-enabled/)
  assert.doesNotMatch(workOrder, /feedback-saved/)
  assert.match(smartEvent, /:key="revision"/)
  assert.match(smartEvent, /useRevisionAfterDecision\(\)/)
})

test('决策栏复用审核卡片的紧凑模式并上抛处置结果', () => {
  const decision = read('JiangsuWorkbenchReviewDecision.vue')
  // 剔除区间已在工作台时序图上核验：决策栏不再单独勾选，点「确认归档」即视为已核验
  assert.match(decision, /<TaskReviewPanel :review-id="item\.reviewId" compact implicit-interval-confirmation @updated="emit\('decided', \$event\)"/)
  // 故障工单的通过/不通过在队列操作列，通用决策栏继续服务智能事件。
  const workOrder = read('jiangsuFaultWorkOrderReviewWorkbench.js')
  assert.doesNotMatch(workOrder, /decision:/)
  assert.match(workOrder, /first: true/)
  // 智能事件研判工作台保留决策栏
  assert.match(read('jiangsuSmartEventWorkbench.js'),
    /decision: \{ component: JiangsuWorkbenchReviewDecision, when: item => item\.stage === 'review' \}/)
})

test('江苏工单反馈信息只在工作台详情内展示，独立详情只读并引导到工作台', () => {
  const workOrder = read('JiangsuWorkOrderReviewCenterPanel.vue')
  assert.match(workOrder, /const hosted = Boolean\(inject\(WORKBENCH_CONTEXT, null\)\)/)
  assert.match(workOrder, /<header v-if="!hosted" class="wor-header">/)
  assert.match(workOrder, /本页仅查看证据与研判结果。/)
  assert.match(workOrder, /前往故障工单审核工作台/)
  assert.match(workOrder, /class="wor-tab-meta"[\s\S]*?<JiangsuWorkOrderReviewFeedback\s+v-if="feedbackEnabled"/)
  // 详情页只保留关键理由/反馈记录，通过/不通过统一在队列操作列
  assert.doesNotMatch(workOrder, /:target="feedbackTarget"|@submit="submitFeedback"/)
  assert.match(workOrder, /detail\.value\?\.human_decision/)
  assert.doesNotMatch(workOrder, /getTaskReview|archivedReviewId/)

  const feedback = read('JiangsuWorkOrderReviewFeedback.vue')
  assert.match(feedback, /关键理由/)
  assert.match(feedback, /反馈记录/)
  assert.doesNotMatch(feedback, /feedback-pass|feedback-fail|提交并增量研判|emit\('submit'/)

  const smartEvent = read('JiangsuSmartEventCenterPanel.vue')
  assert.match(smartEvent, /const hosted = Boolean\(inject\(WORKBENCH_CONTEXT, null\)\)/)
  assert.match(smartEvent, /<header v-if="!hosted" class="panel-header">/)
  assert.match(smartEvent, /<button v-if="!hosted" type="button" class="disposal-button" @click="reviewDialogVisible = true"/)
})

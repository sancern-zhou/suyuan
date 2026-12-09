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

const read = (...parts) => fs.readFileSync(path.join(import.meta.dirname, ...parts), 'utf8')

const review = overrides => ({
  review_id: 'review_1', category: '工单审核', subject_id: 'FA1', title: '故障工单一', status: 'pending_review',
  decision: 'approve', data_impact: [], updated_at: '2026-12-01T02:00:00+08:00', ...overrides
})
const event = overrides => review({ category: '智能事件', subject_id: 'EVT1', title: '疑似仪器故障', ...overrides })

test('工单审核的阶段从审核状态推导：待人工与处置中等人处理，归档与退回已结束', () => {
  assert.equal(workOrderStageOf(review({ status: 'pending_review' })), 'review')
  assert.equal(workOrderStageOf(review({ status: 'in_disposal' })), 'review')
  assert.equal(workOrderStageOf(review({ status: 'archived' })), 'done')
  assert.equal(workOrderStageOf(review({ status: 'rejected' })), 'done')
  // 未知状态不猜位置：留给骨架归一化时报错
  assert.equal(workOrderStageOf(review({ status: 'mystery' })), undefined)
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

test('队列只收本类别的审核结果，先排序再分页，各阶段数量按全量统计', async () => {
  const rows = [
    review({ review_id: 'r1', subject_id: 'FA1', updated_at: '2026-12-05T09:00:00+08:00' }),
    review({ review_id: 'r2', subject_id: 'FA2', status: 'archived', updated_at: '2026-12-05T10:00:00+08:00' }),
    review({ review_id: 'r3', subject_id: 'FA3', site_name: '泰兴站', updated_at: '2026-12-05T11:00:00+08:00' }),
    event({ review_id: 'r4', subject_id: 'EVT1', updated_at: '2026-12-05T12:00:00+08:00' }),
    review({ review_id: 'r2', subject_id: 'FA2', status: 'archived' })
  ]
  let requests = 0
  const loadReviews = async () => {
    requests += 1
    return { reviews: rows, total: rows.length }
  }
  const queue = createWorkOrderReviewQueue(loadReviews)

  const pending = await queue.fetch({ filters: {}, stage: '', offset: 0, limit: 2 })
  // 默认视图不含已结束；同为待我处理时按完成时间倒序
  assert.deepEqual(pending.items.map(item => item.subjectId), ['FA3', 'FA1'])
  assert.equal(pending.total, 2)
  assert.deepEqual(pending.counts, { review: 2, blocked: 0, working: 0, queued: 0, done: 1 })
  assert.equal(pending.items[0].reviewId, 'r3')
  assert.equal(pending.items[0].kind, 'fault_work_order')
  assert.equal(pending.items[0].site, '泰兴站')
  assert.equal(queue.stageOf(pending.items[0]), 'review')

  const all = await queue.fetch({ filters: {}, stage: 'all', offset: 2, limit: 2 })
  // 全部视图里等人处理的在前、已结束在后；第二页接的是同一个全局顺序
  assert.deepEqual(all.items.map(item => item.subjectId), ['FA2'])
  assert.equal(all.total, 3)
  assert.equal(requests, 2)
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

test('审核结果缺 review_id 时取数直接报错，不放进无法处置的队列', async () => {
  const queue = createWorkOrderReviewQueue(async () => ({ reviews: [review({ review_id: '' })] }))
  await assert.rejects(queue.fetch({ filters: {}, stage: '', offset: 0, limit: 50 }), /缺少 review_id/)
})

test('两个场景的队列定义通过骨架校验', () => {
  const empty = async () => ({ reviews: [] })
  for (const queue of [createWorkOrderReviewQueue(empty), createSmartEventReviewQueue(empty)]) {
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
  assert.match(workOrder, /id: 'jiangsu-fault-work-order-review'/)
  assert.match(workOrder, /createWorkOrderReviewQueue\(listTaskReviews\)/)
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
  for (const surface of [workOrder, smartEvent]) {
    assert.match(surface, /:show-list-actions="false"/)
    // 处置后留在原项时详情要重新取数
    assert.match(surface, /:key="revision"/)
    assert.match(surface, /useRevisionAfterDecision\(\)/)
  }
})

test('决策栏复用审核卡片的紧凑模式并上抛处置结果', () => {
  const decision = read('JiangsuWorkbenchReviewDecision.vue')
  // 剔除区间已在工作台时序图上核验：决策栏不再单独勾选，点「确认归档」即视为已核验
  assert.match(decision, /<TaskReviewPanel :review-id="item\.reviewId" compact implicit-interval-confirmation @updated="emit\('decided', \$event\)"/)
  // 故障工单审核工作台（2026-12-09 布局）不再挂决策区：左栏原始工单、队列浮层，决策在调度中心
  const workOrder = read('jiangsuFaultWorkOrderReviewWorkbench.js')
  assert.doesNotMatch(workOrder, /decision:/)
  assert.match(workOrder, /overlay: true/)
  // 智能事件研判工作台保留决策栏
  assert.match(read('jiangsuSmartEventWorkbench.js'),
    /decision: \{ component: JiangsuWorkbenchReviewDecision, when: item => item\.stage === 'review' \}/)
})

test('两个详情面板只在工作台内改变呈现，现有入口的文案与控件不变', () => {
  const workOrder = read('JiangsuWorkOrderReviewCenterPanel.vue')
  assert.match(workOrder, /const hosted = Boolean\(inject\(WORKBENCH_CONTEXT, null\)\)/)
  assert.match(workOrder, /<header v-if="!hosted" class="wor-header">/)
  // 非工作台入口的指引原样保留
  assert.match(workOrder, /统一在任务调度中心的审核卡片中进行，本页仅作证据查看。/)
  assert.match(workOrder, /在工作台底部的审核栏中进行。/)

  const smartEvent = read('JiangsuSmartEventCenterPanel.vue')
  assert.match(smartEvent, /const hosted = Boolean\(inject\(WORKBENCH_CONTEXT, null\)\)/)
  assert.match(smartEvent, /<header v-if="!hosted" class="panel-header">/)
  assert.match(smartEvent, /<button v-if="!hosted" type="button" class="disposal-button" @click="reviewDialogVisible = true"/)
})

import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { test } from 'node:test'

import { actionsColumnWidth, blockedActionDraft, initialActionValues, openActionDraftToken } from '../workbench/workbenchCore.js'
import { validateWorkbenchDefinition } from '../workbench/workbenchRegistry.js'
import {
  IMPACT_DECISION_LABELS,
  REVIEW_DECISION_LABELS,
  SMART_EVENT_ROW_ACTIONS,
  SMART_EVENT_STAGE_BY_STATE,
  WORK_ORDER_ROW_ACTIONS,
  reviewDraftBlocked,
  reviewDraftToken,
  createSmartEventReviewQueue,
  createWorkOrderReviewQueue,
  localDay,
  toSmartEventItem,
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
  // 用户口径三个阶段：研判排队/研判中/失败都归"待研判"（working），不再暴露 queued/blocked
  const stages = ['working', 'review', 'done', 'working', 'working', 'working', 'done']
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

test('智能事件的审核状态归并到工作台阶段，与故障工单同一套用户口径', () => {
  assert.deepEqual(SMART_EVENT_STAGE_BY_STATE, {
    awaiting_review: 'review', rerunning: 'working', rejected: 'working', rerun_failed: 'working', archived: 'done'
  })
  const stateRow = review_state => ({ event_id: 'EVT1', review_state })
  assert.equal(toSmartEventItem(stateRow('awaiting_review')).stage, 'review')
  assert.equal(toSmartEventItem(stateRow('rerunning')).stage, 'working')
  // 已退回会自动增量研判、研判失败要重跑：都归"待研判"，不暴露"受阻"
  assert.equal(toSmartEventItem(stateRow('rejected')).stage, 'working')
  assert.equal(toSmartEventItem(stateRow('rerun_failed')).stage, 'working')
  assert.equal(toSmartEventItem(stateRow('archived')).stage, 'done')
  // 智能事件队列只收已出研判的事件，没有"待开始"的行；也不会出现"受阻"
  assert.equal(Object.values(SMART_EVENT_STAGE_BY_STATE).includes('queued'), false)
  assert.equal(Object.values(SMART_EVENT_STAGE_BY_STATE).includes('blocked'), false)
  assert.throws(() => toSmartEventItem(stateRow('mystery')), /审核状态无效：mystery/)
  assert.throws(() => toSmartEventItem({ review_state: 'archived' }), /缺少 event_id/)
})

test('阶段筛选是用户口径的三个选项，工单可筛无建议', async () => {
  const workOrder = createWorkOrderReviewQueue(async () => ({ orders: [], total: 0 }))
  const smartEvent = createSmartEventReviewQueue(async () => ({ events: [], total: 0, counts: {} }))
  for (const queue of [workOrder, smartEvent]) {
    assert.deepEqual(queue.stageLabels, { review: '待我处理', working: '待研判', done: '已完成' })
  }
  // 工单：还没出结论的行（待研判）用"无建议"筛出来；其余按建议正常筛
  const rows = [
    order({ working_order_code: 'FA-A', review_state: 'awaiting_judgment', review_id: null, review_version: null, decision: null }),
    order({ working_order_code: 'FA-B', decision: 'approve' })
  ]
  const queue = createWorkOrderReviewQueue(async () => ({ orders: rows, total: rows.length }))
  const none = await queue.fetch({ filters: { decision: 'none' }, stage: '', offset: 0, limit: 10 })
  assert.deepEqual(none.items.map(item => item.subjectId), ['FA-A'])
  const approve = await queue.fetch({ filters: { decision: 'approve' }, stage: '', offset: 0, limit: 10 })
  assert.deepEqual(approve.items.map(item => item.subjectId), ['FA-B'])
  // 智能事件的结论必填，不提供审核建议筛选（按数据影响筛，见下面板列测试）
  assert.equal(smartEvent.filters.find(filter => filter.key === 'decision'), undefined)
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
  assert.deepEqual(pending.counts, { review: 1, blocked: 0, working: 1, queued: 0, done: 199, attention: 0 })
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
  const { value, ...field } = fail.fields[0]
  assert.equal(value(actionable), '')
  assert.deepEqual(field,
    { key: 'reason', type: 'textarea', label: '不通过原因', placeholder: '说明需要补充的证据或修正的结论', required: true })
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

test('完成日期按浏览器本地时区取"更新时间"所在日期', () => {
  const updatedAt = new Date(2026, 11, 3, 10, 0).toISOString()
  assert.equal(localDay(updatedAt), '2026-12-03')
  assert.equal(localDay('not-a-time'), '')
  assert.equal(localDay(''), '')
})

const smartRow = overrides => ({
  event_id: 'EVT1', event_name: '甲站数据异常', site_name: '甲站', site_id: 'S1', event_type: '数据异常',
  ai_suggested_level: 'P1', ai_data_impact: '无数据影响', ai_summary: '疑似仪器故障，无数据影响：NO2 采样压力低于下限，小时值未见断数。',
  ai_advice: '', decision: 'needs_action', status: '待复核', event_status: '待复核',
  review_state: 'awaiting_review', stage: 'review', review_id: 'review_1', review_version: 2,
  updated_at: '2026-12-10T10:00:00', actions: { dispatch: true, archive: true },
  dispatch_draft: { order_type: 'InstrumentFault', urgency_type: 'Middle', issued_types: ['App'], assignee: '运维处置人员',
    title: '甲站智能事件处置工单', description: '请根据事件证据完成现场核查与处置。' },
  ...overrides
})

test('智能事件队列请求服务端分页：筛选、阶段、分页都交给后端，阶段数量与筛选项取返回值', async () => {
  const requests = []
  const rows = [
    smartRow({ event_id: 'EVT1' }),
    smartRow({ event_id: 'EVT2', status: '待增量研判', review_state: 'rerunning', stage: 'working', actions: { dispatch: true } })
  ]
  const queue = createSmartEventReviewQueue(async query => {
    requests.push(query)
    return {
      events: rows.slice(0, query.limit), total: 7,
      counts: { review: 5, blocked: 0, working: 2 },
      filters: { sites: ['乙站', '甲站'], types: ['数据异常'], statuses: ['待复核', '已归档'] },
      platform_order_types: [{ value: 'InstrumentFault', label: '仪器故障报警' }]
    }
  })
  // 取数前筛选项为空，不会报错
  assert.deepEqual(queue.filters.find(filter => filter.key === 'site').options(), [])

  const page = await queue.fetch({
    filters: { keyword: '甲站', site: '甲站', type: '数据异常', status: '待复核', data_impact: '无数据影响',
      dateRange: { start: '2026-12-10', end: '2026-12-10' } },
    stage: '', offset: 50, limit: 50
  })
  assert.deepEqual(requests, [{
    keyword: '甲站', site: '甲站', status: '待复核', event_type: '数据异常', data_impact: '无数据影响',
    date_from: '2026-12-10', date_to: '2026-12-10', stage: '', offset: 50, limit: 50
  }])
  assert.equal(page.total, 7)
  // 阶段数量补齐五个阶段
  assert.deepEqual(page.counts, { review: 5, blocked: 0, working: 2, queued: 0, done: 0 })
  assert.deepEqual(page.items.map(item => item.subjectId), ['EVT1', 'EVT2'])
  const [first, second] = page.items
  assert.equal(first.kind, 'smart_event')
  assert.equal(first.title, '甲站数据异常')
  assert.equal(first.site, '甲站')
  assert.equal(first.reviewId, 'review_1')
  assert.equal(first.occurredAt, '2026-12-10T10:00:00')
  assert.equal(queue.stageOf(first), 'review')
  assert.equal(queue.stageOf(second), 'working')
  assert.deepEqual(first.orderTypes, [{ value: 'InstrumentFault', label: '仪器故障报警' }])

  // 审核建议由等级决定，不再单列；按 AI 的数据影响结论筛
  assert.deepEqual(queue.filters.map(filter => filter.label), ['搜索', '站点', '事件类型', '事件状态', '关注', '数据影响', '完成日期'])
  assert.deepEqual(queue.filters.find(filter => filter.key === 'data_impact').options,
    { 有数据影响: '有数据影响', 无数据影响: '无数据影响', 待确认: '待确认' })
  assert.deepEqual(queue.filters.find(filter => filter.key === 'site').options().map(option => option.value), ['甲站', '乙站'])
  assert.deepEqual(queue.filters.find(filter => filter.key === 'type').options().map(option => option.label), ['数据异常'])
  assert.deepEqual(queue.filters.find(filter => filter.key === 'status').options().map(option => option.label), ['待复核', '已归档'])
  assert.deepEqual(queue.columns.map(column => column.label),
    ['站点', '事件', '事件类型', '数据影响', '建议等级', '事件状态', '更新时间'])
  const column = key => queue.columns.find(item => item.key === key)
  assert.equal(column('type').format(first), '数据异常')
  assert.equal(column('level').format(first), 'P1')
  assert.equal(column('impact').format(first), '无数据影响')
  assert.equal(column('impact').format({ row: smartRow({ ai_data_impact: '' }) }), '—')
  // 事件列是给审核员看的一句研判结论；还没出结论的行退回事件名
  assert.equal(column('title').format(first), smartRow().ai_summary)
  assert.equal(column('title').format({ row: smartRow({ ai_summary: '' }) }), '甲站数据异常')
  // AI 建议仍留在工作项上供排序，不再占一列
  assert.equal(column('decision'), undefined)
  assert.equal(first.decision, 'needs_action')
  // 事件状态列显示业务状态（待复核 / 待归档 / 待增量研判…），而不是阶段名
  assert.equal(column('stage').format(first), '待复核')
  assert.equal(column('stage').format(second), '待增量研判')
  assert.equal(column('occurredAt').format(first), '12-10 10:00')

  // 阶段筛选原样交给后端（空串 = 未结束，all = 全部）
  await queue.fetch({ filters: {}, stage: 'all', offset: 0, limit: 50 })
  assert.equal(requests.at(-1).stage, 'all')
})

test('智能事件队列对不合规的接口数据显式报错', async () => {
  await assert.rejects(
    createSmartEventReviewQueue(async () => ({ events: [] })).fetch({ filters: {}, stage: '', offset: 0, limit: 50 }),
    /智能事件队列数据格式不正确/
  )
  await assert.rejects(
    createSmartEventReviewQueue(async () => ({ events: [{ review_state: 'mystery' }], total: 1, counts: {} }))
      .fetch({ filters: {}, stage: '', offset: 0, limit: 50 }),
    /缺少 event_id/
  )
})

test('智能事件行操作：派单 / 归档按后端给出的可用性显示，详情常在，没有人工事件反馈', () => {
  assert.deepEqual(SMART_EVENT_ROW_ACTIONS.map(action => action.key), ['dispatch', 'archive', 'detail'])
  const [dispatch, archive, detail] = SMART_EVENT_ROW_ACTIONS
  // 事件反馈只由平台工单完结回流写入：队列不再提供人工入口，也不调用反馈接口
  const queueSource = read('jiangsuReviewWorkbenchQueue.js')
  assert.doesNotMatch(queueSource, /submitJiangsuSmartEventFeedback|\/feedback/)
  const closed = { subjectId: 'EVT9', row: smartRow({ actions: { dispatch: false, archive: false } }) }
  const dispatched = { subjectId: 'EVT3', row: smartRow({ event_status: '待反馈', actions: { dispatch: false, archive: true } }) }
  const rerunning = { subjectId: 'EVT4', row: smartRow({ review_state: 'rerunning', actions: { dispatch: true, archive: false } }) }
  const open = { subjectId: 'EVT1', row: smartRow() }
  for (const [item, expected] of [[open, [true, true]], [dispatched, [false, true]], [rerunning, [true, false]],
    [closed, [false, false]], [{ subjectId: 'X', row: {} }, [false, false]]]) {
    assert.deepEqual([dispatch.when(item), archive.when(item)], expected)
    // 详情没有 when：对任何行都显示
    assert.equal(detail.when, undefined)
  }
  assert.equal(detail.open, true)

  // 派单是系统预填的多字段表单；报警类型的选项取列表接口返回的平台类型目录
  assert.deepEqual(dispatch.fields.map(field => field.key), ['order_type', 'urgency_type', 'title', 'description'])
  const item = toSmartEventItem(smartRow(), [{ value: 'InstrumentFault', label: '仪器故障报警' }])
  assert.deepEqual(dispatch.fields.find(field => field.key === 'order_type').options(item), item.orderTypes)
  assert.equal(dispatch.fields.find(field => field.key === 'title').value(item), '甲站智能事件处置工单')
  assert.equal(dispatch.fields.find(field => field.key === 'description').value(item), '请根据事件证据完成现场核查与处置。')
  // 预填的报警类型不在平台类型目录里时，表单落到第一个选项
  const stale = toSmartEventItem(smartRow({ dispatch_draft: { ...smartRow().dispatch_draft, order_type: 'Legacy' } }),
    [{ value: 'FogCannon', label: '雾炮喷淋报警' }])
  assert.equal(initialActionValues(dispatch, stale).order_type, 'FogCannon')
  assert.equal(dispatch.fields.find(field => field.key === 'urgency_type').options.length, 3)

  // 派单表单打开后，若智能体修改了待派发草稿或事件已不可派单，提交前阻断旧预填
  const opened = openActionDraftToken(dispatch, item)
  assert.equal(blockedActionDraft(dispatch, item, opened, item), '')
  const changedDraft = {
    subjectId: 'EVT1',
    row: smartRow({ dispatch_draft: { ...smartRow().dispatch_draft, title: '智能体修改后的标题' } }),
  }
  assert.match(blockedActionDraft(dispatch, item, opened, changedDraft), /草稿已更新/)
  const closedDispatch = { subjectId: 'EVT1', row: smartRow({ actions: { dispatch: false, archive: true } }) }
  assert.match(blockedActionDraft(dispatch, item, opened, closedDispatch), /不可派单/)
  assert.match(blockedActionDraft(dispatch, item, opened, null), /无法核实/)

  // 归档需二次确认并把 AI 复核建议带进确认框，审核意见可空
  assert.match(archive.confirm(open), /确认归档/)
  assert.doesNotMatch(archive.confirm(open), /AI 复核建议/)
  const advised = { subjectId: 'EVT1', row: smartRow({ ai_advice: '建议确认为疑似仪器故障，按 P2 处置。\n小时值完整，仅采样压力偏低。' }) }
  assert.match(archive.confirm(advised), /AI 复核建议：建议确认为疑似仪器故障，按 P2 处置。/)
  assert.deepEqual(archive.fields.map(field => field.key), ['reason', 'rating', 'comment'])
  assert.equal(initialActionValues(archive, open).reason, '')
  assert.equal(archive.fields[0].options({row: {event_status: '已反馈'}})[1].value, '工单已处理')
  assert.equal(archive.fields[2].required, false)
})


test('工单队列对缺少工单号的接口数据显式报错', async () => {
  const queue = createWorkOrderReviewQueue(async () => ({ orders: [order({ working_order_code: '' })], total: 1 }))
  await assert.rejects(queue.fetch({ filters: {}, stage: '', offset: 0, limit: 50 }), /缺少工单号/)
})

test('两个场景的队列定义通过骨架校验', () => {
  const workOrder = createWorkOrderReviewQueue(async () => ({ orders: [], total: 0 }))
  const smartEvent = createSmartEventReviewQueue(async () => ({ events: [], total: 0, counts: {} }))
  for (const queue of [workOrder, smartEvent]) {
    assert.deepEqual(validateWorkbenchDefinition({ id: 'demo', title: '演示', queue, work: { component: {} } }), [])
  }
  // 操作列按按钮数量估宽
  assert.deepEqual(smartEvent.rowActions.map(action => action.label), ['派单', '归档', '详情'])
  assert.equal(actionsColumnWidth(smartEvent.rowActions), 44 + 44 + 44 + 12)
  assert.equal(actionsColumnWidth([{ label: '通过' }, { label: '不通过' }, { label: '详情' }]), 44 + 57 + 44 + 12)
})

test('审核建议与数据处置的文案和任务调度中心、审核卡片保持一致', () => {
  const literal = (source, name) => new Function(`return ${source.match(new RegExp(`\\b${name} = (\\{[^\\n]*\\})`))[1]}`)()
  const scheduler = read('..', 'coordinator', 'TaskSchedulerCenter.vue')
  assert.deepEqual(REVIEW_DECISION_LABELS, literal(scheduler, 'DECISION_LABELS'))
  assert.deepEqual(IMPACT_DECISION_LABELS, literal(scheduler, 'IMPACT_DECISION_LABELS'))
  const card = read('..', 'reviews', 'TaskReviewPanel.vue')
  assert.deepEqual(REVIEW_DECISION_LABELS, literal(card, 'decisions'))
  assert.deepEqual(IMPACT_DECISION_LABELS, literal(card, 'impactDecisions'))
  // 审核卡片的人工处理只剩流转动作，结论由后端按动作推导，卡片里不再选结论
  assert.doesNotMatch(card, /v-model="form\.decision"/)
  assert.doesNotMatch(card, /submit\('start_disposal'\)/)
})

test('时间筛选默认最近一周，进阶条件收进展开筛选', () => {
  const workOrder = createWorkOrderReviewQueue(async () => ({ orders: [], total: 0 }))
  const smartEvent = createSmartEventReviewQueue(async () => ({ events: [], total: 0, counts: {} }))
  for (const queue of [workOrder, smartEvent]) {
    const date = queue.filters.find(filter => filter.key === 'dateRange')
    const { start, end } = date.initial()
    // 含今天共 7 天：结束是今天，开始是往前 6 天
    const expectedEnd = new Date()
    const expectedStart = new Date()
    expectedStart.setDate(expectedEnd.getDate() - 6)
    assert.equal(start, localDay(expectedStart))
    assert.equal(end, localDay(expectedEnd))
    assert.equal((new Date(end) - new Date(start)) / 86400000, 6)
    // 日期范围留在第一行；搜索、站点、状态也是核心条件；进阶条件收进展开筛选
    for (const key of ['keyword', 'site', 'status', 'dateRange']) {
      assert.equal(queue.filters.find(filter => filter.key === key).advanced, undefined, key)
    }
  }
  assert.equal(workOrder.filters.find(filter => filter.key === 'decision').advanced, true)
  assert.equal(smartEvent.filters.find(filter => filter.key === 'data_impact').advanced, true)
  assert.equal(workOrder.filters.find(filter => filter.key === 'impact').advanced, true)
  assert.equal(smartEvent.filters.find(filter => filter.key === 'type').advanced, true)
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
  // 智能事件与故障工单同一套交互：队列页优先、行内处置，队列读工作台列表接口
  assert.match(smartEvent, /createSmartEventReviewQueue\(listJiangsuSmartEventWorkbench\)/)
  assert.match(smartEvent, /first: true/)
  assert.match(smartEvent, /refreshInterval: 15_000/)
  assert.doesNotMatch(smartEvent, /listTaskReviews|JiangsuWorkbenchReviewDecision/)
  assert.match(smartEvent, /component: JiangsuWorkbenchSmartEventSurface/)
})

test('主工作面用定位命令嵌入现有详情视图，不带列表操作', () => {
  const workOrder = read('JiangsuWorkbenchFaultWorkOrderSurface.vue')
  assert.match(workOrder, /:workspace-command="command"/)
  assert.match(workOrder, /working_order_code: props\.item\.subjectId/)
  const smartEvent = read('JiangsuWorkbenchSmartEventSurface.vue')
  assert.match(smartEvent, /:event-id="item\.subjectId"/)
  assert.match(smartEvent, /:item="item"/)
  assert.match(workOrder, /:show-list-actions="false"/)
  assert.match(workOrder, /feedback-enabled/)
  assert.doesNotMatch(workOrder, /feedback-saved/)
})

test('智能事件完整意见只展示一段话研判意见，不再堆叠过程分析区块', () => {
  // 完整意见从面板弹窗移到时间线卡片顶部（原协作条位置）直接展示
  const timeline = read('JiangsuSmartEventTimeline.vue')
  const template = timeline.slice(0, timeline.indexOf('<script setup>'))
  assert.match(template, /aria-label="完整意见"/)
  assert.match(template, /<MarkdownRenderer v-if="opinionText" class="sev-opinion-body" :content="opinionText" :streaming="false" \/>/)
  assert.match(timeline, /return opinion\.comment \|\| opinion\.summary \|\| ''/)
  for (const section of ['研判结论', '人工复核建议', '等级依据', '数据分析', '处置建议',
    '核验记录', '历史对照', '连续性判断', '其他说明', '研判轮次记录']) {
    assert.doesNotMatch(template, new RegExp(section))
  }
  // 面板不再有「完整意见」按钮与弹窗
  const panel = read('JiangsuSmartEventReviewPanel.vue')
  assert.doesNotMatch(panel, /完整意见|sep-dialog|openOpinion|sep-suggestion/)
})

test('智能事件工作台面板撑满工作区高度，左右两栏不随内容缩短', () => {
  // .wb-work 是块级容器，面板需要 height: 100% 才能让两栏与内部滚动区铺满
  const panel = read('JiangsuSmartEventReviewPanel.vue')
  const panelBlock = panel.slice(panel.indexOf('.sep-panel {'), panel.indexOf('.sep-panel.is-dragging'))
  assert.match(panelBlock, /height:\s*100%/)
  assert.match(panel, /\.sep-panes\s*\{[^}]*flex:\s*1/)
  assert.match(panel, /\.sep-pane-scroll\s*\{[^}]*overflow-y:\s*auto/)
  const timeline = read('JiangsuSmartEventTimeline.vue')
  const timelineBlock = timeline.slice(timeline.indexOf('.sev-timeline {'), timeline.indexOf('.sev-tools'))
  assert.match(timelineBlock, /flex:\s*1 1 0%/)
})

test('两个场景都在队列操作列处置，不再有决策栏', () => {
  // 故障工单的通过/不通过、智能事件的派单/归档都在队列操作列
  const workOrder = read('jiangsuFaultWorkOrderReviewWorkbench.js')
  assert.doesNotMatch(workOrder, /decision:/)
  assert.match(workOrder, /first: true/)
  const smartEvent = read('jiangsuSmartEventWorkbench.js')
  assert.doesNotMatch(smartEvent, /decision:/)
  assert.match(smartEvent, /first: true/)
  // 通用决策栏组件已无场景使用，不再保留
  assert.equal(fs.existsSync(path.join(import.meta.dirname, 'JiangsuWorkbenchReviewDecision.vue')), false)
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


test('需介入只收失败项，计数在工单分页前计算，事件走服务端筛选', async () => {
  const orders = ['rerun_running', 'rerun_failed', 'passed', 'rerun_queued'].map((review_state, index) =>
    order({ working_order_code: 'W' + index, review_state }))
  const queue = createWorkOrderReviewQueue(async () => ({ orders, total: orders.length }))
  const query = { filters: { attention: 'blocked' }, offset: 0, limit: 1 }
  const result = await queue.fetch(query)
  assert.equal(result.total, 1)
  assert.equal(result.counts.attention, 1)
  assert.equal(result.items[0].subjectId, 'W1')
  const events = createSmartEventReviewQueue(async params => {
    assert.equal(params.stage, 'attention')
    return { events: [], counts: {}, total: 0, attention_count: 0 }
  })
  assert.equal((await events.fetch(query)).counts.attention, 0)
})


test('工单/事件动作把 AI 预填绑定到打开时的审核版本（含队列刷新重解析）', () => {
  const orderAction = WORK_ORDER_ROW_ACTIONS.find(action => action.key === 'fail')
  // 事件没有人工反馈入口：工作台对话的 AI 草稿带入归档的审核意见
  const eventAction = SMART_EVENT_ROW_ACTIONS.find(action => action.key === 'archive')
  for (const action of [orderAction, eventAction]) {
    assert.equal(typeof action.draftToken, 'function')
    assert.equal(typeof action.draftBlocked, 'function')
  }

  const orderItem = {
    subjectId: 'FA-1',
    review: { working_order_code: 'FA-1', review_id: 'review-FA-1', review_version: 1,
      review_state: 'awaiting_review' }
  }
  const eventItem = { subjectId: 'EVT-2', reviewId: 'review_EVT-2',
    row: { review_id: 'review_EVT-2', review_version: 1, actions: { archive: true } } }

  // 打开时无 AI 预填：纯人工表单不绑定、不误拦（即便当前对象暂不可解析）。
  assert.equal(reviewDraftToken(orderItem, ''), null)
  assert.equal(reviewDraftBlocked(orderItem, null, null), '')
  // 打开时有预填：同一当前对象且版本一致放行。
  const token = reviewDraftToken(orderItem, 'V1_AI')
  assert.equal(token, '1')
  assert.equal(reviewDraftBlocked(orderItem, token, orderItem), '')
  assert.equal(reviewDraftBlocked(eventItem, reviewDraftToken(eventItem, 'V1'), eventItem), '')
  // 队列刷新替换实例后：旧表单按当前对象重解析，版本变化/审核 ID 变化/不可办理均阻断。
  const orderV2 = {
    subjectId: 'FA-1',
    review: { working_order_code: 'FA-1', review_id: 'review-FA-1', review_version: 2,
      review_state: 'awaiting_review' }
  }
  assert.match(reviewDraftBlocked(orderItem, token, orderV2), /刷新/)
  const eventV2 = { subjectId: 'EVT-2', reviewId: 'review_EVT-2',
    row: { review_id: 'review_EVT-2', review_version: 2, actions: { archive: true } } }
  assert.match(reviewDraftBlocked(eventItem, reviewDraftToken(eventItem, 'V1'), eventV2), /刷新/)
  // 当前版本已不可归档（如增量研判中）：旧 AI 草稿不能随归档提交
  const eventBusy = { subjectId: 'EVT-2', reviewId: 'review_EVT-2',
    row: { review_id: 'review_EVT-2', review_version: 1, actions: { dispatch: true, archive: false } } }
  assert.match(reviewDraftBlocked(eventItem, reviewDraftToken(eventItem, 'V1'), eventBusy), /刷新/)
  const reId = { ...orderV2, review: { ...orderV2.review, review_id: 'review-other' } }
  assert.match(reviewDraftBlocked(orderItem, token, reId), /刷新/)
  const archived = { ...orderV2, review: { ...orderV2.review, review_state: 'archived' } }
  assert.match(reviewDraftBlocked(orderItem, token, archived), /刷新/)
  // 目标已移出队列（无法解析）同样阻断。
  assert.match(reviewDraftBlocked(orderItem, token, null), /刷新/)
  // 刷新后重新打开的有效表单（v2 新草稿）正常放行。
  assert.equal(reviewDraftBlocked(orderV2, reviewDraftToken(orderV2, 'V2_AI'), orderV2), '')
})

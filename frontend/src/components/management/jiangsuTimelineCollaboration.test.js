import test from 'node:test'
import assert from 'node:assert/strict'
import { effectScope, reactive, ref } from 'vue'
import { planView, reviewDraft, reportReview, useTimelineCollaboration } from './jiangsuTimelineCollaboration.js'
import { surfaceFor } from '../workbench/workbenchSurface.js'

const nodes = [{ id: 'fix', title: '维修', at: 3600000 }, { id: 'recovered', title: '恢复', at: 7200000 }]
const range = { start: 0, end: 14400000 }

test('时间窗不越界，对比节点前后各留一小时', () => {
  assert.deepEqual(planView(nodes, range, { nodes: ['fix', 'recovered'], note: '' }).zoom,
    { start: 0, end: 10800000 })
  assert.ok(planView(nodes, range, { nodes: ['missing'], note: '' }).error)
  assert.ok(planView(nodes, range, { nodes: [], window: [-1, 12], note: '' }).error)
})

test('草稿由人带入，改选、换版和停止跟随能阻止过期指令', async () => {
  const scope = effectScope()
  const wb = reactive({ position: 1, currentItem: { subjectId: 'A', reviewId: 'r',
    review: { review_version: 1, review_state: 'awaiting_review' } } })
  const timeline = { events: ref(nodes), range: ref(range), viewRange: ref(range), zoomChoice: ref(null), showEvents: ref(false) }
  const c = scope.run(() => useTimelineCollaboration(timeline, wb))
  const binding = surfaceFor(wb).value
  const cmd = { ...binding.snapshot(), request: '1', subject: 'A', nodes: ['fix'], window: null, note: '草稿' }
  const applied = await binding.apply(cmd)
  assert.equal(applied.status, 'applied')
  assert.deepEqual(applied.nodes, ['fix'])
  assert.equal(applied.note_shown, true)
  assert.equal(applied.instance, binding.snapshot().instance)
  assert.equal(reviewDraft(wb.currentItem), '')
  c.carry()
  assert.equal(reviewDraft(wb.currentItem), '草稿')
  // 同版本正常确认：草稿带入业务表单。
  reportReview(wb.currentItem, '已提交反馈')
  assert.match(binding.snapshot().receipt, /已提交反馈/)
  c.note.value = '草稿'
  c.carry()
  c.human({ nodes: [nodes[1]] })
  assert.equal(reviewDraft(wb.currentItem), '')
  const stale = await binding.apply({ ...cmd, request: '2' })
  assert.equal(stale.status, 'stale')
  assert.match(binding.snapshot().receipt, /变更/)
  assert.match(binding.snapshot().selection, /恢复/)
  c.toggle()
  const rejected = await binding.apply({ ...cmd, request: '3' })
  assert.equal(rejected.status, 'rejected')
  assert.match(binding.snapshot().receipt, /接管/)
  c.toggle()
  const next = { ...cmd, revision: binding.snapshot().revision, request: '4' }
  wb.currentItem.review.review_version++
  const staleVersion = await binding.apply(next)
  assert.equal(staleVersion.status, 'stale')
  assert.match(binding.snapshot().receipt, /变更/)
  // 改选已放弃草稿（lastDraft 清空）：人工直接反馈只更新回执，不误报失败。
  reportReview(wb.currentItem, '已提交反馈')
  assert.equal(c.outcome.value, '已提交反馈')
  wb.position = 0
  assert.equal(binding.snapshot().following, false)
  scope.stop()
  assert.equal(surfaceFor(wb).value, null)
})


test('旧审核版本的草稿不能带入；刷新到有效版本后可恢复', async () => {
  const scope = effectScope()
  const wb = reactive({ position: 1, currentItem: { subjectId: 'A', reviewId: 'r',
    review: { review_version: 1, review_state: 'awaiting_review' } } })
  const timeline = { events: ref(nodes), range: ref(range), viewRange: ref(range), zoomChoice: ref(null), showEvents: ref(false) }
  const c = scope.run(() => useTimelineCollaboration(timeline, wb))
  const binding = surfaceFor(wb).value
  const cmd = { ...binding.snapshot(), request: 'carry-1', subject: 'A', nodes: ['fix'], window: null, note: '旧版草稿' }
  await binding.apply(cmd)
  c.carry()
  const staleDraft = reviewDraft(wb.currentItem)
  assert.equal(staleDraft, '旧版草稿')

  // 服务端刷新到 v2（同一审核 ID）：页面版本变化后旧草稿被清空。
  wb.currentItem.review.review_version = 2
  assert.equal(reviewDraft(wb.currentItem), '')
  // 用旧文本强行确认：必须拒绝并提示刷新，不得落入业务表单。
  reportReview(wb.currentItem, staleDraft)
  assert.match(binding.snapshot().receipt, /版本已变化|草稿未带入/)
  assert.match(c.outcome.value, /草稿未带入|版本已变化/)

  // 刷新后（v2）必须收到新命令才能带入新意见（不得手动复活旧文本）。
  await binding.apply({ ...binding.snapshot(), request: 'carry-v2', subject: 'A',
    nodes: ['fix'], window: null, note: '新版草稿' })
  c.carry()
  assert.equal(reviewDraft(wb.currentItem), '新版草稿')
  reportReview(wb.currentItem, '已提交反馈')
  assert.equal(c.outcome.value, '已提交反馈')
  scope.stop()
})


// ---- 第三轮复核 #1：页面未刷新窗口内的过期结果消费 ----

import { deliverSurfaceResult } from '../workbench/workbenchSurface.js'

function _collab(subject = 'A', reviewVersion = 1, reviewState = 'awaiting_review') {
  const scope = effectScope()
  const wb = reactive({ position: 1, currentItem: { subjectId: subject, reviewId: 'r',
    review: { review_version: reviewVersion, review_state: reviewState } } })
  const timeline = { events: ref(nodes), range: ref(range), viewRange: ref(range),
    zoomChoice: ref(null), showEvents: ref(false) }
  const c = scope.run(() => useTimelineCollaboration(timeline, wb))
  return { scope, wb, c, binding: surfaceFor(wb).value }
}

function _staleToolResult(subject, extra = {}) {
  return { type: 'tool_result', data: { tool_name: 'jiangsu_fetch_work_order_review_context',
    result: { success: true, data: { working_order_code: subject, refresh_required: true,
      page_version: 1, current_version: 2, ...extra } } } }
}

test('页面未刷新时收到过期业务结果：清除已带入草稿并禁止继续带入（工单）', async () => {
  const { scope, wb, c, binding } = _collab('A')
  await binding.apply({ ...binding.snapshot(), request: 'v1', subject: 'A',
    nodes: ['fix'], window: null, note: '旧版草稿' })
  c.carry()
  assert.equal(reviewDraft(wb.currentItem), '旧版草稿')

  await deliverSurfaceResult(binding, _staleToolResult('A'))

  // 旧 AI 草稿立即清除并移入只读“上一版草稿”；禁止继续带入并提示刷新。
  assert.equal(reviewDraft(wb.currentItem), '')
  assert.equal(c.note.value, '')
  assert.equal(c.previous.value, '旧版草稿')
  c.carry()
  assert.equal(reviewDraft(wb.currentItem), '')
  assert.match(binding.snapshot().receipt, /刷新/)
  assert.equal(c.action.value, '')

  // 刷新到有效版本（v2）后恢复可带入能力，但旧 AI 文本不得重新带入。
  wb.currentItem.review.review_version = 2
  assert.equal(c.action.value, '不通过原因')
  c.carry()
  assert.equal(reviewDraft(wb.currentItem), '')
  scope.stop()
})

test('事件工作台同样消费过期结果，迟到结果不锁住其他对象', async () => {
  const { scope, wb, c, binding } = _collab('EVT-2', 1)
  await binding.apply({ ...binding.snapshot(), request: 'evt-v1', subject: 'EVT-2',
    nodes: ['fix'], window: null, note: '事件旧草稿' })
  c.carry()
  assert.equal(reviewDraft(wb.currentItem), '事件旧草稿')

  // 迟到的另一个对象结果：不得锁住当前对象。
  await deliverSurfaceResult(binding, { type: 'tool_result', data: {
    tool_name: 'jiangsu_fetch_event_judgment',
    result: { success: true, data: { judgment: { event_id: 'EVT-1' },
      refresh_required: true, page_version: 1, current_version: 2 } } } })
  assert.equal(reviewDraft(wb.currentItem), '事件旧草稿')
  assert.equal(c.action.value, '不通过原因')

  // 当前对象的过期结果：清除并暂停。
  await deliverSurfaceResult(binding, { type: 'tool_result', data: {
    tool_name: 'jiangsu_fetch_event_judgment',
    result: { success: true, data: { judgment: { event_id: 'EVT-2' },
      refresh_required: true, page_version: 1, current_version: 2 } } } })
  assert.equal(reviewDraft(wb.currentItem), '')
  c.carry()
  assert.equal(reviewDraft(wb.currentItem), '')
  scope.stop()
})

test('无草稿时人工通过/反馈回执不得误报失败', () => {
  // 人工直接通过（未使用草稿）：业务成功后 reportReview 只更新回执。
  const first = _collab('A')
  reportReview(first.wb.currentItem, '已提交通过')
  assert.equal(first.c.outcome.value, '已提交通过')
  first.scope.stop()
  // 人工反馈同理（各自独立的详情实例）。
  const second = _collab('A')
  reportReview(second.wb.currentItem, '已提交反馈')
  assert.equal(second.c.outcome.value, '已提交反馈')
  second.scope.stop()
})


// ---- 第四轮复核：旧版 AI 草稿不得跨版本重新带入（两台） ----

const _CASES = [
  { name: '工单', subject: 'FA-1' },
  { name: '事件', subject: 'EVT-2' },
]

test('直接换版：旧 AI 草稿移入上一版区域，刷新后不可重新带入', async () => {
  for (const { name, subject } of _CASES) {
    const { scope, wb, c, binding } = _collab(subject, 1)
    await binding.apply({ ...binding.snapshot(), request: `${subject}-v1`, subject,
      nodes: ['fix'], window: null, note: 'V1_AI' })
    c.carry()
    assert.equal(reviewDraft(wb.currentItem), 'V1_AI', name)

    // 直接换版（无新命令）：旧 AI 文本移入只读上一版，带入为空。
    wb.currentItem.review.review_version = 2
    assert.equal(c.note.value, '', name)
    assert.equal(c.previous.value, 'V1_AI', name)
    c.carry()
    assert.equal(reviewDraft(wb.currentItem), '', name)
    scope.stop()
  }
})

test('收到过期通知后刷新：旧文本只留在上一版，v2 新命令才可带入', async () => {
  for (const { name, subject } of _CASES) {
    const { scope, wb, c, binding } = _collab(subject, 1)
    await binding.apply({ ...binding.snapshot(), request: `${subject}-v1`, subject,
      nodes: ['fix'], window: null, note: 'V1_AI' })
    c.carry()
    await deliverSurfaceResult(binding, { type: 'tool_result', data: {
      tool_name: 'jiangsu_fetch_work_order_review_context',
      result: { success: true, data: { working_order_code: subject,
        refresh_required: true, page_version: 1, current_version: 2 } } } })
    assert.equal(reviewDraft(wb.currentItem), '', name)

    wb.currentItem.review.review_version = 2
    c.carry()
    assert.equal(reviewDraft(wb.currentItem), '', name)
    assert.equal(c.previous.value, 'V1_AI', name)

    // 仅 v2 新命令允许带入新意见。
    await binding.apply({ ...binding.snapshot(), request: `${subject}-v2`, subject,
      nodes: ['fix'], window: null, note: 'V2_AI' })
    c.carry()
    assert.equal(reviewDraft(wb.currentItem), 'V2_AI', name)
    scope.stop()
  }
})

test('旧命令迟到：版本已 v2 时 v1 命令不落地、不可带入', async () => {
  for (const { name, subject } of _CASES) {
    const { scope, wb, c, binding } = _collab(subject, 1)
    const late = { ...binding.snapshot(), request: `${subject}-late`, subject,
      nodes: ['fix'], window: null, note: 'V1_AI' }
    // 页面先刷新到 v2，再把 v1 命令送达。
    wb.currentItem.review.review_version = 2
    const result = await binding.apply(late)
    assert.equal(result.status, 'stale', name)
    assert.equal(c.note.value, '', name)
    assert.equal(reviewDraft(wb.currentItem), '', name)
    c.carry()
    assert.equal(reviewDraft(wb.currentItem), '', name)
    scope.stop()
  }
})

test('人工直接办理（无 AI 草稿）不受版本绑定影响', () => {
  for (const { name, subject } of _CASES) {
    const { scope, wb, c, binding } = _collab(subject, 1)
    // 未带入任何 AI 草稿时，人工通过/反馈回执正常。
    reportReview(wb.currentItem, '已提交反馈')
    assert.equal(c.outcome.value, '已提交反馈', name)
    // 换版后的人工办理同样正常。
    wb.currentItem.review.review_version = 2
    reportReview(wb.currentItem, '已提交通过')
    assert.equal(c.outcome.value, '已提交通过', name)
    scope.stop()
  }
})

test('事件行没有人工反馈入口：AI 草稿带入归档意见，仅在可归档时提供', () => {
  const scope = effectScope()
  // 智能事件队列行把审核版本与可办理动作放在 row 上，没有 review
  const wb = reactive({ position: 1, currentItem: { subjectId: 'EVT-3', reviewId: 'r',
    row: { review_version: 1, actions: { dispatch: true, archive: true } } } })
  const timeline = { events: ref(nodes), range: ref(range), viewRange: ref(range), zoomChoice: ref(null), showEvents: ref(false) }
  const c = scope.run(() => useTimelineCollaboration(timeline, wb))
  assert.equal(c.action.value, '归档意见')
  // 增量研判中等情形不可归档：没有带入入口
  wb.currentItem.row.actions = { dispatch: true, archive: false }
  assert.equal(c.action.value, '')
  wb.currentItem.row.actions = { dispatch: true, archive: true }
  assert.equal(c.action.value, '归档意见')
  scope.stop()
})

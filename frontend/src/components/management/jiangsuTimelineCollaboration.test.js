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
  // 版本变化后旧草稿已失效：确认被拒绝并提示刷新。
  reportReview(wb.currentItem, '已提交反馈')
  assert.doesNotMatch(binding.snapshot().receipt, /已提交反馈/)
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

  // 刷新后（v2）重新带入并确认：恢复可用。
  c.note.value = '新版草稿'
  c.carry()
  assert.equal(reviewDraft(wb.currentItem), '新版草稿')
  reportReview(wb.currentItem, '已提交反馈')
  assert.equal(c.outcome.value, '已提交反馈')
  scope.stop()
})

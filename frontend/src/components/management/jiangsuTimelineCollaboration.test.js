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
  reportReview(wb.currentItem, '已提交反馈')
  assert.match(binding.snapshot().receipt, /已提交反馈/)
  wb.position = 0
  assert.equal(binding.snapshot().following, false)
  scope.stop()
  assert.equal(surfaceFor(wb).value, null)
})

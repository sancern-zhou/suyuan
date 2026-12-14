import test from 'node:test'
import assert from 'node:assert/strict'

import {
  QUEUE_TARGET_CHANGED_TEXT,
  queueTargetChangeNotice,
  resolveDequeuedSend
} from './steeringQueueFlow.js'

const ORDER_MODE = 'jiangsu_work_order_review_chat'
const EVENT_MODE = 'jiangsu_smart_event_chat'

const item = (overrides = {}) => ({
  query: '补充',
  clientMessageId: 'queued_1',
  options: {
    agentMode: ORDER_MODE,
    workItem: {
      workbench_id: 'jiangsu-fault-work-order-review',
      kind: 'fault_work_order',
      subject_id: 'FA-1',
      review_id: 'review-FA-1',
      view: { instance: 'a'.repeat(32), revision: 3, version: 'review-FA-1:2:awaiting_review' }
    },
    ...overrides
  }
})

const current = item().options.workItem

test('same target sends with the stored mode', () => {
  const plan = resolveDequeuedSend(item(), current, EVENT_MODE)
  assert.deepEqual(plan, { action: 'send', reason: null, mode: ORDER_MODE })
})

test('switched object, review or stale selection pauses without sending', () => {
  for (const [stored, reason] of [
    [{ ...current, subject_id: 'FA-9' }, 'subject_changed'],
    [{ ...current, review_id: 'review-old' }, 'review_changed'],
    [{ ...current, view: { ...current.view, revision: 2 } }, 'selection_stale'],
    [{ ...current, view: { ...current.view, version: 'review-FA-1:1:awaiting_review' } }, 'review_version_changed']
  ]) {
    const plan = resolveDequeuedSend(item({ workItem: stored }), current, ORDER_MODE)
    assert.equal(plan.action, 'pause', reason)
    assert.equal(plan.reason, reason)
  }
})

test('missing snapshot or missing current item never blocks ordinary modes', () => {
  assert.equal(resolveDequeuedSend(item({ workItem: null }), current, ORDER_MODE).action, 'send')
  assert.equal(resolveDequeuedSend(item(), null, ORDER_MODE).action, 'send')
  assert.equal(
    resolveDequeuedSend({ options: { agentMode: EVENT_MODE } }, null, ORDER_MODE).mode,
    EVENT_MODE
  )
})

test('pause notice carries the shared wording and reason', () => {
  const notice = queueTargetChangeNotice('subject_changed', '2026-12-14T00:00:00Z')
  assert.equal(notice.type, 'error')
  assert.equal(notice.content, QUEUE_TARGET_CHANGED_TEXT)
  assert.equal(notice.data.source, 'queue_conflict')
  assert.equal(notice.data.reason, 'subject_changed')
})

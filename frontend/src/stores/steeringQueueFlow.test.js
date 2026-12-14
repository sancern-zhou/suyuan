import test from 'node:test'
import assert from 'node:assert/strict'

import {
  QUEUE_TARGET_CHANGED_TEXT,
  queueTargetChangeNotice,
  resolveDequeuedSend
} from './steeringQueueFlow.js'

const ORDER_MODE = 'jiangsu_work_order_review_chat'
const EVENT_MODE = 'jiangsu_smart_event_chat'
const WORKBENCH_MODES = [ORDER_MODE, EVENT_MODE]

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

test('workbench modes pause when the snapshot or current target is missing', () => {
  // 项目声明的工作台模式：缺提交快照或缺当前目标 → 暂停，零请求。
  for (const mode of [ORDER_MODE, EVENT_MODE]) {
    const missingSnapshot = resolveDequeuedSend(
      item({ agentMode: mode, workItem: null }), current, mode, WORKBENCH_MODES
    )
    assert.equal(missingSnapshot.action, 'pause', mode)
    assert.equal(missingSnapshot.reason, 'target_unverified')
    assert.equal(missingSnapshot.mode, mode)
    const missingCurrent = resolveDequeuedSend(
      item({ agentMode: mode }), null, mode, WORKBENCH_MODES
    )
    assert.equal(missingCurrent.action, 'pause', mode)
    assert.equal(missingCurrent.reason, 'target_unverified')
  }
  // 普通助手无工作项仍兼容发送（不硬编码江苏名称）。
  assert.equal(
    resolveDequeuedSend(item({ agentMode: 'assistant', workItem: null }), null, 'assistant', WORKBENCH_MODES).action,
    'send'
  )
  assert.equal(
    resolveDequeuedSend({ options: { agentMode: EVENT_MODE } }, current, ORDER_MODE, WORKBENCH_MODES).mode,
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


test('deferred recovery without input_id cannot bypass the missing-target pause', () => {
  // 断线恢复或丢失 input_id 时 workItem 为 null：工作台模式必须暂停而非发送。
  const recovered = { query: '恢复的补充', clientMessageId: 'queued_deferred_1',
    options: { agentMode: ORDER_MODE, workItem: null } }
  const plan = resolveDequeuedSend(recovered, current, ORDER_MODE, WORKBENCH_MODES)
  assert.equal(plan.action, 'pause')
  assert.equal(plan.reason, 'target_unverified')

  // 页面关闭后浮窗未登记当前工作项（undefined）同样暂停。
  const closed = resolveDequeuedSend(item(), undefined, ORDER_MODE, WORKBENCH_MODES)
  assert.equal(closed.action, 'pause')
  assert.equal(closed.reason, 'target_unverified')
})

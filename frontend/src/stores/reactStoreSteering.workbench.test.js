import test from 'node:test'
import assert from 'node:assert/strict'

import { buildAnalyzeRequestBody } from '../services/reactRequestBody.js'
import {
  addPendingSteeringInput,
  applyPendingSteeringInputs,
  fallbackSteeringInputToQueue,
  pickQueuedSendMode,
  promoteUnappliedSteeringInputsToQueue,
  steeringWorkItemConflict
} from './reactStoreSteering.js'

const ORDER_MODE = 'jiangsu_work_order_review_chat'
const EVENT_MODE = 'jiangsu_smart_event_chat'

const workItem = (overrides = {}) => ({
  workbench_id: 'jiangsu-fault-work-order-review',
  kind: 'fault_work_order',
  subject_id: 'FA-1',
  review_id: 'review-FA-1',
  view: { instance: 'a'.repeat(32), revision: 3, version: 'review-FA-1:2:awaiting_review' },
  ...overrides
})

test('steering snapshot keeps the work item from submission time', () => {
  const state = { pendingSteeringInputs: [], pendingUserInputs: [], messages: [] }
  const snapshot = workItem()
  addPendingSteeringInput(state, '现场正在洒水', '2026-12-14T00:00:00Z', snapshot)

  assert.equal(state.pendingSteeringInputs[0].workItem, snapshot)
})

test('queue fallback keeps agentMode and workItem instead of forcing assistant', () => {
  const state = { pendingSteeringInputs: [], pendingUserInputs: [], messages: [] }
  const snapshot = workItem()
  const id = addPendingSteeringInput(state, '运行中补充', '2026-12-14T00:00:00Z', snapshot)

  // 后端拒投（accepted=false）→ 回退队列：必须保留提交时的模式与目标。
  fallbackSteeringInputToQueue(state, '运行中补充', id, '2026-12-14T00:00:01Z', {
    agentMode: ORDER_MODE,
    workItem: snapshot
  })

  const queued = state.pendingUserInputs.at(-1)
  assert.equal(queued.options.agentMode, ORDER_MODE)
  assert.deepEqual(queued.options.workItem, snapshot)
  assert.deepEqual(buildAnalyzeRequestBody('运行中补充', {
    sessionId: 's', agentMode: queued.options.agentMode, workItem: queued.options.workItem
  }).work_item, JSON.parse(JSON.stringify(snapshot)))
})

test('completion promotion keeps workItem and mode for every unapplied input', () => {
  const state = { pendingSteeringInputs: [], pendingUserInputs: [], messages: [] }
  addPendingSteeringInput(state, '第一条', '2026-12-14T00:00:00Z', workItem())
  addPendingSteeringInput(state, '第二条', '2026-12-14T00:00:01Z', workItem({ subject_id: 'FA-2' }))

  const promoted = promoteUnappliedSteeringInputsToQueue(state, { agentMode: ORDER_MODE })

  assert.equal(promoted, 2)
  assert.deepEqual(
    state.pendingUserInputs.map(item => ({
      mode: item.options.agentMode,
      subject: item.options.workItem?.subject_id
    })),
    [
      { mode: ORDER_MODE, subject: 'FA-1' },
      { mode: ORDER_MODE, subject: 'FA-2' }
    ]
  )
})

test('steering conflicts are detected against the current work item', () => {
  const current = workItem()
  assert.equal(steeringWorkItemConflict(workItem(), current), null)
  assert.equal(steeringWorkItemConflict(workItem({ subject_id: 'FA-9' }), current), 'subject_changed')
  assert.equal(steeringWorkItemConflict(workItem({ review_id: 'review-old' }), current), 'review_changed')
  assert.equal(
    steeringWorkItemConflict(
      workItem({ view: { ...current.view, version: 'review-FA-1:1:awaiting_review' } }),
      current
    ),
    'review_version_changed'
  )
  assert.equal(
    steeringWorkItemConflict(
      workItem({ view: { ...current.view, revision: 2 } }),
      current
    ),
    'selection_stale'
  )
  // 没有目标快照或当前工作项时不校验（普通模式行为不变）。
  assert.equal(steeringWorkItemConflict(null, current), null)
  assert.equal(steeringWorkItemConflict(workItem(), null), null)
  assert.equal(steeringWorkItemConflict({ subject_id: 'FA-1' }, current), null)
})

test('queued items are never sent under another mode', () => {
  const queued = { options: { agentMode: EVENT_MODE } }
  assert.equal(pickQueuedSendMode(queued, ORDER_MODE), EVENT_MODE)
  assert.equal(pickQueuedSendMode({}, ORDER_MODE), ORDER_MODE)
})

test('applied steering inputs keep the snapshot available for rejects', () => {
  const state = { pendingSteeringInputs: [], pendingUserInputs: [], messages: [] }
  const id = addPendingSteeringInput(state, '补充', '2026-12-14T00:00:00Z', workItem())
  applyPendingSteeringInputs(state, ['补充'], '2026-12-14T00:00:02Z', [id])
  // 拒投后的气泡要在消息上可追溯（rejectPendingSteeringInputs 按消息定位）。
  assert.equal(state.messages.at(-1).steeringInputId, id)
})

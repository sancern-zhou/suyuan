import test from 'node:test'
import assert from 'node:assert/strict'

import {
  acknowledgeQueuedInput,
  enqueueUserInput,
  isQueuePaused,
  pauseQueuedInputs,
  peekNextQueuedInput,
  queueIncomingBehindPendingAndTakeNext,
  removeQueuedInput,
  reorderQueuedInput,
  resumeQueuedInputs,
  takeNextQueuedInput,
  updateQueuedInputText
} from './reactStoreQueue.js'


test('keeps repeated text as distinct FIFO queue entries', () => {
  const state = { pendingUserInputs: [], messages: [] }
  enqueueUserInput(state, { query: '重复' })
  enqueueUserInput(state, { query: '重复' })

  const first = takeNextQueuedInput(state)
  const second = takeNextQueuedInput(state)

  assert.equal(first.query, '重复')
  assert.equal(second.query, '重复')
  assert.notEqual(first.clientMessageId, second.clientMessageId)
  assert.equal(takeNextQueuedInput(state), null)
})


test('preserves structured selection options when dequeuing', () => {
  const state = { pendingUserInputs: [], messages: [] }
  enqueueUserInput(state, {
    query: '',
    options: {
      skillIds: ['skill-1'],
      activeContexts: [{ type: 'skill', id: 'skill-1' }],
      contextRefs: ['file-1']
    }
  })

  const next = takeNextQueuedInput(state)

  assert.deepEqual(next.options.skillIds, ['skill-1'])
  assert.deepEqual(next.options.activeContexts, [{ type: 'skill', id: 'skill-1' }])
  assert.deepEqual(next.options.contextRefs, ['file-1'])
  assert.equal(next.options.queuedAlreadyShown, true)
})


test('puts a new explicit send behind a stranded queue and resumes the oldest item', () => {
  const state = { pendingUserInputs: [], messages: [] }
  enqueueUserInput(state, { query: '旧排队输入' })

  const next = queueIncomingBehindPendingAndTakeNext(state, {
    query: '新输入',
    options: { agentMode: 'assistant' }
  })

  assert.equal(next.query, '旧排队输入')
  assert.deepEqual(state.pendingUserInputs.map(item => item.query), ['旧排队输入', '新输入'])
  assert.deepEqual(state.messages.map(message => message.content), ['旧排队输入', '新输入'])

  assert.equal(acknowledgeQueuedInput(state, next.clientMessageId)?.query, '旧排队输入')
  assert.deepEqual(state.pendingUserInputs.map(item => item.query), ['新输入'])
})


test('does not enqueue an idle send when there is no stranded input', () => {
  const state = { pendingUserInputs: [], messages: [] }

  const next = queueIncomingBehindPendingAndTakeNext(state, { query: '直接发送' })

  assert.equal(next, null)
  assert.equal(state.pendingUserInputs.length, 0)
  assert.equal(state.messages.length, 0)
})


test('peeks without losing a queued turn and acknowledges only the matching id', () => {
  const state = { pendingUserInputs: [], messages: [] }
  enqueueUserInput(state, { query: '第一条' })
  enqueueUserInput(state, { query: '第二条' })

  const first = peekNextQueuedInput(state)

  assert.equal(first.query, '第一条')
  assert.equal(state.pendingUserInputs.length, 2)
  assert.equal(acknowledgeQueuedInput(state, first.clientMessageId)?.query, '第一条')
  assert.deepEqual(state.pendingUserInputs.map(item => item.query), ['第二条'])
})


test('queued input shows a queued bubble and keeps its timestamp', () => {
  const state = { pendingUserInputs: [], messages: [] }
  enqueueUserInput(state, { query: '排队项' })

  assert.equal(state.messages[0].queued, true)
  assert.ok(state.pendingUserInputs[0].queuedAt)
})


test('acknowledging a queued input clears the queued mark on its bubble', () => {
  const state = { pendingUserInputs: [], messages: [] }
  const clientMessageId = enqueueUserInput(state, { query: '即将出队' })

  acknowledgeQueuedInput(state, clientMessageId)

  assert.equal(state.messages.length, 1)
  assert.equal(state.messages[0].queued, false)
  assert.equal(state.pendingUserInputs.length, 0)
})


test('reorders queued items and appends when the anchor is gone', () => {
  const state = { pendingUserInputs: [], messages: [] }
  const firstId = enqueueUserInput(state, { query: '一' })
  enqueueUserInput(state, { query: '二' })
  const thirdId = enqueueUserInput(state, { query: '三' })

  assert.equal(reorderQueuedInput(state, thirdId, firstId), true)
  assert.deepEqual(state.pendingUserInputs.map(item => item.query), ['三', '一', '二'])

  assert.equal(reorderQueuedInput(state, firstId, 'missing-anchor'), true)
  assert.deepEqual(state.pendingUserInputs.map(item => item.query), ['三', '二', '一'])

  assert.equal(reorderQueuedInput(state, firstId, null), true)
  assert.deepEqual(state.pendingUserInputs.map(item => item.query), ['三', '二', '一'])
  assert.equal(reorderQueuedInput(state, 'unknown-id', null), false)
})


test('removing a queued item drops its queued bubble too', () => {
  const state = { pendingUserInputs: [], messages: [] }
  const removedId = enqueueUserInput(state, { query: '待删除' })
  const keptId = enqueueUserInput(state, { query: '保留' })

  assert.equal(removeQueuedInput(state, removedId)?.query, '待删除')
  assert.deepEqual(state.pendingUserInputs.map(item => item.clientMessageId), [keptId])
  assert.deepEqual(state.messages.map(message => message.content), ['保留'])
})


test('editing a queued item rewrites both the queue entry and the bubble', () => {
  const state = { pendingUserInputs: [], messages: [] }
  const clientMessageId = enqueueUserInput(state, { query: '原文本' })

  const updated = updateQueuedInputText(state, clientMessageId, '改后文本')

  assert.equal(updated.query, '改后文本')
  assert.equal(state.pendingUserInputs[0].query, '改后文本')
  assert.equal(state.messages[0].content, '改后文本')
  assert.equal(updateQueuedInputText(state, 'unknown-id', 'x'), null)
})


test('pausing keeps queued content and resuming returns the head item', () => {
  const state = { pendingUserInputs: [], messages: [] }
  const firstId = enqueueUserInput(state, { query: '暂停中的一' })

  assert.equal(pauseQueuedInputs(state, 'stopped'), true)
  assert.equal(isQueuePaused(state), true)
  assert.equal(state.queuePauseReason, 'stopped')
  assert.equal(state.pendingUserInputs.length, 1)

  const head = resumeQueuedInputs(state)
  assert.equal(head.clientMessageId, firstId)
  assert.equal(isQueuePaused(state), false)
  assert.equal(state.queuePauseReason, null)
})

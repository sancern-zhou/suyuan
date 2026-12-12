import test from 'node:test'
import assert from 'node:assert/strict'

import {
  createRunStreamTracker,
  endedWithoutTerminal,
  observeRunStreamEvent,
  shouldReportMissingRunProgress
} from './reactStoreRunReattach.js'


test('forwards business events and tracks terminal events', () => {
  const tracker = createRunStreamTracker()

  assert.equal(observeRunStreamEvent(tracker, { type: 'start', data: {} }), true)
  assert.equal(observeRunStreamEvent(tracker, { type: 'thought', data: {} }), true)
  assert.equal(tracker.sawTerminal, false)

  assert.equal(observeRunStreamEvent(tracker, { type: 'complete', data: {} }), true)
  assert.equal(tracker.sawTerminal, true)
})


test('swallows transport events but keeps stream_lost marker', () => {
  const tracker = createRunStreamTracker()

  assert.equal(observeRunStreamEvent(tracker, { type: 'stream_open', data: {} }), false)
  assert.equal(observeRunStreamEvent(tracker, { type: 'stream_closed', data: {} }), false)
  assert.equal(observeRunStreamEvent(tracker, { type: 'stream_lost', data: {} }), false)

  assert.equal(tracker.sawTerminal, false)
  assert.equal(tracker.sawStreamLost, true)
})


test('reports missing progress only when stream ended without terminal and nothing to show', () => {
  const emptyTracker = createRunStreamTracker()
  assert.equal(shouldReportMissingRunProgress(emptyTracker, 0), true)

  const withMessagesTracker = createRunStreamTracker()
  assert.equal(shouldReportMissingRunProgress(withMessagesTracker, 5), false)

  const terminalTracker = createRunStreamTracker()
  observeRunStreamEvent(terminalTracker, { type: 'interrupted', data: {} })
  assert.equal(shouldReportMissingRunProgress(terminalTracker, 0), false)
})


test('every terminal event type is recognized', () => {
  for (const type of ['complete', 'incomplete', 'fatal_error', 'interrupted']) {
    const tracker = createRunStreamTracker()
    observeRunStreamEvent(tracker, { type, data: {} })
    assert.equal(tracker.sawTerminal, true, type)
  }
})


test('flags an unsettled analyzing state only while it is still the latest stream', () => {
  const state = { isAnalyzing: true }

  // 流返回时该状态仍在分析、且没有更新的分析流接管：必须收口。
  assert.equal(endedWithoutTerminal(state, 3, 3), true)

  // 终态事件已把 isAnalyzing 复位（正常收口）：无需处理。
  assert.equal(endedWithoutTerminal({ isAnalyzing: false }, 3, 3), false)

  // 更新的分析流已接管同一会话状态：旧流的返回不得抢先收口。
  assert.equal(endedWithoutTerminal(state, 3, 4), false)

  // 状态缺失（会话已切换等）：不处理。
  assert.equal(endedWithoutTerminal(null, 3, 3), false)
})

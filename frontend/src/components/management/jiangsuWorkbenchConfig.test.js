import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { test } from 'node:test'

import { bindEventConversation } from './jiangsuEventConversation.js'
import { resolveConversationState } from '../workbench/workbenchConversation.js'

const read = name => fs.readFileSync(path.join(import.meta.dirname, name), 'utf8')

test('两个工作台都不再注册对话记录页签：会话回放统一去任务调度中心，工作台内只有浮窗', () => {
  for (const name of ['jiangsuFaultWorkOrderReviewWorkbench.js', 'jiangsuSmartEventWorkbench.js']) {
    assert.doesNotMatch(read(name), /id: 'conversation'/, name)
    assert.doesNotMatch(read(name), /JiangsuWorkbenchConversationTab/, name)
  }
  assert.doesNotMatch(read('jiangsuSmartEventWorkbench.js'), /id: 'tasks'/)
})

test('智能事件与工单审核各自接入专用协作模式', () => {
  const smart = read('jiangsuSmartEventWorkbench.js')
  const order = read('jiangsuFaultWorkOrderReviewWorkbench.js')
  assert.match(smart, /conversation: \{ agentMode: 'jiangsu_smart_event_chat', title: '研判智能体' \}/)
  assert.match(order, /conversation: \{ agentMode: 'jiangsu_work_order_review_chat', title: '工单协作' \}/)
  // 浮窗细节由智能体按业务编号自取，声明里不带数据逻辑
  assert.doesNotMatch(smart, /conversation: [\s\S]{0,200}fetch/)
  assert.doesNotMatch(order, /conversation: [\s\S]{0,200}fetch/)
  // 两个工作台共用 station_fault_diagnosis 会把站点诊断、工单审核、事件研判混在一起。
  assert.doesNotMatch(smart, /station_fault_diagnosis/)
  assert.doesNotMatch(order, /station_fault_diagnosis/)
  assert.doesNotMatch(smart, /adminOnly: true/)
  assert.doesNotMatch(order, /adminOnly: true/)
})

test('两个工作台的会话与草稿按模式隔离，同台换条不换模式状态', () => {
  const eventMode = 'jiangsu_smart_event_chat'
  const orderMode = 'jiangsu_work_order_review_chat'
  const eventState = { sessionId: 'sess-event', currentMessage: '事件草稿', messages: [] }
  const orderState = { sessionId: 'sess-order', currentMessage: '工单草稿', messages: [] }
  const store = {
    activeSessionByMode: {},
    sessionStates: {},
    modeStates: { [eventMode]: eventState, [orderMode]: orderState }
  }

  assert.equal(resolveConversationState(store, eventMode), eventState)
  assert.equal(resolveConversationState(store, orderMode), orderState)
  assert.notEqual(resolveConversationState(store, eventMode).sessionId,
    resolveConversationState(store, orderMode).sessionId)
  // 同一个工作台换工作项不改模式：模式状态仍是同一条会话与同一份草稿。
  store.activeSessionByMode[eventMode] = 'sess-event'
  store.sessionStates['sess-event'] = eventState
  assert.equal(resolveConversationState(store, eventMode), eventState)
  assert.equal(eventState.currentMessage, '事件草稿')
})


test('同一事件沿用会话，切换后旧响应不进入当前事件', () => {
  const mode = 'jiangsu_smart_event_chat'
  const store = {
    modeStates: { [mode]: {} }, activeSessionByMode: { [mode]: 'legacy' },
    sessionStates: { legacy: { messages: ['其他站'] } },
    resetModeConversation(key) { delete this.activeSessionByMode[key] },
    ensureModeSessionId(key) {
      const id = `session_${Object.keys(this.sessionStates).length}`
      this.activeSessionByMode[key] = id
      this.sessionStates[id] = { messages: [] }
      return id
    }
  }
  bindEventConversation(store, 'alarm:A')
  const a = resolveConversationState(store, mode)
  assert.deepEqual(a.messages, [])
  bindEventConversation(store, 'alarm:A')
  assert.equal(resolveConversationState(store, mode), a)
  bindEventConversation(store, 'alarm:B')
  a.messages.push('旧事件的晚到回复')
  assert.deepEqual(resolveConversationState(store, mode).messages, [])
  assert.equal(resolveConversationState(store, mode).eventSubject, 'alarm:B')
})

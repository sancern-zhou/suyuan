import assert from 'node:assert/strict'
import test from 'node:test'
import { adoptDraftSession } from './reactStoreSessionAdoption.js'

const SESSION_ID = 'defertest_station_fault_diagnosis_db77543b'
const emptyState = () => ({
  sessionId: null,
  isAnalyzing: false,
  messages: [],
  currentMessage: '',
  maxIterations: null,
  sessionRound: 0
})

// 页面刷新后浮窗从本地存储恢复出的样子：草稿带着旧会话 ID，内存里没有会话状态，也没有会话指针
function storeWithRestoredDraft() {
  return {
    modeStates: {
      ops: emptyState(),
      station_fault_diagnosis: {
        ...emptyState(),
        maxIterations: 12,
        sessionRound: 3,
        sessionId: SESSION_ID,
        messages: [{ type: 'user', content: '上一个事件怎么判的？' }, { type: 'final', content: '疑似仪器故障。' }]
      }
    },
    sessionStates: {},
    activeSessionByMode: {}
  }
}

test('带会话 ID 的草稿收编为会话状态：历史随之迁入、会话指针回填、草稿回到空态', () => {
  const store = storeWithRestoredDraft()
  const draft = store.modeStates.station_fault_diagnosis

  const sessionState = adoptDraftSession(store, 'station_fault_diagnosis', emptyState)

  assert.equal(sessionState, store.sessionStates[SESSION_ID])
  assert.equal(sessionState.sessionId, SESSION_ID)
  // 会话 ID 不带模式前缀时模式无从解析，必须由草稿所属的模式给出
  assert.equal(sessionState.mode, 'station_fault_diagnosis')
  assert.equal(sessionState.sessionRound, 3)
  assert.equal(sessionState.maxIterations, 12)
  assert.deepEqual(sessionState.messages.map(message => message.type), ['user', 'final'])
  assert.equal(store.activeSessionByMode.station_fault_diagnosis, SESSION_ID)
  // 草稿不再带会话：按「先取会话、没有再取草稿」解析时不会落回旧的一份
  assert.equal(draft.sessionId, null)
  assert.deepEqual(draft.messages, [])
  assert.equal(draft.maxIterations, 12)
  // 其他模式不受影响
  assert.equal(store.activeSessionByMode.ops, undefined)
  assert.deepEqual(store.modeStates.ops, emptyState())
})

test('内存里已有该会话的状态时以它为准，草稿里的过期快照丢弃', () => {
  const store = storeWithRestoredDraft()
  const running = {
    ...emptyState(),
    sessionId: SESSION_ID,
    mode: 'station_fault_diagnosis',
    isAnalyzing: true,
    messages: [{ type: 'user', content: '进行中的提问' }]
  }
  store.sessionStates[SESSION_ID] = running

  const sessionState = adoptDraftSession(store, 'station_fault_diagnosis', emptyState)

  assert.equal(sessionState, running)
  assert.deepEqual(sessionState.messages, [{ type: 'user', content: '进行中的提问' }])
  assert.equal(store.modeStates.station_fault_diagnosis.sessionId, null)
  assert.equal(store.activeSessionByMode.station_fault_diagnosis, SESSION_ID)
})

test('草稿没有会话 ID 或模式不存在时不做任何事', () => {
  const store = storeWithRestoredDraft()

  assert.equal(adoptDraftSession(store, 'ops', emptyState), null)
  assert.equal(adoptDraftSession(store, 'nope', emptyState), null)
  assert.deepEqual(store.sessionStates, {})
  assert.deepEqual(store.activeSessionByMode, {})
  assert.equal(store.modeStates.station_fault_diagnosis.sessionId, SESSION_ID)
})

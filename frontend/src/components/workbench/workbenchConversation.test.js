import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { test } from 'node:test'

import {
  WORK_ITEM_LIMITS,
  isSendKey,
  messageRole,
  messageText,
  prepareConversationState,
  progressText,
  resolveConversationState,
  supportsConversationMode,
  toMessageViews,
  toWorkItemContext
} from './workbenchConversation.js'

const definition = { id: 'demo-review', title: '演示工作台' }
const item = {
  kind: 'demo_event',
  subjectId: 'EV-001',
  reviewId: 'review_abc',
  title: '某站点数据异常',
  stage: 'review',
  decision: 'approve'
}

const read = name => fs.readFileSync(path.join(import.meta.dirname, name), 'utf8')

test('工作项事实只带定位用的事实，空字段不发送，标题缺省用业务编号', () => {
  assert.deepEqual(toWorkItemContext(definition, item), {
    workbench_id: 'demo-review',
    workbench_title: '演示工作台',
    kind: 'demo_event',
    subject_id: 'EV-001',
    review_id: 'review_abc',
    title: '某站点数据异常',
    stage: 'review',
    decision: 'approve'
  })
  assert.deepEqual(toWorkItemContext(definition, { kind: 'demo_event', subjectId: 'EV-002', stage: 'done' }), {
    workbench_id: 'demo-review',
    workbench_title: '演示工作台',
    kind: 'demo_event',
    subject_id: 'EV-002',
    title: 'EV-002',
    stage: 'done'
  })
  assert.equal(toWorkItemContext(definition, null), null)
})

test('工作项事实的每个字段按上限截断', () => {
  const facts = toWorkItemContext(
    { id: 'x'.repeat(100), title: 't'.repeat(300) },
    { ...item, title: '标'.repeat(500), decision: undefined }
  )
  assert.equal(facts.workbench_id.length, WORK_ITEM_LIMITS.workbench_id)
  assert.equal(facts.workbench_title.length, WORK_ITEM_LIMITS.workbench_title)
  assert.equal(facts.title.length, WORK_ITEM_LIMITS.title)
  assert.equal('decision' in facts, false)
})

function fakeStore() {
  const draft = { mode: 'ops', currentMessage: '', messages: [] }
  return {
    currentMode: 'assistant',
    modeStates: { assistant: { mode: 'assistant' }, ops: draft },
    sessionStates: {},
    activeSessionByMode: {},
    restored: [],
    _restoreModeState(mode) { this.restored.push(mode) }
  }
}

test('模式必须在项目的模式表里才算支持对话', () => {
  const store = fakeStore()
  assert.equal(supportsConversationMode(store, 'ops'), true)
  assert.equal(supportsConversationMode(store, 'nope'), false)
  assert.equal(supportsConversationMode(null, 'ops'), false)
})

test('会话状态先取该模式的当前会话，没有会话时取模式级草稿', () => {
  const store = fakeStore()
  assert.equal(resolveConversationState(store, 'ops'), store.modeStates.ops)
  store.sessionStates['ops_session_1'] = { mode: 'ops', sessionId: 'ops_session_1', messages: [1] }
  store.activeSessionByMode.ops = 'ops_session_1'
  assert.equal(resolveConversationState(store, 'ops'), store.sessionStates.ops_session_1)
  // 指向的会话状态已不在内存里时退回草稿，不返回 undefined
  store.activeSessionByMode.ops = 'ops_session_gone'
  assert.equal(resolveConversationState(store, 'ops'), store.modeStates.ops)
  assert.equal(resolveConversationState(store, 'nope'), null)
})

test('打开浮窗时只在内存里没有该模式的会话、且它不是全局当前模式时才从存储恢复', () => {
  const store = fakeStore()
  prepareConversationState(store, 'ops')
  assert.deepEqual(store.restored, ['ops'])

  const active = fakeStore()
  active.sessionStates['ops_session_1'] = { mode: 'ops', sessionId: 'ops_session_1' }
  active.activeSessionByMode.ops = 'ops_session_1'
  prepareConversationState(active, 'ops')
  assert.deepEqual(active.restored, [])

  const current = fakeStore()
  current.currentMode = 'ops'
  prepareConversationState(current, 'ops')
  assert.deepEqual(current.restored, [])

  const unknown = fakeStore()
  prepareConversationState(unknown, 'nope')
  assert.deepEqual(unknown.restored, [])
})

test('进度只数本轮里用户提问之后的工具调用步数，不露出工具名', () => {
  assert.equal(progressText({ isAnalyzing: false, messages: [] }), '')
  assert.equal(progressText({ isAnalyzing: true, messages: [] }), '正在分析…')
  assert.equal(progressText({ isAnalyzing: true, messages: [{ type: 'user' }] }), '正在分析…')
  const messages = [
    { type: 'tool_use', data: { tool_name: 'some_internal_tool' } },
    { type: 'user' },
    { type: 'tool_use', data: { tool_name: 'a' } },
    { type: 'tool_result' },
    { type: 'tool_use', data: { tool_name: 'b' } }
  ]
  assert.equal(progressText({ isAnalyzing: true, messages }), '正在分析…（已执行 2 步）')
  assert.doesNotMatch(progressText({ isAnalyzing: true, messages }), /some_internal_tool|tool_name/)
})

test('Enter 发送、Shift+Enter 换行，输入法合成中的 Enter 不发送', () => {
  assert.equal(isSendKey({ key: 'Enter' }), true)
  assert.equal(isSendKey({ key: 'Enter', shiftKey: true }), false)
  assert.equal(isSendKey({ key: 'Enter', isComposing: true }), false)
  assert.equal(isSendKey({ key: 'Enter', keyCode: 229 }), false)
  assert.equal(isSendKey({ key: 'a' }), false)
  assert.equal(isSendKey(undefined), false)
})

test('消息视图只留用户提问与助手回答，带附件与排队标记', () => {
  const messages = [
    { type: 'user', content: '为什么判成仪器故障？' },
    { type: 'thought', content: '内部思考' },
    { type: 'tool_use', content: '调用工具', data: { tool_name: 'x' } },
    { type: 'final', content: '因为片区差异显著。' },
    { type: 'user', content: '排队中的问题', queued: true, clientMessageId: 'q1' },
    { type: 'final', content: '', attachments: [{ mime_type: 'image/png', url: '/a.png', resource_id: 'r1' }] }
  ]
  assert.deepEqual(toMessageViews(messages).map(view => [view.role, view.text, view.queued]), [
    ['user', '为什么判成仪器故障？', false],
    ['assistant', '因为片区差异显著。', false],
    ['user', '排队中的问题', true],
    ['assistant', '', false]
  ])
  assert.equal(messageRole({ role: 'user' }), 'user')
  assert.equal(messageRole({ type: 'final' }), 'assistant')
  assert.equal(messageText({ data: { result: { content: '来自结果' } } }), '来自结果')
  assert.equal(messageText({ content: { not: 'string' } }), '')
})

test('内联图表被正文引用时不再重复列图，文件附件照常保留', () => {
  // 图表引用的资源 ID 是 32 位十六进制（见 chartReferencePattern 的 [[chart:<id>]]）。
  const chartId = 'a1b2c3d4e5f60718293a4b5c6d7e8f90'
  const chartResources = new Map([[chartId, { kind: 'spec' }]])
  const messages = [{
    type: 'final',
    content: `趋势见图 [[chart:${chartId}]]。`,
    attachments: [
      { mime_type: 'image/png', url: '/chart.png', resource_id: chartId },
      { mime_type: 'image/png', url: '/p.png', resource_id: 'p1' },
      { mime_type: 'application/pdf', url: '/r.pdf', resource_id: 'f1' }
    ]
  }]
  const [view] = toMessageViews(messages, chartResources)
  assert.deepEqual(view.images.map(image => image.resource_id), ['p1'])
  assert.deepEqual(view.files.map(file => file.resource_id), ['f1'])
})

test('对话浮窗由场景声明才会出现，发送时带上工作项事实，消息用共享的只读列表', () => {
  const frame = read('WorkbenchFrame.vue')
  assert.match(frame, /<WorkbenchConversationHost v-if="definition\.conversation" :definition="definition" \/>/)

  const host = read('WorkbenchConversationHost.vue')
  assert.match(host, /<Teleport to="body">/)
  assert.match(host, /:work-item="workItem"/)
  assert.match(host, /toWorkItemContext\(props\.definition, wb\.currentItem\)/)
  assert.match(host, /supportsConversationMode\(store, conversation\.value\.agentMode\)/)
  assert.match(host, /event\.key === 'Escape' && open\.value/)
  assert.match(host, /@lostpointercapture="finishDrag"/)
  assert.match(host, /await panel\.value\.sendQuery\(query\)/)
  assert.doesNotMatch(host, /<FloatingBall/)
  assert.match(frame, /data-workbench-active/)
  const app = fs.readFileSync(path.join(import.meta.dirname, '../../App.vue'), 'utf8')
  assert.match(app, /#app:has\(\[data-workbench-active\]\) > \.assistant-floating-host\s*\{\s*display: none;/)

  const panel = read('WorkbenchConversationPanel.vue')
  assert.match(panel, /useConversationActions\(store, \{[\s\S]*?preserveCurrentMode: true/)
  assert.match(panel, /handleSend\(\{ query, agentMode: props\.agentMode, workItem: props\.workItem \}\)/)
  assert.match(panel, /import ConversationMessageList from '@\/components\/ConversationMessageList\.vue'/)
  assert.match(panel, /store\.pauseAnalysis\(state\.value\)/)
  assert.match(panel, /store\.resetModeConversation\(props\.agentMode\)/)
  assert.match(panel, /resolvePendingInteraction\(\{ \.\.\.resolution, targetState: state\.value \}\)/)

  // reactApi.analyze 用白名单转交参数：这里漏了 workItem，请求体里就不会有它。
  const reactApi = fs.readFileSync(path.join(import.meta.dirname, '../../services/reactApi.js'), 'utf8')
  assert.match(reactApi, /workItem = null/)
  assert.match(reactApi, /pageContext,\s*workItem,/)
})

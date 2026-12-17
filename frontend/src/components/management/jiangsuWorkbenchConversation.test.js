import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { test } from 'node:test'

import { resolveConversationState } from '../workbench/workbenchConversation.js'
import {
  isRenderableMessage,
  loadConversation,
  loadSessionMessages,
  messageRole,
  resolveConversationSession,
  toMessageViews
} from './jiangsuWorkbenchConversation.js'

const read = name => fs.readFileSync(path.join(import.meta.dirname, name), 'utf8')

test('只留用户提问与助手回答，过程消息与空消息不展开', () => {
  const messages = [
    { type: 'user', content: '请审核这张工单' },
    { type: 'thought', content: '先看工单事实' },
    { type: 'tool_use', content: '{}' },
    { type: 'tool_result', content: '{"ok":true}' },
    { type: 'final', content: '建议退回。' },
    { type: 'assistant', content: '' },
    { type: 'error', content: '执行失败' },
    { type: 'user', content: '', attachments: [{ url: '/api/x', mime_type: 'image/png' }] }
  ]
  assert.equal(messageRole({ type: 'final' }), 'assistant')
  assert.deepEqual(messages.filter(isRenderableMessage).map(message => message.type), ['user', 'final', 'user'])
  const views = toMessageViews(messages)
  assert.deepEqual(views.map(view => view.role), ['user', 'assistant', 'user'])
  assert.equal(views[1].text, '建议退回。')
  // 用户消息不展开附件；queued 是共享模块统一加的排队标记，只读页签不涉及队列
  assert.deepEqual(views[2], { role: 'user', text: '', queued: false, images: [], files: [] })
})

test('助手回答里的图片与附件分开；被正文引用的内联图表不再重复列成图片', () => {
  // 图表引用的资源 ID 是 32 位十六进制（见 chartReferencePattern 的 [[chart:<id>]]）
  const chartId = 'a1b2c3d4e5f60718293a4b5c6d7e8f90'
  const charts = new Map([[chartId, { kind: 'spec' }]])
  const [view] = toMessageViews([{
    type: 'assistant',
    content: `见图 [[chart:${chartId}]]`,
    attachments: [
      { resource_id: chartId, url: `/api/sessions/s/resources/${chartId}/content`, mime_type: 'image/png' },
      { resource_id: 'res-photo', url: '/api/sessions/s/resources/res-photo/content', mime_type: 'image/png' },
      { resource_id: 'res-doc', url: '/api/sessions/s/resources/res-doc/content', mime_type: 'application/pdf' },
      { resource_id: 'res-json', url: '/api/sessions/s/resources/res-json/content', mime_type: 'application/json' }
    ]
  }], charts)
  assert.deepEqual(view.images.map(item => item.resource_id), ['res-photo'])
  assert.deepEqual(view.files.map(item => item.resource_id), ['res-doc'])
})

test('消息按 sequence 倒序分页，从最新一页往前翻拼成一段，超页数时标记截断', async () => {
  const all = Array.from({ length: 230 }, (_, index) => ({ sequence_number: index + 1, type: 'user', content: `m${index + 1}` }))
  const pages = []
  for (let start = all.length; start > 0; start -= 100) pages.push(all.slice(Math.max(0, start - 100), start).reverse())
  const calls = []
  const fetchPage = async ({ before, limit }) => {
    calls.push([before, limit])
    // 服务端：before 为空取最新一页，否则取 sequence_number < before 的最新一页
    const index = pages.findIndex(page => (before == null ? page[0].sequence_number === 230 : page[0].sequence_number < before))
    const page = pages[before == null ? 0 : index] || []
    return { messages: page, has_more: page.length === 100, oldest_sequence: page.at(-1)?.sequence_number ?? null }
  }
  const { messages, truncated } = await loadSessionMessages(fetchPage)
  assert.deepEqual(calls, [[null, 100], [131, 100], [31, 100]])
  assert.equal(messages.length, 230)
  assert.equal(messages[0].content, 'm1')
  assert.equal(messages.at(-1).content, 'm230')
  assert.equal(truncated, false)
})

test('页数超过上限时停止往前翻并标记截断', async () => {
  let page = 0
  const { messages, truncated } = await loadSessionMessages(async () => {
    page += 1
    return {
      messages: Array.from({ length: 100 }, (_, index) => ({ sequence_number: 1000 - (page - 1) * 100 - index, type: 'user', content: 'x' })),
      has_more: true,
      oldest_sequence: 1000 - page * 100
    }
  })
  assert.equal(page, 5)
  assert.equal(messages.length, 500)
  assert.equal(truncated, true)
})

test('会话按工作项解析：工作项自带会话时直接用，否则查审核详情；没有审核时不查', async () => {
  const lookups = []
  const getReview = async id => {
    lookups.push(id)
    return { review: { conversation_session_id: id === 'review_A' ? 'sess-A' : null } }
  }
  assert.equal(await resolveConversationSession({ item: { sessionId: 'sess-direct', reviewId: 'review_A' }, getReview }), 'sess-direct')
  assert.deepEqual(lookups, [])
  assert.equal(await resolveConversationSession({ item: { reviewId: 'review_A' }, getReview }), 'sess-A')
  assert.equal(await resolveConversationSession({ item: { reviewId: 'review_B' }, getReview }), '')
  assert.equal(await resolveConversationSession({ item: { subjectId: 'FA-1' }, getReview }), '')
  assert.deepEqual(lookups, ['review_A', 'review_B'])
})

test('取到消息与资源后一起整理，资源按会话作用域建索引', async () => {
  const scopes = []
  const result = await loadConversation({
    sessionId: 'sess-A',
    fetchMessages: async () => ({ messages: [{ sequence_number: 1, type: 'user', content: '问题' }], truncated: true }),
    // 资源接口失败不影响对话本身
    fetchResources: async () => { throw new Error('资源不可用') },
    indexResources: (resources, scope, ownerId) => { scopes.push([resources, scope, ownerId]); return new Map() }
  })
  assert.equal(result.messages.length, 1)
  assert.equal(result.truncated, true)
  assert.deepEqual(scopes, [[[], 'sessions', 'sess-A']])

  const withResources = await loadConversation({
    sessionId: 'sess-A',
    fetchMessages: async () => ({ messages: [], truncated: false }),
    fetchResources: async () => ({ resources: [{ resource_id: 'res-1' }] }),
    indexResources: (resources, scope, ownerId) => { scopes.push([resources, scope, ownerId]); return new Map([['res-1', {}]]) }
  })
  assert.deepEqual(scopes.at(-1), [[{ resource_id: 'res-1' }], 'sessions', 'sess-A'])
  assert.deepEqual([...withResources.chartResources.keys()], ['res-1'])
})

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

  // 消息整理上移到共享骨架后，项目模块只再导出，不另存一份实现
  const helpers = read('jiangsuWorkbenchConversation.js')
  assert.match(helpers, /export \{\s*isRenderableMessage,\s*messageRole,\s*messageText,\s*toMessageViews\s*\} from '\.\.\/workbench\/workbenchConversation\.js'/)
  assert.doesNotMatch(helpers, /chartReferenceIds/)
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

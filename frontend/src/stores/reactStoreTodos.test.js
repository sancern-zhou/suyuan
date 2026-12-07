import assert from 'node:assert/strict'
import { register } from 'node:module'
import { test } from 'node:test'
import { setImmediate } from 'node:timers/promises'
import { createPinia, setActivePinia } from 'pinia'

// Resolve Vite's source alias when loading the real store and restore composable in Node.
register(`data:text/javascript,${encodeURIComponent(`
  export function resolve(specifier, context, nextResolve) {
    if (specifier.startsWith('@/')) {
      const path = specifier.slice(2)
      return nextResolve(new URL(path.endsWith('.js') ? path : path + '.js', ${JSON.stringify(new URL('../', import.meta.url).href)}).href, context)
    }
    return nextResolve(specifier, context)
  }
`)}`, import.meta.url)

const { useReactStore } = await import('./reactStore.js')
const { useConversationActions } = await import('../composables/reactAnalysis/useConversationActions.js')
const firstId = 'assistant_session_first'
const secondId = 'assistant_session_second'
const currentTodo = { content: '核对监测数据', status: 'in_progress', priority: 'high' }
const finishedTodo = { ...currentTodo, status: 'completed' }
const pendingTodo = { content: '汇总结果', status: 'pending', priority: 'medium' }

const todoEvent = (sessionId, runId, todos) => ({
  type: 'todo_update', stream: 'lifecycle', data: { session_id: sessionId, run_id: runId, todos }
})

function setupStore(t) {
  const storage = { getItem: () => null, setItem() {}, removeItem() {} }
  globalThis.localStorage = storage
  globalThis.window = { localStorage: storage }
  t.after(() => {
    delete globalThis.localStorage
    delete globalThis.window
  })
  t.mock.method(console, 'log', () => {})
  setActivePinia(createPinia())
  return useReactStore()
}

test('todo SSE updates only the owning live run, replaces in order, and adds no messages', t => {
  const store = setupStore(t)
  const first = store._activateSession(firstId, 'assistant')
  const second = store._ensureSessionState(secondId, 'assistant')
  assert.deepEqual(first.todos, [])
  assert.deepEqual(second.todos, [])
  first.isAnalyzing = second.isAnalyzing = true
  first.activeRunId = 'first-run'
  second.activeRunId = 'second-run'
  second.ignoredRunIds = ['ignored-run']

  store.handleEvent(todoEvent(secondId, 'second-run', [currentTodo, pendingTodo]), second)
  assert.deepEqual(second.todos, [currentTodo, pendingTodo])
  assert.deepEqual(first.todos, [])
  assert.deepEqual(second.messages, [])

  store.handleEvent(todoEvent(secondId, 'old-run', []), second)
  store.handleEvent(todoEvent(secondId, 'ignored-run', []), second)
  store.handleEvent(todoEvent(secondId, 'second-run', []), first)
  store.handleEvent(todoEvent(secondId, 'second-run', null), second)
  store.handleEvent(todoEvent(secondId, null, []), second)
  store.handleEvent(todoEvent(null, 'second-run', []), second)
  store.handleEvent(todoEvent('assistant_session_unknown', 'second-run', []))
  assert.deepEqual(second.todos, [currentTodo, pendingTodo])
  assert.equal(store.sessionStates.assistant_session_unknown, undefined)

  store.handleEvent(todoEvent(secondId, 'second-run', []), second)
  assert.deepEqual(second.todos, [])
  assert.deepEqual(second.messages, [])
})

test('completed plans survive run completion and clear on a new conversation', t => {
  const store = setupStore(t)
  const session = store._activateSession(firstId, 'assistant')
  session.isAnalyzing = true
  session.activeRunId = 'first-run'
  store.handleEvent(todoEvent(firstId, 'first-run', [finishedTodo]))
  store.handleEvent({ type: 'complete', data: { session_id: firstId, run_id: 'first-run' } })
  store.handleEvent(todoEvent(firstId, 'first-run', []))
  assert.deepEqual(session.todos, [finishedTodo])

  store.resetModeConversation('assistant')
  assert.deepEqual(store.currentState.todos, [])
  store.handleEvent(todoEvent(firstId, 'first-run', [currentTodo]), session)
  assert.equal(store.sessionStates[firstId], undefined)
})

test('analyze updates the floating session even when its cached mode is inactive', async t => {
  const store = setupStore(t)
  const fullChat = store._activateSession('query_session_full', 'query')
  const cachedAssistant = store.modeStates.assistant
  cachedAssistant.sessionId = firstId
  cachedAssistant.messages.push({ id: 'earlier', type: 'user', content: '原有消息' })
  const frames = [
    { type: 'start', data: { session_id: firstId, run_id: 'new-run' } },
    todoEvent(firstId, 'new-run', [finishedTodo]),
    { type: 'complete', data: { session_id: firstId, run_id: 'new-run' } }
  ]
  t.mock.method(globalThis, 'fetch', async () => new Response(
    frames.map(event => `data: ${JSON.stringify(event)}\n\n`).join('')
  ))

  await store.analyze('继续', { agentMode: 'assistant', preserveCurrentMode: true })
  const floating = store.sessionStates[store.activeSessionByMode.assistant]
  assert.deepEqual(floating.todos, [finishedTodo])
  assert.equal(floating.messages[0].id, 'earlier')
  assert.equal(store.currentState, fullChat)
  assert.deepEqual(fullChat.todos, [])
})

test('history restore reads session.todos and does not infer a plan from legacy tool results', async t => {
  const store = setupStore(t)
  t.mock.method(globalThis, 'fetch', async url => {
    if (url.includes('/resources?')) return Response.json({ resources: [] })
    const sessionId = url.includes(firstId) ? firstId : secondId
    return Response.json({ session: {
      session_id: sessionId,
      mode: 'assistant',
      read_only_on_web: sessionId === firstId,
      conversation_history: [{ id: 'trace', type: 'tool_result', data: { result: { todos: [pendingTodo] } } }],
      todos: sessionId === firstId ? [finishedTodo] : []
    } })
  })
  const { restore, currentConversationPolicy } = useConversationActions(store)
  assert.equal(await restore(firstId), true)
  assert.deepEqual(store.currentState.todos, [finishedTodo])
  assert.equal(currentConversationPolicy.value.readOnly, true)
  assert.equal(await restore(secondId), true)
  assert.deepEqual(store.currentState.todos, [])
  assert.equal(store.currentState.messages[0].type, 'tool_result')
})

test('reattach replays the restored run and reconciles the plan when it ends', { timeout: 5000 }, async t => {
  const store = setupStore(t)
  const encoder = new TextEncoder()
  let stream
  let streamUrl
  let restoreCount = 0
  t.mock.method(globalThis, 'fetch', async url => {
    if (url.includes('/resources?')) return Response.json({ resources: [] })
    if (url.includes('/agent/stream?')) {
      streamUrl = url
      return new Response(new ReadableStream({ start(controller) { stream = controller } }))
    }
    restoreCount += 1
    return Response.json({ session: {
      session_id: firstId, mode: 'assistant',
      todos: restoreCount === 1 ? [currentTodo] : [finishedTodo],
      ...(restoreCount === 1 ? { active_run: { stream_id: 'active-stream' } } : {})
    } })
  })
  const send = (...events) => stream.enqueue(encoder.encode(events.map(event => `data: ${JSON.stringify(event)}\n\n`).join('')))
  const { restore } = useConversationActions(store)
  assert.equal(await restore(firstId), true)
  assert.match(streamUrl, /stream_id=active-stream/)
  assert.deepEqual(store.currentState.todos, [currentTodo])

  send({ type: 'start', data: { session_id: firstId, run_id: 'active-run' } }, todoEvent(firstId, 'active-run', [pendingTodo]))
  await setImmediate()
  assert.deepEqual(store.currentState.todos, [pendingTodo])

  send({ type: 'complete', data: { session_id: firstId, run_id: 'active-run' } })
  stream.close()
  await setImmediate()
  assert.equal(restoreCount, 2)
  assert.deepEqual(store.currentState.todos, [finishedTodo])
})

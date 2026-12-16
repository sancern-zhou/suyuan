import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import {
  FLOATING_YIELD_SELECTOR,
  findFloatingYieldMarker,
  floatingBadgeCount,
  isAssistantFloatingRoute,
  nextUnreadFocus
} from './assistantFloatingPolicy.js'

test('floating assistant requires project flag, authentication and a regular route', () => {
  assert.equal(isAssistantFloatingRoute({ name: 'knowledge-base', meta: {}, query: {} }, true, true), true)
  assert.equal(isAssistantFloatingRoute({ name: 'login', meta: { public: true }, query: {} }, true, true), false)
  assert.equal(isAssistantFloatingRoute({ name: 'bigscreen', meta: { allowDashboardToken: true }, query: {} }, true, true), false)
  assert.equal(isAssistantFloatingRoute({ name: 'analysis', meta: {}, query: { embed: '1' } }, true, true), false)
  assert.equal(isAssistantFloatingRoute({ name: 'analysis', meta: {}, query: {} }, false, true), false)
  assert.equal(isAssistantFloatingRoute({ name: 'analysis', meta: {}, query: {} }, true, false), false)
})

test('conversation badge does not double-count notification unread watermarks', () => {
  assert.equal(floatingBadgeCount([{ unread_count: 2 }, { unread_count: 3 }, {}]), 5)
  assert.equal(floatingBadgeCount([]), 0)
})

test('unread focus stays on the current session when it already carries the unread', () => {
  const rows = [
    { session_id: 'b', unread_count: 1 },
    { session_id: 'a', unread_count: 0 },
  ]
  assert.equal(nextUnreadFocus(rows, 'b'), null)
  assert.equal(nextUnreadFocus(rows, 'a')?.session_id, 'b')
  assert.equal(nextUnreadFocus([], 'a'), null)
  assert.equal(nextUnreadFocus([{ session_id: 'a', unread_count: 0 }], 'a'), null)
})

test('unread focus picks the most recently updated unread conversation for fresh states', () => {
  // 会话列表按 last_message_at 倒序，取第一个未读行即最近更新的未读会话。
  const rows = [
    { session_id: 'c', unread_count: 0 },
    { session_id: 'b', unread_count: 2 },
    { session_id: 'a', unread_count: 1 },
  ]
  assert.equal(nextUnreadFocus(rows, null)?.session_id, 'b')
  assert.equal(nextUnreadFocus(rows)?.session_id, 'b')
})

// 假节点只实现判定用到的几个口（nodeType / isConnected / matches / querySelector），不依赖 DOM。
function element({ marker = false, connected = true, nested = null } = {}) {
  return {
    nodeType: 1,
    isConnected: connected,
    matches: selector => marker && selector === FLOATING_YIELD_SELECTOR,
    querySelector: selector => (nested && selector === FLOATING_YIELD_SELECTOR ? nested : null)
  }
}
const textNode = () => ({ nodeType: 3, isConnected: true })
const batch = (...addedNodes) => [{ addedNodes }]

test('yield marker stays while it is still in the document, without rescanning', () => {
  const current = element({ marker: true })
  assert.equal(findFloatingYieldMarker(batch(element()), current), current)
})

test('yield marker is found among added nodes, directly or nested in an added subtree', () => {
  const direct = element({ marker: true })
  const nested = element({ marker: true })
  assert.equal(findFloatingYieldMarker(batch(textNode(), direct), null), direct)
  assert.equal(findFloatingYieldMarker(batch(element({ nested })), null), nested)
})

test('yield marker added and removed within one batch is not on screen', () => {
  assert.equal(findFloatingYieldMarker(batch(element({ marker: true, connected: false })), null), null)
  assert.equal(findFloatingYieldMarker(batch(textNode()), null), null)
})

test('yield marker clears when the current one leaves and nothing replaces it', () => {
  assert.equal(findFloatingYieldMarker([{ addedNodes: [], removedNodes: [] }], element({ marker: true, connected: false })), null)
  assert.equal(findFloatingYieldMarker([], null), null)
})

test('floating host yields by the same marker where CSS :has() is unsupported', () => {
  // :has 要 Chrome 105+（Chromium 99 的华为浏览器不认）：App.vue 的规则负责新内核首帧隐藏，
  // 宿主按同一标记用 JS 维护 is-yielded。两条机制都指向 data-workbench-active。
  const host = fs.readFileSync(path.join(import.meta.dirname, 'AssistantFloatingHost.vue'), 'utf8')
  assert.match(host, /class="assistant-floating-host" :class="\{ 'is-yielded': yielded \}"/)
  assert.match(host, /\.assistant-floating-host\.is-yielded\s*\{\s*display: none;/)
  assert.match(host, /document\.querySelector\(FLOATING_YIELD_SELECTOR\)/)
  assert.match(host, /findFloatingYieldMarker\(records, yieldMarker\)/)
  assert.match(host, /observe\(document\.body, \{ childList: true, subtree: true \}\)/)
  assert.match(host, /yieldObserver\?\.disconnect\(\)/)
  assert.equal(FLOATING_YIELD_SELECTOR, '[data-workbench-active]')
  const app = fs.readFileSync(path.join(import.meta.dirname, '../../App.vue'), 'utf8')
  assert.match(app, /#app:has\(\[data-workbench-active\]\) > \.assistant-floating-host\s*\{\s*display: none;/)
})

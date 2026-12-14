import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

// 真实调用点守门：store 模块依赖 Vite 别名，node 无法直接实例化；
// 这里锁定“实际调用链”不得回退（第二轮复核 B 的根因是调用点漏传 workItem）。
const source = readFileSync(resolve(import.meta.dirname, 'reactStore.js'), 'utf-8')

test('steering records the work-item snapshot at the real call site', () => {
  assert.match(
    source,
    /addPendingSteeringInput\(sessionState, text, undefined, workItem\)/
  )
  assert.doesNotMatch(source, /addPendingSteeringInput\(sessionState, text\)\s*\n/)
})

test('all dequeue entries validate through the shared flow before sending', () => {
  // 统一通道存在，且三个入口都只经它发送排队项。
  assert.match(source, /async _sendQueuedItem\(sessionState, item, actualMode\)/)
  assert.match(source, /resolveDequeuedSend\(item, sessionState\.workbenchWorkItem, actualMode\)/)
  assert.match(source, /await this\._sendQueuedItem\(sessionState, next, actualMode\)/)
  // startAnalysis 的用户新消息续发路径先校验队首，失效时暂停且不取队首。
  assert.match(source, /const headPlan = head\s*\n?\s*\? resolveDequeuedSend\(head, sessionState\.workbenchWorkItem, actualMode\)/)
  assert.match(source, /queueTargetChangeNotice\(headPlan\.reason\)/)
  // 不再存在绕过校验直接发送队首的旧写法。
  assert.doesNotMatch(source, /agentMode: next\.options\?\.agentMode \|\| actualMode/)
})

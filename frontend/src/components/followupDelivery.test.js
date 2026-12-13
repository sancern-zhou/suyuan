import test from 'node:test'
import assert from 'node:assert/strict'

import { setAccountIdentity } from '../auth/accountSession.js'
import {
  FOLLOWUP_DELIVERY,
  STEERABLE_FOLLOWUP_MODES,
  defaultFollowupMode,
  isSteerableMode,
  queuePausedText,
  readFollowupPreference,
  resolveFollowupDelivery,
  sendButtonPresentation,
  writeFollowupPreference
} from './followupDelivery.js'


const memoryStorage = () => {
  const map = new Map()
  return {
    getItem: key => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => map.set(key, String(value)),
    removeItem: key => map.delete(key)
  }
}


test('steerable modes mirror the backend steering whitelist', () => {
  assert.deepEqual([...STEERABLE_FOLLOWUP_MODES], ['assistant', 'office'])
  assert.equal(isSteerableMode('assistant'), true)
  assert.equal(isSteerableMode('office'), true)
  assert.equal(isSteerableMode('expert'), false)
})


test('defaults follow steering capability per mode', () => {
  assert.equal(defaultFollowupMode('assistant'), FOLLOWUP_DELIVERY.GUIDE)
  assert.equal(defaultFollowupMode('office'), FOLLOWUP_DELIVERY.GUIDE)
  assert.equal(defaultFollowupMode('expert'), FOLLOWUP_DELIVERY.QUEUE)
  assert.equal(defaultFollowupMode('board'), FOLLOWUP_DELIVERY.QUEUE)
})


test('modifier inverts the resolved delivery', () => {
  assert.equal(
    resolveFollowupDelivery({ mode: 'assistant' }),
    FOLLOWUP_DELIVERY.GUIDE
  )
  assert.equal(
    resolveFollowupDelivery({ mode: 'assistant', modifierPressed: true }),
    FOLLOWUP_DELIVERY.QUEUE
  )
  assert.equal(
    resolveFollowupDelivery({ mode: 'expert' }),
    FOLLOWUP_DELIVERY.QUEUE
  )
  assert.equal(
    resolveFollowupDelivery({ mode: 'expert', modifierPressed: true }),
    FOLLOWUP_DELIVERY.GUIDE
  )
})


test('preference overrides the mode default', () => {
  assert.equal(
    resolveFollowupDelivery({ mode: 'assistant', preference: 'queue' }),
    FOLLOWUP_DELIVERY.QUEUE
  )
  assert.equal(
    resolveFollowupDelivery({ mode: 'expert', preference: 'guide' }),
    FOLLOWUP_DELIVERY.GUIDE
  )
  // 非法偏好回落模式默认
  assert.equal(
    resolveFollowupDelivery({ mode: 'assistant', preference: 'bogus' }),
    FOLLOWUP_DELIVERY.GUIDE
  )
})


test('preference round-trips through account scoped storage', () => {
  const storage = memoryStorage()
  // 未登录（accountStateKey 为 null）时读写都是 no-op
  assert.equal(writeFollowupPreference('assistant', 'queue', storage), false)
  assert.equal(readFollowupPreference('assistant', storage), null)

  setAccountIdentity({ id: 'tester' })
  assert.equal(writeFollowupPreference('assistant', 'queue', storage), true)
  assert.equal(readFollowupPreference('assistant', storage), 'queue')
  assert.equal(readFollowupPreference('expert', storage), null)
  setAccountIdentity(null)
})


test('idle send button stays "发送"', () => {
  assert.deepEqual(sendButtonPresentation({ running: false }), {
    delivery: null,
    label: '发送',
    title: '发送 (Enter)',
    ariaLabel: '发送消息'
  })
})


test('running send button shows the delivery and the modifier hint', () => {
  const guide = sendButtonPresentation({ running: true, mode: 'assistant' })
  assert.equal(guide.delivery, FOLLOWUP_DELIVERY.GUIDE)
  assert.equal(guide.label, '引导')
  assert.match(guide.title, /引导当前任务/)
  assert.match(guide.title, /Ctrl \+ Enter 排队发送/)

  const queued = sendButtonPresentation({
    running: true,
    mode: 'assistant',
    modifierPressed: true
  })
  assert.equal(queued.delivery, FOLLOWUP_DELIVERY.QUEUE)
  assert.equal(queued.label, '排队')
  assert.match(queued.title, /Ctrl \+ Enter 引导当前任务/)
})


test('non-steerable modes never advertise a guide button', () => {
  const presentation = sendButtonPresentation({
    running: true,
    mode: 'expert',
    modifierPressed: true
  })
  assert.equal(presentation.delivery, FOLLOWUP_DELIVERY.QUEUE)
  assert.equal(presentation.label, '排队')
  assert.doesNotMatch(presentation.title, /引导当前任务/)
})


test('apple platform uses the command shortcut label', () => {
  const presentation = sendButtonPresentation({
    running: true,
    mode: 'assistant',
    isApplePlatform: true
  })
  assert.match(presentation.title, /⌘ \+ Enter/)
})


test('queue pause reasons map to user facing text', () => {
  assert.match(queuePausedText('stopped'), /中断/)
  assert.match(queuePausedText('error'), /出错/)
  assert.equal(queuePausedText(), '队列已暂停')
})
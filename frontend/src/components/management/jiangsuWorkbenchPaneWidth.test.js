import assert from 'node:assert/strict'
import { test } from 'node:test'

import { createPaneWidthPreference } from './jiangsuWorkbenchPaneWidth.js'

const preference = () => createPaneWidthPreference({
  storageKey: 'workbench.smartEventPane.v1', defaultWidth: 440, limits: [320, 640],
})

const storage = () => {
  const values = new Map()
  return {
    getItem: key => (values.has(key) ? values.get(key) : null),
    setItem: (key, value) => values.set(key, value),
  }
}

test('宽度偏好：缺值、非法值与旧值都夹回合法区间', () => {
  const pane = preference()
  assert.equal(pane.defaultWidth, 440)
  assert.equal(pane.clamp(undefined), 440)
  assert.equal(pane.clamp(null), 440)
  assert.equal(pane.clamp('not-a-number'), 440)
  assert.equal(pane.clamp(200), 320)
  assert.equal(pane.clamp(2000), 640)
  assert.equal(pane.clamp(512.4), 512)
})

test('宽度偏好读写落 localStorage，读写失败退回默认', () => {
  const pane = preference()
  const store = storage()
  assert.equal(pane.read(store), 440)
  pane.write(store, 520)
  assert.equal(store.getItem('workbench.smartEventPane.v1'), '520')
  assert.equal(pane.read(store), 520)
  // 被改过的值与损坏的 JSON 都退回默认
  store.setItem('workbench.smartEventPane.v1', '"wide"')
  assert.equal(pane.read(store), 440)
  store.setItem('workbench.smartEventPane.v1', '{broken')
  assert.equal(pane.read(store), 440)
  assert.equal(pane.read(null), 440)
  assert.doesNotThrow(() => pane.write({ setItem() { throw new Error('quota') } }, 480))
})

import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  clampOrderPaneWidth,
  ORDER_PANE_DEFAULT_WIDTH,
  ORDER_PANE_WIDTH_LIMITS,
  readOrderPaneWidth,
  writeOrderPaneWidth,
} from './jiangsuWorkOrderReviewPaneWidth.js'

// 与 useWorkbench.test.js 的布局用例同款：Map 当假 storage。
function fakeStorage() {
  const store = new Map()
  return {
    storage: { getItem: key => store.get(key) ?? null, setItem: (key, value) => store.set(key, value) },
    raw: key => store.get(key) ?? null
  }
}

test('宽度夹在合法区间内并取整，非法值退回默认', () => {
  assert.equal(clampOrderPaneWidth(500), 500)
  assert.equal(clampOrderPaneWidth(120), ORDER_PANE_WIDTH_LIMITS[0])
  assert.equal(clampOrderPaneWidth(9999), ORDER_PANE_WIDTH_LIMITS[1])
  assert.equal(clampOrderPaneWidth(480.6), 481)
  assert.equal(clampOrderPaneWidth('650'), 650)
  assert.equal(clampOrderPaneWidth(null), ORDER_PANE_DEFAULT_WIDTH)
  assert.equal(clampOrderPaneWidth('abc'), ORDER_PANE_DEFAULT_WIDTH)
})

test('宽度随读写往返，存储坏值读不出默认', () => {
  const fake = fakeStorage()
  writeOrderPaneWidth(fake.storage, 650)
  assert.equal(fake.raw('workbench.orderPaneWidth.v1'), '650')
  assert.equal(readOrderPaneWidth(fake.storage), 650)

  // 越界值在写与读两个方向都夹回区间
  writeOrderPaneWidth(fake.storage, 5000)
  assert.equal(readOrderPaneWidth(fake.storage), ORDER_PANE_WIDTH_LIMITS[1])

  fake.storage.setItem('workbench.orderPaneWidth.v1', '{not json')
  assert.equal(readOrderPaneWidth(fake.storage), ORDER_PANE_DEFAULT_WIDTH)
})

test('没有 storage 或读写抛错时退回默认，不炸组件', () => {
  assert.equal(readOrderPaneWidth(null), ORDER_PANE_DEFAULT_WIDTH)
  const throwing = { getItem: () => { throw new Error('privacy mode') }, setItem: () => { throw new Error('quota') } }
  assert.equal(readOrderPaneWidth(throwing), ORDER_PANE_DEFAULT_WIDTH)
  assert.doesNotThrow(() => writeOrderPaneWidth(throwing, 600))
})

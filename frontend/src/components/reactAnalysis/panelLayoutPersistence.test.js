import test from 'node:test'
import assert from 'node:assert/strict'

import {
  PANEL_LAYOUT_STORAGE_KEY,
  readPanelLayout,
  writePanelLayout
} from './panelLayoutPersistence.js'

/**
 * node --test 环境没有 localStorage：用一个内存 Map 模拟，
 * 并通过抛错开关模拟隐私模式/配额超限。
 */
function installStorageStub({ failGet = false, failSet = false } = {}) {
  const store = new Map()
  const stub = {
    getItem: key => {
      if (failGet) throw new Error('storage unavailable')
      return store.has(key) ? store.get(key) : null
    },
    setItem: (key, value) => {
      if (failSet) throw new Error('quota exceeded')
      store.set(key, String(value))
    },
    removeItem: key => store.delete(key),
    clear: () => store.clear()
  }
  globalThis.localStorage = stub
  return { stub, store }
}

test('reads default layout when localStorage is unavailable', () => {
  const previous = globalThis.localStorage
  delete globalThis.localStorage
  try {
    assert.deepEqual(readPanelLayout(), { leftSidebarCollapsed: false, vizWidth: null })
  } finally {
    if (previous !== undefined) globalThis.localStorage = previous
  }
})

test('reads persisted collapsed state and width', () => {
  const { store } = installStorageStub()
  try {
    store.set(PANEL_LAYOUT_STORAGE_KEY, JSON.stringify({ leftSidebarCollapsed: true, vizWidth: 42.5 }))
    assert.deepEqual(readPanelLayout(), { leftSidebarCollapsed: true, vizWidth: 42.5 })
  } finally {
    delete globalThis.localStorage
  }
})

test('falls back to defaults on corrupt JSON or non-finite width', () => {
  const { store } = installStorageStub()
  try {
    store.set(PANEL_LAYOUT_STORAGE_KEY, '{not json')
    assert.deepEqual(readPanelLayout(), { leftSidebarCollapsed: false, vizWidth: null })

    store.set(PANEL_LAYOUT_STORAGE_KEY, JSON.stringify({ vizWidth: '60%' }))
    const layout = readPanelLayout()
    assert.equal(layout.leftSidebarCollapsed, false)
    assert.equal(layout.vizWidth, null)
  } finally {
    delete globalThis.localStorage
  }
})

test('writes merge with the persisted layout', () => {
  const { store } = installStorageStub()
  try {
    writePanelLayout({ vizWidth: 38 })
    writePanelLayout({ leftSidebarCollapsed: true })
    assert.deepEqual(readPanelLayout(), { leftSidebarCollapsed: true, vizWidth: 38 })
    assert.deepEqual(
      JSON.parse(store.get(PANEL_LAYOUT_STORAGE_KEY)),
      { leftSidebarCollapsed: true, vizWidth: 38 }
    )
  } finally {
    delete globalThis.localStorage
  }
})

test('write failures are swallowed instead of breaking panel interactions', () => {
  installStorageStub({ failSet: true })
  try {
    assert.doesNotThrow(() => writePanelLayout({ vizWidth: 45 }))
    assert.deepEqual(readPanelLayout(), { leftSidebarCollapsed: false, vizWidth: null })
  } finally {
    delete globalThis.localStorage
  }
})

test('read failures fall back to defaults instead of throwing', () => {
  installStorageStub({ failGet: true })
  try {
    assert.deepEqual(readPanelLayout(), { leftSidebarCollapsed: false, vizWidth: null })
  } finally {
    delete globalThis.localStorage
  }
})

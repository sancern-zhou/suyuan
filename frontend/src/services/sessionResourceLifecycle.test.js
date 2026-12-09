import assert from 'node:assert/strict'
import test from 'node:test'

import { createResourceStoreHarness } from '../stores/sessionResourceStore.js'
import {
  applyResourceStreamEvent,
  chooseRestoredResource
} from './sessionResourceLifecycle.js'

const resource = (overrides = {}) => ({
  resource_id: 'report', group_id: 'report-group', relation: 'primary',
  kind: 'file', role: 'report', renderer: 'file', format: 'docx', status: 'active',
  version: 1, updated_at: '2026-08-01T10:00:00Z',
  ...overrides
})

test('delegates only unified resource change events to the catalog store', async () => {
  const events = []
  const store = { onResourcesChanged: async event => events.push(event) }

  await applyResourceStreamEvent(store, { type: 'resources_changed', data: { session_id: 'session-a', resource_version: 4 } })
  await applyResourceStreamEvent(store, { type: 'complete', data: { session_id: 'session-a' } })

  assert.deepEqual(events, [{ session_id: 'session-a', resource_version: 4 }])
})

test('chooseRestoredResource returns no preview for an empty catalog', () => {
  const store = createResourceStoreHarness()
  store.activateSession('session-a')
  assert.equal(chooseRestoredResource(store, 'session-a'), null)
})

test('catalog refresh preserves a valid user-selected product', () => {
  const store = createResourceStoreHarness()
  store.activateSession('session-a')
  store.sessions['session-a'].resources = [
    resource({ resource_id: 'older', group_id: 'older', updated_at: '2026-08-01T09:00:00Z' }),
    resource({ resource_id: 'newer', group_id: 'newer', updated_at: '2026-08-01T11:00:00Z' })
  ]
  store.selectResource('session-a', 'older', 'document-picker')

  const restored = chooseRestoredResource(store, 'session-a')

  assert.equal(restored.resource.resource_id, 'older')
  assert.equal(store.selectedResource('session-a').resource_id, 'older')
})

test('catalog refresh keeps the selected group when its preview version changes', () => {
  const store = createResourceStoreHarness()
  store.activateSession('session-a')
  store.sessions['session-a'].resources = [
    resource({ resource_id: 'new-preview', group_id: 'selected-group', version: 2 }),
    resource({ resource_id: 'unrelated', group_id: 'unrelated', updated_at: '2026-08-01T12:00:00Z' })
  ]
  store.sessions['session-a'].selectedGroupId = 'selected-group'
  store.sessions['session-a'].selectedResourceId = 'old-preview'
  store.sessions['session-a'].selectionOrigin = 'document-picker'

  const restored = chooseRestoredResource(store, 'session-a')

  assert.equal(restored.resource.resource_id, 'new-preview')
  assert.equal(store.sessionState('session-a').selectionOrigin, 'document-picker')
})

test('catalog refresh replaces an inactive selected version with its active group preview', () => {
  const store = createResourceStoreHarness()
  store.activateSession('session-a')
  store.sessions['session-a'].resources = [
    resource({ resource_id: 'old', group_id: 'selected-group', status: 'superseded', version: 1 }),
    resource({ resource_id: 'active', group_id: 'selected-group', version: 2 })
  ]
  store.sessions['session-a'].selectedGroupId = 'selected-group'
  store.sessions['session-a'].selectedResourceId = 'old'
  store.sessions['session-a'].selectionOrigin = 'document-picker'

  const restored = chooseRestoredResource(store, 'session-a')

  assert.equal(restored.resource.resource_id, 'active')
  assert.equal(store.selectedResource('session-a').resource_id, 'active')
})

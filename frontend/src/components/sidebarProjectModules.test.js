import assert from 'node:assert/strict'
import { test } from 'node:test'

import { filterSidebarModules } from './sidebarProjectModules.js'


test('sidebar excludes modules owned by disabled business modules', () => {
  const modules = [
    { id: 'new-task' },
    { id: 'air-map', requiredModule: 'atmosphere' },
    { id: 'noise-map', requiredModule: 'noise' }
  ]

  assert.deepEqual(
    filterSidebarModules(modules, moduleId => moduleId === 'noise').map(item => item.id),
    ['new-task', 'noise-map']
  )
})


test('sidebar hides feature-gated entries unless the project enables the feature', () => {
  const modules = [
    { id: 'new-task' },
    { id: 'example', requiredFeature: 'example_feature' }
  ]

  assert.deepEqual(
    filterSidebarModules(modules, () => true, feature => feature === 'example_feature').map(item => item.id),
    ['new-task', 'example']
  )
  // 未启用该功能的项目不显示入口。
  assert.deepEqual(
    filterSidebarModules(modules, () => true).map(item => item.id),
    ['new-task']
  )
})

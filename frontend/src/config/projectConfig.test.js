import assert from 'node:assert/strict'
import { test } from 'node:test'

import { createProjectConfig } from './projectConfig.js'


test('project config exposes module and feature predicates', () => {
  const config = createProjectConfig({
    schemaVersion: 1,
    project: 'demo',
    modules: ['core', 'noise'],
    frontend: {
      theme: 'demo',
      brandName: '演示项目',
      brandLink: 'http://portal.example/#/platform/platformSelection',
      features: { noiseMap: true, era5HistoricalBackfill: false },
      agentModes: ['assistant', 'query'],
      defaultAgentMode: 'query',
      agentPlatformLayout: 'coordinator',
      coordinator: {
        name: '小助',
        stationImageUrl: '/project-assets/demo/station.png',
        quickPrompts: [{ label: '查数据', prompt: '查询今天数据', mode: 'query' }],
        attentionTaskIds: ['task-1'],
        routes: [{ mode: 'query', keywords: ['查询'] }]
      },
      agentScenes: ['monitoring'],
      agentSceneOverrides: { monitoring: { name: '监测分析', description: '环境数据研判', modeIds: ['query', 'assistant'] } },
      sidebarAgentModes: ['query', 'knowledge']
    }
  })

  assert.equal(config.hasModule('noise'), true)
  assert.equal(config.hasModule('atmosphere'), false)
  assert.equal(config.hasFeature('noiseMap'), true)
  assert.equal(config.hasFeature('missing'), false)
  assert.equal(config.isFeatureEnabled('era5HistoricalBackfill', true), false)
  assert.equal(config.isFeatureEnabled('unspecified', true), true)
  assert.equal(config.brandName, '演示项目')
  assert.equal(config.brandLink, 'http://portal.example/#/platform/platformSelection')
  assert.deepEqual(config.agentModeIds, ['assistant', 'query'])
  assert.equal(config.defaultAgentMode, 'query')
  assert.equal(config.agentPlatformLayout, 'coordinator')
  assert.equal(config.coordinator.name, '小助')
  assert.equal(config.coordinator.stationImageUrl, '/project-assets/demo/station.png')
  assert.equal(config.coordinator.quickPrompts[0].mode, 'query')
  assert.deepEqual(config.agentScenes, ['monitoring'])
  // 场景覆盖支持按项目定制名称与简介，未声明字段不落键。
  assert.deepEqual(config.agentSceneOverrides, {
    monitoring: { name: '监测分析', description: '环境数据研判', modeIds: ['query', 'assistant'] }
  })
  assert.deepEqual(config.sidebarAgentModes, ['query', 'knowledge'])
  assert.throws(() => { config.agentSceneOverrides.monitoring.name = '改名' })
})

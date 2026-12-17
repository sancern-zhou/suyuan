import assert from 'node:assert/strict'
import { test } from 'node:test'

import { createProjectConfig, resolveDefaultAssistantEntry } from './projectConfig.js'


test('project config exposes module and feature predicates', () => {
  const config = createProjectConfig({
    schemaVersion: 1,
    project: 'demo',
    modules: ['core', 'noise'],
    frontend: {
      theme: 'demo',
      brandName: '演示项目',
      features: { noiseMap: true, era5HistoricalBackfill: false },
      agentModes: ['assistant', 'query'],
      defaultAgentMode: 'query',
      defaultAssistantEntry: 'noise_general',
      agentPlatformLayout: 'scenes',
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
  assert.deepEqual(config.agentModeIds, ['assistant', 'query'])
  assert.equal(config.defaultAgentMode, 'query')
  assert.equal(config.defaultAssistantEntry, 'noise_general')
  assert.equal(config.agentPlatformLayout, 'scenes')
  assert.deepEqual(config.agentScenes, ['monitoring'])
  // 场景覆盖支持按项目定制名称与简介，未声明字段不落键。
  assert.deepEqual(config.agentSceneOverrides, {
    monitoring: { name: '监测分析', description: '环境数据研判', modeIds: ['query', 'assistant'] }
  })
  assert.deepEqual(config.sidebarAgentModes, ['query', 'knowledge'])
  assert.throws(() => { config.agentSceneOverrides.monitoring.name = '改名' })
})


test('default assistant entry prefers project declaration and falls back to general', () => {
  const configured = createProjectConfig({
    schemaVersion: 1,
    project: 'demo',
    modules: ['core'],
    frontend: {
      theme: 'default',
      brandName: 'Demo',
      features: {},
      agentModes: ['assistant'],
      defaultAgentMode: 'assistant',
      defaultAssistantEntry: 'noise_general'
    }
  })
  const fallback = createProjectConfig({
    schemaVersion: 1,
    project: 'demo',
    modules: ['core'],
    frontend: {
      theme: 'default',
      brandName: 'Demo',
      features: {},
      agentModes: ['assistant'],
      defaultAgentMode: 'assistant'
    }
  })

  assert.equal(resolveDefaultAssistantEntry(configured, [{ id: 'noise_general' }]), 'noise_general')
  assert.equal(resolveDefaultAssistantEntry(configured, []), 'noise_general')
  assert.equal(resolveDefaultAssistantEntry(configured, [{ id: 'other' }]), 'general')
  assert.equal(resolveDefaultAssistantEntry(fallback, []), 'general')
})

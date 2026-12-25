import assert from 'node:assert/strict'
import { mkdirSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { test } from 'node:test'

import { loadProjectBuildConfig } from './projectManifest.mjs'


const repoRoot = resolve(import.meta.dirname, '../..')


test('default project enables core and legacy', () => {
  const config = loadProjectBuildConfig({ projectId: 'default', repoRoot })

  assert.equal(config.project, 'default')
  assert.deepEqual(config.modules, ['core', 'legacy'])
  assert.deepEqual(config.frontend, {
    theme: 'default',
    brandName: '风清气智',
    brandLink: null,
    assistantName: null,
    defaultModelTier: null,
    assistantLanding: false,
    features: {},
    agentModes: ['assistant', 'ppt', 'expert', 'query', 'report', 'board', 'ops'],
    defaultAgentMode: 'assistant',
    workbenchModes: [],
    steerableFollowupModes: [],
    agentModeOverrides: {},
    agentSceneOverrides: {},
    agentPlatformLayout: 'scenes',
    coordinator: null,
    agentScenes: [],
    sidebarAgentModes: ['query'],
    platformGuide: null
  })
})


test('jiangsu operations project exposes its dedicated operations modes', () => {
  const config = loadProjectBuildConfig({ projectId: 'jiangsu-ops', repoRoot })
  assert.deepEqual(config.frontend.agentModes, [
    'assistant', 'ops', 'jiangsu_query', 'knowledge', 'smart_inspection', 'operations_analysis',
    'device_control', 'station_fault_diagnosis', 'smart_event_external', 'smart_event_instrument',
    'jiangsu_work_order_review_chat', 'jiangsu_smart_event_chat'
  ])
  assert.equal(config.frontend.defaultAgentMode, 'ops')
  assert.equal(config.frontend.brandName, '苏环运智')
  assert.equal(config.frontend.brandLink, 'http://sdwan.suncereltd.cn:26013/#/platform/platformSelection')
  // 江苏部署决策：助手人设「苏小环」+ 默认档位自动档（yaml 键经 camelize 透传）。
  assert.equal(config.frontend.assistantName, '苏小环')
  assert.equal(config.frontend.defaultModelTier, 'auto')
  assert.equal(config.frontend.agentModeOverrides.ops.name, '工单审核模式')
  assert.equal(config.frontend.agentModeOverrides.ops.shortName, '智能工单审核')
  assert.equal(config.frontend.agentModeOverrides.jiangsu_query.name, '运维问数生图智能体')
  assert.equal(config.frontend.agentModeOverrides.jiangsu_query.tags.includes('问数生图'), true)
  assert.equal(config.frontend.agentModeOverrides.knowledge.name, '江苏知识问答智能体')
})




test('unsafe project identifiers fail before file access', () => {
  assert.throws(
    () => loadProjectBuildConfig({ projectId: '../secret', repoRoot }),
    /invalid project identifier/
  )
})

test('unknown agent scene ids fail validation', () => {
  const tempRoot = resolve(import.meta.dirname, '../../../tmp/opencode/manifest-test')
  mkdirSync(resolve(tempRoot, 'projects/demo'), { recursive: true })
  mkdirSync(resolve(tempRoot, 'modules'), { recursive: true })
  writeFileSync(resolve(tempRoot, 'projects/demo/project.yaml'), [
    'schema_version: 1',
    'project: demo',
    'frontend:',
    '  agent_scenes: [parking]',
    ''
  ].join('\n'))

  assert.throws(
    () => loadProjectBuildConfig({ projectId: 'demo', repoRoot: tempRoot }),
    /unknown agent scene/
  )
})

test('brand link must be a string when present', () => {
  const tempRoot = resolve(import.meta.dirname, '../../../tmp/opencode/manifest-test')
  mkdirSync(resolve(tempRoot, 'projects/demo'), { recursive: true })
  mkdirSync(resolve(tempRoot, 'modules'), { recursive: true })
  writeFileSync(resolve(tempRoot, 'projects/demo/project.yaml'), [
    'schema_version: 1',
    'project: demo',
    'frontend:',
    '  brand_link: 123',
    ''
  ].join('\n'))

  assert.throws(
    () => loadProjectBuildConfig({ projectId: 'demo', repoRoot: tempRoot }),
    /brand_link must be a string/
  )
})

test('sidebar agent modes must be declared agent modes', () => {
  const tempRoot = resolve(import.meta.dirname, '../../../tmp/opencode/manifest-test')
  mkdirSync(resolve(tempRoot, 'projects/demo'), { recursive: true })
  mkdirSync(resolve(tempRoot, 'modules'), { recursive: true })
  writeFileSync(resolve(tempRoot, 'projects/demo/project.yaml'), [
    'schema_version: 1',
    'project: demo',
    'frontend:',
    '  agent_modes: [query]',
    '  sidebar_agent_modes: [query, expert]',
    ''
  ].join('\n'))

  assert.throws(
    () => loadProjectBuildConfig({ projectId: 'demo', repoRoot: tempRoot }),
    /must be declared in frontend\.agent_modes/
  )
})

test('sidebar agent modes accept the assistant entry backing the new task shortcut', () => {
  const tempRoot = resolve(import.meta.dirname, '../../../tmp/opencode/manifest-test')
  mkdirSync(resolve(tempRoot, 'projects/demo'), { recursive: true })
  mkdirSync(resolve(tempRoot, 'modules'), { recursive: true })
  writeFileSync(resolve(tempRoot, 'projects/demo/project.yaml'), [
    'schema_version: 1',
    'project: demo',
    'frontend:',
    '  agent_modes: [assistant]',
    '  sidebar_agent_modes: [assistant]',
    ''
  ].join('\n'))

  const config = loadProjectBuildConfig({ projectId: 'demo', repoRoot: tempRoot })
  assert.deepEqual(config.frontend.sidebarAgentModes, ['assistant'])
})

test('unknown agent scene override ids fail validation', () => {
  const tempRoot = resolve(import.meta.dirname, '../../../tmp/opencode/manifest-test')
  mkdirSync(resolve(tempRoot, 'projects/demo'), { recursive: true })
  mkdirSync(resolve(tempRoot, 'modules'), { recursive: true })
  writeFileSync(resolve(tempRoot, 'projects/demo/project.yaml'), [
    'schema_version: 1',
    'project: demo',
    'frontend:',
    '  agent_scene_overrides:',
    '    parking:',
    '      mode_ids: [query]',
    ''
  ].join('\n'))

  assert.throws(
    () => loadProjectBuildConfig({ projectId: 'demo', repoRoot: tempRoot }),
    /unknown agent scene override/
  )
})

test('agent scene override mode ids must reference known modes', () => {
  const tempRoot = resolve(import.meta.dirname, '../../../tmp/opencode/manifest-test')
  mkdirSync(resolve(tempRoot, 'projects/demo'), { recursive: true })
  mkdirSync(resolve(tempRoot, 'modules'), { recursive: true })
  writeFileSync(resolve(tempRoot, 'projects/demo/project.yaml'), [
    'schema_version: 1',
    'project: demo',
    'frontend:',
    '  agent_scene_overrides:',
    '    monitoring:',
    '      mode_ids: [query, parking]',
    ''
  ].join('\n'))

  assert.throws(
    () => loadProjectBuildConfig({ projectId: 'demo', repoRoot: tempRoot }),
    /unknown agent mode/
  )
})

test('agent scene overrides accept project-scoped name and description', () => {
  const tempRoot = resolve(import.meta.dirname, '../../../tmp/opencode/manifest-test')
  mkdirSync(resolve(tempRoot, 'projects/demo'), { recursive: true })
  mkdirSync(resolve(tempRoot, 'modules'), { recursive: true })
  writeFileSync(resolve(tempRoot, 'projects/demo/project.yaml'), [
    'schema_version: 1',
    'project: demo',
    'frontend:',
    '  agent_scene_overrides:',
    '    office:',
    '      name: 日常办公',
    '      description: 日常事务办理与内容创作',
    '    monitoring:',
    '      mode_ids: [query]',
    ''
  ].join('\n'))

  const config = loadProjectBuildConfig({ projectId: 'demo', repoRoot: tempRoot })
  assert.deepEqual(config.frontend.agentSceneOverrides, {
    office: { modeIds: [], name: '日常办公', description: '日常事务办理与内容创作' },
    monitoring: { modeIds: ['query'] }
  })
})

test('agent scene override name and description must be non-empty strings', () => {
  const tempRoot = resolve(import.meta.dirname, '../../../tmp/opencode/manifest-test')
  mkdirSync(resolve(tempRoot, 'projects/demo'), { recursive: true })
  mkdirSync(resolve(tempRoot, 'modules'), { recursive: true })
  writeFileSync(resolve(tempRoot, 'projects/demo/project.yaml'), [
    'schema_version: 1',
    'project: demo',
    'frontend:',
    '  agent_scene_overrides:',
    '    office:',
    '      name: "  "',
    ''
  ].join('\n'))

  assert.throws(
    () => loadProjectBuildConfig({ projectId: 'demo', repoRoot: tempRoot }),
    /agent_scene_overrides\.office\.name must be a non-empty string/
  )
})

test('private workbench modes require a binding, tools and prompt', () => {
  const root = resolve(import.meta.dirname, '../../../tmp/opencode/manifest-workbench')
  mkdirSync(resolve(root, 'projects/demo'), { recursive: true })
  mkdirSync(resolve(root, 'modules'), { recursive: true })
  const yaml = resolve(root, 'projects/demo/project.yaml')
  const base = [
    'schema_version: 1', 'project: demo', 'frontend:', '  agent_modes: [query, review_chat]',
    'backend:', '  admin_workbench_modes: {review_chat: {workbench_id: demo, kind: order}}',
    '  agent_mode_tools: {review_chat: [read_file]}'
  ]
  const load = () => loadProjectBuildConfig({ projectId: 'demo', repoRoot: root })
  writeFileSync(yaml, base.join('\n'))
  assert.throws(load, /unknown agent mode/)
  writeFileSync(yaml, [...base, '  mode_prompt_files: {review_chat: review.md}'].join('\n'))
  assert.deepEqual(load().frontend.agentModes, ['query', 'review_chat'])
})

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
    agentScenes: [],
    sidebarAgentModes: ['query'],
    platformGuide: null
  })
})


test('xuchang project enables only its declared business modules', () => {
  const config = loadProjectBuildConfig({ projectId: 'xuchang', repoRoot })

  assert.deepEqual(config.modules, ['core', 'legacy', 'satellite', 'shared-conversations', 'xuchang-air-quality', 'xuchang-satellite'])
  assert.deepEqual(config.frontend.agentModes, ['assistant', 'query', 'knowledge', 'expert', 'report'])
  assert.equal(config.frontend.defaultAgentMode, 'query')
  assert.equal(config.frontend.agentPlatformLayout, 'scenes')
  assert.deepEqual(config.frontend.agentScenes, ['monitoring'])
  assert.deepEqual(config.frontend.agentSceneOverrides, {
    monitoring: { modeIds: ['assistant', 'query', 'knowledge', 'expert', 'report'] }
  })
  assert.deepEqual(config.frontend.sidebarAgentModes, [])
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

import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  buildPlusMenuSkillRows,
  extractAssistantEntryLabel,
  extractPluginToggleMessage,
  normalizePlusMenuPlugins,
  resolvePlusMenuSection
} from './inputBoxPlusMenu.js'

test('plus menu sections fall back to main on unknown section', () => {
  assert.equal(resolvePlusMenuSection('main'), 'main')
  assert.equal(resolvePlusMenuSection('plugins'), 'plugins')
  assert.equal(resolvePlusMenuSection('skills'), 'skills')
  assert.equal(resolvePlusMenuSection('nope'), 'main')
  assert.equal(resolvePlusMenuSection(undefined), 'main')
})

test('plugin rows keep entry-scoped enablement and conflict reasons', () => {
  const rows = normalizePlusMenuPlugins({
    data: {
      plugins: [
        {
          id: 'air_monitoring',
          name: '广东空气质量监测',
          description: '监测取数',
          risk: 'read',
          enabled: true,
          disabled_reason: null
        },
        {
          id: 'report_publish',
          name: '报告发布',
          description: '',
          enabled: false,
          disabled_reason: { reason: 'dependency_not_enabled', detail: '请先启用依赖插件：报告包' }
        },
        { id: '', name: '无效行' }
      ]
    }
  })

  assert.deepEqual(rows, [
    {
      id: 'air_monitoring',
      name: '广东空气质量监测',
      description: '监测取数',
      risk: 'read',
      enabled: true,
      disabledReason: null
    },
    {
      id: 'report_publish',
      name: '报告发布',
      description: '',
      risk: 'read',
      enabled: false,
      disabledReason: { reason: 'dependency_not_enabled', detail: '请先启用依赖插件：报告包' }
    }
  ])
  assert.deepEqual(normalizePlusMenuPlugins(null), [])
})

test('entry label resolves current entry name and defaults to 综合', () => {
  const payload = {
    data: {
      current_entry: 'monitoring',
      entries: [
        { id: 'monitoring', name: '监测分析' },
        { id: 'operations', name: '运维管理' }
      ]
    }
  }
  assert.equal(extractAssistantEntryLabel(payload), '监测分析')
  assert.equal(extractAssistantEntryLabel({ data: { current_entry: 'general', entries: payload.data.entries } }), '综合')
  assert.equal(extractAssistantEntryLabel({ data: { current_entry: 'missing', entries: payload.data.entries } }), '综合')
  assert.equal(extractAssistantEntryLabel(null), '综合')
})

test('plugin toggle failures surface the server reason and blockers', () => {
  assert.equal(
    extractPluginToggleMessage({
      message: '更新插件状态失败',
      detail: { error: 'dependency_not_enabled', message: '请先启用依赖插件：报告包', plugins: ['report_package'] }
    }),
    '请先启用依赖插件：报告包（report_package）'
  )
  assert.equal(
    extractPluginToggleMessage({ message: '更新插件状态失败: Internal Server Error' }),
    '更新插件状态失败: Internal Server Error'
  )
  assert.equal(extractPluginToggleMessage({}), '开关生效失败，请稍后重试')
  assert.equal(extractPluginToggleMessage(null), '开关生效失败，请稍后重试')
})

test('skill rows keep incompatible skills visible with missing-tool titles', () => {
  const rows = buildPlusMenuSkillRows([
    { id: 'a', name: '技能A', description: '可用', compatible: true, missingTools: [] },
    { id: 'b', name: '技能B', description: '缺工具', compatible: false, missingTools: ['read_docx', 'read_pptx'] },
    { id: 'c', name: '技能C', description: '默认兼容' }
  ])

  assert.equal(rows.length, 3)
  assert.deepEqual(
    rows[1],
    { id: 'b', name: '技能B', description: '缺工具', compatible: false, disabledTitle: '当前模式缺少：read_docx、read_pptx' }
  )
  assert.equal(rows[2].compatible, true)
  assert.equal(rows[2].disabledTitle, '')
  assert.deepEqual(buildPlusMenuSkillRows(null), [])
})

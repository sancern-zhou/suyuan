import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'

const here = dirname(fileURLToPath(import.meta.url))
const read = relative => readFile(resolve(here, relative), 'utf8')

test('every settings menu entry declares settingsGroup so it cannot be filtered out', async () => {
  // 回归：管理入口配好了 name/adminOnly/requiredFeature，但系统管理
  // 菜单当时另有一份 id 白名单，白名单没同步 → 管理员登录后根本看不到入口。
  // 现在成员资格由入口自己的 settingsGroup 声明，这里守住"声明了就该出现"。
  const sidebar = await read('../../components/AssistantSidebar.vue')
  const block = sidebar.slice(sidebar.indexOf('const allModules'), sidebar.indexOf('const modules = filterSidebarModules'))
  const entries = [...block.matchAll(/\{\s*id: '([^']+)'([\s\S]*?)\n  \}/g)]
    .map(([, id, body]) => ({ id, body }))
  assert.ok(entries.length > 10, 'sidebar entry scan found too few entries')

  const inSettings = entries.filter(item => /settingsGroup: true/.test(item.body))
  // 原有八个管理入口 + 调用轨迹评测
  assert.deepEqual(inSettings.map(item => item.id).sort(), [
    'evaluation-trajectory', 'fetchers', 'file-manager', 'plugin-management',
    'quick-prompts-management', 'scheduled-tasks', 'session-history',
    'skills-management', 'tools-management'
  ])
  // 菜单成员资格只由 settingsGroup 决定，不能再回退到 id 白名单。
  assert.match(sidebar, /\.filter\(module => module\.settingsGroup\)/)
  assert.doesNotMatch(sidebar, /SETTINGS_MODULE_IDS/)
})

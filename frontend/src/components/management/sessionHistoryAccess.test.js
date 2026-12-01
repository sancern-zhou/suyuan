import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

import {
  historyRowLabels,
  isAdminUser,
  preserveCatalogFields,
  sidebarOwnerBadge
} from './sessionHistoryAccess.js'

test('catalog fields survive session history merges', () => {
  const merged = preserveCatalogFields(
    { session_id: 's1', source: 'knowledge_qa', owner_username: 'alice' },
    { session_id: 's1', query: 'hello' }
  )

  assert.equal(merged.source, 'knowledge_qa')
  assert.equal(merged.owner_username, 'alice')
})

test('administrator labels include source and owner', () => {
  assert.deepEqual(
    historyRowLabels(
      { source: 'web', owner_display_name: 'Alice', owner_username: 'alice' },
      true
    ),
    { source: 'Web', owner: 'Alice（alice）', readOnly: false }
  )
})

test('social conversations are labelled read-only without exposing owner to users', () => {
  assert.deepEqual(
    historyRowLabels(
      { source: 'social', owner_display_name: 'Alice', read_only_on_web: true },
      false
    ),
    { source: '微信', owner: '', readOnly: true }
  )
})

test('admin detection accepts backend isAdmin and platform administrator roles', () => {
  assert.equal(isAdminUser({ isAdmin: true }), true)
  assert.equal(isAdminUser({ admin: true }), true)
  assert.equal(isAdminUser({ roleCodes: ['SUYUAN_ADMIN'] }), true)
  assert.equal(isAdminUser({ isAdmin: false, roleCodes: ['viewer'] }), false)
  assert.equal(isAdminUser(null), false)
})

test('sidebar owner badge shows display name only for other users conversations', () => {
  assert.equal(
    sidebarOwnerBadge(
      { owner_user_id: 'u2', owner_display_name: '张三', owner_username: 'zhangsan' },
      'u1'
    ),
    '张三'
  )
  assert.equal(
    sidebarOwnerBadge(
      { owner_user_id: 'u1', owner_display_name: '张三', owner_username: 'zhangsan' },
      'u1'
    ),
    ''
  )
})

test('sidebar owner badge falls back to account and hides unowned sessions', () => {
  assert.equal(
    sidebarOwnerBadge({ owner_user_id: 'u2', owner_username: 'zhangsan' }, 'u1'),
    'zhangsan'
  )
  assert.equal(sidebarOwnerBadge({ query: '新对话' }, 'u1'), '')
  // 当前用户未知(如鉴权引导未完成)时不隐藏归属
  assert.equal(sidebarOwnerBadge({ owner_user_id: 'u2', owner_username: 'zhangsan' }, ''), 'zhangsan')
})

test('sidebar owner badge shows the owner of every conversation for administrators', () => {
  assert.equal(
    sidebarOwnerBadge(
      { owner_user_id: 'u1', owner_display_name: 'Alice', owner_username: 'alice' },
      'u1',
      { includeCurrentUser: true }
    ),
    'Alice'
  )
  assert.equal(
    sidebarOwnerBadge(
      { owner_user_id: 'u2', owner_username: 'bob' },
      'u1',
      { includeCurrentUser: true }
    ),
    'bob'
  )
})

test('session history panel receives the backend isAdmin flag instead of an admin alias', async () => {
  const source = await readFile(
    new URL('../reactAnalysis/MainLayout.vue', import.meta.url),
    'utf8'
  )

  assert.match(source, /isAdminUser\(auth\.user\)/)
  assert.match(source, /:is-admin="isAdmin"/)
  assert.doesNotMatch(source, /:is-admin="auth\.user\?\.admin === true"/)
})

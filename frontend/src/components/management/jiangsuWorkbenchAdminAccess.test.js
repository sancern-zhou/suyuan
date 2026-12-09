import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'

// 新增的审核工作台仅管理员可见：定义声明 adminOnly，侧栏按 isAdminUser 统一过滤。
// 判定口径在 sessionHistoryAccess.js 的 isAdminUser（isAdmin/admin === true 或
// roleCodes 含 SUYUAN_ADMIN），与设置菜单里「常用问题」「文件管理」的 adminOnly 同一口径。
const read = name => fs.readFileSync(path.join(import.meta.dirname, name), 'utf8')

test('两个审核工作台声明 adminOnly，侧栏按同一口径过滤', () => {
  for (const name of ['jiangsuFaultWorkOrderReviewWorkbench.js', 'jiangsuSmartEventWorkbench.js']) {
    assert.match(read(name), /adminOnly: true/, name)
  }
  const sidebar = read('../AssistantSidebar.vue')
  assert.match(sidebar, /import \{ isAdminUser, sidebarOwnerBadge \} from '\.\/management\/sessionHistoryAccess\.js'/)
  assert.match(sidebar, /workbench => !workbench\.adminOnly \|\| isAdmin\.value/)
})

import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'

// 两个审核工作台向所有登录用户开放：定义不再声明 adminOnly，侧栏对可选声明 adminOnly 的入口仍按
// isAdminUser 统一过滤（口径同为 isAdmin/admin === true 或 roleCodes 含 SUYUAN_ADMIN）。
const read = name => fs.readFileSync(path.join(import.meta.dirname, name), 'utf8')

test('两个审核工作台不声明 adminOnly，普通用户可见', () => {
  for (const name of ['jiangsuFaultWorkOrderReviewWorkbench.js', 'jiangsuSmartEventWorkbench.js']) {
    assert.doesNotMatch(read(name), /adminOnly/, name)
  }
  const sidebar = read('../AssistantSidebar.vue')
  assert.match(sidebar, /import \{ isAdminUser, sidebarOwnerBadge \} from '\.\/management\/sessionHistoryAccess\.js'/)
  assert.match(sidebar, /workbench => !workbench\.adminOnly \|\| isAdmin\.value/)
})

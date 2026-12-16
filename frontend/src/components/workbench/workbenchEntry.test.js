import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'

// 工作台是全页工作区：从侧栏进入时收起左边栏，把宽度让给队列。
// 收起要写在 resetPanelState 之后（它会把边栏恢复展开）；离开时各入口的 resetPanelState 负责恢复。
test('entering a workbench collapses the left sidebar', () => {
  const view = fs.readFileSync(path.join(import.meta.dirname, '../../views/ReactAnalysisView.vue'), 'utf8')
  assert.match(view, /actionId\?\.type === 'workbench'\) \{[\s\S]*?resetPanelState\(\)\s*\r?\n\s*(?:\/\/[^\n]*\r?\n\s*)?leftSidebarCollapsed\.value = true\s*\r?\n\s*workbenchId\.value = actionId\.workbenchId\s*\r?\n\s*workspace\.value = 'workbench'/)
})

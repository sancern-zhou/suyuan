import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'

const here = dirname(fileURLToPath(import.meta.url))
const read = relative => readFile(resolve(here, relative), 'utf8')

// 这些契约保证评测标注页在任何项目里都只在管理员且启用功能开关时出现，
// 并且页面调用的接口与服务端路由前缀一致（跨文件契约，无法靠单元测试覆盖）。
test('evaluation page is admin-only and behind the project feature flag', async () => {
  const sidebar = await read('../../components/AssistantSidebar.vue')
  assert.ok(sidebar.includes("id: 'ops-audit-evaluation'"), 'sidebar entry missing')
  const entry = sidebar.slice(sidebar.indexOf("id: 'ops-audit-evaluation'"), sidebar.indexOf("id: 'ops-audit-evaluation'") + 400)
  assert.match(entry, /adminOnly: true/)
  assert.match(entry, /requiredFeature: 'ops_audit_evaluation'/)
  assert.match(sidebar, /filterSidebarModules\(allModules, projectConfig\.hasModule, projectConfig\.hasFeature\)/)
})

test('management panel is mounted and routed from the sidebar action', async () => {
  const layout = await read('../reactAnalysis/MainLayout.vue')
  assert.match(layout, /OpsAuditEvaluationPanel/)
  assert.match(layout, /managementPanel === 'ops-audit-evaluation'/)
  const view = await read('../../views/ReactAnalysisView.vue')
  assert.match(view, /case 'ops-audit-evaluation':\s*\n\s*showManagementPanel\('ops-audit-evaluation'\)/)
})

test('page keeps the labeling flow: worklist, evidence, verdict submission, scoring', async () => {
  const panel = await read('./OpsAuditEvaluationPanel.vue')
  assert.match(panel, /getWorklist\(/)
  assert.match(panel, /getCase\(/)
  assert.match(panel, /submitLabels\(/)
  assert.match(panel, /submitScore\(/)
  assert.match(panel, /OpsAuditEvidence/)
  // 判定会生成新的数据集版本，提交后必须切换到该版本继续标注。
  assert.match(panel, /selectedDatasetId\.value = result\.dataset_id/)
})

test('api module calls the guangdong evaluation prefix', async () => {
  const api = await read('../../api/opsAuditEvaluation.js')
  assert.match(api, /const BASE = `\$\{API_BASE_URL\}\/gd\/ops-audit-evaluation`/)
  for (const fn of ['listAuditTasks', 'freezeDataset', 'getDiagnostics', 'getWorklist', 'submitLabels', 'submitScore', 'listRuns']) {
    assert.match(api, new RegExp(`export const ${fn} =`), fn)
  }
})

test('evidence component has no project-specific branding leakage', async () => {
  const evidence = await read('./OpsAuditEvidence.vue')
  assert.doesNotMatch(evidence, /苏环智管/)
  // 品牌色走设计变量，不写死色值以外的主题名。
  assert.match(evidence, /var\(--text-1/)
})

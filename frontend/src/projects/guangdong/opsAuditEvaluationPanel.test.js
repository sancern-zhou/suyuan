import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'

const here = dirname(fileURLToPath(import.meta.url))
const read = relative => readFile(resolve(here, relative), 'utf8')

test('Guangdong evaluation requires legacy, feature and administrator access', async () => {
  const entry = await read('./management.js')
  assert.match(entry, /id: 'ops-audit-evaluation'/)
  assert.match(entry, /component: OpsAuditEvaluationPanel/)
  assert.match(entry, /settingsGroup: true/)
  assert.match(entry, /isAction: true/)
  assert.match(entry, /adminOnly: true/)
  assert.match(entry, /requiredModule: 'legacy'/)
  assert.match(entry, /requiredFeature: 'ops_audit_evaluation'/)
  const sidebar = await read('../../components/AssistantSidebar.vue')
  assert.match(sidebar, /\.\.\.projectPanels,/)
  assert.match(sidebar, /!module.adminOnly \|\| isAdmin.value/)
  const layout = await read('../../components/reactAnalysis/MainLayout.vue')
  assert.match(layout, /!panel.adminOnly \|\| isAdmin.value/)
  assert.match(layout, /:is="activeProjectPanel.component"/)
  const view = await read('../../views/ReactAnalysisView.vue')
  assert.match(view, /projectPanels.some\(panel => panel.id === actionId\)[\s\S]*?showManagementPanel\(actionId\)/)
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
  const api = await read('./opsAuditEvaluation.js')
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

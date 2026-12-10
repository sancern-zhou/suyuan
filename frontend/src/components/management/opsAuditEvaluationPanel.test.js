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

test('every settings menu entry declares settingsGroup so it cannot be filtered out', async () => {
  // 回归：2026-12-10「评测标注」入口配好了 name/adminOnly/requiredFeature，但系统管理
  // 菜单当时另有一份 id 白名单，白名单没同步 → 管理员登录后根本看不到入口。
  // 现在成员资格由入口自己的 settingsGroup 声明，这里守住"声明了就该出现"。
  const sidebar = await read('../../components/AssistantSidebar.vue')
  const block = sidebar.slice(sidebar.indexOf('const allModules'), sidebar.indexOf('const modules = filterSidebarModules'))
  const entries = [...block.matchAll(/\{\s*id: '([^']+)'([\s\S]*?)\n  \}/g)]
    .map(([, id, body]) => ({ id, body }))
  assert.ok(entries.length > 10, 'sidebar entry scan found too few entries')

  const inSettings = entries.filter(item => /settingsGroup: true/.test(item.body))
  // 原有八个管理入口 + 评测标注 + 调用轨迹评测
  assert.deepEqual(inSettings.map(item => item.id).sort(), [
    'evaluation-trajectory', 'fetchers', 'file-manager', 'ops-audit-evaluation', 'plugin-management',
    'quick-prompts-management', 'scheduled-tasks', 'session-history',
    'skills-management', 'tools-management'
  ])
  // 菜单成员资格只由 settingsGroup 决定，不能再回退到 id 白名单。
  assert.match(sidebar, /\.filter\(module => module\.settingsGroup\)/)
  assert.doesNotMatch(sidebar, /SETTINGS_MODULE_IDS/)

  const entry = entries.find(item => item.id === 'ops-audit-evaluation')
  assert.match(entry.body, /isAction: true/)
  assert.match(entry.body, /settingsGroup: true/)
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

test('trajectory tab is reachable without a dataset and survives tab switches', async () => {
  const panel = await read('./OpsAuditEvaluationPanel.vue')
  assert.match(panel, /\{ id: 'trajectory', label: '调用轨迹' \}/)
  // 页签导航在数据集分支之外：没有数据集（空状态是冻结表单）时也能切到调用轨迹。
  const nav = panel.indexOf('<nav class="tabs" role="tablist">')
  const emptyState = panel.indexOf('<section v-if="!isTrajectory && !selected" class="empty-state">')
  assert.ok(nav > 0 && emptyState > nav, 'tab nav must sit outside the dataset branches')
  assert.match(panel, /<template v-else-if="!isTrajectory">/)
  // v-show 常驻：切走再切回不重新拉取 1MB 级的运行索引。
  assert.match(panel, /<OpsAuditTrajectoryPanel v-show="isTrajectory" class="tab-body" :active="isTrajectory" \/>/)
})

test('trajectory panel reports store-wide failures and links each back to a run', async () => {
  const trajectory = await read('./OpsAuditTrajectoryPanel.vue')
  for (const fn of ['getTrajectoryReport', 'startTrajectoryReport', 'compareTrajectoryReport',
    'listTrajectoryRuns', 'getTrajectoryAssessment', 'getTrajectorySteps']) {
    assert.match(trajectory, new RegExp(`\\b${fn}\\(`), fn)
  }
  // 扫描在服务端子进程里跑：页面只轮询状态，不直接读轨迹库。
  assert.match(trajectory, /setTimeout\(/)
  assert.doesNotMatch(trajectory, /model_trajectory|filesystem|readFile/)
  // 报告的每个入口都能回链到运行诊断；根因可筛出涉及的运行。
  assert.match(trajectory, /causeFilter\.value = causeFilter\.value === cause \? '' : cause/)
  for (const source of ['openRun(row)', 'openRun({ session_id: group.session, run_id: group.run_id })', 'openRun(run)']) {
    assert.ok(trajectory.includes(source), source)
  }

  const api = await read('../../api/opsAuditEvaluation.js')
  // request() 自己会拼 BASE：trajectory 的路径必须是相对片段。上一版写成
  // `${BASE}/trajectory` 导致线上 URL 前缀拼两遍、全部 404（而这条测试当时
  // 正好把错误拼法断言成了契约），所以这里同时守住"相对"和"能被 request 消费"。
  assert.match(api, /const TRAJECTORY = '\/trajectory'/)
  assert.doesNotMatch(api, /const TRAJECTORY = `\$\{BASE\}/)
  for (const path of ["request(`${TRAJECTORY}/report`)", "request(`${TRAJECTORY}/runs`)",
    "request(`${TRAJECTORY}/runs/assessment?"]) {
    assert.ok(api.includes(path), path)
  }
  // 所有导出函数都必须经 request() 发出，不允许自己拼 API_BASE_URL。
  const trajectoryBlock = api.slice(api.indexOf('const TRAJECTORY'))
  const selfBuilt = trajectoryBlock.match(/authFetch|API_BASE_URL/g)
  assert.equal(selfBuilt, null, 'trajectory 请求必须统一走 request()')
  // 会话与运行标识进查询串必须转义。
  assert.match(api, /new URLSearchParams\(\{ session_id: sessionId, run_id: runId \}\)/)
})

test('evidence component has no project-specific branding leakage', async () => {
  const evidence = await read('./OpsAuditEvidence.vue')
  assert.doesNotMatch(evidence, /苏环智管/)
  // 品牌色走设计变量，不写死色值以外的主题名。
  assert.match(evidence, /var\(--text-1/)
})

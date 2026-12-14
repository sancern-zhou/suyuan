import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { computed, nextTick, ref } from 'vue'
import { renderToString } from '@vue/server-renderer'

import { runQuery, stepsQuery } from '../../api/evaluationTrajectory.js'

const here = dirname(fileURLToPath(import.meta.url))
const read = relative => readFile(resolve(here, relative), 'utf8')

async function setupPanel(overrides = {}) {
  const source = await read('./EvaluationTrajectoryPanel.vue')
  const { descriptor } = parse(source)
  const compiled = compileScript(descriptor, { id: 'trajectory-test' }).content
    .replace(/^import[\s\S]*?from ['"][^'"]+['"];?\s*$/gm, '')
    .replace('export default', 'return')
  let mounted, unmounted
  const timers = []
  const api = {
    getReport: async () => ({ report: null, status: null }), listRuns: async () => ({ runs: [] }),
    getAssessment: async (session, run) => ({ session_id: session, run_id: run }),
    getSteps: async () => ({ records: [], has_more: false, oldest_step_id: null }),
    compareReport: async () => ({}), startReport: async () => ({}), ...overrides
  }
  const bindings = {
    computed, nextTick, ref, ...api,
    onMounted: callback => { mounted = callback },
    onBeforeUnmount: callback => { unmounted = callback },
    setTimeout: callback => { timers.push(callback); return timers.length }, clearTimeout: () => {}
  }
  const component = new Function(...Object.keys(bindings), compiled)(...Object.values(bindings))
  const state = component.setup({}, { expose: () => {}, emit: () => {} })
  return { state, mount: () => mounted(), unmount: () => unmounted(), timers }
}

test('compiled template renders request duration buckets and process diagnostics', async () => {
  const { state } = await setupPanel()
  assert.equal(state.nodeChildRun({
    association: { status: 'conflict' }, child_runs: [{ session_id: 'c', run_id: 'r' }]
  }), null)
  assert.deepEqual(state.nodeChildRun({
    association: { status: 'linked' }, child_runs: [{ session_id: 'c', run_id: 'r' }]
  }), { session_id: 'c', run_id: 'r' })
  const distribution = { count: 1, p50: 1000, p90: 2000 }
  state.report.value = {
    overview: {}, usage_reporting: {},
    tool_calls: { by_result_status: { empty: { calls: 36, error_flags: 36 } } },
    context_composition: { share: {}, tool_result_share_per_request: {} },
    duration_ms_by_provider: { model: { overall: distribution,
      by_context_bucket: Object.fromEntries(state.BUCKETS.map(bucket => [bucket, distribution])) } }
  }
  state.selected.value = { session_id: 's', run_id: 'r' }
  state.assessment.value = { steps_recorded: true, summary: {
    run: { status: 'completed' }, coverage: { session_steps: 1 }, status: 'available',
    checks: { pass: 1, fail: 0, unknown: 1 }, checks_by_name: { tool_call_repeat: { pass: 0, fail: 0, unknown: 1 } },
    models: { logical_calls: 1, reported_usage: {} },
    process: { tool_calls: 2, repeated_tool_calls: 1, failed_tool_calls: 0, stub_calls: 0 },
    finding_examples: [],
    child_runs: [{
      session_id: 'child', run_id: 'child-run', model_calls: 1,
      association: { status: 'linked', reason: null, parent_tool: 'call_sub_agent' },
      workflow: { workflow_id: 'wf-1', task_id: 'node-a', execution_status: 'succeeded', result_status: 'failed' },
    }],
    workflows: [{
      workflow_id: 'wf-1', model_calls: { attributable: 4, unresolved: 0, out_of_scope: 35 },
      nodes: [{
        task_id: 'node-a', target_mode: 'expert_analysis', attempts: [1],
        execution_status: 'succeeded', result_status: 'failed',
        association: { status: 'session_only', reason: 'node_run_not_recorded' },
        child_runs: [{ session_id: 'child', run_id: 'child-run', model_calls: 4 }],
        model_calls: 4,
      }],
    }, {
      workflow_id: 'wf-2', model_calls: { attributable: 0, unresolved: 0, out_of_scope: 4 },
      nodes: [{
        task_id: 'node-b', target_mode: 'expert_analysis', attempts: [1],
        execution_status: 'succeeded', result_status: null,
        association: { status: 'conflict', reason: 'run_claimed_by_another_workflow' },
        child_runs: [{ session_id: 'child', run_id: 'child-run', model_calls: 4 }],
        model_calls: null,
      }],
    }],
    workflow_scan: { files_read: 1, unreadable_files: 1, skipped_oversized_files: 0, truncated: false },
  } }
  const source = await read('./EvaluationTrajectoryPanel.vue')
  const { descriptor } = parse(source)
  const { code, errors } = compileTemplate({ source: descriptor.template.content, id: 'render-test',
    filename: 'EvaluationTrajectoryPanel.vue', compilerOptions: { mode: 'function' } })
  assert.deepEqual(errors, [])
  const render = new Function('Vue', code)(Vue)
  const warnings = []
  const app = Vue.createSSRApp({ setup: () => ({ ...state }), render })
  app.config.warnHandler = message => warnings.push(message)
  const html = await renderToString(app)
  assert.deepEqual(warnings, [])
  assert.match(html, /逐项检查/)
  assert.match(html, /工具结果状态/)
  assert.match(html, /空结果<\/td>\s*<td class="num">36<\/td>\s*<td class="num">36<\/td>/)
  assert.match(html, /child-run/)
  assert.match(html, /工作流节点/)
  assert.match(html, /node-a/)
  assert.match(html, /仅关联会话/)
  assert.match(html, /该子运行归属另一工作流/)
  assert.match(html, /工作流 wf-1：可归属 4 次模型调用/)
  assert.match(html, /范围外 35/)
  assert.match(html, /工作流扫描不完整/)
  assert.match(html, /&lt;50K/)
  assert.ok((html.match(/1\.0s \/ 2\.0s/g) || []).length >= 5)
})

test('reopening a running report resumes polling and retries a failed run index', async () => {
  let attempts = 0
  const panel = await setupPanel({
    getReport: async () => ({ report: { overview: {} }, status: { state: 'running', started_at: '2026-12-10' } }),
    listRuns: async () => { if (++attempts === 1) throw new Error('index unavailable'); return { runs: [{ run_id: 'r' }] } }
  })
  await panel.mount()
  assert.equal(panel.timers.length, 1)
  await panel.state.loadReport()
  assert.equal(attempts, 2)
  assert.equal(panel.state.runs.value[0].run_id, 'r')
  panel.unmount()
})

test('switching runs rejects stale diagnostics and child navigation returns to its parent', async () => {
  const responses = new Map()
  const panel = await setupPanel({
    getAssessment: (_session, run) => new Promise(resolve => responses.set(run, resolve))
  })
  const first = panel.state.openRun({ session_id: 's', run_id: 'first' })
  await nextTick()
  const second = panel.state.openRun({ session_id: 's', run_id: 'second' })
  await nextTick()
  responses.get('second')({ run_id: 'second' })
  await second
  responses.get('first')({ run_id: 'first' })
  await first
  assert.equal(panel.state.assessment.value.run_id, 'second')
  const child = panel.state.openChild({ session_id: 'child', run_id: 'child' })
  await nextTick()
  assert.equal(panel.state.returnTo.value.run_id, 'second')
  responses.get('child')({ run_id: 'child' })
  await child
  assert.equal(panel.state.selected.value.run_id, 'child')
  panel.state.closeRun()
  assert.equal(panel.state.returnTo.value, null)
  panel.unmount()
})

// 调用轨迹评测是平台通用能力：入口对所有项目开放（不挂项目功能开关），
// 接口走共享路由而不是某个项目的路由。跨文件契约无法靠单元测试覆盖。
test('trajectory evaluation is a shared admin entry outside any project feature flag', async () => {
  const sidebar = await read('../AssistantSidebar.vue')
  const start = sidebar.indexOf("id: 'evaluation-trajectory'")
  assert.ok(start > 0, 'sidebar entry missing')
  const entry = sidebar.slice(start, sidebar.indexOf('\n  }', start))
  assert.match(entry, /adminOnly: true/)
  assert.doesNotMatch(entry, /requiredFeature/)
  assert.doesNotMatch(entry, /requiredModule/)

  const view = await read('../../views/ReactAnalysisView.vue')
  assert.match(view, /case 'evaluation-trajectory':\s*\n\s*showManagementPanel\('evaluation-trajectory'\)/)
  const layout = await read('../reactAnalysis/MainLayout.vue')
  assert.match(layout, /<EvaluationTrajectoryPanel\s+v-else-if="managementPanel === 'evaluation-trajectory'"/)
})

test('trajectory panel talks to the shared evaluation route', async () => {
  const api = await read('../../api/evaluationTrajectory.js')
  assert.match(api, /const BASE = `\$\{API_BASE_URL\}\/evaluation\/trajectory`/)
  for (const path of ["request('/report')", "request('/report/compare')", "request('/runs')",
    '`/runs/assessment?${runQuery(sessionId, runId)}`', '`/runs/steps?${stepsQuery(sessionId, runId, paging)}`']) {
    assert.ok(api.includes(path), path)
  }
  // 会话与运行标识进查询串必须转义。
  assert.equal(runQuery('s &1', 'r/1'), 'session_id=s+%261&run_id=r%2F1')
  assert.equal(stepsQuery('s', 'r'), 'session_id=s&run_id=r&limit=25')
  assert.equal(stepsQuery('s', 'r', { before: '0001', limit: 50 }), 'session_id=s&run_id=r&limit=50&before=0001')

  const panel = await read('./EvaluationTrajectoryPanel.vue')
  assert.match(panel, /@\/api\/evaluationTrajectory\.js/)
  for (const fn of ['getReport', 'startReport', 'compareReport', 'listRuns', 'getAssessment', 'getSteps']) {
    assert.match(panel, new RegExp(`\\b${fn}\\(`), fn)
  }
  // 扫描在服务端子进程里跑：页面只轮询状态，不直接读轨迹库，也不依赖某个项目的接口。
  assert.match(panel, /setTimeout\(/)
  assert.doesNotMatch(panel, /model_trajectory|filesystem|readFile|ops-audit|\/gd\//)
})

test('trajectory panel lists each check, ties findings to steps and drills into child runs', async () => {
  const panel = await read('./EvaluationTrajectoryPanel.vue')
  for (const field of ['checks_by_name', 'process.repeated_tool_calls', 'process.failed_tool_calls',
    'process.stub_calls_without_recorded_delivery']) {
    assert.ok(panel.includes(field), field)
  }
  assert.match(panel, /@click="openChild\(child\)"/)
  assert.match(panel, /@click="openRun\(returnTo\)"/)
  // 步骤表每行带落在这一步的检查；连续切换运行时旧请求的返回不写入。
  assert.match(panel, /v-for="row in stepRows"/)
  assert.match(panel, /if \(generation !== detailGeneration\) return/)
  // 报告的每个入口都能回链到运行诊断；根因可筛出涉及的运行。
  for (const source of ['openRun({ session_id: group.session, run_id: group.run_id })', 'openRun(row)', 'openRun(run)',
    'causeFilter.value = causeFilter.value === cause ? \'\' : cause']) {
    assert.ok(panel.includes(source), source)
  }
})

test('historical diagnostics without lineage fields still render', async () => {
  const { state } = await setupPanel()
  state.report.value = {
    overview: {}, usage_reporting: {}, tool_calls: {},
    context_composition: { share: {}, tool_result_share_per_request: {} },
  }
  state.selected.value = { session_id: 's', run_id: 'r' }
  state.assessment.value = { steps_recorded: true, summary: {
    run: { status: 'completed' }, coverage: { session_steps: 1 }, status: 'available',
    checks: { pass: 0, fail: 0, unknown: 0 }, checks_by_name: {},
    models: { logical_calls: 1, reported_usage: {} },
    process: { tool_calls: 0, repeated_tool_calls: 0, failed_tool_calls: 0, stub_calls: 0 },
    finding_examples: [],
    // 旧缓存没有 association / workflows / workflow_scan，页面按“未记录”展示。
    child_runs: [{ session_id: 'child', run_id: 'legacy-child-run', model_calls: 1 }],
  } }
  const source = await read('./EvaluationTrajectoryPanel.vue')
  const { descriptor } = parse(source)
  const { code, errors } = compileTemplate({ source: descriptor.template.content, id: 'render-old-test',
    filename: 'EvaluationTrajectoryPanel.vue', compilerOptions: { mode: 'function' } })
  assert.deepEqual(errors, [])
  const render = new Function('Vue', code)(Vue)
  const warnings = []
  const app = Vue.createSSRApp({ setup: () => ({ ...state }), render })
  app.config.warnHandler = message => warnings.push(message)
  const html = await renderToString(app)
  assert.deepEqual(warnings, [])
  assert.match(html, /legacy-child-run/)
  assert.match(html, /未记录/)
})

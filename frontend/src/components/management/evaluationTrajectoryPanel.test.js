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

async function setupPanel(overrides = {}, props = {}) {
  const source = await read('./EvaluationTrajectoryPanel.vue')
  const { descriptor } = parse(source)
  const compiled = compileScript(descriptor, { id: 'trajectory-test' }).content
    .replace(/^import[\s\S]*?from ['"][^'"]+['"];?\s*$/gm, '')
    .replace('export default', 'return')
  let mounted, unmounted
  const timers = []
  const timerStates = []
  const watchers = []
  const api = {
    getReport: async () => ({ report: null, status: null }), listRuns: async () => ({ runs: [] }),
    getAssessment: async (session, run) => ({ session_id: session, run_id: run }),
    getSteps: async () => ({ records: [], has_more: false, oldest_step_id: null }),
    previewTrajectoryDataset: async () => ({}),
    createTrajectoryDataset: async () => ({}),
    getTrajectoryDataset: async () => ({}),
    listExperimentEvaluators: async () => ({ evaluators: [{
      name: 'context_trajectory_checks', version: '1', method: 'code',
      output_stage: 'context_diagnostics', purpose: '冻结诊断复评',
    }] }),
    listExperiments: async () => ({ total: 0, offset: 0, limit: 10, jobs: [] }),
    submitExperiment: async () => ({ job_id: 'a'.repeat(32), status: 'queued' }),
    getExperiment: async id => ({ job_id: id, status: 'queued', progress: 0, result: null }),
    cancelExperiment: async () => ({ status: 'cancelled' }),
    compareExperiments: async () => ({ comparison: {} }),
    compareReport: async () => ({}), startReport: async () => ({}), ...overrides
  }
  // 面板以别名导入的封装指向同一批 mock，overrides 仍然生效。
  api.submitExperimentApi = api.submitExperiment
  api.cancelExperimentApi = api.cancelExperiment
  api.compareExperimentsApi = api.compareExperiments
  const bindings = {
    computed, nextTick, ref, ...api,
    watch: (sourceFn, callback, options) => {
      watchers.push({ sourceFn, callback, options })
      if (options?.immediate) callback(sourceFn())
      return () => {}
    },
    onMounted: callback => { mounted = callback },
    onBeforeUnmount: callback => { unmounted = callback },
    setTimeout: callback => {
      timers.push(callback)
      timerStates.push({ callback, cleared: false })
      return timers.length
    },
    clearTimeout: id => {
      if (timerStates[id - 1]) timerStates[id - 1].cleared = true
    }
  }
  const component = new Function(...Object.keys(bindings), compiled)(...Object.values(bindings))
  const state = component.setup(props, { expose: () => {}, emit: () => {} })
  return { state, mount: () => mounted(), unmount: () => unmounted(), timers, timerStates, watchers }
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
  assert.match(layout, /<EvaluationCenter\s+v-else-if="managementPanel === 'evaluation-trajectory'"/)
})

test('trajectory panel talks to the shared evaluation route', async () => {
  const api = await read('../../api/evaluationTrajectory.js')
  assert.match(api, /const BASE = `\$\{API_BASE_URL\}\/evaluation\/trajectory`/)
  for (const path of ["request('/report')", "request('/report/compare')", "request('/runs')",
    '`/runs/assessment?${runQuery(sessionId, runId)}`', '`/runs/steps?${stepsQuery(sessionId, runId, paging)}`',
    "request('/datasets/preview'", "request('/datasets',",
    '`/datasets/${encodeURIComponent(datasetId)}`',
    "request('/experiments/evaluators')", "request('/experiments', json(",
    '`/experiments/${encodeURIComponent(jobId)}`',
    '`/experiments/${encodeURIComponent(jobId)}/cancel`',
    "request('/experiments/compare'"]) {
    assert.ok(api.includes(path), path)
  }
  // 会话与运行标识进查询串必须转义。
  assert.equal(runQuery('s &1', 'r/1'), 'session_id=s+%261&run_id=r%2F1')
  assert.equal(stepsQuery('s', 'r'), 'session_id=s&run_id=r&limit=25')
  assert.equal(stepsQuery('s', 'r', { before: '0001', limit: 50 }), 'session_id=s&run_id=r&limit=50&before=0001')

  const panel = await read('./EvaluationTrajectoryPanel.vue')
  assert.match(panel, /@\/api\/evaluationTrajectory\.js/)
  for (const fn of ['getReport', 'startReport', 'compareReport', 'listRuns', 'getAssessment', 'getSteps',
    'previewTrajectoryDataset', 'createTrajectoryDataset', 'getTrajectoryDataset',
    'loadExperimentEvaluators', 'loadExperiments', 'submitExperiment', 'runCompare']) {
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

const RUN_ONE = { session_id: 'session-a', run_id: 'run-1', source: 'main', failures: [] }

function datasetPreview(hash = 'a'.repeat(64)) {
  return {
    name: '冻结样本', preview_hash: hash, total: 1,
    counts: { scored: 1, unknown: 0, unsupported: 0, failed: 0 },
    scorable_ratio: 1, checks_failed: 2,
    cases: [{
      case_id: 'case-1', session_id: 'session-a', run_id: 'run-1',
      status: 'scored', reason: null,
      checks: { pass: 1, fail: 2, unknown: 0 },
      coverage: { session_steps_truncated: true },
    }],
  }
}

test('dataset selection toggles, clears and prunes stale runs on index refresh', async () => {
  const panel = await setupPanel({
    listRuns: async () => ({ runs: [{ session_id: 'session-b', run_id: 'run-2' }] }),
  })
  const { state } = panel
  state.toggleRunPick(RUN_ONE)
  assert.equal(state.pickedRuns.value.length, 1)
  assert.equal(state.isRunPicked(RUN_ONE), true)
  state.toggleRunPick(RUN_ONE)
  assert.equal(state.pickedRuns.value.length, 0)

  state.toggleRunPick(RUN_ONE)
  state.datasetName.value = '冻结样本'
  state.preview.value = datasetPreview()
  await state.loadRuns()
  // 刷新索引后，select 的运行已不在索引里：清掉过期选择并让预览失效。
  assert.deepEqual(state.pickedRuns.value, [])
  assert.equal(state.preview.value, null)
  state.clearPickedRuns()
  assert.deepEqual(state.pickedRuns.value, [])
})

test('dataset preview discards late responses and invalidates on name change', async () => {
  const calls = []
  const pending = []
  const panel = await setupPanel({
    previewTrajectoryDataset: (name, runs) => new Promise(resolve => {
      calls.push({ name, runs })
      pending.push(resolve)
    }),
  })
  const { state } = panel
  state.toggleRunPick(RUN_ONE)
  state.datasetName.value = '  冻结样本  '
  const first = state.previewDataset()
  // 名称变化立即让旧预览失效，并要求重新预览。
  state.datasetName.value = '冻结样本 v2'
  state.invalidatePreview()
  const second = state.previewDataset()
  assert.equal(calls[0].name, '冻结样本')
  assert.equal(calls[1].name, '冻结样本 v2')

  pending[1](datasetPreview('b'.repeat(64)))
  await second
  pending[0](datasetPreview('a'.repeat(64)))  // 晚到的第一次响应必须丢弃
  await first
  assert.equal(state.preview.value.preview_hash, 'b'.repeat(64))
  assert.equal(state.previewing.value, false)
})

test('dataset save conflict clears the preview for a fresh attempt', async () => {
  const panel = await setupPanel({
    previewTrajectoryDataset: async () => datasetPreview(),
    createTrajectoryDataset: async () => {
      throw new Error('所选证据已变化，请重新预览后再保存')
    },
  })
  const { state } = panel
  state.toggleRunPick(RUN_ONE)
  state.datasetName.value = '冻结样本'
  await state.previewDataset()
  assert.ok(state.preview.value)
  await state.saveDataset()
  assert.equal(state.preview.value, null)
  assert.equal(state.saving.value, false)
  assert.match(state.datasetError.value, /重新预览/)
})

test('dataset save returns an id and opens the frozen summary by id', async () => {
  const datasetId = 'c'.repeat(64)
  const opened = []
  const frozen = {
    dataset_id: datasetId, name: '冻结样本', total: 1,
    counts: { scored: 1, unknown: 0, unsupported: 0, failed: 0 },
    scorable_ratio: 1, checks_failed: 0, cases: datasetPreview().cases,
  }
  const panel = await setupPanel({
    previewTrajectoryDataset: async () => datasetPreview(),
    createTrajectoryDataset: async () => frozen,
    getTrajectoryDataset: async id => { opened.push(id); return frozen },
  })
  const { state } = panel
  state.toggleRunPick(RUN_ONE)
  state.datasetName.value = '冻结样本'
  await state.previewDataset()
  await state.saveDataset()
  assert.equal(state.savedDataset.value.dataset_id, datasetId)
  assert.equal(state.frozenDataset.value.dataset_id, datasetId)
  assert.equal(state.preview.value, null)

  state.openDatasetId.value = 'not-a-digest'
  await state.openDatasetById()
  assert.match(state.datasetError.value, /64 位/)
  state.openDatasetId.value = datasetId
  await state.openDatasetById()
  assert.deepEqual(opened, [datasetId])
  assert.equal(state.frozenDataset.value.dataset_id, datasetId)
})

test('dataset builder renders selection, preview gaps and frozen summary', async () => {
  const panel = await setupPanel()
  const { state } = panel
  state.report.value = {
    overview: {}, usage_reporting: {}, tool_calls: {},
    context_composition: { share: {}, tool_result_share_per_request: {} },
  }
  state.runs.value = [RUN_ONE]
  state.pickedRuns.value = [{ session_id: 'session-a', run_id: 'run-1' }]
  state.datasetName.value = '冻结样本'
  state.preview.value = datasetPreview()
  state.frozenDataset.value = {
    dataset_id: 'd'.repeat(64), name: '冻结样本', total: 1,
    counts: { scored: 1, unknown: 0, unsupported: 0, failed: 0 },
    scorable_ratio: 1, checks_failed: 2, cases: datasetPreview().cases,
  }
  const source = await read('./EvaluationTrajectoryPanel.vue')
  const { descriptor } = parse(source)
  const { code, errors } = compileTemplate({ source: descriptor.template.content, id: 'render-dataset-test',
    filename: 'EvaluationTrajectoryPanel.vue', compilerOptions: { mode: 'function' } })
  assert.deepEqual(errors, [])
  const render = new Function('Vue', code)(Vue)
  const warnings = []
  const app = Vue.createSSRApp({ setup: () => ({ ...state }), render })
  app.config.warnHandler = message => warnings.push(message)
  const html = await renderToString(app)
  assert.deepEqual(warnings, [])
  assert.match(html, /冻结评测数据集/)
  assert.match(html, /已选 1 条/)
  assert.match(html, /冻结的是诊断摘要/)
  assert.match(html, /可评分/)
  assert.match(html, /检查未通过数/)
  assert.match(html, /步骤列表截断/)
  assert.match(html, /确认保存为冻结数据集/)
  assert.match(html, /冻结版本/)
  assert.match(html, new RegExp('d'.repeat(64)))
})

test('frozen dataset opens by id when the run index is empty', async () => {
  const datasetId = 'f'.repeat(64)
  const frozen = {
    dataset_id: datasetId, name: '历史冻结', total: 2,
    counts: { scored: 1, unknown: 1, unsupported: 0, failed: 0 },
    scorable_ratio: 0.5, checks_failed: 1,
    cases: [{
      case_id: 'case-legacy', session_id: 'session-x', run_id: 'run-x',
      status: 'unknown', reason: 'context_scan_incomplete', checks: null, coverage: null,
    }],
  }
  const opened = []
  const panel = await setupPanel({
    getTrajectoryDataset: async id => { opened.push(id); return frozen },
  })
  const { state } = panel
  // 没有报告、没有运行索引，也从未加载过轨迹：冻结版本仍可按 ID 打开并展示。
  state.report.value = null
  state.runs.value = []
  state.openDatasetId.value = datasetId
  await state.openDatasetById()
  assert.deepEqual(opened, [datasetId])
  assert.equal(state.frozenDataset.value.name, '历史冻结')

  const source = await read('./EvaluationTrajectoryPanel.vue')
  const { descriptor } = parse(source)
  const { code, errors } = compileTemplate({ source: descriptor.template.content, id: 'render-frozen-test',
    filename: 'EvaluationTrajectoryPanel.vue', compilerOptions: { mode: 'function' } })
  assert.deepEqual(errors, [])
  const render = new Function('Vue', code)(Vue)
  const warnings = []
  const app = Vue.createSSRApp({ setup: () => ({ ...state }), render })
  app.config.warnHandler = message => warnings.push(message)
  const html = await renderToString(app)
  assert.deepEqual(warnings, [])
  assert.match(html, /按 ID 打开冻结数据集/)
  assert.match(html, /历史冻结/)
  assert.match(html, new RegExp(datasetId))
  assert.match(html, /冻结版本/)
  assert.match(html, /上下文扫描不完整/)
})

test('successful dataset save stays visible when preview or index changes in flight', async () => {
  const datasetId = 'e'.repeat(64)
  let resolveCreate
  const pending = new Promise(resolve => { resolveCreate = resolve })
  const calls = []
  const panel = await setupPanel({
    previewTrajectoryDataset: async () => datasetPreview(),
    createTrajectoryDataset: (name, runs, hash) => {
      calls.push({ name, runs, hash })
      return pending
    },
    // 保存期间刷新索引：选择被清理、预览失效。
    listRuns: async () => ({ runs: [] }),
  })
  const { state } = panel
  state.report.value = null
  state.toggleRunPick(RUN_ONE)
  state.datasetName.value = '冻结样本'
  await state.previewDataset()
  const saving = state.saveDataset()
  await nextTick()
  assert.equal(state.saving.value, true)
  state.invalidatePreview()          // 模拟输入变化导致的预览失效
  await state.loadRuns()             // 模拟刷新运行索引
  assert.equal(state.pickedRuns.value.length, 0)

  resolveCreate({
    dataset_id: datasetId, name: '冻结样本', total: 1,
    counts: { scored: 1, unknown: 0, unsupported: 0, failed: 0 },
    scorable_ratio: 1, checks_failed: 0, cases: [],
  })
  await saving
  // 请求参数是点击时快照；成功回执不因 generation 变化被丢弃。
  assert.equal(calls[0].name, '冻结样本')
  assert.equal(calls[0].hash, 'a'.repeat(64))
  assert.equal(calls[0].runs.length, 1)
  assert.equal(state.savedDataset.value.dataset_id, datasetId)
  assert.equal(state.frozenDataset.value.dataset_id, datasetId)
  assert.equal(state.saving.value, false)
})

test('dataset name and selection are disabled while saving', async () => {
  const panel = await read('./EvaluationTrajectoryPanel.vue')
  assert.match(panel, /:disabled="saving" @input="invalidatePreview"/)
  assert.match(panel, /:disabled="saving \|\| \(!isRunPicked\(run\) && pickedRuns.length >= 20\)"/)
  assert.match(panel, /:disabled="!pickedRuns\.length \|\| previewing \|\| saving" @click="clearPickedRuns"/)
})


function deferred() {
  let resolve, reject
  const promise = new Promise((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

const EXPERIMENT_DATASET = 'd'.repeat(64)

function experimentJob(jobId, extra = {}) {
  return {
    job_id: jobId, created_at: '2026-12-10T00:00:00Z', updated_at: '2026-12-10T00:01:00Z',
    dataset_id: EXPERIMENT_DATASET,
    evaluator: { name: 'context_trajectory_checks', version: '1' },
    progress: 100, status: 'completed', evaluation_run_id: 'r'.repeat(64), ...extra,
  }
}

function comparisonResult(overrides = {}) {
  return {
    dataset_id: EXPERIMENT_DATASET,
    evaluator: { name: 'context_trajectory_checks', version: '1', method: 'code' },
    comparison: {
      total_cases: 3, paired_count: 1, paired_coverage: 1 / 3,
      baseline_coverage: 1 / 3, candidate_coverage: 1 / 3,
      baseline_counts: { scored: 1, unknown: 1, unsupported: 1, failed: 0 },
      candidate_counts: { scored: 1, unknown: 1, unsupported: 1, failed: 0 },
      baseline: { observed_check_count: 1 }, candidate: { observed_check_count: 1 },
      deltas: { observed_check_count: 0 },
      mean_comparison: 'paired_means',
      cases: [{
        case_id: 'case-1', baseline_status: 'scored', candidate_status: 'scored',
        relation: 'paired', metric_deltas: { observed_check_count: 0 },
      }],
      ...overrides,
    },
  }
}

test('experiment submit opens the job and polls only the current job', async () => {
  const submitted = deferred()
  const submitCalls = []
  const detailCalls = []
  const panel = await setupPanel({
    submitExperiment: (datasetId, evaluator) => {
      submitCalls.push({ datasetId, evaluator })
      return submitted.promise
    },
    listExperiments: async () => ({ total: 1, offset: 0, limit: 10,
      jobs: [experimentJob('a'.repeat(32), { status: 'queued', progress: 0, evaluation_run_id: null })] }),
    getExperiment: async id => {
      detailCalls.push(id)
      return detailCalls.length === 1
        ? { job_id: id, status: 'queued', progress: 30, error: null, result: null }
        : { job_id: id, status: 'completed', progress: 100, error: null,
            result: { evaluation_run_id: 'r'.repeat(64), snapshot_id: 's'.repeat(64),
                      versions: {}, total: 1, counts: { scored: 1, unknown: 0, unsupported: 0, failed: 0 },
                      coverage: 1, cases: [] } }
    },
  })
  const { state } = panel
  await state.loadExperimentEvaluators()
  state.frozenDataset.value = { dataset_id: EXPERIMENT_DATASET, name: '冻结' }

  const first = state.submitExperiment()
  const duplicate = state.submitExperiment()
  await duplicate
  assert.equal(submitCalls.length, 1)  // 提交中防重复点击
  submitted.resolve({ job_id: 'a'.repeat(32), status: 'queued' })
  await first

  assert.equal(state.currentExperimentJobId.value, 'a'.repeat(32))
  assert.equal(submitCalls[0].evaluator.name, 'context_trajectory_checks')
  assert.equal(state.experimentDetail.value.status, 'queued')
  assert.ok(panel.timers.length >= 1)  // 运行中作业安排轮询

  await state.pollExperimentDetail()
  assert.equal(state.experimentDetail.value.status, 'completed')
  assert.equal(state.experimentDetail.value.result.counts.scored, 1)
  const timersAfterTerminal = panel.timers.length
  await state.pollExperimentDetail()
  assert.equal(panel.timers.length, timersAfterTerminal)  // 终态不再排轮询
  assert.equal(detailCalls.filter(id => id === 'a'.repeat(32)).length >= 2, true)
})

test('experiment poll failure keeps the job id for a manual refresh', async () => {
  let failures = 0
  const panel = await setupPanel({
    getExperiment: async id => {
      failures += 1
      if (failures === 2) throw new Error('network down')
      return { job_id: id, status: failures >= 3 ? 'completed' : 'running', progress: 60,
               error: null, result: failures >= 3
                 ? { evaluation_run_id: 'r'.repeat(64), snapshot_id: null, versions: {},
                     total: 1, counts: { scored: 1, unknown: 0, unsupported: 0, failed: 0 },
                     coverage: 1, cases: [] }
                 : null }
    },
  })
  const { state } = panel
  await state.openExperiment('b'.repeat(32))
  await state.pollExperimentDetail()
  assert.equal(state.currentExperimentJobId.value, 'b'.repeat(32))
  assert.match(state.experimentDetailError.value, /作业 ID 已保留/)
  await state.refreshExperimentDetail()
  assert.equal(state.experimentDetail.value.status, 'completed')
  assert.equal(state.experimentDetailError.value, '')
})

test('switching experiment jobs discards late responses', async () => {
  const firstResponse = deferred()
  const panel = await setupPanel({
    getExperiment: id => id === 'c'.repeat(32)
      ? firstResponse.promise
      : Promise.resolve({ job_id: id, status: 'completed', progress: 100, error: null,
                          result: { evaluation_run_id: 'r'.repeat(64), snapshot_id: null,
                                    versions: {}, total: 1,
                                    counts: { scored: 1, unknown: 0, unsupported: 0, failed: 0 },
                                    coverage: 1, cases: [] } }),
  })
  const { state } = panel
  const late = state.openExperiment('c'.repeat(32))
  await state.openExperiment('d'.repeat(32))
  firstResponse.resolve({ job_id: 'c'.repeat(32), status: 'queued', progress: 0, error: null, result: null })
  await late
  assert.equal(state.currentExperimentJobId.value, 'd'.repeat(32))
  assert.equal(state.experimentDetail.value.job_id, 'd'.repeat(32))
})

test('compare selection keeps two distinct jobs and warns on mismatch', async () => {
  const compareCalls = []
  const panel = await setupPanel({
    compareExperiments: async (baseline, candidate) => {
      compareCalls.push([baseline, candidate])
      return comparisonResult()
    },
  })
  const { state } = panel
  state.experimentJobs.value = [
    experimentJob('a'.repeat(32)),
    experimentJob('b'.repeat(32)),
    experimentJob('c'.repeat(32), { dataset_id: 'e'.repeat(64) }),
  ]
  state.setCompareSide('baseline', 'a'.repeat(32))
  state.setCompareSide('candidate', 'a'.repeat(32))
  // 同一作业不能同时占据两侧：设为候选时清掉原基线。
  assert.equal(state.compareBaselineId.value, '')

  state.setCompareSide('baseline', 'a'.repeat(32))
  state.setCompareSide('candidate', 'b'.repeat(32))
  assert.equal(state.compareSelectionHint.value, '')
  await state.runCompare()
  assert.deepEqual(compareCalls, [['a'.repeat(32), 'b'.repeat(32)]])
  assert.equal(state.compareResult.value.comparison.total_cases, 3)

  state.setCompareSide('candidate', 'c'.repeat(32))
  assert.match(state.compareSelectionHint.value, /数据集不同/)
  assert.equal(state.compareResult.value, null)  // 换选择清掉旧结果

  // 跨页不匹配时交换不得自动重算。
  const callsBeforeSwap = compareCalls.length
  state.swapCompareSides()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(compareCalls.length, callsBeforeSwap)
  assert.match(state.compareSelectionHint.value, /数据集不同/)

  // 换成同数据集的两侧后交换，按新顺序自动重算。
  state.setCompareSide('baseline', 'a'.repeat(32))
  state.setCompareSide('candidate', 'b'.repeat(32))
  state.swapCompareSides()
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(compareCalls.at(-1), ['b'.repeat(32), 'a'.repeat(32)])
})

test('experiment pagination uses the server total and offset', async () => {
  const offsets = []
  const panel = await setupPanel({
    listExperiments: async ({ offset } = {}) => {
      offsets.push(offset)
      return { total: 25, offset, limit: 10, jobs: [] }
    },
  })
  const { state } = panel
  await state.loadExperiments()
  assert.equal(state.experimentTotal.value, 25)
  await state.experimentPage(1)
  await state.experimentPage(-1)
  assert.deepEqual(offsets.slice(-2), [10, 0])
})

test('experiment section renders status, coverage, relations and zero pairing', async () => {
  const panel = await setupPanel()
  const { state } = panel
  state.report.value = {
    overview: {}, usage_reporting: {}, tool_calls: {},
    context_composition: { share: {}, tool_result_share_per_request: {} },
  }
  state.frozenDataset.value = { dataset_id: EXPERIMENT_DATASET, name: '冻结', total: 2,
    counts: { scored: 1, unknown: 1, unsupported: 0, failed: 0 }, scorable_ratio: 0.5,
    checks_failed: 0, cases: [] }
  state.experimentEvaluator.value = {
    name: 'context_trajectory_checks', version: '1', method: 'code',
    output_stage: 'context_diagnostics', purpose: '冻结诊断复评：只对已冻结的诊断摘要重新评分',
  }
  state.experimentJobs.value = [
    experimentJob('a'.repeat(32)),
    experimentJob('b'.repeat(32), { status: 'failed', progress: 40, evaluation_run_id: null }),
  ]
  state.setCompareSide('baseline', 'a'.repeat(32))
  state.setCompareSide('candidate', 'b'.repeat(32))
  state.currentExperimentJobId.value = 'a'.repeat(32)
  const zeroPair = comparisonResult({
    paired_count: 0, paired_coverage: 0, baseline_coverage: 1, candidate_coverage: 0,
    baseline: {}, candidate: {}, deltas: {}, mean_comparison: 'no_paired_cases',
    candidate_counts: { scored: 0, unknown: 0, unsupported: 1, failed: 1 },
    cases: [{ case_id: 'case-1', baseline_status: 'scored', candidate_status: 'failed',
              relation: 'lost_scoring' }],
  })
  state.compareResult.value = zeroPair
  state.experimentDetail.value = {
    job_id: 'a'.repeat(32), status: 'completed', progress: 100, error: null,
    result: { evaluation_run_id: 'r'.repeat(64), snapshot_id: 's'.repeat(64),
              versions: { frozen_dataset_schema: 1, score_evaluator: '1', context_assessment: '3' },
              total: 1, counts: { scored: 1, unknown: 0, unsupported: 0, failed: 0 },
              coverage: 1, cases: [{ case_id: 'case-1', status: 'scored',
                                     metrics: { observed_check_count: 1 } }] },
  }
  const source = await read('./EvaluationTrajectoryPanel.vue')
  const { descriptor } = parse(source)
  const { code, errors } = compileTemplate({ source: descriptor.template.content, id: 'render-experiment-test',
    filename: 'EvaluationTrajectoryPanel.vue', compilerOptions: { mode: 'function' } })
  assert.deepEqual(errors, [])
  const render = new Function('Vue', code)(Vue)
  const warnings = []
  const app = Vue.createSSRApp({ setup: () => ({ ...state }), render })
  app.config.warnHandler = message => warnings.push(message)
  const html = await renderToString(app)
  assert.deepEqual(warnings, [])
  assert.match(html, /运行诊断复评/)
  assert.match(html, /冻结诊断复评：只对已冻结的诊断摘要重新评分/)
  assert.match(html, /实验记录/)
  assert.match(html, /设为基线/)
  assert.match(html, /无可配对案例/)
  assert.match(html, /失去评分/)
  assert.match(html, /可评分 · 覆盖率/)
  assert.match(html, /快照/)
})

test('compare busy state is released when the selection changes', async () => {
  const firstResponse = deferred()
  let calls = 0
  const panel = await setupPanel({
    compareExperiments: () => {
      calls += 1
      if (calls === 1) return firstResponse.promise
      return Promise.resolve(comparisonResult({ total_cases: 5 }))
    },
  })
  const { state } = panel
  state.experimentJobs.value = [
    experimentJob('a'.repeat(32)),
    experimentJob('b'.repeat(32)),
    experimentJob('c'.repeat(32)),
  ]
  state.setCompareSide('baseline', 'a'.repeat(32))
  state.setCompareSide('candidate', 'b'.repeat(32))
  const stale = state.runCompare()
  assert.equal(state.comparing.value, true)

  // 改选候选：同步释放忙状态，旧请求的 finally 不得再影响新请求。
  state.setCompareSide('candidate', 'c'.repeat(32))
  assert.equal(state.comparing.value, false)
  state.setCompareSide('baseline', 'a'.repeat(32))
  state.setCompareSide('candidate', 'b'.repeat(32))
  const fresh = state.runCompare()
  await fresh
  assert.equal(state.compareResult.value.comparison.total_cases, 5)

  firstResponse.resolve(comparisonResult())  // 旧请求晚到，不得覆盖新结果
  await stale
  assert.equal(state.compareResult.value.comparison.total_cases, 5)
  assert.equal(state.comparing.value, false)

  // 切换数据集重置视图同样释放忙状态。
  state.setCompareSide('baseline', 'a'.repeat(32))
  state.setCompareSide('candidate', 'b'.repeat(32))
  const another = state.runCompare()
  state.resetExperimentView()
  assert.equal(state.comparing.value, false)
  await another
})

test('submit does not auto-open after the dataset or job selection changed', async () => {
  const submitted = deferred()
  const opened = []
  const panel = await setupPanel({
    submitExperiment: () => submitted.promise,
    getExperiment: async id => {
      opened.push(id)
      return { job_id: id, status: 'completed', progress: 100, error: null, result: null }
    },
  })
  const { state } = panel
  await state.loadExperimentEvaluators()
  state.frozenDataset.value = { dataset_id: 'd'.repeat(64) }
  const pending = state.submitExperiment()
  state.frozenDataset.value = { dataset_id: 'e'.repeat(64) }  // 提交期间切换数据集
  submitted.resolve({ job_id: 'a'.repeat(32), status: 'queued' })
  await pending
  assert.deepEqual(opened, [])          // 不自动打开旧提交
  assert.equal(state.currentExperimentJobId.value, '')
  assert.equal(state.experimentSubmitError.value, '')

  // 失败提示也在数据集切换后抑制。
  const failing = deferred()
  const panel2 = await setupPanel({ submitExperiment: () => failing.promise })
  const state2 = panel2.state
  await state2.loadExperimentEvaluators()
  state2.frozenDataset.value = { dataset_id: 'f'.repeat(64) }
  const pending2 = state2.submitExperiment()
  state2.frozenDataset.value = { dataset_id: 'g'.repeat(64) }
  failing.reject(new Error('submit failed'))
  await pending2
  assert.equal(state2.experimentSubmitError.value, '')
})

test('stale poll responses cannot overwrite a manual refresh or block a new job', async () => {
  const oldPoll = deferred()
  const calls = []
  const completed = jobId => ({
    job_id: jobId, status: 'completed', progress: 100, error: null,
    result: { evaluation_run_id: 'r'.repeat(64), snapshot_id: null, versions: {},
              total: 1, counts: { scored: 1, unknown: 0, unsupported: 0, failed: 0 },
              coverage: 1, cases: [] },
  })
  const running = jobId => ({ job_id: jobId, status: 'running', progress: 40, error: null, result: null })
  const panel = await setupPanel({
    getExperiment: id => {
      calls.push(id)
      if (id === 'a'.repeat(32) && calls.length === 2) return oldPoll.promise
      if (id === 'a'.repeat(32) && calls.length >= 3) return Promise.resolve(completed(id))
      if (id === 'b'.repeat(32) && calls.filter(item => item === id).length >= 2) {
        return Promise.resolve(completed(id))
      }
      return Promise.resolve(running(id))
    },
  })
  const { state } = panel
  await state.openExperiment('a'.repeat(32))
  assert.equal(state.experimentDetail.value.status, 'running')
  const stale = state.pollExperimentDetail()      // 旧轮询挂起
  await state.refreshExperimentDetail()           // 手动刷新：代次推进，拿到 completed
  assert.equal(state.experimentDetail.value.status, 'completed')
  oldPoll.resolve(running('a'.repeat(32)))        // 旧 running 响应晚到
  await stale
  assert.equal(state.experimentDetail.value.status, 'completed')

  // 新作业在旧轮询未返回时也能开始自己的轮询。
  const blocked = deferred()
  let bCalls = 0
  const panel2 = await setupPanel({
    getExperiment: id => {
      if (id === 'c'.repeat(32)) {
        bCalls += 1
        return bCalls === 1 ? Promise.resolve(running(id)) : blocked.promise
      }
      return Promise.resolve(completed(id))
    },
  })
  const state2 = panel2.state
  await state2.openExperiment('c'.repeat(32))
  const oldJobPoll = state2.pollExperimentDetail()   // 旧作业轮询挂起
  await state2.openExperiment('d'.repeat(32))        // 切新作业：清理令牌与定时器
  const newJobPoll = state2.pollExperimentDetail()   // 新作业应能独立轮询
  await newJobPoll
  assert.equal(state2.experimentDetail.value.job_id, 'd'.repeat(32))
  blocked.resolve(running('c'.repeat(32)))
  await oldJobPoll
  assert.equal(state2.experimentDetail.value.job_id, 'd'.repeat(32))
})

test('detail retry and evaluator retry stay reachable', async () => {
  let failEvaluator = true
  const panel = await setupPanel({
    listExperimentEvaluators: async () => {
      if (failEvaluator) throw new Error('evaluator unavailable')
      return { evaluators: [{ name: 'context_trajectory_checks', version: '1', method: 'code',
                              output_stage: 'context_diagnostics', purpose: '冻结诊断复评' }] }
    },
    getExperiment: async () => { throw new Error('detail failed') },
  })
  const { state } = panel
  await state.loadExperimentEvaluators()
  assert.equal(state.experimentEvaluator.value, null)
  state.frozenDataset.value = {
    dataset_id: 'd'.repeat(64), name: '冻结', total: 1,
    counts: { scored: 0, unknown: 0, unsupported: 1, failed: 0 },
    scorable_ratio: 0, checks_failed: 0, cases: [],
  }
  await state.submitExperiment()                    // 无评分器：不发请求、不报错
  assert.equal(state.currentExperimentJobId.value, '')
  await state.openExperiment('a'.repeat(32))        // 首次详情失败：保留作业 ID
  assert.equal(state.currentExperimentJobId.value, 'a'.repeat(32))
  assert.equal(state.experimentDetail.value, null)
  assert.match(state.experimentDetailError.value, /作业 ID 已保留/)

  failEvaluator = false
  await state.loadExperimentEvaluators()
  assert.equal(state.experimentEvaluator.value.name, 'context_trajectory_checks')
  // 再模拟评分器信息缺失，渲染重试入口。
  state.experimentEvaluator.value = null

  const source = await read('./EvaluationTrajectoryPanel.vue')
  const { descriptor } = parse(source)
  const { code, errors } = compileTemplate({ source: descriptor.template.content, id: 'render-retry-test',
    filename: 'EvaluationTrajectoryPanel.vue', compilerOptions: { mode: 'function' } })
  assert.deepEqual(errors, [])
  const render = new Function('Vue', code)(Vue)
  const warnings = []
  const app = Vue.createSSRApp({ setup: () => ({ ...state }), render })
  app.config.warnHandler = message => warnings.push(message)
  const html = await renderToString(app)
  assert.deepEqual(warnings, [])
  assert.match(html, /状态未知（详情尚未加载）/)
  assert.match(html, /手动刷新/)
  assert.match(html, /评分器信息未加载/)
  assert.match(html, /重试/)
})

test('experiment times are seconds and render in the current era', async () => {
  const panel = await setupPanel()
  const { state } = panel
  state.report.value = null
  state.runs.value = []
  state.experimentJobs.value = [experimentJob('a'.repeat(32), { created_at: 1735689600 })]
  const source = await read('./EvaluationTrajectoryPanel.vue')
  const { descriptor } = parse(source)
  const { code, errors } = compileTemplate({ source: descriptor.template.content, id: 'render-time-test',
    filename: 'EvaluationTrajectoryPanel.vue', compilerOptions: { mode: 'function' } })
  assert.deepEqual(errors, [])
  const render = new Function('Vue', code)(Vue)
  const app = Vue.createSSRApp({ setup: () => ({ ...state }), render })
  const html = await renderToString(app)
  assert.match(html, /2025/)
  assert.doesNotMatch(html, /1970/)
})


test('switching diagnostic dataset clears old selection and blocks stale submit on failure', async () => {
  const datasetA = 'a'.repeat(64)
  const datasetB = 'b'.repeat(64)
  const datasetC = 'c'.repeat(64)
  const submits = []
  const panel = await setupPanel({
    getTrajectoryDataset: async id => {
      if (id === datasetA) return { dataset_id: id, name: 'A', total: 1, counts: { scored: 1 }, cases: [] }
      if (id === datasetC) return { dataset_id: datasetA, name: '错配', total: 1, counts: { scored: 1 }, cases: [] }
      throw new Error('读取失败')
    },
    submitExperiment: async (...args) => { submits.push(args); return { job_id: 'j'.repeat(32), status: 'queued' } },
  }, { section: 'diagnostic-experiments', active: true })
  await panel.mount()
  await panel.state.loadFrozenDatasetById(datasetA)
  assert.equal(panel.state.frozenDataset.value.dataset_id, datasetA)

  // 切到 B 读取失败：旧选择立即清空，提交按钮/动作被阻断。
  await panel.state.loadFrozenDatasetById(datasetB)
  assert.equal(panel.state.frozenDataset.value, null)
  assert.match(panel.state.datasetError.value, /读取失败/)
  await panel.state.submitExperiment()
  assert.equal(submits.length, 0)

  // 返回 ID 与请求不一致：拒绝写入并保持空选择。
  await panel.state.loadFrozenDatasetById(datasetC)
  assert.equal(panel.state.frozenDataset.value, null)
  assert.match(panel.state.datasetError.value, /ID 与请求不一致/)

  // 读取中提交被阻断，成功返回后恢复。
  let release
  const pending = new Promise(resolve => { release = resolve })
  const panel2 = await setupPanel({
    getTrajectoryDataset: () => pending,
    submitExperiment: async (...args) => { submits.push(args); return { job_id: 'j'.repeat(32), status: 'queued' } },
  }, { section: 'diagnostic-experiments', active: true })
  await panel2.mount()
  const loading = panel2.state.loadFrozenDatasetById(datasetA)
  assert.equal(panel2.state.datasetLoading.value, true)
  assert.equal(panel2.state.frozenDataset.value, null)
  await panel2.state.submitExperiment()
  assert.equal(submits.length, 0)
  release({ dataset_id: datasetA, name: 'A', total: 1, counts: { scored: 1 }, cases: [] })
  await loading
  assert.equal(panel2.state.frozenDataset.value.dataset_id, datasetA)
  assert.equal(panel2.state.datasetLoading.value, false)
})

test('section visibility scopes report and experiment polling', async () => {
  const runningReport = async () => ({
    report: { overview: {} },
    status: { state: 'running', started_at: '2026-12-15T00:00:00Z' },
  })
  const activeTimers = panel => panel.timerStates.filter(item => !item.cleared).length

  // 概览 section：只轮询报告，不轮询不可见的诊断实验详情。
  const overview = await setupPanel({
    getReport: runningReport,
    getExperiment: async id => ({ job_id: id, status: 'running', progress: 10, result: null }),
  }, { section: 'overview', active: true })
  await overview.mount()
  assert.equal(activeTimers(overview), 1)
  await overview.state.openExperiment('e'.repeat(32))
  assert.equal(activeTimers(overview), 1)

  // 诊断复评选区：不轮询概览报告；切回概览后停实验轮询、恢复报告轮询。
  const props = { section: 'diagnostic-experiments', active: true }
  const diagnostic = await setupPanel({
    getReport: runningReport,
    getExperiment: async id => ({ job_id: id, status: 'running', progress: 10, result: null }),
  }, props)
  await diagnostic.mount()
  assert.equal(activeTimers(diagnostic), 0)
  await diagnostic.state.openExperiment('e'.repeat(32))
  const experimentTimer = diagnostic.timerStates.at(-1)
  assert.equal(activeTimers(diagnostic), 1)
  const sectionWatcher = diagnostic.watchers.find(item => {
    const text = String(item.sourceFn)
    return text.includes('props.section')
  })
  assert.ok(sectionWatcher)
  props.section = 'overview'
  sectionWatcher.callback()
  assert.equal(experimentTimer.cleared, true)
  assert.equal(activeTimers(diagnostic), 1, '切回概览只保留报告轮询')
  const reportTimer = diagnostic.timerStates.at(-1)
  props.section = 'trajectory'
  sectionWatcher.callback()
  assert.equal(reportTimer.cleared, true)
  assert.equal(activeTimers(diagnostic), 0, '轨迹页不可见时两类轮询都停止')
})

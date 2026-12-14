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
    previewTrajectoryDataset: async () => ({}),
    createTrajectoryDataset: async () => ({}),
    getTrajectoryDataset: async () => ({}),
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
    '`/runs/assessment?${runQuery(sessionId, runId)}`', '`/runs/steps?${stepsQuery(sessionId, runId, paging)}`',
    "request('/datasets/preview'", "request('/datasets',",
    '`/datasets/${encodeURIComponent(datasetId)}`']) {
    assert.ok(api.includes(path), path)
  }
  // 会话与运行标识进查询串必须转义。
  assert.equal(runQuery('s &1', 'r/1'), 'session_id=s+%261&run_id=r%2F1')
  assert.equal(stepsQuery('s', 'r'), 'session_id=s&run_id=r&limit=25')
  assert.equal(stepsQuery('s', 'r', { before: '0001', limit: 50 }), 'session_id=s&run_id=r&limit=50&before=0001')

  const panel = await read('./EvaluationTrajectoryPanel.vue')
  assert.match(panel, /@\/api\/evaluationTrajectory\.js/)
  for (const fn of ['getReport', 'startReport', 'compareReport', 'listRuns', 'getAssessment', 'getSteps',
    'previewTrajectoryDataset', 'createTrajectoryDataset', 'getTrajectoryDataset']) {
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

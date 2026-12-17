import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { computed, nextTick, ref } from 'vue'
import { renderToString } from '@vue/server-renderer'
import * as evaluationShared from './evaluationCenterShared.js'

// 导入样例由测试内联提供：产品面不再内置演示数据（城市目录随项目而变）。
const WINDOW = { start_time: '2025-11-01T08:00:00+08:00', end_time: '2025-11-01T09:00:00+08:00' }
const FEEDBACK_CASE = {
  question: '查询示例市 2025-11-01 08–09 时的逐小时气温',
  params: { data_type: 'era5', city: '示例市', ...WINDOW },
  frozen_sources: [{
    data_type: 'era5', city: '示例市', lat: 23.0, lon: 113.0, ...WINDOW,
    data_source: 'era5_reanalysis',
    rows: [{ time: '2025-11-01T08:00:00+08:00', temperature_2m: 16.0,
      relative_humidity_2m: 62.0, data_source: 'era5_reanalysis' }],
  }],
  expected: { status: 'success', success: true, kind: 'normal', record_count: 1 },
  expected_basis: '冻结返回 1 行',
  verification: 'deterministic',
  source_refs: ['测试内联样例'],
}
const FEEDBACK_IMPORT = { stage: 'query_feedback', name: '脱敏问数反馈示例', cases: [FEEDBACK_CASE] }
const ANSWER_IMPORT = {
  stage: 'query_answer', name: '脱敏问数回答示例',
  cases: [{
    ...FEEDBACK_CASE, answer_source: 'synthetic',
    answer_variants: {
      legacy: { status: 'success', scope: { missing_cities: [] },
        key_figures: { record_count: 1 } },
      gap_communicated: { status: 'success', scope: { missing_cities: [] },
        key_figures: { record_count: 1 } },
    },
  }],
}

function fillImport(panel, stage = 'query_feedback') {
  panel.state.importText.value = JSON.stringify(
    stage === 'query_answer' ? ANSWER_IMPORT : FEEDBACK_IMPORT, null, 2)
  panel.state.invalidatePreview()
}

const here = dirname(fileURLToPath(import.meta.url))
const read = relative => readFile(resolve(here, relative), 'utf8')

async function compileSetup(file, bindings, props = {}) {
  const source = await read(file)
  const { descriptor } = parse(source)
  const compiled = compileScript(descriptor, { id: `test-${file}` }).content
    .replace(/^import[\s\S]*?from ['"][^'"]+['"];?\s*$/gm, '')
    .replace('export default', 'return')
  let mounted, unmounted
  let emitted = []
  const watchers = []
  const timers = new Map()
  let timerSeq = 0
  const watch = (sourceFn, callback, options) => {
    watchers.push({ sourceFn, callback, options })
    if (options?.immediate) callback(sourceFn())
    return () => {}
  }
  const api = {
    computed, nextTick, ref, watch,
    onMounted: callback => { mounted = callback },
    onBeforeUnmount: callback => { unmounted = callback },
    ...evaluationShared,
    setTimeout: (callback, delay) => {
      const id = ++timerSeq
      timers.set(id, { callback, delay, cleared: false })
      return id
    },
    clearTimeout: id => {
      if (timers.has(id)) timers.get(id).cleared = true
    },
    ...bindings,
  }
  const component = new Function(...Object.keys(api), compiled)(...Object.values(api))
  const state = component.setup(props, {
    expose: () => {},
    emit: (name, ...args) => { emitted.push([name, ...args]) },
  })
  return {
    state, source, descriptor, timers, watchers, emitted,
    mount: () => mounted && mounted(),
    unmount: () => unmounted && unmounted(),
    fireWatch: (index, ...args) => watchers[index]?.callback(...args),
  }
}

async function renderComponent(templateSource, state, components = {}) {
  const { descriptor } = parse(templateSource)
  const { code, errors } = compileTemplate({
    source: descriptor.template.content,
    id: 'render-eval-center-test',
    filename: attributeFilename(descriptor),
    compilerOptions: { mode: 'function' },
  })
  assert.deepEqual(errors, [])
  const render = new Function('Vue', code)(Vue)
  const warnings = []
  const app = Vue.createSSRApp({ components, setup: () => ({ ...state }), render })
  app.config.warnHandler = message => warnings.push(message)
  const html = await renderToString(app)
  assert.deepEqual(warnings, [])
  return html
}

function attributeFilename(descriptor) {
  return descriptor.filename || 'component.vue'
}

const ID_A = 'a'.repeat(64)
const ID_B = 'b'.repeat(64)

function deferred() {
  let resolve, reject
  const promise = new Promise((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

function datasetItem(overrides = {}) {
  return {
    dataset_id: ID_A,
    name: '问数回答示例',
    purpose: 'frozen_query_answer',
    stage: 'query_answer',
    case_count: 1,
    available_versions: ['legacy', 'gap_communicated'],
    source_type: 'query_answer_synthetic',
    ...overrides,
  }
}

function datasetDetail(overrides = {}) {
  return {
    ...datasetItem(),
    schema_version: 2,
    target: 'task_result',
    manual_review_count: 0,
    cases: [{
      case_id: 'case-1', verification_status: 'deterministic',
      evidence_refs: ['脱敏示例：合成 ERA5 冻结响应'],
    }],
    ...overrides,
  }
}

async function setupDatasetsPanel(overrides = {}, props = {}) {
  const calls = { catalog: [], detail: [], preview: [], create: [] }
  let mounted
  const bindings = {
    listDatasetCatalog: async params => {
      calls.catalog.push(params)
      return { total: 1, offset: params.offset, limit: params.limit, items: [datasetItem()], scanned: 2, corrupt_count: 0, scan_seconds: 0.01 }
    },
    getDatasetCatalogDetail: async id => { calls.detail.push(id); return datasetDetail({ dataset_id: id }) },
    previewQueryDataset: async payload => { calls.preview.push(payload); return { preview_hash: 'c'.repeat(64), stage: payload.stage, name: payload.name, total: payload.cases.length, source_type: 'query_feedback_offline', pending_manual_count: 0, available_versions: ['legacy', 'gap_communicated'], errors: [] } },
    createQueryDataset: async (payload, hash) => {
      calls.create.push({ payload, hash })
      return { dataset_id: ID_A, stage: payload.stage, name: payload.name, total: payload.cases.length, source_type: 'query_feedback_offline', pending_manual_count: 0, available_versions: ['legacy', 'gap_communicated'] }
    },
    ...overrides,
  }
  const panel = await compileSetup('./EvaluationDatasetsPanel.vue', bindings, props)
  await panel.mount()
  return { ...panel, calls }
}

test('evaluation center shell: admin sees only declared embedded project tabs, old action maps to center tab', async () => {
  const embedded = {
    id: 'ops-audit-evaluation', name: '评测标注', component: { name: 'OpsPanel' },
    adminOnly: true, settingsGroup: true, evaluationCenter: { label: '工单审核' },
  }
  const plain = { id: 'plain-project', name: '普通项目面板', component: { name: 'Plain' }, adminOnly: true }
  const adminState = { id: 'admin', is_admin: true }
  const panel = await compileSetup('./EvaluationCenter.vue', {
    projectPanels: [embedded, plain],
    projectConfig: { project: 'guangdong', hasModule: () => true, hasFeature: () => true },
    useAuthStore: () => ({ user: adminState }),
    isAdminUser: user => Boolean(user?.is_admin),
    EvaluationDatasetsPanel: { name: 'EvaluationDatasetsPanel' },
    EvaluationTrajectoryPanel: { name: 'EvaluationTrajectoryPanel' },
    QueryExperimentsPanel: { name: 'QueryExperimentsPanel' },
  }, { initialTab: 'ops-audit-evaluation' })
  assert.equal(panel.state.isAdmin.value, true)
  assert.deepEqual(panel.state.tabs.value.map(tab => tab.id), [
    'overview', 'trajectory', 'datasets', 'experiments', 'project:ops-audit-evaluation',
  ])
  assert.equal(panel.state.tabs.value.at(-1).label, '工单审核')
  assert.equal(panel.state.activeTab.value, 'project:ops-audit-evaluation')
  assert.equal(panel.state.visited.value['project:ops-audit-evaluation'], true)
  assert.equal(panel.state.embeddedPanels.value.some(item => item.id === 'plain-project'), false)

  // 旧动作 ID 也映射到中心页签，不绕过中心。
  panel.state.activeTab.value = 'overview'
  panel.state.selectTab('ops-audit-evaluation')
  assert.equal(panel.state.activeTab.value, 'project:ops-audit-evaluation')

  // 数据集点运行 → 带数据集和阶段进入对应实验子视图。
  panel.state.runDataset({ dataset_id: ID_A, stage: 'query_feedback' })
  assert.equal(panel.state.activeTab.value, 'experiments')
  assert.equal(panel.state.experimentSubtab.value, 'query')
  assert.equal(panel.state.queryPreset.value.datasetId, ID_A)
  assert.equal(panel.state.queryPreset.value.stage, 'query_feedback')
  assert.equal(panel.state.visited.value.queryExperiments, true)

  panel.state.runDataset({ dataset_id: ID_B, stage: 'context_diagnostics' })
  assert.equal(panel.state.experimentSubtab.value, 'diagnostic')
  assert.equal(panel.state.diagnosticPreset.value.datasetId, ID_B)
  assert.equal(panel.state.visited.value.trajectoryGroup, true)

  panel.state.handleNavigateFromTrajectory('trajectory')
  assert.equal(panel.state.activeTab.value, 'trajectory')
  panel.state.openDataset(ID_A)
  assert.equal(panel.state.activeTab.value, 'datasets')
  assert.equal(panel.state.datasetTarget.value.datasetId, ID_A)

  // 用户变化清空缓存与预选。
  panel.fireWatch(1, { id: 'other-admin' }, { id: 'other-project' })
  assert.equal(panel.state.visited.value.datasets, false)
  assert.equal(panel.state.visited.value.trajectoryGroup, false)
  assert.equal(panel.state.datasetTarget.value.datasetId, '')
})

test('evaluation center blocks ordinary users without mounting child requests', async () => {
  const user = { id: 'viewer', is_admin: false }
  const panel = await compileSetup('./EvaluationCenter.vue', {
    projectPanels: [{
      id: 'ops-audit-evaluation', name: '评测标注', component: { name: 'OpsPanel' },
      adminOnly: true, evaluationCenter: { label: '工单审核' },
    }],
    projectConfig: { project: 'guangdong' },
    useAuthStore: () => ({ user }),
    isAdminUser: value => Boolean(value?.is_admin),
    EvaluationTrajectoryPanel: { name: 'EvaluationTrajectoryPanel' },
    EvaluationDatasetsPanel: { name: 'EvaluationDatasetsPanel' },
    QueryExperimentsPanel: { name: 'QueryExperimentsPanel' },
  }, { initialTab: 'ops-audit-evaluation' })
  assert.equal(panel.state.isAdmin.value, false)
  assert.deepEqual(panel.state.tabs.value.map(tab => tab.id),
    ['overview', 'trajectory', 'datasets', 'experiments'])
  assert.equal(panel.state.visited.value.project, undefined)
  assert.equal(panel.state.visited.value.trajectoryGroup, false)
  const html = await renderComponent(panel.source, panel.state, {
    EvaluationTrajectoryPanel: { render: () => null },
    EvaluationDatasetsPanel: { render: () => null },
    QueryExperimentsPanel: { render: () => null },
  })
  assert.match(html, /无权限访问智能体评测中心/)
  assert.doesNotMatch(html, /质量概览/)
})

test('sidebar hides embedded project duplicates and main layout routes old actions through center', async () => {
  const sidebar = await read('../AssistantSidebar.vue')
  assert.match(sidebar, /filter\(module => !module\.evaluationCenter\)/)
  assert.match(sidebar, /name: '智能体评测中心'/)
  const layout = await read('../reactAnalysis/MainLayout.vue')
  assert.match(layout, /<EvaluationCenter\s+v-else-if="managementPanel === 'evaluation-trajectory'"/)
  assert.match(layout, /v-else-if="embeddedProjectPanel"/)
  const embedAt = layout.indexOf('embeddedProjectPanel')
  const genericAt = layout.indexOf('v-else-if="activeProjectPanel"')
  assert.ok(embedAt > 0 && genericAt > embedAt, '嵌入面板分支必须先于通用项目面板分支')
})

test('datasets panel loads catalog with filters/paging and rejects stale responses', async () => {
  const stale = deferred()
  const fresh = deferred()
  const calls = []
  const panel = await setupDatasetsPanel({
    listDatasetCatalog: params => {
      calls.push(params)
      if (calls.length === 1) {
        return Promise.resolve({ total: 0, offset: 0, limit: 10, items: [], scanned: 0, corrupt_count: 0, scan_seconds: 0 })
      }
      return calls.length === 2 ? stale.promise : fresh.promise
    },
  })
  panel.state.typeFilter.value = 'query_feedback'
  panel.state.searchText.value = '示例'
  const staleCall = panel.state.searchCatalog()
  panel.state.typeFilter.value = 'query_answer'
  const freshCall = panel.state.searchCatalog()
  assert.deepEqual(calls.at(-1), { type: 'query_answer', q: '示例', offset: 0, limit: 10 })
  fresh.resolve({ total: 2, offset: 0, limit: 10, items: [datasetItem({ dataset_id: ID_B })], scanned: 5, corrupt_count: 1, scan_seconds: 0.2 })
  await freshCall
  stale.resolve({ total: 99, offset: 0, limit: 10, items: [datasetItem({ dataset_id: ID_A, name: '旧' })], scanned: 1, corrupt_count: 0, scan_seconds: 0.1 })
  await staleCall
  assert.equal(panel.state.catalog.value.items[0].dataset_id, ID_B)
  assert.equal(panel.state.catalog.value.corrupt_count, 1)
  assert.equal(panel.state.catalogLoading.value, false)

  // 翻页保留筛选。
  const pagedCalls = []
  const panel2 = await setupDatasetsPanel({
    listDatasetCatalog: async params => {
      pagedCalls.push(params)
      return { total: 25, offset: params.offset, limit: params.limit, items: [], scanned: 1, corrupt_count: 0, scan_seconds: 0 }
    },
  })
  panel2.state.typeFilter.value = 'diagnostic'
  await panel2.state.searchCatalog()
  await panel2.state.pageCatalog(1)
  const lastCall = pagedCalls.at(-1)
  assert.equal(lastCall.offset, 10)
  assert.equal(lastCall.type, 'diagnostic')
})

test('datasets panel detail, id validation and run emits only for usable versions', async () => {
  const panel = await setupDatasetsPanel({
    getDatasetCatalogDetail: async id => id === ID_B
      ? datasetDetail({ dataset_id: id, stage: 'query_answer', available_versions: [] })
      : datasetDetail({ dataset_id: id }),
  })
  await panel.state.openDetail(ID_A)
  assert.equal(panel.state.detail.value.dataset_id, ID_A)
  assert.equal(panel.state.canRunStage('query_answer', ['legacy']), true)
  panel.state.runDataset(ID_A, 'query_answer')
  assert.deepEqual(panel.emitted.at(-1), ['run-dataset', { dataset_id: ID_A, stage: 'query_answer' }])

  panel.state.openIdInput.value = 'not-a-digest'
  await panel.state.openInputDataset()
  assert.match(panel.state.detailError.value, /64 位/)

  await panel.state.openDetail(ID_B)
  assert.equal(panel.state.canRunStage('query_answer', []), false)
  const emittedBefore = panel.emitted.length
  panel.state.runDataset(ID_B, 'query_answer')
  assert.equal(panel.emitted.length, emittedBefore, '回答版本交集为空时禁止运行')

  // 切换详情时迟到响应不得覆盖当前详情。
  const slow = deferred()
  const panel2 = await setupDatasetsPanel({
    getDatasetCatalogDetail: id => id === ID_B ? slow.promise : Promise.resolve(datasetDetail({ dataset_id: id })),
  })
  const pending = panel2.state.openDetail(ID_B)
  await panel2.state.openDetail(ID_A)
  slow.resolve(datasetDetail({ dataset_id: ID_B }))
  await pending
  assert.equal(panel2.state.detail.value.dataset_id, ID_A)
})

test('datasets panel preview invalidates on content change and save requires matching digest', async () => {
  const previewDeferred = deferred()
  const saveDeferred = deferred()
  const panel = await setupDatasetsPanel({
    previewQueryDataset: payload => previewDeferred.promise,
    createQueryDataset: (payload, hash) => saveDeferred.promise,
  })
  // 内联样例可直接解析预览（产品面不再内置演示数据）。
  fillImport(panel)
  assert.equal(JSON.parse(panel.state.importText.value).stage, 'query_feedback')
  fillImport(panel, 'query_answer')
  assert.equal(JSON.parse(panel.state.importText.value).stage, 'query_answer')
  fillImport(panel)
  const previewing = panel.state.previewImport()
  // 修改内容立即作废旧预览；旧响应迟到不得恢复确认状态。
  panel.state.importText.value = panel.state.importText.value.replace('脱敏问数反馈示例', '改名')
  panel.state.invalidatePreview()
  previewDeferred.resolve({
    preview_hash: 'c'.repeat(64), stage: 'query_feedback', name: '旧名称', total: 1,
    source_type: 'query_feedback_offline', pending_manual_count: 0,
    available_versions: ['legacy', 'gap_communicated'], errors: [],
  })
  await previewing
  assert.equal(panel.state.queryPreview.value, null)
  assert.equal(panel.state.queryPreviewing.value, false)

  // 重新预览并保存；保存请求带预览摘要。
  const panel2 = await setupDatasetsPanel({
    createQueryDataset: (payload, hash) => { panel2.calls.create.push({ payload, hash }); return saveDeferred.promise },
  })
  fillImport(panel2)
  await panel2.state.previewImport()
  assert.ok(panel2.state.queryPreview.value)
  assert.deepEqual(panel2.state.queryPreview.value.available_versions, ['legacy', 'gap_communicated'])
  const saving = panel2.state.saveImport()
  assert.equal(panel2.state.queryImporting.value, true)
  saveDeferred.resolve({ dataset_id: ID_A, stage: 'query_feedback', name: '脱敏问数反馈示例', total: 1, available_versions: ['legacy', 'gap_communicated'] })
  await saving
  assert.equal(panel2.state.queryPreview.value, null)
  assert.equal(panel2.state.importedDatasetId.value, ID_A)
  assert.equal(panel2.calls.create[0].hash, 'c'.repeat(64))
  assert.equal(panel2.calls.create[0].payload.stage, 'query_feedback')
  assert.equal(panel2.state.queryImporting.value, false)
  assert.equal(panel2.calls.detail.at(-1), ID_A)
})

test('datasets panel surfaces field errors, conflicts and oversized files', async () => {
  const panel = await setupDatasetsPanel({
    previewQueryDataset: async () => {
      const error = new Error('问数样例校验失败')
      error.status = 422
      error.fieldErrors = [{ field: 'cases[0].question', message: '不允许包含网络地址或文件 URL' }]
      throw error
    },
  })
  fillImport(panel)
  await panel.state.previewImport()
  assert.match(panel.state.importError.value, /cases\[0\]\.question/)
  assert.match(panel.state.importError.value, /网络地址/)
  assert.equal(panel.state.queryPreview.value, null)

  let resolveSave
  const panel2 = await setupDatasetsPanel({
    previewQueryDataset: async payload => {
      panel2.calls.preview.push(payload)
      return {
        preview_hash: 'c'.repeat(64), stage: 'query_feedback', name: '脱敏问数反馈示例',
        total: 1, source_type: 'query_feedback_offline', pending_manual_count: 0,
        available_versions: ['legacy', 'gap_communicated'], errors: [],
      }
    },
    createQueryDataset: () => new Promise((resolve, reject) => { resolveSave = reject }),
  })
  fillImport(panel2)
  await panel2.state.previewImport()
  const saving = panel2.state.saveImport()
  const conflict = new Error('样例内容与预览摘要不一致，请重新预览后再保存')
  conflict.status = 409
  resolveSave(conflict)
  await saving
  assert.equal(panel2.state.queryPreview.value, null)
  assert.match(panel2.state.importError.value, /重新预览/)
  assert.equal(panel2.state.queryImporting.value, false)

  // 超限文件不解析、不请求。
  await panel2.state.pickFile({ target: { files: [{ size: 300 * 1024, text: async () => '{}' }], value: 'x' } })
  assert.match(panel2.state.importError.value, /256KB/)
  panel2.state.importText.value = JSON.stringify({ stage: 'query_feedback', name: 'x', cases: [], extra: true })
  await panel2.state.previewImport()
  assert.match(panel2.state.importError.value, /顶层包含不允许的字段/)
  assert.equal(panel2.calls.preview.length, 1, '前端结构错误不发起请求')
})

function queryEvaluatorResponse() {
  return {
    evaluators: [
      { stage: 'query_feedback', name: 'query_feedback_scorer', version: '3', method: 'code',
        variants: ['legacy', 'gap_communicated'], planned_item: 'partial_gap_communication' },
      { stage: 'query_answer', name: 'query_answer_scorer', version: '3', method: 'code',
        note: '回答需真实执行或脱敏录制；开放文本交人工复核' },
    ],
  }
}

function queryJob(jobId, overrides = {}) {
  return {
    job_id: jobId, kind: 'query_feedback_rescore', stage: 'query_feedback',
    created_at: 1735689600, updated_at: 1735689601, dataset_id: ID_A,
    evaluator: { name: 'query_feedback_scorer', version: '3' },
    variant: 'legacy', source: 'offline_replay', progress: 100, status: 'completed',
    evaluation_run_id: 'r'.repeat(64), ...overrides,
  }
}

function queryReport(overrides = {}) {
  return {
    dataset_id: ID_A, stage: 'query_feedback',
    report: {
      experiment: {
        scenario: 'query_feedback', stage: 'query_feedback', dataset_id: ID_A,
        comparable: true, not_comparable_reasons: [],
        notes: ['no_planned_change_declared_reproduction_check'],
        planned_changes: [{ item: 'partial_gap_communication', baseline: 'legacy', candidate: 'gap_communicated' }],
        baseline: { job_id: 'j1', run_id: 'run-b', evaluator: { name: 'query_feedback_scorer', version: '3', method: 'code' }, versions: { variant: 'legacy' } },
        candidate: { job_id: 'j2', run_id: 'run-c', evaluator: { name: 'query_feedback_scorer', version: '3', method: 'code' }, versions: { variant: 'gap_communicated' } },
      },
      comparison: {
        total_cases: 2, paired_count: 1, paired_coverage: 0.5,
        baseline_coverage: 0.5, candidate_coverage: 1,
        baseline_counts: { scored: 1, unknown: 1, unsupported: 0, failed: 0 },
        candidate_counts: { scored: 2, unknown: 0, unsupported: 0, failed: 0 },
        baseline: { correct: 0 }, candidate: { correct: 1 }, deltas: { correct: 1 },
        mean_comparison: 'paired_means',
      },
      business_changes: { metric: 'correct', declared: true, fixed: ['case-a'], regressed: [], same_correct: [], same_error: [] },
      cases: [
        { case_id: 'case-a', relation: 'paired', business_change: 'fixed',
          expected: { status: 'partial' }, baseline_output: { status: 'success' }, candidate_output: { status: 'partial' },
          reasons: { baseline: 'check_failed:missing_scope_communicated', candidate: null },
          evidence: { source_refs: ['脱敏示例'] } },
        { case_id: 'case-b', relation: 'unscored_both', business_change: null, candidate_status: 'unknown',
          expected: { status: 'success' }, baseline_output: { shape: 'open_text', open_answer: '旧回答' },
          candidate_output: { shape: 'open_text', open_answer: '新回答' },
          reasons: { baseline: 'open_text_requires_manual_review', candidate: 'open_text_requires_manual_review' },
          evidence: null },
      ],
      review: [{ kind: 'unscored_both', count: 1 }],
    },
  }
}

async function setupQueryPanel(overrides = {}, props = {}) {
  const calls = { submit: [], list: [], detail: [], cancel: [], compare: [] }
  const api = {
    listQueryExperimentEvaluators: async () => queryEvaluatorResponse(),
    listDatasetCatalog: async ({ type }) => ({
      total: 0, offset: 0, limit: 50, items: [], scanned: 0, corrupt_count: 0, scan_seconds: 0,
      _type: type,
    }),
    getDatasetCatalogDetail: async id => datasetDetail({
      dataset_id: id, stage: 'query_feedback', purpose: 'frozen_query_feedback',
      source_type: 'query_feedback_offline', available_versions: ['legacy', 'gap_communicated'],
    }),
    listQueryExperiments: async params => {
      calls.list.push(params)
      return { total: 2, offset: params.offset, limit: params.limit, jobs: [
        queryJob('1'.repeat(32), { progress: 100, status: 'completed' }),
        queryJob('2'.repeat(32), { variant: 'gap_communicated', progress: 100, status: 'completed' }),
      ] }
    },
    submitQueryExperiment: async payload => { calls.submit.push(payload); return { job_id: '3'.repeat(32), status: 'queued' } },
    getQueryExperiment: async id => {
      calls.detail.push(id)
      return {
        job_id: id, stage: 'query_feedback', dataset_id: ID_A, status: 'queued', progress: 10, error: null,
        variant: 'legacy', source: 'offline_replay', created_at: 1735689600, updated_at: 1735689601,
        evaluator: { name: 'query_feedback_scorer', version: '3' }, result: null,
      }
    },
    cancelQueryExperiment: async id => { calls.cancel.push(id); return { job_id: id, status: 'cancelled' } },
    compareQueryExperiments: async (baseline, candidate) => {
      calls.compare.push([baseline, candidate])
      return queryReport()
    },
    ...overrides,
  }
  const panel = await compileSetup('./QueryExperimentsPanel.vue', api, props)
  await panel.mount()
  await nextTick()
  return { ...panel, calls }
}

test('query experiments: preset dataset, submit single side, poll current job and stop when hidden', async () => {
  const detailDeferred = deferred()
  const panel = await setupQueryPanel({
    getDatasetCatalogDetail: async id => datasetDetail({
      dataset_id: id, stage: 'query_feedback', purpose: 'frozen_query_feedback',
      source_type: 'query_feedback_offline', available_versions: ['legacy', 'gap_communicated'],
    }),
    submitQueryExperiment: async payload => {
      panel.calls.submit.push(payload)
      return { job_id: '3'.repeat(32), status: 'queued' }
    },
    getQueryExperiment: id => {
      panel.calls.detail.push(id)
      return detailDeferred.promise
    },
  }, { presetDatasetId: ID_A, presetStage: 'query_feedback' })
  assert.equal(panel.state.selectedDataset.value.dataset_id, ID_A)
  assert.equal(panel.state.evaluator.value.name, 'query_feedback_scorer')
  assert.deepEqual(panel.state.variantOptions.value, ['legacy', 'gap_communicated'])
  assert.equal(panel.state.selectedVariant.value, 'legacy')

  panel.state.selectedVariant.value = 'gap_communicated'
  const submit = panel.state.submitExperiment()
  const duplicate = panel.state.submitExperiment()
  await duplicate
  assert.equal(panel.calls.submit.length, 1, '提交中防重复点击')
  assert.deepEqual(panel.calls.submit[0], {
    dataset_id: ID_A, kind: 'query_feedback_rescore',
    evaluator: { name: 'query_feedback_scorer', version: '3' }, variant: 'gap_communicated',
  })
  detailDeferred.resolve({
    job_id: '3'.repeat(32), stage: 'query_feedback', dataset_id: ID_A, status: 'running', progress: 40,
    error: null, variant: 'gap_communicated', source: 'offline_replay',
    created_at: 1735689600, updated_at: 1735689601,
    evaluator: { name: 'query_feedback_scorer', version: '3' }, result: null,
  })
  await submit
  assert.equal(panel.state.lastSubmittedJobId.value, '3'.repeat(32))
  assert.equal(panel.state.currentJobId.value, '3'.repeat(32))
  assert.equal(panel.state.jobDetail.value.status, 'running')
  assert.ok([...panel.timers.values()].some(timer => !timer.cleared && timer.delay === 2000))

  // 切走后停止不可见轮询。
  panel.fireWatch(0, false)
  assert.equal([...panel.timers.values()].every(timer => timer.cleared), true)

  // 重新可见后手动轮询到终态：当前作业完成，轮询不再续排。
  panel.fireWatch(0, true)
  const panel2 = await setupQueryPanel({
    getQueryExperiment: async id => ({ ...queryJob(id), status: 'completed', result: {
      evaluation_run_id: 'r'.repeat(64), snapshot_id: 's'.repeat(64), variant: 'legacy', source: 'offline_replay',
      total: 1, counts: { scored: 1, unknown: 0, unsupported: 0, failed: 0 }, coverage: 1, cases: [],
    } }),
  })
  await panel2.state.openJob('4'.repeat(32))
  await panel2.state.pollDetail()
  assert.equal(panel2.state.jobDetail.value.status, 'completed')
  const timerCount = [...panel2.timers.values()].filter(timer => !timer.cleared).length
  await panel2.state.pollDetail()
  assert.equal([...panel2.timers.values()].filter(timer => !timer.cleared).length, timerCount)
})

test('query experiments: answer version intersection and stage mismatch prevent submit', async () => {
  const panel = await setupQueryPanel({
    getDatasetCatalogDetail: async id => datasetDetail({
      dataset_id: id, stage: 'query_answer', purpose: 'frozen_query_answer',
      source_type: 'query_answer_synthetic', available_versions: [],
    }),
  })
  await panel.state.loadDatasetDetail(ID_B, 'query_answer')
  assert.equal(panel.state.variantOptions.value.length, 0)
  assert.equal(panel.state.selectedVariant.value, '')
  await panel.state.submitExperiment()
  assert.equal(panel.calls.submit.length, 0)

  await panel.state.loadDatasetDetail(ID_B, 'query_feedback')
  assert.equal(panel.state.selectedDataset.value, null)
  assert.match(panel.state.datasetError.value, /阶段/)
})

test('query experiments: compare selection, swap, mismatch, stale responses and category filter', async () => {
  const firstCompare = deferred()
  let compareCount = 0
  const panel = await setupQueryPanel({
    compareQueryExperiments: (baseline, candidate) => {
      panel.calls.compare.push([baseline, candidate])
      compareCount += 1
      if (compareCount === 1) return firstCompare.promise
      if (compareCount === 2) return Promise.resolve(queryReport())
      return Promise.resolve({
        ...queryReport(),
        report: {
          ...queryReport().report,
          comparison: { ...queryReport().report.comparison, deltas: { correct: -1 } },
        },
      })
    },
  })
  const jobA = queryJob('a'.repeat(32))
  const jobB = queryJob('b'.repeat(32), { variant: 'gap_communicated' })
  const jobC = queryJob('c'.repeat(32), { dataset_id: ID_B })
  panel.state.jobs.value = [jobA, jobB, jobC]
  panel.state.setCompareSide('baseline', jobA)
  panel.state.setCompareSide('candidate', jobC)
  assert.match(panel.state.compareSelectionHint.value, /数据集不同/)
  panel.state.setCompareSide('candidate', jobA)
  assert.equal(panel.state.compareBaselineId.value, '', '同一作业不能同时占两侧')

  panel.state.setCompareSide('baseline', jobA)
  panel.state.setCompareSide('candidate', jobB)
  assert.equal(panel.state.compareSelectionHint.value, '')
  const stale = panel.state.runCompare()
  assert.equal(panel.state.comparing.value, true)
  // 改选候选释放忙状态并作废旧请求。
  panel.state.setCompareSide('candidate', jobC)
  assert.equal(panel.state.comparing.value, false)
  panel.state.setCompareSide('candidate', jobB)
  const fresh = panel.state.runCompare()
  await fresh
  assert.equal(panel.state.compareResult.value.report.comparison.deltas.correct, 1)
  firstCompare.resolve(queryReport())
  await stale
  assert.equal(panel.state.compareResult.value.report.comparison.deltas.correct, 1)
  assert.equal(panel.state.comparing.value, false)

  // 分类过滤：修复 / 持续正确 / 失去评分 / 双方未评分；不可比报告由模板隐藏业务结论。
  panel.state.compareFilter.value = 'fixed'
  assert.deepEqual(panel.state.filteredCases.value.map(row => row.case_id), ['case-a'])
  panel.state.compareFilter.value = 'unscored_both'
  assert.deepEqual(panel.state.filteredCases.value.map(row => row.case_id), ['case-b'])

  // 交换两侧自动重算，差值按交换后的方向重新请求。
  panel.state.swapCompareSides()
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(panel.calls.compare.at(-1), ['b'.repeat(32), 'a'.repeat(32)])
  assert.equal(panel.state.compareResult.value.report.comparison.deltas.correct, -1)
})

test('query experiments render comparable vs incomparable reports with synthetic and manual labels', async () => {
  const panel = await setupQueryPanel()
  const answerDataset = datasetDetail({
    stage: 'query_answer', purpose: 'frozen_query_answer',
    source_type: 'query_answer_synthetic', available_versions: ['legacy', 'gap_communicated'],
  })
  panel.state.selectedDataset.value = answerDataset
  panel.state.selectedVariant.value = 'legacy'
  const comparableReport = queryReport()
  comparableReport.report.experiment.stage = 'query_answer'
  comparableReport.report.experiment.scenario = 'query_answer'
  comparableReport.report.experiment.planned_changes = [{
    item: 'answer_recording_variant', baseline: 'legacy', candidate: 'gap_communicated',
    baseline_source: 'synthetic', candidate_source: 'synthetic',
  }]
  comparableReport.report.experiment.baseline.versions = { variant: 'legacy', recordings: { 'case-a': { source: 'synthetic' } } }
  comparableReport.report.experiment.candidate.versions = { variant: 'gap_communicated', recordings: { 'case-a': { source: 'synthetic' } } }
  comparableReport.report.cases[0].expected = {
    status: 'partial', kind: 'partial', record_count: 1, missing_cities: ['镇江市'],
  }
  comparableReport.report.cases[0].baseline_output = {
    shape: 'structured', status: 'success',
    scope: { date: '2025-11-01', unit: 'degC', missing_cities: [] },
    key_figures: { record_count: 1, exceed_hours: 0 },
  }
  comparableReport.report.cases[0].candidate_output = {
    shape: 'structured', status: 'partial',
    scope: { date: '2025-11-01', unit: 'degC', missing_cities: ['镇江市'] },
    key_figures: { record_count: 1, exceed_hours: 0 },
  }
  panel.state.compareResult.value = comparableReport
  let html = await renderComponent(panel.source, panel.state)
  assert.match(html, /合成回答：不代表线上改善结论/)
  assert.match(html, /同版本复现检查/)
  assert.match(html, /修复/)
  assert.match(html, /待人工复核/)
  assert.match(html, /仅提示复核，未创建审核任务/)
  assert.match(html, /差值（候选 − 基线）/)
  assert.match(html, /missing_cities=镇江市/)
  assert.match(html, /scope\.missing_cities=\[\]/)
  assert.match(html, /scope\.unit=degC/)
  assert.match(html, /record_count=1/)
  assert.match(html, /exceed_hours=0/)

  const incomparable = queryReport()
  incomparable.report.experiment.comparable = false
  incomparable.report.experiment.not_comparable_reasons = ['evaluator_identity_mismatch']
  incomparable.report.business_changes = { metric: null, declared: false, fixed: [], regressed: [], same_correct: [], same_error: [] }
  incomparable.report.cases = incomparable.report.cases.map(row => ({ ...row, business_change: null }))
  panel.state.compareResult.value = incomparable
  panel.state.compareFilter.value = 'all'
  html = await renderComponent(panel.source, panel.state)
  assert.match(html, /不可比，以下隐藏修复\/退化等业务结论/)
  assert.match(html, /评分器身份或版本不一致/)
  assert.doesNotMatch(html, /业务变化<\/h4>/)
  // 两侧事实仍保留。
  assert.match(html, /case-a/)
  assert.match(html, /脱敏示例/)
})

test('query experiments zero pairs and detail error retry are visible', async () => {
  let failures = 0
  const panel = await setupQueryPanel({
    getQueryExperiment: async id => {
      failures += 1
      if (failures === 1) throw new Error('network down')
      return { ...queryJob(id, { status: 'completed' }), result: null }
    },
  })
  await panel.state.openJob('5'.repeat(32))
  assert.equal(panel.state.currentJobId.value, '5'.repeat(32))
  assert.match(panel.state.detailError.value, /作业 ID 已保留/)
  await panel.state.refreshJob()
  assert.equal(panel.state.jobDetail.value.status, 'completed')

  const zero = queryReport()
  zero.report.comparison = {
    ...zero.report.comparison,
    paired_count: 0, paired_coverage: 0, baseline: {}, candidate: {}, deltas: {},
    mean_comparison: 'no_paired_cases',
  }
  panel.state.compareResult.value = zero
  panel.state.compareBaselineId.value = '1'.repeat(32)
  panel.state.compareCandidateId.value = '2'.repeat(32)
  const html = await renderComponent(panel.source, panel.state)
  assert.match(html, /无可配对案例/)
})


test('query experiments cancel reloads history and coverage drop stays visible', async () => {
  const cancelled = []
  const panel = await setupQueryPanel({
    cancelQueryExperiment: async id => { cancelled.push(id); return { job_id: id, status: 'cancelled' } },
    getQueryExperiment: async id => ({ ...queryJob(id, { status: 'cancelled', result: null }) }),
  })
  await panel.state.cancelJob('6'.repeat(32))
  assert.deepEqual(cancelled, ['6'.repeat(32)])
  assert.equal(panel.state.cancellingJobId.value, '')

  const drop = queryReport()
  drop.report.comparison = {
    ...drop.report.comparison,
    total_cases: 5, paired_count: 4, paired_coverage: 0.8,
    baseline_coverage: 1, candidate_coverage: 0.8,
    baseline_counts: { scored: 5, unknown: 0, unsupported: 0, failed: 0 },
    candidate_counts: { scored: 4, unknown: 0, unsupported: 0, failed: 1 },
  }
  drop.report.business_changes = { metric: 'correct', declared: true, fixed: [], regressed: [], same_correct: [], same_error: [] }
  drop.report.cases = [
    { case_id: 'case-lost', relation: 'lost_scoring', business_change: null,
      baseline_status: 'scored', candidate_status: 'failed',
      expected: { status: 'success' }, baseline_output: { status: 'success' }, candidate_output: null,
      reasons: { baseline: null, candidate: 'scorer_error' }, evidence: { source_refs: ['脱敏引用'] } },
  ]
  panel.state.compareResult.value = drop
  panel.state.compareBaselineId.value = '1'.repeat(32)
  panel.state.compareCandidateId.value = '2'.repeat(32)
  const html = await renderComponent(panel.source, panel.state)
  assert.match(html, /100\.0% → 80\.0%/)
  assert.match(html, /失去评分 1/)
  assert.match(html, /case-lost/)
})

test('shared evaluation API module exposes catalog and query experiment endpoints', async () => {
  const api = await read('../../api/evaluationTrajectory.js')
  for (const path of [
    "request(`/dataset-catalog?${query}`)",
    "request(`/dataset-catalog/${encodeURIComponent(datasetId)}`)",
    "request('/query-datasets/preview', json(payload))",
    "request('/query-datasets', json({ ...payload, preview_hash: previewHash }))",
    "request('/query-experiments/evaluators')",
    "request('/query-experiments', json(payload))",
    "request(`/query-experiments?offset=${encodeURIComponent(offset)}&limit=${encodeURIComponent(limit)}`)",
    '`/query-experiments/${encodeURIComponent(jobId)}`',
    '`/query-experiments/${encodeURIComponent(jobId)}/cancel`',
    "request('/query-experiments/compare'",
  ]) assert.ok(api.includes(path), path)
})


test('submit survives tab switch, keeps job id, and blocks duplicate during in-flight request', async () => {
  const pending = deferred()
  const submitCalls = []
  const listCalls = []
  const props = { presetDatasetId: ID_A, presetStage: 'query_feedback', active: true }
  const panel = await setupQueryPanel({
    submitQueryExperiment: async payload => { submitCalls.push(payload); return pending.promise },
    listQueryExperiments: async params => {
      listCalls.push(params)
      return { total: 0, offset: 0, limit: 10, jobs: [] }
    },
  }, props)
  assert.equal(panel.state.selectedDataset.value.dataset_id, ID_A)
  const listBefore = listCalls.length
  const first = panel.state.submitExperiment()
  assert.equal(panel.state.submitting.value, true)
  // 切走页签不得释放提交锁或丢弃回执。
  props.active = false
  panel.fireWatch(0, false)
  assert.equal(panel.state.submitting.value, true)
  await panel.state.submitExperiment()
  assert.equal(submitCalls.length, 1, '切页签后仍处于提交中，不可重复提交')
  pending.resolve({ job_id: '9'.repeat(32), status: 'queued' })
  await first
  assert.equal(panel.state.lastSubmittedJobId.value, '9'.repeat(32))
  assert.equal(panel.state.submitting.value, false)
  assert.equal(listCalls.length, listBefore, '隐藏时不发起刷新请求')
  props.active = true
  panel.fireWatch(0, true)
  await nextTick()
  assert.ok(listCalls.length > listBefore, '重新可见时补刷新历史并保留回执')
  assert.equal(panel.state.lastSubmittedJobId.value, '9'.repeat(32))
})

test('query case detail exposes whitelisted feedback and answer evidence fields', () => {
  const expected = evaluationShared.formatQueryExpected({
    status: 'partial', kind: 'partial', record_count: 1, missing_cities: ['镇江市'],
    key_figures: { exceed_hours: 0, record_count: 1 },
  })
  assert.match(expected, /status=partial/)
  assert.match(expected, /missing_cities=镇江市/)
  assert.match(expected, /record_count=1/)
  assert.match(expected, /exceed_hours=0/)

  const feedback = evaluationShared.formatQueryOutput({
    status: 'partial', success: true, record_count: 2, data_rows: 2, data_complete: false,
    coverage: { available_cities: ['泰州市'], missing_cities: ['镇江市'], zero_data_cities: ['镇江市'] },
    missing_note: '镇江市未取得数据',
    model_message_head: '{"status":"partial","coverage":{"missing_cities":["镇江市"]}}',
    model_message_chars: 128,
  }, 'query_feedback')
  assert.match(feedback, /status=partial/)
  assert.match(feedback, /record_count=2/)
  assert.match(feedback, /data_complete=false/)
  assert.match(feedback, /missing_cities=镇江市/)
  assert.match(feedback, /missing_note=镇江市未取得数据/)
  assert.match(feedback, /model_message=.*128字符/)

  const baseline = evaluationShared.formatQueryOutput({
    shape: 'structured', status: 'success',
    scope: { date: '2025-11-01', unit: 'degC', missing_cities: [] },
    key_figures: { record_count: 1, exceed_hours: 0 },
  }, 'query_answer')
  assert.match(baseline, /scope\.date=2025-11-01/)
  assert.match(baseline, /scope\.unit=degC/)
  assert.match(baseline, /scope\.missing_cities=\[\]/)
  assert.match(baseline, /key_figures=.*record_count=1/)
  assert.match(baseline, /exceed_hours=0/)

  const candidate = evaluationShared.formatQueryOutput({
    shape: 'structured', status: 'partial',
    scope: { date: '2025-11-01', unit: 'degC', missing_cities: ['镇江市'] },
    key_figures: { record_count: 1 },
  }, 'query_answer')
  assert.match(candidate, /scope\.missing_cities=镇江市/)
})

test('experiment subtab keeps query panel mounted after first visit', async () => {
  const user = { id: 'admin', is_admin: true }
  const panel = await compileSetup('./EvaluationCenter.vue', {
    projectPanels: [],
    projectConfig: { project: 'default', hasModule: () => true, hasFeature: () => true },
    useAuthStore: () => ({ user }),
    isAdminUser: value => Boolean(value?.is_admin),
    EvaluationTrajectoryPanel: { name: 'EvaluationTrajectoryPanel' },
    EvaluationDatasetsPanel: { name: 'EvaluationDatasetsPanel' },
    QueryExperimentsPanel: { name: 'QueryExperimentsPanel' },
  }, { initialTab: 'overview' })
  panel.state.selectTab('experiments')
  panel.state.selectExperimentSubtab('query')
  assert.equal(panel.state.visited.value.queryExperiments, true)
  panel.state.selectExperimentSubtab('diagnostic')
  assert.equal(panel.state.visited.value.queryExperiments, true, '切到诊断复评不清空已访问标记')
  panel.state.selectExperimentSubtab('query')
  assert.equal(panel.state.visited.value.queryExperiments, true)
  assert.match(panel.source, /v-show="experimentSubtab === 'query'"/)
  assert.doesNotMatch(panel.source, /v-if="experimentSubtab === 'query'"/)
  assert.match(panel.source, /:active="activeTab === 'experiments' && experimentSubtab === 'query'"/)
})


test('submit failure while hidden keeps error visible after returning', async () => {
  const pending = deferred()
  const props = { presetDatasetId: ID_A, presetStage: 'query_feedback', active: true }
  const panel = await setupQueryPanel({
    submitQueryExperiment: () => pending.promise,
  }, props)
  const submitting = panel.state.submitExperiment()
  props.active = false
  panel.fireWatch(0, false)
  pending.reject(new Error('提交失败：worker 不可用'))
  await submitting
  assert.match(panel.state.submitError.value, /worker 不可用/)
  props.active = true
  panel.fireWatch(0, true)
  await nextTick()
  assert.match(panel.state.submitError.value, /worker 不可用/)
  assert.equal(panel.state.submitting.value, false)
})

test('hide during history refresh skips invisible detail request and refreshes history on return', async () => {
  const submitDeferred = deferred()
  const listDeferred = deferred()
  let listCalls = 0
  let detailCalls = 0
  const props = { presetDatasetId: ID_A, presetStage: 'query_feedback', active: true }
  const panel = await setupQueryPanel({
    submitQueryExperiment: () => submitDeferred.promise,
    listQueryExperiments: params => {
      listCalls += 1
      if (listCalls === 1) {
        return Promise.resolve({ total: 0, offset: params.offset, limit: params.limit, jobs: [] })
      }
      return listDeferred.promise
    },
    getQueryExperiment: async id => {
      detailCalls += 1
      return { job_id: id, stage: 'query_feedback', dataset_id: ID_A, status: 'queued', progress: 0, result: null }
    },
  }, props)
  const submitting = panel.state.submitExperiment()
  submitDeferred.resolve({ job_id: '8'.repeat(32), status: 'queued' })
  await Promise.resolve()
  await Promise.resolve()
  assert.equal(listCalls, 2, '提交成功开始刷新历史')
  props.active = false
  panel.fireWatch(0, false)
  listDeferred.resolve({ total: 0, offset: 0, limit: 10, jobs: [] })
  await submitting
  assert.equal(detailCalls, 0, '隐藏期间不得发起详情请求')
  assert.equal(panel.state.lastSubmittedJobId.value, '8'.repeat(32))
  assert.equal(panel.state.submitting.value, false)
  const beforeReturn = listCalls
  props.active = true
  panel.fireWatch(0, true)
  await nextTick()
  assert.ok(listCalls > beforeReturn, '返回页面后补刷新历史列表')
  assert.equal(detailCalls, 0)
})


test('second history refresh completion cannot override a manually opened experiment', async () => {
  const submitDeferred = deferred()
  const pendingLists = []
  const detailCalls = []
  let listCalls = 0
  const props = { presetDatasetId: ID_A, presetStage: 'query_feedback', active: true }
  const panel = await setupQueryPanel({
    submitQueryExperiment: () => submitDeferred.promise,
    listQueryExperiments: params => {
      listCalls += 1
      if (listCalls === 1) {
        return Promise.resolve({ total: 0, offset: params.offset, limit: params.limit, jobs: [] })
      }
      return new Promise(resolve => pendingLists.push(resolve))
    },
    getQueryExperiment: async id => {
      detailCalls.push(id)
      return { ...queryJob(id, { status: 'completed', result: null }), result: null }
    },
  }, props)
  const flush = () => new Promise(resolve => setImmediate(resolve))
  const submitting = panel.state.submitExperiment()
  submitDeferred.resolve({ job_id: 'a'.repeat(32), status: 'queued' })
  await flush()
  assert.equal(listCalls, 2)
  assert.equal(pendingLists.length, 1)

  // 第一次历史刷新尚未完成：快速切走再返回，返回后第一次刷新代次作废，触发二次刷新。
  props.active = false
  panel.fireWatch(0, false)
  props.active = true
  panel.fireWatch(0, true)
  pendingLists[0]({ total: 0, offset: 0, limit: 10, jobs: [] })
  await flush()
  assert.equal(listCalls, 3, '触发二次历史刷新')
  assert.equal(pendingLists.length, 2)

  // 二次刷新完成前，用户主动查看实验 B。
  await panel.state.openJob('b'.repeat(32))
  assert.deepEqual(detailCalls, ['b'.repeat(32)])
  assert.equal(panel.state.currentJobId.value, 'b'.repeat(32))

  pendingLists[1]({ total: 0, offset: 0, limit: 10, jobs: [] })
  await submitting
  // 旧提交 A 的自动打开不得覆盖用户已选中的 B。
  assert.deepEqual(detailCalls, ['b'.repeat(32)])
  assert.equal(panel.state.currentJobId.value, 'b'.repeat(32))
  assert.equal(panel.state.lastSubmittedJobId.value, 'a'.repeat(32))
  assert.equal(panel.state.submitting.value, false)
})

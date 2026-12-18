import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { computed, ref } from 'vue'
import { renderToString } from '@vue/server-renderer'

const here = dirname(fileURLToPath(import.meta.url))
const read = relative => readFile(resolve(here, relative), 'utf8')
const panelTemplate = () => readFileSync(resolve(here, './OpsAuditEvaluationPanel.vue'), 'utf8')

const SHARED_REPORT = {
  experiment: {
    scenario: 'gd_ops_audit_rf_weekly_range', stage: 'rf_weekly_range',
    notes: ['no_planned_change_declared_reproduction_check'],
    baseline: { run_id: 'run-b' }, candidate: { run_id: 'run-c' },
  },
  comparison: { paired_count: 2 },
  business_changes: { metric: 'correct', declared: true, fixed: ['case-a'], regressed: ['case-b'] },
  cases: [
    { case_id: 'case-a', relation: 'paired', business_change: 'fixed',
      expected: { label: 'no_issue' }, baseline_output: { prediction: 'issue' },
      candidate_output: { prediction: 'no_issue' }, evidence: { order_code: 'A', field: 'SO2' } },
    { case_id: 'case-b', relation: 'paired', business_change: 'regressed',
      expected: { label: 'issue' }, baseline_output: { prediction: 'issue' },
      candidate_output: { prediction: 'no_issue' }, evidence: { order_code: 'B', field: 'NOX' } },
    { case_id: 'case-c', relation: 'unscored_both', business_change: null,
      expected: null, baseline_output: null, candidate_output: null, evidence: null },
  ],
  review: [{ kind: 'regressed', case_ids: ['case-b'], count: 1 }],
}

const INCOMPARABLE_REPORT = {
  ...SHARED_REPORT,
  experiment: {
    ...SHARED_REPORT.experiment,
    comparable: false,
    not_comparable_reasons: ['shared_report_planned_change_unverified'],
  },
  business_changes: {metric: null, declared: false, fixed: [], regressed: [],
                     same_correct: [], same_error: []},
  cases: SHARED_REPORT.cases.map(row => ({...row, business_change: null})),
  review: [{kind: 'shared_report_planned_change_unverified',
            case_ids: ['co_weekly_check_profiles/RF_W_GASEOUSCHECK_CO/fields/1/ranges/API/min'],
            count: 1}],
}


async function setupPanel(overrides = {}, props = {}) {
  const source = await read('./OpsAuditEvaluationPanel.vue')
  const { descriptor } = parse(source)
  const compiled = compileScript(descriptor, { id: 'gd-eval-test' }).content
    .replace(/^import[\s\S]*?from ['"][^'"]+['"];?\s*$/gm, '')
    .replace('export default', 'return')
  let mounted, unmounted
  const watchers = []
  const timers = new Map()
  let timerSeq = 0
  const api = {
    listAuditTasks: async () => ({ tasks: [] }),
    listExecutions: async () => ({ executions: [] }),
    freezeDataset: async () => ({ dataset_id: 'd1' }),
    listDatasets: async () => ({ datasets: [] }),
    getDiagnostics: async () => ({}),
    getWorklist: async () => ({ items: [], total: 0, next_offset: null, progress: null }),
    getProgress: async () => ({ progress: null }),
    getCase: async () => ({}),
    submitLabels: async () => ({ dataset_id: 'd2' }),
    submitScore: async () => ({}),
    getJob: async () => ({}),
    listRuns: async () => ({ runs: [] }),
    getRunResult: async () => ({}),
    getVisualPlan: async () => ({ task_count: 0, candidate_orders: 0, strata: [] }),
    sampleDataset: async () => ({ dataset_id: 'd3', order_codes: [], visual_case_count: 0 }),
    submitSeal: async () => ({ job_id: 'job-seal', status: 'queued' }),
    submitPrelabel: async () => ({ job_id: 'job-prelabel', status: 'queued' }),
    submitVisualRun: async () => ({ job_id: 'job-run', status: 'queued', stage: 'attachment_visual' }),
    getVisualCase: async () => ({ rule_question: '照片水印时间是否在维护时段内？', form_values: {},
                                 images: [], image_missing_count: 0, label: { label: 'unknown' } }),
    getVisualPrelabel: async () => ({ prelabel: { label: 'issue' }, agree: true }),
    getSealedImage: async sha => ({ sha256: sha, data_url: `data:image/jpeg;base64,${sha}` }),
    getVisualResult: async () => ({ run_id: 'run-v', funnel: {}, gates: { by_rule: {}, not_passed: {} } }),
    listComparisons: async () => ({ comparisons: [{ comparison_id: 'c1', output_stage: 'rf_weekly_range' }] }),
    getComparison: async id => ({ comparison_id: id, shared_report: SHARED_REPORT }),
    OpsAuditEvidence: {},
    ...overrides,
  }
  const bindings = {
    computed, ref,
    watch: (sourceFn, callback, options) => {
      watchers.push({ sourceFn, callback, options })
      if (options?.immediate) callback(sourceFn())
      return () => {}
    },
    onMounted: callback => { mounted = callback },
    onBeforeUnmount: callback => { unmounted = callback },
    setTimeout: (callback, delay) => {
      const id = ++timerSeq
      timers.set(id, { callback, delay, cleared: false })
      return id
    },
    clearTimeout: id => { if (timers.has(id)) timers.get(id).cleared = true },
    ...api,
  }
  const component = new Function(...Object.keys(bindings), compiled)(...Object.values(bindings))
  const state = component.setup(props, { expose: () => {}, emit: () => {} })
  return { state, source, watchers, timers, mount: () => mounted(), unmount: () => unmounted() }
}

test('entry keeps legacy, feature and administrator gating and declares center embedding', async () => {
  const entry = await read('./management.js')
  assert.match(entry, /id: 'ops-audit-evaluation'/)
  assert.match(entry, /component: OpsAuditEvaluationPanel/)
  assert.match(entry, /adminOnly: true/)
  assert.match(entry, /requiredModule: 'legacy'/)
  assert.match(entry, /requiredFeature: 'ops_audit_evaluation'/)
  assert.match(entry, /evaluationCenter: \{ label: '工单审核' \}/)
})

test('api module exposes the guangdong evaluation endpoints', async () => {
  const api = await read('./opsAuditEvaluation.js')
  assert.match(api, /const BASE = `\$\{API_BASE_URL\}\/gd\/ops-audit-evaluation`/)
  for (const fn of ['listAuditTasks', 'freezeDataset', 'getWorklist', 'submitLabels',
    'submitScore', 'listRuns', 'listComparisons', 'getComparison']) {
    assert.match(api, new RegExp(`export const ${fn} =`), fn)
  }
})

test('clicking 变化明细 fetches the comparison and shows per-case rows', async () => {
  const fetches = []
  const { state } = await setupPanel({
    getComparison: async id => { fetches.push(id); return { comparison_id: id, shared_report: SHARED_REPORT } },
  })
  state.comparisons.value = [{ comparison_id: 'c1', output_stage: 'rf_weekly_range' }]
  await state.openSharedReport({ comparison_id: 'c1' })
  assert.deepEqual(fetches, ['c1'])
  assert.ok(state.sharedReport.value, '报告缺失：面板可能未导入 getComparison')
  assert.equal(state.sharedError.value, '')
  assert.equal(state.sharedLoading.value, false)
  assert.equal(state.filteredSharedCases.value.length, 3)
  // 逐例回查：预期、两侧实际、证据
  const fixed = state.filteredSharedCases.value.find(row => row.case_id === 'case-a')
  assert.equal(fixed.business_change, 'fixed')
  assert.deepEqual(fixed.evidence, { order_code: 'A', field: 'SO2' })
})

test('filter switch is client-side only and re-computes without refetching', async () => {
  const fetches = []
  const { state } = await setupPanel({
    getComparison: async id => { fetches.push(id); return { comparison_id: id, shared_report: SHARED_REPORT } },
  })
  await state.openSharedReport({ comparison_id: 'c1' })
  state.sharedFilter.value = 'regressed'
  assert.deepEqual(state.filteredSharedCases.value.map(row => row.case_id), ['case-b'])
  state.sharedFilter.value = 'changed'
  assert.deepEqual(state.filteredSharedCases.value.map(row => row.case_id), ['case-a', 'case-b'])
  state.sharedFilter.value = 'unscored_both'
  assert.deepEqual(state.filteredSharedCases.value.map(row => row.case_id), ['case-c'])
  assert.equal(fetches.length, 1, '筛选是既有 computed 的本地过滤，不应再次请求')
})

test('missing report and failed request stay visible and drop stale detail', async () => {
  const { state } = await setupPanel({
    getComparison: async id => {
      if (id === 'old') return { comparison_id: id, shared_report: SHARED_REPORT }
      if (id === 'empty') return { comparison_id: id, shared_report: null }
      throw new Error('比较记录不可读')
    },
  })
  await state.openSharedReport({ comparison_id: 'old' })
  assert.ok(state.sharedReport.value)
  // 旧记录没有报告：提示出现且不留下上一条详情。
  await state.openSharedReport({ comparison_id: 'empty' })
  assert.equal(state.sharedReport.value, null)
  assert.match(state.sharedError.value, /没有共享差异报告/)
  // 请求失败：提示可见（在报告条件之外），且不留下前一条详情。
  await state.openSharedReport({ comparison_id: 'broken' })
  assert.equal(state.sharedReport.value, null)
  assert.match(state.sharedError.value, /比较记录不可读/)
})

test('late response after switching comparisons does not override the current report', async () => {
  let release
  const gate = new Promise(resolve => { release = resolve })
  const { state } = await setupPanel({
    getComparison: async id => {
      if (id === 'slow') return gate.then(() => ({ comparison_id: id, shared_report: SHARED_REPORT }))
      return { comparison_id: id, shared_report: { ...SHARED_REPORT, stage: 'other' } }
    },
  })
  const slow = state.openSharedReport({ comparison_id: 'slow' })
  await state.openSharedReport({ comparison_id: 'fast' })
  assert.equal(state.sharedReport.value.stage, 'other')
  release()
  await slow
  assert.equal(state.sharedReport.value.stage, 'other', '迟到响应不得覆盖当前报告')
  assert.equal(state.sharedLoading.value, false)
})

test('switching tab, reloading dataset or closing clears the report and in-flight request', async () => {
  let release
  const gate = new Promise(resolve => { release = resolve })
  const { state, unmount } = await setupPanel({
    getComparison: async id => gate.then(() => ({ comparison_id: id, shared_report: SHARED_REPORT })),
  })
  const inFlight = state.openSharedReport({ comparison_id: 'c1' })
  await state.switchTab('scoring')
  release()
  await inFlight
  assert.equal(state.sharedReport.value, null)
  assert.equal(state.sharedLoading.value, false, '离开比较页后清理在途加载状态')
  assert.equal(state.sharedFilter.value, 'all')

  await state.openSharedReport({ comparison_id: 'c1' })
  assert.ok(state.sharedReport.value)
  await state.loadDataset()
  assert.equal(state.sharedReport.value, null, '换数据集/任务清理旧报告')

  await state.openSharedReport({ comparison_id: 'c1' })
  unmount()
  assert.equal(state.sharedReport.value, null, '关闭面板清理报告与在途请求')
})

test('incomparable report hides business numbers/filter and shows blocking reasons', async () => {
  const { state } = await setupPanel({
    getComparison: async id => ({comparison_id: id, shared_report: INCOMPARABLE_REPORT}),
  })
  await state.openSharedReport({comparison_id: 'c1'})
  assert.equal(state.sharedComparable.value, false)
  assert.deepEqual(state.incomparableReasons.value, ['shared_report_planned_change_unverified'])
  assert.equal(state.filteredSharedCases.value.every(row => row.business_change === null), true)
  const row = state.filteredSharedCases.value[0]
  assert.equal(row.relation, 'paired')
  assert.ok(row.baseline_output && row.candidate_output)
  assert.match(panelTemplate(), /v-if="!sharedComparable"/)
  assert.match(panelTemplate(), /incomparableReasons\.join/)
  assert.match(panelTemplate(), /<div class="toolbar" v-else>/)
})

test('comparable control report still shows one fix', async () => {
  const { state } = await setupPanel({
    getComparison: async id => ({comparison_id: id, shared_report: SHARED_REPORT}),
  })
  await state.openSharedReport({comparison_id: 'c1'})
  assert.equal(state.sharedComparable.value, true)
  assert.deepEqual(state.incomparableReasons.value, [])
  const fixed = state.filteredSharedCases.value.filter(row => row.business_change === 'fixed')
  assert.equal(fixed.length, 1)
  assert.deepEqual(fixed[0].evidence, {order_code: 'A', field: 'SO2'})
})

test('page keeps the labeling flow: worklist, evidence, verdict submission, scoring', async () => {
  const panel = await read('./OpsAuditEvaluationPanel.vue')
  assert.match(panel, /getWorklist\(/)
  assert.match(panel, /getCase\(/)
  assert.match(panel, /submitLabels\(/)
  assert.match(panel, /submitScore\(/)
  assert.match(panel, /OpsAuditEvidence/)
  assert.match(panel, /selectedDatasetId\.value = result\.dataset_id/)
})

test('verdict form asks only for a verdict and an optional note', async () => {
  const calls = []
  const item = { kind: 'range_kept', rule_id: 'RF_RANGE_OUT_OF_SPEC', title: '留存超量程', reason: '',
                 case_ids: ['c1'], labeled: 0 }
  const { state } = await setupPanel({
    getWorklist: async () => ({ items: [item], total: 1, next_offset: null,
                                progress: { labeled: 0, cases: 1, pending: 1 } }),
    submitLabels: async (datasetId, body) => { calls.push(body); return { dataset_id: 'd2', case_ids: body.case_ids } },
  })
  state.selectedDatasetId.value = 'd1'
  state.worklist.value = [item]
  await state.openItem(item)
  state.verdict.value = { label: 'no_issue', note: '' }
  await state.submit()
  assert.deepEqual(calls, [{ case_ids: ['c1'], label: 'no_issue', note: '' }])
  const form = panelTemplate().match(/<form class="verdict-form"[\s\S]*?<\/form>/)[0]
  assert.match(form, /判定说明（选填）/)
  assert.doesNotMatch(form, /归因|业务规范依据|standard_ref|verdict\.cause/)
})

test('progress shows worklist items and case counts separately', async () => {
  // 一项可含多条案例：页签徽标给"项"，标题给"条案例"，避免把 110 条案例误读成 110 项。
  const panel = panelTemplate()
  assert.match(panel, /已标注 \{\{ progress\.labeled \}\} \/ \{\{ progress\.cases \}\} 条案例/)
  assert.match(panel, /progress\.pending_items \}\} 项待办/)
  assert.match(panel, /tab-count[\s\S]{0,260}progress\.pending_items/)
})


test('embedded mode hides duplicate page header and keeps dataset toolbar', async () => {
  const panel = await setupPanel({}, { embedded: true, active: true })
  panel.state.datasets.value = [{ dataset_id: 'd1', name: '工单集', case_count: 2, created_at: '2026-12-15' }]
  panel.state.selectedDatasetId.value = 'd1'
  const { descriptor } = parse(panel.source)
  const { code, errors } = compileTemplate({
    source: descriptor.template.content, id: 'gd-render-embedded',
    filename: 'OpsAuditEvaluationPanel.vue', compilerOptions: { mode: 'function' },
  })
  assert.deepEqual(errors, [])
  const render = new Function('Vue', code)(Vue)
  const warnings = []
  const app = Vue.createSSRApp({
    components: { OpsAuditEvidence: { render: () => null } },
    setup: () => ({ ...panel.state, embedded: true, active: true }),
    render,
  })
  app.config.warnHandler = message => warnings.push(message)
  const html = await renderToString(app)
  assert.deepEqual(warnings, [])
  assert.match(html, /embedded-toolbar/)
  assert.match(html, /工单集/)
  assert.doesNotMatch(html, /<h2>评测标注<\/h2>/)
})

test('hidden embedded panel stops scoring poll timer', async () => {
  const panel = await setupPanel({
    listRuns: async () => ({ runs: [{ job_id: 'j1', status: 'running' }] }),
  }, { embedded: true, active: true })
  panel.state.selectedDatasetId.value = 'd1'
  await panel.state.loadRuns()
  assert.equal([...panel.timers.values()].filter(timer => !timer.cleared && timer.delay === 3000).length, 1)
  const activeWatcher = panel.watchers.find(item => String(item.sourceFn).includes('props.active'))
  assert.ok(activeWatcher)
  activeWatcher.callback(false)
  assert.equal([...panel.timers.values()].every(timer => timer.cleared), true)

  const hidden = await setupPanel({
    listRuns: async () => ({ runs: [{ job_id: 'j1', status: 'running' }] }),
  }, { embedded: true, active: false })
  hidden.state.selectedDatasetId.value = 'd1'
  await hidden.state.loadRuns()
  assert.equal(hidden.timers.size, 0)
})

test('visual labeling keeps evidence hidden until a human verdict is written', async () => {
  const item = { kind: 'visual_hit_pending', rule_id: null, title: '命中待判：共 1 条', reason: '',
                 case_ids: ['v1'], labeled: 0, pending: 1, case_states: { v1: 'unknown' } }
  let verdictWritten = false
  const photos = []
  const { state } = await setupPanel({
    getWorklist: async () => ({ items: [item], total: 1, next_offset: null, progress: null,
                                visual: { run_id: 'run-v', progress: { pending: 1 } } }),
    getVisualCase: async () => ({
      rule_question: '两周清洗维护照片的水印打卡时间，是否落在流程记录的维护时段内？',
      form_values: { maintenance_windows: ['2026-12-01 09:00:00 ~ 2026-12-01 12:00:00'] },
      images: [{ sha256: 'a'.repeat(64), filename: 'W2.jpg' }], image_missing_count: 1,
      label: verdictWritten
        ? { label: 'issue', source: 'human_feedback', recorded_at: '2026-12-18T00:00:00Z' }
        : { label: 'unknown', source: 'unlabeled' }
    }),
    getSealedImage: async sha => { photos.push(sha); return { data_url: `data:image/jpeg;base64,${sha}` } },
    getVisualPrelabel: async () => ({ prelabel: { label: 'issue', reason: '水印在维护时段之外' }, agree: true }),
  })
  state.selectedDatasetId.value = 'd1'
  state.worklist.value = [item]
  await state.openItem(item)
  assert.equal(state.isVisualItem.value, true)
  assert.equal(state.evidenceRevealed.value, false, '判定前不揭晓自动审核结论')
  assert.equal(state.caseEvidence.value.rule_question.includes('水印打卡时间'), true)
  assert.deepEqual(state.caseEvidence.value.form_values, {
    maintenance_windows: ['2026-12-01 09:00:00 ~ 2026-12-01 12:00:00']
  })
  assert.equal(state.caseEvidence.value.image_urls['a'.repeat(64)], `data:image/jpeg;base64,${'a'.repeat(64)}`)
  assert.deepEqual(photos, ['a'.repeat(64)], '照片只按封存哈希取')
  assert.equal(state.prelabel.value, null, '判定前不取预标')

  verdictWritten = true
  await state.loadCase()
  assert.equal(state.evidenceRevealed.value, true)
  assert.equal(state.prelabel.value.agree, true)
  const evidence = await read('./OpsAuditEvidence.vue')
  assert.match(evidence, /<template v-if="reveal">/)
  assert.match(evidence, /rule_question/)
  assert.match(evidence, /现场照片/)
  assert.match(evidence, /表单填写值/)
})

test('visual scoring tab submits sampling, sealing, prelabel and replay as jobs', async () => {
  const calls = []
  const { state } = await setupPanel({
    getVisualPlan: async () => ({ task_count: 12, candidate_orders: 10, strata: [] }),
    sampleDataset: async (datasetId, body) => {
      calls.push(['sample', body])
      return { dataset_id: 'd2', order_codes: ['W1', 'W2'], visual_case_count: 3 }
    },
    submitSeal: async (datasetId, body) => { calls.push(['seal', body]); return { job_id: 'job-1' } },
    submitPrelabel: async (datasetId, body) => { calls.push(['prelabel', body]); return { job_id: 'job-2' } },
    submitVisualRun: async (datasetId, body) => { calls.push(['run', body]); return { job_id: 'job-3' } },
    submitScore: async (datasetId, body) => { calls.push(['score', body]); return { job_id: 'job-4' } },
    listRuns: async () => ({ runs: [{ job_id: 'job-1', status: 'completed', run_id: 'run-1',
                                     stage: 'attachment_visual' }] }),
  })
  state.selectedDatasetId.value = 'd1'
  state.visualForm.value = { sampleSize: 50, rareFloor: 2, repeat: 2, maxVisionCalls: 300 }
  await state.doSample()
  await state.doSeal()
  await state.doPrelabel()
  await state.doVisualRun('candidate')
  await state.rescoreVisual('run-1')
  assert.deepEqual(calls, [
    ['sample', { sample_size: 50, rare_floor: 2 }],
    ['seal', {}],
    ['prelabel', { max_vision_calls: 300 }],
    ['run', { variant: 'candidate', repeat: 2, max_vision_calls: 300 }],
    ['score', { stage: 'attachment_visual', run_id: 'run-1' }],
  ])
  assert.match(state.visualMessage.value, /重评已提交/)
  const panel = panelTemplate()
  assert.match(panel, /分层抽样/)
  assert.match(panel, /盲评预标/)
  assert.match(panel, /跑基线回放/)
  assert.match(panel, /按人工标签重评/)
  assert.match(panel, /未达标规则/)
})

test('submitting a verdict switches version in place and includes visual progress', async () => {
  const item = { kind: 'visual_hit_pending', rule_id: null, title: '命中待判：共 1 条', reason: '',
                 case_ids: ['v1'], labeled: 0, pending: 1, case_states: { v1: 'unknown' } }
  let progressCalls = 0
  const { state, watchers } = await setupPanel({
    getWorklist: async () => ({ items: [{ ...item, case_states: { v1: 'issue' }, labeled: 1 }],
                               total: 1, next_offset: null,
                               progress: { labeled: 1, cases: 1, pending: 0, pending_items: 0 },
                               visual: { run_id: 'run-v', progress: { labeled: 1, cases: 1, pending: 0 } } }),
    getProgress: async () => { progressCalls += 1; return { progress: null } },
    submitLabels: async () => ({ dataset_id: 'd2', case_ids: ['v1'] }),
    listDatasets: async () => ({ datasets: [{ dataset_id: 'd2', name: 'v2', case_count: 1 }] }),
    getVisualCase: async () => ({ rule_question: 'q', form_values: {}, images: [], image_missing_count: 0,
                                 label: { label: 'issue', source: 'human_feedback' } }),
    getVisualPrelabel: async () => ({ prelabel: { label: 'issue' }, agree: true }),
    getSealedImage: async () => ({ data_url: 'x' }),
  })
  state.selectedDatasetId.value = 'd1'
  state.worklist.value = [item]
  await state.openItem(item)
  await state.submit()
  assert.equal(state.selectedDatasetId.value, 'd2', '判定后切到新数据集版本')
  assert.equal(state.submitMessage.value, '已记录 1 条判定')
  assert.equal(state.caseEvidence.value.label.label, 'issue', '判定后重读证据并揭晓')
  assert.equal(state.prelabel.value.agree, true)
  const before = progressCalls
  // 数据集切换 watcher 被置位跳过一次：不再整页重载（清空当前条目）。
  const datasetWatcher = watchers.find(row => String(row.callback).includes('skipDatasetWatch'))
  datasetWatcher.callback('d2')
  assert.equal(progressCalls, before, '提交后的版本切换不得触发全量重载')
  assert.equal(state.caseEvidence.value.label.label, 'issue', '当前条目保持不动')
  const panel = panelTemplate()
  assert.match(panel, /skipDatasetWatch/)
  // 照片页内放大，不再跳转新页面。
  const evidence = await read('./OpsAuditEvidence.vue')
  assert.match(evidence, /@click="zoomed = photo"/)
  assert.doesNotMatch(evidence, /target="_blank"/)
  assert.match(evidence, /class="lightbox"/)
})

test('fully labeled items are archived out of the pending list until explicitly shown', async () => {
  const pendingItem = { kind: 'visual_hit_pending', case_ids: ['v1', 'v2'], labeled: 1, pending: 1,
                        case_states: { v1: 'issue', v2: 'unknown' }, done: false }
  const doneItem = { kind: 'visual_hit_pending', case_ids: ['v3', 'v4'], labeled: 2, pending: 0,
                     case_states: { v3: 'issue', v4: 'no_issue' }, done: true }
  const { state } = await setupPanel({})
  state.worklist.value = [pendingItem, doneItem]
  assert.deepEqual(state.displayItems.value.map(row => row.case_ids[0]), ['v1'],
                   '默认只显示待办，已判完的项归档')
  assert.equal(state.doneItems.value.length, 1)
  state.showArchived.value = true
  assert.deepEqual(state.displayItems.value.map(row => row.case_ids[0]), ['v1', 'v3'],
                   '勾选后待办在前、归档在后')
  assert.match(panelTemplate(), /已完成/)
  assert.match(panelTemplate(), /显示已归档/)
})

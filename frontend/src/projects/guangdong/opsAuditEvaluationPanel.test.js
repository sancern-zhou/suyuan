import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { computed, nextTick, ref } from 'vue'
import { renderToString } from '@vue/server-renderer'
import * as presentation from './opsAuditEvaluationPresentation.js'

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

const VISUAL_ITEM = { kind: 'visual_hit_pending', rule_id: null, title: '命中待判：共 1 条', reason: '',
                      case_ids: ['v1'], labeled: 0, pending: 1, case_states: { v1: 'unknown' } }
const keyEvent = (key, target = { tagName: 'BODY' }) => ({ key, target, preventDefault() {} })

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
    OpsAuditStepper: {},
    OpsAuditGateCards: {},
    ...overrides,
  }
  const bindings = {
    computed, ref, nextTick,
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
    ...presentation,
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
  // 筛选条上的数字按同一口径现算，不受当前筛选影响。
  assert.equal(state.sharedCount('fixed'), 1)
  assert.equal(state.sharedCount('changed'), 2)
  assert.equal(state.sharedCount('all'), 3)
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
  const panel = panelTemplate()
  assert.match(panel, /v-if="!sharedComparable"/)
  assert.match(panel, /reasonCodesText\(incomparableReasons\)/)
  // 不可比时筛选条整块不渲染：不能把"零修复"读成正式结论。
  const comparable = panel.indexOf('<div class="chip-row" v-else>')
  const blocked = panel.indexOf('v-if="!sharedComparable"')
  assert.ok(comparable > blocked, '筛选条必须在阻断提示之后以 v-else 出现')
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
  assert.equal(state.verdict.value.label, '', '未判定的案例不预选结论')
  assert.equal(state.verdictDirty.value, false)
  await state.submit()
  assert.deepEqual(calls, [], '没有明确选择时提交无效')
  state.verdict.value = { label: 'no_issue', note: '' }
  await state.submit()
  assert.deepEqual(calls, [{ case_ids: ['c1'], label: 'no_issue', note: '' }])
  const form = panelTemplate().match(/<form v-if="[^"]*" class="verdict-form"[\s\S]*?<\/form>/)[0]
  assert.match(form, /判定说明（选填）/)
  assert.doesNotMatch(form, /归因|业务规范依据|standard_ref|verdict\.cause/)
  // 同一时刻只有一个"下一步"按钮：有待提交改动给"判为…"，已有判定给"下一条"，不再并列两个"下一条"。
  assert.match(form, /v-if="verdictDirty" ref="submitBtn"[\s\S]*?v-else-if="humanLabel" ref="nextBtn"[\s\S]*?v-else type="button"/)
  assert.doesNotMatch(form, /verdictDirty \? '下一条'/)
  // 判定依据没读到（读取中或失败）时整个判定栏不渲染：没看过依据不能下结论。
  assert.match(form.slice(0, 90), /v-if="!caseError && !caseLoading"/)
})

test('no verdict can be submitted while the evidence is loading or failed to load', async () => {
  const calls = []
  const item = { ...VISUAL_ITEM, title: '命中待判：共 1 条' }
  const { state } = await setupPanel({
    getVisualCase: async () => { throw new Error('读取判定依据失败') },
    submitLabels: async (datasetId, body) => { calls.push(body); return { dataset_id: 'd2', case_ids: body.case_ids } },
  })
  state.selectedDatasetId.value = 'd1'
  state.worklist.value = [item]
  await state.openItem(item)
  assert.equal(state.caseError.value, '读取判定依据失败')
  state.verdict.value = { label: 'issue', note: '' }
  await state.submit()
  assert.deepEqual(calls, [], '证据读取失败时提交无效')
  state.caseError.value = ''
  state.caseLoading.value = true
  await state.submit()
  assert.deepEqual(calls, [], '证据还在读取时提交无效')
})

test('refresh re-reads in place and keeps the open item, tab and results', async () => {
  const item = { ...VISUAL_ITEM, title: '未命中抽样：共 2 条', case_ids: ['a', 'b'], case_states: { a: 'unknown', b: 'unknown' } }
  const loaded = []
  const { state } = await setupPanel({
    listDatasets: async () => ({ datasets: [{ dataset_id: 'd1', name: '工单集', case_count: 2 }] }),
    getProgress: async () => ({ progress: { items: 1, cases: 2, labeled: 0, pending: 2, pending_items: 1, by_kind: {} } }),
    getWorklist: async () => ({ items: [item], total: 1, next_offset: null,
                                progress: { items: 1, cases: 2, labeled: 0, pending: 2, pending_items: 1, by_kind: {} } }),
    getVisualCase: async (datasetId, caseId) => { loaded.push(caseId); return { rule_question: 'q', form_values: {},
                                 images: [], image_missing_count: 0, label: { label: 'unknown', source: 'unlabeled' } } },
  })
  state.selectedDatasetId.value = 'd1'
  state.worklist.value = [item]
  await state.openItem(item)
  await state.stepItem(1)
  state.activeTab.value = 'scoring'
  state.visualResult.value = { run_id: 'run-v' }
  await state.refresh()
  assert.equal(state.activeItemKey.value, state.itemKey(item), '刷新后仍是原来那条')
  assert.equal(state.activeIndex.value, 1)
  assert.deepEqual(loaded, ['a', 'b', 'b'], '当前案例（第 2 条）的证据被重读')
  assert.equal(state.caseError.value, '')
  assert.equal(state.activeTab.value, 'scoring', '刷新不跳回标注页')
  assert.equal(state.visualResult.value?.run_id, 'run-v', '刷新不关掉已打开的结果')

  // 刷新后这条已不在清单里（例如别处判定归档）：回到未选中状态，不留旧证据。
  const { state: gone } = await setupPanel({
    listDatasets: async () => ({ datasets: [{ dataset_id: 'd1', name: '工单集', case_count: 2 }] }),
    getWorklist: async () => ({ items: [], total: 0, next_offset: null, progress: { items: 0, cases: 0, labeled: 0, pending: 0, pending_items: 0, by_kind: {} } }),
    getVisualCase: async () => ({ rule_question: 'q', form_values: {}, images: [], image_missing_count: 0,
                                 label: { label: 'unknown', source: 'unlabeled' } }),
  })
  gone.selectedDatasetId.value = 'd1'
  gone.worklist.value = [item]
  await gone.openItem(item)
  assert.ok(gone.caseEvidence.value)
  await gone.refresh()
  assert.equal(gone.activeItemKey.value, '')
  assert.equal(gone.caseEvidence.value, null)
})

test('case head shows the kind badge once and clamps long titles', async () => {
  const panel = panelTemplate()
  assert.match(panel, /<h3 class="case-title" :title="activeItemData\.title">\{\{ itemTitle\(activeItemData\) \}\}<\/h3>/)
  assert.doesNotMatch(panel, /kind-dot/)
})

test('progress shows worklist items and case counts separately', async () => {
  // 一项可含多条案例：页签徽标给清单条目（组），标题给"条案例"，避免把 110 条案例误读成 110 项。
  const panel = panelTemplate()
  assert.match(panel, /已标注 \{\{ progress\.labeled \}\} \/ \{\{ progress\.cases \}\} 条案例/)
  assert.match(panel, /progress\.pending_items \}\} 组待办/)
  assert.match(panel, /tab-count[\s\S]{0,260}progress\.pending_items/)
  // 图片阶段的数据集由流程步骤条承载进度（同一个数），不再并排两个口径不同的进度。
  assert.match(panel, /<div v-if="!showPipeline" class="progress-main">/)
  assert.match(panel, /<OpsAuditStepper v-else class="pipeline" :steps="pipeline"/)
  assert.match(panel, /:steps="pipeline"/)
})

async function renderPanel(panel, props = {}) {
  const { descriptor } = parse(panel.source)
  const { code, errors } = compileTemplate({
    source: descriptor.template.content, id: 'gd-render-embedded',
    filename: 'OpsAuditEvaluationPanel.vue', compilerOptions: { mode: 'function' },
  })
  assert.deepEqual(errors, [])
  const render = new Function('Vue', code)(Vue)
  const warnings = []
  const app = Vue.createSSRApp({
    components: {
      OpsAuditEvidence: { render: () => null },
      OpsAuditStepper: { render: () => null },
      OpsAuditGateCards: { render: () => null },
    },
    setup: () => ({ ...panel.state, embedded: true, active: true, ...props }),
    render,
  })
  app.config.warnHandler = message => warnings.push(message)
  return { html: await renderToString(app), warnings }
}

// 证据组件单独渲染：脚本去掉 import 后注入依赖（与 setupPanel 同一办法），模板编译成渲染函数。
async function renderEvidence(evidence, { kind = '', reveal = true, prelabel = null } = {}) {
  const { descriptor } = parse(await read('./OpsAuditEvidence.vue'))
  const compiled = compileScript(descriptor, { id: 'gd-evidence-test' }).content
    .replace(/^import[\s\S]*?from ['"][^'"]+['"];?\s*$/gm, '')
    .replace('export default', 'return')
  const { code, errors } = compileTemplate({
    source: descriptor.template.content, id: 'gd-evidence-render',
    filename: 'OpsAuditEvidence.vue', compilerOptions: { mode: 'function' },
  })
  assert.deepEqual(errors, [])
  const bindings = { computed, ref, watch: Vue.watch, ImageLightbox: {}, ...presentation }
  const props = { evidence, kind, reveal, prelabel }
  const component = new Function(...Object.keys(bindings), compiled)(...Object.values(bindings))
  const state = component.setup(props, { expose: () => {}, emit: () => {} })
  const warnings = []
  // 与 renderPanel 一致：展开成普通对象再交给实例（带 __isScriptSetup 的原对象不进实例代理）；
  // 模板直接引用的 prop（reveal、prelabel）在页面上来自父组件，这里一并给出。
  const app = Vue.createSSRApp({
    components: { ImageLightbox: { render: () => null } },
    setup: () => ({ ...state, reveal, prelabel }), render: new Function('Vue', code)(Vue),
  })
  app.config.warnHandler = message => warnings.push(message)
  return { html: await renderToString(app), warnings }
}

test('rule worklist kinds show the question to judge above the evidence', async () => {
  // 对照样本的案例没有规则问题也没有照片：以前证据区只有工单号，看不出要核对什么。
  const fieldEvidence = {
    case: { scope: 'rf_field', table: 'RF_W_GASEOUSCHECK_CO', field: 'GYCHECKVALUE', rule_id: 'RF_RANGE_OUT_OF_SPEC' },
    order: { working_order_code: 'WO-5', station_name: '站点5' },
    field: { table: 'RF_W_GASEOUSCHECK_CO', form_name: 'CO周检', field_label: '测量信号', raw_value: '2500 mV',
             check_status: 'no_issue', expected_range: { min: 2500, max: 4800, unit: 'mV' },
             device_model: 'T400', brand: 'API' },
    rule_hits: [], final_items: [],
  }
  const { html, warnings } = await renderEvidence(fieldEvidence, { kind: 'negative_control' })
  assert.deepEqual(warnings, [])
  assert.match(html, /要判断的问题/)
  assert.match(html, /自动审核没有报这项实测值：它在配置量程内，判为正常。核对实测值、量程与表单填写说明：确实没有问题吗？/)
  assert.match(html, /量程比对/)
  assert.match(html, /规则判为正常/)
  assert.match(html, /2500–4800 mV/)
  // 规则类清单没有照片：不渲染照片卡片，也就没有"该案例没有可用的照片"的空状态。
  assert.doesNotMatch(html, /现场照片/)
  // 只有上限的量程（真实数据：采样管温度 <=50 ℃）要连运算符一起写，不能只剩"50 ℃"。
  const upperBound = await renderEvidence({
    ...fieldEvidence, field: { ...fieldEvidence.field, field_label: '采样管温度', raw_value: '38.0',
                               expected_range: { max: 50, operator: '<=', unit: '℃' } },
  }, { kind: 'negative_control' })
  assert.deepEqual(upperBound.warnings, [])
  assert.match(upperBound.html, /(?:&lt;|<)= 50 ℃/)
  assert.doesNotMatch(upperBound.html, /None|null|undefined/)
  // 图片案例的问题随证据下发，类别不给问题，具体规则的问题不被盖掉。
  const visual = await renderEvidence({ images: [], rule_question: '水印时间是否落在维护时段内？' },
    { kind: 'visual_hit_pending' })
  assert.match(visual.html, /水印时间是否落在维护时段内？/)
})

test('a multipoint case without a curve image explains what the photos are and how to get them', async () => {
  // 多点校准没有曲线截图：规则没读图、转人工。以前页面零张照片、问题却问"曲线是否一致"，
  // 还把"表名:(无曲线图片)"这个内部标识直接给用户看。
  const attachment = { identity: 'RF_Q_GASEOUSMULTIPOINT_CO:(无曲线图片)', filename: null, label: '未上传曲线截图',
                       notice: '下面是这张表单下实际上传的照片，不是曲线图；自动审核没有读取它们。' }
  const rule_question = '这张工单的CO多点校准没有上传曲线截图，自动审核无法核对曲线，转人工。'
  // 照片尚未封存：说清有几张、为什么看不到、去哪里补；标题不能写成"没有照片"——工单其实传了图。
  const pending = await renderEvidence({ images: [], image_missing_count: 13, attachment, rule_question,
                                         form_values: {} }, { kind: 'visual_manual_review' })
  assert.deepEqual(pending.warnings, [])
  assert.match(pending.html, /要判断的问题/)
  assert.match(pending.html, /没有上传曲线截图，自动审核无法核对曲线，转人工。/)
  assert.match(pending.html, /未上传曲线截图/)
  assert.doesNotMatch(pending.html, /无曲线图片/)
  assert.match(pending.html, /照片尚未封存/)
  assert.doesNotMatch(pending.html, /该案例没有可用的照片/)
  assert.match(pending.html, /13 张照片尚未封存，无法显示：在「评分结果」页的图片识别评测里点「封存照片」/)
  assert.match(pending.html, /这张表单下上传的照片尚未封存。/)
  assert.doesNotMatch(pending.html, /附件记录：/)
  // 封存后：照片卡片带一句说明，写明这些照片是什么。
  const sealed = await renderEvidence({ images: [{ sha256: 'b'.repeat(64), filename: 'CO-40%分析仪测值.jpg' }],
                                        image_missing_count: 0, attachment, rule_question, form_values: {} },
  { kind: 'visual_manual_review' })
  assert.deepEqual(sealed.warnings, [])
  assert.match(sealed.html, /不是曲线图；自动审核没有读取它们。/)
  assert.match(sealed.html, /CO-40%分析仪测值\.jpg/)
  assert.doesNotMatch(sealed.html, /尚未封存/)
})

test('embedded mode hides duplicate page header and keeps dataset toolbar', async () => {
  const panel = await setupPanel({}, { embedded: true, active: true })
  panel.state.datasets.value = [{ dataset_id: 'd1', name: '工单集', case_count: 2, created_at: '2026-12-15' }]
  panel.state.selectedDatasetId.value = 'd1'
  const { html, warnings } = await renderPanel(panel)
  assert.deepEqual(warnings, [])
  assert.match(html, /embedded-toolbar/)
  assert.match(html, /工单集/)
  assert.doesNotMatch(html, /<h2[^>]*>评测标注<\/h2>/)
})

test('populated labeling tab renders the active queue item without render-time warnings', async () => {
  // 回归：模板曾引用未定义的 activeItem（应为 activeItemKey），选中高亮从未生效且每次渲染告警。
  const hit = { ...VISUAL_ITEM, title: '命中待判：共 1 条' }
  const miss = { ...VISUAL_ITEM, kind: 'visual_miss_sample', title: '未命中抽样：共 2 条',
                 case_ids: ['m1', 'm2'], case_states: { m1: 'issue', m2: 'unknown' }, labeled: 1, pending: 1 }
  const progress = { items: 2, cases: 3, labeled: 1, pending: 2, pending_items: 2,
                     by_kind: { visual_hit_pending: { items: 1, cases: 1, labeled: 0 },
                                visual_miss_sample: { items: 1, cases: 2, labeled: 1 } } }
  const panel = await setupPanel({
    getWorklist: async () => ({ items: [hit, miss], total: 2, next_offset: null, progress,
                                visual: { run_id: 'run-v', progress } }),
    // 与真实数据一致：预标与回放都已完成，流程走到人工抽检。
    listRuns: async () => ({ runs: [{ job_id: 'j-prelabel', mode: 'visual_prelabel', status: 'completed', updated_at: 1 },
                                     { job_id: 'j-run', mode: 'visual_run', status: 'completed', run_id: 'run-v', updated_at: 2 }] }),
    getVisualCase: async () => ({ rule_question: '水印时间是否在维护时段内？', form_values: { a: 1 },
                                 images: [], image_missing_count: 0, label: { label: 'unknown' } }),
  }, { embedded: true, active: true })
  panel.state.datasets.value = [{ dataset_id: 'd1', name: '工单集', case_count: 3, visual_case_count: 3, sampled: true }]
  panel.state.selectedDatasetId.value = 'd1'
  await panel.state.loadDataset()
  await panel.state.openItem(hit)
  const { html, warnings } = await renderPanel(panel)
  assert.deepEqual(warnings, [])
  assert.match(html, /queue-item active/)
  assert.match(html, /aria-current="true"/)
  // 类别由徽标给出一次；进度进流程步骤条的"人工抽检"，与页签、类型筛选同一个数。
  assert.match(html, /kind-badge tone-danger/)
  assert.match(html, />共 1 条<\/h3>/, '标题去掉类别名前缀')
  assert.equal(panel.state.pipeline.value[4].fact, '已判 1 / 3 条')
  assert.equal(panel.state.pipeline.value[4].state, 'active')
  assert.match(html, /盲评中/)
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
  const item = { ...VISUAL_ITEM, title: '命中待判：共 1 条' }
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
  assert.equal(state.evidenceRevealed.value, false)
  assert.equal(state.caseEvidence.value.rule_question.includes('水印打卡时间'), true)
  assert.deepEqual(state.caseEvidence.value.form_values, {
    maintenance_windows: ['2026-12-01 09:00:00 ~ 2026-12-01 12:00:00']
  })
  assert.equal(state.caseEvidence.value.image_urls['a'.repeat(64)], `data:image/jpeg;base64,${'a'.repeat(64)}`)
  assert.deepEqual(photos, ['a'.repeat(64)], '照片只按封存哈希取')
  assert.equal(state.prelabel.value, null, '判定前不取预标')
  assert.equal(state.outcome.value, null, '判定前不给出审核对错的结论')

  verdictWritten = true
  await state.loadCase()
  assert.equal(state.evidenceRevealed.value, true)
  assert.equal(state.prelabel.value.agree, true)
  assert.deepEqual(state.outcome.value, { text: '审核报对了', tone: 'success' })
  assert.equal(state.prelabelText.value, '与预标一致')
  assert.equal(state.verdict.value.label, 'issue', '已有判定的案例预选当前结论')
  assert.equal(state.verdictDirty.value, false, '未改动时没有待提交的判定')
  const evidence = await read('./OpsAuditEvidence.vue')
  assert.match(evidence, /<template v-if="reveal">/)
  assert.match(evidence, /rule_question/)
  assert.match(evidence, /现场照片/)
  assert.match(evidence, /表单填写值/)
  // 字段与表单显示中文名（接口按字典给出）；原始列名单独一行小字，没有登记的只显示原名。
  assert.match(evidence, /formValueRows\(props\.evidence\.form_values, fieldLabels\.value,/)
  assert.match(evidence, /<span class="value-name">\{\{ row\.label \|\| row\.name \}\}<\/span>/)
  assert.match(evidence, /<small v-if="rowCode\(row\)" class="value-code mono">\{\{ rowCode\(row\) \}\}<\/small>/)
  assert.match(evidence, /\{\{ fieldLabels\[note\.field\] \|\| note\.label \}\}/)
  // 规则要比对的字段单列成组、始终显示；折叠与筛选只作用于其余字段。
  assert.match(evidence, /<span class="block-title">规则要比对的字段<\/span>/)
  assert.match(evidence, /\(props\.evidence\.form_focus \|\| \[\]\)\.map\(entry => entry\.key\)\)/)
  assert.match(evidence, /v-if="otherRows\.length > FORM_LIMIT"/)
  assert.match(evidence, /return keyword \|\| formExpanded\.value \? rows : rows\.slice\(0, FORM_LIMIT\)/)
})

test('keyboard shortcuts choose a verdict and step cases, but never while typing', async () => {
  const first = { ...VISUAL_ITEM, title: '未命中抽样：共 2 条', case_ids: ['a', 'b'],
                  case_states: { a: 'unknown', b: 'unknown' } }
  const { state } = await setupPanel({
    getWorklist: async () => ({ items: [first], total: 1, next_offset: null, progress: null }),
    getVisualCase: async () => ({ rule_question: 'q', form_values: {}, images: [], image_missing_count: 0,
                                 label: { label: 'unknown', source: 'unlabeled' } }),
  })
  state.selectedDatasetId.value = 'd1'
  state.worklist.value = [first]
  await state.openItem(first)
  state.onKeydown(keyEvent('2'))
  assert.equal(state.verdict.value.label, 'no_issue', '数字键选择判定')
  state.onKeydown(keyEvent('3', { tagName: 'TEXTAREA' }))
  assert.equal(state.verdict.value.label, 'no_issue', '输入框内的按键不改动判定')
  state.onKeydown(keyEvent('1'))
  assert.equal(state.verdict.value.label, 'issue')
  assert.equal(state.activeIndex.value, 0)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(state.verdictDirty.value, true, '选择后出现待提交的判定')
  state.onKeydown(keyEvent('ArrowRight'))
  assert.equal(state.activeIndex.value, 1, '右方向键进入下一条')
  state.onKeydown(keyEvent('ArrowRight', { tagName: 'INPUT' }))
  assert.equal(state.activeIndex.value, 1, '输入框内的方向键不翻页')
  state.onKeydown(keyEvent('ArrowLeft'))
  assert.equal(state.activeIndex.value, 0)
})

test('goNext moves on to the next pending item after the last case', async () => {
  const done = { ...VISUAL_ITEM, title: '命中待判：共 1 条', case_ids: ['d'], labeled: 1, pending: 0, done: true,
                 case_states: { d: 'issue' } }
  const first = { ...VISUAL_ITEM, kind: 'visual_miss_sample', title: '未命中抽样：共 1 条', case_ids: ['m'], done: false }
  const second = { ...VISUAL_ITEM, kind: 'visual_manual_review', title: '转人工抽样：共 1 条', case_ids: ['r'], done: false }
  const { state } = await setupPanel({
    getWorklist: async () => ({ items: [done, first, second], total: 3, next_offset: null, progress: null }),
    getVisualCase: async () => ({ rule_question: 'q', form_values: {}, images: [], image_missing_count: 0,
                                 label: { label: 'unknown', source: 'unlabeled' } }),
  })
  state.worklist.value = [done, first, second]
  await state.openItem(first)
  assert.equal(state.canGoNext.value, true)
  assert.equal(state.nextLabel.value, '下一待办项', '已是本项最后一条时提示进入下一待办项')
  await state.goNext()
  assert.equal(state.activeCaseId.value, 'r')
  assert.equal(state.nextLabel.value, '下一待办项', '绕回到仍未完成的待办项')
  state.showArchived.value = true
  state.worklist.value = [done, { ...first, done: true }, { ...second, done: true }]
  assert.equal(state.canGoNext.value, false, '没有未完成项时不能继续')
  assert.equal(state.nextLabel.value, '全部已判定')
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
  // 规则数按达标口径给：达标数为主数字，抽检不足与指标未达标分开列。
  assert.match(panel, /达标规则/)
  assert.match(panel, /待补抽检 \{\{ gateTotals\.pendingChecks \}\} · 未达标 \{\{ gateTotals\.failed \}\}/)
})

test('submitting a verdict switches version in place and includes visual progress', async () => {
  const item = { ...VISUAL_ITEM, title: '命中待判：共 1 条' }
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
  state.verdict.value = { label: 'issue', note: '水印不在维护时段' }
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
  // 照片页内放大：复用共享灯箱（缩放、拖动、切图），不再跳转新页面。
  const evidence = await read('./OpsAuditEvidence.vue')
  assert.match(evidence, /<ImageLightbox/)
  assert.doesNotMatch(evidence, /target="_blank"/)
  assert.doesNotMatch(panel, /\bactiveItem\b/)
})

test('pipeline steps follow recorded facts only', async () => {
  const dataset = { dataset_id: 'd1', visual_case_count: 188, sampled: true }
  assert.deepEqual(
    presentation.pipelineSteps({ dataset, runs: [], progress: null, gates: null }).map(step => step.state),
    ['done', 'active', 'todo', 'todo', 'todo', 'todo'])
  const runs = [
    { mode: 'visual_seal', status: 'completed', progress: 100 },
    { mode: 'visual_prelabel', status: 'completed', progress: 100 },
    { mode: 'visual_run', status: 'completed', run_id: 'run-a'.repeat(4) },
    { mode: 'visual_run', status: 'running', progress: 40, rescored_from: 'run-a'.repeat(4) },
  ]
  const steps = presentation.pipelineSteps({
    dataset, runs, progress: { cases: 36, labeled: 2, pending: 34 }, gates: null,
  })
  assert.deepEqual(steps.map(step => step.state), ['done', 'done', 'done', 'done', 'active', 'todo'])
  assert.equal(steps[4].fact, '已判 2 / 36 条')
  assert.equal(steps[5].fact, '重评进行中 40%', '重评作业在跑时如实显示进度，但不记为完成')
  const panel = await setupPanel({
    listRuns: async () => ({ runs }),
    getWorklist: async () => ({ items: [], total: 0, next_offset: null,
                                progress: { items: 0, cases: 36, labeled: 2, pending: 34, pending_items: 2, by_kind: {} },
                                visual: { run_id: 'run-a'.repeat(4), progress: { cases: 36, labeled: 2, pending: 34 } } }),
  })
  panel.state.datasets.value = [dataset]
  panel.state.selectedDatasetId.value = 'd1'
  await panel.state.loadDataset()
  assert.equal(panel.state.showPipeline.value, true)
  assert.equal(panel.state.pipeline.value[4].state, 'active')
  assert.equal(panel.state.pipeline.value[4].fact, '已判 2 / 36 条', '步骤条取整个待标注队列的进度')
  // 点步骤条跳转：先等页签内容渲染再定位，否则滚动落在旧页签上。
  assert.match(panelTemplate(), /await switchTab\(step\.tab\)[\s\S]{0,420}await nextTick\(\)[\s\S]{0,120}scrollIntoView/)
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
  const panel = panelTemplate()
  assert.match(panel, /已完成/)
  assert.match(panel, /显示已归档/)
  assert.match(panel, /待办已清空/)
})

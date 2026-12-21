import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { computed, nextTick, ref } from 'vue'
import { renderToString } from '@vue/server-renderer'
import * as ServerRenderer from '@vue/server-renderer'
import * as presentation from './jiangsuReviewEvaluationPresentation.js'

const here = dirname(fileURLToPath(import.meta.url))
const read = relative => readFile(resolve(here, relative), 'utf8')

for (const file of ['JiangsuReviewEvaluationPanel.vue', 'JiangsuReviewEvidence.vue', 'JiangsuReviewStepper.vue']) {
  test(`${file} SFC 可编译，且模板与脚本语言级别合法`, async () => {
    const source = await read(`./${file}`)
    const { descriptor, errors } = parse(source)
    assert.deepEqual(errors, [])
    const script = compileScript(descriptor, { id: 'panel-test' })
    const template = compileTemplate({
      id: 'panel-test', filename: file, source: descriptor.template.content,
      compilerOptions: { bindingMetadata: script.bindings },
    })
    assert.deepEqual(template.errors, [])
    // 江苏真实用户浏览器是 Chromium 99：不认 CSS :has()，面板样式不能依赖它。
    for (const block of descriptor.styles) assert.doesNotMatch(block.content, /:has\(/)
  })
}

test('面板登记进评测中心并按项目特性门控', async () => {
  const manifest = await read('./management.js')
  assert.match(manifest, /evaluationCenter:\s*\{\s*label:\s*'研判评测'\s*\}/)
  assert.match(manifest, /requiredFeature:\s*'jiangsu_review_evaluation'/)
  assert.match(manifest, /adminOnly:\s*true/)
})

// ---- 展示口径 ----

const caseRow = (index, extra = {}) => ({
  id: `c${index}`, subject_id: `WO-${index}`, version: 1, expected: null, error: null, ...extra,
})

test('案例状态与队列：已标注默认收起，没有待标注时看全部', () => {
  const cases = [caseRow(0), caseRow(1, { expected: 'approve', reviewer: 'u' }), caseRow(2, { error: '快照缺失' })]
  assert.deepEqual(presentation.caseCounts(cases), { all: 3, pending: 1, done: 1, ineligible: 1 })
  assert.equal(presentation.caseState(cases[0]).id, 'pending')
  assert.equal(presentation.caseState(cases[1]).id, 'done')
  assert.equal(presentation.caseState(cases[2]).id, 'ineligible')
  assert.equal(presentation.defaultQueueFilter(cases), 'pending')
  assert.equal(presentation.filterCases(cases, 'done').length, 1)
  assert.equal(presentation.defaultQueueFilter([cases[1], cases[2]]), 'all')
})

test('提交后进入下一条待标注：从当前案例往后找，到末尾再从头', () => {
  const rows = [caseRow(0, { expected: 'reject', reviewer: 'u' }), caseRow(1), caseRow(2, { error: 'x' }), caseRow(3)]
  assert.equal(presentation.nextPendingCase(rows, 'c3').id, 'c1')
  assert.equal(presentation.nextPendingCase(rows, 'c1').id, 'c3')
  assert.equal(presentation.nextPendingCase([rows[0]], 'c0'), null)
  assert.equal(presentation.nextPendingCase([], 'c0'), null)
})

test('对照结论与指标：色调表示 AI 判得对不对，零分母给空态', () => {
  assert.deepEqual(presentation.outcomeOf('order', { status: 'scored', correct: true, risk: false }), { text: '结论一致', tone: 'success' })
  assert.deepEqual(presentation.outcomeOf('order', { status: 'scored', correct: false, risk: true }), { text: '错误放行', tone: 'danger' })
  assert.deepEqual(presentation.outcomeOf('event', { status: 'scored', correct: false, risk: false }), { text: '结论不一致', tone: 'warning' })
  assert.equal(presentation.outcomeOf('event', { status: 'unsupported' }).tone, 'muted')
  const rows = [
    { id: 'a', status: 'scored', correct: true, risk: false },
    { id: 'b', status: 'scored', correct: false, risk: true },
    { id: 'c', status: 'scored', correct: false, risk: false },
    { id: 'd', status: 'unsupported', correct: null, risk: false },
  ]
  assert.deepEqual(presentation.filterRows(rows, 'risk').map(row => row.id), ['b'])
  assert.deepEqual(presentation.filterRows(rows, 'disagree').map(row => row.id), ['b', 'c'])
  assert.deepEqual(presentation.filterRows(rows, 'ineligible').map(row => row.id), ['d'])
  assert.equal(presentation.metricText({ numerator: 3, denominator: 5 }), '3/5（60.0%）')
  assert.equal(presentation.metricText({ numerator: 0, denominator: 0 }), '暂无可评样本')
})

test('流程步骤只按事实推状态：选批次 → 标注进度 → 评分', () => {
  const none = presentation.flowSteps({})
  assert.deepEqual(none.map(step => step.state), ['active', 'todo', 'todo'])
  assert.equal(none[0].fact, '未冻结批次')
  const half = presentation.flowSteps({ dataset: { total: 4, ineligible: 1, labeled: 2, scored: false } })
  assert.deepEqual(half.map(step => step.state), ['done', 'active', 'todo'])
  assert.equal(half[1].fact, '已标 2 / 3 例')
  assert.equal(half[2].fact, '待盲标完成')
  const ready = presentation.flowSteps({ dataset: { total: 4, ineligible: 1, labeled: 3, scored: false } })
  assert.deepEqual(ready.map(step => step.state), ['done', 'done', 'active'])
  assert.equal(ready[2].fact, '可以提交评分')
  const running = presentation.flowSteps({ dataset: { total: 1, ineligible: 0, labeled: 1, scored: false }, job: { status: 'running', progress: 40 } })
  assert.equal(running[2].fact, '评分中 40%')
  const scored = presentation.flowSteps({ dataset: { total: 3, ineligible: 0, labeled: 3, scored: true }, result: { accuracy: { numerator: 2, denominator: 3 } } })
  assert.deepEqual(scored.map(step => step.state), ['done', 'done', 'done'])
  assert.equal(scored[2].fact, '一致 2 / 3 例')
  for (const [index, step] of scored.entries()) assert.equal(step.tab, ['sources', 'labeling', 'results'][index])
})

test('格式化：时刻省去年份，系统枚举写中文，未知值保留原样', () => {
  assert.equal(presentation.formatTime('2026-12-17T03:02:38.170000'), '12-17 03:02:38')
  assert.equal(presentation.formatTime('2026-12-17 03:00:00'), '12-17 03:00')
  assert.equal(presentation.formatTime('合格'), '合格')
  assert.equal(presentation.formatTime(null), '—')
  assert.equal(presentation.valueText('acs.acs.eventType.successCard', 'event'), '刷卡开门')
  assert.equal(presentation.valueText('acs.acs.eventType.other', 'event'), 'acs.acs.eventType.other')
  assert.equal(presentation.valueText('target_above_same_city_max', 'classification'), '高于同城最大值')
  assert.equal(presentation.valueText('fault_work_order_env_sop02', 'review_type'), '数据与环境（SOP-02）')
  assert.equal(presentation.valueText(false, 'is_makeup'), '否')
  assert.equal(presentation.valueText(0.716), '0.716')
  assert.equal(presentation.toneOf('result', '合格'), 'success')
  assert.equal(presentation.toneOf('result', '不合格，相对误差超控制限'), 'danger')
  assert.equal(presentation.toneOf('result', '任务终止：用户终止'), 'muted')
  assert.equal(presentation.toneOf('grade', '严重告警'), 'danger')
  assert.equal(presentation.toneOf('m', 'L'), 'warning')
})

test('工单证据渲染成中文卡片：概况在前、来源状态在后，长表折叠、小时数据不折叠', () => {
  const evidence = {
    overview: { station_name: '示例站', order_type: '故障单', is_makeup: false, fault_device: { type: 'PM2.5分析仪', brand: 'TH', model: '2000PM' },
      process: [{ step: '故障处理', start: '2026-12-17T09:08:41', end: '2026-12-17T09:16:27', submitted: true, passed: true }] },
    time_windows: { start: '2026-12-15 00:00:00', end: '2026-12-16 23:59:59', fault_start: { time: '2026-12-16 14:39:40', field: 'createTime' } },
    quality_control: { records: [{ pollutant: 'O3', type: '跨度检查', result: '不合格，相对误差超警告限', start: '2026-12-17 01:45:01' }] },
    monitoring: { station_hour_raw: { record_count: 72, data: Array.from({ length: 72 }, (_, i) => ({ timePoint: `2026-12-15T${String(i % 24).padStart(2, '0')}:00:00`, pM2_5: '20', pM10: '41', o3: '12', nO2: '21', sO2: '5', co: '0.6', aqi: '46', temperature: -2.1, humidity: '55', pressure: '1021', windSpeed: '1.2' })) },
      station_5minute_raw: { record_count: 864, data: Array.from({ length: 500 }, () => ({ timePoint: '2026-12-15T00:05:00', pM2_5: '20' })) } },
    station_alarm_logs: { records: [{ time: '2026-12-16 13:05:35', grade: '严重告警', status: '1', description: 'PM2.5污染物浓度值突变' }],
      statistics: [{ name: '严重告警', count: 1 }] },
    door: { records: [{ time: '2026-12-16T12:27:46', event: 'acs.acs.eventType.successCard', direction: 1, door: '站房门' }] },
    city_weather: { start: '2026-12-15 00:00:00', end: '2026-12-15 23:59:59', record_count: 24,
      data: [{ timePoint: '2026-12-15T00:00:00', temperature: -3.2, windDirection: 344.1 }] },
    source_status: { quality_control: 'success', city_weather: 'skipped' },
    legacy_group: { anything: 1 },
  }
  const cards = presentation.evidenceCards(evidence, 'order')
  assert.deepEqual(cards.map(card => card.id), ['overview', 'process', 'time_windows', 'qc.records', 'monitoring.station_hour_raw',
    'monitoring.station_5minute_raw', 'alarm.records', 'door', 'city_weather', 'source_status', 'legacy_group'])
  const overview = cards[0]
  assert.equal(overview.facts.find(fact => fact.key === 'station_name').value, '示例站')
  assert.equal(overview.facts.find(fact => fact.key === 'is_makeup').value, '否')
  assert.equal(overview.facts.find(fact => fact.key === 'fault_device').value, 'PM2.5分析仪 · TH · 2000PM')
  assert.equal(cards[1].columns[0].label, '环节')
  assert.equal(cards[2].facts.find(fact => fact.key === 'fault_start').value, '12-16 14:39:40（取自 createTime）')
  assert.equal(cards[3].facts, undefined)
  assert.deepEqual(cards[3].columns.map(column => column.label).slice(0, 4), ['污染物', '类型', '结果', '开始'])
  assert.equal(cards[3].collapsed, false)
  assert.equal(cards[3].compact, false, '窄表用常规样式')
  assert.equal(cards[4].collapsed, false, '小时数据是判断数据影响的主证据，不折叠')
  assert.equal(cards[4].columns.length, 12)
  assert.equal(cards[4].compact, true, '列数多的序列表用紧凑样式')
  assert.equal(cards[5].collapsed, true)
  assert.equal(cards[5].limit, 12)
  assert.equal(cards[5].compact, false)
  assert.equal(cards[6].note, '告警统计：严重告警 1')
  assert.equal(cards[7].columns.find(column => column.key === 'event').label, '事件')
  assert.equal(cards[8].kind, 'table', '工单包的城市气象与事件包的气象同形，渲染成表格')
  assert.equal(cards[8].hint, '12-15 00:00 ~ 12-15 23:59:59 · 共 24 条')
  assert.deepEqual(cards[9].items, [{ name: 'quality_control', label: '质控记录', status: 'success', tone: 'success' },
    { name: 'city_weather', label: '城市气象', status: 'skipped', tone: 'muted' }])
  assert.equal(cards[10].kind, 'json')
  assert.deepEqual(presentation.evidenceCards(null, 'order'), [])
})

test('事件证据：事件类型可能是上一轮模型结论，不进概况；数采告警与仪器参数写中文', () => {
  const evidence = {
    overview: { station_name: '示例站', station_code: '3100A', clue_tag: '偏差报警' },
    time_windows: { day: { start: '2026-12-18 00:00:00', end: '2026-12-18 23:59:59' }, event: { start: '2026-12-18 16:00:00', end: '2026-12-18 18:00:00' } },
    acquisition_alarm: { records: [{ start: '2026-12-18T16:11:41', type: '警报', level: '严重的', source: '监测数据', description: '其他监测设备离线' }] },
    instrument_status: { hour: { series: [{ p: 'NO2', n: 1, first_t: '2026-12-18T16:00:00', last_t: '2026-12-18T16:00:00', param: '转换炉温度', unit: '℃', abnormal: [{ t: '2026-12-18T16:00:00', v: '99.9', m: 'H' }] }] } },
    comparison: { records: [{ station: '对照站', timePoint: '2026-12-18T16:00:00', o3: '30' }] },
    source_status: { environment: 'skipped' },
  }
  const cards = presentation.evidenceCards(evidence, 'event')
  assert.deepEqual(cards.map(card => card.id), ['overview', 'time_windows', 'acquisition_alarm', 'instrument.summary', 'instrument.hour', 'comparison', 'source_status'])
  assert.deepEqual(cards[0].facts.map(fact => fact.label), ['站点', '站点编码', '触发线索'])
  assert.equal(cards[1].facts[0].value, '12-18 16:00 ~ 12-18 18:00')
  assert.deepEqual(cards[3].facts, [{ key: 'hour.转换炉温度', label: '小时值 · 转换炉温度（℃）', value: '1 个异常点，12-18 16:00 ~ 12-18 16:00', tone: 'warning' }])
  assert.equal(cards[4].columns[0].label, '参数')
  assert.equal(cards[5].columns[0].label, '站点')
})

test('证据组件按卡片渲染，评分后才出现判定对照', async () => {
  // 服务端渲染走真实 import：把编译产物里的 import 逐个解析到真实模块再求值。
  const { descriptor } = parse(await read('./JiangsuReviewEvidence.vue'))
  const modules = { vue: Vue, 'vue/server-renderer': ServerRenderer, './jiangsuReviewEvaluationPresentation.js': presentation }
  const names = [], values = []
  const compiled = compileScript(descriptor, { id: 'ev-test', inlineTemplate: true, templateOptions: { ssr: true } }).content
    .replace(/^import\s+([^;]+?)\s+from\s+['"]([^'"]+)['"];?\s*$/gm, (match, clause, source) => {
      const module = modules[source]
      for (const part of clause.replace(/^\{|\}$/g, '').split(',')) {
        const pieces = part.trim().split(/\s+as\s+/).map(piece => piece.trim()).filter(Boolean)
        if (!pieces.length) continue
        names.push(pieces[1] || pieces[0])
        values.push(pieces[0] === '*' ? module : module[pieces[0]])
      }
      return ''
    })
  const component = new Function(...names, compiled.replace('export default', 'return'))(...values)
  const evidence = { overview: { station_name: '示例站' }, door: { records: [{ time: '2026-12-16T12:27:46', event: 'acs.acs.eventType.successCard', direction: 1, door: '站房门' }] },
    monitoring: { station_hour: { data: [{ timePoint: '2026-12-18T16:00:00', pM2_5: '20', pM10: '41', o3: '12', nO2: '21', sO2: '5', co: '0.6', temperature: -2.1, humidity: '55', pressure: '1021', windSpeed: '1.2' }] } },
    source_status: { door: 'success' } }
  const html = await renderToString(Vue.createSSRApp(component, { evidence, scene: 'order' }))
  assert.match(html, /工单概况/)
  assert.match(html, /示例站/)
  assert.match(html, /门禁记录/)
  assert.match(html, /刷卡开门/)
  assert.match(html, /来源状态/)
  assert.match(html, /<table class="(?:compact table|table compact)"/, '11 列的小时表带紧凑样式')
  assert.match(html, /<table class="table"/, '4 列的门禁表不带紧凑样式')
  assert.doesNotMatch(html, /判定对照/)
  const revealed = await renderToString(Vue.createSSRApp(component, { evidence, scene: 'order', reveal: { expected: 'reject', note: '门禁无进站记录', prediction: 'approve', outcome: { text: '错误放行', tone: 'danger' }, hint: '专家判不通过、AI 建议通过的案例' } }))
  assert.match(revealed, /判定对照/)
  assert.match(revealed, /错误放行/)
  assert.match(revealed, /不通过/)
  assert.match(revealed, /门禁无进站记录/)
})

// ---- 面板逻辑（编译脚本、注入模拟接口） ----

const detailOf = (id, cases, extra = {}) => ({
  dataset_id: id, name: '工单批次', scene: 'order', created_at: '2026-12-19T00:00:00', cases,
  total: cases.length, labeled: cases.filter(item => item.reviewer).length,
  ineligible: cases.filter(item => item.error).length, scored: false, ...extra,
})
const CASES = () => [
  { id: 'c0', review_id: 'r0', subject_id: 'WO-0', version: 1, station: '示例站', sop_id: 'SOP-02', expected: null, note: '', error: null, evidence_id: 'e0' },
  { id: 'c1', review_id: 'r1', subject_id: 'WO-1', version: 2, station: '示例站二', sop_id: 'SOP-02', expected: null, note: '', error: null, evidence_id: 'e1' },
  { id: 'c2', review_id: 'r2', subject_id: 'WO-2', version: 1, station: '', sop_id: null, expected: null, note: '', error: '快照缺失', evidence_id: null },
]
const SOURCES = Array.from({ length: 3 }, (_, index) => ({ review_id: `r${index}`, subject_id: `WO-${index}`, version: index + 1, updated_at: '2026-12-18T01:00:00' }))
const flush = () => new Promise(resolve => setTimeout(resolve, 0))

async function setupPanel(overrides = {}, props = { embedded: true, active: true }) {
  const source = await read('./JiangsuReviewEvaluationPanel.vue')
  const { descriptor } = parse(source)
  const compiled = compileScript(descriptor, { id: 'js-eval-test' }).content
    .replace(/^import[\s\S]*?from ['"][^'"]+['"];?\s*$/gm, '')
    .replace('export default', 'return')
  let mounted, unmounted
  const watchers = []
  const timers = new Map()
  let timerSeq = 0
  const calls = []
  const labels = new Map()
  const state = { jobs: [], scored: new Set(), details: new Map() }
  const api = {
    listSources: async (scene, offset = 0, limit = 50) => ({ items: SOURCES.slice(offset, offset + limit) }),
    listDatasets: async () => ({ items: [{ dataset_id: 'd1', name: '工单批次', total: 3, labeled: 0, ineligible: 1, scored: false }] }),
    freezeDataset: async (body) => { calls.push(['freeze', body]); return detailOf('d1', CASES()) },
    getDataset: async id => state.details.get(id) || detailOf(id, CASES()),
    getResult: async id => (state.scored.has(id)
      ? { run_id: 'run-1', rows: CASES().map(item => ({ ...item, status: item.error ? 'unsupported' : 'scored', prediction: item.error ? null : 'approve', correct: true, risk: false })), accuracy: { numerator: 2, denominator: 2 }, risk: { numerator: 0, denominator: 0 } }
      : { run_id: null }),
    getEvidence: async (id, caseId) => { calls.push(['evidence', id, caseId]); return { evidence: { overview: { station_name: '示例站' } } } },
    submitLabel: async (id, body) => {
      calls.push(['label', id, body])
      // 每次标注生成的新版本带着此前全部标注（线上由上一版派生）。
      labels.set(body.case_id, body)
      const detail = detailOf(`d-${body.case_id}`, CASES().map(item => (labels.has(item.id)
        ? { ...item, expected: labels.get(item.id).expected, note: labels.get(item.id).note, reviewer: 'expert' } : item)))
      state.details.set(detail.dataset_id, detail)
      return detail
    },
    submitScore: async (id) => { calls.push(['score', id]); return { job_id: 'job-1', status: 'queued' } },
    getJob: async () => { calls.push(['job']); return state.jobs.shift() || { status: 'completed', progress: 100 } },
    ...overrides,
  }
  const bindings = {
    computed, ref, nextTick,
    watch: (sourceFn, callback, options) => {
      watchers.push({ sourceFn, callback, options })
      return () => {}
    },
    onMounted: callback => { mounted = callback },
    onBeforeUnmount: callback => { unmounted = callback },
    setTimeout: (callback, delay) => {
      const id = ++timerSeq
      timers.set(id, { callback, delay, cleared: false })
      return id
    },
    clearTimeout: id => { timers.delete(id) },
    window: { addEventListener: () => {}, removeEventListener: () => {} },
    JiangsuReviewEvidence: {}, JiangsuReviewStepper: {},
    ...presentation,
    ...api,
  }
  const component = new Function(...Object.keys(bindings), compiled)(...Object.values(bindings))
  const scope = component.setup(props, { expose: () => {}, emit: () => {} })
  const fire = async () => {
    const pending = [...timers.entries()].filter(([, timer]) => !timer.cleared && !timer.done)
    for (const [id, timer] of pending) {
      timer.done = true
      timers.delete(id)
      timer.callback()
    }
    await flush()
  }
  return { scope, source, watchers, timers, calls, state, api, mount: async () => { mounted(); await flush() }, unmount: () => unmounted(), fire }
}

const keyEvent = (key, target = { tagName: 'BODY' }) => ({ key, target, defaultPrevented: false, preventDefault() {} })

test('打开面板：没有批次停在选样本，有批次直接进入第一条待标注', async () => {
  const empty = await setupPanel({ listDatasets: async () => ({ items: [] }) })
  await empty.mount()
  assert.equal(empty.scope.tab.value, 'sources')
  assert.equal(empty.scope.sources.value.length, 3)
  assert.equal(empty.scope.defaultBatchName(), '故障工单审核评测 ' + new Date().toLocaleDateString('zh-CN'))
  const panel = await setupPanel()
  await panel.mount()
  assert.equal(panel.scope.tab.value, 'labeling')
  assert.equal(panel.scope.datasetId.value, 'd1')
  assert.equal(panel.scope.activeCaseId.value, 'c0')
  assert.equal(panel.scope.queueFilter.value, 'pending')
  // 证据不可用的案例计入队列但不计入可评样本。
  assert.equal(panel.scope.eligible.value, 2)
  assert.equal(panel.scope.counts.value.ineligible, 1)
  assert.deepEqual(panel.scope.steps.value.map(step => step.state), ['done', 'active', 'todo'])
})

test('冻结批次：勾选样本、写批次名后提交，成功即进入盲标', async () => {
  const panel = await setupPanel({ listDatasets: async () => ({ items: [] }) })
  await panel.mount()
  assert.equal(panel.scope.canFreeze.value, false)
  panel.scope.toggleSource(panel.scope.sources.value[0], { target: { checked: true } })
  panel.scope.toggleSource(panel.scope.sources.value[1], { target: { checked: true } })
  assert.equal(panel.scope.canFreeze.value, true, '批次名有默认值')
  await panel.scope.freeze()
  await flush()
  assert.deepEqual(panel.calls[0], ['freeze', { scene: 'order', name: panel.scope.defaultBatchName(), items: [{ review_id: 'r0', version: 1 }, { review_id: 'r1', version: 2 }] }])
  assert.equal(panel.scope.tab.value, 'labeling')
  assert.equal(panel.scope.activeCaseId.value, 'c0')
  assert.equal(panel.scope.selected.value.length, 0)
})

test('盲标：数字键选判定、提交后自动进入下一条待标注，批次版本随之更新', async () => {
  const panel = await setupPanel()
  await panel.mount()
  const { scope } = panel
  assert.equal(scope.reveal.value, null, '盲标期间不揭示 AI 结论')
  assert.equal(scope.locked.value, false)
  await scope.onKeydown(keyEvent('1'))
  await Vue.nextTick()
  assert.equal(scope.verdict.value.expected, 'approve')
  await scope.submit()
  await flush()
  // 判定说明选填；提交的是当前批次版本上的这一例。
  assert.deepEqual(panel.calls.find(call => call[0] === 'label'), ['label', 'd1', { case_id: 'c0', expected: 'approve', note: '' }])
  assert.equal(scope.datasetId.value, 'd-c0')
  assert.equal(scope.tab.value, 'labeling')
  assert.equal(scope.activeCaseId.value, 'c1', '提交后进入下一条待标注，不整页重置')
  assert.equal(scope.submitMessage.value, '已记录：通过')
  assert.equal(scope.canScore.value, false)
  await scope.onKeydown(keyEvent('2'))
  await Vue.nextTick()
  scope.verdict.value.note = '门禁无进站记录'
  await scope.submit()
  await flush()
  assert.deepEqual(panel.calls.filter(call => call[0] === 'label')[1], ['label', 'd-c0', { case_id: 'c1', expected: 'reject', note: '门禁无进站记录' }])
  // 没有下一条待标注：停在当前案例并锁定，提示可以评分。
  assert.equal(scope.activeCaseId.value, 'c1')
  assert.equal(scope.locked.value, true)
  assert.equal(scope.submitMessage.value, '全部可评样本已标注，可以提交评分')
  assert.equal(scope.canScore.value, true)
})

test('盲标约束写进面板逻辑：全部可评样本标注前不能评分，评分走后台作业', async () => {
  const source = await read('./JiangsuReviewEvaluationPanel.vue')
  assert.match(source, /dataset\.value\.labeled >= eligible\.value/)
  // 评分入口经后台作业，而不是同步返回结果。
  assert.match(source, /submitScore\(datasetId\.value\)/)
  assert.match(source, /schedulePoll\(submitted\.job_id/)
  // 对照只在评分后、且有评分行时给出。
  assert.match(source, /if \(!scored\.value \|\| !result\.value\.run_id \|\| !row\) return null/)
  // 是否已评分以结果与批次标记任一成立为准，评分表单与结果不会同时出现。
  assert.match(source, /const scored = computed\(\(\) => Boolean\(result\.value\?\.run_id \|\| dataset\.value\?\.scored\)\)/)
  assert.match(source, /<template v-if="!scored">/)
  // 判定依据没读到时不给判定控件。
  assert.match(source, /!activeCase\.error && !caseLoading && !caseError && evidence/)
  // 已评分却读不到结果时给提示，不读不存在的指标。
  assert.match(source, /<p v-else-if="result\.run_id" class="notice"/)
  assert.match(source, /评分结果暂未读到/)
})

test('迟到的那一次证据读取不覆盖当前案例；读取失败时不能提交', async () => {
  let resolveFirst
  const panel = await setupPanel({
    getEvidence: (id, caseId) => (caseId === 'c0'
      ? new Promise(resolve => { resolveFirst = () => resolve({ evidence: { overview: { station_name: '慢响应' } } }) })
      : Promise.resolve({ evidence: { overview: { station_name: '示例站二' } } })),
  })
  await panel.mount()
  await flush()
  // 第一例的证据还没回来就切到第二例。
  panel.scope.queueFilter.value = 'all'
  await panel.scope.openCase(panel.scope.cases.value[1])
  assert.equal(panel.scope.evidence.value.overview.station_name, '示例站二')
  resolveFirst()
  await flush()
  assert.equal(panel.scope.evidence.value.overview.station_name, '示例站二')
  const failing = await setupPanel({ getEvidence: async () => { throw new Error('证据读取失败') } })
  await failing.mount()
  assert.equal(failing.scope.caseError.value, '证据读取失败')
  const before = failing.calls.length
  failing.scope.verdict.value = { expected: 'approve', note: '' }
  await failing.scope.submit()
  assert.equal(failing.calls.length, before, '没看过依据不能下结论')
})

test('评分：全部标注后提交作业，轮询到完成才揭示结果；页签不可见时暂停轮询', async () => {
  const panel = await setupPanel()
  await panel.mount()
  // 先把两例标完。
  for (const [key, index] of [['1', 0], ['1', 1]]) {
    await panel.scope.onKeydown(keyEvent(key))
    await Vue.nextTick()
    await panel.scope.submit()
    await flush()
  }
  assert.equal(panel.scope.canScore.value, true)
  assert.equal(panel.scope.reveal.value, null)
  await panel.scope.startScoring()
  assert.deepEqual(panel.calls.find(call => call[0] === 'score'), ['score', 'd-c1'])
  assert.equal(panel.scope.job.value.status, 'queued')
  assert.equal(panel.timers.size, 1)
  panel.state.jobs.push({ status: 'running', progress: 40 })
  await panel.fire()
  assert.equal(panel.scope.job.value.progress, 40)
  assert.equal(panel.timers.size, 1, '未完成继续轮询')
  panel.state.scored.add('d-c1')
  await panel.fire()
  assert.equal(panel.scope.job.value, null)
  assert.equal(panel.scope.result.value.run_id, 'run-1')
  // 批次详情的评分标记可能滞后于结果：读到结果即锁定，不会一边给评分表单、一边给结果。
  assert.equal(panel.scope.dataset.value.scored, false)
  assert.equal(panel.scope.scored.value, true)
  assert.equal(panel.scope.canScore.value, false)
  assert.deepEqual(panel.scope.steps.value.map(step => step.state), ['done', 'done', 'done'])
  // 评分后案例锁定，并给出对照。
  assert.equal(panel.scope.reveal.value.outcome.text, '结论一致')
  assert.equal(panel.scope.locked.value, true)
  const labels = panel.calls.filter(call => call[0] === 'label').length
  await panel.scope.submit()
  assert.equal(panel.calls.filter(call => call[0] === 'label').length, labels, '已评分批次不能再标注')
  // 逐例对照可以回到标注页回看证据。
  panel.scope.switchTab('results')
  await panel.scope.openScoredCase(panel.scope.result.value.rows[0])
  assert.equal(panel.scope.tab.value, 'labeling')
  assert.equal(panel.scope.activeCaseId.value, 'c0')

  const hiddenProps = { embedded: true, active: false }
  const hidden = await setupPanel({ submitScore: async () => ({ job_id: 'job-2' }) }, hiddenProps)
  await hidden.mount()
  hidden.scope.result.value = { run_id: null }
  hidden.scope.dataset.value = detailOf('d-x', [{ ...CASES()[0], expected: 'approve', reviewer: 'e' }])
  await hidden.scope.startScoring()
  assert.equal(hidden.timers.size, 0, '页签不可见时不轮询')
  // 页签回到可见：props 先更新，监听器随后触发。
  hiddenProps.active = true
  hidden.watchers.find(watcher => watcher.sourceFn.toString().includes('props.active')).callback(true)
  assert.equal(hidden.timers.size, 1, '回到页签再续')
  hidden.unmount()
  assert.equal(hidden.timers.size, 0, '卸载时清掉轮询')
})

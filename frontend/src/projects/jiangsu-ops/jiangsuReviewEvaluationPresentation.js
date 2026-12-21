// 研判评测面板的展示口径：场景、判定选项、流程步骤、标注队列状态，以及证据卡片的文案、色调与格式化。
// 只做映射与派生，不发请求、不做业务判定；盲标、评分与指标都在后端。

export const SCENES = {
  order: {
    label: '故障工单审核',
    subject: '工单号',
    question: 'AI 审核了这张故障工单，并给出整体通过或不通过的建议。对照工单信息、质控、告警、门禁与监测数据，你的独立结论是什么？',
    riskLabel: '错误放行',
    riskHint: '专家判不通过、AI 建议通过的案例',
    options: [
      { value: 'approve', label: '通过', tone: 'success', key: '1', hint: '工单申报与处置成立，数据处置建议可以接受' },
      { value: 'reject', label: '不通过', tone: 'danger', key: '2', hint: '申报或处置不成立，应退回' },
    ],
  },
  event: {
    label: '智能事件研判',
    subject: '事件编号',
    question: 'AI 研判了这起智能事件对监测数据的影响。对照告警、仪器状态、监测与区域对比数据，你的独立结论是什么？',
    riskLabel: '影响漏判',
    riskHint: '专家判有数据影响、AI 判无数据影响的案例',
    options: [
      { value: '有数据影响', label: '有数据影响', tone: 'danger', key: '1', hint: '事件时段的数据受到干扰或失真，需要处置' },
      { value: '无数据影响', label: '无数据影响', tone: 'success', key: '2', hint: '事件不影响监测数据，无需处置' },
      { value: '待确认', label: '待确认', tone: 'neutral', key: '3', hint: '证据不足，暂不能判断' },
    ],
  },
}

export const sceneMeta = scene => SCENES[scene] || SCENES.order

export const LABEL_TEXT = { approve: '通过', reject: '不通过', '有数据影响': '有数据影响', '无数据影响': '无数据影响', '待确认': '待确认' }
export const labelText = value => LABEL_TEXT[value] || value || '未标注'

// ---- 案例状态与标注队列 ----

export function caseState(item) {
  if (item?.error) return { id: 'ineligible', label: '证据不可用', tone: 'muted' }
  if (item?.expected) return { id: 'done', label: '已标注', tone: 'success' }
  return { id: 'pending', label: '待标注', tone: 'info' }
}

export const QUEUE_FILTERS = [
  { id: 'pending', label: '待标注' },
  { id: 'done', label: '已标注' },
  { id: 'ineligible', label: '证据不可用' },
  { id: 'all', label: '全部' },
]

export function caseCounts(cases = []) {
  const counts = { all: cases.length, pending: 0, done: 0, ineligible: 0 }
  for (const item of cases) counts[caseState(item).id] += 1
  return counts
}

// 已标注的案例默认收起：打开批次只看待标注；没有待标注时（例如已评分）才看全部。
export const defaultQueueFilter = cases => (caseCounts(cases).pending ? 'pending' : 'all')

export const filterCases = (cases, filter) =>
  (filter === 'all' || !filter ? [...cases] : cases.filter(item => caseState(item).id === filter))

// 当前案例之后（到末尾再从头）的下一条待标注案例；没有则返回 null。
export function nextPendingCase(visible, currentId) {
  const list = visible || []
  if (!list.length) return null
  const start = Math.max(0, list.findIndex(item => item.id === currentId))
  for (let step = 1; step <= list.length; step += 1) {
    const item = list[(start + step) % list.length]
    if (item && item.id !== currentId && caseState(item).id === 'pending') return item
  }
  return null
}

// ---- 评分结果 ----

// 每条案例的对照结论：色调表示 AI 判得对不对，而不是专家选了哪个选项。
export function outcomeOf(scene, row) {
  if (!row || row.status !== 'scored') return { text: '证据不可用，不计入指标', tone: 'muted' }
  if (row.risk) return { text: sceneMeta(scene).riskLabel, tone: 'danger' }
  if (!row.correct) return { text: '结论不一致', tone: 'warning' }
  return { text: '结论一致', tone: 'success' }
}

export const RESULT_FILTERS = [
  { id: 'all', label: '全部案例' },
  { id: 'risk', label: '风险案例' },
  { id: 'disagree', label: '结论不一致' },
  { id: 'ineligible', label: '证据不可用' },
]

export function filterRows(rows, filter) {
  const list = rows || []
  if (filter === 'risk') return list.filter(row => row.risk)
  if (filter === 'disagree') return list.filter(row => row.status === 'scored' && !row.correct)
  if (filter === 'ineligible') return list.filter(row => row.status !== 'scored')
  return list
}

export function metricText(metric) {
  if (!metric || !metric.denominator) return '暂无可评样本'
  return `${metric.numerator}/${metric.denominator}（${(100 * metric.numerator / metric.denominator).toFixed(1)}%）`
}

// ---- 批次与流程步骤 ----

export const datasetLabel = entry =>
  `${entry.name || '未命名'}（${entry.total} 例 · 已标 ${entry.labeled}${entry.scored ? ' · 已揭示' : ''}）`

export function datasetMeta(dataset, entry = null) {
  const version = entry?.version_count || 1
  return [
    `${dataset.total} 例`,
    dataset.ineligible ? `${dataset.ineligible} 例证据不可用` : '',
    version > 1 ? `第 ${version} 版` : '',
    dataset.created_at ? `更新 ${formatDate(dataset.created_at)}` : '',
  ].filter(Boolean).join(' · ')
}

export const STEPS = [
  { id: 'freeze', label: '选样本冻结', tab: 'sources' },
  { id: 'label', label: '专家盲标', tab: 'labeling' },
  { id: 'score', label: '评分揭示', tab: 'results' },
]

// 步骤状态只由已发生的事实推得（是否选了批次、标注进度、评分状态），不预估进度。
export function flowSteps({ dataset = null, job = null, result = null } = {}) {
  const eligible = dataset ? Math.max(0, dataset.total - dataset.ineligible) : 0
  const labeledAll = Boolean(dataset) && eligible > 0 && dataset.labeled >= eligible
  const scored = Boolean(dataset?.scored)
  const running = Boolean(job) && ['queued', 'running'].includes(job.status)
  const states = [Boolean(dataset), labeledAll, scored]
  const accuracy = result?.accuracy
  const facts = [
    dataset ? `${dataset.total} 例` : '未冻结批次',
    dataset ? `已标 ${dataset.labeled} / ${eligible} 例` : '待冻结批次',
    scored
      ? (accuracy?.denominator ? `一致 ${accuracy.numerator} / ${accuracy.denominator} 例` : '已揭示')
      : (running ? `评分中 ${Math.round(job.progress || 0)}%` : (labeledAll ? '可以提交评分' : '待盲标完成')),
  ]
  const current = states.indexOf(false)
  return STEPS.map((step, index) => ({
    ...step, fact: facts[index], state: states[index] ? 'done' : (index === current ? 'active' : 'todo'),
  }))
}

// ---- 格式化 ----

const hasValue = value => value !== null && value !== undefined && value !== ''
const TIMESTAMP = /^(\d{4})-(\d\d)-(\d\d)[ T](\d\d):(\d\d)(?::(\d\d)(?:\.\d+)?)?$/

// 时刻统一写成「月-日 时:分」：年份在取证时间窗里，表格里省掉；识别不了的字符串原样返回。
export function formatTime(value) {
  if (!hasValue(value)) return '—'
  const match = TIMESTAMP.exec(String(value))
  if (!match) return String(value)
  const [, , month, day, hour, minute, second] = match
  return second && second !== '00' ? `${month}-${day} ${hour}:${minute}:${second}` : `${month}-${day} ${hour}:${minute}`
}

export const formatDate = value => (hasValue(value) ? String(value).slice(0, 10) : '—')

const DOOR_EVENTS = {
  'acs.acs.eventType.successCard': '刷卡开门',
  'acs.acs.eventType.infoOpenDoorByButton': '按钮开门',
}
const CLASSIFICATIONS = {
  target_above_same_city_max: '高于同城最大值',
  target_below_same_city_min: '低于同城最小值',
  within_same_city_range: '同城范围内',
  target_missing: '本站缺测',
}
const REVIEW_TYPES = {
  fault_work_order_qc_sop01: '质控/测量链（SOP-01）',
  fault_work_order_env_sop02: '数据与环境（SOP-02）',
  fault_work_order_transmission_sop03: '传输（SOP-03）',
}
const SCOPES = { same_district: '同区县', same_city: '同城' }
const CAMERA_TYPES = { Face: '人脸相机' }
// 站房环境因子：有把握的写中文名，其余保留平台代码。
const FACTOR_LABELS = {
  IA: 'A 相电流', IB: 'B 相电流', IC: 'C 相电流', VA: 'A 相电压', VB: 'B 相电压', VC: 'C 相电压',
  StationTemp: '站房温度', StationHum: '站房湿度', PipeTemp: '采样管温度',
}

export function valueText(value, key = '') {
  if (!hasValue(value)) return '—'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (key === 'factor') return FACTOR_LABELS[value] || String(value)
  if (key === 'event') return DOOR_EVENTS[value] || String(value)
  if (key === 'classification') return CLASSIFICATIONS[value] || String(value)
  if (key === 'review_type') return REVIEW_TYPES[value] || String(value)
  if (key === 'scope') return SCOPES[value] || String(value)
  if (key === 'camera_type') return CAMERA_TYPES[value] || String(value)
  return typeof value === 'object' ? JSON.stringify(value) : formatTime(value)
}

// 需要一眼看出的结论着色：质控结果、告警等级、数据标记、空气质量。
export function toneOf(key, value) {
  const text = hasValue(value) ? String(value) : ''
  if (key === 'result') {
    if (text.startsWith('合格')) return 'success'
    return text.startsWith('不合格') ? 'danger' : (text ? 'muted' : '')
  }
  if (key === 'grade') return text === '严重告警' ? 'danger' : (text === '一般告警' ? 'warning' : '')
  if (key === 'level') return text === '严重的' ? 'danger' : (text ? 'warning' : '')
  if (key === 'mark' || key === 'm') return text.startsWith('H') ? 'danger' : (text.startsWith('L') ? 'warning' : '')
  if (key === 'quality') return ['优', '良'].includes(text) ? 'success' : (text ? 'warning' : '')
  return ''
}

// ---- 证据卡片 ----

export const GROUP_LABELS = {
  overview: '案例概况', time_windows: '取证时间窗', monitoring: '监测数据', quality_control: '质控记录',
  qc_history: '质控记录', station_alarm_logs: '站点告警', station_alarm: '站点告警', acquisition_alarm: '数采告警',
  instrument_status: '仪器状态', door: '门禁记录', video: '安防抓拍', station_environment_history: '站房环境',
  environment: '站房环境', city_weather: '城市气象', weather: '气象数据', comparison: '区域对比',
  same_city_monitoring: '同城对比', compliance: '合规工单', source_status: '来源状态', transmission_evidence: '传输证据',
}

export const FIELD_LABELS = {
  station_name: '站点', station_code: '站点编码', device_info: '设备', review_type: '审核类型', order_type: '工单类型',
  create_type: '建单类型', urgency: '紧急程度', order_status: '工单状态', flow_status: '流转状态', current_point: '当前环节',
  is_makeup: '是否补录', created_at: '创建时间', updated_at: '更新时间', clue_tag: '触发线索',
  step: '环节', start: '开始', end: '结束', submitted: '已提交', passed: '通过',
  pollutant: '污染物', type: '类型', result: '结果', standard: '标气值', measured: '实测值', error: '相对误差',
  status: '状态', index: '序号', label: '步骤', time: '时间', phase: '阶段', task: '任务',
  grade: '等级', description: '描述', process_status: '处理状态', warning_status: '告警状态', source: '来源', level: '级别',
  event: '事件', direction: '进出标记', door: '门', camera_type: '相机类型', image: '有抓拍',
  factor: '因子', value: '值', mark: '标记', scope: '对比范围', station_type: '站类型', distance_km: '距离（km）',
  nearest: '最近站', classification: '对比结论', delta: '偏离中位数', city_median: '同城中位数', city_min: '同城最小值',
  city_max: '同城最大值', target: '本站值', param: '参数', unit: '单位', first_t: '首个异常', last_t: '末个异常',
  n: '点数', p: '参数', t: '时刻', v: '值', m: '标记', timePoint: '时刻', timepoint: '时刻', record_count: '记录数',
  station: '站点', name: '名称', count: '数量',
  pM2_5: 'PM2.5', pm25: 'PM2.5', pM10: 'PM10', o3: 'O3', nO2: 'NO2', sO2: 'SO2', co: 'CO', no: 'NO', nOx: 'NOx',
  aqi: 'AQI', humidity: '湿度', temperature: '温度', pressure: '气压', windSpeed: '风速', windDirection: '风向',
  wind_direction: '风向', quality: '空气质量', primary_pollutant: '首要污染物', rain: '降雨',
  lifecycle_start: '工单起始', lifecycle_end: '工单流转结束', abnormal_count: '异常点数', points: '数据点数',
}

const ORDER_ORDER = ['quality_control', 'monitoring', 'station_alarm_logs', 'door', 'video', 'station_environment_history',
  'same_city_monitoring', 'city_weather', 'transmission_evidence']
const EVENT_ORDER = ['acquisition_alarm', 'instrument_status', 'qc_history', 'monitoring', 'comparison', 'station_alarm',
  'door', 'compliance', 'weather', 'environment']
const FIXED_HEAD = ['overview', 'time_windows']

// 长表默认只露出一部分、由页面展开；小时数据是判断数据影响的主证据，不折叠。
const COLLAPSE_AT = 40
const PREVIEW_ROWS = 12
// 列数多的序列表用紧凑样式，让一行监测数据在工作区宽度内尽量放得下。
const COMPACT_COLUMNS = 10
const SERIES_COLUMNS = ['timePoint', 'timepoint', 't', 'station', 'param', 'pM2_5', 'pm25', 'pM10', 'o3', 'nO2', 'sO2', 'co', 'no',
  'nOx', 'aqi', 'quality', 'primary_pollutant', 'temperature', 'humidity', 'pressure', 'windSpeed', 'wind_direction',
  'windDirection', 'rain']
const QC_COLUMNS = ['pollutant', 'type', 'result', 'start', 'end', 'standard', 'measured', 'error', 'status']
const BLOCK_TITLES = { station_hour_raw: '小时数据', station_5minute_raw: '5 分钟数据', station_hour: '小时数据' }
const RESOLUTIONS = { hour: '小时值', five_minute: '5 分钟值' }
const STATUS_TONES = { success: 'success', partial: 'warning', empty: 'neutral', skipped: 'muted', failed: 'danger', unavailable: 'danger' }

const isNumeric = value => typeof value === 'number'
  || (typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value)))

function factsOf(source, keys) {
  return keys.filter(key => hasValue(source[key]))
    .map(key => ({ key, label: FIELD_LABELS[key] || key, value: valueText(source[key], key), tone: toneOf(key, source[key]) }))
}

// 列顺序：声明的顺序在前，其余按前几行出现的顺序追加；整列都空的列不显示。
function columnsOf(rows, preferred = []) {
  const keys = [...new Set([...preferred, ...rows.slice(0, 5).flatMap(row => Object.keys(row || {}))])]
  return keys.filter(key => rows.some(row => hasValue(row?.[key])))
    .map(key => ({
      key, label: FIELD_LABELS[key] || key,
      // 数值列靠右对齐，便于上下比较量级。
      numeric: rows.every(row => !hasValue(row?.[key]) || isNumeric(row[key])),
    }))
}

function tableCard(id, title, rows, { hint = '', note = '', preferred = [], collapseAt = COLLAPSE_AT, preview = PREVIEW_ROWS } = {}) {
  if (!Array.isArray(rows) || !rows.length) return null
  const columns = columnsOf(rows, preferred)
  if (!columns.length) return null
  const collapsed = rows.length > collapseAt
  return { id, title, kind: 'table', hint, note, columns, rows, collapsed, limit: collapsed ? preview : rows.length,
    compact: columns.length > COMPACT_COLUMNS }
}

function factsCard(id, title, facts, { hint = '', note = '' } = {}) {
  return facts.length ? { id, title, kind: 'facts', hint, note, facts } : null
}

function jsonCard(id, title, value) {
  const text = JSON.stringify(value, null, 2)
  if (!text || text === '{}' || text === '[]' || text === 'null') return null
  return { id, title, kind: 'json', text: text.length > 6000 ? `${text.slice(0, 6000)}\n…` : text }
}

const rangeOf = span => (span && hasValue(span.start) && hasValue(span.end)
  ? `${formatTime(span.start)} ~ ${formatTime(span.end)}` : null)

const BUILDERS = {
  overview(group, scene) {
    if (!group || typeof group !== 'object') return []
    const keys = scene === 'event'
      ? ['station_name', 'station_code', 'clue_tag']
      : ['station_name', 'station_code', 'device_info', 'review_type', 'order_type', 'create_type', 'urgency',
        'order_status', 'flow_status', 'current_point', 'is_makeup', 'created_at', 'updated_at']
    const facts = factsOf(group, keys)
    const device = group.fault_device
    const deviceText = device && typeof device === 'object' ? [device.type, device.brand, device.model].filter(Boolean).join(' · ') : ''
    if (deviceText) facts.splice(3, 0, { key: 'fault_device', label: '故障设备', value: deviceText, tone: '' })
    return [
      factsCard('overview', scene === 'event' ? '事件概况' : '工单概况', facts),
      tableCard('process', '工单流转记录', group.process, { preferred: ['step', 'start', 'end', 'submitted', 'passed'] }),
    ].filter(Boolean)
  },

  time_windows(group) {
    if (!group || typeof group !== 'object') return []
    if (group.day || group.event || group.hour) {
      const facts = [['event', '事件时段'], ['hour', '小时窗口'], ['day', '自然日']]
        .map(([key, label]) => ({ key, label, value: rangeOf(group[key]), tone: '' }))
        .filter(fact => fact.value)
      return [factsCard('time_windows', '取证时间窗', facts)].filter(Boolean)
    }
    const facts = factsOf(group, ['start', 'end', 'lifecycle_start', 'lifecycle_end'])
    for (const [key, label] of [['fault_start', '故障开始锚点'], ['processing_end', '处置结束锚点']]) {
      const anchor = group[key]
      if (anchor && typeof anchor === 'object' && hasValue(anchor.time)) {
        facts.push({ key, label, value: `${formatTime(anchor.time)}${anchor.field ? `（取自 ${anchor.field}）` : ''}`, tone: '' })
      }
    }
    return [factsCard('time_windows', '取证时间窗', facts)].filter(Boolean)
  },

  monitoring(group) {
    if (!group || typeof group !== 'object') return []
    return Object.entries(group).map(([name, block]) => tableCard(`monitoring.${name}`, BLOCK_TITLES[name] || '监测数据', block?.data, {
      hint: hasValue(block?.record_count) ? `共 ${block.record_count} 条` : '', preferred: SERIES_COLUMNS,
      collapseAt: name === 'station_5minute_raw' ? COLLAPSE_AT : Infinity,
    })).filter(Boolean)
  },

  quality_control(group) {
    if (!group || typeof group !== 'object') return []
    return [
      tableCard('qc.records', '质控记录', group.records, { preferred: QC_COLUMNS }),
      // 步骤状态是平台的数字码，没有可靠的文字对照，按原码给出。
      tableCard('qc.steps', '质控步骤明细', group.steps, { preferred: ['task', 'index', 'label', 'phase', 'status', 'time'], note: '状态为平台原始状态码', collapseAt: 8, preview: 8 }),
    ].filter(Boolean)
  },

  qc_history(group) {
    return [tableCard('qc_history', '质控记录', group?.records, { preferred: QC_COLUMNS })].filter(Boolean)
  },

  stationAlarm(group, title) {
    if (!group || typeof group !== 'object') return []
    const statistics = (group.statistics || []).filter(row => row && hasValue(row.count))
    const note = statistics.map(row => `${row.name} ${row.count}`).join(' · ')
    return [
      tableCard('alarm.records', title, group.records, { preferred: ['time', 'grade', 'status', 'description'], note: note ? `告警统计：${note}` : '' }),
      (note && !(group.records || []).length)
        ? factsCard('alarm.statistics', title, statistics.map(row => ({ key: row.name, label: row.name, value: row.count, tone: toneOf('grade', row.name) })))
        : null,
    ].filter(Boolean)
  },

  acquisition_alarm(group) {
    return [tableCard('acquisition_alarm', '数采告警', group?.records, {
      hint: '开始为告警时间，结束为恢复时间；未恢复的告警没有结束时间',
      preferred: ['start', 'end', 'type', 'level', 'source', 'description', 'process_status', 'warning_status'],
    })].filter(Boolean)
  },

  instrument_status(group) {
    if (!group || typeof group !== 'object') return []
    const blocks = Object.entries(group)
    const facts = blocks.flatMap(([name, block]) => (block?.series || []).map(series => ({
      key: `${name}.${series.param || series.p || ''}`,
      label: `${RESOLUTIONS[name] || name} · ${series.param || series.p || '参数'}${series.unit ? `（${series.unit}）` : ''}`,
      value: `${series.n ?? ''} 个异常点${hasValue(series.first_t) ? `，${formatTime(series.first_t)} ~ ${formatTime(series.last_t)}` : ''}`,
      tone: series.n ? 'warning' : '',
    })))
    const cards = [factsCard('instrument.summary', '仪器状态概览', facts, { hint: '平台按上下限判出的异常点' })]
    for (const [name, block] of blocks) {
      const rows = (block?.series || []).flatMap(series => (series.abnormal || []).map(point => ({ ...point, param: series.param || series.p })))
      cards.push(tableCard(`instrument.${name}`, `${RESOLUTIONS[name] || name}异常点`, rows, { preferred: ['param', 't', 'v', 'm'] }))
    }
    return cards.filter(Boolean)
  },

  door(group) {
    return [tableCard('door', '门禁记录', group?.records, { preferred: ['time', 'event', 'direction', 'door'], hint: '只保留进出时间与方式，不含人员姓名' })].filter(Boolean)
  },

  video(group) {
    const counts = (group?.type_counts || []).map(row => `${row.name} ${row.count}`).join(' · ')
    return [tableCard('video', '安防抓拍', group?.records, { preferred: ['time', 'type', 'camera_type', 'image'], hint: counts })].filter(Boolean)
  },

  environment(group) {
    return [tableCard('environment', '站房环境', group?.records, { preferred: ['time', 'factor', 'value', 'mark'] })].filter(Boolean)
  },

  weather(group, scene) {
    if (!group || typeof group !== 'object') return []
    const hint = [
      hasValue(group.start) && hasValue(group.end) ? `${formatTime(group.start)} ~ ${formatTime(group.end)}` : '',
      hasValue(group.record_count) ? `共 ${group.record_count} 条` : '',
    ].filter(Boolean).join(' · ')
    return [tableCard(scene === 'event' ? 'weather' : 'city_weather', scene === 'event' ? '气象数据' : '城市气象', group.data, { hint, preferred: SERIES_COLUMNS, collapseAt: 40, preview: 24 })].filter(Boolean)
  },

  comparison(group) {
    return [tableCard('comparison', '区域对比（同城站小时数据）', group?.records, { preferred: ['station', ...SERIES_COLUMNS] })].filter(Boolean)
  },

  same_city_monitoring(group) {
    if (!group || typeof group !== 'object') return []
    return [
      factsCard('same_city.scope', '同城对比范围', factsOf(group, ['scope', 'station_type'])),
      tableCard('same_city.stations', '同城对比站', group.stations, { preferred: ['name', 'type', 'distance_km', 'nearest'] }),
      tableCard('same_city.notable', '显著偏离时段', group.notable, { preferred: ['time', 'pollutant', 'classification', 'target', 'city_median', 'city_min', 'city_max', 'delta'] }),
    ].filter(Boolean)
  },

  compliance(group) {
    return [tableCard('compliance', '合规工单', group?.records, {
      preferred: ['created_at', 'type', 'create_type', 'urgency', 'status', 'flow_status', 'current_point', 'device', 'station'],
    })].filter(Boolean)
  },

  source_status(group) {
    if (!group || typeof group !== 'object') return []
    const items = Object.entries(group).filter(([, status]) => hasValue(status))
      .map(([name, status]) => ({ name, label: GROUP_LABELS[name] || name, status, tone: STATUS_TONES[status] || 'neutral' }))
    return items.length ? [{ id: 'source_status', title: '来源状态', kind: 'status', hint: '区分没有记录与查询失败', items }] : []
  },
}
BUILDERS.station_alarm_logs = group => BUILDERS.stationAlarm(group, '站点告警')
BUILDERS.station_alarm = group => BUILDERS.stationAlarm(group, '站点告警')
// 工单包的城市气象与事件包的气象数据同形，只是分组名不同。
BUILDERS.city_weather = (group, scene) => BUILDERS.weather(group, scene)

// 证据分组 → 可渲染的卡片列表：概况与时间窗在前，来源状态在后，其余按场景的阅读顺序。
export function evidenceCards(evidence, scene) {
  if (!evidence || typeof evidence !== 'object') return []
  const order = scene === 'event' ? EVENT_ORDER : ORDER_ORDER
  const names = [...FIXED_HEAD, ...order, 'source_status',
    ...Object.keys(evidence).filter(name => !GROUP_LABELS[name])]
  const seen = new Set()
  return names.flatMap((name) => {
    if (seen.has(name) || !Object.prototype.hasOwnProperty.call(evidence, name)) return []
    seen.add(name)
    const group = evidence[name]
    return BUILDERS[name] ? BUILDERS[name](group, scene) : [jsonCard(name, GROUP_LABELS[name] || name, group)]
  }).filter(Boolean)
}

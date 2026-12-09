import { dataImpactLabel, DETAIL_CONTENT_KEYS } from '../../services/jiangsuWorkOrderReviewLabels.js'
import { finiteObservation, normalizeReviewPoints, POLLUTANT_UNIT_OVERRIDES, CHART_COMPARISON_PAIRS } from '../visualization/reviewTimeSeriesData.js'
import { hourlyWeatherPoints, weatherParameters } from '../visualization/jiangsuWeatherSeries.js'
import { fmtClock, fmtDay, fmtSpanFull, timelineRange, toTime } from './jiangsuWorkOrderTimeline.js'

const HOUR = 3600000
const DAY = 24 * HOUR
const COLORS = ['#246dba', '#0e8576', '#725bb5', '#aa581e', '#a63e68', '#417348']
const EXCLUSIONS = new Set(['exclude', 'partial_exclude'])
const OUTCOMES = new Set(['keep', 'missing_no_delete', 'not_applicable'])
const SOURCE_LABELS = { ai: 'AI 建议', human: '人工核定' }

const POLLUTANT_ALIASES = {
  PM25: 'PM2.5', PM2_5: 'PM2.5',
  '二氧化硫': 'SO2', '二氧化氮': 'NO2', '一氧化氮': 'NO', '氮氧化物': 'NOX',
  '一氧化碳': 'CO', '臭氧': 'O3', '细颗粒物': 'PM2.5', '可吸入颗粒物': 'PM10', '颗粒物': 'PM10',
}

export function faultPollutant(value) {
  const code = String(value ?? '').trim().toUpperCase().replace(/₂/g, '2').replace(/₃/g, '3')
  return POLLUTANT_ALIASES[code] || code
}

// 真实工单里多个污染物常写在同一项（"NO2/NOX"、"其他因子（PM10、PM2.5、SO2）"）：
// 取出其中各自的指标代码；写法认不出来时返回空数组。
export function faultPollutantList(value) {
  const text = String(value ?? '').toUpperCase().replace(/₂/g, '2').replace(/₃/g, '3')
  const codes = [...(text.match(/[A-Z][A-Z0-9._]*/g) || []),
    ...Object.keys(POLLUTANT_ALIASES).filter(name => /[^\x00-\x7f]/.test(name) && text.includes(name))]
  return [...new Set(codes.map(faultPollutant))]
}

// 小时处置的终点有整点（不含）与 xx:59:59（含到整点）两种写法，统一成整点（不含）：
// 否则同一个"19 时剔除"有的显示成 ~20:00、有的显示成 ~19:59
function exclusiveEnd(end, granularity) {
  if (end === null || granularity !== 'hour') return end
  const date = new Date(end)
  if (date.getMilliseconds() || date.getMinutes() !== 59) return end
  if (date.getSeconds() === 59) return end + 1000
  return date.getSeconds() === 0 ? end + 60000 : end
}

export function faultReviewImpacts({ ai = [], humanDecision = null, stationCodes = [] } = {}) {
  const knownStations = new Set(stationCodes.filter(Boolean).map(code => String(code).trim().toUpperCase()))
  const human = humanDecision?.action === 'confirm' ? humanDecision.data_impact || [] : []
  return Object.entries({ ai, human }).flatMap(([source, items]) => items.filter(Boolean).flatMap((item, index) => {
    const start = toTime(item.start)
    const end = exclusiveEnd(toTime(item.end), item.granularity || 'hour')
    const station = String(item.station_code || '').trim().toUpperCase()
    const stationMatches = !station || !knownStations.size || knownStations.has(station)
    const granularity = item.granularity || 'hour'
    const exclusion = EXCLUSIONS.has(item.decision)
    const hasInterval = start !== null && end !== null && end >= start
    // 一条处置写了多个污染物时拆成每个指标一项，各自落到自己的曲线上
    const codes = faultPollutantList(item.pollutant)
    return (codes.length ? codes : ['']).map((pollutant, n) => ({
      id: `${source}:${index}${codes.length > 1 ? `:${n}` : ''}`,
      source, sourceLabel: SOURCE_LABELS[source], pollutant, station, start, end,
      label: dataImpactLabel(item.decision), decision: item.decision, exclusion, hasInterval,
      stationMatches, granularity, localHour: stationMatches && granularity === 'hour',
      plot: Boolean(pollutant && stationMatches && granularity === 'hour' && hasInterval
        && (exclusion || item.decision === 'needs_evidence')),
      uncertain: item.decision === 'needs_evidence',
      basis: item.basis || '', boundarySources: item.boundary_sources || [],
      reasonableness: { pass: '合理', uncertain: '不确定', fail: '不合理' }[item.reasonableness_status],
      reasonablenessBasis: item.reasonableness_basis || '',
      timeText: hasInterval ? fmtSpanFull(start, end) : '',
    }))
  }))
}

export function faultHourTracks({ data = {}, entry = {}, impacts = [], range } = {}) {
  const primary = faultPollutantList(data.pollutant || entry.pollutant)[0] || ''
  const declared = faultPollutant(data.pollutant)
  const comparison = faultPollutant(data.comparison_pollutant || (data.pm25_points?.length ? 'PM2.5' : ''))
  const pointsByCode = new Map(Object.entries(data.extra_points || {}).map(([code, points]) => [faultPollutant(code), points]))
  if (primary && data.points?.length) pointsByCode.set(primary, data.points)
  if (comparison && comparison !== primary && (data.comparison_points?.length || data.pm25_points?.length)) {
    pointsByCode.set(comparison, data.comparison_points?.length ? data.comparison_points : data.pm25_points)
  }
  const inWindow = ([time, value]) => value !== null && time >= range.start && time <= range.end
  // 出图主体：主目标、工单文本点名的指标、有待核区间（剔除/补证）的指标。
  // AI 对其余同站指标给出的"保留"不占图的高度，那些曲线在「其他证据」里仍可查。
  const reviewCodes = impacts.filter(item => item.localHour && (item.exclusion || item.uncertain)).map(item => item.pollutant)
  const mainCodes = [...new Set([
    ...faultPollutantList(data.pollutant || entry.pollutant),
    ...faultPollutantList(Array.isArray(data.pollutants) ? data.pollutants.join('、') : data.pollutants), ...reviewCodes,
  ].filter(Boolean))]
  const rows = new Map()
  const unitOf = code => POLLUTANT_UNIT_OVERRIDES[code] || (code === declared ? data.unit : '') || 'μg/m³'
  const trackOf = (code, position, supporting) => {
    const points = (pointsByCode.get(code) || []).filter(point => {
      const time = toTime(point?.time)
      return time !== null && time >= range.start && time <= range.end
    })
    const samples = normalizeReviewPoints(points, 'hour')
    const relevant = impacts.filter(item => item.pollutant === code && item.localHour)
    const onAxis = item => (item.start === item.end
      ? item.start >= range.start && item.start <= range.end
      : item.start < range.end && item.end > range.start)
    // 行首把这一行上的每条处置都写出来，待核的（剔除、补证）排在前：
    // 同一行常常既有"保留"也有单点剔除，只写"保留"会让人以为这个指标没有要核的区间
    const withDay = range.end - range.start > DAY
    const span = (start, end) => {
      const day = withDay ? `${fmtDay(start)} ` : ''
      if (end === start) return `${day}${fmtClock(start)}`
      const endDay = withDay && fmtDay(start) !== fmtDay(end) ? `${fmtDay(end)} ` : ''
      return `${day}${fmtClock(start)}~${endDay}${fmtClock(end)}`
    }
    const notes = relevant
      .filter(item => (item.plot && onAxis(item)) || OUTCOMES.has(item.decision))
      .map(item => ({
        id: item.id, source: item.source, flagged: item.exclusion || item.uncertain,
        text: [item.hasInterval ? span(item.start, item.end) : '', item.label].filter(Boolean).join(' '),
        title: `${item.sourceLabel} ${item.label} ${item.timeText}`.trim(),
      }))
      .sort((left, right) => Number(right.flagged) - Number(left.flagged))
    const notesBySource = [...new Set(notes.map(note => note.source))]
      .map(source => ({ source, label: SOURCE_LABELS[source], notes: notes.filter(note => note.source === source) }))
    // 人工照 AI 建议确认（区间完全一致）时只写一句，不把同样的区间再列一遍
    const [aiNotes, humanNotes] = notesBySource
    if (humanNotes && JSON.stringify(aiNotes.notes.map(note => note.text)) === JSON.stringify(humanNotes.notes.map(note => note.text))) {
      humanNotes.notes = [{ id: 'human:same', text: '同 AI 建议', title: `${humanNotes.label} 同 AI 建议` }]
    }
    return {
      id: code || 'station', code, label: code || '本站', unit: code ? unitOf(code) : '',
      color: COLORS[position % COLORS.length], supporting,
      points, samples, hasData: samples.some(inWindow),
      readAt: new Map(samples),
      intervals: relevant.filter(item => item.plot && onAxis(item)),
      notes,
      notesBySource,
    }
  }
  for (const code of mainCodes.length ? mainCodes : ['']) rows.set(code, trackOf(code, rows.size, false))
  for (const code of mainCodes) {
    const pair = CHART_COMPARISON_PAIRS[code] || (code === primary ? comparison : '')
    if (!pair || rows.has(pair)) continue
    const track = trackOf(pair, rows.size, true)
    if (track.hasData) rows.set(pair, track)
  }
  return [...rows.values()]
}

// 默认画出有观测或有待核区间的行；主目标恒留（空着也是一项结论），互证行由页面单独开关。
// 没曲线也没区间的其余污染物记入 skipped，页面用一句话说明，不占图的高度。
export function faultVisibleTracks(tracks) {
  const visible = []
  const skipped = []
  for (const [index, track] of tracks.entries()) {
    if (track.supporting) continue
    ;(index === 0 || track.hasData || track.intervals.length ? visible : skipped).push(track)
  }
  return { visible, skipped }
}

// 行的排布。只有一个指标待核时，同站互证曲线与同域中位都并进它这一行（同一张图里对照着看）；
// 多个指标待核时才各占一行：同域中位落在主指标那一行，互证曲线另起一行。
// 并进来的互证曲线单位不同时（如 CO 与 PM2.5），由图组件给它配右侧纵轴。
export function faultLayout(main, peers = [], band = null, { peers: showPeers = false, band: showBand = false } = {}) {
  const [primary, ...rest] = main
  if (!primary) return []
  const merged = rest.length === 0 && showPeers
  const topline = showBand && band ? { ...primary, band } : primary
  return [{ ...topline, companions: merged ? peers : [] }, ...rest, ...(merged ? [] : (showPeers ? peers : []))]
}

export function faultBandSeries(band = {}, primaryTrack, range) {
  if (!primaryTrack?.code) return null
  const explicit = faultPollutant(band.pollutant)
  if (explicit && explicit !== primaryTrack.code) return null
  const rows = (band.band || []).filter(row => {
    const time = toTime(row.time)
    return time !== null && time >= range.start && time <= range.end
  })
  const median = rows.map(row => ({ time: row.time, value: finiteObservation(row.median) }))
  if (!median.some(point => point.value !== null)) return null
  const scope = band.scope === 'same_city' ? '同城' : (band.scope === 'same_district' || band.scope === 'same_county' ? '同区县' : '同域')
  const bounds = rows.map(row => [toTime(row.time), finiteObservation(row.min), finiteObservation(row.max)])
    .sort((left, right) => left[0] - right[0])
  const valid = ([, low, high]) => low !== null && high !== null && high >= low
  const rangeSegments = []
  for (let i = 1; i < bounds.length; i++) {
    const previous = bounds[i - 1]
    const point = bounds[i]
    if (point[0] - previous[0] !== HOUR || !valid(previous) || !valid(point)) continue
    if (previous[1] < previous[2] || point[1] < point[2]) rangeSegments.push([...previous, ...point])
  }
  return {
    label: `${scope}${band.district_name ? ` · ${band.district_name}` : ''}`,
    series: {
      name: `${scope}${rangeSegments.length ? '中位' : '对照'}`,
      color: '#64748b', unit: primaryTrack.unit, points: median, dashed: true,
    },
    readAt: new Map(median.map(point => [toTime(point.time), point.value])),
    rangeSegments,
  }
}

export function faultWeatherTracks(weather = {}, range) {
  const data = (weather.rows || []).map(row => ({ ...row, timePoint: row.timePoint || row.time }))
  const format = time => new Date(time).toISOString()
  const payload = { start: format(range.start), end: format(range.end), data }
  return weatherParameters.map(({ key, label, unit }) => {
    const samples = hourlyWeatherPoints(payload, key).map(([time, raw]) => [time,
      key === 'windDirection' && (raw < 0 || raw > 360) ? null : raw])
    return {
      id: key, label, unit, color: '#64748b', intervals: [], weather: true,
      points: samples.map(([time, value]) => ({ time: format(time), value })),
      hasData: samples.some(([, value]) => value !== null), readAt: new Map(samples),
      scatter: key === 'windDirection',
    }
  }).filter(track => track.hasData)
}

function detailRemark(node, details = []) {
  const row = details.find((item, index) => item && `process:${item.id ?? index}` === node.id)
  return DETAIL_CONTENT_KEYS.map(key => row?.[key]).find(value => typeof value === 'string' && value.trim()) || ''
}

const PROCESS_MILESTONES = [
  /发现|报修|故障上报|建单|下发/,
  /接单|维修|维护|处置|处理/,
  /复测|恢复|办结|完结/,
]

export function faultReviewEvents(nodes, workOrder = {}, alarms = []) {
  const source = { ...workOrder.order, ...workOrder.wo }
  const records = nodes.filter(node => node.kind !== 'disposition').map(node => ({
    ...node, at: node.at ?? node.start, core: node.kind === 'qc' && node.outcome === 'fail',
    remark: node.remark || (node.kind === 'process' ? detailRemark(node, workOrder.details) : ''),
  })).sort((left, right) => left.at - right.at)
  const processes = records.filter(node => node.kind === 'process')
  const observed = new Set(processes.map(node => node.at))
  const add = (id, title, rawTime) => {
    const at = toTime(rawTime)
    if (at === null || observed.has(at)) return
    observed.add(at)
    records.push({ id, title, kind: 'process', origin: 'system', tone: 'process', at, start: at, core: true })
  }
  add('created', '工单创建', source.createTime)
  add('closed', '平台办结', source.finishTime || source.completeTime)
  for (const pattern of PROCESS_MILESTONES) {
    const items = processes.filter(node => pattern.test(node.title))
    if (items.length) {
      items[0].core = true
      if (items.length > 1) items.at(-1).core = true
    }
  }
  if (processes.length && !processes.some(node => node.core)) {
    processes[0].core = true
    processes.at(-1).core = true
  }
  const lastFailByCode = new Map()
  for (const node of records) {
    if (node.kind === 'qc' && node.outcome === 'fail') lastFailByCode.set(faultPollutant(node.pollutant), node.at)
  }
  for (const [code, at] of lastFailByCode) {
    const retest = records.find(node => node.kind === 'qc' && node.outcome === 'pass' && node.at >= at
      && faultPollutant(node.pollutant) === code)
    if (retest) retest.core = true
  }
  const seen = new Set()
  for (const [index, alarm] of alarms.entries()) {
    const at = toTime(alarm?.alarmTime || alarm?.time)
    const title = alarm?.alarmContent || alarm?.description || alarm?.alarmName || alarm?.content
    if (at === null || !title) continue
    // 采集到的告警日志里同一条告警常重复出现 2~4 行，同一时刻的同名告警只留一个
    const key = `${at}|${title}`
    if (seen.has(key)) continue
    seen.add(key)
    records.push({ id: `alarm:${index}`, kind: 'alarm', title, at, start: at, core: false })
  }
  return records.sort((left, right) => left.at - right.at)
}

export function faultReviewRange(entry, events, hourData = {}, impacts = []) {
  const start = toTime(entry.window_start)
  const end = toTime(entry.window_end)
  // 建议剔除的区间伸到取证窗口外时，横轴一并盖住它：要核验的边界不能只留在"窗口外"的备注里
  const bounds = impacts.filter(item => item.plot).flatMap(item => [item.start, item.end])
  // 取证窗口缺失或无效时，退到事件与曲线自己的时间跨度
  const series = [hourData.points || [], hourData.comparison_points || [], ...Object.values(hourData.extra_points || {})]
  const timestamps = [...events.map(node => node.at), ...series.flat().map(point => toTime(point?.time))]
    .filter(time => time !== null)
  const times = start !== null && end !== null && end >= start ? [start, end, ...bounds] : [...timestamps, ...bounds]
  if (!times.length) return null
  const first = Math.min(...times)
  const last = Math.max(...times)
  // 只有一个时间点时左右各放宽，图不会因为宽度为零而画不出来
  return timelineRange(first < last ? first : first - 1, first < last ? last : last + 1)
}

export const faultHourAt = time => Math.floor(time / HOUR) * HOUR

// Cluster nearby markers by screen distance, retaining exact times in the cluster.
export function faultEventGroups(events, range, width, minimumGap = 30) {
  const groups = []
  const span = range.end - range.start
  for (const node of events) {
    if (node.at < range.start || node.at > range.end) continue
    const last = groups.at(-1)
    if (last && (node.at - last.nodes.at(-1).at) * Math.max(1, width) / span < minimumGap) {
      last.nodes.push(node)
    } else {
      groups.push({ id: node.id, nodes: [node] })
    }
  }
  return groups.map(group => {
    const lead = group.nodes.find(node => node.tone === 'fail') || group.nodes[0]
    return { ...group, lead, at: lead.at }
  })
}

import { dataImpactLabel, DETAIL_CONTENT_KEYS } from '../../services/jiangsuWorkOrderReviewLabels.js'
import { finiteObservation, normalizeReviewPoints, POLLUTANT_UNIT_OVERRIDES, CHART_COMPARISON_PAIRS } from '../visualization/reviewTimeSeriesData.js'
import { hourlyWeatherPoints } from '../visualization/jiangsuWeatherSeries.js'
import { fmtClock, fmtDay, fmtSpanFull, isDataAnomalyAlarm, timelineRange, toTime } from './jiangsuWorkOrderTimeline.js'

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
    return (codes.length ? codes : ['']).map((pollutant, n) => {
      // 江苏环境监测小时数据是后时标：平台标签 11:00 表示 10:00—11:00 的数据。data_impact 的
      // start/end 按平台标签写（标签 11:00 的时次 = start 11:00、end 12:00），展示（时间轴阴影、
      // 行首时间与弹窗文本）要折回真实时段——左移一小时，与审核员"11 点的数据指 10—11 点"的
      // 口径一致。匹配小时读数仍用标签值
      const shift = granularity === 'hour' && hasInterval ? HOUR : 0
      return {
        id: `${source}:${index}${codes.length > 1 ? `:${n}` : ''}`,
        source, sourceLabel: SOURCE_LABELS[source], pollutant, station, start, end,
        displayStart: start === null ? null : start - shift,
        displayEnd: end === null ? null : end - shift,
        label: dataImpactLabel(item.decision), decision: item.decision, exclusion, hasInterval,
        stationMatches, granularity, localHour: stationMatches && granularity === 'hour',
        plot: Boolean(pollutant && stationMatches && granularity === 'hour' && hasInterval
          && (exclusion || item.decision === 'needs_evidence')),
        uncertain: item.decision === 'needs_evidence',
        basis: item.basis || '', boundarySources: item.boundary_sources || [],
        reasonableness: { pass: '合理', uncertain: '不确定', fail: '不合理' }[item.reasonableness_status],
        reasonablenessBasis: item.reasonableness_basis || '',
        timeText: hasInterval ? fmtSpanFull(start - shift, end - shift) : '',
      }
    })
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
        text: [item.hasInterval ? span(item.displayStart ?? item.start, item.displayEnd ?? item.end) : '', item.label].filter(Boolean).join(' '),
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
// 同类污染物并进同一张图：NO/NO2/NOx 是同一测量链（NOx 分析仪），各占一行会把同一故障拆成
// 多张图。合并时后续指标作为伴随曲线（family 标记，图例不显示「同站互证」），行首结论带上
// 指标前缀，剔除区间条并入主行。
const POLLUTANT_FAMILIES = { NO: 'nox', NO2: 'nox', NOX: 'nox' }
export const faultPollutantFamily = code => {
  const normalized = faultPollutant(code)
  return POLLUTANT_FAMILIES[normalized] || normalized
}

export function faultFamilyTracks(tracks = []) {
  const mains = new Map()
  const merged = []
  for (const track of tracks) {
    const family = faultPollutantFamily(track.code)
    const main = mains.get(family)
    if (!main) {
      const row = {
        ...track,
        companions: [...(track.companions || [])],
        notes: [...(track.notes || [])],
        notesBySource: (track.notesBySource || []).map(group => ({ ...group, notes: [...group.notes] })),
        intervals: [...(track.intervals || [])],
      }
      mains.set(family, row)
      merged.push(row)
      continue
    }
    main.companions.push({ ...track, family: true })
    main.hasData = main.hasData || track.hasData
    main.intervals.push(...(track.intervals || []))
    for (const note of track.notes || []) {
      const extra = { ...note, id: `${note.id}:family`, text: `${track.code} ${note.text}`, title: `${track.code} ${note.title}` }
      main.notes.push(extra)
      let group = main.notesBySource.find(item => item.source === extra.source)
      if (!group) {
        group = { source: extra.source, label: SOURCE_LABELS[extra.source], notes: [] }
        main.notesBySource.push(group)
      }
      group.notes.push(extra)
    }
  }
  // 同族条目并入后仍按「待核的（剔除、补证）排在前」排序，与单指标行一致
  for (const row of merged) {
    row.notes.sort((left, right) => Number(right.flagged) - Number(left.flagged))
    for (const group of row.notesBySource) {
      group.notes.sort((left, right) => Number(right.flagged) - Number(left.flagged))
    }
  }
  return merged
}

export function faultVisibleTracks(tracks) {
  const visible = []
  const skipped = []
  const merged = faultFamilyTracks(tracks)
  for (const [index, track] of merged.entries()) {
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
  // 主行自带的伴随曲线（同族污染物，如 NO 行的 NO2）不能被互证合并覆盖
  const companions = [...(primary.companions || []), ...(merged ? peers : [])]
  return [{ ...topline, companions }, ...rest, ...(merged ? [] : (showPeers ? peers : []))]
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

// 温湿压里并画的三条曲线各用一种颜色（暖色温度、水色湿度、紫色气压），曲线、行首图例与各自
// 纵轴刻度同色。风速线与风向箭头靠形状就能分开，保持中性灰。
const WEATHER_COLORS = { temperature: '#c2563a', humidity: '#2a8ac4', pressure: '#8064c8' }

// 气象按「其他证据」气象时序图的组合方式进时间线：风速+风向箭头一组，温度/湿度/大气压一组。
// companions 交给图组件：风向带 arrow 标记（隐藏 0-1 轴上按风向旋转的箭头）。
// 温湿压三者的单位、量程都不同，不共轴：主曲线占本行左轴，湿度 ownAxis 另占一根左轴、排在
// 左轴外侧（与温度共轴时左轴被 0~100% 的湿度撑开，0~10℃ 的温度会被压成贴底的平线），
// 气压走独立右轴并画成虚线（与另两条实线再拉开一层区分）。axisColor 让纵轴刻度跟曲线同色。
export function faultWeatherTracks(weather = {}, range) {
  const data = (weather.rows || []).map(row => ({ ...row, timePoint: row.timePoint || row.time }))
  const format = time => new Date(time).toISOString()
  const payload = { start: format(range.start), end: format(range.end), data }
  const trackOf = (key, label, unit) => {
    const samples = hourlyWeatherPoints(payload, key).map(([time, raw]) => [time,
      key === 'windDirection' && (raw < 0 || raw > 360) ? null : raw])
    return {
      id: key, label, unit, color: WEATHER_COLORS[key] || '#64748b', intervals: [], weather: true,
      points: samples.map(([time, value]) => ({ time: format(time), value })),
      hasData: samples.some(([, value]) => value !== null), readAt: new Map(samples),
      scatter: key === 'windDirection',
    }
  }
  const groups = []
  const windSpeed = trackOf('windSpeed', '风速', 'm/s')
  if (windSpeed.hasData) {
    const windDirection = trackOf('windDirection', '风向', '°')
    groups.push({ ...windSpeed, id: 'wind', label: '风速与风向',
      companions: windDirection.hasData ? [{ ...windDirection, arrow: true }] : [] })
  }
  const climate = [trackOf('temperature', '温度', '°C'), trackOf('humidity', '湿度', '%'),
    trackOf('pressure', '大气压', 'hPa')].filter(track => track.hasData)
  if (climate.length) {
    const [main, ...rest] = climate
    // 行首标题是组合名：主曲线自己的名称（温度）由图组件像伴随曲线一样列进图例
    groups.push({ ...main, id: 'climate', label: '温湿压', name: main.label, axisColor: main.color,
      companions: rest.map(track => (track.id === 'humidity'
        ? { ...track, ownAxis: true, axisColor: track.color }
        : { ...track, dashed: track.id === 'pressure', axisColor: track.color })) })
  }
  return groups
}

function detailRemark(node, details = []) {
  const row = details.find((item, index) => item && `process:${item.id ?? index}` === node.id)
  return DETAIL_CONTENT_KEYS.map(key => row?.[key]).find(value => typeof value === 'string' && value.trim()) || ''
}

// 流转主干的三类里程碑，命中的是默认显示的核心节点。省平台工单的恢复确认步骤叫"运维单位复核"
const PROCESS_MILESTONES = [
  /发现|报修|故障上报|建单|下发/,
  /接单|维修|维护|处置|处理/,
  /复测|恢复|复核|办结|完结/,
]

function firstText(row, keys) {
  for (const key of keys) {
    const value = row?.[key]
    if (value !== undefined && value !== null && String(value).trim()) return String(value).trim()
  }
  return ''
}

function clampText(text, limit) {
  const value = String(text || '').trim()
  return value.length > limit ? `${value.slice(0, limit - 1)}…` : value
}

// 门禁记录：人员进出站房的物理事实，研判运维人员是否进站的关键证据（姓名来自门禁记录）。
export function faultDoorNodes(doorData) {
  const rows = Array.isArray(doorData?.list) ? doorData.list : (Array.isArray(doorData) ? doorData : [])
  const nodes = []
  rows.forEach((row, index) => {
    if (!row || typeof row !== 'object') return
    const at = toTime(row.eventTime) ?? toTime(row.EventTime) ?? toTime(row.Event_Time)
      ?? toTime(row.swipeTime) ?? toTime(row.openTime) ?? toTime(row.time)
    if (at === null) return
    const person = firstText(row, ['personName', 'PersonName', 'employeeName', 'staffName', 'name', 'Name'])
    const direction = firstText(row, ['direction', 'Direction'])
    const eventType = firstText(row, ['eventType', 'EventType', 'eventName', 'EventName', 'accessType', 'openType'])
    const doorName = firstText(row, ['doorName', 'DoorName', 'deviceName', 'channelName', 'readerName', 'pointName'])
    nodes.push({
      id: `door:${row.eventId || row.event_id || index}`,
      kind: 'door', origin: 'system', at, start: at, core: true, tone: 'process',
      title: [person || '门禁记录', direction || eventType].filter(Boolean).join(' '),
      doorName, eventType, personName: person, who: person,
    })
  })
  return nodes
}

// 安防告警：源库 VDO_Alarm 的人脸抓拍/行为分析记录，带抓拍图片（image_path 或按 alarm_id 现取）。
export function faultVideoNodes(videoData) {
  const rows = Array.isArray(videoData?.list) ? videoData.list : (Array.isArray(videoData) ? videoData : [])
  const nodes = []
  rows.forEach((row, index) => {
    if (!row || typeof row !== 'object') return
    const at = toTime(row.captured_at) ?? toTime(row.alarm_time) ?? toTime(row.time)
    if (at === null) return
    const eventType = String(row.event_type || '').trim()
    const eventTypeLabel = String(row.event_type_label || eventType || '安防告警').trim()
    const cameraName = String(row.camera_name || '').trim()
    const alarmId = row.alarm_id ?? row.id ?? index
    nodes.push({
      id: `video:${alarmId}`,
      kind: 'video', origin: 'system', at, start: at, core: true, tone: 'clue',
      title: clampText([eventTypeLabel, cameraName].filter(Boolean).join(' · ') || '安防告警', 48),
      eventType, eventTypeLabel, cameraName,
      cameraIndexCode: String(row.camera_index_code || '').trim(),
      alarmId,
      imagePath: String(row.image_path || '').trim(),
      imageAvailable: row.image_available === true || Boolean(row.image_path),
      processResult: String(row.process_result || '').trim(),
      processUserName: String(row.process_user_name || '').trim(),
    })
  })
  return nodes
}

export function faultReviewEvents(nodes, workOrder = {}, alarms = [], sources = {}) {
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
    records.push({ id: `alarm:${index}`, kind: 'alarm', title, at, start: at, core: isDataAnomalyAlarm(title) })
  }
  // 门禁/安防告警是运维人员是否实际进站的关键证据，默认显示在事件带上
  records.push(...faultDoorNodes(sources.door), ...faultVideoNodes(sources.video))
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

// ---- AI 梳理 → 事件脉络节点 ------------------------------------------------
//
// 两路信号，结构化优先，都是确定性挂载：
//
// 1. 结构化（输出契约的「事件脉络」节）：LLM 为每个脉络节点写一条解读，key 固定为
//    event_<节点>[@<该节点的时刻>]（fault 故障开始 / created 工单创建 / fix_start 运维填报开始 /
//    fix_end 运维填报结束 / recovered 数据恢复 / retest 复核确认 / closed 平台办结）。同 key 只能
//    一条（后端把带 key 的字段当结果字段，重复即校验失败）；时刻与既有工单节点一致时合并挂载，
//    工单记录里没有的节点按时刻合成新节点，与下方曲线共用同一横轴。
// 2. 文本兜底（存量包没有这一节）：字段名先得认出是哪一步的描述（建单 / 运维填报 / 恢复复测），
//    该步只有一个节点时直接挂；有多个同类节点时用值内时间消歧，分不清就不挂。值里全是
//    时间的数据事实（异常时段、剔除范围）不参与——宁缺毋错。
//
// 挂不上节点的留在 rest，由「AI 解读」弹窗兜底展示，不丢内容。

const NARRATIVE_EVENT = /^event_(fault|created|fix|fix_start|fix_end|recovered|retest|closed)(?:@(.+))?$/
// 工单记录里没有的节点（故障开始/数据恢复取自监测数据判定、运维填报开始取自记录开始时刻）由前端
// 按给定时刻合成，与曲线共用同一横轴；其余节点是工单流转记录，时刻合并挂载
// 平台「故障处理」流转记录是运维填报记录（processSdtTime/processEdtTime 是填报开始/完成时刻，
// 不代表实际到场或维修开始），节点名称统一显示为运维填报。
const NARRATIVE_CHAIN_TITLES = {
  fault: '故障开始', created: '创建工单', fix: '运维填报', fix_start: '运维填报开始',
  fix_end: '运维填报结束', recovered: '数据恢复', retest: '运维审核', closed: '省中心审核',
}
const NARRATIVE_TIME = /(?:(20\d{2})[-/年])?(?:(\d{1,2})[-/月](\d{1,2})[日]?)?\s*(\d{1,2}):(\d{2})(?::(\d{2}))?/g
// 字段名 → 阶段。多个里程碑词都出现时取最后出现的（"处置后恢复"归恢复复测）。
// 建单一类包含工单因何而来（异常表现、申报现象、工单标题）
const NARRATIVE_FIELD_STAGES = [
  { key: 'created', pattern: /创建时间|建单时间|报修时间|派单时间|下单时间|时间线|流程节点|关键时间|流转|工单标题|工单描述|异常表现|故障现象|异常现象|申报现象|申报内容|工单申报/ },
  { key: 'fix', pattern: /处置|维修|维护|抢修|检修|接单|处理|填报|现场(检查|核查)/ },
  { key: 'retest', pattern: /恢复|复测|复核/ },
  { key: 'closed', pattern: /办结|完结|关闭工单/ },
]
// 数据处置（含"O3处置""其他参数处置"这类写法）、处置建议、给人工的后续建议是结论，不是步骤描述
const NARRATIVE_NOT_STEP = /数据.{0,8}处置|处置.{0,6}(数据|结论|建议|意见|核定|申报)|核定处置|处置(建议|结论|意见|核定|申报)|建议处置|处理(建议|意见|结论|方案)|参数处置|因子处置|PM\d[\d._]?处置|(?:SO2|NO2?|NOx|CO|O3)处置|建议|推荐|后续|跟踪|关注/
// 靠节标题外推时，讲标识、对比、气象这类事实的字段不算步骤描述
const NARRATIVE_TOPICAL = /标识|边界|剔除|保留|对比|气象|缺口|结论|同区|污染物|站房|动环|告警|质控|数据|站点|设备/
// 节标题只有在整节只讲这一步时才外推到字段名认不出的字段（"处置""恢复验证"）；
// "处置与恢复""故障事实与处置"这类复合标题不外推
const NARRATIVE_TITLE_STAGES = [
  { key: 'fix', pattern: /^(?:故障|现场|运维)?(?:处置|处理|维修|维护|抢修|检修|填报)(?:过程|记录|经过|动作|情况|说明|内容|措施|结果|时间)?$/ },
  { key: 'retest', pattern: /^(?:数据|故障)?(?:恢复|复测|复核)(?:过程|记录|经过|验证|情况|结果|表现|时间|时点)?$/ },
]
const NARRATIVE_TOLERANCE = 2 * HOUR
const NARRATIVE_AMBIGUOUS = 15 * 60000
// key 时刻与既有节点时刻相差在这个范围内视为同一时刻的抄写变体（毫秒尾数、空格差异），直接合并
const NARRATIVE_SAME_MOMENT = 30 * 1000
const NARRATIVE_IDENTITY = ['work_order_no', 'sop_id']
const narrativeKey = field => String(field?.key || '').trim()

// 字段值里的时间，三种写法：带年份的是绝对时刻；"9月20日 05:00""10-19 17:00" 只有月日，年份取离
// 节点最近的那个；裸时钟跟在前面带日期的时间后面就归到那一天，否则借用节点自己的日期。
function narrativeTimes(text) {
  const times = []
  let dated
  for (const match of String(text || '').matchAll(NARRATIVE_TIME)) {
    const [, year, month, day, hour, minute, second] = match
    const clock = [Number(hour), Number(minute), Number(second || 0)]
    if (clock[0] > 23 || clock[1] > 59 || clock[2] > 59) continue
    if (year) {
      const at = new Date(Number(year), Number(month) - 1, Number(day), ...clock).getTime()
      if (!Number.isFinite(at)) continue
      times.push({ at })
      dated = { month: Number(month), day: Number(day) }
    } else if (month) {
      if (Number(month) > 12 || Number(day) > 31) continue
      times.push(dated = { month: Number(month), day: Number(day), clock })
    } else {
      times.push({ ...dated, clock })
    }
  }
  return times
}

const narrativeDated = time => time.at !== undefined || time.month !== undefined

const narrativeDelta = (time, nodeAt) => {
  if (time.at !== undefined) return Math.abs(time.at - nodeAt)
  let at = nodeAt
  if (time.month !== undefined) {
    const base = new Date(nodeAt).getFullYear()
    at = [base - 1, base, base + 1]
      .map(year => new Date(year, time.month - 1, time.day, ...time.clock).getTime())
      .reduce((nearest, candidate) => Math.abs(candidate - nodeAt) < Math.abs(nearest - nodeAt) ? candidate : nearest)
  }
  const date = new Date(at)
  date.setHours(...time.clock, 0)
  return Math.abs(date.getTime() - nodeAt)
}

function narrativeStage(text, stages) {
  let found = ''
  let offset = -1
  for (const stage of stages) {
    const match = stage.pattern.exec(text)
    if (match && match.index >= offset) {
      found = stage.key
      offset = match.index
    }
  }
  return found
}

// 阶段 → 既有候选节点，里程碑语义与 faultReviewEvents 的 PROCESS_MILESTONES 一致：created / closed 是
// 它补的固定节点，创建时刻与流转记录重合时退到"创建工单"那条记录。省中心审核是审核员自己的
// 环节，AI 研读不到它，不算恢复复测。fault / fix_start 在工单记录里没有对应节点，永远走合成
function narrativeCandidates(stage, processes) {
  if (stage === 'fault' || stage === 'fix_start' || stage === 'recovered') return []
  if (stage === 'created') {
    const created = processes.find(node => node.id === 'created')
      || processes.find(node => node.id !== 'closed' && /创建|建单/.test(node.title))
    return created ? [created] : []
  }
  if (stage === 'closed') return processes.filter(node => node.id === 'closed')
  const pattern = PROCESS_MILESTONES[stage === 'fix' || stage === 'fix_end' ? 1 : 2]
  return processes.filter(node => node.id !== 'created' && node.id !== 'closed' && pattern.test(node.title))
}

// 结构化条目的 key 时间：能直接解析的最好，写法不规范时按字段值里的时间写法再认一次
function narrativeKeyTime(rawTime) {
  const at = toTime(rawTime)
  if (at !== null) return { at }
  return narrativeTimes(rawTime).find(narrativeDated) || null
}

export function faultNarrativeByNode(sections = [], events = []) {
  const processes = events.filter(node => node.kind === 'process')
  const byNode = {}
  const rest = []
  const attach = (node, text) => {
    if (!byNode[node.id]) byNode[node.id] = { title: node.title, text }
    else if (!byNode[node.id].text.includes(text)) byNode[node.id].text += `\n${text}`
  }
  const keep = (title, field) => {
    let group = rest.find(item => item.title === title)
    if (!group) rest.push(group = { title, fields: [] })
    group.fields.push({ label: String(field.label || '').trim(), value: String(field.value).trim() })
  }
  // 工单号 / SOP 编号是身份信息（完整工单里都有），不当地解读挂到节点上
  const live = sections.filter(section => section && Array.isArray(section.fields))
    .map(section => ({ title: section.title, fields: section.fields.filter(field => field
      && String(field.value ?? '').trim() && !NARRATIVE_IDENTITY.includes(narrativeKey(field))) }))
    .filter(section => section.fields.length)

  if (live.some(section => section.fields.some(field => NARRATIVE_EVENT.test(narrativeKey(field))))) {
    // 结构化事件脉络：key 里带时刻的按时刻落位——同一时刻（抄写变体误差内）已有节点直接挂
    // （节点位置仍以工单记录为准）；该阶段有既有节点时挂容差内最近的；工单记录里没有的节点
    // （故障开始、运维填报开始…）按给定时刻合成新节点，与曲线同一横轴。其余区块整体留在 rest
    const chainNodes = []
    for (const section of live) {
      for (const field of section.fields) {
        const [, stage, rawAt] = NARRATIVE_EVENT.exec(narrativeKey(field)) || []
        const text = String(field.value).trim()
        if (!stage) { keep(section.title, field); continue }
        const time = narrativeKeyTime(rawAt)
        if (time) {
          // 同时刻常有 core 固定节点与非 core 流转记录并存（如 工单创建+创建工单）：优先挂
          // core——默认显示的节点上，解读才看得见
          const sameMoment = events
            .filter(node => node.kind !== 'door' && node.kind !== 'video')
            .map(node => ({ node, delta: narrativeDelta(time, node.at) }))
            .sort((left, right) => (left.node.core ? 0 : 1) - (right.node.core ? 0 : 1) || left.delta - right.delta)[0]
          if (sameMoment && sameMoment.delta <= NARRATIVE_SAME_MOMENT) {
            attach(sameMoment.node, text)
            continue
          }
        }
        const candidates = narrativeCandidates(stage, processes)
        const ranked = candidates.map(node => ({ node, delta: time ? narrativeDelta(time, node.at) : 0 }))
          .sort((left, right) => left.delta - right.delta)
        if (ranked[0] && (time ? ranked[0].delta <= NARRATIVE_TOLERANCE : candidates.length === 1)) {
          attach(ranked[0].node, text)
          continue
        }
        if (time) {
          const at = time.at !== undefined ? time.at : null
          if (at !== null) {
            const node = {
              id: `chain:${stage}:${at}`, title: NARRATIVE_CHAIN_TITLES[stage] || stage,
              kind: 'process', origin: 'ai', tone: 'process', at, start: at, core: true, remark: '',
            }
            chainNodes.push(node)
            attach(node, text)
            continue
          }
        }
        keep(section.title, field)
      }
    }
    chainNodes.sort((left, right) => left.at - right.at)
    return { byNode, rest, nodes: chainNodes, structured: true }
  }

  for (const section of live) {
    for (const field of section.fields) {
      const label = String(field.label || '').trim()
      const value = String(field.value).trim()
      const own = NARRATIVE_NOT_STEP.test(label) ? '' : narrativeStage(label, NARRATIVE_FIELD_STAGES)
      const stage = own || (NARRATIVE_NOT_STEP.test(section.title) || NARRATIVE_TOPICAL.test(label) ? ''
        : narrativeStage(section.title, NARRATIVE_TITLE_STAGES))
      const candidates = stage ? narrativeCandidates(stage, processes) : []
      // 同类节点跨天时，没有日期上下文的裸时钟说不清是哪天，不拿来消歧
      const times = narrativeTimes(value)
      const sameDay = candidates.length < 2 || fmtDay(candidates[0].at) === fmtDay(candidates.at(-1).at)
      const usable = sameDay ? times : times.filter(narrativeDated)
      const ranked = candidates.map(node => ({ node, delta: Math.min(...usable.map(time => narrativeDelta(time, node.at)), Infinity) }))
        .sort((left, right) => left.delta - right.delta)
      // 同类节点多个时，值内时间得贴得上且明显更靠近其中一个才算分清
      const settled = candidates.length === 1 || Boolean(ranked[0]) && usable.length > 0 && ranked[0].delta <= NARRATIVE_TOLERANCE
        && (ranked[1].delta > NARRATIVE_TOLERANCE || ranked[1].delta - ranked[0].delta >= NARRATIVE_AMBIGUOUS)
      if (settled) attach(ranked[0].node, !label || value.startsWith(label) ? value : `${label}：${value}`)
      else keep(section.title, field)
    }
  }
  return { byNode, rest, nodes: [], structured: false }
}

// 事件节点的分类图标与色调：不点开浮窗也能认出节点类型。
// kind 同时用作样式钩子（图标与标记的颜色）
export function faultNodeIcon(node = {}) {
  const id = String(node.id || '')
  const title = String(node.title || '')
  if (id.startsWith('chain:fault:')) return { kind: 'fault', icon: '⚡', label: '故障开始' }
  if (id.startsWith('chain:fix_start:')) return { kind: 'fix-start', icon: '🔧', label: '运维填报开始' }
  if (id.startsWith('chain:fix_end:')) return { kind: 'fix-end', icon: '✔', label: '运维填报结束' }
  if (id.startsWith('chain:recovered:')) return { kind: 'recovered', icon: '📈', label: '数据恢复' }
  if (node.kind === 'qc') {
    return node.outcome === 'fail'
      ? { kind: 'qc-fail', icon: '✕', label: '质控不合格' }
      : { kind: 'qc', icon: '✓', label: '质控合格' }
  }
  if (node.kind === 'alarm') return { kind: 'alarm', icon: '⚠', label: '站房/设备告警' }
  if (node.kind === 'door') return { kind: 'door', icon: '🚪', label: '门禁记录' }
  if (node.kind === 'video') return { kind: 'video', icon: '📷', label: '安防告警' }
  if (id === 'closed' || /办结|完结/.test(title)) return { kind: 'closed', icon: '🏁', label: '省中心审核' }
  if (id === 'created' || /创建|建单/.test(title)) return { kind: 'created', icon: '📄', label: '创建工单' }
  if (/复测|恢复|复核/.test(title)) return { kind: 'retest', icon: '🔍', label: '运维审核' }
  return { kind: 'fix', icon: '🛠', label: '运维填报' }
}

// 事件带标题行的图例：脉络节点的图标与简称（与工单流程的节点定义一致；告警/质控在「更多事件」里，不占这行）
export const FAULT_NODE_LEGEND = [
  { kind: 'fault', icon: '⚡', short: '故障开始' },
  { kind: 'created', icon: '📄', short: '创建工单' },
  { kind: 'fix-start', icon: '🔧', short: '运维填报开始' },
  { kind: 'fix-end', icon: '✔', short: '运维填报结束' },
  { kind: 'recovered', icon: '📈', short: '数据恢复' },
  { kind: 'retest', icon: '🔍', short: '运维审核' },
  { kind: 'closed', icon: '🏁', short: '省中心审核' },
  { kind: 'door', icon: '🚪', short: '门禁记录' },
  { kind: 'video', icon: '📷', short: '安防告警' },
]

// 默认聚焦视野：故障开始 → 数据恢复。没有明确故障开始时（如质控跨度不合格单），从第一个
// 不合格质控节点开始；起点缺省时不聚焦，显示全程。前后留边距让两端不贴边，钳制在全程内
export function faultFocusWindow(chainNodes = [], range, events = []) {
  if (!range) return null
  const fault = chainNodes.find(node => node.id.startsWith('chain:fault:'))
  const firstFail = events.filter(node => node.core && node.tone === 'fail').sort((left, right) => left.at - right.at)[0]
  const recovered = chainNodes.find(node => node.id.startsWith('chain:recovered:'))
  const startAnchor = fault?.at ?? firstFail?.at ?? null
  if (startAnchor === null) return null
  let start = startAnchor
  let end = Math.max(recovered?.at ?? range.end, startAnchor)
  const pad = Math.max(HOUR, (end - start) * 0.12)
  start = Math.max(range.start, start - pad)
  end = Math.min(range.end, end + pad)
  return end > start ? { start, end } : null
}

// 合并组领头图标的优先级（键即 faultNodeIcon 的 kind）。屏幕上挨近的节点并成一簇、只画一个图标：
// 先画人要一眼看到的关键时刻与处置（故障开始 → 数据恢复 → 安防告警 → 门禁 → 创建工单/运维填报等工单流转），
// 质控/告警这类「数据怎么偏差」的线索排在后面；点开浮窗仍是这一簇的全部节点。
// 同级取时间最早的：工单流转的几个节点互相同级；表里没有的类型同属最后一级。
// 质控不合格仍先于其余线索（沿用原先的领头规则）。
const FAULT_LEAD_PRIORITY = Object.freeze({
  fault: 0, recovered: 1, video: 2, door: 3,
  created: 4, 'fix-start': 4, 'fix-end': 4, fix: 4, retest: 4, closed: 4,
  'qc-fail': 5,
})

// Cluster nearby markers by screen distance, retaining exact times in the cluster.
// 领头图标按 FAULT_LEAD_PRIORITY 选，组的时刻跟着领头节点走。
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
  const rankOf = node => FAULT_LEAD_PRIORITY[faultNodeIcon(node).kind] ?? 6
  return groups.map(group => {
    const lead = group.nodes.reduce((best, node) => (rankOf(node) < rankOf(best) ? node : best))
    return { ...group, lead, at: lead.at }
  })
}

// 事件带一行的高度：标记 20px 高，行间留 2px
export const MARKER_ROW = 22

// 标记的屏幕宽度估计（判重叠用，留余量）：单个图标按 26px，带条数的按位数加宽
const markerWidth = count => (count > 1 ? 28 + 6 * String(count).length : 26)
const sideRows = (side, maxRows) => Array.from({ length: maxRows }, (_, index) => (side === 'above' ? -index - 1 : index + 1))

// 把合并簇里的关键节点摊开成独立标记，上下错行摆放，不点开就能逐个看到（两条时间线共用）。
// - 簇里的关键节点按类型各出一个标记；同一簇里同类的多条记录（成串的抓拍、门禁）并成一个带条数的标记；
//   其余节点留成簇标记（id 沿用簇的 id）。
// - 标记各自对齐自己的时刻。轴线那一行放得下就放轴线，否则按 sideOf 给的一侧上下错行
//   （above = 系统与数据，画在轴线上方；below = 人在现场与处置，画在下方），本侧 maxRows 行放不下再借另一侧，
//   都放不下的关键节点并进簇标记。行内按屏幕距离判重叠，相邻簇的标记也算。
// rankOf：全部节点的领头优先级（越小越靠前）；keyOf：关键节点返回其类型，其余返回假值。
export function spreadEventMarkers(groups, range, { rankOf, keyOf, sideOf, width, maxRows = 3, gap = 4 } = {}) {
  const plotWidth = Math.max(1, width)
  const span = range.end - range.start
  const xOf = at => (at - range.start) / span * plotWidth
  const occupied = new Map()
  const free = (row, left, right) => !(occupied.get(row) || []).some(([start, end]) => left < end + gap && start - gap < right)
  const take = (row, left, right) => occupied.set(row, [...(occupied.get(row) || []), [left, right]])
  const pick = nodes => nodes.reduce((best, node) => (rankOf(node) < rankOf(best) ? node : best))
  const list = []
  let above = 0
  let below = 0
  // cluster 记下标记出自哪一簇：同簇的关键节点在同一处，内容浮窗按簇分行（见 layoutCallouts）
  const place = (marker, cluster, forced = false) => {
    const { lead, nodes } = marker
    const x = xOf(lead.at)
    const half = markerWidth(nodes.length) / 2
    const other = sideOf(lead) === 'above' ? 'below' : 'above'
    const rows = [0, ...sideRows(sideOf(lead), maxRows), ...sideRows(other, maxRows)]
    const row = forced ? 0 : rows.find(candidate => free(candidate, x - half, x + half))
    if (row === undefined) return false
    take(row, x - half, x + half)
    list.push({ ...marker, at: lead.at, row, cluster })
    if (row < 0) above = Math.max(above, -row)
    if (row > 0) below = Math.max(below, row)
    return true
  }
  for (const group of groups) {
    const byKind = new Map()
    const rest = []
    for (const node of group.nodes) {
      const kind = keyOf(node)
      if (!kind) rest.push(node)
      else byKind.set(kind, [...(byKind.get(kind) || []), node])
    }
    // 单个节点的标记沿用节点自己的 id；同类合并的关键标记用带类型的 id，簇标记沿用簇的 id
    const keys = [...byKind].map(([kind, nodes]) => ({
      id: nodes.length === 1 ? nodes[0].id : `key:${kind}:${group.id}`, kind, nodes, lead: pick(nodes),
    })).sort((left, right) => rankOf(left.lead) - rankOf(right.lead) || left.lead.at - right.lead.at)
    const spill = []
    for (const marker of keys) if (!place(marker, group.id)) spill.push(...marker.nodes)
    const others = [...rest, ...spill]
    if (others.length) {
      // 簇标记：单个节点沿用节点 id；多个节点用带前缀的 id，避免和簇里单独成标记的关键节点重号
      const cluster = { id: others.length === 1 ? others[0].id : `rest:${group.id}`, nodes: others, lead: pick(others) }
      if (!place(cluster, group.id)) place(cluster, group.id, true)
    }
  }
  // 外层的标记先画：内层的盖住它们连回轴线的细线
  list.sort((left, right) => left.at - right.at || Math.abs(right.row) - Math.abs(left.row))
  return { list, above, below }
}

// 摊开成独立标记的关键节点类型；线索类（质控、告警）留在簇标记里
const FAULT_KEY_KINDS = new Set(['fault', 'recovered', 'video', 'door', 'created', 'fix-start', 'fix-end', 'fix', 'retest', 'closed'])
// 人在现场与处置画在轴线下方；数据（故障开始/数据恢复）与线索在上方
const FAULT_BELOW_KINDS = new Set(['video', 'door', 'created', 'fix-start', 'fix-end', 'fix', 'retest', 'closed'])

// 故障工单时间线的事件带标记：先按屏幕距离并簇，再把簇里的关键节点摊开（见 spreadEventMarkers）。
export function faultEventMarkers(events, range, width) {
  const kindOf = node => faultNodeIcon(node).kind
  return spreadEventMarkers(faultEventGroups(events, range, width), range, {
    rankOf: node => FAULT_LEAD_PRIORITY[kindOf(node)] ?? 6,
    keyOf: node => (FAULT_KEY_KINDS.has(kindOf(node)) ? kindOf(node) : null),
    sideOf: node => (FAULT_BELOW_KINDS.has(kindOf(node)) ? 'below' : 'above'),
    width,
  })
}

// 节点显示名与工单流程的节点定义一致：创建工单 / 运维审核 / 省中心审核；
// 平台「故障处理」步骤是运维填报记录，不是实际处置起止，显示为运维填报
export const FAULT_CHAIN_TITLES = Object.freeze({
  created: '创建工单', retest: '运维审核', closed: '省中心审核',
  'fix-start': '运维填报开始', 'fix-end': '运维填报结束',
})
export function faultDisplayTitle(node) {
  if (node.kind === 'process' && /^故障处理/.test(String(node.title || ''))) return '运维填报'
  return FAULT_CHAIN_TITLES[faultNodeIcon(node).kind] || node.title
}

// ---- 关键节点的内容浮窗（两条时间线共用） ----
//
// 标记只给类型；关键节点的文字/图片内容另外用浮窗直接摊在标记带的外侧，用连线连到自己的标记，
// 不用逐个点开。同一处的多个关键节点上下各占一行（lane）同时显示。
// - 浮窗跟着自己的标记走同一侧（标记在轴线上方，浮窗也在上方），连线从标记外沿连到浮窗近端；
// - 同一处（同簇同侧）的卡片优先在同一层横向错开，确有需要再占更外一层；排位同时给本簇
//   后续节点的连线预留通道，不能为了少占一行而让连线穿过别的浮窗；
// - 优先选择不增加事件带总高度、横向偏移更小的位置（每侧最多 4 行）；都放满的节点不出浮窗（见 dropped）。

// 浮窗与标记带、浮窗与浮窗之间的留白
export const CALLOUT_GAP = 10
// 两条浮窗的标记横向相距不超过这个数算同一列：可以上下叠放、共用一条竖直的连线
export const COLUMN_TOLERANCE = 10
// 文字浮窗 200px 宽、抓拍浮窗 150px 宽（含内边距与色条）；正文 12px 字，汉字 12px、西文约 6.5px 一个，最多两行
export const CALLOUT_TEXT_WIDTH = 200
export const CALLOUT_IMAGE_WIDTH = 150
const CALLOUT_IMAGE_HEIGHT = 62

// 浮窗的尺寸（与组件样式里的内边距、行高一致，布局按它排行高）
export function calloutSize({ text = '', image = null } = {}) {
  const width = image ? CALLOUT_IMAGE_WIDTH : CALLOUT_TEXT_WIDTH
  const textWidth = [...String(text)].reduce((sum, char) => sum + (char.charCodeAt(0) > 0x7f ? 12 : 6.5), 0)
  const lines = text ? Math.min(2, Math.max(1, Math.ceil(textWidth / (width - 20)))) : 0
  return { width, height: 12 + 16 + (image ? CALLOUT_IMAGE_HEIGHT + 2 : 0) + (text ? lines * 16 + 2 : 0) }
}

// 成串的门禁/抓拍在浮窗上的文字：一条带条数，单条给地点/相机
export function recordCalloutText(kind, lead, count) {
  if (kind === 'video') return count > 1 ? '点开看全部抓拍' : lead.cameraName
  return count > 1 ? `等 ${count} 条门禁记录` : (lead.doorName || lead.eventType || '')
}

// 门禁浮窗的标题：节点标题是「人员 进出方向或事件类型」，事件类型多是平台代码（如 acs.eventType.xxx），
// 留给弹窗逐条看，浮窗标题只留人与方向
export function doorCalloutTitle(node) {
  const type = String(node?.eventType || '')
  const title = String(node?.title || '')
  return type && title.endsWith(` ${type}`) ? title.slice(0, -type.length - 1) : title
}

// 关键节点浮窗的布局：callouts 按时间排好，每条带 { id, at, row, side, cluster, width, height }
//（row/side/cluster 取自它的标记）。返回 { list, above, below, axisTop, height, dropped }：每条浮窗带
// left/top 与连线的两端（from 标记外沿、to 浮窗近端），axisTop 是轴线那一行离轨道顶端的距离，
// dropped 是几行都放满、没出浮窗的节点 id。
//
// 连线不穿卡：最里一层的卡片可以横向侧让（连线是斜线，只经过没有卡片的标记带）；外层的连线要穿过里面
// 几层，正对标记、路上只有同一列的卡片时走竖线（叠在前的卡片挡在前面，线画在卡片底下），否则从各层
// 卡片之间的空隙里绕过去（points 是折线的折点）。检查对所有已排好的卡片做，不分簇。
export function layoutCallouts(callouts, { range, width, aboveRows = 0, belowRows = 0, maxLanes = 4, gap = CALLOUT_GAP } = {}) {
  const plotWidth = Math.max(1, width)
  const axisTop = aboveRows * MARKER_ROW
  const base = { list: [], above: 0, below: 0, axisTop, height: axisTop + MARKER_ROW - 2 + belowRows * MARKER_ROW, dropped: [] }
  const items = (Array.isArray(callouts) ? callouts : []).filter(item => item && item.width > 0)
  if (!items.length || !range) return base
  const span = range.end - range.start
  if (!(span > 0)) return base
  const clamp = (center, boxWidth) => Math.min(Math.max(center, boxWidth / 2), plotWidth - boxWidth / 2)
  const inside = (center, boxWidth) => center - boxWidth / 2 >= -0.5 && center + boxWidth / 2 <= plotWidth + 0.5
  const occupied = new Map()
  const free = (slot, left, right) => !(occupied.get(slot) || []).some(([start, end]) => left < end + gap && start - gap < right)
  const take = (slot, left, right) => occupied.set(slot, [...(occupied.get(slot) || []), [left, right]])
  const batches = new Map()
  for (const item of items) {
    item.anchor = ((item.markerAt ?? item.at) - range.start) / span * plotWidth
    batches.set(item.cluster, [...(batches.get(item.cluster) || []), item])
  }
  const covers = (left, right, x) => x >= left - 2 && x <= right + 2
  // 标记横向相距不超过这个数的浮窗算同一列：上下叠放，连线从叠在前的卡片后面经过
  const sameColumn = (a, b) => Math.abs(a - b) <= COLUMN_TOLERANCE
  const keyOf = (side, lane) => `${side}:${lane}`
  const boxOf = item => [item.center - item.width / 2, item.center + item.width / 2]
  // 已排好的浮窗不分簇：别的簇的卡片同样不能压到它的连线，它的连线也不能穿到别的簇的卡片后面
  const placed = []
  // 外层浮窗的连线在里面各层的穿越点（竖线在标记处，绕行时在卡片之间的空隙），之后排的卡片要让开
  const crossings = new Map()
  const blockedAt = (side, lane, x) => (occupied.get(keyOf(side, lane)) || [])
    .some(([start, end]) => x >= start - 2.5 && x <= end + 2.5)
  const takenAt = (side, lane, x) => (crossings.get(keyOf(side, lane)) || []).some(point => Math.abs(point - x) < 3)
  // 某一层里离 x 最近、放得下一条线又没被别的连线占住的穿越点：先看 x 自己，再看卡片之间空隙的中点
  // 和卡片外侧离边缘 5px 的地方
  const crossingNear = (side, lane, x) => {
    const usable = point => point >= 2 && point <= plotWidth - 2 && !blockedAt(side, lane, point) && !takenAt(side, lane, point)
    if (usable(x)) return x
    const intervals = [...(occupied.get(keyOf(side, lane)) || [])].sort((a, b) => a[0] - b[0])
    const options = [5, plotWidth - 5]
    intervals.forEach(([start, end], index) => {
      const edge = index ? intervals[index - 1][1] : 0
      if (start - edge >= 5) options.push((edge + start) / 2)
      options.push(start - 5, end + 5)
    })
    return options.filter(usable).sort((a, b) => Math.abs(a - x) - Math.abs(b - x))[0] ?? null
  }
  const laneHeights = new Map()
  for (const batch of batches.values()) {
    // 同簇里标记靠里的先排、同时刻按时间先后
    batch.sort((left, right) => Math.abs(left.row) - Math.abs(right.row) || left.at - right.at)
    for (const item of batch) {
      const boxWidth = item.width
      const preferred = item.side === 'below' ? 'below' : 'above'
      const own = clamp(item.anchor, boxWidth)
      const centers = [own]
      // 不只让开贴邻的一点位置：同一行还能往更左右排，就不必无谓增加一层。
      for (let distance = 24; distance <= plotWidth + boxWidth; distance += 24) {
        for (const center of [clamp(item.anchor - distance, boxWidth), clamp(item.anchor + distance, boxWidth)]) {
          if (!centers.includes(center)) centers.push(center)
        }
      }
      const candidates = []
      for (const side of [preferred]) {
        for (let lane = 1; lane <= maxLanes; lane++) {
          const laneCenters = [...centers]
          // 已占区间的两边也要作为候选，否则网格步长会漏掉刚好放得下的窄空档。
          for (const [start, end] of occupied.get(`${side}:${lane}`) || []) {
            laneCenters.push(start - gap - boxWidth / 2, end + gap + boxWidth / 2)
          }
          for (const center of laneCenters) {
            const left = center - boxWidth / 2
            const right = center + boxWidth / 2
            if (!inside(center, boxWidth) || !free(`${side}:${lane}`, left, right)) continue
            const toX = Math.min(Math.max(item.anchor, left + 8), right - 8)
            // 最里一层的连线只经过没有卡片的标记带，怎么走都行。外层的连线要穿过里面几层：正对标记、
            // 路上只有同一列的卡片时走竖线（从叠在前的卡片后面经过）；否则从各层卡片之间的空隙里绕过去，
            // cross 记下每一层的穿越点
            let cross = null
            if (lane > 1) {
              const straightDown = toX === item.anchor && placed.every(otherItem => otherItem.side !== side
                || otherItem.lane >= lane || !covers(...boxOf(otherItem), item.anchor)
                || sameColumn(otherItem.anchor, item.anchor))
              if (!straightDown) {
                cross = []
                let x = toX
                for (let inner = lane - 1; inner >= 1 && x !== null; inner -= 1) {
                  x = crossingNear(side, inner, x)
                  cross[inner] = x
                }
                if (x === null) continue
              }
            }
            // 卡片不能压到已排好外层浮窗的连线通道（同一列的竖线从卡片后面经过是上下叠放）
            const crossed = placed.some(otherItem => {
              if (otherItem.side !== side || otherItem.lane <= lane) return false
              const x = otherItem.cross ? otherItem.cross[lane] : otherItem.anchor
              return x != null && covers(left, right, x)
                && !(otherItem.cross == null && sameColumn(otherItem.anchor, item.anchor))
            })
            if (crossed) continue
            const addedHeight = Math.max(0, item.height - (laneHeights.get(`${side}:${lane}`) || 0))
            // 绕行多走的横向距离
            const detour = cross ? Math.abs(item.anchor - cross[1])
              + cross.slice(2).reduce((sum, x, index) => sum + Math.abs(x - cross[index + 1]), 0)
              + Math.abs(cross[lane - 1] - toX) : 0
            // 竖直叠在同一列卡片后面：一个位置有多个关键节点时的排法，多出一层不算亏
            const stacked = lane > 1 && !cross && placed.some(otherItem => otherItem.side === side
              && otherItem.lane < lane && sameColumn(otherItem.anchor, item.anchor)
              && covers(...boxOf(otherItem), item.anchor))
            candidates.push({
              side, lane, center, cross,
              // 同一层里横向错开比绕行省；侧让得太远（约一个卡片宽）就不如叠到同一列后面
              cost: addedHeight * (stacked ? 1 : 100) + lane * 20 + (Math.abs(center - item.anchor) + detour) / 3,
            })
          }
        }
      }
      candidates.sort((left, right) => left.cost - right.cost)
      const best = candidates[0]
      if (!best) {
        // 几行都放满就不出这一条浮窗（硬塞会压到别的浮窗）：它的标记仍在，点开照常看全部
        item.dropped = true
        continue
      }
      Object.assign(item, best)
      take(`${item.side}:${item.lane}`, item.center - boxWidth / 2, item.center + boxWidth / 2)
      laneHeights.set(`${item.side}:${item.lane}`, Math.max(laneHeights.get(`${item.side}:${item.lane}`) || 0, item.height))
      for (let inner = 1; inner < item.lane; inner += 1) {
        crossings.set(keyOf(item.side, inner), [...(crossings.get(keyOf(item.side, inner)) || []), item.cross ? item.cross[inner] : item.anchor])
      }
      placed.push(item)
    }
  }
  // 行高取该行最高的浮窗：上方从标记带顶端向上叠、贴底；下方从标记带底端向下叠、贴顶
  //（轴线那一行的节点，连线要穿过上下各标记行，浮窗排在整条标记带的外侧）
  let above = 0
  let below = 0
  for (const item of items) {
    if (item.dropped) continue
    const slot = `${item.side}:${item.lane}`
    laneHeights.set(slot, Math.max(laneHeights.get(slot) || 0, item.height))
    if (item.side === 'above') above = Math.max(above, item.lane)
    else below = Math.max(below, item.lane)
  }
  const laneHeight = slot => laneHeights.get(slot) || 0
  const laneTop = new Map()
  let cursor = axisTop - aboveRows * MARKER_ROW
  for (let lane = 1; lane <= above; lane++) {
    cursor -= gap + laneHeight(`above:${lane}`)
    laneTop.set(`above:${lane}`, cursor)
  }
  const top = cursor
  cursor = axisTop + MARKER_ROW - 2 + belowRows * MARKER_ROW
  for (let lane = 1; lane <= below; lane++) {
    cursor += gap
    laneTop.set(`below:${lane}`, cursor)
    cursor += laneHeight(`below:${lane}`)
  }
  const kept = items.filter(item => !item.dropped)
  const list = kept.map(item => {
    const slot = `${item.side}:${item.lane}`
    const y = item.side === 'above' ? laneTop.get(slot) + laneHeight(slot) - item.height : laneTop.get(slot)
    const left = item.center - item.width / 2
    const right = item.center + item.width / 2
    // 连线从标记的外沿出发：上方标记的顶边、下方标记的底边；第 0 行贴轴线那一行的上/下沿。
    // 落在浮窗近端上离标记最近的一点（两端各留 8px）：正对的浮窗是竖线，侧让的浮窗是短斜线
    const edge = item.side === 'above'
      ? (item.row < 0 ? item.row * MARKER_ROW : 0)
      : (item.row > 0 ? item.row * MARKER_ROW + MARKER_ROW - 2 : MARKER_ROW - 2)
    const fromX = Math.min(Math.max(item.anchor, 0), plotWidth)
    const fromY = axisTop + edge - top
    const toX = Math.min(Math.max(item.anchor, left + 8), right - 8)
    const toY = (item.side === 'above' ? y + item.height : y) - top
    // 连线的折点：竖线、最里一层的斜线直接连到浮窗近端；绕行的先斜着穿过标记带到第 1 层近端的穿越点，
    // 竖直穿过这一层，再沿两层之间的留白走到下一层的穿越点，最后接进浮窗近端
    const points = [[fromX, fromY]]
    for (let inner = 1; item.cross && inner < item.lane; inner += 1) {
      const innerSlot = `${item.side}:${inner}`
      const innerTop = laneTop.get(innerSlot)
      const [near, far] = item.side === 'above'
        ? [innerTop + laneHeight(innerSlot), innerTop]
        : [innerTop, innerTop + laneHeight(innerSlot)]
      points.push([item.cross[inner], near - top], [item.cross[inner], far - top])
    }
    points.push([toX, toY])
    return {
      ...item,
      left,
      top: y - top,
      fromX, fromY, toX, toY, points,
    }
  })
  return {
    list, above, below, axisTop: axisTop - top, height: cursor - top,
    dropped: items.filter(item => item.dropped).map(item => item.id),
  }
}

// 时序证据浮窗的条目：groupOf(node) 返回分组键（如 'clue:仪器状态超上下限报警'、'video'）或假值；
// 同键两条以上折成一组（kind 为 `<前缀>Group`），其余节点各自一条，顺序按首次出现的位置
export function foldNodes(nodes = [], groupOf = null) {
  const list = Array.isArray(nodes) ? nodes : []
  const byKey = new Map()
  for (const node of list) {
    const key = node ? groupOf?.(node) : null
    if (key) byKey.set(key, [...(byKey.get(key) || []), node])
  }
  const grouped = new Map([...byKey].filter(([, rows]) => rows.length > 1))
  const emitted = new Set()
  const items = []
  for (const node of list) {
    if (!node) continue
    const key = groupOf?.(node)
    const rows = key ? grouped.get(key) : null
    if (!rows) {
      items.push({ kind: 'node', key: node.id, node })
      continue
    }
    if (emitted.has(key)) continue
    emitted.add(key)
    // 键形如 `<前缀>:<类型>`（类型可空、可含冒号）
    const cut = key.indexOf(':')
    const prefix = cut < 0 ? key : key.slice(0, cut)
    const type = cut < 0 ? '' : key.slice(cut + 1)
    items.push({
      kind: `${prefix}Group`, key: `${prefix === 'clue' ? 'clues' : `${prefix}s`}:${type ? `${type}:` : ''}${rows[0].id}`,
      type, nodes: rows,
    })
  }
  return items
}

// 成串的安防抓拍折叠成一组（固定弹窗里展开后才逐条加载图片）
export const videoGroupOf = node => (node?.kind === 'video' ? 'video' : null)
export function faultPopupItems(nodes = [], pinned = false) {
  return pinned ? foldNodes(nodes, videoGroupOf) : (Array.isArray(nodes) ? nodes : []).map(node => ({ kind: 'node', key: node.id, node }))
}

// 故障工单时间线的关键节点浮窗：摊开的每个关键标记各出一条，并进簇标记的关键节点按类型各出一条
//（连线从簇标记出发）。文字给 AI 解读，其次节点备注；抓拍带首条图片。
export function faultEventCallouts(markers, range, width, narrative = {}) {
  const callouts = []
  const rankOf = node => FAULT_LEAD_PRIORITY[faultNodeIcon(node).kind] ?? 6
  const pick = nodes => nodes.reduce((best, node) => (rankOf(node) < rankOf(best) ? node : best))
  const sideOfKind = kind => (FAULT_BELOW_KINDS.has(kind) ? 'below' : 'above')
  const push = (kind, nodes, marker) => {
    const lead = pick(nodes)
    const count = nodes.length
    const image = kind === 'video' && lead.imageAvailable ? lead : null
    const text = kind === 'video' || kind === 'door'
      ? recordCalloutText(kind, lead, count)
      : narrative[lead.id]?.text || lead.remark || ''
    callouts.push({
      id: `callout:${marker.kind ? '' : `${kind}:`}${marker.id}`, kind, nodes, lead, count, image, text,
      title: kind === 'video' ? lead.eventTypeLabel || '安防告警'
        : kind === 'door' ? doorCalloutTitle(lead) : faultDisplayTitle(lead),
      at: lead.at, markerAt: marker.at, row: marker.row,
      side: marker.row < 0 ? 'above' : marker.row > 0 ? 'below' : sideOfKind(kind),
      cluster: marker.cluster || marker.id, ...calloutSize({ text, image }),
    })
  }
  for (const marker of markers.list) {
    if (marker.kind) {
      if (FAULT_KEY_KINDS.has(marker.kind)) push(marker.kind, marker.nodes, marker)
      continue
    }
    const byKind = new Map()
    for (const node of marker.nodes) {
      const kind = faultNodeIcon(node).kind
      if (FAULT_KEY_KINDS.has(kind)) byKind.set(kind, [...(byKind.get(kind) || []), node])
    }
    for (const [kind, nodes] of byKind) push(kind, nodes, marker)
  }
  callouts.sort((left, right) => left.at - right.at)
  return layoutCallouts(callouts, { range, width, aboveRows: markers.above, belowRows: markers.below })
}

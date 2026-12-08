// 智能事件研判的横向时间线：把事件生命周期里带时间的事实整理成节点，排进与工单审核
// 同一套时间线带（JiangsuTimelineBand.vue）。只做整理，不依赖 Vue，数据由调用方注入。
//
// 节点分两侧：轴上方是系统与数据（线索告警、AI 研判轮次、质控记录、仪器状态、数据处置区间），
// 轴下方是人的处置（运维工单、门禁进出、派单/反馈等操作）。每个节点都带确定的起止时间；
// 没有时间的信息不进时间线。
//
// 轴范围取事件所在自然日（跨日时顺延到事件结束），与下方小时曲线共用横轴。事件发生当晚的
// 派单、次日反馈这类窗口外的节点收进两端的固定列，卡上写日期。

import { dataImpactLabel } from '../../services/jiangsuWorkOrderReviewLabels.js'
import { eventAlarmRows } from './jiangsuEventAlarms.js'
import {
  DAY, IMPACT_TONES, TIMELINE_SIDES, qcOutcome, timelineRange, toTime,
} from './jiangsuWorkOrderTimeline.js'

export const SMART_EVENT_SIDE = TIMELINE_SIDES

export const SMART_EVENT_KIND_LABELS = Object.freeze({
  clue: '线索告警', judgment: 'AI 研判', qc: '质控记录', instrument: '仪器状态',
  disposition: '数据处置', compliance: '运维工单', door: '门禁记录', operation: '处置操作',
})

// 处置操作的动作 → 时间线与节点面板上的名称（与面板 OPERATION_ACTION_LABELS 同源，防漂移放这里）
export const OPERATION_ACTION_LABELS = Object.freeze({
  dispatch_order: '派单处置',
  platform_dispatch: '平台工单创建',
  platform_order_sync: '平台工单流转',
  event_feedback: '事件反馈',
  archive_event: '事件归档',
  confirm_ai_judgment: '人工确认研判',
  save_ai_judgment_draft: '保存确认草稿',
})
export const operationActionLabel = action => OPERATION_ACTION_LABELS[action] || action || '事件操作'

const byStart = (left, right) => left.start - right.start || (left.end ?? left.start) - (right.end ?? right.start)

// 线索行标题：告警内容通常以「站点名，YYYY年MM月DD日 HH时」开头，剥掉后剩下的才是事件本身
// （「PM2.5小时值1μg/m3，小时值 ＜3μg/m3，且持续2小时」）。剥不出来就退回告警类型。
export function clueTitle(row) {
  const content = String(row?.content || '').trim()
  const stripped = content
    .replace(/^.*\d{4}年\d{1,2}月\d{1,2}日\s*\d{1,2}[时点]\s*/, '')
    .replace(/^[，,、\s]+/, '')
    .trim()
  return stripped || String(row?.type || '').trim() || '告警线索'
}

const clampText = (value, limit = 120) => {
  const text = String(value ?? '').trim()
  return text.length > limit ? `${text.slice(0, limit)}…` : text
}

// 事件证据里的全部线索行（平台告警 + 线索标签，已按 id 去重），带原始线索标签供节点面板展开。
const clueRows = event => eventAlarmRows(event).map(row => {
  const tag = (event?.clue_tags || []).find(item =>
    String(item?.clue_id || item?.tag_id) === String(row.key))
  return { ...row, tag }
})

// 系统与人的全部带时间事实 → 时间线节点。
export function buildSmartEventNodes({ event, review, evidencePackage } = {}) {
  const nodes = []

  for (const row of clueRows(event)) {
    const start = toTime(row.time)
    if (start === null) continue
    const end = toTime(row.tag?.tag_end_time)
    nodes.push({
      id: `clue:${row.key}`,
      kind: 'clue',
      side: TIMELINE_SIDES.SYSTEM,
      origin: 'system',
      start,
      end: end != null && end > start ? end : null,
      at: start,
      title: clueTitle(row),
      type: row.type,
      content: row.content,
      source: row.tag?.tag_source || '',
      category: row.tag?.tag_category || '',
      tone: 'clue',
    })
  }

  // 研判轮次：历史轮 + 当前轮（ai_judgment 就是最新一轮的结论）
  const rounds = [
    ...(event?.judgment_history || []),
    ...(event?.ai_judgment?.final_response
      ? [{ round: (event?.judgment_history || []).length + 1, ...event.ai_judgment }]
      : []),
  ]
  rounds.forEach((round, index) => {
    const at = toTime(round.completed_at) ?? toTime(round.archived_at) ?? toTime(round.updated_at)
    if (at === null) return
    nodes.push({
      id: `judgment:${round.round ?? index}`,
      kind: 'judgment',
      side: TIMELINE_SIDES.SYSTEM,
      origin: 'ai',
      start: at,
      end: null,
      at,
      title: `第 ${round.round ?? index + 1} 轮研判`,
      response: round.final_response || '',
      tone: 'judge',
    })
  })

  // 质控记录：证据包只保留严重告警类型，出现在时间线上即需要解释的质控事实
  const qcRows = evidencePackage?.sources?.qc_history?.data
  ;(Array.isArray(qcRows) ? qcRows : []).forEach((row, index) => {
    if (!row || typeof row !== 'object') return
    const start = toTime(row.createTime) ?? toTime(row.Create_Time) ?? toTime(row.startTime)
    if (start === null) return
    const outcome = qcOutcome(row.result)
    nodes.push({
      id: `qc:${index}`,
      kind: 'qc',
      side: TIMELINE_SIDES.SYSTEM,
      origin: 'system',
      start,
      end: null,
      at: start,
      title: String(row.missionName || '质控任务').trim(),
      resultText: String(row.result || '').trim() || '结果未知',
      station: String(row.stationName || '').trim(),
      outcome,
      tone: outcome,
    })
  })

  // 仪器状态：新包为按参数的投影（first_t~last_t），旧包为逐行记录
  const instrumentData = evidencePackage?.sources?.instrument_status?.data
  const instrumentRows = Array.isArray(instrumentData?.series) ? instrumentData.series
    : (Array.isArray(instrumentData) ? instrumentData : [])
  instrumentRows.forEach((row, index) => {
    if (!row || typeof row !== 'object') return
    const start = toTime(row.first_t) ?? toTime(row.timePoint) ?? toTime(row.time)
    if (start === null) return
    const end = toTime(row.last_t)
    const pollutant = String(row.p || row.pollutantName || '').trim()
    const param = String(row.param || row.statusName || '').trim()
    nodes.push({
      id: `instrument:${index}`,
      kind: 'instrument',
      side: TIMELINE_SIDES.SYSTEM,
      origin: 'system',
      start,
      end: end != null && end > start ? end : null,
      at: start,
      title: [pollutant, param].filter(Boolean).join(' · ') || '仪器状态异常',
      abnormal: Array.isArray(row.abnormal) ? row.abnormal : [],
      unit: row.unit || '',
      tone: 'uncertain',
    })
  })

  // 数据处置区间：人工/AI 对数据有效性的核定，与工单审核同一套语义
  ;(review?.data_impact || []).forEach((impact, index) => {
    if (!impact || typeof impact !== 'object') return
    const start = toTime(impact.start)
    if (start === null) return
    const end = toTime(impact.end)
    const decision = String(impact.decision || '').toLowerCase()
    const tone = IMPACT_TONES[decision]
    if (!tone) return
    const pollutant = String(impact.pollutant || '').trim()
    nodes.push({
      id: `impact:${index}`,
      kind: 'disposition',
      side: TIMELINE_SIDES.SYSTEM,
      origin: 'ai',
      start,
      end: end != null && end > start ? end : null,
      at: start,
      title: [pollutant, dataImpactLabel(decision)].filter(Boolean).join(' '),
      pollutant,
      decision,
      tone,
      impact,
    })
  })

  // 运维工单（合规检索）：同站点同日已有的人工处置，用于解释异常线索
  const complianceRows = evidencePackage?.sources?.compliance?.data
  ;(Array.isArray(complianceRows) ? complianceRows : []).forEach((row, index) => {
    if (!row || typeof row !== 'object') return
    const start = toTime(row.createTime) ?? toTime(row.Create_Time)
    if (start === null) return
    nodes.push({
      id: `compliance:${row.workingOrderCode || index}`,
      kind: 'compliance',
      side: TIMELINE_SIDES.PEOPLE,
      origin: 'system',
      start,
      end: null,
      at: start,
      title: clampText(row.orderTitle || row.orderType || '运维工单', 24),
      orderType: String(row.orderType || '').trim(),
      orderCode: String(row.workingOrderCode || '').trim(),
      orderStatus: String(row.orderStatus || '').trim(),
      who: String(row.handler || '').trim(),
      tone: 'process',
    })
  })

  // 门禁记录：人员进出站房的物理事实，研判「人员进入采样区」类线索的关键证据
  const doorData = evidencePackage?.sources?.door?.data
  const doorRows = Array.isArray(doorData?.list) ? doorData.list : (Array.isArray(doorData) ? doorData : [])
  doorRows.forEach((row, index) => {
    if (!row || typeof row !== 'object') return
    const start = toTime(row.eventTime) ?? toTime(row.Event_Time) ?? toTime(row.time)
    if (start === null) return
    const person = String(row.personName || '').trim()
    const direction = String(row.direction || '').trim()
    nodes.push({
      id: `door:${index}`,
      kind: 'door',
      side: TIMELINE_SIDES.PEOPLE,
      origin: 'system',
      start,
      end: null,
      at: start,
      title: [person || '人员', direction || row.eventType].filter(Boolean).join(' '),
      doorName: String(row.doorName || '').trim(),
      eventType: String(row.eventType || '').trim(),
      tone: 'process',
    })
  })

  // 处置操作：派单、平台工单流转、反馈、人工确认等（含操作人与平台回执详情）
  ;(event?.operation_records || []).forEach((record, index) => {
    if (!record || typeof record !== 'object') return
    const at = toTime(record.created_at)
    if (at === null) return
    nodes.push({
      id: `operation:${record.operation_id || index}`,
      kind: 'operation',
      side: TIMELINE_SIDES.PEOPLE,
      origin: 'system',
      start: at,
      end: null,
      at,
      title: operationActionLabel(record.action),
      action: record.action || '',
      summary: String(record.summary || '').trim(),
      who: String(record.actor?.username || '').trim(),
      details: record.details && typeof record.details === 'object' ? record.details : {},
      tone: 'process',
    })
  })

  return nodes.sort(byStart)
}

// 时间线与小时曲线共用的时间范围：事件所在自然日（00:00 起）；事件跨日时顺延到结束时刻。
// 事件时间缺失时退到节点的时间跨度（timelineRange 的兜底）。
export function smartEventRange(event, nodes = []) {
  const base = toTime(event?.event_start_time)
    ?? toTime(event?.latest_occurrence_time)
    ?? nodes.find(node => node.kind === 'clue')?.start
    ?? null
  let start = null
  let end = null
  if (base !== null) {
    const day = new Date(base)
    day.setHours(0, 0, 0, 0)
    start = day.getTime()
    end = start + DAY
    const finish = toTime(event?.event_end_time) ?? toTime(event?.latest_occurrence_time)
    if (finish !== null && finish > end) end = finish
  }
  return timelineRange(start, end, nodes)
}

// 事件窗口（起止时间），小时曲线画成蓝色浅底；没有起止时间时不画。
export function smartEventWindow(event) {
  const start = toTime(event?.event_start_time)
  const end = toTime(event?.event_end_time) ?? toTime(event?.latest_occurrence_time)
  if (start === null) return null
  return { start, end: end != null && end > start ? end : start }
}

// ---- 小时曲线与时刻切片的数据整理 ----

export const POLLUTANT_KEYS = Object.freeze([
  { key: 'pM10', code: 'PM10', unit: 'μg/m³' },
  { key: 'pM2_5', code: 'PM2.5', unit: 'μg/m³' },
  { key: 'sO2', code: 'SO2', unit: 'μg/m³' },
  { key: 'nO2', code: 'NO2', unit: 'μg/m³' },
  { key: 'o3', code: 'O3', unit: 'μg/m³' },
  { key: 'co', code: 'CO', unit: 'mg/m³' },
])
const pollByKey = Object.fromEntries(POLLUTANT_KEYS.map(item => [item.key, item]))
const pollByCode = Object.fromEntries(POLLUTANT_KEYS.map(item => [item.code.toUpperCase(), item]))

export const pollutantMeta = key => pollByKey[key] || null
export const pollutantByCode = code => pollByCode[String(code || '').toUpperCase()] || null

// 记录行取污染物值：平台记录的键大小写不定，缺测用 -99/-9999 这类负数填充，统一过滤
// （浓度不会是负数，≤ -99 一律视为缺测）。
export function recordPollutant(row, key) {
  if (!row) return null
  for (const candidate of [key, key.toUpperCase(), key.toLowerCase()]) {
    const raw = row[candidate]
    if (raw != null && raw !== '') {
      const value = Number(raw)
      return Number.isFinite(value) && value > -99 ? value : null
    }
  }
  return null
}

// 事件的目标污染物：证据包采集策略指认的优先，其次从告警内容/事件名里认。
export function targetPollutant(event, evidencePackage) {
  const policy = evidencePackage?.collection_policy?.instrument_target_pollutants
  const fromPolicy = Array.isArray(policy) ? policy.find(item => pollByCode[String(item).toUpperCase()]) : null
  if (fromPolicy) return pollByCode[String(fromPolicy).toUpperCase()]
  const text = `${event?.alarm_content || ''} ${event?.event_name || ''} ${event?.ai_diagnosis_note || ''}`
  const hit = text.toUpperCase().match(/PM2\.5|PM10|SO2|NO2|O3|CO/)
  if (hit) return pollByCode[hit[0]]
  return null
}

const hourKey = time => Math.floor(time / 3600000)

const rowsToPoints = (rows, key) => (rows || [])
  .map(row => {
    const parsed = toTime(row?.timePoint) ?? toTime(row?.time)
    if (parsed === null) return null
    return { time: parsed, value: recordPollutant(row, key) }
  })
  .filter(Boolean)
  .sort((left, right) => left.time - right.time)

// 本站小时序列（供时刻切片与区间事实；缺测点保留 null）
export function stationHourly(hourlyRecords, key) {
  return rowsToPoints(hourlyRecords, key)
}

// 曲线用的点：JiangsuTimelineHourChart 走共享的 normalizeReviewPoints（time 是字符串），
// 数组里的毫秒时刻转成 ISO 串，解析回同一毫秒值，横轴与时间线带保持一致。
export function chartPoints(points) {
  return (points || []).map(point => ({ time: new Date(point.time).toISOString(), value: point.value }))
}

// 同区周边均值序列：片区对比记录里非目标站点的逐小时均值（目标站自己是 stationHourly）
export function nearbyHourly(comparisonRecords, key, targetCode) {
  const byHour = new Map()
  for (const row of comparisonRecords || []) {
    const code = String(row?.stationCode || row?.code || '')
    if (!code || code === String(targetCode || '')) continue
    const parsed = toTime(row?.timePoint)
    if (parsed === null) continue
    const value = recordPollutant(row, key)
    if (value === null) continue
    const bucket = byHour.get(hourKey(parsed)) || { time: parsed, sum: 0, count: 0 }
    bucket.sum += value
    bucket.count += 1
    bucket.time = parsed
    byHour.set(hourKey(parsed), bucket)
  }
  return [...byHour.values()]
    .map(bucket => ({ time: bucket.time, value: bucket.sum / bucket.count }))
    .sort((left, right) => left.time - right.time)
}

const numberText = value => {
  const number = Number(value)
  if (!Number.isFinite(number)) return String(value ?? '').trim()
  return String(Math.round(number * 1000) / 1000)
}

const rowAtHour = (rows, time) => {
  const key = hourKey(time)
  return (rows || []).find(row => {
    const parsed = toTime(row?.timePoint) ?? toTime(row?.time)
    return parsed !== null && hourKey(parsed) === key
  })
}

// 时刻切片：目标污染物「本站 / 同区均值」一行主数据 + 城市气象一行背景数据。
export function smartEventSlice(time, { hourlyRecords, comparisonRecords, weatherRecords, pollutant, targetCode } = {}) {
  const slice = []
  const meta = pollutant ? pollByKey[pollutant] : null
  if (meta) {
    const station = rowAtHour(hourlyRecords, time)
    const stationValue = station ? recordPollutant(station, meta.key) : null
    slice.push({
      key: 'station',
      label: `本站 ${meta.code}`,
      value: stationValue == null ? '缺测' : `${numberText(stationValue)} ${meta.unit}`,
      missing: stationValue == null,
    })
    const near = rowAtHour(nearbyHourly(comparisonRecords, meta.key, targetCode), time)
    if (near) {
      const diff = stationValue != null ? stationValue - near.value : null
      slice.push({
        key: 'nearby',
        label: '同区均值',
        value: `${numberText(near.value)} ${meta.unit}${diff == null ? '' : `（本站 ${diff > 0 ? '+' : ''}${numberText(diff)}）`}`,
      })
    }
  }
  const weather = rowAtHour(weatherRecords, time)
  if (weather) {
    const parts = [
      weather.windSpeed != null && weather.windSpeed !== '' ? `风速 ${numberText(weather.windSpeed)} m/s` : '',
      weather.windDirection != null && weather.windDirection !== '' ? `风向 ${numberText(weather.windDirection)}°` : '',
      weather.temperature != null && weather.temperature !== '' ? `${numberText(weather.temperature)} ℃` : '',
      weather.humidity != null && weather.humidity !== '' ? `湿度 ${numberText(weather.humidity)}%` : '',
      weather.pressure != null && weather.pressure !== '' ? `${numberText(weather.pressure)} hPa` : '',
    ].filter(Boolean)
    if (parts.length) slice.push({ key: 'weather', label: '城市气象', value: parts.join(' · '), secondary: true })
  }
  return slice
}

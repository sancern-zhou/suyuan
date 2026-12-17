// 故障工单审核的横向时间线：把证据包里带时间的系统事实整理成节点，再排成"卡片列"。
// 只做整理与排布，不依赖 Vue，证据数据由调用方注入（JiangsuWorkOrderReviewCenterPanel.vue）。
//
// 时间线的范围取取证窗口，与下方小时曲线共用横轴。节点分两侧：轴上方是系统与数据（质控、
// 剔除与待补证区间），轴下方是人的处置（工单节点）。取证窗口之外的事件收进两端的固定列，
// 不按时间比例定位——曲线没有那段时间的数据，定位了也无法上下对应。

import { columnLabel, dataImpactLabel } from '../../services/jiangsuWorkOrderReviewLabels.js'

export const TIMELINE_SIDES = Object.freeze({ SYSTEM: 'system', PEOPLE: 'people' })
export const TIMELINE_SIDE_LABELS = Object.freeze({ system: '系统与数据', people: '人的处置' })
export const TIMELINE_ORDER = Object.freeze([TIMELINE_SIDES.SYSTEM, TIMELINE_SIDES.PEOPLE])

export const NODE_KIND_LABELS = Object.freeze({ process: '工单节点', qc: '质控任务', disposition: '数据处置' })
export const NODE_ORIGIN_LABELS = Object.freeze({ system: '系统记录', ai: 'AI 核定', declared: '工单自述' })

const HOUR = 3600000
export const DAY = 24 * HOUR
const MINUTE = 60000

const pad = value => String(value).padStart(2, '0')

// 证据包里的时间是 "YYYY-MM-DD HH:mm:ss"（无时区，按本地时间）或带时区的 ISO 串，统一成毫秒。
export function toTime(value) {
  if (value === null || value === undefined || value === '') return null
  if (typeof value === 'number') return Number.isFinite(value) ? value : null
  const text = String(value).trim()
  if (!text) return null
  const parsed = Date.parse(text.includes('T') ? text : text.replace(' ', 'T'))
  return Number.isFinite(parsed) ? parsed : null
}

export function fmtClock(time) {
  const date = new Date(time)
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`
}

export function fmtDay(time) {
  const date = new Date(time)
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
}

export function fmtDayClock(time) {
  return `${fmtDay(time)} ${fmtClock(time)}`
}

// 时刻或时段：同时同日只写时刻，跨日带上日期。
export function fmtSpan(start, end) {
  if (end == null || end === start) return fmtClock(start)
  return fmtDay(start) === fmtDay(end)
    ? `${fmtClock(start)}~${fmtClock(end)}`
    : `${fmtDayClock(start)} ~ ${fmtDayClock(end)}`
}

// 带日期的时段：节点面板、悬停提示这类离开时间轴也读得懂的地方用。
export function fmtSpanFull(start, end) {
  if (end == null || end === start) return fmtDayClock(start)
  return `${fmtDayClock(start)} ~ ${fmtDay(start) === fmtDay(end) ? '' : `${fmtDay(end)} `}${fmtClock(end)}`
}

// 悬停提示里说明一个节点的时间：窗口内只写时刻；起点或终点落在取证窗口外的带上日期，
// 否则一个 20 天前就开始的保留区间会读成"窗口内某天的 17:00"。
export function fmtNodeWhen(node, range) {
  const end = node.end ?? node.start
  const start = node.start < range.start ? fmtDayClock(node.start) : fmtClock(node.start)
  if (end === node.start) return start
  return `${start}~${end > range.end ? fmtDayClock(end) : fmtClock(end)}`
}

export function fmtDuration(ms) {
  if (!(ms >= MINUTE)) return ''
  const minutes = Math.round(ms / MINUTE)
  if (minutes < 60) return `${minutes} 分钟`
  const hours = minutes / 60
  return `${Number.isInteger(hours) ? hours : hours.toFixed(1)} 小时`
}

// 时间线与小时曲线共用的时间范围：取证窗口。窗口缺失或无效时退到节点的时间跨度。
export function timelineRange(windowStart, windowEnd, nodes = []) {
  let start = toTime(windowStart)
  let end = toTime(windowEnd)
  if (start === null || end === null || end <= start) {
    const times = nodes.flatMap(node => [node.start, node.end]).filter(time => time != null)
    if (!times.length) {
      end = Date.now()
      start = end - DAY
    } else {
      start = Math.min(...times)
      end = Math.max(...times)
    }
  }
  if (end - start < HOUR) {
    const middle = (start + end) / 2
    start = middle - HOUR / 2
    end = middle + HOUR / 2
  }
  return { start, end }
}

// 注意顺序：先判"不合格"再判"合格"，"不合格"含"合格"子串。
const QC_FAIL_PATTERN = /不合格|异常|超(?:控制|警告)限|fail|ng/i
const QC_PASS_PATTERN = /合格|pass|normal|success/i

export function qcOutcome(result) {
  const text = String(result || '').trim()
  if (!text) return 'unknown'
  if (QC_FAIL_PATTERN.test(text)) return 'fail'
  if (QC_PASS_PATTERN.test(text)) return 'pass'
  return 'unknown'
}

// 与数据异常强关联的告警：监测设备离线、质控不合格、工控机异常重启、污染物浓度突变/异常、
// 采样流量异常等。工单审核与智能事件的时间线共用这套判定，命中后按关键节点默认展示。
const DATA_ANOMALY_ALARM_PATTERNS = [
  /离线/,
  /不合格|不校准|超差/,
  /重启/,
  /污染物浓度(?:值)?(?:突变|异常)/,
  /监测数据异常/,
  /采样流量|样气流量|流量标准差/,
]

export function isDataAnomalyAlarm(text) {
  const value = String(text || '').trim()
  return Boolean(value) && DATA_ANOMALY_ALARM_PATTERNS.some(pattern => pattern.test(value))
}

// 数据处置的审核决策 → 时间线上的着色；智能事件研判复用同一套语义。
export const IMPACT_TONES = Object.freeze({
  exclude: 'exclude', partial_exclude: 'exclude', needs_evidence: 'uncertain',
  keep: 'keep', missing_no_delete: 'missing',
})

const byStart = (left, right) => left.start - right.start || (left.end ?? left.start) - (right.end ?? right.start)

// 系统事实 → 时间线节点。三类：工单流程节点（人的处置）、质控任务与数据处置区间（系统与数据）。
// 每个节点都带确定的起止时间；没有时间的信息不进时间线。
export function buildTimelineNodes({ workOrder, qcTasks, dataImpacts } = {}) {
  const nodes = []

  ;(workOrder?.details || []).forEach((row, index) => {
    if (!row || typeof row !== 'object') return
    const at = toTime(row.processTimeStr) ?? toTime(row.processEdtTime) ?? toTime(row.processSdtTime)
    if (at === null) return
    const from = toTime(row.processSdtTime) ?? at
    const to = toTime(row.processEdtTime) ?? at
    nodes.push({
      id: `process:${row.id ?? index}`,
      kind: 'process',
      side: TIMELINE_SIDES.PEOPLE,
      origin: 'system',
      start: Math.min(from, to, at),
      end: Math.max(from, to, at),
      at,
      title: String(row.processStepName || '').trim() || '工单节点',
      who: String(row.processUserName || '').trim(),
      step: String(row.processStep || '').trim(),
      remark: String(row.submitRemark || '').trim(),
      tone: 'process',
    })
  })

  ;(qcTasks || []).forEach((task, index) => {
    if (!task || typeof task !== 'object') return
    const detailTask = task.detail?.task || {}
    const start = toTime(task.sStart) ?? toTime(task.rStart) ?? toTime(detailTask.start_time)
    if (start === null) return
    const end = toTime(task.sEnd) ?? toTime(detailTask.end_time)
    const outcome = qcOutcome(task.qc_result)
    nodes.push({
      id: `qc:${task.rId || index}`,
      kind: 'qc',
      side: TIMELINE_SIDES.SYSTEM,
      origin: 'system',
      start,
      end: end != null && end > start ? end : null,
      at: start,
      title: task.qcType || detailTask.task_type_name || '质控任务',
      pollutant: task.poll || detailTask.poll || '',
      outcome,
      resultText: { pass: '合格', fail: '不合格' }[outcome] || task.task_status_label || String(task.qc_result || '').trim() || '结果未知',
      tone: outcome,
      // 原始任务（证据包里的质控记录），节点面板据此展开步骤与曲线
      task,
    })
  })

  ;(dataImpacts || []).forEach((impact, index) => {
    if (!impact || typeof impact !== 'object') return
    const start = toTime(impact.start)
    if (start === null) return
    const end = toTime(impact.end)
    const decision = String(impact.decision || '').toLowerCase()
    const tone = IMPACT_TONES[decision]
    // 不适用没有可核验的时间含义；没有区间且不是剔除类的处置留在结论条里，不上时间线。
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
      // 原始的数据处置项（依据、边界来源、合理性），节点面板据此展示
      impact,
    })
  })

  return nodes.sort(byStart)
}

// 行的显示优先级：选中 > 需要人看一眼的（剔除、待补证、不合格）> 工单节点 > 其余发生过的事件 > 保留区间。
function rowRank(node, selectedId) {
  if (node.id === selectedId) return 0
  if (['exclude', 'uncertain', 'fail'].includes(node.tone)) return 1
  if (node.kind === 'process') return 2
  // 保留区间说的是"这段时间数据有效"，是背景状态而不是发生过的事件，排在确实发生过的质控任务之后
  return node.tone === 'keep' ? 4 : 3
}

// 行里怎么写时间：时刻写时刻；时段写"从几点开始"——时段本身在轴上画成横条，完整范围放在
// 悬停提示与节点面板里。跨过取证窗口两端的时段只写窗口内的那一端："至 09:59"＝此前一直
// 如此，"17:00 起"＝此后一直如此，起点或终点在窗口外，只写时刻会读成窗口内那一天。
function rowTimeText(node, range) {
  const end = node.end ?? node.start
  if (end === node.start) return fmtClock(node.start)
  const crossesStart = node.start < range.start
  const crossesEnd = end > range.end
  if (crossesStart && crossesEnd) return '全程'
  if (crossesStart) return `至 ${fmtClock(end)}`
  if (crossesEnd) return `${fmtClock(node.start)} 起`
  return fmtClock(node.start)
}

// 窗口外的事件带上日期，窗口内的日期看轴上的日界线。
const nodeRow = (node, range, offwindow = false, selectedId = null) => ({
  id: node.id,
  title: node.title,
  tone: node.tone,
  selected: node.id === selectedId,
  offwindow,
  timeText: offwindow ? fmtDayClock(node.start) : rowTimeText(node, range),
  spanText: fmtSpan(node.start, node.end),
})

// 排布：同一侧里时间上靠近（落在一个卡片宽度内）的节点归入一列，列内按时间逐行堆叠。
// 同侧相邻列的卡片框相撞时并入邻列，只增加行数、不另起一层。行数超过 maxRows 时只留
// 优先级高的行，其余折叠（选中的行一定可见）。maxRows 可以给一个数，或按侧给 { system, people }。
export function layoutTimeline(nodes, range, options = {}) {
  const width = Math.max(0, Number(options.width) || 0)
  const cardWidth = Math.max(80, Math.min(Number(options.cardWidth) || 140, width))
  const gap = options.gap ?? 8
  const maxRowsOption = options.maxRows
  const maxRowsOf = side => {
    if (maxRowsOption === null || maxRowsOption === undefined) return 4
    const value = typeof maxRowsOption === 'number' ? maxRowsOption : maxRowsOption[side]
    return Math.max(1, Number(value) || 1)
  }
  const selectedId = options.selectedId ?? null
  const toX = time => ((time - range.start) / (range.end - range.start)) * width
  const clamp = x => Math.min(width, Math.max(0, x))
  // 窗口外的行要写日期（"11-08 15:34"），比只写时刻宽：含这类行的卡片加宽一档
  const widthOf = column => (column.nodes.some(node => node.offwindow) ? Math.min(width, cardWidth + 20) : cardWidth)
  // 轨道还没量出宽度（首帧）时不排布，组件等量到宽度再渲染。
  if (width <= 0) return { range, width, cardWidth, toX, markers: [], columns: [], ready: false }

  const inside = { system: [], people: [] }
  const outside = { before: { system: [], people: [] }, after: { system: [], people: [] } }
  for (const node of nodes) {
    const side = node.side === TIMELINE_SIDES.PEOPLE ? TIMELINE_SIDES.PEOPLE : TIMELINE_SIDES.SYSTEM
    const end = node.end ?? node.start
    if (node.start > range.end) outside.after[side].push(node)
    else if (end < range.start) outside.before[side].push(node)
    else inside[side].push(node)
  }

  const slotOf = column => {
    const card = widthOf(column)
    if (column.pinned === 'before') return { left: 0, right: card }
    if (column.pinned === 'after') return { left: width - card, right: width }
    const centre = Math.min(width - card / 2, Math.max(card / 2, (column.x0 + column.x1) / 2))
    return { left: centre - card / 2, right: centre + card / 2 }
  }

  const columns = []
  const markers = []
  for (const side of TIMELINE_ORDER) {
    const maxRows = maxRowsOf(side)
    const built = []
    let current = null
    for (const node of inside[side].slice().sort(byStart)) {
      const x = clamp(toX(node.start))
      const xEnd = clamp(toX(node.end ?? node.start))
      markers.push({ node, x, xEnd })
      // 列的位置只看各节点的起始时刻：时段向右延伸成横条，卡片跟着"事情从几点开始"走。
      if (!current || x - current.x0 > cardWidth) {
        current = { side, pinned: null, x0: x, x1: x, nodes: [] }
        built.push(current)
      }
      current.nodes.push(node)
      current.x1 = Math.max(current.x1, x)
    }
    for (const pinned of ['before', 'after']) {
      const list = outside[pinned][side]
      if (!list.length) continue
      const column = {
        side, pinned,
        x0: pinned === 'before' ? 0 : width,
        x1: pinned === 'before' ? 0 : width,
        nodes: list.slice().sort(byStart).map(node => ({ ...node, offwindow: true })),
      }
      if (pinned === 'before') built.unshift(column)
      else built.push(column)
    }

    // 相撞时并入"按时间定位的那一列"，固定列里的窗口外事件作为带日期的行跟在后面。
    const merged = []
    for (const column of built) {
      column.slot = slotOf(column)
      const previous = merged.at(-1)
      if (!previous || column.slot.left >= previous.slot.right + gap) {
        merged.push(column)
        continue
      }
      const [regular, pinned] = previous.pinned && !column.pinned ? [column, previous] : [previous, column]
      if (regular.pinned) {
        // 两侧只剩固定列（没有窗口内事件）且轨道窄到放不下两张卡：合成一张，留在各自原来的那一端。
        regular.nodes.push(...pinned.nodes)
        regular.slot = { left: Math.min(regular.slot.left, pinned.slot.left), right: Math.max(regular.slot.right, pinned.slot.right) }
        merged[merged.length - 1] = regular
        continue
      }
      regular.nodes.push(...pinned.nodes)
      regular.x1 = Math.max(regular.x1, pinned.x1)
      regular.slot = slotOf(regular)
      merged[merged.length - 1] = regular
    }

    for (const column of merged) {
      const own = column.nodes.filter(node => !node.offwindow)
      const start = Math.min(...column.nodes.map(node => node.start))
      const end = Math.max(...column.nodes.map(node => node.end ?? node.start))
      const ordered = column.nodes.slice().sort(byStart)
      const kept = ordered
        .slice()
        .sort((left, right) => rowRank(left, selectedId) - rowRank(right, selectedId) || byStart(left, right))
        .slice(0, maxRows)
      const rows = ordered.filter(node => kept.includes(node)).map(node => nodeRow(node, range, node.offwindow, selectedId))
      const anchorSource = own.length ? own : column.nodes
      // 列在轴上的时刻与位置只看窗口内的部分：伸进窗口的长时段夹到窗口边上（否则一个 20 天的
      // 保留区间会把列拉到窗口外）；卡片落在这些起始时刻的中点，引导线接到同一处。
      const starts = anchorSource.map(node => Math.max(range.start, Math.min(range.end, node.start)))
      const anchor = clamp(toX((Math.min(...starts) + Math.max(...starts)) / 2))
      const anchorX = column.pinned === 'before' ? 0 : column.pinned === 'after' ? width : anchor
      columns.push({
        key: `${column.side}:${column.pinned || 'in'}:${start}`,
        side: column.side,
        pinned: column.pinned,
        left: column.slot.left,
        width: widthOf(column),
        anchorX,
        time: Math.min(...starts),
        start,
        end,
        rows,
        // 展开后的全部行（同样按时间排）
        allRows: ordered.map(node => nodeRow(node, range, node.offwindow, selectedId)),
        folded: ordered.length - rows.length,
        label: column.pinned === 'before' ? '窗口前' : column.pinned === 'after' ? '窗口后' : fmtDay(Math.min(...starts)),
      })
    }
  }
  return { range, width, cardWidth, toX, markers, columns, ready: true }
}

// 轴刻度：间隔按"每小时几像素"选，保证标签放得下；整日（0 点）的刻度另作日界线。
export function timelineTicks(range, width) {
  const perHour = width / ((range.end - range.start) / HOUR)
  const stepHours = perHour >= 14 ? 6 : perHour >= 7 ? 12 : 24
  const ticks = []
  const first = new Date(range.start)
  first.setHours(0, 0, 0, 0)
  for (let time = first.getTime(), guard = 0; time <= range.end && guard < 400; time += stepHours * HOUR, guard += 1) {
    if (time < range.start) continue
    ticks.push({ time, day: new Date(time).getHours() === 0 })
  }
  return ticks
}

// 进入工单时默认选中的节点：先看要核验的剔除或待补证区间，再看现场处置节点。
export function pickDefaultNode(nodes) {
  if (!nodes?.length) return null
  const sorted = nodes.slice().sort(byStart)
  return sorted.find(node => node.tone === 'exclude')
    || sorted.find(node => node.tone === 'uncertain')
    || sorted.find(node => node.step === 'FaultProcess')
    || sorted.find(node => node.kind === 'process')
    || sorted[0]
}

// 选中节点后，5 分钟曲线看到的时间范围：时段取整段并各留半小时，时刻取前后各一两小时。
export function nodeFocus(node) {
  const start = node.start
  const end = node.end ?? start
  if (end - start >= 10 * MINUTE) return { start: start - HOUR / 2, end: end + HOUR / 2 }
  const padMs = node.kind === 'qc' ? HOUR : 2 * HOUR
  return { start: start - padMs, end: start + padMs }
}

const hourKey = time => Math.floor(time / HOUR)

function hourRows(rows, time, timeKeys) {
  const key = hourKey(time)
  return (rows || []).filter(row => {
    const parsed = timeKeys.map(name => toTime(row?.[name])).find(value => value !== null)
    return parsed !== undefined && hourKey(parsed) === key
  })
}

function numberText(value) {
  const number = Number(value)
  if (!Number.isFinite(number)) return String(value ?? '').trim()
  return String(Math.round(number * 1000) / 1000)
}

// 时刻切片：某一小时各路数据各取一行值，点选节点（或点曲线上的时刻）后给出。
// 没有数据的那一路不占位。
export function buildTimeSlice(time, { points, unit, band, weather, env, fiveMinute, pollutant } = {}) {
  const slice = []
  const station = hourRows(points || [], time, ['time'])[0]
  if (station) {
    const value = station.value
    slice.push({ key: 'station', label: '本站小时值', value: value == null ? '缺测' : `${numberText(value)} ${unit || ''}`.trim(), missing: value == null })
  }
  const bandRow = hourRows(band || [], time, ['time'])[0]
  if (bandRow) {
    slice.push({
      key: 'band', label: '同区省控站',
      value: bandRow.min == null || bandRow.max == null ? '无数据'
        : Number(bandRow.min) === Number(bandRow.max) ? `${numberText(bandRow.min)} ${unit || ''}`.trim()
          : `${numberText(bandRow.min)}~${numberText(bandRow.max)}（中位 ${numberText(bandRow.median)}）${unit || ''}`.trim(),
    })
  }
  const weatherRow = hourRows(weather || [], time, ['timePoint', 'time'])[0]
  if (weatherRow) {
    const parts = [
      weatherRow.windSpeed != null && weatherRow.windSpeed !== '' ? `风速 ${numberText(weatherRow.windSpeed)} m/s` : '',
      weatherRow.windDirection != null && weatherRow.windDirection !== '' ? `风向 ${numberText(weatherRow.windDirection)}°` : '',
      weatherRow.temperature != null && weatherRow.temperature !== '' ? `${numberText(weatherRow.temperature)} ℃` : '',
      weatherRow.humidity != null && weatherRow.humidity !== '' ? `湿度 ${numberText(weatherRow.humidity)}%` : '',
      weatherRow.pressure != null && weatherRow.pressure !== '' ? `${numberText(weatherRow.pressure)} hPa` : '',
      weatherRow.rain != null && weatherRow.rain !== '' ? `降水 ${numberText(weatherRow.rain)}` : '',
    ].filter(Boolean)
    if (parts.length) slice.push({ key: 'weather', label: '城市气象', value: parts.join(' · '), secondary: true })
  }
  // 动环有两种存法：宽表（一行多个指标）和长表（一行一个指标）。最多取 4 个：这一行要与气象
  // 挤在时刻切片的第二行里，取多了会把切片撑成三行，小屏上挤占曲线的高度。
  const ENV_LIMIT = 4
  const envRows = hourRows(env || [], time, ['timePoint', 'timepoint', 'time'])
  const PREFERRED = ['StationTemp', 'StationHum', 'SampleFlow', 'PipeTemp', 'PipeHum', 'SmokeState']
  const envParts = []
  for (const key of PREFERRED) {
    const value = envRows.map(row => row?.[key]).find(item => item != null && item !== '')
    if (value !== undefined) envParts.push(`${columnLabel(key) || key} ${numberText(value)}`)
    if (envParts.length >= ENV_LIMIT) break
  }
  if (!envParts.length) {
    for (const row of envRows) {
      const code = String(row?.pollutantCode || row?.code || '').trim()
      const value = row?.monvalue ?? row?.monValue
      if (code && value != null && value !== '' && envParts.length < ENV_LIMIT) envParts.push(`${columnLabel(code) || code} ${numberText(value)}`)
    }
  }
  if (envParts.length) slice.push({ key: 'env', label: '站房动环', value: envParts.join(' · '), secondary: true })
  // 5 分钟：工单目标污染物没有分钟数据时（如 PM2.5）取包里的第一个污染物，并在标签里注明。
  const pointsByPollutant = fiveMinute?.points_by_pollutant || {}
  const code = String(pollutant || '').toUpperCase()
  const minuteCode = pointsByPollutant[code] ? code : Object.keys(pointsByPollutant)[0]
  const key = hourKey(time)
  const inHour = (pointsByPollutant[minuteCode] || []).filter(point => {
    const parsed = toTime(point?.time)
    return parsed !== null && hourKey(parsed) === key
  })
  if (inHour.length) {
    const flagged = inHour.filter(point => point.flag).length
    slice.push({
      key: 'minute',
      label: `5 分钟原始${minuteCode && minuteCode !== code ? `（${minuteCode}）` : ''}`,
      value: `${inHour.length} 个点${flagged ? `，含质控标识 ${flagged}` : ''}`,
      secondary: true,
    })
  }
  return slice
}

// 一段时间内的小时值事实：点数、缺测、峰值与谷值（给出时刻），供处置节点与总览使用。
export function hourlyFacts(points, start, end, unit = '') {
  const within = (points || []).filter(point => {
    const time = toTime(point?.time)
    return time !== null && time >= start && time <= end
  })
  const values = within
    // 平台缺测用空值表示，不能让 Number(null) 的 0 混进统计。
    .map(point => ({ time: toTime(point.time), value: [null, undefined, ''].includes(point.value) ? Number.NaN : Number(point.value) }))
    .filter(point => Number.isFinite(point.value))
  const facts = { count: within.length, missing: within.length - values.length, unit }
  if (!values.length) return facts
  const peak = values.reduce((top, point) => (point.value > top.value ? point : top), values[0])
  const low = values.reduce((bottom, point) => (point.value < bottom.value ? point : bottom), values[0])
  return {
    ...facts,
    peak: { value: peak.value, time: peak.time },
    low: { value: low.value, time: low.time },
    mean: values.reduce((sum, point) => sum + point.value, 0) / values.length,
  }
}

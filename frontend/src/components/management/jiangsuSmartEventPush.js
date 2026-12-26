import {
  buildSmartEventNodes, smartEventChainEvents, smartEventNarrative, smartEventNodeIcon,
  smartEventReviewRange, smartEventEvidenceWindow, smartEventTargetCodes, smartEventTracks,
} from './jiangsuSmartEventTimeline.js'

// 微信截图专用投影：只输出静态、可公开的事件摘要，不携带附件、媒体或身份信息。
const EMPTY_SET = new Set()
const MAX_GROUPS = 12
const HOUR = 3600000
const CLUE_MERGE_WINDOW = HOUR
const SECURITY_MERGE_WINDOW = HOUR

const BUNDLE_WINDOW = 2 * 60 * 1000
const GAP_SPAN = 30 * 60 * 1000

const SECURITY_TEXT = /门禁|安防|抓拍|人脸|视频|进出站|进站|离站|到场|人员进入|人员到场|摄像头|照片|图像|图片|监控/i
const PRIVATE_CLAUSE = /(?:https?:\/\/|data:|www\.|[\w./\\-]+\.(?:png|jpe?g|webp|gif|bmp)\b|抓拍|人脸|照片|图片|截图|画面|摄像头|视频监控|监控画面|身份证|手机号|联系方式|微信号|车牌|门禁|安防告警|安防记录|进出站|进站|入站|离站|到场|进入站房|人员进入|人员到场)/i
const POLLUTANT_TOKEN = /PM2\.5|PM10|SO2|NO2|O3|CO/gi
const THRESHOLD_NUMBER = /((?:上限|下限|限值|阈值|标准值?|超过?|高于|低于|[<>≤≥＜＞])\s*)(\d+(?:\.\d+)?)/g

export function stamp(time) {
  const d = new Date(time)
  if (!Number.isFinite(d.getTime())) return ''
  const [month, day, hour, minute] = [d.getMonth() + 1, d.getDate(), d.getHours(), d.getMinutes()]
    .map(n => String(n).padStart(2, '0'))
  return month + '/' + day + ' ' + hour + ':' + minute
}

const compact = value => String(value ?? '').replace(/\s+/g, ' ').trim()

// 敏感词/姓名/链接/电话所在的整句不展示；宁可少说，不让摘要或线索转述隐私。保留的正文完整展示，不按字数截断。
export function sanitizeText(value, identities = EMPTY_SET) {
  const text = compact(value)
  if (!text) return ''
  const clauses = text.split(/(?<=[。！？!?；;])|\n+/).map(compact).filter(Boolean)
  let safe = clauses.filter(clause => {
    if (PRIVATE_CLAUSE.test(clause)) return false
    for (const name of identities) if (name && clause.includes(name)) return false
    return true
  }).join('')
  safe = safe
    .replace(/https?:\/\/\S+/gi, '')
    .replace(/www\.\S+/gi, '')
    .replace(/[\w./\\-]+\.(?:png|jpe?g|webp|gif|bmp)\b/gi, '')
    .replace(/(?<!\d)1[3-9]\d{9}(?!\d)/g, '')
    .replace(/(?<!\d)\d{17}[\dXx](?!\d)/g, '')
    .replace(/\s+/g, ' ')
    .replace(/([<>≤≥＜＞])(\s*)(?=\d)/g, (_, operator, space) => `${operator}${space ? '\u00a0' : '\u2060'}`)
    .replace(/(\d)\s+(?=(?:μg|µg|ug|mg|L\/|mL\/|%|℃|°C|m\/s))/gi, '$1\u00a0')
    .trim()
  if (!safe) return ''
  return safe
}

function identitySet(nodes) {
  const names = new Set()
  for (const node of Array.isArray(nodes) ? nodes : []) {
    if (!node || typeof node !== 'object') continue
    for (const value of [node.personName, node.processUserName, node.who, node.cameraName, node.doorName]) {
      const name = compact(value)
      if (name.length >= 2) names.add(name)
    }
  }
  return names
}

function isSecurityClue(node) {
  return SECURITY_TEXT.test([node.type, node.category, node.source, node.content, node.title].filter(Boolean).join(' '))
}

// 同因子同规则的读数变化才算重复：保留因子名称、规则/原因文字和阈值，只抹掉随时间变化的读数与时刻。
export function clueSignature(value) {
  let text = compact(value)
  if (!text) return ''
  const protectedTokens = []
  const protect = token => {
    const index = protectedTokens.length
    protectedTokens.push(token)
    return String.fromCharCode(0xe000 + index)
  }
  text = text
    .replace(THRESHOLD_NUMBER, (match, prefix, number) => protect(`${prefix}${number}`))
    .replace(POLLUTANT_TOKEN, match => protect(match))
  text = text
    .replace(/\d{4}年\d{1,2}月\d{1,2}日/g, '#')
    .replace(/\d{1,2}:\d{2}(?::\d{2})?/g, '#')
    .replace(/\d{1,2}时/g, '#时')
    .replace(/(\d+(?:\.\d+)?)(\s*(?:μg\/m3|µg\/m³|ug\/m3|mg\/m3|mg\/m³|L\/min|mL\/min|%|℃|°C|ppm|ppb|m\/s|Pa|kPa|hPa))/gi, '#$2')
    .replace(/((?:小时值|浓度|实测值?|监测值|测量值|数值|读数|流量|均值|值|降至|升至|达到|为)\s*)-?\d+(?:\.\d+)?/g, '$1#')
  protectedTokens.forEach((token, index) => {
    text = text.split(String.fromCharCode(0xe000 + index)).join(token)
  })
  return text.toLowerCase()
}

const stripLabelPrefix = (detail, label) => {
  if (!detail) return ''
  if (detail === label) return ''
  const cut = detail.startsWith(`${label}：`) ? detail.slice(label.length + 1).trim() : detail
  return cut === label ? '' : cut
}

// 线索原文常带「站点名，日期 时」前缀：标题已展示站点，时段由时间轴承载，线索正文只留具体现象与读数。
const stripCluePrefix = value => compact(value)
  .replace(/^.*?\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?\s*\d{1,2}[时点:：]\s*(?:\d{2}分?\s*)?/, '')
  .replace(/^[，,、：:\s]+/, '')
  .trim()

// 平台报警原文带固定外壳「报警：<规则名>（<内容>）」：标题已是规则名时只留括号里的内容。
const ALARM_SHELL = /^报警：([^（]+)（(.+)）$/
// 仪器读数「<对象>的值为<读数><单位>，超过|低于限定值【<限值>】」拆成对象、读数、限值三段；对不上就保留原文。
const INSTRUMENT_READING = /^(.+?)的值为\s*([+-]?\d+(?:\.\d+)?)\s*([^，]*?)，\s*(超过|低于)限定值【\s*([^】]+?)\s*】$/
const SUBJECT_PARTS = /^(.+)-([^-]+)$/

export function alarmReading(detail, label) {
  if (!detail) return null
  const shell = detail.match(ALARM_SHELL)
  const body = shell && shell[1].trim() === label ? shell[2].trim() : detail
  const reading = body.match(INSTRUMENT_READING)
  if (reading) {
    const parts = reading[1].trim().match(SUBJECT_PARTS)
    return {
      name: parts ? parts[2].trim() : reading[1].trim(),
      device: parts ? parts[1].trim() : '',
      value: `${reading[2]}${reading[3].trim()}`,
      limit: `${reading[4]}限定值 ${reading[5]}`,
    }
  }
  return body === detail ? null : { text: body }
}

// 源数据里有被截断的句子带着落单的右括号（「…全部断数。）」），去掉落单的括号。
const dropOrphanBracket = text => {
  const opens = (text.match(/[（(]/g) || []).length
  return (text.match(/[）)]/g) || []).length > opens
    ? text.replace(/[，,、；;\s]*[）)]+\s*$/, '').trim()
    : text
}

const detailOf = (text, identities) => {
  const detail = sanitizeText(text, identities)
  return detail ? dropOrphanBracket(detail) : ''
}

function secureRow(node, label, icon) {
  return {
    kind: node.kind, iconKind: icon.kind, icon: icon.icon,
    at: node.at, end: node.end && node.end > node.at ? node.end : null,
    label, detail: '', count: 1, trigger: false, lastAt: node.at,
    key: `security:${node.kind}`, mergeWindow: SECURITY_MERGE_WINDOW,
  }
}

function clueRow(node, icon, identities) {
  if (isSecurityClue(node)) {
    return {
      kind: node.kind, iconKind: icon.kind, icon: icon.icon,
      at: node.at, end: node.end && node.end > node.at ? node.end : null,
      label: '安防线索', detail: '', count: 1, trigger: Boolean(node.trigger), lastAt: node.at,
      key: 'security:clue', mergeWindow: SECURITY_MERGE_WINDOW,
    }
  }
  const label = sanitizeText(node.type, identities) || '告警线索'
  let detail = detailOf(stripCluePrefix(node.title || node.content), identities)
  const reading = alarmReading(detail, label)
  if (reading?.text) detail = reading.text
  if (detail === label) detail = ''
  return {
    kind: node.kind, iconKind: icon.kind, icon: icon.icon,
    at: node.at, end: node.end && node.end > node.at ? node.end : null,
    label, detail, ...(reading?.value ? { reading } : {}), count: 1, trigger: Boolean(node.trigger), lastAt: node.at,
    key: JSON.stringify(['clue', compact(node.type), compact(node.source), compact(node.category),
      clueSignature(node.title || node.content)]),
    mergeWindow: CLUE_MERGE_WINDOW,
  }
}

function judgmentRow(node, icon, identities) {
  const result = compact(node.result)
  const response = sanitizeText(node.response, identities) || sanitizeText(node.title, identities)
  const label = result ? `AI 研判 · ${result}` : 'AI 研判'
  return {
    kind: node.kind, iconKind: icon.kind, icon: icon.icon,
    at: node.at, end: null,
    label, detail: response === result ? '' : response,
    count: 1, trigger: false, lastAt: node.at,
    key: result
      ? `judgment:${result}|${compact(node.dataImpact)}`
      : `judgment:${clueSignature(response)}`,
  }
}

function generalRow(node, icon, identities) {
  const { kind } = node
  let label = icon.label
  let detail = ''
  if (kind === 'chain') {
    label = { onset: '异常开始', recovered: '数据恢复', alarm: '告警', cause: '原因分析', impact: '数据影响' }[node.stage] || label
    detail = sanitizeText(node.note, identities)
  } else if (kind === 'alarm_push') {
    label = '推送告警'
    detail = ({ pending: '待发送', sent: '已发送', failed: '发送失败' })[node.delivery] || '送达未知'
  } else if (kind === 'app_order') {
    detail = sanitizeText(node.summary || node.orderCode, identities)
  } else if (kind === 'order_form') {
    detail = sanitizeText(node.summary, identities) || sanitizeText(node.processType, identities)
  } else if (kind === 'operation') {
    detail = stripLabelPrefix(sanitizeText(node.summary, identities), label)
  } else if (kind === 'qc') {
    detail = sanitizeText(node.title, identities)
  } else if (['acquisition', 'instrument', 'environment', 'disposition'].includes(kind)) {
    detail = sanitizeText(node.title || node.description, identities)
  } else {
    detail = sanitizeText(node.summary || node.title || node.description, identities)
  }
  if (detail === label) detail = ''
  if (['acquisition', 'instrument', 'environment'].includes(kind)) detail = dropOrphanBracket(detail)
  return {
    kind, iconKind: icon.kind, icon: icon.icon,
    at: node.at, end: node.end && node.end > node.at ? node.end : null,
    label, detail, count: 1, trigger: Boolean(node.trigger), lastAt: node.at, key: '',
  }
}

export function pushRows(nodes, { identities = EMPTY_SET } = {}) {
  const ordered = (Array.isArray(nodes) ? nodes : [])
    .filter(node => node && node.core && Number.isFinite(node.at))
    .slice()
    .sort((left, right) => left.at - right.at)
  const rows = []
  const judgmentGroups = []
  const judgmentGroupOf = new Map()
  const securityGroups = new Map()
  const securityGroupOf = new Map()
  const clueGroups = new Map()
  const clueGroupOf = new Map()
  for (const node of ordered) {
    if (node.kind === 'judgment') {
      const icon = smartEventNodeIcon(node)
      const row = judgmentRow(node, icon, identities)
      const previous = judgmentGroups.at(-1)
      if (previous && previous.key === row.key) {
        previous.count += 1
        previous.end = Math.max(previous.end ?? previous.at, row.at)
        previous.detail = row.detail || previous.detail
      } else {
        judgmentGroups.push({ ...row })
      }
      judgmentGroupOf.set(node, judgmentGroups.at(-1))
      continue
    }
    if (node.kind === 'door' || node.kind === 'video') {
      const icon = smartEventNodeIcon(node)
      const row = secureRow(node, icon.label, icon)
      const previous = securityGroups.get(node.kind)
      if (previous && node.at - previous.lastAt <= SECURITY_MERGE_WINDOW) {
        previous.count += 1
        previous.end = Math.max(previous.end ?? previous.at, row.at)
        previous.lastAt = node.at
        securityGroupOf.set(node, previous)
      } else {
        const group = { ...row }
        securityGroups.set(node.kind, group)
        securityGroupOf.set(node, group)
      }
      continue
    }
    if (node.kind === 'clue') {
      const icon = smartEventNodeIcon(node)
      const row = clueRow(node, icon, identities)
      const previous = clueGroups.get(row.key)
      if (previous && row.at - previous.lastAt <= (row.mergeWindow ?? CLUE_MERGE_WINDOW)) {
        previous.count += 1
        previous.end = Math.max(previous.end ?? previous.at, row.end ?? row.at)
        previous.lastAt = row.at
        previous.trigger = previous.trigger || row.trigger
        if (row.detail) {
          previous.detail = row.detail
          previous.reading = row.reading
        }
        clueGroupOf.set(node, previous)
      } else {
        const group = { ...row }
        clueGroups.set(row.key, group)
        clueGroupOf.set(node, group)
      }
    }
  }
  const emitted = new Set()
  const groupedKinds = new Set(['judgment', 'door', 'video', 'clue'])
  for (const node of ordered) {
    if (groupedKinds.has(node.kind)) {
      const group = node.kind === 'judgment' ? judgmentGroupOf.get(node)
        : node.kind === 'clue' ? clueGroupOf.get(node) : securityGroupOf.get(node)
      if (!emitted.has(group)) {
        emitted.add(group)
        rows.push(group)
      }
      continue
    }
    const icon = smartEventNodeIcon(node)
    const row = generalRow(node, icon, identities)
    const last = rows.at(-1)
    if (row.key && last?.key === row.key && row.at - last.lastAt <= (row.mergeWindow ?? CLUE_MERGE_WINDOW)) {
      last.count += 1
      last.end = Math.max(last.end ?? last.at, row.end ?? row.at)
      last.lastAt = row.at
      last.trigger = last.trigger || row.trigger
      if (row.detail) last.detail = row.detail
      continue
    }
    rows.push(row)
  }
  const cleaned = rows.map(({ key, lastAt, mergeWindow, ...row }) => row)
  return cleaned
}

// 展示用的时间轴条目：同一时刻（2 分钟内）的相邻节点归为一组，时间只标一次；组内同名同类的
// 节点合成一条，明细逐行列出并保留各自的结束时刻。与上一组间隔较长的组在轴上留出间隔。
export function bundleRows(rows) {
  const entries = []
  let group = null
  for (const row of rows) {
    const line = row.detail
      ? { text: row.detail, reading: row.reading || null, count: row.count, end: row.end ?? null, until: untilLabel(row.end, row.at) }
      : null
    const entry = { ...row, lines: line ? [line] : [], groupStart: true, gap: false, clock: '', until: '' }
    const head = group && row.at - group.at <= BUNDLE_WINDOW ? group.items.at(-1) : null
    if (head && head.kind === entry.kind && head.label === entry.label) {
      head.count += entry.count
      head.trigger = head.trigger || entry.trigger
      // 同一现象常由线索标签与数采告警各记一次（一条带恢复时间、一条不带）：同文合并，保留已知的结束时刻
      const same = line && head.lines.find(item => item.text === line.text)
      if (same) {
        same.count += entry.count
        if (line.end && !same.end) Object.assign(same, { end: line.end, until: line.until })
      } else if (line) head.lines.push(line)
      continue
    }
    if (head) {
      entry.groupStart = false
      if (Math.floor(row.at / 60000) !== Math.floor(group.at / 60000)) entry.clock = stamp(row.at).slice(6)
    } else {
      entry.gap = Boolean(group) && row.at - group.until >= GAP_SPAN
      group = { at: row.at, until: row.at, items: [] }
    }
    if (!line && row.end) entry.until = untilLabel(row.end, row.at)
    group.items.push(entry)
    group.until = Math.max(group.until, row.end ?? row.at)
    entries.push(entry)
  }
  return entries
}

// 时间轴最多展示 MAX_GROUPS 个时刻组（正文不截断，条目完整列在该组之下），超出时按整组取舍：
// 先保异常开始、数据恢复、首尾、触发、各轮研判和各类最新一条，再从最新往前补；省略的组数明示。
// 线上约半数事件的时刻组不超过 12 组，再多长图在手机上就读不清了。
export function selectEntries(entries) {
  const groups = []
  for (const entry of entries) {
    if (entry.groupStart || !groups.length) groups.push([])
    groups.at(-1).push(entry)
  }
  if (groups.length <= MAX_GROUPS) return { entries, omitted: 0 }
  const keep = new Set()
  const add = group => { if (group) keep.add(group) }
  const withKind = kind => group => group.some(entry => entry.kind === kind)
  add(groups.find(group => group.some(entry => entry.iconKind === 'onset')))
  add(groups.findLast(group => group.some(entry => entry.iconKind === 'recovered')))
  add(groups[0])
  add(groups.at(-1))
  add(groups.find(group => group.some(entry => entry.trigger)))
  const judgments = groups.filter(withKind('judgment'))
  for (const group of judgments) add(group)
  for (const kind of ['operation', 'clue', 'door', 'video', 'qc', 'app_order', 'order_form',
    'disposition', 'acquisition', 'instrument', 'environment', 'alarm_push']) {
    add(groups.findLast(withKind(kind)))
  }
  for (let index = groups.length - 1; index >= 0 && keep.size < MAX_GROUPS; index -= 1) add(groups[index])
  const visible = groups.filter(group => keep.has(group)).flat()
  // 中间省略了组之后，间隔要按实际相邻的两组重算
  let until = null
  for (const entry of visible) {
    if (entry.groupStart) {
      if (until !== null) entry.gap = entry.at - until >= GAP_SPAN
      until = entry.at
    }
    until = Math.max(until, entry.end ?? entry.at)
  }
  return { entries: visible, omitted: groups.length - keep.size }
}

// 等级与数据影响的强调色：只认取值本身。
export const levelTone = level => (/^P\s*1$/i.test(level) ? 'p1' : /^P\s*2$/i.test(level) ? 'p2' : /^P\s*3$/i.test(level) ? 'p3' : '')
export const impactTone = impact => (!impact ? '' : /无数据影响/.test(impact) ? 'none' : /待/.test(impact) ? 'pending' : 'has')

const untilLabel = (end, start) => {
  if (!end) return ''
  const text = stamp(end)
  return `至 ${text.slice(0, 5) === stamp(start).slice(0, 5) ? text.slice(6) : text}`
}

function fieldsOf(review) {
  return (Array.isArray(review?.sections) ? review.sections : []).flatMap(section =>
    (Array.isArray(section?.fields) ? section.fields : []).map(field => ({
      key: compact(field?.key),
      label: compact(field?.label),
      value: compact(field?.value),
    })).filter(field => field.value))
}

function firstField(fields, keys, labelPattern) {
  for (const key of keys) {
    const exact = fields.find(field => field.key === key)
    if (exact) return exact
    const prefixed = fields.find(field => field.key.startsWith(`${key}@`) || field.key.startsWith(`${key}_`))
    if (prefixed) return prefixed
  }
  if (labelPattern) {
    const labelled = fields.find(field => labelPattern.test(field.label))
    if (labelled) return labelled
  }
  return null
}

function conclusionOf({ event, review, narrative, identities }) {
  const fields = fieldsOf(review)
  const structured = event?.ai_structured_judgment && typeof event.ai_structured_judgment === 'object'
    ? event.ai_structured_judgment : {}
  const onset = firstField(fields, ['event_onset'], /异常/)
  const alarm = firstField(fields, ['event_alarm'], /告警与数据/)
  const cause = firstField(fields, ['event_cause'], /成因|原因/)
  const workOrderContent = firstField(fields, ['work_order_content'], /工单内容/)?.value
    || compact(structured.work_order_content)
  const diagnosisNote = compact(structured.diagnosis_note || event?.ai_diagnosis_note)
  const summaryRaw = compact(review?.summary) || diagnosisNote || compact(event?.ai_judgment?.final_response)
    || workOrderContent || compact(narrative?.conclusion)
  const summary = sanitizeText(summaryRaw, identities)
  const actions = (Array.isArray(review?.actions) ? review.actions : [])
    .concat(Array.isArray(structured.disposal_suggestions) ? structured.disposal_suggestions : [])
    .map(item => sanitizeText(item, identities)).filter(Boolean)
  const comment = sanitizeText(review?.comment || structured.manual_review_suggestion, identities)
  const situation = sanitizeText(
    onset?.value || workOrderContent || diagnosisNote || summaryRaw || alarm?.value, identities)
  const reason = sanitizeText(cause?.value, identities)
  const action = sanitizeText(actions.join('；') || comment || firstField(fields, [], /建议/)?.value, identities)
  const items = []
  const push = (label, text) => {
    if (!text) return
    if (items.some(item => item.text === text)) return
    items.push({ label, text })
  }
  push('异常情况', situation)
  push('可能原因', reason)
  push('处置建议', action)
  if (!items.length && summary) items.push({ label: '研判结论', text: summary })
  return { summary, items }
}

function metaOf(event, window) {
  const type = compact(event?.ai_event_type || event?.event_type || event?.manual_final_event_type) || '待研判'
  const start = window?.start ?? null
  const end = window?.end ?? null
  const period = start != null
    ? (end != null && end > start ? `${stamp(start)} – ${stamp(end)}` : stamp(start))
    : ''
  const level = compact(event?.manual_final_level || event?.ai_suggested_level)
  const impact = compact(event?.ai_data_impact)
  return { type, period, level, impact, levelTone: levelTone(level), impactTone: impactTone(impact) }
}

export function pushView({ event = {}, review = null, evidencePackage = null } = {}) {
  const nodes = buildSmartEventNodes({ event, review, evidencePackage })
  const narrative = smartEventNarrative(review?.sections || [], nodes)
  const history = Array.isArray(event?.judgment_history) ? event.judgment_history : []
  const roundMeta = new Map(history.map((round, index) => [String(round?.round ?? index), round]))
  const events = smartEventChainEvents(nodes, narrative).map(node => {
    if (node.kind !== 'judgment') return node
    const roundKey = String(node.id || '').split(':')[1]
    const meta = roundMeta.get(roundKey)
    return {
      ...node,
      dataImpact: compact(meta?.data_impact || event?.ai_data_impact),
      level: compact(meta?.suggested_level || event?.ai_suggested_level),
    }
  })
  const range = smartEventReviewRange(event, evidencePackage, events)
  const window = smartEventEvidenceWindow(event, evidencePackage)
  const sources = evidencePackage?.sources
  const targets = smartEventTargetCodes(event, evidencePackage)
  const { main } = smartEventTracks({
    hourlyRecords: sources?.monitoring?.data?.station_hour?.data,
    comparisonRecords: sources?.comparison?.data, range, window,
    targets, siteCode: event.site_id,
  })
  const targetOrder = new Map(targets.map((code, index) => [code, index]))
  const tracks = [...main].sort((left, right) =>
    (targetOrder.get(left.code) ?? targets.length) - (targetOrder.get(right.code) ?? targets.length))
  const identities = identitySet([...events, ...nodes])
  const rows = pushRows(events.map(node => ({ ...node, note: narrative.byNode[node.id]?.text })), { identities })
  const conclusion = conclusionOf({ event, review, narrative, identities })
  return {
    rows,
    ...selectEntries(bundleRows(rows)),
    summary: conclusion.summary,
    conclusion: conclusion.items,
    meta: metaOf(event, window),
    range, window, tracks,
  }
}

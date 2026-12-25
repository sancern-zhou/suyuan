import {
  buildSmartEventNodes, smartEventChainEvents, smartEventNarrative, smartEventNodeIcon,
  smartEventReviewRange, smartEventEvidenceWindow, smartEventTargetCodes, smartEventTracks,
} from './jiangsuSmartEventTimeline.js'

// 微信截图专用投影：只输出静态、可公开的事件摘要，不携带附件、媒体或身份信息。
const EMPTY_SET = new Set()
const MAX_ROWS = 12
const HOUR = 3600000
const CLUE_MERGE_WINDOW = HOUR
const SECURITY_MERGE_WINDOW = HOUR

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

// 敏感词/姓名/链接/电话所在的整句不展示；宁可少说，不让摘要或线索转述隐私。
export function sanitizeText(value, identities = EMPTY_SET, limit = 0) {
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
  return limit > 0 && safe.length > limit ? `${safe.slice(0, limit - 1)}…` : safe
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
  const label = sanitizeText(node.type, identities, 34) || '告警线索'
  let detail = sanitizeText(stripCluePrefix(node.title || node.content), identities, 140)
  if (detail === label) detail = ''
  return {
    kind: node.kind, iconKind: icon.kind, icon: icon.icon,
    at: node.at, end: node.end && node.end > node.at ? node.end : null,
    label, detail, count: 1, trigger: Boolean(node.trigger), lastAt: node.at,
    key: JSON.stringify(['clue', compact(node.type), compact(node.source), compact(node.category),
      clueSignature(node.title || node.content)]),
    mergeWindow: CLUE_MERGE_WINDOW,
  }
}

function judgmentRow(node, icon, identities) {
  const result = compact(node.result)
  const response = sanitizeText(node.response, identities, 132) || sanitizeText(node.title, identities, 32)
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
    detail = sanitizeText(node.note, identities, 132)
  } else if (kind === 'alarm_push') {
    label = '推送告警'
    detail = ({ pending: '待发送', sent: '已发送', failed: '发送失败' })[node.delivery] || '送达未知'
  } else if (kind === 'app_order') {
    detail = sanitizeText(node.summary || node.orderCode, identities, 96)
  } else if (kind === 'order_form') {
    detail = sanitizeText(node.summary, identities, 96) || sanitizeText(node.processType, identities, 48)
  } else if (kind === 'operation') {
    detail = stripLabelPrefix(sanitizeText(node.summary, identities, 104), label)
  } else if (kind === 'qc') {
    detail = sanitizeText(node.title, identities, 80)
  } else if (['acquisition', 'instrument', 'environment', 'disposition'].includes(kind)) {
    detail = sanitizeText(node.title || node.description, identities, 104)
  } else {
    detail = sanitizeText(node.summary || node.title || node.description, identities, 104)
  }
  if (detail === label) detail = ''
  return {
    kind, iconKind: icon.kind, icon: icon.icon,
    at: node.at, end: node.end && node.end > node.at ? node.end : null,
    label, detail, count: 1, trigger: Boolean(node.trigger), lastAt: node.at, key: '',
  }
}

function selectRows(rows) {
  const keep = new Set()
  const add = row => { if (row && keep.size < MAX_ROWS) keep.add(row) }
  add(rows.find(row => row.iconKind === 'onset'))
  add(rows.findLast(row => row.iconKind === 'recovered'))
  add(rows[0])
  add(rows.at(-1))
  add(rows.find(row => row.trigger))
  const judgments = rows.filter(row => row.kind === 'judgment')
  add(judgments[0])
  add(judgments.at(-1))
  for (const row of judgments.slice(1, -1)) add(row)
  for (const kind of ['operation', 'clue', 'door', 'video', 'qc', 'app_order', 'order_form',
    'disposition', 'acquisition', 'instrument', 'environment', 'alarm_push']) {
    add(rows.filter(row => row.kind === kind).at(-1))
  }
  for (let index = rows.length - 1; index >= 0 && keep.size < MAX_ROWS; index -= 1) add(rows[index])
  const visible = rows.filter(row => keep.has(row))
  return { rows: visible, omitted: rows.length - visible.length }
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
        if (row.detail) previous.detail = row.detail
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
  return selectRows(cleaned)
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
  const summary = sanitizeText(summaryRaw, identities, 180)
  const actions = (Array.isArray(review?.actions) ? review.actions : [])
    .concat(Array.isArray(structured.disposal_suggestions) ? structured.disposal_suggestions : [])
    .map(item => sanitizeText(item, identities, 80)).filter(Boolean)
  const comment = sanitizeText(review?.comment || structured.manual_review_suggestion, identities, 132)
  const situation = sanitizeText(
    onset?.value || workOrderContent || diagnosisNote || summaryRaw || alarm?.value, identities, 150)
  const reason = sanitizeText(cause?.value, identities, 132)
  const action = sanitizeText(actions.join('；') || comment || firstField(fields, [], /建议/)?.value, identities, 132)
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
  return { type, period, level, impact }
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
  const timeline = pushRows(events.map(node => ({ ...node, note: narrative.byNode[node.id]?.text })), { identities })
  const conclusion = conclusionOf({ event, review, narrative, identities })
  return {
    ...timeline,
    summary: conclusion.summary,
    conclusion: conclusion.items,
    meta: metaOf(event, window),
    range, window, tracks,
  }
}

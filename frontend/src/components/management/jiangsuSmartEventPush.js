import {
  buildSmartEventNodes, smartEventChainEvents, smartEventNarrative, smartEventNodeIcon,
  smartEventReviewRange, smartEventEvidenceWindow, smartEventTargetCodes, smartEventTracks,
} from './jiangsuSmartEventTimeline.js'

// 微信截图专用投影：只输出静态、可公开的事件摘要，不携带附件、媒体或身份信息。
const EMPTY_SET = new Set()
const MAX_GROUPS = 16
const HOUR = 3600000
const CLUE_MERGE_WINDOW = HOUR
const SECURITY_MERGE_WINDOW = HOUR
// 全天反复出现的背景告警（次数多、跨越大半天）：超预算时最先让位
const BACKGROUND_COUNT = 4
const BACKGROUND_SPAN = 6 * HOUR
// 同名同义的记录行（数采、仪器、动环、质控、处置）不限时间间隔合成一条；人的处置与工单类各有含义，不合并
const MERGEABLE_KINDS = new Set(['acquisition', 'instrument', 'environment', 'qc', 'disposition'])
// 数采正文末尾带着记录自己的时刻（「…L/min（16:10）」）
const TAIL_CLOCK = /\s*[（(]\d{1,2}:\d{2}(?::\d{2})?[）)]\s*$/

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

// 研判正文常以站名开头（「宝应环保局PM10采样流量…」），站名已在标题里
const stripSite = (text, siteName) => {
  const name = compact(siteName)
  if (!name || !text.startsWith(name)) return text
  return text.slice(name.length).replace(/^[，,、：:\s]+/, '') || text
}

function judgmentRow(node, icon, identities, siteName) {
  const result = compact(node.result)
  const response = stripSite(sanitizeText(node.response, identities) || sanitizeText(node.title, identities), siteName)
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
  if (kind === 'acquisition') detail = detail.replace(TAIL_CLOCK, '')
  return {
    kind, iconKind: icon.kind, icon: icon.icon,
    at: node.at, end: node.end && node.end > node.at ? node.end : null,
    label, detail, count: 1, trigger: Boolean(node.trigger), lastAt: node.at,
    key: detail && MERGEABLE_KINDS.has(kind) ? JSON.stringify(['record', kind, label, clueSignature(detail)]) : '',
  }
}

// latestJudgment：最新一轮结论的分组键；siteName：研判正文开头重复的站名。
export function pushRows(nodes, { identities = EMPTY_SET, siteName = '', latestJudgment = '' } = {}) {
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
      const row = judgmentRow(node, icon, identities, siteName)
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
  const recordGroups = new Map()
  for (const node of ordered) {
    if (groupedKinds.has(node.kind)) {
      const group = node.kind === 'judgment' ? judgmentGroupOf.get(node)
        : node.kind === 'clue' ? clueGroupOf.get(node) : securityGroupOf.get(node)
      if (!emitted.has(group)) {
        emitted.add(group)
        // 最新一轮的结论已在头部「AI 研判」完整展示：时间线上只留标记；结论不同的更早轮次保留一句话
        rows.push(node.kind === 'judgment' && group.key === latestJudgment ? { ...group, detail: '' } : group)
      }
      continue
    }
    const icon = smartEventNodeIcon(node)
    const row = generalRow(node, icon, identities)
    // 同名同义的记录行不限时间间隔合成一条：首个时刻入轴，「至」标到末次，次数累加
    const previous = row.key ? recordGroups.get(row.key) : null
    if (previous) {
      previous.count += 1
      const lastEnd = Math.max(previous.end ?? previous.at, row.end ?? row.at)
      previous.end = lastEnd > previous.at ? lastEnd : null
      previous.trigger = previous.trigger || row.trigger
      continue
    }
    if (row.key) recordGroups.set(row.key, row)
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
// 必保异常开始、数据恢复、触发与各轮研判；其余按主线优先补——异常开始（没有则取触发告警）到数据恢复
// （没有则到末尾）之间的行先补，其次是之前的先行线索、恢复之后的后续，全天反复的背景告警最后；
// 同一档放不下时首尾都留、等距抽取。省略的组数与构成明示。
// 线上多数事件合并后不超过 16 组，再多长图在手机上就读不清了。
export function selectEntries(entries) {
  const groups = []
  for (const entry of entries) {
    if (entry.groupStart || !groups.length) groups.push([])
    groups.at(-1).push(entry)
  }
  if (groups.length <= MAX_GROUPS) return { entries, omitted: 0, omittedBy: [] }
  const has = kind => group => group.some(entry => entry.iconKind === kind)
  const keep = new Set(groups.filter(group =>
    group.some(entry => ['onset', 'recovered'].includes(entry.iconKind) || entry.trigger || entry.kind === 'judgment')))
  const onsetAt = groups.find(has('onset'))?.[0].at
    ?? groups.find(group => group.some(entry => entry.trigger))?.find(entry => entry.trigger).at
    ?? groups[0][0].at
  const recoveredAt = groups.findLast(has('recovered'))?.find(entry => entry.iconKind === 'recovered').at ?? null
  const rankOf = group => {
    const first = group[0]
    const background = group.some(entry => entry.count >= BACKGROUND_COUNT && (entry.end ?? entry.at) - entry.at >= BACKGROUND_SPAN)
    if (background) return 3
    if (recoveredAt !== null && first.at > recoveredAt) return 2
    if (first.at < onsetAt) return 1
    return 0
  }
  // 等距抽取：首尾都留，中间均匀取
  const pick = (list, count) => {
    if (list.length <= count) return list
    if (count <= 1) return list.slice(0, Math.max(0, count))
    return Array.from({ length: count }, (_, index) => list[Math.round(index * (list.length - 1) / (count - 1))])
  }
  for (const rank of [0, 1, 2, 3]) {
    const candidates = groups.filter(group => !keep.has(group) && rankOf(group) === rank)
    for (const group of pick(candidates, MAX_GROUPS - keep.size)) keep.add(group)
  }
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
  const tally = new Map()
  for (const group of groups) {
    if (keep.has(group)) continue
    const label = group[0].label
    tally.set(label, (tally.get(label) || 0) + 1)
  }
  const omittedBy = [...tally].sort((left, right) => right[1] - left[1]).slice(0, 3)
    .map(([label, count]) => ({ label, count }))
  return { entries: visible, omitted: groups.length - keep.size, omittedBy }
}

// 等级与数据影响的强调色：只认取值本身。
export const levelTone = level => (/^P\s*1$/i.test(level) ? 'p1' : /^P\s*2$/i.test(level) ? 'p2' : /^P\s*3$/i.test(level) ? 'p3' : '')
export const impactTone = impact => (!impact ? '' : /无数据影响/.test(impact) ? 'none' : /待/.test(impact) ? 'pending' : 'has')

// 结束时刻与开始同一分钟时不标（「至 00:08」跟行首时间一样，没有信息）
const untilLabel = (end, start) => {
  if (!end || stamp(end) === stamp(start)) return ''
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
  const joined = sanitizeText(actions.join('；'), identities)
  const action = joined || comment || sanitizeText(firstField(fields, [], /建议/)?.value, identities)
  const items = []
  // lines：逐条给出的处置建议（多于一条时分条列出；text 仍是连成一段的全文）
  const push = (label, text, lines = []) => {
    if (!text) return
    if (items.some(item => item.text === text)) return
    items.push(lines.length > 1 ? { label, text, lines } : { label, text })
  }
  push('异常情况', situation)
  push('可能原因', reason)
  push('处置建议', action, joined ? actions : [])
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
    // 同区没有其他省控站时证据包回退取同市最近站，对比曲线的叫法随 comparison_scope 走
    peerRelation: /same_city/.test(String(sources?.comparison?.comparison_scope || '')) ? '同市对比' : '同区对比',
  })
  const targetOrder = new Map(targets.map((code, index) => [code, index]))
  const tracks = [...main].sort((left, right) =>
    (targetOrder.get(left.code) ?? targets.length) - (targetOrder.get(right.code) ?? targets.length))
  const identities = identitySet([...events, ...nodes])
  // 同区没有其他省控站时证据包回退取同市最近站，对比曲线的叫法随 comparison_scope 走
  const peerRelation = /same_city/.test(String(sources?.comparison?.comparison_scope || '')) ? '同市对比' : '同区对比'
  const rows = pushRows(events.map(node => ({ ...node, note: narrative.byNode[node.id]?.text })), {
    identities, siteName: compact(event.site_name),
    latestJudgment: `judgment:${compact(event?.ai_event_type)}|${compact(event?.ai_data_impact)}`,
  })
  const conclusion = conclusionOf({ event, review, narrative, identities })
  const latest = rows.reduce((time, row) => Math.max(time, row.at, row.end ?? row.at), 0)
  const rounds = history.length + (event?.ai_judgment?.final_response ? 1 : 0)
  return {
    rows,
    ...selectEntries(bundleRows(rows)),
    summary: conclusion.summary,
    conclusion: conclusion.items,
    meta: metaOf(event, window),
    // 图上最新一条事实的时刻与研判轮次：读者据此知道信息有多新
    asOf: latest ? { time: stamp(latest), rounds } : null,
    peerRelation,
    range, window, tracks,
  }
}

// 小时趋势的纵轴刻度：2 段或 3 段，步长取 1/2/2.5/5×10ⁿ，顶刻度不低于峰值且尽量小（峰值 69 → 75/50/25/0）。
export function niceTicks(max) {
  const steps = []
  for (let power = 0.001; power <= 1e6; power *= 10) for (const base of [1, 2, 2.5, 5]) steps.push(base * power)
  let best = null
  for (const parts of [2, 3]) {
    const step = steps.find(item => item * parts >= max)
    if (step && (!best || step * parts < best.top)) best = { top: step * parts, step, parts }
  }
  if (!best) return [max, max / 2, 0]
  return Array.from({ length: best.parts + 1 }, (_, index) => best.top - index * best.step)
}

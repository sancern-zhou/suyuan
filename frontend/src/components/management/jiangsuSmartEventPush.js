import {
  buildSmartEventNodes, smartEventChainEvents, smartEventNarrative, smartEventNodeIcon,
  smartEventReviewRange, smartEventEvidenceWindow, smartEventTargetCodes, smartEventTracks,
} from './jiangsuSmartEventTimeline.js'

export function stamp(time) {
  const d = new Date(time)
  const [month, day, hour, minute] = [d.getMonth() + 1, d.getDate(), d.getHours(), d.getMinutes()]
    .map(n => String(n).padStart(2, '0'))
  return month + '/' + day + ' ' + hour + ':' + minute
}

// 截图没有展开入口。只投影必要文本，不复制原始节点、附件、姓名或门禁详情。
function brief(value, limit = 90) {
  const text = String(value || '').replace(/\s+/g, ' ').trim()
  if (/https?:|data:|[<>\\]|\/\S+\.(png|jpg|jpeg)|1[3-9]\d{9}|人脸|抓拍|门禁|安防|姓名|身份证|摄像头/i.test(text)) return ''
  return text.length > limit ? text.slice(0, limit) + '…' : text
}

export function pushRows(nodes) {
  const rows = []
  for (const node of nodes.filter(n => n.core)) {
    const { kind, at, end, trigger } = node
    const icon = smartEventNodeIcon(node)
    let label = icon.label
    let detail = ''
    let key = ''
    if (kind === 'clue') {
      const privateClue = /门禁|安防|抓拍|人脸|视频|进出站|人员进入/.test([node.type, node.category, node.source, node.content].join(' '))
      label = privateClue ? '安防线索' : brief(node.type, 32) || '告警线索'
      detail = privateClue ? '' : brief(node.title)
      // 保留因子、规则和阈值语义，仅归并数值变化的重复读数。
      const signature = String(node.title).replace(/(小时值|浓度为|的值为|实测值)\s*[-+]?\d+(\.\d+)?/g, '$1#')
      key = privateClue ? 'security' : JSON.stringify([node.type, node.source, node.category, signature])
    } else if (kind === 'video' || kind === 'door') {
      key = kind
    } else if (kind === 'alarm_push') {
      detail = ({ pending: '待发送', sent: '已发送', failed: '发送失败' })[node.delivery] || '送达未知'
    } else if (kind === 'chain') {
      label = { onset: '异常开始', recovered: '数据恢复', alarm: '告警', cause: '原因分析', impact: '数据影响' }[node.stage]
      detail = brief(node.note)
    } else if (['acquisition', 'instrument', 'qc', 'judgment', 'disposition', 'operation'].includes(kind)) {
      detail = brief(node.title)
    }
    const last = rows.at(-1)
    if (key && key === last?.key && at - last.lastAt <= 3600000 && stamp(at).slice(0, 5) === stamp(last.at).slice(0, 5)) {
      last.count++
      last.lastAt = at
      last.end = Math.max(last.end ?? last.at, end || at)
      last.trigger ||= trigger
      last.detail = detail
      continue
    }
    rows.push({ kind, at, end, lastAt: at, key, label, trigger, count: 1, detail: detail === label ? '' : detail })
  }
  // 保留首末、触发线索、最新研判与关键状态，剩余名额优先最近的进展。
  const keep = new Set([rows.find(r => r.label === '异常开始'), rows.findLast(r => r.label === '数据恢复'), rows[0], rows.at(-1), rows.find(r => r.trigger)].filter(Boolean))
  for (const kind of ['judgment', 'clue', 'chain', 'operation', 'qc', 'app_order', 'order_form']) {
    const row = rows.findLast(r => r.kind === kind)
    if (row) keep.add(row)
  }
  for (let i = rows.length - 1; i >= 0 && keep.size < 12; i--) keep.add(rows[i])
  return { rows: rows.filter(r => keep.has(r)).map(({ key, lastAt, ...row }) => row), omitted: rows.length - keep.size }
}

export function pushView({ event, review, evidencePackage }) {
  const nodes = buildSmartEventNodes({ event, review, evidencePackage })
  const narrative = smartEventNarrative(review?.sections, nodes)
  const events = smartEventChainEvents(nodes, narrative)
  const range = smartEventReviewRange(event, evidencePackage, events)
  const window = smartEventEvidenceWindow(event, evidencePackage)
  const sources = evidencePackage?.sources
  const { main } = smartEventTracks({
    hourlyRecords: sources?.monitoring?.data?.station_hour?.data,
    comparisonRecords: sources?.comparison?.data, range, window,
    targets: smartEventTargetCodes(event, evidencePackage), siteCode: event.site_id,
  })
  // 防止摘要或线索复述已知身份信息。图片字段永远不交给模板。
  const identities = new Set(nodes.flatMap(n => [n.personName, n.processUserName, n.who, n.cameraName]).filter(Boolean))
  const redact = text => {
    for (const name of identities) if (text.includes(name)) return ''
    return text
  }
  const timeline = pushRows(events.map(n => ({ ...n, note: narrative.byNode[n.id]?.text })))
  for (const row of timeline.rows) {
    row.detail = redact(row.detail)
    row.label = redact(row.label) || '事件记录'
  }
  return {
    ...timeline,
    summary: redact(brief(event.ai_structured_judgment?.work_order_content || event.ai_diagnosis_note || narrative.conclusion, 160)),
    range, window, tracks: main,
  }
}

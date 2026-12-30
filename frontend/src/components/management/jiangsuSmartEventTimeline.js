// 智能事件研判的横向时间线：把事件生命周期里带时间的事实整理成节点，排进与工单审核
// 同一套时序图（事件带 + 小时曲线）。只做整理，不依赖 Vue，数据由调用方注入。
//
// 节点分两侧：轴上方是系统与数据（线索告警、AI 研判轮次、质控记录、数采告警、仪器状态、
// 数据处置区间），轴下方是人的处置（运维工单、门禁进出、派单/反馈等操作）。每个节点都带
// 确定的起止时间；没有时间的信息不进时间线。
//
// 节点分核心与非核心：核心节点（告警线索、AI 研判、质控不合格、异常开始/数据恢复、安防告警、门禁记录、
// 与数据异常直接相关的数采/仪器告警、派单/反馈/平台工单）默认画在事件带上，其余收在「更多事件」里按需展开。
//
// 轴范围取事件所在自然日（跨日时顺延到事件结束），与下方小时曲线共用横轴。事件发生当晚的
// 派单、次日反馈这类窗口外的核心节点收进事件带标题行的小标签，卡上写日期。

import { dataImpactLabel } from '../../services/jiangsuWorkOrderReviewLabels.js'
import { normalizeReviewPoints } from '../visualization/reviewTimeSeriesData.js'
import { eventAlarmRows } from './jiangsuEventAlarms.js'
import {
  calloutSize, doorCalloutTitle, faultEventGroups, foldNodes, layoutCallouts,
  recordCalloutText, spreadEventMarkers, videoGroupOf,
} from './jiangsuFaultReviewTimeline.js'
import {
  DAY, IMPACT_TONES, TIMELINE_SIDES, fmtDayClock, isDataAnomalyAlarm, qcOutcome, timelineRange, toTime,
} from './jiangsuWorkOrderTimeline.js'

export const SMART_EVENT_SIDE = TIMELINE_SIDES

export const SMART_EVENT_KIND_LABELS = Object.freeze({
  clue: '线索告警', judgment: 'AI 研判', qc: '质控记录', acquisition: '数采告警', instrument: '仪器异常',
  environment: '动力环境异常', disposition: '数据处置', compliance: '运维工单', door: '门禁记录', video: '安防告警', operation: '处置操作', chain: '事件脉络',
  alarm_push: '推送告警', app_order: '运维建单', order_form: '提交处理', order_review: '工单复核',
})

// 告警推送的微信送达标示（来自推送队列目录：待发 / 已发送 / 发送失败）
const PUSH_DELIVERY_LABELS = Object.freeze({ pending: '待发送', sent: '已发送', failed: '发送失败', unknown: '送达未知' })
// 推送等研判出结果才发；研判没成功（或没排上队）时发的是告警原文，节点摘要里要看得出来
const PUSH_JUDGMENT_LABELS = Object.freeze({ failed: '研判未成功，发的是告警原文', unavailable: '尚未研判，发的是告警原文', timeout: '研判超时，发的是告警原文' })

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

// 只按实际发生时间排列，保留退回后再次提交的记录。
const STAGES = new Set(['process', 'review', 'approve'])
const FIELDS = ['stage', 'at', 'actor', 'note', 'passed']
function reviewRounds(rows) {
  if (!Array.isArray(rows)) return []
  const seen = new Set()
  const steps = []
  rows.forEach((row, i) => {
    if (!row || typeof row !== 'object' || !STAGES.has(row.stage)) return
    if (typeof row.at !== 'string') return
    const time = toTime(row.at)
    if (time === null) return
    const key = JSON.stringify(row, FIELDS)
    if (seen.has(key)) return
    seen.add(key)
    steps.push({ time, i, row })
  })
  steps.sort((a, b) => a.time - b.time || a.i - b.i)

  return steps.map(step => step.row)
}

const CORE_OPERATIONS = new Set(['dispatch_order', 'platform_dispatch', 'platform_order_sync', 'event_feedback', 'archive_event'])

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

const firstTime = (row, keys) => {
  for (const key of keys) {
    const value = toTime(row?.[key])
    if (value !== null) return value
  }
  return null
}

// 仪器状态里与采样/数据异常直接相关的流量参数：采样流量、样气流量、臭氧流量等
const INSTRUMENT_FLOW_PARAM = /流量|flow/i
const qcResultOf = row => String(
  [row?.result, row?.qcResult, row?.QCResult, row?.qc_result]
    .find(value => value != null && String(value).trim()) ?? '',
).trim()

const stableRecordId = (row, fallback) => String(
  row?.id ?? row?.ID ?? row?.alarmId ?? row?.AlarmId ?? row?.alarmID ?? row?.AlarmID ?? fallback,
)

// 事件证据里的全部线索行（平台告警 + 线索标签，已按 id 去重），带原始线索标签供节点面板展开。
export function smartEventAlarms(event, range) {
  return eventAlarmRows(event).map(row => {
    const at = toTime(row.time)
    return {
      ...row, id: `clue:${row.key}`, at,
      outside: at !== null && !!range && (at < range.start || at > range.end),
    }
  })
}

// 时序证据浮窗：同一告警类型的多条线索折叠为一组，默认收起；单条或没有类型的线索保持原样，
// 其余节点仍在首次出现的位置按时间顺序穿插。
const clueGroupOf = node => (node?.kind === 'clue' && String(node.type || '').trim() ? `clue:${String(node.type).trim()}` : '')
export function foldClueNodes(nodes = []) {
  return foldNodes(nodes, clueGroupOf)
}

// 固定弹窗的条目：同类线索折成组，成串的安防抓拍也折成一组（展开后才逐条加载图片）
export function foldPopupNodes(nodes = []) {
  return foldNodes(nodes, node => clueGroupOf(node) || videoGroupOf(node))
}

const clueRows = event => eventAlarmRows(event).map(row => {
  const tag = (event?.clue_tags || []).find(item =>
    String(item?.clue_id || item?.tag_id) === String(row.key))
  return { ...row, tag }
})

// 结论区块的事件类型是短词（如「疑似仪器故障」），作为无 ai_event_type 时的兜底。
const reviewEventType = review => {
  for (const section of Array.isArray(review?.sections) ? review.sections : []) {
    for (const field of Array.isArray(section?.fields) ? section.fields : []) {
      if (String(field?.key || '').trim() !== 'event_type') continue
      const value = String(field?.value || '').trim()
      if (value) return value
    }
  }
  return ''
}

// 系统与人的全部带时间事实 → 时间线节点。
export function buildSmartEventNodes({ event, review, evidencePackage } = {}) {
  const nodes = []

  const clues = clueRows(event)
  // 同日归并的合规线索可能早于或晚于触发告警，不能按列表顺序选取。
  const alarms = clues.filter(row => row.tag?.tag_category !== '合规' && row.tag?.tag_source !== '合规记录')
  const trigger = alarms.find(row => `alarm:${row.key}` === event?.event_id || row.key === event?.event_id)
    || alarms.find(row => toTime(row.time) === toTime(event?.event_start_time))
  for (const row of clues) {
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
      trigger: row === trigger,
      title: clueTitle(row),
      type: row.type,
      content: row.content,
      source: row.tag?.tag_source || '',
      category: row.tag?.tag_category || '',
      tone: 'clue',
      core: true,
    })
  }

  // 研判轮次：历史轮 + 当前轮（ai_judgment 就是最新一轮的结论）；结果短词取各轮落库的事件类型
  const history = Array.isArray(event?.judgment_history) ? event.judgment_history : []
  const rounds = [
    ...history,
    ...(event?.ai_judgment?.final_response
      ? [{
        ...event.ai_judgment,
        round: history.length + 1,
        event_type: event.ai_judgment.event_type || event.ai_event_type
          || event.ai_structured_judgment?.event_type || reviewEventType(review),
      }]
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
      result: String(round.event_type || '').trim(),
      tone: 'judge',
      core: true,
    })
  })

  // 质控记录：证据包只保留严重告警类型，出现在时间线上即需要解释的质控事实
  const qcRows = evidencePackage?.sources?.qc_history?.data
  ;(Array.isArray(qcRows) ? qcRows : []).forEach((row, index) => {
    if (!row || typeof row !== 'object') return
    if (row.orderType === 'Fault') return
    const start = toTime(row.createTime) ?? toTime(row.Create_Time) ?? toTime(row.startTime)
    if (start === null) return
    const result = qcResultOf(row)
    const outcome = qcOutcome(result)
    nodes.push({
      id: `qc:${index}`,
      kind: 'qc',
      side: TIMELINE_SIDES.SYSTEM,
      origin: 'system',
      start,
      end: null,
      at: start,
      title: String(row.missionName || row.qcType || row.task_type_name || '质控任务').trim(),
      resultText: result || '结果未知',
      station: String(row.stationName || '').trim(),
      outcome,
      tone: outcome,
      core: outcome === 'fail',
      // 质控任务标识：点「查看质控详情」时按它现查执行步骤、日志与曲线（接口只认证据里出现过的任务）
      taskId: String(row.rId ?? '').trim(),
    })
  })

  // 数采告警（采集时已过噪声过滤）：数采、仪器类线索常在这里有更早的记录
  const acquisitionRows = evidencePackage?.sources?.acquisition_alarm?.data
  ;(Array.isArray(acquisitionRows) ? acquisitionRows : []).forEach((row, index) => {
    if (!row || typeof row !== 'object') return
    const start = toTime(row.lauchTime) ?? toTime(row.lastDetectTime) ?? toTime(row.resumeTime)
    if (start === null) return
    const end = toTime(row.resumeTime)
    const title = String(row.descriptionDE || row.typeStr || '数采告警').trim()
    nodes.push({
      id: `acquisition:${row.id ?? index}`,
      kind: 'acquisition',
      side: TIMELINE_SIDES.SYSTEM,
      origin: 'system',
      start,
      end: end != null && end > start ? end : null,
      at: start,
      title,
      type: String(row.typeStr || '').trim(),
      source: String(row.source || '').trim(),
      status: String(row.processStatusStr || '').trim(),
      tone: 'clue',
      core: isDataAnomalyAlarm(title),
    })
  })

  // 仪器状态按异常采样点落节点；first_t/last_t 只是查询范围，不代表异常发生时间。
  const instrumentData = evidencePackage?.sources?.instrument_status?.data
  const instrumentResolutions = ['five_minute', 'hour']
    .filter(resolution => Array.isArray(instrumentData?.[resolution]?.series))
    .map(resolution => [resolution, instrumentData[resolution].series])
  if (Array.isArray(instrumentData?.series)) instrumentResolutions.push(['legacy', instrumentData.series])
  if (Array.isArray(instrumentData)) instrumentResolutions.push(['legacy', instrumentData])
  const instrumentPoints = new Map()
  for (const [resolution, rows] of instrumentResolutions) {
    rows.forEach((row, index) => {
      if (!row || typeof row !== 'object') return
      const rawAbnormal = Array.isArray(row.abnormal) ? row.abnormal
        : (row.mark && String(row.mark).trim().toUpperCase() !== 'N' ? [row] : [])
      for (const point of rawAbnormal) {
        if (!point || typeof point !== 'object') continue
        const at = firstTime(point, ['t', 'timePoint', 'time', 'TimePoint'])
        if (at === null) continue
        const pollutant = String(row.p || row.pollutantName || point.pollutantName || '').trim()
        const param = String(row.param || row.statusName || point.statusName || '').trim()
        const pointKey = `${resolution}:${pollutant}:${param}:${at}`
        const existing = instrumentPoints.get(pointKey)
        if (existing) {
          existing.abnormal.push({ t: point.t ?? point.timePoint ?? point.time, v: point.v ?? point.moniterValue, m: point.m ?? point.mark })
          continue
        }
        const abnormal = [{ t: point.t ?? point.timePoint ?? point.time, v: point.v ?? point.moniterValue, m: point.m ?? point.mark }]
        instrumentPoints.set(pointKey, {
          id: `instrument:${pointKey}`,
          kind: 'instrument',
          side: TIMELINE_SIDES.SYSTEM,
          origin: 'system',
          source: '仪器状态',
          resolution,
          start: at,
          end: null,
          at,
          title: [pollutant, param].filter(Boolean).join(' · ') || '仪器状态异常',
          pollutant,
          param,
          abnormal,
          unit: String(row.unit || point.targetUnit || '').trim(),
          tone: 'uncertain',
          core: INSTRUMENT_FLOW_PARAM.test(param),
        })
      }
    })
  }
  nodes.push(...instrumentPoints.values())

  // 动力环境告警是独立事实节点；仅消费带可靠发生时间的异常告警并按来源 ID 去重。
  const environmentSource = evidencePackage?.sources?.environment
  const environmentData = environmentSource?.data
  const environmentRows = Array.isArray(environmentData?.list) ? environmentData.list
    : (Array.isArray(environmentData?.rows) ? environmentData.rows : (Array.isArray(environmentData) ? environmentData : []))
  const environmentAlarms = [
    ...environmentRows.map((row, index) => ({ row, key: stableRecordId(row, `history:${index}`), source: 'environment' })),
    ...(Array.isArray(environmentSource?.gate?.alarms) ? environmentSource.gate.alarms : [])
      .map((row, index) => ({ row, key: stableRecordId(row, `gate:${index}`), source: 'gate' })),
  ]
  const seenEnvironment = new Set()
  environmentAlarms.forEach(({ row, key, source }, index) => {
    if (!row || typeof row !== 'object' || seenEnvironment.has(key)) return
    const start = firstTime(row, ['lauchTime', 'LauchTime', 'alarmTime', 'AlarmTime', 'eventTime', 'Event_Time', 'createTime', 'Create_Time', 'timePoint', 'time'])
    if (start === null) return
    seenEnvironment.add(key)
    const end = firstTime(row, ['resumeTime', 'ResumeTime', 'endTime', 'EndTime'])
    nodes.push({
      id: `environment:${key}`,
      kind: 'environment',
      side: TIMELINE_SIDES.SYSTEM,
      origin: 'system',
      source: '动力环境告警',
      start,
      end: end !== null && end > start ? end : null,
      at: start,
      title: clampText(row.descriptionDE || row.DescriptionDE || row.description || row.typeStr || row.type || row.alarmName || '动力环境异常', 40),
      description: String(row.descriptionDE || row.DescriptionDE || row.description || row.alarmContent || row.content || '').trim(),
      status: String(row.processStatusStr || row.ProcessStatusStr || row.status || row.alarmStatus || '').trim(),
      record: row,
      recordSource: source,
      tone: 'clue',
      core: false,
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
      core: tone === 'exclude' || tone === 'uncertain',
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
      core: false,
    })
  })

  // 门禁记录：人员进出站房的物理事实，研判「人员进入采样区」类线索的关键证据
  const doorData = evidencePackage?.sources?.door?.data
  const doorRows = Array.isArray(doorData?.list) ? doorData.list : (Array.isArray(doorData) ? doorData : [])
  doorRows.forEach((row, index) => {
    if (!row || typeof row !== 'object') return
    const start = toTime(row.eventTime) ?? toTime(row.EventTime) ?? toTime(row.Event_Time)
      ?? toTime(row.swipeTime) ?? toTime(row.openTime) ?? toTime(row.time)
    if (start === null) return
    const person = String(row.personName || row.PersonName || row.employeeName || row.staffName || row.name || row.Name || '').trim()
    const direction = String(row.direction || row.Direction || '').trim()
    const eventType = String(row.eventName || row.EventName || row.eventType || row.EventType || row.accessType || row.openType || '').trim()
    const doorName = String(row.doorName || row.DoorName || row.devName || row.DevName || row.deviceName || row.channelName || row.readerName || row.pointName || '').trim()
    nodes.push({
      id: `door:${row.eventId || row.event_id || index}`,
      kind: 'door',
      side: TIMELINE_SIDES.PEOPLE,
      origin: 'system',
      start,
      end: null,
      at: start,
      title: [person || '门禁记录', direction || eventType].filter(Boolean).join(' '),
      doorName,
      eventType,
      who: person,
      personName: person,
      tone: 'process',
      core: true,
    })
  })

  // 安防告警：源库 VDO_Alarm 的人脸抓拍/行为分析记录，带抓拍图片（image_path 或按 alarm_id 现取）
  const videoData = evidencePackage?.sources?.video?.data
  const videoRows = Array.isArray(videoData?.list) ? videoData.list : (Array.isArray(videoData) ? videoData : [])
  videoRows.forEach((row, index) => {
    if (!row || typeof row !== 'object') return
    const start = toTime(row.captured_at) ?? toTime(row.alarm_time) ?? toTime(row.time)
    if (start === null) return
    const eventType = String(row.event_type || '').trim()
    const eventTypeLabel = String(row.event_type_label || eventType || '安防告警').trim()
    const cameraName = String(row.camera_name || '').trim()
    const alarmId = row.alarm_id ?? row.id ?? index
    nodes.push({
      id: `video:${alarmId}`,
      kind: 'video',
      side: TIMELINE_SIDES.SYSTEM,
      origin: 'system',
      start,
      end: null,
      at: start,
      title: clampText([eventTypeLabel, cameraName].filter(Boolean).join(' · ') || '安防告警', 48),
      eventType,
      eventTypeLabel,
      cameraName,
      cameraIndexCode: String(row.camera_index_code || '').trim(),
      alarmId,
      imagePath: String(row.image_path || '').trim(),
      imageAvailable: row.image_available === true || Boolean(row.image_path),
      processResult: String(row.process_result || '').trim(),
      processUserName: String(row.process_user_name || '').trim(),
      tone: 'clue',
      core: true,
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
      core: CORE_OPERATIONS.has(record.action),
    })
  })

  // 告警推送：推给运维单位微信群的每条消息（合并后一条一个节点）；群名、送达状态、合并条数进摘要，
  // 推送正文（后端按 message_id 从推送队列取回的群消息原文）进 content，点开固定弹窗展示
  ;(event?.alarm_pushes || []).forEach(push => {
    const at = toTime(push?.queued_at)
    if (at === null || !push?.message_id) return
    const group = String(push.group || '').trim()
    const delivery = String(push.delivery || '').trim()
    const judgment = String(push.judgment || '').trim()
    nodes.push({
      id: `push:${push.message_id}`,
      kind: 'alarm_push',
      side: TIMELINE_SIDES.PEOPLE,
      origin: 'system',
      start: at,
      end: null,
      at,
      title: '推送告警',
      summary: [
        group,
        PUSH_DELIVERY_LABELS[delivery] || '',
        Number(push.count || 0) > 1 ? `合并 ${push.count} 条` : '',
        PUSH_JUDGMENT_LABELS[judgment] || '',
      ].filter(Boolean).join(' · '),
      content: String(push.content || '').trim(),
      who: '',
      group,
      delivery,
      judgment,
      tagIds: Array.isArray(push.tag_ids) ? push.tag_ids : [],
      tone: 'process',
      core: true,
    })
  })

  // 已关联工单按实际提交时间展示各轮处理和复核。
  Object.values(event?.app_fault_orders || {}).forEach((order, index) => {
    if (!order || typeof order !== 'object') return
    if ((order.match && order.match !== 'station_day_device') || order.fault_relation === '不同故障' || order.orderStatus === 'Invalid') return
    const code = String(order.workingOrderCode || `order-${index}`)
    const createdAt = toTime(order.createTime)
    if (createdAt !== null) {
      nodes.push({
        id: `order:${code}:create`,
        kind: 'app_order',
        side: TIMELINE_SIDES.PEOPLE,
        origin: 'system',
        start: createdAt,
        end: null,
        at: createdAt,
        title: '运维建单',
        summary: [code, String(order.orderTitle || '').trim(), String(order.orderStatusStr || order.orderStatus || '').trim()]
          .filter(Boolean).join(' · '),
        who: String(order.creator || '').trim(),
        orderCode: code,
        orderContent: String(order.orderContent || '').trim(),
        tone: 'process',
        core: true,
      })
    }
    const forms = Array.isArray(order.forms) ? order.forms : []
    const submitted = new Set(forms.map(form => toTime(form?.processed_at)))
    reviewRounds(order.rounds).forEach((row, i) => {
      const at = toTime(row.at)
      const process = row.stage === 'process'
      if (process && submitted.has(at)) return
      const stage = row.stage === 'approve' ? '省中心复核' : '运维单位复核'
      const result = row.passed === true ? '通过' : row.passed === false ? '退回' : '结果待核实'
      nodes.push({
        id: `order:${code}:${row.stage}:${i}`, kind: process ? 'order_form' : 'order_review', stage: row.stage,
        side: TIMELINE_SIDES.PEOPLE, origin: 'system', start: at, end: null, at,
        title: process ? '提交处理' : `${stage} · ${result}`,
        summary: [code, row.note].filter(Boolean).join(' · '), who: row.actor || '',
        orderCode: code, tone: 'process', core: true,
      })
    })
    forms.forEach((form, formIndex) => {
      const at = toTime(form?.processed_at)
      if (at === null) return
      const processText = Number(form.remote) ? '远程处理' : String(form.process_type_label || '').trim()
      nodes.push({
        id: `order:${code}:form:${form.step || formIndex}`,
        kind: 'order_form',
        side: TIMELINE_SIDES.PEOPLE,
        origin: 'system',
        start: at,
        end: null,
        at,
        title: '提交处理',
        summary: [String(form.remark || '').trim() || '未填处理说明', processText].filter(Boolean).join(' · '),
        who: String(form.operator || '').trim(),
        remark: String(form.remark || '').trim(),
        processType: processText,
        changeDevice: String(form.change_device || '').trim(),
        orderCode: code,
        tone: 'process',
        core: true,
      })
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

// ---- 小时曲线行的数据整理 ----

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
  const fromPolicy = Array.isArray(policy) ? policy.find(item => pollutantByCode(normalizePollutantCode(item))) : null
  if (fromPolicy) return pollutantByCode(normalizePollutantCode(fromPolicy))
  const text = `${event?.alarm_content || ''} ${event?.event_name || ''} ${event?.ai_diagnosis_note || ''}`
  const hit = text.toUpperCase().match(/PM2\.5|PM10|SO2|NO2|O3|CO/)
  if (hit) return pollByCode[hit[0]]
  return null
}

const numberText = value => {
  const number = Number(value)
  if (!Number.isFinite(number)) return String(value ?? '').trim()
  return String(Math.round(number * 1000) / 1000)
}

// 污染物代码的几种写法归一（PM2_5 / PM25 / pm2.5 → PM2.5）
function normalizePollutantCode(value) {
  return String(value ?? '').trim().toUpperCase().replace(/₂/g, '2').replace(/₃/g, '3')
    .replace(/^PM2_5$/, 'PM2.5').replace(/^PM25$/, 'PM2.5')
}

// 目标污染物（去重、按给出顺序）：采集策略指认的优先，没有时从文本里认一个，都认不出返回空数组。
export function smartEventTargetCodes(event, evidencePackage) {
  const policy = evidencePackage?.collection_policy?.instrument_target_pollutants
  const fromPolicy = (Array.isArray(policy) ? policy : [])
    .map(item => pollutantByCode(normalizePollutantCode(item))).filter(Boolean).map(item => item.code)
  if (fromPolicy.length) return [...new Set(fromPolicy)]
  const hit = targetPollutant(event, evidencePackage)
  return hit ? [hit.code] : []
}

// ---- 工作台时序图：节点图标、AI 脉络挂载、横轴范围、曲线行 ----

// 节点图标集：24×24 线性图标（currentColor 描边，stroke-width 2、圆头圆角），键即 smartEventNodeIcon
// 返回的 icon。emoji 在 Windows 上渲染成彩色系统字形，与节点的低饱和配色冲突且跨平台不一致，
// 换成单色 SVG 后图标随 data-kind 配色走，图例、节点、浮窗同一套形状。
export const SMART_EVENT_ICON_PATHS = Object.freeze({
  zap: 'M13 2 3 14h9l-1 8 10-12h-9l1-8z',
  alert: 'm21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z M12 9v4 M12 17h.01',
  trending: 'M22 7l-8.5 8.5-5-5L2 17 M16 7h6v6',
  sparkles: 'M12 2 15 9 22 12 15 15 12 22 9 15 2 12 9 9Z',
  check: 'M4.5 12.5 9.5 17.5 19.5 6.5',
  x: 'M6 6l12 12 M18 6 6 18',
  radio: 'M4.9 19.1C1 15.2 1 8.8 4.9 4.9 M7.8 16.2c-2.3-2.3-2.3-6.1 0-8.5 M16.2 7.8c2.3 2.3 2.3 6.1 0 8.5 M19.1 4.9C23 8.8 23 15.1 19.1 19.1 M12 10a2 2 0 1 0 0 4 2 2 0 0 0 0-4z',
  wrench: 'M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z',
  clipboard: 'M8 4H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2h-2 M9 4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v1a1 1 0 0 1-1 1h-4a1 1 0 0 1-1-1z M9 12h6 M9 16h4',
  door: 'M18 20V6a2 2 0 0 0-2-2H8a2 2 0 0 0-2 2v14 M2 20h20 M14 12v.01',
  video: 'M15 10l5-3v10l-5-3 M3 7a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z',
  table: 'M4 5.5A1.5 1.5 0 0 1 5.5 4h13A1.5 1.5 0 0 1 20 5.5v13a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 4 18.5z M4 10h16 M10 10v10',
  send: 'M22 2 11 13 M22 2l-7 20-4-9-9-4z',
  tag: 'M5 3h14v18H5z M9 8h6 M9 12h6 M9 16h3',
  message: 'M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z',
  archive: 'M3 4h18v4H3z M5 8v11a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8 M10 12h4',
  sliders: 'M21 4H14 M10 4H3 M14 2v4 M21 12H12 M8 12H3 M8 10v4 M21 20H16 M12 20H3 M16 18v4',
  dot: 'M12 9.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z',
})

// 事件节点的分类图标与色调：不点开浮窗也能认出节点类型。kind 同时用作样式钩子。
export function smartEventNodeIcon(node = {}) {
  const id = String(node.id || '')
  if (id.startsWith('chain:onset:')) return { kind: 'onset', icon: 'zap', label: '异常开始' }
  if (id.startsWith('chain:recovered:')) return { kind: 'recovered', icon: 'trending', label: '数据恢复' }
  if (node.kind === 'clue') return { kind: 'clue', icon: 'alert', label: '告警线索' }
  if (node.kind === 'judgment') return { kind: 'judgment', icon: 'sparkles', label: 'AI 研判' }
  if (node.kind === 'qc') {
    return node.outcome === 'fail'
      ? { kind: 'qc-fail', icon: 'x', label: '质控不合格' }
      : { kind: 'qc', icon: 'check', label: '质控合格' }
  }
  if (node.kind === 'acquisition') return { kind: 'acquisition', icon: 'radio', label: '数采告警' }
  if (node.kind === 'instrument') return { kind: 'instrument', icon: 'wrench', label: '仪器异常' }
  if (node.kind === 'environment') return { kind: 'environment', icon: 'radio', label: '动力环境异常' }
  if (node.kind === 'compliance') return { kind: 'compliance', icon: 'clipboard', label: '运维工单' }
  if (node.kind === 'door') return { kind: 'door', icon: 'door', label: '门禁记录' }
  if (node.kind === 'video') return { kind: 'video', icon: 'video', label: '安防告警' }
  if (node.kind === 'disposition') return { kind: 'disposition', icon: 'table', label: '数据处置' }
  if (node.kind === 'alarm_push') return { kind: 'push', icon: 'send', label: '推送告警' }
  if (node.kind === 'app_order') return { kind: 'order', icon: 'clipboard', label: '运维建单' }
  if (node.kind === 'order_review') return { kind: node.stage, icon: 'clipboard', label: node.title }
  if (node.kind === 'order_form') return { kind: 'submit', icon: 'check', label: '提交处理' }
  if (node.kind === 'operation') {
    if (node.action === 'dispatch_order') return { kind: 'dispatch', icon: 'send', label: '派单处置' }
    if (node.action === 'platform_dispatch' || node.action === 'platform_order_sync') return { kind: 'platform', icon: 'tag', label: '平台工单' }
    if (node.action === 'event_feedback') return { kind: 'feedback', icon: 'message', label: '事件反馈' }
    if (node.action === 'archive_event') return { kind: 'closed', icon: 'archive', label: '归档' }
    return { kind: 'operation', icon: 'sliders', label: '处置操作' }
  }
  return { kind: 'other', icon: 'dot', label: '事件' }
}

// 事件带标题行的图例：默认显示的核心节点的图标与简称（其余节点在「更多事件」里，不占这行）
export const SMART_EVENT_NODE_LEGEND = Object.freeze([
  { kind: 'onset', icon: 'zap', short: '异常开始' },
  { kind: 'clue', icon: 'alert', short: '告警线索' },
  { kind: 'recovered', icon: 'trending', short: '数据恢复' },
  { kind: 'judgment', icon: 'sparkles', short: 'AI 研判' },
  { kind: 'push', icon: 'send', short: '推送告警' },
  { kind: 'order', icon: 'clipboard', short: '运维建单' },
  { kind: 'submit', icon: 'check', short: '提交处理' },
  { kind: 'review', icon: 'clipboard', short: '运维单位复核' },
  { kind: 'approve', icon: 'clipboard', short: '省中心复核' },
  { kind: 'feedback', icon: 'message', short: '事件反馈' },
  // 历史事件上的派单与平台工单节点（新流程不再产生）
  { kind: 'dispatch', icon: 'send', short: '派单处置' },
  { kind: 'platform', icon: 'tag', short: '平台工单' },
])

// 节点图例顺序：先沿用核心节点图例，再补上其余会出现的类型，只列当前事件实际有的类型。
const SMART_EVENT_LEGEND_ORDER = Object.freeze([
  ...SMART_EVENT_NODE_LEGEND.map(item => item.kind),
  'video', 'door', 'qc-fail', 'disposition', 'closed', 'operation', 'qc',
  'acquisition', 'instrument', 'environment', 'compliance', 'other',
])
const SMART_EVENT_LEGEND_RANK = new Map(SMART_EVENT_LEGEND_ORDER.map((kind, index) => [kind, index]))

// 事件节点的类型图例：每种实际出现的节点类型出一条（图标与简称取节点自身口径），供时间线切换显示/隐藏。
export function smartEventLegend(events = []) {
  const byKind = new Map()
  for (const node of Array.isArray(events) ? events : []) {
    if (!node) continue
    const info = smartEventNodeIcon(node)
    if (!byKind.has(info.kind)) byKind.set(info.kind, { kind: info.kind, icon: info.icon, label: info.label })
  }
  return [...byKind.values()].sort((left, right) =>
    (SMART_EVENT_LEGEND_RANK.get(left.kind) ?? SMART_EVENT_LEGEND_ORDER.length)
    - (SMART_EVENT_LEGEND_RANK.get(right.kind) ?? SMART_EVENT_LEGEND_ORDER.length))
}

// ---- AI 研判 → 事件脉络节点 ----
//
// 只走结构化（输出契约的「事件脉络」区块），确定性挂载：LLM 为每个脉络节点写一条解读，
// key 固定为 event_<节点>[@<时刻>]，同 key 只能一条（后端把带 key 的字段当结果字段，重复即校验失败）。
// - 带时刻的节点（onset 异常开始 / recovered 数据恢复，时刻是 AI 从监测数据判定的）：按给定时刻
//   合成 chain 节点，与下方曲线共用同一横轴；不与线索等记录节点同刻合并，保证节点始终单独显示、
//   可定位；
// - 不带时刻的解读（告警与数据、成因、数据影响）挂到最新一轮研判节点上。
// 存量研判没有这一区块时不做文本匹配兜底（宁缺毋错）：节点上不显示 AI 解读，内容去「完整意见」看。
// 挂不上节点的与其余区块留在 rest，由「完整意见」弹窗展示，不丢内容。
// 只认「事件脉络」约定的五个节点；其余带 event_ 前缀的 key（如事件结论区块的 event_type）不参与挂载
const NARRATIVE_KEY = /^event_(onset|recovered|alarm|cause|impact)(?:@(.+))?$/
const NARRATIVE_CHAIN_TITLES = { onset: '异常开始', recovered: '数据恢复' }

export function smartEventNarrative(sections = [], events = []) {
  const byNode = {}
  const rest = []
  const live = (Array.isArray(sections) ? sections : []).filter(section => section && Array.isArray(section.fields))
    .map(section => ({
      title: section.title,
      fields: section.fields.filter(field => field && String(field.value ?? '').trim() && String(field.key || '').trim()),
    }))
    .filter(section => section.fields.length)
  const keep = (title, field) => {
    let group = rest.find(item => item.title === title)
    if (!group) rest.push(group = { title, fields: [] })
    group.fields.push({ label: String(field.label || '').trim(), value: String(field.value).trim() })
  }
  const latestJudgment = events.filter(node => node.kind === 'judgment').at(-1)
  const conclusionFields = live.find(section => section.title === '事件结论')?.fields || []
  const conclusion = conclusionText(conclusionFields)
  const eventType = String(conclusionFields.find(field => String(field.key || '').trim() === 'event_type')?.value || '').trim()
  const structured = live.some(section => section.fields.some(field => NARRATIVE_KEY.test(String(field.key).trim())))
  if (!structured) {
    for (const section of live) for (const field of section.fields) keep(section.title, field)
    return { byNode, rest, nodes: [], structured: false, judgmentId: latestJudgment?.id, conclusion, eventType }
  }

  const attach = (node, text) => {
    if (!byNode[node.id]) byNode[node.id] = { title: node.title, text }
    else if (!byNode[node.id].text.includes(text)) byNode[node.id].text += `\n${text}`
  }
  const nodes = []
  for (const section of live) {
    for (const field of section.fields) {
      const [, stage, rawAt] = NARRATIVE_KEY.exec(String(field.key).trim()) || []
      const text = String(field.value).trim()
      if (!stage) {
        keep(section.title, field)
        continue
      }
      const at = rawAt ? toTime(rawAt) : null
      if (at !== null) {
        // 异常开始/数据恢复独立成节点，即使与线索告警同刻也不合并，用户才能在关键节点行直接看到
        const node = {
          id: `chain:${stage}:${at}`, stage, title: NARRATIVE_CHAIN_TITLES[stage] || stage,
          kind: 'chain', origin: 'ai', tone: 'chain', at, start: at, end: null, core: true, remark: '',
        }
        nodes.push(node)
        attach(node, text)
        continue
      }
      if (latestJudgment) attach(latestJudgment, text)
      else keep(section.title, field)
    }
  }
  nodes.sort((left, right) => left.at - right.at)
  return { byNode, rest, nodes, structured: true, judgmentId: latestJudgment?.id, conclusion, eventType }
}

// 事件带的全部节点：记录节点 + AI 脉络合成的节点，按时间排序。
// 同刻时合成的脉络节点排在记录节点前（关键节点行与浮窗里先看到它）；事件带合并组的领头图标另由
// smartEventGroups 按类型优先级选。
export function smartEventChainEvents(nodes, narrative) {
  return [...(Array.isArray(nodes) ? nodes : []), ...((narrative && narrative.nodes) || [])]
    .sort((left, right) => left.at - right.at
      || (left.kind === 'chain' ? 0 : 1) - (right.kind === 'chain' ? 0 : 1))
}

// 合并组领头图标的优先级（键即 smartEventNodeIcon 的 kind）。屏幕上挨近的节点并成一簇、只画一个图标：
// 先画人要一眼看到的关键时刻与处置（异常开始 → 数据恢复 → 安防告警 → 门禁 → 派单等处置操作），
// 说明「数据怎么异常」的线索（告警、数采、仪器、质控）排在后面，点开浮窗仍是这一簇的全部节点。
// 同级取时间最早的：表里没有的类型（告警线索、数采、仪器等）互相同级，只有质控不合格仍先于它们（沿用原先的领头规则）。
const LEAD_PRIORITY = Object.freeze({
  onset: 0, recovered: 1, video: 2, door: 3, dispatch: 4, platform: 4, push: 4, order: 4, submit: 4, review: 4, approve: 4,
  feedback: 4, closed: 4, operation: 4, judgment: 5, disposition: 6, 'qc-fail': 7,
})

// 事件带的分组：分簇与工单审核同一套（按屏幕距离，见 faultEventGroups），领头图标按 LEAD_PRIORITY 选，
// 组的时刻跟着领头节点走。
export function smartEventGroups(events, range, width) {
  const rankOf = node => LEAD_PRIORITY[smartEventNodeIcon(node).kind] ?? 9
  return faultEventGroups(events, range, width).map(group => {
    const lead = group.nodes.reduce((best, node) => (rankOf(node) < rankOf(best) ? node : best))
    return lead === group.lead ? group : { ...group, lead, at: lead.at }
  })
}

// 摊开成独立标记的关键节点类型；线索类（告警、数采、仪器、质控）留在簇标记里
const SMART_KEY_KINDS = new Set([
  'onset', 'recovered', 'video', 'door', 'dispatch', 'platform', 'push', 'order', 'submit', 'review', 'approve',
  'feedback', 'closed', 'operation', 'judgment', 'disposition',
])
// 人在现场与处置画在轴线下方；数据（异常开始/数据恢复）、AI 研判、数据处置与线索在上方
const SMART_BELOW_KINDS = new Set(['video', 'door', 'dispatch', 'platform', 'push', 'order', 'submit', 'review', 'approve', 'feedback', 'closed', 'operation'])

// 事件带的标记：先按屏幕距离并簇，再把簇里的关键节点摊开成独立标记、上下错行（见 spreadEventMarkers），
// 不点开就能逐个看到；返回 { list, above, below }（上下各用了几行）。
export function smartEventMarkers(events, range, width) {
  const kindOf = node => smartEventNodeIcon(node).kind
  return spreadEventMarkers(smartEventGroups(events, range, width), range, {
    rankOf: node => LEAD_PRIORITY[kindOf(node)] ?? 9,
    keyOf: node => (SMART_KEY_KINDS.has(kindOf(node)) ? kindOf(node) : null),
    sideOf: node => (SMART_BELOW_KINDS.has(kindOf(node)) ? 'below' : 'above'),
    width,
  })
}

// 最新一轮的结构化结论按契约字段取值，不依赖标签名或是否有事件脉络解读。
const CONCLUSION_FIELDS = [['event_type', '事件类型'], ['data_impact', '数据影响'], ['suggested_level', '等级']]
function conclusionText(fields) {
  const values = new Map(fields.map(field => [String(field.key).trim(), String(field.value).trim()]))
  return CONCLUSION_FIELDS.map(([key, label]) => values.get(key) ? `${label}：${values.get(key)}` : '').filter(Boolean).join('；')
}

// 研判逐轮展示，门禁、抓拍仍按组展示；抓拍浮窗不带图（点开弹窗后才看抓拍），派单处置只给标题不给摘要与操作人。
// 推送告警与各轮研判的标题、时间同一行；研判浮窗只展示结果短词（事件类型），不铺研判正文与结构化结论。
const INLINE_TIME_KINDS = new Set(['push', 'judgment'])
export function smartEventCallouts(markers, range, width, narrative = {}, heights) {
  const byNode = narrative.byNode || narrative
  const callouts = []
  const rankOf = node => LEAD_PRIORITY[smartEventNodeIcon(node).kind] ?? 9
  const pick = nodes => nodes.reduce((best, node) => (rankOf(node) < rankOf(best) ? node : best))
  const sideOfKind = kind => (SMART_BELOW_KINDS.has(kind) ? 'below' : 'above')
  const push = (kind, nodes, marker) => {
    if (kind === 'judgment' && nodes.length > 1) {
      for (const node of nodes) push(kind, [node], marker)
      return
    }
    const lead = pick(nodes)
    const count = nodes.length
    let text = ''
    if (kind === 'onset' || kind === 'recovered') text = byNode[lead.id]?.text || ''
    else if (kind === 'judgment') {
      text = String(lead.result || '').trim()
        || (narrative.judgmentId === lead.id ? String(narrative.eventType || '').trim() : '')
        || '已研判'
    } else if (kind === 'door' || kind === 'video') text = recordCalloutText(kind, lead, count)
    // 派单处置与平台工单只给标题（「…工单 · 操作人」的摘要没有观察价值），数据处置同理
    else if (kind !== 'disposition' && kind !== 'dispatch' && kind !== 'platform') text = [lead.summary, lead.who].filter(Boolean).join(' · ')
    const inlineTime = INLINE_TIME_KINDS.has(kind)
    callouts.push({
      id: kind === 'judgment' ? `callout:${lead.id}` : `callout:${marker.kind ? '' : `${kind}:`}${marker.id}`, kind, nodes, lead, count, text,
      title: kind === 'video' ? lead.eventTypeLabel || '安防告警'
        : kind === 'door' ? doorCalloutTitle(lead) : lead.title,
      at: lead.at, markerAt: marker.at, row: marker.row,
      side: marker.row < 0 ? 'above' : marker.row > 0 ? 'below' : sideOfKind(kind),
      cluster: marker.cluster || marker.id, inlineTime, ...calloutSize({ text, inlineTime }),
    })
  }
  for (const marker of markers.list) {
    if (marker.kind) {
      if (SMART_KEY_KINDS.has(marker.kind)) push(marker.kind, marker.nodes, marker)
      continue
    }
    const byKind = new Map()
    for (const node of marker.nodes) {
      const kind = smartEventNodeIcon(node).kind
      if (SMART_KEY_KINDS.has(kind)) byKind.set(kind, [...(byKind.get(kind) || []), node])
    }
    for (const [kind, nodes] of byKind) push(kind, nodes, marker)
  }
  callouts.sort((left, right) => left.at - right.at)
  return layoutCallouts(callouts, { range, width, heights, aboveRows: markers.above, belowRows: markers.below })
}

// 时序图的横轴：证据包的事件自然日窗口；没有窗口时退到事件时间所在自然日（smartEventRange）。
// 当天尚未结束时（当前时刻落在窗口内）右端截到当前时刻，避免把未来时段画成空白轴。
// 次日的派单、反馈这类窗口外的核心节点由事件带标题行的小标签承担。
export function smartEventReviewRange(event, evidencePackage, nodes = [], now = Date.now()) {
  const day = evidencePackage?.time_windows?.day
  const start = toTime(day?.start)
  const end = toTime(day?.end)
  const range = start !== null && end !== null && end > start
    ? timelineRange(start, end)
    : smartEventRange(event, nodes)
  if (range) {
    for (const node of nodes) {
      if (['app_order', 'order_form', 'order_review'].includes(node.kind) && node.start > range.end) {
        range.end = node.start
      }
    }
  }
  return range && now > range.start && now < range.end ? { ...range, end: now } : range
}

// 事件时段：图上高亮的范围。证据包的 time_windows.event 优先，缺失时退到事件的起止时间。
export function smartEventEvidenceWindow(event, evidencePackage) {
  const window = evidencePackage?.time_windows?.event
  const start = toTime(window?.start)
  const end = toTime(window?.end)
  if (start !== null && end !== null && end >= start) return { start, end }
  return smartEventWindow(event)
}

const TRACK_COLORS = Object.freeze({ PM10: '#246dba', 'PM2.5': '#0e8576', SO2: '#725bb5', NO2: '#aa581e', CO: '#a63e68', O3: '#417348' })
const PEER_COLOR = '#8a9bb0'

// 本站小时曲线：六项污染物各一行（目标污染物归 main，其余归 rest，由页面开关）；同区对比站的
// 同污染物小时值作为伴随曲线并进同一行（peers，单位一致，细线）。行首写事件时段内的峰值。
// peerRelation 是对比曲线的叫法：同区没有其他省控站时证据包回退取同市最近站（comparison_scope 标注），叫法随它走。
export function smartEventTracks({ hourlyRecords, comparisonRecords, range, window, targets = [], siteCode = '', peerRelation = '同区对比' } = {}) {
  if (!range) return { main: [], rest: [] }
  const inRange = time => time !== null && time >= range.start && time <= range.end
  const pointsOf = (rows, key) => (Array.isArray(rows) ? rows : []).flatMap(row => {
    const time = toTime(row?.timePoint) ?? toTime(row?.time)
    return inRange(time) ? [{ time: new Date(time).toISOString(), value: recordPollutant(row, key) }] : []
  })
  const seriesOf = points => {
    const samples = normalizeReviewPoints(points, 'hour')
    return { points, samples, hasData: samples.some(([, value]) => value !== null), readAt: new Map(samples) }
  }
  const peersOf = new Map()
  for (const row of Array.isArray(comparisonRecords) ? comparisonRecords : []) {
    const code = String(row?.stationCode || row?.code || '').trim()
    const name = String(row?.stationName || row?.name || '').trim()
    if (!code || !name || code === String(siteCode || '').trim()) continue
    if (!peersOf.has(code)) peersOf.set(code, { code, name, rows: [] })
    peersOf.get(code).rows.push(row)
  }
  const peakNotes = (code, unit, samples) => {
    if (!window) return []
    const peak = samples
      .filter(([time, value]) => value !== null && time >= window.start && time <= window.end)
      .reduce((best, item) => (!best || item[1] > best[1] ? item : best), null)
    return peak ? [{
      id: `peak:${code}`, flagged: false, text: `峰值 ${numberText(peak[1])} ${unit}`,
      title: `${fmtDayClock(peak[0])} 事件时段内的最高值`,
    }] : []
  }
  const tracks = POLLUTANT_KEYS.map(meta => {
    const series = seriesOf(pointsOf(hourlyRecords, meta.key))
    const notes = peakNotes(meta.code, meta.unit, series.samples)
    return {
      id: meta.code, code: meta.code, label: meta.code, unit: meta.unit, color: TRACK_COLORS[meta.code],
      ...series, intervals: [],
      notesBySource: notes.length ? [{ source: 'event', label: '事件时段', notes }] : [],
      peers: [...peersOf.values()].map(peer => ({
        id: `${meta.code}@${peer.code}`, label: peer.name, unit: meta.unit, color: PEER_COLOR, relation: peerRelation,
        ...seriesOf(pointsOf(peer.rows, meta.key)), intervals: [],
      })).filter(peer => peer.hasData),
    }
  })
  // 目标污染物恒留（空着也是一项结论：仪器故障、断数类事件的本站数据本身就是缺的）；其余指标有观测才出行
  const wanted = new Set(targets)
  const picked = tracks.filter(track => wanted.has(track.code))
  return picked.length
    ? { main: picked, rest: tracks.filter(track => !wanted.has(track.code) && track.hasData) }
    : { main: tracks.filter(track => track.hasData), rest: [] }
}

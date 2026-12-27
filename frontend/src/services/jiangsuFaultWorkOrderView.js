// 运维平台故障工单详单 → 左栏「原始工单」的只读派生：步骤条、工单信息、故障设备、
// 步骤处理（含按步骤挂的附件）、日志表。工单审核页与智能事件工作台共用同一份逻辑，
// 两边拿到同一形态的数据（order 清单字段 + wo/details/workFlowInfo/faultDevice/…）就出同一版式。
// 全部是纯函数：字段取值与版式假设集中在这里，页面组件只负责摆放。
import {
  woValueLabel, woDetailLabel, WO_FIELD_ORDER, WO_RAW_ENUM_KEYS, DEVICE_SECTION_LABELS,
  DETAIL_TIME_KEYS, DETAIL_USER_KEYS, DETAIL_CONTENT_KEYS, DETAIL_STEP_KEYS,
} from './jiangsuWorkOrderReviewLabels.js'

// 平台序列化残留（如 wo.stationCode = System.Collections.Generic.List`1[System.String]）不展示。
export const SERIALIZER_NOISE = /^System\./
// 平台时间串统一成 "YYYY-MM-DD HH:mm:ss"（去掉 T 与毫秒），与平台页面显示一致。
export const ISO_TIME = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$/
// 与后端 PROCESS_TYPE_LABELS 同源：故障处理节点的处理方式。
export const STEP_PROCESS_TYPE_LABELS = { 1: '现场维修', 2: '返厂维修', 3: '换回原机', 4: '其他' }
// 步骤条图标按 formCode 选（work-icon1~4 与平台同源）
export const STEP_ICON_BY_FORM = { CreateOrder: 1, FaultProcess: 2, FaultReview: 3, FaultApprove: 4 }
// 故障设备行照平台详情页固定四项；更换设备放回「故障处理」步骤内（平台 FaultStepList 同款）
export const FAULT_DEVICE_FIELDS = [
  ['deviceTypeName', '设备类型'],
  ['deviceBrand', '设备品牌'],
  ['deviceCode', '设备编号'],
  ['deviceModel', '设备型号'],
]

export function factValue(value) {
  if (typeof value === 'boolean') return value ? '是' : '否'
  const text = String(value)
  const time = text.match(ISO_TIME)
  if (time) return `${time[1]} ${time[2].length === 5 ? `${time[2]}:00` : time[2]}`
  return woValueLabel(text)
}

export function scalarFacts(source, excludeKeys = []) {
  if (!source || typeof source !== 'object') return []
  return Object.entries(source)
    .filter(([key, value]) => !excludeKeys.includes(key)
      && value != null && value !== '' && ['string', 'number', 'boolean'].includes(typeof value)
      // 有 *Str 中文字段时丢弃同名的枚举原值字段（orderType/orderStatus…）
      && !(WO_RAW_ENUM_KEYS.has(key) && source[`${key}Str`] != null))
    .map(([key, value]) => ({ key, label: woDetailLabel(key), value: factValue(value) }))
    .filter(item => item.label && !SERIALIZER_NOISE.test(item.value))
}

// 流程节点：详单里的 currentPoint / prevPoint 是节点 GUID，按 workFlowInfo.stepList 的
// guid→taskName 映射成平台页面显示的中文节点名。
export function workflowNodeNames(data) {
  return Object.fromEntries(
    (data?.workFlowInfo?.stepList || [])
      .filter(step => step?.guid)
      .map(step => [String(step.guid), String(step.taskName || '').trim()])
      .filter(([, name]) => name))
}

// 源平台详单结构：data.order（清单条目）+ data.wo（详单主表）；主表优先，清单补缺
export const mergeOrder = data => ({ ...(data?.order || {}), ...(data?.wo || {}) })

function byFieldOrder(left, right) {
  const leftIndex = WO_FIELD_ORDER.indexOf(left.key)
  const rightIndex = WO_FIELD_ORDER.indexOf(right.key)
  if (leftIndex >= 0 || rightIndex >= 0) {
    return (leftIndex < 0 ? WO_FIELD_ORDER.length : leftIndex)
      - (rightIndex < 0 ? WO_FIELD_ORDER.length : rightIndex)
  }
  return left.label.localeCompare(right.label, 'zh-Hans')
}

// 全部标量字段（调度中心详情页的「工单信息」事实列表）
export function orderFacts(data) {
  const merged = mergeOrder(data)
  const nodes = workflowNodeNames(data)
  const currentPoint = merged.currentPointName || nodes[String(merged.currentPoint || '')] || ''
  const prevPoint = nodes[String(merged.prevPoint || '')] || ''
  const resolved = [
    currentPoint ? { key: 'currentPointName', label: '当前节点', value: currentPoint } : null,
    prevPoint ? { key: 'prevPoint', label: '上一节点', value: prevPoint } : null,
  ].filter(Boolean)
  return [...resolved, ...scalarFacts(merged, ['currentPoint', 'prevPoint', 'currentPointName', 'stationCode'])]
    .sort(byFieldOrder)
    .slice(0, 32)
}

// 运维平台详情页「工单信息」分区（FaultOrder.vue 同款行名与行序）；平台详情页顶部的大标题
//（orderTypeStr）缩为居中小标题。
export function infoType(merged) {
  const raw = merged.orderTypeStr || merged.orderType
  if (raw == null || String(raw).trim() === '') return ''
  const text = factValue(raw)
  return SERIALIZER_NOISE.test(text) ? '' : text
}

export function infoFacts(merged, { siteName = '', title = '' } = {}) {
  const station = [merged.province, merged.city, merged.stationName || merged.siteName]
    .map(part => String(part ?? '').trim()).filter(Boolean)
  const rows = [
    { key: 'workingOrderCode', label: '工单号', value: merged.workingOrderCode },
    { key: 'station', label: '站点', value: [...new Set(station)].join(' - ') || siteName || '' },
    { key: 'createTime', label: '建单时间', value: merged.createTime },
    { key: 'createUserName', label: '建单人', value: merged.createUserName },
    { key: 'orderTitle', label: '工单标题', value: merged.orderTitle || title },
    { key: 'orderContent', label: '工单内容', value: merged.orderContent },
    { key: 'orderStatus', label: '工单状态', value: merged.orderStatusStr || merged.orderStatus || merged.statusStr },
  ]
  return rows
    .filter(row => row.value != null && String(row.value).trim() !== '')
    .map(row => ({ ...row, value: factValue(row.value) }))
    .filter(row => !SERIALIZER_NOISE.test(row.value))
}

// 故障现象行照运维平台放在「故障设备」分区末尾（本项目标签表把 otherContent 登记为"补充内容"，此处按平台行名显示）
export function symptomFact(merged) {
  const value = merged.otherContent
  if (value == null || String(value).trim() === '') return null
  const text = factValue(value)
  return SERIALIZER_NOISE.test(text) ? null : { key: 'otherContent', label: '故障现象', value: text }
}

export function faultDeviceFacts(data) {
  const device = data?.faultDevice
  if (!device || typeof device !== 'object') return []
  return FAULT_DEVICE_FIELDS
    .filter(([key]) => device[key] != null && String(device[key]).trim() !== '')
    .map(([key, label]) => ({ key, label, value: factValue(device[key]) }))
    .filter(item => !SERIALIZER_NOISE.test(item.value))
}

// 平台更换设备下拉的选中项：证据包只保留设备对象，展示类型/品牌/编号里可得的部分
export function changeDeviceText(data) {
  const device = data?.changeDevice
  if (device == null) return ''
  if (typeof device !== 'object') return factValue(device)
  return [device.deviceTypeName, device.deviceBrand, device.deviceCode]
    .map(part => String(part ?? '').trim()).filter(Boolean).join(' / ')
}

// 流程节点：stepList 是工作流定义（status/createTime 都是模板信息，不能当进度与时间用），
// 进度按 details 里的 processStep 是否已处理判断，当前节点取 order.currentPointFormCode。
export function steps(data) {
  const stepList = data?.workFlowInfo?.stepList || []
  const currentNodeCode = String(data?.order?.currentPointFormCode || data?.wo?.currentPointFormCode || '').trim()
  const processedAt = new Map()
  const processedBy = new Map()
  ;(data?.details || []).forEach(row => {
    const code = String(row?.processStep || '').trim()
    if (!code) return
    const time = row.processTimeStr || row.processEdtTime || row.processSdtTime || ''
    if (!processedAt.has(code) || String(time) > String(processedAt.get(code))) {
      processedAt.set(code, time)
      processedBy.set(code, String(row.processUserName || row.handlerName || row.userName || '').trim())
    }
  })
  return stepList
    .map((step, index) => {
      const code = String(step?.formCode || '').trim()
      const done = processedAt.has(code)
      const active = !done && code && code === currentNodeCode
      return {
        name: String(step?.taskName || step?.name || '').trim(),
        icon: STEP_ICON_BY_FORM[code] || Math.min(index + 1, 4),
        user: processedBy.get(code) || '',
        statusText: done ? '已完成' : (active ? '进行中' : '待处理'),
        statusKey: done ? 'ok' : (active ? 'info' : 'pending'),
        time: done ? processedAt.get(code) : '',
      }
    })
    .filter(step => step.name)
}

const pick = (row, keys) => keys.map(key => row[key]).find(value => value != null && value !== '') || ''

// 处置过程条目（调度中心详情页）
export function detailRows(data) {
  return (data?.details || [])
    .map(row => {
      if (!row || typeof row !== 'object') return null
      return {
        time: pick(row, DETAIL_TIME_KEYS),
        user: pick(row, DETAIL_USER_KEYS),
        content: pick(row, DETAIL_CONTENT_KEYS),
        step: pick(row, DETAIL_STEP_KEYS),
      }
    })
    .filter(item => item && (item.content || item.time || item.user || item.step))
}

// 附件 → 缩略图组件的条目。平台把图片附件的类型写成 application/jpg 这类非 image/ 值，
// 图片与否主要看扩展名；typeCode（FaultProcess/FaultReview/FaultApprove）用来按步骤挂附件。
export function attachmentItems(attachments, { urls = {}, failures = new Set() } = {}) {
  return (attachments || [])
    .map((attachment, index) => {
      const name = String(attachment?.fileName || `附件 ${index + 1}`)
      const type = String(attachment?.content_type || '')
      const isImage = type.startsWith('image/')
        || /\.(png|jpe?g|jfif|gif|bmp|webp)$/i.test(name)
      return {
        index,
        name,
        type,
        typeCode: String(attachment?.typeCode || attachment?.type_code || ''),
        status: failures.has(index) ? 'load_failed' : (attachment?.download_status || 'pending'),
        isImage,
        size: attachment?.size_bytes || 0,
        url: urls[index] || null,
      }
    })
}

// 步骤处理章节（平台 FaultStepList）：证据包里 stepList 通常只有任务定义、没有 orderDetailDto，
// 所以以工单流转记录 details 为主还原每个步骤的提交内容，stepList 的 orderDetailDto 存在时只补充
// details 没有的字段（处理方式、远程处理、更换时间等）。故障处理看处理说明，审核/审批看是否通过
// 与审核说明，处理人/时间取该步骤记录，附件按步骤码挂（attachment.typeCode = details[].processStep）。
export function stepSections(data, attachments = []) {
  const details = data?.details || []
  const detailOf = code => details.find(row => row && code && String(row.processStep || '') === code)
  const sections = []
  const usedRows = new Set()
  const build = (title, formCode, row, dto) => {
    const rows = []
    const push = (label, value) => {
      if (value == null || String(value).trim() === '') return
      rows.push({ key: `${formCode || 'step'}-${rows.length}`, label, value: factValue(value) })
    }
    const fault = dto?.faultDto && typeof dto.faultDto === 'object' ? dto.faultDto : {}
    if (formCode === 'FaultProcess') {
      if (row?.isCancel != null || dto?.isCancel != null) {
        push('是否作废', (row?.isCancel ?? dto?.isCancel) ? '是' : '否')
      }
      if (fault.isRemote != null) push('远程处理', Number(fault.isRemote) ? '是' : '否')
      const processType = dto?.faultProcessType ?? row?.faultProcessType
      const processTypeNumber = processType == null ? null : Number(processType)
      if (!Number(fault.isRemote) && processTypeNumber != null) {
        push('处理方式', STEP_PROCESS_TYPE_LABELS[processTypeNumber] || processType)
      }
      // 更换时间/更换设备照平台只在返厂维修(2)/换回原机(3)时出现；
      // 证据包缺处理方式时按是否有更换记录兜底，避免已发生的更换信息丢失
      const replacement = !Number(fault.isRemote) && (
        processTypeNumber === 2 || processTypeNumber === 3
        || (processTypeNumber == null && Boolean(changeDeviceText(data) || fault.changeTime)))
      if (replacement) {
        push('更换时间', fault.changeTime)
        push('更换设备', changeDeviceText(data))
      }
      push('处理说明', row?.submitRemark || dto?.submitRemark || row?.processContent)
    } else if (formCode === 'FaultReview' || formCode === 'FaultApprove') {
      if (row?.isSubmit || dto?.isSubmit) {
        push('是否通过', (row?.processStatus ?? dto?.processStatus) ? '通过' : '不通过')
      }
      push('审核说明', row?.submitRemark || dto?.submitRemark)
    }
    // 平台 FaultStepList 对其他步骤不渲染表单字段，只显示下面的处理人/处理时间
    const submit = row?.isSubmit ? row : (dto?.isSubmit ? dto : null)
    if (submit) {
      push('处理人', submit.processUserName)
      push('处理时间', submit.processTimeStr || submit.processEdtTime)
    }
    const stepAttachments = formCode
      ? attachments.filter(item => item.typeCode && item.typeCode === formCode)
      : []
    if (!rows.length && !stepAttachments.length) return
    sections.push({ key: String(row?.id || formCode || `step-${sections.length}`), title, rows, attachments: stepAttachments })
  }
  // 先按平台步骤顺序；details 里有、stepList 里没有的步骤随后补上，不丢流转记录
  for (const step of (data?.workFlowInfo?.stepList || [])) {
    const formCode = String(step?.formCode || '')
    if (!formCode || formCode === 'CreateOrder') continue
    const dto = step?.orderDetailDto && typeof step.orderDetailDto === 'object' ? step.orderDetailDto : null
    const row = detailOf(formCode)
    if (!row && !dto) continue
    if (row) usedRows.add(row)
    build(String(dto?.processStepName || step.taskName || row?.processStepName || '').trim() || formCode, formCode, row, dto)
  }
  for (const row of details) {
    if (!row || usedRows.has(row)) continue
    const formCode = String(row.processStep || '')
    const title = String(row.processStepName || '').trim()
    if (!title || formCode === 'CreateOrder') continue
    build(title, formCode, row, null)
  }
  return sections
}

// 日志表（平台 OrderLogs）：details 行完整字段——序号/步骤/处理人/开始时间/结束时间/说明/处理状态/超时信息
export function logs(data) {
  return (data?.details || [])
    .map((row, index) => {
      if (!row || typeof row !== 'object') return null
      const log = {
        index: index + 1,
        step: pick(row, DETAIL_STEP_KEYS),
        user: pick(row, DETAIL_USER_KEYS),
        start: pick(row, ['processSdtTime', 'sdtTime', 'createTime']),
        end: pick(row, ['processEdtTime', 'edtTime']),
        remark: pick(row, DETAIL_CONTENT_KEYS),
        // 与平台 OrderLogs 一致：已提交的行按 processStatus 显示通过/不通过
        status: row.isSubmit ? (row.processStatus ? '通过' : '不通过') : '',
        over: pick(row, ['overRemark']),
      }
      if (!log.step && !log.user && !log.remark && !log.start && !log.end) return null
      return log
    })
    .filter(Boolean)
}

// 左栏「原始工单」整块：步骤条 → 工单类型 → 工单信息 → 故障设备 → 步骤处理 → 日志表
export function faultWorkOrderView(data, { siteName = '', title = '', attachments = [] } = {}) {
  const merged = mergeOrder(data)
  return {
    steps: steps(data),
    infoType: infoType(merged),
    infoFacts: infoFacts(merged, { siteName, title }),
    symptomFact: symptomFact(merged),
    faultDeviceFacts: faultDeviceFacts(data),
    stepSections: stepSections(data, attachments),
    logs: logs(data),
  }
}

// 步骤条日期用短格式（MM-DD HH:mm），完整时间在处理过程里有
export function shortStepDate(value) {
  const parsed = new Date(value)
  if (!Number.isFinite(parsed.getTime())) return String(value)
  const pad = part => String(part).padStart(2, '0')
  return `${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`
}

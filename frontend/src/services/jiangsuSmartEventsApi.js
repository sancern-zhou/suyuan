// 扩展名写全：队列定义模块被 node --test 直接加载，Node 的 ESM 不补扩展名
import { authFetch } from '../auth/http.js'

const BASE = '/api/jiangsu/smart-events'

function queryString(params = {}) {
  const query = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (Array.isArray(value)) value.forEach(item => query.append(key, item))
    else if (value !== undefined && value !== null && value !== '') query.set(key, value)
  })
  const text = query.toString()
  return text ? `?${text}` : ''
}

async function parse(response) {
  const payload = await response.json().catch(() => ({}))
  if (!response.ok) {
    // 带上状态码：队列行内操作据 409 判断"版本已被更新"，收起面板并刷新队列
    throw Object.assign(new Error(payload?.detail?.message || payload?.detail || '智能事件接口请求失败'), { status: response.status })
  }
  return payload
}

export async function listJiangsuSmartEvents(params = {}) {
  return parse(await authFetch(`${BASE}${queryString(params)}`))
}

// 工作台队列：已出研判的事件联当前审核记录，服务端按阶段计数与分页
export async function listJiangsuSmartEventWorkbench(params = {}) {
  return parse(await authFetch(`${BASE}/workbench${queryString(params)}`))
}

// 工作台详情：事件、当前审核记录与派单预填一次给齐；关联故障单带完整视图（app_fault_orders[*].view）
export async function getJiangsuSmartEventWorkbench(eventId) {
  return parse(await authFetch(`${BASE}/${encodeURIComponent(eventId)}/workbench`))
}

// 关联故障单的附件文件（回查时已下载到本机）：按 blob 取成对象地址，缩略图与放大预览用
export async function fetchJiangsuSmartEventAppFaultOrderAttachmentUrl(eventId, code, index) {
  const response = await authFetch(
    `${BASE}/${encodeURIComponent(eventId)}/app-fault-orders/${encodeURIComponent(code)}/attachments/${index}`)
  if (!response.ok) throw new Error('附件获取失败')
  return URL.createObjectURL(await response.blob())
}

// 时间线质控节点的「查看质控详情」：按需读该任务的执行步骤、结果项、日志与曲线（只认事件证据里出现过的任务）。
// status 为 pending_sync 时 detail 只有任务概要（本地详情按日同步，当天的新任务可能还没到），message 说明原因
export async function getJiangsuSmartEventQcTaskDetail(eventId, rId) {
  return parse(await authFetch(`${BASE}/${encodeURIComponent(eventId)}/qc-tasks/${encodeURIComponent(rId)}`))
}

export async function getJiangsuSmartEvent(eventId, params = {}) {
  return parse(await authFetch(`${BASE}/${encodeURIComponent(eventId)}${queryString(params)}`))
}

export async function collectJiangsuSmartEventEvidence(eventId) {
  return parse(await authFetch(`${BASE}/${encodeURIComponent(eventId)}/evidence`, { method: 'POST' }))
}

export async function getJiangsuSmartEventConfig() {
  return parse(await authFetch(`${BASE}/config/current`))
}

export async function getJiangsuSmartEventDemoWindow() {
  return parse(await authFetch(`${BASE}/demo-window`))
}

export async function saveJiangsuSmartEventConfig(values) {
  return parse(await authFetch(`${BASE}/config/current`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ values }),
  }))
}

export async function syncJiangsuSmartEvents(params = {}) {
  return parse(await authFetch(`${BASE}/sync${queryString(params)}`, { method: 'POST' }))
}

export async function listJiangsuSmartEventTasks(params = {}) {
  return parse(await authFetch(`${BASE}/tasks${queryString(params)}`))
}

export async function getJiangsuSmartEventTask(taskId) {
  return parse(await authFetch(`${BASE}/tasks/${encodeURIComponent(taskId)}`))
}

export async function createJiangsuSmartEventTask(eventId, conversationId) {
  return parse(await authFetch(`${BASE}/${encodeURIComponent(eventId)}/tasks`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(conversationId ? { conversation_id: conversationId } : {}),
  }))
}

export async function dispatchJiangsuSmartEventAiJudgment(eventId) {
  return parse(await authFetch(`${BASE}/${encodeURIComponent(eventId)}/ai-dispatch`, {
    method: 'POST',
  }))
}

export async function dispatchJiangsuSmartEventOrder(eventId, order) {
  return parse(await authFetch(`${BASE}/${encodeURIComponent(eventId)}/dispatch-order`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(order),
  }))
}

export async function recordJiangsuSmartEventOperation(eventId, operation) {
  return parse(await authFetch(`${BASE}/${encodeURIComponent(eventId)}/operations`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(operation),
  }))
}

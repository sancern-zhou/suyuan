import { shallowReactive } from 'vue'
import { authFetch } from '../auth/http.js'

// 换单会重建详情，同一工单的在途反馈仍需跨详情实例防重。
const pendingFeedback = shallowReactive(new Map())
export const workOrderFeedbackPending = code => pendingFeedback.has(code)
export async function waitForWorkOrderFeedback(code) {
  // 旧实例自行处理失败，新实例只等它完成再读取当前结果。
  await pendingFeedback.get(code)?.catch(() => {})
}

const BASE = '/api/jiangsu/work-order-reviews'

function queryString(params = {}) {
  const query = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') query.set(key, value)
  })
  const text = query.toString()
  return text ? `?${text}` : ''
}

async function parse(response) {
  const payload = await response.json().catch(() => ({}))
  if (!response.ok) {
    const detail = payload?.detail
    const message = typeof detail === 'string' ? detail : detail?.message
    throw Object.assign(new Error(message || '工单审核接口请求失败'), { status: response.status })
  }
  return payload
}

export async function listWorkOrderReviews(params = {}) {
  return parse(await authFetch(`${BASE}${queryString(params)}`, { cache: 'no-store' }))
}

export async function getWorkOrderReview(code) {
  return parse(await authFetch(`${BASE}/${encodeURIComponent(code)}`, { cache: 'no-store' }))
}

export async function getWorkOrderReviewSource(code, name) {
  return parse(await authFetch(`${BASE}/${encodeURIComponent(code)}/sources/${encodeURIComponent(name)}`, { cache: 'no-store' }))
}

export async function fetchWorkOrderReviewAttachmentUrl(code, index) {
  const response = await authFetch(`${BASE}/${encodeURIComponent(code)}/attachments/${index}`)
  if (!response.ok) throw new Error('附件获取失败')
  return URL.createObjectURL(await response.blob())
}

export async function submitWorkOrderReviewFeedback(code, feedback) {
  if (workOrderFeedbackPending(code)) throw new Error('正在提交该工单的反馈。')
  const request = authFetch(`${BASE}/${encodeURIComponent(code)}/feedback`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(feedback),
  }).then(parse)
  pendingFeedback.set(code, request)
  try {
    return await request
  } finally {
    pendingFeedback.delete(code)
  }
}


import { authFetch } from '../auth/http.js'
import { accountGeneration, assertAccountGeneration } from '../auth/accountSession.js'

const base = (import.meta.env?.VITE_API_BASE_URL || '/api').replace(/\/$/, '')

async function request(path, body) {
  const epoch = accountGeneration()
  const response = await authFetch(`${base}/assistant/${path}`, body ? {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
  } : {})
  const data = await response.json()
  assertAccountGeneration(epoch)
  if (!response.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : '助理操作失败，请刷新后重试'
    throw new Error(response.status === 409 ? '事项已变化，请刷新后重试' : detail)
  }
  return data
}

export const listAssistantConversations = () => request('conversations?limit=200')
export const syncAssistantConversation = (id, revision) => request(
  `conversations/${encodeURIComponent(id)}/sync${revision == null ? '' : `?revision=${revision}`}`
)
export const readAssistantConversation = (id, throughSequence) => request(
  `conversations/${encodeURIComponent(id)}/read`, { through_sequence: throughSequence }
)
export const listAssistantNotifications = () => request('notifications?limit=50')
export const readAssistantNotification = messageId => request(
  `notifications/${encodeURIComponent(messageId)}/read`
)
// 追问直通（阶段 B）：把消息转交给该会话唯一活跃的后台委派
export const steerAssistantRun = (runId, sessionId, message) => request(
  `runs/${encodeURIComponent(runId)}/steer?session_id=${encodeURIComponent(sessionId)}`,
  { message }
)

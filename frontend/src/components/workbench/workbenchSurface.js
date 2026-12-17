import { shallowRef } from 'vue'

// The conversation and its sibling surface share only this frame's live binding.
// Weak keys keep closed workbenches and detached tabs out of the routing path.
const surfaces = new WeakMap()
export function surfaceFor(frame) {
  if (!surfaces.has(frame)) surfaces.set(frame, shallowRef(null))
  return surfaces.get(frame)
}

export function surfaceContext(item, binding) {
  if (!item || !binding || binding.subject !== item.subject_id) return item
  return { ...item, view: binding.snapshot() }
}

// 只按工具结果里的命令类型与对象归属路由，不按工具名硬编码场景：
// 通用视图工具、以及仍保留命令的旧场景工具都能被同一条通道接收。
const appliedRequests = new WeakMap()

/** 业务查询结果里可识别的对象标识（工单号 / 事件编号）。 */
function resultSubjectOf(data) {
  if (!data || typeof data !== 'object') return ''
  const judgment = data.judgment && typeof data.judgment === 'object' ? data.judgment : {}
  return String(
    data.working_order_code || data.event_id || judgment.event_id || data.subject_id || ''
  )
}

/**
 * Deliver one tool result to the live surface and report the real outcome.
 *
 * Returns the receipt object (or null).  Commands for another business object
 * or already-applied request ids are ignored.  The receipt is what the backend
 * awaits before the next model call; a view receipt never proves a business
 * submission.
 */
export async function deliverSurfaceResult(binding, message) {
  if (!binding || message?.type !== 'tool_result') return null
  const { result, is_error, tool_name } = message.data || {}
  if (is_error || !result?.success) return null
  const data = result.data && typeof result.data === 'object' ? result.data : {}
  // 业务查询发现页面版本落后：把过期状态交给当前对象的工作台绑定消费，
  // 迟到或属于其他对象的结果不生效（绑定侧再校验对象归属）。
  if (data.refresh_required === true) {
    const subject = resultSubjectOf(data)
    if (subject && typeof binding.markStale === 'function') {
      binding.markStale({
        subject,
        page_version: data.page_version ?? null,
        current_version: data.current_version ?? null,
        source: tool_name || '',
      })
    }
  }
  const command = result.ui_command || result.data?.ui_command
  if (command?.type !== 'workbench_view' || command.subject !== binding.subject || !command.request) return null
  let seen = appliedRequests.get(binding)
  if (!seen) {
    seen = new Set()
    appliedRequests.set(binding, seen)
  }
  if (seen.has(command.request)) return null
  seen.add(command.request)
  if (seen.size > 128) seen.delete(seen.values().next().value)
  const receipt = await binding.apply(command)
  if (binding.reportReceipt) {
    try {
      await binding.reportReceipt(command, receipt)
    } catch (error) {
      // A failed report must not break the conversation stream; the backend
      // treats it as unconfirmed and tells the model the page was not confirmed.
      console.warn('[workbench] view receipt report failed', error?.message || error)
    }
  }
  return receipt
}

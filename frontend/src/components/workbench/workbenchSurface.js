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

export function deliverSurfaceResult(binding, message) {
  if (!binding || message?.type !== 'tool_result') return
  const { tool_name, result, is_error } = message.data || {}
  if (is_error || tool_name !== binding.tool || !result?.success) return
  const command = result.ui_command || result.data?.ui_command
  if (command?.type === 'workbench_view' && command.subject === binding.subject) {
    binding.apply(command)
  }
}

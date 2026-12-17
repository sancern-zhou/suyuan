import { enqueueUserInput } from './reactStoreQueue.js'

const normalizeText = (content) => String(content || '').trim()

export const addPendingSteeringInput = (state, content, timestamp = new Date().toISOString(), workItem = null) => {
  if (!state || !content) return null
  state.pendingSteeringInputs = state.pendingSteeringInputs || []
  const item = {
    id: `steer_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`,
    content,
    status: 'pending',
    timestamp,
    // 提交时的工作项快照：拒投回队列后仍能核验目标，不串入切项后的新对象。
    workItem: workItem || null
  }
  state.pendingSteeringInputs.push(item)
  return item.id
}

export const removePendingSteeringInput = (state, content, inputId = null) => {
  if (!state?.pendingSteeringInputs?.length) return null
  const normalizedContent = normalizeText(content)
  const index = state.pendingSteeringInputs.findIndex(item => (
    inputId
      ? item?.id === inputId
      : String(item.content || '').trim() === normalizedContent
  ))
  if (index === -1) return null
  const [removed] = state.pendingSteeringInputs.splice(index, 1)
  return removed
}

export const applyPendingSteeringInputs = (
  state,
  contents = [],
  timestamp = new Date().toISOString(),
  inputIds = []
) => {
  if (!state || !Array.isArray(contents)) return 0
  state.pendingSteeringInputs = state.pendingSteeringInputs || []
  state.messages = state.messages || []

  let appliedCount = 0
  for (const [index, content] of contents.entries()) {
    const text = normalizeText(content)
    if (!text) continue

    const removed = removePendingSteeringInput(state, text, inputIds[index] || null)
    if (!removed) continue

    appliedCount++
    const alreadyShown = state.messages.some(message => (
      message?.steeringInputId === removed.id ||
      message?.id === removed.id
    ))
    if (!alreadyShown) {
      state.messages.push({
        id: removed.id,
        steeringInputId: removed.id,
        type: 'user',
        content: text,
        data: { source: 'steering_applied' },
        attachments: null,
        timestamp: removed.timestamp || timestamp,
        steering: true,
        steeringStatus: 'applied'
      })
    }
  }

  return appliedCount
}

export const rejectPendingSteeringInputs = (
  state,
  inputs = [],
  timestamp = new Date().toISOString()
) => {
  if (!state || !Array.isArray(inputs)) return 0
  state.pendingSteeringInputs = state.pendingSteeringInputs || []
  state.messages = state.messages || []
  let rejected = 0
  for (const input of inputs) {
    const inputId = String(input?.input_id || '')
    const text = normalizeText(input?.message)
    if (!inputId && !text) continue
    removePendingSteeringInput(state, text, inputId || null)
    const message = state.messages.find(item => (
      inputId
        ? item?.steeringInputId === inputId || item?.id === inputId
        : item?.type === 'user' && normalizeText(item?.content) === text && item?.steering === true
    ))
    if (message) {
      message.steeringStatus = 'rejected'
      message.data = { ...(message.data || {}), source: 'steering_rejected' }
    }
    rejected++
  }
  if (rejected) {
    state.messages.push({
      id: `steering_rejected_${Date.now()}`,
      type: 'error',
      content: '目标工作项或审核版本已变化，运行中的补充说明未生效；请核对当前对象后重新发送。',
      data: { source: 'steering_rejected', reason: inputs[0]?.reason || 'work_item_changed' },
      timestamp
    })
  }
  return rejected
}

/**
 * 比对提交时快照与当前工作项：返回冲突原因或 null（兼容/无快照）。
 * 出队与“立即发送”前必须调用，命中冲突即暂停并提示重新确认。
 */
export const steeringWorkItemConflict = (stored, current) => {
  if (!stored?.subject_id || !current?.subject_id) return null
  if (String(stored.subject_id) !== String(current.subject_id)) return 'subject_changed'
  if (stored.workbench_id && current.workbench_id &&
      String(stored.workbench_id) !== String(current.workbench_id)) return 'workbench_changed'
  if (stored.review_id && current.review_id &&
      String(stored.review_id) !== String(current.review_id)) return 'review_changed'
  const sentView = stored.view
  const currentView = current.view
  if (sentView && currentView) {
    if (sentView.instance && currentView.instance &&
        String(sentView.instance) !== String(currentView.instance)) return 'view_instance_changed'
    if (sentView.version && currentView.version &&
        String(sentView.version) !== String(currentView.version)) return 'review_version_changed'
    if (Number.isFinite(sentView.revision) && Number.isFinite(currentView.revision) &&
        sentView.revision < currentView.revision) return 'selection_stale'
  }
  return null
}

/** 出队发送模式：永远用提交时声明的模式，禁止跨模式发送。 */
export const pickQueuedSendMode = (item, fallbackMode) => item?.options?.agentMode || fallbackMode

export const fallbackSteeringInputToQueue = (
  state,
  content,
  steeringInputId,
  timestamp = new Date().toISOString(),
  { agentMode = 'assistant', workItem = null } = {}
) => {
  if (!state || !steeringInputId) return null
  return enqueueUserInput(state, {
    query: content,
    options: {
      agentMode,
      workItem: workItem || null,
      clientMessageId: `queued_${steeringInputId}`
    },
    data: {
      source: 'steering_fallback',
      steering_input_id: steeringInputId
    },
    timestamp
  })
}

export const promoteUnappliedSteeringInputsToQueue = (
  state,
  options = {}
) => {
  if (!state) return 0
  const {
    agentMode = 'assistant',
    queuedAlreadyShown = true,
    timestamp = new Date().toISOString()
  } = options

  state.pendingSteeringInputs = state.pendingSteeringInputs || []
  state.pendingUserInputs = state.pendingUserInputs || []
  state.messages = state.messages || []

  const queuedItems = []

  for (const item of state.pendingSteeringInputs) {
    const text = normalizeText(item?.content)
    if (!text) continue
    queuedItems.push({
      id: item.id || `steer_legacy_${Date.now()}_${Math.random().toString(36).slice(2, 11)}`,
      text,
      timestamp: item.timestamp || timestamp,
      workItem: item.workItem || null,
      agentMode: item.agentMode || null
    })
  }

  for (const message of state.messages) {
    if (
      message?.type === 'user' &&
      message?.steering === true &&
      message?.steeringStatus === 'pending'
    ) {
      const text = normalizeText(message.content)
      if (!text) continue
      const id = message.steeringInputId || message.clientMessageId || message.id
      if (!queuedItems.some(item => item.id === id)) {
        queuedItems.push({ id, text, timestamp: message.timestamp || timestamp })
      }
      message.steeringStatus = 'queued'
      message.queued = true
      message.data = {
        ...(message.data || {}),
        source: 'steering_unapplied'
      }
    }
  }

  state.pendingSteeringInputs = []

  let promotedCount = 0
  for (const item of queuedItems) {
    const clientMessageId = `queued_${item.id}`
    const wasQueued = state.pendingUserInputs.some(entry => (
      entry?.clientMessageId === clientMessageId
    ))
    enqueueUserInput(state, {
      query: item.text,
      options: {
        agentMode: item.agentMode || agentMode,
        workItem: item.workItem || null,
        queuedAlreadyShown,
        clientMessageId
      },
      data: {
        source: 'steering_unapplied',
        steering_input_id: item.id
      },
      timestamp: item.timestamp
    })
    if (!wasQueued) promotedCount++
  }

  return promotedCount
}

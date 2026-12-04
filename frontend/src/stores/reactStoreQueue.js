const normalizeText = (content) => String(content || '').trim()

export const createClientMessageId = (prefix = 'client_msg') => (
  `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 11)}`
)

export const hasShownClientMessage = (state = {}, clientMessageId = null) => {
  if (!clientMessageId || !Array.isArray(state.messages)) return false
  return state.messages.some(message => message.clientMessageId === clientMessageId)
}

const findQueuedInputIndex = (state, clientMessageId) => {
  if (!state?.pendingUserInputs?.length || !clientMessageId) return -1
  return state.pendingUserInputs.findIndex(item => item?.clientMessageId === clientMessageId)
}

/** 排队气泡的 queued 标记同步：显示层按 message.queued 决定徽标。 */
const syncQueuedBubble = (state, clientMessageId, patch) => {
  if (!Array.isArray(state?.messages) || !clientMessageId) return
  for (const message of state.messages) {
    if (message?.clientMessageId !== clientMessageId) continue
    Object.assign(message, patch)
  }
}

export const enqueueUserInput = (
  state,
  {
    query,
    options = {},
    data = null,
    attachments = null,
    timestamp = new Date().toISOString()
  } = {}
) => {
  if (!state) return null
  const text = normalizeText(query)
  const hasStructuredSelection = (
    (options.skillIds || []).length > 0 ||
    (options.contextRefs || []).length > 0
  )
  if (!text && !attachments && !hasStructuredSelection) return null

  state.pendingUserInputs = state.pendingUserInputs || []
  state.messages = state.messages || []

  const clientMessageId = options.clientMessageId || createClientMessageId('queued_user')
  const queuedOptions = {
    ...options,
    clientMessageId,
    queuedAlreadyShown: true
  }

  if (!state.pendingUserInputs.some(item => item?.clientMessageId === clientMessageId)) {
    state.pendingUserInputs.push({
      query,
      options: queuedOptions,
      clientMessageId,
      queuedAt: timestamp
    })
  }

  if (!hasShownClientMessage(state, clientMessageId)) {
    state.messages.push({
      id: clientMessageId,
      clientMessageId,
      type: 'user',
      content: query,
      data,
      attachments,
      timestamp,
      queued: true
    })
  }

  return clientMessageId
}

export const takeNextQueuedInput = (state) => {
  if (!state?.pendingUserInputs?.length) return null
  return state.pendingUserInputs.shift() || null
}

export const peekNextQueuedInput = (state) => {
  if (!state?.pendingUserInputs?.length) return null
  return state.pendingUserInputs[0] || null
}

export const acknowledgeQueuedInput = (state, clientMessageId) => {
  const index = findQueuedInputIndex(state, clientMessageId)
  if (index === -1) return null
  const [removed] = state.pendingUserInputs.splice(index, 1)
  // 出队即视为已发送：气泡去掉排队态，回到普通用户消息样式。
  syncQueuedBubble(state, clientMessageId, { queued: false })
  return removed || null
}

export const queueIncomingBehindPendingAndTakeNext = (state, incoming = {}) => {
  if (!state?.pendingUserInputs?.length) return null
  enqueueUserInput(state, incoming)
  return peekNextQueuedInput(state)
}

/**
 * 队列重排（面板拖拽 / 上下移动）。
 * beforeClientMessageId 为 null 表示移到队尾；锚点不存在时同样追加到队尾。
 */
export const reorderQueuedInput = (state, clientMessageId, beforeClientMessageId = null) => {
  const fromIndex = findQueuedInputIndex(state, clientMessageId)
  if (fromIndex === -1) return false
  const [item] = state.pendingUserInputs.splice(fromIndex, 1)
  const anchorIndex = beforeClientMessageId === null
    ? -1
    : findQueuedInputIndex(state, beforeClientMessageId)
  if (anchorIndex === -1) {
    state.pendingUserInputs.push(item)
    return true
  }
  state.pendingUserInputs.splice(anchorIndex, 0, item)
  return true
}

/** 从队列移除一条待发送消息，并连带移除列表中同 id 的排队气泡。 */
export const removeQueuedInput = (state, clientMessageId) => {
  const index = findQueuedInputIndex(state, clientMessageId)
  if (index === -1) return null
  const [removed] = state.pendingUserInputs.splice(index, 1)
  if (Array.isArray(state?.messages)) {
    state.messages = state.messages.filter(message => (
      !(message?.type === 'user' && message?.clientMessageId === clientMessageId)
    ))
  }
  return removed
}

/** 编辑排队消息正文：队列项与气泡一起回写，保持两处一致。 */
export const updateQueuedInputText = (state, clientMessageId, text) => {
  const index = findQueuedInputIndex(state, clientMessageId)
  if (index === -1) return null
  const nextText = String(text ?? '')
  const item = state.pendingUserInputs[index]
  item.query = nextText
  item.options = { ...(item.options || {}), clientMessageId }
  syncQueuedBubble(state, clientMessageId, { content: nextText })
  return item
}

/** 暂停队列自动续跑（用户停止或响应出错），保留队列内容等待「继续」。 */
export const pauseQueuedInputs = (state, reason = 'stopped') => {
  if (!state) return false
  state.queuePaused = true
  state.queuePauseReason = reason
  return true
}

/** 继续队列自动续跑；返回队首项供调用方决定是否立即唤起。 */
export const resumeQueuedInputs = (state) => {
  if (!state) return null
  state.queuePaused = false
  state.queuePauseReason = null
  return peekNextQueuedInput(state)
}

export const isQueuePaused = (state) => state?.queuePaused === true

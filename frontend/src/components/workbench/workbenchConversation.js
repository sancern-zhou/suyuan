// 工作台对话浮窗的纯逻辑：当前工作项 → 随消息发送的工作项事实；模式会话状态的取用口径；只读消息视图。
// 不依赖 Vue 与接口模块，可以直接用 node --test 覆盖。用相对路径而不是 @ 别名：这个模块要被 node --test 直接加载。
import { chartReferenceIds } from '../../services/chartReferencePattern.js'

// 每个字段的上限。这块事实每条消息都带，只用于让智能体知道"当前事件"是哪一条；
// 研判结论、过程和证据不放在这里，由智能体按需用工具获取。
export const WORK_ITEM_LIMITS = Object.freeze({
  workbench_id: 64,
  workbench_title: 100,
  kind: 32,
  subject_id: 160,
  review_id: 80,
  title: 200,
  stage: 16,
  decision: 32
})

const clip = (value, limit) => String(value ?? '').trim().slice(0, limit)

// 工作项 → 工作项事实。空字段不发送，标题缺省用业务编号。
export function toWorkItemContext(definition, item) {
  if (!item) return null
  const facts = {
    workbench_id: definition?.id,
    workbench_title: definition?.title,
    kind: item.kind,
    subject_id: item.subjectId,
    review_id: item.reviewId,
    title: item.title || item.subjectId,
    stage: item.stage,
    decision: item.decision
  }
  const context = Object.fromEntries(
    Object.entries(facts).map(([key, value]) => [key, clip(value, WORK_ITEM_LIMITS[key])]).filter(([, value]) => value)
  )
  if (Number.isSafeInteger(item.reviewVersion) && item.reviewVersion > 0) {
    context.review_version = item.reviewVersion
  }
  return context
}

// 与助手浮窗同一口径（stores/assistantFloating.js）：先取该模式的当前会话状态，没有会话时取模式级的草稿状态。
export function resolveConversationState(store, mode) {
  const activeId = store?.activeSessionByMode?.[mode]
  return (activeId && store.sessionStates[activeId]) || store?.modeStates?.[mode] || null
}

// 模式必须在该项目的模式表里：发到别的模式上，回话的就不是场景声明的那个智能体了。
export function supportsConversationMode(store, agentMode) {
  return Boolean(store?.modeStates?.[agentMode])
}

// 打开浮窗时把该模式的会话状态备好，不切换全局当前模式。只有内存里没有这个模式的会话、
// 且它不是全局当前模式时才从本地存储恢复：全局当前模式的状态是活的，不能被存储里的旧值盖掉。
export function prepareConversationState(store, mode) {
  if (!store || !supportsConversationMode(store, mode)) return
  if (resolveConversationState(store, mode)?.sessionId) return
  if (store.currentMode !== mode) store._restoreModeState(mode)
}

// 运行中的一行进度：数本轮里用户提问之后的工具调用步数，不把工具名露给业务用户。
export function progressText(state) {
  if (!state?.isAnalyzing) return ''
  const messages = Array.isArray(state.messages) ? state.messages : []
  let steps = 0
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const type = String(messages[index]?.type || '').toLowerCase()
    if (type === 'user') break
    if (type === 'tool_use') steps += 1
  }
  return steps ? `正在分析…（已执行 ${steps} 步）` : '正在分析…'
}

// Enter 发送、Shift+Enter 换行；输入法合成过程中的 Enter 是选词，不发送。
export function isSendKey(event) {
  if (event?.key !== 'Enter' || event.shiftKey) return false
  return !event.isComposing && event.keyCode !== 229
}

// 与共享对话面板的整理口径一致（messageRole / messageText 等）。会话里还有 thought、
// tool_use、tool_result 等过程消息，浮窗不展开它们：这里只留用户提问与助手回答。
export const messageRole = message => (String(message?.type || message?.role || '').toLowerCase() === 'user' ? 'user' : 'assistant')
export const messageText = message => {
  const content = message?.content || message?.data?.result?.content || ''
  return typeof content === 'string' ? content : ''
}
const attachmentsOf = message => (Array.isArray(message?.attachments) ? message.attachments : [])
export const isRenderableMessage = message => {
  if (!['user', 'assistant', 'final'].includes(String(message?.type || message?.role || '').toLowerCase())) return false
  return Boolean(messageText(message).trim()) || attachmentsOf(message).length > 0
}

// 内联图表：消息正文引用 [[chart:xxx]] 时，图表本身已作为资源出现，就不再重复列出图片附件。
export function toMessageViews(messages, chartResources = new Map()) {
  return (messages || []).filter(isRenderableMessage).map(message => {
    const role = messageRole(message)
    const text = messageText(message)
    const attachments = attachmentsOf(message)
    const queued = message.queued === true
    const images = attachments.filter(item => String(item?.mime_type || '').startsWith('image/') && item.url)
    const files = attachments.filter(item => !String(item?.mime_type || '').startsWith('image/')
      && item.url && String(item?.mime_type || '') !== 'application/json')
    if (role === 'user') return { role, text, queued, images: [], files: [] }
    const inlineIds = new Set(chartReferenceIds(text).filter(id => chartResources.has(id)))
    return { role, text, queued, images: images.filter(item => !inlineIds.has(item.resource_id)), files }
  })
}

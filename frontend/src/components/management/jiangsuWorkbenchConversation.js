// 工作台"对话记录"页签的数据逻辑：按执行会话取消息与资源，整理成只读消息视图。
// 不依赖 Vue 与接口模块（取数函数由页签组件注入），可以直接用 node --test 覆盖。
// 消息整理（messageRole / messageText / isRenderableMessage / toMessageViews）已上移到共享骨架
// 的 workbench/workbenchConversation.js，与对话浮窗共用一份口径；这里只再导出，页签与测试照旧引用。
// 用相对路径而不是 @ 别名：这个模块要被 node --test 直接加载（与 jiangsuJudgmentPresentation 等一致）。
export {
  isRenderableMessage,
  messageRole,
  messageText,
  toMessageViews
} from '../workbench/workbenchConversation.js'

const PAGE_LIMIT = 100
// 页签里只回溯到有限页数：研判会话通常十几轮，无限翻页会把侧栏拖慢。
export const MAX_PAGES = 5

const sortBySequence = messages => [...messages].sort((a, b) => {
  const left = Number(a?.sequence_number ?? a?.sequence ?? 0)
  const right = Number(b?.sequence_number ?? b?.sequence ?? 0)
  return left - right
})

// 会话消息接口按 sequence 倒序分页（before 游标向前取）。页签要的是完整的一段对话，
// 所以从最新一页往前翻，最多 MAX_PAGES 页，最后按顺序排好。
export async function loadSessionMessages(fetchPage) {
  const pages = []
  let before = null
  let hasMore = false
  for (let page = 0; page < MAX_PAGES; page += 1) {
    const payload = await fetchPage({ before, limit: PAGE_LIMIT })
    pages.push(payload?.messages || [])
    hasMore = Boolean(payload?.has_more)
    if (!hasMore || !pages[pages.length - 1].length) break
    before = payload.oldest_sequence ?? null
    if (before == null) break
  }
  // 后取到的是更早的消息，拼在末尾前面
  return { messages: sortBySequence(pages.flat()), truncated: hasMore && pages.length >= MAX_PAGES }
}

export async function loadConversation({ sessionId, fetchMessages, fetchResources, indexResources }) {
  if (!sessionId) return { sessionId: '', messages: [], chartResources: new Map(), truncated: false }
  const [raw, resourcePayload] = await Promise.all([
    fetchMessages(sessionId),
    fetchResources(sessionId).catch(() => null)
  ])
  const resources = resourcePayload?.resources || []
  // 会话资源的 content_url 形如 /api/sessions/<id>/resources/<rid>/content
  const chartResources = indexResources ? indexResources(resources, 'sessions', sessionId) : new Map()
  return { sessionId, messages: raw.messages, chartResources, truncated: raw.truncated }
}

// 列表接口不带执行会话，只有审核详情按权限解析后给出 conversation_session_id。
// 所以进来时按当前工作项解析一次；解析不到就说明这次执行没有可追溯的会话。
export async function resolveConversationSession({ item, getReview }) {
  if (!item) return ''
  if (item.sessionId) return String(item.sessionId)
  if (!item.reviewId || !getReview) return ''
  const { review } = await getReview(item.reviewId)
  return String(review?.conversation_session_id || '')
}

// 模式草稿收编为会话状态（共享层）。
//
// 会话指针 activeSessionByMode 只存在于内存。页面刷新后，浮窗从本地存储恢复的草稿带着旧会话 ID，
// 对应的会话状态与指针却都不在；而运行事件一律按 session_id 路由到 sessionStates[sessionId]。
// 发送前不把草稿收编的话，isAnalyzing 落在草稿上、终态事件落进另一个对象，浮窗会一直停在
// 「正在分析…」。本模块只操作 store 的三份状态（modeStates / sessionStates / activeSessionByMode），
// 便于单元测试。

/**
 * 把带会话 ID 的模式草稿收编为会话状态，并回填该模式的会话指针。
 * @returns {object|null} 收编后的会话状态；草稿没有会话 ID（无可收编）时返回 null
 */
export function adoptDraftSession(store, mode, createEmptyState) {
  const draft = store.modeStates?.[mode]
  const sessionId = draft?.sessionId
  if (!sessionId) return null

  // 该会话在内存里已有状态（例如仍在运行）时以它为准：运行事件只会落到它上面
  const sessionState = store.sessionStates[sessionId] || {
    ...createEmptyState(),
    ...draft,
    sessionId,
    mode
  }
  store.sessionStates[sessionId] = sessionState
  store.activeSessionByMode[mode] = sessionId
  // 草稿回到「没有会话」的空态：内容已归会话状态，不在两处各留一份
  Object.assign(draft, createEmptyState(), { maxIterations: draft.maxIterations })
  return sessionState
}

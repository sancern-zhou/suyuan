const mode = 'jiangsu_smart_event_chat'

export function bindEventConversation(store, subject) {
  if (!subject || !store.modeStates[mode]) return
  const active = store.sessionStates[store.activeSessionByMode[mode]]
  if (active?.eventSubject === subject) return
  // 先绑定新会话，避免浮窗从本地恢复另一个事件的历史；在途回复仍归旧会话。
  store.resetModeConversation(mode)
  const id = store.ensureModeSessionId(mode)
  store.sessionStates[id].eventSubject = subject
}

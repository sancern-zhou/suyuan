export function isAssistantFloatingRoute(route, authenticated, enabled) {
  return !!(enabled && authenticated && route && !route.meta?.public && !route.meta?.allowDashboardToken &&
    route.query?.embed !== '1')
}

export function floatingBadgeCount(conversations = []) {
  return conversations.reduce((total, row) => total + Math.max(0, Number(row.unread_count) || 0), 0)
}

// 角标统计全部会话的未读，而已读上报只作用于当前会话；点开浮窗时若
// 未读落在别的会话，需要定位到应聚焦的会话（列表按 last_message_at 倒序，
// 取最近更新的未读会话）。当前会话已带未读时返回 null 保持不动。
export function nextUnreadFocus(conversations = [], currentSessionId = null) {
  const rows = (conversations || []).filter(row => (Number(row.unread_count) || 0) > 0 && row.session_id)
  if (!rows.length) return null
  if (currentSessionId && rows.some(row => row.session_id === currentSessionId)) return null
  return rows[0]
}

// 让位界面（工作台骨架、智能事件面板等）在屏时全局助手隐藏，标记与 App.vue 的
// #app:has([data-workbench-active]) 规则同一份。:has 要 Chrome 105+ 才认，旧内核
// （如 Chromium 99 的华为浏览器）会忽略那条规则，浮球宿主再用这里的判定兜一次。
export const FLOATING_YIELD_SELECTOR = '[data-workbench-active]'

// 当前在屏的让位界面：标记还连在文档上就不扫描；否则只看本批新增的节点，
// 不随对话流式刷新整页扫 DOM。返回 null 表示当前没有让位界面。
export function findFloatingYieldMarker(records, current) {
  if (current?.isConnected) return current
  for (const record of records || []) {
    for (const node of record.addedNodes || []) {
      // 同一批里加上又移除的节点不算在屏；文本节点不是元素
      if (node.nodeType !== 1 || !node.isConnected) continue
      const found = node.matches(FLOATING_YIELD_SELECTOR) ? node : node.querySelector(FLOATING_YIELD_SELECTOR)
      if (found) return found
    }
  }
  return null
}

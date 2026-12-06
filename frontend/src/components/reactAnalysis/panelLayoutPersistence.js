/**
 * 面板布局持久化
 * 记录左侧栏折叠态与右侧面板宽度，刷新/重开浏览器后恢复用户上次的布局。
 * localStorage 不可用（隐私模式、node --test 环境）时静默降级为默认布局。
 */
export const PANEL_LAYOUT_STORAGE_KEY = 'suyuan.panel.layout'

export function readPanelLayout() {
  try {
    const raw = localStorage.getItem(PANEL_LAYOUT_STORAGE_KEY)
    if (!raw) return { leftSidebarCollapsed: false, vizWidth: null }
    const parsed = JSON.parse(raw)
    return {
      leftSidebarCollapsed: parsed?.leftSidebarCollapsed === true,
      vizWidth: Number.isFinite(parsed?.vizWidth) ? parsed.vizWidth : null
    }
  } catch {
    return { leftSidebarCollapsed: false, vizWidth: null }
  }
}

export function writePanelLayout(patch = {}) {
  try {
    const next = { ...readPanelLayout(), ...patch }
    localStorage.setItem(PANEL_LAYOUT_STORAGE_KEY, JSON.stringify(next))
  } catch { /* 写入失败不影响功能，只是布局不记忆 */ }
}

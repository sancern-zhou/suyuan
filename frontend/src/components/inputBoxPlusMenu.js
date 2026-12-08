// 输入框「+」菜单（ZCode 式：触发按钮 + 向上浮层 + 二级子面板）的纯逻辑。
// 组件层只负责渲染与事件绑定；数据归一化、分区切换、失败回弹在这里便于 node --test 覆盖。

export const PLUS_MENU_SECTIONS = ['main', 'plugins', 'skills', 'interaction']

/** 打开菜单/切换分区；分区非法时回落主菜单。 */
export function resolvePlusMenuSection(section) {
  return PLUS_MENU_SECTIONS.includes(section) ? section : 'main'
}

/** 从 GET /api/plugins 响应提取当前入口可见的插件行（后端已按入口过滤）。 */
export function normalizePlusMenuPlugins(response) {
  const data = response?.data || {}
  const plugins = Array.isArray(data.plugins) ? data.plugins : []
  return plugins.map(plugin => ({
    id: String(plugin.id || ''),
    name: String(plugin.name || plugin.id || ''),
    description: String(plugin.description || ''),
    risk: String(plugin.risk || 'read'),
    enabled: plugin.enabled === true,
    disabledReason: plugin.disabled_reason || null
  })).filter(plugin => plugin.id)
}

/** 入口显示名：未声明入口或处于内置综合入口时统一显示「综合」。 */
export function extractAssistantEntryLabel(response) {
  const data = response?.data || {}
  const entries = Array.isArray(data.entries) ? data.entries : []
  if (data.current_entry && data.current_entry !== 'general') {
    const current = entries.find(entry => entry.id === data.current_entry)
    if (current?.name) return String(current.name)
  }
  return '综合'
}

/**
 * 插件开关失败（409 依赖/预算/不可用）时的用户提示。
 * setPluginEnabled 抛出的 error.detail 为 {error, message, plugins?}。
 */
export function extractPluginToggleMessage(error) {
  const detail = error?.detail
  const message = typeof detail?.message === 'string' && detail.message.trim()
    ? detail.message.trim()
    : (typeof error?.message === 'string' && error.message.trim() ? error.message.trim() : '')
  if (!message) return '开关生效失败，请稍后重试'
  return detail?.plugins?.length ? `${message}（${detail.plugins.join('、')}）` : message
}

/**
 * 技能子面板行：复用命令面板的 normalizeSkills 产物，附加不兼容原因文案。
 * 不兼容的技能仍展示（置灰），让用户知道有什么、缺什么。
 */
export function buildPlusMenuSkillRows(skills) {
  return (Array.isArray(skills) ? skills : []).map(skill => ({
    id: skill.id,
    name: skill.name,
    description: skill.description || '',
    compatible: skill.compatible !== false,
    disabledTitle: skill.compatible !== false
      ? ''
      : `当前模式缺少：${(skill.missingTools || []).join('、') || '所需工具'}`
  }))
}

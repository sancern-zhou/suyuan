import { authFetch } from '@/auth/http.js'

/**
 * 插件启用 API（GET /api/plugins、PUT /api/plugins/{id}/enabled）。
 *
 * 启用即可见：项目声明候选集与默认值，用户开关跨会话生效，
 * 下一轮对话按当前配置组装工具集（没有会话内激活态）。
 */
const API_BASE = (import.meta.env?.VITE_API_BASE_URL || '/api').replace(/\/$/, '')

/**
 * 获取当前项目的插件与当前用户的启用状态。
 * @returns {Promise<Object>} { success, data: { hostModes, plugins, unavailable, budget }, summary }
 */
export async function getPlugins() {
  const response = await authFetch(`${API_BASE}/plugins`)
  if (!response.ok) {
    throw new Error(`获取插件列表失败: ${response.statusText}`)
  }
  return response.json()
}

/**
 * 改一个插件的用户级启用开关。
 * @param {string} pluginId 插件 id
 * @param {boolean} enabled 是否启用
 * @returns {Promise<Object>} 成功时返回更新后的列表；冲突（依赖、预算、不可用）时抛错
 */
export async function setPluginEnabled(pluginId, enabled) {
  const response = await authFetch(
    `${API_BASE}/plugins/${encodeURIComponent(pluginId)}/enabled`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: Boolean(enabled) })
    }
  )
  const payload = await response.json().catch(() => null)
  if (!response.ok) {
    // 409 时后端给 {error, message, ...}；其余状态给 detail 字符串或同形对象
    const detail = payload?.detail ?? payload
    const error = new Error(detail?.message || `更新插件状态失败: ${response.statusText}`)
    error.code = detail?.error || 'update_failed'
    error.detail = detail
    throw error
  }
  return payload
}

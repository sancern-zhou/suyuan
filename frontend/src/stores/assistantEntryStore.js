import { reactive } from 'vue'
import { getPlugins, setAssistantEntry } from '../api/pluginManagement.js'

// Web 助手入口预设（能力组合）。入口只决定默认启用哪些插件和一小段场景说明，
// 不是新的 Agent 模式，也不是权限边界；切换从下一轮对话生效，与插件开关同规则。
export const assistantEntryStore = reactive({
  entries: [],
  currentEntry: 'general',
  loaded: false,
  error: ''
})

let pending = null

/** 读取入口与当前选择；插件接口同时承载入口清单，避免再开一条配置通道。 */
export async function loadAssistantEntries(force = false) {
  if (pending) return pending
  if (assistantEntryStore.loaded && !force) return assistantEntryStore
  pending = (async () => {
    try {
      const payload = await getPlugins()
      const data = payload?.data || {}
      assistantEntryStore.entries = Array.isArray(data.entries) ? data.entries : []
      assistantEntryStore.currentEntry = data.current_entry || 'general'
      assistantEntryStore.error = ''
      assistantEntryStore.loaded = true
    } catch (error) {
      // 入口清单加载失败不阻塞对话：保持综合入口，由后端按项目默认组装。
      assistantEntryStore.error = error?.message || '入口信息加载失败'
    } finally {
      pending = null
    }
    return assistantEntryStore
  })()
  return pending
}

export async function chooseAssistantEntry(entryId) {
  if (!entryId || entryId === assistantEntryStore.currentEntry) return assistantEntryStore
  const payload = await setAssistantEntry(entryId)
  const data = payload?.data || {}
  assistantEntryStore.entries = Array.isArray(data.entries) ? data.entries : assistantEntryStore.entries
  assistantEntryStore.currentEntry = data.current_entry || entryId
  assistantEntryStore.loaded = true
  return assistantEntryStore
}

/**
 * 重置回内置综合入口：登录落地 / 新建对话时调用，保证每次进来都从综合开始。
 * 服务端偏好一并重置（下一轮按综合入口组装）；失败不阻塞页面，仅记录告警，
 * 后端在偏好缺失时同样按综合入口兜底。
 */
export async function resetAssistantEntryToGeneral() {
  assistantEntryStore.currentEntry = 'general'
  try {
    await setAssistantEntry('general')
    assistantEntryStore.loaded = true
  } catch (error) {
    console.warn('[assistantEntry] 重置综合入口失败，本轮按本地综合入口组装:', error)
  }
  return assistantEntryStore
}

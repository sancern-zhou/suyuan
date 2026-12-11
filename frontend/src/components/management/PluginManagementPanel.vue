<template>
  <div class="management-panel plugin-management-panel">
    <div class="list-view">
      <header class="page-header">
        <div class="header-title">
          <h2>插件</h2>
          <span class="count-chip">{{ enabledCountLabel }}</span>
        </div>
        <div class="header-tools">
          <button
            type="button"
            class="icon-btn"
            :disabled="loading || busy !== null"
            title="刷新插件列表"
            @click="loadPlugins"
          >
            <svg class="refresh-icon" :class="{ spinning: loading }" viewBox="0 0 24 24" aria-hidden="true">
              <path d="M20 11a8 8 0 1 0-2.6 6" />
              <path d="M20 5v6h-6" />
            </svg>
          </button>
          <button type="button" class="icon-btn" title="关闭" @click="$emit('close')">
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="m6 6 12 12M18 6 6 18" />
            </svg>
          </button>
        </div>
      </header>

      <p v-if="hostHint" class="host-hint">{{ hostHint }}</p>

      <div v-if="loading" class="skeleton-list" aria-busy="true">
        <div v-for="index in 3" :key="index" class="skeleton-row">
          <span class="skeleton-lines">
            <span class="skeleton-line short"></span>
            <span class="skeleton-line"></span>
          </span>
        </div>
      </div>

      <div v-else-if="!plugins.length && !unavailable.length" class="empty-state">
        <p>当前项目未开放插件。开放插件后可在此按需启用专业能力。</p>
      </div>

      <template v-else>
        <ul class="plugin-list">
          <li v-for="plugin in plugins" :key="plugin.id" class="plugin-row" :class="{ disabled: !plugin.enabled }">
            <div class="plugin-main">
              <div class="plugin-title">
                <span class="plugin-name">{{ plugin.name }}</span>
                <span class="risk-badge" :class="`risk-${plugin.risk}`">{{ riskLabel(plugin.risk) }}</span>
                <span v-if="plugin.user_override === null || plugin.user_override === undefined" class="default-chip">
                  {{ plugin.default_enabled ? '默认启用' : '默认停用' }}
                </span>
                <span v-else-if="plugin.user_override !== plugin.default_enabled" class="default-chip custom">自选</span>
              </div>
              <p class="plugin-description">{{ plugin.description }}</p>
              <p class="plugin-meta">
                <span v-if="plugin.requires.length">依赖：{{ plugin.requires.join('、') }}</span>
                <span v-if="plugin.required_by.length">被依赖：{{ plugin.required_by.join('、') }}</span>
                <span>常驻 {{ plugin.resident.length }} 个工具<template v-if="plugin.deferred.length">，按需 {{ plugin.deferred.length }} 个</template></span>
              </p>
              <p v-if="plugin.disabled_reason" class="row-error">{{ plugin.disabled_reason.detail }}</p>
              <p v-if="rowError === plugin.id" class="row-error">{{ rowErrorMessage }}</p>
            </div>
            <label class="switch">
              <input
                type="checkbox"
                :checked="plugin.enabled"
                :disabled="busy !== null"
                :aria-label="`启用插件 ${plugin.name}`"
                @change="toggle(plugin, $event)"
              />
              <span class="switch-track" aria-hidden="true"></span>
            </label>
          </li>
        </ul>

        <ul v-if="unavailable.length" class="unavailable-list">
          <li v-for="item in unavailable" :key="item.id" class="unavailable-row">
            <span class="unavailable-name">{{ item.name }}</span>
            <span class="unavailable-reason">{{ reasonLabel(item.reason) }}</span>
            <span class="unavailable-detail" :title="item.detail">{{ item.detail }}</span>
          </li>
        </ul>
      </template>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { getPlugins, setPluginEnabled } from '@/api/pluginManagement.js'

defineEmits(['close'])

const loading = ref(false)
const busy = ref(null)
const hostModes = ref([])
const plugins = ref([])
const unavailable = ref([])
const entries = ref([])
const currentEntry = ref('general')
const rowError = ref(null)
const rowErrorMessage = ref('')

const enabledCountLabel = computed(() => {
  const total = plugins.value.length
  if (!total) return '未开放'
  const enabled = plugins.value.filter(plugin => plugin.enabled).length
  return `${enabled}/${total} 已启用`
})

const currentEntryName = computed(() => (
  entries.value.find(entry => entry.id === currentEntry.value)?.name || '综合'
))

const hostHint = computed(() => {
  if (!hostModes.value.length) return ''
  const entryPart = entries.value.length ? `当前入口：${currentEntryName.value}，可在对话输入区切换。` : ''
  return `插件用于助手（Web/App）；对外发布类能力仍需在 Web 确认。${entryPart}开关从下一轮对话开始生效。`
})

const RISK_LABELS = { read: '只读', write: '可写', publish: '对外发布' }
const REASON_LABELS = {
  not_enabled: '项目未开放',
  invalid_manifest: '清单无效',
  tool_missing: '工具缺失',
  dependency_unavailable: '依赖不可用',
  budget_exceeded: '超出预算'
}

const riskLabel = risk => RISK_LABELS[risk] || risk
const reasonLabel = reason => REASON_LABELS[reason] || reason

async function loadPlugins() {
  loading.value = true
  rowError.value = null
  try {
    const payload = await getPlugins()
    hostModes.value = payload.data?.host_modes || []
    plugins.value = payload.data?.plugins || []
    unavailable.value = payload.data?.unavailable || []
    entries.value = payload.data?.entries || []
    currentEntry.value = payload.data?.current_entry || 'general'
  } catch (error) {
    rowError.value = ''
    rowErrorMessage.value = error.message || '获取插件列表失败'
  } finally {
    loading.value = false
  }
}

async function toggle(plugin, event) {
  const enabled = event.target.checked
  busy.value = plugin.id
  rowError.value = null
  try {
    const payload = await setPluginEnabled(plugin.id, enabled)
    hostModes.value = payload.data?.host_modes || hostModes.value
    plugins.value = payload.data?.plugins || plugins.value
    unavailable.value = payload.data?.unavailable || unavailable.value
    entries.value = payload.data?.entries || entries.value
    currentEntry.value = payload.data?.current_entry || currentEntry.value
  } catch (error) {
    // 开关回弹到服务端状态；409 的 message 说明原因（依赖、预算、不可用）
    event.target.checked = !enabled
    rowError.value = plugin.id
    rowErrorMessage.value = error.message
  } finally {
    busy.value = null
  }
}

onMounted(loadPlugins)
</script>

<style scoped>
.management-panel {
  height: 100%;
  overflow-y: auto;
  background: white;
}

.list-view {
  max-width: 760px;
  margin: 0 auto;
  padding: 20px 24px 32px;
}

.page-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.header-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
}

.header-title h2 {
  margin: 0;
  font-size: 18px;
}

.count-chip {
  font-size: 12px;
  color: #64748b;
  background: #f1f5f9;
  border-radius: 10px;
  padding: 2px 10px;
}

.header-tools {
  display: flex;
  gap: 8px;
}

.icon-btn {
  border: 1px solid #e2e8f0;
  background: white;
  border-radius: 8px;
  width: 32px;
  height: 32px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  color: #475569;
}

.icon-btn:hover:not(:disabled) {
  background: #f8fafc;
}

.icon-btn svg {
  width: 16px;
  height: 16px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.refresh-icon.spinning {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  to { transform: rotate(360deg); }
}

.host-hint {
  margin: 0 0 14px;
  font-size: 12px;
  color: #64748b;
}

.skeleton-list {
  display: grid;
  gap: 10px;
}

.skeleton-row {
  border: 1px solid #eef2f7;
  border-radius: 10px;
  padding: 14px;
}

.skeleton-lines {
  display: grid;
  gap: 8px;
}

.skeleton-line {
  height: 12px;
  border-radius: 6px;
  background: #eef2f7;
}

.skeleton-line.short {
  width: 40%;
}

.empty-state {
  padding: 48px 16px;
  text-align: center;
  color: #64748b;
  font-size: 13px;
}

.plugin-list,
.unavailable-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 10px;
}

.plugin-row {
  display: flex;
  align-items: center;
  gap: 16px;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 14px 16px;
}

.plugin-row.disabled .plugin-name,
.plugin-row.disabled .plugin-description {
  color: #94a3b8;
}

.plugin-main {
  flex: 1;
  min-width: 0;
}

.plugin-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.plugin-name {
  font-size: 14px;
  font-weight: 600;
  color: #0f172a;
}

.risk-badge {
  font-size: 11px;
  border-radius: 8px;
  padding: 1px 8px;
  border: 1px solid transparent;
}

.risk-read {
  color: #166534;
  background: #f0fdf4;
  border-color: #bbf7d0;
}

.risk-write {
  color: #1d4ed8;
  background: #eff6ff;
  border-color: #bfdbfe;
}

.risk-publish {
  color: #9a3412;
  background: #fff7ed;
  border-color: #fed7aa;
}

.default-chip {
  font-size: 11px;
  color: #64748b;
}

.default-chip.custom {
  color: #b45309;
}

.plugin-description {
  margin: 6px 0;
  font-size: 13px;
  line-height: 1.5;
  color: #334155;
}

.plugin-meta {
  margin: 0;
  display: flex;
  gap: 14px;
  flex-wrap: wrap;
  font-size: 12px;
  color: #94a3b8;
}

.row-error {
  margin: 8px 0 0;
  font-size: 12px;
  color: #b91c1c;
}

.switch {
  position: relative;
  display: inline-flex;
  align-items: center;
  cursor: pointer;
  flex-shrink: 0;
}

.switch input {
  position: absolute;
  opacity: 0;
  width: 100%;
  height: 100%;
  margin: 0;
  cursor: pointer;
}

.switch-track {
  width: 36px;
  height: 20px;
  border-radius: 10px;
  background: #cbd5e1;
  transition: background 0.15s ease;
  pointer-events: none;
}

.switch-track::after {
  content: '';
  position: absolute;
  top: 2px;
  left: 2px;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: white;
  transition: transform 0.15s ease;
}

.switch input:checked + .switch-track {
  background: #2563eb;
}

.switch input:checked + .switch-track::after {
  transform: translateX(16px);
}

.switch input:disabled + .switch-track {
  opacity: 0.6;
}

.unavailable-list {
  margin-top: 18px;
}

.unavailable-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  border: 1px dashed #e2e8f0;
  border-radius: 10px;
  padding: 10px 16px;
  font-size: 12px;
  color: #94a3b8;
}

.unavailable-name {
  font-weight: 600;
  color: #64748b;
}

.unavailable-reason {
  flex-shrink: 0;
}

.unavailable-detail {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}
</style>

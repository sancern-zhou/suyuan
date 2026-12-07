<template>
  <div class="management-panel shared-conversations-panel">
    <div class="panel-header">
      <h3>共享对话</h3>
    </div>

    <template v-if="!activeShare">
      <div v-if="error" class="panel-error">{{ error }}</div>

      <div v-if="loading && !shares.length" class="share-grid" aria-hidden="true">
        <div v-for="i in 4" :key="i" class="share-card skeleton-card">
          <span class="share-badge skeleton-block"></span>
          <span class="skeleton-body">
            <span class="skeleton-line" style="width: 72%"></span>
            <span class="skeleton-line" style="width: 45%"></span>
          </span>
        </div>
      </div>

      <div v-else-if="!shares.length" class="board-empty">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <circle cx="8" cy="8.5" r="3" />
          <circle cx="16.5" cy="10" r="2.4" />
          <path d="M3.5 19c.4-3 2.3-4.7 4.5-4.7s4.1 1.7 4.5 4.7" />
          <path d="M14 14.6c.8-.5 1.6-.8 2.5-.8 1.9 0 3.5 1.3 3.9 3.9" />
        </svg>
        <p class="board-empty-title">还没有人分享对话</p>
        <p class="board-empty-sub">在聊天页点击 AI 回复下方的「分享」按钮，把有价值的对话分享给大家</p>
      </div>

      <div v-else class="share-list">
        <div v-for="group in shareGroups" :key="group.key" class="share-date-group">
          <button
            class="share-date-header"
            type="button"
            @click="toggleDateGroup(group.key)"
          >
            <svg
              class="share-date-chevron"
              :class="{ collapsed: collapsedDateGroups[group.key] }"
              viewBox="0 0 24 24"
              aria-hidden="true"
            >
              <path d="m7 10 5 5 5-5" />
            </svg>
            <span>{{ group.label }}</span>
            <span class="share-date-rule"></span>
            <span class="share-date-count">{{ group.items.length }}</span>
          </button>
          <div v-if="!collapsedDateGroups[group.key]" class="share-grid">
            <button
              v-for="share in group.items"
              :key="share.share_id"
              class="share-card"
              @click="openDetail(share)"
            >
              <span class="share-badge" :style="{ background: badgeColor(share) }">{{ badgeChar(share) }}</span>
              <span class="share-card-body">
                <span class="share-card-title">{{ share.title }}</span>
                <span
                  v-if="modeChip(share)"
                  class="share-card-chip"
                  :style="{ color: modeChip(share).accent, borderColor: modeChip(share).accent }"
                >{{ modeChip(share).label }}</span>
              </span>
              <span
                v-if="share.owner?.user_id === currentUserId"
                class="share-withdraw"
                @click.stop="withdraw(share)"
              >撤回</span>
            </button>
          </div>
        </div>
      </div>
    </template>

    <template v-else>
      <div class="detail-header">
        <button class="panel-btn" @click="activeShare = null">← 返回列表</button>
        <div class="detail-title">
          <div class="detail-title-main">{{ activeShare.title }}</div>
          <div class="detail-title-meta">
            {{ activeShare.owner?.display_name || activeShare.owner?.username }} 分享于
            {{ formatTime(activeShare.created_at) }}
          </div>
        </div>
        <button
          type="button"
          class="panel-toggle-btn"
          :disabled="!reportFrameUrl"
          :title="reportCollapsed ? '显示右侧面板' : '隐藏右侧面板'"
          :aria-label="reportCollapsed ? '显示右侧面板' : '隐藏右侧面板'"
          @click="$emit('report-toggle')"
        >
          <svg class="panel-toggle-icon" viewBox="0 0 24 24" aria-hidden="true">
            <rect width="18" height="18" x="3" y="3" rx="2" />
            <path d="M15 3v18" />
            <path v-if="!reportCollapsed" d="m8 9 3 3-3 3" />
            <path v-else d="m10 15-3-3 3-3" />
          </svg>
        </button>
      </div>
      <div class="detail-body">
        <ConversationMessageList :views="messageViews" :chart-resources="inlineCharts" />
      </div>
    </template>

  </div>
</template>

<script setup>
import { computed, reactive, ref, watch, onBeforeUnmount } from 'vue'
import { useAuthStore } from '@/auth/authStore.js'
import ConversationMessageList from '@/components/ConversationMessageList.vue'
import { getAgentMode } from '@/config/agentModes.js'
import { projectConfig } from '@/config/projectConfig.js'
import { chartReferenceIds } from '@/services/chartReferencePattern.js'
import { indexInlineChartResources } from '@/services/inlineChartResources.js'
import {
  deleteSharedConversation,
  getSharedConversation,
  getSharedReportView,
  listSharedConversations
} from '@/api/sharedConversations'

const props = defineProps({
  reportCollapsed: {
    type: Boolean,
    default: false
  }
})

const emit = defineEmits(['report-open', 'report-close', 'report-toggle'])

const auth = useAuthStore()
const currentUserId = auth.user?.id || ''

const shares = ref([])
const loading = ref(false)
const error = ref('')
const activeShare = ref(null)

// 按日期分组折叠：key 为 YYYY-M-D，默认全部展开
const collapsedDateGroups = reactive({})

function toggleDateGroup(key) {
  collapsedDateGroups[key] = !collapsedDateGroups[key]
}

function dayGroupInfo(value) {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return { key: 'unknown', label: '未知时间', date: null }
  const now = new Date()
  const startOfDay = d => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
  const dayDiff = Math.round((startOfDay(now) - startOfDay(date)) / 86400000)
  let label
  if (dayDiff === 0) label = '今天'
  else if (dayDiff === 1) label = '昨天'
  else if (date.getFullYear() === now.getFullYear()) label = `${date.getMonth() + 1}月${date.getDate()}日`
  else label = `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日`
  return { key: `${date.getFullYear()}-${date.getMonth() + 1}-${date.getDate()}`, label, date }
}

const shareGroups = computed(() => {
  const groups = []
  const byKey = new Map()
  for (const share of shares.value) {
    const info = dayGroupInfo(share.created_at)
    let group = byKey.get(info.key)
    if (!group) {
      group = { key: info.key, label: info.label, items: [] }
      byKey.set(info.key, group)
      groups.push(group)
    }
    group.items.push(share)
  }
  return groups
})

function formatTime(value) {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleString('zh-CN', { hour12: false })
}

// 卡片首字徽章：取标题首字，颜色由 share_id 稳定散列
const BADGE_PALETTE = ['#4c8bf5', '#00b8a9', '#f6416c', '#ff9f43', '#7c6ff0', '#2dc3a5', '#f0705a']

function badgeChar(share) {
  const title = String(share?.title || '').trim()
  return title ? title[0].toUpperCase() : '共'
}

function badgeColor(share) {
  let hash = 0
  for (const ch of String(share?.share_id || '')) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0
  return BADGE_PALETTE[hash % BADGE_PALETTE.length]
}

function modeChip(share) {
  const mode = getAgentMode(share?.mode, projectConfig.agentModeOverrides)
  if (!mode) return null
  return { label: mode.shortName || mode.name, accent: mode.accent || '#2878ff' }
}

function messageRole(message) {
  return String(message?.type || message?.role || '').toLowerCase() === 'user' ? 'user' : 'assistant'
}

function messageText(message) {
  const content = message?.content || message?.data?.result?.content || ''
  return typeof content === 'string' ? content : ''
}

function visibleAttachments(message) {
  return Array.isArray(message?.attachments) ? message.attachments : []
}

function imageAttachments(message) {
  return visibleAttachments(message).filter(
    attachment => String(attachment.mime_type || '').startsWith('image/') && attachment.url
  )
}

function fileAttachments(message) {
  return visibleAttachments(message).filter(
    attachment =>
      !String(attachment.mime_type || '').startsWith('image/') &&
      attachment.url &&
      String(attachment.mime_type || '') !== 'application/json'
  )
}

// The share's own catalog also serves references to resources from earlier turns.
const inlineCharts = computed(() => indexInlineChartResources(
  activeShare.value?.resources, 'shared-conversations', activeShare.value?.share_id
))

const messageViews = computed(() => {
  const messages = activeShare.value?.messages || []
  return messages.map(message => {
    const role = messageRole(message)
    const text = messageText(message)
    if (role === 'user') return { role, text, images: [], files: [] }
    const inlineIds = new Set(chartReferenceIds(text).filter(id => inlineCharts.value.has(id)))
    return {
      role,
      text,
      images: imageAttachments(message).filter(attachment => !inlineIds.has(attachment.resource_id)),
      files: fileAttachments(message)
    }
  })
})

const reportFrameUrl = ref('')

async function reload() {
  loading.value = true
  error.value = ''
  try {
    const data = await listSharedConversations()
    shares.value = data.shares || []
  } catch (err) {
    error.value = err.message || '加载共享对话失败'
  } finally {
    loading.value = false
  }
}

async function openDetail(share) {
  error.value = ''
  reportFrameUrl.value = ''
  try {
    const detail = await getSharedConversation(share.share_id)
    activeShare.value = detail
    if (detail.has_report) {
      try {
        const data = await getSharedReportView(share.share_id)
        reportFrameUrl.value = data.url || ''
        emit('report-open', { url: reportFrameUrl.value, title: share.title })
      } catch {
        reportFrameUrl.value = ''
        emit('report-close')
      }
    } else {
      emit('report-close')
    }
  } catch (err) {
    error.value = err.message || '加载分享内容失败'
  }
}

// 消息的呈现（头像、Markdown、内联图表、鉴权图片、附件、灯箱）由 ConversationMessageList 负责，
// 这里只把分享的内容整理成它的输入。
watch(activeShare, (share) => {
  if (!share) emit('report-close')
})

onBeforeUnmount(() => {
  emit('report-close')
})

async function withdraw(share) {
  if (!window.confirm(`确定撤回分享「${share.title}」吗？`)) return
  try {
    await deleteSharedConversation(share.share_id)
    if (activeShare.value?.share_id === share.share_id) activeShare.value = null
    await reload()
  } catch (err) {
    error.value = err.message || '撤回失败'
  }
}

reload()
</script>

<style scoped>
.management-panel {
  height: 100%;
  overflow-y: auto;
  padding: 20px;
  background: white;
}

.panel-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;
  padding-bottom: 15px;
  border-bottom: 1px solid var(--border-2);
}

.panel-header h3 {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
  color: var(--text-1);
}

.panel-btn {
  padding: 6px 12px;
  border: 1px solid var(--color-primary);
  background: white;
  color: var(--color-primary);
  border-radius: 4px;
  cursor: pointer;
  font-size: 13px;
}

.panel-btn:hover {
  background: var(--color-primary);
  color: white;
}

.panel-btn.primary {
  background: var(--color-primary);
  color: white;
}

.panel-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.panel-hint,
.panel-error {
  padding: 10px 4px;
  font-size: 13px;
  color: var(--text-2, #555);
}

.panel-error {
  color: var(--color-danger, #d03050);
}

.share-list {
  display: flex;
  flex-direction: column;
  gap: 18px;
  animation: boardFadeIn 0.22s ease;
}

.share-date-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.share-date-header {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 2px;
  border: none;
  background: transparent;
  color: var(--text-1, #2f3a4c);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  text-align: left;
}

.share-date-header:hover {
  color: #1976d2;
}

.share-date-rule {
  flex: 1;
  height: 1px;
  background: var(--border-2, #e3e8f0);
}

.share-date-count {
  font-size: 12px;
  font-weight: 400;
  color: var(--text-3, #8a94a6);
}

.share-date-chevron {
  width: 14px;
  height: 14px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
  transition: transform 0.15s ease;
}

.share-date-chevron.collapsed {
  transform: rotate(-90deg);
}

.share-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
  gap: 12px;
}

.share-card {
  position: relative;
  display: flex;
  align-items: flex-start;
  gap: 12px;
  text-align: left;
  border: 1px solid var(--border-2, #e3e8f0);
  border-radius: 14px;
  padding: 14px 16px;
  background: white;
  cursor: pointer;
  transition: transform 0.15s ease, box-shadow 0.15s ease, border-color 0.15s ease;
}

.share-card:hover {
  border-color: var(--color-primary, #1976d2);
  transform: translateY(-2px);
  box-shadow: 0 6px 18px rgba(25, 118, 210, 0.12);
}

.share-card:active {
  transform: translateY(0);
  box-shadow: none;
}

.share-badge {
  flex: 0 0 auto;
  width: 38px;
  height: 38px;
  border-radius: 12px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: white;
  font-size: 17px;
  font-weight: 600;
}

.share-card-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
}

.share-card-title {
  font-size: 15px;
  font-weight: 600;
  line-height: 1.45;
  color: var(--text-1, #2f3a4c);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.share-card:hover .share-card-title {
  color: var(--color-primary, #1976d2);
}

.share-card-chip {
  font-size: 11px;
  line-height: 1;
  padding: 3px 8px;
  border: 1px solid;
  border-radius: 999px;
  background: white;
}

.share-withdraw {
  position: absolute;
  top: 8px;
  right: 12px;
  font-size: 12px;
  color: var(--color-danger, #d03050);
  opacity: 0;
  transition: opacity 0.15s ease;
}

.share-card:hover .share-withdraw {
  opacity: 1;
}

.skeleton-card {
  pointer-events: none;
}

.skeleton-block,
.skeleton-line {
  display: block;
  border-radius: 6px;
  background: linear-gradient(90deg, #eef1f6 25%, #f7f9fc 40%, #eef1f6 55%);
  background-size: 200% 100%;
  animation: skeletonShimmer 1.3s infinite;
}

.skeleton-body {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 2px;
}

@keyframes skeletonShimmer {
  from { background-position: 200% 0; }
  to { background-position: -200% 0; }
}

.board-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 56px 16px 40px;
  text-align: center;
  animation: boardFadeIn 0.22s ease;
}

.board-empty svg {
  width: 44px;
  height: 44px;
  fill: none;
  stroke: #b9c4d4;
  stroke-width: 1.5;
  stroke-linecap: round;
  stroke-linejoin: round;
  margin-bottom: 6px;
}

.board-empty-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-1, #2f3a4c);
}

.board-empty-sub {
  font-size: 13px;
  color: var(--text-3, #8a94a6);
  max-width: 320px;
  line-height: 1.6;
}

@keyframes boardFadeIn {
  from { opacity: 0; transform: translateY(6px); }
  to { opacity: 1; transform: none; }
}

.detail-header {
  position: sticky;
  top: 0;
  z-index: 5;
  display: flex;
  align-items: flex-start;
  gap: 12px;
  margin: 0 -4px 16px;
  padding: 10px 4px 12px;
  background: rgba(255, 255, 255, 0.96);
  backdrop-filter: blur(6px);
  border-bottom: 1px solid var(--border-2, #e3e8f0);
  animation: boardFadeIn 0.22s ease;
}

.detail-header .panel-toggle-btn {
  margin-left: auto;
  flex: 0 0 auto;
}

.panel-toggle-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: none;
  background: transparent;
  color: #64748b;
  cursor: pointer;
  border-radius: 8px;
  transition: background-color 0.2s, color 0.2s;
}

.panel-toggle-btn:hover:not(:disabled) {
  background: var(--bg-2, #f1f4f9);
  color: var(--text-1, #2f3a4c);
}

.panel-toggle-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.panel-toggle-icon {
  width: 16px;
  height: 16px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.detail-title-main {
  font-size: 17px;
  font-weight: 600;
  color: var(--text-1, #2f3a4c);
  line-height: 1.4;
}

.detail-title-meta {
  font-size: 12px;
  color: var(--text-3, #8a94a6);
  margin-top: 4px;
}

.detail-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-width: 860px;
  animation: boardFadeIn 0.22s ease;
}

/* 消息行与内联图表的样式随渲染一起移到了 ConversationMessageList */
</style>

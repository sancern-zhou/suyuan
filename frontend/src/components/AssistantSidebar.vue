<template>
  <aside class="assistant-sidebar" :class="{ collapsed: isCollapsed }">
    <div class="sidebar-header">
      <template v-if="!isCollapsed">
        <div class="header-title-wrapper">
          <div class="brand-copy">
            <h2>
              <a
                v-if="projectConfig.brandLink"
                class="brand-link"
                :href="projectConfig.brandLink"
                title="返回上一级平台选择"
              >{{ projectConfig.brandName }}</a>
              <span v-else>{{ projectConfig.brandName }}</span>
            </h2>
          </div>
        </div>
      </template>
      <a
        v-else-if="projectConfig.brandLink"
        class="brand-mark brand-link"
        :href="projectConfig.brandLink"
        title="返回上一级平台选择"
      >{{ brandInitial }}</a>
      <div v-else class="brand-mark" :title="projectConfig.brandName">
        {{ brandInitial }}
      </div>
    </div>

    <!-- 核心工作入口固定在 header 下方 -->
    <div class="primary-navigation">
      <div class="new-session-section">
        <!-- 新建任务：项目声明 assistant 快捷入口时展示，直达助手模式的新对话，固定排在平台入口之前 -->
        <button
          v-if="newTaskEntry"
          class="module-card"
          :class="{ active: isActive(newTaskEntry.action) }"
          type="button"
          @click="handleModuleSelect(newTaskEntry.action)"
          :title="isCollapsed ? newTaskEntry.title : ''"
        >
          <span class="module-icon" v-html="getModuleIcon(newTaskEntry.icon)"></span>
          <div v-if="!isCollapsed" class="module-info">
            <p class="module-title">{{ newTaskEntry.title }}</p>
          </div>
        </button>
        <button
          class="module-card"
          :class="{ active: isActive('agent-platform') }"
          type="button"
          @click="handleModuleSelect('agent-platform')"
          :title="isCollapsed ? platformEntryLabel : ''"
        >
          <span class="module-icon" v-html="getModuleIcon('agent-platform')"></span>
          <div v-if="!isCollapsed" class="module-info">
            <p class="module-title">{{ platformEntryLabel }}</p>
          </div>
        </button>
        <button
          v-if="projectConfig.hasModule('xuchang-air-quality')"
          class="module-card"
          :class="{ active: isActive('air-quality-forecast') }"
          type="button"
          @click="handleModuleSelect('air-quality-forecast')"
          :title="isCollapsed ? '预报预测' : ''"
        >
          <span class="module-icon" v-html="getModuleIcon('air-quality-forecast')"></span>
          <div v-if="!isCollapsed" class="module-info">
            <p class="module-title">预报预测</p>
          </div>
        </button>
        <button
          v-if="projectConfig.project !== 'jiangsu-ops'"
          class="module-card"
          :class="{ active: isActive('query-dashboard') }"
          type="button"
          @click="handleModuleSelect('query-dashboard')"
          :title="isCollapsed ? queryDashboardModule.title : ''"
        >
          <span class="module-icon" v-html="getModuleIcon('query-dashboard')"></span>
          <div v-if="!isCollapsed" class="module-info">
            <p class="module-title">{{ queryDashboardModule.label }}</p>
          </div>
        </button>
        <button
          v-for="task in taskWorkspaceEntries"
          :key="task.task_id"
          class="module-card"
          :class="{ active: activeModule === `task-workspace:${task.task_id}` }"
          type="button"
          @click="$emit('action', { type: 'task-workspace', taskId: task.task_id })"
          :title="isCollapsed ? task.workspace_entry?.title || task.name : ''"
        >
          <span class="module-icon" v-html="getModuleIcon('scheduled-tasks')"></span>
          <div v-if="!isCollapsed" class="module-info">
            <p class="module-title">{{ task.workspace_entry?.title || task.name }}</p>
          </div>
        </button>
        <!-- 工作台：只列出启动时已注册的场景包；没有注册的项目不出现这一组，界面不变 -->
        <button
          v-for="workbench in workbenches"
          :key="workbench.id"
          class="module-card"
          :class="{ active: isActive(`workbench:${workbench.id}`) }"
          type="button"
          @click="$emit('action', { type: 'workbench', workbenchId: workbench.id })"
          :title="isCollapsed ? workbench.title : ''"
        >
          <span class="module-icon" v-html="getModuleIcon('workbench')"></span>
          <div v-if="!isCollapsed" class="module-info">
            <p class="module-title">{{ workbench.title }}</p>
          </div>
        </button>
        <button
          class="module-card"
          :class="{ active: isActive('knowledge-base') }"
          type="button"
          @click="handleModuleSelect('knowledge-base')"
          :title="isCollapsed ? '知识管理' : ''"
        >
          <span class="module-icon" v-html="getModuleIcon('knowledge-base')"></span>
          <div v-if="!isCollapsed" class="module-info">
            <p class="module-title">知识管理</p>
          </div>
        </button>
        <div
          v-if="projectConfig.project === 'jiangsu-ops'"
          ref="quickEntryRef"
          class="quick-entry"
          :class="{ open: quickEntryOpen }"
          @mouseenter="openQuickEntry"
          @mouseleave="scheduleQuickEntryClose"
        >
          <button
            class="module-card"
            :class="{ active: quickEntryActive }"
            type="button"
            aria-haspopup="menu"
            :aria-expanded="quickEntryOpen"
            @click="toggleQuickEntry"
            @focus="openQuickEntry"
            :title="isCollapsed ? '快捷入口' : ''"
          >
            <span class="module-icon" v-html="getModuleIcon('quick-entry')"></span>
            <div v-if="!isCollapsed" class="module-info">
              <p class="module-title">快捷入口</p>
            </div>
            <span v-if="!isCollapsed" class="quick-entry-caret" aria-hidden="true"></span>
          </button>
          <div
            v-if="quickEntryOpen"
            class="quick-entry-flyout"
            role="menu"
            aria-label="运维快捷入口"
          >
            <button
              v-for="entry in quickEntries"
              :key="entry.id"
              class="quick-entry-item"
              :class="{ active: isActive(entry.id) }"
              type="button"
              role="menuitem"
              @click="handleQuickEntrySelect(entry.id)"
            >
              <span class="module-icon" v-html="getModuleIcon(entry.icon)"></span>
              <span class="quick-entry-label">{{ entry.name }}</span>
            </button>
          </div>
        </div>
        <button
          v-if="showSharedConversations"
          class="module-card"
          :class="{ active: isActive('shared-conversations') }"
          type="button"
          @click="handleModuleSelect('shared-conversations')"
          :title="isCollapsed ? '共享对话' : ''"
        >
          <span class="module-icon" v-html="getModuleIcon('shared-conversations')"></span>
          <div v-if="!isCollapsed" class="module-info">
            <p class="module-title">共享对话</p>
          </div>
        </button>
        <button
          class="module-card"
          :class="{ active: isActive('platform-guide') }"
          type="button"
          @click="handleModuleSelect('platform-guide')"
          :title="isCollapsed ? '平台使用说明' : ''"
        >
          <span class="module-icon" v-html="getModuleIcon('platform-guide')"></span>
          <div v-if="!isCollapsed" class="module-info">
            <p class="module-title">平台使用说明</p>
          </div>
        </button>
      </div>

      <div class="module-list">
        <div
          v-for="group in moduleGroups"
          :key="group.id"
          class="module-group"
        >
          <button
            v-for="module in group.modules"
            :key="module.id"
            class="module-card"
            :class="{ active: isActive(module.id) }"
            type="button"
            @click="handleModuleSelect(module.id)"
            :title="isCollapsed ? module.name : ''"
          >
            <span class="module-icon" v-html="getModuleIcon(module.id)"></span>
            <div v-if="!isCollapsed" class="module-info">
              <p class="module-title">{{ module.name }}</p>
            </div>
          </button>
        </div>
      </div>
    </div>

    <div class="sidebar-scroll-area">
      <!-- 最近对话列表 -->
      <div v-if="!isCollapsed" class="recent-sessions-section">
        <div class="recent-sessions-header">
          <span class="recent-sessions-title">{{ conversationListTitle }}</span>
          <div class="conversation-view-actions">
            <button
              v-if="conversationListView === CONVERSATION_LIST_VIEW.RECENT"
              class="conversation-view-icon"
              :class="{ active: conversationLayout === CONVERSATION_LIST_LAYOUT.GROUPED }"
              type="button"
              @click="toggleConversationLayout"
              :title="conversationLayout === CONVERSATION_LIST_LAYOUT.GROUPED ? '切换为按时间排列' : '按智能体分组'"
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M5 6h14" />
                <path d="M5 12h9" />
                <path d="M5 18h5" />
                <circle cx="18.5" cy="16.5" r="2.5" />
                <path d="m20.5 18.5 1.5 1.5" />
              </svg>
            </button>
            <button
              class="conversation-view-icon"
              :class="{ active: conversationListView === CONVERSATION_LIST_VIEW.CASES }"
              type="button"
              @click="toggleConversationView(CONVERSATION_LIST_VIEW.CASES)"
              title="查看案例库"
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M6 4.5h12a1 1 0 0 1 1 1v14l-7-3.5-7 3.5v-14a1 1 0 0 1 1-1Z" />
                <path d="M9 8h6" />
                <path d="M9 11h4" />
              </svg>
            </button>
            <button
              class="conversation-view-icon"
              :class="{ active: conversationListView === CONVERSATION_LIST_VIEW.IM }"
              type="button"
              @click="toggleConversationView(CONVERSATION_LIST_VIEW.IM)"
              title="查看IM对话"
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M5 5.5h14v10H9l-4 3v-13Z" />
                <path d="M8.5 9h7" />
                <path d="M8.5 12h4.5" />
              </svg>
            </button>
          </div>
        </div>
        <div class="recent-sessions-list">
          <div v-if="activeSessionList.length === 0" class="recent-session-empty">
            {{ conversationListEmptyText }}
          </div>
          <div
            v-for="group in sidebarSessionGroups"
            :key="group.key"
            class="session-mode-group"
            :class="{ 'has-header': !!group.header }"
          >
            <button
              v-if="group.header"
              class="session-mode-header"
              type="button"
              :aria-expanded="!isModeGroupCollapsed(group.key)"
              @click="toggleModeGroup(group.key)"
            >
              <svg class="session-mode-icon" viewBox="0 0 24 24" aria-hidden="true">
                <path d="M4 7a1.5 1.5 0 0 1 1.5-1.5h3.6l2 2h7.4A1.5 1.5 0 0 1 20 9v8.5a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 4 17.5V7Z" />
              </svg>
              <span class="session-mode-name">{{ group.header.label }}</span>
              <span class="session-mode-count">{{ group.sessions.length }}</span>
              <svg class="session-mode-chevron" :class="{ collapsed: isModeGroupCollapsed(group.key) }" viewBox="0 0 24 24" aria-hidden="true">
                <path d="m7 10 5 5 5-5" />
              </svg>
            </button>
            <template v-if="!group.header || !isModeGroupCollapsed(group.key)">
              <div
                v-for="session in group.sessions"
                :key="session.session_id"
                class="recent-session-item"
                :class="{ running: session.is_running }"
                @click="loadSession(session)"
              >
                <span class="session-query">{{ truncateQuery(session.query, 30) }}</span>
                <span
                  v-if="sessionOwnerBadge(session)"
                  class="session-owner"
                  :title="`${sessionOwnerBadge(session)}的会话`"
                >{{ sessionOwnerBadge(session) }}</span>
                <span v-if="session.unread_count > 0" class="session-unread" aria-label="未读消息">{{ session.unread_count }}</span>
                <span class="session-time">{{ session.is_running ? '运行中' : formatTime(session.updated_at) }}</span>
              </div>
            </template>
          </div>
        </div>
      </div>
    </div>

    <div ref="settingsFooterRef" class="user-settings-footer">
      <div
        v-if="settingsMenuOpen"
        id="sidebar-user-settings-menu"
        class="user-settings-menu"
        role="menu"
        aria-label="系统管理"
      >
        <button
          v-for="module in settingsModules"
          :key="module.id"
          class="settings-menu-item"
          :class="{ active: isActive(module.id) }"
          type="button"
          role="menuitem"
          @click="handleSettingsSelect(module.id)"
        >
          <span class="module-icon" v-html="getModuleIcon(module.id)"></span>
          <span>{{ module.name }}</span>
        </button>
        <div class="settings-menu-divider" role="separator"></div>
        <button
          class="settings-menu-item danger"
          type="button"
          role="menuitem"
          :disabled="loggingOut"
          @click="handleLogout"
        >
          <span class="module-icon" v-html="logoutIcon"></span>
          <span>{{ loggingOut ? '退出中…' : '退出登录' }}</span>
        </button>
      </div>

      <div class="user-identity" :title="userDisplayName">
        <span v-if="isCollapsed" class="user-initial" aria-hidden="true">{{ userInitial }}</span>
        <span v-else class="user-name">{{ userDisplayName }}</span>
      </div>
      <button
        class="qrcode-toggle"
        type="button"
        aria-label="扫码下载溯源 App"
        title="扫码下载溯源 App"
        @click.stop="qrcodeDialogOpen = true"
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <rect x="3" y="3" width="7" height="7" rx="1" />
          <rect x="14" y="3" width="7" height="7" rx="1" />
          <rect x="3" y="14" width="7" height="7" rx="1" />
          <path d="M14 14h3v3h-3z" />
          <path d="M18 18h3v3h-3z" />
          <path d="M21 14h-3" />
          <path d="M14 21v-3" />
        </svg>
      </button>
      <button
        class="settings-toggle"
        type="button"
        aria-label="打开系统设置"
        aria-controls="sidebar-user-settings-menu"
        :aria-expanded="settingsMenuOpen"
        @click.stop="toggleSettingsMenu"
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <circle cx="12" cy="12" r="3" />
          <path d="M19.4 15a1.7 1.7 0 0 0 .34 1.88l.06.06-2.86 2.86-.06-.06A1.7 1.7 0 0 0 15 19.4a1.7 1.7 0 0 0-1 .6 1.7 1.7 0 0 0-.4 1.1V21H9.55v-.1A1.7 1.7 0 0 0 8.5 19.4a1.7 1.7 0 0 0-1.88.34l-.06.06-2.86-2.86.06-.06A1.7 1.7 0 0 0 4.1 15a1.7 1.7 0 0 0-.6-1 1.7 1.7 0 0 0-1.1-.4H2.3V9.55h.1A1.7 1.7 0 0 0 4.1 8.5a1.7 1.7 0 0 0-.34-1.88l-.06-.06L6.56 3.7l.06.06A1.7 1.7 0 0 0 8.5 4.1a1.7 1.7 0 0 0 1-.6 1.7 1.7 0 0 0 .4-1.1V2.3h4.05v.1A1.7 1.7 0 0 0 15 4.1a1.7 1.7 0 0 0 1.88-.34l.06-.06 2.86 2.86-.06.06A1.7 1.7 0 0 0 19.4 8.5a1.7 1.7 0 0 0 .6 1 1.7 1.7 0 0 0 1.1.4h.1v4.05h-.1A1.7 1.7 0 0 0 19.4 15Z" />
        </svg>
      </button>
    </div>
    <AppDownloadQrcodeDialog :visible="qrcodeDialogOpen" @close="qrcodeDialogOpen = false" />
  </aside>
</template>

<script setup>
import { authFetch } from '@/auth/http.js'
import { projectConfig } from '@/config/projectConfig.js'
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useAuthStore } from '@/auth/authStore.js'
import { useReactStore } from '@/stores/reactStore'
import {
  CONVERSATION_LIST_LAYOUT,
  CONVERSATION_LIST_VIEW,
  compareConversationRecency,
  localConversationFallback,
  parseConversationTimestamp,
  filterSidebarConversations,
  groupSidebarConversationsByMode,
  readSidebarConversationLayout,
  toggleConversationListView,
  writeSidebarConversationLayout
} from './conversationListPolicy.js'
import { AGENT_MODE_IDS, getAgentMode } from '@/config/agentModes.js'
import { filterSidebarModules } from './sidebarProjectModules.js'
import { listWorkbenches } from './workbench/workbenchRegistry.js'
import { isAdminUser, sidebarOwnerBadge } from './management/sessionHistoryAccess.js'
import AppDownloadQrcodeDialog from '@/components/AppDownloadQrcodeDialog.vue'

const router = useRouter()
const auth = useAuthStore()
const store = useReactStore()

const props = defineProps({
  activeModule: {
    type: String,
    default: 'general-agent'
  },
  collapsed: {
    type: Boolean,
    default: false
  },
  taskWorkspaceEntries: {
    type: Array,
    default: () => []
  }
})

const emit = defineEmits(['update:activeModule', 'select', 'action', 'loadSession'])

// 内部折叠状态，优先使用外部传入的props
const isCollapsed = ref(props.collapsed)
const settingsFooterRef = ref(null)
const settingsMenuOpen = ref(false)
const qrcodeDialogOpen = ref(false)
const closeSettingsMenu = () => {
  settingsMenuOpen.value = false
}
const toggleSettingsMenu = () => {
  settingsMenuOpen.value = !settingsMenuOpen.value
}

// 监听外部props变化
watch(() => props.collapsed, (newValue) => {
  isCollapsed.value = newValue
  closeSettingsMenu()
  closeQuickEntry()
})

const userDisplayName = computed(() => {
  const name = auth.user?.name || auth.user?.userName || '当前用户'
  return String(name).trim() || '当前用户'
})
const userInitial = computed(() => Array.from(userDisplayName.value)[0] || '用')
const isAdmin = computed(() => isAdminUser(auth.user))
const sessionOwnerBadge = (session) => isAdmin.value
  ? sidebarOwnerBadge(session, auth.user?.id || '', { includeCurrentUser: true })
  : ''

const brandInitial = computed(() => Array.from(projectConfig.brandName || '')[0] || '')

const recentSessions = ref([])
const refreshingSessions = ref(false)
const conversationListView = ref(CONVERSATION_LIST_VIEW.RECENT)
const conversationLayout = ref(readSidebarConversationLayout())
const collapsedModeGroups = ref([])
const RECENT_SESSIONS_LIMIT = 30
const SESSION_FETCH_LIMIT = 200
let recentSessionsTimer = null

watch(conversationLayout, layout => writeSidebarConversationLayout(layout))

const toggleConversationLayout = () => {
  conversationLayout.value = conversationLayout.value === CONVERSATION_LIST_LAYOUT.GROUPED
    ? CONVERSATION_LIST_LAYOUT.FLAT
    : CONVERSATION_LIST_LAYOUT.GROUPED
  collapsedModeGroups.value = []
}

const toggleModeGroup = mode => {
  collapsedModeGroups.value = collapsedModeGroups.value.includes(mode)
    ? collapsedModeGroups.value.filter(item => item !== mode)
    : [...collapsedModeGroups.value, mode]
}

const isModeGroupCollapsed = mode => collapsedModeGroups.value.includes(mode)

const handleSessionCaseUpdated = () => {
  refreshRecentSessions({ silent: true })
}

const mergedRecentSessions = computed(() => {
  const localSessions = Object.values(store.sessionStates || {})
    .filter(session => session.sessionId)
    .map(session => {
      const firstUser = session.messages?.find(m => m.type === 'user')

      // 获取会话标题：优先使用文本内容，其次使用附件名称，最后使用默认标题
      let queryTitle = '新对话'
      if (firstUser?.content && firstUser.content.trim()) {
        queryTitle = firstUser.content.trim()
      } else if (firstUser?.attachments && firstUser.attachments.length > 0) {
        const firstAttachment = firstUser.attachments[0]
        queryTitle = firstAttachment.name || firstAttachment.filename || '附件'
      }

      return {
        session_id: session.sessionId,
        query: queryTitle,
        // 本地会话用首条消息时间做稳定兜底（服务端记录优先覆盖）。绝不能用
        // “当前时刻”或最后一条消息时间，否则切换对话会把旧会话顶到最前。
        // 消息时间可能是库里的本地 CST，统一转成 UTC ISO 再参与比较。
        updated_at: localConversationFallback(firstUser?.timestamp),
        is_running: !!session.isAnalyzing,
        is_local: true,
        ...(session.mode ? { mode: session.mode } : {}),
        ...(session.conversationAccess?.source
          ? { source: session.conversationAccess.source }
          : {})
      }
    })

  const byId = new Map()
  for (const session of recentSessions.value) {
    byId.set(session.session_id, session)
  }
  for (const session of localSessions) {
    const existing = byId.get(session.session_id) || {}
    const metadata = {
      ...(existing.metadata || {}),
      ...(session.mode ? { mode: session.mode } : {})
    }
    byId.set(session.session_id, {
      ...existing,
      ...session,
      updated_at: existing.updated_at || session.updated_at,
      ...(Object.keys(metadata).length ? { metadata } : {})
    })
  }

  return Array.from(byId.values()).sort(compareConversationRecency)
})

const displayedRecentSessions = computed(() => {
  return filterSidebarConversations(
    mergedRecentSessions.value,
    CONVERSATION_LIST_VIEW.RECENT
  ).slice(0, RECENT_SESSIONS_LIMIT)
})

const caseLibrarySessions = computed(() => {
  return filterSidebarConversations(
    mergedRecentSessions.value,
    CONVERSATION_LIST_VIEW.CASES
  )
    .sort((a, b) => {
      const aMarked = a.metadata?.case_marked_at || a.updated_at
      const bMarked = b.metadata?.case_marked_at || b.updated_at
      return parseConversationTimestamp(bMarked) - parseConversationTimestamp(aMarked)
    })
})

const imConversationSessions = computed(() => {
  return filterSidebarConversations(
    mergedRecentSessions.value,
    CONVERSATION_LIST_VIEW.IM
  ).slice(0, RECENT_SESSIONS_LIMIT)
})

const activeSessionList = computed(() => {
  if (conversationListView.value === CONVERSATION_LIST_VIEW.CASES) {
    return caseLibrarySessions.value
  }
  if (conversationListView.value === CONVERSATION_LIST_VIEW.IM) {
    return imConversationSessions.value
  }
  return displayedRecentSessions.value
})

const conversationListTitle = computed(() => ({
  [CONVERSATION_LIST_VIEW.RECENT]: '最近对话',
  [CONVERSATION_LIST_VIEW.CASES]: '案例库',
  [CONVERSATION_LIST_VIEW.IM]: 'IM对话'
})[conversationListView.value])

const conversationListEmptyText = computed(() => ({
  [CONVERSATION_LIST_VIEW.RECENT]: '暂无最近对话',
  [CONVERSATION_LIST_VIEW.CASES]: '暂无案例',
  [CONVERSATION_LIST_VIEW.IM]: '暂无IM对话'
})[conversationListView.value])

const platformEntryLabel = computed(() => '智能体平台')

// 运维管理类智能体模式统一收纳到“快捷入口”，悬停时在右侧展开。
// 收起带 300ms 宽限期：从按钮斜向滑向列表时会短暂离开悬停区域，不立即收起。
const quickEntryRef = ref(null)
const quickEntryOpen = ref(false)
const QUICK_ENTRY_CLOSE_DELAY_MS = 300
let quickEntryCloseTimer = null
const cancelQuickEntryClose = () => {
  if (quickEntryCloseTimer !== null) {
    window.clearTimeout(quickEntryCloseTimer)
    quickEntryCloseTimer = null
  }
}
const openQuickEntry = () => {
  cancelQuickEntryClose()
  quickEntryOpen.value = true
}
const closeQuickEntry = () => {
  cancelQuickEntryClose()
  quickEntryOpen.value = false
}
const scheduleQuickEntryClose = () => {
  cancelQuickEntryClose()
  quickEntryCloseTimer = window.setTimeout(() => {
    quickEntryCloseTimer = null
    quickEntryOpen.value = false
  }, QUICK_ENTRY_CLOSE_DELAY_MS)
}
const toggleQuickEntry = () => { quickEntryOpen.value = !quickEntryOpen.value }
// 问数入口绑定当前项目实际启用的问数模式：江苏使用 jiangsu_query，
// 其他项目回退到共享的 query 模式，避免江苏误入 main 的问数生图智能体。
const queryDashboardMode = computed(() => (
  projectConfig.agentModeIds.includes('jiangsu_query') ? 'jiangsu_query' : 'query'
))

// 排序与“智能体平台”一致：问数（监测分析）在前，其余按平台运维管理场景卡片顺序。
// 名称取模式配置 shortName（与平台卡片、聊天模式切换共用同一来源），统一为 6 字命名。
const QUICK_ENTRY_DEFS = Object.freeze([
  { id: 'query-dashboard', fallbackName: '运维问数生图', icon: 'query-dashboard' },
  { id: 'work-order-review', modeId: 'ops', fallbackName: '智能工单审核', icon: 'work-order-review' },
  { id: 'smart-inspection', modeId: 'smart_inspection', fallbackName: '站点智能巡检', icon: 'smart-inspection' },
  { id: 'operations-analysis', modeId: 'operations_analysis', fallbackName: '运维分析报告', icon: 'operations-analysis' },
  { id: 'device-control', modeId: 'device_control', fallbackName: '智能设备反控', icon: 'device-control' },
  { id: 'station-fault-diagnosis', modeId: 'station_fault_diagnosis', fallbackName: '站点故障诊断', icon: 'station-fault-diagnosis' },
  { id: 'smart-event-external', modeId: 'smart_event_external', fallbackName: '外界环境识别', icon: 'smart-event-external' },
  { id: 'smart-event-instrument', modeId: 'smart_event_instrument', fallbackName: '仪器故障识别', icon: 'smart-event-instrument' }
])
const quickEntries = computed(() => QUICK_ENTRY_DEFS.map((def) => {
  const modeId = def.modeId || queryDashboardMode.value
  const mode = getAgentMode(modeId, projectConfig.agentModeOverrides)
  return { id: def.id, icon: def.icon, name: mode?.shortName || mode?.name || def.fallbackName }
}))
const quickEntryActive = computed(() => quickEntries.value.some(entry => isActive(entry.id)))
const handleQuickEntrySelect = (moduleId) => {
  closeQuickEntry()
  handleModuleSelect(moduleId)
}

const queryDashboardModule = computed(() => {
  if (queryDashboardMode.value === 'query') {
    return { label: '智能问数', title: '智能问数' }
  }
  const mode = getAgentMode(queryDashboardMode.value, projectConfig.agentModeOverrides)
  return { label: mode?.shortName || '运维问数生图', title: mode?.name || '运维问数生图' }
})

const agentModeHeader = mode => {
  if (mode === 'other') {
    return { label: '其他' }
  }
  const meta = getAgentMode(mode, projectConfig.agentModeOverrides)
  return { label: meta?.shortName || meta?.name || mode }
}

const sidebarSessionGroups = computed(() => {
  const list = activeSessionList.value
  if (
    conversationListView.value !== CONVERSATION_LIST_VIEW.RECENT ||
    conversationLayout.value !== CONVERSATION_LIST_LAYOUT.GROUPED
  ) {
    return [{ key: 'all', header: null, sessions: list }]
  }
  return groupSidebarConversationsByMode(list, AGENT_MODE_IDS).map(group => ({
    key: group.mode,
    header: agentModeHeader(group.mode),
    sessions: group.sessions
  }))
})

const allModules = [
  {
    id: 'agent-platform',
    name: '智能体平台',
    abbr: '平台',
    desc: '选择适合任务的智能体',
    badge: '工作台',
    isAction: true
  },
  {
    id: 'query-dashboard',
    name: '智能问数',
    abbr: '问数',
    desc: '进入AI智能问数对话与数据联动大屏',
    badge: '问数',
    isAction: true,
    requiredModule: 'legacy'
  },
  {
    id: 'knowledge-qa',
    name: '知识问答',
    abbr: '知识',
    desc: '基于知识库检索的问答对话',
    badge: '知识',
    isAction: true,
    requiredModule: 'legacy'
  },
  {
    id: 'expert-analysis',
    name: '专家分析',
    abbr: '专家',
    desc: '进入专家会商分析对话',
    badge: '专家',
    isAction: true,
    requiredModule: 'legacy'
  },
  {
    id: 'knowledge-base',
    name: '知识管理',
    abbr: '知识',
    desc: '管理文档与知识检索',
    badge: '管理',
    isAction: true,
    requiredModule: 'legacy'
  },
  {
    id: 'tools-management',
    settingsGroup: true,
    name: '工具管理',
    abbr: '工具',
    desc: '查看和管理分析工具',
    badge: '管理',
    isAction: true,
    requiredModule: 'legacy'
  },
  {
    id: 'skills-management',
    settingsGroup: true,
    name: '技能管理',
    abbr: '技能',
    desc: '查看和管理技能文档',
    badge: '管理',
    isAction: true,
    requiredModule: 'legacy'
  },
  {
    id: 'plugin-management',
    settingsGroup: true,
    name: '插件',
    abbr: '插件',
    desc: '按需启用对话中的专业能力',
    badge: '设置',
    isAction: true,
    requiredModule: 'legacy'
  },
  {
    id: 'quick-prompts-management',
    settingsGroup: true,
    name: '常用问题',
    abbr: '常用',
    desc: '维护首页和输入框常用问题',
    badge: '管理',
    isAction: true,
    adminOnly: true,
    requiredModule: 'legacy'
  },
  {
    id: 'fetchers',
    settingsGroup: true,
    name: '数据管理',
    abbr: '数据',
    desc: '管理数据源和Fetchers',
    badge: '管理',
    isAction: true,
    requiredModule: 'legacy'
  },
  {
    id: 'scheduled-tasks',
    settingsGroup: true,
    name: '定时任务',
    abbr: '任务',
    desc: '创建和管理定时任务',
    badge: '工具',
    isAction: true,
    requiredModule: 'legacy'
  },
  {
    id: 'session-history',
    settingsGroup: true,
    name: '会话历史',
    abbr: '历史',
    desc: '查看和管理历史会话',
    badge: '记录',
    isAction: true
  },
  {
    id: 'shared-conversations',
    name: '共享对话',
    abbr: '共享',
    desc: '浏览大家分享的有价值对话',
    badge: '共享',
    isAction: true,
    requiredModule: 'shared-conversations'
  },
  {
    id: 'file-manager',
    settingsGroup: true,
    name: '文件管理',
    abbr: '文件',
    desc: '管理员浏览和下载临时文件',
    adminOnly: true,
    badge: '工具',
    isAction: true,
    requiredModule: 'legacy'
  },
  {
    id: 'ops-audit-evaluation',
    settingsGroup: true,
    name: '评测标注',
    abbr: '评测',
    desc: '按待标注清单复核工单审核结果',
    adminOnly: true,
    badge: '管理',
    isAction: true,
    requiredModule: 'legacy',
    requiredFeature: 'ops_audit_evaluation'
  },
  {
    id: 'evaluation-trajectory',
    settingsGroup: true,
    name: '调用轨迹评测',
    abbr: '轨迹',
    desc: '全库模型调用报告与单次运行的调用轨迹诊断',
    adminOnly: true,
    badge: '管理',
    isAction: true
  }
]

const modules = filterSidebarModules(allModules, projectConfig.hasModule, projectConfig.hasFeature)

// 共享对话按项目模块声明显隐：project.yaml modules 含 shared-conversations 才展示。
const showSharedConversations = projectConfig.hasModule('shared-conversations')

// 工作台入口只来自注册表（见 workbenchEntries.js）。注册在应用挂载前完成，这里读一次即可。
// 声明 adminOnly 的工作台仅管理员可见，口径与上方设置菜单的 adminOnly 一致（isAdminUser）。
const workbenches = computed(() => listWorkbenches().filter(workbench => !workbench.adminOnly || isAdmin.value))

const SIDEBAR_AGENT_MODE_ENTRIES = {
  // 助手快捷入口即「新建任务」：点击直达助手模式的新对话。
  assistant: { action: 'new-task', title: '新建任务', icon: 'new-task' },
  query: { action: 'query-dashboard', title: '智能问数', icon: 'query-dashboard' },
  knowledge: { action: 'knowledge-qa', title: '知识问答', icon: 'knowledge-qa' },
  expert: { action: 'expert-analysis', title: '专家分析', icon: 'expert-analysis' }
}

const sidebarAgentEntries = projectConfig.sidebarAgentModes
  .map(modeId => ({ id: modeId, ...SIDEBAR_AGENT_MODE_ENTRIES[modeId] }))
  .filter(mode => mode.action)

// 新建任务固定排在平台入口之前，其余模式快捷入口排在平台入口之后。
const newTaskEntry = sidebarAgentEntries.find(mode => mode.id === 'assistant') || null
const sidebarAgentModeEntries = sidebarAgentEntries.filter(mode => mode.id !== 'assistant')

// 系统管理菜单的成员由入口自身的 settingsGroup 声明，不再另维护一份 id 白名单：
// 两个清单不同步时，入口会"配好了却看不见"（2026-12-10「评测标注」上线后从未
// 出现在侧边栏，就是漏了白名单）。新增管理入口时在 allModules 里写 settingsGroup: true。
// 菜单顺序沿用原有视觉顺序，未列出的新入口按 allModules 顺序排在最后。
const SETTINGS_ORDER = [
  'session-history',
  'skills-management',
  'plugin-management',
  'quick-prompts-management',
  'scheduled-tasks',
  'tools-management',
  'file-manager',
  'fetchers'
]
const settingsModules = computed(() => modules
  .filter(module => module.settingsGroup)
  .filter(module => !module.adminOnly || isAdmin.value)
  .sort((left, right) => {
    const rank = id => {
      const index = SETTINGS_ORDER.indexOf(id)
      return index === -1 ? SETTINGS_ORDER.length : index
    }
    return rank(left.id) - rank(right.id)
  })
)

const moduleIcons = {
  'shared-conversations': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="8" cy="8.5" r="3" />
      <circle cx="16.5" cy="10" r="2.4" />
      <path d="M3.5 19c.4-3 2.3-4.7 4.5-4.7s4.1 1.7 4.5 4.7" />
      <path d="M14 14.6c.8-.5 1.6-.8 2.5-.8 1.9 0 3.5 1.3 3.9 3.9" />
    </svg>
  `,
  'agent-platform': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M12 3.5 20 8v8l-8 4.5L4 16V8l8-4.5Z" />
      <path d="m4.5 8 7.5 4.2L19.5 8" />
      <path d="M12 12.2v8" />
      <path d="m8.5 6 7 4" />
    </svg>
  `,
  'query-dashboard': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4 19V5" />
      <path d="M4 19h16" />
      <path d="M8 16v-5" />
      <path d="M12 16V8" />
      <path d="M16 16v-7" />
      <path d="M20 8.5 16 6l-4 2-4-3" />
    </svg>
  `,
  'knowledge-qa': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M5 5.5C5 4.67 5.67 4 6.5 4h11c.83 0 1.5.67 1.5 1.5v13c0 .83-.67 1.5-1.5 1.5h-11A1.5 1.5 0 0 1 5 18.5v-13Z" />
      <path d="M8.5 9.5h7" />
      <path d="M8.5 13h4" />
      <path d="M12 21v-2" />
      <path d="m14.5 16.5 1.8-1.8 1.7 1.7" />
    </svg>
  `,
  'expert-analysis': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M12 3.5a3 3 0 0 1 3 3v.5a3 3 0 0 1 0 6v.5a3 3 0 0 1-6 0v-.5a3 3 0 0 1 0-6V6.5a3 3 0 0 1 3-3Z" />
      <path d="M12 16.5V20" />
      <path d="M8 20h8" />
      <path d="m10 7.5.8.8L12.5 6.6" />
    </svg>
  `,
  'session-history': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4 5h16" />
      <path d="M4 12h12" />
      <path d="M4 19h8" />
      <path d="M17 16a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z" />
      <path d="M17 11.5V13l1 1" />
    </svg>
  `,
  'knowledge-base': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M5 5.5C5 4.67 5.67 4 6.5 4h11c.83 0 1.5.67 1.5 1.5v13c0 .83-.67 1.5-1.5 1.5h-11A1.5 1.5 0 0 1 5 18.5v-13Z" />
      <path d="M8 8h8" />
      <path d="M8 11.5h8" />
      <path d="M8 15h5" />
    </svg>
  `,
  'file-manager': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M3.5 6.5h6l2 2h9v9.5a2 2 0 0 1-2 2h-15v-13.5Z" />
      <path d="M3.5 10h17" />
    </svg>
  `,
  'tools-management': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="m14.5 6.5 3-3 3 3-3 3-3-3Z" />
      <path d="M4 20l8.8-8.8" />
      <path d="M9 4h4v4H9z" />
      <path d="M4 11h4v4H4z" />
    </svg>
  `,
  'ops-audit-evaluation': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4 6.5h9M4 12h6M4 17.5h7" />
      <path d="m14.5 15.5 2.2 2.2 4.3-4.3" />
    </svg>
  `,
  'evaluation-trajectory': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M3.5 17.5 9 11l4 3.5 7.5-8" />
      <path d="M15.5 6.5h5v5" />
      <path d="M3.5 4.5v15h17" />
    </svg>
  `,
  'skills-management': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M12 4 5 7.5l7 3.5 7-3.5L12 4Z" />
      <path d="M5 12l7 3.5L19 12" />
      <path d="M5 16.5 12 20l7-3.5" />
    </svg>
  `,
  'quick-prompts-management': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4 5.5h16v10.5H9.5L5.5 20v-4H4V5.5Z" />
      <path d="M9 10h.01M12 10h.01M15 10h.01" />
    </svg>
  `,
  'plugin-management': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M9.5 4v3M14.5 4v3" />
      <rect x="7" y="7" width="10" height="6" rx="1.5" />
      <path d="M10.5 13v2.5a1.5 1.5 0 0 1-3 0" />
      <path d="M13.5 13v4.5a1.5 1.5 0 0 0 3 0" />
      <rect x="3" y="8" width="3" height="5" rx="1.5" />
      <rect x="18" y="8" width="3" height="5" rx="1.5" />
    </svg>
  `,
  fetchers: `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4 7h16" />
      <path d="M4 12h16" />
      <path d="M4 17h16" />
      <path d="M8 4v16" />
      <path d="M16 4v16" />
    </svg>
  `,
  'scheduled-tasks': `
    <svg viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="8" />
      <path d="M12 8v4l3 2" />
      <path d="M5 4 3 6" />
      <path d="m19 4 2 2" />
    </svg>
  `,
  'smart-inspection': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M5 4.5h14v15H5z" />
      <path d="M8 8h5M8 11.5h8M8 15h5" />
      <path d="m14.5 17.5 1.7 1.7 3.3-3.7" />
    </svg>
  `,
  'operations-analysis': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M5 19.5V7.5l7-4 7 4v12" />
      <path d="M10 19.5v-4h4v4" />
      <path d="M3.5 5.5c3 0 3 4 6 4s3-4 6-4 3 4 5 4" />
    </svg>
  `,
  'device-control': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4.5 8.5h15v10h-15z" />
      <path d="M8 8.5V5h8v3.5" />
      <path d="M8 13.5h.01M12 13.5h.01M16 13.5h.01" />
      <path d="M12 18.5v2M9 20.5h6" />
    </svg>
  `,
  'station-fault-diagnosis': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4.5 5.5h15v13h-15z" />
      <path d="M8 9.5h8M8 13h4" />
      <path d="M17.5 16.5a3 3 0 1 0 0 6 3 3 0 0 0 0-6Zm2.1 5.1 1.9 1.9" />
    </svg>
  `,
  'quick-entry': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4.5 5.5h6v6h-6z" />
      <path d="M13.5 5.5h6v6h-6z" />
      <path d="M4.5 12.5h6v6h-6z" />
      <path d="M13.5 12.5h6v6h-6z" />
    </svg>
  `,
  'smart-event-external': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4 5h16v14H4z" />
      <path d="M6 15c2-5 4-5 6 0s4 5 6 0" />
    </svg>
  `,
  'smart-event-instrument': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4 5h16v14H4z" />
      <path d="M12 7v10M8 11h8M9 17h6" />
    </svg>
  `,
  'work-order-review': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M6 4.5h12v15H6z" />
      <path d="M9 4.5V3h6v1.5" />
      <path d="M9 10h6M9 13.5h6M9 17h3" />
    </svg>
  `,
  'social-platform': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M7 9.5a4 4 0 1 1 8 0v3a4 4 0 0 1-8 0v-3Z" />
      <path d="M15 11h1.5a3.5 3.5 0 0 1 0 7H14" />
      <path d="M7 11H5.5a3.5 3.5 0 0 0 0 7H10" />
    </svg>
  `,
  'new-task': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <rect x="3" y="3" width="18" height="18" rx="3.5" />
      <path d="M12 8v8" />
      <path d="M8 12h8" />
    </svg>
  `,
  'workbench': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <rect x="3" y="4" width="7" height="16" rx="1.5" />
      <path d="M14 6.5h7v5h-7z" />
      <path d="M14 14.5h7v3h-7z" />
    </svg>
  `,
  'platform-guide': `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 11v5" />
      <path d="M12 7.5h.01" />
    </svg>
  `
}

const getModuleIcon = (moduleId) => moduleIcons[moduleId] || moduleIcons['tools-management']

const handleModuleSelect = (moduleId) => {
  const module = modules.find(m => m.id === moduleId)

  // 所有管理功能：触发事件（包括工具管理、知识库管理等）
  emit('action', moduleId)
}

const handleSettingsSelect = (moduleId) => {
  handleModuleSelect(moduleId)
  closeSettingsMenu()
}

const logoutIcon = `
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
    <polyline points="16 17 21 12 16 7" />
    <line x1="21" y1="12" x2="9" y2="12" />
  </svg>
`

const loggingOut = ref(false)

const handleLogout = async () => {
  if (loggingOut.value) return
  if (!window.confirm('确定退出当前登录账号吗？')) return
  loggingOut.value = true
  closeSettingsMenu()
  try {
    await auth.logout()
  } catch (error) {
    console.error('Logout failed:', error)
  } finally {
    loggingOut.value = false
    await router.replace({ path: '/login' })
  }
}

const handleDocumentPointerDown = (event) => {
  if (settingsMenuOpen.value && !settingsFooterRef.value?.contains(event.target)) {
    closeSettingsMenu()
  }
  if (quickEntryOpen.value && !quickEntryRef.value?.contains(event.target)) {
    closeQuickEntry()
  }
}

const handleDocumentKeydown = (event) => {
  if (event.key === 'Escape') {
    closeSettingsMenu()
    closeQuickEntry()
    qrcodeDialogOpen.value = false
  }
}

const isActive = (moduleId) => props.activeModule === moduleId

// 获取最近会话
const refreshRecentSessions = async (options = {}) => {
  const { silent = false } = options
  if (!silent) refreshingSessions.value = true
  try {
    const response = await authFetch(`/api/sessions?limit=${SESSION_FETCH_LIMIT}`)
    if (!response.ok) throw new Error('Failed to fetch sessions')
    const data = await response.json()
    // 按更新时间排序，取最近会话
    const sessions = (data.sessions || []).sort(compareConversationRecency)
    recentSessions.value = sessions.slice(0, SESSION_FETCH_LIMIT)
  } catch (error) {
    console.error('Failed to fetch recent sessions:', error)
  } finally {
    if (!silent) refreshingSessions.value = false
  }
}

// 加载会话
const loadSession = (session) => {
  emit('loadSession', session.session_id)
}

const toggleConversationView = (targetView) => {
  conversationListView.value = toggleConversationListView(
    conversationListView.value,
    targetView
  )
}

const moduleGroups = computed(() => [])

// 截断查询文本
const truncateQuery = (query, maxLength = 30) => {
  if (!query) return ''
  if (query.length <= maxLength) return query
  return query.substring(0, maxLength) + '...'
}

// 格式化时间
const formatTime = (timestamp) => {
  if (!timestamp) return ''
  // updated_at 为无时区的 UTC，统一按 UTC 解析后再按浏览器时区展示，
  // 不能再手工 +8 小时，否则带时区的运行期时间会被二次偏移。
  const time = parseConversationTimestamp(timestamp)
  if (!time) return ''
  const date = new Date(time)
  const now = Date.now()
  const diff = now - time

  if (diff < 60000) return '刚刚'
  if (diff < 3600000) return `${Math.floor(diff / 60000)}分钟前`
  if (diff < 86400000) return `${Math.floor(diff / 3600000)}小时前`
  const days = Math.floor(diff / 86400000)
  if (days < 7) return `${days}天前`

  return date.toLocaleDateString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit'
  })
}

// 组件挂载时加载最近会话
onMounted(() => {
  refreshRecentSessions()
  document.addEventListener('pointerdown', handleDocumentPointerDown)
  document.addEventListener('keydown', handleDocumentKeydown)
  window.addEventListener('session-case-updated', handleSessionCaseUpdated)
  recentSessionsTimer = window.setInterval(() => {
    refreshRecentSessions({ silent: true })
  }, 15000)
})

onUnmounted(() => {
  document.removeEventListener('pointerdown', handleDocumentPointerDown)
  document.removeEventListener('keydown', handleDocumentKeydown)
  window.removeEventListener('session-case-updated', handleSessionCaseUpdated)
  cancelQuickEntryClose()
  if (recentSessionsTimer) {
    window.clearInterval(recentSessionsTimer)
    recentSessionsTimer = null
  }
})
</script>

<style lang="scss" scoped>
.assistant-sidebar {
  width: 272px;
  background: var(--bg-muted);
  display: flex;
  flex-direction: column;
  padding: 0 12px 14px;
  overflow: visible;
  transition: width 0.2s ease, padding 0.2s ease;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Roboto', 'Helvetica Neue', Arial, sans-serif;
  border-right: 1px solid var(--bg-muted);

  &.collapsed {
    width: 60px;
    padding: 0 8px 14px;
  }
}

.sidebar-scroll-area {
  flex: 1;
  min-height: 0;
  overflow-x: hidden;
  overflow-y: auto;
}

.sidebar-header {
  position: sticky;
  top: 0;
  z-index: 20;
  margin-bottom: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  background: var(--bg-muted);
  padding-top: 10px;
  padding-bottom: 10px;

  .header-title-wrapper {
    display: flex;
    align-items: center;
    gap: 9px;
    flex: 1;
    min-width: 0;
  }

  .brand-copy {
    display: block;
    min-width: 0;
  }

  h2 {
    margin: 0;
    font-size: 16px;
    color: var(--text-1);
    font-weight: 600;
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Roboto', 'Helvetica Neue', Arial, sans-serif;
  }

  .brand-link {
    color: inherit;
    text-decoration: none;
    cursor: pointer;
    transition: color 0.16s ease;

    &:hover {
      color: var(--color-primary);
      text-decoration: none;
    }
  }

  .header-image {
    width: 34px;
    height: 34px;
    border-radius: 8px;
    flex-shrink: 0;
    object-fit: cover;
  }

  .header-mark {
    display: block;
  }

  .collapsed & {
    justify-content: center;
    margin-bottom: 12px;
  }
}

.primary-navigation {
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  gap: 4px;
}

.new-session-section {
  background: var(--bg-muted);
  padding-bottom: 0;
  margin-bottom: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;

  .collapsed & {
    padding-bottom: 0;
    margin-bottom: 0;
  }
}

.brand-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border-radius: 8px;
  background: #e8f0fe;
  color: #2f5fd0;
  font-size: 16px;
  font-weight: 600;
  user-select: none;
}

.module-list {
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  gap: 4px;

  .collapsed & {
    align-items: center;
    gap: 4px;
  }
}

.module-group {
  display: flex;
  flex-direction: column;
  gap: 4px;

  .collapsed & {
    align-items: center;
    gap: 4px;
  }
}

.module-card {
  display: flex;
  align-items: center;
  gap: 10px;
  border: none;
  border-radius: 8px;
  background: transparent;
  min-height: 38px;
  padding: 8px 10px;
  color: var(--text-2);
  cursor: pointer;
  text-align: left;
  transition: background 0.16s ease, color 0.16s ease;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Roboto', 'Helvetica Neue', Arial, sans-serif;

  &:hover {
    background: var(--sidebar-hover);
    color: var(--color-primary);
  }

  &.active {
    background: var(--color-primary-bg);
    color: var(--color-primary);
  }

  &.disabled {
    opacity: 0.9;
  }

  .collapsed & {
    justify-content: center;
    width: 44px;
    height: 40px;
    padding: 0;
    gap: 0;
  }
}

.module-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  flex: 0 0 auto;

  :deep(svg) {
    width: 18px;
    height: 18px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.8;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
}

.module-info {
  flex: 1;
  min-width: 0;
}

.module-title {
  margin: 0;
  font-size: 14px;
  color: inherit;
  font-weight: 500;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Roboto', 'Helvetica Neue', Arial, sans-serif;
}

.module-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--text-3);
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Roboto', 'Helvetica Neue', Arial, sans-serif;
}

.quick-entry {
  position: relative;

  // button 元素默认按内容收缩（不像其它条目作为 flex 子项被拉伸），显式撑满与其它入口对齐
  > .module-card {
    width: 100%;
  }

  &.open > .module-card {
    background: var(--sidebar-hover);
    color: var(--color-primary);
  }
}

.quick-entry-caret {
  width: 7px;
  height: 7px;
  flex: 0 0 auto;
  margin-left: auto;
  border-right: 1.6px solid currentColor;
  border-bottom: 1.6px solid currentColor;
  transform: rotate(-45deg);
  opacity: 0.65;
}

.quick-entry-flyout {
  position: absolute;
  top: 0;
  left: calc(100% - 6px);
  z-index: 200;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 184px;
  padding: 6px;
  border: 1px solid #e0e7f0;
  border-radius: 10px;
  background: var(--bg-container);
  box-shadow: 0 12px 30px rgba(31, 42, 68, 0.14);

  // 触发按钮与弹出层之间的接缝桥：斜向滑动经过缝隙时不脱离悬停区域
  &::before {
    content: '';
    position: absolute;
    top: 0;
    left: -12px;
    width: 12px;
    height: 100%;
  }
}

.quick-entry-item {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-height: 36px;
  padding: 7px 9px;
  border: none;
  border-radius: 7px;
  color: var(--text-2);
  background: transparent;
  cursor: pointer;
  font: inherit;
  font-size: 14px;
  text-align: left;

  &:hover,
  &:focus-visible {
    color: var(--color-primary);
    background: var(--sidebar-hover);
    outline: none;
  }

  &.active {
    color: var(--color-primary);
    background: var(--color-primary-bg);
  }
}

.quick-entry-label {
  flex: 1;
  min-width: 0;
  white-space: nowrap;
}

.user-settings-footer {
  position: relative;
  z-index: 30;
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 8px;
  min-height: 48px;
  margin-top: 10px;
  padding: 9px 4px 0;
  border-top: 1px solid #e4eaf2;
  background: var(--bg-muted);

  .collapsed & {
    gap: 0;
    justify-content: space-between;
    padding-right: 0;
    padding-left: 0;
  }
}

.user-identity {
  display: flex;
  flex: 1;
  min-width: 0;
  align-items: center;
}

.user-name {
  min-width: 0;
  overflow: hidden;
  color: var(--text-1);
  font-size: 13px;
  font-weight: 500;
  line-height: 32px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.user-initial {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  color: var(--text-2);
  background: var(--color-primary-bg-hover);
  font-size: 11px;
  font-weight: 600;
}

.qrcode-toggle {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  flex: 0 0 auto;
  padding: 0;
  border: none;
  border-radius: 8px;
  color: #69758c;
  background: transparent;
  cursor: pointer;

  svg {
    width: 18px;
    height: 18px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.55;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:hover {
    color: #1976d2;
    background: #eaf2fb;
  }

  &:focus-visible {
    outline: 2px solid #8abfff;
    outline-offset: 2px;
  }
}

.settings-toggle {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  flex: 0 0 auto;
  padding: 0;
  border: none;
  border-radius: 8px;
  color: var(--text-3);
  background: transparent;
  cursor: pointer;

  svg {
    width: 18px;
    height: 18px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.55;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:hover,
  &[aria-expanded='true'] {
    color: var(--color-primary);
    background: var(--color-primary-bg);
  }

  &:focus-visible {
    outline: 2px solid var(--color-primary-light);
    outline-offset: 2px;
  }
}

.user-settings-menu {
  position: absolute;
  right: 0;
  bottom: calc(100% + 8px);
  left: 0;
  z-index: 100;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 196px;
  padding: 6px;
  border: 1px solid #e0e7f0;
  border-radius: 10px;
  background: var(--bg-container);
  box-shadow: 0 12px 30px rgba(31, 42, 68, 0.14);

  .collapsed & {
    right: auto;
    bottom: 0;
    left: 52px;
    width: 196px;
  }
}

.settings-menu-item {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-height: 36px;
  padding: 7px 9px;
  border: none;
  border-radius: 7px;
  color: var(--text-2);
  background: transparent;
  cursor: pointer;
  font: inherit;
  font-size: 13px;
  text-align: left;

  &:hover,
  &:focus-visible {
    color: var(--color-primary);
    background: var(--sidebar-hover);
    outline: none;
  }

  &.active {
    color: var(--color-primary);
    background: var(--color-primary-bg);
  }
}

.settings-menu-divider {
  height: 1px;
  margin: 4px 6px;
  background: #e0e7f0;
}

.settings-menu-item.danger {
  color: #c62828;

  .module-icon {
    color: #c62828;
  }

  &:hover,
  &:focus-visible {
    color: #b71c1c;
    background: #fdecea;
  }

  &:disabled {
    opacity: 0.6;
    cursor: default;
  }
}

/* 最近对话列表样式 */
.recent-sessions-section {
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid var(--border-2);
}

.recent-sessions-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}

.recent-sessions-title {
  font-size: 14px;
  font-weight: 500;
  color: var(--text-1);
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Roboto', 'Helvetica Neue', Arial, sans-serif;
}

.conversation-view-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.conversation-view-icon {
  width: 26px;
  height: 26px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 6px;
  color: var(--text-2);
  cursor: pointer;
  padding: 0;
  transition: all 0.2s;

  svg {
    width: 16px;
    height: 16px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.8;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:hover {
    background: #eef4ff;
    color: var(--color-primary-active);
  }

  &.active {
    border-color: #b7d4ff;
    background: #e9f3ff;
    color: var(--color-primary-active);
  }
}

.recent-sessions-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.session-mode-group {
  display: flex;
  flex-direction: column;
  gap: 8px;

  &.has-header {
    gap: 2px;
  }
}

.session-mode-header {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 2px;
  padding: 4px 6px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: #526173;
  cursor: pointer;
  font: inherit;
  font-size: 12px;
  text-align: left;
  transition: background 0.2s;

  &:hover {
    background: rgba(0, 0, 0, 0.04);
  }
}

.session-mode-icon {
  width: 15px;
  height: 15px;
  flex-shrink: 0;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.session-mode-name {
  font-weight: 500;
}

.session-mode-count {
  margin-left: auto;
  font-size: 11px;
  color: #98a2b3;
}

.session-mode-chevron {
  width: 14px;
  height: 14px;
  flex-shrink: 0;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
  stroke-linecap: round;
  stroke-linejoin: round;
  transition: transform 0.2s;

  &.collapsed {
    transform: rotate(-90deg);
  }
}

.recent-session-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  background: transparent;
  border: none;
  border-radius: 6px;
  cursor: pointer;
  transition: all 0.2s;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Roboto', 'Helvetica Neue', Arial, sans-serif;

  &:hover {
    background: rgba(0, 0, 0, 0.04);
  }

  &.running {
    background: #eef7f1;
  }
}

.recent-session-empty {
  padding: 10px;
  color: #8a94a6;
  font-size: 12px;
  text-align: center;
}

.session-state {
  font-size: 14px;
  flex-shrink: 0;
}

.session-unread {
  flex: 0 0 auto;
  min-width: 18px;
  padding: 1px 5px;
  border-radius: 8px;
  background: #b42318;
  color: #fff;
  font-size: 11px;
  text-align: center;
}
.session-query {
  flex: 1;
  font-size: 12px;
  color: var(--text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Roboto', 'Helvetica Neue', Arial, sans-serif;
}

.session-owner {
  flex-shrink: 0;
  max-width: 5.5em;
  overflow: hidden;
  padding: 1px 6px;
  border-radius: 8px;
  background: rgba(13, 125, 131, 0.1);
  color: var(--color-primary-active, #0d7d83);
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Roboto', 'Helvetica Neue', Arial, sans-serif;
}

.session-time {
  font-size: 11px;
  color: var(--text-3);
  flex-shrink: 0;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Roboto', 'Helvetica Neue', Arial, sans-serif;
}

.session-owner {
  flex-shrink: 0;
  max-width: 5.5em;
  overflow: hidden;
  padding: 1px 6px;
  border-radius: 8px;
  background: rgba(13, 125, 131, 0.1);
  color: var(--color-primary-active, #0d7d83);
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Roboto', 'Helvetica Neue', Arial, sans-serif;
}

.status-badge {
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid transparent;
  flex-shrink: 0;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Roboto', 'Helvetica Neue', Arial, sans-serif;

  &.status-ready {
    border-color: #b3d5ff;
    color: var(--color-primary);
    background: #e9f3ff;
  }

  &.status-pending {
    border-color: #ffd6a5;
    color: #d9822b;
    background: #fff6ea;
  }
}

@media (max-width: 760px) {
  .assistant-sidebar,
  .assistant-sidebar.collapsed {
    width: 60px;
    padding: 0 8px 14px;
  }

  .sidebar-header {
    justify-content: center;
  }

  .sidebar-header .header-title-wrapper,
  .module-info,
  .recent-sessions-section,
  .user-identity {
    display: none;
  }

  .primary-navigation,
  .new-session-section,
  .module-list,
  .module-group {
    align-items: center;
  }

  .module-card {
    width: 44px;
    height: 40px;
    justify-content: center;
    gap: 0;
    padding: 0;
  }

  .sidebar-scroll-area {
    display: none;
  }

  .user-settings-footer {
    justify-content: center;
    padding-right: 0;
    padding-left: 0;
  }

  .user-settings-menu {
    right: auto;
    bottom: 0;
    left: 52px;
    width: 196px;
  }
}
</style>

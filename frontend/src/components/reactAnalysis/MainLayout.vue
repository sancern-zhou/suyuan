<template>
  <div class="main-layout">
    <!-- 左侧边栏 -->
    <AssistantSidebar
      :activeModule="activeModule"
      :collapsed="leftSidebarCollapsed"
      :task-workspace-entries="taskWorkspaceEntries"
      @update:activeModule="handleActiveModuleChange"
      @select="handleAssistantSelect"
      @action="handleSidebarAction"
      @loadSession="handleLoadSession"
    />

    <!-- 主分析面板 -->
    <div class="analysis-panel" ref="layoutRef">
      <!-- 全页工作区（无对话区顶栏）的侧栏开关：布局层常驻入口，参考 ZCode 的 shell 级 burger 按钮 -->
      <button
        v-if="isFullPageWorkspace"
        type="button"
        class="floating-sidebar-toggle"
        @click="handleToggleLeftSidebar"
        :title="leftSidebarCollapsed ? '展开侧边栏' : '收起侧边栏'"
        :aria-label="leftSidebarCollapsed ? '展开侧边栏' : '收起侧边栏'"
      >
        <svg class="sidebar-toggle-icon" viewBox="0 0 24 24" aria-hidden="true">
          <rect width="18" height="18" x="3" y="3" rx="2" />
          <path d="M9 3v18" />
          <path v-if="leftSidebarCollapsed" d="m14 9 3 3-3 3" />
          <path v-else d="m16 15-3-3 3-3" />
        </svg>
      </button>
      <AgentPlatform
        v-if="workspace === 'platform'"
        :running-modes="runningAgentModes"
        :selecting-mode="selectingAgentMode"
        :error="agentPlatformError"
        :scheduled-tasks="taskWorkspaceEntries"
        @select="$emit('select-agent', $event)"
        @select-task="handleTaskWorkspaceSelect"
        @restore-session="$emit('load-session', $event)"
      />
      <component
        :is="TaskSchedulerCenter"
        v-else-if="workspace === 'task-center' && TaskSchedulerCenter"
        :running-modes="runningAgentModes"
        :conversation-state="reviewConversationState"
        @select-task="handleTaskWorkspaceSelect"
        @select-review="$emit('select-review', $event)"
        @open-event-detail="$emit('open-event-detail', $event)"
      />
      <WorkbenchFrame
        v-else-if="workspace === 'workbench' && workbenchDefinition"
        :key="`${workbenchDefinition.id}:${workbenchSubjectId}`"
        :definition="workbenchDefinition"
        :initial-subject-id="workbenchSubjectId"
        @switch="$emit('switch-workbench', $event)"
      />
      <template v-else>
        <div class="conversation-workspace">
          <ChatArea
        ref="chatAreaRef"
        :agent-mode="agentMode"
        :messages="messages"
        :todos="todos"
        :pending-steering-inputs="pendingSteeringInputs"
        :pending-queue="pendingQueue"
        :queue-paused="queuePaused"
        :queue-pause-reason="queuePauseReason"
        :pending-interaction="pendingInteraction"
        :background-delegation="backgroundDelegation"
        :interaction-resolving="interactionResolving"
        :is-analyzing="isAnalyzing"
        :input-disabled="inputDisabled || conversationReadOnly"
        :read-only="conversationReadOnly"
        :read-only-notice="conversationReadOnlyNotice"
        :current-message="currentMessage"
        :session-id="sessionId"
        :drag-over="chatAreaDragOver"
        :selected-message-id="selectedMessageId"
        :show-reflexion="showReflexion"
        :reflexion-count="reflexionCount"
        :assistant-mode="activeModule"
        :use-reranker="useReranker"
        :has-more-messages="hasMoreMessages"
        :total-message-count="totalMessageCount"
        :loading-more="loadingMore"
        :show-management-panel="!!managementPanel"
        :right-panel-expanded="rightPanelExpanded"
        :has-viz-content="hasVizContent"
        :left-sidebar-collapsed="leftSidebarCollapsed"
        @send="handleSend"
        @pause="handlePause"
        @queue-move="$emit('queue-move', $event)"
        @queue-remove="$emit('queue-remove', $event)"
        @queue-send-now="$emit('queue-send-now', $event)"
        @queue-edit="$emit('queue-edit', $event)"
        @queue-resume="$emit('queue-resume')"
        @update:useReranker="handleRerankerChange"
        @toggle-left-sidebar="handleToggleLeftSidebar"
        @new-conversation="handleNewConversation"
        @drag-over="handleChatAreaDragOver"
        @drag-leave="handleChatAreaDragLeave"
        @drop="handleChatAreaDrop"
        @select-message="handleSelectMessage"
        @load-more="handleLoadMore"
        @preview-message-attachment="handleMessageAttachmentPreview"
        @toggle-viz-panel="handleToggleVizPanel"
        @open-trajectory="handleTabChange('trajectory')"
        @open-memory="memoryDialogOpen = true"
        @new-web-conversation="$emit('new-web-conversation')"
        @resolve-interaction="$emit('resolve-interaction', $event)"
        @close-interaction="$emit('close-interaction')"
      >
        <template #management-panels>
          <!-- 管理面板插槽 -->
          <KnowledgeBasePanel
            v-if="managementPanel === 'knowledge-base'"
            @show-create-dialog="$emit('show-kb-create-dialog')"
            @show-edit-dialog="$emit('show-kb-edit-dialog')"
            @close="$emit('close-management-panel')"
            @view-chunks="$emit('view-kb-chunks', $event)"
            @retry-doc="$emit('retry-kb-doc', $event)"
            @delete-doc="$emit('delete-kb-doc', $event)"
          />

          <FetchersPanel
            v-else-if="managementPanel === 'fetchers'"
            :fetcher-system-status="fetcherSystemStatus"
            :fetcher-loading="fetcherLoading"
            :fetcher-error="fetcherError"
            :fetcher-operating="fetcherOperating"
            :era5-historical-date="era5HistoricalDate"
            :era5-fetch-result="era5FetchResult"
            @close="$emit('close-management-panel')"
            @fetch-era5="$emit('fetch-era5', $event)"
            @refresh-status="$emit('refresh-fetcher-status')"
            @trigger-fetcher="$emit('trigger-fetcher', $event)"
            @pause-fetcher="$emit('pause-fetcher', $event)"
            @resume-fetcher="$emit('resume-fetcher', $event)"
            @update:era5-historical-date="handleEra5DateChange"
          />

          <ScheduledTasksPanel
            v-else-if="managementPanel === 'scheduled-tasks'"
            :tasks="scheduledTasks"
            :stats="scheduledTasksStats"
            :scheduled-tasks-refreshing="scheduledTasksRefreshing"
            @close="$emit('close-management-panel')"
            @refresh-tasks="$emit('refresh-scheduled-tasks')"
            @toggle-task="$emit('toggle-scheduled-task', $event)"
            @execute-task="$emit('execute-scheduled-task', $event)"
            @edit-task="$emit('edit-scheduled-task', $event)"
            @delete-task="$emit('delete-scheduled-task', $event)"
            @restore-execution-session="$emit('restore-execution-session', $event)"
          />

          <TaskExecutionWorkspace
            v-else-if="managementPanel === 'task-workspace'"
            :task="taskWorkspaceTask"
            @close="$emit('close-management-panel')"
            @restore-execution-session="$emit('restore-execution-session', $event)"
          />

          <SmartEventCenterPanel
            v-else-if="managementPanel === 'smart-events'"
            :workspace-command="smartEventCommand"
            :conversation-state="reviewConversationState"
            @close="$emit('close-smart-event-management-panel')"
            @open-task="$emit('open-smart-event-task', $event)"
            @open-judgment-conversation="$emit('open-judgment-conversation', $event)"
          />

          <SessionHistoryPanel
            v-else-if="managementPanel === 'session-history'"
            :sessions="sessionHistoryData"
            :session-history-stats="sessionHistoryStats"
            :session-history-loading="sessionHistoryLoading"
            :is-admin="isAdmin"
            @close="$emit('close-management-panel')"
            @refresh-sessions="$emit('refresh-session-history')"
            @cleanup-sessions="$emit('cleanup-sessions')"
            @restore-session="$emit('restore-session', $event)"
            @toggle-session-case="$emit('toggle-session-case', $event)"
            @delete-sessions="$emit('delete-sessions', $event)"
          />

          <SharedConversationsPanel
            v-else-if="managementPanel === 'shared-conversations'"
            :report-collapsed="sharedReportCollapsed"
            @close="$emit('close-management-panel')"
            @report-open="handleSharedReportOpen"
            @report-toggle="handleSharedReportToggle"
            @report-close="sharedReportView = null"
          />

          <PlatformGuidePanel
            v-else-if="managementPanel === 'platform-guide'"
            @close="$emit('close-management-panel')"
          />

          <ToolsManagementPanel
            v-else-if="managementPanel === 'tools-management'"
            @close="$emit('close-management-panel')"
          />

          <SkillsManagementPanel
            v-else-if="managementPanel === 'skills-management'"
            @close="$emit('close-management-panel')"
          />

          <PluginManagementPanel
            v-else-if="managementPanel === 'plugin-management'"
            @close="$emit('close-management-panel')"
          />

          <QuickPromptsPanel
            v-else-if="managementPanel === 'quick-prompts-management'"
            @close="$emit('close-management-panel')"
          />

          <FileManagerPanel
            v-else-if="managementPanel === 'file-manager'"
            @close="$emit('close-management-panel')"
          />

          <EvaluationCenter
            v-else-if="managementPanel === 'evaluation-trajectory'"
            @close="$emit('close-management-panel')"
          />

          <EvaluationCenter
            v-else-if="embeddedProjectPanel"
            :key="embeddedProjectPanel.id"
            :initial-tab="embeddedProjectPanel.id"
            @close="$emit('close-management-panel')"
          />

          <component
            v-else-if="activeProjectPanel"
            :is="activeProjectPanel.component"
            @close="$emit('close-management-panel')"
          />
        </template>
          </ChatArea>
        </div>

        <!-- 模式记忆查看/编辑对话框 -->
        <ModeMemoryDialog
          :visible="memoryDialogOpen && agentMode !== 'assistant'"
          :agent-mode="agentMode"
          @close="memoryDialogOpen = false"
        />
        <!-- 宽度调整器 -->
        <WidthResizer
          v-if="rightPanelShown"
        :visible="rightPanelShown"
        :is-dragging="isDragging"
        @start-drag="handleStartDrag"
        @stop-drag="handleStopDrag"
        @reset="handleResetWidth"
        />

        <!-- 右侧面板 -->
        <RightPanelContainer
          v-if="rightPanelShown"
        :visible="rightPanelShown"
        :workflow-available="hasWorkflowContent"
        :trajectory-available="hasTrajectoryContent"
        :knowledge-panel-visible="knowledgePanelVisible"
        :active-tab="activeRightTab"
        :panel-style="vizPanelStyle"
        :assistant-mode="agentMode"
        :board="board"
        :messages="messages"
        :selected-message-id="selectedMessageId"
        :session-id="sessionId"
        :expert-results="expertResults"
        :human-feedback="humanFeedback"
        :human-feedback-submitting="humanFeedbackSubmitting"
        :human-feedback-error="humanFeedbackError"
        :knowledge-sources="knowledgeSources"
        :smart-event-command="smartEventCommand"
        :review-conversation-state="reviewConversationState"
        :work-order-review-command="workOrderReviewCommand"
        :device-control-command="deviceControlCommand"
        @tab-change="handleTabChange"
        @board-xml-change="handleBoardXmlChange"
        @board-selection-change="handleBoardSelectionChange"
        @board-snapshot-confirm="handleBoardSnapshotConfirm"
        @submit-human-feedback="$emit('submit-human-feedback', $event)"
        @open-smart-event-task="$emit('open-smart-event-task', $event)"
        @open-judgment-conversation="$emit('open-judgment-conversation', $event)"
        @close-smart-event-panel="$emit('close-smart-event-panel')"
        @close-work-order-review-panel="$emit('close-work-order-review-panel')"
        @close-device-control-panel="$emit('close-device-control-panel')"
        />
      </template>

      <!-- 共享对话报告停靠面板（与聊天右侧面板同款交互：拖宽/展开收起/新窗口） -->
      <WidthResizer
        v-if="sharedReportView && !sharedReportCollapsed"
        :is-dragging="sharedReportDragging"
        @start-drag="handleSharedReportDragStart"
        @reset="sharedReportWidth = 46"
      />
      <div
        v-if="sharedReportView"
        class="shared-report-wrapper"
        :class="{ collapsed: sharedReportCollapsed }"
        :style="{ width: sharedReportCollapsed ? '0%' : sharedReportWidth + '%' }"
      >
        <div class="shared-report-tabs">
          <span class="shared-report-title">分析报告</span>
          <a class="shared-report-open" :href="sharedReportUrl" target="_blank" rel="noopener">新窗口打开</a>
        </div>
        <iframe
          class="shared-report-frame"
          :src="sharedReportUrl"
          sandbox="allow-scripts allow-forms"
          title="分享的报告"
        />
      </div>
    </div>
  </div>
</template>

<script setup>
import { projectPanels } from '@/config/projectPanels.js'
import { defineAsyncComponent, ref, computed, watch, onBeforeUnmount, provide } from 'vue'
import { listSessionWorkflows } from '@/services/workflowApi.js'
import AssistantSidebar from '@/components/AssistantSidebar.vue'
import AgentPlatform from '@/components/agentPlatform/AgentPlatform.vue'
import WorkbenchFrame from '@/components/workbench/WorkbenchFrame.vue'
import { getWorkbench } from '@/components/workbench/workbenchRegistry.js'
import { FAULT_WORK_ORDER_WORKBENCH_ID, OPEN_FAULT_WORK_ORDER_WORKBENCH } from '@/services/jiangsuWorkOrderReviewWorkspace.js'
import { projectConfig } from '@/config/projectConfig.js'
import ChatArea from './ChatArea.vue'
import RightPanelContainer from './RightPanelContainer.vue'
import WidthResizer from './WidthResizer.vue'
import ModeMemoryDialog from './dialogs/ModeMemoryDialog.vue'
import KnowledgeBasePanel from '@/components/management/KnowledgeBasePanel.vue'
import FetchersPanel from '@/components/management/FetchersPanel.vue'
import ScheduledTasksPanel from '@/components/management/ScheduledTasksPanel.vue'
import TaskExecutionWorkspace from '@/components/management/TaskExecutionWorkspace.vue'
import SmartEventCenterPanel from '@/components/management/JiangsuSmartEventCenterPanel.vue'
import SessionHistoryPanel from '@/components/management/SessionHistoryPanel.vue'
import SharedConversationsPanel from '@/components/management/SharedConversationsPanel.vue'
import PlatformGuidePanel from '@/components/management/PlatformGuidePanel.vue'
import ToolsManagementPanel from '@/components/management/ToolsManagementPanel.vue'
import EvaluationCenter from '@/components/management/EvaluationCenter.vue'
import SkillsManagementPanel from '@/components/management/SkillsManagementPanel.vue'
import PluginManagementPanel from '@/components/management/PluginManagementPanel.vue'
import QuickPromptsPanel from '@/components/management/QuickPromptsPanel.vue'
import FileManagerPanel from '@/components/FileManagerPanel.vue'
import { useAuthStore } from '@/auth/authStore.js'
import { isAdminUser } from '@/components/management/sessionHistoryAccess.js'
import { browserResourceUrl } from '@/services/resourceUrls.js'

const TaskSchedulerCenter = projectConfig.project === 'jiangsu-ops'
  ? defineAsyncComponent(() => import('@/components/coordinator/TaskSchedulerCenter.vue'))
  : null

const auth = useAuthStore()
const isAdmin = computed(() => isAdminUser(auth.user))
const activeProjectPanel = computed(() => projectPanels.find(panel =>
  panel.id === props.managementPanel && (!panel.adminOnly || isAdmin.value)
))
const embeddedProjectPanel = computed(() =>
  activeProjectPanel.value?.evaluationCenter ? activeProjectPanel.value : null
)

if (projectConfig.project === 'jiangsu-ops') {
  const available = computed(() => isAdmin.value && Boolean(getWorkbench(FAULT_WORK_ORDER_WORKBENCH_ID)))
  provide(OPEN_FAULT_WORK_ORDER_WORKBENCH, {
    available,
    open(subjectId) {
      if (available.value) emit('sidebar-action', { type: 'workbench', workbenchId: FAULT_WORK_ORDER_WORKBENCH_ID, subjectId })
    }
  })
}

// 共享对话报告停靠面板：与聊天右侧面板同款交互（拖拽调宽/展开收起/新窗口）
const sharedReportView = ref(null)
const sharedReportWidth = ref(46)
const sharedReportDragging = ref(false)
const sharedReportCollapsed = ref(false)
const sharedReportUrl = computed(() => browserResourceUrl(sharedReportView.value?.url || ''))

const handleSharedReportOpen = (payload) => {
  sharedReportView.value = payload
  sharedReportCollapsed.value = false
}

const handleSharedReportToggle = () => {
  sharedReportCollapsed.value = !sharedReportCollapsed.value
}

const handleSharedReportDragStart = () => {
  const rect = layoutRef.value?.getBoundingClientRect()
  if (!rect) return
  sharedReportDragging.value = true
  const onMove = (event) => {
    const percent = ((rect.right - event.clientX) / rect.width) * 100
    sharedReportWidth.value = Math.min(70, Math.max(25, percent))
  }
  const onUp = () => {
    sharedReportDragging.value = false
    window.removeEventListener('mousemove', onMove)
    window.removeEventListener('mouseup', onUp)
  }
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
}

const props = defineProps({
  taskWorkspaceEntries: { type: Array, default: () => [] },
  taskWorkspaceTask: { type: Object, default: null },
  smartEventCommand: { type: Object, default: null },
  workOrderReviewCommand: { type: Object, default: null },
  deviceControlCommand: { type: Object, default: null },
  reviewConversationState: { type: Object, default: () => ({ reviewId: '', busy: false, error: '' }) },
  workspace: {
    type: String,
    default: 'platform'
  },
  // workspace 为 workbench 时要打开的工作台 id
  workbenchId: {
    type: String,
    default: ''
  },
  workbenchSubjectId: { type: String, default: '' },
  runningAgentModes: {
    type: Array,
    default: () => []
  },
  selectingAgentMode: {
    type: String,
    default: ''
  },
  agentPlatformError: {
    type: String,
    default: ''
  },
  // Store状态
  messages: {
    type: Array,
    default: () => []
  },
  todos: {
    type: Array,
    default: () => []
  },
  pendingSteeringInputs: {
    type: Array,
    default: () => []
  },
  pendingQueue: {
    type: Array,
    default: () => []
  },
  queuePaused: {
    type: Boolean,
    default: false
  },
  queuePauseReason: {
    type: String,
    default: ''
  },
  pendingInteraction: {
    type: Object,
    default: null
  },
  backgroundDelegation: {
    type: Object,
    default: null
  },
  interactionResolving: {
    type: Boolean,
    default: false
  },
  isAnalyzing: {
    type: Boolean,
    default: false
  },
  inputDisabled: {
    type: Boolean,
    default: false
  },
  currentMessage: {
    type: String,
    default: ''
  },
  showReflexion: {
    type: Boolean,
    default: false
  },
  reflexionCount: {
    type: Number,
    default: 0
  },
  useReranker: {
    type: Boolean,
    default: false
  },
  hasMoreMessages: {
    type: Boolean,
    default: false
  },
  totalMessageCount: {
    type: Number,
    default: 0
  },
  loadingMore: {
    type: Boolean,
    default: false
  },
  sessionId: {
    type: String,
    default: ''
  },
  expertResults: {
    type: Object,
    default: null
  },
  humanFeedback: {
    type: Object,
    default: null
  },
  humanFeedbackSubmitting: {
    type: Boolean,
    default: false
  },
  humanFeedbackError: {
    type: String,
    default: ''
  },
  board: {
    type: Object,
    default: null
  },
  // 面板状态
  activeModule: {
    type: String,
    default: 'general-agent'
  },
  agentMode: {
    type: String,
    default: 'expert'
  },
  leftSidebarCollapsed: {
    type: Boolean,
    default: false
  },
  managementPanel: {
    type: String,
    default: null
  },
  rightPanelVisible: {
    type: Boolean,
    default: false
  },
  hasResourceContent: {
    type: Boolean,
    default: false
  },
  knowledgePanelVisible: {
    type: Boolean,
    default: false
  },
  activeRightTab: {
    type: String,
    default: 'visualization'
  },
  vizPanelStyle: {
    type: Object,
    default: () => ({})
  },
  isDragging: {
    type: Boolean,
    default: false
  },
  chatAreaDragOver: {
    type: Boolean,
    default: false
  },
  selectedMessageId: {
    type: String,
    default: null
  },

  // 抓取器状态
  fetcherSystemStatus: {
    type: Object,
    default: null
  },
  fetcherLoading: {
    type: Boolean,
    default: false
  },
  fetcherError: {
    type: String,
    default: null
  },
  fetcherOperating: {
    type: Boolean,
    default: false
  },
  era5FetchResult: {
    type: Object,
    default: null
  },
  era5HistoricalDate: {
    type: String,
    default: ''
  },

  // 定时任务状态
  scheduledTasks: {
    type: Array,
    default: () => []
  },
  scheduledTasksStats: {
    type: Object,
    default: null
  },
  scheduledTasksRefreshing: {
    type: Boolean,
    default: false
  },

  // 会话历史状态
  sessionHistoryData: {
    type: Array,
    default: () => []
  },
  sessionHistoryStats: {
    type: Object,
    default: null
  },
  sessionHistoryLoading: {
    type: Boolean,
    default: false
  },
  conversationReadOnly: {
    type: Boolean,
    default: false
  },
  conversationReadOnlyNotice: {
    type: String,
    default: ''
  }
})

// 工作台只认注册表：没有注册场景包的项目取不到定义，这一档工作区不会被进入。
const workbenchDefinition = computed(() => (
  props.workspace === 'workbench' && props.workbenchId ? getWorkbench(props.workbenchId) : null
))

// 是否处于无对话区顶栏的全页工作区（平台门户/工作台）。
// 这些工作区没有 ChatArea 的侧栏开关，改由布局层的常驻按钮提供收起/展开入口。
// （调度中心 TaskSchedulerCenter 属项目分支按需动态引入的组件，main 不内置该工作区。）
const isFullPageWorkspace = computed(() => (
  props.workspace === 'platform'
  || (props.workspace === 'workbench' && Boolean(workbenchDefinition.value))
))

const emit = defineEmits([
  'update:activeModule',
  'update:leftSidebarCollapsed',
  'update:layout-ref',
  'switch-workbench',
  'send',
  'pause',
  'queue-move',
  'queue-remove',
  'queue-send-now',
  'queue-edit',
  'queue-resume',
  'update:useReranker',
  'select-message',
  'load-more',
  'assistant-select',
  'sidebar-action',
  'select-review',
  'open-event-detail',
  'load-session',
  'start-drag',
  'stop-drag',
  'reset-width',
  'tab-change',
  'board-xml-change',
  'board-selection-change',
  'board-snapshot-confirm',
  'submit-human-feedback',
  'chat-area-drag-over',
  'chat-area-drag-leave',
  'chat-area-drop',
  'toggle-viz-panel',
  'update:era5HistoricalDate',
  'close-management-panel',
  'show-kb-create-dialog',
  'show-kb-edit-dialog',
  'view-kb-chunks',
  'retry-kb-doc',
  'delete-kb-doc',
  'fetch-era5',
  'refresh-fetcher-status',
  'trigger-fetcher',
  'pause-fetcher',
  'resume-fetcher',
  'refresh-scheduled-tasks',
  'toggle-scheduled-task',
  'execute-scheduled-task',
  'edit-scheduled-task',
  'delete-scheduled-task',
  'restore-execution-session',
  'open-smart-event-task',
  'open-judgment-conversation',
  'close-smart-event-panel',
  'close-smart-event-management-panel',
  'close-work-order-review-panel',
  'close-device-control-panel',
  'refresh-session-history',
  'cleanup-sessions',
  'restore-session',
  'toggle-session-case',
  'delete-sessions',
  'new-web-conversation',
  'select-agent',
  'preview-message-attachment',
  'resolve-interaction',
  'close-interaction'
])

const layoutRef = ref(null)
const chatAreaRef = ref(null)

// 模式记忆对话框（查看/编辑当前 agentMode 的长期记忆）
const memoryDialogOpen = ref(false)
watch(() => props.managementPanel, (panel) => {
  if (panel !== 'shared-conversations') sharedReportView.value = null
})
watch(() => props.agentMode, () => { memoryDialogOpen.value = false })

// 右侧面板展开状态（用于ChatArea的展开/隐藏按钮）
const rightPanelExpanded = computed(() => rightPanelShown.value)
const hasWorkflowContent = ref(false)
const hasTrajectoryContent = computed(() => Boolean(props.sessionId) && props.messages.some(message =>
  ['thought', 'tool_use', 'tool_result', 'final', 'assistant'].includes(message.type)
  || message.role === 'assistant'
))
let workflowCheckTimer, workflowGeneration = 0
watch(() => [props.sessionId, props.messages.length, props.isAnalyzing], ([sessionId], previous) => {
  const generation = ++workflowGeneration
  clearTimeout(workflowCheckTimer)
  if (sessionId !== previous?.[0]) hasWorkflowContent.value = false
  if (!sessionId) return
  workflowCheckTimer = setTimeout(async () => {
    try {
      const result = await listSessionWorkflows(sessionId)
      if (generation === workflowGeneration) hasWorkflowContent.value = Boolean(result?.workflows?.length)
    } catch { /* A failed availability check must not open an empty panel. */ }
  }, 250)
}, { immediate: true })
onBeforeUnmount(() => { workflowGeneration++; clearTimeout(workflowCheckTimer) })

// 计算是否有可视化内容（用于显示/隐藏ChatArea中的按钮）
const hasVizContent = computed(() => {
  return props.hasResourceContent || hasWorkflowContent.value || hasTrajectoryContent.value || knowledgeSources.value.length > 0 || Boolean(props.humanFeedback?.items?.length)
})
const rightPanelShown = computed(() => props.rightPanelVisible && hasVizContent.value)

// 计算知识溯源数据
const knowledgeSources = computed(() => {
  let sources = []

  // 1. 优先从选中消息的data.sources获取
  if (props.selectedMessageId && props.messages && props.messages.length > 0) {
    const selectedMsg = props.messages.find(msg => msg.id === props.selectedMessageId)
    if (selectedMsg) {
      if (selectedMsg?.data?.sources && Array.isArray(selectedMsg.data.sources)) {
        sources = selectedMsg.data.sources
      }
      // 兼容旧格式：直接在msg上的sources字段
      else if (selectedMsg?.sources && Array.isArray(selectedMsg.sources)) {
        sources = selectedMsg.sources
      }
    }
  }

  // 2. 如果没有选中的消息，从最后一条消息的data.sources获取
  if (sources.length === 0 && props.messages && props.messages.length > 0) {
    const lastMsg = props.messages[props.messages.length - 1]
    if (lastMsg?.data?.sources && Array.isArray(lastMsg.data.sources)) {
      sources = lastMsg.data.sources
    }
    // 兼容旧格式：直接在msg上的sources字段
    else if (lastMsg?.sources && Array.isArray(lastMsg.sources)) {
      sources = lastMsg.sources
    }
  }

  return sources
})

// 监听 layoutRef 变化并通知父组件
watch(layoutRef, (newEl) => {
  emit('update:layout-ref', newEl)
})

// 事件处理
const handleToggleLeftSidebar = () => {
  emit('update:leftSidebarCollapsed', !props.leftSidebarCollapsed)
}

// 对话区「更多功能」菜单：新建对话复用侧边栏的 restart-session 动作
const handleNewConversation = () => {
  emit('sidebar-action', 'restart-session')
}

const handleActiveModuleChange = (value) => {
  emit('update:activeModule', value)
}

const handleAssistantSelect = (moduleId) => {
  emit('assistant-select', moduleId)
}

const handleSidebarAction = (actionId) => {
  emit('sidebar-action', actionId)
}

const handleTaskWorkspaceSelect = (task) => {
  emit('sidebar-action', { type: 'task-workspace', taskId: task.task_id })
}

const handleLoadSession = (sessionId) => {
  emit('load-session', sessionId)
}

const handleSend = (payload) => {
  emit('send', payload)
}

const handlePause = () => {
  emit('pause')
}

const handleRerankerChange = (value) => {
  emit('update:useReranker', value)
}

const handleSelectMessage = (messageId) => {
  emit('select-message', messageId)
}

const handleLoadMore = () => {
  emit('load-more')
}

const handleMessageAttachmentPreview = (payload) => {
  emit('preview-message-attachment', payload)
}

const handleStartDrag = (event) => {
  emit('start-drag', event)
}

const handleStopDrag = () => {
  emit('stop-drag')
}

const handleResetWidth = () => {
  emit('reset-width')
}

const handleTabChange = (tab) => {
  emit('tab-change', tab)
}

const handleBoardXmlChange = (xml) => {
  emit('board-xml-change', xml)
}

const handleBoardSelectionChange = (selection) => {
  emit('board-selection-change', selection)
}

const handleBoardSnapshotConfirm = (snapshot) => {
  emit('board-snapshot-confirm', snapshot)
}

// 处理右侧面板展开/隐藏
const handleToggleVizPanel = () => {
  if (!hasVizContent.value) return
  // 通知父组件切换右侧面板状态
  emit('toggle-viz-panel')
}

const handleChatAreaDragOver = (e) => {
  emit('chat-area-drag-over', e)
}

const handleChatAreaDragLeave = (e) => {
  emit('chat-area-drag-leave', e)
}

const handleChatAreaDrop = (e) => {
  emit('chat-area-drop', e)
}

const handleEra5DateChange = (date) => {
  emit('update:era5HistoricalDate', date)
}

defineExpose({
  layoutRef,
  // 新建对话时清空输入区草稿与技能选择（InputBox.clearDraft 的转发）
  clearComposerDraft: () => chatAreaRef.value?.clearComposerDraft?.()
})
</script>

<style scoped>
.main-layout {
  display: flex;
  width: 100%;
  height: 100vh;
  height: 100dvh;
  overflow: hidden;
}

.analysis-panel {
  flex: 1;
  display: flex;
  height: 100%;
  overflow: hidden;
  position: relative;
}

/* 全页工作区的常驻侧栏开关：浮在内容左上角，半透明白底保证压在任意内容上仍可读 */
.floating-sidebar-toggle {
  position: absolute;
  top: 10px;
  left: 10px;
  z-index: 30;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: none;
  background: rgba(255, 255, 255, 0.78);
  color: #64748b;
  cursor: pointer;
  border-radius: 8px;
  box-shadow: 0 1px 4px rgba(15, 23, 42, 0.12);
  backdrop-filter: blur(4px);
  transition: background-color 0.2s, color 0.2s;
}

.floating-sidebar-toggle:hover {
  background: rgba(255, 255, 255, 0.95);
  color: var(--text-1);
}

.floating-sidebar-toggle .sidebar-toggle-icon {
  width: 16px;
  height: 16px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.forecast-workspace {
  flex: 1 1 0%;
  min-width: 0;
}

.bigscreen-workspace {
  flex: 1 1 0%;
  min-width: 0;
  position: relative;
  overflow: hidden;
  background: #04141f;
}

.conversation-workspace {
  display: flex;
  flex: 1 1 0%;
  flex-direction: column;
  min-width: 0;
  height: 100%;
  overflow: hidden;
}

.conversation-workspace :deep(.chat-area),
.conversation-workspace :deep(.query-dashboard-workspace) {
  flex: 1 1 0%;
  min-height: 0;
  min-width: 0;
}

/* ChatArea 占据剩余空间，min-width: 0 防止内容撑开 */
/* 共享对话报告停靠面板：与 RightPanelContainer 同款视觉 */
.shared-report-wrapper {
  flex: 0 0 auto;
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: #f8fafc;
  border-left: 1px solid #edf1f7;
  transition: width 0.2s ease;
}

.shared-report-wrapper.collapsed {
  border-left-color: transparent;
}

.shared-report-tabs,
.shared-report-frame {
  min-width: 320px;
}

.shared-report-tabs {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 9px 12px;
  border-bottom: 1px solid #edf1f7;
  background: white;
}

.shared-report-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-1, #2f3a4c);
}

.shared-report-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.shared-report-open {
  font-size: 12px;
  color: #1976d2;
  text-decoration: none;
}

.shared-report-open:hover {
  text-decoration: underline;
}

.shared-report-close {
  border: 1px solid var(--border-2, #e3e8f0);
  border-radius: 6px;
  padding: 3px 10px;
  background: white;
  font-size: 12px;
  color: var(--text-2, #555);
  cursor: pointer;
}

.shared-report-close:hover {
  border-color: var(--color-primary, #1976d2);
  color: var(--color-primary, #1976d2);
}

.shared-report-frame {
  flex: 1;
  width: 100%;
  border: none;
  background: white;
}

.analysis-panel :deep(.chat-area) {  flex: 1 1 0%;
  min-width: 0;
}

/* WidthResizer 固定宽度 */
.analysis-panel :deep(.resize-handle) {
  flex: 0 0 4px;
}

</style>

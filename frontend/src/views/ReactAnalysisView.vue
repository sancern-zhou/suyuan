<template>
  <div class="react-analysis-view">
    <!-- 会话管理模态框 -->
    <SessionManagerModal
      v-model="showSessionManager"
      @restore="handleSessionRestoreAndClosePanel"
    />

    <!-- 主布局 -->
    <MainLayout
      ref="mainLayoutRef"
      :workspace="workspace"
      :workbench-id="workbenchId"
      :running-agent-modes="runningAgentModes"
      :selecting-agent-mode="selectingAgentMode"
      :agent-platform-error="agentPlatformError"
      :messages="currentModeMessages"
      :pending-steering-inputs="currentModePendingSteeringInputs"
      :pending-queue="currentModePendingQueue"
      :queue-paused="currentModeQueuePaused"
      :queue-pause-reason="currentModeQueuePauseReason"
      :pending-interaction="store.pendingInteraction"
      :background-delegation="store.backgroundDelegation"
      :interaction-resolving="interactionResolving"
      :is-analyzing="currentModeIsAnalyzing"
      :input-disabled="inputDisabled"
      :current-message="currentModeCurrentMessage"
      :show-reflexion="store.currentState.showReflexion"
      :reflexion-count="store.currentState.reflexionCount"
      :use-reranker="useReranker"
      :has-more-messages="store.currentState.pagination.hasMoreMessages"
      :total-message-count="store.currentState.pagination.totalMessageCount"
      :loading-more="store.currentState.pagination.loadingMore"
      :session-id="currentModeSessionId"
      :todos="store.currentState.todos"
      :expert-results="currentModeExpertResults"
      :human-feedback="store.pendingHumanFeedback"
      :human-feedback-submitting="store.isHumanFeedbackSubmitting"
      :human-feedback-error="store.humanFeedbackSubmitError"
      :active-module="sidebarActiveModule"
      :task-workspace-entries="taskWorkspaceEntries"
      :task-workspace-task="taskWorkspaceTask"
      :smart-event-command="smartEventCommand"
      :work-order-review-command="workOrderReviewCommand"
      :device-control-command="deviceControlCommand"
      :agent-mode="store.currentMode"
      :left-sidebar-collapsed="leftSidebarCollapsed"
      :management-panel="managementPanel"
      :right-panel-visible="rightPanelVisible"
      :has-resource-content="hasResourceContent"
      :knowledge-panel-visible="knowledgePanelVisible"
      :active-right-tab="activeRightTab"
      :viz-panel-style="vizPanelStyle"
      :board="store.currentState.board"
      :is-dragging="isDragging"
      :chat-area-drag-over="chatAreaDragOver"
      :selected-message-id="selectedMessageId"
      :fetcher-system-status="fetcherSystemStatus"
      :fetcher-loading="fetcherLoading"
      :fetcher-error="fetcherError"
      :fetcher-operating="fetcherOperating"
      :era5-fetch-result="era5FetchResult"
      :era5-historical-date="era5HistoricalDate"
      :scheduled-tasks="scheduledTasksStore.tasks"
      :scheduled-tasks-stats="scheduledTasksStore.stats"
      :scheduled-tasks-refreshing="scheduledTasksRefreshing"
      :session-history-data="sessionHistoryData"
      :session-history-stats="sessionHistoryStats"
      :session-history-loading="sessionHistoryLoading"
      :conversation-read-only="currentConversationPolicy.readOnly"
      :conversation-read-only-notice="currentConversationPolicy.notice"
      :review-conversation-state="reviewConversationState"
      @update:active-module="handleAssistantSelect"
      @update:left-sidebar-collapsed="leftSidebarCollapsed = $event"
      @update:layout-ref="layoutRef = $event"
      @send="handlePageSend"
      @pause="handlePause"
      @queue-move="handleQueueMove"
      @queue-remove="handleQueueRemove"
      @queue-send-now="handleQueueSendNow"
      @queue-edit="handleQueueEdit"
      @queue-resume="handleQueueResume"
      @update:use-reranker="handleRerankerChange"
      @select-message="selectMessage"
      @load-more="handleLoadMore"
      @update:era5-historical-date="era5HistoricalDate = $event"
      @assistant-select="handleAssistantSelect"
      @sidebar-action="handleSidebarAction"
      @select-agent="handleAgentSelect"
      @switch-workbench="workbenchId = $event"
      @load-session="handleLoadSessionAndClosePanel"
      @start-drag="startDragging"
      @stop-drag="stopDragging"
      @reset-width="resetWidth"
      @tab-change="changeRightTab"
      @board-xml-change="handleBoardXmlChange"
      @board-selection-change="handleBoardSelectionChange"
      @board-snapshot-confirm="handleBoardSnapshotConfirm"
      @chat-area-drag-over="handleChatAreaDragOver"
      @chat-area-drag-leave="handleChatAreaDragLeave"
      @chat-area-drop="handleChatAreaDrop"
      @show-kb-create-dialog="openDialog('kbCreate')"
      @show-kb-edit-dialog="openDialog('kbEdit')"
      @close-management-panel="managementPanel = null"
      @view-kb-chunks="handleViewKbChunks"
      @retry-kb-doc="handleKbRetry"
      @delete-kb-doc="handleKbDeleteDoc"
      @fetch-era5="fetchEra5Historical"
      @refresh-fetcher-status="refreshFetcherStatus"
      @trigger-fetcher="triggerFetcher"
      @pause-fetcher="pauseFetcher"
      @resume-fetcher="resumeFetcher"
      @refresh-scheduled-tasks="refreshScheduledTasks"
      @toggle-scheduled-task="handleScheduledTaskToggle"
      @execute-scheduled-task="executeScheduledTask"
      @edit-scheduled-task="editScheduledTask"
      @delete-scheduled-task="deleteScheduledTask"
      @restore-execution-session="handleSessionRestoreAndClosePanel"
      @open-smart-event-task="handleSmartEventTaskOpen"
      @close-smart-event-panel="handleSmartEventPanelClose"
      @close-smart-event-management-panel="handleSmartEventManagementPanelClose"
      @close-work-order-review-panel="handleWorkOrderReviewPanelClose"
      @close-device-control-panel="handleDeviceControlPanelClose"
      @select-review="handleTodoReviewOpen"
      @open-review-detail="handleTodoReviewDetailOpen"
      @open-event-detail="handleTodoEventDetailOpen"
      @open-judgment-conversation="handleEventConversationOpen"
      @refresh-session-history="refreshSessionHistory"
      @cleanup-sessions="handleSessionCleanup"
      @restore-session="handleSessionRestoreAndClosePanel"
      @toggle-session-case="handleToggleSessionCase"
      @delete-sessions="deleteSessions"
      @new-web-conversation="handleNewWebConversation"
      @toggle-viz-panel="toggleVizPanel"
      @preview-message-attachment="openMessageAttachmentPreview"
      @resolve-interaction="handleInteractionResolve"
      @close-interaction="handleInteractionClose"
      @submit-human-feedback="handleHumanFeedbackSubmit"
    >
    </MainLayout>
    <AssistantConversationSync v-if="!floating.enabled" :state="store.currentState" :mode="store.currentMode" :active="workspace === 'chat' && !managementPanel" @sessions="applyAssistantConversations" />

    <!-- 知识库创建对话框 -->
    <KnowledgeBaseCreateDialog
      :visible="showKbCreateDialog"
      @confirm="handleKbCreateConfirm"
      @close="closeDialog('kbCreate')"
    />

    <!-- 知识库编辑对话框 -->
    <KnowledgeBaseEditDialog
      :visible="showKbEditDialog"
      :knowledge-base="kbStore.currentKb"
      @confirm="handleKbUpdateConfirm"
      @close="closeDialog('kbEdit')"
    />

    <!-- 文档分段对话框 -->
    <KnowledgeBaseChunksDialog
      :visible="showKbChunksDialog"
      :document="kbStore.currentDoc"
      :chunks="kbStore.documentChunks"
      :loading="kbStore.chunksLoading"
      :error="kbStore.chunksError"
      @close="closeDialog('kbChunks')"
      @retry="viewKbChunksRetry"
    />
  </div>
</template>

<script setup>
import { ref, computed, watch, onMounted, onBeforeUnmount, nextTick } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useReactStore } from '@/stores/reactStore'
import AssistantConversationSync from '@/components/reactAnalysis/AssistantConversationSync.vue'
import { useAssistantFloatingStore } from '@/stores/assistantFloating.js'
import { useSessionResourceStore } from '@/stores/sessionResourceStore.js'
import { buildAssistantPageContext } from '@/services/assistantPageContext.js'
import { useKnowledgeBaseStore } from '@/stores/knowledgeBaseStore'
import { useScheduledTasksStore } from '@/stores/scheduledTasks'
import {
  deleteScheduledTask as deleteScheduledTaskAction,
  executeScheduledTask as executeScheduledTaskAction,
  refreshScheduledTaskManagement,
  toggleScheduledTask
} from '@/components/management/scheduledTaskActions.js'
import { PANEL_SIZES } from '@/utils/constants'
import { confirmResourcePreviewLeave } from '@/services/resourcePreviewLeaveGuard.js'
import { AGENT_MODE_IDS } from '@/config/agentModes.js'
import { projectConfig, resolveProjectDefaultAgentMode } from '@/config/projectConfig.js'
import { assistantEntryStore, loadAssistantEntries, resetAssistantEntryToGeneral } from '@/stores/assistantEntryStore.js'
import {
  getRunningAgentSessionId,
  isAgentModeRunning,
  resolveAgentSelection,
  resolveTaskWorkspaceMode
} from '@/components/agentPlatform/workspacePolicy.js'
import { extractSmartEventWorkspaceCommand } from '@/services/jiangsuSmartEventWorkspace.js'
import { extractWorkOrderReviewCommand, WORK_ORDER_REVIEW_COMMANDS } from '@/services/jiangsuWorkOrderReviewWorkspace.js'
import { extractDeviceControlWorkspaceCommand } from '@/services/jiangsuDeviceControlWorkspace.js'
import { getTaskReview } from '@/services/taskReviewsApi.js'

// 引入composables
import { usePanelManagement } from '@/composables/reactAnalysis/usePanelManagement'
import { useSessionManagement } from '@/composables/reactAnalysis/useSessionManagement'
import { useKnowledgeBaseOperations } from '@/composables/reactAnalysis/useKnowledgeBaseOperations'
import { useDataFetcher } from '@/composables/reactAnalysis/useDataFetcher'
import { useMessageOperations } from '@/composables/reactAnalysis/useMessageOperations'
import { useDialogManager } from '@/composables/reactAnalysis/useDialogManager'

// 引入组件
import MainLayout from '@/components/reactAnalysis/MainLayout.vue'
import SessionManagerModal from '@/components/SessionManagerModal.vue'
import KnowledgeBaseCreateDialog from '@/components/reactAnalysis/dialogs/KnowledgeBaseCreateDialog.vue'
import KnowledgeBaseEditDialog from '@/components/reactAnalysis/dialogs/KnowledgeBaseEditDialog.vue'
import KnowledgeBaseChunksDialog from '@/components/reactAnalysis/dialogs/KnowledgeBaseChunksDialog.vue'

// Stores
const route = useRoute()
const router = useRouter()
const store = useReactStore()
const floating = useAssistantFloatingStore()
const resourceStore = useSessionResourceStore()
const defaultAgentMode = resolveProjectDefaultAgentMode(projectConfig, AGENT_MODE_IDS)
// 问数入口按项目启用情况选择模式：江苏使用 jiangsu_query，其他项目使用共享 query 模式。
const queryAgentMode = projectConfig.agentModeIds.includes('jiangsu_query') ? 'jiangsu_query' : 'query'
const kbStore = useKnowledgeBaseStore()
const scheduledTasksStore = useScheduledTasksStore()
const taskWorkspaceTask = ref(null)
const smartEventCommand = ref(null)
const suppressSmartEventCommandOpen = ref(false)
const lastSmartEventCommandKey = ref('')
// 整页智能事件中心是否从任务调度中心进入：决定面板关闭后回到任务调度中心还是当前对话
const smartEventPanelReturnToTaskCenter = ref(false)
const workOrderReviewCommand = ref(null)
const lastWorkOrderReviewCommandKey = ref('')
const deviceControlCommand = ref(null)
const lastDeviceControlCommandKey = ref('')
const reviewConversationState = ref({ reviewId: '', busy: false, error: '' })
const taskWorkspaceEntries = computed(() => scheduledTasksStore.tasks.filter(task => task.workspace_entry?.enabled))

// ========== 使用Composables ==========

// 面板管理
const {
  managementPanel,
  rightPanelVisible,
  leftSidebarCollapsed,
  knowledgePanelVisible,
  activeRightTab,
  vizWidth,
  isDragging,
  layoutRef,
  vizPanelStyle,
  toggleVizPanel,
  changeRightTab,
  showManagementPanel,
  hideManagementPanel,
  resetPanelState,
  startDragging,
  stopDragging,
  resetWidth,
  setupWatchers: setupPanelWatchers,
  setupGlobalListeners,
  cleanupGlobalListeners,
  openMessageAttachmentPreview,
  hasVizContent: hasResourceContent
} = usePanelManagement(store)

// 会话管理
const {
  showSessionManager,
  sessionHistoryLoading,
  sessionHistoryData,
  sessionHistoryStats,
  handleSend,
  handlePause,
  handleSessionRestore,
  handleLoadSession,
  refreshSessionHistory,
  applyAssistantConversations,
  cancelPendingRestore,
  handleSessionCleanup,
  deleteSessions,
  handleToggleSessionCase,
  currentConversationPolicy,
  startNewWebConversation
} = useSessionManagement(store)

// 知识库操作
const {
  kbCreateForm,
  kbEditForm,
  kbAdminConfirm,
  kbUploadOptions,
  kbIsDragging,
  kbIsUploading,
  kbUploadProgress,
  kbFileInput,
  handleKbCreate,
  handleKbUpdate,
  handleDeleteKb,
  selectKb,
  handleKbBack,
  handleKbRetry,
  handleKbDeleteDoc,
  viewKbChunks,
  triggerKbFileInput,
  handleKbFileSelect,
  uploadFiles,
  resetKbCreateForm,
  resetKbEditForm
} = useKnowledgeBaseOperations()

// 数据抓取
const {
  fetcherSystemStatus,
  fetcherLoading,
  fetcherError,
  fetcherOperating,
  era5HistoricalDate,
  era5FetchResult,
  refreshFetcherStatus,
  triggerFetcher,
  pauseFetcher,
  resumeFetcher,
  stopFetcher,
  fetchEra5Historical
} = useDataFetcher()

// 消息操作
const {
  selectedMessageId,
  selectMessage,
  deselectMessage,
  handleLoadMore
} = useMessageOperations(store)

// 对话框管理
const {
  dialogs,
  dialogData,
  openDialog,
  closeDialog
} = useDialogManager()

// ========== 本地状态 ==========

const activeAssistant = ref('general-agent')
const inputBoxRef = ref(null)
const vizPanelRef = ref(null)
const chatAreaDragOver = ref(false)
const useReranker = ref(false)
const scheduledTasksRefreshing = ref(false)
const mainLayoutRef = ref(null)
// assistant_landing 项目（如广东）：登录/回到新对话页时直接进入助手聊天页，不再先落平台门户。
const workspace = ref(
  (route.query.assistant === '1' || projectConfig.assistantLanding) ? 'chat' : 'platform'
)
const selectingAgentMode = ref('')
const agentPlatformError = ref('')
// 当前打开的工作台；workspace 为 workbench 时按它从注册表取场景定义。
const workbenchId = ref('')

// 左侧栏高亮项：整页工作区优先；聊天区里的助手对话对应「新建任务」入口。
const sidebarActiveModule = computed(() => {
  if (workspace.value === 'platform') return 'agent-platform'
  if (workspace.value === 'forecast') return 'air-quality-forecast'
  if (workspace.value === 'bigscreen') return 'big-screen'
  if (workspace.value === 'task-center') return 'task-scheduler-center'
  if (workspace.value === 'workbench') return `workbench:${workbenchId.value}`
  if (managementPanel.value === 'task-workspace' && taskWorkspaceTask.value) {
    return `task-workspace:${taskWorkspaceTask.value.task_id}`
  }
  if (workspace.value === 'chat' && !managementPanel.value && store.currentMode === 'assistant') return 'new-task'
  return activeAssistant.value
})

// 新对话页落地（assistant_landing 项目）：强制回到默认（助手）模式并重置回综合入口，
// 保证"每次进来都从助手·综合开始"。恢复既有会话（/session/:id）不触发。
const applyAssistantLanding = () => {
  if (!projectConfig.assistantLanding) return
  if (store.currentMode !== defaultAgentMode) {
    store.switchMode(defaultAgentMode)
  }
  if (assistantEntryStore.currentEntry !== 'general') {
    resetAssistantEntryToGeneral()
  }
}

// 新建 Web 对话：清空输入区草稿与技能选择，保证干净的新对话状态
const handleNewWebConversation = async () => {
  const started = await startNewWebConversation()
  if (started) mainLayoutRef.value?.clearComposerDraft?.()
  return started
}
const resolvingInteractionId = ref(null)
const interactionResolving = computed(() => (
  Boolean(store.pendingInteraction?.interaction_id)
  && resolvingInteractionId.value === store.pendingInteraction.interaction_id
))

// 对话框状态（从dialogManager获取）
const showKbCreateDialog = computed(() => dialogs.value.kbCreate)
const showKbEditDialog = computed(() => dialogs.value.kbEdit)
const showKbChunksDialog = computed(() => dialogs.value.kbChunks)

const handleInteractionResolve = async (resolution) => {
  const interactionId = store.pendingInteraction?.interaction_id
  if (!interactionId || resolvingInteractionId.value === interactionId) return
  resolvingInteractionId.value = interactionId
  try {
    await store.resolvePendingInteraction(resolution)
  } catch (error) {
    console.error('[agent-interaction] resolution failed:', error)
  } finally {
    if (resolvingInteractionId.value === interactionId) {
      resolvingInteractionId.value = null
    }
  }
}

const handleInteractionClose = () => {
  void handleInteractionResolve({ decision: 'reject', response: null })
}

const handleHumanFeedbackSubmit = async (payload) => {
  try {
    await store.submitHumanFeedback(payload)
  } catch (error) {
    console.error('[human-feedback] submission failed:', error)
  }
}

// ========== 计算属性 ==========

const currentModeMessages = computed(() => store.currentState.messages)

const currentModeExpertResults = computed(() => store.currentState.lastExpertResults)
const currentModeSessionId = computed(() => store.currentState.sessionId)
const currentModeIsAnalyzing = computed(() => store.currentState.isAnalyzing)
const currentModeCurrentMessage = computed(() => store.currentState.currentMessage)
const currentModePendingSteeringInputs = computed(() => store.currentState.pendingSteeringInputs || [])
const currentModePendingQueue = computed(() => store.currentState.pendingUserInputs || [])
const currentModeQueuePaused = computed(() => store.currentState.queuePaused === true)
const currentModeQueuePauseReason = computed(() => store.currentState.queuePauseReason || '')
const runningAgentModes = computed(() => (
  AGENT_MODE_IDS.filter(mode => isAgentModeRunning(mode, store))
))

// AI 工作区命令驱动的智能事件页面在右侧面板打开，保留对话窗口供用户继续交互；
// 侧边栏“智能事件中心”入口仍走整页管理面板
const openSmartEventSidePanel = () => {
  workspace.value = 'chat'
  hideManagementPanel()
  activeRightTab.value = 'smart-event'
  rightPanelVisible.value = true
  leftSidebarCollapsed.value = true
  vizWidth.value = Math.max(vizWidth.value, PANEL_SIZES.COLLAPSED_VIZ_WIDTH)
}

const handleSmartEventPanelClose = () => {
  rightPanelVisible.value = false
  leftSidebarCollapsed.value = false
}

// 整页智能事件中心关闭：任务调度中心「查看详情」进入时回到任务调度中心列表；
// 侧边栏「智能事件中心」进入时仅收起面板回到当前对话
const handleSmartEventManagementPanelClose = () => {
  managementPanel.value = null
  if (smartEventPanelReturnToTaskCenter.value) {
    smartEventPanelReturnToTaskCenter.value = false
    workspace.value = 'task-center'
  }
}

// AI 取证命令驱动的故障工单审核页面在右侧面板打开，保留对话供用户继续交互
const openWorkOrderReviewSidePanel = () => {
  workspace.value = 'chat'
  hideManagementPanel()
  activeRightTab.value = 'work-order-review'
  rightPanelVisible.value = true
  leftSidebarCollapsed.value = true
  vizWidth.value = Math.max(vizWidth.value, PANEL_SIZES.COLLAPSED_VIZ_WIDTH)
}

const handleWorkOrderReviewPanelClose = () => {
  // 整页模式（任务调度中心「查看详情」进入）：关闭面板并回到任务调度中心列表；
  // 右侧面板模式（对话内 ui_command 打开）：仅收起面板
  if (managementPanel.value === 'work-order-review') {
    managementPanel.value = null
    rightPanelVisible.value = false
    workspace.value = 'task-center'
    return
  }
  rightPanelVisible.value = false
  leftSidebarCollapsed.value = false
}

// AI 工作区命令驱动的远程质控页面在右侧面板打开，保留对话窗口供确认与后续交互
const openDeviceControlSidePanel = () => {
  workspace.value = 'chat'
  hideManagementPanel()
  activeRightTab.value = 'device-control'
  rightPanelVisible.value = true
  leftSidebarCollapsed.value = true
  vizWidth.value = Math.max(vizWidth.value, PANEL_SIZES.COLLAPSED_VIZ_WIDTH)
}

const handleDeviceControlPanelClose = () => {
  rightPanelVisible.value = false
  leftSidebarCollapsed.value = false
}

// 切换会话时重置右侧面板并清空上一个会话遗留的工作区命令与任务，避免面板串到当前会话
watch(currentModeSessionId, () => {
  rightPanelVisible.value = false
  activeRightTab.value = 'files'
  knowledgePanelVisible.value = false
  managementPanel.value = null
  leftSidebarCollapsed.value = false
  taskWorkspaceTask.value = null
  smartEventCommand.value = null
  workOrderReviewCommand.value = null
  deviceControlCommand.value = null
  smartEventPanelReturnToTaskCenter.value = false
  lastSmartEventCommandKey.value = ''
  lastWorkOrderReviewCommandKey.value = ''
  lastDeviceControlCommandKey.value = ''
})

watch(currentModeMessages, messages => {
  const command = extractDeviceControlWorkspaceCommand(messages)
  if (!command) return
  const commandKey = JSON.stringify(command)
  if (commandKey === lastDeviceControlCommandKey.value) return
  lastDeviceControlCommandKey.value = commandKey
  deviceControlCommand.value = command
  openDeviceControlSidePanel()
}, { deep: true })

const applyWorkOrderReviewCommand = messages => {
  const command = extractWorkOrderReviewCommand(messages)
  if (!command) return
  const commandKey = JSON.stringify(command)
  if (commandKey === lastWorkOrderReviewCommandKey.value) return
  lastWorkOrderReviewCommandKey.value = commandKey
  workOrderReviewCommand.value = command
  openWorkOrderReviewSidePanel()
}

watch(currentModeMessages, applyWorkOrderReviewCommand, { deep: true })

// 会话恢复完成后补一次复核：恢复链路的 messages watch 可能在最终消息数组
// 落定前触发（模式切换/重置与 setMessages 同批刷新），历史会话里的工作区
// 命令会被漏掉，导致重新进入任务会话时右侧工作台不展开。
const reconcileWorkspaceCommands = async () => {
  await nextTick()
  applyWorkOrderReviewCommand(currentModeMessages.value)
}

watch(currentModeMessages, messages => {
  const command = extractSmartEventWorkspaceCommand(messages)
  if (!command) return
  const commandKey = JSON.stringify(command)
  if (commandKey === lastSmartEventCommandKey.value) return
  lastSmartEventCommandKey.value = commandKey
  if (command.type === 'open_task') {
    // 智能事件 tab 只保留事件列表/详情，任务执行记录统一走整页任务工作区；
    // open_task 不写入 smartEventCommand，避免面板挂载时重放旧命令抢视图
    if (suppressSmartEventCommandOpen.value) {
      suppressSmartEventCommandOpen.value = false
      return
    }
    if (command.task_id) handleSmartEventTaskOpen({ task_id: command.task_id })
    return
  }
  smartEventCommand.value = command
  if (suppressSmartEventCommandOpen.value) {
    // 待办卡进入对话回放时保留会话视图，不被历史工作区命令切走
    suppressSmartEventCommandOpen.value = false
    return
  }
  if (['show_event_list', 'filter_event_list', 'open_event_detail', 'focus_evidence', 'compare_events', 'show_operation_history'].includes(command.type)) {
    openSmartEventSidePanel()
  }
}, { deep: true })

const inputDisabled = computed(() => {
  // 执行中允许用户预编辑下一条消息；发送由 InputBox 的 isAnalyzing 保护阻止。
  return false
})

// ========== 事件处理 ==========

const handleRerankerChange = (value) => {
  useReranker.value = value
}

const handlePageSend = payload => handleSend({ ...payload, pageContext: buildAssistantPageContext(route) })

// 待发送队列操作（面板拖拽排序 / 删除 / 立即发送 / 编辑 / 继续）。
const handleQueueMove = ({ clientMessageId, beforeClientMessageId }) => {
  store.moveQueuedInput(clientMessageId, beforeClientMessageId)
}
const handleQueueRemove = (clientMessageId) => {
  store.removeQueuedInput(clientMessageId)
}
const handleQueueSendNow = async (clientMessageId) => {
  try {
    await store.sendQueuedInputNow(clientMessageId)
  } catch (error) {
    console.error('[pending-queue] 立即发送失败:', error)
  }
}
const handleQueueEdit = ({ clientMessageId, text }) => {
  store.editQueuedInput(clientMessageId, text)
}
const handleQueueResume = async () => {
  try {
    await store.resumeQueue()
  } catch (error) {
    console.error('[pending-queue] 继续队列失败:', error)
  }
}

const handleAgentSelect = async (mode) => {
  if (selectingAgentMode.value) return false
  // main 的全站浮窗（assistant_floating 特性）启用时，选助手不再进全页，
  // 就地拉起浮窗；特性关闭时助手仍走全页工作区。
  if (mode === 'assistant' && floating.enabled) {
    floating.setFullPageActive(false)
    floating.openPanel()
    return true
  }

  const decision = resolveAgentSelection(mode, store)
  if (decision.action === 'invalid') {
    agentPlatformError.value = '暂不支持该智能体模式'
    return false
  }
  if (!await confirmResourcePreviewLeave()) return false

  selectingAgentMode.value = mode
  agentPlatformError.value = ''

  try {
    if (decision.action === 'open-running') {
      const runningSessionId = getRunningAgentSessionId(mode, store)
      if (runningSessionId) {
        store._activateSession(runningSessionId, mode)
      } else {
        store.enterModeConversation(mode)
      }
    } else {
      store.enterModeConversation(mode)
    }
    hideManagementPanel()
    resetPanelState()
    activeAssistant.value = 'general-agent'
    workspace.value = 'chat'
    return true
  } catch (error) {
    agentPlatformError.value = error?.message || '智能体初始化失败，请重试'
    return false
  } finally {
    selectingAgentMode.value = ''
  }
}

const handleLoadSessionAndClosePanel = async (sessionId) => {
  const restored = await handleLoadSession(sessionId)
  if (restored) {
    hideManagementPanel()
    workspace.value = 'chat'
  }
  return restored
}

const handleSessionRestoreAndClosePanel = async (sessionId) => {
  const isAssistant = sessionId.startsWith('assistant_') || floating.conversations.some(row => row.session_id === sessionId)
  if (isAssistant && floating.enabled && route.query.workspace !== 'full') {
    if (route.name !== 'session') await router.push({ name: 'session', params: { id: sessionId } })
    return true
  }
  const restored = await handleSessionRestore(sessionId)
  if (restored) {
    hideManagementPanel()
    workspace.value = 'chat'
    await reconcileWorkspaceCommands()
  }
  return restored
}

// 任务调度中心「查看详情」直达工单审核详情：类似智能事件中心，整页管理面板直显证据包
// 工作台——不恢复/切换任何会话，也不展开对话区与右侧面板 tab。写入
// lastWorkOrderReviewCommandKey 防止消息回放重复应用同一条命令
const handleTodoReviewDetailOpen = (review) => {
  const code = String(review?.subject_id || '').trim()
  if (!code) return
  const command = { type: WORK_ORDER_REVIEW_COMMANDS.OPEN, working_order_code: code }
  workOrderReviewCommand.value = command
  lastWorkOrderReviewCommandKey.value = JSON.stringify(command)
  workspace.value = 'chat'
  rightPanelVisible.value = false
  // 直接赋值而非 showManagementPanel，避免面板已开时二次点击被 toggle 收起而不是切换工单
  managementPanel.value = 'work-order-review'
}

// 整页打开智能事件详情工作台：复用 open_event_detail 命令契约，整页管理面板直显事件详情与
// AI 研判内容——不恢复会话、不展开对话区与右侧面板 tab。写入 lastSmartEventCommandKey 防止
// 消息回放重复应用同一条命令。returnToTaskCenter 控制关闭详情是否回任务调度中心列表
const openSmartEventDetail = (subjectId, { returnToTaskCenter = false } = {}) => {
  const eventId = String(subjectId || '').trim()
  if (!eventId) return
  const command = { type: 'open_event_detail', event_id: eventId }
  smartEventCommand.value = command
  lastSmartEventCommandKey.value = JSON.stringify(command)
  if (returnToTaskCenter) smartEventPanelReturnToTaskCenter.value = true
  workspace.value = 'chat'
  rightPanelVisible.value = false
  // 直接赋值而非 showManagementPanel，避免面板已开时二次点击被 toggle 收起而不是切换事件
  managementPanel.value = 'smart-events'
}

const handleTodoEventDetailOpen = (review) => {
  openSmartEventDetail(review?.subject_id, { returnToTaskCenter: true })
}

// 审核详情在服务端解析执行会话，并按会话目录权限裁剪；前端不加载整页执行记录。
const resolveReviewSession = async reviewId => {
  const { review } = await getTaskReview(reviewId)
  return review?.conversation_session_id || null
}

// 恢复研判执行会话并展开对话区；suppressSmartEventCommandOpen 防止会话消息回放重新拉起智能事件面板。
// rightTab 必须在右侧容器挂载前就位：若挂载时停在 files 等不可用 tab，可用性回退会经异步
// changeRightTab 与调用方的 tab 覆写形成微任务竞态，最终把面板抢切到 trajectory
const restoreReviewConversation = async (sessionId, { rightTab = 'files' } = {}) => {
  suppressSmartEventCommandOpen.value = true
  const restored = await handleSessionRestoreAndClosePanel(sessionId)
  await nextTick()
  if (restored) {
    activeRightTab.value = rightTab
    rightPanelVisible.value = true
    if (suppressSmartEventCommandOpen.value) suppressSmartEventCommandOpen.value = false
    return true
  }
  suppressSmartEventCommandOpen.value = false
  return false
}

// 进入智能事件研判对话后，右侧面板直显该事件的证据包工作台：会话回放会把历史
// show_event_list 命令写回 smartEventCommand（suppress 只拦面板拉起不拦命令写入），
// 这里按行内事件覆写为 open_event_detail 并切到智能事件 tab，用户不再先看到事件列表
const focusEventEvidenceInRightPanel = (review) => {
  const eventId = String(review?.subject_id || '').trim()
  if (!eventId) return
  const command = { type: 'open_event_detail', event_id: eventId }
  smartEventCommand.value = command
  lastSmartEventCommandKey.value = JSON.stringify(command)
  activeRightTab.value = 'smart-event'
}

const handleReviewConversationOpen = async (review, { returnToTaskCenter = false } = {}) => {
  const reviewId = String(review?.review_id || '')
  if (!reviewId || reviewConversationState.value.busy) return
  const isEventReview = review?.category === '智能事件'
  reviewConversationState.value = { reviewId, busy: true, error: '' }
  let sessionId = null
  try {
    sessionId = await resolveReviewSession(reviewId)
    if (!sessionId) {
      if (isEventReview) {
        openSmartEventDetail(review?.subject_id, { returnToTaskCenter })
      } else {
        reviewConversationState.value.error = '原审核对话不可用，请通过“查看详情”查看审核依据。'
      }
      return
    }
    if (await restoreReviewConversation(sessionId, { rightTab: isEventReview ? 'smart-event' : 'files' })) {
      if (isEventReview) focusEventEvidenceInRightPanel(review)
      return
    }
    reviewConversationState.value.error = '对话恢复失败，请稍后重试；审核依据可通过“查看详情”查看。'
  } catch (error) {
    console.warn('[ReactAnalysisView] 审核会话解析失败:', error)
    reviewConversationState.value.error = error?.message || '审核会话读取失败，请稍后重试。'
  } finally {
    reviewConversationState.value = { ...reviewConversationState.value, busy: false }
  }
}

const handleTodoReviewOpen = review => handleReviewConversationOpen(review, { returnToTaskCenter: true })

// 智能事件中心与任务中心共用同一恢复状态，忙态持续到实际会话恢复结束。
const handleEventConversationOpen = review => handleReviewConversationOpen(review)

let routeSessionRestoreQueue = Promise.resolve()
const queueRouteSessionRestore = (sessionId) => {
  routeSessionRestoreQueue = routeSessionRestoreQueue
    .then(async () => {
      if (!sessionId || sessionId !== route.params.id) return false
      return handleSessionRestoreAndClosePanel(sessionId)
    })
    .catch((error) => {
      console.error('[ReactAnalysisView] 路由会话恢复失败:', error)
      return false
    })
  return routeSessionRestoreQueue
}

watch(
  () => [route.params.id, route.query.assistant],
  ([sessionId]) => {
    if (sessionId) {
      queueRouteSessionRestore(sessionId)
      return
    }
    hideManagementPanel()
    resetPanelState()
    workspace.value = (route.query.assistant === '1' || projectConfig.assistantLanding) ? 'chat' : 'platform'
    if (route.query.assistant === '1') {
      floating.activate()
    } else {
      // 回到新对话页：assistant_landing 项目重置回助手·综合入口
      applyAssistantLanding()
    }
  }
)
watch(
  () => [workspace.value, store.currentMode, managementPanel.value],
  ([currentWorkspace, mode, panel]) => {
    floating.setFullPageActive(floating.enabled && currentWorkspace === 'chat' && mode === 'assistant' && !panel)
  },
  { immediate: true }
)
watch(() => floating.conversations, applyAssistantConversations, { deep: true })
watch(() => store.currentState.isAnalyzing, (running, wasRunning) => {
  if (floating.enabled && wasRunning && !running) void floating.refresh()
})

const handleAssistantSelect = async (moduleId) => {
  if (moduleId !== 'general-agent' && store.currentState.isAnalyzing) {
    await store.pauseAnalysis()
  }
}

const resolveSmartEventTask = async (eventTask) => {
  // AI 传入的可能是事件任务卡片 task_id 或调度任务 ID，两者都尝试解析
  const candidates = [eventTask?.scheduled_task_id, eventTask?.task_id]
    .map(id => String(id || '').trim())
    .filter(Boolean)
  if (!candidates.length) return null
  await scheduledTasksStore.fetchTasks()
  for (const candidate of new Set(candidates)) {
    const task = scheduledTasksStore.tasks.find(item => item.task_id === candidate)
    if (task) return task
  }
  return null
}

// 事件中心任务卡片（整页与右侧面板共用）：统一整页打开任务工作区
const handleSmartEventTaskOpen = async (eventTask) => {
  const task = await resolveSmartEventTask(eventTask)
  if (!task) return
  taskWorkspaceTask.value = task
  workspace.value = 'chat'
  showManagementPanel('task-workspace')
  rightPanelVisible.value = false
}

const handleSidebarAction = async (actionId) => {
  if (typeof actionId === 'object' && actionId?.type === 'workbench') {
    if (!await confirmResourcePreviewLeave()) return
    hideManagementPanel()
    resetPanelState()
    workbenchId.value = actionId.workbenchId
    workspace.value = 'workbench'
    return
  }
  if (typeof actionId === 'object' && actionId?.type === 'task-workspace') {
    await scheduledTasksStore.fetchTasks()
    const task = scheduledTasksStore.tasks.find(item => item.task_id === actionId.taskId)
    if (!task) return
    const taskMode = resolveTaskWorkspaceMode(task, store.currentMode)
    if (taskMode !== store.currentMode) {
      store.switchMode(taskMode)
    }
    const switchingTask = taskWorkspaceTask.value?.task_id !== task.task_id
    taskWorkspaceTask.value = task
    workspace.value = 'chat'
    if (switchingTask) {
      hideManagementPanel()
    }
    showManagementPanel('task-workspace')
    rightPanelVisible.value = false
    return
  }
  console.log('[ReactAnalysisView] handleSidebarAction called:', actionId)
  const newTaskMode = actionId === 'restart-session'
    ? (workspace.value === 'platform' ? defaultAgentMode : store.currentMode)
    : null

  if (actionId === 'agent-platform') {
    if (!await confirmResourcePreviewLeave()) return
    if (route.name !== 'analysis') await router.replace({ name: 'analysis' })
    hideManagementPanel()
    resetPanelState()
    agentPlatformError.value = ''
    workspace.value = 'platform'
    return
  }

  if (actionId === 'big-screen') {
    if (!await confirmResourcePreviewLeave()) return
    hideManagementPanel()
    resetPanelState()
    workspace.value = 'bigscreen'
    return
  }

  if (actionId === 'air-quality-forecast') {
    if (!await confirmResourcePreviewLeave()) return
    hideManagementPanel()
    resetPanelState()
    workspace.value = 'forecast'
    return
  }

  if (actionId === 'task-scheduler-center') {
    if (!await confirmResourcePreviewLeave()) return
    if (route.name !== 'analysis') await router.replace({ name: 'analysis' })
    hideManagementPanel()
    resetPanelState()
    workspace.value = 'task-center'
    return
  }

  if (actionId === 'smart-inspection' || actionId === 'operations-analysis' || actionId === 'device-control' || actionId === 'station-fault-diagnosis') {
    if (!await confirmResourcePreviewLeave()) return
    if (route.name !== 'analysis') await router.replace({ name: 'analysis' })
    hideManagementPanel()
    resetPanelState()
    workspace.value = 'chat'
    const targetMode = {
      'smart-inspection': 'smart_inspection',
      'operations-analysis': 'operations_analysis',
      'device-control': 'device_control',
      'station-fault-diagnosis': 'station_fault_diagnosis'
    }[actionId]
    store.enterModeConversation(targetMode)
    if (actionId === 'device-control') {
      activeRightTab.value = 'device-control'
      rightPanelVisible.value = true
      leftSidebarCollapsed.value = true
    }
    return
  }

  if (actionId === 'work-order-review') {
    if (!await confirmResourcePreviewLeave()) return
    if (route.name !== 'analysis') await router.replace({ name: 'analysis' })
    hideManagementPanel()
    resetPanelState()
    workspace.value = 'chat'
    store.enterModeConversation('ops')
    openWorkOrderReviewSidePanel()
    return
  }

  if (actionId === 'smart-event-external' || actionId === 'smart-event-instrument') {
    if (!await confirmResourcePreviewLeave()) return
    if (route.name !== 'analysis') await router.replace({ name: 'analysis' })
    hideManagementPanel()
    resetPanelState()
    workspace.value = 'chat'
    const targetMode = actionId === 'smart-event-instrument' ? 'smart_event_instrument' : 'smart_event_external'
    store.enterModeConversation(targetMode)
    activeRightTab.value = 'smart-event'
    rightPanelVisible.value = true
    leftSidebarCollapsed.value = true
    return
  }

  workspace.value = 'chat'
  switch (actionId) {
    case 'query-dashboard':
      if (!await confirmResourcePreviewLeave()) return
      store.enterModeConversation(queryAgentMode)
      hideManagementPanel()
      resetPanelState()
      break
    case 'knowledge-qa':
      if (!await confirmResourcePreviewLeave()) return
      store.switchMode('knowledge')
      hideManagementPanel()
      resetPanelState()
      break
    case 'expert-analysis':
      if (!await confirmResourcePreviewLeave()) return
      store.switchMode('expert')
      hideManagementPanel()
      resetPanelState()
      break
    case 'tools-management':
      console.log('[ReactAnalysisView] Showing tools-management panel')
      showManagementPanel('tools-management')
      break
    case 'skills-management':
      console.log('[ReactAnalysisView] Showing skills-management panel')
      showManagementPanel('skills-management')
      break
    case 'plugin-management':
      showManagementPanel('plugin-management')
      break
    case 'quick-prompts-management':
      console.log('[ReactAnalysisView] Showing quick-prompts-management panel')
      showManagementPanel('quick-prompts-management')
      break
    case 'ops-audit-evaluation':
      showManagementPanel('ops-audit-evaluation')
      break
    case 'knowledge-base':
      console.log('[ReactAnalysisView] Showing knowledge-base panel')
      showManagementPanel('knowledge-base')
      await kbStore.fetchKnowledgeBases()
      break
    case 'fetchers':
      console.log('[ReactAnalysisView] Showing fetchers panel')
      showManagementPanel('fetchers')
      await refreshFetcherStatus()
      break
    case 'scheduled-tasks':
      console.log('[ReactAnalysisView] Showing scheduled-tasks panel')
      showManagementPanel('scheduled-tasks')
      await refreshScheduledTasks()
      break
    case 'smart-events':
      // 侧边栏进入不回任务调度中心：面板关闭后留在当前对话
      smartEventPanelReturnToTaskCenter.value = false
      showManagementPanel('smart-events')
      break
    case 'session-history':
      console.log('[ReactAnalysisView] Showing session-history panel')
      showManagementPanel('session-history')
      await refreshSessionHistory()
      break
    case 'shared-conversations':
      console.log('[ReactAnalysisView] Showing shared-conversations panel')
      showManagementPanel('shared-conversations')
      break
    case 'platform-guide':
      console.log('[ReactAnalysisView] Showing platform-guide panel')
      showManagementPanel('platform-guide')
      break
    case 'file-manager':
      console.log('[ReactAnalysisView] Showing file-manager panel')
      showManagementPanel('file-manager')
      break
    case 'restart-session':
      if (!await confirmResourcePreviewLeave()) return
      console.log('[ReactAnalysisView] Restarting session')
      if (newTaskMode !== store.currentMode) store.switchMode(newTaskMode)
      store.restart()
      // 新建对话回到助手模式与综合入口，与登录落地同规则
      if (assistantEntryStore.currentEntry !== 'general') resetAssistantEntryToGeneral()
      mainLayoutRef.value?.clearComposerDraft?.()
      hideManagementPanel()
      resetPanelState()
      agentPlatformError.value = ''
      break
    case 'new-task':
      if (!await confirmResourcePreviewLeave()) return
      // 作废进行中的会话恢复，避免迟到的历史会话覆盖刚建的新任务
      cancelPendingRestore()
      // 从历史会话页发起时回到新对话页路由，避免地址栏仍指向旧会话
      if (route.name === 'session') {
        await router.push({ name: 'analysis' })
        // 等路由监听器复位工作区后再落地聊天页（未声明 assistant_landing 的项目会先回平台门户）
        await nextTick()
        workspace.value = 'chat'
      }
      if (store.currentMode !== 'assistant') store.switchMode('assistant')
      store.restart()
      // 新任务从综合入口开始，与登录落地同规则
      if (assistantEntryStore.currentEntry !== 'general') resetAssistantEntryToGeneral()
      // 首屏居中入口胶囊按入口清单渲染：从别的模式切进助手不会重挂载消息区，
      // 这里补一次拉取（store 内已有缓存与并发去重，已加载过不会重复请求）。
      if (!assistantEntryStore.entries.length) void loadAssistantEntries()
      mainLayoutRef.value?.clearComposerDraft?.()
      hideManagementPanel()
      resetPanelState()
      // 新任务尚未建会话，右侧资源面板不得继续挂着旧会话的文件
      resourceStore.activateSession(null)
      break
  }
  console.log('[ReactAnalysisView] managementPanel value after action:', managementPanel.value)
}

const handleChatAreaDragOver = (e) => {
  if (e.dataTransfer.types.includes('Files')) {
    chatAreaDragOver.value = true
    e.dataTransfer.dropEffect = 'copy'
  }
}

const handleChatAreaDragLeave = (e) => {
  const rect = e.currentTarget.getBoundingClientRect()
  const x = e.clientX
  const y = e.clientY
  if (x < rect.left || x >= rect.right || y < rect.top || y >= rect.bottom) {
    chatAreaDragOver.value = false
  }
}

const handleChatAreaDrop = async (e) => {
  chatAreaDragOver.value = false
  const files = e.dataTransfer.files
  if (!files || files.length === 0) return

  if (inputBoxRef.value && typeof inputBoxRef.value.handleFilesDrop === 'function') {
    await inputBoxRef.value.handleFilesDrop(files)
  }
}

const handleBoardXmlChange = (xml) => {
  if (typeof store.updateDrawioBoardXml === 'function') {
    store.updateDrawioBoardXml(xml)
  }
}

const handleBoardSelectionChange = (selection) => {
  if (typeof store.updateDrawioBoardSelection === 'function') {
    store.updateDrawioBoardSelection(selection)
  }
}

const handleBoardSnapshotConfirm = async (snapshot) => {
  if (typeof store.confirmDrawioBoardSnapshot === 'function') {
    await store.confirmDrawioBoardSnapshot(snapshot)
  }
}

const handleKbCreateConfirm = async (formData) => {
  // 使用知识库composable的创建方法
  try {
    await kbStore.createKnowledgeBase(formData)
    closeDialog('kbCreate')
  } catch (e) {
    alert('创建失败: ' + e.message)
  }
}

const handleKbUpdateConfirm = async (formData) => {
  try {
    await kbStore.updateKnowledgeBase(formData.id, formData)
    closeDialog('kbEdit')
  } catch (e) {
    alert('更新失败: ' + e.message)
  }
}

const handleViewKbChunks = async (doc) => {
  if (!doc || !doc.id || doc.id === 'undefined') {
    alert('文档ID无效')
    return
  }

  if (!kbStore.currentKb) {
    alert('请先选择知识库')
    return
  }

  try {
    await kbStore.fetchDocumentChunks(kbStore.currentKb.id, doc.id, doc.targetChunkId || null)
    openDialog('kbChunks')
  } catch (e) {
    alert('获取分块失败: ' + e.message)
  }
}

const viewKbChunksRetry = async () => {
  if (kbStore.currentDoc && kbStore.currentKb) {
    await kbStore.fetchDocumentChunks(kbStore.currentKb.id, kbStore.currentDoc.id)
  }
}

// 定时任务管理
const refreshScheduledTasks = async () => {
  scheduledTasksRefreshing.value = true
  try {
    await refreshScheduledTaskManagement(scheduledTasksStore)
  } finally {
    scheduledTasksRefreshing.value = false
  }
}

const handleScheduledTaskToggle = async (task) => {
  await toggleScheduledTask(scheduledTasksStore, task)
}

const executeScheduledTask = async (task) => {
  try {
    await executeScheduledTaskAction(scheduledTasksStore, task)
    await refreshScheduledTasks()
  } catch (error) {
    console.error('Failed to execute scheduled task:', error)
    alert('立即执行失败: ' + (error.message || '未知错误'))
  }
}

const editScheduledTask = (task) => {
  console.log('编辑任务:', task)
}

const deleteScheduledTask = async (task) => {
  await deleteScheduledTaskAction(scheduledTasksStore, task)
}

// ========== 生命周期 ==========

onMounted(async () => {
  setupPanelWatchers()
  setupGlobalListeners()

  // layoutRef 会通过 MainLayout 的 @update:layout-ref 事件自动同步
  // 这里只需要检查是否同步成功
  nextTick(() => {
    console.log('[ReactAnalysisView] layoutRef status:', {
      hasLayoutRef: !!layoutRef.value,
      hasMainLayoutRef: !!mainLayoutRef.value,
      hasMainLayoutLayoutRef: !!mainLayoutRef.value?.layoutRef,
      hasMainLayoutLayoutRefValue: !!mainLayoutRef.value?.layoutRef?.value
    })
  })

  // 初始化日期
  const today = new Date()
  era5HistoricalDate.value = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
  await refreshScheduledTasks()

  if (route.params.id) {
    await queueRouteSessionRestore(route.params.id)
  } else if (route.query.assistant === '1') {
    floating.activate()
  } else {
    // 首次进入新对话页：assistant_landing 项目默认助手模式 + 综合入口
    applyAssistantLanding()
  }
  if (route.query.preview_resource && currentModeSessionId.value) {
    await openMessageAttachmentPreview({ sessionId: currentModeSessionId.value, resourceId: route.query.preview_resource })
  }
})

onBeforeUnmount(() => {
  cleanupGlobalListeners()
})
</script>

<style scoped>
/* 样式将在后续版本中添加 */
</style>

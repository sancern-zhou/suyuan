import { accountStateKey, accountGeneration } from '../auth/accountSession.js'
import { prependHistory, loadHistoryPage } from './historyPagination.js'
import { authFetch } from '@/auth/http.js'
// ReAct Agent状态管理
// 多模式并行任务系统 - 按模式隔离状态

import { defineStore } from 'pinia'
import { agentAPI } from '../services/reactApi.js'
import { uploadChatFile } from '../services/uploadApi.js'
import {
  isProjectAgentMode,
  projectConfig,
  resolveProjectDefaultAgentMode
} from '../config/projectConfig.js'
import { AGENT_MODE_IDS } from '../config/agentModes.js'
import {
  commitManualBoardVersion,
  getBoardVersions,
  loadBoardVersionXml,
  saveBoardDraft
} from '../api/board.js'
import {
  confirmActiveDrawioBoardCommit,
  exportActiveDrawioBoardXml,
  getActiveDrawioBoardWorkingVersionId
} from '../components/board/drawioBoardBridge.js'
import { prepareBoardForSend } from '../components/board/boardSendPreparation.js'
import {
  isAcceptedBoardPayload,
  mapServerBoardVersions,
  shouldPreviewBoardCandidate
} from '../components/board/boardVersionHistory.js'
import { createQueryVoicePlaybackQueue } from '../services/voicePlaybackQueue.js'
import { autoSaveSession } from '../api/session.js'
import { resolveAgentInteraction } from '../api/agentInteraction.js'
import { submitHumanFeedback } from '../api/humanFeedback.js'
import { useSessionResourceStore } from './sessionResourceStore.js'
import { applyResourceStreamEvent } from '../services/sessionResourceLifecycle.js'
import {
  convertStreamingAnswerToThoughtIfToolPlanning,
  freezeActiveAssistantOutput
} from './reactStoreStreaming.js'
import {
  addPendingSteeringInput,
  applyPendingSteeringInputs,
  fallbackSteeringInputToQueue,
  pickQueuedSendMode,
  promoteUnappliedSteeringInputsToQueue,
  rejectPendingSteeringInputs,
  removePendingSteeringInput,
  steeringWorkItemConflict
} from './reactStoreSteering.js'
import { getEventRunId, shouldApplyRunEvent, shouldClearPendingPausedRunId } from './reactStoreRunOwnership.js'
import { queueTargetChangeNotice, resolveDequeuedSend } from './steeringQueueFlow.js'
import {
  createRunStreamTracker,
  endedWithoutTerminal,
  observeRunStreamEvent,
  shouldReportMissingRunProgress
} from './reactStoreRunReattach.js'
import { buildQuestionResumeOptions, sameRunQuestionMatchesEvent, sameRunQuestionMatchesTarget } from './reactStoreInteractions.js'
import {
  acknowledgeQueuedInput,
  enqueueUserInput,
  hasShownClientMessage,
  peekNextQueuedInput,
  pauseQueuedInputs,
  queueIncomingBehindPendingAndTakeNext,
  removeQueuedInput,
  reorderQueuedInput,
  resumeQueuedInputs,
  updateQueuedInputText,
} from './reactStoreQueue.js'
import { shouldActivateStartedSession } from './reactStoreSessionActivation.js'
import { adoptDraftSession } from './reactStoreSessionAdoption.js'
import {
  FOLLOWUP_DELIVERY,
  isSteerableMode,
  readFollowupPreference,
  resolveFollowupDelivery
} from '../components/followupDelivery.js'
import { restoreMapScene } from './reactStoreMapScene.js'
import { normalizeRestoredMessages } from './sessionContent.js'
import { fatalErrorDisplayText, isSilentErrorEvent } from './reactStoreErrorEvents.js'
import { mergeMapPrograms } from '../components/queryDashboard/mapProgramMerge.js'

const VALID_MODES = [...new Set([...AGENT_MODE_IDS, ...projectConfig.agentModeIds, 'graph'])]
const DEFAULT_AGENT_MODE = resolveProjectDefaultAgentMode(projectConfig, VALID_MODES)
const API_BASE_URL = (import.meta.env?.VITE_API_BASE_URL || '/api').replace(/\/$/, '')
const drawioDraftTimers = new Map()
const DRAWIO_DRAFT_DEBOUNCE_MS = 1000
// 会话状态 → 最新一轮分析的流序号：分析流返回时据此判断"仍是本轮在收尾"，
// 避免同会话上更新的分析流接管后，旧流的返回被误判为未收尾而抢先收口。
const analysisStreamSeqs = new WeakMap()

const cancelDrawioDraftSave = (boardId) => {
  const timer = drawioDraftTimers.get(boardId)
  if (timer) clearTimeout(timer)
  drawioDraftTimers.delete(boardId)
}

const scheduleDrawioDraftSave = (board) => {
  const boardId = board?.activeBoardId
  if (!boardId || !board?.currentXml) return
  cancelDrawioDraftSave(boardId)
  const xml = board.currentXml
  const timer = setTimeout(async () => {
    drawioDraftTimers.delete(boardId)
    try {
      await saveBoardDraft(boardId, xml)
    } catch (error) {
      console.warn('[drawio-board] draft autosave failed', {
        boardId,
        error: error?.message || error
      })
    }
  }, DRAWIO_DRAFT_DEBOUNCE_MS)
  drawioDraftTimers.set(boardId, timer)
}

export const isQueryVoiceOutputEnabled = () => {
  if (typeof localStorage === 'undefined') return false
  return localStorage.getItem('query-voice-output-enabled') === 'true'
}

export const extractMapProgram = (data = {}) => data?.map_program ||
  data?.metadata?.map_program ||
  data?.result?.map_program ||
  data?.result?.data?.map_program ||
  data?.result?.metadata?.map_program ||
  null

export const applyMapProgramMetadata = (targetState, data = {}) => {
  const mapProgram = extractMapProgram(data)
  if (mapProgram) {
    if (!Array.isArray(targetState.mapPrograms)) {
      targetState.mapPrograms = []
    }
    targetState.currentMapProgram = mergeMapPrograms(targetState.currentMapProgram, mapProgram)
    targetState.mapPrograms.push(mapProgram)
  }
  return targetState
}

// 辅助函数：将 content 转换为字符串（支持字符串和 content blocks 格式）
const contentToString = (content) => {
  if (content === null || content === undefined) {
    return ''
  }
  if (typeof content === 'string') {
    return content
  }
  if (Array.isArray(content)) {
    // Anthropic content blocks 格式：提取可显示文本块并拼接
    const textBlocks = content
      .filter(block => block.type === 'text' || block.type === 'thinking')
      .map(block => block.text || block.thinking || '')
    return textBlocks.length > 0 ? textBlocks.join('') : ''
  }
  if (typeof content === 'object') {
    if (content.text) return String(content.text)
    if (content.thinking) return String(content.thinking)
    if (content.message) return String(content.message)
    try {
      return JSON.stringify(content)
    } catch {
      return String(content)
    }
  }
  return String(content)
}

const createEmptyDrawioBoardState = () => ({
  activeBoardId: null,
  title: '',
  currentXml: '',
  previousXml: '',
  undoStack: [],
  redoStack: [],
  applyingHistory: false,
  versions: [],
  currentVersionId: null,
  baseVersionId: null,
  acceptedVersionId: null,
  workingVersionId: null,
  candidateVersionId: null,
  draftRevision: 0,
  draftXmlRef: null,
  selectedCells: [],
  pendingSnapshotAttachment: null,
  revision: 0,
  currentVersionSha256: null,
  syncStatus: 'idle',
  syncError: null,
  readOnly: false,
  qualityStatus: null,
  qualityReport: {},
  designSpec: {},
  themeTokens: {},
  structuralDigest: {},
  version: 0,
  dirty: false,
  updatedAt: null
})

const isDrawioBoardToolResult = (result = {}) => {
  const data = result?.data || {}
  const metadata = result?.metadata || {}
  return metadata?.generator === 'create_drawio_board' ||
    metadata.generator === 'create_drawio_board' ||
    data?.artifact_kind === 'drawio_board' ||
    data.artifact_kind === 'drawio_board'
}

const getDrawioBoardPayload = (result = {}) => {
  const data = result?.data || {}
  return data.board || data
}

const getDrawioBoardXml = (payload = {}) => {
  return payload.currentXml ||
    payload.current_xml ||
    payload.xml ||
    payload.drawio_xml ||
    payload.mxfile ||
    ''
}

const getDrawioBoardXmlRef = (payload = {}, result = {}) => {
  if (payload.xml_ref && typeof payload.xml_ref === 'object') {
    return payload.xml_ref
  }
  const artifacts = result?.refs?.artifacts
  if (Array.isArray(artifacts)) {
    return artifacts.find(item => item?.kind === 'drawio_board_xml' || item?.artifact_kind === 'drawio_board') || null
  }
  return null
}

const readDrawioBoardXmlFromRef = async (xmlRef = {}) => {
  const directUrl = xmlRef.read_url || xmlRef.url || xmlRef.download_url
  const normalizedDirectUrl = directUrl?.startsWith('/api/') && API_BASE_URL !== '/api'
    ? `${API_BASE_URL}${directUrl.slice(4)}`
    : directUrl
  const url = normalizedDirectUrl || ''
  if (!url) return ''
  const response = await authFetch(url, { cache: 'no-store' })
  if (!response.ok) {
    throw new Error(`Failed to read drawio xml ref: ${response.status}`)
  }
  return await response.text()
}

const sanitizeDrawioVersionFileName = (title = 'drawio-board') => {
  const safeTitle = String(title || 'drawio-board')
    .replace(/[\\/:*?"<>|]+/g, '_')
    .trim() || 'drawio-board'
  return safeTitle
}

const createDrawioBoardVersionRecord = ({
  board = {},
  payload = {},
  result = {},
  xml = '',
  source = 'agent'
} = {}) => {
  const versions = Array.isArray(board.versions) ? board.versions : []
  const requestedVersionNumber = Number(payload.version_number || payload.version || 0)
  const versionNumber = requestedVersionNumber > 0 ? requestedVersionNumber : versions.length + 1
  const stableId = payload.version_id ||
    payload.versionId ||
    `${payload.artifact_id || payload.board_id || board.activeBoardId || 'drawio'}_v${versionNumber}_${Date.now()}`
  const title = payload.title || payload.name || board.title || 'Draw.io Board'
  const fileName = payload.file_name ||
    payload.fileName ||
    `${sanitizeDrawioVersionFileName(title)}-v${versionNumber}.drawio`

  return {
    id: String(stableId),
    version_id: String(stableId),
    versionNumber,
    version_number: versionNumber,
    title,
    xml,
    file_name: fileName,
    file_path: payload.file_path || payload.path || `drawio_versions/${fileName}`,
    format: 'drawio',
    source,
    lifecycleStatus: payload.lifecycle_status || payload.lifecycleStatus || 'accepted',
    qualityStatus: payload.quality_status || payload.qualityStatus || 'pending',
    qualityReport: payload.quality_report || payload.qualityReport || {},
    designSpec: payload.design_spec || payload.designSpec || payload.quality_report?.design_spec || {},
    themeTokens: payload.theme_tokens || payload.themeTokens || payload.quality_report?.theme_tokens || {},
    structuralDigest: payload.structural_digest || payload.structuralDigest || payload.quality_report?.structural_digest || {},
    screenshotUrl: payload.screenshot_ref?.read_url || payload.screenshot_ref?.url || null,
    visibleInHistory: (payload.lifecycle_status || payload.lifecycleStatus || 'accepted') === 'accepted',
    downloadLabel: fileName,
    summary: result.summary || payload.summary || '',
    created_at: payload.created_at || payload.createdAt || result.timestamp || new Date().toISOString(),
    is_current: true
  }
}

const getDrawioBoardResultsFromMessage = (message = {}) => {
  if (!message || message.type !== 'tool_result') return []

  const data = message.data || {}
  const candidates = []
  if (data.result) {
    candidates.push(data.result)
  }
  if (Array.isArray(data.results)) {
    candidates.push(...data.results)
  }
  if (isDrawioBoardToolResult(data)) {
    candidates.push(data)
  }
  return candidates.filter(candidate => isDrawioBoardToolResult(candidate))
}

const findLatestDrawioBoardResultFromMessages = (messages = []) => {
  if (!Array.isArray(messages)) return null

  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const results = getDrawioBoardResultsFromMessage(messages[index])
    if (results.length > 0) {
      return results[results.length - 1]
    }
  }
  return null
}

// 辅助函数：创建空的模式状态
const createEmptyModeState = () => ({
  // 基础状态
  sessionId: null,
  // 会话的原生运行时模式（如定时任务 custom 会话），与 UI 视图模式分离
  sessionNativeMode: null,
  conversationAccess: {
    source: 'web',
    read_only_on_web: false
  },
  activeRunId: null,
  ignoredRunIds: [],
  pendingPausedRunId: null,
  workspace: null,
  pendingInteraction: null,
  backgroundDelegation: null,
  pendingHumanFeedback: null,
  humanFeedbackSubmitting: false,
  humanFeedbackError: null,
  isAnalyzing: false,
  error: null,
  isInterruption: false,

  // 对话
  messages: [],
  currentMessage: '',
  todos: [],

  // 分析状态（maxIterations: null = 无步数上限，靠后端上下文压缩续跑）
  isComplete: false,
  iterations: 0,
  maxIterations: null,

  // 增强功能
  showReflexion: false,
  reflexionCount: 0,

  // 多专家系统状态
  expertSystemEnabled: false,
  expertResults: {},
  lastExpertResults: null,
  selectedExperts: [],

  // 结果
  finalAnswer: '',
  finalAnswers: [],
  hasResults: false,
  dashboardOverview: null,
  mapPrograms: [],
  currentMapProgram: null,
  mapEvents: [],

  // 画板编辑状态（预览由统一资源目录负责）
  board: createEmptyDrawioBoardState(),

  // 结果管理系统
  results: {
    map: null,
    charts: [],
    tables: [],
    text: ''
  },

  // 原有工作流字段
  sessionRound: 0,
  interventionQueue: [],
  pendingUserInputs: [],
  pendingSteeringInputs: [],
  // 队列暂停（用户中断/响应出错）：暂停后不自动续跑，等用户点「继续」
  queuePaused: false,
  queuePauseReason: null,

  // 消息分页加载状态
  pagination: {
    hasMoreMessages: false,
    totalMessageCount: 0,
    oldestSequence: null,
    loadingMore: false
  },

  // 流式渲染状态
  streamingAnswerMessageId: null,
  _forceRenderCount: 0
})

export const useReactStore = defineStore('react', {
  state: () => {
    // 从localStorage恢复currentMode
    const savedMode = localStorage.getItem(accountStateKey(projectConfig.project.id, 'current-mode') || '__no_account__')
    const initialMode = isProjectAgentMode(savedMode, projectConfig, VALID_MODES)
      ? savedMode
      : DEFAULT_AGENT_MODE
    if (initialMode !== savedMode) {
      if (accountStateKey(projectConfig.project.id, 'current-mode')) localStorage.setItem(accountStateKey(projectConfig.project.id, 'current-mode'), initialMode)
    }

    return {
      // 当前激活的模式
      currentMode: initialMode,

      // 用户标识（跨会话持久化，用于记忆共享）
      // 默认为 null，使用模式内共享记忆（不跨模式共享）
      userIdentifier: null,

      // 所有模式的状态（按模式隔离）
      modeStates: Object.fromEntries(VALID_MODES.map(mode => [mode, createEmptyModeState()])),

      // 同一模式下的多会话状态，key 为完整 sessionId
      sessionStates: {},
      activeSessionByMode: {},

      // 工具列表（全局共享）
      availableTools: []
    }
  },

  getters: {
    // ✅ 向后兼容：当前模式的状态（核心getter）
    currentState: (state) => {
      const activeSessionId = state.activeSessionByMode[state.currentMode]
      if (activeSessionId && state.sessionStates[activeSessionId]) {
        return state.sessionStates[activeSessionId]
      }
      return state.modeStates[state.currentMode] || state.modeStates.assistant
    },

    pendingInteraction() {
      return this.currentState?.pendingInteraction || null
    },

    backgroundDelegation() {
      return this.currentState?.backgroundDelegation || null
    },

    pendingHumanFeedback() {
      return this.currentState?.pendingHumanFeedback || null
    },

    isHumanFeedbackSubmitting() {
      return this.currentState?.humanFeedbackSubmitting || false
    },

    humanFeedbackSubmitError() {
      return this.currentState?.humanFeedbackError || null
    },

    // ✅ 向后兼容：sessionId
    sessionId() {
      return this.currentState?.sessionId || null
    },

    // ✅ 向后兼容：isAnalyzing
    isAnalyzing() {
      return this.currentState?.isAnalyzing || false
    },

    // ✅ 向后兼容：messages
    messages() {
      return this.currentState?.messages || []
    },

    // ✅ 向后兼容：agentMode (返回currentMode)
    agentMode: (state) => state.currentMode,

    // ✅ 向后兼容：error
    error() {
      return this.currentState?.error || null
    },

    // ✅ 向后兼容：finalAnswer
    finalAnswer() {
      return this.currentState?.finalAnswer || ''
    },

    // ✅ 向后兼容：hasResults
    hasResults() {
      return this.currentState?.hasResults || false
    },

    // ✅ 向后兼容：lastExpertResults
    lastExpertResults() {
      return this.currentState?.lastExpertResults || null
    },

    // ✅ 向后兼容：isComplete
    isComplete() {
      return this.currentState?.isComplete || false
    },

    // ✅ 向后兼容：iterations
    iterations() {
      return this.currentState?.iterations || 0
    },

    // ✅ 向后兼容：maxIterations（null = 无上限）
    maxIterations() {
      const value = this.currentState?.maxIterations
      return value === 0 || value ? value : null
    },

    // ✅ 向后兼容：sessionRound
    sessionRound() {
      return this.currentState?.sessionRound || 0
    },

    // 新增：获取所有正在运行的模式
    runningModes: (state) => {
      const modes = new Set()
      Object.entries(state.modeStates)
        .filter(([_, modeState]) => modeState.isAnalyzing)
        .forEach(([mode]) => modes.add(mode))
      Object.values(state.sessionStates)
        .filter(sessionState => sessionState.isAnalyzing)
        .forEach(sessionState => modes.add(sessionState.mode || state.currentMode))
      return Array.from(modes)
    },

    // 新增：获取每个模式的消息数量
    modeMessageCounts: (state) => {
      const counts = {}
      for (const [mode, modeState] of Object.entries(state.modeStates)) {
        counts[mode] = modeState.messages.length
      }
      return counts
    },

    canInput() { return !this.currentState.isAnalyzing }

  },

  actions: {
    resetAccountState() {
      for (const timer of drawioDraftTimers.values()) clearTimeout(timer)
      drawioDraftTimers.clear()
      for (const state of [...Object.values(this.modeStates), ...Object.values(this.sessionStates)]) {
        this.stopQueryVoiceOutput(state)
      }
      this.$reset()
    },
    // ========== 新增：模式切换核心逻辑 ==========

    _getModeForSessionId(sessionId) {
      return this.extractModeFromSessionId(sessionId) || this.currentMode
    },

    _resolveEventMode(eventData = {}, sessionId = null) {
      const explicitMode = eventData?.mode
      if (VALID_MODES.includes(explicitMode)) {
        return explicitMode
      }

      if (sessionId && this.sessionStates[sessionId]?.mode && VALID_MODES.includes(this.sessionStates[sessionId].mode)) {
        return this.sessionStates[sessionId].mode
      }

      return this.extractModeFromSessionId(sessionId)
    },

    _ensureSessionState(sessionId, mode = null) {
      if (!sessionId) return this.currentState

      const sessionMode = mode || this._getModeForSessionId(sessionId)
      if (!this.sessionStates[sessionId]) {
        const initialState = createEmptyModeState()
        initialState.sessionId = sessionId
        initialState.mode = sessionMode
        this.sessionStates[sessionId] = initialState
      } else {
        this.sessionStates[sessionId].sessionId = sessionId
        this.sessionStates[sessionId].mode = this.sessionStates[sessionId].mode || sessionMode
      }

      return this.sessionStates[sessionId]
    },

    _activateSession(sessionId, mode = null) {
      if (!sessionId) {
        delete this.activeSessionByMode[this.currentMode]
        return this.currentState
      }

      const sessionMode = mode || this._getModeForSessionId(sessionId)
      const sessionState = this._ensureSessionState(sessionId, sessionMode)
      this.activeSessionByMode[sessionMode] = sessionId
      this.currentMode = sessionMode
      if (accountStateKey(projectConfig.project.id, 'current-mode')) localStorage.setItem(accountStateKey(projectConfig.project.id, 'current-mode'), sessionMode)
      return sessionState
    },

    // 把带会话 ID 的模式草稿收编为会话状态并回填会话指针，不切换全局 currentMode（说明见 reactStoreSessionAdoption.js）。
    _adoptDraftSession(mode) {
      return adoptDraftSession(this, mode, createEmptyModeState)
    },

    _addMessageToState(targetState, type, content, data = null, attachments = null, extraFields = {}) {
      const message = {
        id: `msg_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`,
        type,
        content,
        data,
        attachments,
        timestamp: new Date().toISOString(),
        ...extraFields
      }
      targetState.messages.push(message)
      return message.id
    },

    /**
     * 切换到指定模式
     * - 保存当前模式状态到localStorage
     * - 切换模式
     * - 恢复目标模式状态
     */
    switchMode(newMode) {
      if (!VALID_MODES.includes(newMode)) {
        console.warn('[switchMode] Invalid mode:', newMode)
        return
      }

      if (newMode === this.currentMode) {
        console.log('[switchMode] Already in mode:', newMode)
        return
      }

      console.log('[switchMode] Switching from', this.currentMode, 'to', newMode)

      if (newMode === 'assistant' && this.currentState?.workspace?.sticky) {
        const workspaceState = this.currentState
        workspaceState.mode = 'assistant'
        workspaceState.workspace = {
          ...workspaceState.workspace,
          sticky: false,
          status: 'released'
        }
        if (workspaceState.sessionId) {
          this.activeSessionByMode.assistant = workspaceState.sessionId
        }
      }

      // 1. 保存当前模式状态到 localStorage
      this._persistModeState(this.currentMode)

      // 2. 切换模式
      const oldMode = this.currentMode
      this.currentMode = newMode
      if (accountStateKey(projectConfig.project.id, 'current-mode')) localStorage.setItem(accountStateKey(projectConfig.project.id, 'current-mode'), newMode)

      // 3. 进入模式默认开启新会话；该模式有正在运行的分析时保持展示运行中的会话
      const targetSessionId = this.activeSessionByMode[newMode]
      const targetSession = targetSessionId ? this.sessionStates[targetSessionId] : null
      if (!targetSession?.isAnalyzing && !this.modeStates[newMode]?.isAnalyzing) {
        delete this.activeSessionByMode[newMode]
        Object.assign(this.modeStates[newMode], createEmptyModeState())
        // 持久化的键按账号作用域生成（与 _persistModeState 同一把钥匙），裸键删不掉旧会话
        const savedStateKey = accountStateKey(projectConfig.project.id, `mode-state-${newMode}`)
        if (savedStateKey) localStorage.removeItem(savedStateKey)
      }

      console.log('[switchMode] Mode switched successfully')
      console.log('[switchMode] Old mode running:', this.modeStates[oldMode]?.isAnalyzing)
      console.log('[switchMode] New mode running:', this.modeStates[newMode]?.isAnalyzing)
      console.log('[switchMode] ✅ Multi-mode parallel working enabled')
    },

    /**
     * 选择模式进入对话：默认开启新会话
     * - 目标模式有正在运行的分析时保持展示该会话
     * - 与当前模式相同时也重置为新会话
     */
    enterModeConversation(newMode) {
      if (!VALID_MODES.includes(newMode)) return
      if (this.currentMode !== newMode) {
        this.switchMode(newMode)
        return
      }
      const activeSessionId = this.activeSessionByMode[newMode]
      const activeSession = activeSessionId ? this.sessionStates[activeSessionId] : null
      if (!activeSession?.isAnalyzing && !this.modeStates[newMode]?.isAnalyzing) {
        this.reset()
      }
    },

    /** Activate a server-authorized persistent specialist workspace. */
    promoteToWorkspace(promotion = {}) {
      const { target_mode: targetMode, session_id: sessionId } = promotion
      if (!VALID_MODES.includes(targetMode) || !sessionId) return false

      const state = this._ensureSessionState(sessionId, targetMode)
      state.mode = targetMode
      state.workspace = {
        type: promotion.workspace_type || targetMode,
        artifactId: promotion.artifact_id || null,
        reason: promotion.reason || 'artifact_editing',
        sticky: true
      }
      this.activeSessionByMode[targetMode] = sessionId
      this.currentMode = targetMode
      if (accountStateKey(projectConfig.project.id, 'current-mode')) localStorage.setItem(accountStateKey(projectConfig.project.id, 'current-mode'), targetMode)
      this._persistModeState(targetMode)
      return true
    },

    async resolvePendingInteraction({ decision, response = null, answers = null, targetState = null } = {}) {
      // targetState：调用方指定的目标会话状态（浮窗传 assistant 状态，浮窗不切换全局模式）；
      // 缺省为全局当前状态（全页工作区行为不变）。
      const interactionState = targetState || this.currentState
      const interaction = interactionState?.pendingInteraction
      if (!interaction?.interaction_id || !interaction.session_id) return false
      const sameRun = interaction.continuation === 'same_run'
      const workItem = interactionState.workbenchWorkItem
      if (sameRun && !sameRunQuestionMatchesTarget(interaction, workItem)) {
        throw new Error('当前工作项或审核版本已变化，请返回发起提问时的工作项。')
      }
      const resolution = await resolveAgentInteraction(
        interaction.session_id,
        interaction.interaction_id,
        { decision, response, answers, ...(sameRun ? { run_id: interaction.run_id, work_item: workItem } : {}) }
      )
      if (interactionState.pendingInteraction?.interaction_id === interaction.interaction_id) {
        interactionState.pendingInteraction = null
      }
      if (sameRun) return true
      if (interaction.kind === 'structured_question') {
        if (decision === 'answer' && resolution?.resume_query) {
          await this.startAnalysis(resolution.resume_query, buildQuestionResumeOptions({
            resolution,
            interaction,
            interactionState,
            currentMode: this.currentMode,
            externalTarget: Boolean(targetState)
          }))
        }
        return true
      }
      if (decision === 'approve' && interaction.promotion) {
        const promoted = this.promoteToWorkspace({
          ...interaction.promotion,
          session_id: interaction.session_id
        })
        const pendingRequest = resolution?.pending_request || interaction.pending_request
        if (
          promoted
          && pendingRequest?.goal
          && pendingRequest.resume_after_approval !== false
        ) {
          const contextSuffix = pendingRequest.context_str
            ? `\n\n补充上下文：${pendingRequest.context_str}`
            : ''
          await this.startAnalysis(
            `${pendingRequest.goal}${contextSuffix}`,
            {
              agentMode: pendingRequest.target_mode || interaction.promotion.target_mode,
              skillIds: pendingRequest.skill_ids || [],
              synthetic: true,
              syntheticMeta: { source: 'workspace_approval_resume' },
              queuedAlreadyShown: true
            }
          )
        }
        return promoted
      }
      return true
    },

    async submitHumanFeedback(payload = {}) {
      const state = this.currentState
      const feedback = state?.pendingHumanFeedback
      if (!state?.sessionId || !feedback?.items?.length || state.humanFeedbackSubmitting) return false
      state.humanFeedbackSubmitting = true
      state.humanFeedbackError = null
      try {
        const result = await submitHumanFeedback(state.sessionId, {
          scenario: feedback.scenario || 'generic',
          learning_mode: feedback.learning_mode || state.mode || this.currentMode,
          feedback_id: feedback.feedback_id || null,
          report_input_path: feedback.report_input_path,
          source_sha256: feedback.source_sha256,
          items: payload.items || [],
          comment: payload.comment || ''
        })
        state.pendingHumanFeedback = null
        state.humanFeedbackSubmitting = false
        await this.startAnalysis(result.resume_query || '请继续生成正式报告。', {
          agentMode: state.mode || this.currentMode,
          synthetic: true,
          syntheticMeta: {
            source: 'human_feedback_resume',
            feedback_id: result.feedback_id
          },
          skipAutoFollowup: true
        })
        return result
      } catch (error) {
        state.humanFeedbackSubmitting = false
        state.humanFeedbackError = error?.message || '人工反馈提交失败'
        throw error
      }
    },

    /**
     * 保存模式状态到 localStorage
     * - 只保存最近50条消息
     * - 保存完整的模式状态
     */
    _persistModeState(mode) {
      if (!accountStateKey(projectConfig.project.id, `mode-state-${mode}`)) return
      if (!this.modeStates[mode]) return

      const activeSessionId = this.activeSessionByMode[mode]
      const modeState = activeSessionId && this.sessionStates[activeSessionId]
        ? this.sessionStates[activeSessionId]
        : this.modeStates[mode]

      // 只保存最近50条消息（避免localStorage超限）
      const messagesToSave = modeState.messages.slice(-50)

      const stateToSave = {
        sessionId: modeState.sessionId,
        sessionNativeMode: modeState.sessionNativeMode || null,
        workspace: modeState.workspace,
        pendingInteraction: modeState.pendingInteraction,
        isAnalyzing: modeState.isAnalyzing,
        error: modeState.error,
        isInterruption: modeState.isInterruption,
        messages: messagesToSave,
        currentMessage: modeState.currentMessage,
        isComplete: modeState.isComplete,
        iterations: modeState.iterations,
        maxIterations: modeState.maxIterations,
        showReflexion: modeState.showReflexion,
        reflexionCount: modeState.reflexionCount,
        expertSystemEnabled: modeState.expertSystemEnabled,
        expertResults: modeState.expertResults,
        lastExpertResults: modeState.lastExpertResults,
        selectedExperts: modeState.selectedExperts,
        finalAnswer: modeState.finalAnswer,
        finalAnswers: modeState.finalAnswers,
        hasResults: modeState.hasResults,
        dashboardOverview: modeState.dashboardOverview,
        mapPrograms: modeState.mapPrograms,
        currentMapProgram: modeState.currentMapProgram,
        board: modeState.board
          ? { ...modeState.board, pendingSnapshotAttachment: null }
          : modeState.board,
        results: modeState.results,
        sessionRound: modeState.sessionRound,
        interventionQueue: modeState.interventionQueue,
        pendingUserInputs: modeState.pendingUserInputs,
        pendingSteeringInputs: modeState.pendingSteeringInputs,
        // 暂停状态必须一起持久化：否则刷新后队列会自动开跑（用户停止的意图丢失）。
        queuePaused: modeState.queuePaused === true,
        queuePauseReason: modeState.queuePauseReason || null,
        streamingAnswerMessageId: modeState.streamingAnswerMessageId,
        _forceRenderCount: modeState._forceRenderCount
      }

      try {
        localStorage.setItem(accountStateKey(projectConfig.project.id, `mode-state-${mode}`), JSON.stringify(stateToSave))
        console.log(`[_persistModeState] Saved ${mode} state with ${messagesToSave.length} messages`)
      } catch (error) {
        console.error(`[_persistModeState] Failed to save ${mode} state:`, error)
        // localStorage超限，清空旧状态重试
        try {
          const minimalState = {
            sessionId: modeState.sessionId,
            messages: messagesToSave.slice(-10), // 只保留最后10条
            isAnalyzing: modeState.isAnalyzing
          }
          localStorage.setItem(accountStateKey(projectConfig.project.id, `mode-state-${mode}`), JSON.stringify(minimalState))
          console.log(`[_persistModeState] Saved minimal ${mode} state`)
        } catch (retryError) {
          console.error(`[_persistModeState] Failed to save minimal state:`, retryError)
        }
      }
    },

    /**
     * 从 localStorage 恢复模式状态
     */
    _restoreModeState(mode) {
      if (!accountStateKey(projectConfig.project.id, `mode-state-${mode}`)) return
      try {
        const savedStateJSON = localStorage.getItem(accountStateKey(projectConfig.project.id, `mode-state-${mode}`))
        if (!savedStateJSON) {
          console.log(`[_restoreModeState] No saved state for ${mode}`)
          return
        }

        const savedState = JSON.parse(savedStateJSON)
        savedState.isAnalyzing = false
        savedState.isInterruption = false
        savedState.streamingAnswerMessageId = null
        promoteUnappliedSteeringInputsToQueue(savedState, {
          agentMode: mode,
          queuedAlreadyShown: true
        })
        const lastMessage = savedState.messages && savedState.messages[savedState.messages.length - 1]
        if (lastMessage?.type === 'final' && !lastMessage.streaming) {
          savedState.isComplete = true
        }

        // 合并保存的状态到当前模式状态
        Object.assign(this.modeStates[mode], savedState)

        console.log(`[_restoreModeState] Restored ${mode} state with ${savedState.messages?.length || 0} messages`)
      } catch (error) {
        console.error(`[_restoreModeState] Failed to restore ${mode} state:`, error)
      }
    },

    setTodos(todos, targetState = this.currentState) {
      targetState.todos = Array.isArray(todos) ? todos : []
    },

    /**
     * 设置当前模式的消息列表（用于会话恢复）
     */
    setMessages(messages) {
      if (!Array.isArray(messages)) {
        console.warn('[setMessages] Invalid messages:', messages)
        return
      }
      this.currentState.messages = normalizeRestoredMessages(messages)
      let restoredFeedback = null
      for (const message of this.currentState.messages) {
        const feedback = message?.data?.result?.data?.human_feedback
        if (
          message?.type === 'tool_result'
          && feedback?.required
          && Array.isArray(feedback.items)
          && feedback.items.length > 0
        ) {
          restoredFeedback = {
            ...feedback,
            session_id: this.currentState.sessionId
          }
          continue
        }
        if (
          message?.type === 'user'
          && (
            message?.data?.source === 'human_feedback_resume'
            || String(message?.content || '').trimStart().startsWith('【人工反馈续跑】')
          )
        ) {
          restoredFeedback = null
        }
      }
      this.currentState.pendingHumanFeedback = restoredFeedback
      console.log(`[setMessages] Set ${messages.length} messages for mode ${this.currentMode}`)
    },

    /**
     * 从 sessionId 中提取模式
     * sessionId 格式: ${mode}_session_${timestamp}_${random}
     */
    extractModeFromSessionId(sessionId) {
      if (!sessionId || typeof sessionId !== 'string') {
        return null
      }
      const match = sessionId.match(/^([a-z]+)_session_/)
      const mode = match ? match[1] : null
      return VALID_MODES.includes(mode) ? mode : null
    },

    /**
     * 设置当前模式的 sessionId（用于会话恢复）
     */
    setSessionId(sessionId, mode = null) {
      if (!sessionId || typeof sessionId !== 'string') {
        console.warn('[setSessionId] Invalid sessionId:', sessionId)
        return
      }
      const sessionMode = VALID_MODES.includes(mode) ? mode : this._getModeForSessionId(sessionId)
      const targetState = this._activateSession(sessionId, sessionMode)
      targetState.sessionId = sessionId
      console.log(`[setSessionId] Set sessionId for mode ${this.currentMode}:`, sessionId)
      useSessionResourceStore().activateSession(sessionId)
    },

    /**
     * 设置当前模式的专家结果（用于会话恢复）
     */
    setLastExpertResults(results) {
      this.currentState.lastExpertResults = results
      console.log(`[setLastExpertResults] Set expert results for mode ${this.currentMode}`)
    },

    /**
     * 设置当前模式的完成状态（用于会话恢复）
     */
    setComplete(isComplete) {
      this.currentState.isComplete = !!isComplete
      if (isComplete) {
        this.currentState.isAnalyzing = false
        this.currentState.isInterruption = false
        this.currentState.streamingAnswerMessageId = null
      }
      console.log(`[setComplete] Set complete=${isComplete} for mode ${this.currentMode}`)
    },

    applyMapProgramMetadata(data = {}, targetState = this.currentState) {
      applyMapProgramMetadata(targetState, data)
    },

    recordMapEvent(event, targetState = this.currentState) {
      if (!event || event.type !== 'map_event') return
      if (!Array.isArray(targetState.mapEvents)) {
        targetState.mapEvents = []
      }
      targetState.mapEvents.push(event)
      if (targetState.mapEvents.length > 50) {
        targetState.mapEvents = targetState.mapEvents.slice(-50)
      }
    },

    /**
     * 批量设置会话状态（用于会话恢复）
     */
    restoreSessionState(sessionData) {
      if (!sessionData) return

      if (sessionData.session_id) {
        this.setSessionId(sessionData.session_id)
      }

      if (sessionData.conversation_history && Array.isArray(sessionData.conversation_history)) {
        this.setMessages(sessionData.conversation_history)
      }

      this.setTodos(sessionData.todos)
      restoreMapScene(this.currentState, sessionData)

      if (sessionData.last_result) {
        this.currentState.lastExpertResults = sessionData.last_result
      }

      if (sessionData.dashboardOverview) {
        this.currentState.dashboardOverview = sessionData.dashboardOverview
      }

      if (sessionData.state === 'completed') {
        this.setComplete(true)
      }

      console.log(`[restoreSessionState] Session restored for mode ${this.currentMode}`)

      // 恢复分页状态
      if (sessionData.has_more_messages !== undefined) {
        this.currentState.pagination.hasMoreMessages = sessionData.has_more_messages
        this.currentState.pagination.totalMessageCount = sessionData.total_message_count || 0
        this.currentState.pagination.oldestSequence = sessionData.oldest_sequence ?? null
      }
    },

    // ========== 消息分页加载 ==========

    /**
     * 设置分页状态
     */
    setPagination(state) {
      Object.assign(this.currentState.pagination, state)
    },

    /**
     * 前置插入更早的消息（滚动加载更多）
     */
    prependMessages(messages) {
      prependHistory(this.currentState, messages, normalizeRestoredMessages)
    },

    async loadMoreMessages(targetState = null) {
      // targetState：调用方指定的目标会话状态（浮窗传 assistant 状态）；缺省为全局当前状态。
      const state = targetState || this.currentState
      const generation = accountGeneration()
      try {
        await loadHistoryPage(state, async (...args) => {
          const { getSessionMessages } = await import('@/api/session')
          return getSessionMessages(...args)
        }, () => generation === accountGeneration(), normalizeRestoredMessages)
      } catch (error) {
        if (error.name !== 'AbortError') console.error('[loadMoreMessages]', error)
      }
    },

    // ========== 原有方法（适配多模式）==========

    // 获取专家标签
    getExpertLabel(expertType) {
      const labelMap = {
        'weather': '气象专家',
        'component': '组分专家',
        'viz': '可视化专家',
        'report': '报告专家'
      }
      return labelMap[expertType] || expertType
    },

    // 初始化
    async init() {
      try {
        // 获取可用工具
        const tools = await agentAPI.getTools()
        this.availableTools = tools.tools
        console.log('Available tools:', this.availableTools)

        // 恢复所有模式的状态
        for (const mode of VALID_MODES) {
          this._restoreModeState(mode)
        }
      } catch (error) {
        this.availableTools = []
        const currentMsgs = this.currentState.messages
        if (!currentMsgs.find(msg => msg.type === 'error' && msg.source === 'tools')) {
          this.addMessage('error', '工具列表加载失败，可稍后在顶部”工具管理”里重试。', { source: 'tools', error: error.message })
        }
        console.error('Failed to load tools:', error)
      }
    },

    // 继续会话（原有工作流逻辑）
    continueSession() {
      const current = this.currentState
      current.sessionRound = Math.max(current.sessionRound + 1, 1)
      current.isAnalyzing = false
      current.error = null
      // 保留finalAnswer，让它保持直到新答案到来
      // 保留messages，但清空本轮的可视化结果
      current.results = {
        map: null,
        charts: [],
        tables: [],
        text: ''
      }
    },

    // 创建会话ID（按模式隔离）
    createSessionId() {
      let current = this.currentState
      if (!current.sessionId) {
        const mode = this.currentMode
        const sessionId = `${mode}_session_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`
        current = this._activateSession(sessionId, mode)
        current.sessionId = sessionId
        console.log('[createSessionId] Created session for', mode, ':', current.sessionId)
      }
    },

    // 为指定模式解析（必要时创建）会话 ID：与该模式发送路径（startAnalysis）同一状态源，
    // 不切换全局 currentMode。上传附件等先于发送的动作必须挂到模式自己的会话上
    //（浮窗助手不切全局模式，全局 currentState 可能停在其他模式的会话），
    // 否则附件资源注册在 A 会话、分析请求发给 B 会话，后端按无效引用拒绝（409）。
    ensureModeSessionId(mode = null) {
      const targetMode = VALID_MODES.includes(mode) ? mode : this.currentMode
      const activeId = this.activeSessionByMode[targetMode]
      if (activeId && this.sessionStates[activeId]?.sessionId) return activeId
      const modeState = this.modeStates[targetMode]
      if (modeState?.sessionId) {
        this.activeSessionByMode[targetMode] = modeState.sessionId
        return modeState.sessionId
      }
      const sessionId = `${targetMode}_session_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`
      const sessionState = this._ensureSessionState(sessionId, targetMode)
      this.activeSessionByMode[targetMode] = sessionId
      sessionState.sessionId = sessionId
      console.log('[ensureModeSessionId] Created session for', targetMode, ':', sessionId)
      return sessionId
    },

    // 重置当前模式的会话
    reset() {
      const mode = this.currentMode
      const current = this.currentState
      const emptyState = createEmptyModeState()

      // 保留一些字段
      emptyState.maxIterations = current.maxIterations

      if (current.sessionId && current.isAnalyzing) {
        delete this.activeSessionByMode[mode]
        Object.assign(this.modeStates[mode], emptyState)
      } else if (current.sessionId) {
        delete this.sessionStates[current.sessionId]
        delete this.activeSessionByMode[mode]
        Object.assign(this.modeStates[mode], emptyState)
      } else {
        Object.assign(current, emptyState)
      }

      console.log('[reset] Reset current mode:', this.currentMode)
    },

    // 重置指定模式的会话状态，不切换全局 currentMode（浮窗新建对话使用）。
    resetModeConversation(mode) {
      if (!VALID_MODES.includes(mode)) return
      const activeId = this.activeSessionByMode[mode]
      const current = (activeId && this.sessionStates[activeId]) || this.modeStates[mode]
      const emptyState = createEmptyModeState()
      emptyState.maxIterations = current?.maxIterations
      if (activeId) {
        if (!this.sessionStates[activeId]?.isAnalyzing) delete this.sessionStates[activeId]
        delete this.activeSessionByMode[mode]
        Object.assign(this.modeStates[mode], emptyState)
      } else if (current) {
        Object.assign(current, emptyState)
      }
    },

    // 添加消息（添加到当前模式）
    addMessage(type, content, data = null, attachments = null, extraFields = {}) {
      const message = {
        id: `msg_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`,
        type, // 'user', 'agent', 'thought', 'tool_use', 'tool_result', 'start', 'error', 'final'
        content,
        data,
        attachments, // 附件信息
        timestamp: new Date().toISOString(),
        ...extraFields  // 支持额外字段（如 streaming, streamingAnswerId 等）
      }
      this.currentState.messages.push(message)
      return message.id
    },

    /**
     * 添加消息到指定模式（用于事件路由）
     */
    addMessageToMode(mode, type, content, data = null, attachments = null, extraFields = {}) {
      console.log(`[addMessageToMode] Called with mode=${mode}, type=${type}`)
      console.log(`[addMessageToMode] this.currentMode=${this.currentMode}`)
      console.log(`[addMessageToMode] Available modes:`, Object.keys(this.modeStates))

      if (!mode || !this.modeStates[mode]) {
        console.warn('[addMessageToMode] Invalid mode:', mode, ', falling back to current mode', this.currentMode)
        mode = this.currentMode
      }

      const message = {
        id: `msg_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`,
        type,
        content,
        data,
        attachments,
        timestamp: new Date().toISOString(),
        ...extraFields
      }

      console.log(`[addMessageToMode] Adding message to mode ${mode}, before push: ${this.modeStates[mode].messages.length} messages`)
      this.modeStates[mode].messages.push(message)
      console.log(`[addMessageToMode] After push: ${this.modeStates[mode].messages.length} messages`)
      console.log(`[addMessageToMode] Current mode ${this.currentMode} has ${this.currentState.messages.length} messages`)

      return message.id
    },

    _findLatestFinalMessageForCurrentTurn(modeState, content = '') {
      if (!modeState?.messages?.length) return null

      const lastUserIndex = modeState.messages.reduce((lastIndex, message, index) => {
        return message.type === 'user' ? index : lastIndex
      }, -1)

      const normalizedContent = (content || '').trim()
      let firstFinalAfterUser = null

      for (let i = modeState.messages.length - 1; i > lastUserIndex; i--) {
        const message = modeState.messages[i]
        if (message.type !== 'final') continue

        // 记录第一个final消息（最接近用户消息的）
        if (!firstFinalAfterUser) {
          firstFinalAfterUser = message
        }

        const existingContent = (message.content || '').trim()
        if (
          message.streaming ||
          !normalizedContent ||
          existingContent === normalizedContent ||
          normalizedContent.startsWith(existingContent) ||
          existingContent.startsWith(normalizedContent)
        ) {
          return message
        }
      }

      // 【修复】如果没有找到匹配的消息，但存在第一个final消息，
      // 且它与用户消息之间没有其他final消息，则复用它（避免重复创建）
      // 这处理了streaming标记被移除但消息确实存在的情况
      if (firstFinalAfterUser && normalizedContent) {
        const existingContent = (firstFinalAfterUser.content || '').trim()
        // 如果内容相似（其中一个包含另一个），则复用
        if (normalizedContent.includes(existingContent) || existingContent.includes(normalizedContent)) {
          console.log('[_findLatestFinalMessageForCurrentTurn] 复用第一个final消息（内容相似）')
          return firstFinalAfterUser
        }
      }

      return null
    },

    _mergeFinalMessage(message, content, data = {}) {
      if (!message) return
      // 【根本原因修复】创建新对象而不是修改现有对象，确保 Vue 3 响应式系统能检测到变化
      // 直接修改对象属性在某些情况下不会触发响应式更新
      const updatedMessage = {
        ...message,
        content: content == null ? message.content : contentToString(content),
        streaming: false,
        renderVersion: (message.renderVersion || 0) + 1,
        data: {
          ...(message.data || {}),
          ...data
        }
      }
      // 将所有属性复制回原对象，保持引用不变（因为其他地方可能持有这个引用）
      Object.assign(message, updatedMessage)
    },

    /**
     * 【新增】为final消息记录回复用时统计（复制到data中供UI展示）
     * 使用前端时钟计算，避免后端naive时间戳与前端UTC时间戳混用导致时区误差
     * first_response_ms：从用户输入到开始回答的耗时。流式路径下final消息创建于
     * 首个回答块到达时刻（message.timestamp即首响时刻），非流式路径下等于总耗时
     */
    _stampResponseTiming(modeState, message) {
      if (!modeState?.messages || !message) return
      const index = modeState.messages.indexOf(message)
      if (index === -1) return

      let startTimestamp = null
      for (let i = index - 1; i >= 0; i--) {
        if (modeState.messages[i].type === 'user') {
          startTimestamp = modeState.messages[i].timestamp
          break
        }
      }

      const completedAt = new Date().toISOString()
      const nextData = {
        ...(message.data || {}),
        completed_at: completedAt
      }

      if (startTimestamp) {
        const start = Date.parse(startTimestamp)
        const end = Date.parse(completedAt)
        if (Number.isFinite(start) && Number.isFinite(end) && end >= start) {
          nextData.response_duration_ms = end - start
          const firstTokenAt = Date.parse(message.timestamp)
          if (Number.isFinite(firstTokenAt) && firstTokenAt >= start) {
            nextData.first_response_ms = firstTokenAt - start
          }
        }
      }

      message.data = nextData
    },

    _convertStreamingAnswerToThoughtIfToolPlanning(modeState) {
      convertStreamingAnswerToThoughtIfToolPlanning(modeState, contentToString)
    },

    prepareQueryVoiceOutput(mode, targetState = this.currentState) {
      if (targetState.queryVoicePlayback?.queue) {
        targetState.queryVoicePlayback.queue.stop()
      }
      targetState.queryVoicePlayback = null
      if (mode !== 'query' || !isQueryVoiceOutputEnabled()) return
      if (typeof Audio === 'undefined' || typeof URL === 'undefined') return

      targetState.queryVoicePlayback = {
        streamed: false,
        queue: createQueryVoicePlaybackQueue({
          voice: typeof localStorage !== 'undefined'
            ? localStorage.getItem('query-voice-output-voice') || '冰糖'
            : '冰糖',
          stylePrompt: '用专业、清晰、平稳的语气播报空气质量分析结果。'
        })
      }
    },

    stopQueryVoiceOutput(targetState = this.currentState) {
      if (targetState?.queryVoicePlayback?.queue) {
        targetState.queryVoicePlayback.queue.stop()
      }
      if (targetState) {
        targetState.queryVoicePlayback = null
      }
    },

    queueQueryVoiceOutputChunk(chunk, mode, targetState = this.currentState) {
      const text = contentToString(chunk || '')
      if (mode !== 'query' || !text || !isQueryVoiceOutputEnabled()) return
      if (!targetState.queryVoicePlayback?.queue) {
        this.prepareQueryVoiceOutput(mode, targetState)
      }
      if (!targetState.queryVoicePlayback?.queue) return

      targetState.queryVoicePlayback.streamed = true
      targetState.queryVoicePlayback.queue.pushChunk(text)
    },

    finishQueryVoiceOutput(finalText, mode, targetState = this.currentState) {
      if (mode !== 'query' || !isQueryVoiceOutputEnabled()) return
      if (!targetState.queryVoicePlayback?.queue) {
        this.prepareQueryVoiceOutput(mode, targetState)
      }
      const playback = targetState.queryVoicePlayback
      if (!playback?.queue) return

      const fallbackText = contentToString(finalText || '').trim()
      if (!playback.streamed && fallbackText) {
        playback.queue.pushChunk(fallbackText)
      }
      playback.queue.finish()
    },

    /**
     * 获取事件的目标模式状态
     */
    getEventTargetState(eventData) {
      const sessionId = eventData?.session_id
      const eventMode = this._resolveEventMode(eventData, sessionId)
      if (sessionId) {
        return this._ensureSessionState(sessionId, eventMode)
      }

      if (!eventMode) {
        // 无法从事件或 sessionId 提取模式，使用当前模式
        return this.currentState
      }

      if (!this.modeStates[eventMode]) {
        console.warn('[getEventTargetState] Invalid mode:', eventMode)
        return this.currentState
      }

      return this.modeStates[eventMode]
    },

    // 处理ReAct事件（根据sessionId路由到正确的模式）
    handleEvent(event, streamState = null) {
      console.log('[handleEvent] ========================================')
      console.log('[handleEvent] Received event:', event.type)
      console.log('[handleEvent] event.data:', event.data)
      console.log('[handleEvent] event.data?.session_id:', event.data?.session_id)
      console.log('[handleEvent] this.currentMode:', this.currentMode)

      const { type, data } = event

      // 确定目标模式
      // 【修复】完全基于session_id路由，支持真正的多模式并行任务
      const sessionId = data?.session_id || event?.session_id
      console.log('[handleEvent] sessionId:', sessionId)

      if (type === 'resources_changed') {
        const resourceStore = useSessionResourceStore()
        if (sessionId && this.currentState?.sessionId === sessionId) {
          resourceStore.activateSession(sessionId)
        }
        void applyResourceStreamEvent(resourceStore, event)
        return
      }

      const eventMode = this._resolveEventMode(data, sessionId)
      console.log('[handleEvent] Extracted eventMode:', eventMode)

      // 【关键修复】路由逻辑：
      // 1. 优先使用事件中的 mode
      // 2. 再使用已知 session 状态或 session_id 前缀
      // 3. 否则使用 currentMode 作为默认值
      const targetMode = eventMode || this.currentMode
      console.log('[handleEvent] targetMode:', targetMode)

      // 【调试】并行任务状态
      if (eventMode && eventMode !== this.currentMode) {
        console.log(`[handleEvent] ✅ PARALLEL TASK: routing to ${eventMode} (current: ${this.currentMode}, type: ${type})`)
        console.log(`[handleEvent] Current mode state:`, {
          mode: this.currentMode,
          isAnalyzing: this.currentState.isAnalyzing,
          messageCount: this.currentState.messages.length
        })
        console.log(`[handleEvent] Target mode state:`, {
          mode: eventMode,
          isAnalyzing: this.modeStates[eventMode]?.isAnalyzing,
          messageCount: this.modeStates[eventMode]?.messages?.length
        })
      }

      // A plan frame must belong to an existing session and its live run.
      if (type === 'todo_update') {
        const state = this.sessionStates[sessionId]
        if (data?.session_id && data.run_id && Array.isArray(data.todos) && state?.isAnalyzing &&
            (!streamState || streamState === state) && shouldApplyRunEvent(state, event)) {
          this.setTodos(data.todos, state)
        }
        return
      }

      const targetState = sessionId
        ? this._ensureSessionState(sessionId, targetMode)
        : (this.modeStates[targetMode] || this.currentState)
      if (shouldActivateStartedSession(type, sessionId, targetMode, this.currentMode, this.currentState.sessionId)) {
        this._activateSession(sessionId, targetMode)
      }
      console.log('[handleEvent] targetState:', targetState)
      console.log('[handleEvent] targetState.messages.length:', targetState?.messages?.length)

      if (!shouldApplyRunEvent(targetState, event)) {
        console.warn('[handleEvent] Ignoring stale run event', {
          eventRunId: getEventRunId(event),
          activeRunId: targetState.activeRunId,
          sessionId,
          type
        })
        return
      }

      // 如果事件属于非当前模式，记录日志
      if (eventMode && eventMode !== this.currentMode) {
        console.log(`[handleEvent] ⚠️ ROUTING event to mode ${eventMode} (current: ${this.currentMode}, type: ${type})`)
      }

      // 创建局部的 addMessage 函数，自动路由到正确的模式
      const addMessage = (msgType, msgContent, msgData = null, msgAttachments = null, msgExtraFields = {}) => {
        // 【修复】使用 contentToString 统一处理各种content格式（字符串、数组等）
        const contentStr = contentToString(msgContent)

        const preview = contentStr.substring(0, 50)
        console.log(`[handleEvent] addMessage called: mode=${targetMode}, type=${msgType}, content=${preview}...`)
        const msgId = this._addMessageToState(targetState, msgType, contentStr, msgData, msgAttachments, msgExtraFields)
        console.log(`[handleEvent] Message added to ${targetMode}/${targetState.sessionId || 'draft'}, total messages: ${targetState.messages?.length}`)
        return msgId
      }

      const terminalContent = () => {
        const content = data?.response ?? data?.answer
        return content == null ? undefined : contentToString(content)
      }
      const updateTerminalAnswer = (content, metadata, reuseExisting = false) => {
        const message = targetState.streamingAnswerMessageId
          ? targetState.messages.find(m => m.id === targetState.streamingAnswerMessageId)
          : reuseExisting ? this._findLatestFinalMessageForCurrentTurn(targetState, content) : null
        if (message) {
          this._mergeFinalMessage(message, content, metadata)
          this._stampResponseTiming(targetState, message)
          targetState.finalAnswer = message.content
        } else if (content) {
          const id = addMessage('final', content, metadata, null, { streaming: false })
          this._stampResponseTiming(targetState, targetState.messages.find(m => m.id === id))
          targetState.finalAnswer = content
        } else if (content !== undefined) {
          targetState.finalAnswer = content
        }
      }

      if (['complete', 'incomplete', 'interrupted', 'fatal_error'].includes(type) &&
          targetState.pendingInteraction?.continuation === 'same_run' &&
          targetState.pendingInteraction.run_id === getEventRunId(event)) {
        targetState.pendingInteraction = null
      }

      switch (type) {
        case 'workspace_promoted': {
          this.promoteToWorkspace(data || {})
          break
        }
        case 'interaction_required': {
          targetState.pendingInteraction = data || null
          break
        }
        case 'interaction_resolved': {
          if (!sameRunQuestionMatchesEvent(targetState.pendingInteraction, data)) break
          targetState.pendingInteraction = null
          if (data.status === 'expired') addMessage('error', '等待答复已超时。', data)
          break
        }
        case 'delegation_status': {
          // 后台委派状态卡：running（等待期可见）/ completed（结果已回灌）
          targetState.backgroundDelegation = {
            phase: data?.phase === 'completed' ? 'completed' : 'running',
            runs: Array.isArray(data?.runs) ? data.runs : [],
            stillRunning: Number(data?.still_running) || 0
          }
          break
        }
        case 'start': {
          // 分析开始
          const runId = getEventRunId(event)
          if (runId) {
            targetState.activeRunId = runId
            if (targetState.pendingPausedRunId && targetState.pendingPausedRunId !== runId) {
              targetState.pendingPausedRunId = null
            }
          }
          addMessage('start', `开始分析: ${data?.query || ''}`)
          if (data?.session_id) {
            targetState.sessionId = data.session_id
            if (targetState === this.currentState) {
              useSessionResourceStore().activateSession(data.session_id)
            }
          }
          targetState.iterations = 0
          break
        }

        case 'thought': {
          // LLM思考（完成事件）
          const thoughtContent = data?.thought || '思考中...'
          addMessage('thought', thoughtContent, {
            iteration: data?.iteration,
            timestamp: data?.timestamp
          })

          // 检测Reflexion
          if (data?.thought && data.thought.includes('[Reflexion 反思]')) {
            targetState.showReflexion = true
            targetState.reflexionCount++
          }
          break
        }

        case 'thinking_delta': {
          // ✅ Thinking 流式更新
          const chunk = data?.chunk || ''
          const isComplete = data?.is_complete || false

          if (chunk) {
            // 如果是第一个块，创建新消息
            if (!targetState.streamingThinkingMessageId) {
              targetState.streamingThinkingMessageId = addMessage('thought', '', {
                timestamp: data?.timestamp
              }, null, { streaming: true })
            }

            // 找到消息并追加内容
            const msg = targetState.messages.find(m => m.id === targetState.streamingThinkingMessageId)
            if (msg) {
              msg.content += chunk
            }
          }

          // 如果是完成标记，清除 streaming 标记
          if (isComplete && targetState.streamingThinkingMessageId) {
            const msg = targetState.messages.find(m => m.id === targetState.streamingThinkingMessageId)
            if (msg) {
              msg.streaming = false
            }
            targetState.streamingThinkingMessageId = null
          }
          break
        }

        case 'tool_use': {
          // ✅ V3: Anthropic tool_use 事件
          this._convertStreamingAnswerToThoughtIfToolPlanning(targetState)

          const toolUseData = data || {}
          const toolName = toolUseData.tool_name || 'unknown'
          const toolUseId = toolUseData.tool_use_id
          const toolInput = toolUseData.input || {}

          // 格式化工具调用信息
          let toolUseContent = `Tool Use: ${toolName}`
          if (toolUseId) {
            toolUseContent += ` (ID: ${toolUseId.substring(0, 8)}...)`
          }

          // 添加工具调用消息
          addMessage('tool_use', toolUseContent, {
            tool_use_id: toolUseId,
            tool_name: toolName,
            input: toolInput,
            iteration: toolUseData.iteration,
            timestamp: toolUseData.timestamp
          })
          break
        }

        case 'tool_result': {
          // ✅ V3: Anthropic tool_result 事件
          this._convertStreamingAnswerToThoughtIfToolPlanning(targetState)
          this.applyMapProgramMetadata(data, targetState)

          const toolResultData = data || {}
          const resultToolUseId = toolResultData.tool_use_id
          const result = toolResultData.result || {}
          const isError = toolResultData.is_error || false

          const humanFeedback = result?.data?.human_feedback
          if (humanFeedback?.required && Array.isArray(humanFeedback.items) && humanFeedback.items.length > 0) {
            targetState.pendingHumanFeedback = {
              ...humanFeedback,
              session_id: targetState.sessionId || data?.session_id,
              report_input_path: humanFeedback.report_input_path || result?.data?.report_input_path || null
            }
            targetState.humanFeedbackError = null
          }

          // 格式化工具结果信息
          let toolResultContent = isError ? 'Tool Error' : 'Tool Result'
          if (resultToolUseId) {
            toolResultContent += ` (ID: ${resultToolUseId.substring(0, 8)}...)`
          }

          // 如果有summary，使用它
          if (result.summary) {
            toolResultContent += `: ${result.summary}`
          }

          // 添加工具结果消息
          addMessage('tool_result', toolResultContent, {
            tool_use_id: resultToolUseId,
            tool_name: toolResultData.tool_name,
            result: result,
            is_error: isError,
            iteration: toolResultData.iteration,
            timestamp: toolResultData.timestamp
          })

          const appliedDrawioBoard = this.applyDrawioBoardToolResult(result, targetState)
          if (!appliedDrawioBoard) {
            this.applyDrawioBoardToolResultFromRef(result, targetState).catch(error => {
              console.warn('[drawio-board] failed to apply streamed board result', {
                error: error?.message || error
              })
            })
          }

          break
        }

        case 'streaming_text': {
          // ✅ 真正的流式文本输出
          const chunk = data?.chunk || ''
          const isComplete = data?.is_complete || false

          // 调试日志已关闭（避免刷屏）
          // if (!this._streamDebug) {
          //   this._streamDebug = { startTime: Date.now(), chunkCount: 0 }
          // }
          // this._streamDebug.chunkCount++
          // const elapsed = Date.now() - this._streamDebug.startTime
          // console.log(`[streaming_text] Chunk #${this._streamDebug.chunkCount}, ${elapsed}ms, length: ${chunk.length}`)

          if (chunk) {
            // 【关键修复】如果是第一个块，创建新消息
            if (!targetState.streamingAnswerMessageId) {
              targetState.streamingAnswerMessageId = addMessage('final', '', {
                timestamp: data?.timestamp
              }, null, { streaming: true })
            }

            // 【关键修复】找到消息并直接追加内容（使用targetState而不是currentState）
            const msg = targetState.messages.find(m => m.id === targetState.streamingAnswerMessageId)
            if (msg) {
              msg.content += chunk
              // 同步更新 finalAnswer
              targetState.finalAnswer += chunk
            }
            this.queueQueryVoiceOutputChunk(chunk, targetMode, targetState)
          }

          // 如果是最后一块，清除标志并移除 streaming 标记
          if (isComplete) {
            // 调试日志已关闭（避免刷屏）
            // const totalTime = Date.now() - this._streamDebug.startTime
            // console.log(`[streaming_text] 完成！共 ${this._streamDebug.chunkCount} 个 chunks，总耗时 ${totalTime}ms`)
            // this._streamDebug = null

            // ✅ 移除去重逻辑（基于内容长度的判断不准确）
            // 理由：
            // 1. 少于200字的最终答案会被误删（严重问题）
            // 2. 超过200字的中间说明不会被删除（漏删）
            // 3. 保留中间说明不是大问题（用户看到 LLM 的思考过程也挺好）
            // 4. 如果真的需要区分，应该在后端层面解决（添加 text_type 字段）

            if (targetState.streamingAnswerMessageId) {
              const msg = targetState.messages.find(m => m.id === targetState.streamingAnswerMessageId)
              if (msg) {
                msg.streaming = false
                msg.renderVersion = (msg.renderVersion || 0) + 1
                // 【新增】记录回复用时统计
                this._stampResponseTiming(targetState, msg)
                // 强制触发响应式更新，确保流式完成后重新渲染
                targetState._forceRenderCount++
              }
              // 【修复】不要在这里清除 streamingAnswerMessageId，
              // 让 complete 事件来处理，这样可以找到流式创建的消息并更新它
              // targetState.streamingAnswerMessageId = null  // ← 删除这行
            }

            // ❌ 移除前端自动保存（避免与后端保存冲突）
            // 后端 react_agent.py 已经在分析完成时保存会话（line 498）
            // 前端如果再保存会导致消息重复（删除旧消息 → 插入新消息 → 两次保存 = 两份数据）
            // 保留注释说明为什么这里不保存
            /*
            if (targetState.sessionId && targetState.messages.length > 0) {
              console.log('[autoSave] AI回复完成，自动保存会话')
              autoSaveSession(targetState.sessionId, targetState.messages, 'active').catch(err => {
                console.warn('[autoSave] 自动保存失败:', err)
              })
            }
            */
          }
          break
        }

        case 'answer_delta': {
          // ✅ 知识问答流式输出（兼容独立路由）
          const delta = data?.delta || ''
          if (delta) {
            // 如果是第一个块，创建新消息
            if (!targetState.streamingAnswerMessageId) {
              targetState.streamingAnswerMessageId = addMessage('final', '', {
                timestamp: data?.timestamp,
                session_id: data?.session_id
              }, null, { streaming: true })
            }

            // 找到消息并追加内容
            const msg = targetState.messages.find(m => m.id === targetState.streamingAnswerMessageId)
            if (msg) {
              msg.content += delta
              // 同步更新 finalAnswer
              targetState.finalAnswer += delta
            }
          }
          break
        }

        case 'complete': {
          // 分析完成
          console.log('[event:complete] ========== 收到complete事件 ==========')
          console.log('[event:complete] 数据:', JSON.stringify(data, null, 2))
          console.log('[event:complete] has answer:', !!data?.answer)
          console.log('[event:complete] answer value:', data?.answer)
          console.log('[event:complete] has response:', !!data?.response)
          console.log('[event:complete] response value:', data?.response)
          console.log('[event:complete] has expert_results:', !!data?.expert_results)

          // 【修复】使用targetState而不是currentState，确保状态更新到正确的模式
          targetState.isAnalyzing = false
          if (targetMode === 'board' && targetState.board) targetState.board.readOnly = false
          targetState.isInterruption = false
          targetState.isComplete = true
          this.applyMapProgramMetadata(data, targetState)
          targetState.iterations = data?.iterations || targetState.iterations
          const finalContent = terminalContent()
          targetState.hasResults = true
          updateTerminalAnswer(finalContent, {
            iterations: data?.iterations,
            session_id: data?.session_id,
            timestamp: data?.timestamp,
            expert_results: data?.expert_results || null,
            sources: data?.sources || null
          }, true)
          targetState.finalAnswers.push({
            run: targetState.sessionRound,
            content: finalContent ?? (targetState.finalAnswer || '分析完成'),
            timestamp: new Date().toISOString()
          })

          // 【关键修复】处理多专家系统的最终结果
          if (data?.expert_results) {
            // 【重要】同时存储完整的专家结果供前端使用
            targetState.lastExpertResults = {
              expert_results: data.expert_results
            }
            console.log('[event:complete] lastExpertResults已设置')
          }

          // ✅ 处理sources字段（知识问答工作流返回的检索文档）
          if (data?.sources && Array.isArray(data.sources) && data.sources.length > 0) {
            console.log('[event:complete] 保存sources到最后消息，count:', data.sources.length)
            // 保存到当前消息的 sources 字段，供知识溯源标签使用
            if (targetState.messages.length > 0) {
              const lastMsg = targetState.messages[targetState.messages.length - 1]
              // 确保data对象存在
              if (!lastMsg.data) {
                lastMsg.data = {}
              }
              // 保存到data.sources（优先）和msg.sources（兼容）
              lastMsg.data.sources = data.sources
              lastMsg.sources = data.sources
              targetState.messages = [...targetState.messages]
              console.log('[event:complete] sources已保存到lastMsg.data.sources和lastMsg.sources')
            }
          } else {
            console.log('[event:complete] 没有sources字段或为空')
          }

          this.finishQueryVoiceOutput(finalContent || targetState.finalAnswer, targetMode, targetState)

          // 流式最终答案结束，重置状态
          targetState.streamingAnswerMessageId = null
          targetState.activeRunId = null
          promoteUnappliedSteeringInputsToQueue(targetState, {
            agentMode: targetMode,
            queuedAlreadyShown: true,
            timestamp: data?.timestamp || new Date().toISOString()
          })
          this._persistModeState(targetMode)
          break
        }

        case 'incomplete': {
          // 未完成（达到最大迭代）
          targetState.isAnalyzing = false
          if (targetMode === 'board' && targetState.board) targetState.board.readOnly = false
          targetState.isComplete = true
          targetState.iterations = data?.iterations || targetState.iterations
          const finalContent = terminalContent()
          updateTerminalAnswer(finalContent, {
            iterations: data?.iterations,
            reason: data?.reason,
            timestamp: data?.timestamp,
            expert_results: data?.expert_results || null
          })
          if (finalContent === undefined && !targetState.finalAnswer) targetState.finalAnswer = '分析未完成'
          targetState.finalAnswers.push({
            run: targetState.sessionRound,
            content: targetState.finalAnswer,
            timestamp: new Date().toISOString()
          })

          // 处理多专家系统的最终结果（即使未完成也可能有部分结果）
          if (data?.expert_results) {
            console.log('[incomplete] 处理多专家系统最终结果:', data.expert_results)
            // 【重要】同时存储完整的专家结果供前端使用
            targetState.lastExpertResults = {
              expert_results: data.expert_results
            }
          }

          // 流式最终答案结束，重置状态
          targetState.streamingAnswerMessageId = null
          targetState.activeRunId = null
          promoteUnappliedSteeringInputsToQueue(targetState, {
            agentMode: targetMode,
            queuedAlreadyShown: true,
            timestamp: data?.timestamp || new Date().toISOString()
          })
          this._persistModeState(targetMode)
          break
        }

        case 'error': {
          // 迭代错误
          if (isSilentErrorEvent(data)) {
            // 可自动重试的瞬时故障（网关 504/过载/超时）：只留服务端日志，不打扰用户
            console.warn('[handleEvent] silent error event:', data?.error || data?.error_type)
            break
          }
          addMessage('error', `错误: ${data?.error || '未知错误'}`, data)
          if (targetState.pendingUserInputs?.length) {
            pauseQueuedInputs(targetState, 'error')
            this._persistModeState(targetMode)
          }
          break
        }

        case 'interrupted': {
          targetState.isAnalyzing = false
          if (targetMode === 'board' && targetState.board) targetState.board.readOnly = false
          targetState.isComplete = false
          targetState.error = null
          targetState.isInterruption = true
          updateTerminalAnswer(terminalContent(), { reason: data?.reason, timestamp: data?.timestamp })
          targetState.streamingAnswerMessageId = null
          targetState.streamingThinkingMessageId = null
          targetState.activeRunId = null
          promoteUnappliedSteeringInputsToQueue(targetState, {
            agentMode: targetMode,
            queuedAlreadyShown: true,
            timestamp: data?.timestamp || new Date().toISOString()
          })
          // 用户主动中断：队列暂停等用户确认，不自动连发下一轮（ZCode 同语义）。
          if (targetState.pendingUserInputs?.length) {
            pauseQueuedInputs(targetState, 'stopped')
          }
          this._persistModeState(targetMode)
          break
        }

        case 'steering_deferred': {
          // 运行在应用补充输入前已终止：后端把残留引导输入退回，转成普通排队项。
          const deferredInputs = Array.isArray(data?.inputs) ? data.inputs : []
          let promoted = 0
          for (const item of deferredInputs) {
            const inputId = String(item?.input_id || '')
            const message = String(item?.message || '').trim()
            if (!message) continue
            // 恢复路径同样保留提交时的目标与模式：按 input_id 找回原快照，
            // 不能回落 assistant/null，否则跨模式发送且目标校验失效。
            const pending = (targetState.pendingSteeringInputs || [])
              .find(entry => entry?.id === inputId)
            const queued = fallbackSteeringInputToQueue(
              targetState,
              message,
              inputId || `deferred_${Date.now()}`,
              undefined,
              {
                agentMode: pending?.agentMode || targetState.mode || targetMode,
                // 本地快照找不到（跨状态对象/断线/丢失 input_id）时，
                // 用后端随 deferred 事件回传的提交时目标。
                workItem: pending?.workItem || item?.work_item || null
              }
            )
            if (queued) promoted += 1
          }
          // 兜底：未带 input_id 的历史残留（如断线期间错过的 steering_applied）
          promoteUnappliedSteeringInputsToQueue(targetState, {
            agentMode: targetMode,
            queuedAlreadyShown: true,
            timestamp: data?.timestamp || new Date().toISOString()
          })
          console.log('[event:steering_deferred] 引导输入已退回排队', {
            count: deferredInputs.length,
            promoted
          })
          this._persistModeState(targetMode)
          break
        }

        case 'fatal_error': {
          // 致命错误
          targetState.isAnalyzing = false
          if (targetMode === 'board' && targetState.board) targetState.board.readOnly = false
          // 后端对可重试类故障（504/过载/超时）给出友好文案，技术细节只进日志
          targetState.error = fatalErrorDisplayText(data)
          updateTerminalAnswer(terminalContent(), { timestamp: data?.timestamp })
          addMessage('error', `致命错误: ${targetState.error}`, data)
          targetState.streamingAnswerMessageId = null
          targetState.activeRunId = null
          // 暂停屏障失败已经报错给用户：对旧 run 的等待契约至此履行完毕，
          // 保留 pendingPausedRunId 只会让后续每条消息重复撞上同一道屏障。
          if (shouldClearPendingPausedRunId(data)) {
            targetState.pendingPausedRunId = null
          }
          promoteUnappliedSteeringInputsToQueue(targetState, {
            agentMode: targetMode,
            queuedAlreadyShown: true,
            timestamp: data?.timestamp || new Date().toISOString()
          })
          // 致命错误后队列同样暂停，避免故障态连发。
          if (targetState.pendingUserInputs?.length) {
            pauseQueuedInputs(targetState, 'error')
          }
          this._persistModeState(targetMode)
          break
        }

        case 'pipeline_started': {
          // 流水线开始事件
          addMessage('start', `开始多专家分析: ${data?.query || ''}`)
          break
        }

        case 'query_parsed': {
          // 查询解析完成事件
          addMessage('tool_result', `查询解析完成 - 地点: ${data?.location || '未知'} | 分析类型: ${data?.analysis_type || '未知'}`, {
            query_parsed: data
          })
          break
        }

        case 'experts_selected': {
          // 专家选择完成事件
          const experts = data?.selected_experts || []
          addMessage('tool_result', `已选择 ${experts.length} 个专家: ${experts.map(e => this.getExpertLabel(e)).join('、')}`, {
            selected_experts: experts
          })
          break
        }

        case 'expert_group_started': {
          // 专家组开始事件
          addMessage('tool_use', `启动专家组: ${data?.group?.map(e => this.getExpertLabel(e)).join('、')}`, {
            group: data?.group
          })
          break
        }

        case 'expert_started': {
          // 单个专家开始事件
          const expertName = this.getExpertLabel(data?.expert_type)
          addMessage('tool_use', `执行【${expertName}】专家任务 (工具数: ${data?.tool_count || 0})`, {
            expert_type: data?.expert_type,
            task_id: data?.task_id
          })
          break
        }

        case 'expert_completed': {
          // 专家完成事件
          const completedExpertName = this.getExpertLabel(data?.expert_type)
          addMessage('tool_result', `【${completedExpertName}】专家完成 - 状态: ${data?.status} | 数据文件: ${(data?.file_paths || []).length}个`, {
            expert_type: data?.expert_type,
            status: data?.status,
            file_paths: data?.file_paths
          })
          break
        }

        case 'expert_group_completed': {
          // 专家组完成事件
          addMessage('tool_result', `专家组执行完成: ${Object.entries(data?.results || {}).map(([k, v]) => `${this.getExpertLabel(k)}(${v})`).join('、')}`, {
            group_results: data?.results
          })
          break
        }

        case 'expert_result': {
          // 多专家系统结果事件
          console.log('[event:expert_result] ========== 收到expert_result事件 ==========')
          console.log('[event:expert_result] 完整数据:', JSON.stringify(data, null, 2))

          // 【关键修改】在主对话框中显示专家结果
          if (data && data.expert_results) {
            console.log('[event:expert_result] expert_results keys:', Object.keys(data.expert_results))

            const expertResultsText = Object.keys(data.expert_results)
              .map(expertType => {
                const expertData = data.expert_results[expertType]
                const status = expertData.status || 'unknown'
                const toolCount = expertData.tool_results?.length || 0
                const summary = expertData.analysis?.summary || '无摘要'
                const expertName = this.getExpertLabel(expertType)

                return `【${expertName}】状态: ${status} | 执行工具: ${toolCount}个\n摘要: ${summary.substring(0, 150)}...`
              })
              .join('\n\n')

            // 添加到主对话框显示
            addMessage('tool_result', `多专家系统阶段性结果:\n\n${expertResultsText}`, {
              expert_results: data.expert_results,
              is_expert_result: true
            })

            // 【重要】确保lastExpertResults具有正确的结构
            targetState.lastExpertResults = {
              expert_results: data.expert_results
            }
            console.log('[event:expert_result] lastExpertResults已设置')
          } else {
            // 如果没有expert_results字段，直接存储data
            console.log('[event:expert_result] 无expert_results，直接存储data')
            targetState.lastExpertResults = data
          }
          break
        }

        case 'pipeline_error': {
          // 流水线错误事件
          addMessage('error', `多专家系统错误: ${data?.error || '未知错误'}`, data)
          break
        }

        case 'expert_error': {
          // 专家错误事件
          const errorExpertName = this.getExpertLabel(data?.expert_type)
          addMessage('error', `【${errorExpertName}】专家执行失败: ${data?.error || '未知错误'}`, data)
          break
        }


        case 'message_start': {
          // 原生 Anthropic 事件：消息开始（可扩展为 token 监控）
          console.log('[event:message_start] Anthropic 消息开始', data?.usage)
          break
        }

        case 'context_usage': {
          // 最近一次 LLM 调用的上下文占用快照（覆盖式更新，供输入框指示器展示）
          const contextTokens = Number(data?.context_tokens) || 0
          const contextWindow = Number(data?.context_window) || 0
          if (contextTokens > 0 && contextWindow > 0) {
            targetState.contextUsage = {
              contextTokens,
              contextWindow,
              model: data?.model || null,
              compactThresholdTokens: Number(data?.compact_threshold_tokens) || null,
              cacheHitRate: Number(data?.cache_hit_rate) || null,
              breakdown: data?.breakdown || null,
              estimated: data?.estimated === true,
              updatedAt: data?.timestamp || new Date().toISOString()
            }
          }
          break
        }

        case 'message_delta': {
          // 原生 Anthropic 事件：消息增量（含 stop_reason 和 usage）
          console.log('[event:message_delta] Anthropic 消息增量', {
            stop_reason: data?.stop_reason,
            usage: data?.usage
          })
          break
        }

        case 'message_stop': {
          // 原生 Anthropic 事件：消息结束
          console.log('[event:message_stop] Anthropic 消息结束')
          break
        }

        case 'steering_rejected': {
          // 排队项提交时的目标已失效：不注入当前轮，提示用户核对后重发。
          const rejectedInputs = Array.isArray(data?.inputs) ? data.inputs : []
          const rejectedCount = rejectPendingSteeringInputs(
            targetState,
            rejectedInputs,
            data?.timestamp || new Date().toISOString()
          )
          console.log('[event:steering_rejected] 运行中补充未生效', {
            count: rejectedCount,
            reason: data?.reason
          })
          this._persistModeState(targetMode)
          break
        }

        case 'steering_applied': {
          const appliedMessages = Array.isArray(data?.messages) ? data.messages : []
          const appliedInputIds = Array.isArray(data?.input_ids) ? data.input_ids : []
          applyPendingSteeringInputs(
            targetState,
            appliedMessages,
            data?.timestamp || new Date().toISOString(),
            appliedInputIds
          )
          console.log('[event:steering_applied] 执行中补充已应用', {
            count: data?.count,
            session_id: data?.session_id
          })
          break
        }

        default:
          console.warn('Unknown event type:', type)
      }

      // 更新迭代次数
      if (type === 'thought' || type === 'tool_use' || type === 'tool_result') {
        targetState.iterations += 0.5 // 每个循环算作0.5，因为thought+action+observation是一个完整循环
      }
    },

    ensureDrawioBoardState(targetState = this.currentState) {
      if (!targetState.board) {
        targetState.board = createEmptyDrawioBoardState()
      }
      if (!Array.isArray(targetState.board.selectedCells)) {
        targetState.board.selectedCells = []
      }
      if (!Array.isArray(targetState.board.undoStack)) {
        targetState.board.undoStack = []
      }
      if (!Array.isArray(targetState.board.redoStack)) {
        targetState.board.redoStack = []
      }
      if (!Array.isArray(targetState.board.versions)) {
        targetState.board.versions = []
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'currentVersionId')) {
        targetState.board.currentVersionId = null
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'acceptedVersionId')) {
        targetState.board.acceptedVersionId = targetState.board.currentVersionId || null
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'workingVersionId')) {
        targetState.board.workingVersionId = targetState.board.currentVersionId || null
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'candidateVersionId')) {
        targetState.board.candidateVersionId = null
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'baseVersionId')) {
        targetState.board.baseVersionId = targetState.board.currentVersionId || null
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'draftRevision')) {
        targetState.board.draftRevision = 0
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'draftXmlRef')) {
        targetState.board.draftXmlRef = null
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'applyingHistory')) {
        targetState.board.applyingHistory = false
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'pendingSnapshotAttachment')) {
        targetState.board.pendingSnapshotAttachment = null
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'revision')) {
        targetState.board.revision = 0
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'currentVersionSha256')) {
        targetState.board.currentVersionSha256 = null
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'syncStatus')) {
        targetState.board.syncStatus = 'idle'
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'syncError')) {
        targetState.board.syncError = null
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'readOnly')) {
        targetState.board.readOnly = false
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'qualityStatus')) {
        targetState.board.qualityStatus = null
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'qualityReport')) {
        targetState.board.qualityReport = {}
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'designSpec')) {
        targetState.board.designSpec = {}
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'themeTokens')) {
        targetState.board.themeTokens = {}
      }
      if (!Object.prototype.hasOwnProperty.call(targetState.board, 'structuralDigest')) {
        targetState.board.structuralDigest = {}
      }
      return targetState.board
    },

    pushDrawioBoardHistory(xml, targetState = this.currentState) {
      const board = this.ensureDrawioBoardState(targetState)
      const previousXml = String(xml || '')
      if (!previousXml || previousXml === board.currentXml) return board

      const lastUndo = board.undoStack[board.undoStack.length - 1]
      if (lastUndo !== previousXml) {
        board.undoStack.push(previousXml)
      }
      if (board.undoStack.length > 50) {
        board.undoStack = board.undoStack.slice(board.undoStack.length - 50)
      }
      board.redoStack = []
      return board
    },

    addDrawioBoardVersion(payload = {}, result = {}, targetState = this.currentState, options = {}) {
      const board = this.ensureDrawioBoardState(targetState)
      const xml = getDrawioBoardXml(payload)
      if (!xml) return null

      const payloadVersionId = payload.version_id || payload.versionId || null
      const existing = board.versions.find(version => (
        payloadVersionId
          ? (version.version_id || version.id) === String(payloadVersionId)
          : version.xml === xml
      ))
      const incoming = createDrawioBoardVersionRecord({
        board,
        payload,
        result,
        xml,
        source: payload.source || 'agent'
      })
      const record = existing ? { ...existing, ...incoming, id: existing.id, version_id: existing.version_id } : incoming

      const makeCurrent = options.makeCurrent !== false
      board.versions = board.versions
        .map(version => makeCurrent ? { ...version, is_current: false } : version)
        .filter(version => version.id !== record.id && version.version_id !== record.version_id)
      board.versions.push({ ...record, is_current: makeCurrent })
      if (makeCurrent) {
        board.currentVersionId = record.version_id || record.id
        board.baseVersionId = board.currentVersionId
        board.currentVersionSha256 = payload.xml_sha256 || payload.xml_ref?.sha256 || board.currentVersionSha256
        board.revision = Number(payload.revision ?? board.revision ?? 0)
      }
      return record
    },

    applyDrawioBoardToolResult(result = {}, targetState = this.currentState) {
      if (!isDrawioBoardToolResult(result)) return false

      const payload = getDrawioBoardPayload(result)
      const xml = getDrawioBoardXml(payload)
      if (!xml) return false

      const board = this.ensureDrawioBoardState(targetState)
      const accepted = isAcceptedBoardPayload(payload, result?.success)
      board.activeBoardId = payload.activeBoardId || payload.active_board_id || payload.board_id || payload.artifact_id || payload.id || board.activeBoardId || null
      if (!accepted) {
        if (
          payload.revision !== undefined &&
          Number.isFinite(Number(payload.revision)) &&
          Number(payload.revision) < Number(board.revision || 0)
        ) return true
        const versionRecord = this.addDrawioBoardVersion(
          { ...payload, xml },
          result,
          targetState,
          { makeCurrent: false }
        )
        if (shouldPreviewBoardCandidate(payload)) {
          board.previousXml = board.currentXml || ''
          board.currentXml = xml
          board.title = payload.title || payload.name || board.title || 'Draw.io Board'
          board.version = versionRecord?.versionNumber || board.version
          board.qualityStatus = payload.quality_status || 'pending'
          board.qualityReport = payload.quality_report || {}
          board.designSpec = payload.design_spec || payload.designSpec || payload.quality_report?.design_spec || board.designSpec || {}
          board.themeTokens = payload.theme_tokens || payload.themeTokens || payload.quality_report?.theme_tokens || board.themeTokens || {}
          board.structuralDigest = payload.structural_digest || payload.structuralDigest || payload.quality_report?.structural_digest || board.structuralDigest || {}
          board.updatedAt = payload.updatedAt || payload.updated_at || result.timestamp || new Date().toISOString()
          board.currentVersionId = versionRecord?.version_id || versionRecord?.id || board.currentVersionId
          board.workingVersionId = board.currentVersionId
          board.candidateVersionId = board.currentVersionId
          board.baseVersionId = board.currentVersionId
        }
        targetState.hasResults = true
        return true
      }
      const nextVersion = Number(payload.version ?? board.version ?? 0)
      const selectedCells = payload.selectedCells || payload.selected_cells || board.selectedCells || []

      if (!board.applyingHistory && board.currentXml && board.currentXml !== xml) {
        this.pushDrawioBoardHistory(board.currentXml, targetState)
      }
      const versionRecord = this.addDrawioBoardVersion({ ...payload, xml }, result, targetState)
      board.previousXml = board.currentXml || ''
      board.currentXml = xml
      board.title = payload.title || payload.name || board.title || 'Draw.io Board'
      board.selectedCells = Array.isArray(selectedCells) ? selectedCells : []
      board.version = versionRecord?.versionNumber || (Number.isFinite(nextVersion) ? nextVersion : board.version)
      board.revision = Number(payload.revision ?? board.revision ?? 0)
      board.currentVersionSha256 = payload.xml_sha256 || payload.xml_ref?.sha256 || board.currentVersionSha256
      board.acceptedVersionId = payload.version_id || payload.versionId || board.currentVersionId
      board.workingVersionId = board.currentVersionId
      board.candidateVersionId = null
      board.qualityStatus = payload.quality_status || board.qualityStatus || null
      board.qualityReport = payload.quality_report || board.qualityReport || {}
      board.designSpec = payload.design_spec || payload.designSpec || payload.quality_report?.design_spec || board.designSpec || {}
      board.themeTokens = payload.theme_tokens || payload.themeTokens || payload.quality_report?.theme_tokens || board.themeTokens || {}
      board.structuralDigest = payload.structural_digest || payload.structuralDigest || payload.quality_report?.structural_digest || board.structuralDigest || {}
      board.dirty = Boolean(payload.dirty ?? false)
      board.updatedAt = payload.updatedAt || payload.updated_at || result.timestamp || new Date().toISOString()
      targetState.hasResults = true
      return true
    },

    async applyDrawioBoardToolResultFromRef(result = {}, targetState = this.currentState) {
      if (!isDrawioBoardToolResult(result)) return false

      const payload = getDrawioBoardPayload(result)
      if (getDrawioBoardXml(payload)) return this.applyDrawioBoardToolResult(result, targetState)

      let xmlRef = getDrawioBoardXmlRef(payload, result)
      if (!xmlRef) return false

      // Older tool results may only contain board/version identity. Prefer the
      // authenticated board endpoint and never expose a local filesystem path
      // to the browser.
      if (!xmlRef.read_url && !xmlRef.url && !xmlRef.download_url) {
        const boardId = payload.board_id || payload.active_board_id || payload.activeBoardId
        const versionId = payload.candidate_version_id || payload.version_id || payload.versionId
        if (boardId && versionId) {
          xmlRef = {
            ...xmlRef,
            read_url: `/api/boards/${encodeURIComponent(boardId)}/versions/${encodeURIComponent(versionId)}/xml`
          }
        }
      }

      try {
        const xml = await readDrawioBoardXmlFromRef(xmlRef)
        if (!xml) return false
        const board = this.ensureDrawioBoardState(targetState)
        if (
          payload.revision !== undefined &&
          Number.isFinite(Number(payload.revision)) &&
          Number(payload.revision) < Number(board.revision || 0)
        ) return false
        return this.applyDrawioBoardToolResult({
          ...result,
          data: {
            ...(result.data || {}),
            xml
          }
        }, targetState)
      } catch (error) {
        console.warn('[drawio-board] failed to read xml_ref', {
          xmlRef,
          error: error?.message || error
        })
        return false
      }
    },

    restoreDrawioBoardFromSession(sessionData = {}, targetState = this.currentState) {
      if (!sessionData || !targetState) return false

      const metadataBoard = sessionData.metadata?.drawio_board || sessionData.drawio_board || null
      const metadataResult = metadataBoard
        ? {
            metadata: { generator: 'create_drawio_board' },
            data: metadataBoard,
            timestamp: metadataBoard.updated_at || metadataBoard.updatedAt
          }
        : null
      const latestMessageResult = metadataResult
        ? null
        : findLatestDrawioBoardResultFromMessages(sessionData.conversation_history || sessionData.messages || [])

      const restored = this.applyDrawioBoardToolResult(metadataResult || latestMessageResult || {}, targetState)
      if (!restored) return false

      const board = this.ensureDrawioBoardState(targetState)
      board.previousXml = ''
      board.undoStack = []
      board.redoStack = []
      board.applyingHistory = false
      board.baseVersionId = board.currentVersionId || board.baseVersionId || null
      board.pendingSnapshotAttachment = null
      console.log('[drawio-board] restored from session', {
        source: metadataResult ? 'metadata.drawio_board' : 'tool_result',
        currentXmlLength: board.currentXml.length,
        boardId: board.activeBoardId,
        title: board.title
      })
      return true
    },

    updateDrawioBoardXml(xml, options = {}, targetState = this.currentState) {
      const board = this.ensureDrawioBoardState(targetState)
      const nextXml = xml || ''
      if (nextXml === board.currentXml) return board
      if (!board.applyingHistory && board.currentXml) {
        this.pushDrawioBoardHistory(board.currentXml, targetState)
      }
      board.previousXml = board.currentXml || ''
      board.currentXml = nextXml
      board.activeBoardId = options.activeBoardId || options.active_board_id || options.board_id || board.activeBoardId
      board.title = options.title || board.title
      board.version = Number.isFinite(Number(options.version)) ? Number(options.version) : board.version + 1
      board.dirty = options.dirty !== undefined ? Boolean(options.dirty) : true
      board.baseVersionId = board.currentVersionId || board.baseVersionId || null
      board.updatedAt = options.updatedAt || options.updated_at || new Date().toISOString()
      console.log('[drawio-board] XML updated from editor', {
        previousXmlLength: board.previousXml.length,
        currentXmlLength: board.currentXml.length,
        version: board.version,
        dirty: board.dirty,
        updatedAt: board.updatedAt
      })
      if (board.dirty && options.saveDraft !== false) {
        scheduleDrawioDraftSave(board)
      }
      return board
    },

    async loadDrawioBoardVersions(targetState = this.currentState) {
      const board = this.ensureDrawioBoardState(targetState)
      if (!board.activeBoardId) return []
      const response = await getBoardVersions(board.activeBoardId)
      const previousCurrentVersionId = board.currentVersionId
      const acceptedVersionId = response.current_version_id || board.acceptedVersionId || board.currentVersionId
      board.acceptedVersionId = acceptedVersionId || null
      board.revision = Number(response.revision ?? board.revision ?? 0)
      board.versions = mapServerBoardVersions(response.versions || [], acceptedVersionId)
      const requestedWorkingVersionId = board.workingVersionId || previousCurrentVersionId
      const requestedWorking = board.versions.find(version => (
        (version.version_id || version.id) === requestedWorkingVersionId &&
        ['accepted', 'candidate'].includes(version.lifecycleStatus || version.lifecycle_status)
      ))
      const latestCandidate = [...board.versions]
        .filter(version => (version.lifecycleStatus || version.lifecycle_status) === 'candidate')
        .sort((a, b) => Number(b.versionNumber || b.version_number || 0) - Number(a.versionNumber || a.version_number || 0))[0]
      const working = requestedWorking || latestCandidate || board.versions.find(version => (
        (version.version_id || version.id) === acceptedVersionId
      ))
      board.currentVersionId = working?.version_id || working?.id || acceptedVersionId || null
      board.workingVersionId = board.currentVersionId
      board.candidateVersionId = (working?.lifecycleStatus || working?.lifecycle_status) === 'candidate'
        ? board.currentVersionId
        : null
      board.baseVersionId = board.currentVersionId
      board.draftRevision = Number(response.draft_revision ?? board.draftRevision ?? 0)
      board.draftXmlRef = response.draft_xml_ref || null

      // A browser edit is autosaved as a board draft before the user sends the
      // next message. Restore that draft on session reopen so the editor shows
      // the user's last manual layout instead of silently falling back to the
      // last accepted/agent version.
      if (board.draftRevision > 0 && board.draftXmlRef) {
        try {
          const draftXml = await loadBoardVersionXml(
            board.activeBoardId,
            board.currentVersionId || previousCurrentVersionId || '',
            { xml_ref: board.draftXmlRef }
          )
          this.updateDrawioBoardXml(
            draftXml,
            { dirty: true, saveDraft: false, updated_at: response.updated_at },
            targetState
          )
          board.syncStatus = 'idle'
        } catch (error) {
          console.warn('[drawio-board] failed to restore saved draft', {
            boardId: board.activeBoardId,
            error: error?.message || error
          })
        }
      } else if (!board.currentXml && board.currentVersionId) {
        // A restored session may not carry the board XML in its message
        // history. Load the current accepted version so the panel is usable
        // even when there has never been a browser draft.
        try {
          const currentVersion = board.versions.find(
            (version) => (version.versionId || version.id) === board.currentVersionId
          )
          const currentXml = await loadBoardVersionXml(
            board.activeBoardId,
            board.currentVersionId,
            currentVersion || {}
          )
          this.updateDrawioBoardXml(
            currentXml,
            { dirty: false, saveDraft: false, updated_at: response.updated_at },
            targetState
          )
          board.syncStatus = 'idle'
        } catch (error) {
          console.warn('[drawio-board] failed to restore current board version', {
            boardId: board.activeBoardId,
            versionId: board.currentVersionId,
            error: error?.message || error
          })
        }
      }
      return board.versions
    },

    undoDrawioBoard(targetState = this.currentState) {
      const board = this.ensureDrawioBoardState(targetState)
      if (!board.currentXml || board.undoStack.length === 0) return board

      const previousXml = board.undoStack.pop()
      board.redoStack.push(board.currentXml)
      board.previousXml = board.currentXml
      board.applyingHistory = true
      board.currentXml = previousXml
      board.version += 1
      board.dirty = true
      board.updatedAt = new Date().toISOString()
      board.applyingHistory = false
      return board
    },

    redoDrawioBoard(targetState = this.currentState) {
      const board = this.ensureDrawioBoardState(targetState)
      if (!board.currentXml || board.redoStack.length === 0) return board

      const nextXml = board.redoStack.pop()
      board.undoStack.push(board.currentXml)
      if (board.undoStack.length > 50) {
        board.undoStack = board.undoStack.slice(board.undoStack.length - 50)
      }
      board.previousXml = board.currentXml
      board.applyingHistory = true
      board.currentXml = nextXml
      board.version += 1
      board.dirty = true
      board.updatedAt = new Date().toISOString()
      board.applyingHistory = false
      return board
    },

    updateDrawioBoardSelection(selectedCells = [], targetState = this.currentState) {
      const board = this.ensureDrawioBoardState(targetState)
      board.selectedCells = Array.isArray(selectedCells) ? selectedCells : []
      board.updatedAt = new Date().toISOString()
      console.log('[drawio-board] selection updated in store', {
        selectedCount: board.selectedCells.length,
        selectedIds: board.selectedCells.map((cell) => cell?.id).filter(Boolean),
        updatedAt: board.updatedAt
      })
      return board
    },

    setDrawioBoardSnapshotAttachment(attachment = null, targetState = this.currentState) {
      const board = this.ensureDrawioBoardState(targetState)
      board.pendingSnapshotAttachment = attachment
      board.updatedAt = new Date().toISOString()
      return board
    },

    async confirmDrawioBoardSnapshot(snapshot = {}, targetState = this.currentState) {
      if (!snapshot?.file) return null

      if (!targetState?.sessionId) this.createSessionId()
      const uploadResult = await uploadChatFile(
        snapshot.file,
        targetState?.sessionId,
        targetState?.mode || this.currentMode
      )
      const attachment = {
        id: uploadResult.file_id || `drawio_board_snapshot_${Date.now()}`,
        file_id: uploadResult.file_id,
        name: uploadResult.filename || snapshot.filename || snapshot.file.name || 'drawio-board.png',
        filename: uploadResult.filename || snapshot.filename || snapshot.file.name || 'drawio-board.png',
        type: uploadResult.file_type || 'image',
        file_type: uploadResult.file_type || 'image',
        mime_type: uploadResult.mime_type || snapshot.file.type || 'image/png',
        size: uploadResult.file_size || uploadResult.size || snapshot.file.size || 0,
        url: uploadResult.url || uploadResult.file_url || '',
        resourceRefId: uploadResult.resource_ref?.ref_id || null,
        resource_ref: uploadResult.resource_ref || null,
        source: 'drawio_board_snapshot',
        title: snapshot.title || targetState?.board?.title || '画板',
        xml_length: snapshot.xmlLength || 0,
        confirmed_at: snapshot.confirmedAt || new Date().toISOString()
      }

      this.setDrawioBoardSnapshotAttachment(attachment, targetState)
      console.log('[drawio-board] confirmed snapshot uploaded', {
        fileId: attachment.file_id,
        url: attachment.url,
        size: attachment.size
      })
      return attachment
    },

    consumeDrawioBoardSnapshotAttachment(mode = this.currentMode, targetState = this.currentState) {
      if (mode !== 'board') return null
      const board = this.ensureDrawioBoardState(targetState)
      const attachment = board.pendingSnapshotAttachment
      board.pendingSnapshotAttachment = null
      return attachment || null
    },

    async prepareDrawioBoardForSend(mode = this.currentMode, targetState = this.currentState) {
      if (mode !== 'board' || !targetState?.board?.currentXml) return null
      const board = this.ensureDrawioBoardState(targetState)
      board.syncStatus = 'syncing'
      board.syncError = null
      cancelDrawioDraftSave(board.activeBoardId)
      try {
        const result = await prepareBoardForSend({
          board,
          exportXml: exportActiveDrawioBoardXml,
          getSourceVersionId: getActiveDrawioBoardWorkingVersionId,
          updateXml: (xml) => this.updateDrawioBoardXml(xml, { dirty: true, saveDraft: false }, targetState),
          commitManual: (payload) => commitManualBoardVersion(board.activeBoardId, payload),
          onCommitted: (payload) => confirmActiveDrawioBoardCommit(payload)
        })
        const version = result.response?.version
        if (version) {
          const existingIndex = board.versions.findIndex(item => (
            (item.version_id || item.id) === (version.version_id || version.id)
          ))
          const record = {
            ...version,
            id: version.version_id || version.id,
            versionNumber: version.version_number,
            xml: board.currentXml,
            title: board.title,
            is_current: true
          }
          board.versions = board.versions.map(item => ({ ...item, is_current: false }))
          if (existingIndex >= 0) board.versions.splice(existingIndex, 1, record)
          else board.versions.push(record)
        }
        board.syncStatus = 'idle'
        cancelDrawioDraftSave(board.activeBoardId)
        return result.context
      } catch (error) {
        board.syncStatus = 'error'
        board.syncError = error?.code || error?.message || 'board_sync_failed'
        throw error
      }
    },

    buildBoardContext(mode = this.currentMode, targetState = null) {
      if (mode !== 'board') return null

      const state = targetState || this.currentState
      const board = state?.board
      if (!board?.currentXml) return null

      const workingVersionId = board.workingVersionId || board.currentVersionId
      const acceptedVersionId = board.acceptedVersionId || board.currentVersionId
      const compactVersionContext = workingVersionId && Number.isFinite(Number(board.revision))
      if (compactVersionContext) {
        return {
          artifact_kind: 'drawio_board',
          board_id: board.activeBoardId,
          version_id: workingVersionId,
          current_version_id: workingVersionId,
          working_version_id: workingVersionId,
          accepted_version_id: acceptedVersionId,
          candidate_version_id: board.candidateVersionId || null,
          revision: Number(board.revision),
          selected_cells: board.selectedCells || [],
          title: board.title,
          design_spec: board.designSpec || {},
          theme_tokens: board.themeTokens || {}
        }
      }

      return {
        artifact_kind: 'drawio_board',
        board_id: board.activeBoardId,
        active_board_id: board.activeBoardId,
        title: board.title,
        current_xml: board.currentXml,
        selected_cells: board.selectedCells || [],
        design_spec: board.designSpec || {},
        theme_tokens: board.themeTokens || {},
        version: board.version,
        current_version_id: workingVersionId || null,
        working_version_id: workingVersionId || null,
        accepted_version_id: acceptedVersionId || null,
        candidate_version_id: board.candidateVersionId || null,
        base_version_id: board.baseVersionId || board.currentVersionId || null,
        version_files: (board.versions || []).map(version => ({
          version_id: version.version_id || version.id,
          version_number: version.version_number || version.versionNumber,
          title: version.title,
          file_name: version.file_name,
          file_path: version.file_path,
          format: version.format || 'drawio',
          source: version.source,
          created_at: version.created_at,
          is_current: (version.version_id || version.id) === workingVersionId
        })),
        dirty: board.dirty,
        updated_at: board.updatedAt
      }
    },

    // ✅ 向后兼容别名：analyze -> startAnalysis
    async analyze(query, options = {}) {
      return await this.startAnalysis(query, options)
    },

    // 开始分析
    async startAnalysis(query, options = {}) {
      const accountEpoch = accountGeneration()
      const {
        assistantMode = null,
        useFullChemistry = false,  // RACM2完整化学机理分析选项
        gridResolution = 21,  // 网格分辨率选项
        agentMode = this.agentMode,  // ✅ 双模式架构：assistant | expert
        knowledgeBaseIds = null,  // ✅ 知识库ID列表
        modelTier = 'auto',
        skillIds = [],
        contextRefs = [],
        activeContexts = null,
        messageAttachments = [],
        pageContext = null,
        workItem = null,
        preserveCurrentMode = false,
        queuedAlreadyShown = false,
        dequeuedInput = false,
        onAccepted,
        onRejected
      } = options

      const requestedMode = VALID_MODES.includes(agentMode) ? agentMode : this.currentMode
      if (requestedMode !== this.currentMode && !preserveCurrentMode) {
        this.switchMode(requestedMode)
      }
      const sessionStateMode = preserveCurrentMode ? requestedMode : this.currentMode
      const activeSessionId = this.activeSessionByMode[sessionStateMode]

      // 【修复】确定使用的模式：优先尊重本次请求的显式模式，继续已有会话时再使用会话自身记录的模式
      let actualMode = requestedMode
      let sessionState = activeSessionId && this.sessionStates[activeSessionId]
        ? this.sessionStates[activeSessionId]
        : (this.modeStates[sessionStateMode] || this.currentState)
      // 草稿带着会话 ID、内存里却没有对应的会话状态（页面刷新后从本地存储恢复的草稿）：
      // 运行事件按 session_id 路由到 sessionStates[sessionId]，发送前先把草稿收编为会话状态，
      // 运行态与终态才落在同一个对象上。
      if (sessionState === this.modeStates[sessionStateMode] && sessionState.sessionId) {
        sessionState = this._adoptDraftSession(sessionStateMode)
      }
      if (sessionState.sessionId) {
        const sessionMode = VALID_MODES.includes(sessionState.mode)
          ? sessionState.mode
          : this.extractModeFromSessionId(sessionState.sessionId)
        if (sessionMode) {
          actualMode = sessionMode
          console.log(`[startAnalysis] sessionId=${sessionState.sessionId}, 提取模式=${sessionMode}, currentMode=${this.currentMode}`)
        }
      }

      // 原生运行时模式优先：定时任务 custom 等会话的原生模式不在 UI 模式表里，
      // 续聊时请求按原生模式发出（视图停在当前模式只影响界面呈现）。
      // board/ppt 保留显式请求，因为工作台晋升会合法接管会话运行时。
      const requestMode = sessionState.sessionNativeMode === 'custom' && !['board', 'ppt'].includes(actualMode)
        ? 'custom'
        : actualMode

      const hasStructuredSelection = skillIds.length > 0 || contextRefs.length > 0

      if (!query.trim() && !hasStructuredSelection) {
        if (typeof onRejected === 'function') onRejected()
        return
      }

      // 运行中追加消息的投递方式：偏好 → 模式默认 → Ctrl/Cmd+Enter 反转；
      // 结构化选择（技能/上下文）不适合注入进行中的一轮，强制排队。
      const followupDelivery = hasStructuredSelection
        ? FOLLOWUP_DELIVERY.QUEUE
        : resolveFollowupDelivery({
            mode: requestMode,
            preference: readFollowupPreference(requestMode),
            modifierPressed: options.followupModifier === true
          })

      if (sessionState.isAnalyzing) {
        if (
          followupDelivery === FOLLOWUP_DELIVERY.GUIDE &&
          isSteerableMode(requestMode) &&
          !hasStructuredSelection &&
          sessionState.sessionId
        ) {
          await this.steerActiveAnalysis(query, sessionState, options.workItem || null)
          if (typeof onAccepted === 'function') onAccepted()
          return
        }

        freezeActiveAssistantOutput(sessionState, { reason: 'queued_input' }, contentToString)
        enqueueUserInput(sessionState, {
          query,
          options: {
            ...options,
            onAccepted: undefined,
            onRejected: undefined,
            agentMode: actualMode,
            skillIds,
            contextRefs,
            activeContexts,
          },
          data: {
            skill_ids: skillIds,
            context_refs: contextRefs,
            active_contexts: activeContexts
          },
          attachments: messageAttachments.length > 0 ? messageAttachments : null
        })
        sessionState.currentMessage = ''
        console.log('[startAnalysis] 当前模式运行中，用户输入已排队', {
          mode: actualMode,
          delivery: followupDelivery,
          queuedCount: sessionState.pendingUserInputs.length
        })
        this._persistModeState(actualMode)
        if (typeof onAccepted === 'function') onAccepted()
        return
      }

      if (!dequeuedInput && sessionState.pendingUserInputs?.length) {
        // 用户发新消息会触发续发：先校验队首目标，失效则暂停且不取队首，
        // 本次新消息（携带当前目标）照常发送，避免绕过 _sendQueuedItem。
        const head = peekNextQueuedInput(sessionState)
        const headPlan = head
          ? resolveDequeuedSend(head, sessionState.workbenchWorkItem, actualMode)
          : { action: 'send' }
        if (headPlan.action === 'pause') {
          sessionState.queuePaused = true
          sessionState.queuePausedReason = 'work_item_changed'
          sessionState.messages = sessionState.messages || []
          sessionState.messages.push(queueTargetChangeNotice(headPlan.reason))
          this._persistModeState(actualMode)
        } else {
        // 用户主动发新消息视为继续交互：解除暂停（否则队首会被永久卡住）。
        if (sessionState.queuePaused) resumeQueuedInputs(sessionState)
        const next = queueIncomingBehindPendingAndTakeNext(sessionState, {
          query,
          options: {
            ...options,
            onAccepted: undefined,
            onRejected: undefined,
            agentMode: actualMode,
            skillIds,
            contextRefs,
            activeContexts
          },
          data: {
            skill_ids: skillIds,
            context_refs: contextRefs,
            active_contexts: activeContexts
          },
          attachments: messageAttachments.length > 0 ? messageAttachments : null
        })
        if (typeof onAccepted === 'function') onAccepted()
        if (next) {
          return await this._sendQueuedItem(sessionState, next, actualMode)
        }
        }
      }

      // 首次分析或继续分析
      if (!sessionState.sessionId) {
        if (preserveCurrentMode) {
          const sessionId = `${sessionStateMode}_session_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`
          sessionState = this._ensureSessionState(sessionId, sessionStateMode)
          this.activeSessionByMode[sessionStateMode] = sessionId
          sessionState.sessionId = sessionId
          console.log('[startAnalysis] Created embedded session for', sessionStateMode, ':', sessionState.sessionId)
        } else {
          this.createSessionId()
          sessionState = this.currentState
        }
        sessionState.sessionRound = 1
        sessionState.finalAnswers = []
      } else {
        // Cached mode state may predate registration by session ID. Use the same state
        // for the request and all incoming events, including the plan snapshot.
        const sessionId = sessionState.sessionId
        if (this.sessionStates[sessionId] !== sessionState) {
          if (!this.sessionStates[sessionId]) {
            Object.assign(this._ensureSessionState(sessionId, actualMode), sessionState)
          }
          this.activeSessionByMode[sessionStateMode] = sessionId
          sessionState = this.sessionStates[sessionId]
        }
        if (preserveCurrentMode) {
          sessionState.sessionRound = Math.max(sessionState.sessionRound + 1, 1)
          sessionState.isAnalyzing = false
          sessionState.error = null
          sessionState.results = {
            map: null,
            charts: [],
            tables: [],
            text: ''
          }
        } else {
          this.continueSession()
          sessionState = this.currentState
        }
      }

      // 重置状态
      const clientMessageId = options.clientMessageId || null
      const wasAlreadyShown = queuedAlreadyShown || hasShownClientMessage(sessionState, clientMessageId)
      if (!wasAlreadyShown) {
        this._addMessageToState(
          sessionState,
          'user',
          query,
          {
            skill_ids: skillIds,
            context_refs: contextRefs,
            active_contexts: activeContexts
          },
          messageAttachments.length > 0 ? messageAttachments : null,
          clientMessageId ? { clientMessageId } : {}
        )
      }
      sessionState.currentMessage = ''
      sessionState.isAnalyzing = true
      if (actualMode === 'board') this.ensureDrawioBoardState(sessionState).readOnly = true
      sessionState.isComplete = false
      sessionState.error = null
      sessionState.iterations = 0
      this.prepareQueryVoiceOutput(actualMode, sessionState)

      // 如果是中断状态，传递给后端，然后重置标志
      const isInterruption = sessionState.isInterruption
      if (isInterruption) {
        console.log('[ReAct] 检测到用户中断，将传递给后端')
        sessionState.isInterruption = false  // 重置标志
      }

      // 重置Reflexion状态
      sessionState.showReflexion = false
      sessionState.reflexionCount = 0

      // 清空本轮结果
      sessionState.results = {
        map: null,
        charts: [],
        tables: [],
        text: ''
      }

      try {
        const boardContext = actualMode === 'board' ? this.buildBoardContext(actualMode, sessionState) : null
        const mapContext = actualMode === 'graph' ? options.mapContext || null : null
        if (boardContext) {
          console.log('[drawio-board] board_context will be sent', {
            sessionId: sessionState.sessionId,
            currentXmlLength: boardContext.current_xml?.length || 0,
            selectedCount: boardContext.selected_cells?.length || 0,
            version: boardContext.version,
            dirty: boardContext.dirty,
            updatedAt: boardContext.updated_at
          })
        }

        // 调用新架构 ReAct Agent
        if (accountEpoch !== accountGeneration()) return
        const streamSeq = (analysisStreamSeqs.get(sessionState) || 0) + 1
        analysisStreamSeqs.set(sessionState, streamSeq)
        // 镜像流 id（stream_open 携带）：流中断后按它从断点接回，只补发漏掉的尾部。
        let detachedStreamId = null
        const streamEnd = await agentAPI.analyze(query, {
          sessionId: sessionState.sessionId,
          requestKey: sessionState.sessionId,
          userIdentifier: this.userIdentifier,  // ✅ 传递用户标识（跨会话持久化）
          enhanceWithHistory: true,
          maxIterations: this.maxIterations,
          assistantMode: assistantMode,  // 传递助手模式
          useFullChemistry: useFullChemistry,  // RACM2完整化学机理分析选项
          gridResolution: gridResolution,  // 网格分辨率选项
          isInterruption: isInterruption,  // ✅ 传递中断标志
          previousPausedRunId: sessionState.pendingPausedRunId,
          publishInteractionId: options.publishInteractionId,
          agentMode: requestMode,  // ✅ 原生 custom 会话按原生模式请求，其余用视图模式
          knowledgeBaseIds: knowledgeBaseIds,  // ✅ 传递知识库ID列表
          modelTier,
          skillIds,
          contextRefs,
          activeContexts,
          pageContext: actualMode === 'assistant' ? pageContext : null,
          workItem,
          ...(boardContext !== null ? { boardContext } : {}),
          ...(mapContext !== null ? { mapContext } : {}),
          onAccepted,
          onRejected,
          onEvent: (event) => {
            if (accountEpoch !== accountGeneration()) return
            if (!event.data) event.data = {}
            if (!event.data.session_id && event.type !== 'todo_update') event.data.session_id = sessionState.sessionId
            if (event.type === 'stream_open' && event.data.stream_id) {
              detachedStreamId = event.data.stream_id
            }
            this.handleEvent(event, sessionState)
          }
        })

        if (accountEpoch !== accountGeneration()) return
        if (endedWithoutTerminal(sessionState, streamSeq, analysisStreamSeqs.get(sessionState))) {
          await this._settleStreamWithoutTerminal(sessionState, actualMode, {
            accountEpoch,
            streamId: detachedStreamId,
            lastEventId: streamEnd?.lastEventId || null
          })
          if (accountEpoch !== accountGeneration()) return
        }
        await this._runNextQueuedInput(sessionState, actualMode)
      } catch (error) {
        // 检查是否为用户主动取消
        if (error.name === 'AbortError' || error.message === 'The user aborted a request.') {
          console.log('分析已取消')
          // 取消不是错误，不需要设置error状态
          // isAnalyzing已在pauseAnalysis中设置为false
        } else {
          console.error('Analysis failed:', error)
          sessionState.isAnalyzing = false
          if (actualMode === 'board' && sessionState.board) sessionState.board.readOnly = false
          sessionState.error = error.message
          this._addMessageToState(sessionState, 'error', `分析失败: ${error.message}`)
          promoteUnappliedSteeringInputsToQueue(sessionState, {
            agentMode: actualMode,
            queuedAlreadyShown: true
          })
          // 响应异常时暂停队列，避免在故障状态下连发后续消息（ZCode 同语义）。
          if (sessionState.pendingUserInputs?.length) {
            pauseQueuedInputs(sessionState, 'error')
          }
          this._persistModeState(actualMode)
        }
      }
    },

    // 分析流结束却没等到业务终态事件（连接被掐断/服务重启/运行被顶替后镜像闭合）：
    // 先带断点接回一次——运行可能仍在后端跑，或终态事件只是没送达，补齐尾部即可
    // 正常收口；接回仍无终态则按空闲收口，交由会话同步轮询拉取服务端真实终态。
    // 不收口的后果：isAnalyzing 永远为 true，进度行冻在最后一帧，且轮询同步被
    // isAnalyzing 守卫拦下，浮窗/工作区永远学不到服务端真相（2026-12-07 浮窗卡死）。
    async _settleStreamWithoutTerminal(sessionState, actualMode, { accountEpoch, streamId = null, lastEventId = null } = {}) {
      if (streamId) {
        const tracker = createRunStreamTracker()
        try {
          await agentAPI.followRunStream(sessionState.sessionId, {
            requestKey: sessionState.sessionId,
            streamId,
            lastId: lastEventId || null,
            onEvent: (event) => {
              if (accountEpoch !== accountGeneration() || !observeRunStreamEvent(tracker, event)) return
              if (!event.data) event.data = {}
              if (!event.data.session_id) event.data.session_id = sessionState.sessionId
              this.handleEvent(event, sessionState)
            }
          })
        } catch (error) {
          console.warn('[settleStream] 断点接回失败，转空闲收口:', error?.message || error)
        }
        // 真终态已应用（或期间用户停止/新流接管）：handleEvent 已收口，无需再处理。
        if (tracker.sawTerminal || !sessionState.isAnalyzing) return
      }
      // 运行已不可跟随（无 stream_id / 接回失败 / 镜像丢失）：按空闲收口。
      sessionState.isAnalyzing = false
      if (actualMode === 'board' && sessionState.board) sessionState.board.readOnly = false
      freezeActiveAssistantOutput(sessionState, { reason: 'stream_lost' }, contentToString)
      sessionState.activeRunId = null
      promoteUnappliedSteeringInputsToQueue(sessionState, {
        agentMode: actualMode,
        queuedAlreadyShown: true
      })
      this._persistModeState(actualMode)
    },

    // 接回仍在运行的 detached run：回放+跟随事件流，实时恢复进度展示。
    // 用于历史会话恢复（运行中会话的消息在终态才落库，恢复到 0 条属预期）。
    // 注意：本方法会阻塞到 run 终止/流结束，调用方不应 await 其完成。
    async reattachActiveRun(sessionId, options = {}) {
      const accountEpoch = accountGeneration()
      if (!sessionId) return { success: false, error: 'missing_session_id' }

      const mode = options.mode || this._getModeForSessionId(sessionId)
      const sessionState = this._ensureSessionState(sessionId, mode)
      sessionState.isAnalyzing = true
      sessionState.isComplete = false
      sessionState.error = null

      const tracker = createRunStreamTracker()

      try {
        await agentAPI.followRunStream(sessionId, {
          requestKey: sessionId,
          streamId: options.streamId,
          onEvent: (event) => {
            if (accountEpoch !== accountGeneration() || this.sessionStates[sessionId] !== sessionState ||
                !observeRunStreamEvent(tracker, event)) return
            if (!event.data) event.data = {}
            if (!event.data.session_id && event.type !== 'todo_update') event.data.session_id = sessionId
            this.handleEvent(event, sessionState)
          }
        })
      } catch (error) {
        sessionState.isAnalyzing = false
        throw error
      }

      if (!tracker.sawTerminal) {
        // 流结束但没有业务终止事件：镜像丢失/过期（或任务仍在跑但通道中断）
        sessionState.isAnalyzing = false
        if (shouldReportMissingRunProgress(tracker, sessionState.messages?.length) && !sessionState.error) {
          sessionState.error = '未接收到运行中任务的进度，请稍后重新打开该会话'
        }
      }

      return { success: true, terminal: tracker.sawTerminal, streamLost: tracker.sawStreamLost }
    },

    async steerActiveAnalysis(query, sessionState = this.currentState, workItem = null) {
      const text = (query || '').trim()
      if (!text || !sessionState.sessionId) return

      const steeringInputId = addPendingSteeringInput(sessionState, text, undefined, workItem)
      sessionState.currentMessage = ''
      this._persistModeState(sessionState.mode || 'assistant')

      let accepted = false
      // 首轮运行刚提交时，会话目录行或引导注册表可能还没落位（404 或 accepted=false）：
      // 稍等重试再降级排队，避免把“运行中补充”误判成下一轮。
      for (let attempt = 0; attempt < 3 && !accepted; attempt += 1) {
        try {
          const result = await agentAPI.steer(
            sessionState.sessionId, text, steeringInputId, workItem
          )
          accepted = !!result.accepted
        } catch (error) {
          console.warn('[steerActiveAnalysis] 追加指令失败，稍后重试', error)
        }
        if (!accepted && attempt < 2) await new Promise(resolve => setTimeout(resolve, 900))
      }

      if (!accepted) {
        removePendingSteeringInput(sessionState, text, steeringInputId)
        freezeActiveAssistantOutput(sessionState, { reason: 'steering_fallback' }, contentToString)
        fallbackSteeringInputToQueue(sessionState, text, steeringInputId, undefined, {
          agentMode: sessionState.mode || 'assistant',
          workItem: workItem || null
        })
        this._persistModeState(sessionState.mode || 'assistant')
        console.warn('[steerActiveAnalysis] 后端没有可追加任务，已转入队列')
      }
    },

    /** 出队发送的唯一通道：目标校验 → 暂停或带目标/模式发送。 */
    async _sendQueuedItem(sessionState, item, actualMode) {
      const plan = resolveDequeuedSend(item, sessionState.workbenchWorkItem, actualMode)
      if (plan.action === 'pause') {
        sessionState.queuePaused = true
        sessionState.queuePausedReason = 'work_item_changed'
        sessionState.messages = sessionState.messages || []
        sessionState.messages.push(queueTargetChangeNotice(plan.reason))
        this._persistModeState(actualMode)
        return false
      }
      await this.startAnalysis(item.query, {
        ...item.options,
        agentMode: plan.mode,
        // 队列续发属于既有对话的延续，不能被 switchMode 当成“进入模式开新会话”。
        preserveCurrentMode: true,
        dequeuedInput: true,
        onAccepted: () => {
          acknowledgeQueuedInput(sessionState, item.clientMessageId)
          this._persistModeState(actualMode)
        }
      })
      return true
    },

    async _runNextQueuedInput(sessionState, actualMode) {
      // 队列暂停（用户停止/响应出错）时不再自动续跑，等用户点「继续」。
      if (sessionState.queuePaused) return
      const next = peekNextQueuedInput(sessionState)
      if (!next) return

      console.log('[runNextQueuedInput] 开始处理排队输入', {
        mode: resolveDequeuedSend(next, sessionState.workbenchWorkItem, actualMode).mode,
        remaining: sessionState.pendingUserInputs.length
      })
      await this._sendQueuedItem(sessionState, next, actualMode)
    },

    /** 删除队列中的一条待发送消息（面板「删除」）。 */
    removeQueuedInput(clientMessageId, targetState = this.currentState) {
      const removed = removeQueuedInput(targetState, clientMessageId)
      if (removed) this._persistModeState(targetState.mode || this.currentMode)
      return !!removed
    },

    /** 队列重排（面板拖拽/上下移动）：移到 beforeClientMessageId 之前，null 表示队尾。 */
    moveQueuedInput(clientMessageId, beforeClientMessageId = null, targetState = this.currentState) {
      const moved = reorderQueuedInput(targetState, clientMessageId, beforeClientMessageId)
      if (moved) this._persistModeState(targetState.mode || this.currentMode)
      return moved
    },

    /** 编辑排队消息正文（面板「编辑」保存）。 */
    editQueuedInput(clientMessageId, text, targetState = this.currentState) {
      const updated = updateQueuedInputText(targetState, clientMessageId, text)
      if (updated) this._persistModeState(targetState.mode || this.currentMode)
      return !!updated
    },

    /**
     * 立即发送某条排队消息（面板「立即」）：移出队列后，
     * 运行中且模式可引导时下发 steer 注入当前轮；空闲时直接开新一轮。
     * 运行中但模式不可引导时，把它提到队首并解除暂停，等本轮结束先发它。
     */
    async sendQueuedInputNow(clientMessageId, targetState = this.currentState) {
      const index = (targetState.pendingUserInputs || [])
        .findIndex(item => item?.clientMessageId === clientMessageId)
      if (index === -1) return false
      const queuedItem = targetState.pendingUserInputs[index]
      const plan = resolveDequeuedSend(
        queuedItem, targetState.workbenchWorkItem,
        targetState.mode || this.currentMode
      )
      if (plan.action === 'pause') {
        targetState.queuePaused = true
        targetState.queuePausedReason = 'work_item_changed'
        targetState.messages = targetState.messages || []
        targetState.messages.push(queueTargetChangeNotice(plan.reason))
        this._persistModeState(targetState.mode || this.currentMode)
        return false
      }
      const mode = plan.mode

      if (targetState.isAnalyzing && targetState.sessionId && isSteerableMode(mode)) {
        const [item] = targetState.pendingUserInputs.splice(index, 1)
        // 引导会由 steering 气泡重新呈现（pending → applied），先移除排队气泡避免重复。
        if (Array.isArray(targetState.messages)) {
          targetState.messages = targetState.messages.filter(message => (
            !(message?.type === 'user' && message?.clientMessageId === clientMessageId)
          ))
        }
        this._persistModeState(mode)
        await this.steerActiveAnalysis(
          item.query, targetState, item.options?.workItem || null
        )
        return true
      }

      if (targetState.isAnalyzing) {
        // 不可引导：提升到队首，本轮结束后优先执行。
        const [item] = targetState.pendingUserInputs.splice(index, 1)
        targetState.pendingUserInputs.unshift(item)
        if (targetState.queuePaused) resumeQueuedInputs(targetState)
        this._persistModeState(mode)
        return true
      }

      const [item] = targetState.pendingUserInputs.splice(index, 1)
      this._persistModeState(mode)
      await this.startAnalysis(item.query, {
        ...item.options,
        agentMode: mode,
        preserveCurrentMode: true,
        dequeuedInput: true
      })
      return true
    },

    /** 继续队列（面板「继续」）：清暂停标志并按顺序唤起队首。 */
    async resumeQueue(targetState = this.currentState) {
      const next = resumeQueuedInputs(targetState)
      this._persistModeState(targetState.mode || this.currentMode)
      if (!next) return false
      if (targetState.isAnalyzing) return true
      await this._runNextQueuedInput(targetState, targetState.mode || this.currentMode)
      return true
    },

    // 继续分析（新问题）
    async continueAnalysis(query, options = {}) {
      if (this.currentState.isAnalyzing) {
        const confirmStop = confirm('当前正在分析中，是否停止并开始新分析？')
        if (!confirmStop) {
          return
        }
        await agentAPI.cancel(this.currentState.sessionId, this.currentState.activeRunId, 'client_cancelled')
        this.currentState.isAnalyzing = false
      }

      // 使用 startAnalysis，它会处理会话延续
      await this.startAnalysis(query, options)
    },

    // 停止分析
    async stopAnalysis() {
      freezeActiveAssistantOutput(this.currentState, { reason: 'stopped' }, contentToString)
      const activeRunId = this.currentState.activeRunId
      if (activeRunId) {
        this.currentState.ignoredRunIds = [...(this.currentState.ignoredRunIds || []), activeRunId]
        this.currentState.activeRunId = null
      }
      await agentAPI.cancel(this.currentState.sessionId, activeRunId, 'client_cancelled')
      this.currentState.isAnalyzing = false
      if (this.currentMode === 'board' && this.currentState.board) this.currentState.board.readOnly = false
      // 不添加系统消息
    },

    // 暂停分析（与stopAnalysis相同）
    async pauseAnalysis(targetState = null) {
      // targetState：调用方指定的目标会话状态（浮窗传 assistant 状态）；缺省为全局当前状态。
      const state = targetState || this.currentState
      freezeActiveAssistantOutput(state, { reason: 'paused' }, contentToString)
      const activeRunId = state.activeRunId
      if (activeRunId) {
        state.ignoredRunIds = [...(state.ignoredRunIds || []), activeRunId]
        state.pendingPausedRunId = activeRunId
        state.activeRunId = null
      }
      state.isAnalyzing = false
      if (this.currentMode === 'board' && state.board) state.board.readOnly = false
      state.isComplete = false
      state.error = null
      state.isInterruption = false
      void agentAPI.cancel(state.sessionId, activeRunId)
      // 不添加系统消息
    },

    // 重新分析
    async restart() {
      this.reset()
    }
  }
})

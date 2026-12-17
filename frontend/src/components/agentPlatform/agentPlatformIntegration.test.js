import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const readSource = relativePath => readFile(new URL(relativePath, import.meta.url), 'utf8')

test('sidebar exposes the agent platform as a primary action', async () => {
  const source = await readSource('../AssistantSidebar.vue')

  assert.match(source, /agent-platform/)
  assert.match(source, /智能体平台/)
  assert.match(source, /platformEntryLabel/)
  assert.match(source, /<p class="module-title">\{\{ platformEntryLabel \}\}<\/p>/)
  assert.doesNotMatch(source, /<p class="module-title">新建对话<\/p>/)
  assert.doesNotMatch(source, /id: 'restart-session'/)
  assert.doesNotMatch(source, /<span>智能体平台<\/span>/)
  assert.doesNotMatch(source, /agent-platform-btn|new-session-btn/)
  assert.doesNotMatch(source, /linear-gradient\(135deg/)
})

test('sidebar exposes project-configured agent mode entries that switch the chat mode', async () => {
  const sidebar = await readSource('../AssistantSidebar.vue')
  const analysisView = await readSource('../../views/ReactAnalysisView.vue')

  assert.match(sidebar, /const SIDEBAR_AGENT_MODE_ENTRIES = \{[\s\S]*query: \{ action: 'query-dashboard', title: '智能问数'/)
  assert.match(sidebar, /knowledge: \{ action: 'knowledge-qa', title: '知识问答'/)
  assert.match(sidebar, /expert: \{ action: 'expert-analysis', title: '专家分析'/)
  assert.match(sidebar, /projectConfig\.sidebarAgentModes/)
  assert.match(sidebar, /sidebarAgentModeEntries/)
  assert.doesNotMatch(sidebar, /quick-entry-flyout|handleQuickEntrySelect/)
  assert.match(sidebar, /import \{[^}]*getAgentMode[^}]*\} from '@\/config\/agentModes\.js'/)
  assert.match(sidebar, /id: 'query-dashboard',[\s\S]*name: '智能问数'/)
  assert.match(sidebar, /queryDashboardMode[\s\S]*'jiangsu_query'[\s\S]*'query'/)
  assert.match(analysisView, /case 'query-dashboard':[\s\S]*store\.enterModeConversation\(queryAgentMode\)/)
  assert.match(analysisView, /queryAgentMode = .*'jiangsu_query'.*'query'/)
  assert.match(analysisView, /case 'knowledge-qa':[\s\S]*store\.switchMode\('knowledge'\)/)
  assert.match(analysisView, /case 'expert-analysis':[\s\S]*store\.switchMode\('expert'\)/)
})

test('sidebar moves system management entries into the bottom user settings menu', async () => {
  const source = await readSource('../AssistantSidebar.vue')

  assert.match(source, /useAuthStore/)
  assert.match(source, /class="user-settings-footer"/)
  assert.match(source, /class="user-settings-menu"/)
  assert.match(source, /role="menu"/)
  assert.match(source, /:aria-expanded="settingsMenuOpen"/)
  assert.match(source, /userDisplayName/)
  assert.match(source, /settingsModules/)
  assert.match(source, /const SETTINGS_MODULE_IDS = Object\.freeze\(\[[\s\S]*'session-history'[\s\S]*'skills-management'[\s\S]*'scheduled-tasks'[\s\S]*'tools-management'[\s\S]*'file-manager'[\s\S]*'fetchers'/)
  assert.doesNotMatch(source.match(/const SETTINGS_MODULE_IDS = Object\.freeze\(\[([\s\S]*?)\]\)/)?.[1] || '', /'knowledge-base'/)
  assert.match(source, /document\.addEventListener\('pointerdown'/)
  assert.match(source, /event\.key === 'Escape'/)
  assert.match(source, /handleSettingsSelect/)
  assert.match(source, /settingsMenuOpen\.value = false/)
})

test('data, scheduled task and social management settings open their connected panels', async () => {
  const analysisView = await readSource('../../views/ReactAnalysisView.vue')

  assert.match(analysisView, /case 'fetchers':[\s\S]*showManagementPanel\('fetchers'\)[\s\S]*refreshFetcherStatus/)
  assert.match(analysisView, /case 'scheduled-tasks':[\s\S]*showManagementPanel\('scheduled-tasks'\)[\s\S]*refreshScheduledTasks/)
})

test('agent platform supports project-selected scene, environment grid and coordinator layouts', async () => {
  const source = await readSource('./AgentPlatform.vue')

  assert.match(source, /projectConfig\.agentModeIds/)
  assert.match(source, /projectConfig\.agentPlatformLayout/)
  assert.match(source, /<CoordinatorHome/)
  assert.match(source, /isCoordinatorLayout/)
  assert.match(source, /class="scene-stack"/)
  assert.match(source, /class="agent-grid"/)
})

test('coordinator agent catalog is grouped by capability type', async () => {
  const source = await readSource('../coordinator/CoordinatorHome.vue')
  const platform = await readSource('./AgentPlatform.vue')

  assert.match(source, /aria-label="智能体类型"/)
  assert.match(source, /props\.scenes/)
  assert.match(source, /agentGroups/)
  assert.match(source, /v-for="group in agentGroups"/)
  // 江苏专属 coordinator 布局同样执行助手卡片过滤：苏环智管首页目录
  // 只消费过滤后的 platformAgents，未过滤列表不得透传给 CoordinatorHome。
  assert.match(platform, /<CoordinatorHome[\s\S]*?:agents="platformAgents"/)
  assert.doesNotMatch(platform, /<CoordinatorHome[\s\S]*?:agents="agents"/)
})

test('agent platform hides the assistant card when the floating assistant is the unified entry', async () => {
  const source = await readSource('./AgentPlatform.vue')
  const policy = await readSource('./platformCardPolicy.js')

  assert.match(source, /filterPlatformAgentCards\(/)
  assert.match(source, /assistantFloating: projectConfig\.hasFeature\('assistant_floating'\)/)
  assert.match(source, /platformAgents\.length/)
  assert.doesNotMatch(source, /v-for="agent in agents"/)
  assert.match(source, /platformAgents\.value\.find\(agent => agent\.id === mode\)/)
  assert.match(policy, /agent\.id !== 'assistant'/)
})

test('sidebar navigation omits work resource and system group labels', async () => {
  const source = await readSource('../AssistantSidebar.vue')

  assert.doesNotMatch(source, /module-group-title/)
  assert.doesNotMatch(source, /title: '(工作|资源|系统)'/)
})

test('primary sidebar navigation sits outside the independently scrolling recent sessions area', async () => {
  const source = await readSource('../AssistantSidebar.vue')
  const moduleListIndex = source.indexOf('<div class="module-list">')
  const scrollAreaIndex = source.indexOf('<div class="sidebar-scroll-area">')
  const recentSessionsIndex = source.indexOf('class="recent-sessions-section"')

  assert.ok(moduleListIndex >= 0)
  assert.ok(scrollAreaIndex >= 0)
  assert.ok(recentSessionsIndex >= 0)
  assert.ok(moduleListIndex < scrollAreaIndex)
  assert.ok(scrollAreaIndex < recentSessionsIndex)
  assert.match(source, /\.module-list \{[\s\S]*flex: 0 0 auto/)
})

test('recent conversations expose separate case-library and IM conversation views', async () => {
  const source = await readSource('../AssistantSidebar.vue')

  assert.match(source, /CONVERSATION_LIST_VIEW/)
  assert.match(source, /toggleConversationView\(CONVERSATION_LIST_VIEW\.CASES\)/)
  assert.match(source, /toggleConversationView\(CONVERSATION_LIST_VIEW\.IM\)/)
  assert.match(source, /title="查看IM对话"/)
  assert.match(source, /\[CONVERSATION_LIST_VIEW\.IM\]: 'IM对话'/)
})

test('session history applies the shared scheduled-conversation exclusion policy', async () => {
  const source = await readSource('../../composables/reactAnalysis/useSessionManagement.js')
  const legacyManager = await readSource('../SessionManager.vue')

  assert.match(source, /filterConversationHistory/)
  assert.match(source, /return filterConversationHistory\(Array\.from\(byId\.values\(\)\)\)/)
  assert.match(legacyManager, /filterConversationHistory/)
  assert.match(legacyManager, /sessions\.value = filterConversationHistory\(response\.sessions \|\| \[\]\)/)
  assert.match(legacyManager, /reconcileConversationHistoryStats\(data, sessions\.value\)/)
})

test('session restore does not replace the current chat with an empty persisted transcript', async () => {
  const source = await readSource('../../composables/reactAnalysis/useConversationActions.js')

  const guardIndex = source.indexOf("throw new Error('该历史会话没有可恢复的消息")
  const resetIndex = source.indexOf('store.reset()', guardIndex)
  assert.ok(guardIndex >= 0)
  assert.ok(resetIndex > guardIndex)
  assert.match(source, /if \(hasRestorableLocalState\(store\.sessionStates\?\.\[sessionId\]\)\)/)
  assert.match(source, /if \(!hasRestorableLocalState\(localSessionState\)\) return false/)
})

test('primary sidebar actions share one uniform spacing system', async () => {
  const source = await readSource('../AssistantSidebar.vue')

  assert.match(source, /<div class="primary-navigation">/)
  assert.match(source, /\.primary-navigation \{[\s\S]*gap: 4px/)
  assert.match(source, /\.new-session-section \{[\s\S]*padding-bottom: 0;[\s\S]*margin-bottom: 0;[\s\S]*gap: 4px/)
  assert.match(source, /\.module-list \{[\s\S]*gap: 4px/)
  assert.match(source, /\.module-group \{[\s\S]*gap: 4px/)
})

test('primary sidebar collapses to an icon rail on small screens', async () => {
  const source = await readSource('../AssistantSidebar.vue')

  assert.match(source, /@media \(max-width: 760px\)/)
  assert.match(source, /\.assistant-sidebar,[\s\S]*\.assistant-sidebar\.collapsed[\s\S]*width: 60px/)
  assert.match(source, /\.sidebar-header \.header-title-wrapper,[\s\S]*display: none/)
  assert.match(source, /\.recent-sessions-section,[\s\S]*\.user-identity[\s\S]*display: none/)
})

test('knowledge management is primary while remaining management entries live in user settings', async () => {
  const source = await readSource('../AssistantSidebar.vue')
  const settingsIds = source.match(/const SETTINGS_MODULE_IDS = Object\.freeze\(\[([\s\S]*?)\]\)/)?.[1] || ''
  const primaryNavigation = source.slice(
    source.indexOf('<div class="primary-navigation">'),
    source.indexOf('<div class="sidebar-scroll-area">')
  )

  for (const moduleId of [
    'session-history',
    'skills-management',
    'scheduled-tasks',
    'file-manager'
  ]) {
    assert.match(settingsIds, new RegExp(`'${moduleId}'`))
  }
  assert.doesNotMatch(settingsIds, /'knowledge-base'/)
  assert.match(primaryNavigation, /handleModuleSelect\('knowledge-base'\)/)
  assert.match(primaryNavigation, /<p class="module-title">知识管理<\/p>/)
})

test('main layout switches between agent platform and chat workspace', async () => {
  const source = await readSource('../reactAnalysis/MainLayout.vue')

  assert.match(source, /workspace === 'platform'/)
  assert.match(source, /<AgentPlatform/)
  assert.match(source, /:scheduled-tasks="taskWorkspaceEntries"/)
  assert.match(source, /@select-task="handleTaskWorkspaceSelect"/)
  assert.match(source, /emit\('sidebar-action', \{ type: 'task-workspace', taskId: task\.task_id \}\)/)
  assert.doesNotMatch(source, /AgentWorkspaceHeader/)
  assert.match(source, /:agent-mode="agentMode"/)
  assert.match(source, /select-agent/)
})

// 2026-11-05 收敛：coordinator-submit 链与关键词路由处理器随本地 Dock 一起退役，
// 浮窗快捷提问在共享面板内直接走 assistant 入口，契约由
// coordinatorConversationIntegration.test.js 的收敛用例守护。

test('chat workspace passes the selected agent to the welcome area for every agent mode', async () => {
  const chatArea = await readSource('../reactAnalysis/ChatArea.vue')
  const mainLayout = await readSource('../reactAnalysis/MainLayout.vue')

  assert.match(chatArea, /agentMode:/)
  assert.match(chatArea, /:agent-mode="agentMode"/)
  assert.doesNotMatch(mainLayout, /QueryDashboardWorkspace/)
  assert.doesNotMatch(mainLayout, /agentMode === 'query'/)
})

test('analysis view defaults to the platform and opens chat through explicit flows', async () => {
  const source = await readSource('../../views/ReactAnalysisView.vue')

  // 默认（项目未声明 assistant_landing）仍落平台门户；声明后登录直达助手聊天页。
  assert.match(source, /\(route\.query\.assistant === '1' \|\| projectConfig\.assistantLanding\) \? 'chat' : 'platform'/)
  assert.match(source, /applyAssistantLanding/)
  assert.match(source, /resolveAgentSelection/)
  assert.match(source, /workspace\.value = 'chat'/)
  assert.match(source, /workspace\.value = 'platform'/)
  assert.match(source, /route\.params\.id/)
  assert.match(source, /watch\(\s*\(\) => \[route\.params\.id, route\.query\.assistant\]/)
  assert.match(source, /queueRouteSessionRestore/)
  assert.match(source, /router\.replace\(\{ name: 'analysis' \}\)/)
})

test('new task defaults to the project default agent on the platform and preserves the active chat mode', async () => {
  const source = await readSource('../../views/ReactAnalysisView.vue')

  assert.doesNotMatch(source, /请先选择一个智能体/)
  assert.match(source, /resolveProjectDefaultAgentMode\(projectConfig, AGENT_MODE_IDS\)/)
  assert.match(source, /const newTaskMode = actionId === 'restart-session'[\s\S]*workspace\.value === 'platform' \? defaultAgentMode : store\.currentMode/)
  assert.match(source, /if \(newTaskMode !== store\.currentMode\) store\.switchMode\(newTaskMode\)/)
  assert.match(source, /store\.restart\(\)/)
})

test('sidebar offers new task as the assistant quick entry ahead of the agent platform', async () => {
  const sidebar = await readSource('../AssistantSidebar.vue')
  const analysisView = await readSource('../../views/ReactAnalysisView.vue')
  const sessionManagement = await readSource('../../composables/reactAnalysis/useSessionManagement.js')
  const conversationActions = await readSource('../../composables/reactAnalysis/useConversationActions.js')
  const manifest = await readSource('../../../scripts/projectManifest.mjs')

  // 仅项目在 sidebar_agent_modes 声明 assistant 时出现，未声明的项目侧栏零变化。
  assert.match(manifest, /SIDEBAR_AGENT_MODE_IDS = new Set\(\[[^\]]*'assistant'[^\]]*\]\)/)
  assert.match(sidebar, /assistant: \{ action: 'new-task', title: '新建任务', icon: 'new-task' \}/)
  assert.match(sidebar, /const newTaskEntry = sidebarAgentEntries\.find\(mode => mode\.id === 'assistant'\) \|\| null/)
  assert.match(sidebar, /sidebarAgentEntries\.filter\(mode => mode\.id !== 'assistant'\)/)
  assert.match(sidebar, /'new-task': `/)

  // 固定排在平台入口之前。
  const newTaskIndex = sidebar.indexOf('v-if="newTaskEntry"')
  const platformIndex = sidebar.indexOf("isActive('agent-platform')")
  assert.ok(newTaskIndex >= 0)
  assert.ok(platformIndex > newTaskIndex)

  // 点击直达助手模式的新对话：切助手模式、重置会话、回到综合入口。
  assert.match(analysisView, /case 'new-task':[\s\S]*store\.switchMode\('assistant'\)[\s\S]*store\.restart\(\)[\s\S]*resetAssistantEntryToGeneral\(\)/)
  // 从历史会话页发起时回到新对话页路由，并作废进行中的会话恢复。
  assert.match(analysisView, /router\.push\(\{ name: 'analysis' \}\)/)
  assert.match(analysisView, /cancelPendingRestore\(\)/)
  assert.match(conversationActions, /const cancelPendingRestore = \(\) => \{ restoreRequestToken \+= 1 \}/)
  assert.match(sessionManagement, /cancelPendingRestore/)
  // 聊天区显示助手对话时高亮「新建任务」。
  assert.match(analysisView, /return 'new-task'/)
  assert.match(analysisView, /:active-module="sidebarActiveModule"/)
  // 视图必须绑定 router（历史会话页发起新建任务要回到新对话页路由）。
  assert.match(analysisView, /const route = useRoute\(\)\s*\nconst router = useRouter\(\)/)
  // 从其他模式切进助手不会重挂载消息区，需补拉一次入口清单以渲染首屏胶囊。
  assert.match(analysisView, /if \(!assistantEntryStore\.entries\.length\) void loadAssistantEntries\(\)/)
})

test('conversation workspace no longer exposes inline agent mode switching', async () => {
  const inputBox = await readSource('../InputBox.vue')
  const chatArea = await readSource('../reactAnalysis/ChatArea.vue')
  const mainLayout = await readSource('../reactAnalysis/MainLayout.vue')
  const analysisView = await readSource('../../views/ReactAnalysisView.vue')

  for (const source of [inputBox, chatArea, mainLayout, analysisView]) {
    assert.doesNotMatch(source, /AgentModeSelector/)
  }
  for (const source of [inputBox, chatArea, mainLayout, analysisView]) {
    assert.doesNotMatch(source, /update:agentMode|update:agent-mode/)
  }
})

test('workspace approval stays inline above the composer and scoped to the active session', async () => {
  const prompt = await readSource('../reactAnalysis/dialogs/AgentInteractionDialog.vue')
  const chatArea = await readSource('../reactAnalysis/ChatArea.vue')
  const store = await readSource('../../stores/reactStore.js')

  const promptIndex = chatArea.indexOf('<AgentInteractionDialog')
  const inputIndex = chatArea.indexOf('<InputBox')
  assert.ok(promptIndex >= 0)
  assert.ok(inputIndex > promptIndex)
  assert.doesNotMatch(prompt, /interaction-overlay|position:\s*fixed|aria-modal/)
  assert.match(prompt, /class="interaction-strip"/)
  assert.match(store, /pendingInteraction:\s*null/)
  assert.match(store, /targetState\.pendingInteraction = data \|\| null/)
  assert.match(store, /pendingRequest\.resume_after_approval !== false/)
  assert.match(store, /queuedAlreadyShown:\s*true/)
})

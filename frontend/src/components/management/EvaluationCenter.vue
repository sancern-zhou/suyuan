<template>
  <section class="management-panel evaluation-center">
    <header class="center-header">
      <div class="header-title">
        <h2>智能体评测中心</h2>
        <span class="count-chip">诊断复评 · 问数评测 · 调用轨迹</span>
      </div>
      <button type="button" class="close-btn" title="返回聊天" @click="$emit('close')">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="m6 6 12 12M18 6 6 18" />
        </svg>
        <span>返回聊天</span>
      </button>
    </header>

    <nav v-if="isAdmin" class="center-tabs" role="tablist" aria-label="智能体评测中心页签">
      <button v-for="tab in tabs" :key="tab.id" type="button" role="tab"
              class="center-tab" :class="{ active: activeTab === tab.id }"
              :aria-selected="activeTab === tab.id"
              @click="selectTab(tab.id)">
        {{ tab.label }}
      </button>
    </nav>

    <p v-if="!isAdmin" class="alert permission-alert" role="alert">无权限访问智能体评测中心，请使用管理员账号。</p>

    <div v-else class="center-content">
      <template v-for="tab in tabs" :key="`panel-shell-${tab.id}`">
        <div v-if="tab.id === 'experiments' || tab.panelId" v-show="activeTab === tab.id" class="tab-content" role="tabpanel">
          <!-- 诊断复评与问数子视图共用「评测实验」页签 -->
          <template v-if="tab.id === 'experiments'">
            <nav class="sub-tabs" role="tablist" aria-label="评测实验子视图">
              <button type="button" role="tab" class="sub-tab" :class="{ active: experimentSubtab === 'diagnostic' }"
                      :aria-selected="experimentSubtab === 'diagnostic'"
                      @click="selectExperimentSubtab('diagnostic')">诊断复评</button>
              <button type="button" role="tab" class="sub-tab" :class="{ active: experimentSubtab === 'query' }"
                      :aria-selected="experimentSubtab === 'query'"
                      @click="selectExperimentSubtab('query')">问数评测</button>
            </nav>
            <div v-show="experimentSubtab === 'query'" class="sub-panel">
              <QueryExperimentsPanel
                v-if="visited.queryExperiments"
                :key="`${scopeKey}:query-experiments`"
                :active="activeTab === 'experiments' && experimentSubtab === 'query'"
                :preset-dataset-id="queryPreset.datasetId"
                :preset-stage="queryPreset.stage"
                :preset-nonce="queryPreset.nonce"
                @open-dataset="openDataset"
              />
            </div>
          </template>
          <template v-else-if="tab.panelId">
            <component
              :is="tab.component"
              v-if="visited[tab.id]"
              :key="`${scopeKey}:project:${tab.panelId}`"
              :embedded="true"
              :active="activeTab === tab.id"
              @close="$emit('close')"
            />
          </template>
        </div>
      </template>

      <!-- 概览 / 调用轨迹 / 诊断复评共用同一 EvaluationTrajectoryPanel 实例，保留状态与筛选 -->
      <div v-if="visited.trajectoryGroup" v-show="trajectoryGroupVisible" class="tab-content" role="tabpanel">
        <EvaluationTrajectoryPanel
          :key="`${scopeKey}:trajectory`"
          embedded
          :section="sectionForTrajectoryPanel"
          :active="trajectoryGroupVisible"
          :preset-dataset-id="diagnosticPreset.datasetId"
          :preset-dataset-nonce="diagnosticPreset.nonce"
          @close="$emit('close')"
          @navigate-tab="handleNavigateFromTrajectory"
          @open-dataset="openDataset"
        />
      </div>

      <div v-if="visited.datasets" v-show="activeTab === 'datasets'" class="tab-content" role="tabpanel">
        <EvaluationDatasetsPanel
          :key="`${scopeKey}:datasets`"
          :active="activeTab === 'datasets'"
          :open-dataset-id="datasetTarget.datasetId"
          :open-dataset-nonce="datasetTarget.nonce"
          @run-dataset="runDataset"
        />
      </div>
    </div>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { projectPanels } from '@/config/projectPanels.js'
import { projectConfig } from '@/config/projectConfig.js'
import { useAuthStore } from '@/auth/authStore.js'
import { isAdminUser } from '@/components/management/sessionHistoryAccess.js'
import EvaluationDatasetsPanel from './EvaluationDatasetsPanel.vue'
import EvaluationTrajectoryPanel from './EvaluationTrajectoryPanel.vue'
import QueryExperimentsPanel from './QueryExperimentsPanel.vue'

const props = defineProps({
  initialTab: { type: String, default: 'overview' },
})
const emit = defineEmits(['close', 'navigate-tab'])

const BASE_TABS = [
  { id: 'overview', label: '质量概览' },
  { id: 'trajectory', label: '调用轨迹' },
  { id: 'datasets', label: '数据集' },
  { id: 'experiments', label: '评测实验' },
]
const PROJECT_TAB_PREFIX = 'project:'

const auth = useAuthStore()
const isAdmin = computed(() => isAdminUser(auth.user))
const scopeKey = computed(() => `${projectConfig.project}:${auth.user?.id || 'anonymous'}`)

const embeddedPanels = computed(() => {
  if (!isAdmin.value) return []
  return projectPanels.filter(panel => {
    const embed = panel?.evaluationCenter
    if (!embed) return false
    if (panel.adminOnly && !isAdmin.value) return false
    // 中心内再次校验现有模块/特性开关，避免仅依赖入口过滤。
    if (panel.requiredModule && !projectConfig.hasModule?.(panel.requiredModule)) return false
    if (panel.requiredFeature && !projectConfig.hasFeature?.(panel.requiredFeature)) return false
    return true
  })
})

const embeddedTabId = panel => `${PROJECT_TAB_PREFIX}${panel.id}`

const tabs = computed(() => {
  const list = [...BASE_TABS]
  for (const panel of embeddedPanels.value) {
    const embed = panel.evaluationCenter
    const label = typeof embed === 'string'
      ? embed
      : (embed.label || embed.tab || embed.tabLabel || panel.name)
    list.push({
      id: embeddedTabId(panel),
      label: label || panel.name || '项目评测',
      panelId: panel.id,
      component: panel.component,
    })
  }
  return list
})

const activeTab = ref('overview')
const initialTabApplied = ref(false)
const experimentSubtab = ref('diagnostic')
const visited = ref({
  trajectoryGroup: false,
  datasets: false,
  queryExperiments: false,
})
const datasetTarget = ref({ datasetId: '', nonce: 0 })
const queryPreset = ref({ datasetId: '', stage: '', nonce: 0 })
const diagnosticPreset = ref({ datasetId: '', nonce: 0 })

function isAllowedTab(tabId) {
  if (!isAdmin.value) return false
  if (BASE_TABS.some(tab => tab.id === tabId)) return true
  return tabs.value.some(tab => tab.id === tabId)
}

function normalizeTab(tabId) {
  if (!tabId) return 'overview'
  if (BASE_TABS.some(tab => tab.id === tabId)) return tabId
  const direct = embeddedPanels.value.find(panel => embeddedTabId(panel) === tabId)
  if (direct) return embeddedTabId(direct)
  // 旧动作直接把项目面板 ID 作为管理面板 ID 打开，映射到中心内对应页签。
  const legacy = embeddedPanels.value.find(panel => panel.id === tabId)
  if (legacy) return embeddedTabId(legacy)
  return 'overview'
}

function ensureVisited(tabId) {
  if (!tabId) return
  if (tabId === 'overview' || tabId === 'trajectory') visited.value.trajectoryGroup = true
  if (tabId === 'datasets') visited.value.datasets = true
  if (tabId === 'experiments') {
    if (experimentSubtab.value === 'diagnostic') visited.value.trajectoryGroup = true
    else visited.value.queryExperiments = true
  }
  if (String(tabId).startsWith(PROJECT_TAB_PREFIX)) visited.value[tabId] = true
}

function selectTab(tabId) {
  const normalized = normalizeTab(tabId)
  if (!isAdmin.value || !isAllowedTab(normalized)) {
    activeTab.value = isAdmin.value ? 'overview' : ''
    return
  }
  activeTab.value = normalized
  ensureVisited(normalized)
  emit('navigate-tab', normalized)
}

function selectExperimentSubtab(subtab) {
  experimentSubtab.value = subtab === 'query' ? 'query' : 'diagnostic'
  ensureVisited('experiments')
}

const trajectoryGroupVisible = computed(() =>
  isAdmin.value && (activeTab.value === 'overview' || activeTab.value === 'trajectory'
    || (activeTab.value === 'experiments' && experimentSubtab.value === 'diagnostic')))

const sectionForTrajectoryPanel = computed(() => {
  if (activeTab.value === 'overview') return 'overview'
  if (activeTab.value === 'trajectory') return 'trajectory'
  if (activeTab.value === 'experiments' && experimentSubtab.value === 'diagnostic') return 'diagnostic-experiments'
  return 'none'
})

function handleNavigateFromTrajectory(tabId) {
  if (tabId === 'trajectory' && isAllowedTab('trajectory')) {
    activeTab.value = 'trajectory'
    visited.value.trajectoryGroup = true
  }
}

function openDataset(datasetId) {
  if (!datasetId) return
  datasetTarget.value = { datasetId: String(datasetId), nonce: datasetTarget.value.nonce + 1 }
  visited.value.datasets = true
  activeTab.value = 'datasets'
}

function runDataset({ dataset_id: datasetId, stage }) {
  if (!datasetId) return
  visited.value.trajectoryGroup = true
  if (stage === 'context_diagnostics') {
    diagnosticPreset.value = { datasetId: String(datasetId), nonce: diagnosticPreset.value.nonce + 1 }
    experimentSubtab.value = 'diagnostic'
    activeTab.value = 'experiments'
    return
  }
  if (stage === 'query_feedback' || stage === 'query_answer') {
    queryPreset.value = { datasetId: String(datasetId), stage, nonce: queryPreset.value.nonce + 1 }
    experimentSubtab.value = 'query'
    visited.value.queryExperiments = true
    activeTab.value = 'experiments'
  }
}

watch(() => props.initialTab, (tabId) => {
  if (!isAdmin.value) return
  const normalized = normalizeTab(tabId)
  activeTab.value = normalized
  initialTabApplied.value = true
  ensureVisited(normalized)
}, { immediate: true })

watch(() => [auth.user?.id, projectConfig.project], () => {
  // 用户或项目变化：清空各子面板缓存、预选与筛选状态。
  visited.value = { trajectoryGroup: false, datasets: false, queryExperiments: false }
  datasetTarget.value = { datasetId: '', nonce: datasetTarget.value.nonce + 1 }
  queryPreset.value = { datasetId: '', stage: '', nonce: queryPreset.value.nonce + 1 }
  diagnosticPreset.value = { datasetId: '', nonce: diagnosticPreset.value.nonce + 1 }
  experimentSubtab.value = 'diagnostic'
  initialTabApplied.value = false
  activeTab.value = isAdmin.value ? normalizeTab(props.initialTab) : ''
  initialTabApplied.value = isAdmin.value
  ensureVisited(activeTab.value)
})

watch([isAdmin, embeddedPanels], () => {
  if (!isAdmin.value) {
    activeTab.value = ''
    initialTabApplied.value = false
    return
  }
  if (!initialTabApplied.value || !isAllowedTab(activeTab.value)) {
    activeTab.value = normalizeTab(props.initialTab)
    initialTabApplied.value = true
  }
  ensureVisited(activeTab.value)
})

onBeforeUnmount(() => {
  visited.value = { trajectoryGroup: false, datasets: false, queryExperiments: false }
})
</script>

<style scoped>
.evaluation-center { height: 100%; min-height: 0; display: flex; flex-direction: column; background: var(--bg-container, #fff); overflow: hidden; }
.center-header { flex: 0 0 auto; display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 18px; border-bottom: 1px solid var(--border-2, #e8e8e8); }
.header-title { display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap; }
.header-title h2 { margin: 0; font-size: 15px; }
.count-chip { padding: 1px 8px; border-radius: 10px; background: var(--bg-muted, #f2f3f5); font-size: 11px; color: var(--text-2, #666); white-space: nowrap; }
.close-btn { display: inline-flex; align-items: center; gap: 4px; border: 1px solid var(--border-2, #e8e8e8); background: var(--bg-container, #fff); color: inherit; border-radius: 4px; padding: 4px 8px; font: inherit; font-size: 12px; cursor: pointer; white-space: nowrap; }
.close-btn svg { width: 14px; height: 14px; fill: none; stroke: currentColor; stroke-width: 1.8; }
.center-tabs { flex: 0 0 auto; display: flex; align-items: center; gap: 4px; padding: 0 14px; border-bottom: 1px solid var(--border-2, #e8e8e8); overflow-x: auto; overflow-y: hidden; white-space: nowrap; -webkit-overflow-scrolling: touch; }
.center-tab { flex: 0 0 auto; border: none; border-bottom: 2px solid transparent; background: transparent; color: var(--text-2, #666); padding: 9px 12px; font: inherit; font-size: 13px; cursor: pointer; }
.center-tab:hover { color: var(--text-1, #333); }
.center-tab.active { color: var(--color-primary, #1890ff); border-bottom-color: var(--color-primary, #1890ff); font-weight: 600; }
.center-content { flex: 1 1 auto; min-height: 0; overflow: auto; }
.tab-content { min-width: 0; }
.tab-content :deep(.management-panel.embedded) { height: auto; overflow: visible; }
.sub-tabs { display: flex; gap: 4px; padding: 10px 18px 0; border-bottom: 1px solid var(--border-1, #f0f0f0); }
.sub-tab { border: none; border-bottom: 2px solid transparent; background: transparent; color: var(--text-2, #666); padding: 6px 10px; font: inherit; font-size: 12px; cursor: pointer; }
.sub-tab.active { color: var(--color-primary, #1890ff); border-bottom-color: var(--color-primary, #1890ff); font-weight: 600; }
.sub-panel-hint { padding: 4px 18px; }
.muted { color: var(--text-3, #999); font-size: 11px; }
.alert { margin: 12px 18px; padding: 8px 10px; border-radius: 4px; background: var(--color-danger-bg, #fff0ef); color: #a52e29; font-size: 12px; }
@media (max-width: 720px) {
  .center-header { padding: 10px 12px; }
  .center-tabs { padding: 0 8px; }
  .close-btn span { display: none; }
}
</style>

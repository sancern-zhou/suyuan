import { computed, inject, reactive, ref, watch } from 'vue'
import {
  countByStage,
  defaultLayout,
  filterByStage,
  nextActionableId,
  nextId,
  normalizeItems,
  normalizeStageFilter,
  prevId,
  readLayout,
  sanitizeLayout,
  sortItems,
  visibleTabs,
  writeLayout
} from './workbenchCore.js'

export const WORKBENCH_CONTEXT = Symbol('workbench')

// 默认队列每页条数。场景的 fetch 可以忽略分页一次返回全部，骨架按返回的 total 判断是否还有下一页。
export const WORKBENCH_PAGE_SIZE = 50

function defaultStorage() {
  try {
    return globalThis.localStorage ?? null
  } catch {
    // 浏览器禁用站点存储时，访问 localStorage 本身就会抛错。
    return null
  }
}

// 每个工作台一份状态，由 WorkbenchFrame 创建并提供给各区域。区域通过
// useWorkbenchContext 取用，不各自保存导航状态。
export function useWorkbench(definition, { storage = defaultStorage(), initialFilters = {}, initialStage = '' } = {}) {
  const items = ref([])
  const total = ref(0)
  const page = ref(1)
  // 场景显式给出的各阶段数量；服务端分页时本页统计不出其他阶段的数量。
  const reportedCounts = ref(null)
  const loading = ref(false)
  const error = ref('')
  const deciding = ref(false)
  // 场景的筛选项可以声明 initial（值或函数）作为默认条件，例如时间默认最近一周。
  // 从历史入口带编号直达某个工作项时（initialFilters 非空）不叠加默认，免得目标项被默认条件筛掉。
  const filterDefaults = Object.keys(initialFilters).length ? {} : Object.fromEntries(
    (definition.queue?.filters || [])
      .filter(filter => filter.initial !== undefined)
      .map(filter => [filter.key, typeof filter.initial === 'function' ? filter.initial() : filter.initial])
  )
  const filters = ref({ ...filterDefaults, ...initialFilters })
  const stageFilter = ref(normalizeStageFilter(initialStage))
  const currentId = ref(null)
  const retainedItem = ref(null)
  const activeTabId = ref(null)
  // 打开页签时随带的上下文，例如从"关联任务"的某一张卡片进入时，那一张任务。
  // 它属于打开时的那个工作项：换了工作项或关闭页签就清空。
  const tabPayload = ref(null)
  const layout = ref(readLayout(storage, definition.id))
  // 只认最后一次发出的取数请求，避免快速切换筛选时先发的慢请求覆盖后发的结果。
  let loadSeq = 0

  const sortedItems = computed(() => sortItems(items.value))
  const visibleItems = computed(() => filterByStage(sortedItems.value, stageFilter.value))
  const pageCount = computed(() => Math.max(1, Math.ceil(total.value / WORKBENCH_PAGE_SIZE)))
  const currentItem = computed(() => visibleItems.value.find(item => item.subjectId === currentId.value)
    || (retainedItem.value?.subjectId === currentId.value ? retainedItem.value : null))
  const position = computed(() => visibleItems.value.findIndex(item => item.subjectId === currentId.value) + 1)
  const hasPrev = computed(() => position.value > 1 || page.value > 1)
  const hasNext = computed(() => (position.value > 0 && position.value < visibleItems.value.length) || page.value < pageCount.value)
  const counts = computed(() => ({ ...countByStage(items.value), ...(reportedCounts.value || {}) }))
  const tabs = computed(() => visibleTabs(definition.tabs, currentItem.value))
  const activeTab = computed(() => tabs.value.find(tab => tab.id === activeTabId.value) || null)

  // 当前项换了以后，原来打开的页签可能对新的项不可用。
  watch(tabs, list => {
    if (!list.some(tab => tab.id === activeTabId.value)) {
      activeTabId.value = null
      tabPayload.value = null
    }
  })
  watch(currentId, () => {
    tabPayload.value = null
  })

  // 首选的项还在就选它；否则保留当前项；再否则落到队列首位。
  function settleSelection(preferredId) {
    const list = visibleItems.value
    const contains = id => id != null && list.some(item => item.subjectId === id)
    if (contains(preferredId)) {
      currentId.value = preferredId
      return
    }
    if (contains(currentId.value)) return
    currentId.value = list[0]?.subjectId ?? null
  }

  async function load({ preferredId, retainSelection = false } = {}) {
    if (retainSelection && loading.value) return
    const seq = ++loadSeq
    loading.value = true
    error.value = ''
    if (!retainSelection) retainedItem.value = null
    try {
      const result = await definition.queue.fetch({
        filters: { ...filters.value },
        stage: stageFilter.value,
        offset: (page.value - 1) * WORKBENCH_PAGE_SIZE,
        limit: WORKBENCH_PAGE_SIZE
      })
      if (seq !== loadSeq) return
      const normalized = normalizeItems(result?.items, definition.queue)
      // 后台刷新可能把正在阅读的项移出当前筛选或页。保留详情，直到用户主动换项。
      const selected = retainSelection ? currentItem.value : null
      retainedItem.value = selected && !normalized.some(item => item.subjectId === selected.subjectId) ? selected : null
      items.value = normalized
      total.value = Number.isInteger(result?.total) && result.total >= 0 ? result.total : normalized.length
      reportedCounts.value = result?.counts && typeof result.counts === 'object' ? { ...result.counts } : null
      // 重新取数后当前页可能已经不存在，回到末页重新取。
      if (page.value > pageCount.value) {
        page.value = pageCount.value
        loading.value = false
        return load({ preferredId, retainSelection })
      }
      if (!selected) settleSelection(preferredId)
    } catch (cause) {
      if (seq !== loadSeq) return
      // 取数失败时保留上一次的列表并显式报错：刷新失败不该让正在处理的项消失。
      error.value = cause?.message || String(cause)
    } finally {
      if (seq === loadSeq) loading.value = false
    }
  }

  async function changePage(target) {
    page.value = Math.min(pageCount.value, Math.max(1, target))
    await load()
  }

  function select(subjectId) {
    if (visibleItems.value.some(item => item.subjectId === subjectId)) currentId.value = subjectId
  }

  async function next() {
    const following = nextId(visibleItems.value, currentId.value)
    if (following) {
      currentId.value = following
      return
    }
    // 本页已到末尾且还有下一页时接着翻页，连续处理不因分页中断。
    if (page.value < pageCount.value) await changePage(page.value + 1)
  }

  async function prev() {
    const preceding = prevId(visibleItems.value, currentId.value)
    if (preceding) {
      currentId.value = preceding
      return
    }
    if (page.value > 1) {
      await changePage(page.value - 1)
      currentId.value = visibleItems.value.at(-1)?.subjectId ?? null
    }
  }

  async function setFilters(patch) {
    // A cross-stage filter (e.g. unresolved exceptions) must not silently
    // intersect the user's previous stage selection.
    if (definition.queue.filters?.some(filter => filter.resetStage && patch[filter.key])) {
      stageFilter.value = ''
    }
    filters.value = { ...filters.value, ...patch }
    page.value = 1
    await load()
  }

  async function setStageFilter(value) {
    for (const filter of definition.queue.filters || []) {
      if (filter.resetStage && filters.value[filter.key]) filters.value[filter.key] = ''
    }
    stageFilter.value = normalizeStageFilter(value)
    page.value = 1
    await load()
  }

  // 处置后的默认流程：刷新队列并进入下一条仍等人的项。场景的 afterDecide
  // 可以返回 { advance: false } 留在原项。
  async function onDecided(result) {
    const item = currentItem.value
    if (!item) return
    deciding.value = true
    try {
      const outcome = definition.afterDecide ? await definition.afterDecide(item, result) : undefined
      // 去向要在刷新前按处置前的队列算好：刚处置的项退出默认视图后，就找不到它原来的位置了。
      const target = outcome?.advance === false ? item.subjectId : nextActionableId(visibleItems.value, item.subjectId)
      await load({ preferredId: target })
    } finally {
      deciding.value = false
    }
  }

  function reportError(message) {
    error.value = message
  }

  // payload 是随页签交给页签组件的上下文，见 WorkbenchFrame。
  function openTab(tabId, payload = null) {
    if (tabs.value.some(tab => tab.id === tabId)) {
      activeTabId.value = tabId
      tabPayload.value = payload
    }
  }

  function closeTab() {
    activeTabId.value = null
    tabPayload.value = null
  }

  function setLayout(patch) {
    layout.value = sanitizeLayout({ ...layout.value, ...patch })
    writeLayout(storage, definition.id, layout.value)
  }

  function toggleQueue() {
    setLayout({ queueCollapsed: !layout.value.queueCollapsed })
  }

  function resetLayout() {
    layout.value = defaultLayout()
    writeLayout(storage, definition.id, layout.value)
  }

  return reactive({
    items,
    total,
    page,
    pageCount,
    loading,
    error,
    deciding,
    filters,
    stageFilter,
    currentId,
    currentItem,
    position,
    hasPrev,
    hasNext,
    counts,
    tabs,
    activeTabId,
    activeTab,
    tabPayload,
    layout,
    visibleItems,
    load,
    changePage,
    select,
    next,
    prev,
    setFilters,
    setStageFilter,
    onDecided,
    reportError,
    openTab,
    closeTab,
    setLayout,
    toggleQueue,
    resetLayout
  })
}

// 骨架的区域组件与场景的替换队列组件都用它取当前工作台的状态。
export function useWorkbenchContext() {
  const context = inject(WORKBENCH_CONTEXT)
  if (!context) throw new Error('工作台区域组件只能渲染在 WorkbenchFrame 内部')
  return context
}

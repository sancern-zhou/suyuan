<template>
  <section :class="['workbench', { 'is-dragging': dragging }]" aria-label="工作台" data-workbench-active>
    <!-- chrome: 'compact'（场景定义）不渲染工作台标题行与工作项工具行：
         这两行约 100px，审核工作台把首屏整段留给时间线；工作项的身份与状态由场景面板自己展示，
         队列侧栏仍在（换条、筛选都在队列里），附属材料页签由场景面板动作打开 -->
    <header v-if="!compact" class="wb-header">
      <div class="wb-heading">
        <h1 class="wb-title">{{ definition.title }}</h1>
        <span class="wb-count" :class="{ 'is-urgent': wb.counts.review > 0 }">待我处理 {{ wb.counts.review }}</span>
        <span v-if="wb.total > 0" class="wb-total">共 {{ wb.total }} 条</span>
      </div>
      <nav v-if="others.length" class="wb-switch" aria-label="切换工作台">
        <button
          v-for="other in others"
          :key="other.id"
          type="button"
          class="wb-switch-btn"
          @click="$emit('switch', other.id)"
        >{{ other.title }}</button>
      </nav>
      <button type="button" class="wb-tool" :disabled="wb.loading" @click="wb.load()">{{ wb.loading ? '加载中…' : '刷新' }}</button>
    </header>

    <p v-if="wb.error" class="wb-error" role="alert">
      <span>{{ wb.error }}</span>
      <button type="button" @click="wb.load()">重试</button>
    </p>

    <div ref="bodyRef" class="wb-body">
      <!-- 队列优先场景（queue.first）不使用左侧队列栏/浮层，队列页与顶部下拉在 main 内渲染 -->
      <template v-if="!queueFirst">
      <!-- 队列浮层模式（场景声明 queue.overlay）：左侧不再固定占栏，触发器悬停展开、点击固定，
           选中工作项或 Esc 后自动收起；左栏空间让给场景面板（如原始工单内容） -->
      <div
        v-if="queueOverlay"
        class="wb-queue-overlay"
        @pointerenter="cancelQueueClose"
        @pointerleave="scheduleQueueClose"
      >
        <button
          type="button"
          class="wb-queue-trigger"
          :aria-expanded="queueOpen"
          aria-label="工作项队列"
          @pointerenter="openQueue()"
          @click="toggleQueuePin"
        >队列 <em>{{ wb.visibleItems.length }}</em></button>
        <div
          v-if="queueOpen"
          class="wb-queue-pop"
          :style="queueOverlayStyle"
          role="dialog"
          aria-label="工作项队列"
          @keydown.esc.stop="closeQueue"
          @click="onQueueClick"
        >
          <component
            :is="definition.queue.component"
            v-if="definition.queue.component"
          />
          <WorkbenchQueue
            v-else
            :filters="definition.queue.filters || []"
            :columns="definition.queue.columns || []"
            :row-actions="definition.queue.rowActions || []"
            :stage-labels="definition.queue.stageLabels || null"
          />
        </div>
      </div>
      <aside
        v-else
        :class="['wb-queue', { 'is-collapsed': wb.layout.queueCollapsed }]"
        :style="queueStyle"
        aria-label="工作项队列"
      >
        <div class="wb-queue-head">
          <button
            type="button"
            class="wb-fold"
            :aria-expanded="!wb.layout.queueCollapsed"
            :title="wb.layout.queueCollapsed ? '展开队列' : '收起队列'"
            @click="wb.toggleQueue()"
          >{{ wb.layout.queueCollapsed ? '»' : '«' }}</button>
          <span v-if="!wb.layout.queueCollapsed" class="wb-queue-title">队列 <em>{{ wb.visibleItems.length }}</em></span>
        </div>
        <component
          :is="definition.queue.component"
          v-if="!wb.layout.queueCollapsed && definition.queue.component"
        />
        <WorkbenchQueue
          v-else-if="!wb.layout.queueCollapsed"
          :filters="definition.queue.filters || []"
          :columns="definition.queue.columns || []"
          :row-actions="definition.queue.rowActions || []"
          :stage-labels="definition.queue.stageLabels || null"
        />
      </aside>
      <WidthResizer v-if="!queueOverlay && !wb.layout.queueCollapsed" @start-drag="startDrag('queue')" @reset="wb.resetLayout()" />
      </template>

      <main
        class="wb-main"
        :class="{ 'has-queue-overlay': queueOverlay && !queueFirst, 'is-queue-page': showQueuePage }"
        :data-queue-page="showQueuePage ? '' : undefined"
      >
        <!-- 队列优先：进入工作台先显示全宽队列页，点「详情」才进详情。
             离开队列页时整页收缩进详情页顶部的队列按钮，提示列表收到了那个按钮后面 -->
        <Transition name="wb-queue-page" @leave="shrinkQueuePage">
          <div v-if="showQueuePage" class="wb-queue-page">
            <WorkbenchQueue
              :filters="definition.queue.filters || []"
              :columns="definition.queue.columns || []"
              :row-actions="definition.queue.rowActions || []"
              :stage-labels="definition.queue.stageLabels || null"
              platform
              @open="openDetail"
            />
          </div>
        </Transition>
        <template v-if="!showQueuePage">
          <!-- 详情页：队列收缩成顶部一条极窄栏，图标下拉展开，浮层只盖上半部分。
               这里不显示当前工作项标题与站点：标题在场景左栏（原始工单/事件档案）里已出现一次，
               顶栏重复展示会造成同一标题两处出现。 -->
          <header v-if="queueFirst" class="wb-queue-topbar">
            <button
              type="button"
              class="wb-queue-toggle"
              :aria-expanded="dropdownOpen"
              aria-label="工作项队列"
              :title="dropdownOpen ? '收起队列' : '展开队列'"
              @click="toggleDropdown"
            >
              <ChevronsUp v-if="dropdownOpen" :size="18" aria-hidden="true" />
              <ChevronsDown v-else :size="18" aria-hidden="true" />
            </button>
          </header>
          <div
            v-if="queueFirst && dropdownOpen"
            class="wb-queue-pop is-top-dropdown"
            role="dialog"
            aria-label="工作项队列"
            @keydown.esc.stop="closeDropdown"
            @click="onQueueClick"
          >
            <WorkbenchQueue
              :filters="definition.queue.filters || []"
              :columns="definition.queue.columns || []"
              :row-actions="definition.queue.rowActions || []"
              :stage-labels="definition.queue.stageLabels || null"
              platform
              @open="openDetail"
            />
          </div>

        <template v-if="wb.currentItem">
          <header v-if="!compact" class="wb-item-head">
            <div class="wb-item-heading">
              <span class="wb-stage" :data-stage="wb.currentItem.stage">{{ WORKBENCH_STAGE_LABELS[wb.currentItem.stage] }}</span>
              <h2 class="wb-item-title" :title="itemTitle">{{ itemTitle }}</h2>
              <span v-if="wb.currentItem.site" class="wb-item-meta">{{ wb.currentItem.site }}</span>
              <span v-if="wb.currentItem.source" class="wb-item-meta">{{ WORKBENCH_SOURCE_LABELS[wb.currentItem.source] }}</span>
            </div>
            <!-- 附属材料收起时在这里打开页签；打开后由附属材料栏自己的页签条切换与关闭 -->
            <div v-if="wb.tabs.length && !wb.activeTab" class="wb-tab-triggers" aria-label="附属材料">
              <button
                v-for="tab in wb.tabs"
                :key="tab.id"
                type="button"
                class="wb-tab-trigger"
                @click="wb.openTab(tab.id)"
              >{{ tab.label }}</button>
            </div>
            <div class="wb-nav">
              <button type="button" :disabled="!wb.hasPrev || wb.loading" @click="wb.prev()">上一条</button>
              <span class="wb-position">{{ wb.position }} / {{ wb.visibleItems.length }}</span>
              <button type="button" :disabled="!wb.hasNext || wb.loading" @click="wb.next()">下一条</button>
            </div>
          </header>

          <div class="wb-work">
            <component
              :is="definition.work.component"
              :key="wb.currentItem.subjectId"
              :item="wb.currentItem"
            />
          </div>

          <footer v-if="decision" class="wb-decision" aria-label="处置">
            <component
              :is="decision.component"
              :item="wb.currentItem"
              @decided="handleDecided"
            />
          </footer>
        </template>

        <div v-else class="wb-empty" aria-live="polite">
          <p v-if="wb.loading">正在加载队列…</p>
          <p v-else-if="wb.error">队列暂时不可用，请重试。</p>
          <p v-else>队列里没有待处理的项。</p>
        </div>
        </template>
      </main>

      <template v-if="wb.activeTab">
        <WidthResizer @start-drag="startDrag('side')" @reset="wb.resetLayout()" />
        <aside class="wb-side" :style="sideStyle" aria-label="工作项附属材料">
          <div class="wb-side-head" role="tablist" aria-label="附属材料">
            <button
              v-for="tab in wb.tabs"
              :key="tab.id"
              type="button"
              role="tab"
              class="wb-side-tab"
              :class="{ 'is-active': tab.id === wb.activeTabId }"
              :aria-selected="tab.id === wb.activeTabId"
              @click="wb.openTab(tab.id)"
            >{{ tab.label }}</button>
            <button type="button" class="wb-side-close" aria-label="关闭附属材料" @click="wb.closeTab()">×</button>
          </div>
          <div class="wb-side-body">
            <component
              :is="wb.activeTab.component"
              :key="`${wb.activeTab.id}:${wb.currentItem.subjectId}`"
              :item="wb.currentItem"
              v-bind="tabPayloadProps"
            />
          </div>
        </aside>
      </template>
    </div>

    <!-- 场景声明了对话能力时，工作台有自己的对话浮球与浮窗；它跨工作项延续，所以挂在四区之外 -->
    <WorkbenchConversationHost v-if="definition.conversation" :definition="definition" />
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, provide, ref, watch } from 'vue'
import { ChevronsDown, ChevronsUp } from 'lucide-vue-next'
import WidthResizer from '@/components/reactAnalysis/WidthResizer.vue'
import { WORKBENCH_CONTEXT, useWorkbench } from './useWorkbench.js'
import { WORKBENCH_SOURCE_LABELS, WORKBENCH_STAGE_LABELS } from './workbenchCore.js'
import { listWorkbenches } from './workbenchRegistry.js'
import WorkbenchConversationHost from './WorkbenchConversationHost.vue'
import WorkbenchQueue from './WorkbenchQueue.vue'

const props = defineProps({
  // 场景包注册的定义。切换工作台时宿主以 definition.id 作 key，让本组件整体重建。
  definition: { type: Object, required: true },
  initialSubjectId: { type: String, default: '' }
})

const emit = defineEmits(['switch'])

const wb = useWorkbench(props.definition, props.initialSubjectId ? {
  initialFilters: { keyword: props.initialSubjectId, subjectId: props.initialSubjectId },
  initialStage: 'all'
} : {})
provide(WORKBENCH_CONTEXT, wb)

const bodyRef = ref(null)
const dragging = ref(false)

const others = listWorkbenches().filter(definition => definition.id !== props.definition.id)
// 紧凑外壳：不渲染标题行与工作项工具行（见模板内注释）
const compact = computed(() => props.definition.chrome === 'compact')
const decision = computed(() => {
  const config = props.definition.work.decision
  if (!config) return null
  return !config.when || config.when(wb.currentItem) ? config : null
})
const itemTitle = computed(() => wb.currentItem.title || wb.currentItem.subjectId)
// 页签组件按需声明 payload（openTab 时随带的上下文）。没有上下文时不传这个 prop，
// 免得它作为属性落到页签组件的根元素上。
const tabPayloadProps = computed(() => (wb.tabPayload === null ? {} : { payload: wb.tabPayload }))
const queueStyle = computed(() => (wb.layout.queueCollapsed ? null : { flexBasis: `${wb.layout.queueWidth}px` }))
const sideStyle = computed(() => ({ flexBasis: `${wb.layout.sideWidth}px` }))
// 浮层队列默认 360px；列数多的场景（如故障工单审核）在定义里声明更宽的值
const queueOverlayStyle = computed(() => {
  const width = Number(props.definition.queue?.overlayWidth)
  return Number.isFinite(width) && width > 0 ? { width: `${width}px` } : null
})

// 队列优先：进入先显示全宽队列页，点「详情」才进详情；详情页队列收缩为顶部图标下拉。
const queueFirst = computed(() => Boolean(props.definition.queue?.first))
const detailOpen = ref(false)
const dropdownOpen = ref(false)
const showQueuePage = computed(() => queueFirst.value && (!detailOpen.value || !wb.currentItem))

function openDetail(subjectId) {
  wb.select(subjectId)
  detailOpen.value = true
  closeDropdown()
}

// 队列页离开时整页收缩到详情页顶部的队列按钮，让人看到列表收到了那个按钮后面。
// 按钮属于详情页，要等详情页渲染出来才量得到位置：隔一帧再设目标点并启动过渡，
// 过渡结束（或超时兜底）后才摘掉队列页。
const QUEUE_PAGE_SHRINK_MS = 280
function shrinkQueuePage(element, done) {
  let finished = false
  let fallbackTimer = null
  const finish = () => {
    if (finished) return
    finished = true
    clearTimeout(fallbackTimer)
    element.removeEventListener('transitionend', onEnd)
    done()
  }
  const onEnd = event => { if (event.target === element && event.propertyName === 'transform') finish() }
  element.addEventListener('transitionend', onEnd)
  fallbackTimer = setTimeout(finish, QUEUE_PAGE_SHRINK_MS + 160)
  requestAnimationFrame(() => {
    if (finished) return
    const toggle = bodyRef.value?.querySelector('.wb-queue-toggle')
    const page = element.getBoundingClientRect()
    const target = toggle?.getBoundingClientRect()
    const centerX = target ? target.left + target.width / 2 - page.left : 0
    const centerY = target ? target.top + target.height / 2 - page.top : 0
    const scale = 0.04
    // transform-origin 在左上角：先把整页缩到 4%，再把左上角移到按钮中心
    element.style.setProperty('--wb-queue-shrink-x', `${centerX * (1 - scale)}px`)
    element.style.setProperty('--wb-queue-shrink-y', `${centerY * (1 - scale)}px`)
    void element.offsetWidth // 先按未变换的状态布局一次，过渡才从整页开始
    element.classList.add('is-shrinking')
  })
}

function toggleDropdown() {
  dropdownOpen.value = !dropdownOpen.value
}

function closeDropdown() {
  dropdownOpen.value = false
}

function onDocumentPointerDown(event) {
  if (!dropdownOpen.value) return
  // 行内操作的弹窗（含遮罩）挂在 body 下、不在下拉里：点弹窗或遮罩不算点到下拉外面
  if (event.target.closest?.('.wb-queue-pop, .wb-queue-toggle, .wbq-action-overlay')) return
  closeDropdown()
}

function onDocumentKeydown(event) {
  if (event.key === 'Escape' && dropdownOpen.value) closeDropdown()
}

// 队列浮层：悬停展开（延时收起给移进浮层留时间），点击固定；选中工作项后自动收起
const queueOverlay = computed(() => Boolean(props.definition.queue?.overlay))
const queueOpen = ref(false)
const queuePinned = ref(false)
let queueCloseTimer = null
function openQueue() {
  cancelQueueClose()
  queueOpen.value = true
}
function toggleQueuePin() {
  if (queueOpen.value && queuePinned.value) { closeQueue(); return }
  openQueue()
  queuePinned.value = true
}
function closeQueue() {
  cancelQueueClose()
  queueOpen.value = false
  queuePinned.value = false
}
function cancelQueueClose() { clearTimeout(queueCloseTimer) }
function scheduleQueueClose() {
  cancelQueueClose()
  if (queuePinned.value) return
  queueCloseTimer = setTimeout(() => { queueOpen.value = false }, 220)
}
// 浮层只在用户点选工作项后收起：筛选/翻页会改变当前项，但那是继续浏览队列，不收
function onQueueClick(event) {
  if (!event.target.closest('.wbq-option')) return
  if (queueFirst.value) closeDropdown()
  else closeQueue()
}
let queueRefreshTimer
let disposed = false
onBeforeUnmount(() => {
  disposed = true
  cancelQueueClose()
  clearInterval(queueRefreshTimer)
  document.removeEventListener('pointerdown', onDocumentPointerDown)
  document.removeEventListener('keydown', onDocumentKeydown)
})

onMounted(() => {
  document.addEventListener('pointerdown', onDocumentPointerDown)
  document.addEventListener('keydown', onDocumentKeydown)
  void wb.load({ preferredId: props.initialSubjectId }).then(() => {
    // 历史卡片/Chat 带工单号进入时直达该工单详情；普通入口停留在队列页
    if (!disposed && props.initialSubjectId && wb.currentItem?.subjectId === props.initialSubjectId) {
      detailOpen.value = true
    }
  })
  if (props.definition.queue.refreshInterval) {
    queueRefreshTimer = setInterval(() => {
      if (!document.hidden) void wb.load({ retainSelection: true })
    }, props.definition.queue.refreshInterval)
  }
})

async function handleDecided(result) {
  try {
    await wb.onDecided(result)
  } catch (cause) {
    wb.reportError(cause?.message || String(cause))
  }
  // 处置后把焦点交还队列，方向键可以直接移到下一条。
  bodyRef.value?.querySelector('[data-workbench-queue]')?.focus()
}

// 与布局壳里共享报告面板同款的拖拽调宽。
function startDrag(region) {
  return event => {
    event.preventDefault()
    const rect = bodyRef.value?.getBoundingClientRect()
    if (!rect) return
    dragging.value = true
    const onMove = moveEvent => {
      const width = region === 'queue' ? moveEvent.clientX - rect.left : rect.right - moveEvent.clientX
      wb.setLayout(region === 'queue' ? { queueWidth: width } : { sideWidth: width })
    }
    const onUp = () => {
      dragging.value = false
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
    }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }
}
</script>

<style scoped>
.workbench {
  display: flex;
  flex: 1 1 0%;
  flex-direction: column;
  min-width: 0;
  height: 100%;
  overflow: hidden;
  background: var(--bg-layout);
  color: var(--text-1);
}

.workbench.is-dragging {
  user-select: none;
  cursor: col-resize;
}

.wb-header {
  display: flex;
  flex: none;
  align-items: center;
  gap: 16px;
  min-height: 54px;
  padding: 10px 20px;
  border-bottom: 1px solid var(--border-2);
  background: var(--bg-container);
}

.wb-heading {
  display: flex;
  flex: 1 1 0%;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.wb-title {
  margin: 0;
  color: #26364a;
  font-size: 18px;
  font-weight: 600;
  letter-spacing: -0.01em;
  white-space: nowrap;
}

.wb-count,
.wb-total {
  font-size: 12px;
  color: #64748b;
  white-space: nowrap;
}

.wb-count.is-urgent {
  padding: 1px 8px;
  border-radius: var(--radius-pill);
  background: rgba(250, 173, 20, 0.16);
  color: #ad6800;
}

.wb-switch {
  display: flex;
  gap: 4px;
}

.wb-switch-btn,
.wb-tool {
  height: 32px;
  padding: 0 12px;
  border: 1px solid var(--border-3);
  border-radius: 6px;
  background: var(--bg-container);
  color: var(--text-2);
  font-size: 12px;
  cursor: pointer;
  white-space: nowrap;
}

.wb-switch-btn:hover:not(:disabled),
.wb-tool:hover:not(:disabled) {
  border-color: var(--color-primary);
  color: var(--color-primary);
}

.wb-tool:disabled {
  color: var(--text-3);
  cursor: not-allowed;
}

.wb-error {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin: 0;
  padding: 6px 16px;
  background: rgba(245, 34, 45, 0.08);
  color: #cf1322;
  font-size: 13px;
}

.wb-error button {
  flex: none;
  height: 24px;
  padding: 0 10px;
  border: 1px solid currentColor;
  border-radius: var(--radius-sm);
  background: transparent;
  color: inherit;
  cursor: pointer;
}

.wb-body {
  position: relative;
  display: flex;
  flex: 1 1 0%;
  min-height: 0;
}

.wb-queue {
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: var(--bg-container);
}

.wb-queue.is-collapsed {
  flex-basis: 36px;
  align-items: center;
}

/* 队列浮层：触发器是页面左缘垂直居中的把手，不占用内容区、不压任何功能按钮；
   内容区整体右移把手宽度，浮层从把手旁展开 */
.wb-main.has-queue-overlay { padding-left: 30px; }
.wb-queue-overlay {
  position: absolute;
  z-index: 40;
  top: 50%;
  left: 0;
  transform: translateY(-50%);
}
.wb-queue-trigger {
  display: inline-flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 12px 5px;
  border: 1px solid var(--border-3);
  border-left: 0;
  border-radius: 0 8px 8px 0;
  background: var(--bg-container);
  box-shadow: 2px 0 8px rgba(31, 42, 68, 0.08);
  color: var(--text-2);
  font-size: 12px;
  writing-mode: vertical-rl;
  cursor: pointer;
}
.wb-queue-trigger:hover, .wb-queue-trigger[aria-expanded="true"] {
  border-color: var(--color-primary);
  color: var(--color-primary);
}
.wb-queue-trigger em { font-style: normal; color: var(--text-3); }
.wb-queue-pop {
  position: absolute;
  top: 0;
  left: 30px;
  transform: translateY(-50%);
  display: flex;
  flex-direction: column;
  width: 360px;
  max-width: 80vw;
  height: min(560px, calc(100vh - 180px));
  overflow: auto;
  border: 1px solid var(--border-2, #e8e8e8);
  border-radius: 10px;
  background: var(--bg-container, #fff);
  box-shadow: 0 12px 32px rgba(31, 42, 68, 0.16);
}

.wb-queue-head {
  display: flex;
  flex: none;
  align-items: center;
  gap: 8px;
  height: 36px;
  padding: 0 8px;
  border-bottom: 1px solid var(--border-1);
}

.wb-queue-title {
  color: #334155;
  font-size: 13px;
  font-weight: 600;
}
.wb-queue-title em { margin-left: 4px; color: #64748b; font-size: 12px; font-style: normal; font-weight: 400; }

.wb-fold {
  width: 24px;
  height: 24px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-2);
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
}

.wb-fold:hover {
  background: var(--bg-hover);
  color: var(--color-primary);
}

.wb-main {
  position: relative;
  display: flex;
  flex: 1 1 0%;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: var(--bg-container);
}
.wb-main.is-queue-page { padding: 0; }
.wb-main.is-queue-page .wbq { flex: 1 1 0%; }

/* 队列页：详情页出现时整页收缩进顶部的队列按钮（目标点由 shrinkQueuePage 量按钮后设置） */
.wb-queue-page { display: flex; flex: 1 1 0%; flex-direction: column; min-height: 0; }
.wb-queue-page-leave-active { position: absolute; inset: 0; z-index: 35; overflow: hidden; pointer-events: none; transform-origin: 0 0; background: var(--bg-container); }
.wb-queue-page-leave-active.is-shrinking { transition: transform 280ms cubic-bezier(.4, 0, .2, 1), opacity 180ms ease 100ms; transform: translate(var(--wb-queue-shrink-x, 0px), var(--wb-queue-shrink-y, 0px)) scale(0.04); opacity: 0; }
@media (prefers-reduced-motion: reduce) { .wb-queue-page-leave-active.is-shrinking { transition: none; } }

/* 队列优先的详情页：顶栏只放图标开关与当前工单身份，队列在下拉浮层里。
   外壳的侧栏开关常驻在内容区左上角（左 10px、宽 28px），图标开关让出这个位置，两个开关才都点得到 */
.wb-queue-topbar {
  display: flex;
  flex: none;
  align-items: center;
  gap: 10px;
  height: 44px;
  padding: 0 12px 0 46px;
  border-bottom: 1px solid var(--border-2);
  background: var(--bg-layout);
}
.wb-queue-toggle {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
}
.wb-queue-toggle:hover { background: var(--bg-hover); color: var(--color-primary); }
.wb-queue-pop.is-top-dropdown {
  z-index: 40;
  top: 44px;
  right: 0;
  bottom: auto;
  left: 0;
  transform: none;
  width: auto;
  max-width: none;
  height: auto;
  max-height: 55%;
  border-top: 0;
  border-right: 0;
  border-left: 0;
  border-radius: 0 0 8px 8px;
  box-shadow: 0 12px 24px rgba(31, 42, 68, 0.14);
}
/* 浮层高度随内容收缩，最多占 55%，下方始终留出详情；行多时列表内部滚动 */
.wb-queue-pop.is-top-dropdown .wbq { flex: 0 0 auto; }
.wb-queue-pop.is-top-dropdown .wbq-list { flex: 0 1 auto; max-height: calc(55vh - 190px); }

.wb-item-head {
  display: flex;
  flex: none;
  align-items: center;
  gap: 16px;
  min-height: 48px;
  padding: 8px 18px;
  border-bottom: 1px solid var(--border-2);
}

.wb-item-heading {
  display: flex;
  flex: 1 1 0%;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.wb-stage {
  flex: none;
  padding: 1px 8px;
  border-radius: var(--radius-pill);
  background: var(--bg-hover);
  font-size: 12px;
  line-height: 18px;
  color: var(--text-2);
}

.wb-stage[data-stage="review"] {
  background: rgba(250, 173, 20, 0.16);
  color: #ad6800;
}

.wb-stage[data-stage="blocked"] {
  background: rgba(245, 34, 45, 0.12);
  color: #cf1322;
}

.wb-stage[data-stage="working"] {
  background: var(--color-primary-bg);
  color: var(--color-primary-active);
}

.wb-item-title {
  margin: 0;
  overflow: hidden;
  color: #26364a;
  font-size: 16px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.wb-item-meta {
  flex: none;
  color: #64748b;
  font-size: 12px;
}

.wb-tab-triggers,
.wb-nav {
  display: flex;
  flex: none;
  align-items: center;
  gap: 6px;
}

.wb-tab-trigger,
.wb-nav button {
  height: 26px;
  padding: 0 10px;
  border: 1px solid var(--border-3);
  border-radius: var(--radius-sm);
  background: var(--bg-container);
  color: var(--text-2);
  font-size: 12px;
  cursor: pointer;
}

.wb-tab-trigger:hover:not(:disabled),
.wb-nav button:hover:not(:disabled) {
  border-color: var(--color-primary);
  color: var(--color-primary);
}

.wb-nav button:disabled {
  color: var(--text-3);
  cursor: not-allowed;
}

.wb-position {
  min-width: 48px;
  font-size: 12px;
  color: var(--text-3);
  text-align: center;
}

.wb-work {
  flex: 1 1 0%;
  min-height: 0;
  overflow: auto;
  background: var(--bg-layout);
}

.wb-decision {
  z-index: 12;
  display: flex;
  flex: none;
  flex-direction: column;
  max-height: min(340px, 46vh);
  overflow: hidden;
  border-top: 1px solid #dbe3ec;
  background: var(--bg-container);
  box-shadow: 0 -4px 16px rgba(31, 42, 68, 0.06);
}

.wb-empty {
  display: grid;
  flex: 1 1 0%;
  place-content: center;
  color: var(--text-3);
  font-size: 13px;
}

.wb-empty p {
  margin: 0;
}

.wb-side {
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: var(--bg-container);
}

.wb-side-head {
  display: flex;
  flex: none;
  align-items: center;
  gap: 4px;
  height: 36px;
  padding: 0 8px;
  border-bottom: 1px solid var(--border-1);
}

.wb-side-tab {
  height: 26px;
  padding: 0 10px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-2);
  font-size: 12px;
  cursor: pointer;
}

.wb-side-tab.is-active {
  background: var(--color-primary-bg);
  color: var(--color-primary);
}

.wb-side-close {
  flex: none;
  width: 26px;
  height: 26px;
  margin-left: auto;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-2);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}

.wb-side-close:hover {
  background: var(--bg-hover);
}

.wb-side-body {
  flex: 1 1 0%;
  min-height: 0;
  overflow: auto;
}

@media (max-width: 1200px) {
  .wb-side {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    z-index: 30;
    width: min(480px, 46vw) !important;
    border-left: 1px solid var(--border-2);
    box-shadow: -12px 0 32px rgba(31, 42, 68, 0.14);
  }
  .wb-body > .resize-handle:has(+ .wb-side) { display: none; }
}
</style>

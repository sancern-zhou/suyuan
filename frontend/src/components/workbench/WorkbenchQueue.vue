<template>
  <div :class="['wbq', { 'is-platform': platform }]">
    <!-- 核心条件首屏直出；标了 advanced 的条件收进「展开筛选」，展开时从第二行开始，避免筛选区挤占任务列表。 -->
    <div :class="['wbq-filters', { 'has-search': hasSearchFilter }]">
      <template v-for="(filter, index) in displayFilters" :key="filter.key">
        <div v-if="index === advancedStart" class="wbq-filter-break" aria-hidden="true"></div>
        <label
          :class="['wbq-filter', {
            'wbq-search-filter': isSearchFilter(filter),
            'wbq-date-filter': filter.type === 'dateRange',
            'is-advanced': filter.advanced || (!platform && !isSearchFilter(filter))
          }]"
          v-show="filterVisible(filter)"
        >
          <span>{{ filter.label }}</span>
          <select
            v-if="filter.type === 'select'"
            :value="wb.filters[filter.key] ?? ''"
            :aria-label="filter.label"
            @change="wb.setFilters({ [filter.key]: $event.target.value })"
          >
            <option value="">{{ filter.placeholder || `全部${filter.label}` }}</option>
            <option v-for="option in optionsOf(filter)" :key="option.value" :value="option.value">{{ option.label }}</option>
          </select>
          <input
            v-else-if="filter.type === 'text'"
            type="search"
            :value="wb.filters[filter.key] ?? ''"
            :placeholder="filter.placeholder || filter.label"
            :aria-label="filter.label"
            @change="wb.setFilters({ [filter.key]: $event.target.value })"
            @keyup.enter="$event.currentTarget.blur()"
          />
          <input
            v-else-if="filter.type === 'date'"
            type="date"
            :value="wb.filters[filter.key] ?? ''"
            :aria-label="filter.label"
            @change="wb.setFilters({ [filter.key]: $event.target.value })"
          />
          <span v-else class="wbq-range">
            <input
              type="date"
              :value="rangeOf(filter).start"
              aria-label="开始日期"
              @change="wb.setFilters({ [filter.key]: { ...rangeOf(filter), start: $event.target.value } })"
            />
            <em>至</em>
            <input
              type="date"
              :value="rangeOf(filter).end"
              aria-label="结束日期"
              @change="wb.setFilters({ [filter.key]: { ...rangeOf(filter), end: $event.target.value } })"
            />
          </span>
        </label>
      </template>
      <label class="wbq-filter wbq-stage-filter">
        <span>阶段</span>
        <select :value="wb.stageFilter" aria-label="阶段筛选" @change="wb.setStageFilter($event.target.value)">
          <option value="">未结束</option>
          <option v-for="option in stageOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
          <option value="all">全部阶段</option>
        </select>
      </label>
      <button
        v-if="advancedFilters.length"
        type="button"
        class="wbq-more"
        :aria-expanded="advancedOpen"
        @click="advancedOpen = !advancedOpen"
      >{{ advancedOpen ? '收起筛选' : '展开筛选' }}<span v-if="activeAdvancedCount">{{ activeAdvancedCount }}</span></button>
    </div>

    <p v-if="actionMessage" :class="['wbq-action-message', `is-${actionMessage.tone}`]" role="status">
      {{ actionMessage.text }}
    </p>

    <!-- 行内操作的确认与表单是带遮罩的居中弹窗（挂在 body 下）：Esc 或点遮罩收起并归还焦点；
         填了内容时点遮罩不收起，免得误触丢字 -->
    <Teleport to="body">
      <div v-if="actionPanel" class="wbq-action-overlay" @click.self="onOverlayClick" @keydown.tab="trapActionFocus">
        <form
          ref="panelRef"
          :class="['wbq-action-panel', { 'has-fields': panelFields.length > 0 }]"
          role="dialog"
          aria-modal="true"
          :aria-label="`${actionPanel.action.label}操作`"
          @submit.prevent="submitAction"
        >
          <p class="wbq-action-title">
            <strong>{{ actionPanel.action.label }}</strong>
            <span>{{ actionPanel.item.title }}</span>
          </p>
          <p v-if="actionConfirm" class="wbq-action-confirm">{{ actionConfirm }}</p>
          <div class="wbq-action-fields">
            <label
              v-for="field in panelFields"
              :key="field.key"
              :class="['wbq-action-field', `is-${field.type}`]"
            >
              <span>{{ field.label }}</span>
              <select
                v-if="field.type === 'select'"
                v-model="actionValues[field.key]"
                :disabled="actionBusy"
                :aria-label="field.label"
                :required="field.required !== false"
              >
                <option v-for="option in fieldOptions(field)" :key="option.value" :value="option.value">{{ option.label }}</option>
              </select>
              <textarea
                v-else-if="field.type === 'textarea'"
                v-model="actionValues[field.key]"
                :disabled="actionBusy"
                :placeholder="field.placeholder || ''"
                :required="field.required !== false"
                :maxlength="field.maxlength || 4000"
                rows="3"
              />
              <input
                v-else
                v-model="actionValues[field.key]"
                type="text"
                :disabled="actionBusy"
                :placeholder="field.placeholder || ''"
                :required="field.required !== false"
                :maxlength="field.maxlength || 240"
              >
            </label>
          </div>
          <p v-if="actionError" class="wbq-action-error" role="alert">{{ actionError }}</p>
          <div class="wbq-action-buttons">
            <button type="button" :disabled="actionBusy" @click="cancelAction">取消</button>
            <button type="submit" class="is-primary" :disabled="actionBusy || !canSubmitAction">
              {{ actionBusy ? '提交中…' : (actionPanel.action.submitLabel || actionPanel.action.label) }}
            </button>
          </div>
        </form>
      </div>
    </Teleport>

    <div
      ref="listRef"
      :class="['wbq-list', { 'is-review-cards': reviewCards }]"
      role="listbox"
      aria-label="工作项"
      tabindex="0"
      data-workbench-queue
      :aria-activedescendant="currentIndex < 0 ? undefined : `wbq-option-${currentIndex}`"
      @keydown="onKeydown"
    >
      <div v-if="!reviewCards" class="wbq-row wbq-head" aria-hidden="true" :style="rowStyle">
        <span v-for="column in columns" :key="column.key" :style="cellStyle(column)">{{ column.label }}</span>
      </div>
      <div
        v-for="(item, index) in wb.visibleItems"
        :id="`wbq-option-${index}`"
        :key="item.subjectId"
        class="wbq-row wbq-option"
        :class="{ 'is-selected': item.subjectId === wb.currentId }"
        :style="rowStyle"
        role="option"
        :aria-selected="item.subjectId === wb.currentId"
        @click="wb.select(item.subjectId)"
      >
        <span
          v-for="column in columns"
          :key="column.key"
          class="wbq-cell"
          :data-column="column.key"
          :style="reviewCards ? null : cellStyle(column)"
          :title="reviewCards && column.key === 'title' ? undefined : cellText(column, item)"
        >
          <template v-if="reviewCards && column.key === 'title'">
            <span class="wbq-card-heading">{{ cellText(column, item) }}</span>
            <span class="wbq-card-meta">{{ itemMeta(item) }}</span>
          </template>
          <span v-else-if="column.key === 'stage'" class="wbq-stage" :data-stage="item.stage">{{ column.format ? cellText(column, item) : WORKBENCH_STAGE_LABELS[item.stage] }}</span>
          <span v-else-if="column.key === 'decision'" class="wbq-decision" :data-decision="item.decision">{{ cellText(column, item) }}</span>
          <span v-else-if="column.key === 'source' && item.source" class="wbq-source">{{ WORKBENCH_SOURCE_LABELS[item.source] }}</span>
          <span v-else-if="column.key === '__actions'" class="wbq-actions">
            <button
              v-for="action in actionsOf(item)"
              :key="action.key"
              type="button"
              :class="['wbq-action', action.tone ? `is-${action.tone}` : '']"
              :disabled="actionBusy"
              @click="onAction(action, item, $event)"
            >{{ action.label }}</button>
          </span>
          <template v-else>{{ cellText(column, item) }}</template>
        </span>
      </div>
      <p v-if="wb.loading && !wb.visibleItems.length" class="wbq-state">正在加载…</p>
      <p v-else-if="!wb.visibleItems.length && !wb.error" class="wbq-state">{{ wb.total ? '本页没有处于当前阶段范围的项' : '队列里没有待处理的项' }}</p>
    </div>

    <footer v-if="wb.pageCount > 1" class="wbq-pager">
      <button type="button" :disabled="wb.page <= 1 || wb.loading" @click="wb.changePage(wb.page - 1)">上一页</button>
      <span>第 {{ wb.page }} / {{ wb.pageCount }} 页</span>
      <button type="button" :disabled="wb.page >= wb.pageCount || wb.loading" @click="wb.changePage(wb.page + 1)">下一页</button>
    </footer>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useWorkbenchContext } from './useWorkbench.js'
import {
  WORKBENCH_SOURCE_LABELS,
  WORKBENCH_STAGES,
  WORKBENCH_STAGE_LABELS,
  actionFieldOptions,
  actionFields,
  actionPayload,
  actionValuesValid,
  blockedActionDraft,
  openActionDraftToken,
  actionsColumnWidth,
  initialActionValues,
  platformCellStyle,
  platformRowMinWidth
} from './workbenchCore.js'

const props = defineProps({
  // 场景在定义的 queue 里声明的筛选与列。列留空时用骨架的默认四列。
  filters: { type: Array, default: () => [] },
  columns: { type: Array, default: () => [] },
  // 行内操作（通过/不通过/详情等）：声明了就在表格末尾追加「操作」列。
  rowActions: { type: Array, default: () => [] },
  // 阶段筛选的用户口径：场景声明 { 内部阶段: 展示文案 }，只显示声明的阶段；
  // 不声明时退回骨架词表的全部阶段（任务调度场景的通用词）。
  stageLabels: { type: Object, default: null },
  // 平台风格皮肤：队列优先的工作台用（蓝灰表格、中性文字、描边操作按钮）。
  platform: Boolean
})
const emit = defineEmits(['open'])

const DEFAULT_COLUMNS = Object.freeze([
  { key: 'title', label: '标题' },
  { key: 'stage', label: '阶段', width: 76 },
  { key: 'occurredAt', label: '时间', width: 128 }
])

const wb = useWorkbenchContext()
const listRef = ref(null)
const filterDefs = computed(() => props.filters || [])
const columns = computed(() => {
  const base = props.columns.length ? props.columns : DEFAULT_COLUMNS
  return props.rowActions.length
    ? [...base, { key: '__actions', label: '操作', width: actionsColumnWidth(props.rowActions) }]
    : base
})
const advancedOpen = ref(false)
const isSearchFilter = filter => filter.type === 'text' && filter.key === 'keyword'
const hasSearchFilter = computed(() => filterDefs.value.some(isSearchFilter))
// 阶段选项：场景声明了 stageLabels 就只显示声明的阶段（用户口径），否则是骨架词表的全部阶段
const stageOptions = computed(() => {
  const labels = props.stageLabels
  const stages = labels ? WORKBENCH_STAGES.filter(stage => labels[stage]) : [...WORKBENCH_STAGES]
  return stages.map(stage => ({ value: stage, label: labels?.[stage] || WORKBENCH_STAGE_LABELS[stage] }))
})
// 平台皮肤只把核心条件放第一行，标了 advanced 的条件收进「展开筛选」；
// 非平台皮肤沿用原来的口径：除搜索外都算进阶。
const advancedFilters = computed(() => (props.platform
  ? filterDefs.value.filter(filter => filter.advanced)
  : filterDefs.value.filter(filter => !isSearchFilter(filter))))
const coreFilters = computed(() => (props.platform ? filterDefs.value.filter(filter => !filter.advanced) : filterDefs.value))
const displayFilters = computed(() => [...coreFilters.value, ...advancedFilters.value])
// 进阶组从第二行开始：平台皮肤在进阶组前插一个通栏的换行元素
const advancedStart = computed(() => (props.platform && advancedOpen.value && advancedFilters.value.length ? coreFilters.value.length : -1))
const filterVisible = filter => (props.platform ? !filter.advanced || advancedOpen.value : isSearchFilter(filter) || advancedOpen.value)
const filterHasValue = filter => {
  const value = wb.filters[filter.key]
  if (filter.type === 'dateRange') return Boolean(value?.start || value?.end)
  return value !== '' && value != null
}
const activeAdvancedCount = computed(() => advancedFilters.value.filter(filterHasValue).length)
const reviewCards = computed(() => columns.value.length === 3
  && ['title', 'decision', 'stage'].every(key => columns.value.some(column => column.key === key)))
const currentIndex = computed(() => wb.visibleItems.findIndex(item => item.subjectId === wb.currentId))

const optionsOf = filter => {
  const { options } = filter
  // 场景可以在定义里给函数，渲染时再算选项（如站点、审核状态按全量队列生成）。
  if (typeof options === 'function') {
    return options(wb).map(option => (option && typeof option === 'object' ? option : { value: option, label: option }))
  }
  if (Array.isArray(options)) {
    return options.map(option => (option && typeof option === 'object' ? option : { value: option, label: option }))
  }
  if (options && typeof options === 'object') {
    return Object.entries(options).map(([value, label]) => ({ value, label: String(label) }))
  }
  return []
}

const rangeOf = filter => ({
  start: wb.filters[filter.key]?.start || '',
  end: wb.filters[filter.key]?.end || ''
})

// 时间列默认按浏览器时区显示到分钟；场景需要自己的口径时在列上给 format。
const displayTime = value => {
  if (!value) return ''
  const time = Date.parse(value)
  if (Number.isNaN(time)) return String(value)
  return new Date(time).toLocaleString('zh-CN', {
    year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false
  })
}

const displayShortTime = value => {
  if (!value) return '时间待补充'
  const time = Date.parse(value)
  if (Number.isNaN(time)) return String(value)
  return new Date(time).toLocaleString('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false
  })
}

// 取不到站点时只显示时间：业务对象编号是系统内部标识，不拿来顶替站点给用户看
const itemSite = item => item.site || item.review?.site_name || item.review?.site_id || ''
const itemMeta = item => [itemSite(item), displayShortTime(item.occurredAt)].filter(Boolean).join(' · ')

const cellText = (column, item) => {
  if (column.format) return String(column.format(item) ?? '')
  if (column.key === 'occurredAt') return displayTime(item.occurredAt)
  return String(item[column.key] ?? '')
}

// 声明了 width 的列以该宽度为基准，空间不够时按比例收缩；没声明的列平分剩余宽度，
// 但至少保留 min-width，保证标题列不会被固定列挤没。
// 平台皮肤（全宽队列页）改为整行按各列基准成比例分摊，宽屏时各列一起变宽（见 workbenchCore）。
const cellStyle = column => (props.platform ? platformCellStyle(column)
  : column.width ? { flex: `0 1 ${column.width}px` } : { flex: '1 1 96px', minWidth: '96px' })
// 平台表格的行有总宽下限：窄到各列都收到下限时整行横向滚动。
const rowStyle = computed(() => (props.platform ? { minWidth: `${platformRowMinWidth(columns.value)}px` } : null))

// 行内操作：声明 when 的动作只对匹配行显示；close 动作不拦冒泡，让行点击选中并把浮层收起。
// 需要确认或填写的动作弹出带遮罩的居中弹窗（挂在 body 下）：reason 是单个多行文本的简写，fields 是多字段表单。
const actionPanel = ref(null)
const actionValues = ref({})
// 打开表单时的 AI 预填来源版本：提交前再次核验，失效则阻断旧内容。
const actionDraftToken = ref(null)
const actionError = ref('')
const actionBusy = ref(false)
const actionMessage = ref(null)
const panelRef = ref(null)
const panelFields = computed(() => actionFields(actionPanel.value?.action))
const fieldOptions = field => actionFieldOptions(field, actionPanel.value?.item)
// 确认文案可以是静态字符串，也可以是按工作项生成的函数（如归档确认带上该事件的 AI 复核建议）
const actionConfirm = computed(() => {
  const { confirm } = actionPanel.value?.action || {}
  return typeof confirm === 'function' ? confirm(actionPanel.value.item) : confirm || ''
})
// 触发按钮只用于收起后归还焦点
let panelAnchor = null
let actionSeq = 0
let actionMessageTimer = null

const actionsOf = item => props.rowActions.filter(action => !action.when || action.when(item))
const canSubmitAction = computed(() => actionValuesValid(actionPanel.value?.action, actionValues.value))
// 填过内容（与初始值不同）时，点遮罩不收起，免得误触丢字
const panelDirty = computed(() => {
  const { action, item } = actionPanel.value || {}
  return Boolean(action) && JSON.stringify(actionValues.value) !== JSON.stringify(initialActionValues(action, item))
})

function onAction(action, item, event) {
  // 详情等 open 动作交给骨架：选中工作项并进入详情（下拉里同时收起浮层）
  if (action.open) {
    event.stopPropagation()
    emit('open', item.subjectId)
    return
  }
  if (!action.close) event.stopPropagation()
  // close 动作交给行点击：选中工作项后由骨架收起浮层
  if (action.close) return
  if (action.confirm || actionFields(action).length) {
    actionError.value = ''
    panelAnchor = event.currentTarget
    actionPanel.value = { action, item }
    actionValues.value = initialActionValues(action, item)
    actionDraftToken.value = openActionDraftToken(action, item)
    // 焦点落进弹窗：有输入控件先落第一个，只有确认文案时落在确认按钮上
    void nextTick(() => panelRef.value?.querySelector('select, textarea, input, .is-primary')?.focus())
    return
  }
  actionError.value = ''
  actionValues.value = {}
  void runAction(action, item, {})
}

// 点遮罩收起；填了内容时不收，免得误触丢字
function onOverlayClick() {
  if (actionBusy.value || panelDirty.value) return
  closeActionPanel()
}

// 弹窗里的 Tab 焦点圈：只在弹窗内循环，不跑到背后的队列上
function trapActionFocus(event) {
  const root = panelRef.value
  if (!root) return
  const focusable = [...root.querySelectorAll('button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])')]
    .filter(element => element.getClientRects().length > 0)
  if (!focusable.length) {
    event.preventDefault()
    return
  }
  const first = focusable[0]
  const last = focusable.at(-1)
  const active = document.activeElement
  if (event.shiftKey && (active === first || !root.contains(active))) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && (active === last || !root.contains(active))) {
    event.preventDefault()
    first.focus()
  }
}

// 收起弹窗。键盘或遮罩收起时把焦点还给触发按钮。
function closeActionPanel(restoreFocus = true) {
  const anchor = panelAnchor
  actionPanel.value = null
  actionValues.value = {}
  actionDraftToken.value = null
  actionError.value = ''
  panelAnchor = null
  if (restoreFocus && anchor?.isConnected) anchor.focus()
}

function cancelAction() {
  if (actionBusy.value) return
  closeActionPanel()
}

function submitAction() {
  if (!actionPanel.value || actionBusy.value || !canSubmitAction.value) return
  const { action, item } = actionPanel.value
  // 提交前复核打开时的 AI 预填版本：以工作台当前队列中的同一业务对象为准
  // 重新解析（队列自动刷新会替换对象实例），核对审核 ID、版本与可办理状态；
  // 目标已移出或无法核实时阻断。保留用户输入，不依赖按钮禁用或提交回执。
  const currentItem = (wb.items || [])
    .find(entry => String(entry?.subjectId) === String(item?.subjectId)) || null
  const blocked = blockedActionDraft(action, item, actionDraftToken.value, currentItem)
  if (blocked) {
    actionError.value = blocked
    return
  }
  void runAction(action, item, actionPayload(action, actionValues.value))
}

async function runAction(action, item, payload) {
  if (typeof action.run !== 'function') return
  const seq = ++actionSeq
  actionBusy.value = true
  actionError.value = ''
  try {
    await action.run(item, payload)
    if (seq !== actionSeq) return
    closeActionPanel()
    showActionMessage('ok', action.success || '操作成功')
    await wb.load({ retainSelection: true })
  } catch (error) {
    if (seq !== actionSeq) return
    const text = error?.message || '操作失败，请重试'
    if (error?.status === 409) {
      // 版本已被更新：收起浮窗，刷新队列让用户看到最新状态
      closeActionPanel()
      showActionMessage('error', text)
      await wb.load({ retainSelection: true })
    } else {
      actionError.value = text
    }
  } finally {
    if (seq === actionSeq) actionBusy.value = false
  }
}

function showActionMessage(tone, text) {
  actionMessage.value = { tone, text }
  clearTimeout(actionMessageTimer)
  actionMessageTimer = setTimeout(() => { actionMessage.value = null }, 5000)
}

// 弹窗开着时 Esc 在捕获阶段收起，并且不再往外传，免得外层的队列下拉跟着收。
// 遮罩上的点击由 onOverlayClick 处理。
function onDocumentKeydown(event) {
  if (!actionPanel.value || event.key !== 'Escape') return
  event.stopPropagation()
  cancelAction()
}

onMounted(() => {
  document.addEventListener('keydown', onDocumentKeydown, true)
})

onBeforeUnmount(() => {
  clearTimeout(actionMessageTimer)
  document.removeEventListener('keydown', onDocumentKeydown, true)
})

// 队列获得焦点时用方向键移动选中；Home/End 跳到两端。
const onKeydown = event => {
  const moves = {
    ArrowDown: () => wb.next(),
    ArrowUp: () => wb.prev(),
    Home: () => wb.visibleItems[0] && wb.select(wb.visibleItems[0].subjectId),
    End: () => wb.visibleItems.at(-1) && wb.select(wb.visibleItems.at(-1).subjectId)
  }
  const move = moves[event.key]
  if (!move) return
  event.preventDefault()
  move()
}

// 键盘或处置后自动移动选中时，把选中的行滚到可见范围。
watch(() => wb.currentId, async () => {
  await nextTick()
  listRef.value?.querySelector('.is-selected')?.scrollIntoView({ block: 'nearest' })
})
</script>

<style scoped>
.wbq {
  display: flex;
  flex-direction: column;
  flex: 1 1 0%;
  min-height: 0;
}

.wbq-filters {
  display: grid;
  flex: none;
  grid-template-columns: minmax(0, 1fr) 104px auto;
  gap: 8px;
  padding: 12px;
  border-bottom: 1px solid var(--border-1);
  background: var(--bg-container);
}

.wbq-filter {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
  font-size: 12px;
  color: #64748b;
}

.wbq-filter.is-advanced { grid-column: 1 / -1; }
.wbq-search-filter { grid-column: 1; grid-row: 1; }
.wbq-search-filter > span,
.wbq-stage-filter > span { display: none; }
.wbq-stage-filter { grid-column: 2; grid-row: 1; }
.wbq-filters:not(.has-search) .wbq-stage-filter { grid-column: 1 / span 2; }

.wbq-filter select,
.wbq-filter input {
  width: 100%;
  height: 32px;
  box-sizing: border-box;
  padding: 0 9px;
  border: 1px solid var(--border-3);
  border-radius: 6px;
  outline: 0;
  background: var(--bg-container);
  color: var(--text-1);
  font-size: 12px;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}
.wbq-filter select:focus,
.wbq-filter input:focus { border-color: var(--color-primary); box-shadow: 0 0 0 3px var(--color-primary-ring); }
.wbq-search-filter input { background: var(--bg-muted); }

.wbq-more {
  display: inline-flex;
  grid-column: 3;
  grid-row: 1;
  align-items: center;
  justify-content: center;
  gap: 4px;
  height: 32px;
  padding: 0 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: #64748b;
  font-size: 12px;
  cursor: pointer;
}
.wbq-more:hover,
.wbq-more[aria-expanded="true"] { background: var(--color-primary-bg); color: var(--color-primary-active); }
.wbq-more span { min-width: 17px; border-radius: 9px; background: var(--color-primary); color: #fff; line-height: 17px; }

.wbq-range {
  display: flex;
  align-items: center;
  gap: 6px;
}

.wbq-range input {
  flex: 1 1 0%;
  min-width: 0;
}

.wbq-range em {
  color: #64748b;
  font-style: normal;
}

/* 行内操作：表格操作列与确认/表单弹窗 */
.wbq-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.wbq-action {
  padding: 2px 6px;
  border: 1px solid var(--border-2, #cbd5e1);
  border-radius: 5px;
  background: var(--bg-container, #fff);
  color: var(--text-2, #334155);
  font-size: 12px;
  line-height: 18px;
  white-space: nowrap;
  cursor: pointer;
}
.wbq-action:hover { border-color: var(--color-primary, #1890ff); color: var(--color-primary, #1890ff); }
.wbq-action:disabled { cursor: default; opacity: 0.5; }
.wbq-action.is-pass { border-color: #98d3bd; background: #edf9f3; color: #126348; }
.wbq-action.is-fail { border-color: #e6b5ae; background: #fff5f3; color: #9a332a; }
/* 确认与表单弹窗：挂在 body 下（Teleport）带遮罩居中。高度超出视口时只有表单区滚动，
   标题、提示与按钮始终可见 */
.wbq-action-overlay {
  position: fixed;
  inset: 0;
  z-index: var(--z-modal, 1000);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(15, 35, 59, 0.46);
}
.wbq-action-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  box-sizing: border-box;
  width: min(400px, calc(100vw - 48px));
  max-height: calc(100vh - 96px);
  margin: 0;
  padding: 16px 18px;
  border: 1px solid var(--border-2, #e8e8e8);
  border-radius: 10px;
  background: var(--bg-container, #fff);
  box-shadow: 0 12px 40px rgba(31, 42, 68, 0.22);
  color: var(--text-1, #1f2937);
  font-size: 12px;
}
.wbq-action-panel.has-fields { width: min(520px, calc(100vw - 48px)); }
.wbq-action-title { display: flex; gap: 8px; align-items: baseline; margin: 0; font-size: 12px; color: var(--text-1, #1f2937); }
.wbq-action-title span { overflow: hidden; color: var(--text-2, #475569); text-overflow: ellipsis; white-space: nowrap; }
.wbq-action-confirm { max-height: 35vh; overflow: auto; margin: 0; color: var(--text-2, #475569); font-size: 12px; line-height: 18px; white-space: pre-line; overflow-wrap: anywhere; }
/* 表单字段两列排布，多行文本通栏 */
.wbq-action-fields { display: grid; flex: 0 1 auto; gap: 8px 12px; grid-template-columns: repeat(2, minmax(0, 1fr)); min-height: 0; overflow: auto; }
.wbq-action-field { display: flex; flex-direction: column; gap: 4px; min-width: 0; color: var(--text-2, #475569); font-size: 12px; }
.wbq-action-field.is-textarea { grid-column: 1 / -1; }
.wbq-action-field select,
.wbq-action-field textarea,
.wbq-action-field input {
  box-sizing: border-box;
  width: 100%;
  padding: 6px 8px;
  border: 1px solid var(--border-2, #cbd5e1);
  border-radius: 6px;
  background: var(--bg-container, #fff);
  color: inherit;
  font: inherit;
  font-size: 12px;
}
.wbq-action-field select,
.wbq-action-field input { height: 30px; }
.wbq-action-field textarea { resize: vertical; }
@media (max-width: 720px) {
  .wbq-action-fields { grid-template-columns: minmax(0, 1fr); }
  .wbq-action-field.is-textarea { grid-column: auto; }
}
.wbq-action-error { margin: 0; color: #cf1322; font-size: 12px; }
.wbq-action-buttons { display: flex; justify-content: flex-end; gap: 6px; }
.wbq-action-buttons button {
  padding: 3px 10px;
  border: 1px solid var(--border-2, #cbd5e1);
  border-radius: 5px;
  background: var(--bg-container, #fff);
  color: var(--text-2, #334155);
  font-size: 12px;
  cursor: pointer;
}
.wbq-action-buttons button.is-primary { border-color: var(--color-primary, #1890ff); background: var(--color-primary, #1890ff); color: #fff; }
.wbq-action-buttons button:disabled { cursor: default; opacity: 0.5; }
.wbq-action-message { flex: none; margin: 0; padding: 8px 12px; border-bottom: 1px solid var(--border-1, #f0f0f0); font-size: 12px; }
.wbq-action-message.is-ok { background: #edf9f3; color: #126348; }
.wbq-action-message.is-error { background: #fff5f3; color: #9a332a; }

.wbq-list {
  flex: 1 1 0%;
  min-height: 0;
  overflow: auto;
  outline: none;
}

.wbq-list:focus-visible {
  box-shadow: inset 0 0 0 2px var(--color-primary-ring);
}

.wbq-list.is-review-cards { padding: 10px; background: var(--bg-layout); }
.is-review-cards .wbq-option {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 9px 8px;
  min-height: 102px;
  margin-bottom: 8px;
  padding: 12px;
  border: 1px solid var(--border-2);
  border-radius: 8px;
  background: var(--bg-container);
  box-shadow: 0 1px 2px rgba(31, 42, 68, 0.03);
  transition: border-color 0.15s ease, box-shadow 0.15s ease, transform 0.15s ease;
}
.is-review-cards .wbq-option:hover { border-color: #91caff; box-shadow: 0 3px 10px rgba(31, 42, 68, 0.07); transform: translateY(-1px); }
.is-review-cards .wbq-option.is-selected {
  border-color: var(--color-primary);
  background: linear-gradient(135deg, #f0f7ff 0%, #ffffff 70%);
  box-shadow: 0 0 0 1px rgba(24, 144, 255, 0.12), 0 3px 10px rgba(24, 144, 255, 0.10);
}
.is-review-cards .wbq-cell { min-width: 0; overflow: visible; }
.is-review-cards .wbq-cell[data-column="title"] { grid-column: 1 / -1; }
.is-review-cards .wbq-cell[data-column="decision"] { align-self: center; }
.is-review-cards .wbq-cell[data-column="stage"] { align-self: center; justify-self: end; }
.wbq-card-heading {
  display: -webkit-box;
  overflow: hidden;
  color: #26364a;
  font-size: 14px;
  font-weight: 600;
  line-height: 20px;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}
.wbq-card-meta {
  display: block;
  overflow: hidden;
  margin-top: 5px;
  color: #64748b;
  font-size: 12px;
  font-weight: 400;
  line-height: 18px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wbq-decision {
  display: inline-flex;
  align-items: center;
  min-height: 22px;
  padding: 1px 8px;
  border-radius: 999px;
  background: #e6f4ff;
  color: #0958d9;
  font-size: 12px;
  font-weight: 500;
}
/* 表格模式的窄列：胶囊不撑破单元格 */
.wbq-cell .wbq-decision { max-width: 100%; overflow: hidden; }
.wbq-decision[data-decision="reject"] { background: #fff1f0; color: #cf1322; }
.wbq-decision[data-decision="needs_evidence"],
.wbq-decision[data-decision="needs_action"] { background: #fff7e6; color: #ad6800; }

.wbq-row {
  display: flex;
  align-items: center;
  padding: 0 12px;
}

.wbq-head {
  position: sticky;
  top: 0;
  z-index: 1;
  height: 30px;
  background: var(--bg-muted);
  color: var(--text-3);
  font-size: 12px;
}

.wbq-head span {
  flex: 1 1 96px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.wbq-option {
  min-height: 44px;
  border-bottom: 1px solid var(--border-1);
  cursor: pointer;
}

.wbq-option:hover {
  background: var(--bg-hover);
}

.wbq-option.is-selected {
  background: var(--color-primary-bg);
  box-shadow: inset 3px 0 0 var(--color-primary);
}

.wbq-cell {
  flex: 1 1 96px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  color: var(--text-1);
}

.wbq-stage,
.wbq-source {
  display: inline-block;
  padding: 1px 6px;
  border-radius: var(--radius-pill);
  font-size: 12px;
  line-height: 18px;
}

.wbq-stage {
  background: var(--bg-hover);
  color: var(--text-2);
}

.wbq-stage[data-stage="review"] {
  background: rgba(250, 173, 20, 0.16);
  color: #ad6800;
}

.wbq-stage[data-stage="blocked"] {
  background: rgba(245, 34, 45, 0.12);
  color: #cf1322;
}

.wbq-stage[data-stage="working"] {
  background: var(--color-primary-bg);
  color: var(--color-primary-active);
}

.wbq-stage[data-stage="done"] {
  color: var(--text-3);
}

.wbq-source {
  background: var(--bg-muted);
  color: var(--text-3);
}

.wbq-state {
  margin: 0;
  padding: 24px 12px;
  color: var(--text-3);
  font-size: 13px;
  text-align: center;
}

.wbq-pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 12px;
  border-top: 1px solid var(--border-1);
  color: var(--text-3);
  font-size: 12px;
}

.wbq-pager button {
  height: 26px;
  padding: 0 10px;
  border: 1px solid var(--border-3);
  border-radius: var(--radius-sm);
  background: var(--bg-container);
  color: var(--text-2);
  font-size: 12px;
  cursor: pointer;
}

.wbq-pager button:disabled {
  color: var(--text-3);
  cursor: not-allowed;
}

/* —— 平台风格皮肤（队列优先工作台）：蓝灰表格、中性文字、描边操作按钮 —— */
.wbq.is-platform { background: var(--bg-container); }
.wbq.is-platform .wbq-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px 12px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--table-row-line, #c9def4);
  background: var(--bg-container);
}
.wbq.is-platform .wbq-filter { flex: 1 1 150px; min-width: 130px; color: var(--text-2); }
.wbq.is-platform .wbq-filter.is-advanced { grid-column: auto; }
.wbq.is-platform .wbq-search-filter { flex: 2 1 240px; grid-column: auto; grid-row: auto; }
.wbq.is-platform .wbq-stage-filter { flex: 0 0 120px; grid-column: auto; grid-row: auto; }
/* 日期范围要同时放得下两个日期输入，比单值条件宽 */
.wbq.is-platform .wbq-date-filter { flex: 1 1 240px; min-width: 230px; }
/* 进阶组从第二行开始：进阶组前那个通栏的零高度元素把后面的条件推到下一行。
   阶段与展开按钮始终在第一行右端（order 5），进阶组（order 10）排在换行元素（order 9）之后 */
.wbq.is-platform .wbq-stage-filter,
.wbq.is-platform .wbq-more { order: 5; }
.wbq.is-platform .wbq-filter-break { flex-basis: 100%; height: 0; order: 9; }
.wbq.is-platform .wbq-filter.is-advanced { order: 10; }
/* 展开筛选按钮收在第一行右端，描边与筛选控件一致 */
.wbq.is-platform .wbq-more {
  flex: none;
  grid-column: auto;
  grid-row: auto;
  align-self: flex-end;
  height: 30px;
  padding: 0 10px;
  border: 1px solid var(--border-3);
  border-radius: 4px;
  color: var(--text-2);
}
.wbq.is-platform .wbq-more:hover,
.wbq.is-platform .wbq-more[aria-expanded="true"] { background: var(--color-primary-bg); color: var(--color-primary-active); }
.wbq.is-platform .wbq-search-filter > span,
.wbq.is-platform .wbq-stage-filter > span { display: block; }
.wbq.is-platform .wbq-filter select,
.wbq.is-platform .wbq-filter input {
  height: 30px;
  border-color: var(--border-3);
  border-radius: 4px;
  font-size: 12px;
}
.wbq.is-platform .wbq-search-filter input { background: var(--bg-container); }
.wbq.is-platform .wbq-head {
  height: 40px;
  border-bottom: 1px solid var(--table-border, #799fc4);
  background: var(--table-header-bg, #e3effc);
  color: var(--table-header-text, #124474);
  font-weight: 600;
}
.wbq.is-platform .wbq-head span { text-align: center; }
/* 表格网格线：单元格之间画列线，列表两侧补外框（与参考产品表格一致）。
   行内边距改由单元格承担，列线通到行的上下边缘；文字靠上下内边距在 40px 行高里居中 */
.wbq.is-platform .wbq-list {
  border-right: 1px solid var(--table-border, #799fc4);
  border-left: 1px solid var(--table-border, #799fc4);
}
.wbq.is-platform .wbq-row { align-items: stretch; padding: 0; }
.wbq.is-platform .wbq-head span,
.wbq.is-platform .wbq-cell {
  box-sizing: border-box;
  padding: 10px 8px;
  border-right: 1px solid var(--table-row-line, #c9def4);
  line-height: 18px;
}
.wbq.is-platform .wbq-head span:last-child,
.wbq.is-platform .wbq-cell:last-child { border-right: 0; }
/* 操作格只有按钮：用弹性居中，免得按钮的基线对齐把行高撑出 40px */
.wbq.is-platform .wbq-cell[data-column="__actions"] {
  display: flex;
  align-items: center;
  justify-content: center;
  padding-top: 0;
  padding-bottom: 0;
}
.wbq.is-platform .wbq-option {
  min-height: 40px;
  border-bottom: 1px solid var(--table-row-line, #c9def4);
  background: var(--bg-container);
}
.wbq.is-platform .wbq-option:nth-child(even) { background: var(--table-zebra, #f7f9fc); }
.wbq.is-platform .wbq-option:hover { background: #eef6ff; }
.wbq.is-platform .wbq-option.is-selected {
  background: var(--color-primary-bg);
  box-shadow: inset 3px 0 0 var(--color-primary);
}
.wbq.is-platform .wbq-cell { color: var(--text-1); text-align: center; }
/* 决策与状态收敛为纯文字，仅“待人工反馈”用主蓝提示可操作 */
.wbq.is-platform .wbq-decision,
.wbq.is-platform .wbq-decision[data-decision="reject"],
.wbq.is-platform .wbq-decision[data-decision="needs_evidence"],
.wbq.is-platform .wbq-decision[data-decision="needs_action"] {
  display: inline;
  min-height: 0;
  padding: 0;
  border-radius: 0;
  background: transparent;
  color: var(--text-1);
  font-weight: 400;
}
.wbq.is-platform .wbq-stage,
.wbq.is-platform .wbq-stage[data-stage="blocked"],
.wbq.is-platform .wbq-stage[data-stage="working"] {
  padding: 0;
  border-radius: 0;
  background: transparent;
  color: var(--text-2);
}
.wbq.is-platform .wbq-stage[data-stage="review"] { background: transparent; color: var(--color-primary); }
.wbq.is-platform .wbq-stage[data-stage="done"] { color: var(--text-3); }
/* 操作列：平台同款小号描边按钮（通过/详情蓝、 不通过红） */
.wbq.is-platform .wbq-actions { gap: 6px; }
.wbq.is-platform .wbq-action,
.wbq.is-platform .wbq-action.is-pass {
  height: 24px;
  padding: 0 8px;
  border: 1px solid var(--color-primary);
  border-radius: 4px;
  background: #f6faff;
  color: var(--color-primary);
  font-size: 12px;
  line-height: 22px;
}
.wbq.is-platform .wbq-action:hover { background: #fff; opacity: 0.85; }
.wbq.is-platform .wbq-action.is-fail { border-color: #f9523e; background: #f6faff; color: #f9523e; }
.wbq.is-platform .wbq-action-message.is-ok { background: var(--color-primary-bg); color: var(--color-primary-active); }
.wbq.is-platform .wbq-action-message.is-error { background: var(--color-danger-bg); color: var(--color-danger); }
.wbq.is-platform .wbq-pager {
  justify-content: flex-end;
  border-top: 1px solid var(--table-row-line, #c9def4);
}
.wbq.is-platform .wbq-pager button { border-color: var(--border-3); border-radius: 4px; }
</style>

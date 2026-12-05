<template>
  <div class="wbq">
    <!-- 阶段筛选是骨架自带的控件，场景没有声明任何筛选时也必须可用 -->
    <div class="wbq-filters">
      <label v-for="filter in filterDefs" :key="filter.key" class="wbq-filter">
        <span>{{ filter.label }}</span>
        <select
          v-if="filter.type === 'select'"
          :value="wb.filters[filter.key] ?? ''"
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
          @change="wb.setFilters({ [filter.key]: $event.target.value })"
        />
        <input
          v-else-if="filter.type === 'date'"
          type="date"
          :value="wb.filters[filter.key] ?? ''"
          @change="wb.setFilters({ [filter.key]: $event.target.value })"
        />
        <span v-else class="wbq-range">
          <input
            type="date"
            :value="rangeOf(filter).start"
            @change="wb.setFilters({ [filter.key]: { ...rangeOf(filter), start: $event.target.value } })"
          />
          <em>至</em>
          <input
            type="date"
            :value="rangeOf(filter).end"
            @change="wb.setFilters({ [filter.key]: { ...rangeOf(filter), end: $event.target.value } })"
          />
        </span>
      </label>
      <label class="wbq-filter">
        <span>阶段</span>
        <select :value="wb.stageFilter" @change="wb.setStageFilter($event.target.value)">
          <option value="">未结束</option>
          <option v-for="stage in WORKBENCH_STAGES" :key="stage" :value="stage">{{ WORKBENCH_STAGE_LABELS[stage] }}</option>
        </select>
      </label>
    </div>

    <div
      ref="listRef"
      class="wbq-list"
      role="listbox"
      aria-label="工作项"
      tabindex="0"
      data-workbench-queue
      :aria-activedescendant="currentIndex < 0 ? undefined : `wbq-option-${currentIndex}`"
      @keydown="onKeydown"
    >
      <div class="wbq-row wbq-head" aria-hidden="true">
        <span v-for="column in columns" :key="column.key" :style="cellStyle(column)">{{ column.label }}</span>
      </div>
      <div
        v-for="(item, index) in wb.visibleItems"
        :id="`wbq-option-${index}`"
        :key="item.subjectId"
        class="wbq-row wbq-option"
        :class="{ 'is-selected': item.subjectId === wb.currentId }"
        role="option"
        :aria-selected="item.subjectId === wb.currentId"
        @click="wb.select(item.subjectId)"
      >
        <span v-for="column in columns" :key="column.key" class="wbq-cell" :style="cellStyle(column)" :title="cellText(column, item)">
          <span v-if="column.key === 'stage'" class="wbq-stage" :data-stage="item.stage">{{ WORKBENCH_STAGE_LABELS[item.stage] }}</span>
          <span v-else-if="column.key === 'source' && item.source" class="wbq-source">{{ WORKBENCH_SOURCE_LABELS[item.source] }}</span>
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
import { computed, nextTick, ref, watch } from 'vue'
import { useWorkbenchContext } from './useWorkbench.js'
import { WORKBENCH_SOURCE_LABELS, WORKBENCH_STAGES, WORKBENCH_STAGE_LABELS } from './workbenchCore.js'

const props = defineProps({
  // 场景在定义的 queue 里声明的筛选与列。列留空时用骨架的默认四列。
  filters: { type: Array, default: () => [] },
  columns: { type: Array, default: () => [] }
})

const DEFAULT_COLUMNS = Object.freeze([
  { key: 'title', label: '标题' },
  { key: 'stage', label: '阶段', width: 76 },
  { key: 'occurredAt', label: '时间', width: 128 }
])

const wb = useWorkbenchContext()
const listRef = ref(null)
const filterDefs = computed(() => props.filters || [])
const columns = computed(() => (props.columns.length ? props.columns : DEFAULT_COLUMNS))
const currentIndex = computed(() => wb.visibleItems.findIndex(item => item.subjectId === wb.currentId))

const optionsOf = filter => {
  const { options } = filter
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

const cellText = (column, item) => {
  if (column.format) return String(column.format(item) ?? '')
  if (column.key === 'occurredAt') return displayTime(item.occurredAt)
  return String(item[column.key] ?? '')
}

// 声明了 width 的列以该宽度为基准，空间不够时按比例收缩；没声明的列平分剩余宽度，
// 但至少保留 min-width，保证标题列不会被固定列挤没。
const cellStyle = column => (column.width ? { flex: `0 1 ${column.width}px` } : { flex: '1 1 96px', minWidth: '96px' })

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
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--border-1);
}

.wbq-filter {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--text-2);
}

.wbq-filter select,
.wbq-filter input {
  height: 28px;
  padding: 0 8px;
  border: 1px solid var(--border-3);
  border-radius: var(--radius-sm);
  background: var(--bg-container);
  color: var(--text-1);
  font-size: 12px;
}

.wbq-range {
  display: flex;
  align-items: center;
  gap: 4px;
}

.wbq-range input {
  flex: 1 1 0%;
  min-width: 0;
}

.wbq-range em {
  color: var(--text-3);
  font-style: normal;
}

.wbq-list {
  flex: 1 1 0%;
  min-height: 0;
  overflow: auto;
  outline: none;
}

.wbq-list:focus-visible {
  box-shadow: inset 0 0 0 2px var(--color-primary-ring);
}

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
</style>

<template>
  <section
    class="wot"
    :style="{
      // 高度不够时带先让（收缩系数 10），让到曲线的基准高度为止；再不够才轮到曲线压缩
      flex: `0 10 ${wanted.height}px`,
      '--wot-rows': wanted.rows,
      '--wot-left': `${inset.left}px`,
      '--wot-right': `${inset.right}px`,
    }"
    aria-label="事件脉络"
  >
    <div ref="frameRef" class="wot-frame">
      <!-- 日界线与光标是轨道的直接子元素，横向定位基准含左留白 -->
      <i
        v-for="tick in dayTicks"
        :key="`day-${tick.time}`"
        class="wot-day-line"
        :style="at(layout.toX(tick.time))"
      ></i>
      <!-- 下方曲线上点选的时刻、悬停的时刻：同一条竖线延伸到时间线上，看此刻有哪些事件 -->
      <i v-if="markX !== null" class="wot-cursor is-mark" :style="at(markX)"></i>
      <i v-if="hoverX !== null" class="wot-cursor" :style="at(hoverX)"></i>

      <template v-for="side in SIDES" :key="side">
        <!-- 轴上方是系统与数据，轴下方是人的处置；两侧结构相同，只差贴轴的方向 -->
        <div :ref="element => setSideRef(side, element)" :class="['wot-side', `wot-side--${side}`]">
          <span class="wot-side-tag">{{ SIDE_TAGS[side] }}</span>
          <!-- 这一侧没有任何带时间的事件（如 PM2.5 工单没有质控与处置记录）：写明是"没有"，而不是留白 -->
          <p v-if="layout.ready && !columnsOf(side).length" class="wot-empty">{{ emptyHintOf(side) }}</p>
          <article
            v-for="column in columnsOf(side)"
            :key="column.key"
            :class="['wot-card', { 'is-pinned': column.pinned, 'is-expanded': isExpanded(column.key), 'has-selected': column.allRows.some(row => row.selected) }]"
            :style="cardStyle(column)"
            :aria-label="columnLabel(column)"
          >
            <header v-if="showHead(column)" class="wot-card-head">{{ column.label }}</header>
            <button
              v-for="row in rowsOf(column)"
              :key="row.id"
              type="button"
              :class="['wot-row', `tone-${row.tone}`, { 'is-selected': row.selected, 'is-hot': row.id === hoverId, 'is-offwindow': row.offwindow }]"
              :title="rowTitle(row)"
              :aria-pressed="row.selected"
              @click="emit('select', row.id)"
              @mouseenter="hoverId = row.id"
              @mouseleave="hoverId = null"
            >
              <time>{{ row.timeText }}</time>
              <i class="wot-dot" aria-hidden="true"></i>
              <span class="wot-row-text">{{ row.title }}</span>
            </button>
            <button
              v-if="column.folded"
              type="button"
              class="wot-more"
              :aria-expanded="isExpanded(column.key)"
              @click="toggle(column.key)"
            >{{ isExpanded(column.key) ? '收起' : `另有 ${column.folded} 条` }}</button>
          </article>
        </div>

        <div :class="['wot-lane', `wot-lane--${side}`]">
          <i v-for="column in columnsOf(side)" :key="`link-${column.key}`" class="wot-link" :style="inner(column.anchorX)"></i>
          <button
            v-for="marker in markersOf(side)"
            :key="marker.node.id"
            type="button"
            :class="markerClass(marker)"
            :style="markerStyle(marker)"
            :title="markerTitle(marker)"
            :aria-label="markerTitle(marker)"
            :aria-pressed="marker.node.id === selectedId"
            @click="emit('select', marker.node.id)"
            @mouseenter="hoverId = marker.node.id"
            @mouseleave="hoverId = null"
          ></button>
        </div>
      </template>

      <div class="wot-axis"></div>

      <div class="wot-ticks">
        <span
          v-for="tick in ticks"
          :key="`tick-${tick.time}`"
          :class="['wot-tick', `align-${tickAlign(tick)}`, { 'is-day': tick.day }]"
          :style="inner(layout.toX(tick.time))"
        >{{ tick.day ? fmtDay(tick.time) : fmtClock(tick.time) }}</span>
      </div>
    </div>
  </section>
</template>

<script setup>
// 横向时间线带：工单审核与智能事件研判共用。排布规则在 jiangsuWorkOrderTimeline.js
// （纯逻辑，有单测）；这里只负责量宽高、渲染卡片与轴上的标记，并把点选抛给主工作面去切换节点证据。
// 节点用 DOM 按钮渲染而不是 canvas：可聚焦、可悬停、可读屏。横轴范围与下方小时曲线一致，
// 左右留白也保持相同，两条横轴才逐像素对齐。
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { fmtClock, fmtDay, fmtDayClock, fmtSpan, layoutTimeline, timelineTicks } from './jiangsuWorkOrderTimeline.js'

const props = defineProps({
  nodes: { type: Array, default: () => [] },
  range: { type: Object, required: true },
  selectedId: { type: String, default: null },
  cardWidth: { type: Number, default: 160 },
  // 行数上限；实际显示几行还受时间线带高度约束（见 fittedRows）
  maxRows: { type: Number, default: 8 },
  // 下方曲线当前悬停的时刻：在时间线上画一条浅色竖线
  hoverAt: { type: Number, default: null },
  // 下方曲线上点选的时刻（时刻切片所在的小时）：在时间线上画一条深色虚线
  markAt: { type: Number, default: null },
  inset: { type: Object, default: () => ({ left: 48, right: 12 }) },
  // 某一侧没有任何带时间节点时的提示文案（不同场景的空侧含义不同）
  emptyHints: { type: Object, default: null },
})
const emit = defineEmits(['select'])

const SIDES = ['system', 'people']
const SIDE_TAGS = { system: '系统', people: '处置' }
const SIDE_EMPTY = { system: '窗口内没有质控任务与数据处置记录', people: '没有带时间的工单处置节点' }
const emptyHintOf = side => props.emptyHints?.[side] || SIDE_EMPTY[side]
const ROW_HEIGHT = 22
// "另有 N 条"入口一行的高度，以及卡片上下各留的间隙与边框
const MORE_HEIGHT = 20
const CARD_CHROME = 6
// 两侧轴带、轴线、刻度这些不放卡片的部分；带至少要放下"每侧一行 + 折叠入口"
const LANE_CHROME = 48
const MIN_HEIGHT = LANE_CHROME + 2 * (ROW_HEIGHT + MORE_HEIGHT + CARD_CHROME)
const HEAD_HEIGHT = 16
const BALANCED_ROWS = 'minmax(0, 1fr) 16px 1px 15px 16px minmax(0, 1fr)'
const sideRefs = { system: ref(null), people: ref(null) }
const sideHeights = ref({ system: 0, people: 0 })
const frameRef = ref(null)
const frameWidth = ref(0)
const frameHeight = ref(0)
const hoverId = ref(null)
const expandedKeys = ref([])

const setSideRef = (side, element) => { sideRefs[side].value = element }

function measure() {
  frameWidth.value = frameRef.value?.clientWidth || 0
  frameHeight.value = frameRef.value?.clientHeight || 0
  const next = {}
  for (const side of SIDES) next[side] = sideRefs[side].value?.clientHeight || 0
  sideHeights.value = next
}

let observer = null
onMounted(() => {
  measure()
  observer = new ResizeObserver(measure)
  if (frameRef.value) observer.observe(frameRef.value)
  for (const side of SIDES) if (sideRefs[side].value) observer.observe(sideRefs[side].value)
})
onBeforeUnmount(() => observer?.disconnect())

const plotWidth = computed(() => Math.max(0, frameWidth.value - (props.inset.left || 0) - (props.inset.right || 0)))
const layoutWith = maxRows => layoutTimeline(props.nodes, props.range, {
  width: plotWidth.value,
  cardWidth: props.cardWidth,
  maxRows,
  selectedId: props.selectedId,
})

// 带想要的高度：每侧最宽的一列放得下（最多 maxRows 行），放不下时留一行折叠入口，两端的固定列
// 另加一行表头。由"不受高度约束"的排布算出，与当前实际高度无关，不会和实测高度互相牵动；
// 主工作面把想要的高度给带，空间不够时带可压缩（见根元素的 flex 与 min-height），余下都给曲线。
const need = computed(() => {
  const full = layoutWith(props.maxRows)
  if (!full.ready) return { height: 0, rows: BALANCED_ROWS }
  const side = name => {
    const columns = full.columns.filter(column => column.side === name)
    if (!columns.length) return ROW_HEIGHT
    const rows = Math.max(...columns.map(column => Math.min(column.allRows.length, props.maxRows)))
    const pinned = columns.some(column => column.pinned) ? HEAD_HEIGHT : 0
    return rows * ROW_HEIGHT + (columns.some(column => column.allRows.length > props.maxRows) ? MORE_HEIGHT : 0) + pinned
  }
  const system = side('system')
  const people = side('people')
  return {
    height: LANE_CHROME + system + people + 2 * CARD_CHROME,
    // 被压缩时两侧对半分（各自至少放得下一行加折叠入口）；给足了高度就按需要分配。
    // 份额里带上各自的间隙与边框，两侧加起来正好是带扣掉轴带后的高度，不多不少。
    rows: frameHeight.value < LANE_CHROME + system + people + 2 * CARD_CHROME - 2
      ? BALANCED_ROWS
      : `minmax(0, ${system + CARD_CHROME}fr) 16px 1px 15px 16px minmax(0, ${people + CARD_CHROME}fr)`,
  }
})
const wanted = computed(() => (need.value.height ? need.value : { height: MIN_HEIGHT, rows: BALANCED_ROWS }))

// 每侧实际显示几行由该侧的实际高度决定：先保证卡片不出界，再受 maxRows 约束。
// 有折叠时卡片要多出"另有 N 条"一行，放不下就少排一行。
const rowsFit = (name, height) => {
  const cap = Math.max(1, Math.min(props.maxRows, Math.floor((height - CARD_CHROME) / ROW_HEIGHT)))
  const folds = layoutWith(cap).columns.some(column => column.side === name && column.folded > 0)
  return folds && cap * ROW_HEIGHT + MORE_HEIGHT + CARD_CHROME > height ? Math.max(1, cap - 1) : cap
}
// 两侧的行数上限各自按各自的高度算，互不影响（系统侧通常比处置侧多）
const rowsBySide = computed(() => ({
  system: rowsFit('system', sideHeights.value.system),
  people: rowsFit('people', sideHeights.value.people),
}))
const layout = computed(() => layoutWith(rowsBySide.value))
const ticks = computed(() => (layout.value.ready ? timelineTicks(props.range, plotWidth.value) : []))
// 端点上的日界线与边框重合，只画落在范围内部的
const dayTicks = computed(() => ticks.value.filter(tick => tick.day && tick.time > props.range.start && tick.time < props.range.end))
// 落在取证窗口外的时刻不画
const xOf = time => (time === null || time === undefined || !layout.value.ready || time < props.range.start || time > props.range.end
  ? null
  : layout.value.toX(time))
const hoverX = computed(() => xOf(props.hoverAt))
const markX = computed(() => xOf(props.markAt))

const columnsOf = side => layout.value.columns.filter(column => column.side === side)
const markersOf = side => layout.value.markers.filter(marker => marker.node.side === side)

// 横向定位有两套基准：轨道的直接子元素（日界线、光标）从轨道外沿算起，要加上左留白；
// 卡片、标记、刻度在按内容区排布的网格项里，基准已经扣掉留白，直接用轨道内坐标。
const at = x => ({ left: `calc(var(--wot-left) + ${x}px)` })
const inner = x => ({ left: `${x}px` })
const cardStyle = column => ({ ...inner(column.left), width: `${column.width}px` })
// 时段画成横条（最窄 6px），时刻画成圆点。
const markerStyle = marker => (marker.xEnd - marker.x > 3
  ? { ...inner(marker.x), width: `${Math.max(6, marker.xEnd - marker.x)}px` }
  : { ...inner(marker.x - 5), width: '10px' })
// 曲线上悬停到某一刻时，轴上正在进行的时段与该时刻的事件一并提亮，上下对应一眼可见
const isHot = marker => marker.node.id === hoverId.value
  || (props.hoverAt !== null && props.hoverAt !== undefined
    && marker.node.start <= props.hoverAt && (marker.node.end ?? marker.node.start) >= props.hoverAt)
const markerClass = marker => [
  'wot-mark',
  `tone-${marker.node.tone}`,
  { 'is-span': marker.xEnd - marker.x > 3, 'is-selected': marker.node.id === props.selectedId, 'is-hot': isHot(marker) },
]
const markerTitle = marker => `${fmtSpan(marker.node.start, marker.node.end)} · ${marker.node.title}`
const rowTitle = row => `${row.spanText} · ${row.title}`

const tickAlign = tick => {
  const x = layout.value.toX(tick.time)
  if (x < 28) return 'start'
  if (x > plotWidth.value - 28) return 'end'
  return 'middle'
}

// 窗口外的事件收在两端的固定列里，不按时间比例定位，只有它们需要表头说明。
const showHead = column => Boolean(column.pinned)
const columnLabel = column => (column.pinned ? column.label : fmtDayClock(column.time))
const isExpanded = key => expandedKeys.value.includes(key)
const rowsOf = column => (isExpanded(column.key) ? column.allRows : column.rows)
function toggle(key) {
  expandedKeys.value = isExpanded(key)
    ? expandedKeys.value.filter(item => item !== key)
    : [...expandedKeys.value, key]
}
</script>

<style scoped>
.wot {
  --wot-left: 48px;
  --wot-right: 12px;
  --wot-rows: minmax(0, 1fr) 16px 1px 15px 16px minmax(0, 1fr);
  position: relative;
  display: flex;
  flex-direction: column;
  min-width: 0;
  /* 至少放下每侧一行加折叠入口；想要的高度由脚本按行数算出，空间不够时从这里开始压缩 */
  min-height: 144px;
  background: var(--bg-container);
}

/* 六行自上而下：系统侧卡片 / 系统侧轴带 / 轴线 / 刻度 / 处置侧轴带 / 处置侧卡片 */
.wot-frame {
  position: relative;
  display: grid;
  flex: 1 1 0%;
  grid-template-rows: var(--wot-rows);
  min-height: 0;
  padding: 0 var(--wot-right) 0 var(--wot-left);
}
.wot-side--system { grid-row: 1; }
.wot-lane--system { grid-row: 2; }
.wot-axis { grid-row: 3; }
.wot-ticks { grid-row: 4; }
.wot-lane--people { grid-row: 5; }
.wot-side--people { grid-row: 6; }

/* 日界线贯穿上下，和曲线里的同一条线对齐 */
.wot-day-line {
  position: absolute;
  top: 0;
  bottom: 0;
  width: 0;
  border-left: 1px dashed rgba(17, 24, 39, .16);
  pointer-events: none;
}

.wot-axis { background: rgba(17, 24, 39, .3); }

.wot-cursor {
  position: absolute;
  top: 0;
  bottom: 0;
  z-index: 1;
  width: 0;
  border-left: 1px solid rgba(22, 119, 255, .4);
  pointer-events: none;
}
.wot-cursor.is-mark { border-left: 1px dashed rgba(22, 119, 255, .9); }

.wot-ticks { position: relative; }
.wot-tick {
  position: absolute;
  top: 0;
  font-size: 10px;
  line-height: 15px;
  color: var(--text-3);
  white-space: nowrap;
}
.wot-tick.is-day { color: var(--text-2); font-weight: 600; }
.wot-tick.align-middle { transform: translateX(-50%); }
.wot-tick.align-end { transform: translateX(-100%); }

.wot-lane { position: relative; }
/* 引导线：从卡片边缘接到轴上对应时刻；下侧的要穿过刻度行与轴线 */
.wot-link {
  position: absolute;
  top: 0;
  bottom: 0;
  width: 0;
  border-left: 1px solid rgba(17, 24, 39, .26);
  pointer-events: none;
}
.wot-lane--people .wot-link { top: -16px; }

.tone-process { --tone: #2563c4; }
.tone-pass { --tone: var(--color-success, #1e7f46); }
.tone-fail { --tone: var(--color-danger, #cf1322); }
.tone-unknown { --tone: #94a3b8; }
.tone-exclude { --tone: #d4380d; }
.tone-uncertain { --tone: #d48806; }
.tone-keep { --tone: #389e0d; }
.tone-missing { --tone: #64748b; }
/* 智能事件研判：线索告警是事件的起点（红），AI 研判轮次与焦点竖线同色（蓝） */
.tone-clue { --tone: var(--color-danger, #cf1322); }
.tone-judge { --tone: #1677ff; }

.wot-dot,
.wot-mark { background: var(--tone); }

.wot-dot { flex: none; width: 8px; height: 8px; border-radius: 50%; }

.wot-mark {
  position: absolute;
  box-sizing: border-box;
  height: 10px;
  padding: 0;
  border: 0;
  border-radius: 5px;
  background-clip: padding-box;
  cursor: pointer;
  transition: box-shadow .12s ease, transform .12s ease;
}
/* 时刻画成带白边的圆点：压在同色的时段横条上（合格的质控落在保留区间里）也看得见 */
.wot-mark:not(.is-span) { border: 2px solid var(--bg-container, #fff); }
.wot-lane--system .wot-mark { bottom: 3px; }
.wot-lane--people .wot-mark { top: 3px; }
.wot-mark.is-span { height: 6px; border-radius: 3px; }
.wot-lane--system .wot-mark.is-span { bottom: 5px; }
.wot-lane--people .wot-mark.is-span { top: 5px; }
/* 保留区间是"数据有效"的背景状态：画得比剔除、待补证细且浅，让要核验的区间先被看到 */
.wot-mark.is-span.tone-keep,
.wot-mark.is-span.tone-missing { height: 4px; border-radius: 2px; opacity: .62; }
.wot-lane--system .wot-mark.is-span.tone-keep,
.wot-lane--system .wot-mark.is-span.tone-missing { bottom: 6px; }
.wot-lane--people .wot-mark.is-span.tone-keep,
.wot-lane--people .wot-mark.is-span.tone-missing { top: 6px; }
.wot-mark:hover,
.wot-mark.is-hot { transform: scaleY(1.5); }
.wot-mark.is-selected { box-shadow: 0 0 0 3px color-mix(in srgb, var(--tone) 26%, transparent); }

.wot-side { position: relative; min-width: 0; }
.wot-side-tag {
  position: absolute;
  right: calc(100% + 4px);
  font-size: 11px;
  line-height: 1;
  color: var(--text-3);
  white-space: nowrap;
}
.wot-side--system .wot-side-tag { bottom: 3px; }
.wot-side--people .wot-side-tag { top: 3px; }

.wot-card {
  position: absolute;
  z-index: 2;
  display: grid;
  /* 单列固定为卡片宽：行里的长标题（线索告警内容可达数百 px）不会把隐式轨道撑出卡片外 */
  grid-template-columns: minmax(0, 1fr);
  box-sizing: border-box;
  border: 1px solid var(--border-2, #dbe3ec);
  border-radius: 6px;
  background: var(--bg-container, #fff);
  box-shadow: 0 1px 2px rgba(31, 42, 68, .08);
  overflow: hidden;
}
.wot-side--system .wot-card { bottom: 0; }
.wot-side--people .wot-card { top: 0; }
.wot-card:hover,
.wot-card.has-selected { z-index: 3; border-color: var(--color-primary, #1677ff); }
/* 展开折叠的行时卡片撑满整条时间线带的高度，盖住这一段的轴，看完收起 */
.wot-card.is-expanded {
  z-index: 5;
  top: 0;
  bottom: 0;
  overflow-y: auto;
  box-shadow: 0 4px 14px rgba(31, 42, 68, .18);
}

.wot-card-head {
  padding: 1px 8px;
  border-bottom: 1px solid var(--border-1, #eef2f7);
  background: var(--bg-muted, #f5f7fa);
  color: var(--text-3);
  font-size: 11px;
  line-height: 16px;
}

.wot-row {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  min-width: 0;
  height: 22px;
  padding: 0 8px;
  border: 0;
  background: transparent;
  color: var(--text-1, #1f2937);
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.wot-row time {
  flex: none;
  min-width: 34px;
  color: var(--text-3, #64748b);
  font-family: var(--font-mono, Consolas, "Courier New", monospace);
  font-size: 11px;
}
.wot-row-text { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* 需要人看一眼的行（剔除、待补证、不合格）文字着色；保留区间是背景状态，文字减淡 */
.wot-row.tone-exclude .wot-row-text,
.wot-row.tone-fail .wot-row-text,
.wot-row.tone-clue .wot-row-text { color: #c2361a; }
.wot-row.tone-uncertain .wot-row-text { color: #ad6800; }
.wot-row.tone-keep .wot-row-text { color: var(--text-2, #475569); }
.wot-row:hover,
.wot-row.is-hot { background: var(--color-primary-bg, #eaf3ff); }
.wot-row.is-selected {
  background: var(--color-primary-bg, #eaf3ff);
  box-shadow: inset 3px 0 0 var(--color-primary, #1677ff);
  font-weight: 600;
}

.wot-more {
  height: 20px;
  border: 0;
  border-top: 1px dashed var(--border-2, #dbe3ec);
  background: var(--bg-muted, #f5f7fa);
  color: var(--color-primary, #1677ff);
  font: inherit;
  font-size: 11px;
  cursor: pointer;
}

.wot-empty {
  position: absolute;
  top: 50%;
  left: 0;
  right: 0;
  margin: 0;
  color: var(--text-3);
  font-size: 12px;
  text-align: center;
  transform: translateY(-50%);
}
</style>

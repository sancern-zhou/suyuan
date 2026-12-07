<template>
  <article class="tlc">
    <div ref="surface" class="tlc-surface" role="img" :aria-label="title || '监测数据时序图'"></div>
    <!-- 选中时刻的标签：ECharts 的 markLine 标签在竖线上强制竖排，这里用覆盖层放一个横向的 -->
    <span v-if="focusLabel" class="tlc-focus" :class="{ 'is-left': focusOnLeft }" :style="focusStyle">{{ focusLabel }}</span>
    <div v-if="$slots.tools" class="tlc-tools"><slot name="tools"></slot></div>
  </article>
</template>

<script setup>
// 故障工单审核时间线视图里的小时曲线：全程铺开、不缩放，横轴范围与上方时间线带一致
// （范围与左右留白都由调用方给同一份），时刻上下逐像素对齐。
// 不复用 ReviewTimeSeriesChart：那张图自带缩放滑块与自算的横轴范围，面向对话里的通用时序图。
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts/core'
import {
  GridComponent,
  LegendComponent,
  MarkAreaComponent,
  MarkLineComponent,
  TitleComponent,
  TooltipComponent
} from 'echarts/components'
import { LineChart } from 'echarts/charts'
import { CanvasRenderer } from 'echarts/renderers'
import { normalizeReviewPoints } from '@/components/visualization/reviewTimeSeriesData.js'
import { fmtClock, fmtDayClock, fmtNodeWhen, toTime } from './jiangsuWorkOrderTimeline.js'
import { CHART_TEXT_1 } from '../../services/chart/chartColors'
echarts.use([GridComponent, LegendComponent, MarkAreaComponent, MarkLineComponent, TitleComponent, TooltipComponent, LineChart, CanvasRenderer])

const props = defineProps({
  title: { type: String, default: '' },
  series: { type: Array, default: () => [] },
  unit: { type: String, default: '' },
  // 与时间线带共用的时间范围与左右留白
  range: { type: Object, required: true },
  inset: { type: Object, default: () => ({ left: 48, right: 12 }) },
  // 轴上要画成阴影的时段（时间线上的处置区间）
  intervals: { type: Array, default: () => [] },
  // 事件本身的起止窗口（智能事件研判）：画成贯穿的蓝色浅底，与处置阴影区分
  window: { type: Object, default: null },
  // 时间线上的全部节点，悬停时列出当时正在发生的事件
  nodes: { type: Array, default: () => [] },
  // 当前选中的节点：在曲线上画一条贯穿的竖线（时段再加一层高亮）
  focus: { type: Object, default: null },
  // 时刻切片所在的时刻：画一条灰色虚线，与时间线带里的同一条线对应
  markAt: { type: Number, default: null },
  // 右上角工具区（污染物切换等）占了多宽，图例让开这段
  toolsWidth: { type: Number, default: 0 },
})
const emit = defineEmits(['pick', 'hover'])

const surface = ref(null)
const surfaceWidth = ref(0)
let chart = null
let observer = null

const HIGHLIGHT = { exclude: 'rgba(212, 56, 13, .22)', uncertain: 'rgba(212, 136, 6, .24)' }
const SHADE = { exclude: 'rgba(212, 56, 13, .11)', uncertain: 'rgba(212, 136, 6, .12)' }
const FOCUS_COLOR = '#1677ff'
const GRID_TOP = 26

const normalizedSeries = computed(() => props.series
  .map((item, index) => ({
    name: item?.name || `序列 ${index + 1}`,
    color: item?.color || '#2f86e0',
    unit: item?.unit || '',
    points: normalizeReviewPoints(item?.points, 'hour'),
  }))
  .filter(item => item.points.length))

const unitMap = computed(() => Object.fromEntries(normalizedSeries.value.map(item => [item.name, item.unit])))

const numberText = value => {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '-'
  const number = Number(value)
  return Math.abs(number) >= 100 ? number.toFixed(0) : String(Math.round(number * 1000) / 1000)
}

const inRange = time => Number.isFinite(time) && time >= props.range.start && time <= props.range.end

// 事件窗口：裁进轴范围内，画成蓝色浅底（与剔除/待补证的暖色阴影区分）
const eventWindow = computed(() => {
  const start = Math.max(props.window?.start ?? -Infinity, props.range.start)
  const end = Math.min(props.window?.end ?? -Infinity, props.range.end)
  return end > start ? { start, end } : null
})

// 阴影时段：只画取证窗口内的部分；被选中的时段颜色更深。事件窗口的蓝底垫在最底层。
const areas = computed(() => {
  const result = props.intervals
    .filter(area => area.tone === 'exclude' || area.tone === 'uncertain')
    .map(area => {
      const start = Math.max(area.start, props.range.start)
      const end = Math.min(area.end ?? area.start, props.range.end)
      if (!(end > start)) return null
      const selected = props.focus?.id === area.id
      return [{
        name: `${area.title} ${fmtClock(area.start)}~${fmtClock(area.end)}`,
        xAxis: start,
        itemStyle: { color: selected ? HIGHLIGHT[area.tone] : SHADE[area.tone] },
      }, { xAxis: end }]
    })
    .filter(Boolean)
  if (eventWindow.value) {
    result.push([{
      name: `事件窗口 ${fmtClock(props.window.start)}~${fmtClock(props.window.end)}`,
      xAxis: eventWindow.value.start,
      itemStyle: { color: 'rgba(22, 119, 255, .08)' },
    }, { xAxis: eventWindow.value.end }])
  }
  return result
})

// 竖线：选中的节点起点（实线，标签用覆盖层画）与点选的时刻（虚线），加每天的日界线（与时间线带里的虚线对齐）。
// 竖线画在节点的起始时刻，与时间线带上同一节点标记的左端上下对齐。
const focusStart = computed(() => (props.focus ? toTime(props.focus.start) : null))
const lines = computed(() => {
  const result = []
  if (inRange(focusStart.value)) {
    result.push({ xAxis: focusStart.value, lineStyle: { color: FOCUS_COLOR, width: 1.5, type: 'solid' }, label: { show: false }, symbol: 'none' })
  }
  if (props.markAt !== null && props.markAt !== focusStart.value && inRange(props.markAt)) {
    result.push({ xAxis: props.markAt, lineStyle: { color: 'rgba(71, 85, 105, .8)', width: 1, type: 'dashed' }, label: { show: false }, symbol: 'none' })
  }
  const first = new Date(props.range.start)
  first.setHours(0, 0, 0, 0)
  for (let time = first.getTime() + 24 * 3600000, guard = 0; time < props.range.end && guard < 30; time += 24 * 3600000, guard += 1) {
    result.push({ xAxis: time, lineStyle: { color: 'rgba(17, 24, 39, .16)', type: 'dashed' }, label: { show: false }, symbol: 'none' })
  }
  return result
})

// 选中时刻的标签位置：与曲线共用同一套横轴换算（范围、留白一致），贴在竖线顶端。
const focusLabel = computed(() => (inRange(focusStart.value) ? fmtClock(focusStart.value) : ''))
const plotWidth = computed(() => Math.max(0, surfaceWidth.value - (props.inset.left || 0) - (props.inset.right || 0)))
const focusX = computed(() => {
  if (!inRange(focusStart.value)) return null
  return (props.inset.left || 0) + ((focusStart.value - props.range.start) / (props.range.end - props.range.start)) * plotWidth.value
})
// 靠近右边缘时把标签放到竖线左侧，免得被裁掉
const focusOnLeft = computed(() => focusX.value !== null && plotWidth.value - (focusX.value - (props.inset.left || 0)) < 48)
const focusStyle = computed(() => (focusX.value === null ? {} : { left: `${focusX.value}px`, top: `${GRID_TOP + 3}px` }))

const atTime = time => props.nodes.filter(node => {
  if (node.start > time) return false
  return node.end == null || node.end >= time
}).slice(0, 3)

const escapeTooltip = value => String(value ?? '').replace(/[&<>"']/g, character => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
}[character]))

const tooltipFormatter = params => {
  const rows = Array.isArray(params) ? params : [params]
  const timestamp = rows[0]?.value?.[0]
  if (!Number.isFinite(timestamp)) return ''
  const lines = [`<b>${escapeTooltip(fmtDayClock(timestamp))}</b>`]
  for (const item of rows) {
    if (!Array.isArray(item?.value)) continue
    const unit = unitMap.value[item.seriesName] || props.unit
    lines.push(`${item.marker}${escapeTooltip(item.seriesName)}：${numberText(item.value[1])}${unit ? ` ${escapeTooltip(unit)}` : ''}`)
  }
  if (eventWindow.value && timestamp >= eventWindow.value.start && timestamp <= eventWindow.value.end) {
    lines.push(`事件窗口：${escapeTooltip(fmtClock(props.window.start))}~${escapeTooltip(fmtClock(props.window.end))}`)
  }
  for (const area of props.intervals) {
    if (area.tone !== 'exclude' && area.tone !== 'uncertain') continue
    if (timestamp >= area.start && timestamp <= (area.end ?? area.start)) lines.push(`处置区间：${escapeTooltip(area.title)}`)
  }
  for (const node of atTime(timestamp)) lines.push(`时间线：${escapeTooltip(fmtNodeWhen(node, props.range))} ${escapeTooltip(node.title)}`)
  return lines.join('<br/>')
}

// 标题与图例同在一行：图例从标题右侧起排（ECharts 里两者各算各的，居中的图例会压到长标题上），
// 放不下时图例自己滚动。标题是 canvas 画的，量不到宽度，按字宽估一个。
const textWidth = (text, fontSize) => [...String(text)].reduce((sum, character) => sum + (character.charCodeAt(0) > 0x2e7f ? fontSize : fontSize * 0.56), 0)
const titleText = computed(() => [props.title, props.unit ? `（${props.unit}）` : ''].join(''))
const legendLeft = computed(() => (props.inset.left || 0) + (titleText.value ? textWidth(titleText.value, 12) + 28 : 0))

const formatTime = value => {
  if (!Number.isFinite(value)) return '-'
  const date = new Date(value)
  const pad = number => String(number).padStart(2, '0')
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

const chartOption = computed(() => {
  const hasData = normalizedSeries.value.length > 0
  return {
    animationDuration: 260,
    color: normalizedSeries.value.map(item => item.color),
    tooltip: {
      trigger: 'axis',
      confine: true,
      backgroundColor: 'rgba(255, 255, 255, .96)',
      borderColor: 'rgba(17, 24, 39, .24)',
      textStyle: { color: CHART_TEXT_1, fontSize: 11 },
      formatter: tooltipFormatter,
    },
    // 标题、图例、工具区压在同一行，把高度留给曲线；单位写进标题，不再占纵轴一列
    title: {
      text: titleText.value,
      left: props.inset.left,
      top: 4,
      textStyle: { color: CHART_TEXT_1, fontSize: 12, fontWeight: 600 },
    },
    legend: {
      data: normalizedSeries.value.map(item => item.name),
      type: 'scroll',
      top: 4,
      left: legendLeft.value,
      right: props.inset.right + props.toolsWidth,
      itemWidth: 16,
      itemHeight: 3,
      textStyle: { color: CHART_TEXT_1, fontSize: 11 },
    },
    grid: { top: GRID_TOP, left: props.inset.left, right: props.inset.right, bottom: 22 },
    xAxis: {
      type: 'time',
      min: props.range.start,
      max: props.range.end,
      boundaryGap: false,
      axisLine: { lineStyle: { color: 'rgba(17, 24, 39, .28)' } },
      axisTick: { show: false },
      axisLabel: { color: CHART_TEXT_1, fontSize: 10, hideOverlap: true, formatter: formatTime },
      splitLine: { show: false },
    },
    yAxis: {
      type: 'value',
      scale: true,
      axisLabel: { color: CHART_TEXT_1, fontSize: 10 },
      splitLine: { lineStyle: { color: 'rgba(17, 24, 39, .1)' } },
    },
    series: normalizedSeries.value.map((item, index) => ({
      name: item.name,
      type: 'line',
      smooth: 0.18,
      showSymbol: item.points.length <= 72,
      symbolSize: 4,
      connectNulls: false,
      lineStyle: { width: index === 0 ? 2.4 : 1.6 },
      emphasis: { focus: 'series' },
      data: item.points,
      markArea: index === 0 && areas.value.length
        ? { silent: true, itemStyle: { color: SHADE.exclude }, label: { show: false }, data: areas.value }
        : undefined,
      markLine: index === 0 && lines.value.length
        ? { silent: true, symbol: 'none', animation: false, data: lines.value }
        : undefined,
    })),
  }
})

const renderChart = () => {
  if (!surface.value || !normalizedSeries.value.length) return
  if (!chart) chart = echarts.init(surface.value, null, { renderer: 'canvas' })
  chart.setOption(chartOption.value, true)
}

const resizeChart = () => {
  surfaceWidth.value = surface.value?.clientWidth || 0
  chart?.resize()
}

// 点曲线上的任意位置：换算成时刻交给调用方做时刻切片。
const onSurfaceClick = event => {
  if (!chart) return
  const point = [event.offsetX, event.offsetY]
  if (!chart.containPixel('grid', point)) return
  const [time] = chart.convertFromPixel({ seriesIndex: 0 }, point)
  if (Number.isFinite(time)) emit('pick', time)
}
const onAxisPointer = event => {
  const value = event?.axesInfo?.[0]?.value
  emit('hover', Number.isFinite(value) ? value : null)
}
const onGlobalOut = () => emit('hover', null)

watch(chartOption, () => nextTick(renderChart), { deep: true })

onMounted(() => {
  renderChart()
  resizeChart()
  observer = new ResizeObserver(resizeChart)
  observer.observe(surface.value)
  chart?.getZr().on('click', onSurfaceClick)
  chart?.on('updateAxisPointer', onAxisPointer)
  chart?.getZr().on('globalout', onGlobalOut)
  window.addEventListener('resize', resizeChart)
})

onBeforeUnmount(() => {
  observer?.disconnect()
  window.removeEventListener('resize', resizeChart)
  chart?.dispose()
  chart = null
})
</script>

<style scoped>
/* 时间线带按行数拿走它需要的高度，余下都给曲线。空间不够时带先收缩（收缩系数 10），曲线守到
   160px 的基准高度；带收到最矮（每侧一行加折叠入口）后曲线才跟着压，最矮 136px（约 86px 绘图区）。
   带最矮 144px + 曲线最矮 136px + 一行的时刻切片，正好放得进 1366×768 下的证据区 */
.tlc { position: relative; display: flex; flex: 1 1 160px; flex-direction: column; min-width: 0; min-height: 136px; border-top: 1px solid var(--border-2, #dbe3ec); background: var(--bg-container); }
.tlc-tools { position: absolute; z-index: 2; top: 2px; right: 8px; display: flex; align-items: center; gap: 6px; }
.tlc-surface { flex: 1 1 0%; min-height: 0; min-width: 0; }
.tlc-focus {
  position: absolute;
  z-index: 1;
  height: 16px;
  margin-left: 4px;
  padding: 0 5px;
  border-radius: 8px;
  background: #1677ff;
  color: #fff;
  font-family: var(--font-mono, Consolas, "Courier New", monospace);
  font-size: 10px;
  font-weight: 600;
  line-height: 16px;
  white-space: nowrap;
  pointer-events: none;
}
.tlc-focus.is-left { margin-left: 0; transform: translateX(calc(-100% - 4px)); }
</style>

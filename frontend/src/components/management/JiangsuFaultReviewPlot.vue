<template>
  <div class="fault-plot" :style="{ height: `${height}px` }" role="region" aria-label="本站小时趋势" :data-view-start="viewRange.start" :data-view-end="viewRange.end" :data-plot-left="left" :data-plot-right="right">
    <div ref="canvas" class="fault-canvas" aria-hidden="true"></div>
    <div
      v-for="(track, index) in tracks"
      :key="track.id"
      class="fault-track"
      :style="{ top: `${index * rowHeight}px`, height: `${rowHeight}px` }"
    >
      <header class="fault-track-heading">
        <!-- 组合行（温湿压）的标题不带色块：主曲线也是组里的一员，像伴随曲线一样带线形图例列出名称，
             不用靠标题后的单位去猜哪条是它 -->
        <span v-if="!track.name" class="fault-track-key" :style="{ background: track.color }"></span>
        <strong>{{ track.label }}</strong>
        <small v-if="track.name" class="fault-track-companion">
          <i class="fault-line-key" :style="lineKeyStyle(track)"></i>{{ track.name }}（{{ track.unit }}）
        </small>
        <small v-else>{{ track.unit }}</small>
        <small v-if="track.supporting">同站互证</small>
        <!-- 单指标时并进这一行的互证曲线：细线，图例跟在主指标后面（relation 可换成同区对比等） -->
        <small v-for="peer in track.companions || []" :key="peer.id" class="fault-track-companion" :title="`${peer.label}${peer.weather || peer.family ? '' : ` ${peer.relation || '同站互证'}`}${peer.notesBySource?.length ? `：${peer.notes.map(note => note.text).join('；')}` : ''}`">
          <i class="fault-line-key" :style="lineKeyStyle(peer)"></i>{{ peer.label }}<template v-if="peer.unit !== track.unit">（{{ peer.unit }}）</template><em v-if="!peer.weather && !peer.family">{{ peer.relation || '同站互证' }}</em>
        </small>
        <template v-for="group in track.notesBySource || []" :key="group.source">
          <small class="fault-track-source">{{ group.label }}</small>
          <small v-for="note in group.notes" :key="note.id" class="fault-track-outcome" :class="{ 'is-flagged': note.flagged }" :title="note.title">
            {{ note.text }}
          </small>
        </template>
        <small v-if="track.band" class="fault-band-key">
          <i class="fault-line-key is-dashed" aria-hidden="true"></i>{{ track.band.series.name }}<template v-if="track.band.rangeSegments.length">及范围</template>
        </small>
      </header>
      <p v-if="!track.hasData" class="fault-track-empty">{{ emptyText }}</p>
      <div class="fault-intervals" :style="{ left: `${left}px`, right: `${right}px` }">
        <button
          v-for="interval in track.intervals"
          :key="interval.id"
          type="button"
          class="fault-interval"
          data-evidence-point
          :class="[`is-${interval.source}`, { 'is-uncertain': interval.uncertain, 'is-current': interval.id === currentInterval, 'is-point': interval.start === interval.end }]"
          :style="intervalStyle(track, interval)"
          :aria-label="`${interval.sourceLabel} ${interval.pollutant} ${interval.label} ${interval.timeText}`"
          :aria-describedby="interval.id === currentInterval && tooltipId ? tooltipId : undefined"
          @pointerenter="emit('preview-interval', interval, $event)"
          @pointerleave="emit('leave', $event)"
          @focus="emit('preview-interval', interval, $event)"
          @blur="emit('leave', $event)"
          @click.stop="emit('pin-interval', interval, $event)"
        ></button>
      </div>
    </div>
    <div :style="{ height: `${tracks.length * rowHeight}px` }" aria-hidden="true"></div>
    <div class="fault-shared-axis" aria-hidden="true">
      <div class="fault-axis-ticks" :style="{ left: `${left}px`, right: `${right}px` }">
        <span v-for="tick in ticks" :key="tick.time" :style="tickStyle(tick.time)">{{ tick.day ? fmtDay(tick.time) : fmtClock(tick.time) }}</span>
      </div>
    </div>
    <div v-if="cursorTime != null" class="fault-cursor" :style="{ left: `${timeX(cursorTime)}px` }" aria-hidden="true"></div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts/core'
import { GridComponent, MarkAreaComponent, DataZoomComponent } from 'echarts/components'
import { CustomChart, LineChart, ScatterChart } from 'echarts/charts'
import { CanvasRenderer } from 'echarts/renderers'
import { normalizeReviewPoints } from '../visualization/reviewTimeSeriesData.js'
import { fmtClock, fmtDay, timelineTicks } from './jiangsuWorkOrderTimeline.js'

const HOUR = 3600000
// 底部滑条占位高度：刻度条（28）之下的时间滑条（24px 滑条 + 边距）
const SLIDER_HEIGHT = 30

echarts.use([GridComponent, MarkAreaComponent, DataZoomComponent, CustomChart, LineChart, ScatterChart, CanvasRenderer])

const props = defineProps({
  tracks: { type: Array, required: true },
  range: { type: Object, required: true },
  // 当前可见视野（时间滑条缩放后的窗口，受控）；null 表示全程
  view: { type: Object, default: null },
  // 取证窗口；横轴为盖住建议区间而外延时，窗口外的部分垫灰并注明（caption 文案由 windowLabel 给）
  window: { type: Object, default: null },
  windowLabel: { type: String, default: '取证窗口外' },
  rowHeight: { type: Number, required: true },
  width: { type: Number, required: true },
  left: { type: Number, required: true },
  right: { type: Number, required: true },
  cursorTime: { type: Number, default: null },
  currentInterval: { type: String, default: '' },
  tooltipId: { type: String, default: '' },
  emptyText: { type: String, default: '窗口内无小时观测' },
})
const emit = defineEmits(['preview-interval', 'pin-interval', 'leave', 'view-change'])
const canvas = ref(null)
const height = computed(() => props.tracks.length * props.rowHeight + 28 + SLIDER_HEIGHT)
const innerWidth = computed(() => Math.max(1, props.width - props.left - props.right))
// DOM 覆盖层（刻度、区间标记、光标）与事件带一样按当前视野定位，随滑条缩放
const viewRange = computed(() => props.view || props.range)
const ratioOf = time => Math.min(1, Math.max(0, (time - viewRange.value.start) / (viewRange.value.end - viewRange.value.start)))
const timeX = time => props.left + ratioOf(time) * innerWidth.value
const ticks = computed(() => {
  const { start, end } = viewRange.value
  if (end - start > 24 * HOUR) return timelineTicks(viewRange.value, innerWidth.value)
  const hours = (end - start) / HOUR
  const target = Math.max(2, Math.floor(innerWidth.value / 64))
  const interval = ([1, 2, 3, 4, 6, 12, 24].find(step => hours / step <= target) || 24) * HOUR
  const ticks = []
  for (let time = Math.ceil(start / interval) * interval; time <= end; time += interval) {
    ticks.push({ time, day: new Date(time).getHours() === 0 })
  }
  return ticks
})
const tickStyle = time => {
  const ratio = ratioOf(time)
  return { left: `${ratio * 100}%`, transform: ratio < 0.02 ? 'none' : (ratio > 0.98 ? 'translateX(-100%)' : 'translateX(-50%)') }
}
const intervalSources = track => ['ai', 'human'].filter(source => track.intervals.some(item => item.source === source))
// 图例线段与图上线形一致：虚线序列（温湿压里的大气压）用同色的虚线段
const lineKeyStyle = series => ({ background: series.dashed
  ? `repeating-linear-gradient(90deg, ${series.color} 0 3px, transparent 3px 5px)` : series.color })
// 同侧并排的第二根纵轴向左让出的距离：本行左轴与外侧轴的刻度文字（2~3 位）各占一列
const OWN_AXIS_OFFSET = 28
// 后时标：小时处置区间按平台标签存储，阴影位置用折算后的真实时段（displayStart/displayEnd）
const intervalStyle = (track, interval) => ({
  left: `${ratioOf(interval.displayStart ?? interval.start) * 100}%`,
  width: `${(ratioOf(interval.displayEnd ?? interval.end) - ratioOf(interval.displayStart ?? interval.start)) * 100}%`,
  top: `${intervalSources(track).indexOf(interval.source) * 12}px`,
})

// 纵轴：每行一根左轴给主指标、与它同单位的互证曲线和同域中位；并进来的互证曲线单位不同时
// （如 CO 的 mg/m³ 与 PM2.5 的 μg/m³）另配一根右轴，否则量级小的那条线会被压扁。
// ownAxis 的伴随序列（温湿压里的湿度）不与主指标共轴：单位、量程都不同却挤一根轴时，量程小的
// 那条会被压成贴底的平线——它单独占一根左轴，排在本行左轴外侧。
// 轴的刻度文字默认中性灰；axisColor 标明这根轴专属于哪条曲线时（温湿压）用该曲线的颜色。
// 返回 yAxis 数组和"第几行 · 左/右轴 → 数组下标"的查表。
function valueAxes() {
  const list = []
  const lookup = new Map()
  props.tracks.forEach((track, index) => {
    const axisLabel = color => ({ color: color || '#53677e', fontSize: 10, hideOverlap: true })
    lookup.set(`${index}:left`, list.length)
    list.push({
      type: 'value', gridIndex: index, scale: !track.scatter, splitNumber: 3,
      ...(track.scatter ? { min: 0, max: 360 } : {}),
      axisLabel: { ...axisLabel(track.axisColor), show: track.hasData || Boolean(track.band) },
      splitLine: { lineStyle: { color: '#e9eff5', type: 'dashed' } },
    })
    // 独立成轴的伴随序列按单位各一根（shareAxis 的与主指标共左轴）：ownAxis 排左轴外侧，
    // 其余在右侧；风向箭头用隐藏的 0-1 轴。位置都显式写——ECharts 把同一行里没写位置的
    // 第二根纵轴默认摆到第一根的对侧
    const companions = track.companions || []
    const units = [...new Set(companions
      .filter(peer => !peer.arrow && !peer.shareAxis && peer.unit && peer.unit !== track.unit)
      .map(peer => peer.unit))]
    let offset = 0
    for (const unit of units) {
      const owner = companions.find(peer => peer.unit === unit)
      const own = Boolean(owner.ownAxis)
      if (own) offset += OWN_AXIS_OFFSET
      lookup.set(`${index}:${own ? 'left' : 'right'}:${unit}`, list.length)
      list.push({
        type: 'value', gridIndex: index, position: own ? 'left' : 'right', scale: true, splitNumber: 3,
        axisLabel: axisLabel(owner.axisColor), splitLine: { show: false }, ...(own ? { offset } : {}),
      })
    }
    if (companions.some(peer => peer.arrow)) {
      lookup.set(`${index}:arrow`, list.length)
      list.push({ type: 'value', gridIndex: index, show: false, min: 0, max: 1 })
    }
  })
  return { list, lookup }
}

// axisOf：某一行左轴/右轴/箭头轴上的系列该挂在哪个纵轴下标（查不到回退左轴）
// thin：并进同一行的同站互证曲线，比主指标细一档；dashed：同域中位、温湿压里的大气压
//（大气压不是参照线，线宽与另两条气象曲线相同，只靠线形区分）
function asLine(axisOf, id, track, index, { dashed = false, thin = false, side = 'left' } = {}) {
  const samples = track.samples || normalizeReviewPoints(track.points, 'hour')
  return {
    ...axisOf(index, side), id, type: track.scatter ? 'scatter' : 'line', name: track.name || track.label,
    silent: true, connectNulls: false,
    symbolSize: thin ? 3.5 : 5, showSymbol: samples.filter(([, value]) => value !== null).length <= 48,
    data: samples,
    lineStyle: { color: track.color, width: thin ? (dashed ? 1.25 : 1.5) : 2.15, type: dashed ? 'dashed' : 'solid' },
    itemStyle: { color: track.color },
    z: dashed || thin ? 3 : 4,
  }
}

// 风向箭头：与证据页气象时序图同款——隐藏 0-1 轴上按风向旋转的细长箭头（气象风向为来向）
const WIND_ARROW_SYMBOL = 'path://M-1,12 L-1,-5 L-4,-5 L0,-12 L4,-5 L1,-5 L1,12 Z'
function arrowSeries(axisOf, peer, index) {
  const samples = peer.samples || normalizeReviewPoints(peer.points, 'hour')
  return {
    ...axisOf(index, 'arrow'), id: peer.id, type: 'scatter', name: peer.label,
    silent: true, symbol: WIND_ARROW_SYMBOL, symbolSize: [8, 26],
    data: samples.flatMap(([time, value]) =>
      (value == null || value < 0 || value > 360) ? [] : [{ value: [time, 0.5, value], symbolRotate: 180 - value }]),
    encode: { x: 0, y: 1, tooltip: [2] },
    itemStyle: { color: peer.color },
    z: 3,
  }
}

function renderBand(params, api) {
  const coordinates = [api.coord([api.value(0), api.value(1)]), api.coord([api.value(3), api.value(4)]),
    api.coord([api.value(3), api.value(5)]), api.coord([api.value(0), api.value(2)])]
  const clipped = echarts.graphic.clipPointsByRect(coordinates, params.coordSys)
  return clipped.length ? { type: 'polygon', shape: { points: clipped }, style: { fill: 'rgba(100, 116, 139, .16)' } } : null
}

// 横轴比取证窗口宽出来的部分：左右各一块浅灰，够宽时写上"取证窗口外"
function outsideWindowAreas() {
  if (!props.window) return []
  const { start, end } = props.range
  const itemStyle = { color: 'rgba(100, 116, 139, .1)' }
  const caption = span => (span / (end - start)) * innerWidth.value >= 76
    && { show: true, position: 'insideTop', fontSize: 10, color: '#64748b', formatter: props.windowLabel }
  const areas = []
  if (props.window.start > start) areas.push([{ xAxis: start, itemStyle, label: caption(props.window.start - start) }, { xAxis: props.window.start }])
  if (props.window.end < end) areas.push([{ xAxis: props.window.end, itemStyle, label: caption(end - props.window.end) }, { xAxis: end }])
  return areas
}

function option() {
  const grids = props.tracks.map((track, index) => {
    const header = 30 + intervalSources(track).length * 12
    return {
      top: index * props.rowHeight + header,
      height: props.rowHeight - header - 9,
      left: props.left, right: props.right,
    }
  })
  // 每行一张图：主指标的曲线、待核区间标记，以及并进这一行的互证曲线与同域中位（共用横轴）
  const { list: yAxis, lookup } = valueAxes()
  const axisOf = (index, side = 'left') => ({ xAxisIndex: index, yAxisIndex: lookup.get(`${index}:${side}`) ?? lookup.get(`${index}:left`) })
  const series = props.tracks.flatMap((track, index) => {
    const config = asLine(axisOf, track.id, track, index)
    const data = track.intervals.map(item => [
      { xAxis: Math.max(item.displayStart ?? item.start, props.range.start), itemStyle: { color: item.source === 'human' ? 'rgba(8, 123, 107, .09)' : 'rgba(180, 108, 20, .08)' } },
      { xAxis: Math.min(item.displayEnd ?? item.end, props.range.end) },
    ])
    if (index === 0) data.push(...outsideWindowAreas())
    if (data.length) config.markArea = { silent: true, label: { show: false }, data }
    // 伴随曲线挂哪根纵轴：ownAxis 的占本行外侧的左轴，其余单位不同时按单位占右轴
    const sideOf = peer => peer.shareAxis || peer.unit === track.unit ? 'left'
      : `${peer.ownAxis ? 'left' : 'right'}:${peer.unit}`
    const lines = (track.companions || []).flatMap(peer => {
      if (peer.arrow) return [arrowSeries(axisOf, peer, index)]
      // 气象曲线之间没有主次，线宽与主曲线一致；互证曲线细一档
      return [asLine(axisOf, peer.id, peer, index, { side: sideOf(peer), dashed: peer.dashed, thin: !peer.weather })]
    })
    if (track.band) {
      lines.push(asLine(axisOf, 'peer-median', track.band.series, index, { dashed: true, thin: true }))
      if (track.band.rangeSegments.length) lines.push({
        ...axisOf(index), id: 'peer-band', type: 'custom', silent: true, z: 1, clip: true,
        encode: { x: [0, 3], y: [1, 2, 4, 5] }, data: track.band.rangeSegments, renderItem: renderBand,
      })
    }
    return [config, ...lines]
  })
  return {
    animation: false, grid: grids,
    xAxis: grids.map((_, index) => ({
      type: 'time', gridIndex: index, min: props.range.start, max: props.range.end,
      boundaryGap: false, axisLabel: { show: false }, axisTick: { show: false },
      axisLine: { show: true, onZero: false, lineStyle: { color: '#d5e0eb' } },
    })),
    yAxis,
    // 时间滑条：底部滑条 + 图上滚轮缩放。只改轴范围（filterMode none），不过滤数据，
    // markArea 区间与曲线连接性不受缩放影响。拖动平移交给滑条，图上按下拖动不触发平移，
    // 避免与"点击固定证据"的交互打架
    dataZoom: [
      {
        type: 'inside', xAxisIndex: grids.map((_, index) => index), filterMode: 'none',
        zoomOnMouseWheel: true, moveOnMouseWheel: false, moveOnMouseMove: false,
        startValue: viewRange.value.start, endValue: viewRange.value.end,
      },
      {
        type: 'slider', xAxisIndex: grids.map((_, index) => index), filterMode: 'none',
        // 两端手柄要大、好抓：滑条 24px 高、手柄热区加宽；窗口顶部不再放平移条
        //（moveHandleSize 0），拖边界时不会误触成窗口平移。窗口主体仍可拖动平移
        height: 24, bottom: 2, left: props.left, right: props.right,
        borderColor: '#d5e0eb', backgroundColor: '#f7fafd', fillerColor: 'rgba(37, 109, 169, .10)',
        handleSize: 26, handleStyle: { color: '#6d93b8', borderColor: '#5278a0' },
        moveHandleSize: 0, brushSelect: false,
        dataBackground: { lineStyle: { color: '#c8d6e5' }, areaStyle: { color: '#eef3f9' } },
        selectedDataBackground: { lineStyle: { color: '#7ea4c9' }, areaStyle: { color: '#e3edf7' } },
        textStyle: { color: '#64748b', fontSize: 10 },
        startValue: viewRange.value.start, endValue: viewRange.value.end,
      },
    ],
    series,
  }
}
let chart = null
let lastZoom = null
function draw() {
  if (!chart || !props.width) return
  chart.resize({ width: props.width, height: height.value })
  chart.setOption(option(), { notMerge: true })
  lastZoom = { start: viewRange.value.start, end: viewRange.value.end }
}
onMounted(() => {
  chart = echarts.init(canvas.value)
  chart.on('dataZoom', () => {
    const zoom = chart.getOption()?.dataZoom?.[0]
    if (!zoom) return
    const start = Number(zoom.startValue)
    const end = Number(zoom.endValue)
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return
    lastZoom = { start, end }
    emit('view-change', { start, end })
  })
  draw()
})
watch(() => [props.tracks, props.range, props.window, props.width, props.right, props.rowHeight], draw, { flush: 'post' })
// 视野是受控状态：外部重置（切工单、聚焦默认窗口）时同步给图表；滑条拖出来的视野与
// lastZoom 相同则不再回写，避免缩放过程中整图重绘
watch(() => props.view, view => {
  if (!chart || !view) return
  if (lastZoom && Math.abs(lastZoom.start - view.start) < 1000 && Math.abs(lastZoom.end - view.end) < 1000) return
  chart.dispatchAction({ type: 'dataZoom', startValue: view.start, endValue: view.end })
})
onBeforeUnmount(() => chart?.dispose())
</script>

<style scoped>
.fault-plot { position: relative; width: 100%; }
.fault-canvas, .fault-track { position: absolute; inset: 0; }
.fault-track { bottom: auto; pointer-events: none; border-top: 1px solid var(--border-2, #e8edf4); }
.fault-track-heading { display: flex; align-items: center; gap: 7px; padding: 5px 12px 0; color: var(--text-1); white-space: nowrap; overflow: hidden; }
/* 每条处置完整显示，放不下的整条让位（悬停可看全文），不在条目中间截断成"10-17 17:…" */
.fault-track-outcome { flex: none; }
/* 待核的处置（剔除、补证）在行首用与区间标记同色的色条点出 */
.fault-track-outcome.is-flagged { color: #8a5410; }
.fault-track-outcome.is-flagged::before {
  content: '';
  display: inline-block;
  width: 10px;
  height: 5px;
  margin-right: 5px;
  border: 1px solid #a96015;
  border-radius: 2px;
  background: #eeb66b;
  vertical-align: 1px;
}
.fault-track-heading strong { font-size: 14px; }
.fault-track-heading small { color: var(--text-3); font-size: 12px; }
.fault-track-key { width: 13px; height: 3px; border-radius: 2px; }
/* 并入这一行的曲线图例：互证细实线、同域中位虚线，线形与图上一致 */
.fault-line-key { display: inline-block; width: 13px; height: 2px; margin-right: 5px; border-radius: 1px; vertical-align: 3px; }
.fault-line-key.is-dashed { background: repeating-linear-gradient(90deg, #64748b 0 3px, transparent 3px 5px); }
.fault-track-companion em { margin-left: 4px; font-style: normal; }
.fault-track-heading .fault-band-key { margin-left: auto; }
.fault-track-empty { position: absolute; inset: 45% 12px auto; margin: 0; color: var(--text-3); text-align: center; font-size: 12px; }
.fault-intervals { position: absolute; top: 35px; }
.fault-interval {
  position: absolute;
  min-width: 5px;
  height: 9px;
  border: 1px solid transparent;
  border-radius: 3px;
  padding: 0;
  pointer-events: auto;
  cursor: pointer;
}
.fault-interval.is-point { transform: translateX(-50%); }
.fault-interval.is-ai { border-color: #a96015; background: #eeb66b; }
.fault-interval.is-human { border-color: #0c7668; background: #73c5b6; }
.fault-interval.is-uncertain { border-style: dashed; background: #fff0cb; }
.fault-interval:hover, .fault-interval:focus-visible, .fault-interval.is-current { outline: 2px solid #1b4e80; outline-offset: 1px; z-index: 2; }
.fault-shared-axis {
  position: sticky;
  z-index: 4;
  bottom: 30px;
  height: 28px;
  background: var(--bg-container, #fff);
  pointer-events: none;
  color: var(--text-3);
}
.fault-axis-ticks { position: absolute; top: 4px; }
.fault-axis-ticks span { position: absolute; font: 11px var(--font-mono, monospace); white-space: nowrap; }
.fault-cursor { position: absolute; z-index: 3; top: 0; bottom: 57px; border-left: 1px dashed #5278a0; pointer-events: none; }
</style>

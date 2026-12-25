<template>
  <section class="push-timeline">
    <header class="push-head">
      <p class="push-kicker">智能事件 · 事件脉络</p>
      <h1>{{ site }}</h1>
      <dl class="push-meta">
        <div class="is-wide"><dt>事件类型</dt><dd>{{ view.meta.type }}</dd></div>
        <div class="is-wide"><dt>事件时段</dt><dd>{{ view.meta.period || '—' }}</dd></div>
        <div><dt>研判等级</dt><dd>{{ view.meta.level || '—' }}</dd></div>
        <div><dt>数据影响</dt><dd>{{ view.meta.impact || '—' }}</dd></div>
      </dl>
    </header>

    <section v-if="view.conclusion.length" class="push-conclusion">
      <h2>AI 研判</h2>
      <dl>
        <div v-for="item in view.conclusion" :key="item.label" class="push-conclusion-row">
          <dt>{{ item.label }}</dt>
          <dd>{{ item.text }}</dd>
        </div>
      </dl>
    </section>

    <section class="push-timeline-block">
      <h2>关键进展</h2>
      <ol v-if="view.rows.length" class="push-rows">
        <li v-for="(row, index) in view.rows" :key="`${row.at}-${index}`" class="push-row" :data-kind="row.iconKind">
          <time class="push-time">
            <span>{{ stamp(row.at) }}</span>
            <span v-if="row.end && row.end > row.at" class="push-time-end">{{ timeEnd(row) }}</span>
          </time>
          <span class="push-rail">
            <span class="push-icon">
              <NodeIcon :icon="row.icon" :kind="row.iconKind" icon-class="push-node-icon"/>
            </span>
          </span>
          <div class="push-body">
            <div class="push-title-line">
              <strong>{{ row.label }}</strong>
              <span v-if="row.count > 1" class="push-count">× {{ row.count }}</span>
              <span v-if="row.trigger" class="push-trigger">触发</span>
            </div>
            <p v-if="row.detail" class="push-detail">{{ row.detail }}</p>
          </div>
        </li>
      </ol>
      <p v-else class="push-empty">暂无带时间的关键节点</p>
      <p v-if="view.omitted" class="push-omitted">另有 {{ view.omitted }} 组进展未展示，完整记录见工作台。</p>
    </section>
  </section>

  <section v-if="charts.length" class="push-series">
    <header class="push-series-head">
      <p class="push-kicker">智能事件 · 小时监测趋势</p>
      <h1>{{ site }}</h1>
      <p class="push-series-period">{{ view.meta.period }}</p>
    </header>
    <article v-for="chart in charts" :key="chart.track.code" class="push-chart">
      <header class="push-chart-head">
        <div class="push-chart-name">
          <strong>{{ chart.track.label }}</strong>
          <span>{{ chart.track.unit }}</span>
        </div>
        <div class="push-chart-legend">
          <span>
            <i class="push-line-key" :style="{ background: chart.track.color }"></i>本站<template v-if="!chart.track.hasData">（缺测）</template>
          </span>
          <span v-if="chart.peers.length"><i class="push-line-key is-peer"></i>同区对比 · {{ chart.peers.length }} 站</span>
        </div>
      </header>
      <p v-if="chart.subline" class="push-chart-subline">{{ chart.subline }}</p>
      <svg class="push-chart-svg" viewBox="0 0 378 180" role="img" :aria-label="`${chart.track.label} 小时趋势`">
        <rect v-if="chart.band" :x="chart.band.x" y="16" :width="chart.band.width" height="126" fill="#f3f8fd"/>
        <g v-for="tick in chart.grid" :key="`grid-${tick.value}`">
          <line :x1="chart.plot.left" :x2="chart.plot.right" :y1="tick.y" :y2="tick.y"
            stroke="#e9eff5" stroke-width="1" stroke-dasharray="3 3"/>
          <text :x="chart.plot.left - 8" :y="tick.y + 3.5" text-anchor="end" class="push-axis-text">{{ tick.text }}</text>
        </g>
        <line :x1="chart.plot.left" :x2="chart.plot.right" :y1="chart.plot.bottom" :y2="chart.plot.bottom"
          stroke="#d5e0eb" stroke-width="1"/>
        <path v-for="line in chart.lines" :key="line.id" :d="line.path" fill="none" :stroke="line.color"
          :stroke-width="line.local ? 2.2 : 1.2" stroke-linecap="round" stroke-linejoin="round"/>
        <template v-for="line in chart.lines" :key="`dots-${line.id}`">
          <template v-if="line.showDots">
            <circle v-for="(point, i) in line.points" :key="i" :cx="point.x" :cy="point.y"
              :r="line.local ? 2.1 : 1.4" :fill="line.color"/>
          </template>
        </template>
        <text v-for="(tick, index) in chart.times" :key="`time-${index}`" :x="tick.x" y="162"
          :text-anchor="tick.anchor" class="push-axis-text">{{ tick.text }}</text>
        <text v-if="chart.empty" x="210" y="84" text-anchor="middle" class="push-empty-chart">暂无小时监测数据</text>
      </svg>
    </article>
    <footer class="push-series-foot">
      北京时间 · 缺测时段断线<template v-if="view.window"> · 浅色区间为事件时段</template>
    </footer>
  </section>
</template>

<script setup>
import { computed } from 'vue'
import { TimelineNodeIcon as NodeIcon } from './jiangsuTimelineNodeIcon.js'
import { pushView, stamp } from './jiangsuSmartEventPush.js'

const props = defineProps({ event: Object, review: Object, evidencePackage: Object })
const view = computed(() => pushView(props))
const site = computed(() => props.event?.site_name || props.event?.site_id || '站点未知')

const timeEnd = row => {
  if (!row.end || row.end <= row.at) return ''
  const start = stamp(row.at)
  const end = stamp(row.end)
  return start.slice(0, 5) === end.slice(0, 5) ? `– ${end.slice(6)}` : `– ${end}`
}

const formatValue = value => {
  if (!Number.isFinite(value)) return '—'
  const rounded = Math.abs(value) >= 100 ? Math.round(value) : Math.round(value * 100) / 100
  return String(rounded)
}

const axisTick = (time, end) => {
  const hour = 3600000
  if (end) {
    const nextHour = Math.ceil(time / hour) * hour
    if (nextHour - time > 0 && nextHour - time <= 60000) return stamp(nextHour)
  }
  return stamp(Math.round(time / 60000) * 60000)
}

const charts = computed(() => {
  const { range, window } = view.value
  if (!range || !(range.end > range.start)) return []
  const left = 44
  const right = 372
  const top = 16
  const bottom = 142
  const xOf = time => left + (right - left) * Math.max(0, Math.min(1, (time - range.start) / (range.end - range.start)))
  return view.value.tracks.map(track => {
    const series = [
      ...(track.peers || []).map(peer => ({ ...peer, local: false })),
      { ...track, local: true },
    ]
    const samples = series.map(item => (Array.isArray(item.samples) ? item.samples : []))
    const values = samples.flat().map(point => point[1]).filter(Number.isFinite)
    const max = Math.max(1, ...values)
    const yOf = value => bottom - (bottom - top) * (value / max)
    const lines = series.map((item, index) => {
      const valid = samples[index].filter(point => Number.isFinite(point[1]))
      let path = ''
      const points = []
      let previous = null
      for (const [time, value] of samples[index]) {
        if (!Number.isFinite(value)) { previous = null; continue }
        const x = xOf(time)
        const y = yOf(value)
        path += `${previous !== null && time - previous <= 3600000 ? 'L' : 'M'}${x.toFixed(2)} ${y.toFixed(2)}`
        previous = time
        points.push({ x, y })
      }
      return {
        id: item.id, local: item.local,
        color: item.local ? (item.color || '#1890ff') : (item.color || '#8a9bb0'),
        path, points, showDots: valid.length > 0 && valid.length <= 32,
      }
    })
    const start = window && window.end > window.start ? Math.max(window.start, range.start) : null
    const end = start !== null ? Math.min(window.end, range.end) : null
    const band = start !== null && end > start ? { x: xOf(start), width: xOf(end) - xOf(start) } : null
    const notes = (track.notesBySource || []).flatMap(group => (group.notes || []).map(note => note.text)).filter(Boolean)
    const peers = track.peers || []
    const peerNames = peers.map(peer => peer.label).filter(Boolean)
    const peerLine = peerNames.length
      ? `同区对比：${peerNames.length <= 3 ? peerNames.join('、') : `${peerNames.length} 站`}`
      : ''
    const subline = [notes.join(' · '), peerLine].filter(Boolean).join('　')
    const span = range.end - range.start
    const midStep = span >= 12 * 3600000 ? 3600000 : span >= 4 * 3600000 ? 1800000 : 900000
    const middleTime = Math.min(range.end - span * 0.15,
      Math.max(range.start + span * 0.15, Math.round(((range.start + range.end) / 2) / midStep) * midStep))
    const timeTicks = [
      { time: range.start, anchor: 'start', end: false },
      { time: middleTime, anchor: 'middle', end: false },
      { time: range.end, anchor: 'end', end: true },
    ].map(tick => ({ x: xOf(tick.time), anchor: tick.anchor, text: axisTick(tick.time, tick.end) }))
    return {
      track, lines, band, peers, subline,
      plot: { left, right, top, bottom },
      grid: [max, max / 2, 0].map(value => ({ value, y: yOf(value), text: formatValue(value) })),
      times: timeTicks,
      empty: lines.every(line => !line.points.length),
    }
  })
})
</script>

<style scoped>
.push-timeline,
.push-series {
  width: 410px;
  box-sizing: border-box;
  padding: 16px 16px 14px;
  background: #fff;
  color: #333;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 13px;
  line-height: 1.55;
  -webkit-font-smoothing: antialiased;
}
.push-kicker { margin: 0 0 2px; color: #8c98a6; font-size: 11px; letter-spacing: .3px; }
.push-head h1,
.push-series-head h1 { margin: 0; color: #1f2d3d; font-size: 20px; font-weight: 600; line-height: 1.35; letter-spacing: .1px; }
.push-meta {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 2px 14px;
  margin: 9px 0 0;
  padding-top: 9px;
  border-top: 1px solid #edf1f5;
}
.push-meta > div { display: grid; grid-template-columns: 52px minmax(0, 1fr); gap: 4px; align-items: baseline; min-width: 0; }
.push-meta .is-wide { grid-column: 1 / -1; }
.push-meta dt { color: #8c98a6; font-size: 11px; }
.push-meta dd { margin: 0; color: #3c4b5c; font-size: 12.5px; overflow-wrap: anywhere; }
.push-conclusion { padding: 10px 0 11px; border-bottom: 1px solid #edf1f5; }
.push-conclusion h2,
.push-timeline-block > h2 { margin: 0 0 6px; color: #2c3e50; font-size: 12px; font-weight: 600; letter-spacing: .2px; }
.push-conclusion dl { display: grid; gap: 4px; margin: 0; }
.push-conclusion-row { display: grid; grid-template-columns: 54px minmax(0, 1fr); gap: 6px; align-items: baseline; }
.push-conclusion dt { color: #8c98a6; font-size: 11.5px; }
.push-conclusion dd { margin: 0; color: #3c4b5c; font-size: 12.5px; line-height: 1.55; overflow-wrap: anywhere; }
.push-timeline-block { padding-top: 10px; }
.push-rows { position: relative; margin: 0; padding: 0; list-style: none; }
.push-row {
  display: grid;
  grid-template-columns: 80px 18px minmax(0, 1fr);
  column-gap: 4px;
  align-items: stretch;
  padding: 10px 0;
}
.push-time {
  padding-top: 2px;
  color: #7c8a99;
  font-family: "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace;
  font-size: 10.5px;
  line-height: 1.45;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.push-time span { display: block; }
.push-time-end { color: #a0aab6; font-size: 10px; }
.push-rail { position: relative; display: flex; justify-content: center; }
.push-rail::before {
  content: "";
  position: absolute;
  left: 50%;
  top: -10px;
  bottom: -10px;
  width: 1px;
  background: #e7edf3;
  transform: translateX(-50%);
}
.push-row:first-child .push-rail::before { top: 11px; }
.push-row:last-child .push-rail::before { bottom: calc(100% - 11px); }
.push-icon {
  position: relative;
  z-index: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  margin-top: 2px;
  background: #fff;
  color: var(--push-tone, #64748b);
}
.push-node-icon { width: 15px; height: 15px; }
.push-body { min-width: 0; }
.push-title-line { display: flex; align-items: baseline; flex-wrap: wrap; gap: 5px; }
.push-title-line strong { color: #2c3e50; font-size: 13.5px; font-weight: 600; line-height: 1.5; }
.push-count { color: #7c8a99; font-size: 11px; font-weight: 500; }
.push-trigger {
  padding: 0 3px;
  border: 1px solid #ead9bf;
  border-radius: 3px;
  color: #8a5a16;
  font-size: 10px;
  line-height: 1.4;
}
.push-detail { margin: 1px 0 0; color: #56677a; font-size: 12.5px; line-height: 1.55; overflow-wrap: anywhere; }
.push-empty,
.push-omitted { margin: 6px 0 0; color: #8c98a6; font-size: 11.5px; }
.push-omitted { padding-top: 8px; border-top: 1px solid #edf1f5; }
.push-row[data-kind="onset"] { --push-tone: #b03a2e; }
.push-row[data-kind="recovered"] { --push-tone: #0c7668; }
.push-row[data-kind="judgment"] { --push-tone: #2c649c; }
.push-row[data-kind="clue"] { --push-tone: #ad6800; }
.push-row[data-kind="door"] { --push-tone: #4b6478; }
.push-row[data-kind="video"] { --push-tone: #6b3fa0; }
.push-row[data-kind="qc-fail"] { --push-tone: #aa3730; }
.push-row[data-kind="qc"] { --push-tone: #0c7668; }
.push-row[data-kind="acquisition"] { --push-tone: #875509; }
.push-row[data-kind="instrument"] { --push-tone: #aa6a1e; }
.push-row[data-kind="disposition"] { --push-tone: #4a6f9c; }
.push-row[data-kind="push"],
.push-row[data-kind="order"],
.push-row[data-kind="submit"],
.push-row[data-kind="dispatch"],
.push-row[data-kind="platform"],
.push-row[data-kind="feedback"],
.push-row[data-kind="closed"],
.push-row[data-kind="operation"] { --push-tone: #2c649c; }

.push-series-head { padding-bottom: 10px; border-bottom: 1px solid #edf1f5; }
.push-series-period { margin: 4px 0 0; color: #7c8a99; font-size: 11.5px; }
.push-chart { padding-top: 11px; }
.push-chart + .push-chart { margin-top: 10px; padding-top: 11px; border-top: 1px solid #f0f3f6; }
.push-chart-head { display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 4px 8px; }
.push-chart-name { display: inline-flex; align-items: baseline; gap: 5px; }
.push-chart-name strong { color: #2c3e50; font-size: 14px; font-weight: 600; }
.push-chart-name span { color: #8c98a6; font-size: 11px; }
.push-chart-legend { display: inline-flex; align-items: center; flex-wrap: wrap; gap: 4px 9px; color: #7c8a99; font-size: 10.5px; }
.push-chart-legend > span { display: inline-flex; align-items: center; gap: 4px; white-space: nowrap; }
.push-line-key { display: inline-block; width: 12px; height: 2px; border-radius: 1px; background: #1890ff; }
.push-line-key.is-peer { background: #8a9bb0; }
.push-chart-subline { margin: 3px 0 0; color: #8c98a6; font-size: 10.5px; line-height: 1.45; overflow-wrap: anywhere; }
.push-chart-svg { display: block; width: 100%; height: auto; margin-top: 3px; overflow: visible; }
.push-axis-text { fill: #8c98a6; font-family: "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace; font-size: 10px; }
.push-empty-chart { fill: #a0aab6; font-size: 11px; }
.push-series-foot { margin: 10px 0 0; padding-top: 8px; border-top: 1px solid #edf1f5; color: #8c98a6; font-size: 10.5px; }
</style>

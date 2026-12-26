<template>
  <section class="push-timeline">
    <header class="push-head">
      <p class="push-kicker">智能事件 · 事件脉络</p>
      <h1>{{ site }}</h1>
      <p class="push-type">{{ view.meta.type }}</p>
      <div class="push-facts">
        <div class="push-fact">
          <span class="push-fact-label">研判等级</span>
          <span class="push-level" :data-tone="view.meta.levelTone">{{ view.meta.level || '—' }}</span>
        </div>
        <div class="push-fact">
          <span class="push-fact-label">数据影响</span>
          <span class="push-impact" :data-tone="view.meta.impactTone">{{ view.meta.impact || '—' }}</span>
        </div>
      </div>
      <p class="push-period"><span>事件时段</span>{{ view.meta.period || '—' }}</p>
      <p v-if="view.asOf" class="push-asof">截至 {{ view.asOf.time }}<template v-if="view.asOf.rounds"> · 第 {{ view.asOf.rounds }} 轮研判</template></p>
    </header>

    <section v-if="view.conclusion.length" class="push-conclusion">
      <h2>AI 研判</h2>
      <dl>
        <div v-for="item in view.conclusion" :key="item.label" class="push-conclusion-row">
          <dt>{{ item.label }}</dt>
          <dd>
            <span v-if="item.lines" class="push-action-lines"><span v-for="line in item.lines" :key="line" class="push-action-line">{{ line }}</span></span>
            <template v-else>{{ item.text }}</template>
          </dd>
        </div>
      </dl>
    </section>

    <section class="push-timeline-block">
      <h2>关键进展</h2>
      <ol v-if="view.entries.length" class="push-rows">
        <li v-for="(row, index) in view.entries" :key="`${row.at}-${index}`" class="push-row"
          :class="{ 'is-cont': !row.groupStart, 'is-gap': row.gap }" :data-kind="row.iconKind">
          <time class="push-time">
            <template v-if="row.groupStart">
              <span class="push-time-date">{{ stamp(row.at).slice(0, 5) }}</span>
              <span class="push-time-clock">{{ stamp(row.at).slice(6) }}</span>
            </template>
            <span v-else-if="row.clock" class="push-time-clock is-minor">{{ row.clock }}</span>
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
              <span v-if="row.until" class="push-until">{{ row.until }}</span>
            </div>
            <div v-if="row.lines.length" class="push-lines">
              <template v-for="(line, i) in row.lines" :key="i">
                <p v-if="line.reading" class="push-detail push-reading">
                  <span class="push-subject">{{ line.reading.name }}<i v-if="line.reading.device" class="push-device">{{ line.reading.device }}</i></span>
                  <span class="push-result">
                    <b class="push-value">{{ line.reading.value }}</b>
                    <span class="push-limit">{{ line.reading.limit }}</span>
                    <span v-if="line.until" class="push-until">{{ line.until }}</span>
                  </span>
                </p>
                <p v-else class="push-detail push-text">
                  <span class="push-text-body">{{ line.text }}</span>
                  <span v-if="row.lines.length > 1 && line.count > 1" class="push-count">× {{ line.count }}</span>
                  <span v-if="line.until" class="push-until">{{ line.until }}</span>
                </p>
              </template>
            </div>
          </div>
        </li>
      </ol>
      <p v-else class="push-empty">暂无带时间的关键节点</p>
      <p v-if="view.omitted" class="push-omitted">
        另有 {{ view.omitted }} 组进展未展示<template v-if="view.omittedBy?.length">（{{ view.omittedBy.map(item => `${item.label} ${item.count}`).join(' · ') }}）</template>，完整记录见工作台。
      </p>
    </section>
  </section>

  <section v-if="charts.length" class="push-series">
    <header class="push-series-head">
      <p class="push-kicker">智能事件 · 小时监测趋势</p>
      <div class="push-series-title">
        <h1>{{ site }}</h1>
        <span class="push-level" :data-tone="view.meta.levelTone">{{ view.meta.level || '—' }}</span>
      </div>
      <p class="push-series-meta">
        <span class="push-impact" :data-tone="view.meta.impactTone">{{ view.meta.impact || '—' }}</span>
        <span>{{ view.meta.period }}</span>
      </p>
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
          <span v-if="chart.peers.length"><i class="push-line-key is-peer"></i>{{ view.peerRelation }} · {{ chart.peers.length }} 站</span>
        </div>
      </header>
      <p v-if="chart.subline" class="push-chart-subline">{{ chart.subline }}</p>
      <svg class="push-chart-svg" :viewBox="`0 0 378 ${chart.svgH}`" role="img" :aria-label="`${chart.track.label} 小时趋势`">
        <rect v-if="chart.band" :x="chart.band.x" :y="chart.plot.top" :width="chart.band.width" :height="chart.plot.bottom - chart.plot.top" fill="#d8e9fb"/>
        <g v-for="tick in chart.grid" :key="`grid-${tick.value}`">
          <line :x1="chart.plot.left" :x2="chart.plot.right" :y1="tick.y" :y2="tick.y"
            stroke="#e9eff5" stroke-width="1" stroke-dasharray="3 3"/>
          <text :x="chart.plot.left - 8" :y="tick.y + 3.5" text-anchor="end" class="push-axis-text">{{ tick.text }}</text>
        </g>
        <line :x1="chart.plot.left" :x2="chart.plot.right" :y1="chart.plot.bottom" :y2="chart.plot.bottom"
          stroke="#d5e0eb" stroke-width="1"/>
        <path v-for="line in chart.lines" :key="line.id" :d="line.path" fill="none" :stroke="line.color"
          :stroke-width="line.local ? (chart.compact ? 1.8 : 2.2) : 1.2" stroke-linecap="round" stroke-linejoin="round"/>
        <template v-for="line in chart.lines" :key="`dots-${line.id}`">
          <template v-if="line.showDots">
            <circle v-for="(point, i) in line.points" :key="i" :cx="point.x" :cy="point.y"
              :r="line.local ? 2.1 : 1.4" :fill="line.color"/>
          </template>
        </template>
        <text v-for="(tick, index) in chart.times" :key="`time-${index}`" :x="tick.x" :y="tick.y"
          :text-anchor="tick.anchor" class="push-axis-text">{{ tick.text }}</text>
        <text v-if="chart.empty" x="210" :y="(chart.plot.top + chart.plot.bottom) / 2" text-anchor="middle" class="push-empty-chart">暂无小时监测数据</text>
      </svg>
    </article>
    <footer class="push-series-foot">
      北京时间 · 缺测时段断线<template v-if="view.window"> · 蓝色区间为事件时段</template>
    </footer>
  </section>
</template>

<script setup>
import { computed } from 'vue'
import { TimelineNodeIcon as NodeIcon } from './jiangsuTimelineNodeIcon.js'
import { niceTicks, pushView, stamp } from './jiangsuSmartEventPush.js'

const props = defineProps({ event: Object, review: Object, evidencePackage: Object })
const view = computed(() => pushView(props))
const site = computed(() => props.event?.site_name || props.event?.site_id || '站点未知')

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
  // 四项以上污染物用紧凑小图：同屏能看完六项，曲线形状仍可辨
  const compact = view.value.tracks.length > 3
  const svgH = compact ? 108 : 180
  const left = 44
  const right = 372
  const top = compact ? 9 : 16
  const bottom = compact ? svgH - 33 : 142
  const xOf = time => left + (right - left) * Math.max(0, Math.min(1, (time - range.start) / (range.end - range.start)))
  return view.value.tracks.map(track => {
    const series = [
      ...(track.peers || []).map(peer => ({ ...peer, local: false })),
      { ...track, local: true },
    ]
    const samples = series.map(item => (Array.isArray(item.samples) ? item.samples : []))
    const values = samples.flat().map(point => point[1]).filter(Number.isFinite)
    // 曲线与刻度都按顶刻度归一（刻度顶 ≥ 峰值，峰值不到顶、顶刻度不越出绘图区）
    const ticks = niceTicks(Math.max(1, ...values))
    const scaleTop = ticks[0]
    const yOf = value => bottom - (bottom - top) * (value / scaleTop)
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
        path, points, showDots: valid.length > 0 && valid.length <= 32 && !compact,
      }
    })
    const start = window && window.end > window.start ? Math.max(window.start, range.start) : null
    const end = start !== null ? Math.min(window.end, range.end) : null
    const band = start !== null && end > start ? { x: xOf(start), width: xOf(end) - xOf(start) } : null
    const notes = (track.notesBySource || []).flatMap(group => (group.notes || []).map(note => note.text)).filter(Boolean)
    const peers = track.peers || []
    const peerNames = peers.map(peer => peer.label).filter(Boolean)
    const peerLine = peerNames.length
      ? `${view.value.peerRelation}：${peerNames.length <= 3 ? peerNames.join('、') : `${peerNames.length} 站`}`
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
      track, lines, band, peers, subline, compact, svgH,
      plot: { left, right, top, bottom },
      grid: ticks.map(value => ({ value, y: yOf(value), text: formatValue(value) })),
      times: timeTicks.map(tick => ({ ...tick, y: svgH - 16 })),
      empty: lines.every(line => !line.points.length),
    }
  })
})
</script>

<style scoped>
.push-timeline,
.push-series {
  /* 标题、数字用黑体；叙述性正文用正文宋（--push-prose），拉丁字母与数字取前面的无衬线字体 */
  --push-hei: "Microsoft YaHei", "PingFang SC", "Hiragino Sans GB", -apple-system, BlinkMacSystemFont, "Segoe UI", "Helvetica Neue", Arial, sans-serif;
  --push-prose: "Segoe UI", "FangSong", "仿宋", "STFangsong", var(--push-hei);
  --push-ink: #1f2d3d;
  --push-text: #34455b;
  --push-mute: #6b7a8c;
  --push-faint: #9aa7b5;
  --push-line: #e4eaf0;
  --push-band: #f5f7f9;
  --push-p1: #b03a2e;
  --push-p2: #ad6800;
  --push-p3: #2c649c;
  --push-ok: #0c7668;
  width: 410px;
  box-sizing: border-box;
  padding: 18px 16px 16px;
  background: #fff;
  color: var(--push-text);
  font-family: var(--push-hei);
  font-size: 13px;
  line-height: 1.55;
  -webkit-font-smoothing: antialiased;
}

/* ---- 头部：站点 → 类型 → 等级与数据影响 → 时段 ---- */
.push-kicker { margin: 0 0 4px; color: var(--push-faint); font-size: 11px; letter-spacing: 1px; }
.push-head h1,
.push-series-title h1 { margin: 0; color: var(--push-ink); font-size: 23px; font-weight: 700; line-height: 1.3; letter-spacing: .5px; }
.push-type { margin: 3px 0 0; color: #3c4b5c; font-size: 15px; font-weight: 600; line-height: 1.45; }
.push-facts { display: grid; grid-template-columns: 1fr 1fr; margin: 12px 0 0; background: var(--push-band); }
.push-fact { display: grid; gap: 3px; padding: 9px 12px 10px; min-width: 0; }
.push-fact + .push-fact { border-left: 1px solid #fff; }
.push-fact-label { color: var(--push-mute); font-size: 11.5px; letter-spacing: .5px; }
.push-level {
  justify-self: start;
  min-width: 42px;
  padding: 0 8px;
  border-radius: 4px;
  background: #b8c2cd;
  color: #fff;
  font-size: 19px;
  font-weight: 700;
  line-height: 28px;
  text-align: center;
  letter-spacing: .5px;
  font-variant-numeric: tabular-nums;
}
.push-level[data-tone="p1"] { background: var(--push-p1); }
.push-level[data-tone="p2"] { background: var(--push-p2); }
.push-level[data-tone="p3"] { background: var(--push-p3); }
.push-impact {
  color: var(--push-mute);
  font-size: 18px;
  font-weight: 700;
  line-height: 28px;
}
.push-impact[data-tone="has"] { color: var(--push-p1); }
.push-impact[data-tone="none"] { color: var(--push-ok); }
.push-impact[data-tone="pending"] { color: var(--push-p2); }
.push-period { display: flex; gap: 10px; margin: 8px 0 0; color: var(--push-text); font-size: 13px; font-variant-numeric: tabular-nums; }
.push-period span { flex: none; color: var(--push-mute); font-size: 12px; line-height: 20px; }
.push-asof { margin: 3px 0 0; color: var(--push-mute); font-size: 11.5px; font-variant-numeric: tabular-nums; }

/* ---- 区块标题 ---- */
.push-conclusion h2,
.push-timeline-block > h2 {
  display: flex;
  align-items: center;
  gap: 7px;
  margin: 0 0 8px;
  color: var(--push-ink);
  font-size: 13.5px;
  font-weight: 700;
  letter-spacing: 1px;
}
.push-conclusion h2::before,
.push-timeline-block > h2::before { content: ""; flex: none; width: 3px; height: 13px; border-radius: 2px; background: var(--push-ink); }

/* ---- AI 研判 ---- */
.push-conclusion { margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--push-line); }
.push-conclusion dl { display: grid; margin: 0; }
.push-conclusion-row { display: grid; grid-template-columns: 62px minmax(0, 1fr); gap: 8px; padding: 3px 0; }
.push-conclusion dt { color: var(--push-ink); font-size: 13px; font-weight: 600; line-height: 1.7; }
.push-conclusion dd { margin: 0; color: var(--push-text); font-family: var(--push-prose); font-size: 14px; line-height: 1.7; overflow-wrap: anywhere; }
/* 多条处置建议逐条编号列出（不「；」连成一段） */
.push-action-lines { display: block; counter-reset: action; }
.push-action-line { display: block; }
.push-action-line::before { counter-increment: action; content: counter(action) ". "; color: var(--push-faint); font-family: var(--push-hei); font-size: 12.5px; }

/* ---- 关键进展：左时间、中轨道、右正文；同一时刻的条目归为一组，间隔长的组之间拉开 ---- */
.push-timeline-block { margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--push-line); }
.push-rows { position: relative; margin: 0; padding: 0; list-style: none; }
.push-row {
  --pad-top: 9px;
  position: relative;
  display: grid;
  grid-template-columns: 42px 18px minmax(0, 1fr);
  column-gap: 7px;
  padding: var(--pad-top) 0;
}
.push-row.is-cont { --pad-top: 5px; }
.push-row.is-gap { --pad-top: 22px; }
.push-time { line-height: 1.25; white-space: nowrap; font-variant-numeric: tabular-nums; }
.push-time-date { display: block; color: var(--push-faint); font-size: 10.5px; letter-spacing: .2px; }
.push-time-clock { display: block; margin-top: 2px; color: #3c4b5c; font-size: 14.5px; font-weight: 700; }
.push-time-clock.is-minor { margin: 0; padding-top: 3px; color: var(--push-mute); font-size: 11.5px; font-weight: 500; line-height: 1.4; }
.push-rail { position: relative; }
.push-rail::before {
  content: "";
  position: absolute;
  left: 50%;
  top: 0;
  bottom: 0;
  width: 1px;
  margin-left: -.5px;
  background: var(--push-line);
}
.push-row:first-child .push-rail::before { top: calc(var(--pad-top) + 10px); }
.push-row:last-child .push-rail::before { bottom: calc(100% - var(--pad-top) - 10px); }
.push-row.is-gap .push-rail::before { top: 15px; }
.push-row.is-gap .push-rail::after {
  content: "";
  position: absolute;
  left: 50%;
  top: 4px;
  height: 7px;
  width: 1px;
  margin-left: -.5px;
  background: repeating-linear-gradient(to bottom, #c9d3de 0 2px, transparent 2px 4px);
}
.push-icon {
  position: absolute;
  left: 50%;
  top: calc(var(--pad-top) + 1px);
  width: 18px;
  height: 18px;
  margin-left: -9px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: #fff;
  color: var(--push-tone, #64748b);
}
.push-node-icon { width: 15px; height: 15px; }
.push-body { min-width: 0; }
.push-title-line { display: flex; align-items: baseline; flex-wrap: wrap; gap: 2px 6px; }
.push-title-line strong { color: var(--push-ink); font-size: 14.5px; font-weight: 700; line-height: 1.45; }
.push-count { color: var(--push-mute); font-size: 12px; font-weight: 600; white-space: nowrap; }
.push-trigger {
  align-self: center;
  padding: 0 5px;
  border: 1px solid #e6d2b0;
  border-radius: 3px;
  background: #fdf7ec;
  color: #8a5a16;
  font-size: 10.5px;
  font-weight: 600;
  line-height: 16px;
}
.push-until { margin-left: auto; padding-left: 8px; color: var(--push-faint); font-size: 11.5px; white-space: nowrap; font-variant-numeric: tabular-nums; }
.push-detail { margin: 2px 0 0; color: var(--push-text); font-family: var(--push-prose); font-size: 14px; line-height: 1.65; overflow-wrap: anywhere; }
.push-detail + .push-detail { margin-top: 3px; }
.push-text { display: flex; align-items: baseline; gap: 8px; }
.push-text-body { flex: 1; min-width: 0; }
/* 仪器读数：参数 · 设备型号 与「读数 限值」是两个整体，各段不拆行；一行放不下时读数与限值一起换到下一行 */
.push-reading { display: flex; align-items: baseline; flex-wrap: wrap; column-gap: 10px; row-gap: 1px; line-height: 1.55; }
.push-subject { color: var(--push-ink); font-family: var(--push-hei); font-size: 13.5px; font-weight: 600; white-space: nowrap; }
.push-device { margin-left: 7px; color: var(--push-faint); font-family: var(--push-hei); font-size: 11.5px; font-style: normal; font-weight: 400; }
/* 读数段默认一行；极端长的（读数+限值+至）在段内折行而不溢出列宽 */
.push-result { display: inline-flex; align-items: baseline; flex-wrap: wrap; column-gap: 10px; white-space: nowrap; }
.push-value { color: var(--push-ink); font-family: var(--push-hei); font-size: 15px; font-weight: 700; font-variant-numeric: tabular-nums; }
.push-limit { color: var(--push-mute); font-variant-numeric: tabular-nums; }
.push-empty,
.push-omitted { margin: 6px 0 0; color: var(--push-mute); font-size: 12px; }
.push-omitted { padding-top: 10px; border-top: 1px solid var(--push-line); }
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

/* ---- 小时监测趋势 ---- */
.push-series-head { padding-bottom: 12px; border-bottom: 1px solid var(--push-line); }
.push-series-title { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 10px; }
.push-series-title .push-level { justify-self: auto; font-size: 15px; line-height: 22px; min-width: 34px; padding: 0 7px; }
.push-series-meta { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 10px; margin: 7px 0 0; color: var(--push-mute); font-size: 12.5px; font-variant-numeric: tabular-nums; }
.push-series-meta .push-impact { font-size: 15px; line-height: 22px; }
.push-chart { padding-top: 12px; }
.push-chart + .push-chart { margin-top: 10px; padding-top: 12px; border-top: 1px solid #f0f3f6; }
.push-chart-head { display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 4px 8px; }
.push-chart-name { display: inline-flex; align-items: baseline; gap: 5px; }
.push-chart-name strong { color: var(--push-ink); font-size: 15px; font-weight: 700; }
.push-chart-name span { color: var(--push-mute); font-size: 11.5px; }
.push-chart-legend { display: inline-flex; align-items: center; flex-wrap: wrap; gap: 4px 9px; color: var(--push-mute); font-family: var(--push-prose); font-size: 11px; }
.push-chart-legend > span { display: inline-flex; align-items: center; gap: 4px; white-space: nowrap; }
.push-line-key { display: inline-block; width: 12px; height: 2px; border-radius: 1px; background: #1890ff; }
.push-line-key.is-peer { background: #8a9bb0; }
.push-chart-subline { margin: 3px 0 0; color: var(--push-mute); font-family: var(--push-prose); font-size: 11.5px; line-height: 1.45; overflow-wrap: anywhere; }
.push-chart-svg { display: block; width: 100%; height: auto; margin-top: 3px; overflow: visible; }
.push-axis-text { fill: var(--push-mute); font-family: var(--push-prose); font-size: 10.5px; font-variant-numeric: tabular-nums; }
.push-empty-chart { fill: var(--push-faint); font-family: var(--push-prose); font-size: 11px; }
.push-series-foot { margin: 10px 0 0; padding-top: 9px; border-top: 1px solid var(--push-line); color: var(--push-faint); font-family: var(--push-prose); font-size: 11px; }
</style>

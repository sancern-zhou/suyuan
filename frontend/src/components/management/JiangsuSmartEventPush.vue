<script setup>
import { computed } from 'vue'
import { pushView, stamp } from './jiangsuSmartEventPush.js'

const props = defineProps({ event: Object, review: Object, evidencePackage: Object })
const view = computed(() => pushView(props))
const site = computed(() => props.event.site_name || props.event.site_id || '站点未知')
const level = computed(() => props.event.manual_final_level || props.event.ai_suggested_level)
const charts = computed(() => view.value.tracks.map(track => {
  const { range, window } = view.value
  const series = [...track.peers, track]
  const values = series.flatMap(s => s.samples.map(p => p[1])).filter(Number.isFinite)
  const min = Math.min(0, ...values)
  const max = Math.max(min + 1, ...values)
  const x = time => 54 + 300 * Math.max(0, Math.min(1, (time - range.start) / (range.end - range.start)))
  const y = value => 147 - 130 * (value - min) / (max - min)
  const lines = series.map(s => {
    const points = []
    let path = ''
    let prev = null
    for (const [t, v] of s.samples) {
      if (!Number.isFinite(v)) { prev = null; continue }
      const point = [x(t), y(v)]
      points.push(point)
      path += (prev !== null && t - prev <= 3600000 ? 'L' : 'M') + point.join(' ')
      prev = t
    }
    return { path, points, local: s === track }
  })
  return {
    track, lines, ticks: [max, (max + min) / 2, min].map(v => ({ y: y(v), text: +v.toFixed(2) })),
    band: window && { start: x(window.start), width: x(window.end) - x(window.start) },
    times: [0, 0.5, 1].map(f => stamp(range.start + f * (range.end - range.start))),
  }
}))
</script>

<template>
  <!-- 保留旧 worker 的截图选择器，支持前端先更新。 -->
  <section class="push-timeline sev-events">
    <header>
      <small>智能事件 · 事件脉络</small>
      <h1>{{ site }}</h1>
      <div>{{ [level, event.ai_data_impact].filter(Boolean).join('　·　') || '数据影响待确认' }}</div>
    </header>
    <article v-if="view.summary"><strong>研判摘要</strong>{{ view.summary }}</article>
    <h2>关键进展</h2>
    <div v-for="(r,i) in view.rows" :key="i" class="row" :class="r.kind">
      <time>{{ stamp(r.at) }}<template v-if="r.end && r.end > r.at"> — {{ stamp(r.end).slice(stamp(r.end).slice(0,5) === stamp(r.at).slice(0,5) ? 6 : 0) }}</template></time>
      <b>{{ r.label }}{{ r.count > 1 ? ' × ' + r.count : '' }}</b>
      <p v-if="r.detail">{{ r.count > 1 ? '最近一条 · ' : '' }}{{ r.detail }}</p>
    </div>
    <footer v-if="!view.rows.length">暂无带时间的关键节点</footer>
    <footer v-if="view.omitted">另有 {{ view.omitted }} 组进展未展示，完整记录见工作台</footer>
  </section>
  <section v-if="charts.length" class="push-series fault-plot">
    <header><small>智能事件 · 小时监测趋势</small><h1>{{ site }}</h1></header>
    <article v-for="c in charts" :key="c.track.code">
      <strong>{{ c.track.label }}　{{ c.track.unit }}</strong>
      <div class="legend">━ 本站{{ c.track.hasData ? '' : '（缺测）' }}
        <span v-if="c.track.peers.length">━ 同区对比 · {{ c.track.peers.length }} 站</span>
      </div>
      <svg viewBox="0 0 370 185" width="100%">
        <rect v-if="c.band" :x="c.band.start" y="17" :width="c.band.width" height="130" fill="#ffede5"/>
        <g v-for="tick in c.ticks" :key="tick.y">
          <text x="48" :y="tick.y+4" text-anchor="end">{{ tick.text }}</text>
          <path :d="'M54 '+tick.y+'h300'" stroke="#dce4ec"/>
        </g>
        <g v-for="(line,i) in c.lines" :key="i" :color="line.local ? '#007b73' : '#95a8bf'">
          <path :d="line.path" fill="none" stroke="currentColor" :stroke-width="line.local ? 3 : 1.4"/>
          <circle v-for="(pt,j) in line.points" :key="j" :cx="pt[0]" :cy="pt[1]" :r="line.local ? 3 : 1.6" fill="currentColor"/>
        </g>
        <text v-for="(t,i) in c.times" :key="i" :x="[54,204,354][i]" y="173" :text-anchor="['start','middle','end'][i]">{{ t }}</text>
      </svg>
    </article>
    <footer>北京时间 · 缺测时段断线<span v-if="charts.some(c => c.band?.width > 0)"> · 浅橙色为事件时段</span></footer>
  </section>
</template>

<style scoped>
section { width:410px; box-sizing:border-box; background:#f2f6fa; padding:0 16px 18px; color:#172f46; font:16px/1.55 "Microsoft YaHei","Noto Sans CJK SC",sans-serif; overflow-wrap:anywhere }
header { margin:0 -16px 14px; padding:18px 20px; background:linear-gradient(110deg,#113453,#11586a); color:white }
small { color:#bcebe8; letter-spacing:1px; font-size:14px }
h1 { font-size:23px; margin:4px 0 }
h2 { font-size:17px; margin:16px 4px 10px }
article { background:white; border-radius:12px; padding:14px; margin-top:12px }
strong { display:block; color:#00756e; margin-bottom:5px }
.row { position:relative; background:white; padding:9px 14px 12px 35px; --dot:#52779d }
.row::before { content:""; position:absolute; left:16px; top:0; bottom:0; border-left:2px solid #dce6ee }
.row::after { content:""; position:absolute; left:12px; top:15px; width:10px; height:10px; background:var(--dot); border-radius:50%; box-shadow:0 0 0 3px white }
.clue,.qc { --dot:#d46b24 }
.judgment,.chain { --dot:#008579 }
time,footer { display:block; font-size:14px; color:#536981; font-variant-numeric:tabular-nums }
footer { padding:12px 4px 0 }
p { margin:2px 0 0; font-size:15px; color:#374e64 }
.legend { color:#007b73; font-size:14px }
.legend span { margin-left:10px; color:#657991 }
svg { display:block; margin-top:8px; font-size:13px; fill:#43576b }
</style>

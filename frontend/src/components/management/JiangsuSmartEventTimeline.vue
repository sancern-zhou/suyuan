<template>
  <section ref="surface" class="sev-timeline" aria-label="事件脉络" @keydown.esc="dismiss">
    <div class="sev-tools">
      <div class="sev-controls" aria-label="证据对照" role="group">
        <button v-if="hasPeers" type="button" :aria-pressed="showPeers" @click="peersChoice = !showPeers">同区对比</button>
        <button v-if="restTracks.length" type="button" :aria-pressed="showRest" @click="showRest = !showRest">其余指标</button>
        <!-- 气象按组合开关（与同区对比同款按钮），默认都显示 -->
        <button
          v-for="group in weatherGroups"
          :key="group.id"
          type="button"
          :aria-pressed="weatherChoice[group.id] !== false"
          @click="weatherChoice[group.id] = weatherChoice[group.id] === false"
        >{{ group.label }}</button>
      </div>
      <span v-if="narrative.structured === false" class="sev-narrative-hint">本轮研判未包含「事件脉络」解读，完整研判内容在「完整意见」</span>
    </div>

    <JiangsuTimelineCollaboration v-if="collab" :collaboration="collab" />
    <div ref="shell" class="sev-scroll-shell">
      <div ref="viewport" class="sev-scroll" @scroll="clearPreview">
        <div
          v-if="range"
          ref="stage"
          class="sev-stage"
          tabindex="0"
          aria-label="时序图，方向键查看小时值，回车固定证据"
          @pointermove="onPointerMove"
          @pointerleave="deferClose"
          :aria-describedby="current && !current.groupId && !pinned ? tooltipId : undefined"
          @keydown.left.self.prevent="stepHour(-1)"
          @keydown.right.self.prevent="stepHour(1)"
          @keydown.enter.self.prevent="pinCurrentHour"
          @focus.self="setInitialHour"
          @blur.self="deferClose"
        >
          <div ref="eventBand" class="sev-events" :style="{ paddingInline: `${LEFT}px ${rightPad}px` }">
            <div class="sev-event-legend">
              <span class="sev-node-legend" aria-label="关键节点">
                <strong>关键节点</strong>
                <button v-for="node in keyEvents" :key="node.id" type="button" class="sev-node-legend-item"
                  @pointerenter="previewTail(node, $event)" @pointerleave="deferClose"
                  @focus="previewTail(node, $event)" @blur="deferClose" @click="pinTail(node, $event)">
                  <NodeIcon :icon="iconOf(node).icon" :kind="iconOf(node).kind"/>
                  <time>{{ fmtClock(node.at) }}</time>{{ node.trigger ? `告警触发 · ${node.type}` : node.kind === 'judgment' ? `AI ${node.title}` : node.title }}
                </button>
              </span>
              <!-- 事件时段之外的核心节点（次日的派单、反馈）：时间轴画不到，列在标题行里 -->
              <span v-if="tailEvents.length" class="sev-event-tail" aria-label="事件时段外的节点">
                <span>时段外</span>
                <button
                  v-for="node in tailEvents"
                  :key="node.id"
                  type="button"
                  data-evidence-point
                  class="sev-tail-event"
                  :class="{ 'is-marked': collab?.marked([node]), 'is-active': current?.groupId === `tail:${node.id}` }"
                  :aria-label="tailLabel(node)"
                  @pointerenter="previewTail(node, $event)"
                  @pointerleave="deferClose"
                  @focus="previewTail(node, $event)"
                  @blur="deferClose"
                  @click.stop="pinTail(node, $event)"
                >
                  <NodeIcon :icon="iconOf(node).icon" :kind="iconOf(node).kind"/>{{ node.trigger ? `告警触发 · ${node.type}` : node.title }} <time>{{ fmtDayClock(node.at) }}</time>
                </button>
              </span>
              <button v-if="hasMoreEvents" type="button" :aria-expanded="showEvents" @click="showEvents = !showEvents">
                {{ showEvents ? '收起其他事件' : '更多事件' }}
              </button>
            </div>
            <div class="sev-event-track" :style="trackStyle" @click="onPlotClick">
              <button
                v-for="group in eventMarkers.list"
                :key="group.id"
                type="button"
                data-evidence-point
                class="sev-event"
                :class="{
                  'is-marked': collab?.marked(group.nodes),
                  'is-fail': group.nodes.some(node => node.tone === 'fail'),
                  'is-active': current?.groupId === group.id,
                  'is-above': group.row < 0,
                  'is-below': group.row > 0,
                }"
                :style="{ left: `${ratioOf(group.at) * 100}%`, '--row': `${group.row * MARKER_ROW}px`, '--stem': stemOf(group.row) }"
                :data-kind="iconOf(group.lead).kind"
                :aria-label="eventLabel(group)"
                @pointerenter="previewGroup(group, $event)"
                @pointerleave="deferClose"
                @focus="previewGroup(group, $event)"
                @blur="deferClose"
                @click.stop="pinGroup(group, $event)"
              >
                <template v-if="group.nodes.length > 1">
                  <NodeIcon :icon="iconOf(group.lead).icon" :kind="iconOf(group.lead).kind"/><span class="sev-event-count">{{ group.nodes.length }}</span>
                </template>
                <NodeIcon v-else :icon="iconOf(group.lead).icon" :kind="iconOf(group.lead).kind"/>
              </button>
            </div>
            <div v-if="!eventMarkers.list.length" class="sev-no-event">当前范围内暂无带时间的事件</div>
            <ul v-if="showEvents && outsideEvents.length" class="sev-outside-events" aria-label="事件时段外的事件">
              <li v-for="node in outsideEvents" :key="node.id"><time>{{ fmtDayClock(node.at) }}</time> {{ node.title }} <small>时段外</small></li>
            </ul>
          </div>

          <div @click="onPlotClick">
            <JiangsuFaultReviewPlot
              :tracks="visibleTracks"
              :range="range"
              :view="viewRange"
              :window="window"
              window-label="事件时段外"
              :row-height="rowHeight"
              :width="width"
              :left="LEFT"
              :right="rightPad"
              :cursor-time="cursorTime"
              empty-text="本日无小时观测"
              @leave="deferClose"
              @view-change="onViewChange"
            />
          </div>
        </div>
        <p v-else class="sev-no-range">暂无可定位到时序图的事件时间。</p>
      </div>

      <div
        v-if="current"
        :id="tooltipId"
        ref="popup"
        class="sev-popup"
        :style="popupStyle"
        :role="pinned ? 'dialog' : 'tooltip'"
        :aria-label="pinned ? '时序证据' : undefined"
        @pointerenter="cancelClose"
        @pointerleave="deferClose"
      >
        <header class="sev-popup-heading">
          <strong>{{ popupTime }}</strong>
          <button v-if="pinned" ref="closePoint" type="button" class="sev-close" aria-label="关闭时序证据" @click="closeEvidence(true)">×</button>
        </header>
        <template v-for="item in popupItems" :key="item.key">
          <details v-if="item.kind === 'clueGroup'" class="sev-popup-event sev-clue-group">
            <summary :aria-label="`${item.type}，同类告警 ${item.nodes.length} 条，展开查看告警原文`">
              <span class="sev-clue-arrow" aria-hidden="true">▸</span>
              <NodeIcon icon="alert" kind="clue"/>
              <strong>{{ item.type }}</strong>
              <span class="sev-clue-count">×{{ item.nodes.length }}</span>
              <span v-if="item.nodes.some(node => narrative.byNode[node.id])" class="sev-ai-tag">AI 解读</span>
              <small class="sev-clue-hint"><span class="when-closed">展开原文</span><span class="when-open">收起原文</span></small>
            </summary>
            <div v-for="node in item.nodes" :key="node.id" class="sev-clue-member">
              <strong>{{ node.title }}</strong>
              <small v-if="node.at !== current.at">{{ fmtDayClock(node.at) }}</small>
              <p v-if="nodeDetail(node) && nodeDetail(node) !== node.title" class="sev-popup-note">{{ nodeDetail(node) }}</p>
              <p v-if="narrative.byNode[node.id]" class="sev-popup-ai is-full">
                <span class="sev-ai-tag">AI 解读</span>{{ narrative.byNode[node.id].text }}
              </p>
            </div>
          </details>
          <div v-else class="sev-popup-event">
            <strong><NodeIcon :icon="iconOf(item.node).icon" :kind="iconOf(item.node).kind"/> {{ item.node.title }}<template v-if="item.node.resultText"> · {{ item.node.resultText }}</template></strong>
            <small v-if="pinned && item.node.at !== current.at">{{ fmtDayClock(item.node.at) }}</small>
            <p v-if="pinned && nodeDetail(item.node)" class="sev-popup-note">{{ nodeDetail(item.node) }}</p>
            <div v-if="pinned && item.node.kind === 'video'" class="sev-video-evidence">
              <img v-if="videoImageUrlOf(item.node)" :src="videoImageUrlOf(item.node)" :alt="item.node.title || '安防告警抓拍图片'"
                @click="previewImageUrl = videoImageUrlOf(item.node)" />
              <span v-else-if="videoImageFailed(item.node)" class="sev-popup-note">抓拍图片不可用</span>
              <span v-else-if="item.node.imageAvailable" class="sev-popup-note">抓拍图片加载中…</span>
              <span v-else class="sev-popup-note">该告警无抓拍图片</span>
            </div>
            <ul v-if="pinned && item.node.kind === 'instrument'" class="sev-abnormal-points" aria-label="仪器异常点">
              <li v-for="(point, index) in item.node.abnormal" :key="`${point.t}:${index}`">
                <time>{{ point.t || fmtDayClock(item.node.at) }}</time>
                <span>{{ point.m || '异常标记' }}</span>
                <span>{{ point.v ?? '无数值' }}<template v-if="item.node.unit"> {{ item.node.unit }}</template></span>
              </li>
            </ul>
            <span v-if="pinned && item.node.end" class="sev-popup-note">持续到 {{ fmtDayClock(item.node.end) }}<template v-if="spanText(item.node)">（{{ spanText(item.node) }}）</template></span>
            <!-- AI 研判挂到节点的解读：悬停给摘要，固定看全文 -->
            <p v-if="narrative.byNode[item.node.id]" class="sev-popup-ai" :class="{ 'is-full': pinned }">
              <span class="sev-ai-tag">AI 解读</span>{{ pinned ? narrative.byNode[item.node.id].text : narrativeBrief(item.node.id) }}
            </p>
          </div>
        </template>
        <small v-if="!pinned && current.nodes.length > popupEvents.length" class="sev-popup-hint">另有 {{ current.nodes.length - popupEvents.length }} 条事件，点击查看</small>
        <dl v-if="readings.length" class="sev-readings">
          <div v-for="item in readings" :key="item.id">
            <dt>{{ item.label }} <small>{{ fmtClock(item.at) }}</small></dt>
            <dd>{{ item.value === null ? '缺测' : `${item.value} ${item.unit}` }}</dd>
          </div>
          <small v-if="!pinned && allReadings.length > readings.length" class="sev-popup-hint">另有 {{ allReadings.length - readings.length }} 项小时值</small>
        </dl>
      </div>
    </div>
    <div v-if="skippedText" class="sev-footnote">{{ skippedText }}</div>
    <div v-if="previewImageUrl" class="sev-image-preview" role="dialog" aria-modal="true" aria-label="抓拍图片预览"
      @click.self="previewImageUrl = ''">
      <button type="button" class="sev-image-close" aria-label="关闭图片预览" @click="previewImageUrl = ''">×</button>
      <img :src="previewImageUrl" alt="安防告警抓拍图片放大预览" />
    </div>
  </section>
</template>

<script setup>
import { authFetch } from '@/auth/http'
import JiangsuTimelineCollaboration from './JiangsuTimelineCollaboration.vue'
import { useTimelineCollaboration } from './jiangsuTimelineCollaboration.js'
import { computed, h, nextTick, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import JiangsuFaultReviewPlot from './JiangsuFaultReviewPlot.vue'
import { faultWeatherTracks, MARKER_ROW } from './jiangsuFaultReviewTimeline.js'
import { fmtClock, fmtDayClock, fmtDuration, fmtSpanFull, toTime } from './jiangsuWorkOrderTimeline.js'
import {
  SMART_EVENT_ICON_PATHS,
  buildSmartEventNodes,
  foldClueNodes,
  smartEventChainEvents,
  smartEventEvidenceWindow,
  smartEventMarkers,
  smartEventNarrative,
  smartEventNodeIcon,
  smartEventReviewRange,
  smartEventTargetCodes,
  smartEventTracks,
} from './jiangsuSmartEventTimeline.js'

const props = defineProps({
  event: { type: Object, required: true },
  review: { type: Object, default: null },
  evidencePackage: { type: Object, default: null },
})
const LEFT = 53
const RIGHT = 18
const HOUR = 3600000
const tooltipId = `sev-evidence-${useId()}`
const surface = ref(null)
const shell = ref(null)
const viewport = ref(null)
const stage = ref(null)
const eventBand = ref(null)
const popup = ref(null)
const closePoint = ref(null)
const width = ref(0)
const availableHeight = ref(0)
const eventBandHeight = ref(0)
// 同区对比与其余指标：只有一个指标行时默认把对比站并进图里；choice 记录用户的点选，null 表示没点过
const peersChoice = ref(null)
const showRest = ref(false)
const showEvents = ref(false)
const weatherChoice = ref({})
const current = ref(null)
const pinned = ref(false)
const videoImages = ref({})
const videoImageErrors = ref({})
const videoImagePending = ref({})
const previewImageUrl = ref('')
let videoObjectUrls = []
let observer
let closeTimer
let clockTimer
let trigger
let suppressFocus = false
let dismissedPoint = ''

const sources = computed(() => props.evidencePackage?.sources || {})
const hourlyRecords = computed(() => sources.value.monitoring?.data?.station_hour?.data || [])
const comparisonRecords = computed(() => sources.value.comparison?.data || [])
const weatherRows = computed(() => (Array.isArray(sources.value.weather?.data) ? sources.value.weather.data : []))
const nodes = computed(() => buildSmartEventNodes({
  event: props.event, review: props.review, evidencePackage: props.evidencePackage,
}))
const clock = ref(Date.now())
const narrative = computed(() => smartEventNarrative(props.review?.sections || [], nodes.value))
const events = computed(() => smartEventChainEvents(nodes.value, narrative.value))
const range = computed(() => smartEventReviewRange(props.event, props.evidencePackage, events.value, clock.value))
const window = computed(() => smartEventEvidenceWindow(props.event, props.evidencePackage))
const targets = computed(() => smartEventTargetCodes(props.event, props.evidencePackage))
const tracks = computed(() => smartEventTracks({
  hourlyRecords: hourlyRecords.value, comparisonRecords: comparisonRecords.value,
  range: range.value, window: window.value, targets: targets.value, siteCode: props.event?.site_id,
}))
const hasPeers = computed(() => tracks.value.main.some(track => track.peers.length))
const showPeers = computed(() => peersChoice.value ?? tracks.value.main.length === 1)
const restTracks = computed(() => tracks.value.rest)
const weatherGroups = computed(() => range.value && weatherRows.value.length
  ? faultWeatherTracks({ rows: weatherRows.value }, range.value) : [])
const weatherTracks = computed(() => weatherGroups.value.filter(group => weatherChoice.value[group.id] !== false))
// 受控视野：默认显示全程（事件自然日），拖过滑条用用户的视野
const zoomChoice = ref(null)
const viewRange = computed(() => zoomChoice.value || range.value)
const collab = useTimelineCollaboration({ events, range, viewRange, zoomChoice, showEvents })
const onViewChange = view => {
  const active = viewRange.value
  if (active && Math.abs(view.start - active.start) < 1000 && Math.abs(view.end - active.end) < 1000) return
  zoomChoice.value = { start: view.start, end: view.end }
  collab?.human(null)
}
const visibleTracks = computed(() => {
  const withPeers = track => ({ ...track, companions: showPeers.value ? track.peers : [] })
  return [
    ...tracks.value.main.map(withPeers),
    ...(showRest.value ? restTracks.value.map(withPeers) : []),
    ...weatherTracks.value,
  ]
})
// 有行并进了单位不同的伴随曲线（如温湿压里的气压）时图组件会配右侧纵轴：所有行统一多留右边距
const rightPad = computed(() => RIGHT + (visibleTracks.value.some(track => (track.companions || [])
  .some(peer => !peer.arrow && !peer.shareAxis && peer.unit && peer.unit !== track.unit)) ? 30 : 0))
const skippedText = computed(() => !range.value ? ''
  : tracks.value.main.length || restTracks.value.length ? ''
    : sources.value.monitoring?.status === 'success' ? '本日设备未返回小时观测，时序图无曲线可画' : '未采集本站小时监测数据')
const iconOf = smartEventNodeIcon
const keyEvents = computed(() => events.value.filter(node => node.core && (node.kind !== 'clue' || node.trigger) && !isOutside(node)))
// 节点图标：单色线性 SVG（currentColor 描边），形状随 icon 键取自 SMART_EVENT_ICON_PATHS，
// 颜色随节点类型的 data-kind 配色走（图例、节点、浮窗共用同一套形状）
const NodeIcon = props => h('svg', {
  viewBox: '0 0 24 24',
  class: 'sev-event-icon',
  'data-kind': props.kind,
  'aria-hidden': 'true',
  fill: 'none',
  stroke: 'currentColor',
  'stroke-width': 2,
  'stroke-linecap': 'round',
  'stroke-linejoin': 'round',
}, [h('path', { d: SMART_EVENT_ICON_PATHS[props.icon] || SMART_EVENT_ICON_PATHS.dot })])
NodeIcon.props = { icon: { type: String, required: true }, kind: String }
const rowHeight = computed(() => {
  const rows = Math.max(visibleTracks.value.length, 1)
  return Math.max(rows > 4 ? 84 : 100, Math.floor((availableHeight.value - eventBandHeight.value - 58) / rows))
})
const ratioOf = at => Math.min(1, Math.max(0, (at - viewRange.value.start) / (viewRange.value.end - viewRange.value.start)))
const isOutside = node => !range.value || node.at < range.value.start || node.at > range.value.end
// 事件时段外的核心节点：时间轴画不到，列在事件带标题行里；「更多事件」清单不再重复列它们
const tailEvents = computed(() => events.value.filter(node => node.core && (node.kind !== 'clue' || node.trigger) && isOutside(node)))
const outsideEvents = computed(() => events.value.filter(node => !node.core && isOutside(node)))
const hasMoreEvents = computed(() => events.value.some(node => !node.core))
// 事件带只画当前视野内的核心节点；其余节点由「更多事件」控制。
// 挨近的节点先并成簇，簇里的关键节点（异常开始、数据恢复、安防告警、门禁、派单等）再摊开成独立标记、
// 上下错行（轴线上方是系统与数据，下方是人在现场与处置），不点开就能逐个看到；线索类留成簇标记
const NO_MARKERS = Object.freeze({ list: [], above: 0, below: 0 })
const eventMarkers = computed(() => range.value
  ? smartEventMarkers(events.value.filter(node => (node.core || showEvents.value) && !isOutside(node)), viewRange.value, width.value - LEFT - rightPad.value)
  : NO_MARKERS)
// 轨道按上下用到的行数撑高，轴线落在摊开后居中的那一行
const trackStyle = computed(() => {
  const { above, below } = eventMarkers.value
  return {
    '--axis': `${above * MARKER_ROW + 9}px`,
    height: above || below ? `${(above + below + 1) * MARKER_ROW}px` : '20px',
  }
})
// 离开轴线的标记用细线连回轴线：长度的两个常数是轴线在行内的位置（9px）和标记自身的高度（20px）
const stemOf = row => (row < 0 ? `${-row * MARKER_ROW - 11}px` : `${row * MARKER_ROW - 9}px`)
const tailGroup = node => ({ id: `tail:${node.id}`, nodes: [node], lead: node, at: node.at })
const tailLabel = node => [fmtDayClock(node.at), node.title, node.summary].filter(Boolean).join(' ')
const eventLabel = group => [fmtDayClock(group.at), group.lead.title, group.lead.summary,
  group.nodes.length > 1 ? `共 ${group.nodes.length} 条事件` : ''].filter(Boolean).join(' ')
const popupTime = computed(() => fmtDayClock(current.value.at))
const cursorTime = computed(() => current.value && range.value && !isOutside(current.value) ? current.value.at : null)
const popupEvents = computed(() => {
  const point = current.value
  if (pinned.value) return point.nodes
  // 悬停只看领头的那条；同组里带 AI 解读的节点也一并列出，解读不因为排在后面而悬停不到
  const lead = point.lead || point.nodes[0]
  return [lead, ...point.nodes.filter(node => node !== lead && narrative.value.byNode[node.id])].filter(Boolean)
})
// 固定看全文时同类告警折叠成组；悬停保持单条摘要
const popupItems = computed(() => pinned.value
  ? foldClueNodes(popupEvents.value)
  : popupEvents.value.map(node => ({ kind: 'node', key: node.id, node })))
const narrativeBrief = id => {
  const text = narrative.value.byNode[id]?.text || ''
  return text.length > 60 ? `${text.slice(0, 59)}…` : text
}
const spanText = node => (node.end && node.end > node.at ? fmtDuration(node.end - node.at) : '')
// 节点的事实补充：悬停给摘要，固定看全部
const nodeDetail = node => {
  if (node.kind === 'clue') return node.content || ''
  if (node.kind === 'judgment') return node.response || ''
  if (node.kind === 'qc') return [node.station, node.resultText].filter(Boolean).join(' · ')
  if (node.kind === 'acquisition') return [node.type, node.source, node.status].filter(Boolean).join(' · ')
  if (node.kind === 'instrument') return [node.source, node.resolution === 'five_minute' ? '5分钟采样' : node.resolution === 'hour' ? '小时采样' : '旧版采样', node.unit].filter(Boolean).join(' · ')
  if (node.kind === 'environment') return [node.source, node.description, node.status].filter(Boolean).join(' · ')
  if (node.kind === 'compliance') return [node.orderType, node.orderStatus, node.who].filter(Boolean).join(' · ')
  if (node.kind === 'door') return [node.doorName, node.eventType].filter(Boolean).join(' · ')
  if (node.kind === 'video') return [node.cameraIndexCode, node.processResult, node.processUserName].filter(Boolean).join(' · ')
  if (node.kind === 'operation') return [node.summary, node.who].filter(Boolean).join(' · ')
  return ''
}
const videoImageUrlOf = node => videoImages.value[node.id] || ''
const videoImageFailed = node => Boolean(videoImageErrors.value[node.id])
async function loadVideoImage(node) {
  const eventId = props.event?.event_id
  if (!node || node.kind !== 'video' || !eventId || node.alarmId === undefined || node.alarmId === null) return
  if (videoImages.value[node.id] || videoImagePending.value[node.id] || videoImageErrors.value[node.id]) return
  videoImagePending.value = { ...videoImagePending.value, [node.id]: true }
  try {
    const query = new URLSearchParams({ alarm_id: String(node.alarmId) })
    const response = await authFetch(`/api/jiangsu/smart-events/${encodeURIComponent(eventId)}/video-image?${query.toString()}`)
    if (!response.ok) throw new Error(`image ${response.status}`)
    const url = URL.createObjectURL(await response.blob())
    videoObjectUrls.push(url)
    videoImages.value = { ...videoImages.value, [node.id]: url }
  } catch {
    videoImageErrors.value = { ...videoImageErrors.value, [node.id]: true }
  } finally {
    videoImagePending.value = { ...videoImagePending.value, [node.id]: false }
  }
}
function clearVideoImages() {
  videoObjectUrls.forEach(url => {
    try { URL.revokeObjectURL(url) } catch { /* ignore */ }
  })
  videoObjectUrls = []
  videoImages.value = {}
  videoImageErrors.value = {}
  videoImagePending.value = {}
}
const allReadings = computed(() => {
  const point = current.value
  if (!point) return []
  const at = Math.floor(point.at / HOUR) * HOUR
  if (at < range.value.start || at > range.value.end) return []
  const readingOf = (track, id = track.id, label = track.label) => ({
    id, label: track.relation ? `${label} · 同区` : label, unit: track.unit, at,
    value: track.readAt?.get(at) ?? null,
  })
  return visibleTracks.value.flatMap(track => [readingOf(track), ...(track.companions || []).map(peer => readingOf(peer))])
})
const readings = computed(() => pinned.value ? allReadings.value : allReadings.value.slice(0, 2))
const popupStyle = computed(() => {
  const point = current.value
  const blockWidth = Math.max(1, Math.min(pinned.value ? 336 : 234, width.value - 24))
  const anchor = point.box ? point.box.right : LEFT + ratioOf(point.at) * Math.max(0, width.value - LEFT - rightPad.value)
  const left = anchor + blockWidth + 16 <= width.value ? anchor + 8 : (point.box ? point.box.left : anchor) - blockWidth - 8
  const preferredTop = Math.max(6, Math.min(point.y - 22, availableHeight.value - (pinned.value ? 286 : 152)))
  // 事件节点带是持续操作区：浮层只能从这里向下展开，空间不足时内部滚动
  const top = Math.min(Math.max(4, availableHeight.value - 130), Math.max(eventBandHeight.value + 4, preferredTop))
  return {
    width: `${blockWidth}px`,
    left: `${Math.max(8, Math.min(left, width.value - blockWidth - 8))}px`,
    top: `${top}px`, maxHeight: `${Math.max(24, availableHeight.value - top - 6)}px`,
  }
})

function cancelClose() { clearTimeout(closeTimer) }
function clearPreview() {
  cancelClose()
  if (!pinned.value) current.value = null
}
function deferClose(event) {
  if (event?.type === 'pointerleave' && (popup.value?.contains(event.relatedTarget)
    || document.activeElement === event.currentTarget)) return
  cancelClose()
  dismissedPoint = ''
  if (!pinned.value) closeTimer = setTimeout(clearPreview, 190)
}
function yAt(event) {
  const rect = shell.value.getBoundingClientRect()
  return /^(pointer|click)/.test(event?.type) ? event.clientY - rect.top : (event?.currentTarget?.getBoundingClientRect().top ?? rect.top + 60) - rect.top
}
const pointKey = point => point ? (point.groupId || `hour:${point.at}`) : ''
function preview(point) {
  if (pinned.value || suppressFocus || pointKey(point) === dismissedPoint) return
  cancelClose()
  dismissedPoint = ''
  if (pointKey(current.value) !== pointKey(point)) current.value = point
}
function pin(point, target) {
  if (!point) return
  cancelClose()
  if (pinned.value && target && target === trigger && pointKey(current.value) === pointKey(point)) {
    closeEvidence(true)
    return
  }
  collab?.human(point)
  trigger = target
  current.value = point
  pinned.value = true
  nextTick(() => closePoint.value?.focus({ preventScroll: true }))
}
function closeEvidence(restoreFocus = false) {
  cancelClose()
  const lastTrigger = trigger
  trigger = null
  current.value = null
  pinned.value = false
  if (restoreFocus && lastTrigger) {
    suppressFocus = true
    lastTrigger.focus({ preventScroll: true })
    suppressFocus = false
  }
}
const groupPoint = (group, event) => ({ at: group.at, lead: group.lead, nodes: group.nodes, groupId: group.id, y: yAt(event) })
const tailPoint = (node, event) => {
  const point = groupPoint(tailGroup(node), event)
  const chip = event?.currentTarget?.getBoundingClientRect?.()
  if (chip && stage.value) {
    const origin = stage.value.getBoundingClientRect().left
    point.box = { left: chip.left - origin, right: chip.right - origin }
  }
  return point
}
const previewGroup = (group, event) => preview(groupPoint(group, event))
const pinGroup = (group, event) => pin(groupPoint(group, event), event.currentTarget)
const previewTail = (node, event) => preview(tailPoint(node, event))
const pinTail = (node, event) => {
  if (!isOutside(node) && (node.at < viewRange.value.start || node.at > viewRange.value.end)) zoomChoice.value = null
  pin(tailPoint(node, event), event.currentTarget)
}

const hourPoint = (at, y = 76) => ({ at, nodes: events.value.filter(node => node.at === at), y })
function pointAtPointer(event) {
  const plotWidth = width.value - LEFT - rightPad.value
  if (!stage.value || !range.value || plotWidth <= 0) return null
  const x = event.clientX - stage.value.getBoundingClientRect().left - LEFT
  if (x < 0 || x > plotWidth) return null
  // 上下错行后同一时刻附近可能有几个标记：取离指针最近的那个
  const near = eventMarkers.value.list
    .map(group => ({ group, distance: Math.abs(ratioOf(group.at) * plotWidth - x) }))
    .filter(item => item.distance <= 10)
    .sort((left, right) => left.distance - right.distance)[0]
  if (near) return groupPoint(near.group, event)
  const { start, end } = viewRange.value
  const first = Math.ceil(start / HOUR) * HOUR
  const last = Math.floor(end / HOUR) * HOUR
  if (first > last) return null
  const rounded = Math.round((start + (x / plotWidth) * (end - start)) / HOUR) * HOUR
  return hourPoint(Math.min(last, Math.max(first, rounded)), yAt(event))
}
function onPointerMove(event) {
  if (event.pointerType === 'touch' || event.target.closest('[data-evidence-point]') || !event.target.closest('.fault-plot, .sev-event-track')) return
  const point = pointAtPointer(event)
  if (point) preview(point)
  else deferClose()
}
function onPlotClick(event) {
  pin(pointAtPointer(event), stage.value)
}
function setInitialHour() {
  if (current.value || !viewRange.value) return
  const at = Math.ceil(viewRange.value.start / HOUR) * HOUR
  if (at <= viewRange.value.end) preview(hourPoint(at))
}
function stepHour(step) {
  dismissedPoint = ''
  if (!current.value) { setInitialHour(); return }
  const at = Math.floor(current.value.at / HOUR) * HOUR + step * HOUR
  if (at >= viewRange.value.start && at <= viewRange.value.end) preview(hourPoint(at))
}
function pinCurrentHour() {
  if (!current.value) { dismissedPoint = ''; setInitialHour() }
  pin(current.value, stage.value)
}
function dismiss(event) {
  if (previewImageUrl.value) {
    previewImageUrl.value = ''
    event?.stopPropagation?.()
    return
  }
  if (!current.value) return
  dismissedPoint = pointKey(current.value)
  closeEvidence(pinned.value)
  event.stopPropagation()
}
function dismissHoverOutside(event) {
  if (event.key !== 'Escape') return
  if (current.value && !pinned.value && !surface.value?.contains(event.target)) dismiss(event)
}
function measure() {
  const element = viewport.value
  if (!element?.clientWidth || !element.clientHeight) return
  width.value = element.clientWidth
  availableHeight.value = element.clientHeight
  eventBandHeight.value = eventBand.value?.offsetHeight || 0
}
onMounted(() => {
  observer = new ResizeObserver(measure)
  observer.observe(viewport.value)
  if (eventBand.value) observer.observe(eventBand.value)
  document.addEventListener('keydown', dismissHoverOutside)
  clockTimer = setInterval(() => { clock.value = Date.now() }, 60000)
  measure()
})
watch([showPeers, showRest, weatherChoice, showEvents, zoomChoice], clearPreview, { deep: true })
watch([range, window], clearPreview)
watch(() => props.event?.event_id, () => {
  clearVideoImages()
  previewImageUrl.value = ''
})
watch([current, pinned], () => {
  if (!pinned.value || !current.value) return
  popupEvents.value.forEach(node => {
    if (node.kind === 'video' && node.imageAvailable) loadVideoImage(node)
  })
})
onBeforeUnmount(() => {
  document.removeEventListener('keydown', dismissHoverOutside)
  clearInterval(clockTimer)
  observer?.disconnect()
  cancelClose()
  clearVideoImages()
})
</script>

<style scoped>
button.is-marked { outline: 3px solid #d97706; outline-offset: 2px; }
.sev-timeline {
  position: relative;
  display: flex;
  flex: 1 1 0%;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  border: 1px solid var(--border-2, #e3eaf2);
  border-radius: var(--radius-md, 8px);
  background: var(--bg-container, #fff);
  color: var(--text-1, #24354a);
}
.sev-tools, .sev-footnote { display: flex; flex-wrap: wrap; align-items: center; flex: none; gap: 8px 14px; padding: 8px 12px; }
.sev-tools { justify-content: space-between; border-bottom: 1px solid var(--border-2); }
.sev-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.sev-controls button {
  min-height: 28px;
  border: 1px solid var(--border-2, #d7e1ed);
  border-radius: 5px;
  padding: 3px 8px;
  background: var(--bg-container, #fff);
  color: var(--text-2, #41546b);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.sev-controls button[aria-pressed='true'] { color: #215d9b; border-color: #85afd7; background: #edf5ff; }
.sev-narrative-hint { color: var(--text-3); font-size: 11px; }
.sev-scroll-shell { position: relative; min-height: 0; flex: 1 1 0%; }
.sev-scroll { height: 100%; overflow: auto; scrollbar-gutter: stable; }
.sev-stage { position: relative; min-height: 100%; }
.sev-stage:focus-visible { outline: 2px solid #256da9; outline-offset: -3px; }
.sev-events { position: relative; min-height: 48px; padding-block: 5px 9px; }
.sev-event-legend { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-height: 18px; padding-bottom: 5px; color: var(--text-3); font-size: 11px; }
.sev-event-legend button { border: 0; padding: 0; background: none; color: #285d94; font: inherit; cursor: pointer; }
.sev-event-legend button:hover { text-decoration: underline; }
.sev-event-tail { display: flex; flex: 1 1 auto; flex-wrap: wrap; align-items: center; justify-content: center; gap: 2px 8px; min-width: 0; }
.sev-event-legend .sev-tail-event {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0 6px;
  border: 1px solid #bad0e7;
  border-radius: 10px;
  color: #2c649c;
  background: #f0f6fe;
  line-height: 16px;
}
.sev-event-legend .sev-tail-event time { color: var(--text-3); font: 10px var(--font-mono, monospace); }
.sev-event-legend .sev-tail-event:hover, .sev-event-legend .sev-tail-event.is-active, .sev-event-legend .sev-tail-event:focus-visible {
  border-color: currentColor;
  box-shadow: 0 0 0 2px #d8e8f9;
  text-decoration: none;
}
/* 轨道的高度和轴线位置由 trackStyle 给：标记上下错行后，轴线落在居中的那一行 */
.sev-event-track { position: relative; height: 20px; }
.sev-event-track::before { content: ''; position: absolute; inset: var(--axis, 9px) 0 auto; height: 1px; background: #d6e1ed; }
.sev-event {
  position: absolute;
  inset-block-start: var(--row, 0px);
  z-index: 1;
  display: inline-grid;
  grid-auto-flow: column;
  place-items: center;
  align-items: center;
  box-sizing: border-box;
  min-width: 22px;
  min-height: 20px;
  padding: 0 4px;
  transform: translateX(-50%);
  border: 1px solid #bad0e7;
  border-radius: 12px;
  color: #2c649c;
  background: #f0f6fe;
  font: 600 10px var(--font-mono, monospace);
  cursor: pointer;
}
.sev-timeline :deep(.sev-event-icon) { width: 15px; height: 15px; flex: none; vertical-align: -2px; }
/* 错开到轴线上下的标记用细线连回轴线，看得出它属于哪个时刻；细线画在自己的标记和靠内各层标记之下 */
.sev-event.is-above::before, .sev-event.is-below::before { content: ''; position: absolute; left: 50%; width: 1px; background: #c9d7e6; z-index: -1; }
.sev-event.is-above::before { inset-block-end: 100%; height: var(--stem, 11px); }
.sev-event.is-below::before { inset-block-start: 100%; height: var(--stem, 13px); }
.sev-events .sev-event-legend { flex-wrap: wrap; max-height: 84px; overflow: auto; font-size: 12px; }
.sev-node-legend strong { color: var(--text-1); }
.sev-event-legend .sev-node-legend-item { white-space: normal; overflow-wrap: anywhere; text-align: left; }
.sev-node-legend-item time { font-variant-numeric: tabular-nums; font-weight: 600; }
.sev-popup-event strong .sev-event-icon { vertical-align: -2px; margin-right: 4px; }
.sev-event-count { margin-left: 2px; font-size: 10px; }
/* 节点类型配色：图标即类型 */
.sev-event[data-kind="onset"] { color: #b03a2e; border-color: #e7b6ad; background: #fdf1ee; }
.sev-event[data-kind="clue"] { color: #ad6800; border-color: #ecd3a0; background: #fff8e8; }
.sev-event[data-kind="recovered"] { color: #0c7668; border-color: #a9d8cf; background: #ecf7f4; }
.sev-event[data-kind="judgment"] { color: #2c649c; border-color: #bad0e7; background: #f0f6fe; }
.sev-event[data-kind="acquisition"] { color: #875509; border-color: #ecd3a0; background: #fff8e8; }
.sev-event[data-kind="instrument"] { color: #aa6a1e; border-color: #e8cda1; background: #fdf6ea; }
.sev-event[data-kind="qc-fail"] { color: #aa3730; border-color: #e7b6ad; background: #fff1ee; }
.sev-event[data-kind="qc"] { color: #0c7668; border-color: #a9d8cf; background: #ecf7f4; }
.sev-event[data-kind="compliance"] { color: #725bb5; border-color: #cfc3ea; background: #f4f0fc; }
.sev-event[data-kind="door"] { color: #4b6478; border-color: #c3d0dc; background: #f0f4f8; }
.sev-event[data-kind="video"] { color: #6b3fa0; border-color: #d3c1ea; background: #f7f2fd; }
.sev-event[data-kind="dispatch"], .sev-event[data-kind="platform"] { color: #2c649c; border-color: #a9c6e3; background: #eef6ff; }
.sev-event[data-kind="feedback"] { color: #aa6a1e; border-color: #e8cda1; background: #fdf6ea; }
.sev-event[data-kind="closed"] { color: #4b6478; border-color: #c3d0dc; background: #f0f4f8; }
.sev-node-legend { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; }
.sev-node-legend-item { display: inline-flex; align-items: center; gap: 3px; color: var(--text-3); white-space: nowrap; }
.sev-node-legend-item .sev-event-icon { width: 11px; height: 11px; }
.sev-event.is-fail { color: #aa3730; border-color: #e7b6ad; background: #fff1ee; }
.sev-event:hover, .sev-event.is-active, .sev-event:focus-visible { border-color: currentColor; box-shadow: 0 0 0 2px #d8e8f9; }
.sev-no-event { position: absolute; left: 64px; top: 26px; background: var(--bg-container); padding: 0 5px; font-size: 11px; color: var(--text-3); pointer-events: none; }
.sev-no-range { padding: 18px; color: var(--text-3); }
.sev-outside-events { max-height: 110px; margin: 5px 0 0; padding: 4px 0 4px 16px; overflow: auto; font-size: 12px; }
.sev-outside-events time, .sev-outside-events small { color: var(--text-3); }
.sev-popup {
  position: absolute;
  z-index: 5;
  box-sizing: border-box;
  max-height: calc(100% - 10px);
  overflow: auto;
  padding: 9px 11px;
  border: 1px solid #c8d7e8;
  border-radius: 8px;
  background: var(--bg-container, #fff);
  box-shadow: 0 6px 20px #1e3d6024;
  font-size: 12px;
}
.sev-popup-heading { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.sev-popup-heading strong { color: var(--text-1); font-size: 13px; }
.sev-close { display: grid; place-items: center; min-width: 26px; height: 26px; padding: 0; border: 0; border-radius: 4px; background: transparent; color: var(--text-2); font: 18px/1 sans-serif; cursor: pointer; }
.sev-close:hover { background: var(--bg-muted); }
.sev-popup-event { margin: 5px 0 0; overflow-wrap: anywhere; }
.sev-popup-event small { margin-left: 5px; color: var(--text-3); }
.sev-popup-note { display: block; margin: 4px 0; color: var(--text-2); white-space: pre-wrap; overflow-wrap: anywhere; }
.sev-clue-group > summary { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; cursor: pointer; list-style: none; color: var(--text-2); }
.sev-clue-group > summary::-webkit-details-marker { display: none; }
.sev-clue-arrow { flex: none; color: var(--text-3); font-size: 10px; transition: transform 0.12s; }
.sev-clue-group[open] > summary .sev-clue-arrow { transform: rotate(90deg); }
.sev-clue-group > summary strong { color: var(--text-1); }
.sev-clue-count { color: var(--text-3); font-size: 11px; }
.sev-clue-hint { margin-left: auto; color: var(--text-3); font-size: 11px; }
.sev-clue-group .when-open { display: none; }
.sev-clue-group[open] .when-open { display: inline; }
.sev-clue-group[open] .when-closed { display: none; }
.sev-clue-member { margin: 5px 0 0 4px; padding-left: 9px; border-left: 2px solid #f0dcb8; }
.sev-clue-member > small { margin-left: 5px; color: var(--text-3); }
.sev-video-evidence { margin: 6px 0 4px; }
.sev-video-evidence img { display: block; max-width: 100%; max-height: 220px; border: 1px solid var(--border-2); border-radius: 6px; background: #0e1726; object-fit: contain; cursor: zoom-in; }
.sev-image-preview { position: fixed; inset: 0; z-index: 60; display: flex; align-items: center; justify-content: center; background: rgba(0, 0, 0, 0.6); }
.sev-image-preview img { max-width: 90vw; max-height: 90vh; border-radius: 8px; box-shadow: 0 8px 24px rgba(31, 42, 68, 0.16); }
.sev-image-close { position: fixed; top: 24px; right: 32px; border: 0; background: transparent; color: #fff; cursor: pointer; font-size: 32px; line-height: 1; }
.sev-popup-ai { margin: 4px 0 0; color: var(--text-2); }
.sev-popup-ai.is-full { white-space: pre-wrap; overflow-wrap: anywhere; }
.sev-ai-tag { display: inline-block; margin-right: 6px; padding: 1px 5px; border-radius: 3px; background: #e8f1fb; color: #2b5f9e; font-size: 10px; vertical-align: 1px; }
.sev-popup-hint { color: var(--text-3); }
.sev-readings { margin: 6px 0 0; padding-top: 3px; border-top: 1px solid var(--border-2); }
.sev-readings > div { display: flex; justify-content: space-between; align-items: baseline; gap: 6px; margin: 2px 0; }
.sev-readings dt small { margin-left: 4px; color: var(--text-3); font-variant-numeric: tabular-nums; }
.sev-readings dd { margin: 0; font-variant-numeric: tabular-nums; }
.sev-footnote { padding-block: 5px; color: var(--text-3); font-size: 11px; border-top: 1px solid var(--border-2); }
</style>

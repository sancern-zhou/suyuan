<template>
  <section ref="surface" class="sev-timeline" aria-label="事件脉络" @keydown.esc="dismiss">
    <div class="sev-tools">
      <div class="sev-controls" aria-label="证据对照" role="group">
        <button v-if="hasPeers" type="button" :aria-pressed="showPeers" @click="peersChoice = !showPeers">{{ peerRelation }}</button>
        <button v-if="restTracks.length" type="button" :aria-pressed="showRest" @click="showRest = !showRest">其余指标</button>
        <!-- 气象按组合开关（与同区对比同款按钮），默认都显示 -->
        <button
          v-for="group in weatherGroups"
          :key="group.id"
          type="button"
          :aria-pressed="weatherChoice[group.id] !== false"
          @click="weatherChoice[group.id] = weatherChoice[group.id] === false"
        >{{ group.label }}</button>
        <!-- 关键节点的内容浮窗默认摊开；关掉只留标记，事件带回到一束标记的高度 -->
        <button type="button" :aria-pressed="showCallouts" @click="showCallouts = !showCallouts">内容浮窗</button>
      </div>
      <span v-if="narrative.structured === false" class="sev-narrative-hint">本轮研判未包含「事件脉络」解读，研判内容见下方完整意见</span>
    </div>

    <!-- 完整意见：原「协作」条位置直接展示一段话研判意见（同原「完整意见」弹窗口径），
         不再点开弹窗；协作逻辑（智能体定位命令、回执、节点高亮）保留在 useTimelineCollaboration，
         只是协作条 UI 不再渲染——跟随/接管与草稿带入入口随之移除（工单工作台不受影响） -->
    <div class="sev-opinion" aria-label="完整意见">
      <strong class="sev-opinion-title">完整意见</strong>
      <MarkdownRenderer v-if="opinionText" class="sev-opinion-body" :content="opinionText" :streaming="false" />
      <p v-else class="sev-opinion-empty">本轮研判没有留下完整意见。</p>
    </div>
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
            <div v-if="nodeLegend.length" class="sev-type-legend" role="group" aria-label="节点图例">
              <button
                v-for="item in nodeLegend"
                :key="item.kind"
                type="button"
                class="sev-type-legend-item"
                :class="{ 'is-hidden': !isNodeKindVisible(item.kind) }"
                :aria-pressed="isNodeKindVisible(item.kind)"
                :aria-label="`${item.label}：${isNodeKindVisible(item.kind) ? '显示中，点击隐藏' : '已隐藏，点击显示'}`"
                @click="toggleNodeKind(item.kind)"
              >
                <NodeIcon :icon="item.icon" :kind="item.kind"/>
                {{ item.label }}
              </button>
            </div>
            <div class="sev-event-legend">
              <span v-if="keyEvents.length" class="sev-node-legend" aria-label="其他关键节点">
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
              <!-- 关键节点的内容浮窗：连线从标记外沿连到浮窗近端，画在最先、被浮窗和标记盖住 -->
              <svg v-if="callouts.list.length" class="sev-callout-lines" :viewBox="`0 0 ${plotWidth} ${callouts.height}`" aria-hidden="true" focusable="false">
                <template v-for="item in callouts.list" :key="item.id">
                  <line :x1="item.fromX" :x2="item.toX" :y1="item.fromY" :y2="item.toY" />
                  <circle :cx="item.toX" :cy="item.toY" r="2.5" />
                </template>
              </svg>
              <button
                v-for="item in callouts.list"
                v-measure-callout
                :data-callout-id="item.id"
                :key="item.id"
                type="button"
                class="sev-callout"
                :class="[`is-${item.side}`, { 'is-inline-time': item.inlineTime }]"
                :style="{ left: `${item.left}px`, top: `${item.top}px`, width: `${item.width}px` }"
                :data-kind="item.kind"
                :aria-label="calloutLabel(item)"
                @click.stop="pinCallout(item, $event)"
              >
                <strong>
                  <NodeIcon :icon="iconOf(item.lead).icon" :kind="item.kind"/>
                  <span class="sev-callout-title">{{ item.title }}</span>
                  <span v-if="item.count > 1" class="sev-callout-count">×{{ item.count }}</span>
                  <time v-if="item.inlineTime" class="sev-callout-time">{{ fmtDayClock(item.at) }}</time>
                </strong>
                <time v-if="!item.inlineTime" class="sev-callout-time">{{ fmtDayClock(item.at) }}</time>
                <p v-if="item.text" :class="{ 'sev-callout-result': item.kind === 'judgment' }">{{ item.text }}</p>
              </button>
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
                :style="{ left: `${ratioOf(group.at) * 100}%`, '--row': rowOf(group), '--stem': stemOf(group.row) }"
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
          <!-- 成串的安防抓拍折成一组：展开后才逐条加载图片，一次最多 24 张 -->
          <details
            v-else-if="item.kind === 'videoGroup'"
            class="sev-popup-event sev-clue-group sev-video-group"
            :open="groupOpen(item.key)"
            @toggle="onGroupToggle(item.key, $event)"
          >
            <summary :aria-label="`安防告警 ${item.nodes.length} 条抓拍，展开逐条查看`">
              <span class="sev-clue-arrow" aria-hidden="true">▸</span>
              <NodeIcon icon="video" kind="video"/>
              <strong>安防告警</strong>
              <span class="sev-clue-count">×{{ item.nodes.length }}</span>
              <small class="sev-clue-hint"><span class="when-closed">展开抓拍</span><span class="when-open">收起</span></small>
            </summary>
            <div v-for="node in item.nodes" :key="node.id" class="sev-clue-member">
              <strong>{{ node.title }}</strong>
              <small v-if="node.at !== current.at">{{ fmtDayClock(node.at) }}</small>
              <div v-if="node.imageAvailable" class="sev-video-evidence">
                <img v-if="videoImageUrlOf(node)" :src="videoImageUrlOf(node)" :alt="node.title || '安防告警抓拍图片'"
                  @click="previewImageUrl = videoImageUrlOf(node)" />
                <span v-else-if="videoImageFailed(node)" class="sev-popup-note">抓拍图片不可用</span>
                <span v-else-if="videoWantedNode(node)" class="sev-popup-note">抓拍图片加载中…</span>
                <span v-else-if="videoImagePending[node.id]" class="sev-popup-note">抓拍图片加载中…</span>
                <button v-else type="button" @click="loadVideoImage(node)">加载这张抓拍</button>
              </div>
              <span v-else class="sev-popup-note">该告警无抓拍图片</span>
              <p v-if="nodeDetail(node) && nodeDetail(node) !== node.title" class="sev-popup-note">{{ nodeDetail(node) }}</p>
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
            <!-- 质控记录：固定后可点开质控详情（执行步骤、结果项、曲线、日志），与工单审核工作台同一面板 -->
            <button v-if="pinned && item.node.kind === 'qc' && item.node.taskId" type="button" class="sev-text-button" aria-haspopup="dialog" @click="openQc(item.node, $event)">查看质控详情</button>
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
    <!-- 质控详情留在当前工作台：与工单审核同款的大弹窗（执行步骤、结果项、曲线、日志），点开才现查 -->
    <Teleport to="body">
      <div
        v-if="qcDialog"
        class="sev-detail-overlay"
        @click.self="closeQc()"
        @keydown.esc.stop.prevent="closeQc()"
        @keydown.tab="trapQcFocus"
      >
        <section
          ref="qcRoot"
          class="sev-detail-dialog"
          role="dialog"
          aria-modal="true"
          :aria-labelledby="qcTitleId"
          tabindex="-1"
        >
          <header class="sev-detail-heading">
            <div>
              <strong :id="qcTitleId">{{ qcDialog.title }}</strong>
              <small v-if="qcDialog.subtitle">{{ qcDialog.subtitle }}</small>
            </div>
            <button ref="qcClose" type="button" class="sev-close" aria-label="关闭质控详情" @click="closeQc()">×</button>
          </header>
          <div class="sev-detail-body">
            <p v-if="qcDialog.status === 'loading'" class="sev-detail-empty" role="status">正在读取质控详情…</p>
            <template v-else-if="qcDialog.detail">
              <!-- 本地详情按日同步，当天的新任务只拿得到任务概要：照常渲染，说明缺的是哪一部分 -->
              <p v-if="qcDialog.status === 'pending'" class="sev-detail-note" role="status">{{ qcDialog.message }}</p>
              <QcTaskDetailPanel :data="{ data: { qc_task_detail: qcDialog.detail } }" />
            </template>
            <p v-else class="sev-detail-empty" role="status">{{ qcDialog.message || '暂无可展示的质控详情。' }}</p>
          </div>
        </section>
      </div>
    </Teleport>
  </section>
</template>

<script setup>
import { authFetch } from '@/auth/http'
import { useTimelineCollaboration } from './jiangsuTimelineCollaboration.js'
import { useCalloutHeights } from './jiangsuCalloutHeights.js'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import MarkdownRenderer from '@/components/MarkdownRenderer.vue'
import JiangsuFaultReviewPlot from './JiangsuFaultReviewPlot.vue'
import { jiangsuOpinionGroups } from './jiangsuJudgmentPresentation.js'
import { TimelineNodeIcon as NodeIcon } from './jiangsuTimelineNodeIcon.js'
import { faultWeatherTracks, layoutCallouts, MARKER_ROW } from './jiangsuFaultReviewTimeline.js'
import { fmtClock, fmtDayClock, fmtDuration, fmtSpanFull, toTime } from './jiangsuWorkOrderTimeline.js'
import { getJiangsuSmartEventQcTaskDetail } from '@/services/jiangsuSmartEventsApi.js'
import QcTaskDetailPanel from '../visualization/QcTaskDetailPanel.vue'
import {
  buildSmartEventNodes,
  foldPopupNodes,
  smartEventCallouts,
  smartEventChainEvents,
  smartEventEvidenceWindow,
  smartEventLegend,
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
let videoGeneration = 0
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
// 完整意见：与原「完整意见」弹窗同口径（review 意见优先，回退研判正文），随版本 key 重建时重算
const opinionText = computed(() => {
  const opinion = jiangsuOpinionGroups(props.review, {
    structured: props.event?.ai_structured_judgment,
    finalResponse: props.event?.ai_judgment?.final_response || '',
  })
  return opinion.comment || opinion.summary || ''
})
// 节点图例开关：默认全部选中；取消选中时该类型节点从时间轴（标记、浮窗、标题行与窗口外清单）隐藏，图例项保留可再选。
const hiddenNodeKinds = ref(new Set())
const isNodeKindVisible = kind => !hiddenNodeKinds.value.has(kind)
const visibleEvents = computed(() => events.value.filter(node => isNodeKindVisible(smartEventNodeIcon(node).kind)))
const nodeLegend = computed(() => smartEventLegend(events.value.filter(node => node.core)))
const toggleNodeKind = kind => {
  const next = new Set(hiddenNodeKinds.value)
  if (next.has(kind)) next.delete(kind)
  else next.add(kind)
  hiddenNodeKinds.value = next
  closeEvidence()
}
const range = computed(() => smartEventReviewRange(props.event, props.evidencePackage, events.value, clock.value))
const window = computed(() => smartEventEvidenceWindow(props.event, props.evidencePackage))
const targets = computed(() => smartEventTargetCodes(props.event, props.evidencePackage))
// 同区没有其他省控站时证据包回退取同市最近站，对比曲线的叫法随 comparison_scope 走
const peerRelation = computed(() =>
  /same_city/.test(String(props.evidencePackage?.sources?.comparison?.comparison_scope || '')) ? '同市对比' : '同区对比')
const tracks = computed(() => smartEventTracks({
  hourlyRecords: hourlyRecords.value, comparisonRecords: comparisonRecords.value,
  range: range.value, window: window.value, targets: targets.value, siteCode: props.event?.site_id,
  peerRelation: peerRelation.value,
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
// 节点图标：单色线性 SVG（currentColor 描边），形状随节点类型取自 SMART_EVENT_ICON_PATHS，
// 颜色随 data-kind 配色走（图例、节点、浮窗共用同一套形状）；组件与工单时间线共用（NodeIcon 由共享模块导入）
const rowHeight = computed(() => {
  const rows = Math.max(visibleTracks.value.length, 1)
  return Math.max(rows > 4 ? 84 : 100, Math.floor((availableHeight.value - eventBandHeight.value - 58) / rows))
})
const ratioOf = at => Math.min(1, Math.max(0, (at - viewRange.value.start) / (viewRange.value.end - viewRange.value.start)))
const isOutside = node => !range.value || node.at < range.value.start || node.at > range.value.end
// 事件时段外的核心节点：时间轴画不到，列在事件带标题行里；「更多事件」清单不再重复列它们
const tailEvents = computed(() => visibleEvents.value.filter(node => node.core && (node.kind !== 'clue' || node.trigger) && isOutside(node)))
const outsideEvents = computed(() => visibleEvents.value.filter(node => !node.core && isOutside(node)))
const hasMoreEvents = computed(() => visibleEvents.value.some(node => !node.core))
// 事件带只画当前视野内的核心节点；其余节点由「更多事件」控制。
// 挨近的节点先并成簇，簇里的关键节点（异常开始、数据恢复、安防告警、门禁、派单等）再摊开成独立标记、
// 上下错行（轴线上方是系统与数据，下方是人在现场与处置），不点开就能逐个看到；线索类留成簇标记。
// 关键节点的文字/图片再各挂一个内容浮窗在标记带外侧，连线连到自己的标记（见 smartEventCallouts）
const NO_MARKERS = Object.freeze({ list: [], above: 0, below: 0 })
// 首帧宽度还没量出来时不出标记与浮窗（否则会按 1px 宽排版、连线的 viewBox 还会是负数）
const plotWidth = computed(() => Math.max(0, width.value - LEFT - rightPad.value))
const eventMarkers = computed(() => range.value && plotWidth.value > 0
  ? smartEventMarkers(visibleEvents.value.filter(node => (node.core || showEvents.value) && !isOutside(node)), viewRange.value, plotWidth.value)
  : NO_MARKERS)
const NO_CALLOUTS = Object.freeze({ list: [], above: 0, below: 0, axisTop: 0, height: 20, dropped: [] })
// 内容浮窗默认摊开；关掉时只按标记带排高度（layoutCallouts 不给浮窗就是这个结果）
const { heights, vMeasureCallout } = useCalloutHeights()
const showCallouts = ref(true)
const callouts = computed(() => {
  const markers = eventMarkers.value
  if (!markers.list.length) return NO_CALLOUTS
  const bare = { range: viewRange.value, width: plotWidth.value, aboveRows: markers.above, belowRows: markers.below }
  return showCallouts.value ? smartEventCallouts(markers, viewRange.value, plotWidth.value, narrative.value, heights) : layoutCallouts([], bare)
})
// 浮窗展开时，标题行只留触发线索和因空间不足未出浮窗的关键节点；仪器/数采类不再逐条平铺
const keyEvents = computed(() => {
  const core = visibleEvents.value.filter(node => node.core && (node.kind !== 'clue' || node.trigger) && !isOutside(node))
  if (!showCallouts.value) return core
  const dropped = new Set(callouts.value.dropped)
  return core.filter(node => node.trigger || dropped.has(node.id))
})
// 轨道的高度和轴线位置由浮窗布局给：标记以轴线那一行为中心上下错行，浮窗排在标记带的外侧
const trackStyle = computed(() => ({
  '--axis': `${callouts.value.axisTop + 9}px`,
  height: `${callouts.value.height}px`,
}))
// 标记按离轴线的行数落位；离开轴线的标记用细线连回轴线：长度的两个常数是轴线在行内的位置（9px）和标记自身的高度（20px）
const rowOf = group => `${callouts.value.axisTop + group.row * MARKER_ROW}px`
const stemOf = row => (row < 0 ? `${-row * MARKER_ROW - 11}px` : `${row * MARKER_ROW - 9}px`)
const calloutLabel = item => [
  fmtDayClock(item.at), item.title, item.text, item.count > 1 ? `共 ${item.count} 条` : '', '查看详情',
].filter(Boolean).join(' ')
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
// 固定看全文时同类告警、成串的安防抓拍折叠成组；悬停保持单条摘要
const popupItems = computed(() => (pinned.value
  ? foldPopupNodes(popupEvents.value)
  : popupEvents.value.map(node => ({ kind: 'node', key: node.id, node }))))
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
  // 推送告警：点开固定弹窗先给摘要行（群名 · 送达 · 合并数），随后是推送正文全文
  if (node.kind === 'alarm_push') return [node.summary, node.content].filter(Boolean).join('\n')
  if (node.kind === 'app_order') return [node.summary, node.who, node.orderContent].filter(Boolean).join(' · ')
  if (node.kind === 'order_form' || node.kind === 'order_review') return [node.summary, node.who, node.changeDevice ? `更换设备 ${node.changeDevice}` : ''].filter(Boolean).join(' · ')
  if (node.kind === 'operation') return node.action === 'dispatch_order' ? '' : [node.summary, node.who].filter(Boolean).join(' · ')
  return ''
}
const videoImageUrlOf = node => videoImages.value[node.id] || ''
const videoImageFailed = node => Boolean(videoImageErrors.value[node.id])
async function loadVideoImage(node) {
  const eventId = props.event?.event_id
  if (!node || node.kind !== 'video' || !eventId || node.alarmId === undefined || node.alarmId === null) return
  if (videoImages.value[node.id] || videoImagePending.value[node.id] || videoImageErrors.value[node.id]) return
  const generation = videoGeneration
  videoImagePending.value = { ...videoImagePending.value, [node.id]: true }
  try {
    const query = new URLSearchParams({ alarm_id: String(node.alarmId) })
    const response = await authFetch(`/api/jiangsu/smart-events/${encodeURIComponent(eventId)}/video-image?${query.toString()}`)
    if (!response.ok) throw new Error(`image ${response.status}`)
    const blob = await response.blob()
    if (generation !== videoGeneration || eventId !== props.event?.event_id) return
    const url = URL.createObjectURL(blob)
    videoObjectUrls.push(url)
    videoImages.value = { ...videoImages.value, [node.id]: url }
  } catch {
    if (generation === videoGeneration) videoImageErrors.value = { ...videoImageErrors.value, [node.id]: true }
  } finally {
    if (generation === videoGeneration) videoImagePending.value = { ...videoImagePending.value, [node.id]: false }
  }
}
function clearVideoImages() {
  videoGeneration += 1
  videoObjectUrls.forEach(url => {
    try { URL.revokeObjectURL(url) } catch { /* ignore */ }
  })
  videoObjectUrls = []
  videoImages.value = {}
  videoImageErrors.value = {}
  videoImagePending.value = {}
}
// 抓拍图片按需加载：浮窗只取每串的首条；固定弹窗里成组的抓拍展开后才逐条加载，一次最多 VIDEO_IMAGE_LIMIT 张
const VIDEO_IMAGE_LIMIT = 24
// 从浮窗点开成串的记录时，弹窗里的组一律展开，不用再点一次
const ALL_GROUPS = '*'
const openGroups = ref({})
const groupOpen = key => Boolean(openGroups.value[key] ?? openGroups.value[ALL_GROUPS])
const onGroupToggle = (key, event) => {
  openGroups.value = { ...openGroups.value, [key]: event.target.open }
}
const videoWanted = computed(() => {
  const ids = new Set()
  if (!pinned.value || !current.value) return ids
  for (const item of popupItems.value) {
    if (item.kind === 'videoGroup') {
      if (groupOpen(item.key)) item.nodes.slice(0, VIDEO_IMAGE_LIMIT).forEach(node => ids.add(node.id))
    } else if (item.node?.kind === 'video') ids.add(item.node.id)
  }
  return ids
})
const videoWantedNode = node => videoWanted.value.has(node.id)
const popupVideoNodes = computed(() => (current.value
  ? popupItems.value.flatMap(item => item.nodes || [item.node]).filter(node => node.kind === 'video')
  : []))
watch(videoWanted, ids => {
  popupVideoNodes.value.forEach(node => {
    if (node.imageAvailable && ids.has(node.id)) loadVideoImage(node)
  })
}, { immediate: true })
const allReadings = computed(() => {
  const point = current.value
  if (!point) return []
  const at = Math.floor(point.at / HOUR) * HOUR
  if (at < range.value.start || at > range.value.end) return []
  const readingOf = (track, id = track.id, label = track.label) => ({
    id, label: track.relation ? `${label} · ${track.relation.replace('对比', '')}` : label, unit: track.unit, at,
    value: track.readAt?.get(at) ?? null,
  })
  return visibleTracks.value.flatMap(track => [readingOf(track), ...(track.companions || []).map(peer => readingOf(peer))])
})
// 点开固定后只看节点的事件内容，不再列节点时刻的浓度/风速/温湿压读数；悬停时仍给前两项速览
const readings = computed(() => (pinned.value ? [] : allReadings.value.slice(0, 2)))
const popupStyle = computed(() => {
  const point = current.value
  const blockWidth = Math.max(1, Math.min(pinned.value ? 336 : 234, width.value - 24))
  // 点开固定的弹窗跟着容器开：横向贴容器右侧（放不下贴左侧），纵向与容器顶对齐并夹在可视区内；
  // 悬停预览与图上取点没有（也不该有）容器定位，沿用“事件带下方”的旧定位，不遮挡节点
  const box = pinned.value ? point.box : null
  const fallbackX = point.box ? point.box.right : LEFT + ratioOf(point.at) * Math.max(0, width.value - LEFT - rightPad.value)
  const nearRight = box ? box.right + 8 : fallbackX + 8
  const nearLeft = box ? box.left - 8 : (point.box ? point.box.left : fallbackX) - 8 - blockWidth
  const left = nearRight + blockWidth + 8 <= width.value - 4 ? nearRight : nearLeft
  const legacyTop = Math.min(Math.max(4, availableHeight.value - 130),
    Math.max(eventBandHeight.value + 4, Math.max(6, Math.min(point.y - 22, availableHeight.value - 152))))
  const top = box
    ? Math.max(6, Math.min(box.top, Math.max(6, availableHeight.value - 240)))
    : legacyTop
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
  openGroups.value = point.openGroups || {}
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
// 质控详情弹窗：点开才现查（接口只认事件证据里出现过的任务）；换事件或关闭后晚到的响应一律丢弃
const qcDialog = ref(null)
const qcRoot = ref(null)
const qcClose = ref(null)
const qcTitleId = `sev-qc-${useId()}`
let qcTrigger = null
let qcBodyOverflow = ''
let qcGeneration = 0
async function openQc(node, event) {
  const eventId = props.event?.event_id
  if (!node?.taskId || !eventId) return
  const generation = ++qcGeneration
  qcTrigger = event?.currentTarget || document.activeElement
  if (!qcDialog.value) qcBodyOverflow = document.body.style.overflow
  qcDialog.value = {
    title: '质控详情',
    subtitle: [node.title, fmtDayClock(node.at), node.resultText].filter(Boolean).join(' · '),
    status: 'loading', detail: null, message: '',
  }
  document.body.style.overflow = 'hidden'
  nextTick(() => qcClose.value?.focus({ preventScroll: true }))
  try {
    const payload = await getJiangsuSmartEventQcTaskDetail(eventId, node.taskId)
    if (generation !== qcGeneration) return
    const detail = payload?.detail || null
    qcDialog.value = {
      ...qcDialog.value,
      status: !detail ? 'failed' : payload?.status === 'pending_sync' ? 'pending' : 'success',
      detail,
      message: payload?.message || (!detail ? '暂无可展示的质控详情。' : ''),
    }
  } catch (error) {
    if (generation !== qcGeneration) return
    qcDialog.value = { ...qcDialog.value, status: 'failed', detail: null, message: error?.message || '质控详情读取失败，请稍后重试。' }
  }
}
function closeQc() {
  if (!qcDialog.value) return
  qcGeneration += 1
  const lastTrigger = qcTrigger
  qcTrigger = null
  qcDialog.value = null
  document.body.style.overflow = qcBodyOverflow
  nextTick(() => lastTrigger?.isConnected && lastTrigger.focus({ preventScroll: true }))
}
function trapQcFocus(event) {
  const root = qcRoot.value
  if (!root) return
  const focusable = [...root.querySelectorAll('button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])')]
    .filter(element => element.getClientRects().length > 0)
  if (!focusable.length) {
    event.preventDefault()
    root.focus()
    return
  }
  const first = focusable[0]
  const last = focusable[focusable.length - 1]
  const active = document.activeElement
  if (event.shiftKey && (active === first || !root.contains(active))) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && (active === last || !root.contains(active))) {
    event.preventDefault()
    first.focus()
  }
}
// 容器相对弹窗定位原点（外壳）的位置：弹窗跟着点开的容器开在旁边
function shellBox(el) {
  if (!el?.getBoundingClientRect || !shell.value) return null
  const rect = el.getBoundingClientRect()
  const origin = shell.value.getBoundingClientRect()
  return {
    left: rect.left - origin.left, right: rect.right - origin.left,
    top: rect.top - origin.top, bottom: rect.bottom - origin.top,
  }
}
const groupPoint = (group, event) => ({ at: group.at, lead: group.lead, nodes: group.nodes, groupId: group.id, y: yAt(event), box: shellBox(event?.currentTarget) })
const tailPoint = (node, event) => {
  const point = groupPoint(tailGroup(node), event)
  const chip = event?.currentTarget
  if (chip && shell.value) point.box = shellBox(chip)
  return point
}
const previewGroup = (group, event) => preview(groupPoint(group, event))
const pinGroup = (group, event) => pin(groupPoint(group, event), event.currentTarget)
// 点内容浮窗固定它那一条：看全文与成串记录的全部明细；弹窗跟着浮窗容器开
const pinCallout = (item, event) => pin({
  at: item.at, lead: item.lead, nodes: item.nodes, groupId: item.id, y: yAt(event),
  box: shellBox(event.currentTarget),
  openGroups: item.count > 1 ? { [ALL_GROUPS]: true } : {},
}, event.currentTarget)
const previewTail = (node, event) => preview(tailPoint(node, event))
const pinTail = (node, event) => {
  if (!isOutside(node) && (node.at < viewRange.value.start || node.at > viewRange.value.end)) zoomChoice.value = null
  pin(tailPoint(node, event), event.currentTarget)
}

const hourPoint = (at, y = 76) => ({ at, nodes: visibleEvents.value.filter(node => node.at === at), y })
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
  if (near) return { ...groupPoint(near.group, null), y: yAt(event) }
  const { start, end } = viewRange.value
  const first = Math.ceil(start / HOUR) * HOUR
  const last = Math.floor(end / HOUR) * HOUR
  if (first > last) return null
  const rounded = Math.round((start + (x / plotWidth) * (end - start)) / HOUR) * HOUR
  return hourPoint(Math.min(last, Math.max(first, rounded)), yAt(event))
}
function onPointerMove(event) {
  if (event.pointerType === 'touch' || event.target.closest('[data-evidence-point], .sev-callout') || !event.target.closest('.fault-plot, .sev-event-track')) return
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
  closeEvidence()
  closeQc()
  clearVideoImages()
  previewImageUrl.value = ''
  hiddenNodeKinds.value = new Set()
}, { flush: 'sync' })
onBeforeUnmount(() => {
  document.removeEventListener('keydown', dismissHoverOutside)
  clearInterval(clockTimer)
  observer?.disconnect()
  cancelClose()
  clearVideoImages()
  if (qcDialog.value) document.body.style.overflow = qcBodyOverflow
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
/* 完整意见：固定高度条（原协作条位置），超出区域内滚动，不挤压下方曲线滚动区 */
.sev-opinion {
  flex: none;
  max-height: 180px;
  overflow: auto;
  padding: 7px 12px 9px;
  border-bottom: 1px solid var(--border-2);
  background: #f7fafd;
}
.sev-opinion-title { display: block; margin-bottom: 3px; color: var(--text-3, #7d8ea3); font-size: 11px; font-weight: 600; }
.sev-opinion-body { color: var(--text-1); font-size: 12px; line-height: 18px; overflow-wrap: anywhere; }
.sev-opinion-body :deep(p) { margin: 0 0 6px; }
.sev-opinion-body :deep(p:last-child) { margin-bottom: 0; }
.sev-opinion-empty { margin: 0; color: var(--text-3); font-size: 12px; }
.sev-scroll-shell { position: relative; min-height: 0; flex: 1 1 0%; }
.sev-scroll { height: 100%; overflow: auto; scrollbar-gutter: stable; }
.sev-stage { position: relative; min-height: 100%; }
.sev-stage:focus-visible { outline: 2px solid #256da9; outline-offset: -3px; }
.sev-events { position: relative; min-height: 48px; padding-block: 5px 9px; }
.sev-type-legend { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; padding-bottom: 4px; color: var(--text-3); font-size: 11px; }
.sev-type-legend-item { display: inline-flex; align-items: center; gap: 3px; padding: 0; border: 0; background: none; color: inherit; font: inherit; white-space: nowrap; cursor: pointer; }
.sev-type-legend-item .sev-event-icon { width: 11px; height: 11px; }
.sev-type-legend-item:hover { color: var(--text-1); }
.sev-type-legend-item:focus-visible { outline: 2px solid #256da9; outline-offset: 1px; border-radius: 2px; }
.sev-type-legend-item.is-hidden { opacity: .42; text-decoration: line-through; }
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
/* 轨道的高度和轴线位置由 trackStyle 给：标记以轴线那一行为中心上下错行，内容浮窗排在标记带外侧 */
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
  border: 1px solid var(--tone-border, #bad0e7);
  border-radius: 12px;
  color: var(--tone, #2c649c);
  background: var(--tone-bg, #f0f6fe);
  font: 600 10px var(--font-mono, monospace);
  cursor: pointer;
}
.sev-timeline :deep(.sev-event-icon) { width: 15px; height: 15px; flex: none; vertical-align: -2px; }
/* 错开到轴线上下的标记用细线连回轴线，看得出它属于哪个时刻；细线从标记朝轴线的一面伸出，
   画在自己的标记和靠内各层标记之下 */
.sev-event.is-above::before, .sev-event.is-below::before { content: ''; position: absolute; left: 50%; width: 1px; background: #c9d7e6; z-index: -1; pointer-events: none; }
.sev-event:not(.is-above):not(.is-below) { z-index: 3; }
.sev-event.is-above::before { inset-block-start: 100%; height: var(--stem, 11px); }
.sev-event.is-below::before { inset-block-end: 100%; height: var(--stem, 13px); }
/* 卡片按内容自然撑高，类型色保留在图标上。 */
.sev-callout-lines { position: absolute; inset: 0; width: 100%; height: 100%; overflow: visible; pointer-events: none; }
 .sev-callout-lines line { fill: none; stroke: #9db4cc; stroke-width: 1; stroke-linejoin: round; }
.sev-callout-lines circle { fill: var(--bg-container, #fff); stroke: #9db4cc; }
.sev-callout {
  position: absolute;
  z-index: 2;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 5px 6px 5px 8px;
  overflow: hidden;
  border: 1px solid #d5e0ec;
  border-radius: 6px;
  background: var(--bg-container, #fff);
  box-shadow: 0 1px 4px #1e3d6014;
  color: var(--tone, var(--text-2, #41546b));
  font: inherit;
  font-size: 12px;
  line-height: 16px;
  text-align: left;
  cursor: pointer;
}
.sev-callout > strong { display: flex; flex: none; align-items: center; gap: 4px; min-width: 0; white-space: normal; }
.sev-callout.is-inline-time > strong { flex-wrap: nowrap; }
.sev-callout > strong .sev-event-icon { width: 13px; height: 13px; flex: none; }
.sev-callout-title { flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere; color: var(--text-1); }
.sev-callout.is-inline-time .sev-callout-title { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sev-callout-count { flex: none; font-weight: 600; }
.sev-callout > p {
  margin: 0;
  color: var(--text-2);
  white-space: normal;
  overflow-wrap: anywhere;
}
.sev-callout > p.sev-callout-result { color: var(--tone, var(--text-1)); font-weight: 600; }
.sev-callout-time { display: block; margin-top: 2px; color: var(--text-3); font-size: 11px; font-variant-numeric: tabular-nums; }
.sev-callout.is-inline-time .sev-callout-time { flex: none; margin-top: 0; white-space: nowrap; }
.sev-callout:hover, .sev-callout:focus-visible { border-color: currentColor; box-shadow: 0 0 0 2px #d8e8f9; }
.sev-events .sev-event-legend { flex-wrap: wrap; max-height: 84px; overflow: auto; font-size: 12px; }
.sev-node-legend strong { color: var(--text-1); }
.sev-event-legend .sev-node-legend-item { white-space: normal; overflow-wrap: anywhere; text-align: left; }
.sev-node-legend-item time { font-variant-numeric: tabular-nums; font-weight: 600; }
.sev-popup-event strong .sev-event-icon { vertical-align: -2px; margin-right: 4px; }
.sev-event-count { margin-left: 2px; font-size: 10px; }
/* 节点类型配色：图标即类型。类型色记在自定义属性上，标记（整枚上色）与内容浮窗（图标）共用 */
:is(.sev-event, .sev-callout)[data-kind="onset"] { --tone: #b03a2e; --tone-border: #e7b6ad; --tone-bg: #fdf1ee; }
:is(.sev-event, .sev-callout)[data-kind="clue"] { --tone: #ad6800; --tone-border: #ecd3a0; --tone-bg: #fff8e8; }
:is(.sev-event, .sev-callout)[data-kind="recovered"] { --tone: #0c7668; --tone-border: #a9d8cf; --tone-bg: #ecf7f4; }
:is(.sev-event, .sev-callout)[data-kind="judgment"] { --tone: #2c649c; --tone-border: #bad0e7; --tone-bg: #f0f6fe; }
:is(.sev-event, .sev-callout)[data-kind="acquisition"] { --tone: #875509; --tone-border: #ecd3a0; --tone-bg: #fff8e8; }
:is(.sev-event, .sev-callout)[data-kind="instrument"] { --tone: #aa6a1e; --tone-border: #e8cda1; --tone-bg: #fdf6ea; }
:is(.sev-event, .sev-callout)[data-kind="qc-fail"] { --tone: #aa3730; --tone-border: #e7b6ad; --tone-bg: #fff1ee; }
:is(.sev-event, .sev-callout)[data-kind="qc"] { --tone: #0c7668; --tone-border: #a9d8cf; --tone-bg: #ecf7f4; }
:is(.sev-event, .sev-callout)[data-kind="compliance"] { --tone: #725bb5; --tone-border: #cfc3ea; --tone-bg: #f4f0fc; }
:is(.sev-event, .sev-callout)[data-kind="door"] { --tone: #4b6478; --tone-border: #c3d0dc; --tone-bg: #f0f4f8; }
:is(.sev-event, .sev-callout)[data-kind="video"] { --tone: #6b3fa0; --tone-border: #d3c1ea; --tone-bg: #f7f2fd; }
:is(.sev-event, .sev-callout)[data-kind="dispatch"], :is(.sev-event, .sev-callout)[data-kind="platform"] { --tone: #2c649c; --tone-border: #a9c6e3; --tone-bg: #eef6ff; }
:is(.sev-event, .sev-callout)[data-kind="feedback"] { --tone: #aa6a1e; --tone-border: #e8cda1; --tone-bg: #fdf6ea; }
:is(.sev-event, .sev-callout)[data-kind="closed"] { --tone: #4b6478; --tone-border: #c3d0dc; --tone-bg: #f0f4f8; }
:is(.sev-event, .sev-callout)[data-kind="push"] { --tone: #2c649c; --tone-border: #a9c6e3; --tone-bg: #eef6ff; }
:is(.sev-event, .sev-callout)[data-kind="order"] { --tone: #0c7668; --tone-border: #a9d8cf; --tone-bg: #ecf7f4; }
:is(.sev-event, .sev-callout)[data-kind="submit"] { --tone: #417348; --tone-border: #b9d4bd; --tone-bg: #eef6ef; }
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
.sev-popup .sev-text-button { display: block; margin: 4px 0 0; padding: 0; border: 0; background: none; color: #285d94; font: inherit; cursor: pointer; }
.sev-popup .sev-text-button:hover { text-decoration: underline; }
/* 质控详情弹窗与工单审核时间线同款（fault-detail-*）：面板最小宽 720px，窄屏下正文区横向滚动 */
.sev-detail-overlay {
  position: fixed;
  inset: 0;
  z-index: 10000;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(15, 35, 59, .46);
}
.sev-detail-dialog {
  display: flex;
  flex-direction: column;
  box-sizing: border-box;
  width: min(1080px, 100%);
  max-width: 100%;
  max-height: calc(100vh - 48px);
  overflow: hidden;
  border: 1px solid #c8d7e8;
  border-radius: 10px;
  background: var(--bg-container, #fff);
  box-shadow: 0 20px 60px rgba(15, 35, 59, .28);
  color: var(--text-1, #24354a);
}
.sev-detail-heading {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 13px 18px;
  border-bottom: 1px solid var(--border-2, #e3eaf2);
}
.sev-detail-heading > div { display: grid; gap: 4px; min-width: 0; }
.sev-detail-heading strong { color: var(--text-1); font-size: 16px; }
.sev-detail-heading small { color: var(--text-3); font-size: 12px; overflow-wrap: anywhere; }
.sev-detail-body { min-height: 0; padding: 16px 18px 18px; overflow: auto; }
.sev-detail-empty { margin: 0; padding: 48px 12px; color: var(--text-3); text-align: center; }
.sev-detail-note { margin: 0 0 12px; padding: 8px 12px; border-radius: 6px; background: #fff7e6; color: #956217; font-size: 13px; }
@media (max-width: 680px) {
  .sev-detail-overlay { padding: 8px; }
  .sev-detail-dialog { max-height: calc(100vh - 16px); }
  .sev-detail-heading { padding: 10px 12px; }
  .sev-detail-body { padding: 12px; }
}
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

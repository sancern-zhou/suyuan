<template>
  <section ref="surface" class="fault-timeline" aria-label="事件脉络" @keydown.esc="dismiss">
    <!-- 关键理由：原「协作」条位置直接展示 AI 研判关键理由（同智能事件右栏的完整意见条），
         不再点开弹窗；协作逻辑（智能体定位命令、同轮回执、节点高亮）保留在 useTimelineCollaboration，
         只是协作条 UI 不再渲染——跟随/接管与草稿带入入口随之移除（队列里的通过/不通过不受影响） -->
    <div class="fault-reason" aria-label="AI 研判关键理由">
      <strong class="fault-reason-title">关键理由</strong>
      <MarkdownRenderer v-if="judgmentReason" class="fault-reason-body" :content="judgmentReason" :streaming="false" />
      <p v-else class="fault-reason-empty">本轮研判没有留下关键理由。</p>
    </div>
    <div class="fault-tools">
      <div class="fault-controls" aria-label="证据对照" role="group">
        <button v-if="hasPeers" type="button" :aria-pressed="showPeers" @click="peersChoice = !showPeers">同站互证</button>
        <button v-if="band" type="button" :aria-pressed="showBand" :title="band.label" @click="bandChoice = !showBand">同域对照</button>
        <!-- 气象按组合开关（与同站互证/同域对照同款按钮），默认都显示 -->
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
    </div>

    <div class="fault-scroll-shell" ref="shell">
      <div ref="viewport" class="fault-scroll" @scroll="clearPreview">
        <div
          v-if="range"
          ref="stage"
          class="fault-stage"
          tabindex="0"
          aria-label="时序图，方向键查看小时值，回车固定证据"
          @pointermove="onPointerMove"
          @pointerleave="deferClose"
          :aria-describedby="current && !current.groupId && !current.interval && !pinned ? tooltipId : undefined"
          @keydown.left.self.prevent="stepHour(-1)"
          @keydown.right.self.prevent="stepHour(1)"
          @keydown.enter.self.prevent="pinCurrentHour"
          @focus.self="setInitialHour"
          @blur.self="deferClose"
        >
          <div ref="eventBand" class="fault-events" :style="{ paddingInline: `${LEFT}px ${rightPad}px` }">
            <div class="fault-event-legend">
              <!-- 节点图例：不同节点不同图标与颜色，不点开也能认出类型；点击图例切换该类型节点显示/隐藏，默认全部选中 -->
              <span class="fault-node-legend" aria-label="节点图例" role="group">
                <button
                  v-for="item in nodeLegend"
                  :key="item.kind"
                  type="button"
                  class="fault-node-legend-item"
                  :class="{ 'is-hidden': !kindVisible(item.kind) }"
                  :aria-pressed="kindVisible(item.kind)"
                  :aria-label="`${item.short}：${kindVisible(item.kind) ? '显示中，点击隐藏' : '已隐藏，点击显示'}`"
                  @click="toggleNodeKind(item.kind)"
                >
                  <NodeIcon :icon="item.icon" :kind="item.kind" icon-class="fault-event-icon"/>{{ item.short }}
                </button>
              </span>
              <!-- 取证窗口外的主干流转节点（复核、办结多发生在窗口之后）：时间轴画不到，列在标题行里，
                   悬停与固定和带上的节点一样带 AI 解读 -->
              <span v-if="tailEvents.length" class="fault-event-tail" aria-label="取证窗口外的流转节点">
                <span>窗口外</span>
                <button
                  v-for="node in tailEvents"
                  :key="node.id"
                  type="button"
                  data-evidence-point
                  class="fault-tail-event"
                  :class="{ 'is-marked': collab?.marked([node]), 'is-active': current?.groupId === `tail:${node.id}` }"
                  :aria-label="tailLabel(node)"
                  :aria-describedby="current?.groupId === `tail:${node.id}` && !pinned ? tooltipId : undefined"
                  @pointerenter="previewTail(node, $event)"
                  @pointerleave="deferClose"
                  @focus="previewTail(node, $event)"
                  @blur="deferClose"
                  @click.stop="pinTail(node, $event)"
                >
                  <NodeIcon :icon="iconOf(node).icon" :kind="iconOf(node).kind" icon-class="fault-event-icon"/>{{ displayTitle(node) }} <time>{{ fmtDayClock(node.at) }}</time>
                </button>
              </span>
              <button v-if="hasMoreEvents" type="button" :aria-expanded="showEvents" @click="showEvents = !showEvents">
                {{ showEvents ? '收起其他事件' : '更多事件' }}
              </button>
            </div>
            <div class="fault-event-track" :style="trackStyle" @click="onPlotClick">
              <!-- 关键节点的内容浮窗：连线从标记外沿连到浮窗近端，画在最先、被浮窗和标记盖住 -->
              <svg v-if="callouts.list.length" class="fault-callout-lines" :viewBox="`0 0 ${plotWidth} ${callouts.height}`" aria-hidden="true" focusable="false">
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
                class="fault-callout"
                :class="`is-${item.side}`"
                :style="{ left: `${item.left}px`, top: `${item.top}px`, width: `${item.width}px` }"
                :data-kind="item.kind"
                :aria-label="calloutLabel(item)"
                @click.stop="pinCallout(item, $event)"
              >
                <strong>
                  <NodeIcon :icon="iconOf(item.lead).icon" :kind="item.kind" icon-class="fault-event-icon"/>
                  <span class="fault-callout-title">{{ item.title }}</span>
                  <span v-if="item.count > 1" class="fault-callout-count">×{{ item.count }}</span>
                </strong>
                <time class="fault-callout-time">{{ fmtDayClock(item.at) }}</time>
                <p v-if="item.text">{{ item.text }}</p>
              </button>
              <button
                v-for="group in eventMarkers.list"
                :key="group.id"
                type="button"
                data-evidence-point
                class="fault-event"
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
                :aria-describedby="current?.groupId === group.id && !pinned ? tooltipId : undefined"
                @pointerenter="previewGroup(group, $event)"
                @pointerleave="deferClose"
                @focus="previewGroup(group, $event)"
                @blur="deferClose"
                @click.stop="pinGroup(group, $event)"
              >
                <template v-if="group.nodes.length > 1">
                  <NodeIcon :icon="iconOf(group.lead).icon" :kind="iconOf(group.lead).kind" icon-class="fault-event-icon"/><span class="fault-event-count">{{ group.nodes.length }}</span>
                </template>
                <NodeIcon v-else :icon="iconOf(group.lead).icon" :kind="iconOf(group.lead).kind" icon-class="fault-event-icon"/>
              </button>
            </div>
            <div v-if="!eventMarkers.list.length" class="fault-no-event">当前视野内暂无带时间的事件</div>
            <ul v-if="showEvents && outsideEvents.length" class="fault-outside-events" aria-label="取证窗口外的事件">
              <li v-for="node in outsideEvents" :key="node.id"><time>{{ fmtDayClock(node.at) }}</time> {{ node.title }} <small>窗口外</small></li>
            </ul>
          </div>

          <div @click="onPlotClick">
          <JiangsuFaultReviewPlot
            :tracks="visibleTracks"
            :range="range"
            :view="viewRange"
            :window="evidenceWindow"
            :row-height="rowHeight"
              :width="width"
            :left="LEFT"
            :right="rightPad"
              :cursor-time="cursorTime"
              :empty-text="emptyText"
              :current-interval="current?.interval?.id"
              :tooltip-id="!pinned ? tooltipId : ''"
              @preview-interval="previewInterval"
              @pin-interval="pinInterval"
              @leave="deferClose"
              @view-change="onViewChange"
            />
          </div>
        </div>
        <p v-else class="fault-no-range">暂无可定位到时序图的取证时间。</p>
      </div>

      <div
        v-if="current"
        :id="tooltipId"
        ref="popup"
        class="fault-popup"
        :style="popupStyle"
        :role="pinned ? 'dialog' : 'tooltip'"
        :aria-label="pinned ? '时序证据' : undefined"
        @pointerenter="cancelClose"
        @pointerleave="deferClose"
      >
        <header class="fault-popup-heading">
          <strong>{{ popupTime }}</strong>
          <button v-if="pinned" ref="closePoint" type="button" class="fault-close" aria-label="关闭时序证据" @click="closeEvidence(true)">×</button>
        </header>
        <template v-if="current.interval">
          <p class="fault-popup-event"><strong>{{ current.interval.pollutant }} {{ current.interval.label }}</strong><small>{{ current.interval.sourceLabel }}</small></p>
          <p v-if="pinned && current.interval.basis" class="fault-popup-note">{{ current.interval.basis }}</p>
          <p v-if="pinned && current.interval.boundarySources.length" class="fault-popup-note">边界来源 · {{ current.interval.boundarySources.join('、') }}</p>
          <p v-if="pinned && current.interval.reasonableness" class="fault-popup-note">
            区间{{ current.interval.reasonableness }}<template v-if="current.interval.reasonablenessBasis"> · {{ current.interval.reasonablenessBasis }}</template>
          </p>
        </template>
        <template v-else>
          <template v-for="item in popupItems" :key="item.key">
            <!-- 成串的安防抓拍折成一组：展开后才逐条加载图片，一次最多 24 张 -->
            <details
              v-if="item.kind === 'videoGroup'"
              class="fault-popup-event fault-video-group"
              :open="groupOpen(item.key)"
              @toggle="onGroupToggle(item.key, $event)"
            >
              <summary :aria-label="`安防告警 ${item.nodes.length} 条抓拍，展开逐条查看`">
                <span class="fault-group-arrow" aria-hidden="true">▸</span>
                  <NodeIcon icon="video" kind="video" icon-class="fault-event-icon"/>
                <strong>安防告警</strong>
                <span class="fault-group-count">×{{ item.nodes.length }}</span>
                <small class="fault-group-hint"><span class="when-closed">展开抓拍</span><span class="when-open">收起</span></small>
              </summary>
              <div v-for="node in item.nodes" :key="node.id" class="fault-group-member">
                <strong>{{ displayTitle(node) }}</strong>
                <small v-if="node.at !== current.at">{{ fmtDayClock(node.at) }}</small>
                <div v-if="node.imageAvailable" class="fault-video-evidence">
                  <img v-if="videoImageUrlOf(node)" :src="videoImageUrlOf(node)" :alt="node.title || '安防告警抓拍图片'"
                    @click="previewImageUrl = videoImageUrlOf(node)" />
                  <span v-else-if="videoImageFailed(node)" class="fault-popup-note">抓拍图片不可用</span>
                  <span v-else-if="videoWantedNode(node)" class="fault-popup-note">抓拍图片加载中…</span>
                  <span v-else-if="videoImagePending[node.id]" class="fault-popup-note">抓拍图片加载中…</span>
                  <button v-else type="button" class="fault-text-button" @click="loadVideoImage(node)">加载这张抓拍</button>
                </div>
                <span v-else class="fault-popup-note">该告警无抓拍图片</span>
                <p v-if="nodeDetail(node)" class="fault-popup-note">{{ nodeDetail(node) }}</p>
              </div>
            </details>
            <div v-else class="fault-popup-event">
              <strong><NodeIcon :icon="iconOf(item.node).icon" :kind="iconOf(item.node).kind" icon-class="fault-event-icon"/> {{ displayTitle(item.node) }}<template v-if="item.node.resultText"> · {{ item.node.resultText }}</template></strong>
              <small v-if="pinned && item.node.at !== current.at">{{ fmtDayClock(item.node.at) }}</small>
              <!-- AI 梳理挂到节点的解读：悬停给摘要，固定看全文 -->
              <p v-if="narrative[item.node.id]" class="fault-popup-ai" :class="{ 'is-full': pinned }">
                <span class="fault-ai-tag">AI 解读</span>{{ pinned ? narrative[item.node.id].text : narrativeBrief(item.node.id) }}
              </p>
              <p v-if="pinned && item.node.remark" class="fault-popup-note">{{ item.node.remark }}</p>
              <p v-if="pinned && nodeDetail(item.node)" class="fault-popup-note">{{ nodeDetail(item.node) }}</p>
              <div v-if="pinned && item.node.kind === 'video'" class="fault-video-evidence">
                <img v-if="videoImageUrlOf(item.node)" :src="videoImageUrlOf(item.node)" :alt="item.node.title || '安防告警抓拍图片'"
                  @click="previewImageUrl = videoImageUrlOf(item.node)" />
                <span v-else-if="videoImageFailed(item.node)" class="fault-popup-note">抓拍图片不可用</span>
                <span v-else-if="videoWantedNode(item.node)" class="fault-popup-note">抓拍图片加载中…</span>
                <span v-else-if="item.node.imageAvailable" class="fault-popup-note">抓拍图片未加载</span>
                <span v-else class="fault-popup-note">该告警无抓拍图片</span>
              </div>
              <button v-if="pinned && item.node.kind === 'qc'" type="button" class="fault-text-button" aria-haspopup="dialog" @click="openQc(item.node, $event)">查看质控详情</button>
            </div>
          </template>
          <small v-if="!pinned && current.nodes.length > popupEvents.length" class="fault-popup-hint">另有 {{ current.nodes.length - popupEvents.length }} 条事件，点击查看</small>
        </template>
        <dl v-if="readings.length" class="fault-readings">
          <div v-for="item in readings" :key="item.id">
            <dt>{{ item.label }} <small>{{ fmtClock(item.at) }}</small></dt>
            <dd>{{ item.value === null ? (item.covered ? '缺测' : '未取证') : `${item.value} ${item.unit}` }}</dd>
          </div>
          <small v-if="!pinned && allReadings.length > readings.length" class="fault-popup-hint">另有 {{ allReadings.length - readings.length }} 项小时值</small>
        </dl>
        <template v-if="pinned">
          <button v-if="minuteEvidence?.series.length" type="button" class="fault-text-button" aria-haspopup="dialog" @click="openMinute($event)">
            查看 5 分钟原始曲线
          </button>
        </template>
      </div>
    </div>

    <!-- 图表下方的图例与「AI 建议保留…」提示已删：剔除区间由行首结论与图上色条表达，
         保留类指标不再单独提示（曲线仍在「其他证据」里可查） -->
    <div v-if="skippedTracks.length || pendingImpacts.length || humanDecisionError" class="fault-footnote">
      <div class="fault-footnote-notes">
        <span v-if="skippedTracks.length" class="fault-skipped" :title="`${skippedTracks.map(track => track.code).join('、')}：窗口内无小时数据`">无小时数据 {{ skippedTracks.map(track => track.code).join('、') }}</span>
        <button v-if="pendingImpacts.length" type="button" class="fault-text-button fault-impact-note" @click="showImpactNote">{{ pendingImpacts.length }} 项区间待查</button>
        <span v-if="humanDecisionError" class="fault-impact-note" role="status">{{ humanDecisionError }}</span>
      </div>
    </div>
    <div v-if="impactNoteOpen" class="fault-impact-popover" role="dialog" aria-label="待核数据区间">
      <header class="fault-popup-heading">
        <strong>待核数据区间</strong>
        <button ref="closeImpact" type="button" class="fault-close" aria-label="关闭待核数据区间" @click="hideImpactNote">×</button>
      </header>
      <p v-for="item in pendingImpacts" :key="item.id">
        {{ item.sourceLabel }} · {{ item.pollutant || '污染物待核' }} · {{ item.label }}
        <small>{{ item.timeText || '起止时间待核' }}</small>
        <small v-if="!item.stationMatches">其他站点 · {{ item.station }}</small>
        <small v-else-if="item.granularity !== 'hour'">非小时处置</small>
        <small v-else-if="item.plot">取证窗口外</small>
      </p>
    </div>

    <!-- 节点详情留在当前工作台：完整图表在大弹窗中展示，不展开小浮层，也不切换其他证据页。 -->
    <Teleport to="body">
      <div
        v-if="detailDialog"
        class="fault-detail-overlay"
        @click.self="closeDetail()"
        @keydown.esc.stop.prevent="closeDetail()"
        @keydown.tab="trapDetailFocus"
      >
        <section
          ref="detailRoot"
          class="fault-detail-dialog"
          :class="`is-${detailDialog.kind}`"
          role="dialog"
          aria-modal="true"
          :aria-labelledby="detailTitleId"
          tabindex="-1"
        >
          <header class="fault-detail-heading">
            <div>
              <strong :id="detailTitleId">{{ detailDialog.title }}</strong>
              <small v-if="detailDialog.subtitle">{{ detailDialog.subtitle }}</small>
            </div>
            <button ref="detailClose" type="button" class="fault-close" aria-label="关闭详情" @click="closeDetail()">×</button>
          </header>
          <div class="fault-detail-body">
            <ReviewTimeSeriesChart
              v-if="detailDialog.kind === 'minute'"
              :title="detailDialog.evidence.series[0]?.name || '5 分钟原始曲线'"
              :series="detailDialog.evidence.series"
              :initial-window="[detailDialog.evidence.focus.start, detailDialog.evidence.focus.end]"
              :unit="detailDialog.evidence.unit"
              :source-label="detailDialog.evidence.sourceLabel"
              granularity="5min"
              :height="360"
            />
            <QcTaskDetailPanel
              v-else-if="detailDialog.kind === 'qc' && detailDialog.detail"
              :data="{ data: { qc_task_detail: detailDialog.detail } }"
            />
            <p v-else class="fault-detail-empty">暂无可展示的质控详情。</p>
          </div>
        </section>
      </div>
    </Teleport>
    <div v-if="previewImageUrl" class="fault-image-preview" role="dialog" aria-modal="true" aria-label="抓拍图片预览"
      @click.self="previewImageUrl = ''">
      <button type="button" class="fault-image-close" aria-label="关闭图片预览" @click="previewImageUrl = ''">×</button>
      <img :src="previewImageUrl" alt="安防告警抓拍图片放大预览" />
    </div>
  </section>
</template>

<script setup>
import { authFetch } from '@/auth/http'
import { useTimelineCollaboration } from './jiangsuTimelineCollaboration.js'
import { useCalloutHeights } from './jiangsuCalloutHeights.js'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import MarkdownRenderer from '@/components/MarkdownRenderer.vue'
import JiangsuFaultReviewPlot from './JiangsuFaultReviewPlot.vue'
import { TimelineNodeIcon as NodeIcon } from './jiangsuTimelineNodeIcon.js'
import ReviewTimeSeriesChart from '../visualization/ReviewTimeSeriesChart.vue'
import QcTaskDetailPanel from '../visualization/QcTaskDetailPanel.vue'
import { buildFiveMinuteSeries, supportsFiveMinutePollutant } from '../visualization/reviewFiveMinuteData.js'
import { buildTimelineNodes, fmtClock, fmtDayClock, fmtSpanFull, nodeFocus, toTime } from './jiangsuWorkOrderTimeline.js'
import {
  faultBandSeries, faultDisplayTitle, faultEventCallouts, faultEventMarkers, faultFocusWindow, faultHourAt,
  faultHourTracks, faultLayout, faultPopupItems, faultPollutant,
  FAULT_NODE_LEGEND, faultNodeIcon, faultReviewEvents, faultReviewImpacts, faultReviewRange, faultVisibleTracks, faultWeatherTracks,
  layoutCallouts, MARKER_ROW,
} from './jiangsuFaultReviewTimeline.js'

const props = defineProps({
  entry: { type: Object, required: true },
  index: { type: Object, required: true },
  workOrder: { type: Object, required: true },
  stationHour: { type: Object, required: true },
  hourStatus: { type: String, default: '' },
  minuteData: { type: Object, required: true },
  qcTasks: { type: Array, required: true },
  alarms: { type: Array, default: () => [] },
  bandData: { type: Object, default: null },
  weather: { type: Object, default: null },
  doorData: { type: Object, default: null },
  videoData: { type: Object, default: null },
  humanDecision: { type: Object, default: null },
  humanDecisionError: { type: String, default: '' },
  // AI 研判关键理由（key_reason → comment → summary，面板算好传入）：顶部关键理由区常驻展示
  judgmentReason: { type: String, default: '' },
  // AI 梳理按节点挂载（面板由 faultNarrativeByNode 算好）：nodeId → { title, text }
  narrative: { type: Object, default: () => ({}) },
  // 事件脉络里工单记录没有的节点（故障开始、运维填报开始…），面板按 LLM 给定的时刻合成，并入事件带
  chainNodes: { type: Array, default: () => [] },
})
const LEFT = 53
const RIGHT = 18
const HOUR = 3600000
const tooltipId = `fault-evidence-${useId()}`
const detailTitleId = `fault-detail-${useId()}`
const surface = ref(null)
const shell = ref(null)
const viewport = ref(null)
const stage = ref(null)
const eventBand = ref(null)
const popup = ref(null)
const closePoint = ref(null)
const closeImpact = ref(null)
const detailRoot = ref(null)
const detailClose = ref(null)
const detailDialog = ref(null)
const width = ref(0)
const availableHeight = ref(0)
const eventBandHeight = ref(0)
// 互证曲线与同域对照：只有一个指标待核时默认都显示（并在同一张图里）；多个指标时默认收起、按需展开。
// choice 记录用户的点选，null 表示还没点过、取默认
const peersChoice = ref(null)
const bandChoice = ref(null)
const showEvents = ref(false)
const impactNoteOpen = ref(false)
const current = ref(null)
const pinned = ref(false)
const previewImageUrl = ref('')
const videoImages = ref({})
const videoImageErrors = ref({})
const videoImagePending = ref({})
let videoObjectUrls = []
let videoGeneration = 0
let observer
let closeTimer
let trigger
let impactTrigger
let detailTrigger
let detailBodyOverflow = ''
let suppressFocus = false
let dismissedPoint = ''
const pointKey = point => point ? (point.interval?.id || point.groupId || `hour:${point.at}`) : ''

const impacts = computed(() => faultReviewImpacts({
  ai: props.index.judgment?.data_impact || [],
  humanDecision: props.humanDecision,
  stationCodes: [props.entry.site_id, props.index.station?.station_id, props.index.station?.station_code],
}))
const events = computed(() => {
  const base = faultReviewEvents(buildTimelineNodes({
    workOrder: props.workOrder, qcTasks: props.qcTasks,
  }), props.workOrder, props.alarms, { door: props.doorData, video: props.videoData })
  // 模型给了独立的「运维填报结束」节点时，故障处理流转记录不再当节点显示：它的时刻是补录/提交
  // 时间，不是填报发生的时刻（填报开始与结束已由脉络节点表达）。结束时刻挂回记录上（同刻）
  // 时记录仍保留，否则运维填报结束的解读会跟着丢失
  const separateFixEnd = props.chainNodes.some(node => node.id.startsWith('chain:fix_end:'))
  const merged = separateFixEnd
    ? base.map(node => (iconOf(node).kind === 'fix' ? { ...node, core: false } : node))
    : base
  return [...merged, ...props.chainNodes].sort((left, right) => left.at - right.at)
})
// 节点图例开关：默认全部选中；取消选中时该类型节点从时间轴（标记、浮窗、标题行与窗口外清单）隐藏，图例项保留可再选。
const hiddenNodeKinds = ref(new Set())
const iconOf = faultNodeIcon
const kindVisible = kind => !hiddenNodeKinds.value.has(kind)
const visibleEvents = computed(() => events.value.filter(node => kindVisible(iconOf(node).kind)))
const toggleNodeKind = kind => {
  const next = new Set(hiddenNodeKinds.value)
  if (next.has(kind)) next.delete(kind)
  else next.add(kind)
  hiddenNodeKinds.value = next
  closeEvidence()
}
const evidenceWindow = computed(() => {
  const start = toTime(props.entry.window_start)
  const end = toTime(props.entry.window_end)
  return start !== null && end !== null && end >= start ? { start, end } : null
})
const range = computed(() => faultReviewRange(props.entry, events.value, props.stationHour, impacts.value))
// 时间滑条的可见视野：用户拖过就用用户的；未拖过时默认聚焦「故障开始 → 数据恢复」
//（chainNodes 到位前 focus 为 null，先显示全程，到位后自动聚焦），没有这两个节点则全程
const zoomChoice = ref(null)
const focusWindow = computed(() => faultFocusWindow(props.chainNodes, range.value, events.value))
const viewRange = computed(() => zoomChoice.value || focusWindow.value || range.value)
const collab = useTimelineCollaboration({ events, range, viewRange, zoomChoice, showEvents })
const onViewChange = view => {
  // 图表初始化/重绘也会发 dataZoom：与当前视野相同的回写不算用户缩放，
  // 否则 zoomChoice 被初始值占住，chainNodes 到位后的默认聚焦就失效了
  const current = viewRange.value
  if (current && Math.abs(view.start - current.start) < 1000 && Math.abs(view.end - current.end) < 1000) return
  zoomChoice.value = { start: view.start, end: view.end }
  collab?.human(null)
}
const tracks = computed(() => range.value ? faultHourTracks({
  data: props.stationHour, entry: props.entry, impacts: impacts.value, range: range.value,
}) : [])
const mainTracks = computed(() => faultVisibleTracks(tracks.value))
const peers = computed(() => tracks.value.filter(track => track.supporting))
const hasPeers = computed(() => peers.value.length > 0)
const band = computed(() => range.value ? faultBandSeries(props.bandData || {}, tracks.value[0], range.value) : null)
const weatherGroups = computed(() => range.value && props.weather ? faultWeatherTracks(props.weather, range.value) : [])
// 气象组合的开关：默认都显示（与同站互证/同域对照的按钮同款）
const weatherChoice = ref({})
const weatherTracks = computed(() => weatherGroups.value.filter(group => weatherChoice.value[group.id] !== false))
const single = computed(() => mainTracks.value.visible.length === 1)
const showPeers = computed(() => peersChoice.value ?? single.value)
const showBand = computed(() => bandChoice.value ?? single.value)
const visibleTracks = computed(() => [...faultLayout(mainTracks.value.visible, peers.value, band.value, { peers: showPeers.value, band: showBand.value }),
  ...weatherTracks.value])
// 有行并进了单位不同的互证曲线（如 CO 与 PM2.5）时，图组件会给它配右侧纵轴：
// 所有行一起多留右边距，横轴、事件带与区间标记仍然上下对齐
const rightPad = computed(() => RIGHT + (visibleTracks.value.some(track => (track.companions || []).some(peer => !peer.arrow && !peer.shareAxis && peer.unit !== track.unit)) ? 30 : 0))
const skippedTracks = computed(() => mainTracks.value.skipped)
// AI 给了"保留/缺失无需剔除"但默认不出行的指标：留一句说明，曲线在「其他证据」里可查
const pendingImpacts = computed(() => impacts.value.filter(item => (item.exclusion || item.uncertain)
  && !visibleTracks.value.some(track => track.intervals.some(interval => interval.id === item.id))))
const isOutside = node => node.at < range.value.start || node.at > range.value.end
// 取证窗口外的主干流转节点：真实工单的运维单位复核多发生在取证窗口（2~3 天）之后，时间轴画不到，
// 但它们是脉络的一环，列在事件带标题行里；「更多事件」的窗口外清单不再重复列它们
const tailEvents = computed(() => range.value ? visibleEvents.value.filter(node => node.core && node.kind === 'process' && isOutside(node)) : [])
const tailIds = computed(() => new Set(tailEvents.value.map(node => node.id)))
const hasMoreEvents = computed(() => range.value && visibleEvents.value.some(node => (!node.core || isOutside(node)) && !tailIds.value.has(node.id)))
// 事件带只画当前视野内的事件：随时间滑条缩放，取证窗口外的核心流转节点仍由 tail 标签承担。
// 挨近的节点先并成簇，簇里的关键节点（故障开始、数据恢复、安防告警、门禁、工单流转）再摊开成独立标记、
// 上下错行（轴线上方是数据与线索，下方是人在现场与处置），不点开就能逐个看到；质控/告警留成簇标记。
// 关键节点的文字/图片再各挂一个内容浮窗在标记带外侧，连线连到自己的标记（见 faultEventCallouts）
const NO_MARKERS = Object.freeze({ list: [], above: 0, below: 0 })
// 首帧宽度还没量出来时不出标记与浮窗（否则会按 1px 宽排版、连线的 viewBox 还会是负数）
const plotWidth = computed(() => Math.max(0, width.value - LEFT - rightPad.value))
const ready = computed(() => range.value && plotWidth.value > 0)
const eventMarkers = computed(() => (ready.value
  ? faultEventMarkers(visibleEvents.value.filter(node => node.core || showEvents.value), viewRange.value, plotWidth.value)
  : NO_MARKERS))
const NO_CALLOUTS = Object.freeze({ list: [], above: 0, below: 0, axisTop: 0, height: 20, dropped: [] })
// 内容浮窗默认摊开；关掉时只按标记带排高度（layoutCallouts 不给浮窗就是这个结果）
const { heights, vMeasureCallout } = useCalloutHeights()
const showCallouts = ref(true)
const callouts = computed(() => {
  const markers = eventMarkers.value
  if (!markers.list.length) return NO_CALLOUTS
  const bare = { range: viewRange.value, width: plotWidth.value, aboveRows: markers.above, belowRows: markers.below }
  return showCallouts.value ? faultEventCallouts(markers, viewRange.value, plotWidth.value, props.narrative, heights) : layoutCallouts([], bare)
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
const outsideEvents = computed(() => range.value ? visibleEvents.value.filter(node => isOutside(node) && !tailIds.value.has(node.id)) : [])
const tailGroup = node => ({ id: `tail:${node.id}`, nodes: [node], lead: node, at: node.at })
const tailLabel = node => [fmtDayClock(node.at), displayTitle(node), node.resultText].filter(Boolean).join(' ')
// 节点分类图标与图例：不点开浮窗也能认出节点类型
const nodeLegend = FAULT_NODE_LEGEND
const displayTitle = faultDisplayTitle
const rowHeight = computed(() => {
  const rows = Math.max(visibleTracks.value.length, 1)
  // 行多（工单点名了全站指标）时压低每一行，少滚动一些；58 = 共享刻度条 28 + 时间滑条 30
  return Math.max(rows > 4 ? 84 : 100, Math.floor((availableHeight.value - eventBandHeight.value - 58) / rows))
})
const emptyText = computed(() => ({
  failed: '小时证据获取失败', skipped: '未采集小时证据', unavailable: '小时证据暂不可用',
}[props.hourStatus] || (props.index.sources?.station_hour ? '窗口内无小时观测' : '未采集小时证据')))
const ratioOf = at => Math.min(1, Math.max(0, (at - viewRange.value.start) / (viewRange.value.end - viewRange.value.start)))
const eventLabel = group => [fmtDayClock(group.at), displayTitle(group.lead), group.lead.resultText,
  group.nodes.length > 1 ? `共 ${group.nodes.length} 条事件` : ''].filter(Boolean).join(' ')
const popupTime = computed(() => current.value.interval?.timeText || fmtDayClock(current.value.at))
// 图上的光标只画取证窗口内的时间：窗口外的流转节点没有对应的小时读数
const cursorTime = computed(() => current.value && range.value && !isOutside(current.value) ? current.value.at : null)
const popupEvents = computed(() => {
  const point = current.value
  if (pinned.value) return point.nodes
  // 悬停只看领头的那条；同组里带 AI 解读的节点也一并列出，解读不因为排在后面而悬停不到
  const lead = point.lead || point.nodes[0]
  return [lead, ...point.nodes.filter(node => node !== lead && props.narrative[node.id])].filter(Boolean)
})
// 固定看全文时成串的安防抓拍折叠成组；悬停保持单条摘要
const popupItems = computed(() => faultPopupItems(popupEvents.value, pinned.value))
const nodeDetail = node => {
  if (node.kind === 'door') return [node.doorName, node.eventType, node.personName ? `人员 ${node.personName}` : ''].filter(Boolean).join(' · ')
  if (node.kind === 'video') return [node.cameraIndexCode, node.processResult, node.processUserName].filter(Boolean).join(' · ')
  return ''
}
const videoImageUrlOf = node => videoImages.value[node.id] || ''
const videoImageFailed = node => Boolean(videoImageErrors.value[node.id])
async function loadVideoImage(node) {
  const code = props.entry?.working_order_code
  if (!node || node.kind !== 'video' || !code || node.alarmId === undefined || node.alarmId === null) return
  if (videoImages.value[node.id] || videoImagePending.value[node.id] || videoImageErrors.value[node.id]) return
  const generation = videoGeneration
  videoImagePending.value = { ...videoImagePending.value, [node.id]: true }
  try {
    const query = new URLSearchParams({ alarm_id: String(node.alarmId) })
    const response = await authFetch(`/api/jiangsu/work-order-reviews/${encodeURIComponent(code)}/video-image?${query.toString()}`)
    if (!response.ok) throw new Error(`image ${response.status}`)
    const blob = await response.blob()
    if (generation !== videoGeneration || code !== props.entry?.working_order_code) return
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
    } else if (item.node.kind === 'video') ids.add(item.node.id)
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
// 悬停摘要：只截一行左右，全文点开固定后看
const narrativeBrief = id => {
  const text = props.narrative[id]?.text || ''
  return text.length > 60 ? `${text.slice(0, 59)}…` : text
}
const allReadings = computed(() => {
  const point = current.value
  if (!point || point.interval) return []
  const at = faultHourAt(point.at)
  if (at < range.value.start || at > range.value.end) return []
  const covered = !evidenceWindow.value || (at >= evidenceWindow.value.start && at <= evidenceWindow.value.end)
  // 并进这一行的互证曲线与同域中位跟在主指标后面，读数顺序与图例一致
  const readingOf = (track, id = track.id, label = track.label, unit = track.unit) => ({ id, label, unit, at, covered, value: track.readAt.get(at) ?? null })
  return visibleTracks.value.flatMap(track => [
    readingOf(track),
    ...(track.companions || []).map(peer => readingOf(peer)),
    ...(track.band ? [readingOf({ readAt: track.band.readAt }, 'peer-median', track.band.series.name, track.band.series.unit)] : []),
  ])
})
// 点开固定后只看节点的事件内容，不再列节点时刻的浓度/风速/温湿压读数；悬停时仍给前两项速览
const readings = computed(() => (pinned.value ? [] : allReadings.value.slice(0, 2)))
const minuteEvidence = computed(() => {
  const point = current.value
  if (!pinned.value || !point) return null
  const anomaly = point.interval || point.lead || point.nodes[0] || { start: point.at }
  const pollutant = faultPollutant(anomaly.pollutant) || tracks.value[0]?.code
  if (!pollutant || !supportsFiveMinutePollutant(pollutant)) return null
  const { series } = buildFiveMinuteSeries(props.minuteData, { target: pollutant, mode: 'full' })
  const target = series.find(item => item.code === pollutant)
  if (!target) return null
  const focus = nodeFocus(anomaly)
  const points = target.points.filter(point => {
    const at = toTime(point.time)
    return at !== null && at >= focus.start && at <= focus.end
  })
  if (!points.some(point => point.value != null && point.value !== '')) return null
  return { focus, series: [{ ...target, points }], unit: target.unit || '', sourceLabel: props.minuteData.coverage?.data_type_label || '原始监测' }
})
const popupStyle = computed(() => {
  const point = current.value
  const blockWidth = Math.max(1, Math.min(pinned.value ? 336 : 234, width.value - 24))
  // 点开固定的弹窗跟着容器开：横向贴容器右侧（放不下贴左侧），纵向与容器顶对齐并夹在可视区内；
  // 悬停预览与图上取点没有（也不该有）容器定位，沿用“事件带下方”的旧定位，不遮挡节点。
  // 窗口外的流转标签没有时间轴上的位置，固定时弹窗贴着标签开，不盖住标签
  const box = pinned.value ? point.box : null
  const fallbackX = point.box ? point.box.right : LEFT + ratioOf(point.at) * Math.max(0, width.value - LEFT - rightPad.value)
  const nearRight = box ? box.right + 8 : fallbackX + 8
  const nearLeft = box ? box.left - 8 : (point.box ? point.box.left : fallbackX) - 8 - blockWidth
  const left = nearRight + blockWidth + 8 <= width.value - 4 ? nearRight : nearLeft
  const legacyTop = Math.max(eventBandHeight.value + 4,
    Math.max(6, Math.min(point.y - 22, availableHeight.value - 152)))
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
function preview(point) {
  if (pinned.value || impactNoteOpen.value || suppressFocus || pointKey(point) === dismissedPoint) return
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
  impactNoteOpen.value = false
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
const intervalPoint = (interval, event) => ({ at: interval.start, nodes: [], interval, y: yAt(event) })
const previewGroup = (group, event) => preview(groupPoint(group, event))
const pinGroup = (group, event) => pin(groupPoint(group, event), event.currentTarget)
// 点内容浮窗固定它那一条：看全文与成串记录的全部明细；弹窗跟着浮窗容器开
const pinCallout = (item, event) => pin({
  at: item.at, lead: item.lead, nodes: item.nodes, groupId: item.id, y: yAt(event),
  box: shellBox(event.currentTarget),
  openGroups: item.count > 1 ? { [ALL_GROUPS]: true } : {},
}, event.currentTarget)
const previewInterval = (interval, event) => preview(intervalPoint(interval, event))
const pinInterval = (interval, event) => pin(intervalPoint(interval, event), event.currentTarget)
const previewTail = (node, event) => preview(tailPoint(node, event))
const pinTail = (node, event) => pin(tailPoint(node, event), event.currentTarget)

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
  const last = faultHourAt(end)
  if (first > last) return null
  const rounded = Math.round((start + (x / plotWidth) * (end - start)) / HOUR) * HOUR
  return hourPoint(Math.min(last, Math.max(first, rounded)), yAt(event))
}
const hourPoint = (at, y = 76) => ({ at, nodes: visibleEvents.value.filter(node => node.at === at), y })
function onPointerMove(event) {
  if (event.pointerType === 'touch' || event.target.closest('[data-evidence-point], .fault-callout') || !event.target.closest('.fault-plot, .fault-event-track')) return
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
  const at = faultHourAt(current.value.at) + step * HOUR
  if (at >= viewRange.value.start && at <= viewRange.value.end) preview(hourPoint(at))
}
function pinCurrentHour() {
  if (!current.value) { dismissedPoint = ''; setInitialHour() }
  pin(current.value, stage.value)
}
function showImpactNote(event) {
  closeEvidence()
  impactTrigger = event.currentTarget
  impactNoteOpen.value = true
  nextTick(() => closeImpact.value?.focus({ preventScroll: true }))
}
function hideImpactNote() {
  impactNoteOpen.value = false
  const lastTrigger = impactTrigger
  impactTrigger = null
  lastTrigger?.focus({ preventScroll: true })
}
function dismiss(event) {
  if (previewImageUrl.value) {
    previewImageUrl.value = ''
    event.stopPropagation()
    return
  }
  if (impactNoteOpen.value) hideImpactNote()
  else if (current.value) {
    dismissedPoint = pointKey(current.value)
    closeEvidence(pinned.value)
  } else return
  event.stopPropagation()
}
function dismissHoverOutside(event) {
  if (event.key !== 'Escape') return
  if (previewImageUrl.value) {
    event.preventDefault()
    previewImageUrl.value = ''
    return
  }
  if (detailDialog.value) {
    event.preventDefault()
    closeDetail()
    return
  }
  if (current.value && (pinned.value || !surface.value?.contains(event.target))) dismiss(event)
}
function openDetail(dialog, event) {
  detailTrigger = event?.currentTarget || document.activeElement
  if (!detailDialog.value) detailBodyOverflow = document.body.style.overflow
  detailDialog.value = dialog
  document.body.style.overflow = 'hidden'
  nextTick(() => detailClose.value?.focus({ preventScroll: true }))
}
function closeDetail(restoreFocus = true) {
  if (!detailDialog.value) return
  const lastTrigger = detailTrigger
  detailTrigger = null
  detailDialog.value = null
  document.body.style.overflow = detailBodyOverflow
  if (restoreFocus) nextTick(() => lastTrigger?.isConnected && lastTrigger.focus({ preventScroll: true }))
}
function openMinute(event) {
  const evidence = minuteEvidence.value
  if (!evidence?.series.length) return
  const pollutant = evidence.series[0].code || ''
  openDetail({
    kind: 'minute', title: '5 分钟原始曲线', evidence,
    subtitle: [pollutant, fmtSpanFull(evidence.focus.start, evidence.focus.end)].filter(Boolean).join(' · '),
  }, event)
}
function openQc(node, event) {
  openDetail({
    kind: 'qc', title: '质控详情', detail: node.task?.detail || null,
    subtitle: [displayTitle(node), fmtDayClock(node.at), node.resultText].filter(Boolean).join(' · '),
  }, event)
}
function trapDetailFocus(event) {
  const root = detailRoot.value
  if (!root) return
  const focusable = [...root.querySelectorAll('button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])')]
    .filter(element => element.getClientRects().length > 0)
  if (!focusable.length) {
    event.preventDefault()
    root.focus()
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
  measure()
})
watch([showPeers, showBand, weatherChoice, showEvents, zoomChoice], clearPreview, { deep: true })
watch(() => props.entry?.working_order_code, () => {
  closeEvidence()
  clearVideoImages()
  previewImageUrl.value = ''
  hiddenNodeKinds.value = new Set()
}, { flush: 'sync' })
onBeforeUnmount(() => {
  document.removeEventListener('keydown', dismissHoverOutside)
  observer?.disconnect()
  cancelClose()
  clearVideoImages()
  if (detailDialog.value) document.body.style.overflow = detailBodyOverflow
})
</script>

<style scoped>
button.is-marked { outline: 3px solid #d97706; outline-offset: 2px; }
.fault-timeline {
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
.fault-tools, .fault-footnote { display: flex; flex-wrap: wrap; align-items: center; flex: none; gap: 8px 14px; padding: 8px 12px; }
.fault-tools { justify-content: space-between; border-bottom: 1px solid var(--border-2); }
/* 关键理由：固定高度条（原协作条位置），超出区域内滚动，不挤压下方曲线滚动区 */
.fault-reason {
  flex: none;
  max-height: 180px;
  overflow: auto;
  padding: 7px 12px 9px;
  border-bottom: 1px solid var(--border-2);
  background: #f7fafd;
}
.fault-reason-title { display: block; margin-bottom: 3px; color: var(--text-3, #7d8ea3); font-size: 11px; font-weight: 600; }
.fault-reason-body { color: var(--text-1); font-size: 12px; line-height: 18px; overflow-wrap: anywhere; }
.fault-reason-body :deep(p) { margin: 0 0 6px; }
.fault-reason-body :deep(p:last-child) { margin-bottom: 0; }
.fault-reason-empty { margin: 0; color: var(--text-3); font-size: 12px; }
.fault-title { display: flex; flex-wrap: wrap; align-items: baseline; gap: 3px 10px; }
.fault-title strong { font-size: 13px; }
.fault-title span { color: var(--text-3); font-size: 11px; font-variant-numeric: tabular-nums; }
.fault-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.fault-controls button, .fault-weather select {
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
.fault-controls button[aria-pressed='true'], .fault-weather select:focus-visible { color: #215d9b; border-color: #85afd7; background: #edf5ff; }
.fault-scroll-shell { position: relative; min-height: 0; flex: 1 1 0%; }
.fault-scroll { height: 100%; overflow: auto; scrollbar-gutter: stable; }
.fault-stage { position: relative; min-height: 100%; }
.fault-stage:focus-visible { outline: 2px solid #256da9; outline-offset: -3px; }
.fault-events { position: relative; min-height: 48px; padding-block: 5px 9px; }
.fault-event-legend { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-height: 18px; padding-bottom: 5px; color: var(--text-3); font-size: 11px; }
.fault-event-legend button, .fault-text-button { border: 0; padding: 0; background: none; color: #285d94; font: inherit; cursor: pointer; }
.fault-event-legend button:hover, .fault-text-button:hover { text-decoration: underline; }
/* 窗口外的流转节点：标题行里的小标签，样式与带上的节点标记同源 */
.fault-event-tail { display: flex; flex: 1 1 auto; flex-wrap: wrap; align-items: center; justify-content: center; gap: 2px 8px; min-width: 0; }
.fault-event-legend .fault-tail-event {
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
.fault-event-legend .fault-tail-event time { color: var(--text-3); font: 10px var(--font-mono, monospace); }
.fault-event-legend .fault-tail-event .fault-event-dot { width: 6px; height: 6px; }
.fault-event-legend .fault-tail-event:hover, .fault-event-legend .fault-tail-event.is-active, .fault-event-legend .fault-tail-event:focus-visible {
  border-color: currentColor;
  box-shadow: 0 0 0 2px #d8e8f9;
  text-decoration: none;
}
/* 轨道的高度和轴线位置由 trackStyle 给：标记以轴线那一行为中心上下错行，内容浮窗排在标记带外侧 */
.fault-event-track { position: relative; height: 20px; }
.fault-event-track::before { content: ''; position: absolute; inset: var(--axis, 9px) 0 auto; height: 1px; background: #d6e1ed; }
.fault-event {
  position: absolute;
  inset-block-start: var(--row, 0px);
  z-index: 1;
  display: inline-grid;
  /* 图标与条数横排成一行：带条数的标记也是 20px 高，上下错行的行距（22px）才不会互相压到 */
  grid-auto-flow: column;
  align-items: center;
  place-items: center;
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
.fault-event-dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
/* 节点分类图标：图标即类型，颜色随类别 */
.fault-event-icon { width: 13px; height: 13px; flex: none; vertical-align: -2px; }
.fault-event-count { margin-left: 2px; font-size: 10px; }
.fault-event .fault-event-icon { width: 15px; height: 15px; }
/* 错开到轴线上下的标记用细线连回轴线，看得出它属于哪个时刻；细线从标记朝轴线的一面伸出，
   画在自己的标记和靠内各层标记之下 */
.fault-event.is-above::before, .fault-event.is-below::before { content: ''; position: absolute; left: 50%; width: 1px; background: #c9d7e6; z-index: -1; pointer-events: none; }
.fault-event:not(.is-above):not(.is-below) { z-index: 3; }
.fault-event.is-above::before { inset-block-start: 100%; height: var(--stem, 11px); }
.fault-event.is-below::before { inset-block-end: 100%; height: var(--stem, 13px); }
/* 节点类型配色：图标即类型。类型色记在自定义属性上，标记（整枚上色）与内容浮窗（图标）共用 */
:is(.fault-event, .fault-callout)[data-kind="fault"] { --tone: #b03a2e; --tone-border: #e7b6ad; --tone-bg: #fdf1ee; }
:is(.fault-event, .fault-callout)[data-kind="created"] { --tone: #2c649c; --tone-border: #bad0e7; --tone-bg: #f0f6fe; }
:is(.fault-event, .fault-callout)[data-kind="fix"], :is(.fault-event, .fault-callout)[data-kind="fix-start"] { --tone: #aa6a1e; --tone-border: #e8cda1; --tone-bg: #fdf6ea; }
:is(.fault-event, .fault-callout)[data-kind="fix-end"], :is(.fault-event, .fault-callout)[data-kind="recovered"] { --tone: #0c7668; --tone-border: #a9d8cf; --tone-bg: #ecf7f4; }
:is(.fault-event, .fault-callout)[data-kind="retest"] { --tone: #725bb5; --tone-border: #cfc3ea; --tone-bg: #f4f0fc; }
:is(.fault-event, .fault-callout)[data-kind="closed"] { --tone: #4b6478; --tone-border: #c3d0dc; --tone-bg: #f0f4f8; }
:is(.fault-event, .fault-callout)[data-kind="alarm"] { --tone: #ad6800; --tone-border: #ecd3a0; --tone-bg: #fff8e8; }
:is(.fault-event, .fault-callout)[data-kind="door"] { --tone: #4b6478; --tone-border: #c3d0dc; --tone-bg: #f0f4f8; }
:is(.fault-event, .fault-callout)[data-kind="video"] { --tone: #6b3fa0; --tone-border: #d3c1ea; --tone-bg: #f7f2fd; }
:is(.fault-event, .fault-callout)[data-kind="qc-fail"] { --tone: #aa3730; --tone-border: #e7b6ad; --tone-bg: #fff1ee; }
:is(.fault-event, .fault-callout)[data-kind="qc"] { --tone: #0c7668; --tone-border: #a9d8cf; --tone-bg: #ecf7f4; }
/* 卡片按内容自然撑高，类型色保留在图标上。 */
.fault-callout-lines { position: absolute; inset: 0; width: 100%; height: 100%; overflow: visible; pointer-events: none; }
 .fault-callout-lines line { fill: none; stroke: #9db4cc; stroke-width: 1; stroke-linejoin: round; }
.fault-callout-lines circle { fill: var(--bg-container, #fff); stroke: #9db4cc; }
.fault-callout {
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
.fault-callout > strong { display: flex; flex: none; align-items: center; gap: 4px; min-width: 0; white-space: normal; }
.fault-callout > strong .fault-event-icon { width: 13px; height: 13px; flex: none; }
.fault-callout-title { flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere; color: var(--text-1); }
.fault-callout-count { flex: none; font-weight: 600; }
.fault-callout > p {
  margin: 0;
  color: var(--text-2);
  white-space: normal;
  overflow-wrap: anywhere;
}
.fault-callout-time { display: block; margin-top: 2px; color: var(--text-3); font-size: 11px; font-variant-numeric: tabular-nums; }
.fault-callout:hover, .fault-callout:focus-visible { border-color: currentColor; box-shadow: 0 0 0 2px #d8e8f9; }
/* 图例：事件带标题行左侧，图标+简称；点击切换对应类型节点显示/隐藏，默认全部选中 */
.fault-node-legend { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; }
.fault-event-legend .fault-node-legend-item {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 0;
  border: 0;
  background: none;
  color: var(--text-3);
  font: inherit;
  white-space: nowrap;
  cursor: pointer;
}
.fault-event-legend .fault-node-legend-item:hover { color: var(--text-1); text-decoration: none; }
.fault-event-legend .fault-node-legend-item:focus-visible { outline: 2px solid #256da9; outline-offset: 1px; border-radius: 2px; }
.fault-event-legend .fault-node-legend-item.is-hidden { opacity: .42; text-decoration: line-through; }
.fault-node-legend-item .fault-event-icon { width: 11px; height: 11px; }
.fault-event.is-fail { color: #aa3730; border-color: #e7b6ad; background: #fff1ee; }
.fault-event:hover, .fault-event.is-active, .fault-event:focus-visible { border-color: currentColor; box-shadow: 0 0 0 2px #d8e8f9; }
.fault-no-event { position: absolute; left: 64px; top: 26px; background: var(--bg-container); padding: 0 5px; font-size: 11px; color: var(--text-3); pointer-events: none; }
.fault-no-range { padding: 18px; color: var(--text-3); }
.fault-outside-events { max-height: 110px; margin: 5px 0 0; padding: 4px 0 4px 16px; overflow: auto; font-size: 12px; }
.fault-outside-events time, .fault-outside-events small { color: var(--text-3); }
.fault-popup, .fault-impact-popover {
  position: absolute;
  z-index: 5;
  box-sizing: border-box;
  border: 1px solid #c8d7e8;
  border-radius: 8px;
  background: var(--bg-container, #fff);
  box-shadow: 0 6px 20px #1e3d6024;
  font-size: 12px;
}
.fault-popup { padding: 9px 11px; max-height: calc(100% - 10px); overflow: auto; }
.fault-popup-heading { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.fault-popup-heading strong { color: var(--text-1); font-size: 13px; }
.fault-close { display: grid; place-items: center; min-width: 26px; height: 26px; padding: 0; border: 0; border-radius: 4px; background: transparent; color: var(--text-2); font: 18px/1 sans-serif; cursor: pointer; }
.fault-close:hover { background: var(--bg-muted); }
.fault-popup-event { margin: 5px 0 0; overflow-wrap: anywhere; }
.fault-popup-event small { margin-left: 5px; color: var(--text-3); }
.fault-popup-note { margin: 4px 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.fault-popup-ai { margin: 4px 0 0; color: var(--text-2); }
.fault-popup-ai.is-full { white-space: pre-wrap; overflow-wrap: anywhere; }
.fault-ai-tag { display: inline-block; margin-right: 6px; padding: 1px 5px; border-radius: 3px; background: #e8f1fb; color: #2b5f9e; font-size: 10px; vertical-align: 1px; }
.fault-popup .fault-text-button { margin: 4px 10px 2px 0; }
.fault-popup-hint { color: var(--text-3); }
/* 时序证据浮窗里成串抓拍的折叠组：默认收起，展开后逐条列抓拍 */
.fault-video-group > summary { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; cursor: pointer; list-style: none; color: var(--text-2); }
.fault-video-group > summary::-webkit-details-marker { display: none; }
.fault-group-arrow { flex: none; color: var(--text-3); font-size: 10px; transition: transform 0.12s; }
.fault-video-group[open] > summary .fault-group-arrow { transform: rotate(90deg); }
.fault-video-group > summary strong { color: var(--text-1); }
.fault-group-count { color: var(--text-3); font-size: 11px; }
.fault-group-hint { margin-left: auto; color: var(--text-3); font-size: 11px; }
.fault-video-group .when-open { display: none; }
.fault-video-group[open] .when-open { display: inline; }
.fault-video-group[open] .when-closed { display: none; }
.fault-group-member { margin: 5px 0 0 4px; padding-left: 9px; border-left: 2px solid #ddd0ee; }
.fault-group-member > small { margin-left: 5px; color: var(--text-3); }
.fault-video-evidence { margin: 6px 0 4px; }
.fault-video-evidence img { display: block; max-width: 100%; max-height: 220px; border: 1px solid var(--border-2); border-radius: 6px; background: #0e1726; object-fit: contain; cursor: zoom-in; }
.fault-image-preview { position: fixed; inset: 0; z-index: 60; display: flex; align-items: center; justify-content: center; background: rgba(0, 0, 0, 0.6); }
.fault-image-preview img { max-width: 90vw; max-height: 90vh; border-radius: 8px; box-shadow: 0 8px 24px rgba(31, 42, 68, 0.16); }
.fault-image-close { position: fixed; top: 24px; right: 32px; border: 0; background: transparent; color: #fff; cursor: pointer; font-size: 32px; line-height: 1; }
.fault-readings { margin: 6px 0 0; padding-top: 3px; border-top: 1px solid var(--border-2); }
.fault-readings > div { display: flex; justify-content: space-between; align-items: baseline; gap: 6px; margin: 2px 0; }
.fault-readings dt small { margin-left: 4px; color: var(--text-3); font-variant-numeric: tabular-nums; }
.fault-readings dd { margin: 0; font-variant-numeric: tabular-nums; }
.fault-footnote { padding-block: 5px; font-size: 11px; border-top: 1px solid var(--border-2); }
.fault-footnote-notes { display: flex; flex: 1 1 auto; flex-wrap: wrap; align-items: center; gap: 4px 14px; min-width: 0; }
.fault-skipped { min-width: 0; overflow: hidden; color: var(--text-3); text-overflow: ellipsis; white-space: nowrap; }
.fault-impact-note { color: #956217; }
.fault-impact-popover { inset: auto auto 34px 8px; width: min(330px, calc(100% - 16px)); max-height: calc(100% - 42px); overflow: auto; padding: 9px 12px; }
.fault-impact-popover p { margin: 6px 0; }
.fault-impact-popover small { display: block; color: var(--text-3); }
.fault-detail-overlay {
  position: fixed;
  inset: 0;
  z-index: 10000;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(15, 35, 59, .46);
}
.fault-detail-dialog {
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
}
.fault-detail-dialog.is-minute { width: min(960px, 100%); }
.fault-detail-heading {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 13px 18px;
  border-bottom: 1px solid var(--border-2, #e3eaf2);
}
.fault-detail-heading > div { display: grid; gap: 4px; min-width: 0; }
.fault-detail-heading strong { color: var(--text-1); font-size: 16px; }
.fault-detail-heading small { color: var(--text-3); font-size: 12px; overflow-wrap: anywhere; }
.fault-detail-body { min-height: 0; padding: 16px 18px 18px; overflow: auto; }
.fault-detail-empty { margin: 0; padding: 48px 12px; color: var(--text-3); text-align: center; }
@media (max-width: 680px) {
  .fault-detail-overlay { padding: 8px; }
  .fault-detail-dialog { max-height: calc(100vh - 16px); }
  .fault-detail-heading { padding: 10px 12px; }
  .fault-detail-body { padding: 12px; }
}
@media (max-width: 680px) {
  .fault-tools { gap: 6px; padding: 6px 8px; }
  .fault-title span { font-size: 10px; }
}
</style>

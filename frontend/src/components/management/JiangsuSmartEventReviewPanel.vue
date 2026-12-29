<template>
  <section :class="['sep-panel', { 'is-dragging': paneDragging }]" aria-label="智能事件研判工作台">
    <div v-if="loading && !detail" class="sep-state">正在加载事件…</div>
    <p v-else-if="error && !detail" class="sep-error" role="alert">
      {{ error }} <button type="button" class="sep-link" @click="load()">重试</button>
    </p>
    <div v-else-if="detail" class="sep-panes">
      <aside class="sep-event-pane" aria-label="事件档案" :style="paneStyle">
        <div class="sep-pane-scroll">
          <header class="sep-title">
            <h3>{{ event.event_name || event.initial_event_name || event.event_id }}</h3>
            <p v-if="dispatched">平台工单号 · {{ event.platform_order_code || '回查中' }}</p>
          </header>
          <h5 class="sep-heading">{{ dispatched ? '工单信息' : '事件信息' }}</h5>
          <dl class="sep-facts">
            <div v-for="field in eventFacts" :key="field.label" class="sep-fact">
              <dt>{{ field.label }}</dt><dd>{{ field.value }}</dd>
            </div>
          </dl>
          <!-- 关联故障工单：运维在平台自建的故障单。有回查落盘的完整视图时按故障审核页同版式完整展示，
               这时不再显示下面的待派发工单（运维已在处置，避免再派一张）；没有视图时退回摘要 -->
          <template v-if="appFaultOrders.length">
            <h5 class="sep-heading">关联故障工单</h5>
            <p class="sep-draft-note">同站同设备匹配，包含次日工单，待核对的工单不影响派单。</p>
            <article v-for="order in appFaultOrders" :key="order.workingOrderCode" class="sep-app-order" :data-order-code="order.workingOrderCode">
              <button
                type="button"
                class="sep-app-order-head"
                :aria-expanded="!collapsedOrders.has(order.workingOrderCode)"
                @click="toggleOrder(order.workingOrderCode)"
              >
                <strong>{{ order.workingOrderCode }} · {{ order.orderStatusStr || order.orderStatus }}</strong>
                <span>{{ collapsedOrders.has(order.workingOrderCode) ? '展开' : '收起' }}</span>
              </button>
              <p class="sep-draft-note">{{ orderState(order) }}</p>
              <template v-if="!collapsedOrders.has(order.workingOrderCode)">
                <JiangsuFaultWorkOrderFullView
                  v-if="order.view"
                  :data="order.view.data"
                  :attachments="appAttachments[order.workingOrderCode] || []"
                  :site-name="event.site_name"
                  @preview="previewUrl = $event"
                />
                <template v-else>
                  <p>{{ order.orderTitle }} · {{ timeText(order.createTime) }}<template v-if="order.creator"> · 建单人 {{ order.creator }}</template></p>
                  <p v-if="order.orderContent" class="sep-order-content">工单内容：{{ order.orderContent }}</p>
                  <p v-if="!order.forms?.length" class="sep-order-pending">已建单，尚无已提交的故障处理表单</p>
                  <p v-for="(form, index) in order.forms || []" :key="index">
                    {{ form.operator }} {{ form.processed_at }}<template v-if="formDetail(form)"> · {{ formDetail(form) }}</template> · {{ form.remark || '未填处理说明' }}
                  </p>
                </template>
                <button v-if="appAttachmentFailures[order.workingOrderCode]?.length" type="button"
                  class="sep-retry" @click="loadAppAttachments(true)">重试加载附件</button>
                <p v-if="order.error" class="sep-order-pending">工单更新失败，完整内容请在运维平台核对</p>
                <p v-else-if="order.view_error" class="sep-order-pending">完整工单获取失败，以上为摘要；请在运维平台核对</p>
              </template>
            </article>
          </template>
          <template v-if="dispatched || showDraft">
            <h5 class="sep-heading">{{ dispatched ? '派单信息' : '待派发工单' }}</h5>
            <dl class="sep-facts">
              <div v-for="field in orderFacts" :key="field.label" class="sep-fact">
                <dt>{{ field.label }}</dt><dd>{{ field.value }}</dd>
              </div>
            </dl>
            <p v-if="!dispatched" class="sep-draft-note">系统预填，可在对话中修改，或在队列「派单」时调整；提交派单需人工确认。</p>
          </template>
          <template v-if="flowRecords.length">
            <h5 class="sep-heading">{{ dispatched ? '工单流转记录' : '事件处置记录' }}</h5>
            <ol class="sep-operations">
              <li v-for="record in flowRecords" :key="record.operation_id">
                <div class="sep-operation-head">
                  <strong>{{ record.action === 'event_feedback' && record.details?.source === 'platform_sync' ? '平台工单反馈' : operationActionLabel(record.action) }}</strong>
                  <time>{{ timeText(record.created_at) }}</time>
                </div>
                <template v-if="record.action === 'event_feedback'">
                  <p>{{ record.details?.feedback || record.summary }}</p>
                  <small v-if="record.details?.attachments?.length">附件名称 · {{ record.details.attachments.join('、') }}</small>
                </template>
                <p v-else>{{ record.summary }}</p>
                <small v-if="record.actor?.username && record.actor.username !== 'system'">{{ record.actor.username }}</small>
              </li>
            </ol>
          </template>
          <template v-if="humanDecision">
            <h5 class="sep-heading">事件复核意见</h5>
            <dl class="sep-facts is-rows">
              <div class="sep-fact"><dt>结论</dt><dd>{{ humanDecisionLabel }}</dd></div>
              <div v-if="humanDecision.comment" class="sep-fact"><dt>意见</dt><dd>{{ humanDecision.comment }}</dd></div>
              <div class="sep-fact"><dt>时间</dt><dd>{{ timeText(humanDecision.occurred_at) }} · {{ humanDecision.actor?.username || '系统' }}</dd></div>
            </dl>
          </template>

        </div>
      </aside>
      <WidthResizer :is-dragging="paneDragging" @start-drag="startPaneDrag" @reset="resetPaneWidth" />

      <div class="sep-main-pane">
        <div class="sep-tabbar">
          <nav class="sep-tabs" role="tablist" aria-label="研判内容">
            <button type="button" role="tab" class="sep-tab is-active" aria-selected="true">事件脉络</button>
          </nav>
          <div class="sep-tab-meta">
            <span class="sep-status" :class="statusClass" role="status">{{ statusLabel }}</span>
          </div>
        </div>
        <p v-if="error" class="sep-error" role="alert">{{ error }}</p>
        <div v-if="event.round_changes?.length" class="sep-round-changes" aria-label="本轮变化">
          <strong>本轮变化</strong><span v-for="change in event.round_changes" :key="change">{{ change }}</span>
        </div>
        <JiangsuSmartEventTimeline
          :key="`${event.event_id}:${review?.version || 0}`"
          :event="event"
          :review="review"
          :evidence-package="event.evidence_package"
        />
      </div>
    </div>
    <!-- 关联故障单附件放大预览：竖长的截图放宽后上下滚动（与工单审核页同款） -->
    <div v-if="previewUrl" class="sep-image-mask" @click.self="previewUrl = null">
      <div class="sep-preview-scroll" :class="{ 'is-tall': previewTall }" @click.self="previewUrl = null">
        <img
          class="sep-preview-image"
          :src="previewUrl"
          alt="附件预览"
          @load="measurePreview($event.currentTarget)"
          @click="previewUrl = null"
        >
      </div>
      <button type="button" class="sep-preview-close" aria-label="关闭预览" @click="previewUrl = null">✕</button>
    </div>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import WidthResizer from '@/components/reactAnalysis/WidthResizer.vue'
import {
  fetchJiangsuSmartEventAppFaultOrderAttachmentUrl,
  getJiangsuSmartEventWorkbench,
} from '@/services/jiangsuSmartEventsApi.js'
import { attachmentItems } from '@/services/jiangsuFaultWorkOrderView.js'
import JiangsuFaultWorkOrderFullView from './JiangsuFaultWorkOrderFullView.vue'
import JiangsuSmartEventTimeline from './JiangsuSmartEventTimeline.vue'
import { fmtDayClock, toTime } from './jiangsuWorkOrderTimeline.js'
import { createPaneWidthPreference } from './jiangsuWorkbenchPaneWidth.js'
import {
  operationActionLabel,
} from './jiangsuSmartEventTimeline.js'

const props = defineProps({
  eventId: { type: String, required: true },
  // 队列行：状态、建议与可处置性以它为准（队列 15 秒刷新，详情跟随刷新）
  item: { type: Object, default: null },
})

const paneWidth = createPaneWidthPreference({
  storageKey: 'workbench.smartEventPaneWidth.v1', defaultWidth: 440, limits: [320, 640],
})
const paneWidthStorage = (() => {
  try {
    return globalThis.localStorage ?? null
  } catch {
    return null
  }
})()

const detail = ref(null)
const loading = ref(false)
const error = ref('')
let loadSeq = 0

const event = computed(() => detail.value?.event || {})
const review = computed(() => detail.value?.review || null)
const operationRecords = computed(() => [...(Array.isArray(event.value.operation_records) ? event.value.operation_records : [])]
  .sort((a, b) => toTime(a.created_at) - toTime(b.created_at)))
const dispatchRecord = computed(() => [...operationRecords.value].reverse().find(record => record.action === 'dispatch_order'))
const dispatched = computed(() => !["failed", "voided"].includes(event.value.dispatch_state) && Boolean(event.value.platform_order_code || dispatchRecord.value))
const flowRecords = computed(() => operationRecords.value.filter(record => record !== dispatchRecord.value))
const humanDecision = computed(() => review.value?.human_decision || null)
const statusLabel = computed(() => event.value.tracking_result || event.value.closure_blocker || props.item?.row?.status || event.value.event_status || '待复核')
const statusClass = computed(() => ({
  review: 'is-pending', working: 'is-working', blocked: 'is-blocked', done: 'is-done',
}[props.item?.stage] || 'is-pending'))
const humanDecisionLabel = computed(() => ({ confirm: '确认归档', reject: '退回重研' }[humanDecision.value?.action] || humanDecision.value?.action || '-'))
const urgencyLabel = value => ({ Normal: '一般', Middle: '中等', Urgent: '紧急' }[value] || value || '-')
const draft = computed(() => event.value.dispatch_draft || {})
// 关联故障单：未作废的单在处置中，这时不再展示待派发工单；全部作废后恢复
const appFaultOrders = computed(() => Object.values(event.value.app_fault_orders || {})
  .filter(order => order && order.workingOrderCode))
const matched = order => order.match === 'station_day_device' && order.fault_relation !== '不同故障'
const orderState = order => {
  if (order.orderStatus === 'Invalid') return '已作废'
  if (order.match === 'device_mismatch') return '设备不符 · 未关联'
  if (order.fault_relation === '不同故障') return '不同故障 · 未关联'
  if (!matched(order)) return '设备待核对 · 未关联'
  return [order.fault_relation || '同设备', order.approval || '待核实审核状态'].join(' · ')
}
const hasActiveFaultOrder = computed(() => appFaultOrders.value.some(order => matched(order) && order.orderStatus !== 'Invalid'))
const showDraft = computed(() => event.value.dispatch_allowed !== false && props.item?.row?.actions?.dispatch !== false && statusLabel.value !== '已归档'
  && !hasActiveFaultOrder.value && Boolean(draft.value.title || draft.value.description))
// 故障处理表单的处理方式：远程处理或现场维修/返厂维修/换回原机等（与工单审核面板同口径）
const formDetail = form => {
  const method = Number(form?.remote) ? '远程处理' : String(form?.process_type_label || '').trim()
  return [method, form?.change_device ? `更换设备 ${form.change_device}` : ''].filter(Boolean).join(' / ')
}

// 关联故障单的完整内容可能很长（日志表几十行）：单号可点折叠，默认展开
const collapsedOrders = ref(new Set())
function toggleOrder(code) {
  const next = new Set(collapsedOrders.value)
  if (next.has(code)) next.delete(code)
  else next.add(code)
  collapsedOrders.value = next
  void loadAppAttachments()
}

// 关联故障单的附件：回查时已下载到本机，经附件接口取成对象地址。附件集合没变（队列刷新、
// 详情静默重载）时不重复取；切换事件与卸载时释放对象地址。
const appAttachmentUrls = ref({})
const appAttachmentFailures = ref({})
let appAttachmentSeq = 0
let appAttachmentSignature = ''
const appAttachments = computed(() => Object.fromEntries(appFaultOrders.value.map(order => [
  order.workingOrderCode,
  attachmentItems(order.view?.data?.attachments, {
    urls: appAttachmentUrls.value[order.workingOrderCode] || {},
    failures: new Set(appAttachmentFailures.value[order.workingOrderCode] || []),
  }),
])))
function releaseAppAttachments() {
  ++appAttachmentSeq
  appAttachmentSignature = ''
  Object.values(appAttachmentUrls.value).forEach(urls => Object.values(urls).forEach(url => URL.revokeObjectURL(url)))
  appAttachmentUrls.value = {}
  appAttachmentFailures.value = {}
  previewUrl.value = null
  previewTall.value = false
}
async function loadAppAttachments(force = false) {
  const orders = appFaultOrders.value.filter(order => !collapsedOrders.value.has(order.workingOrderCode) && order.view?.data?.attachments?.length)
  const signature = orders.map(order => `${order.workingOrderCode}:${
    order.view.data.attachments.map(item => `${item.id}|${item.sha256}|${item.fileName}|${item.size_bytes}|${item.download_status}`).join(',')}`).join(';')
  if (!force && signature === appAttachmentSignature) return
  releaseAppAttachments()
  appAttachmentSignature = signature
  const seq = appAttachmentSeq
  const eventId = props.eventId
  const urls = {}
  const failed = {}
  const jobs = orders.flatMap(order => order.view.data.attachments.map((item, index) =>
    ({ code: order.workingOrderCode, index, item }))).filter(job => job.item?.download_status === 'success')
  const queue = jobs.values()
  async function worker() {
    for (const { code, index } of queue) {
      if (seq !== appAttachmentSeq) return
      try {
        urls[code] ||= {}
        urls[code][index] = await fetchJiangsuSmartEventAppFaultOrderAttachmentUrl(eventId, code, index)
      } catch {
        failed[code] ||= new Set()
        failed[code].add(index)
      }
    }
  }
  await Promise.all(Array.from({ length: Math.min(3, jobs.length) }, worker))
  if (seq !== appAttachmentSeq) {
    Object.values(urls).forEach(items => Object.values(items).forEach(url => URL.revokeObjectURL(url)))
    return
  }
  appAttachmentUrls.value = urls
  appAttachmentFailures.value = Object.fromEntries(Object.entries(failed).map(([code, indexes]) => [code, [...indexes]]))
}

// 附件放大预览：竖长的截图（手机工作汇报、文档扫描）缩到一屏后看不清，改为放宽后上下滚动
const previewUrl = ref(null)
const previewTall = ref(false)
// 缩略图已解码过同一张图时，大图的 load 会在监听挂上之前触发：挂载时直接量一次
function measurePreview(image) {
  if (image?.complete && image.naturalWidth) {
    previewTall.value = image.naturalHeight > image.naturalWidth * 1.25
  }
}

const eventFacts = computed(() => [
  { label: '站点', value: [event.value.site_name, event.value.site_id].filter(Boolean).join(' / ') || '-' },
  { label: '事件时段', value: [event.value.event_start_time || event.value.latest_occurrence_time, event.value.event_end_time].filter(Boolean).map(timeText).join(' ~ ') || '-' },
  { label: '事件类型', value: event.value.ai_event_type || event.value.source_alarm_rule_type || '待研判' },
  { label: '数据影响', value: event.value.ai_data_impact },
].filter(field => field?.value))
const orderFacts = computed(() => {
  // 已派单只使用派单快照，避免把后续研判生成的草稿当成已下发内容。
  const record = dispatchRecord.value
  const order = dispatched.value ? (record?.details || {}) : draft.value
  return [
    { label: '报警类型', value: (dispatched.value && event.value.platform_order_type_label) || order.order_type_label || order.order_type },
    { label: '紧急程度', value: order.urgency_type && urgencyLabel(order.urgency_type) },
    { label: '派单时间', value: record?.created_at && timeText(record.created_at) },
    { label: '派单人员', value: record?.actor?.username },
    { label: '指派人员', value: order.assignee },
    { label: '工单标题', value: order.title },
    { label: '工单内容', value: order.description || record?.summary },
  ].filter(field => field.value)
})

const timeText = value => {
  const time = toTime(value)
  return time === null ? '-' : fmtDayClock(time)
}

async function load({ quiet = false } = {}) {
  const seq = ++loadSeq
  if (!quiet) loading.value = true
  error.value = ''
  try {
    const payload = await getJiangsuSmartEventWorkbench(props.eventId)
    if (seq !== loadSeq) return
    detail.value = payload
    // 关联故障单的附件在详情之后单独取，不拖慢事件本身的展示
    void loadAppAttachments()
  } catch (cause) {
    if (seq !== loadSeq) return
    error.value = cause?.message || '事件详情加载失败'
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

// 左栏宽度：拖拽调宽、双击恢复默认，宽度偏好落 localStorage
const paneWidthValue = ref(paneWidth.read(paneWidthStorage))
const paneDragging = ref(false)
const paneStyle = computed(() => ({ flexBasis: `${paneWidthValue.value}px` }))
function startPaneDrag(event) {
  event.preventDefault()
  const startX = event.clientX
  const startWidth = paneWidthValue.value
  paneDragging.value = true
  const onMove = moveEvent => {
    paneWidthValue.value = paneWidth.clamp(startWidth + (moveEvent.clientX - startX))
  }
  const onUp = () => {
    paneDragging.value = false
    paneWidth.write(paneWidthStorage, paneWidthValue.value)
    window.removeEventListener('mousemove', onMove)
    window.removeEventListener('mouseup', onUp)
  }
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
}
function resetPaneWidth() {
  paneWidthValue.value = paneWidth.defaultWidth
  paneWidth.write(paneWidthStorage, paneWidthValue.value)
}

onMounted(() => { void load() })
onBeforeUnmount(() => { ++loadSeq; releaseAppAttachments() })
// 队列刷新（行状态、审核版本、更新时间变化）或动作后重新取详情，右栏时序图随版本重建；
// 待派发工单草稿被智能体修改后也需重新读取左侧工单信息。
watch(() => [
  props.eventId,
  props.item?.row?.updated_at,
  props.item?.row?.review_version,
  props.item?.row?.status,
  props.item?.row?.dispatch_draft_updated_at,
  JSON.stringify(props.item?.row?.dispatch_draft || null),
], ([eventId], [previous]) => {
  if (eventId !== previous) {
    releaseAppAttachments()
    collapsedOrders.value = new Set()
    detail.value = null
    void load()
    return
  }
  void load({ quiet: true })
})
</script>

<style scoped>
.sep-panel {
  display: flex;
  flex: 1 1 0%;
  flex-direction: column;
  /* 父级 .wb-work 是块级容器，flex 不生效；用 100% 撑满工作区，左右两栏随内容多少都铺满 */
  height: 100%;
  min-height: 0;
  min-width: 0;
  gap: 7px;
  padding: 9px 16px 11px;
  overflow: hidden;
}
/* 拖分割线调左栏宽度期间：全局十字光标并禁止选中文本（同骨架 is-dragging） */
.sep-panel.is-dragging { user-select: none; cursor: col-resize; }
.sep-panes { display: flex; flex: 1; min-height: 0; gap: 0; }
.sep-event-pane { display: flex; flex: 0 0 auto; flex-direction: column; min-width: 0; min-height: 0; }
.sep-pane-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 10px 12px 14px;
  border: 1px solid var(--border-2, #e2e8f0);
  border-radius: 10px;
  background: var(--bg-container);
}
.sep-main-pane {
  display: flex;
  flex: 1 1 0%;
  flex-direction: column;
  gap: 7px;
  min-width: 0;
  min-height: 0;
  /* 分割线拖拽柄占 4px，这里留 10px：与柄合计 14px，保持原左右栏间距 */
  padding-left: 10px;
}
.sep-state { display: grid; flex: 1; place-content: center; color: var(--text-3); font-size: 13px; }
.sep-error { margin: 0; padding: 6px 10px; border-radius: 6px; background: rgba(245, 34, 45, .08); color: #cf1322; font-size: 12px; }
.sep-link { border: 0; padding: 0; background: none; color: inherit; font: inherit; text-decoration: underline; cursor: pointer; }
.sep-title { border-bottom: 1px solid var(--border-1, #eef2f7); padding-bottom: 8px; }
.sep-title h3 { margin: 0; color: var(--text-1); font-size: 15px; line-height: 22px; }
.sep-title p { margin: 4px 0 0; color: var(--text-3); font-size: 12px; }
.sep-heading {
  height: 16px;
  margin: 14px 0 8px;
  padding-left: 12px;
  font-size: 13px;
  line-height: 16px;
  font-weight: bold;
  color: var(--text-1);
  border-left: 5px solid #488fff;
}
.sep-facts { margin: 0; padding-left: 2px; }
.sep-fact { display: flex; align-items: flex-start; margin-top: 6px; font-size: 12px; line-height: 18px; }
.sep-fact dt {
  /* 76px 放得下 5 字标签（初始事件名、AI 事件类型）与全角冒号不折行；两端对齐是平台行式 */
  flex: 0 0 76px;
  color: var(--text-2);
  white-space: nowrap;
  text-align: justify;
  text-align-last: justify;
}
.sep-fact dt::after { content: '：'; }
.sep-fact dd { flex: 1; min-width: 0; margin: 0; color: var(--text-1); white-space: pre-wrap; overflow-wrap: anywhere; }
.sep-empty { margin: 4px 0; color: var(--text-3); font-size: 12px; }
.sep-draft-note { margin: 8px 0 0; color: var(--text-3); font-size: 11px; line-height: 17px; }
.sep-order-content { margin: 4px 0 0; color: var(--text-2); font-size: 12px; line-height: 18px; white-space: pre-wrap; overflow-wrap: anywhere; }
.sep-order-pending { color: #ad6800; }
/* 关联故障工单：单号行是折叠开关，完整视图（与故障审核页共用组件）接在下面 */
.sep-app-order { margin-top: 12px; padding-top: 12px; border-top: 1px dashed var(--border-2); }
.sep-app-order:first-of-type { margin-top: 0; padding-top: 0; border-top: 0; }
.sep-app-order-head {
  display: flex;
  width: 100%;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding: 0;
  border: 0;
  background: none;
  color: var(--text-1);
  font: inherit;
  font-size: 12px;
  line-height: 18px;
  text-align: left;
  cursor: pointer;
}
.sep-app-order-head span { flex: none; color: var(--color-primary); font-size: 11px; }
.sep-app-order p { margin: 4px 0 0; color: var(--text-1); font-size: 12px; line-height: 18px; white-space: pre-wrap; overflow-wrap: anywhere; }
/* 附件放大预览：与工单审核页同款，竖长图放宽后上下滚动 */
.sep-image-mask {
  position: fixed;
  z-index: calc(var(--z-modal) + 1);
  inset: 0;
  display: flex;
  flex-direction: column;
  background: rgba(0, 0, 0, .55);
}
.sep-preview-scroll { display: grid; flex: 1; min-height: 0; place-items: center; overflow: auto; }
.sep-preview-scroll.is-tall { place-items: start center; padding: 16px 0 40px; }
.sep-preview-scroll.is-tall .sep-preview-image { width: min(92vw, 1040px); max-height: none; }
.sep-preview-image { max-width: min(92vw, 1200px); max-height: 86vh; border-radius: 8px; box-shadow: var(--shadow-3); cursor: zoom-out; }
.sep-preview-close {
  position: fixed;
  top: 16px;
  right: 20px;
  width: 32px;
  height: 32px;
  border: 0;
  border-radius: 50%;
  background: #fff;
  color: var(--text-1);
  font-size: 14px;
  cursor: pointer;
}
.sep-operations { margin: 0 0 0 6px; padding: 0; list-style: none; }
.sep-operations li { position: relative; padding: 0 0 14px 16px; border-left: 1px solid var(--border-2); font-size: 12px; }
.sep-operations li:last-child { border-color: transparent; padding-bottom: 0; }
.sep-operations li::before { content: ''; position: absolute; left: -4px; top: 5px; width: 7px; height: 7px; border-radius: 50%; background: var(--color-primary); }
.sep-operation-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.sep-operation-head time { color: var(--text-3); font: 11px var(--font-mono, monospace); }
.sep-operations p { white-space: pre-wrap; margin: 2px 0 0; color: var(--text-1); overflow-wrap: anywhere; }
.sep-operations small { color: var(--text-3); }
/* 页签行：左边页签，右边事件状态（意见内容在时间线卡片顶部展示） */
.sep-tabbar { display: flex; flex: none; align-items: center; border-bottom: 1px solid var(--border-2); }
.sep-tabs { display: flex; min-width: 0; gap: 2px; }
.sep-tab {
  height: 30px;
  padding: 0 12px;
  border: 0;
  background: transparent;
  color: var(--text-2);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.sep-tab.is-active { color: var(--color-primary); font-weight: 600; box-shadow: inset 0 -2px 0 var(--color-primary); }
.sep-tab-meta { margin-left: auto; display: inline-flex; flex-wrap: wrap; justify-content: flex-end; align-items: center; gap: 6px; min-width: 0; }
.sep-status { flex: none; padding: 2px 8px; border-radius: 999px; background: var(--bg-hover); color: var(--text-2); font-size: 12px; }
.sep-status.is-pending { background: rgba(250, 173, 20, .16); color: #ad6800; }
.sep-status.is-working { background: var(--color-primary-bg); color: var(--color-primary-active); }
.sep-status.is-blocked { background: rgba(245, 34, 45, .12); color: #cf1322; }
.sep-status.is-done { color: var(--text-3); }
.sep-round-changes {
  display: flex; flex-wrap: wrap; gap: 4px 16px; padding: 7px 12px;
  background: #eef6ff; color: #164375; font-size: 13px; line-height: 1.5;
}
.sep-retry { color: #1757ab; background: transparent; border: 0; cursor: pointer; }
</style>

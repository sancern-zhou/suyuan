<template>
  <section :class="['sep-panel', { 'is-dragging': paneDragging }]" aria-label="智能事件研判工作台">
    <div v-if="loading && !detail" class="sep-state">正在加载事件…</div>
    <p v-else-if="error && !detail" class="sep-error" role="alert">
      {{ error }} <button type="button" class="sep-link" @click="load()">重试</button>
    </p>
    <div v-else-if="detail" class="sep-panes">
      <!-- 左栏：事件档案（与队列行同源的事实），右栏：事件脉络时序图。
           版式对齐故障工单审核工作台：左栏信息 → 工单 → 处置记录，右栏页签行只留「事件脉络」。 -->
      <aside class="sep-event-pane" aria-label="事件档案" :style="paneStyle">
        <div class="sep-pane-scroll">
          <header class="sep-title">
            <h3>{{ event.event_name || event.initial_event_name || event.event_id }}</h3>
            <p>{{ event.site_name || event.site_id || '未设置站点' }} · 发生 {{ timeText(event.latest_occurrence_time || event.event_start_time) }}</p>
          </header>

          <h5 class="sep-heading">事件信息</h5>
          <dl class="sep-facts is-rows">
            <div v-for="field in eventFacts" :key="field.label" :class="['sep-fact', { 'is-conflict': field.tone === 'conflict' }]">
              <dt>{{ field.label }}</dt>
              <dd>{{ field.value }}</dd>
            </div>
          </dl>

          <h5 class="sep-heading">告警内容<span v-if="alarmRows.length" class="sep-count">（{{ alarmRows.length }} 条<template v-if="alarmGroups.length > 1 && alarmGroups.length < alarmRows.length"> · 已归并为 {{ alarmGroups.length }} 组</template>）</span></h5>
          <ol v-if="alarmGroups.length" class="sep-alarms">
            <li v-for="group in alarmGroups" :key="group.key">
              <div class="sep-alarm-meta">
                <time>{{ timeText(group.rows[0].time) }}</time>
                <strong>{{ group.rows[0].type || '告警线索' }}</strong>
                <span v-if="group.count > 1" class="sep-alarm-count">×{{ group.count }}</span>
              </div>
              <p v-if="group.count === 1">{{ group.rows[0].content }}</p>
              <template v-else>
                <p v-for="(line, index) in group.summaries" :key="index">{{ line }}</p>
                <details class="sep-alarm-raw">
                  <summary>展开逐条（{{ group.count }} 条）</summary>
                  <ol>
                    <li v-for="alarm in group.rows" :key="alarm.key">
                      <div class="sep-alarm-meta"><time>{{ timeText(alarm.time) }}</time><strong>{{ alarm.type }}</strong></div>
                      <p>{{ alarm.content }}</p>
                    </li>
                  </ol>
                </details>
              </template>
            </li>
          </ol>
          <p v-else class="sep-empty">暂无具体告警内容</p>
          <div v-if="tagChips.length" class="sep-tags" aria-label="线索标签">
            <span class="sep-tag-title">线索标签</span>
            <span v-for="chip in tagChips" :key="chip.name" class="sep-chip" :title="chip.source">{{ chip.label }}</span>
          </div>

          <h5 class="sep-heading">工单</h5>
          <template v-if="dispatched">
            <dl class="sep-facts is-rows">
              <div v-for="field in dispatchedFacts" :key="field.label" class="sep-fact">
                <dt>{{ field.label }}</dt>
                <dd>{{ field.value }}</dd>
              </div>
            </dl>
            <template v-if="platformRecords.length">
              <p class="sep-flow-title">流转记录</p>
              <ol class="sep-flow">
                <li v-for="record in platformRecords" :key="record.operation_id">
                  <time>{{ timeText(record.created_at) }}</time>
                  <span>{{ record.summary }}</span>
                </li>
              </ol>
            </template>
          </template>
          <template v-else>
            <p class="sep-draft-note">系统已按事件预填待派发工单；在队列操作列点「派单」提交，内容可修改。</p>
            <dl class="sep-facts is-rows">
              <div v-for="field in draftFacts" :key="field.label" class="sep-fact">
                <dt>{{ field.label }}</dt>
                <dd>{{ field.value }}</dd>
              </div>
            </dl>
          </template>

          <template v-if="humanDecision">
            <h5 class="sep-heading">人工意见</h5>
            <dl class="sep-facts is-rows">
              <div class="sep-fact"><dt>结论</dt><dd>{{ humanDecisionLabel }}</dd></div>
              <div v-if="humanDecision.comment" class="sep-fact"><dt>意见</dt><dd>{{ humanDecision.comment }}</dd></div>
              <div class="sep-fact"><dt>时间</dt><dd>{{ timeText(humanDecision.occurred_at) }} · {{ humanDecision.actor?.username || '系统' }}</dd></div>
            </dl>
          </template>

          <h5 class="sep-heading">处置记录</h5>
          <ol v-if="operationRecords.length" class="sep-operations">
            <li v-for="record in operationRecords" :key="record.operation_id">
              <div class="sep-operation-head">
                <strong>{{ operationActionLabel(record.action) }}</strong>
                <time>{{ timeText(record.created_at) }}</time>
              </div>
              <p>{{ record.summary }}</p>
              <small>{{ record.actor?.username || '系统' }}</small>
            </li>
          </ol>
          <p v-else class="sep-empty">暂无处置记录</p>
        </div>
      </aside>
      <WidthResizer :is-dragging="paneDragging" @start-drag="startPaneDrag" @reset="resetPaneWidth" />

      <div class="sep-main-pane">
        <div class="sep-tabbar">
          <nav class="sep-tabs" role="tablist" aria-label="研判内容">
            <button type="button" role="tab" class="sep-tab is-active" aria-selected="true">事件脉络</button>
          </nav>
          <div class="sep-tab-meta">
            <span class="sep-suggestion" :class="`is-${review?.decision || 'pending'}`">AI · {{ decisionLabel }}</span>
            <span class="sep-status" :class="statusClass" role="status">{{ statusLabel }}</span>
            <button type="button" class="sep-opinion" @click="openOpinion">完整意见</button>
          </div>
        </div>
        <p v-if="error" class="sep-error" role="alert">{{ error }}</p>
        <JiangsuSmartEventTimeline
          :key="`${event.event_id}:${review?.version || 0}`"
          :event="event"
          :review="review"
          :evidence-package="event.evidence_package"
        />
      </div>
    </div>

    <!-- 完整意见：研判结论全文、分项依据、轮次记录与未挂到节点上的解读 -->
    <Teleport to="body">
      <div
        v-if="opinionOpen"
        class="sep-dialog-overlay"
        @click.self="closeOpinion()"
        @keydown.esc.stop.prevent="closeOpinion()"
        @keydown.tab="trapOpinionFocus"
      >
        <section ref="opinionRoot" class="sep-dialog" role="dialog" aria-modal="true" aria-labelledby="sep-opinion-title" tabindex="-1">
          <header class="sep-dialog-heading">
            <div>
              <strong id="sep-opinion-title">完整意见</strong>
              <small>{{ event.event_name }} · {{ review ? `审核版本 v${review.version}` : '尚无审核记录' }}</small>
            </div>
            <button ref="opinionClose" type="button" class="sep-close" aria-label="关闭完整意见" @click="closeOpinion()">×</button>
          </header>
          <div class="sep-dialog-body">
            <section class="sep-opinion-section">
              <h4>研判结论</h4>
              <MarkdownRenderer v-if="opinion.summary" :content="opinion.summary" :streaming="false" />
              <p v-else class="sep-empty">本轮研判没有留下结论文本。</p>
            </section>
            <section v-if="opinion.conclusion.length" class="sep-opinion-section">
              <h4>事件结论</h4>
              <dl class="sep-facts is-rows">
                <div v-for="field in opinion.conclusion" :key="field.key" class="sep-fact">
                  <dt>{{ field.label }}</dt>
                  <dd>{{ field.value }}</dd>
                </div>
              </dl>
            </section>
            <section v-if="opinion.comment" class="sep-opinion-section">
              <h4>人工复核建议</h4>
              <MarkdownRenderer :content="opinion.comment" :streaming="false" />
            </section>
            <section v-if="opinion.levelBasis" class="sep-opinion-section">
              <h4>等级依据</h4>
              <MarkdownRenderer :content="opinion.levelBasis" :streaming="false" />
            </section>
            <section v-if="opinion.analyses.length" class="sep-opinion-section">
              <h4>数据分析</h4>
              <div v-for="item in opinion.analyses" :key="item.key">
                <h5>{{ item.label }}</h5>
                <MarkdownRenderer :content="item.value" :streaming="false" />
              </div>
            </section>
            <section v-if="opinion.actions.length" class="sep-opinion-section">
              <h4>处置建议</h4>
              <ol class="sep-opinion-list">
                <li v-for="(action, index) in opinion.actions" :key="index">{{ action }}</li>
              </ol>
            </section>
            <section v-if="opinion.checks.length" class="sep-opinion-section">
              <h4>核验记录</h4>
              <div v-for="(check, index) in opinion.checks" :key="index">
                <h5>{{ check.name }}<template v-if="check.status"> · {{ checkStatuses[check.status] || check.status }}</template></h5>
                <MarkdownRenderer v-if="check.basis" :content="check.basis" :streaming="false" />
                <p v-if="(check.missing_evidence || []).length" class="sep-missing">缺口：{{ check.missing_evidence.join('、') }}</p>
              </div>
            </section>
            <section v-if="opinion.history" class="sep-opinion-section">
              <h4>历史对照</h4>
              <MarkdownRenderer :content="opinion.history" :streaming="false" />
            </section>
            <section v-if="opinion.continuity.length" class="sep-opinion-section">
              <h4>连续性判断</h4>
              <dl class="sep-facts is-rows">
                <div v-for="field in opinion.continuity" :key="field.label" class="sep-fact">
                  <dt>{{ field.label }}</dt>
                  <dd>{{ field.value }}</dd>
                </div>
              </dl>
            </section>
            <!-- 没被上方专属区块覆盖的事实（存量自由区块、无 key 字段、证据标签、无数据影响时的分析） -->
            <section v-if="opinion.extras.length" class="sep-opinion-section">
              <h4>其他说明</h4>
              <details class="sep-extras">
                <summary>展开其余说明（{{ opinion.extras.length }} 个区块）</summary>
                <div v-for="group in opinion.extras" :key="group.title">
                  <h5 v-if="group.title">{{ group.title }}</h5>
                  <dl class="sep-facts is-rows">
                    <div v-for="(field, index) in group.fields" :key="index" class="sep-fact">
                      <dt>{{ field.label }}</dt>
                      <dd>{{ field.value }}</dd>
                    </div>
                  </dl>
                </div>
              </details>
            </section>
            <section v-if="judgmentHistory.length" class="sep-opinion-section">
              <h4>研判轮次记录（共 {{ judgmentRounds }} 轮）</h4>
              <ol class="sep-history">
                <li v-for="item in judgmentHistory" :key="`${item.round}-${item.archived_at}`">
                  <strong>第 {{ item.round }} 轮</strong>
                  <time>{{ timeText(item.completed_at || item.archived_at) }}</time>
                  <MarkdownRenderer :content="item.final_response" :streaming="false" />
                </li>
              </ol>
            </section>
          </div>
        </section>
      </div>
    </Teleport>
  </section>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import MarkdownRenderer from '@/components/MarkdownRenderer.vue'
import WidthResizer from '@/components/reactAnalysis/WidthResizer.vue'
import { getJiangsuSmartEventWorkbench } from '@/services/jiangsuSmartEventsApi.js'
import { eventAlarmRows, groupAlarmRows } from './jiangsuEventAlarms.js'
import { jiangsuOpinionGroups, jiangsuSystemAssessment } from './jiangsuJudgmentPresentation.js'
import { REVIEW_DECISION_LABELS } from './jiangsuReviewWorkbenchQueue.js'
import JiangsuSmartEventTimeline from './JiangsuSmartEventTimeline.vue'
import { fmtDayClock, toTime } from './jiangsuWorkOrderTimeline.js'
import { createPaneWidthPreference } from './jiangsuWorkbenchPaneWidth.js'
import {
  buildSmartEventNodes, operationActionLabel, smartEventNarrative,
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
const opinionOpen = ref(false)
const opinionRoot = ref(null)
const opinionClose = ref(null)
let opinionTrigger = null
let opinionBodyOverflow = ''
let loadSeq = 0

const event = computed(() => detail.value?.event || {})
const review = computed(() => detail.value?.review || null)
const operationRecords = computed(() => [...(Array.isArray(event.value.operation_records) ? event.value.operation_records : [])]
  .sort((left, right) => String(right.created_at || '').localeCompare(String(left.created_at || ''))))
const dispatchRecord = computed(() => [...operationRecords.value].reverse().find(record => record.action === 'dispatch_order') || null)
const platformRecords = computed(() => [...operationRecords.value].reverse()
  .filter(record => record.action === 'platform_dispatch' || record.action === 'platform_order_sync'))
const dispatched = computed(() => Boolean(event.value.platform_order_code || dispatchRecord.value))
const humanDecision = computed(() => review.value?.human_decision || null)
const alarmRows = computed(() => eventAlarmRows(event.value))
const alarmGroups = computed(() => groupAlarmRows(alarmRows.value))
const judgment = computed(() => event.value.ai_judgment || null)
const judgmentText = computed(() => judgment.value?.final_response || '')
const judgmentHistory = computed(() => (Array.isArray(event.value.judgment_history) ? event.value.judgment_history : []))
const judgmentRounds = computed(() => judgmentHistory.value.length + (judgment.value?.final_response ? 1 : 0))
const checkStatuses = { pass: '通过', fail: '未通过', uncertain: '不确定', not_applicable: '不适用' }
const opinion = computed(() => jiangsuOpinionGroups(review.value, {
  structured: event.value.ai_structured_judgment,
  finalResponse: judgmentText.value,
  remaining: sections => smartEventNarrative(sections, buildSmartEventNodes({
    event: event.value, review: review.value, evidencePackage: event.value.evidence_package
  })).rest
}))
const systemAssessment = computed(() => jiangsuSystemAssessment(event.value))
const statusLabel = computed(() => props.item?.row?.status || event.value.event_status || '待复核')
const statusClass = computed(() => ({
  review: 'is-pending', working: 'is-working', blocked: 'is-blocked', done: 'is-done',
}[props.item?.stage] || 'is-pending'))
const decisionLabel = computed(() => REVIEW_DECISION_LABELS[review.value?.decision] || review.value?.decision || '待研判')
const humanDecisionLabel = computed(() => ({ confirm: '确认归档', reject: '退回重研' }[humanDecision.value?.action] || humanDecision.value?.action || '-'))
const urgencyLabel = value => ({ Normal: '一般', Middle: '中等', Urgent: '紧急' }[value] || value || '-')
const draft = computed(() => event.value.dispatch_draft || {})

const eventFacts = computed(() => [
  { label: '站点', value: [event.value.site_name, event.value.site_id].filter(Boolean).join(' / ') || '-' },
  { label: '发生时间', value: timeText(event.value.latest_occurrence_time || event.value.event_start_time) },
  { label: '事件时段', value: [timeText(event.value.event_start_time), timeText(event.value.event_end_time)].filter(Boolean).join(' ~ ') || '-' },
  { label: '初始事件名', value: event.value.initial_event_name || '-' },
  { label: '告警类型', value: event.value.source_alarm_rule_type || event.value.primary_clue_tag || '待识别' },
  { label: '线索数量', value: event.value.clue_count || alarmRows.value.length || '-' },
  { label: 'AI 事件类型', value: event.value.ai_event_type || '待研判' },
  { label: '建议等级', value: event.value.ai_suggested_level || '待定' },
  { label: '数据影响', value: event.value.ai_data_impact || '—' },
  ...(systemAssessment.value ? [systemAssessment.value.row] : []),
  ...(systemAssessment.value?.conflict ? [{ ...systemAssessment.value.conflict, tone: 'conflict' }] : []),
  { label: '研判轮次', value: judgmentRounds.value || '待研判' },
  { label: '审核版本', value: review.value?.version ? `v${review.value.version}` : '-' },
])
const draftFacts = computed(() => [
  { label: '报警类型', value: draft.value.order_type_label || draft.value.order_type || '-' },
  { label: '紧急程度', value: urgencyLabel(draft.value.urgency_type) },
  { label: '工单标题', value: draft.value.title || '-' },
  { label: '工单内容', value: draft.value.description || '-' },
])
const dispatchedFacts = computed(() => {
  const record = dispatchRecord.value?.details || {}
  return [
    { label: '报警类型', value: event.value.platform_order_type_label || record.order_type || '-' },
    { label: '紧急程度', value: urgencyLabel(record.urgency_type) },
    { label: '平台工单号', value: event.value.platform_order_code || '回查中' },
    { label: '派单时间', value: dispatchRecord.value ? timeText(dispatchRecord.value.created_at) : '-' },
    { label: '工单标题', value: record.title || draft.value.title || '-' },
    { label: '工单内容', value: record.description || draft.value.description || '-' },
  ]
})
// 线索标签：按名称归并计数，来源作为悬停说明；没有标签时退到主线索
const tagChips = computed(() => {
  const groups = new Map()
  for (const tag of event.value.clue_tags || []) {
    const name = String(tag?.tag_name || '').trim()
    if (!name) continue
    const entry = groups.get(name) || { name, count: 0, source: tag?.tag_source || '' }
    entry.count += 1
    groups.set(name, entry)
  }
  if (!groups.size && (event.value.primary_clue_tag || event.value.source_alarm_rule_type)) {
    const name = event.value.primary_clue_tag || event.value.source_alarm_rule_type
    groups.set(name, { name, count: 1, source: '' })
  }
  return [...groups.values()].map(entry => ({ ...entry, label: entry.count > 1 ? `${entry.name} ×${entry.count}` : entry.name }))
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
  } catch (cause) {
    if (seq !== loadSeq) return
    error.value = cause?.message || '事件详情加载失败'
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

function openOpinion(event) {
  opinionTrigger = event?.currentTarget || document.activeElement
  if (!opinionOpen.value) opinionBodyOverflow = document.body.style.overflow
  opinionOpen.value = true
  document.body.style.overflow = 'hidden'
  nextTick(() => opinionClose.value?.focus({ preventScroll: true }))
}
function closeOpinion(restoreFocus = true) {
  if (!opinionOpen.value) return
  const trigger = opinionTrigger
  opinionTrigger = null
  opinionOpen.value = false
  document.body.style.overflow = opinionBodyOverflow
  if (restoreFocus) nextTick(() => trigger?.isConnected && trigger.focus({ preventScroll: true }))
}
function trapOpinionFocus(event) {
  const root = opinionRoot.value
  if (!root) return
  const focusable = [...root.querySelectorAll('button:not([disabled]), summary, [href], [tabindex]:not([tabindex="-1"])')]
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
// 队列刷新（行状态、审核版本、更新时间变化）或动作后重新取详情，右栏时序图随版本重建
watch(() => [props.eventId, props.item?.row?.updated_at, props.item?.row?.review_version, props.item?.row?.status], ([eventId], [previous]) => {
  if (eventId !== previous) {
    detail.value = null
    void load()
    return
  }
  void load({ quiet: true })
})
watch(opinionOpen, value => { if (!value) document.body.style.overflow = opinionBodyOverflow })
onBeforeUnmount(() => {
  if (opinionOpen.value) document.body.style.overflow = opinionBodyOverflow
})
</script>

<style scoped>
.sep-panel {
  display: flex;
  flex: 1 1 0%;
  flex-direction: column;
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
.sep-count { color: var(--text-3); font-size: 11px; font-weight: 400; }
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
/* 系统初判与 AI 数据影响相左的冲突行：红字提示请人工复核 */
.sep-fact.is-conflict dd { color: #cf1322; }
.sep-alarms { margin: 0; padding: 0 0 0 16px; font-size: 12px; }
.sep-alarms > li { margin: 0 0 8px; }
.sep-alarm-meta { display: flex; align-items: baseline; gap: 8px; color: var(--text-2); }
.sep-alarm-meta time { flex: none; color: var(--text-3); font: 11px var(--font-mono, monospace); }
.sep-alarm-count { color: var(--text-3); }
.sep-alarms p { margin: 3px 0 0; color: var(--text-1); line-height: 18px; overflow-wrap: anywhere; }
.sep-alarm-raw { margin-top: 4px; color: var(--text-3); }
.sep-alarm-raw ol { margin: 4px 0 0; padding-left: 16px; }
.sep-alarm-raw p { color: var(--text-2); }
.sep-tags { display: flex; flex-wrap: wrap; align-items: center; gap: 5px; margin-top: 8px; }
.sep-tag-title { color: var(--text-3); font-size: 11px; }
.sep-chip { padding: 1px 7px; border-radius: 999px; background: #eef4fb; color: #2b5f9e; font-size: 11px; line-height: 17px; }
.sep-empty { margin: 4px 0; color: var(--text-3); font-size: 12px; }
.sep-draft-note { margin: 0 0 6px; color: var(--text-3); font-size: 11px; line-height: 17px; }
.sep-flow-title { margin: 10px 0 4px; color: var(--text-2); font-size: 12px; }
.sep-flow { margin: 0; padding: 0 0 0 16px; font-size: 12px; }
.sep-flow li { margin: 3px 0; color: var(--text-1); }
.sep-flow time { margin-right: 6px; color: var(--text-3); font: 11px var(--font-mono, monospace); }
.sep-operations { margin: 0; padding: 0; list-style: none; }
.sep-operations li { padding: 6px 0; border-top: 1px dashed var(--border-1, #eef2f7); font-size: 12px; }
.sep-operation-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.sep-operation-head time { color: var(--text-3); font: 11px var(--font-mono, monospace); }
.sep-operations p { margin: 2px 0 0; color: var(--text-1); overflow-wrap: anywhere; }
.sep-operations small { color: var(--text-3); }
/* 页签行：左边页签，右边 AI 建议、状态与「完整意见」入口 */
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
.sep-suggestion { flex: none; padding: 2px 7px; border-radius: 4px; background: var(--bg-container); color: var(--text-2); font-size: 12px; font-weight: 600; white-space: nowrap; }
.sep-suggestion.is-approve { background: #e5f3f7; color: #1a6582; }
.sep-suggestion.is-reject { background: #fcece9; color: #a52e2a; }
.sep-suggestion.is-needs_evidence, .sep-suggestion.is-needs_action { background: #fff3d9; color: #875509; }
.sep-status { flex: none; padding: 2px 8px; border-radius: 999px; background: var(--bg-hover); color: var(--text-2); font-size: 12px; }
.sep-status.is-pending { background: rgba(250, 173, 20, .16); color: #ad6800; }
.sep-status.is-working { background: var(--color-primary-bg); color: var(--color-primary-active); }
.sep-status.is-blocked { background: rgba(245, 34, 45, .12); color: #cf1322; }
.sep-status.is-done { color: var(--text-3); }
.sep-opinion {
  height: 26px;
  padding: 0 10px;
  border: 1px solid var(--border-3);
  border-radius: var(--radius-sm);
  background: var(--bg-container);
  color: var(--text-2);
  font-size: 12px;
  cursor: pointer;
}
.sep-opinion:hover { border-color: var(--color-primary); color: var(--color-primary); }
.sep-dialog-overlay {
  position: fixed;
  inset: 0;
  z-index: 10000;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(15, 35, 59, .46);
}
.sep-dialog {
  display: flex;
  flex-direction: column;
  box-sizing: border-box;
  width: min(880px, 100%);
  max-height: calc(100vh - 48px);
  overflow: hidden;
  border: 1px solid #c8d7e8;
  border-radius: 10px;
  background: var(--bg-container, #fff);
  box-shadow: 0 20px 60px rgba(15, 35, 59, .28);
}
.sep-dialog-heading {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 13px 18px;
  border-bottom: 1px solid var(--border-2, #e3eaf2);
}
.sep-dialog-heading > div { display: grid; gap: 4px; min-width: 0; }
.sep-dialog-heading strong { color: var(--text-1); font-size: 16px; }
.sep-dialog-heading small { color: var(--text-3); font-size: 12px; overflow-wrap: anywhere; }
.sep-close { display: grid; place-items: center; min-width: 26px; height: 26px; padding: 0; border: 0; border-radius: 4px; background: transparent; color: var(--text-2); font: 18px/1 sans-serif; cursor: pointer; }
.sep-close:hover { background: var(--bg-muted); }
.sep-dialog-body { min-height: 0; padding: 16px 18px 18px; overflow: auto; }
.sep-opinion-section { margin-bottom: 16px; }
.sep-opinion-section h4 { margin: 0 0 8px; color: var(--text-1); font-size: 14px; }
.sep-opinion-section h5 { margin: 10px 0 4px; color: var(--text-2); font-size: 13px; }
.sep-opinion-list { margin: 0; padding: 0 0 0 16px; color: var(--text-1); font-size: 12px; line-height: 20px; }
.sep-missing { margin: 2px 0 0; color: #ad6800; font-size: 12px; }
/* 其他说明：默认收起，展开后按原区块标题分组展示存量字段 */
.sep-extras > summary { margin-bottom: 4px; color: var(--text-2); font-size: 12px; cursor: pointer; }
.sep-extras > summary:hover { color: var(--color-primary); }
.sep-history { margin: 0; padding: 0 0 0 16px; font-size: 12px; }
.sep-history li { margin: 0 0 12px; }
.sep-history time { margin-left: 8px; color: var(--text-3); }
@media (max-width: 680px) {
  .sep-dialog-overlay { padding: 8px; }
  .sep-dialog { max-height: calc(100vh - 16px); }
  .sep-dialog-heading { padding: 10px 12px; }
  .sep-dialog-body { padding: 12px; }
}
</style>

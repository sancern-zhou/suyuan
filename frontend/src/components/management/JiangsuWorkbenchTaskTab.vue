<template>
  <section ref="rootRef" class="wb-task-tab" aria-label="任务执行详情">
    <p v-if="loading" class="wb-task-state">正在加载执行记录…</p>
    <div v-else-if="error" class="wb-task-state is-error" role="alert">
      <span>{{ error }}</span>
      <button type="button" @click="load">重试</button>
    </div>
    <p v-else-if="!rounds.length" class="wb-task-state">暂无关联的研判任务</p>
    <ol v-else class="wb-task-rounds">
      <li
        v-for="round in rounds"
        :key="round.key"
        :class="['wb-task-round', { 'is-source': round.isSource, 'is-focused': round.key === focusKey }]"
        :data-round-key="round.key"
      >
        <header class="wb-task-round-head">
          <strong>{{ isEvent ? `第 ${round.index} 轮` : '本次审核的来源执行' }}</strong>
          <span v-if="round.isSource && isEvent" class="wb-task-tag">本轮审核来源</span>
          <span :class="['wb-task-status', `is-${statusKey(round)}`]">{{ statusText(round) }}</span>
        </header>
        <p class="wb-task-meta">
          <time>{{ displayTime(round.time) }}</time>
          <template v-if="round.attempts"> · 已自动尝试 {{ round.attempts }} 次</template>
          <template v-if="round.retryExhausted"> · 已达重试上限，请人工处理</template>
          <template v-else-if="round.nextRetryAt"> · 下次重试 {{ displayTime(round.nextRetryAt) }}</template>
        </p>
        <p v-if="briefOf(round)" class="wb-task-brief">{{ briefOf(round) }}</p>

        <div v-if="round.record" class="wb-task-actions">
          <a v-if="reportUrl(round.record)" :href="reportUrl(round.record)" target="_blank" rel="noopener">查看报告</a>
          <button
            v-if="round.record.has_broadcast"
            type="button"
            :aria-expanded="broadcastKey === round.key"
            @click="toggleBroadcast(round.key)"
          >广播内容</button>
          <details v-if="round.record.has_report" class="wb-task-downloads" @toggle="loadFormats(round.record, $event)">
            <summary>下载</summary>
            <div class="wb-task-download-list">
              <a
                v-for="format in formatsOf(round.record)"
                :key="format.format"
                :href="downloadUrl(format.url, round.record)"
                :download="format.filename"
              >{{ format.label }}</a>
              <span v-if="formatNote(round.record)">{{ formatNote(round.record) }}</span>
            </div>
          </details>
        </div>
        <p v-else-if="round.lookupFailed" class="wb-task-missing">执行记录暂时取不到。</p>
        <p v-else-if="round.executionId" class="wb-task-missing">没有取到这一轮的执行记录。</p>

        <div v-if="broadcastKey === round.key && round.record" class="wb-task-broadcast">
          <p>{{ round.record.broadcast_message || '暂无广播正文' }}</p>
          <img v-for="image in broadcastImages(round.record)" :key="image" :src="image" alt="广播图片" />
        </div>
      </li>
    </ol>
  </section>
</template>

<script setup>
// 工作台右区"任务执行详情"页签：产出本次审核的那一次执行，以及（智能事件）全部研判轮次。
// 现有的任务执行工作区是按调度任务列全部执行记录的宽表格，放进侧栏既挤又会混入别的站点、
// 别的事件的记录，所以这里按当前工作项取数，用窄栏里的轮次列表呈现。
import { computed, nextTick, ref, watch } from 'vue'
import { gatewayUrl } from '@/auth/http.js'
import { useScheduledTasksStore } from '@/stores/scheduledTasks'
import { executionStatusMeta } from './scheduledTaskActions.js'
import { listJiangsuSmartEventTasks } from '@/services/jiangsuSmartEventsApi.js'
import { buildRounds, findExecution } from './jiangsuWorkbenchTaskRounds.js'

const props = defineProps({
  item: { type: Object, required: true },
  // 从主工作面"关联任务"的某一张卡片进入时，随带的那一张任务卡片
  payload: { type: Object, default: null }
})

const store = useScheduledTasksStore()
const rootRef = ref(null)
const rounds = ref([])
const loading = ref(false)
const error = ref('')
const broadcastKey = ref('')
const formats = ref({})
const formatsFailed = ref({})
let loadSeq = 0

const isEvent = computed(() => props.item.kind === 'smart_event')
const focusKey = computed(() => props.payload?.task_id || null)

// 任务卡片上的状态是中文业务状态；没有卡片时（工单审核）用执行记录的状态。
const CARD_STATUS_KEYS = { 已完成: 'success', 执行失败: 'failed', 执行中: 'running' }
const statusText = round => round.status || executionStatusMeta(round.record?.status).label
const statusKey = round => (CARD_STATUS_KEYS[round.status]
  || (round.status ? 'pending' : executionStatusMeta(round.record?.status).key))

const displayTime = value => {
  if (!value) return '时间未知'
  const time = new Date(value)
  if (Number.isNaN(time.getTime())) return String(value)
  return time.toLocaleString('zh-CN', {
    year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false
  })
}
// 轮次卡片上只有一句摘要；完整的研判结论与报告不在这个窄栏里展开。
const briefOf = round => {
  const text = String(round.record?.conclusion || round.summary || '').trim()
  return text.length > 300 ? `${text.slice(0, 300)}…` : text
}
const reportUrl = record => (record.has_report && record.report_preview_url ? gatewayUrl(record.report_preview_url) : '')
// 下载与图片接口认预览票据（<a>/<img> 带不上登录头）。
const withTicket = (url, record) => {
  const target = gatewayUrl(url)
  if (!record.preview_ticket) return target
  return `${target}${target.includes('?') ? '&' : '?'}preview_ticket=${encodeURIComponent(record.preview_ticket)}`
}
const downloadUrl = (url, record) => withTicket(url, record)
const broadcastImages = record => (record.broadcast_image_urls || []).map(url => withTicket(url, record))

const toggleBroadcast = key => {
  broadcastKey.value = broadcastKey.value === key ? '' : key
}
const formatsOf = record => formats.value[record.execution_id] || []
// 下载列表展开后才取；取之前、取不到、取到但为空，三种情况在列表里各有说法。
const formatNote = record => {
  const id = record.execution_id
  if (formatsFailed.value[id]) return '下载列表取不到'
  if (!(id in formats.value)) return '正在读取…'
  return formats.value[id].length ? '' : '没有可下载的文档'
}
async function loadFormats(record, event) {
  const id = record.execution_id
  if (!event.target.open || id in formats.value || formatsFailed.value[id]) return
  try {
    formats.value = { ...formats.value, [id]: await store.fetchTaskReportFormats(id) }
  } catch {
    formatsFailed.value = { ...formatsFailed.value, [id]: true }
  }
}

async function load() {
  const seq = ++loadSeq
  loading.value = true
  error.value = ''
  broadcastKey.value = ''
  try {
    const cards = isEvent.value ? (await listJiangsuSmartEventTasks({ event_id: props.item.subjectId })).tasks || [] : []
    const loaded = await buildRounds({
      item: props.item,
      cards,
      findRecord: args => findExecution(options => store.fetchTaskResults(options), args)
    })
    if (seq !== loadSeq) return
    rounds.value = loaded
  } catch (cause) {
    if (seq !== loadSeq) return
    error.value = cause?.message || String(cause)
  } finally {
    if (seq === loadSeq) loading.value = false
  }
  await nextTick()
  rootRef.value?.querySelector('.is-focused')?.scrollIntoView({ block: 'nearest' })
}

// 页签开着的时候又从另一张卡片进入：随带的上下文变了，定位到新的那一轮。
watch(focusKey, async () => {
  await nextTick()
  rootRef.value?.querySelector('.is-focused')?.scrollIntoView({ block: 'nearest' })
})

load()
</script>

<style scoped>
.wb-task-tab {
  padding: 12px;
  color: var(--text-1);
  font-size: 13px;
  line-height: 1.6;
}

.wb-task-state {
  margin: 0;
  padding: 24px 12px;
  color: var(--text-3);
  text-align: center;
}

.wb-task-state.is-error {
  color: var(--color-danger);
}

.wb-task-state button {
  height: 24px;
  margin-left: 8px;
  padding: 0 10px;
  border: 1px solid currentColor;
  border-radius: var(--radius-sm);
  background: transparent;
  color: inherit;
  cursor: pointer;
}

.wb-task-rounds {
  display: grid;
  gap: 10px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.wb-task-round {
  padding: 10px 12px;
  border: 1px solid var(--border-2);
  border-radius: var(--radius-md);
  background: var(--bg-container);
}

.wb-task-round.is-source {
  border-color: var(--color-primary);
}

/* 从"关联任务"的某张卡片进入时定位到的那一轮，与队列选中行同款的标记 */
.wb-task-round.is-focused {
  background: var(--color-primary-bg);
  box-shadow: inset 3px 0 0 var(--color-primary);
}

.wb-task-round-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.wb-task-tag {
  padding: 0 6px;
  border-radius: var(--radius-pill);
  background: var(--color-primary-bg);
  color: var(--color-primary);
  font-size: 12px;
  line-height: 18px;
}

.wb-task-status {
  margin-left: auto;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-2);
}

.wb-task-status.is-success {
  color: #16803c;
}

.wb-task-status.is-failed,
.wb-task-status.is-timeout,
.wb-task-status.is-cancelled {
  color: var(--color-danger);
}

.wb-task-status.is-running {
  color: var(--color-primary);
}

.wb-task-meta {
  margin: 4px 0 0;
  color: var(--text-3);
  font-size: 12px;
}

.wb-task-brief {
  margin: 6px 0 0;
  color: var(--text-2);
  white-space: pre-wrap;
  word-break: break-word;
}

.wb-task-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
}

.wb-task-actions > a,
.wb-task-actions > button,
.wb-task-downloads summary {
  display: inline-flex;
  align-items: center;
  height: 26px;
  padding: 0 10px;
  border: 1px solid var(--border-3);
  border-radius: var(--radius-sm);
  background: var(--bg-container);
  color: var(--text-2);
  font-size: 12px;
  text-decoration: none;
  cursor: pointer;
  list-style: none;
}

.wb-task-downloads summary::-webkit-details-marker {
  display: none;
}

.wb-task-downloads[open] {
  flex-basis: 100%;
}

.wb-task-downloads[open] summary {
  border-color: var(--color-primary);
  color: var(--color-primary);
}

.wb-task-download-list {
  display: grid;
  gap: 6px;
  padding: 8px 0 0;
  font-size: 12px;
}

.wb-task-download-list span {
  color: var(--text-3);
}

.wb-task-download-list a {
  color: var(--color-primary);
  text-decoration: none;
}

.wb-task-missing {
  margin: 8px 0 0;
  color: var(--text-3);
  font-size: 12px;
}

.wb-task-broadcast {
  margin-top: 8px;
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--bg-muted);
}

.wb-task-broadcast p {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
}

.wb-task-broadcast img {
  display: block;
  max-width: 100%;
  margin-top: 8px;
  border: 1px solid var(--border-2);
  border-radius: var(--radius-sm);
}
</style>

<template>
  <section class="wbc" :aria-label="title">
    <header class="wbc-header">
      <div class="wbc-heading">
        <span class="wbc-status" :class="{ running }"></span>
        <div class="wbc-titles">
          <strong>{{ title }}</strong>
          <span class="wbc-item" :title="itemTitle">{{ itemTitle }}</span>
        </div>
      </div>
      <div class="wbc-actions">
        <button type="button" title="新建对话" aria-label="新建对话" @click="newConversation"><Plus :size="18" /></button>
        <button v-if="canExpand" type="button" title="展开到对话区" aria-label="展开到对话区" @click="expand"><Maximize2 :size="17" /></button>
        <button type="button" title="收起（Esc）" aria-label="收起对话浮窗" @click="$emit('close')"><ChevronDown :size="19" /></button>
      </div>
    </header>
    <p v-if="error" class="wbc-error" role="alert">{{ error }}<button type="button" @click="error = ''">知道了</button></p>
    <p v-if="policy.readOnly" class="wbc-notice">{{ policy.notice }}</p>
    <p v-if="queueTargetChanged" class="wbc-notice" role="status">
      目标工作项或审核版本已变化，排队消息已暂停；请核对当前对象后重新确认。
    </p>

    <div ref="listRef" class="wbc-messages" @scroll="onScroll">
      <p v-if="!views.length" class="wbc-empty">{{ emptyText }}</p>
      <ConversationMessageList v-else :views="views" :chart-resources="chartResources" />
    </div>
    <p v-if="progress || queuedCount" class="wbc-progress" aria-live="polite">
      <span>{{ progress }}</span>
      <span v-if="queuedCount">已排队 {{ queuedCount }} 条，回答完成后自动发送</span>
    </p>

    <form class="wbc-composer" @submit.prevent="send">
      <textarea
        ref="inputRef"
        v-model="draft"
        rows="1"
        :placeholder="placeholder"
        :disabled="policy.readOnly"
        aria-label="向智能体提问"
        @keydown="onKeydown"
        @input="resizeInput"
      ></textarea>
      <button v-if="running" type="button" class="wbc-button" @click="stop">停止</button>
      <button v-else type="submit" class="wbc-button is-primary" :disabled="!draft.trim()">发送</button>
    </form>

    <AgentInteractionDialog
      :interaction="state?.pendingInteraction || null"
      :resolving="interactionResolving"
      @resolve="resolveInteraction"
      @close="resolveInteraction({ decision: 'reject' })"
    />
  </section>
</template>

<script setup>
import { computed, getCurrentInstance, nextTick, onMounted, ref, watch } from 'vue'
import { ChevronDown, Maximize2, Plus } from 'lucide-vue-next'
import ConversationMessageList from '@/components/ConversationMessageList.vue'
import AgentInteractionDialog from '@/components/reactAnalysis/dialogs/AgentInteractionDialog.vue'
import { useReactStore } from '@/stores/reactStore.js'
import { useConversationActions } from '@/composables/reactAnalysis/useConversationActions.js'
import { getSessionResources } from '@/api/session'
import { indexInlineChartResources } from '@/services/inlineChartResources.js'
import {
  isSendKey,
  prepareConversationState,
  progressText,
  resolveConversationState,
  toMessageViews
} from './workbenchConversation.js'

// 工作台对话浮窗的内容：与场景声明的那个智能体对话，会话是该模式的当前会话（与助手浮窗同一机制）。
// 对话跨工作项延续；每条消息随带当前工作项的事实（workItem），由宿主算好传入。
const props = defineProps({
  agentMode: { type: String, required: true },
  title: { type: String, default: '对话' },
  // 当前工作项的标题，只用于展示。
  itemTitle: { type: String, default: '' },
  workItem: { type: Object, default: null }
})
const emit = defineEmits(['close'])

const store = useReactStore()
prepareConversationState(store, props.agentMode)
const state = computed(() => resolveConversationState(store, props.agentMode))
const { handleSend, currentConversationPolicy: policy } = useConversationActions(store, {
  getState: () => state.value,
  preserveCurrentMode: true,
  onSettled: () => { void refreshResources() }
})

const error = ref('')
const interactionResolving = ref(false)
const chartResources = ref(new Map())
const listRef = ref(null)
const inputRef = ref(null)
const stickToBottom = ref(true)

// 草稿存在会话状态上（与输入框一致）：换个工作项再回来、或者关掉浮窗再打开，草稿还在。
const draft = computed({
  get: () => state.value?.currentMessage || '',
  set: value => { if (state.value) state.value.currentMessage = value }
})
const running = computed(() => Boolean(state.value?.isAnalyzing))
const queuedCount = computed(() => state.value?.pendingUserInputs?.length || 0)
// 目标失效导致队列暂停：浮窗内必须可见，不能只留在内部状态里。
const queueTargetChanged = computed(() => Boolean(
  state.value?.queuePaused && state.value?.queuePausedReason === 'work_item_changed'
))
const progress = computed(() => progressText(state.value))
const views = computed(() => toMessageViews(state.value?.messages, chartResources.value))
const placeholder = '就当前工作项提问（Enter 发送，Shift+Enter 换行）'
const emptyText = '可以直接提问，例如：这个事件的研判结论是怎么得出的？依据是哪些？'
// 没有路由器时（端到端测试直接挂载骨架）没有可以展开到的对话区，不提供这个入口。
const router = getCurrentInstance()?.appContext.config.globalProperties.$router
const canExpand = computed(() => Boolean(router && state.value?.sessionId))

let resourceSeq = 0
async function refreshResources() {
  const sessionId = state.value?.sessionId
  const seq = ++resourceSeq
  if (!sessionId) {
    chartResources.value = new Map()
    return
  }
  try {
    const payload = await getSessionResources(sessionId)
    if (seq !== resourceSeq || state.value?.sessionId !== sessionId) return
    chartResources.value = indexInlineChartResources(payload?.resources || [], 'sessions', sessionId)
  } catch (failure) {
    // 资源取不到只影响内联图表的显示，对话本身照常进行。
    console.warn('[workbench-conversation] 会话资源读取失败:', failure)
  }
}

function onScroll() {
  const list = listRef.value
  if (!list) return
  stickToBottom.value = list.scrollHeight - list.scrollTop - list.clientHeight < 48
}
async function scrollToEnd() {
  await nextTick()
  const list = listRef.value
  // 用户往上翻看旧消息时不把视图拽回底部。
  if (list && stickToBottom.value) list.scrollTop = list.scrollHeight
}
watch(() => [views.value.length, views.value.at(-1)?.text], scrollToEnd)

function focusInput() { inputRef.value?.focus() }
function resizeInput() {
  const input = inputRef.value
  if (!input) return
  input.style.height = 'auto'
  input.style.height = `${Math.min(input.scrollHeight, 132)}px`
}
function onKeydown(event) {
  if (!isSendKey(event)) return
  event.preventDefault()
  void send()
}

function send() {
  const query = draft.value.trim()
  if (!query || policy.value.readOnly) return
  draft.value = ''
  return sendQuery(query)
}

defineExpose({ sendQuery })
async function sendQuery(query) {
  if (!query || policy.value.readOnly) return
  error.value = ''
  stickToBottom.value = true
  try {
    await handleSend({ query, agentMode: props.agentMode, workItem: props.workItem })
  } catch (failure) {
    error.value = failure?.message || '发送失败，请稍后重试'
  }
  await scrollToEnd()
}
async function stop() {
  await store.pauseAnalysis(state.value)
}
function newConversation() {
  store.resetModeConversation(props.agentMode)
  chartResources.value = new Map()
  focusInput()
}
async function expand() {
  if (!canExpand.value) return
  emit('close')
  await router.push({ name: 'session', params: { id: state.value.sessionId }, query: { workspace: 'full' } })
}
async function resolveInteraction(resolution) {
  if (interactionResolving.value) return
  interactionResolving.value = true
  try {
    // 待答交互挂在这个模式的会话状态上，不一定是全局当前状态，所以要指明目标。
    await store.resolvePendingInteraction({ ...resolution, targetState: state.value })
  } catch (failure) {
    error.value = failure?.message || '操作失败'
  } finally {
    interactionResolving.value = false
  }
}

watch(() => state.value?.sessionId, () => { void refreshResources() })
// 把当前工作项登记到该模式的会话状态：队列出队/立即发送前用它核验提交时的目标。
// 会话对象可能在首轮 start 事件后切换（新 sessionId → 新状态），必须随状态一起同步。
watch([() => state.value, () => props.workItem], ([current, value]) => {
  if (current) current.workbenchWorkItem = value
}, { immediate: true, flush: 'sync' })
onMounted(() => {
  void refreshResources()
  focusInput()
  resizeInput()
})
</script>

<style scoped>
.wbc {
  position: relative;
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  overflow: hidden;
  background: var(--bg-container, #fff);
  color: var(--text-1, #333);
}

.wbc-header {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px 8px 14px;
  border-bottom: 1px solid var(--border-2, #e4eaf0);
}

.wbc-heading {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.wbc-status {
  flex: none;
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: #36a778;
  box-shadow: 0 0 0 4px #36a77815;
}

.wbc-status.running {
  background: #4386e8;
  animation: wbc-pulse 1.4s infinite;
}

.wbc-titles {
  display: grid;
  min-width: 0;
  gap: 1px;
}

.wbc-titles strong {
  font-size: 15px;
}

.wbc-item {
  overflow: hidden;
  color: var(--text-3, #999);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.wbc-actions {
  display: flex;
  flex: none;
  gap: 2px;
}

.wbc-actions button {
  display: flex;
  padding: 6px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: inherit;
  cursor: pointer;
}

.wbc-actions button:hover {
  background: var(--bg-hover, #f0f4f8);
}

.wbc-error {
  display: flex;
  flex: none;
  justify-content: space-between;
  gap: 8px;
  margin: 0;
  padding: 6px 14px;
  background: #fff0f0;
  color: #b73838;
  font-size: 12px;
}

.wbc-error button {
  border: 0;
  background: transparent;
  color: inherit;
  cursor: pointer;
}

.wbc-notice {
  flex: none;
  margin: 0;
  padding: 6px 14px;
  background: #fff9e7;
  color: #78612c;
  font-size: 12px;
}

.wbc-messages {
  flex: 1 1 0;
  min-height: 0;
  padding: 12px 10px;
  overflow: auto;
}

.wbc-empty {
  margin: 0;
  padding: 18px 6px;
  color: var(--text-3, #999);
  font-size: 13px;
  line-height: 1.7;
}

.wbc-progress {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  gap: 12px;
  margin: 0;
  padding: 4px 14px;
  color: var(--text-3, #999);
  font-size: 12px;
}

.wbc-composer {
  display: flex;
  flex: none;
  align-items: flex-end;
  gap: 6px;
  padding: 8px 10px 10px;
  border-top: 1px solid var(--border-2, #e4eaf0);
}

.wbc-composer textarea {
  flex: 1 1 0;
  min-width: 0;
  min-height: 40px;
  max-height: 132px;
  padding: 10px 12px;
  border: 1px solid var(--border-3, #cbd5e1);
  border-radius: 12px;
  background: var(--bg-container, #fff);
  color: inherit;
  font: inherit;
  font-size: 14px;
  line-height: 20px;
  resize: none;
}

.wbc-composer textarea:focus {
  outline: 0;
  border-color: #2563eb;
  box-shadow: 0 0 0 3px #dbeafe;
}

.wbc-button {
  flex: none;
  height: 40px;
  padding: 0 14px;
  border: 1px solid var(--border-3, #cbd5e1);
  border-radius: 12px;
  background: var(--bg-container, #fff);
  color: var(--text-2, #475569);
  font-size: 14px;
  cursor: pointer;
}

.wbc-button.is-primary {
  border-color: #2563eb;
  background: #2563eb;
  color: #fff;
}

.wbc-button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

@keyframes wbc-pulse {
  50% { opacity: 0.45; }
}

@media (prefers-reduced-motion: reduce) {
  .wbc-status.running { animation: none; }
}
</style>

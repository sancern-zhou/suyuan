<template>
  <div class="wb-conversation-tab" aria-label="对话记录">
    <p v-if="loading" class="wb-conversation-state">正在读取对话记录…</p>
    <div v-else-if="error" class="wb-conversation-state is-error" role="alert">
      <span>{{ error }}</span>
      <button type="button" @click="load">重试</button>
    </div>
    <p v-else-if="!sessionId" class="wb-conversation-state">这一条没有可追溯的执行会话。</p>
    <template v-else>
      <p v-if="truncated" class="wb-conversation-note">只显示最近的对话记录。</p>
      <p v-if="!views.length" class="wb-conversation-state">这次执行没有留下对话内容。</p>
      <ConversationMessageList v-else :views="views" :chart-resources="chartResources" />
    </template>
  </div>
</template>

<script setup>
// 工作台右区"对话记录"页签：只读展示产出本次审核的那次执行会话，不离开工作台。
// 消息呈现复用 ConversationMessageList（与共享对话面板同一份），这里只负责取数与整理。
import { computed, ref, watch } from 'vue'
import ConversationMessageList from '@/components/ConversationMessageList.vue'
import { getSessionMessages, getSessionResources } from '@/api/session.js'
import { getTaskReview } from '@/services/taskReviewsApi.js'
import { indexInlineChartResources } from '@/services/inlineChartResources.js'
import {
  loadConversation,
  loadSessionMessages,
  resolveConversationSession,
  toMessageViews
} from './jiangsuWorkbenchConversation.js'

const props = defineProps({
  item: { type: Object, required: true },
  // 预留给未来按轮次定位（P1-1 的页签上下文），当前不使用
  payload: { type: Object, default: null }
})

const sessionId = ref('')
const messages = ref([])
const chartResources = ref(new Map())
const truncated = ref(false)
const loading = ref(false)
const error = ref('')
let loadSeq = 0

const views = computed(() => toMessageViews(messages.value, chartResources.value))
const reviewId = computed(() => String(props.item.reviewId || ''))

async function load() {
  const seq = ++loadSeq
  loading.value = true
  error.value = ''
  sessionId.value = ''
  messages.value = []
  try {
    const resolved = await resolveConversationSession({ item: props.item, getReview: getTaskReview })
    if (seq !== loadSeq) return
    sessionId.value = resolved
    if (!resolved) return
    const result = await loadConversation({
      sessionId: resolved,
      fetchMessages: id => loadSessionMessages(({ before, limit }) => getSessionMessages(id, before, limit)),
      fetchResources: id => getSessionResources(id),
      indexResources: (resources, scope, ownerId) => indexInlineChartResources(resources, scope, ownerId)
    })
    if (seq !== loadSeq) return
    messages.value = result.messages
    chartResources.value = result.chartResources
    truncated.value = result.truncated
  } catch (cause) {
    if (seq !== loadSeq) return
    error.value = cause?.message || '对话记录读取失败'
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

// 会话由工作项决定；骨架按工作项重建页签，这里仍按审核变化兜底。
watch(reviewId, load, { immediate: true })
</script>

<style scoped>
.wb-conversation-tab {
  padding: 12px;
}

.wb-conversation-state {
  margin: 0;
  padding: 24px 12px;
  color: var(--text-3);
  font-size: 13px;
  text-align: center;
}

.wb-conversation-state.is-error {
  color: var(--color-danger);
}

.wb-conversation-state button {
  height: 24px;
  margin-left: 8px;
  padding: 0 10px;
  border: 1px solid currentColor;
  border-radius: var(--radius-sm);
  background: transparent;
  color: inherit;
  cursor: pointer;
}

.wb-conversation-note {
  margin: 0 0 10px;
  color: var(--text-3);
  font-size: 12px;
}
</style>
